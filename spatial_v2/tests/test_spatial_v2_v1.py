"""Comprehensive verification suite for Spatial-V2 v1.0 modular integration.

Covers every architectural, numerical, causality, SE(3), streaming, multi-resolution,
fast-kernel, navigation, FSDP2, and cold-reload invariant from:
  - `bluesky_20261128/reports/bs4_spatial_v2_v1_codex.md`
  - `bluesky_20261128/reports/result_qmg_se3_bridge.md` (Section 7)
"""

from __future__ import annotations

import os
import socket
import tempfile
from pathlib import Path
from typing import Dict, Tuple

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
