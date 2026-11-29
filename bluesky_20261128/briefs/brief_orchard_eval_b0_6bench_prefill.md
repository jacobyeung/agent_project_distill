# Lane: `spatial_v2_v11/orchard_eval_b0_6bench_prefill` — Fair Direct-Answer Matched `B0` (`Qwen3.5-9B`, `HF_PREFILL_ANSWER=1`) Zero-Tool Eval Across 5 Official Benchmarks + `dev_twins` (`8,865` Qs)

## Context
In `JOB 177354` (`b0_qwen35_9b_eval6_fair_v2`, `HF_FORMAT_INSTRUCTION=1`, `MAX_NEW_TOKENS=128`), vanilla `Qwen3.5-9B` ignored `"Do not explain."` on `4,449 / 8,865` (`50.2%`) items and hit the 128-token cap mid-explanation (`parse_none_count=2,655`), depressing scores unfairly.
We added `--hf-prefill-answer` (`HF_PREFILL_ANSWER=1`, assistant-turn `<answer>` prefill + `stop_strings=["</answer>"]`, 32-token cap matching direct-answer `Spatial-V2`), verified `102/102` dual-env PASS (`receipt_add_hf_prefill_answer.md`), and uploaded verified `spatial_v2_code_s3_v11.tar.zst` (`422,778 B`, `sha256 ab9ea54bde49b587aa69fc320dfbe0cdf74353adaaaa8cc80641fa4318d765ad`) to GCS.
At 32 max tokens with `</answer>` stop strings, all `8,865` Qs across `4x H100` should complete in `~15–25 min` with `~0%` truncation and strict token-budget parity against `Spatial-V2`.

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, confirm `GCS_CODE_TAR` is `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst` (`sha256 ab9ea54b...`), then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export RUN_ID=b0_qwen35_9b_eval6_prefill_v1 \
       HF_BASELINE_DIR=/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a \
       HF_THINK_MODE=nothink \
       HF_PROCESSOR=image_only \
       HF_FORMAT_INSTRUCTION=1 \
       HF_PREFILL_ANSWER=1 \
       MAX_NEW_TOKENS=32 \
       BENCHMARKS=vsi5130,revsi999,vsti450,dsi,egoexo4d_2ab,dev_twins \
       GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/b0_qwen35_9b_eval6_prefill_v1 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/b0_qwen35_9b_eval6_prefill_v1 \
       SBATCH_EXTRA="-J a15_b0_prefill --time=02:00:00"
       bash -s eval_qa' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/b0_eval6_prefill_v1_submit.txt`.
2. **Monitor on 1-Minute Cadence (Switching to 5-Min Once All 4 Shards Are Stably Running):**
   - Poll `squeue`/`sacct` at most once per minute until all 4 shards are stably running past minute 5, then poll at 5-minute intervals until terminal state, watching GCS live logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage cat gs://cmu-gpucloud-jjyeung/orchard_live_logs/b0_qwen35_9b_eval6_prefill_v1/job_<ID>.{out,err}`.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull GCS live logs + `fail_logs/job_<ID>_shard_logs.tar` + `sacct`, diagnose exact root cause, write failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `merged_receipt.json`, `merged_tables.md`, and `eval7_receipts_b0_qwen35_9b_eval6_prefill_v1.tar` from `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/b0_qwen35_9b_eval6_prefill_v1/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/b0_eval6_prefill_v1/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_b0_6bench_prefill_v1.md` covering:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. `model_source=hf_baseline`, `hf_model_id`, `hf_revision`, `hf_prefill_answer=true`, `hf_format_instruction=true`, `max_new_tokens=32`, `runtime_guard=True`, `tool_calls=0`, `tool_markers_found=0`, `toolchain_calls_count`, `parse_none_count`, `truncated_count`, `non_truncated_count`, and `truncation_rate`!
     3. Exact item coverage & official scores for ALL 6 sets (`vsi5130` 5,130, `revsi999` 999, `vsti450` 450, `dsi` 1,000, `egoexo4d_2ab` 205, `dev_twins` 1,081 = 8,865 total!), plus per-category summary, `dev_twins` ordinary vs twin breakdown, and direct side-by-side comparison vs `JOB 177354` (128-tok truncated) confirming whether prefill eliminated truncation/format failures!
     4. Real H100 `bf16` throughput (`items/s`, p50/p95 latency) and verified GCS artifacts.
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries** on failure.
- **ZERO writes to Orchard `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
