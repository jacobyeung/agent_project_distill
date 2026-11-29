# Lane: `spatial_v2_v11/orchard_eval_b0_6bench_fair_v2` — Official Fair Matched `B0` (`Qwen3.5-9B`) Zero-Tool Eval Across 5 Official Benchmarks + `dev_twins` (`8,865` Qs)

## Context
Checkpoint #40 (`e8aa686`) remediated both scientific P0s from Carbon Audit #2 (`audit_b0_and_vla_carbon.md`, `110/110` dual-env PASS):
- Fair vanilla `B0` prompt (`HF_FORMAT_INSTRUCTION=1` concise `<answer>...</answer>` instruction + `MAX_NEW_TOKENS=128` + `parse_label` fix + `parse_none_count`/`truncated_count` telemetry).
- Fixed `egoexo4d_2ab` multi-camera `Views (1-indexed): [1: cam@MM:SS.s, ...]` headers, per-camera first/last timestamp preservation, and `;` MCQ delimiter (`"A; 1.5"`).
`spatial_v2_code_s3_v11.tar.zst` (`419,735 B`, `sha256 7ce652a9...`) is uploaded and verified on GCS.
Previous uninstructed `JOB 177321` was cancelled by the orchestrator so we run the clean fair baseline directly.

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm `177321` has cleared `CG` and 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export RUN_ID=b0_qwen35_9b_eval6_fair_v2 \
       HF_BASELINE_DIR=/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a \
       HF_THINK_MODE=nothink \
       HF_PROCESSOR=image_only \
       HF_FORMAT_INSTRUCTION=1 \
       MAX_NEW_TOKENS=128 \
       BENCHMARKS=vsi5130,revsi999,vsti450,dsi,egoexo4d_2ab,dev_twins \
       GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/b0_qwen35_9b_eval6_fair_v2 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/b0_qwen35_9b_eval6_fair_v2 \
       SBATCH_EXTRA="-J a15_b0_fair2 --time=03:00:00"
       bash -s eval_qa' < /scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/b0_eval6_fair_v2_submit.txt`.
2. **Monitor on 1-Minute Cadence (Switching to 5-Min Once All 4 Shards Are Stably Running):**
   - Poll `squeue`/`sacct` at most once per minute until all 4 shards are stably running past minute 5, then poll at 5-minute intervals until terminal state, watching GCS live logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage cat gs://cmu-gpucloud-jjyeung/orchard_live_logs/b0_qwen35_9b_eval6_fair_v2/job_<ID>.{out,err}`.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull GCS live logs + `fail_logs/job_<ID>_shard_logs.tar` + `sacct`, diagnose exact root cause, write failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `merged_receipt.json` and `merged_tables.md` from `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/b0_qwen35_9b_eval6_fair_v2/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/b0_eval6_fair_v2/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_b0_6bench_fair_v2.md` covering:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. `model_source=hf_baseline`, `hf_model_id`, `hf_revision`, `hf_baseline_config_sha256`, `hf_format_instruction=true`, `max_new_tokens=128`, `runtime_guard=True`, `tool_calls=0`, `tool_markers_found=0`, `toolchain_calls_count`, `parse_none_count`, and `truncated_count`!
     3. Exact item coverage & official scores for ALL 6 sets (`vsi5130` 5,130, `revsi999` 999, `vsti450` 450, `dsi` 1,000, `egoexo4d_2ab` 205, `dev_twins` 1,081 = 8,865 total!), plus per-category summary and `dev_twins` ordinary vs twin breakdown if present.
     4. Real H100 `bf16` throughput (`items/s`, p50/p95 latency) and verified GCS receipts (`merged_receipt.json`, `merged_tables.md`, `eval7_receipts_*.tar`).
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries** on failure.
- **ZERO writes to Orchard `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
