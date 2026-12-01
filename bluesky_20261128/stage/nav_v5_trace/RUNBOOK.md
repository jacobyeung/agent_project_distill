# Runbook: step-300 traces, from "fine-tune wrote its completion marker" to "verdict"

Run on a Trinity compute node (`hostname -s` must print `trinity-<r>-<n>`). Paths are relative to
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Times in ET (`TZ=America/New_York date`).
`SSH="timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard"`; at most 2 sessions, at most one poll a minute.
`G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` is the only GCS client. `PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python` (Python 3.12, numpy) runs the read-out.

What runs: the fine-tune's `final_bundle` (step 300, `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v5test_onpolicy_s17_k300/final_bundle`) traced on `train_cal_dev` positions 0-27, 28-55 and 56-83, corrected frames, STOP suppressed, 200 steps, parity check on 4 episodes, code tar `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_v5_trace/code/nav_e2e_code_v5t2_trace.tar.zst` (sha256 `e2ceca36ddbc8f2c3ad9bc3994987e2fae260e1aaa97384796856268c7e0994c`; move-agreement bar 0.92; a trace episode reaching an all-black frame ends at its last valid step, is flagged and scored on its trace; more than 5 such episodes in a job, or a blank first frame, aborts the job).

Job directories: `logs/nav_v5_trace/nav5t_t300_p{0,1,2}_{gen,pre}/` (`gen` = `-p general -q general_qos`, `pre` = `-p preempt -q preempt_qos`; 1 GPU, 16 CPUs, 128G, 58 min, `--no-requeue`). Outputs: `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/diag_N0_v5test_caldev_trace/<name>/`. Submitted ids: `logs/nav_v5_trace/jobs.txt`.

## 1. Check the completion marker
```
bash stage/nav_v5_trace/gate.sh
```
Passes only with the last line `GATE_PASSED gs://.../nav_e2e_N0_v5test_onpolicy_s17_k300/TRAIN_COMPLETE`: `TRAIN_COMPLETE` exists (the launcher uploads it after `final_bundle/`), `run_summary.json` says `TRAIN_COMPLETE` with `steps` 300, and `final_bundle/` holds `policy_weights.safetensors`, `nav_policy_config.json` and `dtype_manifest.json`. Otherwise it prints `GATE_REFUSED: <reason>`. While 178487 runs, poll at most once a minute (`$SSH 'squeue -j 178487 -h -o "%T %M"'`). If 178487 ends without the marker (`sacct -j 178487 -o JobID,State,Elapsed,ExitCode`), stop and report: there is nothing to trace.

## 2. Choose the partition
```
$SSH 'squeue -u jjyeung -h -o "%i %P %j %T"'
```
`general` allows one running and five submitted jobs per user: use the three `_gen` jobs when fewer than 3 of this user's jobs are pending on `general` (they then run one after the other, about 25-35 min each). Otherwise use the three `_pre` jobs (they can run in parallel but can be preempted). Never queue the `_gen` and `_pre` twins of the same position at the same time.

## 3. Submit (one command per position)
```
bash stage/nav_v5_trace/go.sh nav5t_t300_p0_gen submit
bash stage/nav_v5_trace/go.sh nav5t_t300_p1_gen submit
bash stage/nav_v5_trace/go.sh nav5t_t300_p2_gen submit
```
(`_pre` in place of `_gen` for preempt.) Each call re-runs the gate, then the self-checking dry run (passes only if the first non-warning output line is `DRY RUN (not submitted):` and `squeue -u jjyeung` shows no new job), then submits and appends `<jobid> <name> submitted <time>` to `logs/nav_v5_trace/jobs.txt`. `submit.sh` sent any other way refuses at its first line (exit 3) because it lacks the gate token. Dry run only: `bash stage/nav_v5_trace/go.sh <name> dry`.

