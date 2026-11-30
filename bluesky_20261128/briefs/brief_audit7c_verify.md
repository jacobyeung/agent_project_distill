# Read-Only Spot-Verification Audit #7c: Nav VLA v4 Audit #7b Remediation (`work_nav_e2e_vla`)

You are a hostile, read-only code reviewer performing a targeted verification of the 7 fixes in Checkpoint `#61` (`1b58e9b`).
**Do NOT edit any files or design fixes.** Report only verified defects (`P0` / `P1` / `P2`) with exact `file:line` references, or `PASS` if all 7 items are cleanly closed with zero new bugs.

## What to Inspect
1. Diffs directory: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_v4_audit7b/diffs/`
2. Receipt: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_audit7b_nav_v4.md`
3. Previous audit: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit7b_recheck_nav_v4.md`
4. Live files under `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`:
   - `eval_nav_closed_loop.py`
   - `train_nav_vla.py`
   - `orchard_train_nav_vla.sh`
   - `orchard_nav_s2_launch.sh`
   - `orchard_eval_nav_launch.sh`
   - `test_nav_v4_stop_fix.py`
   - `test_nav_eval_orchard.py`

## Exact 7 Items to Verify
1. **`P0-1` (trace population):** Are `--trace-stop-curve` single-worker, sharded, and merge runs strictly bound to unique subsets of the frozen 84 `TRAIN_CAL_DEV_EPISODE_IDS` with no bypass flag?
2. **`P0-3` (effective STOP rule merge):** Does `cross_worker_config_mismatches` fail closed when all shards (or 1 shard) omit `worker_ready` or return `None` for required STOP-rule fields?
3. **`P1-4` (`aux_polar` finiteness):** Does NaN/Inf `aux_polar` during validation force `val_all_finite=False` and `-inf` score?
4. **New `P0` + `P1` + `P1-2` (immutable snapshots + atomic pointer + recursive hashes + eval gate):**
   - Does `sync_best_bundle_to_gcs` upload to `<run>/best_snapshots/step_<N>/` (`BEST_BUNDLE_READY.json` last, `--no-clobber`), verify read-back, and move `best_bundle_pointer.json` LAST without overwriting/invalidating any prior best on failure?
   - Does `BEST_BUNDLE_READY.json` hash ALL files recursively (`tokenizer/`, `lm_config/`, exact set)?
   - Does `orchard_train_nav_vla.sh` / `orchard_nav_s2_launch.sh` end-of-run `publish_best_bundle` write `WRITING` first and verified `READY` last?
   - Does `orchard_eval_nav_launch.sh` resolve `best_bundle_pointer.json` safely and verify `BEST_BUNDLE_READY.json` (all recursive hashes + exact file set + pointer agreement) BEFORE starting eval workers?
5. **New `P1` (NCCL timeout):** Is `timeout=timedelta(minutes=30)` passed to `dist.init_process_group` and `deepspeed.init_distributed`?
6. **New `P1` (explicit training `--stop-threshold`):** Does explicit CLI `--stop-threshold` persist `stop_threshold_explicit=True` without changing default flat v3 argmax behavior?
7. **New `P1` (nondefault-radius OSR):** On no-crossing episodes, does `compute_stop_calibration_curve` compute OSR at the requested radius directly from `min(trace dists union NE) < radius`?

## Output
Return a concise structured audit verdict (`PASS` or `FAIL` with exact `P0`/`P1`/`P2` table and `file:line` evidence). Keep output under 80 lines.
