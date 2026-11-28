#!/usr/bin/env python3
"""Differentiable `QMGToSE3SlotBridge`: Native `QwenMicroGrounder` -> `Stage-1B-Geom` Metric 3D
Lifting -> `BS3 SE(3)` Precision-Weighted Multi-View Belief Fusion & `R Sigma R^T` Covariance.

100% Single-Checkpoint Differentiable, ZERO External Detectors (`SAM 3` / `GroundingDINO` / `CLIP`)
and ZERO External `da3_metric`:
  1. `DifferentiableMasklet3DLifter`:
     - Samples `Stage-1B-Geom` native metric depth (`z_final` or DualDPT-guided `z_hi`) + depth
       confidence/sigma over `QwenMicroGrounder`'s differentiable refined boxes & eroded `28x28`
       masklets via `F.grid_sample(..., align_corners=False)` (exact parity with
       `spatial_v2/native_slots.py::build_differentiable_box_grid`).
     - Unprojects through pinhole intrinsics `K` (supporting signed `fx < 0`) in camera frame.
     - Applies differentiable camera-frame Cauchy IRLS outlier reweighting to suppress background
       depth-edge bleeding on `<1%` micro-objects without discrete thresholding or `.detach()`.
     - Estimates camera-frame 3D centroid `mu_cam`, object spatial covariance `cov_spatial_cam`,
       anisotropic viewing-ray measurement covariance `cov_loc_cam` (tight lateral ray precision,
       wider radial depth uncertainty for true cross-view triangulation!), and `SE(3)`-invariant
       3D OBB physical extent `extent_3d`.
     - Transports cleanly into world frame via `(R_w2c, t_w2c)`:
         `mu_world  = R_w2c^T @ (mu_cam - t_w2c)`
         `cov_world = R_w2c^T @ cov_cam @ R_w2c` (`R_c2w Sigma_cam R_c2w^T`, exact SPD).
  2. `SE3PrecisionBeliefFuser`:
     - Gates views with calibrated empty-frame presence (`p_present >= tau`, smooth differentiable
       gate during training, optional exact threshold gate during evaluation).
     - Performs exact `SE(3)`-equivariant centered precision-weighted Gaussian belief fusion
       (`Sigma_fused^{-1} = sum_v w_v Sigma_v^{-1}`) in fp64-internal closed-form 3x3 SPD algebra,
       with optional `SE(3)`-invariant cross-view Mahalanobis Top-K consensus to lift micro-objects
       out of Top-5 proposals and reject single-view false-positive outliers.
  3. `QMGToSE3SlotBridge`:
     - Wraps lifting + fusion + `SE(3)`-structured slot token encoding (`pos_3d -> R x + t`,
       `cov_3x3 -> R Sigma R^T`, strictly `SE(3)`-invariant `slot_token` & `extent_3d`) for drop-in
       integration into `Spatial-V2 v1.0` (`GeoControlSlotsV2`).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F


# ---------------------------------------------------------------------------
# Exact fp64-Internal 3x3 SPD & SE(3) Algebra (Zero cuSOLVER Sync, Exact R Sigma R^T)
# ---------------------------------------------------------------------------


def sym3_regularize(M: torch.Tensor, eps: float = 1e-4) -> torch.Tensor:
    """Symmetrize a `[..., 3, 3]` matrix in fp32 and add isotropic `eps * I_3`."""
    Mf = M.float()
    Ms = 0.5 * (Mf + Mf.transpose(-1, -2))
    if eps > 0.0:
        eye = torch.eye(3, device=Ms.device, dtype=torch.float32)
        Ms = Ms + float(eps) * eye
    return Ms


def sym3_det(M: torch.Tensor) -> torch.Tensor:
    """Exact determinant of `[..., 3, 3]` matrix."""
    a00 = M[..., 0, 0]
    a01 = M[..., 0, 1]
    a02 = M[..., 0, 2]
    a10 = M[..., 1, 0]
    a11 = M[..., 1, 1]
    a12 = M[..., 1, 2]
    a20 = M[..., 2, 0]
    a21 = M[..., 2, 1]
    a22 = M[..., 2, 2]
    return (
        a00 * (a11 * a22 - a12 * a21)
        - a01 * (a10 * a22 - a12 * a20)
        + a02 * (a10 * a21 - a11 * a20)
    )


def sym3_inv_and_logdet(M: torch.Tensor, eps: float = 1e-4) -> Tuple[torch.Tensor, torch.Tensor]:
    """Closed-form inverse and log-determinant of `[..., 3, 3]` SPD matrix (fp64 internal, fp32 out).

    Exact `SE(3)` properties:
      - `inv(R M R^T) == R inv(M) R^T`
      - `logdet(R M R^T) == logdet(M)`
    """
    Md = M.to(torch.float64)
    A = 0.5 * (Md + Md.transpose(-1, -2))
    if eps > 0.0:
        A = A + float(eps) * torch.eye(3, device=A.device, dtype=torch.float64)

    a00, a01, a02 = A[..., 0, 0], A[..., 0, 1], A[..., 0, 2]
    a11, a12 = A[..., 1, 1], A[..., 1, 2]
    a22 = A[..., 2, 2]

    c00 = a11 * a22 - a12 * a12
    c01 = a02 * a12 - a01 * a22
    c02 = a01 * a12 - a02 * a11
    c11 = a00 * a22 - a02 * a02
    c12 = a01 * a02 - a00 * a12
    c22 = a00 * a11 - a01 * a01

    det = (a00 * c00 + a01 * c01 + a02 * c02).clamp(min=1e-18)
    inv_det = 1.0 / det

    row0 = torch.stack([c00, c01, c02], dim=-1)
    row1 = torch.stack([c01, c11, c12], dim=-1)
    row2 = torch.stack([c02, c12, c22], dim=-1)
    inv_A = torch.stack([row0, row1, row2], dim=-2) * inv_det[..., None, None]
    logdet = torch.log(det)
    return inv_A.to(torch.float32), logdet.to(torch.float32)


def cov3_se3_invariants(cov_3x3: torch.Tensor, eps: float = 1e-5) -> torch.Tensor:
    """Smooth, strictly `SE(3)`-invariant scalar summary of `[..., 3, 3]` SPD covariance.

    Returns `[..., 4]`: `[log(tr(S)), 0.5*log(tr(S^2)), log(det(S))/3, sqrt(tr(S)/3)]`.
    Smooth everywhere (zero degenerate-eigenvalue backward singularities).
    """
    Md = cov_3x3.to(torch.float64)
    S = 0.5 * (Md + Md.transpose(-1, -2)) + float(eps) * torch.eye(3, device=Md.device, dtype=torch.float64)
    tr1 = (S[..., 0, 0] + S[..., 1, 1] + S[..., 2, 2]).clamp(min=1e-12)
    tr2 = (S * S).sum(dim=(-2, -1)).clamp(min=1e-18)
    det = sym3_det(S).clamp(min=1e-18)
    return torch.stack(
        [
            torch.log(tr1),
            0.5 * torch.log(tr2),
            torch.log(det) / 3.0,
            torch.sqrt(tr1 / 3.0),
        ],
        dim=-1,
    ).to(torch.float32)


def smooth_spd3_principal_extents(cov_3x3: torch.Tensor, eps: float = 1e-5, scale: float = math.sqrt(12.0)) -> torch.Tensor:
    """Differentiable `SE(3)`-invariant principal 3D box extents `[..., 3]` (sorted ascending) from SPD `cov_3x3`.

    Uses exact closed-form Cardano trigonometric eigenvalues of a symmetric 3x3 matrix in fp64,
    with smooth clipping of `cos(3*theta)` to `[-1 + 1e-7, 1 - 1e-7]` so gradients remain strictly
    finite even when two eigenvalues coincide (e.g. isotropic / flat synthetic tensors)!

    For a uniform 3D box of side lengths `(L1, L2, L3)`, variance along axis `i` is `L_i^2 / 12`,
    hence `L_i = sqrt(12 * lambda_i)`.
    """
    S = cov_3x3.to(torch.float64)
    S = 0.5 * (S + S.transpose(-1, -2))
    eye = torch.eye(3, device=S.device, dtype=torch.float64)
    S = S + float(eps) * eye

    # Mean eigenvalue q = tr(S) / 3
    q = (S[..., 0, 0] + S[..., 1, 1] + S[..., 2, 2]) / 3.0
    B = S - q[..., None, None] * eye
    # p = sqrt(tr(B^2) / 6) with smooth floor to avoid 0/0 backward
    p2 = (B * B).sum(dim=(-2, -1)) / 6.0
    p = torch.sqrt(p2 + 1e-14)
    inv_p = 1.0 / p
    C = B * inv_p[..., None, None]
    r = 0.5 * sym3_det(C)
    # Smooth clamp inside (-1, 1) so d/dr acos(r) is always finite
    r_safe = torch.clamp(r, min=-1.0 + 1e-7, max=1.0 - 1e-7)
    phi = torch.acos(r_safe) / 3.0

    # Ordered eigenvalues: lam0 <= lam1 <= lam2
    lam2 = q + 2.0 * p * torch.cos(phi)
    lam0 = q + 2.0 * p * torch.cos(phi + (2.0 * math.pi / 3.0))
    lam1 = 3.0 * q - lam0 - lam2

    eigs = torch.stack([lam0, lam1, lam2], dim=-1).clamp(min=1e-8)
    extents = float(scale) * torch.sqrt(eigs)
    return extents.to(torch.float32)


def build_differentiable_box_grid(
    boxes_cxcywh: torch.Tensor,
    mask_size: int = 28,
) -> torch.Tensor:
    """Exact differentiable affine sampling grid matching `spatial_v2/native_slots.py` and `QwenMicroGrounder`.

    Args:
        boxes_cxcywh: `[..., 4]` normalized `(cx, cy, w, h)` in `(0, 1)`.
        mask_size: grid resolution (default `28`).
    Returns:
        grid: `[..., mask_size, mask_size, 2]` in `[-1, 1]` for `F.grid_sample(..., align_corners=False)`.
    """
    cx = boxes_cxcywh[..., 0:1].float() * 2.0 - 1.0
    cy = boxes_cxcywh[..., 1:2].float() * 2.0 - 1.0
    bw = boxes_cxcywh[..., 2:3].float().clamp(min=1e-4)
    bh = boxes_cxcywh[..., 3:4].float().clamp(min=1e-4)

    lin = torch.linspace(-1.0, 1.0, mask_size, device=boxes_cxcywh.device, dtype=torch.float32)
    gy, gx = torch.meshgrid(lin, lin, indexing="ij")
    prefix_ndim = boxes_cxcywh.ndim - 1
    view_ones = [1] * prefix_ndim
    gx_e = gx.view(*view_ones, mask_size, mask_size)
    gy_e = gy.view(*view_ones, mask_size, mask_size)

    grid_x = cx.unsqueeze(-1) + bw.unsqueeze(-1) * gx_e
    grid_y = cy.unsqueeze(-1) + bh.unsqueeze(-1) * gy_e
    return torch.stack([grid_x, grid_y], dim=-1)


def transform_se3_points_and_cov(
    pos_3d: torch.Tensor,
    cov_3x3: torch.Tensor,
    R: torch.Tensor,
    t: torch.Tensor,
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Apply exact rigid `SE(3)` transform `(R, t)` to `pos_3d [B, ..., 3]` and `cov_3x3 [B, ..., 3, 3]`.

    - `pos' = R @ pos + t`
    - `cov' = R @ cov @ R^T`
    """
    Rf = R.float()
    tf = t.float()
    pf = pos_3d.float()
    cf = cov_3x3.float()

    extra = pf.ndim - 2  # dims between B and 3
    pos_out = torch.einsum("bij,b...j->b...i", Rf, pf) + tf.view(Rf.shape[0], *([1] * extra), 3)
    cov_out = torch.einsum("bij,b...jk,blk->b...il", Rf, cf, Rf)
    cov_out = 0.5 * (cov_out + cov_out.transpose(-1, -2))
    return pos_out, cov_out


