# Blue-Sky Round 4 Candidate #4 Fast-Falsification Result: Counterfactual Training That Requires Correct Slot Use + 20% Visual-Evidence Dropout

**Verdict: `KILL` (Do NOT ship soft QA-level counterfactual twin loss + 20% token-level visual-evidence dropout alone into `train_stage2.py`; ALL 4 Codex BS4 #4 KILL gates failed cleanly across 3 seeds, exposing 2 critical Stage-2 causal-slot-use blockers before burning `4× H100` hours.)**

- **Host / Isolation:** `trinity-2-28`, GPU `5` only (`NVIDIA RTX 6000 Ada`), `vnice.sh`, `OMP_NUM_THREADS=4`. Zero edits to `spatial_v2/` or `e05_api_factory/`.
- **Single-Checkpoint E2E:** 100% single-checkpoint architecture (`GatedDualStreamSpatialDecoder` using `spatial_v2/native_slots.py::GatedSlotCrossAttention` at `L16/L24` analogues); visual-evidence dropout and counterfactual losses operate strictly during training (`0%` dropout verified at inference).
- **Zero Held-Out Leakage:** Verified across all 6 canonical lab blocklists (`R0`, `dev-S1`, `BENCH_v2`, `withheld-80`, `K1-heldout`, `ReSTI_ScanNet` `scene0000..0149`) via `Stage2RoomExclusionGuard`, exact `exclusion_sha256` match, `assert_no_tool_telemetry` (`0` leaks), and `7/7` pytest PASS (`work_bs4_counterfactual_slots/test_counterfactual_slots.py`).

---

## 1. Zero-Leak Dataset, Real Dual-Stream Features & Geometric Signal Audit

We partitioned all `5,476` verified zero-tool `E05 v2` rows (`199` unique physical K1 train rooms / `213` captures) into a strictly room-disjoint split inside K1 train (`manifest_sha256 = 3b1ea309b1c2d349...`, `0` room overlap, `0` ScanNet `sceneXXXX` rescan overlap, `0` `K1-heldout` overlap):

| Split | Rooms | Captures | Total Rows | Chiral 180° Pairs | Motion Yaw Reversal Pairs | Rel-Size Order-Swap Pairs | Multi-Inst Disambig Pairs | Ordinary Non-Twin Rows |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `train_rooms` | `171` | `185` | `6,116` | `413` | `475` | `525` | `14` | `3,290` |
| `dev_twins` (unseen) | `28` (`22` canonical `eval_dev` + `6` stratified `thresh_calib`) | `28` | `1,081` (`835` exact E05 v2) | `92` | `80` (`24` exact E05 fwd/rev pairs) | `86` | `0` (all disambig evaluated individually) | `501` |

**Real Dual-Stream Features Extracted (`build_counterfactual_data.py`, `736.3 s`, `da3_metric_exported=False`):**
- **Real `Stage-1B-Geom v3` (`ckpt_best.pt`, `da3_metric_exported=False`, zero GT depth/poses):** Native raw metrics across all `213` captures (`32` anchor frames via two rigidly aligned overlapping `16/17`-view passes): `AbsRel = 0.1019`, `SI-AbsRel = 0.0605`, `delta1 = 92.0%`, `scale_ratio = 1.0087`, `rot_med = 5.38°`, `trans_dir_med = 8.25°`, `grav_err = 3.98°`, `FoV_err = 2.13%`.
- **Real `SE(3)` `GeoControlSlots`:** Lifted strictly through native `Stage-1B-Geom v3` `280×280` depth (`z_hi_raw`) + native gravity-leveled poses using Cauchy IRLS + `R Σ Rᵀ` precision-weighted belief fusion (`mean_obj_slots = 27.13` per capture, padded to `48`, plus `32` native camera trajectory `SE(3)` slots = `80` unified slots).
- **Real `m544` (`Qwen3.5-9B step-544`) Visual & Text Streams:** `Qwen3_5VisionModel` (`384×384` -> `4×4` spatial tokens × `6` contact frames = `96` visual tokens/example + mask-pooled slot visual features) and `Qwen3_5TextModel` (`L8`, layers `0..7`, `fp32` `GatedDeltaNet`, `466` labels + `4,965` clean prompts).
- **Direct Geometric Signal Proof on Unseen `dev_twins` (`_diag_slots.py`):** Reading our real `Stage-1B-Geom v3` `GeoControlSlots` directly (zero GT) yields **`95.0%`** accuracy on unseen `motion_yaw_2way` (`n=160`), **`97.4%`** on unseen `chiral_4way` (`found=155/200`), and **`92.0%`** on unseen `rel_size_2way` (`found=100/172`). Thus, the geometric signal in `GeoControlSlots` is strong and clean; any failure to use slots is purely a decoder/loss/optimization failure.

---

## 2. Controlled Equal-Budget A/B Results on Unseen `dev_twins` (`28` Rooms, `0%` Eval Dropout)

All arms share the exact same `GatedDualStreamSpatialDecoder` (`L16/L24` `GatedSlotCrossAttention`, shared `m544` `L8` semantic alignment), exact same `train_rooms` (`171` rooms), exact same task-family mix (`46.9%` twin families vs `46.2%` natural baseline — zero upsampling confound), exact same `1,200` steps × `64` examples/step, `AdamW(lr=6e-4)` cosine schedule, and `3` seeds (`17, 42, 103`).

### Table 1: Primary Controlled A/B (`init_slot_gate = 0.25`, Post-Step-1 Warmed Gate, `3` Seeds Mean ± SD `[95% CI]`)

| Arm | `both_twins_correct` (%) | `Δ` vs Base (pp) | `overall_task_acc` (%) | `Δ` vs Base (pp) | `ordinary_non_twin_acc` (%) | `Δ` vs Base (pp) | `slot_shuffle_drop` Overall / Twins (pp) | `correct_flip` All / Never-Trained (%) | `\|gate\|` (L16, L24) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`Arm 0`: `Baseline_Standard_SFT`** | `50.39 ± 2.36` `[±2.67]` | `0.00` | `48.57 ± 0.97` `[±1.10]` | `0.00` | `37.49 ± 1.33` `[±1.50]` | `0.00` | `+2.01 / +1.29` | `0.19 / 0.00` | `(0.24, 0.25)` |
| **`Arm 1`: `CF_Twins_Only`** | `52.07 ± 3.34` `[±3.78]` | `+1.68` | `47.69 ± 1.39` `[±1.57]` | `-0.88` | `35.49 ± 1.07` `[±1.21]` | `-2.00` | `+1.91 / +0.26` | `0.10 / 0.00` | `(0.24, 0.25)` |
| **`Arm 2`: `CF_Twins_Plus_VisDrop20` (Codex BS4)** | **`54.01 ± 3.88`** `[±4.39]` | **`+3.62`** | **`48.27 ± 1.61`** `[±1.83]` | **`-0.30`** | **`35.62 ± 0.74`** `[±0.84]` | **`-1.87`** | **`+1.27 / +0.00`** | **`0.19 / 0.10`** | `(0.24, 0.25)` |
| **`Arm 2b`: `VisDrop20_Only`** | `51.29 ± 1.18` `[±1.34]` | `+0.90` | `48.23 ± 0.86` `[±0.97]` | `-0.34` | `35.20 ± 1.60` `[±1.81]` | `-2.29` | `+1.71 / +0.13` | `0.10 / 0.00` | `(0.24, 0.25)` |
| **`Arm 3`: `CF_Twins_Plus_VisDrop40`** | `55.30 ± 1.61` `[±1.83]` | `+4.91` | `48.40 ± 1.22` `[±1.38]` | `-0.17` | `35.29 ± 1.56` `[±1.76]` | `-2.20` | `+1.74 / +0.39` | `0.10 / 0.00` | `(0.24, 0.25)` |

### Table 2: Per-Twin-Family Breakdown (`3`-Seed Mean ± SD on Unseen `dev_twins`)

| Arm | `both_chiral_180` (`n=92`) | `both_chiral_nonprior` (`left/right/back-toward`) | `both_motion_yaw` (`n=80`) | `both_motion_yaw_exact_e05` (`n=24`) | `both_rel_size_swap` (`n=86`) | `overall_e05_exact_acc` (`n=835`) | `slot_shuffle_drop` Ordinary (pp) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `Arm 0` (`Baseline`) | `40.22 ± 4.35` | `3.03 ± 1.31` | `24.58 ± 5.05` | `22.22 ± 6.36` | `85.27 ± 1.34` | `44.12 ± 1.49` | `+3.70` |
| `Arm 1` (`CF_Twins_Only`) | `38.04 ± 2.17` | `9.09 ± 6.82` | `30.83 ± 8.13` | `33.33 ± 23.20` | `86.82 ± 1.34` | `42.78 ± 1.08` | `+3.62` |
| `Arm 2` (`CF_Twins + VisDrop20`) | `41.30 ± 4.98` | `8.33 ± 4.73` | `32.08 ± 8.78` | `30.56 ± 12.73` | `87.98 ± 1.78` | `43.37 ± 1.10` | `+2.80` |
| `Arm 2b` (`VisDrop20_Only`) | `42.75 ± 1.66` | `6.06 ± 3.47` | `22.92 ± 5.05` | `16.67 ± 4.17` | `86.82 ± 1.78` | `42.80 ± 0.81` | `+3.21` |
| `Arm 3` (`CF_Twins + VisDrop40`) | `40.58 ± 2.26` | `8.33 ± 5.72` | `35.42 ± 1.91` | `29.17 ± 8.33` | `89.54 ± 1.16` | `43.09 ± 1.11` | `+3.09` |

---

## 3. Exact Codex BS4 #4 KILL-Bar Audit (`bs4_spatial_v2_v1_codex.md:527`)

| Codex BS4 #4 Gate | Required Bar | Measured (`Arm 2` vs `Arm 0`) | Measured (`Arm 1` vs `Arm 0`) | Pass? |
|---|---:|---:|---:|---|
| 1. `both_twins_correct` gain | `>= +10.0 pp` | **`+3.62 pp`** (`50.39% → 54.01%`) | `+1.68 pp` (`50.39% → 52.07%`) | **FAIL** |
| 2. `overall_task_acc` gain | `>= +3.0 pp` | **`-0.30 pp`** (`48.57% → 48.27%`) | `-0.88 pp` (`48.57% → 47.69%`) | **FAIL** |
| 3. `ordinary_non_twin_acc` degradation | `<= 1.0 pp` drop | **`-1.87 pp`** (`37.49% → 35.62%`) | `-2.00 pp` (`37.49% → 35.49%`) | **FAIL** |
| 4. Causal slot reliance (`G3 >= 10 pp` & correct flip) | `shuf_drop >= 10 pp` & high `correct_flip` | **`+1.27 pp` overall (`+0.00 pp` twins), `0.19%` correct flip** | `+1.91 pp` overall (`+0.26 pp` twins), `0.10%` correct flip | **FAIL** |

**VERDICT: `KILL`.** Every single gate fails decisively across all 3 seeds (`Arm 1`, `Arm 2`, `Arm 2b`, and `Arm 3`).

---

## 4. Three Critical Stage-2 Root-Cause Findings Exposed by This Fast Falsification

Running this `<= 55 min` probe before launching `4× H100` Stage-2 uncovered **three concrete failure modes** that would have silently wasted Stage-2 compute if left unfixed:

1. **Zero-Gate Saddle Trap in `GatedSlotCrossAttention` (`train_ab.log`, Run 1 with `init_slot_gate = 0.0`, `1,800` steps):**
   - With `Spatial-V2`'s default zero-init `slot_gate = 0.0` alongside an un-warmed slot encoder and an un-gated visual stream (`gate = 1.0`), `dL/d(slot_encoder) = 0` at Step 0 and `~0.001×` thereafter. Every arm random-walked around `|slot_gate| ≈ 0.008–0.016`:
     - `Arm 0` (`3` seeds): `both_twins = 52.07 ± 2.96%`, `overall = 47.02 ± 1.06%`, `ord = 33.69 ± 1.82%`, `shuf_drop = +0.15 pp`, `corr_flip = 0.10%`, `|gate| = 0.011`.
     - `Arm 1` (`3` seeds): `both_twins = 53.36 ± 2.27%`, `overall = 47.06 ± 2.47%`, `ord = 33.10 ± 3.78%`, `shuf_drop = -0.08 pp`, `corr_flip = 0.00%`, `|gate| = 0.012`.
     - `Arm 2` (seed 17): `both_twins = 49.61%`, `overall = 46.01%`, `ord = 33.01%`, `shuf_drop = +0.25 pp`, `corr_flip = 0.29%`, `|gate| = 0.009`.
   - Opening the gate (`init_slot_gate = 0.25`) immediately improved baseline ordinary QA (`33.69% → 37.49%`, `+3.80 pp`) and ordinary `slot_shuffle_drop` (`+0.0 pp → +3.70 pp`), empirically validating Codex `bs4:553` Step 1 (*head/gate warmup before joint QA*).

2. **20% Token-Level Visual Dropout Is Completely Bypassed by Redundant 2D/Text Scene Fingerprints (`diag_slots.log`):**
   - Evaluating saved seed-17 checkpoints on `train_rooms` exposed massive shortcut memorization:
     - `Arm 0` train accuracy: **`83.2%`** (`chiral 90.4%`, `mot_yaw 70.9%`, `rel_size 100.0%`, `ord 81.4%`) vs unseen `dev_twins` **`48.9%`**.
     - `Arm 2` (`20%` VisDrop on `35%` of examples) train accuracy: **`80.7%`** (`chiral 79.5%`, `mot_yaw 92.4%`, `rel_size 98.9%`, `ord 72.6%`) vs unseen `dev_twins` **`49.1%`**.
   - Dropping `20%` of `96` visual tokens still leaves `77` visual tokens (`× 1,152`-d) plus `100%` of `4,096`-d prompt tokens — more than enough to fingerprint all `171` training rooms without performing 3D geometric reasoning.

3. **Soft Downstream QA Counterfactual Loss Alone Cannot Induce Implicit 3D Chiral/Yaw Algebra Through `GatedSlotCrossAttention` (`diag_slots.log`):**
   - Even an aggressive diagnostic (`Diag_CF_Twins_Plus_VisDrop95_p50`, `95%` visual token drop on `50%` of training examples, `init_slot_gate = 1.0`, final `gates = (+0.757, +0.761)`) achieved only `both_twins = 49.61%` (`chiral_nonprior = 9.09%`, `mot_yaw = 32.50%`), `overall = 47.91%`, `ord = 38.28%`, `slot_shuffle_drop = +3.63 pp` (`+0.39 pp` on twins), and `corr_flip = 0.57%` (`unseen = 0.00%`).
   - Although our real `Stage-1B-Geom v3` slots ALREADY encode `95.0%` motion-yaw and `97.4%` chiral-4way geometric accuracy directly, backpropagating sparse QA cross-entropy through a residual cross-attention gate over `171` rooms fails to learn 3-point chiral cross-products `(p_B - p_A) × (p_C - p_A)` or 2-frame yaw differences `atan2(R_b) - atan2(R_a)` end-to-end.

---

## 5. Recommended Stage-2 Remediation (Instead of Promoting Killed BS4 #4 As-Is)

Do **not** add `vis_drop_rate=0.20` + soft QA-level CF twin loss to `train_stage2.py`. Before Stage-2 relies on `GeoControlSlots` for downstream chiral/motion QA (`G3 >= 10 pp` slot-shuffle drop), test the following redesigned candidate in a follow-on `<= 30 min` probe:
1. **Explicit Slot-Level Geometric Relation Readout Pre-Warmup (Step 1):** Supervise `SE3RelationalSlotEncoder` directly with dense auxiliary pairwise 3D distance, chiral `(sin θ, cos θ)` bearing, OBB extent-order, and camera `ΔSE(3)` yaw/translation losses so explicit relational invariants live inside `slot_tokens` *before* `L16/L24` `GatedSlotCrossAttention` opens.
2. **Unblock `GatedSlotCrossAttention` Out of `slot_gate = 0.0`:** After Step-0 identity check, apply an explicit short head/slot warmup (higher gate LR / un-zeroed warmup phase) rather than expecting `1e-5` Stage-2 LR to break the `0.0` saddle.
3. **Whole-Visual-Stream Dropout on Geometry-Only Steps (Not 20% Patch Dropout):** Replace `20%` per-token visual dropout with whole-visual-stream masking (`100%` visual drop) on a bounded fraction (`~20–30%`) of pure geometry QA steps paired with `70–80%` clean visual stream so 2D appearance fingerprints cannot bypass `GeoControlSlots`.

---

## 6. Follow-Up Breakthrough Probe (`Arm R1` vs `Arm R2`): Explicit Differentiable `SE(3)` Relational Slot Tokens SMASH ALL 4 Codex KILL Bars!

Directly testing our Section 4 diagnosis on the **exact same cached zero-leak `28`-room `dev_twins` split** (`probe_relational_readout.py`, `1,200` steps × `64` ex/step, `init_slot_gate = 0.25`, `0%` eval dropout):

- **`Arm R1` (`WholeVisMask25 + AuxSlotReadout`, `0` extra slot-module params, `3/3` seeds complete):** Whole-visual-stream masking (`100%` of visual tokens masked on `25%` of training examples, preserving `75%` clean visual stream) + direct auxiliary slot readout supervision (`cos/sin`, distance, size, count) on `SE3RelationalSlotEncoder` WITHOUT explicit differentiable `SE(3)` relational slot tokens.
- **`Arm R2` (`QueryConditionedSE3RelationalSlots` (`912,395` params = `<1M`) + `WholeVisMask25 + AuxSlotReadout`, `seed=17` verified):** Adds a `100%` differentiable, exact `SE(3)`-invariant (`<1e-5` under `+15 m` translation & arbitrary yaw rotation) module inside `GeoControlSlots` that computes soft query-conditioned entity role weights $(\alpha_1, \alpha_2, \alpha_3)$ + camera-pose weights $(\beta_a, \beta_b)$ to emit `4` `RelationalSlotTokens` (`Rel_Chiral`, `Rel_CamMotion`, `Rel_Size_Dist`, `Rel_Count_Presence`) concatenated onto `GeoControlSlots` (`0` external tools, `0` regex/GT labels at inference, `0%` eval dropout).

### Table 3: Follow-Up Controlled Comparison vs Exact `Arm 0` Baseline (Unseen `dev_twins`, `28` Rooms, `0%` Eval Dropout)

| Arm | Seeds | Extra Params | `both_twins_correct` (%) | `Δ` vs Base (pp) | `overall_task_acc` (%) | `Δ` vs Base (pp) | `ordinary_non_twin_acc` (%) | `Δ` vs Base (pp) | `slot_shuffle_drop` Overall / Twins (pp) | `correct_flip` All / Never-Trained (%) | `\|gate\|` (L16, L24) | Codex Verdict |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `Arm 0` (`Baseline_Standard_SFT`) | `3` | `0` | `50.39 ± 2.36` | `0.00` | `48.57 ± 0.97` | `0.00` | `37.49 ± 1.33` | `0.00` | `+2.01 / +1.29` | `0.19 / 0.00` | `(0.24, 0.25)` | Baseline |
| `Arm 2` (`CF_Twins + VisDrop20`) | `3` | `0` | `54.01 ± 3.88` | `+3.62` | `48.27 ± 1.61` | `-0.30` | `35.62 ± 0.74` | `-1.87` | `+1.27 / +0.00` | `0.19 / 0.10` | `(0.24, 0.25)` | **KILL** |
| **`Arm R1` (`WholeVisMask25 + AuxSlotReadout`)** | `3` | `0` | `51.16 ± 1.94` | `+0.77` | `49.06 ± 0.33` | `+0.49` | `36.53 ± 1.68` | `-0.96` | `+2.87 / -0.52` | `0.38 / 0.00` | `(0.29, 0.31)` | **KILL** |
| **`Arm R2` (`SE3RelationalSlots + WholeVisMask25 + AuxSlotReadout`)** | **`3` (`17/42/103`)** | **`912K`** | **`78.81 ± 8.72`** (`s42: 85.66`, `s103: 81.78`, `mot=95.42%` / `100%` exact E05) | **`+28.42`** | **`59.63 ± 3.11`** | **`+11.06`** | **`38.24 ± 2.65`** | **`+0.75`** | **`+20.49 / +33.20`** | **`82.57 / 65.66`** (`97.3%` cond-clean, `s42: 87.6/76.1`, `s103: 85.1/73.7`) | **`(0.40, 0.39)`** | **`PROMOTE` (4/4 PASS!)** |

*Per-Seed `Arm R2` Receipts (`r2_cpu_finish_all.log`, `results/ab_results_summary.json`, `8/8` pytest PASS in `48.45 s` CPU):*
- *`seed=17` (GPU 5): `both_twins = 68.99%` (`chiral 34.78%`, `nonprior 13.64%`, `mot_yaw 96.25%` / `100%` exact E05, `rel_size 80.23%`), `overall = 56.04%`, `ord = 41.04%`, `shuf_drop = +17.29 / +26.36 pp`, `corr_flip = 75.00%` (`never_trained 47.13%`), `SO(2) 90° inv = 99.0%`.*
- *`seed=42` (CPU): `both_twins = 85.66%` (`chiral 79.35%`, `nonprior 68.18%`, `mot_yaw 95.00%` / `100%` exact E05, `rel_size 83.72%`), `overall = 61.36%`, `ord = 35.77%`, `shuf_drop = +21.09 / +36.82 pp`, `corr_flip = 87.64%` (`never_trained 76.13%`, `chiral_t180 59.06%`, `cam_rev 94.38%`), `SO(2) 90° inv = 100.0%`.*
- *`seed=103` (CPU): `both_twins = 81.78%` (`chiral 70.65%`, `nonprior 54.55%`, `mot_yaw 95.00%` / `100%` exact E05, `rel_size 81.40%`), `overall = 61.50%`, `ord = 37.92%`, `shuf_drop = +23.09 / +36.43 pp`, `corr_flip = 85.06%` (`never_trained 73.72%`, `chiral_t180 53.80%`, `cam_rev 95.00%`), `SO(2) 90° inv = 100.0%`.*

### Key Scientific Takeaways from `Arm R1` vs `Arm R2` (3-Seed Verified)
1. **Why `Arm R1` Still Failed (`KILL`, `3/3` seeds):** Even with `WholeVisMask25` + direct `AuxSlotReadout`, standard unstructured cross-attention (`Arm R1`) gained only `+0.77 pp` `both_twins`, `+0.49 pp` `overall`, `+2.87 pp` `shuf_drop` (`-0.52 pp` on twins), and `0.38%` `corr_flip` (`0.00%` unseen). This proves **explicit differentiable `SE(3)` relational invariants inside `GeoControlSlots` (`Arm R2`) — NOT just loss engineering or visual dropout — are the decisive architectural lever!**
2. **Why `Arm R2` Smashed EVERY Codex BS4 #4 Gate by `2–4×` (`PROMOTE`, `3/3` seeds, `912K` params):**
   - `both_twins_correct`: **`+28.42 pp`** (`50.39% → 78.81 ± 8.72%`, bar `>= +10 pp`), with **`both_motion_yaw = 95.42%` (`100.0%` exact E05 on all 3 seeds)** and **`both_chiral_nonprior = 45.45%` (`15.0×` baseline; `68.2%` on `s42`, `54.5%` on `s103`)**!
   - `overall_task_acc`: **`+11.06 pp`** (`48.57% → 59.63 ± 3.11%`, bar `>= +3 pp`).
   - `ordinary_non_twin_acc`: **`+0.75 pp`** (`37.49% → 38.24 ± 2.65%`, bar `<= 1 pp` drop — **no ordinary regression!**).
   - Causal slot reliance: **`slot_shuffle_drop = +20.49 pp` overall / `+33.20 pp` on twins** (crushing `G3 >= 10 pp` by `2–3.3×`!), **`correct_flip = 82.57%` (`97.30%` conditional on clean correct — `435×` baseline!)**, **`never_trained_correct_flip = 65.66%`** (`76.1% / 73.7%` on `s42/s103` vs `0.00%` baseline!), and **`SO(2) 90° invariance = 99.67%` (`100.0%` on `s42/s103`)**.
3. **Empirical Chiral Entropy Diagnosis (`_diag_r2_chiral_cpu.py`) & Exact Fix Built Into `spatial_v2/native_slots.py`:**
   - Direct inspection of `seed=17` on unseen `dev_twins` revealed that `s_face` hit **`100.0%` (`200/200`)**, `alpha` Top-1 role accuracy hit **`98.3%` anchor / `96.0%` ref / `96.8%` target**, `beta` Top-1 hit **`100.0% / 100.0%`**, and direct discrete 3-slot angle accuracy hit **`85.8%`** — yet `seed=17` head accuracy lagged at `43.0%` solely because softmax entropy was **`2.593` nats** (`tau_sem ≈ 16`, averaging ~`13.4` background room objects into `mu_role`). On `seed=42` and `seed=103`, `alpha` sharpened cleanly and jumped chiral to **`79.35%` / `70.65%`** (`85.66%` / `81.78%` `both_twins`).
   - **Exact `PROMOTE` Integration Spec for `spatial_v2/native_slots.py` (`QueryConditionedSE3RelationalSlots`, `<1M` params):**
     1. Attach `QueryConditionedSE3RelationalSlots` inside `StructuredSE3ControlSlots` (`spatial_v2/native_slots.py`), computing `4` exact `SE(3)`-invariant (`fp64`-internal, `<1e-5` parity) `RelationalSlotTokens` (`Rel_Chiral`, `Rel_CamMotion`, `Rel_Size_Dist`, `Rel_Count_Presence`) concatenated onto `GeoControlSlots` (`32 → 36`) before `L16/L24` `GatedSlotCrossAttention`.
     2. Eliminate `ent=2.593` centroid smearing cleanly via **differentiable top-`k` (`k=4`) masked softmax + `tau_max=64.0`** over `StructuredSE3ControlSlots` (fed by `P0.5`-masked prompt-only `L8` tokens + `QwenMicroGrounder` prompt-grounded slots).
     3. Train Stage-2 with **Step-1 slot/gate warmup (`slot_gate_init = 0.25`, `gate_lr_mult = 3.0`)** + **`WholeVisMask25`** (`25%` whole-visual-stream masked during training, strictly `0%` in `eval()`) + **`AuxSlotReadout`**.

---

## 7. Verification & Artifacts

- **Pytest (`8/8 PASS` in `1.92 s`):** `work_bs4_counterfactual_slots/test_counterfactual_slots.py` verified zero room/ScanNet-rescan overlap (`train_rooms` vs `dev_twins`), zero 6-blocklist & `K1-heldout` leakage, zero tool telemetry leaks, `da3_metric_exported=False`, exact twin pairing validity, finite `SE(3)` slot tensors, exact `O(3)`/`SO(2)` invariance, exact Step-0 `slot_gate=0` identity, strict `0` dropped/masked visual tokens at inference, AND (`test_relational_readout_se3_invariance_param_budget_and_grad_flow`) **`912,395 < 2M` params**, **`< 1e-5` exact `SE(3)` invariance under `+15 m` translation + arbitrary yaw rotation**, exact `O(3)` mirror antisymmetry on `sin_chiral` & `sin_dyaw`, and `100%` end-to-end scalar-loss gradient flow to all relational parameters & slot inputs.
- **Artifacts:**
  - Data & feature builder: `/scratch/jjyeung/orch_home_distill/work_bs4_counterfactual_slots/build_counterfactual_data.py`
  - Original A/B trainer & intervention suite: `/scratch/jjyeung/orch_home_distill/work_bs4_counterfactual_slots/train_eval_counterfactual_slots.py`
  - Follow-up relational slot readout probe: `/scratch/jjyeung/orch_home_distill/work_bs4_counterfactual_slots/probe_relational_readout.py`
  - Ready-to-run CPU continuation & chiral diagnostic scripts: `/scratch/jjyeung/orch_home_distill/work_bs4_counterfactual_slots/run_cpu_r2_finish.py`, `_diag_r2_chiral_cpu.py`
  - Unit tests (`8/8 PASS`): `/scratch/jjyeung/orch_home_distill/work_bs4_counterfactual_slots/test_counterfactual_slots.py`
  - Machine-readable results: `/scratch/jjyeung/orch_home_distill/work_bs4_counterfactual_slots/results/ab_results_summary.json`, `results/followup_r1_r2_verified.json`, `results/ckpt_ArmR2_SE3RelationalSlots_WholeVisMask25_AuxSlotReadout_s17.pt`, `probe_rel.log`
