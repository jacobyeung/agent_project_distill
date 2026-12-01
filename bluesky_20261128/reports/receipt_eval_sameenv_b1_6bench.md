# Receipt: eval_sameenv_b1_6bench (B1 m544 in the rebuilt e_sv env, six benchmarks, 1 GPU on `general`)

Status (2026-11-30 18:51 ET): **job 178017 PENDING (QOSMaxJobsPerUserLimit) behind B0 job 178011; watchdog pid 1683502 running, good PENDING lines at 18:45:37 and 18:50:39 ET.** [V] = verified by command output; [I] = inferred.

## Banked target (job 177412)
- [V] Banked receipt: `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/b1_m544_eval6_v1/merged_receipt.json`. The local copy `logs/b1_m544_eval6/merged_receipt.json` has the same GCS MD5 (`nZsBc0l7Icr8i6UrMU4uxg==`).
- [V] Banked `model_identity_sha256` = `8f8d059a42e526f53ea656163fc799e7c6d71f6de92bb297e537b3afb84b3ea2` (also `bundle.hf_baseline_identity_sha256`, the `_header` of `merged_preds.jsonl`, and the shard-log summary line). Recomputing it from the receipt's own file hashes and shard sizes gives the same value.
- [V] Banked per-question predictions: `logs/b1_m544_eval6/receipts_tar/out/merged_preds.jsonl` (8,865 rows plus a header; qid, pred_text, parsed, score, truncated, latency_ms). They come from `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/b1_m544_eval6_v1/eval7_receipts_b1_m544_eval6_v1.tar`; the local tar has the same GCS MD5 (`IUTs58MVVDmyFuDCigvWsw==`). The tar also holds the four banked shard logs.
- [V] Banked scores (official): vsi5130 63.57, revsi999 44.93, vsti450 51.33, dsi 41.80, egoexo4d_2ab 26.93, dev_twins 29.54.

## What the identity hash proves
- [V] `describe_hf_baseline` (eval_7bench_qa.py:895-940) hashes the sha256 of each identity file present (config, index, processor and tokenizer files, chat template) plus each **shard's name and byte size**. It does not hash shard contents. Equal identity therefore proves the same config, tokenizer, index and shard sizes. It does not prove identical weights.
- [V] The byte-level proof comes from the staging step. It sha256-hashes every shard and the index in the staged tar, then checks them against the pinned artifact chain `1d6eeb28` (artifact.json) -> `211ae87b` (full_weights.json) -> 5 shards + index.
- [I] Whether the banked m.tar shards had exactly these bytes cannot be proven; m.tar is gone (receipt_n1_v4_m544_from_gcs.md §2). The per-question comparison below is the behavioral check: if the weights match, most pred_text should be identical, as for B0 (97% on vsti450, 88% on revsi999).
- [V] Predicted identity for this run: the GCS index sha `0b9c2646…` equals the banked index hash, and the 5 shard sizes in the staged tar equal the banked `weight_shards`. All 8 config/tokenizer files in the Qwen3.5-9B snapshot `c2022362…` on Orchard hash to the banked values (config `d0883072`, tokenizer `5f9e4d49`, chat_template `a4aee8af`, and the rest). There is no generation_config.json, and the banked run had none either. The identity should therefore come out as `8f8d059a…` [I until observed].

## Settings, each checked against the banked receipt
| Setting | This job | Banked 177412 | Check |
|---|---|---|---|
| weights | m544 export, staged in the job from `gs://cmu-gpucloud-jjyeung/q8/8865619b/469ddece_mstop.tar.part0{0..3}-of-04`, member `m544/full_weights` | `m.tar` member `ap/8865619b/runs/469ddece/m544/full_weights` | [V] same index sha and shard sizes; [V] staging pins every shard sha |
| HF_BASELINE_CONFIG_DIR | Qwen3.5-9B snapshot `c202236235762e1c871ad0ccb60c8ee5ba337b9a` | same (brief) | [V] identity-file hashes equal |
| HF_MODEL_ID | `B1/m544_spatial_sft` | same | [V] receipt `hf_model_id` |
| HF_THINK_MODE | nothink | nothink | [V] `hf_generation.think_mode` |
| HF_PROCESSOR | image_only | `ImageOnlyVLProcessor[Qwen2VLImageProcessor]` | [V] |
| HF_FORMAT_INSTRUCTION | 1 | true, same text | [V] |
| HF_PREFILL_ANSWER | 0 (explicit) | none (the banked code had no prefill option) | [V] the code tar diff below |
| MAX_NEW_TOKENS | 256 | 256 | [V] |
| decode | greedy, num_beams 1, bf16 (launcher defaults) | do_sample false, num_beams 1, bf16 | [V] |
| views / image | 16 at 320x320 (launcher defaults) | images_per_item 16, image_hw 320x320 | [V] |
| benchmarks / manifests | all six, default manifest URIs | same six; dev_twins manifest sha `5d3fca33` | [V] dev_twins sha re-checked; the others are sha-checked in the job against their sidecars |
| NUM_SHARDS | 1 (one GPU) | 4 | difference: items run one at a time, so sharding changes only the order |
| EXPECTED_HF_BASELINE_ID | `8f8d059a…` (added) | unset | fail-closed guard: each shard and the merge refuse a different identity; generation is unchanged |
| runtime | rebuilt e_sv (torch 2.6.0+cu124, transformers 5.3.0) | torch 2.6.0+cu124, transformers 5.3.0 | the environment change under test |

