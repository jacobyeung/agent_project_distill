"""Comprehensive verification suite for Spatial-V2 v1.0 modular integration.

Covers every architectural, numerical, causality, SE(3), streaming, multi-resolution,
fast-kernel, navigation, FSDP2, and cold-reload invariant from:
  - `bluesky_20261128/reports/bs4_spatial_v2_v1_codex.md`
  - `bluesky_20261128/reports/result_qmg_se3_bridge.md` (Section 7)
"""

from __future__ import annotations

import math
import os
import socket
import tempfile
from pathlib import Path
from typing import Dict, Tuple

import numpy as np
import pytest
import torch
import torch.distributed as dist
import torch.multiprocessing as mp
import torch.nn as nn

from spatial_v2.arm_c_loader import TinyArmCTrunk
from spatial_v2.causal_arm_c import (
    build_timestamp_causal_token_mask,
    build_timestamp_causal_view_mask,
)
from spatial_v2.config import (
    ArmCV1Config,
    FastDeltaNetConfig,
    MicroGrounderConfig,
    NavV1Config,
    ServingConfig,
    SpatialV2UnifiedConfig,
    VisionLoRAConfig,
    build_unified_config,
)
from spatial_v2.fast_deltanet import (
    install_fast_deltanet_backend,
    make_chunk_gated_delta_rule,
    solve_tril_inv_triton_fwdsub,
)
from spatial_v2.native_slots import (
    DifferentiableMasklet3DLifter,
    QMGSE3BridgeConfig,
    QMGToSE3SlotBridge,
    QueryConditionedSE3RelationalSlots,
    StructuredSE3ControlSlots,
)
from spatial_v2.nav_head import FactorizedNavActionHead
from spatial_v2.qwen_vision_features import (
    QwenVisionLoRALinear,
    extract_qwen_vision_features,
    install_qwen_vision_lora,
)
from spatial_v2.stage2_data import build_synthetic_stage2_batch
from spatial_v2.stage2_model import (
    SpatialV2Stage2Model,
    apply_fsdp2_mixed_precision,
    verify_gated_deltanet_fp32,
)
from spatial_v2.stream_state import ArmCKVCache, ObservationKey, StreamState
from spatial_v2.train_stage2 import cold_load_consolidated_bundle, export_consolidated_bundle
from spatial_v2.vla_expert import (
    CanonicalContactHead,
    QwenOFTHead,
    compute_canonical_contact_descriptor,
)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_v1_tiny_model(
    seed: int = 1234,
    vla_head_mode: str = "qwen_oft",
    attention_mode: str = "timestamp_causal",
    fast_deltanet_backend: str = "solve_triangular",
    factorized_stop: bool = False,
    native_spatial_conditioning: bool = False,
    action_exit_layer: int | None = None,
    gradient_checkpointing: bool = False,
) -> SpatialV2Stage2Model:
    torch.manual_seed(seed)
    cfg = SpatialV2UnifiedConfig.spatial_v2_v1(
        vla_head_mode=vla_head_mode,  # type: ignore[arg-type]
        tiny=True,
        fast_deltanet_backend=fast_deltanet_backend,  # type: ignore[arg-type]
        attention_mode=attention_mode,  # type: ignore[arg-type]
        factorized_stop=factorized_stop,
        native_spatial_conditioning=native_spatial_conditioning,
        action_exit_layer=action_exit_layer,
    )
    return SpatialV2Stage2Model.from_unified_config(cfg, gradient_checkpointing=gradient_checkpointing)


def _open_v1_gates(model: SpatialV2Stage2Model, slot_gate: float = 0.25, fusion_gate: float = 0.15) -> None:
    with torch.no_grad():
        if hasattr(model.frontend, "fusion_gate"):
            model.frontend.fusion_gate.fill_(fusion_gate)
        for sca in model.slot_cross_attns.values():
            sca.slot_gate.fill_(slot_gate)


def test_v1_legacy_zero_overhead_identity() -> None:
    """When all v1.0 flags stay at legacy defaults, 0 extra params, 0 LoRA, 0 QMG, exact 0.0 forward parity."""
    torch.manual_seed(42)
    m_legacy = SpatialV2Stage2Model(
        frontend="arm_c_native",
        teacher_dim=64,
        tiny=True,
        gradient_checkpointing=False,
    ).eval()
    assert m_legacy.micro_grounder is None
    assert m_legacy.slots_implementation == "legacy"
    assert m_legacy.vision_lora_info["wrapped_linears"] == 0
    assert m_legacy.fast_deltanet_layers_patched == 0
    assert not any(isinstance(mod, QwenVisionLoRALinear) for mod in m_legacy.modules())
    assert m_legacy.parameter_counts()["micro_grounder_total"] == 0

    torch.manual_seed(42)
    m_legacy_b = SpatialV2Stage2Model(
        frontend="arm_c_native",
        teacher_dim=64,
        tiny=True,
        gradient_checkpointing=False,
    ).eval()
    assert list(m_legacy.state_dict().keys()) == list(m_legacy_b.state_dict().keys())

    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=16, vocab_size=1024, seed=7
    )
    with torch.no_grad():
        o1 = m_legacy(
            batch["rgb_qwen"],
            batch["rgb_da3"],
            batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            return_logits=True,
        )
        o2 = m_legacy_b(
            batch["rgb_qwen"],
            batch["rgb_da3"],
            batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            return_logits=True,
        )
    assert o1.micro_grounder_out is None
    assert (o1.logits - o2.logits).abs().max().item() == 0.0


def test_v1_shared_vit_tap_and_vision_lora_step0_identity() -> None:
    """Single-pass Qwen ViT tap keeps exact 0.0 diff on vis_base, 0 lingering hooks, and B=0 LoRA identity."""
    torch.manual_seed(11)
    model = SpatialV2Stage2Model(frontend="arm_c_native", teacher_dim=64, tiny=True, gradient_checkpointing=False).eval()
    visual = model.lm.model.visual
    rgb = torch.randn(1, 2, 3, 128, 128)

    with torch.no_grad():
        out_plain = extract_qwen_vision_features(visual, rgb, model.cfg.hidden_size, capture_taps=False)
        out_taps = extract_qwen_vision_features(
            visual, rgb, model.cfg.hidden_size, capture_taps=True, mid_block_idx=2
        )

    assert (out_plain.vis_base - out_taps.vis_base).abs().max().item() == 0.0
    assert out_taps.x17 is not None and tuple(out_taps.x17.shape) == (1, 2, 8, 8, 64)
    assert out_taps.x26norm is not None and tuple(out_taps.x26norm.shape) == (1, 2, 8, 8, 64)
    # Zero lingering hooks after call!
    for blk in visual.blocks:
        assert len(blk._forward_hooks) == 0

    # Install in-place tail LoRA (B=0) -> exact 0.0 step-0 forward identity!
    lora_info = install_qwen_vision_lora(
        visual,
        VisionLoRAConfig(enabled=True, rank=8, alpha=16.0, start_block=2, end_block=4, include_merger=True),
    )
    assert int(lora_info["wrapped_linears"]) == 2 * 4 + 2  # 2 blocks * 4 linears + 2 merger linears
    with torch.no_grad():
        out_lora0 = extract_qwen_vision_features(
            visual, rgb, model.cfg.hidden_size, capture_taps=True, mid_block_idx=2
        )
    assert (out_plain.vis_base - out_lora0.vis_base).abs().max().item() == 0.0
    assert (out_taps.x26norm - out_lora0.x26norm).abs().max().item() == 0.0

    # Verify gradient reaches LoRA params
    visual.train()
    out_grad = extract_qwen_vision_features(visual, rgb, model.cfg.hidden_size, capture_taps=True, mid_block_idx=2)
    (out_grad.vis_base.pow(2).mean() + out_grad.x26norm.pow(2).mean()).backward()
    lora_b_grads = [
        p.grad.abs().max().item()
        for n, p in visual.named_parameters()
        if "lora_b" in n and p.grad is not None
    ]
    assert len(lora_b_grads) == 10 and all(g > 0.0 for g in lora_b_grads)


def test_v1_l8_p05_zero_gold_answer_and_padding_leakage() -> None:
    """Mutating gold answer tokens and right-padding produces EXACT 0.0 drift in QMG, SE(3) slots, and actions."""
    model = _make_v1_tiny_model(seed=77, vla_head_mode="qwen_oft")
    _open_v1_gates(model, slot_gate=0.35, fusion_gate=0.15)
    model.eval()

    bsz, n_views = 1, 2
    batch, _ = build_synthetic_stage2_batch(
        batch_size=bsz, num_views=n_views, grid_h=8, grid_w=8, seq_len=18, vocab_size=1024, seed=19
    )
    # Prompt: [0..7], Gold answer: [8..13], Right padding: [14..17]
    input_ids_a = batch["input_ids"].clone()
    attn_mask = torch.ones((bsz, 18), dtype=torch.long)
    attn_mask[:, 14:] = 0
    labels = torch.full((bsz, 18), -100, dtype=torch.long)
    labels[:, 8:14] = input_ids_a[:, 8:14]
    proprio = torch.randn(bsz, 8)

    input_ids_b = input_ids_a.clone()
    input_ids_b[:, 8:14] = (input_ids_b[:, 8:14] + 313) % 1000  # Mutate gold answer
    input_ids_b[:, 14:] = (input_ids_b[:, 14:] + 577) % 1000    # Mutate right padding
    labels_b = labels.clone()
    labels_b[:, 8:14] = input_ids_b[:, 8:14]

    with torch.no_grad():
        out_a, _, _ = model(
            batch["rgb_qwen"],
            batch["rgb_da3"],
            input_ids_a,
            attention_mask=attn_mask,
            labels=labels,
            proprio=proprio,
            return_logits=False,
            return_action_distribution=True,
        )
        out_b, _, _ = model(
            batch["rgb_qwen"],
            batch["rgb_da3"],
            input_ids_b,
            attention_mask=attn_mask,
            labels=labels_b,
            proprio=proprio,
            return_logits=False,
            return_action_distribution=True,
        )

    assert out_a.micro_grounder_out is not None and out_b.micro_grounder_out is not None
    assert out_a.slots is not None and out_b.slots is not None
    assert out_a.action_distribution is not None and out_b.action_distribution is not None

    assert (out_a.micro_grounder_out.topk_boxes_cxcywh - out_b.micro_grounder_out.topk_boxes_cxcywh).abs().max().item() == 0.0
    assert (out_a.micro_grounder_out.presence_logit - out_b.micro_grounder_out.presence_logit).abs().max().item() == 0.0
    assert (out_a.micro_grounder_out.topk_mask_logits_28 - out_b.micro_grounder_out.topk_mask_logits_28).abs().max().item() == 0.0
    assert (out_a.slots.center_3d - out_b.slots.center_3d).abs().max().item() == 0.0
    assert (out_a.slots.cov_3x3 - out_b.slots.cov_3x3).abs().max().item() == 0.0
    assert (out_a.slots.slot_tokens - out_b.slots.slot_tokens).abs().max().item() == 0.0
    assert (out_a.action_distribution.actions_mean - out_b.action_distribution.actions_mean).abs().max().item() == 0.0


def test_v1_action_loss_only_full_gradient_flow() -> None:
    """Pure action_loss ONLY sends nonzero finite gradients through QwenOFT -> slots -> QMG + z_hi + Arm C + Vision LoRA."""
    model = _make_v1_tiny_model(seed=101, vla_head_mode="qwen_oft")
    _open_v1_gates(model, slot_gate=0.35, fusion_gate=0.15)
    # Give lora_b a tiny nonzero nudge OR check lora_b (which ALWAYS gets nonzero grad even when lora_b=0!)
    model.train()

    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=23
    )
    proprio = torch.randn(1, 8)
    actions_gt = torch.randn(1, 8, 7)

    out = model(
        batch["rgb_qwen"],
        batch["rgb_da3"],
        batch["input_ids"],
        attention_mask=batch["attention_mask"],
        prompt_attention_mask=batch["prompt_attention_mask"],
        proprio=proprio,
        return_logits=False,
        return_action_distribution=True,
    )
    assert out.action_distribution is not None and out.action_distribution.actions_mean is not None
    # PURE action loss only — zero LM, zero geo, zero SF2 loss!
    action_loss = (out.action_distribution.actions_mean - actions_gt).pow(2).mean()
    action_loss.backward()

    def _max_grad(mod: nn.Module, substr: str = "") -> float:
        vals = [
            float(p.grad.detach().float().abs().max().item())
            for n, p in mod.named_parameters()
            if p.grad is not None and (not substr or substr in n)
        ]
        assert all(torch.isfinite(torch.tensor(v)) for v in vals), f"Non-finite grad in {substr}"
        return max(vals) if vals else 0.0

    assert _max_grad(model.qwen_oft_head) > 0.0
    assert _max_grad(model.slot_cross_attns) > 0.0
    assert _max_grad(model.frontend.geo_slots) > 0.0
    assert _max_grad(model.frontend.geo_slots, "qmg_bridge") > 0.0
    assert _max_grad(model.micro_grounder) > 0.0
    assert _max_grad(model.micro_grounder, "mask_out") > 0.0
    assert _max_grad(model.micro_grounder, "presence_head") > 0.0
    assert _max_grad(model.frontend.depth_head) > 0.0
    assert _max_grad(model.frontend.pose_head) > 0.0
    assert _max_grad(model.frontend.trunk) > 0.0
    assert _max_grad(model.lm.model.visual, "lora_b") > 0.0
    assert _max_grad(model.lm.model.language_model) > 0.0


def test_v1_structured_se3_exact_equivariance_invariance_and_mirror() -> None:
    """StructuredSE3ControlSlots satisfies <1e-5 SE(3) equivariance/invariance, signed fx<0 mirror parity, and FP32 lock."""
    torch.manual_seed(303)
    bsz, n_views, h, w = 1, 3, 28, 28
    # Random SO(3) rotation via QR with det=+1
    q, r = torch.linalg.qr(torch.randn(3, 3, dtype=torch.float64))
    q = q * torch.sign(torch.diag(r)).unsqueeze(0)
    if torch.linalg.det(q) < 0:
        q[:, 0] *= -1
    R = q.float()
    t = torch.tensor([2.3, -1.7, 4.1], dtype=torch.float32)

    # Synthetic camera extrinsics T_w2c = [R_w2c, t_w2c] and transformed T_w2c' where world x' = R x + t => R_w2c' = R_w2c R^T, t_w2c' = t_w2c - R_w2c R^T t
    R_w2c = torch.eye(3).view(1, 1, 3, 3).repeat(bsz, n_views, 1, 1)
    t_w2c = torch.tensor([[[0.0, 0.0, 0.0], [0.4, 0.1, -0.2], [-0.3, 0.2, 0.3]]], dtype=torch.float32)
    R_w2c_tr = torch.einsum("bnij,kj->bnik", R_w2c, R)  # R_w2c @ R^T
    t_w2c_tr = t_w2c - torch.einsum("bnij,j->bni", R_w2c_tr, t)

    K = torch.tensor([[[28.0, 0.0, 14.0], [0.0, 28.0, 14.0], [0.0, 0.0, 1.0]]]).expand(bsz, n_views, 3, 3).clone()
    z_hi = torch.full((bsz, n_views, h, w), 2.5, dtype=torch.float32)
    z_hi += 0.1 * torch.sin(torch.linspace(0.0, 3.0, w)).view(1, 1, 1, w)
    z_conf = torch.full((bsz, n_views, h, w), 0.9, dtype=torch.float32)
    boxes = torch.tensor([[[[0.5, 0.5, 0.3, 0.3], [0.3, 0.6, 0.2, 0.25]]]]).expand(bsz, n_views, 2, 4).clone()
    masks = torch.zeros(bsz, n_views, 2, 14, 14)
    masks[:, :, :, 3:11, 3:11] = 3.0
    pres = torch.full((bsz, n_views), 2.5)
    peaks = torch.full((bsz, n_views, 2), 0.85)
    vis_sem = torch.randn(bsz, n_views, 4, 4, 32)
    vm = torch.ones((bsz, n_views), dtype=torch.bool)

    bridge_cfg = QMGSE3BridgeConfig(slot_dim=64, mask_size=14)
    bridge = QMGToSE3SlotBridge(bridge_cfg).eval()
    with torch.no_grad():
        out_a = bridge(
            boxes_cxcywh=boxes,
            mask_logits_28=masks,
            presence_logit=pres,
            peak_scores=peaks,
            depth_map=z_hi,
            K_intr=K,
            R_w2c=R_w2c,
            t_w2c=t_w2c,
            depth_conf=z_conf,
            view_mask=vm,
        )
        out_b = bridge(
            boxes_cxcywh=boxes,
            mask_logits_28=masks,
            presence_logit=pres,
            peak_scores=peaks,
            depth_map=z_hi,
            K_intr=K,
            R_w2c=R_w2c_tr,
            t_w2c=t_w2c_tr,
            depth_conf=z_conf,
            view_mask=vm,
        )

    pos_expected = torch.einsum("ij,bj->bi", R, out_a.pos_3d) + t.view(1, 3)
    cov_expected = torch.einsum("ij,bjl,ml->bim", R, out_a.cov_3x3, R)
    cov_sp_expected = torch.einsum("ij,bjl,ml->bim", R, out_a.cov_spatial_3x3, R)

    assert (out_b.pos_3d - pos_expected).abs().max().item() < 1e-5
    assert (out_b.cov_3x3 - cov_expected).abs().max().item() < 1e-5
    assert (out_b.cov_spatial_3x3 - cov_sp_expected).abs().max().item() < 1e-5
    assert (out_b.extent_3d - out_a.extent_3d).abs().max().item() < 1e-5
    assert (out_b.slot_token - out_a.slot_token).abs().max().item() < 1e-5

    # Signed fx < 0 mirror parity on DifferentiableMasklet3DLifter
    lifter = DifferentiableMasklet3DLifter(QMGSE3BridgeConfig(mask_size=14)).eval()
    box_orig = torch.tensor([[[[0.35, 0.5, 0.2, 0.2]]]])
    box_mir = torch.tensor([[[[0.65, 0.5, 0.2, 0.2]]]])
    mask_1 = torch.full((1, 1, 1, 14, 14), 3.0)
    z_flat = torch.full((1, 1, h, w), 2.0)
    c_flat = torch.ones((1, 1, h, w))
    K_pos = K[:, :1].clone()
    K_neg = K[:, :1].clone()
    K_neg[..., 0, 0] = -K_neg[..., 0, 0]  # signed fx < 0 mirror!
    with torch.no_grad():
        la = lifter(box_orig, mask_1, z_flat, K_pos, R_w2c[:, :1], t_w2c[:, :1], depth_conf=c_flat)
        lb = lifter(box_mir, mask_1, z_flat, K_neg, R_w2c[:, :1], t_w2c[:, :1], depth_conf=c_flat)
    # Under u' = W - u and fx' = -fx, (u' - cx)/(-fx) = -(W - u - cx)/fx = (u - cx)/fx when cx = W/2!
    assert (la.mu_world - lb.mu_world).abs().max().item() < 1e-5

    # Strict FP32 lock on StructuredSE3ControlSlots inside SpatialV2Stage2Model even after .bfloat16()
    m = _make_v1_tiny_model(seed=9)
    m.bfloat16()
    assert isinstance(m.frontend.geo_slots, StructuredSE3ControlSlots)
    for n, p in m.frontend.geo_slots.named_parameters():
        assert p.dtype == torch.float32, f"Expected fp32 on StructuredSE3ControlSlots param {n}, got {p.dtype}"


