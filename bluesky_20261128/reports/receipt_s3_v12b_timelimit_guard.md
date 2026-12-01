# Receipt: time-limit guard for Stage-3 `s3_v12b_cov` (job `178629`)

Written 2026-12-01 15:25 ET by lane `spatial_v2_v11/s3_v12b_timelimit_guard` (trinity-2-18). Nothing was submitted, signalled or changed on any job. No checkpoint was evaluated.

## Bottom line
- **A kill at the limit leaves nothing usable.** The trainer saves no model, optimiser or data state while it trains. The export, cold reload and upload all run inside the job. The job's `/tmp` is private to the job (`NamespaceType=job_container/tmpfs`, `TmpFS=/tmp`) and goes away when the job ends. Only the live log reaches GCS.
- **Cases (a) and (b) do not exist for this code.** A kill during the export leaves nothing to resume. A kill during training leaves no save at all. The one exception is a kill after the 43 GB upload finished, during the launcher's last `ls`/`du` checks (about the last 10 s). In that case the checkpoint is complete on GCS, and `salvage_check_gcs.sh` detects it.
- **The fallback is case (c):** rerun the same recipe with `--time=08:00:00`. The script is prepared and passed its self-checking dry run (SELFCHECK_PASS twice).
- **Projection now** (15:19 ET, step 213): the last step is due 19:16–19:19 and the job end 19:24–19:27. The margin is **32.8 min** under the slower rate. The break-even rate is 21.0 s/step, against 18.2–18.5 s/step measured.

## The job's code is the code read here
The submit record (`logs/s3_v12b_cov_submit.txt`) names the code tar `gs://…/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst`, sha256 `159e269e…`. I downloaded the tar, confirmed its sha256 matches the `.sha256` sidecar, and extracted it to the scratchpad. These members are byte-identical to `/scratch/jjyeung/repo_distill_push/spatial_v2/`: `train_stage3.py`, `orchard_stage3_launch.sh`, `train_stage2.py`, `stage3_data.py`, `stage2_model.py` and `stage2_data.py`. The tar's `orchard_submit_gcs.sh` differs from the repository copy, but that helper runs on the login node from the repository copy (sha `fd431f55…`, the same as the submit record). The job never executes the tar's copy.

## Finding 1: what the run saves during training
- **No checkpoint at any step.** The training loop (`train_stage3.py:696-780`) writes only one JSON line per step to `train_log.jsonl` (`:692`, `:776-780`). It never saves the model, the optimiser (AdamW, `:649`), the LR schedule (computed from the step number, `:698`), the sampler or data-iterator state, or any random state.
- **The only weights the run ever writes come after the last step.** After step 1,000 the trainer gathers the full state dict and writes the bundle with `export_consolidated_bundle` (`:798-816`). It then writes `manifest.json` (`:823-854`).
- **Everything lands on job-private `/tmp`.**
  - `WORK_ROOT=/tmp/a15_s3_${JOB}` (`orchard_stage3_launch.sh:96`).
  - `OUT_DIR` and `BUNDLE_DIR` sit under it (`:100-101`).
  - So do `CODE_ROOT=/tmp/orch_178629/code` (`orchard_submit_gcs.sh:63,107`) and the parent bundle (`:291`).
  - Orchard runs `NamespaceType=job_container/tmpfs` with `TmpFS=/tmp`, so each job's `/tmp` is private and is torn down at job end. This is read-only `scontrol show config` output from 15:14 ET. **Nothing on `/tmp` survives the job.**
- **What reaches durable storage during the run:** only the stdout/stderr mirror. It goes to `gs://…/orchard_live_logs/s3_v12b_cov/job_178629.{out,err}` every 60 s (`orchard_stage3_launch.sh:182-185`). The output prefix `gs://…/spatial_v2/s3_v12b_cov/` is empty: `salvage_check_gcs.sh` returned `NOTHING_DURABLE` at 15:17 ET.
- **Contrast with Stage-2.** The Stage-2 launcher saves every 250 steps (receipt `reports/receipt_orchard_s2_v12_lm.md` §1). Those saves also stay on `/tmp`. Stage-3 has no saves at all.

