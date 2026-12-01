# Receipt: Stage-3 `s3_v12b_cov` launch (lane `spatial_v2_v11/s3_v12b_launch`, trinity-2-18)

Written 2026-12-01 ~14:00 ET. **Status: submitted and PENDING. Start-up is NOT yet verified.** The lane handed back before the job started.

## Stage-2 parent
Job 178405 is ACCEPTED (`reports/receipt_orchard_s2_v12_lm.md`). Its bundle is `gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v12_lm/consolidated_bundle`, with `weights_sha256` `4311adb481b5d8b7a870ac8a79cd708b638565901e537c7fe4ff79234cf5c17e`.

## Submission
- **Job:** Orchard **178629** (`a15_s3_final`), submitted once and not held at 2026-12-01 13:57:28 ET, 29 s after 178405 completed (13:56:23 Orchard time). The settings table is in `logs/s3_v12b_cov_submit.txt`.
- **Differences from 178221:**
  - `RUN_ID=s3_v12b_cov` and `STEPS=1000`;
  - `GCS_E05_URI=…/e05_v3n_r2_all_verified.jsonl` with `EXPECT_E05_ROWS=7289`;
  - the parent URI and its hash;
  - empty output and live-log prefixes.
  The `--time=06:00:00` limit and everything else are identical to 178221.
- **Rows object:**
  - sha256 `fdeba519…656a`, 7,991 lines, generation `1796124577173973`. The generation was the same at 13:4x and at 13:57.
  - The sha256 matches `reports/E05_V3N_R2_REPORT.md` and the GCS sidecar.
- **Dry run:** `stage/s3_v12b_launch/fill_and_dry_s3_v12b.sh` printed **SELFCHECK_PASS**:
  - the first line was `DRY RUN (not submitted):` and no new job appeared;
  - the payload was byte-identical to 178221's, and so was the sbatch prefix;
  - the filled copy differs from `stage/s2_v12_prep/submit_s3_v12b_cov.sh` only in the two placeholder lines.
- **Queue at 13:59 ET:**
  - 178629 is PENDING (Priority 7938). It sits behind 178582 (user wxu2, 4 GPU, priority 8045, reason Resources, estimated start 14:09). Slurm estimated 178629's start at 14:59.
  - The held jobs 178487, 178246 and 178327 stay held; this lane touched no other job.

## Start-up checks still to do (not done)
- **Parent hash.** The job must print `Stage-2 parent weights_sha256=4311adb4…`.
- **Data line and T1.** `[Stage-3 Data]` must show qa=7289, 0 rejected and replay fraction 0.25. That is T1.
- **Rows hash.** The job itself does **not** verify the rows file's hash. `orchard_stage3_launch.sh`:337 copies `GCS_E05_URI` without a hash check. Only the row count fails closed (`--expect-e05-rows`). The hash and generation were checked on GCS just before submission.
- **Frozen vision.** `base_vision_trainable_params=0`.
- **Memory.** Last night's range: rank-0 host+child about 7 GiB, cgroup about 101 GiB at step 1, peak 51.8 GiB allocated / 68.5 GiB reserved.
- **T2a and T2b.** T2a windows 1–50 and 951–1000 against the sealed run (the watchdog prints them). T2b is the L4 CPU replay; this lane found no script for it under `stage/`.

## Watchdog
- **Process:** `watch/s3_v12b_cov_watch.sh loop`, pid **2761248** (`setsid nohup`), started with `JOB=178629 EXPECT_S2_SHA=4311adb4…`. Status file: `logs/s3_v12b_cov_watch_status.txt`.
- **Cadence:** every minute while PENDING and for the first 30 minutes of RUNNING, then every 5 minutes.
- **Status lines and alarms:** see the script header. An ssh failure alone never raises an alarm. The script ends with `WATCH_EXIT` and the `sacct` state.
- **Test:** checked against 178221's live log; the T2a window and `WATCH_EXIT COMPLETED` were correct. Last night's watchdog regex never matched the memory line (`mem=n/a` all night); the new regex does.

## Prepared for after the export (not run)
`stage/s3_v12b_launch/AFTER_EXPORT.md` holds the steps in order:
- the bundle acceptance (`accept_bundle.sh s3`);
- the `general` queue precheck;
- the R0-dev evaluation built from reference arm `v11_9d0dbf45` (`make_r0dev_v12b.sh`). Its stand-in dry run with v1.1 printed `DRYRUN_CHECK PASS`, but `sbatch --test-only` printed `QOSMaxSubmitJobPerUserLimit`;
- `run_gate_jobs_v2_1.sh … general`, which accepts `general`;
- `gate_verdict_v2_1.sh`;
- the two-attempt rule.

**Blocker:** `general_qos` allows 1 running and 5 submitted jobs per user, and it is at 5 of 5. Two of those five are the held jobs `178265` and `178266` (`a15_lb_parity_*`). `submit_gate_v2_1.sh` reserves an attempt before `sbatch` runs, so a rejected submission uses up an attempt.

## Other
A read-only grep containing the text `rm ` tripped `rm_guard` and was queued as a row in `PENDING_USER_COMMANDS.md` (src `claude:47aee94e`, 18:38:42Z). It is a false positive, and nothing needs to run.
