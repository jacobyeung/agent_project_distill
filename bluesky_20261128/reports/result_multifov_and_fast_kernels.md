# Pre-Stage-2 Unblockers: Zero-Leak Multi-FoV Matterport3D Training Clips & Real `10.72B` Sub-100ms Batch-1 Inference Recipe

**Date:** 2026-11-28 | **Host:** `trinity-2-28` GPU `5` ONLY (NVIDIA RTX 6000 Ada, `47.37 GiB`, `vnice.sh`, `torch 2.10.0+cu128`, `triton 3.6.0`, `transformers 5.12.1`)
**Isolation:** Zero edits to `spatial_v2/`, `work_nav_e2e_vla/`, `work_qwen_micro_grounder/`, or `work_bs3_fast_causal/`. Zero Git commands, zero deletions, zero NFS writes.

**Verified Artifact Receipts:**
- **Task 1 — Leak audit:** `/scratch/jjyeung/orch_home_distill/work_hab_multifov_train/out/leak_audit.json` (`sha256=81a41d287dfb59bb`)
- **Task 1 — Dataset summary:** `/scratch/jjyeung/orch_home_distill/work_hab_multifov_train/out/summary.json` (`sha256=9590521fef66d286`)
- **Task 1 — Per-clip manifest (`120` clips):** `/scratch/jjyeung/orch_home_distill/work_hab_multifov_train/out/manifest.jsonl` (`sha256=a1be4516ddd67dbe`)
- **Task 2 — Standalone `Qwen3.5-9B` (`m544`) kernel/compile receipt:** `/scratch/jjyeung/orch_home_distill/work_fast_vla_kernels/out/qwen_llm_kernels_receipt.json` (`sha256=04964d4d2c4ba741`)
- **Task 2 — Full `10.72B` E2E VLA latency & parity receipt:** `/scratch/jjyeung/orch_home_distill/work_fast_vla_kernels/out/fast_vla_kernels_receipt.json` (`sha256=05a6ed20a9302201`)

---

## Executive Summary

| Deliverable | Status | Decisive Verified Result |
|---|---|---|
| **Task 1: Train-Only Multi-FoV Matterport3D Metric-Depth + Pose Clips** | **PASS (Ready for `Stage-1B-Geom`)** | Rendered **`120`** 16-view clips (**`1,920`** frames, `280×280`, **`239.24 MB`**) covering all **`61/61`** `train_10pct_s0` scenes (`60× 90°`, `20× 55°`, `20× 72°`, `20× 105°`; `120` unique episodes). **0 scene overlaps** across all 10 forbidden eval/heldout sets. Median adjacent-view 3D depth reprojection error **`2.25 mm`**, median 5 cm inlier rate **`98.31%`**, `max |det(R)-1| = 0.0`, `max ||R^T R - I|| = 0.0`, and independent `spatial_v2.geo_heads` roundtrip + `RoomExclusionGuard` passed `120/120`. |
| **Task 2: Zero-Compression `10.72B` `<= 150 ms p95` Batch-1 Recipe** | **PASS (Clears Gate by `34–59 ms` Even at Full 32L)** | Eliminating `transformers`'s 63-iteration eager loop in `torch_chunk_gated_delta_rule` via our exact single-launch Triton forward-substitution solver (`triton_fwdsub`) + `torch.compile(fullgraph=False, mode="default")` + Whole-LLM Single `CUDAGraph` (**Path E**) cuts `Qwen3.5-9B` (`m544`) from `91.1–125.0 ms` down to **`21.4–34.5 ms`** (`3.6×–4.3×`), hitting **`91.23 ms p95`** (`Nav N=1 tap-24`, `11.1 Hz`), **`98.86 ms p95`** (`Nav N=1 full 32L`, `10.2 Hz`), **`106.34 ms p95`** (`LIBERO N=2 tap-24`, `76.6 Hz` ctrl), and **`115.80 ms p95`** (`LIBERO N=2 full 32L`, `69.6 Hz` ctrl) with **`72/72` fp32 `GatedDeltaNet` params preserved** and action `max_abs_diff` **`8.54e-3` / `9.77e-3` (`< 1e-2`)** vs eager! |

---

## Task 1 — Clean Train-Only Multi-FoV (`55°/72°/90°/105°`) Matterport3D Dataset

**Code:** `/scratch/jjyeung/orch_home_distill/work_hab_multifov_train/render_multifov_clips.py` (run in `/scratch/jjyeung/envs/nav_habitat024/bin/python`, `habitat_sim 0.2.4`, `403.64 s` walltime on GPU `5`).

### 1.1 Strict Zero-Leak Scene & Blocklist Audit (`out/leak_audit.json`)

