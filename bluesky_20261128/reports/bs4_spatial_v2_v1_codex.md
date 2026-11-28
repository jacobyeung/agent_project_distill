**Integrate the four winners, but treat ≤140 ms and successful navigation as acceptance gates—not established properties of the combined model.** The highest-priority work is the L8 grounding integration, native geometry/slot transport, differentiable kernel dispatch, and navigation data/STOP repair. Foveation and learned lookahead should remain independent follow-on experiments.

I read all seven available required reports and inspected the relevant implementations. The optional navigation-pilot report was absent; both N0/N1 training and rollout receipts were available.

Four findings materially affect the implementation:

- **640px changes more than grounding cost.** The fast VLA benchmark uses **320px**, producing **100 language-model visual tokens/view**. At 640px, that becomes **400/view**. Its latency cannot be carried over unchanged.
- **The fastest navigation path is not yet accuracy-qualified.** KV execution matches causal execution numerically, but zero-shot causal masking severely degrades geometry.
- **The promoted Triton solver currently has no registered backward.** Use the differentiable PyTorch solver during training until backward parity passes.
- **STOP alone cannot repair navigation:** N1’s OSR was only **6%**. Perfect stopping along its existing trajectories would still fall far short of 25–35% SR.

**Part 1 — Spatial-V2 v1.0 implementation blueprint**

**1. Make one explicit forward graph, with grounding between L8 and L9.**

The current `ArmCNativeFrontend.forward()` constructs slots before the language decoder runs. That must change to support L8 conditioning without a second decoder pass. Its geometry bridge does not depend on slots, so the separation is straightforward. See [the current frontend](/scratch/jjyeung/orch_home_distill/spatial_v2/stage2_model.py:1211).

```text
RGB + prompt + permitted camera/robot metadata
  │
  ├─ Qwen vision, once/image
  │    ├─ block17 features
  │    ├─ merger.norm(block26 features)
  │    └─ normal merged visual tokens
  │
  └─ Arm C + native Stage-1B geometry
       ├─ z_final, K, c2w, uncertainty, motion
       └─ gated geometry bridge → visual tokens

[visual tokens | prompt | training answer tokens]
  → Qwen L1…L8
  → extract ONLY allowed prompt states
  → QwenMicroGrounder(L0, L8, vision features, RGB)
  → predicted boxes + masklets + presence
  → differentiable metric lifting
  → SE(3) slot association / belief update
  → Qwen L9…L16 → gated slot injection
  → Qwen L17…L24 → gated slot injection
  → Qwen L25…L32
  → QA / QwenOFT / NavActionHead
```

Here, **L0 means token embeddings; L8 means output after eight decoder layers**. Vision `blocks[17]` and `blocks[26]` retain their zero-based indices.

For the initial v1.0 release, retain the full 32-layer checkpoint and full-depth reference forward. An optional action-only exit after L24 is a separate, testable serving optimization; it must preserve all 72 protected parameters in the saved checkpoint.

**2. Use these module boundaries.**

| File | Responsibility | Required boundary |
|---|---|---|
| `config.py` | Versioned dataclasses and validation | Old bundles retain existing defaults |
| `qwen_vision_features.py` — new | Normal Qwen vision execution plus explicit intermediate outputs | One shared vision backbone and merger; no copied last-two-block model |
| `micro_grounder.py` — new | Visual/text fusion, heatmaps, predicted boxes, RoI refinement, masklets, presence | Receives tensors; never reads labels or teacher files |
| `native_depth.py` | Native depth, intrinsics, pose, scale, uncertainty | Owns the depth/focal convention and applies corrections exactly once |
| `native_slots.py` | Lifting, structured geometric state, matching, transport, slot serialization | Keep scalar descriptors separate from geometric vectors/covariances |
| `causal_arm_c.py` — new | Temporal attention masks and explicit KV-state handling | Attention implementation runs through FSDP-owned module calls |
| `fast_deltanet.py` — new | Reference/PyTorch/Triton kernel dispatch | Training-safe backend selected explicitly |
| `stage2_model.py` | Forward ordering, L8 grounding boundary, L16/L24 injection | Orchestration only; no duplicate vision/geometry implementations |
| `nav_head.py` — new | Shared native navigation head | Both training and rollout import this implementation |
| `stream_state.py` — new | Typed runtime state | Episode/frame IDs, timestamps, camera IDs, geometry gauge, KV and slot state |
| `train_stage2.py` | Rank-synchronized task/mode schedule, optimizer, export | No rank-local architectural branching |