def test_v1_timestamp_causal_arm_c_and_kv_cache_stream_state() -> None:
    """Timestamp block-causal Arm C lets simultaneous cameras attend bidirectionally while blocking future views."""
    ts = torch.tensor([[0.0, 0.0, 1.0, 1.0]])
    vm = torch.ones((1, 4), dtype=torch.bool)
    v_mask = build_timestamp_causal_view_mask(
        1, 4, ts.device, view_mask=vm, timestamps=ts, attention_mode="timestamp_causal"
    )
    assert v_mask is not None
    # Simultaneous (0, 1) attend to each other; neither attends to (2, 3)
    assert bool(v_mask[0, 0, 1]) and bool(v_mask[0, 1, 0])
    assert not bool(v_mask[0, 0, 2]) and not bool(v_mask[0, 1, 3])
    # Later views (2, 3) attend to all four views
    assert bool(v_mask[0, 2].all()) and bool(v_mask[0, 3].all())

    t_mask = build_timestamp_causal_token_mask(
        1, 4, tokens_per_view=3, device=ts.device, view_mask=vm, timestamps=ts, attention_mode="timestamp_causal"
    )
    assert t_mask is not None and tuple(t_mask.shape) == (1, 12, 12)

    torch.manual_seed(55)
    trunk = TinyArmCTrunk(hidden_size=64).eval()
    rgb_a = torch.randn(1, 4, 3, 112, 112)
    # Mutate view 1 (same timestamp as view 0) -> MUST affect view 0
    rgb_mut_sim = rgb_a.clone()
    rgb_mut_sim[:, 1] += 2.0
    # Mutate views 2 & 3 (future timestamps) -> MUST produce EXACT 0.0 drift on views 0 & 1!
    rgb_mut_fut = rgb_a.clone()
    rgb_mut_fut[:, 2:] += 2.0

    with torch.no_grad():
        oa = trunk(rgb_a, timestamps=ts, attention_mode="timestamp_causal")
        o_sim = trunk(rgb_mut_sim, timestamps=ts, attention_mode="timestamp_causal")
        o_fut = trunk(rgb_mut_fut, timestamps=ts, attention_mode="timestamp_causal")

    assert (oa.patch_tokens[:, 0] - o_sim.patch_tokens[:, 0]).abs().max().item() > 1e-4
    assert (oa.patch_tokens[:, :2] - o_fut.patch_tokens[:, :2]).abs().max().item() == 0.0
    assert (oa.z_rel[:, :2] - o_fut.z_rel[:, :2]).abs().max().item() == 0.0
    assert oa.rel_depth_full is not None and tuple(oa.rel_depth_full.shape) == (1, 4, 112, 112)

    # Functional KV cache streaming parity & bounded eviction + StreamState dedup
    empty_kv = ArmCKVCache.empty(max_views=4)
    with torch.no_grad():
        s0 = trunk(rgb_a[:, :2], timestamps=ts[:, :2], attention_mode="timestamp_causal", kv_cache=empty_kv)
        assert s0.next_kv_cache is not None and s0.next_kv_cache.num_cached_views == 2
        s1 = trunk(rgb_a[:, 2:], timestamps=ts[:, 2:], attention_mode="timestamp_causal", kv_cache=s0.next_kv_cache)
        assert s1.next_kv_cache is not None and s1.next_kv_cache.num_cached_views == 4

    assert (s0.patch_tokens - oa.patch_tokens[:, :2]).abs().max().item() < 1e-5
    assert (s1.patch_tokens - oa.patch_tokens[:, 2:]).abs().max().item() < 1e-5

    # Bounded FIFO eviction & StreamState observation deduplication
    tiny_kv = ArmCKVCache.empty(max_views=2)
    with torch.no_grad():
        e0 = trunk(rgb_a[:, :2], timestamps=ts[:, :2], attention_mode="timestamp_causal", kv_cache=tiny_kv)
        e1 = trunk(rgb_a[:, 2:3], timestamps=ts[:, 2:3], attention_mode="timestamp_causal", kv_cache=e0.next_kv_cache)
    assert e1.next_kv_cache is not None and e1.next_kv_cache.num_cached_views == 2

    st = StreamState(episode_id="ep0", arm_c_kv_cache=ArmCKVCache.empty(max_views=2, episode_id="ep0"))
    k0 = ObservationKey(episode_id="ep0", camera_id=0, frame_id=10)
    assert not st.has_seen(0, 10)
    st2 = st.with_observations([k0], arm_c_kv_cache=e1.next_kv_cache, step_inc=1)
    assert st2.has_seen(0, 10) and not st.has_seen(0, 10)  # functional update!


def test_v1_multires_geometry_bridge_and_action_exit_layer() -> None:
    """Multi-resolution Arm C (112px=4x4) + Qwen (192px=6x6 & 256px=8x8) preserves all Qwen tokens + exact L24 exit."""
    model = _make_v1_tiny_model(seed=404, vla_head_mode="qwen_oft")
    _open_v1_gates(model, slot_gate=0.3, fusion_gate=0.2)
    model.eval()

    input_ids = torch.randint(10, 500, (1, 12))
    prompt_mask = torch.ones((1, 12), dtype=torch.bool)
    proprio = torch.randn(1, 8)

    for q_sz, exp_hw in ((192, 6), (256, 8)):
        rgb_q = torch.randn(1, 2, 3, q_sz, q_sz)
        rgb_d = torch.randn(1, 2, 3, 112, 112)  # Arm C stays at 4x4 merged while Qwen is 6x6 or 8x8!
        with torch.no_grad():
            o_full = model(
                rgb_q,
                rgb_d,
                input_ids,
                prompt_attention_mask=prompt_mask,
                proprio=proprio,
                return_logits=False,
                return_action_distribution=True,
                action_exit_layer=None,
            )
            o_l24 = model(
                rgb_q,
                rgb_d,
                input_ids,
                prompt_attention_mask=prompt_mask,
                proprio=proprio,
                return_logits=False,
                return_action_distribution=True,
                action_exit_layer=24,
            )
        assert tuple(o_full.vis_base.shape) == (1, 2, exp_hw * exp_hw, 128)
        assert tuple(o_full.vis_fused.shape) == (1, 2, exp_hw * exp_hw, 128)
        assert o_full.micro_grounder_out is not None
        assert o_full.action_distribution is not None and o_l24.action_distribution is not None
        assert (o_full.action_distribution.actions_mean - o_l24.action_distribution.actions_mean).abs().max().item() == 0.0

    # forward_unified with explicit da3_size_hw decouples Qwen 192px from Arm C 112px cleanly
    rgb_raw = torch.rand(1, 2, 3, 192, 192)
    K_raw = torch.tensor([[[192.0, 0.0, 96.0], [0.0, 192.0, 96.0], [0.0, 0.0, 1.0]]]).expand(1, 2, 3, 3).clone()
    with torch.no_grad():
        o_uni = model.forward_unified(
            rgb_raw,
            input_ids,
            prompt_attention_mask=prompt_mask,
            K=K_raw,
            proprio=proprio,
            da3_size_hw=(112, 112),
            return_logits=False,
            action_exit_layer=24,
        )
    assert tuple(o_uni.vis_fused.shape) == (1, 2, 36, 128)
    assert o_uni.action_distribution is not None


def test_v1_fast_deltanet_solve_triangular_and_triton_guard() -> None:
    """`solve_triangular` matches `reference` fwd+bwd (<1e-4); `triton_fwdsub` fails closed on autograd."""
    from transformers.models.qwen3_5.modeling_qwen3_5 import torch_chunk_gated_delta_rule

    torch.manual_seed(606)
    bsz, seq_len, n_heads, dk, dv = 2, 80, 4, 16, 16
    q = torch.randn(bsz, seq_len, n_heads, dk, requires_grad=True)
    k = torch.randn(bsz, seq_len, n_heads, dk, requires_grad=True)
    v = torch.randn(bsz, seq_len, n_heads, dv, requires_grad=True)
    g = -torch.rand(bsz, seq_len, n_heads) * 0.5
    g.requires_grad_(True)
    beta = torch.sigmoid(torch.randn(bsz, seq_len, n_heads))
    beta.requires_grad_(True)

    fn_tri = make_chunk_gated_delta_rule("solve_triangular", chunk_size=64)
    out_ref, st_ref = torch_chunk_gated_delta_rule(
        q, k, v, g, beta, chunk_size=64, output_final_state=True, use_qk_l2norm_in_kernel=True
    )
    loss_ref = out_ref.pow(2).mean() + st_ref.pow(2).mean()
    grads_ref = torch.autograd.grad(loss_ref, (q, k, v, g, beta))

    q2, k2, v2, g2, b2 = [t.detach().clone().requires_grad_(True) for t in (q, k, v, g, beta)]
    out_tri, st_tri = fn_tri(
        q2, k2, v2, g2, b2, chunk_size=64, output_final_state=True, use_qk_l2norm_in_kernel=True
    )
    loss_tri = out_tri.pow(2).mean() + st_tri.pow(2).mean()
    grads_tri = torch.autograd.grad(loss_tri, (q2, k2, v2, g2, b2))

    assert (out_ref - out_tri).abs().max().item() < 1e-4
    assert (st_ref - st_tri).abs().max().item() < 1e-4
    for gr, gt in zip(grads_ref, grads_tri):
        assert (gr - gt).abs().max().item() < 1e-4

    # Inference-only Triton guard: MUST fail closed whenever autograd is enabled with requires_grad=True
    a_strict = torch.tril(torch.randn(1, 2, 1, 64, 64), diagonal=-1).requires_grad_(True)
    with pytest.raises(RuntimeError, match="inference-only"):
        solve_tril_inv_triton_fwdsub(a_strict)

    # Patching helper hits all 24 linear_attn layers on 32L Qwen3.5
    m = SpatialV2Stage2Model(frontend="arm_c_native", teacher_dim=64, tiny=True, gradient_checkpointing=False)
    patched = install_fast_deltanet_backend(m.lm, backend="solve_triangular", chunk_size=64)
    assert patched == 24


def test_v1_factorized_nav_head_normalization_and_spatial_grads() -> None:
    """FactorizedNavActionHead normalizes p(STOP)+sum p(move)=1 and backprops into native depth & SE(3) slots."""
    model = _make_v1_tiny_model(
        seed=808,
        vla_head_mode="nav_head",
        factorized_stop=True,
        native_spatial_conditioning=True,
    )
    assert isinstance(model.nav_action_head, FactorizedNavActionHead)
    _open_v1_gates(model, slot_gate=0.3, fusion_gate=0.15)
    with torch.no_grad():
        assert model.nav_action_head.spatial_gate is not None
        model.nav_action_head.spatial_gate.fill_(0.5)
    model.train()

    batch, _ = build_synthetic_stage2_batch(
        batch_size=2, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=31
    )
    batch["nav_action_gt"] = torch.tensor([0, 2], dtype=torch.long)
    batch["polar_subgoal_gt"] = torch.randn(2, 3)

    out = model(
        batch["rgb_qwen"],
        batch["rgb_da3"],
        batch["input_ids"],
        attention_mask=batch["attention_mask"],
        prompt_attention_mask=batch["prompt_attention_mask"],
        return_logits=False,
        return_action_distribution=True,
    )
    assert out.action_distribution is not None and out.action_distribution.nav_logits is not None
    probs = torch.exp(out.action_distribution.nav_logits.float())
    assert (probs.sum(dim=-1) - 1.0).abs().max().item() < 1e-5
    assert bool((probs >= 0.0).all())

    # Loss backward through nav_head ONLY -> verifies gradients flow into depth_head & StructuredSE3ControlSlots
    nav_loss = torch.nn.functional.nll_loss(
        out.action_distribution.nav_logits.float(), batch["nav_action_gt"]
    )
    nav_loss.backward()
    assert any(p.grad is not None and p.grad.abs().max().item() > 0.0 for p in model.nav_action_head.freespace_enc.parameters())
    assert any(p.grad is not None and p.grad.abs().max().item() > 0.0 for p in model.frontend.depth_head.parameters())
    assert any(p.grad is not None and p.grad.abs().max().item() > 0.0 for p in model.frontend.geo_slots.parameters())


def _fsdp2_v1_worker(rank: int, world_size: int, port: int, bundle_dir: str, out_file: str) -> None:
    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    os.environ["RANK"] = str(rank)
    os.environ["WORLD_SIZE"] = str(world_size)
    dist.init_process_group(backend="gloo", rank=rank, world_size=world_size)
    try:
        # Identical seed across ranks BEFORE FSDP2 sharding!
        model = _make_v1_tiny_model(
            seed=909,
            vla_head_mode="qwen_oft",
            attention_mode="timestamp_causal",
            fast_deltanet_backend="solve_triangular",
            gradient_checkpointing=True,
        )
        _open_v1_gates(model, slot_gate=0.3, fusion_gate=0.15)
        model.train()

        # FP32 master weights + FSDP2 sharding (BF16 compute policy, FP32 GatedDeltaNet + StructuredSE3 slots)
        counts = apply_fsdp2_mixed_precision(model)
        assert counts["bf16_groups"] > 0 and counts["fp32_groups"] > 0

        opt = torch.optim.AdamW(model.build_param_groups(lm_lr=1e-5, frontend_lr=5e-5, head_lr=2e-4))
        before = model.snapshot_subsystem_checksums()

        # Asymmetric view_mask across ranks (rank 0: all valid, rank 1: view 1 invalid!)
        batch, _ = build_synthetic_stage2_batch(
            batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=40 + rank
        )
        batch["proprio"] = torch.randn(1, 8)
        batch["actions_gt"] = torch.randn(1, 8, 7)
        vm = torch.tensor([[True, True]] if rank == 0 else [[True, False]], dtype=torch.bool)

        out, loss, loss_dict = model(
            batch["rgb_qwen"],
            batch["rgb_da3"],
            batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            view_mask=vm,
            batch=batch,
            return_logits=False,
        )
        assert torch.isfinite(loss)
        assert out.micro_grounder_out is not None
        assert out.slots is not None

        opt.zero_grad(set_to_none=True)
        loss.backward()
        grad_norm = torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
        assert torch.isfinite(grad_norm)
        opt.step()
        model.optimizer_steps += 1
        trained_subs = model.record_trained_subsystems_delta(before, is_dist=True, device=torch.device("cpu"))

        # Export consolidated bundle cleanly from 2-rank FSDP2
        exp_info = export_consolidated_bundle(
            bundle_dir=Path(bundle_dir),
            model=model,
            is_dist=True,
            sharding="fsdp2",
            rank=rank,
        )
        dist.barrier()

        if rank == 0:
            # Cold-reload offline with strict=True and verify exact parity + metadata
            reloaded, meta = cold_load_consolidated_bundle(
                Path(bundle_dir), device="cpu", dtype=torch.float32, offline=True, verify_sha256=True
            )
            reloaded.eval()
            verify_gated_deltanet_fp32(reloaded, expected_count=72)
            assert reloaded.micro_grounder is not None
            assert reloaded.slots_implementation == "structured_se3"
            assert reloaded.vision_lora_info["enabled"] is True
            assert reloaded.fast_deltanet_layers_patched == 24
            assert reloaded.optimizer_steps == 1
            assert reloaded.trained_subsystems == trained_subs
            assert all(trained_subs.values()), f"Expected all subsystems trained, got {trained_subs}"

            # Forward check on cold-reloaded model
            b_eval, _ = build_synthetic_stage2_batch(
                batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=777
            )
            with torch.no_grad():
                o_eval = reloaded(
                    b_eval["rgb_qwen"],
                    b_eval["rgb_da3"],
                    b_eval["input_ids"],
                    attention_mask=b_eval["attention_mask"],
                    prompt_attention_mask=b_eval["prompt_attention_mask"],
                    proprio=torch.randn(1, 8),
                    return_logits=True,
                    return_action_distribution=True,
                )
            assert o_eval.logits is not None and torch.isfinite(o_eval.logits).all()
            assert o_eval.action_distribution is not None and torch.isfinite(o_eval.action_distribution.actions_mean).all()
            assert o_eval.micro_grounder_out is not None and torch.isfinite(o_eval.micro_grounder_out.presence_logit).all()
            assert o_eval.slots is not None and torch.isfinite(o_eval.slots.center_3d).all()

            Path(out_file).write_text(f"OK trained_subs={trained_subs} fp32={meta['verified_fp32_count']}\n")
    finally:
        dist.destroy_process_group()


