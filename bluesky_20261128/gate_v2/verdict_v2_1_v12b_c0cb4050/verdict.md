# Gate v2.1 verdict: v12b_c0cb4050 (2026-12-01 20:48:01 EST)

- geometry attempts for sha c0cb4050368be98e: v12b_c0cb4050 (from the ledger)
- slot attempts for sha c0cb4050368be98e: v12b_c0cb4050 (from the ledger)
- rule (addendum A3.2): the first attempt with a PASS or FAIL verdict counts; a later one only after missing or INVALID ones

- geometry attempt 1 (v12b_c0cb4050): source geom_v2_1/ 
# T4(iii) geometry non-regression, v2.1 (design 377-393 as amended by addendum A1)

- tolerances read from /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r0dev_eval/code/spatial_v2/eval_g3_gate.py: rot 0.5 deg, absrel 0.005, delta1 0.005
- rule A1.1: fail iff worse_by > a, a = min(max(tol, 2 x SE), 2 x tol); SE = bootstrap SE of the mean paired per-unit difference (10000 resamples, seed 20261201); no fallback for missing per-unit values (A1.4)
- candidate: label v12b_c0cb4050 job 178826 body gate_job_body_v2_1 bundle c0cb4050368be98e... K1 clips 53 (per-clip yes) Hab90 frames 100 (per-episode yes) heads_trained True
- v11: label v11_9d0dbf45 job 178441 body gate_job_body_v2_1 bundle 9d0dbf456b7ee47e... K1 clips 53 (per-clip yes) Hab90 frames 100 (per-episode yes) heads_trained True
- parent: label s2parent_5529a5a3 job 178400 body gate_job_body (v2) bundle 5529a5a3cf663e95... K1 clips 53 (per-clip yes) Hab90 frames 100 (per-episode no) heads_trained True

| metric | tol | candidate | v1.1 | worse by | SE (boot / analytic, n) | SE source | allowance a | verdict | parent |
|---|---:|---:|---:|---:|---|---|---:|---|---:|
| k1_rot_med_deg | 0.5 | 8.88480 | 9.05655 | -0.171753 | 0.093554 / 0.095573, n=53 | paired per-clip | 0.500000 | PASS | 9.27052 |
| k1_absrel | 0.005 | 0.11304 | 0.11421 | -0.001172 | 0.000908 / 0.000910, n=53 | paired per-clip | 0.005000 | PASS | 0.11736 |
| k1_delta1 | 0.005 | 0.89625 | 0.89479 | -0.001465 | 0.001232 / 0.001246, n=53 | paired per-clip | 0.005000 | PASS | 0.88957 |
| hab90_fovfix_absrel | 0.005 | 0.22042 | 0.21760 | +0.002820 | 0.001749 / 0.001804, n=20 | paired per-episode | 0.005000 | PASS | 0.21663 |
| hab90_fovfix_delta1 | 0.005 | 0.64533 | 0.64901 | +0.003680 | 0.004518 / 0.004646, n=20 | paired per-episode | 0.009037 | PASS | 0.65309 |

Latency (K1 batch-1 p95 ms, reported, not gated; design 389; script limit 150.0): candidate 137.84, v11 145.94, parent 139.56

T4(iii) v2.1: PASS
verdict written to /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z/geom_verdict_attempt1.json
- geometry attempt 1 (v12b_c0cb4050): PASS

# T4(iv) slot use (design 395-398)

- candidate: label v12b_c0cb4050 job 178830 bundle c0cb4050368be98e... n=1000 acc none 50.24 shuffle 48.46 drop 1.78 pp; subset sha 9c2a88dfd1fcfd16... seed 0 source bundle
- v11: label v11_9d0dbf45 job 178397 bundle 9d0dbf456b7ee47e... n=1000 acc none 43.71 shuffle 41.99 drop 1.72 pp; subset sha 9c2a88dfd1fcfd16... seed 0 source bundle
- parent: label s2parent_5529a5a3 job 178402 bundle 5529a5a3cf663e95... n=1000 acc none 42.89 shuffle 41.58 drop 1.31 pp; subset sha 9c2a88dfd1fcfd16... seed 0 source bundle

