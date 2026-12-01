# Receipt: `spatial_v2_v11/r0dev_refs_readout` (B1 on R0-dev, format effect, prompting control)

Status: 2026-12-01. Reference readings only: nothing here is a candidate and nothing is tuned. No Git, no deletion, no job command, no ssh. Downloads: only `merged_receipt.json`, `merged_tables.md` and the receipt tar of each arm (small), from the `GCS_OUT_URI` of each submit script, into `logs/r0dev_refs_readout/<arm>/`. No `v12` path and no new-checkpoint output was opened. No answer was produced or graded by hand; every score is the stored per-question `score` of `eval_7bench_qa.py`, re-scored by `gate_readout_v2_1.py` (0 re-score mismatches on every R0-dev arm).

## 1. Integrity (six arms)

Job states are the feeder's `sacct` lines (`logs/r0dev_refs_feeder_status.txt`, `FEEDER_DONE`); the other columns are from each arm's `merged_receipt.json` and prediction file.

| arm | job | state, exit, elapsed | items | zero tool calls | empty answers | truncated | unparsed | header identity (model_source) |
|---|---|---|---:|---|---:|---:|---:|---|
| v1.1 | 178380 | COMPLETED 0:0, 00:39:50 | 2169 | yes (0 rows with calls) | 0 | 162 (hit 32-token cap) | 0 | bundle `9d0dbf45...` (bundle) |
| Stage-2 parent | 178389 | COMPLETED 0:0, 00:39:36 | 2169 | yes | 0 | 126 (hit 32-token cap) | 0 | bundle `5529a5a3...` (bundle) |
| B0 prefill 32 | 178382 | COMPLETED 0:0, 01:09:41 | 2169 | yes | 0 | 0 | 4 | `017d6fcd...` (hf_baseline) |
| B1 free-form 256 | 178406 | COMPLETED 0:0, 00:27:16 | 2169 | yes | 0 | 0 | 0 | `8f8d059a...` (hf_baseline) |
| B1 prefill 32 | 178412 | COMPLETED 0:0, 01:15:55 | 2169 | yes | 0 | 0 | 0 | `8f8d059a...` (hf_baseline) |
| control: B1 prefill 32 on slice | 178431 | COMPLETED 0:0, 01:41:38 | 2330 (vsi5130 slice 1330 + dsi 1000) | yes (`zero_tool` in receipt) | 0 | 0 | 2 | `8f8d059a...` (hf_baseline) |

All identities equal the expected shas in `readout.py` (`EXPECT`) and `gate_readout_v2_1.py` (`REF_SHA`); the three R0-dev B1/B0 arms share the same `full_item_set_sha256` `c281b3d6...`. Both B1 R0-dev arms: `hf_format_instruction` on, `do_sample` false, free-form `max_new_tokens` 256 with `hf_prefill_answer` false, prefill arm `max_new_tokens` 32 with prefill true. B1 free answers are at most 13 new tokens (median 3), so the 256 cap never binds. "Empty" is the count of blank `pred_text`; "truncated" is the receipt's flag.

## 2. Five R0-dev arms side by side (score x100)

Values for v1.1, parent and B0 equal the existing read-outs (`logs/gate_v2/readout_v11_self.md`, `logs/gate_v2/verdict_*`; micro 43.20 / 42.64 / 44.08 and macro 44.71 / 44.39 / 44.39 match the tooling receipt) and were reproduced from stored rows; nothing disagreed. Source: `logs/r0dev_refs_readout/tables_and_paired.out`.

