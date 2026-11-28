"""Unit & invariant verification suite for Astra BS3 `GeoControlSlotsV2`.

Verifies:
  1. Exact SE(3) equivariance under random rotation R & translation t:
       pos -> R x + t, vel -> R v, cov -> R Sigma R^T, world_disp_4d -> R d,
       and invariant scalars / slot tokens / boxes / masklets / target_logits error < 1e-5.
  2. Transported belief SE(3) equivariance across streaming windows (`prev_to_curr_T`).
  3. Mirror / signed-fx coordinate parity (negative fx, reflected grid & finite SPD outputs).
  4. Strict streaming causality (perturbing frames t > now changes t <= now by <= 1e-5).
  5. `action_loss`-only full end-to-end gradient flow into EVERY BS3 component (pre-box
     high-res RGB pyramid, background-aware pixel-to-slot competition, box_head, grid_sample
     masklets, cross-view soft matching, 2-round relational refiner, and upstream geometry).
  6. Background-aware softmax conservation & causal coordinate-swap symmetry on identical slots.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import torch
import torch.nn as nn

ORCH_HOME = Path("/scratch/jjyeung/orch_home_distill")
WORK_DIR = ORCH_HOME / "work_bs3_slots_probe"
for _p in (ORCH_HOME, WORK_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from spatial_v2.config import GeoControlSlotsConfig
from spatial_v2.geo_heads import GeoDepthOutput, GeoPoseOutput, compute_plucker_rays, matrix_to_rotation_6d, unproject_depth
from spatial_v2.native_depth import NativeGeometryOutput, build_signed_intrinsics_matrix
from spatial_v2.native_slots import GatedSlotCrossAttention, GeoControlSlotsOutput, build_differentiable_box_grid

from geo_slots_v2 import (
    GeoControlSlotsV2,
    GeoControlSlotsV2Output,
    GeoSlotStreamStateV2,
    soft_match_se3_slot_loss,
    transform_se3_state,
)


def _random_so3(batch_size: int, seed: int = 0, device: torch.device = torch.device("cpu")) -> torch.Tensor:
    g = torch.Generator(device="cpu").manual_seed(seed)
    a = torch.randn((batch_size, 3, 3), generator=g, dtype=torch.float64)
    q, r = torch.linalg.qr(a)
    d = torch.sign(torch.diagonal(r, dim1=-2, dim2=-1))
    d = torch.where(d == 0, torch.ones_like(d), d)
    q = q * d.unsqueeze(-2)
    det = torch.linalg.det(q)
    # Flip column 0 if det < 0 so det(R) = +1 strictly
    q[:, :, 0] = q[:, :, 0] * det.unsqueeze(-1)
    return q.to(device=device, dtype=torch.float32)


def _make_synthetic_inputs(
    bsz: int = 2,
    n_views: int = 3,
    h_rgb: int = 64,
    w_rgb: int = 64,
    h2: int = 8,
    w2: int = 8,
    d_patch: int = 32,
    d_text: int = 32,
    n_text: int = 6,
    flow_horizons: tuple[int, ...] = (-1, 1, 4, 16),
    seed: int = 42,
    sign_x: float = 1.0,
    requires_grad: bool = False,
):
    g = torch.Generator().manual_seed(seed)
    rgb = torch.randn((bsz, n_views, 3, h_rgb, w_rgb), generator=g)
    patch_tokens = torch.randn((bsz, n_views, h2 * w2, d_patch), generator=g)
    text_embeds = torch.randn((bsz, n_text, d_text), generator=g)

    # Positive smooth depth
    log_depth = 0.7 + 0.35 * torch.randn((bsz, n_views, h2, w2), generator=g)
    depth = torch.exp(log_depth)
    log_var = -2.0 + 0.5 * torch.randn((bsz, n_views, h2, w2), generator=g)
    p_stat = torch.sigmoid(torch.randn((bsz, n_views, h2, w2), generator=g))
    delta_p_obj = 0.2 * torch.randn((bsz, n_views, h2, w2, len(flow_horizons), 3), generator=g)
    log_var_flow = -2.0 * torch.ones((bsz, n_views, h2, w2, len(flow_horizons)))

    # Valid SO(3) camera extrinsics w2c
    rot_mats = []
    for v in range(n_views):
        rot_mats.append(_random_so3(bsz, seed=seed + 100 + v))
    rot_w2c = torch.stack(rot_mats, dim=1)  # [B, N, 3, 3]
    trans_w2c = 0.8 * torch.randn((bsz, n_views, 3), generator=g)
    z_world = torch.tensor([0.0, 0.0, 1.0]).view(1, 1, 3)
    gravity_cam = torch.einsum("bnij,bnj->bni", rot_w2c, z_world.expand(bsz, n_views, 3))

    log_fx_w = torch.zeros((bsz, n_views))
    log_fy_h = torch.zeros((bsz, n_views))
    cx_norm = torch.full((bsz, n_views), 0.5)
    cy_norm = torch.full((bsz, n_views), 0.5)
    sx_t = torch.full((bsz, n_views), sign_x)

    K_fine = build_signed_intrinsics_matrix(log_fx_w, log_fy_h, cx_norm, cy_norm, float(w2), float(h2), sign_x=sx_t)
    K_merged = build_signed_intrinsics_matrix(
        log_fx_w, log_fy_h, cx_norm, cy_norm, float(w2 // 2), float(h2 // 2), sign_x=sx_t
    )

    if requires_grad:
        rgb.requires_grad_(True)
        patch_tokens.requires_grad_(True)
        log_depth.requires_grad_(True)
        delta_p_obj.requires_grad_(True)
        depth = torch.exp(log_depth)

    pmap_world = unproject_depth(depth, K_fine, rot_w2c, trans_w2c)  # [B, N, H2, W2, 3]
    # Camera frame points: P_cam = R_w2c @ P_world + t_w2c
    pmap_cam = torch.einsum("bnij,bnhwj->bnhwi", rot_w2c, pmap_world) + trans_w2c[:, :, None, None, :]
    plucker_fine = compute_plucker_rays(K_fine, rot_w2c, trans_w2c, h2, w2)
    plucker_merged = compute_plucker_rays(K_merged, rot_w2c, trans_w2c, h2 // 2, w2 // 2)

    depth_out = GeoDepthOutput(
        log_depth=log_depth,
        depth=depth,
        d_shape=log_depth - log_depth.mean(dim=(-2, -1), keepdim=True),
        mu_view=torch.zeros((bsz, n_views)),
        log_gamma_scene=torch.zeros((bsz,)),
        log_var_depth=log_var,
        sigma_depth=torch.exp(0.5 * log_var),
        rigidity_logits=torch.logit(p_stat.clamp(1e-4, 1.0 - 1e-4)),
        p_stat=p_stat,
        delta_p_obj=delta_p_obj,
        log_var_flow=log_var_flow,
    )
    pose_out = GeoPoseOutput(
        rot_6d=matrix_to_rotation_6d(rot_w2c),
        rot=rot_w2c,
        trans=trans_w2c,
        gravity=gravity_cam,
        log_fx_w=log_fx_w,
        log_fy_h=log_fy_h,
        pose_cov_log_diag=torch.zeros((bsz, n_views, 6)),
        plucker_pred=plucker_merged,
        rot_canon=rot_w2c,
        trans_canon=trans_w2c,
    )
    geo_out = NativeGeometryOutput(
        depth_out=depth_out,
        pose_out=pose_out,
        z0=depth,
        zK=depth,
        z_final=depth,
        z_rel=depth,
        z_rel_conf=torch.ones_like(depth),
        s_cam=torch.ones((bsz,)),
        s_anchor=torch.ones((bsz,)),
        scale_uncertainty=torch.full((bsz,), 0.1),
        focal_ratio=torch.ones((bsz, n_views)),
        focal_scaling_applied=False,
        K_eff_fine=K_fine,
        K_eff_merged=K_merged,
        pmap_world=pmap_world,
        pmap_cam=pmap_cam,
        plucker_fine=plucker_fine,
        plucker_merged=plucker_merged,
        floor_prob=torch.zeros_like(depth),
    )
    return rgb, patch_tokens, text_embeds, geo_out


def _transform_geo_out_se3(
    geo_out: NativeGeometryOutput, R: torch.Tensor, t: torch.Tensor
) -> NativeGeometryOutput:
    """Apply exact world-frame rigid SE(3) transform (R, t) to NativeGeometryOutput.

    World points transform as P' = R P + t, world velocities as V' = R V.
    Camera extrinsics w2c transform as R_w2c' = R_w2c @ R^T, t_w2c' = t_w2c - R_w2c' @ t,
    keeping P_cam = R_w2c' P' + t_w2c' = R_w2c P + t_w2c IDENTICAL.
    """
    bsz, n_views = geo_out.pose_out.rot_canon.shape[:2]
    R_n = R.unsqueeze(1)  # [B, 1, 3, 3]
    t_n = t.unsqueeze(1)  # [B, 1, 3]

    rot_new = torch.einsum("bnij,bnkj->bnik", geo_out.pose_out.rot_canon, R_n)  # R_w2c @ R^T
    trans_new = geo_out.pose_out.trans_canon - torch.einsum("bnij,bnj->bni", rot_new, t_n)

    pmap_world_new = torch.einsum("bij,bnhwj->bnhwi", R, geo_out.pmap_world) + t[:, None, None, None, :]
    flow_new = torch.einsum("bij,bnhwkj->bnhwki", R, geo_out.depth_out.delta_p_obj)

    depth_out_new = GeoDepthOutput(
        log_depth=geo_out.depth_out.log_depth,
        depth=geo_out.depth_out.depth,
        d_shape=geo_out.depth_out.d_shape,
        mu_view=geo_out.depth_out.mu_view,
        log_gamma_scene=geo_out.depth_out.log_gamma_scene,
        log_var_depth=geo_out.depth_out.log_var_depth,
        sigma_depth=geo_out.depth_out.sigma_depth,
        rigidity_logits=geo_out.depth_out.rigidity_logits,
        p_stat=geo_out.depth_out.p_stat,
        delta_p_obj=flow_new,
        log_var_flow=geo_out.depth_out.log_var_flow,
    )
    pose_out_new = GeoPoseOutput(
        rot_6d=matrix_to_rotation_6d(rot_new),
        rot=rot_new,
        trans=trans_new,
        gravity=geo_out.pose_out.gravity,
        log_fx_w=geo_out.pose_out.log_fx_w,
        log_fy_h=geo_out.pose_out.log_fy_h,
        pose_cov_log_diag=geo_out.pose_out.pose_cov_log_diag,
        plucker_pred=geo_out.pose_out.plucker_pred,
        rot_canon=rot_new,
        trans_canon=trans_new,
    )
    return NativeGeometryOutput(
        depth_out=depth_out_new,
        pose_out=pose_out_new,
        z0=geo_out.z0,
        zK=geo_out.zK,
        z_final=geo_out.z_final,
        z_rel=geo_out.z_rel,
        z_rel_conf=geo_out.z_rel_conf,
        s_cam=geo_out.s_cam,
        s_anchor=geo_out.s_anchor,
        scale_uncertainty=geo_out.scale_uncertainty,
        focal_ratio=geo_out.focal_ratio,
        focal_scaling_applied=geo_out.focal_scaling_applied,
        K_eff_fine=geo_out.K_eff_fine,
        K_eff_merged=geo_out.K_eff_merged,
        pmap_world=pmap_world_new,
        pmap_cam=geo_out.pmap_cam,  # strictly invariant!
        plucker_fine=geo_out.plucker_fine,
        plucker_merged=geo_out.plucker_merged,
        floor_prob=geo_out.floor_prob,
    )


def _tiny_cfg() -> GeoControlSlotsConfig:
    return GeoControlSlotsConfig(
        num_slots=32,
        slot_dim=64,
        stem_dim=32,
        mask_size=28,
        num_heads=4,
        multiscale_grid_sizes=(2, 4),
        flow_horizons=(-1, 1, 4, 16),
    )


def test_exact_se3_equivariance_and_invariance() -> None:
    """Random SO(3) R + translation t must transform (pos, vel, cov, disp) & preserve scalars < 1e-5."""
    torch.manual_seed(7)
    cfg = _tiny_cfg()
    model = GeoControlSlotsV2(cfg, d_patch_in=32, d_text_in=32).eval()
    rgb, patches, text_emb, geo = _make_synthetic_inputs(bsz=2, n_views=3, seed=7)

    R = _random_so3(2, seed=123)
    t = torch.tensor([[1.7, -2.3, 0.9], [-0.8, 3.1, -1.4]], dtype=torch.float32)
    geo_rot = _transform_geo_out_se3(geo, R, t)

    with torch.no_grad():
        out1 = model(rgb, patches, geo, text_embeds=text_emb, streaming_causal=False)
        out2 = model(rgb, patches, geo_rot, text_embeds=text_emb, streaming_causal=False)

    assert isinstance(out1, GeoControlSlotsOutput)
    assert isinstance(out1, GeoControlSlotsV2Output)

    # Expected transformed equivariant outputs
    pos_exp = torch.einsum("bij,bkj->bki", R, out1.pos_3d) + t.unsqueeze(1)
    vel_exp = torch.einsum("bij,bkj->bki", R, out1.vel_3d)
    disp_exp = torch.einsum("bij,bkhj->bkhi", R, out1.world_disp_4d)
    cov_exp = torch.einsum("bij,bkjl,bml->bkim", R, out1.cov_3x3, R)

    pos_err = float((out2.pos_3d - pos_exp).abs().max().item())
    vel_err = float((out2.vel_3d - vel_exp).abs().max().item())
    disp_err = float((out2.world_disp_4d - disp_exp).abs().max().item())
    cov_err = float((out2.cov_3x3 - cov_exp).abs().max().item())

    inv_err = float((out2.inv_scalars - out1.inv_scalars).abs().max().item())
    tok_err = float((out2.slot_tokens - out1.slot_tokens).abs().max().item())
    box_err = float((out2.box_cxcywh - out1.box_cxcywh).abs().max().item())
    msk_err = float((out2.masklet_weights - out1.masklet_weights).abs().max().item())
    tgt_err = float((out2.target_logits - out1.target_logits).abs().max().item())
    prs_err = float((out2.target_present_logit - out1.target_present_logit).abs().max().item())
    mch_err = float((out2.cross_view_match_weights - out1.cross_view_match_weights).abs().max().item())

    assert pos_err < 1e-5, f"pos_3d SE(3) equivariance error {pos_err} >= 1e-5"
    assert vel_err < 1e-5, f"vel_3d SE(3) equivariance error {vel_err} >= 1e-5"
    assert disp_err < 1e-5, f"world_disp_4d SE(3) equivariance error {disp_err} >= 1e-5"
    assert cov_err < 1e-5, f"cov_3x3 SE(3) equivariance error {cov_err} >= 1e-5"
    assert inv_err < 1e-5, f"inv_scalars SE(3) invariance error {inv_err} >= 1e-5"
    assert tok_err < 1e-5, f"slot_tokens SE(3) invariance error {tok_err} >= 1e-5"
    assert box_err < 1e-5, f"box_cxcywh SE(3) invariance error {box_err} >= 1e-5"
    assert msk_err < 1e-5, f"masklet_weights SE(3) invariance error {msk_err} >= 1e-5"
    assert tgt_err < 1e-5, f"target_logits SE(3) invariance error {tgt_err} >= 1e-5"
    assert prs_err < 1e-5, f"target_present_logit SE(3) invariance error {prs_err} >= 1e-5"
    assert mch_err < 1e-5, f"cross_view_match_weights SE(3) invariance error {mch_err} >= 1e-5"

    # Full 3x3 covariance must be strictly SPD everywhere
    sym_err = float((out1.cov_3x3 - out1.cov_3x3.transpose(-1, -2)).abs().max().item())
    min_eig = float(torch.linalg.eigvalsh(out1.cov_3x3).min().item())
    assert sym_err < 1e-6, f"cov_3x3 not symmetric: {sym_err}"
    assert min_eig > 0.0, f"cov_3x3 not SPD: min_eig={min_eig}"

    # Verify soft_match_se3_slot_loss is near-zero on exact SE(3)-transformed twin!
    T = torch.eye(4).unsqueeze(0).repeat(2, 1, 1)
    T[:, :3, :3] = R
    T[:, :3, 3] = t
    loss_dict = soft_match_se3_slot_loss(out1, out2, T)
    assert torch.isfinite(loss_dict["total"])
    assert float(loss_dict["l_pos"].item()) < 0.05


def test_streaming_belief_transport_se3_equivariance() -> None:
    """Transporting `prev_state` via `prev_to_curr_T` matches transforming the window directly."""
    torch.manual_seed(19)
    cfg = _tiny_cfg()
    model = GeoControlSlotsV2(cfg, d_patch_in=32, d_text_in=32).eval()
    rgb1, p1, txt, geo1 = _make_synthetic_inputs(bsz=1, n_views=2, seed=19)
    rgb2, p2, _, geo2 = _make_synthetic_inputs(bsz=1, n_views=2, seed=29)

    R = _random_so3(1, seed=77)
    t = torch.tensor([[-1.2, 0.6, 2.4]], dtype=torch.float32)
    T = torch.eye(4).unsqueeze(0)
    T[:, :3, :3] = R
    T[:, :3, 3] = t

    geo1_rot = _transform_geo_out_se3(geo1, R, t)
    geo2_rot = _transform_geo_out_se3(geo2, R, t)

    with torch.no_grad():
        # Path A: Run window 1 in frame 1, transport belief into frame 2 via prev_to_curr_T=T, fuse window 2 in frame 2
        out_w1 = model(rgb1, p1, geo1, text_embeds=txt, streaming_causal=True)
        out_path_a = model(
            rgb2, p2, geo2_rot, text_embeds=txt, prev_state=out_w1.next_state,
            prev_to_curr_T=T, streaming_causal=True,
        )
        # Path B: Run both windows natively in frame 2
        out_w1_rot = model(rgb1, p1, geo1_rot, text_embeds=txt, streaming_causal=True)
        out_path_b = model(
            rgb2, p2, geo2_rot, text_embeds=txt, prev_state=out_w1_rot.next_state,
            prev_to_curr_T=None, streaming_causal=True,
        )

    assert float((out_path_a.pos_3d - out_path_b.pos_3d).abs().max().item()) < 1e-5
    assert float((out_path_a.cov_3x3 - out_path_b.cov_3x3).abs().max().item()) < 1e-5
    assert float((out_path_a.inv_scalars - out_path_b.inv_scalars).abs().max().item()) < 1e-5


def test_mirror_and_signed_fx_coordinate_parity() -> None:
    """Negative fx (mirrored camera) keeps positive SPD geometry, finite outputs & exact grid parity."""
    torch.manual_seed(31)
    cfg = _tiny_cfg()
    model = GeoControlSlotsV2(cfg, d_patch_in=32, d_text_in=32).eval()

    rgb_pos, patches_pos, text_emb, geo_pos = _make_synthetic_inputs(bsz=1, n_views=2, seed=31, sign_x=1.0)
    rgb_neg, patches_neg, _, geo_neg = _make_synthetic_inputs(bsz=1, n_views=2, seed=31, sign_x=-1.0)

    # Signed fx flips x-coordinate of unprojected camera rays while keeping z > 0 identical
    assert torch.allclose(geo_pos.pmap_cam[..., 2], geo_neg.pmap_cam[..., 2], atol=1e-5)
    assert torch.allclose(geo_pos.pmap_cam[..., 0], -geo_neg.pmap_cam[..., 0], atol=1e-5)

    with torch.no_grad():
        out_neg = model(rgb_neg, patches_neg, geo_neg, text_embeds=text_emb)

    for name in ("slot_tokens", "pos_3d", "vel_3d", "cov_3x3", "box_cxcywh", "masklet_weights", "target_logits"):
        t_val = getattr(out_neg, name)
        assert torch.isfinite(t_val).all(), f"Non-finite output in {name} under signed fx < 0"
    assert float(torch.linalg.eigvalsh(out_neg.cov_3x3).min().item()) > 0.0

    # Mirror box grid parity: mirroring cx -> 1 - cx mirrors grid_x -> -grid_x and preserves grid_y
    box = torch.tensor([[[0.25, 0.40, 0.20, 0.30]]])
    box_mir = torch.tensor([[[0.75, 0.40, 0.20, 0.30]]])
    g1 = build_differentiable_box_grid(box, mask_size=28)
    g2 = build_differentiable_box_grid(box_mir, mask_size=28)
    assert torch.allclose(g1[..., 0], -torch.flip(g2[..., 0], dims=[-1]), atol=1e-6)
    assert torch.allclose(g1[..., 1], torch.flip(g2[..., 1], dims=[-1]), atol=1e-6)


def test_streaming_causality_no_future_leak() -> None:
    """Perturbing frames t > now must produce <= 1e-5 change in outputs at t <= now."""
    torch.manual_seed(53)
    cfg = _tiny_cfg()
    model = GeoControlSlotsV2(cfg, d_patch_in=32, d_text_in=32).eval()
    rgb, patches, text_emb, geo = _make_synthetic_inputs(bsz=1, n_views=4, seed=53)

    # Perturb frames 2 & 3 (keep frames 0 & 1 identical!)
    rgb_pert = rgb.clone()
    rgb_pert[:, 2:] = torch.randn_like(rgb_pert[:, 2:]) * 3.0
    patches_pert = patches.clone()
    patches_pert[:, 2:] = torch.randn_like(patches_pert[:, 2:]) * 3.0

    pmap_w_pert = geo.pmap_world.clone()
    pmap_w_pert[:, 2:] += 5.0
    pmap_c_pert = geo.pmap_cam.clone()
    pmap_c_pert[:, 2:] += 5.0
    ld_pert = geo.depth_out.log_depth.clone()
    ld_pert[:, 2:] += 1.0
    depth_pert = GeoDepthOutput(
        log_depth=ld_pert,
        depth=torch.exp(ld_pert),
        d_shape=geo.depth_out.d_shape,
        mu_view=geo.depth_out.mu_view,
        log_gamma_scene=geo.depth_out.log_gamma_scene,
        log_var_depth=geo.depth_out.log_var_depth,
        sigma_depth=geo.depth_out.sigma_depth,
        rigidity_logits=geo.depth_out.rigidity_logits,
        p_stat=geo.depth_out.p_stat,
        delta_p_obj=geo.depth_out.delta_p_obj,
        log_var_flow=geo.depth_out.log_var_flow,
    )
    geo_pert = NativeGeometryOutput(
        depth_out=depth_pert,
        pose_out=geo.pose_out,
        z0=depth_pert.depth,
        zK=depth_pert.depth,
        z_final=depth_pert.depth,
        z_rel=depth_pert.depth,
        z_rel_conf=geo.z_rel_conf,
        s_cam=geo.s_cam,
        s_anchor=geo.s_anchor,
        scale_uncertainty=geo.scale_uncertainty,
        focal_ratio=geo.focal_ratio,
        focal_scaling_applied=geo.focal_scaling_applied,
        K_eff_fine=geo.K_eff_fine,
        K_eff_merged=geo.K_eff_merged,
        pmap_world=pmap_w_pert,
        pmap_cam=pmap_c_pert,
        plucker_fine=geo.plucker_fine,
        plucker_merged=geo.plucker_merged,
        floor_prob=geo.floor_prob,
    )

    with torch.no_grad():
        out_a = model(rgb, patches, geo, text_embeds=text_emb, streaming_causal=True)
        out_b = model(rgb_pert, patches_pert, geo_pert, text_embeds=text_emb, streaming_causal=True)

    for name in (
        "slot_tokens_per_view",
        "presence_logits",
        "box_cxcywh",
        "masklet_weights",
        "pos_3d_per_view",
        "cov_3x3_per_view",
        "cross_view_match_weights",
    ):
        diff = float((getattr(out_a, name)[:, :2] - getattr(out_b, name)[:, :2]).abs().max().item())
        assert diff <= 1e-5, f"Future frame leaked into {name}[:, :2]: diff={diff}"

    # Sanity check: frames 2..3 DID change!
    diff_future = float((out_a.slot_tokens_per_view[:, 2:] - out_b.slot_tokens_per_view[:, 2:]).abs().max().item())
    assert diff_future > 1e-3


def test_action_loss_only_full_gradient_flow() -> None:
    """`action_loss` ALONE must flow finite non-zero gradients into EVERY BS3 component."""
    torch.manual_seed(61)
    cfg = _tiny_cfg()
    slots_mod = GeoControlSlotsV2(cfg, d_patch_in=32, d_text_in=32).train()
    ca16 = GatedSlotCrossAttention(lm_hidden_size=64, slot_dim=cfg.slot_dim, num_heads=4).train()
    ca24 = GatedSlotCrossAttention(lm_hidden_size=64, slot_dim=cfg.slot_dim, num_heads=4).train()
    action_head = nn.Linear(64, 7).train()

    params = list(slots_mod.parameters()) + list(ca16.parameters()) + list(ca24.parameters()) + list(action_head.parameters())
    opt = torch.optim.SGD(params, lr=0.25)

    rgb, patches, text_emb, geo = _make_synthetic_inputs(bsz=1, n_views=3, seed=61, requires_grad=True)
    lm_h0 = torch.randn((1, 12, 64))
    action_gt = torch.randn((1, 7))

    # Step 0 (slot_gate == 0): action_loss alone gives non-zero grad to slot_gate
    opt.zero_grad(set_to_none=True)
    out0 = slots_mod(rgb, patches, geo, text_embeds=text_emb, streaming_causal=False)
    h = ca16(lm_h0, out0.slot_tokens)
    h = ca24(h, out0.slot_tokens)
    pred0 = action_head(h.mean(dim=1))
    loss0 = nn.functional.mse_loss(pred0, action_gt)
    loss0.backward()
    assert ca16.slot_gate.grad is not None and float(ca16.slot_gate.grad.abs().item()) > 0.0
    assert ca24.slot_gate.grad is not None and float(ca24.slot_gate.grad.abs().item()) > 0.0
    opt.step()

    # Step 1 (slot_gate != 0): action_loss ALONE must reach every BS3 component & upstream inputs
    rgb1, patches1, text_emb1, geo1 = _make_synthetic_inputs(bsz=1, n_views=3, seed=62, requires_grad=True)
    opt.zero_grad(set_to_none=True)
    out1 = slots_mod(rgb1, patches1, geo1, text_embeds=text_emb1, streaming_causal=False)
    h1 = ca16(lm_h0, out1.slot_tokens)
    h1 = ca24(h1, out1.slot_tokens)
    pred1 = action_head(h1.mean(dim=1))
    loss1 = nn.functional.mse_loss(pred1, action_gt)
    loss1.backward()

    def _check_module_grad(mod: nn.Module, name: str) -> None:
        max_g = 0.0
        for p in mod.parameters():
            if p.requires_grad and p.grad is not None:
                assert torch.isfinite(p.grad).all(), f"Non-finite grad in {name}"
                max_g = max(max_g, float(p.grad.abs().max().item()))
        assert max_g > 0.0, f"Zero gradient in {name} from action_loss alone!"

    _check_module_grad(slots_mod.rgb_pyramid.stem_s2, "rgb_pyramid.stem_s2")
    _check_module_grad(slots_mod.rgb_pyramid.down_s4_conv, "rgb_pyramid.down_s4_conv")
    _check_module_grad(slots_mod.rgb_pyramid.fuse_s4, "rgb_pyramid.fuse_s4")
    _check_module_grad(slots_mod.pix_proj, "pix_proj")
    _check_module_grad(slots_mod.text_pix_film, "text_pix_film")
    _check_module_grad(slots_mod.slot_competition, "slot_competition")
    _check_module_grad(slots_mod.box_head, "box_head")
    _check_module_grad(slots_mod.masklet_conv, "masklet_conv")
    _check_module_grad(slots_mod.inv_geo_enc, "inv_geo_enc")
    _check_module_grad(slots_mod.match_app_proj, "match_app_proj")
    _check_module_grad(slots_mod.rel_refiner, "rel_refiner")
    _check_module_grad(slots_mod.ref_geo_enc, "ref_geo_enc")

    # Also verify direct gradient flow into upstream RGB, patch tokens, depth, and 4D flow!
    for t_in, name in (
        (rgb1, "rgb"),
        (patches1, "patch_tokens"),
        (geo1.depth_out.log_depth, "log_depth"),
        (geo1.depth_out.delta_p_obj, "delta_p_obj"),
    ):
        assert t_in.grad is not None and torch.isfinite(t_in.grad).all(), f"Missing/bad grad on {name}"
        assert float(t_in.grad.abs().max().item()) > 0.0, f"Zero grad on upstream {name}"


def test_background_conservation_and_causal_coordinate_swap() -> None:
    """Pixel-to-slot+bg sums to 1.0, cross-view match sums to 1.0, and swapping pos_3d swaps target_logits."""
    torch.manual_seed(73)
    cfg = _tiny_cfg()
    model = GeoControlSlotsV2(cfg, d_patch_in=32, d_text_in=32).eval()
    rgb, patches, text_emb, geo = _make_synthetic_inputs(bsz=1, n_views=2, seed=73)

    with torch.no_grad():
        out = model(rgb, patches, geo, text_embeds=text_emb)

    # 1. Softmax conservation
    pix_sum = out.slot_assign_prob.sum(dim=2) + out.bg_assign_prob
    assert torch.allclose(pix_sum, torch.ones_like(pix_sum), atol=1e-5)
    m_sum = out.cross_view_match_weights.sum(dim=-1)
    assert torch.allclose(m_sum, torch.ones_like(m_sum), atol=1e-5)

    # 2. Causal coordinate-swap equivariance on two IDENTICAL-appearance slots!
    inv = torch.randn((1, 5, cfg.slot_dim))
    inv[:, 1] = inv[:, 0]  # identical appearance for slots 0 and 1 (two identical bowls!)
    pos = torch.tensor(
        [[[-1.0, 0.0, 2.0], [1.0, 0.0, 2.0], [-0.9, 0.1, 2.0], [0.5, -0.5, 3.0], [0.0, 1.0, 2.5]]]
    )
    vel = torch.zeros_like(pos)
    cov = torch.eye(3).view(1, 1, 3, 3).repeat(1, 5, 1, 1) * 0.05
    vis = torch.ones((1, 5))
    ref_axes = torch.eye(3).unsqueeze(0)
    txt_ctx = torch.randn((1, cfg.slot_dim))

    pos_swap = pos.clone()
    pos_swap[:, 0], pos_swap[:, 1] = pos[:, 1].clone(), pos[:, 0].clone()

    with torch.no_grad():
        _, logits_orig, _ = model.rel_refiner(inv, pos, vel, cov, vis, ref_axes, txt_ctx)
        _, logits_swap, _ = model.rel_refiner(inv, pos_swap, vel, cov, vis, ref_axes, txt_ctx)

    # Because slots 0 & 1 have identical appearance, swapping their 3D coordinates MUST swap their target_logits!
    assert torch.allclose(logits_orig[:, 0], logits_swap[:, 1], atol=1e-5)
    assert torch.allclose(logits_orig[:, 1], logits_swap[:, 0], atol=1e-5)
    assert abs(float(logits_orig[0, 0] - logits_orig[0, 1])) > 1e-4, "Identical slots failed to differentiate by 3D geometry!"


def test_audit_p05_text_mask_p18_cov_rot_p11_overlap() -> None:
    """Verify Astra 6.2 audit invariants: P0.5 text mask isolation, P1.8 full R*Cov*R^T, P1.1 overlap skip."""
    torch.manual_seed(89)
    cfg = _tiny_cfg()
    model = GeoControlSlotsV2(cfg, d_patch_in=32, d_text_in=32).eval()
    rgb, patches, text_emb, geo = _make_synthetic_inputs(bsz=2, n_views=3, n_text=8, seed=89)

    # P0.5: Mask out tokens 4..7 (e.g., padding or gold answer tokens); perturbing them must change NOTHING!
    mask = torch.tensor(
        [[1, 1, 1, 1, 0, 0, 0, 0], [1, 1, 0, 0, 0, 0, 0, 0]], dtype=torch.bool
    )
    text_pert = text_emb.clone()
    text_pert[0, 4:] = 999.0
    text_pert[1, 2:] = -999.0

    with torch.no_grad():
        out_a = model(rgb, patches, geo, text_embeds=text_emb, text_attention_mask=mask)
        out_b = model(rgb, patches, geo, text_embeds=text_pert, text_attention_mask=mask)

    for name in ("slot_tokens", "pos_3d", "cov_3x3", "box_cxcywh", "masklet_weights", "target_logits", "target_present_logit"):
        diff = float((getattr(out_a, name) - getattr(out_b, name)).abs().max().item())
        assert diff <= 1e-6, f"P0.5 leak: masked text tokens perturbed {name} by {diff}"

    # All-False mask edge case must stay finite (no NaN from MHA)
    zero_mask = torch.zeros_like(mask)
    with torch.no_grad():
        out_z = model(rgb, patches, geo, text_embeds=text_emb, text_attention_mask=zero_mask)
    assert torch.isfinite(out_z.slot_tokens).all() and torch.isfinite(out_z.target_logits).all()

    # P1.8: world_to_base_T must rotate FULL 3x3 covariance as R @ Sigma @ R^T
    R = _random_so3(2, seed=401)
    t = torch.tensor([[0.5, -1.2, 0.3], [1.1, 0.4, -0.9]], dtype=torch.float32)
    T_wb = torch.eye(4).unsqueeze(0).repeat(2, 1, 1)
    T_wb[:, :3, :3] = R
    T_wb[:, :3, 3] = t
    with torch.no_grad():
        out_world = model(rgb, patches, geo, text_embeds=text_emb, text_attention_mask=mask)
        out_base = model(
            rgb, patches, geo, text_embeds=text_emb, text_attention_mask=mask,
            world_to_base_T=T_wb, base_transform_valid=torch.ones(2, dtype=torch.bool),
        )
    cov_exp = torch.einsum("bij,bkjl,bml->bkim", R, out_world.cov_3x3, R)
    pos_exp = torch.einsum("bij,bkj->bki", R, out_world.pos_3d) + t.unsqueeze(1)
    assert float((out_base.cov_3x3 - cov_exp).abs().max().item()) < 1e-5
    assert float((out_base.pos_3d - pos_exp).abs().max().item()) < 1e-5

    # P1.1: Overlapping window with skip_overlap_views=1 skips re-fusing overlap view 0
    rgb2, p2, _, geo2 = _make_synthetic_inputs(bsz=2, n_views=3, n_text=8, seed=97)
    with torch.no_grad():
        out_ov = model(
            rgb2, p2, geo2, text_embeds=text_emb, text_attention_mask=mask,
            prev_state=out_world.next_state, streaming_causal=True, skip_overlap_views=1,
        )
    assert torch.isfinite(out_ov.slot_tokens).all()
    assert out_ov.next_state.step_count == 6

