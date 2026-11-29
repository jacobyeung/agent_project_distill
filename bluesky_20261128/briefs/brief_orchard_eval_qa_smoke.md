# Lane: `spatial_v2_v11/orchard_eval_qa_smoke` — Brand-New Orchard `4x H100` Zero-Tool Eval Smoke (`vsti450,dsi` on `s3_v11_smoke10`)

## Goal
Hardware-verify `spatial_v2/orchard_eval_qa_launch.sh` + `spatial_v2/eval_7bench_qa.py` (`resolve_eval_media`, `vsibench_videos.tar`, `dsi_bench_videos.tar` 919/919 clip verification, 4-GPU sharded `generate_zero_tool()`, `merge`, and fail-closed GCS upload) on real Orchard `4x H100` (`advanced`, `torch 2.6.0+cu124`, `transformers 5.3.0`) using our verified Stage-3 smoke bundle `gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_smoke10/consolidated_bundle` (`EXPECTED_BUNDLE_SHA256=feaddb509d29f6ce4302e6cfb5296c2d315fdd48da7eaf2822ac2c6a5c8905a1`).

This is a **brand-new hardware smoke test** (never previously launched; Stage-2 `177075` rerun stays strictly untouched/held).

## Exact Procedure
1. **Preflight (1 read-only Orchard SSH using the `orchard` SSH alias):**
   - Check `squeue -u jjyeung`. Confirm 0 active `advanced`/`general` jobs (NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run a **dry run** first with ZERO writes on Orchard by piping `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh` over SSH stdin (export `BENCHMARKS=vsti450,dsi` in shell BEFORE `bash -s` so `--export=ALL` preserves the comma!):
     ```bash
     ssh orchard 'export ORCH_SUBMIT_DRY_RUN=1 \
       RUN_ID=s3_smoke10_eval_vsti_dsi \
       BENCHMARKS=vsti450,dsi \
       GCS_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_smoke10/consolidated_bundle \
       EXPECTED_BUNDLE_SHA256=feaddb509d29f6ce4302e6cfb5296c2d315fdd48da7eaf2822ac2c6a5c8905a1 \
       GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/s3_smoke10_eval_vsti_dsi \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_smoke10_eval_vsti_dsi \
       SBATCH_EXTRA="-J a15_s3_evsmk --time=02:00:00"
       bash -s eval_qa' < /scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh
     ```
   - Inspect the printed `sbatch` command (`--partition=advanced --qos=adv_4gpu_qos --gpus-per-node=4 --mem=512G`, zero `/project` writes).
2. **Submit ONCE (same piped command without `ORCH_SUBMIT_DRY_RUN=1`):**
   - Record the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/eval_qa_smoke_submit.txt`.
3. **Monitor Cleanly on 1-Min Cadence (Zero Lingering Subprocesses on Exit!):**
   - Remember from `177244`: the GCS live-log mirror currently skips uploads due to Slurm private `/tmp`, so poll `squeue`/`sacct` at most once per minute (and optionally inspect `/proc/<pid>/fd/{1,2}` via 1-shot `srun --overlap --jobid=<ID>` if needed — make sure ALL child shells/monitors terminate cleanly BEFORE you return!).
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** If any shard or staging step fails, capture the exact error log (from `srun --overlap` / `sacct` / GCS if uploaded), diagnose the exact root cause (e.g., `dsi_bench_videos.tar` extraction prefix or 4-shard simultaneous RAM spike), write the receipt, and stop.
4. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `merged_receipt.json` and `merged_tables.md` from `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/s3_smoke10_eval_vsti_dsi/` using `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/eval_qa_smoke/`.
   - Report in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_qa_smoke.md`:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. Verified bundle SHA-256 (`feaddb50...`), 4/4 shards completed cleanly, `zero_tool` verified.
     3. Media resolution: `vsti450` (`450/450` resolved from `vsibench_videos.tar`) AND `dsi` (`1,000/1,000` resolved from `dsi_bench_videos.tar` — confirms tar layout + 919/919 clip coverage!).
     4. Real H100 inference timing (`items/s`, median & p95 latency per item if recorded in receipt/logs) and smoke scores (note: `s3_v11_smoke10` is only a 10-step smoke ckpt, so accuracy is diagnostic only; focus on end-to-end pipeline + media + latency + schema!).
     5. Verified GCS receipts (`merged_receipt.json`, `merged_tables.md`, `eval7_receipts_*.tar`).
   - Report back in `<= 15` lines and ensure ZERO background processes remain alive before exiting.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries** on failure (stop and report exact root cause).
- **ZERO writes to Orchard `/project/community` or Orchard `/home`.**
- **ZERO edits to any code files, ZERO file deletions (`rm`, `rmdir`, `unlink`, etc.), ZERO Git commands.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
