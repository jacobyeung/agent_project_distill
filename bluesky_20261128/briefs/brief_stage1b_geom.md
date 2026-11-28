# Task: Launch `Stage-1B` Native Metric Depth, FoV-Normalized Scale, Gravity & Pose Distillation (`Spatial-V2`, `2-28` GPU `4`)

**Host / GPU:** `trinity-2-28` GPU `4` ONLY (wrap ALL GPU Python commands in `/data3/shared/scripts/vnice/vnice.sh`, set `CUDA_VISIBLE_DEVICES=4`). **NEVER touch GPUs 0..3 (`mgaur`), GPU `5` (`build_nav_e2e_vla`), GPU `6` (`build_c2_mask_targets`), or GPU `7` (`upgrade_slots_bs3_probe`).**
**Write Scope (Zero Conflict!):** Create NEW standalone files ONLY:
- `/scratch/jjyeung/orch_home_distill/spatial_v2/train_stage1b_geom.py`
- `/scratch/jjyeung/orch_home_distill/spatial_v2/eval_stage1b_geom.py`
- `/scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/`
- `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_stage1b_geom_v1.md`
**DO NOT edit existing `spatial_v2/{arm_c_loader,native_depth,native_slots,stage2_model,stage2_data,train_stage2,fast_eval,config}.py`** while Codex `gpt-6-astra` is auditing `G0`! Import them cleanly read-only (and subclass/wrap in `train_stage1b_geom.py` if any small helper is needed).
**Hard Constraints:** Zero deletion (`rm_guard`), zero Git commands, zero broad NFS scans, zero `/data2`/`/home` writes.

## Scientific Goal (`Astra 6.2` `Stage-1B` & `G1` Gate)
In `G0`, `Arm C` (`kt6_s1a_arm_c_v1/ckpt_step_001000.pt`) already clears every `K1-heldout` gate (`rot_med 7.64°`, `92.4% <15°`, `trans_dir 9.48°`, `AbsRel 0.0909`, `d1 95.38%`, `grav 4.53°`, `FoV 5.07%`), **BUT** its depth still relied on the extra `da3_metric` ViT (`include_metric_teacher=True`), while the deployable `NativeMetricDepthHead` (`da3_metric_exported=False`) is untrained (`17.4% d1` on Habitat `90°` `E0`!).

**Your mission in `Stage-1B-Geom`:**
1. **Start from exact `Arm C` (`da3nested-giant-large` + `kt6_s1a_arm_c_v1/ckpt_step_001000.pt`)** using `ArmCPretrainedTrunk` + `NativeMetricDepthHead` + `NativePoseScaleGravityHead`.
2. **Drop `da3_metric` at deployment (`da3_metric_exported=False`)!** During training ONLY, supervise `NativeMetricDepthHead` (`z0` centered shape + per-view shift + shared clip log-scale) from:
   - **Ground-truth K1 metric RGB-D depth** (valid pixels masked BEFORE reductions, log denominators!) across all `233` clean K1 train captures (`214` rooms, `0` leaks against `K1-heldout` `n=53` / `BENCH_v2` / `ReSTI` / `VSTI-450` / `R0` — reuse `RoomExclusionGuard` / `stage1a_arm_c.py` exact K1 train/heldout loader!), AND
   - **Offline/frozen `da3_metric` distillation** where GT RGB-D has holes/missing pixels (so `z0` learns crisp dense metric depth everywhere!).
3. **Train Focal/FoV Generalization Explicitly (`GaugeTwin` Intrinsics/Crop Augmentation!):**
   - Remember why `V-C` failed on `90°` Habitat (`1.76×` overshoot, `14.4% d1`) and why `da3_fovfix` jumped to **`90.4% d1` (`AbsRel 0.100`, `5.5 cm` leg error)**: indoor K1 captures cluster around `55°–75°` FoV!
   - Train `NativeMetricDepthHead` + `NativePoseScaleGravityHead` with **exact focal-consistent crop/zoom + mirror `GaugeTwin` augmentations** (adjusting `K` and `z_K = z_0 · (|fx|/W)/(|fx_pred|/W)` EXACTLY once on the same raster, signed-`fx` mirror consistency, AND training `fx_pred/fy_pred` accurately!) so **`NativeMetricDepthHead` (`da3_metric_exported=False`) generalizes ZERO-SHOT to `90°` Habitat `E0`!**
4. **Preserve `Arm C`'s World-Class Pose & Gravity (`G1` Gates):**
   - Follow `Astra 6.2` line 67: freeze lower blocks `0..35`, train `blocks[36..39]` + `vit.norm` at low LR (`5e-6`), `cam_dec` residual + `NativePoseScaleGravityHead` + `NativeMetricDepthHead` at `2e-4` (AdamW, cosine decay, 50-step warmup, clip norm `1.0`, `1,000–1,500` steps — monitor val every `250` steps!).
   - Loss: `log-depth SI + metric log-scale + gradient smoothness` + `SO(3) geodesic + camera-center/direction` + `unit gravity` + `FoV log(fx/W), log(fy/H)` + `ray/pointmap` (all masked for valid pixels BEFORE reduction).
5. **Fast Falsification Eval (`eval_stage1b_geom.py`) Against ALL `G1` Gates (Zero `da3_metric` Exported!):**
   - Evaluate the exported `da3_metric_exported=False` checkpoint on:
     1. **`K1-heldout` (`n=53 × 16` views, exact `split_sha256`):** `rot_med ≤ 11°` (stretch: preserve `~7.5–8.0°`!), `rot<15° ≥ 82%` (stretch `≥90%`), `trans_dir ≤ 14°`, **`d1 ≥ 90%`** (stretch `≥93%`), `AbsRel ≤ 0.12`, **`grav ≤ 6°`** (`~4.5°`), `FoV err ≤ 8%`.
     2. **Zero-shot `Habitat 90° E0` (`100` frames / `20` episodes, `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/habitat_rand100_smoke20_rgb_gtdepth_100frames.npz`):** BOTH `raw` AND `fovfix` (`K` supplied), checking `Astra 6.2` `G1` bar: **`med_ratio ∈ [0.95, 1.05]`**, **`AbsRel ≤ 0.13`**, **`d1 ≥ 85%`** (vs untrained `17.4%` baseline!), **`SI-AbsRel ≤ 0.09`**, and **waypoint click-lift leg error `≤ 0.10 m`**!
     3. **Batch-1 latency & VRAM (`N=1, 2, 4, 8, 16`)** with `da3_metric_exported=False`.
6. **Save Checkpoint & Write Report:**
   - Save best checkpoint (with exact `load_manifest`, `da3_metric_exported=False`, SHA256) to `/scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/ckpt_best.pt`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_stage1b_geom_v1.md` with step-0 vs 250/500/1000/1500 curves, full `K1-heldout` (overall + by-dataset) & `Habitat 90° E0` (`raw` & `fovfix`) tables, and exact `G1` PASS/FAIL verdict.
