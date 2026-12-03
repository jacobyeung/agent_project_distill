# Receipt: lane `spatial_v2_v11/devdir98_readings_launch` (trinity-2-18, 2026-12-03 from 12:50 EST)

Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Status lines: `logs/dd98_read/status.txt`.

## What runs
Three detached processes (`setsid nohup python3 -B stage/dd98_read/dd98_lane.py <role>`), started 12:54:46 EST:

| role | pid | what it does | log |
|---|---|---|---|
| feeder | 1848612 | submits the five readings in order n3, b1p_primary, n2, b1p_phase1, s2par on `general`; one submission per poll, polls at least 180 s apart; submits only when `squeue -u jjyeung -h -p general` counts 3 or fewer jobs and at most 1 of this lane's jobs is on `general`; submits nothing while `logs/dd98_read/PAUSE` exists; one re-run per reading (`<name>_r2_submit.sh`) when `stage/dd98_read/state/rerun_<name>` (watcher) or `logs/dd98_read/RERUN_<name>` (orchestrator) exists; on a submission without a job id it looks once by job name, then writes `BLOCKED submit` and stops | `logs/dd98_read/feeder.log`, `submit_<label>.out` |
| watch | 1848613 | death watch on every submitted job: polls every 60 s in the 10 minutes after a submission or a start, after an alarm and while a job leaves the queue, otherwise every 300 s; a `WATCH` note per running job at every 5-minute check (every 30 min while pending); `READ_RUNNING`, `ALARM` at 1.3 x expected hours, `READ_DONE <label> <jobid>` (COMPLETED and `merged_receipt.json` present), `READ_FAILED <label> <jobid> <state>` with the live-log tail in `logs/dd98_read/live_<label>_<jobid>.tail`; NODE_FAIL, BOOT_FAIL and PREEMPTED request the one re-run, any other failure is reported and waits for `logs/dd98_read/RERUN_<name>` | `logs/dd98_read/watch.log` |
| finish | 1848614 | for each done reading: fetches `merged_receipt.json` and the receipt tar into `stage/dd98_read/preds/<label>/`, extracts `merged_preds.jsonl`, checks the model identity against the script's pin (B1′ readings also need `B1P_STAGE_OK` with the pinned export sha256 in the live log, since both B1′ exports share the evaluator's identity hash), the eval manifest sha256 `49379726…` and the frozen item set `6a9d7dd8…` (`PREDS_OK` or `BLOCKED readout input`); then writes `DD98_N3_VS_B1P`, `G0_NAT`, `G0_RAW` and `CONTEXT` lines; full read-out lines go to `logs/dd98_read/readouts.txt` | `logs/dd98_read/finish.log` |

Every status line has the form `YYYY-MM-DD HH:MM:SS EST KEYWORD <label> <jobid> ...`, so a wait can anchor on `^[0-9-]+ [0-9:]+ E[SD]?T KEYWORD <label> <jobid>`.

## The five readings (`stage/dd98_read/scripts/`, sha256 in `SHA256SUMS`)
| order | label | script | from | GPUs | limit | nice | expected h (measured rate, 1 GPU) |
|---|---|---|---|---:|---|---|---:|
| 1 | n3 | `n3_submit.sh` | filled `stage/dir_causal/read/filled/n3_e58af63c1efccd3e_20261203T174255Z/dd98_n3_native_submit.sh`, unchanged (bundle sha `e58af63c…c428`, switches user_turn / markers on / mrope native, QNR guard attested) | 1 | 02:30 | none | 1.81 |
| 2 | b1p_primary | `b1p_primary_submit.sh` | `stage/dir_causal/read/scripts_g0b/` (1 shard) | 1 | 04:00 | none | 3.06 |
| 3 | n2 | `n2_submit.sh` | built `scripts/dd98_n2_native_submit.sh` + `--nice=50` | 1 | 02:30 | 50 | 1.81 |
| 4 | b1p_phase1 | `b1p_phase1_submit.sh` | `scripts_g0b/` (1 shard) + `--nice=50` | 1 | 04:00 | 50 | 2.75 |
| 5 | s2par | `s2par_submit.sh` | built `scripts/dd98_s2par_native_submit.sh`, unchanged (already `--nice=50`) | 1 | 02:30 | 50 | 1.84 |

