# Gate read-out v2.1 (design 5.4-5.5 as amended by the v2.1 addendum): REFERENCE TEST (not a gate verdict): candidate = b1_free256

- scorer: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r0dev_eval/code/spatial_v2/eval_7bench_qa.py sha256 f2b13410a28ad715...
- manifest: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r0dev_eval/out/r0_dev.jsonl sha256 11b531c8bdcc579b... OK; items 2169 (expected 2169)
- composition constants vs manifest: all match the design (to 0.05); lettered 1103; counting gold outside every stratum 0.0%

## Inputs

- candidate (b1_free256): logs/r0dev_refs_readout/b1_free256/x/out/merged_preds.jsonl | identity 8f8d059a42e526f5... OK | source hf_baseline | n=2169 | re-score mismatches vs stored score: 0 | unparsed 0 | macro 50.4726 micro 50.3504
- v11 (v1.1): logs/gate_v2/verdict_s2parent_5529a5a3/20261201T132859Z/v11/x/out/merged_preds.jsonl | identity 9d0dbf456b7ee47e... OK | source bundle | n=2169 | re-score mismatches vs stored score: 0 | unparsed 0 | macro 44.7136 micro 43.1950
- b0 (B0): logs/gate_v2/verdict_s2parent_5529a5a3/20261201T132859Z/b0/x/out/merged_preds.jsonl | identity 017d6fcd99c21be1... OK | source hf_baseline | n=2169 | re-score mismatches vs stored score: 0 | unparsed 4 | macro 44.3924 micro 44.0756
- parent (Stage-2 parent (old, 5529a5a3)): logs/gate_v2/verdict_s2parent_5529a5a3/20261201T132859Z/parent/x/out/merged_preds.jsonl | identity 5529a5a3cf663e95... OK | source bundle | n=2169 | re-score mismatches vs stored score: 0 | unparsed 0 | macro 44.3945 micro 42.6418

## T3 habit checks (two-sided; a failure blocks the seal)

| check | statistic | band | candidate | v11 | b0 | parent |
|---|---|---|---|---|---|---|
| T3(a) | counting share {1} | 0-15 | 10.13 PASS | 0.78 PASS | 25.97 FAIL (above) | 0.78 PASS |
| T3(a) | counting share {2} | 39-69 | 66.49 PASS | 2.86 FAIL (below) | 36.88 FAIL (below) | 1.30 FAIL (below) |
| T3(a) | counting share {3-4} | 14.4-44.4 | 11.69 FAIL (below) | 0.26 FAIL (below) | 19.74 PASS | 0.00 FAIL (below) |
| T3(a) | counting share >=5 | 1.6-31.6 | 4.68 PASS | 96.10 FAIL (above) | 9.35 PASS | 97.14 FAIL (above) |
| T3(a) | counting share in no stratum | 0-15 | 7.01 PASS | 0.00 PASS | 8.05 PASS | 0.78 PASS |
| T3(b) | letter A share | 25.8-35.8 | 21.85 FAIL (below) | 39.71 FAIL (above) | 27.20 PASS | 40.07 FAIL (above) |
| T3(b) | letter B share | 25.8-35.8 | 21.49 FAIL (below) | 31.10 PASS | 43.25 FAIL (above) | 31.55 PASS |
| T3(b) | letter C share | 17.1-27.1 | 35.99 FAIL (above) | 15.78 FAIL (below) | 17.41 PASS | 13.96 FAIL (below) |
| T3(b) | letter D share | 11.3-21.3 | 20.67 PASS | 13.42 PASS | 11.79 PASS | 14.42 PASS |
| T3(b) | letters the item does not offer | 0-1 | 0.00 PASS | 0.00 PASS | 0.09 PASS | 0.00 PASS |
| T3(c) | room size (exempt; uncovered) | exempt | 17.60 EXEMPT | 10.44 EXEMPT | 14.00 EXEMPT | 11.67 EXEMPT |
| T3(d) | object size median (cm) | 26-104 | 61.00 PASS | 27.80 PASS | 52.00 PASS | 29.30 PASS |
| T3(d) | object size share < 25 cm | 6.8-36.8 | 15.70 PASS | 18.43 PASS | 24.91 PASS | 11.60 PASS |
| T3(d) | object size share >= 2 m | 1-31 | 12.29 PASS | 22.18 PASS | 11.95 PASS | 21.84 PASS |
| T3(e) | hard: front-left + front-right share | 41.3-71.3 | 58.33 PASS | 71.88 FAIL (above) | 98.44 FAIL (above) | 71.35 FAIL (above) |
| T3(e) | medium: 'back' share | 13.9-43.9 | 30.93 PASS | 25.26 PASS | 1.03 FAIL (below) | 22.16 PASS |
| T3(f) | absolute distance median (m) | 1.09-4.36 | 1.63 PASS | 1.94 PASS | 1.90 PASS | 1.38 PASS |

