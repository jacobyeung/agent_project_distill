# Spatial-V2 Unified End-to-End `G0` Base Codebase — Verified Admission Report

**Verdict: `G0 = PASS`** (all Astra 6.2 Blockers A–D resolved, `29/29` unit & admission tests passing, real-weights `Arm C` Step-0 & Step-1,000 exact bit-level parity on `K1-heldout` `n=53`, real-`Arm C` BF16 GPU-4 gradient/finite-diff/VRAM/latency receipts verified, offline consolidated export & cold reload verified with zero external tools and zero `da3_metric` ViT at deployment).

---

## 1. Blocker A–D Verification Receipts

### Blocker A — Unmodified `Arm C` Loader, Strict Key Manifest, Zero Silent Fallback & Exact Parity
- **Implementation**: `spatial_v2/arm_c_loader.py` (`ArmCPretrainedTrunk`, `ArmCLoadManifest`, `CalibratedPositionGetter`), `spatial_v2/stage2_model.py` (`ArmCNativeFrontend`, `DA3NestedBridge` with `allow_compact_fallback=False`), `spatial_v2/fast_eval.py`.
- **Read-only preservation**: `spatial_v2/stage1a_arm_c.py` and `spatial_v2/train_arm_c.py` are untouched.
- **Strict key verification**: `1,247 / 1,247` required `da3nested-giant-large` pretrained keys loaded (`missing=0, unexpected=0`; SHA256 `8899faf998dedbc230261ab736fa57015280727399429122d44d4f9e7aac2ddd`). Only the 6 unused official DA3 `output_conv2_aux.{1,2,3}.2.{weight,bias}` keys absent from `model.safetensors` are explicitly allowlisted; any other missing/unexpected key raises `RuntimeError`.
- **Delta verification (`ckpt_step_001000.pt`)**: SHA256 `f4d68bb0fdbc4e4ffe0553460890f376b28e4c719fa3627f66fb79225018df3a`, `127` delta keys strictly mapped (`blocks.36..39`, `vit.norm`, `cam_dec`, `pose_head`, `depth_head`), `30` `vlm_bridge.*` keys explicitly classified as deferred; unknown or shape-mismatched keys raise `RuntimeError`.
- **Real-Weights `K1-heldout` (`n=53 × 16` views, RTX 6000 Ada GPU 4, `vnice.sh`)**:

| Checkpoint | Receipt | `rot_med` (pred / ref / diff) | `rot<15°` | `trans_dir` | `AbsRel` | `si_AbsRel` | `δ1` (pred / ref / diff) | `grav` (pred / ref) | `FoV%` | Parity |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| Step 0 (base DA3) | `g0_receipts/arm_c_step0_parity.json` | `9.9636° / 9.9636° / 0.0000°` | `86.37%` | `11.66°` | `0.1197` | `0.0748` | `91.600% / 91.604% / 0.0045 pp` | `9.480° / 9.480°` | `13.20%` | **PASS** |
| Step 1,000 (`Arm C`) | `g0_receipts/arm_c_parity_53.json` | `7.6370° / 7.6370° / 0.0000°` | `92.37%` | `9.48°` | `0.0909` | `0.0692` | `95.376% / 95.376% / 0.0001 pp` | `4.534° / 4.534°` | `5.07%` | **PASS** |

- **Habitat `E0` `90°` FoV Probe (`100` frames, `20` episodes, `da3_metric_exported=false`)** — `g0_receipts/habitat_e0_fov.json`:
  - Deployable `Arm C` Step-1,000 trunk + untrained init `NativeMetricDepthHead` (`si_absrel = 0.1561`): single focal scaling (`fovfix`, median ratio `1.0905`) improves `absrel` `0.4181 → 0.3896`, `δ1` `12.60% → 17.39%`, `δ2` `36.50% → 43.15%`, `median_scale_ratio` `0.585 → 0.621` at `p50 = 97.78 ms`, `p95 = 102.87 ms`, `5.47 GiB` VRAM.

---

### Blocker B — End-to-End Native Geometry, `GeoControlSlots`, Differentiable VLA & Full Gradient Flow
- **Implementation**:
  - `spatial_v2/native_depth.py`: `NativeMetricDepthHead` (depth shape/shift/scale + 4D rigidity/flow, zero `da3_metric` ViT), `NativePoseScaleGravityHead` (SE(3) residual, `+Z`-up gravity, single focal scaling `z_K = z_0 · (|f_x|/W)/(|f_{x,\text{pred}}|/W)`, `ScaleAnchor`, anisotropic signed-`f_x` unprojection & Plücker rays, `no_weight_decay_parameters()`).
  - `spatial_v2/native_slots.py`: `GeoControlSlots` (`K=32`: slot 0 camera/scale/gravity + 31 entities; high-res RGB stem + differentiable `28×28` masklet sampling + multiscale full-frame context + 3D/4D lift + causal streaming state update), `GatedSlotCrossAttention` (zero-init gate at LM layers `16` & `24`).
  - `spatial_v2/vla_expert.py`: `QwenOFTHead`, `FlowExpert` (`ca_gate_init`), `NavActionHead`, `ActionDistributionOutput`.
  - `spatial_v2/stage2_model.py`: explicit `Qwen3_5TextModel` layer loop keeping `GatedSlotCrossAttention` and tap capture outside `GradientCheckpointingLayer.__call__` (zero `CheckpointError` and zero `lm.state_dict()` key changes); `SpatialV2` unified alias (`from_unified_config`, `forward_unified`).
