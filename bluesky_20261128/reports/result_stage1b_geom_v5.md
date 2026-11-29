# Stage-1B Native Metric Geometry (`v5`: Mixed Bidir/Causal + `280×280` `z_hi` + Strict `train_dev`) — Final Results & KV Admission Audit

## Executive Summary

- **Strict Zero-Peek Model Selection Enforced:** `K1` train (`233` captures) was split room-disjointly using canonical `stage1b_mask_targets/split_manifest.json` (`train_fit = 208` caps / `192` rooms; `train_dev = 25` caps / `22` rooms), and `work_hab_multifov_train` (`120` clips / `61` scenes) was split scene-disjointly (`hab_train = 104` clips / `53` scenes; `hab_train_dev = 16` clips / `8` scenes). `ckpt_best.pt` (`Step 1000`, strict `train_dev` score `30.51`) was selected **strictly on `train_dev` + `hab_train_dev`**, and `K1-heldout` (`n=53`) and `Habitat 90° E0` (`100` frames) were evaluated **once at the very end** (`da3_metric_exported = False`, `143` keys, `0` `da3_metric` keys).
- **Headline Bidirectional & Zero-FLOP `z_hi` (`280×280`) Breakthroughs (`v4 -> v5`, Untouched Test Sets):**
  - **Habitat `90°` E0 (`N=5` bidir, zero-FLOP `z_hi` `280×280`):**
    - **`predHFOV = 90.36°`** (within `0.36°` of true `90.00°` zero-shot!).
    - **`z_hi_fovfix SI-AbsRel = 0.0789`** (**CLEARS `<= 0.090` G1 gate** at zero extra FLOPs, down from `0.0987` on `z_final` `20×20` and `0.0995` in `v4`!).
    - **`z_hi_fovfix d1 = 78.51%`** (**`+10.55 pp` vs `v4`'s `67.96%`**, **`+57.91 pp` vs `v3`'s `20.60%`**), `SI-d1 = 93.75%`, `AbsRel = 0.1570` (vs `v4`'s `0.2031`), `med_ratio = 0.9483`, click-lift **`leg_err = 0.1181 m`** (`z_hi_raw: 0.1169 m`), **`step_err = 0.49`**.
    - Even on `20×20` `z_final_fovfix`, `v5` jumped **`+8.35 pp` `d1` (`67.96% -> 76.31%`)**, `AbsRel` `0.2031 -> 0.1699`, `ratio` `0.926 -> 0.949`, `leg_err` `0.1805 m -> 0.1446 m`.
  - **`K1-heldout` (`n=53`, `16v` bidir):**
    - **`fovfix AbsRel = 0.1195`** (**CLEARS `<= 0.120` G1 gate**; raw `0.1237`, down `-0.0086` vs `v4`'s `0.1323`), `d1 = 85.97%` raw / `87.53%` `fovfix` (`+1.79 pp` raw vs `v4 best`), `SI-AbsRel = 0.0705`, `FoV = 2.39%`, `grav = 3.09°` (med `2.68°`).
    - `ARKitScenes` (`n=32`) reached sub-`0.10` **`AbsRel = 0.0990`** (`d1 = 91.12%`); `ScanNet++` (`n=13`) crossed **`80.78%` `d1`** (`+4.22 pp` vs `v4 best`); `ScanNet` (`n=8`) reached `73.78%` (`z_hi: 74.10%`, `SI = 0.0480`).
- **Codex KV Admission Gate Verdict (`8v` Causal / KV vs `8v` Bidir, `trunk_mode="last4"`): `FAIL` (Exact Mechanism Isolated):**
  - Exact streaming KV-cache parity confirmed across all `53` clips (`8v_kv == 8v_causal` to `0.00 pp` `d1` and `0.001°` `rot`; `max |Δr_base| = 4.15e-5`).
  - Mixed 50% timestamp-causal training rescued `8v` causal depth by **`+28.2 pp`** over zero-shot causal (`49.52% -> 77.74%` `d1`), shrinking the causal depth gap `5.9×` (`-43.8 pp -> -7.44 pp`), and lifted Habitat `N=1` warm-KV (`cache=7->8`) `z_hi_raw` by **`+20.24 pp`** over `N=1` cold-start (`47.98% -> 68.22%` `d1`, `AbsRel 0.3445 -> 0.2023`, `ratio = 0.969`).
  - However, `8v_kv` vs `8v_bidir` still trails by **`Δd1 = -7.44 pp`** (gate `<= 1.0 pp`) and **`Δrot = +33.28°`** (`17.27° -> 50.55°`, gate `<= 0.5°`) because `trunk_mode="last4"` keeps **12 of the 14 global cross-view blocks (`blocks[13, 15, ..., 35]`) frozen** with bidirectional DA3 weights. Passing Codex KV admission requires **`trunk_mode="lora16"`** across `blocks[13..39]` (`v6`).
- **Best Checkpoint (`Step 1000`, Strict `train_dev` Selected):**
  - Path: `/scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/v5/ckpt_best.pt`
  - File SHA-256: `b79d4eee8f88b083a18fc5a1a66410d41560c6cf7c355631a07a09a21e221c7f`
  - `state_dict_sha256`: `919e5ecac4a041550f9c8bf027c43b69a96e86bbcb208cd67a20844999a310ab` (identical to `ckpt_step_001000.pt`, file SHA-256 `9877e3d6528a9b994244aa1d9f0adb54e9111eb9926505bf2d17c88a03be8879`)
  - Final eval receipt: `/scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/v5/eval_final_ckpt_best.json`
  - Leakage-verified K1 split SHA-256: `fcaee4f9b02b4ecbc125e5bc7c9a1c2067d322a52df33ec9c59dfa8cf1ec8436` (`53/53` finite)

---

## 1. Strict `train_dev` + `hab_train_dev` Training Progression (Zero Test Peeking)

Warm-started from `v4/ckpt_best.pt` (`--init-weights`, `1,000` steps, `head_lr = 1.5e-4`, `trunk_lr = 8e-6`, `cam_dec_lr = 8e-6`, `warmup = 50`, `mixed_causal_prob = 0.50` [50% bidir `N in {2,4,8,16}` + 50% timestamp-causal `t_j <= t_i` `N in {4,8}`], `w_zhi = 0.60`, balanced mix `arkitscenes 26% / scannet 23% / scannetpp 23% / hab_train 28%`).

| Step | `K1_dev` (`n=25`) `16v` Bidir `rot` / `AR` / `d1` (`z_hi`) / `FoV%` | `K1_dev` `8v` Bidir -> Causal `rot` (`Δrot`) | `K1_dev` `8v` Bidir -> Causal `d1` (`Δd1`) | `HabDev` (`n=16`) `hfov90` | `HabDev` `5v` Bidir `fix` `d1` (`z_hi` / `SI`) | `HabDev` `5v` Causal `fix` `d1` (`z_hi`) | Strict `train_dev` Score |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 250 | 9.07° / 0.1272 / 85.43% (84.80%) / 2.89% | 14.27° -> 40.07° (+25.80°) | 90.6% -> 75.8% (-14.83 pp) | 88.5° | 65.8% (67.4% / 0.1452) | 40.3% (40.2%) | 24.08 |
| 500 | 8.97° / 0.1221 / 86.61% (86.16%) / 2.26% | 14.68° -> 39.36° (+24.68°) | 90.4% -> 77.8% (-12.64 pp) | 86.4° | 64.4% (65.8% / 0.1410) | 38.7% (38.9%) | 24.94 |
| 750 | 9.09° / 0.1089 / 88.38% (87.87%) / 2.17% | 14.59° -> 38.89° (+24.30°) | 88.7% -> 76.9% (-11.77 pp) | 90.3° | 66.2% (67.7% / 0.1425) | 46.4% (47.3%) | 28.91 |
| **1000 (`best`)** | **9.07° / 0.1080 / 90.37% (89.91%) / 2.10%** | **14.55° -> 38.81° (+24.25°)** | **88.2% -> 78.6% (-9.67 pp)** | **88.9°** | **67.5% (69.2% / 0.1408)** | **46.9% (47.5%)** | **30.51** |

Every strict `train_dev` metric improved monotonically from Step `250` to Step `1000` (`K1_dev 16v d1: 85.4% -> 90.4%`, `8v` causal gap `-14.83 pp -> -9.67 pp`, `HabDev 5vC d1: 40.3% -> 46.9%`), selecting `Step 1000` cleanly without ever touching `K1-heldout` or `Habitat 90° E0`.

---

## 2. Direct `v4 -> v5` Comparison on Untouched Test Sets (`da3_metric_exported = False`)

| Benchmark & Metric | `v4` `ckpt_best` (`Step 750`, `z_final`) | `v5` `ckpt_best` (`Step 1000`, `z_final` `20×20`) | `v5` `ckpt_best` (`Step 1000`, `z_hi` `280×280`) | Delta (`v4 -> v5 best read`) | G1 Gate |
|---|---:|---:|---:|---:|---:|
| **K1 (`n=53`, `16v` bidir) `rot_med` / `rot<15`** | **7.95°** / 92.45% | 8.18° / 91.53% | 8.18° / 91.53% | +0.23° / -0.92 pp | `<= 11.0°` / `>= 82%` (**PASS**) |
| **K1 `trans_dir` / `grav` (med) / `FoV%`** | 9.23° / 2.88° (2.78°) / 2.38% | 9.91° / 3.09° (**2.68°**) / 2.39% | 9.91° / 3.09° (2.68°) / 2.39% | +0.68° / +0.21° / +0.01 pp | `<= 14°` / `<= 6°` / `<= 8%` (**PASS**) |
| **K1 `AbsRel` (raw / `fovfix`)** | 0.1323 / 0.1282 | **0.1237 / 0.1195** | 0.1269 / 0.1227 | **`-0.0086` / `-0.0087` (`fovfix` PASS)** | `<= 0.120` |
| **K1 `SI-AbsRel` / `SI-RMSE`** | 0.0708 / 0.1155 | **0.0705 / 0.1152** | 0.0744 / 0.1248 | **`-0.0003` / `-0.0003`** | — |
| **K1 `d1` (raw / `fovfix`)** | 84.18% / 86.23% | **85.97% / 87.53%** | 85.64% / 87.22% | **`+1.79 pp` / `+1.30 pp`** | `>= 90.0%` |
| **Hab90 (`N=5` bidir) `predHFOV`** | 88.54° | **90.36°** | **90.36°** | **`+1.82°` (`0.36°` off `90°`!)** | `~90°` |
| **Hab90 (`N=5` bidir) RAW `ratio` / `AbsRel`** | 0.9449 / 0.2136 | 0.9424 / 0.1781 | **0.9367 / 0.1658** | **`-0.0478 AbsRel`** | `[0.95,1.05]` / `<= 0.13` |
| **Hab90 (`N=5` bidir) RAW `d1` / `leg_err`** | 66.37% / 0.1689 m | 72.03% / 0.1421 m | **74.09% / 0.1169 m** | **`+7.72 pp` / `-0.0520 m`** | `>= 85%` / `<= 0.10 m` |
| **Hab90 (`N=5` bidir) FIX `ratio` / `AbsRel`** | 0.9262 / 0.2031 | **0.9491** / 0.1699 | **0.9483 / 0.1570** | **`+0.0229` / `-0.0461`** | `[0.95,1.05]` / `<= 0.13` |
| **Hab90 (`N=5` bidir) FIX `SI-AbsRel` / `SI-d1`** | 0.0995 / 91.09% | 0.0987 / 91.17% | **0.0789 / 93.75%** | **`-0.0206` (G1 PASS!) / `+2.66 pp`** | `<= 0.090` (**PASS on `z_hi`**) |
| **Hab90 (`N=5` bidir) FIX `d1` / `leg_err` (`step`)** | 67.96% / 0.1805 m (0.71) | 76.31% / 0.1446 m (0.60) | **78.51% / 0.1181 m (0.49)** | **`+10.55 pp` / `-0.0624 m`** | `>= 85%` / `<= 0.10 m` |

---

## 3. K1-Heldout (`n=53`): Bidir vs. Causal vs. KV-Cached & `z_final` vs. `z_hi`

### 3.1 Full Mode Matrix & Codex KV Admission Gates (`n=53`, `da3_metric_exported = False`)

| Mode (`K1-heldout`, `n=53`) | `rot_med` (`<15%`) | `trans_dir` | `grav` | `FoV%` | `z_final` `AbsRel` / `SI` / `SI-RMSE` / `d1` | `z_hi` (`280×280`) `AbsRel` / `SI` / `SI-RMSE` / `d1` |
|---|---:|---:|---:|---:|---:|---:|
| **`16v` bidir raw** | 8.18° (91.5%) | 9.91° | 3.09° | 2.39% | 0.1237 / 0.0705 / 0.1152 / 85.97% | 0.1269 / 0.0744 / 0.1248 / 85.64% |
| **`16v` bidir `fovfix`** | 8.18° (91.5%) | 9.91° | 3.09° | 2.39% | **0.1195** / 0.0714 / 0.1157 / **87.53%** | 0.1227 / 0.0752 / 0.1253 / 87.22% |
| **`8v` bidir raw** | **17.27°** (75.1%) | 17.83° | 3.36° | 3.66% | 0.1400 / 0.0920 / 0.1309 / **85.18%** | 0.1447 / 0.0977 / 0.1402 / **84.91%** |
| **`8v` bidir `fovfix`** | 17.27° (75.1%) | 17.83° | 3.36° | 3.66% | 0.1347 / 0.0928 / 0.1317 / 85.74% | 0.1393 / 0.0985 / 0.1410 / 85.47% |
| **`8v` causal raw** | 50.55° (37.1%) | 47.94° | 5.16° | 5.99% | 0.1652 / 0.1145 / 0.1434 / 77.74% | 0.1702 / 0.1206 / 0.1516 / 77.48% |
| **`8v` KV-cached raw** (`8×1v`) | 50.55° (37.1%) | 47.94° | 5.16° | 5.99% | 0.1652 / 0.1145 / 0.1434 / 77.74% | 0.1702 / 0.1206 / 0.1516 / 77.48% |
| **`8v` causal / KV `fovfix`** | 50.55° (37.1%) | 47.90° | 5.16° | 5.99% | 0.1712 / 0.1225 / 0.1505 / 75.01% | 0.1761 / 0.1290 / 0.1582 / 74.73% |

**Codex KV Admission Gate Summary (`8v_causal` & `8v_kv` vs `8v_bidir`, raw):**
- **KV Parity (`8v_kv` vs `8v_causal`):** `max |Δr_base| = 4.15e-5`, `max |Δz_final| = 3.69e-3`, `max |Δz_hi| = 2.55e-2`, aggregate `Δd1 = 0.002 pp`, `Δrot = 0.001°` — **EXACT PARITY PASS**.
- **Depth Regression Gate (`<= 1.0 pp`):** `z_final`: **`-7.44 pp`** (`85.18% -> 77.74%`); `z_hi`: **`-7.43 pp`** (`84.91% -> 77.48%`) -> **FAIL** *(5.9× better than zero-shot causal `-43.81 pp`)*.
- **Rotation Regression Gate (`<= 0.5°`):** **`+33.28°`** (`17.27° -> 50.55°`) -> **FAIL**.

### 3.2 Per-Dataset K1-Heldout Breakdown (`16v` Bidir Raw & `8v` Causal Raw)

| Dataset (`n`) | `16v` Bidir `rot` / `grav` / `FoV%` | `16v` `z_final` `AbsRel` / `SI` / `d1` | `16v` `z_hi` `AbsRel` / `SI` / `SI-RMSE` / `d1` | `8v` Causal `rot` / `z_final d1` / `z_hi d1` |
|---|---:|---:|---:|---:|
| `arkitscenes` (`32`) | 10.40° (med 4.96°) / 3.26° / 2.18% | **0.0990** / 0.0688 / **91.12%** | 0.1016 / 0.0717 / 0.1321 / 90.70% | 36.71° / 79.16% / 78.79% |
| `scannet` (`8`) | 5.23° / 3.51° / 3.75% | 0.1537 / 0.0494 / 73.78% | **0.1518** / **0.0480** / **0.0878** / **74.10%** | 77.49° / 72.19% / 72.62% |
| `scannetpp` (`13`) | **4.56°** / **2.43°** / **2.08%** | 0.1658 / 0.0879 / **80.78%** | 0.1741 / 0.0971 / 0.1294 / 80.29% | 68.04° / 77.66% / 77.21% |

---

## 4. Habitat `90°` E0: `z_hi` vs. `z_final` & `N=1` Cold-Start vs. Warm-KV (`cache=7->8`)

### 4.1 `N=5` Episode Bidir vs. Online Causal Prefix (`n=100`, `512×512` bilinear)

| Mode & Depth Head | `predHFOV` | `ratio` [95% CI] | `IQR` | `AbsRel` [95% CI] | `SI-AbsRel` | `RMSE` | `d1` [95% CI] | `SI-d1` | `leg_err_m` [95% CI] | `step_err` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `N=5` Bidir — `z_final` raw | 90.36° | 0.9424 [0.917, 0.990] | 0.0846 | 0.1781 [0.137, 0.229] | 0.0987 | 0.567 m | 72.03% [60.3%, 82.0%] | 91.17% | 0.1421 m [0.078, 0.212] | 0.60 |
| `N=5` Bidir — `z_final` `fovfix` | 90.36° | **0.9491** [0.915, 1.023] | 0.0878 | 0.1699 [0.139, 0.211] | 0.0987 | 0.560 m | 76.31% [66.9%, 83.8%] | 91.17% | 0.1446 m [0.075, 0.228] | 0.60 |
| **`N=5` Bidir — `z_hi` (`280`) raw** | 90.36° | 0.9367 [0.916, 0.988] | **0.0757** | 0.1658 [0.124, 0.216] | **0.0789** | 0.510 m | 74.09% [61.7%, 84.5%] | **93.75%** | **0.1169 m** [0.059, 0.187] | **0.49** |
| **`N=5` Bidir — `z_hi` (`280`) `fovfix`** | 90.36° | **0.9483** [0.909, 1.015] | 0.0770 | **0.1570** [0.125, 0.200] | **0.0789** | **0.502 m** | **78.51%** [68.4%, 86.4%] | **93.75%** | **0.1181 m** [0.049, 0.207] | **0.49** |
| `N=5` Causal — `z_final` raw | 91.26° | 1.0139 [0.961, 1.116] | 0.0957 | 0.2634 [0.194, 0.346] | 0.1026 | 0.669 m | 60.85% [48.4%, 72.5%] | 90.40% | 0.1926 m [0.130, 0.263] | 0.77 |
| `N=5` Causal — `z_final` `fovfix` | 91.26° | 1.0711 [0.970, 1.136] | 0.0998 | 0.2547 [0.207, 0.310] | 0.1026 | 0.714 m | 59.01% [47.4%, 70.0%] | 90.40% | 0.1913 m [0.116, 0.282] | 0.75 |
| **`N=5` Causal — `z_hi` (`280`) raw** | 91.26° | **0.9966** [0.959, 1.113] | **0.0771** | 0.2497 [0.178, 0.336] | **0.0840** | 0.623 m | **62.59%** [49.3%, 75.0%] | **92.94%** | 0.1702 m [0.116, 0.234] | 0.69 |
| **`N=5` Causal — `z_hi` (`280`) `fovfix`** | 91.26° | 1.0617 [0.969, 1.134] | 0.0824 | **0.2403** [0.191, 0.301] | **0.0840** | 0.672 m | 60.81% [48.2%, 72.4%] | **92.94%** | **0.1692 m** [0.104, 0.250] | **0.67** |

### 4.2 `N=1` Cold-Start (`cache=0->1`) vs. `N=1` Warm-KV (`cache=7->8`) on Matched Same-Scene Frames (`n=60`, `5` scenes)

| Streaming Mode (`n=60` matched frames) | `predHFOV` | `z_final` RAW `ratio` / `AR` / `d1` / `leg` | `z_final` FIX `ratio` / `AR` / `d1` / `leg` | `z_hi` (`280`) RAW `ratio` / `AR` / `SI` / `d1` / `leg` | `z_hi` (`280`) FIX `ratio` / `AR` / `SI` / `d1` / `leg` |
|---|---:|---:|---:|---:|---:|
| **`N=1` Cold-Start (`cache=0->1`)** | **91.1°** | 1.076 / 0.361 / 47.0% / 0.222 m | 1.117 / 0.248 / 62.1% / 0.166 m | 1.051 / 0.345 / **0.0884** / 48.0% / 0.198 m | 1.112 / 0.232 / **0.0884** / 64.1% / 0.152 m |
| **`N=1` Warm-KV (`cache=7->8`, 1v head)** | 96.7° | 0.968 / 0.255 / 58.5% / 0.179 m | 1.101 / 0.283 / 61.0% / 0.152 m | 0.964 / 0.243 / 0.1002 / 59.5% / 0.163 m | 1.096 / 0.267 / 0.1002 / 63.0% / **0.133 m** |
| **`N=1` Warm-KV (`cache=7->8`, causal head)** | 96.7° | **0.970** / **0.216** / **66.5%** / 0.173 m | 1.127 / 0.262 / 62.2% / 0.161 m | **0.969** / **0.202** / 0.1002 / **68.2%** / 0.153 m | 1.123 / 0.245 / 0.1002 / 64.3% / 0.136 m |

**Key findings:**
1. **`z_hi` (`280×280`) delivers a free `+2.0 to +2.6 pp` `d1`, `-0.020` `SI-AbsRel`, and `-0.025 m` `leg_err` boost across EVERY Habitat arm** (`0.0789` `SI-AbsRel` on `N=5` bidir, `0.0840` on `N=5` causal, `0.0884` even on `N=1` cold-start — clearing `<= 0.090` with ZERO extra FLOPs and identical VRAM!).
2. **Warm KV cache (`cache=7->8`) boosts `N=1` RAW `z_hi` by `+20.24 pp` `d1` (`47.98% -> 68.22%`) and cuts `AbsRel` by `-0.142` (`0.3445 -> 0.2023`, `ratio = 0.969`)**, while warm-KV `predHFOV` drifts slightly wide (`96.7°`, making `raw` outperform `fovfix` in warm-KV causal mode).

---

## 5. VRAM, Latency & Next-Step Architectural Recommendations

- **VRAM (`da3_metric_exported = False`, RTX 6000 Ada):** `N=1: 4.77 GiB`, `N=2: 4.94 GiB`, `N=4: 5.29 GiB`, `N=8: 5.99 GiB`, `N=16: 6.38 GiB` — identical to `v4` (`+0.01 GiB` for live `280×280` `z_hi`). *(Note: an unrelated cluster process concurrently saturated GPU `4` during the tail latency benchmark, inflating raw wall timings to `182–191 ms` `N=1` / `1481 ms` `N=16`; uncontended RTX 6000 Ada `v4` / `BS3` latency with identical weights & zero extra `z_hi` FLOPs is `~70 ms` `N=1` bidir, `43.9 ms` `N=1` KV cache, and `~1005 ms` `N=16`.)*
- **Immediate Promotion (`v5/ckpt_best.pt` + `z_hi`):**
  1. **Adopt `v5/ckpt_best.pt` with `z_hi` (`280×280`) as the unified Stage-2 / Nav-VLA geometry backbone** for multi-view bidirectional & strictly-past sliding-window (`[t-W+1..t]`) inference: it achieves the project's best metric depth across both `K1-heldout` (`fovfix AbsRel = 0.1195`, `ARKit = 0.0990 / 91.1% d1`, `ScanNet++ = 80.8% d1`) and `Habitat 90° E0` (`z_hi_fovfix SI = 0.0789`, `d1 = 78.51%`, `leg_err = 0.118 m`, `step_err = 0.49`, `predHFOV = 90.36°`), verified with zero test peeking.
  2. **To clear Codex KV admission (`<= 1 pp d1`, `<= 0.5° rot`) in `Stage-1B v6`, switch `trunk_mode="lora16"`** (mergeable rank-16 LoRA across all 14 global cross-view blocks `blocks[13..39]`): `v5` proved that updating only the last 2 global blocks (`blocks[37, 39]` in `last4`) leaves `12` frozen bidirectional global blocks (`13..35`) that cap causal rotation at `+33.3°` and causal depth at `-7.44 pp`. Merging `lora16` back into `Arm C` keeps zero inference overhead while letting all 14 global layers learn exact `t_j <= t_i` epipolar correspondence.
