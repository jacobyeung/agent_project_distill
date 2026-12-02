# Design record F5: does the Spatial-V2 input layout cost two points, which part, and can it be removed? (lane `spatial_v2_v11/f5_native_layout`)

Lane on trinity-2-18, 2026-12-02, from 07:22 ET. Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`.
Status file: `logs/f5_layout/status.txt`. Code line numbers refer to the sealed R0-dev evaluation tree (`stage/f5_layout/code_base/spatial_v2/`, tar `b78cf62f`) and to transformers 5.3.0 (`/scratch/jjyeung/pydeps_f5/tf530b/transformers/models/qwen3_5/modeling_qwen3_5.py`).
Constraints kept: no Git, no deletion, no training job, no 4-GPU job, nothing on `general`, no R1-dev reading, no benchmark data, nothing from `stage/diag_v12b/`, no job touched that is not this lane's.

## Question
F0 put B1′'s language-model weights into the untrained Spatial-V2 shell and read them through the bundle path with the fusion gate, both slot gates and the vision-LoRA B at 0: 49.98 micro / 50.60 macro against 52.83 / 52.60 for the same weights read natively, paired −2.00 macro [−3.82, −0.17] (scene-clustered [−3.98, −0.09]). What differs between the two paths, which difference costs the points, can a Spatial-V2 checkpoint use the native layout with its geometry on, and what would a retrain cost?

## Answer (readings r1–r5 in §4; outcome in §10)
1. **The untrained shell's reading is a format failure, not a layout measurement.** It scores 11.73 micro / 12.01 macro: 1,282 of 2,169 answers are unparsed and 1,748 hit the 32-token cap. B0 native scores 44.08 / 44.39 (paired −32.38 [−34.46, −30.33]). The two were not read under the same prompt and decoding:
   - the shell: trained prompt on the bundle path (no format instruction, no `<answer>` prefill, EOS stop);
   - B0: the secondary protocol (format instruction, `<answer>` prefill, stop at `</answer>`).
   B0's weights never learned the trained answer format. The bundle path cannot prefill. No like-for-like reading of untrained weights exists; the like-for-like same-weight layout reading is F0. The read-out itself had failed on an overflow in its exact McNemar test (§1).
2. **With the gates and the LoRA at zero, three things differ between the paths:** the visual layout, the GatedDeltaNet numerics and the decode rule (§2). The fusion gate, slot gates and vision-LoRA B make their modules add exactly zero. Pixels, vision-tower call, prompt ids, template, masks and greedy bf16 decoding are identical.
   - Two layout elements can plausibly cost two points: where the visual tokens sit and how they are delimited (placement + markers), and their positions (M-RoPE).
   - The numerics differ in a direction that should favour the bundle: B1′ was trained with FP32 GatedDeltaNet parameters and the `solve_triangular` solver. The bundle keeps both; the native load rounds 48 FP32 tensors to bf16.
   - The decode rule was measured at −0.05 / −0.07 on native outputs only.
3. **Evaluator switches toggle each layout element on the same weights; they are built and verified** (code tar `05b3cfd1…`, UNIT_CHECK 40/40; the hardened v3 tree passes 43/43):
   - every switch off: the path is byte-identical to today's;
   - every switch on: the token sequence and the positions equal the native processor's, token for token and position for position;
   - on a tiny model, the logits equal the HF native forward.
4. **A Spatial-V2 checkpoint can be read on the native layout with its geometry on, without retraining.**
   - The fusion adds a per-token delta wherever the token sits.
   - The slot cross-attention reads every position.
   - The L8 grounder now gathers the prompt tokens by index.
   Readings r4 (v1.2b) and r5 (the half-way merge) measure whether this helps. Their language models were fine-tuned on the bundle layout, so a loss there would not rule out native-layout training.
5. **The retraining recipe is built** (§6): Stage 3 only on the native layout from v1.2b's own Stage-2 parent (N3, about 20 GPU-hours), or Stage 2 and Stage 3 both native (N2→N3, about 43 GPU-hours). Lane `qa_native_retrain` chose N2→N3 and queues it (`reports/design_qa_native_retrain.md`).
6. **The layout costs the points, and the switched reader is exact** (§4 results). B1′'s own weights read with every switch on score 52.79, equivalent to their native reading (+0.19 [−0.17, +0.57]), so the full layout cost is r1 − F0 = +2.19 [+0.33, +4.02]. Placement and markers carry most of it (main effect +1.55 [+0.03, +3.07]; scene-clustered [−0.02, +3.23]); native M-RoPE adds +0.64 [−0.34, +1.60]; they do not interact (+0.05).
7. **The fix works without retraining for QA, not for geometry use.** v1.2b read natively (r4) scores 51.97 (+2.44 [+0.80, +4.08] over its raw reading; −0.63 [−2.52, +1.24] against B1′) and the half-way merge (r5) 53.46 (+0.86 [−0.46, +2.21] against B1′); both pass the 51.60 screen. Read natively, v1.2b's slot-shuffle drop is 1.06 [−0.19, +2.30] and another room's geometry costs 0.64 [−1.61, +0.30]; the merge's slot drop is −0.35. Neither shows that the answers use the geometry, which is the Q4 path's next step.

## 1. Shell read-out (question 1)
- **Why it failed.** `stage/b1prime/readout_b1p_r0dev.py:77` computes the exact two-sided McNemar p as `sum(comb(m, i)) / 2.0 ** m`. `2.0 ** 1025` overflows a float, so the test fails once 1,024 or more pairs are discordant; against v1.2b the shell has 952 + 73 = 1,025. The predictions, row set (2,169 unique qids equal to v1.2b's), bundle hash and zero-tool checks were all fine.
- **Fix.** `stage/f5_layout/readout_b1p_r0dev_fixed.py` changes one line to exact integer division (`int / int` is correctly rounded; diff in `readout_b1p_r0dev_fixed.diff`). It reproduces the old p-values exactly for m < 1024. Tables: `logs/f5_layout/shell_readout/`.
- **Reading.**
  - b0shell scores 11.73 / 12.01.
  - Paired vs B0 native: −32.38 [−34.46, −30.33] (McNemar 57 / 787); on the 886 items both parsed, −16.71 [−20.49, −13.01].
  - vs v1.2b: −37.52; vs B1′ primary: −40.59.
- **What the outputs show.**
  - 2,080 of 2,169 open with a self-generated empty `<think></think>` and continue in prose ("Based on your image, I can confirm that there is 1 window").
  - None contains an `<answer>` tag.
  - Several refer to "the image" in the singular, consistent with 16 views arriving without boundaries. The format failure dominates, and this reading cannot separate the two.
- **Protocol match.** Not like with like. B0 under the trained prompt on the HF path was never read, and the bundle path has no prefill. The like-for-like same-weight reading of the layout is F0 (B1′ weights; trained prompt on both paths; 32 tokens).

## 2. What differs between the native path and the bundle path for the same LM weights (question 2)
- **Bundle path:** `ZeroToolAdapter` (`eval_7bench_qa.py:738-832`) → `stage3_data.build_zero_tool_eval_inputs` (`:1338-1432`) → `SpatialV2Stage2Model.generate_zero_tool` (`stage2_model.py:4417-4597`) → `forward` (`:2797-3375`).
- **Native path:** `HFBaselineAdapter` (`eval_7bench_qa.py:991-1160`) with `ImageOnlyVLProcessor` (`:1175-1222`) → `Qwen3_5ForConditionalGeneration.generate` (transformers 5.3.0).

| # | element | bundle path (F0) | native path (B1′ read natively) | in F0 | could it cost ~2 macro? |
|---|---|---|---|---|---|
| D1 | views, pixels | `select_zero_tool_eval_views`; 16 views; PIL bilinear 320×320; mean and std 0.5 | same views and resize; `Qwen2VLImageProcessor` from B0's `preprocessor_config.json` (`27225450…`), kept at 320 px | identical (unit check B1: max diff 0) | no |
| D2 | visual tokens | `extract_qwen_vision_features` (`qwen_vision_features.py:190-277`): each view repeated on the temporal patch axis, HF patch order, one `visual(x, grid_thw)` call, 2×2 merge → 100 tokens per view | `get_image_features`, the same call (`modeling_qwen3_5.py:1606-1626`) | identical (vision LoRA B = 0 → exact identity, `qwen_vision_features.py:96-99`); both bf16, so the cast directions (HF casts image features to the text dtype, the bundle the reverse) are no-ops | no |
| D3 | geometry into the visual tokens | `vis_fused = vis_base + tanh(fusion_gate)·W(geometry)` (`stage2_model.py:2965`, `:790`) | none | fusion gate 0 → exactly 0 | no (F0); yes for v1.2b |
| D4 | **placement** | the 1,600 visual embeddings precede the whole ChatML text, i.e. before `<|im_start|>user\n` (`stage2_model.py:2980`) | right after `<|im_start|>user\n` (the template renders `[image]×16 + text`) | differs | **yes**: the input of all 32 layers changes, including the 24 GatedDeltaNet layers that see order but no positions |
| D5 | **vision markers** | none | `<|vision_start|>` … `<|vision_end|>` around each view (32 tokens) | differs | **yes**: per-view boundaries vanish. F0 loses most on appearance order (−6.50) and counting (−6.49), the families that need per-view identity |
| D6 | **positions (M-RoPE)** | `pos = arange(1600 + T)` on h and w; t = pos + anchor id (0–31) for visual tokens, + max anchor id for text (`stage2_model.py:3042-3071`). First prompt token at 1,603; decode at index (+ max id on t) | `get_rope_index` (`modeling_qwen3_5.py:1483-1585`): text advances by 1; a view takes t = cur, h = cur + row, w = cur + col on its 10×10 grid and advances cur by 10. First prompt token at 195; decode at index + `rope_delta` (−1,440 here) | differs | **yes**: acts on the 8 full-attention layers (64 of 256 head dims rotary). They see no 2-D grid, text–image distances about 8× longer, and a temporal offset scheme that neither pretraining nor B1′ used. Fits the distance losses (abs −5.59, rel −4.30) |
| D7 | prompt text | `render_zero_tool_user_prefix` (`stage3_data.py:588-598`): template, trailing think stub stripped | `render_chat(strip)` (`eval_7bench_qa.py:1052-1074`): same template, same strip | identical ids (unit check B1: native ids minus vision and markers = bundle ids) | no |
| D8 | tokenizer | bundle `tokenizer/` (re-saved; adds audio/TTS special tokens) | B0 snapshot: same template `a4aee8af`, vocab and merges (diagnosis E9); files not byte-identical | identical for these prompts | no |
| D9 | masks, kernel, cache | all-ones causal mask; linear-attention mask None; SDPA. The fresh cache is passed to the layers, not to prefill mask construction | same masks, SDPA; the cache goes to both | equivalent for an all-valid batch of one | no |
| D10 | L8 grounder, taps, slots | the grounder reads L8 states (no write-back); taps capture only; slot cross-attention adds `tanh(slot_gate)·delta` at L16/L24 (`native_slots.py:798-829`) | none | slot gates 0 → exactly 0; grounder and taps read only | no (F0); yes for v1.2b |
| D11 | GatedDeltaNet numerics | B1′'s export carries B0's per-tensor dtypes: 712 bf16 + 48 FP32 (`receipt_b1prime_build.md` item 6). The transplant casts each tensor to the shell's dtype, so the 48 FP32 values stay FP32 and `norm.weight` is a bf16 value held in FP32. `solve_triangular` chunk solver (`fast_deltanet.py`) | `from_pretrained(dtype=bf16)` rounds all 760 tensors to bf16 (5.3 has no `_keep_in_fp32_modules` for Qwen3.5); transformers' torch chunk rule (fla absent). Both solvers compute in FP32, with different operations | differs; the bundle matches B1′'s training numerics (FP32 GatedDeltaNet, `solve_triangular`) and the native load does not | unlikely to favour the native path; unmeasured |
| D12 | rotary frequencies | inv_freq recomputed in exact FP32 (`stage2_model.py:2225-2249`) | inv_freq computed in float at init (`modeling_qwen3_5.py:189-245`); phases computed in FP32 | probably identical; not measured on the 9B artifacts | no |
| D13 | decode, extraction | greedy; stops at `<|im_end|>`; first `<answer>` payload, unclosed included (`stage2_model.py:4548-4582`) | greedy; no `generation_config`, so runs to 32 tokens; last closed `<answer>` | differs | −0.05 / −0.07 when B1′'s native outputs are rescored on the first answer; not a token-level replay |
| D14 | precision | bf16 weights and activations except D11/D12 | bf16 | — | — |

**Ranking for the two points (F0, LM weights fixed):**
1. Placement + markers (D4, D5).
2. Positions (D6).
3. Everything else: GatedDeltaNet numerics (D11, which favours the bundle), rotary frequencies (D12) and the decode rule (D13), measured at about 0. The rest is identical or exactly zero in F0.

Whether D4/D5 or D6 dominates cannot be read from the code. D4/D5 act on all 32 layers; D6 acts on the rotary quarter of 8 layers, but those are the layers that retrieve across the sequence. The 2×2 readings decide. Reading r1 measures the net path residual of D11–D13.

## 3. The switches (question 3)
- **Code.**
  - Staged tree `stage/f5_layout/code/`, diff `stage/f5_layout/switch_v1.diff`.
  - Tar `gs://cmu-gpucloud-jjyeung/spatial_v2/f5_layout_20261202/code/spatial_v2_code_s3_v11_r0dev_f5layout.tar.zst`, sha256 `05b3cfd1fd970cc900d6ef64fc34d7a2388e6f839c6c29fd946f0db5c0e24ff8`, built member by member from the sealed r0dev tar by `stage/f5_layout/build_tar_f5.py`.
  - `layout_switch.py` (new): `build_layout_ids` returns the full token sequence with `<|image_pad|>` at each visual slot, plus `vis_index` and `text_index`. `layout_positions` applies the bundle rule or Qwen3.5's `get_rope_index` rule, with per-row decode deltas.
  - `eval_7bench_qa.py`: `--bundle-vis-placement {prefix,user_turn}`, `--bundle-vis-markers {off,on}` and `--bundle-mrope {bundle,native}`. They apply to the bundle path only (refused with `--hf-baseline-dir`) and are recorded in the shard receipt's `builder_kwargs`.
  - `stage3_data.build_zero_tool_eval_inputs` returns `bundle_layout` only when a switch is set.
  - `stage2_model.py`, with a layout:
    - the visual embeddings go to `vis_index` of the embedded full sequence, and the masks follow;
    - the M-RoPE rows come from `layout_positions`, recomputed and cross-checked;
    - the L8 grounder gathers the prompt tokens at `text_index`;
    - decode adds the per-row deltas.
    Without a layout, the code path is the original one.
  - **The mixed cells are defined extensions** (cross-check, minor 3):
    - r2 = "bundle offsets extended by token role": the header and markers get the maximum anchor offset, so t can step backwards at a view's first patch;
    - r3 = "native grid coordinates with supplied view boundaries": stock HF would merge adjacent unmarked views into one group.