- **Differences from the built scripts** (`<label>_submit.vs_built.diff`, `<label>_dry.vs_built.diff`): B1′ primary and B1′ phase 1: `NUM_SHARDS` 2 → 1, `--gpus-per-node` 2 → 1, `-c` 32 → 16, `--time` 02:30 / 02:00 → 04:00 (the design's rule: hours x 1.30 rounded up to 30 min; 3.06 h and 2.75 h on one GPU); B1′ phase 1 and N2: `--nice=50` added. N3 and s2par: identical. Output and live-log prefixes are the built scripts' (`gs://…/dir_causal_20261203/eval_devdir98/<protocol>`), empty before this lane; the held 4-GPU pack `dd98_g0` is not used.
- **Dry runs** (`logs/dd98_read/dry_<label>.out`, 12:50-12:53 EST): DRYRUN_CHECK PASS for all five; the sbatch line of each variant shows `--gpus-per-node=1` and the right limit and nice. `sbatch --test-only` answered `QOSMaxSubmitJobPerUserLimit` (five of our jobs were on `general`), which the check does not depend on.
- **Re-run variants** `<label>_r2_submit.sh` differ only in `RUN_ID` (+`_r2`), the out and live prefixes (+`_r2`) and the job name (+`r`) (`<label>_r2_submit.vs_first.diff`).
- **Item set.** Each reading is bound to the frozen answer-free digest by the read-out's own `load()` (6,782 items, 97 rooms); a mismatch blocks every read-out that uses it.

## Read-outs (by rules already fixed)
- `DD98_N3_VS_B1P`: `readout_devdir98_v3.py gap` on N3 and B1′ primary (D, room-clustered 95% interval, SE, per-family point differences); the family intervals from the same 10,000 room draws (seed 0) by `stage/dd98_read/famci.py`, which imports the frozen read-out (sha256 checked, `bca0e86f…`) and asserts its family points equal the read-out's; `WEAK_SCREEN_B MET` iff D ≥ -1.0 and no family difference below -2.0 on unrounded point estimates (condition (b) of `N3_WEAK_CLAIM_SCREEN_RULING` only).
- `G0_NAT` (N2 - B1′ phase 1) and `G0_RAW` (s2par native - B1′ phase 1): the read-out's own `gap` verdict and line; a FAIL line says it means "did not meet the training trigger", not a closed gap.
- `CONTEXT`, no rule: N3 - N2; N2 - s2par native; (N3 - B1′) - (N2 - B1′ phase 1) (`dod`); N3 - v12b_native only if a v12b_native reading on DevDir-98 exists (none existed at launch; none is added).
- Self-tests: `readout_devdir98_v3.py selftest` 27/27 PASS with `/home/jjyeung/.local/bin/python` (numpy 2.2.6, the design lane's interpreter); `famci.py` reproduced the read-out's D and interval on a synthetic pair; the fetch path was exercised on an old R0-dev output in the scratchpad (it fetched, extracted and refused the item set as it should).

## Queue at launch (12:49 EST)
Our `general` jobs: 180064 `a15_r0_s3nn_gen` running; 180066 `a15_nat_slot_s3nn`, 180069 `a15_r0_s3nnws_gen`, 180035 and 180057 `a15_r0_dirband_gen` pending: 5, the submit limit. The feeder's first submission (N3) waits until two of them have left `general`. None of these, no `advanced` job, and neither 174491 nor 174492 is touched.

## Constraints kept
No Git; no deletion; no edits to existing files (new files only under `stage/dd98_read/`, `logs/dd98_read/`, `reports/`); no R1-dev file, no benchmark data, no training job; nothing large on `/scratch` (4.9 GB free at launch; the receipt tars are a few MB; a tar above 200 MB is refused, not fetched; a failed copy with under 50 MB free writes `BLOCKED disk` and stops the finisher).
