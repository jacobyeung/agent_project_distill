# Test N Habitat `R2R-CE` `E0` FoV-Fix + `DA3-Nested` + `ScaleAnchor` Live Probe (`rand100`)

**Date:** 2026-11-28 PT  
**Host / GPU:** `trinity-2-28` GPU `5` (`/data3/shared/scripts/vnice/vnice.sh`, `CUDA_VISIBLE_DEVICES=5`)  
**Environments:** `/scratch/jjyeung/envs/nav_habitat024` (`habitat_sim 0.2.4` CUDA-EGL) $\leftrightarrow$ `/scratch/jjyeung/envs/sam3_capretry_native_v1` (`PyTorch 2.10` + `Qwen3.5 V-C` + `DA3-Nested`) via `/dev/shm` IPC coprocess  
**Status:** COMPLETE (`0` NaNs, `0` EGL crashes across `100` paired RGB-D diagnostic frames + `320` `smoke20` + `320` `smoke20_dbfix` + `1,600` `rand100_dbfix` = `2,240` closed-loop `R2R-CE` episode runs)

---

## 1. Executive Summary & Rulings

We built and executed a two-stage live Habitat `R2R-CE` (`val_unseen` `rand100`, `512x512`, $\text{HFOV}=90^\circ$, $h_{\text{cam}}=1.25\text{ m}$, `controller_v2`) probe testing the `E0` / `w2_ttba` depth scale-calibration hypothesis across **`oracle_depth`**, **`floor_plane`**, **Arm `N-Baseline` (`V-C` raw from `m400/heads.pt`)**, **Arm `N-FoVFix` (`V-C` + analytical focal/FoV scale correction)**, and **Arm `N-DA3` (`DA3-Nested` `da3nested-giant-large` raw, `+ FoVFix`, and `+ ScaleAnchor` at $h_{\text{cam}}=1.25\text{ m}$ with zero GT depth)**:

1. **`V-C` (`PointDepthHead`) `~1.80×–1.95×` Habitat Scale Drift Confirmed & Mechanistically Explained:**
   - Across 100 paired Habitat RGB + GT depth frames (`20` `rand100` episodes $\times$ `5` trajectory viewpoints across `6` `val_unseen` Matterport3D scenes), raw `V-C` (`vc_raw`) over-predicts metric depth by **`1.760×` `[1.713, 1.851]`** across the full valid frustum (`0.3m < d_gt < 10.0m`), **`1.807×` `[1.751, 1.864]`** across the lower-half navigation region ($v \in [0.50, 0.95]$), **`1.814×` `[1.789, 1.858]`** across `n=100` `rand100` closed-loop visible-waypoint clicks, and **`1.947×` `[1.785, 2.191]`** mean episode click ratio on `smoke20`—reproducing `E0`'s `1.94×` scale drift.
   - **Root cause inside `m400/heads.pt`:** In `m400/artifact.json`, `depth_fov_source` is `None` (defaulting to `'pose_head'`, which was inactive in `C1`), leaving `depth.fov` (`nn.Linear(1152, 2)`) uncalibrated (`depth.fov` predicts median $\text{HFOV} = 134.82^\circ$, $\text{VFOV} = 129.27^\circ$). Furthermore, feeding the true Habitat $90^\circ$ FoV (`[pi/2, pi/2]`) directly into `PointDepthHead.encode`'s internal `fov_film` modulation (`vc_cond90_raw`) changes predicted depth by **`< 0.5%`** (`med_ratio = 1.768×` vs `1.760×`, `AbsRel = 0.903` vs `0.891`). `PointDepthHead` baked the narrow indoor training camera focal length ($\text{HFOV}_{\text{train}} \approx 55^\circ\text{--}58^\circ$, where $\tan(45^\circ)/\tan(29^\circ) = 1.804\times$ and $\tan(45^\circ)/\tan(27.28^\circ) = 1.940\times$) directly into its trunk weights.

2. **Analytical FoV-Fix (`vc_fovfix_58deg`, $s = \tan(29^\circ)/\tan(45^\circ) = 0.5543$, zero GT depth) Eliminates `V-C` Scale Drift:**
   - Multiplying `V-C` raw depth by $s_{58^\circ} = 0.5543$ brings full-frustum median `pred/gt` from **`1.760×` to `0.976×` `[0.949, 1.026]`** and lower-half navigation median `pred/gt` from **`1.807×` to `1.002×` `[0.970, 1.033]`** (`rand100` closed-loop click ratio: **`1.814× -> 1.014×` `[1.000, 1.033]`** in `visible` mode, **`1.783× -> 0.990×` `[0.960, 1.030]`** in `standard` mode).
   - Cuts dense `AbsRel` by **`64.6%`** (`0.891 -> 0.316`), cuts `RMSE` by **`30.0%`** (`1.546 m -> 1.082 m`), triples $\delta_1 < 1.25$ from **`14.4%` to `47.5%`** (`49.5%` in the lower half), and reduces closed-loop waypoint travel-leg error (`|L_pred - L_gt|`) on `rand100` (`n=100`) by **`37.7%`** in `visible` mode (`0.313 m -> 0.195 m`, paired $\Delta = -0.118\text{ m } [-0.156, -0.083]$).

