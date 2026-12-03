# Lane: `spatial_v2_v11/diag_direction_tests_launch` — run the three built no-training tests of the direction loss and read them out by their fixed rules

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`; write the zone as `EST` in status lines.

## Why

The frozen gate refused to seal the Spatial-V2 question-answering candidate last night: it trails the matched control (the plain backbone trained on the same rows), and the loss sits in the relative-direction question families. A diagnosis on the development set R0-dev (`reports/diag_direction_deficit.md`; read all of it, sections 6 to 9 twice) located the loss in the language-model weights after Stage 2 but could not say which part of the training put it there. It built three no-training tests with decision rules fixed before any result, and submitted none. The next training run costs about 43 GPU-hours of our only 4-GPU block and will be chosen at about 17:00 EST today, when the native-layout retraining (N3) has been read. These tests must be read out before then, or that choice is a guess. Your job: launch them, watch them, read them out by the fixed rules, change nothing in the rules.

## The tests (commands in the `TEST_READY` line of 02:30 EST in `logs/diag_direction/status.txt`; rules in section 6 of the report)

1. **Zero-slot reading** of v1.2b on the native layout (`stage/diag_direction/tests/`, `submit_slot_zero.sh`, read-out `zero_readout.py`): does the presence of the slot stream cost direction points. About 1 GPU-hour.
2. **Stage-2 parent read natively** (`stage/diag_direction/tests/r0dev_dirdiag_s2par_native_4311adb4_adv_*.sh`): where the loss arises on the native path. About 0.7 GPU-hours. Reported with room-clustered intervals as the report's tables are.
3. **Band merges** (`stage/diag_direction/band/`, v3 scripts): two CPU merge jobs on `preempt`, then five R0-dev readings of about 0.7 GPU-hours each, read-out `band_readout_v2.py`.

## The one thing that must change: the queue

The scripts were built for 1-GPU jobs on `advanced`. **Nothing of this lane may run on `advanced`.** Tonight's 4-GPU jobs run there back to back, and a 1-GPU job of ours on `advanced` blocks the next 4-GPU job under our QOS limit and loses the node to other users (it happened yesterday at 17:05 EST; the rule is in force). So:

- Every GPU job of this lane goes on `general` (`-p general -q general_qos`, 1 GPU, one node; the QOS runs ONE job of ours at a time and holds FIVE submitted). Make a `general` variant of each submit and dry-run script that differs from the built one only in partition, QOS, job name, `--nice=50` and new output and log prefixes if the built ones name the partition; keep a diff file beside each; the self-checking dry run must pass on the variant before it is submitted. The repository already holds `general` variants of the scripts these were derived from (for example the slot attempt `179417`/`179412` family and `stage/r1dev/eval_v2/b0_prefill32_gen1_*`); use them as the pattern.
- `general` also carries tonight's navigation trace jobs (names starting `a15_nav_`), which have priority: their waiters submit when fewer than five of our jobs are on `general` and wait otherwise. **Never submit when `squeue -u jjyeung -h -p general | wc -l` is 4 or more, and keep at most 2 of this lane's jobs on `general` at a time.** A detached feeder with a status file does the submitting, one poll every 2 minutes at most, so nothing depends on your session.
- The two CPU merge jobs go on `preempt` as built (no GPU). Submit them first; they do not wait for anything.
- Order on `general`: zero-slot, then the parent's native reading, then the five band readings as their bundles land.
- You hold, release, cancel or change no job that is not yours. `174491` and `174492` are never touched; the `advanced` jobs `179459`, `179488`, `179485`, `179550` and any job named `a15_s3_f5nn` belong to tonight's chain; the `a15_nav_*` jobs on `general` belong to the navigation waiters.

## Read-outs
Each test's detached finisher runs the built read-out when its job has ended and writes one line: `ZERO_DECISION <PRESENCE_COSTS|PRESENCE_USED|NO_PRESENCE_EFFECT|INCONCLUSIVE> <Z, interval, n>`, `S2PARENT_NATIVE <the per-family table's direction rows and the direction mean against B1′ and against v12b_native, with intervals>`, `BAND_DECISION <LOWER_HALF_NOT_SHOWN|LOCALIZED b|NON_ADDITIVE|DISTRIBUTED|INCONCLUSIVE> <the five recoveries with intervals>`. The rules, thresholds and statistics are the report's; you change none, and if a read-out script fails you fix the plumbing only and say so. A job that fails for an infrastructure reason is re-run once unchanged; a second failure is reported, not worked around.

## Limits
- R0-dev only. No R1-dev file of any kind; nothing under `logs/gate_v3/QUARANTINE_R1DEV_GOLD_EQUIVALENT_DO_NOT_OPEN/`; no benchmark data. Per-item R0-dev files stay under `stage/diag_direction/`, `stage/diag_tests/`, `logs/diag_direction/` and `logs/diag_tests/`; none reaches a training-data lane or the repository.
- No training of any kind; the mask-off chain in `stage/diag_direction/fix/` is not submitted.
- Orchard: plain `ssh orchard`, `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90` (150 for submissions), at most 2 sessions at a time, one poll a minute per watcher. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, new prefixes only; no weight downloads to Trinity.
- If the permission classifier refuses an `ssh orchard` command, do not try another route and do not ask anyone to run it: write `BLOCKED classifier` with the exact command and carry on with the rest.
- Trinity: compute nodes only; no broad scans of `/home` or `/data*`; exact paths; if a session or copy dies or hangs, stop without retry loops and report.
- No Git. No deletions of any kind, by you or by scripts you run. Write any file whose text contains deletion command words with the Write tool, not a shell heredoc. No edits to existing workspace files (make variants under `stage/diag_tests/`); nothing under `/scratch/jjyeung/repo_distill_push`; new files under `stage/diag_tests/`, `logs/diag_tests/` and `reports/`.
- You will be made to hand back after a stretch of waiting: every submission still to come, every watch and every read-out is a detached process with a status file and anchored waits (`^[0-9-]+ [0-9:]+ E[SD]?T KEYWORD` plus the job id), each with a death watch on the job (a job that leaves the queue without its completion marker writes `TEST_FAILED <name> <jobid> <state>`).

## Launch and monitoring cadence
After each submission check both that the job exists in the queue and, once it runs, that its log advances, every minute; two empty one-minute checks on a running job mean debug at once. Once a job is stably progressing, check every 5 minutes (the detached watcher takes this over), and drop back to one minute if a signal regresses.

## Status file
`logs/diag_tests/status.txt`, one line per event, ET time first. Keywords: `STARTED`, `VARIANT_READY <test> <diff file> dry PASS`, `SUBMITTED <test> <jobid> <partition>`, `FEEDER <pid and rule>`, `TEST_FAILED`, `ZERO_DECISION`, `S2PARENT_NATIVE`, `BAND_DECISION`, `BLOCKED`.

## Report (at most 12 lines)
What changed between each built script and its `general` variant; the job ids and their state; the feeder and finisher pids and what each still has to do; the expected time of each read-out at the measured rates; anything that failed. Receipt: `reports/receipt_diag_direction_tests_launch.md`.
