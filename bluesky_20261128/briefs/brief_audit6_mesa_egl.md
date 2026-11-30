# Read-Only Cross-Check Audit #6 — Orchard Habitat Mesa EGL + `habitat_numba_stub` (`work_nav_e2e_vla`)

## Role & Scope
Perform an independent, adversarial, **read-only** code audit of the Orchard Habitat EGL + Mesa llvmpipe + `habitat_numba_stub` changes in `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/` (compared against commit `178f066`, Checkpoint `#50`).
Print your complete audit report directly to stdout (do NOT attempt to write files — you are running in `--read-only` mode, and the runner captures your stdout to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit6_orchard_nav_mesa_egl.md`).
Do NOT edit any code, do NOT run Git write commands, do NOT delete anything, and do NOT submit Slurm jobs.

## Files to Inspect
1. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/orchard_eval_nav_launch.sh`
2. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/eval_nav_closed_loop.py`
3. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/habitat_numba_stub/numba/__init__.py`
4. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/test_nav_eval_orchard.py`
5. Context receipts (for Orchard node facts only — verify claims against code):
   - `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_diag_habitat_mesa_egl.md`
   - `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_orchard_habitat_egl.md`

## Specific Adversarial Checks (Report Verified Bugs Only)
1. **Mesa staging & `50_mesa.json` / `LD_LIBRARY_PATH` / `LIBGL_DRIVERS_PATH` / `EGL_DRIVERS_PATH`:**
   - On Orchard Ubuntu 24.04 (glibc 2.39, host Mesa 25.2.8 + host glvnd `libEGL.so.1`/`libGLdispatch.so.0`), can shipped `nav_mesa_llvmpipe_26.3.1.tar.zst` collide with host or conda libs (`libstdc++`, `libgcc_s`, `libLLVM`, `libdrm`, `libzstd`, `libGLdispatch`), or break `gcloud` / `python` / policy worker (`e_sv`)?
   - Is `LD_LIBRARY_PATH` strictly scoped to the Habitat process (never leaking into `nav_policy_worker.py` PyTorch CUDA/H100 process or `gcloud` CLI)?
   - What if `MESA_EGL_VENDOR_JSON` is set vs unset vs GCS tar missing vs sha256 mismatch? Is sha256 verification fail-closed when the GCS object exists?
   - Does `stage_shipped_mesa` leak files to `/home` or `/project`?
2. **`habitat_numba_stub/numba/__init__.py` & `PYTHONPATH` isolation:**
   - Could `habitat_numba_stub` break any `habitat_sim`, `quaternion`, `scipy`, `numpy`, or `navrun` code path used across all 600 `val_unseen_600_s0` episodes (e.g., `numba.njit(cache=True)`, `numba.jit(nopython=True)`, `numba.int64`, `numba.float32`, `numba.types`, `numba.typed`, `numba.extending`, `numba.config`, `numba.__version__`)?
   - Does `habitat_numba_stub` stay strictly out of `nav_policy_worker.py`'s `PYTHONPATH`?
   - Does `_check_mesa_llvm_isolation` reliably detect `llvmlite` / `numba` leakage without false positives or false negatives?
3. **Multi-worker `EVAL_WORKERS=4` + `HABITAT_GPU_MODE=mesa` + `LP_NUM_THREADS`:**
   - Verify `HABITAT_GPU_MODE=mesa` sets `gpu_device_id=-1` for ALL 4 workers while each policy worker (`nav_policy_worker.py`) still binds cleanly to its distinct `CUDA_VISIBLE_DEVICES` H100 GPU (`0,1,2,3`)!
   - Check `egl_probe.py` vs actual worker launch env parity: does the probe test the EXACT same `PYTHONPATH`, `LD_LIBRARY_PATH`, `__EGL_VENDOR_LIBRARY_FILENAMES`, `LIBGL_ALWAYS_SOFTWARE`, `LP_NUM_THREADS`, and `gpu_device_id` as the 4 eval workers?
   - Check signal handling (`SIGTERM`), `--merge-only` telemetry aggregation (`habitat_gpu_mode`, `libgl_always_software`, `habitat_numba`), and fail-closed GCS upload (`failed_logs_j<ID>` on probe or worker failure).
4. **Scientific validity & silent-degradation checks:**
   - Could Mesa llvmpipe silently render all-black/corrupted frames on any scene without failing?
   - Are `eval_meta.json` and `summary.json` unambiguously stamped with `habitat_gpu_mode`, `libgl_always_software`, and `habitat_numba`?

## Output Format
Print the complete report directly to stdout (keep it concise, under 100 lines) with:
- Verdict (`PASS` / `PASS WITH P1s` / `FAIL — P0s FOUND`)
- Numbered findings strictly separated into `P0 (blocking / crash / wrong-metric / silent-corruption)` and `P1 (edge-case / hardening / telemetry)`, each citing exact file + line numbers + concrete failure mode. Do NOT propose speculative rewrites or report non-bugs.