Every rendered clip draws strictly from the `61` Matterport3D scenes and `1,082` episodes of `splits["train_10pct_s0"]` in `work_nav_e2e_vla/manifests/r2rce_g4_split_manifest.json` (`sha256=f164d97d2d1fc503`). Audited both pre-render and post-render (plus independently via `spatial_v2.data_k1_local.RoomExclusionGuard`):

| Forbidden Split / Canonical Blocklist | Source / Provenance | Forbidden Count | Overlap with `61` Train Scenes | Verdict |
|---|---|---:|---:|:---:|
| `val_unseen_600_s0` | `r2rce_g4_split_manifest.json` (`sha256=f164d97d2d1fc503`) | 11 scenes | **0** | PASS |
| `val_unseen_full` | `r2rce_g4_split_manifest.json` | 11 scenes | **0** | PASS |
| `test` | `r2rce_g4_split_manifest.json` | 18 scenes | **0** | PASS |
| `rand100` | `work_vla_prechecks/lists/rand100.json` (`sha256=c21292964aeeb4a0`) + manifest | 10 scenes | **0** | PASS |
| `smoke20_e0` | `work_nav_e0_probe/out/habitat_rand100_smoke20_rgb_gtdepth_100frames.{npz,json}` (`npz sha256=5a2fa66a166b5aa7`) | 6 scenes (20 eps) | **0** | PASS |
| `K1-heldout` | `/scratch/jjyeung/orch_n30/nvkey1/work/excl/K1_SPLIT.json` | 196 tokens | **0** | PASS |
| `R0` | `excl/R0_ROOMS.txt` | 744 tokens | **0** | PASS |
| `dev-S1` | `excl/dev_scene_exclusions.json` | 1,760 tokens | **0** | PASS |
| `BENCH_v2` | `excl/benchmark_scene_exclusions.json` | 3,396 tokens | **0** | PASS |
| `withheld-80` | `excl/WITHHELD_ROOMS_80.json` | 1,400 tokens | **0** | PASS |

*(Note: R2R-VLNCE resets local `episode_id` numbering to `1` per split JSON; canonical episode identity `(scene_id, episode_id)` is verified 100% disjoint across all splits and `120/120` rendered clips use unique episodes.)*

### 1.2 Clip Schema, Multi-FoV Coverage & Coordinate Convention (`opencv_c2w_zup_world_v1`)

Each clip (`out/clips/clip_{000..119}_{scene}_ep{ep}_fov{fov}.npz`) stores native `280×280` renders (exact DA3 `20×20` stride-14 grid with zero depth-resizing artifacts):
- `rgb`: `uint8 [16, 280, 280, 3]`
- `depth_m`: `float16 [16, 280, 280]` — exact metric optical-axis z-depth in meters (`0.0` = MP3D mesh hole; 100% finite)
- `K`: `float32 [16, 3, 3]` — pinhole intrinsics for pixel-center grid `(u + 0.5, v + 0.5)`: $f_x = f_y = \frac{280}{2 \tan(\mathrm{hfov}/2)}$, $c_x = c_y = 140.0$
- `c2w`: `float32 [16, 4, 4]` — **OpenCV camera** (`+X` right, `+Y` down, `+Z` forward) to **right-handed `+Z`-up world** (100% identical to `spatial_v2/data_k1_local.py` & `train_stage1b_geom.py`):
  $$T_{\text{zup}\leftarrow\text{hab}} = \begin{bmatrix}1&0&0\\0&0&-1\\0&1&0\end{bmatrix},\quad T_{\text{gl}\leftarrow\text{cv}} = \mathrm{diag}(1,-1,-1),\quad R_{\text{c2w}} = T_{\text{zup}\leftarrow\text{hab}} R_{\text{hab}} T_{\text{gl}\leftarrow\text{cv}},\quad t_{\text{c2w}} = T_{\text{zup}\leftarrow\text{hab}} t_{\text{hab}}$$
- `gravity_cam`: `float32 [16, 3]` — unit world `+Z` up expressed in OpenCV camera frame $\mathrm{norm}(R_{\text{c2w}}^T [0, 0, 1]^T)$ (`[0, -1, 0]` when level)
- `hfov_deg` (`float32`), `pitch_deg` (`float32`), `scene_id` (`str`), `episode_id` (`str`), `selected_steps` (`int32 [16]`), `coord_convention` (`"opencv_c2w_zup_world_v1"`).

