"""Single-checkpoint end-to-end differentiable Qwen3.5 Navigation VLA Policy.

Supports identical backbone swap across:
  - `N0`: Base `Qwen3.5-9B` (`backbone_type="qwen35"`)
  - `N1`: `step-544` (`backbone_type="qwen35"`, heads dropped)
  - `V2`: `Spatial-V2` (`backbone_type="spatial_v2"`, reading geometry-enriched taps `h_16, h_24`)

Design guarantees:
  - ZERO external depth, pose, mask, or pixel-click solver imports or subprocesses.
  - Strictly causal multi-frame processing (`t <= now`); perturbing frame `t+1` changes
    hidden states and action logits at `<= t` by exactly `0.0`.
  - Preserves all 48 Qwen3.5 `GatedDeltaNet` `linear_attn.{A_log, norm.weight}` tensors
    in strict `torch.float32` across init, dtype cast, training, export, and cold reload.
  - `detach_backbone=False` by default so `action_loss` alone backpropagates finite
    non-zero gradients into Qwen3.5 taps (`h_16, h_24`), LM layers, and vision encoder.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import os
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from safetensors.torch import load_file as safetensors_load_file
from safetensors.torch import save_file as safetensors_save_file
from transformers import AutoTokenizer
from transformers.masking_utils import create_causal_mask
from transformers.models.qwen3_5.configuration_qwen3_5 import (
    Qwen3_5Config,
    Qwen3_5TextConfig,
    Qwen3_5VisionConfig,
)
from transformers.models.qwen3_5.modeling_qwen3_5 import Qwen3_5ForConditionalGeneration


# transformers 5.3 requires `cache_position` in `create_causal_mask` / `_update_linear_attn_mask`;
# transformers >= 5.12 removed it. These helpers dispatch on the live signature (same as spatial_v2/stage2_model.py).
_CREATE_CAUSAL_MASK_NEEDS_CACHE_POS: Optional[bool] = None
_LINEAR_ATTN_MASK_TAKES_CACHE_POS: Dict[type, bool] = {}
_DECODER_LAYER_TAKES_CACHE_POS: Dict[type, bool] = {}


def _create_causal_mask_compat(*, config, inputs_embeds, attention_mask, cache_position, position_ids, past_key_values=None):
    global _CREATE_CAUSAL_MASK_NEEDS_CACHE_POS
    if _CREATE_CAUSAL_MASK_NEEDS_CACHE_POS is None:
        _CREATE_CAUSAL_MASK_NEEDS_CACHE_POS = "cache_position" in inspect.signature(create_causal_mask).parameters
    kwargs = {
        "config": config,
        "inputs_embeds": inputs_embeds,
        "attention_mask": attention_mask,
        "past_key_values": past_key_values,
        "position_ids": position_ids,
    }
    if _CREATE_CAUSAL_MASK_NEEDS_CACHE_POS:
        kwargs["cache_position"] = cache_position
    return create_causal_mask(**kwargs)


def _update_linear_attn_mask_compat(text_model: nn.Module, attention_mask, cache_position):
    cls = type(text_model)
    takes = _LINEAR_ATTN_MASK_TAKES_CACHE_POS.get(cls)
    if takes is None:
        takes = "cache_position" in inspect.signature(text_model._update_linear_attn_mask).parameters
        _LINEAR_ATTN_MASK_TAKES_CACHE_POS[cls] = takes
    return text_model._update_linear_attn_mask(attention_mask, cache_position if takes else None)


def _decoder_layer_takes_cache_pos(layer: nn.Module) -> bool:
    cls = type(layer)
    takes = _DECODER_LAYER_TAKES_CACHE_POS.get(cls)
    if takes is None:
        takes = "cache_position" in inspect.signature(layer.forward).parameters
        _DECODER_LAYER_TAKES_CACHE_POS[cls] = takes
    return takes

from nav_dataset import AUX_POLAR_DIM, NUM_ACTIONS, PROPRIO_DIM, select_causal_history_indices

DEFAULT_TAP_LAYERS: Tuple[int, ...] = (16, 24)
EXPECTED_DELTANET_FP32_COUNT: int = 72  # 24 GatedDeltaNet layers x {A_log, dt_bias, norm.weight}


def _is_deltanet_fp32_param_name(name: str) -> bool:
    return (
        "linear_attn.A_log" in name
        or "linear_attn.dt_bias" in name
        or "linear_attn.norm.weight" in name
    )


class RMSNorm(nn.Module):
    def __init__(self, dim: int, eps: float = 1e-6) -> None:
        super().__init__()
        self.eps = eps
        self.weight = nn.Parameter(torch.ones(dim))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x_fp32 = x.float()
        inv_rms = torch.rsqrt(x_fp32.pow(2).mean(dim=-1, keepdim=True) + self.eps)
        return (x_fp32 * inv_rms).to(x.dtype) * self.weight.to(x.dtype)


def collect_fp32_dtype_manifest(model: nn.Module) -> Dict[str, str]:
    """Collect dtype strings for all GatedDeltaNet `linear_attn.{A_log, dt_bias, norm.weight}` parameters."""
    manifest: Dict[str, str] = {}
    for name, param in model.named_parameters():
        if _is_deltanet_fp32_param_name(name):
            manifest[name] = str(param.dtype)
    return manifest


def verify_gated_deltanet_fp32(
    model: nn.Module,
    expected_count: Optional[int] = EXPECTED_DELTANET_FP32_COUNT,
) -> Tuple[int, List[str]]:
    """Verify every Qwen3.5 GatedDeltaNet `linear_attn.{A_log, dt_bias, norm.weight}` tensor is strict fp32."""
    manifest = collect_fp32_dtype_manifest(model)
    bad = [k for k, dt in manifest.items() if dt != "torch.float32"]
    if bad:
        raise RuntimeError(f"GatedDeltaNet fp32 invariant violated on {len(bad)} tensors: {bad[:8]}")
    if expected_count is not None and len(manifest) != expected_count:
        raise RuntimeError(
            f"Expected {expected_count} GatedDeltaNet fp32 tensors (`linear_attn.A_log`, `linear_attn.dt_bias` & "
            f"`linear_attn.norm.weight`), found {len(manifest)}."
        )
    return len(manifest), sorted(manifest.keys())


def build_tiny_qwen35_config() -> Qwen3_5Config:
    """Exact 32-layer Qwen3.5 hybrid topology (24 GatedDeltaNet + 8 FullAttn) at tiny width for fast unit tests."""
    tcfg = Qwen3_5TextConfig(
        vocab_size=512,
        hidden_size=128,
        intermediate_size=256,
        num_hidden_layers=32,
        num_attention_heads=4,
        num_key_value_heads=2,
        head_dim=32,
        full_attention_interval=4,
        linear_conv_kernel_dim=4,
        linear_key_head_dim=16,
        linear_value_head_dim=16,
        linear_num_key_heads=2,
        linear_num_value_heads=4,
        rms_norm_eps=1e-6,
        use_cache=False,
        mamba_ssm_dtype="float32",
    )
    vcfg = Qwen3_5VisionConfig(
        depth=2,
        hidden_size=64,
        intermediate_size=128,
        num_heads=4,
        in_channels=3,
        patch_size=16,
        spatial_merge_size=2,
        temporal_patch_size=2,
        out_hidden_size=128,
        num_position_embeddings=2304,
    )
    # `.to_dict()`: transformers 5.3 silently drops sub-config objects (only dicts or None are assigned).
    return Qwen3_5Config(text_config=tcfg.to_dict(), vision_config=vcfg.to_dict())


def patchify_qwen35_frames(
    frames: torch.Tensor,
    patch_size: int = 16,
    temporal_patch_size: int = 2,
    spatial_merge_size: int = 2,
    target_size: Optional[int] = None,
) -> Tuple[torch.Tensor, torch.Tensor, int]:
    """Differentiable exact Qwen3.5/Qwen2VL image patchifier matching `Qwen2VLImageProcessorFast` (<6e-8 parity).

    Args:
        frames: `[N, 3, H, W]` uint8 (`0..255`) or float (`0..1` or `0..255`).
        target_size: optional square resolution (must be divisible by `patch_size * spatial_merge_size`).
    Returns:
        pixel_values: `[N * (H/ps) * (W/ps), 3 * tp * ps * ps]` float32 tensor
        grid_thw: `[N, 3]` int64 tensor (`[1, H/ps, W/ps]` per frame)
        tokens_per_frame: int = `(H / (ps * ms)) * (W / (ps * ms))`
    """
    if frames.ndim != 4 or frames.shape[1] != 3:
        raise ValueError(f"Expected frames [N, 3, H, W], got {tuple(frames.shape)}")
    x = frames.float()
    if frames.dtype == torch.uint8 or float(x.detach().max().item() if x.numel() > 0 else 0.0) > 1.5:
        x = x / 255.0
    if target_size is not None and (x.shape[2] != target_size or x.shape[3] != target_size):
        x = F.interpolate(x, size=(target_size, target_size), mode="bilinear", align_corners=False)

    n_frames, c, h, w = x.shape
    block = patch_size * spatial_merge_size
    if h % block != 0 or w % block != 0:
        raise ValueError(f"Frame H={h}, W={w} must be divisible by patch_size*merge_size={block}")

    # Normalize with Qwen3.5 mean=(0.5, 0.5, 0.5), std=(0.5, 0.5, 0.5)
    x = (x - 0.5) / 0.5

    # Duplicate along temporal patch dimension (single image -> T=temporal_patch_size)
    patches = x.unsqueeze(1).repeat(1, temporal_patch_size, 1, 1, 1)  # [N, tp, C, H, W]
    gt = 1
    gh = h // patch_size
    gw = w // patch_size
    ms = spatial_merge_size
    patches = patches.reshape(n_frames, gt, temporal_patch_size, c, gh // ms, ms, patch_size, gw // ms, ms, patch_size)
    patches = patches.permute(0, 1, 4, 7, 5, 8, 3, 2, 6, 9).contiguous()
    pixel_values = patches.reshape(n_frames * gt * gh * gw, c * temporal_patch_size * patch_size * patch_size)

    grid_thw = torch.tensor([[gt, gh, gw]], dtype=torch.long, device=frames.device).expand(n_frames, 3).contiguous()
    tokens_per_frame = (gh // ms) * (gw // ms)
    return pixel_values, grid_thw, tokens_per_frame


class _CrossAttentionBlock(nn.Module):
    def __init__(self, d_model: int, num_heads: int) -> None:
        super().__init__()
        self.num_heads = num_heads
        self.head_dim = d_model // num_heads
        if self.head_dim * num_heads != d_model:
            raise ValueError(f"d_model={d_model} not divisible by num_heads={num_heads}")
        self.q_norm = RMSNorm(d_model)
        self.q_proj = nn.Linear(d_model, d_model, bias=False)
        self.kv_proj = nn.Linear(d_model, 2 * d_model, bias=False)
        self.out_proj = nn.Linear(d_model, d_model, bias=False)
        self.ffn_norm = RMSNorm(d_model)
        self.w12 = nn.Linear(d_model, 4 * d_model, bias=False)
        self.w3 = nn.Linear(2 * d_model, d_model, bias=False)

    def forward(
        self,
        q: torch.Tensor,
        memory: torch.Tensor,
        memory_mask: Optional[torch.Tensor] = None,
    ) -> torch.Tensor:
        bsz, q_len, dim = q.shape
        mem_len = memory.shape[1]
        qh = self.q_proj(self.q_norm(q)).view(bsz, q_len, self.num_heads, self.head_dim).transpose(1, 2)
        k, v = self.kv_proj(memory).view(bsz, mem_len, 2, self.num_heads, self.head_dim).unbind(dim=2)
        k = k.transpose(1, 2)
        v = v.transpose(1, 2)
        attn_mask = None
        if memory_mask is not None:
            attn_mask = memory_mask[:, None, None, :].to(torch.bool)
        ctx = F.scaled_dot_product_attention(qh, k, v, attn_mask=attn_mask, is_causal=False)
        q = q + self.out_proj(ctx.transpose(1, 2).contiguous().view(bsz, q_len, dim))
        u, g = self.w12(self.ffn_norm(q)).chunk(2, dim=-1)
        return q + self.w3(F.silu(g) * u)


@dataclass
class NavPolicyConfig:
    backbone_type: str = "qwen35"  # "qwen35" (N0/N1) | "spatial_v2" (V2)
    arm_name: str = "N0"
    init_ckpt: str = ""
    tap_layers: Tuple[int, ...] = DEFAULT_TAP_LAYERS
    head_dim: int = 512
    head_num_heads: int = 8
    head_num_layers: int = 2
    num_actions: int = NUM_ACTIONS
    proprio_dim: int = PROPRIO_DIM
    aux_polar_dim: int = AUX_POLAR_DIM
    use_aux_polar: bool = True
    aux_polar_weight: float = 0.25
    image_size: int = 256
    history_frames: int = 8
    history_mode: str = "uniform"  # "uniform" | "hybrid_4g4r"
    max_text_tokens: int = 96
    detach_backbone: bool = False
    stop_at_max_tap: bool = True
    drop_prev_action: bool = False
    proprio_mode: str = "full"  # "none" | "heading_only" | "full" (default "full" preserves old bundle compat)
    factorized_stop_head: bool = False
    subgoal_cond_move: bool = False
    stop_threshold: float = 0.5
    tiny: bool = False
    requires_teacher_files: bool = False
    # ---- Nav VLA v4 STOP-recipe fields. Defaults reproduce v3 exactly, so bundles without these keys cold-load as v3.
    # v4: False -> `stop_head` reads `h`, not the polar-conditioned `h_dec` (breaks the r=0 sentinel shortcut);
    # `move_head` keeps `h_dec`.
    stop_uses_polar_cond: bool = True
    # v4: True -> small MLP `rem_dist_head(h)` regresses log1p(remaining GT path metres) (SmoothL1, masked by validity).
    use_rem_dist_head: bool = False
    rem_dist_weight: float = 0.5
    # v4: 0.05 -> binary STOP targets smoothed to [eps, 1 - eps].
    stop_label_smoothing: float = 0.0
    # v4: 1.0 -> soft STOP targets on clean GT frames whose remaining path is <= stop_radius_m (provenance + loss switch).
    stop_radius_m: float = 0.0
    # Inference STOP rule: "prob" (p_stop >= stop_threshold, v3), "rem_dist" (pred_rem_dist_m <= stop_rem_dist_m),
    # or "prob_or_rem_dist" (either).
    stop_decision_mode: str = "prob"
    stop_rem_dist_m: float = 1.0
    # Flat (non-factorized) heads only: False keeps the v3 4-way argmax in "prob" mode; True applies
    # `p_stop >= stop_threshold` (set by an explicit `--stop-threshold` override or `update_bundle_stop_threshold`).
    stop_threshold_explicit: bool = False
    # Set automatically from loaded LM config
    lm_hidden_size: int = 4096
    vision_patch_size: int = 16
    vision_temporal_patch_size: int = 2
    vision_spatial_merge_size: int = 2


STOP_DECISION_MODES: Tuple[str, ...] = ("prob", "rem_dist", "prob_or_rem_dist")


def validate_stop_decision_config(cfg: Any) -> None:
    """Fail closed on inconsistent v4 STOP settings (shared by `NavPolicyConfig` and `SpatialV2NavConfig`)."""
    mode = str(getattr(cfg, "stop_decision_mode", "prob"))
    if mode not in STOP_DECISION_MODES:
        raise ValueError(f"stop_decision_mode must be one of {STOP_DECISION_MODES}, got {mode!r}")
    if mode != "prob" and not bool(getattr(cfg, "use_rem_dist_head", False)):
        raise ValueError(f"stop_decision_mode={mode!r} requires use_rem_dist_head=True")
    eps = float(getattr(cfg, "stop_label_smoothing", 0.0))
    if not (0.0 <= eps < 0.5):
        raise ValueError(f"stop_label_smoothing must be in [0, 0.5), got {eps}")
    if float(getattr(cfg, "stop_radius_m", 0.0)) < 0.0:
        raise ValueError("stop_radius_m must be >= 0")
    if float(getattr(cfg, "rem_dist_weight", 0.0)) < 0.0:
        raise ValueError("rem_dist_weight must be >= 0")


def rem_dist_log_to_m(pred_log: torch.Tensor) -> torch.Tensor:
    """`expm1(max(pred_log, 0))`: predicted remaining path metres from the log1p-space regression output."""
    return torch.expm1(pred_log.float().clamp(min=0.0))


def smoothed_stop_bce(stop_logit: torch.Tensor, stop_target: torch.Tensor, eps: float) -> torch.Tensor:
    """BCE-with-logits against binary STOP targets smoothed to `[eps, 1 - eps]` (eps = 0 is plain BCE)."""
    tgt = stop_target.to(device=stop_logit.device, dtype=torch.float32)
    if eps > 0.0:
        tgt = tgt * (1.0 - 2.0 * float(eps)) + float(eps)
    return F.binary_cross_entropy_with_logits(stop_logit.float(), tgt)


def masked_rem_dist_loss(
    pred_log: torch.Tensor,
    rem_dist_gt: torch.Tensor,
    rem_dist_valid: Optional[torch.Tensor],
) -> torch.Tensor:
    """SmoothL1 on log1p(remaining metres), averaged over valid (clean GT) frames only."""
    gt = rem_dist_gt.to(device=pred_log.device, dtype=torch.float32)
    per = F.smooth_l1_loss(pred_log.float(), gt, reduction="none", beta=1.0)
    if rem_dist_valid is None:
        return per.mean()
    v = rem_dist_valid.to(device=pred_log.device, dtype=torch.float32)
    return (per * v).sum() / v.sum().clamp(min=1.0)


def decide_stop(
    stop_prob: float,
    pred_rem_dist_m: Optional[float],
    mode: str,
    stop_threshold: float,
    stop_rem_dist_m: float,
) -> bool:
    """Greedy STOP rule. `stop_threshold = inf` (trace mode) suppresses STOP in every mode."""
    if math.isinf(float(stop_threshold)) and float(stop_threshold) > 0:
        return False
    by_prob = float(stop_prob) >= float(stop_threshold)
    by_rem = pred_rem_dist_m is not None and float(pred_rem_dist_m) <= float(stop_rem_dist_m)
    if mode == "prob":
        return by_prob
    if mode == "rem_dist":
        if pred_rem_dist_m is None:
            raise ValueError("stop_decision_mode='rem_dist' needs a rem_dist_head prediction")
        return by_rem
    if mode == "prob_or_rem_dist":
        if pred_rem_dist_m is None:
            raise ValueError("stop_decision_mode='prob_or_rem_dist' needs a rem_dist_head prediction")
        return by_prob or by_rem
    raise ValueError(f"Unknown stop_decision_mode {mode!r}")


def uses_stop_threshold_rule(cfg: Any) -> bool:
    """True when greedy STOP is `decide_stop(p_stop >= stop_threshold, ...)`, the rule the offline curve models.

    Factorized heads always use it. A flat 4-way head keeps the v3 `argmax(logits)` unless the threshold was set
    explicitly, the mode uses the remaining-distance head, or STOP is suppressed for a calibration trace.
    """
    if bool(getattr(cfg, "factorized_stop_head", False)):
        return True
    thr = float(getattr(cfg, "stop_threshold", 0.5))
    return (
        bool(getattr(cfg, "stop_threshold_explicit", False))
        or str(getattr(cfg, "stop_decision_mode", "prob")) != "prob"
        or (math.isinf(thr) and thr > 0)
    )


class NavActionHead(nn.Module):
    """Native end-to-end discrete navigation action/stop + auxiliary polar subgoal head.

    Reads instruction-conditioned VLM taps (`h_16, h_24`) + strictly causal current-step
    proprioception and outputs `action_logits [B, 4]` (`STOP/FWD/LEFT/RIGHT`) and
    optional `aux_polar [B, 3]` (`log1p(r), sin_yaw, cos_yaw`).
    """

    def __init__(
        self,
        lm_hidden_size: int,
        tap_layers: Sequence[int] = DEFAULT_TAP_LAYERS,
        d_model: int = 512,
        num_heads: int = 8,
        num_layers: int = 2,
        num_actions: int = NUM_ACTIONS,
        proprio_dim: int = PROPRIO_DIM,
        aux_polar_dim: int = AUX_POLAR_DIM,
        use_aux_polar: bool = True,
        detach_backbone: bool = False,
        factorized_stop_head: bool = False,
        subgoal_cond_move: bool = False,
        stop_uses_polar_cond: bool = True,
        use_rem_dist_head: bool = False,
    ) -> None:
        super().__init__()
        self.tap_layers = tuple(int(x) for x in tap_layers)
        self.stop_uses_polar_cond = bool(stop_uses_polar_cond)
        self.use_rem_dist_head = bool(use_rem_dist_head)
        self.d_model = int(d_model)
        self.use_aux_polar = bool(use_aux_polar)
        self.detach_backbone = bool(detach_backbone)
        self.factorized_stop_head = bool(factorized_stop_head)
        self.subgoal_cond_move = bool(subgoal_cond_move)

        self.tap_projs = nn.ModuleDict(
            {
                str(lid): nn.Sequential(RMSNorm(lm_hidden_size), nn.Linear(lm_hidden_size, d_model, bias=False))
                for lid in self.tap_layers
            }
        )
        self.tap_ids = nn.ParameterDict({str(lid): nn.Parameter(torch.zeros(1, 1, d_model)) for lid in self.tap_layers})
        self.mem_norm = RMSNorm(d_model)

        self.proprio_mlp = nn.Sequential(
            nn.Linear(proprio_dim, d_model),
            nn.SiLU(),
            nn.Linear(d_model, d_model),
        )
        self.proprio_gate = nn.Parameter(torch.full((d_model,), 0.1))
        self.nav_query = nn.Parameter(torch.randn(1, 1, d_model) * 0.02)

        self.blocks = nn.ModuleList([_CrossAttentionBlock(d_model, num_heads) for _ in range(num_layers)])
        self.out_norm = RMSNorm(d_model)
        self.polar_subgoal_head = nn.Linear(d_model, aux_polar_dim) if use_aux_polar else None

        if self.subgoal_cond_move:
            if not self.use_aux_polar:
                raise ValueError("subgoal_cond_move=True requires use_aux_polar=True")
            self.polar_cond_mlp: Optional[nn.Module] = nn.Sequential(
                nn.Linear(aux_polar_dim, d_model),
                nn.SiLU(),
                nn.Linear(d_model, d_model),
            )
            self.polar_cond_gate: Optional[nn.Parameter] = nn.Parameter(torch.full((d_model,), 0.2))
        else:
            self.polar_cond_mlp = None
            self.polar_cond_gate = None

        if self.factorized_stop_head:
            self.action_cls_head: Optional[nn.Linear] = None
            self.stop_head: Optional[nn.Linear] = nn.Linear(d_model, 1)
            self.move_head: Optional[nn.Linear] = nn.Linear(d_model, num_actions - 1)
        else:
            self.action_cls_head = nn.Linear(d_model, num_actions)
            self.stop_head = None
            self.move_head = None

        # v4 only. Built LAST so every v3 module keeps its exact parameter init and state-dict key set.
        if self.use_rem_dist_head:
            self.rem_dist_head: Optional[nn.Module] = nn.Sequential(
                nn.Linear(d_model, d_model // 2),
                nn.SiLU(),
                nn.Linear(d_model // 2, 1),
            )
        else:
            self.rem_dist_head = None

    def forward(
        self,
        backbone_taps: Dict[int, torch.Tensor],
        proprio_cur: Optional[torch.Tensor] = None,
        token_mask: Optional[torch.Tensor] = None,
        detach_backbone: Optional[bool] = None,
    ) -> Dict[str, Optional[torch.Tensor]]:
        do_detach = self.detach_backbone if detach_backbone is None else bool(detach_backbone)
        mem_parts: List[torch.Tensor] = []
        mask_parts: List[torch.Tensor] = []

        for lid in self.tap_layers:
            if lid not in backbone_taps:
                raise KeyError(f"Missing required backbone tap layer {lid}; got {sorted(backbone_taps.keys())}")
            feat = backbone_taps[lid].detach() if do_detach else backbone_taps[lid]
            proj = self.tap_projs[str(lid)](feat) + self.tap_ids[str(lid)].to(feat.dtype)
            mem_parts.append(proj)
            if token_mask is not None:
                mask_parts.append(token_mask)

        memory = self.mem_norm(torch.cat(mem_parts, dim=1))
        mem_mask = torch.cat(mask_parts, dim=1) if mask_parts else None

        bsz = memory.shape[0]
        q = self.nav_query.to(memory.dtype).expand(bsz, -1, -1)
        if proprio_cur is not None:
            p_emb = self.proprio_mlp(proprio_cur.to(memory.dtype)).unsqueeze(1)
            q = q + self.proprio_gate.to(memory.dtype) * p_emb

        for blk in self.blocks:
            q = blk(q, memory, memory_mask=mem_mask)
        h = self.out_norm(q).squeeze(1)

        aux_polar = self.polar_subgoal_head(h) if self.polar_subgoal_head is not None else None
        h_dec = h
        if self.polar_cond_mlp is not None and self.polar_cond_gate is not None and aux_polar is not None:
            h_dec = h + self.polar_cond_gate.to(h.dtype) * self.polar_cond_mlp(aux_polar.to(h.dtype))

        rem_dist_log = self.rem_dist_head(h).squeeze(-1) if self.rem_dist_head is not None else None

        if self.factorized_stop_head:
            assert self.stop_head is not None and self.move_head is not None
            # v3: STOP reads the polar-conditioned h_dec; v4 (stop_uses_polar_cond=False): STOP reads h directly.
            stop_in = h_dec if self.stop_uses_polar_cond else h
            stop_logit = self.stop_head(stop_in).squeeze(-1)  # [B]
            move_logits = self.move_head(h_dec)  # [B, 3]
            log_p_stop = F.logsigmoid(stop_logit.float()).unsqueeze(-1)
            log_p_not_stop = F.logsigmoid(-stop_logit.float()).unsqueeze(-1)
            log_p_move = log_p_not_stop + F.log_softmax(move_logits.float(), dim=-1)
            action_logits = torch.cat([log_p_stop, log_p_move], dim=-1)
            return {
                "action_logits": action_logits,
                "stop_logit": stop_logit,
                "move_logits": move_logits,
                "aux_polar": aux_polar,
                "rem_dist_log": rem_dist_log,
                "nav_hidden": h,
            }

        assert self.action_cls_head is not None
        action_logits = self.action_cls_head(h_dec)
        return {
            "action_logits": action_logits,
            "stop_logit": None,
            "move_logits": None,
            "aux_polar": aux_polar,
            "rem_dist_log": rem_dist_log,
            "nav_hidden": h,
        }


def resolve_spatial_v2_tokenizer_dir(bundle_dir: Any) -> Path:
    """Tokenizer dir of a consolidated Spatial-V2 bundle: `<bundle>/tokenizer/` (export layout), else `<bundle>/`."""
    root = Path(bundle_dir)
    for cand in (root / "tokenizer", root):
        if (cand / "tokenizer.json").is_file() or (cand / "tokenizer_config.json").is_file():
            return cand
    raise FileNotFoundError(f"Spatial-V2 bundle missing tokenizer files under {root / 'tokenizer'} and {root}")


class _SurrogateHashTokenizer:
    """Deterministic fallback tokenizer strictly for tiny unit tests when no HF tokenizer dir is provided."""

    def __init__(self, vocab_size: int = 512) -> None:
        self.vocab_size = int(vocab_size)
        self.pad_token_id = 0

    def encode_batch(self, texts: Sequence[str], max_length: int) -> Tuple[torch.Tensor, torch.Tensor]:
        ids_list: List[List[int]] = []
        for txt in texts:
            words = txt.strip().split()
            toks = [1]  # BOS
            for w in words[: max(max_length - 1, 1)]:
                hv = int(hashlib.sha256(w.encode("utf-8")).hexdigest()[:8], 16)
                toks.append(2 + (hv % max(self.vocab_size - 2, 1)))
            ids_list.append(toks)
        max_l = max(len(t) for t in ids_list)
        ids = torch.full((len(texts), max_l), self.pad_token_id, dtype=torch.long)
        mask = torch.zeros((len(texts), max_l), dtype=torch.bool)
        for i, t in enumerate(ids_list):
            ids[i, : len(t)] = torch.tensor(t, dtype=torch.long)
            mask[i, : len(t)] = True
        return ids, mask


class Qwen35NavPolicy(nn.Module):
    """Single-checkpoint end-to-end differentiable Qwen3.5 / Spatial-V2 Navigation VLA Policy."""

    def __init__(
        self,
        cfg: NavPolicyConfig,
        lm: Qwen3_5ForConditionalGeneration,
        tokenizer: object,
        spatial_v2_frontend: Optional[nn.Module] = None,
        spatial_v2_slot_cross_attns: Optional[nn.ModuleDict] = None,
    ) -> None:
        super().__init__()
        self.cfg = cfg
        self.lm = lm
        self.tokenizer = tokenizer
        self.spatial_v2_frontend = spatial_v2_frontend
        self.spatial_v2_slot_cross_attns = spatial_v2_slot_cross_attns

        self.lm.config.text_config.use_cache = False
        self.lm.model.language_model.config.use_cache = False

        lm_hidden = int(self.lm.config.text_config.hidden_size)
        self.cfg.lm_hidden_size = lm_hidden
        vcfg = self.lm.config.vision_config
        self.cfg.vision_patch_size = int(getattr(vcfg, "patch_size", 16))
        self.cfg.vision_temporal_patch_size = int(getattr(vcfg, "temporal_patch_size", 2))
        self.cfg.vision_spatial_merge_size = int(getattr(vcfg, "spatial_merge_size", 2))

        self.nav_head = NavActionHead(
            lm_hidden_size=lm_hidden,
            tap_layers=cfg.tap_layers,
            d_model=cfg.head_dim,
            num_heads=cfg.head_num_heads,
            num_layers=cfg.head_num_layers,
            num_actions=cfg.num_actions,
            proprio_dim=cfg.proprio_dim,
            aux_polar_dim=cfg.aux_polar_dim,
            use_aux_polar=cfg.use_aux_polar,
            detach_backbone=cfg.detach_backbone,
            factorized_stop_head=cfg.factorized_stop_head,
            subgoal_cond_move=cfg.subgoal_cond_move,
            stop_uses_polar_cond=getattr(cfg, "stop_uses_polar_cond", True),
            use_rem_dist_head=getattr(cfg, "use_rem_dist_head", False),
        )
        validate_stop_decision_config(cfg)
        self.enforce_gated_deltanet_fp32()

    @classmethod
    def from_backbone(
        cls,
        cfg: NavPolicyConfig,
        param_dtype: torch.dtype = torch.bfloat16,
        gradient_checkpointing: bool = False,
    ) -> "Qwen35NavPolicy":
        """Build policy from base `Qwen3.5-9B` (`N0`), `step-544` (`N1`), `Spatial-V2` (`V2`), or `tiny` config."""
        spatial_v2_frontend: Optional[nn.Module] = None
        spatial_v2_slot_cross_attns: Optional[nn.ModuleDict] = None

        if cfg.tiny:
            qcfg = build_tiny_qwen35_config()
            prev_dtype = torch.get_default_dtype()
            try:
                if param_dtype is not None:
                    torch.set_default_dtype(param_dtype)
                lm = Qwen3_5ForConditionalGeneration(qcfg)
            finally:
                torch.set_default_dtype(prev_dtype)
            tokenizer = _SurrogateHashTokenizer(vocab_size=int(qcfg.text_config.vocab_size))
        elif cfg.backbone_type == "spatial_v2":
            # Clean tap adapter for consolidated Spatial-V2 bundle (optional, offline)
            from spatial_v2.train_stage2 import cold_load_consolidated_bundle

            s2_model, _meta = cold_load_consolidated_bundle(
                cfg.init_ckpt,
                device="cpu",
                dtype=param_dtype,
            )
            lm = s2_model.lm
            spatial_v2_frontend = getattr(s2_model, "frontend", None)
            spatial_v2_slot_cross_attns = getattr(s2_model, "slot_cross_attns", None)
            tokenizer = AutoTokenizer.from_pretrained(
                str(resolve_spatial_v2_tokenizer_dir(cfg.init_ckpt)), local_files_only=True
            )
        elif cfg.backbone_type == "qwen35":
            ckpt_dir = Path(cfg.init_ckpt)
            if not ckpt_dir.is_dir():
                raise FileNotFoundError(f"Qwen3.5 checkpoint directory not found: {ckpt_dir}")
            lm = Qwen3_5ForConditionalGeneration.from_pretrained(
                str(ckpt_dir),
                torch_dtype=param_dtype,
                local_files_only=True,
            )
            tokenizer = AutoTokenizer.from_pretrained(str(ckpt_dir), local_files_only=True)
        else:
            raise ValueError(f"Unsupported backbone_type: {cfg.backbone_type!r}")

        policy = cls(
            cfg=cfg,
            lm=lm,
            tokenizer=tokenizer,
            spatial_v2_frontend=spatial_v2_frontend,
            spatial_v2_slot_cross_attns=spatial_v2_slot_cross_attns,
        )
        if param_dtype is not None:
            policy.nav_head = policy.nav_head.to(dtype=param_dtype)
        policy.enforce_gated_deltanet_fp32()
        if gradient_checkpointing:
            policy.enable_gradient_checkpointing()
        return policy

    def enable_gradient_checkpointing(self) -> None:
        self.lm.config.text_config.use_cache = False
        self.lm.model.language_model.config.use_cache = False
        self.lm.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})

    def _rotary_modules(self) -> List[nn.Module]:
        """Text and vision rotary modules whose `inv_freq` / `original_inv_freq` buffers stay FP32."""
        mods: List[nn.Module] = []
        for owner in (self.lm.model.language_model, getattr(self.lm.model, "visual", None)):
            if owner is None:
                continue
            for rot_attr in ("rotary_emb", "rotary_pos_emb"):
                rot = getattr(owner, rot_attr, None)
                if isinstance(rot, nn.Module) and rot not in mods:
                    mods.append(rot)
        return mods

    def _snapshot_fp32_protected(self) -> List[Tuple[nn.Module, str, torch.Tensor, bool]]:
        """Exact FP32 copies of GatedDeltaNet params (`is_param=True`) and rotary buffers (`is_param=False`)."""
        saved: List[Tuple[nn.Module, str, torch.Tensor, bool]] = []
        text_model = self.lm.model.language_model
        for layer in text_model.layers:
            lin = getattr(layer, "linear_attn", None)
            if lin is None:
                continue
            for attr in ("A_log", "dt_bias"):
                if hasattr(lin, attr) and isinstance(getattr(lin, attr), nn.Parameter):
                    saved.append((lin, attr, getattr(lin, attr).data.float().clone(), True))
            if hasattr(lin, "norm") and hasattr(lin.norm, "weight"):
                if isinstance(lin.norm.weight, nn.Parameter):
                    saved.append((lin.norm, "weight", lin.norm.weight.data.float().clone(), True))
        for rot in self._rotary_modules():
            for buf_attr in ("inv_freq", "original_inv_freq"):
                buf = getattr(rot, buf_attr, None)
                if torch.is_tensor(buf) and buf.is_floating_point():
                    saved.append((rot, buf_attr, buf.detach().float().clone(), False))
        return saved

    def _restore_fp32_protected(self, saved: List[Tuple[nn.Module, str, torch.Tensor, bool]]) -> None:
        for mod, attr, val, is_param in saved:
            cur = getattr(mod, attr)
            restored = val.to(device=cur.device, dtype=torch.float32)
            if is_param:
                cur.data = restored
            else:
                setattr(mod, attr, restored)

    def _snapshot_frontend_geometry(self) -> List[Any]:
        front = getattr(self, "spatial_v2_frontend", None)
        if front is not None and hasattr(front, "_snapshot_fp32_geometry"):
            return front._snapshot_fp32_geometry()
        return []

    def _restore_frontend_geometry(self, geo_saved: List[Any]) -> None:
        front = getattr(self, "spatial_v2_frontend", None)
        if geo_saved and front is not None and hasattr(front, "_restore_fp32_geometry"):
            front._restore_fp32_geometry(geo_saved)

    def enforce_gated_deltanet_fp32(self) -> int:
        """Keep all 72 Qwen3.5 `linear_attn.{A_log, dt_bias, norm.weight}` parameters strictly in float32."""
        count = 0
        text_model = self.lm.model.language_model
        for layer in text_model.layers:
            lin = getattr(layer, "linear_attn", None)
            if lin is None:
                continue
            for attr in ("A_log", "dt_bias"):
                if hasattr(lin, attr) and isinstance(getattr(lin, attr), nn.Parameter):
                    p = getattr(lin, attr)
                    if p.dtype != torch.float32:
                        p.data = p.data.float()
                    count += 1
            if hasattr(lin, "norm") and hasattr(lin.norm, "weight") and isinstance(lin.norm.weight, nn.Parameter):
                if lin.norm.weight.dtype != torch.float32:
                    lin.norm.weight.data = lin.norm.weight.data.float()
                count += 1
        for rot in self._rotary_modules():
            for buf_attr in ("inv_freq", "original_inv_freq"):
                buf = getattr(rot, buf_attr, None)
                if torch.is_tensor(buf) and buf.is_floating_point() and buf.dtype != torch.float32:
                    setattr(rot, buf_attr, buf.to(dtype=torch.float32))
        return count

    def verify_fp32_deltanet(self, expected_count: Optional[int] = EXPECTED_DELTANET_FP32_COUNT) -> Tuple[int, List[str]]:
        return verify_gated_deltanet_fp32(self, expected_count=expected_count)

    def to(self, *args, **kwargs):  # type: ignore[override]
        saved, geo = self._snapshot_fp32_protected(), self._snapshot_frontend_geometry()
        out = super().to(*args, **kwargs)
        self._restore_fp32_protected(saved)
        self._restore_frontend_geometry(geo)
        self.enforce_gated_deltanet_fp32()
        return out

    def bfloat16(self):  # type: ignore[override]
        saved, geo = self._snapshot_fp32_protected(), self._snapshot_frontend_geometry()
        out = super().bfloat16()
        self._restore_fp32_protected(saved)
        self._restore_frontend_geometry(geo)
        self.enforce_gated_deltanet_fp32()
        return out

    def half(self):  # type: ignore[override]
        saved, geo = self._snapshot_fp32_protected(), self._snapshot_frontend_geometry()
        out = super().half()
        self._restore_fp32_protected(saved)
        self._restore_frontend_geometry(geo)
        self.enforce_gated_deltanet_fp32()
        return out

    def set_trainable_scope(self, scope: str = "full") -> Dict[str, int]:
        """Configure trainable parameters cleanly for Orchard full FT vs 1-GPU 49 GB smoke."""
        if scope == "full":
            for p in self.parameters():
                p.requires_grad = True
            # If stopping at max_tap (layer 24), layers 25..32 and lm_head don't participate in action forward
            if self.cfg.stop_at_max_tap:
                max_tap = max(self.cfg.tap_layers)
                for idx in range(max_tap, len(self.lm.model.language_model.layers)):
                    self.lm.model.language_model.layers[idx].requires_grad_(False)
                self.lm.model.language_model.norm.requires_grad_(False)
                if hasattr(self.lm, "lm_head"):
                    self.lm.lm_head.requires_grad_(False)
        elif scope == "top_taps":
            # Single-GPU 49 GB smoke mode: unfreeze visual merger + tap layers {15,16,23,24} + NavActionHead
            for p in self.parameters():
                p.requires_grad = False
            if hasattr(self.lm.model.visual, "merger"):
                self.lm.model.visual.merger.requires_grad_(True)
            text_layers = self.lm.model.language_model.layers
            for lid in self.cfg.tap_layers:
                for idx in (lid - 2, lid - 1):
                    if 0 <= idx < len(text_layers):
                        text_layers[idx].requires_grad_(True)
            for p in self.nav_head.parameters():
                p.requires_grad = True
        elif scope == "head_only":
            for p in self.parameters():
                p.requires_grad = False
            for p in self.nav_head.parameters():
                p.requires_grad = True
        else:
            raise ValueError(f"Unknown trainable scope: {scope!r}")

        total = sum(p.numel() for p in self.parameters())
        trainable = sum(p.numel() for p in self.parameters() if p.requires_grad)
        return {"total_params": total, "trainable_params": trainable}

    def tokenize_instructions(self, instructions: Sequence[str], device: torch.device) -> Tuple[torch.Tensor, torch.Tensor]:
        prompts = [f"Navigate: {ins.strip()}\nAction:" for ins in instructions]
        if isinstance(self.tokenizer, _SurrogateHashTokenizer):
            ids, mask = self.tokenizer.encode_batch(prompts, max_length=self.cfg.max_text_tokens)
            return ids.to(device), mask.to(device)
        enc = self.tokenizer(
            prompts,
            return_tensors="pt",
            padding=True,
            truncation=True,
            max_length=self.cfg.max_text_tokens,
        )
        return enc["input_ids"].to(device), enc["attention_mask"].to(device).bool()

    def encode_frames_visual(self, frames: torch.Tensor) -> torch.Tensor:
        """Encode `[N, 3, H, W]` frames independently through Qwen3.5's native ViT -> `[N, N_vis, D_lm]`."""
        vis = self.lm.model.visual
        vis_dtype = next(vis.parameters()).dtype
        pv, grid_thw, tok_per_frame = patchify_qwen35_frames(
            frames,
            patch_size=self.cfg.vision_patch_size,
            temporal_patch_size=self.cfg.vision_temporal_patch_size,
            spatial_merge_size=self.cfg.vision_spatial_merge_size,
            target_size=self.cfg.image_size,
        )
        v_out = vis(pv.to(dtype=vis_dtype), grid_thw=grid_thw)
        v_emb = v_out.pooler_output if hasattr(v_out, "pooler_output") else v_out
        return v_emb.view(frames.shape[0], tok_per_frame, -1)

    def _run_lm_taps(
        self,
        inputs_embeds: torch.Tensor,
        attention_mask: torch.Tensor,
        geo_slots: Optional[torch.Tensor] = None,
    ) -> Dict[int, torch.Tensor]:
        """Run Qwen3.5 decoder layers strictly causally up to `max(tap_layers)` and return `h_16, h_24`."""
        text_model = self.lm.model.language_model
        bsz, seq_len, _ = inputs_embeds.shape
        device = inputs_embeds.device

        pos_1d = torch.arange(seq_len, device=device, dtype=torch.long)
        position_ids = pos_1d.view(1, 1, -1).expand(4, bsz, -1)
        text_position_ids = position_ids[0]
        rope_position_ids = position_ids[1:]

        attn_mask_int = attention_mask.to(dtype=torch.long)
        causal_mask = _create_causal_mask_compat(
            config=text_model.config,
            inputs_embeds=inputs_embeds,
            attention_mask=attn_mask_int,
            cache_position=pos_1d,
            position_ids=text_position_ids,
        )
        linear_attn_mask = _update_linear_attn_mask_compat(text_model, attn_mask_int, pos_1d)
        position_embeddings = text_model.rotary_emb(inputs_embeds, rope_position_ids)

        max_tap = max(self.cfg.tap_layers) if self.cfg.stop_at_max_tap else len(text_model.layers)
        tap_set = set(self.cfg.tap_layers)
        taps: Dict[int, torch.Tensor] = {}

        slot_cross_attns = self.spatial_v2_slot_cross_attns

        hidden_states = inputs_embeds
        for i in range(max_tap):
            decoder_layer = text_model.layers[i]
            layer_type = text_model.config.layer_types[i]
            layer_mask = linear_attn_mask if layer_type == "linear_attention" else causal_mask
            dl_kwargs = {
                "position_embeddings": position_embeddings,
                "attention_mask": layer_mask,
                "position_ids": text_position_ids,
                "past_key_values": None,
                "use_cache": False,
            }
            if _decoder_layer_takes_cache_pos(decoder_layer):
                dl_kwargs["cache_position"] = pos_1d
            hidden_states = decoder_layer(hidden_states, **dl_kwargs)
            if isinstance(hidden_states, tuple):
                hidden_states = hidden_states[0]
            lid = i + 1
            if slot_cross_attns is not None and geo_slots is not None and str(lid) in slot_cross_attns:
                hidden_states = slot_cross_attns[str(lid)](hidden_states, geo_slots)
            if lid in tap_set:
                taps[lid] = hidden_states
        return taps

    def forward(
        self,
        rgb_history: torch.Tensor,
        frame_mask: torch.Tensor,
        instructions: Sequence[str],
        proprio: Optional[torch.Tensor] = None,
        action_gt: Optional[torch.Tensor] = None,
        aux_polar_gt: Optional[torch.Tensor] = None,
        polar_valid: Optional[torch.Tensor] = None,
        aux_polar_weight: Optional[float] = None,
        action_class_weights: Optional[torch.Tensor] = None,
        return_taps: bool = False,
        precomputed_vis_embeds: Optional[torch.Tensor] = None,
        stop_target: Optional[torch.Tensor] = None,
        rem_dist_gt: Optional[torch.Tensor] = None,
        rem_dist_valid: Optional[torch.Tensor] = None,
    ) -> Dict[str, object]:
        """Forward pass with strict temporal causality over `[B, K, 3, H, W]` RGB history.

        Masked-out slots (`frame_mask == False`) are excluded BEFORE vision encoding,
        LM attention, and action head cross-attention so future frames can never leak.
        """
        device = next(self.parameters()).device
        lm_dtype = self.lm.model.language_model.embed_tokens.weight.dtype

        frame_mask_b = frame_mask.to(device=device, dtype=torch.bool)
        bsz, k_frames = frame_mask_b.shape

        # 1. Encode ONLY valid frames (`frame_mask == True`) so masked/future pixels never enter the ViT
        if precomputed_vis_embeds is not None:
            vis_embeds = precomputed_vis_embeds.to(device=device, dtype=lm_dtype)
            tok_per_frame = vis_embeds.shape[2]
            vis_embeds = vis_embeds * frame_mask_b[:, :, None, None].to(lm_dtype)
        else:
            rgb_dev = rgb_history.to(device=device)
            flat_mask = frame_mask_b.reshape(-1)
            flat_rgb = rgb_dev.reshape(bsz * k_frames, *rgb_dev.shape[2:])
            valid_idx = torch.nonzero(flat_mask, as_tuple=False).squeeze(-1)
            if valid_idx.numel() == 0:
                raise ValueError("Every sample must have at least one valid frame in frame_mask.")
            valid_vis = self.encode_frames_visual(flat_rgb.index_select(0, valid_idx)).to(lm_dtype)
            tok_per_frame = valid_vis.shape[1]
            vis_flat = torch.zeros(
                (bsz * k_frames, tok_per_frame, self.cfg.lm_hidden_size),
                device=device,
                dtype=lm_dtype,
            )
            vis_flat.index_copy_(0, valid_idx, valid_vis)
            vis_embeds = vis_flat.view(bsz, k_frames, tok_per_frame, self.cfg.lm_hidden_size)

        # Optional Spatial-V2 front-end geometric fusion (only when backbone_type == "spatial_v2")
        geo_slots: Optional[torch.Tensor] = None
        if self.spatial_v2_frontend is not None:
            rgb_f = rgb_history.to(device=device, dtype=torch.float32)
            if rgb_history.dtype == torch.uint8 or float(rgb_f.detach().max().item()) > 1.5:
                rgb_f = rgb_f / 255.0
            rgb_f = rgb_f * frame_mask_b[:, :, None, None, None].float()
            fe_out = self.spatial_v2_frontend(rgb_f)
            if isinstance(fe_out, dict):
                if fe_out.get("visual_delta") is not None:
                    delta = fe_out["visual_delta"].to(lm_dtype)
                    if delta.shape == vis_embeds.shape:
                        vis_embeds = vis_embeds + delta * frame_mask_b[:, :, None, None].to(lm_dtype)
                if fe_out.get("geo_slots") is not None:
                    geo_slots = fe_out["geo_slots"].to(lm_dtype)

        # 2. Tokenize and embed instruction text
        text_ids, text_mask = self.tokenize_instructions(instructions, device=device)
        text_embeds = self.lm.model.language_model.embed_tokens(text_ids).to(lm_dtype)
        text_embeds = text_embeds * text_mask.unsqueeze(-1).to(lm_dtype)

        # 3. Assemble causal sequence: [instruction_tokens, frame_0_tokens, ..., frame_{K-1}_tokens]
        vis_seq = vis_embeds.view(bsz, k_frames * tok_per_frame, self.cfg.lm_hidden_size)
        vis_seq_mask = frame_mask_b.unsqueeze(-1).expand(bsz, k_frames, tok_per_frame).reshape(bsz, -1)

        inputs_embeds = torch.cat([text_embeds, vis_seq], dim=1)
        seq_mask = torch.cat([text_mask, vis_seq_mask], dim=1)

        # 4. Run Qwen3.5 decoder layers strictly causally up to layer 24 and capture taps {16, 24}
        taps = self._run_lm_taps(inputs_embeds=inputs_embeds, attention_mask=seq_mask, geo_slots=geo_slots)

        # 5. Extract strictly causal current-step proprioception at the LAST valid frame index (<= t_now)
        proprio_cur: Optional[torch.Tensor] = None
        if proprio is not None:
            proprio_dev = proprio.to(device=device, dtype=lm_dtype)
            pmode = str(getattr(self.cfg, "proprio_mode", "full"))
            if pmode == "none":
                proprio_dev = torch.zeros_like(proprio_dev)
            elif pmode == "heading_only":
                proprio_dev = proprio_dev.clone()
                if proprio_dev.shape[-1] >= 2:
                    proprio_dev[..., 0:2] = 0.0
                if self.cfg.drop_prev_action and proprio_dev.shape[-1] >= 8:
                    proprio_dev[..., 4:8] = 0.0
            elif pmode == "full":
                if self.cfg.drop_prev_action and proprio_dev.shape[-1] >= 8:
                    proprio_dev = proprio_dev.clone()
                    proprio_dev[..., 4:8] = 0.0
            else:
                raise ValueError(f"Unknown proprio_mode: {pmode!r} (expected 'none', 'heading_only', or 'full')")
            if proprio_dev.ndim == 3:
                # Pick last True index per batch item
                idx_grid = torch.arange(k_frames, device=device).unsqueeze(0).expand(bsz, -1)
                last_valid = torch.where(frame_mask_b, idx_grid, torch.full_like(idx_grid, -1)).max(dim=1).values
                last_valid = last_valid.clamp(min=0)
                proprio_cur = proprio_dev[torch.arange(bsz, device=device), last_valid]
            else:
                proprio_cur = proprio_dev

        # 6. Native end-to-end discrete action + auxiliary polar subgoal head
        head_out = self.nav_head(backbone_taps=taps, proprio_cur=proprio_cur, token_mask=seq_mask)
        action_logits = head_out["action_logits"]
        stop_logit = head_out.get("stop_logit")
        move_logits = head_out.get("move_logits")
        aux_polar = head_out["aux_polar"]
        rem_dist_log = head_out.get("rem_dist_log")
        assert action_logits is not None

        result: Dict[str, object] = {
            "action_logits": action_logits,
            "stop_logit": stop_logit,
            "move_logits": move_logits,
            "aux_polar": aux_polar,
            "pred_rem_dist_log": rem_dist_log,
            "pred_rem_dist_m": rem_dist_log_to_m(rem_dist_log) if rem_dist_log is not None else None,
            "text_len": int(text_ids.shape[1]),
            "tok_per_frame": int(tok_per_frame),
        }
        if return_taps:
            result["taps"] = taps

        # 7. Compute training losses if targets provided
        if action_gt is not None:
            action_gt_dev = action_gt.to(device=device, dtype=torch.long)
            if self.cfg.factorized_stop_head:
                assert stop_logit is not None and move_logits is not None
                is_stop_gt = (action_gt_dev == 0).float()
                # v4 soft STOP targets apply only when the recipe enables them (stop_radius_m > 0); v3 keeps exact labels.
                if stop_target is not None and float(getattr(self.cfg, "stop_radius_m", 0.0)) > 0.0:
                    is_stop_gt = stop_target.to(device=device, dtype=torch.float32)
                stop_loss = smoothed_stop_bce(
                    stop_logit, is_stop_gt, float(getattr(self.cfg, "stop_label_smoothing", 0.0))
                )
                non_stop = action_gt_dev != 0
                if bool(non_stop.any().item()):
                    move_loss = F.cross_entropy(move_logits[non_stop].float(), action_gt_dev[non_stop] - 1)
                else:
                    move_loss = torch.zeros((), device=device, dtype=torch.float32)
                action_loss = stop_loss + move_loss
                result["stop_loss"] = stop_loss
                result["move_loss"] = move_loss
            else:
                per_sample_ce = F.cross_entropy(
                    action_logits.float(),
                    action_gt_dev,
                    reduction="none",
                )
                if action_class_weights is not None:
                    # Multiply per-sample CE directly (NOT F.cross_entropy(weight=..., reduction="mean"))
                    # so weights never cancel out under micro-batch size 1 + grad accumulation!
                    w_dev = action_class_weights.to(device=device, dtype=torch.float32)
                    action_loss = (per_sample_ce * w_dev[action_gt_dev]).mean()
                else:
                    action_loss = per_sample_ce.mean()
            w_polar = self.cfg.aux_polar_weight if aux_polar_weight is None else float(aux_polar_weight)
            if self.cfg.use_aux_polar and aux_polar is not None and aux_polar_gt is not None and w_polar > 0.0:
                per_elem = F.smooth_l1_loss(
                    aux_polar.float(),
                    aux_polar_gt.to(device=device, dtype=torch.float32),
                    reduction="none",
                    beta=0.25,
                ).mean(dim=-1)
                if polar_valid is not None:
                    pv = polar_valid.to(device=device, dtype=torch.float32)
                    polar_loss = (per_elem * pv).sum() / pv.sum().clamp(min=1.0)
                else:
                    polar_loss = per_elem.mean()
                total_loss = action_loss + w_polar * polar_loss
            else:
                polar_loss = torch.zeros((), device=device, dtype=torch.float32)
                total_loss = action_loss
            w_rem = float(getattr(self.cfg, "rem_dist_weight", 0.0))
            if rem_dist_log is not None and rem_dist_gt is not None and w_rem > 0.0:
                rem_loss = masked_rem_dist_loss(rem_dist_log, rem_dist_gt, rem_dist_valid)
                total_loss = total_loss + w_rem * rem_loss
            else:
                rem_loss = torch.zeros((), device=device, dtype=torch.float32)
            result["loss"] = total_loss
            result["action_loss"] = action_loss
            result["polar_loss"] = polar_loss
            result["rem_dist_loss"] = rem_loss

        return result

    @torch.no_grad()
    def act_step_cached(
        self,
        rgb_hwc: np.ndarray,
        instruction: str,
        proprio_cur: np.ndarray,
        episode_cache: Dict[str, object],
        temperature: float = 0.0,
    ) -> Dict[str, object]:
        """Batch-1 causal closed-loop action selection caching past per-frame ViT embeddings.

        Mathematically identical to re-encoding all history frames (since Qwen3.5's ViT
        encodes each frame independently), while encoding only the 1 fresh RGB frame per step.
        """
        device = next(self.parameters()).device
        lm_dtype = self.lm.model.language_model.embed_tokens.weight.dtype

        rgb_t = torch.from_numpy(np.ascontiguousarray(rgb_hwc)).permute(2, 0, 1).unsqueeze(0).to(device=device)
        v_cur = self.encode_frames_visual(rgb_t).to(lm_dtype)  # [1, N_vis, D_lm]

        vis_list: List[torch.Tensor] = episode_cache.setdefault("vis_embeds", [])  # type: ignore[assignment]
        prop_list: List[np.ndarray] = episode_cache.setdefault("proprios", [])  # type: ignore[assignment]
        rgb_list: List[torch.Tensor] = episode_cache.setdefault("rgb_frames", [])  # type: ignore[assignment]
        vis_list.append(v_cur[0])
        prop_list.append(np.asarray(proprio_cur, dtype=np.float32))
        if self.spatial_v2_frontend is not None:
            rgb_list.append(rgb_t[0].cpu())

        step_t = len(vis_list) - 1
        hist_idxs = select_causal_history_indices(step_t, self.cfg.history_frames, mode=self.cfg.history_mode)
        k_valid = len(hist_idxs)
        n_vis = v_cur.shape[1]

        vis_hist = torch.zeros((1, self.cfg.history_frames, n_vis, self.cfg.lm_hidden_size), device=device, dtype=lm_dtype)
        prop_hist = torch.zeros((1, self.cfg.history_frames, self.cfg.proprio_dim), device=device, dtype=torch.float32)
        fmask = torch.zeros((1, self.cfg.history_frames), device=device, dtype=torch.bool)
        if self.spatial_v2_frontend is not None:
            rgb_hist = torch.zeros((1, self.cfg.history_frames, *rgb_t.shape[1:]), device=device, dtype=rgb_t.dtype)
        else:
            rgb_hist = rgb_t.unsqueeze(1)
        for slot_i, t_idx in enumerate(hist_idxs):
            vis_hist[0, slot_i] = vis_list[t_idx]
            prop_hist[0, slot_i] = torch.from_numpy(prop_list[t_idx]).to(device=device)
            fmask[0, slot_i] = True
            if self.spatial_v2_frontend is not None:
                rgb_hist[0, slot_i] = rgb_list[t_idx].to(device=device)

        out = self.forward(
            rgb_history=rgb_hist,
            frame_mask=fmask,
            instructions=[instruction],
            proprio=prop_hist,
            precomputed_vis_embeds=vis_hist,
        )
        logits = out["action_logits"].float()[0]  # type: ignore[index]
        rem_m_t = out.get("pred_rem_dist_m")
        pred_rem_dist_m = float(rem_m_t.float()[0].item()) if rem_m_t is not None else None  # type: ignore[union-attr]
        decision_mode = str(getattr(self.cfg, "stop_decision_mode", "prob"))
        stop_rem_dist_m = float(getattr(self.cfg, "stop_rem_dist_m", 1.0))
        if self.cfg.factorized_stop_head and out.get("stop_logit") is not None and out.get("move_logits") is not None:
            stop_prob = float(torch.sigmoid(out["stop_logit"].float()[0]).item())  # type: ignore[union-attr]
            move_logits_0 = out["move_logits"].float()[0]  # type: ignore[union-attr]
            move_probs = F.softmax(move_logits_0, dim=-1)
            probs = torch.cat(
                [torch.tensor([stop_prob], device=move_probs.device, dtype=torch.float32), (1.0 - stop_prob) * move_probs],
                dim=0,
            )
            if temperature > 0.0:
                action_id = int(torch.multinomial(F.softmax(logits / temperature, dim=-1), num_samples=1).item())
            else:
                if decide_stop(stop_prob, pred_rem_dist_m, decision_mode, float(self.cfg.stop_threshold), stop_rem_dist_m):
                    action_id = 0
                else:
                    action_id = 1 + int(torch.argmax(move_logits_0).item())
        else:
            probs = F.softmax(logits, dim=-1)
            stop_prob = float(probs[0].item())
            if temperature > 0.0:
                action_id = int(torch.multinomial(F.softmax(logits / temperature, dim=-1), num_samples=1).item())
            elif uses_stop_threshold_rule(self.cfg):
                # Same rule as the offline calibration curve: p_stop = softmax(logits)[0] >= tau (inf = suppressed)
                if decide_stop(stop_prob, pred_rem_dist_m, decision_mode, float(self.cfg.stop_threshold), stop_rem_dist_m):
                    action_id = 0
                else:
                    action_id = 1 + int(torch.argmax(logits[1:]).item())
            else:
                action_id = int(torch.argmax(logits).item())  # v3 flat head: exact 4-way argmax
        aux_polar = out["aux_polar"]
        polar_list = aux_polar.float()[0].cpu().tolist() if aux_polar is not None else None  # type: ignore[union-attr]
        return {
            "action_id": action_id,
            "stop_prob": stop_prob,
            "action_probs": probs.cpu().tolist(),
            "action_logits": logits.cpu().tolist(),
            "aux_polar": polar_list,
            "pred_rem_dist_m": pred_rem_dist_m,
            "history_len": k_valid,
        }


