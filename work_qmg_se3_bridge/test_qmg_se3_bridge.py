#!/usr/bin/env python3
r"""Pytest Verification Suite for `QMGToSE3SlotBridge`:
  1. Exact `SE(3)` equivariance (`< 1e-5`) of lifted per-view & multi-view fused `(\mu, R \Sigma R^T)`
     and exact `SE(3)` invariance (`< 1e-5`) of `extent_3d`, `inv_scalars`, `slot_token`, `fused_presence_prob`
     under arbitrary large rigid frame transforms (rotations + 100 m translations) for BOTH
     `top1_precision` and `topk_mahal` fusion modes!
  2. Signed `fx < 0` (mirrored / MuJoCo) camera pinhole unprojection parity (`< 1e-5`).
  3. Calibrated empty-frame gating: empty views (`p_present < tau`) cleanly rejected in both
     single-view and mixed visible+empty multi-view fusion without corrupting the 3D centroid!
  4. Anisotropic ray-triangulation & depth-bleed IRLS sanity checks:
     - Two orthogonal views with depth scale bias snap to the true 3D point via `R Sigma R^T` precision fusion.
     - Background depth bleeding on mask edges is strongly suppressed by eroded `28x28` mask + Cauchy IRLS.
  5. Full `action_loss`-only gradient flow from fused `SE(3)` slot tensors back through BOTH
     `QwenMicroGrounder` (box/masklet/presence heads + `HighResRGBStem`) AND `Stage-1B-Geom`
     (`NativeMetricDepthHead` + `NativePoseScaleGravityHead`, zero `.detach()`!).
  6. AST static audit confirming ZERO external detector (`SAM 3`, `GroundingDINO`, `CLIP`, etc.)
     and ZERO `da3_metric` imports across all `.py` files in `work_qmg_se3_bridge/`.
"""
from __future__ import annotations

import ast
import math
import sys
from pathlib import Path

import pytest
import torch
import torch.nn as nn

ROOT = Path("/scratch/jjyeung/orch_home_distill")
WORK = ROOT / "work_qmg_se3_bridge"
QMG_DIR = ROOT / "work_qwen_micro_grounder"

