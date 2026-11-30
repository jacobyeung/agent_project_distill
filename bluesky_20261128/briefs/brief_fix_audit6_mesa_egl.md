# Lane: `spatial_v2_v11/fix_audit6_mesa_egl` — Remediate ALL Neon Audit #6 P0/P1 Findings in `work_nav_e2e_vla`

## Context
Independent Cross-Check Audit #6 (`gemini-4-neon`, `--read-only`) audited Checkpoint `#52` (`3f087a2`) and found **2 verified P0s and 4 verified P1s** in `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/` (full audit at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit6_orchard_nav_mesa_egl.md`).
Your job is to fix ALL 6 findings cleanly in `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`, verify every fix with unit tests in BOTH `p1cpu` (transformers 5.12.1) and `tf530` (transformers 5.3.0) on `trinity-2-28` (CPU only), verify the new tests catch the pre-fix bugs (mutation/regression check), repack + backup (`.prev_audit6`) + upload + re-download-verify `nav_e2e_code_v3_fsdp2.tar.zst` on GCS, and write a concise receipt.

## Exact Fixes Required (All 2 P0s + All 4 P1s)

1. **P0-1 — Explicit `HABITAT_GPU_MODE=mesa` MUST run `probe_mesa` (`orchard_eval_nav_launch.sh`):**
   - Replace the `elif [ "${HABITAT_GPU_MODE}" = "mesa" ]` block (which skipped `egl_probe.py`) so it calls `probe_mesa` and fails closed (`exit 4` + tail of `${EGL_PROBE_LOG}`) if `probe_mesa` fails, BEFORE pulling the bundle or launching workers.
   - Ensure `probe_mesa` runs with exact worker env parity (`PROBE_PP_PREFIX="${NUMBA_STUB_DIR}"`, `__EGL_VENDOR_LIBRARY_FILENAMES="${MESA_JSON}"`, `LIBGL_ALWAYS_SOFTWARE=1`, `LP_NUM_THREADS="${LP_NUM_THREADS}"`).

2. **P0-2 — Runtime blank-frame fail-closed guard in `eval_nav_closed_loop.py`:**
   - Inside `evaluate_closed_loop` (every episode reset `step == 0` and every environment step), check rendered RGB (`rgb = obs["rgb"]` / uint8 array):
     - Track `blank_frames_seen` across the run and `blank_streak` within each episode.
     - Fail closed with a clear `RuntimeError` (`Blank RGB frame rendered ...`) immediately if `int(rgb.max()) == 0` on episode reset (`step == 0`, catching broken init or broken in-process scene reload across all 11 MP3D scenes) OR if `blank_streak >= 3` consecutive steps have `int(rgb.max()) == 0`.
   - Record `blank_frames_seen` in `w{i}_meta.json`, top-level `eval_meta.json`, and top-level `summary.json` / single-worker `eval_summary.json` (summing across shards in `merge_worker_outputs`).
   - Also keep `PolicyIPCClient` / single-worker / sharded behavior intact and ensure `FAKE_SIM` in tests continues passing while a blank-frame test triggers the exact `RuntimeError` (both at `step == 0` and after 3 consecutive blank steps, while allowing 1–2 mid-episode dark frames without false-positive crash!).

3. **P1-1 — Renderer provenance everywhere + `--merge-only` mixed-renderer guard (`orchard_eval_nav_launch.sh` & `eval_nav_closed_loop.py`):**
   - Add `--habitat-gpu-mode` CLI flag to `eval_nav_closed_loop.py` (default `os.environ.get("HABITAT_GPU_MODE") or None`) and pass `--habitat-gpu-mode "${HABITAT_GPU_MODE}"` from `orchard_eval_nav_launch.sh`.
   - Record `habitat_gpu_mode`, `libgl_always_software`, `egl_vendor_files`, `habitat_numba`, `lp_num_threads`, and `blank_frames_seen` in `w{i}_meta.json`, top-level `eval_meta.json`, AND top-level `summary.json` / single-worker `eval_summary.json`.
   - Add `"habitat_gpu_mode"`, `"libgl_always_software"`, `"egl_vendor_files"`, `"habitat_numba"` to `MERGE_EQUAL_META_KEYS` so `--merge-only` fails closed if shards used different EGL backends or stub states!

