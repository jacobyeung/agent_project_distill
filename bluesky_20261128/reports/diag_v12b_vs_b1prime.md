# Why the matched control B1′ beats Spatial-V2 v1.2b on R0-dev, and what fixes it (lane `spatial_v2_v11/diag_v12b_vs_b1prime`)

Lane on trinity-2-18, 2026-12-02, 03:37–04:35 ET. Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`.
- **Constraints kept.** No job was submitted, held, released or cancelled. No Git, no deletions. No benchmark item or benchmark prediction was read.
- **Data.** R0-dev is a development set here, and this record holds only aggregate R0-dev statistics. Per-item files derived from R0-dev ground truth stay under `stage/diag_v12b_b1p/`.
- **Revision.** This is the second version. It applies the Codex `gpt-6.2-astra` hostile read (§9).

## Question
On R0-dev (2,169 items, like with like: trained prompt, greedy decoding, 32 tokens):
- v1.2b scores 50.55 micro and 49.53 macro.
- B1′ (LR 2e-6, primary protocol) scores 52.83 micro and 52.60 macro.
- The paired macro difference is −3.07, with item interval [−5.08, −1.04] and scene-clustered interval [−5.35, −0.88] (the latter computed by the cross-check).

Is this a fair comparison? Where are the points lost? What causes the loss? What fixes it, at what cost, and which claim can each fix support?

## Answer
1. **Fair as a recipe comparison. No measured evaluation artifact explains the −3.07.**
   - **What both paths share:** the 2,169 items, view selection, the 320-px pixels, the question text, the 32-token greedy budget and the scorer.
   - **The one measured quirk:**
     - B1′ decodes past its trained `<|im_end|>`, and the parser scores its last closed answer.
     - Scoring its first answer instead moves it −0.05 micro and −0.07 macro.
   - **Where the model inputs differ, by design:**
     - v1.2b reads images as a raw prefix with 1-D positions;
     - it also gets a 280-px DA3 stream and timestamps, plus slots and a geometry delta.
   - That layout and execution-path difference is **not yet excluded** as a cost. A same-weight parity bundle that tests it is built (§5, F0).
   - **On the training side:** the two runs match on rows, samples, frames, LM learning rate, schedule and optimizer.
   - **Unmatched by design:** visual-prefix masking, geometry losses sharing the LM update, a step-varying joint clip, the vision LoRA and the layout. Their signs on QA are unmeasured.
2. **Where the points go.**
   - **Significant deficits.** Room size (−9.08, contributing −1.01 to the macro) and appearance order (−7.32, contributing −0.81). Their marginal intervals exclude 0.
   - **Non-significant deficits.** Five more families are negative.
   - **No resolved gain.** No family gains significantly, the geometry families included.
   - **Not concentrated.** Without room size, the eight-family macro gap is still −2.32.
   - **Room size is underestimated.** It has no training rows at all. v1.2b's median answer is 10.1 m² against a gold median of 19.2. Its Spearman ρ with gold is 0.44, against 0.53 for B1′ and 0.87 for B0. This fits forgetting, but proving forgetting needs a pre/post comparison on a common path.
   - **More reliance on answer priors:**
     - v1.2b answers "2" to 55.8% of counting items (B1′ 45.2%);
     - its absolute-distance ρ is 0.50 (B1′ 0.62).
3. **Cause: the best-supported hypothesis, not established.** The Spatial-V2 objective, in both stages, gives the language model less effective QA learning on the same rows.
   - **Evidence.** On step-aligned identical samples (step alignment exact in Stage 3), v1.2b's per-sample QA training loss behaves differently:
     - it is lower early in Stage 2;
     - it ends both stages 1.31–1.35× as high as B1′'s;
     - Stage 3 widens the gap from 1.12× to 1.33×.
   - In the older lineage, the Stage-2 parent already underestimated room size (33.4), and its Stage 3 added only +0.32 macro.
   - **Weight space** (the F1 job's report, 04:30). The two LMs moved by similar amounts in mostly different directions (cos 0.20; the output head 0.94).
     - After Stage 2 the LM had already moved 70% as far (by norm) as v1.2b's final LM, mostly in the same direction (cos 0.76).
     - Alignment with the control is lowest where geometry losses reach (stored layers 0–23 and the embeddings) and rises in the QA-only layers 24–31.
     - This fits the hypothesis, but it is confounded by depth and by the BF16 rounding of the control's export.
   - **Strongest unexcluded alternative: (c).** The non-native layout or the bundle execution path costs QA in itself.
   - **What would overturn the hypothesis:**
     - the parity bundle scoring far below B1′'s native 52.6;
     - a mask-off Stage 3 that leaves the QA gap in place.
4. **Fixes, cheapest first** (exact claim wording in §4):
   - **F0:** the parity bundle. Diagnostic only.
   - **F1:** a training-free LM merge toward B1′. CPU plus 1-GPU jobs.
   - **F2:** visual-prefix masking off in a Stage 3 from the same parent. About 5 h of the 4-GPU slot.
   - **F4:** a Stage 2 that protects QA. About 11 h plus a code change.
   - F1 and F2 can at best support "adding geometry costs no QA against the matched control", and only with a non-inferiority bound and a geometry-content intervention. No fix can support "geometry improves QA" on this evidence.
5. **Built. This lane submitted nothing.**
   - F1 job, F2 scripts (both LRs), the parity-bundle job and the R0-dev evaluation scripts. Every self-test and dry run passes.
   - By the orchestrator's 04:10 ruling, lane `qa_eval_pack_advanced` submits the F1 job and four R0-dev evaluations (readings about 08:30 ET).
   - F2 waits for the slot. R1-dev was declared at 04:05 ET. The SLOT_REQUEST runs LR 2e-6 first.

## 1. Fairness table
**Sources:**
- `stage/b1prime/MATCHING_TABLE.md`;
- `logs/s3_v12b_cov/{config_summary.json, consolidated_bundle/model_config.json}`;
- `logs/s2_v12_lm/config_summary.json`;
- the sealed code `159e269e` unpacked in `logs/s3_v11_final_codecheck/x/spatial_v2/`;
- the B1′ code (`stage/diag_v12b_b1p/b1p_code_v2/`);
- both runs' `train_log.jsonl`;
- both R0-dev shard receipts;
- B0's `preprocessor_config.json` and tokenizer files, read on Orchard.

**Training**

| # | item | v1.2b (Stage 2 `s2_v12_lm`, then Stage 3 `s3_v12b_cov`) | B1′ | could it move 3 points? which way |
|---|---|---|---|---|
| T1 | starting LM | Qwen3.5-9B `c2022362`; geometry modules from Stage-1 checkpoints | Qwen3.5-9B `c2022362` | no |
| T2 | trainable groups and LRs | LM 8,953,803,264 at 2e-6; frontend 152M at 3e-6; heads 184M at 5e-5; slot gates ×3. The vision LoRA (r16, 857k) trains at the **LM** LR in Stage 2 and at the frontend LR in Stage 3 (`train_stage3.py`:189-226) | LM 8,953,803,264 at 2e-6 only; vision frozen | LM matched. The LoRA changes the visual features directly: either sign |
| T3 | steps, batch, warm-up | 1,000 + 1,000 steps (Stage 3 ran 1,000 steps, not 2,000); 16 one-sample micro-batches per step; warm-up 50 / 30; cosine to 0.05; fresh AdamW in Stage 3 | the same | no |
| T4 | QA samples | QA per step varies: 3–14 in Stage 2 (8,973 in total); 5–16 in Stage 3 (12,000; exactly 12 on 227 of 1,000 steps). Stage 3 adds 4,000 geometry replay passes | the same samples, step by step. QA is spread round-robin over ranks with zero-weight padding passes; no replay passes run | the per-step QA gradient sum is the same |
| T5 | loss terms | Stage 2: `l_lm` + `l_geo` + 0.5 `l_qmg` + 0.3 `l_zhi` + SF2. Stage 3 drops SF2 and adds 0.2 `l_aux_slot`. Geometry gradients reach the LM through the L8 grounder (including its prompt-embedding input `slot_text_embeds`), the L16/L24 taps and the slot cross-attention | QA cross-entropy only | **plausible; sign unmeasured.** QA is 10.4% (Stage 2) and 8.7% (Stage 3) of the logged loss **value** at the end. That is not a gradient share, and interference or useful supervision are both possible |
| T6 | clipping | joint norm over all trained parameters, clip 1.0. Clip factor p10–p90: 0.076–0.175 (Stage 2), 0.067–0.165 (Stage 3) | LM-only norm, clip 1.0. Clip factor p10–p90: 0.133–0.379 and 0.115–0.288 | **plausible; sign unmeasured.** AdamW cancels a constant scale, not a step-varying one, so its history changes even in layers that only the QA loss reaches |
| T7 | frozen groups | vision tower frozen apart from the LoRA; nothing frozen in the LM | vision frozen; full LM | no LM group differs |
| T8 | precision | FP32 masters; BF16 compute (FSDP2); GatedDeltaNet in FP32 with `solve_triangular` | the same | no |
| T9 | frames | 16 K1 anchors (contact frames plus seeded fill) | the same ids | no |
| T10 | resolution, tokens | 320×320; 100 merged tokens per view; 1,600 per sample | the same | no |
| T11 | **visual-prefix masking** | the fused visual prefix entering layer 0 is zeroed on a Bernoulli(0.25) draw per sample, in both stages. The grounder still reads visual features and RGB, and the slots still carry image-derived input into L16/L24 | never | **plausible; sign and size unmeasured** (the realized fraction and the masked-sample loss are not logged) |
| T12 | **visual layout** | raw prefix before `<|im_start|>user`; no vision markers; 1-D positions with frame-index offsets on the temporal M-RoPE axis; no (h, w) positions | pretrained layout (images inside the user turn, HF (t, h, w) M-RoPE) | **plausible; untested.** F0 tests it on fixed weights |
| T13 | geometry inputs to the LM | geometry delta added to the visual tokens; slots injected at L16/L24; frontend fed a 280-px ImageNet-normalised DA3 stream, timestamps and frame ids | none | the quantity measured; either sign |
| T14 | other streams | Stage 2 also trains Hab-MultiFOV (20%), Dyn4D (15%), K1 geometry and Stage-1B masks | none | only through T5 and T6 |

**Evaluation**

| # | item | v1.2b (bundle path) | B1′ (HF path) | effect |
|---|---|---|---|---|
| E1 | items | R0-dev `11b531c8`; item set `c281b3d6`; 2,169 | the same | none |
| E2 | views | `select_zero_tool_eval_views`: 16 of 32 anchors | the same function | none |
| E3 | pixels | PIL bilinear 320×320; mean and std 0.5 | the same resize; snapshot `Qwen2VLImageProcessor` (mean and std 0.5, patch 16, merge 2, no rescale at 320 px) | none |
| E4 | question text | frame-index prefix + question + options in one ChatML user turn, think stub stripped, no format instruction, no prefill | the same string | none. The complete input differs by T12 and T13 |
| E5 | decoding, answer extraction | greedy; 32 tokens; bf16; stops at EOS; the **first** `<answer>` payload goes to the scorer | greedy; 32 tokens; bf16; no `generation_config`, so it runs to 32 tokens; the full string goes to the last-closed-answer parser | scoring B1′'s first answer changes 10 items: 52.78 / 52.53 (−0.05 / −0.07) |
| E6 | scorer | `score_prediction` | the same | every arm re-scores with 0 mismatches |
| E7 | GatedDeltaNet numerics | 72 FP32 tensors verified at load; `solve_triangular` | generic dtype loader; transformers' torch fallback (fla absent) | **unknown sign and size.** Evaluation details can move a reading several points: B1′'s own protocol change took it from 52.60 to 48.32. F0 tests the whole execution path |
| E8 | code tar | `spatial_v2_code_s3_v11_r0dev.tar.zst` | the same object (pinned `b78cf62f`) | none |
| E9 | tokenizer, chat template | bundle `tokenizer/` (re-saved by a newer transformers) | B0 snapshot | identical `chat_template.jinja` (`a4aee8af`), vocab and 247,587 merges; the bundle only adds audio/TTS special tokens. EOS is `<|im_end|>` in both. Effect: none |
| E10 | other | `slot_intervention_mode=none` on all rows; masking off at evaluation | — | none |

**Verdict.** This is like with like for the recipe, which is what `COMPARISON_RULE.md` §6 compares: "geometry stages" means the modules with their recipe.
- The −3.07 is not a scoring artifact.
- Whether the bundle layout or execution path costs QA in itself is open (T12, E7). F0 answers it.

## 2. Where the loss is (aggregates; `logs/diag_v12b_b1p/paired_analysis_v2.md`, `train_fit.md`)
**Per family, v1.2b − B1′ primary.** The intervals are marginal and exploratory: a paired item bootstrap, 10,000 draws, seed 0.

| family | n | v1.2b | B1′ | B0 | diff | 95% CI | contribution to the macro |
|---|---:|---:|---:|---:|---:|---|---:|
| room size | 98 | 33.47 | 42.55 | 46.12 | −9.08 | [−16.53, −1.73] | −1.01 |
| appearance order | 246 | 54.07 | 61.38 | 50.00 | −7.32 | [−13.01, −1.63] | −0.81 |
| direction easy | 192 | 65.62 | 69.79 | 55.73 | −4.17 | [−12.50, +3.65] | −0.46 |
| relative distance | 279 | 57.71 | 61.29 | 53.05 | −3.58 | [−8.60, +1.08] | −0.40 |
| direction medium | 194 | 52.06 | 55.15 | 40.72 | −3.09 | [−10.31, +4.12] | −0.34 |
| object size | 293 | 50.68 | 52.22 | 50.65 | −1.54 | [−5.32, +2.22] | −0.17 |
| direction hard | 192 | 40.10 | 41.15 | 30.73 | −1.04 | [−8.33, +6.25] | −0.12 |
| absolute distance | 290 | 39.31 | 38.79 | 34.59 | +0.52 | [−4.31, +5.07] | +0.06 |
| counting | 385 | 52.75 | 51.09 | 37.95 | +1.66 | [−2.26, +5.59] | +0.18 |

**Fit on the same rows.** B1′'s schedule replays the Spatial-V2 loaders. v1.2b's per-sample QA cross-entropy is computed as `l_lm × 16 / n_qa(step)`: `compute_lm_cross_entropy` returns 0 on samples without targets (`stage2_model.py`:647-650), and the cross-check confirmed the normalisation.

| | steps 1–100 | 201–300 | 451–550 | 701–800 | 901–1000 | QA-weighted mean over the phase |
|---|---:|---:|---:|---:|---:|---:|
| Stage 2 / B1′ phase 1 (ratio) | 0.63 | 1.06 | 1.07 | 1.17 | **1.33** | 0.316 vs 0.324 |
| Stage 3 / B1′ phase 2 (ratio) | 1.12 | 1.07 | 1.11 | 1.31 | **1.33** | 0.278 vs 0.239 |

- **Alignment.** After removing a 51-step running mean from both series:
  - Stage 3 correlates at r = 0.886 at lag 0 and |r| ≤ 0.05 at lags ±1 and ±2. Alignment is exact.
  - Stage 2 correlates at r = 0.42 at lag 0. Its match is looser, but its window means still compare the same row pool.
- **Reading.**
  - v1.2b learns faster early in Stage 2.
  - It is worse from mid-Stage 2 on.
  - It ends both stages about 1.33× higher.
- **Confound.** Part of the end gap can be mechanical, because masked samples should have higher loss (T11). The logs cannot separate that from slower learning.

**Answer habits** (ρ = Spearman with average ranks for ties):

| family | ρ v1.2b / B1′ / B0 | median signed log error v1.2b / B1′ | mode share v1.2b / B1′ |
|---|---|---|---|
| absolute distance | 0.498 / 0.621 / 0.481 | −0.139 / −0.145 | 7.9% / 3.1% |
| counting | 0.420 / 0.439 / 0.338 | 0 / 0 | "2": 55.8% / 45.2% |
| object size | 0.850 / 0.846 / 0.834 | +0.014 / +0.023 | 4.8% / 2.7% |
| room size | 0.439 / 0.529 / 0.873 | −0.525 / −0.244 | 4.1% / 3.1% |

- **Room size.** None of the 15 task families of the 7,289 training rows asks about room size.
  - Quantiles of the answers, p10 / p25 / p50 / p75 / p90 in m²:
    - v1.2b 2.9 / 4.2 / 10.1 / 13.5 / 26.5;
    - B1′ 3.1 / 6.7 / 12.6 / 18.6 / 57.3;
    - B0 10.0 / 12.0 / 14.0 / 24.0 / 32.0;
    - gold 6.6 / 12.7 / 19.2 / 28.8 / 57.6.
  - v1.1 (same recipe, older rows) shows the same pattern: median 10.4, ρ 0.46.
- **MCQ families.** Neither arm has a letter habit; both stay near the gold marginals.
  - **Flipped items.** On items B1′ alone gets right, B0 is right 37% of the time. On items v1.2b alone gets right, it is right 40%. The losses are not concentrated on items the backbone already knew.
  - **Agreement.** v1.2b and B1′ give the same parsed answer on 47.7% of items. Each agrees with B0 on 34.2%.
- **Older lineage** (`logs/r0dev_refs_readout/s2parent_5529a5a3`, re-scored with 0 mismatches): the old Stage-2 parent scored 42.64 / 44.39 (room size 33.37), and v1.1 then added +0.56 / +0.32. The rows differ from v1.2b's, so this is an analogy, not this lineage's evidence.

**Weight space.** The F1 job, submitted by the other lane, finished at 04:30 ET. Its report is `logs/qa_eval_pack/lm_delta_report.md`.
- **Inputs.** All pinned inputs were verified: v1.2b `c0cb4050`, B1′ `1aaaf5c3`, Stage-2 parent `4311adb4`. 427 of 427 LM tensors were mapped.
- **Definitions.** Δv = v1.2b LM − B0, Δc = B1′ LM − B0, Δs2 = Stage-2 parent LM − B0.
- **Band rows.** The report's band rows are off by one. The table below regroups its exact per-layer rows by stored index, where 24–31 are the layers that only the QA loss reaches in both runs.

| LM part | cos(Δv, Δc) | ‖Δv‖/‖Δc‖ | cos(Δs2, Δv) | cos(Δs2, Δc) |
|---|---|---|---|---|
| all LM | 0.197 | 0.91 | 0.757 | 0.173 |
| stored layers 0–23 (geometry losses also reach) | 0.12–0.18 per layer | 0.86–0.99 | 0.74–0.77 | 0.10–0.16 |
| stored layers 24–31 (QA loss only, both runs) | 0.22, 0.22, 0.23, 0.27, 0.26, 0.28, 0.34, 0.46 | 0.84–0.90 | 0.74–0.80 | 0.22–0.41 |
| embedding table (the grounder reads it directly) | 0.14 | 1.69 | 0.74 | 0.14 |
| `lm_head` | **0.94** | 0.68 | 0.99 | 0.91 |

- The two runs moved their LMs by similar amounts (Δv is 0.91× Δc) but in **mostly different directions** (cos 0.20). The exception is the output head (0.94), which both shaped the same way.
- **Stage 2 set most of v1.2b's LM change.** ‖Δs2‖ is 0.70× ‖Δv‖ and points mostly the same way (cos 0.76); its projection onto Δv is 0.53 of ‖Δv‖. Stage 3 turned the LM slightly toward the control: its cosine with Δc rose from 0.17 to 0.20.
- **Alignment and geometry.** Alignment with the control is lowest where geometry losses reach the LM (layers 0–23 and the embeddings). It rises from stored layer 24 onward, and the embeddings moved 1.7× as much in v1.2b.
- This **fits** the loss-share hypothesis (rank 1, T5) but **does not prove it**:
  - **Depth.** Alignment also rises with depth inside layers 0–23 (0.12 → 0.18), so depth confounds the band contrast.
  - **Rounding.** The control's export is BF16. Its updates (relative 3.6e-3) are about one BF16 ulp, so Δc carries rounding noise, and its magnitude ratios and norm rows are unreliable. The norm weights show ‖Δv‖/‖Δc‖ ≈ 2 and cos ≈ 0.06; the final norm's Δc is exactly 0.
  - **No calibration.** It is unknown what cosine two QA-only runs reach. Calibration: cos(B1′ − B0, B1′-hi − B0) once B1′-hi exports, using the same tool in a new job.
- **Merges.** `interp:0.5` (`037070de…`) changed 427 of 427 tensors. `add:0.5` (`03005f92…`) changed 391 of 427: Δc = 0 on 36 tensors.

## 3. Causes
| rank | cause | for | against | cheapest separating test |
|---|---|---|---|---|
| 1 | **(a) + (b): the shared objective acting in both stages** (T5, T6, T11) | the CE gap opens mid-Stage 2 and widens in Stage 3; more prior reliance; stronger room-size underestimation; old-lineage analogy. In weight space, the Stage-2 parent's LM change is already 0.70× v1.2b's by norm (cos 0.76), and alignment with the control is lowest where geometry losses reach the LM (stored layers 0–23 and the embeddings: cos 0.12–0.18) and higher in the QA-only layers 24–31 (0.22–0.46) | the logs cannot split masking from loss share and clipping, and the sign of each is unmeasured; one seed per arm | F2 at 2e-6, mask only, judged by completed paired QA, separates masking from the rest. F2b (below) isolates the loss share |
| 2 | **(c): the layout or bundle execution path** (T12, E7) | it acts in both stages and at inference, so it can explain both the CE gap and the score gap. v1.1 shares the room-size pattern | v1.1 beat B1′ on direction medium/hard (+3.1 / +2.1) in the same layout; v1.2b's QA CE fell faster than B1′'s in the first 100 Stage-2 steps (0.61 vs 0.97) | **F0, the same-weight parity bundle** (built): B1′'s LM in the B0 shell with fusion gate, slot gates and vision-LoRA B at 0, on the bundle path, against B1′ native (52.83 / 52.60) |
| 3 | where in the stages | rank 1 | the v1.2b Stage-2 parent and B1′'s phase-1 checkpoint are both unread | R0-dev of the parent `4311adb4` (submitted by the other lane), plus B1′'s phase-1 state (`model_fp32.safetensors` needs an HF export first, not built). Compare how the gap between arms changes through Stage 3 |
| 4 | training-run variance (added) | 2,000-step fine-tunes can move 1–2 points | the systematic CE gap on identical samples | a second paired seed (4-GPU; not now) |
| 5 | an under-tuned LR (added) | B1′-hi (1e-5) is read by another lane | B1′-hi's training CE runs **above** B1′'s at matched logged steps (1.12–1.27× in phase 1 after step 200, 1.13–1.23× in phase 2 to step 300) | the B1′-hi R0-dev reading |
| — | (d) evaluation scoring | — | §1 E5/E6: the measured quirk is worth 0.05 | ruled out. The execution path itself is in rank 2 |

## 4. Fixes (criteria fixed now, before any test)
**Rules that apply to every fix.**
- **Gate.** The gate is R1-dev (declared at 04:05 ET, §6). R0-dev only chooses among fixes.
- **"Costs no QA"** requires that the room-clustered paired 95% **lower** bound of (candidate − chosen B1′) on R1-dev exceed −1.0. A point estimate is not enough.
- **"Geometry is used"** requires two things:
  - a slot-shuffle drop of at least 1.0 pp with its interval excluding 0 (T4(iv)'s own bar, ≥ −0.28 pp, passes a checkpoint that ignores its slots);
  - a **wrong-scene geometry intervention** that keeps the prompt and the feature scale and costs QA. This needs an evaluator mode and is not built.
- **Action claims.** "Action" needs its own action result; the bundle records `vla: false`.

| rank | fix | evidence | cost and queue | cheapest kill test | success criterion | claim it can support |
|---|---|---|---|---|---|---|
| F0 | **parity bundle** (diagnostic): B1′'s LM in the B0 shell, geometry into the LM off | tests rank 2 on fixed weights | CPU job (`preempt`; its test-only start estimate is far out) plus one R0-dev evaluation (about 0.7 GPU-h) | — | within 1.0 macro of 52.60 means the layout and execution path are transparent for B1′'s weights; 3 or more below means they cost QA in themselves, (c) rises and F1 is expected to fail | none (diagnostic) |
| F1 | **LM merge, no training**: `interp:0.5` = θv + 0.5(θc − θv); `add:0.5` = θv + 0.5(θc − θ0). Add the full transplant endpoint `interp:1.0` with `DM_SPECS="interp:0.5 add:0.5 interp:1.0"` at submit time; no script edit is needed | short fine-tunes of the same B0 on the same rows are likely to interpolate smoothly | merge job: CPU, about 1–2 h. Per merged bundle: R0-dev about 0.7, geometry gate 0.15 and slot gate 0.65 GPU-h | `interp:0.5` R0-dev macro < 50.53 (v1.2b + 1.0) → kill | R0-dev ≥ 51.60, T3 and T4 passing, the two geometry-use tests above; then R1-dev non-inferiority | at best "adding geometry costs no QA against the matched control", **disclosing that the LM averages two trained checkpoints**. A reviewer's "control plus dead weight" stands unless the geometry-use tests pass |
| F2 | **visual-prefix masking off in Stage 3** (v1.2c) from the same parent; everything else as v1.2b (same seed, schedule and rows) | the CE gap widened inside Stage 3; masking removes direct image evidence from a quarter of the samples. Expected recovery is **partial**: it leaves Stage-2 effects alone, and the old lineage's Stage 3 added +0.3 | 4-GPU `advanced`: 4.9 h measured (6 h limit) = 20 GPU-h, plus 1.5 GPU-h of gates on 1-GPU | **cost rule only**: at steps 451–550, QA CE / B1′ phase 2 ≥ 1.08 (v1.2b: 1.11) → stop and return the slot. This is not a cause test, because removing the mask changes which inputs the measured CE includes | R0-dev ≥ chosen B1′ − 1.0 on completed paired QA, T3 and T4 passing, the geometry-use tests; then R1-dev non-inferiority | "adding geometry costs no QA against the matched control", with a trained-in recipe. **Run 2e-6 first** (one factor against v1.2b). Testing 1e-5 needs a mask-on 1e-5 arm as well |
| F2b | F2 plus **geometry losses detached from the LM**: a stop-gradient where the L8 grounder, its `slot_text_embeds` input and the L16/L24 taps read the LM. Slots and heads still train, and QA still trains the slot path | isolates the loss share (T5) from masking | as F2, plus a code flag, a unit test that every protected LM parameter gets zero auxiliary gradient, and a new code tar (not built) | as F2 | as F2 | as F2 |
| F3 | longer or higher-LR Stage 3 (deprioritised) | B1′-hi shows no better fit at 1e-5; a longer Stage 3 means more QA rows than B1′ saw | about 5–10 h on the 4-GPU slot | — | — | none that survives "more QA rows" unless B1′ is extended in step |
| F4 | **Stage 2 that protects QA**, then F2's Stage 3. Options: mask off; F2b's detachment; a lower LR for the geometry share only; matched QA replay; or LM LoRA for the geometry path | the CE gap opens in Stage 2 | about 5.7 + 4.9 h on the 4-GPU slot = 42 GPU-h, plus code, tests and a smoke run | Stage-2 QA CE / B1′ phase 1 ≤ 1.0 at steps 451–550 | as F2, with room size ≥ B1′ | "costs no QA". With R1-dev and benchmark WINs plus the geometry-use tests, "geometry improves QA" becomes testable |
| diag | Stage 3 from the B0 shell | Stage 2's cost | 4-GPU, about 5 h | — | — | none (geometry untrained) |

**What "geometry improves QA" would need:**
- a WIN against both B0 and the chosen B1′ on R1-dev and on the benchmarks;
- the two geometry-use tests passing;
- gains on the families where geometry should help.

None of the current evidence points that way.

## 5. Built (nothing submitted by this lane)
**F0, the parity bundle** (`stage/diag_v12b_b1p/transplant/`):
- **Files.**
  - Tool: `transplant_lm.py` (`48c22e74…`).
  - Job: `transplant_job_submit.sh` (`fa30edf0…`; `preempt`, CPU, 3 h).
  - Payload: `transplant_payload.sh`.
  - The job writes `gs://…/spatial_v2/diag_v12b_b1p_transplant_b1pshell/consolidated_bundle/`.
