# Receipt: eval_env_parity_b0_qa (B0-direct in the rebuilt e_sv env, 1 GPU on `general`)

Status (2026-11-30 18:35 ET): **job 177964 COMPLETED (exit 0:0); not an exact reproduction; aggregate scores within 0.34 points; ruling below.** [V] = verified by command output; [I] = inferred.

## Settings matched to JOB 177423
Sources: `briefs/brief_orchard_eval_b0_6bench_prefill.md`, `reports/receipt_orchard_eval_b0_6bench_prefill_v1.md`, banked `logs/b0_eval6_prefill_v1/receipts_tar/ex/out/receipt_shard00of04.json`.
- [V] Same HF snapshot path (`Qwen/Qwen3.5-9B@c202236235762e1c871ad0ccb60c8ee5ba337b9a`), `HF_THINK_MODE=nothink`, `HF_PROCESSOR=image_only`, `HF_FORMAT_INSTRUCTION=1`, `HF_PREFILL_ANSWER=1`, `MAX_NEW_TOKENS=32`, bf16, greedy (`do_sample=false`, `num_beams=1`), 16 views at 320x320 (launcher defaults `NUM_VIEWS=16`, `HF_IMAGE_SIZE=320`), same manifests and media URIs (launcher defaults).
- [V] Differences: `NUM_SHARDS=1` (one GPU; items run one at a time, so sharding only changes order) and `BENCHMARKS=vsti450,revsi999`.
- [V] **Code tar differs.** 177423 used `spatial_v2_code_s3_v11.tar.zst` sha `ab9ea54b…`, which is now `….tar.zst.prev_audit3`. The default tar (sha `159e269e…`, uploaded 2026-11-29 22:59Z) is the one tonight's eval uses. It changes only `eval_7bench_qa.py` (answer-tag parser, truncation flag, receipt telemetry) and a test. Generation inputs and decode are unchanged. The helper cannot fetch the `.prev_audit3` object because its sidecar is named `.sha256.prev_audit3`, not `.prev_audit3.sha256`.
- [V] Parser neutrality: I applied the old and new `_answer_segment` to all 1,449 banked vsti450+revsi999 `pred_text` values: **0 differ**. Any score difference therefore comes from raw model output (`pred_text`), which the parser does not touch.
- [V] Per-question predictions are banked: `logs/b0_eval6_prefill_v1/receipts_tar/ex/out/merged_preds.jsonl` (qid, pred_text, parsed, score, truncated).

## Command (zero code edits; launcher unchanged, sbatch flags overridden through SBATCH_EXTRA, last flag wins)
Env file `logs/eval_env_parity_b0_qa/env_submit.sh`; full script `logs/eval_env_parity_b0_qa/submit.sh` (dry run, then submit, through piped `orchard_submit_gcs.sh eval_qa`):
```
RUN_ID=b0_envparity_vsti450_revsi999_20261130 HF_BASELINE_DIR=<snapshot above> HF_THINK_MODE=nothink HF_PROCESSOR=image_only
HF_FORMAT_INSTRUCTION=1 HF_PREFILL_ANSWER=1 MAX_NEW_TOKENS=32 NUM_SHARDS=1 BENCHMARKS=vsti450,revsi999
GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/b0_vsti450_revsi999
GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/live_logs/b0_vsti450_revsi999
SBATCH_EXTRA="-J a15_b0_parity -A mt01 -p general -q general_qos --gpus-per-node=1 -c 16 --mem=128G --time=01:30:00 --no-requeue"
```
- [V] The dry run printed the overrides after the helper defaults. `sbatch --test-only` accepted the request (general/general_qos, 1 GPU). `scontrol` after submit: `Partition=general QOS=general_qos TRES=cpu=16,mem=128G,node=1,gres/gpu=1`.
- [V] JOB 177964 was submitted 2026-11-30T22:25:27Z (`logs/eval_env_parity_b0_qa_submit.txt`). The test-only start estimate was 2026-12-01T02:57Z (21:57 ET). Expected runtime is ~45 min (1,449 items at ~1.6 s, plus ~3-5 min staging) [I], so a result is expected around 03:45Z (22:45 ET), before the midnight-ET eval [I].
- I ran vsti450 and revsi999 in one job: each queue wait is ~4.5 h, so a second job would land after midnight ET. Within a shard, items run in benchmark order, so revsi999 runs before vsti450. Outputs upload only after a clean merge.