**Exact Dataset Distribution:**
- **Clips / Frames / Scenes / Episodes:** `120` clips (`1,920` frames), **`61/61`** unique `train_10pct_s0` scenes (`59` scenes × 2 clips, `2` scenes × 1 clip), **`120/120`** unique episodes, **`239.24 MB`** total compressed disk size.
- **HFOV histogram:** `90°: 60` (all level `pitch=0°`, exact Habitat R2R-CE rig), `55°: 20`, `72°: 20`, `105°: 20`.
- **Pitch histogram:** `0°: 91`, `-8°: 8`, `-4°: 7`, `+4°: 7`, `+8°: 7` (keeps 100% of `90°` clips R2R-CE level while adding mild `±4°..±8°` pitch diversity on half the `55°/72°/105°` clips so the gravity head does not overfit to constant `[0, -1, 0]`).

### 1.3 Geometry, Motion & Adjacent-View 3D Reprojection Verification (`120/120` Clips Passed)

| Verification Metric (Across All `120` Clips / `1,800` Adjacent View Pairs) | Min | Median | Mean | p95 | Max | Assertion Gate |
|---|---:|---:|---:|---:|---:|:---:|
| Median valid metric depth (`m`) | 1.097 | **1.918** | 2.095 | 3.536 | 4.320 | `(0.1, 15.0)` PASS |
| Min per-view valid depth fraction (`0.1 < d < 25 m`) | 0.800 | **0.975** | 0.936 | 0.999 | 1.000 | `>= 0.80` PASS |
| `max |det(R_c2w) - 1|` | 0.0 | **0.0** | 0.0 | 0.0 | 0.0 | `< 1e-5` PASS |
| `max ||R^T R - I||_F` | 0.0 | **0.0** | 0.0 | 0.0 | 0.0 | `< 1e-5` PASS |
| `max ||gravity_cam - R^T e_z||` | 0.0 | **0.0** | 0.0 | 0.0 | 0.0 | `< 1e-5` PASS |
| Cumulative camera path length (`m`) | 3.766 | **10.041** | 9.670 | 12.777 | 14.221 | `> 0.5 m` PASS |
| Net start-to-end displacement (`m`) | 2.179 | **7.736** | 7.714 | 11.567 | 12.949 | Non-degenerate PASS |
| Cumulative camera rotation (`deg`) | 60.0 | **255.1** | 271.3 | 420.0 | 510.0 | Non-degenerate PASS |
| **Adjacent-view 3D reprojection z-error median (`mm`)** | 0.98 | **2.25** | 2.41 | 3.91 | 4.22 | `< 25 mm` PASS |
| **Adjacent-view 3D reprojection z-error p75 (`mm`)** | 2.15 | **5.28** | 5.31 | 7.81 | 8.82 | PASS |
| **Adjacent-view 5 cm 3D inlier fraction** | 91.97% | **98.31%** | 97.87% | 99.61% | 99.90% | `>= 70%` PASS |
| **Adjacent-view reprojected RGB MAE (`/255`)** | 0.33 | **1.67** | 1.65 | 3.00 | 4.67 | PASS |

**Negative Convention Sign-Flip Unit Test (`clip_001`, `1LXtFkjw3qL`, `ep 3601`, `90°`):**
- True `opencv_c2w_zup_world_v1`: median `reproj_z = 1.95 mm`, 5 cm inliers = **`97.39%`**, RGB MAE = `1.67`.
- Omitting `T_gl_from_cv` (OpenGL sign bug): median `reproj_z` explodes **`377×`** to **`734.8 mm`**, 5 cm inliers collapse to **`5.76%`**, RGB MAE = `43.0`.
- Wrongly transposing `R_c2w`: median `reproj_z` explodes **`279×`** to **`544.9 mm`**, 5 cm inliers collapse to **`11.86%`**, RGB MAE = `41.3`.
- **Independent Python 3.12 / `spatial_v2` verification:** Reloaded all `120/120` `.npz` files via `p1cpu`, verified `RoomExclusionGuard` returns `0` hits on all `61` scenes, and verified `spatial_v2.geo_heads.{compute_gravity_leveled_poses, unproject_depth, project_points}` pixel-to-world-to-pixel roundtrip z-error `< 1e-3 m` on 12 strided clips across all 4 FoVs.

---

## Task 2 — Real `10.72B` `<= 150 ms p95` Batch-1 Inference Recipe (Zero Compression)

### 2.1 Local `/scratch/jjyeung/envs/*` Package Audit & Orchard H100 `fla`/`causal-conv1d` Spec

Read-only scan across all 7 local `/scratch/jjyeung/envs/*` interpreters + `geo_bakeoff_kit/runtime/site`:

| Environment | Python | `torch` | `triton` | `transformers` | `fla` | `causal_conv1d` | `flash_attn` |
|---|---|---|---|---|---|---|---|
| `sam3_capretry_native_v1` | `3.12.13` | `2.10.0+cu128` (`cxx11_abi=True`) | **`3.6.0`** | via `p1cpu` (`5.12.1`) | Absent | Absent | Absent |
| `sam3_scipy_ovl` | `3.12.13` | `2.10.0+cu128` | `3.6.0` | Absent | Absent | Absent | Absent |
| `p1cpu` | `3.12.13` | `2.11.0+cpu` | Absent | `5.12.1` | Absent | Absent | Absent |
| `nav_habitat024` | `3.9.18` | Absent | Absent | Absent | Absent | Absent | Absent |
| `gemini_proxy_v1`, `k6cv2`, `planner_local_v1` | `3.12.13` | Absent | Absent | Absent | Absent | Absent | Absent |

**Two Critical Root-Cause Findings:**
1. **Why eager `Qwen3.5-9B` took `91–125 ms` (61–64% of total latency):** In `transformers 5.12.1` (`modeling_qwen3_5.py:291–295`), when `fla` is missing, `torch_chunk_gated_delta_rule` executes a **63-iteration eager Python loop** (`for i in range(1, 64)`) doing `.clone()` + elementwise product + `.sum(-2)` + in-place slice assign to invert `(I - M)` for each `64×64` lower-triangular chunk matrix — dispatching **~380 tiny CUDA kernels × 24 layers ≈ 9,120 micro-kernels per forward pass** (`94.6 ms` at `T=132`, `117.6 ms` at `T=232`!).
2. **Critical `PYTHONPATH` shadowing bug blocking `torch.compile`:** In `work_bs3_fast_causal/run_gpu6.sh`, `/scratch/jjyeung/geo_bakeoff_kit/runtime/site` preceded `/scratch/jjyeung/envs/sam3_capretry_native_v1/lib/python3.12/site-packages`, shadowing `torch` with a partial tree missing `torch._thread_safe_fork` and crashing `torch.compile`. Placing `sam3_capretry_native_v1/lib/python3.12/site-packages` **first** restores full `torch 2.10.0+cu128` Inductor + Triton `3.6.0` + CUDA Graphs with zero environment installs.

**Exact `pip` Spec for Orchard H100 (`sm_90`, CUDA `12.8`, Python `3.12`, `torch 2.10.0+cu128`, `cxx11_abi=True`):**
- `flash-linear-attention` (`fla`, pure Triton kernels — zero C++ ABI build issues):
  ```bash
  pip install --no-deps "flash-linear-attention>=0.2.1" "einops>=0.8.0"
  # (Or latest main with Qwen3.5 chunk_gated_delta_rule support:
  #  pip install --no-build-isolation "git+https://github.com/fla-org/flash-linear-attention.git")
  ```
- `causal-conv1d` (CUDA extension — match exact `cp312` + `cu128` + `torch2.10` + `cxx11abiTRUE` wheel from Dao-AILab GitHub releases, or build on H100 with `nvcc 12.8`):
  ```bash
  # Check exact prebuilt release asset for torch 2.10 + cu128 + cxx11abiTRUE, or build from source on Orchard H100:
  CAUSAL_CONV1D_FORCE_BUILD=TRUE MAX_JOBS=8 TORCH_CUDA_ARCH_LIST="9.0" \
    pip install --no-build-isolation --no-deps "causal-conv1d>=1.5.0.post8"
  ```
- **Crucially:** As proven below, **even WITHOUT `fla` or `causal-conv1d`**, our zero-dependency local recipe (`work_fast_vla_kernels/fast_deltanet.py`) ALREADY reaches **`68.6%` of RTX 6000 Ada's physical HBM bandwidth roofline** (`28.57 ms` at 32L vs `19.6 ms` theoretical raw weight read!) and clears `<= 150 ms p95` by `34–59 ms`!

### 2.2 Stage 0 — Exact GatedDeltaNet Chunk Solver Conditioning & Micro-Benchmark (`fast_deltanet.py`)

We tested 4 drop-in replacements for the 63-iteration loop in `torch_chunk_gated_delta_rule` (all keeping full `fp32` state/decay math and `72/72` fp32 GDN parameters):

