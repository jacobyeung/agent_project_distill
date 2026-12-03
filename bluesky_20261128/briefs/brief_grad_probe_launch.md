# Lane: `spatial_v2_v11/grad_probe_launch` — run the gradient-path probe (smoke, then full) and read out its decision by the fixed table

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`; write the zone as `EST` in status lines.

## Why

The Spatial-V2 question-answering checkpoint loses relative-direction questions to a plain fine-tune on the same rows; the loss sits in the language model's lower layers after Stage 2, and nobody knows which part of Stage 2's shared objective causes it. The next training run costs about 43 GPU-hours of our only 4-GPU block and is chosen at about 18:00 EST today. A build lane made the instrument that orders the candidate fixes: a 1-GPU screening probe that replays the trainer's own Stage-2 steps and measures how much masking, the geometry losses and the joint clip each offset the question-answering loss's push toward held-out direction rows (`reports/design_grad_probe.md`; read all of it; decision table and addenda `stage/grad_probe/DECISION_TABLE*.md`, all fixed before any result). It submitted nothing. Your job: run the smoke, then the full probe, and report the decision exactly as the table defines it. You change no rule, threshold or gate.

## What to do

1. **Smoke.** `GP_OK_TO_SUBMIT=1 PROBE_MODE=smoke QUEUE=general bash stage/grad_probe/job/submit_from_trinity.sh` (one H100 in bf16 on `general`, about 35 minutes, 1 hour limit; the wrapper stages the probe tar to a new GCS prefix and submits one job). Re-run its self-checking dry run first; it must still pass. Watch the job from submission to its end. Status `SMOKE_SUBMITTED <jobid>`, then `SMOKE <PASS|FAIL> <peak memory, run time, which validity gates were exercised and their values>`.
2. **Full probe, only after the smoke passes** with memory and time inside the full job's limits: the same command with `PROBE_MODE=full` (about 2.7 hours estimated, 4 hour limit). Status `FULL_SUBMITTED <jobid>`. If the smoke shows the full run would not fit its limit or its memory, do not submit it: write `BLOCKED` with the measured numbers and what would fit.
3. **Read-out.** A detached finisher waits for the full job's end, fetches the uploaded statistics, recomputes the decision with `stage/grad_probe/probe/gp_decide.py`, checks that it equals the job's own `GRAD_PROBE_DECISION` line, and writes `GRAD_PROBE_DECISION <MASK|GEO(term)|CLIP|MIXED|CANNOT_TELL|PROBE_INVALID> <the three validity gates with their values; the offsets per mechanism with the table's thresholds beside them>`. A PROBE_INVALID outcome is reported as it is, with the failing gate; you do not loosen a gate to get a decision.
4. **If a job fails for an infrastructure reason** (not a gate): one unchanged re-run under a new label, then report; a second failure is reported, not worked around. If the smoke fails on memory in bf16 on one GPU, report the measured peak and stop; do not move it to `advanced`.

## Queue rules
- Everything on `general` (`-p general -q general_qos`), which runs ONE job of ours at a time and holds FIVE submitted. Never on `advanced`: tonight's 4-GPU jobs run there back to back, and a 1-GPU job of ours would cost us the node. The wrapper's `advanced1` mode is not used.
- Before each submission count ours (`squeue -u jjyeung -h -p general | wc -l`); at 5 wait and poll every 3 minutes (a detached waiter does this if it outlasts your session). Other work shares the queue: navigation traces (`a15_nav_*`), direction-loss readings (`a15_dir*`, `a15_r0_dir*`), and from about 14:15 EST the evaluation of tonight's retrained checkpoint, which will be given priority by the orchestrator. Add no `--nice`: the probe goes ahead of the readings that carry one.
- You hold, release, cancel or change no job that is not yours (`174491` and `174492` are never touched; every other job in the queue belongs to another lane or to the chain).

## Limits
- No training job, no R0-dev or R1-dev file, no benchmark data; the probe reads training-pool rows only, as built. Nothing in `stage/grad_probe/` is edited except by adding new files under `stage/grad_probe_launch/` if plumbing must be fixed (say what and why).
- Orchard: plain `ssh orchard`, `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90` (150 for submissions), at most 2 sessions at a time, one poll a minute. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, new prefixes only; no weight downloads to Trinity.
- If the permission classifier refuses an `ssh orchard` command, do not try another route and do not ask anyone to run it: write `BLOCKED classifier` with the exact command and carry on with what remains.
- Trinity: compute nodes only; no broad scans of `/home` or `/data*`; exact paths; if a session or copy dies or hangs, stop without retry loops and report.
- No Git. No deletions of any kind, by you or by scripts you run. Write any file whose text contains deletion command words with the Write tool, not a shell heredoc. New files under `stage/grad_probe_launch/`, `logs/grad_probe_launch/` and `reports/`; nothing under `/scratch/jjyeung/repo_distill_push`.
- You will be made to hand back after a stretch of waiting: the full job's submission (if it must wait for a queue place), its watch and its read-out are detached processes with a status file, anchored waits (`^[0-9-]+ [0-9:]+ E[SD]?T KEYWORD` plus the job id) and a death watch (a job that leaves the queue without its completion marker writes `PROBE_FAILED <mode> <jobid> <state>`).

## Launch and monitoring cadence
After each submission check every minute that the job exists and, once it runs, that its log advances; two empty one-minute checks on a running job mean debug at once. Once stably progressing, every 5 minutes (the detached watcher takes this over), dropping back to one minute if a signal regresses.

## Status file
`logs/grad_probe_launch/status.txt`, one line per event, ET time first. Keywords: `STARTED`, `SMOKE_SUBMITTED`, `SMOKE`, `FULL_SUBMITTED`, `PROBE_FAILED`, `GRAD_PROBE_DECISION`, `BLOCKED`.

## Report (at most 10 lines)
The smoke's outcome with measured memory and time; the full job's id, state and expected end; the finisher's pid and what it still has to do; anything that failed. Receipt: `reports/receipt_grad_probe_launch.md`.
