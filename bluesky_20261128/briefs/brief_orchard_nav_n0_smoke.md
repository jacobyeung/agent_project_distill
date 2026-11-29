# Lane: `spatial_v2_v11/orchard_nav_n0_smoke` — Run 20-Step `N0` (`B0` FSDP2) Stage-4b `R2R-CE` Smoke on Orchard `4x H100` (`advanced`)

## Context
- Stage-2 full rerun is currently held awaiting explicit user OK, leaving our Orchard `advanced` (`4x H100`, `adv_4gpu_qos`) slot idle right now!
- `N0` (`base Qwen3.5-9B`, `B0`) has NEVER run before — validating the 20-step FSDP2 smoke on `advanced` takes ~10 minutes, measures exact VRAM/rank, host `MaxRSS`, `sec/step`, and 2,500-step ETA, and keeps `advanced` free for Stage-2 the instant the user replies!
- Both code tarballs (`gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` `90,680 B` and `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst` `408,127 B`) and `/project/community/jjyeung/nav_v3_launch/orchard_train_nav_vla.sh` are ALREADY staged on GCS/Orchard.
- Orchard SSH command (ALWAYS use local NVMe wrapper, NEVER `/home/jjyeung/google-cloud-sdk/bin/gcloud`):
  ```bash
  ssh -o ConnectTimeout=30 -o BatchMode=yes \
    -o ProxyCommand="/scratch/jjyeung/gcloud_local/gcloud_orchard.sh compute start-iap-tunnel orchard-login-001 22 --listen-on-stdin --project=cmu-gpu-cloud --zone=us-central1-c" \
    orchard '<cmd>'
  ```

## Exact Steps
1. **Verify `advanced` is idle & check `#SBATCH --mem=` in `/project/community/jjyeung/nav_v3_launch/orchard_train_nav_vla.sh`:**
   - Check `squeue -u "$USER"` and confirm zero `advanced` jobs running.
   - Submit ONLY the 20-step `N0` smoke on `advanced` (`--mem=512G` to prevent the `256G` 4-rank load host-RAM OOM!), exporting env vars in the shell BEFORE `sbatch` (CRITICAL: never pass comma-separated `EXCLUDE_SCENES` inside `--export=` because Slurm splits `--export=` on commas!):
     ```bash
     export ARM=N0 STEPS=20 SEED=17 SHARDING=fsdp2 \
       EXCLUDE_SCENES="1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F" \
       MALLOC_ARENA_MAX=2 PYTHONUNBUFFERED=1
     sbatch -J a15_cot_apnav0s2 -p advanced --mem=512G \
       --output=/project/community/jjyeung/nav_v3_launch/logs/a15_cot_apnav0s2_%j.out \
       --error=/project/community/jjyeung/nav_v3_launch/logs/a15_cot_apnav0s2_%j.err \
       --export=ALL \
       /project/community/jjyeung/nav_v3_launch/orchard_train_nav_vla.sh N0 20 17
     ```
     (Check `orchard_train_nav_vla.sh` CLI args / `#SBATCH` directives first — e.g., do NOT pass `--gres=gpu:4` if the script sets `#SBATCH --gpus-per-node=4`!)
2. **Mandatory Launch & Monitoring Cadence (USER-RULING 2026-11-25):**
   - Check BOTH Slurm liveness (`squeue`) AND log lines/steps landing every **1 minute** after launch/start (single batched SSH per check); two empty 1-min checks mean debug immediately; drop to 5 min only if needed (20 steps finishes in ~5–10 min!).
3. **Verify ALL `N0` Smoke Criteria Upon Completion:**
   - Check `sacct` `State=COMPLETED`, `ExitCode=0:0`, `MaxRSS` (verify host RAM safety!).
   - Verify all 5 `EXCLUDE_SCENES` filtered out cleanly (`1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F`).
   - Verify `72/72` FP32 GatedDeltaNet preserved before/after FSDP2 wrap and at export.
   - Verify finite loss across 20 steps, GPU peak VRAM/rank (`< 72 GiB`), `sec/step`, and exact ETA for `2,500` steps.
   - Verify `--verify-cold-reload` parity (`< 1e-6` / `0.0`) and verified GCS upload of the smoke output.
   - If the `advanced` 20-step smoke PASSES 100%, cancel our redundant queued `preempt` smoke `177070` (`scancel 177070` — our own `a15_cot_apnav0s` job; NEVER touch `lv_pre0`/`lv_pre1` `174491`/`174492`!).
   - **DO NOT launch the full `2,500`-step `N0` run automatically** — report exact 2,500-step ETA back to the orchestrator so we decide whether `advanced` runs Stage-2 or `N0` first!
4. **Deliverable:**
   - Write receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_n0_smoke20.md` and report back in <= 15 lines.

## Hard Constraints
- NEVER launch the full 2,500-step `N0` run without orchestrator instruction.
- NEVER touch `lv_pre0`/`lv_pre1` (`174491`/`174492`).
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER edit `spatial_v2/` or `work_vla_libero_s2/`.
- NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`.
