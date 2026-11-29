# Lane: `spatial_v2_v11/orchard_eval_qa_smoke_r3` — Orchard `4x H100` Zero-Tool Eval Smoke r3 (`vsti450,dsi,egoexo4d_2ab` = 1,655 Qs)

## Context
Checkpoint #33 (`6e1de5c`) fixed the `JOB 177289` Triton JIT false positive in `NoExternalCallsGuard` (`eval_7bench_qa.py`, `63/63` dual-env PASS) and added `egoexo4d_2ab` `media.frames` + pinned exo-ref resolution (`stage3_data.py`, `205/205` items verified). `spatial_v2_code_s3_v11.tar.zst` (sha256 `49294791...`) is verified on GCS, and `egoexo4d_2ab.jsonl` + `egoexo4d_2ab_frames.tar` are staged in `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/`.

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export RUN_ID=s3_smoke10_eval_vsti_dsi_ego_r3 \
       BENCHMARKS=vsti450,dsi,egoexo4d_2ab \
       GCS_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_smoke10/consolidated_bundle \
       EXPECTED_BUNDLE_SHA256=feaddb509d29f6ce4302e6cfb5296c2d315fdd48da7eaf2822ac2c6a5c8905a1 \
       GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/s3_smoke10_eval_vsti_dsi_ego_r3 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_smoke10_eval_vsti_dsi_ego_r3 \
       SBATCH_EXTRA="-J a15_s3_evsmk3 --time=02:00:00"
       bash -s eval_qa' < /scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/eval_qa_smoke_r3_submit.txt`.
2. **Monitor on 1-Minute Cadence via GCS Live Logs + `squeue`/`sacct`:**
   - Poll `squeue`/`sacct` at most once per minute AND monitor `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage ls -l gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_smoke10_eval_vsti_dsi_ego_r3/`.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull GCS live logs + `fail_logs/job_<ID>_shard_logs.tar` + `sacct`, diagnose exact root cause, write failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `merged_receipt.json` and `merged_tables.md` from `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/s3_smoke10_eval_vsti_dsi_ego_r3/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/eval_qa_smoke_r3/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_qa_smoke_r3.md` covering:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. Verified bundle SHA-256 (`feaddb50...`), 4/4 shards PASS, `zero_tool` verified (`tool_calls=0`, plus count of `toolchain_calls` if logged).
     3. Coverage & diagnostic smoke scores on all 3 benchmarks (`vsti450` `450/450`, `dsi` `1,000/1,000`, `egoexo4d_2ab` `205/205` — total `1,655/1,655` items!).
     4. Real H100 `bf16` throughput (`items/s` and per-item latency from shard logs / receipt).
     5. Verified GCS receipts (`merged_receipt.json`, `merged_tables.md`, `eval7_receipts_*.tar`) + live logs.
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries** on failure.
- **ZERO writes to Orchard `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