| family | n | v1.1 | Stage-2 parent | B0 | B1 free | B1 prefill |
|---|---:|---:|---:|---:|---:|---:|
| obj_appearance_order | 246 | 52.44 | 54.07 | 50.00 | 59.35 | 57.72 |
| object_abs_distance | 290 | 35.86 | 33.45 | 34.59 | 38.03 | 38.10 |
| object_counting | 385 | 15.27 | 15.69 | 37.95 | 52.29 | 51.95 |
| object_rel_direction_easy | 192 | 61.46 | 59.90 | 55.73 | 58.33 | 58.85 |
| object_rel_direction_hard | 192 | 43.23 | 40.10 | 30.73 | 37.50 | 36.98 |
| object_rel_direction_medium | 194 | 58.25 | 60.31 | 40.72 | 45.88 | 41.75 |
| object_rel_distance | 279 | 58.78 | 57.35 | 53.05 | 53.41 | 53.41 |
| object_size_estimation | 293 | 46.93 | 45.32 | 50.65 | 53.96 | 54.74 |
| room_size_estimation | 98 | 30.20 | 33.37 | 46.12 | 55.51 | 55.31 |
| **micro** | 2169 | 43.20 | 42.64 | 44.08 | **50.35** | **49.84** |
| **macro** | | 44.71 | 44.39 | 44.39 | **50.47** | **49.87** |

B1 minus v1.1 and B1 minus B0, per family (free / prefill; "lead" or "trail" marks a gap above 3 points):

| family | free - v1.1 | free - B0 | prefill - v1.1 | prefill - B0 |
|---|---:|---:|---:|---:|
| obj_appearance_order | +6.91 lead | +9.35 lead | +5.28 lead | +7.72 lead |
| object_abs_distance | +2.17 | +3.45 lead | +2.24 | +3.52 lead |
| object_counting | +37.01 lead | +14.34 lead | +36.68 lead | +14.00 lead |
| object_rel_direction_easy | -3.12 trail | +2.60 | -2.60 | +3.12 lead |
| object_rel_direction_hard | -5.73 trail | +6.77 lead | -6.25 trail | +6.25 lead |
| object_rel_direction_medium | -12.37 trail | +5.15 lead | -16.49 trail | +1.03 |
| object_rel_distance | -5.38 trail | +0.36 | -5.38 trail | +0.36 |
| object_size_estimation | +7.03 lead | +3.31 lead | +7.82 lead | +4.10 lead |
| room_size_estimation | +25.31 lead | +9.39 lead | +25.10 lead | +9.18 lead |

Paired standard errors (gate read-out, bootstrap, per family) are 2 to 5 points (see section 3 files), so gaps of 3 to 5 points are inside one standard error or two.

## 3. B1 under the gate's read-out (reference mode)

`stage/gate_v2/gate_readout_v2_1.py` took a B1 arm as the subject without any code change, using `--reference-test --candidate-source hf_baseline --candidate-sha 8f8d059a...` with the v1.1, B0 and parent predictions from `logs/gate_v2/verdict_s2parent_5529a5a3/20261201T132859Z/` (the same inputs as `Q3_b0_as_candidate` in `logs/gate_v2/v2_1_tests/20261201T163649Z/`). Outputs: `logs/r0dev_refs_readout/gate_readout_b1_free256.md` and `gate_readout_b1_prefill32.md` (full T3 inputs, T4(ii) table with standard errors, flag, tagged "REFERENCE TEST (not a gate verdict)"). The geometry and slot verdicts do not exist for B1 (outcome rows there read PENDING). `readout.py`'s own habit limits are superseded and not used here.

| check | band | B1 free | B1 prefill |
|---|---|---|---|
| counting {1} | 0-15 | 10.13 in | 10.39 in |
| counting {2} | 39-69 | 66.49 in | 66.75 in |
| counting {3-4} | 14.4-44.4 | 11.69 **outside, below** | 11.17 **outside, below** |
| counting >=5 | 1.6-31.6 | 4.68 in | 4.94 in |
| counting in no stratum | 0-15 | 7.01 in | 6.75 in |
| letter A | 25.8-35.8 | 21.85 **outside, below** | 14.51 **outside, below** |
| letter B | 25.8-35.8 | 21.49 **outside, below** | 30.01 in |
| letter C | 17.1-27.1 | 35.99 **outside, above** | 32.37 **outside, above** |
| letter D | 11.3-21.3 | 20.67 in | 23.12 **outside, above** |
| letters the item does not offer | 0-1 | 0.00 in | 0.00 in |
| room size median | exempt | 17.60 m2 (reported) | 17.60 m2 (reported) |
| object size median (cm) | 26-104 | 61.00 in | 61.00 in |
| object size < 25 cm | 6.8-36.8 | 15.70 in | 16.04 in |
| object size >= 2 m | 1-31 | 12.29 in | 12.63 in |
| direction hard: front-left + front-right | 41.3-71.3 | 58.33 in | 56.25 in |
| direction medium: "back" | 13.9-43.9 | 30.93 in | 34.02 in |
| absolute distance median (m) | 1.09-4.36 | 1.63 in | 1.61 in |

