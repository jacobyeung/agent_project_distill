# Receipt: eval_sameenv_b0_rest4 (B0 re-run in the rebuilt environment, four remaining benchmarks)

Status (2026-11-30): Orchard job 178011 COMPLETED, exit 0:0, elapsed 04:00:02 (sacct). Same settings as `reports/receipt_eval_env_parity_b0_qa.md`; official score = per-category macro average (equals the Macro column).

## Job facts
- Coverage: 7,416 of 7,416 questions present (vsi5130 5,130; dsi 1,000; egoexo4d_2ab 205; dev_twins 1,081); `n_items` 7416 in the merged receipt.
- Zero tool calls: tool_calls 0, tool_markers_found 0, toolchain_calls_count 0. hf_stop_strings fallback_count 0.
- Truncation: 8 of 7,416 (0.108%), all in vsi5130 (0.156%); banked job had 7 of 8,865. No truncation in the other three.
- Unparsed answers: 205 (dev_twins 163, vsi5130 40, dsi 2, egoexo4d_2ab 0). Parsed count in each benchmark equals what the comparison script reports below.
- Files: `logs/eval_sameenv_b0_rest/results/` (receipts tar, `merged_receipt.json`, `merged_tables.md`, unpacked in `tar_x/`); comparison script `logs/eval_sameenv_b0_rest/compare_rest4.py`, output `results/compare_out.txt`. GCS source: `gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/b0_rest4/`.

## Banked reproduction
The scorer (per-category macro of `score`) applied to the banked `merged_preds.jsonl` gives vsi5130 51.05, dsi 44.10, egoexo4d_2ab 25.46, dev_twins 26.73: exact match to the banked values.

## Four new benchmarks (banked 177423 vs rebuilt 178011)
Identical = same `pred_text` string. Flips use the per-question `correct` flag.

| Benchmark | n | Banked | Rebuilt | Diff | Identical answer text | correct->wrong | wrong->correct |
|---|---:|---:|---:|---:|---:|---:|---:|
| vsi5130 | 5130 | 51.05 | 50.89 | -0.16 | 4664 | 56 | 60 |
| dsi | 1000 | 44.10 | 43.88 | -0.22 | 931 | 8 | 5 |
| egoexo4d_2ab | 205 | 25.46 | 25.59 | +0.13 | 191 | 1 | 2 |
| dev_twins | 1081 | 26.73 | 26.97 | +0.24 | 934 | 13 | 11 |

## All six benchmarks (the bar for the new model)
vsti450 and revsi999 come from `reports/receipt_eval_env_parity_b0_qa.md`.

| Benchmark | Banked | Rebuilt | Higher of the two |
|---|---:|---:|---:|
| vsi5130 | 51.05 | 50.89 | 51.05 |
| dsi | 44.10 | 43.88 | 44.10 |
| egoexo4d_2ab | 25.46 | 25.59 | 25.59 |
| dev_twins | 26.73 | 26.97 | 26.97 |
| vsti450 | 58.20 | 58.29 | 58.29 |
| revsi999 | 44.59 | 44.25 | 44.59 |

No difference exceeds 0.5 points (largest: dsi -0.22 among the four new benchmarks; revsi999 -0.34 overall).
