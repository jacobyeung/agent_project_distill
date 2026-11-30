# Lane: `spatial_v2_v11/check_mesa_vs_nvidia_render_parity` — Quantitative NVIDIA EGL vs Mesa 26.3.1 llvmpipe Render Parity Check on `trinity-2-18`

## Goal
Before trusting Orchard Mesa llvmpipe closed-loop R2R-CE metrics for `N0`, `N1`, and `Spatial-V2 v1.1` (all trained on NVIDIA-rendered Habitat frames), measure exact pixel-level parity between **NVIDIA hardware EGL** (`gpu_device_id=0` on `trinity-2-18` RTX 3080 Ti) and **shipped Mesa 26.3.1 llvmpipe** (`gpu_device_id=-1`, `LIBGL_ALWAYS_SOFTWARE=1`, `habitat_numba_stub`) on identical MP3D `val_unseen` poses.

## Exact Procedure (Single GPU `0` on `trinity-2-18`, ~2–3 min)
1. **Verify GPU 0 is idle** (`nvidia-smi` on `trinity-2-18`; abort if GPU 0 has active processes).
2. **Inspect existing staged probe & assets on `trinity-2-18`:**
   - Existing script & assets from `diag_habitat_mesa_egl`:
     - `/scratch/jjyeung/orch_home_distill/bluesky_20261128/diag_mesa_egl/render_probe.py`
     - `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_mesa/mesa_tar/nav_mesa_llvmpipe_26.3.1.tar.zst`
     - `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/habitat_numba_stub`
     - Relocated env/assets in `/tmp/test_reloc_hab024` and `/tmp/test_reloc_assets` (or extract freshly to `/tmp/parity_check_20261130` if absent — zero writes to `/home` or `/data*`, zero deletions).
3. **Render identical 20-frame trajectories (`256×256×3 uint8`) across 3 diverse MP3D `val_unseen` scenes** (e.g., `x8F5xyUWy9e`, `zsNo4HB9uLZ`, `QUCTc6BB5sX`) using TWO clean subprocess invocations per scene:
   - **Reference (NVIDIA hardware EGL):** `CUDA_VISIBLE_DEVICES=0`, `__EGL_VENDOR_LIBRARY_FILENAMES=/usr/share/glvnd/egl_vendor.d/10_nvidia.json`, `gpu_device_id=0`, NO `LIBGL_ALWAYS_SOFTWARE`, NO shipped Mesa `LD_LIBRARY_PATH`. Log `GL_RENDERER` and `GL_VENDOR` to confirm NVIDIA hardware rendering!
   - **Candidate (shipped Mesa 26.3.1 llvmpipe, exact Orchard launcher recipe):** `CUDA_VISIBLE_DEVICES=""`, `LIBGL_ALWAYS_SOFTWARE=1`, `LP_NUM_THREADS=8`, `PYTHONPATH=/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/habitat_numba_stub:...`, shipped Mesa `LD_LIBRARY_PATH` + `50_mesa.json`, `gpu_device_id=-1`. Log `GL_RENDERER` to confirm `llvmpipe (LLVM 23.1.6, 256 bits)`.
4. **Compute & Save Exact Parity Metrics:**
   - For each scene (20 frames) and pooled across all 60 frames:
     - `mean_rgb_nvidia`, `mean_rgb_mesa`, `mean_abs_diff` (out of 255), `p95_abs_diff`, `max_abs_diff`, `MSE`, `PSNR (dB)`, `SSIM` (exact luminance/contrast/structure or `skimage`/manual 11×11 Gaussian window), per-channel bias `(R, G, B)` (checks for any sRGB/gamma or BGR channel swap!), and median ms/frame.
   - Save 1 side-by-side PNG (`nvidia | mesa | 5× amplified |diff|`) in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/diag_mesa_egl/parity_out/` (do NOT commit PNGs to git).
5. **Write Receipt:**
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_mesa_vs_nvidia_render_parity.md` with clear **PASS / WARN / FAIL** verdict (`PASS` if pooled PSNR `>= 35 dB`, SSIM `>= 0.99`, channel bias `<= 0.5/255`, zero channel/gamma flip) and full per-scene table.
   - Return a concise `<= 12`-line summary.

## Hard Constraints
- **Use ONLY `trinity-2-18` GPU 0 (read-only render probe, ~2 min); NEVER touch `trinity-2-28` GPUs or Orchard.**
- **ZERO deletions (`rm`/`rmdir`/`unlink`/`shutil.rmtree`), ZERO Git, ZERO edits to `/scratch/jjyeung/repo_distill_push`.**
