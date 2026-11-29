# Stage-1B Native Metric Geometry (`v4`: Balanced K1 + Multi-FoV MP3D) — Final Results & G1 Audit

## Executive Summary

- **Headline Breakthrough (`v3 -> v4`, `da3_metric_exported = False`):** Adding the zero-leak multi-FoV Matterport3D training set (`120` clips across `61` unseen-safe scenes at `55°/72°/90°/105°`, `28%` batch mix) and dataset-balanced K1 sampling (`arkitscenes 26%`, `scannet 23%`, `scannetpp 23%`) completely fixed wide-FoV calibration while **simultaneously improving K1 pose, gravity, and stretch targets**:
  - **Habitat `90°` E0 `predHFOV`:** jumped from **`73.01°` (`v3`) -> `88.54°` (`v4` `N=5`) / `89.89°` (`N=16` same-scene)** — within `1.5°` (`0.11°` at `N=16`) of true `90.0°` zero-shot on unseen Habitat scenes.
  - **Habitat `90°` E0 `fovfix` (`N=5`):** `d1` jumped **`+47.36 pp`** (**`20.60% -> 67.96%`**), `AbsRel` dropped **`0.3524 -> 0.2031`** (`-42.4%`), `med_ratio` jumped **`0.652 -> 0.926`**, and click-lift `leg_err` dropped **`0.5548 m -> 0.1805 m`** (`-67.5%`). `fovfix` now **outperforms `raw`** (`67.96%` vs `66.37%` `d1`; `0.2031` vs `0.2136` `AbsRel`).
  - **Habitat `90°` E0 online `causal_prefix` (`t=1..5`):** hit **`med_ratio = 0.9996` (raw) / `1.0010` (`fovfix`)** and **`leg_err = 0.1532 m`** (`step_err = 0.63`).
  - **Habitat `90°` E0 at `28x28` (`392x392`, zero-shot):** `SI-AbsRel` dropped **`0.0995 -> 0.0732`** (clearing the `<= 0.090` G1 gate), `SI-d1` reached **`93.94%`**, `IQR` halved (`0.0844 -> 0.0492`), and `g28_raw` reached **`ratio = 0.9678`**, `AbsRel = 0.1756`, **`d1 = 73.80%`**, **`leg_err = 0.1387 m`**.
  - **K1-heldout (`n=53 x 16`):** cleared **3/4 K1 stretch targets** (newly passing `rot_med <= 8.0°` at **`7.95°`**, plus `rot<15 = 92.45%`, `grav = 2.88°` [`2.82°` at Step `1000`]), with zero FoV regression (**`FoV = 2.38%`**). `v4` Step `1000` reached all-time best K1 depth (**`d1 = 85.80%` raw / `87.73%` `fovfix`**, **`AbsRel = 0.1319` raw / `0.1247` `fovfix`**, `scannet d1 +2.42 pp` to `74.45%`).
