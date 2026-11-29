# Lane: `spatial_v2_v11/fix_eval_qa_and_live_mirror` — Fix `JOB 177264` Eval Bug, BF16 Cold-Load FP32-GDN Preservation, Private-`/tmp` Live-Log Mirror, Stage-3 `forkserver`, and Stage-4a LIBERO Launcher

## Context
Read these two short diagnosis/path reports first:
- `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/diag_eval_qa_177264.md`
- `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/orchard_libero_paths_20261129.md`

## Exact Fixes Required (Sync All Edits to `trinity-2-28.ib`, Run Dual-Env CPU Pytest, Repack & Upload Code Tarballs — ZERO Orchard Job Submissions, ZERO Git, ZERO Deletions!)

### 1. Fix `JOB 177264` Root Cause in `spatial_v2/eval_7bench_qa.py` + `egoexo4d_2ab` Count
- At `spatial_v2/eval_7bench_qa.py:759-761`: `model.verify_fp32_deltanet(...)` returns `(count, sorted_protected_names)` and raises directly on any non-FP32 violation; unpacking `cnt, bad = ...` and raising `if bad:` failed on EVERY valid bundle! Fix to `cnt, _protected = model.verify_fp32_deltanet(expected_count=expected_fp32)` (asserting `cnt == expected_fp32` if `expected_fp32` is known).
- Update `BENCHMARKS["egoexo4d_2ab"]["expected_count"]` from `210` to `205` (matches our verified held-out clean bank `egoexo4d_2ab.jsonl` in GCS).
- Add a real non-mocked test in `spatial_v2/tests/test_stage3_eval.py` that saves a real tiny Stage-3 consolidated bundle (with `AuxSlotReadout`) and runs `load_adapter(..., dtype="bf16")` + one item through `eval_7bench_qa` without mocking `load_adapter`!

### 2. Fix Lossy BF16 Roundtrip on FP32 GatedDeltaNet in `spatial_v2/train_stage2.py`
- In `cold_load_consolidated_bundle()` (`spatial_v2/train_stage2.py:767-785`), when `dtype=torch.bfloat16` is requested, do NOT call `model = model.to(device=device, dtype=dtype)` *after* `load_state_dict(sd)` (that truncates the 72 FP32 GatedDeltaNet tensors and `log_gamma_donor` to BF16 before `enforce_gated_deltanet_fp32()` casts them back to FP32!).
- Instead: cast non-protected parameters/buffers to `dtype` (or cast `model` to `dtype` *before* `enforce_gated_deltanet_fp32()` and `load_state_dict(sd, strict=True)`), load `sd` so every FP32 GDN tensor & `log_gamma_donor` & `rotary inv_freq` keeps its exact bit-for-bit FP32 values, and move to `device` via `model.to(device=device)` (device-only, NO dtype override!).
- Add a unit test in `spatial_v2/tests/test_spatial_v2_v1.py` verifying that loading a bundle with `dtype=torch.bfloat16` preserves bit-exact FP32 values (e.g., `1.0 + 1e-6`, which BF16 would round to `1.0`) on GatedDeltaNet tensors while non-GDN weights are BF16!

### 3. Port Stage-2 `forkserver` + Peak CUDA VRAM Logging to `spatial_v2/train_stage3.py`
- Port Stage-2's `forkserver` DataLoader `multiprocessing_context` (when `num_workers > 0`), `del data_iter` + `gc.collect()` + `_malloc_trim()` on epoch rollover (cuts `child_rss` from `50.6 GiB` down to `~2 GiB`).
- Log `peak_alloc_gib` and `peak_reserved_gib` (`torch.cuda.max_memory_allocated()` / `max_memory_reserved()` when CUDA is active) in each logged step / `run_summary.json`.
- Add/verify Stage-3 unit tests in `spatial_v2/tests/test_stage3_core.py`.

### 4. Fix Slurm Private-`/tmp` Live-Log Mirror & Fail-Log Upload Across ALL 6 Launchers + `spatial_v2/orchard_submit_gcs.sh`
- Root cause proven on `JOB 177244` & `177264`: Orchard uses Slurm `job_container` (private `/tmp` per job), while Slurm opens `--output=/tmp/<name>_%j.out` on host `/tmp`, so `/tmp/<name>_<id>.{out,err}` does NOT exist inside the job's private `/tmp`!
- Fix cleanly in `spatial_v2/orchard_submit_gcs.sh` AND all 6 launchers (`orchard_stage2_launch.sh`, `orchard_stage3_launch.sh`, `orchard_eval_qa_launch.sh`, `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`, `work_nav_e2e_vla/orchard_nav_s2_launch.sh`, `work_nav_e2e_vla/orchard_train_nav_vla.sh`):
  - Capture `ORCH_MAIN_PID=$$` (exported by the submit helper OR set to `$$` in the launcher).
  - In `orch_log_flush()`: read stdout/stderr through `/proc/${ORCH_MAIN_PID}/fd/1` and `/proc/${ORCH_MAIN_PID}/fd/2` (falling back to `${ORCH_LOG_OUT}` / `${ORCH_LOG_ERR}` if readable!) by copying via `cp -L` into a regular staging file `${WORK_ROOT}/_mirror.out` / `_mirror.err` (only if non-empty, using `cat` or `cp -L` so `gcloud storage cp` uploads a regular file cleanly — note: test locally that `cat /proc/${ORCH_MAIN_PID}/fd/1 > "${WORK_ROOT}/_mirror.out"` works when stdout is redirected to a file!).
  - **WAIT — check subtle edge case:** when `orchard_submit_gcs.sh` runs `exec bash "${W}/code/${ORCH_REL}" "$@"`, `$$` stays the SAME PID (`exec` preserves PID!), so `/proc/$$/fd/1` and `/proc/$$/fd/2` remain open and valid across `exec`! Verify with a local fake-`gcloud` test where stdout/stderr are redirected to a file!
