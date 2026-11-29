#!/usr/bin/env python3
"""Single-Checkpoint End-to-End Spatial-V2 Stage-4 LIBERO-Spatial VLA Fine-Tuning Trainer.

Capabilities:
  1. Cold-loads ANY sealed Spatial-V2 bundle (`SpatialV2.load_unified_bundle` OR
     `cold_load_consolidated_bundle`) with ZERO external tools/detectors at inference.
  2. Cleanly upgrades a QA-sealed bundle (`vla_head_mode == "none"`) by attaching
     `QwenOFTHead` + `CanonicalContactHead` + FP32/FP64 `LearnedGeoToBaseSE3Aligner`
     (`slot_pos_geo -> slot_pos_base_hat` when `world_to_base_T=None`, ZERO simulator extrinsics!)
     in-place without mutating `spatial_v2/` source files.
  3. Trains with paired clean + camera-augmented views in ONE batch-stacked `[clean; aug]` forward
     (paired-view consistency loss
     `lambda_pair=0.35`, offline demo proprio contact loss `lambda_contact=0.50`, ZERO `.detach()`).
  4. Preserves all `72/72` `fp32` `GatedDeltaNet` (`linear_attn.{A_log, dt_bias, norm.weight}`),
     rotary `inv_freq`/`original_inv_freq`, native FP32 geometry heads, `CanonicalContactHead`
     (including `fusion_gate_mlp`), and `LearnedGeoToBaseSE3Aligner` in explicit FP32 FSDP2 groups!
  5. Uses fixed-schema `[sum, valid_count]` all-reduce (zero per-rank metric filtering hazards),
     fail-closed subset JSON & offline tokenizer loading, and exports a 100% self-contained
     single-checkpoint deployment bundle with exact `0.0` cold-reload parity.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import math
import os
import random
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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

from geo_to_base import (
    LearnedGeoToBaseSE3Aligner,
    LiberoSpatialV2PolicyModel,
    export_geo_to_base_artifacts,
    load_geo_to_base_artifacts,
    verify_fsdp2_fp32_policy,
)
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
    verify_gated_deltanet_fp32,
)
from spatial_v2.train_stage2 import (
    StatelessLowMemAdamW,
    cold_load_consolidated_bundle,
    cosine_lr_multiplier,
    export_consolidated_bundle,
)
from spatial_v2.vla_expert import ActionDistributionOutput, QwenOFTHead

# Fixed metric schema reduced identically on every rank (never omit keys per rank!)
METRIC_SCHEMA: Tuple[str, ...] = (
    "total_loss",
    "l_action",
    "l_contact",
    "l_pair_cons",
    "pair_act_l1",
    "tgt_err_cm",
)


# ---------------------------------------------------------------------------
# Helpers: Seeding, Fail-Closed Tokenizer Loading, Fixed-Schema All-Reduce
# ---------------------------------------------------------------------------


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def load_required_tokenizer(
    candidates: Sequence[Optional[str | Path]],
    *,
    is_tiny: bool,
) -> Tuple[Optional[Any], Optional[str]]:
    """Resolve and load an offline HF tokenizer, failing closed in real (non-tiny) mode."""
    if is_tiny:
        return None, None
    searched: List[str] = []
    resolved_tok_dir: Optional[str] = None
    for raw in candidates:
        if raw is None or str(raw).strip() == "":
            continue
        p = Path(raw)
        searched.append(str(p))
        if p.is_dir() and ((p / "tokenizer.json").is_file() or (p / "tokenizer_config.json").is_file()):
            resolved_tok_dir = str(p)
            break
    if resolved_tok_dir is None:
        raise FileNotFoundError(
            f"Fail-closed tokenizer error: no offline HF tokenizer found for non-tiny model "
            f"(searched {searched}). Refusing to substitute surrogate hash token IDs! "
            "Provide --tokenizer-path <hf_tokenizer_dir> or bundle tokenizer/ inside --bundle-dir."
        )
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(resolved_tok_dir, local_files_only=True)
    return tokenizer, resolved_tok_dir


def reduce_fixed_schema_metrics(
    metric_sums: Dict[str, float],
    metric_counts: Dict[str, int],
    *,
    is_dist: bool,
    device: torch.device,
    schema: Tuple[str, ...] = METRIC_SCHEMA,
) -> Dict[str, Optional[float]]:
    """All-reduce fixed-length `[sum_0..sum_{K-1}, count_0..count_{K-1}]` vectors identically across all ranks.

    Eliminates per-rank key filtering / vector length mismatches when any rank observes NaN/Inf.
    """
    n = len(schema)
    vals = [float(metric_sums.get(k, 0.0)) for k in schema]
    cnts = [float(metric_counts.get(k, 0)) for k in schema]
    buf = torch.tensor(vals + cnts, dtype=torch.float64, device=device)
    if is_dist and dist.is_available() and dist.is_initialized():
        dist.all_reduce(buf, op=dist.ReduceOp.SUM)
    buf_list = buf.tolist()
    out: Dict[str, Optional[float]] = {}
    for i, k in enumerate(schema):
        total_v = float(buf_list[i])
        total_c = float(buf_list[n + i])
        if total_c > 0.0 and math.isfinite(total_v):
            out[k] = total_v / total_c
        else:
            out[k] = None
    return out


# ---------------------------------------------------------------------------
# Bundle Loading, QA -> VLA Head + SE(3) Aligner Attachment, & FP32 FSDP2
# ---------------------------------------------------------------------------


def _unwrap_s2_and_aligner(
    model: SpatialV2Stage2Model | LiberoSpatialV2PolicyModel,
) -> Tuple[SpatialV2Stage2Model, Optional[LearnedGeoToBaseSE3Aligner]]:
    if isinstance(model, LiberoSpatialV2PolicyModel):
        return model.s2, model.geo_to_base
    return model, None


def expected_deltanet_fp32_count(model: nn.Module) -> int:
    s2 = model.s2 if isinstance(model, LiberoSpatialV2PolicyModel) else model
    lm_text = getattr(getattr(getattr(s2, "lm", None), "model", None), "language_model", None)
    if lm_text is not None and hasattr(lm_text, "layers"):
        return 3 * sum(1 for lyr in lm_text.layers if getattr(lyr, "linear_attn", None) is not None)
    return 72


def verify_all_vla_fp32_invariants(
    model: SpatialV2Stage2Model | LiberoSpatialV2PolicyModel,
    check_canonical_head_fp32: bool = True,
    check_geo_to_base_fp32: bool = True,
) -> Dict[str, Any]:
    """Verify GatedDeltaNet (`72/72` on 9B), rotary inv_freq, geometry heads, CanonicalContactHead, and SE(3) aligner FP32."""
    s2, aligner = _unwrap_s2_and_aligner(model)
    exp_cnt = expected_deltanet_fp32_count(s2)
    cnt, names = verify_gated_deltanet_fp32(
        s2,
        expected_count=exp_cnt,
        check_rotary_buffers=True,
        check_geometry_heads=True,
    )
    canon_bad: List[str] = []
    canon_cnt = 0
    if check_canonical_head_fp32 and s2.qwen_oft_head is not None and s2.qwen_oft_head.canonical_contact is not None:
        for k, p in s2.qwen_oft_head.canonical_contact.named_parameters():
            canon_cnt += 1
            if p.dtype != torch.float32:
                canon_bad.append(f"{k}={p.dtype}")
        if canon_bad:
            raise RuntimeError(
                f"CanonicalContactHead fp32 invariant violated on {len(canon_bad)} params: {canon_bad[:6]}"
            )
    aligner_cnt = 0
    if check_geo_to_base_fp32 and aligner is not None:
        aligner_cnt = aligner.verify_fp32()

    return {
        "deltanet_fp32_count": cnt,
        "deltanet_expected": exp_cnt,
        "canonical_contact_fp32_params": canon_cnt,
        "geo_to_base_fp32_params": aligner_cnt,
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


def load_libero_policy_bundle(
    bundle_dir: str | Path,
    *,
    device: str | torch.device = "cpu",
    param_dtype: Optional[torch.dtype] = None,
    gradient_checkpointing: bool = False,
    offline: bool = True,
    require_geo_to_base: bool = False,
) -> Tuple[LiberoSpatialV2PolicyModel, Dict[str, Any]]:
    """Cold-load a complete LIBERO Stage-4 policy bundle (`SpatialV2Stage2Model` + FP32 `LearnedGeoToBaseSE3Aligner`)."""
    s2, s2_info = load_spatial_v2_bundle_any(
        bundle_dir,
        device=device,
        param_dtype=param_dtype,
        gradient_checkpointing=gradient_checkpointing,
        offline=offline,
    )
    # Keep CanonicalContactHead strictly FP32 even when loading the rest of the model in BF16!
    if s2.qwen_oft_head is not None and s2.qwen_oft_head.canonical_contact is not None:
        s2.qwen_oft_head.canonical_contact.float()

    aligner, aligner_meta = load_geo_to_base_artifacts(bundle_dir, device=device, verify_sha256=True)
    if require_geo_to_base and s2.canonical_contact_conditioning and aligner is None:
        raise FileNotFoundError(
            f"Fail-closed pose-free alignment error: bundle at {bundle_dir} enables CanonicalContactHead "
            "but lacks geo_to_base_config.json / geo_to_base_aligner.safetensors. "
            "Refusing to run pose-free inference with unaligned geometry-frame slot coordinates!"
        )
    policy_model = LiberoSpatialV2PolicyModel(s2=s2, geo_to_base=aligner)
    policy_model.enforce_fp32_protected()
    info = dict(s2_info)
    info["geo_to_base_meta"] = aligner_meta
    info["geo_to_base_mode"] = (
        "learned_se3" if aligner is not None else ("disabled" if not s2.canonical_contact_conditioning else "unattached")
    )
    return policy_model, info


def attach_libero_qwen_oft_head(
    model: SpatialV2Stage2Model | LiberoSpatialV2PolicyModel,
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
    aligner_hidden_dim: Optional[int] = None,
) -> Dict[str, Any]:
    """Attach or enable `QwenOFTHead` + FP32 `CanonicalContactHead` + FP32 `LearnedGeoToBaseSE3Aligner`.

    Handles QA-sealed bundles (`vla_head_mode == "none"`) with zero edits to `spatial_v2/`.
    Preserves all existing backbone / frontend / slot weights bit-for-bit.
    """
    is_wrapper = isinstance(model, LiberoSpatialV2PolicyModel)
    s2 = model.s2 if is_wrapper else model

    ref_param = next(s2.parameters())
    dev = ref_param.device
    head_dtype = torch.float32 if keep_canonical_head_fp32 else ref_param.dtype

    lm_text = s2.lm.model.language_model
    n_layers = int(lm_text.config.num_hidden_layers)
    d_lm = int(s2.cfg.hidden_size)
    slot_dim = int(s2.geo_slots_cfg.slot_dim)

    if tap_layers is not None:
        eff_taps = tuple(int(l) for l in tap_layers if 1 <= int(l) <= n_layers)
    else:
        existing_taps = tuple(int(l) for l in getattr(s2.vla_head_cfg, "tap_layers", (12, 16, 24)) if 1 <= int(l) <= n_layers)
        eff_taps = existing_taps if existing_taps else (max(1, n_layers // 2), n_layers)

    attached_fresh = False
    if s2.qwen_oft_head is None:
        d_vla = int(vla_d_model) if vla_d_model is not None else int(getattr(s2.vla_head_cfg, "d_model", 64 if s2.tiny else 512))
        n_heads = int(vla_num_heads) if vla_num_heads is not None else int(getattr(s2.vla_head_cfg, "num_heads", 4 if s2.tiny else 8))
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
        s2.vla_head_cfg = new_cfg
        s2.qwen_oft_head = QwenOFTHead(new_cfg, lm_hidden_size=d_lm, slot_dim=slot_dim).to(device=dev, dtype=head_dtype)
        attached_fresh = True
    else:
        s2.vla_head_cfg.vla_head_mode = "qwen_oft"
        s2.vla_head_cfg.detach_backbone = False
        s2.vla_head_cfg.canonical_pair_consistency_weight = float(lambda_pair)
        s2.vla_head_cfg.canonical_contact_aux_weight = float(lambda_contact)
        if enable_canonical_contact and s2.qwen_oft_head.canonical_contact is None:
            s2.qwen_oft_head.enable_canonical_contact(slot_dim=slot_dim)
        s2.vla_head_cfg.canonical_contact_conditioning = bool(
            enable_canonical_contact and s2.qwen_oft_head.canonical_contact is not None
        )

    # Clear unused alternative heads if switching from QA/nav/flow -> LIBERO QwenOFT
    s2.flow_expert = None
    s2.nav_action_head = None
    s2.vla_head_mode = "qwen_oft"
    s2.use_vla_aux = True
    s2.detach_vla_backbone = False
    s2.canonical_contact_conditioning = bool(
        enable_canonical_contact and s2.qwen_oft_head.canonical_contact is not None
    )

    # Pure Stage-4 VLA objective weights (no LM answer tokens or DA3 teacher depth required)
    s2.lm_loss_weight = 0.0
    s2.geo_loss_weight = 0.0
    s2.sf2_loss_weight = 0.0
    s2.vla_loss_weight = 1.0

    # Always keep CanonicalContactHead strictly FP32!
    if keep_canonical_head_fp32 and s2.qwen_oft_head.canonical_contact is not None:
        s2.qwen_oft_head.canonical_contact.float()

    s2.enforce_gated_deltanet_fp32()

    # Attach FP32 LearnedGeoToBaseSE3Aligner on wrapper whenever canonical contact is enabled
    attached_fresh_aligner = False
    geo_to_base_params = 0
    if is_wrapper:
        if s2.canonical_contact_conditioning:
            if model.geo_to_base is None:
                h_dim = int(aligner_hidden_dim) if aligner_hidden_dim is not None else (64 if s2.tiny else 128)
                model.geo_to_base = LearnedGeoToBaseSE3Aligner(
                    slot_dim=slot_dim,
                    d_model=int(s2.vla_head_cfg.d_model),
                    proprio_dim=int(s2.vla_head_cfg.proprio_dim),
                    hidden_dim=h_dim,
                ).to(device=dev, dtype=torch.float32)
                attached_fresh_aligner = True
            else:
                model.geo_to_base.to(device=dev, dtype=torch.float32)
            geo_to_base_params = sum(p.numel() for p in model.geo_to_base.parameters())
        else:
            model.geo_to_base = None
        model.install_canonical_contact_hook()

    return {
        "attached_fresh_qwen_oft_head": attached_fresh,
        "attached_fresh_geo_to_base_aligner": attached_fresh_aligner,
        "canonical_contact_enabled": s2.canonical_contact_conditioning,
        "geo_to_base_mode": "learned_se3" if s2.canonical_contact_conditioning else "disabled",
        "tap_layers": list(s2.vla_head_cfg.tap_layers),
        "vla_d_model": int(s2.vla_head_cfg.d_model),
        "qwen_oft_params": sum(p.numel() for p in s2.qwen_oft_head.parameters()),
        "canonical_contact_params": (
            sum(p.numel() for p in s2.qwen_oft_head.canonical_contact.parameters())
            if s2.qwen_oft_head.canonical_contact is not None
            else 0
        ),
        "geo_to_base_params": int(geo_to_base_params),
    }


def apply_libero_fsdp2_mixed_precision(
    policy_model: LiberoSpatialV2PolicyModel,
    *,
    reshard_after_forward: bool = True,
) -> Dict[str, Any]:
    """Shard `LiberoSpatialV2PolicyModel` with FSDP2 while strictly protecting `CanonicalContactHead`
    (including `fusion_gate_mlp` called by `blend_actions`) and `LearnedGeoToBaseSE3Aligner` in FP32!
    """
    from torch.distributed.fsdp import MixedPrecisionPolicy, fully_shard

    policy_model.float()
    policy_model.enforce_fp32_protected()

    fp32_mp = MixedPrecisionPolicy(
        param_dtype=torch.float32,
        reduce_dtype=torch.float32,
        cast_forward_inputs=False,
    )
    fsdp_kw: Dict[str, Any] = {"reshard_after_forward": reshard_after_forward}

    extra_fp32_groups = 0
    protected_receipts: List[Dict[str, str]] = []

    # 1. Protect CanonicalContactHead BEFORE apply_fsdp2_mixed_precision(s2) so it NEVER falls
    #    under s2's BF16 root policy! Shard `fusion_gate_mlp` separately first because
    #    `CanonicalContactHead.blend_actions()` invokes `self.fusion_gate_mlp(...)` after
    #    `canonical_contact.forward()` returns.
    s2 = policy_model.s2
    if s2.qwen_oft_head is not None and s2.qwen_oft_head.canonical_contact is not None:
        cc = s2.qwen_oft_head.canonical_contact
        cc.float()
        if hasattr(cc, "fusion_gate_mlp") and any(True for _ in cc.fusion_gate_mlp.parameters()):
            fully_shard(cc.fusion_gate_mlp, mp_policy=fp32_mp, **fsdp_kw)
            extra_fp32_groups += 1
            protected_receipts.append(verify_fsdp2_fp32_policy(cc.fusion_gate_mlp, "canonical_contact.fusion_gate_mlp"))
        fully_shard(cc, mp_policy=fp32_mp, **fsdp_kw)
        extra_fp32_groups += 1
        protected_receipts.append(verify_fsdp2_fp32_policy(cc, "canonical_contact"))

    # 2. Protect LearnedGeoToBaseSE3Aligner in its own strict FP32 FSDP2 group
    if policy_model.geo_to_base is not None and any(True for _ in policy_model.geo_to_base.parameters()):
        policy_model.geo_to_base.float()
        fully_shard(policy_model.geo_to_base, mp_policy=fp32_mp, **fsdp_kw)
        extra_fp32_groups += 1
        protected_receipts.append(verify_fsdp2_fp32_policy(policy_model.geo_to_base, "geo_to_base"))

    # 3. Shard the underlying SpatialV2Stage2Model (skips already-sharded canonical_contact!)
    counts: Dict[str, Any] = dict(
        apply_fsdp2_mixed_precision(s2, reshard_after_forward=reshard_after_forward)
    )
    # 4. Shard `policy_model` itself as the SINGLE unified FSDP2 root owning BOTH `s2` and `geo_to_base`
    #    so `geo_to_base` never acts as a second colliding FSDP2 root when invoked inside `s2`!
    fully_shard(policy_model, mp_policy=fp32_mp, **fsdp_kw)
    counts["fp32_groups"] = int(counts.get("fp32_groups", 0)) + extra_fp32_groups + 1
    counts["vla_fp32_protected_groups"] = extra_fp32_groups
    counts["vla_fp32_protected_receipts"] = protected_receipts

    # 5. Re-verify FP32 policies STILL hold after unified root sharding!
    if s2.qwen_oft_head is not None and s2.qwen_oft_head.canonical_contact is not None:
        cc = s2.qwen_oft_head.canonical_contact
        if hasattr(cc, "fusion_gate_mlp"):
            verify_fsdp2_fp32_policy(cc.fusion_gate_mlp, "canonical_contact.fusion_gate_mlp")
        verify_fsdp2_fp32_policy(cc, "canonical_contact")
    if policy_model.geo_to_base is not None:
        verify_fsdp2_fp32_policy(policy_model.geo_to_base, "geo_to_base")

    # 6. Re-install canonical contact pre-hook after fully_shard so it runs after FSDP2 unsharding
    policy_model.install_canonical_contact_hook()
    return counts


def export_libero_policy_bundle(
    *,
    bundle_dir: str | Path,
    policy_model: LiberoSpatialV2PolicyModel,
    action_norm: ActionNormStats,
    proprio_stats: Dict[str, Any],
    tokenizer: Optional[object] = None,
    tokenizer_dir: Optional[str | Path] = None,
    metrics: Optional[Dict[str, object]] = None,
    is_dist: bool = False,
    sharding: str = "none",
    rank: int = 0,
    extra_metadata: Optional[Dict[str, object]] = None,
) -> Dict[str, Any]:
    """Export self-contained LIBERO deployment bundle (`s2` consolidated + FP32 `LearnedGeoToBaseSE3Aligner`)."""
    out_dir = Path(bundle_dir)
    aligner_info = export_geo_to_base_artifacts(
        bundle_dir=out_dir,
        aligner=policy_model.geo_to_base,
        is_dist=is_dist,
        sharding=sharding,
        rank=rank,
    )
    eff_extra = dict(extra_metadata or {})
    eff_extra["geo_to_base_mode"] = (
        "learned_se3" if policy_model.geo_to_base is not None else "disabled"
    )
    if aligner_info is not None and not aligner_info.get("exported_by_rank0"):
        eff_extra["geo_to_base_aligner"] = {
            "weights_file": aligner_info["weights_file"],
            "weights_sha256": aligner_info["weights_sha256"],
            "total_params": aligner_info["total_params"],
            "config": aligner_info["config"],
        }

    s2_export = export_consolidated_bundle(
        bundle_dir=out_dir,
        model=policy_model.s2,
        tokenizer=tokenizer,
        tokenizer_dir=tokenizer_dir,
        metrics=metrics,
        is_dist=is_dist,
        sharding=sharding,
        rank=rank,
        extra_metadata=eff_extra,
        optimizer_steps=int(policy_model.s2.optimizer_steps),
        trained_subsystems=dict(policy_model.s2.trained_subsystems),
    )

    if (not is_dist) or rank == 0:
        (out_dir / "action_norm.json").write_text(json.dumps(action_norm.to_dict(), indent=2) + "\n", encoding="utf-8")
        (out_dir / "proprio_norm.json").write_text(json.dumps(proprio_stats, indent=2) + "\n", encoding="utf-8")

    return {
        **s2_export,
        "geo_to_base_export": aligner_info,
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
) -> Tuple[LiberoSpatialV2PolicyModel, Dict[str, Any]]:
    """Cold-load sealed bundle (or build `spatial_v2_v1_tiny` for zero-disk smoke) & attach VLA head + SE(3) aligner."""
    # Production FSDP2 and CPU always keep FP32 master weights (uniform FSDPParamGroup dtype, zero lr=1e-5 underflow!)
    param_dtype = torch.float32 if (sharding == "fsdp2" or device.type == "cpu") else torch.bfloat16

    if bundle_dir is not None and str(bundle_dir).strip() != "":
        policy_model, load_info = load_libero_policy_bundle(
            bundle_dir,
            device=device,
            param_dtype=param_dtype,
            gradient_checkpointing=gradient_checkpointing,
            offline=True,
            require_geo_to_base=False,  # QA-sealed bundles attach a fresh aligner below
        )
    elif tiny_synthetic_init:
        seed_everything(seed)
        ucfg = SpatialV2UnifiedConfig.spatial_v2_v1(
            vla_head_mode="none",  # Explicitly exercise QA-sealed -> VLA head + aligner attachment!
            tiny=True,
            fast_deltanet_backend="solve_triangular",
            attention_mode="bidirectional",
            canonical_contact_conditioning=False,
        )
        s2 = SpatialV2.from_unified_config(
            ucfg,
            gradient_checkpointing=gradient_checkpointing,
            param_dtype=param_dtype,
        ).to(device)
        policy_model = LiberoSpatialV2PolicyModel(s2=s2, geo_to_base=None)
        load_info = {"bundle_format": "tiny_v1_synthetic_qa_init"}
    else:
        raise ValueError("Provide --bundle-dir <sealed_spatial_v2_bundle> or pass --tiny-synthetic-init.")

    # When FSDP2 is active, enforce uniform FP32 master storage across ALL params BEFORE sharding!
    if sharding == "fsdp2":
        policy_model.float()
        policy_model.enforce_fp32_protected()

    attach_info = attach_libero_qwen_oft_head(
        policy_model,
        enable_canonical_contact=enable_canonical_contact,
        lambda_pair=lambda_pair,
        lambda_contact=lambda_contact,
        keep_canonical_head_fp32=True,
    )

    if freeze_qwen_vision:
        for name, p in policy_model.s2.lm.model.visual.named_parameters():
            # Keep Vision LoRA adapters trainable if present while freezing base ViT weights
            if "lora_" not in name:
                p.requires_grad_(False)

    fp32_info = verify_all_vla_fp32_invariants(
        policy_model,
        check_canonical_head_fp32=True,
        check_geo_to_base_fp32=True,
    )
    return policy_model, {"load_info": load_info, "attach_info": attach_info, "fp32_info": fp32_info}


# ---------------------------------------------------------------------------
# Paired-View Decomposed Loss Computation (Exact BS4 #1 Recipe + Learned SE3)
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


PAIRED_AUG_SUFFIX = "_aug"


def stack_clean_aug_batch(gpu_batch: Dict[str, torch.Tensor]) -> Tuple[Dict[str, torch.Tensor], int]:
    """Concatenate the clean and camera-augmented views along dim 0 (`[B, ...] -> [2B, ...]`).

    A key `k` with a partner `k + "_aug"` (e.g. `rgb_qwen`, `rgb_da3`) stacks as `[k; k_aug]`; every
    other batch tensor (`input_ids`, `attention_mask`, `timestamps`, `view_mask`, `proprio`, targets,
    `vla_valid`, any future `K_supplied`/`frame_indices`) is shared by both views and stacks as `[k; k]`.
    The `*_aug` keys themselves are dropped from the stacked batch.
    """
    n_clean = int(gpu_batch["rgb_qwen"].shape[0])
    stacked: Dict[str, torch.Tensor] = {}
    for key, val in gpu_batch.items():
        if key.endswith(PAIRED_AUG_SUFFIX) and key[: -len(PAIRED_AUG_SUFFIX)] in gpu_batch:
            continue
        if not torch.is_tensor(val) or val.ndim == 0 or int(val.shape[0]) != n_clean:
            raise ValueError(
                f"Paired single-forward stacking needs a [B={n_clean}, ...] tensor for batch key {key!r}, "
                f"got {type(val).__name__} with shape {tuple(val.shape) if torch.is_tensor(val) else None}"
            )
        partner = gpu_batch.get(key + PAIRED_AUG_SUFFIX)
        if partner is not None and tuple(partner.shape) != tuple(val.shape):
            raise ValueError(f"{key}{PAIRED_AUG_SUFFIX} shape {tuple(partner.shape)} != {key} shape {tuple(val.shape)}")
        stacked[key] = torch.cat([val, partner if partner is not None else val], dim=0)
    return stacked, n_clean


def split_action_distribution(
    dist_out: ActionDistributionOutput,
    n_rows_clean: int,
) -> Tuple[ActionDistributionOutput, ActionDistributionOutput]:
    """Slice a stacked `[clean; aug]` `ActionDistributionOutput` into its clean and aug halves."""
    clean_kw: Dict[str, Any] = {}
    aug_kw: Dict[str, Any] = {}
    for fld in dataclasses.fields(dist_out):
        val = getattr(dist_out, fld.name)
        if torch.is_tensor(val):
            if int(val.shape[0]) != 2 * n_rows_clean:
                raise ValueError(
                    f"ActionDistributionOutput.{fld.name} has {int(val.shape[0])} rows, expected {2 * n_rows_clean}"
                )
            clean_kw[fld.name] = val[:n_rows_clean]
            aug_kw[fld.name] = val[n_rows_clean:]
        else:
            clean_kw[fld.name] = val
            aug_kw[fld.name] = val
    return type(dist_out)(**clean_kw), type(dist_out)(**aug_kw)


def _resolve_s2(train_engine: nn.Module) -> Tuple[nn.Module, SpatialV2Stage2Model]:
    raw_mod = train_engine.module if hasattr(train_engine, "module") else train_engine
    s2 = raw_mod.s2 if isinstance(raw_mod, LiberoSpatialV2PolicyModel) else raw_mod
    return raw_mod, s2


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

    Runs `LiberoSpatialV2PolicyModel` with `world_to_base_T=None` so `LearnedGeoToBaseSE3Aligner`
    transforms `slot_pos_geo -> slot_pos_base_hat` BEFORE `CanonicalContactHead` computes
    `r_target_hat = p_target_base_hat - eef_pos_base` with ZERO `.detach()`!

    With paired views the clean and augmented views run as ONE forward on the batch-stacked
    `[clean; aug]` inputs, so every FSDP2 unit appears once in the autograd graph (two forwards
    before one backward break FSDP2 + gradient-checkpoint recompute in torch 2.6). The loss equals the
    two-forward recipe exactly:
      `0.5 * (L_clean + L_aug) + 0.5 * w_vla * P_head(aug, clean) + 0.5 * P(aug, clean)`,
    where `L_*` are the in-model VLA losses without the pair term (the stacked in-model loss is their
    mean because every term is an equal-size batch mean), `P_head` is the pair term `QwenOFTHead`
    added inside `L_aug` via `paired_dist_out`, and `P` is the explicit `lambda_pair`/`lambda_contact`
    consistency term.
    """
    paired = bool(use_paired_views and "rgb_qwen_aug" in gpu_batch)
    if paired:
        model_batch, n_clean = stack_clean_aug_batch(gpu_batch)
    else:
        model_batch, n_clean = gpu_batch, int(gpu_batch["rgb_qwen"].shape[0])

    vla_batch: Dict[str, Any] = {
        "actions_gt": model_batch["actions_gt"],
        "proprio": model_batch["proprio"],
        "gripper_vel": model_batch["gripper_vel"],
        "p_target_gt": model_batch["p_target_gt"],
        "p_ref_gt": model_batch["p_ref_gt"],
        "vla_valid": model_batch["vla_valid"],
    }

    # Rows the model keeps for the VLA loss (`stage2_model.compute_joint_loss` drops `vla_valid=False`
    # rows whenever at least one row is valid). Stacked `vla_valid` is `[m; m]`, so kept rows split evenly.
    keep = gpu_batch["vla_valid"].bool().reshape(-1)
    has_any_valid = bool(keep.any().item())
    keep_all = bool(keep.all().item())
    n_rows_clean = n_clean if (keep_all or not has_any_valid) else int(keep.sum().item())

    raw_mod, s2 = _resolve_s2(train_engine)

    with torch.amp.autocast(device_type=amp_device_type, dtype=amp_dtype, enabled=use_amp):
        out, loss_model, _ = train_engine(
            rgb_qwen=model_batch["rgb_qwen"],
            rgb_da3=model_batch["rgb_da3"],
            input_ids=model_batch["input_ids"],
            attention_mask=model_batch["attention_mask"],
            prompt_attention_mask=model_batch["prompt_attention_mask"],
            timestamps=model_batch["timestamps"],
            view_mask=model_batch["view_mask"],
            world_to_base_T=None,
            base_transform_valid=None,
            batch=vla_batch,
            return_logits=False,
            allow_full_prompt_slots=False,
            run_aux_tap_heads=False,
        )
        dist_all = out.action_distribution
        assert dist_all is not None

        # Explicitly verify LearnedGeoToBaseSE3Aligner executed in pose-free canonical contact mode
        if isinstance(raw_mod, LiberoSpatialV2PolicyModel) and raw_mod.s2.canonical_contact_conditioning:
            if raw_mod.last_align_diag.get("geo_to_base_mode") != "learned_se3" or not raw_mod.last_align_diag.get("applied_learned_se3"):
                raise RuntimeError(
                    f"Expected geo_to_base_mode='learned_se3' on pose-free step, got {raw_mod.last_align_diag}"
                )

        if paired:
            dist_clean, dist_aug = split_action_distribution(dist_all, n_rows_clean)
            # Pair term QwenOFTHead.compute_loss adds to L_aug when given `paired_dist_out` (head cfg weights)
            head_cfg = s2.qwen_oft_head.cfg
            w_vla = float(s2.vla_loss_weight) if bool(s2.use_vla_aux) and has_any_valid else 0.0
            l_pair_head = QwenOFTHead.compute_paired_view_consistency_loss(
                dist_aug,
                dist_clean,
                pair_action_weight=float(head_cfg.canonical_pair_consistency_weight),
                pair_pos_weight=float(head_cfg.canonical_contact_aux_weight),
            )
            # Balance clean + aug action/contact losses equally while preserving full 1.0 * paired consistency
            l_pair_extra = QwenOFTHead.compute_paired_view_consistency_loss(
                dist_aug, dist_clean, pair_action_weight=lambda_pair, pair_pos_weight=lambda_contact
            )
            # No valid VLA row: the explicit pair term is gated to 0.0 too (graph kept for FSDP, zero gradient).
            pair_gate = 1.0 if has_any_valid else 0.0
            total_loss = loss_model + 0.5 * w_vla * l_pair_head + 0.5 * pair_gate * l_pair_extra
        else:
            dist_clean = dist_all
            dist_aug = None
            total_loss = loss_model

    if not has_any_valid:
        # Invalid targets never reach the metrics; the VLA keys are omitted so the step means skip this microbatch.
        return total_loss, {"total_loss": float(total_loss.detach().item()), "vla_valid_rows": 0}

    sel = keep if (has_any_valid and not keep_all) else None
    metrics = compute_decomposed_vla_metrics(
        dist_clean=dist_clean,
        dist_aug=dist_aug,
        actions_gt=gpu_batch["actions_gt"] if sel is None else gpu_batch["actions_gt"][sel],
        p_target_gt=gpu_batch["p_target_gt"] if sel is None else gpu_batch["p_target_gt"][sel],
        p_ref_gt=gpu_batch["p_ref_gt"] if sel is None else gpu_batch["p_ref_gt"][sel],
        lambda_pair=lambda_pair,
        lambda_contact=lambda_contact,
    )
    metrics["total_loss"] = float(total_loss.detach().item())
    metrics["vla_valid_rows"] = int(keep.sum().item())
    return total_loss, metrics


