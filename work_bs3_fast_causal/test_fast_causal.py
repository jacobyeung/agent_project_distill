"""Pytest verification suite for Fast-Causal Arm C KV Cache, Single-Pass Causal Mask & 2x2 Token Pooler.

Tests:
  1. Strict fp32 numerical parity (`<= 1e-4`) between reference prefix-recompute `_causal_global_step`,
     single-pass causal-masked pass, `N=1` KV-cached streaming, and `N=2` chunked KV-cached streaming.
  2. Deployment bf16 parity over `W=8` frames.
  3. Zero future leakage (exact `0.0` diff at `<= t` when perturbing frames `> t`) for BOTH unpooled
     and 2x2 pooled modes.
  4. Bounded sliding FIFO eviction (`max_cache_views=8`) and clean episode reset (`exact 0.0` vs fresh).
  5. 2x2 pooled KV cache parity (`<= 1e-4` fp32), 4x cache reduction (`101` vs `401` tokens/view),
     and preserved full-resolution `20x20` local skip sensitivity.
  6. End-to-end `action_loss`-only gradient flow through causal mask + 2x2 token pooler + high-res
     skip unpooler + Arm C tail blocks + CameraDec + native depth/pose heads.
"""

from __future__ import annotations

import os
import pytest
import torch
import torch.nn as nn

from spatial_v2.arm_c_loader import DEFAULT_DA3_DIR
from spatial_v2.config import NativeDepthConfig, VLAActionHeadConfig
from spatial_v2.native_depth import NativeMetricDepthHead, NativePoseScaleGravityHead
from spatial_v2.vla_expert import NavActionHead, QwenOFTHead

from work_bs3_fast_causal.causal_arm_c import (
    GLOBAL_BLOCK_INDICES,
    CausalArmCTrunk,
    build_arm_c_trunk_safe,
)

STEP1K_CKPT = "/scratch/jjyeung/orch_home_distill/spatial_v2/runs/kt6_s1a_arm_c_v1/ckpt_step_001000.pt"


@pytest.fixture(scope="module")
def device() -> torch.device:
    assert torch.cuda.is_available(), "CUDA GPU 6 required for Arm C parity tests"
    return torch.device("cuda:0")


@pytest.fixture(scope="module")
def causal_trunk(device: torch.device) -> CausalArmCTrunk:
    delta = STEP1K_CKPT if os.path.isfile(STEP1K_CKPT) else None
    base = build_arm_c_trunk_safe(
        da3_path=DEFAULT_DA3_DIR,
        delta_ckpt=delta,
        trunk_mode="last4",
        rope_max_coord=27,
        include_metric_teacher=False,
        compute_file_hashes=False,
    )
    model = CausalArmCTrunk(
        base_trunk=base,
        use_token_pooling=False,
        use_grad_checkpoint_mid=True,
    ).to(device)
    model.eval()
    return model


def _make_rgb(bsz: int, n_views: int, device: torch.device, seed: int = 123) -> torch.Tensor:
    gen = torch.Generator(device="cpu").manual_seed(seed)
    return torch.randn(bsz, n_views, 3, 280, 280, generator=gen, dtype=torch.float32).to(device)


def _cat_step_outputs(outs):
    return {
        "patch_tokens": torch.cat([o.patch_tokens for o in outs], dim=1),
        "cam_tokens": torch.cat([o.cam_tokens for o in outs], dim=1),
        "r_base": torch.cat([o.r_base for o in outs], dim=1),
        "t_base": torch.cat([o.t_base for o in outs], dim=1),
        "z_rel": torch.cat([o.z_rel for o in outs], dim=1),
        "log_fx_w_base": torch.cat([o.log_fx_w_base for o in outs], dim=1),
    }


