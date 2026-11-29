# Blue-Sky Round 4 Candidate #2: Native Two-Crop Foveal Refinement + Semantic Counterfactuals — Final Result (`KILL`)

**Verdict:** **`KILL`** (Decisive falsification against Codex `bs4:471–488` promotion bars).  
**Host / Isolation:** `trinity-2-28`, GPU `4` only (RTX 6000 Ada), single-checkpoint shared `m544` `Qwen3_5VisionModel` weights (`0` duplicate ViT parameters, `0` external detectors/CLIP/SAM 3).  
**Split Integrity:** `ZeroLeakSplitGuard` verified (`eb76b0eb4beb312a`, `K1-heldout` untouched): `train_fit` (`172` rooms, `5,831` rows), `thresh_calib` (`20` rooms, `606` rows, `197` empty), `eval_dev` (`22` unseen rooms, `733` rows: `293` micro `<1%`, `133` small `1–5%`, `87` regular `>5%`, `220` empty).

---

## Executive Summary & Codex KILL-Bar Decision

| Criterion (`bs4:485`) | Required Bar | Stage-1 Baseline (`ab_640`) | Arm A (`Control_RoI_Refine`) | Arm B (`Foveal_SharedViT_2Crop`) | Arm B2 (`BaseViT + GlobalCtx`) | Gate Status |
|---|---|---:|---:|---:|---:|---|
| Gate-0 2-Crop Oracle Coverage (`<1%` micro, `>=0.85`) | `>= 50%` (run A/B if `>= 55%`) | — | `79.18%` fixed / `85.32%` adapt | `79.18%` fixed / `85.32%` adapt | `85.32%` adapt | **PASS** |
| `<1%` Micro `Top1@50` Delta (`eval_dev`, `n=293`) | **`>= +10.0 pp`** | `25.26%` | `21.84%` (`-3.42 pp`) | **`21.84%` (`-3.42 pp`)** | `18.09%` (`-7.17 pp`) | **KILL** |
| Unseen-Query AUROC Delta (Exact, `n=77`) | **`>= +5.0 pp`** | `77.22%` | `77.22%` (`p_blend_25`: `74.88%`) | **`73.32%` (`-3.90 pp`)** | `75.60%` (`-1.62 pp`) | **KILL** |
| Unseen Semantic-Family AUROC Delta (`n=30`) | **`>= +5.0 pp`** | `65.60%` | `65.60%` (`+0.00 pp`) | **`65.60%` (`+0.00 pp`)** | `66.40%` (`+0.80 pp`) | **KILL** |
| Empty FPR at Frozen `thresh_calib` `tau` (`n=220`) | **`<= 5.0%`** | `1.36%` (`3/220`) | `1.36%` (`3/220`) | **`0.91%` (`2/220`)** | `1.82%` (`4/220`) | **PASS** |
| Batch-1 GPU Latency (RTX 6000 Ada) | Budgeted | `26.08 ms` | ~`35 ms` | **`52.10 ms` (`2.00×`, `+26.02 ms`)** | `52.10+ ms` | **KILL** (costly regression) |

**Bottom line:** Gate-0 oracle crop headroom passed easily (`79.18%` fixed `S=0.35`, `85.32%` adaptive on `eval_dev`), confirming the coarse heatmap already places the micro-object inside one of 2 diverse crops. However, in the controlled matched-update A/B, **Stage-2 shared-ViT 2-crop RGB re-encoding (`Arm B`) regressed `<1%` micro `Top1@50` by `-3.42 pp` (`25.26% -> 21.84%`), underperformed the zero-extra-ViT RoI control (`Arm A`) on every localization and crop-selection metric, and dropped exact unseen-query AUROC by `-3.90 pp` (`77.22% -> 73.32%`) while doubling batch-1 latency (`26.08 ms -> 52.10 ms`).** A follow-up diagnostic (`Arm B2`, pure base `m544` ViT without Stage-1 `ab_640` LoRA fused `0.5/0.5` with Stage-1 global-context RoI features) still regressed to `18.09%` micro `Top1@50`. We **KILL** Candidate #2 cleanly.