def test_v1_fsdp2_2rank_gloo_full_v1_and_cold_reload_parity() -> None:
    """Real 2-rank Gloo FSDP2 forward/backward/step + asymmetric view_mask + offline cold-reload for full v1.0."""
    port = _find_free_port()
    with tempfile.TemporaryDirectory() as td:
        bdir = str(Path(td) / "v1_bundle")
        out_f = str(Path(td) / "status.txt")
        mp.spawn(_fsdp2_v1_worker, args=(2, port, bdir, out_f), nprocs=2, join=True)
        txt = Path(out_f).read_text().strip()
        assert txt.startswith("OK "), f"Unexpected worker output: {txt}"


def test_v1_canonical_contact_default_off_zero_overhead() -> None:
    """Default `canonical_contact_conditioning=False` allocates 0 extra params, exact 0.0 legacy diff, and zero .detach()/eigenvectors."""
    import ast
    import inspect
    from spatial_v2.config import VLAActionHeadConfig

    default_cfg = VLAActionHeadConfig()
    assert default_cfg.canonical_contact_conditioning is False
    assert default_cfg.canonical_pair_consistency_weight == 0.35
    assert default_cfg.canonical_contact_aux_weight == 0.50

    torch.manual_seed(2026)
    m_off_a = SpatialV2Stage2Model(
        frontend="arm_c_native",
        teacher_dim=64,
        vla_head_mode="qwen_oft",
        tiny=True,
        gradient_checkpointing=False,
    ).eval()
    assert m_off_a.qwen_oft_head is not None
    assert m_off_a.qwen_oft_head.canonical_contact is None
    assert not any("canonical_contact" in k for k in m_off_a.state_dict().keys())

    torch.manual_seed(2026)
    m_off_b = SpatialV2Stage2Model(
        frontend="arm_c_native",
        teacher_dim=64,
        vla_head_mode="qwen_oft",
        canonical_contact_conditioning=False,
        tiny=True,
        gradient_checkpointing=False,
    ).eval()
    assert list(m_off_a.state_dict().keys()) == list(m_off_b.state_dict().keys())

    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=91
    )
    proprio = torch.randn(1, 8)
    with torch.no_grad():
        oa = m_off_a(
            batch["rgb_qwen"],
            batch["rgb_da3"],
            batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            proprio=proprio,
            return_logits=False,
            return_action_distribution=True,
        )
        ob = m_off_b(
            batch["rgb_qwen"],
            batch["rgb_da3"],
            batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            proprio=proprio,
            return_logits=False,
            return_action_distribution=True,
        )
    assert oa.action_distribution is not None and ob.action_distribution is not None
    assert oa.action_distribution.p_target_base is None
    assert oa.action_distribution.p_ref_base is None
    assert oa.action_distribution.r_target is None
    assert oa.action_distribution.r_ref is None
    assert (oa.action_distribution.actions_mean - ob.action_distribution.actions_mean).abs().max().item() == 0.0

    # AST audit: ZERO `.detach()` and ZERO eigenvector/SVD ops in compute_canonical_contact_descriptor & CanonicalContactHead!
    for obj in (compute_canonical_contact_descriptor, CanonicalContactHead):
        src = inspect.getsource(obj)
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in ("detach", "eigh", "eig", "eigvalsh", "svd", "svdvals"), (
                    f"Forbidden op `{node.attr}` found in {obj.__name__}"
                )

    # Confirm spatial_v2_v1 VLA preset enables canonical_contact_conditioning automatically for qwen_oft!
    v1_cfg = SpatialV2UnifiedConfig.spatial_v2_v1(vla_head_mode="qwen_oft", tiny=True)
    assert v1_cfg.vla_head.canonical_contact_conditioning is True
    v1_nav_cfg = SpatialV2UnifiedConfig.spatial_v2_v1(vla_head_mode="nav_head", tiny=True)
    assert v1_nav_cfg.vla_head.canonical_contact_conditioning is False


def test_v1_canonical_contact_se3_camera_extrinsic_invariance() -> None:
    """Exact <1e-5 SE(3) camera-extrinsic invariance of p_target_base, r_target, r_ref, and decoded a_canon + smooth r_target=0 grads."""
    torch.manual_seed(2027)
    bsz, n_views, h, w = 2, 2, 28, 28
    # Random SO(3) camera-frame / world-gauge transform (R, t) with det=+1
    q, r = torch.linalg.qr(torch.randn(3, 3, dtype=torch.float64))
    q = q * torch.sign(torch.diag(r)).unsqueeze(0)
    if torch.linalg.det(q) < 0:
        q[:, 0] *= -1
    R_cam = q.float()
    t_cam = torch.tensor([1.8, -0.9, 2.7], dtype=torch.float32)

    # Camera-frame poses in world A vs camera-extrinsic-shifted world B, with matching world_to_base_T
    R_w2c_a = torch.eye(3).view(1, 1, 3, 3).repeat(bsz, n_views, 1, 1)
    t_w2c_a = torch.tensor([[0.0, 0.0, 0.0], [0.35, -0.15, 0.25]], dtype=torch.float32).unsqueeze(0).expand(bsz, -1, -1).clone()
    R_w2c_b = torch.einsum("bnij,kj->bnik", R_w2c_a, R_cam)
    t_w2c_b = t_w2c_a - torch.einsum("bnij,j->bni", R_w2c_b, t_cam)

    # World-to-base transforms: base = T_b_wA @ x_wA = T_b_wB @ (R_cam x_wA + t_cam) => R_bB = R_bA R_cam^T, t_bB = t_bA - R_bA R_cam^T t_cam
    T_bw_a = torch.eye(4, dtype=torch.float64).unsqueeze(0).repeat(bsz, 1, 1)
    T_bw_a[:, :3, 3] = torch.tensor([0.2, -0.1, 0.9], dtype=torch.float64)
    T_cam_d = torch.eye(4, dtype=torch.float64)
    T_cam_d[:3, :3] = R_cam.double()
    T_cam_d[:3, 3] = t_cam.double()
    T_cam_inv = torch.linalg.inv(T_cam_d).unsqueeze(0).expand(bsz, -1, -1)
    T_bw_b = torch.bmm(T_bw_a, T_cam_inv)

    K = torch.tensor([[[28.0, 0.0, 14.0], [0.0, 28.0, 14.0], [0.0, 0.0, 1.0]]]).expand(bsz, n_views, 3, 3).clone()
    z_hi = torch.full((bsz, n_views, h, w), 1.8, dtype=torch.float32)
    z_conf = torch.full((bsz, n_views, h, w), 0.9, dtype=torch.float32)
    boxes = torch.tensor([[[[0.45, 0.5, 0.25, 0.25], [0.65, 0.45, 0.2, 0.2]]]]).expand(bsz, n_views, 2, 4).clone()
    masks = torch.full((bsz, n_views, 2, 14, 14), 3.0)
    pres = torch.full((bsz, n_views), 2.5)
    peaks = torch.full((bsz, n_views, 2), 0.85)
    vm = torch.ones((bsz, n_views), dtype=torch.bool)

    bridge = QMGToSE3SlotBridge(QMGSE3BridgeConfig(slot_dim=64, mask_size=14)).eval()
    with torch.no_grad():
        ba = bridge(boxes, masks, pres, peaks, z_hi, K, R_w2c_a, t_w2c_a, depth_conf=z_conf, view_mask=vm)
        bb = bridge(boxes, masks, pres, peaks, z_hi, K, R_w2c_b, t_w2c_b, depth_conf=z_conf, view_mask=vm)

        # Lift into robot-base frame using exact fp64->fp32 T_base_world
        def _to_base(pos_w: torch.Tensor, cov_w: torch.Tensor, T_bw: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
            Rw = T_bw[:, :3, :3]
            tw = T_bw[:, :3, 3]
            pb = (torch.einsum("bij,bkj->bki", Rw, pos_w.double()) + tw[:, None, :]).float()
            cb = torch.einsum("bij,bkjl,bml->bkim", Rw, cov_w.double(), Rw).float()
            return pb, cb

        # Build 4 entity slots per sample in world A vs world B
        pos_w_a = torch.stack([ba.pos_3d, ba.pos_3d + torch.tensor([0.15, -0.1, 0.05]), ba.pos_3d + torch.tensor([-0.1, 0.2, 0.0]), ba.pos_3d + torch.tensor([0.05, 0.15, -0.05])], dim=1)
        pos_w_b = torch.einsum("ij,bkj->bki", R_cam, pos_w_a) + t_cam.view(1, 1, 3)
        cov_w_a = ba.cov_3x3.unsqueeze(1).expand(bsz, 4, 3, 3).clone()
        cov_w_b = torch.einsum("ij,bkjl,ml->bkim", R_cam, cov_w_a, R_cam)

        pos_base_a, cov_base_a = _to_base(pos_w_a, cov_w_a, T_bw_a)
        pos_base_b, cov_base_b = _to_base(pos_w_b, cov_w_b, T_bw_b)
        lsig_a = 0.5 * torch.log(((cov_base_a[..., 0, 0] + cov_base_a[..., 1, 1] + cov_base_a[..., 2, 2]) / 3.0).clamp(min=1e-6))
        lsig_b = 0.5 * torch.log(((cov_base_b[..., 0, 0] + cov_base_b[..., 1, 1] + cov_base_b[..., 2, 2]) / 3.0).clamp(min=1e-6))
        s_tok_a = ba.slot_token.unsqueeze(1).expand(bsz, 4, 64).clone()
        s_tok_b = bb.slot_token.unsqueeze(1).expand(bsz, 4, 64).clone()
        s_conf = torch.full((bsz, 4), 0.9)

        head = CanonicalContactHead(d_model=64, slot_dim=64, chunk_size=8, action_dim=7, num_heads=4).eval()
        mem = torch.randn(bsz, 10, 64)
        proprio = torch.randn(bsz, 8)
        gvel = torch.randn(bsz, 3)

        ca = head(mem, pos_base_a, lsig_a, s_conf, s_tok_a, proprio=proprio, gripper_vel=gvel)
        cb = head(mem, pos_base_b, lsig_b, s_conf, s_tok_b, proprio=proprio, gripper_vel=gvel)

    assert (ca["p_target_base"] - cb["p_target_base"]).abs().max().item() < 1e-5
    assert (ca["p_ref_base"] - cb["p_ref_base"]).abs().max().item() < 1e-5
    assert (ca["r_target"] - cb["r_target"]).abs().max().item() < 1e-5
    assert (ca["r_ref"] - cb["r_ref"]).abs().max().item() < 1e-5
    assert (ca["canon_desc"] - cb["canon_desc"]).abs().max().item() < 1e-5
    assert (ca["a_canon"] - cb["a_canon"]).abs().max().item() < 1e-5

    # Smooth finite gradients even at exact contact singularity r_target == 0 and r_ref == 0!
    p_same = torch.tensor([[0.3, -0.2, 0.95]], requires_grad=True)
    z0 = torch.zeros((1, 1), requires_grad=True)
    desc, rt, rr = compute_canonical_contact_descriptor(
        p_same, p_same, z0, torch.ones((1, 1)), z0, torch.ones((1, 1)),
        p_same, torch.zeros((1, 3)), torch.full((1, 1), 0.04),
    )
    assert rt.abs().max().item() == 0.0 and rr.abs().max().item() == 0.0
    desc.pow(2).sum().backward()
    assert p_same.grad is not None and bool(torch.isfinite(p_same.grad).all())


def test_v1_canonical_contact_action_loss_only_full_gradient_flow() -> None:
    """With LM slot_gates=0.0, pure action_loss ONLY flows gradients through CanonicalContactHead -> StructuredSE3ControlSlots -> QMG + z_hi + Arm C!"""
    model = _make_v1_tiny_model(seed=2028, vla_head_mode="qwen_oft")
    assert model.qwen_oft_head is not None and model.qwen_oft_head.canonical_contact is not None
    # Deliberately keep ALL LM slot cross-attn gates AND frontend fusion_gate at ZERO!
    # The ONLY path from action_loss to slots / QMG / depth / pose / Arm C is through CanonicalContactHead!
    model.set_all_gates_zero()
    model.train()

    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=51
    )
    proprio = torch.randn(1, 8)
    gripper_vel = torch.randn(1, 3)
    actions_gt = torch.randn(1, 8, 7)

    out = model(
        batch["rgb_qwen"],
        batch["rgb_da3"],
        batch["input_ids"],
        attention_mask=batch["attention_mask"],
        prompt_attention_mask=batch["prompt_attention_mask"],
        proprio=proprio,
        gripper_vel=gripper_vel,
        return_logits=False,
        return_action_distribution=True,
    )
    ad = out.action_distribution
    assert ad is not None and ad.actions_mean is not None
    assert ad.p_target_base is not None and ad.p_ref_base is not None
    assert ad.r_target is not None and ad.r_ref is not None

    action_loss = (ad.actions_mean - actions_gt).pow(2).mean()
    action_loss.backward()

    def _max_grad(mod: nn.Module) -> float:
        vals = [float(p.grad.detach().float().abs().max().item()) for p in mod.parameters() if p.grad is not None]
        assert vals and all(torch.isfinite(torch.tensor(v)) for v in vals)
        return max(vals)

    assert _max_grad(model.qwen_oft_head.canonical_contact) > 0.0
    assert _max_grad(model.frontend.geo_slots) > 0.0
    assert _max_grad(model.frontend.geo_slots.qmg_bridge) > 0.0
    assert _max_grad(model.micro_grounder) > 0.0
    assert _max_grad(model.frontend.depth_head) > 0.0
    assert _max_grad(model.frontend.pose_head) > 0.0
    assert _max_grad(model.frontend.trunk) > 0.0


