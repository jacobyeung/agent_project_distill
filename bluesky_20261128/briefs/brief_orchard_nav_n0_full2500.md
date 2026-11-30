# Lane: `spatial_v2_v11/orchard_nav_n0_full2500` — Official Full `2,500`-Step `N0` (`Qwen3.5-9B` `B0` -> R2R-CE End-to-End Navigation VLA) on Orchard `4x H100`

## Context
Stage-4b of the Spatial-V2 v1.1 `/goal` proof compares `N0` (`B0` `Qwen3.5-9B@c2022362`), `N1` (`B1` `m544`), and `Spatial-V2 v1.1` identically trained on R2R-CE (`2,500` steps, `SEED=17`, global batch `64`, `EXCLUDE_SCENES`, `--proprio-mode none`, `1/3/2/2` quota, `r2rce_wall_recovery_v3` `0.18`, `72/72` FP32 GDN, `--verify-cold-reload`).
`N0` passed its 20-step FSDP2 smoke on Orchard (`JOB 177192`, `COMPLETED 0:0`, `MaxRSS ~180/512 GiB`, `Peak VRAM 35.5 GiB`, `0.0` cold-reload parity, `5.8 s/step` median / `12.2 s/step` mean -> `2,500`-step ETA `~4.0–8.5 hr`).
Because `N0` initializes directly from `B0` (`Qwen3.5-9B@c2022362`) and does NOT depend on Stage-2 (`177075`, which remains strictly held awaiting user approval), running full `N0` now advances Stage-4b directly with zero idle GPU time.

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, confirm `GCS_CODE_TAR` is `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` (`sha256 cb4a8b78...`) and `GCS_EXTRA_CODE_TAR` is `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst` (`sha256 f22c174e...`), then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export ARM=N0 \
       STEPS=2500 \
       SEED=17 \
       RUN_ID=nav_e2e_N0_10pct_s17_k2500 \
       GCS_DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_10pct_s17_k2500 \
       GCS_EXTRA_CODE_TAR=gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_e2e_N0_10pct_s17_k2500 \
       SBATCH_EXTRA="-J a15_nav_n0_2500 --time=14:00:00"; \
       bash -s train_nav' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n0_full2500_submit.txt`.
2. **Monitor on 1-Minute Cadence Through Step 30 (~10 min), Then 5-Minute Cadence:**
   - Poll `sacct` + GCS live logs (`gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_e2e_N0_10pct_s17_k2500/job_<ID>.{out,err}`) via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` once per minute until step `>= 30` (confirming `5/5` `EXCLUDE_SCENES` filtered -> `59,111` samples / `56` scenes, `72/72` FP32 GDN, finite losses, flat GPU VRAM `< 50 GiB`, and bounded host RSS `< 250/512 GiB`).
   - Once stably progressing past step `30`, switch to 5-minute polling until `COMPLETED 0:0` (watching training progress, cold-reload verification, and fail-closed GCS upload of `final_bundle/` + `TRAIN_COMPLETE`).
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull GCS live logs + `sacct`, diagnose exact root cause, write failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `run_summary.json`, `metrics.jsonl`, and `TRAIN_COMPLETE` from `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_10pct_s17_k2500/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n0_full2500/`.
   - Confirm `final_bundle/policy_weights.safetensors` and `final_bundle/policy_config.json` exist on GCS (`gcloud_orchard.sh storage ls -l`).
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_n0_full2500.md` verifying:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. `2500/2500` finite steps (`nonfinite_steps=0`), full loss trajectory (step 1, 100, 500, 1000, 1500, 2000, 2500), median/mean `s/step`, peak VRAM.
     3. `5/5` `EXCLUDE_SCENES` (`59,111` samples / `56` scenes), `72/72` FP32 GDN, `proprio_mode=none`, `1/3/2/2` quota, `recovery_mix_frac=0.18`.
     4. Offline cold-reload parity (`passed=true`, `max_abs_diff`), bundle GCS URI + byte size + sha256.
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries** on failure.
- **ZERO writes to Orchard `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
