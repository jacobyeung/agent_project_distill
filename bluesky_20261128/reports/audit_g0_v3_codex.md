**Verdict: `HOLD`**

The remediation fixes several substantial defects, but does **not** close every admission requirement. The v2 join accepts contradictory evidence, sampled frame identities do not reach the model, and deployment/data portability remains incomplete.

“Closed” below means supported by source and inspected tests; it does not imply an independently rerun four-GPU experiment.

| Item | Closure |
|---|---|
| Blocker 1 / P0.2 — frontend and initialization | **CLOSED.** Native launcher route, strict delta loading, and pre-frontend initialization guard are present. |
| Blocker 2 — Orchard data staging | **PARTIAL.** Explicit staging/CLI flags exist; embedded GT paths remain unresolved. |
| Blocker 3 / P0.6 — exact join | **OPEN.** New v2 route bypasses required correspondence checks; adversarial inputs were accepted. |
| Blocker 4 / P0.7 — privileged prose | **CLOSED for v2.** Student encoding uses prompt plus canonical answer; teacher prose is excluded and template `<think>` stubs are stripped. |
| Blocker 5 / P0.5 — answer leakage | **PARTIAL.** Contradictory masks cannot override labels; boundary-free evaluation still admits every token. |
| P0.4 — protected precision | **CLOSED.** Both rotary buffers are protected; convolution ownership and FP32-master training are implemented. |
| P0.8 — portable bundle | **PARTIAL.** Native weights/config reload is supported; donor-enabled reconstruction fails, and clean Orchard execution remains unverified. |
| P1.1 — streaming causality | **Source fix supported.** Prefix tap heads and finite-state timestamp guards are present; tests exercise tiny models. |
| P1.2–P1.3 — depth identity and anchors | **CLOSED.** Saturated native depth is decomposed again; finite masked height aggregation is implemented. |
| P1.4 — GaugeTwin | **PARTIAL.** Temporal label masking and seam checks are fixed; training still returns only the transformed sample. |
| P1.5 — preprocessing | **PARTIAL.** Invalid-view extrema are fixed; training/deployment resize parity remains false. |
| P1.7 — VLA | **CLOSED.** Explicit `t_goal` reaches training loss; missing real VLA targets are rejected. |
| P1.9 — silent configuration | **PARTIAL.** Dead donor stub removed; enabled donor cannot survive consolidated reload. |
| P1.10 — trained-head evaluation | **PARTIAL.** Zero-step bundles are distinguished, but training provenance remains model-wide and parity remains aggregate-only. |
| P0.1, P0.3, P1.6, P1.8 | **Remain closed** within their stated tokenizer, geometry precision, decoder-parity, and covariance scopes. |

| FSDP2 hazard | Verification |
|---|---|
| Collective order | Fixed module-call sequence in native/tiny trunks; two-rank receipt exercises **tiny** asymmetric batches. |
| Fused `conv1d` unsharding | Convolution belongs to the enclosing `linear_attn` group; simulated fused-kernel test checks a gathered tensor. |
| FP32 masters at `1e-5` | Trainer retains FP32 storage; receipts show nonzero sampled updates. |
| Single-seed initialization | Identical seed before construction/sharding; rank offset afterward. |
| Cross-rank losses | Trainer reduces logged metrics across ranks. |
| Gather/export | All ranks gather; launcher requests export. Data relocation and bundle reconstruction issues remain below. |

Verified residual issues:

1. **The new join is not fail-closed.** At [stage2_data.py:455](/scratch/jjyeung/orch_home_distill/spatial_v2/stage2_data.py:455), the v2 route never compares crop hashes or timestamps. Room-key sets share the already-matching capture identity, and exclusion hashes are only format-checked unless an expected hash is supplied—which the dataset does not supply.

   **Executed repro:** copying real shard row 1 and independently setting `crop_k_hash="WRONG"` with `timestamps=[NaN]`, `canonical_room="scannet/scene9999"`, or `exclusion_sha256="0"*64` still succeeds. Setting `frame_ids=[0]` and `contact_frames_1idx=[99]` returns `(0,)`, because [stage2_data.py:684](/scratch/jjyeung/orch_home_distill/spatial_v2/stage2_data.py:684) prioritizes `frame_ids`. Generating a new hash from sampled inputs does not verify teacher correspondence.

