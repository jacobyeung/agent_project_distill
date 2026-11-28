#!/usr/bin/env python3
"""Train, Calibrate (`thresh_calib`), Evaluate (`eval_dev`), and Profile `QwenMicroGrounder`.

Strict Zero-Leak Room-Disjoint Protocol:
  - `train_fit` (172 rooms, 5,831 rows): training ONLY.
  - `thresh_calib` (20 rooms, 606 rows, 197 empty): checkpoint selection & `<=4.5%` FPR
    threshold `tau` calibration ONLY.
  - `eval_dev` (22 completely unseen rooms, 733 rows: 293 micro_<1pct, 220 empty,
    133 small_1_5pct, 87 regular_>5pct): single-shot final evaluation AFTER training!
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

ROOT = Path("/scratch/jjyeung/orch_home_distill")
WORK = ROOT / "work_qwen_micro_grounder"
CACHE_DIR = WORK / "cache"
STAGE1B_DIR = ROOT / "stage1b_mask_targets"

for p in (str(ROOT), str(WORK), str(ROOT / "work_c2_mask_targets")):
    if p not in sys.path:
        sys.path.insert(0, p)

from model import (  # noqa: E402
    LoRALinear,
    QwenMergerAdapter,
    QwenMicroGrounder,
    QwenMicroGrounderConfig,
    box_iou_and_giou,
    build_differentiable_box_grid,
    compute_micro_grounder_loss,
    cxcywh_to_xyxy,
)


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    with open(path, "r") as f:
        return [json.loads(line) for line in f if line.strip()]


def box_1000_to_xyxy(box_1000: List[int]) -> Tuple[float, float, float, float]:
    y1, x1, y2, x2 = [float(v) / 1000.0 for v in box_1000]
    x1 = max(0.0, min(1.0, x1))
    y1 = max(0.0, min(1.0, y1))
    x2 = max(x1 + 1e-4, min(1.0, x2))
    y2 = max(y1 + 1e-4, min(1.0, y2))
    return (x1, y1, x2, y2)


def compute_auroc(scores: np.ndarray, labels: np.ndarray) -> float:
    pos = scores[labels == 1]
    neg = scores[labels == 0]
    if len(pos) == 0 or len(neg) == 0:
        return 0.5
    # Exact Mann-Whitney U via rank sum (handles ties cleanly)
    order = np.argsort(scores, kind="mergesort")
    s_sorted = scores[order]
    l_sorted = labels[order]
    n = len(scores)
    ranks = np.empty(n, dtype=np.float64)
    i = 0
    while i < n:
        j = i
        while j + 1 < n and s_sorted[j + 1] == s_sorted[i]:
            j += 1
        avg_r = 0.5 * (i + j) + 1.0
        ranks[i : j + 1] = avg_r
        i = j + 1
    r_pos = ranks[l_sorted == 1].sum()
    n_pos = float(len(pos))
    n_neg = float(len(neg))
    return float((r_pos - n_pos * (n_pos + 1.0) / 2.0) / (n_pos * n_neg))


def calibrate_threshold_for_fpr(scores: np.ndarray, labels: np.ndarray, target_fpr: float = 0.045) -> Tuple[float, float, float]:
    """Find smallest threshold `tau` on `thresh_calib` achieving `FPR <= target_fpr`."""
    neg = np.sort(scores[labels == 0])
    pos = scores[labels == 1]
    if len(neg) == 0:
        return 0.5, 0.0, 0.0
    max_fp = int(math.floor(target_fpr * len(neg)))
    if max_fp <= 0:
        tau = float(neg[-1]) + 1e-6
    elif max_fp >= len(neg):
        tau = float(neg[0]) - 1e-6
    else:
        # Score strictly above the (len(neg) - max_fp - 1)-th negative gives <= max_fp false positives
        idx = len(neg) - max_fp - 1
        tau = float(0.5 * (neg[idx] + neg[idx + 1])) if idx + 1 < len(neg) else float(neg[idx]) + 1e-6
    actual_fpr = float((neg >= tau).mean())
    actual_tpr = float((pos >= tau).mean()) if len(pos) > 0 else 0.0
    return tau, actual_fpr, actual_tpr


def project_mask28_to_canvas(mask_28: torch.Tensor, box_xyxy: Tuple[float, float, float, float], size: int = 112) -> torch.Tensor:
    """Project a `[28, 28]` box-canonical mask onto a `[size, size]` full-frame canvas via inverse affine grid."""
    x1, y1, x2, y2 = box_xyxy
    bw = max(1e-4, x2 - x1)
    bh = max(1e-4, y2 - y1)
    ys = (torch.arange(size, dtype=torch.float32) + 0.5) / float(size)
    xs = (torch.arange(size, dtype=torch.float32) + 0.5) / float(size)
    gy, gx = torch.meshgrid(ys, xs, indexing="ij")
    # Map canvas (gx, gy) in [x1, x2] x [y1, y2] -> [-1, 1] inside box
    u = ((gx - x1) / bw) * 2.0 - 1.0
    v = ((gy - y1) / bh) * 2.0 - 1.0
    grid = torch.stack([u, v], dim=-1).unsqueeze(0)  # [1, S, S, 2]
    src = mask_28.float()[None, None]
    out = F.grid_sample(src, grid, mode="bilinear", padding_mode="zeros", align_corners=False)
    return out[0, 0]


# ---------------------------------------------------------------------------
# Optional Live Last-2-ViT-Block LoRA Adapter (from cached `vis_640_x24.npy`)
# ---------------------------------------------------------------------------


class QwenLast2BlocksLoRA(nn.Module):
    """Runs `m544` `Qwen3_5VisionModel` `blocks.25`, `blocks.26`, and `merger.norm` LIVE
    from cached `x24` (`[B, H2, W2, 1152]`), with rank-r LoRA on `qkv`, `proj`, `linear_fc1`, `linear_fc2`!
    Mathematically identical at step 0 (`lora_b=0`) to frozen `x26norm`!
    """

    def __init__(self, tail_sd: Dict[str, Any], h2: int, w2: int, lora_rank: int = 16) -> None:
        super().__init__()
        from transformers.models.qwen3_5.modeling_qwen3_5 import (
            Qwen3_5VisionBlock,
            Qwen3_5VisionConfig,
            Qwen3_5VisionRotaryEmbedding,
            get_vision_cu_seqlens,
            get_vision_position_ids,
        )

        vcfg = Qwen3_5VisionConfig(**tail_sd["vision_config"])
        vcfg._attn_implementation = "sdpa"
        self.h2 = h2
        self.w2 = w2
        self.hm = h2 // 2
        self.wm = w2 // 2

        self.block25 = Qwen3_5VisionBlock(vcfg)
        self.block26 = Qwen3_5VisionBlock(vcfg)
        self.block25.load_state_dict(tail_sd["block25"], strict=True)
        self.block26.load_state_dict(tail_sd["block26"], strict=True)

        self.merger_norm = nn.LayerNorm(vcfg.hidden_size, eps=1e-6)
        self.merger_norm.weight.data.copy_(tail_sd["merger"]["norm.weight"])
        self.merger_norm.bias.data.copy_(tail_sd["merger"]["norm.bias"])

        for p in self.parameters():
            p.requires_grad_(False)

        # Attach rank-r LoRA to attention & MLP linears in blocks 25 & 26
        for blk in (self.block25, self.block26):
            blk.attn.qkv = LoRALinear(blk.attn.qkv, rank=lora_rank, alpha=lora_rank * 2.0)
            blk.attn.proj = LoRALinear(blk.attn.proj, rank=lora_rank, alpha=lora_rank * 2.0)
            blk.mlp.linear_fc1 = LoRALinear(blk.mlp.linear_fc1, rank=lora_rank, alpha=lora_rank * 2.0)
            blk.mlp.linear_fc2 = LoRALinear(blk.mlp.linear_fc2, rank=lora_rank, alpha=lora_rank * 2.0)

        head_dim = vcfg.hidden_size // vcfg.num_heads
        rot = Qwen3_5VisionRotaryEmbedding(head_dim // 2)
        g1 = torch.tensor([[1, h2, w2]], dtype=torch.long)
        pids = get_vision_position_ids(g1, vcfg.spatial_merge_size, kwargs={})
        rpe = rot(pids).reshape(h2 * w2, -1)
        emb = torch.cat((rpe, rpe), dim=-1)
        self.register_buffer("cos_single", emb.cos(), persistent=False)
        self.register_buffer("sin_single", emb.sin(), persistent=False)

    def forward(self, x24_grid: torch.Tensor) -> torch.Tensor:
        """`x24_grid`: `[B, H2, W2, 1152]` -> `x26norm`: `[B, H2, W2, 1152]`."""
        bsz, h2, w2, dim = x24_grid.shape
        hm, wm = h2 // 2, w2 // 2
        # Shuffle to Qwen3_5VisionModel 2x2 merge-block token order
        hs = x24_grid.view(bsz, hm, 2, wm, 2, dim).permute(0, 1, 3, 2, 4, 5).contiguous().view(bsz * h2 * w2, dim)
        seq_len = h2 * w2
        cu = torch.arange(0, (bsz + 1) * seq_len, seq_len, device=hs.device, dtype=torch.int32)
        cos = self.cos_single.repeat(bsz, 1).to(dtype=hs.dtype)
        sin = self.sin_single.repeat(bsz, 1).to(dtype=hs.dtype)
        pos_emb = (cos, sin)
        hs = self.block25(hs, cu_seqlens=cu, position_embeddings=pos_emb)
        hs = self.block26(hs, cu_seqlens=cu, position_embeddings=pos_emb)
        hs = self.merger_norm(hs)
        return hs.view(bsz, hm, wm, 2, 2, dim).permute(0, 1, 3, 2, 4, 5).contiguous().view(bsz, h2, w2, dim)


# ---------------------------------------------------------------------------
# Data Store (Fast RAM + NVMe Memmap)
# ---------------------------------------------------------------------------


class CachedStage1BDataset:
    def __init__(self, res: int, text_layer: str, load_x24: bool = False) -> None:
        self.res = res
        self.h2 = res // 16
        self.w2 = res // 16
        self.text_layer = text_layer

        with open(CACHE_DIR / "meta.json", "r") as f:
            self.meta = json.load(f)

        self.img_to_idx = {p: i for i, p in enumerate(self.meta["unique_images"])}
        self.fit_rooms = set(self.meta["train_fit_rooms"])
        self.calib_rooms = set(self.meta["thresh_calib_rooms"])
        self.eval_rooms = set(self.meta["eval_dev_rooms"])

        # Memory-map visual caches (zero RAM pressure)
        self.x26norm = np.load(str(CACHE_DIR / f"vis_{res}_x26norm.npy"), mmap_mode="r")
        self.x17 = np.load(str(CACHE_DIR / f"vis_{res}_x17.npy"), mmap_mode="r")
        self.x24 = np.load(str(CACHE_DIR / f"vis_{res}_x24.npy"), mmap_mode="r") if load_x24 else None
        self.rgb_384 = np.load(str(CACHE_DIR / "rgb_384.npy"), mmap_mode="r")

        # Load native Qwen3.5 text cache (`L0`, `L4`, `L8`)
        self.text_cache: Dict[str, Dict[str, torch.Tensor]] = torch.load(
            CACHE_DIR / "text_qwen_cache.pt", map_location="cpu", weights_only=True
        )

        # Load manifest rows + preload all compact uint8 masks into RAM (~12 MB total)
        train_rows = load_jsonl(STAGE1B_DIR / "manifest_train.jsonl")
        dev_rows = load_jsonl(STAGE1B_DIR / "manifest_train_dev.jsonl")
        all_rows = train_rows + dev_rows

        npz_cache: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
        self.masks_28: List[np.ndarray] = []
        self.masks_56: List[np.ndarray] = []

        self.splits: Dict[str, List[int]] = {"train_fit": [], "thresh_calib": [], "eval_dev": []}
        self.rows: List[Dict[str, Any]] = []
        # Map (split, image_idx, query_text) -> list of ALL positive boxes_xyxy (prevents multi-instance conflict!)
        self.multi_boxes: Dict[Tuple[str, int, str], List[Tuple[float, float, float, float]]] = defaultdict(list)

        for idx, r in enumerate(all_rows):
            img_idx = self.img_to_idx[r["image_path"]]
            r["img_idx"] = img_idx
            if r["room_id"] in self.fit_rooms:
                sp = "train_fit"
            elif r["room_id"] in self.calib_rooms:
                sp = "thresh_calib"
            elif r["room_id"] in self.eval_rooms:
                sp = "eval_dev"
            else:
                raise RuntimeError(f"Unknown room {r['room_id']}")
            r["probe_split"] = sp
            self.splits[sp].append(idx)

            if r["is_present"] == 1:
                xyxy = box_1000_to_xyxy(r["box_1000"])
                r["box_xyxy"] = xyxy
                self.multi_boxes[(sp, img_idx, r["query_text"])].append(xyxy)
            else:
                r["box_xyxy"] = None

            npz_p = r["mask_28x28_npz"]
            if npz_p not in npz_cache:
                d = np.load(npz_p)
                npz_cache[npz_p] = (d["mask_28x28"], d["mask_56x56"])
            m28_arr, m56_arr = npz_cache[npz_p]
            mi = int(r["mask_npz_index"])
            self.masks_28.append(m28_arr[mi])
            self.masks_56.append(m56_arr[mi])
            self.rows.append(r)

        self.fit_queries = set(self.rows[i]["query_text"] for i in self.splits["train_fit"])

    def fetch_batch(
        self,
        indices: List[int],
        device: torch.device,
        *,
        hflip: bool = False,
        use_x24: bool = False,
    ) -> Dict[str, Any]:
        bsz = len(indices)
        img_idxs = [self.rows[i]["img_idx"] for i in indices]

        x26 = torch.from_numpy(np.array(self.x26norm[img_idxs], copy=True))  # [B, H2, W2, 1152] fp16
        x17 = torch.from_numpy(np.array(self.x17[img_idxs], copy=True))
        x24 = torch.from_numpy(np.array(self.x24[img_idxs], copy=True)) if (use_x24 and self.x24 is not None) else None

        rgb = torch.from_numpy(np.array(self.rgb_384[img_idxs], copy=True)).float() / 127.5 - 1.0  # [B, 3, 384, 384]
        target_hr = self.h2 * 8
        if rgb.shape[2] != target_hr:
            rgb = F.interpolate(rgb, size=(target_hr, target_hr), mode="bilinear", align_corners=False)

        m28 = torch.from_numpy(np.stack([self.masks_28[i] for i in indices], axis=0)).float() / 255.0
        m56 = torch.from_numpy(np.stack([self.masks_56[i] for i in indices], axis=0)).float() / 255.0

        is_present = torch.tensor([float(self.rows[i]["is_present"]) for i in indices], dtype=torch.float32)
        is_micro = torch.tensor([self.rows[i]["area_bucket"] == "micro_<1pct" for i in indices], dtype=torch.bool)

        # Build boxes list & teacher-forced GT boxes_cxcywh + gt_boxes_xyxy
        boxes_xyxy_list: List[List[Tuple[float, float, float, float]]] = []
        gt_cxcywh = torch.zeros((bsz, 1, 4), dtype=torch.float32)
        gt_cxcywh[:, 0, :] = torch.tensor([0.5, 0.5, 0.1, 0.1])
        gt_xyxy_t = torch.zeros((bsz, 4), dtype=torch.float32)
        gt_xyxy_t[:, :] = torch.tensor([0.45, 0.45, 0.55, 0.55])

        for bi, row_idx in enumerate(indices):
            r = self.rows[row_idx]
            do_flip = hflip and (random.random() < 0.5) and ("left" not in r["query_text"].lower()) and ("right" not in r["query_text"].lower())
            if do_flip:
                x26[bi] = x26[bi].flip(1)
                x17[bi] = x17[bi].flip(1)
                rgb[bi] = rgb[bi].flip(2)
                m28[bi] = m28[bi].flip(1)
                m56[bi] = m56[bi].flip(1)

            if r["is_present"] == 1:
                sp = r["probe_split"]
                all_b = self.multi_boxes[(sp, r["img_idx"], r["query_text"])]
                if do_flip:
                    all_b = [(1.0 - x2, y1, 1.0 - x1, y2) for (x1, y1, x2, y2) in all_b]
                    x1, y1, x2, y2 = r["box_xyxy"]
                    bx = (1.0 - x2, y1, 1.0 - x1, y2)
                else:
                    bx = r["box_xyxy"]
                boxes_xyxy_list.append(list(all_b))
                cx = 0.5 * (bx[0] + bx[2])
                cy = 0.5 * (bx[1] + bx[3])
                bw = max(1e-4, bx[2] - bx[0])
                bh = max(1e-4, bx[3] - bx[1])
                gt_cxcywh[bi, 0] = torch.tensor([cx, cy, bw, bh])
                gt_xyxy_t[bi] = torch.tensor(bx, dtype=torch.float32)
            else:
                boxes_xyxy_list.append([])

        # Pad native Qwen3.5 text token sequences (P0.5)
        q_strs = [self.rows[i]["query_text"] for i in indices]
        dual = "+" in self.text_layer
        if dual:
            la, lb = self.text_layer.split("+")
            seqs_a = [self.text_cache[q][la] for q in q_strs]
            seqs_b = [self.text_cache[q][lb] for q in q_strs]
        else:
            seqs_a = [self.text_cache[q][self.text_layer] for q in q_strs]
            seqs_b = None

        max_l = max(s.shape[0] for s in seqs_a)
        text_tok = torch.zeros((bsz, max_l, 4096), dtype=torch.float16)
        text_tok_aux = torch.zeros((bsz, max_l, 4096), dtype=torch.float16) if dual else None
        text_mask = torch.zeros((bsz, max_l), dtype=torch.bool)
        for bi, sa in enumerate(seqs_a):
            l = sa.shape[0]
            text_tok[bi, :l] = sa
            text_mask[bi, :l] = True
            if dual and seqs_b is not None:
                text_tok_aux[bi, :l] = seqs_b[bi]

        batch: Dict[str, Any] = {
            "x26": x26.to(device=device, dtype=torch.bfloat16, non_blocking=True),
            "x17": x17.to(device=device, dtype=torch.bfloat16, non_blocking=True),
            "rgb": rgb.to(device=device, dtype=torch.bfloat16, non_blocking=True),
            "text_tok": text_tok.to(device=device, dtype=torch.bfloat16, non_blocking=True),
            "text_tok_aux": text_tok_aux.to(device=device, dtype=torch.bfloat16, non_blocking=True) if dual else None,
            "text_mask": text_mask.to(device=device, non_blocking=True),
            "is_present": is_present.to(device=device, non_blocking=True),
            "is_micro": is_micro.to(device=device, non_blocking=True),
            "gt_cxcywh": gt_cxcywh.to(device=device, dtype=torch.bfloat16, non_blocking=True),
            "gt_xyxy": gt_xyxy_t.to(device=device, non_blocking=True),
            "m28": m28.to(device=device, non_blocking=True),
            "m56": m56.to(device=device, non_blocking=True),
            "boxes_xyxy_list": boxes_xyxy_list,
            "indices": indices,
        }
        if x24 is not None:
            batch["x24"] = x24.to(device=device, dtype=torch.bfloat16, non_blocking=True)
        return batch


# ---------------------------------------------------------------------------
# Forward Wrapper & Full Evaluation
# ---------------------------------------------------------------------------


def forward_step(
    model: QwenMicroGrounder,
    merger: Optional[QwenMergerAdapter],
    last2_lora: Optional[QwenLast2BlocksLoRA],
    batch: Dict[str, Any],
    *,
    pass_gt_boxes: bool = True,
) -> Dict[str, torch.Tensor]:
    x26 = last2_lora(batch["x24"]) if last2_lora is not None else batch["x26"]
    vis_merged = None
    if model.use_merged and merger is not None:
        if model.cfg.feature_mode == "premerge_dense_merger":
            vis_merged = merger.forward_dense_premerge(x26)
        else:
            vis_merged = merger.forward_postmerge(x26)

    return model(
        None if model.is_postmerge_only else x26,
        batch["text_tok"],
        batch["text_mask"],
        vis_mid=None if model.is_postmerge_only else batch["x17"],
        vis_merged=vis_merged,
        rgb_hr=batch["rgb"] if model.use_rgb else None,
        text_tokens_aux=batch["text_tok_aux"],
        gt_boxes_cxcywh=batch["gt_cxcywh"] if pass_gt_boxes else None,
    )


@torch.no_grad()
def evaluate_split(
    model: QwenMicroGrounder,
    merger: Optional[QwenMergerAdapter],
    last2_lora: Optional[QwenLast2BlocksLoRA],
    ds: CachedStage1BDataset,
    split_name: str,
    device: torch.device,
    *,
    tau: Optional[float] = None,
    score_key: str = "p_present",
    batch_size: int = 16,
    compute_masks: bool = True,
) -> Dict[str, Any]:
    model.eval()
    if merger is not None:
        merger.eval()
    if last2_lora is not None:
        last2_lora.eval()

    indices = ds.splits[split_name]
    records: List[Dict[str, Any]] = []

    for start in range(0, len(indices), batch_size):
        sub = indices[start : start + batch_size]
        batch = ds.fetch_batch(sub, device, hflip=False, use_x24=(last2_lora is not None))
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            out = forward_step(model, merger, last2_lora, batch, pass_gt_boxes=compute_masks)

        p_pres = torch.sigmoid(out["presence_logit"].float()).cpu().numpy()
        top_boxes = out["topk_boxes_xyxy"].float().cpu()  # [B, K, 4]
        top_scores = out["topk_peak_scores"].float().cpu().numpy()  # [B, K]
        top_m28 = torch.sigmoid(out["topk_mask_logits_28"].float()).cpu()  # [B, K, 28, 28]
        gt_m28_pred = torch.sigmoid(out["gt_mask_logits_28"].float()).cpu() if (compute_masks and "gt_mask_logits_28" in out) else None

        for bi, row_idx in enumerate(sub):
            r = ds.rows[row_idx]
            pp = float(p_pres[bi])
            pk = float(top_scores[bi, 0])
            pj = pp * pk
            rec: Dict[str, Any] = {
                "row_idx": row_idx,
                "is_present": int(r["is_present"]),
                "area_bucket": r["area_bucket"],
                "unseen_query": r["query_text"] not in ds.fit_queries,
                "p_present": pp,
                "p_peak": pk,
                "p_joint": pj,
            }
            if r["is_present"] == 1:
                gt_xyxy = torch.tensor(r["box_xyxy"], dtype=torch.float32)
                # Compute IoU against GT box (and multi-instance boxes if any; strict primary GT box is first!)
                p_b = top_boxes[bi]  # [K, 4]
                ious, _ = box_iou_and_giou(p_b, gt_xyxy.unsqueeze(0).expand_as(p_b))
                rec["top1_iou"] = float(ious[0].item())
                rec["top5_iou"] = float(ious.max().item())

                if compute_masks:
                    gt_m = torch.from_numpy(ds.masks_28[row_idx]).float() / 255.0
                    gt_bin = gt_m >= 0.5
                    # 1. Honest end-to-end full-frame projected mask Dice/IoU using PREDICTED Top-1 box
                    pred_canvas = project_mask28_to_canvas(top_m28[bi, 0], tuple(p_b[0].tolist()), size=112) >= 0.5
                    gt_canvas = project_mask28_to_canvas(gt_m, r["box_xyxy"], size=112) >= 0.5
                    inter_e2e = float((pred_canvas & gt_canvas).sum().item())
                    union_e2e = float((pred_canvas | gt_canvas).sum().item())
                    sum_e2e = float(pred_canvas.sum().item() + gt_canvas.sum().item())
                    rec["e2e_mask_iou"] = inter_e2e / union_e2e if union_e2e > 0 else 0.0
                    rec["e2e_mask_dice"] = (2.0 * inter_e2e) / sum_e2e if sum_e2e > 0 else 0.0

                    # 2. Oracle-box 28x28 eroded masklet head quality (isolated from box error)
                    if gt_m28_pred is not None:
                        pm_bin = gt_m28_pred[bi, 0] >= 0.5
                        inter_o = float((pm_bin & gt_bin).sum().item())
                        union_o = float((pm_bin | gt_bin).sum().item())
                        sum_o = float(pm_bin.sum().item() + gt_bin.sum().item())
                        rec["oracle_m28_iou"] = inter_o / union_o if union_o > 0 else 0.0
                        rec["oracle_m28_dice"] = (2.0 * inter_o) / sum_o if sum_o > 0 else 0.0
            records.append(rec)

    labels = np.array([r["is_present"] for r in records], dtype=np.int32)
    s_pres = np.array([r["p_present"] for r in records], dtype=np.float64)
    s_joint = np.array([r["p_joint"] for r in records], dtype=np.float64)
    s_peak = np.array([r["p_peak"] for r in records], dtype=np.float64)

    auroc_pres = compute_auroc(s_pres, labels)
    auroc_joint = compute_auroc(s_joint, labels)
    auroc_peak = compute_auroc(s_peak, labels)

    # Calibrate if tau is None (on thresh_calib), otherwise apply fixed tau
    if tau is None:
        tau_p, fpr_p, tpr_p = calibrate_threshold_for_fpr(s_pres, labels, target_fpr=0.020)
        tau_j, fpr_j, tpr_j = calibrate_threshold_for_fpr(s_joint, labels, target_fpr=0.020)
        if tpr_j > tpr_p + 1e-4:
            score_key, tau = "p_joint", tau_j
        else:
            score_key, tau = "p_present", tau_p

    scores_used = np.array([r[score_key] for r in records], dtype=np.float64)
    neg_mask = labels == 0
    pos_mask = labels == 1
    empty_fpr = float((scores_used[neg_mask] >= tau).mean())
    pos_tpr = float((scores_used[pos_mask] >= tau).mean())
    tp_cnt = int((scores_used[pos_mask] >= tau).sum())
    fp_cnt = int((scores_used[neg_mask] >= tau).sum())
    precision = float(tp_cnt / max(1, tp_cnt + fp_cnt))

    # Also compute exact 5.0% FPR reference TPR (for direct comparison vs SAM3 C2's 5.0% FPR 60.62% TPR)
    _, _, tpr_at_5pct_pres = calibrate_threshold_for_fpr(s_pres, labels, target_fpr=0.05)
    _, _, tpr_at_5pct_joint = calibrate_threshold_for_fpr(s_joint, labels, target_fpr=0.05)

    def summarize_bucket(sub_recs: List[Dict[str, Any]]) -> Dict[str, float]:
        if not sub_recs:
            return {"n": 0}
        n = len(sub_recs)
        active = np.array([r[score_key] >= tau for r in sub_recs], dtype=bool)
        t1 = np.array([r["top1_iou"] for r in sub_recs], dtype=np.float64)
        t5 = np.array([r["top5_iou"] for r in sub_recs], dtype=np.float64)
        res = {
            "n": n,
            "tpr_at_tau": float(active.mean()),
            "mean_top1_iou": float(t1.mean()),
            "mean_top5_iou": float(t5.mean()),
            "top1_rec_025": float((t1 >= 0.25).mean()),
            "top1_rec_050": float((t1 >= 0.50).mean()),
            "top1_rec_070": float((t1 >= 0.70).mean()),
            "top5_rec_025": float((t5 >= 0.25).mean()),
            "top5_rec_050": float((t5 >= 0.50).mean()),
            "top5_rec_070": float((t5 >= 0.70).mean()),
            "e2e_rec_025": float((active & (t1 >= 0.25)).mean()),
            "e2e_rec_050": float((active & (t1 >= 0.50)).mean()),
            "e2e_rec_070": float((active & (t1 >= 0.70)).mean()),
        }
        if compute_masks and "e2e_mask_iou" in sub_recs[0]:
            res["e2e_mask_iou"] = float(np.mean([r["e2e_mask_iou"] for r in sub_recs]))
            res["e2e_mask_dice"] = float(np.mean([r["e2e_mask_dice"] for r in sub_recs]))
            res["oracle_m28_iou"] = float(np.mean([r["oracle_m28_iou"] for r in sub_recs]))
            res["oracle_m28_dice"] = float(np.mean([r["oracle_m28_dice"] for r in sub_recs]))
        return res

    micro_recs = [r for r in records if r["area_bucket"] == "micro_<1pct"]
    small_recs = [r for r in records if r["area_bucket"] == "small_1_5pct"]
    reg_recs = [r for r in records if r["area_bucket"] == "regular_>5pct"]
    ord_recs = small_recs + reg_recs
    all_pos_recs = [r for r in records if r["is_present"] == 1]

    # Seen vs unseen query breakdown
    seen_all = [r for r in records if not r["unseen_query"]]
    unseen_all = [r for r in records if r["unseen_query"]]
    seen_pos = [r for r in all_pos_recs if not r["unseen_query"]]
    unseen_pos = [r for r in all_pos_recs if r["unseen_query"]]
    seen_auroc = compute_auroc(
        np.array([r[score_key] for r in seen_all]), np.array([r["is_present"] for r in seen_all])
    )
    unseen_auroc = compute_auroc(
        np.array([r[score_key] for r in unseen_all]), np.array([r["is_present"] for r in unseen_all])
    )

    return {
        "split": split_name,
        "n_total": len(records),
        "n_pos": int(pos_mask.sum()),
        "n_empty": int(neg_mask.sum()),
        "score_key": score_key,
        "tau": float(tau),
        "auroc_presence": auroc_pres,
        "auroc_joint": auroc_joint,
        "auroc_peak": auroc_peak,
        "empty_fpr": empty_fpr,
        "empty_fp_count": fp_cnt,
        "pos_tpr": pos_tpr,
        "precision": precision,
        "tpr_at_exact_5pct_fpr_pres": tpr_at_5pct_pres,
        "tpr_at_exact_5pct_fpr_joint": tpr_at_5pct_joint,
        "micro": summarize_bucket(micro_recs),
        "small_1_5pct": summarize_bucket(small_recs),
        "regular_gt5pct": summarize_bucket(reg_recs),
        "ordinary": summarize_bucket(ord_recs),
        "all_pos": summarize_bucket(all_pos_recs),
        "seen_queries": {
            "n_all": len(seen_all),
            "auroc": seen_auroc,
            **summarize_bucket(seen_pos),
        },
        "unseen_queries": {
            "n_all": len(unseen_all),
            "auroc": unseen_auroc,
            **summarize_bucket(unseen_pos),
        },
    }


@torch.no_grad()
def profile_latency_vram(
    model: QwenMicroGrounder,
    merger: Optional[QwenMergerAdapter],
    last2_lora: Optional[QwenLast2BlocksLoRA],
    res: int,
    device: torch.device,
) -> Dict[str, Any]:
    """Profile batch=1 head-only inference latency (ms) & peak delta VRAM (MiB)."""
    model.eval()
    if merger is not None:
        merger.eval()
    if last2_lora is not None:
        last2_lora.eval()

    h2 = w2 = res // 16
    x26 = torch.randn(1, h2, w2, 1152, device=device, dtype=torch.bfloat16)
    x17 = torch.randn(1, h2, w2, 1152, device=device, dtype=torch.bfloat16)
    x24 = torch.randn(1, h2, w2, 1152, device=device, dtype=torch.bfloat16) if last2_lora is not None else None
    rgb = torch.randn(1, 3, h2 * 8, w2 * 8, device=device, dtype=torch.bfloat16)
    tt = torch.randn(1, 4, 4096, device=device, dtype=torch.bfloat16)
    tt_aux = torch.randn(1, 4, 4096, device=device, dtype=torch.bfloat16) if model.cfg.use_dual_text else None
    tm = torch.ones(1, 4, device=device, dtype=torch.bool)
    batch = {"x26": x26, "x17": x17, "x24": x24, "rgb": rgb, "text_tok": tt, "text_tok_aux": tt_aux, "text_mask": tm}

    torch.cuda.synchronize()
    base_vram = torch.cuda.memory_allocated() / (1024.0 ** 2)
    torch.cuda.reset_peak_memory_stats()

    with torch.amp.autocast("cuda", dtype=torch.bfloat16):
        for _ in range(30):
            _ = forward_step(model, merger, last2_lora, batch, pass_gt_boxes=False)
        torch.cuda.synchronize()
        times = []
        for _ in range(150):
            t0 = time.perf_counter()
            _ = forward_step(model, merger, last2_lora, batch, pass_gt_boxes=False)
            torch.cuda.synchronize()
            times.append((time.perf_counter() - t0) * 1000.0)

    peak_vram = torch.cuda.max_memory_allocated() / (1024.0 ** 2)
    times_arr = np.array(times)
    head_params = sum(p.numel() for p in model.parameters())
    trainable_params = sum(p.numel() for p in model.parameters() if p.requires_grad)
    if merger is not None:
        trainable_params += sum(p.numel() for p in merger.parameters() if p.requires_grad)
    if last2_lora is not None:
        trainable_params += sum(p.numel() for p in last2_lora.parameters() if p.requires_grad)

    return {
        "head_params": int(head_params),
        "trainable_params": int(trainable_params),
        "batch1_mean_ms": float(times_arr.mean()),
        "batch1_p50_ms": float(np.percentile(times_arr, 50)),
        "batch1_p95_ms": float(np.percentile(times_arr, 95)),
        "base_vram_mib": float(base_vram),
        "peak_vram_mib": float(peak_vram),
        "peak_delta_vram_mib": float(max(0.0, peak_vram - base_vram)),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", type=str, required=True)
    ap.add_argument("--res", type=int, default=640, choices=[384, 640, 768])
    ap.add_argument("--feature-mode", type=str, default="premerge")
    ap.add_argument("--text-layer", type=str, default="l0+l8")
    ap.add_argument("--no-mid-tap", action="store_true")
    ap.add_argument("--no-rgb-stem", action="store_true")
    ap.add_argument("--lora-last2", action="store_true")
    ap.add_argument("--merger-lora-rank", type=int, default=0)
    ap.add_argument("--d-model", type=int, default=256)
    ap.add_argument("--d-fpn", type=int, default=128)
    ap.add_argument("--no-roi-refine", action="store_true")
    ap.add_argument("--dropout", type=float, default=0.20)
    ap.add_argument("--text-noise", type=float, default=0.12)
    ap.add_argument("--steps", type=int, default=2500)
    ap.add_argument("--eval-every", type=int, default=500)
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--lora-lr", type=float, default=1e-4)
    ap.add_argument("--wd", type=float, default=4e-2)
    ap.add_argument("--no-hflip", action="store_true")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    set_seed(args.seed)
    device = torch.device("cuda")
    out_dir = WORK / "runs" / args.name
    out_dir.mkdir(parents=True, exist_ok=True)

    print(
        f"=== RUN [{args.name}] res={args.res} mode={args.feature_mode} text={args.text_layer} "
        f"mid={not args.no_mid_tap} rgb={not args.no_rgb_stem} roi={not args.no_roi_refine} "
        f"lora_last2={args.lora_last2} merger_lora={args.merger_lora_rank} steps={args.steps} ===",
        flush=True,
    )

    ds = CachedStage1BDataset(res=args.res, text_layer=args.text_layer, load_x24=args.lora_last2)
    tail_sd = torch.load(CACHE_DIR / "qwen_vis_tail.pt", map_location="cpu", weights_only=True)

    cfg = QwenMicroGrounderConfig(
        d_model=args.d_model,
        d_fpn=args.d_fpn,
        dropout=args.dropout,
        text_noise_std=args.text_noise,
        use_roi_refine=not args.no_roi_refine,
        feature_mode=args.feature_mode,
        use_mid_tap=not args.no_mid_tap,
        use_rgb_stem=not args.no_rgb_stem,
        use_dual_text=("+" in args.text_layer),
        merger_lora_rank=args.merger_lora_rank,
    )
    model = QwenMicroGrounder(cfg).to(device)

    merger: Optional[QwenMergerAdapter] = None
    if model.use_merged:
        merger = QwenMergerAdapter(1152, 4096, lora_rank=args.merger_lora_rank).to(device=device, dtype=torch.bfloat16)
        merger.load_from_tail_sd(tail_sd["merger"])
        if args.merger_lora_rank > 0:
            # Keep LoRA params in fp32 for clean AdamW updates
            for n, p in merger.named_parameters():
                if "lora_" in n:
                    p.data = p.data.float()

    last2_lora: Optional[QwenLast2BlocksLoRA] = None
    if args.lora_last2:
        assert (CACHE_DIR / f"vis_{args.res}_x24.npy").exists(), f"--lora-last2 requires cached vis_{args.res}_x24.npy"
        last2_lora = QwenLast2BlocksLoRA(tail_sd, ds.h2, ds.w2, lora_rank=16).to(device=device, dtype=torch.bfloat16)
        for n, p in last2_lora.named_parameters():
            if "lora_" in n:
                p.data = p.data.float()

    # Build optimizer parameter groups
    head_params = [p for p in model.parameters() if p.requires_grad]
    lora_params = []
    if merger is not None:
        lora_params.extend([p for p in merger.parameters() if p.requires_grad])
    if last2_lora is not None:
        lora_params.extend([p for p in last2_lora.parameters() if p.requires_grad])

    param_groups = [{"params": head_params, "lr": args.lr}]
    if lora_params:
        param_groups.append({"params": lora_params, "lr": args.lora_lr})
    optimizer = torch.optim.AdamW(param_groups, weight_decay=args.wd)

    warmup = min(150, args.steps // 10)

    def lr_mult(step: int) -> float:
        if step < warmup:
            return float(step + 1) / float(max(1, warmup))
        prog = float(step - warmup) / float(max(1, args.steps - warmup))
        return 0.05 + 0.95 * 0.5 * (1.0 + math.cos(math.pi * prog))

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, lr_mult)

    # Balanced sampling pool from `train_fit`: keep exact 40/30/30 bucket representation per batch
    fit_micro = [i for i in ds.splits["train_fit"] if ds.rows[i]["area_bucket"] == "micro_<1pct"]
    fit_empty = [i for i in ds.splits["train_fit"] if ds.rows[i]["area_bucket"] == "empty"]
    fit_ord = [i for i in ds.splits["train_fit"] if ds.rows[i]["area_bucket"] in ("small_1_5pct", "regular_>5pct")]
    n_micro_b = max(1, int(round(args.batch_size * 0.40)))
    n_empty_b = max(1, int(round(args.batch_size * 0.30)))
    n_ord_b = args.batch_size - n_micro_b - n_empty_b
    use_hflip = (not args.no_hflip) and (not args.lora_last2)

    best_calib_score = -1.0
    best_state: Optional[Dict[str, Any]] = None
    best_step = 0
    best_calib_res: Optional[Dict[str, Any]] = None

    t0 = time.perf_counter()
    torch.cuda.reset_peak_memory_stats()

    for step in range(1, args.steps + 1):
        model.train()
        if merger is not None:
            merger.train()
        if last2_lora is not None:
            last2_lora.train()

        batch_idx = (
            random.choices(fit_micro, k=n_micro_b)
            + random.choices(fit_empty, k=n_empty_b)
            + random.choices(fit_ord, k=n_ord_b)
        )
        batch = ds.fetch_batch(batch_idx, device, hflip=use_hflip, use_x24=args.lora_last2)

        optimizer.zero_grad(set_to_none=True)
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            out = forward_step(model, merger, last2_lora, batch, pass_gt_boxes=True)
        losses = compute_micro_grounder_loss(
            out,
            is_present=batch["is_present"],
            boxes_xyxy_list=batch["boxes_xyxy_list"],
            gt_mask_28=batch["m28"],
            gt_mask_56=batch["m56"],
            gt_boxes_xyxy=batch["gt_xyxy"],
            is_micro=batch["is_micro"],
        )
        losses["loss"].backward()
        torch.nn.utils.clip_grad_norm_(head_params + lora_params, 1.0)
        optimizer.step()
        scheduler.step()

        if step == 1 or step % 250 == 0:
            elapsed = time.perf_counter() - t0
            print(
                f"[{args.name}] step={step:4d}/{args.steps} loss={losses['loss'].item():.3f} "
                f"(hm={losses['loss_hm'].item():.2f} emp={losses['loss_empty_peak'].item():.2f} "
                f"box={losses['loss_box'].item():.2f} pres={losses['loss_pres'].item():.2f} "
                f"c56={losses['loss_coarse'].item():.2f} m28={losses['loss_mask28'].item():.2f}) "
                f"lr={optimizer.param_groups[0]['lr']:.2e} t={elapsed:.1f}s",
                flush=True,
            )

        if step % args.eval_every == 0 or step == args.steps:
            cal = evaluate_split(
                model, merger, last2_lora, ds, "thresh_calib", device, tau=None, compute_masks=False
            )
            # Selection score strictly on `thresh_calib`: AUROC + calibrated TPR + micro/ord localization
            sel_score = (
                0.25 * max(cal["auroc_presence"], cal["auroc_joint"])
                + 0.20 * cal["pos_tpr"]
                + 0.35 * cal["micro"]["top1_rec_050"]
                + 0.20 * cal["ordinary"]["top1_rec_050"]
            )
            print(
                f"  [CALIB step={step}] auroc(p/j)={cal['auroc_presence']*100:.2f}/{cal['auroc_joint']*100:.2f}% "
                f"tau={cal['tau']:.3f}({cal['score_key']}) fpr={cal['empty_fpr']*100:.2f}% tpr={cal['pos_tpr']*100:.2f}% | "
                f"micro t1@50={cal['micro']['top1_rec_050']*100:.2f}% e2e@50={cal['micro']['e2e_rec_050']*100:.2f}% "
                f"ord t1@50={cal['ordinary']['top1_rec_050']*100:.2f}% | sel={sel_score:.4f}",
                flush=True,
            )
            if sel_score > best_calib_score:
                best_calib_score = sel_score
                best_step = step
                best_calib_res = cal
                best_state = {
                    "model": {k: v.cpu().clone() for k, v in model.state_dict().items()},
                    "merger": {k: v.cpu().clone() for k, v in merger.state_dict().items()} if (merger is not None and args.merger_lora_rank > 0) else None,
                    "last2": {k: v.cpu().clone() for k, v in last2_lora.state_dict().items()} if last2_lora is not None else None,
                }

    train_secs = time.perf_counter() - t0
    train_peak_vram = torch.cuda.max_memory_allocated() / (1024.0 ** 2)

    # Restore best `thresh_calib` checkpoint, then single-shot evaluate on `eval_dev`!
    assert best_state is not None and best_calib_res is not None
    model.load_state_dict(best_state["model"])
    if best_state["merger"] is not None and merger is not None:
        merger.load_state_dict(best_state["merger"])
    if best_state["last2"] is not None and last2_lora is not None:
        last2_lora.load_state_dict(best_state["last2"])

    torch.save(best_state, out_dir / "best_ckpt.pt")

    # Re-run full calib (with masks) & single-shot eval_dev using `thresh_calib`-fixed `tau` & `score_key`
    calib_full = evaluate_split(
        model, merger, last2_lora, ds, "thresh_calib", device, tau=None, compute_masks=True
    )
    ev = evaluate_split(
        model,
        merger,
        last2_lora,
        ds,
        "eval_dev",
        device,
        tau=calib_full["tau"],
        score_key=calib_full["score_key"],
        compute_masks=True,
    )
    prof = profile_latency_vram(model, merger, last2_lora, args.res, device)

    summary = {
        "name": args.name,
        "args": vars(args),
        "best_step": best_step,
        "train_seconds": float(train_secs),
        "train_peak_vram_mib": float(train_peak_vram),
        "profile": prof,
        "thresh_calib": calib_full,
        "eval_dev": ev,
    }
    with open(out_dir / "summary.json", "w") as f:
        json.dump(summary, f, indent=2)

    print(
        f"\n>>> [EVAL_DEV: {args.name} @ best_step={best_step}] (tau={ev['tau']:.4f}, key={ev['score_key']}) <<<\n"
        f"  Presence AUROC: {ev['auroc_presence']*100:.2f}% | Joint AUROC: {ev['auroc_joint']*100:.2f}% | "
        f"Empty FPR: {ev['empty_fpr']*100:.2f}% ({ev['empty_fp_count']}/{ev['n_empty']}) | "
        f"Pos TPR@tau: {ev['pos_tpr']*100:.2f}% (Prec={ev['precision']*100:.2f}%) | "
        f"TPR@5%FPR(p/j): {ev['tpr_at_exact_5pct_fpr_pres']*100:.2f}/{ev['tpr_at_exact_5pct_fpr_joint']*100:.2f}%\n"
        f"  MICRO (<1%, n={ev['micro']['n']}): "
        f"Top1@0.25={ev['micro']['top1_rec_025']*100:.2f}% | Top1@0.50={ev['micro']['top1_rec_050']*100:.2f}% | Top1@0.70={ev['micro']['top1_rec_070']*100:.2f}% | "
        f"Top5@0.50={ev['micro']['top5_rec_050']*100:.2f}% | E2E@0.25={ev['micro']['e2e_rec_025']*100:.2f}% | E2E@0.50={ev['micro']['e2e_rec_050']*100:.2f}% | E2E@0.70={ev['micro']['e2e_rec_070']*100:.2f}% | "
        f"mIoU_box={ev['micro']['mean_top1_iou']:.4f} | E2E_Mask Dice/IoU={ev['micro']['e2e_mask_dice']:.4f}/{ev['micro']['e2e_mask_iou']:.4f} (GTbox_28={ev['micro']['oracle_m28_dice']:.4f}/{ev['micro']['oracle_m28_iou']:.4f})\n"
        f"  ORDINARY (n={ev['ordinary']['n']}): "
        f"Top1@0.50={ev['ordinary']['top1_rec_050']*100:.2f}% | Top1@0.70={ev['ordinary']['top1_rec_070']*100:.2f}% | "
        f"Top5@0.50={ev['ordinary']['top5_rec_050']*100:.2f}% | E2E@0.50={ev['ordinary']['e2e_rec_050']*100:.2f}% | "
        f"mIoU_box={ev['ordinary']['mean_top1_iou']:.4f} | E2E_Mask Dice/IoU={ev['ordinary']['e2e_mask_dice']:.4f}/{ev['ordinary']['e2e_mask_iou']:.4f}\n"
        f"  SEEN (n_pos={ev['seen_queries']['n']}) vs UNSEEN (n_pos={ev['unseen_queries']['n']}): "
        f"AUROC {ev['seen_queries']['auroc']*100:.2f}% vs {ev['unseen_queries']['auroc']*100:.2f}% | "
        f"Top1@0.50 {ev['seen_queries']['top1_rec_050']*100:.2f}% vs {ev['unseen_queries']['top1_rec_050']*100:.2f}%\n"
        f"  PROFILE: head={prof['head_params']/1e6:.2f}M (train={prof['trainable_params']/1e6:.2f}M), "
        f"b1={prof['batch1_mean_ms']:.2f}ms (p95={prof['batch1_p95_ms']:.2f}ms), "
        f"delta_vram={prof['peak_delta_vram_mib']:.1f}MiB, train_time={train_secs:.1f}s\n",
        flush=True,
    )


if __name__ == "__main__":
    main()