---

## 1. Gate-0 Oracle Headroom Check (`gate0_oracle_coverage.json`)

Inspecting all `2,920` unique frames in `stage1b_mask_targets/` revealed native sensor dimensions of **`640×480` (`2,211` frames) and `480×640` (`709` frames)**—zero frames exceed `640` px on their long edge.

Standard `3×3` NMS on Stage-1's `80×80` heatmap frequently places Peak #2 within a few cells of Peak #1 (`median d(p1,p2) = 0.170` on `ab_640`, `0.139` on `ab_768`). Adding a fixed-iteration spatial-diversity suppression radius (`min_sep=0.12`, selected strictly on `thresh_calib`) separated peaks (`median d = 0.252`) and lifted `K=2` oracle micro coverage (`containment >= 0.85`):

| Stage-1 Ckpt | NMS Mode | Crop `S` | `thresh_calib` `K=1` (`@85`) | `thresh_calib` `K=2` (`@85`) | `eval_dev` `K=1` (`@85`) | `eval_dev` `K=2` (`@85`) | `eval_dev` `K=2` (`@95`) | `eval_dev` `K=2` (`@100`) | `eval_dev` `K=3` (`@85`) | `eval_dev` `K=2` Ord Adapt (`@85`) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `ab_640_lora_last2` | `raw_3x3_nms` | `0.25` | `45.74%` | `60.99%` | `48.81%` | `63.48%` | `58.70%` | `56.66%` | `68.94%` | `80.45%` |
| `ab_640_lora_last2` | `raw_3x3_nms` | `0.35` | `57.40%` | `71.75%` | `61.43%` | `76.11%` | `74.40%` | `72.35%` | `81.23%` | `81.82%` |
| `ab_640_lora_last2` | **`diverse_sep_0.12`** | **`0.25`** | `45.29%` | `62.78%` | `48.81%` | `66.21%` | `62.12%` | `59.73%` | `73.04%` | `83.18%` |
| `ab_640_lora_last2` | **`diverse_sep_0.12`** | **`0.30`** | `51.57%` | `70.40%` | `56.31%` | `74.40%` | `69.62%` | `67.92%` | `80.55%` | `84.09%` |
| `ab_640_lora_last2` | **`diverse_sep_0.12`** | **`0.35`** | `56.95%` | **`75.34%`** | `61.09%` | **`79.18%`** | `77.13%` | `75.43%` | `83.96%` | `84.09%` |
| `ab_640_lora_last2` | **`diverse_sep_0.12`** | **`0.45`** | `65.47%` | `80.27%` | `68.60%` | `83.62%` | `82.25%` | `81.57%` | `88.40%` | `85.91%` |
| `ab_768_lora_last2` | `diverse_sep_0.12` | `0.35` | `58.30%` | `72.20%` | `62.12%` | `77.82%` | `76.11%` | `75.09%` | `83.96%` | `87.27%` |
| `ab_768_lora_last2` | `diverse_sep_0.12` | `0.45` | `66.82%` | `79.37%` | `68.60%` | `82.94%` | `81.23%` | `80.89%` | `89.76%` | `88.18%` |

With adaptive crop expansion `side = clamp(max(0.35, 1.5 * max(bw, bh)), 0.35, 1.0)` on `ab_640_premerge_lora_last2` (`diverse_sep_0.12`), **exact `K=2` oracle micro coverage reached `85.32%` (`250 / 293`) on `eval_dev`** (well above the `55%` Gate-0 pass bar).

---

## 2. Semantic-Family Unseen Query Split (`semantic_query_split.json`)

Per Codex `bs4:483`, we partitioned the `733` `eval_dev` rows by semantic/paraphrase family relative to `train_fit` (`570` unique queries) using morphological normalization, shared object head nouns, explicit paraphrase pairs, and Qwen3.5 `L0+L8` cosine similarity (`0.78` threshold):