# ---------------------------------------------------------------------------
# Configuration & Output Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class QMGSE3BridgeConfig:
    """Configuration for `QMGToSE3SlotBridge`."""

    mask_size: int = 28
    mask_power: float = 2.0            # Emphasizes eroded foreground core over boundary halo
    mask_temp: float = 1.0             # Logit temperature on 28x28 masklet probabilities
    irls_iters: int = 2                # Differentiable Cauchy IRLS steps against depth edge bleeding
    irls_scale: float = 1.4            # Cauchy scale in units of weighted depth std
    irls_asymmetric_bg: bool = True    # Tighter rejection on farther (z > z_bar) background bleed
    irls_min_mad: float = 0.08         # Depth spread floor (m)
    min_depth: float = 0.10            # Minimum valid metric depth (m)
    max_depth: float = 15.0            # Maximum valid metric depth (m)
    radial_rel_sigma: float = 0.12     # Baseline monocular radial depth std / z
    lateral_norm_sigma: float = 0.020  # Normalized 2D image-plane lateral uncertainty
    lateral_min_sigma: float = 0.06    # 6 cm lateral floor (prevents close-range FP precision hijack!)
    spatial_in_loc_weight: float = 0.10  # Fraction of spatial spread added to centroid localization cov
    cov_eps: float = 1e-4              # SPD covariance floor (m^2, 1 cm std)
    presence_tau: float = 0.50         # Calibrated empty-frame threshold (set from thresh_calib)
    gate_temp: float = 0.05            # Smooth sigmoid gate temperature around tau
    mahal_gate_sigma: float = 1.8      # Cross-view SE(3)-invariant Mahalanobis outlier scale
    mahal_temp: float = 0.5            # Consensus cluster selection softmax temperature
    consensus_alpha: float = 1.2       # Cross-view Mahalanobis support weight in Top-K selection
    mv_irls_iters: int = 2             # World-frame SE(3)-equivariant Cauchy IRLS steps on fused precision
    mv_irls_scale: float = 2.0         # Mahalanobis Cauchy scale (in sigma units) for outlier view rejection
    fusion_mode: str = "topk_mahal"    # "top1_precision" | "topk_mahal"
    slot_dim: int = 256                # Output SE(3)-invariant slot token dim (Spatial-V2 parity)
    extent_scale: float = math.sqrt(12.0)  # Uniform box std->length factor sqrt(12)


