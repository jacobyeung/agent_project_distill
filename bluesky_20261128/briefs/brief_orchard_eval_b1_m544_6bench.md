# Lane: `spatial_v2_v11/orchard_eval_b1_m544_6bench` — Official Matched `B1` (`m544` Naive Spatial-QA SFT) Zero-Tool Eval Across 5 Official Benchmarks + `dev_twins` (`8,865` Qs)

## Context
Checkpoint #41 (`b8f2f6d`) added node-local `/tmp` `HF_BASELINE_TAR` + `HF_BASELINE_CONFIG_DIR` staging to `spatial_v2/orchard_eval_qa_launch.sh` (`74/74` dual-env PASS, `spatial_v2_code_s3_v11.tar.zst` `sha256 8a0e72fd...`).
`B1` (`m544`, naive spatial-QA SFT pre-VLA checkpoint) lives read-only on Orchard at `/project/community/jjyeung/okh7/i_bb09a77d/m.tar` (`ap/8865619b/runs/469ddece/m544/full_weights/`) and shares exact tensor names/shapes with base `Qwen3.5-9B` (`/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a`).

This is a **brand-new baseline evaluation** (non-rerun; Stage-2 `177075` rerun stays strictly untouched/held).

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm `177354` has exited and 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export RUN_ID=b1_m544_eval6_v1 \
       HF_BASELINE_TAR=/project/community/jjyeung/okh7/i_bb09a77d/m.tar \
       HF_BASELINE_TAR_SUBDIR=ap/8865619b/runs/469ddece/m544/full_weights \
       HF_BASELINE_CONFIG_DIR=/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a \
       HF_MODEL_ID=B1/m544_spatial_sft \
       HF_THINK_MODE=nothink \
       HF_PROCESSOR=image_only \
       HF_FORMAT_INSTRUCTION=1 \
       MAX_NEW_TOKENS=256 \
       BENCHMARKS=vsi5130,revsi999,vsti450,dsi,egoexo4d_2ab,dev_twins \
       GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/b1_m544_eval6_v1 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/b1_m544_eval6_v1 \
       SBATCH_EXTRA="-J a15_b1_eval6 --time=03:00:00"
       bash -s eval_qa' < /scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/b1_m544_eval6_submit.txt`.
2. **Monitor on 1-Minute Cadence (Switching to 5-Min Once All 4 Shards Are Stably Running):**
   - Poll `squeue`/`sacct` at most once per minute until all 4 shards are stably running past minute 5, then poll at 5-minute intervals until terminal state, watching GCS live logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage cat gs://cmu-gpucloud-jjyeung/orchard_live_logs/b1_m544_eval6_v1/job_<ID>.{out,err}`.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull GCS live logs + `fail_logs/job_<ID>_shard_logs.tar` + `sacct`, diagnose exact root cause, write failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `merged_receipt.json` and `merged_tables.md` from `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/b1_m544_eval6_v1/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/b1_m544_eval6/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_b1_m544_6bench.md` covering:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. `model_source=hf_baseline`, `hf_model_id=B1/m544_spatial_sft`, `hf_baseline_config_sha256`, `runtime_guard=True`, `tool_calls=0`, `tool_markers_found=0`, `toolchain_calls_count`, `parse_none_count`, `truncated_count`.
     3. Exact item coverage & official scores for ALL 6 sets (`vsi5130` 5,130, `revsi999` 999, `vsti450` 450, `dsi` 1,000, `egoexo4d_2ab` 205, `dev_twins` 1,081 = 8,865 total!), plus per-category highlights and `dev_twins` ordinary vs twin breakdown.
     4. Real H100 `bf16` throughput (`items/s`, p50/p95 latency) and verified GCS receipts (`merged_receipt.json`, `merged_tables.md`, `eval7_receipts_*.tar`).
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries** on failure.
- **ZERO writes to Orchard `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