**Code tar.** [V] The current default code tar has sha `159e269e…` (GCS generation 1795993199534817, created 2026-11-29T22:59:59Z), the same tar B0 jobs 177964 and 178011 run.
- [I, strong] Banked 177412 started at 21:57Z on 11-29 and used `8a0e72fd…`. That object is now `.prev_m11` (copied aside at 22:07Z), and the B1 brief names `8a0e72fd`.
- [V] Diff between `8a0e72fd` and `159e269e`, launcher and eval_7bench_qa.py:
  - Free-form decoding is unchanged. Without prefill, `model.generate` gets the same `do_sample=False, num_beams=1, max_new_tokens` and the same decode.
  - Telemetry changed: a generation that ends on EOS exactly at the cap now counts as not truncated.
  - The answer-tag parser changed.
- [V] Parser check (`logs/eval_sameenv_b1_6bench/parser_check_all.py`, `rescore_with_parser.py`):
  - The old and new `_answer_segment` differ on 51 of the 8,865 banked B1 outputs, all in dev_twins (unclosed `<answer>left` and the like).
  - Re-scoring all 1,081 banked dev_twins answers with the new scorer changes **0 scores** (29.54 official stays 29.54).
  - The other five benchmarks have no segment differences.
  - Any score change in this run therefore comes from raw model output.

## The previous lane's lead
[V] Every setting it named is correct, with one exception: its "deciding check" is weaker than stated (identity does not hash weights; see above). Additions:
- `EXPECTED_HF_BASELINE_ID`
- an explicit `HF_PREFILL_ANSWER=0`
- an explicit empty `GCS_EXTRA_CODE_TAR`
- clearing inherited variables (below)

## Exact command
[V] Scripts are in `logs/eval_sameenv_b1_6bench/`:
- `env_b1.sh`: the clearing loop plus the exports.
- `dry.sh` / `dry.out`: env listing, staging-gate test, dry run, test-only.
- `submit.sh` / `submit.out`.

