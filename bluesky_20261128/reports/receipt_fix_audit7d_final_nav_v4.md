# Receipt: Nav VLA v4 fixes for the 7 accepted Audit #7d findings (2026-11-30)

Lane `spatial_v2_v11/fix_audit7d_final_nav_v4`. Work tree: `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/` (edited on trinity-2-18; tests on trinity-2-28). Audit: `reports/audit7d_verify_nav_v4.md`. Baseline: before any edit, the work tree byte-matched the live audit-7c tar (`e343c2f3…feae`).

## Result

- **All 7 accepted fixes are applied and tested.** The audit's P1 pointer-regression item and its P1 mid-run payload-integrity item stay closed as single-writer-per-`RUN_ID` invariants, per the orchestrator's ruling. The P2-A atomic-temp item was not in the accepted 7 and is unchanged.
- **Full suite on trinity-2-28** (CPU only, `CUDA_VISIBLE_DEVICES=""`, torch 2.11.0+cpu). The two envs ran **sequentially**: p1cpu 15:41:00–15:59:15Z, then tf530 15:59:15–16:17:40Z. There were **zero reruns**.
  - **p1cpu** (transformers 5.12.1): **110/110 passed** (1091 s).
  - **tf530** (transformers 5.3.0): **110/110 passed** (1102 s).
  - The 110 tests are the earlier 103 plus 7 new ones.
  - The one warning is the existing `requires_grad` scalar warning at `test_nav_v4_stop_fix.py:463`.
- `bash -n` returns 0 for all 3 launchers. The tested tree's `md5.txt` equals the work tree's.
- **New live code tar:** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst`, **195,877 B**, sha256 **`cc1aefc005f3dfcdc1d916629d2d119968f936561e0463a3685aa5af8a8df78a`**, uploaded 2026-11-30T16:18:30Z.
  - Same 31 members (27 files and 4 dirs), owner 0/0, no `__pycache__`, `.pyc` or backup files.
  - A repack produced the same sha256.
- **Backup:** the previous live tar (audit-7c `e343c2f3…feae`, 192,342 B) and its `.sha256` are at `.prev_audit7d`. Both were copied with `--no-clobber`, and the backup's sha256 was checked after download.
- **Re-download check** (`/tmp/verify_nav_v4_audit7d_code/`):
  - `sha256sum -c` OK.
  - `zstd -dc | tar -tf -` rc 0 0.
  - The member list equals the pack list.
  - **27/27 files byte-match** the work tree.
- **Untouched:**
  - `nav_e2e_code_v3_fsdp2.tar.zst` is still 134,262 B, 2026-11-30T05:59:32Z.
  - `r2rce_g4_split_manifest.json` is still `f164d97d…0b9dd9`, both live and packed.
  - Orchard was not touched: no SSH and no Slurm. No Git, no GPU, no deletions.

## Fixes

| # | Finding | File | Change |
|---|---|---|---|
| 1 | P0 local admission | `orchard_eval_nav_launch.sh` (step 3d) | A root symlink exits 3 (`[[ -L "${LOCAL_BUNDLE_DIR%/}" ]]`). Python then computes `normpath` and `realpath` and exits 3 if `normpath` is itself a symlink (for example `alias/.`) or any path holds a newline. The `best_bundle` / `best_snapshots/*` / READY-present checks run on **both** paths. `LOCAL_BUNDLE_DIR` is then replaced by its realpath, so staging copies only from the canonical directory. |
| 2 | P1 snapshot isolation | `orchard_eval_nav_launch.sh` (step 5) | The snapshot dir is always `mktemp -d "${WORK_ROOT}/local_bundle_snapshot.XXXXXX"`. The fixed name and the check-then-`mkdir` are gone. |
| 3 | P1 remote set equality | `train_nav_vla.py` `_gcloud_ls_objects`, `orchard_train_nav_vla.sh`, `orchard_nav_s2_launch.sh` | The `ls -r` parsers skip only lines that start with `gs://` and end in `/:` (the `^gs://.*/:$` directory headers). An object such as `tokenizer/stale:` is kept. |
| 4 | P1 STOP metadata | `eval_nav_closed_loop.py` `worker_ready_stop_rule_problems` | A non-null `suppress_stop` or `uses_threshold_rule` that is not a real `bool` (for example 0, 1, 0.0, or a string) is a problem (`… must be a bool`), and the shard is refused. |
| 5 | P2 pointer resolution | `orchard_eval_nav_launch.sh` (step 3c) | The resolver prints one field per line: `gcs_uri`, `step`, `weights_file`, `weights_sha256`, `ready_sha256`. A newline inside any field is refused. The shell requires exactly 5 lines and reads them with `IFS= read -r`. |
| 6 | P2 zero radius | `orchard_eval_nav_launch.sh`, `nav_policy_worker.py`, `eval_nav_closed_loop.py` | With STOP not suppressed, mode `rem_dist` or `prob_or_rem_dist` needs a finite radius > 0. Three places check it: (1) the launcher at startup when `STOP_DECISION_MODE` names such a mode (exit 2 before any pull); (2) `apply_stop_overrides` on the effective rule at worker startup, which also catches a bundle's own radius; (3) the evaluator at argument parsing (`ap.error`, exit 2). |
| 7 | P2 calibration provenance | `spatial_v2_nav_bridge.py` | `update_bundle_stop_threshold` writes `stop_threshold_explicit: true` into `model_config.json` whenever it updates that file. When `nav_bridge_config.json` is absent, `load_bundle` reads that key, and only a JSON `true` counts. |

## New tests (`test_nav_v4_stop_fix.py`, section 15)

- `test_eval_launcher_local_bundle_dot_alias_root_symlink_and_realpath_admission`:
  - `best_bundle/.`, `best_bundle/./` and `best_bundle//.` without READY exit 3.
  - A root alias symlink exits 3 in all three forms: bare, with a trailing `/` (both report "is a symlink") and with `/.` ("normalizes to the symlink").
  - A symlinked parent that hides `best_snapshots/` exits 3 through the realpath.
  - No worker starts in any of these cases.
  - A READY bundle given as `/.` verifies and is staged from its realpath.
