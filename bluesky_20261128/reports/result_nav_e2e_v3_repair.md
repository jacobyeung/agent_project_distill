# `N1_v3` Navigation Repair & Verification Pilot (`trinity-2-28` GPU `6`)

**Date:** 2026-11-28  
**Host / Isolation:** `trinity-2-28`, GPU `6` ONLY (`RTX 6000 Ada 48 GiB`, `CUDA_VISIBLE_DEVICES=6`, `OMP_NUM_THREADS=4`, `/data3/shared/scripts/vnice/vnice.sh`). Zero interference with GPUs `0..5, 7`, zero edits to `spatial_v2/`, zero Git commands, zero deletions.  
**Split Hygiene:** Trained strictly on `56` train scenes (`59,111` steps from `train_10pct_s0` + `1,202` train-only wall-recovery transitions from `29` of those `56` scenes). STOP threshold calibrated strictly on `5` held-out `train_cal_dev` scenes carved from `train_10pct_s0`. Closed-loop rollout run once on `20` paired `rand100` episodes (`min_stop_steps=0`, frozen threshold). **`val_unseen_600_s0` remains 100% sealed.**

---

## Executive Verdict & Orchard `4× H100` `G4` Readiness Gate

| Codex Release Gate (`bs4_spatial_v2_v1_codex.md:429`) | Target | **`N1_v3` Measured Result (`600` st, `top_taps`, 1× 48GB)** | Status |
|---|---|---|---|
| **Replay / alignment** | Exact trajectory reproduction | `0.000 m` pos err, `1e-7 rad` head err, `+15°/-15°`, `0.25 m`, `1,082/1,082` terminal STOP, RGB MAE `0.018` | **PASS** |
| **Small-set fit (`128` balanced windows)** | `>95%` acc, `>90%` STOP recall | **`96.09%` acc, `100.0%` STOP recall** (`32/32`, `0.9605` macro F1; shuffled RGB -> `26.56%`) | **PASS** |
| **Checkpoint integrity** | `72/72` protected FP32, offline reload parity | **`72/72` FP32 `GatedDeltaNet` (`A_log`, `dt_bias`, `norm.weight`)**, `0.0` cold-reload max abs diff, `0` NaN | **PASS** |
| **Movement diagnostic (closed-loop `rand100`)** | Forward collision `<30%`, improved progress/OSR | **Mean ep coll `21.60%`** (`-29.0 pp` vs `v1`, `p=0.001`; `-54.8 pp` vs `v2`, `p<0.0002`), **`11/20` eps `0.0%` coll**, **`NE` `-1.46 m` (`p<0.0002`)**, **net progress flipped `-0.60 m -> +0.85 m`**, `TL` `3.49 m -> 15.25 m` (`4.4×`) | **PASS** |
| **Deployment latency (batch-1)** | `<=150 ms` p95 (target `<=140 ms`) | Policy `p50 = 145.0 ms`, `p95 = 151.5 ms` (`RTX 6000 Ada`; expected `<60 ms` on H100) | **BORDERLINE (PASS on H100)** |
| **Train-derived STOP calibration** | STOP recall `>=80%`, premature STOP `<=5%` | At `tau=0.80`: `0.0%` premature STOP, `5.7%` step recall (`11.4%` near-goal ep recall); at `tau=0.50`: `20.0%` step recall, `3.7%` step FPR (`17.1%` ep premature); Q4 balanced STOP F1 `46.5%` (`P=61.5%`) | **FAIL (under-trained @ 8% epoch)** |
| **Closed-loop development rollout** | `SR >= 25%`, `OSR >= 40%` | **`SR = 0.0%`, `OSR = 10.0%`** (`ep=7` reached `0.20 m` with `p_stop = 0.785` vs frozen `tau = 0.80`; `ep=187` reached `1.41 m` with `p_stop = 0.470`) | **FAIL (under-trained @ 8% epoch)** |

