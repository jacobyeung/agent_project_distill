# B1′ comparison rule (fixed before any B1′ result exists)

Written 2026-12-01 13:09:44 EST (18:09:44Z); amended 2026-12-01 13:25:39 EST (18:25:39Z) after the cross-check (processor implementation, B0's secondary protocol, export-hash check, claim scope), still before any B1′ training step or reading existed. By lane `spatial_v2_v11/b1prime_matched_control_build`, before B1′ was trained and before any B1′ or new-checkpoint reading was opened. No B1′ prediction, score or loss existed when this was written. Sources of the rule: `reports/design_s3_redo_v2.md` §5.6 and §6, and the label rule of `reports/receipt_orchard_eval_s3_v11_6bench.md` §5.

## 1. What is compared
- **New checkpoint:** the sealed Spatial-V2 checkpoint whose language model trained on the redone Stage-2 and Stage-3 (rows `e05_v3n_r2_s2_nodt.jsonl`, sha256 `42678fed…4792`).
- **B1′:** Qwen3.5-9B (`c2022362`), the plain backbone, trained by `stage/b1prime/` on the same QA samples (the matching table in `reports/receipt_b1prime_build.md`), exported as an HF checkpoint.
- **B1′-hi:** the same run with the LM learning rate 1e-5 in both phases (design §6, "under-tuned objection"). It is run before any sentence of the form "the geometry stages add N points" prints.

## 2. How B1′ is evaluated
- **Evaluator:** the same evaluator code tar and launcher (`orchard_eval_qa_launch.sh`, `eval_7bench_qa.py`) that evaluate the new checkpoint on the same set (for R0-dev the R0-capable tar `spatial_v2_code_s3_v11_r0dev.tar.zst`), in HF-baseline mode, exactly as B0 and B1 are evaluated: `HF_BASELINE_TAR` = the B1′ export tar, `HF_BASELINE_CONFIG_DIR` = the B0 snapshot `c2022362`, `HF_PROCESSOR=image_only` (B0's and B1's `ImageOnlyVLProcessor`, which B1′ also trained with), `HF_IMAGE_SIZE=320`, 16 views, greedy decoding, bf16, the runtime zero-tool guard on. No evaluator change.
- **Which weights:** the evaluation job checks the export tar's sha256 against the `b1prime_hf.tar.sha256` the training job wrote (the evaluator's identity hash covers file names and sizes only, so it cannot tell the two learning-rate arms apart).
- **Items:** the same manifests and item sets as the new checkpoint: R0-dev (`r0_dev.jsonl`, 2,169 items, sha256 `11b531c8…`), then vsi5130, revsi999, vsti450, dsi and egoexo4d_2ab (item set `721c88bf…`). dev_twins is not a verdict benchmark (design §5.6) and is not read for B1′.
- **Answer format and scorer:** the evaluator's parser and `score_prediction`; per benchmark the official score is the per-category macro of per-question `score` × 100; micro is reported beside it.
- **Protocol.** Primary: the trained protocol, `HF_THINK_MODE=strip HF_FORMAT_INSTRUCTION=0 HF_PREFILL_ANSWER=0 MAX_NEW_TOKENS=32` (B1′'s training prompt, the new checkpoint's 32-token budget). Secondary, on R0-dev only: B0's protocol exactly (`HF_THINK_MODE=nothink HF_FORMAT_INSTRUCTION=1 HF_PREFILL_ANSWER=1 MAX_NEW_TOKENS=32`).

## 3. Order, and the only choices made on R0-dev
1. R0-dev is read once per B1′ arm and protocol: B1′ primary, B1′ secondary, B1′-hi primary, B1′-hi secondary.
2. **Arm and protocol choice (fixed now):** the (arm, protocol) pair with the highest R0-dev **micro** score is the B1′ reading for every comparison below. A tie is broken in favour of the arm with LR 2e-6 and the primary protocol. This makes the control as strong as the dev set can make it, which is the conservative side for our claim, and the receipt states the choice.
3. Only the chosen pair is run on the five benchmarks, each read once.
4. Nothing else is chosen on R0-dev or on any benchmark: B1′'s data, steps, schedule and optimiser are fixed by the build, and no B1′ run is repeated, extended or stopped early because of a reading. A run that fails for infrastructure reasons is rerun unchanged.

## 4. The statistic
For each benchmark and for R0-dev, between the new checkpoint and the chosen B1′ reading:
- **n:** the questions present in both prediction files (expected: all items).
- **diff:** official score (macro) of the new checkpoint minus that of B1′.
- **Paired bootstrap:** 10,000 draws, seed 0 (a fresh generator per cell), resampling questions with replacement, both arms' macro recomputed on each draw; the 95% percentile interval of the difference.
- McNemar on the `correct` flag and the parsed-in-both subset are reported beside it, as in the six-benchmark receipt; they do not change the label.

## 5. Labels (the campaign's rule, tie margin 1.0 point)
- **WIN** for the new checkpoint: diff > +1.0 and the paired 95% interval excludes 0 on the positive side.
- **LOSS** for the new checkpoint: diff < −1.0 and the paired 95% interval excludes 0 on the negative side.
- **TIE:** everything else.
- There is one B1′ reading, so the rule is applied to that reading alone (the B0 and B1 bars use the larger of two readings; B1′ has one).

## 6. What each outcome allows (design §6)
- **WIN against both B0 and B1′** on a benchmark: that benchmark may carry "the geometry stages improve spatial QA" with the margin over B1′. "Geometry stages" means the geometry modules together with their training recipe (geometry streams and losses, the vision LoRA, whole-image masking), not the architecture alone; B1′ differs from Spatial-V2 in all of these (matching table, "Not matched").
- **WIN against B0, TIE against B1′:** "Spatial-V2 matches a plain QA fine-tune of its backbone on the same rows"; no sentence credits the geometry stages for QA on that benchmark.
- **LOSS against B1′:** a hurting result. It does not print (USER 2026-11-27), and a why-and-fix lane starts.
- R0-dev gets a label by the same rule; it is a development set and is never printed as a benchmark.