## Finding 2: resume and export-only
- **No resume path exists.**
  - `parse_args` (`train_stage3.py:480-542`) has no resume or start-step option.
  - `--init-bundle` accepts only a consolidated Stage-2 bundle.
  - On start the trainer sets `optimizer_steps=0` (`:625`), builds a fresh AdamW (`:649`), starts the cosine schedule at step 0 (`:698`; `train_stage2.py:343-348`) and starts the data at epoch 0 (`:693`).
  - So even if a save existed, a "resume" would restart the schedule, the optimiser moments and the data order. It would be a different computation.
- **No export-only path exists.** Export is reachable only at the end of `run_stage3` (`:798`). The separate mode `--verify-bundle` (`:884-897`) only checks a bundle that has already been exported. A step-1,000 state exists only in GPU memory, between the last step and the end of the export. A kill destroys it.
- **A rerun is the same recipe, not the same checkpoint.**
  - These are deterministic, so a rerun with the same seed (17) reproduces them: the data order (`DistributedSampler(seed=17)` `:655`, loader generator `:668`), the schedule and the hyperparameters.
  - The weights will not be bit-identical. No deterministic-algorithm flags are set (none in `train_stage2.py`, `train_stage3.py` or `stage2_model.py`). FSDP2 reductions and CUDA kernels are therefore non-deterministic.
  - The rerun yields a **different checkpoint**, with a different hash, of the same recipe.

## Finding 3: what happens at the time limit
- **Slurm settings** (read-only `scontrol show config`, 15:14 ET):

  | Setting | Value |
  |---|---|
  | `KillWait` | 30 sec |
  | `OverTimeLimit` | 0 min |
  | partition `advanced` | `GraceTime=0`, `OverTimeLimit=NONE`, `MaxTime=1-00:00:00` |
  | `ProctrackType` | `proctrack/cgroup` |
  | job 178629 `EndTime` | `2026-12-01T19:59:50`; `TimeLimit=06:00:00`, `Requeue=1` (`Requeue` does not apply to TIMEOUT) |

  At 19:59:50 Slurm sends SIGTERM to every process in the job, then SIGKILL 30 s later. There is no extra time.
- **Traps.**
  - The trainer installs no SIGTERM handler. `enable_crash_tracebacks` (`train_stage2.py:330-340`) only enables faulthandler and registers SIGUSR1.
  - torchrun and its four workers therefore die on SIGTERM.
  - The launcher traps TERM/INT with `exit 143` (`orchard_stage3_launch.sh:187`). Its EXIT trap (`:175-181,186`) stops the mirror loop and runs one final `orch_log_flush`, which uploads the two log files only.
- **Nothing else is uploaded on the way out.** A kill during the cold reload (`:461-471`) or the hashing loses the bundle. A kill during `gcloud storage cp -r` of the bundle (`:488`) leaves at most the five small receipts (`:481-487`) and no finished weights object, because an object appears on GCS only when its upload completes. Only a kill during the final checks (`:489-499`), after the copy completed, leaves a complete bundle on GCS.

## Finding 4: export time after the last step (the number the monitor uses)
Sources: the live logs (`logs/s3_v12b_timelimit/job_178221.out`, copied from GCS; `logs/s2_v12_lm/job_178405.out.snapshot`) and the watchdog status files (`logs/s3_v11_final_watch_status.txt`, `logs/s2_v12_lm_watch_status.txt`). The last-step time comes from watchdog polls, bounded by the 60 s mirror lag.

