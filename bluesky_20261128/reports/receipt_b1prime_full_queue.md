# Receipt: B1′ full run queued HELD (lane `spatial_v2_v11/b1prime_full_queue`, trinity-2-18)

Written 2026-12-01 14:16 ET. Job **178638** is on `advanced`, `PENDING (JobHeldUser)`, waiting for the orchestrator to release it. I submitted once, for the default arm (LM LR 2e-6). Nothing was submitted for `LM_LR=1e-5`. The other `advanced` jobs (178629 running; 178487, 178246 and 178327 held) were not touched. No Git, no deletions, no edits to existing files, and nothing was written on Orchard `/project` or `/home`.

## 1. How the hold reaches `sbatch`
`stage/b1prime/submit_b1prime.sh` has no `SBATCH_EXTRA` variable. It has its own hold switch instead, on line 52: `[ "${HOLD:-0}" = "1" ] && RES+=(--hold)`. `RES` holds the resource flags for every job type, `full` included, and goes unchanged into the `sbatch` command (line 80). `HOLD=1` therefore adds `--hold` and changes nothing else. I made no copy of the script.

## 2. Dry run
`bash stage/b1prime/selfcheck_dry.sh full HOLD=1` printed `SELFCHECK_PASS job=full HOLD=1`, with first line `DRY RUN (not submitted):` and no new job in `squeue -u jjyeung`. Output: `stage/b1prime/dryruns/dry_full_HOLD=1.out` (new file). `sbatch --test-only` accepted the request.

## 3. Submission
- **Command:** `timeout 120 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'HOLD=1 B1P_JOB=full MODE=submit bash -s' < stage/b1prime/submit_b1prime.sh`
- **Submitted:** 2026-12-01 14:13:13 ET, job 178638.
- **Held state:** confirmed immediately by `squeue` and `scontrol`: `JobState=PENDING Reason=JobHeldUser Priority=0`.
- **Resources:** `ReqTRES=cpu=32,mem=512G,node=1,gres/gpu=4`, `TimeLimit=10:00:00`, `Requeue=0`, `QOS=adv_4gpu_qos`, `Account=mt01`.
- **`sbatch` line (scontrol SubmitLine):**
  `sbatch --parsable --job-name=a15_b1p_full --partition=advanced --qos=adv_4gpu_qos --nodes=1 --ntasks=1 --gpus-per-node=4 --cpus-per-task=32 --mem=512G --time=10:00:00 --no-requeue --hold --output=/tmp/a15_b1p_full_%j.out --error=/tmp/a15_b1p_full_%j.err --export=ALL --wrap <1328-byte bootstrap>`
- **Settings:**
  - `RUN_ID=b1prime_v1_full_lr2e-6`, `LM_LR=default` (2e-6 in both phases).
  - Code tar `b1prime_code_v2.tar.zst`, `aacd3089…1532`. This is the tar the smoke used: same pin in the smoke's dry run, and the local copy hashes to the same value.
  - S3 code tar `159e269e…ef0b`.
  - Schedule pins `10927ee7…` and `edaab34a…`.
  - Rows `e05_v3n_r2_s2_nodt.jsonl`, 7,289 rows, sha256 `42678fed…4792`, pinned in `job_body.sh` inside the code tar.
- **Outputs:**
  - Output prefix `gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/full_lr2e-6/` was empty at submission (`matched no objects`).
  - Live log `gs://cmu-gpucloud-jjyeung/orchard_live_logs/b1prime_v1/full_lr2e-6/job_178638.log`.
- **Record:** `logs/b1prime/full_submit.txt`.

## 4. Release (orchestrator only)
```
timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release 178638'
```

## 5. Watchdog
- **Process:** `watch/b1prime_full_watch.sh 178638`, pid **2788387**, started with `setsid nohup`.
- **Files:** status lines in `logs/b1prime/full_watch_status.txt`. The live log is copied to `logs/b1prime/live_178638.log`, and nohup output goes to `logs/b1prime/full_watch.nohup`.
- **First line** (14:14:23 ET): `job=PENDING reason=JobHeldUser node= elapsed=0:00 ssh_rc=0 rss_batch=n/a | no_live_log_yet | no_step_yet`.
- **Cadence:** every 5 min while held or pending, every 1 min for the first 30 min of RUNNING, then every 5 min.
- **What each line shows:**
  - state, reason, node, elapsed time and batch-step MaxRSS (from `sstat`);
  - row count and hash, trainable count, `world` and passes per rank (from `B1PRIME_PLAN`);
  - phase, step, and overall step out of 2,000;
  - seconds per pass (step time / ceil(n_qa/world), mean of the last 10 printed steps);
  - loss, grad norm, peak VRAM;
  - the `B1PRIME_PHASE1_SAVED` bytes and sha256, and the end markers.