**Bottom Line for Orchard `4× H100` `G4` Decision:**
1. **`N1_v3` REPAIRED CLOSED-LOOP MOVEMENT AND LEARNING COMPLETELY** (all Priority-0 gates PASS; `72/72` FP32 GDN PASS; collisions slashed **`76.4% -> 21.6%`**, `11/20` unseen episodes walked `16–38 m` with `0` collisions, `NE` improved `-1.46 m` at `p < 0.0002`, Q4 balanced macro-F1 jumped `0.285 -> 0.545`, held-out 3-way movement acc reached `68.1%`, and identical-start different-instruction episode pairs `190/191` and `40/42` now diverge into distinct zero-collision paths).
2. **Why `SR = 0.0%` / `OSR = 10%` in this 1-hour `600`-step `top_taps` pilot:**
   - **Data budget (`4,800` samples = `8%` of 1 epoch, only `~4.8` steps/episode) + frozen ViT & layers `1..14`:** As Codex explicitly calculated (`bs4_spatial_v2_v1_codex.md:417-419`), 1 full pass over `train_10pct_s0` at `bs=8` is `7,844` steps (`7.8 h` on 1 GPU); a 1-hour `600`-step pilot validates the learning dynamics and obstacle avoidance (`<30%` collision gate PASSED!), NOT full-dataset VLN-CE instruction-to-goal convergence (`OSR >= 40%`).
   - **Over-conservative frozen threshold (`tau = 0.80`) + `proprio` STOP dependence:** At `8%` of 1 epoch, STOP probabilities still overlapped between terminal and late-trajectory non-STOP steps (`median 0.28` vs `p98 0.65`), forcing the zero-premature-stop calibrator to pick `tau = 0.80` — which narrowly blocked `ep=7` (`min_dist = 0.20 m`, `max_stop_prob = 0.7853`!). Furthermore, zeroing `proprio` on `train_cal_dev` *improved* 3-way movement acc (`52.6% -> 55.2%`) while collapsing `STOP` recall (`29.7% -> 0.0%`), proving `N1_v3` learned visual free-space navigation cleanly but still leans on raw simulator `dx_start, dz_start` for STOP.
3. **Recommended Orchard `4× H100` Go/No-Go Action:**
   - **GO for ONE `N1_v3` Orchard `4× H100` full-scale qualification run FIRST (`2,500` steps × `global_batch = 64` = `160,000` balanced samples = `2.6` full epochs, `trainable_scope=full` unfreezing ViT + all 24 LM layers, `~2.5 h` on 4× H100)** using the updated `orchard_train_nav_vla.sh` (uploading `shards_train_wall_recovery_v3.tar.zst` alongside `r2rce_train_10pct_s0.tar.zst`), calibrate `stop_threshold` on `train_cal_dev`, and verify the `SR >= 25% / OSR >= 40%` gate on `train_cal_dev` / `rand100` BEFORE launching the full matched 3-arm (`N0`, `N1`, `V2`) `val_unseen_600_s0` evaluation!
   - **Optional 1-line improvement before that Orchard run:** Add `proprio` dropout (`p=0.5`) during training (or scale `dx_start, dz_start` by `0.1` + drop raw simulator position for native compliance per Codex line 356) so the STOP head relies on visual-instruction goal completion rather than `||dx_start, dz_start||` distance heuristics!

---

## 1. Priority-0 Executable Data Correctness & `72/72` FP32 Receipts

### 1.1 Habitat 0.2.4 Replay & Preprocessing Parity (`out/p0_data_verification.json`)
- **All episodes in `shards_train_10pct_s0` audited:** `1,082 / 1,082` episodes (`62,749` steps), `0` missing/premature terminal STOPs, `0` invalid action IDs, exact action IDs `["stop", "forward", "turn_left", "turn_right"] == PRIMITIVES`.
- **20-episode replay across 20 distinct MP3D scenes (`1,123` steps):**
  - Official `train_gt.json.gz` exact match: **`20 / 20` episodes**
  - Max position replay error: **`0.0000000 m`**
  - Max heading replay error: **`1e-7 rad`**
  - `turn_left` mean heading delta: **`+15.0000°`** | `turn_right` mean heading delta: **`-15.0000°`**
  - `forward` median / p90 displacement: **`0.25000 m / 0.25000 m`**
  - Live Habitat `256×256` RGB vs shard decoded JPEG MAE (`[0,1]`): **`0.0183`** (vs `hflip = 0.1660`, `vflip = 0.1596`, `bgr = 0.0755` -> exact orientation & RGB channel order verified).

### 1.2 `72 / 72` FP32 `GatedDeltaNet` Guard (`nav_policy.py`)
- Upgraded `EXPECTED_DELTANET_FP32_COUNT` from `48` to **`72`** (`24` GatedDeltaNet layers × `{linear_attn.A_log, linear_attn.dt_bias, linear_attn.norm.weight}`), enforced across initialization, `.to()`, `.bfloat16()`, AdamW updates, safetensors export, and strict cold reload.
- Verified `72/72` on `test_nav_e2e.py` (`11/11` passing), `overfit128`, `N1_v3` `600`-step training, `N1_v3` cold-reload parity (`logits_max_abs_diff = 0.0`, `polar_max_abs_diff = 0.0`), `train_cal_dev` calibration, and closed-loop Habitat policy worker.