- **What the tool does.**
  - Sets every LM tensor to B1′'s and sets `slot_cross_attns.{16,24}.slot_gate` to 0, so injection is exactly 0 (`native_slots.py`:745-806).
  - Checks that `frontend.fusion_gate` and every vision `lora_b` are 0. If one is not, it forces it to 0 and records that.
  - Copies the header byte for byte.
- **Self-test.** `selftest_transplant.py` printed **TRANSPLANT_SELFTEST PASS**, and the evaluator's `verify_sealed_bundle` accepts the output.
- **Dry run.** **DRYRUN_CHECK PASS diag_lmtx** (`transplant_job_dry.out`).
- **After the job:** `bash stage/diag_v12b_b1p/evals/make_r0dev_diag.sh gs://cmu-gpucloud-jjyeung/spatial_v2/diag_v12b_b1p_transplant_b1pshell/consolidated_bundle <sha> diag_b1pshell`.

**F1 job** (`stage/diag_v12b_b1p/merge/`; tool `merge_lm.py` `5ac3ab70…`, `merge_job_submit.sh`, payload; MERGE_SELFTEST PASS; DRYRUN_CHECK PASS). Since 04:10 the job is **owned and submitted by lane `qa_eval_pack_advanced`**. It ran as `179085` and finished at 04:30 ET:
- every input hash matched its pin;
- 427 of 427 LM tensors were mapped;
- `interp_05` `037070de…` and `add_05` `03005f92…` were uploaded;
- the report was copied to `logs/qa_eval_pack/lm_delta_report.{md,json}`. Known limits, recorded here because that lane copies the scripts and they are not to be edited:
- **Band rows off by one.** The report's band rows use cutoffs 8/16/24 on stored layer indices. The grounder and taps read after stored indices 7/15/23, so the layers reached only by the QA loss are stored 24–31. **Read the per-layer rows**, which are exact.
- **Precision mismatch.** Δc comes from B1′'s BF16 export and Δv from the FP32 bundle. Rounding noise lowers cos(Δv, Δc) a little in every layer. Use the report descriptively.
- **What `add` vs `interp` can show.** `add:0.5 − interp:0.5 = 0.5·Δv`, which contains both stages' changes. It cannot identify a stage.
- **Stale field.** Each merged `manifest.json` keeps the source run's `live_state_sha256`. Read it as source provenance, not as the merged state.
- **Unverified inputs and uploads.** B0 shard identities are not hashed (the revision path is pinned), and uploads are checked by size. The R0-dev evaluation cold-loads each merged bundle and checks its weights hash and GDN tensors, which serves as the forward and decode check.

