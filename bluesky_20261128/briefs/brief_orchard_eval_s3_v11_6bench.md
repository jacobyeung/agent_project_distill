# Lane: `spatial_v2_v11/orchard_eval_s3_v11_6bench` — Official Zero-Tool Spatial QA Eval of Sealed `Spatial-V2 v1.1` Across All 6 Benchmarks (`8,865` Qs)

> **PREREQUISITE:** Fill `<EXACT_S3_FINAL_SHA256>` from `receipt_orchard_s3_v11_final.md` once Stage-3 (`gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/consolidated_bundle`) completes.

## Context
Evaluates the **ONE sealed `Spatial-V2 v1.1` checkpoint** (`da3_metric_exported=False`, `72/72` FP32 GDN, zero external tools) across the exact matched 8,865-question suite (`vsi5130` 5,130, `revsi999` 999, `vsti450` 450, `dsi` 1,000, `egoexo4d_2ab` 205, `dev_twins` 1,081) using identical 16-view `320×320` inputs, `runtime_guard=True`, `tool_calls=0`, and scoring as our official `B0-direct` (`JOB 177423`) and `B1` (`m544`, `JOB 177412`) baselines.

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export RUN_ID=s3_v11_final_eval6 \
       GCS_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/consolidated_bundle \
       EXPECTED_BUNDLE_SHA256=<EXACT_S3_FINAL_SHA256> \
       MAX_NEW_TOKENS=32 \
       BENCHMARKS=vsi5130,revsi999,vsti450,dsi,egoexo4d_2ab,dev_twins \
       GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/s3_v11_final_eval6 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v11_final_eval6 \
       SBATCH_EXTRA="-J a15_s3_ev6 --time=04:00:00"; \
       bash -s eval_qa' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s3_v11_final_eval6_submit.txt`.
2. **Monitor on 1-Minute Cadence Through Shard Ready, Then 5-Minute Cadence:**
   - Watch GCS live logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!).**
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `merged_receipt.json` and `merged_tables.md` from `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/s3_v11_final_eval6/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s3_v11_final_eval6/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_s3_v11_6bench.md` comparing `Spatial-V2 v1.1` side-by-side against `B0-direct` (`51.05 / 44.59 / 58.20 / 44.10 / 25.46 / 26.73`) and `B1` (`63.57 / 44.93 / 51.33 / 41.80 / 26.93 / 29.54`), verifying `8,865/8,865` coverage, `runtime_guard=True`, `tool_calls=0`, `da3_metric_exported=False`, exact `bundle_sha256`, truncation rate, `dev_twins` ordinary vs twin accuracy, and `MaxRSS`.
   - Clean up ALL background shells before returning.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard.
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
