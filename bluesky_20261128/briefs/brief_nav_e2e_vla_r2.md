# Resume `build_nav_e2e_vla` (r2) — Finish `eval_nav_closed_loop.py`, `test_nav_e2e.py`, GPU-5 Smoke & Report

You hit `--max-turns 40` right after finishing `build_split_manifest.py`, `nav_dataset.py`, `nav_policy.py`, `ds_z3_nav.json`, `train_nav_vla.py`, and `orchard_train_nav_vla.sh`.
**GPU Allocation:** Use `trinity-2-28` GPU `5` ONLY (wrap every GPU command in `/data3/shared/scripts/vnice/vnice.sh`, `CUDA_VISIBLE_DEVICES=5`). **NEVER touch GPUs 0..3 (`mgaur`), GPU `4`, GPU `6`, or GPU `7`.**

## Finish These Exact Steps Now
1. Write `work_nav_e2e_vla/eval_nav_closed_loop.py` (real Habitat `R2R-CE` closed-loop evaluator using `nav_habitat024` <-> `sam3_capretry_native_v1` `/dev/shm` IPC, ZERO oracle clicks, ZERO external geometry/depth/click-solver calls) and `work_nav_e2e_vla/test_nav_e2e.py`.
2. Run `build_split_manifest.py` to generate & verify the zero-leak `10%` `R2R-CE` train & `val_unseen_600_s0` manifests (`0` scene overlap with train or `Spatial-V2` pretraining).
3. Run `pytest work_nav_e2e_vla/test_nav_e2e.py` (split disjointness, strict temporal causality `t <= now`, `action_loss`-only gradient flow + `48` `fp32` `GatedDeltaNet` check, zero-external-tool static import check).
4. Run real GPU-5 `N0` (`Qwen3.5-9B`) smoke: generate tiny teacher-forced smoke shard -> 5-step training smoke -> export -> cold reload -> 5-episode closed-loop Habitat `rand100` rollout smoke, logging peak VRAM, step time, finite loss, and real batch-1 RGB -> action latency!
5. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_nav_e2e_vla_harness.md` with all receipts and exact ready-to-launch Orchard `N0`/`N1` commands.
