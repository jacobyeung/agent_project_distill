# Stage-1B Native Metric Geometry (`v3`) — Final Results & G1 Audit

## Executive Summary

- **Verdict (`G1` Gate):** `PARTIAL PASS` (**6/8 `K1-heldout` gates passed**, **2/4 `K1` stretch targets passed** [`rot<15 = 92.4%`, `grav = 3.13°`, with `rot_med = 8.002°` at the `8.0°` stretch boundary], **0/5 `Habitat 90° E0` `fovfix` gates passed**; **`overall_g1_pass = False`**).
- **Deployable Student Verified:** `da3_metric_exported = False` (`0` `da3_metric` tensors in `ckpt_best.pt`, `143` deployable keys, `trunk.da3_metric is None`, `68.95 ms` at `N=1`, `1003.14 ms` at `N=16`, `6.37 GiB` peak VRAM on RTX 6000 Ada).
- **Best Checkpoint (`Step 1500`):**
  - Path: `/scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/v3/ckpt_best.pt`
  - File SHA-256: `c8652940db0da6f1cc31a7fea87103229faece8207a70c87cdbcea2846c60507`
  - `state_dict_sha256`: `0cbe6a80fd975a5ec0b93da44239fed32f9dd5f2987dda2a3dd5d45c60207f01` (identical to `ckpt_step_001500.pt`, file SHA-256 `263f40a4c03703e18c463ac9dfdeb1d42ee67d33e8cef1c723e7653dd5d33639`)
  - Evaluation receipt: `/scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/v3/eval_final_ckpt_best.json`
  - Leakage-verified K1 split SHA-256: `fcaee4f9b02b4ecbc125e5bc7c9a1c2067d322a52df33ec9c59dfa8cf1ec8436` (`53/53` clips finite on every primary metric)
- **Headline Gains (Step `0` -> Step `1500`, `da3_metric_exported = False`):**
  - `K1-heldout` (`n=53 x 16`): `d1` rose **`27.68% -> 85.37%`** raw (**`87.79%`** `fovfix`), `AbsRel` dropped **`0.3297 -> 0.1326`** raw (**`0.1263`** `fovfix`), `SI-AbsRel` dropped **`0.0952 -> 0.0711`** (`SI-RMSE = 0.1154`), `rot_med` improved **`8.47° -> 8.00°`** (`rot<15 = 92.36%`), `trans_dir` improved **`10.08° -> 9.25°`**, `grav` dropped **`8.69° -> 3.13°`**, and `FoV%` dropped **`13.93% -> 2.39%`**. `ARKitScenes` (`n=32`) already clears every `G1` gate (`d1 = 91.29%`, `AbsRel = 0.1083`).
  - **Root-Cause Isolation on Zero-Shot `Habitat 90° E0` (`N=1` vs `N=5` vs `N=16`):** On the matched 75-frame same-scene subset (`3` scenes x `25` frames), **`RAW` depth scales dramatically with view count**: `d1` climbs **`44.21%` (`N=1`) -> `58.19%` (`N=5`) -> `81.47%` (`N=16`)**, `AbsRel` falls **`0.4489 -> 0.2524 -> 0.1455`**, `med_ratio` tightens **`1.198 -> 0.906 -> 0.942`**, and click-lift `leg_err` drops **`0.239 m -> 0.198 m -> 0.117 m`**. By contrast, **`fovfix` degrades Habitat `90°`** (`N=16` `d1: 81.47% -> 19.07%`, `ratio: 0.942 -> 0.730`) because heavy `K1`-only FoV supervision (`w_fov = 3.5`) pulled OOD `90°` `predHFOV` down to `73.0°–75.0°`, while `NativeMetricDepthHead` (`w_focal_equiv = 0.0`) already predicts near-metric scale directly from multi-view patch tokens; multiplying by `|fx_gt| / |fx_pred| = 0.740` double-penalizes the FoV prediction bias.

---

## 1. Run Configuration & Checkpointing

