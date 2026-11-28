# Task: Build Zero-Leak Offline `C2`-Filtered `SAM 3` Eroded Masklet & Empty-Frame Distillation Targets for `Spatial-V2` `Stage-1B`

**Host / GPU:** `trinity-2-28` GPU `6` ONLY (wrap ALL GPU Python commands in `/data3/shared/scripts/vnice/vnice.sh`, set `CUDA_VISIBLE_DEVICES=6`). **NEVER touch GPUs 0..3 (`mgaur`) or GPUs 4, 5, 7.**
**Workspace:** `/scratch/jjyeung/orch_home_distill/work_c2_mask_targets/` (DO NOT edit `/scratch/jjyeung/orch_home_distill/spatial_v2/` — another worker is closing `G0` there).
**Hard Constraints:** Zero deletion (`rm_guard`), zero Git commands, zero broad NFS scans, zero `/data2`/`/home` writes (keep all caches/outputs under `/scratch/jjyeung/`).

## Context & Goal
`Astra 6.2`'s master plan (`bluesky_20261128/reports/astra62_e2e_master_plan_20261128.md` lines 61 & 67) and `C2` (`bluesky_20261128/reports/result_c2_sam3_lora.md`) + `E05 v2` (`audit_e05_v2_s1_and_scale.md`) proved:
1. `E05 v2` `Argon ∩ Carbon` `consensus_box_1000` achieves `0.9128` p10 IoU on `<1%` micro-positives (fixing ScanNet++ 8–20 px 2D raster shifts where projected GT masks were slightly misaligned).
2. `C2` (`SAM 3` `1008×1008` detector/presence LoRA, in `/scratch/jjyeung/orch_home_distill/work_c2_sam3/`) cut empty-frame FPR `-61.6%` (`29.26% → 11.25%`) and boosted `DEV-MASK 117` `+8.46 pp`.
3. `Spatial-V2` `Stage-1B` (`native_slots.py`) needs **clean, eroded foreground masklets + verified hard-negative empty-frame labels** (NEVER raw rectangle fill!) on **train-only K1 captures** (`0` overlap with `K1-heldout`, `DEV-MASK 117`, `BENCH_v2`, `R0-dev`, `R0-rl`, `dev-S1`, `withheld-80`, `ReSTI` `scene0000..0149`, `VSTI-450`).

## Exact Deliverables
1. **Inspect existing inputs (bounded reads only):**
   - `work_c2_sam3/` (trained LoRA checkpoint + `SAM 3` `1008×1008` inference code + `K1` train manifest & `DEV-MASK 117` split definitions).
   - `e05_api_factory/runs/v2_s1/v2_s1_boxes.jsonl` (`440` audited consensus boxes) AND current snapshot of `e05_api_factory/runs/v2_s2/v2_s2_boxes.jsonl` (read-only snapshot — `PID 54413` is actively appending to it!).
   - Also check K1 train projected 3D instance masks (`K1` train rooms `n=214` / `233` captures) so we combine BOTH:
     - **(a) `E05 v2` `consensus_box_1000` -> offline `C2`-LoRA `SAM 3` box-prompted `1008×1008` mask extraction + 1-px morphological erosion**, filtered for valid foreground area (`>0` and `<0.90` of box area, falling back/rejecting degenerate blobs cleanly) and reporting acceptance/rejection stats by area bucket (`<1%`, `1–5%`, `>5%`), AND
     - **(b) K1 train verified positives (especially `<1%` micro-positives & clutter) + verified empty-frame hard negatives** (using `C2` LoRA presence score + K1 GT absence verification so every empty negative is 100% verified absent!).
2. **Enforce Fail-Closed Zero-Leak Split Guard:**
   - Import/reuse the exact exclusion lists from `e05_api_factory/` or `spatial_v2/dynamic_4d_schema.py` (read-only) to guarantee **0/N** captures overlap ANY held-out benchmark (`K1-heldout`, `DEV-MASK 117`, `BENCH_v2`, `R0_dev`, `R0_rl`, `dev-S1`, `withheld-80`, `ReSTI`, `VSTI-450`).
   - Run explicit canary checks in your unit test (`work_c2_mask_targets/test_mask_targets.py`) proving held-out rooms/captures are rejected.
3. **Build & Save the `Stage-1B` Grounding Target Manifest + Compressed Masklets (`/scratch/jjyeung/orch_home_distill/stage1b_mask_targets/`):**
   - Target mix aligned with `Astra 6.2` line 61: balanced sampling tags for **`~40%` micro-positive (`<1%` area)**, **`~30%` verified empty hard-negatives**, **`~30%` ordinary/clutter positives**, across all distinct admitted train captures.
   - Store clean schema per item: `capture_id`, `scene_id`, `frame_idx`, `image_path`, `query_text`, `is_present` (`0`/`1`), `area_bucket` (`micro_<1pct` | `small_1_5pct` | `regular_>5pct` | `empty`), `box_1000` (`[y1,x1,y2,x2]` or `null`), `mask_28x28_npz` (compact `uint8`/`float16` soft masklet inside canonical box + full-frame `56×56` coarse mask for `native_slots.py`), `source` (`e05_v2_c2_eroded` | `k1_gt_c2_verified` | `k1_empty_hardneg`), `c2_presence_score`, `box_mask_fill_ratio`, `split_guard_sha256`.
   - Also build a **clean train-dev split** (room-disjoint!) inside K1 train (`~10%` of train rooms, NEVER touching `K1-heldout` or `DEV-MASK 117`) for threshold calibration (`Astra 6.2` G2: "empty-frame FPR ≤5% at a train-dev-fixed threshold").
4. **Verify & Report:**
   - Run `pytest` on `work_c2_mask_targets/test_mask_targets.py` (schema, zero-leak canaries, eroded mask non-rectangularity check `fill_ratio < 0.95`, `28×28` decode round-trip, train/train-dev room disjointness).
   - Write a crisp report to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_c2_mask_targets.md` with exact counts by source/area bucket/distinct rooms, acceptance & rejection rates, fill-ratio distribution, and exact file paths ready for `Stage-1B`.
