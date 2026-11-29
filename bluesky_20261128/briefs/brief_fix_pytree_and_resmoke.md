# Lane: `spatial_v2_v11/fix_pytree_and_resmoke` — Fix PyTorch 2.6 `register_dataclass` Compat & Re-Run Orchard `4x H100` Stage-2 20-Step Smoke

## Context
Orchard smoke Job `177033` passed ALL staging (`<2.5 min`), pinned SHA-256 checks, import preflight, and `B0` `760/760` load (`base_vision_trainable_params=0`, `vision_lora_b_max_abs=0.0`), and failed ONLY at `spatial_v2/stage2_model.py:235`:
```text
ImportError: cannot import name 'register_dataclass' from 'torch.utils._pytree' (Orchard e_sv has torch==2.6.0+cu124)
```

## Exact Tasks
1. **Fix PyTorch 2.6 `_pytree` compatibility in `spatial_v2/` (and check `work_vla_libero_s2/`):**
   - Run `rg -n "register_dataclass" /scratch/jjyeung/orch_home_distill/spatial_v2 /scratch/jjyeung/orch_home_distill/work_vla_libero_s2` (do NOT edit `work_nav_e2e_vla/` — another lane is finishing there).
   - In `spatial_v2/stage2_model.py` (`_register_fsdp2_pytree_dataclasses` around line 235) and any hit in `work_vla_libero_s2/`: replace direct `from torch.utils._pytree import ..., register_dataclass, ...` with a clean PyTorch-2.6-safe helper using `register_pytree_node` over `[f.name for f in dataclasses.fields(dc_cls)]` (using `getattr(pytree, "register_dataclass", None)` if available, or pure `register_pytree_node` with flatten/unflatten/flatten_with_keys if supported, tested directly with `torch.utils._pytree.tree_flatten` / `tree_unflatten`!).
   - Also check `spatial_v2/` for any other PyTorch >= 2.7-only imports/APIs under FSDP2 (`stage2_model.py`, `train_stage2.py`, `native_slots.py`, `micro_grounder.py`) so we don't hit a second `torch==2.6.0` API snag!
   - Add a unit test in `spatial_v2/tests/test_spatial_v2_v1.py` verifying dataclass PyTree registration works cleanly even when `register_dataclass` is absent on `torch.utils._pytree`.
2. **Sync & Verify CPU Pytest on `trinity-2-28.ib`:**
   - Sync ONLY edited files to `trinity-2-28.ib` via `.ib` tar pipe.
   - Run targeted pytest on the new/FSDP2 tests + full `spatial_v2/tests/` (`CUDA_VISIBLE_DEVICES=""`, `/scratch/jjyeung/envs/p1cpu/bin/python -m pytest -q`) until 100% PASS (and `work_vla_libero_s2/test_vla_libero_s2.py` if edited).
3. **Repack & Upload `spatial_v2_code_v11.tar.zst` + `.sha256` to GCS:**
   - Pack `/scratch/jjyeung/orch_home_distill/spatial_v2` (excluding `__pycache__`, `*.pyc`, `runs`, `smoke_runs`, `.pytest_cache`) into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/spatial_v2_code_v11.tar.zst`, compute `.sha256`, and upload both to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
4. **Relaunch & Monitor Orchard `4x H100` Stage-2 20-Step Smoke (`a15_cot_aps2sm2`):**
   - Submit via Orchard IAP SSH (`/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`):
     `sbatch -J a15_cot_aps2sm2 -p advanced --gres=gpu:4 ...` with `STEPS=20 RUN_TAG=s2_v11_smoke20 GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_smoke20` (and keep `orchard_stage2_launch.sh` synced to `/project/community/jjyeung/spatial_v2_launch/orchard_stage2_launch.sh` if modified).
   - **Mandatory Monitoring Cadence (USER-RULING 2026-11-25):** Check BOTH Slurm liveness (`squeue`) AND log progress/steps landing every **1 minute** after launch/start (batched single SSH per check); two empty 1-min checks mean debug immediately; once training steps stably land, check every **5 minutes** with a status note each time, dropping back to 1 minute on any regression; two failed checks on one defect stop and report immediately.
5. **Verify ALL Smoke Admission Criteria & Write Receipt:**
   - Verify: all 20 optimizer steps complete with finite losses (`l_lm`, `l_geo`, `l_zhi`, `l_qmg`, `l_sf2`), positive stream joins across all 5 streams, peak allocated & reserved VRAM `< 72 GiB/rank` after AdamW state allocation, sec/step & ETA for 1,000 steps, bit-identical base ViT+merger SHA-256 at end, deadlock-free consolidated bundle export, isolated offline cold-reload `0.0` parity PASS, and verified GCS upload (`gcloud_orchard.sh storage ls -l gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_smoke20/`).
   - Write receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_s2_v11_smoke20_r2.md` and report back in <= 15 lines.

## Hard Constraints
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER edit `work_nav_e2e_vla/`.
- NEVER touch GPUs on `trinity-2-28` (`CUDA_VISIBLE_DEVICES=""`).
- NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`.
