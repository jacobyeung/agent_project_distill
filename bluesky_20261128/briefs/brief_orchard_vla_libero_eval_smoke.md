# Lane: `spatial_v2_v11/orchard_vla_libero_eval_smoke` — Stage-4a LIBERO MuJoCo Closed-Loop Eval Smoke (`e_lb` Client + `e_sv` Policy Worker) on `s4_vla2_smoke20_r5`

## Context
Our build-ahead audit (`receipt_vla_eval_env_and_nav_meta.md`) confirmed that Orchard's `e_lb` env (`mujoco 3.2.3`, `robosuite 1.4.0`, `bddl`, `torch 2.6.0+cpu`) has NO `transformers`/`safetensors`/`timm`/`peft`, while `e_sv` (`torch 2.6.0+cu124`, `transformers 5.3.0`) has NO `mujoco`/`robosuite`/`bddl`.
We implemented `work_vla_libero_s2/libero_policy_worker.py` (`e_sv` GPU policy worker), `RemoteSpatialV2LiberoPolicy` in `eval_spatial_v2_libero.py` (`e_lb` MuJoCo client), and `EVAL_ONLY_BUNDLE_GCS` in `orchard_vla_libero_s2_launch.sh` (`39/39` dual-env PASS; canonical `vla_libero_s2_code_v1.tar.zst` sha256 `156de8ad...` verified on GCS).
This smoke hardware-verifies real Orchard MuJoCo EGL + `e_lb`/`e_sv` IPC + BOTH `LIBERO-master` (1 task x 1 ep) AND `LIBERO-plus-main` (`plus_camera`, 1 task x 1 ep) + multi-cell `eval_summary.json` merge on the already-exported `s4_vla2_smoke20_r5` bundle (`~15–25 min` wall time including 43 GB bundle pull + 2 worker cold loads + ~3 min MuJoCo rollouts) BEFORE we ever run a 24-hour 10k-step Stage-4a training job!

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, verify `GCS_CODE_TAR` is `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst` (`sha256 2f1098cc...`) and `GCS_EXTRA_CODE_TAR` is `spatial_v2_code_s3_v11.tar.zst`, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export EVAL_ONLY_BUNDLE_GCS=gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r5/vla_consolidated_bundle \
       EVAL_CELLS=libero_spatial:1,plus_camera:libero_spatial \
       EVAL_MAX_TASKS=1 \
       EVAL_MAX_EPISODES_PER_TASK=1 \
       RUN_ID=evalonly_s4_vla2_smoke20_r5_ms1 \
       GCS_OUT_PREFIX=gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/evalonly_s4_vla2_smoke20_r5_ms1 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/evalonly_s4_vla2_smoke20_r5_ms1 \
       SBATCH_EXTRA="-J a15_vla2_evsm --time=01:30:00"
       bash -s vla_libero_s2' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_eval_smoke_ms1_submit.txt`.
2. **Monitor on 1-Minute Cadence (Switching to 5-Min Once Rollouts Are Running):**
   - Poll `sacct` + GCS live logs (`gs://cmu-gpucloud-jjyeung/orchard_live_logs/evalonly_s4_vla2_smoke20_r5_ms1/job_<ID>.{out,err}`) via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` once per minute through setup/preflight/worker launch, then every 5 min (or 2 min given ~20 min total) until terminal state.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull full GCS live logs + `sacct`, diagnose exact root cause (e.g., check if `kit/shims` or `MUJOCO_GL` conflicted), write failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `eval_summary.json` and per-cell `summary.json` / `episodes.jsonl` from `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/evalonly_s4_vla2_smoke20_r5_ms1/eval/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_eval_smoke_ms1/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_vla_libero_eval_smoke_ms1.md` verifying:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. `[preflight] eval client OK ... mujoco=3.2.3` and `single_checkpoint_verified=true`, `da3_metric_exported=false`, `72/72` FP32 GDN, `policy_runtime.mode=subprocess_worker`.
     3. Both cells present and merged in `eval_summary.json`: `libero_spatial` (`libero_binding.installation_kind=libero_master`) AND `plus_camera:libero_spatial` (`libero_binding.installation_kind=libero_plus`, `plus_camera_ids` sha256 verified), finite action chunks, finite per-step batch-1 latency (`p50`/`p95 ms`), and zero writes to `/project` or `/home`.
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries** on failure.
- **ZERO writes to Orchard `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