## Rebuilt e_sv packages (from `/project/community/jjyeung/45e92888780e/envs/e_sv.freeze.txt` plus importlib) [V]
av 12.3.0; decord not installed; pillow 12.3.0; opencv-python-headless 4.11.0.86 (opencv-python not installed); numpy 1.26.4; torch 2.6.0+cu124; torchvision 0.21.0+cu124; transformers 5.3.0; tokenizers 0.22.2; qwen-vl-utils not installed; safetensors 0.8.0; accelerate 1.5.2; huggingface-hub 1.33.0; imageio 2.38.0; triton 3.2.0; timm 1.0.30; einops 0.8.2.
The banked 177423 receipt records only torch 2.6.0+cu124 and transformers 5.3.0, and both match. The banked env's av, pillow, numpy, opencv and tokenizers versions are unknown (freeze lost).

## Comparison
Sources: `logs/eval_env_parity_b0_qa/compare_out.txt` (compare.py, banked `logs/b0_eval6_prefill_v1/receipts_tar/ex/out/merged_preds.jsonl` against new `logs/eval_env_parity_b0_qa/new_receipts/ex/out/merged_preds.jsonl`), `gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/b0_vsti450_revsi999/merged_tables.md`, and `sacct -j 177964`.

**Run.** [V] Job 177964 ran on orchard-community-4 from 17:27:33 to 18:26:10 ET: 58 min 37 s for 1,449 questions on one H100, 2.43 s per question wall-clock including staging. Mean per-question generation latency was 2.09 s (revsi999) and 2.14 s (vsti450), against 1.61 s and 1.69 s in banked job 177423. [I] The node was shared with our Stage-2 training job 177941, which may explain the slower generation; latency does not affect answers. All 1,449 questions were answered; 0 truncated; unparsed answers 4 (vsti450) and 3 (revsi999), the same counts as banked.

**Scores.** [V]

| Benchmark | Banked 177423 (official / micro) | Rebuilt env 177964 (official / micro) | Change (official) |
|---|---:|---:|---:|
| vsti450 | 58.20 / 58.20 | 58.29 / 58.29 | +0.09 |
| revsi999 | 44.59 / 49.72 | 44.25 / 49.70 | -0.34 |

**Disagreements by question type.** [V]
- vsti450 (350 multiple choice, 100 numeric): answer text identical on 436 of 450; score differs on 9.
  - Numeric: 7 answers changed value; 6 changed score. 2 shifts are within 10% (1.5 to 1.6; 2.0 to 2.1); 5 exceed 25% (for example 1.6 to 1.0, 2.4 to 1.5). Net change: -0.6 question-points.
  - Multiple choice: 7 answers changed text. 2 are format-only with the same parsed letter (`Far` to `A`; newline to space around `B`). 5 flipped letter: 2 wrong to right, 1 right to wrong, 2 wrong to wrong. Net change: +1.0 question-points.
- revsi999 (728 numeric, 271 multiple choice): answer text identical on 881 of 999; score differs on 88.
  - Numeric: 111 answers changed value; 84 changed score. Size of the relative shift: 21 within 5% (for example 118 to 119, 180 to 181), 37 within 5-10% (for example 1.5 to 1.6), 37 within 10-25%, 16 above 25% (for example 60 to 100, 1 to 30). Most are one or two steps on a rounded scale (2.4 against 2.6, 1.4 against 1.6). Net change: -0.2 question-points (micro 49.72 to 49.70).
  - Multiple choice: 7 answers changed text. 1 is format-only (same letter). 6 flipped letter: 2 wrong to right, 2 right to wrong, 2 wrong to wrong. Net change: 0.
  - The official revsi999 score averages over 13 categories, so the same small numeric shifts move it by -0.34 while micro moves by -0.02.

**Interpretation.** [V] The answer parser is not the cause: the old and new parser agree on all 1,449 banked answers (see above), so every difference comes from raw model output. [I] The pattern (adjacent numeric values, a few multiple-choice flips, no systematic direction) looks like floating-point drift in bf16 greedy decoding. This run cannot separate environment drift (rebuilt package versions) from ordinary GPU nondeterminism (different kernel choices, batch shapes or node). A repeat of job 177964 with identical settings in the rebuilt environment would separate them: if the repeat reproduces 177964 exactly, the differences come from the environment; if it differs from 177964 by a similar amount, they are ordinary run-to-run nondeterminism.

**Ruling (orchestrator, 2026-11-30).** B0-direct is re-run in the rebuilt environment on the four remaining benchmarks (vsi5130, dsi, egoexo4d_2ab, dev_twins; job 178011, `logs/eval_sameenv_b0_rest_submit.txt`). On each benchmark, the new model must beat the HIGHER of the banked and the rebuilt-environment baseline reading to count as a win there.
