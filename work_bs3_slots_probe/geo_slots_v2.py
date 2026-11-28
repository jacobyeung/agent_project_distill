"""Astra BS3 GeoControlSlotsV2: High-Res Pre-Box Relational Slots + SE(3) Transported Beliefs.

Drop-in upgrade over `spatial_v2/native_slots.py::GeoControlSlots` preserving the exact K=32
interface (slot 0 = camera/scale, slots 1..31 = entities/regions, 28x28 differentiable
`F.grid_sample` masklets, zero `.detach()`, strict streaming causality).

Fixes both Astra BS3 defects:
  1. Pre-box High-Res RGB Pyramid + Background-Aware Pixel-to-Slot Competition + 2-Round
     Instruction-Conditioned Relational Refinement:
     - Stride-2/4 RGB pyramid enters full-frame pixel-to-slot competition BEFORE `box_head`
       so <1% micro-objects directly guide their own initial crop.
     - Explicit background channel in pixel-to-slot softmax pushes empty frames to background.
     - 2 fixed rounds of SE(3)-invariant instruction-conditioned relational refinement over
       slots resolve identical-category distractors ("closest to", "left of", "between").
  2. SE(3) Structured Slots + Transported Belief + Cross-View Soft Matching:
     - Strict separation between SE(3)-invariant scalar channels (`inv_scalars`) and
       SE(3)-equivariant vector/tensor channels (`pos_3d -> R x + t`, `vel_3d -> R v`,
       full SPD `cov_3x3 -> R Sigma R^T`).
     - Cross-view and streaming updates transport beliefs into the active reference frame and
       soft-match observations to persistent slots via appearance + Mahalanobis geometric
       likelihood + explicit unmatched / occluded / observed-empty channel, then apply exact
       SE(3)-equivariant precision-weighted Gaussian fusion.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

from spatial_v2.config import GeoControlSlotsConfig
from spatial_v2.epi_adapter import RMSNorm
from spatial_v2.native_depth import NativeGeometryOutput
from spatial_v2.native_slots import (
    GatedSlotCrossAttention,
    GeoControlSlotsOutput,
    GeoSlotStreamState,
    build_differentiable_box_grid,
)


# ---------------------------------------------------------------------------
# Exact fp32 3x3 SPD algebra (closed-form adjugate, SE(3)-equivariant, zero cuSOLVER sync)
# ---------------------------------------------------------------------------


def sym3_regularize(M: torch.Tensor, eps: float = 1e-3) -> torch.Tensor:
    """Symmetrize a [..., 3, 3] matrix in fp32 and add isotropic eps * I_3."""
    Mf = M.float()
    Ms = 0.5 * (Mf + Mf.transpose(-1, -2))
    eye = torch.eye(3, device=Ms.device, dtype=torch.float32)
    return Ms + eps * eye


def sym3_det(M: torch.Tensor) -> torch.Tensor:
    """Exact determinant of a [..., 3, 3] matrix in fp32."""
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


def sym3_inv_and_logdet(M: torch.Tensor, eps: float = 1e-3) -> Tuple[torch.Tensor, torch.Tensor]:
    """Closed-form inverse and log-determinant of [..., 3, 3] SPD matrix (fp64 internal, fp32 out).

    Exact SE(3) properties:
      - inv(R M R^T) = R inv(M) R^T
      - logdet(R M R^T) = logdet(M)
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