**F2** (`stage/diag_v12b_b1p/s3_v12c/`):
- `submit_s3_v12c_nomask_{lr2e6,lr1e5}.sh`, produced by `make_s3_v12c.sh` (source pinned `6b4cf809…`).
- `dry_s3_v12c.sh` printed **SELFCHECK_PASS** for both:
  - the payload is byte-identical to v1.2b's job 178221;
  - the sbatch line is identical except the job name;
  - the environment is as intended, the output prefix is empty and no new job appeared.

**Evaluation scripts** (`stage/diag_v12b_b1p/evals/`):
- `r0dev_diag_s2v12lm_4311adb4_*` and `r0dev_diag_shellb0_75a3ed66_*`, each with DRYRUN_CHECK PASS.
- The generator `make_r0dev_diag.sh` builds the same pair for any new bundle.

**Analysis** (`stage/diag_v12b_b1p/{rescore_first_answer.py, paired_analysis.py}`):
- Outputs: `logs/diag_v12b_b1p/{paired_analysis_v2.md, train_fit.md, r1dev_sizing.md}`.
- The per-item files `stage/diag_v12b_b1p/{paired_items*.jsonl, first_answer_items*.jsonl}` come from R0-dev ground truth and are for diagnosis only.

## 6. R1-dev: what this diagnosis needs, and what was declared
**Needs** (`logs/diag_v12b_b1p/r1dev_sizing.md`):
- **Precision.** The paired macro SE of v1.2b − B1′ on R0-dev is 1.04 points (half-width 2.03). A 95% half-width of about 1.0 (SE 0.5) needs about 9,300 independent items at R0-dev's mix, or about 7,800 with allocation proportional to each family's SD (about 740 for room size).
- **Room size measured on its own.** A one-point SE for room size needs about 1,400 items. Each room has one gold area, so the number of rooms sets its resolution.
- **Non-inferiority.** The claim needs a power calculation for its lower bound, not a half-width.
- **Disjointness.** R1-dev must be disjoint from all training streams, R0-dev, dev_twins and the six benchmarks.