- **`seen_exact`:** `656` rows (`449` pos, `207` neg).
- **`unseen_paraphrase_subtype`:** `47` rows (`39` pos, `8` neg) — morphological/spacing/head-noun variants of `train_fit` queries (e.g., `ceiling lights`, `computer desk`, `lounge chair`, `remote control`, `windowframe`, `totebag`, `plush toy`, `toilet flush`).
- **`unseen_semantic_family`:** `30` rows (`25` pos, `5` neg) across `20` genuinely novel object families absent from `train_fit`: `backsplash`, `bathroom vanity`, `candle`, `cord duct support`, `furnace`, `hand sanitizer stand`, `handrail`, `lounge pug`, `movement sensor`, `record player`, `roller skate`, `rubber heating pad`, `scarf`, `shower loofah`, `stationery`, `tie`, `tooth cleaning product`, `vase`, `water fountain`, `window wiper`.
- Because `unseen_semantic_family` naturally contains only `5` empty rows on `eval_dev`, we report **both** within-subset AUROC and `pos-vs-all-220-empty` AUROC alongside exact-unseen AUROC (`n=77`: `64` pos, `13` neg).

---

## 3. Matched-Update Controlled A/B Results (`ab_results.json`, `arm_b2_results.json`)

### Experimental Setup (Zero Confounders)
- **Frozen Stage-1 Base:** `work_qwen_micro_grounder/runs/ab_640_premerge_lora_last2/best_ckpt.pt` providing identical 2 fixed diverse candidate crops (`min_sep=0.12`, `min_crop_size=0.35`, `box_expand=1.5`).
- **Identical Stage-2 Head (`8.72M` trainable params):** `FovealCropRefinerHead` — 2-layer `BidirectionalVLBlock` on `24×24` crop tokens (`x26norm + x17 + 12×12 post-merge`), native parameter-free `4096-d` Qwen cosine similarity prior, crop `HighResRGBStem` (`96×96` P2, `48×48` P3), local `48×48` dense CenterNet heatmap + FCOS box head (enabling full within-crop re-localization, not merely box reranking), local Cascade RoI box refiner, local `28×28` eroded masklet decoder, crop-level semantic verifier, crop selector, and global presence fusion.
- **Matched Training Budget:** `1,600` steps (`batch_size=16`, `7` micro / `5` empty / `4` ordinary), AdamW `lr=3e-4` cosine decay, `wd=0.04`, seed `42`, spatial crop jitter (`p=0.85`), 50% crop-slot swap, Stage-1 logit dropout/noise (`p=0.50`, `std=1.5–2.0`) to prevent `train_fit` Stage-1 memorization shortcuts, and **`8` in-batch Hard Semantic Counterfactual Negatives/step** (55% absent same-room sibling objects, 45% absent top-15 nearest-neighbor Qwen `L0+L8` distractors paired with the exact same positive crop features).
- **Exact Arm Difference:**
  - **Arm A (`Control_RoI_Refine`):** RoI-samples `24×24`/`12×12` features via `F.grid_sample` from Stage-1's full-frame maps (`0` extra ViT calls).
  - **Arm B (`Foveal_SharedViT_2Crop`):** Extracts `2 × 384×384` crops from native `640×480`/`480×640` RGB via `F.grid_sample` and re-encodes BOTH crops through the **exact same shared `m544` `Qwen3_5VisionModel` + `ab_640` LoRA weights**.
  - **Arm B2 (`Foveal_BaseViT_Plus_GlobalContext`, diagnostic `1,200` steps):** Pure base `m544` `Qwen3_5VisionModel` (no `ab_640` full-frame LoRA on crops) fused `0.5 / 0.5` with Arm A's global-context Stage-1 RoI features.
- **Frozen Threshold Calibration:** Checkpoint, score blend key, and threshold `tau` selected strictly on `thresh_calib` (`target_fpr=0.015`), then applied frozen to `eval_dev`.

### Full `eval_dev` (`n=733`) Comparison Table

