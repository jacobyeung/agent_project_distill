# Lane: `spatial_v2_v11/orchard_nav_n1_v4_full2500` — Official Brand-New Stage-4b `N1_v4` (`m544`, `NAV_RECIPE=v4`, `2,500` Steps) on Orchard `4× H100`

> **Do not launch from this brief.** The `m544` tar path it reads on Orchard no longer exists. Launch `N1_v4` from `brief_orchard_nav_n1_v4_full2500_gcs_m544.md`, which stages `m544` from GCS inside the job and writes to the same run id and destination.

## Context
Brand-new experiment (never previously run).
Trains **`N1_v4`** (`m544` naive spatial-QA SFT backbone, heads dropped, artifact SHA verified) under the Astra-audited + SIGBUS-hardened **Nav VLA v4 recipe** (`nav_e2e_code_v4_fsdp2.tar.zst`, sha256 `cc1aefc005f3dfcdc1d916629d2d119968f936561e0463a3685aa5af8a8df78a`, `110/110` dual-env PASS):
- Soft STOP positives `<= 1.0 m` (`5,701` frames), decoupled `stop_head(h)`, `rem_dist_head(h)`, `eps=0.05` label smoothing, natural-prior `1,9,3,3` quota (`1.75×` STOP replay), in-loop held-out `train_cal_dev` validation every `250` steps, `NUM_WORKERS=0` (zero `/dev/shm` usage), `faulthandler`, `30 min` NCCL timeout, AND immediate mid-run GCS upload to attempt-unique immutable `best_snapshots/step_<N>_<uid>/` (`BEST_BUNDLE_READY.json` with recursive hashes last) + anti-regression `best_bundle_pointer.json` + `metrics_live.jsonl` on every new best export!

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Confirm `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst.sha256` matches `cc1aefc005f3dfcdc1d916629d2d119968f936561e0463a3685aa5af8a8df78a` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export GCS_CODE_TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst \
       NAV_RECIPE=v4 \
       ARM=N1 \
       STEPS=2500 \
       SEED=17 \
       RUN_ID=nav_e2e_N1_v4_10pct_s17_k2500 \
       GCS_DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N1_v4_10pct_s17_k2500 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_e2e_N1_v4_10pct_s17_k2500 \
       SBATCH_EXTRA="-J a15_nav_n1v4 --time=14:00:00"; \
       bash -s train_nav' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n1_v4_full2500_submit.txt`.
2. **Monitor on 1-Minute Cadence Through Step 30 AND Watch Step-250 First Held-Out `train_cal_dev` Validation + Mid-Run GCS Snapshot Sync, Then 5-Minute Cadence:**
   - Verify at step 30: `NAV_RECIPE=v4`, `NUM_WORKERS=0`, `72/72` FP32 GDN, `59,111` samples / `56` scenes (`5/5` `EXCLUDE_SCENES`), `5,701` soft-STOP positives, `1,9,3,3` quota, finite losses, VRAM `< 50 GiB`, RSS `< 250/512 GiB`.
   - Verify at step 250: the `[val step=250]` line logs finite metrics with `"is_best": true`, AND the `best_bundle_gcs_sync` event for step 250 reports `"snapshot_ok": true` and `"pointer_ok": true`, AND GCS holds `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N1_v4_10pct_s17_k2500/best_snapshots/step_250_<uid>/BEST_BUNDLE_READY.json` (`<uid>` = the event's `attempt_uid`) and `.../nav_e2e_N1_v4_10pct_s17_k2500/best_bundle_pointer.json` with `"step": 250`. `.../best_bundle/` is published only at completion (after `TRAIN_COMPLETE`), so its absence mid-run is expected and is not a failure.
   - Cleanly roll over the 5-min poller before the 2h shell limit.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!).**
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `run_summary.json`, `metrics.jsonl`, `TRAIN_COMPLETE`, `best_bundle/BEST_BUNDLE_READY.json`, `best_bundle/best_val.json`, and `best_bundle/nav_policy_config.json` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n1_v4_full2500/`.
   - Confirm BOTH `best_bundle/` and `final_bundle/` + `TRAIN_COMPLETE` exist on GCS.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_n1_v4_full2500.md` reporting full `val_history` across steps `250..2500`, `best_val_step`, mid-run GCS sync confirmation, cold-reload parity, `72/72` FP32 GDN, `MaxRSS`, peak VRAM, and elapsed time.
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`, DO NOT launch Stage-2 (`177075`), and DO NOT rerun `N0_v4` (`177653`).**
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
