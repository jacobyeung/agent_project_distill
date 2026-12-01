# After the Stage-3 export: verify v1.2b, then run the gate's evaluations

Run from Trinity (trinity-2-18) in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Stage-3 job 178629 (`s3_v12b_cov`, 1,000 steps) writes to `gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v12b_cov/`, with live logs under `gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v12b_cov/`. The export is expected at about 18:30 ET. Its parent is Stage-2 `s2_v12_lm` (`4311adb481b5d8b7a870ac8a79cd708b638565901e537c7fe4ff79234cf5c17e`).

**Rules.**
- Each check (the R0-dev evaluation, geometry, slot) gets at most two attempts per checkpoint. A second attempt is allowed only when the first is missing or INVALID. A valid PASS or FAIL stands (addendum A3.2). `submit_gate_v2_1.sh` numbers attempts per weights sha and refuses a third.
- A completed R0-dev evaluation is never repeated (design 261). R0-dev is read once, on this Stage-3 output only. Nobody opens the predictions by hand: only `gate_verdict_v2_1.sh` reads them.
- No evaluation benchmark is run until the verdict is outcome 1 (SEAL).

## 0. Wait for the job to leave the queue
`logs/s3_v12b_cov_watch_status.txt` ends with `WATCH_EXIT … sacct_state=COMPLETED exit=0:0`. Any other state: stop and report. Do not evaluate.

## 1. Verify the Stage-3 bundle (small files only; no weight download)
```
bash stage/s3_v12b_launch/accept_bundle.sh s3 178629 s3_v12b_cov gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v12b_cov \
  gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v12b_cov 1000 7289 4311adb481b5d8b7a870ac8a79cd708b638565901e537c7fe4ff79234cf5c17e
```
It copies the receipts to `logs/s3_v12b_cov/` and must end with `ACCEPT_PASS`. It checks:
- `sacct` COMPLETED 0:0;
- 1,000 steps in `train_log.jsonl`, with every logged number finite;
- `weights_sha256` agrees across `consolidated_bundle/manifest.json`, `dtype_manifest.json`, the `.sha256` sidecar, `cold_reload_receipt.json` and `run_summary.json` (`export`, `manifest`);
- the GCS object size equals the launcher's `Verified GCS upload (N bytes, sha256=…)` line, and that sha equals the weights sha;
- the completion line;
- 72/72 FP32 GDN tensors in the manifest and the cold reload, and no `da3_metric` tensor;
- cold reload `ok=true` with `state_digest_match_live=true`;
- the `[Stage-3 Load]` parent sha equals `4311adb481b5d8b7a870ac8a79cd708b638565901e537c7fe4ff79234cf5c17e`, and `parent_optimizer_steps=1000`;
- `base_vision_sha256_match=true` with 0 trainable base-vision parameters at the end;
- the T1 data line: qa 7,289, 0 rejected, replay fraction 0.25.

Any FAIL: stop and report. Do not evaluate.

Then set the candidate's identity once (`<W>` is the `weights_sha256=` line the check printed):
```
W=<64-hex weights_sha256 from step 1>; S8=${W:0:8}
URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v12b_cov/consolidated_bundle
```

## 2. Check the `general` queue before every submission
`general_qos` allows one running job and five submitted jobs per user (`sacctmgr`: MaxJobsPU 1, MaxSubmitPU 5).
```
timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'squeue -u jjyeung -h -p general -o "%i|%j|%T|%r"' 
```
Submit only when the number of lines plus the jobs about to be submitted is at most 5. A rejected submission still uses up a gate attempt, because `submit_gate_v2_1.sh` reserves the attempt before `sbatch` runs.

At 13:40 ET the partition was full: 5 of 5 submitted. One job was running (`178549 a15_nav5_collect_s0`) and two were pending (`178565`, `178599`). Two were held (`178265`, `178266` `a15_lb_parity_*`). This morning's R0-dev dry run got `sbatch: error: QOSMaxSubmitJobPerUserLimit` from `--test-only`. If the partition is still full at export, the orchestrator frees submit slots (it owns the held jobs) or rules on a partition. This lane changes no other job.

All three jobs run one at a time on `general` (one running job per user): R0-dev (limit 2 h), geometry (30 min) and slot (90 min).

