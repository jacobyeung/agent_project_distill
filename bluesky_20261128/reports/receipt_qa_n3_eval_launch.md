# Receipt: lane `spatial_v2_v11/qa_n3_eval_launch` (trinity-2-18, 2026-12-03 from 08:34 EST)

Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Status file `logs/qa_n3_eval/status.txt` (one line per event, EST). Brief `briefs/brief_qa_n3_eval_launch.md`.

## What runs
| what | id | state at hand-back | what is left |
|---|---|---|---|
| N2 R0-dev reading `s2n_native` (`a15_r0_s2n_gen`, general, 1 GPU, 2 h limit, no `--nice`) | job 179970 | PENDING (QOSMaxJobsPerUserLimit) behind the gradient probe 179959, highest priority of our general jobs | runs when 179959 ends (about 10:50 EST), about 0.7 h; `N2_NATIVE_R0DEV` about 11:35 EST |
| driver (feeder, N3 waiter, death watch, read-outs) | pid 1629766 on trinity-2-18 | polling | everything below |

The driver (`stage/qa_n3_eval/driver.py`; state `logs/qa_n3_eval/driver_state.json`; polls `logs/qa_n3_eval/watch.txt`; stdout `logs/qa_n3_eval/driver.nohup`):
- polls Orchard once a minute while a job is within 15 minutes of its submission or start, or its log has stalled, else every 5 minutes; a running job's GCS live log must grow (two unchanged checks write `WATCH_STALL`);
- writes `EVAL_FAILED <name> <jobid> <state>` for any end but COMPLETED with outputs; after NODE_FAIL, PREEMPTED, BOOT_FAIL or REVOKED it makes one unchanged re-run under the label `<arm>_r2` (new prefixes, dry run first); any other failure is reported, not re-run;
- reads `logs/qa_native_retrain/status.txt` every minute for the chain waiter's anchored line `EVAL_READY filled and dry-run for <sha> (not submitted): EVAL_FILL_OK <sha> <uri> <dir>` written after 08:31:39; `EVAL_FILL_FAILED`, `N3_CHECK_FAILED`, `N3_INCOMPLETE`, `CHAIN_STOP` or `CHAIN_ALERT N3_` stops the N3 part with a `BLOCKED n3` line; it never runs the fill script;
- on EVAL_READY: general variants of the waiter's filled scripts, the self-checking dry run of each (`EVAL_DRY_PASS` x3, one retry after 5 minutes), `VARIANT_READY n3`, then the R0-dev reading, the slot check and the wrong-scene control, in that order, counting our general jobs before each (submits below 5, else `FEEDER ... waits` and a try every 3 minutes);
- read-outs: `N2_NATIVE_R0DEV`, `N3_R0DEV`, `N3_SLOT`, `N3_WRONG_SCENE`, then `N3_CRITERIA` and `PREDICTION_N3_SCORED`; exits with `FEEDER_DONE`, or `FEEDER_TIMEOUT` after 36 h.

Expected times (EST, if N3 ends about 13:25 and the general queue holds only the two band readings): EVAL_READY about 13:40; N3's R0-dev reading about 13:45-14:30 (`N3_R0DEV` about 14:35); slot about 14:30-15:30 (`N3_SLOT`; with R0-dev it decides gate candidacy, about 15:35); wrong scene about 15:30-16:15 (`N3_WRONG_SCENE`, `N3_CRITERIA`, `PREDICTION_N3_SCORED` about 16:20).

