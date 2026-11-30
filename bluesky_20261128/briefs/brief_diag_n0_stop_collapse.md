# Lane: `spatial_v2_v11/diag_n0_stop_collapse` — Root-Cause Analysis of `N0` (`JOB 177638`) `36.3%` OSR vs `0.33%` SR (`median max_stop_prob = 0.00067`)

## Context
Official 600-episode closed-loop Habitat Mesa evaluation of `N0` (`JOB 177638`, `val_unseen_600_s0`, `600/600` episodes, `0` blank frames, `72/72` FP32 GDN) completed cleanly in `46m52s`:
- **`OSR = 36.33%`** `[31.8%, 40.7%]`, **`collision_rate = 5.07%`**, **`policy p50/p95 = 56.9 / 61.8 ms`**.
- Yet **`SR = 0.33%`**, **`STOP = 7 / 119,611` actions (`0.006%`)**, **`median max_stop_prob = 0.00067`** — even though `N0` had `99.7%` STOP recall / `99.4%` STOP precision in its last-quarter training window (`JOB 177444`)!

Your goal is a **read-only, CPU-only scientific & code diagnosis** (NO edits to repo code, NO deletions, NO Git, NO Slurm, NO GPU, NO tuning on `val_unseen_600_s0`!) that isolates the exact root cause and recommends the cleanest, 100% leak-free fix for Stage-4b (`N0`/`N1`/`Spatial-V2 v1.1`) before we train `Spatial-V2 v1.1` Stage-4b.

## Exact Diagnostic Checks
1. **Analyze `N0`'s 600-ep `episodes.jsonl` (`/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_n0_full600/episodes.jsonl`):**
   - Stratify `OSR=1` (`218` eps) vs `OSR=0` (`382` eps): quantiles (`p10/p25/p50/p75/p90/p95/p99/max`) of `max_stop_prob`, `mean_stop_prob`, `min_pred_polar_r_m`, `min_dist_to_goal_m`, `NE`, `TL`, `collision_rate`, and action mix (`F/L/R`).
   - Compute AUROC / rank correlation between `max_stop_prob` and `OSR`, and between `min_pred_polar_r_m` and `min_dist_to_goal_m` / `OSR`. Does `p_stop` or `pred_polar_r_m` separate goal-reaching episodes from non-reaching episodes, or is STOP completely dead/uncalibrated?
   - Inspect the `7` episodes where `N0` DID emit STOP (`stopped == True`): `min_dist_to_goal_m`, `NE`, `SR`, `steps`, `max_stop_prob`, `scene`.
   - Per-scene breakdown across all 11 MP3D `val_unseen` scenes (`OSR`, `NE`, `coll`, `median max_stop_prob`).
2. **Audit `train_nav_vla.py`, `nav_policy.py`, `nav_dataset.py`, `eval_nav_closed_loop.py`, `nav_policy_worker.py`, and `logs/nav_n0_full2500/metrics.jsonl`:**
   - Check `metrics.jsonl` (`logs/nav_n0_full2500/metrics.jsonl` and `logs/nav_n1_full2500/metrics.jsonl`) across steps `1..2500`: when did `stop` recall/precision hit `90% / 95% / 99%`? Quantify exact STOP sample reuse count (`20,000` STOP draws / `~1,000` unique STOP frames = ~`20` epochs!).
   - Check EVERY possible train-vs-eval mismatch:
     - `stop_loss` formula in `nav_policy.py` (unweighted BCE on `12.5%` positive rate -> prior logit `log(1/7) = -1.95` vs `pos_weight`!),
     - `factorized_stop_head` + `subgoal_cond_move`,
     - `nav_dataset.py` vs `eval_nav_closed_loop.py` (`height_m`, `hfov_deg`, `rgb_px=512 -> resize 256 JPEG q90` vs live `rgb_px=256` lossless PNG/array, `history_mode=hybrid_4g4r`, `proprio_mode=none`, `drop_prev_action`, `tokenize_instructions`, `act_step_cached` vs `forward`!).
     - Check whether `train_nav_vla.py` evaluates `train_cal_dev` during training or saves intermediate checkpoints (e.g., step 500/1000/1500/2000).
   - Check what `train_cal_dev` (`5` excluded scenes) assets exist locally or on GCS so we know how fast a **strictly leak-free `train_cal_dev` calibration/ablation** can run!
3. **Deliver Actionable, Evidence-Backed Diagnosis:**
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/diag_n0_stop_collapse.md` (and save a compact copy of the design record in `/data2/jjyeung/agent_project_data/distill_design/NAV_STOP_COLLAPSE_DIAG_20261130.md`) containing:
     1. Exact quantitative findings from `600`-ep `N0` `episodes.jsonl` + `metrics.jsonl`.
     2. Ranked root causes (distinguishing verified code/math bugs vs STOP memorization/overfitting vs `1/8` BCE prior bias vs `proprio_mode=none` vs `10%`-split sample size).
     3. The **minimal, fair, matched, 100% leak-free remediation options** (Option A: `train_cal_dev` threshold/temperature calibration on existing `N0`/`N1` bundles if AUROC shows signal; Option B: training recipe fix for `N0`/`N1`/`Spatial-V2` such as `pos_weight` / label smoothing / fewer steps or larger R2R-CE train split + `train_cal_dev` validation checkpoint selection — with exact expected H100 wall-clock cost).
   - Return a crisp `<= 15`-line summary.

## Hard Constraints
- **STRICTLY READ-ONLY on code & data:** ZERO edits to `/scratch/jjyeung/repo_distill_push`, ZERO deletions, ZERO Git, ZERO Slurm, ZERO GPU.
- **NO `val_unseen_600_s0` hyperparameter tuning:** `episodes.jsonl` is inspected purely to diagnose what happened; any threshold/hyperparameter selection must use `train_cal_dev` only.
- **No broad NFS scans** (`/data2` write ONLY the exact named design record file).