| Phase | Stage-3 `s3_v11_final` 178221 (same trainer and launcher) | Stage-2 `s2_v12_lm` 178405 |
|---|---|---|
| Last training step | 00:51:50–00:52:55 ET (step 598 seen 00:52:25, step 600 seen 00:53:29, ~14 s/step) | 13:48:55–13:49:56 ET |
| Gather, digest, consolidate the 43 GB bundle (ends at the cold-reload timestamp) | 1.5–2.6 min (to 00:54:26) | 2.3–3.4 min (to 13:52:16) |
| Cold reload | together with the next two rows: 4.4 min (00:54:26 → "Verified GCS upload" 00:58:52) | 2.9 min (13:52:16 → 13:55:08) |
| sha256 + upload + remote checks | (in the 4.4 min above) | 1.2 min (13:55:08 → 13:56:20) |
| Job end (sacct) | 00:58:55 | 13:56:23 |
| **Last step → job end** | **6.0–7.1 min** | **6.5–7.5 min** |

The monitor uses **EXPORT_MIN = 8.0 min**, the largest measured value (7.5 min) rounded up. The bundle is 43.28 GB in both runs, and the step count does not change it.

## Projection monitor
- **File:** `watch/s3_v12b_cov_projection.sh`, started detached (`setsid nohup … loop`). **pid 2855990.**
- **Output:** one line every 5 min to `logs/s3_v12b_cov_projection.txt`; stderr goes to `logs/s3_v12b_cov_projection.nohup`.
- **Inputs:** it reads only `logs/s3_v12b_cov_watch_status.txt`. It adds no ssh and no GCS polling.
- **Rates:**
  - Both rates are wall-clock between watchdog polls.
  - `rate100` runs from the last poll at or below step−100.
  - `rate_all` runs from the first poll that showed step ≥ 1, which excludes the 12.5-min start-up.
  - The watchdog's step lags by at most ~1–2 min (the GCS mirror), so the projections run slightly late. That makes them conservative.
- **Line tag:** decided by the margin under the slower rate: `MARGIN_OK` at 20 min or more, `MARGIN_TIGHT` under 20 min, `MARGIN_GONE` under 5 min.
- **Other fields:** `break_even` (the s/step that would use the limit exactly) and `watch_age`, plus `WATCHDOG_STALE` if the watchdog has written nothing for more than 12 min.
- **After step 1,000:** it prints `TRAINING_DONE` with the export deadline.
- **Stop:** it writes `PROJECTION_EXIT` and stops when the status file shows `WATCH_EXIT`.
- **Tests:** the live status file, plus two synthetic status files (step 1,000 at 19:40 gives `MARGIN_TIGHT`; step 700 at 18:30 with WATCH_EXIT gives `MARGIN_GONE` and stops).
- **First line:**
  `MARGIN_OK 2026-12-01 15:16:22 EST step=196/1000 el=01:11:53 rate100=18.5s/step(steps 81-196) rate_all=18.3s/step(steps 1-196) last_step@100=19:19 last_step@all=19:16 end@100=19:27 end@all=19:24 (export 8.0 min) margin_slower=32.8min to 19:59:50 break_even=20.9s/step watch_age=4.7min`
- **One-shot read:** `bash watch/s3_v12b_cov_projection.sh once`.

## Fallback per case (all under `stage/s3_v12b_timelimit/`; nothing submitted)

**(a) Training finished but the export was cut off.** Nothing survives: the bundle exists only on job-private `/tmp`. There is no export-only mode and no save to export from. The one sub-case that does survive is a kill after the bundle upload completed. To tell the two apart, run this right after the job leaves the queue:
`bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/s3_v12b_timelimit/salvage_check_gcs.sh s3_v12b_cov 178629`

It does GCS listings and small reads only. It prints one of three verdicts:
- `SALVAGE_COMPLETE`: all objects are present, the weights are at least 40 GB, the manifest, sidecar and cold-reload receipt agree on one SHA, and the cold reload is ok. This **is** the checkpoint 178629 would have produced, so the gate can use it as is.
- `SALVAGE_PARTIAL` or `NOTHING_DURABLE`: go to (c).

Tests: on sealed `s3_v11_final`/178221 it gave `SALVAGE_COMPLETE` (sha `9d0dbf45…`, 43,281,614,608 B). On `s3_v12b_cov`/178629 at 15:17 it gave `NOTHING_DURABLE`.

