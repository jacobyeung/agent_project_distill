# Lane: `spatial_v2_v11/orchard_eval_nav_n0_smoke4` — 4-Episode Orchard `4× H100` Habitat Mesa Closed-Loop Eval Smoke on `N0` (`JOB 177444`)

## Context
Checkpoint `#53` remediated all 6 Neon Audit #6 findings (`65/65` dual-env PASS in `p1cpu` 5.12.1 + `tf530` 5.3.0; `nav_e2e_code_v3_fsdp2.tar.zst` sha256 `65c68ca60769977f4329cdfc795aaa4df7fe2460ff72af88ecb0a115d88554a4`, `nav_mesa_llvmpipe_26.3.1.tar.zst` sha256 `be6f6f8fe5103d160a23749a1926c13c0180360324a397b59e44880fa8135ab5`, `r2rce_val_unseen_eval_assets.tar.zst` sha256 `f9790a17...`, `nav_habitat024_env.tar.zst` sha256 `c3986b89...`), and `trinity-2-18` RTX 3080 Ti vs Mesa 26.3.1 llvmpipe pixel parity passed (`PSNR 45.57 dB`, `SSIM 0.9970`, `MAD 0.654/255` across 60 frames / 3 MP3D `val_unseen` scenes).
Orchard compute nodes ship compute-only NVIDIA drivers (`580.159.03`, no `libEGL_nvidia.so.0`), so Habitat renders via shipped Mesa 26.3.1 llvmpipe (`HABITAT_GPU_MODE=mesa`, `LP_NUM_THREADS=8`, `habitat_numba_stub`) while all 4 PyTorch policy workers run on `4× H100`.
This 4-episode smoke (`1` episode per GPU across `4× H100`) hardware-verifies real H100+Mesa Habitat rendering, `probe_mesa` fail-closed gate, `nav_habitat024` + `nav_mesa_llvmpipe` staging on Orchard `/tmp`, serialized `w{w}.ready` 4-GPU cold loads, runtime blank-frame guard (`blank_frames_seen=0`), `--merge-only`, and fail-closed GCS upload on `N0`'s completed 2,500-step bundle (`gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_10pct_s17_k2500/final_bundle`) before launching the 600-episode `val_unseen_600_s0` evaluation.

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Confirm `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_10pct_s17_k2500/TRAIN_COMPLETE`, `final_bundle/policy_weights.safetensors`, `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval_assets/nav_mesa_llvmpipe_26.3.1.tar.zst`, and `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst.sha256` (`65c68ca6...`) exist via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, verify `GCS_CODE_TAR` is `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst`, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export GCS_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_10pct_s17_k2500/final_bundle \
       HABITAT_GPU_MODE=mesa \
       LP_NUM_THREADS=8 \
       EVAL_WORKERS=4 \
       MAX_EPISODES=4 \
       SPLIT=val_unseen_600_s0 \
       RUN_ID=evalhab_smoke_N0_k2500_mesa_me4_w4 \
       GCS_DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/evalhab_smoke_N0_k2500_mesa_me4_w4 \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/evalhab_smoke_N0_k2500_mesa_me4_w4 \
       SBATCH_EXTRA="-J a15_nav_evsm --time=00:45:00"; \
       bash -s eval_nav' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_smoke_n0_mesa_submit.txt`.
2. **Monitor on 1-Minute Cadence:**
   - Poll `sacct` + GCS live logs (`gs://cmu-gpucloud-jjyeung/orchard_live_logs/evalhab_smoke_N0_k2500_mesa_me4_w4/job_<ID>.{out,err}`) via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` once per minute until terminal state.
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull full GCS live logs + `failed_logs_j<ID>/` (including `egl_probe.log`) + `sacct`, diagnose exact root cause, write failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `summary.json`, `episodes.jsonl`, and `eval_meta.json` from `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/evalhab_smoke_N0_k2500_mesa_me4_w4/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_smoke_n0_mesa/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_nav_n0_smoke4_mesa.md` verifying:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. `PREFLIGHT_OK habitat_sim 0.2.4`, shipped `nav_mesa_llvmpipe_26.3.1.tar.zst` verified (`be6f6f8f...`), `habitat_pythonpath_prefix=` stub active, `EGL_PROBE_OK gpu_device_id=-1` non-black mean, `libgl_always_software=1`, `habitat_numba` stub recorded in `eval_meta.json`, all 4 `[ready] w0..w3` serialized loads, `72/72` FP32 GDN, `num_episodes == 4` (0 duplicates), finite SR/SPL/OSR/NE/nDTW/SDTW/collision_rate & batch-1 p50/p95 ms, `GCS_UPLOAD_DONE`, zero `/project` or `/home` writes.
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard, and **DO NOT launch Stage-2** (`177075` rerun is held awaiting user approval).
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
