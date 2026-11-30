# Read-Only Final Verification Audit #7d: Nav VLA v4 Audit #7c Remediation (`work_nav_e2e_vla`)

You are a hostile, read-only code reviewer performing a final targeted verification of the 10 fixes in Checkpoint `#62`.
**Do NOT edit any files or design fixes.** Report only verified defects (`P0` / `P1` / `P2`) with exact `file:line` references, or `PASS` if all 10 findings from Audit #7c are cleanly closed with zero new bugs.

## What to Inspect
1. Diffs directory: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_v4_audit7c/diffs/`
2. Receipt: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_audit7c_nav_v4.md`
3. Previous audit: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit7c_verify_nav_v4.md`
4. Live files under `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`:
   - `eval_nav_closed_loop.py`
   - `train_nav_vla.py`
   - `spatial_v2_nav_bridge.py`
   - `orchard_train_nav_vla.sh`
   - `orchard_nav_s2_launch.sh`
   - `orchard_eval_nav_launch.sh`
   - `test_nav_v4_stop_fix.py`

## Exact 10 Items to Verify
1. **`P0-A`:** Direct `best_snapshots/*` and `best_bundle` URIs (GCS or local) REQUIRE `BEST_BUNDLE_READY.json` (`exit 3` if missing) before any worker starts.
2. **`P0-B`:** `LOCAL_BUNDLE_DIR` is copied into job-private `${WORK_ROOT}/local_bundle_snapshot` (`--no-dereference`, symlink refused), verified there, and passed to all workers.
3. **`P1-A/B/C`:** `gcs_sync_best_bundle` writes to a fresh attempt-unique `best_snapshots/step_<N>_<uid>/` (verifying empty prefix, uploading only exact READY payload files, checking post-upload remote set equality, uploading READY last + byte read-back), and refuses pointer regression on `best_bundle_pointer.json` (handling NotFound vs read error cleanly).
4. **`P1-D`:** `orchard_eval_nav_launch.sh` pointer resolver rejects cross-run targets, `..`, invalid step/URI/filename/sha fields (`exit 4`), and enforces `step`, `weights_file`, `weights_sha256`, and `ready_sha256` agreement with READY (`exit 3`).
5. **`P1-E`:** `eval_nav_closed_loop.py` `worker_ready_stop_rule_problems` rejects `rem_dist`/`prob_or_rem_dist` with `uses_threshold_rule=False` or missing/invalid `stop_rem_dist_m`.
6. **`P1-F`:** Both training launchers' `publish_best_bundle` upload exact READY payload files per file and fail closed (leaving `WRITING`) if remote `ls -r` differs from the payload set.
7. **`P2-A`:** Zero `*.tmp` exclusion loophole in Python or shell verifiers; atomic temps written in bundle parent dir.
8. **`P2-B`:** `SpatialV2NavConfig.stop_threshold_explicit` persists across save/cold-reload (defaulting `False` on older bundles).

## Output
Return a concise structured audit verdict (`PASS` or `FAIL` with exact `P0`/`P1`/`P2` table and `file:line` evidence). Keep output under 60 lines.