T3 verdict: free fails on counting {3-4} below, letters A and B below, letter C above; prefill fails on counting {3-4} below, letter A below, letters C and D above. Counting {3-4} below is also failed by v1.1 and the parent (0.26 and 0.00), the letter-A shortfall is the opposite direction of v1.1 and the parent (39.7 and 40.1 above). T4 parts as a reference reading: T4(i) gain over v1.1 +5.76 (free) and +5.16 (prefill), both above +1.0; T4(ii) fails for both only on object_rel_direction_medium against the v1.1 floor (-12.37 and -16.49 against an allowance capped at 9.00), and B0 floors all pass; micro minus B0 is +6.27 (free) and +5.77 (prefill), no flag.

## 4. Format comparison on R0-dev (B1 prefill 32 minus B1 free 256), same 2169 items

| quantity | value |
|---|---|
| items right under free and wrong under prefill (`correct` flag) | 75 |
| items wrong under free and right under prefill | 59 |
| right under both / wrong under both | 1024 / 1011 |
| lettered items whose score changed, free higher / prefill higher | 64 / 52 (of 1103) |
| items whose score differs at all (lettered 116 + numeric 97) | 213 |
| identical answer text | 865 of 2169 |
| micro difference | -0.51 (paired bootstrap 95%: -1.50 to +0.48) |
| macro difference | -0.60 (95%: -1.73 to +0.51; resampling items within each family) |

Both intervals include zero. Per family (95% within family): medium direction -4.12 (-8.76 to 0.00, 14 items free-higher, 6 prefill-higher), appearance order -1.63 (-4.07 to +0.41), object size +0.78 (-0.17 to +1.77), every other family inside +-0.55 with intervals spanning zero. Bootstrap: 10,000 resamples, `numpy.random.default_rng(0)`, resampling items (micro) or items within family (macro and per family).

## 5. Prompting control (B1, prefill 32, on the G1 slice)

Scored by the existing `stage/r0dev_eval/l3/readout.py` (F1 section) against the registered B1 free-form predictions the diagnosis used (`logs/b1_m544_eval6`, job 177412) and the rebuilt-environment copy (job 178017). The slice qids are `stage/debug_s3_qa_gap/g1/slice_qids.json`. Macro is the mean over categories of the stored per-question score. No question or answer text printed.

| set (n) | B1 prefill (this run) | B1 free, banked 177412 (diagnosis `B1b`) | B1 free, rebuilt 178017 | prefill - banked | prefill - rebuilt |
|---|---:|---:|---:|---:|---:|
| vsi5130 slice (1330) | 63.40 | 63.55 | 63.89 | -0.15 | -0.49 |
| dsi (1000) | 41.61 | 41.80 | 41.12 | -0.19 | +0.49 |

Other arms on the same slice from `stage/debug_s3_qa_gap/g1/g1_readout.md` (the diagnosis, `reports/receipt_debug_s3_qa_gap_g1.md`): vsi5130 slice macro / dsi macro: Stage-2 parent 48.38 / 42.08, sealed Stage-3 50.24 / 39.36, B0 prefill 52.59 / 44.10, B0 rebuilt 52.45 / 43.88, B1 free 63.55 / 41.80. The control matches the registered B1 free-form numbers to within 0.5 on both sets, and R0-dev gives the same answer (-0.60); the readout script's own rule (within +-1.5 on every set) is met.

