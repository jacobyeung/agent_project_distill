# Lane: `spatial_v2_v11/orchard_nav_n0_v4_full2500` — Official Stage-4b `N0_v4` (`NAV_RECIPE=v4`, `2,500` Steps) on Orchard `4× H100`

## Context
Diagnostic `diag_n0_stop_collapse.md` proved `N0` v3's `36.3%` OSR vs `0.33%` SR came from 3 training-recipe causes (single-frame STOP memorization `20×`, `polar_cond` `r=0` sentinel shortcut into `stop_head`, and `3:2:2` turn-oversampling).
Checkpoint `#63` built, audited, and dual-env verified (`110/110` `p1cpu` + `110/110` `tf530`, sequential zero-rerun PASS) the backward-compatible **Nav VLA v4 recipe** in `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst` (`sha256 cc1aefc005f3dfcdc1d916629d2d119968f936561e0463a3685aa5af8a8df78a`):
- Soft STOP positives within `<= 1.0 m` remaining GT path (`5,701` frames vs `998`), `stop_uses_polar_cond=False`, dense `rem_dist_head` (`w=0.5`), `stop_label_smoothing=0.05`, natural-prior `1,9,3,3` quota (`~1.75×` STOP replay, `60/20/20` move split), `NUM_WORKERS=0` (zero `/dev/shm` usage), `faulthandler`, `30 min` NCCL timeout, in-loop held-out `train_cal_dev` validation every `250` steps with attempt-unique immutable GCS `best_snapshots/step_<N>_<uid>/` + anti-regression `best_bundle_pointer.json` and recursive `BEST_BUNDLE_READY.json` hashes.


## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Confirm `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst.sha256` (`cc1aefc005f3dfcdc1d916629d2d119968f936561e0463a3685aa5af8a8df78a`) exists via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - Confirm the destination `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v4_10pct_s17_k2500/` is empty before submit (`gcloud_orchard.sh storage ls` matches no objects); an old `best_bundle_pointer.json` there would make the step-250 pointer update refuse.
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, verify `GCS_CODE_TAR` points to `nav_e2e_code_v4_fsdp2.tar.zst` and `--mem=512G`, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export GCS_CODE_TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst \
       NAV_RECIPE=v4 \
       ARM=N0 \
       STEPS=2500 \
       SEED=17 \
       RUN_ID=nav_e2e_N0_v4_10pct_s17_k2500 \
       GCS_DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v4_10pct_s17_k2500 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_e2e_N0_v4_10pct_s17_k2500 \
       SBATCH_EXTRA="-J a15_nav_n0v4 --time=14:00:00"; \
       bash -s train_nav' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n0_v4_full2500_submit.txt`.
2. **Monitor on 1-Minute Cadence Through Step 30 AND Watch Step-250 First Held-Out `train_cal_dev` Validation Closely, Then 5-Minute Cadence:**
   - Watch `sacct` + GCS live logs via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - Verify at step 30: `NAV_RECIPE=v4`, `72/72` FP32 GDN, `59,111` samples / `56` scenes (`5/5` `EXCLUDE_SCENES`), `5,701` soft-STOP positives, `1,9,3,3` quota, finite `loss`/`rem_dist_loss`, peak VRAM `< 50 GiB`, RSS `< 250/512 GiB`.
   - Verify at step 250 (`~22 min` in): first FSDP2 in-loop `train_cal_dev` validation completes with NO deadlock, logs finite `val_terminal_stop_auroc`, `val_near1m_stop_auroc`, `val_rem_dist_mae_m`, `val_move3_acc` with `"is_best": true`, and exports `best_bundle/` locally; judge the step-250 `best_bundle_gcs_sync` event (`"snapshot_ok": true`, and `"pointer_ok": true` when the destination was empty at submit) and the immutable `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v4_10pct_s17_k2500/best_snapshots/step_250_<uid>/BEST_BUNDLE_READY.json` (`<uid>` = the event's `attempt_uid`). Do not judge `.../best_bundle_pointer.json` by its step: it moves only when a later validation is better, so it legitimately stays at an earlier step when a later validation is not better, and it may already name a later step when read late. `"pointer_regression_refused": true` means the destination was not empty at submit; the snapshot stays valid and training continues; report it. `.../best_bundle/` on GCS appears only after `TRAIN_COMPLETE`; its absence mid-run is not a failure.
   - Remember background shell 2h limit: cleanly restart the 5-min poller before 2h (or exit cleanly reporting current step so orchestrator hands off!).
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull full GCS live logs + `sacct`, diagnose exact root cause, write failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `run_summary.json`, `metrics.jsonl`, `TRAIN_COMPLETE`, `best_bundle/nav_policy_config.json`, `best_bundle/best_val.json` (if present), and `final_bundle/nav_policy_config.json` from `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v4_10pct_s17_k2500/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n0_v4_full2500/`.
   - Confirm BOTH `best_bundle/policy_weights.safetensors` and `final_bundle/policy_weights.safetensors` + `TRAIN_COMPLETE` exist on GCS.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_n0_v4_full2500.md` reporting full `val_history` across steps `250..2500` (`val_terminal_stop_auroc`, `val_near1m_stop_auroc`, `val_rem_dist_mae_m`, `val_move3_acc`, `best_val_step`), training convergence, cold-reload parity (`0.0` across all 4 heads), `72/72` FP32 GDN, `MaxRSS`, peak VRAM, and elapsed time.
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2**.
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
