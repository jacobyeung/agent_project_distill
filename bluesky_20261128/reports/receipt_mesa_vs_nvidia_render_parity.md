# Receipt: NVIDIA EGL vs Mesa 26.3.1 llvmpipe render parity (trinity-2-18, 2026-11-30)

**Verdict: PASS** (pooled PSNR 45.57 dB >= 35, SSIM 0.9970 >= 0.99, max |channel bias| 0.17/255 <= 0.5, no channel/gamma flip).

Setup: 3 MP3D val_unseen scenes x 20 frames, 256x256x3 uint8, identical poses (navmesh seed 0, 1 random point, 19x turn_left 15deg), one clean subprocess per (renderer, scene) via `/scratch/jjyeung/orch_home_distill/bluesky_20261128/diag_mesa_egl/parity_scripts/run_parity.sh`; probe `/scratch/jjyeung/orch_home_distill/bluesky_20261128/diag_mesa_egl/render_probe.py`.
- Reference: GPU 0, CUDA_VISIBLE_DEVICES=0, 10_nvidia.json, gpu_device_id=0, no LIBGL_ALWAYS_SOFTWARE, no Mesa LD_LIBRARY_PATH. GL_RENDERER: `NVIDIA GeForce RTX 3080 Ti/PCIe/SSE2 by NVIDIA Corporation` (all 3 scenes).
- Candidate: CUDA_VISIBLE_DEVICES="", LIBGL_ALWAYS_SOFTWARE=1, LP_NUM_THREADS=8, habitat_numba_stub on PYTHONPATH, shipped Mesa tar (extracted to /tmp/parity_check_20261130/mesa) LD_LIBRARY_PATH + abs-path Mesa ICD json, gpu_device_id=-1. GL_RENDERER: `llvmpipe (LLVM 23.1.6, 256 bits) by Mesa` (all 3 scenes).
- SSIM: gray (BT.601), 11x11 Gaussian sigma 1.5, mean per frame. Bias = mean(mesa - nvidia) per channel in 0-255 units. ms/frame = median of frames 1..19 (scene medians; pooled = median of scene medians).

| scene | mean RGB nv | mean RGB mesa | MAD | p95 | max | MSE | PSNR | SSIM | bias R/G/B | ms nv | ms mesa |
|---|---|---|---|---|---|---|---|---|---|---|---|
| x8F5xyUWy9e | 127.28/123.63/140.23 | 127.09/123.45/140.09 | 0.759 | 2 | 126 | 2.40 | 44.34 | 0.9962 | -0.19/-0.18/-0.14 | 0.9 | 13.4 |
| zsNo4HB9uLZ | 136.34/133.82/128.69 | 136.23/133.70/128.59 | 0.632 | 2 | 145 | 1.91 | 45.33 | 0.9972 | -0.11/-0.13/-0.10 | 1.0 | 18.8 |
| QUCTc6BB5sX | 153.24/133.50/101.49 | 153.03/133.35/101.47 | 0.571 | 2 | 112 | 1.11 | 47.67 | 0.9976 | -0.21/-0.16/-0.02 | 2.0 | 18.2 |
| POOLED | 138.96/130.32/123.47 | 138.79/130.16/123.38 | 0.654 | 2 | 145 | 1.80 | 45.57 | 0.9970 | -0.17/-0.15/-0.09 | 1.0 | 18.2 |



Notes:
- BGR-swap control: mean abs diff if Mesa channels were reversed = 22.8 / 12.4 / 34.6 (vs 0.57-0.76 unswapped), so channel order matches.
- Bias is ~-0.1 to -0.2/255 in every channel (Mesa marginally darker, uniform across channels), so no sRGB/gamma shift.
- p95 abs diff = 2; max diff 112-145 occurs at isolated geometry/texture edge pixels (rasterization/filtering differences), not a global shift.
- Mesa is ~18 ms/frame at LP_NUM_THREADS=8 vs ~1 ms on the GPU (single probe run per cell; not a timing benchmark).
- Files: metrics `/scratch/jjyeung/orch_home_distill/bluesky_20261128/diag_mesa_egl/parity_out/parity_metrics.json`; frames `/scratch/jjyeung/orch_home_distill/bluesky_20261128/diag_mesa_egl/parity_out/{nvidia,mesa}_<scene>.npy`; side-by-side (nvidia | mesa | 5x |diff|, frame 10) `/scratch/jjyeung/orch_home_distill/bluesky_20261128/diag_mesa_egl/parity_out/sidebyside_<scene>_f10.png`. No git, no deletions, no writes to /home or /data*; GPU 0 was idle before and used only by the NVIDIA runs.