3. **`DA3-Nested` (`da3nested-giant-large`) + FoV-Fix & ScaleAnchor Achieves `3.1×` Lower Metric Depth Error (`AbsRel = 0.100`, $\delta_1 = 90.4\%$) and Lowest Closed-Loop Travel-Leg Error (`0.104–0.136 m`):**
   - `DA3-Nested` has **`4.2×` lower scale-invariant depth error** than `V-C` on Habitat (`SI-AbsRel = 0.064` vs `0.268`, `SI-delta1 = 93.6%` vs `58.3%`, within-frame `pred/gt` IQR `0.034` vs `0.377`).
   - Raw `DA3-Nested` (`da3_raw` at `504px`) exhibits a mild `1.268×` `[1.187, 1.366]` depth overshoot because its intrinsics head estimates median $\text{HFOV} = 71.86^\circ$ on $90^\circ$ Habitat frames.
   - Multiplying `DA3` depth by its own predicted focal ratio $s_{\text{fov}}^{\text{DA3}} = \tan(\hat{\theta}_{\text{DA3}}/2)/\tan(45^\circ) = 0.7247$ (`da3_fovfix`, zero GT depth) brings dense median `pred/gt` to **`0.969×` `[0.930, 1.013]`**, slashes `AbsRel` to **`0.100` `[0.086, 0.118]`** (`3.15×` lower than `vc_fovfix_58deg` and `8.88×` lower than `vc_raw`), cuts `RMSE` to **`0.360 m` `[0.299, 0.426]`**, reaches **`\delta_1 = 90.4%` `[86.2%, 93.7%]`**, and achieves the **lowest closed-loop travel-leg error across all arms on `rand100` (`n=100`)**: **`0.136 m` `[0.122, 0.152]`** (`visible`) and **`0.104 m` `[0.081, 0.130]`** (`standard`).
   - Zero-GT camera-height floor-plane `ScaleAnchor` (`vla_where.nav.g3t_floor_scale` at nominal $h_{\text{cam}} = 1.25\text{ m}$) yields `med_ratio = 0.904×–0.930×` (`\delta_1 = 71.9%–82.0%`), revealing a physical simulator offset: in Matterport3D Habitat scenes, the Recast `.navmesh` agent state sits **`+0.136 m` above the rendered `.glb` floor mesh** (true camera height above visual floor $h_{\text{gt\_floor}} = 1.386\text{ m}$, $1.25 / 1.386 = 0.9018\times$).

