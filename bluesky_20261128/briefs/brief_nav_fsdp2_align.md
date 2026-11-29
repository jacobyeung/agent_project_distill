# Lane: `spatial_v2_v11/nav_fsdp2_align` — Align Stage-4b `N0`/`N1` (`Qwen35NavPolicy`) to FSDP2 FP32-Master + Leak-Free `EXCLUDE_SCENES`

## Goal
Align `work_nav_e2e_vla/train_nav_vla.py` and `work_nav_e2e_vla/orchard_train_nav_vla.sh` so that `N0` (`base Qwen3.5-9B`) and `N1` (`step-544`) train with **100% identical sharding, precision, and data hygiene** as `Spatial-V2 v1.1` (`work_nav_e2e_vla/orchard_nav_s2_launch.sh`): PyTorch FSDP2 FP32-master + BF16 compute autocast + 72/72 FP32 GatedDeltaNet protection + `--verify-cold-reload` + leak-free `EXCLUDE_SCENES` (`train_cal_dev` 5 scenes excluded by default).

## Scope & Files (DO NOT touch `spatial_v2/`, `spatial_v2_nav_bridge.py`, or `orchard_nav_s2_launch.sh` — currently under read-only Astra-6.2 audit!)
Allowed to edit/create:
1. `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/train_nav_vla.py`
2. `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/orchard_train_nav_vla.sh`
3. `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/test_nav_qwen35_fsdp2.py` (new unit + 2-rank CPU FSDP2 test file)

## Exact Requirements
1. **Inspect existing FSDP2 implementation for `spatial_v2` in `train_nav_vla.py` and `spatial_v2_nav_bridge.py` (read-only):**
   - Reuse the EXACT same FSDP2 mixed-precision policy (`param_dtype=torch.bfloat16, reduce_dtype=torch.float32`, FP32 master weights, BF16 compute autocast, protected FP32 GDN modules/params: `A_log`, `dt_bias`, `norm.weight`, `conv1d`, etc. — check how `SpatialV2NavPolicy` and `spatial_v2/train_stage2.py` protect all 72/72 GDN params under FSDP2!).
   - Extend `--sharding fsdp2` in `train_nav_vla.py` to support `--backbone-type qwen35` cleanly (without breaking `--backbone-type spatial_v2` or legacy `--deepspeed`).
   - Support `--verify-cold-reload` under FSDP2 for `qwen35` (export full FP32/BF16 consolidated weights cleanly on rank 0 via `get_model_state_dict(..., full_state_dict=True)` without deadlocks, re-enforce FP32 GDN, cold-reload into a fresh `Qwen35NavPolicy`, and assert `0.0` / `< 1e-6` parity).
   - Keep `trainable_scope=full` (ViT + LM layers `0..23` + head; layers `24..31` & `lm_head` frozen) and all v3 flags (`--factorized-stop-head`, `--subgoal-cond-move`, `--drop-prev-action`, `--proprio-mode none`, `quota=1,3,2,2`, `recovery_mix_frac=0.18`) untouched in semantics.
2. **Update `work_nav_e2e_vla/orchard_train_nav_vla.sh`:**
   - Default to `SHARDING="${SHARDING:-fsdp2}"` using `torchrun --nproc_per_node=$NGPUS --master_port=29527` (preserving legacy `SHARDING=deepspeed` opt-in behind an `if` branch).
   - Pass `--verify-cold-reload` when `SHARDING=fsdp2`.
   - Default `EXCLUDE_SCENES="${EXCLUDE_SCENES:-1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F}"` (leak-free `train_cal_dev` exclusion; allow explicit `EXCLUDE_SCENES=NONE` only if user overrides).
   - Export `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1`.
   - Verify `orchard_train_nav_vla.sh` stages cleanly on Orchard compute-node `/tmp` (never writing large artifacts to `/project/community/jjyeung`!) and uses `/project/community/jjyeung/45e92888780e/envs/e_sv/bin/python` (verify `orchard_train_nav_vla.sh` env path matches `orchard_nav_s2_launch.sh`).
   - Pass `bash -n /scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/orchard_train_nav_vla.sh`.
3. **Write & run `work_nav_e2e_vla/test_nav_qwen35_fsdp2.py` + regression check `test_nav_s2_bridge.py`:**
   - Test tiny `Qwen35NavPolicy` under 2-rank CPU `gloo` FSDP2:
     - All GDN params remain FP32 (`dtype == torch.float32`) before/after FSDP2 wrap and after an optimizer step.
     - 2-step FSDP2 training step succeeds with finite loss and nonzero gradients on trainable head + LM layers `0..max_tap-1` and zero grad on frozen layers.
     - Consolidated checkpoint export + cold-reload parity (`max_abs_diff == 0.0` or `< 1e-6`).
     - `EXCLUDE_SCENES` correctly filters out excluded scene IDs from the nav dataset.
   - Sync ONLY the 3 modified/created files in `work_nav_e2e_vla/` to `trinity-2-28.ib` via `.ib` tar pipe, and run BOTH `test_nav_qwen35_fsdp2.py` AND `test_nav_s2_bridge.py` on `trinity-2-28.ib` with `CUDA_VISIBLE_DEVICES=""` using `/scratch/jjyeung/envs/p1cpu/bin/python -m pytest -q`.
4. **Report back in <= 15 lines** with exact changed files, pytest results (both test suites), and `bash -n` status.

## Hard Constraints
- NEVER edit `spatial_v2/`, `work_nav_e2e_vla/spatial_v2_nav_bridge.py`, or `work_nav_e2e_vla/orchard_nav_s2_launch.sh`.
- NEVER run `rm`, `rmdir`, `unlink`, or any deletion command.
- NEVER run Git commands.
- NEVER touch GPUs on `trinity-2-28` (`CUDA_VISIBLE_DEVICES=""`).