- **Unit check.**
  - Script `stage/f5_layout/unit_check_layout.py`; CPU on trinity-2-18; transformers 5.3.0 + tokenizers 0.22.1 in `/scratch/jjyeung/pydeps_f5/tf530b`; the real tokenizer from the F0 bundle; B0's preprocessor config; no weights.
  - UNIT_CHECK PASS 40/40 on the staged tree (`logs/f5_layout/unit_check_run1.log`) and on the tar's extracted tree (`unit_check_run2_tar.log`).
  - **A. Switches off.** The old and new packages build identical inputs and generate identical ids, with bit-identical step logits, on the same tiny model with every geometry path live (fusion gate 0.15, slot gates 0.25). The generalized path forced with the default layout is bit-identical too.
  - **B1. All on, real scale** (16 views, 320 px):
    - full ids equal `HFBaselineAdapter.build_inputs` (trained prompt) token for token: L = 1,734 = 1,600 vision + 32 markers + 102 text;
    - `vis_index` = the native `<|image_pad|>` slots;
    - native ids minus vision and markers = bundle ids;
    - M-RoPE rows equal `get_rope_index` position for position (first prompt token 195 vs 1,603);
    - the decode delta equals `rope_deltas` (−1,440): the first cached token sits at physical index 1,734 and rotary position 294;
    - pixels identical.
  - **B2. All on, tiny model with F0's zeros.** Prefill logits equal the HF native forward (max diff 3e-7); greedy ids and every decode step's logits equal `generate`; the default layout differs (0.23).
  - **C.** All eight settings build and generate with geometry live; corrupt maps are refused.
  - **What it cannot show** (cross-check, blocking 2): B2 runs the same modules on both sides. Real-scale equality of weights, numerics and rotary phases is measured only by r1, or by the 9B forced-token comparison (§10).