@torch.no_grad()
def test_fp32_numerical_parity_prefix_vs_masked_vs_kv_cache(
    causal_trunk: CausalArmCTrunk, device: torch.device
) -> None:
    causal_trunk.use_token_pooling = False
    causal_trunk.eval()
    rgb = _make_rgb(1, 4, device, seed=101)

    # Disable TF32 matmul during strict fp32 parity verification so matmul rounding is true IEEE fp32
    prev_tf32_mm = torch.backends.cuda.matmul.allow_tf32
    prev_tf32_cudnn = torch.backends.cudnn.allow_tf32
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    try:
        out_ref = causal_trunk.forward_reference_prefix(rgb, autocast_bf16=False)
        out_mask = causal_trunk(rgb, streaming_causal=True, autocast_bf16=False)

        # N=1 streaming step-by-step KV cache
        cache1 = causal_trunk.create_cache(max_cache_views=8)
        steps_1 = [
            causal_trunk.forward_step(rgb[:, t : t + 1], cache1, autocast_bf16=False)
            for t in range(rgb.shape[1])
        ]
        out_kv1 = _cat_step_outputs(steps_1)

        # N=2 chunked streaming KV cache (strictly causal within chunk)
        cache2 = causal_trunk.create_cache(max_cache_views=8)
        steps_2 = [
            causal_trunk.forward_step(rgb[:, 0:2], cache2, causal_within_chunk=True, autocast_bf16=False),
            causal_trunk.forward_step(rgb[:, 2:4], cache2, causal_within_chunk=True, autocast_bf16=False),
        ]
        out_kv2 = _cat_step_outputs(steps_2)
    finally:
        torch.backends.cuda.matmul.allow_tf32 = prev_tf32_mm
        torch.backends.cudnn.allow_tf32 = prev_tf32_cudnn

    # Unit-scale geometric outputs & LayerNorm'd token half must satisfy strict max_abs_diff <= 1e-4
    strict_abs_fields = ("r_base", "t_base", "z_rel", "log_fx_w_base")
    for f in strict_abs_fields:
        ref_t = getattr(out_ref, f)
        mask_t = getattr(out_mask, f)
        kv1_t = out_kv1[f]
        kv2_t = out_kv2[f]
        for label, a, b in [
            ("ref vs masked", ref_t, mask_t),
            ("ref vs kv1", ref_t, kv1_t),
            ("masked vs kv1", mask_t, kv1_t),
            ("masked vs kv2", mask_t, kv2_t),
        ]:
            diff = float((a - b).abs().max().item())
            assert diff <= 1e-4, f"fp32 {label} {f} max_abs_diff={diff:.3e} > 1e-4"

    # High-magnitude residual-stream tokens (~660 scale): assert mean_abs <= 1e-4 & max_rel <= 1e-4,
    # plus strict max_abs <= 1e-4 on the LayerNorm'd global half [..., 1536:]
    for f in ("patch_tokens", "cam_tokens"):
        ref_t = getattr(out_ref, f)
        mask_t = getattr(out_mask, f)
        kv1_t = out_kv1[f]
        kv2_t = out_kv2[f]
        scale = max(float(ref_t.abs().max().item()), 1.0)
        for label, a, b in [
            ("ref vs masked", ref_t, mask_t),
            ("ref vs kv1", ref_t, kv1_t),
            ("masked vs kv1", mask_t, kv1_t),
            ("masked vs kv2", mask_t, kv2_t),
        ]:
            max_abs = float((a - b).abs().max().item())
            mean_abs = float((a - b).abs().mean().item())
            max_rel = max_abs / scale
            assert mean_abs <= 1e-4, f"fp32 {label} {f} mean_abs={mean_abs:.3e} > 1e-4"
            assert max_rel <= 1e-4, f"fp32 {label} {f} max_rel={max_rel:.3e} > 1e-4"
        if f == "patch_tokens":
            for label, a, b in [
                ("ref vs masked", ref_t[..., 1536:], mask_t[..., 1536:]),
                ("ref vs kv1", ref_t[..., 1536:], kv1_t[..., 1536:]),
            ]:
                normed_diff = float((a - b).abs().max().item())
                assert normed_diff <= 1e-4, f"fp32 {label} patch_tokens_normed max_abs={normed_diff:.3e} > 1e-4"


