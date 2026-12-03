# Why the Spatial-V2 candidate loses relative-direction questions to the matched control, and what to test next (lane `spatial_v2_v11/diag_direction_deficit`)

Lane on trinity-2-18, 2026-12-03 from 01:40 EST. Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Status file `logs/diag_direction/status.txt`.
- **Data.** R0-dev readings that already existed, read the way the existing read-out and diagnosis scripts read them. Per-item files stay in `stage/diag_direction/` and `logs/diag_direction/slot_preds/`. R1-dev enters only through the verdict's printed aggregates (`logs/v12b_native/verdict_v3n_v12b_native/20261203T063657Z/verdict.md`).
- **Constraints kept.** This lane submitted, held, released and cancelled nothing; it ran no training and no model evaluation. No Git, no deletions, no edits to existing files.
- **Revision.** This is the second version. It applies the Codex `gpt-6.2-astra` hostile read (§11).

## Question
On the holdout R1-dev, the candidate `v12b_native` (v1.2b read with the backbone's native layout) trails the matched control B1′ by 0.90 macro. The whole deficit sits in the three relative-direction families: easy −4.37, medium −5.27, hard −5.28.
- Does R0-dev show the pattern?
- Which part of the Spatial-V2 recipe loses direction?
- What kind of errors are they?
- What should the native retraining N2→N3 show?
- What fixes it, and what is the cheapest decisive test?

## Answer
1. **R0-dev shows the pattern.** The candidate trails B1′ by −4.14 on the direction mean, room-clustered 95% interval [−8.08, −0.34] (R1-dev: −4.97).
   - Visible before R1-dev: easy −6.77, medium −7.22, and the sign of every other family except object size.
   - Not visible: hard (+1.56). With about 192 items per direction family, one family's sign is weak evidence.
2. **Where the loss is.** The existing readings localize the loss; they do not identify its training cause.
   - **In the language model.** v1.2b's non-LM weights cost no direction under B1′'s LM (−0.2). Moving v1.2b's LM half-way to B1′, with every non-LM tensor kept, recovers +5.0 [+1.6, +8.5].
   - **Within the LM.** With the top layers held at B1′'s, moving the embeddings and stored layers 0–23 half-way recovers +5.7 [+2.4, +9.0]. Replacing only layers 24–31 recovers −0.7. The literal "lower half only" merge (top layers left as v1.2b's) has not been read; the band test includes it.
   - **When.** The loss is present after Stage 2: −4.5 [−8.9, −0.2] against B1′'s final LM on the same path, and −2.8 [−7.6, +2.1] against B1′'s phase-1 checkpoint across paths. Stage 3's change, +1.2 [−2.7, +5.4], is unresolved.
   - **Not explained by the reading layout.** The deficit exists on both reading paths (−3.3 raw, −4.5 native). Reading natively moves the direction mean by −1.4 for v1.2b's weights and −0.2 for B1′'s, though it changes 25.6% of the candidate's direction answers.
   - **Direction answers ignore the geometry's content.** Slot shuffle and another room's geometry change 2–6% of direction answers and score about 0. Whether the slot stream's presence costs direction is untested; the zero-slot reading tests it.
3. **The errors are diffuse.** There is no handedness bias, no default option, no camera-viewpoint confusion, and no concentration by facing object. The candidate loses most where an object is absent from every shown frame (interaction −11.4 [−22.3, −0.9], within families and clustered by room). It loses more where no shown frame holds both the facing and the query object (−7.0 [−13.2, −1.1]; interaction unresolved).
4. **Cause: hypotheses, not separated.** Stage 2's shared objective is the leading candidate. Its parts are 25% visual-prefix masking, geometry-loss gradients through the lower LM, one joint clip and the vision LoRA. Two observations fit an LM drawn toward the slot pathway:
   - across the 9 families, the share of answers that slot shuffle changes ranks the R1-dev differences (Spearman 0.83, exact one-sided p = 0.004);
   - every slot-independent family is behind the control and every slot-dependent family is ahead.

   Both observations are exploratory, because R1-dev chose the endpoint, and they are confounded with answer type: the slot-dependent families are the numeric ones.