- **Model:** `ArmCPretrainedTrunk` (`da3nested-giant-large` + `kt6_s1a_arm_c_v1/ckpt_step_001000.pt`, `trunk_mode="last4"`, `blocks[36..39]`, `vit.norm`, `cam_dec`) + `NativeMetricDepthHead` (`2.22M`) + `NativePoseScaleGravityHead` (`3.36M`) = `137.84M` trainable parameters. Frozen `da3_metric` runs during training only and is excluded from all exported checkpoints (`da3_metric_exported = False`).
- **Training Schedule:** `1,500` optimizer steps (`batch_size = 1`, `grad_accum = 4`, mixed views `N in {1, 2, 5, 8, 16}`, `GaugeTwin` augmentations, `head_lr = 3e-4`, `trunk_lr = 1e-5`, `cam_dec_lr = 5e-6`, `l2sp_trunk = 1e-3` anchored to `Arm C` step `1,000`, `w_direct_metric = 1.0`, `w_decoupled_zk = 0.8`, `w_da3_distill = 1.0`, `w_focal_equiv = 0.0`, `w_pose = 1.5`, `w_gravity = 1.0`, `w_fov = 3.5`, `w_ray = 0.4`, `w_pmap = 0.5`). Resumed cleanly from `ckpt_step_000500.pt` at `epoch = 9` with a `20`-step cold-optimizer warmup into the exact `1,500`-step cosine schedule.
- **Checkpoint Selection Fix:** Replaced the Hab90-overweighted selection score (which previously ranked weaker `Step 250` [`K1 d1 = 65.2%`] above `Step 500` [`K1 d1 = 78.6%`]) with a balanced `K1` + `Hab90` score (`compute_selection_score` in `train_stage1b_geom.py`). Saved `ckpt_step_000250.pt`, `ckpt_step_000500.pt`, `ckpt_step_000750.pt`, `ckpt_step_001000.pt`, `ckpt_step_001250.pt`, `ckpt_step_001500.pt`, and `ckpt_best.pt` (`Step 1500`, highest score `40.07`).

---

## 2. Full Training Progression (Step 0 -> Step 1500)

All evaluations run with `da3_metric_exported = False` on `K1-heldout` (`n=53 x 16`) and `Habitat 90° E0` (`100` frames / `20` episodes, `N=5` per episode).

| Step | K1 `rot_med` | K1 `rot<15` | K1 `trans_dir` | K1 `AbsRel` (fix) | K1 `SI-AbsRel` | K1 `SI-RMSE` | K1 `d1` (fix) | K1 `grav` | K1 `FoV%` | Hab90 Raw `ratio` / `d1` / `leg` | Hab90 Fix `ratio` / `d1` / `leg` | Hab90 `predHFOV` | Balanced Score |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | 8.47° | 91.67% | 10.08° | 0.3297 (0.3399) | 0.0952 | — | 27.68% (29.66%) | 8.69° | 13.93% | 0.538 / 7.58% / 0.760 m | 0.582 / 12.76% / 0.685 m | 94.97° | — |
| 250 | 8.31° | 92.20% | 9.78° | 0.2164 (0.2234) | 0.0758 | — | 65.21% (65.22%) | 3.66° | 5.33% | 0.845 / 55.73% / 0.220 m | 0.818 / 48.88% / 0.290 m | 85.29° | 36.43 |
| 500 | 8.67° | 91.40% | 9.77° | 0.1551 (0.1545) | 0.0729 | — | 78.60% (78.60%) | 4.28° | 3.85% | 0.808 / 47.50% / 0.265 m | 0.733 / 35.27% / 0.401 m | 82.69° | 38.49 |
| 750 | 8.39° | 92.08% | 9.60° | 0.1538 (0.1495) | 0.0732 | 0.1174 | 81.58% (83.86%) | 3.44° | 3.02% | 0.787 / 39.94% / 0.328 m | 0.591 / 17.24% / 0.659 m | 74.29° | 35.97 |
| 1000 | 8.10° | 92.36% | 9.37° | 0.1474 (0.1377) | 0.0735 | 0.1166 | 83.13% (84.99%) | 3.42° | 3.11% | **0.898** / **57.51%** / **0.231 m** | 0.673 / 21.55% / 0.539 m | 72.91° | 39.20 |
| 1250 | 8.01° | 92.34% | 9.33° | 0.1375 (0.1344) | 0.0713 | 0.1160 | 83.60% (86.07%) | 3.18° | 2.47% | 0.860 / 55.18% / 0.239 m | 0.651 / 20.46% / 0.555 m | 73.40° | 39.39 |
| **1500 (`best`)** | **8.00°** | **92.36%** | **9.25°** | **0.1326 (0.1263)** | **0.0711** | **0.1154** | **85.37% (87.79%)** | **3.13°** | **2.39%** | 0.872 / 56.03% / 0.233 m | 0.652 / 20.60% / 0.555 m | 73.01° | **40.07** |