def test_v1_canonical_contact_paired_consistency_aux_loss_and_cold_reload() -> None:
    """Paired-view consistency + offline 3D contact aux loss finiteness + FSDP2/cold-reload parity for CanonicalContactHead."""
    model = _make_v1_tiny_model(seed=2029, vla_head_mode="qwen_oft")
    _open_v1_gates(model, slot_gate=0.25, fusion_gate=0.15)
    model.train()

    batch1, _ = build_synthetic_stage2_batch(
        batch_size=2, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=61
    )
    batch2, _ = build_synthetic_stage2_batch(
        batch_size=2, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=62
    )
    proprio = torch.randn(2, 8)
    gvel = torch.randn(2, 3)
    act_gt = torch.randn(2, 8, 7)
    p_tgt_gt = torch.randn(2, 3) * 0.3 + torch.tensor([0.1, 0.0, 0.95])
    p_ref_gt = torch.randn(2, 3) * 0.3 + torch.tensor([-0.1, 0.1, 0.95])

    # Run paired cam2 view (live graph!) then cam1 with offline contact aux + paired-view consistency loss!
    out2 = model(
        batch2["rgb_qwen"],
        batch2["rgb_da3"],
        batch1["input_ids"],
        attention_mask=batch1["attention_mask"],
        prompt_attention_mask=batch1["prompt_attention_mask"],
        proprio=proprio,
        gripper_vel=gvel,
        return_logits=False,
        return_action_distribution=True,
    )
    assert out2.action_distribution is not None

    batch1["proprio"] = proprio
    batch1["gripper_vel"] = gvel
    batch1["actions_gt"] = act_gt
    batch1["p_target_gt"] = p_tgt_gt
    batch1["p_ref_gt"] = p_ref_gt
    batch1["paired_dist_out"] = out2.action_distribution

    out1, loss, loss_dict = model(
        batch1["rgb_qwen"],
        batch1["rgb_da3"],
        batch1["input_ids"],
        attention_mask=batch1["attention_mask"],
        prompt_attention_mask=batch1["prompt_attention_mask"],
        batch=batch1,
        return_logits=False,
    )
    assert torch.isfinite(loss) and float(loss_dict["l_vla_aux"].item()) > 0.0
    assert out1.action_distribution is not None and out1.action_distribution.r_target is not None
    loss.backward()
    for n, p in model.qwen_oft_head.canonical_contact.named_parameters():
        assert p.grad is not None and bool(torch.isfinite(p.grad).all()), f"Bad grad on {n}"

    # Verify BOTH consolidated bundle (`cold_load_consolidated_bundle`) AND unified bundle (`load_unified_bundle`)
    # roundtrip CanonicalContactHead with strict=True and exact <1e-5 parity!
    model.eval()
    with torch.no_grad():
        ref = model(
            batch1["rgb_qwen"][:1],
            batch1["rgb_da3"][:1],
            batch1["input_ids"][:1],
            attention_mask=batch1["attention_mask"][:1],
            prompt_attention_mask=batch1["prompt_attention_mask"][:1],
            proprio=proprio[:1],
            gripper_vel=gvel[:1],
            return_logits=False,
            return_action_distribution=True,
        )
    assert ref.action_distribution is not None and ref.action_distribution.r_target is not None

    with tempfile.TemporaryDirectory() as td:
        cdir = Path(td) / "consolidated"
        udir = Path(td) / "unified"
        export_consolidated_bundle(bundle_dir=cdir, model=model, is_dist=False, sharding="none", rank=0)
        model.save_unified_bundle(udir)

        rel_c, _ = cold_load_consolidated_bundle(cdir, device="cpu", dtype=torch.float32, offline=True, verify_sha256=True)
        rel_u = SpatialV2Stage2Model.load_unified_bundle(udir, device="cpu", param_dtype=torch.float32, strict=True)
        rel_c.eval()
        rel_u.eval()
        assert rel_c.qwen_oft_head is not None and rel_c.qwen_oft_head.canonical_contact is not None
        assert rel_u.qwen_oft_head is not None and rel_u.qwen_oft_head.canonical_contact is not None

        for rel in (rel_c, rel_u):
            with torch.no_grad():
                ro = rel(
                    batch1["rgb_qwen"][:1],
                    batch1["rgb_da3"][:1],
                    batch1["input_ids"][:1],
                    attention_mask=batch1["attention_mask"][:1],
                    prompt_attention_mask=batch1["prompt_attention_mask"][:1],
                    proprio=proprio[:1],
                    gripper_vel=gvel[:1],
                    return_logits=False,
                    return_action_distribution=True,
                )
            assert ro.action_distribution is not None
            assert (ro.action_distribution.actions_mean - ref.action_distribution.actions_mean).abs().max().item() < 1e-5
            assert (ro.action_distribution.p_target_base - ref.action_distribution.p_target_base).abs().max().item() < 1e-5
            assert (ro.action_distribution.r_target - ref.action_distribution.r_target).abs().max().item() < 1e-5
            assert (ro.action_distribution.r_ref - ref.action_distribution.r_ref).abs().max().item() < 1e-5


# ===========================================================================
# Spatial-V2 v1.1 Full-Stack Verification Suites (CPU-Only + 2-Rank FSDP2)
# ===========================================================================


def test_v11_relational_slots_budget_se3_mirror_p05_and_topk_entropy() -> None:
    """QueryConditionedSE3RelationalSlots: <1M params, 1D FSDP2 params, <1e-5 SE(3), exact O(3) mirror, P0.5=0.0, sharp top-k."""
    torch.manual_seed(1101)
    rel_full = QueryConditionedSE3RelationalSlots(
        slot_dim=256,
        d_prompt_in=256,
        d_sem_in=256,
        d_model=128,
        n_heads=4,
        relational_topk_slots=4,
        relational_tau_max=64.0,
    ).eval()

    n_params = sum(p.numel() for p in rel_full.parameters())
    assert n_params < 1_000_000, f"Expected < 1M params at full 9B scale, got {n_params:,}"
    for name, p in rel_full.named_parameters():
        assert p.ndim >= 1, f"0-D scalar parameter {name!r} is unsafe under FSDP2!"

    bsz, seq_l, k_ent, n_views = 2, 12, 31, 4
    prompt_tokens = torch.randn(bsz, seq_l, 256)
    prompt_mask = torch.zeros((bsz, seq_l), dtype=torch.bool)
    prompt_mask[:, :8] = True  # [0..7] prompt, [8..11] masked gold-answer / pad
    obj_pos = torch.randn(bsz, k_ent, 3) * 2.0
    obj_extent = torch.rand(bsz, k_ent, 3) * 0.8 + 0.15
    obj_cov_inv = torch.randn(bsz, k_ent, 4)
    obj_temp = torch.rand(bsz, k_ent, 5)
    obj_sem = torch.randn(bsz, k_ent, 256)
    obj_valid = torch.ones((bsz, k_ent), dtype=torch.bool)
    cam_pos = torch.randn(bsz, n_views, 3) * 1.5
    raw_fwd = torch.randn(bsz, n_views, 2)
    cam_fwd_xy = raw_fwd / raw_fwd.norm(dim=-1, keepdim=True).clamp(min=1e-5)
    cam_meta = torch.rand(bsz, n_views, 5)
    cam_meta[..., 0] = 1.0
    cam_valid = torch.ones((bsz, n_views), dtype=torch.bool)

    # Arbitrary gravity-preserving rigid world transform (R_z(theta), t_0)
    theta = 1.2345
    c_th, s_th = math.cos(theta), math.sin(theta)
    Rz = torch.tensor([[c_th, -s_th, 0.0], [s_th, c_th, 0.0], [0.0, 0.0, 1.0]], dtype=torch.float32)
    t0 = torch.tensor([3.7, -2.1, 1.4], dtype=torch.float32)

    obj_pos_rot = torch.einsum("ij,bkj->bki", Rz, obj_pos) + t0.view(1, 1, 3)
    cam_pos_rot = torch.einsum("ij,bnj->bni", Rz, cam_pos) + t0.view(1, 1, 3)
    cam_fwd_rot = torch.einsum("ij,bnj->bni", Rz[:2, :2], cam_fwd_xy)

    # Gravity-preserving O(3) reflection (x, y, z) -> (-x, y, z)
    obj_pos_mir = obj_pos.clone()
    obj_pos_mir[..., 0] = -obj_pos_mir[..., 0]
    cam_pos_mir = cam_pos.clone()
    cam_pos_mir[..., 0] = -cam_pos_mir[..., 0]
    cam_fwd_mir = cam_fwd_xy.clone()
    cam_fwd_mir[..., 0] = -cam_fwd_mir[..., 0]

    # P0.5 mutated masked tokens (answer + padding)
    prompt_mut = prompt_tokens.clone()
    prompt_mut[:, 8:, :] = prompt_mut[:, 8:, :] + 50.0

    with torch.no_grad():
        oa = rel_full(
            prompt_tokens, prompt_mask, obj_pos, obj_extent, obj_cov_inv, obj_temp, obj_sem, obj_valid,
            cam_pos, cam_fwd_xy, cam_meta, cam_valid,
        )
        ob = rel_full(
            prompt_tokens, prompt_mask, obj_pos_rot, obj_extent, obj_cov_inv, obj_temp, obj_sem, obj_valid,
            cam_pos_rot, cam_fwd_rot, cam_meta, cam_valid,
        )
        om = rel_full(
            prompt_tokens, prompt_mask, obj_pos_mir, obj_extent, obj_cov_inv, obj_temp, obj_sem, obj_valid,
            cam_pos_mir, cam_fwd_mir, cam_meta, cam_valid,
        )
        op = rel_full(
            prompt_mut, prompt_mask, obj_pos, obj_extent, obj_cov_inv, obj_temp, obj_sem, obj_valid,
            cam_pos, cam_fwd_xy, cam_meta, cam_valid,
        )

    assert tuple(oa["rel_tokens"].shape) == (bsz, 4, 256)
    assert (oa["rel_tokens"] - ob["rel_tokens"]).abs().max().item() < 1e-5
    assert (oa["cos_chiral"] - ob["cos_chiral"]).abs().max().item() < 1e-5
    assert (oa["sin_chiral"] - ob["sin_chiral"]).abs().max().item() < 1e-5

    # Exact O(3) mirror antisymmetry on sin_chiral and invariance on cos_chiral
    assert oa["sin_chiral"].abs().max().item() > 1e-3
    assert (om["sin_chiral"] + oa["sin_chiral"]).abs().max().item() < 1e-5
    assert (om["cos_chiral"] - oa["cos_chiral"]).abs().max().item() < 1e-5

    # Strict P0.5 zero leakage (exact 0.0)
    assert (op["rel_tokens"] - oa["rel_tokens"]).abs().max().item() == 0.0

    # Sharp top-k entropy reduction (`topk=4` strictly lower than `topk=0` over 31 entities, <= log(4))
    rel_notopk = QueryConditionedSE3RelationalSlots(
        slot_dim=256, d_prompt_in=256, d_sem_in=256, d_model=128, n_heads=4,
        relational_topk_slots=0, relational_tau_max=64.0,
    ).eval()
    rel_notopk.load_state_dict(rel_full.state_dict(), strict=True)
    with torch.no_grad():
        on = rel_notopk(
            prompt_tokens, prompt_mask, obj_pos, obj_extent, obj_cov_inv, obj_temp, obj_sem, obj_valid,
            cam_pos, cam_fwd_xy, cam_meta, cam_valid,
        )
    assert float(oa["ent_alpha"].max().item()) <= math.log(4.0) + 1e-4
    assert float(oa["ent_alpha"].mean().item()) < float(on["ent_alpha"].mean().item())

    # Differentiable gradient flow into geometry + semantics + prompt
    rel_full.train()
    p_g = prompt_tokens.clone().requires_grad_(True)
    pos_g = obj_pos.clone().requires_grad_(True)
    sem_g = obj_sem.clone().requires_grad_(True)
    cam_g = cam_pos.clone().requires_grad_(True)
    og = rel_full(
        p_g, prompt_mask, pos_g, obj_extent, obj_cov_inv, obj_temp, sem_g, obj_valid,
        cam_g, cam_fwd_xy, cam_meta, cam_valid,
    )
    og["rel_tokens"].pow(2).mean().backward()
    for t_in in (p_g, pos_g, sem_g, cam_g):
        assert t_in.grad is not None and bool(torch.isfinite(t_in.grad).all()) and t_in.grad.abs().max().item() > 0.0


def test_v11_structured_slots_real_4d_pooling_grad_flow() -> None:
    """StructuredSE3ControlSlots differentiably pools real `p_stat` & `delta_p_obj` (ZERO hardcoded 1.0/0.0!) and emits 36 slots."""
    from spatial_v2.config import build_viewset_batch
    from spatial_v2.native_depth import NativeGeometryOutput

    model = _make_v1_tiny_model(seed=1102, vla_head_mode="none")
    model.train()
    assert isinstance(model.frontend.geo_slots, StructuredSE3ControlSlots)
    assert model.frontend.geo_slots.relational_slots is not None

    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=12, vocab_size=1024, seed=112
    )
    viewset = build_viewset_batch(mode="video", batch_size=1, num_views=2, device=batch["rgb_da3"].device)
    front_out = model.frontend(batch["rgb_da3"], viewset=viewset, defer_slots=True)
    assert front_out.trunk_out is not None and front_out.native_geo is not None

    # Replace depth_out.p_stat & delta_p_obj with live leaf tensors requiring grad
    pstat_live = (0.25 + 0.5 * torch.rand_like(front_out.native_geo.depth_out.p_stat)).detach().requires_grad_(True)
    flow_live = (0.4 * torch.randn_like(front_out.native_geo.depth_out.delta_p_obj)).detach().requires_grad_(True)
    front_out.native_geo.depth_out.p_stat = pstat_live
    front_out.native_geo.depth_out.delta_p_obj = flow_live
    assert isinstance(front_out.native_geo, NativeGeometryOutput)

    txt_emb = model.lm.model.language_model.embed_tokens(batch["input_ids"])
    slots_out = model.frontend.run_slots(
        rgb_da3=batch["rgb_da3"],
        trunk_out=front_out.trunk_out,
        geo_out=front_out.native_geo,
        viewset=viewset,
        text_embeds=txt_emb,
        text_attention_mask=batch["prompt_attention_mask"].bool(),
        streaming_causal=True,
    )
    assert tuple(slots_out.slot_tokens.shape) == (1, 36, 64)
    assert tuple(slots_out.slot_tokens_per_view.shape) == (1, 2, 36, 64)
    assert slots_out.rel_tokens is not None and tuple(slots_out.rel_tokens.shape) == (1, 4, 64)
    assert float(slots_out.rigidity_p_stat.max().item()) < 0.99
    assert float(slots_out.world_disp_4d.abs().max().item()) > 1e-4

    slots_out.slot_tokens.pow(2).mean().backward()
    assert pstat_live.grad is not None and bool(torch.isfinite(pstat_live.grad).all()) and pstat_live.grad.abs().max().item() > 0.0
    assert flow_live.grad is not None and bool(torch.isfinite(flow_live.grad).all()) and flow_live.grad.abs().max().item() > 0.0


