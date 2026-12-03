# Which part of Stage 2 costs relative-direction questions: a development set that can resolve it, and the causal experiment (lane `spatial_v2_v11/direction_causal_test`)

Lane on trinity-2-18, 2026-12-03 from 11:17 EST. Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Status file `logs/dir_causal/status.txt`. Brief `briefs/brief_direction_causal_test.md`.
- **Data.** Development data only: R0-dev's rooms, its cached scenes (trinity-1-18, CPU, read only, nothing written there), existing R0-dev per-item readings (aggregates printed), training logs. The holdout R1-dev enters only through its verdict's printed aggregates and its registry split label; no R1-dev item, prediction, score or quarantined file was opened.
- **Constraints kept.** This lane submitted one 1-GPU smoke on `general` and nothing else; it trained nothing and read no model on the new set. No Git, no deletions, no edits to existing files.
- **Statistic everywhere.** Direction mean = mean of the three relative-direction family scores (x100); paired differences; room-clustered bootstrap, 10,000 draws, seed 0 (`family_table.py`'s). This lane's R0-dev intervals resample the 97 rooms that hold direction items, so they differ from the diagnosis' 98-room intervals in the second decimal.

## Question
The Spatial-V2 QA checkpoint trails the matched control B1′ (the plain backbone trained on the same rows) on the three relative-direction families; the loss sits in the LM's lower layers and the raw-trained Stage-2 parent already shows it (`reports/diag_direction_deficit.md`). Stage 2's objective differs from B1′'s in four factors: 25% visual-prefix masking, geometry-loss gradients into the LM, one joint gradient clip, and the vision LoRA.
1. What measurement can resolve a 2-5 point direction effect, when R0-dev's paired direction-mean SE is about 2?
2. Which factor carries the loss, by an experiment that changes one factor at a time and a rule fixed before any arm runs?

## Answer
1. **Measurement: DevDir-98, frozen.** 6,782 relative-direction items (easy 2,266, medium 2,263, hard 2,253) on R0-dev's rooms (97 hold items) with R0-dev's frames, from the unchanged generator at the holdout's cap, item-disjoint from R0-dev. Paired direction-mean SE at the frozen design: 0.70-0.74 (0.59-0.63 for the item term alone), against 1.96-2.54 on R0-dev. No holdout room (registry split), no training room (0 hits in every check that guarded R0-dev and R1-dev).
2. **The precondition is step-matched and costs readings only (G0).** The only control at the same training age as a Stage-2 checkpoint is B1′ after its phase 1. On R0-dev the raw-trained Stage-2 parent trails it by -3.79 [-7.95, +0.37] and the native Stage-2 checkpoint N2 by only -0.86 [-5.33, +3.48]. DevDir-98 decides which of these gaps is real before any arm trains.
3. **Experiment (built and proven):** full-length Stage-2 arms, each one setting off production, compared with the existing production Stage-2 checkpoint of the same layout, in the order M (visual-prefix masking off), G (geometry losses detached from the LM), L (vision LoRA frozen), C (separate clips for the LM and the rest). They run in the native layout only if N2 trails its step-matched control (G0-nat); otherwise no Stage-2 arm is proposed. A cheaper 400-step raw screen (production stopped at 400 via the new `--stop-after`, plus the same four arms) is built as well; it can only nominate, because no control exists at step 400.
4. **Rule** (T = 2.5, half the historical R0-dev Stage-2 gap of 5.01): G0-nat and G0-raw PASS iff D ≤ -2.5 with hi < 0 (a FAIL means "did not meet the training trigger", not a closed gap); an arm CARRIES (a nomination that advances to downstream validation) iff arm - production ≥ +2.5 with lo > 0, is NOT_THIS iff hi < +2.5, else INCONCLUSIVE; with no CARRIES the result is "no arm met the advancement rule", with every interval.
5. **Cost:** G0's four readings about 9.5 GPU-hours (four `general` jobs, 6.6 hours in series, or one held 4-GPU pack of 3.06 hours, limit 4:00); each full-length arm about 4.9 block-hours native (5.7 raw; limit 7:30) plus a 1.8 GPU-hour reading; the smallest decisive set after a G0-nat PASS is one arm, M.
6. **Not worth going ahead of the 19-hour baseline at 17:10.** G0 cannot be read by then, and on R0-dev the native recipe's Stage-2 gap to its step-matched control is under 1 point, so an arm started now may have nothing to test in the recipe going forward. Run G0 on `general` while the baseline runs; the held pack (3.1 h) goes ahead of the baseline only if a decision must be taken before `general` finishes.

## 1. The measurement: DevDir-98
**What it is.** The relative-direction items (easy, medium, hard) that the unchanged R0 generator (`gen_questions.py` r0gen-v2 `efc782a0`, `r0lib.py` `dab625c9`) produces at per-type cap multiplier 12 on R0-dev's own 98 ScanNet++ rooms, flattened to the 32-frame layout exactly as R0-dev and R1-dev were, minus every item identical to an R0-dev item. Benchmark key `devdir98`, qids `devdir98:r0_<hash>`, generator split label `DevDir-98`.

| choice | decision | why |
|---|---|---|
| families | direction only (easy, medium, hard) | the endpoint of every rule below is the direction mean; all nine families at the same density cost about 3.7 times the reading time and add no decision. A macro, if wanted, comes from R0-dev itself (2,169 items, existing code) |
| rooms | R0-dev's 98 (registry `R0_SCENES.json` f7c45817: all 98 are split `R0-dev`, GT level `full`) | development rooms only; R1-dev's 58 are split `R0-rl` captures of the same registry, so the two sets cannot share a room |
| cap | multiplier 12 (2 x 12 = 24 per direction family per room) | the holdout's own multiplier (`stage/r1dev/DECLARATION.md`), which gave about 22.9 items per direction family per room there (printed n 1328 / 1328 / 1326 over 58 rooms); a higher cap adds few items, because each family tries at most 200 triplets per room |
| item count | **6,782** (easy 2,266, medium 2,263, hard 2,253) in 97 rooms (one room has no valid direction triplet, as in R0-dev); 86 rooms hold the full 72, 11 hold 3 to 71; per family 86-89 rooms reach the cap of 24 | from the cap, see §1.2 |
| overlap with R0-dev items | none: 28 of the 6,810 generated items were identical to an R0-dev item (same room, question and options) and were dropped | DevDir-98 and R0-dev are independent item samples of the same rooms; R0-dev's items were opened per item by earlier diagnoses |
| frames | R0-dev's own: the generator's layout is per room (`floor(linspace(0, total-1, 32))`), identical for every item of a room; every DevDir-98 frame path is a member of `r0_dev_frames.tar` | no new frames, no packing job, no Orchard CPU job |
| name | DevDir-98 / `devdir98` | cannot be mistaken for R0-dev (`r0_dev`) or R1-dev (`r1_dev`) |

### 1.1 Integrity and guards (`stage/dir_causal/set/`)
- **Generator run** (`gen_devdir98_remote.py`, sha256 `b4efb603…`): on trinity-1-18 it checks both generator files' sha256, then runs `gen_questions.main` twice per room (split `R0-dev` multiplier 1; split `DevDir-98` multiplier 12), redirects the generator's single output write to memory, and streams JSON to trinity-2-18. Nothing is written on trinity-1-18.
- **The run** took 22 minutes on 16 processes (`gen/gen_run.log`; 98/98 rooms ok). Its BLAS threads pushed trinity-1-18's load to about 125 on 96 cores, so the processes were reniced to 19 at minute 11; a rerun should set one BLAS thread per process.
- **C1 reproduction.** The multiplier-1 run reproduces R0-dev's manifest (`stage/r0dev_eval/out/r0_dev.jsonl`, 11b531c8) item for item: 2,169 of 2,169, no qid missing, extra or different in family, gold, question, options or frames. So the cached scenes and the code are R0-dev's.
- **C2 frames.** Every item's 32 frames are its room's R0-dev frames; all 3,104 frame paths are members of `r0_dev_frames.tar`.
- **C3 uniqueness.** No item equals an R0-dev item; no duplicate (room, question, options); qids unique.
- **Answer balance** (`out/stats.json`). Easy left / right 1,161 / 1,105; medium left / right / back 828 / 850 / 585; hard front / back 1,314 / 939. These are R0-dev's proportions (back 26% against 29%; front 58% against 56%). The facing-away share is 34-38% per family, the generator's 35%.
- **Overlap checks re-run** (`overlap/`).
  - The L9 comparison that guarded R0-dev and R1-dev (`stage/scene_overlap/compare.py` with R1-dev's two added E05 v3n r2 streams, B1′'s rows file among them; `compare_devdir98.py` differs from `compare_r1.py` only in naming `devdir98` for `r1_dev`), against ten training streams: DevDir-98 has 0 exact (H1), 0 physical-room (H2), 0 off-guard (H3), 0 bare-id and 0 numeric-alias hits (`hits_devdir98.json`).
  - R0-dev's guard check, re-run (`overlap_extra.py`): guard digest canonical (0285de23), all 98 rooms in R0_ROOMS, 0 ids in the dev, benchmark, withheld-80 and K1 split lists or the K1 manifest; 0 substring hits in the E05 v2 / v3n / v3n-r2 rows, B1′'s rows, the E05 factory pinned set, the Stage-1B QMG split, the Habitat and Dyn4D manifests and the six benchmark id tables; both positive controls pass.
  - R1-dev: every DevDir-98 room is split `R0-dev` in the registry, every R1-dev room `R0-rl`, so none is shared. A by-id count against R1-dev's room list was refused by the permission classifier (`BLOCKED` line 11:46) and not retried.
- **Freeze.** `stage/dir_causal/set/MANIFEST.sha256` and `DECLARATION.md`, written after the cross-check and before any model is read on the set (`SET_FROZEN` line). Eval manifest sha256 `49379726…`.
- **Where the ground truth lives.** `stage/dir_causal/set/out/` and the eval prefix `gs://cmu-gpucloud-jjyeung/spatial_v2/dir_causal_20261203/devdir98_v1/manifests/`. It is development data: it never goes to a training-data prefix, a training lane or the repository.

### 1.2 Standard error of a paired direction-mean difference
Statistic (as `family_table.py`): direction mean = mean of the three family scores (x100); paired difference; room-clustered bootstrap (rooms resampled, 10,000 draws, seed 0).

**Before building** (`se_model.py`, `se_check.py`; R0-dev's existing per-item readings):

| pair (R0-dev) | D | room 95% | SE room | SE item (analytic) | between-room share |
|---|---:|---|---:|---:|---:|
| v12b_native - B1′ | -4.14 | [-7.94, -0.33] | 1.96 | 2.00 | 0.00 |
| s2par native - B1′ | -5.01 | [-9.00, -1.02] | 2.05 | 2.17 | 0.00 |
| N2 - B1′ | -2.08 | [-6.19, +2.09] | 2.13 | 2.08 | 0.05 |
| s2par native - B1′ phase 1 | -3.79 | [-7.95, +0.37] | 2.15 | 2.17 | 0.00 |
| s2par raw - B1′ | -3.98 | [-8.93, +0.88] | 2.54 | 2.28 | 0.19 |
| N2 - s2par native | +2.93 | [-0.86, +6.61] | 1.91 | 2.07 | 0.00 |
| v12b_native - s2par native | +0.87 | [-2.59, +4.32] | 1.78 | 1.67 | 0.12 |

- **Model.** Var(D) = V_between + Σ_f s²_f / (9 N_f), with s²_f the pooled within-room variance of the per-item paired difference in family f and V_between the part of R0-dev's room-clustered variance that more items cannot remove. With about 2 items per family per room, R0-dev puts almost all of the variance in the item term.
- **Check 1, down-sampling, two existing readings.** Halving the items of every room x family (20 subsamples) gives a measured SE of 2.91 against the model's 2.83 (v12b_native - B1′; ratio 1.03) and 2.97 against 3.07 (s2par native - B1′; 0.97).
- **Check 2, the holdout's printed aggregates.** Projected to R1-dev's design (58 rooms, about 23 per family per room) the model gives per-family room SEs 1.41 / 1.31 / 1.29 for v12b_native - B1′; the verdict printed 1.66 / 1.21 / 1.71. At high density a between-room component appears that R0-dev cannot estimate: the printed variances are 1.33 times the model's (SE x 1.15).
- **Projection before building** (98 rooms, about 2,200 per family): the item-level model gives 0.59 and 0.64 for the two pairs; scaling the holdout's printed per-family room SEs to 98 rooms at the same density gives about 0.68 with the families' room effects independent, 0.86 if they correlate at 0.3. **The design uses SE = 0.7 and checks power at 0.86.**
- **After building, at the frozen design** (`se_after.py`, the actual per-room and per-family counts; within-room variances from the two existing readings; between-room variance from R0-dev itself or from the holdout's printed per-family room SEs):

| pair | item term only | + R0-dev's between-room part | + the holdout's between-room part | same, families correlated 0.3 |
|---|---:|---:|---:|---:|
| v12b_native - B1′ | 0.59 | 0.59 | 0.70 | 0.73 |
| s2par native - B1′ (G0's contrast) | 0.63 | 0.63 | 0.74 | 0.77 |

  The room counts are nearly equal (Σc²/N² 0.0105 against 0.0102 for equal rooms), so unequal rooms cost almost nothing. Every read-out prints the measured SE of its own contrast.

## 2. Baseline readings on DevDir-98 (built and dry-run, not submitted)
Each reading uses its R0-dev reading's own protocol and code, with only the set, the code tar (the same tar plus `devdir98` in the benchmark registry and the launcher), run names, output prefixes, partition and time limit changed (`stage/dir_causal/read/`). Rates are measured on each protocol's own R0-dev reading job (seconds per item from shard launch to DONE in its live log); hours = fixed start + 6,782 x rate.

Code-tar variants (only `eval_7bench_qa.py` and `orchard_eval_qa_launch.sh` differ from their base tars; uploaded with sidecars read back): R0-dev protocol `2fb756e2…` (the two B1′ readings) and f5-layout protocol `88e810f3…` (the bundle readings). The frozen manifest passes each variant's own `load_items`: 6,782 items, no gold in the model input, every frame in `r0_dev_frames.tar`.

| reading | protocol (R0-dev source job) | s/item | GPUs | hours (limit) | script, all dry-run DRYRUN_CHECK PASS |
|---|---|---:|---:|---|---|
| B1′ (lr2e-6 primary) | HF baseline (178989) | 1.613 | 2 | 1.54 (2:30) | `stage/dir_causal/read/scripts/dd98_b1p_primary_submit.sh` |
| B1′ phase 1 | HF baseline (179174) | 1.449 | 2 | 1.39 (2:00) | `.../dd98_b1p_phase1_submit.sh` |
| s2par native | native switches (179890) | 0.962 | 1 | 1.84 (2:30) | `.../dd98_s2par_native_submit.sh` |
| N2 | native (179970) | 0.946 | 1 | 1.81 (2:30) | `.../dd98_n2_native_submit.sh` |
| v12b_native | native switches (179219) | 0.947 | 1 | 1.81 (2:30) | `.../dd98_v12b_native_submit.sh` |
| N3 (e58af63c, finished 12:33) | as N2 | 0.946 | 1 | 1.81 (2:30) | filled and dry-run (BUNDLE_META_OK, DRYRUN_CHECK PASS): `stage/dir_causal/read/filled/n3_e58af63c1efccd3e_20261203T174255Z/dd98_n3_native_submit.sh` |
| each arm | raw arms as s2par, native arms as N2 | 0.95 | 1 | 1.84 | `bash stage/dir_causal/read/fill_arm_reading.sh <arm>_<raw400\|raw1000\|nat1000> <uri> <sha>` |
| **G0 pack** | the four G0 readings at 1 GPU each | | 4, `advanced`, held | 3.06 (4:00) | `bash stage/dir_causal/read/read_pack.sh submit dd98_g0`, then its death watch `watch_pack_dd98.sh` |

On `general`, which runs one job of ours at a time, the four G0 readings take about 6.6 hours in series (9.5 GPU-hours). A pack body shares its output prefix with that protocol's single script: submit one or the other, never both. The s2par and raw-arm scripts keep their source's `--nice=50`.

**Which readings decide what.** G0 reads four: s2par native, N2, B1′ phase 1 (the step-matched control) and B1′ (the gate's comparator). v12b_native and N3 are context: the final deficits of the failed candidate and of the native chain at the new resolution. No rule reads them.

## 3. The causal experiment
### 3.1 The precondition G0: a step-matched deficit, read before any arm trains
- **Why step-matched.** A Stage-2 checkpoint is less trained than B1′, which has both phases. A gap to B1′ therefore mixes the Stage-2 mechanism with the training B1′ gets later. B1′ after phase 1 has seen the same samples in the same steps as Stage 2. On R0-dev, B1′ - B1′ phase 1 = +1.22 [-2.41, +4.81].
- **What R0-dev says.**

| contrast (R0-dev) | D | room 95% |
|---|---:|---|
| s2par native - B1′ phase 1 (raw Stage 2, step-matched) | -3.79 | [-7.95, +0.37] |
| N2 - B1′ phase 1 (native Stage 2, step-matched) | -0.86 | [-5.33, +3.48] |
| s2par native - B1′ | -5.01 | [-9.00, -1.02] |
| N2 - B1′ | -2.08 | [-6.19, +2.09] |

  Native training may already close the Stage-2 gap. R0-dev cannot tell (SE about 2.2); DevDir-98 can (about 0.75).
- **G0** (`stage/dir_causal/decide/readout_devdir98_v3.py gap`): **G0-nat** = N2 - B1′ phase 1 and **G0-raw** = s2par native - B1′ phase 1, each PASS iff D ≤ -T and hi < 0. A FAIL means the gap did not meet the training trigger; it does not mean the gap is closed (D = -2.4 [-3.8, -1.0] fails yet shows a real gap). Both intervals are always reported.
- **Branch, fixed now (the same launch decision for every reading):**
  1. **G0-nat PASS** → the native recipe makes a Stage-2 deficit of at least the trigger. Arms run in the native layout at full length against N2.
  2. **G0-nat FAIL** (whatever G0-raw reads) → the native Stage-2 gap did not meet the training trigger, and no Stage-2 arm is proposed. If G0-raw passes, the raw arms stay built for the mechanism of the failed raw candidate only. Whether the native chain's gap grows after Stage 2 is read only from the paired contrast (N3 - B1′) - (N2 - B1′ phase 1) (`readout_devdir98_v3.py dod`, context, no rule).
  3. **Both FAIL** → NOT_WORTH_IT: no Stage-2 gap against the step-matched control met the trigger on DevDir-98.

### 3.2 Length: the full Stage 2 (1,000 steps); the 400-step screen as the cheap alternative
- **Primary, full length.** Production's own Stage-2 checkpoints exist (raw s2_v12_lm 4311adb4, native N2 af281a74), and so does their step-matched control. A full-length arm is "Stage 2 with one change", compared with production at the same step. G0 has already shown that production is behind its control at that step. No production arm needs training. The arm's comparator ran on the v4 code (N2) or on f22c174e (s2_v12_lm). The v5dc tar with its flags off is bitwise identical to both on the tiny model (U2 against v4, and U2 against f22c174e 16/16), and every v4 change from f22c174e is gated on the native layout (`train_stage2.py` diff; the launcher defaults block and `build_param_groups` are byte-identical). Each arm's step-1 losses must match its production log (fidelity, §4).
- **Screen, 400 steps (raw).** `--stop-after 400` keeps `--steps 1000` driving the cosine schedule, the sampler, the per-rank seeds and the mask draws, saves at 250 as production does, and exports at 400 with `optimizer_steps = 400`; P is production stopped there and must replay production's logged first 400 steps (fidelity v2, the learning-rate sequence included). No control exists at step 400, so an arm that beats P there only nominates a change that improves the short run. Attribution needs the full-length arm. The training-CE gap on direction rows against B1′ on the same samples formed between steps 100 and 400 (`logs/diag_direction/train_ce_by_family.md`); that is why 400 was the screen's step.
- **Cost per arm.** Raw production's log (job 178405): steps 1-400 took 7,360 s, all 1,000 steps 19,639 s; staging, load, saves, export, cold reload and upload added 867 s. Native N2 ran at 16.6 s per step (job 179485). A full-length arm therefore takes about 4.9 block-hours native and 5.7 raw (limit 7:30, from the raw rate plus 30%); a 400-step raw arm takes about 2.3 (limit 3:15).

### 3.3 Layout and what transfers
- In branch 1 the arms run in the native layout, the recipe going forward, so nothing has to transfer. A CARRIES there goes on to the same change's Stage 3 (for masking N3m, built in `stage/diag_direction/fix/`) and then R1-dev under a new ruling. That is downstream validation, not an independent replication: Stage 3 starts from the selected Stage-2 checkpoint and inherits whatever favourable training variation helped select it, so the Stage-2 change stays a nomination.
- The raw layout shows the larger gap (-3.79 against -0.86 step-matched on R0-dev). If only the raw gap meets the trigger (branch 2), a raw factor explains how the failed candidate lost direction questions; it does not identify a change the native recipe needs.

### 3.4 Arms, in order, named by what they change (each one setting off production; `stage/dir_causal/train/arms/one_factor_check.txt`)
| arm | what it changes, exactly | what a CARRIES licenses | evidence for its place in the order |
|---|---|---|---|
| **M** | visual-prefix masking off: `WHOLE_VIS_MASK_PROB=1e-9`; the mask block still draws one `torch.rand` per sample (the random stream is production's) and multiplies the prefix by exactly 1 | turning masking off | probe, descriptive only: at the Stage-2 start a masked sample carries about a fifth of an unmasked sample's QA direction help (M_LOW -0.20 [-0.24, -0.15]) |
| **G** | geometry losses detached from the LM: the L16/L24 tap reads, the SF2 probes on them, and the QMG supervision's query embedding, prompt embeddings and L8 tokens read detached copies (`geo_work/ROUTES.md`). The LM's parameters get only the QA gradient, and no geometry gradient passes through the LM's activations. So slot cross-attention 16/24 and `frontend.geo_slots` lose their geometry gradient, and the vision LoRA's changes by 14-63% (unit test) | detaching the geometry reads from the LM, not "geometry updates of LM parameters" alone, which would need the non-LM geometry gradients kept | the diagnosis' slot-pathway observations; probe, descriptive only: kappa_LOW +0.003 at the start, unstable at the end |
| **L** | vision LoRA frozen at its start (B = 0): its 20 tensors leave the optimizer and the joint clip norm; the forward is unchanged | freezing the vision LoRA | unscreened by the probe; it moves little (max abs B 6e-4 at the Stage-2 end) |
| **C** | separate clips: the 427 LM tensors on their own norm and every other trainable tensor (vision LoRA included) on its own, each at 1.0; the logged `grad_norm` keeps production's expression | splitting the clip | probe, descriptive only: C_sim 0.998 at the start and 0.999 at the end, no differential down-weighting of direction steps |

The probe is PROBE_INVALID by its own rules (`GRAD_PROBE_DECISION`); its statistics order the arms here and decide nothing.

## 4. Decision rule (fixed before any model is read on DevDir-98; `stage/dir_causal/decide/readout_devdir98_v3.py`, sha256 `bca0e86f…`, self-test 27/27)
D = direction-mean difference (x100) on DevDir-98, room-clustered 95% interval [lo, hi]. Every reading is bound to the frozen answer-free item-set digest (`set/out/itemset_digest.json`); a reading with a missing item, a duplicate or a missing benchmark label is refused. T = 2.5.
- **G0 (readings only, before any arm):** G0-nat = N2 - B1′ phase 1 and G0-raw = s2par native - B1′ phase 1, each PASS iff D ≤ -T and hi < 0, else "did not meet the training trigger"; branch as in §3.1.
- **Arm (full length):** D = arm - the same layout's production checkpoint, both read with that layout's protocol. **CARRIES** iff D ≥ +T and lo > 0: the change is nominated and advances to downstream validation, because its point estimate reaches half the historical gap and its interval excludes no effect. This does not show the effect itself is at least T, which would need lo ≥ T. **NOT_THIS** iff hi < +T: the data exclude a recovery of half the historical gap (HARMS flagged if hi < 0). **INCONCLUSIVE** otherwise. **RUN_INVALID** unless the last line of the arm run's fidelity log (`stage/dir_causal/train/fidelity_v2.py`) reads `FIDELITY_V2 PASS` in mode `arm` with the arm's letter and layout. That mode checks two things: the learning-rate multipliers are the 1,000-step cosine's at every step, and the step-1 losses match production's log (for M only `l_zhi`, the one term the mask cannot touch).
- **Screen (400 steps, raw):** G1 = P's `FIDELITY_V2 PASS` in mode `p400` (steps 1-3 every logged loss within 1% + 2e-4 and grad_norm within 2% of production's log; the mean of each loss over steps 1-400 within 2%; the learning-rate multipliers the 1,000-step cosine's), plus P - B1′ phase 1 ≤ -T with hi < 0. This is a necessary condition only. Each screen arm needs mode `arm400` and is read with the arm rule's bands as a nomination.
- **Context, no rule:** (N3 - B1′) - (N2 - B1′ phase 1), the paired change in the native chain's gap from the end of Stage 2 to the end (`dod`).
- **Terminal statement.** Arms are read in the order M, G, L, C, and the first CARRIES stops the sequence. With none, the statement is NO_ARM_MET_THE_ADVANCEMENT_RULE, with every arm's D and interval; an arm is excluded only where its own hi < T.

**Where each number comes from.** T = half of the historical Stage-2 gap measured on R0-dev (s2par native - B1′ = -5.01), rounded down to 0.5. It is a reading threshold sourced to development data, not a training constant. 95% and 10,000 room draws are the diagnosis' conventions. The fidelity tolerances are the gradient probe's exact-replay tolerances, a priori values of its design; 2% for the 400-step means is an a priori judgment. No number comes from DevDir-98.

**A 2-point result cannot be read either way.** With SE ≥ 0.26, D = 2.0 has hi ≥ 2.5 (not NOT_THIS) and D < T (not CARRIES): INCONCLUSIVE.

**Power, conditional on the assumed SE** (item sampling only; P(CARRIES) = Φ((δ - T)/σ), P(NOT_THIS) = Φ((T - 1.96σ - δ)/σ)). The measured SE prints with every read-out; an arm whose two models disagree more than the historical pairs has a larger SE.

| true effect δ | σ = 0.7: CARRIES | NOT_THIS | σ = 0.86: CARRIES | NOT_THIS |
|---:|---:|---:|---:|---:|
| 0 | 0.000 | 0.95 | 0.002 | 0.83 |
| 1 | 0.016 | 0.57 | 0.04 | 0.42 |
| 2 | 0.24 | 0.11 | 0.28 | 0.08 |
| 3 | 0.76 | 0.004 | 0.72 | 0.006 |
| 4 | 0.98 | 0.000 | 0.96 | 0.000 |
| 5 | 1.00 | 0.000 | 1.00 | 0.000 |

**What each outcome triggers.**
- G0 branch 2 or 3 → no Stage-2 arm. In branch 2, if the paired contrast (N3 - B1′) - (N2 - B1′ phase 1) shows the native chain's gap growing after Stage 2, one-factor Stage-3 arms are the next design (not built; `train_stage3.py` has no stop-after).
- CARRIES → stop the arms. Propose to the orchestrator that change's Stage 3 (native), read on DevDir-98 and R0-dev, then on R1-dev under a new binding ruling with disclosed multiplicity. The first success among up to four screened changes is a nomination, and Stage 3 plus R1-dev is downstream validation of the selected checkpoint, not a confirmed cause.
- NOT_THIS, INCONCLUSIVE or RUN_INVALID → the next arm (a RUN_INVALID arm is debugged, not reread). After C with no CARRIES: no arm met the advancement rule; stop and report the intervals.

## 5. Cost
| step | where | hours |
|---|---|---:|
| G0: s2par native, N2, B1′ phase 1, B1′ | four `general` jobs (6.6 h in series, 9.5 GPU-hours) or one held 4-GPU pack | 6.6 wall on `general`; 3.06 for the pack (limit 4:00) |
| context: v12b_native, N3 | `general` 1 GPU each | 1.8 each |
| one full-length arm (M first) | `advanced`, 4 GPUs, held | about 4.9 native, 5.7 raw (limit 7:30) |
| its reading | `general` 1 GPU | 1.8 |
| 400-step screen: P and one arm | `advanced`, 4 GPUs, held | about 2.3 each (limit 3:15) |

- **Smallest set that can decide**, after a G0-nat PASS: arm M (about 4.9 block-hours) and its reading (1.8 GPU-hours); N2's DevDir-98 reading from G0 is the comparator.
- **All four factors:** about 20 block-hours native plus four readings.
- **The cheapest sound way to run G0.** `general` runs one job of ours at a time and is shared with the N3 evaluations and the band readings; the four readings take about 6.6 hours there in series and no block time. The held pack takes 3.06 hours of the block.

## 6. Whether it goes ahead of the 19-hour baseline
**No.** The baseline keeps its 17:10 start; G0 runs on `general` while it runs.
- At 17:10 no G0 reading exists. On R0-dev the native recipe's Stage-2 gap to its step-matched control is -0.86 [-5.33, +3.48]. If DevDir-98 confirms a gap that small, no Stage-2 arm can find a change the recipe going forward needs, and 4.9-5.7 block-hours (or 4.6 for the raw screen's P and M) would buy only the mechanism of the failed raw candidate.
- G0's four readings settle three questions at SE about 0.75: whether the native Stage-2 gap meets the trigger, whether the raw one does, and (with N3's reading and the paired contrast) whether the native chain's gap grows after Stage 2. On `general` they take about 6.6 hours in series (9.5 GPU-hours) and finish well within the baseline's 19 hours, so the next free block has the same evidence and the baseline starts on time. The held pack (3.1 h) should go ahead of the baseline only if a decision has to be taken before `general` can finish.
- Once G0-nat passes, one full-length native arm (M) is worth its 4.9 block-hours: it tests the leading candidate in the recipe's layout at full length, and its checkpoint is the first half of the fix.

## 7. Rejected options
| option | why not |
|---|---|
| all nine families at multiplier 12 | about 3.7 times the reading time of every arm for families no rule reads; a macro, if wanted, comes from R0-dev itself |
| a cap above 12 | most rooms already reach 24 per family; the rest run out of the 200 triplets each family tries; more items per room shrink only the item term, not the between-room term the holdout's printed SEs show |
| new rooms (R0-rl reserve, other scans) | R0-rl is the holdout's pool; other rooms lack the cached full ground truth, frames and overlap guards |
| keeping R0-dev's own items in the new set | they were opened per item by earlier diagnoses; dropping them makes DevDir-98 an independent item sample at a cost of 28 items |
| the 400-step arms as the primary design | no control exists at step 400, so P - B1′ mixes under-training with the mechanism (cross-check finding 1); the screen stays built as a cheap nomination |
| a control stopped at 400 (B1′ phase 1 at step 400) | it would make the screen step-matched, but needs a stop-after flag in B1′'s own trainer, its tests and another 4-GPU arm; the full-length design gets a step-matched control for free |
| raw-layout arms as the primary design | the raw gap is larger, but the native recipe is the one going forward; raw arms are proposed only for the mechanism, never as the basis of a native retraining |
| replicate runs of production to measure training variability | excluded by the standing rule against run-to-run noise runs; §8 states the risk and T limits it |
| choosing the factor from the gradient probe | the probe is invalid by its own rules (REPLAY failed at both checkpoints, REF failed at the end) |
| reading the arms on R0-dev only | SE about 2: no 2-5 point effect resolves |

## 8. Risks
- **Training-run variability is not in the SE.** Each arm is a single run; GPU nondeterminism and the change's own perturbation of the trajectory add variance that item resampling does not see, and room resampling conditions on the trained checkpoints. T = 2.5 means a false CARRIES needs a 2.5-point swing between two runs that share data, draws and schedule. A CARRIES is therefore a nomination; the change's Stage 3 and the R1-dev gate are downstream validation of the selected checkpoint, not an independent replication.
- **Selection across arms.** Up to four changes share one comparator and the first CARRIES stops the sequence. Under no effect the item-sampling chance of a CARRIES is about 0.0002 per arm at SE 0.7. Training variability can raise it, and a false nomination can survive into Stage 3; the R1-dev gate under a ruling, with the multiplicity disclosed, is the final check.
- **The full-length comparator is an older run**, on the v4 or f22c174e code. The arm's step-1 losses must match its production log (fidelity), so a code-path difference shows before any reading.
- **DevDir-98 shares its rooms with R0-dev**, where the deficit was first seen. This bears on G0's absolute gaps, not on arm contrasts between new models.
- **Between-room variance at high density.** The holdout's printed per-family SEs exceed the item-level model by about 15%, and pairs that disagree more (the raw read-out of the parent had a between-room share of 0.19 on R0-dev) can have SEs above 0.86. Every read-out prints its own SE, and the rule's lo > 0 condition binds when it is large.
- **Item mix.** The cap weights rooms by their number of unique objects: 86 rooms give the full 72 items, 11 rooms with few unique objects give 3-71, one gives none. Answer shares per family: `set/out/stats.json`.
- **What each arm changes besides its name** is in the §3.4 table; G is the broadest.
- **The smoke** runs one GPU without sharding and with a state-free optimizer: it proves the code paths on the 9B model, not fidelity. Fidelity is checked in every arm's own log.
- **One change at a time cannot find an interaction** (two changes that each carry less than T).
- **The order is a guess.** The probe's descriptive numbers order the arms; a wrong order costs block time, not validity.

## 9. Decisive test
**G0-nat: N2 against B1′ phase 1 on DevDir-98.** On R0-dev the native Stage-2 checkpoint is -0.86 [-5.33, +3.48] from its step-matched control. If DevDir-98 puts the gap at -2.5 or below with hi < 0, the native recipe makes a Stage-2 direction deficit and the arms can find its cause. If not, the native Stage-2 gap did not meet the training trigger: no Stage-2 arm is proposed, and whether the native chain's gap grows after Stage 2 is read from the paired contrast (N3 - B1′) - (N2 - B1′ phase 1). The question then moves to Stage 3 or to the claim's wording.

## 10. Built and proven; commands in order
**Built** (nothing submitted that trains or reads):
- **The set** (`stage/dir_causal/set/`): generator run, build, overlap checks, SE model and checks, freeze (`MANIFEST.sha256`, `DECLARATION.md`, `out/FROZEN.json`, `out/itemset_digest.json`).
- **The code tar** `stage/dir_causal/train/out/spatial_v2_code_s3_v11_f5native_v5dc.tar.zst` (sha256 `6e5dedbb…`), uploaded to `gs://cmu-gpucloud-jjyeung/spatial_v2/dir_causal_20261203/code/`, with its diff against v4 `stage/dir_causal/train/diff_v4_v5dc.diff`:
  - `--stop-after`, `--freeze-vision-lora`, `--lm-only-clip`, `--geo-grad-out-of-lm` (the model side, `stage2_model.py`, comes from `stage/dir_causal/train/geo_work/`; routes in its `ROUTES.md`);
  - the launcher's `STOP_AFTER` and `DC_ARM_FLAGS`; with both unset, the trainer command line is v4's.
- **Unit tests** on the tiny model, through `train_stage2.main` itself (4 gloo ranks, FSDP2): suite r2 7/7 (U1 stop-after 17/17: logs, learning-rate multipliers and bitwise weights equal the full run's first N steps; U2 flags off = v4 bitwise; U3 L; U4 C; U5 G; U6 launcher), the geometry test 28/28 with its negative control (on unmodified v4 the leak check fails on every batch), and U2 against production's own f22c174e 16/16 (`logs/dir_causal/train/`).
- **The smoke**: job 180037, one GPU on `general`, real 9B model, raw layout, `STEPS=1000 STOP_AFTER=2` with all three arm flags; pass criteria fixed before submission (`stage/dir_causal/train/SMOKE_CRITERIA.md`); **SMOKE PASS** on all 8 criteria at 12:41 (ran 9:53 after about 30 minutes in the queue: steps 1-2 at the 1,000-step schedule's multipliers 0.02 / 0.04, stop after step 2 with `optimizer_steps = 2` in the export, LoRA B = 0 with its digest unchanged, `gnorm_lm`/`gnorm_rest` logged, G active, export and cold reload PASS, `COMPLETED 0:0`; log `logs/dir_causal/train/smoke_180037/`). It proves the code paths on the real model, not fidelity (one GPU, no sharding, a state-free optimizer).
- **Held arm scripts** with self-checking dry runs (SELFCHECK_PASS each): full length `stage/dir_causal/train/arms/submit_s2dc_{M,G,L,C}_{nat1000,raw1000}.sh` (`--time=07:30:00 --hold`), screen `submit_s2dc_{P,M,G,L,C}_raw400.sh` (`--time=03:15:00 --hold`). Each is checked against its own layout's production launch: `full_vs_production_scripts.txt` (only the tar and the one setting differ), `full_settings_check.txt` (field by field against the production job header: raw 178405, native N2 179485) and `one_factor_check_full.txt`. `M_nat1000` equals the diagnosis lane's N2m up to the tar. Learning rates: `arms/lr_check.txt`. And U2 run against production's own code f22c174e: v5dc with every flag off is bitwise equal on the tiny model (16/16).
- **Readers**: fidelity `stage/dir_causal/train/fidelity_v2.py`, modes `p400`, `arm`, `arm400` (self-test 18/18; for M read the run's `train_log.jsonl`, which the launcher uploads next to the bundle, because M's stdout carries no `lr_mult`), decision `stage/dir_causal/decide/readout_devdir98_v3.py` (27/27; parses the fidelity reader's own final line and refuses a wrong arm, layout or length, an incomplete reading and the legacy verdict spelling). Versions 1 and 2 of the read-out are superseded and were never used.
- **Readings**: scripts, code-tar variants, templates and the G0 pack in `stage/dir_causal/read/` (§2).

**Commands in order** (from `/scratch/jjyeung/orch_home_distill/bluesky_20261128`; the orchestrator submits):
Steps 1-2 read checkpoints that exist; steps 3-6 run only after G0-nat PASS and SMOKE PASS.
1. **G0 readings** (`general`, one job of ours at a time; 6.6 h in series), each `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < stage/dir_causal/read/scripts/<script>`:
   - `dd98_n2_native_submit.sh` (1 GPU, 1.81 h)
   - `dd98_b1p_phase1_submit.sh` (2 GPUs, 1.39 h)
   - `dd98_s2par_native_submit.sh` (1 GPU, 1.84 h)
   - `dd98_b1p_primary_submit.sh` (2 GPUs, 1.54 h)
   - Instead of these four, the held pack: `bash stage/dir_causal/read/read_pack.sh submit dd98_g0` (`advanced`, 4 GPUs, held, 3.06 h, limit 4:00), then `setsid nohup bash stage/dir_causal/read/watch_pack_dd98.sh <jobid> dd98_g0 &`. Never both, because they share output prefixes.
   - Context, any time: `dd98_v12b_native_submit.sh` (1.81 h) and N3's filled `stage/dir_causal/read/filled/n3_e58af63c1efccd3e_20261203T174255Z/dd98_n3_native_submit.sh` (1.81 h).
2. **G0 read-out** (seconds, CPU), on each reading's fetched `merged_preds.jsonl`:
   - `python -B -I stage/dir_causal/decide/readout_devdir98_v3.py gap <N2> <B1′ phase 1> --itemset stage/dir_causal/set/out/itemset_digest.json --label G0-nat`
   - the same with `<s2par native> <B1′ phase 1> --label G0-raw`
   - context: `gap <s2par> <B1′>`, `gap <N2> <B1′>`, and `dod <N3> <B1′> <N2> <B1′ phase 1>`.
   Branch as in §3.1.
3. **Arm M, native, full length** (only on G0-nat PASS): `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'DC_OK_TO_TRAIN=1 MODE=submit bash -s' < stage/dir_causal/train/arms/submit_s2dc_M_nat1000.sh` (`advanced`, 4 GPUs, held; about 4.9 h, limit 7:30). The orchestrator releases it into the block.
4. **Its fidelity** (CPU): `python3 -B stage/dir_causal/train/fidelity_v2.py arm M nat <train_log.jsonl from gs://cmu-gpucloud-jjyeung/spatial_v2/dir_causal_20261203/arms/s2dc_M_nat1000/>` → `FIDELITY_V2 PASS`.
5. **Its reading:** `bash stage/dir_causal/read/fill_arm_reading.sh M_nat1000 gs://cmu-gpucloud-jjyeung/spatial_v2/dir_causal_20261203/arms/s2dc_M_nat1000/consolidated_bundle <weights_sha256>`, then the submit command it prints (`general`, 1 GPU, 1.84 h).
6. **Decision:** `python -B -I stage/dir_causal/decide/readout_devdir98_v3.py arm <M> <N2> --itemset stage/dir_causal/set/out/itemset_digest.json --fidelity <fidelity log> --run s2dc_M_nat1000`. CARRIES → stop and propose that change's Stage 3 (for masking: N3m, `stage/diag_direction/fix/fill_n3m.sh`). Otherwise the next arm (G, L, C: the same steps with `submit_s2dc_<X>_nat1000.sh`). With none: `readout_devdir98_v3.py terminal <verdict lines>`.
- **The raw 400-step screen** (built, optional, nomination only): `submit_s2dc_P_raw400.sh`, then `submit_s2dc_M_raw400.sh` (about 2.3 h each, limit 3:15). P must pass `fidelity_v2.py p400` and `readout_devdir98_v3.py g1`; each screen arm needs mode `arm400`.

## 11. Cross-check (Codex `gpt-6.2-astra`, high, read-only, lane `spatial_v2_v11/dir_causal_codex`; first read `stage/dir_causal/codex_read/final_v1.md`, second read of the revision `final_v2.md`)
### First read (12:04, before the freeze)
**Verdict:** ISSUES (7), 5 blocking. Leak: PASS. SE: ESTIMATED. Precondition: CONFOUNDED. One factor: PARTIAL. Rule: PARTIAL.

**Main objection:** give the 4-GPU block to the 19-hour baseline and read G0 on `general` first, because P and M alone cost 4.8 block-hours before a deficit against a step-matched control is known.

**Answer:** accepted. G0 is now step-matched and comes first, the arms wait for its branch, and §6 recommends the baseline over the arms at 17:10.

| # | finding | answer |
|---|---|---|
| 1 | G1 needs a step-matched control; the 400-step screen can only identify a change that improves the short run | accepted: G0 compares the Stage-2 checkpoints with B1′ phase 1 (same samples, same steps), the primary arms are full length against those checkpoints, and the 400-step screen is labelled a nomination |
| 2 | learning rates conflict (diagnosis 3e-6 / 5e-5 against the arms' 1e-5 / 1e-4) | checked: production's tar f22c174e has the launcher defaults LM 2e-6, front end 1e-5, head 1e-4 (`stage/s2_v12_prep/code_v11_tar/spatial_v2/orchard_stage2_launch.sh` 71-73), its submit script exports none of them (`stage/s2_v12_prep/submit_s2_v12_lm.sh`), and `build_param_groups` and the defaults block are byte-identical in f22c174e and v4. The arms' rates are production's; the diagnosis record's 3e-6 / 5e-5 is wrong. The learning-rate sequence is now a fidelity pass condition |
| 3 | the arms are narrower or broader than their names | accepted: §3.4 names each change exactly and says what a CARRIES licenses (G: detaching the geometry reads, not LM-parameter geometry updates alone) |
| 4 | the terminal statement contradicted the per-arm rule; CARRIES does not show the effect is at least T | accepted: NO_ARM_MET_THE_ADVANCEMENT_RULE with every interval; CARRIES means advance to confirmation |
| 5 | the read-out accepted incomplete readings and a G1 without fidelity | accepted and fixed: the read-out binds every reading to the frozen item-set digest, refuses missing labels and duplicates, and needs the matching fidelity PASS for G1 and for every arm (v3, after the second read) |
| 6 | the SE is a planning value with an unmeasured upper tail | accepted: the power table is labelled conditional on σ and every read-out prints its measured SE |
| 7 | single runs and sequential arms support a nomination, not a confirmed winner | accepted: a CARRIES is a nomination; its Stage 3 and R1-dev are downstream validation of the selected checkpoint (second read, finding 5) |

### Second read (12:14, of the revised design)
**Verdict:** ISSUES (6), 2 blocking. Prior findings 1-4 and 6 answered; 5 and 7 partly. Branch logic: PARTIAL. Historical comparators: CONDITIONAL (adequate for nomination once each full-length recipe is checked against its own production launch). Schedule: CONDITIONAL.

**Main objection:** keep the baseline's slot and collect G0 on `general` unless an earlier result changes the schedule, and freeze the native-FAIL interpretation before reading either contrast.

**Answer:** accepted. §6 now keeps the baseline's slot; §3.1 freezes the native-FAIL wording.

| # | finding | answer |
|---|---|---|
| 1 (blocking) | a native G0 FAIL such as -2.4 [-3.8, -1.0] does not show a closed gap or a Stage-3 deficit | accepted: a FAIL reads "did not meet the training trigger", both intervals are reported, and a gap growing after Stage 2 is read only from the paired contrast (N3 - B1′) - (N2 - B1′ phase 1) (read-out `dod`) |
| 2 (blocking) | the read-out accepted only `FIDELITY PASS` while the fidelity reader prints `FIDELITY_V2 PASS`, and did not match the run | accepted and fixed: read-out v3 parses the producer's own last line and requires mode, arm and layout to match `--run`; its self-test (27/27) includes the producer's real format, a wrong arm, layout or length, a later FAIL and the legacy spelling |
| 3 | the screen had two comparators and no 400-step arm fidelity mode | accepted: G1 uses B1′ phase 1; `fidelity_v2.py` has mode `arm400` (self-test 18/18) |
| 4 | each full-length recipe needs a check against its own production launch | done: raw scripts against s2_v12_lm's launch and header, native scripts against N2's, all PASS (`full_vs_production_scripts.txt`, `full_settings_check.txt`); U2 against f22c174e 16/16; no training run is needed |
| 5 | Stage 3 inherits the selected Stage-2 checkpoint | accepted: called downstream validation (§3.3, §4); T is described as half the historical gap |
| 6 | the pack is worth the delay only against a named decision deadline | accepted: §6 |

## 12. Status and files
- Status lines: `logs/dir_causal/status.txt`: STARTED 11:17; SET_DESIGN, DESIGN, DECISION_RULE 11:49; SET_FROZEN 12:07; CROSSCHECK 12:10 and 12:17; DESIGN v2 and DECISION_RULE v2 12:10; DECISION_RULE v3 12:17 (in force); NOT_WORTH_IT 12:21; UNIT PASS lines (11:45-12:18); SMOKE PASS 12:41; READY lines for every arm script (11:51-12:22) and every reading (12:19, N3 12:43). The 12:03:50 READY reading_b1p_primary line predates the freeze and is void (NOTE 12:04).
- Briefs of the three workers: `stage/dir_causal/briefs/`.
- Files: set `stage/dir_causal/set/`; trainer, tests, smoke, arms `stage/dir_causal/train/`; readings `stage/dir_causal/read/`; decision `stage/dir_causal/decide/`; cross-check `stage/dir_causal/codex_read/`; logs `logs/dir_causal/`.
- Disk: trinity-2-18's `/scratch` is at 100% (5.5 GB free). The geometry test left 6.6 GB of tiny-model intermediates in `stage/dir_causal/train/geo_work/work/` that nothing needs; they are not deleted (no-deletion rule) and are reported to the orchestrator.
