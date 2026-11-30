# Receipt: Nav VLA v4 fixes for the 10 Astra Audit #7c findings (2026-11-30)

Lane `spatial_v2_v11/fix_audit7c_nav_v4`. Work tree: `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/` (trinity-2-18). Audit: `reports/audit7c_verify_nav_v4.md`.

## Result

- **All 10 findings (2 P0, 6 P1, 2 P2) are fixed and tested.** All five nav test files ran on trinity-2-28 (CPU only, `CUDA_VISIBLE_DEVICES=""`, torch 2.11.0+cpu):
  - **p1cpu** (transformers 5.12.1): **103/103 passed** (995 s).
  - **tf530** (transformers 5.3.0): **102/103 passed** (980 s).
    - The failure was `test_train_cli_fsdp2_2rank_gcs_best_sync_and_transient_failure`. The torch rendezvous hit `EADDRINUSE` on port 51785 because both envs ran in parallel and raced for free ports. That is a port collision in the test harness, not a code failure.
    - A plain rerun of that one test on a tree with identical md5 passed 1/1 (`iter2b`).
  - The earlier 99 tests still pass, with updated assertions where the snapshot layout changed. 4 tests are new: 3 eval/merge tests and 1 Spatial-V2 provenance test.
  - The mid-run GCS sync test and the end-of-run publish test were rewritten to cover the new findings.
  - `bash -n` returns 0 for all 3 launchers.
  - The tested tree's `md5.txt` equals the work tree's.
- **Real-gcloud parser check** (read-only, metadata only):
  - `_gcloud_ls_objects` parsed the real `gcloud storage ls -r` output of an existing nested `final_bundle/` into 7 relative paths.
  - NotFound was detected correctly for `ls` on a missing prefix and for `cat` on a missing pointer.
  - An existing JSON object was read as `present`.