| Metric (`eval_dev`, 22 unseen rooms) | Stage-1 Baseline (`ab_640`) | Arm A (`Control_RoI_Refine`) | Arm B (`Foveal_SharedViT_2Crop`) | Arm B2 (`BaseViT + GlobalCtx`) | Arm B vs Stage-1 | Arm B vs Arm A |
|---|---:|---:|---:|---:|---:|---:|
| Selected Score Key / Frozen `tau` | `p_s1` / `0.9814` | `p_s1` / `0.9814` | `p_blend_25` / `0.9637` | `p_blend_25` / `0.9518` | — | — |
| **Presence AUROC (Selected)** | `89.41%` | `89.41%` (`p_blend_25`: `90.17%`) | **`90.08%`** (`p_final`: `90.09%`) | `89.48%` | `+0.67 pp` | `+0.67 pp` (`-0.09` vs `b25`) |
| Standalone Crop AUROC (`p_crop_max`) | — | `88.00%` | `87.17%` | `81.99%` | — | **`-0.83 pp`** |
| **Empty FPR @ Frozen `tau`** (`n=220`) | `1.36%` (`3/220`) | `1.36%` (`3/220`) | **`0.91%` (`2/220`)** | `1.82%` (`4/220`) | `-0.45 pp` | `-0.45 pp` |
| Pos TPR @ Frozen `tau` / Precision | `41.52%` / `98.61%` | `41.52%` / `98.61%` | `40.94%` / `99.06%` | `41.91%` / `98.17%` | `-0.58 pp` | `-0.58 pp` |
| **TPR @ Exact 5.0% FPR** | `57.31%` | `57.31%` | **`59.26%`** | `59.65%` | `+1.95 pp` | `+1.95 pp` |
| **Micro (`<1%`, `n=293`) `Top1@25`** | `41.98%` | `40.96%` | `35.49%` | `34.81%` | **`-6.49 pp`** | **`-5.47 pp`** |
| **Micro (`<1%`, `n=293`) `Top1@50`** | **`25.26%`** | `21.84%` | **`21.84%`** | `18.09%` | **`-3.42 pp`** | `0.00 pp` |
| **Micro (`<1%`, `n=293`) `Top1@70`** | `11.60%` | `10.24%` | `7.17%` | `6.48%` | `-4.43 pp` | `-3.07 pp` |
| Micro `Top5@50` | `35.49%` | `35.84%` | `35.49%` | `32.76%` | `0.00 pp` | `-0.35 pp` |
| Micro `E2E@25` / `E2E@50` | `18.43%` / `11.60%` | `18.77%` / `11.95%` | `15.70%` / `11.95%` | `15.70%` / `9.56%` | `-2.73` / `+0.35 pp` | `-3.07` / `0.00 pp` |
| Micro `mIoU` / E2E `28×28` Mask Dice | `0.2560` / `0.2677` | `0.2402` / `0.2587` | `0.2181` / `0.2433` | `0.2045` / `0.2187` | `-0.0379` / `-0.0244` | `-0.0221` / `-0.0154` |
| **Ordinary (`>1%`, `n=220`) `Top1@50`** | `64.09%` | `63.18%` | `62.73%` | `58.64%` | `-1.36 pp` | `-0.45 pp` |
| Ordinary `Top1@70` / `E2E@50` / `mIoU` | `45.45%` / `35.91%` / `0.5281` | `41.36%` / `34.55%` / `0.5246` | `42.27%` / `41.82%` / `0.5374` | `38.64%` / `35.91%` / `0.4831` | `-3.18` / `+5.91` / `+0.0093` | `+0.91` / `+7.27` / `+0.0128` |
| **Seen Exact AUROC** (`n=656`) | `89.99%` | `89.99%` (`b25`: `90.79%`) | `90.78%` (`fin`: `91.00%`) | `90.07%` | `+0.79 pp` | `+0.79 pp` |
| **Unseen Exact AUROC** (within / vs-all-emp, `n=77`) | `77.22%` / `92.86%` | `77.22%` / `92.86%` (`b25`: `74.88%`) | **`73.32%`** / `92.38%` | `75.60%` / `91.65%` | **`-3.90 pp`** | **`-3.90 pp`** |
| **Unseen Paraphrase/Subtype AUROC** (`n=47`) | `85.74%` / `94.84%` | `85.74%` / `94.84%` (`b25`: `83.01%`) | `79.17%` / `94.26%` | `82.69%` / `93.95%` | `-6.57 pp` | `-6.57 pp` |
| **Unseen SEMANTIC FAMILY AUROC** (`n=30`) | `65.60%` / `89.78%` | `65.60%` / `89.78%` | **`65.60%`** / `89.45%` | `66.40%` / `88.07%` | **`+0.00 pp`** | `0.00 pp` |
| Unseen Semantic-Family `Top1@50` (`n=25` pos) | `12.00%` | `16.00%` | `16.00%` | `4.00%` | `+4.00 pp` | `0.00 pp` |

