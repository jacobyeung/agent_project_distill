# Lane: `spatial_v2_v11/orchard_vla_libero_eval_smoke_r4` — Stage-4a LIBERO MuJoCo Closed-Loop Eval Smoke r4 (`e_lb` Client + `e_sv` Policy Worker) on `s4_vla2_smoke20_r5`

## Context
`ms3` (`JOB 177436`) passed `SPLIT_EVAL_ENV=1`, `e_lb` preflight (`mujoco=3.2.3`, `robosuite=1.4.0`), `43.35 GB` bundle pull, and full `e_sv` H100 cold-load + IPC handshake (`single_checkpoint_verified=true`, `da3_metric_exported=false`), then caught PEP-420 namespace package `libero.__file__ == None`.
We bundled all three fixes (`VLA_LOG_DIR="${WORK_ROOT}/logs"`, `TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1`, and `_resolve_libero_module_file` for PEP-420 namespace `libero`), verified `25/25` dual-env PASS (`receipt_fix_vla_libero_ns_and_torch26.md`), and uploaded verified `vla_libero_s2_code_v1.tar.zst` (`sha256 4ed8c67ab2d6c5c714995e960a8e4703cb381d69f26f4257559090e8a6058e57`).
This smoke runs WITHOUT any manual `VLA_LOG_DIR` override to hardware-verify the complete, self-contained Stage-4a closed-loop MuJoCo eval across BOTH `LIBERO-master` (1 task x 1 ep) AND `LIBERO-plus-main` (`plus_camera`, 1 task x 1 ep) + multi-cell `eval_summary.json` merge!

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, verify `GCS_CODE_TAR` is `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst` (`sha256 4ed8c67a...`) and `GCS_EXTRA_CODE_TAR` is `spatial_v2_code_s3_v11.tar.zst`, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export EVAL_ONLY_BUNDLE_GCS=gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r5/vla_consolidated_bundle \
       EVAL_CELLS=libero_spatial:1,plus_camera:libero_spatial \
       EVAL_MAX_TASKS=1 \
       EVAL_MAX_EPISODES_PER_TASK=1 \
       RUN_ID=evalonly_s4_vla2_smoke20_r5_ms4 \
       GCS_OUT_PREFIX=gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/evalonly_s4_vla2_smoke20_r5_ms4 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/evalonly_s4_vla2_smoke20_r5_ms4 \
       SBATCH_EXTRA="-J a15_vla2_evsm4 --time=01:30:00"; \
       bash -s vla_libero_s2' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_eval_smoke_ms4_submit.txt`.
2. **Monitor on 1-Minute Cadence (Switching to 2–5 Min Once Rollouts Are Running):**
   - Poll `sacct` + GCS live logs (`gs://cmu-gpucloud-jjyeung/orchard_live_logs/evalonly_s4_vla2_smoke20_r5_ms4/job_<ID>.{out,err}`) via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` once per minute through setup/preflight/worker launch, then every 2–5 min until terminal state.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull full GCS live logs + `sacct`, diagnose exact root cause, write failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `eval_summary.json` and per-cell `summary.json` / `episodes.jsonl` from `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/evalonly_s4_vla2_smoke20_r5_ms4/eval/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_eval_smoke_ms4/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_vla_libero_eval_smoke_ms4.md` verifying:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. `SPLIT_EVAL_ENV=1`, `[preflight] eval client OK ... mujoco=3.2.3`, `single_checkpoint_verified=true`, `da3_metric_exported=false`, `72/72` FP32 GDN, `policy_runtime.mode=subprocess_worker`.
     3. Both cells present and merged in `eval_summary.json`: `libero_spatial` (`libero_binding.installation_kind=libero_master`) AND `plus_camera:libero_spatial` (`libero_binding.installation_kind=libero_plus`, `plus_camera_ids` sha256 verified), finite action chunks, finite per-step batch-1 latency (`p50`/`p95 ms`), and zero writes to `/project` or `/home`.
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries** on failure.
- **ZERO writes to Orchard `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