**(b) Killed during training with a usable durable save.** This case is impossible: the trainer writes no save. Go to (c).

**(c) Nothing durable: the cheapest rerun is the same run with a longer limit.**
- **Script:** `submit_s3_v12b_cov_r2.sh`, a copy of `stage/s3_v12b_launch/submit_s3_v12b_cov_filled.sh`. The diff touches the header and four settings:
  - `RUN_ID=s3_v12b_cov_r2`
  - `GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v12b_cov_r2`
  - `GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v12b_cov_r2`
  - `SBATCH_EXTRA="-J a15_s3_r2 --time=08:00:00"`, with an optional `--dependency=afternotok:<id>` when `R2_AFTERNOTOK` is set.

  Every other setting is the same as 178629: the parent `s2_v12_lm` `4311adb4…`, E05 `e05_v3n_r2` with 7,289 rows, STEPS=1000, seed 17 and the same code tar. The new output locations never overwrite 178629's.
- **Why 08:00:00.** Today's measured need is start-up 12.5 min (job start 13:59:50 → step 1 at 14:12:18) + 1,000 × 18.3 s (5 h 05 min) + 8 min export = **about 5 h 26 min**. An 8 h limit covers a step time up to about 27 s, which is 47 % slower than today. The partition allows 24 h. The binding constraint on start time is the one-job-per-user QOS slot (see below), not backfill.
- **Dry runs** (`dry_selfcheck_r2.sh`: one ssh with squeue before, the dry run and squeue after):
  - Plain, at 15:18:11 ET: **SELFCHECK_PASS** (`logs/s3_v12b_timelimit/dry_selfcheck_r2.txt`).
  - afternotok variant, at 15:18:43 ET: **SELFCHECK_PASS** (`logs/s3_v12b_timelimit/dry_selfcheck_r2_afternotok.txt`).

  In both runs:
  - The first non-warning line was `DRY RUN (not submitted):`.
  - `squeue -u jjyeung` showed no new job.
  - The payload was byte-identical to 178629's.
  - The sbatch prefix equalled 178629's except `-J a15_s3_r2 --time=08:00:00` (and the dependency in the second variant).
  - The parent URI and hash were the `s2_v12_lm` ones.
- **Submit command** (orchestrator only; one ssh; it refuses if the salvage check says `SALVAGE_COMPLETE`, if 178629 is still queued or COMPLETED, if the r2 prefixes are not empty, or if an `a15_s3_r2` job already exists):
  `bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/s3_v12b_timelimit/submit_once_r2.sh`
  It writes `logs/s3_v12b_cov_r2_submit.txt`.
- **Pre-queue variant, to run now:**
  `bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/s3_v12b_timelimit/submit_once_r2.sh afternotok`
  This form requires 178629 to be RUNNING.
- **Watchdog for the rerun:** `stage/s3_v12b_timelimit/s3_v12b_cov_r2_watch.sh` is a copy of the current watchdog with the live log, state directory and status file renamed to `s3_v12b_cov_r2`. Start it with `JOB=<r2 id> EXPECT_S2_SHA=4311adb481b5d8b7a870ac8a79cd708b638565901e537c7fe4ff79234cf5c17e … loop`.
- **What r2 means for the gate.** r2 is a new candidate with a new hash. It is not the checkpoint 178629 would have produced. Because 178629 left nothing, no candidate has been read, so the gate reads r2 once as the candidate. These references in `stage/s3_v12b_launch/AFTER_EXPORT.md` must be repointed from `s3_v12b_cov`/178629 to `s3_v12b_cov_r2`/the r2 job id:
  - lines 3 and 15–18 (job, output, live log);
  - line 35 (bundle URI).
