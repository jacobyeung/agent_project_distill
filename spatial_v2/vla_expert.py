"""300M-scalable System-1 SE(3) FlowExpert VLA action head (<18 ms/chunk)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

from .config import FlowExpertConfig, VLAActionHeadConfig
from .epi_adapter import RMSNorm
from .geo_heads import matrix_to_rotation_6d


def _sinusoidal_time_embedding(t: torch.Tensor, freqs: torch.Tensor, dim: int) -> torch.Tensor:
    args = t.float().unsqueeze(-1) * freqs.unsqueeze(0) * 1000.0
    emb = torch.cat([torch.sin(args), torch.cos(args)], dim=-1)
    return (F.pad(emb, (0, 1)) if dim % 2 == 1 else emb).to(t.dtype)


class _CrossAttention(nn.Module):
    def __init__(self, d_model: int, num_heads: int) -> None:
        super().__init__()
        self.num_heads, self.head_dim = num_heads, d_model // num_heads
        self.q_proj = nn.Linear(d_model, d_model, bias=False)
        self.kv_proj = nn.Linear(d_model, 2 * d_model, bias=False)
        self.out_proj = nn.Linear(d_model, d_model, bias=False)

    def project_kv(self, memory: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
        bsz, mem_len, _ = memory.shape
        k, v = self.kv_proj(memory).view(bsz, mem_len, 2, self.num_heads, self.head_dim).unbind(dim=2)
        return k.transpose(1, 2), v.transpose(1, 2)

    def forward(
        self, x: torch.Tensor, kv_cache: Tuple[torch.Tensor, torch.Tensor], memory_mask: Optional[torch.Tensor] = None
    ) -> torch.Tensor:
        bsz, seqlen, dim = x.shape
        q = self.q_proj(x).view(bsz, seqlen, self.num_heads, self.head_dim).transpose(1, 2)
        attn_mask = memory_mask[:, None, None, :] if memory_mask is not None else None
        out = F.scaled_dot_product_attention(q, kv_cache[0], kv_cache[1], attn_mask=attn_mask, is_causal=False)
        return self.out_proj(out.transpose(1, 2).contiguous().view(bsz, seqlen, dim))


class _FlowExpertBlock(nn.Module):
    def __init__(self, d_model: int, num_heads: int, mlp_ratio: float = 4.0, ca_gate_init: float = 0.0) -> None:
        super().__init__()
        self.num_heads, self.head_dim = num_heads, d_model // num_heads
        self.norm_sa = RMSNorm(d_model)
        self.sa_qkv = nn.Linear(d_model, 3 * d_model, bias=False)
        self.sa_out = nn.Linear(d_model, d_model, bias=False)
        self.norm_ca = RMSNorm(d_model)
        self.cross_attn = _CrossAttention(d_model, num_heads)
        self.ca_gate = nn.Parameter(torch.full((d_model,), float(ca_gate_init)))
        self.norm_ffn = RMSNorm(d_model)
        hid = int(d_model * mlp_ratio)
        self.w12 = nn.Linear(d_model, 2 * hid, bias=False)
        self.w3 = nn.Linear(hid, d_model, bias=False)
        self.ada_mod = nn.Linear(d_model, 4 * d_model)
        nn.init.zeros_(self.ada_mod.weight)
        nn.init.zeros_(self.ada_mod.bias)

    def forward(
        self, x: torch.Tensor, t_emb: torch.Tensor, kv_cache: Tuple[torch.Tensor, torch.Tensor],
        memory_mask: Optional[torch.Tensor] = None,
    ) -> torch.Tensor:
        bsz, seqlen, dim = x.shape
        s_sa, b_sa, s_ffn, b_ffn = self.ada_mod(t_emb).unsqueeze(1).chunk(4, dim=-1)
        h = self.norm_sa(x) * (1.0 + s_sa) + b_sa
        q, k, v = self.sa_qkv(h).view(bsz, seqlen, 3, self.num_heads, self.head_dim).unbind(dim=2)
        sa = F.scaled_dot_product_attention(q.transpose(1, 2), k.transpose(1, 2), v.transpose(1, 2), is_causal=False)
        x = x + self.sa_out(sa.transpose(1, 2).contiguous().view(bsz, seqlen, dim))
        x = x + self.ca_gate.to(x.dtype) * self.cross_attn(self.norm_ca(x), kv_cache, memory_mask=memory_mask)
        u, g = self.w12(self.norm_ffn(x) * (1.0 + s_ffn) + b_ffn).chunk(2, dim=-1)
        return x + self.w3(F.silu(g) * u)


@dataclass
class FlowMemoryCache:
    layer_kvs: List[Tuple[torch.Tensor, torch.Tensor]]
    memory_mask: Optional[torch.Tensor]


class FlowExpert(nn.Module):
    """System-1 SE(3) Flow-Matching Action Expert reading mid-trunk 3D + 4D flow taps."""

    def __init__(self, cfg: FlowExpertConfig, lm_hidden_size: int) -> None:
        super().__init__()
        self.cfg = cfg
        d = cfg.d_model
        self.tap_projs = nn.ModuleDict(
            {str(l): nn.Sequential(RMSNorm(lm_hidden_size), nn.Linear(lm_hidden_size, d, bias=False)) for l in cfg.tap_layers}
        )
        self.tap_ids = nn.ParameterDict({str(l): nn.Parameter(torch.zeros(1, 1, d)) for l in cfg.tap_layers})
        self.geo_proj = nn.Linear(cfg.geo_token_dim, d)
        self.mem_norm = RMSNorm(d)
        self.proprio_proj = nn.Sequential(nn.Linear(cfg.proprio_dim, d), nn.SiLU(), nn.Linear(d, d))
        self.subgoal_proj = nn.Sequential(nn.Linear(cfg.subgoal_dim, d), nn.SiLU(), nn.Linear(d, d))
        self.subgoal_gate = nn.Parameter(torch.zeros(d))  # zero-init ONLY the multiplicative gate
        self.action_in = nn.Linear(cfg.action_dim, d)
        self.action_pos = nn.Parameter(torch.randn(1, cfg.chunk_size, d) * 0.02)
        half = d // 2
        self.register_buffer(
            "time_freqs",
            torch.exp(-math.log(10000.0) * torch.arange(half, dtype=torch.float32) / max(half - 1, 1)),
            persistent=False,
        )
        self.time_mlp = nn.Sequential(nn.Linear(d, d), nn.SiLU(), nn.Linear(d, d))
        self.blocks = nn.ModuleList(
            [_FlowExpertBlock(d, cfg.num_heads, cfg.mlp_ratio, ca_gate_init=cfg.ca_gate_init) for _ in range(cfg.num_layers)]
        )
        self.out_norm = RMSNorm(d)
        self.action_out = nn.Linear(d, cfg.action_dim)

    @staticmethod
    def _encode_subgoal(t_goal: torch.Tensor) -> torch.Tensor:
        if t_goal.ndim == 3 and t_goal.shape[-2:] == (4, 4):
            return torch.cat([matrix_to_rotation_6d(t_goal[:, :3, :3]), t_goal[:, :3, 3]], dim=-1)
        return t_goal

    def precompute_memory(
        self,
        backbone_taps: Dict[int, torch.Tensor],
        geo_tokens: Optional[torch.Tensor] = None,
        memory_mask: Optional[torch.Tensor] = None,
        detach_backbone: Optional[bool] = None,
    ) -> FlowMemoryCache:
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
        if geo_tokens is not None:
            g = geo_tokens.detach() if do_detach else geo_tokens
            if g.ndim > 3:
                g = g.reshape(g.shape[0], -1, g.shape[-1])
            parts.append(self.geo_proj(g.to(self.geo_proj.weight.dtype)))
        if not parts:
            raise ValueError("FlowExpert requires at least one backbone tap or geo_tokens tensor")
        memory = self.mem_norm(torch.cat(parts, dim=1))
        return FlowMemoryCache([blk.cross_attn.project_kv(memory) for blk in self.blocks], memory_mask)

    def predict_velocity(
        self,
        noisy_actions: torch.Tensor,
        flow_t: torch.Tensor,
        proprio: torch.Tensor,
        memory_cache: FlowMemoryCache,
        t_goal: Optional[torch.Tensor] = None,
    ) -> torch.Tensor:
        w_dtype = self.action_in.weight.dtype
        noisy_a = noisy_actions.to(w_dtype)
        prop_in = proprio.to(w_dtype)
        t_emb = self.time_mlp(_sinusoidal_time_embedding(flow_t.to(w_dtype), self.time_freqs, self.cfg.d_model))
        prop_tok = self.proprio_proj(prop_in).unsqueeze(1)
        if t_goal is not None:
            g_vec = self._encode_subgoal(t_goal).to(w_dtype)
            prop_tok = prop_tok + (self.subgoal_gate.to(w_dtype) * self.subgoal_proj(g_vec)).unsqueeze(1)
        act_tok = self.action_in(noisy_a) + self.action_pos[:, : noisy_a.shape[1], :].to(w_dtype)
        x = torch.cat([prop_tok, act_tok], dim=1)
        for blk, kv in zip(self.blocks, memory_cache.layer_kvs):
            x = blk(x, t_emb=t_emb, kv_cache=kv, memory_mask=memory_cache.memory_mask)
        return self.action_out(self.out_norm(x[:, 1:, :]))

    def compute_loss(
        self,
        actions_gt: torch.Tensor,
        proprio: torch.Tensor,
        backbone_taps: Dict[int, torch.Tensor],
        geo_tokens: Optional[torch.Tensor] = None,
        t_goal: Optional[torch.Tensor] = None,
        memory_mask: Optional[torch.Tensor] = None,
        detach_backbone: Optional[bool] = None,
    ) -> torch.Tensor:
        bsz = actions_gt.shape[0]
        flow_t = (
            torch.distributions.Beta(self.cfg.beta_alpha, self.cfg.beta_beta)
            .sample((bsz,))
            .to(device=actions_gt.device, dtype=torch.float32)
            .clamp(1e-3, 1.0 - 1e-3)
        )
        noise = torch.randn_like(actions_gt)
        t_v = flow_t.to(actions_gt.dtype).view(bsz, 1, 1)
        cache = self.precompute_memory(backbone_taps, geo_tokens, memory_mask, detach_backbone)
        pred_v = self.predict_velocity((1.0 - t_v) * noise + t_v * actions_gt, flow_t.to(actions_gt.dtype), proprio, cache, t_goal)
        return F.mse_loss(pred_v.float(), (actions_gt - noise).float())

    @torch.no_grad()
    def sample_actions(
        self,
        proprio: torch.Tensor,
        backbone_taps: Dict[int, torch.Tensor],
        geo_tokens: Optional[torch.Tensor] = None,
        t_goal: Optional[torch.Tensor] = None,
        memory_mask: Optional[torch.Tensor] = None,
        num_steps: Optional[int] = None,
        noise: Optional[torch.Tensor] = None,
    ) -> torch.Tensor:
        steps = self.cfg.default_ode_steps if num_steps is None else num_steps
        bsz = proprio.shape[0]
        x = (
            torch.randn((bsz, self.cfg.chunk_size, self.cfg.action_dim), device=proprio.device, dtype=proprio.dtype)
            if noise is None
            else noise.clone()
        )
        cache = self.precompute_memory(backbone_taps, geo_tokens, memory_mask)
        dt = 1.0 / float(steps)
        for s in range(steps):
            t_cur = torch.full((bsz,), s * dt, device=proprio.device, dtype=proprio.dtype)
            x = x + dt * self.predict_velocity(x, t_cur, proprio, cache, t_goal)
        return x


@dataclass
class ActionDistributionOutput:
    """Unified action distribution returned by QwenOFTHead, FlowExpert, or NavActionHead."""

    mode: str
    actions_mean: Optional[torch.Tensor] = None       # [B, chunk_size, action_dim] for QwenOFT / FlowExpert
    actions_log_std: Optional[torch.Tensor] = None    # [B, chunk_size, action_dim] for QwenOFT
    nav_logits: Optional[torch.Tensor] = None         # [B, nav_num_actions] for NavActionHead
    nav_polar_subgoal: Optional[torch.Tensor] = None  # [B, 3] = [sin(theta), cos(theta), range_m]
    # Optional BS4 CanonicalContactHead outputs (all None when canonical_contact_conditioning=False)
    p_target_base: Optional[torch.Tensor] = None      # [B, 3] fp32 robot-base target contact position
    p_ref_base: Optional[torch.Tensor] = None         # [B, 3] fp32 robot-base reference object position
    r_target: Optional[torch.Tensor] = None           # [B, 3] fp32 = p_target^base - p_gripper^base
    r_ref: Optional[torch.Tensor] = None              # [B, 3] fp32 = p_target^base - p_ref^base
    actions_canon: Optional[torch.Tensor] = None      # [B, chunk_size, action_dim] canonical branch action
    actions_vlm: Optional[torch.Tensor] = None        # [B, chunk_size, action_dim] VLM branch action
    log_sigma_target: Optional[torch.Tensor] = None   # [B] fp32 log localization uncertainty of target
    log_sigma_ref: Optional[torch.Tensor] = None      # [B] fp32 log localization uncertainty of reference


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

    Uses fp64-internal relative transforms -> fp32 output and robot-base / gravity axes ONLY
    (NEVER covariance eigenvectors, ZERO `.detach()`!).
    Returns:
      - desc: `[B, 24]` fp32 canonical contact feature vector
      - r_target: `[B, 3]` fp32 = `p_target^base - p_gripper^base`
      - r_ref: `[B, 3]` fp32 = `p_target^base - p_ref^base`
    """
    with torch.amp.autocast(device_type=p_target_base.device.type, enabled=False):
        pt = p_target_base.to(torch.float64)
        pr = p_ref_base.to(torch.float64)
        pg = p_gripper_base.to(torch.float64)
        vg = v_gripper_base.to(torch.float64)

        r_target_d = pt - pg
        d_target_d = torch.sqrt((r_target_d * r_target_d).sum(dim=-1, keepdim=True) + 1e-8)
        u_target_d = r_target_d / (d_target_d + 1e-4)

        r_ref_d = pt - pr
        d_ref_d = torch.sqrt((r_ref_d * r_ref_d).sum(dim=-1, keepdim=True) + 1e-8)
        r_grip_to_ref_d = pr - pg

        v_rel_d = -vg
        v_close_d = (vg * u_target_d).sum(dim=-1, keepdim=True)

        r_target = r_target_d.to(torch.float32)
        d_target = d_target_d.to(torch.float32)
        u_target = u_target_d.to(torch.float32)
        r_ref = r_ref_d.to(torch.float32)
        d_ref = d_ref_d.to(torch.float32)
        r_grip_to_ref = r_grip_to_ref_d.to(torch.float32)
        v_rel = v_rel_d.to(torch.float32)
        v_close = v_close_d.to(torch.float32)

        lst = log_sigma_target.float().reshape(-1, 1)
        ct = conf_target.float().reshape(-1, 1)
        lsr = log_sigma_ref.float().reshape(-1, 1)
        cr = conf_ref.float().reshape(-1, 1)
        gw = gripper_width.float().reshape(-1, 1)
        gw_closed = torch.sigmoid((0.055 - gw) * 80.0)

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