5. **N3 prediction** (01:59 EST; scored item by item since 02:30, §7). The chain's direction mean is ≤ −2.0 against B1′ (expected about −4) and less than 2 points above v12b_native's.
6. **Next steps. Nothing was submitted.** Cheapest first:
   - a **zero-slot reading** (about 1 GPU-h; presence of the slot stream);
   - a **native reading of the Stage-2 parent** (about 0.7 GPU-h; where the loss arises, on the native path);
   - **band merges** (two CPU jobs plus about 3.5 GPU-h; which LM part carries it);
   - the **mask-off native chain** (about 43 GPU-h), built for when N3 confirms the prediction and the band test reads DISTRIBUTED or is not run, under a new ruling.

   No existing or proposed no-training test identifies the training mechanism. A gradient-path probe is specified but not built (§8).

## 1. Is the pattern on R0-dev? (`logs/diag_direction/family_table.md`)
**Candidate minus control, by family.**
- R0-dev: 2,169 items, 98 rooms; room-clustered bootstrap, 10,000 draws, seed 0.
- R1-dev: the verdict's T4(v) table.

| family | R0 n | R0-dev diff [room 95%] | room SE | R1-dev diff | R1 room SE | same sign | R0-dev resolves it |
|---|---:|---|---:|---:|---:|---|---|
| direction easy | 192 | −6.77 [−13.92, +0.52] | 3.65 | −4.37 | 1.66 | yes | no |
| direction medium | 194 | −7.22 [−13.78, −1.02] | 3.27 | −5.27 | 1.21 | yes | yes |
| direction hard | 192 | +1.56 [−4.74, +7.89] | 3.24 | −5.28 | 1.71 | **no** | no |
| appearance order | 246 | −1.63 [−7.69, +4.60] | 3.15 | −2.45 | 2.14 | yes | no |
| relative distance | 279 | −2.51 [−7.09, +1.92] | 2.33 | −1.66 | 1.33 | yes | no |
| absolute distance | 290 | +2.28 [−1.94, +6.43] | 2.13 | +1.00 | 0.87 | yes | no |
| counting | 385 | +1.06 [−2.50, +4.76] | 1.85 | +0.47 | 0.95 | yes | no |
| object size | 293 | −0.92 [−4.74, +2.87] | 1.92 | +1.90 | 0.97 | **no** | no |
| room size | 98 | +8.47 [+1.12, +16.02] | 3.82 | +7.59 | 4.54 | yes | yes |
| **direction mean (3)** | 578 | **−4.14 [−8.08, −0.34]** | 1.96 | −4.97 | — | yes | yes |
| macro | | −0.63 [−2.70, +1.45] | 1.06 | −0.90 | 0.74 | yes | no |
| macro without room size | | −1.77 [−3.78, +0.24] | 1.03 | −1.96 | — | yes | no |

The table file holds every arm with a finished R0-dev reading (25 arms), each paired against B1′.

## 2. Which part of the recipe carries the loss (`family_table.md` §D, `slot_family.md`)
**Direction mean** (easy, medium, hard). Each row is a − b on R0-dev, with its room-clustered 95% interval; * marks an interval that excludes 0.