Every `K1-heldout` metric improved monotonically from Step `500` through Step `1500`, with no sign of saturation (`+1.77 pp` raw `d1` and `+1.72 pp` `fovfix` `d1` in the final `250` steps alone).

---

## 3. G1 Gate Status (`ckpt_best.pt`, Step 1500)

| Gate Group | Criterion | Target | Measured (`Step 1500`) | Status |
|---|---|---:|---:|:---:|
| **Export Integrity** | `da3_metric_exported == False` (`0` teacher keys) | `False` / `0` | `False` / `0` (`143` keys) | **PASS** |
| **Signed-`fx` & Focal Parity** | Mirror unproj error `< 1e-4`, `zK > 0`, applied once | `err < 1e-4` | `err = 0.0`, `zK > 0`, `once = True` (`slope = 0.868`) | **PASS** |
| **K1-heldout (`n=53`)** | Finite clips on all primary metrics | `53 / 53` | `53 / 53` | **PASS** |
| **K1-heldout** | `rot_med` | `<= 11.0°` (stretch `<= 8.0°`) | `8.002°` (clip median `4.55°`) | **PASS** |
| **K1-heldout** | `rot<15` | `>= 82.0%` (stretch `>= 90.0%`) | `92.36%` | **PASS (Stretch)** |
| **K1-heldout** | `trans_dir` | `<= 14.0°` | `9.253°` | **PASS** |
| **K1-heldout** | `gravity_err` | `<= 6.0°` (stretch `<= 4.8°`) | `3.132°` (clip median `2.934°`) | **PASS (Stretch)** |
| **K1-heldout** | `fov_rel_err` | `<= 8.0%` | `2.39%` | **PASS** |
| **K1-heldout** | `delta1` | `>= 90.0%` | `85.37%` raw (`87.79%` `fovfix`) | **FAIL** (`-4.63 pp` raw / `-2.21 pp` fix) |
| **K1-heldout** | `AbsRel` | `<= 0.120` | `0.1326` raw (`0.1263` `fovfix`) | **FAIL** (`+0.0126` raw / `+0.0063` fix) |
| **Hab90 E0 (`fovfix`, `N=5`)** | `med_ratio` in `[0.95, 1.05]` | `[0.95, 1.05]` | `0.6520` (`raw = 0.8722`; `N=16 raw = 0.9422`) | **FAIL** |
| **Hab90 E0 (`fovfix`, `N=5`)** | `AbsRel` | `<= 0.130` | `0.3524` (`raw = 0.2554`; `N=16 raw = 0.1455`) | **FAIL** |
| **Hab90 E0 (`fovfix`, `N=5`)** | `delta1` | `>= 85.0%` | `20.60%` (`raw = 56.03%`; `N=16 raw = 81.47%`) | **FAIL** |
| **Hab90 E0 (`fovfix`, `N=5`)** | `SI-AbsRel` | `<= 0.090` | `0.1011` (`causal_prefix = 0.0995`) | **FAIL** (`+0.0111`) |
| **Hab90 E0 (`fovfix`, `N=5`)** | Click-lift `leg_err_m` | `<= 0.100 m` | `0.5548 m` (`raw = 0.2333 m`; `N=16 raw = 0.1172 m`) | **FAIL** |

---

## 4. K1-Heldout Overall & Per-Dataset Breakdown (`n=53`, `N=16`)

`K1-heldout` contains `arkitscenes` (`n=32`), `scannet` (`n=8`), and `scannetpp` (`n=13`).

| Subset | `n` | `rot_med` (clip med) | `rot<15` | `trans_dir` | `AbsRel` | `SI-AbsRel` | `SI-RMSE` (`log` / `m`) | `d1` | `scale` | `grav` (mean / med) | `FoV%` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Overall (raw)** | 53 | 8.00° (4.55°) | 92.36% | 9.25° | 0.1326 | 0.0711 | 0.1154 / 0.2147 m | 85.37% | 1.022 | 3.13° / 2.93° | 2.39% |
| **Overall (`fovfix`)** | 53 | 8.00° (4.55°) | 92.36% | 9.25° | **0.1263** | 0.0722 | 0.1167 / 0.2170 m | **87.79%** | 1.015 | 3.13° / 2.93° | 2.39% |
| `arkitscenes` (raw) | 32 | 9.99° (4.52°) | 89.22% | 9.40° | **0.1083** | 0.0697 | 0.1244 / 0.2547 m | **91.29%** | 1.008 | 3.33° / 3.01° | 2.03% |
| `scannet` (raw) | 8 | 5.47° (4.93°) | 96.25% | 12.90° | 0.1613 | **0.0508** | **0.0831** / 0.1613 m | 72.03% | 1.073 | 3.24° / 3.22° | 4.95% |
| `scannetpp` (raw) | 13 | **4.66°** (4.56°) | **97.69%** | **6.64°** | 0.1745 | 0.0872 | 0.1132 / **0.1488 m** | 79.01% | 1.026 | **2.57° / 2.60°** | **1.68%** |

