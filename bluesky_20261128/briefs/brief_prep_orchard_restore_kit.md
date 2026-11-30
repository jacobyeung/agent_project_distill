# Lane: `spatial_v2_v11/prep_orchard_restore_kit` — Draft Self-Contained Orchard Env & Asset Rebuild Recipe (Trinity-Only, ZERO Orchard Touches)

## Context
Orchard `/project/community/jjyeung/` is currently paused pending user guidance (`SAVED_USER_QUESTIONS.md#L341`). Our read-only inventory (`/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/orchard_recovery_inventory.md`) confirmed that all code tars, Stage-2/R2R-CE datasets, DA3 weights, Habitat/Mesa eval tars, and completed `N0`/`N1`/`B0`/`B1` VLA checkpoints survived on GCS, while Orchard's `e_sv` / `e_lb` venvs, `Qwen3.5-9B` HF cache, and Stage-4a LIBERO `kit/` + datasets need rebuilding once the user gives the green light.

## Your Job (Read-Only Analysis + Draft Rebuild Scripts ONLY — ZERO Orchard SSH, ZERO Uploads/Downloads)
1. Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_eval_env_probe/probe_out.txt` (lines 1–450), `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_vla_eval_env_and_nav_meta.md`, `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_vla_libero_s2_smoke.md`, `/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/eval_spatial_v2_libero.py`, and `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`.
2. Extract and verify EVERY exact version, HF repo+commit revision, GitHub URL+commit, and env-var from those logs into clean, standalone, idempotent draft files under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/orchard_restore_draft/`:
   - `e_sv_requirements.txt`: exact pinned package list for `e_sv` (Python 3.10, `torch==2.6.0+cu124`, `transformers==5.3.0`, `safetensors`, `timm`, `peft`, `av`, `numpy`, `einops`, `omegaconf`, `deepspeed`, `accelerate`, `huggingface_hub`, `scipy`, `pillow`, `decord`/`pyav`, `flash-linear-attention`, `causal-conv1d` / whatever our Stage-2/3/QA/LIBERO/Nav launchers import!). Cross-check against EVERY `import` in `spatial_v2/`, `work_vla_libero_s2/`, and `work_nav_e2e_vla/` so ZERO runtime `ModuleNotFoundError` can slip through!
   - `e_lb_requirements.txt`: exact pinned package list for `e_lb` (Python 3.10, `torch==2.6.0+cpu`, `mujoco==3.2.3`, `robosuite==1.4.0`, `bddl`, `numpy==1.24.4`, `scipy==1.15.3`, `h5py`, `imageio`, `opencv-python`, `websockets`, `msgpack`, `easydict`, `cloudpickle`, `gym`, `hydra-core`, `termcolor`, etc.).
   - `rebuild_orchard_envs.sh`: clean, parameterized (`ORCH_ROOT=...`, `bash -n` verified) script that can run on an Orchard compute node to:
     (a) build `e_sv` and `e_lb` + verify EVERY import + save `e_sv.freeze.txt` / `e_lb.freeze.txt`,
     (b) download `Qwen/Qwen3.5-9B@c202236235762e1c871ad0ccb60c8ee5ba337b9a` directly from HF,
     (c) download `LIBERO-master`, `LIBERO-plus-main`, and `IPEC-COMMUNITY/libero_spatial_no_noops_1.0.0_lerobot` + regenerate `plus_camera_ids.json` (matching the exact sha256 recorded in `receipt_orchard_eval_vla_libero_s2_smoke.md` if logged!) and `d5_s0.json`,
     (d) optionally pack `e_sv.tar.zst`, `e_lb.tar.zst`, `qwen35_9b.tar.zst`, and `libero_kit_data.tar.zst` straight to `gs://cmu-gpucloud-jjyeung/orchard_runtime/` (Option B self-contained mode!).
3. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_prep_orchard_restore_kit.md` summarizing exact pinned versions, every verified import, whether `plus_camera_ids.json` sha256 / `d5_s0.json` episode IDs are recoverable byte-for-byte, and `bash -n` PASS.

## Hard Constraints
- **DO NOT SSH to Orchard, DO NOT upload/download anything, DO NOT scan `/home` or `/data*`.**
- **ZERO edits to repo code, ZERO deletions, ZERO Git, ZERO GPU usage.**
- Return a concise `<= 15`-line summary when done.
