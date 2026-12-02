# Receipt: question-answering diagnostic evaluations held on `advanced` and the F1 merge job (lane spatial_v2_v11/qa_eval_pack_advanced, 2026-12-02)

The status file is `logs/qa_eval_pack/status.txt`, and every event below has a line in it. Times are ET.

## 1. F1 merge job: 179085, `preempt`, CPU only

- **Script.** The job runs `stage/diag_v12b_b1p/merge/merge_job_submit.sh` unchanged (sha256 `45a13a50…`, matching `MANIFEST.txt`; `merge_lm.py` `5ac3ab70…`, `merge_payload.sh` `02ec6637…`).
- **Checks before submission.** The re-run dry check printed `DRYRUN_CHECK PASS diag_lmmerge`. `squeue` showed no merge job of ours. All four output prefixes were empty: `…/diag_v12b_b1p_merge_{interp_05,add_05}/`, `…/diag_v12b_b1p/lm_delta_report/` and the live-log prefix.
- **Submission.** The job was submitted once at 04:06 with `MODE=submit bash -s < merge_job_submit.sh`. Flags: `sbatch --parsable --job-name=a15_diag_lmmerge --partition=preempt --qos=preempt_qos --account=mt01 --nodes=1 --ntasks=1 --cpus-per-task=16 --mem=128G --time=04:00:00 --no-requeue --export=ALL --wrap <payload>`. Submit output is in `logs/qa_eval_pack/merge_submit.out`.
- **Progress.** The job started at once on orchard-community-2, which had 5881 GiB free in `/tmp`. Its log shows all four inputs verified against their pins (v1.2b, B1′ export, B0 and the S2 parent). By 04:15 it had mapped 427 LM tensors with 0 problems and was writing the delta report.
- **Outputs.** The weight-delta report goes to `gs://cmu-gpucloud-jjyeung/spatial_v2/diag_v12b_b1p/lm_delta_report/lm_delta_report.{md,json}`, and `merge_follow.sh` copies it to `logs/qa_eval_pack/` once the job is done. The merged bundles go to `gs://cmu-gpucloud-jjyeung/spatial_v2/diag_v12b_b1p_merge_{interp_05,add_05}/consolidated_bundle`. Their weights sha256 values appear in the `MERGE_DONE` status line, read from the job's `DIAGMERGE_UPLOADED` lines. The live log is `gs://cmu-gpucloud-jjyeung/orchard_live_logs/diag_v12b_b1p/merge/job_179085.log`.

## 2. Evaluation jobs: held, 1 GPU, `advanced`

`stage/qa_eval_pack/make_adv.sh` builds each script. It first rebuilds the diagnosis lane's `general` script from the same reference with the same sed rules and requires the result to be byte-identical to `stage/diag_v12b_b1p/evals/r0dev_<arm>_{dry,submit}.sh`; it passed for both arms. It then changes only four things:
- `SBATCH_EXTRA` becomes `-J a15_r0_diag_adv -A mt01 -p advanced -q adv_4gpu_qos --gpus-per-node=1 -c 16 --mem=256G --time=02:00:00 --no-requeue --hold`;
- the test-only line and the `squeue` grep match the new name and partition;
- the arm token gains `_adv`, which gives new `RUN_ID`, output and live-log prefixes.

GPU, CPU, memory and time requests equal the `general` version's. 16 CPUs and 256G are at most a quarter of a node's 208 CPUs and 1.8 TB. `--gpus-per-node=1` is kept because it overrides the helper's built-in `--gpus-per-node=4`; it is equivalent to `--gres=gpu:1`. The protocol is v1.2b's own: `BENCHMARKS=r0_dev`, `NUM_SHARDS=1`, `MAX_NEW_TOKENS=32`, greedy decoding, the trained prompt and the same code tar `spatial_v2_code_s3_v11_r0dev.tar.zst`. The launcher inside that tar is byte-identical to `stage/r0dev_eval/code/spatial_v2/orchard_eval_qa_launch.sh` (`63816f0f…`). Each arm passed a self-checking dry run, printing `DRYRUN_CHECK PASS`, an `advanced`/`--hold` sbatch line and a test-only line showing "to start at". Each was then submitted once and verified `PENDING JobHeldUser`.

