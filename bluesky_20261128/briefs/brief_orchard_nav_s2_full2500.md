# Lane: `spatial_v2_v11/orchard_nav_s2_full2500` — Official Stage-4b Navigation VLA Fine-Tuning (`2,500` Steps) of Sealed `Spatial-V2 v1.1`

> **PREREQUISITE:** Stage-3 (`gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/consolidated_bundle`) sealed and verified.

## Context
Fine-tunes the **exact same sealed `Spatial-V2 v1.1` checkpoint** into a single-checkpoint end-to-end differentiable R2R-CE navigation VLA (`STEPS=2500`, `SEED=17`, `WARMUP_STEPS=100`, `FREEZE_QWEN_VISION=1`, `EXCLUDE_SCENES` `59,111` samples / `56` scenes, `--proprio-mode none`, `1/3/2/2` quota, `r2rce_wall_recovery_v3` `0.18`, `72/72` FP32 GDN, `da3_metric_exported=False`), matching `N0` (`JOB 177444`) and `N1` (`JOB 177539`) in every training hyperparameter and data mix!
Hardware-verified on `JOB 177322` (`10/10` finite steps at `~10.6 s/step` -> `2,500` steps `~7.4 hr`, `MaxRSS 174.5/512 GiB`, cold-reload parity PASS).

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export RUN_ID=nav_s2_v11_10pct_s17_k2500 \
       STEPS=2500 \
       SEED=17 \
       WARMUP_STEPS=100 \
       GCS_S2_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/consolidated_bundle \
       GCS_DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_s2_v11_10pct_s17_k2500 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_s2_v11_10pct_s17_k2500 \
       SBATCH_EXTRA="-J a15_nav2_2500 --time=12:00:00"; \
       bash -s nav_s2' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_s2_v11_full2500_submit.txt`.
2. **Monitor on 1-Minute Cadence Through Step 30, Then 5-Minute Cadence:**
   - Watch `sacct` + GCS live logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - Restart background poller cleanly before any 2h shell limit.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!).**
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `run_summary.json`, `metrics.jsonl`, `TRAIN_COMPLETE`, and cold-reload parity receipt from `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_s2_v11_10pct_s17_k2500/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_s2_v11_full2500/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_s2_full2500.md` confirming `2,500/2,500` finite steps, `59,111` samples / `56` scenes (`5/5` `EXCLUDE_SCENES`), `72/72` FP32 GDN, `da3_metric_exported=False`, cold-reload parity `passed=true`, `final_bundle` sha256 on GCS, `MaxRSS`, peak VRAM, and elapsed time.
   - Clean up ALL background shells before returning.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard.
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
