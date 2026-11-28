# Task: Fast-Falsification Probe — Native In-Checkpoint `Qwen3.5` Pre-Merge High-Res Dense Heatmap + Eroded Masklet Grounder for `<1%` Micro-Objects & Empty Veto (`2-28` GPU `7`)

**Host / GPU:** `trinity-2-28` GPU `7` ONLY (wrap ALL GPU Python commands in `/data3/shared/scripts/vnice/vnice.sh`, set `CUDA_VISIBLE_DEVICES=7`). **NEVER touch GPUs 0..3 (`mgaur`), GPU `4` (`Stage-1B-Geom`), GPU `5` (`fix_g0_p0_p1_r3`), or GPU `6` (`bs3_fast_causal_r4`).**
**Workspace (Zero Conflict!):** `/scratch/jjyeung/orch_home_distill/work_qwen_micro_grounder/` ONLY — **DO NOT edit `spatial_v2/`** while `fix_g0_p0_p1_r3` finishes!
**Hard Constraints:** 100% single-checkpoint end-to-end differentiable (uses ONLY `Qwen3.5`'s OWN in-checkpoint visual + text encoders + lightweight trainable FPN/heatmap/masklet head — **ZERO external `SAM 3` / `GroundingDINO` at inference!**). Zero deletion (`rm_guard`), zero Git commands, zero broad NFS scans, zero `/data2`/`/home` writes.

## Scientific Motivation (Why This Is the Last Missing Piece of `G2`)
1. `result_bs3_slots_probe.md` just proved two decisive facts:
   - `BS3`'s **`SE(3)` structured slots + `RΣRᵀ` covariance + transported belief fusion** is a huge win (`-51.12%` physical viewpoint-change 3D error, `+20.04 pp` cross-view ID, `4.55%` empty FPR).
   - **BUT** predicting `<1%` micro-object boxes from geometry-only `Arm C` (`DA3`) + a scratch 3-conv CNN + 31 unconstrained slots gets only `1.37%` micro-recall because `DA3` has no open-vocabulary VL semantics and global slots average out tiny `2–4 px` targets!
2. Meanwhile, `Qwen3.5-9B` (`m544_full_weights` / base `Qwen3.5-9B`) ALREADY lives INSIDE our single end-to-end `Spatial-V2` checkpoint! Its **`visual` ViT (native dynamic resolution, e.g., `560×560` or `672×672` pre-merge `40×40` / `48×48` patches!)** + **text embedding / early LM fusion** already knows open-vocabulary object semantics AND fine spatial layout!
3. And we ALREADY have **`stage1b_mask_targets/`** (`7,170` zero-leak eroded masklets + verified empty hard-negatives across `233` K1 train captures: `192` train rooms / `22` room-disjoint `train_dev` rooms; `40%` `<1%` micro-positives, `30%` empty hard-negatives, `30%` ordinary positives; pixel-aligned `28×28` eroded masklets + `56×56` coarse masks!).

## Architecture & Fast-Falsification Probe (`work_qwen_micro_grounder/`)
1. **Build `QwenMicroGrounder` (100% Differentiable, Single-Checkpoint Native Head):**
   - **Backbone (In-Checkpoint ONLY, ZERO External Detectors):** Extract **pre-merge high-resolution `Qwen3.5` visual patch features** (e.g., at `560×560` or `672×672` -> `stride 14` = `40×40` or `48×48` fine grid BEFORE 2×2 token merge! Check exact patch size & pre-merge tensor in `m544_full_weights` `Qwen3_5VisionModel`!) + fuse via lightweight FPN with a **shallow stride-4/7 `HighResRGBStem`** (`112×112` / `80×80` edge/color detail)!
   - **Text Conditioning:** Encode the referring query using **`Qwen3.5`'s OWN text embedding / lightweight 2-layer cross-attention fusion** (frozen or LoRA/head-trained — zero external CLIP/BERT!).
   - **Dense Text-Conditioned Multiscale Spatial Localization Head (Replacing Unconstrained Global-Slot Box Regression!):**
     - Predicts a **dense focal localization heatmap** $P(\text{center} \mid u, v, q)$ + **dense FCOS-style `(l, t, r, b)` box offsets** at every spatial cell + a **global frame-level presence logit** $p_{\text{present}}(q)$ (explicitly trained with hard-negative empty-frame BCE + focal loss so empty frames are vetoed cleanly at `<= 5%` FPR!).
     - Extracts **differentiable top-K / soft-peak proposals** -> bilinear `grid_sample` `28×28` foreground masklet head supervised by `stage1b_mask_targets/` eroded `28×28` masklets (Dice + focal BCE) — directly seeding `GeoControlSlots` with exact high-res boxes + masks + presence!
   - Keep `Qwen3.5` vision backbone frozen (or cache pre-merge features ONCE for all `2,920` `stage1b_mask_targets` frames on GPU `7` — takes `<3 min`!) + optionally test unfreezing/LoRA on the last 2 visual blocks if frozen features saturate!
2. **Zero-Leak Room-Disjoint Train / Calib / Eval Protocol:**
   - Reuse the EXACT room-disjoint split from `stage1b_mask_targets/` (`192` train rooms split into `172` fit + `20` `thresh_calib` rooms for fixing the `<=5%` FPR threshold $\tau$; **`22` completely unseen `train_dev` rooms (`733` rows: `293` `<1%` micro, `220` empty, `220` ordinary)** for final evaluation — NEVER touch `K1-heldout` or `DEV-MASK 117` during training/tuning!).
3. **Measure Exact `G2` Proxy Metrics + Latency Overhead on `2-28` GPU `7` (`vnice.sh`):**
   - `<1%` micro-positive box recall @ `IoU >= 0.50` and `IoU >= 0.70`, mean predicted box IoU, and `28×28` eroded mask Dice/IoU (compare directly against `G0 = 0.0%` and `BS3-DA3 = 1.37%` and `SAM 3 C2` `14%`!).
   - Ordinary (`1–5%`, `>5%`) box recall @ `IoU >= 0.50` / `0.70` and mask IoU.
   - Empty-frame FPR at `thresh_calib`-fixed threshold (`<= 5%` bar) + presence AUROC (compare vs `C2` `SAM 3` LoRA `88.3%` AUROC / `5%` FPR `60.6%` TPR!).
   - Head param count, batch-1 inference latency (`ms`), and VRAM (`MiB`), PLUS verify `action_loss`-only gradient flow + zero external imports (`pytest work_qwen_micro_grounder/test_micro_grounder.py`).
4. **Write Report:** `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_qwen_micro_grounder.md` with exact tables, ablation of resolution/pre-merge features, and clear **PROMOTE / ITERATE / KILL** verdict for folding into `Spatial-V2` `Stage-1B/2`!