## 4. Watch (one poll a minute)
```
$SSH 'squeue -j <id1>,<id2>,<id3> -h -o "%i %j %T %M %R"'
$SSH 'sacct -j <id> -X -o JobID,JobName%30,State,Elapsed,ExitCode'
$G storage cat gs://cmu-gpucloud-jjyeung/orchard_live_logs/<name>/job_<id>.out | tail -n 20
```
In the live log: `[parity] {...}` a few minutes after start (with `"pass": true`, `"episodes": 4`, `"thresholds": {"move_agreement": 0.92, ...}`), then `[progress] episodes done: w0=<n>`, then `GCS_UPLOAD_DONE`. A line `[trace] episode <id> ended by an all-black frame ...` marks a blank-ended episode (expected to be rare; the job continues).

## 5. Failures: what to do
- **Parity failure** (`PARITY_CHECK_FAILED (fail-closed)` in the log; `w0_parity_check.json` under the job prefix or `failed_logs_j<id>/`): with the move-agreement bar at 0.92, healthy jobs measured 0.962-0.987 and the frame defect the check exists to catch measured 0.829 at 29.9 dB (healthy 44 dB). A failure now means a real defect in the evaluator's input path or the bundle (or a PSNR / stop-logit / remaining-distance / pose failure, whose bars are unchanged). **Stop: do not resubmit any position; report the parity record (frames, move agreement, PSNR, failed criteria).**
- **Preempted, node failure, time limit, infrastructure error, or a renderer abort** (`renderer is broken`, `at episode reset`): resubmit that position **once**, with the same command (`go.sh <name> submit`; it allows a name twice) or with its other-partition twin (then the twin's prefix holds that position's result). A second failure of the same position: stop and report. `go.sh` refuses a third submission of a name.
- A failed job leaves `failed_logs_j<id>/` under its prefix; a successful rerun writes the result files over the same prefix.

## 6. Download the results (when all three positions show `COMPLETED`)
```
bash stage/nav_v5_trace/fetch_results.sh nav5t_t300_p0_gen nav5t_t300_p1_gen nav5t_t300_p2_gen
```
(Name whichever twin completed for each position.) It copies `episodes.jsonl`, `summary.json`, `eval_meta.json`, `w0_parity_check.json` and `EVAL_COMPLETE` to `logs/nav_v5_trace/results/<name>/`, and the step-1250 reference for positions 56-83 (job 178633, another lane's, `.../diag_N0_v4_final_caldev_trace/diag_N0_v4_step1250_trainpipe_caldev_trace_t3/`) to `logs/nav_v5_trace/ref/t3/` when its `EVAL_COMPLETE` exists; otherwise it says so.

## 7. Read-out and verdict
```
$PY -I -B stage/nav_v5_trace/readout_v5t.py \
  --trace logs/nav_v5_trace/results/nav5t_t300_p0_gen logs/nav_v5_trace/results/nav5t_t300_p1_gen logs/nav_v5_trace/results/nav5t_t300_p2_gen \
  --json logs/nav_v5_trace/readout_t300.json | tee logs/nav_v5_trace/readout_t300.txt
```
It prints each job's parity record and blank-ended count, each criterion of `logs/nav_v5/pass_criteria.txt` with its value and PASS / FAIL, the `verdict:` line (PASS = all six criteria on the 84 episodes; FAIL = SR <= 5/84 or AUROC < 0.70; otherwise neither), the no-model walk-8.76 m rule on the same trajectories, the blank-ended episodes, and the paired comparison against step 1250 (wins, losses, ties, paired bootstrap 95% interval of the success difference, 10,000 resamples, seed 0). The reference is positions 0-55 plus 56-83 when `logs/nav_v5_trace/ref/t3/episodes.jsonl` (or `logs/nav_explore/results/x1250_all84/episodes_union.jsonl`) exists; otherwise it prints `REFERENCE INCOMPLETE: ... paired on the 56 episodes available`. Rerun the read-out once the reference lands.

The verdict is the `verdict:` line, with the paired line beside it (the criteria set no bar on the paired comparison).