- **The scheduling catch (decisive for when r2 finishes).**
  - `adv_4gpu_qos` allows **one 4-GPU job per user** (`MaxTRESPU=gres/gpu=4,node=1`, from `sacctmgr`).
  - Our job **178487 `a15_nav5_t300`** (a nav lane, 5 h limit, priority 8152) is pending on `QOSMaxNodePerUserLimit`. It takes the slot the moment 178629 ends.
  - 178629 had priority 7,938 at submission, so a fresh r2 would rank below 178487.
  - Unless 178487 is held or given a higher nice value when 178629 dies, r2 starts around 01:00 and finishes around 06:30. Otherwise r2 starts around 20:01 and finishes around 01:30.
  - No parallel hedge is possible now: `general_qos` allows 1 GPU, and `preempt_qos` is preemptible with REQUEUE and has 1-GPU jobs of ours pending since 11-23.

## Cheap action now that widens the margin
**None exists that leaves the job untouched.** The remaining work (785 steps plus the export) runs entirely inside 178629. The node it shares (`orchard-community-2`, with another user's 4-GPU job and CPU-only jobs) is not ours to change, and our only load there is the 60 s log mirror.

The nearest cheap action shortens **restart latency**, not the margin: pre-queue r2 now with `submit_once_r2.sh afternotok`, and decide in advance about 178487.
- **Gain:** r2 can start within about a minute of a 19:59:50 TIMEOUT, but only if it outranks or is unblocked from 178487.
- **Risks:**
  1. If 178629 COMPLETES, r2 sits pending forever with `DependencyNeverSatisfied`. It must then be taken out of the queue by hand, or it holds a submit slot (`MaxSubmitPU=12`; we have 5 in this QOS).
  2. Holding 178487 touches another lane's job, so it needs a STOP_NOTICES row.
  3. A pending dependent job does not reserve the slot by itself.

I took none of these actions.

## Advice
- **If the monitor reads `MARGIN_TIGHT` (5–20 min):** leave the job alone. The faster-rate projection usually still fits, and the 8 min export figure already sits above every measured export. Then:
  - From 19:10 ET, read the live log at 1-min cadence. The watchdog polls only every 5 min.
  - Re-run `dry_selfcheck_r2.sh` so the fallback is fresh.
  - Decide now what happens to 178487 if 178629 dies, and optionally pre-queue r2 with the afternotok variant.
  - Warn the gate and fine-tune lanes that the candidate may slip to about 01:30.
- **If it reads `MARGIN_GONE` (under 5 min or negative under the slower rate):**
  - If the faster-rate `end@` is still before 19:59:50, wait. The export may finish in the last minutes. Run `salvage_check_gcs.sh` as soon as the job leaves the queue, because `SALVAGE_COMPLETE` means the checkpoint is usable as is.
  - If both `last_step@` times fall after about 19:52 for two consecutive readings, training cannot finish with time to export, and nothing the job produces can survive. Then free the 4-GPU slot for r2 ahead of 178487 (hold it, with a stop notice) and submit `submit_once_r2.sh` at the TIMEOUT.
  - Ending 178629 early only saves the minutes it has left. That is the orchestrator's call, and I do not recommend it before those two readings.

## Lane log
- **ssh sessions to Orchard: 5, all read-only queries or dry runs.** The two dry runs were 32 s apart (15:18:11 and 15:18:43), which breaks the one-per-minute rule once.
- **Permission refusal:** a command starting `sleep 45; …` was blocked ("use Monitor"). I did not retry it; I sent the next ssh only after more than a minute had passed.
- **No other writes on Orchard.** No Git, no deletions.
- **New files:**
  - `watch/s3_v12b_cov_projection.sh`
  - `stage/s3_v12b_timelimit/{submit_s3_v12b_cov_r2.sh, dry_selfcheck_r2.sh, submit_once_r2.sh, salvage_check_gcs.sh, s3_v12b_cov_r2_watch.sh, dry_r2*.out/.err, payload_r2*.txt}`
  - `logs/s3_v12b_timelimit/` (live-log copies, dry-run and salvage outputs)
  - `logs/s3_v12b_cov_projection.{txt,nohup}`
  - this receipt
