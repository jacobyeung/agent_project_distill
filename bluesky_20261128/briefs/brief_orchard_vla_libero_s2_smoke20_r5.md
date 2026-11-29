# Lane: `spatial_v2_v11/orchard_vla_libero_s2_smoke20_r5` — Orchard `4x H100` Stage-4a LIBERO 20-Step FSDP2 Hardware Smoke r5 (Single-Forward Paired Fix)

## Context
Checkpoint #38 fixed the `JOB 177309` `torch 2.6` FSDP2 + gradient-checkpointing `mixed torch.Tensor and DTensor` backward bug by stacking `[clean; aug]` into a single forward pass in `work_vla_libero_s2/train_spatial_v2_libero.py` (`12/12` dual-env CPU pytest PASS, `< 1e-5` loss/output/grad parity), and cleanly rebuilt + verified `vla_libero_s2_code_v1.tar.zst` (`sha256 3e7d2f4e...b9b2`).
We explicitly pass `GCS_EXTRA_CODE_TAR=gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst` (unchanged, verified `0/0`) so there is zero overlap with a concurrent lane updating `spatial_v2_code_s3_v11.tar.zst`.

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export RUN_ID=s4_vla2_smoke20_r5 \
       SUBSET=d5_s0 \
       STEPS=20 \
       WARMUP_STEPS=5 \
       RUN_EVAL=0 \
       GCS_EXTRA_CODE_TAR=gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst \
       GCS_SEALED_BUNDLE=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_smoke10/consolidated_bundle \
       GCS_OUT_PREFIX=gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r5 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/s4_vla2_smoke20_r5 \
       SBATCH_EXTRA="-J a15_vla2_sm5 --time=02:00:00"
       bash -s vla_libero_s2' < /scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_s2_smoke20_r5_submit.txt`.
2. **Monitor on 1-Minute Cadence via GCS Live Logs + `squeue`/`sacct`:**
   - Poll `squeue`/`sacct` at most once per minute AND inspect live `.out`/`.err` logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage cat gs://cmu-gpucloud-jjyeung/orchard_live_logs/s4_vla2_smoke20_r5/job_<ID>.{out,err}`.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull full GCS live `.out`/`.err` + `sacct`, diagnose exact root cause (note: if OOM at `BATCH_SIZE=4` with `2*B=8`, note exact peak VRAM so we can switch to `BATCH_SIZE=2 GRAD_ACCUM=8`), write failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `run_summary.json`, `train_log.jsonl`, `action_norm.json`, `proprio_norm.json` from `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r5/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_s2_smoke20_r5/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_vla_libero_s2_smoke20_r5.md` covering:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. Live-log mirror verified (`job_<ID>.out` & `.err` in `gs://.../orchard_live_logs/s4_vla2_smoke20_r5/`).
     3. PyAV AV1 decode PASS + FSDP2 FP32 verification PASS (`canonical_contact`, `geo_to_base`, `72/72` GatedDeltaNet), `da3_metric_exported=False`.
     4. `20/20` finite training steps (`sec/step`, loss trend, `l_action`/`l_contact`/`l_pair`, peak GPU VRAM, ETA for `10,000` steps).
     5. Fail-closed GCS export verified (`gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r5/vla_consolidated_bundle/`).
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries** on failure.
- **ZERO writes to Orchard `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