Rule: candidate drop +1.7800 >= v1.1 drop +1.7200 - 2.0 = -0.2800 -> PASS
Reported, not gated (design 397): absolute drop >= 10.0 pp: candidate +1.78 (misses), v11 +1.72 (misses), parent +1.31 (misses)
  candidate drop by split: {'r0_dev': 1.78}
  v11 drop by split: {'r0_dev': 1.72}
  parent drop by split: {'r0_dev': 1.31}

T4(iv): PASS
verdict written to /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z/slot_verdict_attempt1.json
- slot attempt 1 (v12b_c0cb4050): PASS

# Gate read-out v2.1 (design 5.4-5.5 as amended by the v2.1 addendum): candidate = v12b_c0cb4050

- scorer: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r0dev_eval/code/spatial_v2/eval_7bench_qa.py sha256 f2b13410a28ad715...
- manifest: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r0dev_eval/out/r0_dev.jsonl sha256 11b531c8bdcc579b... OK; items 2169 (expected 2169)
- composition constants vs manifest: all match the design (to 0.05); lettered 1103; counting gold outside every stratum 0.0%

## Inputs

- candidate (v12b_c0cb4050): /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z/candidate/x/out/merged_preds.jsonl | identity c0cb4050368be98e... OK | source bundle | n=2169 | re-score mismatches vs stored score: 0 | unparsed 0 | macro 49.5309 micro 50.5486
- v11 (v1.1): /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z/v11/x/out/merged_preds.jsonl | identity 9d0dbf456b7ee47e... OK | source bundle | n=2169 | re-score mismatches vs stored score: 0 | unparsed 0 | macro 44.7136 micro 43.1950
- b0 (B0): /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z/b0/x/out/merged_preds.jsonl | identity 017d6fcd99c21be1... OK | source hf_baseline | n=2169 | re-score mismatches vs stored score: 0 | unparsed 4 | macro 44.3924 micro 44.0756
- parent (Stage-2 parent (old, 5529a5a3)): /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z/parent/x/out/merged_preds.jsonl | identity 5529a5a3cf663e95... OK | source bundle | n=2169 | re-score mismatches vs stored score: 0 | unparsed 0 | macro 44.3945 micro 42.6418

## T3 habit checks (two-sided; a failure blocks the seal)

| check | statistic | band | candidate | v11 | b0 | parent |
|---|---|---|---|---|---|---|
| T3(a) | counting share {1} | 0-15 | 14.55 PASS | 0.78 PASS | 25.97 FAIL (above) | 0.78 PASS |
| T3(a) | counting share {2} | 39-69 | 55.84 PASS | 2.86 FAIL (below) | 36.88 FAIL (below) | 1.30 FAIL (below) |
| T3(a) | counting share {3-4} | 14.4-44.4 | 13.51 FAIL (below) | 0.26 FAIL (below) | 19.74 PASS | 0.00 FAIL (below) |
| T3(a) | counting share >=5 | 1.6-31.6 | 16.10 PASS | 96.10 FAIL (above) | 9.35 PASS | 97.14 FAIL (above) |
| T3(a) | counting share in no stratum | 0-15 | 0.00 PASS | 0.00 PASS | 8.05 PASS | 0.78 PASS |
| T3(b) | letter A share | 25.8-35.8 | 30.92 PASS | 39.71 FAIL (above) | 27.20 PASS | 40.07 FAIL (above) |
| T3(b) | letter B share | 25.8-35.8 | 30.37 PASS | 31.10 PASS | 43.25 FAIL (above) | 31.55 PASS |
| T3(b) | letter C share | 17.1-27.1 | 23.84 PASS | 15.78 FAIL (below) | 17.41 PASS | 13.96 FAIL (below) |
| T3(b) | letter D share | 11.3-21.3 | 14.87 PASS | 13.42 PASS | 11.79 PASS | 14.42 PASS |
| T3(b) | letters the item does not offer | 0-1 | 0.00 PASS | 0.00 PASS | 0.09 PASS | 0.00 PASS |
| T3(c) | room size (exempt; uncovered) | exempt | 10.12 EXEMPT | 10.44 EXEMPT | 14.00 EXEMPT | 11.67 EXEMPT |
| T3(d) | object size median (cm) | 26-104 | 47.70 PASS | 27.80 PASS | 52.00 PASS | 29.30 PASS |
| T3(d) | object size share < 25 cm | 6.8-36.8 | 14.68 PASS | 18.43 PASS | 24.91 PASS | 11.60 PASS |
| T3(d) | object size share >= 2 m | 1-31 | 19.11 PASS | 22.18 PASS | 11.95 PASS | 21.84 PASS |
| T3(e) | hard: front-left + front-right share | 41.3-71.3 | 63.54 PASS | 71.88 FAIL (above) | 98.44 FAIL (above) | 71.35 FAIL (above) |
| T3(e) | medium: 'back' share | 13.9-43.9 | 22.16 PASS | 25.26 PASS | 1.03 FAIL (below) | 22.16 PASS |
| T3(f) | absolute distance median (m) | 1.09-4.36 | 1.79 PASS | 1.94 PASS | 1.90 PASS | 1.38 PASS |

