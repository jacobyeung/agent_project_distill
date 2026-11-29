# Brief: Audit & Fix Stage-4a LIBERO MuJoCo Eval Env (`e_lb` vs `e_sv`) + Add `EVAL_ONLY_BUNDLE_GCS` + Polish Stage-4b Nav Metadata

## Context
All 5 Spatial-V2 v1.1 pipeline stages have passed Orchard 4x H100 training smokes, including Stage-4a LIBERO training (`JOB 177320`, `s4_vla2_smoke20_r5` bundle already exported at `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r5/vla_consolidated_bundle/`) and Stage-4b Nav (`JOB 177306`).
HOWEVER, Stage-4a LIBERO **closed-loop MuJoCo evaluation** (`work_vla_libero_s2/eval_spatial_v2_libero.py`) has NOT yet run on real Orchard MuJoCo! Inspection of `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh` and `eval_spatial_v2_libero.py` reveals two red flags we MUST verify and fix BEFORE running a 24-hour 10k-step Stage-4a training job:
1. `orchard_vla_libero_s2_launch.sh` invokes `eval_spatial_v2_libero.py` under `EVAL_PYTHON_BIN="${E_LB}/bin/python"`, while `eval_spatial_v2_libero.py` imports BOTH `spatial_v2` / `torch 2.6` / `transformers 5.3` / `da3` AND `libero` / `mujoco` / `robosuite` in a single Python process!
2. `eval_spatial_v2_libero.py:62` hardcodes `DEFAULT_PLUS_CAMERA_IDS = Path("/scratch/jjyeung/preserved_20261128/b15_vla/work/orchard_kit/kit/plus_camera_ids.json")` (a Trinity path), and `orchard_vla_libero_s2_launch.sh` may not pass `--plus-camera-ids` from `${ORCHARD_LIBERO_ROOT}/kit/plus_camera_ids.json`.
3. `orchard_vla_libero_s2_launch.sh` currently has no `EVAL_ONLY_BUNDLE_GCS` mode to run a 3-minute MuJoCo closed-loop smoke directly on `s4_vla2_smoke20_r5` without retraining.

Additionally, `JOB 177306` (`receipt_orchard_nav_s2_smoke10.md`) flagged 3 minor Stage-4b metadata items in `work_nav_e2e_vla/` to polish ahead of the full 2,500-step nav run.

