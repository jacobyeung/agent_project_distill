# Amended design: the Spatial-V2 QA redo, its gate and its plan (lane `spatial_v2_v11/design_s3_redo_v2`)

Lane `spatial_v2_v11/design_s3_redo_v2`, trinity-2-18, 2026-12-01 10:03–10:45Z. Status: design complete. Nothing was launched, generated or edited.

**Not for the data lane.** This record contains R0-dev composition statistics. L1 (data) works from `stage/design_s3_redo/l1_sampling_notice.md` only, and no one should forward this record to it.

Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Each fact carries a tag:
- **[V]** read directly in this lane;
- **[R]** taken from the cited record or helper read, not re-checked;
- **[I]** inference or judgment.

**Conduct.** No job, no data generation, no model API call, no Git, no deletion, and no edit to an existing file.
- **Repository and records.** The repo `/scratch/jjyeung/repo_distill_push/spatial_v2` was read only. Records on `/data2` were read by exact path, and GCS was used for listings only.
- **SSH.** Two read-only SSH sessions went to trinity-2-28: the data lane's directory and a candidate-pool profile.
- **Helper reads.** Three read-only helper reads covered the geometry gate, the matched-control trainer and the scene identifiers. One of them ran a single read-only Orchard `scontrol`/`sacctmgr` session.
- **R0-dev.** I read R0-dev's question file only for its composition: counts, option counts and gold distributions. I fixed every threshold below without reading any model's R0-dev predictions.
- **Benchmark use.** No benchmark answer, answer distribution or per-category score sets any training quantity or threshold, with one exception. The rerun variation of identical weights in two environments (the G1 slice: B0 banked vs rebuilt) sets the non-regression margins, as the orchestrator's ruling 4 directs. That variation is evaluation noise, not answer content.

**Inputs.**
- First design: `reports/design_s3_redo.md`.
- Review: `reports/review_design_s3_redo_neon.md`.
- G1 read-out: `reports/receipt_debug_s3_qa_gap_g1.md` and `stage/debug_s3_qa_gap/g1/g1_readout.md`.
- R0-dev assets: `reports/receipt_r0dev_assets.md`.
- Draw rule issued to the data lane at about 10:30Z: `stage/design_s3_redo/l1_sampling_notice.md`.

## 0. What stands from the first design, and what this record replaces
These parts of `reports/design_s3_redo.md` stand unchanged:
- "Question" and "What the design rests on". One correction: the sealed v1.1 Stage-3 ran 600 steps; the redo runs 1,000.
- The Options table rows A–D and the reasons B, C and D lose.
- Cross-cutting 3: the F1 format control for `B1` and its ±1.5 rule.
- "Stage-3 launch settings that change".
- The `s2_v12_lm` / `s3_v12b_cov` settings.
- Everything the review checked and found sound:
  - rejecting options B and C;
  - Stage-3 loading E05-schema rows with no code change;
  - 464 rows per family and 1,000 steps (1.64 passes);
  - the F1 rule;
  - the room-exclusion guards;
  - L2's minimal eval patch, now built (`reports/receipt_r0dev_assets.md`);
  - lettered options rendered as `question + "\nA. …"`, which the review judged interface alignment, not test-format leakage.

This record replaces:
- the Summary;
- Cross-cutting 1 (which stages are redone);
- the R0-dev use rules;
- the data recommendation (draw rule and families);
- option E, now a mandatory matched control;
- T0–T5;
- the build plan;
- the handling of dev_twins in evaluations;
- the timeline, the open risks, and what could not be established.

## 1. Summary
**Recommendation (path X).** When the 4-GPU slot frees at about 20:10Z (15:10 ET), redo Stage-3 only, from Stage-2 parent `5529a5a3`, on E05 v3n. Prepare the Stage-2 language-stream redo now. Submit it the moment Stage-3 exports, and let it continue only if the gate fails on a habit the parent holds.

**What G1 shows.** The counting-≥5, size-under-30 and letter-A habits are already at full strength in the Stage-2 parent. G1 also shows that the redo has leverage:
- The same language-model learning rate moved the count prior from 7.5% to 96.5% within one 1,000-step stage.
- Stage-3 at that rate changed 44% of the parent's answers without any contradicting rows.

**X against Y.** X beats Y on expected time whenever the Stage-3-only redo passes with probability above 0.40. I estimate 0.75.

**The draw.**
- Equal quotas over doubling strata for counts and sizes.
- Option-text strata for direction and camera motion.
- Chiral labels balanced by adding mirrored rows at the same family size.
The data lane implemented the draw by 10:24Z [V, code read, not run by this lane: `stage/e05_v3n/strata_v3n.py`, `draw_v3n.py`, `mine_chiral.py`].

**The gate.** It reads R0-dev once per candidate. A candidate must pass:
- two-sided habit checks against R0-dev's own gold composition and against the letter rates implied by each item's option count;
- a +1.0 macro gain over v1.1, with non-regression on all nine families;
- a geometry non-regression check (`fast_eval`, about 15 min per checkpoint);
- a slot-shuffle non-regression check.

**The matched control (B1′).** B1′ is a new HF trainer of about 300–400 lines. It uses the same rows and the same language-model schedule (two phases, about 2,000 steps). It needs 16–28 GPU-h on 4 GPUs and does not fit the 1-GPU `general` queue.

**When the checkpoint is ready.**
| Path | Sealed and evaluated (Dec 2) | Hours from 10:35Z |
|---|---|---:|
| X passes | 03:30Z (22:30 ET Dec 1) | 17 |
| Y | 09:30Z | 23 |
| X fails and Y follows | 13:40Z | 27 |

## 2. Which stages are redone

### 2.1 G1 (job 178345) against its pre-registered rules
| Rule (fixed before the run, `reports/debug_s3_qa_gap.md`) | Result: Stage-2 parent / sealed v1.1 / B0 [R, G1 receipt] | Reading | Points to |
|---|---|---|---|
| D1 counting answers ≥5 above 51.8% | 96.5 / 96.0 / 7.5% | Stage-2 planted it | Redo Stage-2's language stream only if Stage-3 cannot move the parent (D3) |
| D1 object-size answers <30 above 17.3% | 26.0 / 28.0 / 6.5% | Stage-2 planted it | Same |
| D1 room-size median below 10.1 m² | 10.37 / 6.25 / 14.0 (near miss) | Half in Stage-2, finished in Stage-3 | Room size stays uncovered on either path |
| D2 parent − B0 on dsi, both intervals exclude 0 | −2.02 [−5.98, +1.95]; −1.80 [−5.84, +2.19]: no | Stage-2 does not measurably cost dsi | Not "stop and rethink" |
| D2 v1.1 − parent on dsi below 0 | −2.73 [−5.05, −0.53] | Stage-3 costs dsi | Redo Stage-3; dsi is read once, at the end |
| D2 parent dsi letter-A share above 26% | 36.4 / 35.9 / 16.4% | Stage-2 planted the letter shift with no lettered training row | The redo's 2,320 lettered rows target it; T3(b) checks it |
| D3 parent = v1.1 agreement ≥85% (no leverage) or ≤60% (material change) | 55.6% | Stage-3 at LM LR 2e-6 moves this parent's answers materially | Redo Stage-3 only, first |

