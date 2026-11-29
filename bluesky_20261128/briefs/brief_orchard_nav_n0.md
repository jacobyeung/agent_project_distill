# Lane: `spatial_v2_v11/orchard_nav_n0` — Launch & Babysit Orchard `4x H100` Stage-4b `R2R-CE` `N0` (`B0` Base Qwen3.5-9B) FSDP2 Baseline

## Goal
Run the matched **`N0` (`base Qwen3.5-9B`, `B0`)** Stage-4b `R2R-CE` FSDP2 baseline (`full` trainable scope, `--proprio-mode none`, `FactorizedNavActionHead`, `4g+4r` history, `1/3/2/2` quota, `r2rce_wall_recovery_v3.tar.zst`, leak-free `EXCLUDE_SCENES=5 dev scenes`, `--verify-cold-reload`) on Orchard `4x H100` (`advanced`) — starting with a fast **20-step FSDP2 smoke** (`a15_cot_apnav0s`) and, on 100% PASS, immediately launching the full **`2,500`-step `N0` training run** (`a15_cot_apnav01`).

## Important Pre-Launch Checks
1. **Inspect `work_nav_e2e_vla/orchard_train_nav_vla.sh` first:**
   - Check how `CODE_DIR`, `PYTHONPATH`, `spatial_v2` import (`apply_qwen35_fsdp2` imports `spatial_v2.stage2_model.apply_fsdp2_mixed_precision`!), `SHARDING=fsdp2`, `EXCLUDE_SCENES`, and `GCS` dataset/output paths are wired!
   - Remember: `torch==2.6.0+cu124` in Orchard `e_sv` does NOT have `torch.utils._pytree.register_dataclass`. Ensure `work_nav_e2e_vla/` has zero direct `register_dataclass` imports (`rg -n register_dataclass work_nav_e2e_vla/`) AND ensure the staged `spatial_v2` on Orchard comes from the newly uploaded PyTorch-2.6-fixed `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst` (or sync the patched `spatial_v2/` cleanly onto `/tmp` inside the job!).
   - Also check `squeue -u $USER` and Orchard QoS (`sacctmgr` / partition limits) to verify running a `4x H100` job in `advanced` does NOT block or displace our higher-priority `Spatial-V2 v1.1` Stage-2 `4x H100` job (`a15_cot_aps2*`). If `adv_4gpu_qos` limits a user to ONLY 4 GPUs total at once in `advanced`, STOP and report that limit immediately via `lanemsg` / receipt instead of queueing behind Stage-2!
2. **Stage Lightweight Code Only (`< 2 MB`) to Orchard:**
   - Pack `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla` (excluding `runs/`, `data/`, `out/`, `cache/`, `__pycache__`, `*.pt`, `*.tar*`) into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_e2e_code_v3_fsdp2.tar.zst` and upload to `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` (or stream lightweight scripts `< 2 MB` to `/project/community/jjyeung/nav_v3_launch/` — NEVER store heavy files > 20 MB on `/project`!).
   - Verify `spatial_v2` is on `PYTHONPATH` in the Slurm job (staged from `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst` into `/tmp` alongside `work_nav_e2e_vla`!).
   - If `orchard_train_nav_vla.sh` needs a tiny wiring tweak (e.g., staging `spatial_v2_code_v11.tar.zst` onto `PYTHONPATH` or resolving `CODE_DIR` cleanly on `/tmp`), edit it cleanly on `2-18`, `bash -n` verify, and sync to `2-28.ib`.
3. **Run 20-Step `N0` FSDP2 Smoke (`a15_cot_apnav0s`, `STEPS=20`) FIRST:**
   - Submit with `ARM=N0 STEPS=20 SEED=17 SHARDING=fsdp2 EXCLUDE_SCENES=1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F`.
   - Verify: all 4 H100s run cleanly, `72/72` FP32 GDN preserved, excluded 5 dev scenes filtered out, finite loss across 20 steps, `< 72 GiB/rank`, `--verify-cold-reload` `0.0` / `< 1e-6` parity PASS, GCS upload succeeds.
4. **On Smoke PASS -> Immediately Launch Full `2,500`-Step `N0` Run (`a15_cot_apnav01`) & Babysit to Completion:**
   - Submit `ARM=N0 STEPS=2500 SEED=17 SHARDING=fsdp2 EXCLUDE_SCENES=1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F`.
   - **Mandatory Monitoring Cadence (USER-RULING 2026-11-25):** Check BOTH Slurm liveness (`squeue`) AND training steps landing every **1 minute** after launch/start; two empty 1-min checks mean debug immediately; once stably making progress, check every **5 minutes** with a status note each time, dropping back to 1 minute on any regression; two failed checks on one defect stop and report immediately.
   - Respect SSH limits (single batched SSH per check, `<= 1/min`, ALWAYS using `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
5. **Deliverable:**
   - Write receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_n0_fsdp2.md` with smoke & full `JOB_ID`, peak VRAM/rank, sec/step, loss trajectory, `--verify-cold-reload` parity, and verified GCS output URI. Report back in <= 15 lines.

## Hard Constraints
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER edit `spatial_v2/` or `work_vla_libero_s2/`.
- NEVER touch or cancel any `a15_cot_aps2*` (Stage-2) job! Stage-2 ALWAYS has top priority on Orchard.
- NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`.