def cov3_se3_invariants(cov_3x3: torch.Tensor, eps: float = 1e-4) -> torch.Tensor:
    """Smooth, strictly SE(3)-invariant scalar summary of [..., 3, 3] SPD covariance.

    Returns [..., 4]: [log(tr(S)), log(tr(S^2)), log(det(S)), sqrt(tr(S)/3)].
    All 4 features are exact invariants under S -> R S R^T and smooth everywhere (no
    degenerate-eigenvalue gradient singularities).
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


def transform_se3_state(
    pos_3d: torch.Tensor,
    vel_3d: torch.Tensor,
    cov_3x3: torch.Tensor,
    T: torch.Tensor,
    world_disp_4d: Optional[torch.Tensor] = None,
    valid_mask: Optional[torch.Tensor] = None,
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, Optional[torch.Tensor], torch.Tensor]:
    """Apply rigid SE(3) transform T=[B, 4, 4] to (pos, vel, cov_3x3[, disp4d]).

    Exact transformation laws:
      - pos'  = R pos + t
      - vel'  = R vel
      - cov'  = R cov R^T
      - disp' = R disp
    """
    bsz = pos_3d.shape[0]
    device = pos_3d.device
    Tf = T.float()
    finite_T = torch.isfinite(Tf).all(dim=(-2, -1))
    valid = finite_T if valid_mask is None else (valid_mask.bool().view(bsz) & finite_T)

    eye4 = torch.eye(4, device=device, dtype=torch.float32).unsqueeze(0).expand(bsz, 4, 4)
    T_safe = torch.where(valid[:, None, None], Tf, eye4)
    R = T_safe[:, :3, :3]  # [B, 3, 3]
    t = T_safe[:, :3, 3]   # [B, 3]

    pos_t = torch.einsum("bij,b...j->b...i", R, pos_3d.float()) + t.view(bsz, *([1] * (pos_3d.ndim - 2)), 3)
    vel_t = torch.einsum("bij,b...j->b...i", R, vel_3d.float())
    cov_t = torch.einsum("bij,b...jk,blk->b...il", R, cov_3x3.float(), R)
    cov_t = 0.5 * (cov_t + cov_t.transpose(-1, -2))

    disp_t = None
    if world_disp_4d is not None:
        disp_t = torch.einsum("bij,b...j->b...i", R, world_disp_4d.float())

    v_pos = valid.view(bsz, *([1] * (pos_3d.ndim - 1)))
    v_cov = valid.view(bsz, *([1] * (cov_3x3.ndim - 1)))
    pos_out = torch.where(v_pos, pos_t, pos_3d.float())
    vel_out = torch.where(v_pos, vel_t, vel_3d.float())
    cov_out = torch.where(v_cov, cov_t, cov_3x3.float())
    if disp_t is not None and world_disp_4d is not None:
        v_disp = valid.view(bsz, *([1] * (world_disp_4d.ndim - 1)))
        disp_out = torch.where(v_disp, disp_t, world_disp_4d.float())
    else:
        disp_out = None
    return pos_out, vel_out, cov_out, disp_out, valid


# ---------------------------------------------------------------------------
# Structured State & Output Dataclasses (subclassing G0 dataclasses for drop-in parity)
# ---------------------------------------------------------------------------


@dataclass
class GeoSlotStreamStateV2(GeoSlotStreamState):
    """SE(3)-structured transported belief state across streaming windows."""

    inv_scalars: Optional[torch.Tensor] = None       # [B, 31, slot_dim] SE(3)-invariant
    pos_3d: Optional[torch.Tensor] = None            # [B, 31, 3] transforms as R x + t
    vel_3d: Optional[torch.Tensor] = None            # [B, 31, 3] transforms as R v
    cov_3x3: Optional[torch.Tensor] = None           # [B, 31, 3, 3] SPD transforms as R S R^T
    presence_belief: Optional[torch.Tensor] = None   # [B, 31] in [0, 1]
    disp4d: Optional[torch.Tensor] = None            # [B, 31, H_flow, 3] transforms as R d
    rot_flow: Optional[torch.Tensor] = None          # [B, 31, H_flow] SE(3)-invariant
    p_stat: Optional[torch.Tensor] = None            # [B, 31] SE(3)-invariant

    def detach_state(self) -> "GeoSlotStreamStateV2":
        return GeoSlotStreamStateV2(
            slot_tokens=self.slot_tokens.detach(),
            slot_conf=self.slot_conf.detach(),
            step_count=self.step_count,
            inv_scalars=None if self.inv_scalars is None else self.inv_scalars.detach(),
            pos_3d=None if self.pos_3d is None else self.pos_3d.detach(),
            vel_3d=None if self.vel_3d is None else self.vel_3d.detach(),
            cov_3x3=None if self.cov_3x3 is None else self.cov_3x3.detach(),
            presence_belief=None if self.presence_belief is None else self.presence_belief.detach(),
            disp4d=None if self.disp4d is None else self.disp4d.detach(),
            rot_flow=None if self.rot_flow is None else self.rot_flow.detach(),
            p_stat=None if self.p_stat is None else self.p_stat.detach(),
        )


@dataclass
class GeoControlSlotsV2Output(GeoControlSlotsOutput):
    """Drop-in superset of `GeoControlSlotsOutput` exposing SE(3) structured fields & relations."""

    inv_scalars: torch.Tensor = None                 # [B, 31, slot_dim] strictly SE(3)-invariant
    pos_3d: torch.Tensor = None                      # [B, 31, 3] transforms as R x + t
    vel_3d: torch.Tensor = None                      # [B, 31, 3] transforms as R v
    cov_3x3: torch.Tensor = None                     # [B, 31, 3, 3] SPD transforms as R S R^T
    pos_3d_per_view: torch.Tensor = None             # [B, N, 31, 3] per-view observed 3D centers
    cov_3x3_per_view: torch.Tensor = None            # [B, N, 31, 3, 3] per-view SPD covariances
    inv_scalars_per_view: torch.Tensor = None        # [B, N, 31, slot_dim] per-view invariant scalars
    bg_assign_prob: torch.Tensor = None              # [B, N, H_s, W_s] pixel-to-background prob
    slot_assign_prob: torch.Tensor = None            # [B, N, 31, H_s, W_s] pixel-to-slot prob
    slot_peak_prob: torch.Tensor = None              # [B, N, 31] max pixel assignment prob per slot
    target_logits: torch.Tensor = None               # [B, 31] instruction-conditioned target logits
    target_weights: torch.Tensor = None              # [B, 31] soft target selection distribution
    target_present_logit: torch.Tensor = None        # [B] instructed-target present vs empty logit
    cross_view_match_weights: torch.Tensor = None    # [B, N, 31, 32] obs->persistent + unmatched
    obs_state_probs: torch.Tensor = None             # [B, N, 31, 3] [visible, occluded, empty]


# ---------------------------------------------------------------------------
# Module 1: Stride-2/4 High-Res RGB Pyramid (feeds BOTH pre-box competition & 28x28 masklets)
# ---------------------------------------------------------------------------


class HighResRGBPyramid(nn.Module):
    """Two-scale shallow RGB pyramid preserving <1% micro-object edges BEFORE `box_head`.

    Produces:
      - `f_s2`: [B, N, out_dim, H/2, W/2] for differentiable 28x28 masklet `grid_sample`.
      - `f_s4`: [B, N, out_dim, H/4, W/4] fusing strided conv + max-pool skip from `f_s2` so
        tiny high-contrast objects (e.g. <1% area) are never washed out before box proposals.
    """

    def __init__(self, out_dim: int = 64) -> None:
        super().__init__()
        mid = max(out_dim // 2, 16)
        self.stem_s2 = nn.Sequential(
            nn.Conv2d(3, mid, kernel_size=3, stride=2, padding=1),
            nn.GroupNorm(min(8, mid), mid),
            nn.SiLU(),
            nn.Conv2d(mid, out_dim, kernel_size=3, stride=1, padding=1),
            nn.GroupNorm(min(8, out_dim), out_dim),
            nn.SiLU(),
        )
        self.down_s4_conv = nn.Sequential(
            nn.Conv2d(out_dim, out_dim, kernel_size=3, stride=2, padding=1),
            nn.GroupNorm(min(8, out_dim), out_dim),
            nn.SiLU(),
        )
        self.fuse_s4 = nn.Sequential(
            nn.Conv2d(out_dim * 2, out_dim, kernel_size=1),
            nn.GroupNorm(min(8, out_dim), out_dim),
            nn.SiLU(),
        )

    def forward(self, rgb: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
        bsz, n_views, c, h, w = rgb.shape
        x = rgb.reshape(bsz * n_views, c, h, w).float()
        f_s2 = self.stem_s2(x)  # [B*N, C, H/2, W/2]
        f_s4_c = self.down_s4_conv(f_s2)
        f_s4_m = F.adaptive_max_pool2d(f_s2, output_size=(f_s4_c.shape[-2], f_s4_c.shape[-1]))
        f_s4 = self.fuse_s4(torch.cat([f_s4_c, f_s4_m], dim=1))
        return (
            f_s2.reshape(bsz, n_views, f_s2.shape[1], f_s2.shape[2], f_s2.shape[3]),
            f_s4.reshape(bsz, n_views, f_s4.shape[1], f_s4.shape[2], f_s4.shape[3]),
        )


# ---------------------------------------------------------------------------
# Module 2: Pre-Box Background-Aware Pixel-to-Slot Competition
# ---------------------------------------------------------------------------


class BackgroundAwareSlotCompetition(nn.Module):
    """Soft pixel-to-slot competition with an explicit background channel over the stride-4 map.

    Every high-res pixel competes across (31 entity slots + 1 background slot) via softmax over
    slots. Empty frames route pixels to the background slot; identical-category distractors claim
    distinct spatial basins into distinct slots instead of collapsing into one mean crop.
    """

    def __init__(
        self,
        slot_dim: int,
        num_entities: int = 31,
        num_iters: int = 2,
    ) -> None:
        super().__init__()
        self.slot_dim = int(slot_dim)
        self.num_entities = int(num_entities)
        self.num_iters = int(num_iters)
        self.scale = 1.0 / math.sqrt(float(self.slot_dim))

        # Learned explicit background slot query + log(K_ent) prior balancing 1 bg vs 31 entities
        self.bg_slot_query = nn.Parameter(torch.randn(1, 1, self.slot_dim) * 0.02)
        self.bg_logit_bias = nn.Parameter(torch.tensor(math.log(float(self.num_entities))))

        # 2D image-space spatial anchor grid for the K_ent entity slots (strictly SE(3)-invariant!)
        # Prevents 31 slots from collapsing to (0.5, 0.5) so micro-objects & identical distractors
        # naturally occupy distinct local receptive fields from step 0.
        grid_pts = []
        nx, ny = 6, 5
        for iy in range(ny):
            for ix in range(nx):
                grid_pts.append([(ix + 0.5) / nx, (iy + 0.5) / ny])
        grid_pts.append([0.5, 0.5])  # 31st slot at frame center
        init_anchors = torch.tensor(grid_pts[: self.num_entities], dtype=torch.float32)
        self.slot_anchor_uv = nn.Parameter(init_anchors)  # [K_ent, 2]
        self.log_spatial_sigma = nn.Parameter(torch.tensor(math.log(0.16)))
        self.spatial_prior_scale = nn.Parameter(torch.tensor(1.5))

        self.norm_pix = RMSNorm(self.slot_dim)
        self.norm_slot = RMSNorm(self.slot_dim)
        self.to_k = nn.Linear(self.slot_dim, self.slot_dim, bias=False)
        self.to_v = nn.Linear(self.slot_dim, self.slot_dim, bias=False)
        self.to_q = nn.Linear(self.slot_dim, self.slot_dim, bias=False)

        self.gru = nn.GRUCell(self.slot_dim, self.slot_dim)
        self.mlp = nn.Sequential(
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, self.slot_dim * 2),
            nn.GELU(),
            nn.Linear(self.slot_dim * 2, self.slot_dim),
        )

    def forward(
        self,
        q_ent: torch.Tensor,     # [BN, K_ent, D]
        x_pix: torch.Tensor,     # [BN, L, D]
        hw: Tuple[int, int],
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        """Run `num_iters` rounds of background-aware pixel-to-slot competition.

        Returns:
          - `slots_ent`: `[BN, K_ent, D]` updated entity slots
          - `slot_assign_prob`: `[BN, K_ent, H_s, W_s]` per-pixel entity assignment probabilities
          - `bg_assign_prob`: `[BN, H_s, W_s]` per-pixel background assignment probabilities
        """
        bn, n_pix, dim = x_pix.shape
        h_s, w_s = hw
        k_ent = self.num_entities

        # Strictly SE(3)-invariant 2D image-space Gaussian affinity prior [1, L, K_ent]
        lin_y = torch.linspace(0.5 / h_s, 1.0 - 0.5 / h_s, h_s, device=x_pix.device, dtype=torch.float32)
        lin_x = torch.linspace(0.5 / w_s, 1.0 - 0.5 / w_s, w_s, device=x_pix.device, dtype=torch.float32)
        gy, gx = torch.meshgrid(lin_y, lin_x, indexing="ij")
        uv_flat = torch.stack([gx, gy], dim=-1).reshape(n_pix, 2)  # [L, 2]
        anchors = self.slot_anchor_uv.float().clamp(0.02, 0.98)    # [K_ent, 2]
        dist_sq = ((uv_flat.unsqueeze(1) - anchors.unsqueeze(0)) ** 2).sum(dim=-1)  # [L, K_ent]
        sigma = torch.exp(self.log_spatial_sigma.clamp(math.log(0.04), math.log(0.6)))
        spatial_bias = (-0.5 * dist_sq / (sigma * sigma)).clamp(min=-12.0) * F.softplus(self.spatial_prior_scale)
        spatial_bias = spatial_bias.unsqueeze(0)  # [1, L, K_ent]

        x_n = self.norm_pix(x_pix)
        k_pix = self.to_k(x_n)  # [BN, L, D]
        v_pix = self.to_v(x_n)  # [BN, L, D]

        bg = self.bg_slot_query.float().expand(bn, 1, dim)
        slots = torch.cat([q_ent, bg], dim=1)  # [BN, K_ent + 1, D]

        p_all = None
        for _ in range(self.num_iters):
            slots_prev = slots
            q_s = self.to_q(self.norm_slot(slots))  # [BN, K+1, D]
            # [BN, L, K+1] pixel-to-slot competition logits
            logits = torch.bmm(k_pix, q_s.transpose(1, 2)) * self.scale
            logits = torch.cat(
                [logits[..., :k_ent] + spatial_bias, logits[..., k_ent:] + self.bg_logit_bias],
                dim=-1,
            )
            p_all = F.softmax(logits, dim=-1)  # sums to 1.0 over (31 entities + 1 bg) per pixel!

            # Weighted mean pixel readout per slot
            p_t = p_all.transpose(1, 2)  # [BN, K+1, L]
            denom = p_t.sum(dim=-1, keepdim=True).clamp(min=1e-6)
            attn_norm = p_t / denom
            updates = torch.bmm(attn_norm, v_pix)  # [BN, K+1, D]

            # Scale GRU update softly by slot mass so unactivated slots don't thrash on noise
            mass_gate = (denom / (denom + 1.0)).clamp(0.0, 1.0)
            updates = updates * mass_gate

            s_flat = self.gru(
                updates.reshape(bn * (k_ent + 1), dim),
                slots_prev.reshape(bn * (k_ent + 1), dim),
            ).reshape(bn, k_ent + 1, dim)
            slots = s_flat + self.mlp(s_flat)

        assert p_all is not None
        slot_assign = p_all[..., :k_ent].transpose(1, 2).reshape(bn, k_ent, h_s, w_s)
        bg_assign = p_all[..., k_ent].reshape(bn, h_s, w_s)
        return slots[:, :k_ent, :], slot_assign, bg_assign


# ---------------------------------------------------------------------------
# Module 3: 2-Round Instruction-Conditioned SE(3)-Invariant Relational Refinement
# ---------------------------------------------------------------------------


class SE3RelationalRefiner(nn.Module):
    """2 fixed rounds of instruction-conditioned, strictly SE(3)-invariant relational refinement.

    Consumes invariant slot scalars, equivariant (pos_3d, vel_3d, cov_3x3), declared reference
    frame axes `ref_axes` [B, 3, 3] (rows = orthonormal basis transforming as e_k' = R e_k), and
    global instruction context `text_ctx` [B, D].

    Pairwise edge features are mathematically exact SE(3) invariants:
      - Euclidean distance `dist` and `log(dist + 1e-3)`
      - Unit direction & clamped metric displacement projected onto declared `ref_axes`
      - Exact Mahalanobis pairwise separation `sqrt(d^T (S_i + S_j)^{-1} d)`
      - Relative velocity norm & radial projection
      - Log covariance trace ratio
    """

    EDGE_DIM = 14

    def __init__(self, slot_dim: int, num_heads: int = 8, num_rounds: int = 2) -> None:
        super().__init__()
        self.slot_dim = int(slot_dim)
        self.num_heads = int(num_heads)
        self.head_dim = self.slot_dim // self.num_heads
        if self.head_dim * self.num_heads != self.slot_dim:
            raise ValueError(f"slot_dim ({slot_dim}) must be divisible by num_heads ({num_heads})")
        self.num_rounds = int(num_rounds)

        self.edge_enc = nn.Sequential(
            nn.Linear(self.EDGE_DIM, self.slot_dim),
            nn.SiLU(),
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, self.slot_dim),
        )
        # Instruction-conditioned FiLM on edge representations
        self.text_edge_film = nn.Sequential(
            nn.Linear(self.slot_dim, self.slot_dim),
            nn.SiLU(),
            nn.Linear(self.slot_dim, self.slot_dim * 2),
        )

        self.rounds = nn.ModuleList()
        for _ in range(self.num_rounds):
            self.rounds.append(
                nn.ModuleDict(
                    {
                        "norm_t": RMSNorm(self.slot_dim),
                        "text_attn": nn.MultiheadAttention(
                            self.slot_dim, num_heads=self.num_heads, batch_first=True
                        ),
                        "norm_h": RMSNorm(self.slot_dim),
                        "q_proj": nn.Linear(self.slot_dim, self.slot_dim, bias=False),
                        "k_proj": nn.Linear(self.slot_dim, self.slot_dim, bias=False),
                        "v_proj": nn.Linear(self.slot_dim, self.slot_dim, bias=False),
                        "edge_bias": nn.Linear(self.slot_dim, self.num_heads),
                        "edge_val": nn.Linear(self.slot_dim, self.slot_dim, bias=False),
                        "out_proj": nn.Linear(self.slot_dim, self.slot_dim, bias=False),
                        "ffn": nn.Sequential(
                            RMSNorm(self.slot_dim),
                            nn.Linear(self.slot_dim, self.slot_dim * 2),
                            nn.GELU(),
                            nn.Linear(self.slot_dim * 2, self.slot_dim),
                        ),
                    }
                )
            )

        self.out_norm = RMSNorm(self.slot_dim)
        self.target_head = nn.Sequential(
            nn.Linear(self.slot_dim * 2, self.slot_dim),
            nn.SiLU(),
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, 1),
        )

    @staticmethod
    def compute_pairwise_invariants(
        pos_3d: torch.Tensor,     # [B, K, 3]
        vel_3d: torch.Tensor,     # [B, K, 3]
        cov_3x3: torch.Tensor,    # [B, K, 3, 3]
        ref_axes: torch.Tensor,   # [B, 3, 3] rows are orthonormal frame axes (e_k' = R e_k)
    ) -> torch.Tensor:
        """Compute [B, K, K, 14] strictly SE(3)-invariant pairwise geometric edge features."""
        pos_f = pos_3d.float()
        vel_f = vel_3d.float()
        cov_f = sym3_regularize(cov_3x3, eps=1e-3)
        axes_f = ref_axes.float()  # [B, 3, 3]

        # d_ij = pos_j - pos_i: [B, K, K, 3]
        d_ij = pos_f.unsqueeze(1) - pos_f.unsqueeze(2)
        dist = torch.sqrt((d_ij * d_ij).sum(dim=-1, keepdim=True) + 1e-6)  # [B, K, K, 1]
        log_dist = torch.log(dist + 1e-3)

        # Project displacement onto declared reference axes: (E_ref @ d_ij)_m = <e_m, d_ij>
        # Exact SE(3) invariant: <R e_m, R d_ij> = <e_m, d_ij>!
        disp_ref = torch.einsum("bmi,bkji->bkjm", axes_f, d_ij)  # [B, K, K, 3]
        dir_denom = torch.sqrt((d_ij * d_ij).sum(dim=-1, keepdim=True) + 1e-2)
        dir_ref = disp_ref / dir_denom                           # [B, K, K, 3] smooth unit vector
        disp_ref_clamped = disp_ref.clamp(-10.0, 10.0) / 5.0     # [B, K, K, 3] scaled offset

        # Pairwise Mahalanobis separation: sqrt(d^T (S_i + S_j)^{-1} d)
        s_sum = cov_f.unsqueeze(2) + cov_f.unsqueeze(1)          # [B, K, K, 3, 3]
        s_inv, _ = sym3_inv_and_logdet(s_sum, eps=1e-3)
        mahal_sq = torch.einsum("bkji,bkjil,bkjl->bkj", d_ij, s_inv, d_ij).clamp(min=0.0, max=100.0)
        mahal = torch.sqrt(mahal_sq + 1e-5).unsqueeze(-1) / 5.0  # [B, K, K, 1]

        # Relative velocity invariants
        dv_ij = vel_f.unsqueeze(1) - vel_f.unsqueeze(2)          # [B, K, K, 3]
        dv_norm = torch.sqrt((dv_ij * dv_ij).sum(dim=-1, keepdim=True) + 1e-6).clamp(max=10.0)
        dv_rad = (dv_ij * (d_ij / (dist + 1e-4))).sum(dim=-1, keepdim=True).clamp(-10.0, 10.0)

        # Relative covariance trace & self-loop indicator
        tr = (cov_f[..., 0, 0] + cov_f[..., 1, 1] + cov_f[..., 2, 2]).clamp(min=1e-5)
        log_tr = torch.log(tr)
        log_tr_diff = (log_tr.unsqueeze(1) - log_tr.unsqueeze(2)).unsqueeze(-1).clamp(-5.0, 5.0)
        bsz, k, _ = pos_f.shape
        is_self = torch.eye(k, device=pos_f.device, dtype=torch.float32).view(1, k, k, 1).expand(bsz, -1, -1, -1)

        # Inverse distance affinity (highlights nearest neighbors sharply for "closest to")
        inv_dist = 1.0 / (1.0 + dist)

        return torch.cat(
            [
                dist.clamp(max=20.0) / 5.0,  # 1
                log_dist,                     # 1
                inv_dist,                     # 1
                dir_ref,                      # 3 (left/right, down/up, front/back unit dir)
                disp_ref_clamped,             # 3 (metric signed offset in ref frame)
                mahal,                        # 1
                dv_norm,                      # 1
                dv_rad,                       # 1
                log_tr_diff,                  # 1
                is_self,                      # 1
            ],
            dim=-1,
        )  # [B, K, K, 14]

    def forward(
        self,
        inv_scalars: torch.Tensor,   # [B, K, D]
        pos_3d: torch.Tensor,        # [B, K, 3]
        vel_3d: torch.Tensor,        # [B, K, 3]
        cov_3x3: torch.Tensor,       # [B, K, 3, 3]
        vis_prob: torch.Tensor,      # [B, K] in [0, 1]
        ref_axes: torch.Tensor,      # [B, 3, 3]
        text_ctx: torch.Tensor,      # [B, D]
        text_kv: Optional[torch.Tensor] = None,        # [B, L_txt, D] P0.5 prompt tokens
        text_kpm: Optional[torch.Tensor] = None,       # [B, L_txt] True = padded (ignored)
        has_any_tok: Optional[torch.Tensor] = None,    # [B] bool
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        """Run 2 fixed rounds of instruction-conditioned relational refinement.

        Returns:
          - `h_refined`: `[B, K, D]` refined SE(3)-invariant slot descriptors
          - `target_logits`: `[B, K]` instruction-conditioned referent selection logits
          - `target_weights`: `[B, K]` softmax target selection distribution
        """
        bsz, k, dim = inv_scalars.shape
        e_raw = self.compute_pairwise_invariants(pos_3d, vel_3d, cov_3x3, ref_axes)  # [B, K, K, 14]
        e_feat = self.edge_enc(e_raw)  # [B, K, K, D]

        # FiLM-modulate pairwise edges with the instruction context
        gamma, beta = self.text_edge_film(text_ctx.float()).chunk(2, dim=-1)  # [B, D] each
        e_feat = e_feat * (1.0 + 0.5 * torch.tanh(gamma[:, None, None, :])) + beta[:, None, None, :]

        # Soft visibility bias on keys so absent slots don't pollute relational aggregation
        vis_bias = torch.log(vis_prob.float().clamp(min=1e-3, max=1.0))[:, None, None, :]  # [B, 1, 1, K]

        h = inv_scalars.float()
        scale = 1.0 / math.sqrt(float(self.head_dim))

        for blk in self.rounds:
            if text_kv is not None and text_kv.shape[1] > 0:
                ht = blk["norm_t"](h)
                t_msg, _ = blk["text_attn"](ht, text_kv, text_kv, key_padding_mask=text_kpm, need_weights=False)
                if has_any_tok is not None:
                    t_msg = t_msg * has_any_tok.float()[:, None, None]
                h = h + t_msg
            hn = blk["norm_h"](h)
            q = blk["q_proj"](hn).view(bsz, k, self.num_heads, self.head_dim).transpose(1, 2)  # [B, H, K, Dh]
            kk = blk["k_proj"](hn).view(bsz, k, self.num_heads, self.head_dim).transpose(1, 2)
            vv = blk["v_proj"](hn).view(bsz, k, self.num_heads, self.head_dim).transpose(1, 2)

            attn_logits = torch.matmul(q, kk.transpose(-2, -1)) * scale  # [B, H, K, K]
            eb = blk["edge_bias"](e_feat).permute(0, 3, 1, 2)            # [B, H, K, K]
            attn = F.softmax(attn_logits + eb + vis_bias, dim=-1)        # [B, H, K, K]

            # Aggregate node values + pairwise edge values (carries signed direction & distance!)
            node_msg = torch.matmul(attn, vv).transpose(1, 2).contiguous().view(bsz, k, dim)
            ev = blk["edge_val"](e_feat)  # [B, K, K, D]
            attn_mean = attn.mean(dim=1)  # [B, K, K]
            edge_msg = torch.einsum("bkj,bkjd->bkd", attn_mean, ev)

            h = h + blk["out_proj"](node_msg + edge_msg)
            h = h + blk["ffn"](h)

        h_out = self.out_norm(h)
        t_exp = text_ctx.float().unsqueeze(1).expand(bsz, k, dim)
        target_logits = self.target_head(torch.cat([h_out, t_exp], dim=-1)).squeeze(-1)  # [B, K]
        target_weights = F.softmax(target_logits, dim=-1)
        return h_out, target_logits, target_weights


# ---------------------------------------------------------------------------
# Main Drop-In Module: GeoControlSlotsV2
# ---------------------------------------------------------------------------


class GeoControlSlotsV2(nn.Module):
    """BS3 Drop-In Upgrade of `GeoControlSlots` (K=32: 1 camera/scale + 31 SE(3)-structured entities)."""

    def __init__(
        self,
        cfg: GeoControlSlotsConfig,
        d_patch_in: int,
        d_text_in: int,
        comp_iters: int = 2,
        rel_rounds: int = 2,
    ) -> None:
        super().__init__()
        if cfg.num_slots < 2:
            raise ValueError(f"GeoControlSlotsV2 requires num_slots >= 2, got {cfg.num_slots}")
        self.cfg = cfg
        self.num_slots = int(cfg.num_slots)
        self.num_entities = self.num_slots - 1
        self.slot_dim = int(cfg.slot_dim)
        self.mask_size = int(cfg.mask_size)
        self.n_horiz = len(cfg.flow_horizons)
        # Primary velocity horizon index (+1 if available, else 0)
        horiz_list = list(cfg.flow_horizons)
        self.vel_horiz_idx = horiz_list.index(1) if 1 in horiz_list else 0

        # 1. Stride-2/4 high-res RGB pyramid (enters BEFORE box_head AND feeds 28x28 masklets!)
        self.rgb_pyramid = HighResRGBPyramid(out_dim=cfg.stem_dim)

        # 2. Learned 32 soft queries (slot 0 = cam/scale, slots 1..31 = entities)
        self.slot_queries = nn.Parameter(torch.randn(1, self.num_slots, self.slot_dim) * 0.02)
        self.default_text_ctx = nn.Parameter(torch.zeros(1, self.slot_dim))

        self.text_proj = nn.Linear(d_text_in, self.slot_dim, bias=False)
        self.text_norm = RMSNorm(self.slot_dim)
        self.text_cross_attn = nn.MultiheadAttention(self.slot_dim, cfg.num_heads, batch_first=True)

        # 3. High-res pre-box pixel encoder (STRICTLY SE(3)-invariant inputs only!)
        # Algebraically factor linear projection of coarse patches BEFORE bilinear upsample:
        # W_p @ upsample(P) == upsample(W_p @ P), saving ~12x FLOPs & VRAM at stride-4!
        self.patch_pre_proj = nn.Linear(d_patch_in, self.slot_dim, bias=False)
        pix_in_dim = cfg.stem_dim + self.slot_dim + 8
        self.pix_proj = nn.Sequential(
            nn.Linear(pix_in_dim, self.slot_dim),
            nn.SiLU(),
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, self.slot_dim),
        )
        # Instruction-to-pixel FiLM so micro-objects matching the query pop out in stride-4 competition!
        self.text_pix_film = nn.Sequential(
            nn.Linear(self.slot_dim, self.slot_dim),
            nn.SiLU(),
            nn.Linear(self.slot_dim, self.slot_dim * 2),
        )

        # Background-aware pixel-to-slot competition BEFORE box_head
        self.slot_competition = BackgroundAwareSlotCompetition(
            slot_dim=self.slot_dim,
            num_entities=self.num_entities,
            num_iters=comp_iters,
        )

        # 4. Pre-box residual head conditioned on slot features + high-res competition spatial stats
        # Spatial stats: [cx_p, cy_p, sx_p, sy_p, log_mass_frac, peak_prob, bg_mean_prob] = 7
        self.box_head = nn.Sequential(
            RMSNorm(self.slot_dim + 7),
            nn.Linear(self.slot_dim + 7, self.slot_dim),
            nn.SiLU(),
            nn.Linear(self.slot_dim, 7),  # [dcx, dcy, dw, dh, vis_logit, occ_logit, empty_logit]
        )
        with torch.no_grad():
            self.box_head[-1].bias.zero_()
            self.box_head[-1].bias[4] = 0.0   # vis
            self.box_head[-1].bias[5] = -1.0  # occ
            self.box_head[-1].bias[6] = 0.2   # slight empty prior

        # 5. Differentiable 28x28 masklet conv on stride-2 RGB + SE(3)-invariant geometry + slot_prob
        # Channels: [f_s2 (stem_dim) + q_cond, pmap_cam (3), conf (1), p_stat (1), flow_norm (H), slot_prob (1)]
        mask_in_ch = cfg.stem_dim + 3 + 1 + 1 + self.n_horiz + 1
        self.mask_query_proj = nn.Linear(self.slot_dim, cfg.stem_dim)
        self.masklet_conv = nn.Sequential(
            nn.Conv2d(mask_in_ch, cfg.stem_dim, kernel_size=3, padding=1),
            nn.GroupNorm(min(8, cfg.stem_dim), cfg.stem_dim),
            nn.SiLU(),
            nn.Conv2d(cfg.stem_dim, 1, kernel_size=1),
        )
        self.mask_feat_proj = nn.Linear(cfg.stem_dim, self.slot_dim)

        # 6. Per-view SE(3)-invariant scalar descriptor encoder
        # Invariants: [cov_inv(4), vel_norm(1), disp_norms(H), res_rot_flow(H), p_stat(1), obs_probs(3), peak_prob(1)]
        inv_geo_dim = 4 + 1 + self.n_horiz + self.n_horiz + 1 + 3 + 1
        self.inv_geo_enc = nn.Sequential(
            nn.Linear(inv_geo_dim, self.slot_dim),
            nn.SiLU(),
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, self.slot_dim),
        )
        self.inv_view_norm = RMSNorm(self.slot_dim)

        # 7. Cross-view & streaming soft-matching parameters (appearance + Mahalanobis + unmatched)
        self.match_app_proj = nn.Linear(self.slot_dim, self.slot_dim, bias=False)
        self.log_match_app_weight = nn.Parameter(torch.tensor(math.log(2.0)))
        self.log_match_geo_weight = nn.Parameter(torch.tensor(math.log(0.5)))
        self.unmatched_logit_bias = nn.Parameter(torch.tensor(-0.5))
        self.fusion_eta_logit = nn.Parameter(torch.tensor(0.5))
        self.log_process_noise = nn.Parameter(torch.tensor(math.log(0.02)))

        # 8. 2 Fixed Rounds of Instruction-Conditioned SE(3)-Invariant Relational Refinement
        self.rel_refiner = SE3RelationalRefiner(
            slot_dim=self.slot_dim,
            num_heads=cfg.num_heads,
            num_rounds=rel_rounds,
        )

        # Scene/query-level present vs empty classifier (reads top target slot + peak/bg stats)
        self.present_head = nn.Sequential(
            nn.Linear(self.slot_dim * 2 + 4, self.slot_dim),
            nn.SiLU(),
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, 1),
        )

        # 9. Final reference-frame geometric readout encoder for LLM slot_tokens [B, 32, D]
        # Uses coordinates projected into declared reference frame (E_ref @ (pos - origin), E_ref @ vel)
        # -> strictly invariant under world-frame gauge changes!
        ref_geo_dim = 3 + 4 + 3 + 1 + 1 + 1 + self.n_horiz
        self.ref_geo_enc = nn.Sequential(
            nn.Linear(ref_geo_dim, self.slot_dim),
            nn.SiLU(),
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, self.slot_dim),
        )
        self.entity_out_norm = RMSNorm(self.slot_dim)

        # 10. Camera/scale slot (index 0) encoder — strictly SE(3)-invariant intrinsics/scale/gravity cues
        # [gravity_cam_norm(3), log_fx(1), log_fy(1), log_s_cam(1), log_s_anchor(1), scale_unc(1), base_valid(1)]
        self.cam_slot_enc = nn.Sequential(
            nn.Linear(9, self.slot_dim),
            nn.SiLU(),
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, self.slot_dim),
        )
        self.cam_out_norm = RMSNorm(self.slot_dim)
        self.stream_conf_head = nn.Linear(self.slot_dim, 1)

    def _compute_ref_frame(
        self,
        geo_out: NativeGeometryOutput,
        world_to_base_T: Optional[torch.Tensor],
        base_valid: torch.Tensor,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """Return declared reference frame `(ref_axes [B, 3, 3], ref_origin [B, 3])`.

        When `world_to_base_T` is valid, coordinates are already in robot base frame so
        `ref_axes = I_3`, `ref_origin = 0`.
        Otherwise, uses View-0 camera frame `(R_w2c[:, 0], cam0_center_world)` so:
          - `ref_axes` rows are camera `[right, down, forward]` expressed in world frame (`R_w2c[:, 0]`).
          - Under any world-frame SE(3) transform `(R, t)`, `R_w2c' = R_w2c @ R^T` and
            `cam0_center' = R @ cam0_center + t`, making `ref_axes @ (pos - ref_origin)` EXACTLY
            SE(3)-invariant!
        """
        r_w2c_0 = geo_out.pose_out.rot_canon[:, 0].float()   # [B, 3, 3]
        t_w2c_0 = geo_out.pose_out.trans_canon[:, 0].float()  # [B, 3]
        # Camera 0 center in world frame: c0 = -R_w2c^T @ t_w2c
        c0_world = -torch.einsum("bji,bj->bi", r_w2c_0, t_w2c_0)

        bsz = r_w2c_0.shape[0]
        eye3 = torch.eye(3, device=r_w2c_0.device, dtype=torch.float32).unsqueeze(0).expand(bsz, 3, 3)
        zero3 = torch.zeros((bsz, 3), device=r_w2c_0.device, dtype=torch.float32)

        if world_to_base_T is None:
            return r_w2c_0, c0_world

        bv3 = base_valid[:, None, None]
        bv1 = base_valid[:, None]
        return torch.where(bv3, eye3, r_w2c_0), torch.where(bv1, zero3, c0_world)

    def _encode_camera_slot(
        self,
        geo_out: NativeGeometryOutput,
        base_valid_f: torch.Tensor,
        view_mask: torch.Tensor,
        streaming_causal: bool = False,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """Encode Slot 0 from strictly SE(3)-invariant camera/scale/gravity-in-cam statistics."""
        bsz, n_views = view_mask.shape
        vm_f = view_mask.float()

        gr = geo_out.pose_out.gravity.float()  # [B, N, 3] in camera frame (SE(3)-invariant!)
        lfx = geo_out.pose_out.log_fx_w.float().unsqueeze(-1)
        lfy = geo_out.pose_out.log_fy_h.float().unsqueeze(-1)

        s_cam_log = torch.log(geo_out.s_cam.float().clamp(min=1e-4))
        s_cam_bn = s_cam_log.unsqueeze(-1) if s_cam_log.ndim == 2 else s_cam_log[:, None, None].expand(bsz, n_views, 1)
        s_anc_log = torch.log(geo_out.s_anchor.float().clamp(min=1e-4))
        s_anc_bn = s_anc_log.unsqueeze(-1) if s_anc_log.ndim == 2 else s_anc_log[:, None, None].expand(bsz, n_views, 1)
        s_unc_bn = (
            geo_out.scale_uncertainty.float().unsqueeze(-1)
            if geo_out.scale_uncertainty.ndim == 2
            else geo_out.scale_uncertainty.float()[:, None, None].expand(bsz, n_views, 1)
        )
        bv_bn = base_valid_f[:, None, None].expand(bsz, n_views, 1)

        per_view_vec = torch.cat([gr, lfx, lfy, s_cam_bn, s_anc_bn, s_unc_bn, bv_bn], dim=-1)  # [B, N, 9]
        if streaming_causal and n_views > 1:
            cum_vm = torch.cumsum(vm_f, dim=1).clamp_min(1.0).unsqueeze(-1)
            per_view_pool = torch.cumsum(per_view_vec * vm_f.unsqueeze(-1), dim=1) / cum_vm
        else:
            per_view_pool = per_view_vec
        cam_slot_per_view = self.cam_out_norm(
            self.slot_queries[:, 0:1, :].float().expand(bsz, n_views, -1) + self.cam_slot_enc(per_view_pool)
        )
        clip_vec = (per_view_vec * vm_f.unsqueeze(-1)).sum(dim=1) / vm_f.sum(dim=1, keepdim=True).clamp_min(1.0)
        cam_slot_clip = self.cam_out_norm(
            self.slot_queries[:, 0, :].float().expand(bsz, -1) + self.cam_slot_enc(clip_vec)
        )
        return cam_slot_clip, cam_slot_per_view

    def _soft_match_and_fuse_step(
        self,
        pers_inv: torch.Tensor,      # [B, K, D]
        pers_pos: torch.Tensor,      # [B, K, 3]
        pers_vel: torch.Tensor,      # [B, K, 3]
        pers_cov: torch.Tensor,      # [B, K, 3, 3]
        pers_disp4d: torch.Tensor,   # [B, K, H, 3]
        pers_rotf: torch.Tensor,     # [B, K, H]
        pers_pstat: torch.Tensor,    # [B, K]
        pers_vis: torch.Tensor,      # [B, K]
        obs_inv: torch.Tensor,       # [B, K, D]
        obs_pos: torch.Tensor,       # [B, K, 3]
        obs_vel: torch.Tensor,       # [B, K, 3]
        obs_cov: torch.Tensor,       # [B, K, 3, 3]
        obs_disp4d: torch.Tensor,    # [B, K, H, 3]
        obs_rotf: torch.Tensor,      # [B, K, H]
        obs_pstat: torch.Tensor,     # [B, K]
        obs_state_probs: torch.Tensor,  # [B, K, 3] [vis, occ, empty]
        vm_step: torch.Tensor,       # [B] float 0/1
    ) -> Tuple[
        torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor,
        torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor,
        torch.Tensor,
    ]:
        """One causal cross-view soft-match + SE(3)-equivariant precision-weighted Gaussian update."""
        bsz, k, dim = pers_inv.shape
        p_vis_obs = obs_state_probs[..., 0].clamp(min=1e-4, max=1.0)     # [B, K]
        p_unobs_obs = (obs_state_probs[..., 1] + obs_state_probs[..., 2]).clamp(min=1e-4, max=1.0)

        # 1. Appearance similarity [B, K_obs, K_pers] (SE(3)-invariant)
        a_obs = F.normalize(self.match_app_proj(obs_inv), dim=-1)
        a_pers = F.normalize(self.match_app_proj(pers_inv), dim=-1)
        sim_app = torch.bmm(a_obs, a_pers.transpose(1, 2))  # [B, K, K]

        # 2. Exact SE(3)-invariant Mahalanobis geometric log-likelihood [B, K_obs, K_pers]
        delta = obs_pos.unsqueeze(2) - pers_pos.unsqueeze(1)             # [B, K, K, 3]
        s_sum = sym3_regularize(obs_cov.unsqueeze(2) + pers_cov.unsqueeze(1), eps=2e-3)  # [B, K, K, 3, 3]
        s_inv, logdet_s = sym3_inv_and_logdet(s_sum, eps=1e-3)
        mahal_sq = torch.einsum("bijk,bijkl,bijl->bij", delta, s_inv, delta).clamp(min=0.0, max=50.0)
        geo_ll = -0.5 * (mahal_sq + logdet_s.clamp(-10.0, 10.0))

        w_app = torch.exp(self.log_match_app_weight.clamp(-3.0, 3.0))
        w_geo = torch.exp(self.log_match_geo_weight.clamp(-3.0, 3.0))

        match_logits = w_app * sim_app + w_geo * geo_ll + torch.log(p_vis_obs).unsqueeze(-1)
        unmatched_col = (
            self.unmatched_logit_bias + torch.log(p_unobs_obs)
        ).unsqueeze(-1)  # [B, K, 1]
        full_logits = torch.cat([match_logits, unmatched_col], dim=-1)   # [B, K, K+1]
        match_weights = F.softmax(full_logits, dim=-1)                   # [B, K, K+1]

        # 3. Aggregate matched incoming observations per persistent slot j
        w_to_pers = match_weights[..., :k] * p_vis_obs.unsqueeze(-1)     # [B, K_obs, K_pers]
        m_j = w_to_pers.sum(dim=1)                                       # [B, K_pers]
        w_norm = w_to_pers / m_j.unsqueeze(1).clamp(min=1e-6)            # [B, K_obs, K_pers]

        inc_pos = torch.einsum("bij,bid->bjd", w_norm, obs_pos)          # [B, K, 3]
        # Mixture covariance (SE(3)-equivariant!): E[Cov_i + (x_i - mu)(x_i - mu)^T]
        diff_inc = obs_pos.unsqueeze(2) - inc_pos.unsqueeze(1)           # [B, K_obs, K_pers, 3]
        outer_inc = diff_inc.unsqueeze(-1) * diff_inc.unsqueeze(-2)      # [B, K_obs, K_pers, 3, 3]
        inc_cov = torch.einsum("bij,bikl->bjkl", w_norm, obs_cov) + torch.einsum(
            "bij,bijkl->bjkl", w_norm, outer_inc
        )
        inc_cov = sym3_regularize(inc_cov, eps=1e-3)

        inc_vel = torch.einsum("bij,bid->bjd", w_norm, obs_vel)
        inc_inv = torch.einsum("bij,bid->bjd", w_norm, obs_inv)
        inc_disp4d = torch.einsum("bij,bihd->bjhd", w_norm, obs_disp4d)
        inc_rotf = torch.einsum("bij,bih->bjh", w_norm, obs_rotf)
        inc_pstat = torch.einsum("bij,bi->bj", w_norm, obs_pstat)

        # 4. Exact SE(3)-equivariant precision-weighted (information filter) Gaussian fusion
        eta_base = torch.sigmoid(self.fusion_eta_logit)
        eta = (eta_base * (m_j / (m_j + 0.5)) * vm_step.unsqueeze(-1)).clamp(0.0, 0.99)  # [B, K]

        # Small isotropic process noise on unmatched/unobserved slots preserves uncertainty
        q_proc = torch.exp(self.log_process_noise.clamp(-8.0, 0.0))
        eye3 = torch.eye(3, device=pers_cov.device, dtype=torch.float32)
        pers_cov_pred = sym3_regularize(pers_cov, eps=1e-3) + ((1.0 - eta) * q_proc)[..., None, None] * eye3

        lam_prev, _ = sym3_inv_and_logdet(pers_cov_pred, eps=1e-3)
        lam_inc, _ = sym3_inv_and_logdet(inc_cov, eps=1e-3)
        lam_new = lam_prev + eta[..., None, None] * lam_inc
        new_cov, _ = sym3_inv_and_logdet(lam_new, eps=0.0)
        new_cov = 0.5 * (new_cov + new_cov.transpose(-1, -2))

        # Centered Kalman innovation update: strictly translation-equivariant to machine precision!
        innov = inc_pos - pers_pos
        gain_vec = eta.unsqueeze(-1) * torch.einsum("bkij,bkj->bki", lam_inc, innov)
        new_pos = pers_pos + torch.einsum("bkij,bkj->bki", new_cov, gain_vec)

        eta_1 = eta.unsqueeze(-1)
        new_vel = (1.0 - eta_1) * pers_vel + eta_1 * inc_vel
        new_inv = (1.0 - eta_1) * pers_inv + eta_1 * inc_inv
        new_disp4d = (1.0 - eta[:, :, None, None]) * pers_disp4d + eta[:, :, None, None] * inc_disp4d
        new_rotf = (1.0 - eta_1) * pers_rotf + eta_1 * inc_rotf
        new_pstat = (1.0 - eta) * pers_pstat + eta * inc_pstat
        new_vis = (1.0 - eta) * pers_vis + eta * m_j.clamp(0.0, 1.0)

        return (
            new_inv, new_pos, new_vel, new_cov,
            new_disp4d, new_rotf, new_pstat, new_vis,
            match_weights,
        )

    def forward(
        self,
        rgb: torch.Tensor,
        patch_tokens: torch.Tensor,
        geo_out: NativeGeometryOutput,
        text_embeds: Optional[torch.Tensor] = None,
        view_mask: Optional[torch.Tensor] = None,
        world_to_base_T: Optional[torch.Tensor] = None,
        base_transform_valid: Optional[torch.Tensor] = None,
        prev_state: Optional[GeoSlotStreamState] = None,
        streaming_causal: bool = False,
        prev_to_curr_T: Optional[torch.Tensor] = None,
        text_attention_mask: Optional[torch.Tensor] = None,
        skip_overlap_views: int = 0,
    ) -> GeoControlSlotsV2Output:
        bsz, n_views, _, h_rgb, w_rgb = rgb.shape
        h2, w2 = geo_out.pmap_world.shape[2], geo_out.pmap_world.shape[3]
        device = rgb.device
        k_ent = self.num_entities
        m = self.mask_size

        vm = torch.ones((bsz, n_views), dtype=torch.bool, device=device) if view_mask is None else view_mask.bool()
        vm_f = vm.float()

        # 1. Stride-2/4 high-res RGB pyramid (f_s4 feeds BEFORE box_head; f_s2 feeds 28x28 masklets!)
        f_s2, f_s4 = self.rgb_pyramid(rgb)  # [B, N, C, H/2, W/2], [B, N, C, H/4, W/4]
        h_s, w_s = f_s4.shape[-2], f_s4.shape[-1]

        # 2. Instruction-conditioned entity queries + masked prompt-only context (P0.5: NEVER leak pad/gold tokens!)
        q_ent = self.slot_queries[:, 1:, :].float().expand(bsz, -1, -1)
        t_kv_rel: Optional[torch.Tensor] = None
        t_kpm_rel: Optional[torch.Tensor] = None
        has_any_tok_rel: Optional[torch.Tensor] = None
        if text_embeds is not None and text_embeds.shape[1] > 0:
            t_kv = self.text_norm(self.text_proj(text_embeds.float()))
            t_kv_rel = t_kv
            if text_attention_mask is not None:
                t_valid = text_attention_mask.bool()  # [B, L_txt] True = valid prompt token
                has_any_tok = t_valid.any(dim=1)      # [B]
                has_any_tok_rel = has_any_tok
                # Guard rows with zero valid tokens so MHA softmax never sees all-True key_padding_mask -> NaN
                safe_valid = t_valid.clone()
                if not bool(has_any_tok.all().item()):
                    safe_valid[~has_any_tok, 0] = True
                kpm = ~safe_valid
                t_kpm_rel = kpm
                q_txt, _ = self.text_cross_attn(q_ent, t_kv, t_kv, key_padding_mask=kpm, need_weights=False)
                q_ent = q_ent + q_txt * has_any_tok.float()[:, None, None]
                tv_f = t_valid.float().unsqueeze(-1)
                t_mean = (t_kv * tv_f).sum(dim=1) / tv_f.sum(dim=1).clamp_min(1.0)
                text_ctx = torch.where(
                    has_any_tok.unsqueeze(-1), t_mean, self.default_text_ctx.float().expand(bsz, -1)
                )
            else:
                q_txt, _ = self.text_cross_attn(q_ent, t_kv, t_kv, need_weights=False)
                q_ent = q_ent + q_txt
                text_ctx = t_kv.mean(dim=1)  # [B, D]
        else:
            text_ctx = self.default_text_ctx.float().expand(bsz, -1)

        # 3. High-res stride-4 pixel features (STRICTLY SE(3)-invariant channels only!)
        p_proj = self.patch_pre_proj(patch_tokens.float())  # [B, N, H2*W2, D]
        p_grid = p_proj.reshape(bsz * n_views, h2, w2, self.slot_dim).permute(0, 3, 1, 2)
        p_up = F.interpolate(p_grid, size=(h_s, w_s), mode="bilinear", align_corners=False)

        conf_grid = torch.exp(-0.5 * geo_out.depth_out.log_var_depth.float()).clamp(0.05, 20.0)
        pmap_cam_c = geo_out.pmap_cam.float().clamp(-20.0, 20.0).permute(0, 1, 4, 2, 3).reshape(bsz * n_views, 3, h2, w2)
        ldepth_c = geo_out.depth_out.log_depth.float().reshape(bsz * n_views, 1, h2, w2)
        conf_c = conf_grid.reshape(bsz * n_views, 1, h2, w2)
        pstat_c = geo_out.depth_out.p_stat.float().reshape(bsz * n_views, 1, h2, w2)
        inv_geo_2d = torch.cat([pmap_cam_c, ldepth_c, conf_c, pstat_c], dim=1)  # [B*N, 6, H2, W2]
        inv_geo_up = F.interpolate(inv_geo_2d, size=(h_s, w_s), mode="bilinear", align_corners=False)

        # Normalized 2D pixel grid (u, v) in (0, 1)
        lin_y = torch.linspace(0.5 / h_s, 1.0 - 0.5 / h_s, h_s, device=device, dtype=torch.float32)
        lin_x = torch.linspace(0.5 / w_s, 1.0 - 0.5 / w_s, w_s, device=device, dtype=torch.float32)
        gy, gx = torch.meshgrid(lin_y, lin_x, indexing="ij")  # [H_s, W_s]
        uv_grid = torch.stack([gx, gy], dim=0).unsqueeze(0).expand(bsz * n_views, -1, -1, -1)  # [BN, 2, H_s, W_s]

        f_s4_flat = f_s4.reshape(bsz * n_views, f_s4.shape[2], h_s, w_s)
        pix_cat = torch.cat([f_s4_flat, p_up, inv_geo_up, uv_grid], dim=1)  # [BN, C_in, H_s, W_s]
        pix_tokens = pix_cat.flatten(2).transpose(1, 2)  # [BN, H_s*W_s, C_in]
        x_pix = self.pix_proj(pix_tokens)  # [BN, L_s, D]

        # Instruction-conditioned FiLM on stride-4 pixels
        t_film_bn = text_ctx.unsqueeze(1).expand(bsz, n_views, self.slot_dim).reshape(bsz * n_views, self.slot_dim)
        p_gamma, p_beta = self.text_pix_film(t_film_bn).chunk(2, dim=-1)
        x_pix = x_pix * (1.0 + 0.5 * torch.tanh(p_gamma.unsqueeze(1))) + p_beta.unsqueeze(1)

        # 4. Background-aware pixel-to-slot competition BEFORE box_head!
        q_view_init = q_ent.unsqueeze(1).expand(bsz, n_views, k_ent, self.slot_dim).reshape(bsz * n_views, k_ent, self.slot_dim)
        q_view, slot_assign_bn, bg_assign_bn = self.slot_competition(q_view_init, x_pix, (h_s, w_s))
        q_view_bn = q_view.reshape(bsz, n_views, k_ent, self.slot_dim)
        slot_assign_prob = slot_assign_bn.reshape(bsz, n_views, k_ent, h_s, w_s)
        bg_assign_prob = bg_assign_bn.reshape(bsz, n_views, h_s, w_s)

        # Extract differentiable spatial priors from high-res slot_assign_prob
        p_sum = slot_assign_prob.sum(dim=(-2, -1), keepdim=True).clamp(min=1e-6)
        p_norm = slot_assign_prob / p_sum
        gx_e = gx.view(1, 1, 1, h_s, w_s)
        gy_e = gy.view(1, 1, 1, h_s, w_s)
        cx_prior = (p_norm * gx_e).sum(dim=(-2, -1))  # [B, N, K]
        cy_prior = (p_norm * gy_e).sum(dim=(-2, -1))
        sx_prior = torch.sqrt(((p_norm * (gx_e - cx_prior[..., None, None]) ** 2).sum(dim=(-2, -1))).clamp(min=1e-4))
        sy_prior = torch.sqrt(((p_norm * (gy_e - cy_prior[..., None, None]) ** 2).sum(dim=(-2, -1))).clamp(min=1e-4))
        mass_frac = slot_assign_prob.mean(dim=(-2, -1))                      # [B, N, K]
        peak_prob = slot_assign_prob.amax(dim=(-2, -1))                      # [B, N, K]
        bg_mean = bg_assign_prob.mean(dim=(-2, -1)).unsqueeze(-1).expand(bsz, n_views, k_ent)

        spatial_stats = torch.stack(
            [
                cx_prior,
                cy_prior,
                sx_prior,
                sy_prior,
                torch.log(mass_frac.clamp(min=1e-5)) / 5.0,
                peak_prob,
                bg_mean,
            ],
            dim=-1,
        )  # [B, N, K, 7]

        # 5. Predict soft boxes anchored on high-res competition priors + 3-way [vis, occ, empty]
        box_raw = self.box_head(torch.cat([q_view_bn, spatial_stats], dim=-1))  # [B, N, K, 7]
        cx = (cx_prior + 0.35 * torch.tanh(box_raw[..., 0])).clamp(0.01, 0.99)
        cy = (cy_prior + 0.35 * torch.tanh(box_raw[..., 1])).clamp(0.01, 0.99)
        w_prior = (3.0 * sx_prior).clamp(0.015, 0.95)
        h_prior = (3.0 * sy_prior).clamp(0.015, 0.95)
        bw = (w_prior * torch.exp(2.2 * torch.tanh(box_raw[..., 2]))).clamp(0.015, 1.0)
        bh = (h_prior * torch.exp(2.2 * torch.tanh(box_raw[..., 3]))).clamp(0.015, 1.0)
        box_cxcywh = torch.stack([cx, cy, bw, bh], dim=-1)

        state_logits = box_raw[..., 4:7]  # [vis, occ, empty]
        obs_state_probs = F.softmax(state_logits, dim=-1)
        # Compatible binary presence_logits = log(p_vis + p_occ) - log(p_empty)
        presence_logits = torch.logsumexp(state_logits[..., 0:2], dim=-1) - state_logits[..., 2]
        presence_prob = torch.sigmoid(presence_logits) * vm_f.unsqueeze(-1)
        occlusion_prob = obs_state_probs[..., 1] * vm_f.unsqueeze(-1)
        empty_prob = obs_state_probs[..., 2] * vm_f.unsqueeze(-1)
        visibility = obs_state_probs[..., 0].clamp(min=1e-4, max=1.0) * vm_f.unsqueeze(-1)

        # 6. Differentiable 28x28 masklet sampling on stride-2 RGB + SE(3)-invariant geo + slot_prob
        grid_bnk = build_differentiable_box_grid(box_cxcywh, mask_size=m).reshape(bsz * n_views * k_ent, m, m, 2)
        grid_v = grid_bnk.reshape(bsz * n_views, k_ent * m, m, 2)

        f_s2_flat = f_s2.reshape(bsz * n_views, f_s2.shape[2], f_s2.shape[3], f_s2.shape[4])
        sampled_rgb = F.grid_sample(f_s2_flat, grid_v, mode="bilinear", padding_mode="border", align_corners=False)
        sampled_rgb = (
            sampled_rgb.reshape(bsz * n_views, f_s2.shape[2], k_ent, m, m)
            .permute(0, 2, 1, 3, 4)
            .reshape(bsz * n_views * k_ent, f_s2.shape[2], m, m)
        )

        # Sample slot's own competition probability map inside its box
        slot_assign_flat = slot_assign_bn.reshape(bsz * n_views * k_ent, 1, h_s, w_s)
        sampled_slot_p = F.grid_sample(
            slot_assign_flat, grid_bnk, mode="bilinear", padding_mode="zeros", align_corners=False
        )  # [BN*K, 1, M, M]

        # Sample both SE(3)-invariant geo (for masklet_conv) and equivariant world geo (for 3D lift)
        pmap_world_c = geo_out.pmap_world.float().permute(0, 1, 4, 2, 3).reshape(bsz * n_views, 3, h2, w2)
        flow_world_c = (
            geo_out.depth_out.delta_p_obj.float()
            .reshape(bsz * n_views, h2, w2, self.n_horiz * 3)
            .permute(0, 3, 1, 2)
        )
        flow_norm_c = torch.sqrt(
            (geo_out.depth_out.delta_p_obj.float() ** 2).sum(dim=-1) + 1e-6
        ).permute(0, 1, 4, 2, 3).reshape(bsz * n_views, self.n_horiz, h2, w2)

        geo_pack = torch.cat(
            [pmap_world_c, pmap_cam_c, conf_c, pstat_c, flow_norm_c, flow_world_c], dim=1
        )  # [BN, 3+3+1+1+H+3H, H2, W2]
        sampled_geo = F.grid_sample(geo_pack, grid_v, mode="bilinear", padding_mode="border", align_corners=False)
        sampled_geo = (
            sampled_geo.reshape(bsz * n_views, geo_pack.shape[1], k_ent, m, m)
            .permute(0, 2, 1, 3, 4)
            .reshape(bsz * n_views * k_ent, geo_pack.shape[1], m, m)
        )

        # Split sampled channels
        off = 0
        s_pworld = sampled_geo[:, off : off + 3]; off += 3
        s_pcam = sampled_geo[:, off : off + 3]; off += 3
        s_conf_2d = sampled_geo[:, off : off + 1]; off += 1
        s_pstat_2d = sampled_geo[:, off : off + 1]; off += 1
        s_fnorm_2d = sampled_geo[:, off : off + self.n_horiz]; off += self.n_horiz
        s_fworld = sampled_geo[:, off : off + self.n_horiz * 3]

        # Masklet conv uses ONLY SE(3)-invariant inputs!
        q_cond = self.mask_query_proj(q_view.reshape(bsz * n_views * k_ent, self.slot_dim))[:, :, None, None]
        mask_in = torch.cat([sampled_rgb + q_cond, s_pcam, s_conf_2d, s_pstat_2d, s_fnorm_2d, sampled_slot_p], dim=1)
        masklet_logits = self.masklet_conv(mask_in).reshape(bsz, n_views, k_ent, m, m)
        masklet_weights = torch.sigmoid(masklet_logits)

        # 7. Exact SE(3)-equivariant 3D lift + full SPD 3x3 covariance (fp32, ZERO .detach()!)
        s_pmap = s_pworld.reshape(bsz, n_views, k_ent, 3, m, m)
        s_conf = s_conf_2d.reshape(bsz, n_views, k_ent, 1, m, m).clamp(min=1e-4)
        s_pstat = s_pstat_2d.reshape(bsz, n_views, k_ent, 1, m, m).clamp(min=0.0, max=1.0)
        s_flow = s_fworld.reshape(bsz, n_views, k_ent, self.n_horiz, 3, m, m)
        s_app = sampled_rgb.reshape(bsz, n_views, k_ent, f_s2.shape[2], m, m)

        w_pix = (masklet_weights.unsqueeze(3) * s_conf).clamp(min=1e-6)  # [B, N, K, 1, M, M]
        w_pix_norm = w_pix / w_pix.sum(dim=(-2, -1), keepdim=True).clamp_min(1e-6)

        pos_view = (w_pix_norm * s_pmap).sum(dim=(-2, -1))  # [B, N, K, 3]
        diff_3d = s_pmap - pos_view[..., None, None]        # [B, N, K, 3, M, M]
        # Full SPD 3x3 covariance: sum_p w_p d_p d_p^T + 1e-3 * I_3 (transforms as R Sigma R^T!)
        cov_view_raw = torch.einsum("bnkij,bnkpij,bnkqij->bnkpq", w_pix_norm.squeeze(3), diff_3d, diff_3d)
        cov_view = sym3_regularize(cov_view_raw, eps=1e-3)  # [B, N, K, 3, 3]

        w_pix_flow = w_pix_norm.unsqueeze(3)                # [B, N, K, 1, 1, M, M]
        disp4d_view = (w_pix_flow * s_flow).sum(dim=(-2, -1))  # [B, N, K, H, 3]
        vel_view = disp4d_view[:, :, :, self.vel_horiz_idx, :]  # [B, N, K, 3]
        res_flow = s_flow - disp4d_view[..., None, None]
        rotf_view = torch.sqrt((w_pix_flow * (res_flow * res_flow)).sum(dim=(-3, -2, -1)).clamp(min=1e-6))
        pstat_view = (w_pix_norm * s_pstat).sum(dim=(-2, -1)).squeeze(-1)
        app_view = self.mask_feat_proj((w_pix_norm * s_app).sum(dim=(-2, -1)))

        # Per-view SE(3)-invariant scalar slot descriptors
        cov_inv_view = cov3_se3_invariants(cov_view, eps=1e-4)                        # [B, N, K, 4]
        vel_norm_view = torch.sqrt((vel_view * vel_view).sum(dim=-1, keepdim=True) + 1e-6)
        disp_norm_view = torch.sqrt((disp4d_view * disp4d_view).sum(dim=-1) + 1e-6)   # [B, N, K, H]
        inv_geo_vec = torch.cat(
            [
                cov_inv_view,
                vel_norm_view,
                disp_norm_view,
                rotf_view,
                pstat_view.unsqueeze(-1),
                obs_state_probs,
                peak_prob.unsqueeze(-1),
            ],
            dim=-1,
        )
        inv_view = self.inv_view_norm(q_view_bn + app_view + self.inv_geo_enc(inv_geo_vec))  # [B, N, K, D]

        # 8. Causal Transported Belief & Cross-View Soft Matching (views 0..N-1)
        pers_inv_list = []
        pers_pos_list = []
        pers_vel_list = []
        pers_cov_list = []
        pers_disp4d_list = []
        pers_rotf_list = []
        pers_pstat_list = []
        pers_vis_list = []
        match_weights_list = []

        has_prev_v2 = (
            isinstance(prev_state, GeoSlotStreamStateV2)
            and prev_state.inv_scalars is not None
            and prev_state.pos_3d is not None
            and prev_state.vel_3d is not None
            and prev_state.cov_3x3 is not None
        )

        if has_prev_v2:
            assert isinstance(prev_state, GeoSlotStreamStateV2)
            p_inv = prev_state.inv_scalars.float()
            p_pos = prev_state.pos_3d.float()
            p_vel = prev_state.vel_3d.float()
            p_cov = sym3_regularize(prev_state.cov_3x3.float(), eps=1e-3)
            p_disp4d = (
                prev_state.disp4d.float()
                if prev_state.disp4d is not None
                else torch.zeros_like(disp4d_view[:, 0])
            )
            p_rotf = (
                prev_state.rot_flow.float()
                if prev_state.rot_flow is not None
                else torch.zeros_like(rotf_view[:, 0])
            )
            p_pstat = (
                prev_state.p_stat.float()
                if prev_state.p_stat is not None
                else torch.full((bsz, k_ent), 0.5, device=device)
            )
            p_vis = (
                prev_state.presence_belief.float()
                if prev_state.presence_belief is not None
                else torch.full((bsz, k_ent), 0.5, device=device)
            )
            if prev_to_curr_T is not None:
                p_pos, p_vel, p_cov, p_disp4d_t, _ = transform_se3_state(
                    p_pos, p_vel, p_cov, prev_to_curr_T, world_disp_4d=p_disp4d
                )
                assert p_disp4d_t is not None
                p_disp4d = p_disp4d_t
            start_view = 0
        else:
            # Initialize persistent beliefs cleanly from view 0
            p_inv = inv_view[:, 0]
            p_pos = pos_view[:, 0]
            p_vel = vel_view[:, 0]
            p_cov = cov_view[:, 0]
            p_disp4d = disp4d_view[:, 0]
            p_rotf = rotf_view[:, 0]
            p_pstat = pstat_view[:, 0]
            p_vis = visibility[:, 0]

            # View-0 identity match weights [B, K, K+1]
            eye_k = torch.eye(k_ent, device=device, dtype=torch.float32).unsqueeze(0).expand(bsz, -1, -1)
            zeros_u = torch.zeros((bsz, k_ent, 1), device=device, dtype=torch.float32)
            match_weights_list.append(torch.cat([eye_k, zeros_u], dim=-1))
            pers_inv_list.append(p_inv)
            pers_pos_list.append(p_pos)
            pers_vel_list.append(p_vel)
            pers_cov_list.append(p_cov)
            pers_disp4d_list.append(p_disp4d)
            pers_rotf_list.append(p_rotf)
            pers_pstat_list.append(p_pstat)
            pers_vis_list.append(p_vis)
            start_view = 1

        for n in range(start_view, n_views):
            # P1.1: When continuing across overlapping streaming windows, skip double-fusing
            # already-ingested overlap prefix frames (views < skip_overlap_views) into persistent state!
            vm_n = vm_f[:, n]
            if has_prev_v2 and skip_overlap_views > 0 and n < skip_overlap_views:
                vm_n = torch.zeros_like(vm_n)
            (
                p_inv, p_pos, p_vel, p_cov,
                p_disp4d, p_rotf, p_pstat, p_vis,
                mw_n,
            ) = self._soft_match_and_fuse_step(
                p_inv, p_pos, p_vel, p_cov, p_disp4d, p_rotf, p_pstat, p_vis,
                inv_view[:, n], pos_view[:, n], vel_view[:, n], cov_view[:, n],
                disp4d_view[:, n], rotf_view[:, n], pstat_view[:, n],
                obs_state_probs[:, n], vm_n,
            )
            match_weights_list.append(mw_n)
            pers_inv_list.append(p_inv)
            pers_pos_list.append(p_pos)
            pers_vel_list.append(p_vel)
            pers_cov_list.append(p_cov)
            pers_disp4d_list.append(p_disp4d)
            pers_rotf_list.append(p_rotf)
            pers_pstat_list.append(p_pstat)
            pers_vis_list.append(p_vis)

        cross_view_match_weights = torch.stack(match_weights_list, dim=1)  # [B, N, K, K+1]
        pers_inv_pv = torch.stack(pers_inv_list, dim=1)                    # [B, N, K, D]
        pers_pos_pv = torch.stack(pers_pos_list, dim=1)                    # [B, N, K, 3]
        pers_vel_pv = torch.stack(pers_vel_list, dim=1)                    # [B, N, K, 3]
        pers_cov_pv = torch.stack(pers_cov_list, dim=1)                    # [B, N, K, 3, 3]
        pers_rotf_pv = torch.stack(pers_rotf_list, dim=1)                  # [B, N, K, H]
        pers_pstat_pv = torch.stack(pers_pstat_list, dim=1)                # [B, N, K]
        pers_vis_pv = torch.stack(pers_vis_list, dim=1)                    # [B, N, K]

        # Clip-level persistent state = final causal state after all valid views
        inv_clip = p_inv
        pos_clip = p_pos
        vel_clip = p_vel
        cov_clip = p_cov
        disp4d_clip = p_disp4d
        rotf_clip = p_rotf
        pstat_clip = p_pstat
        vis_clip = p_vis

        # 9. Optional world -> robot-base SE(3) transform (exact R x + t, R v, R Sigma R^T!)
        if world_to_base_T is not None:
            pos_clip, vel_clip, cov_clip, disp4d_t, base_valid = transform_se3_state(
                pos_clip, vel_clip, cov_clip, world_to_base_T,
                world_disp_4d=disp4d_clip, valid_mask=base_transform_valid,
            )
            assert disp4d_t is not None
            disp4d_clip = disp4d_t
            pers_pos_pv, pers_vel_pv, pers_cov_pv, _, _ = transform_se3_state(
                pers_pos_pv, pers_vel_pv, pers_cov_pv, world_to_base_T,
                valid_mask=base_transform_valid,
            )
            pos_view, vel_view, cov_view, _, _ = transform_se3_state(
                pos_view, vel_view, cov_view, world_to_base_T,
                valid_mask=base_transform_valid,
            )
        else:
            base_valid = torch.zeros((bsz,), dtype=torch.bool, device=device)

        # Declared reference frame axes & origin for directional relations & LLM slot tokens
        ref_axes, ref_origin = self._compute_ref_frame(geo_out, world_to_base_T, base_valid)

        # 10. 2 Fixed Rounds of Instruction-Conditioned SE(3)-Invariant Relational Refinement!
        inv_refined, target_logits, target_weights = self.rel_refiner(
            inv_clip, pos_clip, vel_clip, cov_clip, vis_clip, ref_axes, text_ctx,
            text_kv=t_kv_rel, text_kpm=t_kpm_rel, has_any_tok=has_any_tok_rel,
        )

        # Scene/query-level target-present vs empty logit
        tgt_slot_feat = torch.einsum("bk,bkd->bd", target_weights, inv_refined)  # [B, D]
        max_peak = (peak_prob * vm_f.unsqueeze(-1)).amax(dim=(1, 2))             # [B]
        mean_bg = (bg_assign_prob.mean(dim=(-2, -1)) * vm_f).sum(dim=1) / vm_f.sum(dim=1).clamp_min(1.0)
        top_pres = (presence_prob * vm_f.unsqueeze(-1)).amax(dim=(1, 2))         # [B]
        tgt_vis_w = (target_weights * vis_clip).sum(dim=-1)                      # [B]
        pres_in = torch.cat(
            [
                tgt_slot_feat,
                text_ctx,
                torch.stack([max_peak, mean_bg, top_pres, tgt_vis_w], dim=-1),
            ],
            dim=-1,
        )
        target_present_logit = self.present_head(pres_in).squeeze(-1)  # [B]

        # 11. Assemble LLM-facing slot_tokens [B, 32, D] & causal slot_tokens_per_view [B, N, 32, D]
        def _pack_entity_tokens(
            inv_h: torch.Tensor,
            pos_h: torch.Tensor,
            vel_h: torch.Tensor,
            cov_h: torch.Tensor,
            vis_h: torch.Tensor,
            pstat_h: torch.Tensor,
            rotf_h: torch.Tensor,
            tw_h: torch.Tensor,
        ) -> torch.Tensor:
            # Project pos/vel into declared reference frame -> exact SE(3)-invariant!
            orig_e = ref_origin.view(bsz, *([1] * (pos_h.ndim - 2)), 3)
            pos_ref = torch.einsum("bmi,b...i->b...m", ref_axes, pos_h - orig_e).clamp(-20.0, 20.0)
            vel_ref = torch.einsum("bmi,b...i->b...m", ref_axes, vel_h).clamp(-10.0, 10.0)
            cov_inv = cov3_se3_invariants(cov_h, eps=1e-4)
            geo_vec = torch.cat(
                [
                    pos_ref,
                    cov_inv,
                    vel_ref,
                    vis_h.unsqueeze(-1),
                    pstat_h.unsqueeze(-1),
                    tw_h.unsqueeze(-1),
                    rotf_h.clamp(0.0, 10.0),
                ],
                dim=-1,
            )
            return self.entity_out_norm(inv_h + self.ref_geo_enc(geo_vec))

        ent_slots_clip = _pack_entity_tokens(
            inv_refined, pos_clip, vel_clip, cov_clip, vis_clip, pstat_clip, rotf_clip, target_weights
        )  # [B, 31, D]

        # Strictly causal per-view entity slots (each view t depends ONLY on views 0..t!)
        if streaming_causal:
            ent_pv_list = []
            for n in range(n_views):
                inv_n_ref, _, tw_n = self.rel_refiner(
                    pers_inv_pv[:, n], pers_pos_pv[:, n], pers_vel_pv[:, n],
                    pers_cov_pv[:, n], pers_vis_pv[:, n], ref_axes, text_ctx,
                )
                ent_pv_list.append(
                    _pack_entity_tokens(
                        inv_n_ref, pers_pos_pv[:, n], pers_vel_pv[:, n], pers_cov_pv[:, n],
                        pers_vis_pv[:, n], pers_pstat_pv[:, n], pers_rotf_pv[:, n], tw_n,
                    )
                )
            ent_slots_per_view = torch.stack(ent_pv_list, dim=1)
        else:
            tw_pv = target_weights.unsqueeze(1).expand(bsz, n_views, k_ent)
            ent_slots_per_view = _pack_entity_tokens(
                pers_inv_pv, pers_pos_pv, pers_vel_pv, pers_cov_pv,
                pers_vis_pv, pers_pstat_pv, pers_rotf_pv, tw_pv,
            )

        cam_slot_clip, cam_slot_per_view = self._encode_camera_slot(
            geo_out, base_valid.float(), vm, streaming_causal=streaming_causal
        )

        slot_tokens = torch.cat([cam_slot_clip.unsqueeze(1), ent_slots_clip], dim=1)  # [B, 32, D]
        slot_tokens_per_view = torch.cat(
            [cam_slot_per_view.unsqueeze(2), ent_slots_per_view], dim=2
        )  # [B, N, 32, D]

        # 12. Next structured streaming state
        new_conf = torch.sigmoid(self.stream_conf_head(slot_tokens))
        prev_steps = 0 if prev_state is None else prev_state.step_count
        next_state = GeoSlotStreamStateV2(
            slot_tokens=slot_tokens,
            slot_conf=new_conf,
            step_count=prev_steps + n_views,
            inv_scalars=inv_clip,
            pos_3d=pos_clip,
            vel_3d=vel_clip,
            cov_3x3=cov_clip,
            presence_belief=vis_clip,
            disp4d=disp4d_clip,
            rot_flow=rotf_clip,
            p_stat=pstat_clip,
        )

        # Legacy diagonal cov_3d & extent_3d populated from full cov_3x3
        cov_diag = torch.diagonal(cov_clip, dim1=-2, dim2=-1).clamp(min=1e-5)
        extent_3d = torch.sqrt(cov_diag + 1e-6)

        return GeoControlSlotsV2Output(
            slot_tokens=slot_tokens,
            slot_tokens_per_view=slot_tokens_per_view,
            presence_logits=presence_logits,
            presence_prob=presence_prob,
            occlusion_prob=occlusion_prob,
            empty_prob=empty_prob,
            box_cxcywh=box_cxcywh,
            masklet_logits=masklet_logits,
            masklet_weights=masklet_weights,
            center_3d=pos_clip,
            extent_3d=extent_3d,
            cov_3d=cov_diag,
            visibility=visibility,
            rigidity_p_stat=pstat_clip,
            world_disp_4d=disp4d_clip,
            residual_rot_flow=rotf_clip,
            base_transform_valid=base_valid,
            next_state=next_state,
            inv_scalars=inv_refined,
            pos_3d=pos_clip,
            vel_3d=vel_clip,
            cov_3x3=cov_clip,
            pos_3d_per_view=pos_view,
            cov_3x3_per_view=cov_view,
            inv_scalars_per_view=inv_view,
            bg_assign_prob=bg_assign_prob,
            slot_assign_prob=slot_assign_prob,
            slot_peak_prob=peak_prob,
            target_logits=target_logits,
            target_weights=target_weights,
            target_present_logit=target_present_logit,
            cross_view_match_weights=cross_view_match_weights,
            obs_state_probs=obs_state_probs,
        )


# ---------------------------------------------------------------------------
# BS3 Intervention Supervision Loss
# ---------------------------------------------------------------------------


def soft_match_se3_slot_loss(
    out_a: GeoControlSlotsV2Output,
    out_b: GeoControlSlotsV2Output,
    T_a_to_b: torch.Tensor,         # [B, 4, 4] transforms 3D points in A's ref frame into B's ref frame
    vis_mask_a: Optional[torch.Tensor] = None,  # [B, K] bool/float visibility weight
    tau: float = 0.10,
) -> Dict[str, torch.Tensor]:
    """Soft-matched cross-view / viewpoint-change intervention loss `d_soft-match(S', T_I(S))`.

    Transforms A's structured slots into B's reference frame (`pos -> R x + t`, `cov -> R S R^T`),
    soft-matches slots by appearance + transformed 3D proximity, and penalizes:
      - Transformed 3D position discrepancy
      - Transformed 3x3 covariance discrepancy
      - Invariant scalar identity discrepancy
    """
    pos_a_in_b, _, cov_a_in_b, _, valid_t = transform_se3_state(
        out_a.pos_3d, out_a.vel_3d, out_a.cov_3x3, T_a_to_b
    )
    pos_b = out_b.pos_3d.float()
    cov_b = out_b.cov_3x3.float()

    inv_a = F.normalize(out_a.inv_scalars.float(), dim=-1)
    inv_b = F.normalize(out_b.inv_scalars.float(), dim=-1)

    # Pairwise cost matrix [B, K_a, K_b]
    dist_3d = torch.sqrt(((pos_a_in_b.unsqueeze(2) - pos_b.unsqueeze(1)) ** 2).sum(dim=-1) + 1e-6)
    app_sim = torch.bmm(inv_a, inv_b.transpose(1, 2))  # [-1, 1]
    match_logits = (app_sim - 1.5 * dist_3d.clamp(max=10.0)) / max(tau, 1e-3)
    W = F.softmax(match_logits, dim=-1)  # [B, K_a, K_b]

    # Soft-matched B targets for each A slot
    pos_b_matched = torch.einsum("bij,bjd->bid", W, pos_b)
    cov_b_matched = torch.einsum("bij,bjkl->bikl", W, cov_b)
    inv_b_matched = torch.einsum("bij,bjd->bid", W, inv_b)

    if vis_mask_a is None:
        vis_w = out_a.presence_prob.mean(dim=1).clamp(min=0.05, max=1.0)  # [B, K]
    else:
        vis_w = vis_mask_a.float()
    vis_w = vis_w * valid_t.float().unsqueeze(-1)
    denom = vis_w.sum().clamp(min=1e-6)

    l_pos = (F.smooth_l1_loss(pos_a_in_b, pos_b_matched, reduction="none").sum(dim=-1) * vis_w).sum() / denom
    l_cov = (((cov_a_in_b - cov_b_matched) ** 2).mean(dim=(-2, -1)) * vis_w).sum() / denom
    l_inv = ((1.0 - (inv_a * inv_b_matched).sum(dim=-1)) * vis_w).sum() / denom
    total = l_pos + 0.25 * l_cov + 0.5 * l_inv
    return {"total": total, "l_pos": l_pos, "l_cov": l_cov, "l_inv": l_inv}