## 6. Commands

```
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh   # storage cp --no-clobber of merged_receipt.json, merged_tables.md, eval7_receipts_*.tar
#   from gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201/<arm>/  (five R0-dev arms)
#   and  gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/debug_s3_qa_gap/f1_b1_prefill_slice_v1/  (control)
tar -xf <tar> -C logs/r0dev_refs_readout/<arm>/x out/merged_preds.jsonl out/merged_receipt.json
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python   # the default python3 is 3.6, too old for the gate script
R0=logs/gate_v2/verdict_s2parent_5529a5a3/20261201T132859Z
$PY -B -I stage/gate_v2/gate_readout_v2_1.py --reference-test --candidate-source hf_baseline \
  --candidate logs/r0dev_refs_readout/<arm>/x/out/merged_preds.jsonl --candidate-sha 8f8d059a42e526f53ea656163fc799e7c6d71f6de92bb297e537b3afb84b3ea2 \
  --candidate-label <arm> --v11 $R0/v11/x/out/merged_preds.jsonl --b0 $R0/b0/x/out/merged_preds.jsonl --parent $R0/parent/x/out/merged_preds.jsonl   # arm = b1_free256, b1_prefill32
$PY -B -I logs/r0dev_refs_readout/tables_and_paired.py > logs/r0dev_refs_readout/tables_and_paired.out   # five-arm table, integrity, paired bootstrap (seed 0, 10,000)
python3 -B -I stage/r0dev_eval/l3/readout.py logs/r0dev_refs_readout stage/debug_s3_qa_gap/g1/slice_qids.json \
  logs/b1_m544_eval6/receipts_tar/out/merged_preds.jsonl logs/eval_sameenv_b1_6bench/results/tar_x/out/merged_preds.jsonl > logs/r0dev_refs_readout/l3_readout_py.out
```
`readout.sh` was not run (it writes to `logs/r0dev_refs/`); `readout.py` and `readout.sh` contain no deletion lines. Files: `logs/r0dev_refs_readout/{gate_readout_b1_free256.md, gate_readout_b1_prefill32.md, tables_and_paired.py, tables_and_paired.out, l3_readout_py.out}`.

## 7. Notes on consistency

- v1.1 and the parent show 162 and 126 truncated rows (the 32-token cap) with 0 unparsed; B0 shows 4 unparsed; both B1 arms and the control show none of either except the control's 2 unparsed. These are as recorded in the receipts and were already present in the gate's earlier reads.
- `readout.py`'s printed T3 limits (including "letter A <= 37.3%" and the room-size band) use its superseded design and are not used above; the gate read-out's bands are.
- Right/wrong counts use the receipt's `correct` flag; numeric items carry fractional scores, so 213 items differ in score while 134 change right/wrong.

## 8. What the numbers show

B1 scores 50.35 micro and 50.47 macro with free-form answers and 49.84 and 49.87 with the prefilled format, against 43.20 and 44.71 for v1.1 and 44.08 and 44.39 for B0. B1 leads v1.1 by more than 3 points on counting (+37), room size (+25), object size (+7) and appearance order (+7), and trails it by more than 3 on medium direction (-12 free, -16 prefill), hard direction (-6), relative distance (-5) and easy direction (-3.1 free); it leads B0 by more than 3 points on seven of nine families and trails it on none. Under the gate's habit checks B1 sits outside the band on counting {3-4} (below) and on letter shares (A below in both formats, C above in both, B below under free, D above under prefill); its counting, object-size, direction-option, distance and out-of-range-letter checks are inside their bands. Prefilled and free-form formats differ by -0.51 micro (-1.50 to +0.48) and -0.60 macro (-1.73 to +0.51) on R0-dev, and by -0.15 and -0.19 on the two benchmark slices, so the answer format moves B1's scores by less than one point on every set read; the R0-dev intervals contain zero (no interval was computed for the slice differences).
