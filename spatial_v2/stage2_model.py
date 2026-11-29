"""Spatial-V2 Stage-2 Full 9B Model: Qwen3.5-9B + Correspondence Front-End + Taps {16, 24} Distillation.

Architecture contract:
  1. Backbone: Qwen3.5-9B (`step-544` checkpoint OR base `Qwen3.5-9B` via `--init-ckpt`, or synthetic
     exact-architecture 9B config for zero-disk VRAM benchmarking, or `--tiny` for fast CPU unit tests),
     keeping `step-544`'s `scale_donor` frozen when `freeze_scale_donor=True`.
  2. Multi-View Correspondence Front-End (`--frontend {corresp_stem, da3_nested}`):
     - `corresp_stem` (Arm B): DA3 DINOv2-L/14 + EpiAdapter + zero-init gated fusion (`gate=0` at step 0).
     - `da3_nested`   (Arm C): Pre-trained multi-view DA3-Nested alternating-attention trunk with LoRA +
       selective unfreeze of last `k` blocks + zero-init gated projector into Qwen3.5 visual stream.
  3. Intermediate Tap Dense Distillation (`taps 16, 24` inside Qwen3.5-9B LLM):
     - Lightweight `GeoHeads` (metric depth, SE(3) relative pose, Plucker raymap, pointmap, gravity, FoV,
       4D rigidity/flow) + `SF2` feature/Gram distillation attached at LLM layers 16 and 24 (plus front-end).
     - Supports static `DA3` dense teachers AND optional 4D dynamic teachers (`Point4D`/`Any4D` 3D track /
       dynamic mask) cleanly gated by `has_4d_teacher`.
  4. Joint Training Objectives:
     - `L_lm`: Next-token CE strictly on assistant turns (`labels != -100`) with Liger-Kernel fused CE
       when installed and automatic fallback to memory-efficient chunked linear CE.
     - `L_geo`: Multi-tap (`16`, `24`, plus front-end) depth, SE(3) pose, Plucker raymap, `depth_valid` ->
       `pmap_valid` & `metric_scale_locked`-gated pointmap (Codex Stage-1A item #1 fix), gravity, FoV, and
       `has_4d_teacher`-gated 4D rigidity/flow.
     - `L_sf2`: Feature cosine + Gram alignment to `DA3` dense correspondence features at taps 16 & 24.
     - `L_vla_aux`: Optional toggle (`use_vla_aux`) hooking `FlowExpert` continuous VLA action head at
       taps `(12, 16, 24)` + 3D geometry tokens for `vla_libero` (B2) and `navrun` (N2).
"""

from __future__ import annotations

import inspect
import json
import math
import os
import re
import time
from dataclasses import asdict, dataclass, fields as dataclass_fields
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F
from safetensors import safe_open
from safetensors.torch import load_file as safetensors_load_file
from safetensors.torch import save_file as safetensors_save_file
from torch.utils.checkpoint import checkpoint
from transformers.masking_utils import create_causal_mask
from transformers.models.qwen3_5.configuration_qwen3_5 import (
    Qwen3_5Config,
    Qwen3_5TextConfig,
    Qwen3_5VisionConfig,
)
from transformers.models.qwen3_5.modeling_qwen3_5 import Qwen3_5ForConditionalGeneration

from .arm_c_loader import (
    DEFAULT_DA3_ARCH_CONFIG,
    DEFAULT_DA3_DIR,
    ArmCLoadManifest,
    ArmCPretrainedTrunk,
    ArmCTrunkOutput,
    TinyArmCTrunk,
)
from .causal_arm_c import ArmCAttentionMode
from .config import (
    ArmCV1Config,
    EpiAdapterConfig,
    FastDeltaNetConfig,
    FlowExpertConfig,
    GeoControlSlotsConfig,
    GeoHeadsConfig,
    LossWeightsConfig,
    MicroGrounderConfig,
    NativeDepthConfig,
    NavV1Config,
    ServingConfig,
    SpatialForcing2Config,
    SpatialV2Config,
    SpatialV2UnifiedConfig,
    VLAActionHeadConfig,
    ViewSetBatch,
    VisionLoRAConfig,
    build_viewset_batch,
)
from .epi_adapter import EpiAdapter, EpiBlock, RMSNorm
from .fast_deltanet import DeltaNetBackend, install_fast_deltanet_backend
from .geo_heads import (
    GeoDepthHead,
    GeoDepthOutput,
    GeoPoseHead,
    GeoPoseOutput,
    build_intrinsics_matrix,
    unproject_depth,
)
from .losses import DecoupledDepthLoss, PoseAnd4DLoss, SpatialForcing2Loss
from .micro_grounder import QwenMicroGrounder, QwenMicroGrounderOutput, compute_micro_grounder_loss
from .native_depth import NativeGeometryOutput, NativeMetricDepthHead, NativePoseScaleGravityHead
from .native_slots import (
    SLOT_INTERVENTION_MODES,
    AuxSlotReadout,
    GatedSlotCrossAttention,
    GeoControlSlots,
    GeoControlSlotsOutput,
    GeoSlotStreamState,
    PerViewLiftOutput,
    QMGSE3BridgeOutput,
    QueryConditionedSE3RelationalSlots,
    StructuredSE3ControlSlots,
    apply_slot_intervention,
    compute_aux_slot_readout_loss,
)
from .nav_head import FactorizedNavActionHead
from .qwen_vision_features import (
    QwenVisionFeaturesOutput,
    extract_qwen_vision_features,
    install_qwen_vision_lora,
)
from .stage1a_model import (
    DEFAULT_DA3_CKPT,
    DEFAULT_QWEN_VISUAL_CKPT,
    DA3CorrespStemEncoder,
    _ensure_da3_importable,
)
from .stream_state import ArmCKVCache, StreamState, StructuredEntityState
from .vla_expert import ActionDistributionOutput, FlowExpert, NavActionHead, QwenOFTHead

FrontendType = Literal["arm_c_native", "corresp_stem", "da3_nested"]
VLAHeadMode = Literal["none", "qwen_oft", "flow_expert", "nav_head"]


# ---------------------------------------------------------------------------
# Strict FP32 Protection (72 GatedDeltaNet Params + Rotary inv_freq + Geometry)
# & Uniform-Dtype FSDP2 Mixed-Precision Sharding (P0.3 & P0.4)
# ---------------------------------------------------------------------------

_DELTANET_FP32_SUFFIXES = (
    "linear_attn.A_log",
    "linear_attn.dt_bias",
    "linear_attn.norm.weight",
)


def is_gated_deltanet_fp32_param(name: str) -> bool:
    return any(s in name for s in _DELTANET_FP32_SUFFIXES)


def collect_fp32_dtype_manifest(model: nn.Module) -> Dict[str, str]:
    """Collect dtype strings for ALL Qwen3.5 GatedDeltaNet `linear_attn.{A_log, dt_bias, norm.weight}` params."""
    manifest: Dict[str, str] = {}
    for name, p in model.named_parameters():
        if is_gated_deltanet_fp32_param(name):
            manifest[name] = str(p.dtype)
    return manifest


def collect_all_fp32_protected_manifest(model: nn.Module) -> Dict[str, str]:
    """Collect dtypes for GatedDeltaNet params, rotary inv_freq/original_inv_freq buffers, and FP32 geometry submodules."""
    manifest = collect_fp32_dtype_manifest(model)
    for name, buf in model.named_buffers():
        if name.endswith(
            (
                "rotary_emb.inv_freq",
                "rotary_pos_emb.inv_freq",
                "rotary_emb.original_inv_freq",
                "rotary_pos_emb.original_inv_freq",
            )
        ):
            manifest[f"buffer:{name}"] = str(buf.dtype)
    front = getattr(model, "frontend", None)
    if front is not None and hasattr(front, "fp32_geometry_submodules"):
        for sub_name, sub in front.fp32_geometry_submodules():
            for pname, p in sub.named_parameters():
                manifest[f"frontend.{sub_name}.{pname}"] = str(p.dtype)
    return manifest


def verify_gated_deltanet_fp32(
    model: nn.Module,
    expected_count: Optional[int] = 72,
    check_rotary_buffers: bool = True,
    check_geometry_heads: bool = True,
) -> Tuple[int, List[str]]:
    """Verify Qwen3.5 GatedDeltaNet `linear_attn.{A_log, dt_bias, norm.weight}`, rotary `inv_freq`/`original_inv_freq`,
    and native FP32 geometry submodules are strict `torch.float32`.

    Default `expected_count=72` = 24 `linear_attn` layers x 3 protected params (`A_log`, `dt_bias`, `norm.weight`)
    in Qwen3.5-9B 32L.
    """
    manifest = collect_fp32_dtype_manifest(model)
    bad = [k for k, dt in manifest.items() if dt != "torch.float32"]
    if bad:
        raise RuntimeError(
            f"GatedDeltaNet fp32 invariant violated on {len(bad)} tensors: {bad[:8]}"
        )
    if expected_count is not None and len(manifest) != expected_count:
        raise RuntimeError(
            f"Expected {expected_count} GatedDeltaNet fp32 tensors (`linear_attn.A_log`, "
            f"`linear_attn.dt_bias`, `linear_attn.norm.weight`), found {len(manifest)}."
        )

    if check_rotary_buffers:
        bad_bufs: List[str] = []
        for name, buf in model.named_buffers():
            if (
                name.endswith(
                    (
                        "rotary_emb.inv_freq",
                        "rotary_pos_emb.inv_freq",
                        "rotary_emb.original_inv_freq",
                        "rotary_pos_emb.original_inv_freq",
                    )
                )
                and buf.dtype != torch.float32
            ):
                bad_bufs.append(f"{name}={buf.dtype}")
        if bad_bufs:
            raise RuntimeError(f"Rotary inv_freq/original_inv_freq fp32 invariant violated: {bad_bufs}")

    if check_geometry_heads:
        front = getattr(model, "frontend", None)
        if front is not None and hasattr(front, "fp32_geometry_submodules"):
            bad_geo: List[str] = []
            for sub_name, sub in front.fp32_geometry_submodules():
                for pname, p in sub.named_parameters():
                    if p.dtype != torch.float32:
                        bad_geo.append(f"frontend.{sub_name}.{pname}={p.dtype}")
            if bad_geo:
                raise RuntimeError(f"FP32 geometry submodule invariant violated on {len(bad_geo)} params: {bad_geo[:8]}")

    return len(manifest), sorted(manifest.keys())


_PYTREE_DATACLASSES_REGISTERED = False
_CREATE_CAUSAL_MASK_NEEDS_CACHE_POS: Optional[bool] = None
_LINEAR_ATTN_MASK_TAKES_CACHE_POS: Dict[type, bool] = {}
_DECODER_LAYER_TAKES_CACHE_POS: Dict[type, bool] = {}


def _create_causal_mask_compat(
    *,
    config: Any,
    inputs_embeds: torch.Tensor,
    attention_mask: Optional[torch.Tensor],
    cache_position: torch.Tensor,
    position_ids: Optional[torch.Tensor],
    mask_fn: Any = None,
    past_key_values: Any = None,
) -> Any:
    """Call `transformers.masking_utils.create_causal_mask` across both transformers 5.3 (requires `cache_position`)
    and transformers >= 5.12 (removed `cache_position`)."""
    global _CREATE_CAUSAL_MASK_NEEDS_CACHE_POS
    fn = create_causal_mask if mask_fn is None else mask_fn
    if mask_fn is None:
        if _CREATE_CAUSAL_MASK_NEEDS_CACHE_POS is None:
            _CREATE_CAUSAL_MASK_NEEDS_CACHE_POS = "cache_position" in inspect.signature(fn).parameters
        needs_cache_pos = _CREATE_CAUSAL_MASK_NEEDS_CACHE_POS
    else:
        needs_cache_pos = "cache_position" in inspect.signature(fn).parameters

    kwargs: Dict[str, Any] = {
        "config": config,
        "inputs_embeds": inputs_embeds,
        "attention_mask": attention_mask,
        "past_key_values": past_key_values,
        "position_ids": position_ids,
    }
    if needs_cache_pos:
        kwargs["cache_position"] = cache_position
    return fn(**kwargs)


def _update_linear_attn_mask_compat(
    lm_text: nn.Module,
    attention_mask: Optional[torch.Tensor],
    cache_position: torch.Tensor,
) -> Optional[torch.Tensor]:
    """Call `Qwen3_5TextModel._update_linear_attn_mask` across transformers 5.3 (`cache_position`)
    and transformers >= 5.12 (`past_key_values`)."""
    cls = type(lm_text)
    takes_cache_pos = _LINEAR_ATTN_MASK_TAKES_CACHE_POS.get(cls)
    if takes_cache_pos is None:
        takes_cache_pos = "cache_position" in inspect.signature(lm_text._update_linear_attn_mask).parameters
        _LINEAR_ATTN_MASK_TAKES_CACHE_POS[cls] = takes_cache_pos
    if takes_cache_pos:
        return lm_text._update_linear_attn_mask(attention_mask, cache_position)
    return lm_text._update_linear_attn_mask(attention_mask, None)


def _register_dataclass_pytree_node(dc_cls: type, pytree_mod: Optional[Any] = None) -> None:
    """Register a dataclass with `torch.utils._pytree`, compatible with both PyTorch 2.6 (no `register_dataclass`)
    and PyTorch >= 2.7 (`register_dataclass`)."""
    if pytree_mod is None:
        import torch.utils._pytree as pytree_mod  # type: ignore[no-redef]

    if dc_cls in pytree_mod.SUPPORTED_NODES:
        return

    reg_dc = getattr(pytree_mod, "register_dataclass", None)
    if callable(reg_dc):
        reg_dc(dc_cls)
        return

    field_names = tuple(f.name for f in dataclass_fields(dc_cls))

    def _flatten(obj: Any, _names: Tuple[str, ...] = field_names) -> Tuple[List[Any], Tuple[str, ...]]:
        return [getattr(obj, n) for n in _names], _names

    def _unflatten(values: Any, context: Tuple[str, ...], _cls: type = dc_cls) -> Any:
        return _cls(**dict(zip(context, values)))

    reg_kwargs: Dict[str, Any] = {}
    get_attr_key = getattr(pytree_mod, "GetAttrKey", None)
    if get_attr_key is not None:
        def _flatten_with_keys(
            obj: Any,
            _names: Tuple[str, ...] = field_names,
            _key_cls: Any = get_attr_key,
        ) -> Tuple[List[Tuple[Any, Any]], Tuple[str, ...]]:
            return [(_key_cls(n), getattr(obj, n)) for n in _names], _names

        reg_kwargs["flatten_with_keys_fn"] = _flatten_with_keys

    pytree_mod.register_pytree_node(dc_cls, _flatten, _unflatten, **reg_kwargs)


def _register_fsdp2_pytree_dataclasses() -> None:
    """Register Spatial-V2 output dataclasses and `addict.Dict` (returned by DA3 `DualDPT`) as PyTorch
    PyTree nodes so FSDP2 (`fully_shard`) and non-reentrant activation checkpointing attach backward
    unshard hooks to every nested tensor field."""
    global _PYTREE_DATACLASSES_REGISTERED
    if _PYTREE_DATACLASSES_REGISTERED:
        return
    import torch.utils._pytree as _pytree

    for dc_cls in (
        ArmCTrunkOutput,
        GeoDepthOutput,
        GeoPoseOutput,
        NativeGeometryOutput,
        GeoSlotStreamState,
        GeoControlSlotsOutput,
        PerViewLiftOutput,
        QMGSE3BridgeOutput,
        QwenMicroGrounderOutput,
        QwenVisionFeaturesOutput,
        StructuredEntityState,
        ArmCKVCache,
        StreamState,
        FrontendOutput,
        ActionDistributionOutput,
        Stage2ForwardOutput,
    ):
        _register_dataclass_pytree_node(dc_cls, _pytree)

    try:
        from addict import Dict as AddictDict  # type: ignore[import-not-found]

        if AddictDict not in _pytree.SUPPORTED_NODES:
            _pytree.register_pytree_node(
                AddictDict,
                lambda d: (list(d.values()), list(d.keys())),
                lambda values, keys: AddictDict(zip(keys, values)),
            )
    except Exception:
        pass

    _PYTREE_DATACLASSES_REGISTERED = True


def _wrap_deltanet_conv1d_fp32_compat(lin: nn.Module) -> None:
    """Keep `linear_attn.conv1d` unsharded inside `lin`'s FP32 FSDP group while matching BF16 activations.

    Because `Qwen3_5GatedDeltaNet.forward` passes `self.conv1d.weight.squeeze(1)` directly to the
    optional fused `causal_conv1d_fn` / `causal_conv1d_update` kernels (bypassing `conv1d.__call__`),
    `conv1d` MUST NOT be a separately sharded child FSDP group (or `self.conv1d.weight` would be a
    sharded DTensor!). Keeping `conv1d` owned by `lin`'s `fp32_mp` FSDP group guarantees that
    `self.conv1d.weight` is ALWAYS an unsharded plain local tensor on entry to `lin.forward()` and
    in backward, while casting to `x.dtype` cleanly for both fused and eager paths.
    """
    for fn_attr in ("causal_conv1d_fn", "causal_conv1d_update"):
        orig_fn = getattr(lin, fn_attr, None)
        if orig_fn is not None and not getattr(orig_fn, "_spatial_v2_dtype_cast", False):
            def _make_wrapper(_orig):
                def _wrapped(*args, **kwargs):
                    x = kwargs.get("x", args[0] if len(args) > 0 else None)
                    if x is not None and torch.is_tensor(x):
                        dt = x.dtype
                        if "weight" in kwargs and torch.is_tensor(kwargs["weight"]) and kwargs["weight"].dtype != dt:
                            kwargs["weight"] = kwargs["weight"].to(dt)
                        if "bias" in kwargs and torch.is_tensor(kwargs["bias"]) and kwargs["bias"].dtype != dt:
                            kwargs["bias"] = kwargs["bias"].to(dt)
                        new_args = list(args)
                        # Positional signature: causal_conv1d_fn(x, weight, bias, ...) or causal_conv1d_update(x, conv_state, weight, bias, ...)
                        w_pos = 2 if _orig.__name__ == "causal_conv1d_update" else 1
                        b_pos = w_pos + 1
                        if len(new_args) > w_pos and torch.is_tensor(new_args[w_pos]) and new_args[w_pos].dtype != dt:
                            new_args[w_pos] = new_args[w_pos].to(dt)
                        if len(new_args) > b_pos and torch.is_tensor(new_args[b_pos]) and new_args[b_pos].dtype != dt:
                            new_args[b_pos] = new_args[b_pos].to(dt)
                        args = tuple(new_args)
                    return _orig(*args, **kwargs)
                _wrapped._spatial_v2_dtype_cast = True  # type: ignore[attr-defined]
                return _wrapped
            setattr(lin, fn_attr, _make_wrapper(orig_fn))

    conv = getattr(lin, "conv1d", None)
    if conv is not None and not getattr(conv, "_spatial_v2_dtype_hook", False):
        def _pre(mod: nn.Module, inp: Tuple[Any, ...]):
            x = inp[0]
            mod._saved_in_dtype = x.dtype  # type: ignore[attr-defined]
            if torch.is_tensor(x) and x.dtype != mod.weight.dtype:
                return (x.to(mod.weight.dtype), *inp[1:])
            return inp

        def _post(mod: nn.Module, _inp: Tuple[Any, ...], out: torch.Tensor):
            dt = getattr(mod, "_saved_in_dtype", out.dtype)
            return out.to(dt) if (torch.is_tensor(out) and out.dtype != dt) else out

        conv.register_forward_pre_hook(_pre)
        conv.register_forward_hook(_post)
        conv._spatial_v2_dtype_hook = True  # type: ignore[attr-defined]


def apply_fsdp2_mixed_precision(
    model: nn.Module,
    mesh: Optional[object] = None,
    reshard_after_forward: bool = True,
) -> Dict[str, int]:
    """Shard `SpatialV2Stage2Model` with PyTorch FSDP2 (`fully_shard`) preserving uniform dtype per FSDPParamGroup.

    Supports BOTH FP32 master weights (production 4x H100 — zero `lr=1e-5` BF16 AdamW underflow!)
    and mixed BF16/FP32 storage (single-GPU 48GB receipts):
      - Isolates FP32-protected modules (`linear_attn.{A_log, dt_bias, norm.weight}` + `conv1d` kept
        unsharded inside `linear_attn`'s FP32 group so fused `causal_conv1d_fn` ALWAYS sees a gathered
        plain tensor, never a sharded DTensor!, plus FP32 geometry heads `da3.cam_dec`, `da3.head`/
        `rel_dpt`, `depth_head`, `pose_head`, `geo_slots`) into `fp32_mp` groups.
      - Shards all other layers/projections with `MixedPrecisionPolicy(param_dtype=torch.bfloat16,
        reduce_dtype=torch.float32, cast_forward_inputs=False)` so forward/backward runs in BF16 while
        FP32 master parameters update accurately under AdamW.
    """
    from torch.distributed.fsdp import MixedPrecisionPolicy, fully_shard

    _register_fsdp2_pytree_dataclasses()

    if hasattr(model, "enforce_gated_deltanet_fp32"):
        model.enforce_gated_deltanet_fp32()

    # Never downcast FP32 inputs (e.g., Qwen3.5 vision/text rotary (cos, sin) embeddings, masks, or
    # geometry metadata) inside FSDP2 pre-forward hooks; autocast handles BF16 compute while
    # preserving exact parity between FSDP2 training and cold-reloaded BF16 deployment!
    bf16_mp = MixedPrecisionPolicy(
        param_dtype=torch.bfloat16,
        reduce_dtype=torch.float32,
        cast_forward_inputs=False,
    )
    bf16_nocast_mp = bf16_mp
    fp32_mp = MixedPrecisionPolicy(
        param_dtype=torch.float32,
        reduce_dtype=torch.float32,
        cast_forward_inputs=False,
    )
    fsdp_kw: Dict[str, Any] = {"reshard_after_forward": reshard_after_forward}
    if mesh is not None:
        fsdp_kw["mesh"] = mesh

    counts = {"bf16_groups": 0, "fp32_groups": 0}

    def _shard(mod: nn.Module, mp: MixedPrecisionPolicy, key: str) -> None:
        fully_shard(mod, mp_policy=mp, **fsdp_kw)
        counts[key] += 1

    # 1. Qwen3.5 language model layers:
    #    - Shard linear_attn.{in_proj_*, out_proj} in BF16 (called via __call__)
    #    - Keep linear_attn.conv1d unsharded as a child so `lin` owns {A_log, dt_bias, conv1d.weight}
    #      in one uniform FP32 group -> `self.conv1d.weight` is ALWAYS a gathered plain local Tensor
    #      when `causal_conv1d_fn` or eager `self.conv1d` runs!
    #    - Shard linear_attn.norm in FP32
    lm = getattr(model, "lm", None)
    if lm is not None and hasattr(lm, "model") and hasattr(lm.model, "language_model"):
        lm_text = lm.model.language_model
        for layer in lm_text.layers:
            lin = getattr(layer, "linear_attn", None)
            if lin is not None:
                if hasattr(lin, "conv1d") and lin.conv1d is not None:
                    lin.conv1d.float()
                _wrap_deltanet_conv1d_fp32_compat(lin)
                for child_name, child in lin.named_children():
                    if child_name == "conv1d":
                        # Deliberately NOT sharded separately: owned by `lin`'s FP32 FSDP group!
                        continue
                    child_params = list(child.parameters())
                    if not child_params:
                        continue
                    if child_name == "norm":
                        child.float()
                        _shard(child, fp32_mp, "fp32_groups")
                    else:
                        _shard(child, bf16_mp, "bf16_groups")
                # Remaining params on `lin` are strictly FP32 (`A_log`, `dt_bias`, and `conv1d.weight`)
                _shard(lin, fp32_mp, "fp32_groups")
            _shard(layer, bf16_mp, "bf16_groups")

        # Visual encoder blocks (all BF16 compute, FP32 master weights when initialized in FP32)
        visual = getattr(lm.model, "visual", None)
        if visual is not None and hasattr(visual, "blocks"):
            for blk in visual.blocks:
                if any(True for _ in blk.parameters()):
                    _shard(blk, bf16_mp, "bf16_groups")

    # 2. Frontend: shard FP32 geometry heads FIRST, then BF16 trunk blocks & frontend container
    front = getattr(model, "frontend", None)
    if front is not None:
        if hasattr(front, "fp32_geometry_submodules"):
            for _, geo_sub in front.fp32_geometry_submodules():
                if any(True for _ in geo_sub.parameters()):
                    _shard(geo_sub, fp32_mp, "fp32_groups")
        trunk = getattr(front, "trunk", None)
        if trunk is not None:
            # Shard DA3 ViT-G/14 backbone blocks in BF16 when present
            da3_mod = getattr(trunk, "da3", None)
            vit_blocks = None
            if da3_mod is not None and hasattr(da3_mod, "backbone") and hasattr(da3_mod.backbone, "pretrained"):
                vit_blocks = getattr(da3_mod.backbone.pretrained, "blocks", None)
            elif hasattr(trunk, "blocks"):
                vit_blocks = trunk.blocks
            if vit_blocks is not None:
                for blk in vit_blocks:
                    if any(True for _ in blk.parameters()):
                        _shard(blk, bf16_mp, "bf16_groups")
        if any(True for _ in front.parameters()):
            _shard(front, bf16_nocast_mp, "bf16_groups")

    # 2b. Optional QwenMicroGrounder (Spatial-V2 v1.0 L8 grounder) sharded cleanly in BF16 compute / FP32 master
    mg = getattr(model, "micro_grounder", None)
    if mg is not None and any(True for _ in mg.parameters()):
        _shard(mg, bf16_nocast_mp, "bf16_groups")

    # 2c. Optional scale_donor stays strict FP32 when enabled
    sd_mod = getattr(model, "scale_donor", None)
    if sd_mod is not None and any(True for _ in sd_mod.parameters()):
        _shard(sd_mod, fp32_mp, "fp32_groups")

    # 2d. Optional Stage-3 AuxSlotReadout computes in strict FP32 (absent -> no extra FSDP group)
    aux_mod = getattr(model, "aux_slot_readout", None)
    if aux_mod is not None and any(True for _ in aux_mod.parameters()):
        _shard(aux_mod, fp32_mp, "fp32_groups")

    # 3. Root model: all remaining unsharded params share uniform storage dtype (FP32 master or BF16)
    _shard(model, bf16_nocast_mp, "bf16_groups")
    return counts

try:
    from liger_kernel.transformers.fused_linear_cross_entropy import (  # type: ignore[import-not-found]
        LigerFusedLinearCrossEntropyLoss,
    )

    HAS_LIGER_FLCE = True
except Exception:
    LigerFusedLinearCrossEntropyLoss = None
    HAS_LIGER_FLCE = False


# ---------------------------------------------------------------------------
# LoRA & Memory-Efficient Fused / Chunked Cross-Entropy Primitives
# ---------------------------------------------------------------------------


class LoRALinear(nn.Module):
    """Low-rank adapter wrapping a frozen base `nn.Linear`.

    Note: Because the front-end -> LLM visual fusion is gated by `torch.tanh(fusion_gate)`
    with `fusion_gate = 0.0` at Step 0, initializing `lora_B` with a tiny non-zero std (`1e-3`)
    preserves exact `0.0` Step-0 perturbation to Qwen3.5 logits while ensuring BOTH `lora_A`
    and `lora_B` receive non-zero finite gradients on the very first backward pass.
    """

    def __init__(
        self,
        base: nn.Linear,
        rank: int = 16,
        alpha: float = 32.0,
        lora_b_init_std: float = 1e-3,
    ) -> None:
        super().__init__()
        self.base = base
        self.base.requires_grad_(False)
        self.rank = rank
        self.alpha = alpha
        self.scaling = float(alpha) / float(max(rank, 1))
        self.lora_A = nn.Linear(base.in_features, rank, bias=False, dtype=base.weight.dtype, device=base.weight.device)
        self.lora_B = nn.Linear(rank, base.out_features, bias=False, dtype=base.weight.dtype, device=base.weight.device)
        nn.init.kaiming_uniform_(self.lora_A.weight, a=math.sqrt(5))
        if lora_b_init_std > 0.0:
            nn.init.normal_(self.lora_B.weight, mean=0.0, std=lora_b_init_std)
        else:
            nn.init.zeros_(self.lora_B.weight)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        base_out = self.base(x)
        lora_out = self.lora_B(self.lora_A(x.to(self.lora_A.weight.dtype))) * self.scaling
        return base_out + lora_out.to(base_out.dtype)


def inject_lora_into_module(
    module: nn.Module,
    target_suffixes: Tuple[str, ...] = ("qkv", "proj", "q_proj", "k_proj", "v_proj", "o_proj"),
    rank: int = 16,
    alpha: float = 32.0,
    lora_b_init_std: float = 1e-3,
) -> int:
    """Replace matching `nn.Linear` submodules in-place with `LoRALinear` wrappers."""
    if rank <= 0:
        return 0
    replaced = 0
    for name, child in list(module.named_children()):
        if isinstance(child, nn.Linear) and any(name == s or name.endswith(s) for s in target_suffixes):
            setattr(module, name, LoRALinear(child, rank=rank, alpha=alpha, lora_b_init_std=lora_b_init_std))
            replaced += 1
        else:
            replaced += inject_lora_into_module(
                child,
                target_suffixes=target_suffixes,
                rank=rank,
                alpha=alpha,
                lora_b_init_std=lora_b_init_std,
            )
    return replaced


def compute_lm_cross_entropy(
    hidden_states: torch.Tensor,
    lm_head: nn.Linear,
    labels: torch.Tensor,
    chunk_tokens: int = 128,
    use_liger_if_available: bool = True,
) -> torch.Tensor:
    """Compute causal LM next-token CE strictly on assistant tokens (`labels != -100`).

    Uses Liger-Kernel fused linear cross-entropy if installed; otherwise computes logits in
    small token chunks so Qwen3.5-9B's 248,320-vocab logit matrix is never materialized in full.
    Always touches `lm_head.weight` so DDP/FSDP2 never sees an unused `lm_head` parameter.
    """
    # Causal shift: position t predicts label at t + 1
    shift_h = hidden_states[:, :-1, :].contiguous().reshape(-1, hidden_states.shape[-1])
    shift_y = labels[:, 1:].contiguous().reshape(-1)
    valid_mask = shift_y != -100
    valid_count = int(valid_mask.sum().item())

    if valid_count == 0:
        # Touch lm_head weight & hidden_states with zero multiplier to preserve graph connectivity
        dummy_logit = F.linear(shift_h[:1], lm_head.weight, lm_head.bias)
        return dummy_logit.float().sum() * 0.0

    h_valid = shift_h[valid_mask]
    y_valid = shift_y[valid_mask]

    if use_liger_if_available and HAS_LIGER_FLCE and LigerFusedLinearCrossEntropyLoss is not None and h_valid.is_cuda:
        flce = LigerFusedLinearCrossEntropyLoss(ignore_index=-100, reduction="mean")
        return flce(lm_head.weight, h_valid, y_valid, lm_head.bias)

    total_nll = h_valid.new_zeros((), dtype=torch.float32)
    for start in range(0, h_valid.shape[0], chunk_tokens):
        end = min(start + chunk_tokens, h_valid.shape[0])
        logits_chunk = F.linear(h_valid[start:end], lm_head.weight, lm_head.bias).float()
        total_nll = total_nll + F.cross_entropy(
            logits_chunk, y_valid[start:end], ignore_index=-100, reduction="sum"
        )
    return total_nll / float(valid_count)


