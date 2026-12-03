# Where the Spatial-V2 candidates lose relative-direction "medium" questions, and the cheapest change that could repair it (lane `spatial_v2_v11/diag_direction_medium`)

Lane on trinity-2-18, 2026-12-03 from 15:38 EST. Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Status file `logs/diag_dir_medium/status.txt`. Brief `briefs/brief_diag_direction_medium.md`.
- **Data.** Development data only: R0-dev's existing readings, DevDir-98's items and (as they land) its readings, the generator's item fields computed read-only on trinity-1-18, training rows files and launch records. The holdout R1-dev enters only through the aggregates printed in `logs/n3_gate/verdict_v3s_s3nn_native/20261203T203112Z/verdict.md` and `logs/v12b_native/verdict_v3n_v12b_native/20261203T063657Z/verdict.md`.
- **Constraints kept.** This lane submitted one job: a single-GPU reading of the existing checkpoint v1.1 on DevDir-98 (`general`, `--nice=50`, job 180122; §10). It trained nothing, and held, released and cancelled nothing. No Git, no deletions, no edits to other lanes' files. No development item, answer or per-item finding enters a training row, a sampling weight or a prompt rule: every fix below is a launcher setting whose value is "off" or an existing recipe's value.
- **Statistic.** Differences are a − b, ×100, with room-clustered 95% percentile intervals (rooms resampled, 10,000 draws, seed 0, the frozen read-out's draw sequence). R0-dev's direction items sit in 97 rooms.
- **Revision.** This version applies two Codex `gpt-6.2-astra` hostile reads (§11).

## Question
A frozen gate refused two Spatial-V2 question-answering candidates on the holdout. Both failed the direction-medium floor against the older checkpoint v1.1 and the matched-control condition. Against the matched control B1′ on medium the first candidate `v12b_native` is −5.27 (room SE 1.21) and the second, N3, is −4.29 (1.20); v1.1 scored 57.01 against the control's 57.08.
1. Does the development instrument DevDir-98 see what the holdout sees?
2. Where is the medium loss: which answers, which items, which stage, which layout?
3. What separates v1.1's recipe from v1.2b's in anything that touches direction questions?
4. Which change is cheapest, and what decides it?
5. What would a third look at the holdout be worth?

## Answer
1. **Not known yet whether DevDir-98 sees it.** N3's own DevDir-98 reading landed at 17:00 EST: medium 53.95 [51.19, 56.80], and the holdout's 52.79 is inside that interval (§1). The difference needs the control's primary reading (job 180099), which was still queued at 17:03 EST with a scheduler start estimate of 20:29 EST and an expected 2.75 hours, so C1 lands about 23:15 EST by that estimate, not 20:15. The pack 180105 (N2, the control after phase 1, the raw parent, `v12b_native`) is running. The reproduction rule was fixed at 15:44:45 EST, before any reading existed (§1). A detached finisher writes the family tables and the `REPRODUCED` line as readings land (§9). R0-dev cannot decide it: N3's medium difference there is +0.52 [−5.67, +6.70].
2. **Where N3's medium loss is: not known.** On R0-dev the reported N3 − B1′ accuracy, discrimination, answer-share and 14 stratum contrasts all include 0.
3. **What R0-dev does show: v1.1's medium answers vary with the question's template far more than the control's.** Gold "back" is rare when the question says "facing" and common when it says "facing away" (R0-dev 13.2% and 60.0% of medium items; DevDir-98 8.3% and 54.5%). v1.1 answers "back" on 0.8% of "facing" items and 73.8% of "facing away" items; the control on 14.0% and 38.5%. The difference in that dependence is +48.6 [+32.9, +63.3]. Of the 238 paired intervals this lane displays on R0-dev, 15 pass an approximate Bonferroni screen: 13 concern v1.1 and 2 the natively read raw Stage-2 parent; none concerns N3 against the control (§2.7). v1.1's rows carry the same skew; v1.2b's chiral labels are balanced. So v1.1's parity with the control on medium is no evidence that v1.1's recipe keeps direction skill the candidates lost, and nothing supports placing the loss "between v1.1's recipe and v1.2b's". Whether the template pattern is why v1.1's accuracy matches the control's is not established: its accuracy difference within each template is unresolved. The submitted v1.1 reading on DevDir-98 tests it (§10).
4. **Descriptive, at the nominal level only.** The native Stage-2 checkpoint N2 answers "back" more than its step-matched control on "facing" items (+11.6 [+5.4, +18.3]). Raw-trained weights answer "back" more on "facing" items when read natively than when read as trained (the same weights: +10.9 [+3.1, +18.5] for the Stage-2 parent, +8.5 [+3.8, +13.8] for v1.2b); the first candidate's excess against the control (+7.8 [+2.3, +13.9]) has a similar point estimate. On the holdout both candidates' printed back share exceeds the control's (N3 29.22%, `v12b_native` 30.05%, control 24.40%, gold 27.71%).
5. **Recipe.** v1.1 and v1.2b share code, learning rates, losses, masking 0.25, the joint clip, the vision LoRA, frames and prompts. They differ in the rows and in Stage 3's length (600 against 1,000 steps). The four factors of the built Stage-2 arms are in v1.1 too.
6. **Fixes, in priority order** (§6): (1) Stage 3 only, from N2, masking off (`S3M`, built and dry-run today, 4.9 block-hours); (2) masking off in both stages (the built N2m→N3m chain, 9.8 block-hours); (3) a no-training merge of N3's language model half-way to the control (built and dry-run today; no block time; merged-recipe claim only; slot bar at risk); (4) the other Stage-2 arms; (5) none within two days. No reading measures any arm's gain on N3's medium score and no evidence ties masking to the loss. `S3M` is first because it is the cheapest built training test; the merge costs less but carries a claim restriction.
7. **A third look.** Under the brief's premise (the fix's true mean gain on the holdout's medium is x, no other family moves, floor 54.15) a new checkpoint passes the two failed conditions with probability 0.70 / 0.91 / 0.99 for x = 2 / 3 / 4. No calibrated probability exists. A sensitivity scenario that re-draws the other families, lets x carry its error and discounts selection gives 0.31 / 0.46 / 0.60, and a checkpoint with no true medium effect passes these two simulated conditions with probability 0.063 (§7).

## 1. Does DevDir-98 see what the holdout sees
**Rule, fixed 15:44:45 EST before any DevDir-98 reading existed** (`REPRODUCTION_RULE` line). Per cell, d is the DevDir-98 family difference against B1′ primary with its interval [lo, hi] and SE; h and its SE are the verdict's printed numbers; a cell is COMPAT iff |d − h| ≤ 1.96 × √(SE_d² + SE_h²).

| cell | holdout h (room SE) | REPRODUCED iff |
|---|---|---|
| C1 N3 medium | −4.29 (1.20) | hi < 0 and COMPAT |
| C2 `v12b_native` medium | −5.27 (1.21) | hi < 0 and COMPAT |
| C3 `v12b_native` easy | −4.37 (1.66) | hi < 0 and COMPAT |
| C4 `v12b_native` hard | −5.28 (1.71) | hi < 0 and COMPAT |
| C5 N3 easy (repair) | −0.15 (1.36) | COMPAT and d ≥ −2.0 |
| C6 N3 hard (repair) | −0.98 (1.51) | COMPAT and d ≥ −2.0 |

Overall YES iff C1, C2, C5 and C6 are REPRODUCED; NO iff C1 is not COMPAT; PARTLY otherwise. C3 and C4 are reported and do not enter the overall line, so a YES speaks for the medium deficit of both candidates and N3's easy and hard, not for the first candidate's easy and hard. The −2.0 is the family floor of `N3_WEAK_CLAIM_SCREEN_RULING`.

**COMPAT is two-sided.** A NO can mean a smaller or absent development deficit, or a larger one; each cell line prints which. A NO, or a PARTLY that a read cell already fixes, is final with C2 unread. While an unread pair can still change the overall verdict, the line carries the keyword `REPRODUCED_SO_FAR`.

**What the label does not say.** A NO with a smaller deficit says the two measured deficits differ beyond both sampling errors. Development data can still show a fix improving medium if C1's own interval lies below 0; if it includes 0, development data cannot show a repair. §5 therefore branches on C1's interval, not on the label. DevDir-98 has 97 development rooms against the holdout's 58, the same generator, cap (multiplier 12) and frame layout; 28 generated items identical to R0-dev items were removed.

**Projected resolution** (R0-dev's measured SEs scaled by √(194/2,263) and by the 1.15 the holdout's printed SEs add at this density): SE of the medium difference about 1.1; of the back share on "facing" items about 1.3; on "facing away" items about 1.5; of the back-against-side d′ about 0.07. Every difference prints its own interval.

**N3's own DevDir-98 reading** (landed 17:00 EST; `logs/diag_dir_medium/readouts.md` version 1; the control is unread, so nothing here is a difference):
- **Scores.** Easy 64.17 [61.21, 67.14], medium 53.95 [51.19, 56.80], hard 43.76 [41.09, 46.50] on 6,782 items in 97 rooms. The holdout's printed N3 medium, 52.79, is inside the medium interval.
- **Medium answers.** Back on 27.2% [25.2, 29.3] of items (gold 25.9%): 18.8% [16.6, 21.0] of "facing" items (gold 8.3%) and 41.0% [37.6, 44.4] of "facing away" items (gold 54.5%); template dependence +22.2 [+18.3, +26.2] against gold's +46.2. Back-against-side d′ 1.014 [0.868, 1.165]; left-against-right d′ 0.827 [0.658, 1.007]. Gold left is answered left / right / back on 50.2 / 33.6 / 16.2%, gold right on 22.7 / 57.6 / 19.6%, gold back on 22.9 / 23.2 / 53.8%.
- **By stratum** (N3 alone: item difficulty, not a located loss). Accuracy is 63.1 [59.1, 66.9] where the facing object and the target are nearest and 47.3 [43.6, 51.1] where they are farthest; 61.1 [57.6, 64.7] where the two share a shown frame and 49.3 [46.1, 52.6] where they never do; 56.0 [53.0, 59.2] where all three objects are seen and 44.6 [39.7, 49.5] where one is in no shown frame. Whether the control shows the same gradients is what C1's stratum table reads.
- **What C1 needs.** At the projected paired SE of 1.1, C1's interval excludes 0 if the control reads about 56.1 or more on DevDir-98 medium, and equals the holdout's −4.29 at about 58.2. The control read 57.08 on the holdout and 55.15 on R0-dev.

**R0-dev, for reference** (`logs/diag_dir_medium/r0dev_medium.md` §1):

| contrast | easy | medium | hard | direction mean |
|---|---|---|---|---|
| N3 − B1′ | −5.21 [−12.50, +2.06] | +0.52 [−5.67, +6.70] | +8.33 [+1.56, +15.10] | +1.21 [−2.95, +5.39] |
| `v12b_native` − B1′ | −6.77 [−14.06, +0.52] | −7.22 [−13.40, −1.03] | +1.56 [−4.69, +7.81] | −4.14 [−7.94, −0.33] |
| N2 − B1′ phase 1 | +0.00 [−7.73, +7.81] | −2.06 [−9.28, +5.15] | −0.52 [−8.76, +7.73] | −0.86 [−5.33, +3.48] |
| raw parent (read natively) − B1′ phase 1 | +0.00 [−7.81, +7.73] | −7.22 [−13.92, −0.52] | −4.17 [−11.58, +3.61] | −3.79 [−7.95, +0.37] |
| v1.1 (read as trained) − B1′ | −8.33 [−16.49, −0.52] | +3.09 [−6.19, +12.37] | +2.08 [−6.25, +10.42] | −1.05 [−6.40, +4.13] |

The point estimates of what native training did for medium differ between the two sets: N3 − `v12b_native` is +7.73 [+1.03, +14.43] on R0-dev and +0.98 on the holdout (52.79 − 51.81; no interval for the cross-set difference). DevDir-98 reads that contrast at a projected SE of about 1.

**A control-free indication, fixed at 17:07 EST before any DevDir-98 reading of `v12b_native` existed** (`LAYOUT_GAIN` line; not a cell of the rule, decides nothing). The two verdicts' printed differences against the control give, for N3 − `v12b_native` on the holdout, easy +4.22, medium +0.98, hard +4.30 (no SE printed; the subtraction assumes both verdicts used the same control reading, which the medium scores confirm). Native training repaired easy and hard there and not medium: the medium gain minus the mean of the easy and hard gains is −3.28. On R0-dev the same quantity is +3.57 (easy +1.56, medium +7.73, hard +6.77). On DevDir-98 the label is HOLDOUT_LIKE iff that quantity's interval lies below 0, R0DEV_LIKE iff above 0, UNRESOLVED otherwise. It needs N3 and `v12b_native` only, so it lands with the pack, hours before C1.

## 2. Where the medium loss is (R0-dev, 194 medium items; `logs/diag_dir_medium/r0dev_medium.md`)
### 2.1 Gold by answered (counts; the report prints each row share with its interval)
| reading | accuracy | gold left → left / right / back | gold right → left / right / back | gold back → left / right / back | answered back |
|---|---:|---|---|---|---:|
| B1′ | 55.15 | 38 / 22 / 9 | 20 / 42 / 7 | 17 / 12 / 27 | 22.2% |
| N3 | 55.67 | 35 / 23 / 11 | 16 / 44 / 9 | 15 / 12 / 29 | 25.3% |
| `v12b_native` | 47.94 | 30 / 24 / 15 | 20 / 39 / 10 | 16 / 16 / 24 | 25.3% |
| v1.1 | 58.25 | 43 / 23 / 3 | 21 / 36 / 12 | 12 / 10 / 34 | 25.3% |
| N2 | 53.61 | 30 / 20 / 19 | 12 / 41 / 16 | 10 / 13 / 33 | 35.1% |
| raw parent, native | 48.45 | 29 / 19 / 21 | 15 / 32 / 22 | 11 / 12 / 33 | 39.2% |
| B1′ phase 1 | 55.67 | 36 / 20 / 13 | 15 / 42 / 12 | 11 / 15 / 30 | 28.4% |

Gold: left 69, right 69, back 56 (28.9%).

### 2.2 A shifted answer habit or lost discrimination
Quantities (`stage/diag_dir_medium/medium_lib.py`): back-against-side d′ and left-against-right d′ (discrimination); the share answered "back" and the left-minus-right share (habit, no model needed). Labels carry the sign of every resolved change. The criteria c are printed and do not enter the label, because added noise alone moves c. The left-against-right d′ is conditional on a side being answered; the unconditional "gold side answered with the other side" is printed beside it.

| pair | accuracy | back-against-side d′ | left-against-right d′ | share answered back | label |
|---|---|---|---|---|---|
| N3 − B1′ | +0.52 [−5.67, +6.70] | −0.048 [−0.460, +0.361] | +0.084 [−0.388, +0.570] | +3.09 [−2.58, +9.28] | NEITHER_RESOLVED |
| `v12b_native` − B1′ | −7.22 [−13.40, −1.03] | −0.420 [−0.805, −0.068] | −0.246 [−0.766, +0.264] | +3.09 [−2.06, +8.25] | LOST_DISCRIMINATION |
| N2 − B1′ phase 1 | −2.06 [−9.28, +5.15] | −0.112 [−0.504, +0.298] | +0.004 [−0.548, +0.585] | +6.70 [+1.03, +12.37] | SHIFTED_HABIT |
| raw parent − B1′ phase 1 | −7.22 [−13.92, −0.52] | −0.284 [−0.690, +0.135] | −0.266 [−0.843, +0.290] | +10.82 [+5.15, +16.49] | SHIFTED_HABIT |

With 194 items a d′ loss of 0.3 is inside every interval: "no discrimination measure excludes 0" is absence of evidence. None of the quantities behind these labels passes §2.7's screen.

### 2.3 The template
| reading | answered back on "facing" (129 items; gold 13.2%) | on "facing away" (65; gold 60.0%) | away − facing | "facing" gold-side items answered back |
|---|---:|---:|---|---:|
| B1′ | 14.0 | 38.5 | +24.5 [+11.1, +38.7] | 9.8 |
| N3 | 17.1 | 41.5 | +24.5 [+11.7, +38.0] | 12.5 |
| `v12b_native` | 21.7 | 32.3 | +10.6 [−3.5, +25.6] | 17.0 |
| v1.2b read as trained | 13.2 | 40.0 | +26.8 [+14.3, +39.2] | 7.1 |
| v1.1 | 0.8 | 73.8 | +73.1 [+61.9, +83.6] | 0.0 |
| v1.1's Stage-2 parent | 2.3 | 61.5 | +59.2 [+47.4, +70.8] | 1.8 |
| B1′ phase 1 | 18.6 | 47.7 | +29.1 [+14.4, +44.3] | 15.2 |
| N2 | 30.2 | 44.6 | +14.4 [−0.4, +29.9] | 26.8 |
| raw parent, native | 34.1 | 49.2 | +15.1 [−0.4, +30.8] | 30.4 |
| raw parent read as trained | 23.3 | 49.2 | — | — |
| half-way merge of v1.2b, native | 13.2 | 36.9 | +23.7 [+10.4, +37.7] | 8.0 |
| plain backbone B0 | 0.8 | 1.5 | +0.8 [−2.2, +4.7] | 0.9 |

| pair | back share on "facing" | on "facing away" | overall | descriptive / pattern label |
|---|---|---|---|---|
| N3 − B1′ | +3.1 [−3.8, +10.4] | +3.1 [−6.3, +12.7] | +3.1 [−2.6, +9.3] | NOT_RESOLVED / NO_PATTERN |
| `v12b_native` − B1′ | +7.8 [+2.3, +13.9] | −6.2 [−15.7, +3.1] | +3.1 [−2.1, +8.2] | NOT_RESOLVED / NO_PATTERN |
| N2 − B1′ phase 1 | +11.6 [+5.4, +18.3] | −3.1 [−14.5, +8.2] | +6.7 [+1.0, +12.4] | OVER_BACK_HABIT / NO_PATTERN |
| raw parent (native) − B1′ phase 1 | +15.5 [+8.1, +23.3] | +1.5 [−8.5, +11.3] | +10.8 [+5.2, +16.5] | OVER_BACK_HABIT / NO_PATTERN |
| raw parent (as trained) − B1′ phase 1 | +4.7 [−3.0, +12.5] | +1.5 [−10.2, +13.2] | — | crosses reading layouts |
| v1.1 − B1′ | −13.2 [−18.9, −7.9] | +35.4 [+20.6, +49.2] | +3.1 [−3.6, +9.8] | REVERSED |
| raw parent: native − as trained (same weights) | +10.9 [+3.1, +18.5] | +0.0 [−7.6, +7.5] | — | reading layout |
| v1.2b: native − as trained (same weights) | +8.5 [+3.8, +13.8] | −7.7 [−19.0, +3.5] | — | reading layout |
| half-way merge − `v12b_native` | −8.5 [−14.4, −3.3] | +4.6 [−3.1, +12.5] | — | |

- **v1.1.** Its answers vary by template (0.8% and 73.8%; gold itself varies by template). Its accuracy on "facing away" items is 63.1% [50.0, 75.4]; "always back" scores 60.0% on those items. Against the control its accuracy differs by +1.6 [−9.5, +12.5] on "facing" and +6.2 [−11.4, +23.2] on "facing away" items: unresolved. The comparison is v1.1 read as trained (raw layout, 600 Stage-3 steps, its own rows) against the control read natively, so it supports the answer pattern, not a cause of the parity. The hard family repeats the pattern (back-half share, v1.1 − control: −31.4 [−39.7, −23.4] on "facing", dependence +38.4 [+24.6, +52.4]). v1.1's printed holdout back share (27.33%) matches what 0.8% and 73.8% give at the generator's 35% to 38% "facing away" share (26.4% to 28.5%).
- **Stage 2.** N2 is trained and read on the native layout, so its +11.6 on "facing" items is not a reading effect. The raw parent's +15.5 is read natively; read as trained it is +4.7 [−3.0, +12.5] across reading layouts. From the end of Stage 2 to the end, each chain against its own control, the "facing" excess changes by −8.5 [−18.5, +1.4] (native) and −7.8 [−15.3, −0.0] (raw-trained).
- **The first candidate.** Its "facing" excess against the control (+7.8) and what native reading adds to v1.2b's own weights (+8.5 [+3.8, +13.8]) have similar point estimates; read as trained, v1.2b answers "back" on 13.2% of "facing" items, the control on 14.0%.
- **Two rules; they name answer patterns, not causes.** Two different faults both raise the back share on "facing" items and lower the template dependence. On DevDir-98's own item set two synthetic observers produce different patterns: a widened back sector raises the back share everywhere, pure angle noise raises it on "facing" items and lowers it on "facing away" items. The descriptive label (OVER_BACK_HABIT, NOISE_LIKE, REVERSED, NOT_RESOLVED; 95% intervals) was fixed at 16:05 EST. The pattern label was added at 16:18 EST and made exclusive at 16:30 EST after the cross-checks: with simultaneous 98.33% intervals over three quantities, predicate H holds iff the back share is up on "facing" items and overall and has not fallen by 2.0 on "facing away" items (half of N3's printed back-share excess on the holdout, 4.82, rounded down to 0.5), predicate N iff it is up on "facing" and down on "facing away" items; the labels are HABIT_PATTERN, NOISE_PATTERN, BOTH_PATTERNS and NO_PATTERN (`analyze.py selftest`, 23/23). All of this was fixed before any DevDir-98 model prediction existed, and after R0-dev's results, DevDir-98's gold frequencies by template and synthetic trials on its item set were in view. An always-back checkpoint reads HABIT_PATTERN, and a noise-like pattern does not exclude an effect of any training setting. On R0-dev no labelled control pair meets either predicate.

