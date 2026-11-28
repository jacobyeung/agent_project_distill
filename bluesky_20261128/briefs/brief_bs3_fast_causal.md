# Task: Build & Benchmark `Astra BS3` Fast-Causal `Arm C` KV Cache + Sparse-View (`1v/2v`) Distillation & Full Batch-1 Latency Profiler (`2-28` GPU `6`)

**Host / GPU:** `trinity-2-28` GPU `6` ONLY (wrap ALL GPU Python commands in `/data3/shared/scripts/vnice/vnice.sh`, set `CUDA_VISIBLE_DEVICES=6`). **NEVER touch GPUs 0..3 (`mgaur`), GPU `4` (`Stage-1B-Geom`), GPU `5` (`build_nav_e2e_vla`), or GPU `7` (`bs3_slots_probe`).**
**Workspace (Zero Conflict!):** `/scratch/jjyeung/orch_home_distill/work_bs3_fast_causal/` ONLY — **DO NOT edit `/scratch/jjyeung/orch_home_distill/spatial_v2/`** while Codex `gpt-6-astra` audits `G0` and GPU 4 runs `Stage-1B-Geom`! Import `spatial_v2` read-only.
**Hard Constraints:** Zero deletion (`rm_guard`), zero Git commands, zero broad NFS scans, zero `/data2`/`/home` writes.

## Scientific Goal (`Astra BS3` Item #3: `bs3_post_breakthrough_astra.md` lines 81–89, 111–119)
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/bs3_post_breakthrough_astra.md` lines 81–128 first!
At deployment, our single end-to-end `Spatial-V2` checkpoint MUST run real-time batch-1 VLA control (`≤150 ms p95` RGB arrival -> first executable action, stretch `50–100 ms`):
- **Navigation (`R2R-CE`):** 1 fresh frame at a time (`N=1` step over a bounded causal history window of `W=8` frames).
- **Manipulation (`LIBERO`):** 2 synchronized views (`agentview + wrist`, `N=2`) with optional short causal history.
- **Current bottleneck in `spatial_v2/arm_c_loader.py:576`:** `_causal_global_step` recomputes full global attention over every prefix `0..t`, wasting quadratic FLOPs during streaming inference and training!

## Exact Deliverables (`work_bs3_fast_causal/`)
1. **Masked Causal Pass + Bounded Per-Layer KV Cache for `Arm C` (`causal_arm_c.py`):**
   - Subclass/wrap `ArmCPretrainedTrunk` (read-only import from `spatial_v2/arm_c_loader.py`) implementing:
     - **(a) Single-pass causal-masked global attention** for parallel training over `W=8` frames (replacing the `O(W^2)` prefix-recompute loop in `_causal_global_step`) AND
     - **(b) Incremental bounded per-layer KV cache (`max_cache_views=8`, sliding FIFO eviction)** for single-step `N=1` (nav) and `N=2` (manipulation) streaming inference!
   - Verify **numerical equivalence** (`max_abs_diff <= 1e-4` fp32 / BF16 tolerance) between reference prefix-recompute `_causal_global_step`, single-pass causal-masked training, and step-by-step cached streaming — PLUS verify **zero future leakage** (perturbing frame `t+1` changes output at `t` by exact `0.0`) and **clean episode reset**!
2. **Differentiable Token Pooling + Sparse-View (`2v` / `1v+cache`) Distillation Probe (`sparse_view_distill.py`):**
   - Add an optional lightweight **differentiable 2×2 spatial token pooler** before expensive global attention blocks (`blocks[13..39]`) while preserving full-resolution `20×20` local skips for native depth & high-res mask heads!
   - Run a **fast 40-minute controlled distillation probe** on K1 train rooms (`2-28` GPU `6` `vnice.sh`, `0` leaks): supervise the `2v` / `4v` / `8v` pooled-global student from full-res `16`-view `Arm C` Step-1k teacher features + geometry on `K1` train rooms, and measure exact accuracy delta vs speed gain on **`K1-heldout` (`n=53`)** (`rot_med`, `d1`, `AbsRel`) against `Astra BS3`'s kill bars (`>0.5°` rot loss or `>1 pp` $\delta_1$ loss)!
3. **TRUE End-to-End Batch-1 Latency Profile (`profile_e2e_vla_latency.py`):**
   - Measure **BOTH visual paths + `GeoControlSlots` + full 32-layer `Qwen3.5-9B` + `QwenOFT`/`NavActionHead`** (actual real weights, 100 warmups + 200+ measured chunks, batch-1 RGB arrival -> executable action!) on `2-28` GPU `6`:
     - `N=1` streaming nav step (unpooled prefix-recompute vs KV-cached unpooled vs KV-cached 2×2 pooled global)
     - `N=2` LIBERO `agentview+wrist` (unpooled vs 2×2 pooled global, fresh & with 4-step cache)
     - `N=8` and `N=16` offline QA pass (unpooled vs single-pass causal masked vs 2×2 pooled global)
   - Report per-component latency breakdown (`Qwen ViT`, `Arm C`, `NativeDepth+Pose`, `GeoControlSlots`, `Qwen3.5-9B` prefill/action step, `QwenOFT`/`NavActionHead`) + peak VRAM (`GiB`) + `p50 / p95 / p99 ms`!
4. **Tests & Report:**
   - `pytest work_bs3_fast_causal/test_fast_causal.py` (KV cache vs causal mask vs prefix recompute parity, zero future leakage, episode reset, `action_loss`-only gradient flow through causal mask + token pooler).
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_bs3_fast_causal.md` with full speedup/accuracy/latency tables and strict **PROMOTE / KILL** verdict against `Astra BS3` (`≤150 ms p95`, `≤0.5° rot`, `≤1 pp d1`).
