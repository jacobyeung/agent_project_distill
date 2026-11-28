"""End-to-End R2R-CE Navigation VLA Trainer (Single-GPU 2-28 Smoke & Orchard 4x H100 DeepSpeed ZeRO-3).

Trains `Qwen35NavPolicy` (`N0` base Qwen3.5-9B, `N1` step-544, or `V2` Spatial-V2)
directly on strictly causal teacher-forced `R2R-CE` `train_10pct_s0` RGB trajectories
using native action CE + optional auxiliary polar subgoal Huber loss.

Zero external geometry/depth/click-solver processes. Enforces strict `fp32` on all 48
Qwen3.5 `GatedDeltaNet` (`linear_attn.{A_log, norm.weight}`) tensors and exports one
self-contained offline policy bundle verified by cold reload.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import time
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import torch
import torch.distributed as dist
from torch.utils.data import DataLoader, DistributedSampler

from nav_dataset import (
    DEFAULT_SPLIT_MANIFEST,
    R2RCETrajectoryDataset,
    SyntheticCausalNavDataset,
    nav_collate_fn,
)
from nav_policy import (
    DEFAULT_TAP_LAYERS,
    EXPECTED_DELTANET_FP32_COUNT,
    NavPolicyConfig,
    Qwen35NavPolicy,
    load_nav_policy_bundle,
    save_nav_policy_bundle,
)


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def get_blocked_eval_scenes(manifest_path: Path) -> List[str]:
    if not manifest_path.is_file():
        return []
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    blocked = set()
    for key in ("val_unseen_full", "val_unseen_600_s0", "rand100", "test"):
        if key in m.get("splits", {}):
            blocked.update(m["splits"][key].get("scene_ids", []))
    return sorted(blocked)


def build_optimizer_param_groups(
    policy: Qwen35NavPolicy,
    lm_lr: float,
    head_lr: float,
    weight_decay: float,
) -> List[Dict[str, object]]:
    head_ids = {id(p) for p in policy.nav_head.parameters()}
    lm_decay, lm_nodecay, head_decay, head_nodecay = [], [], [], []
    for name, p in policy.named_parameters():
        if not p.requires_grad:
            continue
        is_no_decay = p.ndim < 2 or name.endswith(".bias") or "norm" in name or "A_log" in name
        if id(p) in head_ids:
            (head_nodecay if is_no_decay else head_decay).append(p)
        else:
            (lm_nodecay if is_no_decay else lm_decay).append(p)

    groups: List[Dict[str, object]] = []
    if lm_decay:
        groups.append({"params": lm_decay, "lr": lm_lr, "weight_decay": weight_decay})
    if lm_nodecay:
        groups.append({"params": lm_nodecay, "lr": lm_lr, "weight_decay": 0.0})
    if head_decay:
        groups.append({"params": head_decay, "lr": head_lr, "weight_decay": weight_decay})
    if head_nodecay:
        groups.append({"params": head_nodecay, "lr": head_lr, "weight_decay": 0.0})
    return groups


def cosine_lr_multiplier(step: int, warmup_steps: int, total_steps: int, min_ratio: float = 0.05) -> float:
    if warmup_steps > 0 and step < warmup_steps:
        return float(step + 1) / float(warmup_steps)
    progress = float(step - warmup_steps) / float(max(total_steps - warmup_steps, 1))
    progress = min(max(progress, 0.0), 1.0)
    return min_ratio + 0.5 * (1.0 - min_ratio) * (1.0 + math.cos(math.pi * progress))


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Train native end-to-end R2R-CE Qwen3.5 Navigation VLA policy.")
    ap.add_argument("--arm", type=str, default="N0", choices=["N0", "N1", "V2"])
    ap.add_argument("--backbone-type", type=str, default="qwen35", choices=["qwen35", "spatial_v2"])
    ap.add_argument("--init-ckpt", type=str, required=True, help="Local Qwen3.5-9B / step-544 / Spatial-V2 directory")
    ap.add_argument("--shard-dir", type=str, default="", help="Rendered R2R-CE causal shard directory")
    ap.add_argument("--synthetic-data", action="store_true", help="Use SyntheticCausalNavDataset (unit tests only)")
    ap.add_argument("--split-manifest", type=Path, default=DEFAULT_SPLIT_MANIFEST)
    ap.add_argument("--out-dir", type=Path, required=True)

    ap.add_argument("--steps", type=int, default=2000)
    ap.add_argument("--batch-size", type=int, default=2)
    ap.add_argument("--grad-accum", type=int, default=4)
    ap.add_argument("--history-frames", type=int, default=8)
    ap.add_argument("--image-size", type=int, default=256)
    ap.add_argument("--head-dim", type=int, default=512)
    ap.add_argument("--head-num-heads", type=int, default=8)
    ap.add_argument("--head-num-layers", type=int, default=2)
    ap.add_argument("--aux-polar-weight", type=float, default=0.25)
    ap.add_argument("--no-aux-polar", action="store_true")
    ap.add_argument("--trainable-scope", type=str, default="full", choices=["full", "top_taps", "head_only"])
    ap.add_argument("--gradient-checkpointing", action="store_true")
    ap.add_argument("--lm-lr", type=float, default=2e-5)
    ap.add_argument("--head-lr", type=float, default=2e-4)
    ap.add_argument("--weight-decay", type=float, default=0.01)
    ap.add_argument("--warmup-steps", type=int, default=50)
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--num-workers", type=int, default=2)
    ap.add_argument("--seed", type=int, default=17)
    ap.add_argument("--save-every", type=int, default=500)
    ap.add_argument("--verify-cold-reload", action="store_true")
    ap.add_argument("--tiny", action="store_true")

    # DeepSpeed ZeRO-3 integration for Orchard 4x H100
    ap.add_argument("--deepspeed", type=str, default="", help="Path to DeepSpeed ZeRO-3 JSON config")
    ap.add_argument("--local_rank", type=int, default=-1)
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    use_ds = bool(args.deepspeed)

    rank = int(os.environ.get("RANK", "0"))
    world_size = int(os.environ.get("WORLD_SIZE", "1"))
    local_rank = int(os.environ.get("LOCAL_RANK", str(max(args.local_rank, 0))))
    is_main = rank == 0

    seed_everything(args.seed + rank)

    if torch.cuda.is_available():
        torch.cuda.set_device(local_rank if world_size > 1 else 0)
        device = torch.device("cuda", local_rank if world_size > 1 else 0)
    else:
        device = torch.device("cpu")

    if use_ds:
        import deepspeed

        deepspeed.init_distributed()

    args.out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Build dataset with hard scene-leakage exclusion guard
    if args.synthetic_data:
        dataset = SyntheticCausalNavDataset(
            num_samples=max(64, args.steps * args.batch_size * args.grad_accum),
            history_frames=args.history_frames,
            image_size=args.image_size,
            seed=args.seed,
        )
        dataset_scenes = ["synthetic_scene"]
    else:
        if not args.shard_dir:
            raise ValueError("Must pass --shard-dir for real R2R-CE training (or --synthetic-data for tests).")
        blocked_scenes = get_blocked_eval_scenes(args.split_manifest)
        dataset = R2RCETrajectoryDataset(
            shard_dir=args.shard_dir,
            history_frames=args.history_frames,
            image_size=args.image_size,
            blocked_scenes=blocked_scenes,
        )
        dataset_scenes = sorted({ep["scene"] for ep in dataset.episodes})

    sampler = DistributedSampler(dataset, num_replicas=world_size, rank=rank, shuffle=True, seed=args.seed) if world_size > 1 else None
    gen = torch.Generator()
    gen.manual_seed(args.seed + rank)
    loader = DataLoader(
        dataset,
        batch_size=args.batch_size,
        shuffle=(sampler is None),
        sampler=sampler,
        num_workers=args.num_workers,
        collate_fn=nav_collate_fn,
        drop_last=True,
        pin_memory=torch.cuda.is_available(),
        generator=gen if sampler is None else None,
    )

    # 2. Build policy from frozen-lineage base checkpoint (`N0`, `N1`, or `V2`)
    param_dtype = torch.bfloat16 if torch.cuda.is_available() else torch.float32
    cfg = NavPolicyConfig(
        backbone_type=args.backbone_type,
        arm_name=args.arm,
        init_ckpt=args.init_ckpt,
        tap_layers=DEFAULT_TAP_LAYERS,
        head_dim=args.head_dim,
        head_num_heads=args.head_num_heads,
        head_num_layers=args.head_num_layers,
        use_aux_polar=not args.no_aux_polar,
        aux_polar_weight=0.0 if args.no_aux_polar else args.aux_polar_weight,
        image_size=args.image_size,
        history_frames=args.history_frames,
        detach_backbone=False,
        stop_at_max_tap=True,
        tiny=args.tiny,
    )
    policy = Qwen35NavPolicy.from_backbone(
        cfg=cfg,
        param_dtype=param_dtype,
        gradient_checkpointing=args.gradient_checkpointing,
    )
    param_counts = policy.set_trainable_scope(args.trainable_scope)
    policy.enforce_gated_deltanet_fp32()
    fp32_count, _ = policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)

    param_groups = build_optimizer_param_groups(
        policy, lm_lr=args.lm_lr, head_lr=args.head_lr, weight_decay=args.weight_decay
    )

    ds_engine = None
    optimizer = None
    if use_ds:
        import deepspeed

        ds_cfg = json.loads(Path(args.deepspeed).read_text(encoding="utf-8"))
        ds_cfg["train_micro_batch_size_per_gpu"] = args.batch_size
        ds_cfg["gradient_accumulation_steps"] = args.grad_accum
        ds_cfg["train_batch_size"] = args.batch_size * args.grad_accum * world_size
        ds_cfg["gradient_clipping"] = args.grad_clip
        optimizer = torch.optim.AdamW(param_groups, betas=(0.9, 0.95), eps=1e-8)
        ds_engine, optimizer, _, _ = deepspeed.initialize(
            model=policy,
            optimizer=optimizer,
            config=ds_cfg,
        )
    else:
        policy.to(device=device)
        policy.enforce_gated_deltanet_fp32()
        optimizer = torch.optim.AdamW(param_groups, betas=(0.9, 0.95), eps=1e-8)

    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats(device)
        weights_vram_gib = torch.cuda.memory_allocated(device) / (1024.0**3)
    else:
        weights_vram_gib = 0.0

    metrics_path = args.out_dir / "metrics.jsonl"
    base_lrs = [float(g["lr"]) for g in optimizer.param_groups]

    if is_main:
        print(
            json.dumps(
                {
                    "event": "train_start",
                    "arm": args.arm,
                    "backbone_type": args.backbone_type,
                    "init_ckpt": args.init_ckpt,
                    "trainable_scope": args.trainable_scope,
                    "total_params": param_counts["total_params"],
                    "trainable_params": param_counts["trainable_params"],
                    "gated_deltanet_fp32_count": fp32_count,
                    "dataset_samples": len(dataset),
                    "dataset_scenes": len(dataset_scenes),
                    "weights_vram_gib": round(weights_vram_gib, 3),
                    "deepspeed": bool(use_ds),
                    "world_size": world_size,
                }
            ),
            flush=True,
        )

    # 3. Training loop
    policy.train()
    if ds_engine is not None:
        ds_engine.train()

    data_iter = iter(loader)
    epoch = 0
    step_logs: List[dict] = []
    nonfinite_steps = 0
    t_train_start = time.time()

    for step in range(1, args.steps + 1):
        t_step = time.time()
        lr_mult = cosine_lr_multiplier(step - 1, args.warmup_steps, args.steps)
        for g, blr in zip(optimizer.param_groups, base_lrs):
            g["lr"] = blr * lr_mult

        if ds_engine is None:
            optimizer.zero_grad(set_to_none=True)

        acc_loss = 0.0
        acc_act_loss = 0.0
        acc_pol_loss = 0.0
        acc_correct = 0
        acc_total = 0

        for micro in range(args.grad_accum):
            try:
                batch = next(data_iter)
            except StopIteration:
                epoch += 1
                if sampler is not None:
                    sampler.set_epoch(epoch)
                data_iter = iter(loader)
                batch = next(data_iter)

            if ds_engine is not None:
                out = ds_engine(
                    rgb_history=batch["rgb_history"],
                    frame_mask=batch["frame_mask"],
                    instructions=batch["instructions"],
                    proprio=batch["proprio"],
                    action_gt=batch["action_gt"],
                    aux_polar_gt=batch["aux_polar_gt"],
                    polar_valid=batch["polar_valid"],
                )
                loss = out["loss"]
                ds_engine.backward(loss)
                ds_engine.step()
            else:
                with torch.autocast(
                    device_type=device.type,
                    dtype=torch.bfloat16,
                    enabled=(device.type == "cuda"),
                ):
                    out = policy(
                        rgb_history=batch["rgb_history"],
                        frame_mask=batch["frame_mask"],
                        instructions=batch["instructions"],
                        proprio=batch["proprio"],
                        action_gt=batch["action_gt"],
                        aux_polar_gt=batch["aux_polar_gt"],
                        polar_valid=batch["polar_valid"],
                    )
                    loss = out["loss"]
                (loss / float(args.grad_accum)).backward()

            loss_val = float(loss.detach().float().item())
            act_val = float(out["action_loss"].detach().float().item())
            pol_val = float(out["polar_loss"].detach().float().item())
            if not (math.isfinite(loss_val) and math.isfinite(act_val) and math.isfinite(pol_val)):
                nonfinite_steps += 1
                raise RuntimeError(
                    f"Non-finite loss detected at step={step} micro={micro}: "
                    f"loss={loss_val}, act={act_val}, polar={pol_val}"
                )

            preds = out["action_logits"].detach().argmax(dim=-1).cpu()
            targets = batch["action_gt"].cpu()
            acc_correct += int((preds == targets).sum().item())
            acc_total += int(targets.numel())
            acc_loss += loss_val / float(args.grad_accum)
            acc_act_loss += act_val / float(args.grad_accum)
            acc_pol_loss += pol_val / float(args.grad_accum)

        if ds_engine is None:
            grad_norm = float(
                torch.nn.utils.clip_grad_norm_(
                    [p for p in policy.parameters() if p.requires_grad and p.grad is not None],
                    args.grad_clip,
                ).item()
            )
            if not math.isfinite(grad_norm):
                nonfinite_steps += 1
                raise RuntimeError(f"Non-finite grad_norm={grad_norm} at step={step}")
            optimizer.step()
            policy.enforce_gated_deltanet_fp32()
        else:
            grad_norm = float(ds_engine.get_global_grad_norm() or 0.0)

        dt_step = time.time() - t_step
        peak_vram_gib = torch.cuda.max_memory_allocated(device) / (1024.0**3) if torch.cuda.is_available() else 0.0
        rec = {
            "step": step,
            "loss": round(acc_loss, 5),
            "action_loss": round(acc_act_loss, 5),
            "polar_loss": round(acc_pol_loss, 5),
            "train_acc": round(acc_correct / max(acc_total, 1), 4),
            "grad_norm": round(grad_norm, 4),
            "lr_head": optimizer.param_groups[-1]["lr"],
            "step_s": round(dt_step, 3),
            "peak_vram_gib": round(peak_vram_gib, 3),
        }
        step_logs.append(rec)
        if is_main:
            with metrics_path.open("a", encoding="utf-8") as mf:
                mf.write(json.dumps(rec) + "\n")
            print(f"[step {step}/{args.steps}] " + json.dumps(rec), flush=True)

    # 4. Export consolidated offline single-checkpoint bundle
    final_bundle_dir = args.out_dir / "final_bundle"
    bundle_manifest: Optional[dict] = None
    if ds_engine is not None:
        state_dict_16 = ds_engine._zero3_consolidated_16bit_state_dict()
        if is_main and state_dict_16 is not None:
            # Load consolidated weights into CPU copy for clean single-bundle export with fp32 DeltaNet
            policy_cpu = Qwen35NavPolicy.from_backbone(
                cfg=cfg,
                param_dtype=torch.bfloat16,
                gradient_checkpointing=False,
            )
            policy_cpu.load_state_dict(state_dict_16, strict=True)
            policy_cpu.enforce_gated_deltanet_fp32()
            bundle_manifest = save_nav_policy_bundle(
                policy_cpu,
                final_bundle_dir,
                extra_meta={
                    "arm": args.arm,
                    "steps": args.steps,
                    "final_loss": step_logs[-1]["loss"] if step_logs else None,
                },
            )
        if dist.is_initialized():
            dist.barrier()
    else:
        policy.enforce_gated_deltanet_fp32()
        policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)
        bundle_manifest = save_nav_policy_bundle(
            policy,
            final_bundle_dir,
            extra_meta={
                "arm": args.arm,
                "steps": args.steps,
                "trainable_scope": args.trainable_scope,
                "final_loss": step_logs[-1]["loss"] if step_logs else None,
            },
        )

    # 5. Optional post-export cold-reload numerical parity check (verifies 0-teacher offline reload)
    cold_reload_receipt: Optional[dict] = None
    if is_main and args.verify_cold_reload and ds_engine is None:
        policy.eval()
        probe_batch = nav_collate_fn([dataset[0]])
        with torch.no_grad(), torch.autocast(
            device_type=device.type,
            dtype=torch.bfloat16,
            enabled=(device.type == "cuda"),
        ):
            ref_out = policy(
                rgb_history=probe_batch["rgb_history"],
                frame_mask=probe_batch["frame_mask"],
                instructions=probe_batch["instructions"],
                proprio=probe_batch["proprio"],
            )
        ref_logits = ref_out["action_logits"].detach().float().cpu()
        ref_polar = ref_out["aux_polar"].detach().float().cpu() if ref_out["aux_polar"] is not None else None

        # Free live training model before cold reload to prove cold start & keep VRAM low
        del optimizer
        del policy
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

        reloaded, rel_meta = load_nav_policy_bundle(final_bundle_dir, device=device, param_dtype=param_dtype)
        reloaded.eval()
        with torch.no_grad(), torch.autocast(
            device_type=device.type,
            dtype=torch.bfloat16,
            enabled=(device.type == "cuda"),
        ):
            rel_out = reloaded(
                rgb_history=probe_batch["rgb_history"],
                frame_mask=probe_batch["frame_mask"],
                instructions=probe_batch["instructions"],
                proprio=probe_batch["proprio"],
            )
        rel_logits = rel_out["action_logits"].detach().float().cpu()
        rel_polar = rel_out["aux_polar"].detach().float().cpu() if rel_out["aux_polar"] is not None else None
        logits_max_diff = float((ref_logits - rel_logits).abs().max().item())
        polar_max_diff = (
            float((ref_polar - rel_polar).abs().max().item())
            if (ref_polar is not None and rel_polar is not None)
            else 0.0
        )
        cold_reload_receipt = {
            "passed": logits_max_diff <= 1e-2 and polar_max_diff <= 1e-2,
            "verified_fp32_count": int(rel_meta["verified_fp32_count"]),
            "logits_max_abs_diff": logits_max_diff,
            "polar_max_abs_diff": polar_max_diff,
            "ref_logits": ref_logits[0].tolist(),
            "rel_logits": rel_logits[0].tolist(),
        }
        if not cold_reload_receipt["passed"]:
            raise RuntimeError(f"Cold-reload parity check failed: {cold_reload_receipt}")

    if is_main:
        summary = {
            "status": "TRAIN_COMPLETE",
            "arm": args.arm,
            "backbone_type": args.backbone_type,
            "init_ckpt": args.init_ckpt,
            "trainable_scope": args.trainable_scope,
            "steps": args.steps,
            "global_batch_size": args.batch_size * args.grad_accum * world_size,
            "nonfinite_steps": nonfinite_steps,
            "total_params": param_counts["total_params"],
            "trainable_params": param_counts["trainable_params"],
            "gated_deltanet_fp32_count": fp32_count,
            "weights_vram_gib": round(weights_vram_gib, 3),
            "peak_vram_gib": max((r["peak_vram_gib"] for r in step_logs), default=0.0),
            "mean_step_s": round(float(np.mean([r["step_s"] for r in step_logs])), 3) if step_logs else 0.0,
            "first_loss": step_logs[0]["loss"] if step_logs else None,
            "final_loss": step_logs[-1]["loss"] if step_logs else None,
            "elapsed_s": round(time.time() - t_train_start, 2),
            "bundle_dir": str(final_bundle_dir),
            "bundle_sha256": bundle_manifest["weights_sha256"] if bundle_manifest else None,
            "bundle_bytes": bundle_manifest["weights_bytes"] if bundle_manifest else None,
            "cold_reload_receipt": cold_reload_receipt,
        }
        (args.out_dir / "run_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        (args.out_dir / "TRAIN_COMPLETE").write_text("ok\n", encoding="utf-8")
        print("[TRAIN_COMPLETE] " + json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
