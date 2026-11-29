# Lane: `spatial_v2_v11/fix_tf53_and_resmoke` — Fix `transformers==5.3.0` `create_causal_mask(cache_position=...)` & Pass Orchard `4x H100` 20-Step Smoke

## Context
Orchard smoke Job `177048` (`a15_cot_aps2sm2`) passed ALL staging (`< 2.5 min`), pinned SHA-256 checks, import preflight, `B0` `760/760` tensor load (`base_vision_trainable=0`, `vision_lora_b_max_abs=0.0`), complete `v5` (`31/31` depth + `28/28` pose) & `QMG` grounder-only load, all 5 stream joins (`233 K1`, `5476 E05`, `208 QMG / 6437 rows`, `120 Hab`, `400 Dyn4D`), FSDP2 sharding, and NCCL init — and failed ONLY on step-1 `forward()` at `spatial_v2/stage2_model.py:2913`:
```text
TypeError: create_causal_mask() missing 1 required positional argument: 'cache_position'
```
(Orchard `e_sv` runs `torch==2.6.0+cu124` + `transformers==5.3.0`.)

## Exact Tasks
1. **Audit ALL `transformers==5.3.0` & `torch==2.6.0` API signatures DIRECTLY in Orchard `e_sv` Python first!**
   - Run ONE batched SSH call to Orchard (`/project/community/jjyeung/45e92888780e/envs/e_sv/bin/python`) inspecting `inspect.signature` of:
     - `transformers.masking_utils.create_causal_mask`
     - `transformers.models.qwen3_5.modeling_qwen3_5` (`Qwen3_5TextModel.forward`, `Qwen3_5DecoderLayer.forward`, `Qwen3_5GatedDeltaNet.forward`, `Qwen3_5RotaryEmbedding.forward`, `Qwen3_5VisionModel.forward`)
     - `torch.distributed.checkpoint.state_dict.get_model_state_dict`, `torch.distributed.fsdp.fully_shard`
   - Also grep `create_causal_mask` across `spatial_v2/` (and report if any call exists in `work_nav_e2e_vla/` or `work_vla_libero_s2/`, without editing those dirs yet).
   - Check every `spatial_v2/` call site (`stage2_model.py`, `fast_deltanet.py`, `train_stage2.py`, `micro_grounder.py`, `native_slots.py`) against those exact Orchard `e_sv` `torch 2.6.0` + `transformers 5.3.0` signatures so we hit **ZERO** further API mismatches during forward, backward, AdamW step, FSDP2 export, or cold reload!
2. **Fix `create_causal_mask` (`cache_position=...`) + any other `transformers 5.3.0` / `torch 2.6.0` mismatch + `e05_matched_scenes` receipt bug:**
   - Pass explicit `cache_position=torch.arange(seq_len, device=inputs_embeds.device, dtype=torch.long)` (and verify exact `kwargs` accepted by `transformers 5.3.0`'s `create_causal_mask`!) at `stage2_model.py:2913` and any other call site.
   - Check why `[Stage-2 Join Receipt]` printed `"e05_matched_rows": 5476, "e05_matched_scenes": 0` — fix the scene count calculation if it's a receipt key bug, OR confirm whether E05 rows actually joined to K1 scenes during training (CRITICAL: verify K1 captures actually receive E05 LM supervision during real training and `e05_matched_scenes > 0`!).
   - Run a quick 1-shot **CPU forward+backward+export smoke inside Orchard `e_sv` Python** (on login node? NO—lightweight 1-layer tiny check OR verify `create_causal_mask` call directly in `e_sv` Python with dummy tensors, `< 2 s` CPU!).
3. **Sync to `trinity-2-28.ib` & Run FULL `spatial_v2/tests/` CPU Pytest (`100% PASS`):**
   - Add a unit test asserting `create_causal_mask` always receives explicit `cache_position`.
   - Sync edited `spatial_v2/` files to `trinity-2-28.ib` via `.ib` tar pipe and run `/scratch/jjyeung/envs/p1cpu/bin/python -m pytest -q /scratch/jjyeung/orch_home_distill/spatial_v2/tests/` (`CUDA_VISIBLE_DEVICES=""`) until 100% PASS.
4. **Repack & Upload `spatial_v2_code_v11.tar.zst` + `.sha256` -> Launch & Babysit Orchard `4x H100` 20-Step Smoke (`a15_cot_aps2sm3`):**
   - Pack `/scratch/jjyeung/orch_home_distill/spatial_v2` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/spatial_v2_code_v11.tar.zst`, compute `.sha256`, upload both to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/` using `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - Submit `sbatch -J a15_cot_aps2sm3 ...` with `STEPS=20 RUN_TAG=s2_v11_smoke20 GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_smoke20` on `advanced` (`4x H100`).
   - **Mandatory Monitoring Cadence (USER-RULING 2026-11-25):** Check BOTH Slurm liveness (`squeue`) AND log progress/steps landing every **1 minute** after launch/start (single batched SSH per check); two empty 1-min checks mean debug immediately; once training steps stably land, check every **5 minutes** with a status note each time, dropping back to 1 minute on any regression; two failed checks on one defect stop and report immediately.
5. **Verify ALL Smoke Admission Criteria & Write Receipt:**
   - Verify: all 20 optimizer steps complete with finite losses (`l_lm`, `l_geo`, `l_zhi`, `l_qmg`, `l_sf2`), `e05_matched_scenes > 0` (confirming real E05 QA supervision joins!), peak allocated AND reserved VRAM `< 72 GiB/rank` across all 4 H100s after AdamW state allocation, measured `sec/step` & ETA for `1,000` steps, bit-identical base ViT+merger SHA-256 at end, deadlock-free consolidated bundle export, isolated offline cold-reload `0.0` parity PASS, and verified GCS upload (`gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_smoke20/`).
   - Write receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_s2_v11_smoke20_r3.md` and report back in <= 15 lines.

## Hard Constraints
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER edit `work_nav_e2e_vla/` or `work_vla_libero_s2/`.
- NEVER touch GPUs on `trinity-2-28` (`CUDA_VISIBLE_DEVICES=""`).
- NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`.
