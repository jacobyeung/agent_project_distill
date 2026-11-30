# Lane: `spatial_v2_v11/orchard_vla_libero_s2_full10k` — Official Stage-4a Manipulation VLA Fine-Tuning (`10,000` Steps, `d5_s0`) of Sealed `Spatial-V2 v1.1`

> **PREREQUISITE:** Stage-3 (`gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/consolidated_bundle`) sealed and verified.

## Context
Fine-tunes the **exact same sealed `Spatial-V2 v1.1` checkpoint** into a single-checkpoint end-to-end differentiable manipulation VLA on `LIBERO-Spatial` (`SUBSET=d5_s0`, `STEPS=10000`, `WARMUP_STEPS=300`, global batch 64 matched to `B0`/`B1`, `RUN_EVAL=0` so full 24h wall-time goes cleanly to training + fail-closed bundle export, followed by fast `EVAL_WORKERS=4` eval in `brief_orchard_eval_vla_libero_s2_full876.md`).
Hardware-verified on `JOB 177320` (`20/20` finite steps, `~8 s/step` -> `10,000` steps `~22 hr`, `MaxRSS 151/512 GiB`, peak VRAM `66.1 GiB`, `72/72` FP32 GDN, `da3_metric_exported=False`).

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, verify `vla_libero_s2_code_v1.tar.zst` (`a89f2e0f...`) + `spatial_v2_code_s3_v11.tar.zst` (`159e269e...`) + `--mem=512G`, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export RUN_ID=s4_vla2_v11_d5_s0_10k \
       SUBSET=d5_s0 \
       STEPS=10000 \
       WARMUP_STEPS=300 \
       SEED=17 \
       RUN_EVAL=0 \
       GCS_SEALED_BUNDLE=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/consolidated_bundle \
       GCS_OUT_PREFIX=gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_v11_d5_s0_10k \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/s4_vla2_v11_d5_s0_10k \
       SBATCH_EXTRA="-J a15_vla2_10k --time=1-00:00:00"; \
       bash -s vla_libero_s2' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s4_vla2_v11_10k_submit.txt`.
2. **Monitor on 1-Minute Cadence Through Step 30, Then 5-Minute Cadence:**
   - Watch `sacct` + GCS live logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - Restart background poller cleanly before any 2h shell limit; verify `0` non-finite steps, bounded RSS (`< 250/512 GiB`), bounded VRAM (`< 75 GiB`), and clean export.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!).**
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `run_summary.json`, `train_log.jsonl`, `action_norm.json`, `proprio_norm.json`, and `vla_consolidated_bundle/bundle_manifest.json` from `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_v11_d5_s0_10k/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s4_vla2_v11_10k/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_vla_libero_s2_full10k.md` confirming `10,000/10,000` finite steps, `single_checkpoint_verified`, `da3_metric_exported=False`, `72/72` FP32 GDN, exact bundle sha256, `MaxRSS`, peak VRAM, and elapsed time.
   - Clean up ALL background shells before returning.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard.
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