4. **P1-2 — Bound `LP_NUM_THREADS` in `mesa` mode (`orchard_eval_nav_launch.sh`):**
   - When `HABITAT_GPU_MODE=mesa` (or inside `probe_mesa` when probing mesa in `auto` mode), if `LP_NUM_THREADS` is unset/empty, compute a bounded default from `${SLURM_CPUS_PER_TASK:-$(nproc 2>/dev/null || echo 8)}` divided by `${EVAL_WORKERS}`, clamped to `[1, 8]` (so Orchard's 32 CPUs / 4 workers defaults to `LP_NUM_THREADS=8`, preventing 128-thread contention).
   - Pass `LP_NUM_THREADS="${LP_NUM_THREADS}"` to BOTH `probe_mesa` and the `mesa` worker `HAB_ENV_ARGS` (and log it on the launch line).

5. **P1-3 — Resolve relative paths & fail closed on nonexistent `MESA_EGL_VENDOR_JSON` / `MESA_LLVMPIPE_DIR` (`orchard_eval_nav_launch.sh`):**
   - Resolve `MESA_LLVMPIPE_DIR` and `MESA_EGL_VENDOR_JSON` via `abs_path` BEFORE `cd "${WORK_ROOT}"` (when non-empty).
   - If `MESA_EGL_VENDOR_JSON` is explicitly set to a nonexistent file, fail closed (`FATAL: MESA_EGL_VENDOR_JSON=... does not exist`, `exit 4`) instead of silently falling back to host `50_mesa.json`.
   - If `MESA_LLVMPIPE_DIR` is explicitly set to a nonexistent directory (or lacks `lib/libEGL_mesa.so.0`), fail closed (`exit 4`) rather than silently falling back.

6. **P1-4 — `stage_shipped_mesa` GCS error vs NotFound distinction + guarded `extract_zst_tar` (`orchard_eval_nav_launch.sh`):**
   - In `stage_shipped_mesa`, capture `gcloud storage ls "${MESA_LLVMPIPE_TAR}"` output/rc (`set +e; ls_out="$(gcloud storage ls "${MESA_LLVMPIPE_TAR}" 2>&1)"; ls_rc=$?; set -e`):
     - `ls_rc == 0`: run `fetch_verified` AND guard `extract_zst_tar ... || exit 4` so bash `set -e` suspension inside `if ... && probe_mesa` never ignores partial extraction!
     - `ls_rc != 0` AND `ls_out` matches `matched no objects|not found|does not exist|404` (case-insensitive): log that the shipped Mesa tar is absent and fall back to host Mesa.
     - `ls_rc != 0` with ANY OTHER error (auth/network/transient GCS error): print the error to stderr and **fail closed (`exit 4`)**!

## Testing & Verification Requirements
1. Add targeted unit tests in `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/test_nav_eval_orchard.py` covering ALL 6 fixes:
   - Explicit `HABITAT_GPU_MODE=mesa` runs `egl_probe.py` and fails closed when `probe_mesa` fails (never launches workers or downloads bundle).
   - Runtime blank-frame guard fails on `step == 0` blank frame, fails on 3 consecutive mid-episode blank frames, allows 1–2 mid-episode blank frames with `blank_frames_seen` counted accurately.
   - `habitat_gpu_mode`, `libgl_always_software`, `egl_vendor_files`, `habitat_numba`, `lp_num_threads`, and `blank_frames_seen` appear in `summary.json`, `eval_meta.json`, and single-worker `eval_summary.json`; `--merge-only` rejects mixed-renderer shards (e.g., differing `habitat_gpu_mode` or `libgl_always_software` or `habitat_numba`).
   - `LP_NUM_THREADS` defaults cleanly (`<= 8`, bounded by `SLURM_CPUS_PER_TASK / EVAL_WORKERS`) and reaches both probe and workers in `mesa` mode, while respecting explicit `LP_NUM_THREADS`.
   - Relative `MESA_EGL_VENDOR_JSON` / `MESA_LLVMPIPE_DIR` work before `cd "${WORK_ROOT}"`; nonexistent explicit `MESA_EGL_VENDOR_JSON` fails closed (`exit 4`).
   - `stage_shipped_mesa` falls back on GCS 404/"matched no objects" but fails closed (`exit 4`) on transient/auth `gcloud storage ls` error and on `extract_zst_tar` failure inside `auto && probe_mesa`.
2. Run `bash -n /scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/orchard_eval_nav_launch.sh`.
3. Run the FULL test suite (`test_nav_e2e.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`, `test_nav_eval_orchard.py`) on `trinity-2-28` (CPU ONLY, `CUDA_VISIBLE_DEVICES=""`) in BOTH:
   - `p1cpu` (`transformers 5.12.1`)
   - `tf530` (`transformers 5.3.0`)
   Stage tested files under a fresh directory `/scratch/jjyeung/nav_audit6_tests_20261130` on `trinity-2-28` (no deletions!).
4. Verify `nav_e2e_code_v3_fsdp2.tar.zst` repack & GCS upload (ONLY after BOTH `p1cpu` and `tf530` pass 100%):
   - Pack `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/` deterministically (same 27-entry structure as `c0d74bcf`, `--numeric-owner --owner=0 --group=0`, NO `__pycache__` or `.pyc` or backups!) into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_audit6/nav_e2e_code_v3_fsdp2.tar.zst` + `.sha256` (NEVER pipe `2>&1` into `zstd`/`tar`!).
   - Back up live GCS `nav_e2e_code_v3_fsdp2.tar.zst` + `.sha256` to `.prev_audit6` under `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - Upload the new `nav_e2e_code_v3_fsdp2.tar.zst` + `.sha256` single-stream (`-o "GSUtil:parallel_composite_upload_threshold=0"` or single object copy) via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - Re-download to `/tmp/verify_nav_audit6_code/`, run `sha256sum -c`, `zstd -dc | tar -tf -`, and byte-compare ALL extracted files against `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`.
5. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_audit6_mesa_egl.md` with exact file/line summary of all 6 fixes, both dual-env test counts, exact new `sha256` + byte size + entry count of `nav_e2e_code_v3_fsdp2.tar.zst`, and GCS verification proof. Return a concise `<= 15`-line summary.

## Hard Constraints
- **ZERO deletions (`rm`, `rmdir`, `unlink`, `shutil.rmtree`, `git clean`)** anywhere on Trinity or GCS!
- **ZERO Git commands** (orchestrator is sole Git owner).
- **ZERO GPU usage** on `trinity-2-28` (`CUDA_VISIBLE_DEVICES=""` always!) and **ZERO Slurm submissions** on Orchard.
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`** for GCS commands.