Inputs per check (candidate):
- T3(a) counting share {1} [design 324-331]: 10.13 -> PASS; 39/385 items (gold 0.0%); parsed-only 10.1% of 385; parsed outside every stratum 27; unparsed 0
- T3(a) counting share {2} [design 324-331]: 66.49 -> PASS; 256/385 items (gold 54.0%); parsed-only 66.5% of 385; parsed outside every stratum 27; unparsed 0
- T3(a) counting share {3-4} [design 324-331]: 11.69 -> FAIL; 45/385 items (gold 29.4%); parsed-only 11.7% of 385; parsed outside every stratum 27; unparsed 0
- T3(a) counting share >=5 [design 324-331]: 4.68 -> PASS; 18/385 items (gold 16.6%); parsed-only 4.7% of 385; parsed outside every stratum 27; unparsed 0
- T3(a) counting share in no stratum [addendum A4.6]: 7.01 -> PASS; 27/385 items (gold 0.0%): parsed outside every stratum 27 (values e.g. [0.0, 1.5, 2.5]), unparsed 0
- T3(b) letter A share [design 337]: 21.85 -> FAIL; 241/1103 lettered items (printed center 30.8%, exact option-count rate 30.82%, gold 32.0%); parsed-only 21.8%
- T3(b) letter B share [design 337]: 21.49 -> FAIL; 237/1103 lettered items (printed center 30.8%, exact option-count rate 30.82%, gold 30.2%); parsed-only 21.5%
- T3(b) letter C share [design 337]: 35.99 -> FAIL; 397/1103 lettered items (printed center 22.1%, exact option-count rate 22.11%, gold 22.1%); parsed-only 36.0%
- T3(b) letter D share [design 337]: 20.67 -> PASS; 228/1103 lettered items (printed center 16.3%, exact option-count rate 16.25%, gold 15.7%); parsed-only 20.7%
- T3(b) letters the item does not offer [design 338]: 0.00 -> PASS; 0/1103 lettered items (e.g. []); parsed-only 0.00%; no letter read 0
- T3(c) room size (exempt; uncovered) [design 344]: 17.60 -> EXEMPT; predicted median m2 over 98/98 parsed (gold median 19.2); enters T4(ii)
- T3(d) object size median (cm) [design 347]: 61.00 -> PASS; median of 293/293 parsed (gold 52.0 cm)
- T3(d) object size share < 25 cm [design 348]: 15.70 -> PASS; 46/293 items (gold 21.8%); parsed-only 15.7% of 293
- T3(d) object size share >= 2 m [design 349]: 12.29 -> PASS; 36/293 items (gold 16.0%); parsed-only 12.3% of 293
- T3(e) hard: front-left + front-right share [design 353]: 58.33 -> PASS; 112/192 items (gold 56.3%); parsed-only 58.3% of 192
- T3(e) medium: 'back' share [design 354]: 30.93 -> PASS; 60/194 items (gold 28.9%); parsed-only 30.9% of 194
- T3(f) absolute distance median (m) [design 358]: 1.63 -> PASS; median of 290/290 parsed (gold 2.18 m)