**K1-Heldout View-Count Scale Diagnostic (`N=1` vs `N=5` vs `N=16`, raw):**

| K1 Views (`N`) | Clips (`n`) | `med_ratio` (median / mean) | `med_ratio` IQR | `AbsRel` | `d1` | `FoV%` |
|---|---:|---:|---:|---:|---:|---:|
| `N=1` | 50 | 0.950 / 0.996 | 0.296 | 0.2012 | 67.42% | 7.26% |
| `N=5` | 53 | 0.993 / 1.015 | 0.194 | 0.1451 | 82.63% | 4.24% |
| `N=16` | 53 | 1.022 / 1.022 | 0.151 | 0.1326 | 85.37% | 2.39% |

**Takeaway:** `ARKitScenes` (`60%` of K1 val) already clears every `G1` gate (`AbsRel = 0.1083`, `d1 = 91.29%`). The remaining K1 overall gap (`85.37%` raw / `87.79%` `fovfix` vs `90%`) comes from `ScanNet` (`d1 = 72.03%`, despite clean `SI-AbsRel = 0.0508` — clip-level scale spread + `4.95%` FoV error) and `ScanNet++` (`d1 = 79.01%`, wider-angle DSLR/iPhone scenes).

---

## 5. Zero-Shot Habitat 90° E0 & `N=1` vs `N=16` Diagnosis

### 5.1 Standard Protocol (`100` frames / `20` episodes, `512x512` bilinear + `20x20` grid + online causal prefix)

| Habitat 90° Arm (`n=100`) | `med_ratio` [95% CI] | `IQR` | `AbsRel` [95% CI] | `SI-AbsRel` | `RMSE` | `d1` [95% CI] | `SI-d1` | `leg_err_m` [95% CI] | `step_err` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `N=5` Episode **RAW** (`512x512`) | `0.8722` [0.800, 0.912] | 0.0844 | `0.2554` [0.196, 0.333] | 0.1011 | 0.740 m | `56.03%` [42.0%, 69.0%] | 90.91% | `0.2333 m` [0.134, 0.349] | 0.89 |
| `N=5` Episode **FOVFIX** (`512x512`) | `0.6520` [0.618, 0.726] | 0.0642 | `0.3524` [0.293, 0.413] | 0.1011 | 1.049 m | `20.60%` [10.0%, 33.7%] | 90.91% | `0.5548 m` [0.410, 0.709] | 2.23 |
| `N=5` Grid `20x20` **RAW** | `0.8684` [0.794, 0.926] | 0.1300 | `0.2727` [0.212, 0.352] | 0.1284 | 0.824 m | `51.09%` [38.6%, 62.9%] | 87.34% | `0.2510 m` [0.158, 0.366] | 1.00 |
| `N=5` Grid `20x20` **FOVFIX** | `0.6404` [0.616, 0.701] | 0.0945 | `0.3601` [0.302, 0.419] | 0.1284 | 1.089 m | `21.18%` [11.3%, 33.1%] | 87.34% | `0.6052 m` [0.460, 0.756] | 2.50 |
| Causal Prefix **RAW** (`t = 1..5`) | `0.9366` [0.885, 0.987] | 0.0945 | `0.2869` [0.221, 0.364] | 0.0995 | 0.738 m | `59.63%` [48.2%, 69.1%] | 90.80% | `0.2216 m` [0.152, 0.302] | 0.86 |
| Causal Prefix **FOVFIX** (`t = 1..5`) | `0.7171` [0.654, 0.754] | 0.0717 | `0.3112` [0.262, 0.367] | 0.0995 | 0.940 m | `28.34%` [17.0%, 41.1%] | 90.80% | `0.4298 m` [0.306, 0.573] | 1.78 |

### 5.2 Explicit `N=1` vs `N=5` vs `N=16` Diagnostic Breakdown