| Solver (`chunk_size=64`) | Micro `24L` `T=132` (`ms`) | Micro `24L` `T=232` (`ms`) | Synthetic `fp32` Max Diff | Real `m544` `L0 linear_attn` Max / Mean Diff (`ref_max=7.97`) | Verdict |
|---|---:|---:|---:|---:|:---:|
| `eager_torch_ref` (`transformers`) | 94.56 | 117.60 | `0.00e+00` | `0.00e+00` / `0.00e+00` | Baseline (slow) |
| **`triton_fwdsub`** *(1-launch Triton forward substitution, `torch.library.custom_op`)* | **21.60** (`4.38×`) | **23.52** (`5.00×`) | `3.73e-09` | **`6.10e-05` / `3.30e-09`** | **PROMOTE (Best accuracy + fastest compiled)** |
| **`solve_triangular`** *(`torch.linalg.solve_triangular`, pure PyTorch)* | **20.16** (`4.69×`) | **22.32** (`5.27×`) | `3.73e-09` | **`2.44e-04` / `3.09e-08`** | **PROMOTE (Fastest pure-eager zero-Triton)** |
| `neumann_log2` *(5-step squaring `(I+M)(I+M^2)...`)* | 22.32 | 27.84 | `3.73e-09` | **`3.13e-01` / `7.12e-04`** (FAIL) | **KILL** (ill-conditioned on real weights) |
| `triton_tril_inv` *(Triton log2 squaring)* | 29.52 | 34.56 | `3.73e-09` | degraded at L15+ (`cos=0.9929`) | **KILL** (same squaring conditioning loss) |

*(Important numerical lesson: squaring `M` matches Gaussian micro-tests to `3.7e-9`, but real `m544` Qwen3.5 layers have near-unit off-diagonals that amplify rounding under squaring. Exact forward substitution (`triton_fwdsub` & `solve_triangular`) eliminates this completely — `3.30e-9` mean abs error on real `L0 linear_attn`!)*

### 2.3 Standalone Real `Qwen3.5-9B` (`m544`, `72/72` fp32 GDN) Compile & Kernel Ablation

Measured on GPU `5` (`100` warmups + `200` iters, `qwen_llm_kernels_receipt.json`):

| Variant (`Qwen3.5-9B` Pure LLM, Real Token Embeds) | `T=132, 24L` `p50 / p95` (ms) | `T=132, 32L` `p50 / p95` (ms) | `T=232, 24L` `p50 / p95` (ms) | `T=232, 32L` `p50 / p95` (ms) | First-Run Compile (`T=132/232`) | `32L` `norm_cos` vs Eager |
|---|---:|---:|---:|---:|---:|---:|
| `1_eager_unmod` (Reference) | `82.29 / 82.68` | `109.78 / 110.52` | `85.05 / 85.46` | `113.22 / 114.74` | `—` | `1.000000` |
| `2_eager_triton_fwdsub` (No compile) | `31.03 / 31.42` | `41.31 / 46.93` | `35.15 / 35.33` | `47.11 / 47.27` | `0s` | `0.999970` |
| `3_eager_solve_triangular` (No compile) | `30.15 / 30.30` | `40.00 / 40.28` | `35.62 / 35.78` | `47.66 / 47.83` | `0s` | `0.999970` |
| `4_compile_default_unmod` (`torch.compile default`) | `27.83 / 27.99` | `37.30 / 37.51` | `32.56 / 32.75` | `43.53 / 43.71` | `22.5s / 57.5s` | `0.999959` |
| `5_compile_ro_unmod` (`torch.compile reduce-overhead`) | `26.41 / 26.56` | `35.58 / 35.74` | `31.59 / 31.83` | `42.49 / 42.69` | `12.6s / 48.3s` | `0.999959` |
| `6_compile_def_triton_fwdsub` | `25.59 / 25.69` | `34.52 / 34.74` | **`30.85 / 31.00`** | **`41.66 / 41.85`** | **`6.2s / 15.3s`** | **`0.999959`** |
| **`7_compile_cg_triton_fwdsub`** *(Whole-LLM CUDAGraph)* | **`25.26 / 25.31`** | **`34.02 / 34.17`** | `30.90 / 31.04` | `41.86 / 42.28` | **`2.5s` cap** | **`0.999959`** |
| `8_compile_ro_triton_fwdsub` | `25.90 / 26.00` | `34.67 / 34.77` | `31.13 / 31.28` | `41.74 / 41.94` | `4.2s / 12.6s` | `0.999959` |
| `9b_compile_cg_solve_tri` *(Pure PyTorch + CUDAGraph)* | `25.63 / 25.88` | `34.62 / 34.77` | `31.74 / 32.02` | `41.97 / 42.18` | `4.2s / 13.6s` | `0.999959` |

*(Note: `triton_fwdsub` compiles `3.6×–3.8×` faster than unmodified `torch.compile` because Inductor does not unroll 63 in-place loop steps, achieves identical `0.999959` cosine similarity to unmodified `torch.compile`, and runs faster across every sequence length and depth.)*

### 2.4 TRUE End-to-End `10.72B` Batch-1 VLA Latency & Parity Table (Real `m544` + `Arm C Step-1k`)

