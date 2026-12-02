# Why v1.2b under-predicts counts of 3 and 4, and whether to retrain (lane `spatial_v2_v11/diag_v12b_counting_habit`)

Lane on trinity-2-18, 2026-12-01, 20:50-21:40 ET. Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Tags: **[V]** computed or read in this lane; **[R]** taken from the cited record; **[I]** inference.

**Not for the data lane.** This record holds R0-dev composition, aggregate prediction statistics and statistics derived from R0-dev ground truth. No data lane should receive it, and none of it may supply a training rule or a pass criterion.

## Answer
**Both. The mechanism fits a counting limit sharpened by training, but these data do not establish it. The band miss itself is noise-sized.**
- **No answer prior of the v1.1 kind.** v1.2b's training rows put 21.6% of count answers in {3-4}. v1.2b answers {3-4} on 13.5% and gold is 29.4%. A pull toward the training marginal would raise {3-4}, not lower it. v1.1's "5 or more" habit came from rows that were 100% ≥5, and it answered ≥5 on 96% of items whatever the gold.
- **The protocol accounts for part of the gap.** The evaluation shows 16 of the 32 frames the gold was counted on. That alone takes an exact counter of what is visible from 29.4% to 25.7% in {3-4} (3.6 pp, at the generator's own visibility rule). Adding the training rows' size rule as well takes it to 24.2% (5.2 pp). Both oracles pass every band. These are properties of the items, not measured effects on v1.2b, which was never run on 32 frames.
- **The rest is a failure to resolve 3 and 4.**
  - With 3-4 instances visible in the shown frames, v1.2b says "2" on 52.7% of items, against 34.4% for B0 (+18.3 ± 6.0 pp, room-clustered). It does so even when 3 or more are co-visible in a single frame (51.2% against 29.3%).
  - It says "4" on 1.8% of all items, against B0's 8.1% (-6.2 ± 1.5 pp).
  - Its {3-4} answers are 45 threes and 7 fours; B0's are 45 threes and 31 fours. The whole stratum difference between the two arms is the answer "4", and B0's fours are mostly wrong (exact on 2 of the 24 items with 4 visible).
  - B0 is exact as rarely as v1.2b on 3 visible instances (20.3% each).
- **What the evidence does and does not show about the mechanism.**
  - It fits a counting limit the backbone shares, sharpened by training into a default of "2" and a missing "4".
  - A category-conditioned prior learned from the training rows is not supported: the "2" default is strongest (77.8%, n=18) for categories that no training count row names.
  - A wording-conditioned default cannot be excluded without evaluating the model on training-style wording.
- **The miss is 4 items.** That is 0.51 standard errors below the band edge. A model whose true share sits exactly at the edge fails 51% of the time; the posterior probability that v1.2b's true share is inside the band is 0.31-0.33.
- **Ruling: NO_RETRAIN.** No candidate fix is both legitimate and supported by this evidence. A retrain would choose a data mix after seeing the failure, which design 263 forbids, and judging it again on R0-dev would be gate shopping. A new recipe would need a fresh, pre-declared holdout.
- **The decision is the user's, between the gate's verdict and an override:**
  - **hold:** T3 fails, v1.2b is not sealed, and v1.1 stays the reference;
  - **override:** record "T3 FAIL, overridden by the user", seal v1.2b, and disclose the miss and this diagnosis.

## 1. What the training rows say
**Data.** Stage-3 trained on `e05_v3n_r2_all_verified.jsonl` (sha256 `fdeba519…656a`, 7,991 rows). After the launcher's dev_twins exclusion this leaves the same 7,289 rows as `e05_v3n_r2_s2_nodt.jsonl` (sha256 `42678fed…4792`): the row-id sets are nested, the difference is 702 rows, and none of the 7,289 sit on a dev_twins scene [V]. The Stage-2 parent `s2_v12_lm` (`4311adb4…c17e`) trained 1,000 steps on the nodt file [R `reports/receipt_orchard_s2_v12_lm.md`]. Both stages of v1.2b drew their counting rows from the same 464.

**Replay rows carry no counting answer.** The 25% replay is K1 geometry built with `e05_jsonl=None` (`train_stage3.py`:429-444), plus Habitat and Dyn4D. Every replay item is a geometry-only placeholder with labels of -100 throughout and `has_lm_target=False`: K1 (`stage2_data.py`:1236-1250, 1848-1850), Habitat (2769-2784) and Dyn4D (3107-3122) [V].

| Counting answers | {1} | {2} | {3-4} | ≥5 |
|---|---:|---:|---:|---:|
| Stage-3 rows (464 `count_natural`, row-indexed) | 21.6% | 21.6% | 21.6% | 35.3% |
| Stage-2, approximate (rows weighted 1 / rows of their capture) | 19.8% | 20.0% | 22.7% | 37.6% |
| v1.2b's answers on R0-dev (385) | 14.5% | 55.8% | **13.5%** | 16.1% |
| R0-dev gold | 0.0% | 54.0% | 29.4% | 16.6% |
| B0's answers (plus 8.1% "0") | 26.0% | 36.9% | 19.7% | 9.4% |

- **Stage-2 approximation.** Stage-2 is capture-indexed and cycles through each capture's rows (`stage2_data.py`:1866-1883). The approximation ignores Habitat and Dyn4D mixing and the finite run, and does not establish that every counting row was consumed.
- **Counting rows.** 464 of 7,289 QA rows (6.4%), all `count_natural` (`count_3d_instances`). No other family asks for a count, and no row asks for a total across categories [V `logs/diag_v12b/train_count_rows.json`].
- **Exact values.** 1: 100, 2: 100, 3: 70, 4: **30**, 5: 43, 6: 28, 7: 16, 8: 13, then 9 to 61 (64 rows). The draw took equal quotas over the doubling strata and, inside a stratum, sha256 order, so inside {3-4} it kept the natural frequency (K1 candidate pool 3: 205, 4: 109; verified pool 3: 95, 4: 46) [V `logs/e05_v3n/pool_histograms.json`, `stage/e05_v3n/final_r2/draw_report.json`].
- **Wording.** Six paraphrases of the factory's `large_set_count` (66-89 rows each). All ask for distinct, deduplicated 3D instances that are "visible" or "observed across the video frames" (`factory_ref/geo_solver.py`:100-107). R0-dev asks "How many X(s) do we have in this room?" (287 items) or "How many objects are there altogether among the X(s) and Y(s) in this room?" (98 items, a summing form no training row has).
- **What a training count means.** It is the number of instances visible at ≥80 px in some anchor frame of a 320x240 K1 mask, which is ≥20 px on a 160x120 raster. A category with any instance seen only below 80 px is skipped. A greedy cover of frames showing every counted instance goes into `contact_frames_1idx` (`mine_v3n.py`:206-278), and the loader always puts the contact frames among the 16 training views (`stage2_data.py`:1719-1757). **Every counted instance is therefore visible in a frame the model is shown.** R0-dev's gold counts instances down to 8 px at 160x120, 2.5 times smaller by image area than any instance a training row counts.
- **Frames.** 457 of 464 rows have 6 contact frames, plus 10 random fill frames from the 32 anchors. For counts of 3-4, the cover needs 1 frame in 33% of rows, 2 in 51% and 3+ in 16%, so most training 3-4 rows already require integrating across views.
- **Sources.** ScanNet++ 263, ARKitScenes 140, ScanNet 61; 142 labels; 161 captures. R0-dev is ScanNet++ only, so it cannot be split by source dataset.
- **Old Stage-2 parent** (`5529a5a3`, v1.1's parent): its only counting family was `large_set_count_ge5` (511 rows, all ≥5) [R `reports/E05_V3N_REPORT.md`]. That is the origin of the 96-97% "≥5" habit of v1.1 and that parent.

**Verdict on Q1.** At the stratum level the training prior **opposes** the shortfall: 21.6% in {3-4} against v1.2b's 13.5%. v1.2b also departs from its training marginal toward the evidence on {2} (+34 pp) and ≥5 (-19 pp). At the value level the draw is thin at 4 (6.5% of rows), and 2 is the most frequent count ≥2. Where v1.2b's misses land fits that value mix, but the data do not establish it as the cause.

## 2. Prior or perception
**What the design allows, and what this lane did.** The rules:
- Design v2 §4 (`reports/design_s3_redo_v2.md`:260-264): R0-dev is read once per candidate; no threshold, data mix, step count or stopping point is tuned on it; a completed evaluation is never repeated.
- Outcome 3 (addendum A3.1): "Do not seal. Diagnose." The addendum's own §1.2 computed per-class aggregates from stored per-item predictions.

What this lane did:
- No model was run, and no evaluation or gate job was repeated.
- From the gate's stored predictions and R0-dev's gold I recomputed per-item MRA, strata and contrasts. The candidate's matches the registry's 52.75 exactly.
- **Beyond re-aggregating stored scores**, I reopened R0-dev's ground truth. I ran the R0 generator's own library (`r0lib.py`, 160x120 point-splat raster, byte copy in `stage/diag_v12b/r0gen_code/`) on its cached ScanNet++ scenes on trinity-1-18; the script reads only and writes nothing there. The result is per-item visibility counts saved in `stage/diag_v12b/r0dev_{vis16,covis}_items.jsonl`. These reproduce all 385 stored golds exactly (0 mismatches) before counting the 16 shown frames.
- The shown frames are anchors [0,2,4,6,8,10,12,14,17,19,21,23,25,27,29,31]: `_uniform_indices(32,16)`, with no contact frames or frame references for counting items (`stage3_data.py`:658-661, 1259-1261).
- The design does not forbid this use, but it is a further use of the development set. It stays exploratory: no prompt, row, rule, data mix or pass criterion may come from it.

**(a) Predicted stratum given gold stratum** (cells: v1.2b | B0; `logs/diag_v12b/r0dev_count_aggregates.out`):

| gold (n) | pred {1} | pred {2} | pred {3-4} | pred ≥5 | pred 0 |
|---|---|---|---|---|---|
| 2 (208) | 40 \| 63 | 138 \| 95 | 19 \| 25 | 11 \| 6 | 0 \| 19 |
| 3-4 (113) | 13 \| 27 | 58 \| 37 | **23 \| 28** | 19 \| 10 | 0 \| 11 |
| ≥5 (64) | 3 \| 10 | 19 \| 10 | 10 \| 23 | 32 \| 20 | 0 \| 1 |

- **B0 passes the {3-4} band by scatter.** 48 of B0's 76 {3-4} answers fall on gold-2 or gold-≥5 items. Recall on gold-{3-4} is 20.4% for v1.2b and 24.8% for B0 (-4.4 ± 4.7 pp).
- **Signed error grows with the count.** For v1.2b the mean signed error is +0.17 at gold 2, -0.54 at gold 3 and about -3.5 to -11 at gold ≥7.
- **MRA by gold count.** v1.2b against B0: gold 2 69.0 / 49.4, gold 3 37.7 / 31.4, gold 4 27.4 / 20.6, gold 5 51.6 / 25.8. A constant answer of "2" scores 63.1 on these items; v1.2b scores 52.75 and B0 37.95.

**(b) An exact counter of the shown frames** (`logs/diag_v12b/vis_threshold_sweep.out`; 59 of 385 items have a gold instance no shown frame contains at the generator's rule):

| rule | {1} | {2} | {3-4} | ≥5 | 0 | T3(a) |
|---|---:|---:|---:|---:|---:|---|
| gold: 32 frames, ≥8 raster px | 0.0 | 54.0 | 29.4 | 16.6 | 0.0 | pass |
| 16 shown frames, ≥8 px (generator rule) | 5.5 | 52.7 | 25.7 | 14.8 | 1.3 | pass |
| 16 shown frames, ≥20 px (training rule) | 9.4 | 50.4 | 24.2 | 14.0 | 2.1 | pass |
| 16 shown frames, ≥64 px | 14.5 | 45.5 | 21.8 | 12.7 | 5.5 | pass |
| best single shown frame, ≥20 px | 29.4 | 45.5 | 17.1 | 6.0 | 2.1 | fails {1} |

The raster is a mesh-vertex splat, not the K1 masks the training rule uses, and it does not prove an object is recognizable in RGB.

**(c) What v1.2b answers given what is visible** (training-rule visibility; `value_given_visible_t20.json`, `covis_aggregates_t20.json`, `paired_contrasts.out`):

| visible in shown frames | n | v1.2b exact | B0 exact | v1.2b says "2" | B0 says "2" |
|---|---:|---:|---:|---:|---:|
| 2 | 194 | 68.6% | 47.9% | 68.6% | 47.9% |
| 3 | 69 | 20.3% | 20.3% | 58.0% | 34.8% |
| 4 | 24 | **0.0%** | 8.3% | 37.5% | 33.3% |
| 3-4, with ≥3 co-visible in one frame | 41 | 7.3% | 19.5% | 51.2% | 29.3% |

- **Not explained by reading one frame.** With 3-4 visible, v1.2b's rate of saying "2" is 70% / 50% / 51% when at most 1 / exactly 2 / 3 or more share a frame. With 3 or more in one frame, it matches that frame's count on 12.2% and still says "2" on 51.2%.
- **Two instances that never share a frame** (n=67): v1.2b says 2 on 64.2% (B0 46.3%). This does not prove integration across views, since a default of "2" would give the same answer.
- **Unbiased on average.** Against training-rule visibility, v1.2b's mean signed error is -0.05 (B0 -0.15).
- **Robust to the visibility rule.** From 8 to 256 raster px, v1.2b says "2" on 45-55% of items with 3-4 visible (B0 29-36%) and lands in {3-4} on 19-25% (B0 29-38%). The second contrast at the training rule is -8.6 ± 5.7 pp; its interval includes 0. B0's "0" answers touch only 5 of these 93 items.

**(d) A category-conditioned training prior, the cross-check's strongest alternative** (`logs/diag_v12b/category_prior_test.json`). 178 of the 287 single-category items name a category that also labels training count rows (56 labels). On items with 3-4 visible, v1.2b says "2" on:
- 57.1% when that category's training counts are mostly ≤2 (n=14; B0 50.0%);
- 43.3% when they are mostly ≥3 (n=30; B0 23.3%);
- **77.8% when no training count row names the category** (n=18; B0 44.4%).

A prior learned per category would be strongest where training taught it. Instead the default is strongest where training taught nothing. That argues against a category-conditioned prior, though the counts are small. A wording-conditioned default ("How many X(s) do we have in this room?" is never a training wording) is not tested here.

**Verdict on Q2.**
1. **The protocol** (16 of 32 frames, and tiny instances the training never counts): 3.6-5.2 pp of the gap for an exact counter.
2. **Resolution in the 3-4 range.** Both models fail it (equal exact rates at 3 visible), but they fail differently: v1.2b answers "2" where B0 scattered (+18.3 ± 6.0 pp) and has nearly dropped "4" (-6.2 ± 1.5 pp).

The training-added component is real as an output difference. Its cause (the training value mix, generic sharpening by fine-tuning, or the unfamiliar wording) is not established. Separating these needs v1.2b's answers on held-out K1 training-scene count rows, with both wordings: a GPU evaluation this lane may not run.

## 3. Real or noise
`logs/diag_v12b/q3_noise.json`; 52 of 385 in {3-4}; passing needs 56 (14.4% × 385 = 55.44).

| quantity | value |
|---|---|
| observed share | 13.51% |
| binomial SE (plug-in) | 1.74 pp |
| room-clustered bootstrap SE (98 rooms, 20,000 resamples) | 1.69 pp |
| distance below the band edge | 0.89 pp = 4 items = 0.51 SE |
| P(fail) for fresh items when the true share is exactly 14.4% | 0.51 (exact binomial: fewer than 56 of 385) |
| one-sided p, H0: true share ≥ 14.4% | 0.34 |
| posterior P(true share inside 14.4-44.4%) | 0.33 (uniform prior), 0.31 (Jeffreys) |
| share of room-bootstrap resamples at or above 14.4% (a tail fraction, not a posterior) | 0.29 |
| 95% interval for the true share | 10.3-17.3% (Clopper-Pearson) |
| predicted {3-4} share minus gold, paired over items | -15.8 pp, paired SE 2.72 pp (90 gold-{3-4} items answered outside, 29 answered inside wrongly): 5.8 SE |

- **The miss of the band is not distinguishable from noise.** v1.2b is about twice as likely to sit below the edge as above it.
- **The shortfall relative to gold is real** (5.8 paired SE). Its sources are in §2.
- **These numbers describe item sampling only.** None estimates how often a re-trained checkpoint of the same recipe would pass on these same items; training-run variation is measured nowhere.
- **The band does two jobs here, one as designed and one not.**
  - Design 334 sized ±15 pp to admit "an evidence-following model with a systematic one-count overcount". It did not consider the protocol's frame subsampling, which costs an exact counter 3.6 pp of {3-4}.
  - Nor did it consider a model that stops scattering. A marginal-share band passes B0, whose {3-4} answers come mostly from the wrong items, and fails v1.2b. Against B0, v1.2b lands in {3-4} on gold-{3-4} items about as often (-4.4 ± 4.7 pp) and counts 2s far better (+20.6 ± 4.5 pp).
  - It does catch an output difference training added (the "2" default and the missing "4"). At the stratum level that difference is within noise of the edge.

## 4. Candidate fixes
Families near their floors on R0-dev: direction medium -6.19 vs v1.1 (allowance 8.71, margin 2.5 points), direction hard -3.12 (8.08), room size -12.65 vs B0 (reported, not gated). Any retrain re-rolls every family. A retrain costs about 5 h of the 4-GPU slot (tonight's run: 4 h 54 min) plus about 1.5 h of 1-GPU gate jobs. Everything downstream waits on it: the six benchmarks, the 20-hour LIBERO fine-tune and navigation.

| Fix | What it changes | Rests on | Expected effect | Risk | Cost | Ruling |
|---|---|---|---|---|---|---|
| **A. More {3-4} rows, or fewer {1} rows** (verified pool or generator) | `count_natural` stratum quotas | R0's count selection: single categories need ≥2 seen instances and totals need one of each, hence no gold 1s. Real rooms run the other way: 1 is the most common count (63% of K1 candidates) and 4 is half as common as 3 | Moves answers, not counting. v1.2b already answers {3-4} 8 pp below its training share, so a stratum prior does not set it; extra mass would turn correct 2s (54% of R0-dev) into 3s. That benchmark items share R0's selection is not shown | Teaches R0's selection rule; re-rolls the near-floor families | Unused verified rows: about 8 in {3-4} and about 16 fours; more need Gemini verification; then the retrain | **Reject**: copies a benchmark's selection convention, chosen after seeing the failure (design 263) |
| **A′. Equal values within a stratum** (3 = 4; 5-8 equal) | value mix inside strata | a general balance rule of the letter-uniformity kind, but chosen after seeing v1.2b's missing "4" | Leaves the "2" default (2 stays the most frequent value ≥2); the "4" gap's cause is unestablished | as A | as A | **Reject now**: selected after the failure |
| **B1. All 32 frames at evaluation** | the evaluation protocol for every arm and benchmark | true of the task: the gold counts 32 frames | Removes the 3.6-pp frame component for an exact counter; v1.2b's response to it is unmeasured | Changes evaluation after a dev read; v1.2b trained on 16 views; changes every benchmark number | evaluation only | **Out of scope**: a protocol must be fixed before any reading |
| **B2. Uniform training views for count rows** | count rows lose their guaranteed cover frames | true of scenes: walkthroughs miss objects | With full-count labels: teaches guessing unseen instances, a prior. With labels recomputed per view set: trains what v1.2b already does. Neither touches 3-4 resolution | as A | code or row change, then the retrain | **Reject** |
| **C. More 3-4 counting supervision with co-visible instances** | dose of one family | true of scenes, but the trigger and the dose come from R0-dev | Uncertain: v1.2b already trained on these 100 rows in two stages (about 1.65 passes in Stage-3) with a frozen vision tower; more may sharpen the default rather than the counting | as A | generator plus Gemini verification, then the retrain | **Reject now**: chosen after the failure, with no evidence it changes resolution |
| **D. Totals across categories** (taxonomy family "counting & totals", left out as a scope choice) | adds a family | the pre-registered taxonomy | Unknown. Totals show the same shortfall (gold {3-4} 34 of 98, predicted 17) as single categories (79 of 287, predicted 35) | adding it now is triggered by the dev set | as C | **A later round only**, pre-declared and disclosed |
| **E. No retrain; the user holds or overrides** | none | the evidence above | On R0-dev v1.2b's counting MRA is +14.8 over B0 and +37.5 over v1.1; its effect on the benchmarks is unmeasured | An override selects a checkpoint after seeing its miss: record "T3 FAIL, overridden"; the "2" default and missing "4" ship downstream | 0 | **The ruling** |

## 5. Retrain
**NO_RETRAIN.** No data change is both legitimate and supported.
- **Same recipe:** a re-roll would be gate shopping on a noise-sized miss; a pass would show no fix.
- **Changed recipe:** it would choose its data mix after seeing this failure, which design 263 forbids, and judging it on R0-dev would be the development set's third adaptive use (references shaped the addendum; R0-dev judged v1.2b).
- **Any new recipe** needs a fresh, pre-declared holdout and a criterion that requires better counting, not only a share in a band. An example: {3-4} recall on gold-{3-4} items above v1.2b's 20.4%, together with the T3 bands.

## Cross-check
The Codex CLI (`gpt-6.2-astra`, lane `spatial_v2_v11/diag_v12b_codex`) hit its usage limit after two minutes (21:16 ET; it lifts at 01:12 ET). The same model ran through `nv_agent.sh --read-only --model astra-6.2 --effort high` (served model attested `openai/openai/gpt-6.2-astra`; run `/scratch/jjyeung/nv_agent/runs/diag_v12b_astra62_20261202T021724Z`; verdict `reports/review_diag_v12b_counting_codex.md`): **ISSUES**.

**Confirmed:** the training marginal, the shown-frame indices, the oracle shares, the 0-mismatch gold reproduction, the "2" and "4" contrasts and the section-3 arithmetic.

**Changed after the read:**
- "mostly perception" became "consistent with, not established", and §2(d) now tests its named alternative;
- the frame attribution is 3.6 pp for frames alone and 5.2 pp with the size rule;
- the statistics are relabeled, the paired SE against gold is added, and the unsupported re-roll pass probability is removed;
- the extra use of R0-dev ground truth is disclosed precisely;
- D's claim about where the miss sits is corrected, and E's benchmark claim is removed;
- the override is recorded as "T3 FAIL, overridden".

## What I could not determine
- **The origin of the training-added "2" default and missing "4".** Candidates are the training value mix, generic fine-tuning sharpening and R0-dev's unfamiliar wording. Deciding needs v1.2b's answers on held-out K1 training-scene count rows in both wordings, a GPU evaluation.
- **v1.2b's answers on 32 frames.**
- **Training-run variation** of the {3-4} share.
- **Effects on the benchmarks' counting families**, which this lane did not read.

## Files
- **Scripts** (`stage/diag_v12b/`):
  - `train_count_rows.py` (Q1);
  - `r0dev_count_aggregates.py`;
  - `r0dev_vis16_remote.py` and `r0dev_covis_remote.py`, run on trinity-1-18 as `ssh trinity-1-18 'cd /scratch/jjyeung/orch_n30/b10_reserve && NWORK=16 … /scratch/jjyeung/envs/p1cpu/bin/python -B -' < script`;
  - `vis_threshold_sweep.py`, `covis_aggregates.py`, `value_given_visible.py`, `paired_contrasts.py`, `category_prior_test.py` (Q2);
  - `q3_noise.py` (Q3);
  - generator copies `r0gen_code/{gen_questions.py (efc782a0, the r0gen-v2 hash in the R0 record), r0lib.py}`.
- **Outputs:** `logs/diag_v12b/*.json|*.out`.
- **Per-item intermediates** (derived from R0-dev ground truth; diagnosis only):
  - `stage/diag_v12b/r0dev_vis16_items.jsonl` (sha256 `dd7052a5…3f7e`);
  - `stage/diag_v12b/r0dev_covis_items.jsonl` (sha256 `76b0ade2…5941`).
- **Cross-check:** `stage/diag_v12b/codex_read/` (prompts, run scripts, transcript, status).
- **Environment:** `/scratch/jjyeung/envs/planner_local_v1/bin/python -B` locally; `/scratch/jjyeung/envs/p1cpu/bin/python -B` on trinity-1-18.