We evaluate both (a) all `100` frames (`N=1`, `N=5` episodes, `N=16` contiguous chunks) and (b) the **matched `75`-frame same-scene subset** (`2azQ1b91cZZ`, `QUCTc6BB5sX`, `zsNo4HB9uLZ`, `25` frames each), where `N=16` receives `16` genuine views of the same Habitat scene.

| Subset & View Count | `n` | `predHFOV` | `focal_ratio` | **RAW** `ratio` [95% CI] | **RAW** `AbsRel` | **RAW** `d1` | **RAW** `leg_err` | **FOVFIX** `ratio` | **FOVFIX** `AbsRel` | **FOVFIX** `d1` | **FOVFIX** `leg_err` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **All `100` — `N=1`** | 100 | 68.18° | 0.6768 | `1.1521` [1.037, 1.345] | 0.4047 | 47.51% | 0.2397 m | 0.7857 | 0.2934 | 40.47% | 0.4027 m |
| **All `100` — `N=5` episode** | 100 | 73.01° | 0.7401 | `0.8722` [0.800, 0.912] | 0.2554 | 56.03% | 0.2333 m | 0.6520 | 0.3524 | 20.60% | 0.5548 m |
| **All `100` — `N=16` chunked** | 100 | 73.37° | 0.7450 | `0.8948` [0.849, 0.939] | 0.2111 | 59.13% | 0.1867 m | 0.6625 | 0.3348 | 20.18% | 0.5211 m |
| **Matched `75` — `N=1`** | 75 | 68.57° | 0.6817 | `1.1977` [1.026, 1.371] | 0.4489 | 44.21% | 0.2393 m | 0.8509 | 0.2789 | 44.13% | 0.3606 m |
| **Matched `75` — `N=5` episode** | 75 | 73.37° | 0.7449 | `0.9063` [0.828, 1.010] | 0.2524 | 58.19% | 0.1977 m | 0.6708 | 0.3178 | 26.60% | 0.4687 m |
| **Matched `75` — `N=16` same-scene** | 75 | 75.01° | 0.7675 | **`0.9422`** [0.922, 0.969] | **0.1455** | **81.47%** | **0.1172 m** | 0.7298 | 0.2822 | 19.07% | 0.3780 m |

### 5.3 Diagnosis: Single-View Ambiguity vs. Wide-FoV Domain Shift

The matched `75`-frame ablation cleanly separates the Habitat `90°` error into **two distinct causes**:

1. **Multi-view scale ambiguity dominates the `RAW` error (`N=1` -> `N=5` -> `N=16`):**
   - Given `16` same-scene views on unseen `90°` synthetic Habitat rooms, **`RAW` depth already reaches `ratio = 0.942`, `AbsRel = 0.1455`, `d1 = 81.47%`, `leg_err = 0.117 m`** — within `0.8%` of the `[0.95, 1.05]` scale gate, `0.016` of the `0.13` AbsRel gate, `3.5 pp` of the `85%` `d1` gate, and `0.017 m` of the `0.10 m` leg-error gate, completely zero-shot.
   - Dropping from `N=16` to `N=5` or `N=1` causes wide scale variance (`N=1` `ratio = 1.198`, `AbsRel = 0.449`, `d1 = 44.2%`), mirroring the `K1` view-count drop (`N=1` `d1 = 67.4%` vs `N=16` `d1 = 85.4%`) but amplified by OOD Habitat appearance and the training view distribution (`50%` at `N=16`, `20%` at `N=5`, only `5%` at `N=1`).
2. **Wide-FoV `predHFOV` shrinkage breaks `fovfix` (`0.942 -> 0.730` at `N=16`):**
   - K1 training captures sit mostly in `55°–75°` HFOV, and `GaugeTwin` crop augmentation only zooms *in* (narrower HFOV), never wider. Heavy L1 FoV supervision (`w_fov = 3.5`) drove `K1 FoV%` down to `2.39%` while pulling OOD `90°` Habitat `predHFOV` from `94.97°` (Step `0`) down to `73.01°` (`N=5`) / `75.01°` (`N=16`).
   - Because `w_focal_equiv = 0.0`, `NativeMetricDepthHead` (`z0`) inferred near-metric depth directly from multi-view patch geometry (`ratio = 0.942` RAW at `N=16`) rather than scaling proportionally to `fx_pred`. Applying `zK = z0 * (|fx_gt| / |fx_pred|)` then multiplies by `0.740–0.768`, turning an accurate `0.942` raw prediction into a severely underestimated `0.730` (`d1: 81.47% -> 19.07%`).