@dataclass
class PerViewLiftOutput:
    """Per-view differentiable 3D lifted beliefs for `[B, V, K]` proposals."""

    mu_cam: torch.Tensor               # [B, V, K, 3] camera-frame 3D centroids
    mu_world: torch.Tensor             # [B, V, K, 3] world-frame 3D centroids (R x + t)
    cov_loc_cam: torch.Tensor          # [B, V, K, 3, 3] camera-frame anisotropic localization SPD cov
    cov_loc_world: torch.Tensor        # [B, V, K, 3, 3] world-frame R Sigma_cam R^T localization cov
    cov_spatial_cam: torch.Tensor      # [B, V, K, 3, 3] camera-frame foreground point spread cov
    cov_spatial_world: torch.Tensor    # [B, V, K, 3, 3] world-frame R Sigma_spatial R^T
    extent_3d: torch.Tensor            # [B, V, K, 3] SE(3)-invariant principal 3D extents (ascending, m)
    z_robust: torch.Tensor             # [B, V, K] robust IRLS camera depth (m)
    z_spread: torch.Tensor             # [B, V, K] robust IRLS depth std (m)
    valid_frac: torch.Tensor           # [B, V, K] fraction of valid depth mass inside masklet
    eff_mask_weights: torch.Tensor     # [B, V, K, 28, 28] final IRLS pixel weights (sum to 1)


@dataclass
class QMGSE3BridgeOutput:
    """Unified differentiable SE(3) fused slot output for `Spatial-V2 v1.0`."""

    per_view: PerViewLiftOutput        # Full per-view lifted beliefs [B, V, K, ...]
    pos_3d: torch.Tensor               # [B, 3] fused world-frame 3D centroid (R x + t)
    cov_3x3: torch.Tensor              # [B, 3, 3] fused world-frame SPD localization cov (R Sigma R^T)
    cov_spatial_3x3: torch.Tensor      # [B, 3, 3] fused world-frame SPD spatial extent cov (R Sigma R^T)
    extent_3d: torch.Tensor            # [B, 3] SE(3)-invariant fused principal 3D extents (m)
    slot_token: torch.Tensor           # [B, slot_dim] strictly SE(3)-invariant slot embedding
    inv_scalars: torch.Tensor          # [B, 16] raw strictly SE(3)-invariant geometric summary
    view_weights: torch.Tensor         # [B, V] effective calibrated fusion weight per view
    proposal_weights: torch.Tensor     # [B, V, K] soft proposal assignment per view
    fused_presence_prob: torch.Tensor  # [B] calibrated multi-view presence confidence in [0, 1]
    n_active_views: torch.Tensor       # [B] soft (or hard) active gated view count
    single_view_pos_3d: torch.Tensor   # [B, V, 3] Top-1 single-view world centroids (for direct comparison)
    single_view_extent_3d: torch.Tensor  # [B, V, 3] Top-1 single-view extents


# ---------------------------------------------------------------------------
# Stage 1: Differentiable Masklet -> Camera/World 3D Moment & Covariance Lifter
# ---------------------------------------------------------------------------


