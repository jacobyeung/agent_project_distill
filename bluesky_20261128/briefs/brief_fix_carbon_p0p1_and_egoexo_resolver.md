# Lane: `spatial_v2_v11/fix_carbon_p0p1_and_egoexo_resolver` — Remediate Remaining Carbon Audit P0/P1 Findings + `egoexo4d_2ab` Media Resolver

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_hostram_and_zp_carbon.md` and `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/orchard_libero_paths_20261129.md`.
**IMPORTANT ORDERING:** Another lane (`orchard_eval_qa_smoke_r2`) is submitting from `spatial_v2/orchard_submit_gcs.sh` and pulling `spatial_v2_code_s3_v11.tar.zst` right now (first 60 s). Edit the Python files and `work_nav_*`/`work_vla_*` scripts **FIRST**, edit `spatial_v2/orchard_*.sh` **AFTER** (at least 2 min in), and upload repacked GCS code tarballs **LAST** after all dual-env CPU tests pass!

## Exact Fixes Required (Sync All Edits to `trinity-2-28.ib`, Run Dual-Env CPU Pytest, Repack & Upload Code Tarballs — ZERO Orchard Jobs, ZERO Git, ZERO Deletions!)

### 1. `egoexo4d_2ab` `media.frames` Resolver (`spatial_v2/stage3_data.py` + `tests/test_stage3_eval.py`)
- Inspect `/scratch/jjyeung/stage3_eval_assets/egoexo4d_2ab.jsonl` (first 3 lines) to see the exact `media` dict schema (`frames`, `frames_dir`, `frame_name_fmt`, etc.).
- Add clean support in `spatial_v2/stage3_data.py::resolve_eval_media` (and `build_zero_tool_eval_inputs` if needed) so `egoexo4d_2ab` items resolve all `media["frames"]` relative paths against `media_root` (matching the layout inside `egoexo4d_2ab_frames.tar`, which unpacks `frames/<take>/<cam>/f<idx:06d>.jpg`).
- Add a unit test in `spatial_v2/tests/test_stage3_eval.py` verifying `resolve_eval_media` resolves `egoexo4d_2ab` items cleanly (and run a quick verification against all 205 items of `/scratch/jjyeung/stage3_eval_assets/egoexo4d_2ab.jsonl` using the tar listing or synthetic paths!).

### 2. Carbon P1-7 & P1-8: `work_nav_e2e_vla/nav_policy.py`
- **P1-7 (`nav_policy.py:519-535`):** Fix `Qwen35NavPolicy.from_backbone(backbone_type="spatial_v2")` to import `cold_load_consolidated_bundle` (with `dtype=`) instead of nonexistent `load_consolidated_spatial_v2`, and resolve tokenizer from `tok_dir / "tokenizer"` (with fallback to `tok_dir`).
- **P1-8 (`nav_policy.py:568-622`):** Extend `_snapshot_fp32_protected()` / restore across `Qwen35NavPolicy.to()` and `.bfloat16()` so registered FP32 rotary buffers (`rotary_emb.inv_freq`, `rotary_pos_emb.inv_freq`) are also preserved in FP32 (matching `stage2_model.py`).
- Add regression tests in `work_nav_e2e_vla/test_nav_qwen35_fsdp2.py` (or `test_nav_s2_bridge.py`) verifying rotary `inv_freq` stays FP32 across `.bfloat16()` / `.to(dtype=torch.bfloat16)`.

### 3. Carbon P1-1: `spatial_v2/train_stage2.py::save_stage2_checkpoint` (`821-896`)
- On rank 0 after writing/uploading `payload`, explicitly `del full_sd, payload; gc.collect(); _malloc_trim()`.
- Add a symmetric `dist.barrier()` (when `is_dist`) AFTER rank 0 finishes saving/uploading so ranks `1..3` do not race ahead into the next FSDP2 collective and trip NCCL timeout when `SAVE_EVERY > 0` or `SKIP_FINAL_SAVE=0`.

### 4. Carbon P0-1, P1-3, P1-6: `work_nav_e2e_vla/orchard_nav_s2_launch.sh` & `orchard_train_nav_vla.sh`
- **P0-1:** Stage `da3_src.tar.zst` and `da3_deps.tar.zst` from `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/` onto `PYTHONPATH` AND verify `import addict, depth_anything_3.cfg` in upfront preflight in `orchard_nav_s2_launch.sh` AND in `orchard_train_nav_vla.sh` when `ARM=V2` (or `SPATIAL_V2_BUNDLE` is set).
- **P1-3:** Respect exported `ARM`, `STEPS`, `SEED` env vars when positional CLI arguments are omitted:
  - `orchard_train_nav_vla.sh`: `ARM="${1:-${ARM:-N0}}"`, `STEPS="${2:-${STEPS:-2500}}"`, `SEED="${3:-${SEED:-17}}"`.
  - `orchard_nav_s2_launch.sh`: `STEPS="${1:-${STEPS:-2500}}"`, `SEED="${2:-${SEED:-17}}"` (and fix its header comment so it matches!).
- **P1-6:** Export `PYTHONDONTWRITEBYTECODE=1` in `orchard_nav_s2_launch.sh`, require `${OUT_DIR}/TRAIN_COMPLETE` (fail closed if missing!), and add fail-closed `gcloud storage ls` post-upload verification.

### 5. Carbon P0-3 & P1-6: `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`
- **P0-3 (CRITICAL):** NEVER leave `LIBERO_CONFIG_PATH` defaulting to `~/.libero` (`/home`)!
  - Copy read-only `${ORCHARD_LIBERO_ROOT}/cfg/libero/config.yaml` into `${WORK_ROOT}/libero_cfg_master/config.yaml` and `${ORCHARD_LIBERO_ROOT}/cfg/plus/config.yaml` into `${WORK_ROOT}/libero_cfg_plus/config.yaml` (or generate cell-specific YAML under `${WORK_ROOT}` pointing at `${CELL_ROOT}` when those files don't exist locally).
  - Export `LIBERO_CONFIG_PATH="${WORK_ROOT}/libero_cfg_plus"` for `plus_camera:*` cells and `LIBERO_CONFIG_PATH="${WORK_ROOT}/libero_cfg_master"` for ordinary `libero_spatial` cells!
  - Also default `EVAL_PYTHON_BIN` to `${E_LB}/bin/python` when `[ -x "${E_LB}/bin/python" ]` (falling back to `${PYTHON_BIN}`), since `e_lb` is Orchard's MuJoCo LIBERO eval environment!
- **P1-6:** Export `PYTHONDONTWRITEBYTECODE=1`.

### 6. Carbon P1-4 & P1-5: `spatial_v2/orchard_submit_gcs.sh`, `orchard_stage3_launch.sh`, `orchard_eval_qa_launch.sh` (Edit AFTER step 1–5!)
- **P1-4:** In `spatial_v2/orchard_submit_gcs.sh`, after `fetch_extract` verifies SHA-256 and unpacks `${GCS_CODE_TAR}` into `${W}/code`, `export CODE_ROOT="${W}/code"` (when `spatial_v2/` exists there, or detected parent dir) so `orchard_{stage2,stage3,eval_qa}_launch.sh` reuse the SHA-256-verified extracted code instead of re-downloading unverified!
- **P1-5:** In `orchard_stage3_launch.sh` and `orchard_eval_qa_launch.sh`, move the `CLOUDSDK_CONFIG` + `orch_log_exit` `EXIT` trap setup ABOVE the early fail-closed argument/SHA guards so ANY upfront `FATAL:` error still flushes to `GCS_LIVE_LOG_URI`!

### 7. Verify, Sync to `trinity-2-28.ib`, and Repack/Upload GCS Code Tarballs
- Run `bash -n` on all 7 `.sh` scripts.
- Sync all edited `.py` and `.sh` files to `trinity-2-28.ib:/scratch/jjyeung/orch_home_distill/` (verify `md5sum`).
- Run CPU pytest (`CUDA_VISIBLE_DEVICES=""`) on `trinity-2-28.ib` under BOTH `p1cpu` (`5.12.1`) AND `tf530` (`5.3.0`) covering:
  `spatial_v2/tests/test_spatial_v2_v1.py`, `test_stage3_core.py`, `test_stage3_eval.py`, `work_vla_libero_s2/test_vla_libero_s2.py`, `work_nav_e2e_vla/test_nav_qwen35_fsdp2.py`, `test_nav_s2_bridge.py`, `test_nav_e2e.py`.
- Repack & upload all 4 code tarballs + `.sha256` to GCS (keep old local copies as `*.prev_m3`, verify remote byte counts + SHA-256 via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
- Write receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_carbon_p0p1_and_egoexo.md` and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT submit any Slurm/Orchard job.**
- **DO NOT touch GPUs on `trinity-2-28` (`CUDA_VISIBLE_DEVICES=""` CPU only!).**
- **ZERO file deletions (`rm`, `rmdir`, `unlink`, etc.), ZERO Git commands.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
