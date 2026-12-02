# Receipt: Stage-3 v1.2c (F2, mask off, LM LR 2e-6) queued held, with its watchdog and the export build (lane `spatial_v2_v11/s3_v12c_run`, trinity-2-18)

Written 2026-12-02 about 04:30 ET. Status file: `logs/s3_v12c_run/status.txt`.

## 1. The job
- **Orchard job `179094`** (`a15_s3_v12c`), run `s3_v12c_nomask_lr2e6`, submitted 04:16:34 ET. At 04:16:48 ET it was `PENDING`, reason `JobHeldUser`, `TimeLimit=07:00:00`, `advanced`/`adv_4gpu_qos`, 4 GPUs, 32 CPUs, 512G.
- **Release command** (the orchestrator's; this lane never releases): `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release 179094'`
- **The `sbatch` line** (from the self-check's dry run of the same script):
  `sbatch --parsable --job-name=a15_s3_v11 --partition=advanced --qos=adv_4gpu_qos --nodes=1 --ntasks=1 --mem=512G --gpus-per-node=4 --cpus-per-task=32 --time=18:00:00 --output=/tmp/a15_s3_v11_%j.out --error=/tmp/a15_s3_v11_%j.err --export=ALL -J a15_s3_v12c --time=07:00:00 --hold --wrap <3586-byte wrap>`
  The later `-J` and `--time` override the helper's built-in name and 18 h.
- **Script:** `stage/s3_v12c_run/submit_s3_v12c_nomask_lr2e6_held.sh` (sha256 `2fea8b1f…adcb`). It is a copy of the diagnosis lane's `stage/diag_v12b_b1p/s3_v12c/submit_s3_v12c_nomask_lr2e6.sh` (sha256 `eef69141…160c`, the one pinned in its `MANIFEST.txt`). The copy changes one line, `SBATCH_EXTRA="-J a15_s3_v12c --time=06:00:00"` → `"-J a15_s3_v12c --time=07:00:00 --hold"` (`stage/s3_v12c_run/held_vs_diag.diff`).
- **Self-check** (`stage/s3_v12c_run/selfcheck_and_submit_held.sh`; output `selfcheck_and_submit.out`). It ran in the same invocation, immediately before the single submission, and passed:
  - the dry-run payload is byte-identical to the diagnosis lane's dry payload and to job 178221's (= v1.2b's) payload;
  - the sbatch line equals the diagnosis lane's dry-run line except `--time=07:00:00 --hold`;
  - `WARN-INFO v12c run=s3_v12c_nomask_lr2e6 lm_lr=2e-6 whole_vis_mask_prob=0.0`, with the intended prefixes;
  - the helper sha is `fd431f55`, as for v1.2b;
  - the Stage-2 parent pin `4311adb481b5…c17e` equals v1.2b's `config_summary.json parent_bundle_sha256` (job 178629);
  - the output prefix `gs://…/spatial_v2/s3_v12c_nomask_lr2e6/` and the live-log prefix `gs://…/orchard_live_logs/s3_v12c_nomask_lr2e6/` held no object;
  - no job appeared during the dry run;
  - 9 of our jobs were on `advanced` (below 11), and no `a15_s3_v12c` job existed.
- **Time limit 07:00:00, and why.**
  - v1.2b took 4:54:19 for the same 1,000 steps: about 13 min of staging and load, 276.7 min of summed step time (16.6 s/step on average), and about 5 min of export.
  - The mask costs no compute. `stage2_model.py` (WholeVisMask, around line 2971) multiplies the visual prefix by 0 per sample (`vis_flat * keep_vis`). Masked samples keep the same sequence length, the vision tower still runs, and the attention mask is unchanged. With the mask off, each step does the same FLOPs.
  - The estimate is therefore 4:55. The 7:00 limit leaves 2:05 of margin, above the 1:30 the brief requires, and covers a slower node. v1.2b's per-poll step time ranged from 13 to 19 s.

## 2. Payload diff against v1.2b's submission
`stage/s3_v12c_run/held_vs_v12b_filled.diff` (against `stage/s3_v12b_launch/submit_s3_v12b_cov_filled.sh`, job 178629):
- `export WHOLE_VIS_MASK_PROB=0.0 LM_LR=2e-6` added. v1.2b left both to the launcher's defaults: `orchard_stage3_launch.sh` sets `LM_LR` to `2e-6` and `WHOLE_VIS_MASK_PROB` to `0.25`. v1.2b's `config_summary.json` records `lrs.lm = 2e-06` and `whole_vis_mask_prob = 0.25`. **The only recipe change is the mask probability.** `train_stage3.py` sets `model.whole_vis_mask_prob` from the argument after the parent loads (around line 618). Unlike Stage 2, it has no 0.0 → 0.25 override.
- `RUN_ID`, `GCS_OUT_URI`, `GCS_LIVE_LOG_URI` and the job name are new, the time limit is 7 h, `--hold` is added, and the header comment and a `WARN-INFO` echo changed.
- The rest is identical:
  - the same S2 parent URI and pin;
  - the same E05 rows (7,289) and code tar default;
  - seed, steps (1,000), warm-up and every other LR;
  - loss weights and clipping.

## 3. Kill test, and its reproduction of v1.2b's 1.11
- **Script:** `stage/s3_v12c_run/killtest.py`. The computation follows the diagnosis lane (`logs/diag_v12b_b1p/train_fit.md`):
  - per-QA-sample CE = `l_lm × 16 / n_qa(step)`, with `n_qa` from B1′'s log `logs/b1prime/full_lr2e-6_small/train_log.jsonl` (phase 2);
  - the window ratio is the mean of that over the window, divided by the mean of B1′'s per-step `loss` over the same steps.
- **v1.2b's Stage-3 log, steps 451-550:** ratio **1.1089** (S-V2 0.2849 / B1′ 0.2569). This equals `train_fit.md`'s 0.2849 / 0.2569 = 1.11. Both the saved `train_log.jsonl` and the live stdout format (`job_178629.out.snapshot`) give the same number (`stage/s3_v12c_run/killtest_selftest_v12b.out`).
- **v1.2b at the trend windows**, for reading v1.2c's trend lines:
  - 151-250: 1.0808;
  - 251-350: 1.0935;
  - 351-450: 1.0859.

## 4. Watchdog
- **Process:** pid **3834091** on trinity-2-18: `setsid nohup python3 -B stage/s3_v12c_run/watch_s3_v12c.py loop`, in its own session. Its launching shell, pid 3834090, holds nothing.
- **Polling:** one `ssh orchard` poll (squeue + sacct) every 300 s while the job is held or pending and every 120 s while it runs, plus GCS reads of the live log once the job has started.
- **Detail file:** `logs/s3_v12c_run/watch_detail.txt` gets one line per poll: state, step, s/step, `l_lm`, and the projected end against the limit.
- **Events in `logs/s3_v12c_run/status.txt`:**
  - `JOB_RUNNING`;
  - `KILL_TREND` at steps 250, 350 and 450, each over the trailing 100 steps;
  - `KILL_TEST ratio=<x> threshold=1.08 verdict=<PASS|FAIL>` at step 550;
  - `TIME_ALERT` when the projected end, including 10 min for the export, comes within 30 min of 7:00;
  - an error signature or non-finite loss, logged as `JOB_RUNNING … ERRSIG`;
  - `TRAIN_COMPLETE`, with the bundle URI, weights sha and size, and the recipe fields read back from `config_summary.json`, or `TRAIN_FAILED`;
  - `WATCH_EXIT` with the final state.
- **It never cancels anything.**
- **Dry test:** a run end to end on v1.2b's finished job 178629 printed the trend lines, `KILL_TEST ratio=1.1089 … FAIL`, `TRAIN_COMPLETE … weights_sha256=c0cb4050… whole_vis_mask_prob=0.25 lm_lr=2e-06 parent=ok` and `WATCH_EXIT`. It wrote to a scratch directory, not the lane's status file.
- **Clock times at v1.2b's rate**, counted from the moment the job starts (release plus scheduling); add up to 3 min for the live-log mirror and the poll:

| event | after start | start 06:10 ET | start 07:30 ET |
|---|---:|---:|---:|
| `KILL_TREND` 250 | 1:30 | 07:40 | 09:00 |
| `KILL_TREND` 350 | 1:58 | 08:08 | 09:28 |
| `KILL_TREND` 450 | 2:26 | 08:36 | 09:56 |
| `KILL_TEST` 550 | 2:54 | 09:04 | 10:24 |
| step 1000 | 4:50 | 11:00 | 12:20 |
| `TRAIN_COMPLETE` | 4:55 | 11:05 | 12:25 |
| limit | 7:00 | 13:10 | 14:30 |

## 5. Built ahead for the export (nothing submitted)
- **Acceptance:** `stage/s3_v12c_run/accept_v12c.sh <run_id> [job_id]`.
  - It runs v1.2b's 15 checks: the pinned `stage/s3_v12b_launch/accept_bundle.sh`, sha256 `6089efe7…`, unchanged, with steps 1000, qa 7289 and parent `4311adb4…`.
  - It adds three recipe checks on `config_summary.json`: `whole_vis_mask_prob` 0.0, LM LR 2e-6 and the parent sha.
  - Receipts go to `logs/s3_v12c_run/accept_<run_id>/`.
  - A proof run of the unchanged 15 checks on v1.2b passed 15/15 (`logs/s3_v12c_run/accept_proof_v12b.out`).
- **R0-dev and R1-dev readings** (`stage/s3_v12c_run/make_v12c_evals.sh`; outputs in `stage/s3_v12c_run/evals/`):
  - **Source:** v1.2b's own R0-dev scripts (`stage/s3_v12b_launch/r0dev_v12b_c0cb4050_*.sh`) and R1-dev scripts (`stage/r1dev/eval_v2/v12b_c0cb4050_*.sh`), pinned by sha256. Protocol, code tars, `BENCHMARKS`, `MAX_NEW_TOKENS` 32, `NUM_SHARDS` 1, 1 GPU, `-c 16`, 256G, 2 h / 3 h and `--no-requeue` are unchanged.
  - **Changes per RECIPE.md:** `-p advanced -q adv_4gpu_qos`, `--hold`, job names `a15_r0_v12c_adv` and `a15_r1_v12c_adv`, and the arm `v12c_lr2e6_adv`, with new prefixes `gs://…/eval_r0dev_20261202/v12c_lr2e6_adv/` and `gs://…/eval_r1dev_20261202/v12c_lr2e6_adv/`.
  - **The pin is left to fill:** `make_v12c_evals.sh PENDING` wrote `*_PENDING_dry.sh` with a zero pin. `make_v12c_evals.sh <W>` writes the real `_dry`/`_submit` pair and refuses the v1.2b, v1.1, Stage-2 and zero hashes.
- **Gate geometry and slot jobs** (`stage/s3_v12c_run/make_gate_adv.sh` → `stage/s3_v12c_run/gate/`):
  - held advanced copies of `submit_gate_v2_1.sh`, `dryrun_check_v2_1.sh` and `run_gate_jobs_v2_1.sh` (sources and the job body pinned; diffs beside them, 8/10, 3/3 and 7/10 lines);
  - advanced/`adv_4gpu_qos` only, `#SBATCH --hold`, job-name suffix `_adv`, a count guard (at most 10 of our `advanced` jobs), a held check after each submission and `GATE_SUBMITTED … release:` lines to this lane's status file;
  - unchanged: the attempts ledger `logs/gate_v2/reservations_v2_1/` (which the verdict reads), the job body and the 1-GPU requests;
  - the generator reproduces the three files byte for byte.
- **Dry runs with the pin unfilled** (04:23-04:28 ET; `logs/s3_v12c_run/build_dryruns.txt`), all passing:
  - R0-dev: `DRYRUN_CHECK PASS v12c_lr2e6_adv`, with sbatch `-p advanced -q adv_4gpu_qos … --hold` and test-only `to start at … partition advanced`;
  - R1-dev: the same three checks, all passing;
  - gate geometry and gate slot (label `v12c_lr2e6`, zero pin): `DRYRUN_CHECK_PASS`, test-only accepted on `advanced`;
  - all five new prefixes: `PREFIX_EMPTY`;
  - `ACCEPT_PROOF`: v1.2b through the pinned acceptance script, 15 PASS / 0 FAIL, `ACCEPT_PASS`, weights `c0cb4050…`.

## 6. Runbook: When v1.2c exports
Run from `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` on trinity-2-18. `B=timeout 150 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard`.
1. **Wait for the job to finish.** `logs/s3_v12c_run/status.txt` must show `TRAIN_COMPLETE 179094 state=COMPLETED exit=0:0` and `WATCH_EXIT`. On any other state, stop and evaluate nothing.
2. **Accept the bundle.** Run `bash stage/s3_v12c_run/accept_v12c.sh s3_v12c_nomask_lr2e6`. It must print `ACCEPT_PASS` (15/15) and `RECIPE_PASS`. Then `W=<weights_sha256= line>`; `URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v12c_nomask_lr2e6/consolidated_bundle`. Any FAIL: stop.
3. **Fill the pin.** Run `bash stage/s3_v12c_run/make_v12c_evals.sh "$W"`. It writes `stage/s3_v12c_run/evals/{r0dev,r1dev}_v12c_lr2e6_adv_{dry,submit}.sh`.
4. **Count and check space.**
   - Count: `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'squeue -u jjyeung -h -p advanced | wc -l'`. Submit only while the count is 10 or less, and the gate needs 2 places.
   - Space: each R0-dev or R1-dev job stages about 42 GiB of node-local `/tmp` and refuses to start below 300 GiB free (RECIPE §4).
5. **R0-dev reading** (one reading, never repeated).
   - Dry run: `$B 'bash -s' < stage/s3_v12c_run/evals/r0dev_v12c_lr2e6_adv_dry.sh > stage/s3_v12c_run/evals/r0dev_v12c_lr2e6_adv_dry.out 2>&1`. It must show `DRYRUN_CHECK PASS v12c_lr2e6_adv`, `-p advanced -q adv_4gpu_qos … --hold`, and test-only `to start at`.
   - Submit once: `$B 'bash -s' < stage/s3_v12c_run/evals/r0dev_v12c_lr2e6_adv_submit.sh > stage/s3_v12c_run/evals/r0dev_v12c_lr2e6_adv_submit.out 2>&1`.
   - Confirm `squeue -j <id> -h -o '%i %P %j %T %r'` shows `PENDING JobHeldUser`.
   - Log `EVAL_SUBMITTED r0dev <id>` with its release command.
6. **Gate geometry and slot** (v2.1, at least 1 min after step 5: the dry-run check fails on any new job id).
   - Run: `bash stage/s3_v12c_run/gate/run_gate_jobs_v2_1_adv.sh v12c_lr2e6 "$URI" "$W" advanced`.
   - It dry-runs, reserves attempt 1 per kind in `logs/gate_v2/reservations_v2_1/sha_${W:0:16}__{geom,slot}`, submits held, checks the hold, writes `GATE_SUBMITTED` with release commands, and registers both jobs with `stage/gate_v2/watchdog_v2_1.sh`.
   - A dry-run failure uses no attempt, so it can simply be repeated. A missing or INVALID result is re-run once, with label `v12c_lr2e6_r2`. A valid FAIL stands.
7. **Release.** The orchestrator releases the R0-dev and gate jobs. 1-GPU jobs released beside a running 4-GPU job wait as `QOSMaxGRESPerUser` (RECIPE). Measured times: R0-dev about 40 min, geometry about 9 min, slot about 38 min.
8. **Read the verdict once all three have finished** (v1.2b's protocol; only this script opens the predictions): `bash stage/gate_v2/gate_verdict_v2_1.sh v12c_lr2e6 "$W" gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261202/v12c_lr2e6_adv`.
9. **R1-dev reading.**
   - **Not submitted before `GATE_FIXED` appears in `logs/gate_v3/status.txt`** (`grep -q GATE_FIXED logs/gate_v3/status.txt`).
   - Then dry run: `$B 'bash -s' < stage/s3_v12c_run/evals/r1dev_v12c_lr2e6_adv_dry.sh`, with the same three checks as step 5.
   - Submit once, held: `$B 'bash -s' < stage/s3_v12c_run/evals/r1dev_v12c_lr2e6_adv_submit.sh`, then verify `JobHeldUser`.
   - R1-dev runs 10,446 items: at 0.7 s/item, about 2.4 h within its 3 h limit.

## 7. Limits kept
- One job was submitted (179094, held). It was neither released nor changed, and no other job was touched.
- No Git and no deletions.
- New files only, under `stage/s3_v12c_run/`, `logs/s3_v12c_run/` and `reports/`.
- Dry tests of the watchdog wrote to the session scratchpad.
