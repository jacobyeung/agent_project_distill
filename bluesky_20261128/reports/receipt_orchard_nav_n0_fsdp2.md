# Receipt: Orchard `4x H100` Stage-4b `R2R-CE` `N0` (`B0`) FSDP2 Baseline

- **Verdict:** **STOPPED PRE-SUBMIT (Orchard `adv_4gpu_qos` 4-GPU/1-node hard limit)** — all pre-launch code fixes, archive staging, and Orchard launcher verification completed; **zero Slurm jobs submitted** so Stage-2 (`a15_cot_aps2*`) is unblocked.
- **Lane:** `spatial_v2_v11/orchard_nav_n0`
- **Timestamp (UTC):** `2026-11-29T13:09Z`
- **Notification:** Sent `lanemsg send --now` (`ab0afcd6-20261129T130623-10a802`) immediately upon confirming `adv_4gpu_qos` limit.

## 1. Orchard QoS & Queue Limit (Stop Condition Triggered)
Verified directly via `sacctmgr show qos` and `squeue -u $USER` on `orchard-login-001`:

| QOS | `MaxTRESPU` | `MaxJobsPU` | `MaxSubmitPU` | Priority |
|---|---|---:|---:|---:|
| `adv_4gpu_qos` (`advanced`) | **`gres/gpu=4,node=1`** | 6 | 12 | 0 |
| `preempt_qos` (`preempt`) | `gres/gpu=32,node=4` | 24 | 50 | 0 |
| `normal` | `gres/gpu=1` | 1 | 4 | 0 |

Live `squeue -u $USER` snapshot (`2026-11-29T13:09Z`):
- `177048` (`a15_cot_aps2sm2`, `advanced` / `adv_4gpu_qos`, **`RUNNING`**, `0:18`, `orchard-community-3`, `gres/gpu:4`) — Stage-2 v1.1 smoke actively holds the sole 4-GPU `adv_4gpu_qos` allocation (to be followed by Stage-2 full 1,000-step run).
- `174491`, `174492` (`lv_pre0`, `lv_pre1`, `preempt` / `preempt_qos`, `PENDING (Priority)`, `2-00:00:00`, `gres/gpu:1`).
- `preempt` partition currently shows multiple `mixed`/`mixed-` 8-GPU nodes (`orchard-flame-10`, `orchard-flame-20`, `orchard-flame-29`, `orchard-community-0..4`) under `preempt_qos` (`MaxTRESPU=gres/gpu=32,node=4`), so running `N0` concurrently on `preempt` is an available option if authorized.

## 2. Pre-Launch Wiring Audit & Fixes Completed (`work_nav_e2e_vla/orchard_train_nav_vla.sh`)
Four launch blockers were identified and fixed before any submission:
1. **Slurm spool `$0` fallback fixed:** `CODE_DIR` now stages `GCS_NAV_CODE_TAR` into node-local `/tmp` when the script runs from Slurm spool (fail-closed if `train_nav_vla.py` is absent).
2. **`spatial_v2` FSDP2 dependency wired:** `train_nav_vla.py:101` (`apply_qwen35_fsdp2`) imports `spatial_v2.stage2_model.apply_fsdp2_mixed_precision`. The launcher now stages the PyTorch-2.6-patched `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst` (`406,908` B, `2026-11-29T13:00:28Z`) into `/tmp` and prepends it to `PYTHONPATH`. Verified zero `register_dataclass` imports in `work_nav_e2e_vla/` and verified `spatial_v2/stage2_model.py:228-237` uses `getattr(..., "register_dataclass", None)` fallback.
3. **Pinned `e_sv` Python + upfront import preflight:** Uses `/project/community/jjyeung/45e92888780e/envs/e_sv/bin/python -B -m torch.distributed.run --standalone` (never bare `PATH` `torchrun`) and runs an upfront Python preflight calling `_register_fsdp2_pytree_dataclasses()` before downloading datasets/weights.
4. **Strict GCS upload verification:** Verifies `TRAIN_COMPLETE`, `run_summary.json`, and `final_bundle/policy_weights.safetensors` via `gcloud storage ls` after upload.

## 3. Verified Staged Artifacts & Paths
- **Nav code tarball (local):** `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_e2e_code_v3_fsdp2.tar.zst` (`90,680` B, SHA-256 `df2cdc9df2a11771f90a3f6e281095bf4422b30cccd9996c69bf2b2b618f6680`)
- **Nav code tarball (GCS):** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` (`90,680` B, verified)
- **`spatial_v2` PyTorch-2.6-fixed tarball (GCS):** `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst` (`406,908` B, verified)
- **Datasets on GCS (verified):**
  - `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/datasets/r2rce_train_10pct_s0.tar.zst` (`872.47 MiB`)
  - `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/datasets/r2rce_wall_recovery_v3.tar.zst` (`159.42 MiB`)
- **Updated launcher (`bash -n` PASS, SHA-256 `f9544b5c6a8cbd7412b28da65ff18a8984a248e4a51dadbbffb76ee0d83884e2`):**
  - `trinity-2-18`: `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/orchard_train_nav_vla.sh`
  - `trinity-2-28.ib`: `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/orchard_train_nav_vla.sh`
  - `orchard`: `/project/community/jjyeung/nav_v3_launch/orchard_train_nav_vla.sh` (`logs/` dir created; `B0` snapshot `c202236235762e1c871ad0ccb60c8ee5ba337b9a` and `e_sv/bin/python` verified on Orchard).

## 4. Ready-to-Run Launch Commands (When Authorized)
If directed to run concurrently on `preempt` (`preempt_qos`, `32 GPU` cap) without touching `advanced`:
```bash
# 20-step N0 FSDP2 smoke (preempt):
sbatch -J a15_cot_apnav0s -p preempt --qos=preempt_qos --time=01:00:00 \
  -o /project/community/jjyeung/nav_v3_launch/logs/a15_cot_apnav0s_%j.out \
  -e /project/community/jjyeung/nav_v3_launch/logs/a15_cot_apnav0s_%j.err \
  --export=ALL,SHARDING=fsdp2,EXCLUDE_SCENES=1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F \
  /project/community/jjyeung/nav_v3_launch/orchard_train_nav_vla.sh N0 20 17
```
(Replace `-p preempt --qos=preempt_qos` with `-p advanced --qos=adv_4gpu_qos` once Stage-2 frees `advanced`.)

## 5. Run Metrics
- Smoke / Full `JOB_ID`: **Not submitted** (`adv_4gpu_qos` 4-GPU cap occupied by Stage-2 `177048`).
- Peak VRAM/rank, sec/step, loss trajectory, `--verify-cold-reload` parity, GCS output URI: **N/A (not launched)**.
