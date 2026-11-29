# Receipt: fix_vla_paired_single_forward (2026-11-29)

## Fix
- `work_vla_libero_s2/train_spatial_v2_libero.py`: `run_paired_vla_microstep` now makes ONE `train_engine(...)` call per microstep on the batch-stacked `[clean; aug]` inputs. Each FSDP2 unit therefore appears once in the autograd graph, and gradient checkpointing stays on.
  - `stack_clean_aug_batch`: each key with a `*_aug` partner (`rgb_qwen`, `rgb_da3`) stacks as `[k; k_aug]`. Every other `[B, ...]` key (`input_ids`, `attention_mask`, `prompt_attention_mask`, `timestamps`, `view_mask`, `proprio`, `gripper_vel`, targets, `vla_valid`, and any future `K_supplied`/`frame_indices`) stacks as `[k; k]`. The function raises on any non-`[B, ...]` tensor.
  - `split_action_distribution` slices every tensor field of `ActionDistributionOutput` into `[:n]` / `[n:]`.
  - Loss: `loss_model(2B) + 0.5*w_vla*P_head(aug, clean) + 0.5*P(aug, clean)`. This equals the old `0.5*(L_clean + L_aug_with_paired_dist_out) + 0.5*P`, because every in-model loss term is an equal-size batch mean. `P_head` uses `qwen_oft_head.cfg` weights and `P` uses `lambda_pair`/`lambda_contact`, as before.
  - `vla_valid` with some rows False: the model keeps `[m; m]` rows, so the code slices at `sum(m)`. The old two-forward path crashed on a shape mismatch in this case.
- Cross-batch audit (`spatial_v2/` read only, not edited): no BatchNorm/SyncBN. The only batch-wide branches are `view_mask.all()` and `vla_valid.any()/all()`, which are identical in both halves. The `rgb_space="auto"` min/max lives only in `forward_unified`, which training does not use. The aligner, the head and the LM are per-sample. Test 1 below confirms this numerically.

## Tests (`work_vla_libero_s2/test_vla_libero_s2.py`, 2 new)
- `test_paired_single_stacked_forward_matches_two_forward_losses_and_grads`, eval mode, B=3. Checks:
  - exactly 1 `policy.forward` and 1 `s2.forward` call;
  - stacked halves equal the separate clean/aug outputs within 1e-5;
  - `total_loss`, `l_action`, `l_contact`, `l_pair_cons` and `pair_act_l1` within 1e-5;
  - all parameter gradients within 1e-5 of scale;
  - `vla_valid` with some rows False matches the two-forward path run on only the valid rows;
  - no-pair mode makes 1 forward and gives `l_pair=0`.
- `test_two_rank_gloo_fsdp2_grad_ckpt_paired_microstep_backward` covers the 177309 setup: FP32 FSDP2 through `apply_libero_fsdp2_mixed_precision`, HF checkpointing on (33 modules), and 24 `linear_attn.in_proj_qkv` FSDP units. It runs 2 steps of `run_paired_vla_microstep` + `backward` + `opt.step` and passes in two modes:
  - Installed torch as is: passes.
  - With torch 2.6's `FSDPState._pre_forward` emulated (the `PRE_BACKWARD` early return without unshard): passes. In this mode the old two-forward path fails with the exact 177309 error, `aten.mm.default got mixed torch.Tensor and DTensor`, and the test asserts that failure.
  - Why emulate: the CPU envs run torch 2.11, where `_pre_forward` re-unshards in `PRE_BACKWARD` ("nested FSDP and multiple forward passes before backward"). torch 2.6 cannot test this on CPU: I installed `torch 2.6.0+cpu` at `2-28:/scratch/jjyeung/pydeps/torch26`, and even a 2-Linear nested `fully_shard` toy fails fwd+bwd there with an in-place version error. Diagnostics: `2-28:/scratch/jjyeung/fix_vla_paired_single_forward_20261129/{matrix_t26,diag_*}.log`, `diag_scripts/`.
- Existing tests are unchanged, apart from one docstring line. No existing test assumed two forwards.

## Pytest on trinity-2-28 (`CUDA_VISIBLE_DEVICES=""`)
- p1cpu (torch 2.11.0+cpu, transformers 5.12.1): 12 passed. tf530 (torch 2.11.0+cpu, transformers 5.3.0): 12 passed.
- Logs: `2-28:/scratch/jjyeung/fix_vla_paired_single_forward_20261129/{p1cpu,tf530}.log`.
- md5 is identical on 2-18 and 2-28: train `8742a5a57d687d03bc2b25bcd12d1e1c`, test `fa9a1f3a6de93d535277e68b00cf2874`. The other 4 files are unchanged.

## VRAM (not measured on GPU)
- The old path already kept both passes' checkpointed graphs alive until its single backward, so the saved-activation total is unchanged.
- The only increase is transient: the forward and recompute activations of one decoder layer now cover 2B rows instead of B.
- Launcher defaults are unchanged (`BATCH_SIZE=4`, `GRAD_ACCUM=4`; both env-overridable at `orchard_vla_libero_s2_launch.sh:41-42`). If peak VRAM is high, pass `BATCH_SIZE=2 GRAD_ACCUM=8`, which keeps the global batch at 64 on 4 GPUs.

## Tar and GCS
- `/scratch/jjyeung/fix_carbon_repack/vla_libero_s2_code_v1.tar.zst`: built as `.new`, `zstd -dc | tar -tf -` exited 0, then moved into place.
- The 6 members match the m6 tar except the 2 edited files. The old tar is kept as `*.prev_m7` (sha `80963f24…`), with a matching `.sha256.prev_m7`.
- New sha256: `3e7d2f4ec6b15005cef8e616ca15d9a7de2081f03691432c6b755c50bbb6d9b2`, 58581 bytes.
- Uploaded to `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst{,.sha256}` with `gcloud_orchard.sh`. Re-downloaded to `/tmp/verify_vla_tar_83586`: `sha256sum -c` OK and `tar -tf` exit 0.

## Not touched
`spatial_v2/` and `work_nav_e2e_vla/` and their tarballs, Orchard/Slurm, GPUs, Git, deletions.

## Next
Resubmit the smoke with a new `RUN_ID`. That run checks 20/20 steps, peak VRAM at B=4 (2B=8 stacked), and sec/step.
