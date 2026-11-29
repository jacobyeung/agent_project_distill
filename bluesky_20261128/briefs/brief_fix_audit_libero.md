# Lane: `spatial_v2_v11/fix_audit_libero` — Remediate All Stage-4a LIBERO P0 & P1 Findings from Astra-6.2 Audit

## Source Audit
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_spatial_v2_v11_codex.md` lines 21–42 & 81–90 first.
Also inspect `/scratch/jjyeung/orch_home_distill/work_vla_libero_s2/` and (read-only) `/scratch/jjyeung/orch_home_distill/work_bs4_canonical_contact/` and `/scratch/jjyeung/orch_home_distill/spatial_v2/vla_expert.py`.

## Scope (ONLY `work_vla_libero_s2/` — NEVER edit `spatial_v2/` or `work_nav_e2e_vla/`!)

## Exact Required Fixes (All Inside `work_vla_libero_s2/`)
1. **P0 #5 — Fix Robot-Base vs Geometry-Frame Subtraction Without Simulator Extrinsics (`train_spatial_v2_libero.py`, `eval_spatial_v2_libero.py`):**
   - Audit finding: When `world_to_base_T=None` (pose-free deployment), slot centers remain in the model's geometry frame, yet `_extract_canonical_slot_inputs` treats them as `slot_pos_base` and subtracts robot-base EEF proprioception (`eef_pos_base`).
   - Fix cleanly INSIDE `work_vla_libero_s2/` (zero simulator GT at inference!):
     - Add a lightweight, end-to-end differentiable `LearnedGeoToBaseSE3Aligner` (in FP32/FP64 inside the LIBERO policy wrapper in `train_spatial_v2_libero.py` / helper module `work_vla_libero_s2/geo_to_base.py`) that predicts an `SE(3)` rigid transform (`R` via Gram-Schmidt 6D rotation + translation `t`) from the dual-view visual/slot summary + robot proprio `eef_pos_base` when `world_to_base_T is None` (zero simulator extrinsics!), transforming `slot_pos_geo -> slot_pos_base_hat` BEFORE `CanonicalContactHead` computes `r_target_hat = slot_pos_base_hat - eef_pos_base`.
     - Supervise it end-to-end through `CanonicalContactHead`'s contact loss (using offline demo `r_target_base` targets) + optional consistency across views, and explicitly assert/log whether `geo_to_base_mode="learned_se3"` vs `"calibrated_T"` (never silently passing raw geometry-frame coordinates as `slot_pos_base`!).
     - Ensure `LearnedGeoToBaseSE3Aligner` and `CanonicalContactHead` are explicitly protected in **FP32** under FSDP2 (audit P1: contact network fell under BF16 root policy!) and serialized cleanly in the LIBERO checkpoint with `0.0` cold-reload parity.
2. **P1 — Fix Per-Rank Metric Filtering All-Reduce Collective Hazard (`train_spatial_v2_libero.py:710–728`):**
   - Replace per-rank filtering of nonfinite metrics before all-reduce with a **fixed-length metric schema** + validity count tensor reduced identically on all ranks (eliminating any rank-specific vector length mismatch or NCCL/Gloo hang!).
3. **P1 — Fail-Closed `d5_s0` Subset & Tokenizer Loading + Adjacent-Frame Velocity Parity (`libero_contact_dataset.py`, `train_spatial_v2_libero.py`, `eval_spatial_v2_libero.py`):**
   - `libero_contact_dataset.py`: When a real training/subset run specifies `subset_json` (or `d5_s0` mode), **FAIL CLOSED** if `subset_json` is missing or cannot match exact demo IDs (never silently degrade to "first five" demos!). Allow tiny synthetic/unit-test slicing ONLY behind an explicit `allow_synthetic_subset=True` test flag.
   - `train_spatial_v2_libero.py` & `eval_spatial_v2_libero.py`: **FAIL CLOSED** if tokenizer is missing in real (non-tiny) mode (never silently substitute surrogate tokenizer IDs!).
   - `eval_spatial_v2_libero.py`: Compute EEF velocity consistently with training (`libero_contact_dataset.py:186–198` uses adjacent-frame delta `dt=1` step), NOT between multi-step action-chunk replans! Record per-step EEF history inside the simulator rollout loop so `eef_vel` at replan time equals `eef_t - eef_{t-1}` (exact train/eval parity!).
   - `eval_spatial_v2_libero.py`: Explicitly verify and log the imported `libero` package root path + exact task suite / episode IDs for both ordinary `LIBERO-Spatial` (`500` eps) and `LIBERO-Plus +Cam` (`376` eps) so both processes are provably bound to the intended benchmark installation (`LIBERO-master` vs `LIBERO-plus-main`).
   - Also check `eval_spatial_v2_libero.py` passes explicit `allow_full_prompt_slots=True` ONLY for verified prompt-only inference calls to `forward_unified` (matching the new P0 #1 fail-closed default in `stage2_model.py`!).
4. **Tests & Verification:**
   - Update `work_vla_libero_s2/test_vla_libero_s2.py` to test ALL fixes above:
     - `LearnedGeoToBaseSE3Aligner` pose-free (`world_to_base_T=None`) forward, gradient flow, FP32 protection under 2-rank CPU FSDP2, and `0.0` cold-reload parity.
     - Fixed-schema all-reduce with rank-0 having a `NaN` metric and rank-1 finite (verifies zero hang and exact valid-count mean!).
     - Fail-closed missing `subset_json` and missing tokenizer assertions.
     - Adjacent-frame EEF velocity parity helper unit test.
   - Sync ONLY modified/created files in `work_vla_libero_s2/` to `trinity-2-28.ib` via `.ib` tar pipe.
   - Run `pytest -q /scratch/jjyeung/orch_home_distill/work_vla_libero_s2/test_vla_libero_s2.py` on `trinity-2-28.ib` (`CUDA_VISIBLE_DEVICES=""`) using `/scratch/jjyeung/envs/p1cpu/bin/python` until **100% PASS**.
   - Run `bash -n /scratch/jjyeung/orch_home_distill/work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`.
   - Report back in <= 15 lines with exact changed files, test pass count, and `bash -n` status.

## Hard Constraints
- NEVER edit `spatial_v2/` or `work_nav_e2e_vla/`.
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER touch GPUs on `trinity-2-28` (`CUDA_VISIBLE_DEVICES=""`).
