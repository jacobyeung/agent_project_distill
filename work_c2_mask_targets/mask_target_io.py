#!/usr/bin/env python3
"""Compact masklet erosion, box-canonical 28x28 & full-frame 56x56 extraction, and NPZ IO.

Aligned pixel-for-pixel with `spatial_v2/native_slots.py::build_differentiable_box_grid`:
  - `box_1000` is `[y1, x1, y2, x2]` in `0..1000` (normalized `cx, cy, w, h` in `(0, 1)`).
  - `mask_28x28` is sampled via `F.grid_sample` over the exact normalized box affine grid
    with `mode="bilinear", padding_mode="zeros", align_corners=False`, matching
    `GeoControlSlots` (`native_slots.py:95-119`).
  - `mask_56x56` is area-averaged (`F.adaptive_avg_pool2d`) full-frame coarse mask for
    the multiscale full-frame recovery path in `native_slots.py`.
  - Both masks are stored quantized as `uint8` (`0..255`, representing `[0.0, 1.0]`) inside
    compressed per-capture `.npz` archives (`masks/<capture_stub>.npz`).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import torch
import torch.nn.functional as F

PYEXTRA = Path("/scratch/jjyeung/orch_n30/lever8/j1/pyextra")
if str(PYEXTRA) not in sys.path:
    sys.path.insert(0, str(PYEXTRA))

from scipy.ndimage import binary_erosion

CANON_H = 240
CANON_W = 320
CANON_PIXELS = CANON_H * CANON_W  # 76,800

MICRO_AREA_THRESH = 0.01   # <1% of frame (<768 px on 240x320)
SMALL_AREA_THRESH = 0.05   # 1-5% of frame (768..3839 px)

MIN_ERODED_PIXELS = 4
MAX_BOX_FILL_RATIO = 0.90  # Strict non-rectangularity floor (rejects degenerate box fills)


def box_1000_to_cxcywh(box_1000: List[int] | Tuple[int, int, int, int]) -> List[float]:
    """Convert `[y1, x1, y2, x2]` in `0..1000` to normalized `[cx, cy, w, h]` in `(0, 1)`."""
    y1, x1, y2, x2 = [float(v) / 1000.0 for v in box_1000]
    y1 = max(0.0, min(1.0, y1))
    x1 = max(0.0, min(1.0, x1))
    y2 = max(y1 + 1e-4, min(1.0, y2))
    x2 = max(x1 + 1e-4, min(1.0, x2))
    cx = 0.5 * (x1 + x2)
    cy = 0.5 * (y1 + y2)
    bw = max(1e-4, x2 - x1)
    bh = max(1e-4, y2 - y1)
    return [cx, cy, bw, bh]


def xyxy_norm_to_box_1000(xyxy: List[float] | Tuple[float, float, float, float]) -> List[int]:
    """Convert normalized `[x0, y0, x1, y1]` in `[0, 1]` to `[y1, x1, y2, x2]` in `0..1000`."""
    x0, y0, x1, y1 = [float(v) for v in xyxy]
    iy1 = max(0, min(999, int(round(y0 * 1000.0))))
    ix1 = max(0, min(999, int(round(x0 * 1000.0))))
    iy2 = max(iy1 + 1, min(1000, int(round(y1 * 1000.0))))
    ix2 = max(ix1 + 1, min(1000, int(round(x1 * 1000.0))))
    return [iy1, ix1, iy2, ix2]


def classify_area_bucket(mask_area_frac: float, is_present: int) -> str:
    if is_present == 0:
        return "empty"
    if mask_area_frac < MICRO_AREA_THRESH:
        return "micro_<1pct"
    if mask_area_frac < SMALL_AREA_THRESH:
        return "small_1_5pct"
    return "regular_>5pct"


def sampling_tag_for_bucket(area_bucket: str) -> str:
    if area_bucket == "empty":
        return "empty_hardneg_30"
    if area_bucket == "micro_<1pct":
        return "micro_pos_40"
    return "ordinary_pos_30"


def build_box_sampling_grid(box_cxcywh: List[float], mask_size: int = 28) -> torch.Tensor:
    """Exact replica of `spatial_v2.native_slots.build_differentiable_box_grid` for a single box.

    Returns `[1, mask_size, mask_size, 2]` grid in `[-1, 1]` for `F.grid_sample(..., align_corners=False)`.
    """
    cx = float(box_cxcywh[0]) * 2.0 - 1.0
    cy = float(box_cxcywh[1]) * 2.0 - 1.0
    bw = float(box_cxcywh[2])  # half-span in [-1, 1] equals normalized w
    bh = float(box_cxcywh[3])

    lin = torch.linspace(-1.0, 1.0, mask_size, dtype=torch.float32)
    gy, gx = torch.meshgrid(lin, lin, indexing="ij")
    grid_x = cx + bw * gx
    grid_y = cy + bh * gy
    return torch.stack([grid_x, grid_y], dim=-1).unsqueeze(0)  # [1, M, M, 2]


def extract_box_masklet_28x28(soft_eroded_hw: np.ndarray, box_1000: List[int]) -> np.ndarray:
    """Sample canonical `28x28` soft masklet inside `box_1000` matching `native_slots.py`."""
    cxcywh = box_1000_to_cxcywh(box_1000)
    grid = build_box_sampling_grid(cxcywh, mask_size=28)
    src = torch.from_numpy(soft_eroded_hw.astype(np.float32))[None, None]  # [1, 1, H, W]
    sampled = F.grid_sample(src, grid, mode="bilinear", padding_mode="zeros", align_corners=False)
    return sampled[0, 0].clamp(0.0, 1.0).numpy()


def extract_coarse_mask_56x56(soft_eroded_hw: np.ndarray) -> np.ndarray:
    """Area-pooled full-frame `56x56` coarse soft foreground mask for `native_slots.py`."""
    src = torch.from_numpy(soft_eroded_hw.astype(np.float32))[None, None]
    pooled = F.adaptive_avg_pool2d(src, (56, 56))
    return pooled[0, 0].clamp(0.0, 1.0).numpy()


def encode_uint8_mask(mask_f32: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(mask_f32 * 255.0), 0, 255).astype(np.uint8)


def decode_uint8_mask(mask_u8: np.ndarray) -> np.ndarray:
    return mask_u8.astype(np.float32) / 255.0


def mask_iou_bool(a: np.ndarray, b: np.ndarray) -> float:
    inter = int(np.logical_and(a, b).sum())
    union = int(np.logical_or(a, b).sum())
    return float(inter) / float(union) if union > 0 else 0.0


def erode_and_filter_mask(
    logits_native_hw: torch.Tensor | np.ndarray,
    box_1000: List[int],
    *,
    target_hw: Optional[Tuple[int, int]] = None,
    gt_mask_hw: Optional[np.ndarray] = None,
    min_eroded_pixels: int = MIN_ERODED_PIXELS,
    max_fill_ratio: float = MAX_BOX_FILL_RATIO,
    min_raw_gt_iou: Optional[float] = None,
) -> Dict[str, Any]:
    """Upsample SAM 3 native mask logits to the capture's actual canonical `(H, W)` (e.g.
    `240x320` landscape or `320x240` portrait ARKit), clip to `box_1000`, apply 1-px
    morphological erosion, validate foreground area (`>0`, `>=min_eroded_pixels`, `<0.90`
    of box area), and produce compact `28x28` + `56x56` uint8 soft masklets.
    """
    if isinstance(logits_native_hw, np.ndarray):
        logits_t = torch.from_numpy(logits_native_hw.astype(np.float32))
    else:
        logits_t = logits_native_hw.detach().float().cpu()

    if target_hw is not None:
        h_tgt, w_tgt = int(target_hw[0]), int(target_hw[1])
    elif gt_mask_hw is not None:
        h_tgt, w_tgt = int(gt_mask_hw.shape[0]), int(gt_mask_hw.shape[1])
    else:
        h_tgt, w_tgt = CANON_H, CANON_W
    total_pixels = h_tgt * w_tgt

    logits_canon = F.interpolate(
        logits_t[None, None],
        size=(h_tgt, w_tgt),
        mode="bilinear",
        align_corners=False,
    )[0, 0]
    prob_canon = torch.sigmoid(logits_canon).numpy()
    bin_canon = (logits_canon.numpy() > 0.0)

    y1, x1, y2, x2 = [int(v) for v in box_1000]
    bx1 = max(0, min(w_tgt - 1, int(round(x1 * w_tgt / 1000.0))))
    bx2 = max(bx1 + 1, min(w_tgt, int(round(x2 * w_tgt / 1000.0))))
    by1 = max(0, min(h_tgt - 1, int(round(y1 * h_tgt / 1000.0))))
    by2 = max(by1 + 1, min(h_tgt, int(round(y2 * h_tgt / 1000.0))))
    box_area_px = max(1, (bx2 - bx1) * (by2 - by1))

    m_clip = np.zeros((h_tgt, w_tgt), dtype=bool)
    m_clip[by1:by2, bx1:bx2] = bin_canon[by1:by2, bx1:bx2]
    raw_px = int(m_clip.sum())
    raw_fill_ratio = float(raw_px) / float(box_area_px)

    # 1-px morphological erosion (4-connected cross kernel)
    m_eroded = binary_erosion(m_clip, iterations=1) if raw_px > 0 else np.zeros_like(m_clip)
    eroded_px = int(m_eroded.sum())
    eroded_fill_ratio = float(eroded_px) / float(box_area_px)
    mask_area_frac = float(eroded_px) / float(total_pixels)

    sam3_gt_iou_raw: Optional[float] = None
    sam3_gt_iou_eroded: Optional[float] = None
    if gt_mask_hw is not None:
        gt_b = gt_mask_hw.astype(bool)
        sam3_gt_iou_raw = round(mask_iou_bool(m_clip, gt_b), 4)
        sam3_gt_iou_eroded = round(mask_iou_bool(m_eroded, gt_b), 4)

    # Strict quality filters (NEVER fall back to raw rectangle fill!)
    reject_reason: Optional[str] = None
    if raw_px == 0:
        reject_reason = "empty_sam3_mask_in_box"
    elif eroded_px < min_eroded_pixels:
        reject_reason = "empty_after_1px_erosion"
    elif eroded_fill_ratio >= max_fill_ratio:
        reject_reason = "degenerate_rectangular_fill_ge_090"
    elif min_raw_gt_iou is not None and sam3_gt_iou_raw is not None and sam3_gt_iou_raw < min_raw_gt_iou:
        reject_reason = f"low_sam3_gt_iou_lt_{min_raw_gt_iou:.2f}"

    if reject_reason is not None:
        return {
            "accepted": False,
            "reject_reason": reject_reason,
            "raw_px": raw_px,
            "eroded_px": eroded_px,
            "box_area_px": box_area_px,
            "raw_fill_ratio": round(raw_fill_ratio, 4),
            "box_mask_fill_ratio": round(eroded_fill_ratio, 4),
            "mask_area_frac": round(mask_area_frac, 6),
            "sam3_gt_iou_raw": sam3_gt_iou_raw,
            "sam3_gt_iou_eroded": sam3_gt_iou_eroded,
        }

    # Soft eroded foreground probability (strictly 0 outside 1-px eroded binary mask)
    soft_eroded = prob_canon * m_eroded.astype(np.float32)
    m28_f32 = extract_box_masklet_28x28(soft_eroded, box_1000)
    m56_f32 = extract_coarse_mask_56x56(soft_eroded)

    # Guard against numerical edge case where 28x28 resampled binary fill >= 0.95
    m28_fill = float((m28_f32 > 0.5).mean())
    if m28_fill >= 0.95 or float(m28_f32.max()) <= 0.0:
        return {
            "accepted": False,
            "reject_reason": "degenerate_28x28_masklet_fill",
            "raw_px": raw_px,
            "eroded_px": eroded_px,
            "box_area_px": box_area_px,
            "raw_fill_ratio": round(raw_fill_ratio, 4),
            "box_mask_fill_ratio": round(eroded_fill_ratio, 4),
            "mask_area_frac": round(mask_area_frac, 6),
            "sam3_gt_iou_raw": sam3_gt_iou_raw,
            "sam3_gt_iou_eroded": sam3_gt_iou_eroded,
        }

    return {
        "accepted": True,
        "reject_reason": None,
        "raw_px": raw_px,
        "eroded_px": eroded_px,
        "box_area_px": box_area_px,
        "raw_fill_ratio": round(raw_fill_ratio, 4),
        "box_mask_fill_ratio": round(eroded_fill_ratio, 4),
        "mask_28x28_fill_ratio": round(m28_fill, 4),
        "mask_area_frac": round(mask_area_frac, 6),
        "sam3_gt_iou_raw": sam3_gt_iou_raw,
        "sam3_gt_iou_eroded": sam3_gt_iou_eroded,
        "mask_28x28_u8": encode_uint8_mask(m28_f32),
        "mask_56x56_u8": encode_uint8_mask(m56_f32),
    }


def load_mask_target(row: Dict[str, Any]) -> Tuple[np.ndarray, np.ndarray]:
    """Decode `(mask_28x28_f32, mask_56x56_f32)` in `[0.0, 1.0]` for any manifest row."""
    npz_path = Path(row["mask_28x28_npz"])
    idx = int(row["mask_npz_index"])
    with np.load(npz_path, allow_pickle=False) as z:
        m28 = decode_uint8_mask(z["mask_28x28"][idx])
        m56 = decode_uint8_mask(z["mask_56x56"][idx])
    return m28, m56


class Stage1BMaskTargetReader:
    """Fast cached reader for Stage-1B (`native_slots.py`) grounding distillation targets."""

    def __init__(self, manifest_jsonl: str | Path) -> None:
        self.manifest_path = Path(manifest_jsonl).resolve()
        self.rows: List[Dict[str, Any]] = [
            json.loads(line) for line in self.manifest_path.read_text().splitlines() if line.strip()
        ]
        self._npz_cache: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}

    def __len__(self) -> int:
        return len(self.rows)

    def get_masks(self, index: int) -> Tuple[np.ndarray, np.ndarray]:
        row = self.rows[index]
        p = row["mask_28x28_npz"]
        if p not in self._npz_cache:
            with np.load(p, allow_pickle=False) as z:
                self._npz_cache[p] = (z["mask_28x28"].copy(), z["mask_56x56"].copy())
        arr28, arr56 = self._npz_cache[p]
        idx = int(row["mask_npz_index"])
        return decode_uint8_mask(arr28[idx]), decode_uint8_mask(arr56[idx])