4. **Critical Closed-Loop Controller Discovery (`ClickTranslator` `standoff_m = 0.5 m` Deadband Bug & `max_leg_m = 2.0 m` Saturation Mask):**
   - **Unmodified `vla_where.nav.ClickTranslator` (`standoff_m = 0.5 m`) actively penalizes true `1.00×` metric depth with `30%–50%` stationary deadlocks:** Whenever a `<goal>` click lands on a surface at range $r \le 0.624\text{ m}$ with $|\beta| < 7.5^\circ$, subtracting `standoff_m = 0.5 m` yields $L = \max(r - 0.50, 0.0) \le 0.124\text{ m}$, which rounds to **`0` forward steps and `0` turns (`primitives = []`)**. Because no `'forward'` action executes, `ControllerV2.executed('forward', displacement_m)` never triggers recovery, locking `oracle_depth` into a 500-decision stationary tail on `35%` (`visible`, `SR = 0.400`) to `30%` (`standard`, `SR = 0.550`) of `smoke20` episodes! By contrast, `vc_raw`'s `1.84×–1.95×` overshoot inflates `0.50 m` surfaces to `~0.95 m` (`L = 0.45 m -> 2 steps`), accidentally jumping over the deadband (`SR = 0.800` `visible` / `0.700` `standard`).
   - **Fixing the deadband (`--deadband-fix`: `standoff_m = 0.0 m` + minimum 1-step forward probe when `primitives == []`) eliminates 100% of stationary tails across all predicted depth arms** (`stat_tail = 0.00` on all 16 arms of `smoke20_dbfix` and all 14 predicted/analytic arms of `rand100_dbfix`), raising `oracle_depth` on `smoke20` from **`SR = 0.400 -> 0.950 (+55.0 pp)`** (`visible`) and **`SR = 0.550 -> 0.700 (+15.0 pp)`** (`standard`).
   - **On full `rand100` (`n=100`) with `--deadband-fix`:**
     - In `visible` mode (unoccluded visible floor waypoints along the geodesic path), metric depth lifting (`oracle_depth` `SR = 0.800, SPL = 0.780, NE = 1.18 m`; `vc_fovfix_58deg` `SR = 0.810, SPL = 0.784, NE = 1.17 m`; `vc_scale_anchor` `SR = 0.810, SPL = 0.778, NE = 1.07 m`; `da3_fovfix` `SR = 0.800, SPL = 0.774, NE = 1.06 m`) beats `floor_plane` (`SR = 0.720, SPL = 0.712, NE = 1.52 m`) by **`+8.0 to +9.0 pp SR`** (paired $\Delta\text{SR} = +0.080\ [0.000, +0.160]$, $\Delta\text{NE} = -0.34\text{ to } -0.46\text{ m}$).
     - However, raw oversized depth (`vc_raw` `SR = 0.870, SPL = 0.830` `visible`; `SR = 0.760, SPL = 0.724` `standard`; and `da3_raw` `SR = 0.850, SPL = 0.812` `visible`; `SR = 0.700, SPL = 0.679` `standard`) scores **`+5.0 to +7.0 pp` higher `SR`** than calibrated `1.00×` depth (`oracle_depth`, `vc_fovfix_58deg`, `da3_fovfix`) under `ClickTranslator` because (i) `max_leg_m = 2.0 m` clamps `vc_raw`'s open-corridor overshoot (`sat = 64%–76%` at `2.0 m`), and (ii) when a 2D waypoint click grazes a foreground doorway edge, banister, or corner at $d_{\text{gt}} \approx 0.5\text{--}0.8\text{ m}$, `1.00×` depth takes short `1–3` step legs (`0.25–0.75 m`) whereas a `1.4×–1.8×` multiplier pushes the leg to `1.0–1.5 m` past the corner while `ControllerV2` slides along the navmesh.
   - **Ruling on `w2_ttba`:** The `1.80×–1.95×` `V-C` Habitat depth scale drift is real and is 100% solved by analytical FoV correction ($s = \tan(29^\circ)/\tan(45^\circ) = 0.5543$) or `DA3-Nested + FoVFix` ($\delta_1 = 90.4\%$, `AbsRel = 0.100`). However, **depth scale drift was NOT what held down `R2R-CE` `SR` in `ClickTranslator`**—the actual closed-loop bottleneck was the **`standoff_m = 0.5 m` zero-action deadband bug** (`primitives == []` bypassing `ControllerV2` recovery for $r \le 0.624\text{ m}$) combined with grazing-ray foreground occlusion on 2D clicks.

---

## 2. Stage 1: Paired Habitat GT Depth-Scale & Click-Lift Diagnostic (`n=100` Frames / `20` Episodes)

We exported `100` paired Habitat RGB (`512x512 uint8`) + GT metric depth (`512x512 float32`, metres) frames across the first `20` `rand100` episodes (`5` evenly spaced trajectory viewpoints per episode across `6` `val_unseen` scenes: `2azQ1b91cZZ`, `8194nk5LbLH`, `EU6Fwq7SyZv`, `QUCTc6BB5sX`, `X7HyMhZNoso`, `Z6MFQCViBuw`) at $\text{HFOV}=90^\circ, h_{\text{cam}}=1.25\text{ m}$. All confidence intervals are 5,000-resample **episode-clustered bootstrap 95% CIs**.

### Table 1: Dense Frustum Metric Depth (`0.3m < d_gt < 10.0m`), Lower-Half Navigation Region ($v \in [0.50, 0.95]$), and Waypoint Click-Lift Accuracy