Measured on GPU `5` (`fast_vla_kernels_receipt.json`, `10,724.04M` live params, `72/72` fp32 `GatedDeltaNet` re-verified before every run, **`100` warmups + `200` measured iterations** per row, CUDA events per component + synchronized E2E latency):

#### A. `Nav N=1` (`Arm C` KV Cache `cache=7->8`, Unpooled, `32` Text Tok, `NavActionHead`)

| Path (`10.72B` Live Real Weights) | LLM Depth | `p50` (ms) | **`p95` (ms)** | `p99` (ms) | Hz (`p50`) | `Qwen ViT` | `Arm C` | `NatGeo+Slots+Br` | **`Qwen LLM`** | `Head` | Peak VRAM (GiB) | Action `max_abs` / `cos` vs Eager | `<=150ms p95` Gate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|:---:|
| `A_eager_unmod` (Baseline) | 24L | 158.79 | 164.39 | 167.78 | 6.3 | 13.32 | 44.90 | 8.25 | 91.09 | 1.03 | 23.78 | `0.00` / `1.000000` | FAIL (+14.4 ms) |
| `A_eager_unmod` (Baseline) | 32L | 189.08 | 191.47 | 198.57 | 5.3 | 13.40 | 44.96 | 8.30 | 121.53 | 0.71 | 23.78 | `0.00` / `1.000000` | FAIL (+41.5 ms) |
| `B_eager_fast_gdn` (`solve_triangular`, no compile) | 24L | 101.44 | **102.30** | 103.49 | 9.9 | 13.16 | 45.19 | 8.25 | 33.71 | 1.00 | 23.81 | **`4.39e-3`** / `0.999982` | **PASS (-47.7 ms)** |
| `B_eager_fast_gdn` (`solve_triangular`, no compile) | 32L | 112.19 | **118.31** | 120.53 | 8.9 | 13.22 | 45.21 | 8.28 | 44.75 | 0.63 | 23.81 | **`4.39e-3`** / `0.999982` | **PASS (-31.7 ms)** |
| `C_compile_default_unmod` (`compile default`) | 24L | 96.35 | **102.28** | 103.19 | 10.4 | 13.23 | 45.51 | 8.25 | 28.51 | 0.77 | 23.81 | `1.15e-2` / `0.999865` | **PASS (-47.7 ms)** |
| `C_compile_default_unmod` (`compile default`) | 32L | 105.30 | **108.02** | 111.63 | 9.5 | 13.29 | 45.49 | 8.25 | 37.73 | 0.35 | 23.81 | `1.15e-2` / `0.999865` | **PASS (-42.0 ms)** |
| `C2_compile_ro_unmod` (`compile reduce-overhead`) | 24L | 91.91 | **93.15** | 94.41 | 10.9 | 13.23 | 45.69 | 8.18 | 24.44 | 0.24 | 23.82 | `1.15e-2` / `0.999865` | **PASS (-56.9 ms)** |
| `C2_compile_ro_unmod` (`compile reduce-overhead`) | 32L | 101.10 | **103.67** | 106.43 | 9.9 | 13.52 | 46.24 | 8.35 | 32.51 | 0.26 | 23.81 | `1.15e-2` / `0.999865` | **PASS (-46.3 ms)** |
| `D_compile_default_fast_gdn` (`triton_fwdsub`) | 24L | 90.65 | **92.15** | 92.48 | 11.0 | 13.33 | 45.88 | 8.31 | 22.74 | 0.24 | 23.82 | `1.34e-2` / `0.999837` | **PASS (-57.9 ms)** |
| `D_compile_default_fast_gdn` (`triton_fwdsub`) | 32L | 99.05 | **100.11** | 105.58 | 10.1 | 13.37 | 46.94 | 8.23 | 30.14 | 0.25 | 23.81 | `1.34e-2` / `0.999837` | **PASS (-49.9 ms)** |
| **`E_compile_cudagraph_llm` (WINNER)** | **24L** | **89.78** | **91.23** | **91.53** | **11.1** | 13.35 | 46.14 | 8.28 | **21.41** | 0.24 | **23.84** | **`8.54e-3`** / **`0.999919`** | **PASS (-58.8 ms)** |
| **`E_compile_cudagraph_llm` (WINNER)** | **32L** | **97.98** | **98.86** | **99.78** | **10.2** | 13.44 | 47.48 | 8.25 | **28.57** | 0.25 | **23.84** | **`8.54e-3`** / **`0.999919`** | **PASS (-51.1 ms)** |
| `F_compile_ro_fast_gdn` (`reduce-overhead`) | 24L | 90.04 | 96.30 | 97.64 | 11.1 | 13.44 | 45.99 | 8.29 | 21.94 | 0.24 | 23.82 | `1.34e-2` / `0.999837` | **PASS (-53.7 ms)** |
| `F_compile_ro_fast_gdn` (`reduce-overhead`) | 32L | 98.51 | 99.38 | 102.32 | 10.2 | 13.40 | 47.46 | 8.18 | 29.14 | 0.25 | 23.81 | `1.34e-2` / `0.999837` | **PASS (-50.6 ms)** |
| `G_full_e2e_compiled_cg` *(+compiled ViT/DA3 MLPs)* | 24L | 92.18 | 100.15 | 100.61 | 10.8 | 14.13 | 48.11 | 8.18 | 21.33 | 0.24 | 23.74 | `1.73e-2` / `0.999629` | PASS (Regresses vs E) |
| `G_full_e2e_compiled_cg` *(+compiled ViT/DA3 MLPs)* | 32L | 106.21 | 110.93 | 111.29 | 9.4 | 16.06 | 51.89 | 9.75 | 28.39 | 0.26 | 23.73 | `1.73e-2` / `0.999629` | PASS (Regresses vs E) |

