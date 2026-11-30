# Receipt: Habitat EGL on Orchard (JOB 177534): Mesa-only software path verified on CPU

**Verdict:** habitat_sim 0.2.4 renders real MP3D val_unseen frames on **Mesa llvmpipe with no NVIDIA EGL and no CUDA**. Three conditions are each required (each was ablated): `gpu_device_id=-1`, `LIBGL_ALWAYS_SOFTWARE=1`, and **no numba/llvmlite LLVM in the Habitat process**. The live `HABITAT_GPU_MODE=mesa` (added by the eglfix lane, 23:34 EST) has the first two but not the third. On the same mesa setup without the stub, it segfaults at the first shader JIT. I staged a patch on top of the eglfix version. It adds a numba stub, a fail-fast guard and an optional shipped Mesa 26.3.1. The patch is staged locally only: no live files, GCS, Git, Slurm or GPU were touched, and nothing was deleted.

Host: trinity-2-18 (CPU only, `CUDA_VISIBLE_DEVICES=""`), with the tests on trinity-2-28 (CPU only). Orchard facts came from one read-only ssh to `orchard-login-001`.

## 1. Root cause (exact)
- **Error string.** It comes from Magnum `WindowlessEglApplication.cpp` (in `habitat_sim_bindings*.so`). habitat-sim always passes `sim_cfg.gpu_device_id` as Magnum's **CUDA device**. For any id ≥ 0, Magnum queries `EGL_CUDA_DEVICE_NV` on every EGL device. Mesa devices never answer, which gives "unable to find CUDA device N among 9". Reproduced on 2-18 with only `50_mesa.json`: "unable to find CUDA device 0 among 8 EGL devices".
- **`gpu_device_id=-1`** becomes `~0u`, which skips the CUDA lookup, and Magnum takes EGL device `0`. The bindings call `eglQueryDevices(device()+1)`. Mesa lists its software device **last**, so device 0 is an NVIDIA DRM render node with no Mesa driver, which gives `EGL_NOT_INITIALIZED`.
- **`MAGNUM_DEVICE=<k>` is ignored by habitat-sim 0.2.4.** With `MAGNUM_DEVICE=7` and gid=-1, the log still reads "choosing device 0". The eglfix lane's `default` mode, which scans `MAGNUM_DEVICE`, therefore cannot reach other devices.
- **`LIBGL_ALWAYS_SOFTWARE=1`** (Mesa 26) makes Mesa enumerate only the software device ("found 1 EGL devices"), so device 0 is llvmpipe. Mesa prints a harmless warning: "Not allowed to force software rendering when API explicitly selects a hardware device".
- **LLVM clash (new finding).** `habitat_sim` imports `quaternion`, which imports `numba`, which loads llvmlite's `libLLVM-14.so`. Its `STB_GNU_UNIQUE` statics (`FoldingSetInfo`) override Mesa's LLVM, and llvmpipe segfaults in `SelectionDAG` during `llvmpipe_create_context` (gdb backtrace). Orchard's host Mesa 25.2.8 links its own shared LLVM, so the same clash is expected there.
- **Mixed glvnd copies.** Mixing glvnd builds (host `libOpenGL` 1.3.4 with conda `libGLdispatch` 1.7) gives an empty `GL_RENDERER` and all-black frames. The shipped Mesa therefore excludes glvnd.

## 2. Verified Mesa-only render (2-18, host `50_mesa.json` only, `CUDA_VISIBLE_DEVICES=""`)
Stack: conda-forge Mesa 26.3.1 llvmpipe (LLVM 23.1.6), `GL_RENDERER: llvmpipe (LLVM 23.1.6, 256 bits) by Mesa`, OpenGL 4.6 Core.

