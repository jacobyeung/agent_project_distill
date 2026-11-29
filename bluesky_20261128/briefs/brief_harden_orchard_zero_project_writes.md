# Lane: `spatial_v2_v11/harden_orchard_zero_project_writes` — Make All 6 Orchard Launchers 100% Immune to Full `/project/community` & Orchard `/home`

## Context
During `JOB_ID=177192` (`N0` 20-step smoke, which PASSED `0:0` in `14m24s`), we discovered Orchard's `/project/community` is **100% full** and Orchard `/home/jjyeung` quota is full (`177188` and `177070` died at start trying to write Slurm logs / gcloud config to `/project`). Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_n0_smoke20_r2.md` first to see the exact `sbatch --wrap` + `/tmp` `CLOUDSDK_CONFIG` + 60-s GCS log mirror workaround that succeeded cleanly!

## Exact Tasks (Zero Orchard Job Submissions, Zero Deletions, Zero Git!)
1. **Verify Orchard disk state (1-shot SSH):**
   - Run ONE batched SSH to Orchard (`df -h /project/community/jjyeung /home/jjyeung` and `quota -s` if available) and record exact free bytes.
2. **Harden ALL 6 Orchard Launchers on `trinity-2-18` (and sync to `trinity-2-28.ib`):**
   - `spatial_v2/orchard_stage2_launch.sh`
   - `spatial_v2/orchard_stage3_launch.sh`
   - `spatial_v2/orchard_eval_qa_launch.sh`
   - `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`
   - `work_nav_e2e_vla/orchard_nav_s2_launch.sh`
   - `work_nav_e2e_vla/orchard_train_nav_vla.sh`
   For EVERY launcher:
   - Keep `#SBATCH --output=/tmp/...` and `#SBATCH --error=/tmp/...` (never writing logs to `/project` or `/home`!).
   - Copy `/project/community/jjyeung/gcloud` read-only into node-local `${WORK_ROOT}/gcloud_cfg` (`mkdir -p`, `cp -r` from `/project/community/jjyeung/gcloud/.` into `${WORK_ROOT}/gcloud_cfg`) and `export CLOUDSDK_CONFIG="${WORK_ROOT}/gcloud_cfg"` BEFORE any `gcloud` call!
   - Point `XDG_CONFIG_HOME`, `XDG_CACHE_HOME`, `HF_HOME`, `TORCH_HOME`, `TRITON_CACHE_DIR`, `MPLCONFIGDIR`, `TMPDIR` all under `${WORK_ROOT}` on node-local `/tmp` (do NOT break read-only reads of `B0` snapshot or `/project/community/jjyeung/45e92888780e/envs/e_sv`!).
   - Add an opt-in (default-on when `GCS_LIVE_LOG_URI` is set!) lightweight 60-second background log-mirror loop that uploads the node-local `/tmp` stdout/stderr log to `${GCS_LIVE_LOG_URI}/job_${SLURM_JOB_ID}.{out,err}` via `gcloud storage cp` (and flushes one final time in an `EXIT` trap so full failure tracebacks ALWAYS reach GCS even on crash!).
   - Keep `#SBATCH --mem=512G`, `export MALLOC_ARENA_MAX=2 PYTHONUNBUFFERED=1` across all 6 launchers.
   - Verify `bash -n` on ALL 6 scripts AND verify existing unit tests that check launcher text (`spatial_v2/tests/test_spatial_v2_v1.py`, `test_stage3_core.py`, `test_stage3_eval.py`, `work_nav_e2e_vla/test_nav_qwen35_fsdp2.py`, `work_vla_libero_s2/test_vla_libero_s2.py`) still 100% PASS on `trinity-2-28.ib`!
3. **Create Clean Zero-`/project`-Write Submit Helper (`spatial_v2/orchard_submit_gcs.sh`):**
   - A small, reusable helper script that submits ANY of our 6 launchers to Orchard via `sbatch --wrap` (using `--output=/tmp/<name>_%j.out --error=/tmp/<name>_%j.err`), where the `--wrap` payload copies `/project/community/jjyeung/gcloud` -> `/tmp/.../gcloud_cfg`, downloads the requested code tar (`GCS_CODE_TAR`) from GCS to `/tmp`, extracts the target launcher script on `/tmp`, starts the 60-s GCS live-log mirror to `GCS_LIVE_LOG_URI`, and `exec`s the launcher!
   - Verify `bash -n /scratch/jjyeung/orch_home_distill/spatial_v2/orchard_submit_gcs.sh`.
4. **Repack & Upload Updated Code Tarballs to GCS (Zero Orchard Jobs Submitted!):**
   - Repack & upload `spatial_v2_code_v11.tar.zst` + `.sha256` AND `spatial_v2_code_s3_v11.tar.zst` + `.sha256` to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/` (both now include our verified `fix_s2_hostram`, `fix_audit_stage3`, `spatial_v2/manifests/`, and zero-`/project`-write launchers + `orchard_submit_gcs.sh`!).
   - Also repack & upload `nav_e2e_code_v3_fsdp2.tar.zst` + `.sha256` to `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/` AND pack `vla_libero_s2_code_v1.tar.zst` + `.sha256` to `gs://cmu-gpucloud-jjyeung/vla_libero/code/`!
   - Verify all uploaded tarballs with `gcloud_orchard.sh storage ls -l` and write a crisp summary receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_zero_project_writes.md`. Report back in <= 15 lines.

## Hard Constraints
- NEVER submit any Slurm/Orchard job.
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion (on Trinity or Orchard!).
- NEVER run Git commands.
- NEVER modify Python training/eval logic (ONLY `.sh` launchers + `orchard_submit_gcs.sh`!).
- NEVER touch GPUs on `trinity-2-28`.
- NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`.