#### B. `LIBERO N=2` (`Arm C` Fresh `N=2` Bidir, Unpooled, `32` Text Tok, `QwenOFTHead` 8-Step Chunk)

| Path (`10.72B` Live Real Weights) | LLM Depth | `p50` (ms) | **`p95` (ms)** | `p99` (ms) | Policy / Ctrl Hz | `Qwen ViT` | `Arm C` | `NatGeo+Slots+Br` | **`Qwen LLM`** | `Head` | Peak VRAM (GiB) | Action `max_abs` / `cos` vs Eager | `<=150ms p95` Gate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|:---:|
| `A_eager_unmod` (Baseline) | 24L | 169.36 | 170.61 | 172.16 | 5.9 / 47.2 | 14.59 | 53.42 | 7.11 | 93.37 | 0.70 | 23.08 | `0.00` / `1.000000` | FAIL (+20.6 ms) |
| `A_eager_unmod` (Baseline) | 32L | 201.09 | 202.09 | 202.40 | 5.0 / 39.8 | 14.70 | 53.54 | 7.15 | 125.00 | 0.58 | 23.09 | `0.00` / `1.000000` | FAIL (+52.1 ms) |
| `B_eager_fast_gdn` (`solve_triangular`, no compile) | 24L | 112.25 | **113.55** | 122.88 | 8.9 / 71.3 | 14.76 | 55.02 | 7.15 | 34.67 | 0.58 | 23.10 | **`7.81e-3`** / `0.999986` | **PASS (-36.5 ms)** |
| `B_eager_fast_gdn` (`solve_triangular`, no compile) | 32L | 124.25 | **130.44** | 132.02 | 8.0 / 64.4 | 14.85 | 55.36 | 7.21 | 46.28 | 0.43 | 23.10 | **`7.81e-3`** / `0.999986` | **PASS (-19.6 ms)** |
| `C_compile_default_unmod` (`compile default`) | 24L | 110.49 | **111.43** | 112.94 | 9.1 / 72.4 | 14.68 | 54.59 | 7.17 | 33.54 | 0.44 | 23.10 | `1.17e-2` / `0.999963` | **PASS (-38.6 ms)** |
| `C_compile_default_unmod` (`compile default`) | 32L | 121.08 | **126.08** | 127.42 | 8.3 / 66.1 | 14.70 | 54.85 | 7.18 | 43.98 | 0.32 | 23.10 | `1.17e-2` / `0.999963` | **PASS (-23.9 ms)** |
| `C2_compile_ro_unmod` (`compile reduce-overhead`) | 24L | 108.34 | **110.19** | 112.22 | 9.2 / 73.8 | 15.18 | 56.02 | 7.29 | 29.37 | 0.30 | 23.10 | `1.17e-2` / `0.999963` | **PASS (-39.8 ms)** |
| `C2_compile_ro_unmod` (`compile reduce-overhead`) | 32L | 117.84 | **119.25** | 121.08 | 8.5 / 67.9 | 15.14 | 56.06 | 7.21 | 38.95 | 0.33 | 23.10 | `1.17e-2` / `0.999963` | **PASS (-30.8 ms)** |
| `D_compile_default_fast_gdn` (`triton_fwdsub`) | 24L | 106.00 | **107.34** | 108.00 | 9.4 / 75.5 | 14.94 | 56.18 | 7.26 | 27.18 | 0.30 | 23.10 | **`9.77e-3`** / `0.999977` | **PASS (-42.7 ms)** |
| `D_compile_default_fast_gdn` (`triton_fwdsub`) | 32L | 115.87 | **116.44** | 116.67 | 8.6 / 69.0 | 15.14 | 56.77 | 7.29 | 36.23 | 0.32 | 23.10 | **`9.77e-3`** / `0.999977` | **PASS (-33.6 ms)** |
| **`E_compile_cudagraph_llm` (WINNER)** | **24L** | **104.48** | **106.34** | **106.57** | **9.6 / 76.6** | 15.07 | 56.19 | 7.30 | **25.59** | 0.30 | **23.14** | **`9.77e-3`** / **`0.999977`** | **PASS (-43.7 ms)** |
| **`E_compile_cudagraph_llm` (WINNER)** | **32L** | **114.94** | **115.80** | **116.28** | **8.7 / 69.6** | 15.38 | 57.25 | 7.33 | **34.51** | 0.32 | **23.15** | **`9.77e-3`** / **`0.999977`** | **PASS (-34.2 ms)** |
| `F_compile_ro_fast_gdn` (`reduce-overhead`) | 24L | 103.97 | **106.05** | 106.41 | 9.6 / 76.9 | 14.84 | 55.67 | 7.15 | 25.83 | 0.30 | 23.10 | **`9.77e-3`** / `0.999977` | **PASS (-44.0 ms)** |
| `F_compile_ro_fast_gdn` (`reduce-overhead`) | 32L | 114.60 | 117.69 | 118.09 | 8.7 / 69.8 | 15.22 | 57.02 | 7.17 | 34.66 | 0.32 | 23.10 | **`9.77e-3`** / `0.999977` | **PASS (-32.3 ms)** |
| `G_full_e2e_compiled_cg` *(+compiled ViT/DA3 MLPs)* | 24L | 107.30 | 110.36 | 111.69 | 9.3 / 74.6 | 17.12 | 57.09 | 7.23 | 25.17 | 0.30 | 23.11 | `1.56e-2` / `0.999918` | PASS (Regresses vs E) |
| `G_full_e2e_compiled_cg` *(+compiled ViT/DA3 MLPs)* | 32L | 117.56 | 119.15 | 119.75 | 8.5 / 68.1 | 17.29 | 58.35 | 7.32 | 34.06 | 0.31 | 23.13 | `1.56e-2` / `0.999918` | PASS (Regresses vs E) |

