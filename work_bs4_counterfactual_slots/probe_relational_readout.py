#!/usr/bin/env python3
"""Follow-Up Probe for BS4 #4: Testing Direct Slot-Readout + Differentiable SE(3) Relational Slot Tokens.

Strictly reuses the exact cached zero-leak split (`171` train rooms vs `28` unseen `dev_twins` rooms,
`manifest_sha256=3b1ea309b1c2d349...`, ZERO re-caching, ZERO edits to `spatial_v2/`) and compares
2 clean single-checkpoint differentiable upgrades against the exact `Arm 0` baseline
(`both_twins=50.39%`, `overall=48.57%`, `ord=37.49%`, `shuf_drop=+2.01 pp`, `corr_flip=0.19%`)
across the exact same 3 seeds (`17, 42, 103`):

  - `Arm R1` (`WholeVisMask25 + AuxSlotReadout`):
      Same cross-attention decoder (`init_slot_gate=0.25`) + whole-visual-stream masking (`100%` of
      visual tokens masked on `25%` of training examples, preserving `75%` completely clean full-visual
      stream) + training-only auxiliary direct slot readout losses (chiral cos/sin, camera ΔSE(3)
      yaw/trans, distance, size ratio) into `SE3RelationalSlotEncoder`.
  - `Arm R2` (`ExplicitDifferentiableRelationalSlotTokens + WholeVisMask25 + AuxSlotReadout`):
      Adds a `<2M`-param, 100% differentiable, exact `SE(3)`-invariant `QueryConditionedSE3RelationalSlots`
      module inside `GeoControlSlots` that uses query-conditioned soft attention weights `alpha_1, alpha_2,
      alpha_3` over entity slots and `beta_a, beta_b` over camera-pose slots to compute exact differentiable
      geometric invariants (relative 3D distance, signed gravity-aligned chiral projection with `facing` sign,
      log 3D extent ratio, relative camera displacement & gravity-leveled `sin/cos Δyaw`, soft category count)
      projected into `4` additional `RelationalSlotTokens` concatenated onto `GeoControlSlots`.
      ZERO external tools, ZERO regex/GT labels at inference, ZERO eval dropout!
"""
from __future__ import annotations

import argparse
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