# ---------------------------------------------------------------------------
# Front-End Interfaces: Arm B (`corresp_stem`) & Arm C (`da3_nested`)
# ---------------------------------------------------------------------------


@dataclass
class FrontendOutput:
    vis_delta: torch.Tensor  # [B, N, Hm*Wm, lm_hidden_size] (exact 0.0 when fusion_gate == 0)
    cam_delta: torch.Tensor  # [B, N, lm_hidden_size] (exact 0.0 when fusion_gate == 0)
    h_bridged: torch.Tensor  # [B, N, Hm*Wm, lm_hidden_size] (un-gated bridge tokens)
    h_vis_front: torch.Tensor  # [B, N, Hm, Wm, d_geo]
    h_cam_front: torch.Tensor  # [B, N, d_geo]
    fine_geo: torch.Tensor  # [B, N, H2, W2, fine_dim]
    fusion_gate_value: torch.Tensor  # scalar tensor
    native_geo: Optional[NativeGeometryOutput] = None
    slots_out: Optional[GeoControlSlotsOutput] = None
    trunk_out: Optional[ArmCTrunkOutput] = None


class CorrespStemFrontend(nn.Module):
    """Arm B (`corresp_stem`): DA3 DINOv2-L/14 + EpiAdapter + zero-init gated fusion into Qwen3.5."""

    def __init__(
        self,
        epi_cfg: EpiAdapterConfig,
        lm_hidden_size: int,
        da3_ckpt: Optional[str | Path] = DEFAULT_DA3_CKPT,
        gradient_checkpointing: bool = True,
        tiny: bool = False,
        freeze_encoder: bool = False,
        allow_compact_fallback: bool = False,
    ) -> None:
        super().__init__()
        self.epi_cfg = epi_cfg
        self.lm_hidden_size = lm_hidden_size
        self.d_geo = epi_cfg.d_model
        self.fine_dim = epi_cfg.fine_dim
        self.tiny = tiny

        use_real_dinov2 = False
        import_err: Optional[Exception] = None
        if (not tiny) and da3_ckpt is not None and os.path.isfile(str(da3_ckpt)):
            try:
                _ensure_da3_importable()
                import depth_anything_3  # noqa: F401
                use_real_dinov2 = True
            except Exception as exc:
                import_err = exc
                use_real_dinov2 = False

        if (not tiny) and (not use_real_dinov2) and (not allow_compact_fallback):
            if import_err is not None:
                raise ImportError(
                    f"CorrespStemFrontend refuses silent tiny fallback when tiny=False "
                    f"(depth_anything_3 import failed: {import_err})."
                ) from import_err
            raise FileNotFoundError(
                f"CorrespStemFrontend refuses silent tiny fallback when tiny=False "
                f"(da3_ckpt={da3_ckpt!r} missing). Pass a valid DA3 checkpoint, set tiny=True for unit tests, "
                f"or pass allow_compact_fallback=True explicitly."
            )

        self.encoder = DA3CorrespStemEncoder(
            out_layers=(7, 15, 23),
            ckpt_path=da3_ckpt if use_real_dinov2 else None,
            gradient_checkpointing=gradient_checkpointing,
            tiny=(not use_real_dinov2),
            tiny_dim=epi_cfg.vit_hidden_size,
        )
        if freeze_encoder:
            self.encoder.requires_grad_(False)

        self.epi_adapter = EpiAdapter(epi_cfg, lm_hidden_size=lm_hidden_size)
        # Freeze EpiAdapter's legacy linear projections; we use our gated bridge below
        for proj in (self.epi_adapter.out_patch_proj, self.epi_adapter.out_cam_proj):
            proj.requires_grad_(False)

        self.bridge_norm = RMSNorm(self.d_geo)
        self.bridge_patch_proj = nn.Linear(self.d_geo, lm_hidden_size, bias=True)
        self.bridge_cam_proj = nn.Linear(self.d_geo, lm_hidden_size, bias=True)
        nn.init.normal_(self.bridge_patch_proj.weight, mean=0.0, std=0.02)
        nn.init.zeros_(self.bridge_patch_proj.bias)
        nn.init.normal_(self.bridge_cam_proj.weight, mean=0.0, std=0.02)
        nn.init.zeros_(self.bridge_cam_proj.bias)

        # Residual coupling back into front-end GeoHeads so bridge_patch/cam_proj receive
        # non-zero finite gradients on Step 0 even when fusion_gate == 0.0
        self.bridge_to_geo_vis = nn.Linear(lm_hidden_size, self.d_geo, bias=False)
        self.bridge_to_geo_cam = nn.Linear(lm_hidden_size, self.d_geo, bias=False)
        nn.init.normal_(self.bridge_to_geo_vis.weight, mean=0.0, std=0.02)
        nn.init.normal_(self.bridge_to_geo_cam.weight, mean=0.0, std=0.02)

        # Zero-init multiplicative gate: guarantees exact 0.0 perturbation to Qwen3.5 at step 0
        self.fusion_gate = nn.Parameter(torch.zeros(1))

    def no_weight_decay_parameters(self) -> List[nn.Parameter]:
        return [self.fusion_gate]

    def set_gate_zero(self) -> None:
        with torch.no_grad():
            self.fusion_gate.zero_()

    def forward(self, rgb_da3: torch.Tensor, viewset: ViewSetBatch) -> FrontendOutput:
        bsz, n_views = rgb_da3.shape[:2]
        taps = self.encoder(rgb_da3)
        epi_out = self.epi_adapter(taps, viewset=viewset)
        h2, w2 = epi_out.fine_geo.shape[2], epi_out.fine_geo.shape[3]
        hm, wm = h2 // 2, w2 // 2

        epi_normed = self.bridge_norm(self.epi_adapter.out_norm(epi_out.epi_tokens))
        h_cam_raw = epi_normed[:, :, 0, :]  # [B, N, d_geo]
        h_vis_flat = epi_normed[:, :, 1:, :]  # [B, N, Hm*Wm, d_geo]

        h_bridged = self.bridge_patch_proj(h_vis_flat)  # [B, N, Hm*Wm, D_lm]
        cam_bridged = self.bridge_cam_proj(h_cam_raw)  # [B, N, D_lm]

        if viewset.view_mask is not None:
            vm = viewset.view_mask.to(h_bridged.dtype)
            h_bridged = h_bridged * vm[:, :, None, None]
            cam_bridged = cam_bridged * vm.unsqueeze(-1)

        gate = torch.tanh(self.fusion_gate.to(h_bridged.dtype))
        vis_delta = gate * h_bridged
        cam_delta = gate * cam_bridged

        h_vis_front = (h_vis_flat + 0.1 * self.bridge_to_geo_vis(h_bridged)).reshape(
            bsz, n_views, hm, wm, self.d_geo
        )
        h_cam_front = h_cam_raw + 0.1 * self.bridge_to_geo_cam(cam_bridged)

        return FrontendOutput(
            vis_delta=vis_delta,
            cam_delta=cam_delta,
            h_bridged=h_bridged,
            h_vis_front=h_vis_front,
            h_cam_front=h_cam_front,
            fine_geo=epi_out.fine_geo,
            fusion_gate_value=gate.detach(),
        )


class _CompactAlternatingTrunk(nn.Module):
    """Fallback / synthetic / tiny multi-view alternating-attention trunk matching DA3-Nested interface."""

    def __init__(
        self,
        hidden_size: int = 384,
        num_blocks: int = 4,
        num_heads: int = 6,
        patch_size: int = 14,
    ) -> None:
        super().__init__()
        self.hidden_size = hidden_size
        self.cat_dim = hidden_size * 2
        self.patch_size = patch_size
        self.patch_embed = nn.Conv2d(3, hidden_size, kernel_size=patch_size, stride=patch_size)
        self.cam_token = nn.Parameter(torch.randn(1, 1, 1, hidden_size) * 0.02)
        self.blocks = nn.ModuleList(
            [EpiBlock(hidden_size, num_heads=num_heads, mlp_ratio=2.0) for _ in range(num_blocks)]
        )
        self.norm = RMSNorm(hidden_size)

    def forward(
        self, rgb_da3: torch.Tensor, view_mask: Optional[torch.Tensor] = None
    ) -> Tuple[torch.Tensor, torch.Tensor, int, int]:
        bsz, n_views, _, h, w = rgb_da3.shape
        h2, w2 = h // self.patch_size, w // self.patch_size
        p = self.patch_embed(rgb_da3.reshape(bsz * n_views, 3, h, w))
        patches = p.flatten(2).transpose(1, 2).reshape(bsz, n_views, h2 * w2, self.hidden_size)
        toks = torch.cat([self.cam_token.expand(bsz, n_views, 1, self.hidden_size), patches], dim=2)
        local_toks = toks
        for idx, blk in enumerate(self.blocks):
            toks = blk(toks, hm=h2, wm=w2, view_mask=view_mask)
            if idx == 0:
                local_toks = toks
        cat_toks = torch.cat([self.norm(local_toks), self.norm(toks)], dim=-1)
        return cat_toks[:, :, 1:, :], cat_toks[:, :, 0, :], h2, w2


