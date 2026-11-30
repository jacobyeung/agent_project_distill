# Lane: `spatial_v2_v11/orchard_stage2_full1000` — Full `1,000`-Step `Spatial-V2 v1.1` Stage-2 Training on Orchard `4x H100`

> **HOLD NOTICE:** This brief is pre-built ahead of need. **DO NOT LAUNCH** until the orchestrator explicitly confirms that the user has approved the Stage-2 rerun row in `/data2/jjyeung/agent_project_data/SAVED_USER_QUESTIONS.md`.

## Context
All 5 Spatial-V2 v1.1 pipeline stages have passed Orchard `4x H100` smokes, and the Stage-2 host-RAM cgroup OOM from `JOB 177075` (`235.53/256 GiB` at step `143/1000`) is fixed in `spatial_v2_code_v11.tar.zst` (`sha256 f22c174e...`):
- Staggered 4-rank model loading + `_malloc_trim()` + `MALLOC_ARENA_MAX=2` + `#SBATCH --mem=512G` (in both `orchard_submit_gcs.sh` and `orchard_stage2_launch.sh`).
- 2-hour Gloo save barrier (`#32`), `faulthandler`, periodic RSS (`host_rss_gib` + `child_rss_gib` + `cgroup_mem_gib`) logging, and periodic `SAVE_EVERY=250` checkpointing.
- Pre-VLA `B0` (`Qwen3.5-9B@c2022362`) clean init, `--freeze-qwen-vision`, `USE_GAUGE_TWINS=0`, bidirectional Arm C v5 (`b79d4eee...`), grounder-only QMG (`4cf2282b...`), `72/72` FP32 GDN, `da3_metric_exported=False`.
- ETA: `~4.1 hr` for `1,000` steps (`~14.7 s/step` on `4x H100`) + ~15 min staging/export/cold-reload/GCS verification (`--time=10:00:00`).

## Exact Procedure
1. **Preflight & Submit ONCE (zero writes on Orchard `/project` or `/home`):**
   - Check `squeue -u jjyeung` via `ssh orchard` (confirm 0 active `advanced`/`general` jobs; NEVER touch pre-existing `preempt` jobs `174491`/`174492`).
   - Run `ORCH_SUBMIT_DRY_RUN=1` first, verify `GCS_CODE_TAR` is `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst` and `--mem=512G`, then submit ONCE via piped `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`:
     ```bash
     ssh orchard 'export RUN_ID=s2_v11_full1000 \
       STEPS=1000 \
       SAVE_EVERY=250 \
       FREEZE_QWEN_VISION=1 \
       USE_GAUGE_TWINS=0 \
       GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final \
       GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/s2_v11_full1000 \
       SBATCH_EXTRA="-J a15_s2_full1000 --time=10:00:00"; \
       bash -s stage2' < /scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
     ```
   - Save the returned `JOB_ID` to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s2_v11_full1000_submit.txt`.
2. **Mandatory 1-Minute Cadence Through Epoch 1->2 Rollover (~Step 160), Then 5-Minute Cadence:**
   - Poll `sacct` + GCS live logs (`gs://cmu-gpucloud-jjyeung/orchard_live_logs/s2_v11_full1000/job_<ID>.{out,err}`) via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` once per minute until step `>= 180` (past the prior `177075` step-143 epoch rollover) and verify `host_rss_gib + child_rss_gib` and `cgroup_mem_gib << 250 / 512 GiB` and flat across epoch rollover!
   - Once flat past step `180`, switch to 5-minute cadence until `COMPLETED 0:0` (watching checkpoints at steps `250`, `500`, `750`, final `consolidated_bundle` export, offline cold-reload verification, and fail-closed GCS upload).
   - **STOP IMMEDIATELY ON ANY FAILURE OR RSS CREEP > 350 GiB (ZERO automatic retries!):** Pull GCS live logs + `sacct`, diagnose exact root cause, write failure receipt, and stop.
3. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Verify `gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/consolidated_bundle/` exists with verified weights + `.sha256` + `bundle_manifest.json` + `run_summary.json` + `train_log.jsonl`.
   - Download `run_summary.json`, `bundle_manifest.json`, `train_log.jsonl`, and `.sha256` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s2_v11_full1000/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_s2_v11_full1000.md` covering:
     1. `sacct` `COMPLETED 0:0`, elapsed time, `MaxRSS` (GiB of `512 GiB`), node name.
     2. Full 1,000-step loss curve (`total`, `geo`, `qmg`, `zhi`, `qa`), peak GPU VRAM, host RSS trajectory (steps 1, 100, 150, 200, 500, 1000).
     3. Offline cold-reload parity (`da3_metric_exported=false`, `72/72` FP32 GDN, `base_vision_trainable=0` & bit-identical SHA-256), exact exported bundle GCS URI, byte size, and **exact `EXPECTED_S2_BUNDLE_SHA256`** for Stage-3!
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT touch `174491` or `174492`** on Orchard.
- **ZERO automatic retries** on failure.
- **ZERO writes to Orchard `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
