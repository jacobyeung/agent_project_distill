# Lane: `spatial_v2_v11/orchard_eval_vla_libero_s2_full876` — Official Stage-4a 4-GPU Parallel MuJoCo Closed-Loop Eval (`500` LIBERO-Spatial + `376` LIBERO-Plus `+Cam`)

> **PREREQUISITE:** Stage-4a training (`gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_v11_d5_s0_10k/vla_consolidated_bundle`) completed and verified.

## Context
Evaluates the exported single-checkpoint `Spatial-V2 v1.1` manipulation VLA across ALL `876` closed-loop MuJoCo episodes (`libero_spatial:50` = `500` eps on `LIBERO-master` + `plus_camera:libero_spatial` = `376` pose-free camera-perturbed eps on `LIBERO-plus-main`, `plus_camera_ids` sha256 `9be97c3a...`) in parallel on `4× H100` (`EVAL_WORKERS=4`, `EVAL_WORKER_STAGGER_MODE=ready`, `~1.2 hr`), directly comparable to `B0` (`87.20%` Spatial / `83.24%` `+Cam`) and `B1` (`85.00%` / `53.46%`).

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export RUN_ID=s4_vla2_v11_eval876_w4 \
       EVAL_ONLY_BUNDLE_GCS=gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_v11_d5_s0_10k/vla_consolidated_bundle \
       EVAL_WORKERS=4 \
       EVAL_WORKER_STAGGER_MODE=ready \
       EVAL_CELLS=libero_spatial:50,plus_camera:libero_spatial \
       GCS_OUT_PREFIX=gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_v11_eval876_w4 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/s4_vla2_v11_eval876_w4 \
       SBATCH_EXTRA="-J a15_vla2_ev876 --time=04:00:00"; \
       bash -s vla_libero_s2' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s4_vla2_v11_eval876_submit.txt`.
2. **Monitor on 1-Minute Cadence Through All 4 Workers Ready, Then 5-Minute Cadence:**
   - Watch GCS live logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!).**
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `summary.json`, `eval_summary.json`, and per-cell `episodes.jsonl` from `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_v11_eval876_w4/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s4_vla2_v11_eval876/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_vla_libero_s2_full876.md` verifying `500/500` LIBERO-Spatial + `376/376` LIBERO-Plus `+Cam` (0 duplicates, `nonfinite_action_chunks=0`, `single_checkpoint_verified=true`, `da3_metric_exported=false`, `72/72` FP32 GDN), exact success rates + task-clustered 95% CIs vs `B0` (`87.20%` / `83.24%`) and `B1` (`85.00%` / `53.46%`), pooled batch-1 p50/p95 ms (`<= 150 ms`), `MaxRSS`, and elapsed time.
   - Clean up ALL background shells before returning.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard.
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
