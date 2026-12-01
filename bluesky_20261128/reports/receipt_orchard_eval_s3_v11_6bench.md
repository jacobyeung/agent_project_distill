# Receipt: orchard_eval_s3_v11_6bench (Spatial-V2 v1.1, zero tools, six benchmarks, Orchard job 178317)

Bundle `weights_sha256` `9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad`. Verified = read from the files named below; no ssh, no job commands, no answer re-graded by hand (scores are the `score`/`correct` fields written by the official scorer in each predictions file).

## Sources and commands
```
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh; U=gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/s3_v11_final_eval6
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128 && mkdir -p logs/s3_v11_final_eval6/tar_x
$G storage ls -l $U/            # 3 objects: receipts tar 7,833,600 B, merged_receipt.json, merged_tables.md
for f in eval7_receipts_s3_v11_final_eval6.tar merged_receipt.json merged_tables.md; do (cd logs/s3_v11_final_eval6 && $G storage cp $U/$f .); done
tar -xf logs/s3_v11_final_eval6/eval7_receipts_s3_v11_final_eval6.tar -C logs/s3_v11_final_eval6/tar_x
python3 -B logs/s3_v11_final_eval6/analyze.py        # writes logs/s3_v11_final_eval6/analysis_out.md (the tables below)
```
(`python3 -I` was not usable: numpy lives in the user site directory, which `-I` disables; the script reads only data files.) Scorer: per-category macro of per-question `score` x 100 for every benchmark (the method of `reports/receipt_eval_sameenv_b0_rest4.md` and `compare6.py`).
Prediction files: new `logs/s3_v11_final_eval6/tar_x/out/merged_preds.jsonl`; B0 banked `logs/b0_eval6_prefill_v1/receipts_tar/ex/out/merged_preds.jsonl`; B0 rebuilt `logs/eval_sameenv_b0_rest/results/tar_x/out/merged_preds.jsonl` (vsi5130, dsi, egoexo4d_2ab, dev_twins) plus `logs/eval_env_parity_b0_qa/new_receipts/ex/out/merged_preds.jsonl` (vsti450, revsi999); B1 banked `logs/b1_m544_eval6/receipts_tar/out/merged_preds.jsonl`; B1 rebuilt `logs/eval_sameenv_b1_6bench/results/tar_x/out/merged_preds.jsonl`. dev_twins pair metadata: `/scratch/jjyeung/stage3_eval_assets/dev_twins.jsonl` (sha `5d3fca33...`, equals the receipt's file sha).

Additional integrity facts (verified in `merged_receipt.json` / `receipt_shard00of01.json`): `builder_kwargs.num_views` 16; `zero_tool.runtime_guard` true; `bundle_generation.max_new_tokens` 32, greedy; `num_shards` 1; `n_items` 8865; `bundle.stage` stage3_qa_sft; `bundle.gated_deltanet_fp32` 72/72; `bundle.external_tool_calls_at_inference` false. All 435 truncated answers are multiple-choice rows that reached 32 new tokens; their stored `pred_text` is a single letter that parsed (so truncation here is a flag on token count, and the scored letter exists). Empty answers: 0 on every benchmark.

Notes on reading the tables. McNemar uses the `correct` flag (a thresholded version of `score`); on graded benchmarks (vsi5130, revsi999, vsti450, egoexo4d_2ab, dev_twins) the official score is a graded mean, so McNemar p and the score-difference CI can disagree (revsi999 vs `B1`: p 0.001 on flips but CI of the score difference includes 0). The bootstrap interval is the one used for labels. The B0 arm answered with an answer-tag prefill at 32 tokens, B1 free-form at 256 tokens, the new model with its own prompt at 32 tokens.

## 1. Integrity
- Rows in merged_preds: 8865 (expected 8865); header present: '{"_header": {"bundle_sha256": "9d0dbf456'
- Bundle sha256 (receipt) `9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad`; model_identity_sha256 `9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad`; equals sealed `9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad`: True
- zero_tool: {'tool_calls': 0, 'tool_markers_found': 0, 'toolchain_binaries': [], 'toolchain_calls_count': 0}; rows with tool_calls>0: 0; bundle.external_tool_calls_at_inference=False; bundle_generation {'decode': 'greedy', 'max_new_tokens': 32, 'temperature': 0.0, 'truncation_rule': 'finished_flag_else_n_new_ge_max_new_tokens'}
- full_item_set_sha256 `721c88bf144c70be` (equals B1 rebuilt item set `721c88bf144c70be`: True)
- Shard-receipt keys mentioning views/guard/generation: bundle_generation={"decode": "greedy", "max_new_tokens": 32, "temperature": 0.0, "truncation_rule": "finished_flag_else_n_new_ge_max_new_tokens"}; zero_tool={"runtime_guard": true, "tool_calls": 0, "tool_markers_found": 0, "toolchain_binaries": [], "toolchain_calls_count": 0}

| Benchmark | n (rows) | expected | empty answers | truncated | unparsed (parsed None) | receipt trunc | receipt parse_none |
|---|---:|---:|---:|---:|---:|---:|---:|
| vsi5130 | 5130 | 5130 | 0 | 311 | 0 | 311 | 0 |
| revsi999 | 999 | 999 | 0 | 73 | 0 | 73 | 0 |
| vsti450 | 450 | 450 | 0 | 48 | 0 | 48 | 0 |
| dsi | 1000 | 1000 | 0 | 3 | 0 | 3 | 0 |
| egoexo4d_2ab | 205 | 205 | 0 | 0 | 0 | 0 | 0 |
| dev_twins | 1081 | 1081 | 0 | 0 | 159 | 0 | 159 |

Raw answers (first 5 rows per benchmark in file order; `pred_text` repr, parsed, score):
- vsi5130:
  - `vsi5130:0` [object_counting] pred_text='5' parsed=5.0 score=0.6 truncated=False n_new_tokens=8
  - `vsi5130:1` [object_counting] pred_text='5' parsed=5.0 score=0.0 truncated=False n_new_tokens=8
  - `vsi5130:10` [object_counting] pred_text='5' parsed=5.0 score=0.0 truncated=False n_new_tokens=8
  - `vsi5130:100` [object_counting] pred_text='5' parsed=5.0 score=0.0 truncated=False n_new_tokens=8
  - `vsi5130:1000` [object_rel_direction_hard] pred_text='A' parsed='A' score=0.0 truncated=False n_new_tokens=7
- revsi999:
  - `revsi999:1` [object_counting_single] pred_text='1' parsed=1.0 score=0.1 truncated=False n_new_tokens=8
  - `revsi999:1002` [object_counting_multiple] pred_text='5' parsed=5.0 score=0.6 truncated=False n_new_tokens=8
  - `revsi999:1003` [object_counting_multiple] pred_text='5' parsed=5.0 score=0.6 truncated=False n_new_tokens=8
  - `revsi999:1009` [object_counting_multiple] pred_text='5' parsed=5.0 score=1.0 truncated=False n_new_tokens=8
  - `revsi999:1025` [object_counting_multiple] pred_text='6' parsed=6.0 score=1.0 truncated=False n_new_tokens=8
- vsti450:
  - `vsti450:0` [camera_obj_rel_dist_v2] pred_text='A' parsed='A' score=1.0 truncated=False n_new_tokens=7
  - `vsti450:1` [camera_obj_rel_dist_v2] pred_text='B. table' parsed='B' score=1.0 truncated=False n_new_tokens=9
  - `vsti450:117` [camera_obj_rel_dist_v2] pred_text='A' parsed='A' score=1.0 truncated=False n_new_tokens=28
  - `vsti450:121` [camera_obj_rel_dist_v2] pred_text='A' parsed='A' score=0.0 truncated=False n_new_tokens=28
  - `vsti450:1241` [camera_obj_abs_dist] pred_text='2.46' parsed=2.46 score=0.8 truncated=False n_new_tokens=11
- dsi:
  - `dsi:hflip__row_000014` [Obj:moving cam] pred_text='A' parsed='A' score=0.0 truncated=False n_new_tokens=7
  - `dsi:hflip__row_000020` [Obj:moving cam] pred_text='A' parsed='A' score=0.0 truncated=False n_new_tokens=7
  - `dsi:hflip__row_000022` [Obj:moving cam] pred_text='C' parsed='C' score=1.0 truncated=False n_new_tokens=7
  - `dsi:hflip__row_000027` [Obj:moving cam] pred_text='B' parsed='B' score=1.0 truncated=False n_new_tokens=7
  - `dsi:hflip__row_000040` [Obj:moving cam] pred_text='B' parsed='B' score=1.0 truncated=False n_new_tokens=7
- egoexo4d_2ab:
  - `egoexo4d_2ab:t2a_01ce2f684047` [2A-4] pred_text='C' parsed='C' score=0.0 truncated=False n_new_tokens=8
  - `egoexo4d_2ab:t2a_026e654f5a40` [2A-4] pred_text='C' parsed='C' score=0.0 truncated=False n_new_tokens=8
  - `egoexo4d_2ab:t2a_076d055d9ab9` [2A-3] pred_text='1.37' parsed=1.37 score=0.8 truncated=False n_new_tokens=11
  - `egoexo4d_2ab:t2a_0ad6b694283d` [2A-4] pred_text='C' parsed='C' score=0.0 truncated=False n_new_tokens=8
  - `egoexo4d_2ab:t2a_0c0d57171cb1` [2A-1] pred_text='A' parsed='A' score=0.0 truncated=False n_new_tokens=7
- dev_twins:
  - `dev_twins:e05_v2_00003_scannetpp_07ff1c45bb` [large_set_count_ge5] pred_text='6' parsed=6.0 score=0.1 truncated=False n_new_tokens=8
  - `dev_twins:e05_v2_00010_scannetpp_07ff1c45bb` [camera_motion_reversed] pred_text='4.06' parsed=4.06 score=0.0 truncated=False n_new_tokens=11
  - `dev_twins:e05_v2_00011_scannetpp_07ff1c45bb` [camera_motion_forward] pred_text='106.4' parsed=106.4 score=0.5 truncated=False n_new_tokens=12
  - `dev_twins:e05_v2_00015_scannetpp_07ff1c45bb` [small_object_size_lt30cm] pred_text='0.35' parsed=0.35 score=0.7 truncated=False n_new_tokens=11
  - `dev_twins:e05_v2_00019_scannetpp_07ff1c45bb` [small_object_size_lt30cm] pred_text='4.0' parsed=4.0 score=0.8 truncated=False n_new_tokens=10

## 2. Scores (official = per-category macro of per-question `score`)
| Benchmark | recomputed official | job merged_tables Official % | match (2 dp) | micro | per-question score values |
|---|---:|---:|:--:|---:|---|
| vsi5130 | 51.11 | 51.11 | True | 51.73 | graded (11 distinct) |
| revsi999 | 44.46 | 44.46 | True | 47.11 | graded (11 distinct) |
| vsti450 | 59.82 | 59.82 | True | 59.82 | graded (11 distinct) |
| dsi | 39.36 | 39.36 | True | 37.80 | binary (2 distinct) |
| egoexo4d_2ab | 30.06 | 30.06 | True | 29.71 | graded (10 distinct) |
| dev_twins | 53.59 | 53.59 | True | 54.88 | graded (11 distinct) |

## Baseline reproduction (official scorer on the baseline files)
| Arm | vsi5130 | revsi999 | vsti450 | dsi | egoexo4d_2ab | dev_twins | all 6 match |
|---|---:|---:|---:|---:|---:|---:|---:|
| B0 banked | 51.05 | 44.59 | 58.20 | 44.10 | 25.46 | 26.73 | True |
| B0 rebuilt | 50.89 | 44.25 | 58.29 | 43.88 | 25.59 | 26.97 | True |
| B1 banked | 63.57 | 44.93 | 51.33 | 41.80 | 26.93 | 29.54 | True |
| B1 rebuilt | 63.50 | 44.75 | 52.16 | 41.12 | 26.76 | 29.66 | True |
All 24 reproduced: **True**

## 3. Paired comparison (new model vs each baseline reading)
Flips use the per-question `correct` flag. McNemar: exact two-sided binomial on discordant pairs of `correct`. Bootstrap: 10,000 draws, seed 0 (fresh generator per cell), resampling questions, macro recomputed per draw; 95% percentile interval of the official-score difference. Per-question score: vsi5130 graded, revsi999 graded, vsti450 graded, dsi binary, egoexo4d_2ab graded, dev_twins graded.

| Benchmark | Baseline | n common (new n / base n) | new | base | diff | wrong->correct | correct->wrong | McNemar p | bootstrap 95% CI of diff | CI excludes 0 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|:--:|
| vsi5130 | B0 banked | 5130 (5130/5130) | 51.11 | 51.05 | +0.05 | 883 | 907 | 0.587 | [-1.75, +1.88] | False |
| vsi5130 | B0 rebuilt | 5130 (5130/5130) | 51.11 | 50.89 | +0.22 | 888 | 916 | 0.525 | [-1.59, +2.02] | False |
| vsi5130 | B1 banked | 5130 (5130/5130) | 51.11 | 63.57 | -12.46 | 684 | 1263 | 9.01e-40 | [-14.26, -10.67] | True |
| vsi5130 | B1 rebuilt | 5130 (5130/5130) | 51.11 | 63.50 | -12.39 | 682 | 1254 | 4.65e-39 | [-14.19, -10.60] | True |
| revsi999 | B0 banked | 999 (999/999) | 44.46 | 44.59 | -0.12 | 187 | 205 | 0.391 | [-6.38, +6.29] | False |
| revsi999 | B0 rebuilt | 999 (999/999) | 44.46 | 44.25 | +0.21 | 181 | 205 | 0.242 | [-6.03, +6.60] | False |
| revsi999 | B1 banked | 999 (999/999) | 44.46 | 44.93 | -0.47 | 177 | 244 | 0.00127 | [-5.94, +5.28] | False |
| revsi999 | B1 rebuilt | 999 (999/999) | 44.46 | 44.75 | -0.29 | 179 | 244 | 0.00183 | [-5.73, +5.47] | False |
| vsti450 | B0 banked | 450 (450/450) | 59.82 | 58.20 | +1.62 | 72 | 64 | 0.549 | [-3.02, +6.36] | False |
| vsti450 | B0 rebuilt | 450 (450/450) | 59.82 | 58.29 | +1.53 | 71 | 62 | 0.488 | [-3.11, +6.23] | False |
| vsti450 | B1 banked | 450 (450/450) | 59.82 | 51.33 | +8.49 | 103 | 62 | 0.00176 | [+3.60, +13.49] | True |
| vsti450 | B1 rebuilt | 450 (450/450) | 59.82 | 52.16 | +7.67 | 100 | 64 | 0.0061 | [+2.72, +12.62] | True |
| dsi | B0 banked | 1000 (1000/1000) | 39.36 | 44.10 | -4.74 | 104 | 140 | 0.0248 | [-9.06, -0.67] | True |
| dsi | B0 rebuilt | 1000 (1000/1000) | 39.36 | 43.88 | -4.52 | 107 | 140 | 0.0415 | [-8.84, -0.47] | True |
| dsi | B1 banked | 1000 (1000/1000) | 39.36 | 41.80 | -2.44 | 165 | 209 | 0.0261 | [-7.24, +2.19] | False |
| dsi | B1 rebuilt | 1000 (1000/1000) | 39.36 | 41.12 | -1.76 | 167 | 207 | 0.0436 | [-6.43, +2.78] | False |
| egoexo4d_2ab | B0 banked | 205 (205/205) | 30.06 | 25.46 | +4.60 | 48 | 40 | 0.456 | [-4.55, +13.65] | False |
| egoexo4d_2ab | B0 rebuilt | 205 (205/205) | 30.06 | 25.59 | +4.47 | 47 | 40 | 0.52 | [-4.59, +13.42] | False |
| egoexo4d_2ab | B1 banked | 205 (205/205) | 30.06 | 26.93 | +3.13 | 42 | 36 | 0.572 | [-5.21, +11.71] | False |
| egoexo4d_2ab | B1 rebuilt | 205 (205/205) | 30.06 | 26.76 | +3.30 | 42 | 35 | 0.494 | [-4.99, +11.82] | False |
| dev_twins | B0 banked | 1081 (1081/1081) | 53.59 | 26.73 | +26.86 | 372 | 65 | 2.35e-53 | [+23.99, +29.69] | True |
| dev_twins | B0 rebuilt | 1081 (1081/1081) | 53.59 | 26.97 | +26.62 | 373 | 64 | 4.09e-54 | [+23.74, +29.49] | True |
| dev_twins | B1 banked | 1081 (1081/1081) | 53.59 | 29.54 | +24.05 | 377 | 89 | 3.16e-43 | [+21.07, +27.09] | True |
| dev_twins | B1 rebuilt | 1081 (1081/1081) | 53.59 | 29.66 | +23.93 | 374 | 87 | 1.95e-43 | [+20.92, +26.95] | True |

## 4. Format confound
Counts over each arm's rows (truncated = `truncated` flag; unparsed = `parsed` is None).
| Benchmark | new trunc/unparsed | B0 banked trunc/unparsed | B0 rebuilt trunc/unparsed | B1 banked trunc/unparsed | B1 rebuilt trunc/unparsed |
|---|---:|---:|---:|---:|---:|
| vsi5130 | 311/0 | 7/38 | 8/40 | 0/1 | 0/0 |
| revsi999 | 73/0 | 0/3 | 0/3 | 0/0 | 0/0 |
| vsti450 | 48/0 | 0/4 | 0/4 | 0/0 | 0/0 |
| dsi | 3/0 | 0/1 | 0/2 | 0/0 | 0/0 |
| egoexo4d_2ab | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 |
| dev_twins | 0/159 | 0/163 | 0/163 | 11/178 | 11/177 |

Same comparison on questions parsed (`parsed` not None) in BOTH the new model and the baseline. Diff is the official macro on that subset; flips use `correct`; CI is the same paired bootstrap on the subset.

| Benchmark | Baseline | n subset | new | base | diff | wrong->correct | correct->wrong | McNemar p | CI | CI excl 0 | full-set diff / CI excl 0 | conclusion changes? |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|:--:|---|---|
| vsi5130 | B0 banked | 5092 | 51.23 | 51.37 | -0.13 | 867 | 907 | 0.354 | [-1.93, +1.67] | False | +0.05 / False | no |
| vsi5130 | B0 rebuilt | 5090 | 51.26 | 51.22 | +0.03 | 872 | 916 | 0.309 | [-1.79, +1.79] | False | +0.22 / False | no |
| vsi5130 | B1 banked | 5129 | 51.09 | 63.61 | -12.51 | 683 | 1263 | 6.32e-40 | [-14.30, -10.76] | True | -12.46 / True | no |
| vsi5130 | B1 rebuilt | 5130 | 51.11 | 63.50 | -12.39 | 682 | 1254 | 4.65e-39 | [-14.19, -10.60] | True | -12.39 / True | no |
| revsi999 | B0 banked | 996 | 44.43 | 44.71 | -0.28 | 185 | 205 | 0.336 | [-6.72, +6.16] | False | -0.12 / False | no |
| revsi999 | B0 rebuilt | 996 | 44.43 | 44.38 | +0.05 | 179 | 205 | 0.202 | [-6.32, +6.50] | False | +0.21 / False | no |
| revsi999 | B1 banked | 999 | 44.46 | 44.93 | -0.47 | 177 | 244 | 0.00127 | [-5.94, +5.28] | False | -0.47 / False | no |
| revsi999 | B1 rebuilt | 999 | 44.46 | 44.75 | -0.29 | 179 | 244 | 0.00183 | [-5.73, +5.47] | False | -0.29 / False | no |
| vsti450 | B0 banked | 446 | 60.28 | 58.81 | +1.47 | 71 | 64 | 0.606 | [-3.29, +6.20] | False | +1.62 / False | no |
| vsti450 | B0 rebuilt | 446 | 60.28 | 58.90 | +1.38 | 70 | 62 | 0.543 | [-3.37, +6.12] | False | +1.53 / False | no |
| vsti450 | B1 banked | 450 | 59.82 | 51.33 | +8.49 | 103 | 62 | 0.00176 | [+3.60, +13.49] | True | +8.49 / True | no |
| vsti450 | B1 rebuilt | 450 | 59.82 | 52.16 | +7.67 | 100 | 64 | 0.0061 | [+2.72, +12.62] | True | +7.67 / True | no |
| dsi | B0 banked | 999 | 39.37 | 44.12 | -4.74 | 104 | 140 | 0.0248 | [-8.85, -0.60] | True | -4.74 / True | no |
| dsi | B0 rebuilt | 998 | 39.39 | 43.92 | -4.53 | 107 | 140 | 0.0415 | [-8.68, -0.34] | True | -4.52 / True | no |
| dsi | B1 banked | 1000 | 39.36 | 41.80 | -2.44 | 165 | 209 | 0.0261 | [-7.24, +2.19] | False | -2.44 / False | no |
| dsi | B1 rebuilt | 1000 | 39.36 | 41.12 | -1.76 | 167 | 207 | 0.0436 | [-6.43, +2.78] | False | -1.76 / False | no |
| egoexo4d_2ab | B0 banked | 205 | 30.06 | 25.46 | +4.60 | 48 | 40 | 0.456 | [-4.55, +13.65] | False | +4.60 / False | no |
| egoexo4d_2ab | B0 rebuilt | 205 | 30.06 | 25.59 | +4.47 | 47 | 40 | 0.52 | [-4.59, +13.42] | False | +4.47 / False | no |
| egoexo4d_2ab | B1 banked | 205 | 30.06 | 26.93 | +3.13 | 42 | 36 | 0.572 | [-5.21, +11.71] | False | +3.13 / False | no |
| egoexo4d_2ab | B1 rebuilt | 205 | 30.06 | 26.76 | +3.30 | 42 | 35 | 0.494 | [-4.99, +11.82] | False | +3.30 / False | no |
| dev_twins | B0 banked | 918 | 63.21 | 31.85 | +31.37 | 368 | 65 | 1.98e-52 | [+27.94, +34.80] | True | +26.86 / True | no |
| dev_twins | B0 rebuilt | 918 | 63.21 | 32.13 | +31.08 | 369 | 64 | 3.47e-53 | [+27.64, +34.48] | True | +26.62 / True | no |
| dev_twins | B1 banked | 828 | 66.00 | 32.43 | +33.57 | 294 | 46 | 2.22e-45 | [+24.91, +36.31] | True | +24.05 / True | no |
| dev_twins | B1 rebuilt | 829 | 65.89 | 32.56 | +33.33 | 291 | 44 | 8.33e-46 | [+24.71, +36.13] | True | +23.93 / True | no |

## 5. Verdict table
Bars recomputed as max of the two readings: B0 [51.05, 44.59, 58.29, 44.1, 25.59, 26.97], B1 [63.57, 44.93, 52.16, 41.8, 26.93, 29.66]; equal to the brief's bars: True
Label rule: WIN if margin over the bar > 1.0 and the paired CI vs BOTH readings excludes 0 (in the winning direction); LOSS if margin < -1.0 and both CIs exclude 0 (losing direction); else TIE.

| Benchmark | new | B0 bar | margin | label vs B0 | B1 bar | margin | label vs B1 |
|---|---:|---:|---:|---|---:|---:|---|
| vsi5130 | 51.11 | 51.05 | +0.06 | TIE | 63.57 | -12.46 | LOSS |
| revsi999 | 44.46 | 44.59 | -0.13 | TIE | 44.93 | -0.47 | TIE |
| vsti450 | 59.82 | 58.29 | +1.53 | TIE | 52.16 | +7.66 | WIN |
| dsi | 39.36 | 44.10 | -4.74 | LOSS | 41.80 | -2.44 | TIE |
| egoexo4d_2ab | 30.06 | 25.59 | +4.47 | TIE | 26.93 | +3.13 | TIE |
| dev_twins | 53.59 | 26.97 | +26.62 | WIN | 29.66 | +23.93 | WIN |

- Benchmarks where the new model is a LOSS against B0: **1** (['dsi'])
- Benchmarks where the new model is a WIN against both baselines: **1** (['dev_twins'])
- Labels recomputed on the parsed-in-both subsets (same margins to the bars, subset CIs): vsi5130: TIE/LOSS; revsi999: TIE/TIE; vsti450: TIE/WIN; dsi: LOSS/TIE; egoexo4d_2ab: TIE/TIE; dev_twins: WIN/WIN (B0/B1)

## 6. dev_twins detail (development set)
Definitions follow `stage/new_x/spatial_v2/eval_g3_gate.py` `gate_dev_twins`: ordinary = mean of `score` over `is_ordinary_non_twin` rows (501 rows); twin-pair accuracy = mean `correct` over the rows that belong to the 258 complete twin pairs (from `twin_pair_id`/`twin_role` in `/scratch/jjyeung/stage3_eval_assets/dev_twins.jsonl`); both-twins-correct = share of pairs with both members `correct`. Twin types: {'chiral_180': 92, 'rel_size_swap': 86, 'motion_yaw_reversal': 80}

| Arm | ordinary acc % | twin-pair acc % | both-twins-correct % | both by type % |
|---|---:|---:|---:|---|
| NEW | 49.24 | 61.82 | 58.14 | chiral_180 71.7 (n=92), motion_yaw_reversal 0.0 (n=80), rel_size_swap 97.7 (n=86) |
| B0 banked | 18.14 | 36.05 | 28.68 | chiral_180 9.8 (n=92), motion_yaw_reversal 0.0 (n=80), rel_size_swap 75.6 (n=86) |
| B0 rebuilt | 18.64 | 36.24 | 28.29 | chiral_180 8.7 (n=92), motion_yaw_reversal 0.0 (n=80), rel_size_swap 75.6 (n=86) |
| B1 banked | 17.15 | 43.80 | 25.97 | chiral_180 8.7 (n=92), motion_yaw_reversal 6.2 (n=80), rel_size_swap 62.8 (n=86) |
| B1 rebuilt | 17.15 | 43.99 | 25.97 | chiral_180 8.7 (n=92), motion_yaw_reversal 6.2 (n=80), rel_size_swap 62.8 (n=86) |

## Closing paragraph
On the verdict table, the new model has one LOSS against `B0` (dsi, -4.74 against the `B0` bar, both paired intervals exclude zero) and one WIN against both baselines (dev_twins, a development set whose scenes an earlier training stage saw). Against `B1`, vsi5130 is a LOSS of 12.5 points (both readings), vsti450 is a WIN of 7.7 points, and revsi999, dsi and egoexo4d_2ab are TIE. Against `B0`, vsi5130, revsi999, vsti450 and egoexo4d_2ab are TIE: the margins (+0.06, -0.13, +1.53, +4.47) all have paired intervals that include zero. The parsed-in-both subsets leave every label and every interval-excludes-zero conclusion unchanged. The subset check removes only unparsed rows (new model 159, all on dev_twins; B0 up to 40 on vsi5130 and 163 on dev_twins; B1 up to 178 on dev_twins); it does not remove the new model's 311, 73 and 48 truncated multiple-choice answers on vsi5130, revsi999 and vsti450, so the effect of that truncation on scores is not tested here.