## Constraints (STRICT)
- **NO file deletions** (`rm`, `rmdir`, `unlink`, `os.remove`, `shutil.rmtree`, `git clean`, etc. are strictly banned).
- **NO Git commands** (orchestrator is the sole Git owner).
- **NO Slurm job submissions, NO GPU usage, ZERO writes to Orchard `/project` or Orchard `/home`.**
- You MAY run ONE batched read-only `ssh orchard 'bash -s'` probe (using existing ControlMaster / SSH config) to inspect read-only imports/versions in `/project/community/jjyeung/45e92888780e/envs/{e_lb,e_sv}/bin/python` and inspect `/project/community/jjyeung/45e92888780e/kit/vl_eval.py` and `/project/community/jjyeung/45e92888780e/kit/plus_camera_ids.json`. If SSH fails or hangs, stop immediately and report (never retry loops).
- All GCS commands MUST use `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
- NEVER pipe `2>&1` into `zstd` or `tar` when building code tarballs. Always verify every tarball with `zstd -dc <tar> | tar -tf -` AND re-download `sha256sum -c`.

## Exact Requirements

### Part 1: Orchard `e_lb` vs `e_sv` LIBERO Eval Probe & Fix (`/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/`)
1. **Read-only Orchard probe:**
   - Check in ONE batched `ssh orchard` command:
     - Versions & importability in `e_lb` (`$P/envs/e_lb/bin/python`) vs `e_sv` (`$P/envs/e_sv/bin/python`) for: `sys.version`, `torch`, `transformers`, `timm`, `einops`, `av`, `safetensors`, `peft`, `mujoco`, `robosuite`, `bddl`, `imageio`, `cv2`, `h5py`, `scipy`, `PIL`.
     - Check `$P/kit/` file list (`ls -la $P/kit`) and inspect how `$P/kit/vl_eval.py` (or the launcher in `$P/kit/`) ran `Qwen3.5-9B` + `LIBERO` (`e_lb` + `e_sv` server/client vs single env).
     - Check if `$P/kit/plus_camera_ids.json` exists and its format.
2. **Fix the env architecture if `e_lb` cannot load `Spatial-V2` (or `e_sv` cannot run MuJoCo):**
   - **Case A (Separate envs — `e_lb` has MuJoCo/LIBERO, `e_sv` has torch 2.6 + transformers 5.3 + DA3):**
     - Implement a clean, 100% single-checkpoint local policy worker subprocess (`work_vla_libero_s2/libero_policy_worker.py`, mirroring `work_nav_e2e_vla/nav_policy_worker.py`!) invoked via `--policy-python "${E_SV}/bin/python"` from `eval_spatial_v2_libero.py` (which runs in `e_lb` to drive MuJoCo!).
     - The `e_sv` worker loads `LiberoSpatialV2PolicyModel` ONCE (with strict FP32 GDN + `LearnedGeoToBaseSE3Aligner` + `CanonicalContactHead`, `K=None`, `world_to_base_T=None`, `base_transform_valid=None`, `allow_full_prompt_slots=True`, zero external tools), receives per-replan `(agentview_rgb, wrist_rgb, proprio_8d, vel_3d, instruction_text)` via newline-delimited JSON / length-prefixed binary over stdin/stdout (or unix socket in `${TMPDIR}`), runs `forward_unified(...)`, and returns the predicted action chunk + latency/telemetry (`single_checkpoint_verified`, `da3_metric_exported=False`, etc.)!
     - Keep direct in-process mode (`--policy-python` omitted) working identically for unit tests and single-env setups!
     - Wire `--policy-python "${PYTHON_BIN}"` (`e_sv`) into `orchard_vla_libero_s2_launch.sh` when `EVAL_PYTHON_BIN != PYTHON_BIN` (making sure `PYTHONPATH` for the `e_sv` worker includes `spatial_v2`, `work_vla_libero_s2`, `da3_src`, and `da3_deps` while `e_lb` has `LIBERO_MASTER_ROOT`/`LIBERO_PLUS_ROOT`!).
   - **Case B (One env can import EVERYTHING — both `torch 2.6/transformers 5.3/da3` AND `mujoco/robosuite/bddl/libero`):**
     - Point `EVAL_PYTHON_BIN` directly to that env and verify every required import!
3. **Fix hardcoded paths & add `EVAL_ONLY_BUNDLE_GCS` + fast smoke overrides:**
   - Ensure `eval_spatial_v2_libero.py` accepts `--plus-camera-ids` and `orchard_vla_libero_s2_launch.sh` passes `--plus-camera-ids "${ORCHARD_LIBERO_ROOT}/kit/plus_camera_ids.json"` whenever that file exists (fail closed if `plus_camera:*` is requested and the JSON file does not exist!).
   - Fix `ROOT = Path("/scratch/jjyeung/orch_home_distill")` fallback in `eval_spatial_v2_libero.py` so it uses `Path(__file__).resolve().parent.parent` first (portable on Orchard `/tmp`).
   - Add `EVAL_ONLY_BUNDLE_GCS` to `orchard_vla_libero_s2_launch.sh`:
     - When `EVAL_ONLY_BUNDLE_GCS` is non-empty, skip Stage-3 bundle download, dataset/subset staging, and Stage-4 training; instead download `EVAL_ONLY_BUNDLE_GCS` into `${EXPORT_BUNDLE_DIR}` (verifying `config.json` and weight files exist), force `RUN_EVAL=1`, and execute Section 8 closed-loop evaluation + GCS upload of `${EVAL_DIR}`!
     - Also support optional `EVAL_MAX_TASKS` / `EVAL_MAX_EPISODES_PER_TASK` (or `EVAL_CELLS="libero_spatial:1,plus_camera:libero_spatial"` + `--max-episodes` / `--max-tasks`) so a 3-minute MuJoCo closed-loop smoke can test 1 task x 1 episode of BOTH `LIBERO-master` AND `LIBERO-plus-main` (`plus_camera`) cleanly without altering full-eval defaults (`libero_spatial:50,plus_camera:libero_spatial` = 500 + 376 eps)!
   - Also verify `eval_spatial_v2_libero.py` + `orchard_vla_libero_s2_launch.sh` have zero writes to `/home` or `/project` (including `MUJOCO_GL=egl` / `PYOPENGL_PLATFORM=egl` / `MESA_SHADER_CACHE_DIR="${CACHE_ROOT}/mesa"` / `HOME="${WORK_ROOT}/fake_home"` if robosuite/libero writes under `$HOME/.libero` or `~/.cache`!). Check `$P/kit/vl_eval.py` for exact MuJoCo EGL env vars used on Orchard!

### Part 2: Polish Stage-4b Nav Metadata (`/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`)
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_s2_smoke10.md` first to see the exact 3 minor notes from `JOB 177306`, then fix cleanly:
1. `orchard_nav_s2_launch.sh`: align `FREEZE_QWEN_VISION` default with Stage-3 (`FREEZE_QWEN_VISION="${FREEZE_QWEN_VISION:-1}"`) so the startup banner matches the frozen Qwen base ViT behavior (`freeze_qwen_vision=true`), and document clearly that LoRA + projector + nav head remain trainable.
2. `spatial_v2_nav_bridge.py`: ensure exported nav bundle `config.json` explicitly writes `"da3_metric_exported": False` and accurately distinguishes `"compute_dtype"` vs `"weight_storage_dtype"` (`"float32"` when full FP32 weights are saved, vs `"bfloat16"` compute dtype) in the cold-reload receipt without breaking existing keys/tests.

### Part 3: Tests, Tarball Repack & Receipt
1. Run `bash -n` on modified launchers and run full unit tests (`work_vla_libero_s2/test_vla_libero_s2.py`, `work_nav_e2e_vla/test_nav_s2_bridge.py`, `work_nav_e2e_vla/test_nav_qwen35_fsdp2.py`) in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0) on `trinity-2-28` (CPU-only, zero GPU usage) — including a new unit test exercising the `libero_policy_worker.py` subprocess roundtrip (if Case A) and `EVAL_ONLY_BUNDLE_GCS` dry-run/syntax verification!
2. Rebuild and verify (no LIBERO or Nav jobs are currently running on Orchard, so GCS upload is safe!):
   - `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/vla_libero_s2_code_v1.tar.zst` (+ `.sha256`, preserving previous as `.prev_evalenv`)
   - `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/nav_e2e_code_v3_fsdp2.tar.zst` (+ `.sha256`, preserving previous as `.prev_meta`)
   Verify BOTH with `zstd -dc | tar -tf -` AND re-download `sha256sum -c`.
3. Write a concise receipt to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_vla_eval_env_and_nav_meta.md` summarizing the Orchard `e_lb`/`e_sv` findings, architecture fix, tests, exact tarball sha256s, and the exact command to run a 3-min MuJoCo closed-loop smoke on `s4_vla2_smoke20_r5`.