Inputs per check (candidate):
- T3(a) counting share {1} [design 324-331]: 14.55 -> PASS; 56/385 items (gold 0.0%); parsed-only 14.5% of 385; parsed outside every stratum 0; unparsed 0
- T3(a) counting share {2} [design 324-331]: 55.84 -> PASS; 215/385 items (gold 54.0%); parsed-only 55.8% of 385; parsed outside every stratum 0; unparsed 0
- T3(a) counting share {3-4} [design 324-331]: 13.51 -> FAIL; 52/385 items (gold 29.4%); parsed-only 13.5% of 385; parsed outside every stratum 0; unparsed 0
- T3(a) counting share >=5 [design 324-331]: 16.10 -> PASS; 62/385 items (gold 16.6%); parsed-only 16.1% of 385; parsed outside every stratum 0; unparsed 0
- T3(a) counting share in no stratum [addendum A4.6]: 0.00 -> PASS; 0/385 items (gold 0.0%): parsed outside every stratum 0 (values e.g. []), unparsed 0
- T3(b) letter A share [design 337]: 30.92 -> PASS; 341/1103 lettered items (printed center 30.8%, exact option-count rate 30.82%, gold 32.0%); parsed-only 30.9%
- T3(b) letter B share [design 337]: 30.37 -> PASS; 335/1103 lettered items (printed center 30.8%, exact option-count rate 30.82%, gold 30.2%); parsed-only 30.4%
- T3(b) letter C share [design 337]: 23.84 -> PASS; 263/1103 lettered items (printed center 22.1%, exact option-count rate 22.11%, gold 22.1%); parsed-only 23.8%
- T3(b) letter D share [design 337]: 14.87 -> PASS; 164/1103 lettered items (printed center 16.3%, exact option-count rate 16.25%, gold 15.7%); parsed-only 14.9%
- T3(b) letters the item does not offer [design 338]: 0.00 -> PASS; 0/1103 lettered items (e.g. []); parsed-only 0.00%; no letter read 0
- T3(c) room size (exempt; uncovered) [design 344]: 10.12 -> EXEMPT; predicted median m2 over 98/98 parsed (gold median 19.2); enters T4(ii)
- T3(d) object size median (cm) [design 347]: 47.70 -> PASS; median of 293/293 parsed (gold 52.0 cm)
- T3(d) object size share < 25 cm [design 348]: 14.68 -> PASS; 43/293 items (gold 21.8%); parsed-only 14.7% of 293
- T3(d) object size share >= 2 m [design 349]: 19.11 -> PASS; 56/293 items (gold 16.0%); parsed-only 19.1% of 293
- T3(e) hard: front-left + front-right share [design 353]: 63.54 -> PASS; 122/192 items (gold 56.3%); parsed-only 63.5% of 192
- T3(e) medium: 'back' share [design 354]: 22.16 -> PASS; 43/194 items (gold 28.9%); parsed-only 22.2% of 194
- T3(f) absolute distance median (m) [design 358]: 1.79 -> PASS; median of 290/290 parsed (gold 2.18 m)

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

T3 (candidate): FAIL on count_3to4 below
T3 (v11, reference reading): FAIL on count_eq2 below, count_3to4 below, count_ge5 above, letter_A above, letter_C below, hard_front above
T3 (b0, reference reading): FAIL on count_eq1 above, count_eq2 below, letter_B above, hard_front above, medium_back below
T3 (parent, reference reading): FAIL on count_eq2 below, count_3to4 below, count_ge5 above, letter_A above, letter_C below, hard_front above

