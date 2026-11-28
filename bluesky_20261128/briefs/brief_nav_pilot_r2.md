# Resume `nav_e2e_pilot_n0_n1` (r2) — Run Matched `N0` vs `N1` Native E2E `R2R-CE` Pilot on GPU `6` & Report

Your previous `gemini-agent` proxy briefly hit a 5-second CPU-load liveliness timeout at `20:37Z`.
**GPU Allocation:** `trinity-2-28` GPU `6` ONLY (`CUDA_VISIBLE_DEVICES=6`, `OMP_NUM_THREADS=4`, `/data3/shared/scripts/vnice/vnice.sh`). **NEVER touch GPUs 0..3, 4, 5, or 7.** Always set `OMP_NUM_THREADS=4` and `--num-workers 0` (or `<=2`) so CPU threads stay light.

Continue cleanly from where you left off in `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/` to complete:
1. Matched `N1` (`step-544`) vs `N0` (base `Qwen3.5-9B`) `400–500`-step training pilots over `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/shards_train_10pct_s0` (`62,749` steps, identical class weights / hyperparameters / seed `17`, `48/48` `fp32` `GatedDeltaNet`).
2. Paired closed-loop Habitat rollout (`eval_nav_closed_loop.py`) of BOTH exported bundles on `rand100` (`50` or `100` paired eps, `val_unseen_600_s0` untouched!), reporting `SR`, `SPL`, `OSR`, `NE`, `nDTW`, `SDTW`, `STOP` recall/rate, collisions, scene-clustered 95% CIs, and real batch-1 p50/p95 latency.
3. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_nav_e2e_pilot_n0_n1.md`.