def test_v11_whole_vis_mask25_slot_gate_init_and_legacy_parity() -> None:
    """Verify legacy default-off 0.0 parity, `slot_gate_init=0.25` + `3.0x` LR group, and `WholeVisMask25` train-only behavior."""
    torch.manual_seed(1103)
    m_leg = SpatialV2Stage2Model(frontend="arm_c_native", teacher_dim=64, tiny=True, gradient_checkpointing=False).eval()
    assert m_leg.enable_relational_slots is False
    assert m_leg.slot_gate_init == 0.0
    assert m_leg.whole_vis_mask_prob == 0.0
    assert not any("relational_slots" in k for k in m_leg.state_dict().keys())
    for sca in m_leg.slot_cross_attns.values():
        assert float(sca.slot_gate.item()) == 0.0
    pg_leg = {g["name"]: g for g in m_leg.build_param_groups(lm_lr=1e-5, frontend_lr=5e-5, head_lr=2e-4)}
    assert "slot_gate_no_decay" not in pg_leg

    # Preset `spatial_v2_v1` enables relational slots, slot_gate_init=0.25, whole_vis_mask_prob=0.25, and 3x gate LR
    m_v1 = _make_v1_tiny_model(seed=1103, vla_head_mode="none")
    assert m_v1.enable_relational_slots is True
    assert m_v1.slot_gate_init == 0.25
    assert m_v1.whole_vis_mask_prob == 0.25
    for sca in m_v1.slot_cross_attns.values():
        assert abs(float(sca.slot_gate.item()) - 0.25) < 1e-6
    pg_v1 = {g["name"]: g for g in m_v1.build_param_groups(lm_lr=1e-5, frontend_lr=5e-5, head_lr=2e-4, slot_gate_lr_mult=3.0)}
    assert "slot_gate_no_decay" in pg_v1
    assert abs(float(pg_v1["slot_gate_no_decay"]["lr"]) - 6e-4) < 1e-10
    assert float(pg_v1["slot_gate_no_decay"]["weight_decay"]) == 0.0

    # Compare whole_vis_mask_prob=0.0 vs 1.0 on identical weights
    cfg0 = SpatialV2UnifiedConfig.spatial_v2_v1(vla_head_mode="none", tiny=True, whole_vis_mask_prob=0.0)
    cfg1 = SpatialV2UnifiedConfig.spatial_v2_v1(vla_head_mode="none", tiny=True, whole_vis_mask_prob=1.0)
    m0 = SpatialV2Stage2Model.from_unified_config(cfg0, gradient_checkpointing=False)
    m1 = SpatialV2Stage2Model.from_unified_config(cfg1, gradient_checkpointing=False)
    m1.load_state_dict(m0.state_dict(), strict=True)
    # Disable dropout in both copies so eval/train comparisons isolate WholeVisMask25 cleanly
    for mod in (*m0.modules(), *m1.modules()):
        if isinstance(mod, nn.Dropout):
            mod.p = 0.0

    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=113
    )

    # In eval(), WholeVisMask25 MUST be strictly OFF (exact 0.0 diff!)
    m0.eval()
    m1.eval()
    with torch.no_grad():
        e0 = m0(batch["rgb_qwen"], batch["rgb_da3"], batch["input_ids"], attention_mask=batch["attention_mask"],
                prompt_attention_mask=batch["prompt_attention_mask"], return_logits=True)
        e1 = m1(batch["rgb_qwen"], batch["rgb_da3"], batch["input_ids"], attention_mask=batch["attention_mask"],
                prompt_attention_mask=batch["prompt_attention_mask"], return_logits=True)
    assert e0.logits is not None and e1.logits is not None
    assert (e0.logits - e1.logits).abs().max().item() == 0.0
    assert e0.slots is not None and e1.slots is not None
    assert e0.slots.slot_tokens.shape[1] == 36
    assert (e0.slots.slot_tokens - e1.slots.slot_tokens).abs().max().item() == 0.0

    # In train(), whole_vis_mask_prob=1.0 zeroes LLM L0 visual stream while slots stay 100% live & receive gradients!
    m0.train()
    m1.train()
    t0 = m0(batch["rgb_qwen"], batch["rgb_da3"], batch["input_ids"], attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"], return_logits=True)
    t1 = m1(batch["rgb_qwen"], batch["rgb_da3"], batch["input_ids"], attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"], return_logits=True)
    assert t0.logits is not None and t1.logits is not None
    assert (t0.logits - t1.logits).abs().max().item() > 1e-4
    assert t1.slots is not None and t1.slots.slot_tokens.shape[1] == 36
    assert bool(torch.isfinite(t1.slots.slot_tokens).all())
    t1.logits.pow(2).mean().backward()
    assert any(p.grad is not None and p.grad.abs().max().item() > 0.0 for p in m1.slot_cross_attns.parameters())
    assert any(p.grad is not None and p.grad.abs().max().item() > 0.0 for p in m1.frontend.geo_slots.relational_slots.parameters())


def _fsdp2_v11_asymmetric_worker(rank: int, world_size: int, port: int, bundle_dir: str, out_file: str) -> None:
    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    os.environ["RANK"] = str(rank)
    os.environ["WORLD_SIZE"] = str(world_size)
    dist.init_process_group(backend="gloo", rank=rank, world_size=world_size)
    try:
        cfg = SpatialV2UnifiedConfig.spatial_v2_v1(
            vla_head_mode="none",
            tiny=True,
            whole_vis_mask_prob=0.5,
            slot_gate_init=0.25,
            enable_relational_slots=True,
        )
        torch.manual_seed(1105)
        model = SpatialV2Stage2Model.from_unified_config(cfg, gradient_checkpointing=True)
        model.train()

        counts = apply_fsdp2_mixed_precision(model)
        assert counts["bf16_groups"] > 0 and counts["fp32_groups"] > 0

        opt = torch.optim.AdamW(model.build_param_groups(lm_lr=1e-5, frontend_lr=5e-5, head_lr=2e-4))
        # Asymmetric ranks: Rank 0 has active QMG masks + static 3D; Rank 1 has inactive QMG + active 4D teacher!
        batch, _ = build_synthetic_stage2_batch(
            batch_size=1,
            num_views=2,
            grid_h=8,
            grid_w=8,
            seq_len=14,
            vocab_size=1024,
            has_4d_teacher=(rank == 1),
            seed=200 + rank,
        )
        batch["qmg_valid"] = torch.tensor([[rank == 0, rank == 0]], dtype=torch.bool)
        batch["qmg_is_present"] = torch.tensor([[1.0, 0.0]], dtype=torch.float32)
        batch["qmg_is_micro"] = torch.tensor([[True, False]], dtype=torch.bool)
        batch["qmg_box_cxcywh"] = torch.tensor([[[0.5, 0.5, 0.25, 0.25], [0.5, 0.5, 0.1, 0.1]]], dtype=torch.float32)
        m28 = torch.zeros((1, 2, 28, 28), dtype=torch.float32)
        m28[0, 0, 8:20, 8:20] = 1.0
        m56 = torch.zeros((1, 2, 56, 56), dtype=torch.float32)
        m56[0, 0, 16:40, 16:40] = 1.0
        batch["qmg_mask_28"] = m28
        batch["qmg_mask_56"] = m56
        batch["qmg_query_ids"] = torch.full((1, 2, 8), 42, dtype=torch.long)
        batch["qmg_query_mask"] = torch.ones((1, 2, 8), dtype=torch.bool)

        out, loss, loss_dict = model(
            batch["rgb_qwen"],
            batch["rgb_da3"],
            batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            labels=batch["labels"],
            view_mask=batch["view_mask"],
            batch=batch,
            return_logits=False,
        )
        assert torch.isfinite(loss)
        assert float(loss_dict["l_zhi"].item()) > 0.0
        if rank == 0:
            assert float(loss_dict["l_qmg"].item()) > 0.0
        else:
            assert float(loss_dict["l_qmg"].item()) == 0.0

        opt.zero_grad(set_to_none=True)
        loss.backward()
        gn = torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
        assert torch.isfinite(gn)
        opt.step()

        export_consolidated_bundle(
            bundle_dir=Path(bundle_dir), model=model, is_dist=True, sharding="fsdp2", rank=rank
        )
        dist.barrier()
        if rank == 0:
            Path(out_file).write_text(f"OK l_qmg={float(loss_dict['l_qmg'].item()):.4f} l_zhi={float(loss_dict['l_zhi'].item()):.4f}\n")
    finally:
        dist.destroy_process_group()


def test_v11_lqmg_lzhi_grads_qmg_ckpt_and_2rank_fsdp2_asymmetric() -> None:
    """Verify l_qmg + l_zhi live grads, fail-closed `ab_640` `load_qmg_checkpoint`, and 2-rank asymmetric FSDP2."""
    model = _make_v1_tiny_model(seed=1104, vla_head_mode="none")
    model.train()

    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=114
    )
    batch["qmg_valid"] = torch.tensor([[True, True]], dtype=torch.bool)
    batch["qmg_is_present"] = torch.tensor([[1.0, 0.0]], dtype=torch.float32)
    batch["qmg_is_micro"] = torch.tensor([[True, False]], dtype=torch.bool)
    batch["qmg_box_cxcywh"] = torch.tensor([[[0.48, 0.52, 0.24, 0.24], [0.5, 0.5, 0.1, 0.1]]], dtype=torch.float32)
    m28 = torch.zeros((1, 2, 28, 28), dtype=torch.float32)
    m28[0, 0, 8:20, 8:20] = 1.0
    m56 = torch.zeros((1, 2, 56, 56), dtype=torch.float32)
    m56[0, 0, 16:40, 16:40] = 1.0
    batch["qmg_mask_28"] = m28
    batch["qmg_mask_56"] = m56
    batch["qmg_query_ids"] = torch.tensor([[[12, 25, 33, 0, 0, 0], [18, 41, 0, 0, 0, 0]]], dtype=torch.long)
    batch["qmg_query_mask"] = torch.tensor([[[True, True, True, False, False, False], [True, True, False, False, False, False]]], dtype=torch.bool)

    out, loss, loss_dict = model(
        batch["rgb_qwen"],
        batch["rgb_da3"],
        batch["input_ids"],
        attention_mask=batch["attention_mask"],
        prompt_attention_mask=batch["prompt_attention_mask"],
        labels=batch["labels"],
        view_mask=batch["view_mask"],
        batch=batch,
        return_logits=False,
    )
    assert torch.isfinite(loss)
    assert float(loss_dict["l_qmg"].item()) > 0.0
    assert float(loss_dict["l_zhi"].item()) > 0.0
    loss.backward()

    def _max_g(mod: nn.Module, substr: str = "") -> float:
        vals = [
            float(p.grad.detach().float().abs().max().item())
            for n, p in mod.named_parameters()
            if p.grad is not None and (not substr or substr in n)
        ]
        assert vals and all(torch.isfinite(torch.tensor(v)) for v in vals)
        return max(vals)

    assert _max_g(model.micro_grounder, "hm_head") > 0.0
    assert _max_g(model.micro_grounder, "box_head") > 0.0
    assert _max_g(model.micro_grounder, "presence_head") > 0.0
    assert _max_g(model.micro_grounder, "mask_out") > 0.0
    assert _max_g(model.micro_grounder, "roi_mlp") > 0.0
    assert _max_g(model.lm.model.visual, "lora_b") > 0.0
    assert _max_g(model.frontend.depth_head) > 0.0
    assert _max_g(model.frontend.pose_head) > 0.0
    assert _max_g(model.frontend.trunk) > 0.0

    # Test fail-closed `load_qmg_checkpoint` using exact `ab_640_premerge_lora_last2/best_ckpt.pt` schema
    with tempfile.TemporaryDirectory() as td:
        qmg_dir = Path(td) / "ab_640_synth"
        qmg_dir.mkdir(parents=True, exist_ok=True)
        qmg_sd = {
            k: (v.detach().cpu().clone() + 0.01 if v.is_floating_point() else v.detach().cpu().clone())
            for k, v in model.micro_grounder.state_dict().items()
        }
        # Mimic 0-D scalar sim_logit_scale from standalone QwenMicroGrounder checkpoint
        qmg_sd["sim_logit_scale"] = torch.tensor(2.5, dtype=torch.float32)

        last2_sd: Dict[str, torch.Tensor] = {}
        merger_sd: Dict[str, torch.Tensor] = {}
        for k, p in model.lm.model.visual.named_parameters():
            if "lora_a" not in k and "lora_b" not in k:
                continue
            val = torch.full_like(p.detach().cpu(), 0.07)
            if k.startswith("blocks."):
                # blocks.2.attn.qkv.lora_a.weight -> block2.attn.qkv.lora_a
                rest = k[len("blocks.") :]
                blk_id, tail = rest.split(".", 1)
                tail_no_w = tail[:-len(".weight")] if tail.endswith(".weight") else tail
                last2_sd[f"block{blk_id}.{tail_no_w}"] = val
            elif k.startswith("merger."):
                tail = k[len("merger.") :]
                tail_no_w = tail[:-len(".weight")] if tail.endswith(".weight") else tail
                merger_sd[tail_no_w] = val

        torch.save({"model": qmg_sd, "last2": last2_sd, "merger": merger_sd}, qmg_dir / "best_ckpt.pt")
        info = model.load_qmg_checkpoint(qmg_dir)
        assert int(info["qmg_keys_loaded"]) == len(qmg_sd)
        assert int(info["vision_lora_keys_loaded"]) == len(last2_sd) + len(merger_sd) > 0
        assert tuple(model.micro_grounder.sim_logit_scale.shape) == (1,)
        assert abs(float(model.micro_grounder.sim_logit_scale.item()) - 2.5) < 1e-6

        # Fail closed on missing path & unexpected key
        with pytest.raises(FileNotFoundError):
            model.load_qmg_checkpoint(qmg_dir / "nonexistent.pt")
        bad_sd = dict(qmg_sd)
        bad_sd["bogus_unexpected_key"] = torch.zeros(2)
        torch.save({"model": bad_sd}, qmg_dir / "bad_ckpt.pt")
        with pytest.raises(RuntimeError, match="Unexpected key"):
            model.load_qmg_checkpoint(qmg_dir / "bad_ckpt.pt")

    # Real 2-rank Gloo FSDP2 asymmetric QMG + 4D + WholeVisMask25 worker
    port = _find_free_port()
    with tempfile.TemporaryDirectory() as td:
        bdir = str(Path(td) / "v11_bundle")
        out_f = str(Path(td) / "v11_status.txt")
        mp.spawn(_fsdp2_v11_asymmetric_worker, args=(2, port, bdir, out_f), nprocs=2, join=True)
        txt = Path(out_f).read_text().strip()
        assert txt.startswith("OK "), f"Unexpected v1.1 FSDP2 worker output: {txt}"


def test_v11_real_scratch_multistream_datasets_and_orchard_rebasing(tmp_path: Path) -> None:
    """Verify Stage-1B dense masks + Orchard rebasing, Habitat Multi-FOV zero-leak, Dyn4D guard, and 3-stream collation."""
    import json
    import shutil
    from spatial_v2.stage2_data import (
        DEFAULT_HAB_MULTIFOV_DIR,
        DEFAULT_STAGE1B_MASK_DIR,
        R2RCE_VAL_UNSEEN_MP3D_SCENES,
        Dyn4DStage2Dataset,
        HabMultiFovStage2Dataset,
        MultiStreamStage2Dataset,
        Stage2SpatialDataset,
        apply_gauge_twin,
        collate_stage2_batch,
    )

    # 1. Build clean synthetic Dyn4D clip (with valid SO(3) poses + tracks) & verify fail-closed benchmark blocking
    def _write_synth_dyn4d(root: Path, clip_name: str, n_frames: int = 6) -> None:
        p4d = root / "point4d_32"
        trk = p4d / "tracks"
        p4d.mkdir(parents=True, exist_ok=True)
        trk.mkdir(parents=True, exist_ok=True)
        h_r, w_r = 32, 32
        c2w = np.broadcast_to(np.eye(4, dtype=np.float64), (n_frames, 4, 4)).copy()
        for t_i in range(n_frames):
            c2w[t_i, 0, 3] = 0.05 * t_i
        K_r = np.broadcast_to(
            np.array([[32.0, 0.0, 16.0], [0.0, 32.0, 16.0], [0.0, 0.0, 1.0]], dtype=np.float32),
            (n_frames, 3, 3),
        ).copy()
        depth_z = np.full((n_frames, h_r, w_r), 2.2, dtype=np.float32)
        conf = np.full((n_frames, h_r, w_r), 0.9, dtype=np.float32)
        mask = np.ones((n_frames, h_r, w_r), dtype=bool)
        pts3d = np.zeros((n_frames, h_r, w_r, 3), dtype=np.float32)
        pts3d[..., 2] = 2.2
        rgb = np.full((n_frames, h_r, w_r, 3), 120, dtype=np.uint8)
        ts = np.linspace(0.0, 0.5, n_frames, dtype=np.float32)
        np.savez(
            p4d / f"{clip_name}.npz",
            depth_z=depth_z,
            intrinsics=K_r,
            camera_poses=c2w,
            conf=conf,
            mask=mask,
            pts3d_world=pts3d,
            timestamps_s=ts,
            rgb=rgb,
        )
        # 2 queries per frame, one static and one moving +0.25m/frame along X
        q_slots = np.repeat(np.arange(n_frames, dtype=np.int64), 2)
        q_uv = np.tile(np.array([[8.0, 8.0], [24.0, 24.0]], dtype=np.float32), (n_frames, 1))
        tracks_w = np.zeros((n_frames, len(q_slots), 3), dtype=np.float32)
        for q_i in range(len(q_slots)):
            if q_i % 2 == 1:
                tracks_w[:, q_i, 0] = np.arange(n_frames, dtype=np.float32) * 0.25
            tracks_w[:, q_i, 2] = 2.2
        t_conf = np.full((n_frames, len(q_slots)), 0.95, dtype=np.float32)
        np.savez(
            trk / f"{clip_name}.npz",
            tracks_world=tracks_w,
            track_confidence=t_conf,
            query_source_slots=q_slots,
            query_uv=q_uv,
        )

    dyn_ok_root = tmp_path / "dyn4d_ok"
    _write_synth_dyn4d(dyn_ok_root, "custom_clean_dyn_clip_01", n_frames=6)
    dyn_ds = Dyn4DStage2Dataset(
        root_dir=dyn_ok_root,
        num_views=4,
        grid_h=8,
        grid_w=8,
        max_seq_len=32,
        vocab_size=1024,
        allow_surrogate_tokenizer=True,
    )
    s_dyn = dyn_ds[0]
    assert bool(s_dyn["has_4d_teacher"].item()) is True
    assert bool(s_dyn["flow_valid"].any().item()) is True
    assert bool(s_dyn["has_lm_target"].item()) is False
    assert bool((s_dyn["labels"] == -100).all().item()) is True

    # Fail-closed check: VSTI-450 / ReSTI ScanNet holdout clip MUST raise PermissionError
    dyn_bad_root = tmp_path / "dyn4d_bad"
    _write_synth_dyn4d(dyn_bad_root, "scene0011_00", n_frames=4)
    with pytest.raises(PermissionError):
        Dyn4DStage2Dataset(
            root_dir=dyn_bad_root,
            num_views=4,
            grid_h=8,
            grid_w=8,
            max_seq_len=32,
            vocab_size=1024,
            allow_surrogate_tokenizer=True,
        )

    # 2. Real /scratch Stage-1B dense mask + Orchard path rebasing + Habitat Multi-FOV + 3-stream collation
    mask_dir = Path(DEFAULT_STAGE1B_MASK_DIR)
    hab_dir = Path(DEFAULT_HAB_MULTIFOV_DIR)
    if mask_dir.is_dir() and hab_dir.is_dir():
        # Verify Orchard path rebasing by copying first 16 manifest lines + referenced .npz into tmp_path
        reloc_dir = tmp_path / "relocated_stage1b_masks"
        (reloc_dir / "masks").mkdir(parents=True, exist_ok=True)
        src_lines = (mask_dir / "manifest_train.jsonl").read_text(encoding="utf-8").splitlines()[:16]
        (reloc_dir / "manifest_train.jsonl").write_text("\n".join(src_lines) + "\n", encoding="utf-8")
        for ln in src_lines:
            row = json.loads(ln)
            orig_npz = Path(row["mask_28x28_npz"])
            dst_npz = reloc_dir / "masks" / orig_npz.name
            if not dst_npz.exists():
                shutil.copy2(mask_dir / "masks" / orig_npz.name, dst_npz)

        k1_ds = Stage2SpatialDataset(
            split="train",
            num_views=4,
            grid_h=8,
            grid_w=8,
            max_seq_len=32,
            vocab_size=1024,
            e05_jsonl=None,
            max_captures=6,
            allow_surrogate_tokenizer=True,
            stage1b_mask_dir=reloc_dir,
            use_gauge_twins=True,
        )
        assert k1_ds.stage1b_mask_stats["enabled"] is True
        assert int(k1_ds.stage1b_mask_stats["total_rows"]) == len(src_lines)
        for rows_cf in k1_ds.stage1b_masks_by_cap_frame.values():
            for ent in rows_cf:
                assert str(ent["rebased_npz"]).startswith(str(reloc_dir / "masks"))

        hab_ds = HabMultiFovStage2Dataset(
            root_dir=hab_dir,
            num_views=4,
            grid_h=8,
            grid_w=8,
            max_seq_len=32,
            vocab_size=1024,
            tokenizer=k1_ds.tokenizer,
            max_clips=6,
        )
        assert len(hab_ds) == 6
        assert all(str(c["scene_id"]) not in R2RCE_VAL_UNSEEN_MP3D_SCENES for c in hab_ds.clips)

        mix_ds = MultiStreamStage2Dataset(
            k1_ds=k1_ds,
            hab_ds=hab_ds,
            dyn4d_ds=dyn_ds,
            hab_mix_prob=0.25,
            dyn4d_mix_prob=0.25,
            seed=42,
        )
        assert mix_ds.emit_qmg_schema is True
        assert hab_ds.emit_qmg_schema is True
        assert dyn_ds.emit_qmg_schema is True

        s_k1 = k1_ds[0]
        s_hab = hab_ds[0]
        s_d4 = dyn_ds[0]
        collated = collate_stage2_batch([s_k1, s_hab, s_d4])
        assert tuple(collated["rgb_qwen"].shape) == (3, 4, 3, 128, 128)  # type: ignore[union-attr]
        assert tuple(collated["qmg_valid"].shape) == (3, 4)  # type: ignore[union-attr]
        assert collated["has_4d_teacher"].tolist() == [False, False, True]  # type: ignore[union-attr]

        # Verify GaugeTwin QMG transforms (intrinsics invalidates qmg_valid; mirror flips cx & masks; reversal reorders)
        s_qmg = dict(s_hab)
        s_qmg["qmg_valid"] = torch.tensor([True, False, True, False], dtype=torch.bool)
        s_qmg["qmg_box_cxcywh"] = torch.tensor(
            [[0.2, 0.5, 0.1, 0.1], [0.5, 0.5, 0.1, 0.1], [0.7, 0.4, 0.2, 0.2], [0.5, 0.5, 0.1, 0.1]],
            dtype=torch.float32,
        )
        twin_intr = apply_gauge_twin(s_qmg, mode="intrinsics")
        assert not bool(twin_intr["qmg_valid"].any().item())  # type: ignore[union-attr]
        twin_mir = apply_gauge_twin(s_qmg, mode="mirror")
        assert abs(float(twin_mir["qmg_box_cxcywh"][0, 0].item()) - 0.8) < 1e-5  # type: ignore[index]
        twin_rev = apply_gauge_twin(s_qmg, mode="reversal")
        assert twin_rev["qmg_valid"].tolist() == [False, True, False, True]  # type: ignore[union-attr]


def test_v11_full_bundle_export_and_offline_cold_reload_exact_parity() -> None:
    """Full Spatial-V2 v1.1 (`spatial_v2_v1` preset + CLI preset) cold-reloads offline with exact 0.0 parity."""
    import argparse
    from spatial_v2.train_stage2 import apply_stage2_cli_preset

    # Verify CLI preset helper leaves `none` untouched and enables full v1.1 stack on `spatial_v2_v1`
    ns_none = argparse.Namespace(
        preset="none", frontend="corresp_stem", enable_micro_grounder=False, enable_vision_lora=False,
        slots_implementation="legacy", enable_se3_relational_slots=False, arm_c_attention_mode="legacy",
        fast_deltanet_backend="reference", slot_gate_init=0.0, whole_vis_mask_prob=0.0,
        vla_head_mode="none", canonical_contact=False,
    )
    apply_stage2_cli_preset(ns_none)
    assert ns_none.frontend == "corresp_stem" and ns_none.enable_se3_relational_slots is False and ns_none.slot_gate_init == 0.0

    ns_v1 = argparse.Namespace(
        preset="spatial_v2_v1", frontend="corresp_stem", enable_micro_grounder=False, enable_vision_lora=False,
        slots_implementation="legacy", enable_se3_relational_slots=False, arm_c_attention_mode="legacy",
        fast_deltanet_backend="reference", slot_gate_init=0.0, whole_vis_mask_prob=0.0,
        vla_head_mode="qwen_oft", canonical_contact=False,
    )
    apply_stage2_cli_preset(ns_v1)
    assert ns_v1.frontend == "arm_c_native" and ns_v1.enable_micro_grounder is True and ns_v1.enable_vision_lora is True
    assert ns_v1.slots_implementation == "structured_se3" and ns_v1.enable_se3_relational_slots is True
    assert ns_v1.slot_gate_init == 0.25 and ns_v1.whole_vis_mask_prob == 0.25 and ns_v1.canonical_contact is True

    torch.manual_seed(1106)
    cfg = SpatialV2UnifiedConfig.spatial_v2_v1(vla_head_mode="qwen_oft", tiny=True)
    model = SpatialV2Stage2Model.from_unified_config(cfg, gradient_checkpointing=False).eval()
    assert model.enable_relational_slots is True
    assert model.slot_gate_init == 0.25
    assert model.whole_vis_mask_prob == 0.25

    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=116
    )
    proprio = torch.randn(1, 8)
    gvel = torch.randn(1, 3)

    with torch.no_grad():
        ref = model(
            batch["rgb_qwen"],
            batch["rgb_da3"],
            batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            proprio=proprio,
            gripper_vel=gvel,
            return_logits=True,
            return_action_distribution=True,
        )
    assert ref.logits is not None and ref.geometry is not None and ref.geometry.z_hi is not None
    assert ref.slots is not None and ref.slots.slot_tokens.shape[1] == 36 and ref.slots.rel_tokens is not None
    assert ref.micro_grounder_out is not None and ref.action_distribution is not None
    assert ref.action_distribution.r_target is not None

    with tempfile.TemporaryDirectory() as td:
        cdir = Path(td) / "v11_consolidated"
        udir = Path(td) / "v11_unified"
        export_consolidated_bundle(bundle_dir=cdir, model=model, is_dist=False, sharding="none", rank=0)
        model.save_unified_bundle(udir)

        rel_c, _ = cold_load_consolidated_bundle(cdir, device="cpu", dtype=torch.float32, offline=True, verify_sha256=True)
        rel_u = SpatialV2Stage2Model.load_unified_bundle(udir, device="cpu", param_dtype=torch.float32, strict=True)
        rel_c.eval()
        rel_u.eval()

        for rel in (rel_c, rel_u):
            assert rel.enable_relational_slots is True
            assert rel.slot_gate_init == 0.25
            assert rel.whole_vis_mask_prob == 0.25
            with torch.no_grad():
                ro = rel(
                    batch["rgb_qwen"],
                    batch["rgb_da3"],
                    batch["input_ids"],
                    attention_mask=batch["attention_mask"],
                    prompt_attention_mask=batch["prompt_attention_mask"],
                    proprio=proprio,
                    gripper_vel=gvel,
                    return_logits=True,
                    return_action_distribution=True,
                )
            assert (ro.logits - ref.logits).abs().max().item() == 0.0
            assert (ro.geometry.z_hi - ref.geometry.z_hi).abs().max().item() == 0.0
            assert (ro.slots.slot_tokens - ref.slots.slot_tokens).abs().max().item() == 0.0
            assert (ro.slots.rel_tokens - ref.slots.rel_tokens).abs().max().item() == 0.0
            assert (ro.micro_grounder_out.presence_logit - ref.micro_grounder_out.presence_logit).abs().max().item() == 0.0
            assert (ro.action_distribution.actions_mean - ref.action_distribution.actions_mean).abs().max().item() == 0.0
            assert (ro.action_distribution.r_target - ref.action_distribution.r_target).abs().max().item() == 0.0


