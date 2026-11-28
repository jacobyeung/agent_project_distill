"""Native distilled metric log-depth, single focal scaling, SE(3) residual, gravity & ScaleAnchor.

Implements Astra 6.2 Deployable Graph items 3–4 & Blocker A/B fixes:
  - Trainable native log-depth head predicting `z0` at predicted focal via exact orthogonal
    decomposition (`d_shape` + `mu_view` + `log_gamma_scene`) conditioned on BOTH focal axes,
    removing any need to export the second Nested metric ViT (`da3_metric`).
  - Predicts `log(|fx|/W), log(|fy|/H)` and principal point `(cx/W, cy/H)`. When calibrated `K`
    is supplied, applies `zK = z0 * (|fx|/W) / (|fx_pred|/W)` ONCE on the exact same raster
    while carrying focal signs separately into ray construction (`unproject_depth` / Plucker).
  - Composes zero-init residual `exp(delta_xi)` with `CameraDec`'s relative `SE(3)` in `fp32`,
    fits positive shared translation scale `s_cam = sum(w * z_rel * zK) / (sum(w * z_rel^2) + eps)`
    in `fp32`, rotates per-view gravity into view-0 and soft-pools to `+Z`-up, and applies a
    single continuous confidence-weighted `ScaleAnchor` residual when observable.
  - 100% live differentiable in `fp32` (ZERO `.detach()` on student depth, pose, scale, pointmap,
    or Plucker ray paths) with optional strict causal streaming mode (`streaming_causal=True`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

from .arm_c_loader import ArmCTrunkOutput
from .config import NativeDepthConfig
from .geo_heads import (
    GeoDepthOutput,
    GeoPoseOutput,
    compute_gravity_leveled_poses,
    compute_plucker_rays,
    matrix_to_rotation_6d,
    se3_exp,
    unproject_depth,
)


def build_signed_intrinsics_matrix(
    log_abs_fx_w: torch.Tensor,
    log_abs_fy_h: torch.Tensor,
    cx_norm: torch.Tensor,
    cy_norm: torch.Tensor,
    width: float,
    height: float,
    sign_x: Optional[torch.Tensor] = None,
    sign_y: Optional[torch.Tensor] = None,
) -> torch.Tensor:
    """Build pinhole K [..., 3, 3] in fp32 carrying focal signs separately from |fx|/W, |fy|/H."""
    abs_fx = torch.exp(log_abs_fx_w.float()) * float(width)
    abs_fy = torch.exp(log_abs_fy_h.float()) * float(height)
    sx = torch.ones_like(abs_fx) if sign_x is None else torch.where(sign_x.float() < 0.0, -1.0, 1.0)
    sy = torch.ones_like(abs_fy) if sign_y is None else torch.where(sign_y.float() < 0.0, -1.0, 1.0)
    fx = sx * abs_fx
    fy = sy * abs_fy
    cx = cx_norm.float() * float(width)
    cy = cy_norm.float() * float(height)
    z = torch.zeros_like(fx)
    o = torch.ones_like(fx)
    return torch.stack(
        [
            torch.stack([fx, z, cx], dim=-1),
            torch.stack([z, fy, cy], dim=-1),
            torch.stack([z, z, o], dim=-1),
        ],
        dim=-2,
    )


def apply_single_focal_scaling(
    z0: torch.Tensor,
    log_fx_w_pred: torch.Tensor,
    log_fy_h_pred: torch.Tensor,
    cx_norm_pred: torch.Tensor,
    cy_norm_pred: torch.Tensor,
    K_supplied: Optional[torch.Tensor] = None,
    K_ref_hw: Optional[Tuple[int, int]] = None,
    depth_fov_norm: bool = True,
    already_applied: bool = False,
) -> Tuple[
    torch.Tensor,
    torch.Tensor,
    torch.Tensor,
    torch.Tensor,
    torch.Tensor,
    torch.Tensor,
    torch.Tensor,
    torch.Tensor,
    bool,
]:
    """Apply `zK = z0 * (|fx|/W) / (|fx_pred|/W)` EXACTLY ONCE on the same raster.

    Carries focal signs `(sign_x, sign_y)` separately for ray construction so mirrored/MuJoCo
    cameras (`fx < 0`) keep positive depth `zK > 0` and exact signed ray geometry.
    Under anisotropic resize, `(|fx|/W)` and `(|fy|/H)` are preserved independently in `K_eff`
    without introducing a second depth multiplier.

    Returns:
        `(zK, log_abs_fx_w_eff, log_abs_fy_h_eff, cx_norm_eff, cy_norm_eff, sign_x, sign_y, focal_ratio, applied)`
    """
    if already_applied:
        raise RuntimeError("Focal scaling must be applied at most once on the raster.")

    z0_f = z0.float()
    lfx_p = log_fx_w_pred.float()
    lfy_p = log_fy_h_pred.float()
    cx_p = cx_norm_pred.float()
    cy_p = cy_norm_pred.float()

    ones_bn = torch.ones_like(lfx_p)

    if K_supplied is None:
        return z0_f, lfx_p, lfy_p, cx_p, cy_p, ones_bn, ones_bn, ones_bn, False

    Kf = K_supplied.float()
    if K_ref_hw is None:
        ref_h, ref_w = float(z0_f.shape[-2]), float(z0_f.shape[-1])
    else:
        ref_h, ref_w = float(K_ref_hw[0]), float(K_ref_hw[1])

    fx_raw = Kf[..., 0, 0]
    fy_raw = Kf[..., 1, 1]
    cx_raw = Kf[..., 0, 2]
    cy_raw = Kf[..., 1, 2]

    sign_x = torch.where(fx_raw < 0.0, -ones_bn, ones_bn)
    sign_y = torch.where(fy_raw < 0.0, -ones_bn, ones_bn)

    abs_fx_w_sup = (fx_raw.abs() / max(ref_w, 1e-6)).clamp(min=1e-3, max=20.0)
    abs_fy_h_sup = (fy_raw.abs() / max(ref_h, 1e-6)).clamp(min=1e-3, max=20.0)
    cx_norm_eff = cx_raw / max(ref_w, 1e-6)
    cy_norm_eff = cy_raw / max(ref_h, 1e-6)

    log_abs_fx_w_eff = torch.log(abs_fx_w_sup)
    log_abs_fy_h_eff = torch.log(abs_fy_h_sup)

    if not depth_fov_norm:
        return z0_f, log_abs_fx_w_eff, log_abs_fy_h_eff, cx_norm_eff, cy_norm_eff, sign_x, sign_y, ones_bn, False

    abs_fx_w_pred = torch.exp(lfx_p).clamp(min=1e-3, max=20.0)
    focal_ratio = (abs_fx_w_sup / abs_fx_w_pred).clamp(min=0.1, max=10.0)
    zK = z0_f * focal_ratio[:, :, None, None]
    return zK, log_abs_fx_w_eff, log_abs_fy_h_eff, cx_norm_eff, cy_norm_eff, sign_x, sign_y, focal_ratio, True


@dataclass
class NativeGeometryOutput:
    """Unified live fp32 geometry bundle produced by Arm C + NativeMetricDepth + NativePoseScaleGravity."""

    depth_out: GeoDepthOutput
    pose_out: GeoPoseOutput
    z0: torch.Tensor                  # [B, N, H2, W2] native metric depth at predicted focal
    zK: torch.Tensor                  # [B, N, H2, W2] single-focal-scaled depth before ScaleAnchor
    z_final: torch.Tensor             # [B, N, H2, W2] final metric depth (zK * s_anchor)
    z_rel: torch.Tensor               # [B, N, H2, W2] DualDPT relative depth
    z_rel_conf: torch.Tensor          # [B, N, H2, W2] DualDPT confidence
    s_cam: torch.Tensor               # [B] or [B, N] positive shared translation scale (fp32)
    s_anchor: torch.Tensor            # [B] or [B, N] common ScaleAnchor residual multiplier (fp32)
    scale_uncertainty: torch.Tensor   # [B] or [B, N] continuous uncertainty in [0, 1]
    focal_ratio: torch.Tensor         # [B, N] applied (|fx|/W)/(|fx_pred|/W) ratio
    focal_scaling_applied: bool
    K_eff_fine: torch.Tensor          # [B, N, 3, 3] effective signed intrinsics on (H2, W2)
    K_eff_merged: torch.Tensor        # [B, N, 3, 3] effective signed intrinsics on (Hm, Wm)
    pmap_world: torch.Tensor          # [B, N, H2, W2, 3] live fp32 P_world = R^T (z K^{-1} u - t)
    pmap_cam: torch.Tensor            # [B, N, H2, W2, 3] live fp32 camera-frame 3D points
    plucker_fine: torch.Tensor        # [B, N, H2, W2, 6] live fp32 Plucker rays on (H2, W2)
    plucker_merged: torch.Tensor      # [B, N, Hm, Wm, 6] live fp32 Plucker rays on (Hm, Wm)
    floor_prob: torch.Tensor          # [B, N, H2, W2] predicted floor support probability


class NativeMetricDepthHead(nn.Module):
    """Trainable native metric log-depth head predicting `z0` at predicted focal + 4D rigidity/flow.

    Replaces the exported `da3_metric` ViT-L/14 branch by distilling metric scale into a lightweight
    head conditioned on BOTH focal axes (`log_fx_w`, `log_fy_h`), `Arm C` patches, and `DualDPT`
    relative depth/confidence.
    """

    def __init__(self, cfg: NativeDepthConfig) -> None:
        super().__init__()
        self.cfg = cfg
        self.min_log_depth = math.log(cfg.min_depth)
        self.max_log_depth = math.log(cfg.max_depth)
        hid = cfg.d_hidden

        self.token_norm = nn.LayerNorm(cfg.d_in)
        self.token_proj = nn.Linear(cfg.d_in, hid)
        # Condition on BOTH focal axes [log(|fx|/W), log(|fy|/H)]
        self.fov_film = nn.Sequential(nn.Linear(2, hid), nn.SiLU(), nn.Linear(hid, 2 * hid))
        self.conv = nn.Sequential(
            nn.Conv2d(hid + 2, hid, kernel_size=3, padding=1),
            nn.GroupNorm(min(8, hid), hid),
            nn.SiLU(),
            nn.Conv2d(hid, hid, kernel_size=3, padding=1),
            nn.GroupNorm(min(8, hid), hid),
            nn.SiLU(),
        )
        # Predicts [delta_shape (1), log_var_depth (1), floor_logit (1)]
        self.pixel_head = nn.Conv2d(hid, 3, kernel_size=1)
        nn.init.normal_(self.pixel_head.weight, mean=0.0, std=0.01)
        with torch.no_grad():
            self.pixel_head.bias.copy_(torch.tensor([0.0, -2.5, -1.5]))

        self.view_shift_head = nn.Sequential(
            nn.Linear(hid, hid // 2),
            nn.SiLU(),
            nn.Linear(hid // 2, 1),
        )
        self.scene_scale_head = nn.Sequential(
            nn.Linear(hid, hid // 2),
            nn.SiLU(),
            nn.Linear(hid // 2, 1),
        )
        self.log_gamma_bias = nn.Parameter(torch.zeros(1))

        # Native 4D rigidity & ego-decoupled world displacement head at offsets {-1, +1, +4, +16}
        self.rigidity_head = nn.Conv2d(hid, 1, kernel_size=3, padding=1)
        self.flow_head = nn.Conv2d(hid, len(cfg.flow_horizons) * 4, kernel_size=3, padding=1)

    def no_weight_decay_parameters(self) -> list[nn.Parameter]:
        return [self.log_gamma_bias, *self.scene_scale_head.parameters()]

    def forward(
        self,
        patch_tokens: torch.Tensor,
        z_rel: torch.Tensor,
        z_rel_conf: torch.Tensor,
        log_fx_w_pred: torch.Tensor,
        log_fy_h_pred: torch.Tensor,
        grid_hw: Tuple[int, int],
        view_mask: Optional[torch.Tensor] = None,
        streaming_causal: bool = False,
    ) -> Tuple[GeoDepthOutput, torch.Tensor]:
        bsz, n_views, _, _ = patch_tokens.shape
        h2, w2 = grid_hw
        n_horiz = len(self.cfg.flow_horizons)

        # Orthogonal decomposition of DualDPT relative log-depth as a live differentiable prior
        log_z_rel = torch.log(z_rel.float().clamp(min=1e-4, max=1e4))
        rel_view_mean = log_z_rel.mean(dim=(-2, -1))  # [B, N]
        d_shape_rel = log_z_rel - rel_view_mean[:, :, None, None]

        if view_mask is not None:
            vm = view_mask.float()
        else:
            vm = torch.ones((bsz, n_views), device=patch_tokens.device, dtype=torch.float32)

        if streaming_causal and n_views > 1:
            # Causal prefix mean over valid views <= t so future frames never affect past depth
            cum_vm = torch.cumsum(vm, dim=1).clamp_min(1.0)
            rel_prefix_mean = torch.cumsum(rel_view_mean * vm, dim=1) / cum_vm
            mu_view_rel = (rel_view_mean - rel_prefix_mean) * vm
        elif n_views > 1:
            rel_clip_mean = (rel_view_mean * vm).sum(dim=1, keepdim=True) / vm.sum(dim=1, keepdim=True).clamp_min(1.0)
            mu_view_rel = (rel_view_mean - rel_clip_mean) * vm
        else:
            mu_view_rel = torch.zeros_like(rel_view_mean)

        # Feature trunk conditioned on both focal axes + DualDPT shape & confidence
        x = self.token_proj(self.token_norm(patch_tokens.float()))  # [B, N, P, hid]
        x_2d = x.transpose(2, 3).reshape(bsz * n_views, -1, h2, w2)

        fov_in = torch.stack([log_fx_w_pred.float(), log_fy_h_pred.float()], dim=-1).reshape(bsz * n_views, 2)
        gamma, beta = self.fov_film(fov_in).chunk(2, dim=-1)
        x_2d = x_2d * (1.0 + gamma[:, :, None, None]) + beta[:, :, None, None]

        prior_2d = torch.stack(
            [
                d_shape_rel.reshape(bsz * n_views, h2, w2),
                torch.log(z_rel_conf.float().clamp(min=1e-3)).reshape(bsz * n_views, h2, w2),
            ],
            dim=1,
        )
        feat_2d = self.conv(torch.cat([x_2d, prior_2d], dim=1))  # [B*N, hid, H2, W2]
        pix = self.pixel_head(feat_2d)

        delta_shape_raw = pix[:, 0].reshape(bsz, n_views, h2, w2)
        delta_shape = delta_shape_raw - delta_shape_raw.mean(dim=(-2, -1), keepdim=True)
        d_shape = d_shape_rel + delta_shape

        log_var_depth = pix[:, 1].reshape(bsz, n_views, h2, w2).clamp(self.cfg.min_log_var, self.cfg.max_log_var)
        sigma_depth = torch.exp(0.5 * log_var_depth)
        floor_prob = torch.sigmoid(pix[:, 2].reshape(bsz, n_views, h2, w2))

        pooled_view = feat_2d.mean(dim=(-2, -1)).reshape(bsz, n_views, -1)  # [B, N, hid]
        delta_mu_raw = self.view_shift_head(pooled_view).squeeze(-1)  # [B, N]

        if streaming_causal and n_views > 1:
            cum_vm = torch.cumsum(vm, dim=1).clamp_min(1.0)
            delta_mu = (delta_mu_raw - torch.cumsum(delta_mu_raw * vm, dim=1) / cum_vm) * vm
            mu_view = mu_view_rel + delta_mu
            per_view_scale = self.scene_scale_head(pooled_view).squeeze(-1) + self.log_gamma_bias.float()
            log_gamma_per_view = torch.cumsum(per_view_scale * vm, dim=1) / cum_vm  # [B, N]
            log_gamma_scene = log_gamma_per_view[:, -1]
            log_depth = (
                d_shape + mu_view[:, :, None, None] + log_gamma_per_view[:, :, None, None]
            ).clamp(self.min_log_depth, self.max_log_depth)
        else:
            if n_views > 1:
                dm_mean = (delta_mu_raw * vm).sum(dim=1, keepdim=True) / vm.sum(dim=1, keepdim=True).clamp_min(1.0)
                delta_mu = (delta_mu_raw - dm_mean) * vm
            else:
                delta_mu = torch.zeros_like(delta_mu_raw)
            mu_view = mu_view_rel + delta_mu
            scene_pool = (pooled_view * vm.unsqueeze(-1)).sum(dim=1) / vm.sum(dim=1, keepdim=True).clamp_min(1.0)
            log_gamma_scene = self.scene_scale_head(scene_pool).squeeze(-1) + self.log_gamma_bias.float()
            log_depth = (
                d_shape + mu_view[:, :, None, None] + log_gamma_scene[:, None, None, None]
            ).clamp(self.min_log_depth, self.max_log_depth)

        depth = torch.exp(log_depth)

        if self.cfg.use_4d_flow:
            rigidity_logits = self.rigidity_head(feat_2d).reshape(bsz, n_views, h2, w2)
            p_stat = torch.sigmoid(rigidity_logits)
            flow_raw = (
                self.flow_head(feat_2d)
                .reshape(bsz, n_views, n_horiz, 4, h2, w2)
                .permute(0, 1, 4, 5, 2, 3)
            )
            delta_p_obj = flow_raw[..., :3]
            log_var_flow = flow_raw[..., 3:4].clamp(self.cfg.min_log_var, self.cfg.max_log_var)
        else:
            rigidity_logits = torch.full((bsz, n_views, h2, w2), 6.0, device=depth.device, dtype=torch.float32)
            p_stat = torch.sigmoid(rigidity_logits)
            delta_p_obj = torch.zeros((bsz, n_views, h2, w2, n_horiz, 3), device=depth.device, dtype=torch.float32)
            log_var_flow = torch.zeros((bsz, n_views, h2, w2, n_horiz, 1), device=depth.device, dtype=torch.float32)

        depth_out = GeoDepthOutput(
            log_depth=log_depth,
            depth=depth,
            d_shape=d_shape,
            mu_view=mu_view,
            log_gamma_scene=log_gamma_scene,
            log_var_depth=log_var_depth,
            sigma_depth=sigma_depth,
            rigidity_logits=rigidity_logits,
            p_stat=p_stat,
            delta_p_obj=delta_p_obj,
            log_var_flow=log_var_flow,
        )
        return depth_out, floor_prob


class NativePoseScaleGravityHead(nn.Module):
    """Live fp32 pose residual `exp(delta_xi)`, `s_cam` LS scale, view-0 gravity, & continuous ScaleAnchor."""

    def __init__(self, cfg: NativeDepthConfig) -> None:
        super().__init__()
        self.cfg = cfg
        d_in = cfg.d_in
        d_hid = cfg.d_hidden

        self.norm_cam = nn.LayerNorm(d_in)
        self.norm_patch = nn.LayerNorm(d_in)
        self.trunk = nn.Sequential(
            nn.Linear(d_in * 2, d_hid),
            nn.SiLU(),
            nn.LayerNorm(d_hid),
            nn.Linear(d_hid, d_hid),
            nn.SiLU(),
        )

        # Zero-init SE(3) residual exp(delta_xi) & FoV/principal-point residual so Step 0 == CameraDec
        self.delta_xi_head = nn.Linear(d_hid, 6)  # [dw(3), dv(3)]
        self.delta_intrinsics_head = nn.Linear(d_hid, 4)  # [dlog_fx, dlog_fy, dcx, dcy]
        self.cov_head = nn.Linear(d_hid, 6)
        nn.init.zeros_(self.delta_xi_head.weight)
        nn.init.zeros_(self.delta_xi_head.bias)
        nn.init.zeros_(self.delta_intrinsics_head.weight)
        nn.init.zeros_(self.delta_intrinsics_head.bias)
        nn.init.zeros_(self.cov_head.weight)
        nn.init.zeros_(self.cov_head.bias)

        # Per-view gravity rotated into view-0 and soft-pooled to +Z-up
        self.spatial_grav_proj = nn.Linear(d_in * 2, d_hid)
        self.grav_mlp = nn.Sequential(
            nn.Linear(d_hid * 2, d_hid),
            nn.SiLU(),
            nn.LayerNorm(d_hid),
            nn.Linear(d_hid, 4),  # [gx, gy, gz, view_conf_logit]
        )
        nn.init.normal_(self.grav_mlp[-1].weight, mean=0.0, std=0.01)
        with torch.no_grad():
            # Upright OpenCV camera prior (+Z_world = -Y_cam)
            self.grav_mlp[-1].bias.copy_(torch.tensor([0.0, -1.0, 0.0, 0.0]))

        # Continuous confidence-weighted ScaleAnchor gate (takes [baseline_evidence, floor_support, residual])
        self.anchor_conf_mlp = nn.Sequential(
            nn.Linear(4, 32),
            nn.SiLU(),
            nn.Linear(32, 1),
        )
        nn.init.normal_(self.anchor_conf_mlp[-1].weight, mean=0.0, std=0.05)
        nn.init.zeros_(self.anchor_conf_mlp[-1].bias)

    def no_weight_decay_parameters(self) -> list[nn.Parameter]:
        return []

    @staticmethod
    def _fit_positive_s_cam(
        z_rel: torch.Tensor,
        zK: torch.Tensor,
        w_conf: torch.Tensor,
        view_mask: Optional[torch.Tensor] = None,
        streaming_causal: bool = False,
        eps: float = 1e-6,
    ) -> torch.Tensor:
        """Fit positive shared translation scale `s_cam = sum(w z_rel zK) / (sum(w z_rel^2) + eps)` in fp32."""
        zr = z_rel.float().clamp(min=1e-4)
        zk = zK.float().clamp(min=1e-4)
        w = w_conf.float().clamp(min=1e-4)
        if view_mask is not None:
            w = w * view_mask.float()[:, :, None, None]

        num_v = (w * zr * zk).sum(dim=(-2, -1))  # [B, N]
        den_v = (w * zr * zr).sum(dim=(-2, -1))  # [B, N]

        if streaming_causal and zr.shape[1] > 1:
            num_c = torch.cumsum(num_v, dim=1)
            den_c = torch.cumsum(den_v, dim=1) + eps
            return (num_c / den_c).clamp(min=1e-3, max=1e3)  # [B, N]

        num = num_v.sum(dim=1)  # [B]
        den = den_v.sum(dim=1) + eps  # [B]
        return (num / den).clamp(min=1e-3, max=1e3)  # [B]

    def _compute_scale_anchor(
        self,
        zK: torch.Tensor,
        rot_canon: torch.Tensor,
        trans_canon: torch.Tensor,
        K_eff_fine: torch.Tensor,
        floor_prob: torch.Tensor,
        view_mask: torch.Tensor,
        fk_baseline_m: Optional[torch.Tensor] = None,
        cam_height_m: Optional[torch.Tensor] = None,
        streaming_causal: bool = False,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """Single continuous confidence-weighted ScaleAnchor residual when observable.

        Absent evidence -> exact identity (`s_anchor = 1.0`) with high uncertainty (`1.0`).
        """
        bsz, n_views, h2, w2 = zK.shape
        device = zK.device

        if (not self.cfg.use_scale_anchor) or (fk_baseline_m is None and cam_height_m is None):
            shape = (bsz, n_views) if (streaming_causal and n_views > 1) else (bsz,)
            return (
                torch.ones(shape, device=device, dtype=torch.float32),
                torch.ones(shape, device=device, dtype=torch.float32),
            )

        # Camera centers in canonical +Z-up world frame: C_i = -R_i^T t_i
        cam_centers = -torch.einsum("bnji,bnj->bni", rot_canon.float(), trans_canon.float())  # [B, N, 3]
        if n_views > 1:
            pred_baseline = (cam_centers[:, -1] - cam_centers[:, 0]).norm(dim=-1).clamp(min=1e-4)  # [B]
        else:
            pred_baseline = torch.zeros((bsz,), device=device, dtype=torch.float32)

        # Predicted camera height above weighted floor points in +Z-up canonical frame
        p_world_tmp = unproject_depth(zK, K_eff_fine, rot_canon, trans_canon)  # [B, N, H2, W2, 3]
        w_floor = floor_prob.float() * view_mask.float()[:, :, None, None]
        floor_support = w_floor.mean(dim=(1, 2, 3))  # [B] in [0, 1]
        floor_z = (p_world_tmp[..., 2] * w_floor).sum(dim=(1, 2, 3)) / w_floor.sum(dim=(1, 2, 3)).clamp_min(1e-4)
        cam_z_mean = (cam_centers[..., 2] * view_mask.float()).sum(dim=1) / view_mask.float().sum(dim=1).clamp_min(1.0)
        pred_cam_height = (cam_z_mean - floor_z).clamp(min=0.05)  # [B]

        log_s_num = torch.zeros((bsz,), device=device, dtype=torch.float32)
        w_den = torch.zeros((bsz,), device=device, dtype=torch.float32)

        has_fk = torch.zeros((bsz,), device=device, dtype=torch.float32)
        fk_ratio_log = torch.zeros((bsz,), device=device, dtype=torch.float32)
        if fk_baseline_m is not None and n_views > 1:
            fk_b = fk_baseline_m.float().view(bsz)
            valid_fk = (fk_b > 0.02) & torch.isfinite(fk_b)
            has_fk = valid_fk.float()
            fk_ratio_log = torch.where(
                valid_fk,
                torch.log((fk_b.clamp(min=1e-3) / pred_baseline).clamp(min=0.1, max=10.0)),
                torch.zeros_like(fk_b),
            )
            log_s_num = log_s_num + has_fk * fk_ratio_log
            w_den = w_den + has_fk

        has_ch = torch.zeros((bsz,), device=device, dtype=torch.float32)
        ch_ratio_log = torch.zeros((bsz,), device=device, dtype=torch.float32)
        if cam_height_m is not None:
            ch_b = cam_height_m.float().view(bsz)
            valid_ch = (ch_b > 0.05) & torch.isfinite(ch_b)
            has_ch = valid_ch.float() * floor_support
            ch_ratio_log = torch.where(
                valid_ch,
                torch.log((ch_b.clamp(min=0.05) / pred_cam_height).clamp(min=0.1, max=10.0)),
                torch.zeros_like(ch_b),
            )
            log_s_num = log_s_num + has_ch * ch_ratio_log
            w_den = w_den + has_ch

        has_any = (w_den > 1e-6).float()
        raw_log_s = torch.where(w_den > 1e-6, log_s_num / w_den.clamp_min(1e-6), torch.zeros_like(w_den))
        residual_abs = raw_log_s.abs()

        conf_in = torch.stack([has_fk, floor_support, residual_abs, w_den], dim=-1)
        w_conf = torch.sigmoid(self.anchor_conf_mlp(conf_in).squeeze(-1)) * has_any

        log_s_anchor = (w_conf * raw_log_s).clamp(min=-1.5, max=1.5)
        s_anchor = torch.exp(log_s_anchor)
        scale_uncertainty = (1.0 - w_conf).clamp(min=0.0, max=1.0)

        if streaming_causal and n_views > 1:
            return s_anchor[:, None].expand(bsz, n_views), scale_uncertainty[:, None].expand(bsz, n_views)
        return s_anchor, scale_uncertainty

    def forward(
        self,
        trunk_out: ArmCTrunkOutput,
        depth_head: NativeMetricDepthHead,
        K_supplied: Optional[torch.Tensor] = None,
        K_ref_hw: Optional[Tuple[int, int]] = None,
        fk_baseline_m: Optional[torch.Tensor] = None,
        cam_height_m: Optional[torch.Tensor] = None,
        view_mask: Optional[torch.Tensor] = None,
        streaming_causal: bool = False,
    ) -> NativeGeometryOutput:
        patch_tokens = trunk_out.patch_tokens.float()
        cam_tokens = trunk_out.cam_tokens.float()
        bsz, n_views, _, d_in = patch_tokens.shape
        h2, w2 = trunk_out.grid_hw
        hm, wm = h2 // 2, w2 // 2
        device = patch_tokens.device

        vm = torch.ones((bsz, n_views), dtype=torch.bool, device=device) if view_mask is None else view_mask.bool()
        vm_f = vm.float()

        # 1. Pose & intrinsics residual head
        cam_h = self.norm_cam(cam_tokens)
        patch_f = self.norm_patch(patch_tokens)
        h = self.trunk(torch.cat([cam_h, patch_f.mean(dim=2)], dim=-1))  # [B, N, d_hid]

        raw_xi = self.delta_xi_head(h)  # [B, N, 6]
        delta_w = self.cfg.max_rot_step_rad * torch.tanh(raw_xi[..., :3])
        delta_v = self.cfg.max_trans_step_m * torch.tanh(raw_xi[..., 3:6])
        delta_r, delta_t = se3_exp(torch.cat([delta_w, delta_v], dim=-1))

        # Compose zero-init residual exp(delta_xi) with CameraDec's relative SE(3) in fp32
        rot_cam = delta_r @ trunk_out.r_base.float()  # [B, N, 3, 3]
        t_rel = (delta_r @ trunk_out.t_base.float().unsqueeze(-1)).squeeze(-1) + delta_t  # [B, N, 3]
        pose_cov_log_diag = self.cov_head(h).clamp(self.cfg.min_log_var, self.cfg.max_log_var)

        raw_intr = self.delta_intrinsics_head(h)
        log_fx_w_pred = (trunk_out.log_fx_w_base.float() + self.cfg.max_fov_step * torch.tanh(raw_intr[..., 0])).clamp(-2.0, 2.0)
        log_fy_h_pred = (trunk_out.log_fy_h_base.float() + self.cfg.max_fov_step * torch.tanh(raw_intr[..., 1])).clamp(-2.0, 2.0)
        cx_norm_pred = (trunk_out.cx_norm_base.float() + 0.1 * torch.tanh(raw_intr[..., 2])).clamp(0.1, 0.9)
        cy_norm_pred = (trunk_out.cy_norm_base.float() + 0.1 * torch.tanh(raw_intr[..., 3])).clamp(0.1, 0.9)

        # 2. Native distilled metric log-depth head predicting z0 at predicted focal
        depth_out_z0, floor_prob = depth_head(
            patch_tokens=patch_tokens,
            z_rel=trunk_out.z_rel,
            z_rel_conf=trunk_out.z_rel_conf,
            log_fx_w_pred=log_fx_w_pred,
            log_fy_h_pred=log_fy_h_pred,
            grid_hw=(h2, w2),
            view_mask=vm,
            streaming_causal=streaming_causal,
        )
        z0 = depth_out_z0.depth.float()

        # 3. Single focal scaling on exact same raster; carry focal signs separately into ray construction
        (
            zK,
            log_abs_fx_w_eff,
            log_abs_fy_h_eff,
            cx_norm_eff,
            cy_norm_eff,
            sign_x,
            sign_y,
            focal_ratio,
            focal_applied,
        ) = apply_single_focal_scaling(
            z0=z0,
            log_fx_w_pred=log_fx_w_pred,
            log_fy_h_pred=log_fy_h_pred,
            cx_norm_pred=cx_norm_pred,
            cy_norm_pred=cy_norm_pred,
            K_supplied=K_supplied,
            K_ref_hw=K_ref_hw,
            depth_fov_norm=self.cfg.depth_fov_norm,
            already_applied=False,
        )

        # 4. Positive shared translation scale s_cam = sum(w z_rel zK) / (sum(w z_rel^2) + eps) in fp32
        w_ls = trunk_out.z_rel_conf.float() * torch.exp(-0.5 * depth_out_z0.log_var_depth.float()).clamp(0.05, 20.0)
        s_cam = self._fit_positive_s_cam(
            z_rel=trunk_out.z_rel,
            zK=zK,
            w_conf=w_ls,
            view_mask=vm,
            streaming_causal=streaming_causal,
        )
        if s_cam.ndim == 2:
            t_metric = t_rel * s_cam.unsqueeze(-1)
        else:
            t_metric = t_rel * s_cam[:, None, None]

        # 5. Predict normalized per-view gravity, rotate into view-0, soft-pool & level to +Z-up (LIVE, no detach!)
        patch_grid = patch_f.reshape(bsz, n_views, h2, w2, d_in)
        top_half = patch_grid[:, :, : max(1, h2 // 2), :, :].mean(dim=(2, 3))
        bot_half = patch_grid[:, :, h2 // 2 :, :, :].mean(dim=(2, 3))
        v_feat = self.spatial_grav_proj(torch.cat([top_half, bot_half], dim=-1))
        grav_raw = self.grav_mlp(torch.cat([h, v_feat], dim=-1))  # [B, N, 4]

        g_local = F.normalize(grav_raw[..., :3].float(), dim=-1, eps=1e-6)  # [B, N, 3] in camera_i frame
        grav_logits = grav_raw[..., 3].float().masked_fill(~vm, -1e4)

        # Rotate each view's gravity into view-0 camera frame via R_0 R_j^T g_j (100% live differentiable!)
        r_0_from_j = torch.einsum("bij,bnkj->bnik", rot_cam[:, 0], rot_cam)  # R_0 @ R_j^T [B, N, 3, 3]
        g_in_cam0 = torch.einsum("bnij,bnj->bni", r_0_from_j, g_local)  # [B, N, 3]

        if streaming_causal and n_views > 1:
            # Causal soft-pool for each view t using only views 0..t, keeping view-0 anchor causal
            g_cam0 = g_in_cam0[:, 0]  # View 0 at t=0 has only itself
            # Use prefix sums cleanly without peeking at future maxes: clamp logits to [-10, 10]
            exp_w_causal = torch.exp(grav_logits.clamp(-10.0, 10.0)) * vm_f
            g_cam0_prefix = torch.cumsum(exp_w_causal.unsqueeze(-1) * g_in_cam0, dim=1)
            g_cam0_prefix = F.normalize(g_cam0_prefix, dim=-1, eps=1e-6)  # [B, N, 3]
            r_j_from_0 = r_0_from_j.transpose(-1, -2)  # R_j @ R_0^T
            gravity = F.normalize(torch.einsum("bnij,bnj->bni", r_j_from_0, g_cam0_prefix), dim=-1, eps=1e-6)
        else:
            w_grav = F.softmax(grav_logits, dim=1)  # [B, N]
            g_cam0 = F.normalize((w_grav.unsqueeze(-1) * g_in_cam0).sum(dim=1), dim=-1, eps=1e-6)  # [B, 3]
            r_j_from_0 = r_0_from_j.transpose(-1, -2)
            gravity = F.normalize(torch.einsum("bnij,bj->bni", r_j_from_0, g_cam0), dim=-1, eps=1e-6)

        # Level poses into canonical +Z-up frame anchored at View 0 (100% live differentiable!)
        rot_canon, trans_canon = compute_gravity_leveled_poses(rot_cam, t_metric, g_cam0)

        # Build effective signed intrinsics on fine (H2, W2) and merged (Hm, Wm) grids
        K_eff_fine = build_signed_intrinsics_matrix(
            log_abs_fx_w_eff, log_abs_fy_h_eff, cx_norm_eff, cy_norm_eff, width=float(w2), height=float(h2),
            sign_x=sign_x, sign_y=sign_y,
        )
        K_eff_merged = build_signed_intrinsics_matrix(
            log_abs_fx_w_eff, log_abs_fy_h_eff, cx_norm_eff, cy_norm_eff, width=float(wm), height=float(hm),
            sign_x=sign_x, sign_y=sign_y,
        )

        # 6. Single continuous confidence-weighted ScaleAnchor applied to BOTH zK and camera centers
        s_anchor, scale_uncertainty = self._compute_scale_anchor(
            zK=zK,
            rot_canon=rot_canon,
            trans_canon=trans_canon,
            K_eff_fine=K_eff_fine,
            floor_prob=floor_prob,
            view_mask=vm,
            fk_baseline_m=fk_baseline_m,
            cam_height_m=cam_height_m,
            streaming_causal=streaming_causal,
        )
        if s_anchor.ndim == 2:
            z_final = (zK * s_anchor[:, :, None, None]).clamp(min=self.cfg.min_depth, max=self.cfg.max_depth)
            trans_final = trans_canon * s_anchor.unsqueeze(-1)
        else:
            z_final = (zK * s_anchor[:, None, None, None]).clamp(min=self.cfg.min_depth, max=self.cfg.max_depth)
            trans_final = trans_canon * s_anchor[:, None, None]

        # 7. Live fp32 world & camera pointmaps and Plucker raymaps (ZERO .detach()!)
        pmap_world = unproject_depth(z_final, K_eff_fine, rot_canon, trans_final)
        eye_r = torch.eye(3, device=device, dtype=torch.float32).view(1, 1, 3, 3).expand(bsz, n_views, 3, 3)
        zero_t = torch.zeros((bsz, n_views, 3), device=device, dtype=torch.float32)
        pmap_cam = unproject_depth(z_final, K_eff_fine, eye_r, zero_t)

        plucker_fine = compute_plucker_rays(K_eff_fine, rot_canon, trans_final, h2, w2)
        plucker_merged = compute_plucker_rays(K_eff_merged, rot_canon, trans_final, hm, wm)

        # Update depth_out to reflect final scaled depth (preserving orthogonal decomposition)
        log_z_final = torch.log(z_final.clamp(min=self.cfg.min_depth, max=self.cfg.max_depth))
        depth_out_final = GeoDepthOutput(
            log_depth=log_z_final,
            depth=z_final,
            d_shape=depth_out_z0.d_shape,
            mu_view=depth_out_z0.mu_view,
            log_gamma_scene=depth_out_z0.log_gamma_scene
            + (torch.log(s_anchor[:, -1]) if s_anchor.ndim == 2 else torch.log(s_anchor)),
            log_var_depth=depth_out_z0.log_var_depth,
            sigma_depth=depth_out_z0.sigma_depth,
            rigidity_logits=depth_out_z0.rigidity_logits,
            p_stat=depth_out_z0.p_stat,
            delta_p_obj=depth_out_z0.delta_p_obj,
            log_var_flow=depth_out_z0.log_var_flow,
        )

        pose_out = GeoPoseOutput(
            rot_6d=matrix_to_rotation_6d(rot_cam),
            rot=rot_cam,
            trans=t_metric,
            gravity=gravity,
            log_fx_w=log_fx_w_pred,
            log_fy_h=log_fy_h_pred,
            pose_cov_log_diag=pose_cov_log_diag,
            plucker_pred=plucker_merged,
            rot_canon=rot_canon,
            trans_canon=trans_final,
        )

        return NativeGeometryOutput(
            depth_out=depth_out_final,
            pose_out=pose_out,
            z0=z0,
            zK=zK,
            z_final=z_final,
            z_rel=trunk_out.z_rel.float(),
            z_rel_conf=trunk_out.z_rel_conf.float(),
            s_cam=s_cam,
            s_anchor=s_anchor,
            scale_uncertainty=scale_uncertainty,
            focal_ratio=focal_ratio,
            focal_scaling_applied=focal_applied,
            K_eff_fine=K_eff_fine,
            K_eff_merged=K_eff_merged,
            pmap_world=pmap_world,
            pmap_cam=pmap_cam,
            plucker_fine=plucker_fine,
            plucker_merged=plucker_merged,
            floor_prob=floor_prob,
        )