Each script embeds the helper `stage/n1_v4_m544_from_gcs/orchard_submit_gcs_m544.sh` byte-identically (sha256 `688d689b40680e26d5a6c4396819f2485b29e880e19dd02de7420b098e06cf41`, re-checked on the extracted heredoc) and runs through `timeout 120 ssh orchard 'bash -s' < submit.sh`:
```
for v in $(compgen -v | grep -E '^(M544_|HF_|GCS_|EXPECTED_|EVAL_|ARM$|CODE_|WORK_ROOT$|STAGE_ROOT$|E_SV$|PYTHON_BIN$|PYTHONPATH$|DA3_|TOKENIZER_PATH$|NUM_|DTYPE$|INPUT_BUILDER$|MAX_NEW_TOKENS$|BENCHMARKS$|SHARD_STAGGER_S$|MIN_FREE_TMP_GIB$|SKIP_TMP_SPACE_CHECK$|RUN_ID$|ORCH_|SBATCH_EXTRA$)'); do unset "$v"; done
export RUN_ID=b1_sameenv_6bench_20261130 ARM=N1 \
  M544_GCS_PREFIX=gs://cmu-gpucloud-jjyeung/q8/8865619b/469ddece_mstop.tar M544_STAGE_DIR=/tmp/m544_b1 \
  HF_BASELINE_TAR=/tmp/m544_b1/mstop.tar HF_BASELINE_TAR_SUBDIR=m544/full_weights \
  HF_BASELINE_CONFIG_DIR=/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a \
  HF_MODEL_ID=B1/m544_spatial_sft EXPECTED_HF_BASELINE_ID=8f8d059a42e526f53ea656163fc799e7c6d71f6de92bb297e537b3afb84b3ea2 \
  HF_THINK_MODE=nothink HF_PROCESSOR=image_only HF_FORMAT_INSTRUCTION=1 HF_PREFILL_ANSWER=0 MAX_NEW_TOKENS=256 NUM_SHARDS=1 \
  BENCHMARKS=vsi5130,revsi999,vsti450,dsi,egoexo4d_2ab,dev_twins GCS_EXTRA_CODE_TAR= \
  GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/b1_6bench \
  GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/live_logs/b1_6bench \
  SBATCH_EXTRA="-J a15_b1_sameenv6 -A mt01 -p general -q general_qos --gpus-per-node=1 -c 16 --mem=128G --time=08:00:00 --no-requeue"
bash -s eval_qa <<'HELPER_EOF'   # orchard_submit_gcs_m544.sh, 688d689b…
```
- [V] Dry run:
  - The environment lists exactly the variables above. The only `M544_*` variables are `M544_GCS_PREFIX` and `M544_STAGE_DIR`, so every staging pin takes its hardcoded default.
  - `STAGING_GATE=ON` (prefix set; no positional args; `ARM=N1`).
  - The payload contains `m544_stage_from_gcs "$@"` just before `trap - EXIT; exec`.
  - sbatch flags: `-p general -q general_qos --gpus-per-node=1 -c 16 --mem=128G --time=08:00:00 --no-requeue` (last flag wins over the helper defaults).
  - `--test-only` was accepted.
- [V] After submit:
  - `scontrol`: `Partition=general QOS=general_qos TimeLimit=08:00:00 TRES=cpu=16,mem=128G,node=1,billing=49,gres/gpu=1 Requeue=0 Account=mt01`.
  - The stored batch script (`batch_script_178017.sh`) decodes to a payload byte-identical to the helper's (`payload_178017.sh`, sha `54e5137f…`), invoked with no positional arguments.
- [V] `general_qos` allows one job and one GPU per user (`MaxJobsPU=1`, `gres/gpu=1`) and the partition maximum is 12 h. Job 178017 waits with `QOSMaxJobsPerUserLimit` and starts when 178011 ends.
- [V] The output prefix `…/eval_env_parity_20261130/b1_6bench/` was empty before submit.

## Hostile-audit findings (audit_n1_v4_m544_wrapper_astra.md) against this exact eval_qa job
1. **Environment overrides the trust root.** Cannot bite. Every `M544_*` (and every launcher-read variable) is unset in the remote shell before the exports, and the dry run shows none left. `--export=ALL` carries only that cleaned environment. Member shas are compared against the pinned `{sha, filename}` list (helper line 238), so each digest is tied to its file name there, not only by grep.
2. **An empty prefix fails open.** Cannot bite. The prefix is set explicitly and the gate tested ON. Even with staging skipped, `/tmp/m544_b1/mstop.tar` cannot exist in the job's private /tmp, so the eval launcher stops with `FATAL: HF_BASELINE_TAR not a file` (launcher:198).
3. **Stale files in reused directories.** Cannot bite. The eval launcher refuses existing `hf_baseline_tar`/`hf_baseline/m544_spatial_sft` dirs (launcher:351). `WORK_ROOT` is the default job-private `/tmp/a15_s3_eval7_178017` (inherited WORK_ROOT cleared). Only the index and `model-*.safetensors` move from the tar (heads.pt is never extracted). Metadata copies from a fixed 11-name allowlist. Loading follows the verified index.
4. **The tar can change between check and use.** Not plausible here. The tar sits in job-private /tmp, which only this job writes, and the window is minutes. Residual [I]: no shard rehash after extraction; `EXPECTED_HF_BASELINE_ID` re-checks index, config and sizes only.
5. **The code digest is not pinned in the job.** Residual, the same as for B0 178011. The current code tar is `159e269e`, generation 1795993199534817. `GCS_EXTRA_CODE_TAR` is empty and `CODE_ROOT` is set by the payload. It bites only if someone replaces the code tar and its sidecar before the job starts; the post-run check below detects that.
6. **The brief can stop a healthy run at step 250.** train_nav only; not applicable.
7. **ARM=N1 makes other jobs stage.** Intended here: eval_qa with no positional args stages, which is the point.
8. **Disk and transport.** Cannot corrupt the result.
   - Space margins: [V] Orchard compute /tmp is a 5.9 TB md volume with 65 GB used (banked log, community-1). Staging needs 271 GiB free, and the launcher then needs 300 GiB.
   - A short or sparse stream is caught by the on-disk MD5 and member sha256 checks.
   - A hung download has no deadline. It could hold the GPU until the 8 h limit; the watchdog flags it after 20 min without tar growth.
