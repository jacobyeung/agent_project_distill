# Resume `bs3_fast_causal` (r3) — Close Sparse-View Verdict (KILL 2×2 Pooling, PROMOTE Causal Mask+KV Cache), Profile Real 9.6B Batch-1 Latency & Report

You hit `--max-turns 30` while `sparse_view_distill.py` was running step `400/550` on GPU `6` (`s400_8v_causal_armc rot_med=45.70deg, d1=68.71%` — already clearly tripped `Astra BS3`'s `>0.5°` / `>1 pp` kill bar for 2×2 global token pooling!).
**GPU Allocation:** `trinity-2-28` GPU `6` ONLY (`vnice.sh`, `CUDA_VISIBLE_DEVICES=6`). **NEVER touch GPUs 0..3, 4, 5, or 7.**

## Finish These Exact Steps Now (Fast!)
1. Check if `distill_pooled.log` finished (wait briefly or let it finish final eval; do NOT spend more time trying to rescue 2×2 global pooling — record its clean falsification/KILL against `Astra BS3`'s `<=0.5° / <=1 pp` bar!). Also record the **unpooled** `2v`/`4v`/`8v`/`16v` single-pass causal mask & KV-cache speed + accuracy on `K1-heldout` (`n=53`)!
2. Write & run `work_bs3_fast_causal/profile_e2e_vla_latency.py` on GPU `6` (`vnice.sh`) measuring **TRUE end-to-end batch-1 latency (ms) and peak VRAM (GiB)** for **unpooled `Arm C` (prefix-recompute vs single-pass causal mask vs bounded KV cache) + `NativeDepth/Pose` + `GeoControlSlots` + real 32-layer `Qwen3.5-9B` + `QwenOFT`/`NavActionHead`** at `N=1` (nav + `W=8` cache), `N=2` (LIBERO `agentview+wrist`), `N=8`, and `N=16`!
3. Confirm `pytest work_bs3_fast_causal/test_fast_causal.py` passes 100%.
4. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_bs3_fast_causal.md` with exact tables and separate verdicts: **PROMOTE** `single-pass causal mask + bounded KV cache` (`<8e-7` fp32 parity) vs **KILL** `2×2 global token pooling` (`45.7°` rot regression).
