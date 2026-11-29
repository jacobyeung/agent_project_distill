"""Timestamp-based block-causal attention masks & FSDP2-safe KV-cache execution for Arm C.

Design invariants (`bs4_spatial_v2_v1_codex.md` Part 1 §6–§7):
  - Block-causal attention uses **timestamps** `t_j <= t_i` (`allow[b, i, j] = (t_j <= t_i) & vm[b, j]`),
    so simultaneous multi-camera views at the SAME timestamp (e.g., LIBERO agent + wrist) attend to
    each other bidirectionally while future timestamps `t_j > t_i` are strictly masked out!
  - NEVER bypasses FSDP2-owned `blk.__call__` via manual `_run_global_block(blk, ...)` calls!
    Both training masks and inference KV-cached attention execute cleanly INSIDE the block's normal
    `blk(x, pos=pos, attn_mask=attn_mask)` forward path.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Dict, Iterator, Literal, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

from .stream_state import ArmCKVCache

ArmCAttentionMode = Literal["legacy", "bidirectional", "timestamp_causal", "mixed"]


def build_timestamp_causal_view_mask(
    bsz: int,
    n_views: int,
    device: torch.device,
    *,
    view_mask: Optional[torch.Tensor] = None,
    timestamps: Optional[torch.Tensor] = None,
    streaming_causal: bool = False,
    attention_mode: ArmCAttentionMode = "legacy",
    ts_eps: float = 1e-6,
) -> Optional[torch.Tensor]:
    """Build `[B, N, N]` boolean view attention allow mask (`True = query view i may attend to key view j`).

    - Bidirectional (`attention_mode in ("legacy", "bidirectional")` and `not streaming_causal`):
      returns `None` when all views are valid, else `vm[:, None, :]`.
    - Timestamp block-causal (`attention_mode == "timestamp_causal"` or `streaming_causal=True`):
      * When `timestamps [B, N]` is supplied: `t_j <= t_i + ts_eps` AND `vm[b, j]`
        (simultaneous cameras with equal timestamps attend to each other!).
      * When `timestamps is None`: index-causal `j <= i` AND `vm[b, j]`.
    - Diagonal fallback ensures an all-False row never produces NaN in SDPA.
    """
    vm_b = (
        view_mask.to(device=device).bool()
        if view_mask is not None
        else torch.ones((bsz, n_views), dtype=torch.bool, device=device)
    )
    all_valid = bool(vm_b.all().item())
    use_causal = bool(streaming_causal) or (attention_mode == "timestamp_causal")

    if (not use_causal) and all_valid:
        return None

    if use_causal and n_views > 1:
        if timestamps is not None:
            ts = torch.as_tensor(timestamps, device=device, dtype=torch.float32)
            if ts.ndim == 1:
                ts = ts.unsqueeze(0).expand(bsz, -1)
            if not bool(torch.isfinite(ts).all().item()):
                raise ValueError("Non-finite timestamps passed to build_timestamp_causal_view_mask!")
            # Query i (dim 1) attends to Key j (dim 2) iff t_j <= t_i + eps
            causal_ok = ts.unsqueeze(1) <= (ts.unsqueeze(2) + float(ts_eps))  # [B, N, N]
        else:
            idx = torch.arange(n_views, device=device)
            causal_ok = (idx.unsqueeze(0) <= idx.unsqueeze(1)).unsqueeze(0).expand(bsz, -1, -1)
        view_allow = causal_ok & vm_b.unsqueeze(1)
    else:
        view_allow = vm_b.unsqueeze(1).expand(bsz, n_views, n_views).clone()

    eye_n = torch.eye(n_views, dtype=torch.bool, device=device).unsqueeze(0)
    view_allow = torch.where(view_allow.any(dim=-1, keepdim=True), view_allow, eye_n)
    return view_allow


def build_timestamp_causal_token_mask(
    bsz: int,
    n_views: int,
    tokens_per_view: int,
    device: torch.device,
    *,
    view_mask: Optional[torch.Tensor] = None,
    timestamps: Optional[torch.Tensor] = None,
    streaming_causal: bool = False,
    attention_mode: ArmCAttentionMode = "legacy",
) -> Optional[torch.Tensor]:
    """Expand `[B, N, N]` view allow mask -> `[B, N*T, N*T]` bool SDPA mask (`True = attend`)."""
    view_allow = build_timestamp_causal_view_mask(
        bsz=bsz,
        n_views=n_views,
        device=device,
        view_mask=view_mask,
        timestamps=timestamps,
        streaming_causal=streaming_causal,
        attention_mode=attention_mode,
    )
    if view_allow is None:
        return None
    return view_allow.repeat_interleave(tokens_per_view, dim=1).repeat_interleave(tokens_per_view, dim=2)


class _KVAttentionRuntime:
    """Thread-local / per-call runtime holder for FSDP2-safe KV-cached inference inside `Block.attn`."""

    def __init__(self, prev_cache: Optional[ArmCKVCache]) -> None:
        self.prev_cache = prev_cache
        self.new_layer_kv: Dict[int, Tuple[torch.Tensor, torch.Tensor]] = {}


def _wrap_da3_attention_for_kv(attn: nn.Module, layer_idx: int) -> None:
    """Wrap a DA3 `Attention.forward` in place so KV-cached inference executes INSIDE `blk.__call__`.

    Zero-overhead when `_spatial_v2_kv_rt is None` (delegates directly to original `forward`!).
    """
    if getattr(attn, "_spatial_v2_kv_wrapped", False):
        return
    orig_forward = attn.forward

    def _kv_aware_forward(x: torch.Tensor, pos=None, attn_mask=None) -> torch.Tensor:
        rt: Optional[_KVAttentionRuntime] = getattr(attn, "_spatial_v2_kv_rt", None)
        if rt is None:
            return orig_forward(x, pos=pos, attn_mask=attn_mask)

        # Inference-only KV-cached path executed strictly inside FSDP2-owned `blk.__call__`
        B, N, C = x.shape
        qkv = (
            attn.qkv(x)
            .reshape(B, N, 3, attn.num_heads, C // attn.num_heads)
            .permute(2, 0, 3, 1, 4)
        )
        q, k, v = qkv[0], qkv[1], qkv[2]
        q, k = attn.q_norm(q), attn.k_norm(k)
        if getattr(attn, "rope", None) is not None and pos is not None:
            q = attn.rope(q, pos)
            k = attn.rope(k, pos)

        if rt.prev_cache is not None and layer_idx in rt.prev_cache.layer_kv:
            k_prev, v_prev = rt.prev_cache.layer_kv[layer_idx]
            k_full = torch.cat([k_prev.to(device=k.device, dtype=k.dtype), k], dim=2)
            v_full = torch.cat([v_prev.to(device=v.device, dtype=v.dtype), v], dim=2)
        else:
            k_full, v_full = k, v

        rt.new_layer_kv[layer_idx] = (k_full.detach(), v_full.detach())

        sdpa_mask = None
        if attn_mask is not None:
            if attn_mask.ndim == 3:
                sdpa_mask = attn_mask[:, None].expand(-1, attn.num_heads, -1, -1)
            else:
                sdpa_mask = attn_mask
        out = F.scaled_dot_product_attention(q, k_full, v_full, dropout_p=0.0, attn_mask=sdpa_mask)
        out = out.transpose(1, 2).reshape(B, N, C)
        out = attn.proj(out)
        out = attn.proj_drop(out)
        return out

    attn.forward = _kv_aware_forward  # type: ignore[method-assign]
    attn._spatial_v2_kv_wrapped = True  # type: ignore[attr-defined]
    attn._spatial_v2_kv_rt = None  # type: ignore[attr-defined]


@contextmanager
def arm_c_kv_cache_context(
    vit_blocks: nn.ModuleList,
    alt_start: int,
    prev_cache: Optional[ArmCKVCache],
) -> Iterator[_KVAttentionRuntime]:
    """Activate FSDP2-safe KV-cache capture across global Arm C blocks (`i >= alt_start and i % 2 == 1`)."""
    rt = _KVAttentionRuntime(prev_cache=prev_cache)
    active_attns = []
    for i, blk in enumerate(vit_blocks):
        if alt_start != -1 and i >= alt_start and i % 2 == 1 and hasattr(blk, "attn"):
            _wrap_da3_attention_for_kv(blk.attn, i)
            blk.attn._spatial_v2_kv_rt = rt  # type: ignore[attr-defined]
            active_attns.append(blk.attn)
    try:
        yield rt
    finally:
        for a in active_attns:
            a._spatial_v2_kv_rt = None  # type: ignore[attr-defined]