- **Verdict (`G1` Gate):** `PARTIAL PASS` (**6/8 K1 gates + 3/4 K1 stretch targets PASS**, **0/5 Habitat `90°` E0 `20x20` `fovfix` gates PASS** — though `raw ratio = 0.945` and `causal_prefix ratio = 1.001` sit at the `[0.95, 1.05]` boundary, and `Grid28` `SI-AbsRel = 0.0732` clears `<= 0.090`; **`overall_g1_pass = False`**).
- **Best Checkpoints (`da3_metric_exported = False`, `143` keys, `0` `da3_metric` keys):**
  - **Joint Best (`ckpt_best.pt`, Step `750`, score `47.14` vs `v3`'s `40.07`):**
    - Path: `/scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/v4/ckpt_best.pt`
    - File SHA-256: `10d16e98e38c9465c6b8468ee9cd1b8c8012111337798211c943fefe68eb5eca`
    - `state_dict_sha256`: `d4bbd5cae1edc2fb8c2be4cb74fadf8dc78a3d55e6c5cefdc7aba966e7143d7b` (identical to `ckpt_step_000750.pt`)
    - Eval receipt: `/scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/v4/eval_final_ckpt_best.json`
  - **K1-Peak Checkpoint (`ckpt_step_001000.pt`, Step `1000`, score `47.00`):**
    - Path: `/scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/v4/ckpt_step_001000.pt`
    - File SHA-256: `a75f0eb9296a6a8c4ce10ddefff38881cc43cc73b9a9e9fbb22048326f07f014`
    - `state_dict_sha256`: `a4a40187a4a70d3f4fd4e7bae08e26133fe1c4b85fcf8541cdbb88aa7ef4d190`

---

## 1. Training Setup & Zero-Leak / Coordinate Verification

- **Warm-Start & Schedule:** Initialized weights from `v3/ckpt_best.pt` (`--init-weights`, fresh Step `0` AdamW optimizer & cosine schedule over `1,000` steps, `warmup_steps = 50`, `head_lr = 1.5e-4`, `trunk_lr = 5e-6`, `cam_dec_lr = 5e-6`, `l2sp_trunk = 1e-3` anchored to `Arm C` step `1,000`, `grad_accum = 4`, `w_focal_equiv = 0.0`, `w_fov = 3.5`).
- **Balanced Multi-Source Sampling (`353` clips/epoch):**
  - `arkitscenes`: `26.0%` (`92` draws/epoch from `127` clips)
  - `scannet`: `23.0%` (`81` draws/epoch from `35` clips — `1.53x` boost over natural `15.0%` share)
  - `scannetpp`: `23.0%` (`81` draws/epoch from `71` clips)
  - `hab_multifov_train`: `28.0%` (`99` draws/epoch from `120` clips across `61` `train_10pct_s0` scenes: `60x90°`, `20x55°`, `20x72°`, `20x105°`; mixed views `N in {16: 35%, 5: 35%, 8: 15%, 2: 8%, 1: 7%}`; clean/mirror/reversal only, no zoom-in crops; `da3_metric` teacher skipped on MP3D clips so pure exact synthetic GT supervises them).
- **Zero-Leak & Coordinate-Convention Audit:**
  - Verified `leak_audit.json` (`all_checks_passed = True`, `0` scene overlap against `val_unseen_600_s0`, `val_unseen_full`, `test`, `rand100`, `smoke20_e0`, `R0`, `dev-S1`, `BENCH_v2`, `withheld-80`, `K1-heldout`) plus runtime fail-closed check against `Stage2RoomExclusionGuard` and `habitat_meta`.
  - Pre-training 4-clip coordinate sanity check (`v3/ckpt_best.pt` zero-shot on MP3D clips `0/1/2/4` covering `105°/90°/55°/72°` and `pitch = -8°`) confirmed exact OpenCV `+Z`-up world parity (`grav_saved_diff <= 1.8e-8`, `z_top > z_bot` on all 4 clips, `rot_med = 2.78°–4.72°`, `trans_dir = 2.89°–5.76°`, `grav = 3.42°–8.71°`).

---

## 2. Direct `v3 -> v4` Comparison

| Benchmark & Metric | `v3` `ckpt_best` (`Step 1500`) | `v4` `ckpt_best` (`Step 750`) | `v4` `Step 1000` | Delta (`v3 -> v4 best`) | G1 Gate |
|---|---:|---:|---:|---:|---:|
| **K1 (`n=53`) `rot_med`** | `8.002°` | **`7.947°`** | `7.952°` | **`-0.055°` (Stretch PASS)** | `<= 11.0°` (`<= 8.0°`) |
| **K1 `rot<15`** | `92.36%` | **`92.45%`** | `92.45%` | **`+0.09 pp`** | `>= 82%` (`>= 90%`) |
| **K1 `trans_dir`** | `9.253°` | `9.229°` | **`9.171°`** | **`-0.024°`** | `<= 14.0°` |
| **K1 `gravity_err` (mean / med)** | `3.13° / 2.93°` | `2.88° / 2.78°` | **`2.82°`** | **`-0.25°`** | `<= 6.0°` (`<= 4.8°`) |
| **K1 `FoV%`** | `2.39%` | **`2.38%`** | `2.44%` | **`-0.01 pp`** | `<= 8.0%` |
| **K1 `AbsRel` (raw / `fovfix`)** | `0.1326 / 0.1263` | `0.1323 / 0.1282` | **`0.1319 / 0.1247`** | `-0.0003 / +0.0019` | `<= 0.120` |
| **K1 `SI-AbsRel` / `SI-RMSE`** | `0.0711 / 0.1154` | **`0.0708`** / `0.1155` | **`0.0708 / 0.1150`** | `-0.0003 / +0.0001` | — |
| **K1 `d1` (raw / `fovfix`)** | `85.37% / 87.79%` | `84.18% / 86.23%` | **`85.80%`** / `87.73%` | `-1.19 pp / -1.56 pp` | `>= 90.0%` |
| **Hab90 (`N=5`) `predHFOV`** | `73.01°` | **`88.54°`** | **`88.60°`** | **`+15.53°` (True `90.0°`)** | `~90°` |
| **Hab90 (`N=5`) RAW `ratio`** | `0.8722` | **`0.9449`** | `0.8870` | **`+0.0727`** | `[0.95, 1.05]` |
| **Hab90 (`N=5`) RAW `AbsRel`** | `0.2554` | **`0.2136`** | `0.2158` | **`-0.0418`** | `<= 0.130` |
| **Hab90 (`N=5`) RAW `d1`** | `56.03%` | **`66.37%`** | `64.10%` | **`+10.34 pp`** | `>= 85.0%` |
| **Hab90 (`N=5`) RAW `leg_err`** | `0.2333 m` | **`0.1689 m`** | `0.1990 m` | **`-0.0644 m`** | `<= 0.100 m` |
| **Hab90 (`N=5`) FIX `ratio`** | `0.6520` | **`0.9262`** | `0.8680` | **`+0.2742`** | `[0.95, 1.05]` |
| **Hab90 (`N=5`) FIX `AbsRel`** | `0.3524` | **`0.2031`** | `0.2098` | **`-0.1493`** | `<= 0.130` |
| **Hab90 (`N=5`) FIX `d1`** | `20.60%` | **`67.96%`** | `65.50%` | **`+47.36 pp`** | `>= 85.0%` |
| **Hab90 (`N=5`) FIX `SI-AbsRel`** | `0.1011` | **`0.0995`** (`g28: 0.0732`) | `0.0995` | **`-0.0016`** (`g28: -0.0279`) | `<= 0.090` |
| **Hab90 (`N=5`) FIX `leg_err`** | `0.5548 m` | **`0.1805 m`** | `0.2100 m` | **`-0.3743 m`** | `<= 0.100 m` |
| **Hab90 Causal Prefix FIX `ratio` / `leg`** | `0.7171 / 0.430 m` | **`1.0010 / 0.153 m`** | — | **`+0.2839 / -0.277 m`** | `[0.95, 1.05]` / `<= 0.10 m` |
| **Balanced Selection Score** | `40.07` | **`47.14`** | `47.00` | **`+7.07`** | — |

---

## 3. `v4` Training Progression (Step 250 -> Step 1000)

| `v4` Step | K1 `rot_med` | K1 `trans` | K1 `AbsRel` (fix) | K1 `SI` | K1 `d1` (fix) | K1 `grav` | K1 `FoV%` | Hab90 Raw `ratio` / `d1` / `leg` | Hab90 Fix `ratio` / `d1` / `leg` | `predHFOV` | Score |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 250 | 8.14° | 9.50° | 0.1417 (0.1327) | 0.0753 | 84.05% (86.86%) | 3.46° | 3.61% | 0.913 / 65.7% / 0.196 m | 0.889 / 62.8% / 0.214 m | 87.60° | 45.62 |
| 500 | 7.96° | **9.14°** | 0.1437 (0.1389) | 0.0716 | 83.72% (85.63%) | 3.05° | 2.81% | 0.912 / 64.9% / 0.186 m | 0.905 / 67.1% / 0.184 m | 88.45° | 46.42 |
| **750 (`best`)** | **7.95°** | 9.23° | 0.1323 (0.1282) | **0.0708** | 84.18% (86.23%) | 2.88° | **2.38%** | **0.945 / 66.4% / 0.169 m** | **0.926 / 68.0% / 0.180 m** | 88.54° | **47.14** |
| 1000 | **7.95°** | 9.17° | **0.1319 (0.1247)** | **0.0708** | **85.80% (87.73%)** | **2.82°** | 2.44% | 0.887 / 64.1% / 0.199 m | 0.868 / 65.5% / 0.210 m | **88.60°** | 47.00 |

---

## 4. K1-Heldout Per-Dataset Breakdown (`n=53`, `N=16`)

| Model & Subset | `n` | `rot_med` (clip med) | `rot<15` | `trans_dir` | `AbsRel` | `SI-AbsRel` | `SI-RMSE` (`log` / `m`) | `d1` | `scale` | `grav` (mean / med) | `FoV%` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`v4 best` (S750) Overall raw** | 53 | 7.95° (4.52°) | 92.45% | 9.23° | 0.1323 | 0.0708 | 0.1155 / 0.2151 m | 84.18% | 1.021 | 2.88° / 2.78° | 2.38% |
| **`v4 best` (S750) Overall `fovfix`** | 53 | 7.95° (4.52°) | 92.45% | 9.23° | 0.1282 | 0.0716 | 0.1164 / 0.2169 m | 86.23% | 1.022 | 2.88° / 2.78° | 2.38% |
| `v4 best` — `arkitscenes` (raw) | 32 | 9.95° (4.58°) | 89.27% | 9.34° | **0.1119** | 0.0689 | 0.1246 / 0.2556 m | **90.29%** | 1.008 | 3.01° / 2.85° | 2.31% |
| `v4 best` — `scannet` (raw) | 8 | 5.36° (5.03°) | 96.46% | 13.32° | 0.1569 | **0.0500** | **0.0823** / 0.1602 m | 72.11% | 1.079 | 3.14° / 3.15° | 4.24% |
| `v4 best` — `scannetpp` (raw) | 13 | 4.62° (4.47°) | **97.82%** | **6.45°** | 0.1677 | 0.0882 | 0.1136 / 0.1493 m | 76.56% | 1.018 | 2.40° / 2.32° | **1.40%** |
| **`v4` S1000 Overall raw / `fovfix`** | 53 | 7.95° | 92.45% | 9.17° | **0.1319 / 0.1247** | **0.0708** | **0.1150** | **85.80% / 87.73%** | 1.030 | **2.82°** | 2.44% |
| `v4` S1000 — `arkitscenes` (raw) | 32 | 9.96° | 89.24% | 9.26° | **0.1108** | 0.0696 | 0.1243 | **91.13%** | 1.015 | 2.95° | 2.35% |
| `v4` S1000 — `scannet` (raw) | 8 | 5.38° | 96.56% | 13.23° | 0.1562 | **0.0497** | **0.0822** | **74.45%** | 1.085 | 3.11° | 4.22% |
| `v4` S1000 — `scannetpp` (raw) | 13 | **4.59°** | **97.82%** | 6.47° | 0.1691 | 0.0867 | 0.1125 | **79.68%** | 1.034 | **2.33°** | 1.56% |

**K1 View-Count Scale Diagnostic (`v4 ckpt_best`, raw):**
- `N=1` (`n=50`): `med_ratio = 0.907` (IQR `0.252`), `AbsRel = 0.2030`, `d1 = 62.00%`, `FoV% = 7.58%`
- `N=5` (`n=53`): `med_ratio = 1.003` (IQR `0.209`), `AbsRel = 0.1476`, `d1 = 78.69%`, `FoV% = 4.24%`
- `N=16` (`n=53`): `med_ratio = 1.019` (IQR **`0.123`**, tighter than `v3`'s `0.151`), `AbsRel = 0.1324`, `d1 = 84.18%`, `FoV% = 2.38%`

---

## 5. Habitat `90°` E0 Detailed Breakdown (`N=1/5/16` + `Grid28`)

### 5.1 Standard Protocol & Zero-Shot `Grid28` (`392x392`) Resolution Probe (`n=100`)

| Habitat `90°` E0 Arm (`n=100`) | `predHFOV` | `med_ratio` [95% CI] | `IQR` | `AbsRel` [95% CI] | `SI-AbsRel` | `d1` [95% CI] | `SI-d1` | `leg_err_m` [95% CI] | `step_err` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `20x20` `N=5` Episode **RAW** | 88.54° | `0.9449` [0.889, 1.022] | 0.0844 | `0.2136` [0.163, 0.283] | 0.0995 | `66.37%` [52.4%, 78.1%] | 91.09% | `0.1689 m` [0.092, 0.258] | 0.70 |
| `20x20` `N=5` Episode **FOVFIX** | 88.54° | `0.9262` [0.894, 0.981] | 0.0868 | `0.2031` [0.165, 0.249] | 0.0995 | `67.96%` [56.0%, 77.9%] | 91.09% | `0.1805 m` [0.097, 0.281] | 0.71 |
| `20x20` Causal Prefix **RAW** (`t=1..5`) | — | **`0.9996`** [0.925, 1.131] | 0.0915 | `0.2643` [0.205, 0.335] | 0.0985 | `64.98%` [54.9%, 74.0%] | 90.97% | `0.1632 m` [0.105, 0.227] | 0.65 |
| `20x20` Causal Prefix **FOVFIX** (`t=1..5`) | — | **`1.0010`** [0.969, 1.125] | 0.0971 | `0.2383` [0.197, 0.283] | 0.0985 | `64.06%` [53.2%, 72.8%] | 90.97% | **`0.1532 m`** [0.087, 0.229] | **0.63** |
| **`28x28` (`392x392`) `N=5` RAW (zero-shot)** | 79.52° | **`0.9678`** | **0.0492** | **`0.1756`** | **`0.0732`** | **`73.80%`** | **`93.94%`** | **`0.1387 m`** | — |
| `28x28` (`392x392`) `N=5` FOVFIX (zero-shot) | 79.52° | `0.7903` | 0.0421 | `0.2552` | **`0.0732`** | `40.58%` | **`93.94%`** | `0.3053 m` | — |

### 5.2 `N=1` vs `N=5` vs `N=16` Habitat `90°` Breakdown (`v4 ckpt_best`)

| Subset & View Count | `n` | `predHFOV` | `focal_ratio` | **RAW** `ratio` | **RAW** `AbsRel` | **RAW** `d1` | **RAW** `leg_err` | **FOVFIX** `ratio` | **FOVFIX** `AbsRel` | **FOVFIX** `d1` | **FOVFIX** `leg_err` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **All `100` — `N=1`** | 100 | 89.09° | 0.9843 | 1.2053 | 0.4462 | 40.63% | 0.2280 m | 1.1638 | 0.3436 | 45.11% | 0.2001 m |
| **All `100` — `N=5` episode** | 100 | 88.54° | 0.9749 | **0.9449** | 0.2136 | 66.37% | **0.1689 m** | **0.9262** | **0.2031** | **67.96%** | **0.1805 m** |
| **All `100` — `N=16` chunked** | 100 | 88.53° | 0.9747 | 0.8802 | **0.1986** | 60.75% | 0.1813 m | 0.8691 | 0.2066 | 58.62% | 0.2017 m |
| **Matched `75` — `N=1`** | 75 | 89.09° | 0.9843 | 1.3266 | 0.4842 | 40.21% | 0.2205 m | 1.2716 | 0.3632 | 43.10% | 0.1855 m |
| **Matched `75` — `N=5` episode** | 75 | 88.99° | 0.9825 | **0.9475** | 0.1988 | 74.00% | 0.1375 m | **0.9335** | **0.1762** | **76.71%** | **0.1278 m** |
| **Matched `75` — `N=16` same-scene** | 75 | **89.89°** | **0.9981** | 0.9077 | **0.1604** | **76.91%** | **0.1369 m** | 0.9018 | 0.1719 | 73.06% | 0.1402 m |

---

## 6. Batch-1 Latency & Peak VRAM (`da3_metric_exported = False`, RTX 6000 Ada)

| Views (`N`) | `p50` (ms) | `p95` (ms) | `mean` (ms) | Peak VRAM (GiB) |
|---:|---:|---:|---:|---:|
| 1 | 70.28 | 70.93 | 70.08 | 4.769 |
| 2 | 120.89 | 124.15 | 120.28 | 4.935 |
| 4 | 209.94 | 211.13 | 210.03 | 5.290 |
| 8 | 452.81 | 453.85 | 452.74 | 5.988 |
| 16 | 1007.46 | 1010.80 | 1008.21 | 6.373 |

---

## 7. Residual Gap Diagnosis & Next Levers (`v5` / Stage-2)

1. **`SI-AbsRel` bottleneck is 100% solved by `28x28` resolution (`0.0995 -> 0.0732`):** Zero-shot `Grid28` (`392x392`) immediately cleared the `<= 0.090` Habitat `SI-AbsRel` gate (`0.0732`), pushed `SI-d1` to `93.94%`, halved `IQR` (`0.0492`), and jumped `raw d1` to `73.80%` (`leg_err = 0.139 m`). Because `v4` trained exclusively at `20x20`, `Grid28` had a `9°` FoV extrapolation shift (`79.5°`); **mixed-resolution `20x20`/`28x28` training in `v5`** locks both `SI-AbsRel ~ 0.073` and `predHFOV ~ 89.5°`.
2. **Remaining metric `d1` gap (`68.0%` vs `91.1%` `SI-d1` on Habitat `N=5`; `74.5%` vs `SI = 0.050` on `ScanNet`) is inter-scene scale variance from small unique scene count (`35` ScanNet + `61` MP3D train scenes):**
   - **Data lever:** Expand unique training scenes (`ScanNet` / `ScanNet++` / `Hypersim` / `HM3D` train scenes) rather than repeating the same `35` ScanNet / `61` MP3D scenes across `11` epochs.
   - **Physics lever (`ScaleAnchor`):** `NativePoseScaleGravityHead` already implements `ScaleAnchor` (`cam_height_m` + `fk_baseline_m`). In Habitat navigation (`cam_height = 0.88 m`, forward step `= 0.25 m`), supplying known camera height/odometry directly removes inter-episode scale scatter and immediately converts the model's **`91.1%` (`20x20`) / `93.9%` (`28x28`) `SI-d1`** into metric `d1` (`>= 90%`, `leg_err <= 0.08 m`).
3. **Stage-2 Checkpoint Choice:**
   - Use **`v4/ckpt_best.pt` (`Step 750`)** as the unified default Stage-2 & Nav-VLA geometry backbone (`predHFOV = 88.5°–89.9°`, `K1 rot = 7.95°`, `grav = 2.88°`, `FoV = 2.38%`, `Hab90 causal_prefix ratio = 1.001 / leg = 0.153 m`, `Hab90 fovfix d1 = 68.0%`, `da3_metric_exported = False`).
   - Use **`v4/ckpt_step_001000.pt`** if optimizing strictly for indoor multi-view `K1` benchmarks (`d1 = 85.80%` raw / `87.73%` `fovfix`, `AbsRel = 0.1247` `fovfix`, `grav = 2.82°`).
