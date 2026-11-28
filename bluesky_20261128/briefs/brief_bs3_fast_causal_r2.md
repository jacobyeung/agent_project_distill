# Resume `bs3_fast_causal` (r2) — Finish Sparse-View Distillation, Full 9.6B Batch-1 Latency Profiler & Report (`2-28` GPU `6`)

You hit `--max-turns 40` right after running `sparse_view_distill.py` (`distill_out/distill_results.json`) and inspecting `causal_arm_c.py`.
**GPU Allocation:** Use `trinity-2-28` GPU `6` ONLY (wrap every GPU command in `/data3/shared/scripts/vnice/vnice.sh`, `CUDA_VISIBLE_DEVICES=6`). **NEVER touch GPUs 0..3 (`mgaur`), GPU `4` (`Stage-1B-Geom`), GPU `5` (`fix_g0_p0_p1`), or GPU `7` (`bs3_slots_probe_r2`).**
**Write Scope:** `/scratch/jjyeung/orch_home_distill/work_bs3_fast_causal/` and `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_bs3_fast_causal.md` ONLY (**DO NOT edit `spatial_v2/`**).

## Finish These Exact Steps Now
1. Review `distill_out/distill_results.json` (fix any remaining pooling/tap issue if needed and finalize the clean `2v`/`4v`/`8v`/`16v` sparse-view & 2×2 token-pooled accuracy vs speed comparison on `K1-heldout` `n=53` against `Astra BS3`'s kill bars: `≤0.5°` rot loss, `≤1 pp` $\delta_1$ loss).
2. Write and run `work_bs3_fast_causal/profile_e2e_vla_latency.py` on `2-28` GPU `6` (`vnice.sh`): profile **TRUE end-to-end batch-1 latency** (BOTH visual paths + `Arm C` unpooled vs KV-cached vs 2×2 pooled global + `NativeDepth/Pose` + `GeoControlSlots` + real 32-layer `Qwen3.5-9B` + `QwenOFT`/`NavActionHead`, 100 warmups + 200+ measured chunks) for `N=1` (nav), `N=2` (LIBERO), `N=8`, and `N=16`, with full per-component breakdown (`ms`), `p50/p95/p99`, and peak VRAM (`GiB`).
3. Confirm `pytest work_bs3_fast_causal/test_fast_causal.py` passes 100% (`KV cache vs single-pass causal mask vs prefix recompute parity`, zero future leakage `0.0`, episode reset, `action_loss`-only gradients).
4. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_bs3_fast_causal.md` with full tables and strict **PROMOTE / KILL** verdict for each sub-component (`KV cache + single-pass causal mask` separately from `2×2 global token pooling`!).
