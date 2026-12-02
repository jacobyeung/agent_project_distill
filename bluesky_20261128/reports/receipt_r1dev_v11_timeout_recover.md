# Receipt: v1.1 R1-dev reference re-run after a 3:00 timeout (lane spatial_v2_v11/r1dev_v11_timeout_recover, 2026-12-02, trinity-2-18)

**v1.1's reading (job 179202) died at its 3:00 limit 46 items short of the end. Its re-run is job 179409, submitted not held with a 4:45 limit to the new prefix `…/eval_r1dev_20261202/v11_9d0dbf45_r2`. The candidate's reading (179402, 4:30) projects to about 3:05 and is safe.** Nobody opened a prediction or a score.

## 1. Measured rate
- **Job 179202.** sacct: TIMEOUT 0:0, start 10:19:02, end 13:19:13 EST, 3:00:11 elapsed, orchard-community-2.
- **Progress lines read.** Only these were read: the job's `.out`, which has timestamps, and the shard log's `[eval] none N/10446` counters, which have none. Neither file has a score line; the count of score-pattern lines was 0.
- **Timings.** Staging took 122 s, from 10:19:02 until the shard launched at 10:21:04. The last counter read 10400/10446 at 13:18:35, which is the shard log's mtime in the tar.
- **Rate.**
  - Two counter points were solved together:
    - 179160: 400 items done 527 s after its shard launch;
    - 179202: 10,400 items done 10,651 s after its shard launch.
  - The fit gives a model load of about 122 s and **1.01 s per item**.
  - v1.1's development-set reading (178380, the same node, 2,169 items) gives the same rate, 1.00 s per item.
  - So four jobs sharing the node did not slow it. The planning rate of 0.7 s per item (`PLAN_EVAL.json`) was wrong from the start.
- **Projected total for v1.1: 3:05.** This is 122 s of staging, 122 s of load, 10,446 × 1.012 s, and about 5 min of merge and upload.
- **Candidate 179402: projected 3:05 against a 4:30 limit: SAFE, margin 1:25.** It started at 13:15:53 and launched its shard at 13:17:30 (97 s of staging), on the same items and node. The 4:30 limit holds up to 1.50 s per item, 48% slower than v1.1. Its live log has no per-item counters, so this projection assumes the native build costs about what v1.1 costs per item. Expected end: about 16:21 EST.

## 2. What the killed job left (listing only)
- **Declared prefix `…/eval_r1dev_20261202/v11_9d0dbf45/`:** only `fail_logs/job_179202_shard_logs.tar` (10,240 B, holding `logs/shard0.log`). There is no `merged_receipt.json`, no receipts tar and no shard receipt.
- **Live log `…/live_logs/v11_9d0dbf45/`:** `job_179202.out` (745 B), `job_179202.err` (about 128 KB of slurm cgroup warnings) and `job_179202_shard_logs.tar`.

## 3. How the gate treats a second attempt, and what was done
- **The rule.** GATE_V3.md V5.2 rule 2 makes an R1-dev evaluation that ends without a single receipts tar an infrastructure failure. It is "re-run once, unchanged, under a new output prefix", recorded as attempt 2 in `logs/gate_v3/r1dev_attempts.tsv` after attempt 1 is marked INFRA_FAILED there.
- **How the verdict finds a reference.** `gate_verdict_v3.sh` and `gate_verdict_v3n.sh` both call `select_inputs_v3.py attempt <ledger> v11 <declared> <declared live>`.
  - With no `v11` rows, the selector reads the declared prefix.
  - With row 1 (the declared prefix and declared live log, INFRA_FAILED) followed by row 2 (a different prefix, OK), it reads row 2's prefix.
  - The name `_r2` is a convention (v3n uses `${NATIVE_PRE}_r2` for its own re-run). For a reference, any new prefix written in the ledger is what the selector reads.
