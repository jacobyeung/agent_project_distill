# Lane: `spatial_v2_v11/orchard_nav_n0_preempt` — Launch & Babysit Stage-4b `R2R-CE` `N0` (`B0` FSDP2) on Orchard `preempt` (`preempt_qos`, Zero Contention with `advanced`)

## Context
- `Spatial-V2 v1.1` Stage-2 owns the `advanced` (`adv_4gpu_qos`, 4-GPU cap) slot — **NEVER touch or submit to `advanced`!**
- `preempt` (`preempt_qos`) allows up to `32 GPUs / 4 nodes` independently of `adv_4gpu_qos`, and `nav_e2e_code_v3_fsdp2.tar.zst` + `/project/community/jjyeung/nav_v3_launch/orchard_train_nav_vla.sh` + PyTorch-2.6/`transformers 5.3.0`-patched `spatial_v2_code_v11.tar.zst` (`408,127` B) are ALREADY staged on GCS & Orchard!
- Orchard SSH command (ALWAYS use local NVMe wrapper, NEVER `/home/jjyeung/google-cloud-sdk/bin/gcloud`):
  ```bash
  ssh -o ConnectTimeout=30 -o BatchMode=yes \
    -o ProxyCommand="/scratch/jjyeung/gcloud_local/gcloud_orchard.sh compute start-iap-tunnel orchard-login-001 22 --listen-on-stdin --project=cmu-gpu-cloud --zone=us-central1-c" \
    orchard '<cmd>'
  ```

## Exact Execution Plan
1. **Verify `preempt` GPU hardware (`H100 80GB`) & existing `preempt` jobs (`174491`/`174492`):**
   - Run ONE batched SSH to Orchard checking `scontrol show node orchard-community-0 orchard-flame-10 orchard-flame-20 | grep -E "NodeName|Gres|Features|State"` and `squeue -p preempt -t R,PD | head -n 25`.
   - Ensure our `sbatch` targets `80 GB` GPUs (e.g., `--partition=preempt --qos=preempt_qos --gres=gpu:h100:4` or matching feature/GRES if `flame` nodes are H100 too!).
   - NEVER touch existing `174491`/`174492` (`lv_pre0`/`lv_pre1`) jobs!
2. **Submit 20-Step `N0` FSDP2 Smoke (`a15_cot_apnav0s`) on `preempt` (`4x H100`):**
   - Inspect `/project/community/jjyeung/nav_v3_launch/orchard_train_nav_vla.sh` top `#SBATCH` & env vars so `--partition=preempt --qos=preempt_qos` overrides `#SBATCH` cleanly on the `sbatch` CLI.
   - Submit `ARM=N0 STEPS=20 SEED=17 SHARDING=fsdp2 EXCLUDE_SCENES=1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F` with logs under `/project/community/jjyeung/nav_v3_launch/logs/`.
   - **Mandatory Monitoring Cadence (USER-RULING 2026-11-25):** Check BOTH Slurm liveness (`squeue`) AND log lines/steps landing every **1 minute** after launch/start (batched SSH, `<= 1/min`); two empty 1-min checks mean debug immediately; once steps stably land, check every **5 minutes** with a status note each time, dropping back to 1 minute on any regression.
   - If the smoke stays `PD` for > 15 min on `preempt` with no nodes starting, report that cleanly rather than hanging forever.
   - Verify smoke: `72/72` FP32 GDN preserved, 5 excluded dev scenes filtered out, finite loss across 20 steps, `< 72 GiB/rank`, `--verify-cold-reload` `< 1e-6` parity PASS, GCS upload verified!
3. **On Smoke PASS -> Immediately Submit Full `2,500`-Step `N0` (`a15_cot_apnav01`) on `preempt` (`4x H100`):**
   - Submit `ARM=N0 STEPS=2500 SEED=17 SHARDING=fsdp2 EXCLUDE_SCENES=1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F`.
   - Watch until it stages and logs >= 3 healthy training steps (confirming VRAM/rank, sec/step, ET ETA), then report back in <= 15 lines with BOTH smoke receipt and running full `JOB_ID` (writing `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_n0_preempt.md`).

## Hard Constraints
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER touch `advanced` jobs (`a15_cot_aps2*`) or `lv_pre0`/`lv_pre1`.
- NEVER edit `spatial_v2/` or `work_vla_libero_s2/`.
- NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`.