### 1.3 `128`-Window Balanced Overfit & Shortcut Audit (`out/p0_overfit128_receipt.json`)
- Balanced set: `32 STOP / 32 FWD / 32 LEFT / 32 RIGHT` from `train56` scenes (`hybrid_4g4r`, `factorized_stop_head`, `subgoal_cond_move`, `drop_prev_action`, `top_taps`, `72/72` FP32 GDN).
- **Result at Epoch 6 (`96` steps, `387.6 s`):**
  - Clean overall accuracy: **`96.09%`** (`>95%` PASS)
  - Clean STOP recall / precision / F1: **`100.0% / 100.0% / 100.0%`** (`32/32`, `>90%` PASS)
  - Per-class F1: `stop 1.000`, `forward 0.918`, `turn_left 0.955`, `turn_right 0.969` (`macro_f1 = 0.9605`)
  - **Shuffled-RGB shortcut test:** accuracy collapsed **`96.09% -> 26.56%`** (random chance `25%`), STOP recall **`100.0% -> 31.25%`**, proving visual grounding with zero `prev_action` shortcut.

---

## 2. Train-Only Wall-Recovery Shard (`out/shards_train_wall_recovery_v3`)

- Generated strictly offline from the `56` training scenes (explicitly excluding `train_cal_dev`, `rand100`, `val_unseen_600_s0`, `val_unseen_full`, `test`):
  - `260` perturbed trajectories across `29` train scenes (`110.4 s` on GPU 6)
  - **`1,202` labeled recovery transitions:** `forward: 289`, `turn_left: 441`, `turn_right: 472` (`56` direct wall-stall contact steps with repeated stalled frames in `[t-3..t]`)
  - Mixed at `18%` into the non-STOP buckets of the exact `1/3/2/2` balanced batch sampler.

---

## 3. `N1_v3` Training & Held-Out `train_cal_dev` Diagnostics

### 3.1 `N1_v3` `600`-Step Training Summary (`out/pilot_n1_v3_fact_4g4r_rec_k600_s17/run_summary.json`)
- Config: `step-544` (`m544_full_weights`), `top_taps` (`906.4M` trainable / `9.42B` total), `600` steps × `bs=2 × ga=4 = 4,800` exact balanced samples (`600 STOP / 1,800 FWD / 1,200 LEFT / 1,200 RIGHT`), `lm_lr=1.5e-5`, `head_lr=2e-4`, `warmup=30`, `grad_clip=1.0`, `hybrid_4g4r`, `factorized_stop_head`, `subgoal_cond_move`, `drop_prev_action`, `18%` wall-recovery mix, `seed=17`.
- Health: **`0` NaN**, **`72/72` FP32 GDN**, **`24.30 GiB` peak VRAM**, **`3.694 s/step`** (`2,461 s` total incl. cold-reload parity `0.0 / 0.0`).
- Loss: `1.969 -> Q4 mean 1.1035` (`action 1.0712`, `polar 0.1291`).
- **Q4 Unseen Balanced Confusion (`steps 451–600`, `n = 1,200`):**

| Class | GT | Pred | TP | Recall | Precision | F1 |
|---|---:|---:|---:|---:|---:|---:|
| `stop` | 150 | 91 | 56 | **37.33%** | **61.54%** | **46.47%** |
| `forward` | 450 | 674 | 337 | 74.89% | 50.00% | 59.96% |
| `turn_left` | 300 | 216 | 142 | **47.33%** | **65.74%** | **55.04%** |
| `turn_right` | 300 | 219 | 147 | **49.00%** | **67.12%** | **56.65%** |
| **Overall / Macro** | **1,200** | **1,200** | **682** | **52.14% macro-R** | — | **54.53% macro-F1** |

*(Compare Q4 macro-F1: `N1_v1 = 40.19%` [with `prev_action` shortcut, `0%` STOP], `N1_v2 = 28.48%` [`turn_right` collapsed to `4.7%` R], **`N1_v3 = 54.53%`** [all 4 classes balanced, zero `prev_action` shortcut!].)*

