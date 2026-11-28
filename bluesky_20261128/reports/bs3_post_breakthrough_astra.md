**The strongest bet is to make spatial pretraining remove the need to relearn camera geometry and object identity from robot demonstrations.** Test L establishes a large initialization benefit. Arm C supplies a plausible geometric substrate. The decisive Spatial-V2 result would be **canonical-camera training → unseen-camera control**, accompanied by stronger one-demo learning and unseen-building navigation from the same pretrained checkpoint.

The supplied breakthrough numbers are the empirical premises below. Mechanisms, gain estimates, and kill thresholds are proposals; I inspected the master plan and implementation without modifying files.

**What the +51 pp establishes—and what it leaves open.**

B1 reduces failures from 61 to 10: **83.6% fewer failures** under the reported matched protocol. Eight task wins and no losses suggest a broad benefit within this task suite. But the comparison changes the entire initialization; it does not identify metric geometry as the cause.

Three explanations remain compatible with the evidence:

- **Better perceptual features:** B1 separates relevant objects and spatial relations more readily.
- **Better optimization:** spatial pretraining makes useful features accessible to QwenOFT within 1,000 updates.
- **Fixed-view shortcuts:** five demonstrations teach a compact mapping from familiar image configurations to actions.

The pointing failure does not contradict successful policy adaptation. Zero-shot coordinate generation and demonstration-trained control require different readouts. However, **0/62 makes explicit relational grounding an excellent diagnostic**—after separating mirror conventions, output-coordinate validity, object detection, and referent selection.

Arm C’s linear probes show that geometry is recoverable from tokens. They do not show that language or actions use it. Likewise, loader parity establishes faithful loading; the FoVFix and FK receipts do not establish the distilled native student’s policy performance.

| Setting | Why B1 may fail | What would establish a stronger base |
|---|---|---|
| **Zero-demo +Cam** | Camera-dependent features; uncertain camera-to-robot alignment | Canonical-only policy FT, then the fixed 376 episodes without camera-specific adaptation |
| **d1 / d2** | Demonstrations no longer suffice to repair grounding or coordinate conventions | Same nested demonstration subsets, matched 1k updates, multiple prespecified seeds; retain a longer-training comparator |
| **Identical distractors** | Appearance identifies a category but not the instructed instance | Swap object positions while preserving appearance; require the selected instance and action to change correctly |
| **R2R-CE unseen buildings** | Local geometry alone cannot supply route memory, instruction progress, or stopping | Matched native action/stop heads; SR, SPL, collisions, and stop errors on `val_unseen_600_s0` |
| **General spatial QA** | Static depth does not establish temporal identity, reference-frame reasoning, or memory | Separate static, dynamic, cross-view, and long-gap results; preserve the lineage-clean ReSTI restriction |

Fixed-camera d5 has only **10 pp of remaining headroom** at the reported checkpoint. Preserve it as a regression test; prioritize +Cam and d1/d2 for discovery.

**Six mechanisms worth considering.**

