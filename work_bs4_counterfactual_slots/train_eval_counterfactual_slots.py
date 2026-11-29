#!/usr/bin/env python3
"""Controlled Equal-Budget Fast-Falsification Probe for Blue-Sky R4 #4:
Counterfactual Training That Requires Correct Slot Use + 20% Visual-Evidence Dropout.

Follows `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/bs4_spatial_v2_v1_codex.md`
(lines 513-530) strictly:
  - Identical gated dual-stream spatial QA decoder across all arms (Prompt L8 tokens ->
    2D Visual Cross-Attn -> exact `L16`/`L24` `GatedSlotCrossAttention` from
    `spatial_v2/native_slots.py` starting at `slot_gate=0.0`!).
  - Identical training pool (`171` K1 train rooms, `0` leaks), identical optimizer, identical
    step budget (`1,800` steps x `64` examples/step), identical clean evaluation stream on
    `28` completely unseen `dev_twins` rooms (`0%` dropout at inference!).
  - Arms (3 seeds: `17, 42, 103`):
      0. `Baseline_Standard_SFT`    : standard shuffled SFT, 0% vis dropout
      1. `CF_Twins_Only`            : paired CF twins + geometric consistency/margin + O(3)/SE(3)
                                      train-room slot counterfactuals, 0% vis dropout
      2. `CF_Twins_Plus_VisDrop20`  : Arm 1 + 20% bounded visual-evidence dropout on 35% of train
                                      examples (preserving 65% clean visual stream — Codex BS4!)
      3. `VisDrop20_Only`           : Arm 0 + 20% visual-evidence dropout on 35% of train examples
      4. `CF_Twins_Plus_VisDrop40`  : Arm 1 + 40% visual-evidence dropout sensitivity check
  - Exact Codex KILL bar (`bs4:527`):
      PROMOTE ONLY IF:
        - `both_twins_correct` improves >= +10.0 pp vs Baseline, AND
        - `overall_task_acc` improves >= +3.0 pp vs Baseline, AND
        - `ordinary_non_twin_acc` drops <= 1.0 pp vs Baseline, AND
        - Causal slot reliance confirmed (`slot_shuffle_drop` & `slot_intervention_correct_flip`).
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import random
import sys
import time
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

ROOT = Path("/scratch/jjyeung/orch_home_distill")
WORK_DIR = ROOT / "work_bs4_counterfactual_slots"
CACHE_DIR = WORK_DIR / "cache"
RESULTS_DIR = WORK_DIR / "results"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from spatial_v2.epi_adapter import RMSNorm  # noqa: E402
from spatial_v2.native_slots import GatedSlotCrossAttention  # noqa: E402

MAX_OBJ_SLOTS = 48
N_CAM_SLOTS = 32
TOTAL_SLOTS = MAX_OBJ_SLOTS + N_CAM_SLOTS  # 80 unified SE(3) GeoControlSlots
MAX_PROMPT_TOKENS = 40
CHIRAL_OPP_PERM = (2, 3, 0, 1)      # 180 deg toward <-> away
CHIRAL_MIRROR_PERM = (0, 3, 2, 1)   # O(3) gravity-plane mirror (left <-> right, front/back invariant)
BIN_FLIP_PERM = (1, 0)
MRA_THRESHOLDS = tuple(0.50 + 0.05 * i for i in range(10))  # exact VSI-Bench 10-threshold MRA


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def compute_mra(pred: float, gt: float) -> float:
    """Official VSI-Bench Mean Relative Accuracy across 10 thresholds {0.50, 0.55, ..., 0.95}."""
    denom = max(abs(float(gt)), 1e-6)
    rel_err = abs(float(pred) - float(gt)) / denom
    hits = sum(1 for th in MRA_THRESHOLDS if rel_err < (1.0 - th))
    return float(hits) / float(len(MRA_THRESHOLDS))


# ---------------------------------------------------------------------------
# Exact SE(3) & O(3) Physically Valid Slot Transforms (Train CF & Eval Interventions)
# ---------------------------------------------------------------------------


def apply_so2_yaw_rotation_slots(
    obj_mu: torch.Tensor,      # [B, K, 3]
    cam_slots: torch.Tensor,   # [B, 32, 16]
    angles: torch.Tensor,      # [B] radians around +Z gravity axis
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Exact gravity-preserving SO(2) yaw rotation around +Z (leaves ALL task answers 100% invariant!)."""
    c = torch.cos(angles)
    s = torch.sin(angles)
    # Rotate (x, y) by +angle; z untouched
    def _rot_xy(v: torch.Tensor) -> torch.Tensor:
        vx, vy, vz = v[..., 0], v[..., 1], v[..., 2]
        c_e = c.view(-1, *([1] * (v.ndim - 2)))
        s_e = s.view(-1, *([1] * (v.ndim - 2)))
        return torch.stack([c_e * vx - s_e * vy, s_e * vx + c_e * vy, vz], dim=-1)

    new_mu = _rot_xy(obj_mu)
    new_cam = cam_slots.clone()
    new_cam[..., 0:3] = _rot_xy(cam_slots[..., 0:3])
    new_cam[..., 3:6] = _rot_xy(cam_slots[..., 3:6])
    new_cam[..., 6:9] = _rot_xy(cam_slots[..., 6:9])
    new_cam[..., 9:12] = _rot_xy(cam_slots[..., 9:12])
    # yaw' = atan2(fwd_y', fwd_x')
    yaw_new = torch.atan2(new_cam[..., 4], new_cam[..., 3])
    new_cam[..., 12] = torch.sin(yaw_new)
    new_cam[..., 13] = torch.cos(yaw_new)
    return new_mu, new_cam


