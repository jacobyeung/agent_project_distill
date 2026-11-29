#!/usr/bin/env python3
"""BS4 Candidate #2: Native Two-Crop Shared-ViT Foveal Refinement + Semantic Counterfactuals.

100% Single-Checkpoint End-to-End Differentiable:
  - Uses ONLY `m544` `Qwen3_5VisionModel` (EXACT SAME shared weights for Stage-1 full-frame
    AND Stage-2 2-crop foveal re-encoding — ZERO duplicate ViT weights!).
  - ZERO external detectors or encoders (no SAM 3, GroundingDINO, CLIP, BERT, YOLO).
  - Fixed crop count `K_crop = 2` (predictable compute, rank-uniform tensor shapes, FSDP2-safe).
  - Differentiable crop extraction via affine `F.grid_sample`, differentiable local dense
    heatmap + FCOS box + Cascade RoI + `28x28` eroded masklet + semantic counterfactual verifier!
"""
from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

ROOT = Path("/scratch/jjyeung/orch_home_distill")
QMG_DIR = ROOT / "work_qwen_micro_grounder"
for p in (str(ROOT), str(QMG_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from model import (  # noqa: E402
    BidirectionalVLBlock,
    HighResRGBStem,
    LoRALinear,
    QwenMergerAdapter,
    QwenMicroGrounder,
    QwenMicroGrounderConfig,
    _ConvGNAct,
    _ResBlockFiLM,
    apply_box_deltas,
    box_iou_and_giou,
    build_anisotropic_gaussian_targets,
    build_differentiable_box_grid,
    centernet_focal_loss,
    cxcywh_to_xyxy,
    dice_bce_mask_loss,
    make_2d_sincos_pos_embed,
    xyxy_to_cxcywh,
)


# ---------------------------------------------------------------------------
# Differentiable Fixed-Count Diverse 2-Crop Proposal Geometry
# ---------------------------------------------------------------------------


def build_crop_sampling_grid(crop_boxes_xyxy: torch.Tensor, out_size: int) -> torch.Tensor:
    """Differentiable affine sampling grid `[N, out_size, out_size, 2]` in `[-1, 1]`
    mapping `crop_boxes_xyxy` (`[N, 4]` normalized `(x1, y1, x2, y2)` in `[0, 1]`) for
    `F.grid_sample(..., align_corners=False)`.
    """
    device = crop_boxes_xyxy.device
    dtype = crop_boxes_xyxy.dtype
    x1, y1, x2, y2 = crop_boxes_xyxy.unbind(dim=-1)
    cx = 0.5 * (x1 + x2) * 2.0 - 1.0
    cy = 0.5 * (y1 + y2) * 2.0 - 1.0
    bw = (x2 - x1).clamp(min=1e-4)
    bh = (y2 - y1).clamp(min=1e-4)

    lin = torch.linspace(-1.0, 1.0, out_size, device=device, dtype=dtype)
    gy, gx = torch.meshgrid(lin, lin, indexing="ij")
    grid_x = cx[:, None, None] + bw[:, None, None] * gx[None, :, :]
    grid_y = cy[:, None, None] + bh[:, None, None] * gy[None, :, :]
    return torch.stack([grid_x, grid_y], dim=-1)


def make_shifted_crop_boxes_differentiable(
    centers_xy: torch.Tensor,
    stage1_boxes_xyxy: torch.Tensor,
    min_crop_size: float = 0.35,
    box_expand: float = 1.5,
) -> torch.Tensor:
    """Construct fixed-size / adaptive square foveal crop windows `[B, K, 4]` (`xyxy` in `[0, 1]`),
    shifted cleanly inside `[0, 1]` so window area is preserved even near image borders.
    Differentiable w.r.t. `centers_xy` and `stage1_boxes_xyxy`.
    """
    bw = (stage1_boxes_xyxy[..., 2] - stage1_boxes_xyxy[..., 0]).clamp(min=1e-4)
    bh = (stage1_boxes_xyxy[..., 3] - stage1_boxes_xyxy[..., 1]).clamp(min=1e-4)
    side = torch.maximum(
        torch.full_like(bw, min_crop_size),
        box_expand * torch.maximum(bw, bh),
    ).clamp(min=min_crop_size, max=1.0)

    cx = centers_xy[..., 0]
    cy = centers_xy[..., 1]
    x1 = (cx - 0.5 * side).clamp(min=0.0)
    y1 = (cy - 0.5 * side).clamp(min=0.0)
    x1 = torch.minimum(x1, (1.0 - side).clamp(min=0.0))
    y1 = torch.minimum(y1, (1.0 - side).clamp(min=0.0))
    x2 = (x1 + side).clamp(max=1.0)
    y2 = (y1 + side).clamp(max=1.0)
    return torch.stack([x1, y1, x2, y2], dim=-1)


def extract_foveal_crop_proposals(
    hm_logits: torch.Tensor,
    ltrb_map: torch.Tensor,
    *,
    k_crops: int = 2,
    min_sep: float = 0.12,
    min_crop_size: float = 0.35,
    box_expand: float = 1.5,
    soft_argmax_temp: float = 0.15,
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
    """Fixed-count `k_crops=2` spatial-diversity peak extractor + adaptive foveal crop windows.

    Rank-uniform tensor operations (exactly `k_crops` iterations regardless of content).
    Returns:
      - `crop_boxes_xyxy`: `[B, K, 4]` foveal crop regions in full-image `[0, 1]` coords
      - `s1_boxes_xyxy`: `[B, K, 4]` Stage-1 local FCOS boxes at those peaks
      - `s1_peak_logits`: `[B, K]` differentiable peak heatmap logits
      - `peak_centers_xy`: `[B, K, 2]` sub-pixel peak centers
    """
    bsz, _, hf, wf = hm_logits.shape
    device = hm_logits.device
    dtype = hm_logits.dtype

    ys = (torch.arange(hf, device=device, dtype=torch.float32) + 0.5) / float(hf)
    xs = (torch.arange(wf, device=device, dtype=torch.float32) + 0.5) / float(wf)
    gy, gx = torch.meshgrid(ys, xs, indexing="ij")
    coords = torch.stack([gx, gy], dim=0).unsqueeze(0).expand(bsz, -1, -1, -1)

    hm_f = hm_logits.float()
    work = hm_f[:, 0].detach().clone()
    gx_flat = gx.reshape(1, hf, wf)
    gy_flat = gy.reshape(1, hf, wf)
    r2 = float(min_sep) ** 2
    idxs = []
    for _ in range(k_crops):
        flat_idx = work.flatten(1).argmax(dim=1)
        idxs.append(flat_idx)
        py = (flat_idx // wf).float()
        px = (flat_idx % wf).float()
        cy = ((py + 0.5) / float(hf)).view(bsz, 1, 1)
        cx = ((px + 0.5) / float(wf)).view(bsz, 1, 1)
        dist2 = (gx_flat - cx) ** 2 + (gy_flat - cy) ** 2
        work = work.masked_fill(dist2 <= r2, -1e4)
    topk_idx = torch.stack(idxs, dim=1)  # [B, K]

    hm_pad = F.pad(hm_f, (1, 1, 1, 1), mode="constant", value=-1e4)
    hm_u = F.unfold(hm_pad, kernel_size=3, padding=0)
    c_u = F.unfold(F.pad(coords, (1, 1, 1, 1), mode="replicate"), kernel_size=3, padding=0)
    b_u = F.unfold(F.pad(ltrb_map.float(), (1, 1, 1, 1), mode="replicate"), kernel_size=3, padding=0)

    local_hm = torch.gather(hm_u, 2, topk_idx.unsqueeze(1).expand(-1, 9, -1)).transpose(1, 2)
    local_c = torch.gather(c_u, 2, topk_idx.unsqueeze(1).expand(-1, 18, -1)).transpose(1, 2).view(bsz, k_crops, 2, 9)
    local_b = torch.gather(b_u, 2, topk_idx.unsqueeze(1).expand(-1, 36, -1)).transpose(1, 2).view(bsz, k_crops, 4, 9)

    w_local = F.softmax(local_hm / soft_argmax_temp, dim=-1)
    cxcy = (local_c * w_local.unsqueeze(2)).sum(dim=-1)
    ltrb = (local_b * w_local.unsqueeze(2)).sum(dim=-1)

    x1 = (cxcy[..., 0] - ltrb[..., 0]).clamp(0.0, 1.0)
    y1 = (cxcy[..., 1] - ltrb[..., 1]).clamp(0.0, 1.0)
    x2 = (cxcy[..., 0] + ltrb[..., 2]).clamp(0.0, 1.0)
    y2 = (cxcy[..., 1] + ltrb[..., 3]).clamp(0.0, 1.0)
    x2 = torch.maximum(x2, (x1 + 1e-3).clamp(max=1.0))
    y2 = torch.maximum(y2, (y1 + 1e-3).clamp(max=1.0))
    s1_boxes = torch.stack([x1, y1, x2, y2], dim=-1)
    peak_logits = (local_hm * w_local).sum(dim=-1)

    crop_boxes = make_shifted_crop_boxes_differentiable(
        cxcy, s1_boxes, min_crop_size=min_crop_size, box_expand=box_expand
    )
    return crop_boxes.to(dtype), s1_boxes.to(dtype), peak_logits.to(dtype), cxcy.to(dtype)


def crop_local_to_global_xyxy(local_xyxy: torch.Tensor, crop_boxes_xyxy: torch.Tensor) -> torch.Tensor:
    """Map crop-local `[..., 4]` `xyxy` in `[0, 1]` back to full-image `[0, 1]` coordinates."""
    cx1, cy1, cx2, cy2 = crop_boxes_xyxy.unbind(dim=-1)
    cw = (cx2 - cx1).clamp(min=1e-4)
    ch = (cy2 - cy1).clamp(min=1e-4)
    lx1, ly1, lx2, ly2 = local_xyxy.unbind(dim=-1)
    gx1 = (cx1 + lx1 * cw).clamp(0.0, 1.0)
    gy1 = (cy1 + ly1 * ch).clamp(0.0, 1.0)
    gx2 = (cx1 + lx2 * cw).clamp(0.0, 1.0)
    gy2 = (cy1 + ly2 * ch).clamp(0.0, 1.0)
    gx2 = torch.maximum(gx2, (gx1 + 1e-4).clamp(max=1.0))
    gy2 = torch.maximum(gy2, (gy1 + 1e-4).clamp(max=1.0))
    return torch.stack([gx1, gy1, gx2, gy2], dim=-1)


def global_to_crop_local_xyxy(
    gt_xyxy: Tuple[float, float, float, float],
    crop_xyxy: Tuple[float, float, float, float],
) -> Tuple[Tuple[float, float, float, float], float]:
    """Map a global GT box to crop-local `[0, 1]` coords and return `(local_xyxy, containment_ratio)`."""
    gx1, gy1, gx2, gy2 = gt_xyxy
    cx1, cy1, cx2, cy2 = crop_xyxy
    ix1 = max(gx1, cx1)
    iy1 = max(gy1, cy1)
    ix2 = min(gx2, cx2)
    iy2 = min(gy2, cy2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    area_g = max(1e-8, (gx2 - gx1) * (gy2 - gy1))
    cont = inter / area_g

    cw = max(1e-4, cx2 - cx1)
    ch = max(1e-4, cy2 - cy1)
    lx1 = max(0.0, min(1.0, (gx1 - cx1) / cw))
    ly1 = max(0.0, min(1.0, (gy1 - cy1) / ch))
    lx2 = max(lx1 + 1e-3, min(1.0, (gx2 - cx1) / cw))
    ly2 = max(ly1 + 1e-3, min(1.0, (gy2 - cy1) / ch))
    return (lx1, ly1, lx2, ly2), cont


# ---------------------------------------------------------------------------
# Single Shared `Qwen3_5VisionModel` Encoder (Zero Duplicate Weights!)
# ---------------------------------------------------------------------------


def pack_qwen_patches_differentiable(imgs_norm: torch.Tensor, patch_size: int = 16, m_size: int = 2) -> torch.Tensor:
    """Differentiable patch packing: `[N, 3, H, W]` -> `[N * Hm * Wm * 4, 3*2*16*16]`."""
    bsz, c, h, w = imgs_norm.shape
    h2, w2 = h // patch_size, w // patch_size
    hm, wm = h2 // m_size, w2 // m_size
    x_pair = imgs_norm.unsqueeze(2).expand(bsz, c, 2, h, w)
    return (
        x_pair.reshape(bsz, c, 2, hm, m_size, patch_size, wm, m_size, patch_size)
        .permute(0, 3, 6, 4, 7, 1, 2, 5, 8)
        .contiguous()
        .reshape(-1, c * 2 * patch_size * patch_size)
    )


def unshuffle_premerge(hs: torch.Tensor, bsz: int, hm: int, wm: int) -> torch.Tensor:
    dim = hs.shape[-1]
    return hs.view(bsz, hm, wm, 2, 2, dim).permute(0, 1, 3, 2, 4, 5).contiguous().view(bsz, hm * 2, wm * 2, dim)


class SharedQwenVisionEncoder(nn.Module):
    """Single shared `m544` `Qwen3_5VisionModel` wrapper used identically for BOTH:
      - Stage-1 full-frame encoding (`640x640` -> `40x40` pre-merge)
      - Stage-2 foveal crop re-encoding (`2 x 384x384` -> `2 x 24x24` pre-merge)

    Optionally attaches the EXACT SAME single `ab_640` rank-16 LoRA adapters to `blocks.25..26`
    and `merger` so Stage-1 and Stage-2 share 100% identical weights (`0` duplicate parameters).
    """

    def __init__(self, visual: nn.Module) -> None:
        super().__init__()
        self.visual = visual
        self._pos_cache: Dict[Tuple[int, int, int, str], Tuple[torch.Tensor, torch.Tensor, Tuple[torch.Tensor, torch.Tensor]]] = {}

    @classmethod
    def from_m544(
        cls,
        qwen_dir: Path,
        device: torch.device,
        dtype: torch.dtype = torch.bfloat16,
        ab_ckpt_path: Optional[Path] = None,
        lora_rank: int = 16,
    ) -> "SharedQwenVisionEncoder":
        from safetensors import safe_open
        from transformers.models.qwen3_5.modeling_qwen3_5 import Qwen3_5VisionConfig, Qwen3_5VisionModel

        cfg_dict = json.load(open(qwen_dir / "config.json"))
        vcfg = Qwen3_5VisionConfig(**cfg_dict["vision_config"])
        vcfg._attn_implementation = "sdpa"
        vis = Qwen3_5VisionModel(vcfg).to(device=device, dtype=dtype)
        sd = {}
        with safe_open(str(qwen_dir / "model-00005-of-00005.safetensors"), framework="pt", device="cpu") as f:
            for k in f.keys():
                if k.startswith("model.visual."):
                    sd[k[len("model.visual.") :]] = f.get_tensor(k)
        vis.load_state_dict(sd, strict=True)

        for p in vis.parameters():
            p.requires_grad_(False)

        # Optionally load the single shared `ab_640` LoRA adapters directly into `vis.blocks[25..26]` & `vis.merger`
        if ab_ckpt_path is not None:
            ckpt = torch.load(ab_ckpt_path, map_location="cpu", weights_only=True)
            if ckpt.get("last2") is not None:
                l2_sd = ckpt["last2"]
                for idx, prefix in ((25, "block25"), (26, "block26")):
                    blk = vis.blocks[idx]
                    blk.attn.qkv = LoRALinear(blk.attn.qkv, rank=lora_rank, alpha=lora_rank * 2.0).to(device=device, dtype=dtype)
                    blk.attn.proj = LoRALinear(blk.attn.proj, rank=lora_rank, alpha=lora_rank * 2.0).to(device=device, dtype=dtype)
                    blk.mlp.linear_fc1 = LoRALinear(blk.mlp.linear_fc1, rank=lora_rank, alpha=lora_rank * 2.0).to(device=device, dtype=dtype)
                    blk.mlp.linear_fc2 = LoRALinear(blk.mlp.linear_fc2, rank=lora_rank, alpha=lora_rank * 2.0).to(device=device, dtype=dtype)
                    for sub_name, mod in (
                        ("attn.qkv", blk.attn.qkv),
                        ("attn.proj", blk.attn.proj),
                        ("mlp.linear_fc1", blk.mlp.linear_fc1),
                        ("mlp.linear_fc2", blk.mlp.linear_fc2),
                    ):
                        mod.lora_a.data.copy_(l2_sd[f"{prefix}.{sub_name}.lora_a"].to(device=device, dtype=dtype))
                        mod.lora_b.data.copy_(l2_sd[f"{prefix}.{sub_name}.lora_b"].to(device=device, dtype=dtype))
                        mod.lora_a.requires_grad_(False)
                        mod.lora_b.requires_grad_(False)
            if ckpt.get("merger") is not None:
                m_sd = ckpt["merger"]
                vis.merger.linear_fc1 = LoRALinear(vis.merger.linear_fc1, rank=lora_rank, alpha=lora_rank * 2.0).to(device=device, dtype=dtype)
                vis.merger.linear_fc2 = LoRALinear(vis.merger.linear_fc2, rank=lora_rank, alpha=lora_rank * 2.0).to(device=device, dtype=dtype)
                for sub_name, mod in (("linear_fc1", vis.merger.linear_fc1), ("linear_fc2", vis.merger.linear_fc2)):
                    mod.lora_a.data.copy_(m_sd[f"{sub_name}.lora_a"].to(device=device, dtype=dtype))
                    mod.lora_b.data.copy_(m_sd[f"{sub_name}.lora_b"].to(device=device, dtype=dtype))
                    mod.lora_a.requires_grad_(False)
                    mod.lora_b.requires_grad_(False)

        vis.eval()
        return cls(vis)

    def _get_pos(self, bsz: int, h2: int, w2: int, device: torch.device, dtype: torch.dtype):
        from transformers.models.qwen3_5.modeling_qwen3_5 import (
            get_vision_bilinear_indices_and_weights,
            get_vision_cu_seqlens,
            get_vision_position_ids,
        )

        key = (bsz, h2, w2, str(device))
        if key not in self._pos_cache:
            g = torch.tensor([[1, h2, w2]] * bsz, device=device, dtype=torch.long)
            bi, bw = get_vision_bilinear_indices_and_weights(
                g, num_grid_per_side=self.visual.num_grid_per_side, spatial_merge_size=2, kwargs={}
            )
            pids = get_vision_position_ids(g, self.visual.spatial_merge_size, kwargs={})
            cu = get_vision_cu_seqlens(g, kwargs={})
            pe = (self.visual.pos_embed(bi) * bw[:, :, None]).sum(0).to(dtype=dtype)
            rpe = self.visual.rotary_pos_emb(pids).reshape(pe.size(0), -1)
            emb = torch.cat((rpe, rpe), dim=-1)
            pos_emb = (emb.cos().to(dtype=dtype), emb.sin().to(dtype=dtype))
            self._pos_cache[key] = (pe, cu, pos_emb)
        return self._pos_cache[key]

    def encode_images(self, imgs_norm: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        """Differentiable forward through the single shared `Qwen3_5VisionModel`.
        Args:
            imgs_norm: `[N, 3, H, W]` normalized to `[-1, 1]` (H, W multiples of 32).
        Returns:
            `x26norm`: `[N, H/16, W/16, 1152]`
            `x17`:     `[N, H/16, W/16, 1152]`
            `merged`:  `[N, H/32, W/32, 4096]`
        """
        bsz, _, h, w = imgs_norm.shape
        h2, w2 = h // 16, w // 16
        hm, wm = h2 // 2, w2 // 2
        v_dtype = next(self.visual.parameters()).dtype
        imgs_c = imgs_norm.to(dtype=v_dtype)
        xb = pack_qwen_patches_differentiable(imgs_c)
        pe, cu, pos_emb = self._get_pos(bsz, h2, w2, imgs_norm.device, v_dtype)
        hs = self.visual.patch_embed(xb) + pe

        x17 = None
        for i, blk in enumerate(self.visual.blocks):
            hs = blk(hs, cu_seqlens=cu, position_embeddings=pos_emb)
            if i == 17:
                x17 = unshuffle_premerge(hs, bsz, hm, wm)
        if x17 is None:
            x17 = unshuffle_premerge(hs, bsz, hm, wm)

        x26n_raw = self.visual.merger.norm(hs)
        x26norm = unshuffle_premerge(x26n_raw, bsz, hm, wm)
        merged_flat = self.visual.merger.linear_fc2(
            self.visual.merger.act_fn(self.visual.merger.linear_fc1(x26n_raw.view(-1, 4 * x26n_raw.shape[-1])))
        )
        merged = merged_flat.view(bsz, hm, wm, -1)
        return x26norm, x17, merged


# ---------------------------------------------------------------------------
# Stage-2 Foveal / Control-RoI Dense Local Grounder & Semantic Counterfactual Head
# ---------------------------------------------------------------------------


@dataclass
class FovealHeadConfig:
    vis_dim: int = 1152
    merged_dim: int = 4096
    text_dim: int = 4096
    d_model: int = 256
    d_fpn: int = 128
    num_heads: int = 8
    num_vl_layers: int = 2
    k_crops: int = 2
    crop_res: int = 384
    mask_size: int = 28
    dropout: float = 0.22
    text_noise_std: float = 0.15
    soft_argmax_temp: float = 0.15
    use_dual_text: bool = True


class FovealCropRefinerHead(nn.Module):
    """Unified Stage-2 Dense Local Re-Localization + Masklet + Semantic Counterfactual Verifier.

    IDENTICAL architecture & parameter count for BOTH:
      - Arm A (`Control_RoI_Refine`): receives RoI-sampled Stage-1 feature maps (`24x24` & `12x12`)
      - Arm B (`Foveal_SharedViT_2Crop`): receives fresh high-res RGB crops re-encoded by shared `Qwen3_5VisionModel`!

    Given `K=2` candidate crops per query:
      1. Runs 2-layer Bidirectional V-L cross-attention on each `24x24` crop token grid.
      2. Fuses `48x48` local FPN with crop `HighResRGBStem` (`96x96` P2 & `48x48` P3),
         Stage-1 local heatmap prior, and crop-scale geometry embedding.
      3. Re-localizes the object ANYWHERE inside each crop via local dense heatmap + FCOS boxes +
         Cascade RoI refiner (`14x14`) + `28x28` eroded masklet decoder!
      4. Verifies crop-level semantic match (`crop_pres_logit [B, 2]`), trained with hard semantic
         counterfactual negatives, selects the winning crop, and fuses with Stage-1 into a calibrated
         frame-level presence logit (`final_pres_logit [B]`).
    """

    def __init__(self, cfg: FovealHeadConfig) -> None:
        super().__init__()
        self.cfg = cfg
        d = cfg.d_model
        df = cfg.d_fpn

        # Visual projections for 24x24 pre-merge + mid-tap + 12x12 post-merge
        self.vis_pre_proj = nn.Sequential(nn.LayerNorm(cfg.vis_dim), nn.Linear(cfg.vis_dim, d))
        self.vis_mid_proj = nn.Sequential(nn.LayerNorm(cfg.vis_dim), nn.Linear(cfg.vis_dim, d))
        self.vis_merged_proj = nn.Sequential(
            nn.LayerNorm(cfg.merged_dim), nn.Dropout(cfg.dropout), nn.Linear(cfg.merged_dim, d)
        )
        self.vis_in_norm = nn.LayerNorm(d)

        # Native Qwen3.5 text projection (strong regularization for unseen semantic families!)
        self.text_drop = nn.Dropout(min(0.45, cfg.dropout + 0.15))
        self.text_proj = nn.Linear(cfg.text_dim, d)
        if cfg.use_dual_text:
            self.text_proj_aux = nn.Linear(cfg.text_dim, d)
        self.text_in_norm = nn.LayerNorm(d)

        # Learned semantic similarity prior + zero-param native Qwen 4096-d cosine scale
        self.sim_logit_scale = nn.Parameter(torch.tensor(math.log(10.0)))
        self.v_sim_proj = nn.Linear(d, d)
        self.t_sim_proj = nn.Linear(d, d)
        self.native_sim_scale = nn.Parameter(torch.tensor(10.0))

        # Crop box geometric embedding (tells FPN where & how large this crop is in the full image)
        self.crop_geom_mlp = nn.Sequential(
            nn.Linear(6, d),
            nn.GELU(),
            nn.Linear(d, d),
        )

        # 2-Layer Bidirectional V-L Cross-Attention on 24x24 crop grid
        self.vl_layers = nn.ModuleList(
            [BidirectionalVLBlock(d, cfg.num_heads, dropout=cfg.dropout) for _ in range(cfg.num_vl_layers)]
        )

        # High-Res Crop RGB Stem (`384x384` -> P2 `192->96`, P3 `96->48` via stride-4/8 stem)
        # Keep exact 2-stage stride-4 / stride-8 downsample so 384 -> P2=96x96, P3=48x48
        self.crop_rgb_stem = nn.Sequential(
            _ConvGNAct(3, 24, k=3, stride=2),      # 384 -> 192
            _ConvGNAct(24, 32, k=3, stride=2),     # 192 -> 96 (P2)
        )
        self.crop_rgb_p3 = nn.Sequential(
            _ConvGNAct(32, 64, k=3, stride=2),     # 96 -> 48 (P3)
            _ResBlockFiLM(64, cond_dim=None),
        )

        # Local 48x48 FPN fusion: v_up(d) + sim_learned(1) + sim_native(1) + s1_hm_prior(1) + p3(64)
        fpn_in_ch = d + 3 + 64
        self.fpn_fuse = _ConvGNAct(fpn_in_ch, df, k=3, stride=1)
        self.fpn_res1 = _ResBlockFiLM(df, cond_dim=d)
        self.fpn_res2 = _ResBlockFiLM(df, cond_dim=d)

        # 1. Local Dense Heatmap Head (`48x48`)
        self.hm_head = nn.Sequential(_ConvGNAct(df, df, k=3), nn.Conv2d(df, 1, kernel_size=1))
        nn.init.constant_(self.hm_head[-1].bias, -4.6)

        # 2. Local Dense FCOS Box Head (`48x48`)
        self.box_head = nn.Sequential(_ConvGNAct(df, df, k=3), nn.Conv2d(df, 4, kernel_size=1))
        nn.init.zeros_(self.box_head[-1].bias)

        # 3. Local Coarse Eroded Mask Head (`48x48`)
        self.coarse_mask_head = nn.Sequential(_ConvGNAct(df, df // 2, k=3), nn.Conv2d(df // 2, 1, kernel_size=1))
        nn.init.constant_(self.coarse_mask_head[-1].bias, -3.0)

        # 4. Local Cascade RoI Box Refiner (`14x14` at `96x96` P2 + `48x48` F_crop)
        roi_in_ch = df + 32 + 3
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

        # 5. Local `28x28` Eroded Masklet Decoder
        mask_in_ch = df + 32 + 3
        self.mask_in = _ConvGNAct(mask_in_ch, 64, k=3)
        self.mask_res1 = _ResBlockFiLM(64, cond_dim=d)
        self.mask_res2 = _ResBlockFiLM(64, cond_dim=d)
        self.mask_out = nn.Conv2d(64, 1, kernel_size=1)
        nn.init.constant_(self.mask_out.bias, -1.0)

        # 6. Crop-Level Semantic Presence & Counterfactual Verifier Head
        # Inputs: q_grounded(d) + v_peak(df) + v_max(df) + 10 stats (hm, cm, learned_sim, native_sim)
        crop_pres_in = d + df + df + 10
        self.crop_pres_head = nn.Sequential(
            nn.LayerNorm(crop_pres_in),
            nn.Dropout(min(0.45, cfg.dropout + 0.15)),
            nn.Linear(crop_pres_in, d),
            nn.GELU(),
            nn.Dropout(min(0.45, cfg.dropout + 0.15)),
            nn.Linear(d, 1),
        )

        # 7. Crop Selection Head (decides Crop 0 vs Crop 1 using foveal match + local peak + Stage-1 peak prior)
        self.crop_select_head = nn.Linear(4, 1)
        with torch.no_grad():
            self.crop_select_head.weight.copy_(torch.tensor([[1.0, 0.25, 0.15, 0.35]]))
            self.crop_select_head.bias.zero_()

        # 8. Calibrated Global Frame-Level Presence Fusion (residual over Stage-1 + 2-crop foveal verifiers!)
        # Inputs: [s1_pres_logit, max_crop_pres, lse_crop_pres, min_crop_pres, max_crop_hm, max_native_sim, max_learned_sim]
        self.global_pres_fuse = nn.Sequential(
            nn.LayerNorm(7),
            nn.Dropout(0.25),
            nn.Linear(7, 32),
            nn.GELU(),
            nn.Linear(32, 1),
        )
        # Residual linear blend initialized cleanly at 0.5*s1 + 0.5*max_crop_pres
        self.global_pres_skip = nn.Linear(2, 1)
        with torch.no_grad():
            self.global_pres_skip.weight.copy_(torch.tensor([[0.5, 0.5]]))
            self.global_pres_skip.bias.zero_()
            nn.init.normal_(self.global_pres_fuse[-1].weight, mean=0.0, std=1e-2)
            nn.init.zeros_(self.global_pres_fuse[-1].bias)

    def _masked_text_pool(self, t_seq: torch.Tensor, text_mask: torch.Tensor) -> torch.Tensor:
        w = text_mask.to(t_seq.dtype).unsqueeze(-1)
        return (t_seq * w).sum(dim=1) / w.sum(dim=1).clamp(min=1.0)

    def _encode_text_stream(self, text_tokens: torch.Tensor, text_mask: torch.Tensor, proj: nn.Linear) -> torch.Tensor:
        t_n = F.normalize(text_tokens.float(), dim=-1) * math.sqrt(float(text_tokens.shape[-1]) / 64.0)
        if self.training and self.cfg.text_noise_std > 0.0:
            t_n = t_n + torch.randn_like(t_n) * self.cfg.text_noise_std
        t_n = self.text_drop(t_n.to(text_tokens.dtype))
        return proj(t_n) * text_mask.unsqueeze(-1).to(text_tokens.dtype)

    def _extract_local_topk(
        self, hm_logits: torch.Tensor, ltrb_map: torch.Tensor, top_k: int = 2
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        bsz, _, hf, wf = hm_logits.shape
        device = hm_logits.device
        dtype = hm_logits.dtype

        hm_max = F.max_pool2d(hm_logits, kernel_size=3, stride=1, padding=1)
        nms_score = torch.where(hm_logits == hm_max, hm_logits, hm_logits - 1e4)
        _, topk_idx = torch.topk(nms_score.flatten(1), k=min(top_k, hf * wf), dim=1)

        ys = (torch.arange(hf, device=device, dtype=dtype) + 0.5) / float(hf)
        xs = (torch.arange(wf, device=device, dtype=dtype) + 0.5) / float(wf)
        gy, gx = torch.meshgrid(ys, xs, indexing="ij")
        coords = torch.stack([gx, gy], dim=0).unsqueeze(0).expand(bsz, -1, -1, -1)

        hm_pad = F.pad(hm_logits, (1, 1, 1, 1), mode="constant", value=-1e4)
        hm_u = F.unfold(hm_pad, kernel_size=3, padding=0)
        c_u = F.unfold(F.pad(coords, (1, 1, 1, 1), mode="replicate"), kernel_size=3, padding=0)
        b_u = F.unfold(F.pad(ltrb_map, (1, 1, 1, 1), mode="replicate"), kernel_size=3, padding=0)

        local_hm = torch.gather(hm_u, 2, topk_idx.unsqueeze(1).expand(-1, 9, -1)).transpose(1, 2)
        local_c = torch.gather(c_u, 2, topk_idx.unsqueeze(1).expand(-1, 18, -1)).transpose(1, 2).view(bsz, -1, 2, 9)
        local_b = torch.gather(b_u, 2, topk_idx.unsqueeze(1).expand(-1, 36, -1)).transpose(1, 2).view(bsz, -1, 4, 9)

        w_local = F.softmax(local_hm / self.cfg.soft_argmax_temp, dim=-1)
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
        return boxes_xyxy, peak_logits

    def _refine_local_boxes_roi(
        self,
        f_crop: torch.Tensor,
        p2_crop: torch.Tensor,
        coarse_logits: torch.Tensor,
        q_grounded: torch.Tensor,
        boxes_cxcywh: torch.Tensor,
    ) -> torch.Tensor:
        n, k, _ = boxes_cxcywh.shape
        r_sz = 14
        device = f_crop.device
        dtype = f_crop.dtype

        flat_boxes = boxes_cxcywh.reshape(n * k, 4)
        grids = build_differentiable_box_grid(flat_boxes, mask_size=r_sz, expand=1.5)
        f_rep = f_crop.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(n * k, f_crop.shape[1], f_crop.shape[2], f_crop.shape[3])
        p2_rep = p2_crop.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(n * k, p2_crop.shape[1], p2_crop.shape[2], p2_crop.shape[3])
        c_prob = torch.sigmoid(coarse_logits)
        c_rep = c_prob.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(n * k, 1, c_prob.shape[2], c_prob.shape[3])

        f_c = F.grid_sample(f_rep, grids, mode="bilinear", padding_mode="zeros", align_corners=False)
        p2_c = F.grid_sample(p2_rep, grids, mode="bilinear", padding_mode="zeros", align_corners=False)
        c_c = F.grid_sample(c_rep, grids, mode="bilinear", padding_mode="zeros", align_corners=False)

        lin = torch.linspace(-1.0, 1.0, r_sz, device=device, dtype=dtype)
        ry, rx = torch.meshgrid(lin, lin, indexing="ij")
        rel_xy = torch.stack([rx, ry], dim=0).unsqueeze(0).expand(n * k, -1, -1, -1)

        h = self.roi_conv(torch.cat([f_c, p2_c, c_c, rel_xy], dim=1))
        q_rep = q_grounded.unsqueeze(1).expand(-1, k, -1).reshape(n * k, -1)
        deltas = self.roi_mlp(torch.cat([h.flatten(1), q_rep], dim=-1)).view(n, k, 4)
        return apply_box_deltas(boxes_cxcywh, deltas)

    def _decode_local_masklets(
        self,
        f_crop: torch.Tensor,
        p2_crop: torch.Tensor,
        coarse_logits: torch.Tensor,
        q_grounded: torch.Tensor,
        boxes_cxcywh: torch.Tensor,
    ) -> torch.Tensor:
        n, k, _ = boxes_cxcywh.shape
        m = self.cfg.mask_size
        device = f_crop.device
        dtype = f_crop.dtype

        flat_boxes = boxes_cxcywh.reshape(n * k, 4)
        grids = build_differentiable_box_grid(flat_boxes, mask_size=m, expand=1.0)
        f_rep = f_crop.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(n * k, f_crop.shape[1], f_crop.shape[2], f_crop.shape[3])
        p2_rep = p2_crop.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(n * k, p2_crop.shape[1], p2_crop.shape[2], p2_crop.shape[3])
        c_prob = torch.sigmoid(coarse_logits)
        c_rep = c_prob.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(n * k, 1, c_prob.shape[2], c_prob.shape[3])

        f_c = F.grid_sample(f_rep, grids, mode="bilinear", padding_mode="zeros", align_corners=False)
        p2_c = F.grid_sample(p2_rep, grids, mode="bilinear", padding_mode="zeros", align_corners=False)
        c_c = F.grid_sample(c_rep, grids, mode="bilinear", padding_mode="zeros", align_corners=False)

        lin = torch.linspace(-1.0, 1.0, m, device=device, dtype=dtype)
        ry, rx = torch.meshgrid(lin, lin, indexing="ij")
        rel_xy = torch.stack([rx, ry], dim=0).unsqueeze(0).expand(n * k, -1, -1, -1)

        q_rep = q_grounded.unsqueeze(1).expand(-1, k, -1).reshape(n * k, -1)
        h = self.mask_in(torch.cat([f_c, p2_c, c_c, rel_xy], dim=1))
        h = self.mask_res1(h, cond=q_rep)
        h = self.mask_res2(h, cond=q_rep)
        return self.mask_out(h).view(n, k, m, m)

    def forward_single_crops(
        self,
        crop_x26: torch.Tensor,       # [N, 24, 24, 1152]
        crop_x17: torch.Tensor,       # [N, 24, 24, 1152]
        crop_merged: torch.Tensor,    # [N, 12, 12, 4096]
        crop_rgb: torch.Tensor,       # [N, 3, 384, 384]
        s1_hm_prior: torch.Tensor,    # [N, 1, 48, 48] in [0, 1]
        crop_boxes_xyxy: torch.Tensor,  # [N, 4]
        text_tokens: torch.Tensor,    # [N, L, 4096]
        text_mask: torch.Tensor,      # [N, L]
        *,
        text_tokens_aux: Optional[torch.Tensor] = None,
        gt_local_cxcywh: Optional[torch.Tensor] = None,  # [N, 1, 4]
        run_boxes_and_masks: bool = True,
    ) -> Dict[str, torch.Tensor]:
        """Core per-crop foveal grounding & semantic verification forward (`N` crops)."""
        n, hv, wv, _ = crop_x26.shape
        d = self.cfg.d_model

        # 1. Project visual streams
        v_2d = self.vis_pre_proj(crop_x26) + self.vis_mid_proj(crop_x17)
        vm = self.vis_merged_proj(crop_merged).permute(0, 3, 1, 2)
        if vm.shape[2] != hv or vm.shape[3] != wv:
            vm = F.interpolate(vm, size=(hv, wv), mode="bilinear", align_corners=False)
        v_2d = v_2d + vm.permute(0, 2, 3, 1)

        v_seq = self.vis_in_norm(v_2d.reshape(n, hv * wv, d))
        v_seq = v_seq + make_2d_sincos_pos_embed(hv, wv, d, v_seq.device, v_seq.dtype)

        # Crop geometric conditioning (x1, y1, x2, y2, w, h) — injected into visual tokens & FPN FiLM
        cw = (crop_boxes_xyxy[:, 2] - crop_boxes_xyxy[:, 0]).clamp(min=1e-4)
        ch = (crop_boxes_xyxy[:, 3] - crop_boxes_xyxy[:, 1]).clamp(min=1e-4)
        geom_in = torch.stack(
            [crop_boxes_xyxy[:, 0], crop_boxes_xyxy[:, 1], crop_boxes_xyxy[:, 2], crop_boxes_xyxy[:, 3], cw, ch],
            dim=-1,
        ).to(dtype=v_seq.dtype)
        geom_emb = self.crop_geom_mlp(geom_in)  # [N, d]
        v_seq = v_seq + 0.15 * geom_emb.unsqueeze(1)

        # 2. Text stream
        t_seq = self._encode_text_stream(text_tokens, text_mask, self.text_proj)
        if self.cfg.use_dual_text and text_tokens_aux is not None:
            t_seq = t_seq + self._encode_text_stream(text_tokens_aux, text_mask, self.text_proj_aux)
        t_seq = self.text_in_norm(t_seq) * text_mask.unsqueeze(-1).to(v_seq.dtype)

        # Learned cosine similarity map `[N, 1, hv, wv]`
        q_init = self._masked_text_pool(t_seq, text_mask)
        v_n = F.normalize(self.v_sim_proj(v_seq).float(), dim=-1)
        t_n = F.normalize(self.t_sim_proj(q_init).float(), dim=-1)
        sim_learned = (torch.einsum("bnd,bd->bn", v_n, t_n) * self.sim_logit_scale.exp().clamp(max=50.0)).view(n, 1, hv, wv).to(v_seq.dtype)

        # Parameter-free native Qwen 4096-d cosine similarity map (preserves zero-shot unseen-vocab alignment!)
        raw_t = self._masked_text_pool(text_tokens.float(), text_mask)
        if text_tokens_aux is not None:
            raw_t = 0.5 * F.normalize(raw_t, dim=-1) + 0.5 * F.normalize(
                self._masked_text_pool(text_tokens_aux.float(), text_mask), dim=-1
            )
        raw_t_n = F.normalize(raw_t, dim=-1)  # [N, 4096]
        vm_n = F.normalize(crop_merged.float(), dim=-1)  # [N, 12, 12, 4096]
        sim_native_12 = (torch.einsum("bhwd,bd->bhw", vm_n, raw_t_n) * self.native_sim_scale.clamp(min=1.0, max=30.0)).unsqueeze(1).to(v_seq.dtype)

        # 3. 2-Layer Bidirectional V-L cross-attention
        for layer in self.vl_layers:
            v_seq, t_seq = layer(v_seq, t_seq, text_mask, hv, wv)

        q_grounded = self._masked_text_pool(t_seq, text_mask)
        q_cond = q_grounded + 0.25 * geom_emb
        v_fused = v_seq.transpose(1, 2).reshape(n, d, hv, wv)

        # 4. Crop High-Res RGB Stem (`96x96` P2 & `48x48` P3) + Local FPN (`48x48`)
        p2_crop = self.crop_rgb_stem(crop_rgb)   # [N, 32, 96, 96]
        p3_crop = self.crop_rgb_p3(p2_crop)      # [N, 64, 48, 48]
        hf, wf = p3_crop.shape[2], p3_crop.shape[3]

        v_up = F.interpolate(v_fused, size=(hf, wf), mode="bilinear", align_corners=False)
        sim_l_up = F.interpolate(sim_learned, size=(hf, wf), mode="bilinear", align_corners=False)
        sim_n_up = F.interpolate(sim_native_12, size=(hf, wf), mode="bilinear", align_corners=False)
        s1_p = s1_hm_prior if (s1_hm_prior.shape[2] == hf and s1_hm_prior.shape[3] == wf) else F.interpolate(
            s1_hm_prior, size=(hf, wf), mode="bilinear", align_corners=False
        )

        f_crop = self.fpn_fuse(torch.cat([v_up, sim_l_up, sim_n_up, s1_p.to(v_up.dtype), p3_crop], dim=1))
        f_crop = self.fpn_res1(f_crop, cond=q_cond)
        f_crop = self.fpn_res2(f_crop, cond=q_cond)

        # 5. Dense Local Heads
        hm_logits = self.hm_head(f_crop)
        ltrb_map = F.softplus(self.box_head(f_crop) - 2.0).clamp(max=1.5)
        coarse_logits = self.coarse_mask_head(f_crop)

        # 6. Crop-Level Semantic Presence / Match Verifier
        hm_flat = hm_logits.flatten(1)
        cm_flat = coarse_logits.flatten(1)
        siml_flat = sim_learned.flatten(1)
        simn_flat = sim_native_12.flatten(1)

        hm_max = hm_flat.max(dim=1).values
        hm_top5 = torch.topk(hm_flat, k=min(5, hm_flat.shape[1]), dim=1).values.mean(dim=1)
        hm_lse = torch.logsumexp(hm_flat.float(), dim=1).to(hm_flat.dtype) - math.log(float(hm_flat.shape[1]))
        cm_max = cm_flat.max(dim=1).values
        cm_mean = torch.sigmoid(cm_flat).mean(dim=1)
        siml_max = siml_flat.max(dim=1).values
        siml_top5 = torch.topk(siml_flat, k=min(5, siml_flat.shape[1]), dim=1).values.mean(dim=1)
        simn_max = simn_flat.max(dim=1).values
        simn_mean = simn_flat.mean(dim=1)
        s1_p_max = s1_p.flatten(1).max(dim=1).values.to(hm_flat.dtype)

        peak_stats = torch.stack(
            [hm_max, hm_top5, hm_lse, cm_max, cm_mean, siml_max, siml_top5, simn_max, simn_mean, s1_p_max], dim=-1
        )
        hm_attn = F.softmax(hm_flat, dim=-1)
        f_flat = f_crop.flatten(2)
        v_peak = torch.einsum("bdn,bn->bd", f_flat, hm_attn)
        v_max = f_flat.max(dim=-1).values
        crop_pres_logit = self.crop_pres_head(torch.cat([q_grounded, v_peak, v_max, peak_stats], dim=-1)).squeeze(-1)

        out: Dict[str, torch.Tensor] = {
            "crop_hm_logits": hm_logits,
            "crop_ltrb_map": ltrb_map,
            "crop_coarse_logits": coarse_logits,
            "crop_pres_logit": crop_pres_logit,
            "crop_hm_max": hm_max,
            "crop_siml_max": siml_max,
            "crop_simn_max": simn_max,
        }

        if run_boxes_and_masks:
            s1_local_xyxy, local_peak_logits = self._extract_local_topk(hm_logits, ltrb_map, top_k=2)
            s1_local_cxcywh = xyxy_to_cxcywh(s1_local_xyxy)
            ref_local_cxcywh = self._refine_local_boxes_roi(
                f_crop, p2_crop, coarse_logits, q_grounded, s1_local_cxcywh
            )
            ref_local_xyxy = cxcywh_to_xyxy(ref_local_cxcywh)
            local_m28_logits = self._decode_local_masklets(
                f_crop, p2_crop, coarse_logits, q_grounded, ref_local_cxcywh
            )

            out["local_stage1_xyxy"] = s1_local_xyxy
            out["local_topk_xyxy"] = ref_local_xyxy
            out["local_topk_cxcywh"] = ref_local_cxcywh
            out["local_peak_logits"] = local_peak_logits
            out["local_mask_logits_28"] = local_m28_logits

            if gt_local_cxcywh is not None:
                out["gt_local_mask_logits_28"] = self._decode_local_masklets(
                    f_crop, p2_crop, coarse_logits, q_grounded, gt_local_cxcywh
                )
                noise = torch.empty_like(gt_local_cxcywh)
                noise[..., 0].uniform_(-0.25, 0.25)
                noise[..., 1].uniform_(-0.25, 0.25)
                noise[..., 2].uniform_(-0.25, 0.25)
                noise[..., 3].uniform_(-0.25, 0.25)
                jit = apply_box_deltas(gt_local_cxcywh, noise)
                ref_j = self._refine_local_boxes_roi(f_crop, p2_crop, coarse_logits, q_grounded, jit)
                out["local_roi_jit_xyxy"] = cxcywh_to_xyxy(ref_j)

        return out

    def forward(
        self,
        crop_x26: torch.Tensor,         # [B, K, 24, 24, 1152]
        crop_x17: torch.Tensor,         # [B, K, 24, 24, 1152]
        crop_merged: torch.Tensor,      # [B, K, 12, 12, 4096]
        crop_rgb: torch.Tensor,         # [B, K, 3, 384, 384]
        s1_hm_prior: torch.Tensor,      # [B, K, 1, 48, 48]
        crop_boxes_xyxy: torch.Tensor,  # [B, K, 4]
        s1_peak_logits: torch.Tensor,   # [B, K]
        s1_pres_logit: torch.Tensor,    # [B]
        text_tokens: torch.Tensor,      # [B, L, 4096]
        text_mask: torch.Tensor,        # [B, L]
        *,
        text_tokens_aux: Optional[torch.Tensor] = None,
        gt_local_cxcywh: Optional[torch.Tensor] = None,  # [B, K, 1, 4]
    ) -> Dict[str, torch.Tensor]:
        bsz, k = crop_x26.shape[:2]
        assert k == self.cfg.k_crops, f"Expected fixed k_crops={self.cfg.k_crops}, got {k}"

        # Flatten [B, K, ...] -> [B*K, ...]
        t_rep = text_tokens.unsqueeze(1).expand(-1, k, -1, -1).reshape(bsz * k, text_tokens.shape[1], text_tokens.shape[2])
        tm_rep = text_mask.unsqueeze(1).expand(-1, k, -1).reshape(bsz * k, text_mask.shape[1])
        ta_rep = (
            text_tokens_aux.unsqueeze(1).expand(-1, k, -1, -1).reshape(bsz * k, text_tokens_aux.shape[1], text_tokens_aux.shape[2])
            if text_tokens_aux is not None
            else None
        )
        gt_flat = gt_local_cxcywh.reshape(bsz * k, 1, 4) if gt_local_cxcywh is not None else None

        flat_out = self.forward_single_crops(
            crop_x26.reshape(bsz * k, *crop_x26.shape[2:]),
            crop_x17.reshape(bsz * k, *crop_x17.shape[2:]),
            crop_merged.reshape(bsz * k, *crop_merged.shape[2:]),
            crop_rgb.reshape(bsz * k, *crop_rgb.shape[2:]),
            s1_hm_prior.reshape(bsz * k, *s1_hm_prior.shape[2:]),
            crop_boxes_xyxy.reshape(bsz * k, 4),
            t_rep,
            tm_rep,
            text_tokens_aux=ta_rep,
            gt_local_cxcywh=gt_flat,
            run_boxes_and_masks=True,
        )

        # Unflatten [B*K, ...] -> [B, K, ...]
        crop_pres_logit = flat_out["crop_pres_logit"].view(bsz, k)
        crop_hm_max = flat_out["crop_hm_max"].view(bsz, k)
        crop_siml_max = flat_out["crop_siml_max"].view(bsz, k)
        crop_simn_max = flat_out["crop_simn_max"].view(bsz, k)
        local_topk_xyxy = flat_out["local_topk_xyxy"].view(bsz, k, 2, 4)
        local_peak_logits = flat_out["local_peak_logits"].view(bsz, k, 2)
        local_m28 = flat_out["local_mask_logits_28"].view(bsz, k, 2, self.cfg.mask_size, self.cfg.mask_size)

        # Map crop-local boxes back to full-frame normalized [0, 1] coordinates!
        crop_b_exp = crop_boxes_xyxy.unsqueeze(2).expand(-1, -1, 2, -1)
        global_crop_boxes_xyxy = crop_local_to_global_xyxy(local_topk_xyxy, crop_b_exp)  # [B, K, 2, 4]

        # Crop selection score: combines foveal semantic match + local peak + native sim + Stage-1 peak prior
        # During training, heavily regularize s1_peak_logits (Stage-1 memorized train_fit!) so selection relies on foveal evidence
        s1_pk_in = s1_peak_logits.to(crop_pres_logit.dtype)
        if self.training:
            s1_pk_in = s1_pk_in + torch.randn_like(s1_pk_in) * 1.5
            drop_pk = (torch.rand(bsz, 1, device=s1_pk_in.device) < 0.5).to(s1_pk_in.dtype)
            s1_pk_in = s1_pk_in * (1.0 - drop_pk)
        sel_feats = torch.stack([crop_pres_logit, crop_hm_max, crop_simn_max, s1_pk_in], dim=-1)  # [B, K, 4]
        crop_select_logits = self.crop_select_head(sel_feats).squeeze(-1)  # [B, K]
        crop_select_probs = F.softmax(crop_select_logits, dim=-1)  # [B, K]

        # Differentiable soft-selected top-1 box & masklet (plus exact argmax index for eval)
        top1_per_crop_xyxy = global_crop_boxes_xyxy[:, :, 0, :]  # [B, K, 4]
        top1_per_crop_m28 = local_m28[:, :, 0, :, :]             # [B, K, 28, 28]
        soft_top1_xyxy = (top1_per_crop_xyxy * crop_select_probs.unsqueeze(-1)).sum(dim=1)
        soft_top1_m28 = (top1_per_crop_m28 * crop_select_probs[:, :, None, None]).sum(dim=1)

        # Global calibrated presence fusion (residual blend of Stage-1 & 2-crop foveal verifiers!)
        # During training, heavily jitter/drop Stage-1 logit (Stage-1 memorized train_fit!) so foveal head carries real weight
        max_cp = crop_pres_logit.max(dim=1).values
        min_cp = crop_pres_logit.min(dim=1).values
        lse_cp = torch.logsumexp(crop_pres_logit.float(), dim=1).to(crop_pres_logit.dtype) - math.log(float(k))
        s1_p_c = s1_pres_logit.to(crop_pres_logit.dtype)
        if self.training:
            s1_p_c = s1_p_c + torch.randn_like(s1_p_c) * 2.0
            drop_s1 = (torch.rand(bsz, device=s1_p_c.device) < 0.5).to(s1_p_c.dtype)
            s1_p_c = s1_p_c * (1.0 - drop_s1)
        g_in = torch.stack(
            [
                s1_p_c,
                max_cp,
                lse_cp,
                min_cp,
                crop_hm_max.max(dim=1).values,
                crop_simn_max.max(dim=1).values,
                crop_siml_max.max(dim=1).values,
            ],
            dim=-1,
        )
        final_pres_logit = (
            self.global_pres_skip(torch.stack([s1_p_c, max_cp], dim=-1)).squeeze(-1)
            + self.global_pres_fuse(g_in).squeeze(-1)
        )

        out = {
            **flat_out,
            "crop_pres_logit_bk": crop_pres_logit,
            "crop_select_logits": crop_select_logits,
            "crop_select_probs": crop_select_probs,
            "global_crop_boxes_xyxy": global_crop_boxes_xyxy,      # [B, K, 2, 4]
            "global_top1_per_crop_xyxy": top1_per_crop_xyxy,       # [B, K, 4]
            "top1_per_crop_m28": top1_per_crop_m28,                # [B, K, 28, 28]
            "local_peak_logits_bk": local_peak_logits,             # [B, K, 2]
            "soft_top1_xyxy": soft_top1_xyxy,                      # [B, 4]
            "soft_top1_m28": soft_top1_m28,                        # [B, 28, 28]
            "final_pres_logit": final_pres_logit,                  # [B]
        }
        return out


# ---------------------------------------------------------------------------
# Unified End-to-End Single-Checkpoint Wrapper (For Profiling & Pytest Verification)
# ---------------------------------------------------------------------------


class FullSingleCheckpointFovealGrounder(nn.Module):
    """Complete single-checkpoint differentiable model:
    Stage-1 full-frame `SharedQwenVisionEncoder` -> `QwenMicroGrounder` ->
    2 fixed differentiable RGB crops via `F.grid_sample` -> EXACT SAME `SharedQwenVisionEncoder` ->
    `FovealCropRefinerHead`.
    """

    def __init__(
        self,
        shared_vision: SharedQwenVisionEncoder,
        stage1_head: QwenMicroGrounder,
        foveal_head: FovealCropRefinerHead,
        *,
        stage1_res: int = 640,
        min_sep: float = 0.12,
        min_crop_size: float = 0.35,
        box_expand: float = 1.5,
    ) -> None:
        super().__init__()
        self.shared_vision = shared_vision
        self.stage1_head = stage1_head
        self.foveal_head = foveal_head
        self.stage1_res = stage1_res
        self.min_sep = min_sep
        self.min_crop_size = min_crop_size
        self.box_expand = box_expand

    def forward(
        self,
        rgb_full: torch.Tensor,        # [B, 3, H, W] in [-1, 1]
        text_tokens: torch.Tensor,     # [B, L, 4096]
        text_mask: torch.Tensor,       # [B, L]
        *,
        text_tokens_aux: Optional[torch.Tensor] = None,
    ) -> Dict[str, torch.Tensor]:
        bsz = rgb_full.shape[0]
        k = self.foveal_head.cfg.k_crops
        crop_res = self.foveal_head.cfg.crop_res

        # Stage-1: full image -> shared Qwen3.5 ViT -> coarse proposals
        rgb_s1 = F.interpolate(rgb_full, size=(self.stage1_res, self.stage1_res), mode="bilinear", align_corners=False)
        x26_s1, x17_s1, merged_s1 = self.shared_vision.encode_images(rgb_s1)
        rgb_hr_s1 = F.interpolate(
            rgb_full, size=((self.stage1_res // 16) * 8, (self.stage1_res // 16) * 8), mode="bilinear", align_corners=False
        )
        s1_out = self.stage1_head(
            x26_s1,
            text_tokens,
            text_mask,
            vis_mid=x17_s1,
            vis_merged=merged_s1,
            rgb_hr=rgb_hr_s1.to(x26_s1.dtype),
            text_tokens_aux=text_tokens_aux,
        )

        # Fixed K=2 diverse foveal crop windows
        crop_boxes, s1_crop_boxes, s1_peak_logits, _ = extract_foveal_crop_proposals(
            s1_out["hm_logits"],
            s1_out["ltrb_map"],
            k_crops=k,
            min_sep=self.min_sep,
            min_crop_size=self.min_crop_size,
            box_expand=self.box_expand,
        )

        # Differentiable RGB cropping directly from original high-res RGB via affine grid_sample
        flat_crops = crop_boxes.reshape(bsz * k, 4)
        rgb_grids = build_crop_sampling_grid(flat_crops, out_size=crop_res)
        rgb_rep = rgb_full.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(bsz * k, 3, rgb_full.shape[2], rgb_full.shape[3])
        crop_rgb = F.grid_sample(rgb_rep.float(), rgb_grids.float(), mode="bilinear", padding_mode="border", align_corners=False).to(x26_s1.dtype)

        # Stage-2: re-encode BOTH crops through the EXACT SAME `self.shared_vision`!
        c_x26, c_x17, c_merged = self.shared_vision.encode_images(crop_rgb)

        # Sample Stage-1 heatmap prior onto crop 48x48 grid
        s1_hm_prob = torch.sigmoid(s1_out["hm_logits"].float())
        hm_grids = build_crop_sampling_grid(flat_crops, out_size=crop_res // 8)
        hm_rep = s1_hm_prob.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(bsz * k, 1, s1_hm_prob.shape[2], s1_hm_prob.shape[3])
        s1_hm_prior = F.grid_sample(hm_rep, hm_grids.float(), mode="bilinear", padding_mode="zeros", align_corners=False).to(x26_s1.dtype)

        fov_out = self.foveal_head(
            c_x26.view(bsz, k, *c_x26.shape[1:]),
            c_x17.view(bsz, k, *c_x17.shape[1:]),
            c_merged.view(bsz, k, *c_merged.shape[1:]),
            crop_rgb.view(bsz, k, *crop_rgb.shape[1:]),
            s1_hm_prior.view(bsz, k, *s1_hm_prior.shape[1:]),
            crop_boxes,
            s1_peak_logits,
            s1_out["presence_logit"],
            text_tokens,
            text_mask,
            text_tokens_aux=text_tokens_aux,
        )
        fov_out["crop_boxes_xyxy"] = crop_boxes
        fov_out["s1_pres_logit"] = s1_out["presence_logit"]
        fov_out["s1_topk_boxes_xyxy"] = s1_out["topk_boxes_xyxy"]
        return fov_out


# ---------------------------------------------------------------------------
# Composite Stage-2 Loss (Local Dense Grounding + Crop Selection + Counterfactuals)
# ---------------------------------------------------------------------------


def compute_foveal_loss(
    outputs: Dict[str, torch.Tensor],
    *,
    is_present: torch.Tensor,                        # [B] 0/1
    crop_has_gt: torch.Tensor,                       # [B, K] bool (containment >= 0.65)
    crop_local_boxes_list: List[List[Tuple[float, float, float, float]]],  # len B*K
    crop_gt_local_xyxy: torch.Tensor,                # [B*K, 4]
    crop_gt_m28: torch.Tensor,                       # [B*K, 28, 28]
    crop_gt_m48: torch.Tensor,                       # [B*K, 48, 48]
    is_micro: torch.Tensor,                          # [B] bool
    cf_outputs: Optional[Dict[str, torch.Tensor]] = None,
    cf_pos_crop_logits: Optional[torch.Tensor] = None,
) -> Dict[str, torch.Tensor]:
    bsz, k = crop_has_gt.shape
    device = is_present.device

    hm_logits = outputs["crop_hm_logits"]          # [B*K, 1, 48, 48]
    ltrb_map = outputs["crop_ltrb_map"]            # [B*K, 4, 48, 48]
    coarse_logits = outputs["crop_coarse_logits"]  # [B*K, 1, 48, 48]
    crop_pres = outputs["crop_pres_logit"]         # [B*K]
    final_pres = outputs["final_pres_logit"]       # [B]

    bk, _, hf, wf = hm_logits.shape
    crop_pos_flat = crop_has_gt.reshape(bk)
    crop_neg_flat = ~crop_pos_flat
    is_micro_flat = is_micro.unsqueeze(1).expand(-1, k).reshape(bk)

    # 1. Local Dense Heatmap Focal Loss + Negative Crop Max-Peak Suppression
    hm_target, box_target_xyxy, pos_mask, pos_weight = build_anisotropic_gaussian_targets(
        crop_local_boxes_list, hf, wf, device
    )
    loss_hm = centernet_focal_loss(hm_logits, hm_target)
    if crop_neg_flat.any():
        neg_max_hm = hm_logits[crop_neg_flat].flatten(1).max(dim=1).values
        loss_neg_peak = F.softplus(neg_max_hm.float() + 1.5).mean()
    else:
        loss_neg_peak = hm_logits.new_zeros(())

    # 2. Local Dense FCOS GIoU + L1 Box Loss
    if pos_mask.any():
        ys = (torch.arange(hf, device=device, dtype=torch.float32) + 0.5) / float(hf)
        xs = (torch.arange(wf, device=device, dtype=torch.float32) + 0.5) / float(wf)
        gy, gx = torch.meshgrid(ys, xs, indexing="ij")
        ltrb_f = ltrb_map.float()
        pred_xyxy = torch.stack(
            [
                (gx[None] - ltrb_f[:, 0]).clamp(0.0, 1.0),
                (gy[None] - ltrb_f[:, 1]).clamp(0.0, 1.0),
                (gx[None] + ltrb_f[:, 2]).clamp(0.0, 1.0),
                (gy[None] + ltrb_f[:, 3]).clamp(0.0, 1.0),
            ],
            dim=-1,
        )
        gt_xyxy = box_target_xyxy.permute(0, 2, 3, 1)
        row_scale = torch.where(is_micro_flat.view(bk, 1, 1), 1.5, 1.0)
        w_eff = (pos_weight * row_scale)[pos_mask]
        w_sum = w_eff.sum().clamp(min=1e-6)
        _, giou = box_iou_and_giou(pred_xyxy[pos_mask], gt_xyxy[pos_mask])
        loss_giou = ((1.0 - giou) * w_eff).sum() / w_sum
        loss_l1 = (F.l1_loss(pred_xyxy[pos_mask], gt_xyxy[pos_mask], reduction="none").sum(dim=-1) * w_eff).sum() / w_sum
        loss_box = 2.0 * loss_giou + 5.0 * loss_l1
    else:
        loss_box = hm_logits.new_zeros(())

    # 2b. Local Cascade RoI Box Refiner Loss (on jittered GT + local Stage-1 Top-1)
    if crop_pos_flat.any() and "local_roi_jit_xyxy" in outputs:
        ref_j = outputs["local_roi_jit_xyxy"][crop_pos_flat, 0].float()
        gt_p = crop_gt_local_xyxy[crop_pos_flat].float()
        _, giou_r = box_iou_and_giou(ref_j, gt_p)
        loss_roi = 2.0 * (1.0 - giou_r).mean() + 5.0 * F.l1_loss(ref_j, gt_p, reduction="mean")
        s1_t1 = outputs["local_stage1_xyxy"][crop_pos_flat, 0].float().detach()
        iou_s1, _ = box_iou_and_giou(s1_t1, gt_p)
        good_s1 = iou_s1 >= 0.20
        if good_s1.any():
            ref_s1 = outputs["local_topk_xyxy"][crop_pos_flat, 0][good_s1].float()
            _, giou_s1r = box_iou_and_giou(ref_s1, gt_p[good_s1])
            loss_roi = loss_roi + 1.0 * (1.0 - giou_s1r).mean() + 2.5 * F.l1_loss(ref_s1, gt_p[good_s1], reduction="mean")
    else:
        loss_roi = hm_logits.new_zeros(())

    # 3. Local Coarse Mask (48x48) & Box-Canonical 28x28 Eroded Masklet Loss
    c_f = coarse_logits.squeeze(1).float()
    loss_coarse_bce = F.binary_cross_entropy_with_logits(c_f, crop_gt_m48.float(), reduction="mean")
    if crop_pos_flat.any():
        p_c = torch.sigmoid(c_f[crop_pos_flat])
        t_c = crop_gt_m48[crop_pos_flat].float()
        inter = (p_c * t_c).sum(dim=(1, 2))
        denom = p_c.sum(dim=(1, 2)) + t_c.sum(dim=(1, 2))
        loss_coarse_dice = (1.0 - (2.0 * inter + 1.0) / (denom + 1.0)).mean()
        loss_m28 = dice_bce_mask_loss(outputs["gt_local_mask_logits_28"][crop_pos_flat, 0], crop_gt_m28[crop_pos_flat])
    else:
        loss_coarse_dice = hm_logits.new_zeros(())
        loss_m28 = hm_logits.new_zeros(())
    loss_coarse = loss_coarse_bce + loss_coarse_dice

    # 4. Crop-Level Semantic Presence BCE + Pairwise Margin Loss
    cp_f = crop_pres.float()
    cp_tgt = crop_pos_flat.float()
    cp_w = torch.where(crop_neg_flat, 1.4, 1.0)
    loss_cp_bce = (F.binary_cross_entropy_with_logits(cp_f, cp_tgt, reduction="none") * cp_w).mean()
    loss_cp_reg = 0.004 * cp_f.square().mean()
    if crop_pos_flat.any() and crop_neg_flat.any():
        diff_cp = cp_f[crop_neg_flat][:, None] - cp_f[crop_pos_flat][None, :] + 1.5
        loss_cp_rank = F.softplus(diff_cp).mean()
    else:
        loss_cp_rank = hm_logits.new_zeros(())
    loss_crop_pres = loss_cp_bce + 0.5 * loss_cp_rank + loss_cp_reg

    # 5. Crop Selection Loss (on positive rows where exactly one of the 2 crops contains GT!)
    one_pos = (crop_has_gt.sum(dim=1) == 1) & (is_present > 0.5)
    if one_pos.any():
        sel_logits = outputs["crop_select_logits"][one_pos].float()
        sel_tgt = crop_has_gt[one_pos].long().argmax(dim=1)
        loss_select = F.cross_entropy(sel_logits, sel_tgt)
    else:
        loss_select = hm_logits.new_zeros(())

    # 6. Global Frame-Level Calibrated Presence Loss (sharpened for <=5% FPR!)
    fp_f = final_pres.float()
    pos_rows = is_present > 0.5
    emp_rows = ~pos_rows
    fp_w = torch.where(emp_rows, 1.6, 1.0)
    loss_gp_bce = (F.binary_cross_entropy_with_logits(fp_f, is_present.float(), reduction="none") * fp_w).mean()
    loss_gp_reg = 0.004 * fp_f.square().mean()
    if pos_rows.any() and emp_rows.any():
        diff_gp = fp_f[emp_rows][:, None] - fp_f[pos_rows][None, :] + 1.5
        loss_gp_rank = F.softplus(diff_gp).mean()
    else:
        loss_gp_rank = hm_logits.new_zeros(())
    loss_global_pres = loss_gp_bce + 0.5 * loss_gp_rank + loss_gp_reg

    # 7. HARD SEMANTIC COUNTERFACTUAL NEGATIVE LOSS (Same high-res crop paired with wrong query!)
    if cf_outputs is not None:
        cf_pres = cf_outputs["crop_pres_logit"].float()
        cf_hm_max = cf_outputs["crop_hm_logits"].flatten(1).max(dim=1).values.float()
        loss_cf_bce = F.binary_cross_entropy_with_logits(cf_pres, torch.zeros_like(cf_pres))
        loss_cf_hm = F.softplus(cf_hm_max + 1.5).mean()
        if cf_pos_crop_logits is not None:
            # Paired contrastive margin: exact same crop MUST score higher for true query than counterfactual query!
            loss_cf_pair = F.softplus(cf_pres - cf_pos_crop_logits.float() + 2.0).mean()
        else:
            loss_cf_pair = hm_logits.new_zeros(())
        loss_cf = loss_cf_bce + 0.75 * loss_cf_pair + 0.5 * loss_cf_hm
    else:
        loss_cf = hm_logits.new_zeros(())

    total = (
        1.2 * loss_hm
        + 0.5 * loss_neg_peak
        + 1.5 * loss_box
        + 1.0 * loss_roi
        + 1.0 * loss_coarse
        + 1.5 * loss_m28
        + 1.5 * loss_crop_pres
        + 1.0 * loss_select
        + 2.0 * loss_global_pres
        + 1.5 * loss_cf
    )
    return {
        "loss": total,
        "loss_hm": loss_hm,
        "loss_box": loss_box,
        "loss_roi": loss_roi,
        "loss_m28": loss_m28,
        "loss_crop_pres": loss_crop_pres,
        "loss_select": loss_select,
        "loss_global_pres": loss_global_pres,
        "loss_cf": loss_cf,
    }
