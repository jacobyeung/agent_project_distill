# Receipt: step-1250 baseline traced with the v5t2 evaluator (lane `spatial_v2_v11/nav_v5_trace_s1250_baseline`, trinity-2-18)

2026-12-01, 16:39-18:30 ET. Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`.

**Status:**
- Positions 0-27 and 56-83 are traced with the new evaluator build and read out.
- Positions 28-55 (job 178757) are held on the orchestrator's instruction. Until that job runs, the paired reference takes those positions from the older build.
- The new build passed its first real GPU run with no defect and no fix: parity passed on both jobs, and its traces equal the older build's on all 28 shared episodes.

## Jobs (all `general`, 1 GPU, 58 min limit, code tar v5t2 sha256 `e2ceca36...994c`, `PARITY_EPISODES=4`)
| Position | Job | Name | Submitted | Ran (ET) | State |
|---|---|---|---|---|---|
| 0-27 | 178756 | `nav5t_s1250_p0_gen` | 16:41:32 | 17:10:27-17:40:22 (29:55) | COMPLETED 0:0 |
| 28-55 | 178757 | `nav5t_s1250_p1_gen` | 16:41:42 | not run | PENDING, JobHeldUser |
| 56-83 | 178758 | `nav5t_s1250_p2_gen` | 16:43:59 | 17:40:27-18:08:45 (28:18) | COMPLETED 0:0 |

**Job setup**
- Job directories: `logs/nav_v5_trace/nav5t_s1250_p{0,1,2}_gen/`, copies of the `t300` `_gen` directories. `logs/nav_v5_trace/CHANGE_NOTE.txt` lists every difference: the bundle, the gate line and token, the run ID / output prefix / live-log prefix, and the job name. The diffs were checked line by line.
- Output prefixes: `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/diag_N0_v5test_caldev_trace/nav5t_s1250_p<k>_gen/`. Each was empty before submission.
- Gate: `stage/nav_v5_trace/gate_s1250.sh` checks `best_bundle/BEST_BUNDLE_READY.json`:
  - READY, step 1250;
  - weights sha256 `7bf83fe6...f0cb` in both fields;
  - 18,839,973,728 bytes, equal to the GCS object;
  - both config files present.

  On the job, the launcher re-verified it: `BEST_BUNDLE_READY verified: step=1250 ... sha256=7bf83fe6...`.
- Driver: `stage/nav_v5_trace/go_s1250.sh`, a copy of `go.sh` with this gate. Ids are recorded in `logs/nav_v5_trace/jobs_s1250.txt`.
- Gate-line tests: `submit.sh` refuses with no token and with the fine-tune's token, and proceeds with the step-1250 token. Results: `logs/nav_v5_trace/s1250_prelaunch_checks.txt`.
- Self-checking dry runs: all three printed `rc=0 DRY_FIRST_LINE_OK NO_NEW_JOB_OK` (`logs/nav_v5_trace/s1250_dryruns.txt`). `squeue -u jjyeung -p general` showed 0 jobs before the first submission and 2 before the third.

**Queue**
- At submission, every GPU on the cluster's 40-GPU community nodes was allocated. Slurm first estimated 04:00 ET tomorrow, then 17:33, 18:32 and 19:20 ET.
- Slurm refused (`Access/permission denied`) my attempt to put a 19:15 `Deadline` on my own jobs 178756 and 178757. Nothing else was changed.
- On the orchestrator's instruction (17:03 ET) I ran `scontrol hold 178757` (rc 0; `logs/nav_v5_trace/s1250_actions.txt`), so p2 ran second. I did not release 178757; the orchestrator releases it after the gate's jobs are queued.
- No other job was touched.

**Watchdog**
- `stage/nav_v5_trace/watch_s1250.sh` runs as pid 2936483 (setsid nohup). It is read-only, makes one ssh per cycle and writes to `logs/nav_v5_trace/s1250_watch_status.txt`.
- It ends with `WATCH_EXIT` when all three jobs are terminal, or at 21:00 ET. While 178757 stays held, it polls every 2 min until 21:00.

## Parity at job start (bar: move agreement >= 0.92, PSNR >= 38 dB; others unchanged)
| Job | Frames | Episodes | Move agreement | PSNR median | \|dstop logit\| median / p90 (bars 0.03 / 0.15) | \|drem\| median (0.15 m) | Pose error max (0.01 m) | Result |
|---|---|---|---|---|---|---|---|---|
| 178756 | 230 | 4 (86, 3598, 3601, 4908) | 0.9957 | 45.05 dB | 0.0156 / 0.0656 | 0.0372 m | 0.0 | pass, none failed |
| 178758 | 221 | 4 (4429, 5934, 8998, 5815) | 0.9864 | 44.86 dB | 0.0156 / 0.0469 | 0.0458 m | 0.0 | pass, none failed |

Blank frames: 0 seen and 0 blank-ended episodes in either job. Each job wrote `EVAL_COMPLETE` and printed `GCS_UPLOAD_DONE`. Local copies: `logs/nav_v5_trace/results/nav5t_s1250_p{0,2}_gen/`.

## 84-episode baseline (step 1250; positions 0-27 and 56-83 v5t2, 28-55 older build)
Reference file: `logs/nav_v5_trace/ref/s1250_mixed_v1/episodes_union.jsonl`. Provenance per position is in `provenance.json` beside it. The per-episode table is `logs/nav_v5_trace/ref/s1250_mixed_v1_per_episode.tsv`. The read-out is `logs/nav_v5_trace/readout_s1250_mixed_v1.{txt,json}`, made with `readout_v5t.py` (pass-criteria sha256 checked).

| Quantity | 84 episodes | 0-27 (v5t2) | 28-55 (older build) | 56-83 (v5t2) |
|---|---|---|---|---|
| Success, model's own stop rule (p_stop >= 0.5, < 3 m) | **18/84** | 6 | 8 | 4 |
| No-model walk-8.76 m rule, same trajectories | **18/84** | 6 | 6 | 6 |
| Oracle success (some traced step < 3 m) | **37/84** | 12 | 14 | 11 |
| Closed-loop STOP AUROC (p_stop, goal < 1 m) | **0.697** | | | |
| Spearman (predicted remaining distance, goal distance) | 0.027 | | | |
| Median goal distance at STOP | 5.77 m (65 stops) | | | |
| Blocked share of forwards | 0.534 (row collision counts) | | | |
| Blank-ended episodes | **0** | 0 | (rule not in that build) | 0 |

- On the 56 v5t2 rows alone, the blocked share is 0.502. The per-step v5 record and the row counts give the same value there.
- Against `logs/nav_v5/pass_criteria.txt`, the baseline itself would read `FAIL` (AUROC 0.697 < 0.70; SR minus walk rule +0).
- The oracle count from the trace equals the rows' `OSR` field (37/84).

## Agreement with the older step-1250 reference
- **Shared episodes: 28 of the planned 56.** The older reference covers positions 0-55 (jobs 178424 and 178479, debug build `dbgreplay3`, sha256 `020ddf14...931b`). Positions 28-55 of the v5t2 run are held, so today's run shares only positions 0-27 with it. The other lane's 56-83 run of the same older build (below) gives another 28.
- **On those 28 episodes:**
  - model-rule outcome agrees 28/28, walk rule 28/28 and oracle 28/28;
  - every `stop_trace` is identical: all steps, and for each step its p_stop, predicted remaining distance, goal distance and distance walked;
  - the largest p_stop difference is 0;
  - no path diverges.

  The disagreement count is 0, so nothing needs explaining. This is what the evaluators' differences predict for normal episodes:
  - the 4-episode parity sample runs before the traced episodes, and its outputs are kept separate;
  - the blank-frame rule never fired.

  Files: `logs/nav_v5_trace/ref/s1250_compare_v1/` (`per_episode.jsonl`, `comparison_summary.json`).
- **Paired read-out on the 56 episodes of the mixed file against the older 0-55 file:** wins 0, losses 0, interval [0, 0] (`readout_s1250_mixed_v1.txt`).
- **Positions 56-83: also identical.** Another lane's older-build job 178633 (`dbgreplay3`, the same build; 17:56-18:21 ET, COMPLETED 0:0) traced positions 56-83. I copied its `episodes.jsonl` read-only to `logs/nav_v5_trace/ref_check_t3_job178633/`. Against v5t2 job 178758, all 28 `stop_trace`s are identical and the outcomes agree 28/28: model 4, walk rule 6, oracle 11 in both. Files: `logs/nav_v5_trace/ref/s1250_compare_p2_vs_t3/`.
- **In total, the v5t2 and older builds agree on all 56 episodes both have traced (positions 0-27 and 56-83), with byte-equal traces.** So any 84-episode step-1250 reference gives the same per-episode rows on every position either build has traced: the mixed file, or the other lane's all-older-build union `logs/nav_explore/results/x1250_all84/episodes_union.jsonl` once that lane writes it. Tonight's paired numbers do not depend on which of them the read-out picks.

## What the first real run showed about the new evaluator build
- **No defect; no fix; tonight's `t300` scripts need no change of tar.** The real pieces that had never run together with this build all ran:
  - Mesa llvmpipe rendering on an Orchard GPU node;
  - the real GPU policy worker, step-1250 bundle, bf16;
  - the real training-side parity pass (shards staged and verified: 1082 episodes, index sha256 `b85bbf83...`).

  Parity passed at 0.986-0.996 move agreement and 44.9-45.1 dB, well clear of the 0.92 bar. The traces reproduce the older build exactly.
- **Not exercised:** the blank-frame rule on a real all-black frame (none occurred).
- **Runbook correction (no code change).** The `[parity] {...}` record does not appear in the live log, unlike what RUNBOOK step 4 expects.
  - The worker writes it to `<prefix>/logs/w0.out` and `<prefix>/w0_parity_check.json`, which are uploaded at the end.
  - In the live log, the first `[progress] episodes done: w0=1` means parity passed, because the check fails closed before episode 1.
- **Timing:** 5 min to ready, then about one episode a minute; about 30 min per 28-episode job against a 58 min limit.
- **Live-log noise:** `job_<id>.err` repeats slurmstepd cgroup errors (`_cgroup_procs_check ... No such file or directory`) every 30 s. They are harmless; both jobs completed 0:0.

## Paired reference for tonight's read-out
`stage/nav_v5_trace/RUNBOOK_ADDENDUM_s1250.md` gives:
- the exact step-7 command: `readout_v5t.py ... --reference logs/nav_v5_trace/ref/s1250_mixed_v1/episodes_union.jsonl`, or `.../s1250_v5t2_all84/...` once it exists;
- the provenance table;
- the one command that rebuilds an all-v5t2 reference when 178757 completes.

The argument:
- **Same arms apart from the checkpoint.** The reference uses the same 84 episodes and the same settings as the step-300 jobs. Positions 0-27 and 56-83 also use the same tar. So the two arms differ only in the checkpoint.
- **The older-build rows are safe to use.** Positions 28-55 come from the older build. On positions 0-27 that build reproduces the v5t2 traces exactly, so those rows carry no evaluator difference.
- **The blank rule never acted.** No reference episode ended on a blank frame.

## Rule notes
- No Git and no deletions.
- No existing file was edited. New files:
  - `stage/nav_v5_trace/{gate_s1250.sh, go_s1250.sh, watch_s1250.sh, fetch_s1250.sh, build_s1250_ref.py, compare_s1250_ref.py, RUNBOOK_ADDENDUM_s1250.md}`;
  - `logs/nav_v5_trace/` (job directories, results, ref, status files);
  - this receipt.
- No writes to Orchard `/project` or `/home`. GCS was read only through `gcloud_orchard.sh`, plus the three new output prefixes the jobs wrote.
- The permission system refused nothing. Slurm refused `scontrol update JobId=<id> Deadline=2026-12-01T19:15:00` for 178756 and 178757. I ran the 178756 command once more only to capture the error text: "Access/permission denied for job 178756". I did not try another way to reach the same end; the orchestrator's hold instruction then set the order.