- **Real-Weights `Arm C` (`1.214B` total / `141.2M` trainable, `da3_metric_exported=false`) GPU-4 Receipts** — `g0_receipts/gpu4_real_arm_c_admission.json` (real `arkitscenes/41069175` RGB):
  - **`action_loss`-only gradient norms** (every live component finite & non-zero across all 3 heads):
    - `qwen_oft`: `block36=0.0741`, `block39=0.0187`, `vit.norm=0.0024`, `cam_dec=0.6169`, `native_depth=0.5247`, `native_pose=0.1843`, `rgb_stem=0.5348`, `box_head=0.0976`, `masklet_conv=0.0350`, `vla_head=4.3630`.
    - `flow_expert`: `block36=0.0231`, `block39=0.0187`, `cam_dec=0.7389`, `native_depth=0.8792`, `native_pose=0.2211`, `geo_slots=0.0568`, `vla_head=10.2791`.
    - `nav_head`: `block36=0.8410`, `block39=0.2708`, `cam_dec=11.6694`, `native_depth=11.4254`, `native_pose=2.6198`, `geo_slots=25.0865`, `vla_head=29.3233`.
  - **Central finite-difference checks (`ε=1e-3`, `qwen_oft`)**:
    - `native_depth.scene_scale_head`: autograd `-0.001290` vs FD `-0.001289` (`0.08%` rel err)
    - `native_depth.flow_head`: autograd `+0.002552` vs FD `+0.002559` (`0.28%` rel err)
    - `native_pose.delta_xi_head`: autograd `-0.000799` vs FD `-0.000793` (`0.72%` rel err)
    - `geo_slots.box_head`: autograd `-0.003937` vs FD `-0.003934` (`0.08%` rel err)
    - `geo_slots.masklet_conv`: autograd `-0.000183` vs FD `-0.000183` (`0.36%` rel err)
  - **Real-RGB `16 × 280 × 280` BF16 + `AdamW` training profile (1× RTX 6000 Ada)**: peak VRAM **`19.961 GiB`**, steady step **`385.7 ms`** (`403.3 / 384.3 / 387.1 ms`).
  - **Batch-1 RGB → geometry → slots → action inference latency (RTX 6000 Ada)**:
    - `N=1`: **`p50=50.38 ms`, `p95=50.46 ms`** (`12.43 GiB`)
    - `N=4`: **`p50=82.08 ms`, `p95=83.57 ms`** (`12.83 GiB`)
    - `N=8`: **`p50=141.06 ms`, `p95=144.07 ms`** (`13.49 GiB`)
    - `N=16`: **`p50=292.29 ms`, `p95=293.45 ms`** (`13.80 GiB`)
- **Full 32-layer Qwen3.5 `qa_loss`-only & `action_loss`-only gradient flow** (with `gradient_checkpointing=True`): verified across `Arm C` tail, native depth/scale/flow, native pose/gravity, mask sampler, `GeoControlSlots`, bridge, and LM layers/taps in `test_g0_admission.py`.

---

### Blocker C — Gate-0 Exact Identity, 48-Tensor `GatedDeltaNet` `fp32` Invariant & Consolidated Offline Export
- **Implementation**:
  - `spatial_v2/stage2_model.py`: `_snapshot_fp32_protected_tensors()` / `_restore_fp32_protected_tensors()` in `to()`, `bfloat16()`, `half()`, and `load_state_dict()` preserve all 23 bits of `fp32` mantissa on all `48` `linear_attn.{A_log, norm.weight}` tensors AND `rotary_emb.inv_freq` (preventing bf16 mantissa truncation during `.bfloat16()` casts).
  - `spatial_v2/train_stage2.py`: `export_consolidated_bundle` (all-rank FSDP2/DDP-safe gather, shared-storage detach, zero-`da3_metric` guard, `model_consolidated.safetensors` + `model_config.json` + `dtype_manifest.json` + `tokenizer/`) and `cold_load_consolidated_bundle` (`HF_HUB_OFFLINE=1`, SHA256 verification, strict load, 48-tensor `fp32` verification).
- **Verified Receipt** — `g0_receipts/qwen35_export_coldload_receipt.json`:
  - Gate-0 parent logit parity (fp32): max abs diff **`0.0`** (`<= 1e-5`); perturbed `rgb_da3` diff **`0.0`**.
  - `48`-tensor `GatedDeltaNet` `fp32` count: `init=48`, `after_bfloat16=48`, `after_adamw_step=48`, `after_cold_reload_offline_fp32=48`, `after_cold_reload_offline_bf16=48`.
  - Exported bundle: `864` tensors, **`0`** `da3_metric` keys, `requires_teacher_files=false`, `external_tool_calls_at_inference=false`.
  - Cold-reload offline (`HF_HUB_OFFLINE=1`, zero teacher files) logit parity: max abs diff **`8.64e-7`** (`<= 1e-5`).