@torch.no_grad()
def test_bf16_numerical_parity_w8(causal_trunk: CausalArmCTrunk, device: torch.device) -> None:
    causal_trunk.use_token_pooling = False
    causal_trunk.eval()
    rgb = _make_rgb(1, 8, device, seed=202)

    out_ref = causal_trunk.forward_reference_prefix(rgb, autocast_bf16=True)
    out_mask = causal_trunk(rgb, streaming_causal=True, autocast_bf16=True)

    cache = causal_trunk.create_cache(max_cache_views=8)
    steps = [
        causal_trunk.forward_step(rgb[:, t : t + 1], cache, autocast_bf16=True)
        for t in range(8)
    ]
    out_kv = _cat_step_outputs(steps)

    # BF16 SDPA / GEMM accumulation over 40 blocks: verify tight agreement on geometry & relative tokens
    for name, a, b, tol in [
        ("r_base ref vs mask", out_ref.r_base, out_mask.r_base, 1e-2),
        ("r_base ref vs kv", out_ref.r_base, out_kv["r_base"], 1e-2),
        ("t_base ref vs mask", out_ref.t_base, out_mask.t_base, 1e-2),
        ("t_base ref vs kv", out_ref.t_base, out_kv["t_base"], 1e-2),
        ("z_rel ref vs mask", out_ref.z_rel, out_mask.z_rel, 1e-2),
        ("z_rel ref vs kv", out_ref.z_rel, out_kv["z_rel"], 1e-2),
        ("log_fx_w_base ref vs mask", out_ref.log_fx_w_base, out_mask.log_fx_w_base, 1e-2),
        ("log_fx_w_base ref vs kv", out_ref.log_fx_w_base, out_kv["log_fx_w_base"], 1e-2),
    ]:
        err = float((a - b).abs().max().item())
        assert err <= tol, f"bf16 {name} max_abs={err:.4e} > {tol}"

    for f in ("patch_tokens", "cam_tokens"):
        a = getattr(out_ref, f)
        scale = max(float(a.abs().max().item()), 1.0)
        for label, b in [("mask", getattr(out_mask, f)), ("kv", out_kv[f])]:
            mean_rel = float((a - b).abs().mean().item()) / scale
            assert mean_rel <= 5e-4, f"bf16 {f} ref vs {label} mean_rel={mean_rel:.4e} > 5e-4"


@pytest.mark.parametrize("use_pooling", [False, True])
@torch.no_grad()
def test_zero_future_leakage(
    causal_trunk: CausalArmCTrunk, device: torch.device, use_pooling: bool
) -> None:
    causal_trunk.use_token_pooling = use_pooling
    causal_trunk.eval()

    rgb_a = _make_rgb(1, 5, device, seed=303)
    rgb_b = rgb_a.clone()
    # Aggressively perturb future views 3 and 4
    rgb_b[:, 3:] = rgb_b[:, 3:] + 5.0 * torch.randn_like(rgb_b[:, 3:])

    prev_tf32_mm = torch.backends.cuda.matmul.allow_tf32
    torch.backends.cuda.matmul.allow_tf32 = False
    try:
        out_a = causal_trunk(rgb_a, streaming_causal=True, autocast_bf16=False)
        out_b = causal_trunk(rgb_b, streaming_causal=True, autocast_bf16=False)
    finally:
        torch.backends.cuda.matmul.allow_tf32 = prev_tf32_mm

    for field in ("patch_tokens", "cam_tokens", "r_base", "t_base", "z_rel", "log_fx_w_base"):
        diff_past = float((getattr(out_a, field)[:, :3] - getattr(out_b, field)[:, :3]).abs().max().item())
        assert diff_past == 0.0, f"Future leakage detected (pool={use_pooling}) in {field}: diff={diff_past:.3e}"
        diff_fut = float((getattr(out_a, field)[:, 3:] - getattr(out_b, field)[:, 3:]).abs().max().item())
        assert diff_fut > 1e-4, f"Perturbed future views did not affect {field}"


