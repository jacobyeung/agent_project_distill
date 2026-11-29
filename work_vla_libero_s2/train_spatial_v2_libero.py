#!/usr/bin/env python3
"""Single-Checkpoint End-to-End Spatial-V2 Stage-4 LIBERO-Spatial VLA Fine-Tuning Trainer.

Capabilities:
  1. Cold-loads ANY sealed Spatial-V2 bundle (`SpatialV2.load_unified_bundle` OR
     `cold_load_consolidated_bundle`) with ZERO external tools/detectors at inference.
  2. Cleanly upgrades a QA-sealed bundle (`vla_head_mode == "none"`) by attaching
     `QwenOFTHead` + `CanonicalContactHead` (`r_target = p_target^base - p_gripper^base`)
     in-place without mutating `spatial_v2/` source files.
  3. Trains with paired clean + camera-augmented views (`paired_dist_out` consistency loss
     `lambda_pair=0.35`, offline demo proprio contact loss `lambda_contact=0.50`, ZERO `.detach()`).
  4. Preserves all `72/72` `fp32` `GatedDeltaNet` (`linear_attn.{A_log, dt_bias, norm.weight}`),
     rotary `inv_freq`/`original_inv_freq`, native FP32 geometry heads, and `CanonicalContactHead`
     FP32 invariants across `--sharding {fsdp2, ddp, none}` (reusing `apply_fsdp2_mixed_precision`).
  5. Logs decomposed per-step losses (`l_action`, `l_contact`, `l_pair_cons`, `tgt_err_cm`),
     tracks `trained_subsystems`, and exports a 100% self-contained single-checkpoint deployment
     bundle via `export_consolidated_bundle` (plus `action_norm.json` & `proprio_norm.json`).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import torch
import torch.distributed as dist
import torch.nn as nn
import torch.nn.functional as F
from torch.nn.parallel import DistributedDataParallel as DDP
from torch.utils.data import DataLoader, DistributedSampler

ROOT = Path("/scratch/jjyeung/orch_home_distill")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from libero_contact_dataset import (
    DEFAULT_LOCAL_WHERE_FRAMES,
    ActionNormStats,
    LiberoContactDataset,
    SyntheticLiberoContactDataset,
    collate_libero_contact_batch,
)
from spatial_v2.config import SpatialV2UnifiedConfig, VLAActionHeadConfig
from spatial_v2.stage2_model import (
    SpatialV2,
    SpatialV2Stage2Model,
    apply_fsdp2_mixed_precision,
    collect_all_fp32_protected_manifest,
    verify_gated_deltanet_fp32,
)
from spatial_v2.train_stage2 import (
    StatelessLowMemAdamW,
    cold_load_consolidated_bundle,
    cosine_lr_multiplier,
    export_consolidated_bundle,
)
from spatial_v2.vla_expert import ActionDistributionOutput, QwenOFTHead


# ---------------------------------------------------------------------------
# Bundle Loading, QA -> VLA Head Attachment, & FP32 Protection Verification
# ---------------------------------------------------------------------------


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def expected_deltanet_fp32_count(model: nn.Module) -> int:
    lm_text = getattr(getattr(getattr(model, "lm", None), "model", None), "language_model", None)
    if lm_text is not None and hasattr(lm_text, "layers"):
        return 3 * sum(1 for lyr in lm_text.layers if getattr(lyr, "linear_attn", None) is not None)
    return 72


def verify_all_vla_fp32_invariants(
    model: SpatialV2Stage2Model,
    check_canonical_head_fp32: bool = True,
) -> Dict[str, Any]:
    """Verify GatedDeltaNet (`72/72` on 9B), rotary inv_freq, geometry heads, and CanonicalContactHead FP32."""
    exp_cnt = expected_deltanet_fp32_count(model)
    cnt, names = verify_gated_deltanet_fp32(
        model,
        expected_count=exp_cnt,
        check_rotary_buffers=True,
        check_geometry_heads=True,
    )
    canon_bad: List[str] = []
    canon_cnt = 0
    if check_canonical_head_fp32 and model.qwen_oft_head is not None and model.qwen_oft_head.canonical_contact is not None:
        for k, p in model.qwen_oft_head.canonical_contact.named_parameters():
            canon_cnt += 1
            if p.dtype != torch.float32:
                canon_bad.append(f"{k}={p.dtype}")
        if canon_bad:
            raise RuntimeError(f"CanonicalContactHead fp32 invariant violated on {len(canon_bad)} params: {canon_bad[:6]}")
    return {
        "deltanet_fp32_count": cnt,
        "deltanet_expected": exp_cnt,
        "canonical_contact_fp32_params": canon_cnt,
        "sample_keys": names[:4],
    }


def load_spatial_v2_bundle_any(
    bundle_dir: str | Path,
    device: str | torch.device = "cpu",
    param_dtype: Optional[torch.dtype] = None,
    gradient_checkpointing: bool = False,
    offline: bool = True,
) -> Tuple[SpatialV2Stage2Model, Dict[str, Any]]:
    """Cold-load either `SpatialV2.save_unified_bundle` (`bundle_config.json`) OR
    `export_consolidated_bundle` (`model_config.json`) 100% offline with zero external tools."""
    bdir = Path(bundle_dir)
    if (bdir / "bundle_config.json").is_file() and (bdir / "model.safetensors").is_file():
        model = SpatialV2.load_unified_bundle(
            bdir,
            device=device,
            param_dtype=param_dtype,
            gradient_checkpointing=gradient_checkpointing,
            strict=True,
        )
        meta = json.loads((bdir / "bundle_config.json").read_text(encoding="utf-8"))
        return model, {"bundle_format": "unified_bundle", "bundle_config": meta}
    if (bdir / "model_config.json").is_file() and (bdir / "dtype_manifest.json").is_file():
        model, info = cold_load_consolidated_bundle(
            bdir,
            device=device,
            dtype=param_dtype,
            offline=offline,
            verify_sha256=True,
        )
        if gradient_checkpointing and hasattr(model, "lm"):
            model.gradient_checkpointing = True
            lm_text = getattr(getattr(model.lm, "model", None), "language_model", None)
            if lm_text is not None and hasattr(lm_text, "gradient_checkpointing_enable"):
                lm_text.gradient_checkpointing_enable()
        return model, {"bundle_format": "consolidated_bundle", **info}
    raise FileNotFoundError(
        f"Unrecognized Spatial-V2 bundle at {bdir}: expected either (bundle_config.json + model.safetensors) "
        f"or (model_config.json + dtype_manifest.json)."
    )


def attach_libero_qwen_oft_head(
    model: SpatialV2Stage2Model,
    *,
    enable_canonical_contact: bool = True,
    lambda_pair: float = 0.35,
    lambda_contact: float = 0.50,
    chunk_size: int = 8,
    action_dim: int = 7,
    proprio_dim: int = 8,
    vla_d_model: Optional[int] = None,
    vla_num_heads: Optional[int] = None,
    tap_layers: Optional[Tuple[int, ...]] = None,
    keep_canonical_head_fp32: bool = True,
) -> Dict[str, Any]:
    """Attach or enable `QwenOFTHead` + `CanonicalContactHead` cleanly on any loaded Spatial-V2 bundle.

    Handles QA-sealed bundles (`vla_head_mode == "none"`) with zero edits to `spatial_v2/`.
    Preserves all existing backbone / frontend / slot weights bit-for-bit.
    """
    ref_param = next(model.parameters())
    dev = ref_param.device
    # Use fp32 storage when training with FP32 master weights (FSDP2 / CPU); match head dtype cleanly
    head_dtype = torch.float32 if keep_canonical_head_fp32 else ref_param.dtype

    lm_text = model.lm.model.language_model
    n_layers = int(lm_text.config.num_hidden_layers)
    d_lm = int(model.cfg.hidden_size)
    slot_dim = int(model.geo_slots_cfg.slot_dim)

    if tap_layers is not None:
        eff_taps = tuple(int(l) for l in tap_layers if 1 <= int(l) <= n_layers)
    else:
        existing_taps = tuple(int(l) for l in getattr(model.vla_head_cfg, "tap_layers", (12, 16, 24)) if 1 <= int(l) <= n_layers)
        eff_taps = existing_taps if existing_taps else (max(1, n_layers // 2), n_layers)

    attached_fresh = False
    if model.qwen_oft_head is None:
        d_vla = int(vla_d_model) if vla_d_model is not None else int(getattr(model.vla_head_cfg, "d_model", 64 if model.tiny else 512))
        n_heads = int(vla_num_heads) if vla_num_heads is not None else int(getattr(model.vla_head_cfg, "num_heads", 4 if model.tiny else 8))
        new_cfg = VLAActionHeadConfig(
            vla_head_mode="qwen_oft",
            tap_layers=eff_taps,
            d_model=d_vla,
            num_heads=n_heads,
            action_dim=int(action_dim),
            chunk_size=int(chunk_size),
            proprio_dim=int(proprio_dim),
            detach_backbone=False,
            canonical_contact_conditioning=bool(enable_canonical_contact),
            canonical_contact_dim=24,
            canonical_pair_consistency_weight=float(lambda_pair),
            canonical_contact_aux_weight=float(lambda_contact),
        )
        model.vla_head_cfg = new_cfg
        model.qwen_oft_head = QwenOFTHead(new_cfg, lm_hidden_size=d_lm, slot_dim=slot_dim).to(device=dev, dtype=head_dtype)
        attached_fresh = True
    else:
        model.vla_head_cfg.vla_head_mode = "qwen_oft"
        model.vla_head_cfg.detach_backbone = False
        model.vla_head_cfg.canonical_pair_consistency_weight = float(lambda_pair)
        model.vla_head_cfg.canonical_contact_aux_weight = float(lambda_contact)
        if enable_canonical_contact and model.qwen_oft_head.canonical_contact is None:
            model.qwen_oft_head.enable_canonical_contact(slot_dim=slot_dim)
        model.vla_head_cfg.canonical_contact_conditioning = bool(
            enable_canonical_contact and model.qwen_oft_head.canonical_contact is not None
        )

    # Clear unused alternative heads if switching from QA/nav/flow -> LIBERO QwenOFT
    model.flow_expert = None
    model.nav_action_head = None
    model.vla_head_mode = "qwen_oft"
    model.use_vla_aux = True
    model.detach_vla_backbone = False
    model.canonical_contact_conditioning = bool(
        enable_canonical_contact and model.qwen_oft_head.canonical_contact is not None
    )

    # Pure Stage-4 VLA objective weights (no LM answer tokens or DA3 teacher depth required)
    model.lm_loss_weight = 0.0
    model.geo_loss_weight = 0.0
    model.sf2_loss_weight = 0.0
    model.vla_loss_weight = 1.0

    # Keep CanonicalContactHead strict FP32 when requested (matches FP32 master FSDP2 + non-FSDP2)
    if keep_canonical_head_fp32 and model.qwen_oft_head.canonical_contact is not None:
        model.qwen_oft_head.canonical_contact.float()

    model.enforce_gated_deltanet_fp32()
    return {
        "attached_fresh_qwen_oft_head": attached_fresh,
        "canonical_contact_enabled": model.canonical_contact_conditioning,
        "tap_layers": list(model.vla_head_cfg.tap_layers),
        "vla_d_model": int(model.vla_head_cfg.d_model),
        "qwen_oft_params": sum(p.numel() for p in model.qwen_oft_head.parameters()),
        "canonical_contact_params": (
            sum(p.numel() for p in model.qwen_oft_head.canonical_contact.parameters())
            if model.qwen_oft_head.canonical_contact is not None
            else 0
        ),
    }


def load_or_init_model(
    *,
    bundle_dir: Optional[str | Path],
    tiny_synthetic_init: bool,
    device: torch.device,
    sharding: str,
    gradient_checkpointing: bool,
    enable_canonical_contact: bool,
    lambda_pair: float,
    lambda_contact: float,
    freeze_qwen_vision: bool,
    seed: int,
) -> Tuple[SpatialV2Stage2Model, Dict[str, Any]]:
    """Cold-load sealed bundle (or build `spatial_v2_v1_tiny` for zero-disk smoke) & attach VLA head."""
    # Production FSDP2 and CPU always keep FP32 master weights (uniform FSDPParamGroup dtype, zero lr=1e-5 underflow!)
    param_dtype = torch.float32 if (sharding == "fsdp2" or device.type == "cpu") else torch.bfloat16

    if bundle_dir is not None and str(bundle_dir).strip() != "":
        model, load_info = load_spatial_v2_bundle_any(
            bundle_dir,
            device=device,
            param_dtype=param_dtype,
            gradient_checkpointing=gradient_checkpointing,
            offline=True,
        )
    elif tiny_synthetic_init:
        seed_everything(seed)
        ucfg = SpatialV2UnifiedConfig.spatial_v2_v1(
            vla_head_mode="none",  # Explicitly exercise QA-sealed -> VLA head attachment!
            tiny=True,
            fast_deltanet_backend="solve_triangular",
            attention_mode="bidirectional",
            canonical_contact_conditioning=False,
        )
        model = SpatialV2.from_unified_config(
            ucfg,
            gradient_checkpointing=gradient_checkpointing,
            param_dtype=param_dtype,
        ).to(device)
        load_info = {"bundle_format": "tiny_v1_synthetic_qa_init"}
    else:
        raise ValueError("Provide --bundle-dir <sealed_spatial_v2_bundle> or pass --tiny-synthetic-init.")

    # When FSDP2 is active, enforce uniform FP32 master storage across ALL params BEFORE sharding!
    if sharding == "fsdp2":
        model.float()
        model.enforce_gated_deltanet_fp32()

    attach_info = attach_libero_qwen_oft_head(
        model,
        enable_canonical_contact=enable_canonical_contact,
        lambda_pair=lambda_pair,
        lambda_contact=lambda_contact,
        keep_canonical_head_fp32=(sharding != "none" or device.type == "cpu" or param_dtype == torch.float32),
    )

    if freeze_qwen_vision:
        for name, p in model.lm.model.visual.named_parameters():
            # Keep Vision LoRA adapters trainable if present while freezing base ViT weights
            if "lora_" not in name:
                p.requires_grad_(False)

    fp32_info = verify_all_vla_fp32_invariants(
        model,
        check_canonical_head_fp32=(sharding == "fsdp2" or device.type == "cpu" or param_dtype == torch.float32),
    )
    return model, {"load_info": load_info, "attach_info": attach_info, "fp32_info": fp32_info}


# ---------------------------------------------------------------------------
# Paired-View Decomposed Loss Computation (Exact BS4 #1 Recipe)
# ---------------------------------------------------------------------------


def compute_decomposed_vla_metrics(
    dist_clean: ActionDistributionOutput,
    dist_aug: Optional[ActionDistributionOutput],
    actions_gt: torch.Tensor,
    p_target_gt: Optional[torch.Tensor],
    p_ref_gt: Optional[torch.Tensor],
    lambda_pair: float,
    lambda_contact: float,
) -> Dict[str, float]:
    """Compute human-readable detached diagnostics (`l_action`, `l_contact`, `l_pair_cons`, `tgt_err_cm`)."""
    with torch.no_grad():
        assert dist_clean.actions_mean is not None
        l_act_c = float(F.smooth_l1_loss(dist_clean.actions_mean.float(), actions_gt.float()).item())
        if dist_aug is not None and dist_aug.actions_mean is not None:
            l_act_a = float(F.smooth_l1_loss(dist_aug.actions_mean.float(), actions_gt.float()).item())
            l_action = 0.5 * (l_act_c + l_act_a)
            l_pair_cons = float(
                QwenOFTHead.compute_paired_view_consistency_loss(
                    dist_clean, dist_aug, pair_action_weight=lambda_pair, pair_pos_weight=lambda_contact
                ).item()
            )
            pair_act_l1 = float(F.l1_loss(dist_clean.actions_mean.float(), dist_aug.actions_mean.float()).item())
        else:
            l_action = l_act_c
            l_pair_cons = 0.0
            pair_act_l1 = 0.0

        l_contact = 0.0
        tgt_err_cm = float("nan")
        if dist_clean.p_target_base is not None and p_target_gt is not None:
            pt = dist_clean.p_target_base.float()
            pt_gt = p_target_gt.float()
            lc = 2.0 * F.smooth_l1_loss(pt, pt_gt, beta=0.05)
            if dist_clean.p_ref_base is not None and p_ref_gt is not None:
                lc = lc + 1.0 * F.smooth_l1_loss(dist_clean.p_ref_base.float(), p_ref_gt.float(), beta=0.05)
            l_contact = float((lambda_contact * lc).item())
            tgt_err_cm = float((pt - pt_gt).norm(dim=-1).mean().item() * 100.0)

        return {
            "l_action": l_action,
            "l_contact": l_contact,
            "l_pair_cons": l_pair_cons,
            "pair_act_l1": pair_act_l1,
            "tgt_err_cm": tgt_err_cm,
        }


def run_paired_vla_microstep(
    train_engine: nn.Module,
    gpu_batch: Dict[str, torch.Tensor],
    *,
    use_paired_views: bool,
    lambda_pair: float,
    lambda_contact: float,
    amp_device_type: str,
    amp_dtype: torch.dtype,
    use_amp: bool,
) -> Tuple[torch.Tensor, Dict[str, float]]:
    """Execute one single-checkpoint VLA microstep (clean view + paired camera-augmented view).

    Exercises `SpatialV2Stage2Model.forward(..., batch={..., 'paired_dist_out': dist_clean})`
    natively with ZERO `.detach()` so gradients flow end-to-end through BOTH views into
    `CanonicalContactHead`, `StructuredSE3ControlSlots`, `QwenMicroGrounder`, `Arm C`, and `LM`.
    """
    base_vla_batch: Dict[str, Any] = {
        "actions_gt": gpu_batch["actions_gt"],
        "proprio": gpu_batch["proprio"],
        "gripper_vel": gpu_batch["gripper_vel"],
        "p_target_gt": gpu_batch["p_target_gt"],
        "p_ref_gt": gpu_batch["p_ref_gt"],
        "vla_valid": gpu_batch["vla_valid"],
    }

    with torch.amp.autocast(device_type=amp_device_type, dtype=amp_dtype, enabled=use_amp):
        out_clean, loss_clean, _ = train_engine(
            rgb_qwen=gpu_batch["rgb_qwen"],
            rgb_da3=gpu_batch["rgb_da3"],
            input_ids=gpu_batch["input_ids"],
            attention_mask=gpu_batch["attention_mask"],
            prompt_attention_mask=gpu_batch["prompt_attention_mask"],
            timestamps=gpu_batch["timestamps"],
            view_mask=gpu_batch["view_mask"],
            batch=base_vla_batch,
            return_logits=False,
            allow_full_prompt_slots=True,
            run_aux_tap_heads=False,
        )
        dist_clean = out_clean.action_distribution
        assert dist_clean is not None

        if use_paired_views and "rgb_qwen_aug" in gpu_batch:
            aug_vla_batch = dict(base_vla_batch)
            aug_vla_batch["paired_dist_out"] = dist_clean  # LIVE differentiable paired consistency!
            out_aug, loss_aug, _ = train_engine(
                rgb_qwen=gpu_batch["rgb_qwen_aug"],
                rgb_da3=gpu_batch["rgb_da3_aug"],
                input_ids=gpu_batch["input_ids"],
                attention_mask=gpu_batch["attention_mask"],
                prompt_attention_mask=gpu_batch["prompt_attention_mask"],
                timestamps=gpu_batch["timestamps"],
                view_mask=gpu_batch["view_mask"],
                batch=aug_vla_batch,
                return_logits=False,
                allow_full_prompt_slots=True,
                run_aux_tap_heads=False,
            )
            dist_aug = out_aug.action_distribution
            assert dist_aug is not None
            # Balance clean + aug action/contact losses equally while preserving full 1.0 * paired consistency
            l_pair_extra = QwenOFTHead.compute_paired_view_consistency_loss(
                dist_aug, dist_clean, pair_action_weight=lambda_pair, pair_pos_weight=lambda_contact
            )
            total_loss = 0.5 * (loss_clean + loss_aug) + 0.5 * l_pair_extra
        else:
            dist_aug = None
            total_loss = loss_clean

    metrics = compute_decomposed_vla_metrics(
        dist_clean=dist_clean,
        dist_aug=dist_aug,
        actions_gt=gpu_batch["actions_gt"],
        p_target_gt=gpu_batch["p_target_gt"],
        p_ref_gt=gpu_batch["p_ref_gt"],
        lambda_pair=lambda_pair,
        lambda_contact=lambda_contact,
    )
    metrics["total_loss"] = float(total_loss.detach().item())
    return total_loss, metrics


# ---------------------------------------------------------------------------
# Main Distributed / Single-Process Training Loop & Bundle Export
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Spatial-V2 Stage-4 LIBERO-Spatial VLA Fine-Tuning Trainer")
    ap.add_argument("--bundle-dir", type=str, default="", help="Sealed Spatial-V2 bundle dir (QA or VLA)")
    ap.add_argument("--tiny-synthetic-init", action="store_true", help="Initialize spatial_v2_v1_tiny QA model in-memory")
    ap.add_argument("--data-root", type=str, default=str(DEFAULT_LOCAL_WHERE_FRAMES))
    ap.add_argument("--subset", type=str, default="d5_s0", help="d1_s0, d2_s0, d5_s0, d1, d2, d5, or JSON path")
    ap.add_argument("--synthetic-data", action="store_true", help="Use zero-disk synthetic LIBERO contact batches")
    ap.add_argument("--tokenizer-path", type=str, default="", help="Optional HF tokenizer dir (auto-detected from bundle)")
    ap.add_argument("--out-dir", type=str, required=True)
    ap.add_argument("--export-bundle-dir", type=str, default="")
    ap.add_argument("--sharding", type=str, default="none", choices=["none", "ddp", "fsdp2"])
    ap.add_argument("--steps", type=int, default=1000)
    ap.add_argument("--warmup-steps", type=int, default=50)
    ap.add_argument("--batch-size", type=int, default=2)
    ap.add_argument("--grad-accum", type=int, default=1)
    ap.add_argument("--qwen-size", type=int, default=320, help="Qwen vision input size (multiple of 32; 128 for tiny)")
    ap.add_argument("--da3-size", type=int, default=280, help="Arm C DA3 input size (multiple of 28; 112 for tiny)")
    ap.add_argument("--seq-len", type=int, default=48)
    ap.add_argument("--frame-stride", type=int, default=1)
    ap.add_argument("--max-episodes", type=int, default=0)
    ap.add_argument("--lm-lr", type=float, default=1e-5)
    ap.add_argument("--frontend-lr", type=float, default=2e-5)
    ap.add_argument("--head-lr", type=float, default=2e-4)
    ap.add_argument("--weight-decay", type=float, default=0.01)
    ap.add_argument("--max-grad-norm", type=float, default=1.0)
    ap.add_argument("--lambda-pair", type=float, default=0.35)
    ap.add_argument("--lambda-contact", type=float, default=0.50)
    ap.add_argument("--no-canonical-contact", action="store_true")
    ap.add_argument("--no-paired-views", action="store_true")
    ap.add_argument("--freeze-qwen-vision", action="store_true")
    ap.add_argument("--no-grad-ckpt", action="store_true")
    ap.add_argument("--single-gpu-opt", type=str, default="auto", choices=["auto", "adamw", "stateless"])
    ap.add_argument("--num-workers", type=int, default=0)
    ap.add_argument("--log-every", type=int, default=10)
    ap.add_argument("--seed", type=int, default=17)
    return ap.parse_args(argv)


def _setup_distributed(sharding: str) -> Tuple[bool, int, int, int, torch.device]:
    world_size = int(os.environ.get("WORLD_SIZE", "1"))
    rank = int(os.environ.get("RANK", "0"))
    local_rank = int(os.environ.get("LOCAL_RANK", "0"))
    is_dist = world_size > 1 or sharding in ("fsdp2", "ddp") and int(os.environ.get("WORLD_SIZE", "1")) > 1

    if torch.cuda.is_available():
        torch.cuda.set_device(local_rank)
        device = torch.device("cuda", local_rank)
        backend = "nccl"
    else:
        device = torch.device("cpu")
        backend = "gloo"

    if world_size > 1 and not dist.is_initialized():
        dist.init_process_group(backend=backend)
        is_dist = True
    elif dist.is_initialized():
        is_dist = True
        world_size = dist.get_world_size()
        rank = dist.get_rank()
    return is_dist, rank, local_rank, world_size, device


def run_training(args: argparse.Namespace) -> Dict[str, Any]:
    t_start = time.monotonic()
    is_dist, rank, local_rank, world_size, device = _setup_distributed(args.sharding)
    is_main = rank == 0
    out_dir = Path(args.out_dir)
    if is_main:
        out_dir.mkdir(parents=True, exist_ok=True)

    # Identical pre-sharding seed across ranks so attached QwenOFTHead + CanonicalContactHead match bit-for-bit!
    seed_everything(args.seed)
    enable_canon = not args.no_canonical_contact

    model, init_meta = load_or_init_model(
        bundle_dir=args.bundle_dir if args.bundle_dir else None,
        tiny_synthetic_init=args.tiny_synthetic_init,
        device=device,
        sharding=args.sharding,
        gradient_checkpointing=(not args.no_grad_ckpt),
        enable_canonical_contact=enable_canon,
        lambda_pair=args.lambda_pair,
        lambda_contact=args.lambda_contact,
        freeze_qwen_vision=args.freeze_qwen_vision,
        seed=args.seed,
    )

    param_counts = model.parameter_counts()
    use_amp = device.type == "cuda"
    amp_dtype = torch.bfloat16 if use_amp else torch.float32

    # Apply FSDP2 (`apply_fsdp2_mixed_precision`) or DDP identically to spatial_v2/train_stage2.py
    train_engine: nn.Module = model
    fsdp_counts: Dict[str, int] = {}
    if args.sharding == "fsdp2":
        if not dist.is_initialized():
            raise RuntimeError("--sharding fsdp2 requires an initialized torch.distributed process group (torchrun).")
        fsdp_counts = apply_fsdp2_mixed_precision(model)
        train_engine = model
    elif is_dist and args.sharding == "ddp":
        train_engine = DDP(
            model,
            device_ids=[local_rank] if device.type == "cuda" else None,
            find_unused_parameters=True,
        )

    # Per-rank RNG offset ONLY after identical model init & sharding
    seed_everything(args.seed + rank)

    # Optimizer with LM / frontend / head LR isolation
    param_groups = model.build_param_groups(
        lm_lr=args.lm_lr,
        frontend_lr=args.frontend_lr,
        head_lr=args.head_lr,
        weight_decay=args.weight_decay,
    )
    use_stateless = args.single_gpu_opt == "stateless" or (
        args.single_gpu_opt == "auto" and world_size == 1 and param_counts["total_trainable"] > 3_000_000_000
    )
    if use_stateless:
        optimizer: torch.optim.Optimizer = StatelessLowMemAdamW(param_groups, lr=args.lm_lr, weight_decay=args.weight_decay)
        opt_name = "StatelessLowMemAdamW"
    else:
        optimizer = torch.optim.AdamW(param_groups, betas=(0.9, 0.95), eps=1e-8)
        opt_name = "AdamW"

    # Resolve optional HF tokenizer strictly offline from bundle or explicit path
    tokenizer = None
    resolved_tok_dir: Optional[str] = None
    for cand in (
        args.tokenizer_path,
        str(Path(args.bundle_dir) / "tokenizer") if args.bundle_dir else "",
        args.bundle_dir,
    ):
        if cand and Path(cand).is_dir() and (
            (Path(cand) / "tokenizer.json").is_file() or (Path(cand) / "tokenizer_config.json").is_file()
        ):
            resolved_tok_dir = cand
            break
    if resolved_tok_dir is not None and not model.tiny:
        from transformers import AutoTokenizer

        tokenizer = AutoTokenizer.from_pretrained(resolved_tok_dir, local_files_only=True)

    # Dataset & DataLoader
    qwen_hw = (args.qwen_size, args.qwen_size)
    da3_hw = (args.da3_size, args.da3_size)
    vocab_size = int(model.lm.config.text_config.vocab_size)
    if args.synthetic_data:
        ds: Any = SyntheticLiberoContactDataset(
            num_samples=max(32, args.batch_size * args.grad_accum * world_size * 4),
            qwen_hw=qwen_hw,
            da3_hw=da3_hw,
            seq_len=args.seq_len,
            vocab_size=vocab_size,
            chunk_size=model.vla_head_cfg.chunk_size,
            action_dim=model.vla_head_cfg.action_dim,
            proprio_dim=model.vla_head_cfg.proprio_dim,
            seed=args.seed,
        )
    else:
        ds = LiberoContactDataset(
            data_root=args.data_root,
            subset=args.subset,
            qwen_hw=qwen_hw,
            da3_hw=da3_hw,
            seq_len=args.seq_len,
            vocab_size=vocab_size,
            chunk_size=model.vla_head_cfg.chunk_size,
            frame_stride=args.frame_stride,
            tokenizer=tokenizer,
            paired_cam_aug=(not args.no_paired_views),
            seed=args.seed,
            max_episodes=args.max_episodes,
        )

    sampler = DistributedSampler(ds, num_replicas=world_size, rank=rank, shuffle=True, seed=args.seed) if is_dist else None
    dl_gen = torch.Generator().manual_seed(args.seed + rank)
    loader = DataLoader(
        ds,
        batch_size=args.batch_size,
        shuffle=(sampler is None),
        sampler=sampler,
        num_workers=args.num_workers,
        pin_memory=(device.type == "cuda"),
        drop_last=True,
        collate_fn=collate_libero_contact_batch,
        generator=dl_gen,
    )

    if is_main:
        (out_dir / "action_norm.json").write_text(json.dumps(ds.action_norm.to_dict(), indent=2) + "\n", encoding="utf-8")
        (out_dir / "proprio_norm.json").write_text(json.dumps(ds.proprio_stats, indent=2) + "\n", encoding="utf-8")

    # Training loop
    train_engine.train()
    data_iter = iter(loader)
    epoch = 0
    log_f = (out_dir / "train_log.jsonl").open("a", encoding="utf-8") if is_main else None
    history: List[Dict[str, Any]] = []

    for step in range(1, args.steps + 1):
        t_step = time.monotonic()
        lr_mult = cosine_lr_multiplier(step - 1, args.steps, args.warmup_steps)
        for pg in optimizer.param_groups:
            pg["lr"] = float(pg["base_lr"]) * lr_mult

        optimizer.zero_grad(set_to_none=True)
        accum_m: Dict[str, float] = {}

        for micro in range(args.grad_accum):
            try:
                raw_batch = next(data_iter)
            except StopIteration:
                epoch += 1
                if hasattr(ds, "set_epoch"):
                    ds.set_epoch(epoch)
                if sampler is not None:
                    sampler.set_epoch(epoch)
                data_iter = iter(loader)
                raw_batch = next(data_iter)

            gpu_batch = {k: v.to(device, non_blocking=(device.type == "cuda")) for k, v in raw_batch.items()}
            sync_ctx = (
                train_engine.no_sync()  # type: ignore[operator]
                if (is_dist and args.sharding == "ddp" and micro < args.grad_accum - 1)
                else torch.enable_grad()
            )
            with sync_ctx:
                loss, m_micro = run_paired_vla_microstep(
                    train_engine=train_engine,
                    gpu_batch=gpu_batch,
                    use_paired_views=(not args.no_paired_views),
                    lambda_pair=args.lambda_pair,
                    lambda_contact=args.lambda_contact,
                    amp_device_type=device.type,
                    amp_dtype=amp_dtype,
                    use_amp=use_amp,
                )
                (loss / float(args.grad_accum)).backward()

            for mk, mv in m_micro.items():
                if math.isfinite(mv):
                    accum_m[mk] = accum_m.get(mk, 0.0) + mv / float(args.grad_accum)

        grad_norm = float(torch.nn.utils.clip_grad_norm_(model.parameters(), args.max_grad_norm).item())
        if not math.isfinite(grad_norm):
            raise RuntimeError(f"Non-finite gradient norm at step {step}: grad_norm={grad_norm}")

        pre_ck = model.snapshot_subsystem_checksums()
        optimizer.step()
        model.optimizer_steps = int(getattr(model, "optimizer_steps", 0)) + 1
        model.record_trained_subsystems_delta(pre_ck, is_dist=is_dist, device=device)

        if is_dist and accum_m:
            m_keys = sorted(accum_m.keys())
            mt = torch.tensor([accum_m[k] for k in m_keys], dtype=torch.float64, device=device)
            dist.all_reduce(mt, op=dist.ReduceOp.AVG)
            for k, val in zip(m_keys, mt.tolist()):
                accum_m[k] = float(val)

        rec: Dict[str, Any] = {
            "step": step,
            "total_loss": round(accum_m.get("total_loss", 0.0), 5),
            "l_action": round(accum_m.get("l_action", 0.0), 5),
            "l_contact": round(accum_m.get("l_contact", 0.0), 5),
            "l_pair_cons": round(accum_m.get("l_pair_cons", 0.0), 5),
            "pair_act_l1": round(accum_m.get("pair_act_l1", 0.0), 5),
            "tgt_err_cm": round(accum_m.get("tgt_err_cm", float("nan")), 3) if "tgt_err_cm" in accum_m else None,
            "grad_norm": round(grad_norm, 4),
            "lr_mult": round(lr_mult, 4),
            "step_time_s": round(time.monotonic() - t_step, 4),
        }
        history.append(rec)

        if is_main and (step == 1 or step == args.steps or step % args.log_every == 0):
            print(
                f"[VLA step {step:04d}/{args.steps}] loss={rec['total_loss']:.4f} "
                f"(act={rec['l_action']:.4f} contact={rec['l_contact']:.4f} pair={rec['l_pair_cons']:.4f}) "
                f"tgt_cm={rec['tgt_err_cm']} gnorm={rec['grad_norm']:.2f} ({rec['step_time_s']:.2f}s)",
                flush=True,
            )
            assert log_f is not None
            log_f.write(json.dumps(rec) + "\n")
            log_f.flush()

    if log_f is not None:
        log_f.close()

    # Export single self-contained deployment bundle (zero external tools!)
    export_info: Optional[Dict[str, Any]] = None
    export_dir = Path(args.export_bundle_dir) if args.export_bundle_dir else (out_dir / "vla_consolidated_bundle")
    export_info = export_consolidated_bundle(
        bundle_dir=export_dir,
        model=model,
        tokenizer=tokenizer,
        tokenizer_dir=resolved_tok_dir,
        metrics=history[-1] if history else {},
        is_dist=is_dist,
        sharding=args.sharding,
        rank=rank,
        extra_metadata={
            "stage": "stage4_vla_libero_spatial",
            "subset": args.subset,
            "data_format": ds.data_format,
            "canonical_contact_conditioning": bool(model.canonical_contact_conditioning),
            "lambda_pair": float(args.lambda_pair),
            "lambda_contact": float(args.lambda_contact),
            "qwen_hw": list(qwen_hw),
            "da3_hw": list(da3_hw),
            "view_order": ["wrist", "agent"],
            "unmirror_x": True,
            "pose_free_inference": True,
        },
        optimizer_steps=int(model.optimizer_steps),
        trained_subsystems=dict(model.trained_subsystems),
    )

    if is_main:
        # Co-locate action_norm.json & proprio_norm.json inside the deployment bundle so eval is 100% self-contained
        (export_dir / "action_norm.json").write_text(json.dumps(ds.action_norm.to_dict(), indent=2) + "\n", encoding="utf-8")
        (export_dir / "proprio_norm.json").write_text(json.dumps(ds.proprio_stats, indent=2) + "\n", encoding="utf-8")

    summary: Dict[str, Any] = {
        "status": "OK",
        "sharding": args.sharding,
        "world_size": world_size,
        "optimizer": opt_name,
        "steps": args.steps,
        "optimizer_steps": int(model.optimizer_steps),
        "trained_subsystems": dict(model.trained_subsystems),
        "param_counts": param_counts,
        "fsdp_counts": fsdp_counts,
        "init_meta": init_meta,
        "last_metrics": history[-1] if history else {},
        "export_info": export_info,
        "export_bundle_dir": str(export_dir),
        "elapsed_s": round(time.monotonic() - t_start, 2),
    }
    if is_main:
        (out_dir / "run_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main(argv: Optional[Sequence[str]] = None) -> None:
    args = parse_args(argv)
    run_training(args)


if __name__ == "__main__":
    main()