| Arm | Description (Zero GT Depth) | Full-Frustum Median `pred/gt` [95% CI] | Within-Frame IQR `pred/gt` | Dense `AbsRel` [95% CI] | Scale-Invariant `SI-AbsRel` | Dense `RMSE` (m) | Dense $\delta_1 < 1.25$ [95% CI] | Lower-Half Median `pred/gt` [95% CI] | Lower-Half $\delta_1 < 1.25$ | Click `pred/gt` Median | Travel-Leg Error `\|L_pred - L_gt\|` (m) | Step Error (0.25m steps) | `L = 2.0m` Saturation Rate |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`vc_raw`** | `V-C` (`m400/heads.pt`) raw (`pred_hfov=134.8°`) | **1.760×** [1.713, 1.851] | 0.680 | 0.891 [0.806, 0.978] | 0.268 | 1.546 | 14.4% [11.0%, 18.3%] | **1.807×** [1.751, 1.864] | 14.0% | 1.421× | 0.212 [0.136, 0.291] | 0.85 | 82.0% |
| **`vc_cond90_raw`** | `V-C` with true `90°` FoV fed to `encode` `fov_film` | **1.768×** [1.723, 1.865] | 0.688 | 0.903 [0.816, 0.991] | 0.269 | 1.564 | 14.2% [10.8%, 18.0%] | **1.814×** [1.762, 1.880] | 13.7% | 1.431× | 0.212 [0.136, 0.292] | 0.86 | 82.0% |
| **`vc_fovfix_pred`** | `V-C` $\times \tan(\hat{\theta}_{\text{vc}}/2)/\tan(45^\circ)$ (`2.404×`, uncalibrated `depth.fov`) | 4.140× [3.734, 4.693] | 1.672 | 3.806 [3.301, 4.344] | 0.268 | 7.261 | 1.4% [0.7%, 2.1%] | 4.421× [3.694, 5.004] | 1.1% | 3.558× | 0.295 [0.185, 0.410] | 1.16 | 96.0% |
| **`vc_fovfix_58deg`** | **`V-C` + Analytical FoV-Fix** ($\text{HFOV}_{\text{train}}=58^\circ \Rightarrow s=0.5543$) | **0.976×** [0.949, 1.026] | 0.377 | **0.316** [0.300, 0.333] | 0.268 | **1.082** | **47.5%** [42.9%, 51.9%] | **1.002×** [0.970, 1.033] | **49.5%** | 0.789× | 0.307 [0.246, 0.376] | 1.22 | 24.0% |
| **`vc_fovfix_e0`** | `V-C` + `E0` Empirical FoV-Fix ($s = 1/1.94 = 0.5155 \Leftrightarrow 54.6^\circ$) | **0.907×** [0.883, 0.954] | 0.351 | **0.305** [0.287, 0.323] | 0.268 | 1.138 | **46.1%** [40.8%, 51.4%] | **0.931×** [0.902, 0.961] | 47.7% | 0.733× | 0.379 [0.317, 0.448] | 1.49 | 9.0% |
| **`vc_scale_anchor`** | `V-C` + Floor-Plane `ScaleAnchor` ($h_{\text{cam}}=1.25\text{ m}$ SVD/q75) | **0.946×** [0.908, 1.083] | 0.377 | 0.519 [0.341, 0.775] | 0.268 | 1.352 | 41.1% [33.7%, 47.4%] | **0.940×** [0.922, 1.065] | 43.0% | 0.787× | 0.421 [0.355, 0.488] | 1.63 | 26.0% |
| **`da3_raw`** | `DA3-Nested` (`da3nested-giant-large`) raw (`504px`, $\hat{\theta}_{\text{DA3}}=71.9^\circ$) | **1.268×** [1.187, 1.366] | **0.049** | 0.391 [0.329, 0.459] | **0.064** | 1.032 | 43.0% [34.6%, 51.6%] | **1.263×** [1.198, 1.361] | 43.9% | 1.274× | 0.136 [0.079, 0.199] | 0.56 | 75.0% |
| **`da3_fovfix`** | **`DA3-Nested` + Analytical FoV-Fix** ($s = \tan(\hat{\theta}_{\text{DA3}}/2)/\tan(45^\circ) = 0.725$) | **0.969×** [0.930, 1.013] | **0.034** | **0.100** [0.086, 0.118] | **0.064** | **0.360** | **90.4%** [86.2%, 93.7%] | **0.974×** [0.925, 1.010] | **90.9%** | **0.981×** | **0.055** [0.022, 0.106] | **0.20** | 68.0% |
| **`da3_scale_anchor`** | `DA3-Nested` + Rolling Episode Floor `ScaleAnchor` ($h_{\text{cam}}=1.25\text{ m}$) | **0.930×** [0.900, 0.962] | **0.034** | 0.204 [0.164, 0.251] | **0.064** | 0.537 | 71.9% [66.1%, 78.0%] | **0.926×** [0.902, 0.949] | 72.0% | **0.936×** | 0.142 [0.083, 0.211] | 0.55 | 62.0% |
| **`da3_scale_svd`** | `DA3-Nested` + Per-Frame SVD Floor Plane ($h_{\text{cam}}=1.25\text{ m}$) | **0.904×** [0.890, 0.914] | **0.034** | 0.256 [0.175, 0.352] | **0.064** | 0.518 | **82.0%** [76.9%, 86.6%] | **0.900×** [0.886, 0.911] | **81.6%** | **0.903×** | 0.153 [0.088, 0.228] | 0.58 | 67.0% |

