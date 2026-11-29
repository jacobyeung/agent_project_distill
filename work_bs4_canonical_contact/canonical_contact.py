#!/usr/bin/env python3
"""Canonical Robot-Frame Object/Contact Action Conditioning (`r_target = p_target^base - p_gripper^base`)
for Blue-Sky Round 4 Candidate #1 (`bs4_spatial_v2_v1_codex.md:449-470`).

100% Single-Checkpoint End-to-End Differentiable:
  - ZERO external detectors, ZERO external solvers, ZERO analytic action overrides at inference.
  - ZERO covariance eigenvectors: strictly uses robot-base / gravity axes (+Z up) and smooth
    scalar precision/uncertainty invariants.
  - ZERO `.detach()` on visual, geometric, lifting, SE(3) transform, or contact residual paths so
    `action_loss` ALONE flows gradients cleanly to every trainable parameter.
  - Supports BOTH:
      1. Pose-Free Uncalibrated `+Cam` Mode (`use_known_extrinsics=False`, PRIMARY):
         Estimates `T_base_agent = T_base_wrist @ T_wrist_agent_pred` natively inside the policy
         using `Stage-1B-Geom v3` relative pose + differentiable SE(3) adapter + known wrist FK.
      2. Calibrated Moving-Camera Mode (`use_known_extrinsics=True`, DIAGNOSTIC):
         Uses known `T_base_agent` directly (exact `<1e-6` SE(3) extrinsic invariance).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

from spatial_v2.epi_adapter import RMSNorm
from spatial_v2.vla_expert import _CrossAttention


# ---------------------------------------------------------------------------
# Differentiable SE(3) & Pinhole Geometry Primitives (fp32, zero eigenvectors)
# ---------------------------------------------------------------------------


def rotation_6d_to_matrix(d6: torch.Tensor) -> torch.Tensor:
    """Convert 6D continuous rotation representation [..., 6] -> SO(3) matrix [..., 3, 3] in fp32."""
    x = d6.float()
    a1 = x[..., :3]
    a2 = x[..., 3:6]
    b1 = F.normalize(a1, dim=-1, eps=1e-6)
    dot = (b1 * a2).sum(dim=-1, keepdim=True)
    b2 = F.normalize(a2 - dot * b1, dim=-1, eps=1e-6)
    b3 = torch.cross(b1, b2, dim=-1)
    return torch.stack([b1, b2, b3], dim=-1)


def compose_se3(T_a: torch.Tensor, T_b: torch.Tensor) -> torch.Tensor:
    """Differentiable SE(3) matrix composition [..., 4, 4] (fp64 internal -> fp32 out)."""
    return torch.matmul(T_a.to(torch.float64), T_b.to(torch.float64)).to(torch.float32)


def invert_se3(T: torch.Tensor) -> torch.Tensor:
    """Exact differentiable SE(3) inverse [..., 4, 4] via R^T and -R^T t (fp64 internal -> fp32 out)."""
    Tf = T.to(torch.float64)
    R = Tf[..., :3, :3]
    t = Tf[..., :3, 3]
    Rt = R.transpose(-1, -2)
    t_inv = -torch.matmul(Rt, t.unsqueeze(-1)).squeeze(-1)
    out = torch.zeros_like(Tf)
    out[..., :3, :3] = Rt
    out[..., :3, 3] = t_inv
    out[..., 3, 3] = 1.0
    return out.to(torch.float32)


def cam_to_base_points(pts_cam: torch.Tensor, T_base_cam: torch.Tensor) -> torch.Tensor:
    """Transform camera-frame 3D points [B, ..., 3] -> canonical robot-base frame [B, ..., 3].

    Uses fp64 internal arithmetic -> fp32 output so SE(3) composition & invariance hold to <1e-6.
    """
    p = pts_cam.to(torch.float64)
    Tf = T_base_cam.to(torch.float64)
    R = Tf[:, :3, :3]  # [B, 3, 3]
    t = Tf[:, :3, 3]   # [B, 3]
    orig_shape = p.shape
    bsz = orig_shape[0]
    p_flat = p.reshape(bsz, -1, 3)
    p_base = torch.bmm(p_flat, R.transpose(1, 2)) + t.unsqueeze(1)
    return p_base.reshape(orig_shape).to(torch.float32)


def unproject_grid_to_cam(
    z_grid: torch.Tensor,
    K: torch.Tensor,
    img_h: float = 256.0,
    img_w: float = 256.0,
) -> torch.Tensor:
    """Differentiably unproject depth grid z_grid [B, Gh, Gw] -> camera-frame 3D points [B, Gh*Gw, 3]."""
    zf = z_grid.float().clamp(min=0.05, max=6.0)
    bsz, gh, gw = zf.shape
    device = zf.device
    # Cell centers matching 8x8 Qwen merged token grid over [0, img_w] x [0, img_h]
    us = (torch.arange(gw, device=device, dtype=torch.float32) + 0.5) * (img_w / float(gw))
    vs = (torch.arange(gh, device=device, dtype=torch.float32) + 0.5) * (img_h / float(gh))
    vv, uu = torch.meshgrid(vs, us, indexing="ij")  # [Gh, Gw]
    uu = uu.reshape(1, gh, gw)
    vv = vv.reshape(1, gh, gw)

    Kf = K.float()
    if Kf.ndim == 2:
        Kf = Kf.unsqueeze(0).expand(bsz, -1, -1)
    fx = Kf[:, 0, 0].view(bsz, 1, 1)
    fy = Kf[:, 1, 1].view(bsz, 1, 1)
    cx = Kf[:, 0, 2].view(bsz, 1, 1)
    cy = Kf[:, 1, 2].view(bsz, 1, 1)

    fx_safe = torch.where(fx.abs() < 1e-4, torch.full_like(fx, 1e-4), fx)
    fy_safe = torch.where(fy.abs() < 1e-4, torch.full_like(fy, 1e-4), fy)

    x_c = (uu - cx) * zf / fx_safe
    y_c = (vv - cy) * zf / fy_safe
    pts = torch.stack([x_c, y_c, zf], dim=-1)  # [B, Gh, Gw, 3]
    return pts.reshape(bsz, gh * gw, 3)


def compute_canonical_contact_descriptor(
    p_target_base: torch.Tensor,
    p_ref_base: torch.Tensor,
    log_sigma_target: torch.Tensor,
    conf_target: torch.Tensor,
    log_sigma_ref: torch.Tensor,
    conf_ref: torch.Tensor,
    p_gripper_base: torch.Tensor,
    v_gripper_base: torch.Tensor,
    gripper_width: torch.Tensor,
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """Build strictly camera-viewpoint-invariant 24-D canonical robot-base contact descriptor.

    Uses robot-base / gravity axes ONLY (NEVER covariance eigenvectors!).
    Returns:
      - desc: [B, 24] canonical feature vector
      - r_target: [B, 3] = p_target^base - p_gripper^base
      - r_ref: [B, 3] = p_target^base - p_ref^base
    """
    pt = p_target_base.float()
    pr = p_ref_base.float()
    pg = p_gripper_base.float()
    vg = v_gripper_base.float()

    r_target = pt - pg  # [B, 3] exact Codex equation!
    d_target = torch.sqrt((r_target * r_target).sum(dim=-1, keepdim=True) + 1e-8)  # [B, 1]
    u_target = r_target / (d_target + 1e-4)  # [B, 3] unit direction in robot-base frame

    r_ref = pt - pr  # [B, 3] target relative to reference object (critical for identical distractors!)
    d_ref = torch.sqrt((r_ref * r_ref).sum(dim=-1, keepdim=True) + 1e-8)  # [B, 1]
    r_grip_to_ref = pr - pg  # [B, 3]

    v_rel = -vg  # [B, 3] velocity of stationary target relative to gripper in base frame
    v_close = (vg * u_target).sum(dim=-1, keepdim=True)  # [B, 1] closing speed along target ray

    lst = log_sigma_target.float().reshape(-1, 1)
    ct = conf_target.float().reshape(-1, 1)
    lsr = log_sigma_ref.float().reshape(-1, 1)
    cr = conf_ref.float().reshape(-1, 1)
    gw = gripper_width.float().reshape(-1, 1)
    gw_closed = torch.sigmoid((0.055 - gw) * 80.0)  # smooth differentiable gripper-closed indicator

    desc = torch.cat(
        [
            r_target,       # 3
            d_target,       # 1
            u_target,       # 3
            r_ref,          # 3
            d_ref,          # 1
            r_grip_to_ref,  # 3
            v_rel,          # 3
            v_close,        # 1
            lst,            # 1
            ct,             # 1
            lsr,            # 1
            cr,             # 1
            gw,             # 1
            gw_closed,      # 1
        ],
        dim=-1,
    )  # [B, 24]
    return desc, r_target, r_ref


# ---------------------------------------------------------------------------
# Policy Config & Shared Backbone Feature Encoder
# ---------------------------------------------------------------------------


@dataclass
class PolicyConfig:
    d_model: int = 256
    num_heads: int = 8
    vis_dim: int = 4096
    txt_dim: int = 4096
    patch_geo_dim: int = 128
    cam_tok_dim: int = 256
    proprio_dim: int = 11  # proprio(8) + vel(3)
    chunk_size: int = 8
    action_dim: int = 7
    use_known_extrinsics: bool = False
    # FFN multiplier tuned so V1 <= V0 within <2% in both pose-free and calibrated modes
    ffn_mult_v0: float = 5.45
    ffn_mult_v0_calib: float = 4.90
    ffn_mult_v1: float = 2.0
    # Optional blind-text-proprio ablation (zeros visual+geo streams to measure text shortcut!)
    blind_visual: bool = False


class _SharedMultiModalEncoder(nn.Module):
    """Encodes m544 Qwen3.5 visual+text tokens + Stage-1B-Geom v3 spatial/camera geometry identically
    for both Baseline (`V0`) and Candidate (`V1`)."""

    def __init__(self, cfg: PolicyConfig) -> None:
        super().__init__()
        self.cfg = cfg
        d = cfg.d_model
        # Shared Qwen visual & text projections (single-layer linear bottleneck for fast GPU training)
        self.vis_norm = RMSNorm(cfg.vis_dim)
        self.vis_proj = nn.Linear(cfg.vis_dim, d, bias=False)
        self.txt_norm = RMSNorm(cfg.txt_dim)
        self.txt_proj = nn.Linear(cfg.txt_dim, d, bias=False)

        # Native Stage-1B-Geom v3 spatial geometry bridge (patch_geo 128 + log_z 1 + z_conf 1 + uv_norm 2 = 132)
        self.geo_proj = nn.Sequential(
            RMSNorm(cfg.patch_geo_dim + 4),
            nn.Linear(cfg.patch_geo_dim + 4, d),
            nn.SiLU(),
            nn.Linear(d, d),
        )
        self.geo_gate = nn.Parameter(torch.full((d,), 0.25))

        # Camera-token & relative pose summary (per view: cam_tok 256 + rot 9 + trans 3 + grav 3 + log_f 2 = 273)
        self.cam_proj = nn.Sequential(
            RMSNorm(cfg.cam_tok_dim + 17),
            nn.Linear(cfg.cam_tok_dim + 17, d),
            nn.SiLU(),
            nn.Linear(d, d),
        )
        # Optional calibrated extrinsics encoder (ONLY allocated & used when use_known_extrinsics=True)
        if cfg.use_known_extrinsics:
            self.ext_proj = nn.Sequential(nn.Linear(12, d), nn.SiLU(), nn.Linear(d, d))
        else:
            self.ext_proj = None

        self.view_emb = nn.Parameter(torch.randn(2, 1, d) * 0.02)  # 0=wrist, 1=agent
        self.grid_pos = nn.Parameter(torch.randn(1, 64, d) * 0.02)
        self.mem_norm = RMSNorm(d)

        # Precompute normalized 8x8 grid coords [1, 64, 2]
        ys = torch.linspace(-1.0, 1.0, 8)
        xs = torch.linspace(-1.0, 1.0, 8)
        gy, gx = torch.meshgrid(ys, xs, indexing="ij")
        self.register_buffer("uv_norm", torch.stack([gx, gy], dim=-1).reshape(1, 64, 2), persistent=False)

    def forward(self, batch: Dict[str, torch.Tensor]) -> Dict[str, torch.Tensor]:
        vis_w = batch["vis_wrist"].float()     # [B, 64, 4096]
        vis_a = batch["vis_agent"].float()     # [B, 64, 4096]
        txt = batch["text_l8"].float()         # [B, L, 4096]
        txt_mask = batch["text_mask"].bool()   # [B, L]
        z_20 = batch["z_final"].float()        # [B, 2, 20, 20] (0=wrist, 1=agent)
        zc_20 = batch["z_conf"].float()        # [B, 2, 20, 20]
        patch_geo = batch["patch_geo"].float() # [B, 2, 8, 8, 128]
        cam_tok = batch["cam_tokens"].float()  # [B, 2, 256]
        rot = batch["rot"].float()             # [B, 2, 3, 3]
        trans = batch["trans"].float()         # [B, 2, 3]
        grav = batch["gravity"].float()        # [B, 2, 3]
        log_fx = batch["log_fx_w"].float()     # [B, 2]
        log_fy = batch["log_fy_h"].float()     # [B, 2]

        bsz = vis_w.shape[0]
        if self.cfg.blind_visual:
            vis_w = torch.zeros_like(vis_w)
            vis_a = torch.zeros_like(vis_a)
            z_20 = torch.ones_like(z_20)
            zc_20 = torch.ones_like(zc_20)
            patch_geo = torch.zeros_like(patch_geo)
            cam_tok = torch.zeros_like(cam_tok)
            rot = torch.eye(3, device=vis_w.device).view(1, 1, 3, 3).expand(bsz, 2, 3, 3)
            trans = torch.zeros_like(trans)
            grav = torch.zeros_like(grav)

        # Downsample 20x20 depth/conf -> 8x8 aligned with Qwen visual grid
        z8 = F.adaptive_avg_pool2d(z_20, (8, 8))    # [B, 2, 8, 8]
        zc8 = F.adaptive_avg_pool2d(zc_20, (8, 8))  # [B, 2, 8, 8]

        uv = self.uv_norm.expand(bsz, -1, -1)  # [B, 64, 2]
        # Build per-view spatial geometry features [B, 64, 132]
        gw_in = torch.cat(
            [
                patch_geo[:, 0].reshape(bsz, 64, -1),
                torch.log(z8[:, 0].reshape(bsz, 64, 1).clamp(min=1e-3)),
                torch.log(zc8[:, 0].reshape(bsz, 64, 1).clamp(min=1e-3)),
                uv,
            ],
            dim=-1,
        )
        ga_in = torch.cat(
            [
                patch_geo[:, 1].reshape(bsz, 64, -1),
                torch.log(z8[:, 1].reshape(bsz, 64, 1).clamp(min=1e-3)),
                torch.log(zc8[:, 1].reshape(bsz, 64, 1).clamp(min=1e-3)),
                uv,
            ],
            dim=-1,
        )

        # Project visual + gated geometry bridge + view/pos embeddings
        gate = self.geo_gate.view(1, 1, -1)
        fw = self.vis_proj(self.vis_norm(vis_w)) + gate * self.geo_proj(gw_in) + self.grid_pos + self.view_emb[0]
        fa = self.vis_proj(self.vis_norm(vis_a)) + gate * self.geo_proj(ga_in) + self.grid_pos + self.view_emb[1]
        ft = self.txt_proj(self.txt_norm(txt))  # [B, L, d]

        # Camera geometry summary tokens [B, 2, d]
        cam_in = torch.cat(
            [
                cam_tok,
                rot.reshape(bsz, 2, 9),
                trans,
                grav,
                log_fx.unsqueeze(-1),
                log_fy.unsqueeze(-1),
            ],
            dim=-1,
        )
        fc = self.cam_proj(cam_in) + self.view_emb.transpose(0, 1)  # [B, 2, d]

        if self.ext_proj is not None and "T_base_agent" in batch and not self.cfg.blind_visual:
            T_ba = batch["T_base_agent"].float()
            ext_vec = torch.cat([T_ba[:, :3, :3].reshape(bsz, 9), T_ba[:, :3, 3]], dim=-1)
            fc = fc.clone()
            fc[:, 1] = fc[:, 1] + self.ext_proj(ext_vec)

        mem = self.mem_norm(torch.cat([fw, fa, fc, ft], dim=1))  # [B, 64+64+2+L, d]
        vis_cam_mask = torch.ones((bsz, 64 + 64 + 2), device=mem.device, dtype=torch.bool)
        mem_mask = torch.cat([vis_cam_mask, txt_mask], dim=1)
        return {
            "fw": fw,
            "fa": fa,
            "fc": fc,
            "ft": ft,
            "txt_mask": txt_mask,
            "memory": mem,
            "memory_mask": mem_mask,
            "z8": z8,
            "zc8": zc8,
        }


# ---------------------------------------------------------------------------
# Baseline: Standard QwenOFT Policy (`V0_oft_standard` / `V0_oft_camaug`)
# ---------------------------------------------------------------------------


class QwenOFTBaselinePolicy(nn.Module):
    """Matched-budget standard QwenOFT action-chunk policy (camera-frame VLM+geo tokens + proprio)."""

    def __init__(self, cfg: PolicyConfig) -> None:
        super().__init__()
        self.cfg = cfg
        d = cfg.d_model
        self.encoder = _SharedMultiModalEncoder(cfg)
        self.proprio_proj = nn.Sequential(nn.Linear(cfg.proprio_dim, d), nn.SiLU(), nn.Linear(d, d))
        self.action_queries = nn.Parameter(torch.randn(1, cfg.chunk_size, d) * 0.02)

        # 2-layer cross-attention + FFN decoder mirroring QwenOFTHead (with matched param budget)
        mult = cfg.ffn_mult_v0_calib if cfg.use_known_extrinsics else cfg.ffn_mult_v0
        hid = int(d * mult)
        self.q_norm1 = RMSNorm(d)
        self.ca1 = _CrossAttention(d, cfg.num_heads)
        self.ffn1 = nn.Sequential(RMSNorm(d), nn.Linear(d, hid), nn.SiLU(), nn.Linear(hid, d))

        self.q_norm2 = RMSNorm(d)
        self.ca2 = _CrossAttention(d, cfg.num_heads)
        self.ffn2 = nn.Sequential(RMSNorm(d), nn.Linear(d, hid), nn.SiLU(), nn.Linear(hid, d))

        self.out_norm = RMSNorm(d)
        self.action_mean_head = nn.Linear(d, cfg.action_dim)
        self.action_log_std_head = nn.Linear(d, cfg.action_dim)
        nn.init.constant_(self.action_log_std_head.bias, -1.0)

    def forward(self, batch: Dict[str, torch.Tensor]) -> Dict[str, torch.Tensor]:
        enc = self.encoder(batch)
        mem = enc["memory"]
        mem_mask = enc["memory_mask"]
        bsz = mem.shape[0]
        prop = torch.cat([batch["proprio"].float(), batch["vel"].float()], dim=-1)  # [B, 11]
        q = self.action_queries.expand(bsz, -1, -1) + self.proprio_proj(prop).unsqueeze(1)

        kv1 = self.ca1.project_kv(mem)
        h = q + self.ca1(self.q_norm1(q), kv1, memory_mask=mem_mask)
        h = h + self.ffn1(h)

        kv2 = self.ca2.project_kv(mem)
        h = h + self.ca2(self.q_norm2(h), kv2, memory_mask=mem_mask)
        h = h + self.ffn2(h)

        h = self.out_norm(h)
        mean = self.action_mean_head(h)
        log_std = self.action_log_std_head(h).clamp(-4.0, 1.0)
        return {"actions_mean": mean, "actions_log_std": log_std}


# ---------------------------------------------------------------------------
# Candidate: Canonical Robot-Frame Object/Contact Action Conditioning (`V1`)
# ---------------------------------------------------------------------------


class CanonicalContactModule(nn.Module):
    """Differentiable in-checkpoint canonical robot-base 3D contact & reference grounding head.

    Predicts (p_target^base, p_ref^base, sigma_target, sigma_ref) from native visual + Stage-1B
    geometry + proprio FK, computes explicit robot-base relative vectors
      r_target = p_target^base - p_gripper^base,
      r_ref    = p_target^base - p_ref^base,
    and outputs a learned canonical action residual + query conditioning embedding.
    """

    def __init__(self, cfg: PolicyConfig) -> None:
        super().__init__()
        self.cfg = cfg
        d = cfg.d_model

        # Instruction + gripper-phase query builder for [target, reference] slots
        self.role_queries = nn.Parameter(torch.randn(1, 2, d) * 0.02)  # 0=target, 1=ref
        self.txt_ca = _CrossAttention(d, cfg.num_heads)
        self.txt_q_norm = RMSNorm(d)
        self.phase_proj = nn.Sequential(nn.Linear(2, d), nn.SiLU(), nn.Linear(d, d))

        # Per-view spatial attention & 3D subpixel/uncertainty heads (shared across views for SE(3) symmetry!)
        self.spatial_k_proj = nn.Linear(d, d, bias=False)
        self.spatial_q_proj = nn.Linear(d, d, bias=False)
        self.slot_readout = nn.Sequential(
            RMSNorm(d),
            nn.Linear(d, d),
            nn.SiLU(),
            nn.Linear(d, 5),  # [delta_xyz_cam (3), log_sigma (1), vis_logit (1)]
        )

        # Learned positive per-view depth-scale calibration from native Stage-1B cam tokens + focal ratio
        # (absorbs K1 65deg -> LIBERO 45deg scale ratio cleanly without any GT table oracle!)
        self.depth_scale_head = nn.Sequential(
            RMSNorm(d + 2),
            nn.Linear(d + 2, d // 2),
            nn.SiLU(),
            nn.Linear(d // 2, 1),
        )
        nn.init.normal_(self.depth_scale_head[-1].weight, mean=0.0, std=1e-3)
        nn.init.constant_(self.depth_scale_head[-1].bias, -0.6)  # exp(-0.6) ~ 0.55 initial scale

        # Differentiable SE(3) relative-pose adapter: refines Stage-1B T_{wrist <- agent} using
        # multi-view cam_tokens + raw pose + gravity (ONLY needed in pose-free uncalibrated mode!)
        if not cfg.use_known_extrinsics:
            self.pose_adapter = nn.Sequential(
                RMSNorm(2 * d + 18),
                nn.Linear(2 * d + 18, d),
                nn.SiLU(),
                nn.Linear(d, 9),  # [dR_6d (6), dt_3d (3)]
            )
            # Initialize near exact identity SE(3) residual with live step-0 gradients!
            nn.init.normal_(self.pose_adapter[-1].weight, mean=0.0, std=1e-3)
            with torch.no_grad():
                self.pose_adapter[-1].bias.copy_(torch.tensor([1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0]))
        else:
            self.pose_adapter = None

        # Canonical robot-base contact descriptor (24-D) -> query conditioning & 8-step action chunk residual
        self.canon_to_query = nn.Sequential(nn.Linear(24, d), nn.SiLU(), nn.Linear(d, d))
        # Canonical base-frame action decoder takes [c_canon(24), rot_aa_gripper(3), grip_fingers(2)] = 29-D
        self.canon_action_mlp = nn.Sequential(
            nn.Linear(29, d),
            nn.SiLU(),
            nn.Linear(d, d),
            nn.SiLU(),
            nn.Linear(d, cfg.chunk_size * cfg.action_dim),
        )
        # Uncertainty- and state-aware convex residual gate g in (0, 1)
        self.fusion_gate_mlp = nn.Sequential(
            nn.Linear(24 + d, d // 2),
            nn.SiLU(),
            nn.Linear(d // 2, cfg.action_dim),
        )
        nn.init.normal_(self.fusion_gate_mlp[-1].weight, mean=0.0, std=1e-3)
        nn.init.constant_(self.fusion_gate_mlp[-1].bias, 0.0)  # sigmoid(0) = 0.5 balanced initial blend

    def _estimate_T_base_agent(
        self, batch: Dict[str, torch.Tensor], fc: torch.Tensor
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """Return (T_base_agent_est [B,4,4], T_wrist_agent_pred [B,4,4]) in fp32.

        - If `use_known_extrinsics=True`: returns `batch["T_base_agent"]` directly (exact SE(3)!).
        - Otherwise (PRIMARY pose-free mode): uses Stage-1B-Geom v3's native `rot/trans` between
          `wrist` (view 0) and `agentview` (view 1), refined by `pose_adapter`, composed with known
          proprio wrist FK `T_base_wrist`. ZERO ground-truth `agentview` extrinsics used!
        """
        T_bw = batch["T_base_wrist"].float()
        if self.cfg.use_known_extrinsics:
            T_ba = batch["T_base_agent"].float()
            T_wa = compose_se3(invert_se3(T_bw), T_ba)
            return T_ba, T_wa

        bsz = T_bw.shape[0]
        device = T_bw.device
        # Build raw Stage-1B c2w for view 0 (wrist) and view 1 (agent) from w2c (rot, trans)
        R_w2c = batch["rot"].float()    # [B, 2, 3, 3]
        t_w2c = batch["trans"].float()  # [B, 2, 3]
        c2w = torch.zeros((bsz, 2, 4, 4), device=device, dtype=torch.float32)
        c2w[:, :, :3, :3] = R_w2c.transpose(-1, -2)
        c2w[:, :, :3, 3] = -torch.matmul(R_w2c.transpose(-1, -2), t_w2c.unsqueeze(-1)).squeeze(-1)
        c2w[:, :, 3, 3] = 1.0

        # Raw predicted relative pose from Stage-1B-Geom v3: T_{wrist <- agent} = inv(c2w_wrist) @ c2w_agent
        T_wa_raw = compose_se3(invert_se3(c2w[:, 0]), c2w[:, 1])  # [B, 4, 4]
        grav = batch["gravity"].float()  # [B, 2, 3]

        adapter_in = torch.cat(
            [
                fc[:, 0],
                fc[:, 1],
                T_wa_raw[:, :3, :3].reshape(bsz, 9),
                T_wa_raw[:, :3, 3],
                grav.reshape(bsz, 6),
            ],
            dim=-1,
        )
        delta = self.pose_adapter(adapter_in)  # [B, 9]
        dR = rotation_6d_to_matrix(delta[:, :6])
        dt = delta[:, 6:9]
        T_delta = torch.zeros((bsz, 4, 4), device=device, dtype=torch.float32)
        T_delta[:, :3, :3] = dR
        T_delta[:, :3, 3] = dt
        T_delta[:, 3, 3] = 1.0

        T_wa_pred = compose_se3(T_wa_raw, T_delta)
        T_ba_est = compose_se3(T_bw, T_wa_pred)
        return T_ba_est, T_wa_pred

    def _lift_view_slots(
        self,
        feat_grid: torch.Tensor,  # [B, 64, d]
        z8: torch.Tensor,         # [B, 8, 8]
        K_view: torch.Tensor,     # [B, 3, 3] or [3, 3]
        q_roles: torch.Tensor,    # [B, 2, d] (0=target, 1=ref)
        depth_scale: torch.Tensor,# [B, 1, 1]
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        """Softly attend & lift [target, ref] slots into 3D camera coordinates.

        Returns (p_cam [B, 2, 3], log_sigma [B, 2], vis_logit [B, 2], attn [B, 2, 64]).
        """
        bsz, n_tok, d = feat_grid.shape
        q = self.spatial_q_proj(q_roles)    # [B, 2, d]
        k = self.spatial_k_proj(feat_grid)  # [B, 64, d]
        logits = torch.bmm(q, k.transpose(1, 2)) / math.sqrt(float(d))  # [B, 2, 64]
        attn = F.softmax(logits, dim=-1)  # [B, 2, 64]

        z_scaled = (z8.float() * depth_scale).clamp(min=0.05, max=5.0)
        pts_cam_grid = unproject_grid_to_cam(z_scaled, K_view)  # [B, 64, 3]
        p_cam_coarse = torch.bmm(attn, pts_cam_grid)            # [B, 2, 3]

        pooled_feat = torch.bmm(attn, feat_grid)  # [B, 2, d]
        head_out = self.slot_readout(pooled_feat)  # [B, 2, 5]
        # Bounded subpixel/rim 3D refinement in camera frame (keeps lift anchored to geometry!)
        delta_cam = 0.25 * torch.tanh(head_out[..., :3])
        p_cam = p_cam_coarse + delta_cam
        log_sigma = head_out[..., 3].clamp(-4.0, 1.5)
        vis_logit = head_out[..., 4]
        return p_cam, log_sigma, vis_logit, attn

    def forward(
        self,
        batch: Dict[str, torch.Tensor],
        enc: Dict[str, torch.Tensor],
    ) -> Dict[str, torch.Tensor]:
        bsz = enc["fw"].shape[0]
        proprio = batch["proprio"].float()
        vel = batch["vel"].float()
        p_gripper = proprio[:, :3]
        grip_width = (proprio[:, 6] - proprio[:, 7]).unsqueeze(-1)
        grip_closed = torch.sigmoid((0.055 - grip_width) * 80.0)

        # 1. Instruction + gripper-phase conditioned queries for [target, ref]
        q_base = self.role_queries.expand(bsz, -1, -1) + self.phase_proj(
            torch.cat([grip_width, grip_closed], dim=-1)
        ).unsqueeze(1)
        txt_kv = self.txt_ca.project_kv(enc["ft"])
        q_roles = q_base + self.txt_ca(self.txt_q_norm(q_base), txt_kv, memory_mask=enc["txt_mask"])

        # 2. Learned per-view depth-scale calibration (anchored on Stage-1B cam tokens + focal log)
        log_fx = batch["log_fx_w"].float()  # [B, 2]
        log_fy = batch["log_fy_h"].float()  # [B, 2]
        sc_w_in = torch.cat([enc["fc"][:, 0], log_fx[:, 0:1], log_fy[:, 0:1]], dim=-1)
        sc_a_in = torch.cat([enc["fc"][:, 1], log_fx[:, 1:2], log_fy[:, 1:2]], dim=-1)
        scale_w = torch.exp(self.depth_scale_head(sc_w_in).clamp(-2.5, 1.5)).view(bsz, 1, 1)
        scale_a = torch.exp(self.depth_scale_head(sc_a_in).clamp(-2.5, 1.5)).view(bsz, 1, 1)

        # 3. Softly lift [target, ref] in wrist and agent camera frames
        K_w = batch["K_wrist"].float()
        K_a = batch["K_agent"].float()
        p_w_cam, lsig_w, vis_w, attn_w = self._lift_view_slots(enc["fw"], enc["z8"][:, 0], K_w, q_roles, scale_w)
        p_a_cam, lsig_a, vis_a, attn_a = self._lift_view_slots(enc["fa"], enc["z8"][:, 1], K_a, q_roles, scale_a)

        # 4. Transform BOTH views into canonical robot-base frame (robot/gravity axes ONLY!)
        T_bw = batch["T_base_wrist"].float()
        T_ba_est, T_wa_pred = self._estimate_T_base_agent(batch, enc["fc"])
        p_w_base = cam_to_base_points(p_w_cam, T_bw)       # [B, 2, 3]
        p_a_base = cam_to_base_points(p_a_cam, T_ba_est)   # [B, 2, 3]

        # 5. Scalar precision-weighted multi-view fusion in robot-base frame (exact affine sum(w)=1 -> SE(3)-equivariant!)
        prec_w = torch.sigmoid(vis_w) / (torch.exp(2.0 * lsig_w) + 1e-4)  # [B, 2]
        prec_a = torch.sigmoid(vis_a) / (torch.exp(2.0 * lsig_a) + 1e-4)  # [B, 2]
        prec_w_safe = prec_w + 1e-6
        prec_a_safe = prec_a + 1e-6
        prec_tot = prec_w_safe + prec_a_safe
        w_w = (prec_w_safe / prec_tot).unsqueeze(-1)
        w_a = (prec_a_safe / prec_tot).unsqueeze(-1)
        p_fused_base = w_w * p_w_base + w_a * p_a_base
        log_sigma_fused = -0.5 * torch.log(prec_tot)
        conf_fused = 1.0 - (1.0 - torch.sigmoid(vis_w)) * (1.0 - torch.sigmoid(vis_a))

        p_target_base = p_fused_base[:, 0]      # [B, 3]
        p_ref_base = p_fused_base[:, 1]         # [B, 3]

        # 6. Build strictly camera-invariant canonical contact descriptor (`r_target`, `r_ref`, `v_rel`, uncertainty)
        canon_desc, r_target, r_ref = compute_canonical_contact_descriptor(
            p_target_base=p_target_base,
            p_ref_base=p_ref_base,
            log_sigma_target=log_sigma_fused[:, 0],
            conf_target=conf_fused[:, 0],
            log_sigma_ref=log_sigma_fused[:, 1],
            conf_ref=conf_fused[:, 1],
            p_gripper_base=p_gripper,
            v_gripper_base=vel,
            gripper_width=grip_width,
        )

        # 7. Canonical base-frame action chunk prediction & query conditioning embedding
        canon_act_in = torch.cat([canon_desc, proprio[:, 3:6], proprio[:, 6:8]], dim=-1)  # [B, 29]
        a_canon = self.canon_action_mlp(canon_act_in).view(bsz, self.cfg.chunk_size, self.cfg.action_dim)
        canon_q_emb = self.canon_to_query(canon_desc)  # [B, d]

        return {
            "p_target_base": p_target_base,
            "p_ref_base": p_ref_base,
            "p_target_agent_base": p_a_base[:, 0],
            "p_target_wrist_base": p_w_base[:, 0],
            "log_sigma_target": log_sigma_fused[:, 0],
            "log_sigma_ref": log_sigma_fused[:, 1],
            "T_base_agent_est": T_ba_est,
            "T_wrist_agent_pred": T_wa_pred,
            "r_target": r_target,
            "r_ref": r_ref,
            "canon_desc": canon_desc,
            "canon_q_emb": canon_q_emb,
            "a_canon": a_canon,
            "attn_agent": attn_a,
            "attn_wrist": attn_w,
        }


class CanonicalContactVLA(nn.Module):
    """Equal-budget QwenOFT policy with Canonical Robot-Frame Object/Contact Action Conditioning (`V1`)."""

    def __init__(self, cfg: PolicyConfig) -> None:
        super().__init__()
        self.cfg = cfg
        d = cfg.d_model
        self.encoder = _SharedMultiModalEncoder(cfg)
        self.proprio_proj = nn.Sequential(nn.Linear(cfg.proprio_dim, d), nn.SiLU(), nn.Linear(d, d))
        self.action_queries = nn.Parameter(torch.randn(1, cfg.chunk_size, d) * 0.02)

        hid = int(d * cfg.ffn_mult_v1)
        self.q_norm1 = RMSNorm(d)
        self.ca1 = _CrossAttention(d, cfg.num_heads)
        self.ffn1 = nn.Sequential(RMSNorm(d), nn.Linear(d, hid), nn.SiLU(), nn.Linear(hid, d))

        self.q_norm2 = RMSNorm(d)
        self.ca2 = _CrossAttention(d, cfg.num_heads)
        self.ffn2 = nn.Sequential(RMSNorm(d), nn.Linear(d, hid), nn.SiLU(), nn.Linear(hid, d))

        self.out_norm = RMSNorm(d)
        self.action_mean_head = nn.Linear(d, cfg.action_dim)
        self.action_log_std_head = nn.Linear(d, cfg.action_dim)
        nn.init.constant_(self.action_log_std_head.bias, -1.0)

        self.contact = CanonicalContactModule(cfg)

    def forward(self, batch: Dict[str, torch.Tensor]) -> Dict[str, torch.Tensor]:
        enc = self.encoder(batch)
        c_out = self.contact(batch, enc)

        mem = enc["memory"]
        mem_mask = enc["memory_mask"]
        bsz = mem.shape[0]
        prop = torch.cat([batch["proprio"].float(), batch["vel"].float()], dim=-1)

        # Condition QwenOFT action queries on proprio + canonical robot-base contact embedding
        q = (
            self.action_queries.expand(bsz, -1, -1)
            + self.proprio_proj(prop).unsqueeze(1)
            + c_out["canon_q_emb"].unsqueeze(1)
        )

        kv1 = self.ca1.project_kv(mem)
        h = q + self.ca1(self.q_norm1(q), kv1, memory_mask=mem_mask)
        h = h + self.ffn1(h)

        kv2 = self.ca2.project_kv(mem)
        h = h + self.ca2(self.q_norm2(h), kv2, memory_mask=mem_mask)
        h = h + self.ffn2(h)

        h = self.out_norm(h)
        a_vlm = self.action_mean_head(h)
        log_std = self.action_log_std_head(h).clamp(-4.0, 1.0)

        # Learned uncertainty-modulated residual fusion: a_pred = a_vlm + g * (a_canon - a_vlm)
        c_exp = c_out["canon_desc"].unsqueeze(1).expand(-1, self.cfg.chunk_size, -1)
        gate = torch.sigmoid(self.contact.fusion_gate_mlp(torch.cat([c_exp, h], dim=-1)))
        a_pred = a_vlm + gate * (c_out["a_canon"] - a_vlm)

        out = dict(c_out)
        out["actions_mean"] = a_pred
        out["actions_vlm"] = a_vlm
        out["actions_log_std"] = log_std
        out["fusion_gate_mean"] = gate.mean()
        return out


# ---------------------------------------------------------------------------
# Exact QwenOFT Action Loss + Canonical Contact & Paired-Viewpoint Losses
# ---------------------------------------------------------------------------


def qwen_oft_action_loss(
    actions_mean: torch.Tensor, actions_log_std: torch.Tensor, actions_gt: torch.Tensor
) -> torch.Tensor:
    """Exact QwenOFTHead loss from spatial_v2/vla_expert.py: SmoothL1 + 0.1 * heteroscedastic NLL."""
    mean = actions_mean.float()
    log_std = actions_log_std.float()
    target = actions_gt.float()
    l_l1 = F.smooth_l1_loss(mean, target, beta=0.1)
    inv_var = torch.exp(-2.0 * log_std)
    l_nll = 0.5 * ((target - mean).pow(2) * inv_var + 2.0 * log_std).mean()
    return l_l1 + 0.1 * l_nll


def canonical_contact_aux_loss(
    out: Dict[str, torch.Tensor],
    p_target_gt: torch.Tensor,
    p_ref_gt: torch.Tensor,
    T_base_agent_gt: Optional[torch.Tensor] = None,
    use_pose_sup: bool = True,
) -> Tuple[torch.Tensor, Dict[str, float]]:
    """Training-only offline 3D contact, reference, uncertainty, and SE(3) pose supervision."""
    pt_gt = p_target_gt.float()
    pr_gt = p_ref_gt.float()

    # Main fused target & reference 3D contact position loss + heteroscedastic uncertainty NLL
    e_tgt = F.smooth_l1_loss(out["p_target_base"].float(), pt_gt, beta=0.05)
    e_ref = F.smooth_l1_loss(out["p_ref_base"].float(), pr_gt, beta=0.05)

    # Also supervise per-view lifts directly so agentview + wrist both learn clean 3D lifting!
    e_tgt_a = F.smooth_l1_loss(out["p_target_agent_base"].float(), pt_gt, beta=0.05)
    e_tgt_w = F.smooth_l1_loss(out["p_target_wrist_base"].float(), pt_gt, beta=0.05)

    # Heteroscedastic uncertainty calibration on fused 3D target & reference error
    sq_t = (out["p_target_base"].float() - pt_gt).pow(2).mean(dim=-1)
    ls_t = out["log_sigma_target"].float()
    nll_t = 0.5 * (sq_t * torch.exp(-2.0 * ls_t) + 2.0 * ls_t).mean()

    sq_r = (out["p_ref_base"].float() - pr_gt).pow(2).mean(dim=-1)
    ls_r = out["log_sigma_ref"].float()
    nll_r = 0.5 * (sq_r * torch.exp(-2.0 * ls_r) + 2.0 * ls_r).mean()

    # Auxiliary canonical branch action supervision is handled via main loss; keep aux pure geometry
    loss_contact = 2.0 * e_tgt + 1.0 * e_ref + 0.5 * e_tgt_a + 0.5 * e_tgt_w + 0.05 * (nll_t + nll_r)

    loss_pose = torch.tensor(0.0, device=pt_gt.device)
    if use_pose_sup and T_base_agent_gt is not None:
        T_est = out["T_base_agent_est"].float()
        T_gt = T_base_agent_gt.float()
        loss_R = F.smooth_l1_loss(T_est[:, :3, :3], T_gt[:, :3, :3], beta=0.1)
        loss_t = F.smooth_l1_loss(T_est[:, :3, 3], T_gt[:, :3, 3], beta=0.05)
        loss_pose = loss_R + 2.0 * loss_t

    total = loss_contact + 0.5 * loss_pose
    stats = {
        "l_tgt_cm": float((out["p_target_base"].float() - pt_gt).norm(dim=-1).mean().item() * 100.0),
        "l_ref_cm": float((out["p_ref_base"].float() - pr_gt).norm(dim=-1).mean().item() * 100.0),
        "l_pose": float(loss_pose.item()),
    }
    return total, stats


def count_trainable_params(model: nn.Module) -> int:
    return sum(p.numel() for p in model.parameters() if p.requires_grad)