**Declared** (`/data2/jjyeung/agent_project_data/distill_design/R1DEV_DECLARATION_20261202.md`, 04:05 ET, manifest `1f2e8459…`):
- 10,446 items on 58 ScanNet++ rooms: median 194 and mean 180.1 items per room.
- Generated by r0gen-v2 unchanged, with R0-dev's categories, wording, layout and evaluator.
- 0 overlap hits.
- Projected item-level paired half-width 1.30–1.48.

**Against the needs:**
- Disjointness and families meet them.
- It resolves a 3-point deficit clearly. It is near, not under, the 1.0 margin at item level, and room-level uncertainty is larger.
- Room size can have at most 58 independent golds, against R0-dev's 98.
- R1-dev shifts counting toward "multiple" (56% vs 25%) and relative distance toward "farthest" (46% vs 33%).
- Read it with room-clustered paired intervals.

## 7. Risks
- **F1.** The merged LM is part control, and the merge may break how layers ≤ 24 couple with the taps and slots; T4(iii)/(iv) catch the latter. F0 tells in advance whether B1′'s LM works in this layout at all.
- **F2.**
  - Recovery is likely partial.
  - Turning the mask off may lower slot reliance, because masking is what forces the LM to use the slots.
  - At 1e-5 it changes two factors at once.