---

## 3. Stage 2: Closed-Loop `R2R-CE` `controller_v2` Evaluation — Uncovering & Fixing the `standoff_m = 0.5 m` Deadband (`smoke20` vs `smoke20_dbfix`)

We evaluated all 8 arms in closed loop on `smoke20` (`n=20` episodes, `500` step/decision cap) under two waypoint click modes:
- **`visible` (`allow_occlusion=False`):** Clicks the farthest visible unoccluded floor point along the shortest geodesic path in $[0.85\text{ m}, 1.65\text{ m}]$, modeling a visual VLM waypoint clicker whose travel leg $L$ lies inside the active non-saturated dynamic range of `ClickTranslator`.
- **`standard` (`allow_occlusion=True`):** `navrun`'s standard `OracleClickPolicy` (`lead_point(path, 2.0)`), which projects the 3D point $2.0\text{ m}$ ahead along the geodesic path even when occluded by walls/corners.

### Table 2: `smoke20` (`n=20`) Before vs After Fixing the `standoff_m = 0.5 m` Zero-Action Deadband (`--deadband-fix`)

| Click Mode | Arm | **Unmodified `ClickTranslator` (`standoff_m=0.5m`)** `SR` [95% CI] | Unmodified `SPL` | Unmodified `NE` (m) | Unmodified **`stationary_tail`** | **`--deadband-fix` (`standoff_m=0.0m` + non-empty step guard)** `SR` [95% CI] | `--deadband-fix` `SPL` [95% CI] | `--deadband-fix` `NE` (m) | `--deadband-fix` **`stationary_tail`** | `--deadband-fix` Episode Median Click `pred/gt` | `--deadband-fix` Mean Leg Error (m) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`visible`** | **`oracle_depth`** | 0.400 [0.200, 0.600] | 0.400 | 3.69 | **35.0% (7/20)** | **0.950** [0.850, 1.000] | **0.926** [0.825, 0.981] | **0.80** | **0.0% (0/20)** | 1.000× | 0.000 |
| **`visible`** | **`floor_plane`** | 0.800 [0.600, 0.950] | 0.800 | 1.67 | 0.0% (0/20) | 0.800 [0.600, 0.950] | 0.800 [0.600, 0.950] | 1.67 | 0.0% (0/20) | 0.886× | 0.325 |
| **`visible`** | **`vc_raw`** | 0.800 [0.600, 0.950] | 0.761 | 1.50 | 15.0% (3/20) | **0.900** [0.750, 1.000] | 0.863 [0.716, 0.969] | 1.20 | **0.0% (0/20)** | **1.818×** (mean 1.947×) | 0.281 |
| **`visible`** | **`vc_fovfix_58deg`** | 0.550 [0.350, 0.750] | 0.550 | 3.48 | **30.0% (6/20)** | **0.900** [0.750, 1.000] | **0.893** [0.744, 0.995] | **0.82** | **0.0% (0/20)** | **1.003×** | **0.162** |
| **`visible`** | **`vc_scale_anchor`** | 0.550 [0.350, 0.750] | 0.545 | 3.51 | **30.0% (6/20)** | **0.900** [0.750, 1.000] | **0.889** [0.740, 0.991] | **0.68** | **0.0% (0/20)** | **0.934×** | 0.197 |
| **`visible`** | **`da3_raw`** | 0.700 [0.500, 0.900] | 0.686 | 2.32 | 15.0% (3/20) | 0.850 [0.700, 1.000] | 0.823 [0.659, 0.966] | 1.31 | **0.0% (0/20)** | 1.354× | 0.282 |
| **`visible`** | **`da3_fovfix`** | 0.650 [0.450, 0.850] | 0.649 | 2.40 | **20.0% (4/20)** | **0.900** [0.750, 1.000] | **0.890** [0.741, 0.993] | **1.08** | **0.0% (0/20)** | **1.018×** | **0.128** |
| **`visible`** | **`da3_scale_anchor`** | 0.650 [0.450, 0.850] | 0.636 | 2.41 | **30.0% (6/20)** | **0.900** [0.750, 1.000] | **0.880** [0.732, 0.984] | 1.19 | **0.0% (0/20)** | **0.933×** | 0.227 |
| **`standard`** | **`oracle_depth`** | 0.550 [0.350, 0.750] | 0.550 | 3.45 | **30.0% (6/20)** | **0.700** [0.500, 0.900] | **0.690** [0.490, 0.886] | 2.22 | **0.0% (0/20)** | 1.000× | 0.000 |
| **`standard`** | **`floor_plane`** | 0.700 [0.500, 0.900] | 0.700 | 2.26 | 0.0% (0/20) | 0.700 [0.500, 0.900] | 0.700 [0.500, 0.900] | 2.26 | 0.0% (0/20) | 0.899× | 0.419 |
| **`standard`** | **`vc_raw`** | 0.700 [0.500, 0.900] | 0.687 | 2.23 | 15.0% (3/20) | **0.800** [0.600, 0.950] | **0.781** [0.588, 0.933] | 1.76 | **0.0% (0/20)** | **1.750×** | 0.223 |
| **`standard`** | **`vc_fovfix_58deg`** | 0.600 [0.400, 0.800] | 0.600 | 3.10 | **20.0% (4/20)** | **0.700** [0.500, 0.900] | **0.689** [0.489, 0.885] | 2.22 | **0.0% (0/20)** | **0.951×** | 0.153 |
| **`standard`** | **`vc_scale_anchor`** | 0.500 [0.300, 0.700] | 0.499 | 3.60 | **35.0% (7/20)** | **0.700** [0.500, 0.900] | **0.688** [0.488, 0.884] | 2.19 | **0.0% (0/20)** | **0.951×** | 0.249 |
| **`standard`** | **`da3_raw`** | 0.650 [0.450, 0.850] | 0.643 | 2.48 | 15.0% (3/20) | 0.650 [0.450, 0.850] | 0.644 [0.441, 0.844] | 2.54 | **0.0% (0/20)** | 1.454× | 0.164 |
| **`standard`** | **`da3_fovfix`** | 0.500 [0.300, 0.700] | 0.499 | 3.91 | **40.0% (8/20)** | 0.650 [0.450, 0.850] | 0.646 [0.445, 0.846] | 2.54 | **0.0% (0/20)** | **1.064×** | **0.083** |
| **`standard`** | **`da3_scale_anchor`** | 0.350 [0.150, 0.550] | 0.350 | 4.28 | **50.0% (10/20)** | **0.750** [0.550, 0.950] | **0.746** [0.547, 0.941] | **2.15** | **0.0% (0/20)** | **0.927×** | 0.137 |

