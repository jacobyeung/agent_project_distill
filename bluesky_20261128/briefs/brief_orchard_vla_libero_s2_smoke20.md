# Lane: `spatial_v2_v11/orchard_vla_libero_s2_smoke20` — Brand-New Orchard `4x H100` Stage-4a LIBERO 20-Step FSDP2 Hardware Smoke

## Goal
Hardware-verify `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh` + `work_vla_libero_s2/train_spatial_v2_libero.py` (`LearnedGeoToBaseSE3Aligner`, `CanonicalContactHead`, `QwenOFTHead`, real Orchard read-only LeRobot `d5_s0` subset, DA3 src/deps staging, FSDP2 `torch 2.6.0+cu124` + `transformers 5.3.0`, single-checkpoint VLA consolidated bundle export, fail-closed GCS upload, and `/proc` GCS live-log mirror) on Orchard `4x H100` (`advanced`) for `STEPS=20` using our verified Stage-3 bundle `gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_smoke10/consolidated_bundle`.

This is a **brand-new hardware smoke test** (never previously launched; Stage-2 `177075` rerun stays strictly untouched/held).

## Exact Procedure
1. **Preflight & Submit IMMEDIATELY (within first 30 seconds!):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh` (ZERO writes on Orchard `/project` or `/home`):
     ```bash
     ssh orchard 'export RUN_ID=s4_vla2_smoke20_r1 \
       SUBSET=d5_s0 \
       STEPS=20 \
       WARMUP_STEPS=5 \
       RUN_EVAL=0 \
       GCS_SEALED_BUNDLE=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_smoke10/consolidated_bundle \
       GCS_OUT_PREFIX=gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r1 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/s4_vla2_smoke20_r1 \
       SBATCH_EXTRA="-J a15_vla2_smk20 --time=02:00:00"
       bash -s vla_libero_s2' < /scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_s2_smoke20_submit.txt`.
2. **Monitor on 1-Minute Cadence via GCS Live Logs + `squeue`/`sacct`:**
   - Poll `squeue`/`sacct` at most once per minute AND inspect live `.out`/`.err` logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage cat gs://cmu-gpucloud-jjyeung/orchard_live_logs/s4_vla2_smoke20_r1/job_<ID>.{out,err}`.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull the full GCS live `.out`/`.err` + `sacct`, diagnose the exact root cause, write the failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `run_summary.json`, `train_log.jsonl`, `action_norm.json`, `proprio_norm.json` from `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r1/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_s2_smoke20/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_vla_libero_s2_smoke20.md` covering:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. Live-log mirror verified (`job_<ID>.out` & `.err` in `gs://.../orchard_live_logs/s4_vla2_smoke20_r1/`).
     3. Import preflight (`torch 2.6`, `transformers 5.3`, `addict`, `depth_anything_3`, `spatial_v2`, `geo_to_base`) + read-only Orchard LeRobot `d5_s0` subset preflight (`50` episodes / `6,281` frames).
     4. `20/20` finite training steps (`sec/step`, loss trend, `l_action`/`l_contact`/`l_pair`, peak GPU VRAM, `72/72` FP32 GatedDeltaNet preserved, `da3_metric_exported=False`).
     5. Fail-closed GCS export verified (`gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r1/vla_consolidated_bundle/`).
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries** on failure.
- **ZERO writes to Orchard `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