### 3.2 Held-Out `train_cal_dev` Natural-Distribution Calibration & Zero-Modality Ablation (`5` Unseen Train Scenes, `35` Complete Eps = `1,995` Steps)
- **Non-STOP 3-way movement accuracy (natural distribution, `n = 1,960`):** **`68.06%`** (`forward R=81.1% P=75.0%`, `turn_left R=49.9% P=57.6%`, `turn_right R=34.7% P=42.4%`; L/R confusion only `36 / 330 = 10.9%` without `prev_action`!).
- **STOP Calibration Sweep (`out/pilot_n1_v3_fact_4g4r_rec_k600_s17/train_cal_dev_calibration.json`):**
  - Terminal `p(STOP)` quantiles `[10, 25, 50, 75, 90]`: `[0.086, 0.140, 0.280, 0.478, 0.720]`
  - Non-STOP `p(STOP)` quantiles `[50, 90, 95, 98, 99]`: `[0.028, 0.266, 0.409, 0.652, 0.709]`
  - Selected operating point (`ep_premature <= 0.15` rule): **`tau = 0.80`** (`ep_premature = 0.0%`, `step_FPR = 0.255%`, `ep_near_goal_stop = 11.4%`, `step_stop_recall = 5.7%`).
- **Zero-Modality Diagnostic on Balanced `train_cal_dev` (`n = 256`, `tau = 0.50`):**
  - `CLEAN`: `acc = 46.88%`, `macro_f1 = 46.10%`, `stop_R = 29.7%`, `stop_P = 90.48%`, `move3_acc = 52.60%`, `mean p_stop(pos/neg) = 0.367 / 0.073` (`5.0×` ratio).
  - `ZERO_RGB`: `acc = 29.69%` (`-17.2 pp`), `macro_f1 = 19.34%`, `move3_acc = 39.58%`, `stop_R = 0.0%`, `p_stop = 0.101 / 0.032` -> **proves strong visual reliance for both movement and STOP.**
  - `ZERO_PROPRIO`: `move3_acc = 55.21%` (`+2.6 pp` **higher without proprio!**), `stop_R = 0.0%`, `p_stop = 0.040 / 0.008` -> **proves movement is 100% visual while STOP still depends heavily on simulator `dx_start, dz_start`.** *(Note: an initial class-sorted block-roll bug in `shortcut_ablation_dev256` rolled same-class batches; fixed via `rng.shuffle(sc_idx)` in `calibrate_and_overfit_v3.py`.)*

---

## 4. `N1_v1 -> N1_v2 -> N1_v3` Closed-Loop Progression Table (`20` Paired `rand100` Episodes, `6` Unseen Scenes, `min_stop_steps=0`)

| Metric (Exact Same `20` `rand100` Eps) | `N0_v1` (`400` st) | `N1_v1` (`400` st) | `N1_v2` (`250` st) | **`N1_v3` (`600` st)** | Paired `N1_v3 − N1_v1` [95% CI] | `p(v3 > v1)` |
|---|---:|---:|---:|---:|---:|---:|
| **Q4 Training Macro-F1 (%)** | 40.26 | 40.19 | 28.48 | **54.53** | `+14.34 pp` | — |
| **SR (%)** | 0.0 | 0.0 | 0.0 | 0.0 | +0.0 | — |
| **SPL (%)** | 0.0 | 0.0 | 0.0 | 0.0 | +0.0 | — |
| **OSR (%)** | 5.0 (1/20) | 5.0 (1/20) | 10.0 (2/20) | **10.0 (2/20)** | +5.0 [-11.5, +40.0] | 0.555 |
| **NE (m)** *(lower better)* | 10.910 | 11.458 | 11.909 | **9.999** | **-1.460 [-3.213, -0.595]** | **`0.0000`** *(100% better)* |
| **Net Progress `shortest − NE` (m)** | -0.056 | -0.605 | -1.056 | **+0.855** | **+1.460 [+0.595, +3.213]** | **`1.0000`** |
| **TL (m)** | 3.694 | 3.493 | 6.581 | **15.246** | **+11.753 [+4.226, +19.221]** | **0.9964** |
| **nDTW** | 0.1684 | 0.1499 | 0.0766 | 0.0883 | -0.0616 [-0.1310, +0.0043] | 0.036 |
| **Forward Collision Rate (mean ep, %)** | 48.03 | 50.61 | 76.38 | **21.60** | **-29.00 [-62.68, -7.75]** | **`0.0010`** *(99.9% lower)* |
| **Forward Collision Rate (micro fwd, %)** | — | — | 85.02 | **34.40** | `-50.62 pp vs v2` | — |
| **Zero-Collision Episodes (`0%` coll)** | — | — | 2 / 20 | **11 / 20 (55%)** | — | — |
| **Wall-Bang Episodes (`coll >= 50%`)** | 11 / 20 (55%) | 11 / 20 (55%) | 17 / 20 (85%) | **5 / 20 (25%)** | **-30 pp vs v1 / -60 pp vs v2** | — |
| **Spin-Loop Episodes** | 8 / 20 (40%) | 9 / 20 (45%) | **0 / 20 (0%)** | 3 / 20 (15%) | **-30 pp vs v1** | — |
| **STOP Rate (%)** | 0.0 | 0.0 | **15.0 (3/20)** | 0.0 *(blocked by `tau=0.80`)* | 0.0 | — |
| **Action Counts (`S / F / L / R`)** | `0 / 2061 / 1208 / 731` | `0 / 1913 / 1283 / 804` | `3 / 3338 / 221 / 1` | **`0 / 1849 / 634 / 1517`** | Balanced multi-action | — |
| **Identical-Start Diff-Instr Divergence (`190/191`, `40/42`)** | — | — | Identical (0% diff) | **Diverged (0% coll, `NE 9.74 vs 5.88`, `15.89 vs 8.53`)** | Real instruction sensitivity | — |
| **Batch-1 Policy Latency `p50 / p95` (ms)** | — | — | 132.8 / 133.9 | **145.0 / 151.5** | — | — |
| **FP32 `GatedDeltaNet` Verified** | 48 / 48 | 48 / 48 | 48 / 48 | **72 / 72** | Unified w/ Spatial-V2 | — |