**Do not port the entire BS3 slot model.** Port structured state, covariance transport, matching and fusion. Its scratch semantic encoder and standalone relational refiner did not establish a benefit. The report explicitly recommends this narrower promotion. [BS3 results](/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_bs3_slots_probe.md)

Keep new options constructor-controlled:

```yaml
# Defaults when loading a legacy bundle:
micro_grounder:
  enabled: false
vision_lora:
  enabled: false
slots:
  implementation: legacy
arm_c:
  attention_mode: legacy
fast_deltanet:
  backend: reference
nav:
  factorized_stop: false
  native_spatial_conditioning: false
serving:
  cuda_graph: false
```

An explicit `spatial_v2_v1` recipe enables the promoted components. Disabled components should allocate **no new parameters, register no feature hooks, and execute no auxiliary tensor operations**. Backward compatibility means identical legacy behavior, including state-dict loading—not merely “similar outputs.”

Avoid a general plugin registry. A few typed configurations and explicit factories are sufficient.

**3. Fix the tensor contract before implementation.**

Use `B` for batch size, `N` for views, `P` for padded prompt length, `M=5` predicted proposals/view, `E=31` entity slots and `D=256`.

| Tensor | Shape | Compute dtype |
|---|---|---|
| Qwen RGB | `[B,N,3,R,R]` for uniform-resolution batches | BF16 after consistent preprocessing |
| Arm C RGB | `[B,N,3,280,280]` | BF16 trunk |
| `x17`, `x26norm` | `[B,N,R/16,R/16,1152]` | BF16 |
| Normal merged Qwen tokens | `[B,N,(R/32)²,4096]` | BF16 |
| L0 and L8 prompt features | Each `[B,P,4096]` | BF16 |
| Prompt/view masks | `[B,P]`, `[B,N]` | Bool |
| Predicted boxes | `[B,N,M,4]`, normalized `cxcywh` | FP32 for coordinate arithmetic |
| Masklet logits | `[B,N,M,28,28]` | BF16 logits; FP32 normalization/lifting |
| Presence logits | `[B,N]`, plus proposal scores `[B,N,M]` | FP32 calibration |
| Native `z_final` | `[B,N,20,20]` initially | FP32 |
| Intrinsics / poses | `[B,N,3,3]`, `[B,N,4,4]` | FP32 |
| Lifted masklet samples | `[B,N,M,784,3]` | FP32 |
| Entity state | Position/velocity `[B,E,3]`; covariance `[B,E,3,3]` | FP32 |
| Semantic descriptors | `[B,E,256]` | BF16 neural computation |
| Serialized slots | `[B,32,256]` and `[B,N,32,256]` | BF16 at attention boundary |

For variable-resolution views, pack vision tokens with explicit per-image grids and offsets. Replace assumptions such as `l_vis = N * hm * wm` with an offset table.

**The geometry bridge must also change:** its current Arm C output has a 10×10 token grid. Interpolate the **geometry residual** to each Qwen merged grid before addition. Never reshape 100 geometry tokens into 400 tokens or compress the Qwen visual stream to hide the mismatch.

**4. Ground the complete instruction, then lift predicted masklets.**

For v1.0, use one grounding query containing the complete allowed prompt. This preserves relations such as “black bowl next to the ramekin.” Keep ordinary scene slots alongside the five query-conditioned proposals so the reference object and surrounding geometry remain represented.

A practical fixed allocation is five query-conditioned candidates plus 26 ordinary candidates per view, followed by soft association into 31 global entity slots. Reuse Qwen semantic descriptors for both branches; do not rebuild a scratch vocabulary encoder.

For sample \(j\) in proposal \(m\):

\[
X_{c,j}=z_jK^{-1}[u_j,v_j,1]^\top,\qquad
X_{w,j}=R_{c2w}X_{c,j}+t_{c2w}.
\]

Use the exact crop/resize/mirror transform to map grounder coordinates to the native depth grid. Preserve signed focal lengths for mirrored images.

Define normalized mask/depth weights:

\[
a_j=
\frac{\sigma(\ell^{mask}_j)c^{depth}_jv_j}
     {\epsilon+\sum_k\sigma(\ell^{mask}_k)c^{depth}_kv_k},
\qquad
\mu_m=\sum_j a_jX_{w,j}.
\]

Keep proposal confidence separate:

\[
c_m=p_{\rm present}\,p_{{\rm proposal},m}
       \times\text{valid-depth support}.
\]

A globally absent object should produce negligible assignment to entity memory, not a confident centroid created by normalization of an almost-empty mask.

Construct covariance from weighted point spread plus depth/pose uncertainty:

\[
\Sigma_m=
\sum_j a_j(X_{w,j}-\mu_m)(X_{w,j}-\mu_m)^\top
+\Sigma_{\rm measurement}+\epsilon I.
\]

Transport geometric state exactly:

\[
\mu'=R\mu+t,\quad v'=Rv,\quad \Sigma'=R\Sigma R^\top.
\]

Use Cholesky solves with conditioning checks for production FP32 fusion. Retain the probe’s higher-precision implementation as a numerical reference.

Two distinctions matter:

- A 28×28 masklet sampled from 20×20 native depth **does not create new depth detail**. Measure boundary contamination explicitly.
- Axis-aligned extents are not invariant under arbitrary rotations. Preserve full covariance/oriented geometry internally; derive frame-specific extents at readout.

For streaming, fuse each observation once using `(episode_id, camera_id, frame_id)`. Timestamps alone cannot distinguish simultaneous agent/wrist images. Advance dynamic slots using velocity and elapsed time before association; never average old and new camera-frame coordinates directly.

**P0.5 must cover the new L8 path.**

- Reuse `_resolve_prompt_only_mask`, including its intersection with labels.
- Extract only prompt positions after L8; never pool answer states.
- Keep causal decoder masking intact before L8.
- Treat the grounder’s optional GT-box branch as an auxiliary loss branch only. Predicted boxes must feed slots and actions.
- Select high-resolution views using inference-available information, never GT boxes, teacher contact frames or answer-dependent visibility.
- Mutate answer tokens, teacher boxes and padded text in tests; grounding and action outputs must remain unchanged.

The current top-k extractor uses hard peak nomination followed by differentiable local refinement. It provides gradients through selected candidates, **not through the discrete nomination decision**. Preserve that proven behavior initially and retain dense heatmap supervision. If “fully differentiable” includes candidate selection itself, add a separate soft-selection ablation and qualify its accuracy before making that stronger claim. [Extractor implementation](/scratch/jjyeung/orch_home_distill/work_qwen_micro_grounder/model.py:478)

**5. Choose a bounded N=16 training recipe; keep 640px VLA explicit.**

My starting recipe is:

| Mode | Qwen resolution | Grounder execution | Geometry |
|---|---|---|---|
| QA, `N=16` | Four views at 640px; twelve at 384px | All views, fixed checkpointed groups | All 16 views, unpooled |
| LIBERO | Both current cameras at 640px | Both cameras | Current simultaneous pair, bidirectional |
| Navigation | Current image at 640px | Current image | Past-window geometry initially; trained KV later |
| Offline high-resolution ablation | 768px | Explicit separate recipe | Same geometry contract |

Choose the four QA high-resolution views by a fixed temporal-coverage schedule, rotating coverage during training. Compare against all-384 and all-640 at matched examples/updates. Do not assume a learned key-view selector is already justified.

The visual-token counts are:

\[
T_{\rm vis}(16\times640)=6400,
\]

\[
T_{\rm vis}(4\times640+12\times384)
=4(400)+12(144)=3328.
\]

This avoids making all-640 the first memory commitment while retaining every view.

For 4×80 GB H100:

- Begin with microbatch **one clip/rank**, accumulation **four**, effective batch **16**.
- Checkpoint decoder blocks, trainable vision blocks and grounder groups.
- Keep group count and resolution schedule identical across ranks.
- Do not retain dense grounder activations after their checkpoint boundary.
- Require measured peak memory below **72 GiB/rank** before increasing batch size.

For scale: fully training 10.82B parameters with FP32 weights, gradients and two Adam moments requires approximately **40.3 GiB/rank** when evenly sharded four ways, before activations and communication buffers. The existing single-GPU receipt does not prove N=16 training fits.

**LoRA initialization must preserve the real Qwen implementation.**