| arm | job | weights sha256 | scripts | output prefix |
|---|---|---|---|---|
| s2parent | **179092** | `4311adb4…` (`gs://…/s2_v12_lm/consolidated_bundle`) | `stage/qa_eval_pack/r0dev_diag_s2v12lm_4311adb4_adv_{dry,submit}.sh` | `gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261202/diag_s2v12lm_4311adb4_adv/` |
| b0shell | **179093** | `75a3ed66…` (`gs://…/lb_shell_b0_s2step0/consolidated_bundle`) | `stage/qa_eval_pack/r0dev_diag_shellb0_75a3ed66_adv_{dry,submit}.sh` | `gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261202/diag_shellb0_75a3ed66_adv/` |
| merge_interp05 | **179113** | `037070de9adaea63e7c5e4cf3b314e8e61ad868eed8845961f75156c8781d739` (`gs://…/diag_v12b_b1p_merge_interp_05/consolidated_bundle`) | `stage/qa_eval_pack/r0dev_diag_merge_interp_05_037070de_adv_{dry,submit}.sh` | `gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261202/diag_merge_interp_05_037070de_adv/` |
| merge_add05 | **179115** | `03005f92b4a5db49d68772880ebb5bce4c43a69235c916d58ca53739a2b1b6ba` (`gs://…/diag_v12b_b1p_merge_add_05/consolidated_bundle`) | `stage/qa_eval_pack/r0dev_diag_merge_add_05_03005f92_adv_{dry,submit}.sh` | `gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261202/diag_merge_add_05_03005f92_adv/` |

**Merge result.** Job 179085 finished `COMPLETED 0:0` in 22 min, and `MERGE_DONE` was written at 04:30. Both merged bundles are 43,281,614,608 bytes and passed the bundle check: 2262 tensors, header identical to v1.2b's, GatedDeltaNet FP32 count 72. Both arms then passed `SELFCHECK_PASS`. They were submitted held at 04:32 and 04:36, with 8 and 9 of our `advanced` jobs counted before each submission, and both were verified `PENDING JobHeldUser`. The weight-delta report is at `logs/qa_eval_pack/lm_delta_report.{md,json}`. Across the whole LM, the cosine between v1.2b's and B1′'s weight deltas is 0.197, and 96% of v1.2b's squared delta is orthogonal to B1′'s. The S2 parent's delta has cosine 0.757 with v1.2b's.

Exact sbatch line, as the dry run prints it. Later flags override earlier ones, and the helper's built-in 4-GPU defaults come first:
`sbatch --parsable --job-name=a15_s3_eval7 --partition=advanced --qos=adv_4gpu_qos --nodes=1 --ntasks=1 --mem=512G --gpus-per-node=4 --cpus-per-task=32 --time=12:00:00 --output=/tmp/a15_s3_eval7_%j.out --error=/tmp/a15_s3_eval7_%j.err --export=ALL -J a15_r0_diag_adv -A mt01 -p advanced -q adv_4gpu_qos --gpus-per-node=1 -c 16 --mem=256G --time=02:00:00 --no-requeue --hold --wrap <3586-byte wrap>`.

Count of our `advanced` jobs: 7 before s2parent and 8 before b0shell, so 9 now. The two merged arms would make 11. `submit_arm` refuses any submission once the count exceeds 10.

**Merged bundles, before submission.** `stage/qa_eval_pack/bundle_check.py` gives each merged bundle a metadata-only form of the evaluator's `verify_sealed_bundle`, with no weight download:
- `weights_file` is correct;
- the manifest `weights_sha256`, the sidecar and the job-log hash all agree;
- there are no `da3_metric` tensors and no teacher, external-tool or da3 flags;
- GatedDeltaNet FP32 count is 72;
- `tokenizer/` is present;
- the safetensors header (tensor names, dtypes, shapes) is identical to v1.2b's.

Tests: v1.2b passes; a wrong hash fails; the S2 parent fails against v1.2b, as it should, because its auxiliary heads differ. On the node, the launcher and `verify_sealed_bundle` recompute the full hash before any GPU work.

## 3. Staging analysis: four jobs on one node

- **No collisions.** Every staging path carries `${SLURM_JOB_ID}`:
  - the helper's `/tmp/orch_<jobid>` and `/tmp/orch_wrap_<jobid>.sh`;
  - the launcher's `WORK_ROOT=/tmp/a15_s3_eval7_<jobid>`, holding stage, cache, `TMPDIR`, HF, torch and triton caches, and output;
  - Slurm output `/tmp/a15_s3_eval7_<jobid>.{out,err}`.

  The submit scripts unset `WORK_ROOT`, and Slurm `job_container` gives each job a private `/tmp`. GCS output and live-log prefixes are distinct per arm.