- **Clustering.** R0-dev's per-family intervals are marginal, and R1-dev clusters items in 58 rooms.
- **Seeds.** There is one training seed per arm.
- **R0-dev use.** R0-dev has now been opened per item by three diagnoses. All numbers here are diagnostic.

## 8. Decisive next tests, and what each pending reading changes (thresholds fixed now)
**Ruling.** Lane `qa_eval_pack_advanced` ran the F1 job (`179085`, done 04:30 ET). It owns four R0-dev evaluations on `advanced`: the Stage-2 parent `179092`, the B0 shell `179093` (both released at 04:16 ET), `interp:0.5` and `add:0.5`. That lane writes `EVAL_RESULT` lines to `logs/qa_eval_pack/status.txt`; the orchestrator expected readings about 08:30 ET. F0's job and its evaluation are additional, and this lane has not submitted them.

| reading | result | meaning |
|---|---|---|
| **F0 parity bundle** (the most informative) | within 1.0 of 52.60 | (c) is excluded for fixed weights, so the deficit comes from training (rank 1) |
| F0 | ≥ 3 below | the layout or execution path costs QA in itself: (c) rises, F1 should fail, and the Stage-3 fixes cannot be expected to close the gap alone |
| Stage-2 parent `4311adb4` | within 1.0 of v1.2b (49.53) | Stage 3 adds nothing in this lineage, as in the old one: F4 rises and F2's expected recovery shrinks |
| Stage-2 parent | ≥ 2 below v1.2b | Stage 3 does real work, and F2 is the lever |
| B0 shell | mostly unparsed (likely) | uninformative. It is not like with like, because B0 was never read under strip / no-format |
| `interp:0.5` | ≥ 51.60 with gates passing | F1 passes its R0-dev step; the claim conditions in §4 still apply |
| `interp:0.5` | < 50.53 | kill F1 |
| `add:0.5` vs `interp:0.5` | `interp` wins | halving v1.2b's own LM change helps |
| `add:0.5` vs `interp:0.5` | `add` wins | the QA direction was under-fit |
| weight-delta per-layer rows (stored 0–23 vs 24–31) | **arrived 04:30** (§2) | cos(Δv, Δc) is 0.12–0.18 where geometry reaches and 0.22–0.46 above. This fits rank 1, but depth and BF16 rounding confound it. It needs a QA-only calibration cosine (B1′ vs B1′-hi) before it can count as evidence |

