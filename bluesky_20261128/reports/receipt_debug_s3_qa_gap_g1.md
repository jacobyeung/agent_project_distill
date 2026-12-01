# Receipt: debug_s3_qa_gap G1 read-out (Stage-2 parent on the fixed slice)

Lane `spatial_v2_v11/debug_s3_qa_gap_g1_readout`, 2026-12-01. Collect and compare only; nothing submitted, no job touched.

## Integrity (from merged_receipt.json, receipt_shard00of01.json, merged_preds.jsonl)
- Job 178345 output: 2,330 of 2,330 questions answered (vsi5130 1,330 + dsi 1,000), 2,330 unique qids, no qid missing from the slice (the script asserts the set equality).
- Bundle sha256 in receipt, in `model_identity_sha256` and in the predictions header: `5529a5a3cf663e956210cb0927dbcc86b27595812e64df3537e83b9716f07385` = Stage-2 parent.
- Tool calls 0 (receipt `zero_tool` and sum over rows), `external_tool_calls_at_inference` false, guard true, `num_views` 16, greedy, `max_new_tokens` 32 (max n_new_tokens observed 32), GDN fp32 72/72, no da3_metric.
- Empty answers 0; unparsed 0; truncated (hit 32 tokens) 86 = 3.7% overall: dsi 0, vsi5130 86 (6.5%): object_rel_distance 56, rel_direction_easy 14, medium 11, hard 3, route_planning 2. Counting, room size, object size: 0 truncated.

## Scores, answer statistics, agreement (vsi5130 slice + dsi; output of g1_analyze.py, `g1_readout.md`)
S2 = Stage-2 parent (this run); NEW = final (Stage-3) checkpoint; B0b = banked plain backbone, B0r = rebuilt same-environment B0; B1b is the script's extra arm.

| vsi5130 category | n | S2 | NEW | B0b | B0r | B1b |
|---|---:|---:|---:|---:|---:|---:|
| obj_appearance_order | 120 | 69.2 | 75.8 | 63.3 | 63.3 | 69.2 |
| object_abs_distance | 150 | 38.4 | 45.4 | 39.1 | 39.3 | 48.1 |
| object_counting | 200 | 16.5 | 16.3 | 55.1 | 55.6 | 63.6 |
| object_rel_direction_easy | 80 | 72.5 | 71.2 | 57.5 | 53.8 | 90.0 |
| object_rel_direction_hard | 100 | 57.0 | 62.0 | 46.0 | 45.0 | 60.0 |
| object_rel_direction_medium | 100 | 64.0 | 64.0 | 53.0 | 56.0 | 78.0 |
| object_rel_distance | 150 | 55.3 | 58.7 | 54.0 | 53.3 | 65.3 |
| object_size_estimation | 200 | 56.8 | 55.4 | 67.2 | 66.8 | 68.2 |
| room_size_estimation | 150 | 29.1 | 22.4 | 55.7 | 56.3 | 51.8 |
| route_planning | 80 | 25.0 | 31.2 | 35.0 | 35.0 | 41.2 |
| **slice macro** | 1330 | 48.38 | 50.24 | 52.59 | 52.45 | 63.55 |
| **dsi official macro** | 1000 | 42.08 | 39.36 | 44.10 | 43.88 | 41.80 |

dsi per-category, S2 (receipt): Cam:dynamic 36.2 (n304), Cam:static 33.8 (142), Obj-Cam distance 65.3 (72), Obj-Cam orientation 38.6 (44), Obj:moving cam 40.4 (349), Obj:static cam 38.2 (89).

| answer statistic (vsi5130 slice) | S2 | NEW | B0b | B0r | B1b |
|---|---:|---:|---:|---:|---:|
| counting answers >= 5 (%) | 96.5 | 96.0 | 7.5 | 7.0 | 7.5 |
| counting modal answer (value, n) | (5.0, 159) | (5.0, 143) | (2.0, 102) | (2.0, 103) | (2.0, 141) |
| room size median (m2) | 10.37 | 6.25 | 14.00 | 14.00 | 17.60 |
| object size answers < 30 cm (%) | 26.0 | 28.0 | 6.5 | 6.5 | 6.5 |
| vsi5130 MC: share of letter A (%) | 39.4 | 36.0 | 26.5 | 26.2 | 23.2 |
| dsi: share of letter A (%) | 36.4 | 35.9 | 16.4 | 16.9 | 13.5 |

| identical parsed answers (%) | vsi5130 slice | dsi |
|---|---:|---:|
| S2 = NEW | 55.6 | 89.1 |
| S2 = B0b | 31.1 | 62.5 |
| S2 = B0r | 30.7 | 61.9 |
| NEW = B0b | 28.1 | 59.5 |
| NEW = B0r | 28.2 | 59.2 |
| B0b = B0r | 92.0 | 97.4 |
| NEW = B1b | 28.8 | 44.2 |