---

## 4. Deep Error Decomposition (`ab_diagnostics.json`) — Why Foveal Re-Encoding Failed

| Diagnostic on `eval_dev` Micro (`n=293`, `250/293 = 85.32%` covered) | Arm A (`Control_RoI_Refine`) | Arm B (`Foveal_SharedViT_2Crop`) | Delta (B − A) |
|---|---:|---:|---:|
| Within-covered-crop `Top1@50` (`cont >= 0.85`) | `29.45%` | `29.75%` | `+0.30 pp` |
| Within-covered-crop `Top1@25` (`cont >= 0.85`) | **`55.21%`** | `50.00%` | **`-5.21 pp`** |
| Within-covered-crop `mIoU` (`cont >= 0.85`) | **`0.3237`** | `0.2999` | **`-0.0238`** |
| Exclusive 1-crop selection accuracy (`100` only-c0 vs `44` only-c1; always-c0=`69.44%`) | **`70.83%`** | `63.89%` | **`-6.94 pp`** |
| Oracle best-of-2-crops `Top1@50` | **`29.69%`** | `28.33%` | **`-1.36 pp`** |
| Stage-1 hits kept (`74` Stage-1 hits) / broken | `51` kept / `23` broken | `52` kept / `22` broken | `+1` / `-1` |
| Stage-1 misses recovered (`219` misses) — selected / 2-crop oracle | `13` / `26` | `12` / `22` | `-1` / `-4` |
| Net micro `@50` hit delta vs Stage-1 (`74` hits) | `-10` (`-3.42 pp`) | `-10` (`-3.42 pp`) | `0` |

**Four concrete root causes identified:**
1. **Zero new optical pixels on `640×480` frames:** Every frame in `stage1b_mask_targets/` is `640×480` or `480×640`. Stage-1 `ab_640` already runs at `1.0×` horizontal / `1.33×` vertical native resolution. Cropping `35%` (`224×168` px) and bilinearly upsampling to `384×384` injects zero new visual information—it only magnifies blur.
2. **Severe room-context loss inside ViT self-attention:** Re-encoding a `35%` crop (`12.25%` of frame area) strips `87.75%` of room layout (countertops, sinks, walls, neighboring furniture) from all 27 `Qwen3_5VisionModel` layers. Consequently, Arm B lost to zero-extra-ViT Arm A on within-crop `Top1@25` (`-5.21 pp`), `mIoU` (`-0.0238`), exclusive crop selection (`-6.94 pp`—worse than always picking Crop 0), 2-crop oracle `Top1@50` (`-1.36 pp`), and standalone crop AUROC (`-0.83 pp`).
3. **Unseen-room overfitting vs `thresh_calib`:** On `thresh_calib`, Arm B (`26.91%`, oracle `36.32%`) and Arm B2 (`28.70%`, oracle `36.32%`) briefly nudged above Stage-1 (`24.22%`), but both degraded on unseen `eval_dev` rooms (`21.84%` / `18.09%`), breaking `22–23` existing Stage-1 hits while recovering only `12–13` misses (and even with an oracle crop selector, ceiling reached only `28.33%–29.69%`, still `5.6–6.9 pp` below the `35.26%` promotion bar).
4. **In-vocabulary counterfactual sharpening hurts open-vocabulary AUROC:** Training a `4096 -> 256` projection with hard counterfactuals drawn from `570` `train_fit` nouns boosted seen-query AUROC (`89.99% -> 90.78%`, `TPR@5%FPR: 57.31% -> 59.26%`, `Empty FPR = 0.91%`) while depressing unseen-exact AUROC (`77.22% -> 73.32%`, standalone crop `60.10%`) and leaving unseen semantic-family AUROC flat (`65.60%`).

