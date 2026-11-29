"""Shared native navigation head (`FactorizedNavActionHead`) for Spatial-V2 v1.0.

Implements `bs4_spatial_v2_v1_codex.md` Part 2 Priority 1–2 cleanly:
  - Factorized STOP / movement policy:
        p(STOP) = sigmoid(s),
        p(a != STOP) = (1 - sigmoid(s)) * softmax(m)_a,
    with joint log-probabilities emitted on `ActionDistributionOutput.nav_logits` for exact
    drop-in compatibility with existing rollout and evaluation harnesses.
  - Optional differentiable native spatial conditioning from:
      1. Local polar free-space grid softly accumulated from native metric depth `z_final` (no oracle!),
      2. Structured entity slot cross-attention, and
      3. Predicted polar subgoal `[sin(theta), cos(theta), log1p(r)]` fed into movement decoding.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

from .config import NavV1Config, VLAActionHeadConfig
from .epi_adapter import RMSNorm
from .vla_expert import ActionDistributionOutput, _CrossAttention


def build_differentiable_polar_freespace_grid(
    pmap_cam: torch.Tensor,
    n_angles: int = 24,
    n_ranges: int = 8,
    max_range_m: float = 5.0,
) -> torch.Tensor:
    """Softly accumulate camera-frame 3D points `[B, H, W, 3]` into a `[B, n_angles, n_ranges, 4]` grid.

    Channels: `[occupied_density, free_ray_evidence, min_height_norm, confidence]` — strictly derived
    from native predicted depth/pointmap (zero simulator GT depth or collision oracle!).
    """
    pts = pmap_cam.float()
    bsz = pts.shape[0]
    pts_flat = pts.reshape(bsz, -1, 3)
    x = pts_flat[..., 0]
    y = pts_flat[..., 1]
    z = pts_flat[..., 2].clamp(min=0.05)

    horiz_r = torch.sqrt(x * x + z * z + 1e-6).clamp(max=max_range_m)
    bearing = torch.atan2(x, z)  # [-pi, pi], forward = 0

    ang_centers = torch.linspace(-0.5 * math.pi, 0.5 * math.pi, n_angles, device=pts.device, dtype=torch.float32)
    rng_centers = torch.linspace(0.25, max_range_m, n_ranges, device=pts.device, dtype=torch.float32)

    ang_step = math.pi / float(max(n_angles - 1, 1))
    rng_step = (max_range_m - 0.25) / float(max(n_ranges - 1, 1))

    w_ang = torch.exp(-0.5 * ((bearing.unsqueeze(-1) - ang_centers[None, None, :]) / max(ang_step, 1e-3)) ** 2)
    w_rng = torch.exp(-0.5 * ((horiz_r.unsqueeze(-1) - rng_centers[None, None, :]) / max(rng_step, 1e-3)) ** 2)
    # Soft free-space evidence along ray strictly closer than observed surface depth
    w_free = torch.sigmoid((horiz_r.unsqueeze(-1) - rng_centers[None, None, :] - 0.15) / 0.15)

    # Obstacle height band (exclude floor/ceiling in camera frame where +Y is down or +Z is forward)
    is_obs = (y.abs() < 1.2).float()
    n_pts = float(max(pts_flat.shape[1], 1))

    occ = torch.einsum("bna,bnr,bn->bar", w_ang, w_rng, is_obs) / n_pts
    free = torch.einsum("bna,bnr->bar", w_ang, w_free) / n_pts
    height_ev = torch.einsum("bna,bnr,bn->bar", w_ang, w_rng, y.clamp(-2.0, 2.0) / 2.0) / n_pts
    conf = torch.einsum("bna,bnr->bar", w_ang, w_rng) / n_pts

    return torch.stack([occ, free, height_ev, conf], dim=-1)


class FactorizedNavActionHead(nn.Module):
    """Shared Spatial-V2 v1.0 factorized STOP + geometry-conditioned navigation head."""

    def __init__(
        self,
        cfg: VLAActionHeadConfig,
        lm_hidden_size: int,
        nav_cfg: Optional[NavV1Config] = None,
        slot_dim: int = 256,
    ) -> None:
        super().__init__()
        self.cfg = cfg
        self.nav_cfg = nav_cfg if nav_cfg is not None else NavV1Config(factorized_stop=True)
        d = int(cfg.d_model)
        n_actions = max(int(cfg.nav_num_actions), 2)
        self.n_move_actions = n_actions - 1  # action 0 = STOP, actions 1..A-1 = movement primitives

        self.tap_projs = nn.ModuleDict(
            {
                str(l): nn.Sequential(RMSNorm(lm_hidden_size), nn.Linear(lm_hidden_size, d, bias=False))
                for l in cfg.tap_layers
            }
        )
        self.tap_ids = nn.ParameterDict({str(l): nn.Parameter(torch.zeros(1, 1, d)) for l in cfg.tap_layers})
        self.mem_norm = RMSNorm(d)
        self.nav_query = nn.Parameter(torch.randn(1, 1, d) * 0.02)
        self.cross_attn = _CrossAttention(d, cfg.num_heads)
        self.q_norm = RMSNorm(d)
        self.ffn = nn.Sequential(RMSNorm(d), nn.Linear(d, d * 2), nn.SiLU(), nn.Linear(d * 2, d))
        self.out_norm = RMSNorm(d)

        if self.nav_cfg.native_spatial_conditioning:
            self.freespace_enc = nn.Sequential(
                nn.Conv2d(4, 32, kernel_size=3, padding=1),
                nn.SiLU(),
                nn.AdaptiveAvgPool2d((4, 2)),
                nn.Flatten(1),
                nn.Linear(32 * 8, d),
            )
            self.slot_proj = nn.Linear(slot_dim, d, bias=False)
            self.slot_attn = _CrossAttention(d, cfg.num_heads)
            self.spatial_gate = nn.Parameter(torch.zeros(1))
        else:
            self.freespace_enc = None
            self.slot_proj = None
            self.slot_attn = None
            self.spatial_gate = None

        self.polar_subgoal_head = nn.Linear(d, 3)  # [sin(theta), cos(theta), log1p(r)]
        self.subgoal_to_move = nn.Linear(3, d)
        self.stop_head = nn.Linear(d, 1)
        self.move_head = nn.Linear(d, self.n_move_actions)

    def forward(
        self,
        backbone_taps: Dict[int, torch.Tensor],
        memory_mask: Optional[torch.Tensor] = None,
        detach_backbone: Optional[bool] = None,
        pmap_cam_latest: Optional[torch.Tensor] = None,
        slot_tokens: Optional[torch.Tensor] = None,
    ) -> ActionDistributionOutput:
        do_detach = self.cfg.detach_backbone if detach_backbone is None else detach_backbone
        parts: List[torch.Tensor] = []
        for l_str, proj in self.tap_projs.items():
            lid = int(l_str)
            if lid not in backbone_taps:
                continue
            feat = backbone_taps[lid].detach() if do_detach else backbone_taps[lid]
            if feat.ndim > 3:
                feat = feat.reshape(feat.shape[0], -1, feat.shape[-1])
            parts.append(proj(feat) + self.tap_ids[l_str].to(feat.dtype))
        if not parts:
            raise ValueError("FactorizedNavActionHead requires at least one matching backbone tap.")

        memory = self.mem_norm(torch.cat(parts, dim=1))
        bsz = memory.shape[0]
        q = self.nav_query.to(memory.dtype).expand(bsz, -1, -1)
        kv = self.cross_attn.project_kv(memory)
        h = q + self.cross_attn(self.q_norm(q), kv, memory_mask=memory_mask)

        if self.nav_cfg.native_spatial_conditioning and self.spatial_gate is not None:
            gate = torch.tanh(self.spatial_gate.to(h.dtype))
            sp_delta = torch.zeros_like(h)
            if pmap_cam_latest is not None and self.freespace_enc is not None:
                fs_grid = build_differentiable_polar_freespace_grid(pmap_cam_latest)  # [B, 24, 8, 4]
                fs_emb = self.freespace_enc(fs_grid.permute(0, 3, 1, 2).to(h.dtype)).unsqueeze(1)
                sp_delta = sp_delta + fs_emb
            if slot_tokens is not None and self.slot_proj is not None and self.slot_attn is not None:
                s_mem = self.slot_proj(slot_tokens.to(h.dtype))
                s_kv = self.slot_attn.project_kv(s_mem)
                sp_delta = sp_delta + self.slot_attn(h, s_kv)
            h = h + gate * sp_delta

        h = self.out_norm(h + self.ffn(h)).squeeze(1)

        polar_subgoal = self.polar_subgoal_head(h)
        h_move = h + F.silu(self.subgoal_to_move(polar_subgoal))

        stop_logit = self.stop_head(h).float()          # [B, 1]
        move_logits = self.move_head(h_move).float()    # [B, A-1]

        # Exact factorized log-probabilities: log p(STOP) = log_sigmoid(s), log p(m_a) = log_sigmoid(-s) + log_softmax(m)_a
        log_p_stop = F.logsigmoid(stop_logit)
        log_p_move = F.logsigmoid(-stop_logit) + F.log_softmax(move_logits, dim=-1)
        combined_log_probs = torch.cat([log_p_stop, log_p_move], dim=-1).to(h.dtype)

        return ActionDistributionOutput(
            mode="nav_head",
            nav_logits=combined_log_probs,
            nav_polar_subgoal=polar_subgoal,
        )

    def compute_loss(
        self,
        nav_action_gt: torch.Tensor,
        backbone_taps: Dict[int, torch.Tensor],
        polar_subgoal_gt: Optional[torch.Tensor] = None,
        memory_mask: Optional[torch.Tensor] = None,
        detach_backbone: Optional[bool] = None,
        pmap_cam_latest: Optional[torch.Tensor] = None,
        slot_tokens: Optional[torch.Tensor] = None,
    ) -> Tuple[torch.Tensor, ActionDistributionOutput]:
        dist_out = self.forward(
            backbone_taps=backbone_taps,
            memory_mask=memory_mask,
            detach_backbone=detach_backbone,
            pmap_cam_latest=pmap_cam_latest,
            slot_tokens=slot_tokens,
        )
        assert dist_out.nav_logits is not None and dist_out.nav_polar_subgoal is not None
        # Factorized NLL = BCE(STOP) + 1[y != STOP] * CE(move) (exact equivalence to NLL on factorized log-probs!)
        loss = F.nll_loss(dist_out.nav_logits.float(), nav_action_gt.long())
        if polar_subgoal_gt is not None:
            loss = loss + 0.25 * F.smooth_l1_loss(dist_out.nav_polar_subgoal.float(), polar_subgoal_gt.float())
        return loss, dist_out
