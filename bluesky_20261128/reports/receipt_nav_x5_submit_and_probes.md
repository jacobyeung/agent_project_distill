# Receipt: X5 submitted held, its death watch, its traces wired, and the instruction-use probe on X2, X3 and X5

Lane `spatial_v2_v11/nav_x5_submit_and_probes`, trinity-2-18, 2026-12-02 03:29 to 03:37 ET. Paths are relative to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Event file: `logs/nav_explore/x5_status.txt`.

## X5 job
- **Job `179072`** `a15_navx_bA_v6opdec`, submitted 03:30:34 ET by `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < logs/nav_explore/bA_v6opdec/submit.sh` (output `logs/nav_explore/bA_v6opdec/x5_submit.out`). Verified at 03:30:40 ET: `PENDING JobHeldUser`, `advanced`/`adv_4gpu_qos`, limit 3:00:00.
- **sbatch line** (from the 03:30:28 ET dry run, `logs/nav_explore/bA_v6opdec/dry.out`): `sbatch --parsable --job-name=a15_cot_apnav --partition=advanced --qos=adv_4gpu_qos --nodes=1 --ntasks=1 --mem=512G --account=mt01 --gres=gpu:4 --cpus-per-task=64 --time=1-00:00:00 --no-requeue --output=/tmp/a15_cot_apnav_%j.out --error=/tmp/a15_cot_apnav_%j.err --export=ALL -J a15_navx_bA_v6opdec -p advanced --qos=adv_4gpu_qos --gres=gpu:4 --cpus-per-task=64 --mem=512G --time=03:00:00 --no-requeue --hold --wrap <payload>`. The last `--time` and `-J` win.
- **Limit basis.** 300 steps at 12 s per step take 60 min. Staging, validation and export add about 20 min, as X2 shows: 300 steps at 8.77 s per step took 56:31 elapsed. That makes about 80 min against 180 min, which leaves more than an hour to spare.
- **Pre-submit checks.** Dry check rerun at 03:30:28 ET: PASS, with no new job and the script hashes unchanged (`logs/nav_explore/bA_v6opdec/dry_check.txt`). The output prefix `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v6opdec_kf4_win60_dec8_s17_k300/` was empty ("matched no objects"). The recipe was not changed.
- **Release command:** `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release 179072'`. This lane did not release the job. At 03:32 ET its reason had changed to `QOSMaxNodePerUserLimit` and its priority to 8151, while `179035` now showed `JobHeldUser`. So someone else released X5 and held `179035` within two minutes of submission, which is consistent with the orchestrator placing X5 in the 4-GPU order. X5 waits behind `178987`.

## Detached processes (all `setsid nohup`; none holds, releases, cancels or changes a job; none deletes anything)
| pid | script | status file | ends when |
|---|---|---|---|
| 3758074 | `stage/nav_x5/watch_x5.sh 179072` (copy of `stage/nav_x4/watch_x4.sh`) | `logs/nav_x5/x5_watch_status.txt`; events `JOB_RUNNING x5`, `TRAIN_COMPLETE x5`, `TRAIN_FAILED x5 <state>`, `WATCH_EXIT x5` in `logs/nav_explore/x5_status.txt` | the job leaves squeue with a terminal sacct state (a held or pending job keeps it polling), or ssh fails 4 times in a row, which writes `BLOCKED` and the restart command |
| 3761439 | `stage/nav_x5/submit_queue_x5.sh` (copy of `submit_queue_x23.sh`) | `logs/nav_x5/submit_queue_x5_status.txt`; `TRACES_SUBMITTED x5 <jid> (p<k>_gen)` in `x5_status.txt` | all three traces are submitted; or `TRAIN_FAILED x5` or X5's `WATCH_EXIT` arrives without `TRAIN_COMPLETE`; or 30 h pass with no marker; or `go_x5.sh` fails twice (writes `BLOCKED`) |
| (started by 3761439 after the first trace submission) | `stage/nav_x5/watch_x5_trace.sh x5` (copy of `watch_x23_trace.sh`) | `logs/nav_v5_trace/x5_trace_watch_status.txt` | it writes `all three terminal; all COMPLETED=<0/1>`, then `WATCH_EXIT` |
| 3761973 | `stage/nav_x5/probe_queue_x5.sh`: the probe retry loop for x2, x3, x5 | `logs/nav_x5/probe_queue_status.txt`; `PROBES_ARMED <name> job <jid> submitted` in `x5_status.txt` | every name is submitted or given up (`GIVEUP <name>`). X5 waits for `TRAIN_COMPLETE x5` and reads `bundle_sha256` from its `run_summary.json` |
| (started by 3761973 for each submitted probe) | `stage/nav_x4/probe/watch_probe.sh` | `logs/nav_x4/probe_watch_<name>.txt` | the job ends (`WATCH_EXIT`) |
| 3778874 | `stage/nav_x5/finish_probes_x5.sh` (modelled on `finish_probes.sh`) | `logs/nav_x5/finish_probes_x5.log` (last line `FINISH_EXIT`); `PROBE_RESULT <name> ...` in `logs/nav_x4/status.txt` | x2, x3 and x5 are each fetched or skipped, or 30 h pass (writes `BLOCKED`). It then writes `logs/nav_x4/probe_results/readout_x2_x3_x5.{txt,json}` |

