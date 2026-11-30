# Lane: `spatial_v2_v11/patch_orchard_restore_kit` — Patch All P0/P1/P2 Audit Findings in `orchard_restore_draft` (Trinity-Only, ZERO Orchard Touches)

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_orchard_restore_draft.md`.
Patch ALL actionable findings (`P0-1`, `P0-2`, `P1-3`, `P1-4`, `P1-5`, `P1-6`, `P1-9`, `P2-10`, `P2-11`, `P2-12`, `P2-13`, `P2-14`, `P2-15`, `P2-16`) cleanly in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/orchard_restore_draft/` (`rebuild_orchard_envs.sh`, `e_sv_requirements.txt`, `e_lb_requirements.txt`, plus copying `logs/vla_libero_eval_smoke_ms2/shim_sitecustomize.txt` into `kit_shims/sitecustomize.py`), verify `bash -n` and Python syntax compilation on all embedded blocks, and write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_patch_orchard_restore_kit.md`.

## Exact Patches Required
1. **`P0-1` (Qwen path):** Default `PROJECT_ROOT="${PROJECT_ROOT:-/project/community/jjyeung}"`, `ORCH_ROOT="${ORCH_ROOT:-${PROJECT_ROOT}/45e92888780e}"`, `QWEN_HUB="${QWEN_HUB:-${PROJECT_ROOT}/cache/hf/hub}"`. Download `Qwen/Qwen3.5-9B@c202236235762e1c871ad0ccb60c8ee5ba337b9a` into `${QWEN_HUB}` (NOT `${ORCH_ROOT}/cache/hf/hub`!), assert exact snapshot path `${QWEN_HUB}/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a` exists AND contains `config.json`, `tokenizer.json`, and `model.safetensors.index.json`! Update header comment and `pack` root to match.
2. **`P0-2` + `P1-9` (`gcloud` check phase):** Add an explicit `gcloud_check` phase (and include it in `verify`) that:
   - Checks `command -v gcloud && gcloud --version` (or configurable `GCLOUD_BIN`),
   - Checks `${PROJECT_ROOT}/gcloud` exists and has active credentials (if missing, prints exact operator instructions to stage credentials from Trinity `/scratch/jjyeung/gcloud_cfg_orchard` or run `gcloud auth login` once user approves — NEVER hardcodes secrets!),
   - Copies `${PROJECT_ROOT}/gcloud` to a job-private `/tmp/orch_restore_gcloud_$$` directory and runs `CLOUDSDK_CONFIG=/tmp/orch_restore_gcloud_$$ gcloud storage ls gs://cmu-gpucloud-jjyeung/` (never mutating `${PROJECT_ROOT}/gcloud` in place!).
3. **`P1-3` (OSMesa LIBERO parity + live 1-frame render in `verify`):**
   - Add an `osmesa` phase (runnable on compute node, pulling conda-forge `mesalib` + `libosmesa` / `llvm-libs` / `zlib` / `expat` wheels/tarballs or checking existing system `libOSMesa.so` into `${ORCH_ROOT}/osmesa/lib` and writing `osmesa` to `${ORCH_ROOT}/st/gl`, with an explicit `LIBERO_GL_MODE=osmesa|egl` knob that defaults to `osmesa` and FAILS LOUDLY if `osmesa` is requested and cannot render 1 real `LIBERO-Spatial` `OffScreenRenderEnv` frame — NEVER silently switching to EGL!).
   - In `verify`, actually instantiate `OffScreenRenderEnv` for task 0 of `libero_spatial` (with `TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1`), step/render 1 frame (`256x256` non-blank RGB, `mean > 1.0`), and verify init states load cleanly!
4. **`P1-4` (Atomic `plus_camera_ids.json`):** Write regenerated JSON to `${tmp_out}` first, assert exact suite counts (`376/396/408/419`) + schema (`obj["ids"][suite]`), and ONLY THEN `os.replace(tmp_out, final_out)`.
5. **`P1-5` + `P2-13` (Safe, idempotent `pack` phase):**
   - Default `PACK_DIR="${PACK_DIR:-/tmp/orch_restore_pack_${SLURM_JOB_ID:-$$}}"` (NEVER `/project`!).
   - Export `CLOUDSDK_CONFIG` from a `/tmp` copy of `${PROJECT_ROOT}/gcloud`.
   - Use `zstd -f` (or fresh `*.tmp` -> `mv`) so rerunning `pack` is idempotent, and pass `--no-clobber` to `gcloud storage cp` (and pack Qwen from `${PROJECT_ROOT}` so `cache/hf/hub/...` extracts cleanly).
6. **`P1-6` (`ORCH_ROOT` guard):** Default `ORCH_ROOT="/project/community/jjyeung/45e92888780e"`, abort if overridden unless `ALLOW_OTHER_ROOT=1`.
7. **`P2-10` (Pin Python `3.10.22`):** Pass `UV_PYTHON_PREFERENCE=only-managed` and pin `3.10.22` (with clear fallback comment if uv release ships a newer 3.10.x).
8. **`P2-11` (`deepspeed` optional/pinned):** Move `deepspeed==0.16.9` out of `e_sv_requirements.txt` into an optional non-fatal `INSTALL_DEEPSPEED=0|1` step in `rebuild_orchard_envs.sh` (default `0`, since all Spatial-V2 / LIBERO-S2 / Nav-VLA training uses FSDP2, not DeepSpeed!) and make `import deepspeed` optional in `verify`.
9. **`P2-12` (`uv` bootstrap fallback):** Keep `python3 -m pip install --target ... uv==0.13.3` and add static `uv` release tarball (`astral-sh/uv` x86_64-unknown-linux-gnu) fallback if `pip` is unavailable.
10. **`P2-14` + `P2-15` (Compute-node `verify` + full checks):** Mark `verify` as requiring a GPU compute node (or support `VERIFY_CPU_ONLY=1` skipping CUDA/EGL), and verify `tokenizer.json`, `model.safetensors.index.json`, LIBERO init states (`TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1`), `d5_s0.json`, `plus_camera_ids.json`, 1-frame LIBERO render, and `gcloud` access.
11. **`P2-16` (Restore `kit/shims/sitecustomize.py`):** Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_eval_smoke_ms2/shim_sitecustomize.txt`, copy cleanly to `stage/orchard_restore_draft/kit_shims/sitecustomize.py`, and install it to `${ORCH_ROOT}/kit/shims/sitecustomize.py` in `kit_pins`.
12. Note clearly in header comments that `extract_4d_teachers` (not part of the 7 GCS-wrapped jobs) and `m544` (`okh7/i_bb09a77d/m.tar`, Orchard-only) are outside this restore kit.

## Verification
- Run `bash -n rebuild_orchard_envs.sh`.
- Run `python3 -m py_compile` on every embedded Python block.
- Confirm ZERO deletion tokens (`rm`, `rmdir`, `unlink`, `shutil.rmtree`, `Path.unlink`, `os.remove`) appear anywhere in `rebuild_orchard_envs.sh`!
- Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_patch_orchard_restore_kit.md` and return a concise `<= 15`-line summary.

## Hard Constraints
- **DO NOT SSH to Orchard, DO NOT upload/download anything, DO NOT edit `/scratch/jjyeung/repo_distill_push/`.**
- **ZERO deletions, ZERO Git, ZERO GPU.**