- **Hardening after the cross-check** (minor 4; v3 tree, not used by the readings, which use v1). The validator now checks bounds, strictly increasing indices, uniqueness (`bincount`), the marker-slot count, one placeholder id at the visual slots, contiguous views, and padding that is trailing only. 43/43 (`logs/f5_layout/unit_check_run4_v3.log`). The v1 builder produces correct maps by construction.

## 4. Readings and criteria (fixed at 07:55 ET before any reading; amendment at 08:05 ET after the cross-check)
All readings: R0-dev, 2,169 items, trained prompt, greedy, 32 tokens, 1 shard, 1 GPU, bundle path with the f5 tar (`05b3cfd1…`). Scripts are in `stage/f5_layout/scripts/`, built by `make_f5.sh` from F0's scripts (diffs beside them); all five dry runs printed SELFCHECK_PASS.

| reading | weights | placement / markers / M-RoPE | job | role |
|---|---|---|---|---|
| F0 (exists) | B1′ in the shell, gates 0 | prefix / off / bundle | 179122 | 50.60 |
| r1 | same | user_turn / on / native | 179211 (held; the orchestrator releases it) | must match B1′ native 52.60 |
| r2 | same | user_turn / on / bundle offsets by role | driver | placement + markers alone |
| r3 | same | prefix / off / native grid with view boundaries | driver | positions alone |
| r4 | v1.2b `c0cb4050`, geometry and slots on | user_turn / on / native | driver | cheapest fix |
| r5 | merge interp 0.5 `037070de` (half B1′, half v1.2b LM), geometry on | user_turn / on / native | driver | cheapest fix |