@torch.no_grad()
def test_bounded_fifo_eviction_and_clean_episode_reset(
    causal_trunk: CausalArmCTrunk, device: torch.device
) -> None:
    causal_trunk.use_token_pooling = False
    causal_trunk.eval()

    cache = causal_trunk.create_cache(max_cache_views=8)
    ep_a = _make_rgb(1, 12, device, seed=404)
    for t in range(12):
        _ = causal_trunk.forward_step(ep_a[:, t : t + 1], cache, autocast_bf16=True)
        assert cache.num_cached_views == min(t + 1, 8)
        assert cache.total_views_seen == t + 1
    assert set(cache.layer_kvs.keys()) == set(GLOBAL_BLOCK_INDICES)
    assert cache.num_cached_views == 8

    # Clean episode reset
    cache.reset()
    assert cache.num_cached_views == 0
    assert cache.total_views_seen == 0
    assert len(cache.layer_kvs) == 0

    # Episode B on reset cache must be bit-for-bit identical to brand-new cache
    ep_b = _make_rgb(1, 3, device, seed=505)
    fresh_cache = causal_trunk.create_cache(max_cache_views=8)
    outs_reset = [
        causal_trunk.forward_step(ep_b[:, t : t + 1], cache, autocast_bf16=False) for t in range(3)
    ]
    outs_fresh = [
        causal_trunk.forward_step(ep_b[:, t : t + 1], fresh_cache, autocast_bf16=False) for t in range(3)
    ]
    for t in range(3):
        for field in ("patch_tokens", "cam_tokens", "r_base", "t_base", "z_rel"):
            diff = float((getattr(outs_reset[t], field) - getattr(outs_fresh[t], field)).abs().max().item())
            assert diff == 0.0, f"Episode reset residue at t={t} field={field}: diff={diff:.3e}"


