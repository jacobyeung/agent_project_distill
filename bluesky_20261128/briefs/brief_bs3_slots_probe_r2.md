# Resume `bs3_slots_probe` (r2) — Finish Controlled `G0` vs `BS3` `GeoControlSlotsV2` A/B Probe on `2-28` GPU `7` & Report

You hit `--max-turns 45` right after caching all `233` K1 captures (`4,454` frames) of `Arm C Step-1k` features in `work_bs3_slots_probe/probe_data/` and starting `run_ab_probe.py` on GPU `7`.
**GPU Allocation:** Use `trinity-2-28` GPU `7` ONLY (wrap every GPU command in `/data3/shared/scripts/vnice/vnice.sh`, `CUDA_VISIBLE_DEVICES=7`). **NEVER touch GPUs 0..3 (`mgaur`), GPU `4` (`Stage-1B-Geom`), GPU `5` (`R2R-CE` shards), or GPU `6` (`bs3_fast_causal`).**
**Write Scope:** `/scratch/jjyeung/orch_home_distill/work_bs3_slots_probe/` and `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_bs3_slots_probe.md` ONLY (**DO NOT edit `spatial_v2/`**).

## Finish These Exact Steps Now
1. Fix the bug you were inspecting in `geo_slots_v2.py` / `run_ab_probe.py` and confirm `pytest work_bs3_slots_probe/test_slots_v2.py` is 100% PASS (`SE(3)` equivariance, mirror parity, streaming causality, `P0.5` prompt-only masking, `P1.8` rotated covariance `R @ Sigma @ R^T`, `action_loss`-only gradient flow).
2. Run the full equal-budget controlled A/B probe (`G0 GeoControlSlots` baseline vs `BS3 GeoControlSlotsV2` using the cached `probe_data/` + `stage1b_mask_targets/` on GPU `7` `vnice.sh`), measuring on the strictly room-disjoint held-out dev split (`thresh_calib=20` rooms for threshold selection, held-out `eval_dev` for final numbers):
   - `<1%` micro-positive recall & overall mask/box recall
   - Empty-frame FPR at `thresh_calib`-fixed threshold (`≤5%` gate)
   - Identical-category relational disambiguation accuracy + causal slot-swap intervention flip test
   - Cross-view physical viewpoint-change transformed 3D position error & identity match
   - Exact latency (`ms`) and VRAM (`MiB`) overhead of `GeoControlSlotsV2` vs `G0`
3. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_bs3_slots_probe.md` with full A/B tables, pytest receipts, and strict **PROMOTE / KILL** verdict against `Astra BS3` bars.