- **Ledger rows are needed but not appended.** This lane's write scope excludes `logs/gate_v3/`.
  - The exact rows to append, in order, are in **`logs/r1dev/ref_reads4/ledger_rows_v11_r2.tsv`**. Its first line is a `#` comment, so copy only the two `v11` rows.
  - On a copy of the current ledger plus these rows, the frozen selector returned `URI …/v11_9d0dbf45_r2`, `ATTEMPT 2` for v11 and still returned attempt 1 for the candidate.
  - **The orchestrator must append both rows before any verdict print.** Without them the verdict reads the dead declared prefix, where there is no tar, and v1.1 is PENDING.
- **"Unchanged".** The bundle, code tar, items, protocol, shard count, GPUs, CPUs, memory and RUN_ID are byte-identical. Only these change:
  - the output and live-log prefixes;
  - the job name, which becomes `a15_r1_v11_r2`;
  - the time limit, which becomes 4:45;
  - `--hold`, which is dropped.

  I read the time limit as a scheduler setting, not part of the evaluation. If the orchestrator reads it otherwise, it needs a ruling.
- **Scripts** (builder `stage/r1dev/eval_v2/make_r1ref_v11_r2.sh`):
  - `stage/r1dev/eval_v2/v11_9d0dbf45_r2_{dry,submit}.sh`, built from `v11_9d0dbf45_adv2_*`;
  - diffs in `*_r2_*.vs_src.diff`.
- **Dry run:** `logs/r1dev/ref_reads4/dry_v11_9d0dbf45_r2.out` printed DRYRUN_CHECK PASS with no unfilled pins.
- **Submission.** A guard in the same SSH session counted 8 of our `advanced` jobs. The job was submitted at 13:21 EST and is **job 179409**, PENDING (QOSMaxNodePerUserLimit; it waits for a GPU on our node). Its outputs are `logs/r1dev/ref_reads4/submit_v11_9d0dbf45_r2.{out,time}`.
- **Watchers.**
  - Watchdog: `stage/r1dev/eval_v2/watch_r1ref4.sh`, pid 319476.
  - Finisher: `stage/r1dev/eval_v2/finish_r1ref4.sh`, pid 319477.
  - Both are copies of the ref_reads2 pair. Their state is in `logs/r1dev/ref_reads4/`.
  - On COMPLETED, the finisher checks `merged_receipt.json` and the single receipts tar under the r2 prefix with `check_r1ref_receipt_v2.py`. It does no scoring and opens no predictions.

## 4. The two 4-GPU references (179203 B0, 179307 matched control), 3:00 limits: both SAFE
These rates come from development-set 1-GPU runs, 2,169 items each, timed from shard launch to DONE (load and merge included):

| Run | Job | Seconds per item |
|---|---|---:|
| B0 prefill-32 | 178382 | 1.91 |
| B1′ strip, the control's protocol (lr2e-6) | 178989 | 1.61 |
| B1′ strip, the control's protocol (lr1e-5) | 179131 | 1.45 |
| B1′ secondary (lr2e-6) | 178993 | 2.24 |
| B1′ secondary (lr1e-5) | 179134 | 1.89 |

On R1-dev each of the four shards takes 2,612 items:

| Reference | Rate used | Projected wall | Margin to 3:00 |
|---|---|---|---|
| B0 | 1.91 s per item | about 1:28 | about 1:30 |
| Matched control | 1.61 s per item | about 1:15 | about 1:45 |

3:00 holds for either job up to about 3.9 s per item, twice the slowest HF rate measured. The one untested factor is CPU: a 4-shard job gives each shard 8 CPUs, where the development runs had 16.

## 5. Limits kept
- **Jobs:** one job submitted, not held. No job was held, released, cancelled or changed.
- **Data:** no score, prediction or ground truth was opened; nothing in `stage/gate_v3/`, `stage/v12b_native/` or `logs/gate_v3/` was edited.
- **Other:** no Git, no deletion.
