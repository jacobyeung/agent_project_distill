"""Production In-Checkpoint `QwenMicroGrounder` for Spatial-V2 v1.0 (L8 Grounding Boundary).

100% single-checkpoint differentiable:
  - Consumes ONLY tensors from the shared `Qwen3_5VisionModel` pass (`x17`, `x26norm`, merged
    tokens, `rgb_hr`) and `P0.5`-masked prompt-only `L0` / `L8` decoder states.
  - NEVER reads labels, gold answers, teacher files, or external detectors (`SAM 3`, `GroundingDINO`,
    `CLIP`, `BERT`).
  - Produces `[B, N, M, 4]` refined `cxcywh` boxes, `[B, N, M, 28, 28]` eroded masklet logits,
    `[B, N]` calibrated presence logits, and `[B, N, M]` proposal peak scores for direct lifting
    by `StructuredSE3ControlSlots` / `QMGToSE3SlotBridge`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.checkpoint import checkpoint

from .config import MicroGrounderConfig


def xyxy_to_cxcywh(boxes_xyxy: torch.Tensor) -> torch.Tensor:
    """Convert `[..., 4]` `(x1, y1, x2, y2)` in `[0, 1]` to `(cx, cy, w, h)`."""
    x1, y1, x2, y2 = boxes_xyxy.unbind(dim=-1)
    cx = 0.5 * (x1 + x2)
    cy = 0.5 * (y1 + y2)
    bw = (x2 - x1).clamp(min=1e-4)
    bh = (y2 - y1).clamp(min=1e-4)
    return torch.stack([cx, cy, bw, bh], dim=-1)


def cxcywh_to_xyxy(boxes_cxcywh: torch.Tensor) -> torch.Tensor:
    """Convert `[..., 4]` `(cx, cy, w, h)` to `(x1, y1, x2, y2)` clamped to `[0, 1]`."""
    cx, cy, bw, bh = boxes_cxcywh.unbind(dim=-1)
    x1 = (cx - 0.5 * bw).clamp(0.0, 1.0)
    y1 = (cy - 0.5 * bh).clamp(0.0, 1.0)
    x2 = (cx + 0.5 * bw).clamp(0.0, 1.0)
    y2 = (cy + 0.5 * bh).clamp(0.0, 1.0)
    return torch.stack([x1, y1, x2, y2], dim=-1)


def build_grounder_box_grid(
    boxes_cxcywh: torch.Tensor,
    mask_size: int = 28,
    expand: float = 1.0,
) -> torch.Tensor:
    """Exact differentiable affine grid `[N, mask_size, mask_size, 2]` in `[-1, 1]`."""
    device = boxes_cxcywh.device
    dtype = boxes_cxcywh.dtype
    cx = boxes_cxcywh[:, 0] * 2.0 - 1.0
    cy = boxes_cxcywh[:, 1] * 2.0 - 1.0
    bw = boxes_cxcywh[:, 2].clamp(min=1e-4) * float(expand)
    bh = boxes_cxcywh[:, 3].clamp(min=1e-4) * float(expand)

    lin = torch.linspace(-1.0, 1.0, mask_size, device=device, dtype=dtype)
    gy, gx = torch.meshgrid(lin, lin, indexing="ij")
    grid_x = cx[:, None, None] + bw[:, None, None] * gx[None, :, :]
    grid_y = cy[:, None, None] + bh[:, None, None] * gy[None, :, :]
    return torch.stack([grid_x, grid_y], dim=-1)


def apply_box_deltas(boxes_cxcywh: torch.Tensor, deltas: torch.Tensor) -> torch.Tensor:
    """Apply smooth bounded residual `(dcx, dcy, dlogw, dlogh)` to `[..., 4]` `cxcywh` boxes."""
    cx, cy, bw, bh = boxes_cxcywh.unbind(dim=-1)
    dcx, dcy, dw, dh = deltas.unbind(dim=-1)
    new_cx = (cx + 0.5 * torch.tanh(dcx) * bw).clamp(1e-3, 1.0 - 1e-3)
    new_cy = (cy + 0.5 * torch.tanh(dcy) * bh).clamp(1e-3, 1.0 - 1e-3)
    new_bw = (bw * torch.exp(0.7 * torch.tanh(dw))).clamp(2e-3, 1.0)
    new_bh = (bh * torch.exp(0.7 * torch.tanh(dh))).clamp(2e-3, 1.0)
    return torch.stack([new_cx, new_cy, new_bw, new_bh], dim=-1)


def box_iou_and_giou(pred_xyxy: torch.Tensor, gt_xyxy: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
    """Element-wise IoU and GIoU for `[..., 4]` normalized `(x1, y1, x2, y2)` boxes."""
    px1, py1, px2, py2 = pred_xyxy.unbind(dim=-1)
    gx1, gy1, gx2, gy2 = gt_xyxy.unbind(dim=-1)

    ix1 = torch.maximum(px1, gx1)
    iy1 = torch.maximum(py1, gy1)
    ix2 = torch.minimum(px2, gx2)
    iy2 = torch.minimum(py2, gy2)
    inter = (ix2 - ix1).clamp(min=0.0) * (iy2 - iy1).clamp(min=0.0)

    area_p = (px2 - px1).clamp(min=1e-6) * (py2 - py1).clamp(min=1e-6)
    area_g = (gx2 - gx1).clamp(min=1e-6) * (gy2 - gy1).clamp(min=1e-6)
    union = (area_p + area_g - inter).clamp(min=1e-6)
    iou = inter / union

    cx1 = torch.minimum(px1, gx1)
    cy1 = torch.minimum(py1, gy1)
    cx2 = torch.maximum(px2, gx2)
    cy2 = torch.maximum(py2, gy2)
    c_area = ((cx2 - cx1).clamp(min=1e-6) * (cy2 - cy1).clamp(min=1e-6)).clamp(min=1e-6)
    giou = iou - (c_area - union) / c_area
    return iou, giou


def make_2d_sincos_pos_embed(h: int, w: int, dim: int, device: torch.device, dtype: torch.dtype) -> torch.Tensor:
    """Returns `[1, h*w, dim]` 2D sinusoidal positional embedding."""
    if dim % 4 != 0:
        raise ValueError(f"2D sincos positional embedding requires dim % 4 == 0, got {dim}")
    quarter = dim // 4
    omega = torch.arange(quarter, device=device, dtype=torch.float32) / float(quarter)
    omega = 1.0 / (10000.0 ** omega)
    ys = torch.linspace(0.0, 1.0, h, device=device, dtype=torch.float32) * 2.0 * math.pi
    xs = torch.linspace(0.0, 1.0, w, device=device, dtype=torch.float32) * 2.0 * math.pi
    gy, gx = torch.meshgrid(ys, xs, indexing="ij")
    out_y = gy.reshape(-1, 1) * omega[None, :]
    out_x = gx.reshape(-1, 1) * omega[None, :]
    pe = torch.cat([out_y.sin(), out_y.cos(), out_x.sin(), out_x.cos()], dim=-1)
    return pe.unsqueeze(0).to(dtype=dtype)


class _ConvGNAct(nn.Module):
    def __init__(self, c_in: int, c_out: int, k: int = 3, stride: int = 1, groups: int = 1) -> None:
        super().__init__()
        gn_g = 8 if c_out % 8 == 0 else (4 if c_out % 4 == 0 else 1)
        self.conv = nn.Conv2d(c_in, c_out, k, stride=stride, padding=k // 2, groups=groups, bias=False)
        self.norm = nn.GroupNorm(gn_g, c_out)
        self.act = nn.SiLU(inplace=True)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.act(self.norm(self.conv(x)))


class _ResBlockFiLM(nn.Module):
    """3x3 Residual block with optional query FiLM modulation."""

    def __init__(self, ch: int, cond_dim: Optional[int] = None) -> None:
        super().__init__()
        gn_g = 8 if ch % 8 == 0 else (4 if ch % 4 == 0 else 1)
        self.conv1 = nn.Conv2d(ch, ch, 3, padding=1, bias=False)
        self.gn1 = nn.GroupNorm(gn_g, ch)
        self.conv2 = nn.Conv2d(ch, ch, 3, padding=1, bias=False)
        self.gn2 = nn.GroupNorm(gn_g, ch)
        self.film = nn.Linear(cond_dim, ch * 2) if cond_dim is not None else None
        if self.film is not None:
            nn.init.zeros_(self.film.weight)
            nn.init.zeros_(self.film.bias)

    def forward(self, x: torch.Tensor, cond: Optional[torch.Tensor] = None) -> torch.Tensor:
        h = F.silu(self.gn1(self.conv1(x)))
        if self.film is not None and cond is not None:
            gamma, beta = self.film(cond).chunk(2, dim=-1)
            h = h * (1.0 + gamma[:, :, None, None]) + beta[:, :, None, None]
        h = self.gn2(self.conv2(h))
        return F.silu(x + h)


class HighResRGBStem(nn.Module):
    """Shallow stride-2 (P2) & stride-4 (P3) RGB stem for `<1%` micro-object boundaries."""

    def __init__(self, p2_dim: int = 32, p3_dim: int = 64) -> None:
        super().__init__()
        self.s1 = nn.Sequential(
            _ConvGNAct(3, p2_dim, k=3, stride=2),
            _ConvGNAct(p2_dim, p2_dim, k=3, stride=1),
        )
        self.s2 = nn.Sequential(
            _ConvGNAct(p2_dim, p3_dim, k=3, stride=2),
            _ResBlockFiLM(p3_dim, cond_dim=None),
        )

    def forward(self, rgb_hr: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
        p2 = self.s1(rgb_hr)
        p3 = self.s2(p2)
        return p2, p3


class BidirectionalVLBlock(nn.Module):
    """Lightweight 2-way Vision-Language Cross-Attention + FiLM + 3x3 DWConv Spatial FFN.

    Strictly respects `P0.5` `text_mask` (zero answer/padding leakage; all-False rows stay NaN-free).
    """

    def __init__(self, d_model: int = 256, num_heads: int = 8, dropout: float = 0.15) -> None:
        super().__init__()
        self.d_model = d_model
        self.norm_t1 = nn.LayerNorm(d_model)
        self.norm_v1 = nn.LayerNorm(d_model)
        self.t2v_attn = nn.MultiheadAttention(d_model, num_heads, dropout=dropout, batch_first=True)
        self.norm_t2 = nn.LayerNorm(d_model)
        self.t_ffn = nn.Sequential(
            nn.Linear(d_model, d_model * 2),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(d_model * 2, d_model),
        )

        self.norm_v2 = nn.LayerNorm(d_model)
        self.norm_t3 = nn.LayerNorm(d_model)
        self.v2t_attn = nn.MultiheadAttention(d_model, num_heads, dropout=dropout, batch_first=True)
        self.v_film = nn.Linear(d_model, d_model * 2)
        nn.init.zeros_(self.v_film.weight)
        nn.init.zeros_(self.v_film.bias)

        self.norm_v3 = nn.LayerNorm(d_model)
        self.v_pw1 = nn.Conv2d(d_model, d_model * 2, kernel_size=1)
        self.v_dw = nn.Conv2d(d_model * 2, d_model * 2, kernel_size=3, padding=1, groups=d_model * 2)
        self.v_pw2 = nn.Conv2d(d_model * 2, d_model, kernel_size=1)
        self.drop = nn.Dropout(dropout)

    def forward(
        self,
        v_seq: torch.Tensor,
        t_seq: torch.Tensor,
        text_mask: torch.Tensor,
        h: int,
        w: int,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        bsz = v_seq.shape[0]
        tm_bool = text_mask.bool()
        # Guard against all-False row in key_padding_mask so MHA never produces NaN
        has_tok = tm_bool.any(dim=-1, keepdim=True)
        safe_tm = tm_bool.clone()
        if not bool(has_tok.all().item()):
            safe_tm[:, 0:1] = safe_tm[:, 0:1] | (~has_tok)
        kpm = ~safe_tm

        t_ca, _ = self.t2v_attn(self.norm_t1(t_seq), self.norm_v1(v_seq), self.norm_v1(v_seq), need_weights=False)
        t_seq = t_seq + self.drop(t_ca)
        t_seq = t_seq + self.drop(self.t_ffn(self.norm_t2(t_seq)))
        t_seq = t_seq * tm_bool.unsqueeze(-1).to(t_seq.dtype)

        v_ca, _ = self.v2t_attn(
            self.norm_v2(v_seq),
            self.norm_t3(t_seq),
            self.norm_t3(t_seq),
            key_padding_mask=kpm,
            need_weights=False,
        )
        v_ca = v_ca * has_tok.unsqueeze(-1).to(v_ca.dtype)
        t_w = tm_bool.to(t_seq.dtype).unsqueeze(-1)
        q_pool = (t_seq * t_w).sum(dim=1) / t_w.sum(dim=1).clamp(min=1.0)
        gamma, beta = self.v_film(q_pool).chunk(2, dim=-1)
        v_seq = v_seq + self.drop(v_ca) * (1.0 + gamma.unsqueeze(1)) + beta.unsqueeze(1)

        v_2d = self.norm_v3(v_seq).transpose(1, 2).reshape(bsz, self.d_model, h, w)
        v_ff = self.v_pw2(F.gelu(self.v_dw(self.v_pw1(v_2d))))
        v_seq = v_seq + self.drop(v_ff.flatten(2).transpose(1, 2))
        return v_seq, t_seq


@dataclass
class QwenMicroGrounderOutput:
    """Multi-view `[B, N, ...]` outputs from `QwenMicroGrounder` at the L8 boundary."""

    topk_boxes_cxcywh: torch.Tensor     # [B, N, M, 4] fp32 normalized cxcywh
    topk_boxes_xyxy: torch.Tensor       # [B, N, M, 4] fp32 normalized xyxy
    stage1_boxes_xyxy: torch.Tensor     # [B, N, M, 4] fp32
    topk_mask_logits_28: torch.Tensor   # [B, N, M, 28, 28]
    presence_logit: torch.Tensor        # [B, N] fp32
    presence_prob: torch.Tensor         # [B, N] fp32
    topk_peak_logits: torch.Tensor      # [B, N, M] fp32
    topk_peak_scores: torch.Tensor      # [B, N, M] fp32
    hm_logits: torch.Tensor             # [B, N, 1, Hf, Wf]
    ltrb_map: torch.Tensor              # [B, N, 4, Hf, Wf]
    coarse_mask_logits: torch.Tensor    # [B, N, 1, Hf, Wf]
    sim_map: torch.Tensor               # [B, N, 1, Hv, Wv]
    q_grounded: torch.Tensor            # [B, N, d_model]
    gt_mask_logits_28: Optional[torch.Tensor] = None
    roi_refined_jit_xyxy: Optional[torch.Tensor] = None


class QwenMicroGrounder(nn.Module):
    """Native in-checkpoint dense micro-object grounder & calibrated empty-frame veto head."""

    def __init__(
        self,
        cfg: MicroGrounderConfig,
        vis_dim: int = 1152,
        merged_dim: int = 4096,
        text_dim: int = 4096,
    ) -> None:
        super().__init__()
        self.cfg = cfg
        self.vis_dim = int(vis_dim)
        self.merged_dim = int(merged_dim)
        self.text_dim = int(text_dim)
        d = int(cfg.d_model)
        df = int(cfg.d_fpn)

        self.use_rgb = bool(cfg.use_rgb_stem)
        self.use_mid = bool(cfg.use_mid_tap)
        self.use_merged = bool(cfg.use_postmerge_branch)

        self.vis_pre_proj = nn.Sequential(nn.LayerNorm(self.vis_dim), nn.Linear(self.vis_dim, d))
        if self.use_mid:
            self.vis_mid_proj = nn.Sequential(nn.LayerNorm(self.vis_dim), nn.Linear(self.vis_dim, d))
        else:
            self.vis_mid_proj = None
        if self.use_merged:
            self.vis_merged_proj = nn.Sequential(
                nn.LayerNorm(self.merged_dim),
                nn.Dropout(cfg.dropout),
                nn.Linear(self.merged_dim, d),
            )
        else:
            self.vis_merged_proj = None
        self.vis_in_norm = nn.LayerNorm(d)

        # Native Qwen3.5 L0 + L8 prompt-only text projections
        self.text_drop = nn.Dropout(min(0.4, cfg.dropout + 0.1))
        self.text_proj = nn.Linear(self.text_dim, d)
        self.text_proj_aux = nn.Linear(self.text_dim, d) if cfg.use_dual_text else None
        self.text_in_norm = nn.LayerNorm(d)

        self.sim_logit_scale = nn.Parameter(torch.tensor([math.log(10.0)]))
        self.v_sim_proj = nn.Linear(d, d)
        self.t_sim_proj = nn.Linear(d, d)

        self.vl_layers = nn.ModuleList(
            [BidirectionalVLBlock(d, cfg.num_heads, dropout=cfg.dropout) for _ in range(cfg.num_vl_layers)]
        )

        self.rgb_stem = HighResRGBStem(p2_dim=32, p3_dim=64) if self.use_rgb else None

        fpn_in_ch = d + 1 + (64 if self.use_rgb else 0)
        self.fpn_fuse = _ConvGNAct(fpn_in_ch, df, k=3, stride=1)
        self.fpn_res1 = _ResBlockFiLM(df, cond_dim=d)
        self.fpn_res2 = _ResBlockFiLM(df, cond_dim=d)

        # 1. CenterNet focal heatmap head
        self.hm_head = nn.Sequential(_ConvGNAct(df, df, k=3), nn.Conv2d(df, 1, kernel_size=1))
        nn.init.constant_(self.hm_head[-1].bias, -4.6)

        # 2. FCOS dense box regression head
        self.box_head = nn.Sequential(_ConvGNAct(df, df, k=3), nn.Conv2d(df, 4, kernel_size=1))
        nn.init.zeros_(self.box_head[-1].bias)

        # 3. Full-frame coarse eroded mask head
        self.coarse_mask_head = nn.Sequential(
            _ConvGNAct(df, max(df // 2, 16), k=3),
            nn.Conv2d(max(df // 2, 16), 1, kernel_size=1),
        )
        nn.init.constant_(self.coarse_mask_head[-1].bias, -3.0)

        # 4. Calibrated global presence head
        pres_in_dim = d + df + df + 7
        self.presence_head = nn.Sequential(
            nn.LayerNorm(pres_in_dim),
            nn.Dropout(min(0.4, cfg.dropout + 0.1)),
            nn.Linear(pres_in_dim, d),
            nn.GELU(),
            nn.Dropout(min(0.4, cfg.dropout + 0.1)),
            nn.Linear(d, 1),
        )

        # 5. Stage-2 differentiable RoI box refiner
        if cfg.use_roi_refine:
            roi_in_ch = df + (32 if self.use_rgb else 0) + 3
            self.roi_conv = nn.Sequential(
                _ConvGNAct(roi_in_ch, 64, k=3, stride=2),
                _ConvGNAct(64, 96, k=3, stride=2),
            )
            self.roi_mlp = nn.Sequential(
                nn.Linear(96 * 4 * 4 + d, 128),
                nn.GELU(),
                nn.Linear(128, 4),
            )
            nn.init.normal_(self.roi_mlp[-1].weight, mean=0.0, std=1e-3)
            nn.init.zeros_(self.roi_mlp[-1].bias)
        else:
            self.roi_conv = None
            self.roi_mlp = None

        # 6. 28x28 eroded masklet decoder
        mask_in_ch = df + (32 if self.use_rgb else 0) + 3
        self.mask_in = _ConvGNAct(mask_in_ch, 64, k=3)
        self.mask_res1 = _ResBlockFiLM(64, cond_dim=d)
        self.mask_res2 = _ResBlockFiLM(64, cond_dim=d)
        self.mask_out = nn.Conv2d(64, 1, kernel_size=1)
        nn.init.constant_(self.mask_out.bias, -1.0)

    @staticmethod
    def _masked_text_pool(t_seq: torch.Tensor, text_mask: torch.Tensor) -> torch.Tensor:
        w = text_mask.to(t_seq.dtype).unsqueeze(-1)
        return (t_seq * w).sum(dim=1) / w.sum(dim=1).clamp(min=1.0)

    def _encode_text_stream(self, text_tokens: torch.Tensor, text_mask: torch.Tensor, proj: nn.Linear) -> torch.Tensor:
        t_n = F.normalize(text_tokens.float(), dim=-1) * math.sqrt(float(text_tokens.shape[-1]) / 64.0)
        if self.training and self.cfg.text_noise_std > 0.0:
            t_n = t_n + torch.randn_like(t_n) * self.cfg.text_noise_std
        t_n = self.text_drop(t_n.to(proj.weight.dtype))
        return proj(t_n) * text_mask.unsqueeze(-1).to(proj.weight.dtype)

    def _extract_differentiable_topk_proposals(
        self,
        hm_logits: torch.Tensor,
        ltrb_map: torch.Tensor,
        top_k: int,
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        hm_f = hm_logits.float()
        ltrb_f = ltrb_map.float()
        bsz, _, hf, wf = hm_f.shape
        device = hm_f.device

        hm_max = F.max_pool2d(hm_f, kernel_size=3, stride=1, padding=1)
        is_peak = hm_f == hm_max
        nms_score = torch.where(is_peak, hm_f, hm_f - 1e4)
        k_eff = min(int(top_k), hf * wf)
        _, topk_idx = torch.topk(nms_score.flatten(1), k=k_eff, dim=1)

        ys = (torch.arange(hf, device=device, dtype=torch.float32) + 0.5) / float(hf)
        xs = (torch.arange(wf, device=device, dtype=torch.float32) + 0.5) / float(wf)
        gy, gx = torch.meshgrid(ys, xs, indexing="ij")
        coords = torch.stack([gx, gy], dim=0).unsqueeze(0).expand(bsz, -1, -1, -1)

        hm_pad = F.pad(hm_f, (1, 1, 1, 1), mode="constant", value=-1e4)
        hm_u = F.unfold(hm_pad, kernel_size=3, padding=0)
        c_u = F.unfold(F.pad(coords, (1, 1, 1, 1), mode="replicate"), kernel_size=3, padding=0)
        b_u = F.unfold(F.pad(ltrb_f, (1, 1, 1, 1), mode="replicate"), kernel_size=3, padding=0)

        local_hm = torch.gather(hm_u, 2, topk_idx.unsqueeze(1).expand(-1, 9, -1)).transpose(1, 2)
        local_c = torch.gather(c_u, 2, topk_idx.unsqueeze(1).expand(-1, 18, -1)).transpose(1, 2).view(bsz, k_eff, 2, 9)
        local_b = torch.gather(b_u, 2, topk_idx.unsqueeze(1).expand(-1, 36, -1)).transpose(1, 2).view(bsz, k_eff, 4, 9)

        w_local = F.softmax(local_hm / max(float(self.cfg.soft_argmax_temp), 1e-3), dim=-1)
        cxcy = (local_c * w_local.unsqueeze(2)).sum(dim=-1)
        ltrb = (local_b * w_local.unsqueeze(2)).sum(dim=-1)

        x1 = (cxcy[..., 0] - ltrb[..., 0]).clamp(0.0, 1.0)
        y1 = (cxcy[..., 1] - ltrb[..., 1]).clamp(0.0, 1.0)
        x2 = (cxcy[..., 0] + ltrb[..., 2]).clamp(0.0, 1.0)
        y2 = (cxcy[..., 1] + ltrb[..., 3]).clamp(0.0, 1.0)
        x2 = torch.maximum(x2, (x1 + 1e-3).clamp(max=1.0))
        y2 = torch.maximum(y2, (y1 + 1e-3).clamp(max=1.0))
        boxes_xyxy = torch.stack([x1, y1, x2, y2], dim=-1)

        peak_logits = (local_hm * w_local).sum(dim=-1)
        peak_scores = torch.sigmoid(peak_logits)
        return boxes_xyxy, peak_logits, peak_scores

    def refine_boxes_roi(
        self,
        f_det: torch.Tensor,
        p2_rgb: Optional[torch.Tensor],
        coarse_mask_logits: torch.Tensor,
        q_grounded: torch.Tensor,
        boxes_cxcywh: torch.Tensor,
    ) -> torch.Tensor:
        assert self.roi_conv is not None and self.roi_mlp is not None
        bsz, k, _ = boxes_cxcywh.shape
        r_sz = 14
        device = f_det.device
        feat_dtype = f_det.dtype

        flat_boxes = boxes_cxcywh.float().reshape(bsz * k, 4)
        grids = build_grounder_box_grid(flat_boxes, mask_size=r_sz, expand=1.5).to(feat_dtype)

        f_rep = f_det.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(bsz * k, f_det.shape[1], f_det.shape[2], f_det.shape[3])
        c_prob = torch.sigmoid(coarse_mask_logits)
        c_rep = c_prob.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(bsz * k, 1, c_prob.shape[2], c_prob.shape[3])

        f_crop = F.grid_sample(f_rep, grids, mode="bilinear", padding_mode="zeros", align_corners=False)
        c_crop = F.grid_sample(c_rep, grids, mode="bilinear", padding_mode="zeros", align_corners=False)
        feats = [f_crop]
        if p2_rgb is not None:
            p2_rep = p2_rgb.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(bsz * k, p2_rgb.shape[1], p2_rgb.shape[2], p2_rgb.shape[3])
            p2_crop = F.grid_sample(p2_rep, grids, mode="bilinear", padding_mode="zeros", align_corners=False)
            feats.append(p2_crop)

        lin = torch.linspace(-1.0, 1.0, r_sz, device=device, dtype=feat_dtype)
        ry, rx = torch.meshgrid(lin, lin, indexing="ij")
        rel_xy = torch.stack([rx, ry], dim=0).unsqueeze(0).expand(bsz * k, -1, -1, -1)
        feats.extend([c_crop, rel_xy])

        h = self.roi_conv(torch.cat(feats, dim=1))
        q_rep = q_grounded.unsqueeze(1).expand(-1, k, -1).reshape(bsz * k, -1)
        deltas = self.roi_mlp(torch.cat([h.flatten(1), q_rep], dim=-1)).float().view(bsz, k, 4)
        return apply_box_deltas(boxes_cxcywh.float(), deltas)

    def decode_masklets_28(
        self,
        f_det: torch.Tensor,
        p2_rgb: Optional[torch.Tensor],
        coarse_mask_logits: torch.Tensor,
        q_grounded: torch.Tensor,
        boxes_cxcywh: torch.Tensor,
    ) -> torch.Tensor:
        bsz, k, _ = boxes_cxcywh.shape
        m = int(self.cfg.mask_size)
        device = f_det.device
        feat_dtype = f_det.dtype

        flat_boxes = boxes_cxcywh.float().reshape(bsz * k, 4)
        grids = build_grounder_box_grid(flat_boxes, mask_size=m, expand=1.0).to(feat_dtype)

        f_rep = f_det.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(bsz * k, f_det.shape[1], f_det.shape[2], f_det.shape[3])
        c_prob = torch.sigmoid(coarse_mask_logits)
        c_rep = c_prob.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(bsz * k, 1, c_prob.shape[2], c_prob.shape[3])

        f_crop = F.grid_sample(f_rep, grids, mode="bilinear", padding_mode="zeros", align_corners=False)
        c_crop = F.grid_sample(c_rep, grids, mode="bilinear", padding_mode="zeros", align_corners=False)

        feats = [f_crop]
        if p2_rgb is not None:
            p2_rep = p2_rgb.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(bsz * k, p2_rgb.shape[1], p2_rgb.shape[2], p2_rgb.shape[3])
            p2_crop = F.grid_sample(p2_rep, grids, mode="bilinear", padding_mode="zeros", align_corners=False)
            feats.append(p2_crop)

        lin = torch.linspace(-1.0, 1.0, m, device=device, dtype=feat_dtype)
        ry, rx = torch.meshgrid(lin, lin, indexing="ij")
        rel_xy = torch.stack([rx, ry], dim=0).unsqueeze(0).expand(bsz * k, -1, -1, -1)
        feats.extend([c_crop, rel_xy])

        q_rep = q_grounded.unsqueeze(1).expand(-1, k, -1).reshape(bsz * k, -1)
        h = self.mask_in(torch.cat(feats, dim=1))
        h = self.mask_res1(h, cond=q_rep)
        h = self.mask_res2(h, cond=q_rep)
        return self.mask_out(h).view(bsz, k, m, m)

    def _forward_flat(
        self,
        vis_pre: torch.Tensor,          # [M_flat, Hv, Wv, vis_dim]
        text_tokens: torch.Tensor,      # [M_flat, P, text_dim]
        text_mask: torch.Tensor,        # [M_flat, P] bool
        vis_mid: Optional[torch.Tensor],
        vis_merged: Optional[torch.Tensor],
        rgb_hr: Optional[torch.Tensor],
        text_tokens_aux: Optional[torch.Tensor],
        gt_boxes_cxcywh: Optional[torch.Tensor],
    ) -> Dict[str, torch.Tensor]:
        w_dtype = self.vis_pre_proj[1].weight.dtype  # type: ignore[union-attr]
        bsz, hv, wv, _ = vis_pre.shape

        v_2d = self.vis_pre_proj(vis_pre.to(w_dtype))
        if self.use_mid and self.vis_mid_proj is not None and vis_mid is not None:
            v_2d = v_2d + self.vis_mid_proj(vis_mid.to(w_dtype))
        if self.use_merged and self.vis_merged_proj is not None and vis_merged is not None:
            vm = self.vis_merged_proj(vis_merged.to(w_dtype)).permute(0, 3, 1, 2)
            if vm.shape[2] != hv or vm.shape[3] != wv:
                vm = F.interpolate(vm, size=(hv, wv), mode="bilinear", align_corners=False)
            v_2d = v_2d + vm.permute(0, 2, 3, 1)

        v_seq = self.vis_in_norm(v_2d.reshape(bsz, hv * wv, self.cfg.d_model))
        v_seq = v_seq + make_2d_sincos_pos_embed(hv, wv, self.cfg.d_model, v_seq.device, v_seq.dtype)

        t_seq = self._encode_text_stream(text_tokens, text_mask, self.text_proj)
        if self.text_proj_aux is not None and text_tokens_aux is not None:
            t_seq = t_seq + self._encode_text_stream(text_tokens_aux, text_mask, self.text_proj_aux)
        t_seq = self.text_in_norm(t_seq) * text_mask.unsqueeze(-1).to(v_seq.dtype)

        q_init = self._masked_text_pool(t_seq, text_mask)
        v_n = F.normalize(self.v_sim_proj(v_seq).float(), dim=-1)
        t_n = F.normalize(self.t_sim_proj(q_init).float(), dim=-1)
        logit_scale = self.sim_logit_scale.float().exp().clamp(max=50.0)
        sim_map = (torch.einsum("bnd,bd->bn", v_n, t_n) * logit_scale).view(bsz, 1, hv, wv).to(v_seq.dtype)

        for layer in self.vl_layers:
            v_seq, t_seq = layer(v_seq, t_seq, text_mask, hv, wv)

        q_grounded = self._masked_text_pool(t_seq, text_mask)
        v_fused = v_seq.transpose(1, 2).reshape(bsz, self.cfg.d_model, hv, wv)

        p2_rgb: Optional[torch.Tensor] = None
        if self.use_rgb and self.rgb_stem is not None and rgb_hr is not None:
            p2_rgb, p3_rgb = self.rgb_stem(rgb_hr.to(w_dtype))
            hf, wf = p3_rgb.shape[2], p3_rgb.shape[3]
            v_up = F.interpolate(v_fused, size=(hf, wf), mode="bilinear", align_corners=False)
            sim_up = F.interpolate(sim_map, size=(hf, wf), mode="bilinear", align_corners=False)
            f_in = torch.cat([v_up, sim_up, p3_rgb], dim=1)
        else:
            hf, wf = hv * 2, wv * 2
            v_up = F.interpolate(v_fused, size=(hf, wf), mode="bilinear", align_corners=False)
            sim_up = F.interpolate(sim_map, size=(hf, wf), mode="bilinear", align_corners=False)
            f_in = torch.cat([v_up, sim_up], dim=1)

        f_det = self.fpn_fuse(f_in)
        f_det = self.fpn_res1(f_det, cond=q_grounded)
        f_det = self.fpn_res2(f_det, cond=q_grounded)

        hm_logits = self.hm_head(f_det)
        ltrb_map = F.softplus(self.box_head(f_det) - 2.0).clamp(max=1.5)
        coarse_mask_logits = self.coarse_mask_head(f_det)

        hm_flat = hm_logits.flatten(1)
        cm_flat = coarse_mask_logits.flatten(1)
        sim_flat = sim_map.flatten(1)

        hm_max = hm_flat.max(dim=1).values
        hm_top5 = torch.topk(hm_flat, k=min(5, hm_flat.shape[1]), dim=1).values.mean(dim=1)
        hm_lse = torch.logsumexp(hm_flat.float(), dim=1).to(hm_flat.dtype) - math.log(float(hm_flat.shape[1]))
        cm_max = cm_flat.max(dim=1).values
        cm_mean = torch.sigmoid(cm_flat).mean(dim=1)
        sim_max = sim_flat.max(dim=1).values
        sim_top5 = torch.topk(sim_flat, k=min(5, sim_flat.shape[1]), dim=1).values.mean(dim=1)
        peak_stats = torch.stack([hm_max, hm_top5, hm_lse, cm_max, cm_mean, sim_max, sim_top5], dim=-1)

        hm_attn = F.softmax(hm_flat.float(), dim=-1).to(f_det.dtype)
        f_flat = f_det.flatten(2)
        v_peak = torch.einsum("bdn,bn->bd", f_flat, hm_attn)
        v_max = f_flat.max(dim=-1).values
        presence_logit = self.presence_head(
            torch.cat([q_grounded, v_peak, v_max, peak_stats.to(q_grounded.dtype)], dim=-1)
        ).squeeze(-1).float()

        s1_boxes_xyxy, topk_peak_logits, topk_peak_scores = self._extract_differentiable_topk_proposals(
            hm_logits, ltrb_map, top_k=self.cfg.top_k
        )
        s1_boxes_cxcywh = xyxy_to_cxcywh(s1_boxes_xyxy)

        if self.cfg.use_roi_refine and self.roi_conv is not None:
            topk_boxes_cxcywh = self.refine_boxes_roi(
                f_det, p2_rgb, coarse_mask_logits, q_grounded, s1_boxes_cxcywh
            )
            topk_boxes_xyxy = cxcywh_to_xyxy(topk_boxes_cxcywh)
        else:
            topk_boxes_cxcywh = s1_boxes_cxcywh
            topk_boxes_xyxy = s1_boxes_xyxy

        topk_mask_logits_28 = self.decode_masklets_28(
            f_det, p2_rgb, coarse_mask_logits, q_grounded, topk_boxes_cxcywh
        )

        out: Dict[str, torch.Tensor] = {
            "hm_logits": hm_logits,
            "ltrb_map": ltrb_map,
            "coarse_mask_logits": coarse_mask_logits,
            "presence_logit": presence_logit,
            "stage1_boxes_xyxy": s1_boxes_xyxy,
            "topk_boxes_xyxy": topk_boxes_xyxy,
            "topk_boxes_cxcywh": topk_boxes_cxcywh,
            "topk_peak_logits": topk_peak_logits,
            "topk_peak_scores": topk_peak_scores,
            "topk_mask_logits_28": topk_mask_logits_28,
            "sim_map": sim_map,
            "q_grounded": q_grounded,
        }

        if gt_boxes_cxcywh is not None:
            # Auxiliary supervision branch ONLY — never feeds slots or actions!
            out["gt_mask_logits_28"] = self.decode_masklets_28(
                f_det, p2_rgb, coarse_mask_logits, q_grounded, gt_boxes_cxcywh
            )
            if self.cfg.use_roi_refine and self.roi_conv is not None:
                noise = torch.empty_like(gt_boxes_cxcywh.float()).uniform_(-0.25, 0.25)
                jit_boxes = apply_box_deltas(gt_boxes_cxcywh.float(), noise)
                ref_jit = self.refine_boxes_roi(f_det, p2_rgb, coarse_mask_logits, q_grounded, jit_boxes)
                out["roi_refined_jit_xyxy"] = cxcywh_to_xyxy(ref_jit)
        return out

    def forward(
        self,
        vis_pre: torch.Tensor,                          # [B, N, Hv, Wv, vis_dim]
        text_tokens: torch.Tensor,                      # [B, P, text_dim] OR [B, N, P, text_dim] (strictly P0.5 prompt-only!)
        text_mask: torch.Tensor,                        # [B, P] OR [B, N, P] bool
        *,
        vis_mid: Optional[torch.Tensor] = None,         # [B, N, Hv, Wv, vis_dim]
        vis_merged: Optional[torch.Tensor] = None,      # [B, N, Hm, Wm, merged_dim]
        rgb_hr: Optional[torch.Tensor] = None,          # [B, N, 3, H_rgb, W_rgb]
        text_tokens_aux: Optional[torch.Tensor] = None, # [B, P, text_dim] OR [B, N, P, text_dim] (strictly P0.5 prompt-only L8!)
        view_mask: Optional[torch.Tensor] = None,       # [B, N] bool
        gt_boxes_cxcywh: Optional[torch.Tensor] = None, # Optional aux training branch ONLY
        use_checkpoint: bool = False,
    ) -> QwenMicroGrounderOutput:
        bsz, n_views, hv, wv, d_v = vis_pre.shape
        bn = bsz * n_views

        vp_f = vis_pre.reshape(bn, hv, wv, d_v)
        vmid_f = vis_mid.reshape(bn, hv, wv, d_v) if vis_mid is not None else None
        vmer_f = (
            vis_merged.reshape(bn, vis_merged.shape[2], vis_merged.shape[3], vis_merged.shape[4])
            if vis_merged is not None
            else None
        )
        rgb_f = rgb_hr.reshape(bn, rgb_hr.shape[2], rgb_hr.shape[3], rgb_hr.shape[4]) if rgb_hr is not None else None
        if text_tokens.ndim == 4:
            p_len = text_tokens.shape[2]
            txt_f = text_tokens.reshape(bn, p_len, self.text_dim)
            taux_f = text_tokens_aux.reshape(bn, p_len, self.text_dim) if text_tokens_aux is not None else None
            tmask_f = text_mask.bool().reshape(bn, p_len)
        else:
            p_len = text_tokens.shape[1]
            txt_f = text_tokens.unsqueeze(1).expand(bsz, n_views, p_len, self.text_dim).reshape(bn, p_len, self.text_dim)
            taux_f = (
                text_tokens_aux.unsqueeze(1).expand(bsz, n_views, p_len, self.text_dim).reshape(bn, p_len, self.text_dim)
                if text_tokens_aux is not None
                else None
            )
            tmask_f = text_mask.bool().unsqueeze(1).expand(bsz, n_views, p_len).reshape(bn, p_len)
        gtb_f = (
            gt_boxes_cxcywh.reshape(bn, gt_boxes_cxcywh.shape[2], 4)
            if gt_boxes_cxcywh is not None
            else None
        )

        # Optional fixed-group gradient checkpointing over views for bounded N=16 H100 memory
        chunk_sz = max(1, int(self.cfg.view_chunk_size))
        if use_checkpoint and self.training and bn > chunk_sz:
            parts: Dict[str, list[torch.Tensor]] = {}
            for s in range(0, bn, chunk_sz):
                e = min(bn, s + chunk_sz)

                def _chunk_fn(
                    _vp, _txt, _tm, _vmid, _vmer, _rgb, _taux, _gtb
                ):
                    d_out = self._forward_flat(_vp, _txt, _tm, _vmid, _vmer, _rgb, _taux, _gtb)
                    keys = tuple(sorted(d_out.keys()))
                    return keys, tuple(d_out[k] for k in keys)

                out_keys = (
                    "coarse_mask_logits",
                    "hm_logits",
                    "ltrb_map",
                    "presence_logit",
                    "q_grounded",
                    "sim_map",
                    "stage1_boxes_xyxy",
                    "topk_boxes_cxcywh",
                    "topk_boxes_xyxy",
                    "topk_mask_logits_28",
                    "topk_peak_logits",
                    "topk_peak_scores",
                )
                if gtb_f is not None:
                    out_keys = out_keys + (("gt_mask_logits_28", "roi_refined_jit_xyxy") if self.cfg.use_roi_refine else ("gt_mask_logits_28",))

                def _ckpt_call(_vp, _txt, _tm, _s=s, _e=e):
                    d_out = self._forward_flat(
                        _vp,
                        _txt,
                        _tm,
                        vmid_f[_s:_e] if vmid_f is not None else None,
                        vmer_f[_s:_e] if vmer_f is not None else None,
                        rgb_f[_s:_e] if rgb_f is not None else None,
                        taux_f[_s:_e] if taux_f is not None else None,
                        gtb_f[_s:_e] if gtb_f is not None else None,
                    )
                    return tuple(d_out[k] for k in out_keys)

                vals = checkpoint(_ckpt_call, vp_f[s:e], txt_f[s:e], tmask_f[s:e], use_reentrant=False)
                for k, v in zip(out_keys, vals):
                    parts.setdefault(k, []).append(v)
            raw = {k: torch.cat(vs, dim=0) for k, vs in parts.items()}
        else:
            raw = self._forward_flat(vp_f, txt_f, tmask_f, vmid_f, vmer_f, rgb_f, taux_f, gtb_f)

        def _unflat(t: torch.Tensor) -> torch.Tensor:
            return t.reshape(bsz, n_views, *t.shape[1:])

        pres_logit = _unflat(raw["presence_logit"]).float()
        pres_prob = torch.sigmoid(pres_logit)
        topk_boxes_cxcywh = _unflat(raw["topk_boxes_cxcywh"]).float()
        topk_boxes_xyxy = _unflat(raw["topk_boxes_xyxy"]).float()
        stage1_boxes_xyxy = _unflat(raw["stage1_boxes_xyxy"]).float()
        topk_mask_logits_28 = _unflat(raw["topk_mask_logits_28"])
        topk_peak_logits = _unflat(raw["topk_peak_logits"]).float()
        topk_peak_scores = _unflat(raw["topk_peak_scores"]).float()
        q_grounded = _unflat(raw["q_grounded"])

        if view_mask is not None:
            vm_b = view_mask.to(device=pres_logit.device).bool()
            if not bool(vm_b.all().item()):
                pres_logit = torch.where(vm_b, pres_logit, torch.full_like(pres_logit, -20.0))
                pres_prob = torch.where(vm_b, pres_prob, torch.zeros_like(pres_prob))
                topk_peak_scores = torch.where(vm_b.unsqueeze(-1), topk_peak_scores, torch.zeros_like(topk_peak_scores))
                q_grounded = q_grounded * vm_b.unsqueeze(-1).to(q_grounded.dtype)

        return QwenMicroGrounderOutput(
            topk_boxes_cxcywh=topk_boxes_cxcywh,
            topk_boxes_xyxy=topk_boxes_xyxy,
            stage1_boxes_xyxy=stage1_boxes_xyxy,
            topk_mask_logits_28=topk_mask_logits_28,
            presence_logit=pres_logit,
            presence_prob=pres_prob,
            topk_peak_logits=topk_peak_logits,
            topk_peak_scores=topk_peak_scores,
            hm_logits=_unflat(raw["hm_logits"]),
            ltrb_map=_unflat(raw["ltrb_map"]),
            coarse_mask_logits=_unflat(raw["coarse_mask_logits"]),
            sim_map=_unflat(raw["sim_map"]),
            q_grounded=q_grounded,
            gt_mask_logits_28=_unflat(raw["gt_mask_logits_28"]) if "gt_mask_logits_28" in raw else None,
            roi_refined_jit_xyxy=_unflat(raw["roi_refined_jit_xyxy"]) if "roi_refined_jit_xyxy" in raw else None,
        )


# ---------------------------------------------------------------------------
# Direct QwenMicroGrounder Training Loss (Spatial-V2 v1.1, FSDP2-Safe)
# ---------------------------------------------------------------------------


def build_anisotropic_gaussian_targets(
    boxes_xyxy_list: List[List[Tuple[float, float, float, float]]],
    hf: int,
    wf: int,
    device: torch.device,
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
    """Build CenterNet anisotropic Gaussian heatmap + FCOS dense box targets on `(hf, wf)`."""
    bsz = len(boxes_xyxy_list)
    hm_target = torch.zeros((bsz, 1, hf, wf), device=device, dtype=torch.float32)
    box_target = torch.zeros((bsz, 4, hf, wf), device=device, dtype=torch.float32)
    pos_mask = torch.zeros((bsz, hf, wf), device=device, dtype=torch.bool)
    pos_weight = torch.zeros((bsz, hf, wf), device=device, dtype=torch.float32)

    ys = (torch.arange(hf, device=device, dtype=torch.float32) + 0.5) / float(hf)
    xs = (torch.arange(wf, device=device, dtype=torch.float32) + 0.5) / float(wf)
    gy, gx = torch.meshgrid(ys, xs, indexing="ij")

    cell_dx = 1.0 / float(wf)
    cell_dy = 1.0 / float(hf)

    for bi, boxes in enumerate(boxes_xyxy_list):
        if not boxes:
            continue
        best_area = torch.full((hf, wf), 1e9, device=device, dtype=torch.float32)
        for (x1, y1, x2, y2) in boxes:
            cx = 0.5 * (x1 + x2)
            cy = 0.5 * (y1 + y2)
            bw = max(1e-4, x2 - x1)
            bh = max(1e-4, y2 - y1)
            area = bw * bh

            sig_x = max(0.65 * cell_dx, bw / 4.5)
            sig_y = max(0.65 * cell_dy, bh / 4.5)
            g = torch.exp(-0.5 * (((gx - cx) / sig_x) ** 2 + ((gy - cy) / sig_y) ** 2))
            ix = max(0, min(wf - 1, int(cx * wf)))
            iy = max(0, min(hf - 1, int(cy * hf)))
            g[iy, ix] = 1.0
            hm_target[bi, 0] = torch.maximum(hm_target[bi, 0], g)

            inside = (gx >= x1) & (gx <= x2) & (gy >= y1) & (gy <= y2)
            if bw > 4.0 * cell_dx and bh > 4.0 * cell_dy:
                rx = max(1.5 * cell_dx, 0.35 * bw)
                ry = max(1.5 * cell_dy, 0.35 * bh)
                inside = inside & ((gx - cx).abs() <= rx) & ((gy - cy).abs() <= ry)
            inside[iy, ix] = True

            assign = inside & (area < best_area)
            if assign.any():
                best_area[assign] = area
                pos_mask[bi] = pos_mask[bi] | assign
                pos_weight[bi, assign] = g.clamp(min=0.25)[assign]
                box_target[bi, 0, assign] = x1
                box_target[bi, 1, assign] = y1
                box_target[bi, 2, assign] = x2
                box_target[bi, 3, assign] = y2

    return hm_target, box_target, pos_mask, pos_weight


def centernet_focal_loss(hm_logits: torch.Tensor, hm_target: torch.Tensor) -> torch.Tensor:
    """Modified CornerNet/CenterNet focal loss with `(1 - Y)^4` Gaussian penalty decay."""
    log_p = F.logsigmoid(hm_logits.float())
    log_1mp = F.logsigmoid(-hm_logits.float())
    p = log_p.exp()

    pos_inds = hm_target.eq(1.0)
    neg_inds = ~pos_inds
    neg_weights = torch.pow(1.0 - hm_target, 4.0)

    pos_loss = -torch.pow(1.0 - p, 2.0) * log_p * pos_inds.float()
    neg_loss = -torch.pow(p, 2.0) * log_1mp * neg_weights * neg_inds.float()

    num_pos = pos_inds.float().sum().clamp(min=1.0)
    denom = torch.maximum(num_pos, torch.tensor(float(hm_logits.shape[0]), device=hm_logits.device))
    return (pos_loss.sum() + neg_loss.sum()) / denom


def dice_bce_mask_loss(logits: torch.Tensor, target: torch.Tensor) -> torch.Tensor:
    """Combined BCE + soft Dice loss on `[M, H, W]` eroded masklet predictions."""
    logits_f = logits.float()
    target_f = target.float()
    bce = F.binary_cross_entropy_with_logits(logits_f, target_f, reduction="mean")
    prob = torch.sigmoid(logits_f)
    dims = tuple(range(1, prob.ndim))
    inter = (prob * target_f).sum(dim=dims)
    denom = prob.sum(dim=dims) + target_f.sum(dim=dims)
    dice = 1.0 - (2.0 * inter + 1.0) / (denom + 1.0)
    return bce + dice.mean()


def project_mask28_batch_to_56(
    masks_28: torch.Tensor,
    boxes_xyxy: torch.Tensor,
    is_present: torch.Tensor,
    size: int = 56,
) -> torch.Tensor:
    """Project `[M, 28, 28]` box-canonical masks onto `[M, size, size]` full-frame canvas targets."""
    m_cnt = masks_28.shape[0]
    device = masks_28.device
    ys = (torch.arange(size, device=device, dtype=torch.float32) + 0.5) / float(size)
    xs = (torch.arange(size, device=device, dtype=torch.float32) + 0.5) / float(size)
    gy, gx = torch.meshgrid(ys, xs, indexing="ij")

    x1 = boxes_xyxy[:, 0:1, None].float()
    y1 = boxes_xyxy[:, 1:2, None].float()
    bw = (boxes_xyxy[:, 2:3, None].float() - x1).clamp(min=1e-4)
    bh = (boxes_xyxy[:, 3:4, None].float() - y1).clamp(min=1e-4)
    u = ((gx[None, :, :] - x1) / bw) * 2.0 - 1.0
    v = ((gy[None, :, :] - y1) / bh) * 2.0 - 1.0
    grid = torch.stack([u, v], dim=-1)  # [M, size, size, 2]
    proj = F.grid_sample(
        masks_28.float().unsqueeze(1), grid, mode="bilinear", padding_mode="zeros", align_corners=False
    ).squeeze(1)
    pres_m = (is_present.float() > 0.5).float().view(m_cnt, 1, 1)
    return (proj * pres_m).clamp(0.0, 1.0)


def compute_micro_grounder_loss(
    outputs: QwenMicroGrounderOutput | Dict[str, torch.Tensor],
    *,
    is_present: torch.Tensor,
    gt_boxes_cxcywh: Optional[torch.Tensor] = None,
    gt_boxes_xyxy: Optional[torch.Tensor] = None,
    gt_mask_28: torch.Tensor,
    gt_mask_56: Optional[torch.Tensor] = None,
    qmg_valid: Optional[torch.Tensor] = None,
    is_micro: Optional[torch.Tensor] = None,
    boxes_xyxy_list: Optional[List[List[Tuple[float, float, float, float]]]] = None,
) -> Dict[str, torch.Tensor]:
    """Direct `QwenMicroGrounder` training loss (ported cleanly from `work_qwen_micro_grounder/model.py`).

    Supports both multi-view `QwenMicroGrounderOutput` (`[B, N, ...]`) and flat dict outputs, with
    strict per-view/per-sample `qmg_valid` masking so inactive samples/ranks return an FSDP2-safe
    `0.0 * sum(...)` graph-attached zero without breaking distributed collectives!
    """
    if isinstance(outputs, QwenMicroGrounderOutput):
        hm_all = outputs.hm_logits
        ltrb_all = outputs.ltrb_map
        coarse_all = outputs.coarse_mask_logits
        pres_all = outputs.presence_logit
        s1_boxes_all = outputs.stage1_boxes_xyxy
        topk_boxes_all = outputs.topk_boxes_xyxy
        topk_m28_all = outputs.topk_mask_logits_28
        gt_m28_all = outputs.gt_mask_logits_28
        roi_jit_all = outputs.roi_refined_jit_xyxy
    else:
        hm_all = outputs["hm_logits"]
        ltrb_all = outputs["ltrb_map"]
        coarse_all = outputs["coarse_mask_logits"]
        pres_all = outputs["presence_logit"]
        s1_boxes_all = outputs["stage1_boxes_xyxy"]
        topk_boxes_all = outputs["topk_boxes_xyxy"]
        topk_m28_all = outputs["topk_mask_logits_28"]
        gt_m28_all = outputs.get("gt_mask_logits_28")
        roi_jit_all = outputs.get("roi_refined_jit_xyxy")

    # Flatten leading batch/view dims -> [M, ...]
    is_multiview = hm_all.ndim == 5
    if is_multiview:
        bsz, n_views, _, hf, wf = hm_all.shape
        m_tot = bsz * n_views
        hm_flat = hm_all.reshape(m_tot, 1, hf, wf)
        ltrb_flat = ltrb_all.reshape(m_tot, 4, hf, wf)
        coarse_flat = coarse_all.reshape(m_tot, 1, hf, wf)
        pres_flat = pres_all.reshape(m_tot)
        s1_flat = s1_boxes_all.reshape(m_tot, s1_boxes_all.shape[2], 4)
        topk_flat = topk_boxes_all.reshape(m_tot, topk_boxes_all.shape[2], 4)
        topk_m28_flat = topk_m28_all.reshape(m_tot, topk_m28_all.shape[2], topk_m28_all.shape[3], topk_m28_all.shape[4])
        gt_m28_pred_flat = (
            gt_m28_all.reshape(m_tot, gt_m28_all.shape[2], gt_m28_all.shape[3], gt_m28_all.shape[4])
            if gt_m28_all is not None
            else None
        )
        roi_jit_flat = (
            roi_jit_all.reshape(m_tot, roi_jit_all.shape[2], 4) if roi_jit_all is not None else None
        )
    else:
        m_tot, _, hf, wf = hm_all.shape
        hm_flat = hm_all
        ltrb_flat = ltrb_all
        coarse_flat = coarse_all
        pres_flat = pres_all.reshape(m_tot)
        s1_flat = s1_boxes_all
        topk_flat = topk_boxes_all
        topk_m28_flat = topk_m28_all
        gt_m28_pred_flat = gt_m28_all
        roi_jit_flat = roi_jit_all

    device = hm_flat.device

    # FSDP2-safe zero-weight anchor attaching EVERY head output tensor on all ranks!
    anchor_zero = (
        hm_flat.float().sum()
        + ltrb_flat.float().sum()
        + coarse_flat.float().sum()
        + pres_flat.float().sum()
        + topk_flat.float().sum()
        + topk_m28_flat.float().sum()
    ) * 0.0
    if gt_m28_pred_flat is not None:
        anchor_zero = anchor_zero + gt_m28_pred_flat.float().sum() * 0.0
    if roi_jit_flat is not None:
        anchor_zero = anchor_zero + roi_jit_flat.float().sum() * 0.0

    valid_flat = (
        qmg_valid.to(device=device).bool().reshape(m_tot)
        if qmg_valid is not None
        else torch.ones((m_tot,), dtype=torch.bool, device=device)
    )
    if not bool(valid_flat.any().item()):
        z0 = anchor_zero.detach()
        return {
            "loss": anchor_zero,
            "loss_hm": z0,
            "loss_empty_peak": z0,
            "loss_box": z0,
            "loss_roi": z0,
            "loss_pres": z0,
            "loss_coarse": z0,
            "loss_mask28": z0,
        }

    # Resolve flat targets
    pres_tgt_all = is_present.to(device=device).float().reshape(m_tot)
    m28_tgt_all = gt_mask_28.to(device=device).float().reshape(m_tot, gt_mask_28.shape[-2], gt_mask_28.shape[-1])
    if gt_boxes_xyxy is not None:
        boxes_xyxy_all = gt_boxes_xyxy.to(device=device).float().reshape(m_tot, 4)
    elif gt_boxes_cxcywh is not None:
        boxes_xyxy_all = cxcywh_to_xyxy(gt_boxes_cxcywh.to(device=device).float().reshape(m_tot, 4))
    else:
        boxes_xyxy_all = torch.tensor([0.45, 0.45, 0.55, 0.55], device=device, dtype=torch.float32).unsqueeze(0).expand(m_tot, 4)

    if gt_mask_56 is not None:
        m56_tgt_all = gt_mask_56.to(device=device).float().reshape(m_tot, gt_mask_56.shape[-2], gt_mask_56.shape[-1])
    else:
        m56_tgt_all = project_mask28_batch_to_56(m28_tgt_all, boxes_xyxy_all, pres_tgt_all, size=56)

    if is_micro is not None:
        micro_all = is_micro.to(device=device).bool().reshape(m_tot)
    else:
        areas = (boxes_xyxy_all[:, 2] - boxes_xyxy_all[:, 0]).clamp(min=0.0) * (
            boxes_xyxy_all[:, 3] - boxes_xyxy_all[:, 1]
        ).clamp(min=0.0)
        micro_all = (pres_tgt_all > 0.5) & (areas < 0.01)

    # Slice strictly to active `qmg_valid` rows
    idx_valid = valid_flat.nonzero(as_tuple=False).squeeze(-1)
    hm_logits = hm_flat[idx_valid]
    ltrb_map = ltrb_flat[idx_valid]
    coarse_logits = coarse_flat[idx_valid]
    pres_logit = pres_flat[idx_valid]
    s1_valid = s1_flat[idx_valid]
    topk_valid = topk_flat[idx_valid]
    gt_m28_pred_v = gt_m28_pred_flat[idx_valid] if gt_m28_pred_flat is not None else None
    roi_jit_v = roi_jit_flat[idx_valid] if roi_jit_flat is not None else None

    pres_v = pres_tgt_all[idx_valid]
    m28_v = m28_tgt_all[idx_valid]
    m56_v = m56_tgt_all[idx_valid]
    xyxy_v = boxes_xyxy_all[idx_valid]
    micro_v = micro_all[idx_valid]
    n_act = hm_logits.shape[0]

    if boxes_xyxy_list is not None:
        valid_idx_list = idx_valid.detach().cpu().tolist()
        active_boxes_list = [boxes_xyxy_list[i] for i in valid_idx_list]
    else:
        active_boxes_list = []
        xyxy_cpu = xyxy_v.detach().cpu().tolist()
        pres_cpu = pres_v.detach().cpu().tolist()
        for p_flag, bx in zip(pres_cpu, xyxy_cpu):
            if p_flag > 0.5:
                active_boxes_list.append([(float(bx[0]), float(bx[1]), float(bx[2]), float(bx[3]))])
            else:
                active_boxes_list.append([])

    hm_target, box_target_xyxy, pos_mask, pos_weight = build_anisotropic_gaussian_targets(
        active_boxes_list, hf, wf, device
    )

    # 1. CenterNet focal heatmap loss + hard-negative max-peak veto on empty frames
    loss_hm = centernet_focal_loss(hm_logits, hm_target)
    empty_mask = pres_v < 0.5
    if empty_mask.any():
        empty_max_hm = hm_logits[empty_mask].flatten(1).max(dim=1).values
        loss_empty_peak = F.softplus(empty_max_hm.float() + 1.5).mean()
    else:
        loss_empty_peak = hm_logits.new_zeros((), dtype=torch.float32)

    # 2. Scale-invariant FCOS GIoU + L1 box loss
    if pos_mask.any():
        ys = (torch.arange(hf, device=device, dtype=torch.float32) + 0.5) / float(hf)
        xs = (torch.arange(wf, device=device, dtype=torch.float32) + 0.5) / float(wf)
        gy, gx = torch.meshgrid(ys, xs, indexing="ij")
        ltrb_f = ltrb_map.float()
        pred_x1 = (gx[None] - ltrb_f[:, 0]).clamp(0.0, 1.0)
        pred_y1 = (gy[None] - ltrb_f[:, 1]).clamp(0.0, 1.0)
        pred_x2 = (gx[None] + ltrb_f[:, 2]).clamp(0.0, 1.0)
        pred_y2 = (gy[None] + ltrb_f[:, 3]).clamp(0.0, 1.0)
        pred_xyxy = torch.stack([pred_x1, pred_y1, pred_x2, pred_y2], dim=-1)
        gt_xyxy_grid = box_target_xyxy.permute(0, 2, 3, 1)

        row_scale = torch.where(micro_v.view(n_act, 1, 1), 1.5, 1.0)
        w_eff = (pos_weight * row_scale)[pos_mask]
        w_sum = w_eff.sum().clamp(min=1e-6)

        _, giou = box_iou_and_giou(pred_xyxy[pos_mask], gt_xyxy_grid[pos_mask])
        loss_giou = ((1.0 - giou) * w_eff).sum() / w_sum
        loss_l1 = (F.l1_loss(pred_xyxy[pos_mask], gt_xyxy_grid[pos_mask], reduction="none").sum(dim=-1) * w_eff).sum() / w_sum
        loss_box = 2.0 * loss_giou + 5.0 * loss_l1
    else:
        loss_box = ltrb_map.new_zeros((), dtype=torch.float32)

    # 2b. Stage-2 Cascade RoI box refiner loss (jittered GT + Stage-1 Top-1 high-overlap proposals)
    pos_rows = pres_v > 0.5
    if pos_rows.any() and roi_jit_v is not None:
        ref_j = roi_jit_v[pos_rows, 0].float()
        gt_p = xyxy_v[pos_rows].float()
        _, giou_r = box_iou_and_giou(ref_j, gt_p)
        loss_roi = 2.0 * (1.0 - giou_r).mean() + 5.0 * F.l1_loss(ref_j, gt_p, reduction="mean")
        s1_top1 = s1_valid[pos_rows, 0].float().detach()
        iou_s1, _ = box_iou_and_giou(s1_top1, gt_p)
        good_s1 = iou_s1 >= 0.20
        if good_s1.any():
            ref_s1 = topk_valid[pos_rows, 0][good_s1].float()
            _, giou_s1r = box_iou_and_giou(ref_s1, gt_p[good_s1])
            loss_roi = loss_roi + 1.0 * (1.0 - giou_s1r).mean() + 2.5 * F.l1_loss(ref_s1, gt_p[good_s1], reduction="mean")
    else:
        loss_roi = hm_logits.new_zeros((), dtype=torch.float32)

    # 3. Calibrated presence BCE + pairwise tail-ranking loss
    pres_f = pres_logit.float()
    pres_w = torch.where(empty_mask, 1.50, 1.0).to(device=device, dtype=torch.float32)
    loss_pres_bce = (F.binary_cross_entropy_with_logits(pres_f, pres_v.float(), reduction="none") * pres_w).mean()
    loss_pres_reg = 0.004 * pres_f.square().mean()
    if pos_rows.any() and empty_mask.any():
        p_pos = pres_f[pos_rows]
        p_neg = pres_f[empty_mask]
        diff_mat = p_neg[:, None] - p_pos[None, :] + 1.5
        loss_pres_rank = F.softplus(diff_mat).mean()
    else:
        loss_pres_rank = pres_f.new_zeros((), dtype=torch.float32)
    loss_pres = loss_pres_bce + 0.5 * loss_pres_rank + loss_pres_reg

    # 4. Full-frame 56x56 coarse eroded mask loss
    coarse_56 = F.interpolate(coarse_logits.float(), size=(56, 56), mode="bilinear", align_corners=False).squeeze(1)
    loss_coarse_bce = F.binary_cross_entropy_with_logits(coarse_56, m56_v.float(), reduction="mean")
    if pos_rows.any():
        p_c = torch.sigmoid(coarse_56[pos_rows])
        t_c = m56_v[pos_rows].float()
        inter = (p_c * t_c).sum(dim=(1, 2))
        denom = p_c.sum(dim=(1, 2)) + t_c.sum(dim=(1, 2))
        loss_coarse_dice = (1.0 - (2.0 * inter + 1.0) / (denom + 1.0)).mean()
    else:
        loss_coarse_dice = coarse_56.new_zeros((), dtype=torch.float32)
    loss_coarse = loss_coarse_bce + loss_coarse_dice

    # 5. Box-canonical 28x28 eroded masklet loss on positive rows
    if pos_rows.any() and gt_m28_pred_v is not None:
        pred_m28 = gt_m28_pred_v[pos_rows, 0]
        tgt_m28 = m28_v[pos_rows].float()
        loss_mask28 = dice_bce_mask_loss(pred_m28, tgt_m28)
    else:
        loss_mask28 = hm_logits.new_zeros((), dtype=torch.float32)

    total = (
        1.0 * loss_hm
        + 0.5 * loss_empty_peak
        + 1.5 * loss_box
        + 1.0 * loss_roi
        + 2.0 * loss_pres
        + 1.0 * loss_coarse
        + 1.5 * loss_mask28
        + anchor_zero
    )
    return {
        "loss": total,
        "loss_hm": loss_hm.detach(),
        "loss_empty_peak": loss_empty_peak.detach(),
        "loss_box": loss_box.detach(),
        "loss_roi": loss_roi.detach(),
        "loss_pres": loss_pres.detach(),
        "loss_coarse": loss_coarse.detach(),
        "loss_mask28": loss_mask28.detach(),
    }