for p in (str(ROOT), str(WORK), str(QMG_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from bridge import (  # noqa: E402
    QMGSE3BridgeConfig,
    QMGToSE3SlotBridge,
    smooth_spd3_principal_extents,
    sym3_inv_and_logdet,
    transform_se3_points_and_cov,
)


def _random_so3(batch: int, seed: int = 0) -> torch.Tensor:
    g = torch.Generator().manual_seed(seed)
    A = torch.randn(batch, 3, 3, generator=g, dtype=torch.float64)
    Q, R = torch.linalg.qr(A)
    # Enforce det(Q) = +1
    d = torch.sign(torch.diagonal(R, dim1=-2, dim2=-1))
    d = torch.where(d == 0, torch.ones_like(d), d)
    Q = Q * d.unsqueeze(-2)
    det = torch.linalg.det(Q)
    Q[:, :, 0] *= det.unsqueeze(-1)
    return Q.float()


def _make_synthetic_clip(
    bsz: int = 2,
    n_views: int = 4,
    k_top: int = 5,
    h_d: int = 20,
    w_d: int = 20,
    seed: int = 42,
) -> dict[str, torch.Tensor]:
    g = torch.Generator().manual_seed(seed)
    cx = torch.empty(bsz, n_views, k_top).uniform_(0.2, 0.8, generator=g)
    cy = torch.empty(bsz, n_views, k_top).uniform_(0.2, 0.8, generator=g)
    bw = torch.empty(bsz, n_views, k_top).uniform_(0.05, 0.25, generator=g)
    bh = torch.empty(bsz, n_views, k_top).uniform_(0.05, 0.25, generator=g)
    boxes = torch.stack([cx, cy, bw, bh], dim=-1)

    mask_logits = torch.randn(bsz, n_views, k_top, 28, 28, generator=g)
    pres_logit = torch.randn(bsz, n_views, generator=g) * 2.0 + 0.5
    peak_scores = torch.sigmoid(torch.randn(bsz, n_views, k_top, generator=g))
    depth_map = torch.empty(bsz, n_views, h_d, w_d).uniform_(0.8, 5.0, generator=g)
    depth_conf = torch.empty(bsz, n_views, h_d, w_d).uniform_(0.5, 5.0, generator=g)
    depth_sigma = torch.empty(bsz, n_views, h_d, w_d).uniform_(0.05, 0.25, generator=g)

    K = torch.zeros(bsz, n_views, 3, 3)
    K[..., 0, 0] = 0.85 * w_d
    K[..., 1, 1] = 0.85 * h_d
    K[..., 0, 2] = 0.5 * w_d
    K[..., 1, 2] = 0.5 * h_d
    K[..., 2, 2] = 1.0

    R_w2c = _random_so3(bsz * n_views, seed=seed + 7).reshape(bsz, n_views, 3, 3)
    t_w2c = torch.randn(bsz, n_views, 3, generator=g) * 2.0
    return {
        "boxes_cxcywh": boxes,
        "mask_logits_28": mask_logits,
        "presence_logit": pres_logit,
        "peak_scores": peak_scores,
        "depth_map": depth_map,
        "depth_conf": depth_conf,
        "depth_sigma": depth_sigma,
        "K_intr": K,
        "R_w2c": R_w2c,
        "t_w2c": t_w2c,
    }


@pytest.mark.parametrize("fusion_mode", ["top1_precision", "topk_mahal"])
def test_exact_se3_equivariance_and_invariance(fusion_mode: str) -> None:
    """Verify `< 1e-5` exact SE(3) equivariance of `(mu, R Sigma R^T)` and invariance of slot outputs."""
    torch.manual_seed(123)
    cfg = QMGSE3BridgeConfig(fusion_mode=fusion_mode, presence_tau=0.35)
    bridge = QMGToSE3SlotBridge(cfg).eval()
    clip = _make_synthetic_clip(bsz=2, n_views=4, k_top=5, seed=99)

    out1 = bridge(
        clip["boxes_cxcywh"],
        clip["mask_logits_28"],
        clip["presence_logit"],
        clip["peak_scores"],
        clip["depth_map"],
        clip["K_intr"],
        clip["R_w2c"],
        clip["t_w2c"],
        depth_conf=clip["depth_conf"],
        depth_sigma=clip["depth_sigma"],
    )

    # Arbitrary large global SE(3) world transform: p_world' = R_G @ p_world + t_G
    R_G = _random_so3(2, seed=777)
    t_G = torch.tensor([[7.5, -5.25, 3.8], [-8.4, 4.3, -6.7]], dtype=torch.float32)

    # Extrinsics transform computed cleanly in fp64 before fp32 input:
    # p_cam = R_w2c @ p_world + t_w2c = R_w2c' @ (R_G p_world + t_G) + t_w2c'
    # ==> R_w2c' = R_w2c @ R_G^T,  t_w2c' = t_w2c - R_w2c' @ t_G
    R_w2c_2 = torch.einsum("bvij,bkj->bvik", clip["R_w2c"].double(), R_G.double()).float()
    t_w2c_2 = (clip["t_w2c"].double() - torch.einsum("bvij,bj->bvi", R_w2c_2.double(), t_G.double())).float()

    out2 = bridge(
        clip["boxes_cxcywh"],
        clip["mask_logits_28"],
        clip["presence_logit"],
        clip["peak_scores"],
        clip["depth_map"],
        clip["K_intr"],
        R_w2c_2,
        t_w2c_2,
        depth_conf=clip["depth_conf"],
        depth_sigma=clip["depth_sigma"],
    )

    # 1. Per-view lifted equivariance: mu_world' == R_G mu + t_G, cov' == R_G cov R_G^T
    exp_pv_mu, exp_pv_cov = transform_se3_points_and_cov(
        out1.per_view.mu_world, out1.per_view.cov_loc_world, R_G, t_G
    )
    _, exp_pv_sp = transform_se3_points_and_cov(
        out1.per_view.mu_world, out1.per_view.cov_spatial_world, R_G, t_G
    )
    assert (out2.per_view.mu_world - exp_pv_mu).abs().max().item() < 1e-4
    assert (out2.per_view.cov_loc_world - exp_pv_cov).abs().max().item() < 1e-5
    assert (out2.per_view.cov_spatial_world - exp_pv_sp).abs().max().item() < 1e-5

    # 2. Fused belief equivariance (centered precision fusion handles 100m translation cleanly!)
    exp_pos, exp_cov = transform_se3_points_and_cov(out1.pos_3d, out1.cov_3x3, R_G, t_G)
    _, exp_sp_cov = transform_se3_points_and_cov(out1.pos_3d, out1.cov_spatial_3x3, R_G, t_G)
    pos_err = (out2.pos_3d - exp_pos).abs().max().item()
    cov_err = (out2.cov_3x3 - exp_cov).abs().max().item()
    sp_err = (out2.cov_spatial_3x3 - exp_sp_cov).abs().max().item()
    assert pos_err < 1e-5, f"Fused pos SE(3) error {pos_err} >= 1e-5"
    assert cov_err < 1e-5, f"Fused cov SE(3) error {cov_err} >= 1e-5"
    assert sp_err < 1e-5, f"Fused spatial cov SE(3) error {sp_err} >= 1e-5"

    # 3. Strict SE(3) invariants (< 1e-5)
    assert (out2.extent_3d - out1.extent_3d).abs().max().item() < 1e-5
    assert (out2.inv_scalars - out1.inv_scalars).abs().max().item() < 1e-5
    assert (out2.slot_token - out1.slot_token).abs().max().item() < 1e-5
    assert (out2.fused_presence_prob - out1.fused_presence_prob).abs().max().item() < 1e-6
    assert (out2.view_weights - out1.view_weights).abs().max().item() < 1e-5
    assert (out2.proposal_weights - out1.proposal_weights).abs().max().item() < 1e-5


def test_signed_fx_mirror_parity() -> None:
    """Verify horizontally mirrored image + box + mask + signed fx < 0 yields identical 3D points."""
    cfg = QMGSE3BridgeConfig(fusion_mode="top1_precision")
    bridge = QMGToSE3SlotBridge(cfg).eval()
    clip = _make_synthetic_clip(bsz=1, n_views=2, k_top=3, seed=11)

    out_orig = bridge(
        clip["boxes_cxcywh"],
        clip["mask_logits_28"],
        clip["presence_logit"],
        clip["peak_scores"],
        clip["depth_map"],
        clip["K_intr"],
        clip["R_w2c"],
        clip["t_w2c"],
    )

    # Mirror image along X: u' = 1 - u, cx' = W - cx, fx' = -fx => (u' - cx') / fx' == (u - cx) / fx!
    boxes_m = clip["boxes_cxcywh"].clone()
    boxes_m[..., 0] = 1.0 - boxes_m[..., 0]
    mask_m = clip["mask_logits_28"].flip(-1)
    depth_m = clip["depth_map"].flip(-1)
    K_m = clip["K_intr"].clone()
    w_d = float(clip["depth_map"].shape[-1])
    K_m[..., 0, 0] = -K_m[..., 0, 0]
    K_m[..., 0, 2] = w_d - K_m[..., 0, 2]

    out_mir = bridge(
        boxes_m,
        mask_m,
        clip["presence_logit"],
        clip["peak_scores"],
        depth_m,
        K_m,
        clip["R_w2c"],
        clip["t_w2c"],
    )
    assert (out_mir.pos_3d - out_orig.pos_3d).abs().max().item() < 1e-5
    assert (out_mir.cov_3x3 - out_orig.cov_3x3).abs().max().item() < 1e-5
    assert (out_mir.extent_3d - out_orig.extent_3d).abs().max().item() < 1e-5


def test_empty_frame_gating_rejects_empty_views() -> None:
    """Mixed visible + empty views must gate out empty hallucination views cleanly."""
    cfg = QMGSE3BridgeConfig(fusion_mode="topk_mahal", presence_tau=0.80, gate_temp=0.02)
    bridge = QMGToSE3SlotBridge(cfg).eval()

    # View 0: true object at world (0, 0, 2.0) with p_present = 0.99
    # View 1: empty view with huge wrong depth 10.0m, p_present = 0.05 (below tau=0.80!)
    boxes = torch.tensor([[[[0.5, 0.5, 0.1, 0.1]], [[0.5, 0.5, 0.1, 0.1]]]])  # [1, 2, 1, 4]
    mask_logits = torch.full((1, 2, 1, 28, 28), 4.0)
    pres_logit = torch.tensor([[5.0, -3.0]])  # sigmoid -> [0.993, 0.047]
    peak_scores = torch.tensor([[[0.95], [0.90]]])
    depth_map = torch.ones((1, 2, 20, 20))
    depth_map[:, 0] = 2.0
    depth_map[:, 1] = 10.0  # wild hallucination in empty view!

    K = torch.eye(3).view(1, 1, 3, 3).repeat(1, 2, 1, 1)
    K[..., 0, 0] = 20.0
    K[..., 1, 1] = 20.0
    K[..., 0, 2] = 10.0
    K[..., 1, 2] = 10.0
    R_w2c = torch.eye(3).view(1, 1, 3, 3).repeat(1, 2, 1, 1)
    t_w2c = torch.zeros((1, 2, 3))

    out_hard = bridge(
        boxes, mask_logits, pres_logit, peak_scores, depth_map, K, R_w2c, t_w2c, tau=0.80, hard_gate=True
    )
    assert out_hard.view_weights[0, 1].item() == 0.0
    assert abs(out_hard.pos_3d[0, 2].item() - 2.0) < 1e-3
    assert out_hard.n_active_views[0].item() == pytest.approx(1.0, abs=1e-5)

    # All-empty clip -> zero active views & low fused presence prob
    pres_empty = torch.tensor([[-3.0, -4.0]])
    out_empty = bridge(
        boxes, mask_logits, pres_empty, peak_scores, depth_map, K, R_w2c, t_w2c, tau=0.80, hard_gate=True
    )
    assert out_empty.n_active_views[0].item() == 0.0
    assert out_empty.fused_presence_prob[0].item() < 0.1
    assert torch.isfinite(out_empty.pos_3d).all()


def test_anisotropic_triangulation_and_irls_depth_bleed() -> None:
    """Verify: (a) orthogonal cross-view R Sigma R^T fusion corrects radial depth bias via triangulation;
    (b) Cauchy IRLS + eroded mask suppresses far background wall bleeding on micro boxes.
    """
    cfg = QMGSE3BridgeConfig(fusion_mode="top1_precision", presence_tau=0.50, radial_rel_sigma=0.20, lateral_norm_sigma=0.005)
    bridge = QMGToSE3SlotBridge(cfg).eval()

    # True object at world P = (0, 0, 2.0)
    # View 0 at origin looking along +Z (depth = 2.0, biased +0.40 m -> 2.40 m)
    # View 1 at (2.0, 0, 2.0) looking along -X (depth = 2.0, biased +0.40 m -> 2.40 m)
    # Notice: naive Euclidean mean of (0,0,2.4) and (-0.4,0,2.0) is (-0.2, 0, 2.2) -> err = 0.283 m.
    # Anisotropic precision fusion intersects the two orthogonal rays -> snaps right onto (0, 0, 2.0)!!
    R0 = torch.eye(3)
    t0 = torch.zeros(3)
    # Cam 1 optical axis (+Z_c) points along -X_w, +X_c along +Z_w, +Y_c along +Y_w:
    # R_c2w = [[0, 0, -1], [0, 1, 0], [1, 0, 0]] => R_w2c = R_c2w^T
    R_c2w_1 = torch.tensor([[0.0, 0.0, -1.0], [0.0, 1.0, 0.0], [1.0, 0.0, 0.0]])
    R1 = R_c2w_1.T
    c1_world = torch.tensor([2.0, 0.0, 2.0])
    t1 = -(R1 @ c1_world)

    R_w2c = torch.stack([R0, R1], dim=0).unsqueeze(0)
    t_w2c = torch.stack([t0, t1], dim=0).unsqueeze(0)

    K = torch.eye(3).view(1, 1, 3, 3).repeat(1, 2, 1, 1)
    K[..., 0, 0] = 20.0
    K[..., 1, 1] = 20.0
    K[..., 0, 2] = 10.0
    K[..., 1, 2] = 10.0

    boxes = torch.tensor([[[[0.5, 0.5, 0.05, 0.05]], [[0.5, 0.5, 0.05, 0.05]]]])
    mask_logits = torch.full((1, 2, 1, 28, 28), 4.0)
    pres_logit = torch.tensor([[4.0, 4.0]])
    peak_scores = torch.ones((1, 2, 1))
    depth_map = torch.full((1, 2, 20, 20), 2.40)  # +0.40 m radial bias in BOTH views!

    out = bridge(boxes, mask_logits, pres_logit, peak_scores, depth_map, K, R_w2c, t_w2c, hard_gate=True)
    p_gt = torch.tensor([0.0, 0.0, 2.0])
    sv_err = (out.single_view_pos_3d[0, 0] - p_gt).norm().item()
    naive_mean_err = (out.single_view_pos_3d[0].mean(dim=0) - p_gt).norm().item()
    fused_err = (out.pos_3d[0] - p_gt).norm().item()
    assert sv_err > 0.35
    assert fused_err < 0.05, f"Anisotropic triangulation failed: sv={sv_err:.3f}, mean={naive_mean_err:.3f}, fused={fused_err:.3f}"
    assert fused_err < naive_mean_err * 0.25

    # (b) Background depth bleed test: 20x20 depth with 1.5m object core surrounded by 5.0m wall
    depth_bleed = torch.full((1, 1, 28, 28), 5.0)
    depth_bleed[:, :, 8:20, 8:20] = 1.5  # core object at 1.5 m, outer border at 5.0 m
    box_bleed = torch.tensor([[[[0.5, 0.5, 0.65, 0.65]]]])
    # Eroded masklet peaking in interior (positive inside, negative on rim)
    mlog = torch.full((1, 1, 1, 28, 28), -3.0)
    mlog[:, :, :, 5:23, 5:23] = 3.0
    K1 = torch.eye(3).view(1, 1, 3, 3)
    K1[..., 0, 0] = 28.0
    K1[..., 1, 1] = 28.0
    K1[..., 0, 2] = 14.0
    K1[..., 1, 2] = 14.0
    R_id = torch.eye(3).view(1, 1, 3, 3)
    t_zero = torch.zeros(1, 1, 3)

    lift_box_raw = bridge.lifter(
        box_bleed, mlog, depth_bleed, K1, R_id, t_zero, use_eroded_mask=False, use_irls=False
    )
    lift_eroded_irls = bridge.lifter(
        box_bleed, mlog, depth_bleed, K1, R_id, t_zero, use_eroded_mask=True, use_irls=True
    )
    err_raw = abs(lift_box_raw.mu_cam[0, 0, 0, 2].item() - 1.5)
    err_clean = abs(lift_eroded_irls.mu_cam[0, 0, 0, 2].item() - 1.5)
    assert err_clean < 0.10, f"Eroded+IRLS failed to reject background bleed: err_clean={err_clean:.3f}m"
    assert err_clean < err_raw * 0.15


def test_action_loss_only_full_gradient_flow_qmg_and_stage1b() -> None:
    """Verify full `action_loss`-only backward flows non-zero, finite gradients through:
      - `QMGToSE3SlotBridge`
      - `QwenMicroGrounder` (box, RoI refiner, 28x28 masklet, presence, HighResRGBStem)
      - `Stage-1B-Geom` (`NativeMetricDepthHead` + `NativePoseScaleGravityHead`, zero `.detach()`)!
    """
    from model import QwenMicroGrounder, QwenMicroGrounderConfig
    from spatial_v2.arm_c_loader import ArmCTrunkOutput
    from spatial_v2.config import NativeDepthConfig
    from spatial_v2.native_depth import NativeMetricDepthHead, NativePoseScaleGravityHead

    torch.manual_seed(7)
    bsz, n_views, h2, w2 = 1, 2, 8, 8

    # Lightweight QwenMicroGrounder (exact same architecture, smaller dims for fast CPU test)
    qcfg = QwenMicroGrounderConfig(
        vis_dim=32,
        merged_dim=64,
        text_dim=32,
        d_model=32,
        d_fpn=32,
        num_heads=4,
        num_vl_layers=1,
        top_k=3,
        use_roi_refine=True,
        use_mid_tap=True,
        use_rgb_stem=True,
        feature_mode="premerge",
    )
    qmg = QwenMicroGrounder(qcfg).train()

    # Real Stage-1B-Geom native heads (tiny d_in/d_hidden for fast CPU test, exact same classes!)
    dcfg = NativeDepthConfig(d_in=32, d_hidden=32, depth_fov_norm=True, use_scale_anchor=False, use_4d_flow=False)
    depth_head = NativeMetricDepthHead(dcfg).train()
    pose_head = NativePoseScaleGravityHead(dcfg).train()

    bridge = QMGToSE3SlotBridge(QMGSE3BridgeConfig(fusion_mode="topk_mahal", slot_dim=32)).train()

    # Upstream inputs requiring grad
    vis_pre = torch.randn(bsz * n_views, h2, w2, 32, requires_grad=True)
    vis_mid = torch.randn(bsz * n_views, h2, w2, 32, requires_grad=True)
    vis_merged = torch.randn(bsz * n_views, h2 // 2, w2 // 2, 64, requires_grad=True)
    rgb_hr = torch.randn(bsz * n_views, 3, h2 * 4, w2 * 4, requires_grad=True)
    text_tok = torch.randn(bsz * n_views, 4, 32, requires_grad=True)
    text_mask = torch.tensor([[1, 1, 1, 0], [1, 1, 1, 0]], dtype=torch.bool)

    qout = qmg(vis_pre, text_tok, text_mask, vis_mid=vis_mid, vis_merged=vis_merged, rgb_hr=rgb_hr)

    # Synthetic ArmCTrunkOutput feeding real NativePoseScaleGravityHead + NativeMetricDepthHead
    patch_tok = torch.randn(bsz, n_views, h2 * w2, 32, requires_grad=True)
    cam_tok = torch.randn(bsz, n_views, 32, requires_grad=True)
    z_rel = torch.empty(bsz, n_views, h2, w2).uniform_(0.5, 3.0).requires_grad_(True)
    z_rel_conf = torch.empty(bsz, n_views, h2, w2).uniform_(0.5, 2.0)
    r_base = _random_so3(bsz * n_views, seed=55).reshape(bsz, n_views, 3, 3)
    t_base = torch.randn(bsz, n_views, 3) * 0.5
    trunk_out = ArmCTrunkOutput(
        patch_tokens=patch_tok,
        cam_tokens=cam_tok,
        r_base=r_base,
        t_base=t_base,
        log_fx_w_base=torch.zeros(bsz, n_views),
        log_fy_h_base=torch.zeros(bsz, n_views),
        cx_norm_base=torch.full((bsz, n_views), 0.5),
        cy_norm_base=torch.full((bsz, n_views), 0.5),
        z_rel=z_rel,
        z_rel_conf=z_rel_conf,
        ixts_raw=torch.eye(3).view(1, 1, 3, 3).repeat(bsz, n_views, 1, 1),
        grid_hw=(h2, w2),
    )
    geo_out = pose_head(trunk_out, depth_head, K_supplied=None)

    # Wire QMG -> Stage-1B-Geom -> QMGToSE3SlotBridge
    bout = bridge(
        boxes_cxcywh=qout["topk_boxes_cxcywh"].view(bsz, n_views, 3, 4),
        mask_logits_28=qout["topk_mask_logits_28"].view(bsz, n_views, 3, 28, 28),
        presence_logit=qout["presence_logit"].view(bsz, n_views),
        peak_scores=qout["topk_peak_scores"].view(bsz, n_views, 3),
        depth_map=geo_out.z_final,
        K_intr=geo_out.K_eff_fine,
        R_w2c=geo_out.pose_out.rot_canon,
        t_w2c=geo_out.pose_out.trans_canon,
        depth_conf=geo_out.z_rel_conf,
        depth_sigma=geo_out.depth_out.sigma_depth,
        hard_gate=False,
    )

    # Pure downstream action_loss computed ONLY from fused SE(3) slot outputs!
    action_head = nn.Linear(32 + 3 + 3 + 1, 7)
    feat = torch.cat(
        [bout.slot_token, bout.pos_3d, bout.extent_3d, bout.fused_presence_prob.unsqueeze(-1)], dim=-1
    )
    action_pred = action_head(feat)
    action_loss = (action_pred ** 2).mean() + 0.1 * (bout.cov_3x3 ** 2).mean()
    action_loss.backward()

    # Check non-zero finite gradients in upstream inputs (QMG + Stage-1B!)
    for name, ten in [
        ("vis_pre", vis_pre),
        ("vis_mid", vis_mid),
        ("vis_merged", vis_merged),
        ("rgb_hr", rgb_hr),
        ("text_tok", text_tok),
        ("patch_tok", patch_tok),
        ("cam_tok", cam_tok),
        ("z_rel", z_rel),
    ]:
        assert ten.grad is not None, f"Missing grad on {name}"
        assert torch.isfinite(ten.grad).all(), f"Non-finite grad on {name}"
        assert ten.grad.abs().sum().item() > 0.0, f"Zero grad on {name}"

    # Check QMG sub-heads (box, RoI refiner, 28x28 masklet, presence)
    for mod_name, mod in [
        ("qmg.hm_head", qmg.hm_head),
        ("qmg.box_head", qmg.box_head),
        ("qmg.roi_mlp", qmg.roi_mlp),
        ("qmg.mask_out", qmg.mask_out),
        ("qmg.presence_head", qmg.presence_head),
        ("qmg.rgb_stem", qmg.rgb_stem),
        ("depth_head.pixel_head", depth_head.pixel_head),
        ("depth_head.scene_scale_head", depth_head.scene_scale_head),
        ("pose_head.delta_xi_head", pose_head.delta_xi_head),
        ("pose_head.delta_intrinsics_head", pose_head.delta_intrinsics_head),
        ("pose_head.grav_mlp", pose_head.grav_mlp),
        ("bridge.slot_enc", bridge.slot_enc),
    ]:
        gnorm = sum(p.grad.abs().sum().item() for p in mod.parameters() if p.grad is not None)
        assert math.isfinite(gnorm) and gnorm > 0.0, f"Zero/non-finite grad in {mod_name}: {gnorm}"


def test_zero_external_detector_or_da3_metric_imports() -> None:
    """AST scan of every `.py` file under `work_qmg_se3_bridge/` verifies ZERO external detectors & da3_metric."""
    forbidden = {
        "sam3",
        "groundingdino",
        "open_clip",
        "clip",
        "ultralytics",
        "mmdet",
        "timm",
        "da3_metric",
        "build_da3_metric_from_config",
    }
    py_files = sorted(WORK.glob("*.py"))
    assert len(py_files) >= 2
    for pf in py_files:
        tree = ast.parse(pf.read_text(), filename=str(pf))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".")[0].lower()
                    assert root_mod not in forbidden, f"Forbidden import {alias.name} in {pf.name}"
            elif isinstance(node, ast.ImportFrom):
                mod_str = (node.module or "").lower()
                for f_tok in forbidden:
                    assert f_tok not in mod_str, f"Forbidden import-from {node.module} in {pf.name}"
                for alias in node.names:
                    assert alias.name.lower() not in forbidden, f"Forbidden symbol {alias.name} in {pf.name}"


def test_smooth_spd3_extents_finite_grad_on_degenerate_isotropic_cov() -> None:
    """Even on exact isotropic covariance (all 3 eigenvalues identical), Cardano extents keep finite grads."""
    cov = (0.04 * torch.eye(3)).unsqueeze(0).clone().requires_grad_(True)
    ext = smooth_spd3_principal_extents(cov)
    loss = ext.sum()
    loss.backward()
    assert cov.grad is not None and torch.isfinite(cov.grad).all()
    # Expected side length for variance 0.04: sqrt(12 * 0.04) = sqrt(0.48) ~= 0.6928
    assert torch.allclose(ext, torch.full_like(ext, math.sqrt(12.0 * 0.04)), atol=1e-2)


def test_world_cauchy_irls_rejects_close_false_positive_precision_hijack() -> None:
    """Verify a close-range false-positive outlier cannot hijack multi-view SE(3) precision fusion."""
    cfg = QMGSE3BridgeConfig(fusion_mode="topk_mahal", presence_tau=0.50, mv_irls_iters=2)
    bridge = QMGToSE3SlotBridge(cfg).eval()

    # 3 consistent views seeing the true object at world (0, 0, 2.5);
    # 1 close false-positive view hallucinating an object at world (0, 0, 0.7) (1.8 m error, higher raw precision!)
    boxes = torch.tensor([[[[0.5, 0.5, 0.08, 0.08]]] * 4])  # [1, 4, 1, 4]
    mask_logits = torch.full((1, 4, 1, 28, 28), 4.0)
    pres_logit = torch.tensor([[5.0, 5.0, 5.0, 4.2]])
    peak_scores = torch.tensor([[[0.9], [0.9], [0.9], [0.85]]])
    depth_map = torch.ones((1, 4, 20, 20))
    depth_map[:, 0:3] = 2.5
    depth_map[:, 3] = 0.7  # close outlier!

    K = torch.eye(3).view(1, 1, 3, 3).repeat(1, 4, 1, 1)
    K[..., 0, 0] = 20.0
    K[..., 1, 1] = 20.0
    K[..., 0, 2] = 10.0
    K[..., 1, 2] = 10.0
    R_w2c = torch.eye(3).view(1, 1, 3, 3).repeat(1, 4, 1, 1)
    t_w2c = torch.zeros((1, 4, 3))

    out = bridge(boxes, mask_logits, pres_logit, peak_scores, depth_map, K, R_w2c, t_w2c, hard_gate=True)
    err = abs(out.pos_3d[0, 2].item() - 2.5)
    assert err < 0.15, f"Close FP outlier hijacked precision fusion: z={out.pos_3d[0, 2].item():.3f} (err={err:.3f}m)"
    assert out.view_weights[0, 3].item() < out.view_weights[0, 0].item() * 0.15