class DifferentiableMasklet3DLifter(nn.Module):
    """Unprojects `QwenMicroGrounder` boxes + eroded `28x28` masklets through `Stage-1B-Geom`
    native metric depth + signed pinhole `K` + `SE(3)` camera extrinsics `(R_w2c, t_w2c)`.

    Zero `.detach()`, strictly `fp32` geometry, exact `SE(3)` equivariance under global world
    transforms, and signed `fx < 0` parity.
    """

    def __init__(self, cfg: QMGSE3BridgeConfig) -> None:
        super().__init__()
        self.cfg = cfg
        self.register_buffer("_eye3", torch.eye(3, dtype=torch.float32), persistent=False)
        lin = torch.linspace(-1.0, 1.0, int(cfg.mask_size), dtype=torch.float32)
        gy, gx = torch.meshgrid(lin, lin, indexing="ij")
        self.register_buffer("_gx", gx, persistent=False)
        self.register_buffer("_gy", gy, persistent=False)

    def forward(
        self,
        boxes_cxcywh: torch.Tensor,          # [B, V, K, 4]
        mask_logits_28: torch.Tensor,        # [B, V, K, M, M]
        depth_map: torch.Tensor,             # [B, V, H_d, W_d]
        K_intr: torch.Tensor,                # [B, V, 3, 3]
        R_w2c: torch.Tensor,                 # [B, V, 3, 3]  p_cam = R_w2c @ p_world + t_w2c
        t_w2c: torch.Tensor,                 # [B, V, 3]
        *,
        depth_conf: Optional[torch.Tensor] = None,   # [B, V, H_d, W_d]
        depth_sigma: Optional[torch.Tensor] = None,  # [B, V, H_d, W_d] (log-depth std from Stage-1B)
        K_ref_hw: Optional[Tuple[int, int]] = None,
        use_eroded_mask: bool = True,
        use_irls: bool = True,
    ) -> PerViewLiftOutput:
        with torch.amp.autocast(device_type=depth_map.device.type, enabled=False):
            return self._forward_fp32(
                boxes_cxcywh=boxes_cxcywh,
                mask_logits_28=mask_logits_28,
                depth_map=depth_map,
                K_intr=K_intr,
                R_w2c=R_w2c,
                t_w2c=t_w2c,
                depth_conf=depth_conf,
                depth_sigma=depth_sigma,
                K_ref_hw=K_ref_hw,
                use_eroded_mask=use_eroded_mask,
                use_irls=use_irls,
            )

    def _forward_fp32(
        self,
        boxes_cxcywh: torch.Tensor,
        mask_logits_28: torch.Tensor,
        depth_map: torch.Tensor,
        K_intr: torch.Tensor,
        R_w2c: torch.Tensor,
        t_w2c: torch.Tensor,
        *,
        depth_conf: Optional[torch.Tensor],
        depth_sigma: Optional[torch.Tensor],
        K_ref_hw: Optional[Tuple[int, int]],
        use_eroded_mask: bool,
        use_irls: bool,
    ) -> PerViewLiftOutput:
        bsz, n_views, k_top, _ = boxes_cxcywh.shape
        m = int(mask_logits_28.shape[-1])
        h_d, w_d = int(depth_map.shape[-2]), int(depth_map.shape[-1])
        ref_h, ref_w = (float(h_d), float(w_d)) if K_ref_hw is None else (float(K_ref_hw[0]), float(K_ref_hw[1]))

        boxes_f = boxes_cxcywh.float()
        mlog_f = mask_logits_28.float()
        depth_f = depth_map.float()
        Kf = K_intr.float()
        Rf = R_w2c.float()
        tf = t_w2c.float()

        # 1. Differentiable affine sampling grid `[B, V, K, M, M, 2]` in `[-1, 1]`
        if m == int(self.cfg.mask_size):
            cx_g = boxes_f[..., 0:1] * 2.0 - 1.0
            cy_g = boxes_f[..., 1:2] * 2.0 - 1.0
            bw_g = boxes_f[..., 2:3].clamp(min=1e-4)
            bh_g = boxes_f[..., 3:4].clamp(min=1e-4)
            gx_e = self._gx.view(1, 1, 1, m, m)
            gy_e = self._gy.view(1, 1, 1, m, m)
            grid = torch.stack([cx_g.unsqueeze(-1) + bw_g.unsqueeze(-1) * gx_e, cy_g.unsqueeze(-1) + bh_g.unsqueeze(-1) * gy_e], dim=-1)
        else:
            grid = build_differentiable_box_grid(boxes_f, mask_size=m)  # [B, V, K, M, M, 2]
        # Stack per-(B*V) depth/conf/sigma maps and sample all K proposals in one fused grid_sample
        bv = bsz * n_views
        channels = [depth_f.reshape(bv, 1, h_d, w_d)]
        has_conf = depth_conf is not None
        has_sigma = depth_sigma is not None
        if has_conf:
            channels.append(depth_conf.float().reshape(bv, 1, depth_conf.shape[-2], depth_conf.shape[-1]))
        if has_sigma:
            channels.append(depth_sigma.float().reshape(bv, 1, depth_sigma.shape[-2], depth_sigma.shape[-1]))

        # Handle possible spatial mismatch between depth_map and conf/sigma cleanly
        grid_bv = grid.reshape(bv, k_top * m, m, 2)
        z_samp = F.grid_sample(
            channels[0], grid_bv, mode="bilinear", padding_mode="border", align_corners=False
        ).reshape(bsz, n_views, k_top, m * m)

        ch_idx = 1
        if has_conf:
            conf_samp = F.grid_sample(
                channels[ch_idx], grid_bv, mode="bilinear", padding_mode="border", align_corners=False
            ).reshape(bsz, n_views, k_top, m * m).clamp(min=1e-3, max=100.0)
            ch_idx += 1
        else:
            conf_samp = torch.ones_like(z_samp)

        if has_sigma:
            sigma_samp = F.grid_sample(
                channels[ch_idx], grid_bv, mode="bilinear", padding_mode="border", align_corners=False
            ).reshape(bsz, n_views, k_top, m * m).clamp(min=0.02, max=2.0)
        else:
            sigma_samp = None

        # Valid metric depth gate (smoothly positive inside [min_depth, max_depth])
        finite_z = torch.isfinite(z_samp)
        z_clean = torch.where(finite_z, z_samp, torch.full_like(z_samp, self.cfg.min_depth))
        in_range = finite_z & (z_clean >= self.cfg.min_depth) & (z_clean <= self.cfg.max_depth)
        z_clamped = z_clean.clamp(min=self.cfg.min_depth, max=self.cfg.max_depth)

        # 2. Exact pinhole unprojection in camera frame (supports signed fx < 0!)
        # Under F.grid_sample(..., align_corners=False), gx in [-1, 1] maps to u_norm = (gx + 1) / 2
        u_norm = (0.5 * (grid[..., 0] + 1.0)).reshape(bsz, n_views, k_top, m * m)
        v_norm = (0.5 * (grid[..., 1] + 1.0)).reshape(bsz, n_views, k_top, m * m)

        fx_n = Kf[..., 0, 0] / max(ref_w, 1e-6)  # [B, V] (preserves sign!)
        fy_n = Kf[..., 1, 1] / max(ref_h, 1e-6)
        cx_n = Kf[..., 0, 2] / max(ref_w, 1e-6)
        cy_n = Kf[..., 1, 2] / max(ref_h, 1e-6)

        fx_safe = torch.where(fx_n.abs() < 1e-4, torch.where(fx_n < 0, -1e-4, 1e-4), fx_n)
        fy_safe = torch.where(fy_n.abs() < 1e-4, torch.where(fy_n < 0, -1e-4, 1e-4), fy_n)

        ray_x = (u_norm - cx_n[:, :, None, None]) / fx_safe[:, :, None, None]
        ray_y = (v_norm - cy_n[:, :, None, None]) / fy_safe[:, :, None, None]
        pts_cam = torch.stack([ray_x * z_clamped, ray_y * z_clamped, z_clamped], dim=-1)  # [B, V, K, M^2, 3]

        # 3. Eroded 28x28 masklet weights + depth confidence
        if use_eroded_mask:
            m_prob = torch.sigmoid(mlog_f / float(self.cfg.mask_temp)).reshape(bsz, n_views, k_top, m * m)
            m_w = m_prob.clamp(min=1e-4) ** float(self.cfg.mask_power)
        else:
            # Uniform box mask ablation (keep zero-weight graph connection if needed? No, explicit ablation)
            m_w = torch.ones_like(z_clamped)

        valid_f = in_range.float()
        w_raw = m_w * conf_samp * valid_f
        # Fallback to uniform valid weights only if eroded mask has near-zero overlap with valid depth
        raw_sum = w_raw.sum(dim=-1, keepdim=True)
        valid_frac = (valid_f * m_w).sum(dim=-1) / m_w.sum(dim=-1).clamp(min=1e-6)
        w0 = (w_raw + 1e-6 * m_w) / (raw_sum + 1e-6 * m_w.sum(dim=-1, keepdim=True)).clamp(min=1e-8)

        # 4. Differentiable Camera-Frame Cauchy IRLS (rejects depth edge bleeding cleanly!)
        w = w0
        n_irls = int(self.cfg.irls_iters) if use_irls else 0
        min_mad_sq = float(self.cfg.irls_min_mad) ** 2
        for _ in range(n_irls):
            z_bar = (w * z_clamped).sum(dim=-1, keepdim=True)
            dz = z_clamped - z_bar
            z_std = torch.sqrt((w * (dz * dz)).sum(dim=-1, keepdim=True) + min_mad_sq)
            if self.cfg.irls_asymmetric_bg:
                # Farther pixels (dz > 0) are much more likely to be background wall bleed behind a micro-object
                scale_m = torch.where(
                    dz > 0.0,
                    torch.full_like(dz, float(self.cfg.irls_scale) * 0.75),
                    torch.full_like(dz, float(self.cfg.irls_scale) * 1.25),
                )
            else:
                scale_m = float(self.cfg.irls_scale)
            r = dz / (scale_m * z_std).clamp(min=1e-4)
            cauchy = 1.0 / (1.0 + r * r)
            w_next = w0 * cauchy
            w = w_next / w_next.sum(dim=-1, keepdim=True).clamp(min=1e-8)

        # 5. Camera-frame 3D centroid & spatial covariance
        mu_cam = (w.unsqueeze(-1) * pts_cam).sum(dim=-2)  # [B, V, K, 3]
        z_robust = (w * z_clamped).sum(dim=-1)            # [B, V, K]
        dz_final = z_clamped - z_robust.unsqueeze(-1)
        z_spread = torch.sqrt((w * dz_final * dz_final).sum(dim=-1) + 1e-6)  # [B, V, K]

        diff_cam = pts_cam - mu_cam.unsqueeze(-2)  # [B, V, K, M^2, 3]
        cov_spatial_cam = torch.einsum("bvkn,bvkni,bvknj->bvkij", w, diff_cam, diff_cam)
        cov_spatial_cam = sym3_regularize(cov_spatial_cam, eps=1e-5)

        # 6. Anisotropic viewing-ray measurement covariance in camera frame (enables cross-view triangulation!)
        mu_norm = torch.sqrt((mu_cam * mu_cam).sum(dim=-1, keepdim=True) + 1e-6)
        u_ray = mu_cam / mu_norm  # [B, V, K, 3] unit ray from camera center to object
        P_rad = u_ray.unsqueeze(-1) * u_ray.unsqueeze(-2)  # [B, V, K, 3, 3]
        eye3 = self._eye3.view(1, 1, 1, 3, 3)
        P_lat = eye3 - P_rad

        # Radial depth std (m): combines baseline monocular scale uncertainty, Stage-1B sigma_depth, and depth spread
        rad_base = float(self.cfg.radial_rel_sigma) * z_robust
        if sigma_samp is not None:
            sig_log_w = (w * sigma_samp).sum(dim=-1)
            rad_head = sig_log_w * z_robust
            sigma_rad = torch.sqrt(rad_base * rad_base + 0.5 * rad_head * rad_head + 0.25 * z_spread * z_spread + 1e-4)
        else:
            sigma_rad = torch.sqrt(rad_base * rad_base + 0.25 * z_spread * z_spread + 1e-4)

        # Lateral ray-perpendicular std (m): tight pixel localization with physical floor (prevents close FP hijack!)
        f_abs = 0.5 * (fx_safe.abs() + fy_safe.abs())[:, :, None]  # [B, V, 1]
        box_diag = torch.sqrt(boxes_f[..., 2] * boxes_f[..., 3] + 1e-6)  # [B, V, K]
        lat_norm = float(self.cfg.lateral_norm_sigma) + 0.12 * box_diag
        sigma_lat = (lat_norm * z_robust / f_abs.clamp(min=0.1)).clamp(min=float(self.cfg.lateral_min_sigma), max=2.0)

        cov_ray_cam = (sigma_rad * sigma_rad)[..., None, None] * P_rad + (sigma_lat * sigma_lat)[..., None, None] * P_lat
        cov_loc_cam = sym3_regularize(
            cov_ray_cam + float(self.cfg.spatial_in_loc_weight) * cov_spatial_cam,
            eps=float(self.cfg.cov_eps),
        )

        # 7. Exact SE(3) transport to world frame in fp64 internally (zero float32 cancellation even at ||t||=100m!):
        #    p_cam = R_w2c @ p_world + t_w2c  ==>  p_world = R_w2c^T @ (p_cam - t_w2c)
        #    R_c2w = R_w2c^T,  t_c2w = -R_w2c^T @ t_w2c
        Rd = Rf.to(torch.float64)
        td = tf.to(torch.float64)
        R_c2w = Rd.transpose(-1, -2)  # [B, V, 3, 3]
        t_c2w = -torch.einsum("bvij,bvj->bvi", R_c2w, td)  # [B, V, 3]

        mu_world = (torch.einsum("bvij,bvkj->bvki", R_c2w, mu_cam.to(torch.float64)) + t_c2w[:, :, None, :]).to(
            torch.float32
        )
        cov_loc_world = torch.einsum("bvij,bvkjl,bvml->bvkim", R_c2w, cov_loc_cam.to(torch.float64), R_c2w)
        cov_loc_world = (0.5 * (cov_loc_world + cov_loc_world.transpose(-1, -2))).to(torch.float32)

        cov_spatial_world = torch.einsum("bvij,bvkjl,bvml->bvkim", R_c2w, cov_spatial_cam.to(torch.float64), R_c2w)
        cov_spatial_world = (0.5 * (cov_spatial_world + cov_spatial_world.transpose(-1, -2))).to(torch.float32)

        # 8. SE(3)-invariant physical 3D OBB extents (computed from camera-frame cov -> 0.0 world-gauge drift!)
        extent_3d = smooth_spd3_principal_extents(cov_spatial_cam, eps=1e-5, scale=self.cfg.extent_scale)

        return PerViewLiftOutput(
            mu_cam=mu_cam,
            mu_world=mu_world,
            cov_loc_cam=cov_loc_cam,
            cov_loc_world=cov_loc_world,
            cov_spatial_cam=cov_spatial_cam,
            cov_spatial_world=cov_spatial_world,
            extent_3d=extent_3d,
            z_robust=z_robust,
            z_spread=z_spread,
            valid_frac=valid_frac,
            eff_mask_weights=w.reshape(bsz, n_views, k_top, m, m),
        )