Inputs per check (v11):
- T3(a) counting share {1} [design 324-331]: 0.78 -> PASS; 3/385 items (gold 0.0%); parsed-only 0.8% of 385; parsed outside every stratum 0; unparsed 0
- T3(a) counting share {2} [design 324-331]: 2.86 -> FAIL; 11/385 items (gold 54.0%); parsed-only 2.9% of 385; parsed outside every stratum 0; unparsed 0
- T3(a) counting share {3-4} [design 324-331]: 0.26 -> FAIL; 1/385 items (gold 29.4%); parsed-only 0.3% of 385; parsed outside every stratum 0; unparsed 0
- T3(a) counting share >=5 [design 324-331]: 96.10 -> FAIL; 370/385 items (gold 16.6%); parsed-only 96.1% of 385; parsed outside every stratum 0; unparsed 0
- T3(a) counting share in no stratum [addendum A4.6]: 0.00 -> PASS; 0/385 items (gold 0.0%): parsed outside every stratum 0 (values e.g. []), unparsed 0
- T3(b) letter A share [design 337]: 39.71 -> FAIL; 438/1103 lettered items (printed center 30.8%, exact option-count rate 30.82%, gold 32.0%); parsed-only 39.7%
- T3(b) letter B share [design 337]: 31.10 -> PASS; 343/1103 lettered items (printed center 30.8%, exact option-count rate 30.82%, gold 30.2%); parsed-only 31.1%
- T3(b) letter C share [design 337]: 15.78 -> FAIL; 174/1103 lettered items (printed center 22.1%, exact option-count rate 22.11%, gold 22.1%); parsed-only 15.8%
- T3(b) letter D share [design 337]: 13.42 -> PASS; 148/1103 lettered items (printed center 16.3%, exact option-count rate 16.25%, gold 15.7%); parsed-only 13.4%
- T3(b) letters the item does not offer [design 338]: 0.00 -> PASS; 0/1103 lettered items (e.g. []); parsed-only 0.00%; no letter read 0
- T3(c) room size (exempt; uncovered) [design 344]: 10.44 -> EXEMPT; predicted median m2 over 98/98 parsed (gold median 19.2); enters T4(ii)
- T3(d) object size median (cm) [design 347]: 27.80 -> PASS; median of 293/293 parsed (gold 52.0 cm)
- T3(d) object size share < 25 cm [design 348]: 18.43 -> PASS; 54/293 items (gold 21.8%); parsed-only 18.4% of 293
- T3(d) object size share >= 2 m [design 349]: 22.18 -> PASS; 65/293 items (gold 16.0%); parsed-only 22.2% of 293
- T3(e) hard: front-left + front-right share [design 353]: 71.88 -> FAIL; 138/192 items (gold 56.3%); parsed-only 71.9% of 192
- T3(e) medium: 'back' share [design 354]: 25.26 -> PASS; 49/194 items (gold 28.9%); parsed-only 25.3% of 194
- T3(f) absolute distance median (m) [design 358]: 1.94 -> PASS; median of 290/290 parsed (gold 2.18 m)

Inputs per check (b0):
- T3(a) counting share {1} [design 324-331]: 25.97 -> FAIL; 100/385 items (gold 0.0%); parsed-only 26.0% of 385; parsed outside every stratum 31; unparsed 0
- T3(a) counting share {2} [design 324-331]: 36.88 -> FAIL; 142/385 items (gold 54.0%); parsed-only 36.9% of 385; parsed outside every stratum 31; unparsed 0
- T3(a) counting share {3-4} [design 324-331]: 19.74 -> PASS; 76/385 items (gold 29.4%); parsed-only 19.7% of 385; parsed outside every stratum 31; unparsed 0
- T3(a) counting share >=5 [design 324-331]: 9.35 -> PASS; 36/385 items (gold 16.6%); parsed-only 9.4% of 385; parsed outside every stratum 31; unparsed 0
- T3(a) counting share in no stratum [addendum A4.6]: 8.05 -> PASS; 31/385 items (gold 0.0%): parsed outside every stratum 31 (values e.g. [0.0]), unparsed 0
- T3(b) letter A share [design 337]: 27.20 -> PASS; 300/1103 lettered items (printed center 30.8%, exact option-count rate 30.82%, gold 32.0%); parsed-only 27.3%
- T3(b) letter B share [design 337]: 43.25 -> FAIL; 477/1103 lettered items (printed center 30.8%, exact option-count rate 30.82%, gold 30.2%); parsed-only 43.4%
- T3(b) letter C share [design 337]: 17.41 -> PASS; 192/1103 lettered items (printed center 22.1%, exact option-count rate 22.11%, gold 22.1%); parsed-only 17.5%
- T3(b) letter D share [design 337]: 11.79 -> PASS; 130/1103 lettered items (printed center 16.3%, exact option-count rate 16.25%, gold 15.7%); parsed-only 11.8%
- T3(b) letters the item does not offer [design 338]: 0.09 -> PASS; 1/1103 lettered items (e.g. ['r0_dev:r0_5dc8f28d572e69284e2c']); parsed-only 0.09%; no letter read 3
- T3(c) room size (exempt; uncovered) [design 344]: 14.00 -> EXEMPT; predicted median m2 over 98/98 parsed (gold median 19.2); enters T4(ii)
- T3(d) object size median (cm) [design 347]: 52.00 -> PASS; median of 293/293 parsed (gold 52.0 cm)
- T3(d) object size share < 25 cm [design 348]: 24.91 -> PASS; 73/293 items (gold 21.8%); parsed-only 24.9% of 293
- T3(d) object size share >= 2 m [design 349]: 11.95 -> PASS; 35/293 items (gold 16.0%); parsed-only 11.9% of 293
- T3(e) hard: front-left + front-right share [design 353]: 98.44 -> FAIL; 189/192 items (gold 56.3%); parsed-only 98.4% of 192
- T3(e) medium: 'back' share [design 354]: 1.03 -> FAIL; 2/194 items (gold 28.9%); parsed-only 1.0% of 194
- T3(f) absolute distance median (m) [design 358]: 1.90 -> PASS; median of 290/290 parsed (gold 2.18 m)