@torch.no_grad()
def test_pooled_kv_cache_parity_and_highres_skip_preservation(
    causal_trunk: CausalArmCTrunk, device: torch.device
) -> None:
    causal_trunk.use_token_pooling = True
    causal_trunk.eval()
    rgb = _make_rgb(1, 4, device, seed=606)

    prev_tf32_mm = torch.backends.cuda.matmul.allow_tf32
    torch.backends.cuda.matmul.allow_tf32 = False
    try:
        out_mask = causal_trunk(rgb, streaming_causal=True, autocast_bf16=False)
        cache = causal_trunk.create_cache(max_cache_views=8)
        steps = [
            causal_trunk.forward_step(rgb[:, t : t + 1], cache, autocast_bf16=False) for t in range(4)
        ]
        out_kv = _cat_step_outputs(steps)
    finally:
        torch.backends.cuda.matmul.allow_tf32 = prev_tf32_mm

    # Full 20x20 output preserved for DualDPT / native depth / high-res mask heads
    assert out_mask.grid_hw == (20, 20)
    assert out_mask.patch_tokens.shape == (1, 4, 400, 3072)
    assert out_mask.z_rel.shape == (1, 4, 20, 20)

    # KV cache uses 101 pooled tokens/view instead of 401 (4x smaller)
    k0 = cache.layer_kvs[GLOBAL_BLOCK_INDICES[0]][0]
    assert k0.shape[3] == 101, f"Expected 101 pooled tokens/view in KV cache, got {k0.shape[3]}"

    # Exact fp32 parity between pooled single-pass causal-masked and pooled KV-cached streaming
    for field in ("r_base", "t_base", "z_rel"):
        diff = float((getattr(out_mask, field) - out_kv[field]).abs().max().item())
        assert diff <= 1e-4, f"Pooled fp32 masked vs kv {field} max_abs={diff:.3e} > 1e-4"
    for field in ("patch_tokens", "cam_tokens"):
        a = getattr(out_mask, field)
        b = out_kv[field]
        scale = max(float(a.abs().max().item()), 1.0)
        mean_abs = float((a - b).abs().mean().item())
        max_rel = float((a - b).abs().max().item()) / scale
        assert mean_abs <= 1e-4, f"Pooled fp32 masked vs kv {field} mean_abs={mean_abs:.3e} > 1e-4"
        assert max_rel <= 1e-4, f"Pooled fp32 masked vs kv {field} max_rel={max_rel:.3e} > 1e-4"

    # High-res local skip preserves high-frequency checkerboard detail even when 2x2 patch mean is ~0
    rgb_hf = rgb[:, :1].clone()
    yy, xx = torch.meshgrid(
        torch.arange(280, device=device), torch.arange(280, device=device), indexing="ij"
    )
    checker = (((yy // 14) + (xx // 14)) % 2).float() * 2.0 - 1.0  # alternates +/-1 at 14px patch grid
    rgb_hf = rgb_hf + 0.5 * checker.view(1, 1, 1, 280, 280)
    out_orig = causal_trunk(rgb[:, :1], streaming_causal=True, autocast_bf16=False)
    out_hf = causal_trunk(rgb_hf, streaming_causal=True, autocast_bf16=False)
    hf_diff = float((out_orig.patch_tokens - out_hf.patch_tokens).abs().max().item())
    assert hf_diff > 1e-3, f"High-res 20x20 local skip did not respond to patch-level HF pattern: {hf_diff:.3e}"


def test_action_loss_only_gradient_flow_through_causal_mask_and_pooler(
    causal_trunk: CausalArmCTrunk, device: torch.device
) -> None:
    """Verify action_loss ALONE flows finite non-zero grads into pooler, skip_unpooler, tail blocks & cam_dec."""
    causal_trunk.use_token_pooling = True
    causal_trunk.train()
    causal_trunk.zero_grad(set_to_none=True)

    # Ensure pooler, skip_unpooler, tail blocks[36..39], norm, cam_dec require grad
    for p in causal_trunk.pooler.parameters():
        p.requires_grad_(True)
    for p in causal_trunk.skip_unpooler.parameters():
        p.requires_grad_(True)

    d_lm = 256
    depth_cfg = NativeDepthConfig(d_in=causal_trunk.d_cat, d_hidden=128)
    native_depth = NativeMetricDepthHead(depth_cfg).to(device)
    native_pose = NativePoseScaleGravityHead(depth_cfg).to(device)
    bridge = nn.Linear(causal_trunk.d_cat + 4, d_lm).to(device)
    vla_cfg = VLAActionHeadConfig(
        vla_head_mode="qwen_oft",
        d_model=128,
        num_heads=4,
        chunk_size=8,
        action_dim=7,
        proprio_dim=8,
        tap_layers=(24,),
        detach_backbone=False,
    )
    oft_head = QwenOFTHead(vla_cfg, lm_hidden_size=d_lm).to(device)
    nav_head = NavActionHead(vla_cfg, lm_hidden_size=d_lm).to(device)

    rgb = _make_rgb(1, 2, device, seed=707)
    tout = causal_trunk(rgb, streaming_causal=True, autocast_bf16=True)
    geo = native_pose(tout, native_depth, streaming_causal=True)

    # Pack patch tokens + live depth + pose translation into downstream tap tensor (zero detach!)
    bsz, n_v, n_p, _ = tout.patch_tokens.shape
    t_exp = geo.pose_out.trans_canon.unsqueeze(2).expand(bsz, n_v, n_p, 3)
    z_exp = geo.z_final.reshape(bsz, n_v, n_p, 1)
    tap24 = bridge(torch.cat([tout.patch_tokens, t_exp, z_exp], dim=-1)).reshape(bsz, n_v * n_p, d_lm)

    actions_gt = torch.zeros((bsz, 8, 7), device=device)
    proprio = torch.zeros((bsz, 8), device=device)
    nav_gt = torch.tensor([1], device=device, dtype=torch.long)

    l_oft, _ = oft_head.compute_loss(actions_gt, backbone_taps={24: tap24}, proprio=proprio)
    l_nav, _ = nav_head.compute_loss(nav_gt, backbone_taps={24: tap24})
    action_loss = l_oft + l_nav
    action_loss.backward()

    vit = causal_trunk.base_trunk.da3.backbone.pretrained
    checks = {
        "pooler.dw_conv": causal_trunk.pooler.dw_conv.weight.grad,
        "pooler.proj_down": causal_trunk.pooler.proj_down.weight.grad,
        "pooler.proj_up": causal_trunk.pooler.proj_up.weight.grad,
        "skip_unpooler.39.out_proj": causal_trunk.skip_unpooler.fusers["39"].out_proj.weight.grad,
        "vit.blocks[36].attn.qkv": vit.blocks[36].attn.qkv.weight.grad,
        "vit.blocks[39].attn.qkv": vit.blocks[39].attn.qkv.weight.grad,
        "da3.cam_dec.fc_t": causal_trunk.base_trunk.da3.cam_dec.fc_t.weight.grad,
        "native_depth.pixel_head": native_depth.pixel_head.weight.grad,
        "native_pose.delta_xi_head": native_pose.delta_xi_head.weight.grad,
    }
    for name, g in checks.items():
        assert g is not None, f"Missing gradient on {name}"
        assert torch.isfinite(g).all(), f"Non-finite gradient on {name}"
        norm = float(g.float().norm().item())
        assert norm > 0.0, f"Zero gradient on {name}"

    causal_trunk.zero_grad(set_to_none=True)
    causal_trunk.eval()