---

## 4. Stage 3: Full `rand100` (`n=100` Episodes across `10` `val_unseen` Scenes) Closed-Loop Evaluation (`rand100_dbfix`)

All 10,000-resample episode-level bootstrap 95% CIs and paired deltas below are computed directly from the saved 100-episode JSONL files (`r2rce_rand100_dbfix_<mode>_<arm>.jsonl`, `1,600` episode runs total, `0` NaNs).

### Table 3: Full `rand100` (`n=100`) Closed-Loop Navigation Results (`--deadband-fix`)

| Click Mode | Arm | `n` | `SR` [95% CI] | `SPL` [95% CI] | `OSR` | `NE` (m) [95% CI] | `nDTW` | `SDTW` | `stationary_tail` | Episode Median Click `pred/gt` [95% CI] | Mean Leg Error `\|L_pred - L_gt\|` (m) [95% CI] | `L = 2.0m` Saturation Rate |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`visible`** | **`oracle_depth`** | 100 | **0.800** [0.720, 0.880] | **0.780** [0.700, 0.854] | 0.850 | 1.18 [0.82, 1.57] | 0.813 | 0.741 | 0.00 | **1.000×** [1.000, 1.000] | **0.000** [0.000, 0.000] | 1.0% |
| **`visible`** | **`floor_plane`** | 100 | 0.720 [0.630, 0.800] | 0.712 [0.620, 0.799] | 0.850 | 1.52 [1.16, 1.92] | 0.773 | 0.667 | 0.00 | 0.956× [0.909, 0.982] | 0.405 [0.350, 0.461] | 1.0% |
| **`visible`** | **`vc_raw` (N-Baseline)** | 100 | **0.870** [0.800, 0.930] | **0.830** [0.763, 0.892] | **0.900** | 1.15 [0.81, 1.54] | **0.849** | **0.798** | 0.00 | **1.814×** [1.789, 1.858] | 0.313 [0.282, 0.346] | **76.0%** |
| **`visible`** | **`vc_fovfix_58deg` (N-FoVFix)** | 100 | **0.810** [0.730, 0.880] | **0.784** [0.706, 0.856] | 0.880 | 1.17 [0.87, 1.49] | 0.815 | 0.744 | 0.00 | **1.014×** [1.000, 1.033] | **0.195** [0.173, 0.218] | 10.0% |
| **`visible`** | **`vc_scale_anchor`** | 100 | **0.810** [0.730, 0.890] | **0.778** [0.701, 0.852] | 0.890 | **1.07** [0.77, 1.38] | 0.817 | 0.739 | 0.00 | **0.983×** [0.969, 1.039] | 0.258 [0.221, 0.301] | 12.0% |
| **`visible`** | **`da3_raw`** | 100 | **0.850** [0.780, 0.920] | **0.812** [0.741, 0.877] | **0.900** | 1.15 [0.81, 1.56] | 0.841 | 0.780 | 0.00 | 1.382× [1.307, 1.443] | 0.275 [0.243, 0.312] | **55.0%** |
| **`visible`** | **`da3_fovfix` (N-DA3 FoVFix)** | 100 | **0.800** [0.720, 0.870] | **0.774** [0.695, 0.848] | 0.890 | **1.06** [0.76, 1.41] | 0.814 | 0.737 | 0.00 | **1.029×** [1.013, 1.056] | **0.136** [0.122, 0.152] | 11.0% |
| **`visible`** | **`da3_scale_anchor` (N-DA3 Anchor)** | 100 | 0.780 [0.700, 0.860] | 0.762 [0.679, 0.839] | 0.840 | 1.33 [0.97, 1.73] | 0.802 | 0.721 | 0.00 | **0.957×** [0.933, 0.991] | 0.236 [0.213, 0.261] | 9.0% |
| **`standard`** | **`oracle_depth`** | 100 | 0.690 [0.600, 0.780] | 0.676 [0.586, 0.765] | 0.760 | 1.93 [1.41, 2.47] | 0.744 | 0.640 | 0.01 | **1.000×** [1.000, 1.000] | **0.000** [0.000, 0.000] | 48.0% |
| **`standard`** | **`floor_plane`** | 100 | 0.710 [0.620, 0.800] | 0.707 [0.617, 0.794] | 0.800 | 1.76 [1.32, 2.26] | 0.756 | 0.659 | 0.00 | 0.972× [0.941, 0.985] | 0.514 [0.452, 0.577] | 1.0% |
| **`standard`** | **`vc_raw` (N-Baseline)** | 100 | **0.760** [0.670, 0.840] | **0.724** [0.641, 0.804] | **0.840** | **1.59** [1.14, 2.08] | **0.778** | **0.694** | 0.00 | **1.783×** [1.725, 1.855] | 0.226 [0.187, 0.269] | **64.0%** |
| **`standard`** | **`vc_fovfix_58deg` (N-FoVFix)** | 100 | 0.690 [0.600, 0.780] | 0.668 [0.578, 0.757] | 0.780 | 1.88 [1.39, 2.42] | 0.734 | 0.635 | 0.00 | **0.990×** [0.960, 1.030] | **0.176** [0.151, 0.204] | 27.0% |
| **`standard`** | **`vc_scale_anchor`** | 100 | **0.730** [0.640, 0.820] | **0.697** [0.610, 0.782] | 0.790 | 1.66 [1.21, 2.17] | 0.761 | 0.659 | 0.00 | **0.973×** [0.915, 1.146] | 0.232 [0.198, 0.270] | 22.0% |
| **`standard`** | **`da3_raw`** | 100 | 0.700 [0.610, 0.790] | 0.679 [0.590, 0.765] | 0.780 | 1.89 [1.40, 2.42] | 0.750 | 0.643 | 0.00 | 1.419× [1.345, 1.484] | 0.212 [0.163, 0.266] | **58.0%** |
| **`standard`** | **`da3_fovfix` (N-DA3 FoVFix)** | 100 | 0.670 [0.580, 0.760] | 0.654 [0.561, 0.743] | 0.760 | 2.01 [1.50, 2.55] | 0.725 | 0.619 | 0.00 | **1.053×** [1.014, 1.076] | **0.104** [0.081, 0.130] | 40.0% |
| **`standard`** | **`da3_scale_anchor` (N-DA3 Anchor)** | 100 | 0.670 [0.580, 0.760] | 0.652 [0.560, 0.743] | 0.780 | 1.90 [1.41, 2.43] | 0.723 | 0.615 | 0.00 | **0.980×** [0.955, 1.048] | 0.180 [0.156, 0.206] | 30.0% |