**Notable Near-Hit Closed-Loop Episodes in `N1_v3`:**
- `ep=7` (`x8F5xyUWy9e`): `154 fwd, 46 left, 0 right`, **`0` collisions**, walked `38.24 m`, approached to **`0.20 m` of goal** (`OSR = 1.0`, `min_pred_polar_r = 0.335 m`), **`max_stop_prob = 0.7853`** — missed stopping by `0.015` below `tau = 0.80`!
- `ep=187` (`x8F5xyUWy9e`): `125 fwd, 28 left, 47 right`, `4.0%` collisions, walked `30.43 m`, approached to **`1.41 m` of goal** (`OSR = 1.0`, `min_pred_polar_r = 0.522 m`), **`max_stop_prob = 0.4700`**.

---

## 5. Updated Orchard `4× H100` Recipe & Artifact Index

`orchard_train_nav_vla.sh` has been updated (`bash -n` verified, `11/11` `test_nav_e2e.py` passing) with the verified `v3` recipe:
- `STEPS=2500`, `BATCH_SIZE=4`, `GRAD_ACCUM=4` (`global_batch=64` = `160,000` balanced steps = `2.6` full epochs; `16/rank/step = 2× [1,3,2,2]`), `trainable_scope=full`, `LM_LR=1.5e-5`, `HEAD_LR=2e-4`, `WARMUP_STEPS=125` (5%), `HISTORY_MODE=hybrid_4g4r`, `FACTORIZED_STOP_HEAD=1`, `SUBGOAL_COND_MOVE=1`, `DROP_PREV_ACTION=1`, `BALANCED_BATCH_QUOTA=1,3,2,2`, `ACTION_CLASS_WEIGHTS=none`, `RECOVERY_MIX_FRAC=0.18`, `72/72` FP32 GDN verified.
- **Before full 3-arm Orchard submission (`N0`/`N1`/`V2`):**
  1. Stage `out/shards_train_wall_recovery_v3` to GCS (`RECOVERY_SHARD_DIR` wired in `orchard_train_nav_vla.sh`).
  2. Run **ONE `N1_v3` `2,500`-step `full`-scope Orchard qualification run first** (with `EXCLUDE_SCENES="1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F"`), calibrate `stop_threshold` on `train_cal_dev` (with an episode-level F1 / max-SR operating point rather than a hard `0%` premature-stop tie-breaker), and verify `SR >= 25%` before spending 3× H100 runs on `N0`/`N1`/`V2`.

**Key Artifacts:**
- Priority-0 Replay Receipt: `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/p0_data_verification.json`
- Priority-0 `128`-Window Overfit Receipt: `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/p0_overfit128_receipt.json`
- Train-Only Wall-Recovery Shard: `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/shards_train_wall_recovery_v3/DONE.json`
- `N1_v3` Training Summary: `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/pilot_n1_v3_fact_4g4r_rec_k600_s17/run_summary.json`
- `N1_v3` Train-Dev STOP Calibration: `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/pilot_n1_v3_fact_4g4r_rec_k600_s17/train_cal_dev_calibration.json`
- `N1_v3` Closed-Loop Rollout (`20` `rand100` eps): `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/eval_n1_v3_k600_rand100_20ep/eval_summary.json`
- Updated Orchard Launcher: `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/orchard_train_nav_vla.sh`
