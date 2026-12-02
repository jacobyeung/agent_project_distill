# Lane: `spatial_v2_v11/nav_x2_x3_trace_successor` — finish the two navigation fine-tunes' traces and read-outs (successor to `nav_x2_x3_run_and_trace`)

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`.

## Why
Read `briefs/brief_nav_x2_x3_run_and_trace.md` first: it carries the reason for these two runs, the questions fixed before any result ("stopping fixed?", "reaching kept?"), the comparison columns, the limits and the deliverable. All of it still applies to you. The lane that held that brief submitted both fine-tunes and built the trace and read-out tooling, then had to hand back at 23:40 ET before either fine-tune finished. You take over from its state; you do not repeat its submissions.

## State at 23:40 ET (verify each item before relying on it)
- **X2**, job `178970` (`a15_navx_bA_v6op`): RUNNING on the 4-GPU slot since about 23:36 ET; expected to finish about 00:45 ET (300 steps at about 9 s per step plus staging and export).
- **X3**, job `178971` (`a15_navx_bA_v6dartt`): PENDING; it starts when the 4-GPU slot frees. Slurm does not pick this user's pending jobs in submission order (tonight it started X2 ahead of an older job), so another short job (`178871`) may run between X2 and X3. That is fine; do not touch it.
- **Death watch**: `logs/nav_explore/x23_watch.sh`, detached, pid 3241821, status `logs/nav_explore/x23_watch_status.txt`. It writes `JOB_RUNNING <arm> <id>` and `TRAIN_COMPLETE <arm>` lines to `logs/nav_explore/x23_status.txt` itself and ends with `WATCH_EXIT`. Check that the process is alive and its status file is fresh; if it has died, start it again the way the predecessor did (read the script first) and say so. Nobody has done the one-minute start-up checks on X2 since 23:40 ET: do them now from the watchdog's status file and the job's live log (staging passed, step 1 logged, no traceback).
- **Trace jobs, built and not submitted**: `logs/nav_v5_trace/nav_x{2,3}t_p{0,1,2}_gen/` (made by `stage/nav_v5_trace/make_trace_job_x23.sh`; evaluator tar v5t2, parity on 4 episodes, output under `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/diag_N0_x23_caldev_trace/<name>/`). `stage/nav_v5_trace/go_x23.sh` gates each submission on the arm's own `TRAIN_COMPLETE`, refuses when five or more of this user's jobs are on `general`, and logs to `logs/nav_v5_trace/jobs_x23.txt`.
- **Read-out tooling, checked against tonight's on-policy result**: `stage/nav_v5_trace/readout_x23.py` (reproduces `readout_t300.txt` byte for byte), `stage/nav_v5_trace/diag_extra_x23.py`, `stage/nav_v5_trace/paired_outcomes_t300.py`, `fetch_results_x23.sh`, `watch_x23_trace.sh`.

## What to do, per arm, after `TRAIN_COMPLETE <arm>` appears in `logs/nav_explore/x23_status.txt`
1. `bash stage/nav_v5_trace/go_x23.sh nav_<arm>t_p{0,1,2}_gen submit` (read `go_x23.sh` first to confirm the argument form; submit as many of the three as the `general` limit allows and the rest as slots free).
2. `setsid nohup bash stage/nav_v5_trace/watch_x23_trace.sh <arm>` (detached; confirm it is writing).
3. When all three trace jobs have completed: `fetch_results_x23.sh` on the three names.
4. `readout_x23.py` twice: once with `--reference logs/nav_v5_trace/ref/s1250_v5t2_all84/episodes_union.jsonl`, once with the on-policy run's three `results/nav5t_t300_p*_gen/episodes.jsonl` and `--ref-label v5`.
5. `paired_outcomes_t300.py` against both references, then `diag_extra_x23.py`.
A trace job that fails because a node's `/tmp` is full (ENOSPC, or the launcher's 90 GiB free-space check) is resubmitted once.

Write the same status lines as the first brief specifies (`TRACES_SUBMITTED`, `READOUT`, `BLOCKED`) to `logs/nav_explore/x23_status.txt`, and the receipt `reports/receipt_nav_x2_x3_trace.md` with the fine-tunes' outcomes included (state, steps, step time, losses, bundle sha256).

## Limits (in addition to the first brief's)
- You submit only the six trace jobs. You do not resubmit, hold, release or cancel either fine-tune or any other job. If a fine-tune fails, diagnose from its logs, write `BLOCKED` with the cause and what a resubmission needs, carry on with the other arm, and report.
- The `general` partition is shared tonight with evaluation jobs of other lanes (`a15_r0_*`, `a15_lb3p_*`, names beginning `a15_e`, instruction-probe jobs of the navigation build lane); yours queue with them, one running job per user.
- If the session's time limit forces you to hand back before both read-outs exist, first make sure every submitted job has a detached watchdog, then hand back the exact remaining steps as your predecessor did.

## Report (at most 20 lines)
As the first brief specifies.