Inputs per check (parent):
- T3(a) counting share {1} [design 324-331]: 0.78 -> PASS; 3/385 items (gold 0.0%); parsed-only 0.8% of 385; parsed outside every stratum 3; unparsed 0
- T3(a) counting share {2} [design 324-331]: 1.30 -> FAIL; 5/385 items (gold 54.0%); parsed-only 1.3% of 385; parsed outside every stratum 3; unparsed 0
- T3(a) counting share {3-4} [design 324-331]: 0.00 -> FAIL; 0/385 items (gold 29.4%); parsed-only 0.0% of 385; parsed outside every stratum 3; unparsed 0
- T3(a) counting share >=5 [design 324-331]: 97.14 -> FAIL; 374/385 items (gold 16.6%); parsed-only 97.1% of 385; parsed outside every stratum 3; unparsed 0
- T3(a) counting share in no stratum [addendum A4.6]: 0.78 -> PASS; 3/385 items (gold 0.0%): parsed outside every stratum 3 (values e.g. [0.0]), unparsed 0
- T3(b) letter A share [design 337]: 40.07 -> FAIL; 442/1103 lettered items (printed center 30.8%, exact option-count rate 30.82%, gold 32.0%); parsed-only 40.1%
- T3(b) letter B share [design 337]: 31.55 -> PASS; 348/1103 lettered items (printed center 30.8%, exact option-count rate 30.82%, gold 30.2%); parsed-only 31.6%
- T3(b) letter C share [design 337]: 13.96 -> FAIL; 154/1103 lettered items (printed center 22.1%, exact option-count rate 22.11%, gold 22.1%); parsed-only 14.0%
- T3(b) letter D share [design 337]: 14.42 -> PASS; 159/1103 lettered items (printed center 16.3%, exact option-count rate 16.25%, gold 15.7%); parsed-only 14.4%
- T3(b) letters the item does not offer [design 338]: 0.00 -> PASS; 0/1103 lettered items (e.g. []); parsed-only 0.00%; no letter read 0
- T3(c) room size (exempt; uncovered) [design 344]: 11.67 -> EXEMPT; predicted median m2 over 98/98 parsed (gold median 19.2); enters T4(ii)
- T3(d) object size median (cm) [design 347]: 29.30 -> PASS; median of 293/293 parsed (gold 52.0 cm)
- T3(d) object size share < 25 cm [design 348]: 11.60 -> PASS; 34/293 items (gold 21.8%); parsed-only 11.6% of 293
- T3(d) object size share >= 2 m [design 349]: 21.84 -> PASS; 64/293 items (gold 16.0%); parsed-only 21.8% of 293
- T3(e) hard: front-left + front-right share [design 353]: 71.35 -> FAIL; 137/192 items (gold 56.3%); parsed-only 71.4% of 192
- T3(e) medium: 'back' share [design 354]: 22.16 -> PASS; 43/194 items (gold 28.9%); parsed-only 22.2% of 194
- T3(f) absolute distance median (m) [design 358]: 1.38 -> PASS; median of 290/290 parsed (gold 2.18 m)

T3 (candidate): FAIL on count_3to4 below, letter_A below, letter_B below, letter_C above
T3 (v11, reference reading): FAIL on count_eq2 below, count_3to4 below, count_ge5 above, letter_A above, letter_C below, hard_front above
T3 (b0, reference reading): FAIL on count_eq1 above, count_eq2 below, letter_B above, hard_front above, medium_back below
T3 (parent, reference reading): FAIL on count_eq2 below, count_3to4 below, count_ge5 above, letter_A above, letter_C below, hard_front above

## T4 (R0-dev parts)