class DA3NestedBridge(nn.Module):
    """Arm C (`da3_nested`): Pre-trained multi-view DA3-Nested alternating-attention trunk + VLM bridge.

    Supports:
      - Pre-trained `model.da3.backbone.pretrained` (40L ViT-G/14 alternating intra/cross-view attention)
        or compact multi-view alternating trunk when `tiny=True` or `da3_ckpt=None`.
      - Selective unfreezing of the last `unfreeze_last_k` blocks + LoRA (`lora_rank`) on attention layers.
      - Zero-init `fusion_gate` into the Qwen3.5 visual stream (`gate=0` at Step 0 preserves exact
        `step-544` / `Qwen3.5-9B` logits).
    """

    def __init__(
        self,
        epi_cfg: EpiAdapterConfig,
        lm_hidden_size: int,
        da3_ckpt: Optional[str | Path] = DEFAULT_DA3_CKPT,
        lora_rank: int = 16,
        lora_alpha: float = 32.0,
        unfreeze_last_k: int = 2,
        gradient_checkpointing: bool = True,
        tiny: bool = False,
        allow_compact_fallback: bool = False,
        skip_pretrained_load: bool = False,
    ) -> None:
        super().__init__()
        self.epi_cfg = epi_cfg
        self.lm_hidden_size = lm_hidden_size
        self.d_geo = epi_cfg.d_model
        self.fine_dim = epi_cfg.fine_dim
        self.patch_size = 14
        self.gradient_checkpointing = gradient_checkpointing
        self.tiny = tiny
        self.lora_rank = lora_rank
        self.unfreeze_last_k = unfreeze_last_k

        has_ckpt = (da3_ckpt is not None) and os.path.isfile(str(da3_ckpt))
        use_real_da3 = (not tiny) and (skip_pretrained_load or has_ckpt)
        if (not tiny) and (not use_real_da3) and (not allow_compact_fallback):
            raise FileNotFoundError(
                f"DA3NestedBridge refuses silent compact dummy fallback when tiny=False "
                f"(da3_ckpt={da3_ckpt!r} missing). Pass a valid DA3 model.safetensors, "
                f"set tiny=True for unit tests, or pass allow_compact_fallback=True explicitly."
            )
        self.use_real_da3 = use_real_da3

        if use_real_da3:
            _ensure_da3_importable()
            from depth_anything_3.model.dinov2.dinov2 import DinoV2

            self.da3_cat_dim = 3072  # cat_token=True (local 1536 + global 1536)
            self.backbone = DinoV2(
                name="vitg",
                out_layers=[39],
                alt_start=13,
                qknorm_start=13,
                rope_start=13,
                cat_token=True,
            )
            if not skip_pretrained_load:
                self._load_da3_nested_weights(str(da3_ckpt))
            # Freeze base trunk, then selectively unfreeze last k blocks and inject LoRA
            self.backbone.requires_grad_(False)
            blocks = self.backbone.pretrained.blocks
            n_blk = len(blocks)
            k_unfreeze = max(0, min(unfreeze_last_k, n_blk))
            if lora_rank > 0:
                start_lora = max(13, n_blk - max(k_unfreeze, 4))
                for b_idx in range(start_lora, n_blk):
                    inject_lora_into_module(
                        blocks[b_idx],
                        target_suffixes=("qkv", "proj"),
                        rank=lora_rank,
                        alpha=lora_alpha,
                    )
            if k_unfreeze > 0:
                for b_idx in range(n_blk - k_unfreeze, n_blk):
                    for p in blocks[b_idx].parameters():
                        p.requires_grad_(True)
                for p in self.backbone.pretrained.norm.parameters():
                    p.requires_grad_(True)
        else:
            trunk_dim = epi_cfg.vit_hidden_size if tiny else 384
            num_heads = epi_cfg.num_heads if tiny else 6
            num_blocks = 3 if tiny else 4
            self.backbone = _CompactAlternatingTrunk(
                hidden_size=trunk_dim,
                num_blocks=num_blocks,
                num_heads=num_heads,
                patch_size=14,
            )
            self.da3_cat_dim = self.backbone.cat_dim
            self.backbone.requires_grad_(False)
            blocks = self.backbone.blocks
            n_blk = len(blocks)
            k_unfreeze = max(0, min(unfreeze_last_k, n_blk))
            if lora_rank > 0:
                for b_idx in range(max(0, n_blk - max(k_unfreeze, 2)), n_blk):
                    inject_lora_into_module(
                        blocks[b_idx],
                        target_suffixes=("qkv", "proj"),
                        rank=min(lora_rank, trunk_dim // 2),
                        alpha=lora_alpha,
                    )
            if k_unfreeze > 0:
                for b_idx in range(n_blk - k_unfreeze, n_blk):
                    for p in blocks[b_idx].parameters():
                        p.requires_grad_(True)
                for p in self.backbone.norm.parameters():
                    p.requires_grad_(True)
            self.backbone.cam_token.requires_grad_(True)

        # Fine-resolution (H2, W2) and merged-resolution (Hm, Wm) geometric projections
        self.fine_norm = RMSNorm(self.da3_cat_dim)
        self.fine_proj = nn.Linear(self.da3_cat_dim, self.fine_dim)
        self.downsample = nn.Conv2d(self.fine_dim, self.d_geo, kernel_size=2, stride=2)
        self.cam_in_proj = nn.Linear(self.da3_cat_dim, self.d_geo)
        self.geo_norm = RMSNorm(self.d_geo)

        # Bridge to Qwen3.5 LLM visual stream (D_lm = 4096)
        self.bridge_norm = RMSNorm(self.d_geo)
        self.bridge_patch_proj = nn.Linear(self.d_geo, lm_hidden_size, bias=True)
        self.bridge_cam_proj = nn.Linear(self.d_geo, lm_hidden_size, bias=True)
        nn.init.normal_(self.bridge_patch_proj.weight, mean=0.0, std=0.02)
        nn.init.zeros_(self.bridge_patch_proj.bias)
        nn.init.normal_(self.bridge_cam_proj.weight, mean=0.0, std=0.02)
        nn.init.zeros_(self.bridge_cam_proj.bias)

        self.bridge_to_geo_vis = nn.Linear(lm_hidden_size, self.d_geo, bias=False)
        self.bridge_to_geo_cam = nn.Linear(lm_hidden_size, self.d_geo, bias=False)
        nn.init.normal_(self.bridge_to_geo_vis.weight, mean=0.0, std=0.02)
        nn.init.normal_(self.bridge_to_geo_cam.weight, mean=0.0, std=0.02)

        # Zero-init multiplicative gate: exact 0.0 perturbation to Qwen3.5 at step 0
        self.fusion_gate = nn.Parameter(torch.zeros(1))

    def _load_da3_nested_weights(self, ckpt_path: str) -> int:
        prefix = "model.da3.backbone.pretrained."
        sd: Dict[str, torch.Tensor] = {}
        with safe_open(ckpt_path, framework="pt", device="cpu") as f:
            for k in f.keys():
                if k.startswith(prefix):
                    sd[k[len(prefix) :]] = f.get_tensor(k)
        self.backbone.pretrained.load_state_dict(sd, strict=True)
        return len(sd)

    def no_weight_decay_parameters(self) -> List[nn.Parameter]:
        return [self.fusion_gate]

    def set_gate_zero(self) -> None:
        with torch.no_grad():
            self.fusion_gate.zero_()

    def forward(self, rgb_da3: torch.Tensor, viewset: ViewSetBatch) -> FrontendOutput:
        bsz, n_views, _, h, w = rgb_da3.shape
        h2, w2 = h // self.patch_size, w // self.patch_size
        hm, wm = h2 // 2, w2 // 2

        if self.use_real_da3:
            # Single-pass collective-order-safe DA3 ViT-G/14 execution (NEVER loops per sample on view_mask!)
            vit = self.backbone.pretrained
            vm_b = (
                viewset.view_mask.to(device=rgb_da3.device).bool()
                if viewset.view_mask is not None
                else torch.ones((bsz, n_views), dtype=torch.bool, device=rgb_da3.device)
            )
            all_valid = bool(vm_b.all().item())
            rgb_in = (
                rgb_da3
                if all_valid
                else torch.where(vm_b[:, :, None, None, None], rgb_da3, torch.zeros_like(rgb_da3))
            )
            x = vit.prepare_tokens_with_masks(rgb_in)
            toks_per_view = x.shape[2]
            global_attn_mask = ArmCPretrainedTrunk._build_view_global_attn_mask(
                view_mask=vm_b,
                bsz=bsz,
                n_views=n_views,
                tokens_per_view=toks_per_view,
                streaming_causal=False,
                device=x.device,
            )
            pos, pos_nodiff = vit._prepare_rope(bsz, n_views, h, w, x.device)
            local_x = x
            patch_start = 1 + vit.num_register_tokens
            for i, blk in enumerate(vit.blocks):
                g_pos, l_pos = (None, None) if (i < vit.rope_start or vit.rope is None) else (pos_nodiff, pos)
                if vit.alt_start != -1 and i == vit.alt_start:
                    first_v = vm_b.long().argmax(dim=1)
                    is_ref = torch.arange(n_views, device=x.device).unsqueeze(0) == first_v.unsqueeze(1)
                    ref_tok = vit.camera_token[:, :1].expand(bsz, n_views, -1)
                    src_tok = vit.camera_token[:, 1:].expand(bsz, n_views, -1)
                    x = x.clone()
                    x[:, :, 0] = torch.where(is_ref.unsqueeze(-1), ref_tok, src_tok).to(dtype=x.dtype)
                if vit.alt_start != -1 and i >= vit.alt_start and i % 2 == 1:
                    x = vit.process_attention(x, blk, "global", pos=g_pos, attn_mask=global_attn_mask)
                else:
                    x = vit.process_attention(x, blk, "local", pos=l_pos)
                    local_x = x
            out_39 = torch.cat([local_x, x], dim=-1)
            cam_toks = out_39[:, :, 0]
            patch_toks = torch.cat(
                [out_39[..., : vit.embed_dim], vit.norm(out_39[..., vit.embed_dim :])],
                dim=-1,
            )[..., patch_start:, :]
            if not all_valid:
                patch_toks = torch.where(vm_b[:, :, None, None], patch_toks, torch.zeros_like(patch_toks))
                cam_toks = torch.where(vm_b[:, :, None], cam_toks, torch.zeros_like(cam_toks))
        else:
            patch_toks, cam_toks, h2, w2 = self.backbone(rgb_da3, view_mask=viewset.view_mask)

        fine_geo = self.fine_proj(self.fine_norm(patch_toks)).reshape(bsz, n_views, h2, w2, self.fine_dim)
        if viewset.view_mask is not None:
            fine_geo = fine_geo * viewset.view_mask[:, :, None, None, None].to(fine_geo.dtype)

        ds = self.downsample(fine_geo.reshape(bsz * n_views, h2, w2, self.fine_dim).permute(0, 3, 1, 2))
        h_vis_flat = self.geo_norm(ds.permute(0, 2, 3, 1).reshape(bsz, n_views, hm * wm, self.d_geo))
        h_cam_raw = self.geo_norm(self.cam_in_proj(cam_toks) + h_vis_flat.mean(dim=2))

        vis_normed = self.bridge_norm(h_vis_flat)
        cam_normed = self.bridge_norm(h_cam_raw)
        h_bridged = self.bridge_patch_proj(vis_normed)
        cam_bridged = self.bridge_cam_proj(cam_normed)

        if viewset.view_mask is not None:
            vm = viewset.view_mask.to(h_bridged.dtype)
            h_bridged = h_bridged * vm[:, :, None, None]
            cam_bridged = cam_bridged * vm.unsqueeze(-1)

        gate = torch.tanh(self.fusion_gate.to(h_bridged.dtype))
        vis_delta = gate * h_bridged
        cam_delta = gate * cam_bridged

        h_vis_front = (h_vis_flat + 0.1 * self.bridge_to_geo_vis(h_bridged)).reshape(
            bsz, n_views, hm, wm, self.d_geo
        )
        h_cam_front = h_cam_raw + 0.1 * self.bridge_to_geo_cam(cam_bridged)

        return FrontendOutput(
            vis_delta=vis_delta,
            cam_delta=cam_delta,
            h_bridged=h_bridged,
            h_vis_front=h_vis_front,
            h_cam_front=h_cam_front,
            fine_geo=fine_geo,
            fusion_gate_value=gate.detach(),
        )


class ArmCNativeFrontend(nn.Module):
    """Unified G0 End-to-End Frontend: Unmodified Arm C + Native Metric Depth/Pose/Scale + GeoControlSlots.

    Architecture contract:
      1. Exact `ArmCPretrainedTrunk` (40L DA3 ViT-G/14, `alt_start=13`, `CameraDec`, relative `DualDPT`,
         calibrated RoPE, strict 100% pretrained key check, ZERO silent fallback, NO `da3_metric` ViT!)
         or explicit `TinyArmCTrunk` strictly when `tiny=True`.
      2. `NativeMetricDepthHead` + `NativePoseScaleGravityHead`: live fp32 metric log-depth `z0`,
         single focal scaling `zK`, positive shared translation scale `s_cam`, live view-0 rotated
         soft-pooled `+Z`-up gravity, single continuous confidence-weighted `ScaleAnchor`, live `P_world`
         and Plucker rays (ZERO `.detach()` anywhere!).
      3. `GeoControlSlots` (`K=32`: 1 camera/scale + 31 entity slots) when `use_geo_slots=True`.
      4. Gated residual fusion `tanh(g) * W(geometry)` with `g=0` and normal-init `W(geometry)`
         encoding `Arm C` tokens + live `P_world`, depth/conf, floor, 4D rigidity/flow, Plucker rays,
         pose, gravity, and scale so:
         - At `g=0`: exact `0.0` Step-0 perturbation to Qwen3.5 visual stream & parent logits,
           while `fusion_gate.grad != 0`.
         - Once `g != 0`: `action_loss` or `qa_loss` ALONE flows finite non-zero gradients end-to-end
           into every upstream module (`Arm C` trunk, native depth, pose, `s_cam`, gravity, slots).
    """

    def __init__(
        self,
        epi_cfg: EpiAdapterConfig,
        native_depth_cfg: NativeDepthConfig,
        geo_slots_cfg: GeoControlSlotsConfig,
        lm_hidden_size: int,
        da3_ckpt: Optional[str | Path] = DEFAULT_DA3_DIR,
        da3_arch_config: Optional[Dict[str, Any]] = None,
        arm_c_ckpt: Optional[str | Path] = None,
        trunk_mode: Literal["last4", "lora16", "frozen"] = "last4",
        rope_max_coord: int = 27,
        lora_rank: int = 16,
        use_geo_slots: bool = True,
        arm_c_attention_mode: ArmCAttentionMode = "legacy",
        skip_pretrained_load: bool = False,
        tiny: bool = False,
    ) -> None:
        super().__init__()
        self.epi_cfg = epi_cfg
        self.native_depth_cfg = native_depth_cfg
        self.geo_slots_cfg = geo_slots_cfg
        self.lm_hidden_size = lm_hidden_size
        self.d_geo = epi_cfg.d_model
        self.fine_dim = epi_cfg.fine_dim
        self.use_geo_slots = use_geo_slots
        self.arm_c_attention_mode: ArmCAttentionMode = arm_c_attention_mode
        self.tiny = tiny
        self.load_manifest: Optional[ArmCLoadManifest] = None

        if tiny:
            self.trunk: ArmCPretrainedTrunk | TinyArmCTrunk = TinyArmCTrunk(
                hidden_size=epi_cfg.vit_hidden_size,
                num_heads=epi_cfg.num_heads,
                patch_size=14,
                trunk_mode=trunk_mode,
                lora_rank=min(lora_rank, max(2, epi_cfg.vit_hidden_size // 4)),
            )
            self.load_manifest = self.trunk.load_manifest
            d_in = self.trunk.d_cat
        else:
            da3_src = da3_ckpt if da3_ckpt is not None else DEFAULT_DA3_DIR
            self.trunk = ArmCPretrainedTrunk(
                da3_path=da3_src,
                da3_arch_config=da3_arch_config,
                delta_ckpt=None,
                trunk_mode=trunk_mode,
                rope_max_coord=rope_max_coord,
                lora_rank=lora_rank,
                include_metric_teacher=False,  # Distilled native head replaces exported da3_metric ViT!
                compute_file_hashes=not skip_pretrained_load,
                skip_pretrained_load=skip_pretrained_load,
            )
            self.load_manifest = self.trunk.load_manifest
            d_in = self.trunk.d_cat

        # Sync NativeDepthConfig.d_in with trunk output dimension
        depth_cfg = NativeDepthConfig(
            d_in=d_in,
            d_hidden=native_depth_cfg.d_hidden,
            min_depth=native_depth_cfg.min_depth,
            max_depth=native_depth_cfg.max_depth,
            min_log_var=native_depth_cfg.min_log_var,
            max_log_var=native_depth_cfg.max_log_var,
            max_rot_step_rad=native_depth_cfg.max_rot_step_rad,
            max_trans_step_m=native_depth_cfg.max_trans_step_m,
            max_fov_step=native_depth_cfg.max_fov_step,
            flow_horizons=native_depth_cfg.flow_horizons,
            depth_fov_norm=native_depth_cfg.depth_fov_norm,
            use_scale_anchor=native_depth_cfg.use_scale_anchor,
            use_4d_flow=native_depth_cfg.use_4d_flow,
            rope_max_coord=native_depth_cfg.rope_max_coord,
        )
        self.depth_head = NativeMetricDepthHead(depth_cfg)
        self.pose_head = NativePoseScaleGravityHead(depth_cfg)

        if use_geo_slots:
            if getattr(geo_slots_cfg, "implementation", "legacy") == "structured_se3":
                self.geo_slots: Optional[GeoControlSlots | StructuredSE3ControlSlots] = StructuredSE3ControlSlots(
                    cfg=geo_slots_cfg,
                    d_patch_in=d_in,
                    d_text_in=lm_hidden_size,
                    d_vis_semantic=lm_hidden_size,
                )
            else:
                self.geo_slots = GeoControlSlots(
                    cfg=geo_slots_cfg,
                    d_patch_in=d_in,
                    d_text_in=lm_hidden_size,
                )
        else:
            self.geo_slots = None

        # Live geometry channels fused onto (H2, W2):
        # pmap_world(3) + log_depth(1) + conf(1) + floor_prob(1) + p_stat(1) + delta_p_obj(3*H) + plucker_fine(6)
        n_horiz = len(depth_cfg.flow_horizons)
        self.geo_pixel_dim = 3 + 1 + 1 + 1 + 1 + 3 * n_horiz + 6

        self.fine_norm = RMSNorm(d_in + self.geo_pixel_dim)
        self.fine_proj = nn.Linear(d_in + self.geo_pixel_dim, self.fine_dim)
        self.downsample = nn.Conv2d(self.fine_dim, self.d_geo, kernel_size=2, stride=2)

        # Camera + scale + gravity + pose summary injected into camera & visual bridge
        # [cam_tokens(d_in), rot_6d(6), trans_canon(3), gravity(3), log_fx_w(1), log_fy_h(1), log_s_cam(1), log_s_anchor(1)]
        self.cam_in_proj = nn.Linear(d_in + 16, self.d_geo)
        self.geo_norm = RMSNorm(self.d_geo)

        # Normal-init bridge W(geometry) + single zero-init fusion_gate (never double zero-init!)
        self.bridge_norm = RMSNorm(self.d_geo)
        self.bridge_patch_proj = nn.Linear(self.d_geo, lm_hidden_size, bias=True)
        self.bridge_cam_proj = nn.Linear(self.d_geo, lm_hidden_size, bias=True)
        nn.init.normal_(self.bridge_patch_proj.weight, mean=0.0, std=0.02)
        nn.init.zeros_(self.bridge_patch_proj.bias)
        nn.init.normal_(self.bridge_cam_proj.weight, mean=0.0, std=0.02)
        nn.init.zeros_(self.bridge_cam_proj.bias)

        self.fusion_gate = nn.Parameter(torch.zeros(1))

        # P0.2: Fail closed if an explicit arm_c_ckpt path was provided and is missing!
        if arm_c_ckpt is not None and str(arm_c_ckpt) != "":
            if not os.path.isfile(str(arm_c_ckpt)):
                raise FileNotFoundError(
                    f"Explicit arm_c_ckpt path does not exist (refusing silent skip): {arm_c_ckpt!r}"
                )
            self.load_arm_c_checkpoint(arm_c_ckpt)

    def fp32_geometry_submodules(self) -> List[Tuple[str, nn.Module]]:
        """All geometry/camera/depth/slot submodules whose storage & compute MUST stay strict fp32."""
        subs: List[Tuple[str, nn.Module]] = []
        if hasattr(self.trunk, "fp32_protected_submodules"):
            for idx, item in enumerate(self.trunk.fp32_protected_submodules()):
                if isinstance(item, tuple) and len(item) == 2:
                    sub_name, sub_mod = item
                    subs.append((f"trunk.{sub_name}", sub_mod))
                elif isinstance(item, nn.Module):
                    # Resolve attribute name inside self.trunk if possible
                    resolved = f"fp32_sub_{idx}"
                    for cand_name, cand_mod in self.trunk.named_modules():
                        if cand_mod is item and cand_name:
                            resolved = cand_name
                            break
                    subs.append((f"trunk.{resolved}", item))
        subs.append(("depth_head", self.depth_head))
        subs.append(("pose_head", self.pose_head))
        if self.geo_slots is not None:
            subs.append(("geo_slots", self.geo_slots))
        return subs

    def _snapshot_fp32_geometry(self) -> List[Tuple[nn.Parameter, torch.Tensor]]:
        saved: List[Tuple[nn.Parameter, torch.Tensor]] = []
        for _, sub in self.fp32_geometry_submodules():
            for p in sub.parameters():
                saved.append((p, p.data.float().clone()))
        return saved

    def _restore_fp32_geometry(self, saved: List[Tuple[nn.Parameter, torch.Tensor]]) -> None:
        for p, orig_fp32 in saved:
            p.data = orig_fp32.to(device=p.device, dtype=torch.float32)

    def enforce_fp32_geometry(self) -> "ArmCNativeFrontend":
        for _, sub in self.fp32_geometry_submodules():
            for p in sub.parameters():
                if p.dtype != torch.float32:
                    p.data = p.data.to(dtype=torch.float32)
            for b_name, buf in list(sub.named_buffers()):
                if buf is not None and buf.is_floating_point() and buf.dtype != torch.float32:
                    # Navigate parent module for nested buffers
                    parts = b_name.split(".")
                    parent = sub
                    for part in parts[:-1]:
                        parent = getattr(parent, part)
                    parent._buffers[parts[-1]] = buf.to(dtype=torch.float32)
        return self

    def to(self, *args, **kwargs) -> "ArmCNativeFrontend":
        saved = self._snapshot_fp32_geometry()
        super().to(*args, **kwargs)
        self._restore_fp32_geometry(saved)
        return self.enforce_fp32_geometry()

    def bfloat16(self) -> "ArmCNativeFrontend":
        saved = self._snapshot_fp32_geometry()
        super().bfloat16()
        self._restore_fp32_geometry(saved)
        return self.enforce_fp32_geometry()

    def half(self) -> "ArmCNativeFrontend":
        saved = self._snapshot_fp32_geometry()
        super().half()
        self._restore_fp32_geometry(saved)
        return self.enforce_fp32_geometry()

    def load_arm_c_checkpoint(self, ckpt_path: str | Path) -> ArmCLoadManifest:
        """Load trained Stage-1A Arm C (`train_arm_c.py`) or Stage-1B native checkpoint with strict trunk checks."""
        if not isinstance(self.trunk, ArmCPretrainedTrunk):
            raise RuntimeError("Cannot load real Arm C checkpoint into TinyArmCTrunk.")
        self.enforce_fp32_geometry()

        # Stage-1A `train_arm_c.py` checkpoints include `vlm_bridge.*` alongside legacy Stage-1A heads.
        # Stage-1B-Geom v5 checkpoints (`train_stage1b_geom.py`) store trunk + native `depth_head.*` +
        # `pose_head.*` with NO `vlm_bridge.*` -> enforce strict 100% native head key coverage so an
        # incompatible/truncated v5 checkpoint NEVER silently defers both native heads!
        raw_obj = torch.load(str(ckpt_path), map_location="cpu", weights_only=False)
        raw_sd = raw_obj.get("trainable_state_dict", raw_obj.get("model_state_dict", raw_obj)) if isinstance(raw_obj, dict) else {}
        norm_keys = [
            (raw_k[len("model.") :] if raw_k.startswith("model.") else raw_k)
            for raw_k in (raw_sd.keys() if isinstance(raw_sd, dict) else ())
        ]
        has_vlm_bridge = any(k.startswith("vlm_bridge.") for k in norm_keys)
        has_native_head_keys = any(k.startswith(("depth_head.", "pose_head.")) for k in norm_keys)
        is_stage1a_schema = has_vlm_bridge or (not has_native_head_keys)
        aux_mods = None if is_stage1a_schema else {"depth_head": self.depth_head, "pose_head": self.pose_head}

        manifest = self.trunk.load_arm_c_delta(
            delta_ckpt=ckpt_path,
            aux_modules=aux_mods,
            strict_trunk_keys=True,
            strict_aux_keys=(aux_mods is not None),
        )
        self.enforce_fp32_geometry()
        self.load_manifest = manifest
        return manifest

    def no_weight_decay_parameters(self) -> List[nn.Parameter]:
        params: List[nn.Parameter] = [self.fusion_gate]
        params.extend(self.depth_head.no_weight_decay_parameters())
        params.extend(self.pose_head.no_weight_decay_parameters())
        return params

    def set_gate_zero(self) -> None:
        with torch.no_grad():
            self.fusion_gate.zero_()

    def run_slots(
        self,
        rgb_da3: torch.Tensor,
        trunk_out: ArmCTrunkOutput,
        geo_out: NativeGeometryOutput,
        viewset: ViewSetBatch,
        text_embeds: Optional[torch.Tensor] = None,
        text_attention_mask: Optional[torch.Tensor] = None,
        world_to_base_T: Optional[torch.Tensor] = None,
        base_transform_valid: Optional[torch.Tensor] = None,
        prev_slot_state: Optional[GeoSlotStreamState] = None,
        streaming_causal: bool = False,
        *,
        qmg_out: Optional[QwenMicroGrounderOutput] = None,
        vis_semantic_2d: Optional[torch.Tensor] = None,
        prev_entity_state: Optional[StructuredEntityState] = None,
    ) -> Optional[GeoControlSlotsOutput]:
        """Execute legacy `GeoControlSlots` or v1.0 `StructuredSE3ControlSlots` cleanly (supports L8 deferral)."""
        if (not self.use_geo_slots) or self.geo_slots is None:
            return None
        if isinstance(self.geo_slots, StructuredSE3ControlSlots):
            return self.geo_slots(
                rgb=rgb_da3,
                patch_tokens=trunk_out.patch_tokens,
                geo_out=geo_out,
                text_embeds=text_embeds,
                text_attention_mask=text_attention_mask,
                view_mask=viewset.view_mask,
                timestamps=viewset.timestamps,
                world_to_base_T=world_to_base_T,
                base_transform_valid=base_transform_valid,
                prev_state=prev_slot_state,
                streaming_causal=streaming_causal,
                qmg_out=qmg_out,
                vis_semantic_2d=vis_semantic_2d,
                prev_entity_state=prev_entity_state,
            )
        return self.geo_slots(
            rgb=rgb_da3,
            patch_tokens=trunk_out.patch_tokens,
            geo_out=geo_out,
            text_embeds=text_embeds,
            text_attention_mask=text_attention_mask,
            view_mask=viewset.view_mask,
            timestamps=viewset.timestamps,
            world_to_base_T=world_to_base_T,
            base_transform_valid=base_transform_valid,
            prev_state=prev_slot_state,
            streaming_causal=streaming_causal,
        )

    def forward(
        self,
        rgb_da3: torch.Tensor,
        viewset: ViewSetBatch,
        text_embeds: Optional[torch.Tensor] = None,
        text_attention_mask: Optional[torch.Tensor] = None,
        K_supplied: Optional[torch.Tensor] = None,
        K_ref_hw: Optional[Tuple[int, int]] = None,
        fk_baseline_m: Optional[torch.Tensor] = None,
        cam_height_m: Optional[torch.Tensor] = None,
        world_to_base_T: Optional[torch.Tensor] = None,
        base_transform_valid: Optional[torch.Tensor] = None,
        prev_slot_state: Optional[GeoSlotStreamState] = None,
        streaming_causal: bool = False,
        *,
        defer_slots: bool = False,
        attention_mode: Optional[ArmCAttentionMode] = None,
        kv_cache: Optional[ArmCKVCache] = None,
        vis_semantic_2d: Optional[torch.Tensor] = None,
        prev_entity_state: Optional[StructuredEntityState] = None,
    ) -> FrontendOutput:
        bsz, n_views = rgb_da3.shape[:2]
        vm = viewset.view_mask
        eff_attn_mode: ArmCAttentionMode = attention_mode if attention_mode is not None else self.arm_c_attention_mode
        eff_causal = bool(streaming_causal) or (eff_attn_mode == "timestamp_causal")

        # 1. Exact Arm C trunk (calibrated RoPE + CameraDec + relative DualDPT + view_mask + timestamp causal / KV)
        trunk_out = self.trunk(
            rgb_da3,
            streaming_causal=streaming_causal,
            view_mask=vm,
            timestamps=viewset.timestamps if (eff_attn_mode != "legacy") else None,
            attention_mode=eff_attn_mode,
            kv_cache=kv_cache,
        )
        h2, w2 = trunk_out.grid_hw
        hm, wm = h2 // 2, w2 // 2

        # 2. Live fp32 native metric depth (with z_hi 280x280), pose residual, s_cam, +Z-up gravity, ScaleAnchor, P_world & Plucker rays
        geo_out = self.pose_head(
            trunk_out=trunk_out,
            depth_head=self.depth_head,
            K_supplied=K_supplied,
            K_ref_hw=K_ref_hw,
            fk_baseline_m=fk_baseline_m,
            cam_height_m=cam_height_m,
            view_mask=vm,
            streaming_causal=eff_causal,
        )

        # 3. Live end-to-end GeoControlSlots (deferred to L8 grounding boundary when `defer_slots=True`!)
        slots_out: Optional[GeoControlSlotsOutput] = None
        if (not defer_slots) and self.use_geo_slots and self.geo_slots is not None:
            slots_out = self.run_slots(
                rgb_da3=rgb_da3,
                trunk_out=trunk_out,
                geo_out=geo_out,
                viewset=viewset,
                text_embeds=text_embeds,
                text_attention_mask=text_attention_mask,
                world_to_base_T=world_to_base_T,
                base_transform_valid=base_transform_valid,
                prev_slot_state=prev_slot_state,
                streaming_causal=eff_causal,
                vis_semantic_2d=vis_semantic_2d,
                prev_entity_state=prev_entity_state,
            )

        # 4. Pack Arm C patch tokens + live geometric tensors into W(geometry) (ZERO .detach()!)
        conf_grid = torch.exp(-0.5 * geo_out.depth_out.log_var_depth.float()).clamp(0.05, 20.0)
        flow_flat = geo_out.depth_out.delta_p_obj.float().reshape(bsz, n_views, h2, w2, -1)
        p_grid = trunk_out.patch_tokens.float().reshape(bsz, n_views, h2, w2, -1)

        geo_pix = torch.cat(
            [
                p_grid,
                geo_out.pmap_world.float().clamp(-20.0, 20.0),
                geo_out.depth_out.log_depth.float().unsqueeze(-1),
                conf_grid.unsqueeze(-1),
                geo_out.floor_prob.float().unsqueeze(-1),
                geo_out.depth_out.p_stat.float().unsqueeze(-1),
                flow_flat.clamp(-10.0, 10.0),
                geo_out.plucker_fine.float().clamp(-20.0, 20.0),
            ],
            dim=-1,
        ).to(self.fine_proj.weight.dtype)

        fine_geo = self.fine_proj(self.fine_norm(geo_pix))
        if vm is not None:
            fine_geo = fine_geo * vm[:, :, None, None, None].to(fine_geo.dtype)

        ds = self.downsample(fine_geo.reshape(bsz * n_views, h2, w2, self.fine_dim).permute(0, 3, 1, 2))
        h_vis_flat = self.geo_norm(ds.permute(0, 2, 3, 1).reshape(bsz, n_views, hm * wm, self.d_geo))

        # Camera + scale + gravity + pose vector (strictly live, zero detach!)
        s_cam_log = torch.log(geo_out.s_cam.float().clamp(min=1e-4))
        s_cam_bn = s_cam_log.unsqueeze(-1) if s_cam_log.ndim == 2 else s_cam_log[:, None, None].expand(bsz, n_views, 1)
        s_anc_log = torch.log(geo_out.s_anchor.float().clamp(min=1e-4))
        s_anc_bn = s_anc_log.unsqueeze(-1) if s_anc_log.ndim == 2 else s_anc_log[:, None, None].expand(bsz, n_views, 1)

        cam_cat = torch.cat(
            [
                trunk_out.cam_tokens.float(),
                geo_out.pose_out.rot_6d.float(),
                geo_out.pose_out.trans_canon.float(),
                geo_out.pose_out.gravity.float(),
                geo_out.pose_out.log_fx_w.float().unsqueeze(-1),
                geo_out.pose_out.log_fy_h.float().unsqueeze(-1),
                s_cam_bn,
                s_anc_bn,
            ],
            dim=-1,
        ).to(self.cam_in_proj.weight.dtype)
        h_cam_raw = self.geo_norm(self.cam_in_proj(cam_cat) + h_vis_flat.mean(dim=2))

        # Broadcast camera/scale context into visual tokens so s_cam/gravity/pose ALWAYS reach Qwen visual stream!
        vis_with_cam = self.bridge_norm(h_vis_flat + 0.25 * h_cam_raw.unsqueeze(2))
        cam_normed = self.bridge_norm(h_cam_raw)
        h_bridged = self.bridge_patch_proj(vis_with_cam)
        cam_bridged = self.bridge_cam_proj(cam_normed)

        if vm is not None:
            vm_f = vm.to(h_bridged.dtype)
            h_bridged = h_bridged * vm_f[:, :, None, None]
            cam_bridged = cam_bridged * vm_f.unsqueeze(-1)

        gate = torch.tanh(self.fusion_gate.to(h_bridged.dtype))
        vis_delta = gate * h_bridged
        cam_delta = gate * cam_bridged

        return FrontendOutput(
            vis_delta=vis_delta,
            cam_delta=cam_delta,
            h_bridged=h_bridged,
            h_vis_front=h_vis_flat.reshape(bsz, n_views, hm, wm, self.d_geo),
            h_cam_front=h_cam_raw,
            fine_geo=fine_geo,
            fusion_gate_value=gate.detach(),
            native_geo=geo_out,
            slots_out=slots_out,
            trunk_out=trunk_out,
        )


# ---------------------------------------------------------------------------
# Frozen Scale Donor Lock (Preserves step-544 metric scale reference)
# ---------------------------------------------------------------------------


class ScaleDonorLock(nn.Module):
    """Optional verified scale donor lock (ONLY active when loaded from an explicit donor checkpoint, P1.9)."""

    def __init__(self, hidden_dim: int = 256, freeze: bool = True, enabled: bool = False) -> None:
        super().__init__()
        self.freeze = bool(freeze)
        self.enabled = bool(enabled)
        self.loaded = False
        self.source_ckpt: Optional[str] = None
        if self.enabled:
            self.log_gamma_donor: Optional[nn.Parameter] = nn.Parameter(
                torch.zeros(1, dtype=torch.float32), requires_grad=not self.freeze
            )
        else:
            self.register_parameter("log_gamma_donor", None)
        if self.freeze:
            self.requires_grad_(False)
            self.eval()

    def load_donor_checkpoint(self, ckpt_path: str | Path) -> float:
        p = Path(ckpt_path)
        if not p.is_file():
            raise FileNotFoundError(f"Explicit scale_donor_ckpt does not exist (refusing zero stub): {p}")
        raw = torch.load(str(p), map_location="cpu", weights_only=False)
        sd = raw.get("scale_donor", raw.get("model_state_dict", raw)) if isinstance(raw, dict) else {}
        if not isinstance(sd, dict):
            raise RuntimeError(f"Unrecognized scale_donor checkpoint payload at {p}")
        val_t: Optional[torch.Tensor] = None
        for cand_k in ("log_gamma_donor", "scale_donor.log_gamma_donor", "log_gamma_bias"):
            if cand_k in sd and torch.is_tensor(sd[cand_k]):
                val_t = sd[cand_k].detach().float().reshape(1)
                break
        if val_t is None or not bool(torch.isfinite(val_t).all()):
            raise RuntimeError(
                f"scale_donor_ckpt {p} missing finite 'log_gamma_donor' tensor (keys={list(sd.keys())[:8]})."
            )
        if self.log_gamma_donor is None:
            self.log_gamma_donor = nn.Parameter(val_t.clone(), requires_grad=not self.freeze)
        else:
            with torch.no_grad():
                self.log_gamma_donor.data.copy_(val_t.to(device=self.log_gamma_donor.device, dtype=torch.float32))
        self.enabled = True
        self.loaded = True
        self.source_ckpt = str(p)
        if self.freeze:
            self.requires_grad_(False)
            self.eval()
        return float(val_t.item())

    def train(self, mode: bool = True) -> "ScaleDonorLock":
        super().train(False if self.freeze else mode)
        return self


# ---------------------------------------------------------------------------
# Full Stage-2 Spatial-V2 Model
# ---------------------------------------------------------------------------


@dataclass
class Stage2TapOutputs:
    pose_out: GeoPoseOutput
    depth_out: GeoDepthOutput
    pmap_pred: torch.Tensor  # [B, N, H2, W2, 3]


@dataclass
class Stage2ForwardOutput:
    logits: Optional[torch.Tensor]
    frontend_out: FrontendOutput
    tap_outputs: Dict[str, Stage2TapOutputs]  # keys: "front", "16", "24"
    llm_taps_vis: Dict[int, torch.Tensor]  # {16: [B, N, Hm*Wm, D_lm], 24: [B, N, Hm*Wm, D_lm]}
    vis_base: torch.Tensor  # [B, N, Hm*Wm, D_lm]
    vis_fused: torch.Tensor  # [B, N, Hm*Wm, D_lm]
    geometry: Optional[NativeGeometryOutput] = None
    slots: Optional[GeoControlSlotsOutput] = None
    action_distribution: Optional[ActionDistributionOutput] = None
    next_state: Optional[GeoSlotStreamState] = None
    last_hidden: Optional[torch.Tensor] = None
    micro_grounder_out: Optional[QwenMicroGrounderOutput] = None
    next_kv_cache: Optional[ArmCKVCache] = None
    # Stage-3 (default None): AuxSlotReadout predictions and the exact slot tokens injected into the LM
    aux_slot_readout: Optional[Dict[str, torch.Tensor]] = None
    injected_slot_tokens: Optional[torch.Tensor] = None


def build_qwen35_config(tiny: bool = False) -> Qwen3_5Config:
    """Build exact Qwen3.5-9B config (32L GatedDeltaNet+Attn, hidden=4096) or tiny 32L unit-test config."""
    if tiny:
        tcfg = Qwen3_5TextConfig(
            hidden_size=128,
            intermediate_size=256,
            num_hidden_layers=32,
            num_attention_heads=4,
            num_key_value_heads=2,
            head_dim=32,
            linear_num_key_heads=4,
            linear_num_value_heads=4,
            linear_key_head_dim=32,
            linear_value_head_dim=32,
            vocab_size=1024,
            use_cache=False,
        )
        vcfg = Qwen3_5VisionConfig(
            depth=4,
            hidden_size=64,
            intermediate_size=128,
            num_heads=4,
            out_hidden_size=128,
            patch_size=16,
            temporal_patch_size=2,
            spatial_merge_size=2,
            num_position_embeddings=64,
        )
        return Qwen3_5Config(text_config=tcfg.to_dict(), vision_config=vcfg.to_dict())

    tcfg = Qwen3_5TextConfig(
        hidden_size=4096,
        intermediate_size=12288,
        num_hidden_layers=32,
        num_attention_heads=16,
        num_key_value_heads=4,
        head_dim=256,
        linear_num_key_heads=16,
        linear_num_value_heads=32,
        linear_key_head_dim=128,
        linear_value_head_dim=128,
        vocab_size=248320,
        use_cache=False,
    )
    vcfg = Qwen3_5VisionConfig(
        depth=27,
        hidden_size=1152,
        intermediate_size=4304,
        num_heads=16,
        out_hidden_size=4096,
        patch_size=16,
        temporal_patch_size=2,
        spatial_merge_size=2,
        num_position_embeddings=2304,
    )
    return Qwen3_5Config(text_config=tcfg.to_dict(), vision_config=vcfg.to_dict())


class SpatialV2Stage2Model(nn.Module):
    """Unified Stage-2 Full 9B Spatial-V2 Model supporting `arm_c_native` (G0), `corresp_stem` (Arm B), & `da3_nested` (Arm C)."""

    def __init__(
        self,
        frontend: FrontendType = "arm_c_native",
        init_ckpt: Optional[str | Path] = None,
        qwen_visual_ckpt: Optional[str | Path] = DEFAULT_QWEN_VISUAL_CKPT,
        da3_ckpt: Optional[str | Path] = DEFAULT_DA3_CKPT,
        da3_arch_config: Optional[Dict[str, Any]] = None,
        qwen_config: Optional[Qwen3_5Config] = None,
        stage1a_ckpt: Optional[str | Path] = None,
        arm_c_ckpt: Optional[str | Path] = None,
        teacher_dim: int = 3072,
        tap_layers: Tuple[int, ...] = (16, 24),
        slot_inject_layers: Tuple[int, ...] = (16, 24),
        freeze_scale_donor: bool = True,
        scale_donor_ckpt: Optional[str | Path] = None,
        scale_donor_enabled: bool = False,
        freeze_qwen_vision: bool = False,
        lora_rank: int = 16,
        lora_alpha: float = 32.0,
        lora_start_block: int = 24,
        unfreeze_last_k: int = 4,
        arm_c_trunk_mode: Literal["last4", "lora16", "frozen"] = "last4",
        rope_max_coord: int = 27,
        use_geo_slots: bool = True,
        depth_fov_norm: bool = True,
        use_scale_anchor: bool = True,
        use_4d_flow: bool = True,
        use_vla_aux: bool = False,
        vla_head_mode: VLAHeadMode = "none",
        vla_chunk_size: Optional[int] = None,
        vla_action_dim: Optional[int] = None,
        vla_proprio_dim: Optional[int] = None,
        detach_vla_backbone: bool = False,
        allow_compact_fallback: bool = False,
        skip_pretrained_load: bool = False,
        lm_loss_weight: float = 1.0,
        geo_loss_weight: float = 1.0,
        sf2_loss_weight: float = 1.0,
        vla_loss_weight: float = 0.5,
        gradient_checkpointing: bool = True,
        tiny: bool = False,
        param_dtype: Optional[torch.dtype] = None,
        # Spatial-V2 v1.0 modular options (ALL default to legacy off -> 0 new params, 0 hooks, 0 overhead!)
        micro_grounder_cfg: Optional[MicroGrounderConfig] = None,
        vision_lora_cfg: Optional[VisionLoRAConfig] = None,
        slots_implementation: Literal["legacy", "structured_se3"] = "legacy",
        arm_c_v1_cfg: Optional[ArmCV1Config] = None,
        fast_deltanet_cfg: Optional[FastDeltaNetConfig] = None,
        nav_v1_cfg: Optional[NavV1Config] = None,
        serving_cfg: Optional[ServingConfig] = None,
        canonical_contact_conditioning: bool = False,
        canonical_pair_consistency_weight: float = 0.35,
        canonical_contact_aux_weight: float = 0.50,
        # Spatial-V2 v1.1 modular options (ALL default to legacy off -> 0 extra params, exact 0.0 legacy parity!)
        enable_relational_slots: bool = False,
        relational_topk_slots: int = 4,
        relational_tau_max: float = 64.0,
        slot_gate_init: float = 0.0,
        whole_vis_mask_prob: float = 0.0,
        qmg_loss_weight: float = 0.5,
        zhi_loss_weight: float = 0.0,
        qmg_ckpt: Optional[str | Path] = None,
        qmg_grounder_only: Optional[bool] = None,
        # Stage-3 AuxSlotReadout (default off -> 0 extra params, exact 0.0 legacy parity!)
        use_aux_slot_readout: bool = False,
        aux_slot_readout_weight: float = 0.2,
        aux_slot_readout_hidden: Optional[int] = None,
    ) -> None:
        super().__init__()
        if frontend not in ("arm_c_native", "corresp_stem", "da3_nested"):
            raise ValueError(
                f"Unsupported frontend: {frontend}. Expected 'arm_c_native', 'corresp_stem', or 'da3_nested'."
            )
        if vla_head_mode not in ("none", "qwen_oft", "flow_expert", "nav_head"):
            raise ValueError(
                f"Unsupported vla_head_mode: {vla_head_mode}. Expected 'none', 'qwen_oft', 'flow_expert', or 'nav_head'."
            )
        # Backward compatibility: `use_vla_aux=True` with default `vla_head_mode='none'` enables `flow_expert`
        if use_vla_aux and vla_head_mode == "none":
            vla_head_mode = "flow_expert"
        if vla_head_mode != "none":
            use_vla_aux = True

        self.frontend_type: FrontendType = frontend
        self.tap_layers = tuple(tap_layers)
        self.slot_inject_layers = tuple(slot_inject_layers)
        self.freeze_scale_donor = freeze_scale_donor
        self.freeze_qwen_vision = freeze_qwen_vision
        self.arm_c_trunk_mode = arm_c_trunk_mode
        self.rope_max_coord = rope_max_coord
        self.lora_rank = lora_rank
        self.lora_alpha = lora_alpha
        self.lora_start_block = lora_start_block
        self.unfreeze_last_k = unfreeze_last_k
        self.use_geo_slots = bool(use_geo_slots and frontend == "arm_c_native")
        self.depth_fov_norm = bool(depth_fov_norm)
        self.use_scale_anchor = bool(use_scale_anchor)
        self.use_4d_flow = bool(use_4d_flow)
        self.use_vla_aux = bool(use_vla_aux)
        self.vla_head_mode: VLAHeadMode = vla_head_mode
        self.detach_vla_backbone = bool(detach_vla_backbone)
        self.teacher_dim = int(teacher_dim)
        self.lm_loss_weight = lm_loss_weight
        self.geo_loss_weight = geo_loss_weight
        self.sf2_loss_weight = sf2_loss_weight
        self.vla_loss_weight = vla_loss_weight
        self.gradient_checkpointing = gradient_checkpointing
        self.tiny = tiny
        self.micro_grounder_cfg = micro_grounder_cfg if micro_grounder_cfg is not None else MicroGrounderConfig(enabled=False)
        self.vision_lora_cfg = vision_lora_cfg if vision_lora_cfg is not None else VisionLoRAConfig(enabled=False)
        self.slots_implementation: Literal["legacy", "structured_se3"] = slots_implementation
        self.arm_c_v1_cfg = arm_c_v1_cfg if arm_c_v1_cfg is not None else ArmCV1Config(attention_mode="legacy")
        self.fast_deltanet_cfg = fast_deltanet_cfg if fast_deltanet_cfg is not None else FastDeltaNetConfig(backend="reference")
        self.nav_v1_cfg = nav_v1_cfg if nav_v1_cfg is not None else NavV1Config(factorized_stop=False, native_spatial_conditioning=False)
        self.serving_cfg = serving_cfg if serving_cfg is not None else ServingConfig(cuda_graph=False, action_exit_layer=None)
        self.canonical_contact_conditioning = bool(canonical_contact_conditioning)
        self.enable_relational_slots = bool(enable_relational_slots)
        self.relational_topk_slots = int(relational_topk_slots)
        self.relational_tau_max = float(relational_tau_max)
        self.slot_gate_init = float(slot_gate_init)
        self.whole_vis_mask_prob = float(whole_vis_mask_prob)
        self.qmg_loss_weight = float(qmg_loss_weight)
        self.zhi_loss_weight = float(zhi_loss_weight)
        self.use_aux_slot_readout = bool(use_aux_slot_readout)
        self.aux_slot_readout_weight = float(aux_slot_readout_weight)
        self.aux_slot_readout_hidden = (
            int(aux_slot_readout_hidden) if aux_slot_readout_hidden is not None else (64 if tiny else 256)
        )
        self.qmg_grounder_only = bool(freeze_qwen_vision) if qmg_grounder_only is None else bool(qmg_grounder_only)
        self._skip_pretrained_load = bool(skip_pretrained_load)
        self.optimizer_steps: int = 0
        self.trained_subsystems: Dict[str, bool] = {
            "lm": False,
            "geometry": False,
            "slots": False,
            "vla": False,
        }

        # 1. Build SpatialV2Config aligned to Qwen3.5-9B (or tiny 32L config)
        if tiny:
            self.cfg = SpatialV2Config.tiny(l_geo=16, stem_type="epi_adapter", viewset_mode="video")
            self.cfg.sf2 = SpatialForcing2Config(
                tap_layers=self.tap_layers, teacher_dim=teacher_dim, probe_hidden_dim=64, gram_num_samples=32
            )
            self.cfg.geo_heads.flow_horizons = (-1, 1, 4, 16)
            self.cfg.flow_expert.detach_backbone = self.detach_vla_backbone
            self.cfg.flow_expert.ca_gate_init = 0.1
            if vla_chunk_size is not None:
                self.cfg.flow_expert.chunk_size = int(vla_chunk_size)
            if vla_action_dim is not None:
                self.cfg.flow_expert.action_dim = int(vla_action_dim)
            if vla_proprio_dim is not None:
                self.cfg.flow_expert.proprio_dim = int(vla_proprio_dim)
            self.native_depth_cfg = NativeDepthConfig(
                d_in=self.cfg.epi.vit_hidden_size * 2,
                d_hidden=64,
                flow_horizons=(-1, 1, 4, 16),
                depth_fov_norm=self.depth_fov_norm,
                use_scale_anchor=self.use_scale_anchor,
                use_4d_flow=self.use_4d_flow,
                rope_max_coord=self.rope_max_coord,
            )
            self.geo_slots_cfg = GeoControlSlotsConfig(
                num_slots=32,
                slot_dim=64,
                stem_dim=16,
                mask_size=28 if self.slots_implementation == "structured_se3" else 14,
                num_heads=4,
                multiscale_grid_sizes=(2, 4),
                flow_horizons=(-1, 1, 4, 16),
                slot_inject_layers=self.slot_inject_layers,
                implementation=self.slots_implementation,
                enable_relational_slots=self.enable_relational_slots,
                relational_topk_slots=self.relational_topk_slots,
                relational_tau_max=self.relational_tau_max,
                slot_gate_init=self.slot_gate_init,
                whole_vis_mask_prob=self.whole_vis_mask_prob,
                use_aux_slot_readout=self.use_aux_slot_readout,
                aux_slot_readout_weight=self.aux_slot_readout_weight,
                aux_slot_readout_hidden=self.aux_slot_readout_hidden,
            )
            self.vla_head_cfg = VLAActionHeadConfig(
                vla_head_mode=self.vla_head_mode,
                d_model=64,
                num_heads=4,
                chunk_size=self.cfg.flow_expert.chunk_size,
                action_dim=self.cfg.flow_expert.action_dim,
                proprio_dim=self.cfg.flow_expert.proprio_dim,
                tap_layers=self.cfg.flow_expert.tap_layers,
                detach_backbone=self.detach_vla_backbone,
                canonical_contact_conditioning=self.canonical_contact_conditioning,
                canonical_pair_consistency_weight=float(canonical_pair_consistency_weight),
                canonical_contact_aux_weight=float(canonical_contact_aux_weight),
            )
        else:
            enc_dim = 1024 if frontend == "corresp_stem" else 3072
            flow_cfg = FlowExpertConfig(
                chunk_size=int(vla_chunk_size) if vla_chunk_size is not None else 16,
                action_dim=int(vla_action_dim) if vla_action_dim is not None else 7,
                proprio_dim=int(vla_proprio_dim) if vla_proprio_dim is not None else 14,
                detach_backbone=self.detach_vla_backbone,
                ca_gate_init=0.1,
            )
            self.cfg = SpatialV2Config(
                l_geo=16,
                stem_type="epi_adapter",
                viewset_mode="video",
                use_delta_geo_bias=False,
                use_metric_3d_rope=False,
                epi=EpiAdapterConfig(
                    vit_hidden_size=enc_dim,
                    vit_tap_layers=(9, 17, 25),
                    fine_dim=256,
                    d_model=768,
                    num_blocks=6,
                    num_heads=12,
                    mlp_ratio=4.0,
                ),
                geo_heads=GeoHeadsConfig(
                    depth_hidden_dim=256,
                    depth_cross_blocks=2,
                    depth_num_heads=8,
                    flow_horizons=(-1, 1, 4, 16),
                    pose_hidden_dim=768,
                    pose_num_layers=4,
                    pose_num_heads=12,
                    pose_refine_iters=4,
                ),
                sf2=SpatialForcing2Config(
                    tap_layers=self.tap_layers,
                    teacher_dim=teacher_dim,
                    probe_hidden_dim=1024,
                    gram_num_samples=512,
                ),
                flow_expert=flow_cfg,
                loss_weights=LossWeightsConfig(),
            )
            self.native_depth_cfg = NativeDepthConfig(
                d_in=3072,
                d_hidden=256,
                flow_horizons=(-1, 1, 4, 16),
                depth_fov_norm=self.depth_fov_norm,
                use_scale_anchor=self.use_scale_anchor,
                use_4d_flow=self.use_4d_flow,
                rope_max_coord=self.rope_max_coord,
            )
            self.geo_slots_cfg = GeoControlSlotsConfig(
                num_slots=32,
                slot_dim=256,
                stem_dim=64,
                mask_size=28,
                num_heads=8,
                multiscale_grid_sizes=(2, 4, 8),
                flow_horizons=(-1, 1, 4, 16),
                slot_inject_layers=self.slot_inject_layers,
                implementation=self.slots_implementation,
                enable_relational_slots=self.enable_relational_slots,
                relational_topk_slots=self.relational_topk_slots,
                relational_tau_max=self.relational_tau_max,
                slot_gate_init=self.slot_gate_init,
                whole_vis_mask_prob=self.whole_vis_mask_prob,
                use_aux_slot_readout=self.use_aux_slot_readout,
                aux_slot_readout_weight=self.aux_slot_readout_weight,
                aux_slot_readout_hidden=self.aux_slot_readout_hidden,
            )
            self.vla_head_cfg = VLAActionHeadConfig(
                vla_head_mode=self.vla_head_mode,
                d_model=512,
                num_heads=8,
                chunk_size=flow_cfg.chunk_size,
                action_dim=flow_cfg.action_dim,
                proprio_dim=flow_cfg.proprio_dim,
                tap_layers=(12, 16, 24),
                detach_backbone=self.detach_vla_backbone,
                canonical_contact_conditioning=self.canonical_contact_conditioning,
                canonical_pair_consistency_weight=float(canonical_pair_consistency_weight),
                canonical_contact_aux_weight=float(canonical_contact_aux_weight),
            )

        # 2. Initialize Qwen3.5-9B Backbone (`step-544` / base `Qwen3.5-9B` OR synthetic exact 9B config)
        qwen_cfg = qwen_config if qwen_config is not None else build_qwen35_config(tiny=tiny)
        prev_dtype = torch.get_default_dtype()
        try:
            if param_dtype is not None:
                torch.set_default_dtype(param_dtype)
            if init_ckpt is not None and str(init_ckpt).lower() not in ("", "none", "synthetic"):
                ckpt_p = Path(str(init_ckpt))
                if not ckpt_p.exists():
                    raise FileNotFoundError(
                        f"Explicit init_ckpt path does not exist (refusing silent random init): {ckpt_p}"
                    )
                if ckpt_p.is_dir():
                    self.lm, loading_info = Qwen3_5ForConditionalGeneration.from_pretrained(
                        str(ckpt_p),
                        torch_dtype=param_dtype or torch.bfloat16,
                        local_files_only=True,
                        output_loading_info=True,
                    )
                    tied_embeds = bool(getattr(self.lm.config, "tie_word_embeddings", False))
                    bad_missing = [
                        k
                        for k in loading_info.get("missing_keys", [])
                        if not k.endswith(".inv_freq")
                        and not (tied_embeds and k == "lm_head.weight")
                    ]
                    bad_mismatched = list(loading_info.get("mismatched_keys", []))
                    if bad_missing or bad_mismatched:
                        raise RuntimeError(
                            f"Refusing incomplete Qwen3.5 pretrained directory {ckpt_p}: "
                            f"missing={len(bad_missing)} ({bad_missing[:8]}), "
                            f"mismatched={len(bad_mismatched)} ({bad_mismatched[:8]})."
                        )
                    # P0.3: Re-read protected GatedDeltaNet params directly in fp32 from safetensors shards
                    # (zero BF16 round-trip!) & recompute rotary inv_freq buffers in exact fp32.
                    self._restore_fp32_from_pretrained_dir(ckpt_p)
                else:
                    self.lm = Qwen3_5ForConditionalGeneration(qwen_cfg)
                    self.enforce_gated_deltanet_fp32()
                    self._load_qwen_safetensors(ckpt_p)
            else:
                self.lm = Qwen3_5ForConditionalGeneration(qwen_cfg)
                self._recompute_fp32_rotary_inv_freq()
                if (not tiny) and qwen_visual_ckpt is not None and os.path.isfile(str(qwen_visual_ckpt)):
                    self._load_qwen_visual_safetensors(Path(str(qwen_visual_ckpt)))
        finally:
            torch.set_default_dtype(prev_dtype)

        # Sync hidden_size from actual loaded Qwen3.5 config (supports custom configs on cold reload)
        self.cfg.hidden_size = int(self.lm.config.text_config.hidden_size)

        # Ensure language model training & use_reentrant=False gradient checkpointing compatibility
        self.lm.config.text_config.use_cache = False
        self.lm.model.language_model.config.use_cache = False
        if gradient_checkpointing:
            self.lm.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        if freeze_qwen_vision:
            self.lm.model.visual.requires_grad_(False)
            if self.vision_lora_cfg.enabled:
                self.vision_lora_cfg.freeze_base_vision = True

        # 2b. Optional Spatial-V2 v1.0 in-place Qwen vision tail LoRA (B=0 step-0 identity; installed BEFORE FSDP2!)
        self.vision_lora_info: Dict[str, object] = (
            install_qwen_vision_lora(self.lm.model.visual, self.vision_lora_cfg)
            if self.vision_lora_cfg.enabled
            else {"enabled": False, "wrapped_linears": 0, "block_indices": []}
        )

        # 2c. Optional Spatial-V2 v1.0 fast GatedDeltaNet backend dispatch (legacy default 'reference' = zero change)
        self.fast_deltanet_layers_patched: int = (
            install_fast_deltanet_backend(
                self.lm,
                backend=self.fast_deltanet_cfg.backend,
                chunk_size=self.fast_deltanet_cfg.chunk_size,
            )
            if self.fast_deltanet_cfg.backend != "reference"
            else 0
        )

        # 3. Optional verified scale donor lock (P1.9: zero dead stub when disabled; strict reload when enabled!)
        has_donor_ckpt = scale_donor_ckpt is not None and str(scale_donor_ckpt) != ""
        donor_enabled = has_donor_ckpt or bool(scale_donor_enabled)
        self.scale_donor = ScaleDonorLock(
            hidden_dim=self.cfg.geo_heads.depth_hidden_dim,
            freeze=freeze_scale_donor,
            enabled=donor_enabled,
        )
        if has_donor_ckpt:
            assert scale_donor_ckpt is not None
            self.scale_donor.load_donor_checkpoint(scale_donor_ckpt)
        elif scale_donor_enabled:
            # Bundle cold-reload allocates `log_gamma_donor` parameter ready for strict state_dict loading
            self.scale_donor.loaded = True

        # 4. Multi-View Correspondence Front-End (`arm_c_native`, `corresp_stem`, or `da3_nested`)
        d_lm = self.cfg.hidden_size
        d_geo = self.cfg.epi.d_model
        fine_dim = self.cfg.epi.fine_dim

        if frontend == "arm_c_native":
            self.frontend: ArmCNativeFrontend | CorrespStemFrontend | DA3NestedBridge = ArmCNativeFrontend(
                epi_cfg=self.cfg.epi,
                native_depth_cfg=self.native_depth_cfg,
                geo_slots_cfg=self.geo_slots_cfg,
                lm_hidden_size=d_lm,
                da3_ckpt=None if tiny else da3_ckpt,
                da3_arch_config=da3_arch_config,
                arm_c_ckpt=arm_c_ckpt,
                trunk_mode=arm_c_trunk_mode,
                rope_max_coord=rope_max_coord,
                lora_rank=lora_rank,
                use_geo_slots=self.use_geo_slots,
                arm_c_attention_mode=self.arm_c_v1_cfg.attention_mode,
                skip_pretrained_load=skip_pretrained_load,
                tiny=tiny,
            )
        elif frontend == "corresp_stem":
            self.frontend = CorrespStemFrontend(
                epi_cfg=self.cfg.epi,
                lm_hidden_size=d_lm,
                da3_ckpt=None if tiny else da3_ckpt,
                gradient_checkpointing=gradient_checkpointing,
                tiny=tiny,
                allow_compact_fallback=allow_compact_fallback,
            )
        else:
            self.frontend = DA3NestedBridge(
                epi_cfg=self.cfg.epi,
                lm_hidden_size=d_lm,
                da3_ckpt=None if tiny else da3_ckpt,
                lora_rank=lora_rank,
                lora_alpha=lora_alpha,
                unfreeze_last_k=unfreeze_last_k,
                gradient_checkpointing=gradient_checkpointing,
                tiny=tiny,
                allow_compact_fallback=allow_compact_fallback,
                skip_pretrained_load=skip_pretrained_load,
            )

        # 4b. Optional Spatial-V2 v1.0 QwenMicroGrounder at L8 grounding boundary (0 params when disabled!)
        if self.micro_grounder_cfg.enabled:
            vis_hidden_dim = int(getattr(self.lm.config.vision_config, "hidden_size", 64 if tiny else 1152))
            self.micro_grounder: Optional[QwenMicroGrounder] = QwenMicroGrounder(
                cfg=self.micro_grounder_cfg,
                vis_dim=vis_hidden_dim,
                merged_dim=d_lm,
                text_dim=d_lm,
            )
        else:
            self.micro_grounder = None

        # 4c. Gated residual slot cross-attention at LLM layers 16 & 24 (`use_geo_slots`)
        self.slot_cross_attns = nn.ModuleDict()
        if self.use_geo_slots:
            n_heads_slot = 4 if tiny else 8
            for lid in self.slot_inject_layers:
                self.slot_cross_attns[str(lid)] = GatedSlotCrossAttention(
                    lm_hidden_size=d_lm,
                    slot_dim=self.geo_slots_cfg.slot_dim,
                    num_heads=n_heads_slot,
                    gate_init=self.slot_gate_init,
                )

        # 5. Front-End + Intermediate LLM Tap (`16`, `24`) GeoHeads & SpatialForcing^2 Probes
        if frontend == "arm_c_native":
            # `arm_c_native` owns its single native depth/pose/scale/4D head inside `self.frontend`
            self.front_pose_head: Optional[GeoPoseHead] = None
            self.front_depth_head: Optional[GeoDepthHead] = None
        else:
            self.front_pose_head = GeoPoseHead(self.cfg.geo_heads, lm_hidden_size=d_geo)
            self.front_depth_head = GeoDepthHead(self.cfg.geo_heads, lm_hidden_size=d_geo, fine_dim=fine_dim)
            self.front_pose_head.cov_head.requires_grad_(False)
            if freeze_scale_donor:
                self.front_depth_head.log_gamma_bias.requires_grad_(False)

        self.tap_pose_heads = nn.ModuleDict()
        self.tap_depth_heads = nn.ModuleDict()
        self.tap_cam_projs = nn.ModuleDict()
        for lid in self.tap_layers:
            k = str(lid)
            p_head = GeoPoseHead(self.cfg.geo_heads, lm_hidden_size=d_lm)
            p_head.cov_head.requires_grad_(False)
            d_head = GeoDepthHead(self.cfg.geo_heads, lm_hidden_size=d_lm, fine_dim=fine_dim)
            if freeze_scale_donor:
                d_head.log_gamma_bias.requires_grad_(False)
            self.tap_pose_heads[k] = p_head
            self.tap_depth_heads[k] = d_head
            self.tap_cam_projs[k] = nn.Linear(d_geo, d_lm, bias=False)

        self.sf2_loss = SpatialForcing2Loss(self.cfg.sf2, lm_hidden_size=d_lm)
        self.front_sf2_probe = nn.Sequential(
            nn.Linear(d_geo, self.cfg.sf2.probe_hidden_dim),
            nn.GELU(),
            nn.Linear(self.cfg.sf2.probe_hidden_dim, self.cfg.sf2.teacher_dim),
        )
        self.depth_loss_fn = DecoupledDepthLoss()
        self.pose_4d_loss_fn = PoseAnd4DLoss()

        # 6. Modular VLA Action Readouts (`qwen_oft`, `flow_expert`, `nav_head`) with detach_backbone=False default
        self.flow_expert: Optional[FlowExpert] = (
            FlowExpert(self.cfg.flow_expert, lm_hidden_size=d_lm) if self.vla_head_mode == "flow_expert" else None
        )
        if self.flow_expert is not None:
            with torch.no_grad():
                self.flow_expert.subgoal_gate.fill_(0.05)

        self.qwen_oft_head: Optional[QwenOFTHead] = (
            QwenOFTHead(self.vla_head_cfg, lm_hidden_size=d_lm, slot_dim=self.geo_slots_cfg.slot_dim)
            if self.vla_head_mode == "qwen_oft"
            else None
        )
        if self.vla_head_mode == "nav_head":
            if self.nav_v1_cfg.factorized_stop or self.nav_v1_cfg.native_spatial_conditioning:
                self.nav_action_head: Optional[NavActionHead | FactorizedNavActionHead] = FactorizedNavActionHead(
                    self.vla_head_cfg,
                    lm_hidden_size=d_lm,
                    nav_cfg=self.nav_v1_cfg,
                    slot_dim=self.geo_slots_cfg.slot_dim,
                )
            else:
                self.nav_action_head = NavActionHead(self.vla_head_cfg, lm_hidden_size=d_lm)
        else:
            self.nav_action_head = None

        # P0.2: Fail closed if explicit stage1a_ckpt path does not exist!
        if stage1a_ckpt is not None and str(stage1a_ckpt) != "":
            if not os.path.isfile(str(stage1a_ckpt)):
                raise FileNotFoundError(
                    f"Explicit stage1a_ckpt path does not exist (refusing silent skip): {stage1a_ckpt!r}"
                )
            self.load_stage1a_checkpoint(stage1a_ckpt)

        # v1.1: Fail-closed warm-start for QwenMicroGrounder (grounder-only by default when freeze_qwen_vision=True!)
        self.qmg_load_manifest: Optional[Dict[str, object]] = None
        if qmg_ckpt is not None and str(qmg_ckpt) != "":
            self.qmg_load_manifest = self.load_qmg_checkpoint(
                qmg_ckpt,
                load_vision_lora=(not self.qmg_grounder_only),
            )

        # 7. Optional Stage-3 AuxSlotReadout (default off -> attribute None, 0 params, 0 state_dict keys)
        self.aux_slot_readout: Optional[AuxSlotReadout] = None
        if self.use_aux_slot_readout:
            self._build_aux_slot_readout()

        # Cast non-protected submodules to param_dtype if requested while keeping protected tensors strict fp32
        if param_dtype is not None and param_dtype != torch.float32:
            self.to(dtype=param_dtype)
        self.enforce_gated_deltanet_fp32()

    def _recompute_fp32_rotary_inv_freq(self) -> None:
        """Recompute exact fp32 `inv_freq` AND `original_inv_freq` on text and vision rotary modules (P0.4)."""
        prev = torch.get_default_dtype()
        try:
            torch.set_default_dtype(torch.float32)
            lm_text = self.lm.model.language_model
            rot = getattr(lm_text, "rotary_emb", None)
            if rot is not None and hasattr(rot, "inv_freq"):
                fresh_rot = type(rot)(config=lm_text.config)
                rot.inv_freq = fresh_rot.inv_freq.to(device=rot.inv_freq.device, dtype=torch.float32)
                if hasattr(rot, "original_inv_freq"):
                    rot.original_inv_freq = fresh_rot.inv_freq.clone().to(
                        device=rot.inv_freq.device, dtype=torch.float32
                    )
            visual = self.lm.model.visual
            for attr in ("rotary_pos_emb", "rotary_emb"):
                vrot = getattr(visual, attr, None)
                if vrot is not None and hasattr(vrot, "inv_freq"):
                    dim = int(vrot.inv_freq.numel() * 2)
                    fresh_vrot = type(vrot)(dim=dim)
                    vrot.inv_freq = fresh_vrot.inv_freq.to(device=vrot.inv_freq.device, dtype=torch.float32)
                    if hasattr(vrot, "original_inv_freq"):
                        vrot.original_inv_freq = fresh_vrot.inv_freq.clone().to(
                            device=vrot.inv_freq.device, dtype=torch.float32
                        )
        finally:
            torch.set_default_dtype(prev)

    def _restore_fp32_from_pretrained_dir(self, ckpt_dir: Path) -> int:
        """Directly re-read GatedDeltaNet `{A_log, dt_bias, norm.weight}` in fp32 from safetensors shards (zero BF16 round-trip!)."""
        restored = 0
        index_p = ckpt_dir / "model.safetensors.index.json"
        shard_to_keys: Dict[Path, List[str]] = {}
        if index_p.is_file():
            idx_data = json.loads(index_p.read_text(encoding="utf-8"))
            wmap: Dict[str, str] = idx_data.get("weight_map", {})
            for k, fname in wmap.items():
                if is_gated_deltanet_fp32_param(k):
                    shard_to_keys.setdefault(ckpt_dir / fname, []).append(k)
        else:
            single_p = ckpt_dir / "model.safetensors"
            candidates = [single_p] if single_p.is_file() else sorted(ckpt_dir.glob("*.safetensors"))
            for sp in candidates:
                with safe_open(str(sp), framework="pt", device="cpu") as f:
                    keys = [k for k in f.keys() if is_gated_deltanet_fp32_param(k)]
                    if keys:
                        shard_to_keys[sp] = keys

        if shard_to_keys:
            param_map = dict(self.lm.named_parameters())
            for shard_p, keys in shard_to_keys.items():
                with safe_open(str(shard_p), framework="pt", device="cpu") as f:
                    for k in keys:
                        target_k = k if k in param_map else (k[len("model.") :] if k.startswith("model.") else f"model.{k}")
                        if target_k in param_map:
                            raw_t = f.get_tensor(k)
                            p = param_map[target_k]
                            p.data = raw_t.to(device=p.device, dtype=torch.float32)
                            restored += 1

        self._recompute_fp32_rotary_inv_freq()
        return restored

    def fp32_dtype_manifest(self) -> Dict[str, str]:
        return collect_fp32_dtype_manifest(self)

    def verify_fp32_deltanet(self, expected_count: Optional[int] = 72) -> Tuple[int, List[str]]:
        return verify_gated_deltanet_fp32(self, expected_count=expected_count)

    def set_all_gates_zero(self) -> None:
        self.frontend.set_gate_zero()
        for sca in self.slot_cross_attns.values():
            sca.set_gate_zero()

    def _snapshot_fp32_protected_tensors(self) -> Tuple[List[Tuple[nn.Module, str, torch.Tensor, bool]], List[Tuple[nn.Parameter, torch.Tensor]]]:
        """Snapshot exact fp32 GatedDeltaNet params, rotary inv_freq/original_inv_freq buffers, and geometry params."""
        saved: List[Tuple[nn.Module, str, torch.Tensor, bool]] = []
        lm_text = self.lm.model.language_model
        for layer in lm_text.layers:
            lin = getattr(layer, "linear_attn", None)
            if lin is None:
                continue
            for attr in ("A_log", "dt_bias"):
                if hasattr(lin, attr) and isinstance(getattr(lin, attr), nn.Parameter):
                    saved.append((lin, attr, getattr(lin, attr).data.float().clone(), True))
            norm = getattr(lin, "norm", None)
            if norm is not None and hasattr(norm, "weight") and isinstance(norm.weight, nn.Parameter):
                saved.append((norm, "weight", norm.weight.data.float().clone(), True))
        for mod in (lm_text, self.lm.model.visual):
            for rot_attr in ("rotary_emb", "rotary_pos_emb"):
                rot = getattr(mod, rot_attr, None)
                if rot is None:
                    continue
                for buf_attr in ("inv_freq", "original_inv_freq"):
                    if hasattr(rot, buf_attr) and torch.is_tensor(getattr(rot, buf_attr)):
                        saved.append((rot, buf_attr, getattr(rot, buf_attr).data.float().clone(), False))
        geo_saved: List[Tuple[nn.Parameter, torch.Tensor]] = []
        front = getattr(self, "frontend", None)
        if front is not None and hasattr(front, "_snapshot_fp32_geometry"):
            geo_saved = front._snapshot_fp32_geometry()
        return saved, geo_saved

    def _restore_fp32_protected_tensors(
        self,
        saved_pair: Tuple[List[Tuple[nn.Module, str, torch.Tensor, bool]], List[Tuple[nn.Parameter, torch.Tensor]]],
    ) -> None:
        """Restore exact fp32 values onto current device without ever truncating mantissa via bf16/fp16."""
        saved, geo_saved = saved_pair
        for mod, attr, orig_fp32, is_param in saved:
            cur = getattr(mod, attr)
            restored = orig_fp32.to(device=cur.device, dtype=torch.float32)
            if is_param:
                cur.data = restored
            else:
                setattr(mod, attr, restored)
        front = getattr(self, "frontend", None)
        if geo_saved and front is not None and hasattr(front, "_restore_fp32_geometry"):
            front._restore_fp32_geometry(geo_saved)

    def enforce_gated_deltanet_fp32(self) -> "SpatialV2Stage2Model":
        """Keep GatedDeltaNet `{A_log, dt_bias, norm.weight}`, rotary `inv_freq`/`original_inv_freq`, and geometry heads in fp32."""
        lm_text = self.lm.model.language_model
        for layer in lm_text.layers:
            lin = getattr(layer, "linear_attn", None)
            if lin is None:
                continue
            for attr in ("A_log", "dt_bias"):
                p = getattr(lin, attr, None)
                if isinstance(p, nn.Parameter) and p.dtype != torch.float32:
                    p.data = p.data.to(dtype=torch.float32)
            norm = getattr(lin, "norm", None)
            if norm is not None and hasattr(norm, "weight") and isinstance(norm.weight, nn.Parameter):
                if norm.weight.dtype != torch.float32:
                    norm.weight.data = norm.weight.data.to(dtype=torch.float32)
        for mod in (lm_text, self.lm.model.visual):
            for rot_attr in ("rotary_emb", "rotary_pos_emb"):
                rot = getattr(mod, rot_attr, None)
                if rot is None:
                    continue
                for buf_attr in ("inv_freq", "original_inv_freq"):
                    buf = getattr(rot, buf_attr, None)
                    if torch.is_tensor(buf) and buf.dtype != torch.float32:
                        setattr(rot, buf_attr, buf.to(dtype=torch.float32))
        front = getattr(self, "frontend", None)
        if front is not None and hasattr(front, "enforce_fp32_geometry"):
            front.enforce_fp32_geometry()
        return self

    def to(self, *args, **kwargs) -> "SpatialV2Stage2Model":
        saved = self._snapshot_fp32_protected_tensors()
        super().to(*args, **kwargs)
        self._restore_fp32_protected_tensors(saved)
        return self.enforce_gated_deltanet_fp32()

    def bfloat16(self) -> "SpatialV2Stage2Model":
        saved = self._snapshot_fp32_protected_tensors()
        super().bfloat16()
        self._restore_fp32_protected_tensors(saved)
        return self.enforce_gated_deltanet_fp32()

    def half(self) -> "SpatialV2Stage2Model":
        saved = self._snapshot_fp32_protected_tensors()
        super().half()
        self._restore_fp32_protected_tensors(saved)
        return self.enforce_gated_deltanet_fp32()

    def load_state_dict(self, state_dict, strict: bool = True, assign: bool = False):  # type: ignore[override]
        self.attach_heads_for_state_dict(state_dict)
        # P0.3: Promote protected target params to fp32 BEFORE copy_ so fp32 checkpoint values NEVER truncate!
        self.enforce_gated_deltanet_fp32()
        res = super().load_state_dict(state_dict, strict=strict, assign=assign)
        self.enforce_gated_deltanet_fp32()
        return res

    def attach_heads_for_state_dict(self, state_dict) -> None:
        """Attach the optional heads a cold-reload `state_dict` carries so a strict load finds their keys.

        Idempotent. `cold_load_consolidated_bundle` calls it before its dtype cast so the heads take the load dtype.
        """
        # Auto-attach CanonicalContactHead during cold-reload (`skip_pretrained_load=True`) when loading
        # a bundle that contains `qwen_oft_head.canonical_contact.*` tensors (e.g. cold_load_consolidated_bundle).
        if (
            self._skip_pretrained_load
            and self.qwen_oft_head is not None
            and self.qwen_oft_head.canonical_contact is None
            and any(k.startswith("qwen_oft_head.canonical_contact.") for k in state_dict.keys())
        ):
            self.canonical_contact_conditioning = True
            self.qwen_oft_head.enable_canonical_contact(slot_dim=self.geo_slots_cfg.slot_dim)
        # Auto-attach the Stage-3 AuxSlotReadout on cold reload of a bundle that carries `aux_slot_readout.*`
        # tensors, so legacy cold loaders (e.g. `cold_load_consolidated_bundle`) stay strict on Stage-3 bundles.
        if self._skip_pretrained_load and self.aux_slot_readout is None:
            aux_hidden_key = "aux_slot_readout.heads.chiral.0.weight"
            if aux_hidden_key in state_dict:
                self.enable_aux_slot_readout(hidden=int(state_dict[aux_hidden_key].shape[0]))

    def _build_aux_slot_readout(self, device: Optional[torch.device] = None) -> AuxSlotReadout:
        if not self.use_geo_slots:
            raise ValueError("use_aux_slot_readout=True requires use_geo_slots=True (arm_c_native frontend)")
        mod = AuxSlotReadout(
            slot_dim=int(self.geo_slots_cfg.slot_dim),
            hidden=int(self.aux_slot_readout_hidden),
            num_rel_tokens=4 if self.enable_relational_slots else 0,
        )
        if device is not None:
            mod = mod.to(device=device)
        self.aux_slot_readout = mod
        return mod

    def enable_aux_slot_readout(
        self,
        weight: Optional[float] = None,
        hidden: Optional[int] = None,
    ) -> AuxSlotReadout:
        """Attach a freshly initialized FP32 AuxSlotReadout (Stage-2 bundle -> Stage-3 warm load).

        All pre-existing tensors stay untouched, so a strict Stage-2 load followed by this call is an exact
        "strict-minus-new-aux-head" warm start. Must run BEFORE FSDP2 sharding and optimizer construction.
        """
        if weight is not None:
            self.aux_slot_readout_weight = float(weight)
        if self.aux_slot_readout is not None:
            return self.aux_slot_readout
        if hidden is not None:
            self.aux_slot_readout_hidden = int(hidden)
        self.use_aux_slot_readout = True
        self.geo_slots_cfg.use_aux_slot_readout = True
        self.geo_slots_cfg.aux_slot_readout_weight = float(self.aux_slot_readout_weight)
        self.geo_slots_cfg.aux_slot_readout_hidden = int(self.aux_slot_readout_hidden)
        ref = next(self.parameters())
        return self._build_aux_slot_readout(device=ref.device)

    def _load_qwen_visual_safetensors(self, ckpt_path: Path) -> int:
        sd: Dict[str, torch.Tensor] = {}
        with safe_open(str(ckpt_path), framework="pt", device="cpu") as f:
            for k in f.keys():
                if k.startswith("model.visual."):
                    sd[k[len("model.visual.") :]] = f.get_tensor(k)
        if not sd:
            raise RuntimeError(f"Qwen visual checkpoint {ckpt_path} contains 0 'model.visual.*' tensors.")
        res = self.lm.model.visual.load_state_dict(sd, strict=False)
        bad_missing = [k for k in res.missing_keys if not k.endswith(".inv_freq")]
        if bad_missing or res.unexpected_keys:
            raise RuntimeError(
                f"Incomplete/mismatched Qwen visual safetensors {ckpt_path}: "
                f"missing={len(bad_missing)} ({bad_missing[:8]}), unexpected={len(res.unexpected_keys)} ({res.unexpected_keys[:8]})."
            )
        self._recompute_fp32_rotary_inv_freq()
        return len(sd)

    def _load_qwen_safetensors(self, ckpt_path: Path) -> int:
        self.enforce_gated_deltanet_fp32()
        sd: Dict[str, torch.Tensor] = {}
        with safe_open(str(ckpt_path), framework="pt", device="cpu") as f:
            for k in f.keys():
                sd[k] = f.get_tensor(k)
        if not sd:
            raise RuntimeError(f"Qwen safetensors file {ckpt_path} contains 0 tensors.")
        res = self.lm.load_state_dict(sd, strict=False)
        tied_embeds = bool(getattr(self.lm.config, "tie_word_embeddings", False))
        bad_missing = [
            k
            for k in res.missing_keys
            if not k.endswith(".inv_freq") and not (tied_embeds and k == "lm_head.weight")
        ]
        if bad_missing or res.unexpected_keys:
            raise RuntimeError(
                f"Refusing partial or mismatched Qwen safetensors file {ckpt_path}: "
                f"missing={len(bad_missing)} ({bad_missing[:8]}), "
                f"unexpected={len(res.unexpected_keys)} ({res.unexpected_keys[:8]})."
            )
        if tied_embeds and "lm_head.weight" in res.missing_keys and hasattr(self.lm, "tie_weights"):
            self.lm.tie_weights()
        self.enforce_gated_deltanet_fp32()
        self._recompute_fp32_rotary_inv_freq()
        return len(sd)

    def load_stage1a_checkpoint(self, ckpt_path: str | Path) -> Tuple[int, List[str]]:
        """Load trained Stage-1A front-end weights while keeping fusion_gate=0 (fails closed if 0 keys loaded)."""
        payload = torch.load(str(ckpt_path), map_location="cpu", weights_only=False)
        raw_sd: Dict[str, torch.Tensor] = payload.get("model_state_dict", payload)
        loaded = 0
        skipped: List[str] = []

        front_sd = self.frontend.state_dict()
        for k, v in raw_sd.items():
            if k in front_sd and front_sd[k].shape == v.shape and k != "fusion_gate":
                front_sd[k] = v
                loaded += 1
            else:
                skipped.append(k)
        if loaded == 0:
            raise RuntimeError(f"load_stage1a_checkpoint loaded 0 matching keys from {ckpt_path!r}; refusing silent no-op.")
        if hasattr(self.frontend, "enforce_fp32_geometry"):
            self.frontend.enforce_fp32_geometry()
        self.frontend.load_state_dict(front_sd, strict=False)
        self.frontend.set_gate_zero()
        return loaded, skipped

    def load_qmg_checkpoint(
        self,
        ckpt_path: str | Path,
        *,
        load_vision_lora: Optional[bool] = None,
    ) -> Dict[str, object]:
        """Fail-closed warm-start for `self.micro_grounder` (and optionally vision tail/merger LoRA keys).

        When `load_vision_lora=False` (or `load_vision_lora is None` and `self.freeze_qwen_vision=True`),
        loads ONLY `self.micro_grounder` weights and NEVER overwrites `vision_lora` `B=0` weights.
        Supports both `work_qwen_micro_grounder/runs/ab_640_premerge_lora_last2/` (directory or
        `best_ckpt.pt` containing `{"model": ..., "last2": ..., "merger": ...}`) and direct
        `micro_grounder` state dicts, adapting 0-D `sim_logit_scale` -> 1-D `(1,)` cleanly.
        """
        if self.micro_grounder is None:
            raise RuntimeError(
                "load_qmg_checkpoint requires `micro_grounder` to be enabled (`micro_grounder_cfg.enabled=True`)."
            )
        eff_load_vis_lora = (not bool(self.freeze_qwen_vision)) if load_vision_lora is None else bool(load_vision_lora)
        p = Path(ckpt_path)
        if p.is_dir():
            cand = p / "best_ckpt.pt"
            if cand.is_file():
                p = cand
        if not p.is_file():
            raise FileNotFoundError(f"Explicit qmg_ckpt path does not exist (refusing silent skip): {p}")

        raw = torch.load(str(p), map_location="cpu", weights_only=False)
        if not isinstance(raw, dict):
            raise RuntimeError(f"Unrecognized QMG checkpoint format at {p}: expected dict, got {type(raw).__name__}")

        if "model" in raw and isinstance(raw["model"], dict):
            raw_qmg = raw["model"]
        elif "micro_grounder" in raw and isinstance(raw["micro_grounder"], dict):
            raw_qmg = raw["micro_grounder"]
        else:
            raw_qmg = raw

        target_sd = self.micro_grounder.state_dict()
        clean_qmg: Dict[str, torch.Tensor] = {}
        for k, v in raw_qmg.items():
            if not torch.is_tensor(v):
                continue
            nk = k[len("micro_grounder.") :] if k.startswith("micro_grounder.") else k
            if nk == "sim_logit_scale" and v.ndim == 0 and nk in target_sd and target_sd[nk].ndim == 1:
                v = v.reshape(1)
            if nk not in target_sd:
                raise RuntimeError(
                    f"Unexpected key {k!r} in qmg_ckpt {p} (refusing silent drop; expected keys like {list(target_sd.keys())[:5]})."
                )
            if tuple(v.shape) != tuple(target_sd[nk].shape):
                raise RuntimeError(
                    f"Shape mismatch on qmg_ckpt key {nk!r}: ckpt={tuple(v.shape)} != model={tuple(target_sd[nk].shape)}"
                )
            clean_qmg[nk] = v.to(dtype=target_sd[nk].dtype)

        missing_qmg = sorted(set(target_sd.keys()) - set(clean_qmg.keys()))
        if missing_qmg:
            raise RuntimeError(
                f"Incomplete qmg_ckpt {p}: missing {len(missing_qmg)} micro_grounder keys ({missing_qmg[:8]})."
            )
        self.micro_grounder.load_state_dict(clean_qmg, strict=True)

        # Load matching vision tail (`last2`) & `merger` LoRA weights into `self.lm.model.visual` when present
        vis_lora_loaded = 0
        vis_lora_expected = 0
        visual = getattr(getattr(self.lm, "model", None), "visual", None)
        vis_params: Dict[str, nn.Parameter] = dict(visual.named_parameters()) if visual is not None else {}

        def _apply_vis_lora_sd(src_sd: Optional[Dict[str, Any]], kind: str) -> Tuple[int, int]:
            if not isinstance(src_sd, dict):
                return 0, 0
            n_exp = 0
            n_hit = 0
            for raw_k, val in src_sd.items():
                if not torch.is_tensor(val) or ("lora_a" not in raw_k and "lora_b" not in raw_k):
                    continue
                n_exp += 1
                if kind == "last2":
                    m = re.match(r"^block(\d+)\.(.*)$", raw_k)
                    mapped = f"blocks.{m.group(1)}.{m.group(2)}" if m is not None else raw_k
                else:
                    mapped = raw_k if raw_k.startswith("merger.") else f"merger.{raw_k}"
                cand_keys = [mapped]
                if mapped.endswith(("lora_a", "lora_b")):
                    cand_keys.append(f"{mapped}.weight")
                matched_k = next((ck for ck in cand_keys if ck in vis_params), None)
                if matched_k is None:
                    if self.vision_lora_cfg.enabled:
                        raise RuntimeError(
                            f"qmg_ckpt {p} contains {kind} LoRA key {raw_k!r} (mapped={cand_keys}) "
                            "missing from model.lm.model.visual (check vision_lora start_block/end_block/include_merger!)."
                        )
                    continue
                param = vis_params[matched_k]
                if tuple(val.shape) != tuple(param.shape):
                    raise RuntimeError(
                        f"Vision LoRA shape mismatch for {matched_k!r}: ckpt={tuple(val.shape)} != model={tuple(param.shape)}"
                    )
                with torch.no_grad():
                    param.data.copy_(val.to(device=param.device, dtype=param.dtype))
                n_hit += 1
            return n_hit, n_exp

        def _count_vis_lora_sd(src_sd: Optional[Dict[str, Any]]) -> int:
            if not isinstance(src_sd, dict):
                return 0
            return sum(
                1
                for raw_k, val in src_sd.items()
                if torch.is_tensor(val) and ("lora_a" in raw_k or "lora_b" in raw_k)
            )

        if eff_load_vis_lora:
            h_l2, e_l2 = _apply_vis_lora_sd(raw.get("last2"), "last2")
            h_mg, e_mg = _apply_vis_lora_sd(raw.get("merger"), "merger")
            vis_lora_loaded = h_l2 + h_mg
            vis_lora_expected = e_l2 + e_mg
        else:
            vis_lora_loaded = 0
            vis_lora_expected = _count_vis_lora_sd(raw.get("last2")) + _count_vis_lora_sd(raw.get("merger"))

        return {
            "source_ckpt": str(p),
            "qmg_keys_loaded": len(clean_qmg),
            "vision_lora_keys_loaded": vis_lora_loaded,
            "vision_lora_keys_in_ckpt": vis_lora_expected,
            "load_vision_lora": bool(eff_load_vis_lora),
            "grounder_only": not bool(eff_load_vis_lora),
        }

    def train(self, mode: bool = True) -> "SpatialV2Stage2Model":
        super().train(mode)
        # Critical fix from launch_orchard_vla_testl: explicitly force Qwen3_5TextModel & its layers
        # into .train(mode) so GradientCheckpointingLayer.__call__ (`if self.gradient_checkpointing and self.training`)
        # is never silently bypassed.
        self.lm.train(mode)
        self.lm.model.language_model.train(mode)
        for layer in self.lm.model.language_model.layers:
            layer.train(mode)
        if self.freeze_scale_donor:
            self.scale_donor.eval()
        return self

    def encode_qwen_visual_base(self, rgb_qwen: torch.Tensor) -> Tuple[torch.Tensor, int, int]:
        """Run Qwen3.5 ViT + 2x2 spatial patch merger with single-frame temporal_patch=2 isolation.

        Args:
            rgb_qwen: `[B, N, 3, H_q, W_q]` where `H_q = grid_h * 16, W_q = grid_w * 16`.
        Returns:
            `(vis_base [B, N, Hm*Wm, D_lm], Hm, Wm)`.
        """
        v_out = extract_qwen_vision_features(
            self.lm.model.visual,
            rgb_qwen,
            self.cfg.hidden_size,
            capture_taps=False,
        )
        return v_out.vis_base, v_out.merged_hw[0], v_out.merged_hw[1]

    @staticmethod
    def _extract_canonical_slot_inputs(
        slots_out: Optional[GeoControlSlotsOutput],
        view_mask: Optional[torch.Tensor] = None,
    ) -> Dict[str, Optional[torch.Tensor]]:
        """Extract robot-base entity slot geometry for `CanonicalContactHead` (ZERO `.detach()`, ZERO eigenvectors)."""
        if slots_out is None:
            return {
                "slot_pos_base": None,
                "slot_log_sigma": None,
                "slot_conf": None,
                "slot_tokens": None,
            }
        slot_pos_base = slots_out.center_3d                # [B, E, 3] (already in robot-base frame when base_valid)
        n_ent = int(slot_pos_base.shape[1])
        slot_tokens_ent = slots_out.slot_tokens[:, 1 : 1 + n_ent, :]  # [B, E, S] (skip slot 0 cam & optional 4 rel slots)
        if slots_out.cov_3x3 is not None:
            trace_mean = (
                slots_out.cov_3x3[..., 0, 0] + slots_out.cov_3x3[..., 1, 1] + slots_out.cov_3x3[..., 2, 2]
            ) / 3.0
            slot_log_sigma = 0.5 * torch.log(trace_mean.float().clamp(min=1e-6))
        else:
            slot_log_sigma = 0.5 * torch.log(slots_out.cov_3d.float().mean(dim=-1).clamp(min=1e-6))
        if view_mask is not None:
            vm_f = view_mask.float()
            slot_conf = (slots_out.visibility.float() * vm_f.unsqueeze(-1)).sum(dim=1) / vm_f.sum(
                dim=1, keepdim=True
            ).clamp(min=1.0)
        else:
            slot_conf = slots_out.visibility.float().mean(dim=1)
        return {
            "slot_pos_base": slot_pos_base,
            "slot_log_sigma": slot_log_sigma,
            "slot_conf": slot_conf.clamp(min=1e-4, max=1.0),
            "slot_tokens": slot_tokens_ent,
        }

    def _run_geo_heads_at_tap(
        self,
        pose_head: GeoPoseHead,
        depth_head: GeoDepthHead,
        h_cam: torch.Tensor,
        h_vis: torch.Tensor,
        fine_geo: torch.Tensor,
        view_mask: torch.Tensor,
        streaming_causal: bool = False,
    ) -> Stage2TapOutputs:
        h2, w2 = fine_geo.shape[2], fine_geo.shape[3]
        pose_out = pose_head(h_cam, h_vis, view_mask=view_mask, streaming_causal=streaming_causal)
        depth_out = depth_head(
            h_vis,
            fine_geo,
            log_fx_w=pose_out.log_fx_w,
            log_fy_h=pose_out.log_fy_h,
            view_mask=view_mask,
            streaming_causal=streaming_causal,
        )
        if self.scale_donor.loaded and self.scale_donor.log_gamma_donor is not None:
            donor_shift = self.scale_donor.log_gamma_donor.to(depth_out.log_depth.dtype)
            depth_out.log_depth = depth_out.log_depth + donor_shift
            depth_out.depth = torch.exp(depth_out.log_depth.float()).to(depth_out.depth.dtype)
        k_pred_fine = build_intrinsics_matrix(pose_out.log_fx_w, pose_out.log_fy_h, width=w2, height=h2)
        pmap_pred = unproject_depth(depth_out.depth, k_pred_fine, pose_out.rot_canon, pose_out.trans_canon)
        return Stage2TapOutputs(pose_out=pose_out, depth_out=depth_out, pmap_pred=pmap_pred)

    @staticmethod
    def _resolve_prompt_only_mask(
        input_ids: torch.Tensor,
        attention_mask: Optional[torch.Tensor],
        labels: Optional[torch.Tensor],
        prompt_attention_mask: Optional[torch.Tensor],
        *,
        is_training: bool = False,
        allow_full_prompt_slots: bool = False,
    ) -> torch.Tensor:
        """Compute strict prompt-only mask `[B, T]` bool excluding ALL assistant/answer tokens (P0.5).

        - When `labels is not None`: ALWAYS intersects any explicit `prompt_attention_mask` with the
          strict pre-first-label mask `(~at_or_after_asst) & (labels == -100)` so an all-ones explicit
          mask can NEVER override contradictory labels!
        - When BOTH `labels is None` AND `prompt_attention_mask is None` during training: fails closed
          (`ValueError`) unless `allow_full_prompt_slots=True` is passed explicitly.
        """
        bsz, t_len = input_ids.shape
        device = input_ids.device
        base_mask = (
            attention_mask.to(device=device).bool()
            if attention_mask is not None
            else torch.ones((bsz, t_len), dtype=torch.bool, device=device)
        )
        if labels is not None:
            lbl_text = labels[:, -t_len:].to(device=device) if labels.shape[1] >= t_len else labels.to(device=device)
            is_asst = lbl_text != -100
            at_or_after_asst = is_asst.long().cumsum(dim=-1) > 0
            label_allowed = base_mask & (~at_or_after_asst) & (~is_asst)
            if prompt_attention_mask is not None:
                return prompt_attention_mask.to(device=device).bool() & label_allowed
            return label_allowed

        if prompt_attention_mask is not None:
            return prompt_attention_mask.to(device=device).bool() & base_mask

        # P0.5: Fail closed in BOTH training AND eval() whenever both `labels` and
        # `prompt_attention_mask` are absent, unless `allow_full_prompt_slots=True` is passed explicitly!
        if not allow_full_prompt_slots:
            raise ValueError(
                "Refusing to admit all text tokens into GeoControlSlots/MicroGrounder when both "
                "`labels` and `prompt_attention_mask` are None (P0.5 gold-answer leakage guard in train & eval). "
                "Supply `labels`, `prompt_attention_mask`, or pass `allow_full_prompt_slots=True` explicitly "
                "for prompt-only inference."
            )
        return base_mask

    def forward(
        self,
        rgb_qwen: torch.Tensor,
        rgb_da3: torch.Tensor,
        input_ids: torch.Tensor,
        attention_mask: Optional[torch.Tensor] = None,
        prompt_attention_mask: Optional[torch.Tensor] = None,
        labels: Optional[torch.Tensor] = None,
        timestamps: Optional[torch.Tensor] = None,
        stream_ids: Optional[torch.Tensor] = None,
        view_mask: Optional[torch.Tensor] = None,
        frame_ids: Optional[torch.Tensor] = None,
        batch: Optional[Dict[str, torch.Tensor]] = None,
        teacher_feats: Optional[torch.Tensor] = None,
        return_logits: Optional[bool] = None,
        K_supplied: Optional[torch.Tensor] = None,
        K_ref_hw: Optional[Tuple[int, int]] = None,
        fk_baseline_m: Optional[torch.Tensor] = None,
        cam_height_m: Optional[torch.Tensor] = None,
        world_to_base_T: Optional[torch.Tensor] = None,
        base_transform_valid: Optional[torch.Tensor] = None,
        proprio: Optional[torch.Tensor] = None,
        gripper_vel: Optional[torch.Tensor] = None,
        t_goal: Optional[torch.Tensor] = None,
        prev_state: Optional[GeoSlotStreamState] = None,
        streaming_causal: bool = False,
        return_action_distribution: bool = False,
        allow_full_prompt_slots: bool = False,
        # Spatial-V2 v1.0 optional streaming / serving controls (all default None -> legacy identical)
        kv_cache: Optional[ArmCKVCache] = None,
        prev_entity_state: Optional[StructuredEntityState] = None,
        attention_mode: Optional[ArmCAttentionMode] = None,
        action_exit_layer: Optional[int] = None,
        run_aux_tap_heads: Optional[bool] = None,
        # Stage-3 controls (all defaults -> exact legacy path)
        slot_intervention_mode: str = "none",
        slot_intervention_seed: int = 0,
        lm_past_key_values: Optional[Any] = None,
        logits_to_keep: int = 0,
    ) -> Stage2ForwardOutput | Tuple[Stage2ForwardOutput, torch.Tensor, Dict[str, torch.Tensor]]:
        if slot_intervention_mode not in SLOT_INTERVENTION_MODES:
            raise ValueError(
                f"Unsupported slot_intervention_mode={slot_intervention_mode!r}; expected {SLOT_INTERVENTION_MODES}"
            )
        bsz, n_views = rgb_qwen.shape[:2]
        device = rgb_qwen.device

        viewset: ViewSetBatch = build_viewset_batch(
            mode="video",
            batch_size=bsz,
            num_views=n_views,
            stream_ids=stream_ids,
            timestamps=timestamps,
            device=device,
        )
        if view_mask is not None:
            viewset.view_mask = view_mask.to(device=device).bool()

        # Pull optional calibrated metadata from `batch` if not passed directly
        if batch is not None:
            if K_supplied is None and "K_supplied" in batch:
                K_supplied = batch["K_supplied"]
            if fk_baseline_m is None and "fk_baseline_m" in batch:
                fk_baseline_m = batch["fk_baseline_m"]
            if cam_height_m is None and "cam_height_m" in batch:
                cam_height_m = batch["cam_height_m"]
            if world_to_base_T is None and "world_to_base_T" in batch:
                world_to_base_T = batch["world_to_base_T"]
            if base_transform_valid is None and "base_transform_valid" in batch:
                base_transform_valid = batch["base_transform_valid"]
            if proprio is None and "proprio" in batch:
                proprio = batch["proprio"]
            if gripper_vel is None:
                gripper_vel = batch.get("gripper_vel", batch.get("vel"))
            if t_goal is None and "t_goal" in batch:
                t_goal = batch["t_goal"]
            if prompt_attention_mask is None and "prompt_attention_mask" in batch:
                prompt_attention_mask = batch["prompt_attention_mask"]
            if frame_ids is None and "frame_ids" in batch:
                frame_ids = batch["frame_ids"]

        if frame_ids is not None:
            f_ids_t = torch.as_tensor(frame_ids, device=device, dtype=torch.long)
            if f_ids_t.ndim == 1:
                f_ids_t = f_ids_t.unsqueeze(0).expand(bsz, -1)
            viewset.mrope_time_ids = f_ids_t.clone()
        else:
            f_ids_t = None

        effective_labels = labels if labels is not None else (batch.get("labels") if batch is not None else None)

        # 1. Text embeddings & P0.5 strict prompt-only mask (ZERO assistant/answer leakage into GeoControlSlots/QMG!)
        text_embeds = self.lm.model.language_model.embed_tokens(input_ids)
        slot_text_mask = self._resolve_prompt_only_mask(
            input_ids=input_ids,
            attention_mask=attention_mask,
            labels=effective_labels,
            prompt_attention_mask=prompt_attention_mask,
            is_training=bool(self.training and (self.use_geo_slots or self.micro_grounder is not None)),
            allow_full_prompt_slots=allow_full_prompt_slots,
        )
        slot_text_embeds = text_embeds * slot_text_mask.unsqueeze(-1).to(text_embeds.dtype)

        # 2. Shared single-pass Qwen3.5 visual stream + multi-view correspondence/native front-end (P1.5 invalid view isolation)
        vm_bool = viewset.view_mask
        rgb_qwen_in = rgb_qwen
        rgb_da3_in = rgb_da3
        if not bool(vm_bool.all().item()):
            rgb_qwen_in = rgb_qwen * vm_bool[:, :, None, None, None].to(rgb_qwen.dtype)
            rgb_da3_in = rgb_da3 * vm_bool[:, :, None, None, None].to(rgb_da3.dtype)

        capture_v_taps = self.micro_grounder is not None
        vis_feats = extract_qwen_vision_features(
            self.lm.model.visual,
            rgb_qwen_in,
            self.cfg.hidden_size,
            capture_taps=capture_v_taps,
            mid_block_idx=self.micro_grounder_cfg.mid_vision_block,
        )
        vis_base = vis_feats.vis_base
        hm, wm = vis_feats.merged_hw
        if not bool(vm_bool.all().item()):
            vis_base = vis_base * vm_bool[:, :, None, None].to(vis_base.dtype)
        vis_base_2d = vis_base.reshape(bsz, n_views, hm, wm, self.cfg.hidden_size)

        defer_slots = bool(self.micro_grounder is not None and self.use_geo_slots)
        if isinstance(self.frontend, ArmCNativeFrontend):
            front_out = self.frontend(
                rgb_da3_in,
                viewset=viewset,
                text_embeds=slot_text_embeds,
                text_attention_mask=slot_text_mask,
                K_supplied=K_supplied,
                K_ref_hw=K_ref_hw,
                fk_baseline_m=fk_baseline_m,
                cam_height_m=cam_height_m,
                world_to_base_T=world_to_base_T,
                base_transform_valid=base_transform_valid,
                prev_slot_state=prev_state,
                streaming_causal=streaming_causal,
                defer_slots=defer_slots,
                attention_mode=attention_mode,
                kv_cache=kv_cache,
                vis_semantic_2d=vis_base_2d,
                prev_entity_state=prev_entity_state,
            )
        else:
            front_out = self.frontend(rgb_da3_in, viewset=viewset)

        # Multi-resolution geometry bridge interpolation: align Arm C `vis_delta` to Qwen `(hm, wm)`
        # WITHOUT ever downsampling or compressing Qwen visual tokens (`vis_base`).
        hm_geo, wm_geo = front_out.h_vis_front.shape[2], front_out.h_vis_front.shape[3]
        if (hm_geo, wm_geo) == (hm, wm):
            vis_delta_aligned = front_out.vis_delta.to(vis_base.dtype)
        else:
            vis_delta_2d = (
                front_out.vis_delta.reshape(bsz * n_views, hm_geo, wm_geo, self.cfg.hidden_size)
                .permute(0, 3, 1, 2)
                .float()
            )
            vis_delta_aligned = (
                F.interpolate(vis_delta_2d, size=(hm, wm), mode="bilinear", align_corners=False)
                .permute(0, 2, 3, 1)
                .reshape(bsz, n_views, hm * wm, self.cfg.hidden_size)
                .to(vis_base.dtype)
            )

        # Zero-init gated fusion: when fusion_gate == 0.0, vis_delta == 0.0 and vis_fused == vis_base
        vis_fused = vis_base + vis_delta_aligned
        if not bool(vm_bool.all().item()):
            vis_fused = vis_fused * vm_bool[:, :, None, None].to(vis_fused.dtype)
        l_vis = n_views * hm * wm
        vis_flat = vis_fused.reshape(bsz, l_vis, self.cfg.hidden_size)

        # WholeVisMask25 (v1.1): ONLY active in train() when whole_vis_mask_prob > 0.0 (STRICTLY off in eval()!).
        # Independently per sample zeroes the visual prefix entering LLM L0 via FSDP2-safe `* keep_vis`
        # while keeping StructuredSE3ControlSlots + QueryConditionedSE3RelationalSlots 100% live at L16/L24!
        if self.training and self.whole_vis_mask_prob > 0.0:
            drop_vis = torch.rand((bsz,), device=vis_flat.device) < float(self.whole_vis_mask_prob)
            keep_vis = (~drop_vis).to(vis_flat.dtype).view(bsz, 1, 1)
            vis_flat = vis_flat * keep_vis

        # 3. Concatenate visual prefix embeddings + text embeddings for Qwen3.5 language model
        inputs_embeds = torch.cat([vis_flat, text_embeds.to(vis_flat.dtype)], dim=1)

        vis_attn_bool = vm_bool.unsqueeze(-1).expand(bsz, n_views, hm * wm).reshape(bsz, l_vis)
        if attention_mask is not None or not bool(vm_bool.all().item()):
            txt_attn_long = (
                attention_mask.to(device=device, dtype=torch.long)
                if attention_mask is not None
                else torch.ones((bsz, input_ids.shape[1]), dtype=torch.long, device=device)
            )
            full_attention_mask: Optional[torch.Tensor] = torch.cat(
                [vis_attn_bool.to(dtype=txt_attn_long.dtype), txt_attn_long], dim=1
            )
        else:
            full_attention_mask = None

        # P1.7: Valid-visual + prompt-only memory mask for VLA heads (no invalid views, no padding, no answer leakage)
        vla_base_mask = torch.cat([vis_attn_bool, slot_text_mask], dim=1)  # [B, l_vis + T] bool
        # Guard against all-False row so SDPA never produces NaN
        empty_vla_row = ~vla_base_mask.any(dim=-1, keepdim=True)
        if empty_vla_row.any():
            vla_base_mask = vla_base_mask.clone()
            vla_base_mask[:, 0:1] = vla_base_mask[:, 0:1] | empty_vla_row

        want_logits = (not self.training) if return_logits is None else return_logits
        lm_text = self.lm.model.language_model
        n_total_layers = int(lm_text.config.num_hidden_layers)
        eff_action_exit = action_exit_layer if action_exit_layer is not None else self.serving_cfg.action_exit_layer
        can_early_exit = (
            eff_action_exit is not None
            and (not self.training)
            and (not want_logits)
            and self.vla_head_mode != "none"
            and batch is None
            and labels is None
            and lm_past_key_values is None
            and int(eff_action_exit) < n_total_layers
        )
        n_active_layers = int(eff_action_exit) if can_early_exit else n_total_layers

        # 4. Run Qwen3.5 LM layers with exact L8 grounding boundary (QwenMicroGrounder -> StructuredSE3ControlSlots),
        #    checkpoint-safe slot cross-attention injection (layers 16 & 24), and tap capture outside each layer.
        active_tap_ids = set(self.tap_layers)
        if self.use_vla_aux:
            if self.flow_expert is not None:
                active_tap_ids.update(self.cfg.flow_expert.tap_layers)
            if self.qwen_oft_head is not None or self.nav_action_head is not None:
                active_tap_ids.update(self.vla_head_cfg.tap_layers)
        slot_layer_ids = (
            set(self.slot_inject_layers)
            if (self.use_geo_slots and len(self.slot_cross_attns) > 0)
            else set()
        )

        captured_taps: Dict[int, torch.Tensor] = {}
        slots_out = front_out.slots_out
        inj_slot_tokens: Optional[torch.Tensor] = None
        inj_slot_pv: Optional[torch.Tensor] = None
        qmg_out: Optional[QwenMicroGrounderOutput] = None
        qmg_sup_out: Optional[QwenMicroGrounderOutput] = None
        grounding_lid = int(self.micro_grounder_cfg.grounding_lm_layer)
        vis_per_view = hm * wm

        # P1.6: Flat 1D position_ids matches Qwen3_5TextModel.forward(inputs_embeds=...) (decoder-level
        # parent parity) when `frame_ids is None`. When original `frame_ids` are supplied (multi-view
        # anchor sampling), encode original frame indices onto MRoPE temporal axis `mrope_position_ids[0]`
        # so anchor-frame references reach the language backbone directly!
        seq_total = inputs_embeds.shape[1]
        pos_1d = torch.arange(seq_total, device=inputs_embeds.device)
        position_ids_4 = pos_1d.view(1, 1, -1).expand(4, bsz, -1)
        text_position_ids = position_ids_4[0]
        if f_ids_t is not None and f_ids_t.shape == (bsz, n_views):
            mrope_position_ids = position_ids_4[1:].clone()
            vis_frame_t = (
                f_ids_t.clamp_min(0).unsqueeze(-1).expand(bsz, n_views, vis_per_view).reshape(bsz, l_vis)
            )
            mrope_position_ids[0, :, :l_vis] = pos_1d[:l_vis].unsqueeze(0) + vis_frame_t
            max_f = f_ids_t.clamp_min(0).max(dim=1, keepdim=True).values
            mrope_position_ids[0, :, l_vis:] = pos_1d[l_vis:].unsqueeze(0) + max_f
        else:
            mrope_position_ids = position_ids_4[1:]

        causal_mask = _create_causal_mask_compat(
            config=lm_text.config,
            inputs_embeds=inputs_embeds,
            attention_mask=full_attention_mask,
            cache_position=pos_1d,
            position_ids=text_position_ids,
        )
        linear_attn_mask = _update_linear_attn_mask_compat(lm_text, full_attention_mask, pos_1d)

        hidden_states = inputs_embeds
        position_embeddings = lm_text.rotary_emb(hidden_states, mrope_position_ids)

        for i, decoder_layer in enumerate(lm_text.layers[:n_active_layers]):
            layer_mask = linear_attn_mask if lm_text.config.layer_types[i] == "linear_attention" else causal_mask
            dl_cls = type(decoder_layer)
            dl_takes_cache_pos = _DECODER_LAYER_TAKES_CACHE_POS.get(dl_cls)
            if dl_takes_cache_pos is None:
                dl_takes_cache_pos = "cache_position" in inspect.signature(decoder_layer.forward).parameters
                _DECODER_LAYER_TAKES_CACHE_POS[dl_cls] = dl_takes_cache_pos
            dl_kwargs: Dict[str, Any] = {
                "position_embeddings": position_embeddings,
                "attention_mask": layer_mask,
                "position_ids": text_position_ids,
                "past_key_values": lm_past_key_values,
                "use_cache": lm_past_key_values is not None,
            }
            if dl_takes_cache_pos:
                dl_kwargs["cache_position"] = pos_1d
            hidden_states = decoder_layer(hidden_states, **dl_kwargs)
            lid = i + 1
            if self.micro_grounder is not None and lid == grounding_lid:
                # Exact L8 grounding boundary: strictly P0.5 prompt-only L0 + L8 text tokens -> QMG -> SE(3) slots
                l8_prompt_tokens = hidden_states[:, l_vis:, :] * slot_text_mask.unsqueeze(-1).to(hidden_states.dtype)
                assert vis_feats.x26norm is not None
                qmg_out = self.micro_grounder(
                    vis_pre=vis_feats.x26norm,
                    text_tokens=slot_text_embeds,
                    text_mask=slot_text_mask,
                    vis_mid=vis_feats.x17,
                    vis_merged=vis_base_2d,
                    rgb_hr=rgb_qwen_in,
                    text_tokens_aux=l8_prompt_tokens,
                    view_mask=vm_bool,
                    use_checkpoint=bool(self.gradient_checkpointing and self.training),
                )
                # Auxiliary direct QMG supervision branch (v1.1): gated strictly on schema presence
                # (`"qmg_valid" in batch`, NEVER on `qmg_valid.any()`) so ALL FSDP2 ranks execute
                # the exact same collective sequence even when ranks have asymmetric `qmg_valid`!
                # GT boxes NEVER enter slots or actions; gold QA answer tokens NEVER enter QMG!
                if batch is not None and "qmg_valid" in batch:
                    qmg_valid_b = batch["qmg_valid"].to(device=device).bool()
                    qmg_gt_b = batch["qmg_box_cxcywh"].to(device=device)
                    if qmg_gt_b.ndim == 3:
                        qmg_gt_b = qmg_gt_b.unsqueeze(2)
                    if "qmg_query_ids" in batch and "qmg_query_mask" in batch:
                        q_ids = batch["qmg_query_ids"].to(device=device, dtype=torch.long)
                        q_msk = batch["qmg_query_mask"].to(device=device).bool()
                        raw_q_emb = self.lm.model.language_model.embed_tokens(q_ids)
                        # Keep pos-0 attention sentinel (`q_msk`) so SDPA never NaNs, while explicitly
                        # zeroing inactive (`qmg_valid=False`) target embeddings to literal 0.0 features!
                        if raw_q_emb.ndim == 4:
                            if qmg_valid_b.ndim == 2:
                                q_valid_scale = qmg_valid_b.to(dtype=raw_q_emb.dtype).unsqueeze(-1).unsqueeze(-1)
                            else:
                                q_valid_scale = qmg_valid_b.to(dtype=raw_q_emb.dtype).view(bsz, 1, 1, 1)
                        else:
                            q_valid_row = qmg_valid_b.any(dim=1) if qmg_valid_b.ndim == 2 else qmg_valid_b
                            q_valid_scale = q_valid_row.to(dtype=raw_q_emb.dtype).view(bsz, 1, 1)
                        q_emb = raw_q_emb * q_msk.unsqueeze(-1).to(raw_q_emb.dtype) * q_valid_scale
                        qmg_sup_out = self.micro_grounder(
                            vis_pre=vis_feats.x26norm,
                            text_tokens=q_emb,
                            text_mask=q_msk,
                            vis_mid=vis_feats.x17,
                            vis_merged=vis_base_2d,
                            rgb_hr=rgb_qwen_in,
                            text_tokens_aux=q_emb,
                            view_mask=vm_bool,
                            gt_boxes_cxcywh=qmg_gt_b,
                            use_checkpoint=bool(self.gradient_checkpointing and self.training),
                        )
                    else:
                        q_valid_row = qmg_valid_b.any(dim=1) if qmg_valid_b.ndim == 2 else qmg_valid_b
                        sup_t0 = slot_text_embeds * q_valid_row.to(dtype=slot_text_embeds.dtype).view(bsz, 1, 1)
                        sup_t8 = l8_prompt_tokens * q_valid_row.to(dtype=l8_prompt_tokens.dtype).view(bsz, 1, 1)
                        qmg_sup_out = self.micro_grounder(
                            vis_pre=vis_feats.x26norm,
                            text_tokens=sup_t0,
                            text_mask=slot_text_mask,
                            vis_mid=vis_feats.x17,
                            vis_merged=vis_base_2d,
                            rgb_hr=rgb_qwen_in,
                            text_tokens_aux=sup_t8,
                            view_mask=vm_bool,
                            gt_boxes_cxcywh=qmg_gt_b,
                            use_checkpoint=bool(self.gradient_checkpointing and self.training),
                        )
                if isinstance(self.frontend, ArmCNativeFrontend) and defer_slots:
                    assert front_out.trunk_out is not None and front_out.native_geo is not None
                    eff_attn_mode = (
                        attention_mode if attention_mode is not None else self.frontend.arm_c_attention_mode
                    )
                    eff_causal = bool(streaming_causal) or (eff_attn_mode == "timestamp_causal")
                    slots_out = self.frontend.run_slots(
                        rgb_da3=rgb_da3_in,
                        trunk_out=front_out.trunk_out,
                        geo_out=front_out.native_geo,
                        viewset=viewset,
                        text_embeds=l8_prompt_tokens,
                        text_attention_mask=slot_text_mask,
                        world_to_base_T=world_to_base_T,
                        base_transform_valid=base_transform_valid,
                        prev_slot_state=prev_state,
                        streaming_causal=eff_causal,
                        qmg_out=qmg_out,
                        vis_semantic_2d=vis_base_2d,
                        prev_entity_state=prev_entity_state,
                    )
                    front_out.slots_out = slots_out
            if lid in slot_layer_ids and slots_out is not None:
                if inj_slot_tokens is None:
                    # G3 interventions act strictly on the tokens entering LM slot cross-attention
                    # (`none` returns the identical tensors -> exact 0.0 legacy parity).
                    inj_slot_tokens, inj_slot_pv = apply_slot_intervention(
                        slots_out.slot_tokens,
                        mode=slot_intervention_mode,
                        seed=slot_intervention_seed,
                        slot_tokens_per_view=slots_out.slot_tokens_per_view,
                    )
                hidden_states = self.slot_cross_attns[str(lid)](
                    hidden_states,
                    slot_tokens=inj_slot_tokens,
                    slot_tokens_per_view=inj_slot_pv,
                    vis_tokens_per_view=vis_per_view,
                    num_views=n_views,
                    streaming_causal=streaming_causal,
                )
            if lid in active_tap_ids:
                captured_taps[lid] = hidden_states

        last_hidden = lm_text.norm(hidden_states) if (not can_early_exit or want_logits) else hidden_states

        # 5. Collect front-end geometry + run intermediate LLM tap {16, 24} GeoHeads
        tap_outputs: Dict[str, Stage2TapOutputs] = {}
        if front_out.native_geo is not None:
            tap_outputs["front"] = Stage2TapOutputs(
                pose_out=front_out.native_geo.pose_out,
                depth_out=front_out.native_geo.depth_out,
                pmap_pred=front_out.native_geo.pmap_world,
            )
        else:
            assert self.front_pose_head is not None and self.front_depth_head is not None
            tap_outputs["front"] = self._run_geo_heads_at_tap(
                self.front_pose_head,
                self.front_depth_head,
                front_out.h_cam_front,
                front_out.h_vis_front,
                front_out.fine_geo,
                viewset.view_mask,
                streaming_causal=streaming_causal,
            )

        do_aux_taps = (
            (not can_early_exit or self.vla_head_mode == "flow_expert")
            if run_aux_tap_heads is None
            else bool(run_aux_tap_heads)
        )
        llm_taps_vis: Dict[int, torch.Tensor] = {}
        if do_aux_taps:
            for lid in self.tap_layers:
                if lid not in captured_taps:
                    continue
                k = str(lid)
                h_tap_seq = captured_taps[lid]
                h_tap_vis_flat = h_tap_seq[:, :l_vis, :].reshape(bsz, n_views, hm * wm, self.cfg.hidden_size)
                if not bool(vm_bool.all().item()):
                    h_tap_vis_flat = h_tap_vis_flat * vm_bool[:, :, None, None].to(h_tap_vis_flat.dtype)
                llm_taps_vis[lid] = h_tap_vis_flat
                h_tap_vis = h_tap_vis_flat.reshape(bsz, n_views, hm, wm, self.cfg.hidden_size)
                if (hm, wm) != (hm_geo, wm_geo):
                    h_tap_vis_geo = (
                        F.interpolate(
                            h_tap_vis.reshape(bsz * n_views, hm, wm, self.cfg.hidden_size)
                            .permute(0, 3, 1, 2)
                            .float(),
                            size=(hm_geo, wm_geo),
                            mode="bilinear",
                            align_corners=False,
                        )
                        .permute(0, 2, 3, 1)
                        .reshape(bsz, n_views, hm_geo, wm_geo, self.cfg.hidden_size)
                        .to(h_tap_vis.dtype)
                    )
                else:
                    h_tap_vis_geo = h_tap_vis
                h_tap_cam = h_tap_vis_geo.mean(dim=(2, 3)) + self.tap_cam_projs[k](front_out.h_cam_front)
                tap_outputs[k] = self._run_geo_heads_at_tap(
                    self.tap_pose_heads[k],
                    self.tap_depth_heads[k],
                    h_tap_cam,
                    h_tap_vis_geo,
                    front_out.fine_geo,
                    viewset.view_mask,
                    streaming_causal=streaming_causal,
                )

        # 6. Optional VLA action distribution inference readout (zero external tool calls!)
        action_dist: Optional[ActionDistributionOutput] = None
        if return_action_distribution or (batch is None and labels is None and self.vla_head_mode != "none"):
            if self.qwen_oft_head is not None:
                vla_taps = {lid: captured_taps[lid] for lid in self.vla_head_cfg.tap_layers if lid in captured_taps}
                vla_mem_mask = vla_base_mask.repeat(1, len(vla_taps))
                canon_kw: Dict[str, Optional[torch.Tensor]] = {}
                if self.vla_head_cfg.canonical_contact_conditioning:
                    canon_kw = self._extract_canonical_slot_inputs(slots_out, view_mask=vm_bool)
                    canon_kw["gripper_vel"] = gripper_vel
                action_dist = self.qwen_oft_head(
                    backbone_taps=vla_taps,
                    proprio=proprio,
                    memory_mask=vla_mem_mask,
                    detach_backbone=self.detach_vla_backbone,
                    **canon_kw,
                )
            elif self.nav_action_head is not None:
                vla_taps = {lid: captured_taps[lid] for lid in self.vla_head_cfg.tap_layers if lid in captured_taps}
                vla_mem_mask = vla_base_mask.repeat(1, len(vla_taps))
                if isinstance(self.nav_action_head, FactorizedNavActionHead):
                    pmap_cam_latest = (
                        front_out.native_geo.pmap_cam[:, -1]
                        if (front_out.native_geo is not None and front_out.native_geo.pmap_cam is not None)
                        else None
                    )
                    action_dist = self.nav_action_head(
                        backbone_taps=vla_taps,
                        memory_mask=vla_mem_mask,
                        detach_backbone=self.detach_vla_backbone,
                        pmap_cam_latest=pmap_cam_latest,
                        slot_tokens=slots_out.slot_tokens if slots_out is not None else None,
                    )
                else:
                    action_dist = self.nav_action_head(
                        backbone_taps=vla_taps,
                        memory_mask=vla_mem_mask,
                        detach_backbone=self.detach_vla_backbone,
                    )
            elif self.flow_expert is not None and proprio is not None:
                vla_taps, geo_toks, flow_t_goal, flow_mem_mask = self._build_flow_expert_conditioning(
                    tap_outputs=tap_outputs,
                    h_vis_front=front_out.h_vis_front,
                    last_hidden=last_hidden,
                    captured_taps=captured_taps,
                    vla_base_mask=vla_base_mask,
                    vis_attn_bool=vis_attn_bool,
                    t_goal_override=t_goal,
                )
                sampled = self.flow_expert.sample_actions(
                    proprio=proprio.to(last_hidden.dtype),
                    backbone_taps=vla_taps,
                    geo_tokens=geo_toks,
                    t_goal=flow_t_goal,
                    memory_mask=flow_mem_mask,
                    num_steps=2,
                )
                action_dist = ActionDistributionOutput(mode="flow_expert", actions_mean=sampled)

        aux_slot_out: Optional[Dict[str, torch.Tensor]] = None
        if self.aux_slot_readout is not None and slots_out is not None:
            aux_slot_out = self.aux_slot_readout(slots_out.slot_tokens)

        if want_logits:
            logits_src = last_hidden if int(logits_to_keep) <= 0 else last_hidden[:, -int(logits_to_keep) :, :]
            logits = self.lm.lm_head(logits_src)
        else:
            logits = None

        out = Stage2ForwardOutput(
            logits=logits,
            frontend_out=front_out,
            tap_outputs=tap_outputs,
            llm_taps_vis=llm_taps_vis,
            vis_base=vis_base,
            vis_fused=vis_fused,
            geometry=front_out.native_geo,
            slots=slots_out,
            action_distribution=action_dist,
            next_state=slots_out.next_state if slots_out is not None else None,
            last_hidden=last_hidden if not want_logits else None,
            micro_grounder_out=qmg_out,
            next_kv_cache=front_out.trunk_out.next_kv_cache if front_out.trunk_out is not None else None,
            aux_slot_readout=aux_slot_out,
            injected_slot_tokens=inj_slot_tokens,
        )

        if batch is not None or labels is not None:
            loss, loss_dict = self.compute_joint_loss(
                out=out,
                last_hidden=last_hidden,
                l_vis=l_vis,
                labels=effective_labels,
                batch=batch,
                teacher_feats=teacher_feats,
                captured_taps=captured_taps,
                view_mask=viewset.view_mask,
                vla_base_mask=vla_base_mask,
                vis_attn_bool=vis_attn_bool,
                proprio=proprio,
                gripper_vel=gripper_vel,
                t_goal=t_goal,
                qmg_sup_out=qmg_sup_out,
            )
            return out, loss, loss_dict

        return out

    def _compute_single_tap_geo_loss(
        self,
        tap_name: str,
        tap_out: Stage2TapOutputs,
        batch: Dict[str, torch.Tensor],
        view_mask: torch.Tensor,
    ) -> Tuple[torch.Tensor, Dict[str, torch.Tensor]]:
        bsz, n_views = view_mask.shape[:2]
        depth_valid = batch["depth_valid"].bool() & view_mask.bool()[:, :, None, None]
        l_depth, depth_m = self.depth_loss_fn(
            tap_out.depth_out,
            batch["depth_gt"],
            depth_valid,
            batch["metric_scale_locked"],
            view_mask=view_mask,
        )

        # Codex Stage-1A item #1 fix: explicitly pass depth_valid as pmap_valid so masked pixels
        # are never counted as valid zero support during pointmap loss normalization.
        valid_mask_3d = depth_valid.unsqueeze(-1)
        pmap_pred_masked = torch.where(valid_mask_3d, tap_out.pmap_pred, torch.zeros_like(tap_out.pmap_pred))
        pmap_gt_masked = torch.where(valid_mask_3d, batch["pmap_gt"], torch.zeros_like(batch["pmap_gt"]))

        # Dynamic 4D teacher gating (`has_4d_teacher` per sample in batch)
        has_4d = batch.get("has_4d_teacher")
        if has_4d is not None:
            has_4d_bool = has_4d.bool().view(bsz)
        else:
            has_4d_bool = torch.zeros((bsz,), dtype=torch.bool, device=view_mask.device)

        y_stat_gt: Optional[torch.Tensor] = None
        delta_p_gt: Optional[torch.Tensor] = None
        flow_valid: Optional[torch.Tensor] = None
        delta_p_rev: Optional[torch.Tensor] = None

        if has_4d_bool.any():
            raw_y_stat = batch.get("y_stat_gt")
            if raw_y_stat is not None:
                # Mask non-4D samples with NaN so PoseAnd4DLoss's `torch.isfinite(y_stat_gt)` ignores them
                y_stat_gt = torch.where(
                    has_4d_bool[:, None, None, None],
                    raw_y_stat.float(),
                    torch.full_like(raw_y_stat.float(), float("nan")),
                )
            raw_dp = batch.get("delta_p_gt")
            if raw_dp is not None:
                delta_p_gt = raw_dp
                base_fv = batch.get("flow_valid")
                if base_fv is None:
                    base_fv = torch.ones(raw_dp.shape[:-1], dtype=torch.bool, device=raw_dp.device)
                flow_valid = base_fv.bool() & has_4d_bool.view(bsz, *([1] * (base_fv.ndim - 1)))
            delta_p_rev = batch.get("delta_p_rev")

        p4d, p4d_m = self.pose_4d_loss_fn(
            pose_out=tap_out.pose_out,
            depth_out=tap_out.depth_out,
            rot_gt=batch["rot_gt"],
            trans_gt=batch["trans_gt"],
            gravity_gt=batch["gravity_gt"],
            log_fx_w_gt=batch["log_fx_w_gt"],
            log_fy_h_gt=batch["log_fy_h_gt"],
            plucker_gt=batch["plucker_gt"],
            metric_scale_locked=batch["metric_scale_locked"],
            y_stat_gt=y_stat_gt,
            delta_p_gt=delta_p_gt,
            pmap_pred=pmap_pred_masked,
            pmap_gt=pmap_gt_masked,
            view_mask=view_mask,
            delta_p_rev=delta_p_rev,
            flow_valid=flow_valid,
            pmap_valid=depth_valid,
        )

        # Tiny zero-prior stabilization on 4D flow log-variance & rigidity logits when 4D flow is active
        if tap_name == "front" and self.frontend_type == "arm_c_native" and not self.use_4d_flow:
            reg_4d = tap_out.depth_out.log_depth.new_zeros((), dtype=torch.float32)
        else:
            reg_4d = 1e-4 * (
                tap_out.depth_out.log_var_flow.float().pow(2).mean()
                + tap_out.depth_out.rigidity_logits.float().pow(2).mean()
            )

        w = self.cfg.loss_weights
        tap_total = (
            w.depth * l_depth
            + w.pose * p4d["pose"]
            + w.gravity * p4d["gravity"]
            + w.fov * p4d["fov"]
            + w.ray * p4d["ray"]
            + w.pmap * p4d["pmap"]
            + w.rigidity * p4d["rigidity"]
            + w.flow * p4d["flow"]
            + w.flow_sparsity * p4d["flow_sparsity"]
            + w.reversal * p4d["reversal"]
            + reg_4d
        )
        metrics = {
            f"geo_{tap_name}_total": tap_total.detach(),
            f"geo_{tap_name}_depth": depth_m["depth_total"],
            f"geo_{tap_name}_pose": p4d_m["pose"],
            f"geo_{tap_name}_pmap": p4d_m["pmap"],
            f"geo_{tap_name}_ray": p4d_m["ray"],
            f"geo_{tap_name}_flow": p4d_m["flow"],
            f"geo_{tap_name}_rigidity": p4d_m["rigidity"],
        }
        return tap_total, metrics

    def _build_flow_expert_conditioning(
        self,
        tap_outputs: Dict[str, Stage2TapOutputs],
        h_vis_front: torch.Tensor,
        last_hidden: torch.Tensor,
        captured_taps: Dict[int, torch.Tensor],
        vla_base_mask: Optional[torch.Tensor],
        vis_attn_bool: Optional[torch.Tensor],
        t_goal_override: Optional[torch.Tensor] = None,
    ) -> Tuple[Dict[int, torch.Tensor], torch.Tensor, torch.Tensor, Optional[torch.Tensor]]:
        """Shared FlowExpert conditioning contract used identically by training AND inference (P1.7)."""
        tap16_out = tap_outputs.get("16", tap_outputs["front"])
        hm_f, wm_f = h_vis_front.shape[2], h_vis_front.shape[3]
        h2_f, w2_f = tap16_out.pmap_pred.shape[2], tap16_out.pmap_pred.shape[3]
        pmap_m = F.adaptive_avg_pool2d(
            tap16_out.pmap_pred.float().permute(0, 1, 4, 2, 3).reshape(-1, 3, h2_f, w2_f),
            (hm_f, wm_f),
        )
        dp_m = F.adaptive_avg_pool2d(
            tap16_out.depth_out.delta_p_obj[..., 0, :]
            .float()
            .permute(0, 1, 4, 2, 3)
            .reshape(-1, 3, h2_f, w2_f),
            (hm_f, wm_f),
        )
        ps_m = F.adaptive_avg_pool2d(
            tap16_out.depth_out.p_stat.float().reshape(-1, 1, h2_f, w2_f),
            (hm_f, wm_f),
        )
        geo_toks = (
            torch.cat([pmap_m, dp_m, ps_m], dim=1)
            .permute(0, 2, 3, 1)
            .reshape(last_hidden.shape[0], -1, 7)
            .to(last_hidden.dtype)
        )
        vla_taps = {lid: captured_taps[lid] for lid in self.cfg.flow_expert.tap_layers if lid in captured_taps}
        flow_mem_mask: Optional[torch.Tensor] = None
        if vla_base_mask is not None and vis_attn_bool is not None:
            flow_mem_mask = torch.cat([vla_base_mask.repeat(1, len(vla_taps)), vis_attn_bool], dim=1)
        if t_goal_override is not None:
            t_goal = t_goal_override
        else:
            tap24_out = tap_outputs.get("24", tap16_out)
            bsz_vla = last_hidden.shape[0]
            t_goal = torch.eye(4, device=last_hidden.device, dtype=torch.float32).unsqueeze(0).repeat(bsz_vla, 1, 1)
            t_goal[:, :3, :3] = tap24_out.pose_out.rot_canon[:, -1]
            t_goal[:, :3, 3] = tap24_out.pose_out.trans_canon[:, -1]
        return vla_taps, geo_toks, t_goal, flow_mem_mask

    @staticmethod
    def _compute_zhi_loss(
        z_hi: torch.Tensor,
        depth_gt: torch.Tensor,
        depth_valid: torch.Tensor,
        view_mask: torch.Tensor,
        metric_scale_locked: Optional[torch.Tensor] = None,
        depth_gt_hi: Optional[torch.Tensor] = None,
        depth_valid_hi: Optional[torch.Tensor] = None,
    ) -> torch.Tensor:
        """280x280 DualDPT-guided native metric + per-view SI log-L1 loss on `out.geometry.z_hi` (v1.1)."""
        bsz, n_views, h_hi, w_hi = z_hi.shape
        device = z_hi.device

        if (
            depth_gt_hi is not None
            and depth_valid_hi is not None
            and tuple(depth_gt_hi.shape[-2:]) == (h_hi, w_hi)
        ):
            d_hi_raw = depth_gt_hi.to(device=device).float()
            v_hi_raw = depth_valid_hi.to(device=device).bool()
        else:
            d_clean = torch.nan_to_num(depth_gt.to(device=device).float(), nan=0.0, posinf=0.0, neginf=0.0)
            v_src = depth_valid.to(device=device).bool() & torch.isfinite(depth_gt.to(device=device))
            d_clean = torch.where(v_src, d_clean, torch.zeros_like(d_clean))
            d_hi_raw = F.interpolate(
                d_clean.reshape(bsz * n_views, 1, d_clean.shape[-2], d_clean.shape[-1]),
                size=(h_hi, w_hi),
                mode="nearest",
            ).reshape(bsz, n_views, h_hi, w_hi)
            v_hi_raw = (
                F.interpolate(
                    v_src.float().reshape(bsz * n_views, 1, v_src.shape[-2], v_src.shape[-1]),
                    size=(h_hi, w_hi),
                    mode="nearest",
                ).reshape(bsz, n_views, h_hi, w_hi)
                > 0.5
            )

        vm_hi = view_mask.to(device=device).bool()[:, :, None, None]
        gt_valid_hi = v_hi_raw & vm_hi & torch.isfinite(d_hi_raw) & (d_hi_raw > 0.05) & (d_hi_raw < 25.0)
        if not bool(gt_valid_hi.any().item()):
            return z_hi.float().sum() * 0.0

        m = gt_valid_hi.float()
        m_sum = m.sum(dim=(1, 2, 3))  # [B]
        b_has = (m_sum >= 1.0).float()
        safe_gt = torch.where(
            gt_valid_hi,
            torch.nan_to_num(d_hi_raw, nan=1.0, posinf=1.0, neginf=1.0).clamp(min=0.05, max=25.0),
            torch.ones_like(d_hi_raw),
        )
        log_gt = torch.log(safe_gt)
        z_pred = z_hi.float().clamp(min=0.05, max=25.0)
        log_zh = torch.log(z_pred)

        diff = (log_zh - log_gt) * m
        if metric_scale_locked is not None:
            msl = metric_scale_locked.to(device=device).float().reshape(bsz)
        else:
            msl = torch.ones((bsz,), device=device, dtype=torch.float32)
        b_metric_w = b_has * msl
        b_metric_den = b_metric_w.sum().clamp_min(1.0)

        l_log = ((diff.abs().sum(dim=(1, 2, 3)) / m_sum.clamp_min(1.0)) * b_metric_w).sum() / b_metric_den

        v_sum = m.sum(dim=(2, 3))  # [B, N]
        v_has = (v_sum >= 4.0).float()
        v_mean = diff.sum(dim=(2, 3)) / v_sum.clamp_min(1.0)  # [B, N]
        v_metric_w = v_has * msl[:, None]
        l_vscale = (v_mean.abs() * v_metric_w).sum() / v_metric_w.sum().clamp_min(1.0)

        si_diff = (diff - v_mean[:, :, None, None]) * m
        l_si = ((si_diff.abs().sum(dim=(2, 3)) / v_sum.clamp_min(1.0)) * v_has).sum() / v_has.sum().clamp_min(1.0)

        absrel_pix = ((z_pred - safe_gt).abs() / safe_gt.clamp_min(0.10)) * m
        l_ar = ((absrel_pix.sum(dim=(1, 2, 3)) / m_sum.clamp_min(1.0)) * b_metric_w).sum() / b_metric_den

        return 0.25 * (1.5 * l_log + 1.5 * l_vscale + 2.0 * l_si + 1.0 * l_ar) + z_hi.float().sum() * 0.0

    def compute_joint_loss(
        self,
        out: Stage2ForwardOutput,
        last_hidden: torch.Tensor,
        l_vis: int,
        labels: Optional[torch.Tensor],
        batch: Optional[Dict[str, torch.Tensor]],
        teacher_feats: Optional[torch.Tensor],
        captured_taps: Dict[int, torch.Tensor],
        view_mask: torch.Tensor,
        vla_base_mask: Optional[torch.Tensor] = None,
        vis_attn_bool: Optional[torch.Tensor] = None,
        proprio: Optional[torch.Tensor] = None,
        gripper_vel: Optional[torch.Tensor] = None,
        t_goal: Optional[torch.Tensor] = None,
        qmg_sup_out: Optional[QwenMicroGrounderOutput] = None,
    ) -> Tuple[torch.Tensor, Dict[str, torch.Tensor]]:
        metrics: Dict[str, torch.Tensor] = {}
        device = last_hidden.device

        # 1. L_lm: Next-token CE strictly on assistant turns (visual prefix padded with -100)
        if labels is not None:
            if labels.shape[1] == last_hidden.shape[1]:
                full_labels = labels
            else:
                vis_ignore = torch.full((labels.shape[0], l_vis), -100, dtype=torch.long, device=device)
                full_labels = torch.cat([vis_ignore, labels.to(device)], dim=1)
            l_lm = compute_lm_cross_entropy(last_hidden, self.lm.lm_head, full_labels)
        else:
            l_lm = F.linear(last_hidden[:, :1, :], self.lm.lm_head.weight, self.lm.lm_head.bias).float().sum() * 0.0
        metrics["l_lm"] = l_lm.detach()

        # 2. L_geo: Multi-tap (front, 16, 24) geometry & 4D dynamic losses
        if batch is not None and "depth_gt" in batch:
            geo_losses = []
            for tap_name, tap_out in out.tap_outputs.items():
                g_loss, g_m = self._compute_single_tap_geo_loss(tap_name, tap_out, batch, view_mask)
                geo_losses.append(g_loss)
                metrics.update(g_m)
            l_geo = torch.stack(geo_losses).mean()
        else:
            l_geo = last_hidden.new_zeros((), dtype=torch.float32)
        metrics["l_geo"] = l_geo.detach()

        # 3. L_sf2: SpatialForcing^2 feature + Gram alignment at taps 16 & 24 (+ front-end probe)
        if teacher_feats is not None:
            l_feat, l_gram, sf2_m = self.sf2_loss(
                student_taps=out.llm_taps_vis,
                teacher_feats=teacher_feats,
                valid_mask=view_mask,
            )
            # Front-end SF2 cosine alignment
            tea_clean = torch.nan_to_num(teacher_feats.detach().float(), nan=0.0, posinf=0.0, neginf=0.0)
            bsz, n_views, p_per_view, d_tea = tea_clean.shape
            tea_norm = F.normalize(tea_clean.reshape(bsz, n_views * p_per_view, d_tea), dim=-1, eps=1e-6)
            front_flat = out.frontend_out.h_vis_front.reshape(bsz, n_views * p_per_view, -1)
            front_stu = F.normalize(self.front_sf2_probe(front_flat).float(), dim=-1, eps=1e-6)
            vm_flat = view_mask.bool().unsqueeze(-1).expand(bsz, n_views, p_per_view).reshape(bsz, -1).float()
            l_front_sf2 = ((1.0 - (front_stu * tea_norm).sum(dim=-1)) * vm_flat).sum() / vm_flat.sum().clamp_min(1.0)

            w = self.cfg.loss_weights
            l_sf2 = w.sf2_feat * (0.5 * l_feat + 0.5 * l_front_sf2) + w.sf2_gram * l_gram
            metrics.update(sf2_m)
            metrics["sf2_feat_front"] = l_front_sf2.detach()
        else:
            l_sf2 = last_hidden.new_zeros((), dtype=torch.float32)
        metrics["l_sf2"] = l_sf2.detach()

        # 4. L_vla_aux: Modular VLA action readout (`qwen_oft`, `flow_expert`, or `nav_head`) with detach_backbone=False default
        l_vla = last_hidden.new_zeros((), dtype=torch.float32)
        if self.use_vla_aux and batch is not None:
            vla_valid_t = batch.get("vla_valid")
            vla_keep_mask: Optional[torch.Tensor] = (
                vla_valid_t.to(device=device).bool().reshape(-1) if vla_valid_t is not None else None
            )
            has_any_vla_valid = True if vla_keep_mask is None else bool(vla_keep_mask.any().item())
            bsz_vla = last_hidden.shape[0]

            if self.qwen_oft_head is not None:
                if "actions_gt" not in batch:
                    if self.vla_loss_weight > 0.0:
                        raise ValueError(
                            "vla_head_mode='qwen_oft' requires 'actions_gt' in batch when vla_loss_weight > 0 "
                            "(refusing silent l_vla_aux=0.0)."
                        )
                else:
                    act_gt = batch["actions_gt"]
                    exp_act = (bsz_vla, self.vla_head_cfg.chunk_size, self.vla_head_cfg.action_dim)
                    if tuple(act_gt.shape) != exp_act:
                        raise ValueError(f"qwen_oft actions_gt shape {tuple(act_gt.shape)} != expected {exp_act}")
                    prop_src = proprio if proprio is not None else batch.get("proprio")
                    if prop_src is not None and tuple(prop_src.shape) != (bsz_vla, self.vla_head_cfg.proprio_dim):
                        raise ValueError(
                            f"qwen_oft proprio shape {tuple(prop_src.shape)} != expected {(bsz_vla, self.vla_head_cfg.proprio_dim)}"
                        )
                    vla_taps = {lid: captured_taps[lid] for lid in self.vla_head_cfg.tap_layers if lid in captured_taps}
                    vla_mem_mask = vla_base_mask.repeat(1, len(vla_taps)) if vla_base_mask is not None else None
                    canon_full_kw: Dict[str, Any] = {}
                    if self.vla_head_cfg.canonical_contact_conditioning:
                        canon_full_kw = self._extract_canonical_slot_inputs(out.slots, view_mask=view_mask)
                        canon_full_kw["gripper_vel"] = (
                            gripper_vel if gripper_vel is not None else batch.get("gripper_vel", batch.get("vel"))
                        )
                    p_tgt_gt = batch.get("p_target_gt")
                    p_ref_gt = batch.get("p_ref_gt")
                    paired_dist_out = batch.get("paired_dist_out")
                    if has_any_vla_valid:
                        if vla_keep_mask is not None and not bool(vla_keep_mask.all().item()):
                            sel = vla_keep_mask
                            sub_taps = {k: v[sel] for k, v in vla_taps.items()}
                            sub_canon = {
                                k: (v[sel] if torch.is_tensor(v) else v) for k, v in canon_full_kw.items()
                            }
                            l_vla, dist_out = self.qwen_oft_head.compute_loss(
                                actions_gt=act_gt[sel],
                                backbone_taps=sub_taps,
                                proprio=prop_src[sel] if prop_src is not None else None,
                                memory_mask=vla_mem_mask[sel] if vla_mem_mask is not None else None,
                                detach_backbone=self.detach_vla_backbone,
                                p_target_gt=p_tgt_gt[sel] if p_tgt_gt is not None else None,
                                p_ref_gt=p_ref_gt[sel] if p_ref_gt is not None else None,
                                paired_dist_out=paired_dist_out,
                                **sub_canon,
                            )
                        else:
                            l_vla, dist_out = self.qwen_oft_head.compute_loss(
                                actions_gt=act_gt,
                                backbone_taps=vla_taps,
                                proprio=prop_src,
                                memory_mask=vla_mem_mask,
                                detach_backbone=self.detach_vla_backbone,
                                p_target_gt=p_tgt_gt,
                                p_ref_gt=p_ref_gt,
                                paired_dist_out=paired_dist_out,
                                **canon_full_kw,
                            )
                        out.action_distribution = dist_out
                    else:
                        dist_out = self.qwen_oft_head(
                            backbone_taps=vla_taps,
                            proprio=prop_src,
                            memory_mask=vla_mem_mask,
                            detach_backbone=self.detach_vla_backbone,
                            **canon_full_kw,
                        )
                        assert dist_out.actions_mean is not None and dist_out.actions_log_std is not None
                        l_vla = (dist_out.actions_mean.float().sum() + dist_out.actions_log_std.float().sum()) * 0.0
                        out.action_distribution = dist_out
            elif self.nav_action_head is not None:
                if "nav_action_gt" not in batch:
                    if self.vla_loss_weight > 0.0:
                        raise ValueError(
                            "vla_head_mode='nav_head' requires 'nav_action_gt' in batch when vla_loss_weight > 0 "
                            "(refusing silent l_vla_aux=0.0)."
                        )
                else:
                    nav_gt = batch["nav_action_gt"]
                    if nav_gt.ndim != 1 or nav_gt.shape[0] != bsz_vla:
                        raise ValueError(f"nav_head nav_action_gt shape {tuple(nav_gt.shape)} != expected {(bsz_vla,)}")
                    vla_taps = {lid: captured_taps[lid] for lid in self.vla_head_cfg.tap_layers if lid in captured_taps}
                    vla_mem_mask = vla_base_mask.repeat(1, len(vla_taps)) if vla_base_mask is not None else None
                    is_fact_nav = isinstance(self.nav_action_head, FactorizedNavActionHead)
                    pmap_cam_latest = (
                        out.geometry.pmap_cam[:, -1]
                        if (is_fact_nav and out.geometry is not None and out.geometry.pmap_cam is not None)
                        else None
                    )
                    slot_toks_nav = (
                        out.slots.slot_tokens
                        if (is_fact_nav and out.slots is not None)
                        else None
                    )
                    if has_any_vla_valid:
                        if vla_keep_mask is not None and not bool(vla_keep_mask.all().item()):
                            sel = vla_keep_mask
                            sub_taps = {k: v[sel] for k, v in vla_taps.items()}
                            pgt = batch.get("polar_subgoal_gt")
                            nav_kw: Dict[str, Any] = {}
                            if is_fact_nav:
                                nav_kw["pmap_cam_latest"] = pmap_cam_latest[sel] if pmap_cam_latest is not None else None
                                nav_kw["slot_tokens"] = slot_toks_nav[sel] if slot_toks_nav is not None else None
                            l_vla, dist_out = self.nav_action_head.compute_loss(
                                nav_action_gt=nav_gt[sel],
                                backbone_taps=sub_taps,
                                polar_subgoal_gt=pgt[sel] if pgt is not None else None,
                                memory_mask=vla_mem_mask[sel] if vla_mem_mask is not None else None,
                                detach_backbone=self.detach_vla_backbone,
                                **nav_kw,
                            )
                        else:
                            nav_kw = {}
                            if is_fact_nav:
                                nav_kw["pmap_cam_latest"] = pmap_cam_latest
                                nav_kw["slot_tokens"] = slot_toks_nav
                            l_vla, dist_out = self.nav_action_head.compute_loss(
                                nav_action_gt=nav_gt,
                                backbone_taps=vla_taps,
                                polar_subgoal_gt=batch.get("polar_subgoal_gt"),
                                memory_mask=vla_mem_mask,
                                detach_backbone=self.detach_vla_backbone,
                                **nav_kw,
                            )
                        out.action_distribution = dist_out
                    else:
                        nav_kw = {}
                        if is_fact_nav:
                            nav_kw["pmap_cam_latest"] = pmap_cam_latest
                            nav_kw["slot_tokens"] = slot_toks_nav
                        dist_out = self.nav_action_head(
                            backbone_taps=vla_taps,
                            memory_mask=vla_mem_mask,
                            detach_backbone=self.detach_vla_backbone,
                            **nav_kw,
                        )
                        assert dist_out.nav_logits is not None and dist_out.nav_polar_subgoal is not None
                        l_vla = (dist_out.nav_logits.float().sum() + dist_out.nav_polar_subgoal.float().sum()) * 0.0
                        out.action_distribution = dist_out
            elif self.flow_expert is not None:
                if "actions_gt" not in batch:
                    if self.vla_loss_weight > 0.0:
                        raise ValueError(
                            "vla_head_mode='flow_expert' requires 'actions_gt' in batch when vla_loss_weight > 0 "
                            "(refusing silent l_vla_aux=0.0)."
                        )
                else:
                    act_gt = batch["actions_gt"]
                    exp_act = (bsz_vla, self.cfg.flow_expert.chunk_size, self.cfg.flow_expert.action_dim)
                    if tuple(act_gt.shape) != exp_act:
                        raise ValueError(f"flow_expert actions_gt shape {tuple(act_gt.shape)} != expected {exp_act}")
                    prop_src = proprio if proprio is not None else batch.get("proprio")
                    if prop_src is None:
                        raise ValueError("vla_head_mode='flow_expert' requires 'proprio' in batch or args.")
                    if tuple(prop_src.shape) != (bsz_vla, self.cfg.flow_expert.proprio_dim):
                        raise ValueError(
                            f"flow_expert proprio shape {tuple(prop_src.shape)} != expected {(bsz_vla, self.cfg.flow_expert.proprio_dim)}"
                        )
                    eff_t_goal = t_goal if t_goal is not None else batch.get("t_goal")
                    vla_taps, geo_toks, flow_t_goal, flow_mem_mask = self._build_flow_expert_conditioning(
                        tap_outputs=out.tap_outputs,
                        h_vis_front=out.frontend_out.h_vis_front,
                        last_hidden=last_hidden,
                        captured_taps=captured_taps,
                        vla_base_mask=vla_base_mask,
                        vis_attn_bool=vis_attn_bool,
                        t_goal_override=eff_t_goal,
                    )
                    if has_any_vla_valid:
                        if vla_keep_mask is not None and not bool(vla_keep_mask.all().item()):
                            sel = vla_keep_mask
                            l_vla = self.flow_expert.compute_loss(
                                actions_gt=act_gt[sel],
                                proprio=prop_src[sel],
                                backbone_taps={k: v[sel] for k, v in vla_taps.items()},
                                geo_tokens=geo_toks[sel],
                                t_goal=flow_t_goal[sel],
                                memory_mask=flow_mem_mask[sel] if flow_mem_mask is not None else None,
                                detach_backbone=self.detach_vla_backbone,
                            )
                        else:
                            l_vla = self.flow_expert.compute_loss(
                                actions_gt=act_gt,
                                proprio=prop_src,
                                backbone_taps=vla_taps,
                                geo_tokens=geo_toks,
                                t_goal=flow_t_goal,
                                memory_mask=flow_mem_mask,
                                detach_backbone=self.detach_vla_backbone,
                            )
                    else:
                        l_vla = self.flow_expert.compute_loss(
                            actions_gt=act_gt,
                            proprio=prop_src,
                            backbone_taps=vla_taps,
                            geo_tokens=geo_toks,
                            t_goal=flow_t_goal,
                            memory_mask=flow_mem_mask,
                            detach_backbone=self.detach_vla_backbone,
                        ) * 0.0
        metrics["l_vla_aux"] = l_vla.detach()

        # 5. L_zhi: Direct 280x280 DualDPT-guided native metric + SI log-L1 depth loss (v1.1)
        if (
            self.zhi_loss_weight > 0.0
            and out.geometry is not None
            and out.geometry.z_hi is not None
            and batch is not None
            and "depth_gt" in batch
            and "depth_valid" in batch
        ):
            l_zhi = self._compute_zhi_loss(
                z_hi=out.geometry.z_hi,
                depth_gt=batch["depth_gt"],
                depth_valid=batch["depth_valid"],
                view_mask=view_mask,
                metric_scale_locked=batch.get("metric_scale_locked"),
                depth_gt_hi=batch.get("depth_gt_hi"),
                depth_valid_hi=batch.get("depth_valid_hi"),
            )
        else:
            l_zhi = last_hidden.new_zeros((), dtype=torch.float32)
        metrics["l_zhi"] = l_zhi.detach()

        # 6. L_qmg: Direct QwenMicroGrounder supervision loss (v1.1, FSDP2-safe zero-masked branch when inactive!)
        if self.micro_grounder is not None and out.micro_grounder_out is not None:
            mg_anchor = (
                out.micro_grounder_out.hm_logits.float().sum()
                + out.micro_grounder_out.ltrb_map.float().sum()
                + out.micro_grounder_out.coarse_mask_logits.float().sum()
                + out.micro_grounder_out.presence_logit.float().sum()
                + out.micro_grounder_out.topk_boxes_xyxy.float().sum()
                + out.micro_grounder_out.topk_mask_logits_28.float().sum()
            ) * 0.0
            if batch is not None and "qmg_valid" in batch and qmg_sup_out is not None:
                qmg_losses = compute_micro_grounder_loss(
                    qmg_sup_out,
                    is_present=batch["qmg_is_present"],
                    gt_boxes_cxcywh=batch["qmg_box_cxcywh"],
                    gt_mask_28=batch["qmg_mask_28"],
                    gt_mask_56=batch.get("qmg_mask_56"),
                    qmg_valid=batch["qmg_valid"],
                    is_micro=batch.get("qmg_is_micro"),
                )
                l_qmg = qmg_losses["loss"] + mg_anchor
                metrics["qmg_hm"] = qmg_losses["loss_hm"]
                metrics["qmg_box"] = qmg_losses["loss_box"]
                metrics["qmg_pres"] = qmg_losses["loss_pres"]
                metrics["qmg_mask28"] = qmg_losses["loss_mask28"]
            else:
                l_qmg = mg_anchor
        else:
            l_qmg = last_hidden.new_zeros((), dtype=torch.float32)
        metrics["l_qmg"] = l_qmg.detach()

        total_loss = (
            self.lm_loss_weight * l_lm
            + self.geo_loss_weight * l_geo
            + self.sf2_loss_weight * l_sf2
            + (self.vla_loss_weight * l_vla if self.use_vla_aux else 0.0)
            + (self.zhi_loss_weight * l_zhi if self.zhi_loss_weight > 0.0 else 0.0)
            + (self.qmg_loss_weight * l_qmg if self.micro_grounder is not None else 0.0)
        )
        # 7. L_aux_slot: Stage-3 AuxSlotReadout (term exists ONLY when the head is attached -> legacy parity)
        if self.aux_slot_readout is not None:
            if out.aux_slot_readout is not None:
                l_aux_slot, aux_m = compute_aux_slot_readout_loss(out.aux_slot_readout, batch)
                metrics.update(aux_m)
            else:
                l_aux_slot = sum(p.float().sum() for p in self.aux_slot_readout.parameters()) * 0.0
            metrics["l_aux_slot"] = l_aux_slot.detach()
            total_loss = total_loss + self.aux_slot_readout_weight * l_aux_slot
        metrics["total_loss"] = total_loss.detach()
        metrics["fusion_gate"] = out.frontend_out.fusion_gate_value
        return total_loss, metrics

    def build_param_groups(
        self,
        lm_lr: float = 1e-5,
        frontend_lr: float = 5e-5,
        head_lr: float = 2e-4,
        weight_decay: float = 0.01,
        slot_gate_lr_mult: float = 3.0,
    ) -> List[Dict[str, object]]:
        """Build optimizer parameter groups isolating LM, front-end, heads, and optional boosted slot gates."""
        no_wd_ids = set()
        slot_gate_ids = set()
        boost_slot_gates = bool(self.enable_relational_slots or self.slot_gate_init != 0.0)
        for p in self.frontend.no_weight_decay_parameters():
            no_wd_ids.add(id(p))
        for sca in self.slot_cross_attns.values():
            for p in sca.no_weight_decay_parameters():
                no_wd_ids.add(id(p))
                if boost_slot_gates:
                    slot_gate_ids.add(id(p))
        if self.front_depth_head is not None:
            for p in self.front_depth_head.no_weight_decay_parameters():
                no_wd_ids.add(id(p))
        for d_head in self.tap_depth_heads.values():
            for p in d_head.no_weight_decay_parameters():
                no_wd_ids.add(id(p))

        lm_ids = {id(p) for p in self.lm.parameters()}
        front_ids = {id(p) for p in self.frontend.parameters()}

        buckets: Dict[str, List[nn.Parameter]] = {
            "lm_decay": [],
            "lm_no_decay": [],
            "frontend_decay": [],
            "frontend_no_decay": [],
            "head_decay": [],
            "head_no_decay": [],
            "slot_gate_no_decay": [],
        }
        lrs = {
            "lm_decay": lm_lr,
            "lm_no_decay": lm_lr,
            "frontend_decay": frontend_lr,
            "frontend_no_decay": frontend_lr,
            "head_decay": head_lr,
            "head_no_decay": head_lr,
            "slot_gate_no_decay": head_lr * float(slot_gate_lr_mult),
        }

        for name, p in self.named_parameters():
            if not p.requires_grad:
                continue
            if id(p) in slot_gate_ids:
                buckets["slot_gate_no_decay"].append(p)
                continue
            is_no_wd = (
                (id(p) in no_wd_ids)
                or (p.ndim <= 1)
                or name.endswith(".bias")
                or ("norm" in name.lower())
                or ("gate" in name.lower())
            )
            if id(p) in lm_ids:
                prefix = "lm"
            elif id(p) in front_ids:
                prefix = "frontend"
            else:
                prefix = "head"
            key = f"{prefix}_{'no_decay' if is_no_wd else 'decay'}"
            buckets[key].append(p)

        groups: List[Dict[str, object]] = []
        for key, params in buckets.items():
            if params:
                groups.append(
                    {
                        "name": key,
                        "params": params,
                        "lr": lrs[key],
                        "base_lr": lrs[key],
                        "weight_decay": 0.0 if key.endswith("no_decay") else weight_decay,
                    }
                )
        return groups

    def parameter_counts(self) -> Dict[str, int]:
        def _cnt(m: Optional[nn.Module], trainable_only: bool = False) -> int:
            if m is None:
                return 0
            return sum(p.numel() for p in m.parameters() if (not trainable_only or p.requires_grad))

        return {
            "qwen35_total": _cnt(self.lm),
            "qwen35_trainable": _cnt(self.lm, True),
            "qwen35_visual_total": _cnt(self.lm.model.visual),
            "qwen35_text_total": _cnt(self.lm.model.language_model),
            "qwen35_lm_head_total": _cnt(self.lm.lm_head),
            "frontend_total": _cnt(self.frontend),
            "frontend_trainable": _cnt(self.frontend, True),
            "micro_grounder_total": _cnt(self.micro_grounder),
            "micro_grounder_trainable": _cnt(self.micro_grounder, True),
            "slot_cross_attn_total": _cnt(self.slot_cross_attns),
            "geo_heads_total": (
                _cnt(self.front_pose_head)
                + _cnt(self.front_depth_head)
                + _cnt(self.tap_pose_heads)
                + _cnt(self.tap_depth_heads)
                + _cnt(self.tap_cam_projs)
            ),
            "sf2_probes_total": _cnt(self.sf2_loss) + _cnt(self.front_sf2_probe),
            "vla_expert_total": _cnt(self.flow_expert) + _cnt(self.qwen_oft_head) + _cnt(self.nav_action_head),
            "scale_donor_trainable": _cnt(self.scale_donor, True),
            "total_params": _cnt(self, False),
            "total_trainable": _cnt(self, True),
        }

    @staticmethod
    def classify_parameter_subsystem(param_name: str) -> str:
        """Map a parameter name to its subsystem (`lm`, `geometry`, `slots`, `vla`, or `aux`)."""
        if param_name.startswith(("flow_expert.", "qwen_oft_head.", "nav_action_head.")):
            return "vla"
        if param_name.startswith(("frontend.geo_slots.", "slot_cross_attns.", "micro_grounder.", "aux_slot_readout.")):
            return "slots"
        if param_name.startswith(
            ("frontend.", "front_pose_head.", "front_depth_head.", "tap_pose_heads.", "tap_depth_heads.", "tap_cam_projs.")
        ):
            return "geometry"
        if param_name.startswith("lm."):
            return "lm"
        return "aux"

    @torch.no_grad()
    def snapshot_subsystem_checksums(self) -> Dict[str, Tuple[float, float]]:
        """Lightweight per-subsystem local-shard checksum `(sum, sum_sq)` for tracking actual weight updates."""
        sums: Dict[str, float] = {"lm": 0.0, "geometry": 0.0, "slots": 0.0, "vla": 0.0}
        sqs: Dict[str, float] = {"lm": 0.0, "geometry": 0.0, "slots": 0.0, "vla": 0.0}
        for name, p in self.named_parameters():
            if not p.requires_grad:
                continue
            sub = self.classify_parameter_subsystem(name)
            if sub not in sums:
                continue
            loc = p.to_local() if hasattr(p, "to_local") else p
            if loc.numel() == 0:
                continue
            lf = loc.detach().float()
            sums[sub] += float(lf.sum().item())
            sqs[sub] += float((lf * lf).sum().item())
        return {k: (sums[k], sqs[k]) for k in sums}

    @torch.no_grad()
    def record_trained_subsystems_delta(
        self,
        before: Dict[str, Tuple[float, float]],
        is_dist: bool = False,
        device: Optional[torch.device] = None,
    ) -> Dict[str, bool]:
        """Update `self.trained_subsystems` strictly for subsystems whose weights actually changed."""
        after = self.snapshot_subsystem_checksums()
        keys = ("lm", "geometry", "slots", "vla")
        moved_local = [
            1.0 if (abs(after[k][0] - before[k][0]) > 0.0 or abs(after[k][1] - before[k][1]) > 0.0) else 0.0
            for k in keys
        ]
        if is_dist and torch.distributed.is_available() and torch.distributed.is_initialized():
            dev = device if device is not None else next(self.parameters()).device
            t = torch.tensor(moved_local, dtype=torch.float32, device=dev)
            torch.distributed.all_reduce(t, op=torch.distributed.ReduceOp.MAX)
            moved_local = t.tolist()
        for k, flag in zip(keys, moved_local):
            if flag > 0.5:
                self.trained_subsystems[k] = True
        return dict(self.trained_subsystems)

    def forward_unified(
        self,
        rgb: torch.Tensor,
        input_ids: torch.Tensor,
        timestamps: Optional[torch.Tensor] = None,
        view_ids: Optional[torch.Tensor] = None,
        frame_ids: Optional[torch.Tensor] = None,
        valid: Optional[torch.Tensor] = None,
        attention_mask: Optional[torch.Tensor] = None,
        prompt_attention_mask: Optional[torch.Tensor] = None,
        labels: Optional[torch.Tensor] = None,
        K: Optional[torch.Tensor] = None,
        K_ref_hw: Optional[Tuple[int, int]] = None,
        proprio: Optional[torch.Tensor] = None,
        gripper_vel: Optional[torch.Tensor] = None,
        t_goal: Optional[torch.Tensor] = None,
        state: Optional[GeoSlotStreamState] = None,
        fk_baseline_m: Optional[torch.Tensor] = None,
        cam_height_m: Optional[torch.Tensor] = None,
        world_to_base_T: Optional[torch.Tensor] = None,
        base_transform_valid: Optional[torch.Tensor] = None,
        streaming_causal: bool = False,
        return_logits: bool = True,
        rgb_space: Literal["auto", "unit", "qwen_norm", "pre_normalized"] = "auto",
        allow_full_prompt_slots: bool = False,
        da3_size_hw: Optional[Tuple[int, int]] = None,
        kv_cache: Optional[ArmCKVCache] = None,
        prev_entity_state: Optional[StructuredEntityState] = None,
        attention_mode: Optional[ArmCAttentionMode] = None,
        action_exit_layer: Optional[int] = None,
        slot_intervention_mode: str = "none",
        slot_intervention_seed: int = 0,
    ) -> Stage2ForwardOutput:
        """Single-checkpoint unified SpatialV2 contract (ZERO external tool calls!).

        `(RGB, timestamps, view_ids, valid, text, K?, proprio?, state?)`
          -> `Stage2ForwardOutput(logits, geometry, slots, action_distribution, next_state)`

        Honest preprocessing contract (P1.6):
          - Applies separate Qwen (`mean=0.5, std=0.5`) and DA3 (`IMAGENET_MEAN/STD`) normalizations
            when `rgb` is uint8 `[0,255]`, unit float `[0,1]` (`rgb_space="unit"`), or Qwen-normalized
            (`rgb_space="qwen_norm"`). `rgb_space="auto"` auto-detects uint8 / `[0,1]` vs Qwen-norm.
          - Validates and wires `view_ids` into `stream_ids` on `ViewSetBatch`.
          - Resizes cleanly while preserving exact normalized intrinsics relative to `K_ref_hw`.
        """
        bsz, n_views, c, h, w = rgb.shape
        if view_ids is not None:
            v_t = torch.as_tensor(view_ids, device=rgb.device, dtype=torch.long)
            if v_t.ndim == 1:
                if v_t.shape[0] != n_views:
                    raise ValueError(f"view_ids length {v_t.shape[0]} != num_views {n_views}")
                v_t = v_t.unsqueeze(0).expand(bsz, -1)
            elif tuple(v_t.shape) != (bsz, n_views):
                raise ValueError(f"view_ids shape {tuple(v_t.shape)} != {(bsz, n_views)}")
            stream_ids_t: Optional[torch.Tensor] = v_t
        else:
            stream_ids_t = None

        # Separate Qwen vs DA3 image normalization (P1.6)
        qwen_mean = torch.tensor((0.5, 0.5, 0.5), device=rgb.device, dtype=torch.float32).view(1, 1, 3, 1, 1)
        qwen_std = torch.tensor((0.5, 0.5, 0.5), device=rgb.device, dtype=torch.float32).view(1, 1, 3, 1, 1)
        img_mean = torch.tensor((0.485, 0.456, 0.406), device=rgb.device, dtype=torch.float32).view(1, 1, 3, 1, 1)
        img_std = torch.tensor((0.229, 0.224, 0.225), device=rgb.device, dtype=torch.float32).view(1, 1, 3, 1, 1)

        out_dtype = self.lm.model.visual.patch_embed.proj.weight.dtype if hasattr(self.lm.model.visual, "patch_embed") else (
            torch.float32 if rgb.dtype == torch.uint8 else rgb.dtype
        )

        # P1.5: Compute `rgb_space="auto"` extrema STRICTLY over valid views and zero invalid pixels before scaling!
        val_b = valid.to(device=rgb.device).bool() if valid is not None else None
        if val_b is not None and bool(val_b.any().item()):
            rgb_stats_src = rgb[val_b].detach()
            rgb_clean = torch.where(val_b[:, :, None, None, None], rgb, torch.zeros_like(rgb))
        elif val_b is not None:
            rgb_stats_src = rgb.detach()
            rgb_clean = torch.zeros_like(rgb)
        else:
            rgb_stats_src = rgb.detach()
            rgb_clean = rgb

        rgb_min_val = float(rgb_stats_src.min().item()) if rgb_space == "auto" else 0.0
        rgb_max_val = float(rgb_stats_src.max().item()) if rgb_space == "auto" else 0.0

        if rgb.dtype == torch.uint8 or rgb_space in ("uint8", "uint8_255", "pixel_255") or (
            rgb_space == "auto"
            and rgb_min_val >= 0.0
            and rgb_max_val > 1.5
            and rgb_max_val <= 255.0
        ):
            rgb_unit = rgb_clean.float() / 255.0
            rgb_q_src = ((rgb_unit - qwen_mean) / qwen_std).to(out_dtype)
            rgb_d_src = ((rgb_unit - img_mean) / img_std).to(out_dtype)
        elif rgb_space in ("unit", "unit_01") or (
            rgb_space == "auto" and rgb_min_val >= 0.0 and rgb_max_val <= 1.0
        ):
            rgb_unit = rgb_clean.float()
            rgb_q_src = ((rgb_unit - qwen_mean) / qwen_std).to(out_dtype)
            rgb_d_src = ((rgb_unit - img_mean) / img_std).to(out_dtype)
        elif rgb_space == "qwen_norm":
            rgb_q_src = rgb_clean.to(out_dtype)
            rgb_unit = (rgb_clean.float() * qwen_std + qwen_mean).clamp(0.0, 1.0)
            rgb_d_src = ((rgb_unit - img_mean) / img_std).to(out_dtype)
        else:
            # `pre_normalized` or synthetic Gaussian inputs in auto mode: apply exact affine Qwen->ImageNet map for DA3
            rgb_q_src = rgb_clean.to(out_dtype)
            rgb_d_src = ((rgb_clean.float() * qwen_std + qwen_mean - img_mean) / img_std).to(out_dtype)

        # Auto-align rgb to Qwen (patch 16, merge 2 -> mult 32) and DA3 (patch 14, merge 2 -> mult 28) grids
        if h % 32 == 0 and w % 32 == 0:
            rgb_qwen = rgb_q_src
            grid_h, grid_w = h // 16, w // 16
        else:
            grid_h = max(2, int(round(h / 32.0)) * 2)
            grid_w = max(2, int(round(w / 32.0)) * 2)
            rgb_qwen = F.interpolate(
                rgb_q_src.reshape(bsz * n_views, c, h, w).float(),
                size=(grid_h * 16, grid_w * 16),
                mode="bilinear",
                align_corners=False,
                antialias=True,
            ).reshape(bsz, n_views, c, grid_h * 16, grid_w * 16).to(out_dtype)

        if da3_size_hw is not None:
            da3_h, da3_w = int(da3_size_hw[0]), int(da3_size_hw[1])
        else:
            da3_h, da3_w = grid_h * 14, grid_w * 14
        if h == da3_h and w == da3_w:
            rgb_da3 = rgb_d_src
        else:
            rgb_da3 = F.interpolate(
                rgb_d_src.reshape(bsz * n_views, c, h, w).float(),
                size=(da3_h, da3_w),
                mode="bilinear",
                align_corners=False,
                antialias=True,
            ).reshape(bsz, n_views, c, da3_h, da3_w).to(out_dtype)

        # When image was resized from (h, w) to (da3_h, da3_w), scale K proportionally if K was defined at (h, w)
        eff_K = K
        eff_K_ref_hw = K_ref_hw if K_ref_hw is not None else (h, w)
        if eff_K is not None and eff_K_ref_hw == (h, w) and (h != da3_h or w != da3_w):
            eff_K = eff_K.float().clone()
            eff_K[..., 0, 0] = eff_K[..., 0, 0] * (float(da3_w) / float(w))
            eff_K[..., 0, 2] = eff_K[..., 0, 2] * (float(da3_w) / float(w))
            eff_K[..., 1, 1] = eff_K[..., 1, 1] * (float(da3_h) / float(h))
            eff_K[..., 1, 2] = eff_K[..., 1, 2] * (float(da3_h) / float(h))
            eff_K_ref_hw = (da3_h, da3_w)

        # P0 #1: Fail-closed gold-leak boundary on `forward_unified`.
        # Require explicit `prompt_attention_mask` or `labels` when `allow_full_prompt_slots=False` (default);
        # when `labels` is supplied, derive the strict pre-assistant mask here so `forward_unified` stays
        # inference-typed (`Stage2ForwardOutput`) while blocking all gold tokens from L0/L8/QMG/slots.
        eff_prompt_mask = prompt_attention_mask
        if labels is not None:
            eff_prompt_mask = self._resolve_prompt_only_mask(
                input_ids=input_ids,
                attention_mask=attention_mask,
                labels=labels,
                prompt_attention_mask=prompt_attention_mask,
                is_training=False,
                allow_full_prompt_slots=allow_full_prompt_slots,
            )

        out = self.forward(
            rgb_qwen=rgb_qwen,
            rgb_da3=rgb_da3,
            input_ids=input_ids,
            attention_mask=attention_mask,
            prompt_attention_mask=eff_prompt_mask,
            timestamps=timestamps,
            stream_ids=stream_ids_t,
            view_mask=valid,
            frame_ids=frame_ids,
            K_supplied=eff_K,
            K_ref_hw=eff_K_ref_hw,
            fk_baseline_m=fk_baseline_m,
            cam_height_m=cam_height_m,
            world_to_base_T=world_to_base_T,
            base_transform_valid=base_transform_valid,
            proprio=proprio,
            gripper_vel=gripper_vel,
            t_goal=t_goal,
            prev_state=state,
            streaming_causal=streaming_causal,
            return_logits=return_logits,
            return_action_distribution=(self.vla_head_mode != "none"),
            allow_full_prompt_slots=allow_full_prompt_slots,
            kv_cache=kv_cache,
            prev_entity_state=prev_entity_state,
            attention_mode=attention_mode,
            action_exit_layer=action_exit_layer,
            slot_intervention_mode=slot_intervention_mode,
            slot_intervention_seed=slot_intervention_seed,
        )
        assert isinstance(out, Stage2ForwardOutput)
        return out

    # ------------------------------------------------------------------
    # Stage-3 zero-tool KV-cached generation
    # ------------------------------------------------------------------

    def new_lm_cache(self) -> Any:
        """Fresh hybrid KV + GatedDeltaNet state cache for the Qwen3.5 text stack.

        transformers 5.3 ships `Qwen3_5DynamicCache` (conv/recurrent lists + KV lists, `has_previous_state`
        property, `cache_position`-driven decode); transformers >= 5.12 folds the same state into
        `DynamicCache(config=...)` (`has_previous_state(layer_idx)`). Both expose the layer API the decoder uses.
        """
        lm_text = self.lm.model.language_model
        import transformers.models.qwen3_5.modeling_qwen3_5 as _qwen35_modeling

        legacy_cls = getattr(_qwen35_modeling, "Qwen3_5DynamicCache", None)
        if legacy_cls is not None:
            return legacy_cls(config=lm_text.config)
        from transformers.cache_utils import DynamicCache

        return DynamicCache(config=lm_text.config)

    def lm_decode_step(
        self,
        token_ids: torch.Tensor,
        cache: Any,
        cache_pos: int,
        attention_mask_2d: Optional[torch.Tensor],
        slot_tokens: Optional[torch.Tensor],
        mrope_time_offset: Optional[torch.Tensor] = None,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """One cached autoregressive step: `token_ids [B, 1]` at absolute position `cache_pos` -> `(logits, h)`.

        Mirrors the prefill decoder loop exactly (flat text position ids, MRoPE temporal offset for
        frame-anchored prompts, slot cross-attention at the same layers with the same injected tokens).
        Slots are prompt-only and fixed after prefill, so generated tokens never feed back into them.
        """
        lm_text = self.lm.model.language_model
        bsz = int(token_ids.shape[0])
        emb = lm_text.embed_tokens(token_ids)
        device = emb.device
        pos = torch.full((1,), int(cache_pos), device=device, dtype=torch.long)
        text_pos = pos.view(1, 1).expand(bsz, 1)
        mrope = text_pos.unsqueeze(0).expand(3, bsz, 1).clone()
        if mrope_time_offset is not None:
            mrope[0] = mrope[0] + mrope_time_offset.to(device=device, dtype=torch.long).view(bsz, 1)
        causal_mask = _create_causal_mask_compat(
            config=lm_text.config,
            inputs_embeds=emb,
            attention_mask=attention_mask_2d,
            cache_position=pos,
            position_ids=text_pos,
            past_key_values=cache,
        )
        slot_layer_ids = (
            set(self.slot_inject_layers) if (self.use_geo_slots and len(self.slot_cross_attns) > 0) else set()
        )
        hidden = emb
        position_embeddings = lm_text.rotary_emb(hidden, mrope)
        for i, decoder_layer in enumerate(lm_text.layers):
            is_linear = lm_text.config.layer_types[i] == "linear_attention"
            dl_cls = type(decoder_layer)
            dl_takes_cache_pos = _DECODER_LAYER_TAKES_CACHE_POS.get(dl_cls)
            if dl_takes_cache_pos is None:
                dl_takes_cache_pos = "cache_position" in inspect.signature(decoder_layer.forward).parameters
                _DECODER_LAYER_TAKES_CACHE_POS[dl_cls] = dl_takes_cache_pos
            dl_kwargs: Dict[str, Any] = {
                "position_embeddings": position_embeddings,
                "attention_mask": None if is_linear else causal_mask,
                "position_ids": text_pos,
                "past_key_values": cache,
                "use_cache": True,
            }
            if dl_takes_cache_pos:
                dl_kwargs["cache_position"] = pos
            hidden = decoder_layer(hidden, **dl_kwargs)
            lid = i + 1
            if lid in slot_layer_ids and slot_tokens is not None:
                hidden = self.slot_cross_attns[str(lid)](hidden, slot_tokens=slot_tokens)
        hidden = lm_text.norm(hidden)
        return self.lm.lm_head(hidden), hidden

    @torch.no_grad()
    def generate_zero_tool(
        self,
        rgb_da3: torch.Tensor,
        rgb_qwen: torch.Tensor,
        input_ids: torch.Tensor,
        attention_mask: Optional[torch.Tensor] = None,
        *,
        max_new_tokens: int = 64,
        temperature: float = 0.0,
        slot_intervention_mode: str = "none",
        slot_intervention_seed: int = 0,
        frame_indices: Optional[torch.Tensor] = None,
        timestamps: Optional[torch.Tensor] = None,
        view_mask: Optional[torch.Tensor] = None,
        stream_ids: Optional[torch.Tensor] = None,
        prompt_attention_mask: Optional[torch.Tensor] = None,
        K_supplied: Optional[torch.Tensor] = None,
        K_ref_hw: Optional[Tuple[int, int]] = None,
        eos_token_id: Optional[int | Sequence[int]] = None,
        pad_token_id: Optional[int] = None,
        tokenizer: Optional[Any] = None,
        sample_seed: int = 0,
        return_step_logits: bool = False,
        slot_shuffle_seed: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Zero-tool QA generation: one visual + Arm C + L8 QMG + SE(3)/relational slot prefill, then
        greedy (or temperature) KV-cached decoding that reuses `past_key_values` and explicit `cache_position`.

        `input_ids` must hold the prompt only (zero gold tokens); slots read it via
        `allow_full_prompt_slots=True` (or `prompt_attention_mask` when given). Runs in `eval()` so
        WholeVisMask is exactly off, then restores the caller's train/eval mode.
        Returns `generated_ids [B, T]` (pad after EOS), `texts`, `prefill_ms`, `decode_ms`, `z_final`,
        `finished`, `slots`, and (optionally) `step_logits` (fp32 next-token logits per step).
        `texts` holds the `<answer>...</answer>` payload when present (else the full decode); `raw_texts`
        holds the full decode. `slot_shuffle_seed` aliases `slot_intervention_seed` (eval-lane contract).
        """
        if slot_shuffle_seed is not None:
            slot_intervention_seed = int(slot_shuffle_seed)
        if slot_intervention_mode not in SLOT_INTERVENTION_MODES:
            raise ValueError(
                f"Unsupported slot_intervention_mode={slot_intervention_mode!r}; expected {SLOT_INTERVENTION_MODES}"
            )
        if int(max_new_tokens) < 1:
            raise ValueError(f"max_new_tokens must be >= 1, got {max_new_tokens}")
        was_training = self.training
        self.eval()
        try:
            device = input_ids.device
            bsz, n_views = int(rgb_qwen.shape[0]), int(rgb_qwen.shape[1])

            def _sync() -> None:
                if device.type == "cuda":
                    torch.cuda.synchronize(device)

            if eos_token_id is None and tokenizer is not None:
                eos_token_id = getattr(tokenizer, "eos_token_id", None)
            eos_ids = (
                []
                if eos_token_id is None
                else ([int(eos_token_id)] if isinstance(eos_token_id, int) else [int(x) for x in eos_token_id])
            )
            if pad_token_id is None:
                tok_pad = getattr(tokenizer, "pad_token_id", None) if tokenizer is not None else None
                pad_token_id = int(tok_pad) if tok_pad is not None else (eos_ids[0] if eos_ids else 0)
            eos_t = torch.tensor(eos_ids, device=device, dtype=torch.long) if eos_ids else None
            gen = torch.Generator(device=device).manual_seed(int(sample_seed)) if float(temperature) > 0.0 else None

            def _select(logits_2d: torch.Tensor) -> torch.Tensor:
                if float(temperature) <= 0.0:
                    return logits_2d.argmax(dim=-1)
                probs = torch.softmax(logits_2d.float() / float(temperature), dim=-1)
                return torch.multinomial(probs, num_samples=1, generator=gen).squeeze(-1)

            cache = self.new_lm_cache()
            _sync()
            t_pre0 = time.perf_counter()
            out = self.forward(
                rgb_qwen=rgb_qwen,
                rgb_da3=rgb_da3,
                input_ids=input_ids,
                attention_mask=attention_mask,
                prompt_attention_mask=prompt_attention_mask,
                timestamps=timestamps,
                stream_ids=stream_ids,
                view_mask=view_mask,
                frame_ids=frame_indices,
                K_supplied=K_supplied,
                K_ref_hw=K_ref_hw,
                return_logits=True,
                allow_full_prompt_slots=True,
                run_aux_tap_heads=False,
                slot_intervention_mode=slot_intervention_mode,
                slot_intervention_seed=slot_intervention_seed,
                lm_past_key_values=cache,
                logits_to_keep=1,
            )
            assert isinstance(out, Stage2ForwardOutput) and out.logits is not None
            logits_last = out.logits[:, -1, :].float()
            next_tok = _select(logits_last)
            _sync()
            prefill_ms = (time.perf_counter() - t_pre0) * 1000.0

            l_vis = int(out.vis_base.shape[1] * out.vis_base.shape[2])
            seq_prefill = l_vis + int(input_ids.shape[1])
            vm_bool = (
                view_mask.to(device=device).bool()
                if view_mask is not None
                else torch.ones((bsz, n_views), dtype=torch.bool, device=device)
            )
            attn_2d: Optional[torch.Tensor] = None
            if attention_mask is not None or not bool(vm_bool.all().item()):
                vis_attn = vm_bool.unsqueeze(-1).expand(bsz, n_views, l_vis // n_views).reshape(bsz, l_vis).long()
                txt_attn = (
                    attention_mask.to(device=device, dtype=torch.long)
                    if attention_mask is not None
                    else torch.ones((bsz, int(input_ids.shape[1])), dtype=torch.long, device=device)
                )
                attn_2d = torch.cat([vis_attn, txt_attn], dim=1)
            mrope_off: Optional[torch.Tensor] = None
            if frame_indices is not None:
                f_ids = torch.as_tensor(frame_indices, device=device, dtype=torch.long)
                if f_ids.ndim == 1:
                    f_ids = f_ids.unsqueeze(0).expand(bsz, -1)
                if tuple(f_ids.shape) == (bsz, n_views):
                    mrope_off = f_ids.clamp_min(0).max(dim=1).values

            step_logits: Optional[List[torch.Tensor]] = [logits_last] if return_step_logits else None
            finished = torch.zeros((bsz,), dtype=torch.bool, device=device)
            gen_cols: List[torch.Tensor] = []
            _sync()
            t_dec0 = time.perf_counter()
            for t in range(int(max_new_tokens)):
                tok = torch.where(finished, torch.full_like(next_tok, int(pad_token_id)), next_tok)
                gen_cols.append(tok)
                if eos_t is not None:
                    finished = finished | torch.isin(tok, eos_t)
                if t == int(max_new_tokens) - 1 or bool(finished.all().item()):
                    break
                if attn_2d is not None:
                    attn_2d = torch.cat([attn_2d, torch.ones((bsz, 1), dtype=attn_2d.dtype, device=device)], dim=1)
                logits_step, _ = self.lm_decode_step(
                    tok.view(bsz, 1),
                    cache,
                    cache_pos=seq_prefill + t,
                    attention_mask_2d=attn_2d,
                    slot_tokens=out.injected_slot_tokens,
                    mrope_time_offset=mrope_off,
                )
                logits_last = logits_step[:, -1, :].float()
                if step_logits is not None:
                    step_logits.append(logits_last)
                next_tok = _select(logits_last)
            _sync()
            decode_ms = (time.perf_counter() - t_dec0) * 1000.0

            generated_ids = torch.stack(gen_cols, dim=1)
            texts: Optional[List[str]] = None
            raw_texts: Optional[List[str]] = None
            if tokenizer is not None and hasattr(tokenizer, "decode"):
                texts, raw_texts = [], []
                for row in generated_ids.tolist():
                    cut = next((j for j, x in enumerate(row) if x in eos_ids), len(row))
                    raw = str(tokenizer.decode(row[:cut], skip_special_tokens=True))
                    m_ans = re.search(r"<answer>(.*?)(?:</answer>|$)", raw, flags=re.DOTALL)
                    raw_texts.append(raw)
                    texts.append(m_ans.group(1).strip() if m_ans is not None else raw.strip())
            return {
                "generated_ids": generated_ids,
                "texts": texts,
                "raw_texts": raw_texts,
                "tool_calls": 0,
                "prefill_ms": float(prefill_ms),
                "decode_ms": float(decode_ms),
                "z_final": out.geometry.z_final if out.geometry is not None else None,
                "finished": finished,
                "slots": out.slots,
                "slot_intervention_mode": slot_intervention_mode,
                "prompt_len": int(input_ids.shape[1]),
                "prefill_seq_len": int(seq_prefill),
                "step_logits": step_logits,
            }
        finally:
            if was_training:
                self.train()

    def export_config_dict(self) -> Dict[str, Any]:
        """Serialize complete self-contained architecture config (zero Trinity YAML/path dependencies, P0.8)."""
        da3_arch_cfg: Optional[Dict[str, Any]] = None
        if isinstance(self.frontend, ArmCNativeFrontend) and hasattr(self.frontend.trunk, "arch_config"):
            da3_arch_cfg = dict(getattr(self.frontend.trunk, "arch_config"))
        elif self.frontend_type == "arm_c_native" and not self.tiny:
            da3_arch_cfg = dict(DEFAULT_DA3_ARCH_CONFIG)

        qwen_cfg_dict = dict(self.lm.config.to_dict())
        qwen_cfg_dict["_name_or_path"] = ""
        for sub_k in ("text_config", "vision_config"):
            if isinstance(qwen_cfg_dict.get(sub_k), dict):
                qwen_cfg_dict[sub_k] = dict(qwen_cfg_dict[sub_k])
                qwen_cfg_dict[sub_k]["_name_or_path"] = ""

        return {
            "schema_version": "spatial_v2_unified_bundle_v2",
            "frontend": self.frontend_type,
            "tiny": bool(self.tiny),
            "teacher_dim": int(self.teacher_dim),
            "tap_layers": [int(x) for x in self.tap_layers],
            "slot_inject_layers": [int(x) for x in self.slot_inject_layers],
            "freeze_scale_donor": bool(self.freeze_scale_donor),
            "freeze_qwen_vision": bool(self.freeze_qwen_vision),
            "lora_rank": int(self.lora_rank),
            "lora_alpha": float(self.lora_alpha),
            "lora_start_block": int(self.lora_start_block),
            "unfreeze_last_k": int(self.unfreeze_last_k),
            "arm_c_trunk_mode": str(self.arm_c_trunk_mode),
            "rope_max_coord": int(self.rope_max_coord),
            "use_geo_slots": bool(self.use_geo_slots),
            "depth_fov_norm": bool(self.depth_fov_norm),
            "use_scale_anchor": bool(self.use_scale_anchor),
            "use_4d_flow": bool(self.use_4d_flow),
            "use_vla_aux": bool(self.use_vla_aux),
            "vla_head_mode": str(self.vla_head_mode),
            "vla_chunk_size": int(self.vla_head_cfg.chunk_size),
            "vla_action_dim": int(self.vla_head_cfg.action_dim),
            "vla_proprio_dim": int(self.vla_head_cfg.proprio_dim),
            "detach_vla_backbone": bool(self.detach_vla_backbone),
            "qwen_config": qwen_cfg_dict,
            "da3_arch_config": da3_arch_cfg,
            "native_depth_cfg": asdict(self.native_depth_cfg),
            "geo_slots_cfg": asdict(self.geo_slots_cfg),
            "vla_head_cfg": asdict(self.vla_head_cfg),
            "slots_implementation": str(self.slots_implementation),
            "micro_grounder_cfg": asdict(self.micro_grounder_cfg),
            "vision_lora_cfg": asdict(self.vision_lora_cfg),
            "arm_c_v1_cfg": asdict(self.arm_c_v1_cfg),
            "fast_deltanet_cfg": asdict(self.fast_deltanet_cfg),
            "nav_v1_cfg": asdict(self.nav_v1_cfg),
            "serving_cfg": asdict(self.serving_cfg),
            "enable_relational_slots": bool(self.enable_relational_slots),
            "relational_topk_slots": int(self.relational_topk_slots),
            "relational_tau_max": float(self.relational_tau_max),
            "slot_gate_init": float(self.slot_gate_init),
            "whole_vis_mask_prob": float(self.whole_vis_mask_prob),
            "use_aux_slot_readout": bool(self.aux_slot_readout is not None),
            "aux_slot_readout_weight": float(self.aux_slot_readout_weight),
            "aux_slot_readout_hidden": int(self.aux_slot_readout_hidden),
            "qmg_loss_weight": float(self.qmg_loss_weight),
            "zhi_loss_weight": float(self.zhi_loss_weight),
            "optimizer_steps": int(getattr(self, "optimizer_steps", 0)),
            "trained_subsystems": dict(
                getattr(
                    self,
                    "trained_subsystems",
                    {"lm": False, "geometry": False, "slots": False, "vla": False},
                )
            ),
            "scale_donor_loaded": bool(getattr(self.scale_donor, "loaded", False)),
            "requires_teacher_files": False,
        }

    def save_unified_bundle(
        self,
        bundle_dir: str | Path,
        tokenizer: Optional[object] = None,
        extra_metadata: Optional[Dict[str, Any]] = None,
    ) -> Path:
        """Export a 100% self-contained single-checkpoint bundle (safetensors + full config + FP32 manifest, P0.8)."""
        out_dir = Path(bundle_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        # Materialize full CPU tensors cleanly even when wrapped in FSDP2 (DTensor)
        raw_sd = self.state_dict()
        cpu_sd: Dict[str, torch.Tensor] = {}
        seen_ptrs: set[Tuple[int, Tuple[int, ...], torch.dtype]] = set()
        for k, v in raw_sd.items():
            t = v.full_tensor() if hasattr(v, "full_tensor") else v
            t_cpu = t.detach().cpu().contiguous()
            # Clone aliased/tied storages (e.g., tied lm_head.weight) so safetensors save succeeds cleanly
            ptr_key = (int(t_cpu.untyped_storage().data_ptr()), tuple(t_cpu.shape), t_cpu.dtype)
            if ptr_key in seen_ptrs:
                t_cpu = t_cpu.clone()
            else:
                seen_ptrs.add(ptr_key)
            cpu_sd[k] = t_cpu

        weights_path = out_dir / "model.safetensors"
        safetensors_save_file(cpu_sd, str(weights_path))

        cfg_dict = self.export_config_dict()
        if extra_metadata:
            cfg_dict["extra_metadata"] = extra_metadata
        (out_dir / "bundle_config.json").write_text(json.dumps(cfg_dict, indent=2), encoding="utf-8")

        fp32_manifest = collect_all_fp32_protected_manifest(self)
        (out_dir / "fp32_manifest.json").write_text(json.dumps(fp32_manifest, indent=2), encoding="utf-8")

        if tokenizer is not None and hasattr(tokenizer, "save_pretrained"):
            tokenizer.save_pretrained(str(out_dir))

        return out_dir

    @classmethod
    def load_unified_bundle(
        cls,
        bundle_dir: str | Path,
        device: str | torch.device = "cpu",
        param_dtype: Optional[torch.dtype] = None,
        gradient_checkpointing: bool = False,
        strict: bool = True,
    ) -> "SpatialV2Stage2Model":
        """Cold-load a unified bundle 100% offline with ZERO Trinity/external checkpoint or YAML paths (P0.8)."""
        in_dir = Path(bundle_dir)
        cfg_path = in_dir / "bundle_config.json"
        weights_path = in_dir / "model.safetensors"
        if not cfg_path.is_file():
            raise FileNotFoundError(f"Missing bundle_config.json in {in_dir}")
        if not weights_path.is_file():
            raise FileNotFoundError(f"Missing model.safetensors in {in_dir}")

        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        qwen_cfg = Qwen3_5Config.from_dict(cfg["qwen_config"])

        mg_cfg = MicroGrounderConfig(**cfg["micro_grounder_cfg"]) if isinstance(cfg.get("micro_grounder_cfg"), dict) else None
        vl_cfg = VisionLoRAConfig(**cfg["vision_lora_cfg"]) if isinstance(cfg.get("vision_lora_cfg"), dict) else None
        ac_cfg = ArmCV1Config(**cfg["arm_c_v1_cfg"]) if isinstance(cfg.get("arm_c_v1_cfg"), dict) else None
        fd_cfg = FastDeltaNetConfig(**cfg["fast_deltanet_cfg"]) if isinstance(cfg.get("fast_deltanet_cfg"), dict) else None
        nv_cfg = NavV1Config(**cfg["nav_v1_cfg"]) if isinstance(cfg.get("nav_v1_cfg"), dict) else None
        sv_cfg = ServingConfig(**cfg["serving_cfg"]) if isinstance(cfg.get("serving_cfg"), dict) else None
        slots_impl = cfg.get(
            "slots_implementation",
            cfg.get("geo_slots_cfg", {}).get("implementation", "legacy")
            if isinstance(cfg.get("geo_slots_cfg"), dict)
            else "legacy",
        )

        vla_cfg_d = cfg.get("vla_head_cfg", {}) if isinstance(cfg.get("vla_head_cfg"), dict) else {}
        gs_cfg_d = cfg.get("geo_slots_cfg", {}) if isinstance(cfg.get("geo_slots_cfg"), dict) else {}
        model = cls(
            frontend=cfg["frontend"],
            init_ckpt=None,
            qwen_visual_ckpt=None,
            da3_ckpt=None,
            da3_arch_config=cfg.get("da3_arch_config"),
            qwen_config=qwen_cfg,
            stage1a_ckpt=None,
            arm_c_ckpt=None,
            teacher_dim=int(cfg.get("teacher_dim", 3072)),
            tap_layers=tuple(int(x) for x in cfg.get("tap_layers", (16, 24))),
            slot_inject_layers=tuple(int(x) for x in cfg.get("slot_inject_layers", (16, 24))),
            freeze_scale_donor=bool(cfg.get("freeze_scale_donor", True)),
            scale_donor_enabled=bool(cfg.get("scale_donor_loaded", False)),
            freeze_qwen_vision=bool(cfg.get("freeze_qwen_vision", False)),
            lora_rank=int(cfg.get("lora_rank", 16)),
            lora_alpha=float(cfg.get("lora_alpha", 32.0)),
            lora_start_block=int(cfg.get("lora_start_block", 24)),
            unfreeze_last_k=int(cfg.get("unfreeze_last_k", 4)),
            arm_c_trunk_mode=cfg.get("arm_c_trunk_mode", "last4"),
            rope_max_coord=int(cfg.get("rope_max_coord", 27)),
            use_geo_slots=bool(cfg.get("use_geo_slots", True)),
            depth_fov_norm=bool(cfg.get("depth_fov_norm", True)),
            use_scale_anchor=bool(cfg.get("use_scale_anchor", True)),
            use_4d_flow=bool(cfg.get("use_4d_flow", True)),
            use_vla_aux=bool(cfg.get("use_vla_aux", False)),
            vla_head_mode=cfg.get("vla_head_mode", "none"),
            vla_chunk_size=cfg.get("vla_chunk_size"),
            vla_action_dim=cfg.get("vla_action_dim"),
            vla_proprio_dim=cfg.get("vla_proprio_dim"),
            detach_vla_backbone=bool(cfg.get("detach_vla_backbone", False)),
            allow_compact_fallback=True,
            skip_pretrained_load=True,
            gradient_checkpointing=gradient_checkpointing,
            tiny=bool(cfg.get("tiny", False)),
            param_dtype=param_dtype,
            micro_grounder_cfg=mg_cfg,
            vision_lora_cfg=vl_cfg,
            slots_implementation=slots_impl,
            arm_c_v1_cfg=ac_cfg,
            fast_deltanet_cfg=fd_cfg,
            nav_v1_cfg=nv_cfg,
            serving_cfg=sv_cfg,
            canonical_contact_conditioning=bool(vla_cfg_d.get("canonical_contact_conditioning", False)),
            canonical_pair_consistency_weight=float(vla_cfg_d.get("canonical_pair_consistency_weight", 0.35)),
            canonical_contact_aux_weight=float(vla_cfg_d.get("canonical_contact_aux_weight", 0.50)),
            enable_relational_slots=bool(cfg.get("enable_relational_slots", gs_cfg_d.get("enable_relational_slots", False))),
            relational_topk_slots=int(cfg.get("relational_topk_slots", gs_cfg_d.get("relational_topk_slots", 4))),
            relational_tau_max=float(cfg.get("relational_tau_max", gs_cfg_d.get("relational_tau_max", 64.0))),
            slot_gate_init=float(cfg.get("slot_gate_init", gs_cfg_d.get("slot_gate_init", 0.0))),
            whole_vis_mask_prob=float(cfg.get("whole_vis_mask_prob", gs_cfg_d.get("whole_vis_mask_prob", 0.0))),
            qmg_loss_weight=float(cfg.get("qmg_loss_weight", 0.5)),
            zhi_loss_weight=float(cfg.get("zhi_loss_weight", 0.0)),
            use_aux_slot_readout=bool(cfg.get("use_aux_slot_readout", False)),
            aux_slot_readout_weight=float(cfg.get("aux_slot_readout_weight", 0.2)),
            aux_slot_readout_hidden=cfg.get("aux_slot_readout_hidden"),
        )

        # Promote protected params to fp32 BEFORE load_state_dict so fp32 checkpoint values NEVER truncate!
        model.enforce_gated_deltanet_fp32()
        sd = safetensors_load_file(str(weights_path), device="cpu")
        model.load_state_dict(sd, strict=strict)
        model.optimizer_steps = int(cfg.get("optimizer_steps", 0))
        if isinstance(cfg.get("trained_subsystems"), dict):
            model.trained_subsystems = {k: bool(v) for k, v in cfg["trained_subsystems"].items()}
        if param_dtype is not None:
            model.to(device=device, dtype=param_dtype)
        else:
            model.to(device=device)
        if model.scale_donor.log_gamma_donor is not None:
            model.scale_donor.log_gamma_donor.data = model.scale_donor.log_gamma_donor.data.float()
        model.enforce_gated_deltanet_fp32()
        return model

    @classmethod
    def from_unified_config(cls, cfg: SpatialV2UnifiedConfig, **overrides: object) -> "SpatialV2Stage2Model":
        """Instantiate SpatialV2 directly from a modular 1-flag `SpatialV2UnifiedConfig`."""
        kwargs: Dict[str, object] = dict(
            frontend=cfg.frontend,
            tap_layers=cfg.tap_layers,
            slot_inject_layers=cfg.geo_slots.slot_inject_layers,
            arm_c_trunk_mode=cfg.trunk_mode,
            rope_max_coord=cfg.native_depth.rope_max_coord,
            lora_rank=cfg.lora_rank,
            lora_alpha=cfg.lora_alpha,
            unfreeze_last_k=cfg.unfreeze_last_k,
            use_geo_slots=cfg.use_geo_slots,
            depth_fov_norm=cfg.depth_fov_norm,
            use_scale_anchor=cfg.native_depth.use_scale_anchor,
            use_4d_flow=cfg.native_depth.use_4d_flow,
            vla_head_mode=cfg.vla_head_mode,
            vla_chunk_size=cfg.vla_head.chunk_size,
            vla_action_dim=cfg.vla_head.action_dim,
            vla_proprio_dim=cfg.vla_head.proprio_dim,
            detach_vla_backbone=cfg.vla_head.detach_backbone,
            allow_compact_fallback=cfg.allow_compact_fallback,
            tiny=cfg.tiny,
            micro_grounder_cfg=cfg.micro_grounder,
            vision_lora_cfg=cfg.vision_lora,
            slots_implementation=cfg.geo_slots.implementation,
            arm_c_v1_cfg=cfg.arm_c,
            fast_deltanet_cfg=cfg.fast_deltanet,
            nav_v1_cfg=cfg.nav,
            serving_cfg=cfg.serving,
            canonical_contact_conditioning=cfg.vla_head.canonical_contact_conditioning,
            canonical_pair_consistency_weight=cfg.vla_head.canonical_pair_consistency_weight,
            canonical_contact_aux_weight=cfg.vla_head.canonical_contact_aux_weight,
            enable_relational_slots=cfg.geo_slots.enable_relational_slots,
            relational_topk_slots=cfg.geo_slots.relational_topk_slots,
            relational_tau_max=cfg.geo_slots.relational_tau_max,
            slot_gate_init=cfg.geo_slots.slot_gate_init,
            whole_vis_mask_prob=cfg.geo_slots.whole_vis_mask_prob,
            zhi_loss_weight=cfg.zhi_loss_weight,
            use_aux_slot_readout=cfg.geo_slots.use_aux_slot_readout,
            aux_slot_readout_weight=cfg.geo_slots.aux_slot_readout_weight,
            aux_slot_readout_hidden=cfg.geo_slots.aux_slot_readout_hidden,
        )
        kwargs.update(overrides)
        return cls(**kwargs)  # type: ignore[arg-type]


# Canonical alias for the unified single-checkpoint end-to-end Spatial-V2 model
SpatialV2 = SpatialV2Stage2Model

