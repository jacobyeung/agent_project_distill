# Second pass on the direction loss: where and when the candidates fall behind, and the trained fix held for the free block (lane `spatial_v2_v11/diag_direction_pass2`)

Lane on trinity-2-18, 2026-12-03 from 22:59 EST. Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Status file `logs/diag_pass2/status.txt`. Brief `briefs/brief_diag_direction_pass2.md`.
- **Data.** Development data only: the ten DevDir-98 readings (6,782 items, 97 rooms), R0-dev's printed status lines, training logs and the training rows file. The holdout enters only through the two verdicts' printed aggregates; no R1-dev file, quarantine path or verdict tool was opened or run. No development item or per-item finding enters a training file: the held job trains on N3's own rows file with N3's own settings.
- **Constraints kept.** Submitted: one CPU-only merge job on `preempt` (180219, four probes, COMPLETED), one training job on `advanced`, held (180221), and, by the orchestrator's decision of about 23:55 EST, the four probe readings on `general`, one at a time (§7). No job of another lane was touched. No rule or threshold changed; nothing appended to `logs/gate_v3/rulings.txt`. No Git, no deletions, no edits outside `stage/diag_pass2/`, `logs/diag_pass2/`, `reports/` and the reading-pack tool's own directory.
- **Statistic.** Differences are a − b, ×100, with room-clustered 95% percentile intervals (rooms resampled, 10,000 draws, seed 0; the first pass's `stage/diag_dir_medium/medium_lib.py`, unchanged). Direction intervals are from DevDir-98; the R0-dev macro and slot intervals in §4 are those readings' own status lines.
- **What kind of evidence this is.** The intervals describe ten fixed checkpoints. They say where the checkpoints differ; they do not say why, and they are not a predictive distribution for a new training run. Every probability below is this lane's judgement and is labelled an estimate. §2 and §3 were found after four of ten predictions missed and were picked from about 200 printed intervals: they are descriptions, not tests.
- **Cross-check.** One read by astra-6.2 through the NV gateway (the Codex CLI was at its usage limit): 14 findings, 13 blocking. This text is the record after its corrections; §13 answers each finding.

## Question
Two Spatial-V2 candidates lose relative-direction questions to the matched control B1′. Is that one loss or several, where and when is it made, what does the weight merge repair, and which trained fix (no control weights) has the best chance per block-hour of clearing the rule's two DevDir-98 clauses and carrying the full sentence?

## Answer
1. **The one-loss statement this lane fixed in advance fell** (§1): the loss is not confined to "behind" answers (P1), and the excess "back" is not flat across the target's angle (P3).
2. **Where the native chain trails the control depends on the template and on the stage** (§2, post hoc). At the end of Stage 2 the gap to the step-matched control is −3.50 [−5.22, −1.75] on 'facing' items and +0.66 [−1.69, +3.02] on 'facing away' items (difference +4.17 [+1.28, +7.08]). Over Stage 3 the gap changes by +0.85 [−1.12, +2.78] on 'facing' items and by −3.97 [−6.57, −1.31] on 'facing away' items (difference −4.82 [−8.11, −1.48]). The raw chain shows the same signs against the same control.
3. **On medium 'facing' items an equal-variance model assigns most of the gap to the share of "back" answers** (§3): −3.34 [−4.41, −2.38] of N3's −5.05 and −4.20 [−5.40, −3.09] of N2's −5.12. Pooled over templates it assigns −0.05 of −3.98. No reading has an operating curve, so this is a model's description, not a measured habit.
4. **Left against right is also lower**: easy and hard pooled, d′ N3 − control −0.128 [−0.223, −0.035].
5. **The merge**: at 0.25 the gain over N3 is +2.18 [+1.08, +3.29] on 'facing' items and +0.12 [−1.21, +1.42] on 'facing away' items; the 'facing away' gain's interval excludes zero only at 0.75 (+2.69 [+0.71, +4.61]), where the R0-dev macro difference to the control is +0.45 [−0.44, +1.35].
6. **No reading names a training setting.** Masking remains untested: P11 came out +0.3 [−3.1, +4.0] and distinguishes nothing.
7. **Fixes (§6): no trained fix has measured odds.** This lane's estimates put a further Stage-3 pass from N3 (S3X, 3.9 block-hours) at about 0.15 for the two DevDir-98 clauses and S3M at about 0.07. The cross-check objects, and this lane accepts, that data do not establish that order (it reverses if each estimate is off by a factor of two), and that S3X's 3,000 optimizer steps against the control's 2,000 keep it from carrying the full sentence unless the orchestrator rules that unequal steps are acceptable or the control gets a third phase. **If step-matching is required, nothing here beats S3M.**
8. **Held:** S3X, job `180221`, `advanced`, 4 GPUs, limit 04:53:00 (1.25 × the 3.9 h N3's Stage 3 took). Four probe checkpoints are built and checked; their readings run tonight on `general` under a feeder, a finisher writes `PROBE_RESULT` and `PROBE_DECIDES`, and the 4-GPU pack `dd98_pp2` stays built and unsubmitted as the fallback (§7).

## 1. Predictions, fixed before computing (`stage/diag_pass2/PREDICTIONS_PRE.md`, 23:05 EST), and their results
The statement under test: one loss, "behind" answered for targets that are not behind, at every angle, left/right intact, present after Stage 2, not repaired in discrimination by Stage 3, repaired by the merge in proportion to the dose. Tables: `logs/diag_pass2/analysis_v1.md`; P9 re-scored in `logs/diag_pass2/analysis_v1d.md`.

| # | prediction | result by its pre-stated rule |
|---|---|---|
| P1 | hard items: the loss is on the front/back half, not the left/right half | **missed**: front/back half −1.82 [−3.35, −0.27], left/right half −2.62 [−5.15, −0.22] |
| P2 | easy items: left/right d′ equals the control's | met as a non-rejection (−0.109 [−0.231, +0.016]); not an equivalence, and pooled with hard the interval excludes zero (answer 4) |
| P3 | the excess "back" on 'facing' items is flat across the target's angle | **missed**: 0–45° +4.9 [+2.5, +7.5], 45–90° +11.2 [+8.4, +14.0], 90–135° +11.9 [+5.4, +18.4]; contrast +6.9 [+0.2, +13.8]. Reversed-frame errors differ by +0.1 [−2.0, +2.2] |
| P4 | medium back-against-side d′: the native chain's gap grows over Stage 3 | met: Stage 3 +0.023 [−0.080, +0.126], the control's phase 2 +0.243 [+0.116, +0.369], gap change −0.220 [−0.382, −0.060] |
| P5 | the merge restores discrimination | met: d′ 1.014, 1.052, 1.176, 1.268 at N3, 0.25, 0.5, 0.75 (the control itself 1.341; it is a comparator, not a merge at 1.0); 0.75 − N3 +0.254 [+0.139, +0.370] |
| P6 | more than half of N3's medium deficit remains at matched back share | met on its point cut-off in the pooled model (−3.92 [−6.15, −1.72] of −3.98); within the 'facing' template the model reads the other way (§3) |
| P7 | medium and hard pooled: the loss is larger on 'facing' items | **missed** (interval includes zero; the point favours the prediction): +1.52 [−1.20, +4.27] |
| P8 | N3 differs from the control after its first phase only by a lower template dependence | met as non-rejections: mean −0.13 [−1.48, +1.23], medium d′ −0.084 [−0.209, +0.042], back share −1.46 [−3.25, +0.27]; template dependence −7.60 [−11.30, −3.78]. Not an equivalence |
| P9 | the merge closes a larger share of the easy gap than of the medium gap at 0.25 | **missed** (interval includes zero): shares closed easy +0.90 [−0.66, +3.86], medium +0.36 [−0.02, +0.74]; medium − easy −0.54 [−3.62, +0.88]. Part a had scored absolute gains (−0.57 [−2.51, +1.27]), not the pre-stated shares; corrected after the cross-check |
| P10 | N3's and N2's losses fall on the same medium items | met: log odds ratio +1.65 [+1.38, +1.91]. Associated errors, not a shown common reason |
| P11 | (fixed 23:17 EST) the Stage-2 "back" excess is larger where an object is in no shown frame | unresolved: +0.3 [−3.1, +4.0] (seen +9.2 [+7.3, +11.0], unseen +9.4 [+6.3, +12.9]); `logs/diag_pass2/analysis_v1c.md` |

Six met their rules, four missed, one is unresolved. The one-loss statement fell on P1 and P3; P7 and P9 are misses by non-resolution.

## 2. The gap by stage and template (`logs/diag_pass2/analysis_v1b.md` §1; three families pooled by items; 4,366 'facing' and 2,416 'facing away' items)
| quantity | 'facing' items | 'facing away' items | away − facing |
|---|---|---|---|
| gap at the end of Stage 2: N2 − control after phase 1 | −3.50 [−5.22, −1.75] | +0.66 [−1.69, +3.02] | +4.17 [+1.28, +7.08] |
| native Stage 3: N3 − N2 | +3.48 [+1.85, +5.10] | −0.99 [−3.02, +0.98] | −4.47 [−7.09, −1.85] |
| the control's phase 2 | +2.63 [+1.13, +4.18] | +2.98 [+1.21, +4.67] | +0.35 [−1.92, +2.53] |
| change of the gap over Stage 3 | +0.85 [−1.12, +2.78] | −3.97 [−6.57, −1.31] | −4.82 [−8.11, −1.48] |
| gap at the end: N3 − control | −2.66 [−4.28, −1.05] | −3.31 [−5.28, −1.34] | −0.65 [−3.00, +1.68] |
| raw chain: gap at the end of Stage 2 | −5.45 [−7.04, −3.83] | −2.11 [−4.18, −0.04] | +3.34 [+0.62, +5.99] |
| raw chain: change of the gap over Stage 3 | +1.58 [−0.33, +3.44] | −3.44 [−5.68, −1.21] | −5.02 [−8.08, −1.98] |

- **What the table supports.** The stage-by-template interaction, as a description: the Stage-2 gap is larger on 'facing' items; over Stage 3 the gap worsens more on 'facing away' items. It does not show two causes. Neither +0.66 [−1.69, +3.02] nor −0.99 [−3.02, +0.98] establishes a zero.
- **Limits of the replication.** Both chains are read on the same rooms and both gap changes subtract the same two control readings, so the second chain is not an independent test. The raw chain's Stage-2 gap on 'facing away' items is already below zero.
- **Selection.** These rows were chosen after part a's tables were seen; part b prints about 200 further intervals.
- **Medium "back" share on 'facing' items** falls over Stage 3 (−7.69 [−9.80, −5.58]) and over the control's phase 2 (−6.76 [−8.57, −4.95]); N3 ends at 18.8%, the control at 10.6% (17.4% after its first phase); gold is 8.3%.
- **Medium 'facing away' items**: the control's phase 2 gains separation (d′ +0.295 [+0.139, +0.449]); Stage 3's change is −0.028 [−0.165, +0.113].

## 3. Share of "back" answers against separation (medium; equal-variance model of back against side; `analysis_v1b.md` §2–3)
| pair, items | total | share part: the control's model at the candidate's back share | part left at matched share |
|---|---|---|---|
| N3 − control, both templates pooled | −3.98 [−6.25, −1.75] | −0.05 [−0.43, +0.28] | −3.92 [−6.15, −1.72] |
| N2 − control after phase 1, 'facing' | −5.12 [−7.60, −2.63] | −4.20 [−5.40, −3.09] | −0.92 [−3.44, +1.59] |
| N3 − control, 'facing' | −5.05 [−7.83, −2.34] | −3.34 [−4.41, −2.38] | −1.72 [−4.17, +0.75] |
| first candidate − control, 'facing' | −3.99 [−6.79, −1.22] | −3.75 [−4.80, −2.82] | −0.23 [−2.75, +2.31] |
| N3 − control, 'facing away' | −2.21 [−5.60, +1.17] | +0.00 [−1.11, +1.09] | −2.21 [−5.39, +0.84] |

- The fitted counterfactual holds the control's separation and its left/right accuracy fixed and moves only its cutoff. Gold "back" is 8.3% of 'facing' and 54.5% of 'facing away' medium items, which is why the pooled and the within-template readings differ. Nothing measures what the control would lose at another cutoff.
- On 'facing' medium items N2's criterion differs from its control's (−0.314 [−0.462, −0.176]) and its d′ difference is unresolved (−0.026 [−0.287, +0.253]); N3's criterion (−0.268 [−0.406, −0.142]) and d′ (−0.312 [−0.586, −0.032]) both differ.
- **Training rows** (`stage/e05_v3n/final_r2/e05_v3n_r2_s2_nodt.jsonl`, counted by this lane; training data, no development item): "back" is the gold of 25% of the chiral 'toward' rows and a back option of 37.5% of the lettered rows. The control trains on the same rows, so these shares are common exposure and not evidence about masking. Masking removes the visual prefix; image information still reaches the reader through the slots.

## 4. The merge by strength (gains against N3)
| strength | 'facing' items | 'facing away' items | medium 'facing' | medium 'facing away' | left/right d′ (easy + hard) | R0-dev macro − control | slot drop |
|---|---|---|---|---|---|---|---|
| N3 itself | | | | | −0.128 [−0.223, −0.035] against the control | +1.56 | +1.20 [+0.03, +2.39] |
| 0.25 | +2.18 [+1.08, +3.29] | +0.12 [−1.21, +1.42] | +3.06 [+1.12, +4.99] | −1.28 [−3.32, +0.70] | +0.120 [+0.060, +0.180] | +2.73 [+0.88, +4.52] | +0.79 [−0.35, +1.96] |
| 0.5 | +2.84 [+1.55, +4.19] | +1.41 [−0.47, +3.28] | +4.13 [+1.91, +6.38] | −0.82 [−3.48, +1.83] | +0.152 [+0.073, +0.232] | +2.52 [+0.94, +4.01] | +2.28 [+1.16, +3.43] |
| 0.75 | +2.50 [+0.98, +4.04] | +2.69 [+0.71, +4.61] | +4.63 [+2.06, +7.26] | +1.40 [−1.89, +4.70] | +0.124 [+0.037, +0.212] | +0.45 [−0.44, +1.35] | +0.80 [−0.40, +2.03] |

At 0.25 the pooled left/right d′ still differs from the control's by −0.008 [−0.085, +0.069]. The R0-dev and slot columns are the status lines `N3_R0DEV`, `N3_SLOT`, `DOSE_SUMMARY`; `count_eq1` reads 14.03, 15.32, 16.62 against the ceiling 15.00. No dose threshold follows from three strengths.

## 5. Earlier statements against tonight's readings
**The six predictions of which five fell** are the earlier diagnosis' predictions for N3 (`reports/diag_direction_deficit.md` §7), scored on R0-dev's 578 direction items. On DevDir-98 its three direction predictions hold: direction mean against the control ≤ −2.0 (−2.89 [−4.23, −1.54]); N3 − first candidate below +2.0 (+1.58 [+0.20, +2.94]); at least two of three families below the control (three of three). Its other three are R0-dev quantities and stand as R0-dev left them.

| first-pass statement (`reports/diag_direction_medium.md`) | tonight |
|---|---|
| whether DevDir-98 sees the holdout's loss is not known | settled by its own finisher: medium reproduced for both candidates; N3's easy and hard repair not reproduced (−2.21, −2.49) |
| where N3's medium loss is: not known | **narrowed**: the gap sits on 'facing' items (−5.05 [−7.83, −2.34]; 'facing away' −2.21 [−5.60, +1.17]) and a model assigns two thirds of it to the "back" share (§3) |
| v1.1's medium answers vary by template far more than the control's | **kept**: template dependence +30.7 [+26.9, +34.7] |
| N2 answers "back" more on 'facing' items than its control (nominal level) | **kept**: +9.1 [+6.9, +11.4] |
| raw-trained weights answer "back" more when read natively; v1.1 and v1.2b differ only in rows and Stage-3 length | not tested tonight |
| "no reading measures any arm's gain, nothing ties masking to the loss" | **kept** |
| fix order S3M, both-stage mask-off, merge | **not overturned by data**: this lane's estimates put S3X ahead, the cross-check shows that order is judgement (§6) |
| its step-2 rule (N2's medium gap ≤ −2.0 with hi < 0 puts the two-stage chain first, else S3M) | reads "S3M first" (N2 medium −1.90 [−4.03, +0.22]) |
| no item stratum carries the loss (R0-dev) | on DevDir-98 the all-family visibility contrast is nominally non-zero (+3.90 [+0.20, +7.61] for N3, +3.79 [+0.32, +7.54] for N2; exploratory); distance, size and margin show no resolved contrast |
| a left/right habit is not supported | left/right d′ is lower (answer 4); the handedness share is unresolved (−4.11 [−8.17, +0.04]) |
| the training layout is open for medium | N3 − first candidate on medium +0.49 [−1.40, +2.40], unresolved; mean +1.58 [+0.20, +2.94] |

## 6. Ranked trained fixes
**What the two DevDir-98 clauses ask jointly** (`analysis_v1b.md` §5): F ≥ 64.37 / 55.95 / 44.25 on easy / medium / hard and ≥ 55.85 on the mean, and the paired F − N3 medium interval above zero. Over N3 that is +0.21 / +2.00 / +0.49 and +1.89 on the mean. S3M starts from N2 (+2.15 / +3.41 / +2.79, mean +3.78 over N2), which is the same demand: masking off must add +1.89 on the mean and +2.00 on medium to what the same stage from the same parent gave with masking on.
**What one 1,000-step stage has gained** (three single runs): native Stage 3 +1.89 [+0.61, +3.10] on the mean, medium +1.41 [−0.53, +3.31]; raw Stage 3 +2.55 [+1.41, +3.71], medium +4.46 [+2.49, +6.34]; the control's phase 2 +2.76 [+1.57, +3.95], medium +3.49 [+1.23, +5.70]. No stage reached +3.78 on the mean; two exceeded +3.41 on medium.
**Block-hours by `sacct`:** native Stage 3 (179968) 03:53:58; native Stage 2 (179485) 04:46:07. The 4.9 h quoted for S3M is the raw Stage 3's time (178629).
**What the estimates are.** No third-pass outcome, no matched masking-off outcome and no seed-to-seed spread exists. The numbers below are judgement, each uncertain by at least a factor of two. Hours and the kind of sentence are facts; the order is not.

| fix | changes | hours | estimate for the two clauses | reasoning | cost elsewhere | sentence a pass could support |
|---|---|---|---|---|---|---|
| **S3X**: a further Stage-3 pass from N3 (held, `180221`) | parent N3; sampling seed 18; fresh optimizer and a new warm-up and cosine schedule, as every stage has | 3.9 | 0.15 | it must repeat the native stage's mean gain and exceed its medium gain by 0.6; a third stage's return is unmeasured | N3's profile continues (macro +1.56, slot +1.20); `count_eq1` 13.25 may rise | by the brief's classes (stage length is a recipe change) the full sentence; by the cross-check, only "a 3,000-step Spatial-V2 checkpoint cleared these development clauses against the 2,000-step control", until the control has a third phase or the orchestrator rules on unequal steps |
| **S3XM**: S3X with masking off (script built, dry PASS, not submitted) | as S3X plus `WHOLE_VIS_MASK_PROB=1e-9` | 3.9 | 0.15; nothing measured separates it from S3X | as S3X | slot use at risk | as S3X |
| **S3M** (the first pass's, held `180155`) | Stage 3 from N2, masking off | 3.9 | 0.07 | masking off must be worth +1.89 on the mean and +2.00 on medium within one stage; nothing measures masking's effect; the spread between the two Stage-3 runs' medium gains (+1.41, +4.46) leaves room for it | slot use at risk | the full sentence; step-matched |
| S3X at 2,000 steps | as S3X, `STEPS=2000` | 7.8 | 0.22 | twice S3X's dose | as S3X | as S3X, with 4,000 steps |
| masking off in both stages (N2m → N3m, built by earlier lanes) | masking off in Stage 2 and Stage 3 | 8.7 | 0.12 | two stages for masking to act in; no measured effect in either | slot use at risk | the full sentence; step-matched |
| Stage-2 arm G (geometry losses detached) with a Stage 3 (built by lane `direction_causal_test`) | no geometry gradient into the language model in Stage 2 | 8.7 | 0.08 | no reading supports or opposes it yet; the probes' pre-written texts can move it (§7) | slot use at risk | the full sentence; step-matched |

**Rank by chance of the full sentence per block-hour.**
- **If unequal steps are acceptable** (the brief lists stage lengths among recipe changes): S3X 0.038, S3XM at most that, S3X at 2,000 steps 0.028, S3M 0.018, both-stage mask-off 0.014, arm G 0.009.
- **If the control must be step-matched**: S3M 0.018, both-stage mask-off 0.014, arm G 0.009. S3X then also needs the control's third phase (not built; its hours are not measured here) and needs that phase not to reopen the gap; this lane's estimate of that is about one in three, which puts S3X near 0.05 over more than 3.9 hours, below S3M.
- The two orders differ only by the step question. This lane holds S3X because the brief's classes rank it first; it does not claim the data rank it above S3M.

A fix that uses the control's weights is not ranked: it inherits `MERGE_CLAIM_RULING`.

## 7. Probes (CPU only; job `180219`, `preempt`, COMPLETED 00:25:05; the unchanged `stage/diag_dir_medium/merge/merge_job_n3_submit.sh`; predictions and Decides texts in the `PROBE_PLAN` lines of 23:20:44 EST, before the job was submitted)
| probe | spec | weights sha256 | prediction (gain over N3 on DevDir-98) | its pre-written Decides text |
|---|---|---|---|---|
| `n3geo075` | embeddings and layers 0–23 moved 0.75 toward the control | `7042bbdf…` | mean ≥ +1.7 with lo > 0 and 'facing away' ≥ +1.3; falsified iff the mean's hi < +1.3 | lower band: arm G moves up; not lower band: masking, clip and stage length move up |
| `n3top075` | layers 24–31, norm and head moved 0.75 | `bdf0f1a8…` | mean < +0.86; falsified iff lo > +0.86 | with `n3geo075`, whether the two bands add up to the whole merge |
| `n3wise025` | the whole language model moved 0.25 toward the plain backbone; no control weight | `da15c8b2…` | mean below 0 with hi < 0; falsified iff lo > 0 | loses: fixes that add learning (a further Stage 3, masking off) keep their place; gains: fixes that restrain the language-model movement move to the top and a further Stage 3 moves down |
| `n3geo025` | embeddings and layers 0–23 moved 0.25 | `68d70c42…` | 'facing' items ≥ +1.1 with lo > 0; falsified iff hi < +1.1 | the dose shape inside the lower band |

- **What the probes can and cannot do.** They show which weights carry a difference in answers. They do not show why training moved those weights and they do not predict a training pass (cross-check finding 12, accepted). The Decides texts stay as written before the probes existed and `PROBE_DECIDES` reports them with that limit; no probe text chooses between `180221` and `180155`. The probes are not candidates.
- **Checks.** `stage/diag_pass2/probe/probe_check.py`: 28 checks each, all pass (`PROBE_CHECK` status lines). The moved groups are exactly the spec's; every other tensor and the header are bit-identical to N3's; a band's l2 change equals that band's share of the whole-model merge built by job 180128; for `n3wise025` the backbone shard hashes equal those job 180128 logged (no pin outside the two jobs exists). The GCS objects were not re-hashed.
- **Readings tonight (orchestrator's decision).** `stage/diag_pass2/probe/dd98/<probe>/dd98_<probe>_native_submit.sh`: N3's protocol, `general`/`general_qos`, 1 GPU, `--nice=50`, limit 02:30:00, about 1.8 h, each dry PASS; a diff against N3's pinned reading script beside each. These are the scripts the pack bodies were built from.
- **Feeder** (`stage/diag_pass2/probe/feeder.py feeder`, pid 2927367, started 00:03:45 EST): submits in the order n3geo075, n3top075, n3wise025, n3geo025, only when our jobs on `general` number 3 or fewer and none of the four is pending or running; dry script first; `PROBE_SUBMITTED` at once (n3geo075 = job `180243`, 00:03:53 EST); death watch; one unchanged re-run after NODE_FAIL, BOOT_FAIL, PREEMPTED or REVOKED; three failed polls = `BLOCKED orchard_outage`, then a poll every 300 s, no exit. It touches no other job. A file `stage/diag_pass2/probe/FEEDER_STOP` stops further submissions.
- **Finisher** (`feeder.py finisher`, pid 2927457): every 5 minutes looks for each reading's receipt, checks its header sha against the checked bundle's, and writes `PROBE_RESULT <probe> <HELD|FALSIFIED|UNRESOLVED> <numbers>` by `stage/diag_pass2/readout_pass2.py probes`; after the fourth, `PROBE_ADDITIVITY`, `PROBE_SPLIT` and one `PROBE_DECIDES`. It selects nothing.
- **Tests on stand-ins** (`logs/diag_pass2/feeder_test/`): feeder with fake job states and real dry scripts, no submission (COMPLETED → done; NODE_FAIL → one re-run; three would-submit lines in order; the queue-count gate holds a submission back); finisher with four stand-in readings (four `PROBE_RESULT`, `PROBE_DECIDES`, all marked STANDIN-TEST); each branch of the decision text printed.
- **Fallback.** Pack `dd98_pp2` (4 bodies, exactly 4 GPUs, limit 02:30:00, dry PASS 23:52 EST), **not submitted**. Its bodies write the same output prefixes as the single-GPU readings.
- The pinned tool admits only whole-model, two-band and backbone specs, so no finer band or tensor family was built.

## 8. Built and held
- **S3X training job `180221`** (`a15_s3_f5nx`): `stage/diag_pass2/fix/submit_s3x_from_n3_native.sh` (sha256 `733ab656…`), generated by `make_s3x_from_n3.py` from the script that trained N3 from N2 (pinned `b32f8345…`); ten changed lines (`submit_s3x_from_n3_native.vs_n3_filled.diff`): the parent bundle (N3 `e58af63c…`), `SEED=18`, run id, output and live-log prefixes, job name, time, `--hold`, the submit gate and a check that the parent is N3. No code change (tar `f5native_v4qnr` `98315bb2…`).
  - **Training data.** N3's rows URI and exclusions, unchanged: 7,289 rows after the launcher's 30 exclusions, the same 25% geometry replay. The cross-check found no evaluation-data input and no substitute parent. As in N3's own run, the launcher checks a row count and the exclusions, not a content digest of the rows file. No trainer setting comes from a development score; development results chose which experiment to run.
  - **Why a new seed.** The default 17 would replay N3's Stage-3 sample order and mask draws; 18 is the next integer.
  - **Dry run** `SELFCHECK_PASS` 23:26 EST (`selfcheck_dry_s3x.sh`: no job created, prefixes empty then, tar sidecar pinned, environment carries N3 as parent, `SEED=18`, `STEPS=1000`, no masking, learning-rate, replay or aux-slot override).
  - **Prefixes at release.** The dry run's emptiness check does not last: at run time the launcher refuses only an existing final weights object. `stage/diag_pass2/fix/check_prefixes_s3x.sh` re-checks both prefixes and must print `S3X_PREFIXES_EMPTY` immediately before release (23:52 EST: empty).
  - **A Stage-3 parent had never been used.** `unit_check_s3x_parent.py` (tiny models, the run's own code tree) passes 6/6: a Stage-3 export is accepted as parent, its 24 aux-slot tensors load strictly, the second export verifies. It does not exercise the real bundle, the data loader, distributed updates or the upload.
  - **Limit.** Submitted with 06:08:00; lowered on this lane's own job to 04:53:00 after `sacct` showed 03:53:58 for N3's Stage 3. The script file still says 06:08:00. A slower node has 59 minutes of margin.
- **Readings of S3X** (N3's protocol; none submitted): DevDir-98 `stage/diag_pass2/fix/fill_s3x_reading.sh` (stand-in test `DD98_FILL_TEST_OK`; N3's and N2's bundles refused); R0-dev, wrong-scene and slot `stage/diag_pass2/fix/eval_s3x/` (`SELFCHECK_PASS eval_dry_standin`, 70 checks).
- **Read-outs.** DevDir-98 clauses: `stage/diag_dir_medium/fix/fix_rule.py`, unchanged. Whole rule: `stage/diag_pass2/fix/readout_s3x_rule.sh` (the merge-dose lane's read-out with only its sha pin changed to S3X's `S3X_COMPLETED` line; a stand-in run reproduces `N3M05_RULE`'s clauses). By template: `readout_pass2.py fix` (the reading's header must carry S3X's sha). No tool here copies S3X's R0-dev and slot outputs into the read-out's directory layout (`NEXT_AFTER_S3X.txt` step 6).
- **Death watch** `stage/diag_pass2/fix/watch_s3x.sh`: tested on N3's finished job 179968 and for one poll on the held job (`S3X_WAITING`), with test paths; **not started**.

## 9. Rejected options
| option | why not |
|---|---|
| changing the row mix | the control is matched on rows; a new mix needs a new control before any sentence holds |
| a higher language-model learning rate in Stage 3 | no reading measures it |
| Stage 3 without geometry replay or the aux slot loss | the two Stage-3-only settings; removing them risks the geometry check and slot use, and nothing measures either |
| starting a trained fix from a merged checkpoint | merged-recipe sentence only |
| finer layer bands or tensor families as probes | not in the pinned tool |

## 10. Risks
- **Post hoc description.** §2 and §3 may not survive a new checkpoint.
- **Unequal steps.** A pass by S3X compares 3,000 steps with 2,000; disclosure does not control for the extra optimisation.
- **Estimates are judgement** on three single-run stage gains.
- **S3X may repeat Stage 3's pattern** (a gain on 'facing' items, none resolved on 'facing away' items) and miss clause 2.
- **Queue.** The four single-GPU readings wait behind other lanes' jobs on `general` (`QOSMaxJobsPerUserLimit`); at about 1.8 h each, one at a time, they need about 7.5 h of running time before the block frees.

## 11. Decisive test
**S3X on DevDir-98 by template**, prediction `S3X_TEMPLATE` fixed at 23:38 EST before it trains: the gain over N3 on 'facing' items has lo > 0 and the gain on 'facing away' items does not. HELD detects a 'facing' gain and leaves a 'facing away' gain unresolved; FALSIFIED detects a 'facing away' gain. It says where a further Stage 3 gains; it does not decide the rule, whose clauses are read separately by `fix_rule.py`. This lane's estimate: HELD about two times in three.

## 12. One paragraph on the rule (no change made or proposed)
Clause 1 reads medium alone and clause 2 reads families, while tonight's differences sit on templates. The 0.5 merge clears both DevDir-98 clauses with +4.13 [+1.91, +6.38] on medium 'facing' items and −0.82 [−3.48, +1.83] on medium 'facing away' items. The orchestrator may want the by-template line printed beside every fix's rule line; `readout_pass2.py fix` prints it.

## 13. Cross-check (astra-6.2, high effort, read-only, one run; `stage/diag_pass2/codex_read/nv_astra_v1/result.md`; verdict ISSUES (14), 13 blocking)
**Its main objection:** DevDir-98 shows where these checkpoints differ, but neither the selected template contrasts nor the single-stage gains establish why, or that releasing S3X before S3M buys better odds. **Accepted.** Answers by finding:
1. **P9 scored on the wrong statistic.** True. Re-scored on the pre-stated shares (`analysis_v1d.md`); still a miss by its rule, now reported as unresolved in substance (§1); status line appended.
2. **The interaction is a description, not a test of two causes.** Accepted: "two losses", "by nothing" and "gains nothing" are withdrawn (answer 2, §2).
3. **Answer shares do not identify a habit.** Accepted: §3 reports the model's split and N3's lower d′; "habit" and "cue the control uses" are withdrawn.
4. **Masking is not tested and its mechanism was misstated.** Accepted (answer 6, §3).
5. **The clauses apply jointly; "more than any stage has gained" was wrong for medium.** Corrected in §6; "loss A stays" withdrawn.
6. **The odds do not follow from the gains; the S3X-over-S3M order is not established.** Accepted and stated in answer 7 and §6. The estimates stay, labelled as judgement, because the brief asks for them. The "at most a fifth" bound for S3XM is withdrawn.
7. **S3X cannot carry the full sentence by disclosure.** Accepted as the stricter reading; the brief classes stage length as a recipe change, so §6 ranks under both readings and leaves the step question to the orchestrator.
8. **Prefix emptiness is not guaranteed at release.** Accepted: `check_prefixes_s3x.sh` is the first release command (§14).
9. **The decisive test over-read HELD and FALSIFIED.** Accepted (§11); §12 now uses the 0.5 merge, which is the counterexample.
10. **"Concentrated", "its whole gap", "only at 0.75", "dose 1".** Reworded (answers 4 and 5, §4, P5). The paired left/right contrast is −2.40 [−5.53, +0.75], unresolved.
11. **Null intervals stated as equalities; visibility is not flat.** Reworded (P2, P8, §2, §5).
12. **The probes cannot decide the release order.** Accepted as a limit: a probe does not predict a training pass. The Decides texts were written before the probes existed and the orchestrator asked for them to be reported, so `PROBE_DECIDES` reports them, carries this limit in its own text, and selects nothing.
13. **Read-outs must check checkpoint identity; the wise probe's backbone was unchecked.** Fixed in `readout_pass2.py` (header sha against the checked bundle's or the `S3X_COMPLETED` sha; stand-ins marked; cached readings re-checked) and `probe_check.py` (backbone shard hashes); refusals tested.
14. (minor) Evidence label and limit: corrected in the header and §8.
On training data it found nothing the job should not read (§8).

## 14. Commands for the orchestrator, in order (W = `/scratch/jjyeung/orch_home_distill/bluesky_20261128`)
1. Probe readings: nothing to run. Watch `W/logs/diag_pass2/status.txt` for `PROBE_SUBMITTED`, `PROBE_READ_DONE`, `PROBE_RESULT` (four) and `PROBE_DECIDES`. Health: `pgrep -af diag_pass2/probe/feeder.py` shows two processes.
2. Fallback at 16:30 EST if the readings have not run: `touch W/stage/diag_pass2/probe/FEEDER_STOP` (the feeder then submits nothing more), check that no probe reading is pending or running, then `bash W/stage/dir_causal/read/read_pack.sh submit dd98_pp2` (one held job, id printed) and `scontrol release <id>` on Orchard. The finisher reads the pack's outputs as well.
3. Decide the step question (§6). If step-matching is required, release S3M (`180155`, the first pass's commands) and leave or cancel `180221`.
4. To run S3X: `bash W/stage/diag_pass2/fix/check_prefixes_s3x.sh` must print `S3X_PREFIXES_EMPTY`; then on Orchard `scontrol release 180221`.
5. Start its death watch: `setsid nohup bash W/stage/diag_pass2/fix/watch_s3x.sh 180221 >> W/logs/diag_pass2/s3x_watch.out 2>&1 < /dev/null &`
6. After `S3X_COMPLETED` in `W/logs/diag_pass2/status.txt`: the six steps of `W/stage/diag_pass2/fix/NEXT_AFTER_S3X.txt`.

## Status
READY for the orchestrator's decision. Running: probe reading `180243` (n3geo075) on `general`, the feeder and the finisher. Open: the step question (§6); no fetch tool for S3X's R0-dev and slot outputs; one row queued by the deletion guard in `/home/jjyeung/agent_project/agent/PENDING_USER_COMMANDS.md` at 23:22 EST is a false positive (a read-only text substitution), already annotated there by the orchestrator, and asks for no deletion.
