# Lane: `spatial_v2_v11/orchard_s2_smoke` — Pack Code, Launch & Babysit Orchard `4x H100` Stage-2 20-Step Smoke

## Goal
Pack & upload the verified `spatial_v2` code archive (`spatial_v2_code_v11.tar.zst`, `< 2 MB`), stage the launcher script onto Orchard, submit the **`4x H100 advanced` 20-step `Spatial-V2 v1.1` FSDP2 real-data smoke** (`sbatch -J a15_cot_aps2sm`), and monitor it end-to-end through training, consolidated export, isolated offline cold-reload parity, and verified GCS upload.

## Exact Steps
1. **Pack & Upload `spatial_v2_code_v11.tar.zst` + `.sha256` from `trinity-2-18` (`< 2 MB`):**
   - Pack `/scratch/jjyeung/orch_home_distill/spatial_v2/` cleanly (excluding `__pycache__`, `*.pyc`, `runs/`, `smoke_runs/`, `.pytest_cache/`, `*.pt`, `*.tar*`) into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/spatial_v2_code_v11.tar.zst` so extracting it produces `spatial_v2/train_stage2.py`:
     ```bash
     tar -C /scratch/jjyeung/orch_home_distill \
       --exclude='spatial_v2/__pycache__' --exclude='spatial_v2/**/__pycache__' \
       --exclude='*.pyc' --exclude='spatial_v2/runs' --exclude='spatial_v2/smoke_runs' --exclude='spatial_v2/.pytest_cache' \
       -cf - spatial_v2 | zstd -T4 -3 -o /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/spatial_v2_code_v11.tar.zst
     ```
   - Compute `sha256sum` -> `.sha256`, verify size `< 5 MB`, and upload both to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst` (+ `.sha256`) using `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
2. **Stage ONLY `orchard_stage2_launch.sh` to Orchard (`< 50 KB`, never large files on `/project`!) & Submit 20-Step Smoke:**
   - Use local NVMe IAP tunnel (`NEVER` `/home/jjyeung/google-cloud-sdk/bin/gcloud`):
     ```bash
     SSH_ORCHARD=(ssh -o ConnectTimeout=30 -o BatchMode=yes -o ProxyCommand="/scratch/jjyeung/gcloud_local/gcloud_orchard.sh compute start-iap-tunnel orchard-login-001 22 --listen-on-stdin --project=cmu-gpu-cloud --zone=us-central1-c" orchard)
     ```
   - Inspect the top `#SBATCH` lines and env vars of `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_stage2_launch.sh` first so we pass exact supported env vars cleanly (`STEPS=20`, `RUN_TAG=s2_v11_smoke20`, `GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_smoke20`, `USE_GAUGE_TWINS=0`, `FREEZE_QWEN_VISION=1`, etc. — verify exact variable names in the script!).
   - Stream `orchard_stage2_launch.sh` to Orchard `/project/community/jjyeung/spatial_v2_launch/orchard_stage2_launch.sh` (`chmod +x`), ensure `/project/community/jjyeung/spatial_v2_launch/logs` exists, and submit via `sbatch -J a15_cot_aps2sm -p advanced --gres=gpu:4 ...` (verify `#SBATCH` partition/gres/time/output directives in the script!).
   - Record exact Slurm `JOB_ID` and stdout/stderr log paths.
3. **Mandatory Launch & Monitoring Cadence (USER-RULING 2026-11-25):**
   - Catch failures quickly and finish experiments as fast as safely possible: check **BOTH Slurm process liveness (`squeue`) AND log lines/steps landing** every **1 minute** after launch/start; **two empty 1-minute checks with zero new log progress mean debug immediately**; once training steps are stably landing, check every **5 minutes** with a status note each time, and drop back to 1 minute if any signal regresses; two failed checks on one defect escalate to orchestrator via `lanemsg` / report immediately.
   - Respect Trinity SSH limits: batch `squeue` + `tail` into a SINGLE SSH command per check (`<= 1/min`).
4. **Verify ALL Smoke Admission Criteria Upon Completion:**
   - Upfront import preflight passed (`torch`, `transformers`, `depth_anything_3`, `addict`, `spatial_v2.train_stage2`).
   - Exact `B0` snapshot `c202236235762e1c871ad0ccb60c8ee5ba337b9a` staged (`base_vision_trainable == 0`, max `vision_lora` `B` norm `== 0.0` at step 0, bit-identical base ViT+merger SHA-256 at end).
   - Complete `Stage-1B-Geom v5` trunk + depth + pose keys loaded; grounder-only QMG loaded.
   - Positive joined stream counts logged across K1, E05, QMG masklets, Habitat multi-FoV, and Dyn4D.
   - All 20 optimizer steps finished with finite loss values (`l_lm`, `l_geo`, `l_zhi`, `l_qmg`, `l_sf2`), nonzero `trained_subsystems`, zero NaN/OOM/NCCL hangs.
   - Peak allocated AND reserved GPU memory `< 72 GiB/rank` across all 4 H100s after AdamW state allocation; record sec/step so we can compute exact ETA for 1,000 steps.
   - Deadlock-free consolidated bundle export + isolated offline cold-reload `0.0` parity PASS + verified GCS upload of smoke bundle (`gcloud_orchard.sh storage ls -l`).
5. **Deliverable:**
   - Write a concise smoke receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_s2_v11_smoke20.md` (with `PASS` or `FAIL` verdict, `JOB_ID`, memory/rank, sec/step, loss trajectory step 1->20, join counts, cold-reload parity, GCS URI, and exact error snippet if anything failed).
   - If the smoke fails on a clear launcher/env bug, DO NOT blindly retry-loop — report exact failure cause + file:line in <= 15 lines so orchestrator can fix cleanly.

## Hard Constraints
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER store heavy artifacts (>50 MB) on Orchard `/project/community/jjyeung` (keep everything on compute-node `/tmp` -> GCS).
- NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud` (always `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