The X5 watchdog differs from the X4 one in four ways. It has X5's names and paths, and it writes its events to `x5_status.txt`. It tolerates 4 ssh failures in a row instead of 2, because the job may sit held or pending for hours. It skips the GCS log reads while the job is PENDING. It writes `TRAIN_FAILED x5 <state>` when the job ends without `COMPLETED` and the `TRAIN_COMPLETE` marker.

## Trace jobs (X5, not yet submitted: gated on `TRAIN_COMPLETE x5`)
- Names: `nav_x5t_p0_gen`, `nav_x5t_p1_gen`, `nav_x5t_p2_gen` (Slurm `-J a15_nav_x5t_p<k>_gen`). Job directories are `logs/nav_v5_trace/nav_x5t_p<k>_gen/` and the id list is `logs/nav_v5_trace/jobs_x5.txt`.
- Built by `stage/nav_x5/make_trace_job_x5.sh`. Against X2's `env.sh` it differs only in the bundle (`.../nav_e2e_N0_v6opdec_kf4_win60_dec8_s17_k300/final_bundle`), the run id, the live-log name and the output prefix. Everything else matches X2's traces: the v5t2 evaluator tar, 84 `train_cal_dev` episodes in slices 0:28, 28:56 and 56:84, 200 steps, STOP suppressed, 4 parity episodes, 1 GPU and 58 min.
- Output prefix: `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/diag_N0_x5_caldev_trace/<name>/` (new and empty at 03:31 ET).
- Gate and submission: `stage/nav_x5/go_x5.sh` (copy of `go_x23.sh`). It runs the unchanged `stage/nav_v5_trace/gate.sh` on X5's prefix (marker, `run_summary` steps 300, `final_bundle` files) under the gate variable `X5GATE`. A gated-demo dry run of `nav_x5t_p0_gen`, gated on X2's finished prefix, passed at 03:32:23 ET (`logs/nav_v5_trace/nav_x5t_p0_gen/dry_gatedemo_check.txt`).

## Probe jobs
| name | bundle | weights sha256 | output prefix | state at 03:35 ET |
|---|---|---|---|---|
| x2 | `.../nav_e2e_N0_v6op_kf4_win60_s17_k300/final_bundle` | `47f055e9...a3c2` | `gs://.../nav_e2e_vla/nav_x4/instrprobe/x2/` | built, dry run PASS 03:34:54 ET, waiting for a slot (5 of ours on `general`) |
| x3 | `.../nav_e2e_N0_v6dartt_kf4_win60_s17_k300/final_bundle` | `044ffafb...bcf5` | `.../instrprobe/x3/` | queued behind x2 in the loop |
| x5 | `.../nav_e2e_N0_v6opdec_kf4_win60_dec8_s17_k300/final_bundle` | from X5's `run_summary.json` `bundle_sha256` (= the bundle manifest's `weights_sha256`) | `.../instrprobe/x5/` | waits for `TRAIN_COMPLETE x5` |

Job names are `a15_x4ip_<name>`; 1 GPU, 30 min. `go_probe.sh` refuses while this user has 5 or more jobs on `general` or 2 probe jobs queued, so x5 also waits until the x2 or x3 probe has left the queue.

