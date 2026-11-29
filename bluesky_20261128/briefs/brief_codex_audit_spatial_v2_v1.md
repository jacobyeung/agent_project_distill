# Independent Read-Only Final Audit of `Spatial-V2 v1.0` (`spatial_v2/`, `63/63` pytest)

You are running an independent, strictly read-only hostile audit of the completed **`Spatial-V2 v1.0`** codebase (`spatial_v2/`, Checkpoint #20) before Orchard `4× H100` Stage-2 training and Stage-4 VLA fine-tuning.

## Artifacts to Inspect Directly
1. Prior audit (`HOLD` on 7 residual items): `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_g0_v3_codex.md`
2. Blue-Sky R4 integration blueprint: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/bs4_spatial_v2_v1_codex.md`
3. `Spatial-V2 v1.0` build & latency report: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/build_spatial_v2_v1.md`
4. Real `10.828B` GPU-7 receipt: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v4_spatial_v2_v1_gpu7_receipt.json`
5. Source & tests: `/scratch/jjyeung/orch_home_distill/spatial_v2/` (`config.py`, `qwen_vision_features.py`, `micro_grounder.py`, `stream_state.py`, `causal_arm_c.py`, `arm_c_loader.py`, `native_depth.py`, `native_slots.py`, `fast_deltanet.py`, `nav_head.py`, `vla_expert.py`, `stage2_data.py`, `data_k1_local.py`, `stage2_model.py`, `train_stage2.py`, `fast_eval.py`, `orchard_stage2_launch.sh`, `tests/test_g0_admission.py`, `tests/test_spatial_v2_v1.py`).

## Mandate (Zero Rubber-Stamping, Source-Backed Only)
1. **Verify ALL 7 residual items from `audit_g0_v3_codex.md`:**
   - Fail-closed `E05 v2` join (canonical excl SHA256, exact `canonical_room`, `crop_k_hash`, `timestamps`, both `frame_ids` & `contact_frames_1idx`)
   - Original `frame_ids` reaching the model (`Frame indices (1-indexed)` prompt + MRoPE temporal axis)
   - Orchard `--gt-root` manifest GT path rebasing (`data_k1_local.py` + `orchard_stage2_launch.sh`)
   - Donor-enabled bundle reload (`scale_donor_loaded`)
   - Boundary-free `eval()` `P0.5` guard
   - Train vs deploy `antialias=True` resize parity
   - Per-subsystem `trained_subsystems` provenance & per-capture parity in `fast_eval.py`
2. **Audit ALL new `Spatial-V2 v1.0` modules (`qwen_vision_features.py`, `micro_grounder.py`, `causal_arm_c.py`, `stream_state.py`, `native_slots.py`, `fast_deltanet.py`, `nav_head.py`, `vla_expert.py::CanonicalContactHead`, `stage2_model.py` L8 boundary):**
   - **Legacy backward compatibility:** When v1.0 flags are off, are 0 extra params allocated and 0 legacy paths altered?
   - **P0.5 zero gold-answer leakage at L8:** Can ANY gold answer token or padding leak through `L0`/`L8` into `QwenMicroGrounder` -> `StructuredSE3ControlSlots` -> `L16`/`L24` -> earlier logits or actions?
   - **`4× H100` FSDP2 safety:** Does `qwen_vision_features.py` (in-place tail LoRA), `micro_grounder.py` (`1D` `sim_logit_scale`), `causal_arm_c.py` (no manual bypass of FSDP-owned blocks!), `native_slots.py` (`StructuredSE3ControlSlots` FP32), `CanonicalContactHead` (FP32 under BF16 autocast), `fast_deltanet.py` (`solve_triangular` autograd-safe, `triton_fwdsub` training-blocked), or `stage2_model.py` introduce ANY rank-dependent collective order, DTensor, or dtype hazard?
   - **Canonical Contact (`vla_expert.py`) & `SE(3)` invariance:** Are there any hidden `.detach()`, unstable covariance eigenvectors, or camera-frame leaks?
   - **Honest Stage-2 Orchard readiness:** Confirm what `orchard_stage2_launch.sh` needs staged on GCS to launch a clean 4×H100 Stage-2 smoke + full run without hitting missing files or OOM.

## Output Format
Start with **Verdict:** ONE of `ADMIT_STAGE2`, `ADMIT_STAGE2_WITH_MINOR_FIXES`, or `HOLD`, followed by:
1. Closure table for all 7 `audit_g0_v3_codex.md` items.
2. Audit table for all new `Spatial-V2 v1.0` modules (`P0` / `P1` / `P2` only, exact `file:line` + minimal repro).
3. Concise `4× H100` Stage-2 launch readiness checklist.
