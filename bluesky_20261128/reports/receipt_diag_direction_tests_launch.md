# Receipt: lane `spatial_v2_v11/diag_direction_tests_launch` (trinity-2-18, 2026-12-03 from 02:39 EST)

Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Status file `logs/diag_tests/status.txt`.

## What was submitted
- `preempt`, as built (`stage/diag_direction/band/merge_job_band_submit_v3.sh`, sha ad2413ec): merge A **179883** (bgeo, bemb, bl0) and merge B **179884** (bl8, bl16). The submission wrapper ran under `timeout 150`.
- `general` only, via the detached feeder: zero-slot **179889** (`a15_dirzero_gen`), then the Stage-2 parent's native reading and the five band readings as their bundles land. Nothing of this lane went to `advanced`.

## General variants (each diff sits beside its variant in `stage/diag_tests/`)
- `submit_slot_zero_gen.sh` (`.vs_built.diff`) changes four things: PART/QOS become `general`/`general_qos`, the job name becomes `a15_dirzero_gen`, `--nice=50` is added, and the jobscript directory moves to `logs/diag_tests/jobscripts`. `dryrun_check_zero_gen.sh` (`.vs_built.diff`) calls the variant and writes its dry runs to `logs/diag_tests/dryruns`. Result: DRYRUN_CHECK_PASS.
- `r0dev_dirdiag_s2par_native_4311adb4_gen_{dry,submit}.sh` (`.vs_built.diff`): arm suffix `_adv` becomes `_gen` (RUN_ID and the GCS output and live-log prefixes), the job name becomes `a15_r0_dirdiag_gen`, the SBATCH_EXTRA partition/QOS become `general`/`general_qos` with `--nice=50`, the helper default partition/QOS become `general`, and the test-only line moves to `general`. Result: DRYRUN_CHECK PASS.
- `make_band_r0dev_gen.sh` (`.vs_built.diff`): arm suffix becomes `_gen`, the job name becomes `a15_r0_dirband_gen`, partition/QOS become `general`/`general_qos` with `--nice=50`, the output directory becomes `stage/diag_tests/band_r0dev/`, and its self-check now refuses `advanced`. The stand-in dry run passed. The feeder generates and dry-runs each real member before submitting it.
- One deviation from "partition-only" changes: jobscripts, dry runs and generated scripts now land under `stage/diag_tests/` and `logs/diag_tests/`, because the brief allows new files only there.

## Detached processes (no session dependence)
- Feeder `stage/diag_tests/feeder.py`: polls every 120 s and submits only when `squeue -u jjyeung -h -p general | wc -l` < 4 and fewer than 2 lane jobs are on `general`. It submits one job per poll, in order zero, s2par, then band members as they upload. It discovers band members from `DIRBAND_UPLOADED` in the merge live logs, then generates and dry-runs each one. State is in `logs/diag_tests/feeder_state.json` and polls in `logs/diag_tests/feeder_status.txt`.
- Finisher `stage/diag_tests/finisher.py`: runs one ssh poll per 60 s (squeue + sacct). Live-log growth is checked every minute for the first 15 min of a run and every 5 min after; two unchanged checks write `WATCH_STALL`. Its death watch writes `TEST_FAILED <name> <jobid> <state>`. It runs the read-outs, which write `ZERO_DECISION`, `S2PARENT_NATIVE` and `BAND_DECISION`. State is in `logs/diag_tests/finisher_state.json` and polls in `logs/diag_tests/finisher_status.txt`.
- The two processes share two ssh lock slots (`logs/diag_tests/ssh_slot{0,1}.lock`), so at most 2 Orchard sessions run at once.

## Read-outs (rules unchanged)
- `zero_readout.py` and `band_readout_v2.py` run as built.
- New plumbing for test 2: `stage/diag_tests/s2par_readout.py`. It copies `family_table.py`'s paired statistic unchanged and compares against B1′, v12b_native, B1′ phase 1 and the parent read raw. Its plumbing test (v12b_native as the stand-in arm) reproduces the report's −4.14 [−8.08, −0.34] against B1′: `logs/diag_tests/s2par_readout_plumbing_test.out`.

## Not done, by rule
- No R1-dev file was read, no training was run, and the mask-off chain was not submitted.
- No Git and no deletions.
- No job other than this lane's was touched.
- Failed jobs are not re-run automatically; a re-run needs a new label or suffix (the output prefixes refuse reuse).