Install rank-16 adapters directly into existing vision `blocks[25:27]` and merger linears **before FSDP wrapping**. Keep the existing positional interpolation, merge ordering, rotary embeddings and normalization.

Do not instantiate `QwenLast2BlocksLoRA` as a second backbone inside the deployed model. That standalone probe copied blocks for cached-feature training.

Initialize new adapters with `B=0`. Test identity at the **same input resolution**. Loading already-trained, nonzero vision adapters changes the parent visual stream even when geometry gates are zero; that cannot simultaneously claim exact identity to unmodified m544.

Likewise, zero injection gates intentionally block action gradients into the injected branch at step zero. Test exact identity at zero gates, and test action-gradient flow separately with an opened gate. Auxiliary grounding/geometry losses can train those branches during gate warmup.

**6. Train mixed attention, but deploy bidirectional windows until causal accuracy passes.**

Use one checkpoint with two explicitly trained attention modes.

For tokens belonging to timestamps \(t_i,t_j\):

\[
A^{causal}_{ij}=
\begin{cases}
0,&t_j\le t_i\text{ and both views valid}\\
-\infty,&\text{otherwise}.
\end{cases}
\]

All cameras at the same timestamp may attend to each other. A triangular mask over camera-array indices would incorrectly prevent one current LIBERO camera from seeing the other.

For a current decision at time \(t\), past-window bidirectional geometry is:

\[
G_t=f_\theta(I_{t-W+1},\ldots,I_t;A^{bidir}).
\]

It uses no future observations. However, its recomputed historical features differ from KV-cached causal features.

Start Stage-2 geometry sampling with:

- **50% bidirectional:** `N={2,4,8,16}`, conditional probabilities `{0.10,0.15,0.25,0.50}`.
- **50% causal:** sequence lengths `{4,8}`, conditional probabilities `{0.40,0.60}`.
- Supervise every causal prefix, including cold-start `N=1`.
- Include explicit recurrent unrolls exceeding cache capacity to train eviction behavior.
- Keep geometry/depth replay active while introducing QA/action losses.

Use GT/native geometry targets and observable-prefix teacher targets for streaming comparisons. Ensure scale estimation, pose refinement and slot aggregation obey the same temporal restriction as attention.

**KV admission requires all of these:**

1. Matched-observation depth regression ≤1 pp and rotation regression ≤0.5° versus the accepted bidirectional reference.
2. Absolute native-depth targets evaluated separately for cold start and warm history. “N=1 current frame with seven cached views” is not cold-start single-image performance.
3. Future perturbation invariance.
4. Episode reset, camera-group and post-eviction correctness.
5. Combined-policy latency acceptance.

The reported `W=4` bidirectional `88.79% d1` and Stage-1B native-head results do not establish ≥90% native streaming depth. Mixed-mask training is the experiment to test that target. [Fast-causal evidence](/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_bs3_fast_causal.md)

**7. Preserve FSDP2 behavior rather than wrapping prototype code unchanged.**