---

## 5. Batch-1 Latency, VRAM & Pytest Verification (`profile_foveal_receipt.json`)

Measured on `trinity-2-28` GPU `4` (`NVIDIA RTX 6000 Ada Generation`, `bfloat16`, batch=1, `480×640` input):

| Component | Mean Latency | p95 Latency | Peak VRAM | Delta VRAM | Unique Params |
|---|---:|---:|---:|---:|---:|
| Stage-1 Full `640×640` (`SharedViT + QwenMicroGrounder`) | `26.08 ms` | `26.65 ms` | `1,027.2 MiB` | `81.6 MiB` | `465.52M` (`456.87M` ViT + `8.65M` head) |
| Stage-2 2-Crop `384×384` Shared-ViT Pass ONLY | `16.41 ms` | `16.72 ms` | `1,003.5 MiB` | `57.9 MiB` | `0` duplicate ViT params! |
| Stage-2 `FovealCropRefinerHead` ONLY | `8.89 ms` | `8.94 ms` | `983.6 MiB` | `38.0 MiB` | `+8.72M` |
| **Full E2E (`Stage-1 + Stage-2 2-Crop Foveal`)** | **`52.10 ms`** | **`52.51 ms`** | **`1,027.2 MiB`** | **`+0.0 MiB` peak vs S1** | **`474.24M` (`0` duplicate ViT)** |

- **Pytest (`work_bs4_foveal_qmg/test_foveal_qmg.py`):** **7 / 7 PASSED** verifying AST zero external detector/encoder imports across all modules in `work_bs4_foveal_qmg/`, strict shared-weight parameter identity (`0` duplicate ViT weights, exact single `Qwen3_5VisionModel` invoked twice), full end-to-end differentiable gradient flow through crop `F.grid_sample`, box/masklet/presence heads, shared vision encoder, and input `rgb_full`/`text_tokens`, fixed `K=2` rank-uniform FSDP2-safe shapes, strict `P0.5` text-padding isolation (`<1e-6`), and composite + counterfactual loss finiteness.

---

## 6. Recommendation & Artifacts

- **Verdict:** **`KILL`** BS4 Candidate #2 (`Native Two-Crop Foveal Refinement + Semantic Counterfactuals`) for current `640×480` `QwenMicroGrounder` deployment. Keep Stage-1 `QwenMicroGrounder` (`26.1 ms`, `25.3–25.9%` micro `Top1@50`) unchanged.
- **When to revisit (only under different conditions):** Foveal RGB crops are physically meaningful only when raw sensor feeds exceed Stage-1 resolution (`>= 1080p/4K`) so crops supply genuinely new optical pixels; and open-vocabulary unseen-query AUROC (`>= 90%`) requires leveraging `Qwen3.5`'s pretrained LLM reasoning rather than a `570`-noun Stage-2 projection head.
- **Artifacts written (all under `/scratch/jjyeung/orch_home_distill/work_bs4_foveal_qmg/`):**
  - `gate0_oracle_check.py`, `gate0_oracle_coverage.json`
  - `semantic_splits.py`, `semantic_query_split.json`
  - `foveal_model.py`, `train_eval_ab.py`, `ab_results.json`, `arm_a_roi_best.pt`, `arm_b_foveal_best.pt`
  - `diagnose_ab.py`, `ab_diagnostics.json`, `arm_b2_context_ablation.py`, `arm_b2_results.json`
  - `profile_foveal.py`, `profile_foveal_receipt.json`, `test_foveal_qmg.py`
  - Report: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_bs4_foveal_qmg.md`