- Specifically in `spatial_v2/orchard_eval_qa_launch.sh`:
  - Add `if has_bench egoexo4d_2ab; then MEDIA_TARS+=("egoexo4d_2ab_frames.tar"); fi`.
  - In `orch_log_exit`: on non-zero exit (or always when `${LOG_DIR}` has files), tar `${LOG_DIR}` into `${WORK_ROOT}/shard_logs_${SLURM_JOB_ID:-local}.tar` and upload to `${GCS_LIVE_LOG_URI%/}/job_${SLURM_JOB_ID:-local}_shard_logs.tar` (and `${GCS_OUT_URI%/}/fail_logs/job_${SLURM_JOB_ID:-local}_shard_logs.tar` when `rc != 0`) so shard tracebacks NEVER vanish!
  - Stagger shard launches slightly (`sleep "${SHARD_STAGGER_S:-15}"` between GPU 0..3 spawns when `NUM_SHARDS > 1`) and allow optional `EVAL_EXTRA_ARGS` passthrough (e.g., `--allow-count-mismatch`).

### 5. Harden `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh` & `orchard_submit_gcs.sh` (`vla_libero_s2`) Ahead of Stage-4a Smoke
- In `spatial_v2/orchard_submit_gcs.sh` (`vla_libero_s2)`): set `EXTRA_TAR_DEFAULT="${S3_TAR}"` so `spatial_v2/` is always unpacked alongside `work_vla_libero_s2/`!
- In `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`:
  - Default `E_SV="${E_SV:-/project/community/jjyeung/45e92888780e/envs/e_sv}"`, `PYTHON_BIN="${PYTHON_BIN:-${E_SV}/bin/python}"`, `E_LB="${E_LB:-/project/community/jjyeung/45e92888780e/envs/e_lb}"`.
  - Stage `da3_src.tar.zst` + `da3_deps.tar.zst` from `GCS_DATA_BASE` (`gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1`) onto `${STAGE_ROOT}` when `DA3_SRC_DIR` / `DA3_DEPS_DIR` are unset, export `PYTHONPATH="${CODE_ROOT}:${SCRIPT_DIR}:${DA3_SRC_DIR}:${DA3_DEPS_DIR}:${PYTHONPATH:-}"`, and run a fast import preflight (`torch, transformers, addict, depth_anything_3, spatial_v2.stage2_model, work_vla_libero_s2.geo_to_base`) BEFORE downloading the 43 GB bundle!
  - Support Orchard read-only LIBERO paths when `GCS_LIBERO_TAR` is unset and `ORCHARD_LIBERO_ROOT` (default `/project/community/jjyeung/45e92888780e`) exists: rebuild `${SUBSET}` into `${LIBERO_DATA_DIR}` on node-local `/tmp` via `${ORCHARD_LIBERO_ROOT}/kit/build_subset.py` (or pass `--subset-json ${ORCHARD_LIBERO_ROOT}/kit/subsets/${SUBSET}.json` against `${ORCHARD_LIBERO_ROOT}/data/lerobot/libero_spatial_no_noops_1.0.0_lerobot` — check `train_spatial_v2_libero.py` to see which exact format it reads!).
  - Remove `|| true` from the GCS bundle upload (step 7) so bundle export upload fails closed (keep `SKIP_GCS_UPLOAD=1` opt-out for local tests).
  - Do NOT touch `work_nav_e2e_vla/*.py` (another lane is auditing `nav_policy.py`/`train_nav_vla.py`).

### 6. Verify, Sync to `trinity-2-28.ib`, and Repack/Upload GCS Code Tarballs
- Run `bash -n` on all 7 `.sh` files + test the `/proc/${ORCH_MAIN_PID}/fd/{1,2}` live-log mirror locally with a fake `gcloud` and redirected stdout/stderr file!
- Sync all updated `.py` and `.sh` files to `trinity-2-28.ib:/scratch/jjyeung/orch_home_distill/` (over `.ib`, verify `md5sum` match!).
- Run CPU pytest on `trinity-2-28.ib` under BOTH `p1cpu` (`5.12.1`) AND `tf530` (`5.3.0`) for:
  `spatial_v2/tests/test_spatial_v2_v1.py`, `test_stage3_core.py`, `test_stage3_eval.py`, `work_vla_libero_s2/test_vla_libero_s2.py` (and `test_nav_qwen35_fsdp2.py` for regression check).
- Repack & upload updated tarballs + `.sha256` to GCS (using `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, keeping previous local copies as `*.prev_m2`):
  - `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst`
  - `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst`
  - `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst`
  - `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst`
- Write receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_eval_qa_and_live_mirror.md` and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT submit any Slurm/Orchard job.**
- **DO NOT touch `work_nav_e2e_vla/*.py` or `trinity-2-28` GPUs (`CUDA_VISIBLE_DEVICES=""` CPU only!).**
- **ZERO file deletions (`rm`, `rmdir`, `unlink`, etc.), ZERO Git commands.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