## The general variants (generator `stage/qa_n3_eval/make_gen_variants.py`; each variant has `<variant>.vs_<source>.diff` beside it)
- N2 (`stage/qa_n3_eval/n2/`): copies of `stage/qa_native_retrain/eval/r0dev_s3nn_native_{dry,submit}.sh` with partition and QOS `advanced/adv_4gpu_qos` -> `general/general_qos` (SBATCH_EXTRA, the helper's sbatch line, the dry run's `--test-only`), job name `a15_r0_s3nn_adv` -> `a15_r0_s2n_gen`, arm `s3nn_native` -> `s2n_native` (RUN_ID `r0dev_s2n_native_20261203`, prefixes `gs://cmu-gpucloud-jjyeung/spatial_v2/qa_native_retrain_20261202/eval_r0dev/{,live_logs/}s2n_native`, empty before submission), header comment, and the three blanks filled with N2's URI, sha256 `af281a74…` and the vis_layout attestation after `check_bundle_meta.py` printed `BUNDLE_META_OK` on the bundle's sidecar, dtype_manifest and model_config. Dry-run checker `dry_check_gen_n2.sh` = `dry_check_one.sh` with the same partition, QOS, job-name and arm changes. `EVAL_DRY_PASS s2n_native` (`logs/qa_n3_eval/dry_n2_1/`).
- N3 (made by the driver under `stage/qa_n3_eval/n3/<waiter's filled dir name>/`): the waiter's six filled scripts and the three slot helpers, each with only partition and QOS, the job names that carry the partition (`a15_r0_s3nn_gen`, `a15_r0_s3nnws_gen`; the slot job keeps `a15_nat_slot_s3nn`), header comments, local log and script directories (`logs/qa_n3_eval/`, `stage/qa_n3_eval/`, since this lane writes nowhere else) and the slot runner's count (our general jobs, refuse at 5, in place of advanced at 11) changed. Output prefixes are unchanged (`…/eval_r0dev/s3nn_native`, `…/eval_r0dev/s3nn_native_wrongscene`, `…/slot_diag/s3nn_native/slot`). Proven before N3 exists on the v1.2b stand-in: `EVAL_DRY_PASS` for all three (`logs/qa_n3_eval/dry_standin_n3/`).

## Read-outs (built before N3 exists; tools pinned by sha256 prefix in `readout_n3.py`)
- `stage/qa_n3_eval/readout_n2.py` = `stage/diag_tests/s2par_readout.py` with the arm and references changed (B1′, v12b_native, the raw-trained Stage-2 parent read natively); diff `readout_n2.vs_s2par_readout.diff`. On the parent's own file it reproduces `S2PARENT_NATIVE` exactly (direction mean −5.01 [−8.99, −1.06]).
- `stage/qa_n3_eval/readout_n3.py`: `r0` (readout_f5.sh's checks; `readout_b1p_r0dev_fixed.py` 9b6773cb for macro, micro and paired differences; family_table.py's statistic for families and the direction mean; gate v2.1 `Arm`/`t3()` for the R0-dev habit bands), `slot` (finish_slot_native_v2.sh's config binding; `slot_compare_v3.py` d2ba50fd against v1.1's pinned summary; `slot_interval.py` 4a73fca7), `ws` (finish_ws_v3.sh's checks; `readout_b1p_r0dev_fixed.py` and `scene_paired.py` 9cc61e78), `final` (N3_CRITERIA by design §3; P1-P6 and the causal reading by diagnosis §7 and the 02:30 amendment). On v12b_native's own readings it reproduces the recorded numbers: direction mean vs B1′ −4.14 [−8.08, −0.34], slot drop 1.06 PASS, wrong scene −0.64 [−1.61, +0.30], count_eq1 15.58 FAIL.
- `stage/qa_n3_eval/test_driver.py`: offline driver test (readiness and stop lines, the three read-outs and final on stand-in files) `DRIVER_TEST PASS 8/8` (`logs/qa_n3_eval/driver_test/`).

## Cross-check
A Claude Opus subagent (high effort, read-only) gave `readout_n3.py` a hostile read and returned ISSUES (7), 1 of them blocking. All seven were acted on before any N3 reading exists; the status line `CROSSCHECK` lists them.
- Blocking: an invalid slot reading counted toward the geometry sentence. It now counts as no reading.
- Thresholds use the unrounded macro. If "macro ≥ 53.60" and "paired diff ≥ +1.0" disagree, the screen is PENDING with a BOUNDARY note for the orchestrator to rule.
- Rescore mismatches make the screen PENDING.
- `gate_readout_v2_1.py` is now pinned.
- The prediction header's sha is now checked.
- `toolchain_calls_count` must be present and equal to 0.
- 52.60 ≤ macro < 53.60 is DEVELOPMENT_RESULT even without a valid slot reading.

Tool hashes are in `stage/qa_n3_eval/SHA256SUMS_tools_v2`. `stage/qa_n3_eval/readout_n3_v1.py.bak_unused` is an unused copy of the pre-fix version.

## Limits kept
No job on `advanced`; no `--nice`; no hold, release, cancel or change of any job; R0-dev only, no R1-dev file, no benchmark data, no training job; no Git; no deletion; no edit of an existing workspace file; new files only under `stage/qa_n3_eval/`, `logs/qa_n3_eval/` and `reports/`; at most two Orchard ssh sessions; GCS through `gcloud_orchard.sh`, new prefixes only, no weights downloaded.