| factor | contrast (a − b) | direction mean | what it shows, and what it does not |
|---|---|---|---|
| stage | Stage-2 parent − B1′'s final LM, same raw path (`s2_raw − F0`) | **−4.5* [−8.9, −0.2]** | present after Stage 2 against the final control |
| stage | Stage-2 parent (raw) − B1′ phase 1 (native) | −2.8 [−7.6, +2.1] | crosses reading paths; unresolved |
| stage | Stage 3 of v1.2b (`v1.2b raw − s2_raw`) | +1.2 [−2.7, +5.4] | unresolved. Control phase 2: +1.2 [−2.3, +5.0]; old lineage's Stage 3: +0.9 |
| reading layout | v1.2b weights, native − raw | −1.4 [−5.3, +2.6] | changes 25.6% of direction answers. The macro gain (+2.4*) comes from room size, appearance order, distance and counting |
| reading layout | B1′'s weights, native − raw (`r1 − F0`) | −0.2 [−4.3, +4.2] | macro +2.2* |
| reading layout | Spatial-V2 − control on the same path: raw / native | −3.3 [−7.9, +1.4] / **−4.5* [−8.3, −0.7]** | present on both reading paths. Whether **training** on the native layout repairs it is N3's question |
| LM weights | LM half-way to B1′, every non-LM tensor v1.2b's (raw / native) | **+5.0* [+1.6, +8.5]** / **+4.8* [+1.2, +8.4]** | full recovery at 0.5; dose 0.7 gives +4.0 and 1.0 gives +3.1 (the 0.5 dose was the f1 family's, chosen earlier) |
| LM weights | `geo05top10 − top10` (top layers at B1′'s in both; lower half half-way in one) | **+5.7* [+2.4, +9.0]** | the lower half recovers direction **given B1′'s top layers**. Lower half alone with v1.2b's top: not read (band test member `bgeo`) |
| LM weights | B1′ in layers 24–31 + head only (`top10 − v1.2b`) | −0.7 [−2.4, +0.9] | the QA-only layers alone carry none of it |
| LM weights | WiSE 0.5 toward B0 | **−6.4*** | moving toward the plain backbone loses more. B0 trails B1′ by −13.0 on direction |
| non-LM weights | v1.2b's geometry modules switched on under B1′'s LM (`interp1.0 − F0`) | −0.2 [−1.9, +1.5] | the non-LM weights cost no direction **for an LM not trained with them** |
| geometry content | slot shuffle, candidate (1,000-item subset): clean − shuffled | −0.9 [−3.6, +1.5]; 2–6% of direction answers change | counting changes 11%; absolute distance, object size and room size 65–78%. Every other arm: −0.7 to +2.0, no interval excludes 0 |
| geometry content | another room's geometry, candidate (all 2,169 items): clean − wrong scene | −0.34 [−1.53, +0.85]; 2.1–3.1% of direction answers change | counting 12.7%; absolute distance 62%, room size 70%. One arm only |
| geometry presence | slot stream removed (`zero`), v1.2b's own LM | **not read** | zero-slot reading, §6 |

**Reading.**
- The direction loss is carried by v1.2b's LM weights and is present after Stage 2.
- Neither the reading layout nor the content of the geometry stream moves direction answers. Whether the slot stream's presence costs v1.2b's own LM is open.
- Depth confounds any localization inside the LM.

**Family-level link to the slot pathway** (descriptive). The share of answers that slot shuffle changes (R0-dev, candidate) ranks R1-dev's family differences:
- direction 2–6%, appearance order 8%, relative distance 2%: all behind the control;
- counting 11%, absolute distance 65%, object size 65%, room size 78%: all ahead.

Spearman 0.83, exact one-sided p = 0.004 over 9 families; 0.82 with R0-dev's own differences. The endpoint was chosen after R1-dev, and answer type is confounded with slot dependence.

## 3. What kind of errors (`error_analysis.md`, `vis_analysis.md`, `vis_strat.md`)
R0-dev, 578 direction items. "cand" is the candidate (v1.2b native), "ctrl" is B1′.

| test | candidate | control | reading |
|---|---|---|---|
| answer marginals: total-variation distance to gold (easy / medium / hard) | 4.7 / 5.2 / 4.2 | 4.2 / 6.7 / 8.9 | no default option or handedness. Letter shares are near gold |
| left/right mirror errors (easy / medium / hard, % of items) | 37.0 / 22.7 / 25.0 | 30.2 / 21.6 / 26.0 | the excess is mirror errors only in easy, where it is the only error type. Easy confusions are symmetric (40 left→right, 31 right→left; control 33, 25) |
| medium "side→back"; hard both-axes flips | 12.9; 16.1 | 8.2; 9.9 | the candidate says "back" more when wrong |
| an object in no shown frame vs all three seen: cand − ctrl | −13.6 [−23.9, −3.4] vs −2.1 [−6.1, +1.8] | — | **interaction −11.4 [−22.3, −0.9]**; within-family, room-clustered (`vis_strat.md`) |
| facing and query never co-visible vs co-visible in ≥ 1 frame | −7.0 [−13.2, −1.1] vs +0.2 [−5.3, +5.4] | — | interaction −7.2 [−15.4, +1.2]: suggestive, not resolved |
| angle margin above vs below the family median | −5.9 vs −2.4 | — | interaction −3.5 [−11.3, +4.4]: not resolved. The pooled ≥ 50° bin of version 1 held no hard items (hard margins ≤ 45°) |
| camera-substituted answer where it is wrong (n = 50) | 28.0% | 30.0% | −2.0 [−14, +10]. Ignoring "facing away" (n = 111): 19.8 vs 19.8. Over all 16 cameras (n = 168): 29.8 vs 29.2. A camera-frame confusion of up to about 10 points is not excluded |
| facing away vs toward | −4.5 vs −3.9 | — | interaction −0.7 [−8.0, +6.4] |
| by facing object | — | — | no concentration (permutation p = 0.69, 275 objects) |

The visibility and camera columns come from the R0 generator's own library on the cached scenes (`stage/diag_direction/r0dev_dirvis_remote.py`, trinity-1-18). All 578 stored angles and gold answers reproduce exactly.

**What the candidate loses.** Its excess errors fall where the evidence is not in the shown frames: an object is barely shown, or no frame holds both objects. This fits a weaker learned multi-view direction competence, not a systematic bias.

**Training loss on identical samples** (`train_ce_by_family.md`; the replayed schedule assigns every QA sample a step and a family). At the end of Stage 3, least squares on per-step totals gives the following fitted differences in per-sample QA loss (v1.2b − B1′):
- direction rows +0.045 [+0.017, +0.074];
- appearance order +0.097 [+0.040, +0.156];
- metric, count and size +0.065 [+0.041, +0.087].

Ratios are not reported: their intervals are too wide. A masked sample still carries image information through the slots, so masking need not leave a direction sample unanswerable. The decomposition does not separate masking from slower learning.

## 4. What the recipe does about direction (configs, `stage/e05_v3n/final_r2/E05_V3N_R2_REPORT.md`, the replayed schedule)
**Rows.**
- Both arms train on the same 7,289 rows.
- Direction is taught by 1,371 of them: `chiral_direction_toward` 460, `chiral_direction_away` 447 (4-way, label-balanced) and `mc_rel_direction` 464.
- That is 1,446 of 8,973 QA samples in Stage 2 (16%) and 2,232 of 12,000 in Stage 3 (19%).
- B1′ sees the same samples in the same steps.

**Stage 1B** trains only the geometry front end and heads, with physically consistent mirror and reversal twins. The LM is not in it.

**Stage 2** (`s2_v12_lm`, 1,000 steps). Trained groups:
- the whole LM at 2e-6;
- the front end at 3e-6 and the heads at 5e-5;
- the vision LoRA at the LM learning rate.

The losses are `l_lm`, `l_geo`, 0.5 `l_qmg`, 0.3 `l_zhi` and SF2. Geometry gradients reach the LM through several paths:
- the L8 grounder (stored layers 0–7 and `slot_text_embeds`);
- the QMG query embedding;
- the L16/L24 taps and SF2 probes;
- the slot cross-attention.

Other settings:
- **WholeVisMask 0.25**;
- **one joint clip** at 1.0;
- gauge twins off (the launcher default; the job log has no gauge flag).

**Stage 3** (`s3_v12b_cov`) has the same losses without SF2, plus 0.2 `l_aux_slot` (chiral bearing, yaw, distance, size and count read from the slots). It adds 25% geometry replay, and masking stays at 0.25.

**What differs in exposure.**
- On a quarter of v1.2b's direction samples the LM gets no visual prefix, only the slots.
- The LM's update is shared with the geometry losses under one clip. QA is about 10% of the logged loss value at the end of Stage 2, and the clip factor is 0.08–0.18 against the control's 0.13–0.38 (`reports/diag_v12b_vs_b1prime.md`).
- B1′ trains the LM on QA cross-entropy alone, with its own clip, on the native layout, with no masking.

**N2 and N3** (`stage/qa_native_retrain/recipe/`) keep masking, the geometry losses, the joint clip and the LoRA. Only the layout changes.

## 5. Rejected hypotheses, and what remains open
| hypothesis | status and evidence |
|---|---|
| the **reading** layout causes the loss | rejected: the deficit exists on both reading paths, and the layout's net effect on direction is −1.4 (v1.2b) and −0.2 (B1′). The **training** layout is open: N3 tests it |
| the **content** of the slots or geometry misleads direction answers | rejected for this arm: shuffle and wrong scene change 2–6% of direction answers and 0 points |
| the slot stream's **presence** costs v1.2b's LM | **open**: zero-slot reading (§6) |
| mirror or chirality bias from augmentation or the chiral-balance rows | rejected: no mirror augmentation in Stages 2 and 3. Stage-1B mirror twins train only the front end, which costs nothing under B1′'s LM. The control trains on the same balanced rows. Marginals are near gold and mirror-error rates are the control's in medium and hard |
| the LM adopted the camera's viewpoint | not supported: candidate − control −2.0 [−14, +10] on 50 informative items. An excess of up to about 10 points is not excluded |
| a default option or letter habit | rejected: total-variation distance to gold ≤ 5.2% |
| view selection or frame order | rejected as a reading effect: the views, frames and order are identical for both arms |
| Stage 3 alone causes it | not supported: the loss is present after Stage 2. Stage 3's own change is unresolved |
| the rows cost direction | rejected: B1′, trained on the same rows, gains +13.0 on direction over B0 |
| masking, geometry-loss gradients, the joint clip, the vision LoRA | **open**. None is separated by existing readings |

## 6. Cheapest decisive tests (built and dry-run, NOT submitted; status line `TEST_READY`, 02:30)
| # | test | what it decides | cost | built from | rule (fixed before any result) |
|---|---|---|---|---|---|
| 1 | **zero-slot reading** (`stage/diag_direction/tests/`). The v12b_native slot job plus `eval_g3_gate.py`'s existing `--report-zero-drop`: the same 1,000-item subset is read with slot modes `none`, `shuffle` and `zero`. `zero` removes the slot residual exactly; the fusion term stays | does the slot stream's **presence** cost v1.2b's own LM direction points? | 1 GPU on `advanced`, about 1 GPU-h | body and submit script of jobs 179324/179371, two counted changes; DRYRUN_CHECK_PASS | `zero_readout.py`: **PRESENCE_COSTS** if Z ≥ +3.0 with lower bound > 0; **PRESENCE_USED** if Z ≤ −3.0 with upper bound < 0; **NO_PRESENCE_EFFECT** if the interval lies inside ±3; else INCONCLUSIVE. Z is direction mean, zero − none, on 264 items. It detects a deficit-sized effect but cannot prove absence below about 3 |
| 2 | **Stage-2 parent read natively** (`r0dev_dirdiag_s2par_native_4311adb4_adv_*.sh`) | the Stage-2 gap to B1′ phase 1 on one path, and Stage 3's change on the native path (v12b_native − this) | 1 GPU, about 0.7 GPU-h | r4's script (job 179219) with the parent's bundle; DRYRUN_CHECK PASS | reported with room-clustered intervals; no threshold |
| 3 | **band merges** (`stage/diag_direction/band/`). Five bundles, each v1.2b with one LM part moved half-way to B1′: `bgeo` = embeddings + layers 0–23 (`lw:0.5:0`), and the bands embeddings, 0–7, 8–15, 16–23 | is the lower half sufficient with v1.2b's own top layers, and which band carries it? | 2 CPU jobs on `preempt` (about 1–1.5 h each) + 5 × about 0.7 GPU-h | `merge_lm_band.py` (`a6c8b27a`: MERGE_BAND_SELFTEST PASS, byte identity with the f1 tool on six specs, bands compose to `lw:0.5:0`); job script v3 (`merge_job_band_submit_v3.sh`, DRYRUN_CHECK PASS A and B; job IDs must parse; v1/v2 inert); readings from the f1 generator (stand-in DRYRUN_CHECK PASS) | `band_readout_v2.py`: binds each reading to its weights hash; one set of joint room resamples; **LOWER_HALF_NOT_SHOWN** if `bgeo`'s lower bound ≤ 0; **LOCALIZED** b if b's lower bound > 0 and every pairwise difference b − o > 0; **NON_ADDITIVE** if the sum of bands − `bgeo` excludes 0; **DISTRIBUTED** if additive and ≥ 2 bands ≥ +1.0; else INCONCLUSIVE |

**Commands.** All are in the `TEST_READY` line of 02:30.

**Interpretation limits.** Even a LOCALIZED result names a weight band, not the training path that changed it.

**Chosen after seeing development data:**
- the 3.0 presence threshold;
- the 0.5 dose;
- embeddings first;
- the +1.0 spread floor.

The preempt queue's test-only start estimates read days out; the f1 family's preempt jobs started within minutes.

## 7. Prediction for N3 (status lines `PREDICTION_N3` 01:59 and `PREDICTION_N3 amendment` 02:30, before N3 exists)
All items are scored on the chain's final checkpoint, read on its declared native layout on R0-dev, with room-clustered intervals.

| item | prediction | confirmed / falsified / inconclusive |
|---|---|---|
| P1 | direction mean − B1′ (55.36) | ≤ −2.0 / ≥ −1.0 / between |
| P2 | paired N3 − v12b_native, direction mean | point < +2.0 / ≥ +2.0 with lower bound > 0 / otherwise |
| P3 | at least 2 of 3 direction families below B1′ | yes / no |
| P4 | mean of the five slot-independent families below B1′ | yes / no |
| P5 | ≤ 10% of direction answers changed by its slot shuffle, and separately by its wrong-scene reading | yes / no |
| P6 (secondary) | R0-dev macro < 53.60 (the chain's screen fails) | yes / no |

**Causal reading.**
- "The training layout is not the cause" is **supported** if P1 and P2 are both confirmed, and **refuted** if both are falsified.
- Anything else is **inconclusive**: partial recovery under native training can coexist with a cost of the shared objective.
- The thresholds were chosen after seeing R0-dev (v12b_native −4.14). R1-dev chose this endpoint and cannot confirm it.

## 8. Fixes, ranked (what each could claim; what was chosen after seeing development data)
| rank | fix or step | status, cost | when | what it could let the paper claim | chosen after development data |
|---|---|---|---|---|---|
| 0 | tests 1–3 (§6) | built, dry-run; about 5 GPU-h + 2 CPU jobs | now, beside N2/N3 | none (diagnostic) | thresholds, dose, order |
| 1 | **gradient-path probe**: on a fixed batch of Stage-2 training samples at the Stage-2 parent, per-loss gradients on LM parameters by band, with no optimizer step. Losses: QA on masked and unmasked samples, `l_geo`, `l_qmg`, `l_zhi`, SF2, `l_aux_slot`. Outputs: norms, cosines with the direction-QA gradient, the joint clip factor; the vision LoRA's share reported | **specified, not built**: needs new code and a unit test | before choosing a training intervention | none (diagnostic) | the decision to probe (R0-dev) |
| 2 | **mask-off native chain N2m→N3m**: the queued chain with `WHOLE_VIS_MASK_PROB=1e-9` in both stages | **built** (`stage/diag_direction/fix/`): SELFCHECK_PASS both; NOMASK_UNIT_CHECK 17/17; `fill_n3m.sh` tested; about 23 + 20 GPU-h | only if N3 confirms P1 and P2 **and** the band test reads DISTRIBUTED or is not run, **under a new ruling**. N2m is a new adaptive candidate; a second R1-dev read needs disclosure | if it clears N3's criteria and the gate: "trained on the native layout without visual-prefix masking, Spatial-V2 beats a plain fine-tune on the same rows". The geometry sentence still needs the slot and wrong-scene thresholds, and masking off may weaken slot use | the choice to turn masking off; the idea predates R1-dev (the earlier diagnosis' F2). 1e-9 is the off setting, not tuned |
| 3 | a one-factor change targeted by the probe: LM-only clipping, a stop-gradient on the route the probe implicates, or LoRA frozen | not built; each needs code, a unit test of its gradient claim, a smoke run and 43 GPU-h | after the probe | as 2 | the route (from the probe) |
| — | Stage-3-only repair (v1.2c, built by an earlier lane) | 20 GPU-h | not recommended: the loss is present after Stage 2 | — | — |
| — | native half-way merge (r5) | exists | withdrawn by ruling (merged recipe; slot drop −0.35) | — | — |

**Withdrawn after the cross-check:** version 1's "detach slot_text_embeds and the layer-8 reads" fix. The QMG loss also reaches the LM through its own query embedding, later taps backpropagate through earlier layers, and a shared input carries QA gradients too. The probe (rank 1) replaces it.

**What `1e-9` does.**
- Stage 2's preset rewrites an exact 0.0 to 0.25.
- At 1e-9 the mask block draws one `torch.rand` per sample, as at 0.25, and multiplies the prefix by exactly 1 unless the draw is 0.
- The unit check verifies this for the block on CPU. It does not cover CUDA's draw distribution or the rest of the run.
- After N2m, `config_summary` must record 1e-09. The realised drop count is not logged.

## 9. Risks
- **One seed per arm.** The Stage-2 parent and v1.2b share one Stage-2 run.
- **R0-dev resolution and reuse.**
  - Each direction family has about 192 items, so family signs are weak (hard disagrees with R1-dev). The direction mean is the unit this record relies on.
  - R0-dev has been opened per item by several diagnoses.
- **Exploratory endpoint.** R1-dev's verdict chose the direction endpoint. The family split, the correlation and every follow-up choice are exploratory.
- **Merges are non-linear, and depth confounds localization.**
- **Slot dependence is confounded with numeric vs multiple-choice answers.**
- **The training-loss decomposition** separates neither masking nor the joint clip from slower learning.
- **Masking off may reduce slot use.** QA could rise while the geometry sentence fails.
- **Power.**
  - The zero-slot test can detect a deficit-sized presence effect, not a small one.
  - The band test can localize only if one band carries nearly all of the recovery.

## 10. Status
- 01:40 STARTED.
- 01:45 R0DEV_PATTERN.
- 01:59 CAUSE and PREDICTION_N3.
- 02:13 first TEST_READY and FIX_READY.
- 02:17–02:21 cross-check.
- 02:30 PREDICTION_N3 amendment, TEST_READY and FIX_READY (each superseding the 02:13 line), CROSSCHECK.
- Files:
  - tables: `logs/diag_direction/{family_table,slot_family,error_analysis,vis_analysis,vis_strat,train_ce_by_family}.md`;
  - scripts: `stage/diag_direction/*.py`;
  - tests: `stage/diag_direction/{tests,band}/`;
  - fix: `stage/diag_direction/fix/`;
  - cross-check: `stage/diag_direction/codex_read/`.

## 11. Cross-check (Codex `gpt-6.2-astra`, high, read-only, lane `spatial_v2_v11/diag_direction_codex`; `stage/diag_direction/codex_read/final_v1.md`)
**Verdict:** ISSUES (10), 7 blocking.

**Main objection:** the evidence localizes the loss in the LM weights, but neither the existing contrasts nor the four-band test identifies which training intervention would recover it.

**Answer:** accepted. The record now claims localization only and adds:
- the tests that remain cheap: zero-slot, the parent read natively, and the lower-half-only merge;
- a gradient-path probe (specified) as the no-training step toward a mechanism.

It runs a training intervention only after N3 and under a ruling.

| # | finding | answer |
|---|---|---|
| 1 | the "+5.0 lower-LM-only" recovery was never measured: `geo05top10` also swaps the top | accepted: reported as `geo05top10 − top10` = +5.71 [+2.39, +9.01] with the top at B1′'s; `lw:0.5:0` added to the band test as `bgeo` |
| 2 | the stage and layout contrasts leave variables open; the layout changes 25.6% of answers | accepted: stage claims softened (phase-1 comparison −2.8 [−7.6, +2.1]; Stage 3 unresolved); native Stage-2 parent reading built; N3 − v12b_native named as the training-layout test; the LoRA kept open |
| 3 | the slot tests probe content, not removal; headline numbers loose | accepted: claim narrowed to content; zero-slot reading built; signs and counting rates corrected; wrong scene noted as one arm |
| 4 | the band rule can pick the wrong follow-up | accepted: `band_readout_v2.py` (joint resamples, pairwise differences, sum against measured `bgeo`, inconclusive outcomes, one rule shared by status and record) |
| 5 | the detach fix cannot pass its own gradient test | accepted: withdrawn; gradient-path probe specified |
| 6 | the holdout influenced the target; provenance incomplete; N2m needs a ruling | accepted: provenance columns in §6 and §8; N2m only under a new ruling; R1-dev cannot confirm |
| 7 | the N3 prediction's verdicts are underspecified | accepted: item-by-item scoring and a causal reading (§7, 02:30 amendment) |
| 8 | descriptive results stronger in prose than tables | accepted: within-family, room-clustered contrasts (`vis_strat.md`); margin claim withdrawn; fitted CE differences reported; the "masked sample is unanswerable" claim removed |
| 9 | the wrapper can misreport success; the read-out can mislabel bands | accepted: v3 job script (test-only must succeed; the job ID must parse from sbatch's output); read-out binds each file to its weights hash |
| 10 | the RNG claim exceeds the test | accepted: narrowed to the mask block on CPU; post-run check of the recorded value; drop count not logged |

Nothing was rejected.