F2 alone separates masking from everything else. It does not separate the loss share, Stage-2 drift or the layout. F0 and F2b do.

## 9. Cross-check (Codex `gpt-6.2-astra`, high effort, read-only, lane `spatial_v2_v11/diag_b1p_codex`; `stage/diag_v12b_b1p/codex_read/final_v1.md`)
**Verdict: ISSUES (11). Its main objection:** "the evidence does not establish which stage or mechanism caused that loss", and the strongest alternative, the layout or bundle execution path, was not excluded.

**Confirmed by Codex:**
- the −3.07 (plus a scene-clustered interval of [−5.35, −0.88]);
- the CE normalisation and the replay-schedule alignment;
- the core training match;
- every family number, the first-answer re-score and the room quantiles;
- the merge arithmetic.

**Fixed after the read** (all 11 issues accepted; none rejected):
1. Added F0, a same-weight parity bundle (built and dry-run). The cause is now labelled a hypothesis, with (c) as the strongest unexcluded alternative.
2. "Blind" became **visual-prefix masking**. The grounder and slots still carry image information, and the sign and size are unmeasured. The 2.3× figure was removed.
3. The clipping and loss-share claims were corrected: the clip factor varies by step, with p10–p90 as above. Loss-value share is not gradient share, and the signs are unmeasured.
4. The F2 kill test is now a cost rule only, judged on completed paired QA, with 2e-6 first and a mask-on arm needed for 1e-5. The Stage-2 fit claim now says "faster early, worse late".
5. Success criteria now require:
   - non-inferiority on R1-dev;
   - one slot threshold;
   - a wrong-scene geometry intervention;
   - disclosure that F1 averages two checkpoints;
   - the `interp:1.0` endpoint.
   "Action" was dropped from the claim.