def save_nav_policy_bundle(
    policy: Qwen35NavPolicy,
    out_dir: str | Path,
    extra_meta: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    """Export one self-contained offline NavPolicy bundle with verified 48 fp32 GatedDeltaNet tensors."""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    policy.enforce_gated_deltanet_fp32()
    fp32_count, _ = policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)
    fp32_manifest = collect_fp32_dtype_manifest(policy)

    # Save consolidated weights as safetensors (all 72 GatedDeltaNet tensors kept in strict fp32!)
    state_dict: Dict[str, torch.Tensor] = {}
    for k, v in policy.state_dict().items():
        t = v.detach().cpu().contiguous().clone()
        if _is_deltanet_fp32_param_name(k):
            t = t.float()
        state_dict[k] = t

    weights_path = out_path / "policy_weights.safetensors"
    tmp_weights = out_path / "policy_weights.safetensors.tmp"
    safetensors_save_file(state_dict, str(tmp_weights))
    os.replace(tmp_weights, weights_path)  # atomic overwrite (re-export of best_bundle never deletes anything)

    # Save LM architecture config + tokenizer files for 100% offline cold reload
    policy.lm.config.save_pretrained(str(out_path / "lm_config"))
    if not isinstance(policy.tokenizer, _SurrogateHashTokenizer):
        policy.tokenizer.save_pretrained(str(out_path / "tokenizer"))
    else:
        (out_path / "tokenizer").mkdir(parents=True, exist_ok=True)
        (out_path / "tokenizer" / "surrogate_vocab.json").write_text(
            json.dumps({"vocab_size": policy.tokenizer.vocab_size}) + "\n",
            encoding="utf-8",
        )

    cfg_dict = asdict(policy.cfg)
    cfg_dict["tap_layers"] = list(policy.cfg.tap_layers)
    cfg_dict["requires_teacher_files"] = False
    _tmp_cfg = out_path / "nav_policy_config.json.tmp"
    _tmp_cfg.write_text(json.dumps(cfg_dict, indent=2) + "\n", encoding="utf-8")
    os.replace(_tmp_cfg, out_path / "nav_policy_config.json")

    h = hashlib.sha256()
    with weights_path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    weights_sha256 = h.hexdigest()

    dtype_manifest = {
        "schema": "nav_e2e_vla_bundle_v1",
        "requires_teacher_files": False,
        "weights_file": weights_path.name,
        "weights_bytes": weights_path.stat().st_size,
        "weights_sha256": weights_sha256,
        "gated_deltanet_fp32_count": fp32_count,
        "gated_deltanet_fp32_tensors": fp32_manifest,
        "extra_meta": extra_meta or {},
    }
    _tmp_man = out_path / "dtype_manifest.json.tmp"
    _tmp_man.write_text(json.dumps(dtype_manifest, indent=2) + "\n", encoding="utf-8")
    os.replace(_tmp_man, out_path / "dtype_manifest.json")
    return dtype_manifest


