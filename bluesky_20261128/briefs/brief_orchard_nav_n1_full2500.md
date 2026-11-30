# Lane: `spatial_v2_v11/orchard_nav_n1_full2500` — Official Full `2,500`-Step `N1` (`B1` `m544` -> R2R-CE End-to-End Navigation VLA) on Orchard `4x H100`

## Context
Matched counterpart to `N0` (`JOB 177444`): initializes from `B1` (`m544` naive spatial-QA SFT, `/project/community/jjyeung/okh7/i_bb09a77d/m.tar`, SHA-256 verified `artifact.json` `1d6eeb28...`, zero `heads.pt`) with 100% identical R2R-CE hyperparameters (`STEPS=2500`, `SEED=17`, global batch `64`, `EXCLUDE_SCENES`, `--proprio-mode none`, `1/3/2/2` quota, `r2rce_wall_recovery_v3` `0.18`, `72/72` FP32 GDN, `--verify-cold-reload`).
Runs ~3.5–4.5 hr on Orchard `4x H100` and does NOT depend on Stage-2 (`177075`).

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, confirm `GCS_CODE_TAR` is `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` (`sha256 cb4a8b78...`) and `GCS_EXTRA_CODE_TAR` is `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst` (`sha256 f22c174e...`), then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export ARM=N1 \
       STEPS=2500 \
       SEED=17 \
       RUN_ID=nav_e2e_N1_10pct_s17_k2500 \
       GCS_DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N1_10pct_s17_k2500 \
       GCS_EXTRA_CODE_TAR=gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_e2e_N1_10pct_s17_k2500 \
       SBATCH_EXTRA="-J a15_nav_n1_2500 --time=14:00:00"; \
       bash -s train_nav' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n1_full2500_submit.txt`.
2. **Monitor on 1-Minute Cadence Through Step 30 (~10 min), Then 5-Minute Cadence:**
   - Poll `sacct`, `sstat` (RSS), and GCS live logs (`gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_e2e_N1_10pct_s17_k2500/job_<ID>.{out,err}`) via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` once per minute until step `>= 30` (confirming `m544` artifact SHA-256 verified, `5/5` `EXCLUDE_SCENES` -> `59,111` samples / `56` scenes, `72/72` FP32 GDN, finite losses, VRAM `< 50 GiB`, RSS `< 250/512 GiB`), then switch to 5-min polling until `COMPLETED 0:0`.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!).**
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `run_summary.json`, `metrics.jsonl`, and `TRAIN_COMPLETE` from `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N1_10pct_s17_k2500/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n1_full2500/`.
   - Confirm `final_bundle/policy_weights.safetensors` and `final_bundle/policy_config.json` on GCS.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_n1_full2500.md` with full loss curve, step throughput, VRAM/RSS, `72/72` FP32 GDN, `5/5` `EXCLUDE_SCENES`, cold-reload parity, and GCS bundle URI + byte size + sha256.
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