- **Alarms:** trainable ≠ 8,953,803,264; rows ≠ 7,289 or a wrong hash; world ≠ 4; a non-finite loss; an error signature; no live-log growth for 15 min while RUNNING. An ssh failure alone raises nothing.
- **Exit:** it ends with `WATCH_EXIT` and the `sacct` state, and never acts on the job.
- **Limit of the 15-min check:** the 4-rank sequential cold load of four FP32 copies could leave the log silent for more than 15 min. An alarm at start-up therefore needs a look before it is called a failure.

## 6. What the first 30 minutes of running must show (still unproven after the smoke)
- **Start-up:**
  - `B1PRIME_ROWS_FILE rows=7289 sha256=42678fed…`;
  - `B1PRIME_DATA_OK rows=7289`;
  - `B1PRIME_SCHEDULE_PIN ok=True`;
  - `B1PRIME_EXAMPLE_CHECK ok=True`.
- **4-rank path:** `B1PRIME_PLAN mode=full … passes_per_rank=6006 world=4`. The trainer refuses full mode without 4 CUDA ranks under FSDP2. NCCL must come up with no `NCCL WARN/error`, and phase-1 steps must keep landing (zero-weight padding passes and gradient sync).
- **Full-scope training:**
  - `B1PRIME_MODEL trainable=8953803264` (the run raises on a mismatch);
  - `B1PRIME_FSDP2 {…}`;
  - `B1PRIME_PHASE_START phase=1 steps=1000 lr=2e-06`;
  - the first `[B1P] phase=1 step=` lines with finite loss, step time and peak VRAM. Peak VRAM must stay well under the card with full-scope AdamW at world 4.
- **Expected speed:** about 2.6 s per pass (range 1.3 to 3.0), which is 4.7 h wall (range 2.4 to 5.4). Above about 5 s per pass, the run would not finish inside `--time=10:00:00`.
- **Host RAM with 4 ranks:** `rss_batch` in the watch lines must stay well under 512G. The 1-rank smoke peaked at 121 GiB.
- **Not in the first 30 minutes:**
  - The **phase-1 FP32 save** (about 36 GB) comes near the midpoint (step 1000/1000 of phase 1) as `B1PRIME_PHASE1_SAVED {"bytes": …, "sha256": …}`, followed by `phase1/model_fp32.safetensors` and then `phase1_done.json` under the output prefix.
  - At the end: `B1PRIME_RELOAD … identity=2ecaebab…`. A different identity means the evaluation generator must be re-run with that `--hf-identity`. Then `B1PRIME_DONE ok=True`.

## 7. Evaluation, after the export (copied from `receipt_b1prime_smoke.md` §5)
```
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/b1prime/eval_b1p
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
S2=$($G storage cat gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/full_lr2e-6/b1prime_hf.tar.sha256 | awk '{print $1}')
S5=$($G storage cat gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/full_lr1e-5/b1prime_hf.tar.sha256 | awk '{print $1}')   # once B1'-hi exists
/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -B -I gen_b1p_eval.py --out-dir scripts_v3 \
  --hf-identity 2ecaebaba084aadf6e3cb18f2a4c8db66629a2128d450462e99639de91e8d95b \
  --smoke-export-sha 66570306744e989c643a9b8f448546b5acf28eac56cba10d11e9de318db7e82c --export-sha lr2e-6=$S2 [--export-sha lr1e-5=$S5]
timeout 120 ssh orchard 'bash -s' < scripts_v3/r0dev_lr2e-6_primary_dry.sh     # expect DRYRUN_CHECK PASS and "unfilled pins: [none]"
timeout 120 ssh orchard 'bash -s' < scripts_v3/r0dev_lr2e-6_primary_submit.sh
# then r0dev_lr2e-6_secondary, r0dev_lr1e-5_primary, r0dev_lr1e-5_secondary (R0-dev, each read once);
# then ONLY the chosen (arm, protocol) on the benchmarks: scripts_v3/bench_<arm>_<protocol>_{dry,submit}.sh
```
Each evaluation job takes one of the user's five `general` slots. R0-dev takes about 1 to 1.5 h, and the benchmarks about 4 to 5 h.

## 8. Differences from the receipts and the brief
- The hold flag is `HOLD=1`, the script's own switch, not `SBATCH_EXTRA`, which the script does not have.
- The full `sbatch` line has no `--account`, as in the build receipt, so Slurm applied the default `mt01`.
- With `--export=ALL`, the job environment also carries `HOLD=1`. Nothing in the job reads that variable.
- **Files written (all new):**
  - `stage/b1prime/dryruns/dry_full_HOLD=1.out{,.err}`;
  - `watch/b1prime_full_watch.sh`;
  - `logs/b1prime/{full_submit.txt, full_watch_status.txt, full_watch.nohup, live_178638.log (once running)}`;
  - this receipt.
