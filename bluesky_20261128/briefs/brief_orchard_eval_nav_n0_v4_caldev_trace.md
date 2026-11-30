# Lane: `spatial_v2_v11/orchard_eval_nav_n0_v4_caldev_trace` — Leak-Free One-Pass `train_cal_dev` (`84` Eps) Closed-Loop Trace & STOP Calibration on `N0_v4`

> **PREREQUISITE:** `N0_v4` (`gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v4_10pct_s17_k2500/best_bundle`) completed with `TRAIN_COMPLETE`.

## Context
Runs one fast (~15 min) closed-loop Habitat Mesa rollout across all `84` held-out `train_cal_dev` episodes (`5` excluded scenes, zero `val_unseen` contact!) with `TRACE_STOP_CURVE=1`, computing exact offline `SR(tau)` / `SPL(tau)` / `NE(tau)` across both the `stop_prob` grid (`[1e-4..0.95]`) and `pred_rem_dist_m` grid (`[0.25..3.0 m]`). Verifies the `SR >= 25%` gate on `train_cal_dev` BEFORE spending 600-ep `val_unseen_600_s0` evaluation!

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export GCS_CODE_TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst \
       GCS_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v4_10pct_s17_k2500/best_bundle \
       GCS_EVAL_ASSETS_TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval_assets/r2rce_train_cal_dev_eval_assets.tar.zst \
       SPLIT=train_cal_dev \
       TRACE_STOP_CURVE=1 \
       HABITAT_GPU_MODE=mesa \
       LP_NUM_THREADS=8 \
       EVAL_WORKERS=4 \
       MAX_EPISODES=0 \
       RUN_ID=evalhab_N0_v4_best_caldev_trace \
       GCS_DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/evalhab_N0_v4_best_caldev_trace \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/evalhab_N0_v4_best_caldev_trace \
       SBATCH_EXTRA="-J a15_n0v4_cal --time=01:30:00"; \
       bash -s eval_nav' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_n0_v4_caldev_trace_submit.txt`.
2. **Monitor on 1-Minute Cadence Through Workers Ready, Then 5-Minute Cadence (`~15 min` total).**
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!).**
3. **Verify & Report on `COMPLETED 0:0`:**
   - Download `summary.json`, `episodes.jsonl`, and `eval_meta.json` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_n0_v4_caldev_trace/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_nav_n0_v4_caldev_trace.md` with exact `84/84` coverage, `OSR`, `collision_rate`, action distribution (`F/L/R` vs expert `65/18/17`), full `stop_calibration_curve` table (best `tau_prob` SR/SPL/NE and best `tau_rem_dist` SR/SPL/NE), and clear GO/NO-GO recommendation for `N1_v4` + `Spatial-V2 v1.1` Stage-4b!
   - Clean up ALL background shells before returning.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