1. **Give the 32 slots an explicit geometric transformation law.**

   Replace unrestricted coordinate concatenation with separate scalar and vector channels. Appearance, identity, and distances are invariant; positions transform as \(Rx+t\), displacement as \(Rv\), and full covariance as \(R\Sigma R^\top\). Let relational attention use distances and directional projections in a declared reference frame. This follows the established principle of [SE(3)-equivariant attention](https://arxiv.org/abs/2006.10503); applying it to the shared QA/control interface is the proposed contribution.

   Train two distinct requirements: coordinate changes must transform geometric outputs correctly; physical camera changes must preserve the inferred scene and robot-base action when the evidence supports them. Retain camera-relative channels for “left in the image.”

   **Critical limit:** gravity fixes tilt, not yaw. View-0 coordinates are not viewpoint invariant. For manipulation, use the calibrated wrist/FK anchor plus inferred inter-camera pose when observable. Give both comparators identical calibration inputs. Unknown extrinsics, symmetry, and occlusion must remain uncertain.

2. **Make object discovery relational before committing to a crop.**

   The current [proposal path](/scratch/jjyeung/orch_home_distill/spatial_v2/native_slots.py:334) constructs its full-frame memory from coarse patches and geometry. The high-resolution stem enters **after** box prediction. Thus, a tiny target absent from coarse features cannot directly guide its initial crop.

   Feed a stride-2/4 RGB pyramid into full-frame proposal attention. Add pixel-to-slot competition with a background assignment, soft cross-view matching with an unmatched option, and two fixed rounds of instruction-conditioned relational refinement. Maintain several candidate slots until “between,” “left of,” or “closest to” resolves them; avoid averaging two identical bowls into one fictitious target.

   This extends the object-binding principle of [Slot Attention](https://arxiv.org/abs/2006.15055). Supervise instance identity, presence, masks, and relations separately. High mask IoU alone does not demonstrate correct referent selection.

3. **Pretrain the scene changes that should change an answer—and those that should not.**

   **Highest-leverage objective: intervention-conditioned prediction of shared 3D slots.** Construct paired scenes with controlled camera motion, object relocation, distractor exchange, occlusion, or temporal evolution. Predict the transformed slots and their consequences for relations, answers, and visible evidence:

   \[
   \mathcal L =
   \mathcal L_{\text{observed geometry/masks}}
   +\lambda_e\,d_{\text{soft-match}}(S',\mathcal T_I(S))
   +\lambda_r\,\mathrm{CE}(r',r_I)
   +\lambda_q\,\mathrm{CE}(a',a_I).
   \]

   Here \(I\) identifies the intervention; \(\mathcal T_I\) has measured or simulator-derived supervision. Ground-truth geometry and relation targets prevent constant-slot collapse. Visibility masks prevent penalizing genuinely unobservable content.

   Use Gemini to author diverse instructions and adversarial distractors; use measured geometry or simulation to establish geometric truth. Point4D supplies audited temporal correspondences. Teachers operate offline during pretraining only.

   The shared benefit is specific: **camera changes preserve object identity; object changes alter the relevant relation or endpoint.** These are useful invariances for both QA and control without new robot labels.

4. **Turn persistent slots into transported beliefs.**

   The current [cross-view fusion](/scratch/jjyeung/orch_home_distill/spatial_v2/native_slots.py:429) averages equal slot indices, while [streaming updates](/scratch/jjyeung/orch_home_distill/spatial_v2/native_slots.py:522) blend equal-index latent vectors. Neither operation explicitly establishes correspondence or transports a stored geometric state.

   Before each update, transform positions, velocities, and covariance into the current reference frame. Soft-match observations to persistent slots using appearance, geometric likelihood, and visibility. Distinguish “not observed,” “occluded,” and “observed empty.” Maintain uncertainty through absence rather than converting missing evidence into zero motion.

   Supervise revisit identity and relative location after long gaps. Keep exactly 32 persistent slots; allow them to represent regions when object capacity is exhausted. This offers a testable path to navigation memory and long-horizon QA, without claiming a lossless map.

5. **Learn a small differentiable constraint solver over slots.**

   Use two or three shared refinement steps to reconcile instruction-conditioned constraints: target identity, “between,” support, free space, and a desired object displacement. Each step updates soft target weights and continuous geometric features. Both answer tokens and the unchanged action head consume the result.

   Synthetic rigid-body scenes can supervise support transitions and object displacement without robot actions. Human videos can contribute only where motion and correspondence are trustworthy.

   This is an internal reasoning module, not a waypoint executor or analytic controller. It remains speculative: predicting an object’s desired displacement does not identify a feasible robot motion, and visible geometry does not determine friction or contact dynamics. Defer until simpler relational slots fail a controlled test.

6. **Distill sparse-observation computation, then reuse only causal state.**

   Keep the Arm C lineage and Qwen3.5-9B, but train a deployment path using one fresh navigation frame or two manipulation views. Within Arm C, use differentiable token pooling before expensive global attention, preserve local high-resolution skips for native depth/masks, and decode dense geometry from compressed context. Feed Qwen a compact semantic stream plus the existing slot interface; predict action chunks without generating explanatory text.

   Distill from richer multiview observations **during pretraining**. Validate on the student’s actual sparse inputs; a teacher cannot transfer information that those inputs never reveal.

   There is also a concrete implementation opportunity: [_causal_global_step](/scratch/jjyeung/orch_home_distill/spatial_v2/arm_c_loader.py:576) reruns attention over every prefix. A correctly masked causal pass, followed by bounded per-layer caching, can remove repeated work. Unroll training across updates so state remains connected to the losses.

   **364 ms at 16 views does not imply 45.5 ms at two views.** Measure both visual encoders, all Qwen computation, heads, and transfers. Treat 50–100 ms as a stretch target and 150 ms p95 as the deployment gate.

**Three additions to prioritize immediately.**

The two-hour tests below start with implemented candidates and staged, source-disjoint train/dev data. They are falsification probes, not promises that full 9B policy training or the official rollout suites fit in two hours. Use a 1,000-step cap and a fixed wall-clock cap; report the actual steps. Insufficient throughput makes a probe inconclusive.

1. **First: intervention supervision plus geometrically structured slots — Stage-1B → Stage-2 → Stage-3.**

   **Implementation:** extend `native_slots.py` with scalar/vector fields and full covariance; add soft slot matching and intervention losses in `losses.py`; construct exact paired examples in `stage2_data.py`. Keep `native_depth.py`’s single focal correction and shared scale. Stage-3 trains paired direct answers rather than tool traces.

   **Two-hour test:** 15 minutes to validate transformations and gradients; 60 minutes of matched adapter/slot training with versus without intervention supervision; 30 minutes on 200 held-out scene pairs; 15 minutes for causal ablations. Include physical rendered viewpoint changes, gauge changes, and truth-changing object swaps. Score jointly correct answers, cross-view identity, transformed 3D error, and geometry retention. A coordinate-only transformation test is insufficient.

   **Kill criterion:** reject the addition to the immediate recipe if it fails either **20% lower transformed-position error** or **+10 pp both-twins-correct**, or loses more than **1 pp ordinary QA / depth d1**. If correctly matched slot interventions do not alter relevant outputs, the interface has not established causal use.

2. **Second: high-resolution proposals plus relational instance competition — Stage-1B → Stage-2.**

   **Implementation:** modify `HighResRGBStem` and `GeoControlSlots` so fine RGB evidence participates before `box_head`; add soft background-aware competition, cross-view correspondence, and relation-conditioned target weights. Preserve the 32-slot count and differentiable sampling.

   **Two-hour test:** 15 minutes for coordinate/mirror checks; 60 minutes of equal-budget training against the current proposal path; 30 minutes on 400 held-out examples—100 each of micro-positive, empty, identical-distractor, and ordinary clutter; 15 minutes for error decomposition. Preselect the detection threshold on separate dev data. Report proposal coverage, mask recall, and instructed-instance accuracy separately. Use the reported 62 bowls as a diagnostic reference, not training examples.

   **Kill criterion:** reject if micro-target recall improves by **<15 pp** over the native control, relational instance accuracy improves by **<15 pp**, or empty-frame FPR exceeds **5%**. The 14% SAM-LoRA receipt is motivation, not a substitute for measuring the native baseline. These pilot gains also do not replace the master plan’s stronger release gates.

3. **Third: sparse-view distillation and efficient causal execution — Stage-2, retained through Stage-3 and policy FT.**

   **Implementation:** replace prefix recomputation in `arm_c_loader.py`; add differentiable token pooling and a trained sparse-view path; retain native geometry heads and the same action interface. Extend `fast_eval.py` to load the actual consolidated bundle and time RGB arrival through first executable action.

   **Two-hour test:** 20 minutes for 1/2/8/16-view profiling; 50 minutes of bounded sparse-view distillation; 35 minutes of paired geometry, QA, and action-replay checks; 15 minutes for cold-load, reset, and future-frame perturbation tests. Profile at batch 1 on the deployment GPU, with 100 warm-ups and 500 measured chunks. Preserve action distributions at fixed noise, not merely average action vectors.

   **Kill criterion:** reject the fast variant if it exceeds **150 ms p95**, loses **>1 pp d1**, worsens rotation by **>0.5°** on matched observable pairs, loses **>2 pp QA**, or depends on future observations. Closed-loop degradation remains a later independent kill condition.

   The existing evaluator cannot yet certify this: its [CLI exposes parity/Habitat modes](/scratch/jjyeung/orch_home_distill/spatial_v2/fast_eval.py:413), and the Habitat path [instantiates native heads without loading their trained weights](/scratch/jjyeung/orch_home_distill/spatial_v2/fast_eval.py:326). Treat evaluator support as prerequisite work.

**Expected effects are speculative, non-additive planning ranges—not measured forecasts.** QA ranges refer to targeted slices; VLA ranges are SR percentage points versus matched B1 descendants.

| Addition | Spatial QA | +Cam | d1 / d5 LIBERO | R2R-CE |
|---|---:|---:|---:|---:|
| Structured slots + interventions | +3–6 | +12–20 | +10–20 / 0–3 | +3–6 |
| Fine proposals + relational competition | +3–8 on grounding-heavy slices | +5–12 | +5–15 / 0–3 | +1–4 |
| Sparse-view causal execution | Aim to preserve within 1 pp | Preserve within 2 pp | Preserve within 2 pp | Preserve within 2 pp; test responsiveness separately |

**Defer or kill explicitly.**

- **Defer the learned constraint solver and full physics/contact modeling** until native referents, coordinate handling, and action-gradient paths pass.
- **Kill more stride-14 LoRA as the sole micro-object strategy.** Improve the evidence available to proposals.
- **Kill camera-immunity claims from canonicalization alone**, and pose-jitter labels attached to unchanged RGB as substitutes for actual viewpoint changes.
- **Kill ClickTranslator-based navigation transfer claims**, external serving teachers, hard crop selection, and detached policy geometry paths.
- **Defer RLVR expansion and indiscriminate trace scaling** until intervention tests establish that outputs depend correctly on the slots.
- **Do not spend the primary budget chasing 90→98% d5.** Run the matched **d1/d2 learning curves, 376 zero-demo +Cam episodes, and native-head unseen-building navigation**. Seal one pretrained base before downstream forks; keep heads, calibration, demonstrations, and controllers matched, and report task-/scene-clustered uncertainty.