The most dangerous integration mistake is copying `_run_global_block(blk, ...)` into training while FSDP owns `blk`. Calling its child operations manually can bypass the block’s parameter-gather hooks. Put the new attention computation inside the block’s normal forward path, or explicitly register a supported alternate forward method. [PyTorch FSDP2 documentation](https://docs.pytorch.org/docs/main/distributed.fsdp.fully_shard.html)

Required rules:

- Construct modules/adapters identically on every rank before sharding.
- Use a rank-synchronized task, view-count and attention-mode schedule.
- Execute masked module calls uniformly; never skip a sharded module because one rank has no objects or valid targets.
- Keep checkpoint recomputation free of KV/slot-state mutation. Return next state explicitly.
- Preserve FP32 masters and the existing `conv1d` ownership fix.
- Preserve all **72** `A_log`, `dt_bias`, `norm.weight` parameters, plus rotary buffers.
- Keep geometry arithmetic outside BF16 autocast.
- Call all-rank export collectively; cold-reload without prototype directories or external teachers.
- Preserve task-specific trained-head metadata, not only a global optimizer-step count.

Use `solve_triangular` for training initially. For \(Y=(I-M)^{-1}\), the inverse derivative is:

\[
dY=Y(dM)Y,\qquad
\nabla_M L=Y^\top(\nabla_Y L)Y^\top,
\]

restricted to the input’s strictly lower-triangular degrees of freedom. A Triton backward implementation still needs `opcheck`, numerical gradient checks and real-layer gradient/update parity. [PyTorch custom-operator training guidance](https://docs.pytorch.org/tutorials/advanced/python_custom_ops_registrations.html)

Capture CUDA graphs only for qualified inference buckets. The L8 grounding boundary changes the old whole-LLM capture: either capture the complete integrated graph or use explicit pre-/post-grounding captures and measure the overhead.

**8. Make latency qualification honest and decisive.**

The existing **115.8 ms LIBERO** result covers 320px vision, legacy slots and the benchmarked geometry path. It does not include 640px vision plus the promoted grounder and structured slots. [Benchmark input construction](/scratch/jjyeung/orch_home_distill/work_fast_vla_kernels/bench_fast_vla_kernels.py:277)

Moreover, the grounder profiling script uses synthetic text/features and does not run L8. Its 23.7 ms figure is a component benchmark, not a policy benchmark. [Grounder profiler](/scratch/jjyeung/orch_home_distill/work_qwen_micro_grounder/profile_e2e_checkpoint.py:35)

Set this **engineering allocation**, not a claimed measurement, for the intended deployment GPU:

| Component | Target allocation |
|---|---:|
| Preprocessing, transfers, output handling | 8 ms |
| Shared Qwen vision | 22 ms |
| Arm C | 55 ms |
| Grounder | 9 ms |
| Native geometry, lifting, structured slots | 12 ms |
| Decoder, injections, action head | 34 ms |
| **Total target** | **140 ms** |

Measure the combined path directly; adding component p95 values is not a statistical p95 estimate. Include realistic instruction lengths, both cameras, cache fill/eviction, resets and action serialization. Report cold-start separately.

If the full-32L, 640px path exceeds 140 ms, the result is **not yet qualified**. First test kernel/capture improvements and the exact action-only L24 exit. Do not silently reintroduce killed spatial pooling.

Offline N=16 QA is outside the real-time VLA budget: the reported Arm C trunk alone takes approximately 317 ms.

**9. Integration acceptance order**

1. Legacy flags off: preserve the existing 48-test suite and same-input output parity.
2. Shared vision taps and LoRA: grid-order, rotary and step-zero identity.
3. L8 grounder: prompt/answer isolation and predicted-only slot inputs.
4. Structured slots: SE(3), covariance, mirror, overlap and action-gradient tests.
5. Two-rank asymmetric masks plus actual four-H100 forward/backward/update/export smoke.
6. Combined latency and geometry qualification.
7. Paired QA/VLA causal-use ablations.

The 640px grounder also needs fresh train-side threshold calibration: its recorded frozen-threshold FPR was **5.91%**, while **4.55%** belongs to 768px. Keep those operating points distinct. [Grounder results](/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_qwen_micro_grounder.md)

**Part 2 — Navigation root cause and next-pilot recipe**

**The evidence points to inadequate learning of movement and stopping, not a STOP-only defect.**

N1 trained 906M parameters, so `top_taps` was already substantial. Nevertheless, it encountered only **53 STOP examples**, correctly classified **one**, and predicted no STOP in the final quarter. Both N0 and N1 failed closed-loop navigation. N1 then collided on **87.4% of forward attempts**. [Training receipt](/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/pilot_n1_m544_k400_s17/run_summary.json), [rollout receipt](/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/eval_n1_m544_k400_rand100_50ep/eval_summary.json)

**Priority 0: establish executable data correctness.**

Before changing architecture:

- Replay 20 train episodes using recorded actions. Verify action-ID mapping, turn signs, primitive magnitudes and terminal STOP.
- Confirm each training row is `(observation before action_t, action_t)`. The renderer currently follows this ordering, but validate against replay.
- Compare train and rollout preprocessing on identical saved frames, including image orientation and normalization.
- Verify final STOP rows exist for every episode. The new oversampler’s shortcut should validate all episode action arrays, not only the first episode.
- Confirm history contains only observations through `t`; reset every cache between episodes.
- Assert `min_stop_steps=0` for the diagnostic evaluation.
- Overfit a small balanced set of approximately 128 windows. Require **>95% action accuracy and >90% STOP recall** before interpreting a larger training failure.
- Compare correct images/instructions against shuffled images/instructions. A model that performs almost identically is exploiting shortcuts.

The existing proprioception uses simulator position and heading. For the final native policy, use only explicitly permitted odometry/proprioception; otherwise replace it with native predicted egomotion. Causality alone does not make simulator state an admissible observation.

**Priority 1: fix exposure before increasing model scope.**

Start with effective batch eight:

```text
1 STOP
3 FORWARD
2 LEFT
2 RIGHT
```

Sample across episodes and instruction identities. Keep hard nonterminal examples near plausible stopping locations.

Do not simultaneously apply aggressive inverse-frequency weighting: the sampler already changes the prior. Compare this against the already-present 10%-STOP oversampling recipe, rather than launching duplicate “new” implementations.

Use a factorized head:

\[
p(\mathrm{STOP})=\sigma(s),\qquad
p(a\ne\mathrm{STOP})=(1-\sigma(s))\,\mathrm{softmax}(m)_a.
\]

Train:

\[
L_{\rm nav}
=L_{\rm stop}
+\mathbf1[y\ne\mathrm{STOP}]L_{\rm move}
+0.25L_{\rm polar}
+\lambda_{\rm collision}L_{\rm collision}.
\]

Begin without the collision term until its labels are audited. Calibrate the stop score on train-derived calibration episodes under natural sampling; freeze its threshold before development evaluation. Track terminal recall and premature-stop rate separately.

A binary head is valuable because it separates “have I completed the instruction?” from movement classification. It is not permission to force periodic STOP actions.

**Priority 2: make movement depend on observable geometry.**

Provide `NavActionHead` three additional differentiable inputs:

1. **Local free-space evidence:** softly accumulate native depth points into, for example, a `[B,24,8,C]` angular/radial representation. Include observed-free, occupied, unknown and confidence channels.
2. **Instruction-conditioned landmark memory:** structured slots containing semantic descriptors, relative position, covariance, visibility and age.
3. **Predicted subgoal bearing/range:** retain the existing `[log1p(r), sin θ, cos θ]` target, but feed the model’s prediction into movement decoding. Currently it is only a sibling auxiliary output.

No simulator goal bearing, GT depth or collision oracle enters inference. Free-space evidence conditions learned action logits; it does not invoke an external controller or analytic override.

For collisions, add train-scene recovery examples: off-path views, facing a wall, turn recovery and recently failed forward motion. Teacher labels can be generated offline on training scenes. A learner trained only on successful expert trajectories has little evidence about recovering from its own mistakes.

**Priority 3: train enough and separate diagnostic budgets from performance budgets.**

For the next diagnostic:

- Keep the existing top-tap baseline.
- Head LR `2e-4`; active LM LR `1e-5`.
- Add shared vision last-two-block LoRA at `1e-5` only after the balanced baseline.
- For V2, native geometry LR `2e-6–5e-6`, retaining geometry replay.
- Warm up 5% of steps; clip global gradient norm at 1.
- Disable previous-action input in the first repaired pilot; later reintroduce it with an explicit shortcut test.

One pass through 62,749 samples at global batch eight takes **7,844 updates**. At the recorded 3.57 seconds/update, that is roughly **7.8 hours**, before evaluation. A one-hour Trinity pilot cannot establish full-dataset convergence.

Use the one-hour pilot to reject broken recipes: approximately 400 updates plus a small closed-loop development read. If that passes, train for one natural-data-equivalent epoch and extend to three only while development metrics improve. Report distinct examples seen as well as optimizer steps.

**Priority 4: add horizon supervision without open-loop collision multiplication.**

Predict four future movement steps as auxiliary targets, masking positions after episode termination. Initially execute **only the first action**, then replan.

Do not copy LIBERO’s eight-action execution chunk into navigation. Eight action predictions do not equal eight new observations, and repeating a bad forward command worsens the observed failure.

**Use these release gates for Orchard G4:**

| Gate | Required result |
|---|---|
| Replay/alignment | Recorded train trajectories reproduce correctly |
| Small-set fit | >95% action accuracy; >90% STOP recall |
| Train-derived calibration | STOP recall ≥80%; premature STOP ≤5% |
| Movement diagnostic | Forward collision rate <30%, with improved progress/OSR |
| Fixed development rollout | **SR ≥25%; stretch ≥35%; OSR ≥40%** |
| Deployment | Full policy ≤150 ms p95; target ≤140 ms |
| Checkpoint integrity | 72/72 protected parameters; offline reload parity |

The 25–35% target is a gate, not a forecast.

Use a development split carved from the permitted training pool. The current `rand100` receipts explicitly say **`INTEGRATION_SMOKE_ONLY_NEVER_TUNE`**; do not optimize thresholds or select checkpoints on it. Keep `val_unseen_600_s0` sealed until the recipe is fixed.

Finally, unify the standalone navigation harness with Spatial-V2’s precision guard. It currently verifies **48**, omitting `dt_bias`; it does not satisfy the requested 72/72 contract. [Navigation precision guard](/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/nav_policy.py:47)

**Part 3 — Five falsifiable breakthrough candidates**

All gains below are hypotheses. The one-hour tests assume staged data and a loaded backbone; each has a hard 60-minute experimental budget. Failure to finish yields “inconclusive,” not a pass.

**1. Canonical object/contact action conditioning**

**Priority: NOW—first additional v1.0 experiment.**

**Mechanism.** Condition QwenOFT on target/contact position relative to the gripper, relative velocity, uncertainty and reference-object relations:

\[
r_{\rm target}=p_{\rm target}^{base}-p_{\rm gripper}^{base}.
\]

Predict a learned action residual from these quantities alongside the existing VLM stream. Train same-state, different-camera pairs to produce the same robot-frame action.

Use a frame defined by available robot/gravity axes. Do not use covariance eigenvectors as a canonical frame: symmetric bowls produce unstable axes and sign flips.

**Single-checkpoint property.** Contact prediction, coordinate transformation and action decoding are tensor operations inside the policy. Offline contact/object annotations are training targets only.

**≤1-hour falsification.** Use train-only paired camera renders and identical-distractor scenes. Train only the adapter/contact head initially; compare equal-budget baseline and canonical conditioning. Measure action error, paired-view consistency and a small paired closed-loop read.

**KILL:** less than 20% reduction in paired-view action discrepancy **or** less than 10% reduction in action error; also kill if ordinary-view action error worsens >5%. Consistency without improved correctness is insufficient.

**Eventual target:** +15–30 pp over B1 on **+Cam**, plus stronger one-/two-demo transfer. That gain cannot apply to a 90% fixed-camera baseline because of the ceiling.

**2. Native foveal refinement plus semantic counterfactuals**

**Priority: Stage-2/3 follow-on; implement behind a flag.**

**Mechanism.** Select two coarse candidate regions, sample higher-resolution crops from the original RGB and encode them with shared Qwen vision weights. Refine boxes/masklets while contrasting the requested noun, attribute and relation against nearby alternatives.

Crucially, current micro `Top5@50` is only approximately 35–38%. **Reranking unchanged boxes cannot reach 50% Top1@50.** The crop stage must improve localization or recover missed objects.

Use a fixed crop count for predictable compute and rank-uniform execution. This adds an internal vision evaluation; it remains one checkpoint/model call, but it is not “one ViT evaluation per image.” Keep that distinction explicit.

**Single-checkpoint property.** Differentiable crops, shared vision weights and the refinement head are internal. No detector or image-processing subprocess runs at inference.

**≤1-hour falsification.** First measure whether coarse crop coverage offers enough oracle headroom. Then compare matched updates for ordinary RoI refinement versus RGB re-encoding. Split unseen queries by semantic category/paraphrase family, not merely exact strings.

**KILL:** oracle crop coverage cannot support 50% recall; or micro Top1@50 gains <10 pp; or unseen-query AUROC gains <5 pp; or empty FPR exceeds 5% at a frozen train-calibrated threshold. Also kill the real-time variant if total latency exceeds its accepted budget.

**Eventual targets:** micro Top1@50 ≥50%, unseen-query AUROC ≥90%. A one-hour improvement is only permission for the larger test.

**3. Separate persistent object motion from camera motion**

**Priority: Stage-2/3 follow-on, immediately after streaming geometry qualification.**

**Mechanism.** Train slots to explain image motion through predicted camera transport plus world-frame object displacement:

\[
\Delta X^{obj}_t=
\left(R_{t+1}X_{c,t+1}+t_{t+1}\right)
-\left(R_tX_{c,t}+t_t\right).
\]

Predict static probability, velocity, displacement uncertainty and short-horizon motion. Couple these to reprojection and visibility supervision. Camera-only motion should yield near-zero object motion; a moving object under a stationary camera should not.

Use validated Point4D training clips, with parent-video/scene exclusions. Do not count a shard as available until its manifests and stores validate.

**Single-checkpoint property.** Point4D supplies offline targets. Native pose/depth/motion heads perform all inference.

**≤1-hour falsification.** Use a bounded train/dev subset with four diagnostic cells: static camera/static scene, moving camera/static scene, static camera/moving objects, both moving. Train the motion adapter and slots for a fixed short budget.

**KILL:** world-frame dynamic endpoint error improves <20%; static-scene residual motion worsens >10%; or dynamic recall falls >5 pp. An all-static predictor must fail explicitly.

**Eventual target:** transfer to temporal-order, motion-direction and interaction reasoning across VSTI/DSI/Ego-Exo4D/HD-EPIC.

**4. Counterfactual training that requires correct slot use**

**Priority: NOW—first Stage-2 loss ablation.**

**Mechanism.** Construct training pairs in which geometry changes the correct answer/action while appearance remains similar: swap identical objects, move a reference object, change camera viewpoint or reverse a physically valid motion sequence.

Train task correctness jointly with geometric consistency. Apply modest dropout to redundant visual evidence on a bounded fraction of examples, while retaining adequate evidence for the task. Preserve a substantial clean-example stream.

Do not maximize slot-gradient magnitude or arbitrary answer-flip rate. Both can increase without better reasoning.

**Single-checkpoint property.** The curriculum, dropout and losses operate during training. Inference uses the ordinary checkpoint.

**≤1-hour falsification.** Compare a matched baseline against counterfactual twins plus 20% visual-evidence dropout. Evaluate both-twins-correct accuracy, ordinary QA/action accuracy and matched slot interventions on train-derived development scenes.

**KILL:** both-twins-correct improves <10 pp, task accuracy improves <3 pp, or ordinary performance drops >1 pp. A high intervention flip rate alone cannot pass.

**Eventual target:** turn geometric improvements into measurable downstream gains instead of allowing the decoder to ignore slots.

**5. A learned short-horizon collision/progress model inside NavActionHead**

**Priority: follow-on after the repaired navigation baseline.**

**Mechanism.** For each candidate movement, predict collision probability, local progress and the next slot-state summary. A small neural decoder uses these predictions to produce action logits. Train with actual transitions and recovery examples from permitted training scenes.

Use a short fixed horizon, initially two steps. Keep STOP conditioned on instruction completion and landmark evidence rather than simply lack of forward progress.

**Single-checkpoint property.** The transition and action heads are internal differentiable modules. No simulator queries, search service, external planner or analytic action override runs at deployment.

**≤1-hour falsification.** Use staged off-path/recovery transitions, then a small paired rollout on train-derived development episodes.

**KILL:** collision rate improves <20% relatively, OSR fails to improve, or improvements come from premature stopping. Also kill if head overhead exceeds 3 ms or the full policy misses its latency gate.

**Eventual target:** improve closed-loop recovery and transfer beyond behavior cloning’s expert-state distribution.

**Training order and evidence discipline**

Start Stage-2 with the promoted architecture and independent flags for each new loss. Normalize each loss by valid examples/pixels, then use fixed initial weights. If adaptive weighting is tested, bound its weights and estimate statistics from training data only.

A practical progression is:

1. Short head/gate warmup with grounding and geometry supervision.
2. Joint QA, grounding, geometry and mixed-attention training.
3. Add counterfactual slot-use supervision.
4. Add verified 4D clips and motion losses.
5. Stage-3 zero-tool QA SFT with geometry/grounding replay.
6. Seal the base checkpoint, then matched downstream VLA fine-tuning.

One evidence issue needs correction before making a “zero held-out leakage” claim: `compute_selection_score()` currently uses **K1-heldout and Habitat E0 metrics to choose checkpoints**. That is evaluation-driven model selection, even without training-row overlap. Future selection must use train-derived development/calibration sets; the existing selected results cannot also be described as untouched final tests. [Selection code](/scratch/jjyeung/orch_home_distill/spatial_v2/train_stage1b_geom.py:717)

This is a design handoff; no code or jobs were changed. The session filesystem is read-only, so the orchestrator must persist the report and its design-index entry.