## Workarounds in `run_probe.sh` and the trace tooling
- `run_probe.sh` cannot be retried after a "no slot" refusal. It calls `make_probe_job.sh`, which refuses an existing `logs/nav_x4/probe_<name>/`, and under `set -e` it exits on `go_probe.sh` rc 5. The retry loop therefore runs its three steps separately: make once, then `go_probe.sh <name> submit` every 5 min, then `watch_probe.sh` started exactly as `run_probe.sh` starts it.
- `go_x23.sh` appends to `jobs_x23.txt` and `fetch_results_x23.sh` accepts only `x2`/`x3` names and the x23 base. Both were copied with X5's names (`go_x5.sh`, `fetch_results_x5.sh`) so that no existing file is edited.
- `readout_x23.py`, `paired_outcomes_t300.py` and `diag_extra_x23.py` take paths, so they accept X5's results unchanged. The read-out keeps the fixed criteria file `logs/nav_v5/pass_criteria.txt` (sha256 pinned in the script).
- The trace submitter and the probe loop each count `general` jobs before submitting, so if both submit in the same minute our count can reach 6.

## Remaining steps for the read-out
1. **Traces**, once `logs/nav_v5_trace/x5_trace_watch_status.txt` says `all three terminal; all COMPLETED=1`. On a parity failure, stop. On an infrastructure failure, resubmit once with `bash stage/nav_x5/go_x5.sh nav_x5t_p<k>_gen submit`, then restart the watch: `setsid nohup bash stage/nav_x5/watch_x5_trace.sh x5 > logs/nav_x5/watch_x5_trace.nohup2.log 2>&1 < /dev/null &`.
   - `bash stage/nav_x5/fetch_results_x5.sh nav_x5t_p0_gen nav_x5t_p1_gen nav_x5t_p2_gen`
   - Against step 1250: `/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -I -B stage/nav_v5_trace/readout_x23.py --trace logs/nav_v5_trace/results/nav_x5t_p0_gen logs/nav_v5_trace/results/nav_x5t_p1_gen logs/nav_v5_trace/results/nav_x5t_p2_gen --json logs/nav_x5/readout_x5.json | tee logs/nav_x5/readout_x5.txt`
   - Against X2 (the arm X5 differs from in one setting): add `--reference logs/nav_v5_trace/results/nav_x2t_p{0,1,2}_gen/episodes.jsonl --ref-label x2` and write `logs/nav_x5/readout_x5_vs_x2.{json,txt}`. X2's results must be fetched first with `fetch_results_x23.sh`.
   - `python -I -B stage/nav_v5_trace/paired_outcomes_t300.py --cand logs/nav_v5_trace/results/nav_x5t_p*_gen/episodes.jsonl --ref logs/nav_v5_trace/results/nav_x2t_p*_gen/episodes.jsonl`
   - `python -I -B stage/nav_v5_trace/diag_extra_x23.py x2=<X2's three episodes.jsonl, comma-separated> x5=<X5's three>`
   - Judge against `reports/receipt_nav_x4_and_instruction_probe.md` section C rank 2. Success is dpref > 0 on at least 0.70, or toward on at least 0.70, and the turn-start change share up at least 0.05 over X2 with a CI that excludes 0. Kill if dpref and toward are both at most 0.55, or if the closed loop falls below X2 − 3 on oracle or SR.
2. **Probes.** The work is automatic: `PROBE_RESULT x2|x3|x5 ...` lines appear in `logs/nav_x4/status.txt`, each against s1250 with the paired change against t300, and for x5 also against x2. By hand: `bash stage/nav_x4/probe/fetch_probe.sh <name>`, then `python -I -B stage/nav_x4/probe/readout_probe.py s1250 t300 x2 x3 x5`. To resubmit a probe after an infrastructure failure: `bash stage/nav_x4/probe/go_probe.sh <name> submit`, then `setsid nohup bash stage/nav_x4/probe/watch_probe.sh logs/nav_x4/probe_watch_<name>.txt <jid>:<name> &`. The finisher must also be restarted if it has already exited.

## Files
New: `stage/nav_x5/{watch_x5.sh, make_trace_job_x5.sh, go_x5.sh, submit_queue_x5.sh, watch_x5_trace.sh, fetch_results_x5.sh, probe_queue_x5.sh, finish_probes_x5.sh}`; `logs/nav_x5/`; `logs/nav_v5_trace/nav_x5t_p{0,1,2}_gen/`; `logs/nav_x4/probe_x2/`; `logs/nav_explore/x5_status.txt`; `logs/nav_explore/bA_v6opdec/x5_submit.{out,err}`, `x5_submit_time_et.txt`. Appended: `logs/nav_explore/jobs.txt` (`179072 nav_e2e_N0_v6opdec_kf4_win60_dec8_s17_k300`). The 03:30 dry run rewrote `logs/nav_explore/bA_v6opdec/{dry_check.txt, dry.out, dry.err, sq_pre.txt, sq_post.txt}`, as the brief's step 1 requires.
