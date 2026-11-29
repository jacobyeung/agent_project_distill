# Receipt: Orchard `4x H100` Stage-2 v1.1 20-Step Smoke (`s2_v11_smoke20`)

- **Verdict:** **FAIL** (PyTorch `2.6.0+cu124` compatibility bug in `spatial_v2/stage2_model.py:235` before step 1)
- **Lane:** `spatial_v2_v11/orchard_s2_smoke`
- **Timestamp (UTC):** `2026-11-29T12:49:58Z`
- **Slurm Job:** `JOB_ID=177033` (`a15_cot_aps2sm`, `advanced` / `adv_4gpu_qos`, `orchard-community-0`, `FAILED`, `ExitCode 1:0`, elapsed `00:03:19`)
- **Logs (Orchard):**
  - `/project/community/jjyeung/spatial_v2_launch/logs/a15_cot_aps2sm_177033.out`
  - `/project/community/jjyeung/spatial_v2_launch/logs/a15_cot_aps2sm_177033.err`
- **Code Archive (GCS):** `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst` (`405,577` B, SHA-256 `bdca444ea5cf8503dce3b003b131913ba4857bc006316d404b532b35d6c29312`)
- **Target GCS Output URI:** `gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_smoke20` (not reached)

## Exact Failure Cause
- **File:line:** `/scratch/jjyeung/orch_home_distill/spatial_v2/stage2_model.py:235` (called from `apply_fsdp2_mixed_precision()` at `stage2_model.py:346` <- `train_stage2.py:144` <- `train_stage2.py:1069`)
- **Error:**
  ```text
  File "/tmp/a15_s2_177033/stage/code/spatial_v2/stage2_model.py", line 235, in _register_fsdp2_pytree_dataclasses
      from torch.utils._pytree import SUPPORTED_NODES, register_dataclass, register_pytree_node
  ImportError: cannot import name 'register_dataclass' from 'torch.utils._pytree' (/project/community/jjyeung/45e92888780e/envs/e_sv/lib/python3.10/site-packages/torch/utils/_pytree.py)
  ```
- **Root Cause & Fix:** Orchard's pinned `e_sv` environment runs `torch==2.6.0+cu124`, where `torch.utils._pytree` does not export `register_dataclass` (only `SUPPORTED_NODES` and `register_pytree_node`). Replace `register_dataclass(dc_cls)` at `stage2_model.py:235,256` with `register_pytree_node` over `dataclasses.fields(dc_cls)` (or a `getattr(..., "register_dataclass", None)` fallback). `rg` confirmed no other `register_dataclass` call sites exist in `spatial_v2/`.

## Verified Pre-Failure Stages (All Passed in `177033`)
1. **Node `/tmp` & GCS Staging (`< 2.5 min`, `5.9T` free `/tmp`):**
   - `spatial_v2_code_v11.tar.zst`, `da3_src.tar.zst`, `da3_deps.tar.zst`, `da3_nested_weights.tar` (`da3/model.safetensors`), `k1_stage2_bundle.tar`, `e05_v2_all_verified.jsonl`, `stage1b_mask_targets.tar.zst`, `hab_multifov_train.tar.zst`, and Dyn4D `shard00` + `shard01` (teachers + RGB inputs) all staged cleanly (`0.7–2.5 GiB/s`).
2. **Pinned Checkpoint Digests:**
   - `arm_c_v5_ckpt_best.pt`: SHA-256 `b79d4eee8f88b083a18fc5a1a66410d41560c6cf7c355631a07a09a21e221c7f` (PASS)
   - `qmg_ab640_best_ckpt.pt`: SHA-256 `4cf2282b505ae6b6ed565000eb4ed128e0fd129ec9943a28ad7a1b4abb106182` (PASS)
3. **Import Preflight:** `torch=2.6.0+cu124`, `transformers=5.3.0`, `addict`, `depth_anything_3`, `spatial_v2.train_stage2`, `fully_shard` (PASS).
4. **Pre-VLA `B0` Snapshot & Step-0 Vision Check:**
   - Copied `c202236235762e1c871ad0ccb60c8ee5ba337b9a` and loaded `760/760` tensors across all 4 ranks.
   - `base_vision_tensor_count=333`, `base_vision_total_params=456010480`, `base_vision_trainable_params=0`, `vision_lora_trainable_params=857088`, `vision_lora_b_count=10`, `vision_lora_b_max_abs=0.0`, `base_vision_sha256=f8f79e0e67270d3d47afa7ddaa0b62d45676693cf4810738384da0c1c64987ed`.

## Criteria Not Reached
- Stream join counts, 20-step loss/VRAM/sec-per-step metrics, consolidated bundle export, offline cold-reload parity, and GCS output upload were not reached because training aborted during FSDP2 setup before step 1.
