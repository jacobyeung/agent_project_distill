# Lane: `spatial_v2_v11/s3_seal_eval6_general` — seal the Stage-3 checkpoint and submit its six-benchmark QA evaluation on the 1-GPU partition

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`.

## Why this lane exists

Stage-3 (Orchard job `178221`, 600 steps, run id `s3_v11_final`) produces the ONE Spatial-V2 v1.1 checkpoint that the whole campaign rests on. Its six-benchmark zero-tool QA score against two baselines is the campaign's first result: `B0` is the plain Qwen3.5-9B backbone, `B1` is a naive spatial-QA fine-tune (`m544`). The sooner the evaluation is queued after Stage-3 exports, the sooner that result exists.

The evaluation runs on the 1-GPU `general` partition, not on the 4-GPU slot, for two reasons. The 4-GPU slot (one job per user) goes straight to the next training run when Stage-3 ends. And both baselines were re-run today in the rebuilt environment as 1-GPU `general` jobs (`178011`: `B0`, four benchmarks; `178017`: `B1`, six benchmarks), so a 1-GPU run of the new checkpoint is the like-for-like comparison. This supersedes the 4-GPU command in `briefs/brief_orchard_eval_s3_v11_6bench.md`; that brief's settings, output paths and receipt contents still apply.

Standing rule from the user: Orchard submissions never wait for the user. Submit, then report.

## Procedure

### Step 0 — now, before the Stage-3 bundle exists
1. Read `briefs/brief_orchard_eval_s3_v11_6bench.md` (settings, outputs, receipt), `reports/receipt_eval_sameenv_b1_6bench.md` and `reports/receipt_eval_env_parity_b0_qa.md` (how a six-benchmark evaluation was submitted as ONE 1-GPU `general` job through `orchard_submit_gcs.sh`: the `SBATCH_EXTRA` override, shard count, time limit, watchdog, and the comparison scripts), and `logs/s3_v11_final_submit.txt` plus `reports/receipt_orchard_s2_v11_full1000.md` (how the Stage-2 hash was read and verified an hour ago; Stage-3 exports the same kind of bundle).
2. From `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_stage3_launch.sh` and the `eval_qa` launcher (read only), establish: which object under `gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/` carries the bundle hash that `EXPECTED_BUNDLE_SHA256` is checked against, which object Stage-3 uploads last, and which settings the evaluation must share with the baseline runs (16 views at 320×320, `MAX_NEW_TOKENS=32`, `runtime_guard=True`, zero tool calls, the same question files and scorer). List any evaluation setting that differs between a bundle evaluation and the baseline evaluations and cannot be made equal.
3. Dry run (`ORCH_SUBMIT_DRY_RUN=1`) with a placeholder hash: partition `general`, one GPU, `--time=12:00:00`, job name `a15_s3_ev6`, all six benchmarks in one job (`vsi5130,revsi999,vsti450,dsi,egoexo4d_2ab,dev_twins`, 8,865 questions), outputs to `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/s3_v11_final_eval6` and live logs to `gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v11_final_eval6`.

### Step 1 — wait for the Stage-3 bundle
Once a minute: one GCS listing of the Stage-3 output prefix and one read of the tail of `logs/s3_v11_final_watch_status.txt` (the Stage-3 watchdog; it ends with a `WATCH_EXIT` line).

### Step 2 — seal and submit ONCE
Submit the evaluation as soon as: the hash object and the last-uploaded object exist; the hash is 64 hex characters and agrees across the sidecar, the manifest and the cold-reload receipt; and the cold-reload receipt shows a pass with `da3_metric_exported=false` and `72/72` FP32 GDN. Do not wait for `178221` to leave the queue, and do not download weights to Trinity. Save job id, time and hash to `logs/s3_v11_final_eval6_submit.txt`. The `general` partition allows five submitted jobs per user and four are in use, so one submission fits; if `sbatch` refuses, report at once.

The `G3` gate script is not part of this lane and is not run. The checkpoint is sealed on Stage-3's own in-job checks.

### Step 3 — watchdog, then order the queue
- Start a detached watchdog (`setsid nohup`, same pattern as the baseline evaluation watchdogs) writing `logs/s3_v11_final_eval6_watch_status.txt`: one line a minute for the first 10 minutes of running, then every 5 minutes (state, questions done of 8,865, seconds per question, projected finish), ending with a `WATCH_EXIT` line carrying the `sacct` state. It never cancels anything.
- The evaluation will pend behind `178017` (the `B1` re-run) until that finishes. When the evaluation is RUNNING, release the two held LIBERO jobs so they queue behind it: `ssh orchard scontrol release 178215`, then `178216`, and confirm neither shows `JobHeldUser`. Do not release them earlier.

### Step 4 — Stage-3 acceptance receipt
After `178221` shows `COMPLETED 0:0`, do step 3 of `briefs/brief_orchard_stage3_full600.md`: small files only into `logs/s3_v11_final/`, and `reports/receipt_orchard_s3_v11_final.md` with the sealed 64-hex hash, the flags, cold-reload parity, loss at steps 1/150/300/450/600, elapsed, MaxRSS and peak VRAM. If acceptance finds the bundle invalid after the evaluation was submitted, `scancel` the evaluation job you submitted and report with the evidence.

### Step 5 — first 200 questions, then hand back
Watch the evaluation from start through its first 200 answered questions: bundle hash accepted, guard flags on, answers non-empty, measured seconds per question. If the measured rate projects past 11 hours for 8,865 questions, say so in the first line of your report (the orchestrator then decides whether to split the benchmarks). Then hand back; the watchdog covers the rest. If the evaluation is still pending behind `178017` 30 minutes after you finish Step 4, hand back with the watchdog running and say that Steps 3 (release) and 5 remain.

## Failure branches (zero automatic retries)
- Stage-3 ends in any state other than `COMPLETED 0:0`, or no bundle appears within 40 minutes of step 600: pull live logs and `sacct`, write `reports/receipt_orchard_s3_v11_final_FAILURE.md` with the root cause, hand back. Submit nothing.
- The evaluation fails at start: pull logs and `sacct`, leave the LIBERO jobs held, hand back with the diagnosis.

## Hard constraints
- No Git. No deletions of any kind (queue a `- [ ]` row in `/home/jjyeung/agent_project/agent/PENDING_USER_COMMANDS.md`). No edits under `/scratch/jjyeung/repo_distill_push`. Zero writes on Orchard `/project` or `/home`.
- Plain `ssh orchard`, at most 3 sessions, one poll a minute. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
- Never touch `174491`, `174492`, `178017`, `177944` or any job on `advanced`. Never cancel `178221`. The only jobs you may release are `178215` and `178216`, and only after your evaluation is RUNNING.
- If the orchestrator messages you mid-run, answer and continue.

## Report (at most 20 lines)
Sealed hash and where it was read; evaluation job id, submit time, queue position; watchdog pid and file; whether the LIBERO jobs were released; Stage-3 receipt path and verdict (elapsed, MaxRSS, final loss, cold-reload result); measured seconds per question and projected finish if it started; settings that differ from the baseline evaluations; anything that did not match this brief.
