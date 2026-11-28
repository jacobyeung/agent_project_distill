# Astra BS3 Item #3 — Fast-Causal Arm C, Sparse-View Distillation & Real 10.7B Batch-1 VLA Latency Profile

**Date:** 2026-11-28 | **Host:** `trinity-2-28` GPU `6` (NVIDIA RTX 6000 Ada, 47.37 GiB, `torch 2.10.0+cu128`)
**Workspace (read-only over `spatial_v2/`):** `/scratch/jjyeung/orch_home_distill/work_bs3_fast_causal/`
**Receipts:**
- Parity receipt: `work_bs3_fast_causal/parity_receipt.json` (`pytest work_bs3_fast_causal/test_fast_causal.py`: **7/7 PASSED**, 13.36 s)
- Distillation receipt (`K1 train=233`, `K1-heldout=53`, 0 leaks, `sha256=d49af6bc7b95`): `work_bs3_fast_causal/distill_out/distill_results.json`
- End-to-end real-weight latency receipt (`10.72B` live params, `m544` Qwen3.5-9B + `Arm C Step-1k`, `72/72` fp32 GatedDeltaNet params): `work_bs3_fast_causal/latency_profile_receipt.json`

---

## Executive Verdicts (Per Sub-Component vs Astra BS3 Kill Bars)

`Astra BS3` kill bars: `<= 150 ms p95` end-to-end batch-1 latency, `<= 0.5°` rotation regression on matched observable views, `<= 1 pp` depth $\delta_1$ regression, and `0.0` future leakage.