| check | result |
|---|---|
| x8F5xyUWy9e, 20 frames 256×256×3 uint8 (15° turns) | mean 130.2, std 47.4; frame 0 mean 128.2, std 45.9, 98.4% non-black; 13.1 ms/frame median (`out/v_stub_f0.png`: real doorway/corridor) |
| all 11 val_unseen scenes, 24 frames each | all non-black (frame-0 non-black 0.84–1.00, means 56–133); 9.3–47.0 ms/frame median; init 3–19 s (`out/scenes_summary.txt`) |
| determinism | repeat run, LP_NUM_THREADS=1, LP_NUM_THREADS=4 and the preload variant are all **MSE 0.0, SSIM 1.0, max \|Δ\| 0** against the reference run; adjacent turn frames MSE 3647 (SSIM 0.39), so the camera really moves |
| threads | 1 thread 19.4 ms; 4 threads 14.0 ms; default 13.1 ms. **4 concurrent renderers:** 10.6–16.6 ms/frame each |
| launcher's own `egl_probe.py` (navrun Environment + `_HabitatGpuProxy(-1)`) | `EGL_PROBE_OK gpu_device_id=-1 scene=zsNo4HB9uLZ shape=(256, 256, 3) mean=145.96`; the same probe without the stub gives **SIGSEGV** |
| shipped tar extracted fresh + absolute-path vendor json + patched code | `EGL_PROBE_OK … mean=145.96`; without the stub, the patched eval raises a clear `RuntimeError` instead of segfaulting |
| **end-to-end on 2-28**: real `eval_nav_closed_loop.py --tiny --device cpu`, Mesa mode, 2 episodes × 40 steps | `EVAL_COMPLETE`; e2e step p50 282.9 ms against tiny-policy 269.3 ms, so Habitat render + step ≈ 14 ms/step |

Ablations (all on Mesa 26.3.1): gid=0 gives "unable to find CUDA device 0"; no `LIBGL_ALWAYS_SOFTWARE` gives `EGL_NOT_INITIALIZED`; no stub gives SIGSEGV (exit 139). `MESA_LOADER_DRIVER_OVERRIDE=kms_swrast` segfaults, and `=swrast` gives `EGL_NOT_INITIALIZED`. Preloading Mesa's `libLLVM.so.23.1` with RTLD_LOCAL before `import habitat_sim` also works. I rejected it because numba's JIT would then run on foreign LLVM statics.

**Reference comparison:** there is no cached NVIDIA-rendered reference, and GPU use on Trinity was not allowed, so llvmpipe-vs-NVIDIA pixel MSE/SSIM is **not measured**. The scripts are ready (see §6).

## 3. Orchard facts (login node, same image family)
Ubuntu 24.04.5, glibc 2.39. NVIDIA **580.159.03** server, **compute-only** (`libnvidia-compute-580-server`; no `libnvidia-gl-580-server`, no `libEGL_nvidia`). Host Mesa **25.2.8** with `libgl1-mesa-dri` / `mesa-libgallium` (llvmpipe present). `nvidia-container-toolkit` 1.20.2 is installed. Host Mesa 25.2.8 is untested; this Trinity node has no DRI drivers at all, and Ubuntu binaries cannot run on el8.