---

## Promotion Recommendations (Ready for Immediate Integration Post-Audit)

1. **Unblock `Stage-1B-Geom` Habitat `90°` FoV Generalization (Task 1):** Mix `/scratch/jjyeung/orch_home_distill/work_hab_multifov_train/out/manifest.jsonl` (`120` clips across `55°/72°/90°/105°`, `61` train-only MP3D scenes, `0` leaks, identical `opencv_c2w_zup_world_v1` schema as K1) directly into `Stage-1B-Geom` training.
2. **Default Zero-Compression Serving Recipe for `10.72B` Spatial-V2 (Task 2):**
   - **Recommended Production Path (`Path E`):** Patch `linear_attn.chunk_gated_delta_rule` with `triton_fwdsub` (`work_fast_vla_kernels/fast_deltanet.py`), compile the 24/32 LLM decoder layers with `torch.compile(fullgraph=False, mode="default")`, capture the static-shape LLM+SlotXAttn loop in one `torch.cuda.CUDAGraph`, and keep `Arm C` + `Qwen ViT` eager (compiling ViT/DA3 MLPs regressed both speed and parity in Path G). Result: **`91.23 ms p95`** (`Nav N=1 tap-24`), **`98.86 ms p95`** (`Nav N=1 32L`), **`106.34 ms p95`** (`LIBERO N=2 tap-24`), **`115.80 ms p95`** (`LIBERO N=2 32L`), strict `< 1e-2` action parity (`8.54e-3` / `9.77e-3`), `72/72` fp32 GDN preserved, `23.1–23.8 GiB` VRAM.
   - **Dynamic-Shape / Zero-Compile Fallback (`Path B`):** Even without `torch.compile`, swapping `torch_chunk_gated_delta_rule` to `solve_triangular` (pure PyTorch) clears `<= 150 ms p95` on every config (`102.3–130.4 ms p95`, action diff `4.39e-3`–`7.81e-3`, `0s` compile time) for variable-length training/eval rollouts.
   - **PYTHONPATH Fix:** Always place `/scratch/jjyeung/envs/sam3_capretry_native_v1/lib/python3.12/site-packages` **before** `/scratch/jjyeung/geo_bakeoff_kit/runtime/site` so `torch.compile` and Inductor load cleanly.
