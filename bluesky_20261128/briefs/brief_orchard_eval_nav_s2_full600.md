# Lane: `spatial_v2_v11/orchard_eval_nav_s2_full600` — Official Closed-Loop Habitat `val_unseen_600_s0` (600 Episodes) Evaluation of `Spatial-V2 v1.1` Nav VLA

> **PREREQUISITE:** Stage-4b `Spatial-V2 v1.1` navigation training (`gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_s2_v11_v4_10pct_s17_k2500/best_bundle`) completed with `BEST_BUNDLE_READY.json` AND its frozen STOP operating point (`STOP_DECISION_MODE`, `STOP_THRESHOLD`, `STOP_REM_DIST_M`) selected strictly on held-out `train_cal_dev` (zero `val_unseen` contact).

## Context
Runs all `600` closed-loop R2R-CE episodes of `val_unseen_600_s0` across all `11` unseen MP3D scenes in parallel on Orchard `4× H100` (`nav_e2e_code_v4_fsdp2.tar.zst`, `HABITAT_GPU_MODE=mesa`, `LP_NUM_THREADS=8`, `EVAL_WORKERS=4`, `MAX_EPISODES=0`) with byte-identical evaluation protocol to `N0_v4` and `N1_v4`, directly proving whether single-checkpoint `Spatial-V2 v1.1` beats both `N0_v4` and `N1_v4` on unseen indoor navigation (SR, SPL, OSR, NE, nDTW, SDTW, collision_rate, scene-clustered bootstrap 95% CIs, batch-1 p50/p95 ms).

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Confirm `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_s2_v11_v4_10pct_s17_k2500/best_bundle/BEST_BUNDLE_READY.json` (or `best_bundle_pointer.json`) exists via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - Fill in `<MODE>`, `<TAU>`, `<REM_M>` strictly from `receipt_orchard_eval_nav_s2_v4_caldev_trace.md` (NEVER tune on `val_unseen`!).
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export GCS_CODE_TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst \
       GCS_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_s2_v11_v4_10pct_s17_k2500/best_bundle \
       STOP_DECISION_MODE=<MODE> \
       STOP_THRESHOLD=<TAU> \
       STOP_REM_DIST_M=<REM_M> \
       HABITAT_GPU_MODE=mesa \
       LP_NUM_THREADS=8 \
       EVAL_WORKERS=4 \
       MAX_EPISODES=0 \
       SPLIT=val_unseen_600_s0 \
       RUN_ID=evalhab_S2_v11_v4_best_val_unseen_600_s0 \
       GCS_DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/evalhab_S2_v11_v4_best_val_unseen_600_s0 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/evalhab_S2_v11_v4_best_val_unseen_600_s0 \
       SBATCH_EXTRA="-J a15_nav_s2_ev600 --time=03:30:00"; \
       bash -s eval_nav' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_s2_v11_full600_submit.txt`.
2. **Monitor on 1-Minute Cadence Through All 4 Workers Ready, Then 5-Minute Cadence:**
   - Watch GCS live logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!).**
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `summary.json`, `episodes.jsonl`, and `eval_meta.json` from `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/evalhab_S2_v11_k2500_val_unseen_600_s0/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_s2_v11_full600/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_nav_s2_full600.md` reporting exact `600/600` coverage (`0` duplicates, `blank_frames_seen=0`, `da3_metric_exported=false`), SR/SPL/OSR/NE/nDTW/SDTW/collision_rate with scene-clustered 95% CIs, paired deltas vs `N0` and `N1`, action distribution, batch-1 p50/p95 ms, `MaxRSS`, and elapsed time.
   - Clean up ALL background shells before returning.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard.
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
