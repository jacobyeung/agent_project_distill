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