2. **Original frame numbers are lost before inference.** [stage2_data.py:1605](/scratch/jjyeung/orch_home_distill/spatial_v2/stage2_data.py:1605) emits sampled `frame_ids`, but [train_stage2.py:914](/scratch/jjyeung/orch_home_distill/spatial_v2/train_stage2.py:914) does not pass them, and `forward` never reads `batch["frame_ids"]`.

   **Minimal condition:** real shard line 22 asks about anchor frames **17 and 32**. Sampling retains their images among 16 views without supplying their original-number mapping or rewriting the question. Changing only `batch["frame_ids"]` cannot affect model computation. The receipt checks frame inclusion, not this grounding requirement.

3. **Staging the real manifest unchanged still fails on Orchard.** [orchard_stage2_launch.sh:139](/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_stage2_launch.sh:139) extracts the archive without rebasing manifest GT paths; [data_k1_local.py:254](/scratch/jjyeung/orch_home_distill/spatial_v2/data_k1_local.py:254) checks those paths literally.

   **Verified condition:** all **300** GT paths in the supplied manifest are absolute Trinity paths. Extracting its data under `/tmp` does not satisfy them. A correctly relocated manifest/archive is not demonstrated by these receipts.

4. **Donor-enabled bundles cannot reload.** [stage2_model.py:1747](/scratch/jjyeung/orch_home_distill/spatial_v2/stage2_model.py:1747) creates the donor parameter only when a checkpoint is supplied. [train_stage2.py:391](/scratch/jjyeung/orch_home_distill/spatial_v2/train_stage2.py:391) ignores exported `scale_donor_loaded` and reconstructs a disabled donor before strict loading.

   **Executed component repro:** load donor value `0.35`, then restore its state into the disabled reconstruction: `Unexpected key(s) ... "log_gamma_donor"`. The new test checks donor loading but never its export/reload.

5. **Boundary-free evaluation still permits the original slot leak.** [stage2_model.py:2228](/scratch/jjyeung/orch_home_distill/spatial_v2/stage2_model.py:2228) guards only training.

   **Executed repro:** `_resolve_prompt_only_mask([prompt|gold], ..., labels=None, prompt_attention_mask=None, is_training=False)` returns all `True`. Normal labeled training is protected; packed teacher-forced evaluation is not.

6. **Deployment resizing differs materially from training.** Training uses PIL bilinear resizing at [data_k1_local.py:366](/scratch/jjyeung/orch_home_distill/spatial_v2/data_k1_local.py:366); deployment uses tensor bilinear interpolation without antialiasing at [stage2_model.py:3165](/scratch/jjyeung/orch_home_distill/spatial_v2/stage2_model.py:3165).

   **Executed repro:** a 128×128 checkerboard resized to 112×112 differs by **0.200684** maximum absolute unit-RGB value. Existing tests compare against tensor interpolation, not the training loader.

7. **Two prior claims remain narrower than advertised.** [stage2_data.py:1616](/scratch/jjyeung/orch_home_distill/spatial_v2/stage2_data.py:1616) replaces the original sample with its augmentation; enabling GaugeTwin does not yield a matched pair. At [fast_eval.py:384](/scratch/jjyeung/orch_home_distill/spatial_v2/fast_eval.py:384), one LM-only optimizer step with frozen geometry heads still qualifies as `heads_trained=True`. The test itself merely assigns `optimizer_steps=1`; aggregate-only parity at `fast_eval.py:108` is unchanged.

The GPU receipt uses **world size 1**, freezes the LM except layer 30, and reloads in a fresh process that retains Trinity source access. Its 28.684 GiB peak therefore does not establish full-training four-H100 memory requirements or clean-host portability.

This pass made no writes or GPU launches. Python/shell syntax checks, two isolated existing geometry/covariance test bodies, and the in-memory repros above completed. Broader test/tokenizer imports stopped because Torch required writable temporary storage; I do not claim an independent full-suite rerun.