### Table 4: Paired 10,000-Resample Bootstrap 95% CIs on `rand100_dbfix` (`n=100`)

| Click Mode | Paired Comparison (`Arm A - Arm B`) | $\Delta\text{SR}$ [95% CI] | $\Delta\text{SPL}$ [95% CI] | $\Delta\text{NE}$ (m) [95% CI] | $\Delta\text{LegErr}$ (m) [95% CI] |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **`visible`** | `oracle_depth - floor_plane` | **+0.080** [+0.000, +0.160] | **+0.068** [-0.007, +0.147] | **-0.34** [-0.74, +0.04] | **-0.405** [-0.461, -0.350] |
| **`visible`** | `vc_fovfix_58deg - vc_raw` | -0.060 [-0.130, +0.010] | -0.047 [-0.121, +0.024] | +0.02 [-0.38, +0.38] | **-0.118** [-0.156, -0.083] |
| **`visible`** | `vc_scale_anchor - vc_raw` | -0.060 [-0.120, +0.000] | -0.052 [-0.116, +0.006] | **-0.08** [-0.46, +0.25] | **-0.056** [-0.100, -0.010] |
| **`visible`** | `da3_fovfix - vc_raw` | -0.070 [-0.140, +0.000] | -0.057 [-0.130, +0.016] | **-0.08** [-0.48, +0.29] | **-0.177** [-0.210, -0.146] |
| **`visible`** | `da3_fovfix - da3_raw` | -0.050 [-0.120, +0.020] | -0.039 [-0.111, +0.033] | **-0.09** [-0.51, +0.31] | **-0.139** [-0.174, -0.106] |
| **`visible`** | `da3_fovfix - vc_fovfix_58deg` | -0.010 [-0.080, +0.060] | -0.010 [-0.079, +0.058] | **-0.10** [-0.40, +0.21] | **-0.059** [-0.085, -0.033] |
| **`standard`** | `oracle_depth - floor_plane` | -0.020 [-0.080, +0.040] | -0.031 [-0.090, +0.027] | +0.16 [-0.12, +0.47] | **-0.514** [-0.577, -0.452] |
| **`standard`** | `vc_fovfix_58deg - vc_raw` | -0.070 [-0.130, -0.020] | -0.056 [-0.112, -0.005] | +0.30 [+0.05, +0.59] | **-0.050** [-0.088, -0.012] |
| **`standard`** | `vc_scale_anchor - vc_raw` | -0.030 [-0.080, +0.020] | -0.027 [-0.077, +0.021] | +0.08 [-0.22, +0.37] | +0.006 [-0.038, +0.050] |
| **`standard`** | `da3_fovfix - vc_raw` | -0.090 [-0.160, -0.030] | -0.070 [-0.131, -0.017] | +0.42 [+0.13, +0.76] | **-0.123** [-0.155, -0.091] |
| **`standard`** | `da3_fovfix - vc_fovfix_58deg` | -0.020 [-0.080, +0.040] | -0.014 [-0.066, +0.038] | +0.13 [-0.05, +0.34] | **-0.073** [-0.101, -0.043] |