def load_nav_policy_bundle(
    bundle_dir: str | Path,
    device: str | torch.device = "cuda",
    param_dtype: torch.dtype = torch.bfloat16,
) -> Tuple[Qwen35NavPolicy, Dict[str, object]]:
    """Cold-load a self-contained NavPolicy bundle offline with zero teacher files or network calls."""
    bdir = Path(bundle_dir)
    cfg_raw = json.loads((bdir / "nav_policy_config.json").read_text(encoding="utf-8"))
    cfg_raw["tap_layers"] = tuple(int(x) for x in cfg_raw["tap_layers"])
    cfg = NavPolicyConfig(**cfg_raw)
    manifest = json.loads((bdir / "dtype_manifest.json").read_text(encoding="utf-8"))

    lm_cfg = Qwen3_5Config.from_pretrained(str(bdir / "lm_config"), local_files_only=True)
    prev_dtype = torch.get_default_dtype()
    try:
        torch.set_default_dtype(param_dtype)
        lm = Qwen3_5ForConditionalGeneration(lm_cfg)
    finally:
        torch.set_default_dtype(prev_dtype)

    surrogate_tok = bdir / "tokenizer" / "surrogate_vocab.json"
    if surrogate_tok.is_file():
        s_info = json.loads(surrogate_tok.read_text(encoding="utf-8"))
        tokenizer: object = _SurrogateHashTokenizer(vocab_size=int(s_info["vocab_size"]))
    else:
        tokenizer = AutoTokenizer.from_pretrained(str(bdir / "tokenizer"), local_files_only=True)

    policy = Qwen35NavPolicy(cfg=cfg, lm=lm, tokenizer=tokenizer)
    policy.nav_head = policy.nav_head.to(dtype=param_dtype)
    # CRITICAL: promote all 48 GatedDeltaNet params to fp32 BEFORE load_state_dict so
    # PyTorch does NOT silently truncate saved fp32 tensors down to bf16 during loading!
    policy.enforce_gated_deltanet_fp32()

    weights_path = bdir / manifest["weights_file"]
    state = safetensors_load_file(str(weights_path), device="cpu")
    missing, unexpected = policy.load_state_dict(state, strict=True)
    if missing or unexpected:
        raise RuntimeError(f"Bundle strict reload mismatch: missing={missing[:5]}, unexpected={unexpected[:5]}")

    policy.to(device=device)
    policy.enforce_gated_deltanet_fp32()
    actual_count, _ = policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)
    loaded_manifest = collect_fp32_dtype_manifest(policy)
    for k, dt in manifest["gated_deltanet_fp32_tensors"].items():
        if loaded_manifest.get(k) != dt:
            raise RuntimeError(f"Reloaded GatedDeltaNet fp32 tensor mismatch on {k}: {loaded_manifest.get(k)} != {dt}")

    return policy, {"config": cfg_raw, "dtype_manifest": manifest, "verified_fp32_count": actual_count}
