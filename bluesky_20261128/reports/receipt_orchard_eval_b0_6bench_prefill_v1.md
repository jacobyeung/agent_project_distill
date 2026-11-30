# Receipt: Orchard B0 (`Qwen3.5-9B`) zero-tool eval with `<answer>` prefill, 5 official benchmarks + `dev_twins`

**Verdict:** the job completed cleanly with full coverage (8,865/8,865). Prefill removes the format failure: truncation drops from 4,449 to 7 items (0.08%), and unparsed answers drop from 2,655 to 209. These official scores are a fair direct-answer B0 at 32 tokens, with one exception. `dev_twins` `motion_yaw_*` scores 0% because of a scorer label-synonym gap (see Section 4), not because of the model.

## 1. Job
- `JOB 177423` (`a15_b0_prefill`, `advanced`, `adv_4gpu_qos`), submitted once at 2026-11-29T22:25:44Z after a clean `ORCH_SUBMIT_DRY_RUN=1`. It ran on node `orchard-community-1` and ended **`COMPLETED 0:0`**; the `batch` and `extern` steps are both `COMPLETED 0:0`.
- Elapsed **`01:11:07`** (22:26:49Z to 23:37:56Z), against a 2-hour limit.
- `MaxRSS` (batch step) is 91,197,792 KiB = **87.0 GiB of 512 GiB** (17%).
- The code tar is `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst` (the `eval_qa` default, 422,778 B). Its sha256 `ab9ea54bde49b587aa69fc320dfbe0cdf74353adaaaa8cc80641fa4318d765ad` was verified on the node (`[orch_submit] verified code`).
- Preempt jobs 174491 and 174492 were untouched. Stage-2 was not launched. There were no retries, and nothing was written to Orchard `/project` or `/home`.
- **Steps from another session.** Steps `.0` to `.3` are read-only `srun --overlap --jobid=177423` probes (`ls`, `tail`, `nvidia-smi`, `ps`) that another session issued between 23:17Z and 23:28Z; this lane did not issue them. Step `.1` was still attached at job end, so Slurm recorded it as `CANCELLED 0:15`. Step `.2` ended `FAILED 1:0` within the same second it started. Neither touched the eval.

## 2. Model and guards (`merged_receipt.json`)
- `model_source=hf_baseline`, `hf_model_id=Qwen/Qwen3.5-9B`, `hf_revision=c202236235762e1c871ad0ccb60c8ee5ba337b9a`.
- `model_identity_sha256=017d6fcd99c21be1711b2e8a2136e2d9def97fd935553ec346660f7977ed7aa4` and `hf_baseline_config_sha256=d0883072…`, both identical to `JOB 177354`.
- **Generation:**
  - `hf_prefill_answer=true`, `hf_format_instruction=true`, `max_new_tokens=32`, `think_mode=nothink`.
  - Greedy decoding (`do_sample=false`, `num_beams=1`), `bf16`.
  - 16 images at 320×320 per item, processor `ImageOnlyVLProcessor[Qwen2VLImageProcessor]`.
- `runtime_guard=true` in every shard's `zero_tool` block.
- `tool_calls=0`, `tool_markers_found=0`, `external_tool_calls_at_inference=false`.
- `toolchain_calls_count=902`. These are `gcc`, `ldconfig` and `ptxas` compiler-toolchain calls, not model tools.
- **Output health:**
  - `parse_none_count=209`.
  - `truncated_count=7`, `non_truncated_count=8858`, `truncation_rate=0.00079`, `truncation_unknown_count=0`.
- **Generated length:** p50 6 tokens, p95 7 tokens, max 32.
- `full_item_set_sha256=721c88bf144c70be1a60548afb116793451b033ab046f497546cf2eebc9dfca0`, the same item set as `JOB 177354`.

## 3. Coverage, official scores, and comparison with `JOB 177354` (128 tokens, no prefill)
Every set has `n_eval == n_raw` and zero lineage exclusions. Total: 8,865 items.

| Benchmark | n | Official % (prefill) | Micro % | Official % (177354) | Δ | Truncated (177354 → now) | Unparsed (177354 → now) |
|---|---:|---:|---:|---:|---:|---:|---:|
| vsi5130 | 5,130 | **51.05** | 52.65 | 25.50 | +25.55 | 2,601 → 7 | 1,631 → 38 |
| revsi999 | 999 | **44.59** | 49.72 | 14.77 | +29.82 | 664 → 0 | 252 → 3 |
| vsti450 | 450 | **58.20** | 58.20 | 45.58 | +12.62 | 195 → 0 | 127 → 4 |
| dsi | 1,000 | **44.10** | 41.40 | 35.18 | +8.92 | 225 → 0 | 215 → 1 |
| egoexo4d_2ab | 205 | **25.46** | 25.66 | 6.40 | +19.06 | 158 → 0 | 133 → 0 |
| dev_twins | 1,081 | **26.73** | 26.82 | 22.02 | +4.71 | 606 → 0 | 297 → 163 |
| **Total** | 8,865 | | | | | 4,449 → 7 | 2,655 → 209 |