Criteria fixed at 07:55:
- **Switch right:** r1 − B1′ native lies within ±1.0, and its interval contains 0.
- **Element costs the points:** its factorial main effect (`stage/f5_layout/factorial_f5.py`) is ≥ +1.0 with the interval above 0.
- **Cheapest fix (r4, r5):** ≥ 51.60 on R0-dev, then a native-layout slot check and one gate-v3 holdout reading.

Amendment at 08:05 (cross-check blocking 5 and 6; added, not retroactive):
- **r1 is an equivalence test.**
  - "Equivalent": the paired 95% interval of r1 − B1′ native lies wholly inside ±1.0.
  - "Different": the interval excludes 0 and |difference| ≥ 1.0.
  - Otherwise "unresolved".
  - Report the McNemar discordance and the scene-clustered interval, which `factorial_f5.py` now prints.
  - Any r1 residual is a net path residual (D11–D13 together), not a diagnosis of one of them.
- **Factorial.** Report the four simple effects and the interaction next to the main effects. A main effect can hide an interaction.
- **Q4 success path for a paper claim:**
  - R0-dev ≥ 51.60 screens;
  - then a slot-shuffle drop ≥ 1.0 pp with the interval excluding 0;
  - then a prompt- and scale-preserving **wrong-scene geometry intervention** that costs QA (evaluator mode not built);
  - then **one** frozen candidate (weights hash, evaluator tar and layout flags) on the gate-v3 holdout;
  - then wins against B0 and the chosen B1′ on the benchmarks.
  - r5's language model averages two checkpoints, and that must be disclosed.

