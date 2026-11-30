# Lane: `spatial_v2_v11/fix_audit7b_nav_v4` — Close All Remaining Astra-6.2 Re-Audit #7b Items (`work_nav_e2e_vla`, Trinity CPU Only)

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit7b_recheck_nav_v4.md`.
Astra-6.2 Re-Audit #7b confirmed all core math/training fixes (`P0-2`, `P0-4`, `P1-1`, `P1-3` at 3m, `P1-5`) are CLOSED, and identified 7 clean hardening items across `eval_nav_closed_loop.py`, `train_nav_vla.py`, `orchard_train_nav_vla.sh`, and `orchard_nav_s2_launch.sh`.
Fix ALL 7 items cleanly in `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`, verify all 5 nav test files in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0) on `trinity-2-28` (CPU only), and back up `.prev_audit7b` + upload + re-download-verify `nav_e2e_code_v4_fsdp2.tar.zst` on GCS. **DO NOT touch Orchard at all** (Orchard `/project/community` is paused).

## Exact Fixes Required (All 7 Remaining Re-Audit #7b Items)

1. **`P0-1` — Bind `--trace-stop-curve` to the frozen `train_cal_dev` population (`eval_nav_closed_loop.py`):**
   - Enforce unique episode IDs (no duplicate IDs in single-worker or sharded runs when tracing!).
   - Also validate against the frozen 84-ID calibration digest (`ordered_id_sha256 == "ac139568..."` / exact frozen ID set loaded from `manifests/r2rce_train_cal_dev_manifest.json` when running non-test real calibration, OR allow explicit `max_episodes` prefix subset of the exact 84 frozen IDs, while still supporting synthetic unit tests via an explicit test-only flag or checking that any IDs in a manifest matching real MP3D scenes must be a unique subset of the frozen 84 IDs!). Wait: keep it super clean and un-bypassable:
     - Store the frozen `TRAIN_CAL_DEV_EPISODE_IDS` (`frozenset` of the exact 84 string episode IDs from `r2rce_train_cal_dev_manifest.json`) in `eval_nav_closed_loop.py` (or read them from the sibling `manifests/r2rce_train_cal_dev_manifest.json` pinned by sha256 `9e7741e7a2b62676564e8a59947e8062a3d22c0b356be6a1c8efeb82c2579237`!).
     - In `assert_trace_allowed` (and `merge_worker_outputs`): require (a) `role == "TRAIN_CAL_DEV_CALIBRATION_ONLY"`, (b) `raw_split == "train"`, (c) non-eval split key, (d) all scenes in `TRAIN_CAL_DEV_SCENES`, (e) NO duplicate episode IDs, AND (f) every episode ID is in `TRAIN_CAL_DEV_EPISODE_IDS` (unless the manifest explicitly passes `--allow-synthetic-trace-ids` ONLY for `--tiny` synthetic unit tests, which is refused whenever `--tiny` is False!). Update the fake-Habitat trace tests in `test_nav_v4_stop_fix.py` to use real IDs from `TRAIN_CAL_DEV_EPISODE_IDS` (zero test-only bypass needed!).

2. **`P0-3` — Require non-null `worker_ready` STOP-rule fields in merge (`eval_nav_closed_loop.py`):**
   - In `cross_worker_config_mismatches` (and `merge_worker_outputs`), require `worker_ready` to be a non-empty `dict` on EVERY shard, and require `"stop_decision_mode"`, `"suppress_stop"`, and `"uses_threshold_rule"` to be non-`None` on EVERY shard (and when `uses_threshold_rule=True` and mode involves prob/rem_dist, require `"stop_threshold"` / `"stop_rem_dist_m"` to be non-`None` as applicable!). If all 4 shards omit `worker_ready` or return `None` for required fields, FAIL CLOSED!

3. **`P1-4` — Check `aux_polar` finiteness during validation (`train_nav_vla.py`):**
   - In `run_open_loop_validation`, include `aux_polar` in the finiteness check so a checkpoint with NaN/Inf `aux_polar` predictions sets `val_all_finite = False`, `val_composite_score = float("-inf")`, and can NEVER win `is_best`!

4. **New `P0` + `P1` — Immutable GCS `best_snapshots/step_<step>/` + atomic `best_bundle_pointer.json` (zero torn reads & never invalidates prior recoverable best!):**
   - In `train_nav_vla.py` (`sync_best_bundle_to_gcs`): instead of overwriting the mutable `${GCS_DST}/best_bundle/` with `WRITING` (which invalidated the previous best on GCS if the next upload failed!), upload each new best to an **immutable step prefix** `${GCS_DST}/best_snapshots/step_<step>/` (uploading all files + `tokenizer/` + `lm_config/` first, and `BEST_BUNDLE_READY.json` LAST inside that immutable step dir), and ONLY AFTER every file in `step_<step>/` succeeds, upload a small pointer file `${GCS_DST}/best_bundle_pointer.json` (`{"step": step, "gcs_uri": ".../best_snapshots/step_<step>", "weights_file": ..., "weights_sha256": ..., "val_composite_score": ...}`) LAST!
   - Also hash ALL files recursively (including `tokenizer/` and `lm_config/`) into `BEST_BUNDLE_READY.json` (`P1-2`!), and keep end-of-run `orchard_train_nav_vla.sh` / `orchard_nav_s2_launch.sh` uploading `best_bundle/` in safe order (`BEST_BUNDLE_READY.json` uploaded LAST after verifying all recursive hashes!).
   - In `orchard_eval_nav_launch.sh`: if the downloaded bundle contains `BEST_BUNDLE_READY.json`, verify `status == "READY"` and all recorded file sha256s BEFORE launching eval workers (fail closed on missing/mismatched hashes)!

5. **New `P1` — Raise NCCL process-group timeout to 30 minutes (`train_nav_vla.py`):**
   - Pass `timeout=datetime.timedelta(minutes=30)` to `dist.init_process_group(...)` (default 10m -> 30m) so rank-0 export + recursive hashing + 300 s GCS snapshot upload can NEVER trip the NCCL watchdog on ranks `1..3`!

6. **New `P1` — Preserve explicit training `--stop-threshold` (`train_nav_vla.py`):**
   - When `--stop-threshold` is explicitly passed on the CLI to `train_nav_vla.py`, set `stop_threshold_explicit=True` in `NavPolicyConfig` so a flat non-factorized bundle trained with explicit `--stop-threshold` preserves the threshold rule on cold reload without needing an eval override.

7. **New `P1` — Exact nondefault-radius OSR in offline curve (`eval_nav_closed_loop.py`):**
   - On no-crossing episodes in `compute_stop_calibration_curve`, compute OSR directly from `min(trace_dists) < radius` instead of reusing the stored 3 m `OSR` field!

## Testing, Dual-Env Verification & GCS Upload (`nav_e2e_code_v4_fsdp2.tar.zst`)
1. Add targeted unit tests in `test_nav_v4_stop_fix.py` covering ALL 7 fixes (duplicate/non-84 trace ID refusal, all-`None` `worker_ready` merge refusal, NaN `aux_polar` val refusal, immutable `best_snapshots/step_<N>/` + `best_bundle_pointer.json` preserving prior best on subsequent upload failure + recursive `tokenizer/` hash verification + `orchard_eval_nav_launch.sh` `BEST_BUNDLE_READY.json` gate, 30-min NCCL timeout config, explicit CLI `--stop-threshold` setting `stop_threshold_explicit=True`, and nondefault-radius OSR = 1 at 4 m under radius 5 m!).
2. Run `bash -n` on all 3 launchers.
3. Run ALL FIVE test files (`test_nav_e2e.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`, `test_nav_eval_orchard.py`, `test_nav_v4_stop_fix.py`) on `trinity-2-28` (CPU ONLY, `CUDA_VISIBLE_DEVICES=""`) in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0), staged under `/scratch/jjyeung/nav_v4_audit7b_tests_20261130/`.
4. Pack deterministically (`--numeric-owner --owner=0 --group=0`, NO `__pycache__` / `.pyc` / backups) into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_v4_audit7b/nav_e2e_code_v4_fsdp2.tar.zst` + `.sha256` (NEVER pipe `2>&1` into `zstd`/`tar`!).
5. Back up live `nav_e2e_code_v4_fsdp2.tar.zst` (+ `.sha256`) on GCS to `.prev_audit7b` (`--no-clobber`), upload single-stream via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, re-download to `/tmp/verify_nav_v4_audit7b_code/`, verify `sha256sum -c`, `zstd -dc | tar -tf -`, and byte-match all extracted files against `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`.
6. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_audit7b_nav_v4.md` and return a concise `<= 15`-line summary.

## Hard Constraints
- **DO NOT SSH to Orchard or submit ANY Orchard Slurm job!** (Orchard is paused.)
- **DO NOT touch `nav_e2e_code_v3_fsdp2.tar.zst` or `manifests/r2rce_g4_split_manifest.json`!**
- **ZERO deletions (`rm`, `rmdir`, `unlink`, `shutil.rmtree`, `Path.unlink`, `os.remove`, `git clean`)** anywhere, and avoid deletion tokens in shell grep patterns.
- **ZERO Git commands, ZERO GPU usage (`CUDA_VISIBLE_DEVICES=""` always).**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`** for GCS commands.
