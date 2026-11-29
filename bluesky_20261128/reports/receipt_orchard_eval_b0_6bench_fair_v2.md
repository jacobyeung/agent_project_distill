# Receipt: Orchard B0 (`Qwen3.5-9B`) zero-tool eval, 5 official benchmarks + `dev_twins` (fair v2)

**Verdict:** the job completed cleanly with full coverage (8,865/8,865), but the run does **not** deliver a fair baseline. In half the generations the model ignores the "Do not explain" instruction, writes a reasoning paragraph and hits `max_new_tokens=128` (`truncated_count=4449`). That leaves 30% unparsed (`parse_none_count=2655`, almost all MCQ), and the numeric fallback parser scores stray numbers from the cut-off prose. The official scores below are depressed by this format failure, not only by model skill.

## 1. Job
- `JOB 177354` (`a15_b0_fair2`, `advanced`), submitted once at 2026-11-29T20:05:17Z on node `orchard-community-1`. It ended `COMPLETED 0:0`, with all steps `COMPLETED 0:0`.
- Elapsed `01:42:22` (20:05:44Z to 21:48:06Z), against a 3-hour limit.
- `MaxRSS` (batch step) is 109,276,344 KiB = **104.2 GiB of 512 GiB** (20%).
- The code tar is `spatial_v2_code_s3_v11.tar.zst`, sha256 `7ce652a9f1d006f07e008f6009d50b147036d741c351298168f6cb66af655f32`, verified on the node.
- Preempt jobs 174491 and 174492 were untouched, Stage-2 was not launched, and there were no retries.

## 2. Model and guards (`merged_receipt.json`)
- `model_source=hf_baseline`, `hf_model_id=Qwen/Qwen3.5-9B`, `hf_revision=c202236235762e1c871ad0ccb60c8ee5ba337b9a`.
- `hf_baseline_config_sha256=d0883072e01861ed0b2d47be3c16c36a8e81c224c7ffaa310c6558fb3f932b05`.
- `model_identity_sha256=017d6fcd99c21be1711b2e8a2136e2d9def97fd935553ec346660f7977ed7aa4`.
- Generation settings:
  - `hf_format_instruction=true`, `max_new_tokens=128`, `think_mode=nothink`.
  - Greedy decoding (`do_sample=false`, `num_beams=1`), `bf16`.
  - 16 images at 320×320 per item, processor `ImageOnlyVLProcessor[Qwen2VLImageProcessor]`.
- `runtime_guard=true` in every shard receipt.
- `tool_calls=0`, `tool_markers_found=0`, `external_tool_calls_at_inference=false`.
- `toolchain_calls_count=974`. All 974 are compiler-toolchain calls by `gcc`, `ldconfig` and `ptxas`, not model tools.
- `parse_none_count=2655`, `truncated_count=4449`, `truncation_unknown_count=0`.
- `full_item_set_sha256=721c88bf144c70be1a60548afb116793451b033ab046f497546cf2eebc9dfca0`.

## 3. Coverage and official scores
Every set has `n_eval == n_raw` and zero lineage exclusions. Total: 8,865 items.

| Benchmark | n | Official % | Micro % | Truncated | Unparsed |
|---|---:|---:|---:|---:|---:|
| vsi5130 | 5,130 | 25.50 | 31.36 | 2,601 | 1,631 |
| revsi999 | 999 | 14.77 | 22.71 | 664 | 252 |
| vsti450 | 450 | 45.58 | 45.58 | 195 | 127 |
| dsi | 1,000 | 35.18 | 32.60 | 225 | 215 |
| egoexo4d_2ab | 205 | 6.40 | 6.44 | 158 | 133 |
| dev_twins | 1,081 | 22.02 | 21.54 | 606 | 297 |

- **`dev_twins` split** (mean item score, from `is_ordinary_non_twin`): ordinary 501 items at 16.17%, twin 580 items at 26.19%.
- **Per-category tables** for all 6 sets are in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/b0_eval6_fair_v2/merged_tables.md`.
- **Low categories:**
  - vsi5130 `rel_direction_hard` 1.34% and `rel_direction_medium` 2.38%.
  - revsi999 `rel_direction_*` 0 to 6.7%.
  - egoexo4d_2ab `2A-4`, `2B-2` and `2B-3` all at 0%.
  - dev_twins `motion_yaw_reversed` 0%.

## 4. Format failure diagnosis (from `merged_preds.jsonl`)
- **How truncated outputs begin:** almost all open with prose, e.g. "Based on the provided…" (2,327), "Based on the visual…" (1,158), "Based on the sequence…" (245), "Based on the spatial…" (170).
- **Where the instruction sits:** `eval_7bench_qa.py:979-980` appends `HF_FORMAT_INSTRUCTION` after the question, and `enable_thinking=False` is set. Qwen3.5-9B in non-thinking mode still explains on about 50% of items.
- **MCQ:** truncation means no answer. 1,621 of 1,643 truncated vsi5130 MCQ items are unparsed. revsi999 MCQ has 249 of 271 unparsed and egoexo4d_2ab MCQ 133 of 152.
- **Numeric:** truncated items are still "parsed", because the fallback grabs a stray number from the explanation (e.g. "2." from a list marker). They score about 15% (vsi5130 numeric: 951 truncated-parsed items at 15.0%), against 56.2% on that benchmark's non-truncated numeric items.
- **Diagnostic only:** non-truncated items score much higher, e.g. vsi5130 MCQ 60.1% and numeric 56.2%, and revsi999 numeric 49.9%. These subsets are self-selected (the model answers concisely when confident), so they are not a corrected B0 score.
- **Implication:** these official numbers measure "B0 plus a 128-token cap the model overruns". Printing them as a fair B0 invites a reviewer's unfair-baseline objection. Candidate fixes each need a new run, and per the brief I made no code edits and ran nothing further:
  - A larger `max_new_tokens` plus a last-`<answer>` or final-answer parse.
  - A system-turn instruction.
  - An assistant-prefill of `<answer>`.

## 5. Throughput
- **Hardware:** 4 GPUs. Slurm reports untyped `gres/gpu=4`, so the H100 type comes from the brief and is not independently verified. dtype is `bf16` as configured.
- **Shard inference times:** 5,853 s, 5,913 s, 5,787 s and 5,665 s.
- **Aggregate:** 8,865 / 5,913 s = **1.50 items/s** on 4 GPUs, i.e. **0.38 items/s per GPU**.
- **Per-item latency:** p50 **3,520 ms**, p95 **4,059 ms**. Truncated 128-token generations dominate both numbers.

## 6. Artifacts
- **GCS** (`gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/b0_qwen35_9b_eval6_fair_v2/`):

  | Object | Bytes |
  |---|---:|
  | `merged_receipt.json` | 12,627 |
  | `merged_tables.md` | 3,045 |
  | `eval7_receipts_b0_qwen35_9b_eval6_fair_v2.tar` | 13,721,600 |

  The tar's local sha256 is `862168d0ba7a16ba114543f42a62ab88c7ec4acf861e2c094a24db1396c1185e`. It holds 4 shard receipts, the preds, `merged_preds.jsonl`, and the shard and merge logs.
- **Local copies:** `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/b0_eval6_fair_v2/`. The tar is under `receipts_tar/` and extracted to `receipts_tar/ex/`.
- **Submit record:** `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/b0_eval6_fair_v2_submit.txt`.
- **Watch log:** `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/b0_eval6_fair_v2/watch.log`.
