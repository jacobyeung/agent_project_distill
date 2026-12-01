# Runbook addendum: the step-1250 paired reference for tonight's step-300 read-out

Lane `spatial_v2_v11/nav_v5_trace_s1250_baseline`, 2026-12-01 ET. Adds to `stage/nav_v5_trace/RUNBOOK.md`, which is unchanged. Paths are relative to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Details and evidence: `reports/receipt_nav_v5_trace_s1250_baseline.md`.

## Step 7 with the paired reference (replaces the read-out command in RUNBOOK step 7)
Use the newest reference file that exists, in this order:
1. `logs/nav_v5_trace/ref/s1250_v5t2_all84/episodes_union.jsonl`: all 84 positions from the v5t2 evaluator. It exists only after job 178757 (positions 28-55) has run and the rebuild command below has been run.
2. `logs/nav_v5_trace/ref/s1250_mixed_v1/episodes_union.jsonl` (exists now; sha256 `9decf4b5b20c42c741e5fc70c7f47ed569636c8c7091ccba7fa5f0fcdf66b213`). It covers all 84 positions. `provenance.json` beside it gives the source of each position:

| Positions | Evaluator build | Job | Source file |
|---|---|---|---|
| 0-27 | v5t2 (`nav_e2e_code_v5t2_trace.tar.zst`, sha256 `e2ceca36...994c`) | 178756 | `logs/nav_v5_trace/results/nav5t_s1250_p0_gen/episodes.jsonl` |
| 28-55 | older corrected-frame debug build `dbgreplay3` (sha256 `020ddf14...931b`) | 178479 | `logs/nav_explore/results/x1250_pos0_55/diag_N0_v4_step1250_trainpipe_caldev_trace_t2/episodes.jsonl` |
| 56-83 | v5t2 | 178758 | `logs/nav_v5_trace/results/nav5t_s1250_p2_gen/episodes.jsonl` |

```
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
REF=logs/nav_v5_trace/ref/s1250_v5t2_all84/episodes_union.jsonl
[ -f "$REF" ] || REF=logs/nav_v5_trace/ref/s1250_mixed_v1/episodes_union.jsonl
$PY -I -B stage/nav_v5_trace/readout_v5t.py \
  --trace logs/nav_v5_trace/results/nav5t_t300_p0_gen logs/nav_v5_trace/results/nav5t_t300_p1_gen logs/nav_v5_trace/results/nav5t_t300_p2_gen \
  --reference "$REF" \
  --json logs/nav_v5_trace/readout_t300.json | tee logs/nav_v5_trace/readout_t300.txt
```
(Name whichever twin completed for each position, as in RUNBOOK step 6.) With `--reference` given, the read-out pairs on all 84 episodes and prints no `REFERENCE INCOMPLETE` line. The reference blocked share is printed "from row collision counts", because the 28-55 rows lack the per-step record. On the 56 v5t2 rows, the per-step value and the row-count value are both 0.502. Without `--reference`, the read-out falls back to the older build's positions 0-55 and pairs on only 56 episodes, or on 84 once another lane's 56-83 trace lands.

## Why this is the right paired reference
- **Same episodes, same checkpoint, same evaluator.** The reference is the step-1250 best bundle (READY, step 1250, weights sha256 `7bf83fe6...f0cb`, verified by the launcher on the job). It was traced on the same frozen 84 `train_cal_dev` episodes, with the same settings as the step-300 jobs: `TRACE_STOP_CURVE=1`, `MAX_STEPS=200`, `FRAME_PIPELINE=train`, Mesa rendering, `TEMPERATURE=0` and `PARITY_EPISODES=4`. Positions 0-27 and 56-83 also used the same code tar (v5t2) and the same `general` job shape. Between the two arms, only the checkpoint differs.
- **Positions 28-55 from the older build carry no build difference.** On positions 0-27, the v5t2 traces (job 178756) equal the older build's traces (job 178424) on all 28 episodes. Every `stop_trace` row matches exactly: every step's p_stop, predicted remaining distance, goal distance and distance walked, with a largest p_stop difference of 0. So the model-rule, walk-rule and oracle outcomes agree 28/28. This matches the receipt's claim: the new parity sample and the blank-frame rule do not change a normal episode's trace. No baseline episode ended on a blank frame (0 of 56 v5t2 episodes; 0 blank frames seen), so the blank rule never acted on the reference.
- **Positions 56-83 match the older build too.** Another lane's job 178633 ran the same older build on positions 56-83. Its traces equal the v5t2 job 178758's on all 28 episodes. So on all 56 episodes traced by both builds, the traces are identical. If the read-out is run without `--reference` after that lane writes `logs/nav_explore/results/x1250_all84/episodes_union.jsonl`, it gives the same paired numbers.
- **The paired test's arms differ only in the checkpoint.** If the step-300 trace has blank-ended episodes, they are scored on their trace up to the blank frame, as the ruling requires. The read-out lists them, so a win or loss on such an episode can be checked by hand.

## When job 178757 (positions 28-55, v5t2) has completed
The orchestrator releases 178757 after the gate's jobs are queued. When `sacct -j 178757` shows `COMPLETED`, run this one command:
```
bash stage/nav_v5_trace/fetch_s1250.sh nav5t_s1250_p1_gen && /scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -I -B stage/nav_v5_trace/build_s1250_ref.py --out-dir logs/nav_v5_trace/ref/s1250_v5t2_all84 --source v5t2_job178756=logs/nav_v5_trace/results/nav5t_s1250_p0_gen/episodes.jsonl --source v5t2_job178757=logs/nav_v5_trace/results/nav5t_s1250_p1_gen/episodes.jsonl --source v5t2_job178758=logs/nav_v5_trace/results/nav5t_s1250_p2_gen/episodes.jsonl
```
It writes a new directory (`s1250_v5t2_all84/`) and never overwrites `s1250_mixed_v1/`. The step-7 command above prefers the new directory automatically. Optional check that the v5t2 rows replace the older rows without changing them:
```
/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -I -B stage/nav_v5_trace/compare_s1250_ref.py --trace logs/nav_v5_trace/results/nav5t_s1250_p1_gen --reference logs/nav_explore/results/x1250_pos0_55/episodes_union.jsonl --out-dir logs/nav_v5_trace/ref/s1250_compare_p1
```
Expected: `identical_trace` 28 of 28. The 84-episode numbers are then unchanged: SR 18/84, walk rule 18/84, oracle 37/84, AUROC 0.697.

## Watching tonight's jobs (correction to RUNBOOK step 4)
The `[parity] {...}` record is not in the live log (`orchard_live_logs/<name>/job_<id>.out`). The worker writes it to its own log, and the job uploads that log only at the end, as `<prefix>/logs/w0.out` and `<prefix>/w0_parity_check.json`. In the live log:
- the first `[progress] episodes done: w0=1` means the parity check passed, because a failed check raises before the first episode;
- `[ready] w0 ready after ~300s` comes about 6 min after the job starts;
- the job then finishes about one episode a minute, 28 to 30 min in all.