## 4. Patch (staged; applies on top of the eglfix lane's live version, which is unchanged since my snapshot)
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_mesa/`
- `mesa_patch_on_eglfix.diff` (176+/10−). The patched tree is at `build/work_nav_e2e_vla/`, and the eglfix baseline at `base_snapshot/`.
- `habitat_numba_stub/numba/__init__.py` (new): identity `jit`/`njit` and `prange=range`, with **no `vectorize`**, so quaternion takes its own pure-numpy fallback. Only the Habitat process sees it; the policy worker never does.
- **Launcher** (mesa mode only):
  - Probe and workers get `PYTHONPATH=<CODE_DIR>/habitat_numba_stub:…`, and the launch line logs `habitat_pythonpath_prefix=`.
  - `stage_shipped_mesa` uses `MESA_LLVMPIPE_DIR`. Otherwise it fetches `${GCS_EVAL_ASSETS}/nav_mesa_llvmpipe_26.3.1.tar.zst` (sha256-verified), but only once mesa mode is reached and the object exists.
  - It writes `WORK_ROOT/mesa_llvmpipe/50_mesa.json`, which names the shipped `libEGL_mesa.so.0` by absolute path.
  - It falls back to the host `50_mesa.json` when the tar is absent; an explicit `MESA_EGL_VENDOR_JSON` wins.
- **`eval_nav_closed_loop.py`:** `_check_mesa_llvm_isolation` fails fast when `LIBGL_ALWAYS_SOFTWARE=1`, gid=-1 and `llvmlite` is loaded. Meta records `libgl_always_software` and `habitat_numba`.
- **Tests:**
  - The fake sim's mesa mode now requires the stub, so the unpatched launcher fails it.
  - New tests: stub contract, the guard, and shipped Mesa via GCS tar / `MESA_LLVMPIPE_DIR` / missing-object fallback.
- **Shipped Mesa:** `mesa_tar/nav_mesa_llvmpipe_26.3.1.tar.zst`, 78,063,039 B, sha256 `be6f6f8fe5103d160a23749a1926c13c0180360324a397b59e44880fa8135ab5`. It holds 56 libs (the closure not already in nav_habitat024; no glvnd), plus `PROVENANCE.txt` and `conda_packages.txt`. It needs glibc ≥ 2.17.

## 5. Tests (trinity-2-28, CPU only, `/scratch/jjyeung/nav_mesa_tests_20261130/`)
| check | result |
|---|---|
| `bash -n` patched launcher | rc 0 |
| p1cpu, transformers 5.12.1, torch 2.11.0+cpu: `test_nav_e2e.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`, `test_nav_eval_orchard.py` | **59 passed**, 0 failed (428.7 s) |
| tf530, transformers 5.3.0, same four files | **59 passed**, 0 failed (427.9 s) |
| Do the tests catch the gap? Same tests against the eglfix baseline launcher/eval with no stub dir (`mut/`) | the 4 mesa/stub tests **fail** (`…falls_back…then_mesa`, `…stub_contract`, `…mesa_guard…`, `…shipped_llvmpipe…`) |
| Tested files vs the 2-18 build | md5-identical (`md5.txt`) |

**Code tar** (staged locally; **GCS not touched**): `stage/nav_code_mesa/nav_e2e_code_v3_fsdp2.tar.zst`, 130,037 B, sha256 `c0d74bcf2bbc28ded0c919b4633ecdda3ade9ed670a0d98444ff7d17800d6433`.
- It holds the same 24 entries in the same order (0/0 owner), plus `habitat_numba_stub/`, `habitat_numba_stub/numba/` and `__init__.py` appended.
- The extracted files byte-match the tested build.
- Against the current GCS tar (`f123fac9…`), only `eval_nav_closed_loop.py`, `orchard_eval_nav_launch.sh` and `test_nav_eval_orchard.py` differ. That diff covers both the eglfix lane's changes and mine.

## 6. Solution 2 and fallbacks
- **NVIDIA EGL userspace:** ship `libnvidia-gl-580-server_580.159.03` (`libEGL_nvidia.so.580.159.03`, `libnvidia-eglcore`, `libnvidia-glsi`, `libnvidia-gpucomp`, `libnvidia-glcore`) with a generated `10_nvidia.json`. It renders on the H100s but must match the kernel driver exactly and breaks on any Orchard driver update; the probe would catch that. The Mesa path depends on no driver. At about 14 ms/step it adds roughly 3 s per 200-step episode next to the policy's GPU step, so **Mesa is the cleaner choice**.
- **trinity-2-18 (d):** `libEGL_nvidia.so.0` = **yes** (driver 595.71.05; `10_nvidia.json` + `50_mesa.json` in `/usr/share/glvnd/egl_vendor.d`).
- **Pixel reference still needed:** when GPU use is allowed, render the same poses on 2-18 with NVIDIA EGL and compare against llvmpipe (`diag_mesa_egl/render_probe.py <gid> <scene> <out> 20 256`). That would measure the render shift for a policy trained on GPU-rendered frames.

## 7. Recommended next step
1. Orchestrator: merge `mesa_patch_on_eglfix.diff` into the live tree, or have the eglfix lane do it (it owns those files now).
2. Upload `nav_mesa_llvmpipe_26.3.1.tar.zst` (+ `.sha256`) to `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval_assets/`. This is a new object name and does not touch the code tar.
3. Repack the code tar after N1 staging finishes.
4. Rerun the 4-episode smoke with `HABITAT_GPU_MODE=mesa`, which skips about 20 doomed probes on Orchard, and `EVAL_WORKERS=4`.
5. Optional: set `LP_NUM_THREADS=8` per Habitat worker if the job's CPU allocation is small.

## Artifacts
- `diag_mesa_egl/`: `render_probe.py`, `run_case*.sh`, `run_launcher_probe.sh`, `numba_stub/`, `out/*.log|*.npy|*_f0.png`, `out/scenes_summary.txt`
- 2-28: `/tmp/nav_mesa_e2e/out/{eval_summary.json,episodes.jsonl}`
- Lab notes (2-18 `/tmp`, regenerable): `/tmp/mesa_cf` (full conda Mesa prefix), `/tmp/mesa_min` (closure), `/tmp/test_reloc_{hab024,assets}`
