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
    z_hi: Optional[torch.Tensor] = None       # [B, N, H_full, W_full] DualDPT-guided native metric depth (280x280, da3_metric_exported=False)
    z_hi_conf: Optional[torch.Tensor] = None  # [B, N, H_full, W_full] DualDPT full-res depth confidence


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

    def _snapshot_fp32(self) -> dict[str, torch.Tensor]:
        return {
            k: v.detach().float().clone()
            for k, v in self.state_dict().items()
            if torch.is_floating_point(v)
        }

    def _restore_fp32(self, snap: dict[str, torch.Tensor]) -> None:
        super().float()
        cur = dict(self.named_parameters())
        cur.update(dict(self.named_buffers()))
        with torch.no_grad():
            for k, saved in snap.items():
                if k in cur and torch.is_floating_point(cur[k]):
                    cur[k].data.copy_(saved.to(device=cur[k].device, dtype=torch.float32))

    def to(self, *args, **kwargs) -> "NativeMetricDepthHead":
        snap = self._snapshot_fp32()
        res = super().to(*args, **kwargs)
        self._restore_fp32(snap)
        return res

    def bfloat16(self) -> "NativeMetricDepthHead":
        snap = self._snapshot_fp32()
        res = super().bfloat16()
        self._restore_fp32(snap)
        return res

    def half(self) -> "NativeMetricDepthHead":
        snap = self._snapshot_fp32()
        res = super().half()
        self._restore_fp32(snap)
        return res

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
        device_type = patch_tokens.device.type
        with torch.amp.autocast(device_type=device_type, enabled=False):
            return self._forward_fp32(
                patch_tokens=patch_tokens,
                z_rel=z_rel,
                z_rel_conf=z_rel_conf,
                log_fx_w_pred=log_fx_w_pred,
                log_fy_h_pred=log_fy_h_pred,
                grid_hw=grid_hw,
                view_mask=view_mask,
                streaming_causal=streaming_causal,
            )

    def _forward_fp32(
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
            mu_view_raw = mu_view_rel + delta_mu
            per_view_scale = self.scene_scale_head(pooled_view).squeeze(-1) + self.log_gamma_bias.float()
            log_gamma_per_view = torch.cumsum(per_view_scale * vm, dim=1) / cum_vm  # [B, N]
            # Anchor log_gamma_scene at first valid view (strictly causal!) and fold causal prefix shift into mu_view
            # so d_shape + mu_view + log_gamma_scene == log_depth identically for every view t <= N-1.
            ref_idx = vm.argmax(dim=1)  # [B] first valid view (0 when view 0 is valid)
            log_gamma_scene = log_gamma_per_view[torch.arange(bsz, device=vm.device), ref_idx]
            mu_view = mu_view_raw + (log_gamma_per_view - log_gamma_scene[:, None])
            log_depth = (
                d_shape + mu_view[:, :, None, None] + log_gamma_scene[:, None, None, None]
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

    def _snapshot_fp32(self) -> dict[str, torch.Tensor]:
        return {
            k: v.detach().float().clone()
            for k, v in self.state_dict().items()
            if torch.is_floating_point(v)
        }

    def _restore_fp32(self, snap: dict[str, torch.Tensor]) -> None:
        super().float()
        cur = dict(self.named_parameters())
        cur.update(dict(self.named_buffers()))
        with torch.no_grad():
            for k, saved in snap.items():
                if k in cur and torch.is_floating_point(cur[k]):
                    cur[k].data.copy_(saved.to(device=cur[k].device, dtype=torch.float32))

    def to(self, *args, **kwargs) -> "NativePoseScaleGravityHead":
        snap = self._snapshot_fp32()
        res = super().to(*args, **kwargs)
        self._restore_fp32(snap)
        return res

    def bfloat16(self) -> "NativePoseScaleGravityHead":
        snap = self._snapshot_fp32()
        res = super().bfloat16()
        self._restore_fp32(snap)
        return res

    def half(self) -> "NativePoseScaleGravityHead":
        snap = self._snapshot_fp32()
        res = super().half()
        self._restore_fp32(snap)
        return res

    @staticmethod
    def _build_canon_from_ref_rotation(g_ref: torch.Tensor) -> torch.Tensor:
        """Build R_canon_from_ref [B, 3, 3] mapping camera-ref vectors to canonical +Z-up frame."""
        gf = g_ref.float()
        g_norm = torch.sqrt((gf * gf).sum(dim=-1, keepdim=True) + 1e-16)
        fallback = torch.tensor([0.0, -1.0, 0.0], device=gf.device, dtype=torch.float32).expand_as(gf)
        fwd = torch.tensor([0.0, 0.0, 1.0], device=gf.device, dtype=torch.float32).expand_as(gf)
        alt = torch.tensor([1.0, 0.0, 0.0], device=gf.device, dtype=torch.float32).expand_as(gf)
        g_safe = torch.where(g_norm < 1e-5, fallback + (gf - gf.detach()), gf)
        e_z = g_safe / torch.sqrt((g_safe * g_safe).sum(dim=-1, keepdim=True) + 1e-14)
        fwd_proj = fwd - (fwd * e_z).sum(dim=-1, keepdim=True) * e_z
        alt_proj = alt - (alt * e_z).sum(dim=-1, keepdim=True) * e_z
        fwd_proj_norm = torch.sqrt((fwd_proj * fwd_proj).sum(dim=-1, keepdim=True) + 1e-16)
        ey_raw = torch.where(fwd_proj_norm < 1e-4, alt_proj, fwd_proj)
        e_y = ey_raw / torch.sqrt((ey_raw * ey_raw).sum(dim=-1, keepdim=True) + 1e-14)
        e_x = torch.cross(e_y, e_z, dim=-1)
        return torch.stack([e_x, e_y, e_z], dim=-2)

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

    def _anchor_from_observable_stats(
        self,
        raw_pred_baseline: torch.Tensor,
        has_two_valid: torch.Tensor,
        floor_support: torch.Tensor,
        pred_cam_height_raw: torch.Tensor,
        fk_b: Optional[torch.Tensor],
        ch_b: Optional[torch.Tensor],
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """Compute gated ScaleAnchor from observable evidence.

        Smoothly tends to exact identity (`s_anchor -> 1.0`, `scale_uncertainty -> 1.0`) as
        observable baseline or floor support vanishes, never dividing by zero or clamping a
        zero baseline to a huge non-identity ratio.
        """
        zeros = torch.zeros_like(raw_pred_baseline)

        fk_support = zeros
        fk_ratio_log = zeros
        if fk_b is not None:
            # Smooth baseline observability ramp: 0 for <= 1mm (stationary/degenerate), 1 for >= 5cm
            fk_obs = ((raw_pred_baseline - 1e-3) / 0.049).clamp(0.0, 1.0)
            valid_fk = (fk_b > 0.02) & torch.isfinite(fk_b) & has_two_valid & (raw_pred_baseline > 1e-3)
            fk_support = valid_fk.float() * fk_obs
            fk_ratio_log = torch.where(
                valid_fk,
                torch.log((fk_b.clamp(min=1e-3) / raw_pred_baseline.clamp(min=1e-3)).clamp(min=0.1, max=10.0)),
                zeros,
            )

        ch_support = zeros
        ch_ratio_log = zeros
        if ch_b is not None:
            valid_ch = (
                (ch_b > 0.05)
                & torch.isfinite(ch_b)
                & (pred_cam_height_raw > 0.05)
                & (floor_support > 1e-6)
            )
            ch_support = valid_ch.float() * floor_support
            ch_ratio_log = torch.where(
                valid_ch,
                torch.log((ch_b.clamp(min=0.05) / pred_cam_height_raw.clamp(min=0.05)).clamp(min=0.1, max=10.0)),
                zeros,
            )

        log_s_num = fk_support * fk_ratio_log + ch_support * ch_ratio_log
        w_den = fk_support + ch_support
        total_support = w_den.clamp(0.0, 1.0)
        raw_log_s = torch.where(w_den > 1e-6, log_s_num / w_den.clamp_min(1e-6), zeros)
        residual_abs = raw_log_s.abs()

        conf_in = torch.stack([fk_support, floor_support, residual_abs, w_den], dim=-1)
        # Multiply sigmoid confidence by continuous `total_support` so vanishing support drives w_conf -> 0
        w_conf = torch.sigmoid(self.anchor_conf_mlp(conf_in).squeeze(-1)) * total_support

        log_s_anchor = (w_conf * raw_log_s).clamp(min=-1.5, max=1.5)
        s_anchor = torch.exp(log_s_anchor)
        scale_uncertainty = (1.0 - w_conf).clamp(min=0.0, max=1.0)
        return s_anchor, scale_uncertainty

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

        - Absent evidence -> exact identity (`s_anchor = 1.0`) with high uncertainty (`1.0`).
        - Strictly uses VALID masked endpoints (never masked views).
        - In `streaming_causal=True` mode, computes strictly prefix-causal anchors per view `t`
          using ONLY views `0..t` (never peeking at `cam_centers[:, -1]` or future floor pixels).
        """
        bsz, n_views, h2, w2 = zK.shape
        device = zK.device
        vm = view_mask.bool()
        vm_f = vm.float()

        if (not self.cfg.use_scale_anchor) or (fk_baseline_m is None and cam_height_m is None):
            shape = (bsz, n_views) if (streaming_causal and n_views > 1) else (bsz,)
            zero_touch = (
                sum(p.sum() for p in self.anchor_conf_mlp.parameters()) * 0.0
                if self.training
                else 0.0
            )
            return (
                torch.ones(shape, device=device, dtype=torch.float32) + zero_touch,
                torch.ones(shape, device=device, dtype=torch.float32),
            )

        # Camera centers in canonical +Z-up world frame: C_i = -R_i^T t_i
        cam_centers = -torch.einsum("bnji,bnj->bni", rot_canon.float(), trans_canon.float())  # [B, N, 3]
        p_world_tmp = unproject_depth(zK, K_eff_fine, rot_canon, trans_canon)  # [B, N, H2, W2, 3]
        w_floor = torch.where(vm[:, :, None, None], floor_prob.float(), torch.zeros_like(floor_prob.float()))
        hw_area = float(h2 * w2)

        if streaming_causal and n_views > 1:
            # Strictly prefix-causal statistics for every prefix t = 0..N-1 using ONLY views <= t!
            b_arange = torch.arange(bsz, device=device)
            cum_valid = torch.cumsum(vm_f, dim=1)  # [B, N]
            w_floor_v = w_floor.sum(dim=(-2, -1))  # [B, N]
            pz_floor_v = torch.where(
                vm[:, :, None, None], p_world_tmp[..., 2] * w_floor, torch.zeros_like(w_floor)
            ).sum(dim=(-2, -1))  # [B, N]
            cam_z_v = torch.where(vm, cam_centers[..., 2], torch.zeros_like(cam_centers[..., 2]))  # [B, N]

            cum_w_floor = torch.cumsum(w_floor_v, dim=1)  # [B, N]
            cum_pz_floor = torch.cumsum(pz_floor_v, dim=1)  # [B, N]
            cum_cam_z = torch.cumsum(cam_z_v, dim=1)  # [B, N]

            floor_support_prefix = torch.where(
                cum_valid > 0.5,
                cum_w_floor / (cum_valid.clamp_min(1.0) * hw_area),
                torch.zeros_like(cum_valid),
            )  # [B, N]
            floor_z_prefix = cum_pz_floor / cum_w_floor.clamp_min(1e-4)  # [B, N]
            cam_z_mean_prefix = cum_cam_z / cum_valid.clamp_min(1.0)  # [B, N]
            pred_cam_height_prefix = cam_z_mean_prefix - floor_z_prefix  # [B, N]

            # Valid endpoints strictly within prefix 0..t
            raw_pred_baselines = []
            has_two_list = []
            first_valid = torch.full((bsz,), -1, dtype=torch.long, device=device)
            last_valid = torch.full((bsz,), -1, dtype=torch.long, device=device)
            for t in range(n_views):
                is_v = vm[:, t]
                first_valid = torch.where((first_valid < 0) & is_v, torch.full_like(first_valid, t), first_valid)
                last_valid = torch.where(is_v, torch.full_like(last_valid, t), last_valid)
                has_two_t = (first_valid >= 0) & (last_valid > first_valid)
                i0 = first_valid.clamp_min(0)
                i1 = last_valid.clamp_min(0)
                c0 = cam_centers[b_arange, i0]
                c1 = cam_centers[b_arange, i1]
                bl_t = torch.where(has_two_t, (c1 - c0).norm(dim=-1), torch.zeros((bsz,), device=device, dtype=torch.float32))
                raw_pred_baselines.append(bl_t)
                has_two_list.append(has_two_t)
            raw_pred_baseline_prefix = torch.stack(raw_pred_baselines, dim=1)  # [B, N]
            has_two_prefix = torch.stack(has_two_list, dim=1)  # [B, N]

            fk_prefix: Optional[torch.Tensor] = None
            if fk_baseline_m is not None:
                fk_t = fk_baseline_m.float()
                if fk_t.ndim == 2 and fk_t.shape == (bsz, n_views):
                    fk_prefix = torch.where(vm, fk_t, torch.zeros_like(fk_t))
                else:
                    # A single clip-level final baseline is only known at the final view (t = N-1);
                    # never leak future end-of-clip baseline into earlier prefixes t < N-1!
                    fk_prefix = torch.zeros((bsz, n_views), device=device, dtype=torch.float32)
                    fk_prefix[:, -1] = fk_t.view(bsz)

            ch_prefix: Optional[torch.Tensor] = None
            if cam_height_m is not None:
                ch_t = cam_height_m.float()
                if ch_t.ndim == 2 and ch_t.shape == (bsz, n_views):
                    # NaN-safe prefix mean over valid finite heights (never lets masked NaN poison valid views, P1.3)
                    ch_ok = vm & torch.isfinite(ch_t)
                    ch_safe = torch.where(ch_ok, ch_t, torch.zeros_like(ch_t))
                    ch_cum_cnt = torch.cumsum(ch_ok.float(), dim=1)
                    ch_prefix = torch.where(
                        ch_cum_cnt > 0.5,
                        torch.cumsum(ch_safe, dim=1) / ch_cum_cnt.clamp_min(1.0),
                        torch.zeros_like(ch_safe),
                    )
                else:
                    ch_prefix = ch_t.view(bsz, 1).expand(bsz, n_views)

            return self._anchor_from_observable_stats(
                raw_pred_baseline=raw_pred_baseline_prefix,
                has_two_valid=has_two_prefix,
                floor_support=floor_support_prefix,
                pred_cam_height_raw=pred_cam_height_prefix,
                fk_b=fk_prefix,
                ch_b=ch_prefix,
            )

        # Non-streaming clip-level ScaleAnchor strictly over VALID masked views
        b_arange = torch.arange(bsz, device=device)
        idx_grid = torch.arange(n_views, device=device).view(1, n_views).expand(bsz, n_views)
        first_idx = torch.where(vm, idx_grid, torch.full_like(idx_grid, n_views)).min(dim=1).values
        last_idx = torch.where(vm, idx_grid, torch.full_like(idx_grid, -1)).max(dim=1).values
        has_two_valid = (first_idx < n_views) & (last_idx > first_idx)
        i0 = first_idx.clamp(0, n_views - 1)
        i1 = last_idx.clamp(0, n_views - 1)
        raw_pred_baseline = torch.where(
            has_two_valid,
            (cam_centers[b_arange, i1] - cam_centers[b_arange, i0]).norm(dim=-1),
            torch.zeros((bsz,), device=device, dtype=torch.float32),
        )

        valid_view_count = vm_f.sum(dim=1)  # [B]
        w_floor_sum = w_floor.sum(dim=(1, 2, 3))
        floor_support = torch.where(
            valid_view_count > 0.5,
            w_floor_sum / (valid_view_count.clamp_min(1.0) * hw_area),
            torch.zeros((bsz,), device=device, dtype=torch.float32),
        )
        pz_floor_safe = torch.where(vm[:, :, None, None], p_world_tmp[..., 2] * w_floor, torch.zeros_like(w_floor))
        floor_z = pz_floor_safe.sum(dim=(1, 2, 3)) / w_floor_sum.clamp_min(1e-4)
        cam_z_safe = torch.where(vm, cam_centers[..., 2], torch.zeros_like(cam_centers[..., 2]))
        cam_z_mean = cam_z_safe.sum(dim=1) / valid_view_count.clamp_min(1.0)
        pred_cam_height_raw = cam_z_mean - floor_z

        fk_b = None
        if fk_baseline_m is not None:
            fk_t = fk_baseline_m.float()
            fk_b = fk_t[b_arange, i1] if (fk_t.ndim == 2 and fk_t.shape == (bsz, n_views)) else fk_t.view(bsz)
        ch_b = None
        if cam_height_m is not None:
            ch_t = cam_height_m.float()
            if ch_t.ndim == 2 and ch_t.shape == (bsz, n_views):
                # P1.3: strictly mask NaNs via torch.where BEFORE summing (0 * NaN == NaN would poison valid views!)
                ch_ok = vm & torch.isfinite(ch_t)
                ch_safe = torch.where(ch_ok, ch_t, torch.zeros_like(ch_t))
                ch_cnt = ch_ok.float().sum(dim=1)
                ch_b = torch.where(
                    ch_cnt > 0.5,
                    ch_safe.sum(dim=1) / ch_cnt.clamp_min(1.0),
                    torch.zeros((bsz,), device=device, dtype=torch.float32),
                )
            else:
                ch_b = ch_t.view(bsz)

        return self._anchor_from_observable_stats(
            raw_pred_baseline=raw_pred_baseline,
            has_two_valid=has_two_valid,
            floor_support=floor_support,
            pred_cam_height_raw=pred_cam_height_raw,
            fk_b=fk_b,
            ch_b=ch_b,
        )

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
        device_type = trunk_out.patch_tokens.device.type
        with torch.amp.autocast(device_type=device_type, enabled=False):
            return self._forward_fp32(
                trunk_out=trunk_out,
                depth_head=depth_head,
                K_supplied=K_supplied,
                K_ref_hw=K_ref_hw,
                fk_baseline_m=fk_baseline_m,
                cam_height_m=cam_height_m,
                view_mask=view_mask,
                streaming_causal=streaming_causal,
            )

    def _forward_fp32(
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
        b_arange = torch.arange(bsz, device=device)

        vm = torch.ones((bsz, n_views), dtype=torch.bool, device=device) if view_mask is None else view_mask.bool()
        vm_f = vm.float()
        # First valid view index (0 whenever view 0 is valid)
        ref_idx = vm_f.argmax(dim=1)  # [B]

        # 1. Pose & intrinsics residual head (all FP32 storage + compute!)
        cam_h = self.norm_cam(cam_tokens)
        patch_f = self.norm_patch(patch_tokens)
        h = self.trunk(torch.cat([cam_h, patch_f.mean(dim=2)], dim=-1))  # [B, N, d_hid]

        raw_xi = self.delta_xi_head(h)  # [B, N, 6]
        delta_w = self.cfg.max_rot_step_rad * torch.tanh(raw_xi[..., :3])
        delta_v = self.cfg.max_trans_step_m * torch.tanh(raw_xi[..., 3:6])
        delta_r, delta_t = se3_exp(torch.cat([delta_w, delta_v], dim=-1))

        # Compose zero-init residual exp(delta_xi) with CameraDec's relative SE(3) in true fp32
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

        # 4. Subtract reference-view translation BEFORE scaling by s_cam so a stationary camera with
        # nonzero world origin stays strictly stationary even under unequal streaming prefix scales!
        rot_ref = rot_cam[b_arange, ref_idx]  # [B, 3, 3]
        t_ref = t_rel[b_arange, ref_idx]  # [B, 3]
        r_rel = rot_cam @ rot_ref.unsqueeze(1).transpose(-1, -2)  # R_j @ R_ref^T [B, N, 3, 3]
        t_rel_ref = t_rel - (r_rel @ t_ref.unsqueeze(1).unsqueeze(-1)).squeeze(-1)  # [B, N, 3] (exact 0 at ref)

        # Positive shared translation scale s_cam = sum(w z_rel zK) / (sum(w z_rel^2) + eps) in fp32
        w_ls = trunk_out.z_rel_conf.float() * torch.exp(-0.5 * depth_out_z0.log_var_depth.float()).clamp(0.05, 20.0)
        s_cam = self._fit_positive_s_cam(
            z_rel=trunk_out.z_rel,
            zK=zK,
            w_conf=w_ls,
            view_mask=vm,
            streaming_causal=streaming_causal,
        )
        if s_cam.ndim == 2:
            trans_canon_unanchored = t_rel_ref * s_cam.unsqueeze(-1)
        else:
            trans_canon_unanchored = t_rel_ref * s_cam[:, None, None]

        # 5. Predict normalized per-view gravity, rotate into ref view, pool & level to ONE consistent +Z-up frame
        patch_grid = patch_f.reshape(bsz, n_views, h2, w2, d_in)
        top_half = patch_grid[:, :, : max(1, h2 // 2), :, :].mean(dim=(2, 3))
        bot_half = patch_grid[:, :, h2 // 2 :, :, :].mean(dim=(2, 3))
        v_feat = self.spatial_grav_proj(torch.cat([top_half, bot_half], dim=-1))
        grav_raw = self.grav_mlp(torch.cat([h, v_feat], dim=-1))  # [B, N, 4]

        g_local = F.normalize(grav_raw[..., :3].float(), dim=-1, eps=1e-6)  # [B, N, 3] in camera_j frame
        grav_logits = grav_raw[..., 3].float().masked_fill(~vm, -1e4)

        r_ref_from_j = r_rel.transpose(-1, -2)  # R_ref @ R_j^T [B, N, 3, 3]
        g_in_ref = torch.einsum("bnij,bnj->bni", r_ref_from_j, g_local)  # [B, N, 3]

        if streaming_causal and n_views > 1:
            # Anchor canonical +Z-up gravity at the first valid view so canonical frame is strictly causal
            # AND rot_canon[:, j] @ [0, 0, 1] == gravity[:, j] identically for every view j!
            g_ref = g_in_ref[b_arange, ref_idx]  # [B, 3]
        else:
            w_grav = F.softmax(grav_logits, dim=1)  # [B, N]
            g_ref = F.normalize((w_grav.unsqueeze(-1) * g_in_ref).sum(dim=1), dim=-1, eps=1e-6)  # [B, 3]

        r_canon_from_ref = self._build_canon_from_ref_rotation(g_ref)  # [B, 3, 3]
        rot_canon = r_rel @ r_canon_from_ref.unsqueeze(1).transpose(-1, -2)  # [B, N, 3, 3]
        # Exact +Z axis of canonical frame in each camera frame: rot_canon @ [0, 0, 1] == r_rel @ e_z
        gravity = F.normalize(rot_canon[..., 2], dim=-1, eps=1e-6)  # [B, N, 3]

        # Build effective signed intrinsics on fine (H2, W2) and merged (Hm, Wm) grids
        K_eff_fine = build_signed_intrinsics_matrix(
            log_abs_fx_w_eff, log_abs_fy_h_eff, cx_norm_eff, cy_norm_eff, width=float(w2), height=float(h2),
            sign_x=sign_x, sign_y=sign_y,
        )
        K_eff_merged = build_signed_intrinsics_matrix(
            log_abs_fx_w_eff, log_abs_fy_h_eff, cx_norm_eff, cy_norm_eff, width=float(wm), height=float(hm),
            sign_x=sign_x, sign_y=sign_y,
        )

        # 6. Single continuous confidence-weighted ScaleAnchor applied to BOTH zK and camera translations
        s_anchor, scale_uncertainty = self._compute_scale_anchor(
            zK=zK,
            rot_canon=rot_canon,
            trans_canon=trans_canon_unanchored,
            K_eff_fine=K_eff_fine,
            floor_prob=floor_prob,
            view_mask=vm,
            fk_baseline_m=fk_baseline_m,
            cam_height_m=cam_height_m,
            streaming_causal=streaming_causal,
        )
        if s_anchor.ndim == 2:
            z_final = (zK * s_anchor[:, :, None, None]).clamp(min=self.cfg.min_depth, max=self.cfg.max_depth)
            trans_final = trans_canon_unanchored * s_anchor.unsqueeze(-1)
        else:
            z_final = (zK * s_anchor[:, None, None, None]).clamp(min=self.cfg.min_depth, max=self.cfg.max_depth)
            trans_final = trans_canon_unanchored * s_anchor[:, None, None]

        # 6b. DualDPT-guided native high-res metric depth `z_hi` (280x280, ZERO extra FLOPs, da3_metric_exported=False!)
        z_hi: Optional[torch.Tensor] = None
        z_hi_conf: Optional[torch.Tensor] = None
        if trunk_out.rel_depth_full is not None:
            hi_hw = trunk_out.rel_depth_full.shape[-2:]
            scale_ratio_grid = (z_final / trunk_out.z_rel.float().clamp_min(1e-4)).clamp(0.05, 50.0)
            scale_ratio_hi = F.interpolate(
                scale_ratio_grid.reshape(bsz * n_views, 1, h2, w2),
                size=hi_hw,
                mode="bilinear",
                align_corners=False,
            ).reshape(bsz, n_views, hi_hw[0], hi_hw[1])
            z_hi = (trunk_out.rel_depth_full.float() * scale_ratio_hi).clamp(
                min=self.cfg.min_depth, max=self.cfg.max_depth
            )
            z_hi_conf = (
                trunk_out.rel_conf_full.float()
                if trunk_out.rel_conf_full is not None
                else F.interpolate(
                    trunk_out.z_rel_conf.float().reshape(bsz * n_views, 1, h2, w2),
                    size=hi_hw,
                    mode="bilinear",
                    align_corners=False,
                ).reshape(bsz, n_views, hi_hw[0], hi_hw[1])
            )

        # 7. Live fp32 world & camera pointmaps and Plucker raymaps (ZERO .detach()!)
        pmap_world = unproject_depth(z_final, K_eff_fine, rot_canon, trans_final)
        eye_r = torch.eye(3, device=device, dtype=torch.float32).view(1, 1, 3, 3).expand(bsz, n_views, 3, 3)
        zero_t = torch.zeros((bsz, n_views, 3), device=device, dtype=torch.float32)
        pmap_cam = unproject_depth(z_final, K_eff_fine, eye_r, zero_t)

        plucker_fine = compute_plucker_rays(K_eff_fine, rot_canon, trans_final, h2, w2)
        plucker_merged = compute_plucker_rays(K_eff_merged, rot_canon, trans_final, hm, wm)

        # 8. Exact final log-depth decomposition including BOTH focal_ratio AND s_anchor AND clamping saturation:
        #    Re-projecting the clamped log_z_final guarantees that
        #    `d_shape + mu_view + log_gamma_scene == log_depth` holds IDENTICALLY on every valid view
        #    (even when z_final hits min_depth or max_depth, P1.2) while preserving strict prefix causality!
        log_z_final = torch.log(z_final.clamp(min=self.cfg.min_depth, max=self.cfg.max_depth))
        view_means = log_z_final.mean(dim=(-2, -1))  # [B, N]
        d_shape_final = log_z_final - view_means[:, :, None, None]  # zero-mean per view even at saturation!

        if streaming_causal and n_views > 1:
            log_gamma_final = view_means[b_arange, ref_idx]  # [B], strictly causal (anchored at first valid view)
            mu_view_final = (view_means - log_gamma_final[:, None]) * vm_f  # [B, N]
        else:
            valid_mean_safe = torch.where(vm, view_means, torch.zeros_like(view_means))
            log_gamma_final = valid_mean_safe.sum(dim=1) / vm_f.sum(dim=1).clamp_min(1.0)  # [B]
            mu_view_final = (view_means - log_gamma_final[:, None]) * vm_f  # [B, N]

        depth_out_final = GeoDepthOutput(
            log_depth=log_z_final,
            depth=z_final,
            d_shape=d_shape_final,
            mu_view=mu_view_final,
            log_gamma_scene=log_gamma_final,
            log_var_depth=depth_out_z0.log_var_depth,
            sigma_depth=depth_out_z0.sigma_depth,
            rigidity_logits=depth_out_z0.rigidity_logits,
            p_stat=depth_out_z0.p_stat,
            delta_p_obj=depth_out_z0.delta_p_obj,
            log_var_flow=depth_out_z0.log_var_flow,
        )

        # Report ONE single consistent canonical +Z-up metric anchored frame everywhere
        # (so pose_out.rot == pose_out.rot_canon, pose_out.trans == pose_out.trans_canon,
        #  pose_out.rot @ [0,0,1] == pose_out.gravity, and PoseAnd4DLoss consumes anchored translations!)
        pose_out = GeoPoseOutput(
            rot_6d=matrix_to_rotation_6d(rot_canon),
            rot=rot_canon,
            trans=trans_final,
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
            z_hi=z_hi,
            z_hi_conf=z_hi_conf,
        )