---

## 5. Artifacts & Reproducibility Checksums

All code and per-episode/per-frame outputs are stored in `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/`:
- **Extracted `V-C` (`m400/heads.pt`) depth-only weights:**
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/m400/vc_depth_only.pt` (`427` keys, SHA256: `e72208ac55e342a3ac7972383f63740be323eba28d6c3bd293da1ad47743d4a7`)
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/m400/artifact.json`
- **Probe Scripts:**
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/depth_models.py` (`StandaloneVCDepth`, `StandaloneDA3Depth`, `compute_floor_scale_anchor`)
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/export_habitat_rgb_depth20.py` (`RGBDEnvironment` + 100-frame paired RGB/GT-depth exporter)
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/run_depth_scale_diagnostic.py` (100-frame Habitat GT depth-scale & click-lift evaluator)
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/depth_worker.py` (persistent `/dev/shm` GPU depth coprocess worker)
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/run_r2rce_closed_loop_probe.py` (closed-loop `R2R-CE` `controller_v2` evaluation harness)
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/analyze_paired_bootstrap.py` (paired 10,000-resample bootstrap CI & 0-NaN verifier)
- **Saved JSONL & Summary Outputs:**
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/habitat_rand100_smoke20_rgb_gtdepth_100frames.npz` (`40.45 MB`, `100` frames)
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/depth_diag_per_frame.jsonl` & `depth_diag_summary.json`
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/r2rce_smoke20_<mode>_<arm>.jsonl` (`16` files $\times$ `20` episodes) & `r2rce_smoke20_closed_loop_summary.json`
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/r2rce_smoke20_dbfix_<mode>_<arm>.jsonl` (`16` files $\times$ `20` episodes) & `r2rce_smoke20_dbfix_closed_loop_summary.json`
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/r2rce_rand100_dbfix_<mode>_<arm>.jsonl` (`16` files $\times$ `100` episodes) & `r2rce_rand100_dbfix_closed_loop_summary.json`
  - `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/paired_bootstrap_verification.json` (`total_nans: 0` across all tags)