# ---------------------------------------------------------------------------
# Main Distributed / Single-Process Training Loop & Bundle Export
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Spatial-V2 Stage-4 LIBERO-Spatial VLA Fine-Tuning Trainer")
    ap.add_argument("--bundle-dir", type=str, default="", help="Sealed Spatial-V2 bundle dir (QA or VLA)")
    ap.add_argument("--tiny-synthetic-init", action="store_true", help="Initialize spatial_v2_v1_tiny QA model in-memory")
    ap.add_argument("--data-root", type=str, default=str(DEFAULT_LOCAL_WHERE_FRAMES))
    ap.add_argument("--subset", type=str, default="d5_s0", help="Subset JSON name (e.g. d5_s0) or JSON path")
    ap.add_argument("--subset-json", type=str, default="", help="Explicit fail-closed subset JSON path (overrides --subset)")
    ap.add_argument("--allow-synthetic-subset", action="store_true", help="Allow first-K synthetic slicing ONLY in unit tests")
    ap.add_argument("--synthetic-data", action="store_true", help="Use zero-disk synthetic LIBERO contact batches")
    ap.add_argument("--tokenizer-path", type=str, default="", help="Offline HF tokenizer dir (required for non-tiny runs)")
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
    is_dist = world_size > 1 or (sharding in ("fsdp2", "ddp") and world_size > 1)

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

    # Identical pre-sharding seed across ranks so attached QwenOFTHead + CanonicalContactHead + Aligner match bit-for-bit!
    seed_everything(args.seed)
    enable_canon = not args.no_canonical_contact

    policy_model, init_meta = load_or_init_model(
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
    s2 = policy_model.s2
    # Stage-4 counters start fresh (as train_stage3.py does); the parent bundle's are kept as provenance.
    parent_optimizer_steps = int(getattr(s2, "optimizer_steps", 0) or 0)
    parent_trained_subsystems = {k: bool(v) for k, v in dict(getattr(s2, "trained_subsystems", {}) or {}).items()}
    s2.optimizer_steps = 0
    s2.trained_subsystems = {"lm": False, "geometry": False, "slots": False, "vla": False}

    if is_main:
        print(
            f"[LIBERO VLA Init] geo_to_base_mode={init_meta['attach_info']['geo_to_base_mode']} "
            f"canonical_contact={s2.canonical_contact_conditioning} "
            f"aligner_params={init_meta['attach_info']['geo_to_base_params']} "
            f"sharding={args.sharding}",
            flush=True,
        )

    param_counts = policy_model.parameter_counts()
    use_amp = device.type == "cuda"
    amp_dtype = torch.bfloat16 if use_amp else torch.float32

    # Apply FSDP2 (`apply_libero_fsdp2_mixed_precision` protecting CanonicalContactHead + Aligner in FP32) or DDP
    train_engine: nn.Module = policy_model
    fsdp_counts: Dict[str, Any] = {}
    if args.sharding == "fsdp2":
        if not dist.is_initialized():
            raise RuntimeError("--sharding fsdp2 requires an initialized torch.distributed process group (torchrun).")
        fsdp_counts = apply_libero_fsdp2_mixed_precision(policy_model)
        train_engine = policy_model
    elif is_dist and args.sharding == "ddp":
        train_engine = DDP(
            policy_model,
            device_ids=[local_rank] if device.type == "cuda" else None,
            find_unused_parameters=True,
        )

    # Per-rank RNG offset ONLY after identical model init & sharding
    seed_everything(args.seed + rank)

    # Optimizer with LM / frontend / head LR isolation (includes LearnedGeoToBaseSE3Aligner in head LR group)
    param_groups = policy_model.build_param_groups(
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

    # Fail-closed offline HF tokenizer resolution (NEVER silently substitute surrogate IDs in real mode!)
    tokenizer, resolved_tok_dir = load_required_tokenizer(
        [
            args.tokenizer_path,
            str(Path(args.bundle_dir) / "tokenizer") if args.bundle_dir else "",
            args.bundle_dir,
        ],
        is_tiny=bool(s2.tiny),
    )

    # Dataset & DataLoader
    qwen_hw = (args.qwen_size, args.qwen_size)
    da3_hw = (args.da3_size, args.da3_size)
    vocab_size = int(s2.lm.config.text_config.vocab_size)
    if args.synthetic_data:
        ds: Any = SyntheticLiberoContactDataset(
            num_samples=max(32, args.batch_size * args.grad_accum * world_size * 4),
            qwen_hw=qwen_hw,
            da3_hw=da3_hw,
            seq_len=args.seq_len,
            vocab_size=vocab_size,
            chunk_size=s2.vla_head_cfg.chunk_size,
            action_dim=s2.vla_head_cfg.action_dim,
            proprio_dim=s2.vla_head_cfg.proprio_dim,
            seed=args.seed,
        )
    else:
        ds = LiberoContactDataset(
            data_root=args.data_root,
            subset=args.subset,
            subset_json=args.subset_json if args.subset_json else None,
            qwen_hw=qwen_hw,
            da3_hw=da3_hw,
            seq_len=args.seq_len,
            vocab_size=vocab_size,
            chunk_size=s2.vla_head_cfg.chunk_size,
            frame_stride=args.frame_stride,
            tokenizer=tokenizer,
            paired_cam_aug=(not args.no_paired_views),
            seed=args.seed,
            max_episodes=args.max_episodes,
            allow_synthetic_subset=bool(args.allow_synthetic_subset),
            allow_surrogate_tokenizer=bool(s2.tiny),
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
        metric_sums: Dict[str, float] = {k: 0.0 for k in METRIC_SCHEMA}
        metric_counts: Dict[str, int] = {k: 0 for k in METRIC_SCHEMA}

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

            for mk in METRIC_SCHEMA:
                mv = m_micro.get(mk, float("nan"))
                if mv is not None and math.isfinite(float(mv)):
                    metric_sums[mk] += float(mv)
                    metric_counts[mk] += 1

        grad_norm = float(torch.nn.utils.clip_grad_norm_(policy_model.parameters(), args.max_grad_norm).item())
        if not math.isfinite(grad_norm):
            raise RuntimeError(f"Non-finite gradient norm at step {step}: grad_norm={grad_norm}")

        pre_ck = policy_model.snapshot_subsystem_checksums()
        optimizer.step()
        s2.optimizer_steps = int(getattr(s2, "optimizer_steps", 0)) + 1
        policy_model.record_trained_subsystems_delta(pre_ck, is_dist=is_dist, device=device)

        reduced_m = reduce_fixed_schema_metrics(
            metric_sums,
            metric_counts,
            is_dist=is_dist,
            device=device,
            schema=METRIC_SCHEMA,
        )

        rec: Dict[str, Any] = {
            "step": step,
            "total_loss": round(reduced_m["total_loss"], 5) if reduced_m["total_loss"] is not None else None,
            "l_action": round(reduced_m["l_action"], 5) if reduced_m["l_action"] is not None else None,
            "l_contact": round(reduced_m["l_contact"], 5) if reduced_m["l_contact"] is not None else None,
            "l_pair_cons": round(reduced_m["l_pair_cons"], 5) if reduced_m["l_pair_cons"] is not None else None,
            "pair_act_l1": round(reduced_m["pair_act_l1"], 5) if reduced_m["pair_act_l1"] is not None else None,
            "tgt_err_cm": round(reduced_m["tgt_err_cm"], 3) if reduced_m["tgt_err_cm"] is not None else None,
            "geo_to_base_mode": str(policy_model.last_align_diag.get("geo_to_base_mode", "disabled")),
            "grad_norm": round(grad_norm, 4),
            "lr_mult": round(lr_mult, 4),
            "step_time_s": round(time.monotonic() - t_step, 4),
        }
        history.append(rec)

        if is_main and (step == 1 or step == args.steps or step % args.log_every == 0):
            print(
                f"[VLA step {step:04d}/{args.steps}] loss={rec['total_loss']} "
                f"(act={rec['l_action']} contact={rec['l_contact']} pair={rec['l_pair_cons']}) "
                f"tgt_cm={rec['tgt_err_cm']} frame={rec['geo_to_base_mode']} "
                f"gnorm={rec['grad_norm']:.2f} ({rec['step_time_s']:.2f}s)",
                flush=True,
            )
            assert log_f is not None
            log_f.write(json.dumps(rec) + "\n")
            log_f.flush()

    if log_f is not None:
        log_f.close()

    # Export single self-contained deployment bundle (s2 + FP32 LearnedGeoToBaseSE3Aligner, zero external tools!)
    export_dir = Path(args.export_bundle_dir) if args.export_bundle_dir else (out_dir / "vla_consolidated_bundle")
    export_info = export_libero_policy_bundle(
        bundle_dir=export_dir,
        policy_model=policy_model,
        action_norm=ds.action_norm,
        proprio_stats=ds.proprio_stats,
        tokenizer=tokenizer,
        tokenizer_dir=resolved_tok_dir,
        metrics=history[-1] if history else {},
        is_dist=is_dist,
        sharding=args.sharding,
        rank=rank,
        extra_metadata={
            "stage": "stage4_vla_libero_spatial",
            "subset": args.subset_json if args.subset_json else args.subset,
            "resolved_subset_path": getattr(ds, "resolved_subset_path", None),
            "matched_episodes_count": len(getattr(ds, "matched_episode_ids", [])),
            "data_format": ds.data_format,
            "canonical_contact_conditioning": bool(s2.canonical_contact_conditioning),
            "lambda_pair": float(args.lambda_pair),
            "lambda_contact": float(args.lambda_contact),
            "qwen_hw": list(qwen_hw),
            "da3_hw": list(da3_hw),
            "view_order": ["wrist", "agent"],
            "unmirror_x": True,
            "pose_free_inference": True,
            "parent_optimizer_steps": parent_optimizer_steps,
            "parent_trained_subsystems": parent_trained_subsystems,
            "cumulative_optimizer_steps": parent_optimizer_steps + int(s2.optimizer_steps),
        },
    )

    summary: Dict[str, Any] = {
        "status": "OK",
        "sharding": args.sharding,
        "world_size": world_size,
        "optimizer": opt_name,
        "steps": args.steps,
        "optimizer_steps": int(s2.optimizer_steps),
        "trained_subsystems": dict(s2.trained_subsystems),
        "parent_optimizer_steps": parent_optimizer_steps,
        "parent_trained_subsystems": parent_trained_subsystems,
        "cumulative_optimizer_steps": parent_optimizer_steps + int(s2.optimizer_steps),
        "geo_to_base_mode": str(policy_model.last_align_diag.get("geo_to_base_mode", "disabled")),
        "resolved_subset_path": getattr(ds, "resolved_subset_path", None),
        "resolved_tokenizer_dir": resolved_tok_dir,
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