Paired bootstrap 95% CI of macro differences (10,000 draws, seed 0):
- vsi5130 slice: S2 - B0b = -4.21 [-7.24, -1.24]; S2 - B0r = -4.07 [-7.13, -1.08]; NEW - S2 = +1.87 [+0.08, +3.66]
- dsi: S2 - B0b = -2.02 [-5.98, +1.95]; S2 - B0r = -1.80 [-5.84, +2.19]; NEW - S2 = -2.73 [-5.05, -0.53]

## Decision rules (quoted from reports/debug_s3_qa_gap.md, G1) and verdicts

**D1** "S2 counting answers >=5 above 51.8% (midpoint of NEW and B0), S2 room-size median below 10.1 m2, S2 object-size answers <30 above 17.3%. All three met: Stage-2's LM stream planted the priors and Stage-3 kept them ... None met: Stage-3 planted them. Mixed: report per statistic."
- Counting >=5: 96.5% > 51.8%, met. Object size <30: 26.0% > 17.3%, met. Room-size median: 10.37 m2 is not below 10.1, not met (miss by 0.27 m2; S2 lies between B0 14.0 and NEW 6.25, and S2 room score 29.1 sits between NEW 22.4 and B0 55.7).
- Verdict: mixed, two of three met, reported per statistic. Counting and object-size priors are in Stage-2 at full strength (S2 matches NEW); the room-size shift is partial in Stage-2 (about 45% of the way from B0 to NEW by median) and finishes in Stage-3. Stage-2 room median 10.37 versus threshold 10.1 is a near miss; the rule gives no tolerance.

**D2** "S2 - B0 on dsi below 0 with both paired bootstrap intervals (vs banked and rebuilt) excluding 0 means Stage-2 already costs dsi (H5 holds). S2 within those intervals of B0 and NEW - S2 interval below 0 means Stage-3 costs dsi. S2 dsi A-share above 26% (midpoint) places the letter shift in Stage-2."
- S2 - B0b = -2.02 [-5.98, +1.95], S2 - B0r = -1.80 [-5.84, +2.19]: both intervals include 0, so H5 (Stage-2 already costs dsi) is not supported. S2 is within the intervals of B0, and NEW - S2 = -2.73 [-5.05, -0.53] is below 0: Stage-3 costs dsi (dsi 42.08 -> 39.36).
- A-share: S2 36.4% > 26%: the letter-A shift is already in Stage-2 (B0 16.4/16.9, NEW 35.9). Same on vsi5130 MC (S2 39.4, NEW 36.0, B0 26.5).
- Verdict: dsi score loss comes from Stage-3 (second clause met); the letter-A shift comes from Stage-2 (third clause met). Point estimate S2 - B0 is negative (-2.0) but its interval spans 0, so the rule does not rule a small Stage-2 cost in or out.

**D3** "S2 = NEW identical answers on the vsi5130 slice >= 85% ... means Stage-3 changed little beyond Stage-2; <= 60% means Stage-3 changed answers materially."
- S2 = NEW on vsi5130 slice 55.6% <= 60: Stage-3 changed answers materially. Per category, the change is mostly outside the counting/size habits (counting scores 16.5 vs 16.3; room size 29.1 -> 22.4; abs distance +7.0, appearance order +6.6, route +6.2 in NEW). On dsi the agreement is 89.1%.
- Caveat the rule does not cover: 86 of the vsi5130 answers (6.5%, mostly relative distance and direction) hit the 32-token cap; they are included in the agreement and score as run, identically to the final checkpoint's evaluation settings.

## Which stage, as far as this test shows
Counting-at-least-5, object-size-under-30 and the letter-A shift are already present in the Stage-2 parent at the strength of the final checkpoint; the room-size shrink is about half-present in Stage-2 and completes in Stage-3; the dsi score loss appears in Stage-3; Stage-3 altered 44% of vsi5130 answers overall.

## Commands (run exactly as specified; script contains no deletion, reads stored predictions, writes only g1_readout.md)
Directory: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/debug_s3_qa_gap/g1`
- `gcloud_orchard.sh storage ls -l gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/debug_s3_qa_gap/g1_s2parent_slice_v1/` (3 objects: tar, merged_receipt.json, merged_tables.md)
- `gcloud_orchard.sh storage cp` of each of the three into the directory; `tar -xf eval7_receipts_*.tar` (created new `out/` and `logs/`, overwrote nothing)
- `/scratch/jjyeung/envs/gemini_proxy_v1/bin/python -B g1_analyze.py --s2-preds out/merged_preds.jsonl` -> `g1_readout.md`
- Integrity counts: a small `python -B -I` read of `out/merged_preds.jsonl` (counts only; no answer graded).
Files: `g1/g1_readout.md`, `g1/merged_receipt.json`, `g1/merged_tables.md`, `g1/out/`, `g1/logs/`.