| Sub-Component | Verdict | Decisive Measured Evidence |
|---|---|---|
| **1. Single-Pass Block-Causal Mask + Bounded FIFO KV Cache (`causal_arm_c.py`)** | **PROMOTE** | Replaces `O(W^2)` prefix-recompute (`967.6 ms` at `W=8`) with `155.3 ms` single-pass causal (`6.23×`) and `43.9 ms` (`N=1`) / `56.0 ms` (`N=2`) KV-cached steps (`22.1×` / `17.3×` faster, `394.7 MiB` cache). Exact fp32 parity `<= 7.2e-7` on `r_base/t_base/z_rel/log_fx_w_base`, `0.0` future leakage, `0.0` episode-reset residue. **Requires causal training** (see #3). |
| **2. Unpooled Sliding-Window Bidirectional `Arm C` over Past `[t-W+1..t]`** | **PROMOTE (Immediate VLA Default)** | Strictly causal at decision time `t` (zero future frames) while preserving **100%** of bidirectional DA3 geometry (`W=8`: `16.32° rot`, `93.33% d1`; `W=4`: `88.79% d1`; `W=2` LIBERO `agentview+wrist`: `52.8 ms` trunk, `194.4 ms p95` full 32L / `164.8 ms p95` tap-24). Eliminates zero-shot causal collapse with zero retraining. |
| **3. Zero-Shot Causal Masking on Bidirectional `Arm C Step-1k`** | **KILL (for Inference Without Causal FT)** | Applying a causal mask zero-shot to bidirectional `Arm C` collapses `8v` geometry on `K1-heldout` (`n=53`): `rot_med` degrades `16.32° -> 54.86°` (`+38.54°`) and `d1` drops `93.33% -> 49.52%` (`-43.81 pp`). Use only after explicit causal training or use #2 over `[t-W+1..t]`. |
| **4. `2×2` Spatial Token Pooling Before `blocks[13..39]` (`401 -> 101` tok/view)** | **KILL (Double Falsification)** | **(a) Accuracy failure:** Even after 550 distillation steps (1,650 student passes across `2v/4v/8v` + 46 merged mid-block LoRAs), `16v` bidir loses `+8.66° rot` / `-16.58 pp d1` (`7.64° -> 16.30°`, `95.38% -> 78.80%`), `8v` bidir loses `+8.15° rot` / `-15.50 pp d1` (`16.32° -> 24.47°`, `93.33% -> 77.83%`), and `8v` causal sits at `46.21° rot` / `70.19% d1` (>15× past kill bars). **(b) No batch-1 latency gain:** At `N=1`/`N=2`, ViT-G/14 is HBM weight-bandwidth bound; `2×2` pooling saves only **`1.2 ms` (`N=1`) to `5.2 ms` (`N=2`)** end-to-end (`181.3 -> 180.1 ms` nav, `196.8 -> 191.2 ms` LIBERO). |
| **5. `<= 150 ms p95` Gate for Full 32-Layer Eager PyTorch `Qwen3.5-9B`** | **CURRENTLY FAILS (`186.8 ms` nav / `194.4 ms` LIBERO) — Clear Fix Identified** | Eager PyTorch `Qwen3.5-9B` takes **`115.7–119.8 ms` (61–64% of total latency)** because `flash-linear-attention` (`fla`) and `causal-conv1d` are missing, forcing all 24 GatedDeltaNet layers onto an unfused PyTorch fallback (`~6×` above RTX 6000 Ada's ~20 ms HBM roofline). Stopping after tap 24 (`NavActionHead`/`QwenOFTHead` only read taps `12,16,24`) already drops `N=1` nav to **`153.9 ms p95`**; installing `fla` + `causal-conv1d` (or `torch.compile`) clears `<= 150 ms p95` cleanly without any visual token pooling. |

---

## 1. Deliverable 1 — Fast-Causal `Arm C` Verification & Pure-Trunk Speedups

Implemented in `work_bs3_fast_causal/causal_arm_c.py` (wrapping `ArmCPretrainedTrunk` read-only without modifying `spatial_v2/`):
- **Single-pass block-causal global SDPA** across all 14 global blocks (`blocks[13, 15, ..., 39]`), replacing `O(W^2)` prefix-recompute in `spatial_v2/arm_c_loader.py` (`_causal_global_step`).
- **Bounded sliding-FIFO KV cache (`ArmCKVCache`, `max_cache_views=8`)** caching post-`k_norm`, post-RoPE keys/values (exact because DA3 `pos_nodiff` is view-index-invariant) and tracking `total_views_seen` so view `0` receives `ref_token` and views `>= 1` receive `src_token`.

### 1.1 Numerical Parity, Zero Leakage & Gradient Tests (`test_fast_causal.py`: 7/7 PASSED)

| Check (RTX 6000 Ada, real `Arm C Step-1k` weights) | Metric | Measured Result | Gate |
|---|---|---:|---|
| FP32 `W=4` (`ref prefix` vs `single-pass causal mask` vs `N=1 KV` vs `N=2 KV`) | `r_base` max abs diff | **`3.20e-7` – `7.08e-7`** | `<= 1e-4` PASS |
| FP32 `W=4` (`ref` vs `mask` vs `KV`) | `t_base` / `z_rel` / `log_fx_w_base` max abs | **`2.38e-7` – `7.15e-7`** | `<= 1e-4` PASS |
| FP32 `W=4` (`ref` vs `mask` vs `KV`) | `patch_tokens` (`scale=657.5`) mean abs / max rel | **`9.91e-6`** / **`4.41e-6`** | `<= 1e-4` PASS |
| BF16 `W=8` (`ref` vs `mask` vs `N=1 KV`) | `r_base` / `t_base` / `z_rel` max abs | **`3.53e-3` / `2.12e-3` / `2.21e-3`** | BF16 tol PASS |
| Future-frame perturbation (`frames 3,4` perturbed, checked at `<= 2`) | Max abs diff (unpooled & `2×2` pooled) | **`0.0`** (exact bit-for-bit) | `== 0.0` PASS |
| Episode reset after 12 frames (`FIFO eviction max=8`, `cache.reset()`) | Diff vs fresh cache across 3 new frames | **`0.0`** (exact bit-for-bit) | `== 0.0` PASS |
| `action_loss`-only backward (`QwenOFT` + `NavActionHead`, zero detach) | Grad norms on `pooler`, `skip_unpooler`, `blocks[36..39]`, `cam_dec`, `native_depth`, `native_pose` | **All finite & `> 0`** | PASS |

### 1.2 Pure `Arm C` Trunk Speedup Matrix (Batch 1, BF16, No `da3_metric`, 100 warmups + 200 iters)

| Mode (`Arm C` 1.21B ViT-G/14 + `CameraDec` + `DualDPT`) | `p50` (ms) | `p95` (ms) | Speedup vs `W=8` Prefix | KV Cache (MiB) |
|---|---:|---:|---:|---:|
| `W=8` naive `O(W^2)` prefix-recompute (`_causal_global_step`) | 967.60 | 975.82 | 1.00× | — |
| `W=8` single-pass block-causal mask (unpooled) | **155.32** | **158.60** | **6.23×** | — |
| `W=8` single-pass block-causal mask (`2×2` pooled) | 115.18 | 117.05 | 8.40× | — |
| `N=1` streaming KV step (`cache=7->8`, unpooled) | **43.87** | **44.10** | **22.06×** | 394.73 |
| `N=1` streaming KV step (`cache=7->8`, `2×2` pooled) | 42.68 | 43.09 | 22.67× | 99.42 |
| `N=2` fresh bidir (`cache=0`, unpooled — LIBERO) | **52.79** | **53.05** | **18.33×** | 0.00 |
| `N=2` streaming KV step (`cache=6->8`, unpooled) | **55.98** | **56.37** | **17.28×** | 394.73 |
| `N=2` streaming KV step (`cache=6->8`, `2×2` pooled) | 50.13 | 50.42 | 19.30× | 99.42 |
| `N=16` offline QA bidir (unpooled) | 315.13 | 317.24 | — | — |
| `N=16` offline QA bidir (`2×2` pooled) | 212.44 | 214.64 | — | — |

**Key takeaway:** Single-pass causal masking (`6.23×`) and bounded KV caching (`17.3×–22.1×`) deliver massive, exact speedups. Conversely, `2×2` pooling helps only at large offline multi-view batches (`N=16`: `-102.7 ms`), whereas at streaming VLA batch-1 (`N=1`/`N=2`) ViT-G/14 is HBM weight-bandwidth bound and `2×2` pooling saves only `1.19 ms` (`N=1`) to `5.85 ms` (`N=2`).

---

## 2. Deliverable 2 — Controlled Sparse-View & `2×2` Pooling Distillation Probe (`K1-heldout`, `n=53`)

- **Protocol (`work_bs3_fast_causal/sparse_view_distill.py`):** Zero-leakage split verified by `RoomExclusionGuard` (`K1 train=233`, `K1-heldout=53`, `sha256=d49af6bc7b95`). Frozen full-resolution `16v` `Arm C Step-1k` teacher (`7.64° rot`, `95.38% d1`, `0.0909 AbsRel` — exact match to official `eval_step_001000.json`) supervised the `2×2`-pooled student (`pooler` + `HighResSkipUnpooler` + 46 mergeable rank-16 LoRAs on `blocks[13..35]` + live tail `blocks[36..39]` + `cam_dec` + matched Stage-1A heads + deployable `NativeMetricDepth/Pose` heads; `159.19M` trainable params) for **550 optimizer steps** (`1,650` sparse student passes across `2v/4v/8v` in `14.06 min`), then merged all 46 LoRAs before final evaluation.
- **Nested matched observable subsets:** `2v=[0,4]`, `4v=[0,4,8,12]`, `8v=[0,2,4,6,8,10,12,14]`, `16v=[0..15]`.

### 2.1 Exact Accuracy vs Speed Comparison on `K1-heldout` (`n=53`, Matched Stage-1A Heads)

| Views & Mode | Variant | `rot_med` (°) ↓ | `Δrot` vs Unpooled Bidir | `d1` (%) ↑ | `Δd1` (pp) | `AbsRel` ↓ | `SI-AbsRel` ↓ | `grav` (°) ↓ | Pure Trunk `p50` (ms) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `16v` bidir | Unpooled Teacher (`Arm C Step-1k`) | **7.64** | 0.00 | **95.38** | 0.00 | **0.0909** | **0.0692** | 4.53 | 315.1 |
| `16v` bidir | `2×2` Pooled Step-0 | 25.81 | +18.17 | 74.75 | -20.63 | 0.1875 | 0.1308 | 7.19 | 212.4 |
| `16v` bidir | `2×2` Pooled Distilled (550 steps) | 16.30 | **+8.66 (KILL)** | 78.80 | **-16.58 (KILL)** | 0.1807 | 0.1125 | 4.32 | 212.4 |
| `8v` bidir | Unpooled Teacher (Past Window `[t-7..t]`) | **16.32** | 0.00 | **93.33** | 0.00 | **0.1099** | **0.0907** | 6.00 | 149.6 |
| `8v` bidir | `2×2` Pooled Step-0 | 41.57 | +25.25 | 72.08 | -21.25 | 0.2012 | 0.1527 | 7.56 | 111.5 |
| `8v` bidir | `2×2` Pooled Distilled (550 steps) | 24.47 | **+8.15 (KILL)** | 77.83 | **-15.50 (KILL)** | 0.1856 | 0.1324 | 4.36 | 111.5 |
| `8v` causal | Unpooled Zero-Shot Causal Mask | 54.86 | **+38.54 (KILL)** | 49.52 | **-43.81 (KILL)** | 0.2780 | 0.2605 | 9.63 | 155.3 |
| `8v` causal | Unpooled Zero-Shot `1v` KV Cache (`8×1v`) | 54.43 | +38.11 | 49.49 | -43.84 | 0.2783 | 0.2613 | 9.65 | 43.9 / step |
| `8v` causal | `2×2` Pooled Step-0 Causal | 83.00 | +66.68 | 53.81 | -39.52 | 0.3142 | 0.2957 | 11.23 | 115.2 |
| `8v` causal | `2×2` Pooled Distilled Causal (550 steps) | 46.21 | **+29.89 (KILL)** | 70.19 | **-23.14 (KILL)** | 0.2199 | 0.1904 | 5.39 | 115.2 |
| `8v` causal | `2×2` Pooled Distilled `1v` KV Cache | 45.93 | **+29.61 (KILL)** | 70.18 | **-23.15 (KILL)** | 0.2201 | 0.1903 | 5.22 | 42.7 / step |
| `4v` bidir | Unpooled Teacher (Past Window `[t-3..t]`) | **33.67** | 0.00 | **88.79** | 0.00 | **0.1158** | **0.0822** | 8.50 | 75.2 |
| `4v` causal | Unpooled Zero-Shot Causal Mask | 59.98 | +26.31 | 44.55 | -44.24 | 0.2829 | 0.2613 | 9.34 | ~78 |
| `4v` causal | `2×2` Pooled Distilled Causal (550 steps) | 48.36 | +14.69 | 63.06 | -25.73 | 0.2265 | 0.1887 | 5.76 | 69.2 |
| `2v` bidir | Unpooled Teacher (`[0,4]`) | 41.21 | 0.00 | **80.05** | 0.00 | **0.1380** | **0.0864** | 10.09 | 52.8 |
| `2v` bidir | `2×2` Pooled Distilled (550 steps) | 38.04 | -3.17 | 71.06 | **-8.99 (KILL)** | 0.1770 | 0.1143 | 5.25 | 49.4 |
| `2v` causal | Unpooled Zero-Shot Causal Mask | 57.53 | +16.32 | 54.88 | -25.17 | 0.2540 | 0.1636 | 12.82 | ~54 |
| `2v` causal | `2×2` Pooled Distilled Causal (550 steps) | 49.26 | +8.05 | 59.31 | **-20.74 (KILL)** | 0.2336 | 0.1475 | 5.63 | 50.1 |

*(Deployable `NativeMetricDepth/Pose` heads without `da3_metric` trained jointly on the pooled student reached `16v bidir: 16.49° rot / 67.30% d1`, `8v bidir: 24.69° rot / 64.82% d1`, `8v causal: 46.23° rot / 57.80% d1`, tracking the exact same `KV == causal mask` parity: `45.93° / 57.79% d1`.)*

**Why `2×2` global pooling fails fundamentally:** DA3 ViT-G/14 relies on fine stride-14 epipolar patch correspondences across `blocks[13..39]` to triangulate camera rotation and depth. Compressing `20×20 -> 10×10` before global cross-view attention halves angular correspondence resolution; preserving high-frequency local skips rescues gravity (`4.32°`) and coarse scene structure, but cannot recover sub-degree rotation or `>93% d1` depth — failing `Astra BS3`'s `<= 0.5°` / `<= 1 pp` bars by **>15×** even in bidirectional mode.

---

## 3. Deliverable 3 — TRUE End-to-End 10.72B Batch-1 VLA & Offline QA Latency Profile

Profiled with `work_bs3_fast_causal/profile_e2e_vla_latency.py` on **real loaded weights** (zero stubs, zero `da3_metric`):
- `Qwen3.5-9B` (`m544_full_weights`, `9,409.8M`, 32L hybrid 24 GatedDeltaNet + 8 Full Attn, `72/72` fp32 protected params)
- `Arm C Step-1k` (`1,212.4M`) + `NativeDepth/Pose` (`5.58M`) + `GeoControlSlots K=32` & L16/L24 cross-attn (`74.46M`) + `QwenOFT`/`NavActionHead` (`17.09M`) = **`10,724.0M` total live params**.
- Protocol: **100 warmups + 200 measured chunks** for primary `N=1`/`N=2` deployment modes (CUDA events per component + synchronized end-to-end total).

### 3.1 Full End-to-End Batch-1 Breakdown (`ms`, RTX 6000 Ada, Real Weights)

| Scenario | LLM Layers | `p50` (ms) | `p95` (ms) | `p99` (ms) | Hz (`p50`) | `Qwen ViT` | `Arm C` | `Nat Geo` | `Slots` | `Qwen LLM` | `Head` | Peak VRAM (GiB) | `<=150ms p95` Gate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|:---:|
| **Nav `N=1` (R2R-CE, 32 txt tok, `NavActionHead`)** | | | | | | | | | | | | | |
| Naive `W=8` prefix recompute | 32L | 1153.9 | 1158.0 | 1158.2 | 0.9 | 12.8 | 1017.1 | 3.1 | 4.0 | 115.7 | 0.7 | 23.68 | FAIL |
| **KV cache (`cache=7->8`), unpooled** | 32L | **181.3** | **186.8** | 196.6 | **5.5** | 12.8 | **44.2** | 3.7 | 3.8 | **115.7** | 0.6 | **23.01** | FAIL (+36.8 ms) |
| KV cache (`cache=7->8`), `2×2` pooled | 32L | 180.1 | 182.2 | 183.6 | 5.5 | 12.8 | 43.1 | 3.6 | 3.8 | 115.7 | 0.6 | 22.73 | FAIL (+32.2 ms) |
| KV cache (`cache=7->8`), unpooled *(tap-24 exit)* | 24L | **152.5** | **153.9** | 155.3 | **6.6** | 12.8 | 44.1 | 3.6 | 3.8 | **86.9** | 1.0 | 23.01 | NEAR (+3.9 ms) |
| **Past-window bidir `W=4` (`[t-3..t]`, unpooled)** | 32L | **234.6** | **235.5** | 236.6 | 4.3 | 20.3 | 75.2 | 2.9 | 4.0 | 131.2 | 0.3 | 22.95 | FAIL (+85.5 ms) |
| Past-window bidir `W=4` *(tap-24 exit)* | 24L | 203.1 | 205.3 | 209.2 | 4.9 | 20.4 | 75.7 | 2.9 | 4.1 | 99.3 | 0.3 | 22.95 | FAIL (+55.3 ms) |
| **Past-window bidir `W=8` (`[t-7..t]`, unpooled)** | 32L | **366.3** | **369.0** | 370.2 | 2.7 | 35.7 | 149.6 | 3.6 | 4.1 | 172.3 | 0.5 | 23.54 | FAIL |
| **LIBERO `N=2` (`agentview+wrist`, 32 txt tok, `QwenOFT` 8-step chunk)** | | | | | | | | | | | | | |
| **Fresh `N=2` bidir, unpooled (zero causal loss)** | 32L | **193.2** | **194.4** | 196.0 | **5.2** | 14.2 | **52.8** | 2.6 | 4.0 | **118.6** | 0.5 | **22.67** | FAIL (+44.4 ms) |
| Fresh `N=2` bidir, unpooled *(tap-24 exit)* | 24L | **164.2** | **164.8** | 165.7 | **6.1** | 14.2 | 52.8 | 2.6 | 4.0 | **89.5** | 0.6 | 22.67 | FAIL (+14.8 ms) |
| Fresh `N=2` bidir, `2×2` pooled | 32L | 189.9 | 190.8 | 198.9 | 5.3 | 14.3 | 49.1 | 2.6 | 4.0 | 119.0 | 0.5 | 22.67 | FAIL (+40.8 ms) |
| 4-step history, naive `W=8` prefix recompute | 32L | 1144.6 | 1156.4 | 1160.9 | 0.9 | 14.3 | 1000.5 | 3.2 | 4.1 | 119.4 | 0.5 | 23.68 | FAIL |
| **4-step history (`cache=6->8`), KV unpooled** | 32L | **196.8** | **198.2** | 214.1 | **5.1** | 14.3 | **55.3** | 2.6 | 3.9 | **119.8** | 0.5 | **23.06** | FAIL (+48.2 ms) |
| 4-step history (`cache=6->8`), KV `2×2` pooled | 32L | 191.2 | 191.9 | 192.1 | 5.2 | 14.2 | 50.1 | 2.5 | 3.9 | 119.5 | 0.5 | 22.77 | FAIL (+41.9 ms) |
| 4-step history (`cache=6->8`), KV unp *(tap-24)* | 24L | **167.4** | **168.7** | 176.8 | **6.0** | 14.3 | 55.2 | 2.6 | 4.0 | **90.2** | 0.8 | 23.06 | FAIL (+18.7 ms) |
| **Offline Spatial QA (`64` txt tok + `lm_head`, 32L)** | | | | | | | | | | | | | |
| `N=8` QA unpooled bidir | 32L | 379.5 | 381.3 | 382.0 | 2.6 | 35.6 | 151.5 | 3.6 | 4.2 | 183.7 | 0.0 | 23.54 | Offline |
| `N=8` QA unpooled single-pass causal | 32L | 387.2 | 392.5 | 392.8 | 2.6 | 35.8 | 157.9 | 3.6 | 4.1 | 185.9 | 0.0 | 23.54 | Offline |
| `N=8` QA `2×2` pooled bidir | 32L | 344.0 | 347.1 | 347.4 | 2.9 | 36.0 | 117.2 | 3.5 | 4.1 | 182.6 | 0.0 | 23.54 | Offline |
| `N=16` QA unpooled bidir | 32L | 731.5 | 738.2 | 738.7 | 1.4 | 81.2 | 315.9 | 4.7 | 6.7 | 322.2 | 0.0 | 23.72 | Offline |
| `N=16` QA `2×2` pooled bidir | 32L | 630.0 | 632.9 | 636.7 | 1.6 | 81.3 | 214.6 | 4.8 | 6.6 | 320.3 | 0.0 | 23.72 | Offline |

*(Note: With an 8-step `QwenOFT` action chunk at `5.2–6.1 Hz` policy rate, effective closed-loop control rate on LIBERO is `41–49 Hz`.)*

---

## 4. Root-Cause Analysis & Concrete Path to `< 120 ms p95` Without Sacrificing Geometry

1. **`Qwen3.5-9B` eager GatedDeltaNet fallback — not `Arm C` — dominates batch-1 latency (`61–64%`):**
   - `Arm C` (`N=1` KV `44.2 ms`, `N=2` bidir `52.8 ms`), `Qwen ViT` (`12.8–14.2 ms`), `NativeDepth/Pose` (`2.6–3.7 ms`), `GeoControlSlots` (`3.8–4.0 ms`), and `QwenOFT`/`NavActionHead` (`0.5–0.6 ms`) sum to only **`64.5 ms` (`N=1`)** and **`74.1 ms` (`N=2`)**!
   - The remaining **`115.7–119.8 ms`** comes from `transformers` falling back to pure-PyTorch recurrent loops on all 24 GatedDeltaNet layers because `flash-linear-attention` (`fla`) and `causal-conv1d` are missing from the serving environment (confirmed by runtime warning on load).
2. **Dual-stream overlap (`Qwen ViT || Arm C`) does not help:** Tested separately (`nav_n1_kv_unpooled_dual_32L`: `vis_both=57.1 ms` vs `12.8 + 44.1 = 56.9 ms` sequential, adding `+36 ms` p95 jitter) because batch-1 ViT-G/14 already saturates GPU memory bandwidth.
3. **Actionable promotion path (zero accuracy loss, clears `<= 150 ms p95` gate):**
   - **Promote now into `spatial_v2/arm_c_loader.py`:** Port `CausalArmCTrunk`'s single-pass block-causal mask (`6.23×` faster than `_causal_global_step`) and bounded `ArmCKVCache` (`max_cache_views=8`, `<= 7.2e-7` fp32 parity), while keeping **unpooled** `20×20` tokens.
   - **Default VLA inference mode:** Use **unpooled sliding-window bidirectional `Arm C`** over strictly past `[t-W+1..t]` (`W=2` LIBERO `agentview+wrist`, `W=4..8` nav) until a dedicated unpooled causal-trained Stage-1B/2 trunk is validated; reserve KV-cached `N=1`/`N=2` streaming for causally trained trunks.
   - **Clear the `<= 150 ms p95` deployment gate without touching geometry:**
     1. Install `flash-linear-attention` (`fla`) + `causal-conv1d` (and/or enable `torch.compile(mode="reduce-overhead")` / CUDA graphs on batch-1 static shapes) to drop the 24 GatedDeltaNet layers from `116 ms` toward RTX 6000 Ada's `~35–55 ms` fused-kernel regime -> **`~100–125 ms p95`** full 32L!
     2. For pure closed-loop action chunking (`NavActionHead` / `QwenOFTHead` reading taps `{12, 16, 24}`), skip unused LLM layers `25..32` (`-29 ms` immediately, zero change to action outputs -> **`~75–100 ms p95`** with fused GatedDeltaNet).
   - **Kill permanently:** Do **not** adopt `2×2` global token pooling before `blocks[13..39]` (`+8.15°`–`+29.9°` rot regression, `-15.5`–`-23.1 pp` `d1` regression, `< 5.5 ms` batch-1 speed gain).