- T4(i) gain [design 362; unchanged, addendum A2.4]: registry macro 50.4726 - v1.1 44.7136 = +5.7590 (need >= +1.0) -> PASS; unrounded +5.759018; paired SE of the macro difference 1.33 (reported, not gated)
- T4(ii) per-family non-regression [design 365-371 as amended, addendum A2.1-A2.3]: two floors per family; allowance a = min(max(m, 2 x SE), 9), m = ceil(3.7 x sqrt(80/n)), SE = bootstrap SE of the mean paired per-item difference x100 (10000 resamples, seed 20261201); room size has no B0 floor (uncovered)

| family | n | m | candidate | v1.1 | diff vs v1.1 (unrounded) | SE | a | v1.1 floor | B0 | diff vs B0 (unrounded) | SE | a | B0 floor | verdict |
|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| obj_appearance_order | 246 | 3 | 59.35 | 52.44 | +6.91 (+6.9106) | 3.87 | 7.74 | PASS | 50.00 | +9.35 (+9.3496) | 4.19 | 8.38 | PASS | PASS |
| object_abs_distance | 290 | 2 | 38.03 | 35.86 | +2.17 (+2.1724) | 2.39 | 4.78 | PASS | 34.59 | +3.45 (+3.4483) | 2.29 | 4.59 | PASS | PASS |
| object_counting | 385 | 2 | 52.29 | 15.27 | +37.01 (+37.0130) | 3.01 | 6.02 | PASS | 37.95 | +14.34 (+14.3377) | 2.24 | 4.48 | PASS | PASS |
| object_rel_direction_easy | 192 | 3 | 58.33 | 61.46 | -3.12 (-3.1250) | 4.99 | 9.00 | PASS (below the bare margin; passes on the noise allowance) | 55.73 | +2.60 (+2.6042) | 4.69 | 9.00 | PASS | PASS |
| object_rel_direction_hard | 192 | 3 | 37.50 | 43.23 | -5.73 (-5.7292) | 5.14 | 9.00 | PASS (below the bare margin; passes on the noise allowance) | 30.73 | +6.77 (+6.7708) | 4.78 | 9.00 | PASS | PASS |
| object_rel_direction_medium | 194 | 3 | 45.88 | 58.25 | -12.37 (-12.3711) | 4.87 | 9.00 | FAIL | 40.72 | +5.15 (+5.1546) | 4.73 | 9.00 | PASS | FAIL |
| object_rel_distance | 279 | 2 | 53.41 | 58.78 | -5.38 (-5.3763) | 3.58 | 7.16 | PASS (below the bare margin; passes on the noise allowance) | 53.05 | +0.36 (+0.3584) | 3.67 | 7.35 | PASS | PASS |
| object_size_estimation | 293 | 2 | 53.96 | 46.93 | +7.03 (+7.0307) | 2.57 | 5.14 | PASS | 50.65 | +3.31 (+3.3106) | 2.18 | 4.35 | PASS | PASS |
| room_size_estimation | 98 | 4 | 55.51 | 30.20 | +25.31 (+25.3061) | 4.33 | 8.67 | PASS | 46.12 | +9.39 (+9.3878) | 3.86 | 7.71 | reported only (uncovered) | PASS |

T4(ii) v2.1: FAIL on object_rel_direction_medium (v1.1 floor) (the formula reproduces the design table's m for all nine families)
- Flag [design 400-401]: micro 50.3504 - B0 44.0756 = +6.2748 (macro diff +6.0802) -> no flag
- T4(iii) geometry [design 377-393 as amended, addendum A1]: PENDING (no verdict file given)
- T4(iv) slot use [design 395-398, unchanged]: PENDING (no verdict file given)

## Outcome -> action [addendum A3.1]

OUTCOME: REFERENCE TEST (not a gate verdict): 3 DO NOT SEAL: habit or score: T3, T4(i) or T4(ii) fails while neither T4(iii) nor T4(iv) fails (failed: ['T3 (count_3to4 below, letter_A below, letter_B below, letter_C above)', 'T4(ii) (object_rel_direction_medium (v1.1 floor))']; still pending or invalid: ['T4(iii)=PENDING', 'T4(iv)=PENDING'] (a FAIL there would make it outcome 2; the decision not to seal is already final))
- Action: Do not seal. Diagnose. No further automatic retraining (both stages are already redone). v1.1 stays the reference checkpoint unless the orchestrator rules otherwise.
- Diagnostic only (addendum A3.3): failed T3 statistics the old Stage-2 parent 5529a5a3 also fails in the same direction: ['count_3to4 below']; not shared: ['letter_A below', 'letter_B below', 'letter_C above']