## T4 (R0-dev parts)

- T4(i) gain [design 362; unchanged, addendum A2.4]: registry macro 49.5309 - v1.1 44.7136 = +4.8173 (need >= +1.0) -> PASS; unrounded +4.817246; paired SE of the macro difference 1.12 (reported, not gated)
- T4(ii) per-family non-regression [design 365-371 as amended, addendum A2.1-A2.3]: two floors per family; allowance a = min(max(m, 2 x SE), 9), m = ceil(3.7 x sqrt(80/n)), SE = bootstrap SE of the mean paired per-item difference x100 (10000 resamples, seed 20261201); room size has no B0 floor (uncovered)

| family | n | m | candidate | v1.1 | diff vs v1.1 (unrounded) | SE | a | v1.1 floor | B0 | diff vs B0 (unrounded) | SE | a | B0 floor | verdict |
|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| obj_appearance_order | 246 | 3 | 54.06 | 52.44 | +1.63 (+1.6260) | 3.51 | 7.02 | PASS | 50.00 | +4.06 (+4.0650) | 3.50 | 7.01 | PASS | PASS |
| object_abs_distance | 290 | 2 | 39.31 | 35.86 | +3.45 (+3.4483) | 2.32 | 4.65 | PASS | 34.59 | +4.72 (+4.7241) | 2.46 | 4.92 | PASS | PASS |
| object_counting | 385 | 2 | 52.75 | 15.27 | +37.48 (+37.4805) | 2.84 | 5.67 | PASS | 37.95 | +14.81 (+14.8052) | 2.42 | 4.85 | PASS | PASS |
| object_rel_direction_easy | 192 | 3 | 65.62 | 61.46 | +4.17 (+4.1667) | 4.05 | 8.10 | PASS | 55.73 | +9.90 (+9.8958) | 4.76 | 9.00 | PASS | PASS |
| object_rel_direction_hard | 192 | 3 | 40.10 | 43.23 | -3.12 (-3.1250) | 4.04 | 8.08 | PASS (below the bare margin; passes on the noise allowance) | 30.73 | +9.38 (+9.3750) | 4.51 | 9.00 | PASS | PASS |
| object_rel_direction_medium | 194 | 3 | 52.06 | 58.25 | -6.19 (-6.1856) | 4.35 | 8.71 | PASS (below the bare margin; passes on the noise allowance) | 40.72 | +11.34 (+11.3402) | 4.66 | 9.00 | PASS | PASS |
| object_rel_distance | 279 | 2 | 57.71 | 58.78 | -1.08 (-1.0753) | 2.56 | 5.11 | PASS | 53.05 | +4.66 (+4.6595) | 2.98 | 5.95 | PASS | PASS |
| object_size_estimation | 293 | 2 | 50.68 | 46.93 | +3.75 (+3.7543) | 2.45 | 4.90 | PASS | 50.65 | +0.03 (+0.0341) | 2.18 | 4.37 | PASS | PASS |
| room_size_estimation | 98 | 4 | 33.47 | 30.20 | +3.27 (+3.2653) | 3.34 | 6.68 | PASS | 46.12 | -12.65 (-12.6531) | 4.07 | 8.14 | reported only (uncovered) | PASS |

T4(ii) v2.1: PASS (the formula reproduces the design table's m for all nine families)
- Flag [design 400-401]: micro 50.5486 - B0 44.0756 = +6.4730 (macro diff +5.1385) -> no flag
- T4(iii) geometry [design 377-393 as amended, addendum A1]: PASS (/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z/geom_verdict_attempt1.json)
- T4(iv) slot use [design 395-398, unchanged]: PASS (/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z/slot_verdict_attempt1.json)

## Outcome -> action [addendum A3.1]

OUTCOME: 3 DO NOT SEAL: habit or score: T3, T4(i) or T4(ii) fails while neither T4(iii) nor T4(iv) fails (failed: ['T3 (count_3to4 below)'])
- Action: Do not seal. Diagnose. No further automatic retraining (both stages are already redone). v1.1 stays the reference checkpoint unless the orchestrator rules otherwise.
- Diagnostic only (addendum A3.3): failed T3 statistics the old Stage-2 parent 5529a5a3 also fails in the same direction: ['count_3to4 below']; not shared: []
