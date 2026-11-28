# Resume `stage1b_geom_v1` (r2) — Resume `v3` From Saved `ckpt_step_000500.pt` to Step `1,500` on GPU `4` & Write Report

Your previous `gemini-agent` proxy briefly hit a 5-second CPU-load liveliness timeout at `20:37Z` (`ckpt_step_000500.pt` is intact: `K1 d1 = 78.60% (fix=78.60%)`, `AbsRel = 0.1545`, `FoV = 3.85%`, `grav = 4.28°`, `rot = 8.67°`).
**GPU Allocation:** `trinity-2-28` GPU `4` ONLY (`CUDA_VISIBLE_DEVICES=4`, `OMP_NUM_THREADS=4`, `/data3/shared/scripts/vnice/vnice.sh`). **NEVER touch GPUs 0..3, 5, 6, or 7.**

## Finish These Steps Cleanly
1. Resume `Stage-1B-Geom v3` (`spatial_v2/runs/stage1b_geom_v1/v3/`) cleanly from `ckpt_step_000500.pt` (adding a `--resume` flag to `train_stage1b_geom.py` if not already present, keeping `OMP_NUM_THREADS=4` and `num_workers <= 2` so CPU load stays gentle!) through Step `1,500`, logging Step `750`, `1,000`, `1,250`, and `1,500` evaluations on BOTH `K1-heldout` (`n=53`) and `Habitat 90° E0` (`100` frames) with `da3_metric_exported=False`.
2. Note on `Hab90` at Step 500 (`ratio=0.808 raw / 0.733 fix`, `predHFOV=82.7°`): observe whether `v3` converges to `Hab90 d1 >= 85%` by Step 1,000–1,500; if `K1 d1` clears `>=90%` while `Hab90` still has a residual constant scale offset on `N=1`, include an explicit `N=1` vs `N=16` diagnostic breakdown in your report so we know the exact fix for Stage-2!
3. Run final `eval_stage1b_geom.py` on `ckpt_best.pt` (`da3_metric_exported=False`, recording exact `K1-heldout` overall + per-dataset, `Habitat 90° E0` raw + fovfix + leg error, and batch-1 latency `N=1,2,4,8,16`) and write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_stage1b_geom_v1.md`.