6. The off-by-one bands, BF16 rounding, `add`/`interp` attribution and F2b's full gradient routes are now documented (§5).
7. The full-input differences were added: the DA3 stream, first-payload extraction, GDN loading and protocol sensitivity. E7's sign is now "unknown".
8. Per-stage training details were added: QA per step, padding, LoRA LR groups, SF2 → aux-slot.
9. Merge provenance limits are documented. The owned scripts were not edited, per the ruling, and the new transplant tool records `source_live_state_sha256`.
10. Spearman now uses average ranks (counting 0.420 / 0.439). The table lists five more negative families, and it now says "no resolved gain".
11. R1-dev per room is now a mean of 180.1 and a median of 194, with clustered intervals and a non-inferiority power calculation.

## Status
- Second version 2026-12-02 about 04:35 ET.
- The F1 job ran as `179085` (submitted by `qa_eval_pack_advanced`; `DIAGMERGE_DONE ok=True` at 04:30 ET). Its weight-delta report is in §2.
- Its four R0-dev evaluations are queued on `advanced`. Their release state is in `logs/qa_eval_pack/status.txt`.
- The status file `logs/diag_v12b_b1p/status.txt` holds STARTED, FAIRNESS, CAUSE, FIX_BUILT, SLOT_REQUEST, revised CAUSE and FIX_BUILT, and DONE.
- No job was submitted by this lane.
