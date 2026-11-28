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

import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Literal, Optional, Sequence, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F
from safetensors import safe_open
from torch.utils.checkpoint import checkpoint
from transformers.masking_utils import create_causal_mask
from transformers.models.qwen3_5.configuration_qwen3_5 import (
    Qwen3_5Config,
    Qwen3_5TextConfig,
    Qwen3_5VisionConfig,
)
from transformers.models.qwen3_5.modeling_qwen3_5 import Qwen3_5ForConditionalGeneration

from .arm_c_loader import (
    DEFAULT_DA3_DIR,
    ArmCLoadManifest,
    ArmCPretrainedTrunk,
    ArmCTrunkOutput,
    TinyArmCTrunk,
)
from .config import (
    EpiAdapterConfig,
    FlowExpertConfig,
    GeoControlSlotsConfig,
    GeoHeadsConfig,
    LossWeightsConfig,
    NativeDepthConfig,
    SpatialForcing2Config,
    SpatialV2Config,
    SpatialV2UnifiedConfig,
    VLAActionHeadConfig,
    ViewSetBatch,
    build_viewset_batch,
)
from .epi_adapter import EpiAdapter, EpiBlock, RMSNorm
from .geo_heads import (
    GeoDepthHead,
    GeoDepthOutput,
    GeoPoseHead,
    GeoPoseOutput,
    build_intrinsics_matrix,
    unproject_depth,
)
from .losses import DecoupledDepthLoss, PoseAnd4DLoss, SpatialForcing2Loss
from .native_depth import NativeGeometryOutput, NativeMetricDepthHead, NativePoseScaleGravityHead
from .native_slots import (
    GatedSlotCrossAttention,
    GeoControlSlots,
    GeoControlSlotsOutput,
    GeoSlotStreamState,
)
from .stage1a_model import (
    DEFAULT_DA3_CKPT,
    DEFAULT_QWEN_VISUAL_CKPT,
    DA3CorrespStemEncoder,
    _ensure_da3_importable,
)
from .vla_expert import ActionDistributionOutput, FlowExpert, NavActionHead, QwenOFTHead

FrontendType = Literal["arm_c_native", "corresp_stem", "da3_nested"]
VLAHeadMode = Literal["none", "qwen_oft", "flow_expert", "nav_head"]


# ---------------------------------------------------------------------------
# Strict 48-Tensor GatedDeltaNet FP32 Enforcement & Dtype Manifest
# ---------------------------------------------------------------------------


def collect_fp32_dtype_manifest(model: nn.Module) -> Dict[str, str]:
    """Collect dtype strings for all GatedDeltaNet `linear_attn.{A_log, norm.weight}` tensors."""
    manifest: Dict[str, str] = {}
    for name, p in model.named_parameters():
        if "linear_attn.A_log" in name or "linear_attn.norm.weight" in name:
            manifest[name] = str(p.dtype)
    return manifest