### 2.4 Item strata
Fourteen stratifications by the generator's own fields, each with one contrast fixed in advance, and three object-label tests (permutation of eligible items within rooms): 17 tests per pair, Bonferroni level 99.71% within a pair (`medium_lib.strata`). Fields: gold answer; template; |angle| of the target from the facing direction; margin to the nearest answer boundary (the generator keeps every medium item at least 15° away); the three pairwise distances; visibility of each object in the 16 shown frames; facing object and target together in a frame; all three together; the three objects' largest box sides; the answer from the shown cameras' own position. On R0-dev, 42 contrasts were run over three pairs: none excludes 0 for N3 − B1′ or `v12b_native` − B1′, one does at the nominal level for v1.1 − B1′, none at the within-pair Bonferroni level; no object label reaches 20 medium items, so the nine label tests were not run. R0-dev shows no stratum; DevDir-98 has 12 times the items.

### 2.5 Stage and layout (medium accuracy)
| contrast | medium |
|---|---|
| raw parent − B1′ phase 1 (end of raw Stage 2, read natively) | −7.22 [−13.92, −0.52] |
| `v12b_native` − raw parent (raw Stage 3, both read natively) | −0.52 [−6.70, +5.67] |
| N2 − B1′ phase 1 (end of native Stage 2) | −2.06 [−9.28, +5.15] |
| N3 − N2 (native Stage 3) | +2.06 [−5.15, +9.28] |
| B1′ − B1′ phase 1 (the control's phase 2) | −0.52 [−6.70, +5.67] |
| N2 − raw parent (training layout, end of Stage 2) | +5.15 [−1.03, +11.34] |
| N3 − `v12b_native` (training layout, end of Stage 3) | +7.73 [+1.03, +14.43] |
| `v12b_native` − v1.2b as trained (reading layout) | −4.12 [−10.31, +2.06] |
| (N3 − B1′) − (N2 − B1′ phase 1) | +2.58 [−6.19, +11.34] |

The raw-trained chain, read natively, shows the medium gap at the end of Stage 2. The native chain's gap is unresolved at both stages. B0, a proxy for the start of Stage 2 (Stage 1B trains only the geometry front end and heads), answers "back" on 1% of medium items.

### 2.6 Merges, slot and wrong-scene readings (medium; all on v1.2b's weights unless N3 is named)
| contrast | medium | note |
|---|---|---|
| whole language model half-way to B1′, read natively − `v12b_native` | +9.79 [+4.12, +15.46] | |
| the same, read as trained − v1.2b as trained | +4.64 [−1.55, +10.82] | not resolved |
| lower half half-way with B1′'s top − B1′'s top alone (raw reading) | +6.19 [+1.02, +11.86] | the control's top layers in both |
| embeddings + layers 0–23 half-way, v1.2b's own top − v1.2b (raw) | +3.61 [−2.06, +9.28] | not resolved |
| embeddings half-way; layers 8–15 half-way (raw) | −1.55 [−3.61, +0.00]; −1.55 [−5.67, +2.06] | layers 0–7 and 16–23: jobs 180035 and 180057 pending |
| B1′ in layers 24–31 and head only (raw) | −1.03 [−4.12, +1.55] | |
| v1.2b's non-LM weights under B1′'s language model | +1.03 [−1.55, +3.61] | includes 0 |
| another room's geometry: N3; `v12b_native` | −1.03 [−4.12, +1.55]; +1.03 [−1.03, +3.09] | answers changed 4.6% [1.5, 8.2]; 2.6% [0.5, 5.2] |
| slot shuffle, N3 (87 medium items) | +2.30 [−2.17, +6.98] | answers changed 4.6% [1.1, 9.4] |
| slot stream removed, `v12b_native` (87 items) | +2.30 [+0.00, +5.88] | answers changed 2.3% [0.0, 5.9] |

The native whole-language-model merge improved v1.2b's R0-dev medium by 9.79 points. Whether the gain grows with the breadth of the merge is unresolved. No merge of N3 has been read, so where N3's loss sits is open. Interventions on the geometry stream changed 2% to 5% of medium answers in these samples (upper interval ends 5% to 9%).

### 2.7 How many intervals, and which pass a screen
`logs/diag_dir_medium/r0dev_medium.md` §5b lists every estimate with its SE. R0-dev displays 196 paired habit, discrimination and template intervals (seven pairs, 28 quantities each) and 42 stratum contrasts: 238, not counting stage, merge and stratum-level intervals. The quantities overlap, so the screen is approximate: |estimate / SE| > 3.71 (two-sided 0.05 / 238). Fifteen pass.
- Thirteen concern v1.1: its template dependence against the control (+48.6, 6.2 SEs), against N3 (−48.6 for N3 − v1.1, 7.6) and against v1.2b read as trained (−46.2, 7.0), and its back shares by template, with the matching gold-back and gold-side rates, against the same three.
- Two concern the natively read raw parent against B1′ phase 1: back share on "facing" items (+15.5, 4.0 SEs) and "facing" gold-side items answered back (+15.2, 3.7).
- None concerns N3 against the control. N2's "facing" excess (3.6 SEs), the first candidate's (2.6) and its d′ (2.3) and the half-way merge's medium gain (3.4) do not pass.

The template analysis was conceived today after R0-dev's readings were in view, and several diagnoses have opened R0-dev per item. Its test is DevDir-98.

## 3. Recipe: v1.1 against v1.2b
Sources: the launch tables `logs/s2_v12_lm_submit.txt` (jobs 177941 and 178405) and `logs/s3_v12b_cov_submit.txt` (178221 and 178629), read by this lane; rows counted by this lane on `stage/debug_s3_qa_gap/e05/e05_v2_all_verified.jsonl` and `stage/e05_v3n/final_r2/e05_v3n_r2_s2_nodt.jsonl`. A read-only Opus subagent compiled the first comparison from the records; the rows and the launch tables were then checked directly.

| | v1.1 | v1.2b (N2/N3: the same with `VIS_LAYOUT=native`) |
|---|---|---|
| rows | `e05_v2_all_verified.jsonl`, 5,476 (Stage 3 drops the dev_twins rows: 4,641) | `e05_v3n_r2`, 7,289 in both stages |
| chiral "toward" rows: front / right / left / back | 561: 308 / 123 / 103 / 27 | 460: 115 each |
| chiral "away" rows: back / left / right / front | 546: 308 / 109 / 100 / 29 | 447: 112 / 112 / 112 / 111 |
| lettered direction rows | none | 464 `mc_rel_direction`, four options, "toward" only |
| three-option left / right / back rows | none | none |
| chiral label sectors | front ≤ 30°, sides 60–120°, back ≥ 150° | the same |
| Stage 3 steps | 600 | 1,000 |
| learning rates | LM 2e-6; Stage 2 front end 1e-5, heads 1e-4; Stage 3 3e-6, 5e-5 | the same |
| masking, clip, losses, LoRA, frames | 0.25; one joint clip 1.0; `l_lm`, `l_geo`, 0.5 `l_qmg`, 0.3 `l_zhi`, SF2 (Stage 2), 0.2 `l_aux_slot` and 25% replay (Stage 3); rank-16 vision LoRA; 16 views with the row's 6 contact frames | the same |
| trained modules | whole language model, geometry front end, heads, vision LoRA; base vision frozen | the same |
| prompt and target (the subagent's read of `stage2_data.py`; this lane spot-checked lines 462–465 and 505–594 of `stage/s2_v12_prep/code_v11_tar/spatial_v2/stage2_data.py`) | one user turn, "Frame indices …" then the row's prompt; target `<answer>…</answer>`; word answers only | the same code; letter targets for the lettered rows |

- The Stage-2 rates are the launcher's defaults as the launch table records them (`logs/s2_v12_lm_submit.txt` line 30: `FRONTEND_LR 1e-5`, `HEAD_LR 1e-4`); `reports/design_direction_causal_test.md` §11 finding 2 found the same. The 3e-6 and 5e-5 in `reports/diag_direction_deficit.md` §4 are Stage 3's values.
- Direction rows: the chiral counts and composition changed and 464 lettered rows were added; v1.2b's chiral labels are balanced. v1.1's rows pair "away" with "back" (308 of 546) and "toward" with "front" (308 of 561), the skew its answers show.
- The control trains on v1.2b's rows with no masking, no geometry losses and its own clip; its template dependence on R0-dev is +24.5.
- Both Spatial-V2 lineages used masking 0.25, and a masked sample still carries image information through the slots. Nothing here ties masking to the medium loss; the mask-off arms are tests, not a diagnosis.

## 4. Rejected explanations
| explanation | status and evidence |
|---|---|
| v1.1's parity shows its recipe keeps direction skill | rejected as an inference: v1.1's medium answers vary by template (+48.6 [+32.9, +63.3] against the control); its within-template accuracy differences are unresolved |
| a recipe setting that v1.1 lacks | none exists: only the rows and Stage 3's length differ |
| the geometry stream's content drives medium answers | not supported: 2% to 5% of answers changed (upper ends 5% to 9%) |
| v1.2b's non-LM weights | not supported: +1.03 [−1.55, +3.61] under the control's language model |
| the top eight layers (v1.2b) | not supported: −1.03 [−4.12, +1.55] |
| a left/right handedness habit | not supported: left-minus-right share −6.19 [−19.07, +6.70] (N3), −6.19 [−19.59, +7.73] (`v12b_native`) |
| an item stratum carries it | not shown on R0-dev (0 of 14 contrasts for either candidate); DevDir-98 pending |
| the training layout | open for medium: +7.73 [+1.03, +14.43] on R0-dev, +0.98 on the holdout |
| masking installs a back habit | untested: no otherwise matched mask-off Spatial-V2 arm has been read |

## 5. What tonight's DevDir-98 lines decide (branches fixed before any DevDir-98 model prediction)
| step | read | outcome | consequence |
|---|---|---|---|
| 1 | C1's own interval: N3 − B1′ primary on medium | hi < 0 | a development deficit exists, whatever `REPRODUCED` says about its size against the holdout: the arms of §6 have something to repair. If the deficit is smaller than 2.0, §6's ADVANCE threshold cannot be met by repairing it and the orchestrator restates the rule first |
| | | hi ≥ 0 | defer: no arm is trained on development evidence; the question goes to the user with §7 |
| 2 | a preference between ranks 1 and 2, not a finding | N2 − B1′ phase 1 on medium ≤ −2.0 with hi < 0, and the `STAGE` interval includes 0 | the two-stage mask-off chain first |
| | | anything else | `S3M` first |

The `TEMPLATE_HABIT` pattern labels, the `MECHANISM` labels and the `SCREEN` line are reported and change no order. The −2.0 is half of the holdout's printed −4.29, rounded down to 0.5. An interval that includes 0 does not show that a gap is stable; step 2 only chooses which of two built tests runs first.

## 6. Fixes, in priority order
This is a priority among eligible experiments, not a ranking of measured gains: no reading measures any arm's gain on N3's medium score.

| rank | fix | measured context | cost | risk elsewhere |
|---|---|---|---|---|
| 1 | **`S3M`: Stage 3 only, from N2, masking off** (`WHOLE_VIS_MASK_PROB=1e-9`; every other setting N3's) | none; the cheapest built training test | 4.9 block-hours, then four 1-GPU readings (R0-dev, wrong scene and slot on `advanced`, about 0.6 GPU-hours each; DevDir-98 on `general`, 1.8) | slot use (masking removes the visual prefix on masked samples; N3's slot drop is +1.20 [+0.03, +2.39] against the bar −0.28); room size and the metric families |
| 2 | **masking off in both stages** (N2m → N3m, built: `stage/dir_causal/train/arms/submit_s2dc_M_nat1000.sh`, `stage/diag_direction/fix/fill_n3m.sh`) | none | 9.8 block-hours and the same readings | as 1, stronger |
| 3 | **no training: N3's language model half-way to B1′** (built and dry-run today) | the analogue on v1.2b, read natively, gained +9.79 [+4.12, +15.46] on R0-dev medium (3.4 SEs) | no block time: one CPU merge job (about 20 min) and three readings | the merged-recipe sentence only (`MERGE_CLAIM_RULING`); the analogue failed the slot bar (−0.35 [−1.45, +0.74] against −0.28); geometry check unknown; needs a ruling |
| 4 | the other built Stage-2 arms (geometry losses detached, separate clips, LoRA frozen) | none | 9.8 block-hours each with a Stage 3 | G: slot use |
| 5 | none within two days | | | holds if step 1 of §5 defers, or if neither of ranks 1 and 2 meets the threshold below |

**Could a narrower merge keep the slot use?** No existing reading supports one. On v1.2b read as trained: whole language model +4.64 [−1.55, +10.82], the lower half under v1.2b's top +3.61 [−2.06, +9.28], embeddings −1.55, layers 8–15 −1.55; no narrow member has a resolved medium gain. The lower layers are the ones the slot pathway reads and writes (the L8 grounder, the taps and cross-attention at 16 and 24). The available slot reading, with an interval of about ±1.1 points on 1,000 items, does not rank merge members by slot use.

**Decision rule for any fix F, fixed now.** Precondition: step 1 of §5 lets the arms go ahead. F is read natively on DevDir-98 and R0-dev.
- **ADVANCE** (a request for the user's decision on a third look) iff all hold: F − N3 on medium ≥ +2.0 with lo > 0; F − B1′ direction mean ≥ −1.0 with no family below −2.0 (`N3_WEAK_CLAIM_SCREEN_RULING` (b)); on R0-dev the paired macro against B1′ ≥ −0.50 with every habit band and the slot bar passing (the same ruling's (a)).
- **NOT_THIS** iff F − N3 on medium has hi < +2.0. **INCONCLUSIVE** otherwise.
- The +2.0 and the −2.0 are decision thresholds taken from the holdout verdict's printed numbers (shortfall against the floor 4.22 − 2.86 = 1.36, rounded up to 0.5 with one half-point for transfer). No recipe number comes from a development or holdout score: the masking value is "off", 1e-9 is the built off setting, and the merge dose 0.5 is the F1 family's.

**Built today: `S3M`.** `stage/diag_dir_medium/fix/submit_s3m_from_n2_native.sh` (sha256 `a3e85cab…`), generated by `make_s3m_from_n2.py` from the script that trained N3 from N2 (`stage/qa_native_retrain/chain/submit_s3_after_s2n_native_v4_filled.sh`, pinned), six counted changes (`submit_s3m_from_n2_native.vs_n3_filled.diff`): one training setting (masking off) and run id, output and live-log prefixes, job name, `--hold`, submit gate. No code change: tar `f5native_v4qnr` `98315bb2…`. The Stage-3 launcher passes `WHOLE_VIS_MASK_PROB` to `--whole-vis-mask-prob` unchanged and the trainer sets the model's probability from it (`stage/diag_direction/fix/unit_check_nomask_1.out`, 17/17). Dry run `SELFCHECK_PASS` at 16:01 EST (prefixes empty, no job created). After the run, `config_summary.json` must record 1e-09.
- Submit (orchestrator only, after the 4-GPU block is granted): `timeout 150 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'MODE=submit S3M_OK_TO_TRAIN=1 bash -s' < /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/diag_dir_medium/fix/submit_s3m_from_n2_native.sh`
- Queue `advanced` / `adv_4gpu_qos`, 4 GPUs, submitted held, limit 06:00, expected 4 h 54 min (N3's measured time). Output `gs://cmu-gpucloud-jjyeung/spatial_v2/diag_dir_medium_20261203/s3m_from_n2_native`.
- **Its DevDir-98 reading is built and tested** (16:40 EST): `stage/diag_dir_medium/fix/fill_s3m_reading.sh` with the templates in `stage/diag_dir_medium/fix/read_templates/`, generated by `make_s3m_reading.py` from the pinned templates and fill script that read N3 (protocol unchanged; new prefixes `…/diag_dir_medium_20261203/eval_devdir98/s3m_native`, job name `a15_dd98_s3m`). Test with N3's bundle as a stand-in: refused without `S3M_FILL_TEST=1`; with it, the dry script alone was filled and dry-run (bundle metadata OK, prefixes empty 2/2, `DRYRUN_CHECK PASS dd98_s3m_native`; no submit script written, no job created; `fill_s3m_reading.test.out`). After `S3M` trains: `bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/diag_dir_medium/fix/fill_s3m_reading.sh gs://cmu-gpucloud-jjyeung/spatial_v2/diag_dir_medium_20261203/s3m_from_n2_native/consolidated_bundle <weights sha256>`; it prints the submit command and never submits.
- **The rule's DevDir-98 clauses are executable**: `python -B -I stage/diag_dir_medium/fix/fix_rule.py OUT.md F=<fix merged_preds.jsonl> n3=<N3's> b1p_primary=<control's>` prints `FIX_RULE DEFER | NOT_THIS | DD98_CLAUSES_PASS | INCONCLUSIVE` (self-test 4/4 on synthetic readings).
- **Its R0-dev, wrong-scene and slot readings are built and tested** (16:47 EST): `stage/diag_dir_medium/fix/eval_s3m/`, generated by `make_s3m_evals.py` from lane `qa_native_retrain`'s 13 pinned files with one mechanical map (names `s3nn` → `s3m`; outputs under `…/diag_dir_medium_20261203/eval_r0dev/s3m_native`, `…/eval_r0dev/s3m_native_wrongscene` and `…/slot_diag/s3m_native/slot`; this lane's directories; N3's and N2's bundles refused; code tars and protocol unchanged; counts in `eval_s3m/DERIVATION.txt`). Test: the source lane's own self-check, derived the same way, 70 checks ok and 0 failed, `SELFCHECK_PASS eval_dry_standin` with the three stand-in dry runs `EVAL_DRY_PASS` (`stage/diag_dir_medium/fix/selfcheck_eval_s3m.out`; no job created). After `S3M` trains: `bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/diag_dir_medium/fix/eval_s3m/fill_eval_scripts.sh gs://cmu-gpucloud-jjyeung/spatial_v2/diag_dir_medium_20261203/s3m_from_n2_native/consolidated_bundle <weights sha256>`; it prints three submit commands (`advanced`, 1 GPU each) and never submits.
- **Not built**: the read-out that turns `S3M`'s R0-dev and slot readings into the rule's R0-dev clauses (paired macro, habit bands, slot bar). The N3 screen's tool `stage/qa_n3_eval/readout_n3.py` (`r0 <dir> <sha>`, `slot <dir> <sha> <r0 preds>`) takes a directory and a weights sha and prints N3's labels; this lane has not run it on anything.

**Built today: the N3 half-way merge job.** `stage/diag_dir_medium/merge/merge_job_n3_submit.sh` (sha256 `8d0db53d…`), generated by `make_merge_job_n3.py` from the F1 merge family's pinned job and payload: parent N3 `e58af63c…`, new prefixes, job name, and the family's reproduction of v1.2b's bundle replaced by one log line (`merge_payload_n3.vs_fam.diff`). Dry run `DRYRUN_CHECK PASS` at 16:15 EST (test-only on `preempt`, no job created); this lane listed the output prefix and found it empty, and the payload checks it again at run time.
- Submit (orchestrator only, after a ruling for a merged candidate): `timeout 120 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'MODE=submit FM_MEMBERS="n3m05=interp:0.5" FM_TAG=A bash -s' < /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/diag_dir_medium/merge/merge_job_n3_submit.sh`
- Queue `preempt`, CPU only, limit 04:00. A scheduler dry run proves none of: the tool's key mapping on a native-layout bundle (it fails closed), byte-for-byte reproducibility (the golden hash belonged to v1.2b; input pins, key checks and the untouched-tensor comparison remain), accuracy, slot retention. The dry wrapper ignores the test-only exit code, and the payload still reserves 44 GB for the skipped reproduction. The merged bundle's readings are not built.

## 7. What a third look at the holdout would be worth
`stage/diag_dir_medium/third_look.py` (`logs/diag_dir_medium/third_look.md`); inputs are the two verdicts' printed aggregates and stated assumptions; 2,000,000 draws. A third look means a new checkpoint: re-reading N3's own predictions reproduces the refusal.
- **Conditions covered: only the two that failed.** The medium floor against v1.1 needs 57.01 − a, a = min(max(1, 2 × SE), 9): 54.15 at N3's SE 1.43, 54.51 at SE 1.25 (`v12b_native`'s); N3 has 52.79. The matched control needs every lower bound above −2.0; without room size N3's are −2.059 (macro) and −2.075 (micro), and with room size the micro bound is −1.966. The habit bands, the gain, the geometry and the slot checks must pass again too.
- **The brief's premise** (the fix's true mean gain on the holdout's medium is x; the simulated measured gain has SE 1.20; no other family moves; floor 54.15): **0.70 / 0.91 / 0.99** for x = 2 / 3 / 4.
- **No calibrated probability exists.** The sensitivity scenarios below add noise the premise leaves out, with stand-ins: the verdict's SEs of N3 − B1′ stand for the unprinted SE of a difference between two Spatial-V2 checkpoints; families are drawn independently although they share rooms; N3's bound widths are kept; the floor's SE is drawn between the two candidates' printed values; the selection discount is a prior, not a model of two refusals and an adaptive search; training-run variation is absent (one seed per arm).

| scenario for δ, the fix's true holdout effect, given x on DevDir-98 medium | x = 2 | x = 3 | x = 4 |
|---|---|---|---|
| B: δ = x; the other families are re-drawn | 0.44 | 0.64 | 0.76 |
| C: B, and x carries its own error (SE 1.1, a planning value) | 0.43 | 0.60 | 0.73 |
| D: C, and selection is discounted (prior δ ~ N(0, 2²), an assumption) | 0.34 | 0.49 | 0.62 |
| D with the stricter floor 54.51 | 0.31 | 0.46 | 0.60 |

- **Both conditions reduce joint passage.** In scenario B the control condition alone passes with probability 0.61 / 0.70 / 0.78: a retrained checkpoint is not N3 item for item, and N3 missed the bound by 0.06.
- **A checkpoint with no true medium effect passes these two simulated conditions with probability 0.063** (floor 0.10, control 0.43, jointly simulated; the reviewer reproduced it). After two refusals and a fix chosen on development data, a pass on a third look is weak evidence unless DevDir-98 shows the gain first.

## 8. Risks
- **R0-dev's resolution and reuse.** 194 medium items; several diagnoses opened it per item; of 238 displayed paired intervals 15 pass the screen and none of them concerns N3 against the control.
- **N3's loss is unlocated.** The fix order is a priority among eligible experiments.
- **Masking as a cause is untested.** The lineages differ in rows and Stage-3 length; both used masking 0.25.
- **The floor against v1.1 compares with answers that vary by template.** The gate is frozen; this is a fact for the user's decision on a third look, not a change to any threshold.
- **One seed per arm**; the third-look model's stand-ins.
- **`S3M` may weaken slot use**, and room size carries N3's macro with room size (+18.62 on 58 items).
- **The merge job's payload has not run** in its changed form.

## 9. Decisive test
**C1 with the pattern rules on DevDir-98: N3 against B1′ primary on 2,263 medium items**, about 23:15 EST by the scheduler's 17:03 estimate for job 180099 (start 20:29 EST, 2.75 hours). It says whether the deficit exists in development rooms; it tests for the two answer patterns and may be inconclusive. Earlier, when the pack lands (the control after phase 1 is expected about 19:05 EST), the read-out prints two indications: `LAYOUT_GAIN` (§1; N3 against `v12b_native`, no control needed) and `EARLY_C1` (N3 and `v12b_native` against the control after phase 1). `EARLY_C1` was added at 17:04 EST before any control reading existed. Neither is the rule's pair and neither decides anything; C1, C2 and the go-or-defer step stay keyed on B1′ primary. The detached finisher (pid 2189611, `stage/diag_dir_medium/finisher.py`, state `logs/diag_dir_medium/finisher_state.json`) writes `logs/diag_dir_medium/readouts.md` (every version kept as `readouts_v<k>.md`) and the lines `DD98_FAMILY`, `REPRODUCED` or `REPRODUCED_SO_FAR`, `MECHANISM`, `TEMPLATE_HABIT`, `STRATA`, `SCREEN`, `STAGE` and `V11_FLOOR` as each reading lands: N3 alone first, then with the control, then N2, the control after phase 1, the raw parent and `v12b_native` from the pack, then v1.1 (it fetches `v12b_native`'s and v1.1's predictions itself and uses each only if its model identity, the frozen manifest, the frozen item set and the reading layout in its shard receipts all check). A later line for the same comparison replaces an earlier one. On a mismatch with the frozen read-out's statistic no new result is published and it writes `BLOCKED`; three failed analyses in a row stop it. It ends with `FINISHER_DONE` when all seven are read, or `FINISHER_TIMEOUT` after 30 hours. Version 1 (N3 alone) was written at 17:02 EST.
- If it is not running (`ps -p 2189611`), restart it; it resumes from its state file: `cd /tmp && setsid nohup /home/jjyeung/.local/bin/python -B /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/diag_dir_medium/finisher.py >> /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/diag_dir_medium/finisher.out 2>&1 < /dev/null &`
- One read-out by hand: `cd /tmp && /home/jjyeung/.local/bin/python -B -I /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/diag_dir_medium/analyze.py devdir98 OUT.md --status LINES.txt n3=<merged_preds.jsonl> b1p_primary=<merged_preds.jsonl> …` (names `n3`, `b1p_primary`, `n2`, `b1p_phase1`, `s2par`, `v12b_native`, `v11`).

## 10. Readings
The brief allowed two single-GPU readings of existing checkpoints.
- **Submitted: v1.1 on DevDir-98, read as trained** (job 180122, `a15_dd98_v11`, `general`, 1 GPU, `--nice=50`, limit 02:30, expected 1.84 h; submitted 16:27 EST with 4 of our jobs on `general`; PENDING behind the control's reading and two other jobs, scheduler start estimate 23:02 EST at 17:03). What it decides was written first (16:26:03 EST): (D1) whether v1.1 matches the control on medium in development rooms; (D2) whether the gate's failed floor, N3 behind v1.1 on medium (−4.22 on the holdout), is the template pattern's pay-off. Rule for N3 − v1.1 accuracy by template: HABIT_PAYOFF iff N3 trails on "facing away" items (hi < 0) and not on "facing" items (hi ≥ 0); SKILL iff N3 trails on "facing" items (hi < 0); NOT_RESOLVED otherwise. R0-dev cannot decide it (−2.3 [−13.0, +8.5] and −3.1 [−18.0, +12.1]). It changes no fix order; the floor against v1.1 is one of the two conditions both verdicts failed. Script `stage/diag_dir_medium/read/dd98_v11_raw_submit.sh` (from the design lane's raw-parent reading script: bundle v1.1 `9d0dbf45…`, no layout switch, new prefixes, job name; `DRYRUN_CHECK PASS` 16:26 EST); output `gs://cmu-gpucloud-jjyeung/spatial_v2/diag_dir_medium_20261203/eval_devdir98/v11_raw`. Death watch pid 2178130 (`stage/diag_dir_medium/read/watch_v11.sh`, log `logs/diag_dir_medium/watch_v11.log`): it polls one job, touches none and does not resubmit. Restart if needed: `setsid nohup bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/diag_dir_medium/read/watch_v11.sh 180122 >> /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/diag_dir_medium/watch_v11.out 2>&1 < /dev/null &`
- **Not submitted: N3 with its slot stream removed on DevDir-98.** It would measure the slot stream's effect on medium at a projected SE of about 0.4; no decision here waits on it.

## 11. Cross-check (Codex `gpt-6.2-astra`, high, read-only, lane `spatial_v2_v11/diag_dir_medium_codex`)
### First read (`stage/diag_dir_medium/codex_read/final_v1.md`, 16:11–16:14 EST)
**Verdict:** ISSUES (9), 5 blocking. **Main objection:** R0-dev establishes that some checkpoints use "back" differently, but it does not establish why N3 lost medium accuracy on the holdout or why removing masking should recover it. **Answer:** accepted; nothing rejected.

| # | finding | answer |
|---|---|---|
| 1 (blocking) | four mechanism claims too strong (v1.1's parity, the Stage-2 habit, "below layer 24", masking) | the v1.1 claim limited to its answer pattern; the reading-layout effect and the paired stage change added; merges reported as what helped v1.2b; the masking sentence withdrawn |
| 2 (blocking) | multiplicity and the timing of the template rule | intervals counted and screened (§2.7); a stricter label with simultaneous intervals and a margin; the timing sentence corrected |
| 3 (minor) | remove the unsupported gain odds; say which rule wins | odds removed; §5 |
| 4 (blocking) | third look: stand-ins, a scaling that gave 0.546, no model of selection | scaling corrected; §7 leads with the brief's premise and says no calibrated probability exists |
| 5 (blocking) | the habit label called a d′ gain a loss | signed labels; self-test case |
| 6 (blocking) | a mismatch with the frozen statistic still published tables; keywords | the check runs first; `FINISHER_TIMEOUT`; `REPRODUCED_SO_FAR` |
| 7 (minor) | NO can mean a larger deficit; YES ignores C3 and C4 | each cell prints the side; §1 qualified |
| 8 (minor) | label permutation ignored rooms | within-room permutation of eligible items; results in the `STRATA` line |
| 9 (minor) | confusion cells without intervals; Stage-2 learning rates | intervals printed; rates reconciled against the launch table |

### Second read of the revision (`final_v2.md`, 16:24–16:28 EST)
**Verdict:** ISSUES (8), 3 blocking; of the nine first findings 3 answered, 6 partly. **Main objection:** the record still let a response pattern decide which experiment runs next, although two template tests can pass on the same data and neither identifies the cause of N3's deficit. **Answer:** accepted; nothing rejected.

| finding | answer |
|---|---|
| (blocking) overlapping template predicates gave causal-sounding labels that changed the fix order | the labels are exclusive patterns (HABIT_PATTERN, NOISE_PATTERN, BOTH_PATTERNS, NO_PATTERN) and change no order (§2.3, §5) |
| (blocking) the multiplicity statement was a selected list | the screen is computed over all 238 and every pass is listed (§2.7; `r0dev_medium.md` §5b) |
| (blocking) the decision branches were not exhaustive | §5 branches on C1's own interval (go or defer) and states step 2 as a preference |
| the strict floor is 54.51, not 54.50; the allowance has a cap of 9 | corrected (§7) |
| provisional keyword in the report; a comparison returning to an earlier text was suppressed; inputs keyed by path only | `REPRODUCED_SO_FAR` in both outputs; the latest line per comparison is kept; inputs keyed by size and time |
| wording stronger than its table (about twenty sentences) | reworded as proposed: "vary by template", "similar point estimates", "projected SE", "no otherwise matched mask-off arm", the merge's breadth trend unresolved, the rows bullet, "priority among eligible experiments", the third-look premise |
| the merge job: what the dry run leaves unproven | stated in §6 |
| label test's null | only eligible items are shuffled |

## 12. Status and files
- Status lines: `logs/diag_dir_medium/status.txt`. Lines from 16:22 EST replace the earlier `MECHANISM` and `THIRD_LOOK` content; the 16:31 lines replace the 16:22 rule order and label names; the 16:57 `FIX_RANK` line is the final ranking.
- Analysis: `stage/diag_dir_medium/medium_lib.py`, `analyze.py` (self-test 23/23 on synthetic pairs over DevDir-98's item set; family statistics identical to the frozen read-out's and to `stage/dd98_read/famci.py`), `third_look.py`, `finisher.py`.
- Item fields: `stage/diag_dir_medium/itemfields_all.jsonl` (7,360 items; 0 angle, gold or label mismatches), from `itemfields_remote_template.py` and `fill_itemfields_remote.py`.
- Tables: `logs/diag_dir_medium/r0dev_medium.md`, `logs/diag_dir_medium/third_look.md`, `logs/diag_dir_medium/readouts.md` (from the finisher).
- Fixes: `stage/diag_dir_medium/fix/` (`S3M`; its DevDir-98 reading; its R0-dev, wrong-scene and slot readings in `eval_s3m/`; `fix_rule.py`), `stage/diag_dir_medium/merge/` (the N3 merge job). This lane's v1.1 reading: `stage/diag_dir_medium/read/`.
- Cross-check: `stage/diag_dir_medium/codex_read/`.
- The recipe subagent wrote two small helper scripts in the session scratchpad although its brief said to create no files; nothing was written in the workspace.