- **Prefill fixes the format failure.** The 7 remaining truncations are vsi5130 MCQ items where the model writes "None of the provided options are correct… However, if we must choose…" inside the tag.
- **Unparsed outside `dev_twins`:** 46 items, all MCQ "None of the above" refusals (vsi5130 `object_rel_distance` 32, `obj_appearance_order` 6, plus small counts elsewhere).
- **`dev_twins` split** (mean item score, from `is_ordinary_non_twin`):
  - Ordinary: 501 items at **18.14%** (16.17% in `JOB 177354`).
  - Twin: 580 items at **34.31%** (26.19% in `JOB 177354`).
- **Per-category tables** for all 6 sets are in `logs/b0_eval6_prefill_v1/merged_tables.md`. Notable categories:
  - vsi5130 `rel_direction_hard` rises from 1.34% to 43.97% and `rel_direction_medium` from 2.38% to 52.38%.
  - vsti450 `obj_obj_relative_pos_ud` reaches 96%.
  - egoexo4d_2ab `2B-1` is 10%.
  - dev_twins `camera_motion_*` is about 8%, and `relative_size_neighbor_guard(_swap)` is 77% / 84%.

## 4. Scorer finding: `dev_twins` `motion_yaw_forward` / `motion_yaw_reversed` score 0% (160 items)
- **Cause:**
  - The question reads "did the camera turn clockwise (right) or counterclockwise (left)?".
  - `label_set=["clockwise","counterclockwise"]` is scorer-only and never shown to the model (`eval_7bench_qa.py:521-522`).
  - The model answers `<answer>left</answer>` (156 items) or `<answer>right</answer>` (4 items). `parse_label` accepts only whole-word label-set matches, so all 160 items parse to `None` and score 0.
  - In `JOB 177354` the same categories scored 2.5% and 0%, because the cut-off prose was unparsed.
- **Diagnostic only** (my remap; I changed no code): remapping left→counterclockwise and right→clockwise gives 80/160 = **50.0%**, which is chance level on this balanced split (80/80). The model answers "left" almost always. That remap would move `dev_twins` official from 26.73% to 34.42%.
- **Implication:** the fix belongs in the scorer: accept the synonyms the question names in parentheses, or add `left`/`right` aliases. Any Spatial-V2 row that answers "left"/"right" on these categories hits the same 0%. This lane made no code edits.

## 5. Throughput (4 GPUs, `bf16`)
- **Hardware:** Slurm reports untyped `gres/gpu=4`, so the H100 type comes from the brief and is not independently verified.
- **Shard `elapsed_sec`:** 4,141 s, 3,998 s, 4,023 s and 4,023 s.
- **Aggregate:** 8,865 / 4,141 s = **2.14 items/s** on 4 GPUs (**0.54 items/s per GPU**), 1.43× faster than `JOB 177354` (5,913 s).
- **Per-item latency:** p50 **1,573 ms** and p95 **1,834 ms** (3,520 / 4,059 ms in `JOB 177354`).
- **Why the run took 71 minutes rather than the 15–25 minutes the brief estimated:** decoding is now about 6 tokens per item, so per-item time is dominated by the 16-image prefill (about 1.5 s per item).

## 6. Artifacts
- **GCS** (`gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/b0_qwen35_9b_eval6_prefill_v1/`, all verified by `storage ls -l`):

  | Object | Bytes |
  |---|---:|
  | `merged_receipt.json` | 13,223 |
  | `merged_tables.md` | 3,060 |
  | `eval7_receipts_b0_qwen35_9b_eval6_prefill_v1.tar` | 8,632,320 |

  The tar's local sha256 is `4b4c1abbaa284627baefcba993cb7b3e4a98c1172e64060d81445f4922d13100`. It holds 4 shard receipts, 4 shard preds, `merged_preds.jsonl`, and the shard and merge logs.
- **Local copies:** `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/b0_eval6_prefill_v1/`. The tar is under `receipts_tar/` and extracted to `receipts_tar/ex/`.
  - `manifest_view/dev_twins.jsonl` is a diagnostic copy, used only for the Section 4 remap.
  - `../b0_eval6_prefill_v1_codeview/` holds a code view of the v11 tar.
- **Submit record:** `logs/b0_eval6_prefill_v1_submit.txt`.
- **Poll log:** `logs/b0_eval6_prefill_v1_poll.log`.
- **Live logs:** `gs://cmu-gpucloud-jjyeung/orchard_live_logs/b0_qwen35_9b_eval6_prefill_v1/job_177423.{out,err}`.