class CanonicalContactHead(nn.Module):
    """Differentiable robot-base canonical contact conditioning head (BS4 Candidate #1).

    Softly selects `[target, reference]` from robot-base `StructuredSE3ControlSlots` using
    instruction-conditioned LM tap memory, computes precision-weighted `p_target^base`, `p_ref^base`,
    `r_target = p_target^base - p_gripper^base`, and `r_ref = p_target^base - p_ref^base` in fp64->fp32
    (zero `.detach()`, zero covariance eigenvectors!), and outputs:
      - `canon_q_emb [B, d_model]` to condition `QwenOFTHead`'s action queries,
      - `a_canon [B, chunk_size, action_dim]` strictly from robot-base canonical geometry + gripper state,
      - uncertainty-aware fusion gate `g` blending `a_vlm` and `a_canon`.
    """

    def __init__(
        self,
        d_model: int,
        slot_dim: int = 256,
        chunk_size: int = 8,
        action_dim: int = 7,
        num_heads: int = 8,
        contact_dim: int = 24,
    ) -> None:
        super().__init__()
        self.d_model = int(d_model)
        self.slot_dim = int(slot_dim)
        self.chunk_size = int(chunk_size)
        self.action_dim = int(action_dim)
        self.contact_dim = int(contact_dim)

        # Instruction + gripper-phase conditioned queries for [0=target, 1=reference]
        self.role_queries = nn.Parameter(torch.randn(1, 2, d_model) * 0.02)
        self.phase_proj = nn.Sequential(nn.Linear(2, d_model), nn.SiLU(), nn.Linear(d_model, d_model))
        self.mem_q_norm = RMSNorm(d_model)
        self.mem_ca = _CrossAttention(d_model, num_heads)

        # Soft relational slot selector over StructuredSE3ControlSlots entity tokens
        self.slot_norm = RMSNorm(slot_dim)
        self.slot_k_proj = nn.Linear(slot_dim, d_model, bias=False)
        self.slot_q_proj = nn.Linear(d_model, d_model, bias=False)

        # Canonical descriptor (24-D) -> action query conditioning & robot-base action chunk decoder
        self.canon_to_query = nn.Sequential(nn.Linear(contact_dim, d_model), nn.SiLU(), nn.Linear(d_model, d_model))
        self.canon_action_mlp = nn.Sequential(
            nn.Linear(contact_dim + 5, d_model),
            nn.SiLU(),
            nn.Linear(d_model, d_model),
            nn.SiLU(),
            nn.Linear(d_model, chunk_size * action_dim),
        )

        # Uncertainty-aware residual fusion gate g in (0, 1): a = a_vlm + g * (a_canon - a_vlm)
        gate_hid = max(d_model // 2, 16)
        self.fusion_gate_mlp = nn.Sequential(
            nn.Linear(contact_dim + d_model, gate_hid),
            nn.SiLU(),
            nn.Linear(gate_hid, action_dim),
        )
        nn.init.normal_(self.fusion_gate_mlp[-1].weight, mean=0.0, std=1e-3)
        nn.init.constant_(self.fusion_gate_mlp[-1].bias, 0.0)

    @staticmethod
    def _parse_proprio_base(
        proprio: Optional[torch.Tensor],
        bsz: int,
        device: torch.device,
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        """Extract `(p_gripper [B,3], rot_aa [B,3], fingers [B,2], grip_width [B,1])` in fp32."""
        if proprio is None:
            zeros3 = torch.zeros((bsz, 3), device=device, dtype=torch.float32)
            zeros2 = torch.zeros((bsz, 2), device=device, dtype=torch.float32)
            zeros1 = torch.zeros((bsz, 1), device=device, dtype=torch.float32)
            return zeros3, zeros3, zeros2, zeros1
        pf = proprio.float()
        dim = pf.shape[-1]
        if dim >= 8:
            p_grip = pf[:, :3]
            rot_aa = pf[:, 3:6]
            fingers = pf[:, 6:8]
            grip_w = (pf[:, 6] - pf[:, 7]).unsqueeze(-1)
            return p_grip, rot_aa, fingers, grip_w
        padded = F.pad(pf, (0, max(0, 8 - dim)))
        p_grip = padded[:, :3]
        rot_aa = padded[:, 3:6]
        fingers = padded[:, 6:8]
        grip_w = (padded[:, 6] - padded[:, 7]).unsqueeze(-1)
        return p_grip, rot_aa, fingers, grip_w

    def forward(
        self,
        memory: torch.Tensor,                      # [B, L_mem, d_model]
        slot_pos_base: torch.Tensor,               # [B, E, 3]
        slot_log_sigma: torch.Tensor,              # [B, E]
        slot_conf: torch.Tensor,                   # [B, E]
        slot_tokens: torch.Tensor,                 # [B, E, slot_dim]
        proprio: Optional[torch.Tensor] = None,    # [B, proprio_dim]
        gripper_vel: Optional[torch.Tensor] = None,# [B, 3]
        memory_mask: Optional[torch.Tensor] = None,# [B, L_mem] bool
    ) -> Dict[str, torch.Tensor]:
        bsz = memory.shape[0]
        device = memory.device
        w_dtype = self.slot_k_proj.weight.dtype

        p_grip, rot_aa, fingers, grip_w = self._parse_proprio_base(proprio, bsz, device)
        v_grip = (
            gripper_vel.float()
            if gripper_vel is not None
            else torch.zeros((bsz, 3), device=device, dtype=torch.float32)
        )
        grip_closed = torch.sigmoid((0.055 - grip_w) * 80.0)
        phase_in = torch.cat([grip_w, grip_closed], dim=-1).to(w_dtype)

        # 1. Instruction + gripper-phase conditioned queries for [target, reference]
        q_base = self.role_queries.to(w_dtype).expand(bsz, -1, -1) + self.phase_proj(phase_in).unsqueeze(1)
        mem_in = memory.to(w_dtype)
        kv_mem = self.mem_ca.project_kv(mem_in)
        q_roles = q_base + self.mem_ca(self.mem_q_norm(q_base), kv_mem, memory_mask=memory_mask)

        # 2. Soft attention over entity slots + exact fp64->fp32 affine precision fusion (SE(3)-equivariant!)
        s_tok = self.slot_k_proj(self.slot_norm(slot_tokens.to(w_dtype)))  # [B, E, d]
        q_sel = self.slot_q_proj(q_roles)                                  # [B, 2, d]
        attn_logits = torch.bmm(q_sel.float(), s_tok.float().transpose(1, 2)) / math.sqrt(float(self.d_model))

        with torch.amp.autocast(device_type=device.type, enabled=False):
            conf_f = slot_conf.float().clamp(min=1e-4, max=1.0)
            lsig_f = slot_log_sigma.float().clamp(-4.0, 2.0)
            alpha = F.softmax(attn_logits + torch.log(conf_f).unsqueeze(1), dim=-1)  # [B, 2, E]

            prec_slot = conf_f.to(torch.float64) / (torch.exp(2.0 * lsig_f.to(torch.float64)) + 1e-4)  # [B, E]
            w_raw = alpha.to(torch.float64) * prec_slot.unsqueeze(1) + 1e-9                            # [B, 2, E]
            w_norm = w_raw / w_raw.sum(dim=-1, keepdim=True).clamp(min=1e-12)                          # exact sum=1
            p_sel = torch.bmm(w_norm, slot_pos_base.to(torch.float64)).to(torch.float32)               # [B, 2, 3]
            prec_sel = (alpha.to(torch.float64) * prec_slot.unsqueeze(1)).sum(dim=-1).clamp(min=1e-6).to(torch.float32)
            log_sigma_sel = (-0.5 * torch.log(prec_sel)).clamp(-4.0, 2.0)                              # [B, 2]
            conf_sel = (alpha.float() * conf_f.unsqueeze(1)).sum(dim=-1).clamp(0.0, 1.0)               # [B, 2]

            p_target_base = p_sel[:, 0]
            p_ref_base = p_sel[:, 1]
            canon_desc, r_target, r_ref = compute_canonical_contact_descriptor(
                p_target_base=p_target_base,
                p_ref_base=p_ref_base,
                log_sigma_target=log_sigma_sel[:, 0],
                conf_target=conf_sel[:, 0],
                log_sigma_ref=log_sigma_sel[:, 1],
                conf_ref=conf_sel[:, 1],
                p_gripper_base=p_grip,
                v_gripper_base=v_grip,
                gripper_width=grip_w,
            )

        # 3. Canonical robot-base action chunk prediction & query conditioning embedding
        canon_desc_w = canon_desc.to(w_dtype)
        canon_act_in = torch.cat([canon_desc_w, rot_aa.to(w_dtype), fingers.to(w_dtype)], dim=-1)  # [B, 29]
        a_canon = self.canon_action_mlp(canon_act_in).view(bsz, self.chunk_size, self.action_dim)
        canon_q_emb = self.canon_to_query(canon_desc_w)  # [B, d_model]

        return {
            "p_target_base": p_target_base,
            "p_ref_base": p_ref_base,
            "log_sigma_target": log_sigma_sel[:, 0],
            "log_sigma_ref": log_sigma_sel[:, 1],
            "r_target": r_target,
            "r_ref": r_ref,
            "canon_desc": canon_desc,
            "canon_q_emb": canon_q_emb,
            "a_canon": a_canon,
            "slot_attn": alpha,
        }

    def blend_actions(
        self,
        a_vlm: torch.Tensor,        # [B, chunk_size, action_dim]
        a_canon: torch.Tensor,      # [B, chunk_size, action_dim]
        canon_desc: torch.Tensor,   # [B, 24]
        h_decoder: torch.Tensor,    # [B, chunk_size, d_model]
    ) -> torch.Tensor:
        """Uncertainty-aware convex residual blend `a_pred = a_vlm + g * (a_canon - a_vlm)`."""
        w_dtype = self.fusion_gate_mlp[0].weight.dtype
        c_exp = canon_desc.to(w_dtype).unsqueeze(1).expand(-1, h_decoder.shape[1], -1)
        gate = torch.sigmoid(self.fusion_gate_mlp(torch.cat([c_exp, h_decoder.to(w_dtype)], dim=-1)))
        return a_vlm + gate.to(a_vlm.dtype) * (a_canon.to(a_vlm.dtype) - a_vlm)


class QwenOFTHead(nn.Module):
    """Primary LIBERO QwenOFT continuous action-chunk readout on instruction-conditioned LM taps.

    Identical action queries, proprioception projection, and 7-D chunk decoder across baseline and
    candidate arms; exposes geometry strictly through instruction-conditioned LM taps (`detach_backbone=False`
    by default so `action_loss` ALONE flows gradients end-to-end back to the visual/geometry stack).
    When `cfg.canonical_contact_conditioning=True`, attaches `CanonicalContactHead` (BS4 Candidate #1);
    when `False` (default), allocates 0 extra parameters and preserves exact 0.0 legacy identity.
    """

    def __init__(self, cfg: VLAActionHeadConfig, lm_hidden_size: int, slot_dim: int = 256) -> None:
        super().__init__()
        self.cfg = cfg
        self.slot_dim = int(slot_dim)
        d = cfg.d_model
        self.tap_projs = nn.ModuleDict(
            {
                str(l): nn.Sequential(RMSNorm(lm_hidden_size), nn.Linear(lm_hidden_size, d, bias=False))
                for l in cfg.tap_layers
            }
        )
        self.tap_ids = nn.ParameterDict({str(l): nn.Parameter(torch.zeros(1, 1, d)) for l in cfg.tap_layers})
        self.mem_norm = RMSNorm(d)

        self.action_queries = nn.Parameter(torch.randn(1, cfg.chunk_size, d) * 0.02)
        self.proprio_proj = nn.Sequential(nn.Linear(cfg.proprio_dim, d), nn.SiLU(), nn.Linear(d, d))
        self.cross_attn = _CrossAttention(d, cfg.num_heads)
        self.q_norm = RMSNorm(d)
        self.ffn = nn.Sequential(
            RMSNorm(d),
            nn.Linear(d, d * 2),
            nn.SiLU(),
            nn.Linear(d * 2, d),
        )
        self.out_norm = RMSNorm(d)
        self.action_mean_head = nn.Linear(d, cfg.action_dim)
        self.action_log_std_head = nn.Linear(d, cfg.action_dim)
        nn.init.constant_(self.action_log_std_head.bias, -1.0)

        if cfg.canonical_contact_conditioning:
            self.canonical_contact: Optional[CanonicalContactHead] = CanonicalContactHead(
                d_model=d,
                slot_dim=self.slot_dim,
                chunk_size=cfg.chunk_size,
                action_dim=cfg.action_dim,
                num_heads=cfg.num_heads,
                contact_dim=cfg.canonical_contact_dim,
            )
        else:
            self.canonical_contact = None

    def enable_canonical_contact(self, slot_dim: Optional[int] = None) -> None:
        """Instantiate `CanonicalContactHead` on cold-reload when restoring a canonical-contact checkpoint."""
        if self.canonical_contact is not None:
            return
        if slot_dim is not None:
            self.slot_dim = int(slot_dim)
        self.cfg.canonical_contact_conditioning = True
        ref_p = self.action_mean_head.weight
        self.canonical_contact = CanonicalContactHead(
            d_model=self.cfg.d_model,
            slot_dim=self.slot_dim,
            chunk_size=self.cfg.chunk_size,
            action_dim=self.cfg.action_dim,
            num_heads=self.cfg.num_heads,
            contact_dim=self.cfg.canonical_contact_dim,
        ).to(device=ref_p.device, dtype=ref_p.dtype)

    def _build_memory(
        self,
        backbone_taps: Dict[int, torch.Tensor],
        detach_backbone: Optional[bool] = None,
    ) -> torch.Tensor:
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
            raise ValueError("QwenOFTHead requires at least one matching backbone tap.")
        return self.mem_norm(torch.cat(parts, dim=1))

    def forward(
        self,
        backbone_taps: Dict[int, torch.Tensor],
        proprio: Optional[torch.Tensor] = None,
        memory_mask: Optional[torch.Tensor] = None,
        detach_backbone: Optional[bool] = None,
        *,
        slot_pos_base: Optional[torch.Tensor] = None,
        slot_log_sigma: Optional[torch.Tensor] = None,
        slot_conf: Optional[torch.Tensor] = None,
        slot_tokens: Optional[torch.Tensor] = None,
        gripper_vel: Optional[torch.Tensor] = None,
    ) -> ActionDistributionOutput:
        memory = self._build_memory(backbone_taps, detach_backbone=detach_backbone)
        bsz = memory.shape[0]
        q = self.action_queries.to(memory.dtype).expand(bsz, -1, -1)
        if proprio is not None:
            q = q + self.proprio_proj(proprio.to(memory.dtype)).unsqueeze(1)

        c_out: Optional[Dict[str, torch.Tensor]] = None
        if (
            self.canonical_contact is not None
            and slot_pos_base is not None
            and slot_log_sigma is not None
            and slot_conf is not None
            and slot_tokens is not None
        ):
            c_out = self.canonical_contact(
                memory=memory,
                slot_pos_base=slot_pos_base,
                slot_log_sigma=slot_log_sigma,
                slot_conf=slot_conf,
                slot_tokens=slot_tokens,
                proprio=proprio,
                gripper_vel=gripper_vel,
                memory_mask=memory_mask,
            )
            q = q + c_out["canon_q_emb"].to(q.dtype).unsqueeze(1)

        kv = self.cross_attn.project_kv(memory)
        h = q + self.cross_attn(self.q_norm(q), kv, memory_mask=memory_mask)
        h = h + self.ffn(h)
        h = self.out_norm(h)
        a_vlm = self.action_mean_head(h)
        log_std = self.action_log_std_head(h).clamp(-4.0, 1.0)

        if c_out is not None and self.canonical_contact is not None:
            mean = self.canonical_contact.blend_actions(
                a_vlm=a_vlm,
                a_canon=c_out["a_canon"],
                canon_desc=c_out["canon_desc"],
                h_decoder=h,
            )
            return ActionDistributionOutput(
                mode="qwen_oft",
                actions_mean=mean,
                actions_log_std=log_std,
                p_target_base=c_out["p_target_base"],
                p_ref_base=c_out["p_ref_base"],
                r_target=c_out["r_target"],
                r_ref=c_out["r_ref"],
                actions_canon=c_out["a_canon"],
                actions_vlm=a_vlm,
                log_sigma_target=c_out["log_sigma_target"],
                log_sigma_ref=c_out["log_sigma_ref"],
            )

        return ActionDistributionOutput(mode="qwen_oft", actions_mean=a_vlm, actions_log_std=log_std)

    @staticmethod
    def compute_paired_view_consistency_loss(
        dist_a: ActionDistributionOutput,
        dist_b: ActionDistributionOutput,
        pair_action_weight: float = 0.35,
        pair_pos_weight: float = 0.50,
    ) -> torch.Tensor:
        """Paired-viewpoint invariance loss `lambda_pair * ||a(cam1) - a(cam2)||_1 + lambda_pos * ||p1 - p2||_1`."""
        assert dist_a.actions_mean is not None and dist_b.actions_mean is not None
        l_pair_act = F.l1_loss(dist_a.actions_mean.float(), dist_b.actions_mean.float())
        loss = float(pair_action_weight) * l_pair_act
        if dist_a.p_target_base is not None and dist_b.p_target_base is not None:
            l_pos = F.l1_loss(dist_a.p_target_base.float(), dist_b.p_target_base.float())
            if dist_a.p_ref_base is not None and dist_b.p_ref_base is not None:
                l_pos = l_pos + 0.5 * F.l1_loss(dist_a.p_ref_base.float(), dist_b.p_ref_base.float())
            loss = loss + float(pair_pos_weight) * l_pos
        return loss

    def compute_loss(
        self,
        actions_gt: torch.Tensor,
        backbone_taps: Dict[int, torch.Tensor],
        proprio: Optional[torch.Tensor] = None,
        memory_mask: Optional[torch.Tensor] = None,
        detach_backbone: Optional[bool] = None,
        *,
        slot_pos_base: Optional[torch.Tensor] = None,
        slot_log_sigma: Optional[torch.Tensor] = None,
        slot_conf: Optional[torch.Tensor] = None,
        slot_tokens: Optional[torch.Tensor] = None,
        gripper_vel: Optional[torch.Tensor] = None,
        p_target_gt: Optional[torch.Tensor] = None,
        p_ref_gt: Optional[torch.Tensor] = None,
        paired_dist_out: Optional[ActionDistributionOutput] = None,
    ) -> Tuple[torch.Tensor, ActionDistributionOutput]:
        dist_out = self.forward(
            backbone_taps=backbone_taps,
            proprio=proprio,
            memory_mask=memory_mask,
            detach_backbone=detach_backbone,
            slot_pos_base=slot_pos_base,
            slot_log_sigma=slot_log_sigma,
            slot_conf=slot_conf,
            slot_tokens=slot_tokens,
            gripper_vel=gripper_vel,
        )
        assert dist_out.actions_mean is not None and dist_out.actions_log_std is not None
        mean = dist_out.actions_mean.float()
        log_std = dist_out.actions_log_std.float()
        target = actions_gt.float()
        l_l1 = F.smooth_l1_loss(mean, target)
        # Heteroscedastic Gaussian NLL supervises `action_log_std_head` directly from action_loss
        inv_var = torch.exp(-2.0 * log_std)
        l_nll = 0.5 * ((target - mean).pow(2) * inv_var + 2.0 * log_std).mean()
        l_act = l_l1 + 0.1 * l_nll

        # Optional training-only offline 3D contact supervision & canonical action anchor (ZERO .detach()!)
        if dist_out.actions_canon is not None:
            l_act = l_act + 0.25 * F.smooth_l1_loss(dist_out.actions_canon.float(), target)
        if dist_out.p_target_base is not None and p_target_gt is not None:
            pt_gt = p_target_gt.float()
            l_contact = 2.0 * F.smooth_l1_loss(dist_out.p_target_base.float(), pt_gt, beta=0.05)
            if dist_out.log_sigma_target is not None:
                sq_t = (dist_out.p_target_base.float() - pt_gt).pow(2).mean(dim=-1)
                ls_t = dist_out.log_sigma_target.float()
                l_contact = l_contact + 0.05 * (0.5 * (sq_t * torch.exp(-2.0 * ls_t) + 2.0 * ls_t).mean())
            if dist_out.p_ref_base is not None and p_ref_gt is not None:
                pr_gt = p_ref_gt.float()
                l_contact = l_contact + 1.0 * F.smooth_l1_loss(dist_out.p_ref_base.float(), pr_gt, beta=0.05)
                if dist_out.log_sigma_ref is not None:
                    sq_r = (dist_out.p_ref_base.float() - pr_gt).pow(2).mean(dim=-1)
                    ls_r = dist_out.log_sigma_ref.float()
                    l_contact = l_contact + 0.05 * (0.5 * (sq_r * torch.exp(-2.0 * ls_r) + 2.0 * ls_r).mean())
            l_act = l_act + float(self.cfg.canonical_contact_aux_weight) * l_contact

        # Optional paired-view action & contact consistency loss (`||a(cam1) - a(cam2)||_1`)
        if paired_dist_out is not None:
            l_act = l_act + self.compute_paired_view_consistency_loss(
                dist_out,
                paired_dist_out,
                pair_action_weight=self.cfg.canonical_pair_consistency_weight,
                pair_pos_weight=self.cfg.canonical_contact_aux_weight,
            )

        return l_act, dist_out


class NavActionHead(nn.Module):
    """Native `navrun` discrete action/stop + auxiliary polar subgoal readout on instruction-conditioned taps."""

    def __init__(self, cfg: VLAActionHeadConfig, lm_hidden_size: int) -> None:
        super().__init__()
        self.cfg = cfg
        d = cfg.d_model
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
        self.action_cls_head = nn.Linear(d, cfg.nav_num_actions)
        self.polar_subgoal_head = nn.Linear(d, 3)  # [sin(theta), cos(theta), range_m]

    def forward(
        self,
        backbone_taps: Dict[int, torch.Tensor],
        memory_mask: Optional[torch.Tensor] = None,
        detach_backbone: Optional[bool] = None,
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
            raise ValueError("NavActionHead requires at least one matching backbone tap.")
        memory = self.mem_norm(torch.cat(parts, dim=1))
        bsz = memory.shape[0]
        q = self.nav_query.to(memory.dtype).expand(bsz, -1, -1)
        kv = self.cross_attn.project_kv(memory)
        h = q + self.cross_attn(self.q_norm(q), kv, memory_mask=memory_mask)
        h = self.out_norm(h + self.ffn(h)).squeeze(1)
        return ActionDistributionOutput(
            mode="nav_head",
            nav_logits=self.action_cls_head(h),
            nav_polar_subgoal=self.polar_subgoal_head(h),
        )

    def compute_loss(
        self,
        nav_action_gt: torch.Tensor,
        backbone_taps: Dict[int, torch.Tensor],
        polar_subgoal_gt: Optional[torch.Tensor] = None,
        memory_mask: Optional[torch.Tensor] = None,
        detach_backbone: Optional[bool] = None,
    ) -> Tuple[torch.Tensor, ActionDistributionOutput]:
        dist_out = self.forward(
            backbone_taps=backbone_taps,
            memory_mask=memory_mask,
            detach_backbone=detach_backbone,
        )
        assert dist_out.nav_logits is not None and dist_out.nav_polar_subgoal is not None
        loss = F.cross_entropy(dist_out.nav_logits.float(), nav_action_gt.long())
        if polar_subgoal_gt is not None:
            loss = loss + 0.5 * F.smooth_l1_loss(dist_out.nav_polar_subgoal.float(), polar_subgoal_gt.float())
        return loss, dist_out