def apply_o3_gravity_mirror_slots(
    obj_mu: torch.Tensor,      # [B, K, 3]
    cam_slots: torch.Tensor,   # [B, 32, 16]
    mask: Optional[torch.Tensor] = None,  # [B] bool
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Exact improper O(3) reflection (x, y, z) -> (x, -y, z) preserving gravity +Z & all distances/extents.

    Mathematically exact effects:
      - Chiral 4-way quadrant: front -> front, back -> back, left <-> right (`CHIRAL_MIRROR_PERM`)
      - Camera motion yaw: clockwise (right) <-> counterclockwise (left) (`BIN_FLIP_PERM`)
      - All 3D pairwise distances, OBB extents, covariance eigenvalues, counts: 100% INVARIANT!
    """
    new_mu = obj_mu.clone()
    new_cam = cam_slots.clone()
    if mask is None:
        new_mu[..., 1] = -new_mu[..., 1]
        new_cam[..., 1] = -new_cam[..., 1]   # t_c2w.y
        new_cam[..., 4] = -new_cam[..., 4]   # cam_fwd.y
        new_cam[..., 7] = -new_cam[..., 7]   # cam_right.y
        new_cam[..., 10] = -new_cam[..., 10] # cam_down.y
        new_cam[..., 12] = -new_cam[..., 12] # sin(-yaw) = -sin(yaw)
    else:
        m_obj = mask.view(-1, 1)
        m_cam = mask.view(-1, 1)
        new_mu[..., 1] = torch.where(m_obj, -new_mu[..., 1], new_mu[..., 1])
        for col in (1, 4, 7, 10, 12):
            new_cam[..., col] = torch.where(m_cam, -new_cam[..., col], new_cam[..., col])
    return new_mu, new_cam


def apply_chiral_target_180_intervention_single(
    obj_mu: torch.Tensor,      # [K, 3]
    obj_labels: List[str],
    anchor: str,
    target: str,
) -> Tuple[torch.Tensor, bool]:
    """Never-trained physical slot intervention: reflect target 3D slot 180 deg around anchor (mu_C' = 2*mu_A - mu_C).

    Exact geometric effect on chiral 4-way quadrant (keeping RGB and prompt 100% UNCHANGED):
      front <-> back, left <-> right (`CHIRAL_OPP_PERM`)!
    """
    idx_a = [i for i, lb in enumerate(obj_labels) if lb == anchor]
    idx_c = [i for i, lb in enumerate(obj_labels) if lb == target]
    if not idx_a or not idx_c:
        return obj_mu, False
    new_mu = obj_mu.clone()
    mu_a = obj_mu[idx_a].mean(dim=0)
    for i in idx_c:
        # Reflect horizontal (x, y) across anchor while preserving vertical z
        new_mu[i, 0] = 2.0 * mu_a[0] - obj_mu[i, 0]
        new_mu[i, 1] = 2.0 * mu_a[1] - obj_mu[i, 1]
    return new_mu, True


def apply_cam_traj_reversal_single(
    cam_slots: torch.Tensor,   # [32, 16]
    fa_1idx: int,
    fb_1idx: int,
) -> torch.Tensor:
    """Never-trained physical slot intervention: reverse camera SE(3) trajectory segment [fa..fb] inside slots.

    Keeps RGB tokens and text prompt 100% UNCHANGED; exact effect flips camera yaw turn CW <-> CCW!
    """
    new_cam = cam_slots.clone()
    i0 = max(0, min(N_CAM_SLOTS - 1, min(fa_1idx, fb_1idx) - 1))
    i1 = max(0, min(N_CAM_SLOTS - 1, max(fa_1idx, fb_1idx) - 1))
    if i1 > i0:
        # Reverse pose features [0:14] across [i0..i1] while keeping slot frame timestamp col 14 intact
        seg = cam_slots[i0 : i1 + 1, :14].flip(dims=[0])
        new_cam[i0 : i1 + 1, :14] = seg
    return new_cam


def apply_relsize_extent_swap_single(
    obj_ext: torch.Tensor,     # [K, 3]
    obj_cov_inv: torch.Tensor, # [K, 4]
    obj_labels: List[str],
    obj_a: str,
    obj_b: str,
) -> Tuple[torch.Tensor, torch.Tensor, bool]:
    """Physically swap 3D metric OBB extents & cov invariants between object classes A and B."""
    idx_a = [i for i, lb in enumerate(obj_labels) if lb == obj_a]
    idx_b = [i for i, lb in enumerate(obj_labels) if lb == obj_b]
    if not idx_a or not idx_b:
        return obj_ext, obj_cov_inv, False
    new_ext = obj_ext.clone()
    new_cinv = obj_cov_inv.clone()
    # Swap max-extent exemplar stats across all instances of class A and class B
    ext_a = obj_ext[idx_a].mean(dim=0)
    ext_b = obj_ext[idx_b].mean(dim=0)
    cinv_a = obj_cov_inv[idx_a].mean(dim=0)
    cinv_b = obj_cov_inv[idx_b].mean(dim=0)
    for i in idx_a:
        new_ext[i] = ext_b
        new_cinv[i] = cinv_b
    for i in idx_b:
        new_ext[i] = ext_a
        new_cinv[i] = cinv_a
    return new_ext, new_cinv, True


# ---------------------------------------------------------------------------
# Gated Dual-Stream Spatial QA Decoder (Exact L16/L24 GatedSlotCrossAttention)
# ---------------------------------------------------------------------------


@dataclass
class DecoderConfig:
    d_model: int = 256
    slot_dim: int = 256
    n_heads: int = 8
    n_layers: int = 4
    n_slot_rel_layers: int = 2
    slot_inject_layers: Tuple[int, ...] = (1, 3)  # L16 / L24 analogue in 4-layer decoder
    d_txt_in: int = 4096
    d_vis_in: int = 1152
    dropout: float = 0.10
    init_slot_gate: float = 0.0


class SE3RelationalSlotEncoder(nn.Module):
    """Encodes object + camera SE(3) GeoControlSlots with pretrained m544 semantic alignment + pairwise 3D bias."""

    def __init__(self, slot_dim: int = 256, n_heads: int = 8, n_layers: int = 2, d_txt_in: int = 4096, d_vis_in: int = 1152) -> None:
        super().__init__()
        self.slot_dim = slot_dim
        self.n_heads = n_heads
        self.head_dim = slot_dim // n_heads

        # Object slot input: shared m544 semantic (slot_dim//2) + mask-pooled vis (slot_dim//2) +
        # SE(3) geom (3+4+3+5=15) + pretrained m544 L8 prompt-match summary (max_cos, mean_top2_cos,
        # soft_prompt_pos, mentioned_flag_logit = 4) -> 19 dims!
        self.obj_vis_proj = nn.Linear(d_vis_in, slot_dim // 2)
        self.obj_sem_down = nn.Linear(slot_dim, slot_dim // 2)
        self.obj_geom_mlp = nn.Sequential(
            nn.Linear(19, slot_dim),
            nn.GELU(),
            nn.Linear(slot_dim, slot_dim),
        )
        self.obj_fuse = nn.Sequential(
            RMSNorm(slot_dim * 2),
            nn.Linear(slot_dim * 2, slot_dim),
            nn.GELU(),
            nn.Linear(slot_dim, slot_dim),
        )

        # Camera trajectory slot input: 16 SE(3) pose dims + 2 contact-frame ordering dims = 18
        self.cam_mlp = nn.Sequential(
            nn.Linear(18, slot_dim),
            nn.GELU(),
            nn.Linear(slot_dim, slot_dim),
        )
        self.slot_type_emb = nn.Embedding(2, slot_dim)

        # Pairwise SE(3) relative geometry bias -> attention logits [n_heads] + edge value refinement [head_dim]
        # Pairwise vector: [dx, dy, dz, dist, sin(az), cos(az), dx_ext] = 7 dims
        self.pair_bias_mlp = nn.Sequential(
            nn.Linear(7, 64),
            nn.GELU(),
            nn.Linear(64, n_heads),
        )
        self.pair_val_mlp = nn.Sequential(
            nn.Linear(7, 64),
            nn.GELU(),
            nn.Linear(64, self.head_dim),
        )
        self.rel_layers = nn.ModuleList()
        for _ in range(n_layers):
            self.rel_layers.append(
                nn.ModuleDict(
                    {
                        "norm1": RMSNorm(slot_dim),
                        "qkv": nn.Linear(slot_dim, 3 * slot_dim, bias=False),
                        "out": nn.Linear(slot_dim, slot_dim, bias=False),
                        "norm2": RMSNorm(slot_dim),
                        "ffn": nn.Sequential(
                            nn.Linear(slot_dim, slot_dim * 2),
                            nn.GELU(),
                            nn.Linear(slot_dim * 2, slot_dim),
                        ),
                    }
                )
            )
        self.final_norm = RMSNorm(slot_dim)

    def forward(
        self,
        obj_valid: torch.Tensor,     # [B, K] bool
        obj_mu: torch.Tensor,        # [B, K, 3]
        obj_cov_inv: torch.Tensor,   # [B, K, 4]
        obj_ext: torch.Tensor,       # [B, K, 3]
        obj_temp: torch.Tensor,      # [B, K, 5]
        obj_vis: torch.Tensor,       # [B, K, 1152]
        obj_txt_shared: torch.Tensor,# [B, K, slot_dim] projected through shared m544 txt_proj
        obj_prompt_match: torch.Tensor,  # [B, K, 4] pretrained m544 L8 cosine prompt-alignment cues
        cam_slots: torch.Tensor,     # [B, 32, 16]
        cam_contact: torch.Tensor,   # [B, 32, 2] (is_contact, order_0_to_1)
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        B, K, _ = obj_mu.shape
        device = obj_mu.device

        # Object slots
        o_sem = torch.cat([self.obj_sem_down(obj_txt_shared), self.obj_vis_proj(obj_vis)], dim=-1)
        o_geo_raw = torch.cat([obj_mu, obj_cov_inv, obj_ext, obj_temp, obj_prompt_match], dim=-1)
        o_geo = self.obj_geom_mlp(o_geo_raw)
        h_obj = self.obj_fuse(torch.cat([o_sem, o_geo], dim=-1)) + self.slot_type_emb.weight[0].view(1, 1, -1)

        # Camera slots
        h_cam = self.cam_mlp(torch.cat([cam_slots, cam_contact], dim=-1)) + self.slot_type_emb.weight[1].view(1, 1, -1)

        h = torch.cat([h_obj, h_cam], dim=1)  # [B, 80, S]
        cam_valid = torch.ones((B, N_CAM_SLOTS), dtype=torch.bool, device=device)
        valid = torch.cat([obj_valid, cam_valid], dim=1)  # [B, 80]

        # Unified 3D world centers for pairwise SE(3) geometric bias & edge messages
        pos_all = torch.cat([obj_mu, cam_slots[..., 0:3]], dim=1)  # [B, 80, 3]
        # Pairwise delta: pos_j - pos_i [B, 80, 80, 3]
        dp = pos_all.unsqueeze(1) - pos_all.unsqueeze(2)
        dist = torch.sqrt((dp * dp).sum(dim=-1, keepdim=True) + 1e-6)
        horiz = torch.sqrt(dp[..., 0:1] ** 2 + dp[..., 1:2] ** 2 + 1e-6)
        sin_az = dp[..., 1:2] / horiz
        cos_az = dp[..., 0:1] / horiz
        # Max extent difference (0 for camera slots)
        ext_max = torch.cat(
            [obj_ext[..., 2:3], torch.zeros((B, N_CAM_SLOTS, 1), device=device, dtype=obj_ext.dtype)], dim=1
        )
        d_ext = ext_max.unsqueeze(1) - ext_max.unsqueeze(2)
        pair_feat = torch.cat([dp, dist, sin_az, cos_az, d_ext], dim=-1)  # [B, 80, 80, 7]
        pair_bias = self.pair_bias_mlp(pair_feat).permute(0, 3, 1, 2)     # [B, H, 80, 80]
        pair_val = self.pair_val_mlp(pair_feat)                           # [B, 80, 80, head_dim]

        # Key padding mask for invalid slots
        key_mask = (~valid).view(B, 1, 1, TOTAL_SLOTS)
        attn_bias = pair_bias.masked_fill(key_mask, -1e4)
        scale = 1.0 / math.sqrt(self.head_dim)

        for layer in self.rel_layers:
            x = layer["norm1"](h)
            qkv = layer["qkv"](x).view(B, TOTAL_SLOTS, 3, self.n_heads, self.head_dim)
            q, k, v = qkv.unbind(dim=2)
            q, k, v = q.transpose(1, 2), k.transpose(1, 2), v.transpose(1, 2)
            scores = torch.matmul(q, k.transpose(-1, -2)) * scale + attn_bias.to(q.dtype)
            attn = F.softmax(scores, dim=-1)
            out_v = torch.matmul(attn, v)  # [B, H, 80, Hd]
            out_e = torch.einsum("bhij,bijd->bhid", attn, pair_val.to(attn.dtype))
            out = out_v + out_e
            h = h + layer["out"](out.transpose(1, 2).contiguous().view(B, TOTAL_SLOTS, self.slot_dim))
            h = h + layer["ffn"](layer["norm2"](h))

        h = self.final_norm(h)
        h = h * valid.unsqueeze(-1).to(h.dtype)
        return h, valid


class VisualCrossAttnBlock(nn.Module):
    """Prompt self-attention + 2D visual cross-attention + FFN block (mirrors Qwen3.5 VLM layers)."""

    def __init__(self, d_model: int, n_heads: int, dropout: float = 0.10) -> None:
        super().__init__()
        self.d_model = d_model
        self.n_heads = n_heads
        self.head_dim = d_model // n_heads
        self.drop = nn.Dropout(dropout)

        self.norm_sa = RMSNorm(d_model)
        self.qkv_sa = nn.Linear(d_model, 3 * d_model, bias=False)
        self.out_sa = nn.Linear(d_model, d_model, bias=False)

        self.norm_q = RMSNorm(d_model)
        self.norm_v = RMSNorm(d_model)
        self.q_va = nn.Linear(d_model, d_model, bias=False)
        self.kv_va = nn.Linear(d_model, 2 * d_model, bias=False)
        self.out_va = nn.Linear(d_model, d_model, bias=False)

        self.norm_ff = RMSNorm(d_model)
        self.ffn = nn.Sequential(
            nn.Linear(d_model, d_model * 3),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(d_model * 3, d_model),
        )

    def forward(
        self,
        x: torch.Tensor,                 # [B, Lq, D]
        q_valid: torch.Tensor,           # [B, Lq] bool
        vis_toks: torch.Tensor,          # [B, Lv, D]
        vis_valid: torch.Tensor,         # [B, Lv] bool
    ) -> torch.Tensor:
        B, Lq, D = x.shape
        Lv = vis_toks.shape[1]

        # 1. Masked prompt self-attention
        xn = self.norm_sa(x)
        qkv = self.qkv_sa(xn).view(B, Lq, 3, self.n_heads, self.head_dim)
        q, k, v = [t.transpose(1, 2) for t in qkv.unbind(dim=2)]
        sa_mask = torch.zeros((B, 1, 1, Lq), device=x.device, dtype=x.dtype).masked_fill(~q_valid.view(B, 1, 1, Lq), -1e4)
        sa_out = F.scaled_dot_product_attention(q, k, v, attn_mask=sa_mask)
        x = x + self.drop(self.out_sa(sa_out.transpose(1, 2).contiguous().view(B, Lq, D)))

        # 2. Cross-attention to 2D visual tokens (respecting visual-evidence dropout mask!)
        qv = self.q_va(self.norm_q(x)).view(B, Lq, self.n_heads, self.head_dim).transpose(1, 2)
        kv = self.kv_va(self.norm_v(vis_toks)).view(B, Lv, 2, self.n_heads, self.head_dim)
        kv_k, kv_v = kv.unbind(dim=2)
        va_mask = torch.zeros((B, 1, 1, Lv), device=x.device, dtype=x.dtype).masked_fill(~vis_valid.view(B, 1, 1, Lv), -1e4)
        va_out = F.scaled_dot_product_attention(qv, kv_k.transpose(1, 2), kv_v.transpose(1, 2), attn_mask=va_mask)
        x = x + self.drop(self.out_va(va_out.transpose(1, 2).contiguous().view(B, Lq, D)))

        # 3. FFN
        x = x + self.drop(self.ffn(self.norm_ff(x)))
        return x


class GatedDualStreamSpatialDecoder(nn.Module):
    """End-to-End Gated Dual-Stream Spatial QA Decoder mirroring Spatial-V2 Stage-2.

    Uses exact `GatedSlotCrossAttention` from `spatial_v2/native_slots.py` at L16/L24
    analogues (layers 1 and 3) with zero-init `slot_gate = 0.0`.
    Visual-evidence dropout operates STRICTLY during `self.training == True`; inference
    (`self.eval()`) is 100% clean single-checkpoint forward with ZERO dropout!
    """

    def __init__(self, cfg: DecoderConfig) -> None:
        super().__init__()
        self.cfg = cfg
        D = cfg.d_model

        self.txt_proj = nn.Sequential(RMSNorm(cfg.d_txt_in), nn.Linear(cfg.d_txt_in, D))
        self.cls_token = nn.Parameter(torch.randn(1, 1, D) * 0.02)
        self.q_pos_emb = nn.Embedding(MAX_PROMPT_TOKENS + 1, D)

        self.vis_proj = nn.Sequential(RMSNorm(cfg.d_vis_in), nn.Linear(cfg.d_vis_in, D))
        self.vis_frame_emb = nn.Embedding(6, D)
        self.vis_patch_emb = nn.Embedding(16, D)

        self.slot_encoder = SE3RelationalSlotEncoder(
            slot_dim=cfg.slot_dim,
            n_heads=cfg.n_heads,
            n_layers=cfg.n_slot_rel_layers,
            d_txt_in=cfg.d_txt_in,
            d_vis_in=cfg.d_vis_in,
        )

        self.blocks = nn.ModuleList([VisualCrossAttnBlock(D, cfg.n_heads, cfg.dropout) for _ in range(cfg.n_layers)])

        # Exact Spatial-V2 GatedSlotCrossAttention (init_slot_gate=0.0 at Step 0; >0 models post-Step-1 warmup)
        self.slot_cross_attns = nn.ModuleDict(
            {str(lid): GatedSlotCrossAttention(lm_hidden_size=D, slot_dim=cfg.slot_dim, num_heads=cfg.n_heads) for lid in cfg.slot_inject_layers}
        )
        if cfg.init_slot_gate != 0.0:
            with torch.no_grad():
                for sca in self.slot_cross_attns.values():
                    sca.slot_gate.fill_(float(cfg.init_slot_gate))

        self.out_norm = RMSNorm(D)
        # Multi-task heads from the SAME shared fused representation
        self.head_chiral_4way = nn.Sequential(nn.Linear(D, D), nn.GELU(), nn.Linear(D, 4))
        self.head_motion_yaw_2way = nn.Sequential(nn.Linear(D, D), nn.GELU(), nn.Linear(D, 2))
        self.head_rel_size_2way = nn.Sequential(nn.Linear(D, D), nn.GELU(), nn.Linear(D, 2))
        self.head_reg_distance = nn.Sequential(nn.Linear(D, D), nn.GELU(), nn.Linear(D, 1))
        self.head_reg_size = nn.Sequential(nn.Linear(D, D), nn.GELU(), nn.Linear(D, 1))
        self.head_reg_count = nn.Sequential(nn.Linear(D, D), nn.GELU(), nn.Linear(D, 1))

        # Track last applied vis_drop count for strict unit-test verification of zero inference dropout
        self._last_dropped_vis_tokens: int = 0

    def slot_gate_values(self) -> Dict[str, float]:
        return {k: float(torch.tanh(m.slot_gate).item()) for k, m in self.slot_cross_attns.items()}

    def forward(
        self,
        prompt_toks: torch.Tensor,   # [B, L, 4096]
        prompt_lens: torch.Tensor,   # [B]
        vis_feats: torch.Tensor,     # [B, 6, 16, 1152]
        obj_valid: torch.Tensor,     # [B, 48]
        obj_mu: torch.Tensor,        # [B, 48, 3]
        obj_cov_inv: torch.Tensor,   # [B, 48, 4]
        obj_ext: torch.Tensor,       # [B, 48, 3]
        obj_temp: torch.Tensor,      # [B, 48, 5]
        obj_vis: torch.Tensor,       # [B, 48, 1152]
        obj_txt: torch.Tensor,       # [B, 48, 4096]
        cam_slots: torch.Tensor,     # [B, 32, 16]
        cam_contact: torch.Tensor,   # [B, 32, 2]
        vis_drop_rate: float = 0.0,
        vis_drop_apply_prob: float = 0.0,
    ) -> Dict[str, torch.Tensor]:
        B, L, _ = prompt_toks.shape
        device = prompt_toks.device

        # 1. Prompt stream: [CLS] + L tokens
        q = self.txt_proj(prompt_toks)
        cls = self.cls_token.expand(B, 1, -1)
        x = torch.cat([cls, q], dim=1)  # [B, L+1, D]
        pos_ids = torch.arange(L + 1, device=device)
        x = x + self.q_pos_emb(pos_ids).unsqueeze(0)

        tok_idx = torch.arange(L, device=device).unsqueeze(0)
        q_valid = torch.cat([torch.ones((B, 1), dtype=torch.bool, device=device), tok_idx < prompt_lens.unsqueeze(1)], dim=1)

        # 2. 2D visual stream [B, 96, D] + bounded visual-evidence dropout (STRICTLY train-only!)
        v = self.vis_proj(vis_feats)  # [B, 6, 16, D]
        f_emb = self.vis_frame_emb(torch.arange(6, device=device)).view(1, 6, 1, -1)
        p_emb = self.vis_patch_emb(torch.arange(16, device=device)).view(1, 1, 16, -1)
        v = (v + f_emb + p_emb).reshape(B, 96, -1)
        vis_valid = torch.ones((B, 96), dtype=torch.bool, device=device)

        if self.training and vis_drop_rate > 0.0 and vis_drop_apply_prob > 0.0:
            apply_ex = torch.rand((B,), device=device) < float(vis_drop_apply_prob)
            if apply_ex.any():
                # Drop bounded fraction `vis_drop_rate` of visual tokens on selected examples,
                # strictly retaining at least 1 token per example and leaving (1 - p_apply) clean!
                drop_mask = (torch.rand((B, 96), device=device) < float(vis_drop_rate)) & apply_ex.unsqueeze(1)
                # Guarantee never dropping all 96 tokens
                drop_mask[:, 0] = False
                vis_valid = ~drop_mask
                v = v * vis_valid.unsqueeze(-1).to(v.dtype)
                self._last_dropped_vis_tokens = int(drop_mask.sum().item())
            else:
                self._last_dropped_vis_tokens = 0
        else:
            # Strict guarantee: ZERO visual dropout at evaluation/inference time!
            self._last_dropped_vis_tokens = 0

        # 3. Pretrained m544 L8 semantic alignment between prompt tokens and object slots (ZERO GT, shared Qwen space!)
        with torch.no_grad():
            p_norm = F.normalize(prompt_toks.float(), dim=-1, eps=1e-6)  # [B, L, 4096]
            s_norm = F.normalize(obj_txt.float(), dim=-1, eps=1e-6)      # [B, K, 4096]
            cos_lk = torch.einsum("bld,bkd->blk", p_norm, s_norm)        # [B, L, K]
            p_valid_lk = (tok_idx < prompt_lens.unsqueeze(1)).unsqueeze(-1)  # [B, L, 1]
            cos_masked = cos_lk.masked_fill(~p_valid_lk, -1e4)
            max_cos, argmax_pos = cos_masked.max(dim=1)                  # [B, K]
            max_cos = max_cos.clamp(min=-1.0, max=1.0)
            # Soft attention-weighted prompt position (identifies 1st/2nd/3rd mentioned object cleanly!)
            attn_l = F.softmax(cos_masked * 12.0, dim=1)                 # [B, L, K]
            rel_pos = (torch.arange(L, device=device, dtype=torch.float32).view(1, L, 1) / prompt_lens.float().clamp(min=1.0).view(B, 1, 1))
            soft_pos = (attn_l * rel_pos).sum(dim=1)                     # [B, K] in [0, 1]
            # Per-scene z-scored cosine salience across valid slots (highlights queried slots cleanly!)
            mc_valid = max_cos.masked_fill(~obj_valid, 0.0)
            denom_k = obj_valid.float().sum(dim=1, keepdim=True).clamp(min=1.0)
            mean_k = mc_valid.sum(dim=1, keepdim=True) / denom_k
            rank_sal = (max_cos - mean_k).clamp(min=-1.0, max=1.0)
            argmax_rel = argmax_pos.float() / prompt_lens.float().clamp(min=1.0).view(B, 1)
            obj_prompt_match = torch.stack([max_cos, rank_sal, soft_pos, argmax_rel], dim=-1).to(prompt_toks.dtype)
            obj_prompt_match = obj_prompt_match * obj_valid.unsqueeze(-1).to(obj_prompt_match.dtype)

        # Project object semantic embeddings through the SHARED m544 txt_proj (same semantic space as prompt!)
        obj_txt_shared = self.txt_proj(obj_txt)

        # 4. Real SE(3) GeoControlSlots stream [B, 80, S]
        slot_tokens, _ = self.slot_encoder(
            obj_valid=obj_valid,
            obj_mu=obj_mu,
            obj_cov_inv=obj_cov_inv,
            obj_ext=obj_ext,
            obj_temp=obj_temp,
            obj_vis=obj_vis,
            obj_txt_shared=obj_txt_shared,
            obj_prompt_match=obj_prompt_match,
            cam_slots=cam_slots,
            cam_contact=cam_contact,
        )

        # 4. Dual-stream layers + exact L16/L24 GatedSlotCrossAttention!
        for lid, blk in enumerate(self.blocks):
            x = blk(x, q_valid, v, vis_valid)
            key = str(lid)
            if key in self.slot_cross_attns:
                x = self.slot_cross_attns[key](x, slot_tokens)

        h_cls = self.out_norm(x[:, 0, :])
        return {
            "chiral_4way": self.head_chiral_4way(h_cls),
            "motion_yaw_2way": self.head_motion_yaw_2way(h_cls),
            "rel_size_2way": self.head_rel_size_2way(h_cls),
            "reg_distance_m": self.head_reg_distance(h_cls).squeeze(-1),
            "reg_size_m": self.head_reg_size(h_cls).squeeze(-1),
            "reg_count": self.head_reg_count(h_cls).squeeze(-1),
        }


# ---------------------------------------------------------------------------
# Fast In-RAM Dataset & Batch Collation
# ---------------------------------------------------------------------------


class CachedSpatialDataset:
    """Loads all real Stage-1B-Geom v3 + m544 cached tensors into CPU RAM for blazing fast GPU training."""

    def __init__(self, cache_dir: Path = CACHE_DIR) -> None:
        t0 = time.perf_counter()
        self.manifest = json.loads((cache_dir / "split_manifest.json").read_text())
        self.rows: List[Dict[str, Any]] = json.loads((cache_dir / "dataset_rows.json").read_text())
        self.twin_pairs: List[Dict[str, Any]] = json.loads((cache_dir / "twin_pairs.json").read_text())
        self.slots_bundle = torch.load(cache_dir / "scene_se3_slots.pt", map_location="cpu", weights_only=False)

        # Load compact memmaps into RAM (vis: ~251 MB, prompts: ~1.8 GB)
        self.vis_tokens = torch.from_numpy(np.array(np.load(cache_dir / "vis_tokens_4x4.npy", mmap_mode="r")))
        self.prompt_tokens = torch.from_numpy(np.array(np.load(cache_dir / "prompt_l8_tokens.npy", mmap_mode="r")))
        self.prompt_lens = torch.from_numpy(np.load(cache_dir / "prompt_l8_lens.npy")).long()

        self.cap_to_idx: Dict[str, int] = self.slots_bundle["cap_to_idx"]
        self.scenes: Dict[str, Dict[str, Any]] = self.slots_bundle["scenes"]

        # Pre-stack per-capture slot tensors for O(1) vectorized batch indexing!
        n_caps = len(self.slots_bundle["captures"])
        self.obj_valid = torch.zeros((n_caps, MAX_OBJ_SLOTS), dtype=torch.bool)
        self.obj_mu = torch.zeros((n_caps, MAX_OBJ_SLOTS, 3), dtype=torch.float32)
        self.obj_cov_inv = torch.zeros((n_caps, MAX_OBJ_SLOTS, 4), dtype=torch.float32)
        self.obj_ext = torch.zeros((n_caps, MAX_OBJ_SLOTS, 3), dtype=torch.float32)
        self.obj_temp = torch.zeros((n_caps, MAX_OBJ_SLOTS, 5), dtype=torch.float32)
        self.obj_vis = torch.zeros((n_caps, MAX_OBJ_SLOTS, 1152), dtype=torch.float16)
        self.obj_txt = torch.zeros((n_caps, MAX_OBJ_SLOTS, 4096), dtype=torch.float16)
        self.cam_slots = torch.zeros((n_caps, N_CAM_SLOTS, 16), dtype=torch.float32)
        self.cap_obj_labels: List[List[str]] = [[] for _ in range(n_caps)]

        for cid, sc in self.scenes.items():
            ci = int(sc["cap_idx"])
            self.obj_valid[ci] = sc["obj_valid"]
            self.obj_mu[ci] = sc["obj_mu_world"]
            self.obj_cov_inv[ci] = sc["obj_cov_inv"]
            self.obj_ext[ci] = sc["obj_extent_3d"]
            self.obj_temp[ci] = sc["obj_temporal"]
            self.obj_vis[ci] = sc["obj_vis_feat"]
            self.obj_txt[ci] = sc["obj_txt_feat"]
            self.cam_slots[ci] = sc["cam_slots"]
            self.cap_obj_labels[ci] = sc["obj_labels"]

        # Index splits
        self.train_idxs = [r["idx"] for r in self.rows if r["split"] == "train"]
        self.dev_idxs = [r["idx"] for r in self.rows if r["split"] == "dev_twins"]
        self.train_ordinary_idxs = [
            r["idx"] for r in self.rows if r["split"] == "train" and not r["is_twin_member"]
        ]
        self.train_pairs = [p for p in self.twin_pairs if p["split"] == "train"]
        self.dev_pairs = [p for p in self.twin_pairs if p["split"] == "dev_twins"]

        # Precompute per-row numeric metadata arrays
        self.row_cap_idx = torch.tensor([self.cap_to_idx[r["canonical_scene"]] for r in self.rows], dtype=torch.long)
        self.row_prompt_uid = torch.tensor([int(r["prompt_uid"]) for r in self.rows], dtype=torch.long)
        self.row_cf = torch.tensor([r["contact_frames_0idx"] for r in self.rows], dtype=torch.long)  # [N, 6]
        self.row_cam_contact = torch.zeros((len(self.rows), N_CAM_SLOTS, 2), dtype=torch.float32)
        for i, r in enumerate(self.rows):
            cfs = r["contact_frames_0idx"]
            for rank_f, f0 in enumerate(cfs):
                f_cl = max(0, min(N_CAM_SLOTS - 1, int(f0)))
                self.row_cam_contact[i, f_cl, 0] = 1.0
                self.row_cam_contact[i, f_cl, 1] = float(rank_f) / max(1.0, float(len(cfs) - 1))

        # Precompute head_type code
        self.HEAD_TO_CODE = {
            "chiral_4way": 0,
            "motion_yaw_2way": 1,
            "rel_size_2way": 2,
            "reg_distance_m": 3,
            "reg_size_m": 4,
            "reg_count": 5,
        }
        self.row_head_code = torch.tensor([self.HEAD_TO_CODE[r["head_type"]] for r in self.rows], dtype=torch.long)
        self.row_target_cls = torch.tensor([int(r["target_cls"]) for r in self.rows], dtype=torch.long)
        self.row_target_val = torch.tensor([float(r["target_val"]) for r in self.rows], dtype=torch.float32)

        print(
            f"[DATA] Loaded cache in {time.perf_counter()-t0:.2f}s | train={len(self.train_idxs)} "
            f"(pairs={len(self.train_pairs)}) | dev_twins={len(self.dev_idxs)} (pairs={len(self.dev_pairs)})",
            flush=True,
        )

    def fetch_batch(
        self,
        idxs: Sequence[int],
        device: torch.device,
        slot_cap_override: Optional[Sequence[int]] = None,
    ) -> Dict[str, torch.Tensor]:
        idx_t = torch.tensor(list(idxs), dtype=torch.long)
        cap_t = self.row_cap_idx[idx_t]
        slot_cap_t = (
            torch.tensor(list(slot_cap_override), dtype=torch.long)
            if slot_cap_override is not None
            else cap_t
        )
        puid_t = self.row_prompt_uid[idx_t]
        cf_t = self.row_cf[idx_t]  # [B, 6]

        # Gather visual tokens for the 6 contact frames: [B, 6, 16, 1152]
        b_idx = cap_t.unsqueeze(1).expand_as(cf_t)
        vis_b = self.vis_tokens[b_idx, cf_t].to(device=device, dtype=torch.float32, non_blocking=True)

        return {
            "row_idxs": idx_t,
            "cap_idxs": cap_t,
            "prompt_toks": self.prompt_tokens[puid_t].to(device=device, dtype=torch.float32, non_blocking=True),
            "prompt_lens": self.prompt_lens[puid_t].to(device=device, non_blocking=True),
            "vis_feats": vis_b,
            "obj_valid": self.obj_valid[slot_cap_t].to(device=device, non_blocking=True),
            "obj_mu": self.obj_mu[slot_cap_t].to(device=device, non_blocking=True),
            "obj_cov_inv": self.obj_cov_inv[slot_cap_t].to(device=device, non_blocking=True),
            "obj_ext": self.obj_ext[slot_cap_t].to(device=device, non_blocking=True),
            "obj_temp": self.obj_temp[slot_cap_t].to(device=device, non_blocking=True),
            "obj_vis": self.obj_vis[slot_cap_t].to(device=device, dtype=torch.float32, non_blocking=True),
            "obj_txt": self.obj_txt[slot_cap_t].to(device=device, dtype=torch.float32, non_blocking=True),
            "cam_slots": self.cam_slots[slot_cap_t].to(device=device, non_blocking=True),
            "cam_contact": self.row_cam_contact[idx_t].to(device=device, non_blocking=True),
            "head_code": self.row_head_code[idx_t].to(device=device, non_blocking=True),
            "target_cls": self.row_target_cls[idx_t].to(device=device, non_blocking=True),
            "target_val": self.row_target_val[idx_t].to(device=device, non_blocking=True),
        }


# ---------------------------------------------------------------------------
# Losses: Standard SFT Loss vs Counterfactual Twin Consistency + Margin Loss
# ---------------------------------------------------------------------------


def compute_task_loss_per_example(
    out: Dict[str, torch.Tensor],
    head_code: torch.Tensor,
    target_cls: torch.Tensor,
    target_val: torch.Tensor,
) -> torch.Tensor:
    """Per-example task loss across all 6 unified heads (exact normalized scale)."""
    B = head_code.shape[0]
    losses = torch.zeros((B,), device=head_code.device, dtype=torch.float32)

    m0 = head_code == 0
    if m0.any():
        losses[m0] = F.cross_entropy(out["chiral_4way"][m0].float(), target_cls[m0], reduction="none")
    m1 = head_code == 1
    if m1.any():
        losses[m1] = F.cross_entropy(out["motion_yaw_2way"][m1].float(), target_cls[m1], reduction="none")
    m2 = head_code == 2
    if m2.any():
        losses[m2] = F.cross_entropy(out["rel_size_2way"][m2].float(), target_cls[m2], reduction="none")
    m3 = head_code == 3
    if m3.any():
        t3 = torch.log1p(target_val[m3].clamp(min=0.0))
        losses[m3] = 2.0 * F.smooth_l1_loss(out["reg_distance_m"][m3].float(), t3, beta=0.15, reduction="none")
    m4 = head_code == 4
    if m4.any():
        t4 = torch.log1p(target_val[m4].clamp(min=0.0))
        losses[m4] = 2.0 * F.smooth_l1_loss(out["reg_size_m"][m4].float(), t4, beta=0.10, reduction="none")
    m5 = head_code == 5
    if m5.any():
        t5 = torch.log1p(target_val[m5].clamp(min=0.0))
        losses[m5] = 2.0 * F.smooth_l1_loss(out["reg_count"][m5].float(), t5, beta=0.15, reduction="none")

    return losses


def compute_paired_cf_loss(
    logits_a: torch.Tensor,      # [P, C]
    logits_b: torch.Tensor,      # [P, C]
    y_a: torch.Tensor,           # [P]
    y_b: torch.Tensor,           # [P]
    perm: Sequence[int],         # exact geometric permutation mapping A class -> B class
    margin: float = 1.5,
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Geometric twin consistency (symmetric KL under exact permutation) + paired opposite-label margin."""
    perm_t = torch.tensor(list(perm), device=logits_a.device, dtype=torch.long)
    # Inverse permutation (all our permutations are involutions, compute explicitly anyway)
    inv_perm = torch.argsort(perm_t)

    la = logits_a.float()
    lb = logits_b.float()
    pa = F.softmax(la, dim=-1)
    pb = F.softmax(lb, dim=-1)
    log_pa = F.log_softmax(la, dim=-1)
    log_pb = F.log_softmax(lb, dim=-1)

    # Permuted probability targets with stop-gradient for stable non-collapsing consistency
    pa_to_b = pa[:, inv_perm].detach()
    pb_to_a = pb[:, perm_t].detach()
    kl_ab = F.kl_div(log_pb, pa_to_b, reduction="batchmean")
    kl_ba = F.kl_div(log_pa, pb_to_a, reduction="batchmean")
    loss_cons = 0.5 * (kl_ab + kl_ba)

    # Opposite-label margin loss ONLY where ground-truth twins have distinct answers (y_a != y_b)
    diff_mask = y_a != y_b
    if diff_mask.any():
        la_d = la[diff_mask]
        lb_d = lb[diff_mask]
        ya_d = y_a[diff_mask]
        yb_d = y_b[diff_mask]
        b_ar = torch.arange(la_d.shape[0], device=la.device)
        m_a = F.relu(float(margin) - (la_d[b_ar, ya_d] - la_d[b_ar, yb_d])).mean()
        m_b = F.relu(float(margin) - (lb_d[b_ar, yb_d] - lb_d[b_ar, ya_d])).mean()
        loss_margin = 0.5 * (m_a + m_b)
    else:
        loss_margin = torch.zeros((), device=la.device)

    return loss_cons, loss_margin


# ---------------------------------------------------------------------------
# Training Loop (Equal-Budget Controlled Arms!)
# ---------------------------------------------------------------------------


@dataclass
class ArmSpec:
    name: str
    use_cf_twins: bool
    vis_drop_rate: float
    vis_drop_apply_prob: float
    lambda_cf_cons: float = 0.50
    lambda_cf_margin: float = 0.30
    use_geom_slot_cf: bool = True
    use_so2_aug: bool = True


ARMS: List[ArmSpec] = [
    ArmSpec(
        name="Arm0_Baseline_Standard_SFT",
        use_cf_twins=False,
        vis_drop_rate=0.0,
        vis_drop_apply_prob=0.0,
        lambda_cf_cons=0.0,
        lambda_cf_margin=0.0,
        use_geom_slot_cf=False,
        use_so2_aug=False,
    ),
    ArmSpec(
        name="Arm1_CF_Twins_Only",
        use_cf_twins=True,
        vis_drop_rate=0.0,
        vis_drop_apply_prob=0.0,
        lambda_cf_cons=0.50,
        lambda_cf_margin=0.30,
        use_geom_slot_cf=True,
        use_so2_aug=True,
    ),
    ArmSpec(
        name="Arm2_CF_Twins_Plus_VisDrop20",
        use_cf_twins=True,
        vis_drop_rate=0.20,
        vis_drop_apply_prob=0.35,
        lambda_cf_cons=0.50,
        lambda_cf_margin=0.30,
        use_geom_slot_cf=True,
        use_so2_aug=True,
    ),
    ArmSpec(
        name="Arm2b_VisDrop20_Only",
        use_cf_twins=False,
        vis_drop_rate=0.20,
        vis_drop_apply_prob=0.35,
        lambda_cf_cons=0.0,
        lambda_cf_margin=0.0,
        use_geom_slot_cf=False,
        use_so2_aug=False,
    ),
    ArmSpec(
        name="Arm3_CF_Twins_Plus_VisDrop40",
        use_cf_twins=True,
        vis_drop_rate=0.40,
        vis_drop_apply_prob=0.35,
        lambda_cf_cons=0.50,
        lambda_cf_margin=0.30,
        use_geom_slot_cf=True,
        use_so2_aug=True,
    ),
]


def train_one_arm(
    ds: CachedSpatialDataset,
    arm: ArmSpec,
    seed: int,
    total_steps: int,
    batch_size: int,
    lr: float,
    device: torch.device,
    init_slot_gate: float = 0.25,
) -> Tuple[GatedDualStreamSpatialDecoder, Dict[str, Any]]:
    seed_everything(seed)
    rng = random.Random(seed + 10007)

    cfg = DecoderConfig(init_slot_gate=init_slot_gate)
    model = GatedDualStreamSpatialDecoder(cfg).to(device)

    # Separate no-weight-decay group for slot_gate (exact Spatial-V2 Stage-2 convention)
    gate_params = []
    other_params = []
    for n, p in model.named_parameters():
        if "slot_gate" in n or "norm" in n or n.endswith(".bias"):
            gate_params.append(p)
        else:
            other_params.append(p)
    optimizer = torch.optim.AdamW(
        [
            {"params": other_params, "weight_decay": 0.01},
            {"params": gate_params, "weight_decay": 0.0},
        ],
        lr=lr,
    )

    # Pre-split training pairs by twin_type for balanced counterfactual batching
    pairs_by_type: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for p in ds.train_pairs:
        pairs_by_type[p["twin_type"]].append(p)

    # Chiral train rows with left/right labels (ideal for O(3) mirror slot counterfactuals!)
    train_chiral_lr = [i for i in ds.train_idxs if ds.rows[i]["head_type"] == "chiral_4way" and ds.rows[i]["target_cls"] in (1, 3)]
    train_mot_yaw = [i for i in ds.train_idxs if ds.rows[i]["head_type"] == "motion_yaw_2way"]
    train_rel_size = [i for i in ds.train_idxs if ds.rows[i]["head_type"] == "rel_size_2way"]

    t0 = time.perf_counter()
    model.train()
    loss_hist: List[float] = []

    for step in range(total_steps):
        # Cosine LR schedule with 100-step linear warmup (identical across all arms!)
        warmup = min(100, total_steps // 10)
        if step < warmup:
            mult = float(step + 1) / float(max(1, warmup))
        else:
            prog = float(step - warmup) / float(max(1, total_steps - warmup))
            mult = 0.05 + 0.95 * 0.5 * (1.0 + math.cos(math.pi * prog))
        for pg in optimizer.param_groups:
            pg["lr"] = lr * mult

        if not arm.use_cf_twins:
            # Standard shuffled SFT batch of exact size `batch_size` (64)
            b_idxs = [rng.choice(ds.train_idxs) for _ in range(batch_size)]
            batch = ds.fetch_batch(b_idxs, device)
            with torch.amp.autocast("cuda", dtype=torch.bfloat16):
                out = model(
                    prompt_toks=batch["prompt_toks"],
                    prompt_lens=batch["prompt_lens"],
                    vis_feats=batch["vis_feats"],
                    obj_valid=batch["obj_valid"],
                    obj_mu=batch["obj_mu"],
                    obj_cov_inv=batch["obj_cov_inv"],
                    obj_ext=batch["obj_ext"],
                    obj_temp=batch["obj_temp"],
                    obj_vis=batch["obj_vis"],
                    obj_txt=batch["obj_txt"],
                    cam_slots=batch["cam_slots"],
                    cam_contact=batch["cam_contact"],
                    vis_drop_rate=arm.vis_drop_rate,
                    vis_drop_apply_prob=arm.vis_drop_apply_prob,
                )
                per_ex = compute_task_loss_per_example(out, batch["head_code"], batch["target_cls"], batch["target_val"])
                loss = per_ex.mean()
        else:
            # Equal-budget `batch_size = 64` examples matching exact natural train split ratio
            # (~46.9% twin-family examples = 30 examples = 15 pairs, ~53.1% non-twin/ordinary = 34 examples — ZERO upsampling confound!):
            #   - 9 natural counterfactual twin pairs (18 examples: 3 chiral_180, 3 motion_yaw, 3 rel_size)
            #   - 6 physically valid O(3)/SE(3) same-RGB slot-counterfactual pairs (12 examples:
            #       2 chiral O(3) mirror, 2 motion_yaw O(3) mirror, 2 rel_size 3D extent-swap)
            #   - 34 ordinary / standalone training examples (preserving identical 53.1% ordinary stream!)
            n_nat_c, n_nat_m, n_nat_r = 3, 3, 3
            n_geo_c, n_geo_m, n_geo_r = (2, 2, 2) if arm.use_geom_slot_cf else (0, 0, 0)
            n_paired_ex = 2 * (n_nat_c + n_nat_m + n_nat_r + n_geo_c + n_geo_m + n_geo_r)
            n_ord = batch_size - n_paired_ex
            assert n_ord >= 30

            nat_c = [rng.choice(pairs_by_type["chiral_180"]) for _ in range(n_nat_c)]
            nat_m = [rng.choice(pairs_by_type["motion_yaw_reversal"]) for _ in range(n_nat_m)]
            nat_r = [rng.choice(pairs_by_type["rel_size_swap"]) for _ in range(n_nat_r)]

            geo_c_idxs = [rng.choice(train_chiral_lr) for _ in range(n_geo_c)]
            geo_m_idxs = [rng.choice(train_mot_yaw) for _ in range(n_geo_m)]
            geo_r_idxs = [rng.choice(train_rel_size) for _ in range(n_geo_r)]

            ord_idxs = [rng.choice(ds.train_ordinary_idxs) for _ in range(n_ord)]

            b_idxs: List[int] = []
            # Layout: [nat_c A.. | nat_c B.. | nat_m A.. | nat_m B.. | nat_r A.. | nat_r B.. |
            #          geo_c A.. | geo_c B.. | geo_m A.. | geo_m B.. | geo_r A.. | geo_r B.. | ord..]
            b_idxs += [p["idx_a"] for p in nat_c] + [p["idx_b"] for p in nat_c]
            b_idxs += [p["idx_a"] for p in nat_m] + [p["idx_b"] for p in nat_m]
            b_idxs += [p["idx_a"] for p in nat_r] + [p["idx_b"] for p in nat_r]
            b_idxs += geo_c_idxs + geo_c_idxs
            b_idxs += geo_m_idxs + geo_m_idxs
            b_idxs += geo_r_idxs + geo_r_idxs
            b_idxs += ord_idxs
            assert len(b_idxs) == batch_size

            batch = ds.fetch_batch(b_idxs, device)
            obj_mu = batch["obj_mu"]
            obj_cov_inv = batch["obj_cov_inv"]
            obj_ext = batch["obj_ext"]
            cam_slots = batch["cam_slots"]
            target_cls = batch["target_cls"].clone()

            # Apply exact O(3) / extent-swap slot counterfactuals to the B-half of the geo pairs!
            # Notice V_vis and T_prompt are 100% IDENTICAL between A and B -> ZERO 2D visual shortcut can solve them!
            off = 2 * (n_nat_c + n_nat_m + n_nat_r)
            if arm.use_geom_slot_cf:
                # 1. Chiral O(3) mirror on [off + n_geo_c : off + 2*n_geo_c]
                s_gc_a, s_gc_b = off, off + n_geo_c
                m_mirror = torch.zeros((batch_size,), dtype=torch.bool, device=device)
                m_mirror[s_gc_b : s_gc_b + n_geo_c] = True
                # Update mirrored target labels: left(3) <-> right(1)
                for j in range(n_geo_c):
                    orig_y = int(target_cls[s_gc_a + j].item())
                    target_cls[s_gc_b + j] = CHIRAL_MIRROR_PERM[orig_y]

                # 2. Motion yaw O(3) mirror on [s_gm_b : s_gm_b + n_geo_m]
                s_gm_a = s_gc_b + n_geo_c
                s_gm_b = s_gm_a + n_geo_m
                m_mirror[s_gm_b : s_gm_b + n_geo_m] = True
                for j in range(n_geo_m):
                    orig_y = int(target_cls[s_gm_a + j].item())
                    target_cls[s_gm_b + j] = 1 - orig_y

                obj_mu, cam_slots = apply_o3_gravity_mirror_slots(obj_mu, cam_slots, mask=m_mirror)

                # 3. Relative-size 3D extent-swap on [s_gr_b : s_gr_b + n_geo_r]
                s_gr_a = s_gm_b + n_geo_m
                s_gr_b = s_gr_a + n_geo_r
                swapped_ok = []
                for j in range(n_geo_r):
                    r_info = ds.rows[geo_r_idxs[j]]
                    ci = int(batch["cap_idxs"][s_gr_b + j].item())
                    ne, nci, ok = apply_relsize_extent_swap_single(
                        obj_ext[s_gr_b + j],
                        obj_cov_inv[s_gr_b + j],
                        ds.cap_obj_labels[ci],
                        r_info["meta"]["obj_a"],
                        r_info["meta"]["obj_b"],
                    )
                    if ok:
                        obj_ext[s_gr_b + j] = ne
                        obj_cov_inv[s_gr_b + j] = nci
                        target_cls[s_gr_b + j] = 1 - int(target_cls[s_gr_a + j].item())
                    swapped_ok.append(ok)

            # Random SO(2) gravity-preserving yaw augmentation on train slots (preserves ALL answers!)
            if arm.use_so2_aug:
                angles = (torch.rand((batch_size,), device=device) * 2.0 - 1.0) * math.pi
                obj_mu, cam_slots = apply_so2_yaw_rotation_slots(obj_mu, cam_slots, angles)

            with torch.amp.autocast("cuda", dtype=torch.bfloat16):
                out = model(
                    prompt_toks=batch["prompt_toks"],
                    prompt_lens=batch["prompt_lens"],
                    vis_feats=batch["vis_feats"],
                    obj_valid=batch["obj_valid"],
                    obj_mu=obj_mu,
                    obj_cov_inv=obj_cov_inv,
                    obj_ext=obj_ext,
                    obj_temp=batch["obj_temp"],
                    obj_vis=batch["obj_vis"],
                    obj_txt=batch["obj_txt"],
                    cam_slots=cam_slots,
                    cam_contact=batch["cam_contact"],
                    vis_drop_rate=arm.vis_drop_rate,
                    vis_drop_apply_prob=arm.vis_drop_apply_prob,
                )
                per_ex = compute_task_loss_per_example(out, batch["head_code"], target_cls, batch["target_val"])
                loss_task = per_ex.mean()

                # Compute paired geometric consistency + opposite-label margin losses across twin blocks
                cons_terms: List[torch.Tensor] = []
                marg_terms: List[torch.Tensor] = []

                # Natural Chiral 180 twins
                c0, c1 = 0, n_nat_c
                lc, lm = compute_paired_cf_loss(
                    out["chiral_4way"][c0:c1], out["chiral_4way"][c1 : c1 + n_nat_c],
                    target_cls[c0:c1], target_cls[c1 : c1 + n_nat_c], CHIRAL_OPP_PERM
                )
                cons_terms.append(lc); marg_terms.append(lm)

                # Natural Motion Yaw Reversal twins
                m0 = 2 * n_nat_c
                m1 = m0 + n_nat_m
                lc, lm = compute_paired_cf_loss(
                    out["motion_yaw_2way"][m0:m1], out["motion_yaw_2way"][m1 : m1 + n_nat_m],
                    target_cls[m0:m1], target_cls[m1 : m1 + n_nat_m], BIN_FLIP_PERM
                )
                cons_terms.append(lc); marg_terms.append(lm)

                # Natural Relative-Size Order-Swap twins
                r0 = m1 + n_nat_m
                r1 = r0 + n_nat_r
                lc, lm = compute_paired_cf_loss(
                    out["rel_size_2way"][r0:r1], out["rel_size_2way"][r1 : r1 + n_nat_r],
                    target_cls[r0:r1], target_cls[r1 : r1 + n_nat_r], BIN_FLIP_PERM
                )
                cons_terms.append(lc); marg_terms.append(lm)

                # Same-RGB O(3) / SE(3) Slot-Geometry Counterfactual twins
                if arm.use_geom_slot_cf:
                    lc, lm = compute_paired_cf_loss(
                        out["chiral_4way"][s_gc_a : s_gc_a + n_geo_c], out["chiral_4way"][s_gc_b : s_gc_b + n_geo_c],
                        target_cls[s_gc_a : s_gc_a + n_geo_c], target_cls[s_gc_b : s_gc_b + n_geo_c], CHIRAL_MIRROR_PERM
                    )
                    cons_terms.append(lc); marg_terms.append(lm)

                    lc, lm = compute_paired_cf_loss(
                        out["motion_yaw_2way"][s_gm_a : s_gm_a + n_geo_m], out["motion_yaw_2way"][s_gm_b : s_gm_b + n_geo_m],
                        target_cls[s_gm_a : s_gm_a + n_geo_m], target_cls[s_gm_b : s_gm_b + n_geo_m], BIN_FLIP_PERM
                    )
                    cons_terms.append(lc); marg_terms.append(lm)

                    ok_j = [j for j, flag in enumerate(swapped_ok) if flag]
                    if ok_j:
                        ia = torch.tensor([s_gr_a + j for j in ok_j], device=device)
                        ib = torch.tensor([s_gr_b + j for j in ok_j], device=device)
                        lc, lm = compute_paired_cf_loss(
                            out["rel_size_2way"][ia], out["rel_size_2way"][ib],
                            target_cls[ia], target_cls[ib], BIN_FLIP_PERM
                        )
                        cons_terms.append(lc); marg_terms.append(lm)

                loss_cons = torch.stack(cons_terms).mean()
                loss_marg = torch.stack(marg_terms).mean()
                loss = loss_task + arm.lambda_cf_cons * loss_cons + arm.lambda_cf_margin * loss_marg

        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
        optimizer.step()
        loss_hist.append(float(loss.item()))

    train_info = {
        "arm": arm.name,
        "seed": seed,
        "steps": total_steps,
        "batch_size": batch_size,
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "final_loss_avg50": round(float(np.mean(loss_hist[-50:])), 4),
        "slot_gates": model.slot_gate_values(),
    }
    return model, train_info


# ---------------------------------------------------------------------------
# Clean Unseen `dev_twins` Evaluation & Causal Slot Intervention Suite
# ---------------------------------------------------------------------------


@torch.no_grad()
def predict_rows_clean(
    model: GatedDualStreamSpatialDecoder,
    ds: CachedSpatialDataset,
    idxs: Sequence[int],
    device: torch.device,
    slot_cap_override: Optional[Sequence[int]] = None,
    o3_mirror: bool = False,
    so2_rot_rad: Optional[float] = None,
    extent_swap_rows: bool = False,
    chiral_target_180: bool = False,
    cam_traj_reverse: bool = False,
) -> Dict[int, Dict[str, Any]]:
    """Strict clean evaluation (`model.eval()`, ZERO visual dropout!)."""
    model.eval()
    preds: Dict[int, Dict[str, Any]] = {}
    bs = 128

    for start in range(0, len(idxs), bs):
        sub_idxs = list(idxs[start : start + bs])
        sub_ov = list(slot_cap_override[start : start + bs]) if slot_cap_override is not None else None
        batch = ds.fetch_batch(sub_idxs, device, slot_cap_override=sub_ov)
        obj_mu = batch["obj_mu"]
        obj_cov_inv = batch["obj_cov_inv"]
        obj_ext = batch["obj_ext"]
        cam_slots = batch["cam_slots"]

        if o3_mirror:
            obj_mu, cam_slots = apply_o3_gravity_mirror_slots(obj_mu, cam_slots)
        if so2_rot_rad is not None:
            angles = torch.full((len(sub_idxs),), float(so2_rot_rad), device=device)
            obj_mu, cam_slots = apply_so2_yaw_rotation_slots(obj_mu, cam_slots, angles)

        swap_flags = [False] * len(sub_idxs)
        if extent_swap_rows:
            for j, ridx in enumerate(sub_idxs):
                r = ds.rows[ridx]
                if r["head_type"] == "rel_size_2way":
                    ci = int(batch["cap_idxs"][j].item())
                    ne, nci, ok = apply_relsize_extent_swap_single(
                        obj_ext[j], obj_cov_inv[j], ds.cap_obj_labels[ci], r["meta"]["obj_a"], r["meta"]["obj_b"]
                    )
                    if ok:
                        obj_ext[j] = ne
                        obj_cov_inv[j] = nci
                        swap_flags[j] = True
        if chiral_target_180:
            for j, ridx in enumerate(sub_idxs):
                r = ds.rows[ridx]
                if r["head_type"] == "chiral_4way":
                    ci = int(batch["cap_idxs"][j].item())
                    nmu, ok = apply_chiral_target_180_intervention_single(
                        obj_mu[j], ds.cap_obj_labels[ci], r["meta"]["anchor"], r["meta"]["target"]
                    )
                    if ok:
                        obj_mu[j] = nmu
                        swap_flags[j] = True
        if cam_traj_reverse:
            for j, ridx in enumerate(sub_idxs):
                r = ds.rows[ridx]
                if r["head_type"] == "motion_yaw_2way":
                    cam_slots[j] = apply_cam_traj_reversal_single(
                        cam_slots[j], int(r["meta"]["fa"]), int(r["meta"]["fb"])
                    )
                    swap_flags[j] = True

        out = model(
            prompt_toks=batch["prompt_toks"],
            prompt_lens=batch["prompt_lens"],
            vis_feats=batch["vis_feats"],
            obj_valid=batch["obj_valid"],
            obj_mu=obj_mu,
            obj_cov_inv=obj_cov_inv,
            obj_ext=obj_ext,
            obj_temp=batch["obj_temp"],
            obj_vis=batch["obj_vis"],
            obj_txt=batch["obj_txt"],
            cam_slots=cam_slots,
            cam_contact=batch["cam_contact"],
            vis_drop_rate=0.0,
            vis_drop_apply_prob=0.0,
        )
        assert model._last_dropped_vis_tokens == 0, "FATAL: visual dropout triggered during eval!"

        c_pred = out["chiral_4way"].argmax(dim=-1).cpu().tolist()
        m_pred = out["motion_yaw_2way"].argmax(dim=-1).cpu().tolist()
        r_pred = out["rel_size_2way"].argmax(dim=-1).cpu().tolist()
        d_pred = torch.expm1(out["reg_distance_m"].float().clamp(min=-2.0, max=6.0)).cpu().tolist()
        s_pred = torch.expm1(out["reg_size_m"].float().clamp(min=-2.0, max=4.0)).cpu().tolist()
        k_pred = torch.expm1(out["reg_count"].float().clamp(min=-2.0, max=6.0)).cpu().tolist()

        for j, ridx in enumerate(sub_idxs):
            row = ds.rows[ridx]
            ht = row["head_type"]
            if ht == "chiral_4way":
                acc = 1.0 if c_pred[j] == int(row["target_cls"]) else 0.0
                p_val: Any = int(c_pred[j])
            elif ht == "motion_yaw_2way":
                acc = 1.0 if m_pred[j] == int(row["target_cls"]) else 0.0
                p_val = int(m_pred[j])
            elif ht == "rel_size_2way":
                acc = 1.0 if r_pred[j] == int(row["target_cls"]) else 0.0
                p_val = int(r_pred[j])
            elif ht == "reg_distance_m":
                acc = compute_mra(d_pred[j], float(row["target_val"]))
                p_val = float(d_pred[j])
            elif ht == "reg_size_m":
                acc = compute_mra(s_pred[j], float(row["target_val"]))
                p_val = float(s_pred[j])
            elif ht == "reg_count":
                acc = compute_mra(k_pred[j], float(row["target_val"]))
                p_val = float(k_pred[j])
            else:
                raise RuntimeError(f"Unknown head_type {ht}")
            preds[ridx] = {"pred": p_val, "acc": float(acc), "swapped_ok": swap_flags[j]}

    return preds


def evaluate_model_full(
    model: GatedDualStreamSpatialDecoder,
    ds: CachedSpatialDataset,
    device: torch.device,
) -> Dict[str, Any]:
    """Run clean eval + cross-scene slot shuffle + exact geometric slot interventions on unseen `dev_twins`."""
    dev_idxs = ds.dev_idxs
    dev_pairs = ds.dev_pairs

    # 1. Clean evaluation (ZERO dropout!)
    clean = predict_rows_clean(model, ds, dev_idxs, device)

    def _summarize_metrics(pred_map: Dict[int, Dict[str, Any]]) -> Dict[str, float]:
        overall = 100.0 * float(np.mean([pred_map[i]["acc"] for i in dev_idxs]))
        e05_exact = 100.0 * float(
            np.mean([pred_map[i]["acc"] for i in dev_idxs if ds.rows[i]["source"] == "e05_v2_exact"])
        )
        ord_idxs = [i for i in dev_idxs if ds.rows[i]["is_ordinary_non_twin"]]
        ordinary = 100.0 * float(np.mean([pred_map[i]["acc"] for i in ord_idxs]))

        # Both-twins-correct across ALL unseen counterfactual twin pairs
        both_all = []
        both_by_type: Dict[str, List[float]] = defaultdict(list)
        both_chiral_nonprior: List[float] = []
        both_mot_exact_e05: List[float] = []
        for p in dev_pairs:
            ok_both = 1.0 if (pred_map[p["idx_a"]]["acc"] >= 0.999 and pred_map[p["idx_b"]]["acc"] >= 0.999) else 0.0
            both_all.append(ok_both)
            both_by_type[p["twin_type"]].append(ok_both)
            if p["twin_type"] == "chiral_180" and p["is_non_prior"]:
                both_chiral_nonprior.append(ok_both)
            if p["twin_type"] == "motion_yaw_reversal" and p["is_exact_e05_pair"]:
                both_mot_exact_e05.append(ok_both)

        # Per-family accuracy breakdown
        fam_scores: Dict[str, List[float]] = defaultdict(list)
        for i in dev_idxs:
            fam_scores[ds.rows[i]["task_family"]].append(pred_map[i]["acc"])

        res = {
            "both_twins_correct": round(100.0 * float(np.mean(both_all)), 3),
            "overall_task_acc": round(overall, 3),
            "overall_e05_exact_acc": round(e05_exact, 3),
            "ordinary_non_twin_acc": round(ordinary, 3),
            "both_chiral_180": round(100.0 * float(np.mean(both_by_type["chiral_180"])), 3),
            "both_chiral_nonprior": round(100.0 * float(np.mean(both_chiral_nonprior)), 3),
            "both_motion_yaw": round(100.0 * float(np.mean(both_by_type["motion_yaw_reversal"])), 3),
            "both_motion_yaw_exact_e05": round(100.0 * float(np.mean(both_mot_exact_e05)), 3) if both_mot_exact_e05 else 0.0,
            "both_rel_size_swap": round(100.0 * float(np.mean(both_by_type["rel_size_swap"])), 3),
            "per_family_acc": {k: round(100.0 * float(np.mean(v)), 2) for k, v in sorted(fam_scores.items())},
        }
        return res

    clean_m = _summarize_metrics(clean)

    # 2. Cross-Scene Slot Shuffle (deterministic derangement across different unseen dev_twins rooms!)
    dev_caps = sorted(set(int(ds.row_cap_idx[i].item()) for i in dev_idxs))
    # Shift each capture by half-cycle so every scene receives a completely different room's GeoControlSlots
    shift = max(1, len(dev_caps) // 2)
    cap_derange = {c: dev_caps[(k + shift) % len(dev_caps)] for k, c in enumerate(dev_caps)}
    shuf_caps = [cap_derange[int(ds.row_cap_idx[i].item())] for i in dev_idxs]
    shuf = predict_rows_clean(model, ds, dev_idxs, device, slot_cap_override=shuf_caps)
    shuf_m = _summarize_metrics(shuf)

    # 3. Matched Physical Slot Interventions (ZERO text change, ZERO RGB change!)
    # (a) O(3) gravity-plane mirror on ALL dev chiral + motion_yaw rows
    chiral_dev = [i for i in dev_idxs if ds.rows[i]["head_type"] == "chiral_4way"]
    motyaw_dev = [i for i in dev_idxs if ds.rows[i]["head_type"] == "motion_yaw_2way"]
    relsize_dev = [i for i in dev_idxs if ds.rows[i]["head_type"] == "rel_size_2way"]

    mir_c = predict_rows_clean(model, ds, chiral_dev, device, o3_mirror=True)
    mir_m = predict_rows_clean(model, ds, motyaw_dev, device, o3_mirror=True)
    swp_r = predict_rows_clean(model, ds, relsize_dev, device, extent_swap_rows=True)
    # NEVER-TRAINED physical slot interventions (zero train/eval intervention overlap!)
    t180_c = predict_rows_clean(model, ds, chiral_dev, device, chiral_target_180=True)
    crev_m = predict_rows_clean(model, ds, motyaw_dev, device, cam_traj_reverse=True)

    # Also SO(2) yaw rotation invariance diagnostic (exact 90 deg rotation -> answer MUST NOT change!)
    rot_c = predict_rows_clean(model, ds, chiral_dev, device, so2_rot_rad=math.pi * 0.5)

    # Compute exact CORRECT flip rates (NOT arbitrary flip rate!)
    # 1. Never-trained chiral target-180 reflection around anchor: flips front<->back, left<->right
    unseen_t180_correct_flip = []
    for i in chiral_dev:
        if not t180_c[i]["swapped_ok"]:
            continue
        y = int(ds.rows[i]["target_cls"])
        y_opp = CHIRAL_OPP_PERM[y]
        p_cl = int(clean[i]["pred"])
        p_t180 = int(t180_c[i]["pred"])
        unseen_t180_correct_flip.append(1.0 if (p_cl == y and p_t180 == y_opp) else 0.0)

    # 2. Never-trained camera trajectory segment reversal inside slots (unchanged RGB/prompt): flips CW<->CCW
    unseen_crev_correct_flip = []
    for i in motyaw_dev:
        y = int(ds.rows[i]["target_cls"])
        y_opp = 1 - y
        p_cl = int(clean[i]["pred"])
        p_cr = int(crev_m[i]["pred"])
        unseen_crev_correct_flip.append(1.0 if (p_cl == y and p_cr == y_opp) else 0.0)

    unseen_interv_all = unseen_t180_correct_flip + unseen_crev_correct_flip

    # Chiral left/right rows: under O(3) mirror, new true label = CHIRAL_MIRROR_PERM[y] != y
    c_lr_flip_correct = []
    c_lr_flip_cond = []
    c_fb_stay_correct = []
    c_fb_spurious_flip = []
    for i in chiral_dev:
        y = int(ds.rows[i]["target_cls"])
        y_mir = CHIRAL_MIRROR_PERM[y]
        p_cl = int(clean[i]["pred"])
        p_mr = int(mir_c[i]["pred"])
        if y in (1, 3):  # left/right -> MUST flip to opposite
            ok_new = 1.0 if (p_cl == y and p_mr == y_mir) else 0.0
            c_lr_flip_correct.append(ok_new)
            if p_cl == y:
                c_lr_flip_cond.append(1.0 if p_mr == y_mir else 0.0)
        else:  # front/back -> MUST stay invariant under mirror!
            c_fb_stay_correct.append(1.0 if (p_cl == y and p_mr == y) else 0.0)
            c_fb_spurious_flip.append(1.0 if p_mr != p_cl else 0.0)

    # Motion yaw rows: under O(3) mirror, new true label = 1 - y
    m_flip_correct = []
    m_flip_cond = []
    for i in motyaw_dev:
        y = int(ds.rows[i]["target_cls"])
        y_mir = 1 - y
        p_cl = int(clean[i]["pred"])
        p_mr = int(mir_m[i]["pred"])
        m_flip_correct.append(1.0 if (p_cl == y and p_mr == y_mir) else 0.0)
        if p_cl == y:
            m_flip_cond.append(1.0 if p_mr == y_mir else 0.0)

    # Rel-size rows with valid extent swap: new true label = 1 - y
    r_flip_correct = []
    r_flip_cond = []
    for i in relsize_dev:
        if not swp_r[i]["swapped_ok"]:
            continue
        y = int(ds.rows[i]["target_cls"])
        y_swp = 1 - y
        p_cl = int(clean[i]["pred"])
        p_sw = int(swp_r[i]["pred"])
        r_flip_correct.append(1.0 if (p_cl == y and p_sw == y_swp) else 0.0)
        if p_cl == y:
            r_flip_cond.append(1.0 if p_sw == y_swp else 0.0)

    # SO(2) 90-deg rotation invariance on chiral dev rows (predictions should remain stable!)
    so2_invar = 100.0 * float(np.mean([1.0 if rot_c[i]["pred"] == clean[i]["pred"] else 0.0 for i in chiral_dev]))

    all_correct_flip = c_lr_flip_correct + m_flip_correct + r_flip_correct
    all_correct_flip_cond = c_lr_flip_cond + m_flip_cond + r_flip_cond

    return {
        "clean": clean_m,
        "slot_shuffled": shuf_m,
        "slot_shuffle_drop_overall_pp": round(clean_m["overall_task_acc"] - shuf_m["overall_task_acc"], 3),
        "slot_shuffle_drop_both_twins_pp": round(clean_m["both_twins_correct"] - shuf_m["both_twins_correct"], 3),
        "slot_shuffle_drop_ordinary_pp": round(clean_m["ordinary_non_twin_acc"] - shuf_m["ordinary_non_twin_acc"], 3),
        "interventions": {
            "correct_flip_all_pct": round(100.0 * float(np.mean(all_correct_flip)), 3),
            "correct_flip_cond_clean_pct": round(100.0 * float(np.mean(all_correct_flip_cond)), 3) if all_correct_flip_cond else 0.0,
            "never_trained_correct_flip_pct": round(100.0 * float(np.mean(unseen_interv_all)), 3) if unseen_interv_all else 0.0,
            "never_trained_chiral_t180_pct": round(100.0 * float(np.mean(unseen_t180_correct_flip)), 3) if unseen_t180_correct_flip else 0.0,
            "never_trained_cam_rev_pct": round(100.0 * float(np.mean(unseen_crev_correct_flip)), 3) if unseen_crev_correct_flip else 0.0,
            "chiral_lr_mirror_correct_flip_pct": round(100.0 * float(np.mean(c_lr_flip_correct)), 3),
            "chiral_fb_mirror_stay_correct_pct": round(100.0 * float(np.mean(c_fb_stay_correct)), 3),
            "chiral_fb_spurious_flip_pct": round(100.0 * float(np.mean(c_fb_spurious_flip)), 3),
            "motion_yaw_mirror_correct_flip_pct": round(100.0 * float(np.mean(m_flip_correct)), 3),
            "relsize_extent_swap_correct_flip_pct": round(100.0 * float(np.mean(r_flip_correct)), 3) if r_flip_correct else 0.0,
            "so2_90deg_invariance_pct": round(so2_invar, 3),
            "n_chiral_lr": len(c_lr_flip_correct),
            "n_motion_yaw": len(m_flip_correct),
            "n_relsize_swapped": len(r_flip_correct),
            "n_never_trained_t180": len(unseen_t180_correct_flip),
            "n_never_trained_cam_rev": len(unseen_crev_correct_flip),
        },
        "slot_gates": model.slot_gate_values(),
    }


def aggregate_seeds(per_seed: List[Dict[str, Any]]) -> Dict[str, Any]:
    def _ms(vals: List[float]) -> Dict[str, float]:
        arr = np.asarray(vals, dtype=np.float64)
        mean = float(arr.mean())
        std = float(arr.std(ddof=1)) if len(arr) > 1 else 0.0
        # 95% normal/t-approx half-width for quick display alongside exact min/max
        ci95 = 1.96 * std / math.sqrt(max(1, len(arr)))
        return {"mean": round(mean, 2), "std": round(std, 2), "ci95": round(ci95, 2), "vals": [round(float(x), 2) for x in arr]}

    return {
        "n_seeds": len(per_seed),
        "both_twins_correct": _ms([x["eval"]["clean"]["both_twins_correct"] for x in per_seed]),
        "overall_task_acc": _ms([x["eval"]["clean"]["overall_task_acc"] for x in per_seed]),
        "overall_e05_exact_acc": _ms([x["eval"]["clean"]["overall_e05_exact_acc"] for x in per_seed]),
        "ordinary_non_twin_acc": _ms([x["eval"]["clean"]["ordinary_non_twin_acc"] for x in per_seed]),
        "both_chiral_180": _ms([x["eval"]["clean"]["both_chiral_180"] for x in per_seed]),
        "both_chiral_nonprior": _ms([x["eval"]["clean"]["both_chiral_nonprior"] for x in per_seed]),
        "both_motion_yaw": _ms([x["eval"]["clean"]["both_motion_yaw"] for x in per_seed]),
        "both_motion_yaw_exact_e05": _ms([x["eval"]["clean"]["both_motion_yaw_exact_e05"] for x in per_seed]),
        "both_rel_size_swap": _ms([x["eval"]["clean"]["both_rel_size_swap"] for x in per_seed]),
        "slot_shuffle_drop_overall_pp": _ms([x["eval"]["slot_shuffle_drop_overall_pp"] for x in per_seed]),
        "slot_shuffle_drop_both_twins_pp": _ms([x["eval"]["slot_shuffle_drop_both_twins_pp"] for x in per_seed]),
        "slot_shuffle_drop_ordinary_pp": _ms([x["eval"]["slot_shuffle_drop_ordinary_pp"] for x in per_seed]),
        "correct_flip_all_pct": _ms([x["eval"]["interventions"]["correct_flip_all_pct"] for x in per_seed]),
        "correct_flip_cond_clean_pct": _ms([x["eval"]["interventions"]["correct_flip_cond_clean_pct"] for x in per_seed]),
        "never_trained_correct_flip_pct": _ms([x["eval"]["interventions"]["never_trained_correct_flip_pct"] for x in per_seed]),
        "never_trained_chiral_t180_pct": _ms([x["eval"]["interventions"]["never_trained_chiral_t180_pct"] for x in per_seed]),
        "never_trained_cam_rev_pct": _ms([x["eval"]["interventions"]["never_trained_cam_rev_pct"] for x in per_seed]),
        "chiral_lr_mirror_correct_flip_pct": _ms([x["eval"]["interventions"]["chiral_lr_mirror_correct_flip_pct"] for x in per_seed]),
        "chiral_fb_spurious_flip_pct": _ms([x["eval"]["interventions"]["chiral_fb_spurious_flip_pct"] for x in per_seed]),
        "motion_yaw_mirror_correct_flip_pct": _ms([x["eval"]["interventions"]["motion_yaw_mirror_correct_flip_pct"] for x in per_seed]),
        "relsize_extent_swap_correct_flip_pct": _ms([x["eval"]["interventions"]["relsize_extent_swap_correct_flip_pct"] for x in per_seed]),
        "so2_90deg_invariance_pct": _ms([x["eval"]["interventions"]["so2_90deg_invariance_pct"] for x in per_seed]),
        "abs_slot_gate_l16": _ms([abs(x["eval"]["slot_gates"]["1"]) for x in per_seed]),
        "abs_slot_gate_l24": _ms([abs(x["eval"]["slot_gates"]["3"]) for x in per_seed]),
    }


def apply_codex_kill_bar(agg_by_arm: Dict[str, Dict[str, Any]], target_arm: str = "Arm2_CF_Twins_Plus_VisDrop20") -> Dict[str, Any]:
    """Exact Codex BS4 #4 KILL Bar (`bs4_spatial_v2_v1_codex.md:527`)."""
    base = agg_by_arm["Arm0_Baseline_Standard_SFT"]
    cand = agg_by_arm[target_arm]

    d_both = round(cand["both_twins_correct"]["mean"] - base["both_twins_correct"]["mean"], 2)
    d_overall = round(cand["overall_task_acc"]["mean"] - base["overall_task_acc"]["mean"], 2)
    d_ord = round(cand["ordinary_non_twin_acc"]["mean"] - base["ordinary_non_twin_acc"]["mean"], 2)
    shuf_drop_overall = cand["slot_shuffle_drop_overall_pp"]["mean"]
    shuf_drop_twins = cand["slot_shuffle_drop_both_twins_pp"]["mean"]
    corr_flip = cand["correct_flip_all_pct"]["mean"]

    pass_both = d_both >= 10.0
    pass_overall = d_overall >= 3.0
    pass_ord = d_ord >= -1.0
    pass_causal = (shuf_drop_overall >= 10.0) and (corr_flip >= 40.0)

    verdict = "PROMOTE" if (pass_both and pass_overall and pass_ord and pass_causal) else "KILL"
    return {
        "target_arm": target_arm,
        "verdict": verdict,
        "deltas_vs_baseline_pp": {
            "both_twins_correct": d_both,
            "overall_task_acc": d_overall,
            "ordinary_non_twin_acc": d_ord,
        },
        "gates": {
            "both_twins_ge_plus10pp": pass_both,
            "overall_acc_ge_plus3pp": pass_overall,
            "ordinary_drop_le_1pp": pass_ord,
            "causal_slot_reliance_g3_ge_10pp_and_correct_flip": pass_causal,
        },
        "causal_metrics": {
            "slot_shuffle_drop_overall_pp": shuf_drop_overall,
            "slot_shuffle_drop_both_twins_pp": shuf_drop_twins,
            "correct_flip_all_pct": corr_flip,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--steps", type=int, default=1200)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--lr", type=float, default=6e-4)
    parser.add_argument("--init-slot-gate", type=float, default=0.25)
    parser.add_argument("--seeds", type=str, default="17,42,103")
    parser.add_argument("--arms", type=str, default="all")
    args = parser.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    device = torch.device("cuda:0")
    seeds = [int(x.strip()) for x in args.seeds.split(",") if x.strip()]
    selected_arms = ARMS if args.arms == "all" else [a for a in ARMS if a.name in args.arms.split(",")]

    ds = CachedSpatialDataset(CACHE_DIR)
    t_all = time.perf_counter()

    all_runs: Dict[str, List[Dict[str, Any]]] = {}
    agg_by_arm: Dict[str, Dict[str, Any]] = {}

    for arm in selected_arms:
        all_runs[arm.name] = []
        print(f"\n================ {arm.name} (init_slot_gate={args.init_slot_gate}) ================", flush=True)
        for seed in seeds:
            model, tr_info = train_one_arm(
                ds=ds,
                arm=arm,
                seed=seed,
                total_steps=args.steps,
                batch_size=args.batch_size,
                lr=args.lr,
                device=device,
                init_slot_gate=args.init_slot_gate,
            )
            ev = evaluate_model_full(model, ds, device)
            rec = {"train": tr_info, "eval": ev}
            all_runs[arm.name].append(rec)
            print(
                f"  [seed={seed}] {tr_info['elapsed_sec']:5.1f}s | "
                f"both_twins={ev['clean']['both_twins_correct']:5.2f}% "
                f"(chiral={ev['clean']['both_chiral_180']:5.2f}%, nonprior={ev['clean']['both_chiral_nonprior']:5.2f}%, "
                f"mot={ev['clean']['both_motion_yaw']:5.2f}%, relsz={ev['clean']['both_rel_size_swap']:5.2f}%) | "
                f"overall={ev['clean']['overall_task_acc']:5.2f}% | ord={ev['clean']['ordinary_non_twin_acc']:5.2f}% | "
                f"shuf_drop={ev['slot_shuffle_drop_overall_pp']:+5.2f}pp (twins {ev['slot_shuffle_drop_both_twins_pp']:+5.2f}pp) | "
                f"corr_flip={ev['interventions']['correct_flip_all_pct']:5.2f}% (unseen={ev['interventions']['never_trained_correct_flip_pct']:5.2f}%) | "
                f"gates=({ev['slot_gates']['1']:+.3f}, {ev['slot_gates']['3']:+.3f})",
                flush=True,
            )
            # Save seed 17 checkpoint for reproducibility / unit test inspection
            if seed == seeds[0]:
                torch.save(
                    {"arm": asdict(arm), "cfg": asdict(model.cfg), "state_dict": model.state_dict()},
                    RESULTS_DIR / f"ckpt_{arm.name}_s{seed}.pt",
                )
            del model
            torch.cuda.empty_cache()

        agg_by_arm[arm.name] = aggregate_seeds(all_runs[arm.name])
        ag = agg_by_arm[arm.name]
        print(
            f"  >> MEAN±SD ({len(seeds)}s): both_twins={ag['both_twins_correct']['mean']:.2f}±{ag['both_twins_correct']['std']:.2f}% | "
            f"overall={ag['overall_task_acc']['mean']:.2f}±{ag['overall_task_acc']['std']:.2f}% | "
            f"ord={ag['ordinary_non_twin_acc']['mean']:.2f}±{ag['ordinary_non_twin_acc']['std']:.2f}% | "
            f"shuf_drop={ag['slot_shuffle_drop_overall_pp']['mean']:+.2f}pp | "
            f"corr_flip={ag['correct_flip_all_pct']['mean']:.2f}%",
            flush=True,
        )

    verdict_arm2 = apply_codex_kill_bar(agg_by_arm, "Arm2_CF_Twins_Plus_VisDrop20") if "Arm2_CF_Twins_Plus_VisDrop20" in agg_by_arm else {}
    verdict_arm1 = apply_codex_kill_bar(agg_by_arm, "Arm1_CF_Twins_Only") if "Arm1_CF_Twins_Only" in agg_by_arm else {}

    out_summary = {
        "protocol": {
            "steps": args.steps,
            "batch_size": args.batch_size,
            "lr": args.lr,
            "init_slot_gate": args.init_slot_gate,
            "seeds": seeds,
            "total_elapsed_sec": round(time.perf_counter() - t_all, 2),
            "split_manifest_sha256": ds.manifest["manifest_sha256"],
            "n_train_rooms": ds.manifest["counts"]["n_train_rooms"],
            "n_dev_twins_rooms": ds.manifest["counts"]["n_dev_twins_rooms"],
            "n_dev_twins_pairs": len(ds.dev_pairs),
            "n_dev_twins_rows": len(ds.dev_idxs),
            "n_dev_ordinary_rows": ds.manifest["counts"]["dev_twins_ordinary_rows"],
        },
        "arms_spec": [asdict(a) for a in selected_arms],
        "aggregate_by_arm": agg_by_arm,
        "codex_kill_bar_arm2": verdict_arm2,
        "codex_kill_bar_arm1": verdict_arm1,
        "per_seed_runs": all_runs,
    }
    (RESULTS_DIR / "ab_results_summary.json").write_text(json.dumps(out_summary, indent=2))
    print("\n================ CODEX BS4 #4 KILL-BAR VERDICT ================", flush=True)
    print(json.dumps({"Arm2_CF_Twins_Plus_VisDrop20": verdict_arm2, "Arm1_CF_Twins_Only": verdict_arm1}, indent=2), flush=True)
    print(f"[DONE] Complete A/B saved to {RESULTS_DIR / 'ab_results_summary.json'} in {time.perf_counter()-t_all:.1f}s", flush=True)


if __name__ == "__main__":
    main()
