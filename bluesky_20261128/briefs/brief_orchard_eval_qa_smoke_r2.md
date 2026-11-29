# Lane: `spatial_v2_v11/orchard_eval_qa_smoke_r2` — Orchard `4x H100` Zero-Tool Eval Smoke r2 (`vsti450,dsi` + `/proc` Live-Log Mirror Verification)

## Context
Checkpoint #31 (`4876838`) fixed the `JOB 177264` inverted `verify_fp32_deltanet` bug (`eval_7bench_qa.py`), added bit-exact FP32 `log_gamma_donor` + GDN preservation on `bf16` cold-load (`train_stage2.py`), added `/proc/${ORCH_MAIN_PID}/fd/{1,2}` live-log mirroring + `fail_logs/` shard-log upload (`orchard_submit_gcs.sh` + `orchard_eval_qa_launch.sh`), and verified `121/121` dual-env CPU pytest PASS + repacked/uploaded `spatial_v2_code_s3_v11.tar.zst` to GCS.

## Exact Procedure
1. **Preflight & Submit IMMEDIATELY (within first 30 seconds — another lane will edit scripts later, so submit right away!):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh` (ZERO writes on Orchard `/project` or `/home`):
     ```bash
     ssh orchard 'export RUN_ID=s3_smoke10_eval_vsti_dsi_r2 \
       BENCHMARKS=vsti450,dsi \
       GCS_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_smoke10/consolidated_bundle \
       EXPECTED_BUNDLE_SHA256=feaddb509d29f6ce4302e6cfb5296c2d315fdd48da7eaf2822ac2c6a5c8905a1 \
       GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/s3_smoke10_eval_vsti_dsi_r2 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_smoke10_eval_vsti_dsi_r2 \
       SBATCH_EXTRA="-J a15_s3_evsmk2 --time=02:00:00"
       bash -s eval_qa' < /scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/eval_qa_smoke_r2_submit.txt`.
2. **Monitor on 1-Minute Cadence (Verify the New `/proc` GCS Live-Log Mirror!):**
   - Poll `squeue`/`sacct` at most once per minute AND check `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage ls -l gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_smoke10_eval_vsti_dsi_r2/` to verify live `.out`/`.err` logs land in GCS every 60 s!
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull the GCS live logs + `fail_logs/job_<ID>_shard_logs.tar` + `sacct`, diagnose the exact root cause, write the failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `merged_receipt.json` and `merged_tables.md` from `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/s3_smoke10_eval_vsti_dsi_r2/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/eval_qa_smoke_r2/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_qa_smoke_r2.md` covering:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. Live-log mirror check: confirm `job_<ID>.out`, `job_<ID>.err`, and `job_<ID>_shard_logs.tar` landed in `gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_smoke10_eval_vsti_dsi_r2/`!
     3. Bundle SHA-256 (`feaddb50...`), 4/4 shards PASS, `zero_tool` verified, `vsti450` (`450/450`) + `dsi` (`1,000/1,000`) media resolution & scores (diagnostic, 10-step smoke ckpt).
     4. Real H100 `bf16` inference throughput (`items/s` and per-item latency from shard logs / receipt).
     5. Verified GCS receipts (`merged_receipt.json`, `merged_tables.md`, `eval7_receipts_*.tar`).
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries** on failure.
- **ZERO writes to Orchard `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
