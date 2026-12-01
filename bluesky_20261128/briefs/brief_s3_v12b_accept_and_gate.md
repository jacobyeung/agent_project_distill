# Lane: `spatial_v2_v11/s3_v12b_accept_and_gate` — accept tonight's Stage-3 export, run the gate once, build the benchmark evaluation ahead

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`.

## Why

The campaign trains one checkpoint (Qwen3.5-9B backbone with a geometry branch distilled in, nothing external at inference) that must beat the plain backbone (`B0`) and a naive spatial-QA fine-tune (`B1`) on six spatial question-answering benchmarks. Last night's checkpoint, v1.1, lost to the plain backbone on the held-out development set R0-dev because its Stage-3 training data taught answer habits (for example, 96% of its counting answers are 5 or more). Today the data was rebuilt, Stage-2 was retrained (`s2_v12_lm`), and Stage-3 is being retrained now: Orchard job `178629`, run `s3_v12b_cov`, 1,000 steps, expected to finish its last step at about 18:55 ET and to leave the queue at about 19:03 ET. Its Slurm limit ends at 19:59:50 ET.

The gate (version 2.1) decides whether this candidate replaces v1.1 as the campaign's checkpoint. It was written and reviewed before any candidate existed, so that the decision cannot bend to the result. It reads three things: the candidate's R0-dev evaluation (habit checks, a +1.0 macro gain over v1.1, per-family floors against v1.1 and B0), a geometry check, and a slot check. Each check may be attempted at most twice per checkpoint, and R0-dev is read once. An error here costs more than time: a wasted attempt cannot be bought back, and a sloppy read of R0-dev would spoil the only held-out development set. Follow the runbook to the letter.

## What to do

The runbook is `stage/s3_v12b_launch/AFTER_EXPORT.md` (82 lines). Read all of it before anything else, then `reports/receipt_gate_v2_tooling.md` lines 60-95 for measured job times (R0-dev about 38 min, geometry about 9 min, slot about 40 min).

1. **Before the export** (you are started early on purpose): read the runbook; check that every script it names exists; check the `general` queue (section 2). At 18:23 ET one of our jobs was on `general`: `178757` (`a15_nav5t_s1250_p1_gen`, another lane's, about 30 min). Then wait for `logs/s3_v12b_cov_watch_status.txt` to end with `WATCH_EXIT` (a background `until grep -q WATCH_EXIT …; do sleep 30; done` loop, not a foreground sleep). Write a first line to your status file (below) as soon as you have read the runbook.
2. **Section 0 and 1**: the job must be `COMPLETED 0:0`; `accept_bundle.sh` must end with `ACCEPT_PASS`. Any other state or any FAIL: write it to the status file, stop, and hand back. Evaluate nothing.
3. **Sections 2 to 4**: the R0-dev evaluation of the candidate, then the gate's geometry and slot jobs, all on `general`. Submit as soon as the bundle is accepted; the three jobs queue behind one another (one running job per user). Check the queue count before every submission, as section 2 says, because a rejected submission uses up an attempt.
4. **Section 5**: the verdict, once all three have finished. Never open the R0-dev predictions yourself; only `gate_verdict_v2_1.sh` reads them.
5. **While the three jobs run, build the six-benchmark evaluation of the candidate ahead and do not submit it.** Benchmarks: `vsi5130`, `revsi999`, `vsti450`, `dsi`, `egoexo4d_2ab`, `dev_twins`, zero tools, the same settings and code tar the v1.1 and baseline evaluations used. Start from `stage/b1prime/eval_b1p/` (the same wrapper adapted this afternoon for the matched-control arm; `reports/receipt_b1prime_full_queue.md` names the benchmark code tar, sha256 beginning `159e269e`) and from the scripts the v1.1 evaluation used (`rg -n -l 'vsi5130' reports/ | head` finds its receipt). Output: one submit script and one dry-run script per job under `stage/s3_v12b_launch/eval6/`, with new GCS output prefixes, plus a three-line README giving the exact submit commands and the expected time per benchmark. Run the dry runs only when no gate submission of yours is in progress (the gate's dry-run check fails if any new job id appears while it runs). The orchestrator submits or orders the submission after it has read the verdict; outcome 1 is the only outcome that allows it.

## Status file (the orchestrator watches it; write one line per event, with the ET time first)
`logs/gate_v2/v12b_lane_status.txt`. Events, each starting with its keyword: `LANE_READY`, `ACCEPT_PASS weights_sha256=<64 hex>` or `ACCEPT_FAIL <reason>`, `SUBMITTED r0dev=<id>`, `SUBMITTED geom=<id> slot=<id>`, `JOB_DONE <which> <state>`, `EVAL6_BUILT`, `OUTCOME <1|2|3|PENDING|INVALID> <verdict.md path>`, `BLOCKED <reason>`.

## Limits
- You submit only the jobs the runbook names, and you never hold, release, cancel or modify any job you did not submit. `178487` (navigation fine-tune) starts on the 4-GPU slot when `178629` ends; `178638`, `178246`, `178327` are held; `174491` and `174492` are never touched; navigation trace jobs named `a15_nav5t_*` may appear on `general` later tonight and belong to another lane.
- At most two attempts per check, and a second only when the first is missing or INVALID. A valid FAIL stands. Do not re-run anything to get a better number.
- If the `general` partition is full (5 submitted jobs of ours) or a job of yours has not started 30 minutes after submission, write `BLOCKED` with the queue listing and keep waiting; do not move a gate job to another partition on your own.
- If `ssh orchard` is refused by the permission classifier, do not retry it another way and do not ask anyone to run it for you: write `BLOCKED classifier` with the exact command and hand back.
- `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90` (the tunnel takes about 20 s to open); plain `ssh orchard`, at most 2 sessions, one poll a minute. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`; no weight downloads to Trinity.
- No Git. No deletions of any kind, by you or by scripts you run. Write any file whose text contains deletion command words with the Write tool, not a shell heredoc. No edits to existing workspace files or under `/scratch/jjyeung/repo_distill_push`; new files under `stage/s3_v12b_launch/`, `logs/gate_v2/`, `logs/s3_v12b_cov/` and `reports/`.
- No evaluation benchmark is submitted by you, whatever the outcome.

## Deliverables
`reports/receipt_s3_v12b_gate.md`: the acceptance checks with the weights sha256; job ids, states and wall times; the verdict file path and its full outcome table copied in (every check with its number, bar and result, including the candidate's R0-dev micro and macro beside v1.1 43.20/44.71, B0 44.08/44.39 and B1 50.35/50.47); the attempts ledger; where the six-benchmark scripts are and their dry-run results.

## Report (at most 20 lines)
Accepted or not, with the weights sha256; the outcome; each check, one line, with number and bar; which check decided the outcome; the candidate's R0-dev macro against the 45.7 it needed; anything that did not run as the runbook says; the exact commands to submit the six-benchmark evaluation and its expected duration.