# ===========================================================================
# Astra-6.2 Audit P0 & P1 Remediation Regression Tests
# ===========================================================================


def test_p0_1_forward_unified_fail_closed_and_zero_gold_leakage() -> None:
    """P0 #1: forward_unified fails closed without prompt_attention_mask/labels/allow_full_prompt_slots and leaks 0.0 gold."""
    model = _make_v1_tiny_model(seed=3101, vla_head_mode="none")
    _open_v1_gates(model, slot_gate=0.35, fusion_gate=0.25)
    model.eval()

    rgb_raw = torch.rand(1, 2, 3, 128, 128)
    ids_a = torch.tensor([[11, 22, 33, 44, 55, 66, 77, 88, 101, 102, 103, 104]], dtype=torch.long)
    ids_b = ids_a.clone()
    ids_b[:, 7:] = torch.tensor([[501, 502, 503, 504, 505]], dtype=torch.long)  # Mutate assistant/gold suffix
    prompt_mask = torch.tensor([[1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0]], dtype=torch.long)
    labels_a = ids_a.clone()
    labels_a[:, :7] = -100
    labels_b = ids_b.clone()
    labels_b[:, :7] = -100

    # 1. Fail closed when neither prompt_attention_mask, labels, nor allow_full_prompt_slots=True is supplied
    with pytest.raises(ValueError, match="allow_full_prompt_slots"):
        model.forward_unified(rgb=rgb_raw, input_ids=ids_a, return_logits=True)

    # 2. Mutating gold tokens with prompt_attention_mask OR labels yields exact 0.0 diff across L0/QMG/slots/rel-slots
    with torch.no_grad():
        o_pm_a = model.forward_unified(
            rgb=rgb_raw, input_ids=ids_a, prompt_attention_mask=prompt_mask, return_logits=True
        )
        o_pm_b = model.forward_unified(
            rgb=rgb_raw, input_ids=ids_b, prompt_attention_mask=prompt_mask, return_logits=True
        )
        o_lbl_a = model.forward_unified(rgb=rgb_raw, input_ids=ids_a, labels=labels_a, return_logits=True)
        o_lbl_b = model.forward_unified(rgb=rgb_raw, input_ids=ids_b, labels=labels_b, return_logits=True)

    for oa, ob in ((o_pm_a, o_pm_b), (o_lbl_a, o_lbl_b), (o_pm_a, o_lbl_a)):
        assert oa.vis_fused is not None and ob.vis_fused is not None
        assert oa.slots is not None and ob.slots is not None
        assert oa.slots.rel_tokens is not None and ob.slots.rel_tokens is not None
        assert oa.micro_grounder_out is not None and ob.micro_grounder_out is not None
        assert (oa.vis_fused - ob.vis_fused).abs().max().item() == 0.0
        assert (oa.slots.slot_tokens - ob.slots.slot_tokens).abs().max().item() == 0.0
        assert (oa.slots.rel_tokens - ob.slots.rel_tokens).abs().max().item() == 0.0
        assert (oa.micro_grounder_out.presence_logit - ob.micro_grounder_out.presence_logit).abs().max().item() == 0.0
        assert (oa.micro_grounder_out.topk_boxes_cxcywh - ob.micro_grounder_out.topk_boxes_cxcywh).abs().max().item() == 0.0
        assert (oa.micro_grounder_out.topk_mask_logits_28 - ob.micro_grounder_out.topk_mask_logits_28).abs().max().item() == 0.0


def test_p0_2_inactive_qmg_sup_out_zero_feature_pad_invariance() -> None:
    """P0 #2: Inactive qmg_valid=False zero-features QMG query embeddings (exact 0.0 diff under pad_token_id mutation)."""
    model = _make_v1_tiny_model(seed=3102, vla_head_mode="none")
    _open_v1_gates(model, slot_gate=0.25, fusion_gate=0.15)
    # Disable dropout so forward comparisons are deterministic
    for mod in model.modules():
        if isinstance(mod, nn.Dropout):
            mod.p = 0.0
    model.train()

    batch_a, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=321
    )
    batch_a["qmg_valid"] = torch.tensor([[False, False]], dtype=torch.bool)
    batch_a["qmg_is_present"] = torch.tensor([[0.0, 0.0]], dtype=torch.float32)
    batch_a["qmg_is_micro"] = torch.tensor([[False, False]], dtype=torch.bool)
    batch_a["qmg_box_cxcywh"] = torch.zeros((1, 2, 4), dtype=torch.float32)
    batch_a["qmg_mask_28"] = torch.zeros((1, 2, 28, 28), dtype=torch.float32)
    batch_a["qmg_mask_56"] = torch.zeros((1, 2, 56, 56), dtype=torch.float32)
    batch_a["qmg_query_ids"] = torch.zeros((1, 2, 8), dtype=torch.long)  # pad_token_id = 0
    batch_a["qmg_query_mask"] = torch.zeros((1, 2, 8), dtype=torch.bool)
    batch_a["qmg_query_mask"][..., 0] = True  # pos-0 SDPA sentinel

    batch_b = {k: (v.clone() if isinstance(v, torch.Tensor) else v) for k, v in batch_a.items()}
    batch_b["qmg_query_ids"] = torch.full((1, 2, 8), 777, dtype=torch.long)  # Mutated pad_token_id = 777

    # Capture qmg_sup_out directly by inspecting micro_grounder calls during forward
    captured: list = []
    orig_qmg = model.micro_grounder.forward  # type: ignore[union-attr]

    def _spy_qmg(*args, **kwargs):
        out = orig_qmg(*args, **kwargs)
        captured.append(out)
        return out

    model.micro_grounder.forward = _spy_qmg  # type: ignore[union-attr]
    try:
        torch.manual_seed(999)
        oa, loss_a, ld_a = model(
            batch_a["rgb_qwen"],
            batch_a["rgb_da3"],
            batch_a["input_ids"],
            attention_mask=batch_a["attention_mask"],
            prompt_attention_mask=batch_a["prompt_attention_mask"],
            labels=batch_a["labels"],
            view_mask=batch_a["view_mask"],
            batch=batch_a,
            return_logits=False,
        )
        sup_a = captured[-1]

        torch.manual_seed(999)
        ob, loss_b, ld_b = model(
            batch_b["rgb_qwen"],
            batch_b["rgb_da3"],
            batch_b["input_ids"],
            attention_mask=batch_b["attention_mask"],
            prompt_attention_mask=batch_b["prompt_attention_mask"],
            labels=batch_b["labels"],
            view_mask=batch_b["view_mask"],
            batch=batch_b,
            return_logits=False,
        )
        sup_b = captured[-1]
    finally:
        model.micro_grounder.forward = orig_qmg  # type: ignore[union-attr]

    assert float(ld_a["l_qmg"].item()) == 0.0 and float(ld_b["l_qmg"].item()) == 0.0
    assert (sup_a.presence_logit - sup_b.presence_logit).abs().max().item() == 0.0
    assert (sup_a.topk_boxes_cxcywh - sup_b.topk_boxes_cxcywh).abs().max().item() == 0.0
    assert (sup_a.topk_mask_logits_28 - sup_b.topk_mask_logits_28).abs().max().item() == 0.0
    assert (oa.slots.slot_tokens - ob.slots.slot_tokens).abs().max().item() == 0.0
    assert float((loss_a - loss_b).abs().item()) == 0.0
    loss_a.backward()
    assert all(torch.isfinite(p.grad).all().item() for p in model.parameters() if p.grad is not None)


def test_p0_4_da3_teacher_resolves_directory_weights_path(tmp_path: Path) -> None:
    """P0 #4: resolve_da3_weights_path & DA3GiantTeacher resolve directory paths containing model.safetensors cleanly."""
    from spatial_v2.arm_c_loader import resolve_da3_weights_path
    from spatial_v2.stage1a_model import DA3GiantTeacher

    d_flat = tmp_path / "da3_flat"
    d_flat.mkdir()
    f_flat = d_flat / "model.safetensors"
    f_flat.write_bytes(b"stub")
    assert resolve_da3_weights_path(d_flat) == f_flat
    assert resolve_da3_weights_path(f_flat) == f_flat

    d_nested = tmp_path / "da3_nested"
    (d_nested / "da3").mkdir(parents=True)
    f_nested = d_nested / "da3" / "model.safetensors"
    f_nested.write_bytes(b"stub")
    assert resolve_da3_weights_path(d_nested) == f_nested

    # Verify DA3GiantTeacher resolves a directory path (fails with safetensors parse error on stub, NEVER IsADirectoryError!)
    with pytest.raises(Exception) as exc_info:
        DA3GiantTeacher(ckpt_path=d_flat)
    assert not isinstance(exc_info.value, IsADirectoryError)


