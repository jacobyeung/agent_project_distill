# Results: eval_sameenv_b1_6bench (B1 m544, banked 177412 vs rebuilt environment 178017)

## Job facts
- Orchard job 178017: COMPLETED, exit 0:0, elapsed 01:41:57 (sacct, plus the watchdog's final line in `logs/eval_sameenv_b1_6bench_watch_status.txt`).
- Model identity in the merged receipt: `8f8d059a42e526f53ea656163fc799e7c6d71f6de92bb297e537b3afb84b3ea2`, equal to the banked run. Item-set hash equal (`721c88bf144c70be`); `hf_generation` equal (new-only keys: hf_prefill_answer, stop_strings).
- Coverage: 8,865 of 8,865 (vsi5130 5,130; revsi999 999; vsti450 450; dsi 1,000; egoexo4d_2ab 205; dev_twins 1,081); question sets identical to the banked file.
- Zero tool calls: tool_calls 0, tool_markers_found 0, toolchain_calls_count 0; stop-string fallback 0.
- Truncated: 11 of 8,865 (all dev_twins; banked also 11). Unparsed: 177 (all dev_twins; banked 178).
- Files: `logs/eval_sameenv_b1_6bench/results/` (tar, `merged_receipt.json`, `merged_tables.md`, unpacked in `tar_x/`). GCS source: `gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/b1_6bench/`. Scripts: `logs/eval_sameenv_b1_6bench/compare6.py` (run as in the launch receipt) and the per-question flip counts from a scratch script using the B0 scorer.

## Banked reproduction
Per-category macro of `score` on the banked `merged_preds.jsonl` gives 63.57 / 44.93 / 51.33 / 41.80 / 26.93 / 29.54: exact match on all six. Rebuilt scores equal the `Official %` column of the job's own `merged_tables.md` (63.50, 44.75, 52.16, 41.12, 26.76, 29.66).

## B1 table (banked 177412 vs rebuilt 178017)
Identical = same `pred_text`. Flips use the per-question `correct` flag.

| Benchmark | n | Banked | Rebuilt | Diff | Higher of the two | Identical answer text | correct->wrong | wrong->correct |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| vsi5130 | 5130 | 63.57 | 63.50 | -0.07 | 63.57 | 4674 | 37 | 30 |
| revsi999 | 999 | 44.93 | 44.75 | -0.18 | 44.93 | 857 | 5 | 3 |
| vsti450 | 450 | 51.33 | 52.16 | +0.82 | 52.16 | 416 | 3 | 8 |
| dsi | 1000 | 41.80 | 41.12 | -0.68 | 41.80 | 985 | 6 | 2 |
| egoexo4d_2ab | 205 | 26.93 | 26.76 | -0.17 | 26.93 | 186 | 1 | 0 |
| dev_twins | 1081 | 29.54 | 29.66 | +0.12 | 29.66 | 941 | 4 | 5 |

Two B1 differences exceed 0.5 points: vsti450 +0.82 and dsi -0.68. All others are within 0.2.

## Bars for both baselines (higher of banked and rebuilt)
B0 bars from `reports/receipt_eval_sameenv_b0_rest4.md`.

| Benchmark | B0 bar | B1 bar | Higher of the two bars |
|---|---:|---:|---:|
| vsi5130 | 51.05 | 63.57 | 63.57 |
| revsi999 | 44.59 | 44.93 | 44.93 |
| vsti450 | 58.29 | 52.16 | 58.29 |
| dsi | 44.10 | 41.80 | 44.10 |
| egoexo4d_2ab | 25.59 | 26.93 | 26.93 |
| dev_twins | 26.97 | 29.66 | 29.66 |
