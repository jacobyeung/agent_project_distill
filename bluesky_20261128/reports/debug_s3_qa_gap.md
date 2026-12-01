# Debug: why the sealed Spatial-V2 v1.1 checkpoint answers spatial questions like the plain backbone (lane `spatial_v2_v11/debug_s3_qa_gap`)

Lane `spatial_v2_v11/debug_s3_qa_gap`, trinity-2-18, 2026-12-01 03:19–03:51 EST. Status: file analysis complete; GPU test G1 prepared and dry-run checked, not submitted.
Brief: `bluesky_20261128/briefs/brief_debug_s3_qa_gap.md`. All relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`.
Scope rules kept: no GPU job and nothing submitted to `general`/`advanced`, no Git, no deletions, no answer re-graded by hand; scores come only from the `score`/`correct` fields the official scorer wrote.

**Summary.** The QA fine-tune did move the model: on vsi5130 it agrees with `B0` on only 30% of answers. It moved it toward its training data's answer distribution. Stage-2 trained the LM on 5,476 E05 v2 rows and Stage-3 on 4,641 of the same rows; they contain no lettered multiple-choice question, counts only ≥5, object sizes only <30 cm and no room size. On vsi5130 the model gains 9–21 points on direction, distance and order, and loses 34 on counting (95% of its counting answers are ≥5; `B0` 11%), 29 on room size and 9 on object size; the two cancel. On dsi its untrained letter choice drifts to `A`. `B1` gained because its direct VQA rows covered VSI's task families, and its gain does not carry to ReVSI's variants. 835 of dev_twins' 1,081 items are Stage-2 training rows. Fix: add coverage rows (full-range counts and sizes, lettered multiple choice in the evaluator's rendering) to Stage-3's QA data and redo Stage-3 with otherwise sealed settings (1,000 steps, about 4.1 h on 4 H100s). G1 (Stage-2 parent on a fixed slice, 1 GPU, under 1 h) decides whether Stage-2 already holds the priors.

## Question
Stage-3 (`s3_v11_final`, Orchard job 178221, bundle `9d0dbf45…c77ad`) scores at `B0` on vsi5130 (51.11 vs 51.05) while `B1` (`m544`) scores 63.57; it loses 4.7 to `B0` on dsi; its one clear gain is dev_twins (+26.6). Why did the QA fine-tune not move the model where `m544` did, and must Stage-3 be redone?

## Hypotheses, each with the observation that would refute it (written before any test)

| id | hypothesis | observation that would refute it | cheapest test |
|---|---|---|---|
| H1 | Stage-3 barely changed the language model (600 steps, LM LR 2e-6, about 1.5 epochs, LM loss a small share of the total). | (a) The new model's vsi5130 answers agree with `B0` no more often than `B1` agrees with `B0`; or (b) the model learned its own training distribution (large gain on a held-out-scene split of the same QA generator), which shows the LM did move. | Agreement tables; dev_twins (an E05 split) gain; train log. |
| H2 | Evaluation asks in a format that differs from the Stage-3 training format (system text, question/option rendering, image/slot tokens, answer target), so what Stage-3 learned does not show. | Rendering the training sample (`stage3_data.py`) and the evaluation prompt (`eval_7bench_qa.py`) gives the same token-level template, or the differences are confined to parts that cannot change the answer. | Code read, side-by-side render. |
| H3 | Stage-3's QA data (E05, 4,641 rows) differ from `m544`'s data in categories, question templates or answer format, so they do not teach what vsi5130 measures. | E05 covers the vsi5130 categories where `B1` gains, in comparable volume and the same answer format as `m544`'s QA rows. | Per-category gain tables vs E05 category counts; `m544` records. |
| H4 | Whole-visual-input masking (0.25) and 25% replay hurt: the model learns to answer from text priors, or QA gets too few effective samples. | The new model's answers on vsi5130 are no less image-dependent than `B0`'s (similar per-category answer diversity, no collapse onto constant answers). | Answer distributions per category (entropy, mode share). |
| H5 | The Stage-2 geometry stage moved the model away from the backbone in a way that costs dsi (and possibly vsi5130). | The dsi loss sits in categories Stage-3 QA trains directly, or a Stage-2-bundle evaluation (GPU test) scores at `B0` on dsi. | Per-category dsi table; GPU test G1. |
| H6 | Decoding artifacts at evaluation (32-token cap, 435 truncated multiple-choice answers parsed to a letter) misstate the model. | Truncated rows score like non-truncated rows of the same category, and their parsed letter equals the first answer token. | Truncated vs non-truncated scores; raw text read. |
| H7 | `B1`'s vsi5130 gain is benchmark-specific (training templates close to VSI-Bench, or answer priors), not general spatial skill, so "the gap to `B1`" is not a Stage-3 deficit alone. | `B1`'s gain spreads over categories that need visual evidence and carries to revsi999 (same task families) and vsti450. | Per-category tables on vsi5130 vs revsi999/vsti450; `B1`'s answer diversity. |
| H8 | The dev_twins gain is familiarity (scenes seen by Stage-2, or the E05 generator's templates and units shared with Stage-3 training), not transferable geometric skill. | The gain is as large in categories/scenes that neither Stage-2 nor Stage-3 saw, and is matched by gains on other benchmarks in the same task families. | dev_twins split by category and scene provenance. |

## Results

### R1. The Stage-3 model moved far from `B0` on vsi5130; its gains and losses cancel (refutes H1 for vsi5130)
Table: `logs/debug_s3_qa_gap/a1_out.md` (script `a1_categories_agreement.py`, stored predictions only).
- Identical parsed answers on vsi5130: NEW vs `B0` 30.2%, NEW vs `B1` 29.3%, `B0` vs `B1` 30.6%; the same model in two environments (`B0` banked vs rebuilt) agrees 90.7%. The new model is as far from `B0` as `B1` is. Same on revsi999 (NEW=`B0` 12.9% vs `B0`b=`B0`r 88.0%) and dsi (59.5% vs 97.4%).
- vsi5130 per category (`B0` and `B1` columns = mean of banked and rebuilt readings; macro contribution = category difference / 10): gains on five of six multiple-choice categories and on absolute distance, large losses on three numeric categories.

| vsi5130 category | n | NEW | `B0` | `B1` | NEW−`B0` | `B1`−`B0` |
|---|---:|---:|---:|---:|---:|---:|
| object_rel_direction_easy | 217 | 74.2 | 53.5 | 85.3 | +20.7 | +31.8 |
| object_rel_direction_medium | 378 | 69.0 | 52.3 | 82.5 | +16.8 | +30.3 |
| object_rel_direction_hard | 373 | 58.5 | 44.1 | 58.6 | +14.3 | +14.5 |
| object_rel_distance | 710 | 63.8 | 54.7 | 63.7 | +9.1 | +9.0 |
| obj_appearance_order | 618 | 68.3 | 59.4 | 66.4 | +8.9 | +7.0 |
| object_abs_distance | 834 | 43.1 | 38.6 | 47.4 | +4.5 | +8.8 |
| route_planning | 194 | 34.5 | 35.1 | 46.7 | −0.5 | +11.6 |
| object_size_estimation | 953 | 56.6 | 65.7 | 67.8 | −9.2 | +2.1 |
| room_size_estimation | 288 | 25.3 | 54.4 | 55.8 | −29.1 | +1.3 |
| object_counting | 565 | 17.8 | 52.0 | 61.1 | −34.1 | +9.2 |
| macro | 5130 | 51.11 | 50.97 | 63.54 | +0.14 | +12.56 |

  Sum of macro contributions: +7.4 from the six categories that gain, −7.3 from counting (−3.41), room size (−2.91), object size (−0.92) and route planning (−0.05).
- The losses are answer-prior collapses, not noise: on vsi5130 counting the new model answers `5` on 67% of questions and `6` on 19%, and 95% of its answers are ≥5 (`B0` 11%; median 5 vs `B0` and `B1` median 2). Room size: median 6.2 m² (p10 1.7) vs `B0` 15 and `B1` 17.7. Object size: 6% of answers are exactly `25.6`. revsi999 repeats the pattern (counting_single −30.0 with 70% `5`; room size −25/−26; object size −7.3; multiple-choice categories gain).

### R2. The Stage-3 QA data cannot teach those categories and plants the priors seen in R1 (supports H3)
Table: `logs/debug_s3_qa_gap/a2_out.md` (script `a2_e05_profile_overlap.py`; data `stage/debug_s3_qa_gap/e05/e05_v2_all_verified.jsonl`, sha256 `30e40631…ce96` = GCS sidecar, the file both Stage-2 and Stage-3 launchers stage).
- 4,641 Stage-3 rows, 10 task families (metric distance 22%, relative size 11%, multi-instance distance 11%, chiral direction 20%, out-of-view range 9%, counting 9%, camera motion 15%, small-object size 3%). Zero multiple-choice rows (no lettered options in any prompt); answer types numeric 2,792, categorical 1,432, integer 417.
- Every counting target is ≥5 (`large_set_count_ge5`: 5→107, 6→85, 7→38 … max 57; 0% below 5). The new model's vsi5130 counting answers (67% `5`, 19% `6`) are this training prior.
- No room-size question exists. Sizes are only `small_object_size_lt30cm` (148 rows, all <30 cm, in cm/in/m/ft). Distances and displacements are asked in m, ft, in or cm at random (units m 1,226, in 699, cm 721, ft 671), so numeric magnitudes in the targets span 0.1 to 1,460.
- Chiral-direction labels are skewed: `toward` → `front` 56%, `away` → `back` 58%; on dev_twins the new model answers `front` 57% (toward) and `back` 55% (away).

### R3. Truncation does not explain the tie (refutes H6)
On vsi5130 the 311 truncated multiple-choice answers score at or above the non-truncated answers of the same category (object_rel_distance 70.1 vs 60.9, rel_direction_hard 69.6 vs 56.9, rel_direction_medium 80.8 vs 68.2; rel_direction_easy 64.3 vs 74.9 on 14 rows). `generate_zero_tool` stores the first `<answer>` payload as `pred_text` (`stage2_model.py` 4577–4582), so the scored letter is the model's first committed answer.

### R4. dev_twins: 835 of its 1,081 items are Stage-2 training rows (H8: familiarity, and more than the brief states)
- 835 dev_twins items have a qid suffix equal to an E05 `row_id` AND an identical question text; they are exactly the 835 E05 rows on the 30 held-out scenes. The other 246 are derived twins not in E05 (`motion_yaw_*` 160, `relative_size_neighbor_guard_swap` 86).
- Stage-3 removed those rows, but Stage-2 (`logs/s2_v11_full1000/config_summary.json`: `e05_join_stats.matched=5476`) trained the LM on all 5,476 rows with the same `<answer>{canonical_answer}</answer>` target (LM loss 2.10 → 0.14 over 1,000 steps). So Stage-2 saw these 835 questions with their answers; "seen by an earlier stage's geometry training" understates it.
- The gain sits in the E05 families (chiral +51/+60, counting ≥5 +44, camera motion +35/+36, small size +28, metric distance +25). On the derived `motion_yaw_*` twins (160, not in E05) the new model scores 1.25% and 0%: 159 of its 160 answers are `right`/`left`, the parenthetical synonyms in the question ("clockwise (right) or counterclockwise (left)"), which the strict label parser does not accept (the design record notes the same for `B0`). Answers differ between the two members of a yaw-reversal pair in 48/80 pairs (`B1` 56/80, `B0` 4/80).

### R5. dsi: the loss comes with a shift toward letter A in an untrained answer format (bears on H3/H5)
Table: `logs/debug_s3_qa_gap/a3_out.md` (script `a3_letter_bias.py`).
- dsi is all multiple choice. The new model answers `A` on 36% of dsi questions (`B0` 16%, `B1` 14%); its `A` answers score 34 vs 46 for `B0`'s `A` answers. Of the net loss of 36 questions vs `B0` (140 lost, 104 gained), 18 come from the 229 questions where the new model switched to `A` (77 lost, 59 gained). By augmentation the loss is largest on `reverse_hflip` (22.2 vs 29.0) and `hflip` (49.2 vs 54.6); `reverse` is level (29.0 vs 28.6).
- The same shift appears on every multiple-choice benchmark (A share: vsi5130 35% vs 26%, revsi999 41% vs 24%, vsti450 47% vs 41%, egoexo4d_2ab 64% vs 5%). 354 multiple-choice answers are longer than one letter, mostly a letter plus a number such as `A; 3.38` (a letter plus a distance), which the parser reads as the letter.
- No Stage-2 or Stage-3 QA row has lettered options (R2), so nothing in training anchors the letter choice. Which stage caused the shift is not decidable from files (G1).

### R6. Training and evaluation share one format; only the content differs (refutes H2 as a format mismatch)
Render: `logs/debug_s3_qa_gap/a4_out.md` (script `a4_render_formats.py`, Qwen3.5-9B chat template + tokenizer of snapshot `c2022362`).
- Same in both: ChatML user turn with no system text, the line `Frame indices (1-indexed): [...]` before the question, the trailing `<think>` stub stripped (`stage2_data.py` 716–719 vs `stage3_data.py` 588–598), generation starting after `<|im_start|>assistant\n`, answer form `<answer>X</answer><|im_end|>`, 16 views at 320×320 with the same normalization, timestamps min-max normalized over the 32-anchor grid (`data_k1_local.py` 344–353 vs `select_zero_tool_eval_views` `anchor_norm`), images entering as a visual prefix through the same `forward`; cold-reload KV-cache vs full-forward difference 2.5e-5.
- Different: the question content. Evaluation appends lettered options (`\nA. …\nB. …`) and expects a letter; no training row has options. VSI wording ("How many table(s) are in this room?", "in square meters") is not an E05 template. These are coverage gaps in the data (H3), not a rendering mismatch.
- Each training target has about 12 supervised tokens, 8 of them fixed format tokens (`<`,`answer`,`>`,`</`,`answer`,`>`,`<|im_end|>`,`\n`).

### R7. Training logs: QA loss flat because Stage-2 had already fit the same rows
Table: `logs/debug_s3_qa_gap/a5_out.md` (script `a5_train_logs.py`).
- Stage-3: global batch 16 (1 × grad-accum 4 × 4 ranks), 600 steps = 9,600 samples, about 7,200 QA = 1.55 passes over 4,641 rows. LM peak LR 2e-6, cosine to 5% after 30 warmup steps (LR integral 315 peak-steps). Pre-clip grad norm median 8.9 against a clip of 1.0, so every step is clipped. Trainable: LM 8.95 B, frontend 0.15 B, heads 0.18 B, vision LoRA 0.86 M; base vision frozen.
- QA-sample LM loss (logged `l_lm`/0.75, since replay samples contribute 0): 0.34 (steps 1–50) → 0.36 (276–325) → 0.31 (551–600). It starts low because Stage-2 already trained the LM on the same E05 rows: 1,000 steps, LM LR 2e-6, about 9,500 QA samples = 1.7 passes over all 5,476 rows, `l_lm` 2.10 at step 1 → 0.23 by steps 51–100 → 0.15 at the end (`logs/s2_v11_full1000/train_log.jsonl`; `stage2_data.py` identical in both code tars).
- Combined E05 exposure: about 16,700 QA samples. `m544`: full fine-tune, LM LR 6e-6, 544 steps × 288 rows/step of which 128 are direct VQA rows (about 70,000 VQA samples) drawn from a 121,703-row direct VQA reference, warm-started from CP1 m200. The direct rows cover relative direction, relative distance, object size, room size, counting and totals, appearance order and route planning, i.e. VSI's task families (`reports/m544_recovery_read_20261130.md` Q1, `reports/w1_student_state.md`:9,21–23, `distill_design/LEG_S1_TREE_20261111.md`:15). Per the scene census, the lineage's sources have no direct VSI-Bench, ReVSI or VSTI scene hits (`distill_design/BENCH_SCENE_EXCLUSIONS_20261108.md` answer paragraph).

### R8. `B1`'s vsi5130 gain does not carry to ReVSI's variants of the same tasks (supports H7)
From `a1_out.md`, `B1`−`B0` on revsi999: gains on the VSI-shaped variants (direction forward_easy +40.0, forward_hard +26.7, route +23.0, distance closest +11.3, counting_single +5.5) and losses on the variants VSI-Bench does not ask (direction backward_easy −38.5, backward_hard −10.0, distance farthest −12.5, counting_multiple −22.2, room size single −16.4, multiple −9.7); net +0.4. On vsti450 `B1` loses 6.5. `B1`'s +12.5 on vsi5130 is in-domain training on VSI's task families and question forms, not a general spatial gain the new model failed to learn.

## Hypothesis status

| id | status | deciding evidence |
|---|---|---|
| H1 too-weak training | refuted | Answers agree with `B0` on 30% of vsi5130 (same-model floor 91%); 96% of counting answers on a fixed slice are ≥5 (`B0` 7.5%) (R1, G1 reference). The dev_twins gains are partly recall of Stage-2 training rows (R4), so they are not used here. |
| H2 format mismatch | refuted as a rendering problem | Token-level render identical for everything training contains (R6). The untrained part is content: lettered options and VSI wordings, which belongs to H3. |
| H3 data differ from `m544`'s | supported, primary cause | E05 has no lettered multiple choice, counts only ≥5, sizes only <30 cm, no room size (R2); the model's vsi5130 losses are exactly these supports (R1); `m544`'s direct VQA covered VSI's families (R7). |
| H4 masking/replay | not separable from files | WholeVisMask zeroes only the L0 visual prefix and keeps the SE(3)/relational slots live (`stage2_model.py` 2971–2977), so masked samples are not blind. No file contrasts masked and unmasked training. |
| H5 Stage-2 moved the model, costing dsi | open | dsi loss comes with an untrained-format letter shift (R5); which stage caused it needs G1 (D2). |
| H6 decoding artifacts | refuted | Truncated answers score at or above non-truncated ones in the same categories (R3). |
| H7 `B1`'s gain is VSI-specific | supported | `B1` gains on VSI-shaped ReVSI variants and loses on the others, net +0.4; loses 6.5 on vsti450 (R8). |
| H8 dev_twins gain is familiarity | supported, stronger than stated | 835/1,081 items are Stage-2 training rows with identical text; gains sit in E05 families (R4). |

## Rejected explanations
- "Stage-3 barely moved the model" (H1): the model moved as far from `B0` as `B1` did; the vsi5130 tie is +7.4 macro points of gains on direction, distance and order cancelled by −7.2 from counting, room size and object size (R1).
- "The prompt or answer format at evaluation differs from training" (H2): the rendered training sample and evaluation prompt share every structural element (R6). Changing the evaluation format would be tuning on the benchmarks, and no consistency argument supports it.
- "Truncation at 32 tokens hides answers" (H6): truncated rows score as well or better (R3).
- "More steps or a higher LM learning rate" as the fix: trained at 2e-6 in Stage-2 and Stage-3, the LM already moved 95% of vsi5130 counting answers to ≥5, so the learning rate is not the binding constraint; with the same data, more training would push the same priors harder.

## Proposed fix: change Stage-3's QA data, not its settings or the evaluation
Cause, as far as the files establish it: the zero-tool QA data of Stage-2 and Stage-3 (E05 v2) covers only the tails of the answer spaces that evaluation asks (counts ≥5, objects <30 cm), none of room size, and no lettered multiple choice. The model learns those label supports as priors and applies them to every counting, size and room question; lettered questions fall back on an untrained letter choice. `m544` gained on vsi5130 because its direct VQA rows covered VSI's task families.

Change (one variable: the QA rows; every other Stage-3 setting stays as sealed):
1. Data `E05 v3c` = the 5,476 E05 v2 rows unchanged + coverage rows generated on the same K1 training captures with the E05 factory's ground-truth operators (`count_3d_instances`, `obb_size`, `surface_gap`, `relative_size`, `ego_polar`, `camera_motion`, per-anchor first-seen frames), same row schema (`prompt`, `gt_solver.canonical_answer`, `contact_frames_1idx` ≤16, `canonical_room`, `exclusion_sha256 = a86f177c…`), same exclusion proof, and no row on the 30 dev_twins scenes or their same-room siblings, BENCH v2 or R0 rooms. Seven families at the mean size of the existing E05 families (464 rows each, 3,248 rows):
   - `count_all`: instance counts for every labelled category present, natural count distribution (no ≥5 filter).
   - `object_size_all`: longest 3D side of every unique referent, natural size distribution (no <30 cm filter), unit stated in the question.
   - `mc_relative_distance`, `mc_relative_direction` (two-, three- and four-way frames), `mc_relative_size`, `mc_appearance_order`, `mc_camera_motion`: lettered multiple choice with 2–4 options, rendered exactly as the evaluator renders options (`{question}\nA. {opt}\nB. {opt}…`, `stage3_data.select_zero_tool_eval_views` 1265–1268), correct letter uniformly distributed over positions by construction, target `<answer>{letter}</answer>`.
   - Add `room_floor_area` only if an exact ground-truth operator exists for the K1 captures; otherwise record room size as an uncovered family.
   - Prompts capped at 170 tokens so `SEQ_LEN=192` still holds every target (the encoder rejects truncated answers). Wordings come from the factory's own template sets, not from benchmark text.
   - `gt_solver` keeps the operator fields `derive_aux_slot_targets` reads (`stage3_data.py` 164–200): `count_all` rows as `count_3d_instances` + `exact_val`, `object_size_all` rows as `obb_size` + `raw_m`; lettered rows carry no single `raw_m`/`bearing_deg`/`yaw_deg`, so the auxiliary slot read-out gets no target from them rather than a misleading one. The schema checks (`verify_e05_v2_capture_join`, `assert_zero_tool_row`, the telemetry regex) accept lettered prompts as long as option texts avoid tokens such as `s12`/`f3`.
   Why these and not others: each family supplies an answer form or range the evaluator asks for and training lacks (train/eval consistency), and the list matches the families `m544`'s direct VQA rows covered (parity with `B1`); sizes and ratios follow the training generator's natural distributions and the existing family sizes, not benchmark statistics.
2. Run `s3_v12_cov` with the sealed launcher and code tar (`spatial_v2_code_s3_v11.tar.zst`, `159e269e…`; no code change, since the rows use the E05 v2 schema): `EXPECTED_S2_BUNDLE_SHA256=5529a5a3…` (same parent), `GCS_E05_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/e05_v3c_all_verified.jsonl` (new object + `.sha256`), `EXPECT_E05_ROWS=4641+<coverage rows kept after the dev_twins exclusion>`, `EXCLUDE_DEV_TWINS=1`, `STEPS=1000`, all else default as sealed (`BATCH_SIZE=1 GRAD_ACCUM=4` on 4 ranks, `NUM_VIEWS=16`, `SEQ_LEN=192`, `LM_LR=2e-6 FRONTEND_LR=3e-6 HEAD_LR=5e-5`, `WARMUP_STEPS=30`, `WHOLE_VIS_MASK_PROB=0.25`, `REPLAY_FRAC=0.25`, `USE_AUX_SLOT_READOUT=1`, `SEED=17`). 1,000 steps keeps the sealed run's 1.5 passes over the QA rows (7,889 rows → 10,519-sample epochs → 657 steps per epoch).
3. Cost: 1,000 × 13.9 s = 3.9 h of training + about 15 min of load, export, cold reload and upload (the sealed 600-step run took 2:34 for 2:19 of steps), so about 4.1 h on 4 H100s within `--time=06:00:00`; plus data generation (CPU + Gemini key, a few hours, a separate lane) and the 6-bench evaluation (about 1.6 h, 1 GPU).
4. What the log should show if the change works: the start-up `[Stage-3 Data]` line reports `qa` = 4,641 + kept coverage rows, replay fraction 0.25, zero join rejections. Logged `l_lm` over steps 1–50 rises above the sealed run's 0.258 (the coverage targets are answer forms the parent has never produced; expect at least 0.35), then the steps 51–100 mean falls by at least 25% from the steps 1–50 mean (at this learning rate Stage-2's `l_lm` fell from 2.10 at step 1 to a 0.23 mean over steps 51–100 while it learned the E05 answer forms). Other terms stay in the sealed ranges (`l_qmg` 4–5, `l_aux_slot` ~0.5, pre-clip grad-norm median ~9). Stop if `l_lm` over steps 1–50 stays at about 0.26 (coverage rows absent) or does not fall by step 100 (learning rate too low to override the parent's priors).
5. After training, before the six-benchmark evaluation, a health check that tunes nothing: the redo's counting answers are no longer ≥5 by default and lettered answers no longer favour `A` (the G1 statistics on the same slice, read from predictions only).
6. Development check for any choice that needs data (for example the coverage share): R0-dev. Items exist: 2,169 questions on 98 ScanNet++ rooms over nine VSI-type families, built outside the earlier lineage's streams and BENCH v2 (`distill_design/R0_RESERVE_SCENES_20261116.md`); 0 of its rooms are among the 213 E05 QA captures (checked here; the 20 geometry-only K1 captures were not checked), file `out/qsets/R0_QUESTIONS_dev_f32.jsonl` (sha256 `b4e278f2…`) with frames in `/data3/jjyeung/n30_b10_reserve/R0_RESERVE_20261116.tar` (copy of the question file in `stage/debug_s3_qa_gap/r0dev/`). The brief's "100-question set" is 100 rooms. No `B0` reference on R0-dev exists, and `eval_7bench_qa.py` does not register `r0_dev` (only `eval_g3_gate.py` reads it), so using it needs a normalized conversion, a frames upload (about 1.3 GB) and one `B0` run.

If G1 shows that Stage-2 planted the priors (D1), the redo above still goes first (4.1 h against about 9.7 h for Stage-2 + Stage-3); if its step-100 log check or the post-run health check fails, redo Stage-2's LM stream with the same `E05 v3c` rows. Downstream fine-tunes start from whichever checkpoint is sealed last. dev_twins cannot serve as held-out evidence for any descendant of this Stage-2 parent, because Stage-2 trained on 835 of its items.

## Prepared GPU tests

### G1 (decisive, prepared and dry-run checked; not submitted): Stage-2 parent bundle on a fixed slice
Question: did Stage-2 already plant the count/size/room priors, the letter-A shift and the dsi loss, and did Stage-3 change answers beyond Stage-2? Files cannot tell, because Stage-2 and Stage-3 trained the LM on the same E05 rows and no Stage-2 predictions exist.
- Model: `gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/consolidated_bundle`, `EXPECTED_BUNDLE_SHA256=5529a5a3cf663e956210cb0927dbcc86b27595812e64df3537e83b9716f07385`. Code: the sealed eval code tar (`spatial_v2_code_s3_v11.tar.zst`, sha256 `159e269e…`, the one jobs 178221 and 178317 ran), launcher mode `eval_qa`, 32 new tokens, 16 views, greedy — identical to the sealed checkpoint's evaluation.
- Items: vsi5130 slice of 1,330 (per category: counting 200, room size 150, object size 200, abs distance 150, rel distance 150, appearance order 120, direction easy 80 / medium 100 / hard 100, route 80; chosen by sha256(`"debug_s3_qa_gap slice v1|"`+qid) order, never by answer) + full dsi 1,000. Lines are byte-identical copies of the official manifests. GCS: `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/debug_s3_qa_gap/g1_manifests_v1/{vsi5130,dsi}.jsonl` (+ `.sha256`; vsi5130 `6e9e6845…`, dsi `ccc9e0f2…` = official).
- Job: 1 GPU on `general`, `--time=01:00:00`, 256G, `NUM_SHARDS=1`, `EVAL_EXTRA_ARGS=--allow-count-mismatch`. Expected: about 8 min staging and load, 24–26 min for 2,330 items at 0.63–0.66 s/item, 1 min merge and upload. Output: `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/debug_s3_qa_gap/g1_s2parent_slice_v1/`; live log `…/debug_s3_qa_gap/live_logs/g1_s2parent_slice_v1/`.
- Files (`stage/debug_s3_qa_gap/g1/`): `build_slice.py`, `dry_check.py`, `env_head.sh`, `mk_scripts.sh`, `dry.sh`, `submit.sh` (sha256 `4aa05c32…`, built from the repo's `orchard_submit_gcs.sh` `fd431f55…`, the helper the sealed eval used), `g1_analyze.py`, `g1_reference_before_run.md`.
- Dry run (passed 2026-12-01 03:43 EST): `dry_check.py --check-gcs-manifests` passes every check (slice lines byte-identical to the official manifests, official `load_items` parses 2,330 items with no gold in `model_input`, all qids present in the stored NEW/`B0`/`B1` predictions, Stage-2 bundle sidecar = dtype_manifest = `5529a5a3…`, 72/72 GDN tensors F32 in the weights header read by range request, no `da3_metric` key, tokenizer present, GCS manifests = local). `ssh orchard 'bash -s' < dry.sh` printed the sbatch line (`-p general -q general_qos --gpus-per-node=1 --mem=256G --time=01:00:00`; output in `g1/dry.out`) and `sbatch --test-only` placed it on orchard-community-0.
- Conduct note: the first two `dry_check.py` runs fetched the bundle metadata and the uploaded manifests into `tempfile.TemporaryDirectory` folders, which Python removed on exit (copies of GCS objects only; nothing else was removed). The script now writes each run's fetched files to a kept folder `g1/dry_check_runs/<timestamp>/` and was re-run (all checks pass). `sbatch --test-only` and `ORCH_SUBMIT_DRY_RUN=1` submit nothing.
- Submit (orchestrator): `cd /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/debug_s3_qa_gap/g1 && ssh orchard 'bash -s' < submit.sh`. Read-out after it finishes: `G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh; $G storage cp gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/debug_s3_qa_gap/g1_s2parent_slice_v1/eval7_receipts_dbg_s3qa_g1_s2parent_slice_v1.tar .; tar -xf eval7_receipts_*.tar; /scratch/jjyeung/envs/gemini_proxy_v1/bin/python -B g1_analyze.py --s2-preds out/merged_preds.jsonl` (writes `g1_readout.md`).

Reference values on the same slice from stored predictions (`g1/g1_reference_before_run.md`):

| statistic | NEW (sealed) | `B0` banked / rebuilt | `B1` |
|---|---:|---:|---:|
| counting answers ≥5 | 96.0% | 7.5% / 7.0% | 7.5% |
| room-size median answer | 6.25 m² | 14.0 m² | 17.6 m² |
| object-size answers <30 | 28.0% | 6.5% | 6.5% |
| dsi answers = A | 35.9% | 16.4% / 16.9% | 13.5% |
| dsi official macro | 39.36 | 44.10 / 43.88 | 41.80 |
| slice answers identical to `B0` banked | 28.1% (vsi) / 59.5% (dsi) | 92.0% / 97.4% (`B0`b=`B0`r) | 28.8% / 44.2% |

Decision rules, fixed before the run (S2 = Stage-2 parent):
- D1, where the priors come from: S2 counting answers ≥5 above 51.8% (midpoint of NEW and `B0`), S2 room-size median below 10.1 m², S2 object-size answers <30 above 17.3%. All three met: Stage-2's LM stream planted the priors and Stage-3 kept them (any fix must override a parent that already holds them). None met: Stage-3 planted them. Mixed: report per statistic.
- D2, dsi: S2 − `B0` on dsi below 0 with both paired bootstrap intervals (vs banked and rebuilt) excluding 0 means Stage-2 already costs dsi (H5 holds). S2 within those intervals of `B0` and NEW − S2 interval below 0 means Stage-3 costs dsi. S2 dsi A-share above 26% (midpoint) places the letter shift in Stage-2.
- D3, did Stage-3 move answers beyond Stage-2: S2 = NEW identical answers on the vsi5130 slice ≥ 85% (the same model in two environments agrees 92%) means Stage-3 changed little beyond Stage-2; ≤ 60% means Stage-3 changed answers materially.

### G2 (not prepared, optional): blind-input probe of the sealed checkpoint
Feeding the sealed checkpoint blank images on the counting/room/size slice would show whether those answers depend on the images at all. It needs a new input-builder module shipped as an extra code tar, and either outcome leaves the fix unchanged (the coverage rows are needed in both cases), so it is not prepared. The test "sealed checkpoint under the training-time prompt format" is not needed: the formats do not differ (R6).

## Risks
- Coverage rows remove the collapses but may not reach `B1` on vsi5130. Adding back the three collapsed categories at `B0`'s level would recover about 7.2 of the 12.4-point gap; `B1` trained on about 70,000 direct VQA samples of VSI's families, the redo on about 5,000 coverage exposures. Matching `B1` there may need `B1`-scale data (the 121,703-row LEG-S1 VQA reference, location on GCS unverified: `q7/7822a58d`, `q9/8865619b`), which the Stage-3 dataset cannot read without a frames-only QA stream (code change).
- VSI-family training can cost transfer: `B1` lost 6.5 on vsti450 and 2.3 on dsi. The redo must be read on all six benchmarks, not on vsi5130 alone.
- If Stage-2 holds the priors strongly (G1 D1), 1,000 steps at LM LR 2e-6 may not override them; the step-100 log check is the early warning.
- Ground-truth-only generation can emit ambiguous or invisible referents; the E05 factory's two-model visual consensus should gate the new rows as it gated E05 v2.
- Contamination: the new rows must pass the same exclusion proof (manifest `a86f177c…`) plus the dev_twins 30-scene list; R0 rooms must stay out so R0-dev remains usable.

## What remains uncertain
- Which stage planted the priors and the letter-A shift, and whether Stage-2 alone already loses on dsi (G1, 1 GPU-hour).
- Whether WholeVisMask adds to prior reliance (no file contrasts masked and unmasked training; only a training ablation decides).
- The exact content and wording of `m544`'s direct VQA rows (not inspected; records give families and counts only).
- Whether an exact room-area operator exists for K1 captures.
- How much of the remaining gap to `B1` outside the three collapsed categories (route planning −12.1, direction easy/medium −11/−13, absolute distance −4.4) the coverage rows close.
