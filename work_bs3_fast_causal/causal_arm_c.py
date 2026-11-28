"""Fast-Causal Arm C: Single-Pass Causal-Masked Global Attention, Bounded KV Cache & 2x2 Token Pooler.

Read-only wrapper around `spatial_v2.arm_c_loader.ArmCPretrainedTrunk` (zero edits to `spatial_v2/`):
  1. Single-pass block-causal global attention (`O(W)` forward instead of `O(W^2)` prefix-recompute in
     `_causal_global_step`) for parallel causal training & evaluation.
  2. Incremental bounded per-layer KV cache (`ArmCKVCache`, `max_cache_views=8`, sliding FIFO eviction)
     over all 14 global alternating-attention blocks (`blocks[13, 15, ..., 39]`) for single-step `N=1`
     navigation and `N=2` manipulation streaming inference.
  3. Optional lightweight differentiable 2x2 spatial token pooler (`DifferentiableTokenPooler2x2`) before
     global blocks `13..39` (401 -> 101 tokens/view, 16x fewer global-attention pairs, 4x smaller KV cache)
     with full-resolution `20x20` local skip preservation (`HighResSkipUnpooler`) for `DualDPT`,
     `NativeMetricDepthHead`, and `GeoControlSlots`.
  4. Optional mergeable LoRA on mid blocks `13..35` (`add_mid_block_lora` / `merge_mid_block_lora`) for
     zero-inference-overhead sparse-view distillation.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Literal, Optional, Sequence, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.checkpoint import checkpoint

from spatial_v2 import arm_c_loader as _arm_c_loader
from spatial_v2.arm_c_loader import (
    DEFAULT_DA3_DIR,
    DEFAULT_DA3_SRC,
    ArmCLoRALinear,
    ArmCPretrainedTrunk,
    ArmCTrunkOutput,
    ensure_da3_importable,
)


def build_arm_c_trunk_safe(**kwargs) -> ArmCPretrainedTrunk:
    """Construct `ArmCPretrainedTrunk` safely even during concurrent `spatial_v2` refactors.

    Never edits `spatial_v2/`. If `spatial_v2.arm_c_loader.build_da3_anyview_from_config` hits
    OmegaConf `ConfigTypeError` (passing `cam_enc=None` into `DepthAnything3Net.__init__`),
    temporarily constructs the exact same `da3` / `da3_metric` modules from DA3's official YAML
    in-memory during `__init__` and restores the module attribute immediately.
    """
    try:
        return ArmCPretrainedTrunk(**kwargs)
    except Exception as exc:
        if "NoneType" not in str(exc) and "ConfigTypeError" not in type(exc).__name__:
            raise
        ensure_da3_importable()
        from depth_anything_3.cfg import create_object, load_config

        yaml_path = Path(DEFAULT_DA3_SRC) / "depth_anything_3" / "configs" / "da3nested-giant-large.yaml"

        def _build_anyview(_arch_cfg=None):
            nested = create_object(load_config(str(yaml_path)))
            da3 = nested.da3
            da3.cam_enc = None
            da3.gs_head = None
            return da3

        def _build_metric(_arch_cfg=None):
            nested = create_object(load_config(str(yaml_path)))
            return nested.da3_metric

        orig_any = getattr(_arm_c_loader, "build_da3_anyview_from_config", None)
        orig_met = getattr(_arm_c_loader, "build_da3_metric_from_config", None)
        try:
            if orig_any is not None:
                _arm_c_loader.build_da3_anyview_from_config = _build_anyview
            if orig_met is not None:
                _arm_c_loader.build_da3_metric_from_config = _build_metric
            return ArmCPretrainedTrunk(**kwargs)
        finally:
            if orig_any is not None:
                _arm_c_loader.build_da3_anyview_from_config = orig_any
            if orig_met is not None:
                _arm_c_loader.build_da3_metric_from_config = orig_met

GLOBAL_BLOCK_INDICES: Tuple[int, ...] = tuple(range(13, 40, 2))  # 14 global blocks: 13, 15, ..., 39
OUT_TAP_INDICES: Tuple[int, ...] = (19, 27, 33, 39)


@dataclass
class ArmCKVCache:
    """Bounded per-layer KV cache over DA3's 14 global attention blocks with sliding FIFO eviction.

    Each entry `layer_kvs[layer_idx]` stores `(k, v)` of shape `[B, num_heads, N_cached, T_view, head_dim]`,
    where `k` is post-`k_norm` and post-`rope(pos_nodiff)` (invariant to view index `s`).
    """

    max_cache_views: int = 8
    pooled_global: bool = False
    layer_kvs: Dict[int, Tuple[torch.Tensor, torch.Tensor]] = field(default_factory=dict)
    total_views_seen: int = 0

    def reset(self) -> None:
        """Clean episode reset: drops all cached KVs and resets view counter."""
        self.layer_kvs.clear()
        self.total_views_seen = 0

    @property
    def num_cached_views(self) -> int:
        if not self.layer_kvs:
            return 0
        first_k = next(iter(self.layer_kvs.values()))[0]
        return int(first_k.shape[2])

    def append_and_evict(
        self,
        layer_idx: int,
        k_new: torch.Tensor,
        v_new: torch.Tensor,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """Append `[B, H, S_new, T_view, D]` and enforce `max_cache_views` via sliding FIFO eviction."""
        if layer_idx in self.layer_kvs:
            k_prev, v_prev = self.layer_kvs[layer_idx]
            k_cat = torch.cat([k_prev, k_new], dim=2)
            v_cat = torch.cat([v_prev, v_new], dim=2)
        else:
            k_cat = k_new
            v_cat = v_new

        if self.max_cache_views > 0 and k_cat.shape[2] > self.max_cache_views:
            k_cat = k_cat[:, :, -self.max_cache_views :, :, :].contiguous()
            v_cat = v_cat[:, :, -self.max_cache_views :, :, :].contiguous()

        self.layer_kvs[layer_idx] = (k_cat, v_cat)
        return k_cat, v_cat

    def detach_(self) -> "ArmCKVCache":
        """Detach cached KV tensors in-place (for truncated BPTT or long streaming rollouts)."""
        for lid, (k, v) in list(self.layer_kvs.items()):
            self.layer_kvs[lid] = (k.detach(), v.detach())
        return self

    def memory_bytes(self) -> int:
        total = 0
        for k, v in self.layer_kvs.values():
            total += k.numel() * k.element_size() + v.numel() * v.element_size()
        return total


class DifferentiableTokenPooler2x2(nn.Module):
    """Differentiable 2x2 spatial patch token pooler before global attention (`blocks[13..39]`).

    Preserves the camera/special token(s) at index 0 untouched and pools `(H2, W2)` patch tokens to
    `(H2 // 2, W2 // 2)` via exact 2x2 average pooling + a lightweight residual depthwise-conv bottleneck.
    Initialized near exact 2x2 avg-pool (`std=1e-3` on output linear, no double zero-init) so Step-0
    geometry is strong AND every parameter receives finite non-zero gradients on the first backward pass.
    """

    def __init__(self, embed_dim: int = 1536, hidden_dim: int = 256) -> None:
        super().__init__()
        self.embed_dim = int(embed_dim)
        self.hidden_dim = int(hidden_dim)

        self.dw_conv = nn.Conv2d(
            self.embed_dim,
            self.embed_dim,
            kernel_size=2,
            stride=2,
            groups=self.embed_dim,
            bias=False,
        )
        nn.init.constant_(self.dw_conv.weight, 0.25)

        self.norm = nn.LayerNorm(self.embed_dim)
        self.proj_down = nn.Linear(self.embed_dim, self.hidden_dim)
        self.proj_up = nn.Linear(self.hidden_dim, self.embed_dim)
        nn.init.normal_(self.proj_up.weight, mean=0.0, std=1e-3)
        nn.init.zeros_(self.proj_up.bias)

    def forward(
        self,
        x: torch.Tensor,
        grid_hw: Tuple[int, int],
        patch_start: int = 1,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """Pool `[B, S, patch_start + H2*W2, C]` -> `([B, S, patch_start + (H2/2)*(W2/2), C], local_hires)`."""
        bsz, n_views, _, dim = x.shape
        h2, w2 = grid_hw
        if (h2 % 2 != 0) or (w2 % 2 != 0):
            raise ValueError(f"DifferentiableTokenPooler2x2 requires even grid_hw, got {grid_hw}")

        special = x[:, :, :patch_start, :]
        patches = x[:, :, patch_start:, :]
        local_hires = patches.reshape(bsz, n_views, h2, w2, dim)

        p_2d = local_hires.reshape(bsz * n_views, h2, w2, dim).permute(0, 3, 1, 2).contiguous()
        base = F.avg_pool2d(p_2d, kernel_size=2, stride=2)  # [B*S, C, H2/2, W2/2]

        dw = self.dw_conv(p_2d.to(self.dw_conv.weight.dtype))
        dw_t = dw.permute(0, 2, 3, 1)  # [B*S, H2/2, W2/2, C]
        resid = self.proj_up(F.gelu(self.proj_down(self.norm(dw_t))))
        pooled = base.permute(0, 2, 3, 1).to(resid.dtype) + resid
        pooled = pooled.to(x.dtype).reshape(bsz, n_views, (h2 // 2) * (w2 // 2), dim)

        out = torch.cat([special, pooled], dim=2)
        return out, local_hires


class _TapSkipFuser(nn.Module):
    """Per-tap high-res local skip fuser: restores `20x20` edges from block-12 local skip."""

    def __init__(self, embed_dim: int = 1536, hidden_dim: int = 192) -> None:
        super().__init__()
        self.d_cat = embed_dim * 2
        self.in_proj = nn.Conv2d(embed_dim * 2, hidden_dim, kernel_size=1)
        self.gn = nn.GroupNorm(min(8, hidden_dim), hidden_dim)
        self.refine = nn.Conv2d(hidden_dim, hidden_dim, kernel_size=3, padding=1)
        self.out_proj = nn.Conv2d(hidden_dim, self.d_cat, kernel_size=1)
        nn.init.normal_(self.out_proj.weight, mean=0.0, std=1e-3)
        nn.init.zeros_(self.out_proj.bias)

    def forward(
        self,
        local_up_2d: torch.Tensor,
        global_up_2d: torch.Tensor,
        hires_hf_2d: torch.Tensor,
    ) -> torch.Tensor:
        base = torch.cat([local_up_2d, global_up_2d], dim=1)  # [B*S, 2C, H2, W2]
        feat = torch.cat([hires_hf_2d, local_up_2d], dim=1).to(self.in_proj.weight.dtype)
        h = F.silu(self.gn(self.in_proj(feat)))
        h = F.silu(self.refine(h))
        delta = self.out_proj(h).to(base.dtype)
        return base + delta


class HighResSkipUnpooler(nn.Module):
    """Upsamples pooled `10x10` tap features back to `20x20` while fusing block-12 high-res local skips."""

    def __init__(
        self,
        embed_dim: int = 1536,
        hidden_dim: int = 192,
        tap_layers: Sequence[int] = OUT_TAP_INDICES,
    ) -> None:
        super().__init__()
        self.embed_dim = int(embed_dim)
        self.fusers = nn.ModuleDict(
            {str(lid): _TapSkipFuser(embed_dim=embed_dim, hidden_dim=hidden_dim) for lid in tap_layers}
        )

    def compute_hires_hf(self, local_hires: torch.Tensor) -> torch.Tensor:
        """Compute high-frequency spatial detail `[B*S, C, H2, W2]` lost by 2x2 pooling (strictly per-view)."""
        bsz, n_views, h2, w2, dim = local_hires.shape
        x_2d = local_hires.reshape(bsz * n_views, h2, w2, dim).permute(0, 3, 1, 2).contiguous()
        low = F.interpolate(
            F.avg_pool2d(x_2d, kernel_size=2, stride=2),
            size=(h2, w2),
            mode="bilinear",
            align_corners=False,
        )
        return x_2d - low

    def forward_tap(
        self,
        layer_idx: int,
        local_patches_low: torch.Tensor,
        global_patches_normed_low: torch.Tensor,
        hires_hf_2d: torch.Tensor,
        low_hw: Tuple[int, int],
        out_hw: Tuple[int, int],
    ) -> torch.Tensor:
        """Return full-resolution `[B, S, H2*W2, 2*C]` patch tokens for `DualDPT` / native heads / slots."""
        bsz, n_views, _, dim = local_patches_low.shape
        hp, wp = low_hw
        h2, w2 = out_hw

        loc_2d = (
            local_patches_low.reshape(bsz * n_views, hp, wp, dim)
            .permute(0, 3, 1, 2)
            .contiguous()
        )
        glb_2d = (
            global_patches_normed_low.reshape(bsz * n_views, hp, wp, dim)
            .permute(0, 3, 1, 2)
            .contiguous()
        )
        loc_up = F.interpolate(loc_2d, size=(h2, w2), mode="bilinear", align_corners=False)
        glb_up = F.interpolate(glb_2d, size=(h2, w2), mode="bilinear", align_corners=False)

        fused = self.fusers[str(layer_idx)](loc_up, glb_up, hires_hf_2d)  # [B*S, 2C, H2, W2]
        return fused.permute(0, 2, 3, 1).reshape(bsz, n_views, h2 * w2, dim * 2)


class CausalArmCTrunk(nn.Module):
    """Fast-Causal wrapper around `ArmCPretrainedTrunk` with single-pass causal mask, KV cache, and 2x2 pooling.

    Never modifies `spatial_v2/arm_c_loader.py`; accesses the underlying `ArmCPretrainedTrunk`'s DA3
    `blocks`, `norm`, `cam_dec`, and `head` directly.
    """

    def __init__(
        self,
        base_trunk: Optional[ArmCPretrainedTrunk] = None,
        da3_path: str | Path = DEFAULT_DA3_DIR,
        delta_ckpt: Optional[str | Path] = None,
        trunk_mode: Literal["last4", "lora16", "frozen"] = "last4",
        rope_max_coord: int = 27,
        lora_rank: int = 16,
        include_metric_teacher: bool = False,
        compute_file_hashes: bool = False,
        use_token_pooling: bool = False,
        pool_hidden_dim: int = 256,
        unpool_hidden_dim: int = 192,
        use_grad_checkpoint_mid: bool = True,
    ) -> None:
        super().__init__()
        if base_trunk is None:
            base_trunk = build_arm_c_trunk_safe(
                da3_path=da3_path,
                delta_ckpt=delta_ckpt,
                trunk_mode=trunk_mode,
                rope_max_coord=rope_max_coord,
                lora_rank=lora_rank,
                include_metric_teacher=include_metric_teacher,
                compute_file_hashes=compute_file_hashes,
            )
        self.base_trunk = base_trunk
        self.use_token_pooling = bool(use_token_pooling)
        self.use_grad_checkpoint_mid = bool(use_grad_checkpoint_mid)
        self.d_cat = self.base_trunk.d_cat
        self.patch_size = self.base_trunk.patch_size
        self.rope_max_coord = self.base_trunk.rope_max_coord
        self.include_metric_teacher = self.base_trunk.include_metric_teacher

        embed_dim = int(self.base_trunk.da3.backbone.pretrained.embed_dim)
        self.pooler = DifferentiableTokenPooler2x2(embed_dim=embed_dim, hidden_dim=pool_hidden_dim)
        self.skip_unpooler = HighResSkipUnpooler(
            embed_dim=embed_dim,
            hidden_dim=unpool_hidden_dim,
            tap_layers=OUT_TAP_INDICES,
        )
        self._mask_cache: Dict[Tuple[int, int, int, bool, torch.device], torch.Tensor] = {}
        self._mid_lora_injected = False

    def create_cache(self, max_cache_views: int = 8) -> ArmCKVCache:
        """Create a fresh bounded KV cache for a new episode."""
        return ArmCKVCache(max_cache_views=max_cache_views, pooled_global=self.use_token_pooling)

    def add_mid_block_lora(
        self,
        rank: int = 16,
        alpha: float = 16.0,
        start_block: int = 13,
        end_block: int = 36,
    ) -> int:
        """Attach mergeable rank-r LoRA to `blocks[start_block..end_block-1].attn.{qkv,proj}`."""
        vit = self.base_trunk.da3.backbone.pretrained
        count = 0
        for idx in range(start_block, min(end_block, len(vit.blocks))):
            blk = vit.blocks[idx]
            if not isinstance(blk.attn.qkv, ArmCLoRALinear):
                blk.attn.qkv = ArmCLoRALinear(blk.attn.qkv, rank=rank, alpha=alpha)
                count += 1
            if not isinstance(blk.attn.proj, ArmCLoRALinear):
                blk.attn.proj = ArmCLoRALinear(blk.attn.proj, rank=rank, alpha=alpha)
                count += 1
        self._mid_lora_injected = True
        return count

    @torch.no_grad()
    def merge_mid_block_lora(self, start_block: int = 13, end_block: int = 36) -> int:
        """Merge LoRA adapters back into base `nn.Linear` weights for zero inference latency overhead."""
        vit = self.base_trunk.da3.backbone.pretrained
        merged = 0
        for idx in range(start_block, min(end_block, len(vit.blocks))):
            blk = vit.blocks[idx]
            for attr in ("qkv", "proj"):
                mod = getattr(blk.attn, attr)
                if isinstance(mod, ArmCLoRALinear):
                    base_lin: nn.Linear = mod.base
                    delta_w = (mod.lora_b.weight.float() @ mod.lora_a.weight.float()) * float(mod.scale)
                    base_lin.weight.data.add_(delta_w.to(dtype=base_lin.weight.dtype))
                    setattr(blk.attn, attr, base_lin)
                    merged += 1
        self._mid_lora_injected = False
        return merged

    def _get_block_causal_mask(
        self,
        n_q_views: int,
        n_k_views: int,
        toks_per_view: int,
        causal_within_chunk: bool,
        device: torch.device,
    ) -> Optional[torch.Tensor]:
        """Return broadcastable `[1, 1, L_q, L_k]` bool SDPA mask (`True` = attend) or `None` if dense."""
        if n_q_views <= 1 or not causal_within_chunk:
            return None
        key = (n_q_views, n_k_views, toks_per_view, causal_within_chunk, device)
        if key not in self._mask_cache:
            n_past = n_k_views - n_q_views
            q_v = torch.arange(n_past, n_k_views, device=device).repeat_interleave(toks_per_view)
            k_v = torch.arange(0, n_k_views, device=device).repeat_interleave(toks_per_view)
            # PyTorch F.scaled_dot_product_attention bool mask: True = attend, False = mask out
            allow = (k_v.unsqueeze(0) <= q_v.unsqueeze(1)).unsqueeze(0).unsqueeze(0)
            self._mask_cache[key] = allow
        return self._mask_cache[key]

    def _run_global_block(
        self,
        blk: nn.Module,
        x: torch.Tensor,
        pos: Optional[torch.Tensor],
        streaming_causal: bool,
        kv_cache: Optional[ArmCKVCache],
        layer_idx: int,
        causal_within_chunk: bool = True,
    ) -> torch.Tensor:
        """Exact DA3 global block with single-pass block-causal SDPA or bounded per-layer KV cache."""
        bsz, n_views, toks_per_view, dim = x.shape
        l_q = n_views * toks_per_view
        attn = blk.attn
        num_heads = attn.num_heads
        head_dim = dim // num_heads

        x_flat = x.reshape(bsz, l_q, dim)
        h = blk.norm1(x_flat)

        qkv = attn.qkv(h).reshape(bsz, l_q, 3, num_heads, head_dim).permute(2, 0, 3, 1, 4)
        q, k, v = qkv[0], qkv[1], qkv[2]
        q = attn.q_norm(q)
        k = attn.k_norm(k)

        if attn.rope is not None and pos is not None:
            pos_flat = pos.reshape(bsz, l_q, 2)
            q = attn.rope(q, pos_flat)
            k = attn.rope(k, pos_flat)

        if kv_cache is not None:
            k_v = k.reshape(bsz, num_heads, n_views, toks_per_view, head_dim)
            v_v = v.reshape(bsz, num_heads, n_views, toks_per_view, head_dim)
            k_cat, v_cat = kv_cache.append_and_evict(layer_idx, k_v, v_v)
            n_k_views = int(k_cat.shape[2])
            k_attn = k_cat.reshape(bsz, num_heads, n_k_views * toks_per_view, head_dim)
            v_attn = v_cat.reshape(bsz, num_heads, n_k_views * toks_per_view, head_dim)
            attn_mask = self._get_block_causal_mask(
                n_q_views=n_views,
                n_k_views=n_k_views,
                toks_per_view=toks_per_view,
                causal_within_chunk=causal_within_chunk,
                device=x.device,
            )
        else:
            k_attn, v_attn = k, v
            attn_mask = (
                self._get_block_causal_mask(
                    n_q_views=n_views,
                    n_k_views=n_views,
                    toks_per_view=toks_per_view,
                    causal_within_chunk=True,
                    device=x.device,
                )
                if (streaming_causal and n_views > 1)
                else None
            )

        drop_p = float(attn.attn_drop.p) if blk.training else 0.0
        out = F.scaled_dot_product_attention(
            q,
            k_attn,
            v_attn,
            attn_mask=attn_mask,
            dropout_p=drop_p,
        )
        out = out.transpose(1, 2).reshape(bsz, l_q, dim)
        out = attn.proj_drop(attn.proj(out))
        attn_res = blk.ls1(out)
        if blk.training and blk.sample_drop_ratio > 0.0:
            x_flat = x_flat + blk.drop_path1(attn_res)
            x_flat = x_flat + blk.drop_path1(blk.ls2(blk.mlp(blk.norm2(x_flat))))
        else:
            x_flat = x_flat + attn_res
            x_flat = x_flat + blk.ls2(blk.mlp(blk.norm2(x_flat)))
        return x_flat.reshape(bsz, n_views, toks_per_view, dim)

    def _run_local_block(
        self,
        vit: nn.Module,
        blk: nn.Module,
        x: torch.Tensor,
        pos: Optional[torch.Tensor],
    ) -> torch.Tensor:
        return vit.process_attention(x, blk, "local", pos=pos)

    def _any_param_requires_grad(self, module: nn.Module) -> bool:
        return any(p.requires_grad for p in module.parameters())

    def _run_backbone_fast(
        self,
        rgb: torch.Tensor,
        ref_view_strategy: str = "saddle_balanced",
        streaming_causal: bool = False,
        kv_cache: Optional[ArmCKVCache] = None,
        causal_within_chunk: bool = True,
    ) -> List[Tuple[torch.Tensor, torch.Tensor]]:
        """Run DA3 40-block ViT-G/14 with fast causal masking, optional KV cache, and optional 2x2 pooling."""
        from depth_anything_3.model.reference_view_selector import (
            reorder_by_reference,
            restore_original_order,
            select_reference_view,
        )
        from depth_anything_3.utils.constants import THRESH_FOR_REF_SELECTION

        vit = self.base_trunk.da3.backbone.pretrained
        bsz, n_views, _, h, w = rgb.shape
        h2, w2 = h // self.patch_size, w // self.patch_size
        patch_start = 1 + vit.num_register_tokens
        is_causal = streaming_causal or (kv_cache is not None)
        effective_ref = "first" if is_causal else ref_view_strategy
        use_pool = self.use_token_pooling

        if kv_cache is not None and kv_cache.pooled_global != use_pool:
            raise ValueError(
                f"ArmCKVCache.pooled_global={kv_cache.pooled_global} does not match "
                f"CausalArmCTrunk.use_token_pooling={use_pool}."
            )

        # Determine if gradients are needed in stem (0..12) or mid blocks (13..35)
        grad_enabled = torch.is_grad_enabled()
        need_grad_stem = grad_enabled and any(
            self._any_param_requires_grad(vit.blocks[i]) for i in range(vit.alt_start)
        )
        need_grad_mid = grad_enabled and (
            need_grad_stem
            or (use_pool and self._any_param_requires_grad(self.pooler))
            or any(
                self._any_param_requires_grad(vit.blocks[i])
                for i in range(vit.alt_start, self.base_trunk.split_block_idx)
            )
        )

        # 1. Local stem blocks 0..12 (full 20x20 resolution, strictly per-view!)
        with torch.set_grad_enabled(need_grad_stem):
            x = vit.prepare_tokens_with_masks(rgb)
            pos_full, pos_nodiff_full = vit._prepare_rope(bsz, n_views, h, w, x.device)
            local_x: Optional[torch.Tensor] = None
            b_idx: Optional[torch.Tensor] = None

            for i in range(vit.alt_start):
                blk = vit.blocks[i]
                l_pos = None if (i < vit.rope_start or vit.rope is None) else pos_full

                if (
                    (not is_causal)
                    and vit.alt_start != -1
                    and i == vit.alt_start - 1
                    and x.shape[1] >= THRESH_FOR_REF_SELECTION
                ):
                    b_idx = select_reference_view(x, strategy=effective_ref)
                    x = reorder_by_reference(x, b_idx)
                    if local_x is not None:
                        local_x = reorder_by_reference(local_x, b_idx)

                x = self._run_local_block(vit, blk, x, pos=l_pos)
                local_x = x

        if not need_grad_stem:
            x = x.detach()
            local_x = local_x.detach()

        # 2. Optional Differentiable 2x2 Spatial Token Pooling before block 13 (preserving 20x20 local skip!)
        local_hires_hf: Optional[torch.Tensor] = None
        if use_pool:
            hp, wp = h2 // 2, w2 // 2
            with torch.set_grad_enabled(grad_enabled and (need_grad_mid or self._any_param_requires_grad(self.pooler))):
                x, local_hires = self.pooler(x, grid_hw=(h2, w2), patch_start=patch_start)
                local_x = x
            local_hires_hf = self.skip_unpooler.compute_hires_hf(local_hires)
            pos_act, pos_nodiff_act = vit._prepare_rope(
                bsz, n_views, hp * self.patch_size, wp * self.patch_size, x.device
            )
            low_hw = (hp, wp)
        else:
            pos_act, pos_nodiff_act = pos_full, pos_nodiff_full
            low_hw = (h2, w2)

        # 3. Assign ref/src camera token at block 13 (`alt_start`) respecting streaming view offset
        views_offset = kv_cache.total_views_seen if kv_cache is not None else 0
        if vit.alt_start != -1:
            if views_offset == 0:
                ref_token = vit.camera_token[:, :1].expand(bsz, 1, -1)
                if n_views > 1:
                    src_token = vit.camera_token[:, 1:].expand(bsz, n_views - 1, -1)
                    cam_token = torch.cat([ref_token, src_token], dim=1)
                else:
                    cam_token = ref_token
            else:
                cam_token = vit.camera_token[:, 1:].expand(bsz, n_views, -1)
            # Out-of-place slice replacement keeps autograd clean when pooler requires grad
            x = torch.cat([cam_token.to(x.dtype).unsqueeze(2), x[:, :, 1:, :]], dim=2)

        # 4. Alternating global/local blocks 13..39
        outputs: List[Tuple[torch.Tensor, torch.Tensor]] = []
        split_idx = self.base_trunk.split_block_idx

        for i in range(vit.alt_start, len(vit.blocks)):
            blk = vit.blocks[i]
            g_pos, l_pos = (
                (None, None)
                if (i < vit.rope_start or vit.rope is None)
                else (pos_nodiff_act, pos_act)
            )
            is_mid = i < split_idx
            blk_grad = need_grad_mid if is_mid else grad_enabled
            do_ckpt = (
                self.use_grad_checkpoint_mid
                and is_mid
                and blk_grad
                and kv_cache is None
                and x.requires_grad
            )

            with torch.set_grad_enabled(blk_grad):
                if i % 2 == 1:
                    if do_ckpt:
                        def _g_fn(inp: torch.Tensor, _blk=blk, _pos=g_pos, _i=i) -> torch.Tensor:
                            return self._run_global_block(
                                _blk,
                                inp,
                                pos=_pos,
                                streaming_causal=streaming_causal,
                                kv_cache=None,
                                layer_idx=_i,
                                causal_within_chunk=causal_within_chunk,
                            )
                        x = checkpoint(_g_fn, x, use_reentrant=False)
                    else:
                        x = self._run_global_block(
                            blk,
                            x,
                            pos=g_pos,
                            streaming_causal=streaming_causal,
                            kv_cache=kv_cache,
                            layer_idx=i,
                            causal_within_chunk=causal_within_chunk,
                        )
                else:
                    if do_ckpt:
                        def _l_fn(inp: torch.Tensor, _blk=blk, _pos=l_pos) -> torch.Tensor:
                            return self._run_local_block(vit, _blk, inp, pos=_pos)
                        x = checkpoint(_l_fn, x, use_reentrant=False)
                    else:
                        x = self._run_local_block(vit, blk, x, pos=l_pos)
                    local_x = x

            if i in OUT_TAP_INDICES:
                need_tap_grad = grad_enabled and (
                    (not is_mid) or need_grad_mid or (use_pool and self._any_param_requires_grad(self.skip_unpooler))
                )
                with torch.set_grad_enabled(need_tap_grad):
                    loc_tap = local_x
                    glb_tap = x
                    if b_idx is not None:
                        loc_tap = restore_original_order(loc_tap, b_idx)
                        glb_tap = restore_original_order(glb_tap, b_idx)

                    cam_i = torch.cat([loc_tap[:, :, 0], glb_tap[:, :, 0]], dim=-1)
                    if use_pool:
                        assert local_hires_hf is not None
                        loc_p = loc_tap[:, :, patch_start:, :]
                        glb_p_norm = vit.norm(glb_tap[:, :, patch_start:, :])
                        patch_i = self.skip_unpooler.forward_tap(
                            layer_idx=i,
                            local_patches_low=loc_p,
                            global_patches_normed_low=glb_p_norm,
                            hires_hf_2d=local_hires_hf,
                            low_hw=low_hw,
                            out_hw=(h2, w2),
                        )
                    else:
                        out_x = torch.cat([loc_tap, glb_tap], dim=-1)
                        patch_i = torch.cat(
                            [out_x[..., : vit.embed_dim], vit.norm(out_x[..., vit.embed_dim :])],
                            dim=-1,
                        )[..., patch_start:, :]
                    outputs.append((patch_i, cam_i))

            # Detach boundary before live tail if mid blocks did not need grad
            if i == split_idx - 1 and not need_grad_mid:
                x = x.detach()
                local_x = local_x.detach()

        if kv_cache is not None:
            kv_cache.total_views_seen += n_views

        return outputs

    def forward(
        self,
        rgb_da3: torch.Tensor,
        ref_view_strategy: str = "saddle_balanced",
        streaming_causal: bool = False,
        kv_cache: Optional[ArmCKVCache] = None,
        causal_within_chunk: bool = True,
        autocast_bf16: bool = True,
    ) -> ArmCTrunkOutput:
        """Run Arm C trunk with single-pass causal masking or incremental KV cache."""
        bsz, n_views, _, h, w = rgb_da3.shape
        h2, w2 = h // self.patch_size, w // self.patch_size
        ph, pw = h // h2, w // w2
        base = self.base_trunk

        with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=(rgb_da3.is_cuda and autocast_bf16)):
            feats = self._run_backbone_fast(
                rgb_da3,
                ref_view_strategy=ref_view_strategy,
                streaming_causal=streaming_causal,
                kv_cache=kv_cache,
                causal_within_chunk=causal_within_chunk,
            )
        patch_tokens_39, cam_tokens_39 = feats[-1]

        with torch.amp.autocast("cuda", enabled=False):
            pose_enc = base.da3.cam_dec(cam_tokens_39.float())
            c2w_da3, ixts_da3 = base._pose_encoding_to_extri_intri(pose_enc, (h, w))
            w2c_da3 = base._affine_inverse(c2w_da3)

            feats_fp32 = [(p.float(), c.float()) for p, c in feats]
            rel_out = base.da3.head(feats_fp32, h, w, patch_start_idx=0)
            rel_depth_full = rel_out.depth.float().clamp(min=1e-4)
            rel_conf_full = rel_out.depth_conf.float().clamp(min=1e-4)

        z_rel = F.avg_pool2d(
            rel_depth_full.reshape(bsz * n_views, 1, h, w), kernel_size=(ph, pw), stride=(ph, pw)
        ).reshape(bsz, n_views, h2, w2)
        z_rel_conf = F.avg_pool2d(
            rel_conf_full.reshape(bsz * n_views, 1, h, w), kernel_size=(ph, pw), stride=(ph, pw)
        ).reshape(bsz, n_views, h2, w2)

        fov_rope_scale = (
            (float(h2) / float(base.rope_max_coord + 1)) ** 0.75
            if (base.rope_max_coord > 0 and (base.rope_max_coord + 1) != h2)
            else 1.0
        )
        r_base = w2c_da3[:, :, :3, :3].float()
        t_base = w2c_da3[:, :, :3, 3].float()
        fx_norm = (ixts_da3[:, :, 0, 0].abs() * fov_rope_scale / float(w)).clamp(min=0.2, max=4.0)
        fy_norm = (ixts_da3[:, :, 1, 1].abs() * fov_rope_scale / float(h)).clamp(min=0.2, max=4.0)
        cx_norm = (ixts_da3[:, :, 0, 2] / float(w)).clamp(min=0.1, max=0.9)
        cy_norm = (ixts_da3[:, :, 1, 2] / float(h)).clamp(min=0.1, max=0.9)

        metric_depth = None
        metric_scale = None
        if base.include_metric_teacher and base.da3_metric is not None:
            metric_depth, metric_scale = base._compute_reference_metric_depth(
                rgb_da3, rel_depth_full.detach(), rel_conf_full.detach(), ixts_da3.detach(), (h2, w2)
            )

        return ArmCTrunkOutput(
            patch_tokens=patch_tokens_39.float(),
            cam_tokens=cam_tokens_39.float(),
            r_base=r_base,
            t_base=t_base,
            log_fx_w_base=torch.log(fx_norm),
            log_fy_h_base=torch.log(fy_norm),
            cx_norm_base=cx_norm,
            cy_norm_base=cy_norm,
            z_rel=z_rel,
            z_rel_conf=z_rel_conf,
            ixts_raw=ixts_da3.float(),
            grid_hw=(h2, w2),
            da3_metric_depth=metric_depth,
            da3_metric_scale=metric_scale,
        )

    def forward_step(
        self,
        rgb_step: torch.Tensor,
        kv_cache: ArmCKVCache,
        causal_within_chunk: bool = True,
        autocast_bf16: bool = True,
    ) -> ArmCTrunkOutput:
        """Incremental streaming step (`N=1` nav or `N=2` manipulation) updating `kv_cache` in-place."""
        return self.forward(
            rgb_step,
            ref_view_strategy="first",
            streaming_causal=True,
            kv_cache=kv_cache,
            causal_within_chunk=causal_within_chunk,
            autocast_bf16=autocast_bf16,
        )

    def forward_reference_prefix(
        self,
        rgb_da3: torch.Tensor,
        autocast_bf16: bool = True,
    ) -> ArmCTrunkOutput:
        """Run the unmodified reference prefix-recompute `_causal_global_step` path for parity tests."""
        if autocast_bf16:
            return self.base_trunk(rgb_da3, ref_view_strategy="first", streaming_causal=True)

        # Strict fp32 reference matching `ArmCPretrainedTrunk.forward` with autocast disabled
        bsz, n_views, _, h, w = rgb_da3.shape
        h2, w2 = h // self.patch_size, w // self.patch_size
        ph, pw = h // h2, w // w2
        base = self.base_trunk

        with torch.amp.autocast("cuda", enabled=False):
            feats = base._run_backbone_live(rgb_da3, ref_view_strategy="first", streaming_causal=True)
            patch_tokens_39, cam_tokens_39 = feats[-1]
            pose_enc = base.da3.cam_dec(cam_tokens_39.float())
            c2w_da3, ixts_da3 = base._pose_encoding_to_extri_intri(pose_enc, (h, w))
            w2c_da3 = base._affine_inverse(c2w_da3)
            feats_fp32 = [(p.float(), c.float()) for p, c in feats]
            rel_out = base.da3.head(feats_fp32, h, w, patch_start_idx=0)
            rel_depth_full = rel_out.depth.float().clamp(min=1e-4)
            rel_conf_full = rel_out.depth_conf.float().clamp(min=1e-4)

        z_rel = F.avg_pool2d(
            rel_depth_full.reshape(bsz * n_views, 1, h, w), kernel_size=(ph, pw), stride=(ph, pw)
        ).reshape(bsz, n_views, h2, w2)
        z_rel_conf = F.avg_pool2d(
            rel_conf_full.reshape(bsz * n_views, 1, h, w), kernel_size=(ph, pw), stride=(ph, pw)
        ).reshape(bsz, n_views, h2, w2)

        fov_rope_scale = (
            (float(h2) / float(base.rope_max_coord + 1)) ** 0.75
            if (base.rope_max_coord > 0 and (base.rope_max_coord + 1) != h2)
            else 1.0
        )
        r_base = w2c_da3[:, :, :3, :3].float()
        t_base = w2c_da3[:, :, :3, 3].float()
        fx_norm = (ixts_da3[:, :, 0, 0].abs() * fov_rope_scale / float(w)).clamp(min=0.2, max=4.0)
        fy_norm = (ixts_da3[:, :, 1, 1].abs() * fov_rope_scale / float(h)).clamp(min=0.2, max=4.0)
        cx_norm = (ixts_da3[:, :, 0, 2] / float(w)).clamp(min=0.1, max=0.9)
        cy_norm = (ixts_da3[:, :, 1, 2] / float(h)).clamp(min=0.1, max=0.9)

        return ArmCTrunkOutput(
            patch_tokens=patch_tokens_39.float(),
            cam_tokens=cam_tokens_39.float(),
            r_base=r_base,
            t_base=t_base,
            log_fx_w_base=torch.log(fx_norm),
            log_fy_h_base=torch.log(fy_norm),
            cx_norm_base=cx_norm,
            cy_norm_base=cy_norm,
            z_rel=z_rel,
            z_rel_conf=z_rel_conf,
            ixts_raw=ixts_da3.float(),
            grid_hw=(h2, w2),
            da3_metric_depth=None,
            da3_metric_scale=None,
        )