# ---------------------------------------------------------------------------
# Stage 2: Exact SE(3) Precision-Weighted Multi-View Belief Fusion
# ---------------------------------------------------------------------------


class SE3PrecisionBeliefFuser(nn.Module):
    """Calibrated empty-frame gated `SE(3)` precision-weighted Gaussian belief fuser.

    Computes exact `SE(3)`-equivariant fused belief:
      - `Lambda_fused = sum_v w_v Sigma_v^{-1}`
      - `Sigma_fused  = Lambda_fused^{-1}`
      - `mu_fused     = mu_ref + Sigma_fused @ sum_v w_v Sigma_v^{-1} (mu_v - mu_ref)` (centered!)

    Supports:
      - `fusion_mode="top1_precision"`: Fuses Top-1 proposals across calibrated gated views.
      - `fusion_mode="topk_mahal"`: Exact `SE(3)`-invariant cross-view Mahalanobis consensus over
        Top-K proposals per view + soft Mahalanobis outlier gating, then exact precision fusion.
    """

    def __init__(self, cfg: QMGSE3BridgeConfig) -> None:
        super().__init__()
        self.cfg = cfg
        self.register_buffer("_eye3", torch.eye(3, dtype=torch.float32), persistent=False)
        lin = torch.linspace(-1.0, 1.0, int(cfg.mask_size), dtype=torch.float32)
        gy, gx = torch.meshgrid(lin, lin, indexing="ij")
        self.register_buffer("_gx", gx, persistent=False)
        self.register_buffer("_gy", gy, persistent=False)

    def _compute_view_gates(
        self,
        p_present: torch.Tensor,          # [B, V] in [0, 1]
        view_mask: Optional[torch.Tensor],
        tau: float,
        hard_gate: bool,
        presence_logit: Optional[torch.Tensor] = None,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        pf = p_present.float()
        vm = torch.ones_like(pf) if view_mask is None else view_mask.float()
        # Preserve calibrated log-odds confidence margin above tau (prevents 0.999 vs 0.982 saturation!)
        tau_c = min(max(float(tau), 1e-4), 1.0 - 1e-4)
        logit_tau = math.log(tau_c / (1.0 - tau_c))
        if presence_logit is not None:
            plog = presence_logit.float()
        else:
            pf_c = pf.clamp(min=1e-5, max=1.0 - 1e-5)
            plog = torch.log(pf_c / (1.0 - pf_c))
        # Smooth positive margin weight in [1.0, ~6.0] above threshold (strictly SE(3)-invariant & differentiable)
        margin_w = 1.0 + 0.5 * F.softplus(plog - logit_tau)

        if hard_gate:
            gate = (pf >= float(tau)).float() * pf * margin_w * vm
            active_cnt = ((pf >= float(tau)).float() * vm).sum(dim=-1)
        else:
            # Smooth differentiable sigmoid gate around calibrated tau
            sig_gate = torch.sigmoid((pf - float(tau)) / max(float(self.cfg.gate_temp), 1e-3))
            gate = sig_gate * pf * margin_w * vm
            active_cnt = (sig_gate * vm).sum(dim=-1)
        return gate, active_cnt

    def forward(
        self,
        lift: PerViewLiftOutput,
        p_present: torch.Tensor,                 # [B, V] calibrated presence probability
        peak_scores: torch.Tensor,               # [B, V, K] per-proposal peak probability
        *,
        presence_logit: Optional[torch.Tensor] = None,
        view_mask: Optional[torch.Tensor] = None,  # [B, V] bool/float
        tau: Optional[float] = None,
        hard_gate: bool = False,
        fusion_mode: Optional[str] = None,
    ) -> Tuple[
        torch.Tensor,  # pos_3d [B, 3]
        torch.Tensor,  # cov_3x3 [B, 3, 3]
        torch.Tensor,  # cov_spatial_3x3 [B, 3, 3]
        torch.Tensor,  # extent_3d [B, 3]
        torch.Tensor,  # view_weights [B, V]
        torch.Tensor,  # proposal_weights [B, V, K]
        torch.Tensor,  # fused_presence_prob [B]
        torch.Tensor,  # n_active_views [B]
    ]:
        with torch.amp.autocast(device_type=p_present.device.type, enabled=False):
            return self._forward_fp32(
                lift=lift,
                p_present=p_present,
                peak_scores=peak_scores,
                presence_logit=presence_logit,
                view_mask=view_mask,
                tau=self.cfg.presence_tau if tau is None else float(tau),
                hard_gate=hard_gate,
                fusion_mode=self.cfg.fusion_mode if fusion_mode is None else fusion_mode,
            )

    def _forward_fp32(
        self,
        lift: PerViewLiftOutput,
        p_present: torch.Tensor,
        peak_scores: torch.Tensor,
        *,
        presence_logit: Optional[torch.Tensor],
        view_mask: Optional[torch.Tensor],
        tau: float,
        hard_gate: bool,
        fusion_mode: str,
    ) -> Tuple[
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
    ]:
        bsz, n_views, k_top, _ = lift.mu_world.shape
        device = lift.mu_world.device
        pf = p_present.float()
        pk = peak_scores.float().clamp(min=1e-4, max=1.0)
        vm = torch.ones((bsz, n_views), device=device, dtype=torch.float32) if view_mask is None else view_mask.float()

        view_gate, n_active = self._compute_view_gates(
            pf, vm, tau=tau, hard_gate=hard_gate, presence_logit=presence_logit
        )

        # Fallback soft weight when ALL views are gated empty (so output stays finite & differentiable!)
        plog_fb = presence_logit.float() if presence_logit is not None else torch.log(pf.clamp(1e-5, 1.0 - 1e-5) / (1.0 - pf.clamp(1e-5, 1.0 - 1e-5)))
        soft_fallback = F.softmax(plog_fb / 1.0 + (vm - 1.0) * 1e4, dim=-1) * vm  # [B, V]
        gate_sum = view_gate.sum(dim=-1, keepdim=True)  # [B, 1]
        has_active = gate_sum > 1e-6

        if fusion_mode == "top1_precision" or (n_views == 1 and k_top == 1):
            # Top-1 proposal per view
            prop_w = torch.zeros((bsz, n_views, k_top), device=device, dtype=torch.float32)
            prop_w[..., 0] = 1.0
            mu_v = lift.mu_world[:, :, 0, :]            # [B, V, 3]
            cov_v = lift.cov_loc_world[:, :, 0, :, :]   # [B, V, 3, 3]
            cov_sp_v = lift.cov_spatial_world[:, :, 0, :, :]
            # Multiply view gate by Top-1 peak confidence^2 and valid depth fraction
            raw_w = view_gate * (pk[:, :, 0] ** 2) * lift.valid_frac[:, :, 0].clamp(min=0.05)
            mahal_view_mult = torch.ones((bsz, n_views), device=device, dtype=torch.float32)
        elif fusion_mode == "topk_mahal":
            # Exact SE(3)-invariant cross-view Mahalanobis consensus across all V x K hypotheses!
            m_tot = n_views * k_top
            mu_flat = lift.mu_world.reshape(bsz, m_tot, 3)            # [B, M, 3]
            cov_flat = lift.cov_loc_world.reshape(bsz, m_tot, 3, 3)   # [B, M, 3, 3]

            # Per-hypothesis prior score: calibrated log-odds view gate * proposal peak^2 * depth validity
            eff_gate = torch.where(has_active, view_gate, soft_fallback)  # [B, V]
            # Normalize eff_gate per clip so consensus softmax temperature is scale-invariant across V!
            eff_gate_norm = eff_gate / eff_gate.sum(dim=-1, keepdim=True).clamp(min=1e-6)
            hyp_score = (
                eff_gate_norm[:, :, None]
                * (pk ** 2)
                * lift.valid_frac.clamp(min=0.05)
            ).reshape(bsz, m_tot)  # [B, M]

            # Pairwise SE(3)-invariant Mahalanobis squared distance d_M^2(i, j)
            diff = mu_flat.unsqueeze(2) - mu_flat.unsqueeze(1)  # [B, M, M, 3]
            s_sum = sym3_regularize(cov_flat.unsqueeze(2) + cov_flat.unsqueeze(1), eps=1e-4)  # [B, M, M, 3, 3]
            s_inv, _ = sym3_inv_and_logdet(s_sum, eps=1e-4)
            d_m2 = torch.einsum("bmni,bmnij,bmnj->bmn", diff, s_inv, diff).clamp(min=0.0, max=64.0)  # [B, M, M]

            sig2 = float(self.cfg.mahal_gate_sigma) ** 2
            aff = torch.exp(-0.5 * d_m2 / sig2)  # [B, M, M] strictly SE(3)-invariant in (0, 1]!

            # Mask same-view pairs so consensus only counts agreement across DISTINCT views
            view_ids = torch.arange(n_views, device=device).repeat_interleave(k_top)  # [M]
            diff_view_mask = (view_ids[:, None] != view_ids[None, :]).float().unsqueeze(0)  # [1, M, M]

            # For each hypothesis i and each OTHER view v', take smooth max agreement over k'=0..K-1
            aff_v = (aff * diff_view_mask).reshape(bsz, m_tot, n_views, k_top)
            score_v = hyp_score.reshape(bsz, 1, n_views, k_top)
            pair_w = aff_v * score_v  # [B, M, V, K]
            pair_attn = F.softmax(pair_w / 0.05, dim=-1)
            cross_view_support = (pair_attn * pair_w).sum(dim=-1).sum(dim=-1)  # [B, M]

            # Total SE(3)-invariant consensus score per hypothesis
            cons_score = hyp_score + float(self.cfg.consensus_alpha) * cross_view_support  # [B, M]

            # Sharp soft-select anchor cluster over M hypotheses (SE(3)-invariant weights!)
            anchor_w = F.softmax(cons_score / max(float(self.cfg.mahal_temp) * 0.15, 1e-3), dim=-1)  # [B, M]

            # Expected Mahalanobis affinity of every hypothesis (v, k) to the consensus cluster:
            aff_to_anchor = torch.einsum("bj,bmj->bm", anchor_w, aff).reshape(bsz, n_views, k_top)  # [B, V, K]

            # Within each view, sharply select the proposal k matching the 3D consensus cluster
            prop_logits = 2.0 * torch.log(pk.clamp(min=1e-5)) + 4.0 * torch.log(aff_to_anchor.clamp(min=1e-4))
            prop_w = F.softmax(prop_logits, dim=-1)  # [B, V, K]

            # Per-view soft mixture mean & covariance (exact SE(3)-equivariant!)
            mu_v = torch.einsum("bvk,bvki->bvi", prop_w, lift.mu_world)  # [B, V, 3]
            d_prop = lift.mu_world - mu_v.unsqueeze(2)  # [B, V, K, 3]
            outer_prop = d_prop.unsqueeze(-1) * d_prop.unsqueeze(-2)
            cov_v = torch.einsum("bvk,bvkij->bvij", prop_w, lift.cov_loc_world + outer_prop)
            cov_v = sym3_regularize(cov_v, eps=float(self.cfg.cov_eps))
            # For physical spatial extent, weight only proposal spatial cov (no cross-proposal scatter inflation)
            cov_sp_v = torch.einsum("bvk,bvkij->bvij", prop_w, lift.cov_spatial_world)
            cov_sp_v = sym3_regularize(cov_sp_v, eps=1e-5)

            # View-level Mahalanobis outlier multiplier: sharply rejects views disagreeing with consensus!
            view_aff = (prop_w * aff_to_anchor).sum(dim=-1)  # [B, V] in (0, 1]
            mahal_view_mult = (view_aff ** 2).clamp(min=1e-4)
            raw_w = view_gate * (prop_w * (pk ** 2) * lift.valid_frac.clamp(min=0.05)).sum(dim=-1) * mahal_view_mult
        else:
            raise ValueError(f"Unknown fusion_mode: {fusion_mode!r}")

        # 2. Exact Centered SE(3) Precision-Weighted Gaussian Fusion + World-Frame Cauchy IRLS!
        #    When all views are gated empty, fall back smoothly to `soft_fallback` so tensors stay finite.
        raw_sum = raw_w.sum(dim=-1, keepdim=True)  # [B, 1]
        use_active = raw_sum > 1e-6
        w_base = torch.where(use_active, raw_w, soft_fallback * 1e-3)  # [B, V]

        # Precision matrices Lambda_v = inv(cov_v) in fp64-internal closed-form
        lam_v, _ = sym3_inv_and_logdet(cov_v, eps=float(self.cfg.cov_eps))  # [B, V, 3, 3]

        mu_v_d = mu_v.to(torch.float64)
        lam_v_d = lam_v.to(torch.float64)
        w_cur = w_base

        # Run initial exact centered precision fusion + `mv_irls_iters` SE(3)-equivariant Cauchy IRLS steps
        # (neutralizes close-range false positives whose high precision Lambda_v would otherwise hijack fusion!)
        n_mv_irls = int(self.cfg.mv_irls_iters) if n_views > 1 else 0
        c_mv2 = float(self.cfg.mv_irls_scale) ** 2

        pos_fused = None
        cov_fused = None
        eye3_d = torch.eye(3, device=device, dtype=torch.float64)
        for irls_step in range(n_mv_irls + 1):
            w_cur_d = w_cur.to(torch.float64)
            w_norm_d = w_cur_d / w_cur_d.sum(dim=-1, keepdim=True).clamp(min=1e-12)
            lam_fused_d = torch.einsum("bv,bvij->bij", w_cur_d, lam_v_d)
            lam_fused_d = 0.5 * (lam_fused_d + lam_fused_d.transpose(-1, -2)) + 1e-6 * eye3_d
            cov_fused, _ = sym3_inv_and_logdet(lam_fused_d, eps=0.0)
            cov_fused = 0.5 * (cov_fused + cov_fused.transpose(-1, -2))

            cov_fused_d = cov_fused.to(torch.float64)
            mu_ref_d = torch.einsum("bv,bvi->bi", w_norm_d, mu_v_d)          # [B, 3]
            innov_d = mu_v_d - mu_ref_d.unsqueeze(1)                         # [B, V, 3]
            rhs_d = torch.einsum("bv,bvij,bvj->bi", w_cur_d, lam_v_d, innov_d)
            pos_fused_d = mu_ref_d + torch.einsum("bij,bj->bi", cov_fused_d, rhs_d)
            pos_fused = pos_fused_d.to(torch.float32)

            if irls_step < n_mv_irls:
                # Exact SE(3)-invariant Mahalanobis residual r_v^2 = (mu_v - pos)^T Lambda_v (mu_v - pos)
                res_d = mu_v_d - pos_fused_d.unsqueeze(1)  # [B, V, 3]
                r2 = torch.einsum("bvi,bvij,bvj->bv", res_d, lam_v_d, res_d).clamp(min=0.0, max=200.0).to(torch.float32)
                rob = 1.0 / (1.0 + r2 / c_mv2)
                w_cur = (w_base * rob).clamp(min=0.0) + 1e-8 * w_base

        assert pos_fused is not None and cov_fused is not None
        w_final_norm = w_cur / w_cur.sum(dim=-1, keepdim=True).clamp(min=1e-8)

        # 3. Clean Inlier-Weighted Multi-View Physical Spatial Extent Covariance (exact R Sigma R^T, zero outlier scatter!)
        cov_spatial_fused = torch.einsum("bv,bvij->bij", w_final_norm, cov_sp_v)
        cov_spatial_fused = sym3_regularize(cov_spatial_fused, eps=1e-5)
        extent_fused = smooth_spd3_principal_extents(cov_spatial_fused, eps=1e-5, scale=self.cfg.extent_scale)

        # 4. Calibrated multi-view presence confidence (strictly SE(3)-invariant!)
        pf_masked = torch.where(vm > 0.5, pf, torch.zeros_like(pf))
        if n_views == 1:
            fused_pres = pf_masked[:, 0]
        else:
            p_max_w = F.softmax(pf_masked / 0.02 + (vm - 1.0) * 1e4, dim=-1)
            fused_pres = (p_max_w * pf_masked).sum(dim=-1).clamp(0.0, 1.0)

        return (
            pos_fused,
            cov_fused,
            cov_spatial_fused,
            extent_fused,
            torch.where(use_active, w_cur, torch.zeros_like(w_cur)),
            prop_w,
            fused_pres,
            n_active,
        )


# ---------------------------------------------------------------------------
# Stage 3: Full End-to-End Differentiable `QMGToSE3SlotBridge`
# ---------------------------------------------------------------------------


class QMGToSE3SlotBridge(nn.Module):
    """End-to-end differentiable bridge wiring `QwenMicroGrounder` -> `Stage-1B-Geom` -> `BS3 SE(3)` Slot.

    Guarantees:
      - Exact `SE(3)` equivariance (`< 1e-5`):
          * `pos_3d'          = R @ pos_3d + t`
          * `cov_3x3'         = R @ cov_3x3 @ R^T`
          * `cov_spatial_3x3' = R @ cov_spatial_3x3 @ R^T`
      - Exact `SE(3)` invariance (`< 1e-5`):
          * `extent_3d'       = extent_3d`
          * `inv_scalars'     = inv_scalars`
          * `slot_token'      = slot_token` (projects coordinates into declared camera-0 reference frame!)
          * `fused_presence_prob' = fused_presence_prob`
      - Full gradient flow from an `action_loss`-only scalar backward pass into `QwenMicroGrounder`
        boxes/masklets/presence AND `Stage-1B-Geom` depth/pose/intrinsics.
    """

    INV_DIM = 16  # [pos_ref(3), cov_inv(4), sp_inv(4), extent(3), fused_pres(1), log1p_active(1)]

    def __init__(self, cfg: Optional[QMGSE3BridgeConfig] = None) -> None:
        super().__init__()
        self.cfg = cfg if cfg is not None else QMGSE3BridgeConfig()
        self.lifter = DifferentiableMasklet3DLifter(self.cfg)
        self.fuser = SE3PrecisionBeliefFuser(self.cfg)

        d = int(self.cfg.slot_dim)
        self.slot_enc = nn.Sequential(
            nn.LayerNorm(self.INV_DIM),
            nn.Linear(self.INV_DIM, d),
            nn.SiLU(),
            nn.LayerNorm(d),
            nn.Linear(d, d),
        )

    def forward(
        self,
        boxes_cxcywh: torch.Tensor,            # [B, V, K, 4]
        mask_logits_28: torch.Tensor,          # [B, V, K, 28, 28]
        presence_logit: torch.Tensor,          # [B, V]
        peak_scores: torch.Tensor,             # [B, V, K]
        depth_map: torch.Tensor,               # [B, V, H_d, W_d]
        K_intr: torch.Tensor,                  # [B, V, 3, 3]
        R_w2c: torch.Tensor,                   # [B, V, 3, 3]
        t_w2c: torch.Tensor,                   # [B, V, 3]
        *,
        depth_conf: Optional[torch.Tensor] = None,
        depth_sigma: Optional[torch.Tensor] = None,
        K_ref_hw: Optional[Tuple[int, int]] = None,
        view_mask: Optional[torch.Tensor] = None,
        tau: Optional[float] = None,
        hard_gate: bool = False,
        fusion_mode: Optional[str] = None,
        use_eroded_mask: bool = True,
        use_irls: bool = True,
    ) -> QMGSE3BridgeOutput:
        with torch.amp.autocast(device_type=depth_map.device.type, enabled=False):
            lift = self.lifter(
                boxes_cxcywh=boxes_cxcywh,
                mask_logits_28=mask_logits_28,
                depth_map=depth_map,
                K_intr=K_intr,
                R_w2c=R_w2c,
                t_w2c=t_w2c,
                depth_conf=depth_conf,
                depth_sigma=depth_sigma,
                K_ref_hw=K_ref_hw,
                use_eroded_mask=use_eroded_mask,
                use_irls=use_irls,
            )

            p_present = torch.sigmoid(presence_logit.float())
            (
                pos_3d,
                cov_3x3,
                cov_spatial_3x3,
                extent_3d,
                view_weights,
                prop_weights,
                fused_pres,
                n_active,
            ) = self.fuser(
                lift=lift,
                p_present=p_present,
                peak_scores=peak_scores,
                presence_logit=presence_logit,
                view_mask=view_mask,
                tau=tau,
                hard_gate=hard_gate,
                fusion_mode=fusion_mode,
            )

            # Express fused 3D position in declared View-0 camera reference frame -> strictly SE(3)-invariant!
            # Under world transform (R_G, t_G): R_w2c' = R_w2c R_G^T, t_w2c' = t_w2c - R_w2c' t_G,
            # pos' = R_G pos + t_G  ==>  R_w2c'[0] @ pos' + t_w2c'[0] == R_w2c[0] @ pos + t_w2c[0] IDENTICALLY!
            pos_ref0 = torch.einsum("bij,bj->bi", R_w2c[:, 0].float(), pos_3d) + t_w2c[:, 0].float()
            pos_ref0_clamped = pos_ref0.clamp(-20.0, 20.0) / 5.0

            cov_inv = cov3_se3_invariants(cov_3x3, eps=1e-5)          # [B, 4]
            sp_inv = cov3_se3_invariants(cov_spatial_3x3, eps=1e-5)   # [B, 4]
            ext_scaled = extent_3d.clamp(0.0, 10.0) / 2.0             # [B, 3]
            log_act = torch.log1p(n_active.clamp(min=0.0)).unsqueeze(-1)  # [B, 1]

            inv_scalars = torch.cat(
                [pos_ref0_clamped, cov_inv, sp_inv, ext_scaled, fused_pres.unsqueeze(-1), log_act],
                dim=-1,
            )  # [B, 16]
            slot_token = self.slot_enc(inv_scalars)  # [B, slot_dim]

            return QMGSE3BridgeOutput(
                per_view=lift,
                pos_3d=pos_3d,
                cov_3x3=cov_3x3,
                cov_spatial_3x3=cov_spatial_3x3,
                extent_3d=extent_3d,
                slot_token=slot_token,
                inv_scalars=inv_scalars,
                view_weights=view_weights,
                proposal_weights=prop_weights,
                fused_presence_prob=fused_pres,
                n_active_views=n_active,
                single_view_pos_3d=lift.mu_world[:, :, 0, :],
                single_view_extent_3d=lift.extent_3d[:, :, 0, :],
            )