The pre-registered three-way map, read against the result:
- **Redo Stage-3 only:** D3 ≤60%, whatever D1 says. **Met.**
- **Also redo Stage-2's language stream:**
  - before any run: D1 met and D3 ≥85% (the parent holds the habits and Stage-3 cannot move it);
  - after a Stage-3-only redo: T3 fails on a habit the parent holds (§5.5).
  **Not met now; this is the fallback.**
- **Stop and rethink:** D2 shows Stage-2 costs dsi with both intervals excluding 0 while the letter shift is absent from Stage-2. That pattern would mean a geometry-stage cost that no QA-data redo reaches. **Not met.**

### 2.2 X (Stage-3 first, Stage-2 as fallback) or Y (Stage-2 then Stage-3 at once)
**Durations.**
- Stage-3: 1,000 steps × 13.73 s plus load and export ≈ 4.1 h on the slot [R: v1.1 ran 600 steps in 2:33:41].
- Stage-2: 1,000 steps × 19.18 s plus load and export ≈ 6.1 h [R: s2_v11 took 5:36:12 elapsed].
- Gate reads: ≈1.0 h on two 1-GPU jobs.
- Six benchmarks: 8,865 items × 0.84 s ≈ 2.2 h [R].

| Path | Seal (UTC, Dec 2) | Evaluated | Slot hours before downstream starts |
|---|---|---|---|
| X, gate passes | ~01:15Z (20:15 ET Dec 1) | ~03:30Z | 4.1, plus ≤1 h of a speculative Stage-2 that is then stopped |
| X, gate fails on a parent-held habit, then Y | ~11:25Z | ~13:40Z | 4.1 + 10.2 |
| Y | ~07:20Z | ~09:30Z | 10.2 |

**Break-even.**
- X seals 6.1 h earlier than Y when it passes.
- X seals 4.1 h later than Y when it fails, because the speculative Stage-2 starts the moment Stage-3 exports.
- X is therefore the better bet whenever P(X passes) > 4.1 / (6.1 + 4.1) = **0.40**. Without the speculative launch the threshold is 0.46.

**What the Stage-2 result implies about P(X passes).**
- *Lever.* Stage-2 moved the count prior from 7.5% to 96.5% ≥5 within one 1,000-step stage at LM LR 2e-6, from about 890 count samples (511 of 5,476 rows × ≈9,500 QA samples).
  - The redo runs the same learning rate and step count with about 760 count samples (464 of 7,324 rows × 12,000 QA samples).
  - About 64% of those targets lie below 5, so they contradict the habit directly.
  - It also adds about 3,800 lettered samples against a letter shift that Stage-2 built with none.
  - Cross-entropy pushes hardest on confident errors, so removing a planted prior should not take longer than planting it [I].
- *Leverage on this parent.*
  - Stage-3 at the same rate changed 44% of the parent's answers (D3) while training on the same rows. It also pushed room size further (10.37 → 6.25 m²).
  - Stage-2's own log shows how fast the LM fits new answer forms at this rate: `l_lm` fell from 2.10 at step 1 to 0.23 by steps 51–100 [R, `reports/debug_s3_qa_gap.md` R7].
- *Against.*
  - The habits sit at full strength and already generalise beyond E05's templates.
  - Counts are 6.3% of the redo's QA rows, against 9.3% in Stage-2.