**Results** (`logs/f5_layout/status.txt`, `LAYOUT_RESULT` 10:58–11:38 ET and `LAYOUT_FACTORIAL` 11:37 ET; tables `logs/f5_layout/readout/r1`–`r5/`; every reading 2,169 items, 0 unparsed, 0 truncated, switches recorded in the receipts' `builder_kwargs`):

| reading | placement / markers / M-RoPE | micro | macro | against | paired macro difference | McNemar |
|---|---|---:|---:|---|---|---|
| F0 (179122) | prefix / off / bundle | 49.98 | 50.60 | B1′ native | −2.00 [−3.82, −0.17] | — |
| r1 (179211) | user_turn / on / native | 52.98 | 52.79 | B1′ native; F0 | +0.19 [−0.17, +0.57]; +2.19 [+0.33, +4.02] | 20/13; 260/194 |
| r2 (179222) | user_turn / on / bundle offsets by role | 52.28 | 52.12 | B1′ native; F0 | −0.48 [−1.62, +0.67]; +1.53 [−0.25, +3.30] | 80/93; 228/182 |
| r3 (179270) | prefix / off / native grid | 50.73 | 51.21 | B1′ native; F0 | −1.39 [−3.15, +0.35]; +0.61 [−0.86, +2.07] | 182/227; 147/133 |
| r4 (179219) | v1.2b, user_turn / on / native | 51.97 | 51.97 | v1.2b raw; B1′ native | +2.44 [+0.80, +4.08]; −0.63 [−2.52, +1.24] | 177/151; 229/255 |
| r5 (179283) | merge interp 0.5, user_turn / on / native | 53.93 | 53.46 | merge raw; B1′ native | +1.79 [+0.21, +3.38]; +0.86 [−0.46, +2.21] | 199/151; 148/118 |

Factorial on B1′'s weights (98 scenes; item interval, then scene-clustered):
- main effect placement + markers: +1.55 [+0.03, +3.07], [−0.02, +3.23];
- main effect native M-RoPE: +0.64 [−0.34, +1.60], [−0.26, +1.53];
- simple effects: placement + markers +1.53 at bundle M-RoPE and +1.58 at native M-RoPE; native M-RoPE +0.61 at the prefix and +0.67 in the user turn;
- interaction: +0.05 [−1.72, +1.79];
- net path residual, r1 − B1′ native: +0.19 [−0.17, +0.57], scene-clustered [−0.14, +0.52].

Against the criteria:
- **Switch right: equivalent.** r1 − B1′ native lies wholly inside ±1.0, so the switched reader reproduces the native reading; the 9B forced-token comparison is not needed.
- **Element costs the points:** placement + markers meets "≥ +1.0 with the interval above 0" on the item interval (lower bound +0.03) and misses it on the scene-clustered one (−0.02); native M-RoPE does not meet it. Together they cost 2.19 [+0.33, +4.02].
- **Cheapest fix:** r4 (51.97) and r5 (53.46) pass the 51.60 screen. The Q4 path's next steps: v1.2b read natively passes the gate's slot bar but its drop, 1.06 [−0.19, +2.30], does not exclude 0, and its wrong-scene control costs 0.64 [−1.61, +0.30] (`logs/v12b_native/status.txt`); the merge's slot drop is −0.35, a FAIL at the gate bar, and the merge was withdrawn (`logs/gate_v3/rulings.txt`, `SECONDARY_WITHDRAWN_RULING`). v1.2b read natively became the gate's primary candidate (`CANDIDATE_PLAN_RULING`).

## 5. Can a Spatial-V2 checkpoint run on the native layout with geometry on? (question 4)
What each geometry path assumes about where the visual tokens sit:
- **Frontend fusion and WholeVisMask** act on the view-major visual features before they enter the sequence (`stage2_model.py:2965-2977`): placement does not matter.
- **The L8 grounder** read the prompt as `hidden_states[:, l_vis:]` (`:3093`), which assumes a visual prefix. The switch gathers `hidden_states[:, text_index]`: the same tokens in the same order, still multiplied by the prompt-only mask. Their states differ only through context, since the three header tokens now precede the images.
- **Slot cross-attention** at L16/L24 (non-streaming) lets every position attend to the slots (`native_slots.py:827-829`), so placement does not matter. Slots are fixed after prefill. The streaming branch assumes a prefix and is refused.
- **Tap heads** (L16/L24 geometry heads, SF2) slice `[:, :l_vis]` (`:3325`). They do not run at evaluation; training needs a gather at `vis_index`.
- **The LM loss** pads the visual prefix with −100 (`:3726`); training needs the labels scattered to `text_index` before the shift.
- **VLA heads, padded batches and per-view streaming** assume a prefix and stay unsupported (refused).

So v1.2b and the merge can be read on the native layout without retraining (r4, r5). A checkpoint retrained on the native layout is still Spatial-V2 in the paper's sense, as the cross-check agrees: one exported checkpoint, geometry computed by its own modules, no external perception at inference. Timestamps and frame ids still reach the geometry frontend; only the LM's positions stop encoding anchor ids.

## 6. Retraining recipe (question 5): built, held ready, not submitted
- **Code (v3 tree):**
  - Tree `stage/f5_layout/code_v2/`; diffs `recipe_v3_vs_sealed.diff` and `recipe_v3_vs_switch_v1.diff`.
  - Tar `gs://cmu-gpucloud-jjyeung/spatial_v2/f5_layout_20261202/code/spatial_v2_code_s3_v11_f5native_v3.tar.zst`, sha256 `e44674560b667120ee137af7e776049df2235436f0b376862ab4c165db00fc5d`. It is the sealed training code (identical to v1.2b's Stage-2 and Stage-3 trees apart from the evaluator files) plus:
    - `SpatialV2Stage2Model.vis_layout_cfg`: exported as `model_config["vis_layout"]` only when set, and restored on cold load. With it, `forward` and `generate_zero_tool` build the native layout themselves from `input_ids`, by the same `build_layout_ids` as the evaluator switch;
    - training support: labels scattered to `text_index` before the shift, taps gathered at `vis_index`, an out-of-place scatter, refusal of padded or streaming input and of VLA heads;
    - `train_stage3.py --vis-layout {inherit,bundle,native}`, `train_stage2.py --vis-layout {bundle,native}`, and `VIS_LAYOUT` in both launchers (unset = unchanged).
- **Unit checks.**
  - TRAIN_UNIT_CHECK 18/18 (`logs/f5_layout/unit_check_train_run2_v3.log`):
    - the native-layout training loss equals a manual next-token cross-entropy with the labels at their sequence positions;
    - gradients reach the LM, the slot gate, the L8 grounder and the fusion gate;
    - the training layout equals the evaluation layout, ids and positions, and generation through the trained layout is bit-identical to the evaluator switch on the same weights;
    - with the default layout, the training loss and every gradient are bit-identical to the sealed code;
    - export records `vis_layout`, cold load restores it, and the reloaded bundle generates bit-identically without any switch;
    - a default export carries no new key.
  - The evaluator checks pass on the same tree (43/43).
- **Held-ready scripts** in `stage/f5_layout/recipe/`, each a minimal diff from the script that produced v1.2b's stage (diffs beside them). Dry runs on the Orchard login node print SELFCHECK_PASS (`selfcheck_dry_recipe_v3.sh`: first line "DRY RUN (not submitted):", no new job, `VIS_LAYOUT=native`, the v3 tar, the expected sbatch flags, empty output prefixes). Submit mode also needs `F5_OK_TO_TRAIN=1`.
  - **N3**, `submit_s3_v12n_native_v3.sh`: Stage 3 only, native layout, from v1.2b's own Stage-2 parent `s2_v12_lm` (`4311adb4`). Everything else is v1.2b's: 1,000 steps, rows, mask 0.25, LRs, seed. 4 GPUs, `--time=06:00:00` (v1.2b's Stage 3 took 4 h 54 min) ≈ 20 GPU-h. It isolates one factor against v1.2b.
  - **N2**, `submit_s2_v12n_native_v3.sh`: Stage 2 on the native layout with `s2_v12_lm`'s settings, 4 GPUs held, `--time=07:00:00` (measured 5 h 42 min) ≈ 23 GPU-h. Then `submit_s3_after_s2n_native_v3.sh`: Stage 3 from that parent (fill its URI and sha; submit refuses the placeholder), ≈ 20 GPU-h. N2 + N3 ≈ 43 GPU-h.
  - Every evaluation afterwards is a plain bundle reading: the bundle declares its layout, so no switch is needed.
- **Before training, smoke one step on real data.** All training text starts with `<|im_start|>user\n` (QA encoder, geometry placeholder and E05 traces), and the layout code fails closed if it does not.
- **Success criteria for N3** (fixed now):
  - R0-dev ≥ 51.60 (B1′ native − 1.0) as a screen;
  - a native-layout slot-shuffle drop ≥ 1.0 pp with the interval excluding 0;
  - the wrong-scene geometry control;
  - one gate-v3 holdout reading of the frozen candidate.
  - "Geometry stages improve QA" needs ≥ B1′ native + 1.0 with the interval above 0, then gate v3's BEATS.
- **SLOT_REQUEST** (status file, 08:08, conditional): N3 first, about 20 GPU-h plus about 2.2 GPU-h of 1-GPU readings. Ask only if r1 is equivalent, the layout main effect is ≥ +1.0, and r4 and r5 stay below 51.60. N2 + N3 follow only if N3 helps.

## 7. Rejected alternatives
- **Rerunning the B0 shell under a format instruction and prefill.** The bundle path cannot prefill, and a code change for it would add a second protocol change, confounded with the layout.
- **Reading B0 natively under the trained prompt to pair with the shell.** B0 has no trained answer format, so both readings would mostly measure format compliance.
- **Splitting placement from markers in the first wave.** Neither alone is a native layout. The 2×2 answers whether the fix needs both, and r1 doubles as the switch's proof. A markers-only arm remains possible as the sixth job if r1 is equivalent.
- **Combining the native layout with F2's mask-off in one Stage 3.** That would change two factors at once. N3 changes only the layout against v1.2b.
- **Training on the bundle layout with native positions only.** The readings will say whether positions alone carry the cost; an unnatural hybrid layout would also have to be carried into inference.

## 8. Risks
- One seed per training arm. R0-dev has been opened per item by several diagnoses, so all numbers here are diagnostic.
- A paired difference of 2 points is near the resolution of 2,169 items (half-width about 1.8–2.0), and the factorial's simple effects carry the same width. An "unresolved" r1 is possible.
- The real-scale numerics residual (D11–D13) is measured only by r1. Of the 760 tensors, the 48 FP32 GatedDeltaNet tensors differ between the paths.
- r4 and r5 change the layout under weights trained on the other layout. A loss there does not show that native-layout training would fail.
- The bundle tokenizer is a re-saved copy of B0's. Equality rests on the diagnosis' file comparison and on the real-tokenizer check here.
- Native-layout training has been tested only on tiny models and synthetic batches. A one-step smoke on real data is part of the recipe.

## 9. Cross-check
Codex `gpt-6.2-astra` (lane `spatial_v2_v11/f5_codex`) refused at 07:54 ET: usage limit until 11:16 AM, as for lane f1_family at 07:05. The same model, astra-6.2 at high effort and read-only, read through the NV gateway (`stage/f5_layout/codex_read/run_cross_check_v1.sh`; result `stage/f5_layout/codex_read/nv_astra_v1/result.md`).

**Verdict: ISSUES (7), 4 blocking and 3 minor.** Main objection: the claim that layout explains the two points is not yet established. D11 wrongly said the GatedDeltaNet values were identical, and the unit check shares modules on both sides, so only r1, or an independent 9B forced-token comparison, bounds the net path residual.

Answers:
1. D11 (blocking). Accepted and corrected (§2). The 48 FP32 tensors stay FP32 on the bundle path and are rounded to bf16 on the native path. The native path is the one that departs from B1′'s training numerics. Withdrawn: "values identical" and the "<0.5" estimate.
2. Shared modules (blocking). Accepted. The unit check proves the input contract (ids, positions, pixels) at real scale and the computation only on tiny shared modules. r1 measures the net residual. The 9B forced-token comparison is the sixth job if r1 is not equivalent (§10).
3. Mixed cells (minor). Accepted: relabelled (§3, §4). The contrasts remain valid for these interventions; they do not isolate marker semantics from the positions given to markers.
4. Validator (minor). Accepted: hardened in the v3 tree (§3). The v1 builder used by the readings produces correct maps by construction.
5. Criterion (blocking). Accepted as an amendment: r1 becomes an equivalence test with an "unresolved" outcome and a scene-clustered interval (§4).
6. Geometry content control (blocking for a paper claim). Accepted: the wrong-scene intervention, benchmark wins, one frozen candidate and the r5 disclosure are added to the Q4 success path (§4, §6).
7. Factorial robustness (minor). Accepted: `factorial_f5.py` now fails (FACTORIAL_FAIL, exit 1) unless all five inputs hold the same 2,169 unique qids with matching categories and finite scores, and it prints scene-clustered intervals. The running driver records its output line either way.

The reviewer also confirmed:
- the all-on ids and positions, and the decode position rule (physical index 1,734, rotary position 294);
- the L8 gather;
- that switches-off takes the original branches;
- that F0's gates and LoRA add exactly zero;
- that a native-layout retrain stays Spatial-V2.

## 10. Decisive next test
r1, B1′'s weights with every switch on: equivalent to native (interval inside ±1.0) proves the switch, and r1 − F0 is the full layout cost; r2 and r3 split it.
- If r1 is not equivalent: build and run the 9B forced-token comparison as the sixth job. It cold-loads the F0 bundle on the switched path and B1′'s HF export on the native path, feeds identical synthetic views and prompt, and compares ids, patch inputs, pooled vision embeddings, rotary cos/sin, last-prefill logits and logits on forced identical continuations, recording the first diverging layer. Not built yet.
- If r4 or r5 reach ≥ 51.60: the cheapest fix works on R0-dev; next come a native-layout slot check (the gate's slot job body with the layout flags) and the wrong-scene control.
- Otherwise: the conditional SLOT_REQUEST N3 (§6).

**Outcome.** r1 is equivalent, so the switch is proven and r1 − F0 = +2.19 is the layout's full cost, mostly placement and markers. r4 and r5 both reach 51.60, so the cheapest fix works on R0-dev for QA, and the conditional N3 request's condition (r4 and r5 below 51.60) does not hold. The native slot checks and the wrong-scene control show no measurable geometry use in weights trained on the raw prefix and read natively. Training on the native layout is therefore the remaining route to a checkpoint above the control whose answers use its geometry; lane `qa_native_retrain` queues it as the N2→N3 chain (`reports/design_qa_native_retrain.md`).

## Status
- 07:22 STARTED.
- 07:24 SHELL_RESULT.
- 07:33 DIFF_TABLE.
- 07:44 SWITCH_BUILT `05b3cfd1…`.
- 07:48 r1 submitted held (179211; release command in the status file).
- 07:50 driver started (pid in `logs/f5_layout/driver.pid`; log `logs/f5_layout/driver_status.txt`). It submits r4, r2, r3 and r5 unheld, in that order, after `JOB_RUNNING x7` and while fewer than 11 of our jobs are on `advanced`. It appends `LAYOUT_RESULT` per reading and `LAYOUT_FACTORIAL` once r1, r2 and r3 are in.
- 07:54–08:00 cross-check.
- 08:04 CROSSCHECK_RESULT.
- 08:08 SLOT_REQUEST (conditional).
- Recipe v3 built and dry-run checked.
- 10:58–11:38 LAYOUT_RESULT r1–r5 and LAYOUT_FACTORIAL; 11:38 DRIVER_DONE.
- Results, criteria verdicts and outcome filled in (§4, §10) by lane `qa_native_retrain` on 2026-12-02; this record copied again to `/data2/jjyeung/agent_project_data/distill_design/F5_NATIVE_LAYOUT_20261202.md`.