def test_p1_grounder_only_qmg_strict_v5_heads_and_frozen_vision_sha256(tmp_path: Path) -> None:
    """P1: Grounder-only QMG warm-start leaves vision LoRA B=0, base vision stays bit-identical SHA-256, v5 heads fail closed."""
    from spatial_v2.train_stage2 import inspect_base_vision_state

    torch.manual_seed(3104)
    cfg = SpatialV2UnifiedConfig.spatial_v2_v1(vla_head_mode="none", tiny=True)
    model = SpatialV2Stage2Model.from_unified_config(
        cfg,
        freeze_qwen_vision=True,
        qmg_grounder_only=True,
        gradient_checkpointing=False,
    )
    assert model.freeze_qwen_vision is True
    assert model.qmg_grounder_only is True

    # Build synthetic ab_640 checkpoint with non-zero vision LoRA tensors
    qmg_sd = {
        k: (v.detach().cpu().clone() + 0.02 if v.is_floating_point() else v.detach().cpu().clone())
        for k, v in model.micro_grounder.state_dict().items()  # type: ignore[union-attr]
    }
    last2_sd: Dict[str, torch.Tensor] = {}
    merger_sd: Dict[str, torch.Tensor] = {}
    for k, p in model.lm.model.visual.named_parameters():
        if "lora_a" in k or "lora_b" in k:
            val = torch.full_like(p.detach().cpu(), 0.25)
            if k.startswith("blocks."):
                rest = k[len("blocks.") :]
                blk_id, tail = rest.split(".", 1)
                tail_no_w = tail[:-len(".weight")] if tail.endswith(".weight") else tail
                last2_sd[f"block{blk_id}.{tail_no_w}"] = val
            elif k.startswith("merger."):
                tail = k[len("merger.") :]
                tail_no_w = tail[:-len(".weight")] if tail.endswith(".weight") else tail
                merger_sd[tail_no_w] = val
    ckpt_path = tmp_path / "qmg_ab640.pt"
    torch.save({"model": qmg_sd, "last2": last2_sd, "merger": merger_sd}, ckpt_path)

    info = model.load_qmg_checkpoint(ckpt_path)  # defaults to load_vision_lora=False under freeze_qwen_vision=True
    assert info["grounder_only"] is True
    assert info["load_vision_lora"] is False
    assert int(info["qmg_keys_loaded"]) == len(qmg_sd)
    assert int(info["vision_lora_keys_loaded"]) == 0
    assert int(info["vision_lora_keys_in_ckpt"]) == len(last2_sd) + len(merger_sd) > 0

    st0 = inspect_base_vision_state(model, is_dist=False, sharding="none")
    assert st0["base_vision_trainable_params"] == 0
    assert st0["vision_lora_b_max_abs"] == 0.0
    assert st0["vision_lora_trainable_params"] > 0

    # Run 1 optimizer step and verify base vision SHA-256 is bit-identical while vision LoRA updates
    opt = torch.optim.AdamW(model.build_param_groups(lm_lr=1e-4, frontend_lr=1e-4, head_lr=1e-3))
    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=324
    )
    model.train()
    _, loss, _ = model(
        batch["rgb_qwen"],
        batch["rgb_da3"],
        batch["input_ids"],
        attention_mask=batch["attention_mask"],
        prompt_attention_mask=batch["prompt_attention_mask"],
        labels=batch["labels"],
        view_mask=batch["view_mask"],
        batch=batch,
        return_logits=False,
    )
    opt.zero_grad(set_to_none=True)
    loss.backward()
    opt.step()
    st1 = inspect_base_vision_state(model, is_dist=False, sharding="none")
    assert st1["base_vision_sha256"] == st0["base_vision_sha256"]

    # Strict v5 native depth_head / pose_head key coverage via real ArmCPretrainedTrunk.load_arm_c_delta & ArmCNativeFrontend
    from spatial_v2.arm_c_loader import ArmCLoadManifest, ArmCPretrainedTrunk

    shell_trunk = ArmCPretrainedTrunk.__new__(ArmCPretrainedTrunk)
    nn.Module.__init__(shell_trunk)
    shell_trunk.trunk_mode = "last4"
    shell_trunk.split_block_idx = 1
    shell_trunk.load_manifest = ArmCLoadManifest(
        is_real_arm_c=True,
        trunk_mode="last4",
        rope_max_coord=100,
        include_metric_teacher=False,
    )
    da3_mod = nn.Module()
    bb_mod = nn.Module()
    pre_mod = nn.Module()
    pre_mod.blocks = nn.ModuleList([nn.Linear(4, 4), nn.Linear(4, 4)])
    pre_mod.norm = nn.LayerNorm(4)
    bb_mod.pretrained = pre_mod
    da3_mod.backbone = bb_mod
    da3_mod.cam_dec = nn.Linear(4, 4)
    da3_mod.head = nn.Linear(4, 4)
    shell_trunk.da3 = da3_mod

    orig_trunk = model.frontend.trunk
    model.frontend.trunk = shell_trunk
    try:
        v5_full_sd: Dict[str, torch.Tensor] = {}
        for k in shell_trunk.expected_required_delta_trunk_keys():
            v5_full_sd[k] = shell_trunk.state_dict()[k].detach().cpu().clone()
        for k, v in model.frontend.depth_head.state_dict().items():
            v5_full_sd[f"depth_head.{k}"] = v.detach().cpu().clone()
        for k, v in model.frontend.pose_head.state_dict().items():
            v5_full_sd[f"pose_head.{k}"] = v.detach().cpu().clone()

        v5_ok = tmp_path / "v5_ok.pt"
        torch.save({"trainable_state_dict": v5_full_sd}, v5_ok)
        mf_ok = model.frontend.load_arm_c_checkpoint(v5_ok)
        assert mf_ok.aux_key_coverage["depth_head"]["missing"] == 0
        assert mf_ok.aux_key_coverage["pose_head"]["missing"] == 0
        assert len(mf_ok.delta_deferred_head_keys) == 0

        v5_trunc_sd = dict(v5_full_sd)
        first_depth_k = next(k for k in v5_trunc_sd if k.startswith("depth_head."))
        v5_trunc_sd.pop(first_depth_k)
        v5_bad = tmp_path / "v5_trunc.pt"
        torch.save({"trainable_state_dict": v5_trunc_sd}, v5_bad)
        with pytest.raises(RuntimeError, match="incomplete for native aux"):
            model.frontend.load_arm_c_checkpoint(v5_bad)

        v5_extra_sd = dict(v5_full_sd)
        v5_extra_sd["depth_head.bogus_weight"] = torch.zeros(2)
        v5_extra = tmp_path / "v5_extra.pt"
        torch.save({"trainable_state_dict": v5_extra_sd}, v5_extra)
        with pytest.raises(RuntimeError, match="deferred head keys|unrecognized keys"):
            model.frontend.load_arm_c_checkpoint(v5_extra)
    finally:
        model.frontend.trunk = orig_trunk


def test_p1_legacy_zhi_loss_weight_zero_vs_v1_preset_and_dyn4d_frame_guard(tmp_path: Path) -> None:
    """P1: Legacy zhi_loss_weight=0.0 vs spatial_v2_v1=0.30 (with CLI override), and Dyn4D fails closed on truncated RGB."""
    import argparse
    from PIL import Image
    from spatial_v2.stage2_data import Dyn4DStage2Dataset
    from spatial_v2.train_stage2 import apply_stage2_cli_preset

    assert SpatialV2UnifiedConfig().zhi_loss_weight == 0.0
    assert SpatialV2UnifiedConfig.spatial_v2_v1(tiny=True).zhi_loss_weight == 0.30
    m_leg = SpatialV2Stage2Model(frontend="arm_c_native", teacher_dim=64, tiny=True, gradient_checkpointing=False)
    assert m_leg.zhi_loss_weight == 0.0
    m_v1 = _make_v1_tiny_model(seed=3105, vla_head_mode="none")
    assert m_v1.zhi_loss_weight == 0.30

    ns_leg = argparse.Namespace(
        preset="none", frontend="corresp_stem", enable_micro_grounder=False, enable_vision_lora=False,
        slots_implementation="legacy", enable_se3_relational_slots=False, arm_c_attention_mode="legacy",
        fast_deltanet_backend="reference", slot_gate_init=0.0, whole_vis_mask_prob=0.0,
        vla_head_mode="none", canonical_contact=False, zhi_loss_weight=None,
    )
    apply_stage2_cli_preset(ns_leg)
    assert ns_leg.zhi_loss_weight == 0.0

    ns_v1_def = argparse.Namespace(**{**vars(ns_leg), "preset": "spatial_v2_v1", "zhi_loss_weight": None})
    apply_stage2_cli_preset(ns_v1_def)
    assert ns_v1_def.zhi_loss_weight == 0.30

    ns_v1_ovr = argparse.Namespace(**{**vars(ns_leg), "preset": "spatial_v2_v1", "zhi_loss_weight": 0.15})
    apply_stage2_cli_preset(ns_v1_ovr)
    assert ns_v1_ovr.zhi_loss_weight == 0.15

    # Dyn4D fail-closed RGB frame alignment guard (teacher has 6 frames, frames32 has only 4 PNGs -> ValueError!)
    d_root = tmp_path / "dyn4d_trunc_rgb"
    p4d = d_root / "point4d_32"
    f32 = d_root / "frames32" / "clip_trunc_01"
    p4d.mkdir(parents=True, exist_ok=True)
    f32.mkdir(parents=True, exist_ok=True)
    n_t = 6
    c2w = np.broadcast_to(np.eye(4, dtype=np.float64), (n_t, 4, 4)).copy()
    K_r = np.broadcast_to(
        np.array([[32.0, 0.0, 16.0], [0.0, 32.0, 16.0], [0.0, 0.0, 1.0]], dtype=np.float32),
        (n_t, 3, 3),
    ).copy()
    np.savez(
        p4d / "clip_trunc_01.npz",
        depth_z=np.full((n_t, 32, 32), 2.0, dtype=np.float32),
        intrinsics=K_r,
        camera_poses=c2w,
        conf=np.ones((n_t, 32, 32), dtype=np.float32),
        mask=np.ones((n_t, 32, 32), dtype=bool),
        pts3d_world=np.zeros((n_t, 32, 32, 3), dtype=np.float32),
        timestamps_s=np.linspace(0.0, 0.5, n_t, dtype=np.float32),
    )
    for idx in range(4):  # Intentionally 4 < 6 teacher frames
        Image.fromarray(np.full((32, 32, 3), 100, dtype=np.uint8)).save(f32 / f"frame_{idx:04d}.png")

    ds_trunc = Dyn4DStage2Dataset(
        root_dir=d_root, num_views=4, grid_h=8, grid_w=8, max_seq_len=32, vocab_size=1024, allow_surrogate_tokenizer=True
    )
    with pytest.raises(ValueError, match="fewer RGB frames"):
        _ = ds_trunc[0]


def test_pytree_dataclass_registration_torch26_compat() -> None:
    """Verify dataclass PyTree registration works cleanly even when `torch.utils._pytree.register_dataclass` is absent."""
    from dataclasses import dataclass
    from types import SimpleNamespace
    import torch.utils._pytree as real_pytree
    from spatial_v2.stage2_model import (
        Stage2ForwardOutput,
        _register_dataclass_pytree_node,
        _register_fsdp2_pytree_dataclasses,
    )

    @dataclass
    class _DummyInnerOut:
        tensor_a: torch.Tensor
        opt_tensor: Optional[torch.Tensor] = None

    @dataclass
    class _DummyOuterOut:
        inner: _DummyInnerOut
        logits: torch.Tensor
        tag: str = "ok"

    # Simulate PyTorch 2.6 `_pytree` module (no `register_dataclass` attribute!)
    torch26_proxy = SimpleNamespace(
        SUPPORTED_NODES=real_pytree.SUPPORTED_NODES,
        register_pytree_node=real_pytree.register_pytree_node,
        GetAttrKey=getattr(real_pytree, "GetAttrKey", None),
    )
    assert not hasattr(torch26_proxy, "register_dataclass")

    _register_dataclass_pytree_node(_DummyInnerOut, torch26_proxy)
    _register_dataclass_pytree_node(_DummyOuterOut, torch26_proxy)
    assert _DummyInnerOut in real_pytree.SUPPORTED_NODES
    assert _DummyOuterOut in real_pytree.SUPPORTED_NODES

    t1 = torch.randn(2, 3, requires_grad=True)
    t2 = torch.randn(2, 4, requires_grad=True)
    sample = _DummyOuterOut(inner=_DummyInnerOut(tensor_a=t1, opt_tensor=None), logits=t2, tag="v26")

    leaves, spec = real_pytree.tree_flatten(sample)
    tensors = [x for x in leaves if torch.is_tensor(x)]
    assert len(tensors) == 2
    assert tensors[0] is t1 and tensors[1] is t2

    rebuilt = real_pytree.tree_unflatten(leaves, spec)
    assert isinstance(rebuilt, _DummyOuterOut)
    assert isinstance(rebuilt.inner, _DummyInnerOut)
    assert rebuilt.inner.tensor_a is t1
    assert rebuilt.inner.opt_tensor is None
    assert rebuilt.logits is t2
    assert rebuilt.tag == "v26"

    if hasattr(real_pytree, "tree_flatten_with_path"):
        keyed_leaves, _ = real_pytree.tree_flatten_with_path(sample)
        assert len(keyed_leaves) == len(leaves)

    # Ensure production Spatial-V2 dataclass registration is idempotent and registers Stage2ForwardOutput
    _register_fsdp2_pytree_dataclasses()
    assert Stage2ForwardOutput in real_pytree.SUPPORTED_NODES


def test_transformers_53_and_512_mask_compat() -> None:
    """Verify causal & linear-attention mask helpers work across transformers 5.3 (`cache_position`) and >=5.12."""
    from spatial_v2.stage2_model import (
        _create_causal_mask_compat,
        _update_linear_attn_mask_compat,
    )

    emb = torch.randn(1, 6, 8)
    amask = torch.ones(1, 6, dtype=torch.long)
    pos = torch.arange(6, dtype=torch.long)
    seen = {}

    def _mask_v53(config, inputs_embeds, attention_mask, cache_position, past_key_values, position_ids=None):
        seen["v53_cp"] = cache_position
        return "ok_53"

    def _mask_v512(config, inputs_embeds, attention_mask, past_key_values, position_ids=None):
        seen["v512_pkv"] = past_key_values
        return "ok_512"

    assert _create_causal_mask_compat(
        config=None, inputs_embeds=emb, attention_mask=amask, cache_position=pos, position_ids=pos.unsqueeze(0), mask_fn=_mask_v53
    ) == "ok_53"
    assert seen["v53_cp"] is pos
    assert _create_causal_mask_compat(
        config=None, inputs_embeds=emb, attention_mask=amask, cache_position=pos, position_ids=pos.unsqueeze(0), mask_fn=_mask_v512
    ) == "ok_512"
    assert seen["v512_pkv"] is None

    class _Lm53(nn.Module):
        def _update_linear_attn_mask(self, attention_mask, cache_position):
            assert torch.is_tensor(cache_position) and int(cache_position[0].item()) == 0
            return None if torch.all(attention_mask == 1) else attention_mask

    class _Lm512(nn.Module):
        def _update_linear_attn_mask(self, attention_mask, past_key_values):
            assert past_key_values is None
            return None if torch.all(attention_mask == 1) else attention_mask

    assert _update_linear_attn_mask_compat(_Lm53(), amask, pos) is None
    assert _update_linear_attn_mask_compat(_Lm512(), amask, pos) is None
    partial = torch.tensor([[1, 1, 1, 1, 0, 0]], dtype=torch.long)
    assert _update_linear_attn_mask_compat(_Lm53(), partial, pos) is partial
    assert _update_linear_attn_mask_compat(_Lm512(), partial, pos) is partial







# ---------------------------------------------------------------------------------------------
# Stage-2 host-RAM fix: staggered rank loading, malloc_trim, forkserver workers, epoch rollover,
# host/child/cgroup RSS observability, and the Orchard launcher memory settings.
# ---------------------------------------------------------------------------------------------


class _EpochTaggedDataset(torch.utils.data.Dataset):
    """Picklable dataset that reports its epoch and the worker's pid/ppid for every sample."""

    def __init__(self, n: int) -> None:
        self.n = int(n)
        self.epoch = 0

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)

    def __len__(self) -> int:
        return self.n

    def __getitem__(self, i: int) -> Dict[str, torch.Tensor]:
        return {
            "idx": torch.tensor(int(i)),
            "epoch": torch.tensor(self.epoch),
            "pid": torch.tensor(os.getpid()),
            "ppid": torch.tensor(os.getppid()),
        }


def _collate_epoch_tagged(items):  # module-level so forkserver workers can unpickle it
    return {k: torch.stack([it[k] for it in items]) for k in items[0]}


def _pid_alive(pid: int) -> bool:
    try:
        status = Path(f"/proc/{int(pid)}/status").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return False
    for line in status.splitlines():
        if line.startswith("State:"):
            return "Z" not in line.split()[1]
    return True


def _wait_all_dead(pids, timeout_s: float = 10.0) -> bool:
    import time as _time

    deadline = _time.monotonic() + timeout_s
    while _time.monotonic() < deadline:
        if not any(_pid_alive(p) for p in pids):
            return True
        _time.sleep(0.05)
    return not any(_pid_alive(p) for p in pids)


