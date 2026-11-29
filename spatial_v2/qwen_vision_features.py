"""Shared single-pass Qwen3.5 vision feature tap & in-place tail LoRA (Spatial-V2 v1.0).

Design invariants (bs4_spatial_v2_v1_codex.md Part 1):
  - ONE shared `Qwen3_5VisionModel` backbone and `merger`; NEVER duplicates ViT blocks.
  - When `capture_taps=False` (legacy mode): registers ZERO hooks and executes ZERO auxiliary
    tensor ops, remaining bitwise identical to unmodified `Qwen3_5VisionModel`.
  - When `capture_taps=True`: executes `visual(x_blocks, grid_thw=grid_thw)` ONCE, capturing
    `x17` (`blocks[mid_idx]`) via a temporary hook (removed in `finally:`) and computing
    `x26norm = visual.merger.norm(vis_out.last_hidden_state)` while unblocking Qwen's 2x2
    merge ordering back into raster `[B, N, H2, W2, D_vis]` with EXACT `0.0` numerical diff
    on the merged visual tokens vs unmodified `Qwen3_5VisionModel`.
  - In-place `QwenVisionLoRALinear` (`B=0` exact step-0 identity!) wraps `blocks[start:end]`
    (`attn.{qkv, proj}`, `mlp.{linear_fc1, linear_fc2}`) + `merger.{linear_fc1, linear_fc2}`
    BEFORE FSDP2 wrapping, matching `base.weight.dtype` for uniform FSDP2 parameter groups.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

from .config import VisionLoRAConfig


@dataclass
class QwenVisionFeaturesOutput:
    """Outputs from a single shared pass of `Qwen3_5VisionModel`."""

    vis_base: torch.Tensor                  # [B, N, Hm*Wm, D_lm] normal merged Qwen visual tokens
    merged_hw: Tuple[int, int]              # (Hm, Wm)
    grid_hw: Tuple[int, int]                # (H2, W2) pre-merge patch grid
    x17: Optional[torch.Tensor] = None      # [B, N, H2, W2, D_vis] mid-layer pre-merge raster features
    x26norm: Optional[torch.Tensor] = None  # [B, N, H2, W2, D_vis] merger.norm(last_block) raster features


class QwenVisionLoRALinear(nn.Module):
    """In-place rank-r LoRA adapter initialized with `B=0` for exact step-0 identity.

    Preserves uniform parameter dtype with `base` so FSDP2 (`fully_shard`) wraps enclosing
    `Qwen3_5VisionBlock` modules cleanly with zero mixed-dtype parameter group violations.
    """

    def __init__(
        self,
        base: nn.Linear,
        rank: int = 16,
        alpha: float = 32.0,
        freeze_base: bool = False,
    ) -> None:
        super().__init__()
        self.base = base
        if freeze_base:
            for p in self.base.parameters():
                p.requires_grad_(False)
        self.rank = int(rank)
        self.alpha = float(alpha)
        self.scale = float(alpha) / float(max(self.rank, 1))
        self.lora_a = nn.Linear(
            base.in_features,
            self.rank,
            bias=False,
            device=base.weight.device,
            dtype=base.weight.dtype,
        )
        self.lora_b = nn.Linear(
            self.rank,
            base.out_features,
            bias=False,
            device=base.weight.device,
            dtype=base.weight.dtype,
        )
        nn.init.kaiming_uniform_(self.lora_a.weight, a=math.sqrt(5))
        nn.init.zeros_(self.lora_b.weight)

    @property
    def in_features(self) -> int:
        return self.base.in_features

    @property
    def out_features(self) -> int:
        return self.base.out_features

    @property
    def weight(self) -> torch.Tensor:
        return self.base.weight

    @property
    def bias(self) -> Optional[torch.Tensor]:
        return self.base.bias

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        out = self.base(x)
        delta = self.lora_b(self.lora_a(x.to(self.lora_a.weight.dtype)))
        return out + (delta * self.scale).to(out.dtype)


def install_qwen_vision_lora(
    visual: nn.Module,
    cfg: VisionLoRAConfig,
) -> Dict[str, object]:
    """Install in-place LoRA adapters on `visual.blocks[start:end]` and `visual.merger` BEFORE FSDP2 wrapping.

    Automatically adapts `(start_block, end_block)` to `len(visual.blocks)` for tiny configs
    (e.g., 4-block tiny Qwen wraps `[2, 4)` when `start_block=25, end_block=27`).
    """
    if not cfg.enabled:
        return {"enabled": False, "wrapped_linears": 0, "block_indices": []}

    blocks = getattr(visual, "blocks", None)
    if blocks is None or len(blocks) == 0:
        raise RuntimeError("install_qwen_vision_lora requires `visual.blocks` with at least 1 block.")

    depth = len(blocks)
    if cfg.end_block <= depth and cfg.start_block < cfg.end_block:
        start_idx = max(0, int(cfg.start_block))
        end_idx = int(cfg.end_block)
    else:
        span = max(1, int(cfg.end_block) - int(cfg.start_block))
        start_idx = max(0, depth - span)
        end_idx = depth

    if cfg.freeze_base_vision:
        visual.requires_grad_(False)

    wrapped_names: List[str] = []

    def _wrap_attr(parent: nn.Module, attr: str, full_name: str) -> None:
        mod = getattr(parent, attr, None)
        if isinstance(mod, QwenVisionLoRALinear):
            return
        if isinstance(mod, nn.Linear):
            setattr(
                parent,
                attr,
                QwenVisionLoRALinear(
                    mod,
                    rank=cfg.rank,
                    alpha=cfg.alpha,
                    freeze_base=cfg.freeze_base_vision,
                ),
            )
            wrapped_names.append(full_name)

    for idx in range(start_idx, end_idx):
        blk = blocks[idx]
        if hasattr(blk, "attn"):
            _wrap_attr(blk.attn, "qkv", f"blocks.{idx}.attn.qkv")
            _wrap_attr(blk.attn, "proj", f"blocks.{idx}.attn.proj")
        if hasattr(blk, "mlp"):
            _wrap_attr(blk.mlp, "linear_fc1", f"blocks.{idx}.mlp.linear_fc1")
            _wrap_attr(blk.mlp, "linear_fc2", f"blocks.{idx}.mlp.linear_fc2")

    if cfg.include_merger and hasattr(visual, "merger"):
        merger = visual.merger
        _wrap_attr(merger, "linear_fc1", "merger.linear_fc1")
        _wrap_attr(merger, "linear_fc2", "merger.linear_fc2")

    return {
        "enabled": True,
        "wrapped_linears": len(wrapped_names),
        "block_indices": list(range(start_idx, end_idx)),
        "wrapped_names": wrapped_names,
    }


def _unblock_qwen_premerge_tokens(
    flat_tokens: torch.Tensor,
    bsz: int,
    n_views: int,
    hm: int,
    wm: int,
    m_size: int,
) -> torch.Tensor:
    """Convert Qwen3.5 block-merged token order `[B*N*Hm*Wm*m*m, D]` -> raster `[B, N, H2, W2, D]`."""
    d_vis = flat_tokens.shape[-1]
    h2, w2 = hm * m_size, wm * m_size
    return (
        flat_tokens.reshape(bsz, n_views, hm, wm, m_size, m_size, d_vis)
        .permute(0, 1, 2, 4, 3, 5, 6)
        .contiguous()
        .reshape(bsz, n_views, h2, w2, d_vis)
    )


def extract_qwen_vision_features(
    visual: nn.Module,
    rgb_qwen: torch.Tensor,
    lm_hidden_size: int,
    *,
    capture_taps: bool = False,
    mid_block_idx: int = 17,
) -> QwenVisionFeaturesOutput:
    """Run Qwen3.5 ViT + 2x2 merger ONCE with single-frame `temporal_patch=2` isolation.

    - `capture_taps=False`: exact legacy call with ZERO hooks and ZERO extra ops.
    - `capture_taps=True`: captures `x17` (`blocks[mid_idx]`) and `x26norm` (`merger.norm(last_hidden_state)`)
      in the exact same forward pass, returning `[B, N, H2, W2, D_vis]` raster tensors while keeping
      `vis_base` bitwise identical (`0.0` diff) to unmodified `Qwen3_5VisionModel`!
    """
    bsz, n_views, c, h_q, w_q = rgb_qwen.shape
    p_size = int(getattr(visual.config, "patch_size", 16))
    t_size = int(getattr(visual.config, "temporal_patch_size", 2))
    m_size = int(getattr(visual.config, "spatial_merge_size", 2))
    h2, w2 = h_q // p_size, w_q // p_size
    hm, wm = h2 // m_size, w2 // m_size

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
    if hasattr(visual, "patch_embed") and hasattr(visual.patch_embed, "proj"):
        x_blocks = x_blocks.to(dtype=visual.patch_embed.proj.weight.dtype)

    if not capture_taps:
        vis_out = visual(x_blocks, grid_thw=grid_thw)
        merged = vis_out.pooler_output if hasattr(vis_out, "pooler_output") else vis_out
        vis_base = merged.reshape(bsz, n_views, hm * wm, lm_hidden_size)
        return QwenVisionFeaturesOutput(
            vis_base=vis_base,
            merged_hw=(hm, wm),
            grid_hw=(h2, w2),
        )

    blocks = getattr(visual, "blocks", None)
    captured_mid: List[torch.Tensor] = []
    handle = None
    if blocks is not None and len(blocks) > 0:
        eff_mid = min(max(0, int(mid_block_idx)), len(blocks) - 1)

        def _mid_hook(_mod: nn.Module, _inp: Tuple[object, ...], out: object) -> None:
            t = out[0] if isinstance(out, tuple) else out
            if torch.is_tensor(t):
                captured_mid.append(t)

        handle = blocks[eff_mid].register_forward_hook(_mid_hook)

    try:
        vis_out = visual(x_blocks, grid_thw=grid_thw)
    finally:
        if handle is not None:
            handle.remove()

    merged = vis_out.pooler_output if hasattr(vis_out, "pooler_output") else vis_out
    last_pre = vis_out.last_hidden_state if hasattr(vis_out, "last_hidden_state") else None
    vis_base = merged.reshape(bsz, n_views, hm * wm, lm_hidden_size)

    x17_raster: Optional[torch.Tensor] = None
    if captured_mid:
        x17_raster = _unblock_qwen_premerge_tokens(captured_mid[-1], bsz, n_views, hm, wm, m_size)

    x26norm_raster: Optional[torch.Tensor] = None
    if last_pre is not None:
        merger = getattr(visual, "merger", None)
        if merger is not None and hasattr(merger, "norm") and not bool(getattr(merger, "use_postshuffle_norm", False)):
            last_norm = merger.norm(last_pre)
        else:
            last_norm = last_pre
        x26norm_raster = _unblock_qwen_premerge_tokens(last_norm, bsz, n_views, hm, wm, m_size)

    return QwenVisionFeaturesOutput(
        vis_base=vis_base,
        merged_hw=(hm, wm),
        grid_hw=(h2, w2),
        x17=x17_raster,
        x26norm=x26norm_raster,
    )
