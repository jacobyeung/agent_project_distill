# Lane: `spatial_v2_v11/fix_audit7d_final_nav_v4` — Final 7 Surgical Fixes from Audit #7d (`work_nav_e2e_vla`, Trinity CPU Only)

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit7d_verify_nav_v4.md`.
Orchestrator adjudication accepted 7 crisp, 1-to-5-line surgical fixes (and closed the theoretical concurrent-writer / mid-synchronous-mutation fuzz items as documented single-writer-per-`RUN_ID` invariants).
Apply ONLY these 7 surgical fixes cleanly in `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`, add targeted unit tests, run ALL FIVE nav test files in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0) on `trinity-2-28` (**SEQUENTIALLY**, NOT in parallel, so there is ZERO rendezvous port collision!), and back up `.prev_audit7d` + upload + re-download-verify the FINAL `nav_e2e_code_v4_fsdp2.tar.zst` on GCS. **DO NOT touch Orchard at all.**

## Exact 7 Surgical Fixes
1. **`P0` (`LOCAL_BUNDLE_DIR` normalization & root-symlink check — `orchard_eval_nav_launch.sh`):**
   - Before checking basename/parent or copying `LOCAL_BUNDLE_DIR`, refuse if `[[ -L "${LOCAL_BUNDLE_DIR%/}" ]]` (`exit 3`), AND canonicalize `LOCAL_BUNDLE_DIR` via Python `os.path.realpath` (checking both raw normalized path AND realpath for `best_bundle` / `best_snapshots/*`!) so `…/best_bundle/.` or a symlink alias can NEVER bypass `REQUIRE_BEST_BUNDLE_READY=1`!
2. **`P1` (Atomic snapshot directory — `orchard_eval_nav_launch.sh`):**
   - Always create the local bundle snapshot dir atomically with `mktemp -d "${WORK_ROOT}/local_bundle_snapshot.XXXXXX"` (zero check-then-mkdir race even when two launches share `WORK_ROOT`).
3. **`P1` (Strict `/:` directory-header filter — `train_nav_vla.py`, `orchard_train_nav_vla.sh`, `orchard_nav_s2_launch.sh`):**
   - In all three remote `gcloud storage ls -r` parsers, skip ONLY real GCS directory header lines matching `^gs://.*/:$` (ending in `/:`, NOT arbitrary filenames ending in `:`), and preserve any real object line ending in `:`.
4. **`P1` (Strict boolean `suppress_stop` — `eval_nav_closed_loop.py`):**
   - In `worker_ready_stop_rule_problems`, require `isinstance(suppress_stop, bool)` (and `isinstance(uses_threshold_rule, bool)`), rejecting numeric `0`/`1` or strings so `suppress_stop=0` can never skip validation!
5. **`P2` (Newline-delimited pointer resolution — `orchard_eval_nav_launch.sh`):**
   - Have the pointer-resolver Python snippet emit one field per line (`gcs_uri`, `step`, `weights_file`, `weights_sha256`, `ready_sha256`) and read them line-by-line (`IFS= read -r ...`) so URIs with spaces cannot shift fields (and refuse newlines inside pointer fields!).
6. **`P2` (Fail-fast `STOP_REM_DIST_M <= 0` — `orchard_eval_nav_launch.sh` & `nav_policy_worker.py`):**
   - Refuse `stop_rem_dist_m <= 0` (or non-finite) at argument parsing / launcher startup whenever `stop_decision_mode` uses `rem_dist` (`rem_dist` or `prob_or_rem_dist`) and STOP is not suppressed (instead of failing only at merge!).
7. **`P2` (`Spatial-V2` `model_config.json` calibration provenance — `spatial_v2_nav_bridge.py`):**
   - In `update_bundle_stop_threshold` (and `load_bundle`), when `nav_bridge_config.json` is absent and `model_config.json` is updated/loaded, persist AND read `stop_threshold_explicit` from `model_config.json` too!

## Testing, Sequential Dual-Env Verification & Final GCS Upload
1. Add targeted tests in `test_nav_v4_stop_fix.py` covering all 7 fixes (`best_bundle/.` & root symlink refusal, `mktemp -d` unique snapshot dir, `tokenizer/stale:` object detection in `ls -r` parser, numeric `suppress_stop=0` refusal, space-safe pointer parsing, fail-fast `STOP_REM_DIST_M=0`, and `model_config.json`-only Spatial-V2 calibration setting `stop_threshold_explicit=True`).
2. Run `bash -n` on all 3 launchers.
3. Run ALL FIVE nav test files on `trinity-2-28` (CPU ONLY, `CUDA_VISIBLE_DEVICES=""`) **SEQUENTIALLY** (`p1cpu` first, then `tf530`, NEVER simultaneously!) under `/scratch/jjyeung/nav_v4_audit7d_tests_20261130/`, confirming **100% PASS in BOTH envs with ZERO reruns**.
4. Pack deterministically (`--numeric-owner --owner=0 --group=0`, NO `__pycache__` / `.pyc` / backups) into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_v4_audit7d/nav_e2e_code_v4_fsdp2.tar.zst` + `.sha256`.
5. Back up live `nav_e2e_code_v4_fsdp2.tar.zst` (+ `.sha256`) on GCS to `.prev_audit7d` (`--no-clobber`), upload single-stream via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, re-download to `/tmp/verify_nav_v4_audit7d_code/`, verify `sha256sum -c`, `zstd -dc | tar -tf -`, and byte-match all 27 files against `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`.
6. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_audit7d_final_nav_v4.md` and return a concise `<= 15`-line summary.

## Hard Constraints
- **DO NOT SSH to Orchard or submit ANY Orchard Slurm job!**
- **DO NOT touch `nav_e2e_code_v3_fsdp2.tar.zst` or `manifests/r2rce_g4_split_manifest.json`!**
- **ZERO deletions (`rm`, `rmdir`, `unlink`, `shutil.rmtree`, `Path.unlink`, `os.remove`, `git clean`), ZERO Git, ZERO GPU.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`** for GCS commands.
