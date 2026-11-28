# Task: Build & Smoke-Test Native End-to-End `R2R-CE` Navigation VLA Harness (`N0` / `N1` / `Spatial-V2`, Zero Pixel-Click Solver)

**Host / GPU:** `trinity-2-28` GPU `5` ONLY (wrap ALL GPU Python commands in `/data3/shared/scripts/vnice/vnice.sh`, set `CUDA_VISIBLE_DEVICES=5`). **NEVER touch GPUs 0..3 (`mgaur`) or GPUs 4, 6, 7.**
**Workspace:** `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/` (DO NOT edit `/scratch/jjyeung/orch_home_distill/spatial_v2/` — another worker is closing `G0` there).
**Hard Constraints:** Zero deletion (`rm_guard`), zero Git commands, zero broad NFS scans, zero `/data2`/`/home` writes (keep all caches/outputs under `/scratch/jjyeung/`).

## Context & Goal
Both `Test N` (`bluesky_20261128/reports/result_nav_e0_fovfix_da3.md`) and `Astra 6.2` (`bluesky_20261128/reports/astra62_e2e_master_plan_20261128.md` lines 43, 71, 91–92) proved:
- `ClickTranslator` is a confounded proxy (`standoff_m=0.5 m` deadband + overshoot reward).
- **Decisive `G4` Navigation VLA Transfer** MUST train and evaluate a **native end-to-end discrete action/stop head** (`STOP`, `MOVE_FORWARD`, `TURN_LEFT`, `TURN_RIGHT`, plus optional auxiliary polar subgoal regression `(r, sin_theta, cos_theta)`) reading **instruction-conditioned VLM taps (`h_16, h_24`)** directly from ONE frozen-lineage base checkpoint (`N0` = base `Qwen3.5-9B`, `N1` = `step-544`, `V2` = `Spatial-V2`), with **ZERO external geometry/depth/click-solver processes** at fine-tuning or rollout time!
- Target `G4` benchmark: **fixed `10%` `R2R-CE` train subset** -> closed-loop evaluation on **`val_unseen_600_s0`** (using `rand100` for integration smoke only, NEVER tuning!).

## Exact Deliverables
1. **Bounded Discovery of Existing `R2R-CE` Splits, Datasets & `navrun` Code:**
   - Inspect `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/` (to see how `nav_habitat024` + `sam3_capretry_native_v1` IPC and MP3D Habitat scenes are wired on `trinity-2-28`).
   - Locate the existing `navrun` / `R2R-CE` train episodes (`train` split JSON.gz + shortest-path/expert trajectory generator or cached `10%` `R2R-CE` dataset) and `val_unseen_600_s0` manifest (check exact known paths from `work_nav_e0_probe` / `/scratch/jjyeung/` top-level only — NO `find`/`rg` over `/home` or `/data*`!).
   - Verify **zero scene overlap** between `R2R-CE` `train` and `val_unseen_600_s0`, AND verify `0` `R2R-CE` `val_unseen`/`test` scenes appear in our K1/`Spatial-V2` pretraining manifests. Save an immutable split manifest + SHA256 under `work_nav_e2e_vla/manifests/`.
2. **Build Clean Native End-to-End `NavActionHead` + Training & Closed-Loop Rollout Harness (`work_nav_e2e_vla/`):**
   - `nav_dataset.py`: Generates/loads deterministic teacher-forced `R2R-CE` trajectories from the fixed `10%` train subset (using `nav_habitat024` shortest-path oracle offline to render `(rgb_history, instruction, proprio_rel_pose, discrete_action, aux_polar_subgoal)` shards with strict temporal causality `t <= now`, zero future leakage!). Check if pre-rendered `R2R-CE` teacher trajectories already exist on `/scratch` or GCS first so we don't duplicate work!
   - `nav_policy.py`: Single-checkpoint **end-to-end differentiable** `Qwen3.5NavPolicy` supporting identical backbone swap (`base Qwen3.5-9B` `N0`, `step-544` `N1`, and `Spatial-V2` `V2` via clean tap adapter reading `h_16, h_24`), preserving all `48` `GatedDeltaNet` `linear_attn.{A_log, norm.weight}` tensors in strict `fp32`, outputting `logits[4]` (`STOP/FWD/LEFT/RIGHT`) + optional `aux_polar[3]` (`log_r, sin_yaw, cos_yaw`) trained with action CE + aux polar Huber loss.
   - `train_nav_vla.py` + `orchard_train_nav_vla.sh`: Supports both single-GPU `2-28` smoke AND **Orchard `4× H100` `DeepSpeed ZeRO-3 bf16` (`sub_group_size=1e9`, `stage3_gather_16bit_weights_on_model_save=true`, opaque Slurm job name `a15_cot_apnav...`, `/tmp` staging + GCS upload)** matching our proven `vla_libero` `Job 176685` stability recipe!
   - `eval_nav_closed_loop.py`: Real closed-loop Habitat `R2R-CE` evaluator (`nav_habitat024` simulator <-> `sam3_capretry_native_v1` policy server over `/dev/shm` IPC, ZERO oracle clicks, ZERO depth/teacher subprocesses!) reporting `SR`, `SPL`, `OSR`, `NE`, `nDTW`, `SDTW`, collision rate, batch-1 p50/p95 step latency (ms), and per-episode JSONL for scene-clustered bootstrap CIs.
3. **End-to-End Smoke Verification on `trinity-2-28` GPU `5` (`vnice.sh`):**
   - Run unit tests (`pytest work_nav_e2e_vla/test_nav_e2e.py`): split disjointness, strict temporal causality (perturbing frame `t+1` does NOT change action logits at `t`), `action_loss`-only gradient flow back into backbone taps + `fp32` `48`-tensor `GatedDeltaNet` check, zero-external-tool static import check.
   - Run a **real `N0` (`Qwen3.5-9B`) 5-step training smoke + export + cold reload + 5-episode closed-loop Habitat `rand100` rollout smoke** on `2-28` GPU 5, measuring peak VRAM, step time, finite loss, and real batch-1 RGB -> action latency!
4. **Write Report:**
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_nav_e2e_vla_harness.md` with exact asset/split findings, pytest receipts, live GPU 5 train+rollout smoke metrics, and exact ready-to-launch Orchard `N0`/`N1` commands.
