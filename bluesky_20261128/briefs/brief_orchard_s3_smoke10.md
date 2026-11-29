# Lane: `spatial_v2_v11/orchard_s3_smoke10` — Brand-New Orchard `4x H100` Stage-3 10-Step Hardware Smoke (Zero `/project` Writes)

## Goal
Hardware-verify `Spatial-V2 v1.1` Stage-3 native zero-tool QA SFT (`orchard_stage3_launch.sh` + `train_stage3.py` + `stage3_data.py` + `dev_twins` 30-capture exclusion + `orchard_submit_gcs.sh` + 60-s GCS live-log mirror) on Orchard `4x H100` (`advanced`) for `STEPS=10` using our verified Stage-2 smoke parent bundle (`gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_smoke20/consolidated_bundle`).

This is a **brand-new hardware smoke test** (never previously launched; Stage-2 `177075` rerun stays strictly untouched/held).

## Exact Procedure
1. **Preflight (1 read-only Orchard SSH via `/scratch/jjyeung/orch_home_distill/bluesky_20261128/.orch_ssh.sh` or standard Orchard SSH):**
   - Check `squeue -u jjyeung`. Confirm 0 active `advanced`/`general` jobs (NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run a **dry run** first with ZERO writes on Orchard by piping `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh` over SSH stdin:
     ```bash
     ssh ... 'ORCH_SUBMIT_DRY_RUN=1 \
       RUN_ID=s3_v11_smoke10 \
       STEPS=10 \
       ALLOW_UNPINNED_PARENT=1 \
       GCS_S2_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_smoke20/consolidated_bundle \
       GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_smoke10 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v11_smoke10 \
       SBATCH_EXTRA="-J a15_s3_smk10 --time=02:00:00" \
       bash -s stage3' < /scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh
     ```
   - Inspect the printed `sbatch` command. Verify:
     - `--partition=advanced --qos=adv_4gpu_qos --gpus-per-node=4 --mem=512G`
     - `--output=/tmp/a15_s3_v11_%j.out --error=/tmp/a15_s3_v11_%j.err`
     - `GCS_CODE_TAR=gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst`
     - Zero writes to `/project/community` or Orchard `/home`.
2. **Submit ONCE (same piped command without `ORCH_SUBMIT_DRY_RUN=1`):**
   - Record the returned `JOB_ID` immediately.
   - Save exact submit command + `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s3_v11_smoke10_submit.txt`.
3. **Monitor on 1-Minute Cadence (Strict SSH Rate Limit `<= 1/min`, Prefer GCS Live Logs):**
   - Poll `squeue -j <JOB_ID>` / `sacct -j <JOB_ID> --format=JobID,State,ExitCode,Elapsed,MaxRSS,NodeList -P` at most once every 60 seconds, and read live logs from GCS using `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage cat gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v11_smoke10/job_<JOB_ID>.{out,err}` (save final copies locally under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s3_v11_smoke10/`).
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** If the job fails, crashes, or hangs, pull both `.out` and `.err` from GCS + `sacct`, diagnose the exact root cause, write the failure receipt, and stop.
4. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `run_summary.json`, `train_log.jsonl`, `config_summary.json`, `cold_reload_receipt.json`, `consolidated_bundle/manifest.json` from `gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_smoke10/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s3_v11_smoke10/` (tiny JSON files only!).
   - Verify and report in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_s3_v11_smoke10.md`:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. `EXCLUDE_DEV_TWINS=1`: exact `30` captures excluded and exact `4,641` E05 rows loaded (no `dev_twins` leak!).
     3. `10/10` finite steps (`nonfinite_steps=0`), loss trend, `sec/step`, peak GPU VRAM (`< 72 GiB`), host RSS.
     4. `base_vision_trainable=0` and bit-identical `base_vision_sha256` start -> end; `72/72` FP32 GDN; `da3_metric_exported=False`.
     5. `AuxSlotReadout` + `WholeVisMask` (`0.25`) + geometry replay streams (`K1`, `stage1b_mask_targets`, `hab_multifov`, `dyn4d`) all active.
     6. Isolated offline cold-reload receipt (`cold_reload_receipt.json`: PASS, `generate_zero_tool()` KV-cache parity on `transformers 5.3.0` + `torch 2.6`, live-state digest match).
     7. GCS upload verified (`gcloud_orchard.sh storage ls -l gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_smoke10/consolidated_bundle/`).
   - Report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries** if the smoke fails (stop and report exact root cause).
- **ZERO writes to Orchard `/project/community` or Orchard `/home`.**
- **ZERO edits to any code files, ZERO file deletions (`rm`, `rmdir`, `unlink`, etc.), ZERO Git commands.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