## 3. R0-dev evaluation of the candidate (built as this morning's reference arm `v11_9d0dbf45`)
```
bash stage/s3_v12b_launch/make_r0dev_v12b.sh "$URI" "$W"
#  -> stage/s3_v12b_launch/r0dev_v12b_${S8}_{dry,submit}.sh; differs from stage/r0dev_eval/l3/v11_9d0dbf45_*.sh only in
#     RUN_ID, GCS_BUNDLE_URI, EXPECTED_BUNDLE_SHA256, GCS_OUT_URI, GCS_LIVE_LOG_URI, the job name (a15_r0_v12b) and comments
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
$G storage ls "gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201/v12b_${S8}/**"   # must say "matched no objects"
timeout 120 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < stage/s3_v12b_launch/r0dev_v12b_${S8}_dry.sh \
  > stage/s3_v12b_launch/r0dev_v12b_${S8}_dry.out 2>&1; grep DRYRUN_CHECK stage/s3_v12b_launch/r0dev_v12b_${S8}_dry.out
#  must print "DRYRUN_CHECK PASS v12b_<sha8>", and the "== test-only" line must not show a QOS error
timeout 120 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < stage/s3_v12b_launch/r0dev_v12b_${S8}_submit.sh \
  > stage/s3_v12b_launch/r0dev_v12b_${S8}_submit.out 2>&1; grep -E '^[0-9]+$|a15_r0_v12b' stage/s3_v12b_launch/r0dev_v12b_${S8}_submit.out
```
- Settings, the same as the reference arms: code tar `spatial_v2_code_s3_v11_r0dev.tar.zst` (`b78cf62f…`), `BENCHMARKS=r0_dev`, `MAX_NEW_TOKENS=32`, `NUM_SHARDS=1`, `general`/`general_qos`, 1 GPU, 16 CPU, 256G, 02:00:00, `--no-requeue`. The job verifies the bundle against `EXPECTED_BUNDLE_SHA256` and fails closed.
- Output goes to `gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201/v12b_${S8}/`, with the live log under `…/eval_r0dev_20261201/live_logs/v12b_${S8}/`.
- Done when the output prefix holds exactly one `eval7_receipts_*.tar`. Look at names only: `$G storage ls gs://…/v12b_${S8}/`.
- The stand-in dry run with v1.1 (`9d0dbf45`) passed: `stage/s3_v12b_launch/r0dev_standin_9d0dbf45_dry.out`. Nothing was submitted.

## 4. Gate geometry and slot jobs (v2.1)
```
bash stage/gate_v2/run_gate_jobs_v2_1.sh v12b_${S8} "$URI" "$W" general
```
It runs `geom`, then `slot`. For each, it runs a self-checking dry run, reserves the attempt, submits and waits 20 s. It then starts `watchdog_v2_1.sh` if that is not already running. Status files are `logs/gate_v2/watch_<jobid>_status.txt`, and outputs go to `gs://…/gate_v2/v12b_${S8}/{geom_v2_1,slot}/`.
- **`general` is accepted.** The script passes its 4th argument to `dryrun_check_v2_1.sh` and `submit_gate_v2_1.sh`, which map `general` to `general_qos` and refuse anything other than `preempt` or `general`.
- **Two jobs at once are fine.** They queue under MaxJobsPU 1. They need two free submit slots (section 2). If only one slot is free, submit them one at a time: `… general geom`, then later `… general slot`.
- **The dry-run check fails on any new job id that appears in `squeue -u jjyeung` during the dry run**, whatever its name. Another lane's submission at that moment makes it print `DRYRUN_CHECK_FAIL`, and `run_gate_jobs_v2_1.sh` stops before reserving anything. Repeating the command is safe, because a dry run uses no attempt.
- **Re-runs.** A missing or INVALID geometry or slot result is re-run once: `bash stage/gate_v2/run_gate_jobs_v2_1.sh v12b_${S8}_r2 "$URI" "$W" general geom` (or `slot`). A valid FAIL is never re-run.

## 5. Verdict (CPU on Trinity, about 1 minute, after R0-dev, geometry and slot have all finished)
```
bash stage/gate_v2/gate_verdict_v2_1.sh v12b_${S8} "$W" gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201/v12b_${S8}
#   -> logs/gate_v2/verdict_v2_1_v12b_${S8}/<UTC>/verdict.md : T4(iii) (A1), T4(iv), T3 (+A4.6), T4(i), T4(ii) (A2), flag, OUTCOME (A3)
```
The verdict script takes geometry and slot attempts from the reservation ledger for this sha. It needs the B0 (`b0_prefill32`) and v1.1 R0-dev predictions already on GCS. Outcome 1 seals v1.2b. Outcome 2 or 3 means "do not seal", and v1.1 stays the reference. PENDING or INVALID blocks the seal (A3.2).