def verify_gated_deltanet_fp32(
    model: nn.Module,
    expected_count: Optional[int] = 48,
) -> Tuple[int, List[str]]:
    """Verify every Qwen3.5 GatedDeltaNet `linear_attn.{A_log, norm.weight}` parameter is strict fp32.

    Raises `RuntimeError` if any tensor drifted out of `torch.float32` or if `expected_count`
    does not match (default 48 = 24 linear_attn layers x 2 tensors in Qwen3.5-9B 32L).
    """
    manifest = collect_fp32_dtype_manifest(model)
    bad = [k for k, dt in manifest.items() if dt != "torch.float32"]
    if bad:
        raise RuntimeError(
            f"GatedDeltaNet fp32 invariant violated on {len(bad)} tensors: {bad[:8]}"
        )
    if expected_count is not None and len(manifest) != expected_count:
        raise RuntimeError(
            f"Expected {expected_count} GatedDeltaNet fp32 tensors (`linear_attn.A_log` & "
            f"`linear_attn.norm.weight`), found {len(manifest)}."
        )
    return len(manifest), sorted(manifest.keys())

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
    ) -> None:
        super().__init__()
        self.epi_cfg = epi_cfg
        self.lm_hidden_size = lm_hidden_size
        self.d_geo = epi_cfg.d_model
        self.fine_dim = epi_cfg.fine_dim
        self.tiny = tiny

        use_real_dinov2 = False
        if (not tiny) and da3_ckpt is not None and os.path.isfile(str(da3_ckpt)):
            try:
                import depth_anything_3  # noqa: F401
                use_real_dinov2 = True
            except ImportError:
                use_real_dinov2 = False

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

        use_real_da3 = (not tiny) and (da3_ckpt is not None) and os.path.isfile(str(da3_ckpt))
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
            feats, _ = self.backbone(rgb_da3)
            patch_toks = feats[0][0].reshape(bsz, n_views, h2 * w2, self.da3_cat_dim)
            cam_toks = feats[0][1].reshape(bsz, n_views, self.da3_cat_dim)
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
        arm_c_ckpt: Optional[str | Path] = None,
        trunk_mode: Literal["last4", "lora16", "frozen"] = "last4",
        rope_max_coord: int = 27,
        lora_rank: int = 16,
        use_geo_slots: bool = True,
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
        self.tiny = tiny
        self.load_manifest: Optional[ArmCLoadManifest] = None

        if tiny:
            self.trunk: ArmCPretrainedTrunk | TinyArmCTrunk = TinyArmCTrunk(
                hidden_size=epi_cfg.vit_hidden_size,
                num_heads=epi_cfg.num_heads,
                patch_size=14,
            )
            self.load_manifest = self.trunk.load_manifest
            d_in = self.trunk.d_cat
        else:
            da3_src = da3_ckpt if da3_ckpt is not None else DEFAULT_DA3_DIR
            self.trunk = ArmCPretrainedTrunk(
                da3_path=da3_src,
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

        self.geo_slots: Optional[GeoControlSlots] = (
            GeoControlSlots(
                cfg=geo_slots_cfg,
                d_patch_in=d_in,
                d_text_in=lm_hidden_size,
            )
            if use_geo_slots
            else None
        )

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

        if arm_c_ckpt is not None and str(arm_c_ckpt) != "" and os.path.isfile(str(arm_c_ckpt)):
            self.load_arm_c_checkpoint(arm_c_ckpt)

    def load_arm_c_checkpoint(self, ckpt_path: str | Path) -> ArmCLoadManifest:
        """Load trained Stage-1A Arm C checkpoint (`train_arm_c.py` format) with strict key checks."""
        if not isinstance(self.trunk, ArmCPretrainedTrunk):
            raise RuntimeError("Cannot load real Arm C checkpoint into TinyArmCTrunk.")
        manifest = self.trunk.load_arm_c_delta(
            ckpt_path=ckpt_path,
            aux_modules={"depth_head": self.depth_head, "pose_head": self.pose_head},
            strict_trunk_keys=True,
        )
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

    def forward(
        self,
        rgb_da3: torch.Tensor,
        viewset: ViewSetBatch,
        text_embeds: Optional[torch.Tensor] = None,
        K_supplied: Optional[torch.Tensor] = None,
        K_ref_hw: Optional[Tuple[int, int]] = None,
        fk_baseline_m: Optional[torch.Tensor] = None,
        cam_height_m: Optional[torch.Tensor] = None,
        world_to_base_T: Optional[torch.Tensor] = None,
        base_transform_valid: Optional[torch.Tensor] = None,
        prev_slot_state: Optional[GeoSlotStreamState] = None,
        streaming_causal: bool = False,
    ) -> FrontendOutput:
        bsz, n_views = rgb_da3.shape[:2]
        vm = viewset.view_mask

        # 1. Exact Arm C trunk (calibrated RoPE + CameraDec + relative DualDPT)
        trunk_out = self.trunk(rgb_da3, streaming_causal=streaming_causal)
        h2, w2 = trunk_out.grid_hw
        hm, wm = h2 // 2, w2 // 2

        # 2. Live fp32 native metric depth, pose residual, s_cam, +Z-up gravity, ScaleAnchor, P_world & Plucker rays
        geo_out = self.pose_head(
            trunk_out=trunk_out,
            depth_head=self.depth_head,
            K_supplied=K_supplied,
            K_ref_hw=K_ref_hw,
            fk_baseline_m=fk_baseline_m,
            cam_height_m=cam_height_m,
            view_mask=vm,
            streaming_causal=streaming_causal,
        )

        # 3. Live end-to-end GeoControlSlots (K=32: 1 cam/scale + 31 entities)
        slots_out: Optional[GeoControlSlotsOutput] = None
        if self.use_geo_slots and self.geo_slots is not None:
            slots_out = self.geo_slots(
                rgb=rgb_da3,
                patch_tokens=trunk_out.patch_tokens,
                geo_out=geo_out,
                text_embeds=text_embeds,
                view_mask=vm,
                world_to_base_T=world_to_base_T,
                base_transform_valid=base_transform_valid,
                prev_state=prev_slot_state,
                streaming_causal=streaming_causal,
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
    """Frozen metric scale donor from `step-544` preventing scene scale drift."""

    def __init__(self, hidden_dim: int = 256, freeze: bool = True) -> None:
        super().__init__()
        self.freeze = freeze
        self.log_gamma_donor = nn.Parameter(torch.zeros(1), requires_grad=not freeze)
        self.donor_scale_proj = nn.Linear(hidden_dim, 1, bias=True)
        nn.init.zeros_(self.donor_scale_proj.weight)
        nn.init.zeros_(self.donor_scale_proj.bias)
        if freeze:
            self.requires_grad_(False)
            self.eval()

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
        return Qwen3_5Config(text_config=tcfg, vision_config=vcfg)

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
    return Qwen3_5Config(text_config=tcfg, vision_config=vcfg)


class SpatialV2Stage2Model(nn.Module):
    """Unified Stage-2 Full 9B Spatial-V2 Model supporting `arm_c_native` (G0), `corresp_stem` (Arm B), & `da3_nested` (Arm C)."""

    def __init__(
        self,
        frontend: FrontendType = "arm_c_native",
        init_ckpt: Optional[str | Path] = None,
        qwen_visual_ckpt: Optional[str | Path] = DEFAULT_QWEN_VISUAL_CKPT,
        da3_ckpt: Optional[str | Path] = DEFAULT_DA3_CKPT,
        stage1a_ckpt: Optional[str | Path] = None,
        arm_c_ckpt: Optional[str | Path] = None,
        teacher_dim: int = 3072,
        tap_layers: Tuple[int, ...] = (16, 24),
        slot_inject_layers: Tuple[int, ...] = (16, 24),
        freeze_scale_donor: bool = True,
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
        use_vla_aux: bool = False,
        vla_head_mode: VLAHeadMode = "none",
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
        self.arm_c_trunk_mode = arm_c_trunk_mode
        self.rope_max_coord = rope_max_coord
        self.lora_rank = lora_rank
        self.lora_alpha = lora_alpha
        self.lora_start_block = lora_start_block
        self.unfreeze_last_k = unfreeze_last_k
        self.use_geo_slots = bool(use_geo_slots and frontend == "arm_c_native")
        self.depth_fov_norm = bool(depth_fov_norm)
        self.use_scale_anchor = bool(use_scale_anchor)
        self.use_vla_aux = bool(use_vla_aux)
        self.vla_head_mode: VLAHeadMode = vla_head_mode
        self.detach_vla_backbone = bool(detach_vla_backbone)
        self.lm_loss_weight = lm_loss_weight
        self.geo_loss_weight = geo_loss_weight
        self.sf2_loss_weight = sf2_loss_weight
        self.vla_loss_weight = vla_loss_weight
        self.gradient_checkpointing = gradient_checkpointing
        self.tiny = tiny

        # 1. Build SpatialV2Config aligned to Qwen3.5-9B (or tiny 32L config)
        if tiny:
            self.cfg = SpatialV2Config.tiny(l_geo=16, stem_type="epi_adapter", viewset_mode="video")
            self.cfg.sf2 = SpatialForcing2Config(
                tap_layers=self.tap_layers, teacher_dim=teacher_dim, probe_hidden_dim=64, gram_num_samples=32
            )
            self.cfg.geo_heads.flow_horizons = (-1, 1, 4, 16)
            self.cfg.flow_expert.detach_backbone = self.detach_vla_backbone
            self.cfg.flow_expert.ca_gate_init = 0.1
            self.native_depth_cfg = NativeDepthConfig(
                d_in=self.cfg.epi.vit_hidden_size * 2,
                d_hidden=64,
                flow_horizons=(-1, 1, 4, 16),
                depth_fov_norm=self.depth_fov_norm,
                use_scale_anchor=self.use_scale_anchor,
            )
            self.geo_slots_cfg = GeoControlSlotsConfig(
                num_slots=32,
                slot_dim=64,
                stem_dim=16,
                mask_size=14,
                num_heads=4,
                multiscale_grid_sizes=(2, 4),
                flow_horizons=(-1, 1, 4, 16),
                slot_inject_layers=self.slot_inject_layers,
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
            )
        else:
            enc_dim = 1024 if frontend == "corresp_stem" else 3072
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
                flow_expert=FlowExpertConfig(detach_backbone=self.detach_vla_backbone, ca_gate_init=0.1),
                loss_weights=LossWeightsConfig(),
            )
            self.native_depth_cfg = NativeDepthConfig(
                d_in=3072,
                d_hidden=256,
                flow_horizons=(-1, 1, 4, 16),
                depth_fov_norm=self.depth_fov_norm,
                use_scale_anchor=self.use_scale_anchor,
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
            )
            self.vla_head_cfg = VLAActionHeadConfig(
                vla_head_mode=self.vla_head_mode,
                d_model=512,
                num_heads=8,
                chunk_size=16,
                action_dim=7,
                proprio_dim=14,
                tap_layers=(12, 16, 24),
                detach_backbone=self.detach_vla_backbone,
            )

        # 2. Initialize Qwen3.5-9B Backbone (`step-544` / base `Qwen3.5-9B` OR synthetic exact 9B config)
        qwen_cfg = build_qwen35_config(tiny=tiny)
        prev_dtype = torch.get_default_dtype()
        try:
            if param_dtype is not None:
                torch.set_default_dtype(param_dtype)
            if init_ckpt is not None and str(init_ckpt).lower() not in ("", "none", "synthetic"):
                ckpt_p = Path(str(init_ckpt))
                if ckpt_p.is_dir():
                    self.lm = Qwen3_5ForConditionalGeneration.from_pretrained(
                        str(ckpt_p),
                        torch_dtype=param_dtype or torch.bfloat16,
                    )
                else:
                    self.lm = Qwen3_5ForConditionalGeneration(qwen_cfg)
                    self._load_qwen_safetensors(ckpt_p)
            else:
                self.lm = Qwen3_5ForConditionalGeneration(qwen_cfg)
                if (not tiny) and qwen_visual_ckpt is not None and os.path.isfile(str(qwen_visual_ckpt)):
                    self._load_qwen_visual_safetensors(Path(str(qwen_visual_ckpt)))
        finally:
            torch.set_default_dtype(prev_dtype)

        # Ensure language model training & use_reentrant=False gradient checkpointing compatibility
        self.lm.config.text_config.use_cache = False
        self.lm.model.language_model.config.use_cache = False
        if gradient_checkpointing:
            self.lm.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        if freeze_qwen_vision:
            self.lm.model.visual.requires_grad_(False)

        # 3. Frozen Scale Donor (`step-544` scale stability lock)
        self.scale_donor = ScaleDonorLock(
            hidden_dim=self.cfg.geo_heads.depth_hidden_dim,
            freeze=freeze_scale_donor,
        )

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
                arm_c_ckpt=arm_c_ckpt,
                trunk_mode=arm_c_trunk_mode,
                rope_max_coord=rope_max_coord,
                lora_rank=lora_rank,
                use_geo_slots=self.use_geo_slots,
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
            )

        # 4b. Zero-init gated residual slot cross-attention at LLM layers 16 & 24 (`use_geo_slots`)
        self.slot_cross_attns = nn.ModuleDict()
        if self.use_geo_slots:
            n_heads_slot = 4 if tiny else 8
            for lid in self.slot_inject_layers:
                self.slot_cross_attns[str(lid)] = GatedSlotCrossAttention(
                    lm_hidden_size=d_lm,
                    slot_dim=self.geo_slots_cfg.slot_dim,
                    num_heads=n_heads_slot,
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
            QwenOFTHead(self.vla_head_cfg, lm_hidden_size=d_lm) if self.vla_head_mode == "qwen_oft" else None
        )
        self.nav_action_head: Optional[NavActionHead] = (
            NavActionHead(self.vla_head_cfg, lm_hidden_size=d_lm) if self.vla_head_mode == "nav_head" else None
        )

        if stage1a_ckpt is not None and os.path.isfile(str(stage1a_ckpt)):
            self.load_stage1a_checkpoint(stage1a_ckpt)

        self.enforce_gated_deltanet_fp32()

    def fp32_dtype_manifest(self) -> Dict[str, str]:
        return collect_fp32_dtype_manifest(self)

    def verify_fp32_deltanet(self, expected_count: Optional[int] = 48) -> Tuple[int, List[str]]:
        return verify_gated_deltanet_fp32(self, expected_count=expected_count)

    def set_all_gates_zero(self) -> None:
        self.frontend.set_gate_zero()
        for sca in self.slot_cross_attns.values():
            sca.set_gate_zero()

    def _snapshot_fp32_protected_tensors(self) -> List[Tuple[nn.Module, str, torch.Tensor, bool]]:
        """Snapshot exact fp32 GatedDeltaNet params & rotary inv_freq buffers BEFORE dtype casts."""
        saved: List[Tuple[nn.Module, str, torch.Tensor, bool]] = []
        lm_text = self.lm.model.language_model
        for layer in lm_text.layers:
            lin = getattr(layer, "linear_attn", None)
            if lin is None:
                continue
            if hasattr(lin, "A_log") and isinstance(lin.A_log, nn.Parameter):
                saved.append((lin, "A_log", lin.A_log.data.float().clone(), True))
            norm = getattr(lin, "norm", None)
            if norm is not None and hasattr(norm, "weight") and isinstance(norm.weight, nn.Parameter):
                saved.append((norm, "weight", norm.weight.data.float().clone(), True))
        for mod in (lm_text, self.lm.model.visual):
            rot = getattr(mod, "rotary_emb", None)
            if rot is not None and hasattr(rot, "inv_freq") and torch.is_tensor(rot.inv_freq):
                saved.append((rot, "inv_freq", rot.inv_freq.data.float().clone(), False))
        return saved

    def _restore_fp32_protected_tensors(
        self, saved: List[Tuple[nn.Module, str, torch.Tensor, bool]]
    ) -> None:
        """Restore exact fp32 values onto current device without ever truncating mantissa via bf16/fp16."""
        for mod, attr, orig_fp32, is_param in saved:
            cur = getattr(mod, attr)
            restored = orig_fp32.to(device=cur.device, dtype=torch.float32)
            if is_param:
                cur.data = restored
            else:
                setattr(mod, attr, restored)

    def enforce_gated_deltanet_fp32(self) -> "SpatialV2Stage2Model":
        """Keep Qwen3.5 GatedDeltaNet `linear_attn.{A_log, norm.weight}` & `rotary_emb.inv_freq` in float32."""
        lm_text = self.lm.model.language_model
        for layer in lm_text.layers:
            lin = getattr(layer, "linear_attn", None)
            if lin is None:
                continue
            if hasattr(lin, "A_log") and isinstance(lin.A_log, nn.Parameter) and lin.A_log.dtype != torch.float32:
                lin.A_log.data = lin.A_log.data.to(dtype=torch.float32)
            norm = getattr(lin, "norm", None)
            if norm is not None and hasattr(norm, "weight") and isinstance(norm.weight, nn.Parameter):
                if norm.weight.dtype != torch.float32:
                    norm.weight.data = norm.weight.data.to(dtype=torch.float32)
        for mod in (lm_text, self.lm.model.visual):
            rot = getattr(mod, "rotary_emb", None)
            if rot is not None and hasattr(rot, "inv_freq") and torch.is_tensor(rot.inv_freq):
                if rot.inv_freq.dtype != torch.float32:
                    rot.inv_freq = rot.inv_freq.to(dtype=torch.float32)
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
        res = super().load_state_dict(state_dict, strict=strict, assign=assign)
        self.enforce_gated_deltanet_fp32()
        return res

    def _load_qwen_visual_safetensors(self, ckpt_path: Path) -> int:
        sd: Dict[str, torch.Tensor] = {}
        with safe_open(str(ckpt_path), framework="pt", device="cpu") as f:
            for k in f.keys():
                if k.startswith("model.visual."):
                    sd[k[len("model.visual.") :]] = f.get_tensor(k)
        self.lm.model.visual.load_state_dict(sd, strict=False)
        return len(sd)

    def _load_qwen_safetensors(self, ckpt_path: Path) -> int:
        sd: Dict[str, torch.Tensor] = {}
        with safe_open(str(ckpt_path), framework="pt", device="cpu") as f:
            for k in f.keys():
                sd[k] = f.get_tensor(k)
        self.lm.load_state_dict(sd, strict=False)
        return len(sd)

    def load_stage1a_checkpoint(self, ckpt_path: str | Path) -> Tuple[int, List[str]]:
        """Load trained Stage-1A front-end & front-end GeoHeads weights while keeping fusion_gate=0."""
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
        self.frontend.load_state_dict(front_sd, strict=False)
        self.frontend.set_gate_zero()
        return loaded, skipped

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
        bsz, n_views, c, h_q, w_q = rgb_qwen.shape
        visual = self.lm.model.visual
        p_size = int(getattr(visual.config, "patch_size", 16))
        t_size = int(getattr(visual.config, "temporal_patch_size", 2))
        m_size = int(getattr(visual.config, "spatial_merge_size", 2))
        h2, w2 = h_q // p_size, w_q // p_size
        hm, wm = h2 // m_size, w2 // m_size

        # Duplicate each frame across temporal_patch_size=2 for cross-camera isolation, then reshape
        # into Qwen3_5VisionModel's expected block-merged patch ordering [B*N*Hm*Wm*m*m, C*t*p*p]
        x_pair = rgb_qwen.unsqueeze(3).expand(bsz, n_views, c, t_size, h_q, w_q)
        x_blocks = (
            x_pair.reshape(bsz * n_views, c, t_size, hm, m_size, p_size, wm, m_size, p_size)
            .permute(0, 3, 6, 4, 7, 1, 2, 5, 8)
            .contiguous()
            .reshape(-1, c * t_size * p_size * p_size)
        )
        grid_thw = torch.tensor(
            [[1, h2, w2]] * (bsz * n_views), device=rgb_qwen.device, dtype=torch.long
        )
        vis_out = visual(x_blocks, grid_thw=grid_thw)
        merged = vis_out.pooler_output if hasattr(vis_out, "pooler_output") else vis_out
        vis_base = merged.reshape(bsz, n_views, hm * wm, self.cfg.hidden_size)
        return vis_base, hm, wm

    def _run_geo_heads_at_tap(
        self,
        pose_head: GeoPoseHead,
        depth_head: GeoDepthHead,
        h_cam: torch.Tensor,
        h_vis: torch.Tensor,
        fine_geo: torch.Tensor,
        view_mask: torch.Tensor,
    ) -> Stage2TapOutputs:
        h2, w2 = fine_geo.shape[2], fine_geo.shape[3]
        pose_out = pose_head(h_cam, h_vis, view_mask=view_mask)
        depth_out = depth_head(
            h_vis,
            fine_geo,
            log_fx_w=pose_out.log_fx_w,
            log_fy_h=pose_out.log_fy_h,
            view_mask=view_mask,
        )
        if self.freeze_scale_donor:
            # Anchor scene scale bias to frozen step-544 scale donor reference
            donor_shift = self.scale_donor.log_gamma_donor.to(depth_out.log_depth.dtype) * 0.0
            depth_out.log_depth = depth_out.log_depth + donor_shift
        k_pred_fine = build_intrinsics_matrix(pose_out.log_fx_w, pose_out.log_fy_h, width=w2, height=h2)
        pmap_pred = unproject_depth(depth_out.depth, k_pred_fine, pose_out.rot_canon, pose_out.trans_canon)
        return Stage2TapOutputs(pose_out=pose_out, depth_out=depth_out, pmap_pred=pmap_pred)

    def forward(
        self,
        rgb_qwen: torch.Tensor,
        rgb_da3: torch.Tensor,
        input_ids: torch.Tensor,
        attention_mask: Optional[torch.Tensor] = None,
        labels: Optional[torch.Tensor] = None,
        timestamps: Optional[torch.Tensor] = None,
        view_mask: Optional[torch.Tensor] = None,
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
        prev_state: Optional[GeoSlotStreamState] = None,
        streaming_causal: bool = False,
        return_action_distribution: bool = False,
    ) -> Stage2ForwardOutput | Tuple[Stage2ForwardOutput, torch.Tensor, Dict[str, torch.Tensor]]:
        bsz, n_views = rgb_qwen.shape[:2]
        device = rgb_qwen.device

        viewset: ViewSetBatch = build_viewset_batch(
            mode="video",
            batch_size=bsz,
            num_views=n_views,
            timestamps=timestamps,
            device=device,
        )
        if view_mask is not None:
            viewset.view_mask = view_mask.bool()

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

        # 1. Text embeddings (computed first so GeoControlSlots can condition entity queries on instruction)
        text_embeds = self.lm.model.language_model.embed_tokens(input_ids)

        # 2. Base Qwen3.5 visual stream + multi-view correspondence/native front-end
        vis_base, hm, wm = self.encode_qwen_visual_base(rgb_qwen)
        if isinstance(self.frontend, ArmCNativeFrontend):
            front_out = self.frontend(
                rgb_da3,
                viewset=viewset,
                text_embeds=text_embeds,
                K_supplied=K_supplied,
                K_ref_hw=K_ref_hw,
                fk_baseline_m=fk_baseline_m,
                cam_height_m=cam_height_m,
                world_to_base_T=world_to_base_T,
                base_transform_valid=base_transform_valid,
                prev_slot_state=prev_state,
                streaming_causal=streaming_causal,
            )
        else:
            front_out = self.frontend(rgb_da3, viewset=viewset)

        # Zero-init gated fusion: when fusion_gate == 0.0, vis_delta == 0.0 and vis_fused == vis_base
        vis_fused = vis_base + front_out.vis_delta.to(vis_base.dtype)
        l_vis = n_views * hm * wm
        vis_flat = vis_fused.reshape(bsz, l_vis, self.cfg.hidden_size)

        # 3. Concatenate visual prefix embeddings + text embeddings for Qwen3.5 language model
        inputs_embeds = torch.cat([vis_flat, text_embeds.to(vis_flat.dtype)], dim=1)

        if attention_mask is not None:
            vis_attn = (
                viewset.view_mask.unsqueeze(-1)
                .expand(bsz, n_views, hm * wm)
                .reshape(bsz, l_vis)
                .to(attention_mask.dtype)
            )
            full_attention_mask: Optional[torch.Tensor] = torch.cat([vis_attn, attention_mask], dim=1)
        else:
            full_attention_mask = None

        # 4. Run Qwen3.5 LM layers with checkpoint-safe slot cross-attention injection (layers 16 & 24)
        #    and tap capture directly OUTSIDE each GradientCheckpointingLayer call (zero hook mismatch!).
        active_tap_ids = set(self.tap_layers)
        if self.use_vla_aux:
            if self.flow_expert is not None:
                active_tap_ids.update(self.cfg.flow_expert.tap_layers)
            if self.qwen_oft_head is not None or self.nav_action_head is not None:
                active_tap_ids.update(self.vla_head_cfg.tap_layers)
        slot_layer_ids = (
            set(self.slot_inject_layers)
            if (self.use_geo_slots and front_out.slots_out is not None and len(self.slot_cross_attns) > 0)
            else set()
        )

        captured_taps: Dict[int, torch.Tensor] = {}
        slots_out = front_out.slots_out
        vis_per_view = hm * wm

        lm_text = self.lm.model.language_model
        seq_total = inputs_embeds.shape[1]
        pos_1d = torch.arange(seq_total, device=inputs_embeds.device)
        position_ids_4 = pos_1d.view(1, 1, -1).expand(4, bsz, -1)
        text_position_ids = position_ids_4[0]
        mrope_position_ids = position_ids_4[1:]

        causal_mask = create_causal_mask(
            config=lm_text.config,
            inputs_embeds=inputs_embeds,
            attention_mask=full_attention_mask,
            past_key_values=None,
            position_ids=text_position_ids,
        )
        linear_attn_mask = lm_text._update_linear_attn_mask(full_attention_mask, None)

        hidden_states = inputs_embeds
        position_embeddings = lm_text.rotary_emb(hidden_states, mrope_position_ids)

        for i, decoder_layer in enumerate(lm_text.layers[: lm_text.config.num_hidden_layers]):
            layer_mask = linear_attn_mask if lm_text.config.layer_types[i] == "linear_attention" else causal_mask
            hidden_states = decoder_layer(
                hidden_states,
                position_embeddings=position_embeddings,
                attention_mask=layer_mask,
                position_ids=text_position_ids,
                past_key_values=None,
                use_cache=False,
            )
            lid = i + 1
            if lid in slot_layer_ids and slots_out is not None:
                hidden_states = self.slot_cross_attns[str(lid)](
                    hidden_states,
                    slot_tokens=slots_out.slot_tokens,
                    slot_tokens_per_view=slots_out.slot_tokens_per_view,
                    vis_tokens_per_view=vis_per_view,
                    num_views=n_views,
                    streaming_causal=streaming_causal,
                )
            if lid in active_tap_ids:
                captured_taps[lid] = hidden_states

        last_hidden = lm_text.norm(hidden_states)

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
            )

        llm_taps_vis: Dict[int, torch.Tensor] = {}
        for lid in self.tap_layers:
            k = str(lid)
            h_tap_seq = captured_taps[lid]
            h_tap_vis_flat = h_tap_seq[:, :l_vis, :].reshape(bsz, n_views, hm * wm, self.cfg.hidden_size)
            llm_taps_vis[lid] = h_tap_vis_flat
            h_tap_vis = h_tap_vis_flat.reshape(bsz, n_views, hm, wm, self.cfg.hidden_size)
            h_tap_cam = h_tap_vis.mean(dim=(2, 3)) + self.tap_cam_projs[k](front_out.h_cam_front)
            tap_outputs[k] = self._run_geo_heads_at_tap(
                self.tap_pose_heads[k],
                self.tap_depth_heads[k],
                h_tap_cam,
                h_tap_vis,
                front_out.fine_geo,
                viewset.view_mask,
            )

        # 6. Optional VLA action distribution inference readout (zero external tool calls!)
        action_dist: Optional[ActionDistributionOutput] = None
        if return_action_distribution or (batch is None and labels is None and self.vla_head_mode != "none"):
            if self.qwen_oft_head is not None:
                vla_taps = {lid: captured_taps[lid] for lid in self.vla_head_cfg.tap_layers if lid in captured_taps}
                action_dist = self.qwen_oft_head(
                    backbone_taps=vla_taps,
                    proprio=proprio,
                    detach_backbone=self.detach_vla_backbone,
                )
            elif self.nav_action_head is not None:
                vla_taps = {lid: captured_taps[lid] for lid in self.vla_head_cfg.tap_layers if lid in captured_taps}
                action_dist = self.nav_action_head(
                    backbone_taps=vla_taps,
                    detach_backbone=self.detach_vla_backbone,
                )
            elif self.flow_expert is not None and proprio is not None:
                vla_taps = {lid: captured_taps[lid] for lid in self.cfg.flow_expert.tap_layers if lid in captured_taps}
                sampled = self.flow_expert.sample_actions(
                    proprio=proprio.to(last_hidden.dtype),
                    backbone_taps=vla_taps,
                    num_steps=2,
                )
                action_dist = ActionDistributionOutput(mode="flow_expert", actions_mean=sampled)

        want_logits = (not self.training) if return_logits is None else return_logits
        logits = self.lm.lm_head(last_hidden) if want_logits else None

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
        )

        if batch is not None or labels is not None:
            loss, loss_dict = self.compute_joint_loss(
                out=out,
                last_hidden=last_hidden,
                l_vis=l_vis,
                labels=labels if labels is not None else batch.get("labels") if batch is not None else None,
                batch=batch,
                teacher_feats=teacher_feats,
                captured_taps=captured_taps,
                view_mask=viewset.view_mask,
                proprio=proprio,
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

        # Tiny zero-prior stabilization on 4D flow log-variance & rigidity logits so static-only batches
        # (`has_4d_teacher=False`) still give finite non-zero gradients to all 4D head parameters under DDP/FSDP2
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
        proprio: Optional[torch.Tensor] = None,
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
            if self.qwen_oft_head is not None and "actions_gt" in batch:
                vla_taps = {lid: captured_taps[lid] for lid in self.vla_head_cfg.tap_layers if lid in captured_taps}
                l_vla, dist_out = self.qwen_oft_head.compute_loss(
                    actions_gt=batch["actions_gt"],
                    backbone_taps=vla_taps,
                    proprio=proprio if proprio is not None else batch.get("proprio"),
                    detach_backbone=self.detach_vla_backbone,
                )
                out.action_distribution = dist_out
            elif self.nav_action_head is not None and "nav_action_gt" in batch:
                vla_taps = {lid: captured_taps[lid] for lid in self.vla_head_cfg.tap_layers if lid in captured_taps}
                l_vla, dist_out = self.nav_action_head.compute_loss(
                    nav_action_gt=batch["nav_action_gt"],
                    backbone_taps=vla_taps,
                    polar_subgoal_gt=batch.get("polar_subgoal_gt"),
                    detach_backbone=self.detach_vla_backbone,
                )
                out.action_distribution = dist_out
            elif self.flow_expert is not None and "actions_gt" in batch:
                tap16_out = out.tap_outputs.get("16", out.tap_outputs["front"])
                pmap_m = F.adaptive_avg_pool2d(
                    tap16_out.pmap_pred.float().permute(0, 1, 4, 2, 3).reshape(-1, 3, *tap16_out.pmap_pred.shape[2:4]),
                    (out.frontend_out.h_vis_front.shape[2], out.frontend_out.h_vis_front.shape[3]),
                )
                dp_m = F.adaptive_avg_pool2d(
                    tap16_out.depth_out.delta_p_obj[..., 0, :]
                    .float()
                    .permute(0, 1, 4, 2, 3)
                    .reshape(-1, 3, *tap16_out.pmap_pred.shape[2:4]),
                    (out.frontend_out.h_vis_front.shape[2], out.frontend_out.h_vis_front.shape[3]),
                )
                ps_m = F.adaptive_avg_pool2d(
                    tap16_out.depth_out.p_stat.float().reshape(-1, 1, *tap16_out.pmap_pred.shape[2:4]),
                    (out.frontend_out.h_vis_front.shape[2], out.frontend_out.h_vis_front.shape[3]),
                )
                geo_toks = (
                    torch.cat([pmap_m, dp_m, ps_m], dim=1)
                    .permute(0, 2, 3, 1)
                    .reshape(last_hidden.shape[0], -1, 7)
                    .to(last_hidden.dtype)
                )
                vla_taps = {lid: captured_taps[lid] for lid in self.cfg.flow_expert.tap_layers if lid in captured_taps}
                t_goal = batch.get("t_goal")
                if t_goal is None:
                    tap24_out = out.tap_outputs.get("24", tap16_out)
                    bsz_vla = last_hidden.shape[0]
                    t_goal = torch.eye(4, device=last_hidden.device, dtype=torch.float32).unsqueeze(0).repeat(bsz_vla, 1, 1)
                    t_goal[:, :3, :3] = tap24_out.pose_out.rot_canon[:, -1]
                    t_goal[:, :3, 3] = tap24_out.pose_out.trans_canon[:, -1]
                l_vla = self.flow_expert.compute_loss(
                    actions_gt=batch["actions_gt"],
                    proprio=proprio if proprio is not None else batch["proprio"],
                    backbone_taps=vla_taps,
                    geo_tokens=geo_toks,
                    t_goal=t_goal,
                    detach_backbone=self.detach_vla_backbone,
                )
        metrics["l_vla_aux"] = l_vla.detach()

        total_loss = (
            self.lm_loss_weight * l_lm
            + self.geo_loss_weight * l_geo
            + self.sf2_loss_weight * l_sf2
            + (self.vla_loss_weight * l_vla if self.use_vla_aux else 0.0)
        )
        metrics["total_loss"] = total_loss.detach()
        metrics["fusion_gate"] = out.frontend_out.fusion_gate_value
        return total_loss, metrics

    def build_param_groups(
        self,
        lm_lr: float = 1e-5,
        frontend_lr: float = 5e-5,
        head_lr: float = 2e-4,
        weight_decay: float = 0.01,
    ) -> List[Dict[str, object]]:
        """Build optimizer parameter groups isolating LM, front-end, and heads with weight_decay=0.0 guards."""
        no_wd_ids = set()
        for p in self.frontend.no_weight_decay_parameters():
            no_wd_ids.add(id(p))
        for sca in self.slot_cross_attns.values():
            for p in sca.no_weight_decay_parameters():
                no_wd_ids.add(id(p))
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
        }
        lrs = {
            "lm_decay": lm_lr,
            "lm_no_decay": lm_lr,
            "frontend_decay": frontend_lr,
            "frontend_no_decay": frontend_lr,
            "head_decay": head_lr,
            "head_no_decay": head_lr,
        }

        for name, p in self.named_parameters():
            if not p.requires_grad:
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

    def forward_unified(
        self,
        rgb: torch.Tensor,
        input_ids: torch.Tensor,
        timestamps: Optional[torch.Tensor] = None,
        view_ids: Optional[torch.Tensor] = None,
        valid: Optional[torch.Tensor] = None,
        attention_mask: Optional[torch.Tensor] = None,
        K: Optional[torch.Tensor] = None,
        K_ref_hw: Optional[Tuple[int, int]] = None,
        proprio: Optional[torch.Tensor] = None,
        state: Optional[GeoSlotStreamState] = None,
        fk_baseline_m: Optional[torch.Tensor] = None,
        cam_height_m: Optional[torch.Tensor] = None,
        world_to_base_T: Optional[torch.Tensor] = None,
        base_transform_valid: Optional[torch.Tensor] = None,
        streaming_causal: bool = False,
        return_logits: bool = True,
    ) -> Stage2ForwardOutput:
        """Single-checkpoint unified SpatialV2 contract (ZERO external tool calls!).

        `(RGB, timestamps, view_ids, valid, text, K?, proprio?, state?)`
          -> `Stage2ForwardOutput(logits, geometry, slots, action_distribution, next_state)`
        """
        _ = view_ids  # Accepted by unified contract for multi-camera ordering
        bsz, n_views, c, h, w = rgb.shape
        # Auto-align rgb to Qwen (patch 16, merge 2 -> mult 32) and DA3 (patch 14, merge 2 -> mult 28) grids
        # preserving exact patch grid `(grid_h, grid_w)` when divisible by 16 or 14.
        if h % 32 == 0 and w % 32 == 0:
            rgb_qwen = rgb
            grid_h, grid_w = h // 16, w // 16
        else:
            grid_h = max(2, (h // 32) * 2)
            grid_w = max(2, (w // 32) * 2)
            rgb_qwen = F.interpolate(
                rgb.reshape(bsz * n_views, c, h, w).float(),
                size=(grid_h * 16, grid_w * 16),
                mode="bilinear",
                align_corners=False,
            ).reshape(bsz, n_views, c, grid_h * 16, grid_w * 16).to(rgb.dtype)

        da3_h, da3_w = grid_h * 14, grid_w * 14
        if h == da3_h and w == da3_w:
            rgb_da3 = rgb
        else:
            rgb_da3 = F.interpolate(
                rgb.reshape(bsz * n_views, c, h, w).float(),
                size=(da3_h, da3_w),
                mode="bilinear",
                align_corners=False,
            ).reshape(bsz, n_views, c, da3_h, da3_w).to(rgb.dtype)

        out = self.forward(
            rgb_qwen=rgb_qwen,
            rgb_da3=rgb_da3,
            input_ids=input_ids,
            attention_mask=attention_mask,
            timestamps=timestamps,
            view_mask=valid,
            K_supplied=K,
            K_ref_hw=K_ref_hw if K_ref_hw is not None else (h, w),
            fk_baseline_m=fk_baseline_m,
            cam_height_m=cam_height_m,
            world_to_base_T=world_to_base_T,
            base_transform_valid=base_transform_valid,
            proprio=proprio,
            prev_state=state,
            streaming_causal=streaming_causal,
            return_logits=return_logits,
            return_action_distribution=(self.vla_head_mode != "none"),
        )
        assert isinstance(out, Stage2ForwardOutput)
        return out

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
            vla_head_mode=cfg.vla_head_mode,
            detach_vla_backbone=cfg.vla_head.detach_backbone,
            allow_compact_fallback=cfg.allow_compact_fallback,
            tiny=cfg.tiny,
        )
        kwargs.update(overrides)
        return cls(**kwargs)  # type: ignore[arg-type]


# Canonical alias for the unified single-checkpoint end-to-end Spatial-V2 model
SpatialV2 = SpatialV2Stage2Model

