# Lane: `spatial_v2_v11/orchard_eval_nav_n1_full600` — Official Closed-Loop Habitat `val_unseen_600_s0` (600 Episodes) Evaluation of `N1` (`m544`, `JOB 177539`)

## Context
Prerequisites:
1. Official `N1` (`m544`, `2,500`-step R2R-CE Nav VLA, `JOB 177539`) completed with `TRAIN_COMPLETE` and `final_bundle/policy_weights.safetensors` sealed on GCS (`gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N1_10pct_s17_k2500/final_bundle`).
2. Orchard H100 Habitat Mesa smoke (`evalhab_smoke_N0_k2500_mesa_me4_w4`) passed cleanly.

Runs all `600` episodes of `val_unseen_600_s0` across all `11` unseen MP3D scenes in parallel on Orchard `4× H100` (`HABITAT_GPU_MODE=mesa`, `LP_NUM_THREADS=8`, `EVAL_WORKERS=4`, `MAX_EPISODES=0`) with byte-identical evaluation protocol to `N0`, producing the permanent official closed-loop `N1` baseline (SR, SPL, OSR, NE, nDTW, SDTW, collision_rate, scene-clustered bootstrap 95% CIs, and batch-1 p50/p95 ms latency).

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Confirm `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N1_10pct_s17_k2500/TRAIN_COMPLETE` and `final_bundle/policy_weights.safetensors` exist via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export GCS_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N1_10pct_s17_k2500/final_bundle \
       HABITAT_GPU_MODE=mesa \
       LP_NUM_THREADS=8 \
       EVAL_WORKERS=4 \
       MAX_EPISODES=0 \
       SPLIT=val_unseen_600_s0 \
       RUN_ID=evalhab_N1_k2500_val_unseen_600_s0 \
       GCS_DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/evalhab_N1_k2500_val_unseen_600_s0 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/evalhab_N1_k2500_val_unseen_600_s0 \
       SBATCH_EXTRA="-J a15_nav_n1_ev600 --time=03:00:00"; \
       bash -s eval_nav' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_n1_full600_submit.txt`.
2. **Monitor on 1-Minute Cadence Through All 4 Workers Ready, Then 5-Minute Cadence:**
   - Watch GCS live logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!).**
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `summary.json`, `episodes.jsonl`, and `eval_meta.json` from `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/evalhab_N1_k2500_val_unseen_600_s0/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_n1_full600/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_nav_n1_full600.md` reporting exact `600/600` coverage (`0` duplicates), SR/SPL/OSR/NE/nDTW/SDTW/collision_rate with scene-clustered bootstrap 95% CIs, action distribution (`STOP`/`FWD`/`LEFT`/`RIGHT`), batch-1 p50/p95 ms, `MaxRSS`, elapsed time, Mesa+stub telemetry, paired delta vs `N0` (if `evalhab_n0_full600/episodes.jsonl` is present), and verified GCS artifacts.
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
