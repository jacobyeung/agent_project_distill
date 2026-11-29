# Lane: `spatial_v2_v11/orchard_s2_sm3` — Submit & Verify Orchard `4x H100` Stage-2 20-Step Smoke -> Immediately Launch Full 1,000-Step Stage-2

## Context
- All 18 Stage-2 dataset/weight assets (`13.72 GiB`) AND the PyTorch-2.6 + `transformers==5.3.0` patched code archive (`gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst`, `408,127` B, `76/76` CPU pytest PASS) are ALREADY uploaded to GCS!
- `/project/community/jjyeung/spatial_v2_launch/orchard_stage2_launch.sh` is ALREADY staged on Orchard (verify its SHA-256 matches `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_stage2_launch.sh` and re-copy if different!).
- Orchard SSH command (ALWAYS use local NVMe wrapper, NEVER `/home/jjyeung/google-cloud-sdk/bin/gcloud`):
  ```bash
  ssh -o ConnectTimeout=30 -o BatchMode=yes \
    -o ProxyCommand="/scratch/jjyeung/gcloud_local/gcloud_orchard.sh compute start-iap-tunnel orchard-login-001 22 --listen-on-stdin --project=cmu-gpu-cloud --zone=us-central1-c" \
    orchard '<cmd>'
  ```

## Exact Execution Plan
1. **Verify Orchard queue is free (`advanced`) & submit 20-step Smoke (`a15_cot_aps2sm3`):**
   - Check `squeue -u "$USER"` and confirm zero `a15_cot_aps2*` jobs running.
   - Verify `/project/community/jjyeung/spatial_v2_launch/orchard_stage2_launch.sh` matches local `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_stage2_launch.sh` (re-copy if needed).
   - Submit 20-step smoke on `advanced` (`4x H100`):
     ```bash
     sbatch -J a15_cot_aps2sm3 -p advanced --gres=gpu:4 \
       --output=/project/community/jjyeung/spatial_v2_launch/logs/a15_cot_aps2sm3_%j.out \
       --error=/project/community/jjyeung/spatial_v2_launch/logs/a15_cot_aps2sm3_%j.err \
       --export=ALL,STEPS=20,RUN_TAG=s2_v11_smoke20,GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_smoke20,USE_GAUGE_TWINS=0 \
       /project/community/jjyeung/spatial_v2_launch/orchard_stage2_launch.sh
     ```
     (Check `orchard_stage2_launch.sh` env var names first so `STEPS`, `RUN_TAG`, `GCS_OUT_URI`, `USE_GAUGE_TWINS` match exact script variables!)
2. **Mandatory Launch & Monitoring Cadence (USER-RULING 2026-11-25):**
   - Check BOTH Slurm liveness (`squeue`) AND log lines/steps landing every **1 minute** after launch/start (single batched SSH per check, `<= 1/min`); two empty 1-min checks with zero new log lines mean debug immediately; once training steps stably land, check every **5 minutes** with a status note each time, dropping back to 1 minute on any regression; two failed checks on one defect stop and report immediately.
3. **Verify ALL Smoke Admission Criteria Upon Completion:**
   - All 20 optimizer steps finished with finite loss values (`l_lm`, `l_geo`, `l_zhi`, `l_qmg`, `l_sf2`) and nonzero `trained_subsystems`.
   - `e05_matched_scenes > 0` and positive join counts across all 5 streams (K1, E05, QMG masklets, Habitat, Dyn4D).
   - `base_vision_trainable_params == 0`, step-0 `vision_lora_b_max_abs == 0.0`, bit-identical `base_vision_sha256` at end.
   - Peak allocated AND reserved GPU memory `< 72 GiB/rank` across all 4 H100s after AdamW state allocation; measure `sec/step` and exact ETA for `1,000` steps.
   - Deadlock-free consolidated bundle export + isolated offline cold-reload `0.0` parity PASS + verified GCS upload (`gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_smoke20/`).
   - Write smoke receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_s2_v11_smoke20_r3.md`.
4. **If Smoke = 100% PASS -> IMMEDIATELY Launch Full `1,000`-Step `Spatial-V2 v1.1` Stage-2 (`a15_cot_aps2v2`):**
   - Submit full run immediately with Astra-6.2 Part B defaults (`STEPS=1000`, `RUN_TAG=s2_v11_full1000`, `GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final`, `USE_GAUGE_TWINS=0`, `SAVE_EVERY=0`, `SKIP_FINAL_SAVE=1`):
     ```bash
     sbatch -J a15_cot_aps2v2 -p advanced --gres=gpu:4 \
       --output=/project/community/jjyeung/spatial_v2_launch/logs/a15_cot_aps2v2_%j.out \
       --error=/project/community/jjyeung/spatial_v2_launch/logs/a15_cot_aps2v2_%j.err \
       --export=ALL,STEPS=1000,RUN_TAG=s2_v11_full1000,GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final,USE_GAUGE_TWINS=0 \
       /project/community/jjyeung/spatial_v2_launch/orchard_stage2_launch.sh
     ```
   - Watch the full job for 3 minutes until it stages and completes >= 2 optimizer steps cleanly (confirming healthy start!), then report back to the orchestrator in <= 15 lines with BOTH the smoke receipt summary AND the running full `JOB_ID`, host node, live step count, VRAM/rank, sec/step, and ET ETA!
   - If smoke FAILS on any bug, DO NOT retry-loop — write the exact traceback & `file:line` into `receipt_orchard_s2_v11_smoke20_r3.md` and return immediately!

## Hard Constraints
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER edit source code in `spatial_v2/` (report any bug back to orchestrator).
- NEVER store heavy artifacts (>50 MB) on Orchard `/project/community/jjyeung`.
- NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`.
