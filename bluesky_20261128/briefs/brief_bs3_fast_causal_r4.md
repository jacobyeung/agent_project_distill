# Resume `bs3_fast_causal` (r4) — Run `profile_e2e_vla_latency.py`, `pytest`, & Write `result_bs3_fast_causal.md` (`2-28` GPU `6`)

You just finished editing `work_bs3_fast_causal/profile_e2e_vla_latency.py` right before `--max-turns 25`.
**GPU Allocation:** `trinity-2-28` GPU `6` ONLY (`vnice.sh`, `CUDA_VISIBLE_DEVICES=6`). **NEVER touch GPUs 0..3, 4, 5, or 7.**

## Finish Fast (No Extra Refactors!)
1. Run `profile_e2e_vla_latency.py` on GPU `6` (`vnice.sh`) — make sure it records true real-weights `9.6B` end-to-end batch-1 latency (`p50/p95/p99 ms`, peak VRAM, per-component breakdown) for:
   - Unpooled **bidirectional `Arm C` over observed past window** (`N=1`, `N=2` LIBERO `agentview+wrist`, `N=4` nav, `N=8` nav — strictly causal at decision time since all `W` views are `<= now`, preserving 100% of `DA3`'s `93–95%` $\delta_1$ accuracy!)
   - Unpooled **prefix-recompute vs single-pass causal mask vs bounded KV cache** (`W=8`)
2. Run `pytest work_bs3_fast_causal/test_fast_causal.py` (confirm 100% PASS).
3. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_bs3_fast_causal.md` summarizing:
   - **KILL:** `2×2` global token pooling (`+8.66°` / `-16.58 pp` regression) and **zero-shot causal masking** on bidirectional `Arm C` (`16.3° → 54.9°`, `93.3% → 49.5%` $\delta_1$).
   - **PROMOTE:** Single-pass causal mask + bounded KV cache (`<8e-7` fp32 parity) for causal-trained variants AND **unpooled sliding-window bidirectional `Arm C` over `[t-W+1..t]`** (`W=2` LIBERO / `W=4..8` nav) for zero-loss strictly causal VLA inference, with exact full `9.6B` batch-1 latency table vs `≤150 ms p95` gate!