for _p in (str(ROOT), str(WORK_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from spatial_v2.epi_adapter import RMSNorm  # noqa: E402
from spatial_v2.native_slots import GatedSlotCrossAttention  # noqa: E402

import train_eval_counterfactual_slots as BASE  # noqa: E402
from train_eval_counterfactual_slots import (  # noqa: E402
    BIN_FLIP_PERM,
    CHIRAL_MIRROR_PERM,
    CHIRAL_OPP_PERM,
    MAX_OBJ_SLOTS,
    MAX_PROMPT_TOKENS,
    N_CAM_SLOTS,
    CachedSpatialDataset,
    DecoderConfig,
    SE3RelationalSlotEncoder,
    VisualCrossAttnBlock,
    aggregate_seeds,
    apply_cam_traj_reversal_single,
    apply_chiral_target_180_intervention_single,
    apply_codex_kill_bar,
    apply_o3_gravity_mirror_slots,
    apply_relsize_extent_swap_single,
    apply_so2_yaw_rotation_slots,
    compute_mra,
    compute_paired_cf_loss,
    compute_task_loss_per_example,
    seed_everything,
)


# ---------------------------------------------------------------------------
# Query-Conditioned Differentiable SE(3) Relational Slot Module (< 2M params!)
# ---------------------------------------------------------------------------


class QueryConditionedSE3RelationalSlots(nn.Module):
    """Tiny (<2M-param), 100% differentiable, exact SE(3)-invariant relational slot token generator.

    Produces `4` `RelationalSlotTokens` (`[B, 4, slot_dim]`) concatenated onto `GeoControlSlots`:
      - Token 0: Chiral gravity-aligned projection `(cos, sin, proj_fwd, proj_right, s_face, d12, d13)`
      - Token 1: Relative camera ΔSE(3) motion `(cos Δyaw, sin Δyaw, ||Δt||, log1p||Δt||, Δtz, cam->obj1 range)`
      - Token 2: Pairwise 3D metric distance, surface-gap proxy, and 3D OBB log-extent ratio
      - Token 3: Soft category instance count + role binding confidence / entropy summary

    Exact `SE(3)` invariance guarantee (`< 1e-5`):
      - Role weights `alpha_1, alpha_2, alpha_3` depend ONLY on pretrained `m544` L8 cosine similarity
        and `SE(3)`-invariant slot attributes (`obj_temp`, `obj_cov_inv`, `obj_ext`) — NEVER raw `obj_mu`!
      - Camera weights `beta_a, beta_b` depend ONLY on `cam_contact`, `frame_norm`, and prompt context —
        NEVER raw `t_c2w` or `R_c2w`!
      - All geometric outputs are exact gravity-preserving `SE(3)` invariants (`R_z(theta), t_0`).
    """

    def __init__(self, d_model: int = 256, slot_dim: int = 256, n_heads: int = 4) -> None:
        super().__init__()
        self.d_model = int(d_model)
        self.slot_dim = int(slot_dim)
        self.n_heads = int(n_heads)
        self.head_dim = self.d_model // self.n_heads

        # 1. Tiny 1-layer prompt context encoder for syntactic role-token localization
        self.p_norm1 = RMSNorm(d_model)
        self.p_qkv = nn.Linear(d_model, 3 * d_model, bias=False)
        self.p_out = nn.Linear(d_model, d_model, bias=False)
        self.p_norm2 = RMSNorm(d_model)
        self.p_ffn = nn.Sequential(nn.Linear(d_model, d_model * 2), nn.GELU(), nn.Linear(d_model * 2, d_model))
        self.p_final_norm = RMSNorm(d_model)

        # Role token attention logits over prompt sequence: 3 roles (Anchor/Obj1, Ref/Obj2, Target)
        self.role_tok_head = nn.Linear(d_model, 3)
        # Signed facing predictor ("toward" -> +1, "away" -> -1) strictly from prompt
        self.facing_head = nn.Sequential(nn.Linear(d_model, 64), nn.GELU(), nn.Linear(64, 1))

        # SE(3)-invariant temporal/disambiguation slot bias conditioned on prompt summary
        # Uses ONLY SE(3)-invariant slot scalars: [obj_temp(5), obj_cov_inv(4), obj_ext(3)] = 12 dims
        self.slot_inv_proj = nn.Sequential(nn.Linear(12, 64), nn.GELU(), nn.Linear(64, 64))
        self.prompt_disambig_proj = nn.Linear(d_model, 3 * 64)
        self.log_tau_sem = nn.Parameter(torch.tensor([2.5, 2.5, 2.5]))  # exp(2.5) ~ 12.2 sharp cosine binding

        # Soft count parameters (for large_set_count_ge5)
        self.count_gamma = nn.Parameter(torch.tensor(12.0))
        self.count_thresh = nn.Parameter(torch.tensor(0.55))

        # Camera-pose slot soft binding weights `beta_a, beta_b` (strictly SE(3)-invariant inputs!)
        # Per-camera invariant input: [cam_contact(2), frame_norm(1), is_start_hint(1), is_end_hint(1)] = 5 dims
        self.cam_inv_proj = nn.Sequential(nn.Linear(5, 64), nn.GELU(), nn.Linear(64, 64))
        self.prompt_cam_proj = nn.Linear(d_model, 2 * 64)
        self.cam_order_bias = nn.Parameter(torch.tensor([4.0, 4.0]))  # strong differentiable prior on contact endpoints

        # 4 RelationalSlotToken projections -> [B, 4, slot_dim]
        self.rel_chiral_proj = nn.Sequential(nn.Linear(11, slot_dim), nn.GELU(), nn.Linear(slot_dim, slot_dim))
        self.rel_motion_proj = nn.Sequential(nn.Linear(10, slot_dim), nn.GELU(), nn.Linear(slot_dim, slot_dim))
        self.rel_sizedist_proj = nn.Sequential(nn.Linear(16, slot_dim), nn.GELU(), nn.Linear(slot_dim, slot_dim))
        self.rel_count_proj = nn.Sequential(nn.Linear(10, slot_dim), nn.GELU(), nn.Linear(slot_dim, slot_dim))
        self.rel_type_emb = nn.Embedding(4, slot_dim)
        self.rel_norm = RMSNorm(slot_dim)

    def forward(
        self,
        q_txt: torch.Tensor,          # [B, L, D] projected prompt token embeddings (with pos emb)
        prompt_toks: torch.Tensor,    # [B, L, 4096] raw m544 L8 prompt tokens (for zero-shot cosine matching)
        prompt_lens: torch.Tensor,    # [B]
        obj_valid: torch.Tensor,      # [B, K] bool
        obj_mu: torch.Tensor,         # [B, K, 3]
        obj_cov_inv: torch.Tensor,    # [B, K, 4]
        obj_ext: torch.Tensor,        # [B, K, 3]
        obj_temp: torch.Tensor,       # [B, K, 5]
        obj_txt: torch.Tensor,        # [B, K, 4096] raw m544 L8 slot semantic embeddings
        cam_slots: torch.Tensor,      # [B, 32, 16]
        cam_contact: torch.Tensor,    # [B, 32, 2] (is_contact, order_0_to_1)
    ) -> Dict[str, torch.Tensor]:
        B, L, D = q_txt.shape
        K = obj_mu.shape[1]
        device = q_txt.device
        tok_idx = torch.arange(L, device=device).unsqueeze(0)
        p_valid = tok_idx < prompt_lens.unsqueeze(1)  # [B, L]

        # 1. Contextualize prompt tokens for syntactic role localization
        h = q_txt
        xn = self.p_norm1(h)
        qkv = self.p_qkv(xn).view(B, L, 3, self.n_heads, self.head_dim)
        q, k, v = [t.transpose(1, 2) for t in qkv.unbind(dim=2)]
        sa_mask = torch.zeros((B, 1, 1, L), device=device, dtype=q.dtype).masked_fill(~p_valid.view(B, 1, 1, L), -1e4)
        out = F.scaled_dot_product_attention(q, k, v, attn_mask=sa_mask)
        h = h + self.p_out(out.transpose(1, 2).contiguous().view(B, L, D))
        h = h + self.p_ffn(self.p_norm2(h))
        h = self.p_final_norm(h)

        # Prompt mean summary
        p_wt = p_valid.float()
        h_cls = (h.float() * p_wt.unsqueeze(-1)).sum(dim=1) / p_wt.sum(dim=1, keepdim=True).clamp(min=1.0)
        h_cls = h_cls.to(h.dtype)

        # Role attention over prompt tokens w_role [B, 3, L]
        r_logits = self.role_tok_head(h).transpose(1, 2)  # [B, 3, L]
        r_logits = r_logits.masked_fill(~p_valid.unsqueeze(1), -1e4)
        w_role = F.softmax(r_logits.float(), dim=-1)      # [B, 3, L] fp32 for exact geometry precision

        # Facing sign s_face in (-1, 1)
        s_face = torch.tanh(self.facing_head(h_cls).float())  # [B, 1]

        # 2. Pretrained m544 L8 semantic cosine matrix C [B, L, K] (exact SE(3) invariant!)
        p_norm = F.normalize(prompt_toks.float(), dim=-1, eps=1e-6)
        s_norm = F.normalize(obj_txt.float(), dim=-1, eps=1e-6)
        cos_lk = torch.einsum("bld,bkd->blk", p_norm, s_norm)  # [B, L, K]
        sem_score = torch.einsum("brl,blk->brk", w_role, cos_lk)  # [B, 3, K]

        # SE(3)-invariant temporal/disambiguation slot bias
        slot_inv = torch.cat([obj_temp.float(), obj_cov_inv.float(), obj_ext.float()], dim=-1)  # [B, K, 12]
        s_inv_e = self.slot_inv_proj(slot_inv.to(h.dtype)).float()                              # [B, K, 64]
        p_dis = self.prompt_disambig_proj(h_cls).view(B, 3, 64).float()                         # [B, 3, 64]
        dis_bias = torch.einsum("brd,bkd->brk", p_dis, s_inv_e) / math.sqrt(64.0)               # [B, 3, K]

        tau = torch.exp(self.log_tau_sem.float()).clamp(min=2.0, max=35.0).view(1, 3, 1)
        alpha_logits = (tau * sem_score + dis_bias).masked_fill(~obj_valid.unsqueeze(1), -1e4)
        alpha = F.softmax(alpha_logits, dim=-1)  # [B, 3, K]

        # 3. Camera-pose slot soft binding weights beta_a, beta_b [B, 32] (strictly SE(3)-invariant!)
        is_c = cam_contact[..., 0:1].float()       # [B, 32, 1]
        ord_c = cam_contact[..., 1:2].float()      # [B, 32, 1] in [0, 1]
        f_norm = cam_slots[..., 14:15].float()     # [B, 32, 1]
        start_hint = is_c * (1.0 - ord_c)          # peaks at contact frame rank 0 (fa!)
        end_hint = is_c * ord_c                    # peaks at contact frame rank 5 (fb!)
        cam_inv_in = torch.cat([is_c, ord_c, f_norm, start_hint, end_hint], dim=-1)  # [B, 32, 5]
        c_inv_e = self.cam_inv_proj(cam_inv_in.to(h.dtype)).float()                  # [B, 32, 64]
        p_cam = self.prompt_cam_proj(h_cls).view(B, 2, 64).float()                   # [B, 2, 64]
        beta_logits = torch.einsum("bad,bvd->bav", p_cam, c_inv_e) / math.sqrt(64.0) # [B, 2, 32]
        # Differentiable contact endpoint prior (can be refined by prompt for ego_polar cam_k!)
        beta_logits = beta_logits + torch.stack(
            [self.cam_order_bias[0].float() * start_hint.squeeze(-1), self.cam_order_bias[1].float() * end_hint.squeeze(-1)],
            dim=1,
        )
        beta = F.softmax(beta_logits, dim=-1)      # [B, 2, 32]
        beta_a, beta_b = beta[:, 0, :], beta[:, 1, :]

        # 4. Exact Differentiable SE(3)-Invariant Geometric Tensor Ops (fp64 internal -> <1e-6 SE(3) parity!)
        mu_d = obj_mu.to(torch.float64)
        ext_f = obj_ext.float()
        cam_d = cam_slots.to(torch.float64)
        alpha_d = alpha.to(torch.float64)
        alpha_d = alpha_d / alpha_d.sum(dim=-1, keepdim=True).clamp(min=1e-12)
        beta_a_d = beta_a.to(torch.float64)
        beta_a_d = beta_a_d / beta_a_d.sum(dim=-1, keepdim=True).clamp(min=1e-12)
        beta_b_d = beta_b.to(torch.float64)
        beta_b_d = beta_b_d / beta_b_d.sum(dim=-1, keepdim=True).clamp(min=1e-12)
        s_face_d = s_face.to(torch.float64)

        mu_roles = torch.einsum("brk,bkd->brd", alpha_d, mu_d)    # [B, 3, 3] fp64
        ext_roles = torch.einsum("brk,bkd->brd", alpha, ext_f)    # [B, 3, 3] fp32
        mu1, mu2, mu3 = mu_roles[:, 0], mu_roles[:, 1], mu_roles[:, 2]
        ext1, ext2, ext3 = ext_roles[:, 0], ext_roles[:, 1], ext_roles[:, 2]

        # (a) Signed gravity-aligned chiral projection (+Z gravity g_hat = (0, 0, 1))
        # Verified E05 convention: right = +90 deg -> u_right = (u_y, -u_x) = - (g_hat x u_ab)!
        h_xy = s_face_d * (mu2[:, :2] - mu1[:, :2])                                   # [B, 2]
        h_norm = torch.sqrt((h_xy * h_xy).sum(dim=-1, keepdim=True) + 1e-6)
        u_ab = h_xy / h_norm                                                          # [B, 2]
        u_right = torch.stack([u_ab[:, 1], -u_ab[:, 0]], dim=-1)                      # [B, 2]
        d_ac = mu3[:, :2] - mu1[:, :2]                                                # [B, 2]
        d_ac_norm = torch.sqrt((d_ac * d_ac).sum(dim=-1, keepdim=True) + 1e-6)
        d_ac_hat = d_ac / d_ac_norm
        proj_fwd = (d_ac * u_ab).sum(dim=-1).float()                                  # [B]
        proj_right = (d_ac * u_right).sum(dim=-1).float()                             # [B]
        cos_chiral = (d_ac_hat * u_ab).sum(dim=-1).float()                            # [B]
        sin_chiral = (d_ac_hat * u_right).sum(dim=-1).float()                         # [B]

        # (b) Pairwise 3D distances & metric OBB extents
        d12 = torch.sqrt(((mu2 - mu1) ** 2).sum(dim=-1) + 1e-6).float()
        d13 = torch.sqrt(((mu3 - mu1) ** 2).sum(dim=-1) + 1e-6).float()
        d23 = torch.sqrt(((mu3 - mu2) ** 2).sum(dim=-1) + 1e-6).float()
        dz12 = (mu2[:, 2] - mu1[:, 2]).float()
        dz13 = (mu3[:, 2] - mu1[:, 2]).float()
        gap12 = F.softplus(d12 - 0.5 * (ext1[:, 1] + ext2[:, 1]))
        e1_max = ext1[:, 2].clamp(min=1e-3)
        e2_max = ext2[:, 2].clamp(min=1e-3)
        log_size_ratio = torch.log(e2_max / e1_max)                                   # >0 if obj2 larger, <0 if obj1 larger
        size_diff = e2_max - e1_max

        # (c) Relative camera ΔSE(3) displacement & gravity-leveled Δyaw
        t_a = torch.einsum("bv,bvd->bd", beta_a_d, cam_d[..., 0:3])                   # [B, 3]
        t_b = torch.einsum("bv,bvd->bd", beta_b_d, cam_d[..., 0:3])                   # [B, 3]
        dt_cam = t_b - t_a                                                            # [B, 3]
        cam_dist = torch.sqrt((dt_cam * dt_cam).sum(dim=-1) + 1e-6).float()           # [B]
        cam_horiz = torch.sqrt((dt_cam[:, :2] ** 2).sum(dim=-1) + 1e-6).float()
        cam_dz = dt_cam[:, 2].float()

        fa_xy_raw = torch.einsum("bv,bvd->bd", beta_a_d, cam_d[..., 3:5])             # [B, 2]
        fb_xy_raw = torch.einsum("bv,bvd->bd", beta_b_d, cam_d[..., 3:5])             # [B, 2]
        fa_xy = fa_xy_raw / torch.sqrt((fa_xy_raw * fa_xy_raw).sum(dim=-1, keepdim=True) + 1e-6)
        fb_xy = fb_xy_raw / torch.sqrt((fb_xy_raw * fb_xy_raw).sum(dim=-1, keepdim=True) + 1e-6)
        cos_dyaw = (fa_xy * fb_xy).sum(dim=-1).float()                                # [B]
        sin_dyaw = (fa_xy[:, 0] * fb_xy[:, 1] - fa_xy[:, 1] * fb_xy[:, 0]).float()    # [B]
        # Camera translation in cam_a gravity-leveled frame (exact SE(3) invariant!)
        dt_fwd_a = (dt_cam[:, :2] * fa_xy).sum(dim=-1).float()
        dt_left_a = (dt_cam[:, 0] * (-fa_xy[:, 1]) + dt_cam[:, 1] * fa_xy[:, 0]).float()
        # Camera-to-Role1 horizontal range & vertical offset (for ego_polar_out_of_view_cam_k!)
        c_to_o1 = mu1 - t_a
        c_to_o1_horiz = torch.sqrt((c_to_o1[:, :2] ** 2).sum(dim=-1) + 1e-6).float()
        c_to_o1_dz = c_to_o1[:, 2].float()
        h_norm = h_norm.float()

        # (d) Differentiable soft matching slot count & confidence summary
        match_probs = torch.sigmoid(self.count_gamma.float().clamp(min=1.0, max=30.0) * (sem_score[:, 0, :] - self.count_thresh.float()))
        soft_count = (match_probs * obj_valid.float()).sum(dim=-1)                    # [B]
        max_sem = sem_score.masked_fill(~obj_valid.unsqueeze(1), -1.0).max(dim=-1).values  # [B, 3]
        ent_alpha = -(alpha * torch.log(alpha.clamp(min=1e-7))).sum(dim=-1)           # [B, 3]
        n_valid_norm = obj_valid.float().sum(dim=-1) / float(MAX_OBJ_SLOTS)

        # 5. Pack 4 explicit SE(3)-invariant relation feature vectors -> 4 RelationalSlotTokens [B, 4, S]
        f_chiral = torch.stack(
            [
                cos_chiral,
                sin_chiral,
                proj_fwd / 5.0,
                proj_right / 5.0,
                s_face.squeeze(-1),
                torch.log1p(d12),
                torch.log1p(d13),
                torch.log1p(d23),
                dz12 / 3.0,
                dz13 / 3.0,
                (h_norm.squeeze(-1) > 0.05).float(),
            ],
            dim=-1,
        )  # [B, 11]

        f_motion = torch.stack(
            [
                cos_dyaw,
                sin_dyaw,
                cam_dist / 5.0,
                torch.log1p(cam_dist),
                cam_horiz / 5.0,
                cam_dz / 3.0,
                dt_fwd_a / 5.0,
                dt_left_a / 5.0,
                torch.log1p(c_to_o1_horiz),
                c_to_o1_dz / 3.0,
            ],
            dim=-1,
        )  # [B, 10]

        f_sizedist = torch.cat(
            [
                torch.stack(
                    [
                        d12 / 5.0,
                        torch.log1p(d12),
                        gap12 / 5.0,
                        torch.log1p(gap12),
                        log_size_ratio.clamp(min=-4.0, max=4.0),
                        size_diff.clamp(min=-3.0, max=3.0),
                        torch.log1p(e1_max),
                        torch.log1p(e2_max),
                        d13 / 5.0,
                        torch.log1p(d13),
                    ],
                    dim=-1,
                ),
                ext1,
                ext2,
            ],
            dim=-1,
        )  # [B, 16]

        f_count = torch.cat(
            [
                torch.stack(
                    [
                        soft_count / 10.0,
                        torch.log1p(soft_count),
                        n_valid_norm,
                        torch.log1p(c_to_o1_horiz),
                    ],
                    dim=-1,
                ),
                max_sem,
                ent_alpha / 3.8,
            ],
            dim=-1,
        )  # [B, 10]

        t0 = self.rel_chiral_proj(f_chiral.to(h.dtype)) + self.rel_type_emb.weight[0]
        t1 = self.rel_motion_proj(f_motion.to(h.dtype)) + self.rel_type_emb.weight[1]
        t2 = self.rel_sizedist_proj(f_sizedist.to(h.dtype)) + self.rel_type_emb.weight[2]
        t3 = self.rel_count_proj(f_count.to(h.dtype)) + self.rel_type_emb.weight[3]
        rel_tokens = self.rel_norm(torch.stack([t0, t1, t2, t3], dim=1))  # [B, 4, S]

        return {
            "rel_tokens": rel_tokens,
            "alpha_logits": alpha_logits,
            "alpha": alpha,
            "beta_logits": beta_logits,
            "beta": beta,
            "s_face": s_face.squeeze(-1),
            "cos_chiral": cos_chiral,
            "sin_chiral": sin_chiral,
            "cos_dyaw": cos_dyaw,
            "sin_dyaw": sin_dyaw,
            "log_size_ratio": log_size_ratio,
            "cam_dist": cam_dist,
            "d12": d12,
            "gap12": gap12,
            "c_to_o1_horiz": c_to_o1_horiz,
            "e1_max": e1_max,
            "soft_count": soft_count,
        }


# ---------------------------------------------------------------------------
# Upgraded Gated Dual-Stream Decoder (Supports Arm R1 & Arm R2 Cleanly!)
# ---------------------------------------------------------------------------


@dataclass
class RelationalDecoderConfig(DecoderConfig):
    use_relational_slots: bool = False
    use_aux_slot_readout: bool = True


class UpgradedGatedDualStreamDecoder(nn.Module):
    """Single-checkpoint E2E decoder supporting WholeVisMask, AuxSlotReadout (R1), and
    QueryConditionedSE3RelationalSlots (R2). Strict 0% visual masking at eval!"""

    def __init__(self, cfg: RelationalDecoderConfig) -> None:
        super().__init__()
        self.cfg = cfg
        D = cfg.d_model
        S = cfg.slot_dim

        self.txt_proj = nn.Sequential(RMSNorm(cfg.d_txt_in), nn.Linear(cfg.d_txt_in, D))
        self.cls_token = nn.Parameter(torch.randn(1, 1, D) * 0.02)
        self.q_pos_emb = nn.Embedding(MAX_PROMPT_TOKENS + 1, D)

        self.vis_proj = nn.Sequential(RMSNorm(cfg.d_vis_in), nn.Linear(cfg.d_vis_in, D))
        self.vis_frame_emb = nn.Embedding(6, D)
        self.vis_patch_emb = nn.Embedding(16, D)

        self.slot_encoder = SE3RelationalSlotEncoder(
            slot_dim=S,
            n_heads=cfg.n_heads,
            n_layers=cfg.n_slot_rel_layers,
            d_txt_in=cfg.d_txt_in,
            d_vis_in=cfg.d_vis_in,
        )

        self.rel_slot_module: Optional[QueryConditionedSE3RelationalSlots] = (
            QueryConditionedSE3RelationalSlots(d_model=D, slot_dim=S, n_heads=4) if cfg.use_relational_slots else None
        )

        self.blocks = nn.ModuleList([VisualCrossAttnBlock(D, cfg.n_heads, cfg.dropout) for _ in range(cfg.n_layers)])

        # Exact Spatial-V2 GatedSlotCrossAttention at L16 / L24 analogues
        self.slot_cross_attns = nn.ModuleDict(
            {str(lid): GatedSlotCrossAttention(lm_hidden_size=D, slot_dim=S, num_heads=cfg.n_heads) for lid in cfg.slot_inject_layers}
        )
        if cfg.init_slot_gate != 0.0:
            with torch.no_grad():
                for sca in self.slot_cross_attns.values():
                    sca.slot_gate.fill_(float(cfg.init_slot_gate))

        self.out_norm = RMSNorm(D)
        # Main unified output heads (used at inference!)
        self.head_chiral_4way = nn.Sequential(nn.Linear(D, D), nn.GELU(), nn.Linear(D, 4))
        self.head_motion_yaw_2way = nn.Sequential(nn.Linear(D, D), nn.GELU(), nn.Linear(D, 2))
        self.head_rel_size_2way = nn.Sequential(nn.Linear(D, D), nn.GELU(), nn.Linear(D, 2))
        self.head_reg_distance = nn.Sequential(nn.Linear(D, D), nn.GELU(), nn.Linear(D, 1))
        self.head_reg_size = nn.Sequential(nn.Linear(D, D), nn.GELU(), nn.Linear(D, 1))
        self.head_reg_count = nn.Sequential(nn.Linear(D, D), nn.GELU(), nn.Linear(D, 1))

        # Training-only Auxiliary Direct Slot Readout heads (ZERO inference overhead!)
        self.aux_q_proj = nn.Linear(D, S, bias=False)
        self.aux_kv_proj = nn.Linear(S, 2 * S, bias=False)
        self.aux_norm = RMSNorm(S)
        self.aux_chiral_sc = nn.Linear(S, 2)
        self.aux_chiral_cls = nn.Linear(S, 4)
        self.aux_mot_sc = nn.Linear(S, 2)
        self.aux_mot_cls = nn.Linear(S, 2)
        self.aux_relsize_cls = nn.Linear(S, 2)
        self.aux_reg_dist = nn.Linear(S, 1)
        self.aux_reg_size = nn.Linear(S, 1)
        self.aux_reg_count = nn.Linear(S, 1)

        self._last_dropped_vis_tokens: int = 0
        self._last_whole_masked_examples: int = 0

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
        whole_vis_mask_prob: float = 0.0,
        return_aux: bool = False,
    ) -> Dict[str, Any]:
        B, L, _ = prompt_toks.shape
        device = prompt_toks.device

        # 1. Prompt stream: [CLS] + L tokens
        q = self.txt_proj(prompt_toks)
        pos_ids = torch.arange(L + 1, device=device)
        q_with_pos = q + self.q_pos_emb(pos_ids[1:]).unsqueeze(0)
        cls = self.cls_token.expand(B, 1, -1) + self.q_pos_emb(pos_ids[0:1]).unsqueeze(0)
        x = torch.cat([cls, q_with_pos], dim=1)

        tok_idx = torch.arange(L, device=device).unsqueeze(0)
        p_valid = tok_idx < prompt_lens.unsqueeze(1)
        q_valid = torch.cat([torch.ones((B, 1), dtype=torch.bool, device=device), p_valid], dim=1)

        # 2. 2D visual stream [B, 96, D] + WholeVisMask / patch drop (STRICTLY train-only!)
        v = self.vis_proj(vis_feats)
        f_emb = self.vis_frame_emb(torch.arange(6, device=device)).view(1, 6, 1, -1)
        p_emb = self.vis_patch_emb(torch.arange(16, device=device)).view(1, 1, 16, -1)
        v = (v + f_emb + p_emb).reshape(B, 96, -1)
        vis_valid = torch.ones((B, 96), dtype=torch.bool, device=device)
        whole_mask_ex = torch.zeros((B,), dtype=torch.bool, device=device)

        if self.training and whole_vis_mask_prob > 0.0:
            whole_mask_ex = torch.rand((B,), device=device) < float(whole_vis_mask_prob)
            if whole_mask_ex.any():
                # 100% of visual tokens zeroed & masked on selected examples!
                vis_valid = vis_valid & (~whole_mask_ex.unsqueeze(1))
                v = v * (~whole_mask_ex).view(B, 1, 1).to(v.dtype)
            self._last_whole_masked_examples = int(whole_mask_ex.sum().item())
            self._last_dropped_vis_tokens = int(whole_mask_ex.sum().item()) * 96
        elif self.training and vis_drop_rate > 0.0 and vis_drop_apply_prob > 0.0:
            apply_ex = torch.rand((B,), device=device) < float(vis_drop_apply_prob)
            if apply_ex.any():
                drop_mask = (torch.rand((B, 96), device=device) < float(vis_drop_rate)) & apply_ex.unsqueeze(1)
                drop_mask[:, 0] = False
                vis_valid = ~drop_mask
                v = v * vis_valid.unsqueeze(-1).to(v.dtype)
                self._last_dropped_vis_tokens = int(drop_mask.sum().item())
            else:
                self._last_dropped_vis_tokens = 0
            self._last_whole_masked_examples = 0
        else:
            self._last_dropped_vis_tokens = 0
            self._last_whole_masked_examples = 0

        # 3. Pretrained m544 L8 prompt-to-slot semantic cues
        with torch.no_grad():
            p_norm = F.normalize(prompt_toks.float(), dim=-1, eps=1e-6)
            s_norm = F.normalize(obj_txt.float(), dim=-1, eps=1e-6)
            cos_lk = torch.einsum("bld,bkd->blk", p_norm, s_norm)
            cos_masked = cos_lk.masked_fill(~p_valid.unsqueeze(-1), -1e4)
            max_cos, argmax_pos = cos_masked.max(dim=1)
            max_cos = max_cos.clamp(min=-1.0, max=1.0)
            attn_l = F.softmax(cos_masked * 12.0, dim=1)
            rel_pos = torch.arange(L, device=device, dtype=torch.float32).view(1, L, 1) / prompt_lens.float().clamp(min=1.0).view(B, 1, 1)
            soft_pos = (attn_l * rel_pos).sum(dim=1)
            mc_valid = max_cos.masked_fill(~obj_valid, 0.0)
            mean_k = mc_valid.sum(dim=1, keepdim=True) / obj_valid.float().sum(dim=1, keepdim=True).clamp(min=1.0)
            rank_sal = (max_cos - mean_k).clamp(min=-1.0, max=1.0)
            argmax_rel = argmax_pos.float() / prompt_lens.float().clamp(min=1.0).view(B, 1)
            obj_prompt_match = torch.stack([max_cos, rank_sal, soft_pos, argmax_rel], dim=-1).to(prompt_toks.dtype)
            obj_prompt_match = obj_prompt_match * obj_valid.unsqueeze(-1).to(obj_prompt_match.dtype)

        obj_txt_shared = self.txt_proj(obj_txt)

        # 4. Base SE(3) GeoControlSlots [B, 80, S]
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

        # 5. Optional Query-Conditioned Differentiable SE(3) RelationalSlotTokens [B, 4, S] (Arm R2!)
        rel_out: Optional[Dict[str, torch.Tensor]] = None
        if self.rel_slot_module is not None:
            rel_out = self.rel_slot_module(
                q_txt=q_with_pos,
                prompt_toks=prompt_toks,
                prompt_lens=prompt_lens,
                obj_valid=obj_valid,
                obj_mu=obj_mu,
                obj_cov_inv=obj_cov_inv,
                obj_ext=obj_ext,
                obj_temp=obj_temp,
                obj_txt=obj_txt,
                cam_slots=cam_slots,
                cam_contact=cam_contact,
            )
            all_slots = torch.cat([slot_tokens, rel_out["rel_tokens"]], dim=1)  # [B, 84, S]
        else:
            all_slots = slot_tokens  # [B, 80, S]

        # 6. Dual-stream layers + exact L16/L24 GatedSlotCrossAttention!
        for lid, blk in enumerate(self.blocks):
            x = blk(x, q_valid, v, vis_valid)
            key = str(lid)
            if key in self.slot_cross_attns:
                x = self.slot_cross_attns[key](x, all_slots)

        h_cls = self.out_norm(x[:, 0, :])
        res: Dict[str, Any] = {
            "chiral_4way": self.head_chiral_4way(h_cls),
            "motion_yaw_2way": self.head_motion_yaw_2way(h_cls),
            "rel_size_2way": self.head_rel_size_2way(h_cls),
            "reg_distance_m": self.head_reg_distance(h_cls).squeeze(-1),
            "reg_size_m": self.head_reg_size(h_cls).squeeze(-1),
            "reg_count": self.head_reg_count(h_cls).squeeze(-1),
        }

        if return_aux:
            # Direct slot-level auxiliary readout (strictly training-only!)
            p_wt = p_valid.float()
            p_mean = ((q_with_pos.float() * p_wt.unsqueeze(-1)).sum(dim=1) / p_wt.sum(dim=1, keepdim=True).clamp(min=1.0)).to(all_slots.dtype)
            aq = self.aux_q_proj(p_mean).unsqueeze(1)  # [B, 1, S]
            akv = self.aux_kv_proj(all_slots).view(B, all_slots.shape[1], 2, -1)
            ak, av = akv.unbind(dim=2)
            h_slot_aux = self.aux_norm(F.scaled_dot_product_attention(aq, ak, av).squeeze(1))
            res["aux"] = {
                "chiral_sc": self.aux_chiral_sc(h_slot_aux),
                "chiral_cls": self.aux_chiral_cls(h_slot_aux),
                "mot_sc": self.aux_mot_sc(h_slot_aux),
                "mot_cls": self.aux_mot_cls(h_slot_aux),
                "relsize_cls": self.aux_relsize_cls(h_slot_aux),
                "reg_dist": self.aux_reg_dist(h_slot_aux).squeeze(-1),
                "reg_size": self.aux_reg_size(h_slot_aux).squeeze(-1),
                "reg_count": self.aux_reg_count(h_slot_aux).squeeze(-1),
            }
            if rel_out is not None:
                res["rel_out"] = rel_out
        return res


# ---------------------------------------------------------------------------
# Training-Only Auxiliary Targets (Built STRICTLY on `train_rooms`!)
# ---------------------------------------------------------------------------


def build_train_aux_targets(ds: CachedSpatialDataset) -> Dict[int, Dict[str, Any]]:
    """Precompute training-only slot-role & angle supervision strictly for `train_rooms` rows!
    NEVER built or accessed for `dev_twins`!"""
    targets: Dict[int, Dict[str, Any]] = {}
    for i in ds.train_idxs:
        r = ds.rows[i]
        ci = int(ds.row_cap_idx[i].item())
        lbls = ds.cap_obj_labels[ci]
        m = r["meta"]
        ht = r["head_type"]

        # Role target masks [3, MAX_OBJ_SLOTS] (multi-hot if multiple instances share label; all-zero if absent)
        role_mask = np.zeros((3, MAX_OBJ_SLOTS), dtype=np.float32)
        role_has = np.zeros((3,), dtype=np.bool_)
        cam_idx = [-1, -1]
        facing_sign = 0.0
        angle_rad = 0.0
        has_angle = False

        def _mark_role(slot_r: int, name: str) -> None:
            hits = [k for k, lb in enumerate(lbls) if lb == name]
            if hits:
                for k in hits:
                    role_mask[slot_r, k] = 1.0 / float(len(hits))
                role_has[slot_r] = True

        if ht == "chiral_4way":
            _mark_role(0, m["anchor"])
            _mark_role(1, m["ref"])
            _mark_role(2, m["target"])
            facing_sign = 1.0 if m["facing"] == "toward" else -1.0
            angle_rad = math.radians(float(m["bearing_deg"]))
            has_angle = True
        elif ht == "rel_size_2way":
            _mark_role(0, m["obj_a"])
            _mark_role(1, m["obj_b"])
        elif ht == "motion_yaw_2way":
            cam_idx = [max(0, min(31, int(m["fa"]) - 1)), max(0, min(31, int(m["fb"]) - 1))]
            angle_rad = math.radians(float(m["yaw_deg"]))
            has_angle = True
        elif r["task_family"] in ("camera_motion_forward", "camera_motion_reversed"):
            cam_idx = [max(0, min(31, int(m["fa"]) - 1)), max(0, min(31, int(m["fb"]) - 1))]
            angle_rad = math.radians(float(m["yaw_deg"]))
            has_angle = True
        elif r["task_family"] == "multi_instance_disambig":
            if m.get("disambig_obj"):
                # Match specific instance closest to first_frame_1idx
                f1_target = int(m["first_frame_1idx"])
                sc = ds.scenes[r["canonical_scene"]]
                ffs = sc["obj_first_frames_1idx"]
                hits = [k for k, lb in enumerate(lbls) if lb == m["disambig_obj"]]
                if hits:
                    best_k = min(hits, key=lambda k: abs(ffs[k] - f1_target))
                    role_mask[0, best_k] = 1.0
                    role_has[0] = True
            if m.get("other_obj"):
                _mark_role(1, m["other_obj"])

        targets[i] = {
            "role_mask": torch.from_numpy(role_mask),
            "role_has": torch.from_numpy(role_has),
            "cam_idx": cam_idx,
            "facing_sign": facing_sign,
            "angle_rad": angle_rad,
            "has_angle": has_angle,
        }
    return targets


def compute_aux_slot_and_relation_losses(
    out: Dict[str, Any],
    batch: Dict[str, torch.Tensor],
    b_idxs: List[int],
    train_aux: Dict[int, Dict[str, Any]],
    target_cls: torch.Tensor,
    m_mirror: torch.Tensor,
    swapped_gr: Dict[int, Tuple[str, str]],
    device: torch.device,
) -> torch.Tensor:
    """Compute direct slot readout losses (for R1 & R2) + differentiable role/relation supervision (R2)."""
    B = len(b_idxs)
    head_code = batch["head_code"]
    target_val = batch["target_val"]
    aux = out["aux"]

    # Build angle (cos, sin), facing, role_mask, cam_idx tensors (accounting for O(3) mirror on B-half!)
    role_mask = torch.zeros((B, 3, MAX_OBJ_SLOTS), device=device)
    role_has = torch.zeros((B, 3), dtype=torch.bool, device=device)
    cam_a_gt = torch.full((B,), -1, dtype=torch.long, device=device)
    cam_b_gt = torch.full((B,), -1, dtype=torch.long, device=device)
    face_gt = torch.zeros((B,), device=device)
    ang_gt = torch.zeros((B,), device=device)
    ang_has = torch.zeros((B,), dtype=torch.bool, device=device)

    for j, ridx in enumerate(b_idxs):
        ta = train_aux[ridx]
        role_mask[j] = ta["role_mask"].to(device)
        role_has[j] = ta["role_has"].to(device)
        cam_a_gt[j] = ta["cam_idx"][0]
        cam_b_gt[j] = ta["cam_idx"][1]
        face_gt[j] = ta["facing_sign"]
        a = ta["angle_rad"]
        if bool(m_mirror[j].item()):
            # O(3) mirror negates sin(bearing) AND negates sin(dyaw) while preserving cos!
            a = -a
        ang_gt[j] = a
        ang_has[j] = ta["has_angle"]

    cos_gt = torch.cos(ang_gt)
    sin_gt = torch.sin(ang_gt)
    sc_gt = torch.stack([cos_gt, sin_gt], dim=-1)

    total_aux = torch.zeros((), device=device)

    # 1. Direct Auxiliary Slot Readout Losses (identical for Arm R1 and Arm R2!)
    m0 = head_code == 0
    if m0.any():
        total_aux = total_aux + 0.5 * F.cross_entropy(aux["chiral_cls"][m0].float(), target_cls[m0])
        total_aux = total_aux + 0.5 * F.mse_loss(aux["chiral_sc"][m0].float(), sc_gt[m0])
    m1 = head_code == 1
    if m1.any():
        total_aux = total_aux + 0.5 * F.cross_entropy(aux["mot_cls"][m1].float(), target_cls[m1])
        total_aux = total_aux + 0.5 * F.mse_loss(aux["mot_sc"][m1].float(), sc_gt[m1])
    m2 = head_code == 2
    if m2.any():
        total_aux = total_aux + 0.5 * F.cross_entropy(aux["relsize_cls"][m2].float(), target_cls[m2])
    m3 = head_code == 3
    if m3.any():
        total_aux = total_aux + 0.5 * F.smooth_l1_loss(aux["reg_dist"][m3].float(), torch.log1p(target_val[m3].clamp(min=0.0)), beta=0.15)
    m4 = head_code == 4
    if m4.any():
        total_aux = total_aux + 0.5 * F.smooth_l1_loss(aux["reg_size"][m4].float(), torch.log1p(target_val[m4].clamp(min=0.0)), beta=0.10)
    m5 = head_code == 5
    if m5.any():
        total_aux = total_aux + 0.5 * F.smooth_l1_loss(aux["reg_count"][m5].float(), torch.log1p(target_val[m5].clamp(min=0.0)), beta=0.15)

    # 2. Direct Differentiable Role/Relation Supervision for Arm R2's QueryConditionedSE3RelationalSlots
    if "rel_out" in out:
        ro = out["rel_out"]
        # Soft cross-entropy on role binding alpha_logits where training ground-truth role exists
        if role_has.any():
            log_p_a = F.log_softmax(ro["alpha_logits"].float(), dim=-1)  # [B, 3, K]
            ce_r = -(role_mask * log_p_a).sum(dim=-1)                    # [B, 3]
            total_aux = total_aux + 0.6 * ce_r[role_has].mean()

        # Facing sign supervision on chiral train rows
        if m0.any():
            total_aux = total_aux + 0.4 * F.mse_loss(ro["s_face"][m0].float(), face_gt[m0])
            # Direct physical geometry consistency: computed (cos_chiral, sin_chiral) vs gt (cos, sin)
            pred_sc_c = torch.stack([ro["cos_chiral"][m0], ro["sin_chiral"][m0]], dim=-1)
            total_aux = total_aux + 0.6 * F.mse_loss(pred_sc_c, sc_gt[m0])

        # Camera-pose binding supervision on motion train rows
        has_cam = (cam_a_gt >= 0) & (cam_b_gt >= 0)
        if has_cam.any():
            total_aux = total_aux + 0.4 * F.cross_entropy(ro["beta_logits"][has_cam, 0, :].float(), cam_a_gt[has_cam])
            total_aux = total_aux + 0.4 * F.cross_entropy(ro["beta_logits"][has_cam, 1, :].float(), cam_b_gt[has_cam])
            pred_sc_m = torch.stack([ro["cos_dyaw"][has_cam], ro["sin_dyaw"][has_cam]], dim=-1)
            total_aux = total_aux + 0.6 * F.mse_loss(pred_sc_m, sc_gt[has_cam])

        # Relative size direct log-ratio alignment on rel_size train rows
        if m2.any():
            # log_size_ratio > 0 => obj2 (cls=1) is larger; < 0 => obj1 (cls=0) is larger
            total_aux = total_aux + 0.4 * F.binary_cross_entropy_with_logits(
                3.0 * ro["log_size_ratio"][m2].float(), target_cls[m2].float()
            )

    return total_aux


# ---------------------------------------------------------------------------
# Arm Specs & Equal-Budget Multi-Seed Trainer
# ---------------------------------------------------------------------------


@dataclass
class FollowUpArmSpec:
    name: str
    use_relational_slots: bool
    whole_vis_mask_prob: float = 0.25
    lambda_aux: float = 0.50
    lambda_cf_cons: float = 0.50
    lambda_cf_margin: float = 0.30
    gate_lr_mult: float = 3.0


FOLLOWUP_ARMS: List[FollowUpArmSpec] = [
    FollowUpArmSpec(
        name="ArmR1_WholeVisMask25_AuxSlotReadout",
        use_relational_slots=False,
        whole_vis_mask_prob=0.25,
        lambda_aux=0.50,
    ),
    FollowUpArmSpec(
        name="ArmR2_SE3RelationalSlots_WholeVisMask25_AuxSlotReadout",
        use_relational_slots=True,
        whole_vis_mask_prob=0.25,
        lambda_aux=0.50,
    ),
]


def train_followup_arm(
    ds: CachedSpatialDataset,
    train_aux: Dict[int, Dict[str, Any]],
    arm: FollowUpArmSpec,
    seed: int,
    total_steps: int,
    batch_size: int,
    lr: float,
    init_slot_gate: float,
    device: torch.device,
) -> Tuple[UpgradedGatedDualStreamDecoder, Dict[str, Any]]:
    seed_everything(seed)
    rng = random.Random(seed + 20011)

    cfg = RelationalDecoderConfig(
        init_slot_gate=init_slot_gate,
        use_relational_slots=arm.use_relational_slots,
        use_aux_slot_readout=True,
    )
    model = UpgradedGatedDualStreamDecoder(cfg).to(device)

    gate_params = []
    no_wd_params = []
    wd_params = []
    for n, p in model.named_parameters():
        if "slot_gate" in n:
            gate_params.append(p)
        elif "norm" in n or n.endswith(".bias") or "log_tau" in n or "cam_order_bias" in n or "count_" in n:
            no_wd_params.append(p)
        else:
            wd_params.append(p)

    optimizer = torch.optim.AdamW(
        [
            {"params": wd_params, "weight_decay": 0.01, "lr": lr},
            {"params": no_wd_params, "weight_decay": 0.0, "lr": lr},
            {"params": gate_params, "weight_decay": 0.0, "lr": lr * arm.gate_lr_mult},
        ]
    )

    pairs_by_type: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for p in ds.train_pairs:
        pairs_by_type[p["twin_type"]].append(p)
    train_chiral_lr = [i for i in ds.train_idxs if ds.rows[i]["head_type"] == "chiral_4way" and ds.rows[i]["target_cls"] in (1, 3)]
    train_mot_yaw = [i for i in ds.train_idxs if ds.rows[i]["head_type"] == "motion_yaw_2way"]
    train_rel_size = [i for i in ds.train_idxs if ds.rows[i]["head_type"] == "rel_size_2way"]

    t0 = time.perf_counter()
    model.train()
    loss_hist: List[float] = []

    for step in range(total_steps):
        warmup = min(100, total_steps // 10)
        if step < warmup:
            mult = float(step + 1) / float(max(1, warmup))
        else:
            prog = float(step - warmup) / float(max(1, total_steps - warmup))
            mult = 0.05 + 0.95 * 0.5 * (1.0 + math.cos(math.pi * prog))
        optimizer.param_groups[0]["lr"] = lr * mult
        optimizer.param_groups[1]["lr"] = lr * mult
        optimizer.param_groups[2]["lr"] = lr * arm.gate_lr_mult * mult

        # Identical balanced 64-example batch (46.9% twin families, 53.1% ordinary — exact parity with Arm 0..3!)
        n_nat_c, n_nat_m, n_nat_r = 3, 3, 3
        n_geo_c, n_geo_m, n_geo_r = 2, 2, 2
        n_ord = batch_size - 2 * (n_nat_c + n_nat_m + n_nat_r + n_geo_c + n_geo_m + n_geo_r)

        nat_c = [rng.choice(pairs_by_type["chiral_180"]) for _ in range(n_nat_c)]
        nat_m = [rng.choice(pairs_by_type["motion_yaw_reversal"]) for _ in range(n_nat_m)]
        nat_r = [rng.choice(pairs_by_type["rel_size_swap"]) for _ in range(n_nat_r)]
        geo_c_idxs = [rng.choice(train_chiral_lr) for _ in range(n_geo_c)]
        geo_m_idxs = [rng.choice(train_mot_yaw) for _ in range(n_geo_m)]
        geo_r_idxs = [rng.choice(train_rel_size) for _ in range(n_geo_r)]
        ord_idxs = [rng.choice(ds.train_ordinary_idxs) for _ in range(n_ord)]

        b_idxs: List[int] = []
        b_idxs += [p["idx_a"] for p in nat_c] + [p["idx_b"] for p in nat_c]
        b_idxs += [p["idx_a"] for p in nat_m] + [p["idx_b"] for p in nat_m]
        b_idxs += [p["idx_a"] for p in nat_r] + [p["idx_b"] for p in nat_r]
        b_idxs += geo_c_idxs + geo_c_idxs
        b_idxs += geo_m_idxs + geo_m_idxs
        b_idxs += geo_r_idxs + geo_r_idxs
        b_idxs += ord_idxs

        batch = ds.fetch_batch(b_idxs, device)
        obj_mu = batch["obj_mu"]
        obj_cov_inv = batch["obj_cov_inv"]
        obj_ext = batch["obj_ext"]
        cam_slots = batch["cam_slots"]
        target_cls = batch["target_cls"].clone()

        off = 2 * (n_nat_c + n_nat_m + n_nat_r)
        s_gc_a, s_gc_b = off, off + n_geo_c
        s_gm_a, s_gm_b = s_gc_b + n_geo_c, s_gc_b + n_geo_c + n_geo_m
        s_gr_a, s_gr_b = s_gm_b + n_geo_m, s_gm_b + n_geo_m + n_geo_r

        m_mirror = torch.zeros((batch_size,), dtype=torch.bool, device=device)
        m_mirror[s_gc_b : s_gc_b + n_geo_c] = True
        m_mirror[s_gm_b : s_gm_b + n_geo_m] = True
        for j in range(n_geo_c):
            target_cls[s_gc_b + j] = CHIRAL_MIRROR_PERM[int(target_cls[s_gc_a + j].item())]
        for j in range(n_geo_m):
            target_cls[s_gm_b + j] = 1 - int(target_cls[s_gm_a + j].item())

        obj_mu, cam_slots = apply_o3_gravity_mirror_slots(obj_mu, cam_slots, mask=m_mirror)

        swapped_ok = []
        swapped_gr: Dict[int, Tuple[str, str]] = {}
        for j in range(n_geo_r):
            r_info = ds.rows[geo_r_idxs[j]]
            ci = int(batch["cap_idxs"][s_gr_b + j].item())
            ne, nci, ok = apply_relsize_extent_swap_single(
                obj_ext[s_gr_b + j], obj_cov_inv[s_gr_b + j], ds.cap_obj_labels[ci], r_info["meta"]["obj_a"], r_info["meta"]["obj_b"]
            )
            if ok:
                obj_ext[s_gr_b + j] = ne
                obj_cov_inv[s_gr_b + j] = nci
                target_cls[s_gr_b + j] = 1 - int(target_cls[s_gr_a + j].item())
                swapped_gr[s_gr_b + j] = (r_info["meta"]["obj_a"], r_info["meta"]["obj_b"])
            swapped_ok.append(ok)

        # Random gravity-preserving SO(2) yaw augmentation on train slots (preserves ALL answers!)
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
                whole_vis_mask_prob=arm.whole_vis_mask_prob,
                return_aux=True,
            )
            loss_task = compute_task_loss_per_example(out, batch["head_code"], target_cls, batch["target_val"]).mean()

            cons_terms: List[torch.Tensor] = []
            marg_terms: List[torch.Tensor] = []

            c0, c1 = 0, n_nat_c
            lc, lm = compute_paired_cf_loss(
                out["chiral_4way"][c0:c1], out["chiral_4way"][c1 : c1 + n_nat_c],
                target_cls[c0:c1], target_cls[c1 : c1 + n_nat_c], CHIRAL_OPP_PERM,
            )
            cons_terms.append(lc); marg_terms.append(lm)

            m0, m1 = 2 * n_nat_c, 2 * n_nat_c + n_nat_m
            lc, lm = compute_paired_cf_loss(
                out["motion_yaw_2way"][m0:m1], out["motion_yaw_2way"][m1 : m1 + n_nat_m],
                target_cls[m0:m1], target_cls[m1 : m1 + n_nat_m], BIN_FLIP_PERM,
            )
            cons_terms.append(lc); marg_terms.append(lm)

            r0, r1 = m1 + n_nat_m, m1 + n_nat_m + n_nat_r
            lc, lm = compute_paired_cf_loss(
                out["rel_size_2way"][r0:r1], out["rel_size_2way"][r1 : r1 + n_nat_r],
                target_cls[r0:r1], target_cls[r1 : r1 + n_nat_r], BIN_FLIP_PERM,
            )
            cons_terms.append(lc); marg_terms.append(lm)

            lc, lm = compute_paired_cf_loss(
                out["chiral_4way"][s_gc_a : s_gc_a + n_geo_c], out["chiral_4way"][s_gc_b : s_gc_b + n_geo_c],
                target_cls[s_gc_a : s_gc_a + n_geo_c], target_cls[s_gc_b : s_gc_b + n_geo_c], CHIRAL_MIRROR_PERM,
            )
            cons_terms.append(lc); marg_terms.append(lm)

            lc, lm = compute_paired_cf_loss(
                out["motion_yaw_2way"][s_gm_a : s_gm_a + n_geo_m], out["motion_yaw_2way"][s_gm_b : s_gm_b + n_geo_m],
                target_cls[s_gm_a : s_gm_a + n_geo_m], target_cls[s_gm_b : s_gm_b + n_geo_m], BIN_FLIP_PERM,
            )
            cons_terms.append(lc); marg_terms.append(lm)

            ok_j = [j for j, flag in enumerate(swapped_ok) if flag]
            if ok_j:
                ia = torch.tensor([s_gr_a + j for j in ok_j], device=device)
                ib = torch.tensor([s_gr_b + j for j in ok_j], device=device)
                lc, lm = compute_paired_cf_loss(
                    out["rel_size_2way"][ia], out["rel_size_2way"][ib], target_cls[ia], target_cls[ib], BIN_FLIP_PERM
                )
                cons_terms.append(lc); marg_terms.append(lm)

            loss_cons = torch.stack(cons_terms).mean()
            loss_marg = torch.stack(marg_terms).mean()
            loss_aux = compute_aux_slot_and_relation_losses(
                out, batch, b_idxs, train_aux, target_cls, m_mirror, swapped_gr, device
            )
            loss = loss_task + arm.lambda_cf_cons * loss_cons + arm.lambda_cf_margin * loss_marg + arm.lambda_aux * loss_aux

        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
        optimizer.step()
        loss_hist.append(float(loss.item()))

    rel_params = sum(p.numel() for p in model.rel_slot_module.parameters()) if model.rel_slot_module is not None else 0
    tr_info = {
        "arm": arm.name,
        "seed": seed,
        "steps": total_steps,
        "batch_size": batch_size,
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "final_loss_avg50": round(float(np.mean(loss_hist[-50:])), 4),
        "slot_gates": model.slot_gate_values(),
        "rel_slot_module_params": int(rel_params),
    }
    return model, tr_info


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--steps", type=int, default=1200)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--lr", type=float, default=6e-4)
    parser.add_argument("--init-slot-gate", type=float, default=0.25)
    parser.add_argument("--seeds", type=str, default="17,42,103")
    args = parser.parse_args()

    device = torch.device("cuda:0")
    seeds = [int(x.strip()) for x in args.seeds.split(",") if x.strip()]
    ds = CachedSpatialDataset(CACHE_DIR)
    train_aux = build_train_aux_targets(ds)

    summary_path = RESULTS_DIR / "ab_results_summary.json"
    existing = json.loads(summary_path.read_text())
    agg_by_arm: Dict[str, Any] = dict(existing["aggregate_by_arm"])
    per_seed_runs: Dict[str, Any] = dict(existing["per_seed_runs"])

    t_all = time.perf_counter()
    for arm in FOLLOWUP_ARMS:
        per_seed_runs[arm.name] = []
        print(f"\n================ {arm.name} (init_slot_gate={args.init_slot_gate}) ================", flush=True)
        for seed in seeds:
            model, tr_info = train_followup_arm(
                ds=ds,
                train_aux=train_aux,
                arm=arm,
                seed=seed,
                total_steps=args.steps,
                batch_size=args.batch_size,
                lr=args.lr,
                init_slot_gate=args.init_slot_gate,
                device=device,
            )
            ev = BASE.evaluate_model_full(model, ds, device)
            per_seed_runs[arm.name].append({"train": tr_info, "eval": ev})
            print(
                f"  [seed={seed}] {tr_info['elapsed_sec']:5.1f}s (rel_params={tr_info['rel_slot_module_params']}) | "
                f"both_twins={ev['clean']['both_twins_correct']:5.2f}% "
                f"(chiral={ev['clean']['both_chiral_180']:5.2f}%, nonprior={ev['clean']['both_chiral_nonprior']:5.2f}%, "
                f"mot={ev['clean']['both_motion_yaw']:5.2f}%, relsz={ev['clean']['both_rel_size_swap']:5.2f}%) | "
                f"overall={ev['clean']['overall_task_acc']:5.2f}% | ord={ev['clean']['ordinary_non_twin_acc']:5.2f}% | "
                f"shuf_drop={ev['slot_shuffle_drop_overall_pp']:+5.2f}pp (twins {ev['slot_shuffle_drop_both_twins_pp']:+5.2f}pp) | "
                f"corr_flip={ev['interventions']['correct_flip_all_pct']:5.2f}% (unseen={ev['interventions']['never_trained_correct_flip_pct']:5.2f}%) | "
                f"gates=({ev['slot_gates']['1']:+.3f}, {ev['slot_gates']['3']:+.3f})",
                flush=True,
            )
            if seed == seeds[0]:
                torch.save(
                    {"arm": asdict(arm), "cfg": asdict(model.cfg), "state_dict": model.state_dict()},
                    RESULTS_DIR / f"ckpt_{arm.name}_s{seed}.pt",
                )
            del model
            torch.cuda.empty_cache()

        agg_by_arm[arm.name] = aggregate_seeds(per_seed_runs[arm.name])
        ag = agg_by_arm[arm.name]
        print(
            f"  >> MEAN±SD ({len(seeds)}s): both_twins={ag['both_twins_correct']['mean']:.2f}±{ag['both_twins_correct']['std']:.2f}% | "
            f"overall={ag['overall_task_acc']['mean']:.2f}±{ag['overall_task_acc']['std']:.2f}% | "
            f"ord={ag['ordinary_non_twin_acc']['mean']:.2f}±{ag['ordinary_non_twin_acc']['std']:.2f}% | "
            f"shuf_drop={ag['slot_shuffle_drop_overall_pp']['mean']:+.2f}pp (twins {ag['slot_shuffle_drop_both_twins_pp']['mean']:+.2f}pp) | "
            f"corr_flip={ag['correct_flip_all_pct']['mean']:.2f}% (unseen {ag['never_trained_correct_flip_pct']['mean']:.2f}%)",
            flush=True,
        )

    verdict_r1 = apply_codex_kill_bar(agg_by_arm, "ArmR1_WholeVisMask25_AuxSlotReadout")
    verdict_r2 = apply_codex_kill_bar(agg_by_arm, "ArmR2_SE3RelationalSlots_WholeVisMask25_AuxSlotReadout")

    existing["aggregate_by_arm"] = agg_by_arm
    existing["per_seed_runs"] = per_seed_runs
    existing["followup_arms_spec"] = [asdict(a) for a in FOLLOWUP_ARMS]
    existing["codex_kill_bar_armR1"] = verdict_r1
    existing["codex_kill_bar_armR2"] = verdict_r2
    existing["followup_elapsed_sec"] = round(time.perf_counter() - t_all, 2)
    summary_path.write_text(json.dumps(existing, indent=2))

    print("\n================ FOLLOW-UP CODEX BS4 #4 KILL-BAR VERDICTS ================", flush=True)
    print(json.dumps({"ArmR1": verdict_r1, "ArmR2": verdict_r2}, indent=2), flush=True)
    print(f"[DONE] Appended Arm R1 & Arm R2 results to {summary_path} in {time.perf_counter()-t_all:.1f}s", flush=True)


if __name__ == "__main__":
    main()