- **GPU isolation.** Slurm constrains devices. A step inside the CPU-only merge job saw `/dev/nvidia0-7` but `nvidia-smi` printed "No devices found". Each 1-GPU job therefore sees only its own GPU, as index 0, and the launcher's `CUDA_VISIBLE_DEVICES=0` with `NUM_SHARDS=1` cannot land two jobs on one GPU.
- **Space.**
  - Per job: bundle 40.3 GiB, `r0_dev_frames.tar` 0.74 GiB plus about 0.74 GiB extracted, and code and DA3 tars of under 1 GiB. That is about 42 GiB per job, about 170 GiB for four.
  - The check: each job refuses to start below 300 GiB free on `/tmp`. Node `/tmp` is one 5.9 TB disk (`/dev/md127`), and `df` shows the shared disk.
  - Verdict: four jobs together stage less than one check demands. All four pass if the node has about 430 GiB free when they start, against 5.6–5.9 TB free on community-2 and the general nodes last night. Hence `RELEASE_ALL`, not `RELEASE_PAIRS`.
  - Remaining risk: a node filled by other users, as community-4 was last night at 99%. Each job then fails at once with `/tmp has only N GiB free`, before any GPU work, and the finisher writes `EVAL_FAILED`.
- **Fit.**
  - QOS `node=1` puts all our running `advanced` jobs on one node. Four jobs need 4 GPUs, 64 CPUs and 1 TB of RAM free on that node at once.
  - Community nodes are shared with other users; at 04:13 they had 24–160 idle CPUs. If only two fit, the other two wait as `Resources`. They do not fail.
  - They also wait as `QOSMaxGRESPerUser` while any 4-GPU job of ours runs (`179072`, `179078`).

## 4. Release command (not run by this lane)

The final line, written at 04:39, is `RELEASE_ALL timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release 179092 179093 179113 179115'`. It replaces the partial 04:16 line, which covered 179092 and 179093 only. Release only after the 4-GPU navigation jobs leave the slot.

## 5. Detached processes (all `setsid nohup`, on trinity-2-18)

| pid | script | status files | ends when |
|---|---|---|---|
| 3829957 | `stage/qa_eval_pack/watch.sh 179085` | `logs/qa_eval_pack/watch_status.txt`, `states.txt`, then `WATCH_EXIT` in `status.txt` | merge follower done and every eval job terminal (held is not terminal); 5 consecutive failed polls; or 36 h |
| 3831439 (ended 04:39 after its work) | `stage/qa_eval_pack/merge_follow.sh 179085` | `logs/qa_eval_pack/merge_follow_status.txt`; `MERGE_DONE`/`MERGE_FAILED`, `EVAL_SUBMITTED`, final `RELEASE_ALL` in `status.txt` | both merged arms are queued held or failed, then writes `merge_follow.done`; or 30 h |
| 3831440 | `stage/qa_eval_pack/finish.sh` | `logs/qa_eval_pack/finish_status.txt`; `EVAL_RESULT`/`EVAL_FAILED` in `status.txt`; tables in `logs/qa_eval_pack/readout/<arm>/` | `merge_follow.done` exists and every arm is read out or failed; or 36 h |

Only `watch.sh` polls Orchard, once a minute. `merge_follow.sh` opens SSH sessions only for its dry runs and submissions, so the lane holds at most 2 sessions.

The finisher's read-out works as follows:
1. Fetch `merged_receipt.json`, `merged_tables.md` and the receipt tar, and unpack the tar.
2. Check 2169 unique qids equal to v1.2b's, the receipt's `bundle_sha256`, `n_items`, `model_source=bundle` and zero tool calls.
3. Run `stage/b1prime/readout_b1p_r0dev.py` unchanged, once with refs v1.2b, B0 and v1.1 paired against v1.2b, and once with ref B1′ primary.
4. Write `EVAL_RESULT <arm> micro= macro= paired-vs-v1.2b= paired-vs-B1p-primary=`, reported as arm minus reference (macro, bootstrap 95% CI).

A rehearsal on B1′ secondary reproduced the 03:31 table: −1.22 [−3.25, +0.88] against v1.2b. A job that ends any other way gets `EVAL_FAILED <arm> <cause from live log>` and is never resubmitted.

## 6. Recipe

`stage/qa_eval_pack/RECIPE.md` (23 lines) covers flags, per-job requests, the staging-collision rule, the space rule, the count command (limit 12, submit only while 10 or fewer are ours) and the held-check.

## 7. Remaining steps by hand

1. Orchestrator: when the navigation jobs leave the `advanced` slot (about 07:10 ET), run the final `RELEASE_ALL` line from `logs/qa_eval_pack/status.txt`.
2. If `EVAL_FAILED … /tmp has only` appears, the node's disk was full. Rerunning means a new held copy with a new prefix, and that is the orchestrator's call.
3. Read `EVAL_RESULT` lines: s2parent answers whether Stage 2 already costs QA, b0shell whether the architecture alone costs QA, and merge_interp05 and merge_add05 whether F1 closes the −3.07 gap.