- **New live code tar:** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst`, **192,342 B**, sha256 **`e343c2f32aab975af09fe7e3393dc36bde3c5d44701a73840d8a3143a989feae`**, uploaded 2026-11-30T15:23:59Z.
  - Same 31 members as before, owner 0/0, no `__pycache__`, `.pyc`, or backup files.
  - A repack produced the same sha256.
- **Backup:** the previous live tar (audit-7b `1cde88f4…855b`, 183,186 B) and its `.sha256` are now at `.prev_audit7c`. Both were copied with `--no-clobber`, and the backup's sha256 was checked after download.
- **Re-download check** (`/tmp/verify_nav_v4_audit7c_code/`):
  - `sha256sum -c` OK.
  - `zstd -dc | tar -tf -` rc 0 0.
  - The member list equals the pack list.
  - **27/27 files byte-match** the work tree.
- **Untouched:**
  - `nav_e2e_code_v3_fsdp2.tar.zst` is still 134,262 B, 2026-11-30T05:59:32Z.
  - `r2rce_g4_split_manifest.json` is still `f164d97d…0b9dd9`, both live and packed.
  - Orchard was not touched: no SSH and no Slurm. No Git, no GPU, no deletions.

## Fixes

| Finding | File | Change |
|---|---|---|
| P0-A best-bundle admission | `orchard_eval_nav_launch.sh` | New step 3d sets `REQUIRE_BEST_BUNDLE_READY=1` for any of these: a pointer URI; a GCS URI matching `*/best_snapshots/*` or `*/best_bundle` (with or without a trailing `/`); a `LOCAL_BUNDLE_DIR` named `best_bundle`, or whose parent is `best_snapshots`, or that holds `BEST_BUNDLE_READY.json`. Step 5b then runs and exits 3 if the marker is missing, before any worker starts. A plain `final_bundle` without a marker is unaffected. |
| P0-B immutable local snapshot | `orchard_eval_nav_launch.sh` | `LOCAL_BUNDLE_DIR` is copied (`cp -a --no-dereference`) into the job-private `${WORK_ROOT}/local_bundle_snapshot`, or into a fresh `mktemp` sibling if that name already exists. Step 5b verifies the copy, and every worker gets only the copy. A copy error or any symlink in the copy exits 3. |
| P1-A/B attempt-unique snapshots + remote set | `train_nav_vla.py` | Each `gcs_sync_best_bundle` call writes to a fresh `<run>/best_snapshots/step_<N>_<uuid12>/`. Order: (0) `ls -r` proves the prefix is empty; (1) only the files in the READY payload are uploaded with `--no-clobber`, one `cp` per relative directory, never `-r`; (2) `ls -r` must equal the payload set exactly; (3) READY is uploaded last with `--no-clobber` and read back byte for byte. A published snapshot is never written again. |
| P1-C pointer anti-regression | `train_nav_vla.py` | Before the pointer write, `gcloud storage cat` reads the existing pointer. NotFound (`matched no objects`) allows the write. Any other error is `pointer_read_failed` and leaves the pointer untouched. A valid existing pointer with a higher score, or the same score at the same or a later step, is kept (`pointer_regression_refused`, logged). A non-finite new score is refused. An unparseable existing pointer may be replaced. The pointer (schema v2) now carries `attempt_uid`. |
| P1-D strict pointer scope | `orchard_eval_nav_launch.sh` | `gcs_uri` must match `^<same run>/best_snapshots/step_([0-9]+)(_[A-Za-z0-9]+)?$` with no `..`. `step` must be an int ≥ 0 equal to the `step_<N>` in the URI. `weights_file` must be a plain filename. Both sha256 fields must be 64 hex characters. Any failure exits 4. Step 5b also requires READY's `step`, `weights_file`, `weights_sha256`, and READY sha256 to equal the pointer's, or exits 3. |
| P1-E effective STOP rule | `eval_nav_closed_loop.py` | When STOP is not suppressed: `rem_dist` and `prob_or_rem_dist` need `uses_threshold_rule is True` and a finite positive `stop_rem_dist_m`. `prob_or_rem_dist`, and `prob` with the threshold rule, need a finite `stop_threshold` in [0, 1]. Bools and strings are rejected as numbers. |
| P1-F end-of-run publish | `orchard_train_nav_vla.sh`, `orchard_nav_s2_launch.sh` | `publish_best_bundle` order: WRITING marker; one `cp` per file in the local READY payload; `gcloud storage ls -r ${dst}/` must equal the payload set (READY excluded); only then READY. A stale extra or missing object fails closed: WRITING stays, READY is not uploaded, and the function returns non-zero. |
| P2-A no `*.tmp` exemption | `train_nav_vla.py`, both training launchers, eval launcher | No verifier skips `*.tmp` anywhere. `write_best_bundle_ready`, `mark_best_bundle_writing` and `best_val.json` now write their temp file into the bundle's parent (`_atomic_write_text(..., tmp_dir=parent)`). |
| P2-B Spatial-V2 provenance | `spatial_v2_nav_bridge.py`, `train_nav_vla.py` | `SpatialV2NavConfig.stop_threshold_explicit: bool = False` is saved through `asdict` and loaded through the known-fields filter, so older bundles reload as False. The trainer wires `args.stop_threshold_explicit`. `update_bundle_stop_threshold` sets the flag True for Spatial-V2 bridge configs. |

## New and updated tests (`test_nav_v4_stop_fix.py`; fake worker in `test_nav_eval_orchard.py`)

- **`test_gcs_best_sync_immutable_snapshots_pointer_last_and_prior_best_survives` (rewritten)**
  - A step-500 attempt that fails mid-upload leaves its stale weights only in its own prefix. The retry goes to a new uid with the fresh weights, and the torn prefix is never touched again.
  - Retrying the already-published step 250 at a lower score leaves `step_250_<uid1>` byte-identical and still verifying, and the pointer is refused.
  - Replays of an older step at the same score, and an identical replay of the current step, are both refused.
  - A transient `cat` error leaves the pointer alone; after recovery a better step moves it.
  - An extra object planted mid-upload, a silently dropped object, and a non-fresh prefix all fail.
  - An unparseable existing pointer gets replaced.
  - Pure-function unit checks cover `pointer_update_refusal`.
- **`test_end_of_run_best_bundle_upload_ready_last_after_writing`**
  - Upload is per file, never `-r`.
  - In both launchers, a stale extra object (`tokenizer/stale_from_old_export.json`) leaves WRITING, never uploads READY, and returns non-zero.
  - A nested `tokenizer/junk.tmp` is rejected by the launcher check.
- **`test_best_bundle_ready_hashes_tokenizer_and_lm_config_recursively`**: a nested `*.tmp` is now refused (`unlisted`) by the Python check and both launcher checks.
- **New `test_eval_launcher_best_admission_strict_pointer_and_no_tmp_exemption`**
  - Direct `best_snapshots/step_250_abc` and `.../best_bundle`, with and without a trailing `/`, without READY all exit 3 with 0 workers started.
  - A strict uid pointer evaluates.
  - The resolver exits 4 on 12 bad pointers: cross-run, `..`, step/URI mismatch, bad step type, and bad `weights_file`/sha fields.
  - Step 5b exits 3 when READY's step or `weights_file` disagrees with the pointer, or when a `tokenizer/junk.tmp` is present.
  - A plain `final_bundle` is unaffected.
- **New `test_eval_launcher_local_bundle_is_evaluated_from_a_job_private_snapshot`**
  - Two shards: shard w0 overwrites the live weights right after staging. Both shards still hash the identical verified weights from `${WORK_ROOT}/local_bundle_snapshot`, and the snapshot file has a different inode.
  - A bundle mutated before staging exits 3 on a sha256 mismatch.
  - A nested `.tmp` file, a local `best_bundle` or `best_snapshots/<x>` without READY, and a symlink all exit 3.
  - A local `final_bundle` evaluates from its copy.
- **New `test_effective_stop_rule_rem_dist_requires_threshold_rule_and_finite_radius`**
  - Unit matrix of the rules.
  - The real `apply_stop_overrides` output passes.
  - A real `--merge-only` rejects `rem_dist` with `uses_threshold_rule=False` and `stop_rem_dist_m=None`, both on a single shard and on two identical shards, and accepts the effective rule.
- **New `test_spatial_v2_explicit_training_stop_threshold_provenance_survives_cold_reload`**
  - Real 2-rank FSDP2 Spatial-V2 CLI runs: with `--stop-threshold 0.35` the reload has `stop_threshold_explicit=True` (bridge config, `load_bundle` cfg and meta); without the flag it is False.
  - A bundle with the key stripped reloads as False.
- **CLI FSDP2 GCS test**: checks attempt-uid snapshot URIs, per-snapshot verification, and the pointer's `attempt_uid`.

## Locations

- Pre-change copies:
  - `stage/nav_code_v4_audit7c/diffs/prev_src/`
  - `/scratch/jjyeung/nav_v4_audit7c_tests_20261130/prev_src_audit7c/` on trinity-2-18
- Unified diffs: `stage/nav_code_v4_audit7c/diffs/*.diff`, 8 files.
- Pack and upload: `stage/nav_code_v4_audit7c/{pack.sh, pack.log, pack_repeat.log, upload_verify.sh, upload_verify.log, members_v4_audit7c.txt, run_tests.sh, stage_tests_to_2_28.sh}`.
- Test runs on trinity-2-28, under `/scratch/jjyeung/nav_v4_audit7c_tests_20261130/`:
  - `iter1`: targeted, 10/11 passed; the failure was a test-config error.
  - `iter1b`: that test after the fix, 1/1.
  - `iter2`: full, both envs.
  - `iter2b`: the tf530 port-collision rerun.
- Log copies: `stage/nav_code_v4_audit7c/evidence/`.

## Risks and notes

- **Eval disk cost.** `LOCAL_BUNDLE_DIR` is now copied into `WORK_ROOT`: about 18 GB for N0/N1 and about 40 GB for Spatial-V2 under `/tmp`. GCS bundles are unaffected.
- **Pointer check-then-write is not atomic.** No GCS generation precondition is used. Only rank 0 of one run writes the pointer, so a race needs two concurrent jobs writing the same run prefix.
- **End-of-run `best_bundle/` cannot shrink.** A re-run into the same `GCS_DST` whose payload lacks an object left by an earlier export now fails closed and leaves WRITING. No deletion is allowed, so the operator must use a fresh `GCS_DST` (or the user removes the stale object). The READY-gated eval of `.../best_bundle` would reject that prefix anyway.
- **Cost of a mid-run sync.** Three more cheap gcloud calls (pre-upload `ls -r`, post-upload `ls -r`, pointer `cat`), all within the same 300 s budget. Because attempts are never reused, each failed attempt leaves a partial prefix without READY, which no reader accepts.
- **Stale `*.tmp` leftovers.** A crash mid-export can leave a `*.tmp` inside `best_bundle/`. The next `write_best_bundle_ready` then lists and hashes it, so it is uploaded rather than ignored. Each such tmp path is recreated and replaced by the next export of that file.
- **`rm_guard` false positive.** It queued my grep loop over launcher deletion tokens in `agent/PENDING_USER_COMMANDS.md`. It deletes nothing; a NOTE row under it says to tick it off.
