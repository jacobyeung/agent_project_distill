# Receipt: Nav VLA v4 fixes for the 7 open items of Astra Re-Audit #7b (2026-11-30)

Lane `spatial_v2_v11/fix_audit7b_nav_v4`. Work tree: `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/` (trinity-2-18). Audit: `reports/audit7b_recheck_nav_v4.md`.

## Result

- **All 7 items are fixed and tested.** All five nav test files pass on trinity-2-28 (CPU only, `CUDA_VISIBLE_DEVICES=""`, torch 2.11.0+cpu):
  - **99/99 in p1cpu** (transformers 5.12.1, 828 s).
  - **99/99 in tf530** (transformers 5.3.0, 829 s).
  - The previous 90 tests still pass, a rewrite of the GCS-sync test included, and 9 tests are new.
  - `bash -n` returns 0 for all 3 launchers.
  - The tested tree's `md5.txt` equals the work tree's.
- **New live code tar:** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst`, **183,186 B**, sha256 **`1cde88f4574d67c7643189445c052df561e4616a6ca4242bc93fe85811ed855b`**, uploaded 2026-11-30T14:38:14Z.
  - It has the same 31 members as before, owner 0/0, and no `__pycache__`, `.pyc`, or backup files.
  - A repack produced the same sha256.
- **Backup:** the previous live tar (the SIGBUS tar `1e7a0546…6d8d`, 173,870 B) and its `.sha256` are now at `.prev_audit7b`. Both were copied with `--no-clobber`, and the backup's sha256 was checked after download.
- **Re-download check** (`/tmp/verify_nav_v4_audit7b_code/`):
  - `sha256sum -c` OK.
  - `zstd -dc | tar -tf -` rc 0 0.
  - The member list equals the pack list.
  - **27/27 files byte-match** the work tree.
- **Untouched:**
  - `nav_e2e_code_v3_fsdp2.tar.zst` is still 134,262 B with timestamp 2026-11-30T05:59:32Z.
  - `r2rce_g4_split_manifest.json` is still `f164d97d…0b9dd9`, both live and packed.
  - Orchard was not touched: no SSH and no Slurm. No Git, no GPU, no deletions.

## Fixes

| Item | File | Change |
|---|---|---|
| P0-1 trace population | `eval_nav_closed_loop.py` | Adds `TRAIN_CAL_DEV_EPISODE_ID_ORDER` (the 84 frozen ids in manifest order) and `TRAIN_CAL_DEV_EPISODE_IDS`, pinned to manifest sha256 `9e7741e7…9237` and ordered-id sha256 `ac139568…1f17`. A test checks both against `manifests/r2rce_train_cal_dev_manifest.json`. `assert_trace_allowed` now also requires a non-empty, duplicate-free `episode_ids` list inside the frozen 84. `assert_trace_episode_ids_allowed` runs again on the loaded episodes (before any worker or output) and on the merged rows. There is no bypass flag. A prefix through `--max-episodes` is still allowed because it is a subset. Traced summaries record `trace_population` (`n_episodes`, `ordered_id_sha256`, `is_full_frozen_train_cal_dev`). |
| P0-3 effective-rule merge | `eval_nav_closed_loop.py` | `worker_ready_stop_rule_problems` runs inside `cross_worker_config_mismatches`, so every merge checks it, single-shard merges included. Every shard needs a non-empty `worker_ready` dict whose `stop_decision_mode`, `suppress_stop`, and `uses_threshold_rule` are not null, and the mode must be valid. An unsuppressed threshold rule in `prob`/`prob_or_rem_dist` mode needs `stop_threshold`; `rem_dist`/`prob_or_rem_dist` needs `stop_rem_dist_m`. All shards reporting `None` now fails the merge. |
| P1-4 `aux_polar` finiteness | `train_nav_vla.py` | `run_open_loop_validation` ANDs a per-sample `isfinite(aux_polar)` check into the finiteness flag. Any NaN or Inf polar output sets `val_all_finite=False` and the score to `-inf`, so that checkpoint never wins `is_best`. |
| New P0 + P1, and P1-2: immutable snapshots, pointer, recursive hashes | `train_nav_vla.py` | `--gcs-best-dst` is now the **run prefix**. A path ending in `/best_bundle` is refused at argument parsing. Each new best uploads to `<run>/best_snapshots/step_<N>/` with `--no-clobber`: top-level files first, then `tokenizer/` and `lm_config/`, then `BEST_BUNDLE_READY.json` **last**. The trainer then reads the snapshot's READY marker back. Only on a byte match does it write `<run>/best_bundle_pointer.json` (`step`, `gcs_uri`, `weights_file`, `weights_sha256`, `ready_sha256`, `val_composite_score`). A failed sync never moves the pointer, so the previous best stays recoverable. A re-sync of an existing step (for example after a requeue) is refused. `metrics_live.jsonl` stays at `<run>/`. `BEST_BUNDLE_READY.json` now hashes **every file recursively** (`hash_scope: "recursive"`). The Python check requires the files on disk to be exactly the listed set, ignoring `*.tmp`. |
| End-of-run upload | `orchard_train_nav_vla.sh`, `orchard_nav_s2_launch.sh` | The mid-run flag is now `--gcs-best-dst "${GCS_DST}"`. `verify_best_bundle_ready` now checks hashes recursively and requires the exact file set. A new `publish_best_bundle` uploads in order: a WRITING marker onto the remote READY name, top-level files, subdirectories, then the verified READY **last**. It replaces the unordered `cp -r best_bundle`. |
| Eval gate | `orchard_eval_nav_launch.sh` | Step 3c accepts `GCS_BUNDLE_URI=…/best_bundle_pointer.json`. It validates the pointer, resolves it to its `best_snapshots/step_<N>` prefix, and pins the weights and READY sha256. Step 5b runs before any eval worker whenever a staged bundle has `BEST_BUNDLE_READY.json` or comes from a pointer. It requires status READY, recursive hashes, the exact file set, and agreement with the pointer, and exits 3 otherwise. A `final_bundle` without a marker is unaffected. |
| New P1: NCCL timeout | `train_nav_vla.py` | `DIST_PG_TIMEOUT = timedelta(minutes=30)`. `init_default_process_group` passes it to `dist.init_process_group`, and `deepspeed.init_distributed(timeout=DIST_PG_TIMEOUT)` gets it too. |
| New P1: explicit training τ | `train_nav_vla.py` | `--stop-threshold` now defaults to `None`, and `parse_args` resolves it to 0.5. An explicit value sets `stop_threshold_explicit=True` in `NavPolicyConfig` and in `run_summary.json`, and values outside [0, 1] are refused. Neither training launcher passes `--stop-threshold`, so default runs keep the v3 argmax for flat heads. |
| New P1: OSR at other radii | `eval_nav_closed_loop.py` | For an episode where no threshold fires, OSR is `min(trace dists ∪ NE) < radius`. This equals navrun's `min(distances)`, because trace step i holds `distances[i]` and NE is the final distance. The stored 3 m `OSR` is no longer reused. |

The test fixtures needed two changes:

- **Real ids in fake Habitat tests.** The fake-Habitat trace tests now use real frozen ids. Fake episode k becomes `TRAIN_CAL_DEV_EPISODE_ID_ORDER[k]` in a calibration scene. Its "relabeled val_unseen" twin is id `[k+40]` and keeps its val_unseen scene. No test-only bypass exists.
- **Fake worker reports its STOP rule.** The fake policy worker (`test_nav_eval_orchard.py`) now reports its effective STOP rule, as `nav_policy_worker.apply_stop_overrides` does.

## New tests (`test_nav_v4_stop_fix.py`; section 13 plus 2 in section 12)

1. **`test_trace_population_bound_to_frozen_84_ids_unique_and_unbypassable`**
   - The pinned ids and digests equal the manifest.
   - The trace is refused for duplicate ids (one allowed id repeated 3×, or 84 ids plus a repeat), a foreign id (`99999`), and missing or empty ids.
   - The same refusals hold in single-worker, 2-shard, and merge modes, before any worker starts.
   - `trace_population` appears in the single-worker and merged summaries.
2. **`test_merge_fails_closed_when_shards_omit_or_null_the_effective_stop_rule`**
   - The merge refuses when `worker_ready` is absent, `None`, or `{}`, when any of the three required fields is null or popped on every shard, when `stop_threshold` or `stop_rem_dist_m` is null, or when the mode is invalid.
   - A suppressed trace with `stop_threshold=None` is accepted.
   - A 1-shard merge without `worker_ready` is refused.
3. **`test_nan_aux_polar_validation_is_non_finite_and_never_best`**: NaN or Inf `aux_polar` with finite logits gives `val_all_finite=False` and score `-inf`, never best, for factorized and flat heads. A missing `aux_polar` is fine.
4. **`test_gcs_best_sync_immutable_snapshots_pointer_last_and_prior_best_survives`**
   - Step 250: a snapshot plus READY last, then the pointer.
   - Step 500: the weights upload fails, so the pointer stays at 250 and `step_250` is byte-identical and still verifies.
   - Step 750: the pointer moves to 750.
   - Re-syncing step 250 with different content: no object is overwritten and the pointer stays at 750.
   - Refusals: timeout, missing binary, unlisted file, `…/best_bundle` destination, non-recursive marker, and WRITING marker.
5. **`test_best_bundle_ready_hashes_tokenizer_and_lm_config_recursively`**: a changed, lost (moved), or extra `tokenizer/` or `lm_config/` file fails the Python check and both launcher checks. `*.tmp` files are ignored.
6. **`test_process_group_timeout_is_30_minutes`**: the arguments captured from `init_process_group` include a 30-minute timeout, and a real gloo group is initialized through the helper.
7. **`test_explicit_training_stop_threshold_survives_cold_reload`**
   - Unit checks on `parse_args`.
   - Real single-process flat N0 runs: with `--stop-threshold 0.35` the reload has `stop_threshold_explicit=True` and uses the threshold rule; without it, `False` and argmax.
8. **`test_nondefault_radius_osr_on_no_crossing_episode_uses_trace_minimum`**: a closest approach of 4 m gives OSR 1 at radius 5 m and OSR 0 at 3 m. This holds even when the closest point is the final position (NE).
9. **`test_end_of_run_best_bundle_upload_ready_last_after_writing`**
   - Runs each launcher's own `publish_best_bundle`: WRITING first, READY last.
   - A failed retry leaves WRITING, never the old READY next to new blobs.
   - A successful retry verifies.
10. **`test_eval_launcher_best_bundle_ready_gate_and_pointer`**
    - A full launcher run resolves the pointer, verifies the snapshot, and evaluates it.
    - Exit 3 before any worker for a tampered tokenizer, a WRITING marker, an unlisted file, or a pointer whose weights sha256 disagrees.
    - Exit 4 for a malformed pointer.
    - A plain `final_bundle` is unaffected.

Updated tests: the 2-rank FSDP2 CLI GCS test now checks snapshots and the pointer, and that the old destination is refused. The launcher-wiring and READY-marker tests now check `--gcs-best-dst ${GCS_DST}` and `publish_best_bundle`.

## Locations

- Diffs against the pre-change files: `stage/nav_code_v4_audit7b/diffs/`. The pre-change copies are in `/scratch/jjyeung/nav_v4_audit7b_tests_20261130/prev_src_audit7b/` on trinity-2-18.
- Pack and upload: `stage/nav_code_v4_audit7b/{pack.sh,pack.log,upload_verify.sh,upload_verify.log,members_v4_audit7b.txt}`.
- Test runs: `/scratch/jjyeung/nav_v4_audit7b_tests_20261130/{iter1 (targeted, 18/18 p1cpu), iter2 (full)}` on trinity-2-28. Log copies are in `stage/nav_code_v4_audit7b/evidence/`.

## Risks and notes

- **Interface change: `--gcs-best-dst`** now takes the run prefix. The old `…/best_bundle` value exits with an argparse error. Both launchers in this tar pass the new form; an external caller using the old form fails fast at startup instead of writing into the mutable prefix.
- **Old READY markers are refused.** Markers without `hash_scope: "recursive"` (top-level hashes, written by the audit-7 or SIGBUS code) fail the new checks. No such bundle exists on GCS: the N0 v4 run (job 177653) died with nothing uploaded, and the N1 v4 run (job 177683) never started training.
- **Snapshot cost.** Mid-run snapshots keep every best on GCS, with no deletion. That is one bundle per new best: about 18 GB for N0/N1 and about 40 GB for Spatial-V2. The 300 s budget may not cover a 40 GB Spatial-V2 snapshot; the sync then fails soft, the pointer stays put, and the end-of-run upload still runs.
- **`--no-clobber` skips silently.** The trainer therefore detects a pre-existing `step_<N>` through the READY read-back and does not move the pointer.
- **Eval launcher tag.** With a pointer `GCS_BUNDLE_URI`, `BUNDLE_TAG` is the run name. With a direct snapshot URI, it is `step_<N>`.