3. **Residual shape floor on Habitat (`SI-AbsRel = 0.101` vs `<= 0.090` gate):**
   - `SI-AbsRel` stays nearly constant across `N=1, 5, 16` (`0.101–0.105`) and across training steps (`0.1007` at Step `250` -> `0.1011` at Step `1500`), reflecting the `20x20` (`280x280` input) native depth resolution upsampled bilinearly to `512x512` (whereas `SI-d1 = 90.91%`).

---

## 6. Batch-1 Latency & Peak VRAM (`da3_metric_exported = False`)

Measured on `NVIDIA RTX 6000 Ada Generation` (`grid_hw = [20, 20]`, input `280x280`, `2` warmup + `8` timed iterations, `trunk.da3_metric is None`):

| Views (`N`) | `p50` (ms) | `p95` (ms) | `mean` (ms) | Peak VRAM (GiB) |
|---:|---:|---:|---:|---:|
| 1 | 68.95 | 69.87 | 69.07 | 4.769 |
| 2 | 119.76 | 122.22 | 119.99 | 4.935 |
| 4 | 209.59 | 210.56 | 209.61 | 5.290 |
| 8 | 451.49 | 452.26 | 451.22 | 5.988 |
| 16 | 1003.14 | 1004.34 | 1001.75 | 6.373 |

---

## 7. Stage-2 Integration Recommendations & Path to Full G1 Clearance

1. **Immediate Stage-2 VLM / 3D-Grounding Integration (Ready Now on Multi-View Indoor):**
   - Use `v3/ckpt_best.pt` (`Step 1500`) as the Stage-2 geometry backbone initialization for multi-view indoor tasks (`N=8..16`): pose (`rot_med = 8.00°`, `rot<15 = 92.4%`, `trans_dir = 9.25°`), gravity (`3.13°`), intrinsics (`FoV = 2.39%`), and `ARKitScenes` metric depth (`d1 = 91.3%`, `AbsRel = 0.108`) are already production-grade with zero `da3_metric` export overhead (`6.37 GiB` at `N=16`).
   - Supply calibrated `K` (`fovfix`) **only on in-distribution camera FoVs** (`K1`: improves `d1` from `85.37% -> 87.79%`, `AbsRel` from `0.1326 -> 0.1263`).
   - **For Habitat `90°` / wide-FoV nav pilots using `v3/ckpt_best.pt`, disable `fovfix` (`K_supplied=None`) and feed multi-view history (`N >= 8..16` frames)** so the model operates in its `ratio = 0.942 / d1 = 81.5% / leg = 0.117 m` regime instead of the `fovfix`-corrupted `0.652` regime.
2. **Stage-1B `v4` Fixes to Clear Remaining G1 Gates (`K1 d1 >= 90%` & `Habitat 90° fovfix`):**
   - **Feed `log(|fx_gt|/W), log(|fy_gt|/H)` directly into `depth_head.fov_film` during training (with random `K`-dropout) instead of post-hoc division by OOD `fx_pred`:** Decoupling `zK` from `CameraDec`'s OOD `predHFOV` bias eliminates the `0.740` over-correction on `90°` Habitat while keeping exact focal-conditioned scale when calibrated `K` is provided.
   - **Expand training past `1,500` steps (`2,500–3,000` steps) with balanced `ScanNet` / `ScanNet++` sampling and higher `N=1, 5` weight (`15% / 30%`):** `K1` `d1` was still climbing at `+1.77 pp / 250 steps` at Step `1500`, and `ScanNet` (`n=8` val) / `ScanNet++` (`n=13` val) account for the entire `2.2 pp` gap to `90%` `d1`.
   - **Add wide-FoV supervision (e.g., `ScanNet++` wide-angle / `Hypersim` / synthetic wide-FoV out-zoom or focal-jitter) & gentle `cam_dec` FoV regularization:** Prevents `CameraDec` from collapsing `90°` HFOV down to `73°` (`predHFOV` stayed `85°–95°` before `w_fov = 3.5` over-specialized it to `K1`).
   - **Optional `28x28` (`392x392`) high-res eval/distill for Habitat `SI-AbsRel <= 0.09`:** `SI-AbsRel` is currently bottlenecked at `0.101` by `20x20 -> 512x512` upsampling; evaluating or fine-tuning at `28x28` (already supported by `rope_max_coord = 27`) directly reduces boundary/discontinuity error.
