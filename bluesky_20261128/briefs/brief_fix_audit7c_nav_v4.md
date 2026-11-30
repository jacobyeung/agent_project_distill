# Lane: `spatial_v2_v11/fix_audit7c_nav_v4` — Close All 10 Astra-6.2 Audit #7c Findings (`2 P0 + 6 P1 + 2 P2`, Trinity CPU Only)

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit7c_verify_nav_v4.md`.
Astra-6.2 Audit #7c confirmed items 1 (`P0-1` frozen 84-ID trace population), 3 (`P1-4` `aux_polar` finiteness), 5 (30-min NCCL timeout), and 7 (nondefault-radius OSR) are cleanly CLOSED, and identified 10 surgical hardening fixes (`2 P0 + 6 P1 + 2 P2`) in `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`.
Fix ALL 10 findings cleanly, verify ALL 5 nav test files in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0) on `trinity-2-28` (CPU only), and back up `.prev_audit7c` + upload + re-download-verify `nav_e2e_code_v4_fsdp2.tar.zst` on GCS. **DO NOT touch Orchard at all** (Orchard `/project/community` is paused).

## Exact Fixes Required (All 10 Audit #7c Findings)

1. **`P0-A` (Direct snapshot / `best_bundle` eval admission — `orchard_eval_nav_launch.sh`):**
   - Require `BEST_BUNDLE_READY.json` (`REQUIRE_BEST_BUNDLE_READY=1`, exit `3` if missing) whenever ANY of these holds:
     - `GCS_BUNDLE_URI` is a pointer (`*/best_bundle_pointer.json`),
     - `GCS_BUNDLE_URI` targets a snapshot (`*/best_snapshots/*`) or `*/best_bundle` (with or without trailing `/`),
     - `LOCAL_BUNDLE_DIR` basename is `best_bundle`, or its parent dir basename is `best_snapshots`, or `BEST_BUNDLE_READY.json` is present.
   - A partial snapshot uploaded without `BEST_BUNDLE_READY.json` MUST exit `3` before any worker starts! Plain `final_bundle` without `BEST_BUNDLE_READY.json` stays unaffected.

2. **`P0-B` (Immutable local eval snapshot — `orchard_eval_nav_launch.sh`):**
   - When `LOCAL_BUNDLE_DIR` is used, NEVER verify in place and pass the live mutable directory to workers!
   - Instead, copy `LOCAL_BUNDLE_DIR` into a job-private immutable directory `${WORK}/local_bundle_snapshot` (`cp -a --no-dereference` / Python copy), run Step 5b READY + recursive SHA-256 verification on `${WORK}/local_bundle_snapshot`, and pass `${WORK}/local_bundle_snapshot` to ALL eval workers! That way concurrent training mutations to `LOCAL_BUNDLE_DIR` either cause a torn-copy hash mismatch (caught at Step 5b before any worker starts) or cannot affect already-staged workers.

3. **`P1-A` + `P1-B` + `P1-C` (Attempt-unique immutable GCS snapshots + remote file-set check + anti-regression pointer guard — `train_nav_vla.py`):**
   - Generate a fresh unique attempt suffix on every `sync_best_bundle_to_gcs` call: `<run_prefix>/best_snapshots/step_<step>_<attempt_uid>/` (e.g. `uuid.uuid4().hex[:12]`).
     - Eliminates stale `--no-clobber` weight reuse on incomplete-step retry (`P1-A`).
     - Eliminates uploading any file into an already-published snapshot dir on retry (`P1-B` — prior published snapshots are NEVER touched!).
   - Upload ONLY the exact files listed in `BEST_BUNDLE_READY.json["files"]` (sorted relative paths, never blind recursive copy!) with `--no-clobber` into `step_<step>_<attempt_uid>/`.
   - Before uploading `BEST_BUNDLE_READY.json`, list remote objects under `step_<step>_<attempt_uid>/` (`gcloud storage ls -r`) and verify the remote relative file set equals the exact manifest payload set (zero extra/missing files).
   - Upload `BEST_BUNDLE_READY.json` LAST with `--no-clobber`, read it back, and verify byte-for-byte match.
   - **Anti-regression pointer guard (`P1-C`):** Before writing `<run_prefix>/best_bundle_pointer.json`, check whether an existing `best_bundle_pointer.json` is already on GCS:
     - Distinguish cleanly between NotFound (object absent -> OK to write) vs transient transport/auth error (fail soft, do NOT overwrite!).
     - If an existing pointer is present and valid JSON with numeric `val_composite_score` and int `step`: if `existing_score > new_score` OR (`existing_score == new_score` and `existing_step >= new_step`), **REFUSE to overwrite** (log `pointer_regression_refused` and leave the superior/newer pointer untouched!).
     - Include `step`, `attempt_uid`, `gcs_uri`, `weights_file`, `weights_sha256`, `ready_sha256`, `val_composite_score` in `best_bundle_pointer.json`.

4. **`P1-D` (Strict pointer scope & field agreement — `orchard_eval_nav_launch.sh`):**
   - When resolving `GCS_BUNDLE_URI=<run_prefix>/best_bundle_pointer.json`:
     - Require `pointer["gcs_uri"]` (trailing `/` stripped) to match strictly `^<run_prefix>/best_snapshots/step_[0-9]+(_[A-Za-z0-9]+)?$` (same run prefix, no `..`, no cross-run target! Exit `4` otherwise).
     - Require non-empty valid `step` (int >= 0), `weights_file` (relative filename, no `/`, no `..`), `weights_sha256` (64-hex), `ready_sha256` (64-hex).
     - In Step 5b, verify `ready["step"] == pointer["step"]`, `ready["weights_file"] == pointer["weights_file"]`, `ready["weights_sha256"] == pointer["weights_sha256"]`, AND `sha256(staged BEST_BUNDLE_READY.json) == pointer["ready_sha256"]` (exit `3` on any mismatch!).

5. **`P1-E` (Effective STOP rule for `rem_dist` / `prob_or_rem_dist` — `eval_nav_closed_loop.py`):**
   - In `worker_ready_stop_rule_problems`: when `suppress_stop` is `False`:
     - If `stop_decision_mode in {"rem_dist", "prob_or_rem_dist"}`: REQUIRE `uses_threshold_rule is True` AND `stop_rem_dist_m` is a finite positive number (never accept `rem_dist` with `uses_threshold_rule=False` and `stop_rem_dist_m=None`!).
     - If `stop_decision_mode == "prob_or_rem_dist"`: ALSO require `stop_threshold` is a finite float in `[0, 1]`.
     - If `stop_decision_mode == "prob"` and `uses_threshold_rule is True`: require `stop_threshold` is a finite float in `[0, 1]`.

6. **`P1-F` (End-of-run `publish_best_bundle` exact payload upload + remote set equality — `orchard_train_nav_vla.sh` & `orchard_nav_s2_launch.sh`):**
   - In both launchers' `publish_best_bundle`:
     - Upload `WRITING` marker onto remote `BEST_BUNDLE_READY.json` first.
     - Upload ONLY the exact files listed in local `BEST_BUNDLE_READY.json["files"]` (no blind `cp -r`!).
     - List remote objects under `${dst_best}/` (`gcloud storage ls -r`) and verify the remote relative file set (excluding `BEST_BUNDLE_READY.json`) equals the EXACT local payload file set! If ANY stale/extra remote object exists from a prior export, **FAIL CLOSED** (leave `WRITING` marker in place, do NOT upload `BEST_BUNDLE_READY.json`, return non-zero!).
     - Only after exact remote set equality passes, upload the verified `BEST_BUNDLE_READY.json` LAST.

7. **`P2-A` (Zero `*.tmp` exclusion loophole — `train_nav_vla.py`, `orchard_train_nav_vla.sh`, `orchard_nav_s2_launch.sh`, `orchard_eval_nav_launch.sh`):**
   - In `write_best_bundle_ready`: write the atomic temp file strictly in `bundle_dir.parent` (or ensure the single atomic temp file is replaced into `BEST_BUNDLE_READY.json` before returning and never exists alongside a finalized bundle).
   - In ALL verifiers (`verify_best_bundle_ready` in Python, both training launchers, and `orchard_eval_nav_launch.sh`), **DO NOT skip `*.tmp` files anywhere** (top-level or nested)! Every file present in the bundle directory must be accounted for in `BEST_BUNDLE_READY.json["files"]`!

8. **`P2-B` (`Spatial-V2` `stop_threshold_explicit` provenance — `train_nav_vla.py` & `spatial_v2_nav_bridge.py`):**
   - Add `stop_threshold_explicit: bool = False` to `spatial_v2_nav_bridge.py`'s config (`NavS2Config` / `save_bundle` / `load_bundle`), wire `args.stop_threshold_explicit` from `train_nav_vla.py`, and preserve `stop_threshold_explicit=True` across save/cold-reload (defaulting cleanly to `False` on older bundles that lack the key).

## Testing, Dual-Env Verification & GCS Upload (`nav_e2e_code_v4_fsdp2.tar.zst`)
1. Add targeted unit tests in `test_nav_v4_stop_fix.py` covering ALL 10 findings:
   - Direct `best_snapshots/step_250_abc` URI (and `best_bundle` URI) WITHOUT `BEST_BUNDLE_READY.json` exits `3` before any worker starts.
   - `LOCAL_BUNDLE_DIR` eval snapshots into job-private dir so mutating `LOCAL_BUNDLE_DIR` after staging cannot change worker weights (and mutating before staging fails hash verification).
   - Incomplete-step retry creates a fresh `step_<N>_<uid2>` prefix (zero stale weights), retrying an already-published step never touches `step_<N>_<uid1>` (prior snapshot still passes exact-file-set verification!), and replaying a lower-score or older-step export refuses to regress `best_bundle_pointer.json`.
   - Pointer resolver rejects cross-run `gcs_uri`, `..` traversal, and `step` or `weights_file` mismatch against READY.
   - `worker_ready_stop_rule_problems` rejects `rem_dist` / `prob_or_rem_dist` with `uses_threshold_rule=False` and `stop_rem_dist_m=None` (both single-shard and identical multi-shard).
   - `publish_best_bundle` in both training launchers fails closed (leaving `WRITING`) when a stale extra object exists in the remote `best_bundle/` prefix.
   - A stray nested `tokenizer/junk.tmp` file is REJECTED by Python + training launchers + eval launcher (zero `*.tmp` exclusion loophole!).
   - Spatial-V2 bundle trained with explicit `--stop-threshold 0.35` preserves `stop_threshold_explicit=True` on cold reload (and `False` without CLI flag).
2. Run `bash -n` on all 3 launchers.
3. Save pre-change copies + unified diffs in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_v4_audit7c/diffs/` for clean Audit #7d spot-check.
4. Run ALL FIVE nav test files (`test_nav_e2e.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`, `test_nav_eval_orchard.py`, `test_nav_v4_stop_fix.py`) on `trinity-2-28` (CPU ONLY, `CUDA_VISIBLE_DEVICES=""`) in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0), staged under `/scratch/jjyeung/nav_v4_audit7c_tests_20261130/`.
5. Pack deterministically (`--numeric-owner --owner=0 --group=0`, NO `__pycache__` / `.pyc` / backups) into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_v4_audit7c/nav_e2e_code_v4_fsdp2.tar.zst` + `.sha256` (NEVER pipe `2>&1` into `zstd`/`tar`!).
6. Back up live `nav_e2e_code_v4_fsdp2.tar.zst` (+ `.sha256`) on GCS to `.prev_audit7c` (`--no-clobber`), upload single-stream via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, re-download to `/tmp/verify_nav_v4_audit7c_code/`, verify `sha256sum -c`, `zstd -dc | tar -tf -`, and byte-match every extracted file against `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`.
7. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_audit7c_nav_v4.md` and return a concise `<= 15`-line summary.

## Hard Constraints
- **DO NOT SSH to Orchard or submit ANY Orchard Slurm job!** (Orchard is paused.)
- **DO NOT touch `nav_e2e_code_v3_fsdp2.tar.zst` or `manifests/r2rce_g4_split_manifest.json`!**
- **ZERO deletions (`rm`, `rmdir`, `unlink`, `shutil.rmtree`, `Path.unlink`, `os.remove`, `git clean`)** anywhere, and avoid deletion tokens in shell grep patterns.
- **ZERO Git commands, ZERO GPU usage (`CUDA_VISIBLE_DEVICES=""` always).**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`** for GCS commands.