- *Estimate.* P(X passes T3's habit checks) ≈ **0.75** [I, judgment]. The other gate risks (direction after the chiral balance, geometry) apply to Y as well, so they do not separate the paths.
- *Conclusion.* The Stage-2 result does not lower P below the 0.40 break-even. It shows the habits are strong, but it also shows they are cheap to move at this learning rate.

**What Y buys beyond time.**
- A lineage that never trained on range-filtered rows.
- A matched control with a single dataset.
- dev_twins as a QA-held-out dev set. Its rooms stay seen by geometry training, so it never becomes a benchmark.
None of these outweighs starting downstream six hours earlier at P ≈ 0.75.

**Decision of record (benchmark-independent).** G1 is a benchmark slice, so here it only diagnoses which stage holds the habits.
- The switch rule uses the development set. L3 reads the Stage-2 parent and v1.1 on R0-dev, ending at about 15:00Z.
- If their R0-dev answer agreement is **≥85%** (D3's threshold applied to R0-dev), switch to Y before 20:10Z. Otherwise run X.
- The parent's R0-dev T3 statistics also define which T3 failures count as "parent-held" in §5.5.

**Hedges under X.**
1. L5 builds Y's Stage-2 inputs as soon as the data file lands.
2. Submit `s2_v12_lm` on the slot the moment `s3_v12_cov` exports (~00:15Z). If the gate passes, stop it and append a stop notice. It costs at most 1 h of slot time that would otherwise sit idle during the gate.
3. Optional accelerator: run `s2_v12_lm` on `preempt` from about 18:00Z. Do this only if `sinfo` shows four idle H100s on one node then, and only if the submit helper accepts a partition override [I, unverified].
   - Y's Stage-3 could then start on the slot at 00:15Z, in parallel with X's gate.
   - A preemption restarts Stage-2 from step 0.

## 3. Training data: E05 v3n

### 3.1 The draw (`stage/design_s3_redo/l1_sampling_notice.md`)
**One procedure for every draw.**
- Equal quotas over strata fixed in advance.
- When a stratum runs short, its deficit is spread equally over the strata that still have rows (water-filling).
- Within a stratum, rows are taken in sha256(row_id) order.
- No row is ever upsampled.

**count_natural (464 rows).**
- Strata: one per doubling, {1}, {2}, {3–4}, {5–8}, {9–16}, {17+}.
- Pool: 2,668 candidate pairs on 202 captures, 63% of them at count 1 [V].
- Expected result: about one fifth each at 1, 2, 3–4 and 5–8. Every verified 9–16 row (about 11%) and 17+ row (about 3%) is taken. The median is 3, and no single value exceeds about 22%.
- Count 1 stays in. The templates ask for a deduplicated multi-view count, and one object seen in many views is a valid case of that task.

**object_size_natural (464 rows).**
- Strata by longest side: [0, 0.25), [0.25, 0.5), [0.5, 1), [1, 2), [2, ∞) m.
- Pool: 1,615 referents with no point mass.
- Expected result: about 15% under 25 cm and about 21% in each other stratum. The median is about 0.8–1 m.

**mc_rel_direction and mc_camera_motion.**
- Strata: (frame or kind, correct option text), 58 rows each. Letters are then uniform, 116 per letter.
- Reason: uniform letters leave the option text free to carry a habit. In the pool prefix, "front" is 57% of quadrant answers and "forward" 36% of translation answers [V].

**chiral_direction_toward and chiral_direction_away.**
- Strata: the four labels, at fixed family sizes of 460 and 447 rows.
- The strata are filled with about 290 mirrored new rows from the E05 v2 generator rule.
- This removes the "toward → front, away → back" shortcut (55.9% and 57.7%, with the opposite label near 5%) while keeping the direction dose.
- Leaving the skew in place could only be defended by the gains it came with, and that defence is not admissible.

**Option count.** Every lettered family has four options. The evaluator also asks two- and three-option items, so T3(b) watches for out-of-range letters.

### 3.2 Task families against the taxonomy
Two taxonomy records written before 2026-11-30 define the families:
- `reports/w1_student_state.md`:21–23 (2026-11-28): `B1`'s documented routed and direct types.
- `/data2/jjyeung/agent_project_data/distill_design/MIX_STREAMS_DESIGN_20261108.md` §4.1–4.2 (2026-11-08).

A family is included when the E05 factory has an exact ground-truth operator on K1 training captures (`stage/e05_v3n/factory_ref/geo_solver.py`, `mine_v3n.py`).

| Taxonomy family (source) | Exact operator on K1 captures | In E05 v3n | Reason |
|---|---|---|---|
| Relative direction easy/medium/hard, toward/away (w1:23; MIX §4.1) | yes: `ego_polar_metrics` on GT centroids | yes: chiral toward/away (kept, balanced); `mc_rel_direction` (new, quadrant and diagonal frames) | operator plus taxonomy |
| Relative distance (w1:23; MIX §4.1) | yes: OBB surface gap, agreeing with centroids | yes: `mc_rel_distance` | same |
| Object absolute distance (w1:22, routed; MIX §4.1) | yes: OBB surface gap | yes: `metric_distance`, `multi_instance_disambig` (kept) | same |
| Object size (w1:23; MIX §4.1) | yes: OBB longest side | yes: `object_size_natural` (replaces the <30 cm family) | same; the range filter was a support gap visible from the family definition |
| Room size (w1:23; MIX §4.1) | **no**: K1 GT holds per-frame instance masks, OBBs and poses, not a closed floor polygon; the factory has no area operator | no | uncovered |
| Counting (w1:23; MIX §4.1) | yes: `count_3d_instances` | yes: `count_natural` (replaces the ≥5 family) | operator plus taxonomy; same support-gap reason |
| Totals across categories (w1:23 "counting & totals") | yes: a sum of `count_3d_instances` | no | a scope choice, not driven by results; cheap to add later |
| Appearance order (w1:23; MIX §4.1) | yes: first-seen anchor frames from GT masks | yes: `mc_appearance_order` | operator plus taxonomy |
| Camera displacement (w1:22) | yes: GT poses | yes: `camera_motion_forward/reversed` (kept) | same |
| Camera movement direction and rotation (w1:22) | yes: GT poses | yes: `mc_camera_motion` (translation, turn) | same |
| 3D box (w1:23) | yes: GT OBBs | no | a scope choice: Spatial-V2 supervises grounding through its QMG head (`l_qmg`) rather than LM text [I]; not driven by results |
| Route planning (w1:23) | **no**: needs walkable-space paths; MIX §4.2 rejected route rows on 2026-11-08 because "its routes join landmark centroids, not walkable nodes" | no | uncovered |
| VSTI relative types (w1:23) | partly: camera–object distance at a frame, camera displacement | partly: `ego_polar_out_of_view_cam_k`, `camera_motion_*` (kept) | same |
| Relative size (E05's own family) | yes: OBB longest side and volume | yes: `relative_size_neighbor_guard` (kept; answer position 51/49), `mc_relative_size` | operator |

No inclusion or omission now rests on last night's results. The one that did, keeping the chiral skew because direction gained, is changed (§3.1). The new lettered families do not copy any benchmark's arity mix: all of them use four options.

### 3.3 Independence
Each quantity in the data has a source that stands without last night's benchmark tables:

| Quantity | Source |
|---|---|
| Families | §3.2 |
| Answer forms | the harness's own rendering |
| Values | our own pools |
| Strata | the doubling rule and the option sets |
| Letters | uniform by construction |
| Family size | 464, the mean of the kept E05 v2 families |
| Steps | 1,000, for pass parity with the sealed run |

The record discloses that a benchmark result triggered the redo.

## 4. R0-dev: what the gate measures
**Composition** [V, `stage/debug_s3_qa_gap/r0dev/out/qsets/R0_QUESTIONS_dev_f32.jsonl`, sha `b4e278f2…`]. 2,169 items on 98 ScanNet++ rooms (100 rooms are listed; two have no items).

| Family | Items | Options |
|---|---:|---|
| Counting | 385 | numeric |
| Object size | 293 | numeric |
| Absolute distance | 290 | numeric |
| Relative distance | 279 | 4 |
| Appearance order | 246 | 4 |
| Direction easy | 192 | 2 |
| Direction medium | 194 | 3 |
| Direction hard | 192 | 4 |
| Room size | 98 | numeric |

1,103 items are lettered.

§5 uses only these composition facts:
- **Counting:** gold shares 0.0% at 1, 54.0% at 2, 29.4% at 3–4, 16.6% at ≥5.
- **Object size:** median 52 cm; 21.8% under 25 cm; 16.0% at or above 2 m.
- **Absolute distance:** median 2.18 m.
- **Room size:** median 19.2 m².
- **Letters:** gold shares A/B/C/D are 32.0 / 30.2 / 22.1 / 15.7%. The shares implied by each item's option count under uniform answering are 30.8 / 30.8 / 22.1 / 16.3%.
- **Direction option text:**
  - hard items: front-left plus front-right is 56.3%;
  - medium items: "back" is 28.9%.

**What it measures.** Eight of nine families use VSI-Bench's templates verbatim (review finding 5).
- R0-dev therefore measures VSI-Bench's question forms on 98 rooms that no Spatial-V2 stream and no benchmark contains (guard and census, `reports/receipt_r0dev_assets.md`).
- It is a proxy for VSI-form questions, not an independent wording. A gain on it shows better answers to those forms on unseen rooms; it cannot show robustness to other wordings.
- It is blind to camera motion, dynamic scenes and route planning, the tasks of dsi, vsti450 and egoexo4d_2ab. It is also blind to ScanNet and ARKit rooms.

**How it is used.**
- R0-dev is read once per candidate checkpoint: v1.2, and v1.2b only if Y runs.
- It is read once per reference arm: B0, B1 free-form and prefill, v1.1, the Stage-2 parent, and the B1′ arms.
- No threshold, data mix, step count or stopping point is tuned on it. Every Stage-3 run exports its final step only.
- The thresholds in §5 are fixed in this record before any reference reading lands. Reference arms are reported against them, and the thresholds are not revised afterwards.

**Blind-spot check (L10; optional; a flag, not a gate).**
- *Items.* About 200 lettered camera-motion items (translation and turn, four options, option-text strata, uniform letters) on the 53 K1-heldout captures (50 rooms).
  - The K1 guard keeps these captures out of every Spatial-V2 training stream. Stage-2 used them only as validation [R, `logs/s2_v11_full1000/config_summary.json`:44–52].
  - The items come from GT poses, using the v3n `mc_camera_motion` rule and the factory's own templates. Camera items need no visual check, so no API call is needed.
- *Build.* Convert them as L2 did: qid `k1ho_cam:<id>`, 32 anchor frames with timestamps from the K1 bundle tar, and an eval-only code tar with one registry entry. About 3 h of CPU work, then about 5 min per checkpoint.
- *Flag.* v1.2 < v1.1 − 3 points (T4(ii)'s formula at n = 200).
- *Coverage.* It covers camera motion in our own wording on unseen rooms. Dynamic content stays uncovered, because K1 captures are static.

## 5. Tests and decision rules
### 5.1 T0, data report (L1, before launch; any failure means fixing the data, and no GPU time is spent)
- **Unchanged checks:**
  - rows per family;
  - ground-truth recompute agrees 100%;
  - `verify_e05_v2_capture_join` with the guard (0 hits);
  - `assert_zero_tool_row` and the telemetry regex;
  - every row encodes within `SEQ_LEN=192` with the worst-case 16-index frame line;
  - letter positions per lettered family within one row across A–D;
  - histograms from our data only.
- **dev_twins:** no new row on a dev_twins scene or a same-room sibling. Kept E05 v2 rows stay, and Stage-3 drops rows on the 30 scenes itself. This is the scoping the data lane has been told.
- **Checks added by the notice:**
  - per-stratum tables, and `draw_report.json` reporting `valid`;
  - count_natural's largest single-value share ≤25%;
  - option-text shares in mc_rel_direction and mc_camera_motion within one row of 25% per frame or kind, unless a stratum is reported exhausted;
  - residual chiral label shares;
  - blind baselines: the best constant answer per family, and for count_natural a leave-one-out lookup from the category word.
- **Scene overlap (L9, §7):** zero H1 and zero H2 hits on E05 v3n rows.

### 5.2 T1, start-up (unchanged)
The log must show `[Stage-3 Data] qa = EXPECT_E05_ROWS`, replay fraction 0.25 and 0 join rejections. Otherwise abort.

### 5.3 T2, training monitoring (no automatic abort or fallback on aggregate loss)
**T2a, logged terms.**
- `train_log.jsonl` records every step (`--log-every` defaults to 1, `train_stage3.py`:531, 750–760 [V]): `l_lm`, `l_geo`, `l_qmg`, `l_zhi`, `l_aux_slot`, `grad_norm`, `step_time_s` and memory.
- The watcher compares the redo's steps 1–50 with the sealed run's steps 1–50, and the redo's steps 951–1,000 with the sealed run's steps 551–600 (`logs/s3_v11_final/train_log.jsonl`). It flags:
  - a geometry term (`l_geo`, `l_qmg`, `l_zhi`) whose window mean falls outside the sealed run's per-step range over the matching window (for example `l_qmg` 3.63–6.11 and 3.16–4.97 [V]);
  - a window-mean `step_time_s` above twice the sealed run's 14.1–14.4 s.
- Source: the sealed run had the same geometry streams and settings.
- *Detects:* data-path faults, NaNs (the trainer itself raises on a non-finite grad norm), I/O stalls, and drift of the geometry losses.
- *Cannot detect:* whether the new rows are learned. `l_lm` and `l_aux_slot` move with the row mix by design, so they are reported, not flagged.

**T2b, per-family LM loss without any training-code change.**
- The composition of each step is a deterministic function of the seed (`stage3_data.py`:461–472; `train_stage3.py`:472, 652–656 [V]):
  - `Stage3MixedDataset.set_epoch` permutes QA and replay items with `np.random.default_rng(seed + 7919·epoch)`;
  - `DistributedSampler(shuffle=True, seed)` then deals them to the ranks.
- A CPU script (L4) replays that schedule from the sealed code and the E05 v3n file to get each step's family counts. It then fits each family's mean LM loss per 100-step window by non-negative least squares on the logged `l_lm`. Each logged step averages 16 samples, and replay samples contribute 0.
- *Validation first, on the sealed s3_v11 log:*
  - the replayed number of QA samples per step must predict the logged `l_lm` with a positive slope;
  - the windowed fit must reproduce the logged QA-loss level of 0.34 → 0.31 [R, `logs/debug_s3_qa_gap/a5_out.md`].
- *Detects:* whether count_natural, object_size_natural and the lettered families carry loss at the start, and whether that loss falls.
- *Cannot detect:* which samples were whole-visually masked (the mask is drawn on the GPU, `stage2_model.py`:2974–2975 [V]), transfer to other wordings, or anything finer than a family mean.
- *Use:* it informs the orchestrator and never triggers an automatic action. For example, a count_natural estimate that is not below half its steps 1–100 value by step 300 is an early sign of a T3(a) failure.

**Unmeasured; each needs a code change, so it is recorded and not gated:**
- The review's step-0 per-family loss on 200 rows ("5 min, 1 GPU"). The trainer has no loss-only mode, and its full-LM AdamW state with FP32 masters (≈145 GB) does not fit one H100 [R]. A 4-GPU launch at learning rate 0 would take slot time and would still mix families in every step.
- Content-token cross-entropy. The log holds only the mean over all supervised tokens, eight of which are format tokens.
- A step-200 R0-dev probe. Stage-3 exports only its final step.

### 5.4 T3, habit checks on R0-dev predictions (two-sided; a failure blocks the seal)
**(a) Counting, 385 items.** The predicted share in each stratum must lie within ±15 pp of the gold share.

| Stratum | Gold share | Allowed predicted share |
|---|---:|---|
| {1} | 0.0% | ≤15.0% |
| {2} | 54.0% | 39.0–69.0% |
| {3–4} | 29.4% | 14.4–44.4% |
| {≥5} | 16.6% | 1.6–31.6% |

- Gold shares: R0-dev's composition.
- 15 pp exceeds the largest shift an evidence-following model with a systematic one-count overcount would produce on this composition (+8.8 pp into ≥5). It is also six or more binomial standard errors at n = 385.

**(b) Letters, 1,103 items.**
- Each letter's predicted share must lie within ±5 pp of the share implied by uniform answering given each item's option count (A 30.8, B 30.8, C 22.1, D 16.3%).
- Letters the item does not offer must stay at or below 1% of lettered answers.
- Sources:
  - The reference rate comes from task structure.
  - R0-dev's gold letters sit within 1.2 pp of it, so a correct model passes. 5 pp is about 3.5 binomial standard errors at n = 1,103.
  - The 1% bound is there because an out-of-range letter is a format failure that four-option training rows could plant.

**(c) Room size.** Exempt, because E05 v3n has no room rows (ruling 2). It is reported as uncovered and still enters T4(ii).

**(d) Object size, 293 items.**
- The predicted median must lie within a factor of 2 of the gold median: 52 cm, so 26–104 cm.
- The predicted share under 25 cm must lie within ±15 pp of gold: 21.8%, so 6.8–36.8%.
- The predicted share at or above 2 m must lie within ±15 pp of gold: 16.0%, so 1.0–31.0%.
- Sources: R0-dev's composition. A factor of 2 is one stratum of the training draw; 15 pp as in (a).

**(e) Direction option text.**
- Hard items: the predicted share of front-left plus front-right must lie within ±15 pp of gold: 56.3%, so 41.3–71.3%.
- Medium items: the predicted share of "back" must lie within ±15 pp of gold: 28.9%, so 13.9–43.9%.
- Sources as in (a). This check catches a "front" habit, whether it comes from option text or from the chiral cue.

**(f) Absolute distance, 290 items.**
- The predicted median must lie within a factor of 2 of the gold median: 2.18 m, so 1.09–4.36 m.
- Sources as in (d). This check catches a scale habit from the unit mix of the kept distance families.

### 5.5 T4, seal (every condition must hold), and what each outcome triggers
**(i) Gain.** The R0-dev macro over the nine categories (the registry's `macro_over_categories`) must satisfy v1.2 − v1.1 ≥ +1.0.
- Source: the margin exceeds the 0.8-point movement that identical weights showed between environments last night.

**(ii) Per-family non-regression, all nine families.** v1.2 − v1.1 ≥ −m, with m = ceil(3.7 × √(80 / n)):

| Families | n | m (points) |
|---|---|---:|
| Direction easy, medium, hard; appearance order | 192–246 | 3 |
| Relative distance, absolute distance, object size, counting | 279–385 | 2 |
| Room size | 98 | 4 |

- Source: the largest same-weights per-family difference on the G1 slice (B0 banked vs rebuilt: 3.7 points on 80 direction-easy items), scaled by √(80/n) to each family's size.
- This condition blocks a seal that fixes counting while another skill regresses.
- It is stricter than ruling 4, which named only the families the redo does not target (§10).

**(iii) Geometry.** Run `fast_eval --mode native_k1` (K1-heldout: 53 captures on 50 rooms) and `--mode habitat_e0` (Hab90: 100 frames in 20 episodes) on the cold-loaded bundle, against v1.1's reading:

| Metric | Allowed change from v1.1 |
|---|---|
| K1 rot_med | ≤ +0.5° |
| K1 absrel | ≤ +0.005 |
| K1 delta1 | ≥ −0.005 |
| Hab90 fovfix absrel | ≤ +0.005 |
| Hab90 fovfix delta1 | ≥ −0.005 |

- Source: the tolerances pre-registered in `eval_g3_gate.py`:48–57 and 284–297 [V].
- The reference is v1.1 because downstream would otherwise start from v1.1. The Stage-2 parent's reading is reported beside it.
- Latency is reported, not gated. The G0 bundle's K1 p95 was 370 ms against the 150 ms limit, which is an architecture property, not a regression [R].
- Feasibility [R, helper read of `eval_g3_gate.py`/`fast_eval.py`]:
  - no Python change is needed, only a new sbatch wrapper;
  - all inputs are on GCS (`stage2_data_v1/k1_stage2_bundle.tar`, `stage3_eval_v1/geom/habitat_rand100_smoke20_rgb_gtdepth_100frames.npz`, `da3_src.tar.zst`, `da3_deps.tar.zst`);
  - it takes about 15 min per checkpoint on one H100.

**(iv) Slot use.** Run `eval_g3_gate.py --shuffle-on r0` on a fixed 1,000-item R0-dev subset (the items with the lowest sha256(`"slot subset v1|"` + qid)). v1.2's score drop under slot shuffling must be at least v1.1's drop − 2.0 pp.
- Source: this is non-regression against the checkpoint v1.2 replaces. The drop is the difference of two readings, each subject to the 0.8-point same-weights movement; 1.6 rounded up gives 2.0.
- The script's absolute `shuffle_min_drop_pp` ≥10 is reported, not gated (§10).
- It takes about 45 min per checkpoint.

**Flag, not a gate.** If R0-dev micro (item-pooled) v1.2 − B0 < +3.0 pp, expect no QA WIN over B0; the orchestrator decides whether downstream waits.
- Both the margin and the averaging are the ones registered in `eval_g3_gate.py`:98–118 (`r0_min_delta_pp`). The macro difference is printed beside it.

**Outcome → action.**
| Gate outcome | Under X (v1.2 from the old parent) | Under Y (v1.2b) |
|---|---|---|
| T3 and T4 pass | Seal v1.2. Stop the speculative `s2_v12_lm` (stop notice). Downstream starts. Six benchmarks read once | Seal; downstream starts |
| T3 fails only on statistics where the Stage-2 parent's own R0-dev reading (L3) fails in the same direction: count ≥5 above its band, size median below or <25 cm above its band, letter A above its band | **Also redo Stage-2's language stream**: `s2_v12_lm` finishes, then `s3_v12b_cov` runs, through the same gate | Stop and rethink |
| T3 fails on a statistic the parent passes: count {1} or {2} band, ≥5 below its band, out-of-range letters, option text | **Stop and rethink**: the new rows planted it, and Y would plant it again | Stop and rethink |
| T4(i) or (ii) fails while T3 passes | **Stop and rethink.** Downstream keeps v1.1 unless the orchestrator rules otherwise | Same |
| T4(iii) or (iv) fails | Do not seal; **stop and rethink** (the Stage-3 recipe damages geometry or slot use) | Same |

### 5.6 T5, claims, and dev_twins
**Claims.** The receipt's rule is unchanged: a benchmark counts as a WIN if the margin over the bar exceeds 1.0 and the paired 95% bootstrap intervals against both B0 readings exclude 0. No training choice follows from the six-benchmark numbers.

**dev_twins.**
- It leaves the redone model's verdict table. The six-benchmark job keeps `dev_twins` in `BENCHMARKS`, so it stays the job-178317 configuration, but the receipt's verdict table lists only vsi5130, revsi999, vsti450, dsi and egoexo4d_2ab.
- It may appear only as one internal appendix line:
  - Under X: "dev_twins: 835 of 1,081 items were Stage-2 training rows; training-fit diagnostic, not held out."
  - Under Y: "dev_twins: QA-held-out (no Stage-2 or Stage-3 QA row on its 30 scenes or their siblings); its rooms were seen by geometry training; disclosed dev set."
- It never selects anything and never prints as a benchmark.

## 6. Matched control B1′ (part of the claim set)
**Why it is needed.** Without B1′, a gain over B0 cannot be attributed to the geometry stages (review finding 6).

**What survives of m544's trainer.** The sealed source `/data3/jjyeung/distill_src_archive/t_b01ce449beffe35b.tar` (792 members) holds the LEG-S1 trainer [R]. That trainer requires exactly 32 frames fed as one video, a frozen protocol JSON and the purged kit, so adapting it costs more than writing a new loop.

**Why the Spatial-V2 trainers cannot serve.** No switch in them runs the plain backbone [R]:
- The frontend always adds to Qwen's visual tokens, and `--no-geo-slots` removes only the slots.
- Spatial-V2 feeds its LM a different visual layout (a raw prefix, flat positions, and the frame index on the temporal M-RoPE axis) from B0's HF layout (`stage2_model.py`:2923–2944, 2980, 3042–3059; `eval_7bench_qa.py`:1062, 1084–1095).

**B1′ specification.**
| Item | B1′ |
|---|---|
| Trainer | New `train_b1prime.py`, about 300–400 lines, on HF `AutoModelForImageTextToText` with the Qwen3.5-9B snapshot `c2022362`.<br>Images: B0's native layout (16 images in the user turn, HF M-RoPE), built with the evaluator's processor settings (`hf_image_processor_kwargs`, 320×320 bilinear, pixel-identical to `rgb_qwen` [R]).<br>Text: Spatial-V2's training text (`render_chat(think_mode="strip", format_instruction=False, prefill_answer=False)`) with target `<answer>{a}</answer><|im_end|>`, and labels on the target only.<br>Rows and per-epoch view selection: from `Stage3ZeroToolQADataset` (same file, seed 17, random subsample) |
| Trainable scope | All LM parameters (8.954 B: decoder, embeddings, lm_head). Vision tower and merger frozen. No LoRA. GatedDeltaNet `A_log`/`dt_bias` kept in FP32, as in Spatial-V2 |
| Optimiser | Stage-3's numerics: AdamW (0.9, 0.95, 1e-8), weight decay 0.01 on the decay groups, clip 1.0, FP32 master weights, BF16 autocast, activation checkpointing, FSDP2 on 4 ranks |
| Schedule, matched to the redone model's LM | The sealed model's LM trains on QA rows in two stages, so B1′ runs both phases:<br>Phase 1 = Stage-2's LM phase: 1,000 steps, LM LR 2e-6, warmup 50, cosine to 0.05.<br>Phase 2 = Stage-3's: 1,000 steps, LM LR 2e-6, warmup 30, cosine to 0.05.<br>Both phases use 12 QA rows per step. Stage-2 averaged about 9.5; 12 is the nearest multiple of 4 ranks above it, which is the conservative side. Replay slots carry no LM loss and are dropped |
| Rows | Phase 1: the rows the redone model's Stage-2 saw, i.e. all 5,476 rows of E05 v2 under X, or `e05_v3n_s2_nodt.jsonl` under Y.<br>Phase 2: E05 v3n without the 30 dev_twins scenes, as in Stage-3 |
| Masking | WholeVisMask off. In Spatial-V2 the mask hides the image but leaves the slots live; the plain model has no slots, so masking off gives the stronger control |
| Evaluation | `eval_7bench_qa.py` HF path on items `721c88bf` (six benchmarks) and on R0-dev, 16 views at 320×320.<br>Primary: the trained protocol (`--hf-think-mode strip --no-hf-format-instruction --no-hf-prefill-answer`, 32 tokens).<br>Secondary: B0's protocol, on R0-dev only.<br>Rule, fixed now: print the protocol with the higher R0-dev micro score |
| Under-tuned objection | Before any "the geometry stages add N points" sentence prints, run B1′-hi: the same two phases at LM LR 1e-5 (`train_stage2.py`'s default). The new model is then compared with whichever B1′ arm scores higher on R0-dev micro. Choosing a baseline arm on the dev set makes the baseline stronger, which is conservative, and the choice is disclosed |
| GPU cost | About 2–3.5 h per phase on 4 H100s, so 4–7 h and 16–28 GPU-h for both phases [I: no plain-Qwen step time has been measured; Stage-3 took 13.73 s/step with the geometry modules]. Evaluation about 3 GPU-h on one GPU. B1′-hi doubles the training cost |
| 1-GPU `general`, 12-hour limit? | **Does not fit.**<br>Full-LM AdamW with FP32 masters needs about 145 GB on one GPU.<br>Only CPU-offloaded AdamW fits (about 100 GiB of host RAM), at about 7–10 h per phase. The two phases would exceed the 12-hour limit per job, and they would hold `general`'s single running-job slot that the evaluations need [R: `general_qos` allows 1 running job and 12 h] |
| Where it runs | `preempt`, on 4 GPUs of one node, from when the trainer passes its test (~18:00–19:00Z). Preemption requeues the job; the trainer saves the phase-1 weights, so a requeue repeats at most one phase. Under X, phase 1's rows exist now.<br>Fallback: the `advanced` slot after the downstream fine-tunes (~09:00–16:00Z Dec 2). It never displaces the redo or the downstream fine-tunes on the slot |
| Build | 6–8 h: the code; a tiny-Qwen3.5 CPU test (the `test_stage3_eval` fixture); a launcher adapted from `orchard_stage3_launch.sh`'s K1/E05 staging; and a dry join on the expected row count. A Codex `gpt-6.2-astra` cross-check runs while the job starts |

**What the paper could claim in each outcome.** The T5 rule is applied against both comparisons, per benchmark and on R0-dev.
- **New model above both B0 and B1′:** "Trained on the same QA rows with the same language-model schedule, Spatial-V2 beats a plain fine-tune of its backbone by N points on [benchmarks]; the geometry stages account for that margin." This is the only outcome that supports "the geometry stages improve spatial QA".
- **Above B0 but not above B1′:** "Spatial-V2 matches a plain QA fine-tune of its backbone on the same rows while adding 3D geometry, manipulation and navigation."
  - The gain over B0 belongs to the QA rows, so no sentence credits the geometry stages for QA.
  - If B1′ beats the new model, that is a hurting result: it does not print (USER 2026-11-27), and a why-and-fix lane starts.
- **Neither:** no QA claim.
  - QA prints only where the model TIEs B0, as evidence that QA is preserved.
  - The geometry stages are argued from downstream results.
  - A why-and-fix lane starts.

`B1` (m544) stays off-protocol. It prints under the F1 rule and with the transfer story, as in the first design.

## 7. Scene and venue overlap check (L9: any lane except L1; CPU, about 1 h; before launch)
**Inputs** [R, helper read; paths exact]:
| Side | Source | Id fields |
|---|---|---|
| Training | K1 manifest: trinity-2-28 `/scratch/jjyeung/orch_n30/k1_ops3/work/manifest_v2/a40fbc19.json` (300 captures: ARKit 162, ScanNet 51, ScanNet++ 87) | `captures[].canonical`, `.room` |
| Training | E05 v3n final file (URI and sha256 from `E05_V3N_REPORT.md`) | `canonical_scene`, `canonical_room` |
| Training | Stage-1B split: trinity-2-28 `/scratch/jjyeung/orch_home_distill/stage1b_mask_targets/split_manifest.json` (233 captures) | `train_rooms`, `train_captures`, and the dev lists |
| Training | HabMultiFov: trinity-2-28 `/scratch/jjyeung/orch_home_distill/work_hab_multifov_train/out/manifest.jsonl` (MP3D, 61 scenes) | `scene_id` |
| Training | Dyn4D clips and QMG (`qmg_ab640_best_ckpt.pt`) training rooms: set at run time, not yet located. L9 finds them from the Stage-2 launcher and config, or records "unchecked" | — |
| Benchmarks | `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/manifests/{vsi5130,revsi999,vsti450,dsi,egoexo4d_2ab}.jsonl`, each ≤2.1 MB, streamed with `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage cat`. Read the id fields only; never print question or answer fields | `scene_id`, `media.dataset` |
| Dev | `stage/debug_s3_qa_gap/r0dev/out/R0_DEV_ROOMS.txt` (100 ScanNet++ rooms) | one id per line |
| Aliases | trinity-2-28 `/scratch/jjyeung/orch_n30/nvkey1/work/excl/arkit_3dod_metadata.csv` (`video_id,visit_id`; 5,047 videos) and `benchmark_scene_exclusions.json` (`physical_groups`, `members[].sibling_of`) in the same directory. The directory digest equals the code's `CANONICAL_K1_EXCL_DIR_SHA256` `0285de23…` | — |

**Physical room key.** Normalise dataset names first (`ARKitScenes` → `arkitscenes`, `ScanNetPPv2` → `scannetpp`, `ScanNetv2` → `scannet`). Then:
- ScanNet → `scannet/sceneNNNN`, with the rescan suffix stripped as `canonical_room_keys` does (`data_k1_local.py`:40–65).
- ARKitScenes → `arkitscenes/venue<visit_id>` from the metadata. A video without a visit stays `arkitscenes/video<id>`.
- ScanNet++ → `scannetpp/<id>`. No source groups several scans of one site, so this is a recorded gap.
- 3RScan, MultiScan, MP3D, dsi (hashes of augmented clip paths) and Ego-Exo4D (take UUIDs) keep their own namespaces. They cannot collide with the K1 corpora; L9 reports their counts.

**What counts as a hit.**
- **H1:** a training capture id equals a benchmark or R0-dev scene id. Must be 0.
- **H2:** a training capture and a benchmark or R0-dev scene share a physical key, i.e. another scan of the same ScanNet room or the same ARKit venue. Report it with the number of benchmark items on that key (counts only).
  - Known case to check: ARKit venue 381879. Its videos 41159521 and 41159526 are training videos; video 41159525 is in VSI-Bench with 17 items [R, `TRAIN_EVAL_SCENE_AUDIT_20261110.md`].
- **H3:** a benchmark scene whose physical key is missing from `benchmark_scene_exclusions.json`. That is a gap in the guard's list, even without any training hit.

**Actions.**
| Hit | Action |
|---|---|
| H1 or H2 on an E05 v3n row | L1 drops the row before launch; a new file and sha256; T0 runs again |
| H2 on a stream already trained (K1 geometry, Stage-1B, QMG) | The receipt prints the affected benchmark with and without the items on that key |
| H1 or H2 on R0-dev | Those R0-dev items leave the gate, recorded before any v1.2 reading |
| H3 | Reported to the orchestrator |

## 8. Build plan
| Lane | Runs on | Inputs | Outputs | Checks | Hours | When |
|---|---|---|---|---|---|---|
| L1 `cov_rows` (data lane) | trinity-2-28, Gemini key | the notice; K1 `a40fbc19`; E05 v2 `30e40631…`; exclusions `a86f177c…` | `e05_v3n_all_verified.jsonl` + `.sha256`, `draw_report.json`, `E05_V3N_REPORT.md`, T0 report, on GCS | T0 (§5.1) | file due 13:20–16:20Z | running |
| L2 `r0dev_assets` | — | — | built (`reports/receipt_r0dev_assets.md`) | — | 0 | done |
| L3 `r0dev_refs` | Orchard `general`, one job at a time through the feeder | L2 assets | R0-dev predictions for B0, B1 (free-form and prefill), v1.1 and the Stage-2 parent; F1 on the G1 slice | T3 statistics for every arm against the fixed thresholds; R0-dev parent = v1.1 agreement (the X/Y switch) | 4–5 wall | running, ends ~15:00Z |
| L4 `s3_v12_prep` | CPU | L1 file, sealed launcher | env file; dry join fixing `EXPECT_E05_ROWS`; `ORCH_SUBMIT_DRY_RUN=1` and `sbatch --test-only` output; T1/T2a watcher; T2b replay script validated on the s3_v11 log | second-agent cross-check while the run starts | 2–3 | after L1 |
| L5 `s2_v12_prep` | CPU | L1 file; `s2_v11_full1000` settings | `e05_v3n_s2_nodt.jsonl` (E05 v3n minus every row on the 30 dev_twins scenes and their siblings); Stage-2 env with `--time=08:00:00`; dry run | matched-row count | 1–1.5 | after L1; ready by ~19:00Z |
| L6 `b1prime` | CPU build; Orchard `preempt` 4 GPUs (fallback: slot after downstream) | E05 v2, E05 v3n, Qwen3.5-9B `c2022362`, Stage-3 data classes, B0 adapter | `train_b1prime.py`, launcher, CPU test; two-phase B1′ weights; R0-dev and six-benchmark predictions | Codex `gpt-6.2-astra` cross-check while it runs | build 6–8; train 4–7 (16–28 GPU-h); eval ~3 GPU-h | build now; train ~18:00Z onwards |
| L8 `geom_slot_gate` | CPU build; 1 GPU (`general` or `preempt`) | GCS `k1_stage2_bundle.tar`, Hab90 npz, `da3_src`/`da3_deps` tars, R0-dev media, bundles | sbatch wrapper for `fast_eval` (native_k1, habitat_e0) and `eval_g3_gate.py --shuffle-on r0` on the 1,000-item subset (latency limit overridden); reference readings for the parent and v1.1 | cross-check | build 2–3; ≈1 GPU-h per checkpoint | build now; references 15:00–17:30Z |
| L9 `scene_overlap` | CPU, not L1 | §7 | `reports/receipt_scene_overlap_v3n.md` + hits JSON | — | ~1 | when the L1 file lands; before launch |
| L10 `k1ho_cam_probe` (optional) | CPU + 1 GPU | K1-heldout poses and frames; v3n camera rule | ~200 items, media tar, eval-only code tar | independent read | build ~3; ~5 min per checkpoint | build now; references before 20:10Z |
| L7 `s3_v12_run_seal` | `advanced` slot + 1-GPU jobs | L4 env | `s3_v12_cov` bundle; R0-dev read (`general`) and geometry/slot read (second 1-GPU job, on `preempt` or after the first); T3/T4 verdict; seal hash; six-benchmark receipt with a five-benchmark verdict table | death watch on the job and on outputs landing | 4.1 slot + ~1 gate + ~2.2 eval | 20:10Z |
| L5b speculative `s2_v12_lm` | `advanced` slot | L5 | a new Stage-2 parent, the start of Y's v1.2b (kept only if the gate fails on a parent-held habit) | stop notice if stopped | ≤1 when stopped; 6.1 if kept | ~00:15Z |

The v1.2 gate reads take precedence on `general`. B1′'s evaluation queues after them or runs on `preempt`.

## 9. Timeline (UTC; ET = UTC − 5; now 10:35Z)
| When | X (recommended) |
|---|---|
| now–16:20Z | L1 draws and verifies. L6, L8 and L10 build |
| 13:20–16:20Z | Data file lands; L4, L5 and L9 run (1–3 h) |
| ~15:00Z | L3 ends; X/Y switch check (R0-dev agreement between the parent and v1.1) |
| 15:00–17:30Z | L8 references (parent, v1.1); L10 references |
| ~18:00–19:00Z | B1′ phase 1 starts on `preempt` if 4 GPUs are free |
| **20:10Z (15:10 ET)** | Slot frees: `s3_v12_cov` starts |
| ~00:15Z Dec 2 | Export. Speculative `s2_v12_lm` starts; R0-dev read, geometry and slot reads begin |
| **~01:15Z (20:15 ET)** | T3/T4 verdict and seal; downstream fine-tunes start (about 7.5 h of slot time) |
| **~03:30Z (22:30 ET)** | Six benchmarks read: **sealed, evaluated checkpoint** |
| ~01:00–05:00Z | B1′ trained and evaluated, if it ran on `preempt` |

**If X fails on a parent-held habit.** `s2_v12_lm`, running since 00:15Z, ends about 06:20Z. `s3_v12b_cov` ends about 10:25Z, the gate about 11:25Z, and the checkpoint is evaluated about **13:40Z Dec 2**.

**Under Y from the start.** `s2_v12_lm` runs 20:10Z → ~02:15Z, `s3_v12b_cov` until ~06:20Z, the gate until ~07:20Z, and the checkpoint is evaluated about **09:30Z Dec 2**.

## 10. Where I disagree with the review or a ruling
1. **Review, T2 fix ("step-0 per-family loss on 200 rows, 5 min, 1 GPU").** This cannot run with the existing trainer: there is no loss-only mode, and the full-LM AdamW state (≈145 GB) does not fit one GPU. I record it as unmeasured. My alternative is T2b, which reads per-family loss from the existing log by replaying the deterministic schedule.
2. **Review, T3(b) "≤10 pp across all letters".** I use ±5 pp. A 10 pp band would admit a model that answers A on 41% of R0-dev's lettered items. 5 pp is about 3.5 standard errors at n = 1,103, and about four times the gold letters' own deviation from the uniform rates, so a model whose letters follow the evidence still passes.
3. **Review, finding 7 fix ("count==1 share ≤ B0 + 15 pp").** It is anchored to B0's own answer shares, which ruling 3 excludes. T3(a) uses R0-dev's gold shares in every stratum instead.
4. **Ruling 4, scope.** I apply per-family non-regression to all nine families, not only to the families the redo does not target. A regression on a targeted family is just as much a reason not to seal, and the broader check costs nothing.
5. **Ruling 4, reference.** The geometry and slot checks compare against v1.1, the checkpoint downstream would otherwise use, and report the Stage-2 parent beside it.
   - I gate slot use on non-regression, not on `eval_g3_gate.py`'s absolute ≥10 pp. That bound has never been applied to any bundle, and v1.1's value is unknown, so as a hard gate it could block every candidate for a property no Spatial-V2 checkpoint may have.
   - It is reported. If v1.1 also misses it, no QA sentence may say that the answers use the slots.
6. **Ruling 6, "same steps and LR".** I match the redone model's whole LM QA exposure: two phases, about 2,000 steps. A control matched to Stage-3's 1,000 steps alone would see half the QA training that Spatial-V2's LM saw, and that invites the under-tuned-control objection.
7. **Orchestrator framing of Y, "makes dev_twins reportable again".** Under Y, dev_twins becomes QA-held-out, but its rooms remain seen by geometry training. It can therefore print only as a disclosed dev-set line, never in a verdict table.

## 11. Open risks
1. **Habits survive X.** The Stage-3-only redo may not override the parent's habits; P ≈ 0.25 [I]. Y is prepared and is submitted speculatively at 00:15Z.
2. **Chiral balance may cost direction points.** If v1.1's direction score leaned on the toward → front cue, balancing the chiral labels can lower it. T4(ii) would then block the seal (3-point margin) and lead to "stop and rethink". The size of this cost cannot be known before the reading.
3. **Count draw against T3(a).** The draw puts about 36% of count targets at ≥5, against 16.6% in R0-dev's gold. A model that falls back on its training marginal could breach T3(a)'s 31.6% bound. The draw rule stands on its own and is not tuned to R0-dev; T3(a) reports the breach if it happens.
4. **Untrained option counts.** All lettered training rows have four options. R0-dev and the benchmarks also ask two- and three-option items; T3(b)'s out-of-range bound watches for that.
5. **dsi.** In G1, Stage-3 cost dsi 2.7 points even with the old rows, and the redo's Stage-3 may repeat that. dsi is read once, at the end, and nothing is tuned on it.
6. **Geometry and slot checks are untested.**
   - They have never run on a bundle.
   - `fast_eval` runs the trunk in `attention_mode="legacy"` without timestamps, while training used `bidirectional` (`fast_eval.py`:401; `stage2_model.py`:1423–1432 [R]). Paired comparisons are unaffected, but the absolute numbers are not comparable with training-time metrics.
7. **B1′ may tie or beat the new model.** Then only the system-level QA claim survives, and a B1′ win is a hurting result that does not print.
8. **`preempt` capacity.** B1′ and the optional parallel Stage-2 need four idle H100s on one `preempt` node. Other users' preempt jobs take freed cards within seconds (memory note `orchard-scheduler-lessons`, 2026-11-10).
9. **R0-dev coverage.** R0-dev uses VSI's question forms, holds only ScanNet++ rooms, and is blind to camera motion and dynamic tasks. L10 covers camera motion, and only in our own templates.
10. **Chiral additions may run late.** If they miss the file's ETA, the draw keeps a partial skew, which T0 reports.
11. **Single seed** throughout.
12. **L1 throughput.** The Gemini visual consensus still bounds the launch; the file is due by 16:20Z, four hours before the slot frees.

## 12. What I could not establish
- Whether an exact floor-area operator can run on K1 captures. The factory has none, and K1 GT holds instance masks, OBBs and poses, so room size stays uncovered.
- B1′'s step time. No plain-Qwen fine-tune has run in this code; 2–3.5 h per phase is an estimate.
- Whether `preempt` can give four H100s on one node tonight, and whether `orchard_submit_gcs.sh` accepts a partition override for the Stage-2 launcher.
- The Dyn4D clip ids and the QMG checkpoint's training rooms; L9 has to locate them.
- Whether K1-heldout captures selected the Stage-1B "best" checkpoint (`qmg_ab640_best_ckpt.pt`). This affects only how L10 is labelled.
- P(X passes). It is a judgment from G1 and the training logs, not a measurement.
- Per-stratum verified pool sizes. Verification is still running, so the expected marginals in §3.1 come from candidate counts.
- Whether `eval_g3_gate.py` and `fast_eval.py` run end to end on a 43 GB bundle on Orchard. They have never been executed there and need a new sbatch wrapper.
