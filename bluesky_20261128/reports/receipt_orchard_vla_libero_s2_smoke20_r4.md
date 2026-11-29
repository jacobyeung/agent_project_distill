# Receipt: Orchard Stage-4a LIBERO 20-step FSDP2 smoke r4 (job 177309) — FAILED, no retry

## Outcome
- `sacct`: `177309 FAILED 1:0`, elapsed `00:04:14`, node `orchard-community-3`, batch `MaxRSS 216685188K` (≈206.6 GiB of 512 GiB). Start 2026-11-29T13:46:00, end 13:50:14 (Orchard local time).
- Submitted once (dry run first) as `-J a15_vla2_sm4 --time=02:00:00`, `RUN_ID=s4_vla2_smoke20_r4`, `SUBSET=d5_s0`, `STEPS=20`. I did not touch `174491`/`174492` and did not launch Stage-2.
- Live-log mirror worked: `gs://cmu-gpucloud-jjyeung/orchard_live_logs/s4_vla2_smoke20_r4/job_177309.{out,err}`. Local copies are in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_s2_smoke20_r4/` (`job_177309.out`, `job_177309.err`, `sacct_177309.txt`).
- No outputs: `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r4/` matches no objects, so the export failed closed. There is no `run_summary.json`, `train_log.jsonl` or norm files.

## What passed
- Code tar sha256 check, `[preflight] OK` imports (`av`, torch 2.6.0+cu124, transformers 5.3.0).
- PyAV AV1 decode preflight on real Orchard data: `video decode OK episode_000006.mp4: (124, 256, 256, 3)`, with `d5_s0` at 50/50 episodes. The fix from checkpoint #36 works.
- Sealed bundle pull and cold load. `[LIBERO VLA Init] geo_to_base_mode=learned_se3 canonical_contact=True aligner_params=186651 sharding=fsdp2`. The FSDP2 FP32 `verify_fsdp2_fp32_policy` calls raised nothing, and NCCL came up.
- Training reached the first `backward()`. Zero steps completed.

## Root cause
All 4 ranks raised the same error in the first step's backward (`train_spatial_v2_libero.py:1027`):
`RuntimeError: aten.mm.default: got mixed torch.Tensor and DTensor` inside `linear_attn.in_proj_qkv`. The call stack is `torch/utils/checkpoint.py unpack_hook -> recompute_fn -> Qwen3.5 decoder layer -> linear_attn -> in_proj_qkv -> F.linear`.

The failure comes from three things together:
1. `run_paired_vla_microstep` calls `train_engine(...)` **twice** per microstep (clean view and the paired camera-augmented view, with `paired_dist_out` kept differentiable), then runs one `backward()`. Every decoder layer and every nested FSDP2 unit therefore runs twice in the autograd graph.
2. Non-reentrant HF gradient checkpointing is on for each decoder layer (`lm_text.gradient_checkpointing_enable()` in `load_spatial_v2_bundle_any`, since `--no_grad_ckpt` is not set).
3. `apply_fsdp2_mixed_precision` gives `linear_attn` children (`in_proj_*`, `out_proj`) their own `fully_shard` units. In torch 2.6, `FSDPState._pre_forward` (`_fsdp_state.py:226-229`) **skips the unshard when the unit is in `PRE_BACKWARD`** and relies on the pre-backward hook instead.

In backward, the augmented pass's layers run first. `in_proj_qkv`'s pre-backward hook sets its state to `PRE_BACKWARD`, and its post-backward step then reshards the parameters. Next, the clean pass's checkpoint recompute calls `in_proj_qkv` again. `_pre_forward` returns early because the state is still `PRE_BACKWARD`, so `F.linear` receives a sharded DTensor weight with a plain-tensor input, and the call fails. The CPU pytest (`10/10`) runs without multi-GPU FSDP2, checkpointing and paired views together, so it could not catch this.

## Fix options (not applied; no code edits made by this lane)
- **A (recommended):** stack the clean and augmented views along the batch dimension so each microstep runs one `train_engine` forward, then split the outputs for `l_pair`. Each FSDP unit then runs once in the graph, checkpointing stays on, and the memory profile is unchanged.
- **B:** a smoke with `--no_grad_ckpt` (no recompute, so the early return cannot hit a resharded weight). Activation memory roughly doubles on a 9B model; this needs a VRAM check and is a stopgap only.
- **C (diagnostic only):** a smoke with paired views turned off (`--no_paired_views`) to confirm the diagnosis. It drops `l_pair`.
- `reshard_after_forward=False` does **not** fix this, because post-backward still reshards before the second recompute.

## Not verified (blocked by the failure)
20/20 finite steps, sec/step, loss trend, `l_action`/`l_contact`/`l_pair`, peak VRAM, 10k-step ETA, `da3_metric_exported`, and the `vla_consolidated_bundle` export.
