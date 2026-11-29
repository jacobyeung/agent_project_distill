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
from torch.utils.data import DataLoader, DistributedSampler, Sampler, WeightedRandomSampler

from nav_dataset import (
    ACTION_NAMES,
    DEFAULT_SPLIT_MANIFEST,
    NUM_ACTIONS,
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
        is_no_decay = (
            p.ndim < 2
            or name.endswith(".bias")
            or "norm" in name
            or "A_log" in name
            or "dt_bias" in name
        )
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


def compute_action_class_weights(
    mode: str,
    dataset: object,
    weight_cap: float = 4.0,
) -> tuple[Optional[torch.Tensor], Optional[Dict[str, object]]]:
    """Compute optional per-class CE weights normalized so E[w_y] == 1.0 on training data."""
    m = (mode or "").strip().lower()
    if m in ("", "none", "off"):
        return None, None
    if m == "auto":
        counts_map = getattr(dataset, "index", {}).get("action_counts") if hasattr(dataset, "index") else None
        if counts_map is not None:
            cnts = [int(counts_map[name]) for name in ACTION_NAMES]
        else:
            cnts = [0] * NUM_ACTIONS
            n_probe = min(len(dataset), 2048)  # type: ignore[arg-type]
            for i in range(n_probe):
                a = int(dataset[i]["action_gt"])  # type: ignore[index]
                cnts[a] += 1
        total = max(sum(cnts), 1)
        max_c = max(max(cnts), 1)
        probs = [c / float(total) for c in cnts]
        raw_inv_sqrt = [math.sqrt(float(max_c) / float(max(c, 1))) for c in cnts]
        capped = [min(r, float(weight_cap)) for r in raw_inv_sqrt]
        expected_w = sum(p * w for p, w in zip(probs, capped))
        normed = [w / max(expected_w, 1e-8) for w in capped]
        eff_prior = [p * w for p, w in zip(probs, normed)]
        info: Dict[str, object] = {
            "mode": "auto_capped_inv_sqrt",
            "weight_cap": float(weight_cap),
            "action_names": list(ACTION_NAMES),
            "counts": {ACTION_NAMES[i]: int(cnts[i]) for i in range(NUM_ACTIONS)},
            "probs": {ACTION_NAMES[i]: round(probs[i], 6) for i in range(NUM_ACTIONS)},
            "raw_inv_sqrt": {ACTION_NAMES[i]: round(raw_inv_sqrt[i], 5) for i in range(NUM_ACTIONS)},
            "capped_rel_majority": {ACTION_NAMES[i]: round(capped[i], 5) for i in range(NUM_ACTIONS)},
            "weights": {ACTION_NAMES[i]: round(normed[i], 5) for i in range(NUM_ACTIONS)},
            "effective_prior": {ACTION_NAMES[i]: round(eff_prior[i], 5) for i in range(NUM_ACTIONS)},
        }
        return torch.tensor(normed, dtype=torch.float32), info
    parts = [float(x.strip()) for x in mode.split(",") if x.strip()]
    if len(parts) != NUM_ACTIONS:
        raise ValueError(f"--action-class-weights expects 'none', 'auto', or {NUM_ACTIONS} comma floats; got {mode!r}")
    info = {
        "mode": "explicit",
        "action_names": list(ACTION_NAMES),
        "weights": {ACTION_NAMES[i]: round(parts[i], 5) for i in range(NUM_ACTIONS)},
    }
    return torch.tensor(parts, dtype=torch.float32), info


def summarize_confusion(conf: np.ndarray) -> Dict[str, object]:
    """Summarize 4x4 confusion matrix `conf[gt, pred]` into overall + per-class recall/precision/F1."""
    total = int(conf.sum())
    correct = int(np.trace(conf))
    per_class: Dict[str, Dict[str, object]] = {}
    recalls: List[float] = []
    f1s: List[float] = []
    for i, name in enumerate(ACTION_NAMES):
        gt_n = int(conf[i, :].sum())
        pr_n = int(conf[:, i].sum())
        tp = int(conf[i, i])
        rec = (tp / float(gt_n)) if gt_n > 0 else None
        prec = (tp / float(pr_n)) if pr_n > 0 else None
        f1 = (
            (2.0 * prec * rec / (prec + rec))
            if (prec is not None and rec is not None and (prec + rec) > 0.0)
            else (0.0 if (gt_n > 0 or pr_n > 0) else None)
        )
        if rec is not None:
            recalls.append(rec)
        if f1 is not None:
            f1s.append(f1)
        per_class[name] = {
            "gt_count": gt_n,
            "pred_count": pr_n,
            "tp": tp,
            "gt_frac": round(gt_n / float(max(total, 1)), 5),
            "pred_frac": round(pr_n / float(max(total, 1)), 5),
            "recall": round(rec, 4) if rec is not None else None,
            "precision": round(prec, 4) if prec is not None else None,
            "f1": round(f1, 4) if f1 is not None else None,
        }
    return {
        "total_samples": total,
        "overall_acc": round(correct / float(max(total, 1)), 4),
        "macro_recall": round(float(np.mean(recalls)), 4) if recalls else None,
        "macro_f1": round(float(np.mean(f1s)), 4) if f1s else None,
        "per_class": per_class,
        "matrix_gt_by_pred": conf.tolist(),
    }


class BalancedQuotaStepSampler(Sampler[int]):
    """Exact per-step class-quota sampler (e.g., 1 STOP / 3 FWD / 2 LEFT / 2 RIGHT per 8-sample step).

    Supports optional mixing of train-only obstacle-recovery transitions into non-STOP slots
    and multi-rank deterministic streams (no duplicate batches across Orchard 4x H100 ranks).
    """

    def __init__(
        self,
        sample_actions: Sequence[int],
        sample_is_recovery: Sequence[bool],
        quota: Sequence[int],
        num_steps: int,
        step_samples_per_rank: int,
        recovery_mix_frac: float = 0.0,
        seed: int = 17,
        rank: int = 0,
    ) -> None:
        self.quota = [int(q) for q in quota]
        if len(self.quota) != NUM_ACTIONS or sum(self.quota) <= 0:
            raise ValueError(f"Expected 4 positive quota ints, got {self.quota}")
        q_sum = sum(self.quota)
        if step_samples_per_rank % q_sum != 0:
            raise ValueError(
                f"step_samples_per_rank={step_samples_per_rank} must be divisible by sum(quota)={q_sum}"
            )
        self.repeats_per_step = step_samples_per_rank // q_sum
        self.num_steps = int(num_steps)
        self.recovery_mix_frac = float(recovery_mix_frac)
        self.seed = int(seed)
        self.rank = int(rank)
        self.epoch = 0

        self.main_buckets: List[np.ndarray] = []
        self.rec_buckets: List[np.ndarray] = []
        acts_arr = np.asarray(sample_actions, dtype=np.int64)
        rec_arr = np.asarray(sample_is_recovery, dtype=np.bool_)
        for c in range(NUM_ACTIONS):
            main_idx = np.nonzero((acts_arr == c) & (~rec_arr))[0]
            rec_idx = np.nonzero((acts_arr == c) & rec_arr)[0]
            if self.quota[c] > 0 and len(main_idx) == 0 and len(rec_idx) == 0:
                raise RuntimeError(f"BalancedQuotaStepSampler: zero samples for action class {c} ({ACTION_NAMES[c]})")
            self.main_buckets.append(main_idx)
            self.rec_buckets.append(rec_idx)

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)

    def __len__(self) -> int:
        return self.num_steps * self.repeats_per_step * sum(self.quota)

    def __iter__(self):
        rng = np.random.default_rng(self.seed + self.rank * 1009 + self.epoch * 100003)
        indices: List[int] = []
        total_blocks = self.num_steps * self.repeats_per_step
        for _ in range(total_blocks):
            block: List[int] = []
            for c, q_c in enumerate(self.quota):
                main_b = self.main_buckets[c]
                rec_b = self.rec_buckets[c]
                for _k in range(q_c):
                    use_rec = (
                        c != 0
                        and len(rec_b) > 0
                        and (len(main_b) == 0 or float(rng.random()) < self.recovery_mix_frac)
                    )
                    pool = rec_b if use_rec else (main_b if len(main_b) > 0 else rec_b)
                    block.append(int(pool[int(rng.integers(0, len(pool)))]))
            rng.shuffle(block)
            indices.extend(block)
        return iter(indices)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Train native end-to-end R2R-CE Qwen3.5 / Spatial-V2 Navigation VLA policy.")
    ap.add_argument("--arm", type=str, default="N0", choices=["N0", "N1", "V2"])
    ap.add_argument("--backbone-type", type=str, default="qwen35", choices=["qwen35", "spatial_v2"])
    ap.add_argument("--init-ckpt", type=str, default="", help="Local Qwen3.5-9B / step-544 / Spatial-V2 directory")
    ap.add_argument(
        "--spatial-v2-bundle",
        type=str,
        default="",
        help="Sealed Spatial-V2 unified or consolidated bundle directory (uses SpatialV2NavPolicy + FactorizedNavActionHead)",
    )
    ap.add_argument("--shard-dir", type=str, default="", help="Rendered R2R-CE causal shard directory")
    ap.add_argument("--synthetic-data", action="store_true", help="Use SyntheticCausalNavDataset (unit tests only)")
    ap.add_argument("--split-manifest", type=Path, default=DEFAULT_SPLIT_MANIFEST)
    ap.add_argument("--out-dir", type=Path, required=True)

    ap.add_argument("--steps", type=int, default=2000)
    ap.add_argument("--batch-size", type=int, default=2)
    ap.add_argument("--grad-accum", type=int, default=4)
    ap.add_argument("--history-frames", type=int, default=8)
    ap.add_argument("--history-mode", type=str, default="uniform", choices=["uniform", "hybrid_4g4r"])
    ap.add_argument("--image-size", type=int, default=256)
    ap.add_argument("--head-dim", type=int, default=512)
    ap.add_argument("--head-num-heads", type=int, default=8)
    ap.add_argument("--head-num-layers", type=int, default=2)
    ap.add_argument("--aux-polar-weight", type=float, default=0.25)
    ap.add_argument("--no-aux-polar", action="store_true")
    ap.add_argument("--factorized-stop-head", action="store_true", help="Factorize p(STOP)=sigmoid(s) and 3-way move head")
    ap.add_argument("--subgoal-cond-move", action="store_true", help="Condition move/stop decoders on predicted aux_polar subgoal")
    ap.add_argument("--stop-threshold", type=float, default=0.5, help="Initial p(STOP) threshold stored in bundle config")
    ap.add_argument(
        "--balanced-batch-quota",
        type=str,
        default="",
        help="Optional exact per-step class quota 's,f,l,r' (e.g. '1,3,2,2'); disables double class-weighting",
    )
    ap.add_argument("--recovery-shard-dir", type=str, default="", help="Optional train-only wall-recovery shard directory")
    ap.add_argument("--recovery-mix-frac", type=float, default=0.18, help="Fraction of non-STOP balanced slots drawn from recovery shards")
    ap.add_argument("--exclude-scenes", type=str, default="", help="Optional comma-separated train scenes held out for calibration dev")
    ap.add_argument(
        "--action-class-weights",
        type=str,
        default="none",
        help="Optional per-class CE weights: 'none', 'auto' (capped inv-sqrt freq), or 4 comma floats",
    )
    ap.add_argument("--action-weight-cap", type=float, default=4.0, help="Max ratio vs majority class for --action-class-weights auto")
    ap.add_argument(
        "--drop-prev-action",
        action="store_true",
        help="Mask proprio[..., 4:8] (prev_action_onehot) to 0 in train & rollout to prevent causal-confusion absorbing traps",
    )
    ap.add_argument(
        "--proprio-mode",
        type=str,
        default="none",
        choices=["none", "heading_only", "full"],
        help="Admissible proprioception mode: 'none' (default, zero simulator state), 'heading_only' (drop dx/dz), or 'full'",
    )
    ap.add_argument(
        "--drop-sim-xy",
        action="store_true",
        help="Drop simulator dx_start/dz_start (downgrades --proprio-mode full -> heading_only; keeps 'none' as 'none')",
    )
    ap.add_argument(
        "--stop-oversample-prob",
        type=float,
        default=0.0,
        help="If >0 (e.g. 0.10), oversample STOP steps to target sampling probability without distorting turn vs forward ratios",
    )
    ap.add_argument("--trainable-scope", type=str, default="full", choices=["full", "top_taps", "head_only"])
    ap.add_argument("--gradient-checkpointing", action="store_true")
    ap.add_argument("--lm-lr", type=float, default=2e-5)
    ap.add_argument("--frontend-lr", type=float, default=5e-5, help="Spatial-V2 Arm C frontend learning rate")
    ap.add_argument("--head-lr", type=float, default=2e-4)
    ap.add_argument("--weight-decay", type=float, default=0.01)
    ap.add_argument("--warmup-steps", type=int, default=50)
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--num-workers", type=int, default=2)
    ap.add_argument("--seed", type=int, default=17)
    ap.add_argument("--save-every", type=int, default=500)
    ap.add_argument("--verify-cold-reload", action="store_true")
    ap.add_argument("--tiny", action="store_true")

    # Spatial-V2 FSDP2 + serving options (ignored for legacy N0/N1)
    ap.add_argument("--sharding", type=str, default="none", choices=["none", "fsdp2"])
    ap.add_argument(
        "--fast-deltanet-backend",
        type=str,
        default="reference",
        choices=["reference", "solve_triangular", "triton_fwdsub"],
    )
    ap.add_argument("--action-exit-layer", type=int, default=24, help="Inference early-exit layer stored in Spatial-V2 bundle")
    ap.add_argument("--init-spatial-gate", type=float, default=0.1, help="Initial spatial_gate when attaching FactorizedNavActionHead")

    # DeepSpeed ZeRO-3 integration for Orchard 4x H100 (N0/N1)
    ap.add_argument("--deepspeed", type=str, default="", help="Path to DeepSpeed ZeRO-3 JSON config")
    ap.add_argument("--local_rank", type=int, default=-1)
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    use_s2_bridge = bool(args.spatial_v2_bundle) or (args.backbone_type == "spatial_v2")
    if args.spatial_v2_bundle:
        args.backbone_type = "spatial_v2"
        if not args.init_ckpt:
            args.init_ckpt = args.spatial_v2_bundle
    if not args.tiny and not args.init_ckpt and not args.spatial_v2_bundle:
        raise ValueError("Must pass --init-ckpt or --spatial-v2-bundle (or --tiny for unit tests).")
    if args.sharding == "fsdp2" and args.deepspeed:
        raise ValueError("Cannot combine --sharding fsdp2 with --deepspeed.")
    if use_s2_bridge and args.fast_deltanet_backend == "triton_fwdsub":
        raise ValueError("--fast-deltanet-backend triton_fwdsub is inference-only; use 'reference' or 'solve_triangular' for training.")

    use_ds = bool(args.deepspeed)
    use_fsdp2 = args.sharding == "fsdp2"

    rank = int(os.environ.get("RANK", "0"))
    world_size = int(os.environ.get("WORLD_SIZE", "1"))
    local_rank = int(os.environ.get("LOCAL_RANK", str(max(args.local_rank, 0))))
    is_main = rank == 0
    is_dist = world_size > 1
    initialized_dist_here = False

    seed_everything(args.seed)

    if torch.cuda.is_available():
        torch.cuda.set_device(local_rank if is_dist else 0)
        device = torch.device("cuda", local_rank if is_dist else 0)
    else:
        device = torch.device("cpu")

    if use_ds:
        import deepspeed

        deepspeed.init_distributed()
    elif is_dist and not dist.is_initialized():
        backend = "nccl" if torch.cuda.is_available() else "gloo"
        dist.init_process_group(backend=backend)
        initialized_dist_here = True

    args.out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Build dataset with hard scene-leakage exclusion guard
    need_action_labels = bool(args.balanced_batch_quota or args.stop_oversample_prob > 0.0 or args.recovery_shard_dir)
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
        extra_excluded = {s.strip().casefold() for s in args.exclude_scenes.split(",") if s.strip()}
        # Filter out held-out train_cal_dev scenes via allowed_scenes while keeping eval splits strictly blocked
        idx_raw = json.loads((Path(args.shard_dir) / "index.json").read_text(encoding="utf-8"))
        all_shard_scenes = sorted({str(ep["scene"]) for ep in idx_raw["episodes"]})
        allowed_scenes = [s for s in all_shard_scenes if s.casefold() not in extra_excluded] if extra_excluded else None
        extra_dirs = [args.recovery_shard_dir] if args.recovery_shard_dir else None
        dataset = R2RCETrajectoryDataset(
            shard_dir=args.shard_dir,
            history_frames=args.history_frames,
            image_size=args.image_size,
            history_mode=args.history_mode,
            allowed_scenes=allowed_scenes,
            blocked_scenes=blocked_scenes,
            extra_shard_dirs=extra_dirs,
            load_action_labels=need_action_labels,
        )
        dataset_scenes = sorted({ep["scene"] for ep in dataset.episodes})

    action_class_weights_t, action_class_weights_info = compute_action_class_weights(
        args.action_class_weights,
        dataset,
        weight_cap=args.action_weight_cap,
    )
    if args.balanced_batch_quota and action_class_weights_t is not None:
        raise ValueError("Do not combine --balanced-batch-quota with --action-class-weights (avoid double reweighting).")
    if action_class_weights_t is not None:
        action_class_weights_t = action_class_weights_t.to(device=device, dtype=torch.float32)

    gen = torch.Generator()
    gen.manual_seed(args.seed + rank * 1009)
    stop_oversample_info: Optional[Dict[str, object]] = None
    balanced_quota_info: Optional[Dict[str, object]] = None

    if args.balanced_batch_quota:
        quota = [int(x.strip()) for x in args.balanced_batch_quota.split(",") if x.strip()]
        if hasattr(dataset, "sample_actions") and len(dataset.sample_actions) == len(dataset):
            s_actions = dataset.sample_actions
            s_rec = dataset.sample_is_recovery
        else:
            s_actions = [int(dataset[i]["action_gt"]) for i in range(len(dataset))]
            s_rec = [False] * len(dataset)
        sampler = BalancedQuotaStepSampler(
            sample_actions=s_actions,
            sample_is_recovery=s_rec,
            quota=quota,
            num_steps=args.steps + 2,
            step_samples_per_rank=args.batch_size * args.grad_accum,
            recovery_mix_frac=args.recovery_mix_frac if args.recovery_shard_dir else 0.0,
            seed=args.seed,
            rank=rank,
        )
        balanced_quota_info = {
            "quota": {ACTION_NAMES[i]: int(quota[i]) for i in range(NUM_ACTIONS)},
            "recovery_shard_dir": args.recovery_shard_dir or None,
            "recovery_mix_frac": float(args.recovery_mix_frac) if args.recovery_shard_dir else 0.0,
            "main_bucket_sizes": {ACTION_NAMES[i]: int(len(sampler.main_buckets[i])) for i in range(NUM_ACTIONS)},
            "recovery_bucket_sizes": {ACTION_NAMES[i]: int(len(sampler.rec_buckets[i])) for i in range(NUM_ACTIONS)},
        }
    elif args.stop_oversample_prob > 0.0:
        p_target = float(args.stop_oversample_prob)
        if not (0.0 < p_target < 0.5):
            raise ValueError(f"--stop-oversample-prob must be in (0, 0.5), got {p_target}")
        if hasattr(dataset, "sample_actions") and len(dataset.sample_actions) == len(dataset):
            is_stop = np.asarray(dataset.sample_actions, dtype=np.int64) == 0
        else:
            is_stop = np.array([int(dataset[i]["action_gt"]) == 0 for i in range(len(dataset))], dtype=np.bool_)
        n_stop = int(is_stop.sum())
        n_other = int(len(is_stop) - n_stop)
        if n_stop > 0 and n_other > 0:
            w_stop = p_target / float(n_stop)
            w_other = (1.0 - p_target) / float(n_other)
            sample_w = np.where(is_stop, w_stop, w_other)
            num_draw = max(len(dataset) // max(world_size, 1), args.batch_size * args.grad_accum)
            sampler = WeightedRandomSampler(
                weights=torch.from_numpy(sample_w.astype(np.float64)),
                num_samples=num_draw,
                replacement=True,
                generator=gen,
            )
            stop_oversample_info = {
                "target_stop_prob": p_target,
                "natural_stop_prob": round(n_stop / float(len(is_stop)), 6),
                "n_stop_samples": n_stop,
                "n_total_samples": int(len(is_stop)),
                "effective_stop_boost": round((w_stop / w_other), 3),
            }
        else:
            sampler = DistributedSampler(dataset, num_replicas=world_size, rank=rank, shuffle=True, seed=args.seed) if world_size > 1 else None
    else:
        sampler = DistributedSampler(dataset, num_replicas=world_size, rank=rank, shuffle=True, seed=args.seed) if world_size > 1 else None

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

    # 2. Build policy from frozen-lineage base checkpoint (`N0`, `N1`) or sealed `Spatial-V2` bundle (`V2`)
    effective_proprio_mode = args.proprio_mode
    if args.drop_sim_xy and effective_proprio_mode == "full":
        effective_proprio_mode = "heading_only"

    if use_s2_bridge:
        from spatial_v2_nav_bridge import SpatialV2NavConfig, SpatialV2NavPolicy

        effective_proprio_mode = "none"
        args.factorized_stop_head = True
        args.subgoal_cond_move = True
        args.drop_prev_action = True
        # Under FSDP2, load FP32 master weights so MixedPrecisionPolicy(param_dtype=bf16) keeps exact AdamW updates!
        param_dtype = torch.float32 if (use_fsdp2 or not torch.cuda.is_available()) else torch.bfloat16
        s2_bundle_src = args.spatial_v2_bundle or args.init_ckpt
        s2_cfg = SpatialV2NavConfig(
            arm_name=args.arm,
            spatial_v2_bundle=s2_bundle_src,
            history_frames=args.history_frames,
            history_mode=args.history_mode,
            image_size=args.image_size,
            proprio_mode="none",
            drop_prev_action=True,
            factorized_stop_head=True,
            subgoal_cond_move=True,
            native_spatial_conditioning=True,
            use_aux_polar=not args.no_aux_polar,
            aux_polar_weight=0.0 if args.no_aux_polar else args.aux_polar_weight,
            stop_threshold=args.stop_threshold,
            action_exit_layer=args.action_exit_layer,
            fast_deltanet_backend=args.fast_deltanet_backend,
            detach_backbone=False,
            tiny=args.tiny,
        )
        policy, _s2_meta = SpatialV2NavPolicy.from_sealed_bundle(
            bundle_dir=s2_bundle_src,
            cfg=s2_cfg,
            device="cpu" if use_fsdp2 else device,
            param_dtype=param_dtype,
            gradient_checkpointing=args.gradient_checkpointing,
            init_spatial_gate=args.init_spatial_gate,
            offline=True,
            verify_sha256=True,
        )
        param_counts = policy.set_trainable_scope(args.trainable_scope)
        policy.enforce_gated_deltanet_fp32()
        fp32_count, _ = policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)
        if use_fsdp2:
            if not is_dist and not dist.is_initialized():
                raise RuntimeError("--sharding fsdp2 requires distributed launch (torchrun with WORLD_SIZE >= 1).")
            if device.type == "cuda":
                policy.to(device=device)
            policy.apply_fsdp2()
        else:
            policy.to(device=device)
            policy.enforce_gated_deltanet_fp32()
        # Apply per-rank RNG offset ONLY after identical model construction & FSDP2 sharding
        seed_everything(args.seed + rank)
        param_groups = policy.build_optimizer_param_groups(
            lm_lr=args.lm_lr,
            frontend_lr=args.frontend_lr,
            head_lr=args.head_lr,
            weight_decay=args.weight_decay,
        )
        ds_engine = None
        optimizer = torch.optim.AdamW(param_groups, betas=(0.9, 0.95), eps=1e-8)
    else:
        seed_everything(args.seed + rank)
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
            history_mode=args.history_mode,
            detach_backbone=False,
            stop_at_max_tap=True,
            drop_prev_action=args.drop_prev_action,
            proprio_mode=effective_proprio_mode,
            factorized_stop_head=args.factorized_stop_head,
            subgoal_cond_move=args.subgoal_cond_move,
            stop_threshold=args.stop_threshold,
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
                    "spatial_v2_bundle": args.spatial_v2_bundle or None,
                    "init_ckpt": args.init_ckpt,
                    "sharding": args.sharding,
                    "trainable_scope": args.trainable_scope,
                    "total_params": param_counts["total_params"],
                    "trainable_params": param_counts["trainable_params"],
                    "gated_deltanet_fp32_count": fp32_count,
                    "dataset_samples": len(dataset),
                    "dataset_scenes": len(dataset_scenes),
                    "history_mode": args.history_mode,
                    "drop_prev_action": bool(args.drop_prev_action),
                    "proprio_mode": effective_proprio_mode,
                    "factorized_stop_head": bool(args.factorized_stop_head),
                    "subgoal_cond_move": bool(args.subgoal_cond_move),
                    "action_exit_layer": args.action_exit_layer if use_s2_bridge else None,
                    "fast_deltanet_backend": args.fast_deltanet_backend if use_s2_bridge else None,
                    "balanced_quota": balanced_quota_info,
                    "stop_oversample": stop_oversample_info,
                    "action_class_weights": action_class_weights_info,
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
    conf_all = np.zeros((NUM_ACTIONS, NUM_ACTIONS), dtype=np.int64)
    conf_last_q = np.zeros((NUM_ACTIONS, NUM_ACTIONS), dtype=np.int64)
    conf_win = np.zeros((NUM_ACTIONS, NUM_ACTIONS), dtype=np.int64)
    last_q_start = int(0.75 * args.steps)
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
        step_gt_counts = [0] * NUM_ACTIONS
        step_pred_counts = [0] * NUM_ACTIONS

        for micro in range(args.grad_accum):
            try:
                batch = next(data_iter)
            except StopIteration:
                epoch += 1
                if sampler is not None and hasattr(sampler, "set_epoch"):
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
                    action_class_weights=action_class_weights_t,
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
                        action_class_weights=action_class_weights_t,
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

            if args.factorized_stop_head and out.get("stop_logit") is not None and out.get("move_logits") is not None:
                stop_p = torch.sigmoid(out["stop_logit"].detach().float().cpu())
                move_p = 1 + out["move_logits"].detach().argmax(dim=-1).cpu()
                preds = torch.where(stop_p >= float(args.stop_threshold), torch.zeros_like(move_p), move_p)
            else:
                preds = out["action_logits"].detach().argmax(dim=-1).cpu()
            targets = batch["action_gt"].cpu()
            for gt_i, pr_i in zip(targets.tolist(), preds.tolist()):
                conf_all[gt_i, pr_i] += 1
                conf_win[gt_i, pr_i] += 1
                if step > last_q_start:
                    conf_last_q[gt_i, pr_i] += 1
                step_gt_counts[gt_i] += 1
                step_pred_counts[pr_i] += 1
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
            pre_step_checksums = policy.s2.snapshot_subsystem_checksums() if use_s2_bridge else None
            optimizer.step()
            if use_s2_bridge:
                policy.s2.optimizer_steps = step
                assert pre_step_checksums is not None
                policy.s2.record_trained_subsystems_delta(pre_step_checksums, is_dist=is_dist, device=device)
            if not use_fsdp2:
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
            "gt_counts": step_gt_counts,
            "pred_counts": step_pred_counts,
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
            if step % 50 == 0 or step == args.steps:
                win_sum = summarize_confusion(conf_win)
                print(
                    f"[window_confusion step={step}] " + json.dumps(win_sum),
                    flush=True,
                )
                conf_win.fill(0)

    # 4. Export consolidated offline single-checkpoint bundle
    final_bundle_dir = args.out_dir / "final_bundle"
    bundle_manifest: Optional[dict] = None
    if use_s2_bridge:
        bundle_manifest = policy.export_consolidated_bundle(
            final_bundle_dir,
            metrics=step_logs[-1] if step_logs else {},
            is_dist=is_dist,
            sharding=args.sharding,
            rank=rank,
            extra_metadata={
                "arm": args.arm,
                "steps": args.steps,
                "trainable_scope": args.trainable_scope,
                "final_loss": step_logs[-1]["loss"] if step_logs else None,
            },
            optimizer_steps=args.steps,
        )
        if dist.is_initialized():
            dist.barrier()
    elif ds_engine is not None:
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
        if use_s2_bridge and use_fsdp2:
            # Under FSDP2, verify isolated offline cold reload cleanly on rank 0 without collective skew
            from spatial_v2_nav_bridge import SpatialV2NavPolicy

            probe_batch = nav_collate_fn([dataset[0]])
            reload_dtype = torch.bfloat16 if device.type == "cuda" else torch.float32
            reloaded, rel_meta = SpatialV2NavPolicy.load_bundle(
                final_bundle_dir,
                device="cpu",
                param_dtype=torch.float32,
                offline=True,
                verify_sha256=True,
            )
            reloaded.eval()
            with torch.no_grad():
                rel_out = reloaded(
                    rgb_history=probe_batch["rgb_history"],
                    frame_mask=probe_batch["frame_mask"],
                    instructions=probe_batch["instructions"],
                    proprio=probe_batch["proprio"],
                )
            rel_logits = rel_out["action_logits"].detach().float().cpu()
            cold_reload_receipt = {
                "passed": bool(torch.isfinite(rel_logits).all().item()),
                "verified_fp32_count": int(rel_meta["verified_fp32_count"]),
                "offline_cold_reload_only": True,
                "rel_logits": rel_logits[0].tolist(),
                "reload_dtype_note": str(reload_dtype),
            }
            del reloaded
            if not cold_reload_receipt["passed"]:
                raise RuntimeError(f"Cold-reload finiteness check failed: {cold_reload_receipt}")
        else:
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

            if use_s2_bridge:
                from spatial_v2_nav_bridge import SpatialV2NavPolicy

                reloaded, rel_meta = SpatialV2NavPolicy.load_bundle(
                    final_bundle_dir,
                    device=device,
                    param_dtype=param_dtype,
                    offline=True,
                    verify_sha256=True,
                )
            else:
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
        per_class_all = summarize_confusion(conf_all)
        per_class_last_q = summarize_confusion(conf_last_q)
        summary = {
            "status": "TRAIN_COMPLETE",
            "arm": args.arm,
            "backbone_type": args.backbone_type,
            "spatial_v2_bundle": args.spatial_v2_bundle or None,
            "init_ckpt": args.init_ckpt,
            "sharding": args.sharding,
            "trainable_scope": args.trainable_scope,
            "steps": args.steps,
            "batch_size": args.batch_size,
            "grad_accum": args.grad_accum,
            "global_batch_size": args.batch_size * args.grad_accum * world_size,
            "lm_lr": args.lm_lr,
            "frontend_lr": args.frontend_lr if use_s2_bridge else None,
            "head_lr": args.head_lr,
            "aux_polar_weight": 0.0 if args.no_aux_polar else args.aux_polar_weight,
            "history_mode": args.history_mode,
            "drop_prev_action": bool(args.drop_prev_action),
            "proprio_mode": effective_proprio_mode,
            "factorized_stop_head": bool(args.factorized_stop_head),
            "subgoal_cond_move": bool(args.subgoal_cond_move),
            "stop_threshold": float(args.stop_threshold),
            "action_exit_layer": args.action_exit_layer if use_s2_bridge else None,
            "fast_deltanet_backend": args.fast_deltanet_backend if use_s2_bridge else None,
            "balanced_quota": balanced_quota_info,
            "stop_oversample": stop_oversample_info,
            "action_class_weights": action_class_weights_info,
            "seed": args.seed,
            "nonfinite_steps": nonfinite_steps,
            "total_params": param_counts["total_params"],
            "trainable_params": param_counts["trainable_params"],
            "gated_deltanet_fp32_count": fp32_count,
            "weights_vram_gib": round(weights_vram_gib, 3),
            "peak_vram_gib": max((r["peak_vram_gib"] for r in step_logs), default=0.0),
            "mean_step_s": round(float(np.mean([r["step_s"] for r in step_logs])), 3) if step_logs else 0.0,
            "first_loss": step_logs[0]["loss"] if step_logs else None,
            "final_loss": step_logs[-1]["loss"] if step_logs else None,
            "last_quarter_mean_loss": round(float(np.mean([r["loss"] for r in step_logs[last_q_start:]])), 5)
            if step_logs[last_q_start:]
            else None,
            "last_quarter_mean_action_loss": round(
                float(np.mean([r["action_loss"] for r in step_logs[last_q_start:]])), 5
            )
            if step_logs[last_q_start:]
            else None,
            "last_quarter_mean_polar_loss": round(
                float(np.mean([r["polar_loss"] for r in step_logs[last_q_start:]])), 5
            )
            if step_logs[last_q_start:]
            else None,
            "per_class_metrics_all": per_class_all,
            "per_class_metrics_last_quarter": per_class_last_q,
            "elapsed_s": round(time.time() - t_train_start, 2),
            "bundle_dir": str(final_bundle_dir),
            "bundle_sha256": bundle_manifest.get("weights_sha256") if bundle_manifest else None,
            "bundle_bytes": bundle_manifest.get("weights_bytes") if bundle_manifest else None,
            "cold_reload_receipt": cold_reload_receipt,
        }
        (args.out_dir / "run_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        (args.out_dir / "TRAIN_COMPLETE").write_text("ok\n", encoding="utf-8")
        print("[TRAIN_COMPLETE] " + json.dumps(summary, indent=2), flush=True)

    if initialized_dist_here and dist.is_initialized():
        dist.barrier()
        dist.destroy_process_group()


if __name__ == "__main__":
    main()
