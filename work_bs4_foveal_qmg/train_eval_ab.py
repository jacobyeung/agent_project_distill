#!/usr/bin/env python3
"""Matched-Update A/B Experiment for BS4 #2:
  - Baseline: Frozen Stage-1 `ab_640_premerge_lora_last2`
  - Arm A (`Control_RoI_Refine`): Ordinary multi-scale feature-map RoI refinement head (NO second RGB ViT crop pass)
  - Arm B (`Foveal_SharedViT_2Crop`): Native 2-crop `384x384` RGB re-encoding via shared `m544` `Qwen3_5VisionModel`
    + identical Stage-2 dense local re-localization + hard semantic counterfactual negatives!

Strict Zero-Leak Room-Disjoint Protocol:
  - `train_fit` (172 rooms, 5,831 rows): training ONLY (with spatial crop jitter, slot swap, hard semantic counterfactuals).
  - `thresh_calib` (20 rooms, 606 rows, 197 empty): checkpoint selection, fusion blend weight & frozen `tau` calibration ONLY.
  - `eval_dev` (22 unseen rooms, 733 rows): single-shot final evaluation AFTER training!
  - Evaluates semantic-category / paraphrase-family unseen queries separately from exact-string unseen queries!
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
from PIL import Image
import torch
import torch.nn as nn
import torch.nn.functional as F

ROOT = Path("/scratch/jjyeung/orch_home_distill")
QMG_DIR = ROOT / "work_qwen_micro_grounder"
QWEN_DIR = ROOT / "work_vla_where_cache" / "m544_full_weights"
OUT_DIR = ROOT / "work_bs4_foveal_qmg"
OUT_DIR.mkdir(parents=True, exist_ok=True)

for p in (str(ROOT), str(QMG_DIR), str(OUT_DIR), str(ROOT / "work_c2_mask_targets")):
    if p not in sys.path:
        sys.path.insert(0, p)

from split_guard import ZeroLeakSplitGuard  # noqa: E402
from model import QwenMergerAdapter, QwenMicroGrounder, QwenMicroGrounderConfig, box_iou_and_giou  # noqa: E402
from train_eval import (  # noqa: E402
    CachedStage1BDataset,
    QwenLast2BlocksLoRA,
    calibrate_threshold_for_fpr,
    compute_auroc,
    forward_step,
    project_mask28_to_canvas,
    set_seed,
)
from semantic_splits import HardSemanticCounterfactualSampler, classify_eval_queries_semantic  # noqa: E402
from foveal_model import (  # noqa: E402
    FovealCropRefinerHead,
    FovealHeadConfig,
    SharedQwenVisionEncoder,
    build_crop_sampling_grid,
    compute_foveal_loss,
    extract_foveal_crop_proposals,
    global_to_crop_local_xyxy,
)


# ---------------------------------------------------------------------------
# Fast Native-RGB Image Bank & Frozen Stage-1 Cache (All in CPU RAM, ~3 GB)
# ---------------------------------------------------------------------------


def preload_native_rgb(unique_images: List[str]) -> Tuple[List[torch.Tensor], List[Tuple[int, int]]]:
    """Preload all 2,920 original `640x480` / `480x640` uint8 RGB tensors into RAM (~2.7 GB)."""
    t0 = time.perf_counter()
    imgs: List[torch.Tensor] = []
    shapes: List[Tuple[int, int]] = []
    for p in unique_images:
        with Image.open(p) as im:
            arr = np.asarray(im.convert("RGB"), dtype=np.uint8)  # [H, W, 3]
            t = torch.from_numpy(arr.transpose(2, 0, 1).copy())  # [3, H, W] uint8
            imgs.append(t)
            shapes.append((t.shape[1], t.shape[2]))
    print(f"[RGB] Preloaded {len(imgs)} native RGB frames into RAM in {time.perf_counter()-t0:.1f}s", flush=True)
    return imgs, shapes


def sample_native_rgb_crops(
    native_imgs: List[torch.Tensor],
    native_shapes: List[Tuple[int, int]],
    img_idxs: List[int],
    crop_boxes_xyxy: torch.Tensor,  # [B, K, 4] on device
    crop_res: int,
    device: torch.device,
) -> torch.Tensor:
    """Group by native `(H, W)` (`480x640` vs `640x480`) and batch `F.grid_sample` -> `[B, K, 3, crop_res, crop_res]` in `[-1, 1]`."""
    bsz, k, _ = crop_boxes_xyxy.shape
    out = torch.empty((bsz, k, 3, crop_res, crop_res), device=device, dtype=torch.bfloat16)

    by_shape: Dict[Tuple[int, int], List[int]] = defaultdict(list)
    for bi, im_i in enumerate(img_idxs):
        by_shape[native_shapes[im_i]].append(bi)

    for (h, w), bis in by_shape.items():
        m = len(bis)
        src = torch.stack([native_imgs[img_idxs[bi]] for bi in bis], dim=0).to(device=device, non_blocking=True)
        src_f = src.float() / 127.5 - 1.0  # [m, 3, H, W] in [-1, 1]
        src_rep = src_f.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(m * k, 3, h, w)
        boxes_sub = crop_boxes_xyxy[bis].reshape(m * k, 4).float()
        grids = build_crop_sampling_grid(boxes_sub, out_size=crop_res)
        crops = F.grid_sample(src_rep, grids, mode="bilinear", padding_mode="border", align_corners=False)
        out[bis] = crops.view(m, k, 3, crop_res, crop_res).to(torch.bfloat16)

    return out


def sample_roi_features_arm_a(
    x26_s1: torch.Tensor,          # [B, 40, 40, 1152]
    x17_s1: torch.Tensor,          # [B, 40, 40, 1152]
    merged_s1: torch.Tensor,       # [B, 20, 20, 4096]
    rgb_s1_384: torch.Tensor,      # [B, 3, 384, 384] in [-1, 1]
    crop_boxes_xyxy: torch.Tensor, # [B, K, 4]
    crop_res: int = 384,
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
    """Arm A (`Control_RoI_Refine`): Differentiable multi-scale RoI feature-map sampling from Stage-1 features
    (ZERO second ViT forward pass!). Matches Arm B's exact `[B, K, 24, 24, 1152]`, `[B, K, 12, 12, 4096]`,
    and `[B, K, 3, 384, 384]` tensor shapes for a 100% matched-update A/B comparison!
    """
    bsz, k, _ = crop_boxes_xyxy.shape
    h2 = w2 = crop_res // 16  # 24
    hm = wm = h2 // 2         # 12
    flat_crops = crop_boxes_xyxy.reshape(bsz * k, 4).float()
    g24 = build_crop_sampling_grid(flat_crops, out_size=h2)
    g12 = build_crop_sampling_grid(flat_crops, out_size=hm)
    g384 = build_crop_sampling_grid(flat_crops, out_size=crop_res)

    def _roi(feat_bhwc: torch.Tensor, grid: torch.Tensor) -> torch.Tensor:
        c = feat_bhwc.shape[-1]
        f = feat_bhwc.permute(0, 3, 1, 2).float()  # [B, C, H, W]
        f_rep = f.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(bsz * k, c, f.shape[2], f.shape[3])
        sampled = F.grid_sample(f_rep, grid, mode="bilinear", padding_mode="border", align_corners=False)
        return sampled.permute(0, 2, 3, 1).view(bsz, k, grid.shape[1], grid.shape[2], c).to(feat_bhwc.dtype)

    c_x26 = _roi(x26_s1, g24)
    c_x17 = _roi(x17_s1, g24)
    c_merged = _roi(merged_s1, g12)

    rgb_rep = rgb_s1_384.float().unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(bsz * k, 3, rgb_s1_384.shape[2], rgb_s1_384.shape[3])
    c_rgb = F.grid_sample(rgb_rep, g384, mode="bilinear", padding_mode="border", align_corners=False)
    c_rgb = c_rgb.view(bsz, k, 3, crop_res, crop_res).to(x26_s1.dtype)
    return c_x26, c_x17, c_merged, c_rgb


@torch.no_grad()
def precompute_stage1_outputs(
    ds: CachedStage1BDataset,
    s1_model: QwenMicroGrounder,
    s1_merger: QwenMergerAdapter,
    s1_last2: QwenLast2BlocksLoRA,
    device: torch.device,
    min_sep: float = 0.12,
    min_crop_size: float = 0.35,
    box_expand: float = 1.5,
) -> Dict[str, Any]:
    """Run frozen Stage-1 (`ab_640_premerge_lora_last2`) ONCE over all 7,170 rows (~15s, ~150 MB RAM)."""
    t0 = time.perf_counter()
    n = len(ds.rows)
    hm_probs = torch.empty((n, 80, 80), dtype=torch.float16)
    crop_boxes = torch.empty((n, 2, 4), dtype=torch.float32)
    s1_peak_logits = torch.empty((n, 2), dtype=torch.float32)
    s1_pres_logits = torch.empty((n,), dtype=torch.float32)
    s1_topk_boxes = torch.empty((n, 5, 4), dtype=torch.float32)
    s1_top1_m28 = torch.empty((n, 28, 28), dtype=torch.float16)

    bs = 16
    for start in range(0, n, bs):
        sub = list(range(start, min(n, start + bs)))
        batch = ds.fetch_batch(sub, device, hflip=False, use_x24=True)
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            out = forward_step(s1_model, s1_merger, s1_last2, batch, pass_gt_boxes=False)
        cboxes, _, pk_l, _ = extract_foveal_crop_proposals(
            out["hm_logits"],
            out["ltrb_map"],
            k_crops=2,
            min_sep=min_sep,
            min_crop_size=min_crop_size,
            box_expand=box_expand,
        )
        hm_probs[start : start + len(sub)] = torch.sigmoid(out["hm_logits"][:, 0].float()).to(torch.float16).cpu()
        crop_boxes[start : start + len(sub)] = cboxes.float().cpu()
        s1_peak_logits[start : start + len(sub)] = pk_l.float().cpu()
        s1_pres_logits[start : start + len(sub)] = out["presence_logit"].float().cpu()
        s1_topk_boxes[start : start + len(sub)] = out["topk_boxes_xyxy"].float().cpu()
        s1_top1_m28[start : start + len(sub)] = torch.sigmoid(out["topk_mask_logits_28"][:, 0].float()).to(torch.float16).cpu()

    print(f"[STAGE1] Precomputed frozen Stage-1 proposals for {n} rows in {time.perf_counter()-t0:.1f}s", flush=True)
    return {
        "hm_probs": hm_probs,
        "crop_boxes": crop_boxes,
        "s1_peak_logits": s1_peak_logits,
        "s1_pres_logits": s1_pres_logits,
        "s1_topk_boxes": s1_topk_boxes,
        "s1_top1_m28": s1_top1_m28,
    }


def load_stage1_ab640(device: torch.device):
    run_dir = QMG_DIR / "runs" / "ab_640_premerge_lora_last2"
    summary = json.load(open(run_dir / "summary.json"))
    a = summary["args"]
    ds = CachedStage1BDataset(res=a["res"], text_layer=a["text_layer"], load_x24=True)
    tail_sd = torch.load(QMG_DIR / "cache" / "qwen_vis_tail.pt", map_location="cpu", weights_only=True)

    cfg = QwenMicroGrounderConfig(
        d_model=a["d_model"],
        d_fpn=a["d_fpn"],
        dropout=a["dropout"],
        text_noise_std=a["text_noise"],
        use_roi_refine=not a["no_roi_refine"],
        feature_mode=a["feature_mode"],
        use_mid_tap=not a["no_mid_tap"],
        use_rgb_stem=not a["no_rgb_stem"],
        use_dual_text=True,
        merger_lora_rank=a["merger_lora_rank"],
    )
    model = QwenMicroGrounder(cfg).to(device)
    merger = QwenMergerAdapter(1152, 4096, lora_rank=a["merger_lora_rank"]).to(device=device, dtype=torch.bfloat16)
    merger.load_from_tail_sd(tail_sd["merger"])
    for n, p in merger.named_parameters():
        if "lora_" in n:
            p.data = p.data.float()
    last2 = QwenLast2BlocksLoRA(tail_sd, ds.h2, ds.w2, lora_rank=16).to(device=device, dtype=torch.bfloat16)
    for n, p in last2.named_parameters():
        if "lora_" in n:
            p.data = p.data.float()

    ckpt = torch.load(run_dir / "best_ckpt.pt", map_location="cpu", weights_only=True)
    model.load_state_dict(ckpt["model"], strict=True)
    merger.load_state_dict(ckpt["merger"], strict=True)
    last2.load_state_dict(ckpt["last2"], strict=True)
    for m in (model, merger, last2):
        m.eval()
        for p in m.parameters():
            p.requires_grad_(False)
    return ds, model, merger, last2


# ---------------------------------------------------------------------------
# Batch Construction (With Spatial Crop Jitter + Slot Swapping + Counterfactuals)
# ---------------------------------------------------------------------------


def pad_text_batch(
    text_cache: Dict[str, Dict[str, torch.Tensor]],
    queries: List[str],
    device: torch.device,
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    bsz = len(queries)
    seqs_a = [text_cache[q]["l0"] for q in queries]
    seqs_b = [text_cache[q]["l8"] for q in queries]
    max_l = max(s.shape[0] for s in seqs_a)
    t_a = torch.zeros((bsz, max_l, 4096), dtype=torch.float16)
    t_b = torch.zeros((bsz, max_l, 4096), dtype=torch.float16)
    mask = torch.zeros((bsz, max_l), dtype=torch.bool)
    for bi, (sa, sb) in enumerate(zip(seqs_a, seqs_b)):
        l = sa.shape[0]
        t_a[bi, :l] = sa
        t_b[bi, :l] = sb
        mask[bi, :l] = True
    return (
        t_a.to(device=device, dtype=torch.bfloat16, non_blocking=True),
        t_b.to(device=device, dtype=torch.bfloat16, non_blocking=True),
        mask.to(device=device, non_blocking=True),
    )


def make_jittered_covering_crop(
    gt_xyxy: Tuple[float, float, float, float],
    rng: random.Random,
    min_s: float = 0.30,
    max_s: float = 0.42,
) -> Tuple[float, float, float, float]:
    """Generate a random crop window containing `gt_xyxy` with varied offset so the localizer
    learns to find objects ANYWHERE inside a crop (not just dead-center `(0.5, 0.5)`)!"""
    gx1, gy1, gx2, gy2 = gt_xyxy
    bw = gx2 - gx1
    bh = gy2 - gy1
    s = rng.uniform(min_s, max_s)
    side = min(1.0, max(s, 1.45 * max(bw, bh)))
    # Valid range for x1 so [gx1, gx2] lies cleanly inside [x1, x1 + side]
    lo_x = max(0.0, gx2 - side + 0.01)
    hi_x = min(1.0 - side, gx1 - 0.01)
    x1 = rng.uniform(lo_x, hi_x) if lo_x <= hi_x else max(0.0, min(1.0 - side, 0.5 * (gx1 + gx2) - 0.5 * side))

    lo_y = max(0.0, gy2 - side + 0.01)
    hi_y = min(1.0 - side, gy1 - 0.01)
    y1 = rng.uniform(lo_y, hi_y) if lo_y <= hi_y else max(0.0, min(1.0 - side, 0.5 * (gy1 + gy2) - 0.5 * side))
    return (x1, y1, x1 + side, y1 + side)


def build_stage2_batch(
    ds: CachedStage1BDataset,
    s1_cache: Dict[str, Any],
    indices: List[int],
    device: torch.device,
    *,
    is_train: bool,
    rng: Optional[random.Random] = None,
) -> Dict[str, Any]:
    bsz = len(indices)
    k = 2
    crop_boxes = s1_cache["crop_boxes"][indices].clone()       # [B, 2, 4]
    s1_peaks = s1_cache["s1_peak_logits"][indices].clone()     # [B, 2]
    s1_pres = s1_cache["s1_pres_logits"][indices].clone()      # [B]
    hm_probs = s1_cache["hm_probs"][indices].float().unsqueeze(1).to(device=device, non_blocking=True)  # [B, 1, 80, 80]

    is_present = torch.tensor([float(ds.rows[i]["is_present"]) for i in indices], dtype=torch.float32)
    is_micro = torch.tensor([ds.rows[i]["area_bucket"] == "micro_<1pct" for i in indices], dtype=torch.bool)
    img_idxs = [ds.rows[i]["img_idx"] for i in indices]
    queries = [ds.rows[i]["query_text"] for i in indices]

    crop_has_gt = torch.zeros((bsz, k), dtype=torch.bool)
    crop_local_boxes_list: List[List[Tuple[float, float, float, float]]] = []
    crop_gt_local_xyxy = torch.zeros((bsz, k, 4), dtype=torch.float32)
    crop_gt_local_cxcywh = torch.zeros((bsz, k, 1, 4), dtype=torch.float32)
    crop_gt_local_cxcywh[:, :, 0, :] = torch.tensor([0.5, 0.5, 0.1, 0.1])
    crop_gt_m28 = torch.zeros((bsz, k, 28, 28), dtype=torch.float32)
    m56_full = torch.from_numpy(np.stack([ds.masks_56[i] for i in indices], axis=0)).float() / 255.0  # [B, 56, 56]

    for bi, row_idx in enumerate(indices):
        r = ds.rows[row_idx]
        if is_train and rng is not None and r["is_present"] == 1:
            gt_b = r["box_xyxy"]
            # Check which Stage-1 crops cover GT
            c0 = tuple(crop_boxes[bi, 0].tolist())
            c1 = tuple(crop_boxes[bi, 1].tolist())
            _, cont0 = global_to_crop_local_xyxy(gt_b, c0)
            _, cont1 = global_to_crop_local_xyxy(gt_b, c1)

            # Spatial crop jitter (p=0.85) so Stage-2 learns off-center re-localization instead of overfitting to Stage-1 train_fit centers!
            if cont0 >= 0.70:
                if rng.random() < 0.85:
                    crop_boxes[bi, 0] = torch.tensor(make_jittered_covering_crop(gt_b, rng), dtype=torch.float32)
            elif cont1 >= 0.70:
                if rng.random() < 0.85:
                    crop_boxes[bi, 1] = torch.tensor(make_jittered_covering_crop(gt_b, rng), dtype=torch.float32)
            elif rng.random() < 0.65:
                # Guarantee positive foveal training signal on Stage-1 misses while keeping other crop as real distractor
                slot = rng.randint(0, 1)
                crop_boxes[bi, slot] = torch.tensor(make_jittered_covering_crop(gt_b, rng), dtype=torch.float32)

            # Random slot swap (p=0.50) so crop selector CANNOT lazily always pick slot 0!
            if rng.random() < 0.50:
                crop_boxes[bi] = crop_boxes[bi].flip(0)
                s1_peaks[bi] = s1_peaks[bi].flip(0)

        # Now compute exact crop-local targets for both crops
        sp = r["probe_split"]
        for c_idx in range(k):
            c_xyxy = tuple(crop_boxes[bi, c_idx].tolist())
            if r["is_present"] == 1:
                gt_primary = r["box_xyxy"]
                loc_p, cont_p = global_to_crop_local_xyxy(gt_primary, c_xyxy)
                all_b = ds.multi_boxes[(sp, r["img_idx"], r["query_text"])]
                loc_list = []
                for b in all_b:
                    lb, lc = global_to_crop_local_xyxy(b, c_xyxy)
                    if lc >= 0.65:
                        loc_list.append(lb)
                if cont_p >= 0.65 or loc_list:
                    crop_has_gt[bi, c_idx] = True
                    best_loc = loc_p if cont_p >= 0.65 else loc_list[0]
                    if not loc_list:
                        loc_list = [best_loc]
                    crop_local_boxes_list.append(loc_list)
                    crop_gt_local_xyxy[bi, c_idx] = torch.tensor(best_loc, dtype=torch.float32)
                    cx = 0.5 * (best_loc[0] + best_loc[2])
                    cy = 0.5 * (best_loc[1] + best_loc[3])
                    bw = max(1e-3, best_loc[2] - best_loc[0])
                    bh = max(1e-3, best_loc[3] - best_loc[1])
                    crop_gt_local_cxcywh[bi, c_idx, 0] = torch.tensor([cx, cy, bw, bh])
                    if cont_p >= 0.75:
                        crop_gt_m28[bi, c_idx] = torch.from_numpy(ds.masks_28[row_idx]).float() / 255.0
                    else:
                        crop_gt_m28[bi, c_idx] = torch.from_numpy(ds.masks_28[row_idx]).float() / 255.0
                else:
                    crop_local_boxes_list.append([])
            else:
                crop_local_boxes_list.append([])

    crop_boxes_dev = crop_boxes.to(device=device, non_blocking=True)
    # Sample Stage-1 heatmap prior onto crop 48x48 grids
    hm_rep = hm_probs.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(bsz * k, 1, 80, 80)
    g48 = build_crop_sampling_grid(crop_boxes_dev.reshape(bsz * k, 4), out_size=48)
    s1_hm_prior = F.grid_sample(hm_rep, g48, mode="bilinear", padding_mode="zeros", align_corners=False).view(bsz, k, 1, 48, 48).to(torch.bfloat16)

    # Sample full-frame 56x56 GT mask onto crop 48x48 grids (zero out negative crops!)
    m56_dev = m56_full.to(device=device, non_blocking=True).unsqueeze(1)  # [B, 1, 56, 56]
    m56_rep = m56_dev.unsqueeze(1).expand(-1, k, -1, -1, -1).reshape(bsz * k, 1, 56, 56)
    crop_gt_m48 = F.grid_sample(m56_rep, g48, mode="bilinear", padding_mode="zeros", align_corners=False).squeeze(1)  # [B*K, 48, 48]
    crop_has_gt_dev = crop_has_gt.to(device=device, non_blocking=True)
    crop_gt_m48 = crop_gt_m48 * crop_has_gt_dev.reshape(bsz * k, 1, 1).float()

    t_l0, t_l8, t_mask = pad_text_batch(ds.text_cache, queries, device)

    return {
        "indices": indices,
        "img_idxs": img_idxs,
        "queries": queries,
        "crop_boxes": crop_boxes_dev,
        "s1_peak_logits": s1_peaks.to(device=device, non_blocking=True),
        "s1_pres_logits": s1_pres.to(device=device, non_blocking=True),
        "s1_hm_prior": s1_hm_prior,
        "text_l0": t_l0,
        "text_l8": t_l8,
        "text_mask": t_mask,
        "is_present": is_present.to(device=device, non_blocking=True),
        "is_micro": is_micro.to(device=device, non_blocking=True),
        "crop_has_gt": crop_has_gt_dev,
        "crop_local_boxes_list": crop_local_boxes_list,
        "crop_gt_local_xyxy": crop_gt_local_xyxy.reshape(bsz * k, 4).to(device=device, non_blocking=True),
        "crop_gt_local_cxcywh": crop_gt_local_cxcywh.to(device=device, dtype=torch.bfloat16, non_blocking=True),
        "crop_gt_m28": crop_gt_m28.reshape(bsz * k, 28, 28).to(device=device, non_blocking=True),
        "crop_gt_m48": crop_gt_m48,
    }


def extract_arm_crop_features(
    arm: str,
    batch: Dict[str, Any],
    ds: CachedStage1BDataset,
    native_imgs: List[torch.Tensor],
    native_shapes: List[Tuple[int, int]],
    shared_vision: Optional[SharedQwenVisionEncoder],
    s1_last2: QwenLast2BlocksLoRA,
    s1_merger: QwenMergerAdapter,
    device: torch.device,
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
    """Produces IDENTICAL shapes `[B,2,24,24,1152]`, `[B,2,24,24,1152]`, `[B,2,12,12,4096]`, `[B,2,3,384,384]`
    for Arm A (RoI-sampled Stage-1 maps) vs Arm B (shared-ViT re-encoded native RGB crops)."""
    bsz, k = batch["crop_boxes"].shape[:2]
    if arm == "arm_a_roi":
        img_idxs = batch["img_idxs"]
        x24 = torch.from_numpy(np.array(ds.x24[img_idxs], copy=True)).to(device=device, dtype=torch.bfloat16, non_blocking=True)
        x17 = torch.from_numpy(np.array(ds.x17[img_idxs], copy=True)).to(device=device, dtype=torch.bfloat16, non_blocking=True)
        rgb384 = (torch.from_numpy(np.array(ds.rgb_384[img_idxs], copy=True)).float() / 127.5 - 1.0).to(
            device=device, dtype=torch.bfloat16, non_blocking=True
        )
        with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
            x26 = s1_last2(x24)
            merged = s1_merger.forward_postmerge(x26)
        return sample_roi_features_arm_a(x26, x17, merged, rgb384, batch["crop_boxes"], crop_res=384)
    elif arm == "arm_b_foveal":
        assert shared_vision is not None
        c_rgb = sample_native_rgb_crops(
            native_imgs, native_shapes, batch["img_idxs"], batch["crop_boxes"], crop_res=384, device=device
        )
        with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
            flat_rgb = c_rgb.reshape(bsz * k, 3, 384, 384)
            c_x26, c_x17, c_merged = shared_vision.encode_images(flat_rgb)
        return (
            c_x26.view(bsz, k, 24, 24, 1152),
            c_x17.view(bsz, k, 24, 24, 1152),
            c_merged.view(bsz, k, 12, 12, 4096),
            c_rgb,
        )
    else:
        raise ValueError(f"Unknown arm: {arm}")


# ---------------------------------------------------------------------------
# Unified Evaluation (With Semantic-Family Unseen Split + Frozen Thresh-Calib Tau!)
# ---------------------------------------------------------------------------


def summarize_records(
    records: List[Dict[str, Any]],
    split_name: str,
    *,
    tau: Optional[float] = None,
    score_key: Optional[str] = None,
    calib_target_fpr: float = 0.015,
    compute_masks: bool = True,
) -> Dict[str, Any]:
    labels = np.array([r["is_present"] for r in records], dtype=np.int32)
    cand_keys = [k for k in ("p_final", "p_blend_25", "p_blend_50", "p_blend_75", "p_crop_max", "p_s1") if k in records[0]]
    aurocs = {k: compute_auroc(np.array([r[k] for r in records], dtype=np.float64), labels) for k in cand_keys}

    if tau is None:
        # Calibrate strictly on `thresh_calib`: pick best score_key among candidates by (AUROC + TPR@target_fpr)
        best_choice = None
        for k in cand_keys:
            sc = np.array([r[k] for r in records], dtype=np.float64)
            t_k, fpr_k, tpr_k = calibrate_threshold_for_fpr(sc, labels, target_fpr=calib_target_fpr)
            obj = 0.5 * aurocs[k] + 0.5 * tpr_k
            if best_choice is None or obj > best_choice[0]:
                best_choice = (obj, k, t_k)
        assert best_choice is not None
        score_key = best_choice[1]
        tau = best_choice[2]

    assert score_key is not None and tau is not None
    scores_used = np.array([r[score_key] for r in records], dtype=np.float64)
    neg_mask = labels == 0
    pos_mask = labels == 1
    empty_fpr = float((scores_used[neg_mask] >= tau).mean())
    pos_tpr = float((scores_used[pos_mask] >= tau).mean())
    tp_cnt = int((scores_used[pos_mask] >= tau).sum())
    fp_cnt = int((scores_used[neg_mask] >= tau).sum())
    precision = float(tp_cnt / max(1, tp_cnt + fp_cnt))
    _, _, tpr_at_5pct = calibrate_threshold_for_fpr(scores_used, labels, target_fpr=0.05)

    def summarize_bucket(sub_recs: List[Dict[str, Any]]) -> Dict[str, Any]:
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
        if compute_masks and "e2e_mask_dice" in sub_recs[0]:
            res["e2e_mask_iou"] = float(np.mean([r["e2e_mask_iou"] for r in sub_recs]))
            res["e2e_mask_dice"] = float(np.mean([r["e2e_mask_dice"] for r in sub_recs]))
        return res

    micro_recs = [r for r in records if r["area_bucket"] == "micro_<1pct"]
    small_recs = [r for r in records if r["area_bucket"] == "small_1_5pct"]
    reg_recs = [r for r in records if r["area_bucket"] == "regular_>5pct"]
    ord_recs = small_recs + reg_recs
    all_pos_recs = [r for r in records if r["is_present"] == 1]
    all_neg_recs = [r for r in records if r["is_present"] == 0]

    def query_subset_summary(sub_all: List[Dict[str, Any]]) -> Dict[str, Any]:
        sub_pos = [r for r in sub_all if r["is_present"] == 1]
        sub_neg = [r for r in sub_all if r["is_present"] == 0]
        within_auroc = compute_auroc(
            np.array([r[score_key] for r in sub_all], dtype=np.float64),
            np.array([r["is_present"] for r in sub_all], dtype=np.int32),
        ) if (sub_pos and sub_neg) else None
        # Also compute AUROC of these positives against ALL empty rows (unquantized ROC!)
        vs_all_emp = sub_pos + all_neg_recs
        auroc_vs_all_emp = compute_auroc(
            np.array([r[score_key] for r in vs_all_emp], dtype=np.float64),
            np.array([r["is_present"] for r in vs_all_emp], dtype=np.int32),
        ) if (sub_pos and all_neg_recs) else None
        return {
            "n_all": len(sub_all),
            "n_pos": len(sub_pos),
            "n_neg": len(sub_neg),
            "auroc_within": within_auroc,
            "auroc_pos_vs_all_empty": auroc_vs_all_emp,
            **summarize_bucket(sub_pos),
        }

    seen_all = [r for r in records if r["sem_bucket"] == "seen_exact"]
    unseen_exact_all = [r for r in records if r["sem_bucket"] != "seen_exact"]
    unseen_para_all = [r for r in records if r["sem_bucket"] == "unseen_paraphrase_subtype"]
    unseen_sem_all = [r for r in records if r["sem_bucket"] == "unseen_semantic_family"]

    return {
        "split": split_name,
        "n_total": len(records),
        "n_pos": int(pos_mask.sum()),
        "n_empty": int(neg_mask.sum()),
        "score_key": score_key,
        "tau": float(tau),
        "aurocs_by_key": aurocs,
        "auroc_selected": aurocs[score_key],
        "empty_fpr": empty_fpr,
        "empty_fp_count": fp_cnt,
        "pos_tpr": pos_tpr,
        "precision": precision,
        "tpr_at_exact_5pct_fpr": tpr_at_5pct,
        "micro": summarize_bucket(micro_recs),
        "small_1_5pct": summarize_bucket(small_recs),
        "regular_gt5pct": summarize_bucket(reg_recs),
        "ordinary": summarize_bucket(ord_recs),
        "all_pos": summarize_bucket(all_pos_recs),
        "seen_exact": query_subset_summary(seen_all),
        "unseen_exact": query_subset_summary(unseen_exact_all),
        "unseen_paraphrase_subtype": query_subset_summary(unseen_para_all),
        "unseen_semantic_family": query_subset_summary(unseen_sem_all),
    }


@torch.no_grad()
def evaluate_stage1_baseline(
    ds: CachedStage1BDataset,
    s1_cache: Dict[str, Any],
    sem_map: Dict[str, Dict[str, Any]],
    split_name: str,
    *,
    tau: Optional[float] = None,
    calib_target_fpr: float = 0.015,
) -> Dict[str, Any]:
    indices = ds.splits[split_name]
    records = []
    for ridx in indices:
        r = ds.rows[ridx]
        p_s1 = float(torch.sigmoid(s1_cache["s1_pres_logits"][ridx]).item())
        sem_b = sem_map[r["query_text"]]["bucket"] if r["query_text"] in sem_map else (
            "seen_exact" if r["query_text"] in ds.fit_queries else "unseen_semantic_family"
        )
        rec: Dict[str, Any] = {
            "row_idx": ridx,
            "is_present": int(r["is_present"]),
            "area_bucket": r["area_bucket"],
            "sem_bucket": sem_b,
            "p_s1": p_s1,
        }
        if r["is_present"] == 1:
            gt = torch.tensor(r["box_xyxy"], dtype=torch.float32)
            pb = s1_cache["s1_topk_boxes"][ridx]  # [5, 4]
            ious, _ = box_iou_and_giou(pb, gt.unsqueeze(0).expand_as(pb))
            rec["top1_iou"] = float(ious[0].item())
            rec["top5_iou"] = float(ious.max().item())
            gt_m = torch.from_numpy(ds.masks_28[ridx]).float() / 255.0
            pred_c = project_mask28_to_canvas(s1_cache["s1_top1_m28"][ridx].float(), tuple(pb[0].tolist()), size=112) >= 0.5
            gt_c = project_mask28_to_canvas(gt_m, r["box_xyxy"], size=112) >= 0.5
            inter = float((pred_c & gt_c).sum().item())
            union = float((pred_c | gt_c).sum().item())
            s_tot = float(pred_c.sum().item() + gt_c.sum().item())
            rec["e2e_mask_iou"] = inter / union if union > 0 else 0.0
            rec["e2e_mask_dice"] = (2.0 * inter) / s_tot if s_tot > 0 else 0.0
        records.append(rec)
    return summarize_records(records, split_name, tau=tau, score_key="p_s1" if tau is not None else None, calib_target_fpr=calib_target_fpr)


@torch.no_grad()
def evaluate_stage2_arm(
    arm: str,
    head: FovealCropRefinerHead,
    ds: CachedStage1BDataset,
    s1_cache: Dict[str, Any],
    native_imgs: List[torch.Tensor],
    native_shapes: List[Tuple[int, int]],
    shared_vision: Optional[SharedQwenVisionEncoder],
    s1_last2: QwenLast2BlocksLoRA,
    s1_merger: QwenMergerAdapter,
    sem_map: Dict[str, Dict[str, Any]],
    split_name: str,
    device: torch.device,
    *,
    tau: Optional[float] = None,
    score_key: Optional[str] = None,
    calib_target_fpr: float = 0.015,
    compute_masks: bool = True,
    batch_size: int = 16,
) -> Dict[str, Any]:
    head.eval()
    indices = ds.splits[split_name]
    records: List[Dict[str, Any]] = []

    for start in range(0, len(indices), batch_size):
        sub = indices[start : start + batch_size]
        batch = build_stage2_batch(ds, s1_cache, sub, device, is_train=False)
        c_x26, c_x17, c_merged, c_rgb = extract_arm_crop_features(
            arm, batch, ds, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger, device
        )
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            out = head(
                c_x26,
                c_x17,
                c_merged,
                c_rgb,
                batch["s1_hm_prior"],
                batch["crop_boxes"],
                batch["s1_peak_logits"],
                batch["s1_pres_logits"],
                batch["text_l0"],
                batch["text_mask"],
                text_tokens_aux=batch["text_l8"],
            )

        s1_l = batch["s1_pres_logits"].float().cpu()
        crop_l = out["crop_pres_logit_bk"].float().cpu()          # [B, 2]
        crop_max_l = crop_l.max(dim=1).values
        final_l = out["final_pres_logit"].float().cpu()
        sel_l = out["crop_select_logits"].float().cpu()           # [B, 2]
        g_boxes = out["global_crop_boxes_xyxy"].float().cpu()     # [B, 2, 2, 4]
        loc_pk = out["local_peak_logits_bk"].float().cpu()        # [B, 2, 2]
        m28_crops = torch.sigmoid(out["top1_per_crop_m28"].float()).cpu()  # [B, 2, 28, 28]

        for bi, ridx in enumerate(sub):
            r = ds.rows[ridx]
            sem_b = sem_map[r["query_text"]]["bucket"] if r["query_text"] in sem_map else (
                "seen_exact" if r["query_text"] in ds.fit_queries else "unseen_semantic_family"
            )
            p_s1 = float(torch.sigmoid(s1_l[bi]).item())
            p_cm = float(torch.sigmoid(crop_max_l[bi]).item())
            p_fin = float(torch.sigmoid(final_l[bi]).item())
            p_b25 = float(torch.sigmoid(0.75 * s1_l[bi] + 0.25 * crop_max_l[bi]).item())
            p_b50 = float(torch.sigmoid(0.50 * s1_l[bi] + 0.50 * crop_max_l[bi]).item())
            p_b75 = float(torch.sigmoid(0.25 * s1_l[bi] + 0.75 * crop_max_l[bi]).item())

            rec: Dict[str, Any] = {
                "row_idx": ridx,
                "is_present": int(r["is_present"]),
                "area_bucket": r["area_bucket"],
                "sem_bucket": sem_b,
                "p_final": p_fin,
                "p_crop_max": p_cm,
                "p_s1": p_s1,
                "p_blend_25": p_b25,
                "p_blend_50": p_b50,
                "p_blend_75": p_b75,
            }
            if r["is_present"] == 1:
                gt = torch.tensor(r["box_xyxy"], dtype=torch.float32)
                win_c = int(sel_l[bi].argmax().item())
                top1_box = g_boxes[bi, win_c, 0]  # [4]
                top1_m28 = m28_crops[bi, win_c]   # [28, 28]

                # Assemble Top-5 boxes: winning crop's top-1 first, then remaining 3 crop peaks + Stage-1 Top-1
                other_c = 1 - win_c
                cand_boxes = torch.stack(
                    [
                        g_boxes[bi, win_c, 0],
                        g_boxes[bi, other_c, 0],
                        g_boxes[bi, win_c, 1],
                        g_boxes[bi, other_c, 1],
                        s1_cache["s1_topk_boxes"][ridx, 0],
                    ],
                    dim=0,
                )
                ious, _ = box_iou_and_giou(cand_boxes, gt.unsqueeze(0).expand_as(cand_boxes))
                rec["top1_iou"] = float(ious[0].item())
                rec["top5_iou"] = float(ious.max().item())
                # Also record crop-oracle IoU (if we knew which of the 2 crops won)
                iou_c0, _ = box_iou_and_giou(g_boxes[bi, 0, 0:1], gt.unsqueeze(0))
                iou_c1, _ = box_iou_and_giou(g_boxes[bi, 1, 0:1], gt.unsqueeze(0))
                rec["crop2_oracle_iou"] = float(max(iou_c0.item(), iou_c1.item()))

                if compute_masks:
                    gt_m = torch.from_numpy(ds.masks_28[ridx]).float() / 255.0
                    pred_c = project_mask28_to_canvas(top1_m28, tuple(top1_box.tolist()), size=112) >= 0.5
                    gt_c = project_mask28_to_canvas(gt_m, r["box_xyxy"], size=112) >= 0.5
                    inter = float((pred_c & gt_c).sum().item())
                    union = float((pred_c | gt_c).sum().item())
                    s_tot = float(pred_c.sum().item() + gt_c.sum().item())
                    rec["e2e_mask_iou"] = inter / union if union > 0 else 0.0
                    rec["e2e_mask_dice"] = (2.0 * inter) / s_tot if s_tot > 0 else 0.0

            records.append(rec)

    res = summarize_records(
        records, split_name, tau=tau, score_key=score_key, calib_target_fpr=calib_target_fpr, compute_masks=compute_masks
    )
    micro_oracle = [r["crop2_oracle_iou"] for r in records if r["area_bucket"] == "micro_<1pct"]
    res["micro"]["crop2_oracle_rec_050"] = float(np.mean([v >= 0.50 for v in micro_oracle])) if micro_oracle else 0.0
    return res


# ---------------------------------------------------------------------------
# Matched-Update Trainer
# ---------------------------------------------------------------------------


def train_and_eval_arm(
    arm: str,
    ds: CachedStage1BDataset,
    s1_cache: Dict[str, Any],
    native_imgs: List[torch.Tensor],
    native_shapes: List[Tuple[int, int]],
    shared_vision: Optional[SharedQwenVisionEncoder],
    s1_last2: QwenLast2BlocksLoRA,
    s1_merger: QwenMergerAdapter,
    cf_sampler: HardSemanticCounterfactualSampler,
    sem_map: Dict[str, Dict[str, Any]],
    device: torch.device,
    *,
    steps: int = 1600,
    eval_every: int = 400,
    batch_size: int = 16,
    n_cf_per_batch: int = 8,
    lr: float = 3e-4,
    wd: float = 4e-2,
    calib_target_fpr: float = 0.015,
    seed: int = 42,
) -> Dict[str, Any]:
    set_seed(seed)
    rng = random.Random(seed)
    cfg = FovealHeadConfig()
    head = FovealCropRefinerHead(cfg).to(device)
    n_params = sum(p.numel() for p in head.parameters() if p.requires_grad)
    print(f"\n================ TRAIN [{arm}] trainable_params={n_params/1e6:.2f}M steps={steps} bs={batch_size} cf={n_cf_per_batch} ================", flush=True)

    optimizer = torch.optim.AdamW(head.parameters(), lr=lr, weight_decay=wd)
    warmup = min(150, steps // 10)

    def lr_mult(step: int) -> float:
        if step < warmup:
            return float(step + 1) / float(max(1, warmup))
        prog = float(step - warmup) / float(max(1, steps - warmup))
        return 0.05 + 0.95 * 0.5 * (1.0 + math.cos(math.pi * prog))

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, lr_mult)

    fit_micro = [i for i in ds.splits["train_fit"] if ds.rows[i]["area_bucket"] == "micro_<1pct"]
    fit_empty = [i for i in ds.splits["train_fit"] if ds.rows[i]["area_bucket"] == "empty"]
    fit_ord = [i for i in ds.splits["train_fit"] if ds.rows[i]["area_bucket"] in ("small_1_5pct", "regular_>5pct")]
    n_micro_b = max(1, int(round(batch_size * 0.45)))
    n_empty_b = max(1, int(round(batch_size * 0.30)))
    n_ord_b = batch_size - n_micro_b - n_empty_b

    best_sel = -1.0
    best_step = 0
    best_state = None
    t0 = time.perf_counter()

    for step in range(1, steps + 1):
        head.train()
        batch_idx = (
            rng.choices(fit_micro, k=n_micro_b)
            + rng.choices(fit_empty, k=n_empty_b)
            + rng.choices(fit_ord, k=n_ord_b)
        )
        batch = build_stage2_batch(ds, s1_cache, batch_idx, device, is_train=True, rng=rng)
        c_x26, c_x17, c_merged, c_rgb = extract_arm_crop_features(
            arm, batch, ds, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger, device
        )

        optimizer.zero_grad(set_to_none=True)
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            out = head(
                c_x26,
                c_x17,
                c_merged,
                c_rgb,
                batch["s1_hm_prior"],
                batch["crop_boxes"],
                batch["s1_peak_logits"],
                batch["s1_pres_logits"],
                batch["text_l0"],
                batch["text_mask"],
                text_tokens_aux=batch["text_l8"],
                gt_local_cxcywh=batch["crop_gt_local_cxcywh"],
            )

            # Build HARD SEMANTIC COUNTERFACTUAL NEGATIVES by reusing POSITIVE crop features with swapped wrong queries!
            pos_crop_coords = torch.nonzero(batch["crop_has_gt"], as_tuple=False)  # [M, 2] -> (bi, c_idx)
            cf_out = None
            cf_pos_logits = None
            if pos_crop_coords.shape[0] > 0 and n_cf_per_batch > 0:
                m_cf = min(n_cf_per_batch, pos_crop_coords.shape[0])
                perm = torch.randperm(pos_crop_coords.shape[0], device=device)[:m_cf]
                sel_pairs = pos_crop_coords[perm]
                bis = sel_pairs[:, 0]
                cis = sel_pairs[:, 1]

                cf_queries = []
                for bi_t, ci_t in zip(bis.tolist(), cis.tolist()):
                    r = ds.rows[batch["indices"][bi_t]]
                    cf_queries.append(cf_sampler.sample_counterfactual(r["img_idx"], r["room_id"], r["query_text"], rng))
                cf_l0, cf_l8, cf_mask = pad_text_batch(ds.text_cache, cf_queries, device)

                cf_out = head.forward_single_crops(
                    c_x26[bis, cis],
                    c_x17[bis, cis],
                    c_merged[bis, cis],
                    c_rgb[bis, cis],
                    batch["s1_hm_prior"][bis, cis],
                    batch["crop_boxes"][bis, cis],
                    cf_l0,
                    cf_mask,
                    text_tokens_aux=cf_l8,
                    run_boxes_and_masks=False,
                )
                cf_pos_logits = out["crop_pres_logit_bk"][bis, cis]

            losses = compute_foveal_loss(
                out,
                is_present=batch["is_present"],
                crop_has_gt=batch["crop_has_gt"],
                crop_local_boxes_list=batch["crop_local_boxes_list"],
                crop_gt_local_xyxy=batch["crop_gt_local_xyxy"],
                crop_gt_m28=batch["crop_gt_m28"],
                crop_gt_m48=batch["crop_gt_m48"],
                is_micro=batch["is_micro"],
                cf_outputs=cf_out,
                cf_pos_crop_logits=cf_pos_logits,
            )

        losses["loss"].backward()
        torch.nn.utils.clip_grad_norm_(head.parameters(), 1.0)
        optimizer.step()
        scheduler.step()

        if step == 1 or step % 200 == 0:
            el = time.perf_counter() - t0
            print(
                f"[{arm}] step={step:4d}/{steps} loss={losses['loss'].item():.3f} "
                f"(hm={losses['loss_hm'].item():.2f} box={losses['loss_box'].item():.2f} "
                f"roi={losses['loss_roi'].item():.2f} m28={losses['loss_m28'].item():.2f} "
                f"cp={losses['loss_crop_pres'].item():.2f} sel={losses['loss_select'].item():.2f} "
                f"gp={losses['loss_global_pres'].item():.2f} cf={losses['loss_cf'].item():.2f}) t={el:.1f}s",
                flush=True,
            )

        if step % eval_every == 0 or step == steps:
            cal = evaluate_stage2_arm(
                arm, head, ds, s1_cache, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger,
                sem_map, "thresh_calib", device, tau=None, score_key=None, calib_target_fpr=calib_target_fpr, compute_masks=False,
            )
            sel_score = (
                0.25 * cal["auroc_selected"]
                + 0.15 * cal["pos_tpr"]
                + 0.40 * cal["micro"]["top1_rec_050"]
                + 0.20 * cal["ordinary"]["top1_rec_050"]
            )
            print(
                f"  [CALIB {arm} step={step}] key={cal['score_key']} tau={cal['tau']:.3f} "
                f"AUROC={cal['auroc_selected']*100:.2f}% (crop_only={cal['aurocs_by_key']['p_crop_max']*100:.2f}%) "
                f"FPR={cal['empty_fpr']*100:.2f}% TPR={cal['pos_tpr']*100:.2f}% | "
                f"micro t1@50={cal['micro']['top1_rec_050']*100:.2f}% (oracle2={cal['micro']['crop2_oracle_rec_050']*100:.2f}%) "
                f"ord t1@50={cal['ordinary']['top1_rec_050']*100:.2f}% | sel={sel_score:.4f}",
                flush=True,
            )
            if sel_score > best_sel:
                best_sel = sel_score
                best_step = step
                best_state = {k: v.cpu().clone() for k, v in head.state_dict().items()}

    train_secs = time.perf_counter() - t0
    assert best_state is not None
    head.load_state_dict(best_state)
    torch.save({"head": best_state, "cfg": vars(cfg), "arm": arm, "best_step": best_step}, OUT_DIR / f"{arm}_best.pt")

    # Full calib (with masks) -> single-shot frozen-tau eval_dev!
    cal_full = evaluate_stage2_arm(
        arm, head, ds, s1_cache, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger,
        sem_map, "thresh_calib", device, tau=None, score_key=None, calib_target_fpr=calib_target_fpr, compute_masks=True,
    )
    ev_full = evaluate_stage2_arm(
        arm, head, ds, s1_cache, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger,
        sem_map, "eval_dev", device, tau=cal_full["tau"], score_key=cal_full["score_key"], compute_masks=True,
    )
    return {
        "arm": arm,
        "trainable_params": int(n_params),
        "best_step": best_step,
        "train_seconds": float(train_secs),
        "thresh_calib": cal_full,
        "eval_dev": ev_full,
    }


def print_eval_summary(tag: str, ev: Dict[str, Any]) -> None:
    u_ex = ev["unseen_exact"]
    u_sem = ev["unseen_semantic_family"]
    u_par = ev["unseen_paraphrase_subtype"]
    print(
        f"\n>>> [EVAL_DEV: {tag}] (key={ev['score_key']}, tau={ev['tau']:.4f}) <<<\n"
        f"  Presence AUROC: {ev['auroc_selected']*100:.2f}% { {k: round(v*100,2) for k,v in ev['aurocs_by_key'].items()} }\n"
        f"  Empty FPR: {ev['empty_fpr']*100:.2f}% ({ev['empty_fp_count']}/{ev['n_empty']}) | "
        f"Pos TPR@tau: {ev['pos_tpr']*100:.2f}% (Prec={ev['precision']*100:.2f}%) | TPR@5%FPR: {ev['tpr_at_exact_5pct_fpr']*100:.2f}%\n"
        f"  MICRO (<1%, n={ev['micro']['n']}): "
        f"Top1@25={ev['micro']['top1_rec_025']*100:.2f}% | Top1@50={ev['micro']['top1_rec_050']*100:.2f}% | Top1@70={ev['micro']['top1_rec_070']*100:.2f}% | "
        f"Top5@50={ev['micro']['top5_rec_050']*100:.2f}% | E2E@25={ev['micro']['e2e_rec_025']*100:.2f}% | E2E@50={ev['micro']['e2e_rec_050']*100:.2f}% | "
        f"mIoU={ev['micro']['mean_top1_iou']:.4f} | MaskDice={ev['micro'].get('e2e_mask_dice', 0.0):.4f}\n"
        f"  ORDINARY (n={ev['ordinary']['n']}): "
        f"Top1@50={ev['ordinary']['top1_rec_050']*100:.2f}% | Top1@70={ev['ordinary']['top1_rec_070']*100:.2f}% | "
        f"E2E@50={ev['ordinary']['e2e_rec_050']*100:.2f}% | mIoU={ev['ordinary']['mean_top1_iou']:.4f}\n"
        f"  QUERY SPLITS (AUROC within / pos-vs-all-empty | Top1@50):\n"
        f"    Seen exact (n={ev['seen_exact']['n_all']}): {ev['seen_exact']['auroc_within']*100:.2f}% | Top1@50={ev['seen_exact']['top1_rec_050']*100:.2f}%\n"
        f"    Unseen exact (n={u_ex['n_all']}, p={u_ex['n_pos']}/neg={u_ex['n_neg']}): "
        f"{(u_ex['auroc_within'] or 0)*100:.2f}% / {(u_ex['auroc_pos_vs_all_empty'] or 0)*100:.2f}% | Top1@50={u_ex['top1_rec_050']*100:.2f}%\n"
        f"    Unseen paraphrase/subtype (n={u_par['n_all']}, p={u_par['n_pos']}/neg={u_par['n_neg']}): "
        f"{(u_par['auroc_within'] or 0)*100:.2f}% / {(u_par['auroc_pos_vs_all_empty'] or 0)*100:.2f}% | Top1@50={u_par['top1_rec_050']*100:.2f}%\n"
        f"    Unseen SEMANTIC FAMILY (n={u_sem['n_all']}, p={u_sem['n_pos']}/neg={u_sem['n_neg']}): "
        f"{(u_sem['auroc_within'] or 0)*100:.2f}% / {(u_sem['auroc_pos_vs_all_empty'] or 0)*100:.2f}% | Top1@50={u_sem['top1_rec_050']*100:.2f}%",
        flush=True,
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", type=int, default=1600)
    ap.add_argument("--eval-every", type=int, default=400)
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--n-cf", type=int, default=8)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--calib-fpr", type=float, default=0.015)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    device = torch.device("cuda")
    t_start = time.perf_counter()

    # 1. Load frozen Stage-1 `ab_640_premerge_lora_last2` & verify ZeroLeakSplitGuard
    ds, s1_model, s1_merger, s1_last2 = load_stage1_ab640(device)
    guard = ZeroLeakSplitGuard()
    guard.verify_all_canaries()
    assert len(ds.fit_rooms & ds.calib_rooms) == 0 and len(ds.fit_rooms & ds.eval_rooms) == 0 and len(ds.calib_rooms & ds.eval_rooms) == 0
    seen_caps = set()
    for r in ds.rows:
        if r["capture_id"] not in seen_caps:
            guard.assert_clean(r["capture_id"], room_id=r["room_id"])
            seen_caps.add(r["capture_id"])
    print(f"[GUARD] ZeroLeakSplitGuard verified ({guard.guard_sha256[:16]})", flush=True)

    # 2. Build semantic-family unseen query partition & train_fit counterfactual sampler
    eval_queries = set(ds.rows[i]["query_text"] for i in ds.splits["eval_dev"])
    sem_map = classify_eval_queries_semantic(ds.fit_queries, eval_queries, ds.text_cache)
    sem_counts = defaultdict(int)
    for ridx in ds.splits["eval_dev"]:
        sem_counts[sem_map[ds.rows[ridx]["query_text"]]["bucket"]] += 1
    print(f"[SEM_SPLIT] eval_dev rows by semantic bucket: {dict(sem_counts)}", flush=True)
    sem_novel_qs = sorted(q for q, v in sem_map.items() if v["is_semantic_unseen"])
    print(f"[SEM_SPLIT] Truly novel semantic-family queries ({len(sem_novel_qs)}): {sem_novel_qs}", flush=True)
    (OUT_DIR / "semantic_query_split.json").write_text(json.dumps(sem_map, indent=2))

    cf_sampler = HardSemanticCounterfactualSampler(ds.rows, ds.splits["train_fit"], ds.text_cache)

    # 3. Precompute Stage-1 outputs + preload native RGB frames + load single shared `m544` Qwen3_5VisionModel
    s1_cache = precompute_stage1_outputs(ds, s1_model, s1_merger, s1_last2, device)
    # Free Stage-1 head (keep s1_last2 + s1_merger for Arm A)
    del s1_model
    torch.cuda.empty_cache()

    native_imgs, native_shapes = preload_native_rgb(ds.meta["unique_images"])

    # Evaluate Stage-1 Baseline with exact same semantic split & thresh_calib target FPR
    base_cal = evaluate_stage1_baseline(ds, s1_cache, sem_map, "thresh_calib", tau=None, calib_target_fpr=args.calib_fpr)
    base_ev = evaluate_stage1_baseline(ds, s1_cache, sem_map, "eval_dev", tau=base_cal["tau"], calib_target_fpr=args.calib_fpr)
    print_eval_summary("Stage1_ab640_Baseline", base_ev)

    # 4. Run Arm A (`Control_RoI_Refine`) — matched steps, zero second ViT pass!
    res_a = train_and_eval_arm(
        "arm_a_roi", ds, s1_cache, native_imgs, native_shapes, None, s1_last2, s1_merger, cf_sampler, sem_map, device,
        steps=args.steps, eval_every=args.eval_every, batch_size=args.batch_size, n_cf_per_batch=args.n_cf,
        lr=args.lr, calib_target_fpr=args.calib_fpr, seed=args.seed,
    )
    print_eval_summary("Arm_A_Control_RoI_Refine", res_a["eval_dev"])

    # 5. Load single shared `m544` `Qwen3_5VisionModel` (with exact same `ab_640` LoRA adapters!) & run Arm B!
    shared_vision = SharedQwenVisionEncoder.from_m544(
        QWEN_DIR, device=device, dtype=torch.bfloat16,
        ab_ckpt_path=QMG_DIR / "runs" / "ab_640_premerge_lora_last2" / "best_ckpt.pt",
        lora_rank=16,
    )
    print("[SHARED_VIT] Loaded single shared m544 Qwen3_5VisionModel + ab_640 LoRA weights (0 duplicate ViTs)", flush=True)

    res_b = train_and_eval_arm(
        "arm_b_foveal", ds, s1_cache, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger, cf_sampler, sem_map, device,
        steps=args.steps, eval_every=args.eval_every, batch_size=args.batch_size, n_cf_per_batch=args.n_cf,
        lr=args.lr, calib_target_fpr=args.calib_fpr, seed=args.seed,
    )
    print_eval_summary("Arm_B_Foveal_SharedViT_2Crop", res_b["eval_dev"])

    results = {
        "args": vars(args),
        "guard_sha256": guard.guard_sha256,
        "total_wall_seconds": float(time.perf_counter() - t_start),
        "baseline_stage1_ab640": {"thresh_calib": base_cal, "eval_dev": base_ev},
        "arm_a_control_roi": res_a,
        "arm_b_foveal_shared_vit": res_b,
    }
    out_json = OUT_DIR / "ab_results.json"
    out_json.write_text(json.dumps(results, indent=2))
    print(f"\n[DONE] Total wall={results['total_wall_seconds']:.1f}s -> Saved {out_json}", flush=True)


if __name__ == "__main__":
    main()
