# Lane: `spatial_v2_v11/orchard_stage3_full600` — Full `600`-Step `Spatial-V2 v1.1` Stage-3 Zero-Tool Spatial QA SFT (`G3`)

> **PREREQUISITE:** Fill `<EXACT_S2_FINAL_SHA256>` from `receipt_orchard_s2_v11_full1000.md` once Stage-2 full (`gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/consolidated_bundle`) completes.

## Context
Stage-3 (`orchard_stage3_launch.sh`, hardware-verified on `JOB 177244`, `10/10` finite steps at `13.67 s/step` -> `600`-step ETA `~2.3 hr`, `MaxRSS 176.6/512 GiB`) trains the Stage-2 `Spatial-V2 v1.1` model on zero-tool Spatial QA (`EXCLUDE_DEV_TWINS=1` -> exact `4,641` E05 rows, dropping `30` dev-twin captures + `1` sibling) with `25%` geometry replay, `AuxSlotReadout`, `WholeVisMask 0.25`, frozen base Qwen3.5 ViT (`FREEZE_QWEN_VISION=1`), `72/72` FP32 GDN, `da3_metric_exported=false`, and fail-closed offline cold-reload verification (`kv_cache_vs_full_max_abs_diff < 1e-4`).
This produces ONE sealed `Spatial-V2 v1.1` checkpoint SHA-256 used for BOTH the 7-benchmark zero-tool Spatial QA evaluation AND Stage-4a/4b VLA fine-tuning!

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Verify `squeue -u jjyeung` has 0 active `advanced`/`general` jobs (NEVER touch `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, verify `GCS_CODE_TAR` is `spatial_v2_code_s3_v11.tar.zst` and `--mem=512G`, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export RUN_ID=s3_v11_final \
       STEPS=600 \
       WARMUP_STEPS=30 \
       FREEZE_QWEN_VISION=1 \
       EXCLUDE_DEV_TWINS=1 \
       GCS_S2_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/consolidated_bundle \
       EXPECTED_S2_BUNDLE_SHA256=<EXACT_S2_FINAL_SHA256> \
       GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v11_final \
       SBATCH_EXTRA="-J a15_s3_final --time=06:00:00"; \
       bash -s stage3' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s3_v11_final_submit.txt`.
2. **Monitor on 1-Minute Cadence Through First 10 Minutes, Then 5-Minute Cadence:**
   - Watch GCS live logs (`gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v11_final/job_<ID>.{out,err}`) via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - Confirm `EXPECT_E05_ROWS=4641`, `base_vision_trainable=0`, finite loss/grad norms, bounded host RSS (`< 250/512 GiB`), offline cold-reload parity, and fail-closed GCS upload.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!).**
3. **Verify & Seal ONE Checkpoint SHA-256 on `COMPLETED 0:0`:**
   - Download `run_summary.json`, `bundle_manifest.json`, `train_log.jsonl`, and `.sha256` from `gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s3_v11_final/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_s3_v11_final.md` with exact `EXPECTED_BUNDLE_SHA256` (64-hex), `da3_metric_exported=false`, `72/72` FP32 GDN, `base_vision_trainable=0` & bit-identical SHA-256, `kv_cache_vs_full_max_abs_diff`, loss curve, and peak VRAM/RSS.
   - Clean up ALL background shells before returning.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard.
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
