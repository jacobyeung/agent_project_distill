# Lane: `spatial_v2_v11/fix_vla_paired_single_forward` — Single Stacked Forward for Paired Clean+Aug VLA Microstep (`torch 2.6` FSDP2 + Gradient Checkpointing)

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_vla_libero_s2_smoke20_r4.md`.
Orchard `JOB 177309` passed live logs, PyAV AV1 decode on real `d5_s0` video (`episode_000006.mp4: (124, 256, 256, 3)`), 43 GB Stage-3 bundle load, and `torch 2.6` FSDP2 FP32 wrap (`canonical_contact=True`, `geo_to_base=learned_se3`, `MaxRSS 206.6/512 GiB`), then hit a `torch 2.6` FSDP2 + gradient-checkpointing backward error on step 1:
`RuntimeError: aten.mm.default: got mixed torch.Tensor and DTensor` inside `linear_attn.in_proj_qkv` because `run_paired_vla_microstep` ran TWO forward passes (`clean`, then `aug`) before ONE `backward()`.

## Exact Tasks (ZERO Touch to `spatial_v2/` or `work_nav_e2e_vla/`, ZERO Orchard Jobs, ZERO Git, ZERO Deletions!)
1. **Refactor `run_paired_vla_microstep` (in `work_vla_libero_s2/train_spatial_v2_libero.py` / `geo_to_base.py`) to run ONE single forward pass on the batch-concatenated `[clean; aug]` inputs:**
   - Inspect `run_paired_vla_microstep` and its callers in `work_vla_libero_s2/`.
   - When paired views are active (`aug` view present), concatenate every batch tensor (`rgb_da3`, `rgb_qwen`, `input_ids`, `attention_mask`, `frame_indices`, `timestamps`, `view_mask`, `proprio`, `K_supplied`, etc.) along dim `0` (`[B, ...]` + `[B, ...]` -> `[2*B, ...]`), run **ONE single `model(...)` forward call**, and slice every output (`pred_actions`, `contact_pred`, `r_target`, `geo_feats`, etc.) back into `clean = out[:B]` and `aug = out[B:]` to compute the EXACT same `l_action`, `l_contact`, and `l_pair` loss!
   - Double-check there are ZERO cross-batch operations (e.g., BatchNorm or batch-wide reductions inside forward) so `[clean; aug]` single-forward is mathematically identical to separate clean & aug forwards!
   - Also check `work_vla_libero_s2/test_vla_libero_s2.py` to make sure no existing test assumes `model.forward` is called twice per paired step (update cleanly if needed!).
   - Also check if `BATCH_SIZE=4` with `2*B=8` could exceed `80 GiB` H100 VRAM during backward: verify the math or make sure `BATCH_SIZE` / `GRAD_ACCUM` remain cleanly configurable via launcher env vars (default `BATCH_SIZE=2, GRAD_ACCUM=8` still gives exact global batch `64 = 4 GPUs x 2 x 8`, OR keep `BATCH_SIZE=4` if we want to measure at `4` — keep launcher defaults unchanged unless needed, we can pass `BATCH_SIZE=2 GRAD_ACCUM=8` if VRAM is high!).
2. **Add 2 unit tests in `work_vla_libero_s2/test_vla_libero_s2.py`:**
   - **Parity test:** Verify the single stacked `[clean; aug]` forward produces identical `l_action`, `l_contact`, `l_pair`, and total loss (within `1e-5` FP32) as computing clean and aug separately in eval mode, while invoking `model.forward` **exactly ONCE** per microstep!
   - **2-rank FSDP2 + gradient-checkpointing paired-step test (Gloo CPU):** Verify `run_paired_vla_microstep` + `.backward()` succeeds cleanly under FSDP2 with gradient checkpointing enabled (reproducing the exact `177309` setup!).
3. **Sync to `trinity-2-28.ib` & Run Dual-Env CPU Pytest:**
   - Sync edited `work_vla_libero_s2/` files to `trinity-2-28.ib:/scratch/jjyeung/orch_home_distill/work_vla_libero_s2/` (verify `md5sum`).
   - Run `work_vla_libero_s2/test_vla_libero_s2.py` (`CUDA_VISIBLE_DEVICES=""`) under BOTH `p1cpu` (`5.12.1`) and `tf530` (`5.3.0`).
4. **Cleanly Rebuild, Verify (`zstd -dc | tar -tf -`), & Upload `vla_libero_s2_code_v1.tar.zst` + `.sha256`:**
   - **NEVER pipe `2>&1` into `zstd` or `tar`!** Write to `.new`, verify `zstd -dc ... | tar -tf -` exits `0`, `cp -n` old tar to `*.prev_m7`, `mv` `.new` into place, compute `.sha256`, upload to `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst{,.sha256}` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, AND re-download to `/tmp/verify_vla_tar_$$` to verify `sha256sum -c` AND `zstd -dc | tar -tf -`!
5. Write a concise receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_vla_paired_single_forward.md` and report back in `<= 12` lines.

## Hard Constraints
- **DO NOT touch `spatial_v2/` or `work_nav_e2e_vla/` or their GCS tarballs.**
- **ZERO Orchard/Slurm submissions, ZERO GPU use on `2-28`, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