- `test_eval_launcher_local_snapshot_dir_is_always_a_fresh_mktemp_dir`:
  - Static check on the launcher source.
  - Two launches sharing one `WORK_ROOT` get distinct `local_bundle_snapshot.XXXXXX` dirs.
  - A pre-existing fixed-name dir is left untouched.
- `test_gcs_ls_r_parsers_skip_only_directory_headers_and_keep_objects_ending_in_colon`:
  - `_gcloud_ls_objects` returns `tokenizer/stale:`, and the fake `ls -r` really emits `…/tokenizer/:` headers.
  - In both training launchers, a remote `tokenizer/stale:` fails the publish with `extra=['tokenizer/stale:']` and WRITING stays.
  - Once that object is moved aside, READY publishes.
- `test_merge_refuses_non_bool_suppress_stop_and_uses_threshold_rule`:
  - A unit matrix of 0, 1, 0.0 and strings.
  - A real `--merge-only` with `suppress_stop=0` fails on one shard and on two identical shards.
- `test_eval_launcher_pointer_fields_are_newline_delimited_and_space_safe`:
  - A run prefix `bkt/nav e2e space/…` resolves with the correct step, weights file and sha, then verifies and evaluates.
  - A newline in `gcs_uri` or in `weights_file` exits 4.
- `test_stop_rem_dist_zero_fails_fast_in_launcher_evaluator_and_worker`:
  - Worker: an override of 0 or inf is refused, and so is a bundle radius of 0. A suppressed rule or `prob` is accepted.
  - Evaluator: exits 2.
  - Launcher: `rem_dist`/0, `prob_or_rem_dist`/0.0 and `rem_dist`/1e999 all exit 2 with no bundle pull and no worker.
- `test_spatial_v2_model_config_only_calibration_persists_and_reloads_explicit`:
  - A Spatial-V2 bundle without `nav_bridge_config.json` reloads False, is calibrated to 0.42, then reloads True at 0.42.
  - A non-bool value of `1` reloads False.
  - A bundle with a bridge config keeps both files True.
- **Updated:** `test_eval_launcher_local_bundle_is_evaluated_from_a_job_private_snapshot` now reads the mktemp snapshot dir from the launcher log through `_snapshot_dir`.

## Locations

- Stage dir: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_v4_audit7d/`. It holds:
  - `diffs/prev_src/` (pre-change copies) and `diffs/*.diff` (8 files).
  - `pack.sh`, `pack.log`, `pack_repeat.log`.
  - `upload_verify.sh`, `upload_verify.log`.
  - `members_v4_audit7d.txt`.
  - `run_tests.sh` (sequential envs), `stage_tests_to_2_28.sh`.
  - `evidence/` (logs and md5 for every iteration).
  - `nav_e2e_code_v4_fsdp2.tar.zst` and `.sha256`.
- Test runs on trinity-2-28, under `/scratch/jjyeung/nav_v4_audit7d_tests_20261130/`:
  - `iter1`: the 8 targeted tests, p1cpu, 7/8 passed. The failure was a regex in my new test: the existing `inf` refusal text says `--stop-rem-dist-m`.
  - `iter1b`: that test after the regex fix, 1/1.
  - `iter2`: the full suite in both envs, sequential, 110/110 each.

## Risks and notes

- **Python before staging.** Fix 1 runs `HAB_PY` (`-I -B -c`) at step 3d. The step-3c pointer resolver already does this, so it adds no new dependency.
- **The launcher check covers only explicit modes.** It refuses a zero radius only when `STOP_DECISION_MODE` is set. A bundle whose own rule is `rem_dist` with a zero radius is refused by every worker at startup, not by the launcher.
- **Leftover snapshot dirs.** `mktemp` snapshot dirs accumulate under a reused `WORK_ROOT`, and nothing is deleted (no-deletion rule). The default `WORK_ROOT` is per job (`/tmp/a15_nav_evalhab_${JOB_TAG}`).
- **Killed ssh launcher session.** The ssh client that launched iter2 stayed attached and was killed at the harness's 10-minute limit. The test job ran in its own session (`setsid`, sid 1791301), kept running and finished normally.