def test_s2_hostram_malloc_trim_and_rss_readers() -> None:
    """`_malloc_trim`, VmRSS, descendant-RSS, and cgroup readers run cleanly and return sane values."""
    import faulthandler
    import subprocess
    import sys
    import time

    from spatial_v2.train_stage2 import (
        _descendant_pids,
        _malloc_trim,
        enable_crash_tracebacks,
        host_mem_stats,
        read_cgroup_mem_gib,
        read_child_rss_gib,
        read_host_rss_gib,
    )

    assert isinstance(_malloc_trim(), bool)
    blob = b"x" * (64 << 20)
    del blob
    assert isinstance(_malloc_trim(), bool)

    rss = read_host_rss_gib()
    assert 0.0 < rss < 4096.0

    child = subprocess.Popen([sys.executable, "-c", "import time; b = b'x' * (48 << 20); time.sleep(60)"])
    try:
        deadline = time.monotonic() + 20.0
        child_rss = 0.0
        while time.monotonic() < deadline:
            child_rss = read_child_rss_gib()
            if child.pid in _descendant_pids(os.getpid()) and child_rss >= 0.04:
                break
            time.sleep(0.1)
        assert child.pid in _descendant_pids(os.getpid())
        assert child_rss >= 0.04, f"child RSS {child_rss:.3f} GiB never reached the 48 MiB blob"
    finally:
        child.kill()
        child.wait(timeout=10)

    cg = read_cgroup_mem_gib()
    assert cg == -1.0 or cg > 0.0

    stats = host_mem_stats()
    assert set(stats) == {"host_rss_gib", "child_rss_gib", "cgroup_mem_gib"}
    assert all(isinstance(v, float) for v in stats.values())
    assert stats["host_rss_gib"] > 0.0 and stats["child_rss_gib"] >= 0.0

    enable_crash_tracebacks()
    assert faulthandler.is_enabled()


def _s2_hostram_staggered_worker(rank: int, world_size: int, port: int, log_dir: str, out_file: str) -> None:
    import multiprocessing as pymp
    import time

    from torch.utils.data.distributed import DistributedSampler

    from spatial_v2.stage1a_model import DA3GiantTeacher
    from spatial_v2.train_stage2 import (
        EpochRolloverIterator,
        apply_fsdp2_sharding,
        build_stage2_train_loader,
        host_mem_stats,
        staggered_rank_build,
    )

    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    os.environ["RANK"] = str(rank)
    os.environ["WORLD_SIZE"] = str(world_size)
    dist.init_process_group(backend="gloo", rank=rank, world_size=world_size)
    try:
        logp = Path(log_dir)

        # 1. Staggered student build: one rank at a time, identical init on every rank.
        def _build_student() -> SpatialV2Stage2Model:
            t0 = time.time()
            m = _make_v1_tiny_model(seed=4242, gradient_checkpointing=True)
            time.sleep(0.5)
            (logp / f"student_r{rank}.txt").write_text(f"{t0} {time.time()}\n")
            return m

        model = staggered_rank_build(_build_student, is_dist=True, rank=rank, world_size=world_size, label="student")
        checksum = torch.tensor(
            [float(sum(p.detach().double().sum() for p in model.parameters()))], dtype=torch.float64
        )
        gathered = [torch.zeros_like(checksum) for _ in range(world_size)]
        dist.all_gather(gathered, checksum)
        assert all(torch.equal(g, gathered[0]) for g in gathered), f"non-identical init: {gathered}"

        # 2. FSDP2 sharding after the stagger loop, then a real forward/backward/step.
        _open_v1_gates(model, slot_gate=0.3, fusion_gate=0.15)
        model.train()
        counts = apply_fsdp2_sharding(model)
        assert counts["bf16_groups"] > 0 and counts["fp32_groups"] > 0
        opt = torch.optim.AdamW(model.build_param_groups(lm_lr=1e-5, frontend_lr=5e-5, head_lr=2e-4))
        batch, _ = build_synthetic_stage2_batch(
            batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=14, vocab_size=1024, seed=40 + rank
        )
        batch["proprio"] = torch.randn(1, 8)
        batch["actions_gt"] = torch.randn(1, 8, 7)
        _, loss, _ = model(
            batch["rgb_qwen"],
            batch["rgb_da3"],
            batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            view_mask=batch["view_mask"],
            batch=batch,
            return_logits=False,
        )
        assert torch.isfinite(loss)
        opt.zero_grad(set_to_none=True)
        loss.backward()
        assert torch.isfinite(torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0))
        opt.step()

        # 3. Staggered tiny DA3 teacher build.
        def _build_teacher() -> DA3GiantTeacher:
            t0 = time.time()
            t = DA3GiantTeacher(ckpt_path=None, tiny=True, tiny_dim=64).eval()
            time.sleep(0.3)
            (logp / f"teacher_r{rank}.txt").write_text(f"{t0} {time.time()}\n")
            return t

        teacher = staggered_rank_build(_build_teacher, is_dist=True, rank=rank, world_size=world_size, label="teacher")
        assert not teacher.training

        # 4. forkserver DataLoader + epoch rollover that retires old workers before spawning new ones.
        ds = _EpochTaggedDataset(8)
        sampler = DistributedSampler(ds, num_replicas=world_size, rank=rank, shuffle=True, seed=0)
        loader = build_stage2_train_loader(
            ds,
            batch_size=2,
            sampler=sampler,
            num_workers=2,
            pin_memory=False,
            collate_fn=_collate_epoch_tagged,
            generator=torch.Generator().manual_seed(0),
        )
        ctx = loader.multiprocessing_context
        assert ctx is not None and (ctx.get_start_method() == ("forkserver" if "forkserver" in pymp.get_all_start_methods() else "spawn"))
        assert loader.persistent_workers is False

        stream = EpochRolloverIterator(loader, sampler=sampler)
        stream.start()
        pids_by_epoch: Dict[int, set] = {}
        my_pid = os.getpid()
        for _ in range(7):  # 2 batches/epoch/rank -> epochs 0,0,1,1,2,2,3 -> 3 rollovers
            b = stream.next()
            assert bool((b["epoch"] == stream.epoch).all()), f"stale epoch {b['epoch'].tolist()} vs {stream.epoch}"
            assert bool((b["ppid"] != my_pid).all()), "DataLoader workers were forked from the trainer process"
            pids = {int(p) for p in b["pid"].tolist()}
            assert my_pid not in pids
            pids_by_epoch.setdefault(stream.epoch, set()).update(pids)
            for old_epoch, old_pids in pids_by_epoch.items():
                if old_epoch < stream.epoch:
                    assert _wait_all_dead(old_pids), f"epoch-{old_epoch} workers {old_pids} outlived rollover"
        assert stream.epoch == 3 and stream.rollovers == 3
        epochs = sorted(pids_by_epoch)
        for e0, e1 in zip(epochs, epochs[1:]):
            assert pids_by_epoch[e0].isdisjoint(pids_by_epoch[e1])
        stream.close()
        assert _wait_all_dead(set().union(*pids_by_epoch.values()))

        mem = host_mem_stats()
        assert mem["host_rss_gib"] > 0.0

        # 5. Collectives still line up after the stagger loops and loader churn (no deadlock).
        tok = torch.tensor([float(rank + 1)])
        dist.all_reduce(tok)
        assert float(tok.item()) == float(sum(range(1, world_size + 1)))
        dist.barrier()

        if rank == 0:
            for kind in ("student", "teacher"):
                spans = [tuple(map(float, (logp / f"{kind}_r{r}.txt").read_text().split())) for r in range(world_size)]
                for r in range(world_size - 1):
                    assert spans[r][1] <= spans[r + 1][0], f"{kind} loads overlapped: {spans}"
            Path(out_file).write_text(f"OK epochs={epochs} mem={mem}\n")
    finally:
        dist.destroy_process_group()


def test_s2_hostram_2rank_fsdp2_staggered_load_forkserver_and_rollover() -> None:
    """2-rank gloo: staggered student/teacher load, FSDP2 step, forkserver workers retired at each rollover."""
    port = _find_free_port()
    with tempfile.TemporaryDirectory() as td:
        out_f = str(Path(td) / "status.txt")
        mp.spawn(_s2_hostram_staggered_worker, args=(2, port, td, out_f), nprocs=2, join=True)
        txt = Path(out_f).read_text().strip()
        assert txt.startswith("OK "), f"Unexpected worker output: {txt}"


def test_s2_hostram_train_main_wiring() -> None:
    """main() staggers student+teacher before FSDP2, uses the forkserver loader, and the rollover iterator."""
    import inspect

    from spatial_v2 import train_stage2 as ts2

    src = inspect.getsource(ts2.main)
    assert "enable_crash_tracebacks()" in src.split("args = ", 1)[0]
    i_student = src.index("staggered_rank_build(_build_student")
    i_fsdp = src.index("apply_fsdp2_sharding(model)")
    assert i_student < i_fsdp
    assert "staggered_rank_build(_build_teacher" in src
    assert "build_stage2_train_loader(" in src and "DataLoader(" not in src
    assert "= iter(train_loader)" not in src and "next(data_iter)" not in src
    assert "EpochRolloverIterator(train_loader" in src
    assert "host_mem_stats()" in src and "step % 10 == 0" in src
    loader_src = inspect.getsource(ts2.build_stage2_train_loader)
    assert '"persistent_workers": False' in loader_src and "multiprocessing_context" in loader_src


def test_s2_hostram_orchard_launcher_mem_and_malloc_env() -> None:
    """Orchard Stage-2 launcher requests 512G and exports MALLOC_ARENA_MAX=2 + PYTHONUNBUFFERED=1 before launch."""
    import re
    import subprocess

    launcher = Path(__file__).resolve().parents[1] / "orchard_stage2_launch.sh"
    txt = launcher.read_text(encoding="utf-8")
    assert re.search(r"^#SBATCH --mem=512G$", txt, re.M)
    assert "#SBATCH --mem=256G" not in txt
    launch_at = txt.index("-m torch.distributed.run")
    for line in ("export MALLOC_ARENA_MAX=2", "export PYTHONUNBUFFERED=1"):
        m = re.search(rf"^{re.escape(line)}$", txt, re.M)
        assert m is not None and m.start() < launch_at, f"{line!r} missing or after the torchrun launch"
    chk = subprocess.run(["bash", "-n", str(launcher)], capture_output=True, text=True, check=False)
    assert chk.returncode == 0, f"orchard_stage2_launch.sh syntax error: {chk.stderr}"


def test_s2_hostram_real_multistream_dataset_survives_forkserver_pickling() -> None:
    """forkserver pickles the dataset per epoch: real K1 + Habitat multi-stream datasets must round-trip and load."""
    import pickle

    from spatial_v2.stage2_data import (
        DEFAULT_HAB_MULTIFOV_DIR,
        HabMultiFovStage2Dataset,
        MultiStreamStage2Dataset,
        Stage2SpatialDataset,
        collate_stage2_batch,
    )
    from spatial_v2.train_stage2 import EpochRolloverIterator, build_stage2_train_loader

    hab_dir = Path(DEFAULT_HAB_MULTIFOV_DIR)
    if not hab_dir.is_dir():
        pytest.skip(f"Habitat multi-FOV dir {hab_dir} not present on this node")
    try:
        k1_ds = Stage2SpatialDataset(
            split="train",
            num_views=4,
            grid_h=8,
            grid_w=8,
            max_seq_len=32,
            vocab_size=1024,
            e05_jsonl=None,
            max_captures=4,
            allow_surrogate_tokenizer=True,
        )
    except FileNotFoundError as exc:
        pytest.skip(f"K1 data not present on this node: {exc}")
    hab_ds = HabMultiFovStage2Dataset(
        root_dir=hab_dir,
        num_views=4,
        grid_h=8,
        grid_w=8,
        max_seq_len=32,
        vocab_size=1024,
        tokenizer=k1_ds.tokenizer,
        max_clips=4,
    )
    mix_ds = MultiStreamStage2Dataset(k1_ds=k1_ds, hab_ds=hab_ds, dyn4d_ds=None, hab_mix_prob=0.5, dyn4d_mix_prob=0.0, seed=7)
    clone = pickle.loads(pickle.dumps(mix_ds))
    assert len(clone) == len(mix_ds)

    loader = build_stage2_train_loader(
        mix_ds,
        batch_size=2,
        sampler=None,
        num_workers=2,
        pin_memory=False,
        collate_fn=collate_stage2_batch,
        generator=torch.Generator().manual_seed(0),
    )
    stream = EpochRolloverIterator(loader)
    stream.start()
    try:
        n_per_epoch = len(mix_ds) // 2
        for _ in range(n_per_epoch + 1):  # crosses one rollover
            b = stream.next()
            assert tuple(b["rgb_qwen"].shape[:2]) == (2, 4)
        assert stream.rollovers == 1
    finally:
        stream.close()


def test_cold_load_bf16_keeps_fp32_gdn_and_donor_bit_exact() -> None:
    """`cold_load_consolidated_bundle(dtype=bf16)` keeps FP32 GatedDeltaNet tensors and `log_gamma_donor` bit-exact.

    `1.0 + 1e-6` rounds to `1.0` in BF16, so any BF16 round trip of a protected tensor fails this test.
    """
    from spatial_v2.config import SpatialV2UnifiedConfig
    from spatial_v2.stage2_model import collect_fp32_dtype_manifest

    torch.manual_seed(5)
    cfg = SpatialV2UnifiedConfig.spatial_v2_v1(vla_head_mode="none", tiny=True, use_aux_slot_readout=True)
    model = SpatialV2Stage2Model.from_unified_config(cfg, gradient_checkpointing=False)
    probe = 1.0 + 1e-6
    assert torch.tensor(probe, dtype=torch.float32).to(torch.bfloat16).float().item() == 1.0
    protected = set(collect_fp32_dtype_manifest(model).keys())
    params = dict(model.named_parameters())
    gdn = sorted(k for k in protected if "linear_attn" in k)
    assert len(gdn) == 72
    with torch.no_grad():
        for i, k in enumerate(gdn):
            params[k].fill_(probe + i * 1e-7)
        model.scale_donor.log_gamma_donor = nn.Parameter(torch.tensor([probe], dtype=torch.float32), requires_grad=False)
        model.scale_donor.enabled = model.scale_donor.loaded = True
    ref = {k: params[k].detach().clone() for k in gdn}
    with tempfile.TemporaryDirectory() as td:
        bdir = Path(td) / "bundle"
        export_consolidated_bundle(bundle_dir=bdir, model=model)
        rel, _ = cold_load_consolidated_bundle(bdir, device="cpu", dtype=torch.bfloat16, offline=True, verify_sha256=True)
    rp = dict(rel.named_parameters())
    for k in gdn:
        assert rp[k].dtype == torch.float32, k
        assert torch.equal(rp[k], ref[k]), (k, (rp[k] - ref[k]).abs().max().item())
    assert rel.scale_donor.log_gamma_donor is not None
    assert rel.scale_donor.log_gamma_donor.dtype == torch.float32
    assert rel.scale_donor.log_gamma_donor.item() == torch.tensor(probe, dtype=torch.float32).item()
    assert rel.aux_slot_readout is not None
    assert all(p.dtype == torch.bfloat16 for p in rel.aux_slot_readout.parameters())
    emb = rel.lm.get_input_embeddings().weight
    assert emb.dtype == torch.bfloat16
    # Every other tensor takes exactly the dtype the model's own bf16 cast gives it (geometry heads stay FP32).
    want = {k: p.dtype for k, p in model.to(dtype=torch.bfloat16).named_parameters()}
    want["scale_donor.log_gamma_donor"] = torch.float32
    got = {k: p.dtype for k, p in rp.items()}
    assert got == want, sorted(k for k in set(got) | set(want) if got.get(k) != want.get(k))[:8]
    assert sum(d == torch.bfloat16 for d in got.values()) > 0
    verify_gated_deltanet_fp32(rel, expected_count=72)


def _s2_save_barrier_worker(rank: int, world_size: int, port: int, log_dir: str) -> None:
    import time
    from types import SimpleNamespace

    import spatial_v2.train_stage2 as TS

    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    dist.init_process_group(backend="gloo", rank=rank, world_size=world_size)
    try:
        logp = Path(log_dir)
        trims: list = []
        TS._gather_full_state_dict = lambda model, is_dist, sharding: {"w": torch.zeros(4)}
        TS.collect_fp32_dtype_manifest = lambda model: {}
        TS._malloc_trim = lambda: trims.append(1) or True

        def _slow_write(path, *a, **k):
            time.sleep(1.5)
            path.write_text("ok")
            (logp / "rank0_write_done.txt").write_text(f"{time.time()}\n")

        TS._write_stage2_payload = _slow_write
        model = SimpleNamespace(tiny=True, enforce_gated_deltanet_fp32=lambda: None)
        TS.save_stage2_checkpoint(logp / "step_000001.pt", model, None, 1, SimpleNamespace(), {}, is_dist=True,
                                  sharding="fsdp2", rank=rank)
        (logp / f"rank{rank}_returned.txt").write_text(f"{time.time()} {len(trims)}\n")
        tok = torch.tensor([float(rank + 1)])
        dist.all_reduce(tok)  # next collective lines up after the save
        assert float(tok.item()) == 3.0
    finally:
        dist.destroy_process_group()


def test_s2_save_checkpoint_post_save_barrier_and_heap_release(tmp_path: Path) -> None:
    """Carbon P1-1: ranks 1..N wait for rank 0's save/upload; rank 0 drops `full_sd`/`payload` and trims the heap."""
    mp.spawn(_s2_save_barrier_worker, args=(2, _find_free_port(), str(tmp_path)), nprocs=2, join=True)
    done = float((tmp_path / "rank0_write_done.txt").read_text().split()[0])
    r1_t, _ = (tmp_path / "rank1_returned.txt").read_text().split()
    _, r0_trims = (tmp_path / "rank0_returned.txt").read_text().split()
    assert float(r1_t) >= done, "rank 1 left save_stage2_checkpoint before rank 0 finished writing"
    assert int(r0_trims) >= 1 and (tmp_path / "step_000001.pt").read_text() == "ok"
