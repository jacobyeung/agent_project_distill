# Lane: `spatial_v2_v11/orchard_nav_s2_smoke10` — Brand-New Orchard `4x H100` Stage-4b `Spatial-V2` Navigation Bridge 10-Step Hardware Smoke

## Goal
Hardware-verify `work_nav_e2e_vla/orchard_nav_s2_launch.sh` + `work_nav_e2e_vla/spatial_v2_nav_bridge.py` (`SpatialV2NavPolicy` cold-loading our verified Stage-3 bundle `gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_smoke10/consolidated_bundle`, Carbon P0-1 DA3 src/deps staging, `r2rce_train_10pct_s0` + `r2rce_wall_recovery_v3`, `EXCLUDE_SCENES` filtering, FSDP2 `torch 2.6.0+cu124` + `transformers 5.3.0`, `72/72` FP32 GatedDeltaNet + FP32 rotary `inv_freq`, `da3_metric_exported=False`, cold-reload parity, and fail-closed GCS upload) on Orchard `4x H100` (`advanced`) for `STEPS=10`.

This is a **brand-new hardware smoke test** (never previously launched; Stage-2 `177075` rerun stays strictly untouched/held).

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export RUN_ID=nav_s2_v11_smoke10_r1 \
       STEPS=10 \
       SEED=17 \
       WARMUP_STEPS=3 \
       GCS_S2_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_smoke10/consolidated_bundle \
       GCS_DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_s2_v11_smoke10_r1 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_s2_v11_smoke10_r1 \
       SBATCH_EXTRA="-J a15_nav2_sm10 --time=02:00:00"
       bash -s nav_s2' < /scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_s2_smoke10_submit.txt`.
2. **Monitor on 1-Minute Cadence via GCS Live Logs + `squeue`/`sacct`:**
   - Poll `squeue`/`sacct` at most once per minute AND inspect live `.out`/`.err` logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage cat gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_s2_v11_smoke10_r1/job_<ID>.{out,err}`.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull the full GCS live `.out`/`.err` + `sacct`, diagnose the exact root cause, write the failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `run_summary.json`, `metrics.jsonl`, `TRAIN_COMPLETE` (and cold-reload receipt if present) from `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_s2_v11_smoke10_r1/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_s2_smoke10/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_s2_smoke10.md` covering:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. Live-log mirror verified (`job_<ID>.out` & `.err` in GCS).
     3. Carbon P0-1 DA3 src/deps staging + preflight (`addict`, `depth_anything_3.cfg`) + `EXCLUDE_SCENES` (`5` scenes filtered) + `r2rce_wall_recovery_v3` mix verified.
     4. `10/10` finite steps (`sec/step`, loss trend, peak GPU VRAM, `72/72` FP32 GatedDeltaNet, `da3_metric_exported=False`, ETA for `2,500` steps).
     5. Cold-reload parity + fail-closed GCS bundle upload verified (`gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_s2_v11_smoke10_r1/`).
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries** on failure.
- **ZERO writes to Orchard `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