9. **Tool compatibility.** [V] The login node runs Ubuntu 24.04 with coreutils 9.4 and GNU tar 1.35. [I] Compute nodes run the same image. A missing flag would stop the job, not change the model.

## Runtime estimate [I]
- B0 178011 runs at 1.89 s/q with ETA ~22:30 ET, so B1 should start ~22:35 ET (03:35Z).
- Banked B1 ran at 0.57 s/q per GPU (shard0: 2,217 items in 1,268 s; p50 latency 256 ms; free-form answers are a few tokens).
- On one GPU, 8,865 questions at 0.6-0.8 s/q take 90-120 min. Staging adds 10-20 min (21.6 GB download, MD5 and sha256 passes, 18.8 GB extract, ~4 min media).
- Expected run time is 1.7-2.3 h, finishing ~00:30-01:00 ET on 12-01. The 8 h limit leaves 3x or more margin.

## Watchdog
[V] `logs/eval_sameenv_b1_6bench/watchdog.sh`, started with `setsid nohup` on trinity-2-18, pid 1683502 (pid 1682960 was the first start; I stopped it to add the pending reason). Status file: `logs/eval_sameenv_b1_6bench_watch_status.txt`.
- Every 300 s it makes one `timeout 90 ssh orchard` call: squeue + sacct, plus, while RUNNING, one `srun --jobid=178017 --overlap` probe inside the job. The probe reports:
  - the staging receipt or the tar byte count
  - `M544_STAGE_REFUSED`/FATAL lines from the job's stdout and stderr via /proc
  - completed questions (`Setting pad_token_id` count in shard0.log)
  - once the shard has launched, the model identity recomputed with the exact `describe_hf_baseline` algorithm [V on a fixture: equal to the eval code's own result]
- Lines it writes:
  - one `IDENTITY` line: observed hash, EQUALS or DIFFERS from banked
  - `WATCH_EXIT` when the job ends in any state (it then reads merged_receipt identity and live-log staging lines from GCS), on an identity mismatch, on staging refused, when nothing progresses for 20 min while RUNNING, or when ssh fails twice in a row
- Before the first question, staging and launcher progress counts as progress; after it, only new questions count.
- It never cancels, resubmits or deletes.
- Polls are every 5 min, as the lane brief set. Dense 1-minute checks right after the start are not automated.

## Comparison after completion
```
B=/scratch/jjyeung/orch_home_distill/bluesky_20261128; L=$B/logs/eval_sameenv_b1_6bench; G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
ssh orchard 'sacct -j 178017 -X -P -o JobID,State,ExitCode,Elapsed,MaxRSS,NodeList,Start,End'
$G storage ls -L gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst | grep Generation   # must still be 1795993199534817
mkdir -p $L/new_receipts
$G storage cp gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/b1_6bench/merged_receipt.json \
  gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/b1_6bench/merged_tables.md \
  gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/b1_6bench/eval7_receipts_b1_sameenv_6bench_20261130.tar $L/new_receipts/
$G storage cp gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/live_logs/b1_6bench/job_178017.out $L/new_receipts/   # holds M544_STAGE_OK + member sha256s
mkdir -p $L/new_receipts/ex && tar -xf $L/new_receipts/eval7_receipts_b1_sameenv_6bench_20261130.tar -C $L/new_receipts/ex
grep -A12 M544_STAGE_OK $L/new_receipts/job_178017.out
$PY -I -B $L/compare6.py $B/logs/b1_m544_eval6/receipts_tar/out/merged_preds.jsonl $L/new_receipts/ex/out/merged_preds.jsonl \
  $B/logs/b1_m544_eval6/merged_receipt.json $L/new_receipts/ex/out/merged_receipt.json
```
`compare6.py` prints whether identity, item-set hash and hf_generation match; per benchmark it prints banked, new, change, the higher of the two (the bar the new model must beat), identical pred_text, score differences, and truncated/unparsed counts. [V] Self-test: banked against banked gives 0 differences.
