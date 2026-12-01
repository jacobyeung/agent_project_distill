# Lane: `spatial_v2_v11/orchard_nav_s2_full2500` — Official Stage-4b Navigation VLA Fine-Tuning (`NAV_RECIPE=v4`, `2,500` Steps) of Sealed `Spatial-V2 v1.1`

> **PREREQUISITE:** Stage-3 (`gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/consolidated_bundle`) sealed and verified.

## Context
Fine-tunes the **exact same sealed `Spatial-V2 v1.1` checkpoint** into a single-checkpoint end-to-end differentiable R2R-CE navigation VLA under the Astra-audited **Nav VLA v4 recipe** (`nav_e2e_code_v4_fsdp2.tar.zst`, sha256 `cc1aefc005f3dfcdc1d916629d2d119968f936561e0463a3685aa5af8a8df78a`, `110/110` dual-env PASS): `NAV_RECIPE=v4`, `STEPS=2500`, `SEED=17`, `WARMUP_STEPS=100`, `FREEZE_QWEN_VISION=1`, `EXCLUDE_SCENES` (`59,111` samples / `56` scenes), `5,701` soft-STOP positives (`<= 1.0 m`), decoupled `stop_head(h)` + dense `rem_dist_head(h)`, `1,9,3,3` natural-prior quota, `NUM_WORKERS=0`, `faulthandler`, `30 min` NCCL timeout, in-loop `train_cal_dev` validation every `250` steps with attempt-unique immutable GCS `best_snapshots/step_<N>_<uid>/` + anti-regression `best_bundle_pointer.json`, `72/72` FP32 GDN, `da3_metric_exported=False` — matching `N0_v4` and `N1_v4` in every training hyperparameter and data mix!

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch `174491`/`174492`).
   - Confirm `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst.sha256` matches `cc1aefc005f3dfcdc1d916629d2d119968f936561e0463a3685aa5af8a8df78a`.
   - Confirm the destination `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_s2_v11_v4_10pct_s17_k2500/` is empty before submit (`gcloud_orchard.sh storage ls` matches no objects); an old `best_bundle_pointer.json` there would make the step-250 pointer update refuse.
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export GCS_CODE_TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst \
       NAV_RECIPE=v4 \
       RUN_ID=nav_s2_v11_v4_10pct_s17_k2500 \
       STEPS=2500 \
       SEED=17 \
       WARMUP_STEPS=100 \
       GCS_S2_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/consolidated_bundle \
       GCS_DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_s2_v11_v4_10pct_s17_k2500 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_s2_v11_v4_10pct_s17_k2500 \
       SBATCH_EXTRA="-J a15_nav2_v4 --time=14:00:00"; \
       bash -s nav_s2' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_s2_v11_v4_full2500_submit.txt`.
2. **Monitor on 1-Minute Cadence Through Step 30 AND Watch Step-250 First Held-Out `train_cal_dev` Validation + Mid-Run Snapshot Sync, Then 5-Minute Cadence:**
   - Watch `sacct` + GCS live logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`. At step 250: judge the step-250 `best_bundle_gcs_sync` event (`"snapshot_ok": true`, and `"pointer_ok": true` when the destination was empty at submit) and the immutable `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_s2_v11_v4_10pct_s17_k2500/best_snapshots/step_250_<uid>/BEST_BUNDLE_READY.json` (`<uid>` = the event's `attempt_uid`). Do not judge `.../best_bundle_pointer.json` by its step: it moves only when a later validation is better, so it legitimately stays at an earlier step when a later validation is not better, and it may already name a later step when read late. `"pointer_regression_refused": true` means the destination was not empty at submit; the snapshot stays valid and training continues; report it. `.../best_bundle/` appears on GCS only after `TRAIN_COMPLETE`, so its absence mid-run is not a failure.
   - Restart background poller cleanly before any 2h shell limit.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!).**
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `run_summary.json`, `metrics.jsonl`, `TRAIN_COMPLETE`, `best_bundle/BEST_BUNDLE_READY.json`, `best_bundle/best_val.json`, and `best_bundle_pointer.json` from `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_s2_v11_v4_10pct_s17_k2500/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_s2_v11_v4_full2500/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_s2_full2500.md` confirming `2,500/2,500` finite steps, full `val_history` across steps `250..2500`, `best_val_step`, `59,111` samples / `56` scenes (`5/5` `EXCLUDE_SCENES`), `72/72` FP32 GDN, `da3_metric_exported=False`, cold-reload parity `passed=true`, `best_bundle` + `final_bundle` sha256 on GCS, `MaxRSS`, peak VRAM, and elapsed time.
   - Clean up ALL background shells before returning.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard.
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