---

### Blocker D — Strict Data Joins, Physical Privileged Token Removal, Gauge Twins & Streaming Causality
- **Implementation**: `spatial_v2/stage2_data.py` (`ExactJoinKey`, `verify_exact_trace_join`, `compute_crop_k_hash`, `strip_privileged_text`, `assert_no_privileged_tokens`, `apply_gauge_twin`, `make_gauge_twin_pair`, `encode_e05_epistemic_trace`), `spatial_v2/native_slots.py` (per-view causal prefix state blending).
- **Verified behaviors**:
  - Refuses surrogate tokenizer by default (`allow_surrogate_tokenizer=False`), rejects truncated answers (`reject_truncated_answer=True`), physically strips `<geo>`, `<tool_response>`, `<tool_obs>`, `<gt_box>`, `<teacher_tag>`, `visible_targets`, `box_1000`, and `teacher_trace` before tokenization, checks exact `(capture, frame_ids, crop_k_hash, instance_id, timestamps)` join, and falls back to geometry-only (`has_lm_target=False`, all labels `-100`) instead of borrowing another room's trace.
  - Gauge-twin pairs (`intrinsics`, physical reflection & signed-`f_x` `mirror`, `reversal`, `reference_change`) preserve exact anisotropic unprojection.
  - Streaming causality: prefix frames `0..t` produce identical depth, pose, slot tokens, and LM logits regardless of future frames `t+1..N-1` (verified both fresh and with carried `prev_slot_state`).

---

## 2. Full Automated Test Suite (`29 / 29 PASSED`)

Executed after final edits (`OMP_NUM_THREADS=4 /scratch/jjyeung/envs/p1cpu/bin/python -m pytest -v ...`, `26.25 s`):
- `spatial_v2/tests/test_g0_admission.py`: **8/8 PASSED** (`test_action_loss_only_full_gradient_flow`, `test_qa_loss_only_full_gradient_flow`, `test_gate_zero_parent_logit_parity`, `test_48_deltanet_fp32_load_forward_export_reload`, `test_strict_join_and_no_privileged_tokens`, `test_focal_scaling_and_anisotropic_unproj_parity`, `test_streaming_causality`, `test_no_silent_fallback_and_registry_unified_contract`)
- `spatial_v2/tests/test_stage2.py`: **4/4 PASSED**
- `spatial_v2/tests/test_dynamic_4d.py`: **4/4 PASSED**
- `spatial_v2/tests/test_spatial_v2.py`: **9/9 PASSED**
- `spatial_v2/tests/test_stage1a.py`: **4/4 PASSED**

---

## 3. File Map & Receipts

| File | Role |
|---|---|
| `spatial_v2/config.py` | `NativeDepthConfig`, `GeoControlSlotsConfig`, `VLAActionHeadConfig`, `SpatialV2UnifiedConfig`, `FlowExpertConfig.ca_gate_init` |
| `spatial_v2/arm_c_loader.py` | Strict real `Arm C` loader (`ArmCPretrainedTrunk`, `ArmCLoadManifest`, `TinyArmCTrunk`) |
| `spatial_v2/native_depth.py` | `NativeMetricDepthHead`, `NativePoseScaleGravityHead`, `ScaleAnchor`, `apply_single_focal_scaling` |
| `spatial_v2/native_slots.py` | `GeoControlSlots`, `GatedSlotCrossAttention`, `GeoSlotStreamState`, causal streaming |
| `spatial_v2/vla_expert.py` | `QwenOFTHead`, `FlowExpert`, `NavActionHead`, `ActionDistributionOutput` |
| `spatial_v2/stage2_data.py` | Real tokenizer default, physical privileged-token stripping, `ExactJoinKey`, gauge-twin generator |
| `spatial_v2/stage2_model.py` | `ArmCNativeFrontend`, checkpoint-safe layer loop, exact fp32 `GatedDeltaNet`+`inv_freq` preservation, `SpatialV2` unified API |
| `spatial_v2/train_stage2.py` | All-rank consolidated export (`export_consolidated_bundle`) & offline cold load (`cold_load_consolidated_bundle`) |
| `spatial_v2/fast_eval.py` | 1-command fast evaluator (`K1-heldout` parity, Habitat `E0` `90°` FoV `raw`/`fovfix`, batch-1 latency & VRAM) |
| `spatial_v2/tests/test_g0_admission.py` | All mandatory `G0` admission tests (8 tests) |
| `bluesky_20261128/reports/g0_receipts/` | `arm_c_parity_53.json`, `arm_c_step0_parity.json`, `habitat_e0_fov.json`, `gpu4_real_arm_c_admission.json`, `qwen35_export_coldload_receipt.json` |
