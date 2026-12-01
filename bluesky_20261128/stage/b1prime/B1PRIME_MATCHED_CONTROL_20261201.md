# B1′ matched control: comparison rule and matching table (2026-12-01)

Lane `spatial_v2_v11/b1prime_matched_control_build`. Build receipt: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_b1prime_build.md`. Code tar `gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/code/b1prime_code_v2.tar.zst` (sha256 aacd3089…1532). CPU proofs: Orchard jobs 178588, 178594 (`B1PRIME_DATA_OK rows=7289`, `B1PRIME_EXAMPLES_OK rows=7289`). Status: built and proven on CPU; smoke and full run prepared, not submitted.

## B1′ comparison rule (fixed before any B1′ result exists)

Written 2026-12-01 13:09:44 EST (18:09:44Z); amended 2026-12-01 13:25:39 EST (18:25:39Z) after the cross-check (processor implementation, B0's secondary protocol, export-hash check, claim scope), still before any B1′ training step or reading existed. By lane `spatial_v2_v11/b1prime_matched_control_build`, before B1′ was trained and before any B1′ or new-checkpoint reading was opened. No B1′ prediction, score or loss existed when this was written. Sources of the rule: `reports/design_s3_redo_v2.md` §5.6 and §6, and the label rule of `reports/receipt_orchard_eval_s3_v11_6bench.md` §5.

### 1. What is compared
- **New checkpoint:** the sealed Spatial-V2 checkpoint whose language model trained on the redone Stage-2 and Stage-3 (rows `e05_v3n_r2_s2_nodt.jsonl`, sha256 `42678fed…4792`).
- **B1′:** Qwen3.5-9B (`c2022362`), the plain backbone, trained by `stage/b1prime/` on the same QA samples (the matching table in `reports/receipt_b1prime_build.md`), exported as an HF checkpoint.
- **B1′-hi:** the same run with the LM learning rate 1e-5 in both phases (design §6, "under-tuned objection"). It is run before any sentence of the form "the geometry stages add N points" prints.

### 2. How B1′ is evaluated
- **Evaluator:** the same evaluator code tar and launcher (`orchard_eval_qa_launch.sh`, `eval_7bench_qa.py`) that evaluate the new checkpoint on the same set (for R0-dev the R0-capable tar `spatial_v2_code_s3_v11_r0dev.tar.zst`), in HF-baseline mode, exactly as B0 and B1 are evaluated: `HF_BASELINE_TAR` = the B1′ export tar, `HF_BASELINE_CONFIG_DIR` = the B0 snapshot `c2022362`, `HF_PROCESSOR=image_only` (B0's and B1's `ImageOnlyVLProcessor`, which B1′ also trained with), `HF_IMAGE_SIZE=320`, 16 views, greedy decoding, bf16, the runtime zero-tool guard on. No evaluator change.
- **Which weights:** the evaluation job checks the export tar's sha256 against the `b1prime_hf.tar.sha256` the training job wrote (the evaluator's identity hash covers file names and sizes only, so it cannot tell the two learning-rate arms apart).
- **Items:** the same manifests and item sets as the new checkpoint: R0-dev (`r0_dev.jsonl`, 2,169 items, sha256 `11b531c8…`), then vsi5130, revsi999, vsti450, dsi and egoexo4d_2ab (item set `721c88bf…`). dev_twins is not a verdict benchmark (design §5.6) and is not read for B1′.
- **Answer format and scorer:** the evaluator's parser and `score_prediction`; per benchmark the official score is the per-category macro of per-question `score` × 100; micro is reported beside it.
- **Protocol.** Primary: the trained protocol, `HF_THINK_MODE=strip HF_FORMAT_INSTRUCTION=0 HF_PREFILL_ANSWER=0 MAX_NEW_TOKENS=32` (B1′'s training prompt, the new checkpoint's 32-token budget). Secondary, on R0-dev only: B0's protocol exactly (`HF_THINK_MODE=nothink HF_FORMAT_INSTRUCTION=1 HF_PREFILL_ANSWER=1 MAX_NEW_TOKENS=32`).

### 3. Order, and the only choices made on R0-dev
1. R0-dev is read once per B1′ arm and protocol: B1′ primary, B1′ secondary, B1′-hi primary, B1′-hi secondary.
2. **Arm and protocol choice (fixed now):** the (arm, protocol) pair with the highest R0-dev **micro** score is the B1′ reading for every comparison below. A tie is broken in favour of the arm with LR 2e-6 and the primary protocol. This makes the control as strong as the dev set can make it, which is the conservative side for our claim, and the receipt states the choice.
3. Only the chosen pair is run on the five benchmarks, each read once.
4. Nothing else is chosen on R0-dev or on any benchmark: B1′'s data, steps, schedule and optimiser are fixed by the build, and no B1′ run is repeated, extended or stopped early because of a reading. A run that fails for infrastructure reasons is rerun unchanged.

### 4. The statistic
For each benchmark and for R0-dev, between the new checkpoint and the chosen B1′ reading:
- **n:** the questions present in both prediction files (expected: all items).
- **diff:** official score (macro) of the new checkpoint minus that of B1′.
- **Paired bootstrap:** 10,000 draws, seed 0 (a fresh generator per cell), resampling questions with replacement, both arms' macro recomputed on each draw; the 95% percentile interval of the difference.
- McNemar on the `correct` flag and the parsed-in-both subset are reported beside it, as in the six-benchmark receipt; they do not change the label.

### 5. Labels (the campaign's rule, tie margin 1.0 point)
- **WIN** for the new checkpoint: diff > +1.0 and the paired 95% interval excludes 0 on the positive side.
- **LOSS** for the new checkpoint: diff < −1.0 and the paired 95% interval excludes 0 on the negative side.
- **TIE:** everything else.
- There is one B1′ reading, so the rule is applied to that reading alone (the B0 and B1 bars use the larger of two readings; B1′ has one).

### 6. What each outcome allows (design §6)
- **WIN against both B0 and B1′** on a benchmark: that benchmark may carry "the geometry stages improve spatial QA" with the margin over B1′. "Geometry stages" means the geometry modules together with their training recipe (geometry streams and losses, the vision LoRA, whole-image masking), not the architecture alone; B1′ differs from Spatial-V2 in all of these (matching table, "Not matched").
- **WIN against B0, TIE against B1′:** "Spatial-V2 matches a plain QA fine-tune of its backbone on the same rows"; no sentence credits the geometry stages for QA on that benchmark.
- **LOSS against B1′:** a hurting result. It does not print (USER 2026-11-27), and a why-and-fix lane starts.
- R0-dev gets a label by the same rule; it is a development set and is never printed as a benchmark.

## B1′ matching table (what B1′ shares with the Spatial-V2 language-model stream, and what it cannot)

Runs being matched: Stage-2 `s2_v12_lm` (settings of `s2_v11_full1000`, job 177941, with the new rows file) and Stage-3 `s3_v12b_cov` (settings of `s3_v11_final`, job 178221, with the new rows file, 1,000 steps). Sources: `orchard_stage2_launch.sh`, `orchard_stage3_launch.sh`, `train_stage2.py`, `train_stage3.py`, `stage2_data.py`, `stage3_data.py`, `stage2_model.py` (code tar `spatial_v2_code_s3_v11.tar.zst`, 159e269e…), `logs/s2_v11_full1000/config_summary.json`, `reports/receipt_s2_v12_prep.md`.

### Matched
| Quantity | Spatial-V2 LM stream | B1′ | How it is enforced |
|---|---|---|---|
| Rows | `e05_v3n_r2_s2_nodt.jsonl`, 7,289 rows, sha256 `42678fed…4792`; Stage-3 reads `e05_v3n_r2_all_verified.jsonl` and drops the 702 dev_twins rows, leaving the same 7,289 rows in the same order | the same file and nothing else | hash + row count checked at job start (`B1PRIME_ROWS_FILE`); Stage-3's own loader on the full file gives the identical row list and order (proof job, `B1PRIME_S3_ORDER same_order=true`) |
| QA samples per step, and which | Stage-2: 8,973 QA samples over 1,000 steps (8.97 per step; 4,557 distinct rows; the capture-indexed loader rotates one row per capture per epoch). Stage-3: 12,000 QA samples over 1,000 steps (exactly 12 per step; every row at least once) | the same sample list, step by step | `schedule.py` replays the Spatial-V2 loaders with their own classes, `DistributedSampler` (4 ranks, seed 17), batch 1 × accumulation 4 and epoch rollover; 24 sampled entries rebuilt through the real `__getitem__` matched frames, row, token ids and labels (24/24); schedule sha256 pinned (phase 1 `10927ee7…`, phase 2 `edaab34a…`) and re-checked at job start |
| Frames per sample | 16 K1 anchor frames: the row's contact frames plus the seeded, epoch-keyed random fill of the dataset's selector | the same 16 frame ids and files per sample | ids come from the selector itself; checked against `__getitem__` |
| Image resolution and visual-token count | each view PIL-bilinear to 320×320; 20×20 patches merged 2×2 → 100 visual tokens per view, 1,600 per sample | the same pixels (the evaluator's `load_selected_view_images`) through B0's evaluated processor (`ImageOnlyVLProcessor`, `HF_PROCESSOR=image_only`) at 320×320 → 100 merged tokens per view, 1,600 per sample | `check_example` on all 7,289 rows + 200 phase-1 samples: 16 images, grid 20×20, 1,600 image tokens; `image_only` and `auto` give identical token ids and grids and pixels within 6e-8 (24 samples) |
| Visible views | Spatial-V2 zeroes and masks any selected view with invalid pose/depth | all 16 views shown | 0 of 8,973 phase-1 and 0 of 12,000 phase-2 samples contain an invalid view (`B1PRIME_VALIDVIEWS`), so the two coincide |
| Prompt text | `Frame indices (1-indexed): [...]` + row prompt, as one ChatML user turn, empty think stub stripped | the same text, rendered by the evaluator's `HFBaselineAdapter.render_chat` (strip mode, no format instruction, no prefill), i.e. exactly what the evaluator gives B1′ at test time | prompt found verbatim in every rendered example |
| Answer text and supervised tokens | `<answer>{canonical_answer}</answer><|im_end|>\n`, loss on these tokens only | the same string, tokenised on its own and appended | token ids equal Spatial-V2's supervised ids for every row (proof job) |
| Loss normalisation | per micro-batch token-mean cross-entropy ÷ 4 (accumulation), averaged over 4 ranks → Σ CE / 16 per step | each QA sample's token-mean CE × 4/16, averaged over 4 ranks → Σ CE / 16 | `weight_real = world/16` |
| Steps and schedule | phase 1 = Stage-2: 1,000 steps, LM LR 2e-6, warmup 50, cosine to 0.05; phase 2 = Stage-3: 1,000 steps, LM LR 2e-6, warmup 30, cosine to 0.05; Stage-3 starts a fresh optimiser | the same, the same cosine function (verbatim copy), fresh AdamW at phase 2 | `PHASES` in `schedule.py` |
| Optimiser settings and numerics (settings, not updates; see clipping below) | AdamW (0.9, 0.95, eps 1e-8), weight decay 0.01 except 1-D, bias, `*norm*` and `*gate*` parameters; FP32 master weights; FSDP2 with BF16 compute and FP32 reduce; GatedDeltaNet `A_log`/`dt_bias`/norm in FP32; `solve_triangular` DeltaNet solver; BF16 autocast; activation checkpointing; clip 1.0 | the same; FSDP2 applied by Spatial-V2's own `apply_fsdp2_mixed_precision` | |
| Trainable language-model parameters | 8,953,803,264 (decoder, embeddings, lm_head) | 8,953,803,264 | asserted at start |
| Starting weights | Qwen3.5-9B `c2022362` (B0 snapshot) | the same | |
| Evaluation | the evaluator, the same items, views (16, 320×320), prompt text, 32 new tokens, parser, scorer | the same evaluator in HF-baseline mode (B0's loading path) | `COMPARISON_RULE.md` |

### Not matched
| Quantity | Spatial-V2 | B1′ | Which side the difference favours |
|---|---|---|---|
| Geometry modules (frontend, slots, micro-grounder, geometry heads) and their training streams (K1 geometry, Hab-MultiFOV, Dyn4D, Stage-1B masks, replay) | present; their losses also send gradients into the shared LM | absent | Spatial-V2, by construction: this is the quantity the comparison measures |
| Visual-token content and layout | frozen Qwen vision features plus the frontend's geometry delta, as a raw prefix before the chat text, flat positions, frame index on the temporal M-RoPE axis | frozen Qwen vision features in B0's native layout (images inside the user turn, HF M-RoPE) | by construction; B1′ is trained and evaluated in the same layout, as B0 is evaluated |
| Whole-image masking | the visual prefix is zeroed on 25% of training samples (slots stay live) | never masked | B1′ (it sees the images on every sample); the design's choice for the stronger control |
| Vision LoRA | a rank-16 LoRA on the vision tail and merger trains (857,088 parameters, frontend LR) | vision tower and merger frozen, no LoRA | Spatial-V2 (an extra adaptation of the visual features); design §6. The claim therefore credits the geometry recipe including this LoRA, not the architecture alone |
| Gradient clipping and the effective LM update | clips the joint norm of all gradients (LM + geometry; Stage-2 grad norm 8.9–58 at the logged steps, threshold 1.0), so every step's LM gradient is rescaled by a step-varying factor and has geometry-loss directions added | clips its LM-only gradient; the per-step clip factor is logged (`clip_factor` in `train_log.jsonl`) | not signed: the settings match, the updates cannot. AdamW does not cancel a step-varying factor or the added directions. B1′'s LM update is never diluted by geometry gradients (favours B1′); Spatial-V2's LM gets extra supervision through its taps (favours Spatial-V2) |
| Rank placement of samples | each QA sample sits in a fixed (rank, micro-batch) slot among geometry samples | the step's QA samples are spread round-robin over ranks, with zero-weight padding passes | neither: the step's gradient is the same sum |
| GatedDeltaNet solver | `solve_triangular` (exact FP32 chunk solver) in training; the bundle keeps it at evaluation | `solve_triangular` in training (same function, installed on the HF model); the HF evaluator uses transformers' reference chunk rule, as for B0 | neither: both exact algorithms; rounding-level differences only |
