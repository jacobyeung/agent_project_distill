#!/usr/bin/env python3
"""Offline C2-LoRA SAM 3 (1008x1008) Eroded Masklet & Verified Empty-Frame Target Builder.

Produces zero-leak Stage-1B (`native_slots.py`) grounding distillation targets under:
  `/scratch/jjyeung/orch_home_distill/stage1b_mask_targets/`

Combines three clean, train-only K1 streams (0 overlap with K1-heldout, DEV-MASK 117,
BENCH_v2, R0-dev, R0-rl, dev-S1, withheld-80, ReSTI scene0000..0149, VSTI-450):
  (a) `e05_v2_c2_eroded`:   E05 v2 (`v2_s1` + snapshot of `v2_s2`) `consensus_box_1000` ->
                            offline C2-LoRA SAM 3 (`final_c2_lora.pt`) box-prompted 1008x1008
                            mask extraction + 1-px erosion + strict `<0.90` fill-ratio filter.
  (b) `k1_gt_c2_verified`:  K1 train projected GT masks (heavy `<1%` micro-positives & clutter
                            across all 233 clean captures / 214 rooms) -> C2-LoRA SAM 3
                            box-prompted mask extraction + GT alignment check + 1-px erosion +
                            `<0.90` fill-ratio filter.
  (c) `k1_empty_hardneg`:   K1 train GT-verified empty-frame hard negatives (~70% in-capture
                            frame-absent, ~30% cross-capture indoor absent) guarded by
                            semantic/synonym/token-overlap exclusion + C2-LoRA presence score.

Output mix (exact Astra 6.2 line 61 balance inside BOTH `train` and room-disjoint `train_dev`):
  ~40% micro-positive (`<1%` area), ~30% verified empty hard-negatives, ~30% ordinary/clutter positives.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import sys
import time
import types
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
import torch
from PIL import Image

PYEXTRA = Path("/scratch/jjyeung/orch_n30/lever8/j1/pyextra")
SAM3_SRC = Path("/scratch/jjyeung/b01ec87a6f29b/d/s/sam3")
ORCH_HOME = Path("/scratch/jjyeung/orch_home_distill")
J1_KIT = Path("/scratch/jjyeung/orch_n30/lever8/j1/kit")
WORK_DIR = ORCH_HOME / "work_c2_mask_targets"

for _p in (PYEXTRA, SAM3_SRC, ORCH_HOME, J1_KIT, WORK_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

_tm = types.ModuleType("torchmetrics")
_tm.functional = types.SimpleNamespace(
    f1_score=lambda preds, target, **kw: torch.tensor(0.0, device=preds.device)
)
sys.modules.setdefault("torchmetrics", _tm)

import j1_common as G
from sam3.model.data_misc import FindStage
from sam3.model_builder import build_sam3_image_model
from work_c2_sam3.train_c2_sam3_lora import (
    COMMON_INDOOR_NEGATIVES,
    attach_c2_lora_and_heads,
    preprocess_pil_for_sam3,
)

from mask_target_io import (
    CANON_H,
    CANON_PIXELS,
    CANON_W,
    MICRO_AREA_THRESH,
    box_1000_to_cxcywh,
    classify_area_bucket,
    erode_and_filter_mask,
    sampling_tag_for_bucket,
    xyxy_norm_to_box_1000,
)
from split_guard import load_verified_k1_train_and_dev_split

DEFAULT_C2_CKPT = Path("/scratch/jjyeung/orch_home_distill/work_c2_sam3/run_v1/final_c2_lora.pt")
DEFAULT_E05_S1 = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s1/v2_s1_boxes.jsonl")
DEFAULT_E05_S2 = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s2/v2_s2_boxes.jsonl")
DEFAULT_OUT_DIR = Path("/scratch/jjyeung/orch_home_distill/stage1b_mask_targets")

# Background/stuff/annotation-artifact labels excluded from K1 positives & empty hard negatives
EXCLUDED_STUFF_OR_JUNK_LABELS: Set[str] = {
    "wall", "walls", "floor", "ceiling", "object", "objects", "remove", "split",
    "invalid", "none", "unknown", "unlabeled", "otherfurniture", "otherprop",
    "otherstructure", "structure", "miscellaneous", "misc", "background", "clutter",
    "doorframe", "door frame", "window frame", "doorway", "windowsill", "window sill",
    "pipe", "pipes", "electrical duct", "cord duct", "ceiling beam", "beam", "column",
    "pillar", "molding", "baseboard", "trim", "railing", "stairs",
}

# Symmetric semantic synonym groups used to prevent false-negative collisions in empty hard negatives
SYNONYM_GROUPS: List[Set[str]] = [
    {"radiator", "heater", "wall heater", "heating radiator", "space heater"},
    {"refrigerator", "fridge", "mini fridge", "freezer"},
    {"sofa", "couch", "loveseat", "sectional"},
    {"tv", "television", "tv monitor", "monitor", "computer monitor", "screen", "display"},
    {"trash can", "trash bin", "garbage can", "garbage bin", "waste bin", "wastebasket", "bin", "recycling bin"},
    {"washbasin", "sink", "bathroom sink", "kitchen sink", "basin", "vanity"},
    {"chair", "office chair", "armchair", "desk chair", "swivel chair", "dining chair", "lounge chair", "stool", "bar stool", "folding chair"},
    {"table", "coffee table", "dining table", "side table", "nightstand", "bedside table", "desk", "end table", "console table", "work table"},
    {"cabinet", "kitchen cabinet", "kitchen cabinets", "storage cabinet", "bathroom cabinet", "wardrobe", "closet", "dresser", "cupboard", "shelf", "bookshelf", "shelving", "bookcase", "drawer", "chest of drawers"},
    {"bag", "backpack", "paper bag", "handbag", "tote bag", "plastic bag", "suitcase", "luggage", "gym bag"},
    {"lamp", "ceiling lamp", "ceiling light", "floor lamp", "table lamp", "desk lamp", "wall lamp", "light", "light fixture"},
    {"book", "books", "notebook", "magazine", "binder", "folder", "file folder"},
    {"shoe", "shoes", "slipper", "slippers", "boot", "boots", "sneaker", "sneakers"},
    {"pillow", "pillows", "cushion", "cushions"},
    {"blanket", "bedsheet", "comforter", "duvet", "quilt", "throw blanket"},
    {"mug", "cup", "coffee mug", "teacup", "glass", "tumbler", "water bottle", "bottle"},
    {"plant", "potted plant", "houseplant", "flower pot", "plant pot", "vase"},
    {"curtain", "curtains", "blinds", "window blinds", "shower curtain", "drapes"},
    {"picture", "painting", "poster", "artwork", "photo", "wall art", "framed picture"},
    {"towel", "bath towel", "hand towel", "dish towel", "kitchen towel"},
    {"power socket", "power sockets", "outlet", "electrical outlet", "light switch", "switch", "socket"},
    {"oven", "stove", "range", "cooktop", "microwave"},
    {"washer", "washing machine", "dryer", "laundry machine"},
    {"counter", "kitchen counter", "countertop", "island", "kitchen island"},
    {"clothes", "clothing", "jacket", "coat", "shirt", "pants", "sweater", "hoodie"},
    {"bed", "mattress", "bunk bed", "futon"},
    {"door", "closet door", "cabinet door", "sliding door", "glass door"},
    {"box", "cardboard box", "storage box", "container", "crate", "basket", "bin"},
    {"toilet", "urinal", "bidet"},
    {"bathtub", "tub", "shower", "shower stall"},
    {"laptop", "computer", "pc", "desktop", "computer tower", "keyboard", "mouse"},
]

_LABEL_TO_GROUPS: Dict[str, Set[int]] = defaultdict(set)
for _gid, _grp in enumerate(SYNONYM_GROUPS):
    for _term in _grp:
        _LABEL_TO_GROUPS[_term.strip().lower()].add(_gid)

CLEAN_CROSS_CAPTURE_NEGATIVES: List[str] = sorted(
    {
        x.strip().lower()
        for x in COMMON_INDOOR_NEGATIVES
        if x.strip().lower() not in EXCLUDED_STUFF_OR_JUNK_LABELS
        and x.strip().lower() not in {"window", "door", "curtain", "blinds"}
    }
)


def _norm_token(tok: str) -> str:
    tok = tok.strip().lower()
    if len(tok) > 4 and tok.endswith("es"):
        return tok[:-2]
    if len(tok) > 3 and tok.endswith("s"):
        return tok[:-1]
    return tok


def _label_tokens(label: str) -> Set[str]:
    parts = re.findall(r"[a-z0-9]+", label.lower())
    return {_norm_token(p) for p in parts if len(p) >= 3}


def _label_groups(label: str) -> Set[int]:
    lbl = label.strip().lower()
    g = set(_LABEL_TO_GROUPS.get(lbl, set()))
    # Also check singularized form
    if lbl.endswith("s") and len(lbl) > 3:
        g.update(_LABEL_TO_GROUPS.get(lbl[:-1], set()))
    for tok in _label_tokens(lbl):
        g.update(_LABEL_TO_GROUPS.get(tok, set()))
    return g


def is_semantically_conflicting(candidate: str, present_labels: Set[str]) -> bool:
    """Return True if `candidate` matches, shares a synonym group with, or shares a content token
    with ANY label in `present_labels` (strict semantic safety for empty hard negatives).
    """
    c_clean = candidate.strip().lower()
    if not c_clean:
        return True
    c_toks = _label_tokens(c_clean)
    c_grps = _label_groups(c_clean)

    for p in present_labels:
        p_clean = p.strip().lower()
        if not p_clean:
            continue
        if c_clean == p_clean or c_clean in p_clean or p_clean in c_clean:
            return True
        if c_toks & _label_tokens(p_clean):
            return True
        if c_grps & _label_groups(p_clean):
            return True
    return False


def compute_auroc(labels: List[int], scores: List[float]) -> float:
    y = np.asarray(labels, dtype=np.int32)
    s = np.asarray(scores, dtype=np.float64)
    pos = s[y == 1]
    neg = s[y == 0]
    if len(pos) == 0 or len(neg) == 0:
        return 0.0
    diff = pos[:, None] - neg[None, :]
    wins = np.sum(diff > 0) + 0.5 * np.sum(diff == 0)
    return float(wins / (len(pos) * len(neg)))


def calibrate_fpr_threshold(labels: List[int], scores: List[float], max_fpr: float = 0.05) -> Dict[str, Any]:
    """Find lowest threshold `tau` on `scores` achieving empty-frame FPR <= `max_fpr` on `train_dev`."""
    y = np.asarray(labels, dtype=np.int32)
    s = np.asarray(scores, dtype=np.float64)
    pos = s[y == 1]
    neg = s[y == 0]
    if len(pos) == 0 or len(neg) == 0:
        return {"tau": 0.5, "fpr_pct": 0.0, "tpr_pct": 0.0, "precision_pct": 0.0}

    grid = sorted(set(np.round(np.linspace(0.01, 0.99, 197), 4).tolist() + np.round(neg, 4).tolist()))
    best = None
    for tau in grid:
        fpr = float(np.mean(neg >= tau))
        if fpr <= max_fpr + 1e-12:
            tpr = float(np.mean(pos >= tau))
            tp = int(np.sum(pos >= tau))
            fp = int(np.sum(neg >= tau))
            prec = float(tp / max(1, tp + fp))
            best = {
                "tau": round(float(tau), 4),
                "fpr_pct": round(100.0 * fpr, 2),
                "tpr_pct": round(100.0 * tpr, 2),
                "precision_pct": round(100.0 * prec, 2),
                "tp": tp,
                "fp": fp,
                "n_pos": int(len(pos)),
                "n_neg": int(len(neg)),
            }
            break
    if best is None:
        best = {
            "tau": 0.9999,
            "fpr_pct": round(100.0 * float(np.mean(neg >= 0.9999)), 2),
            "tpr_pct": round(100.0 * float(np.mean(pos >= 0.9999)), 2),
            "precision_pct": 0.0,
            "tp": int(np.sum(pos >= 0.9999)),
            "fp": int(np.sum(neg >= 0.9999)),
            "n_pos": int(len(pos)),
            "n_neg": int(len(neg)),
        }
    return best


def snapshot_e05_boxes(
    s1_path: Path,
    s2_path: Path,
    split_info: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Read-only snapshot of E05 v2_s1 and live v2_s2 boxes with fail-closed split guard."""
    guard = split_info["guard"]
    cap_to_rec = split_info["cap_to_rec"]

    dedup: Dict[Tuple[str, int, int, str], Dict[str, Any]] = {}
    raw_counts = Counter()
    dup_skipped = 0
    partial_lines_skipped = 0

    for shard_name, p in (("v2_s1", s1_path), ("v2_s2", s2_path)):
        if not p.is_file():
            continue
        raw_bytes = p.read_bytes()
        for line in raw_bytes.decode("utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                partial_lines_skipped += 1
                continue
            raw_counts[shard_name] += 1
            cap = row["canonical_scene"]
            # Fail-closed exclusion check on EVERY box row
            guard.assert_clean(cap)
            if cap not in cap_to_rec:
                raise RuntimeError(f"E05 box capture {cap} not present in clean K1 train records!")
            frame_1idx = int(row["frame_1idx"])
            iid = int(row["instance_id"])
            lbl = str(row["label"]).strip().lower()
            key = (cap, frame_1idx, iid, lbl)
            if key in dedup:
                dup_skipped += 1
                continue
            row["_shard"] = shard_name
            dedup[key] = row

    items = list(dedup.values())
    stats = {
        "v2_s1_raw": raw_counts["v2_s1"],
        "v2_s2_raw": raw_counts["v2_s2"],
        "partial_trailing_lines_skipped": partial_lines_skipped,
        "duplicates_skipped": dup_skipped,
        "unique_e05_boxes": len(items),
        "unique_e05_captures": len({r["canonical_scene"] for r in items}),
        "unique_e05_rooms": len({split_info["cap_to_phys_room"][r["canonical_scene"]] for r in items}),
    }
    return items, stats


def plan_all_candidates(
    e05_boxes: List[Dict[str, Any]],
    split_info: Dict[str, Any],
    *,
    max_k1_frames_per_cap: int = 12,
    k1_micro_per_cap: int = 24,
    k1_ordinary_per_cap: int = 12,
    k1_empty_per_cap: int = 16,
    seed: int = 20261128,
) -> Tuple[Dict[Tuple[str, int], List[Dict[str, Any]]], Dict[str, Any]]:
    """Plan Stream A (E05 v2), Stream B (K1 GT positives), and Stream C (K1 empty hard negatives)
    grouped by unique `(capture_id, frame_idx)` so SAM 3 encodes each frame exactly once.
    """
    rng = random.Random(seed)
    cap_to_rec = split_info["cap_to_rec"]
    cap_to_phys_room = split_info["cap_to_phys_room"]
    cap_to_split = split_info["cap_to_split"]

    frame_tasks: Dict[Tuple[str, int], List[Dict[str, Any]]] = defaultdict(list)
    e05_keys_seen: Set[Tuple[str, int, int]] = set()
    e05_frames_by_cap: Dict[str, Set[int]] = defaultdict(set)

    # 1. Stream A: ALL E05 v2 consensus boxes
    for row in e05_boxes:
        cap = row["canonical_scene"]
        frame_idx = int(row["frame_1idx"]) - 1
        iid = int(row["instance_id"])
        lbl = str(row["label"]).strip().lower()
        e05_keys_seen.add((cap, frame_idx, iid))
        e05_frames_by_cap[cap].add(frame_idx)
        frame_tasks[(cap, frame_idx)].append({
            "source": "e05_v2_c2_eroded",
            "capture_id": cap,
            "room_id": cap_to_phys_room[cap],
            "split": cap_to_split[cap],
            "dataset": cap_to_rec[cap].dataset,
            "frame_idx": frame_idx,
            "instance_id": iid,
            "query_text": lbl,
            "is_present": 1,
            "box_1000": [int(v) for v in row["consensus_box_1000"]],
            "e05_shard": row["_shard"],
            "e05_argon_carbon_iou": float(row.get("argon_carbon_iou", 0.0)),
            "e05_gt_iou": float(row.get("gt_iou", 0.0)) if row.get("gt_iou") is not None else None,
            "neg_type": None,
        })

    # 2. Stream B & C: Scan all 233 clean K1 train captures directly from local GT npz
    planned_counts = Counter()
    planned_counts["e05_v2_c2_eroded"] = len(e05_boxes)

    for cap in sorted(cap_to_rec.keys()):
        rec = cap_to_rec[cap]
        phys_room = cap_to_phys_room[cap]
        sp = cap_to_split[cap]

        with np.load(rec.gt_path, allow_pickle=False) as z:
            inst = z["inst"]      # (32, 240, 320)
            ids = z["ids"]        # (M,)
            labels = z["labels"]  # (M,)
            valid = z["valid"]    # (32,)

        iid_to_label: Dict[int, str] = {}
        cap_all_labels: Set[str] = set()
        cap_clean_labels: Set[str] = set()
        for iid_v, lbl_v in zip(ids, labels):
            lbl = str(lbl_v).strip().lower()
            if not lbl:
                continue
            iid_int = int(iid_v)
            iid_to_label[iid_int] = lbl
            cap_all_labels.add(lbl)
            if lbl not in EXCLUDED_STUFF_OR_JUNK_LABELS:
                cap_clean_labels.add(lbl)

        # Analyze each valid frame in this capture
        frame_info_list: List[Dict[str, Any]] = []
        for slot in range(32):
            if not bool(valid[slot]):
                continue
            fpath = rec.anchor_frame_paths[slot]
            if not Path(fpath).is_file():
                continue

            f_inst = inst[slot]
            uniq_iids, counts = np.unique(f_inst, return_counts=True)
            present_all_labels_incl_frag: Set[str] = set()
            micro_objs: List[Dict[str, Any]] = []
            ord_objs: List[Dict[str, Any]] = []

            for iid_val, px_cnt in zip(uniq_iids.tolist(), counts.tolist()):
                if iid_val <= 0 or iid_val not in iid_to_label:
                    continue
                lbl = iid_to_label[iid_val]
                # Even 1 pixel counts as present for negative exclusion!
                present_all_labels_incl_frag.add(lbl)
                if lbl in EXCLUDED_STUFF_OR_JUNK_LABELS:
                    continue
                if px_cnt < 48:
                    continue
                if (cap, slot, iid_val) in e05_keys_seen:
                    continue
                # Extract tight box using actual frame (H_f, W_f) (handles portrait 320x240 ARKit!)
                h_f, w_f = f_inst.shape
                m = (f_inst == iid_val)
                ys, xs = np.nonzero(m)
                x0 = float(xs.min()) / float(w_f)
                x1 = float(xs.max() + 1) / float(w_f)
                y0 = float(ys.min()) / float(h_f)
                y1 = float(ys.max() + 1) / float(h_f)
                b1000 = xyxy_norm_to_box_1000([x0, y0, x1, y1])
                area_frac = float(px_cnt) / float(h_f * w_f)
                entry = {
                    "instance_id": iid_val,
                    "label": lbl,
                    "gt_px": int(px_cnt),
                    "gt_area_frac": area_frac,
                    "box_1000": b1000,
                }
                if area_frac < MICRO_AREA_THRESH:
                    micro_objs.append(entry)
                else:
                    ord_objs.append(entry)

            # Build semantically verified absent in-capture hard negatives
            in_cap_negs = sorted(
                lbl for lbl in cap_clean_labels
                if not is_semantically_conflicting(lbl, present_all_labels_incl_frag)
            )
            cross_cap_negs = [
                lbl for lbl in CLEAN_CROSS_CAPTURE_NEGATIVES
                if not is_semantically_conflicting(lbl, cap_all_labels)
                and not is_semantically_conflicting(lbl, present_all_labels_incl_frag)
            ]

            frame_info_list.append({
                "slot": slot,
                "micro_objs": micro_objs,
                "ord_objs": ord_objs,
                "n_total_clean": len(micro_objs) + len(ord_objs),
                "in_cap_negs": in_cap_negs,
                "cross_cap_negs": cross_cap_negs,
                "has_e05": slot in e05_frames_by_cap[cap],
            })

        if not frame_info_list:
            continue

        # Select up to `max_k1_frames_per_cap` frames (+ all E05 frames) prioritizing <1% micro + clutter
        selected_slots: Set[int] = set(e05_frames_by_cap[cap])
        ranked_frames = sorted(
            frame_info_list,
            key=lambda x: (len(x["micro_objs"]) > 0, len(x["micro_objs"]), x["n_total_clean"], rng.random()),
            reverse=True,
        )
        for fi in ranked_frames:
            if len(selected_slots) >= max(max_k1_frames_per_cap, len(e05_frames_by_cap[cap])):
                break
            selected_slots.add(fi["slot"])

        selected_fis = [fi for fi in frame_info_list if fi["slot"] in selected_slots]

        # Sample Stream B micro-positives (diverse frames & labels)
        micro_pool: List[Tuple[int, Dict[str, Any]]] = []
        for fi in selected_fis:
            objs = list(fi["micro_objs"])
            rng.shuffle(objs)
            for o in objs:
                micro_pool.append((fi["slot"], o))
        # Sort to favor distinct (label, slot) pairs first
        rng.shuffle(micro_pool)
        seen_lbl_cnt: Counter = Counter()
        micro_chosen: List[Tuple[int, Dict[str, Any]]] = []
        # Two passes: prefer under-represented labels first
        for cap_pass in (1, 2, 4, 99):
            for slot, o in micro_pool:
                if len(micro_chosen) >= k1_micro_per_cap:
                    break
                if (slot, o) in micro_chosen:
                    continue
                if seen_lbl_cnt[o["label"]] < cap_pass:
                    micro_chosen.append((slot, o))
                    seen_lbl_cnt[o["label"]] += 1
            if len(micro_chosen) >= k1_micro_per_cap:
                break

        for slot, o in micro_chosen:
            frame_tasks[(cap, slot)].append({
                "source": "k1_gt_c2_verified",
                "capture_id": cap,
                "room_id": phys_room,
                "split": sp,
                "dataset": rec.dataset,
                "frame_idx": slot,
                "instance_id": o["instance_id"],
                "query_text": o["label"],
                "is_present": 1,
                "box_1000": o["box_1000"],
                "gt_area_frac": o["gt_area_frac"],
                "e05_shard": None,
                "e05_argon_carbon_iou": None,
                "e05_gt_iou": None,
                "neg_type": None,
            })
            planned_counts["k1_gt_micro"] += 1

        # Sample Stream B ordinary/clutter positives (prefer small 1-5% and clutter frames)
        ord_pool: List[Tuple[int, Dict[str, Any], int]] = []
        for fi in selected_fis:
            objs = list(fi["ord_objs"])
            rng.shuffle(objs)
            for o in objs:
                ord_pool.append((fi["slot"], o, fi["n_total_clean"]))
        # Slightly favor 1-5% and high-clutter frames
        ord_pool.sort(key=lambda t: (t[1]["gt_area_frac"] < 0.05, t[2] >= 4, rng.random()), reverse=True)
        ord_lbl_cnt: Counter = Counter()
        ord_chosen: List[Tuple[int, Dict[str, Any]]] = []
        for cap_pass in (1, 2, 99):
            for slot, o, _ in ord_pool:
                if len(ord_chosen) >= k1_ordinary_per_cap:
                    break
                if (slot, o) in ord_chosen:
                    continue
                if ord_lbl_cnt[o["label"]] < cap_pass:
                    ord_chosen.append((slot, o))
                    ord_lbl_cnt[o["label"]] += 1
            if len(ord_chosen) >= k1_ordinary_per_cap:
                break

        for slot, o in ord_chosen:
            frame_tasks[(cap, slot)].append({
                "source": "k1_gt_c2_verified",
                "capture_id": cap,
                "room_id": phys_room,
                "split": sp,
                "dataset": rec.dataset,
                "frame_idx": slot,
                "instance_id": o["instance_id"],
                "query_text": o["label"],
                "is_present": 1,
                "box_1000": o["box_1000"],
                "gt_area_frac": o["gt_area_frac"],
                "e05_shard": None,
                "e05_argon_carbon_iou": None,
                "e05_gt_iou": None,
                "neg_type": None,
            })
            planned_counts["k1_gt_ordinary"] += 1

        # Sample Stream C verified empty hard negatives on the EXACT SAME selected frames
        # Target ~70% in-capture frame-absent, ~30% cross-capture indoor absent
        n_in_target = int(round(k1_empty_per_cap * 0.70))
        n_cross_target = k1_empty_per_cap - n_in_target

        chosen_empty_keys: Set[Tuple[int, str]] = set()
        fi_shuffled = list(selected_fis)
        rng.shuffle(fi_shuffled)

        in_added = 0
        for pass_i in range(4):
            for fi in fi_shuffled:
                if in_added >= n_in_target:
                    break
                cands = [lbl for lbl in fi["in_cap_negs"] if (fi["slot"], lbl) not in chosen_empty_keys]
                if not cands:
                    continue
                lbl = rng.choice(cands)
                chosen_empty_keys.add((fi["slot"], lbl))
                frame_tasks[(cap, fi["slot"])].append({
                    "source": "k1_empty_hardneg",
                    "capture_id": cap,
                    "room_id": phys_room,
                    "split": sp,
                    "dataset": rec.dataset,
                    "frame_idx": fi["slot"],
                    "instance_id": None,
                    "query_text": lbl,
                    "is_present": 0,
                    "box_1000": None,
                    "e05_shard": None,
                    "e05_argon_carbon_iou": None,
                    "e05_gt_iou": None,
                    "neg_type": "in_capture_absent",
                })
                in_added += 1
                planned_counts["k1_empty_in_cap"] += 1
            if in_added >= n_in_target:
                break

        # Top up with cross-capture indoor negatives (plus any shortfall from captures with few in-cap labels)
        cross_needed = k1_empty_per_cap - in_added
        cross_added = 0
        for pass_i in range(4):
            for fi in fi_shuffled:
                if cross_added >= cross_needed:
                    break
                cands = [lbl for lbl in fi["cross_cap_negs"] if (fi["slot"], lbl) not in chosen_empty_keys]
                if not cands:
                    continue
                lbl = rng.choice(cands)
                chosen_empty_keys.add((fi["slot"], lbl))
                frame_tasks[(cap, fi["slot"])].append({
                    "source": "k1_empty_hardneg",
                    "capture_id": cap,
                    "room_id": phys_room,
                    "split": sp,
                    "dataset": rec.dataset,
                    "frame_idx": fi["slot"],
                    "instance_id": None,
                    "query_text": lbl,
                    "is_present": 0,
                    "box_1000": None,
                    "e05_shard": None,
                    "e05_argon_carbon_iou": None,
                    "e05_gt_iou": None,
                    "neg_type": "cross_capture_absent",
                })
                cross_added += 1
                planned_counts["k1_empty_cross_cap"] += 1
            if cross_added >= cross_needed:
                break

    plan_stats = {
        "unique_frames_to_encode": len(frame_tasks),
        "unique_captures_planned": len({cap for cap, _ in frame_tasks.keys()}),
        "total_candidate_queries": sum(len(v) for v in frame_tasks.values()),
        "planned_by_bucket": dict(planned_counts),
    }
    return frame_tasks, plan_stats


def _make_empty_find_stage(n: int, device: torch.device) -> FindStage:
    return FindStage(
        img_ids=torch.arange(n, device=device, dtype=torch.long),
        text_ids=torch.arange(n, device=device, dtype=torch.long),
        input_boxes=torch.empty((0, n, 4), device=device, dtype=torch.float32),
        input_boxes_mask=torch.empty((n, 0), device=device, dtype=torch.bool),
        input_boxes_label=torch.empty((0, n), device=device, dtype=torch.long),
        input_points=torch.empty((0, n, 2), device=device, dtype=torch.float32),
        input_points_mask=torch.empty((n, 0), device=device, dtype=torch.bool),
        object_ids=None,
    )


def select_balanced_split(
    accepted_items: List[Dict[str, Any]],
    *,
    seed: int = 20261128,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Select balanced `~40%` micro-positive / `~30%` empty hard-negative / `~30%` ordinary
    positives while keeping 100% of accepted `e05_v2_c2_eroded` items and maximizing distinct
    capture/room coverage via round-robin across captures.
    """
    rng = random.Random(seed)
    by_tag_e05: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_tag_k1: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for it in accepted_items:
        tag = it["sampling_tag"]
        if it["source"] == "e05_v2_c2_eroded":
            by_tag_e05[tag].append(it)
        else:
            by_tag_k1[tag].append(it)

    avail = {
        "micro_pos_40": len(by_tag_e05["micro_pos_40"]) + len(by_tag_k1["micro_pos_40"]),
        "empty_hardneg_30": len(by_tag_e05["empty_hardneg_30"]) + len(by_tag_k1["empty_hardneg_30"]),
        "ordinary_pos_30": len(by_tag_e05["ordinary_pos_30"]) + len(by_tag_k1["ordinary_pos_30"]),
    }

    # Maximize total T respecting exact 40/30/30 availability bounds
    max_T = int(
        min(
            avail["micro_pos_40"] / 0.40,
            avail["empty_hardneg_30"] / 0.30,
            avail["ordinary_pos_30"] / 0.30,
        )
    )
    quotas = {
        "micro_pos_40": max(len(by_tag_e05["micro_pos_40"]), int(round(max_T * 0.40))),
        "empty_hardneg_30": max(len(by_tag_e05["empty_hardneg_30"]), int(round(max_T * 0.30))),
        "ordinary_pos_30": max(len(by_tag_e05["ordinary_pos_30"]), int(round(max_T * 0.30))),
    }
    # Clamp quotas to actual availability
    for tag in quotas:
        quotas[tag] = min(quotas[tag], avail[tag])

    selected: List[Dict[str, Any]] = []
    for tag in ("micro_pos_40", "empty_hardneg_30", "ordinary_pos_30"):
        kept = list(by_tag_e05[tag])
        need = max(0, quotas[tag] - len(kept))
        if need > 0:
            # Round-robin across captures so EVERY capture gets balanced representation!
            by_cap: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for it in by_tag_k1[tag]:
                by_cap[it["capture_id"]].append(it)
            for clist in by_cap.values():
                # Prefer harder empty negatives moderately mixed with clean ones; shuffle positives
                rng.shuffle(clist)
            cap_order = sorted(by_cap.keys())
            rng.shuffle(cap_order)
            ptr = {c: 0 for c in cap_order}
            added = 0
            while added < need:
                progressed = False
                for c in cap_order:
                    if added >= need:
                        break
                    idx = ptr[c]
                    if idx < len(by_cap[c]):
                        kept.append(by_cap[c][idx])
                        ptr[c] = idx + 1
                        added += 1
                        progressed = True
                if not progressed:
                    break
        selected.extend(kept)

    # Assign exact sampling weights so weighted mix equals 0.40 / 0.30 / 0.30 identically
    tag_counts = Counter(it["sampling_tag"] for it in selected)
    target_fracs = {"micro_pos_40": 0.40, "empty_hardneg_30": 0.30, "ordinary_pos_30": 0.30}
    n_tot = max(1, len(selected))
    for it in selected:
        t = it["sampling_tag"]
        it["sampling_weight"] = round(target_fracs[t] * float(n_tot) / max(1, tag_counts[t]), 6)

    rng.shuffle(selected)
    # Deterministic order by (capture_id, frame_idx, is_present desc, query_text)
    selected.sort(key=lambda r: (r["capture_id"], r["frame_idx"], -r["is_present"], r["query_text"], r["source"]))

    meta = {
        "available_by_tag": avail,
        "selected_by_tag": dict(tag_counts),
        "selected_total": len(selected),
        "selected_pct_by_tag": {
            k: round(100.0 * tag_counts[k] / max(1, len(selected)), 2)
            for k in ("micro_pos_40", "empty_hardneg_30", "ordinary_pos_30")
        },
    }
    return selected, meta


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build zero-leak offline C2-LoRA SAM 3 Stage-1B grounding targets")
    ap.add_argument("--c2-ckpt", default=str(DEFAULT_C2_CKPT))
    ap.add_argument("--e05-s1", default=str(DEFAULT_E05_S1))
    ap.add_argument("--e05-s2", default=str(DEFAULT_E05_S2))
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    ap.add_argument("--dev-room-frac", type=float, default=0.10)
    ap.add_argument("--max-k1-frames-per-cap", type=int, default=12)
    ap.add_argument("--k1-micro-per-cap", type=int, default=24)
    ap.add_argument("--k1-ordinary-per-cap", type=int, default=12)
    ap.add_argument("--k1-empty-per-cap", type=int, default=16)
    ap.add_argument("--img-batch-size", type=int, default=8)
    ap.add_argument("--seed", type=int, default=20261128)
    ap.add_argument("--max-frames-smoke", type=int, default=0, help="If >0, limit total frames for smoke test")
    args = ap.parse_args(argv)

    t0 = time.perf_counter()
    out_dir = Path(args.out_dir).resolve()
    masks_dir = out_dir / "masks"
    out_dir.mkdir(parents=True, exist_ok=True)
    masks_dir.mkdir(parents=True, exist_ok=True)

    # 1. Fail-closed zero-leak split guard + room-disjoint train / train_dev split
    split_info = load_verified_k1_train_and_dev_split(
        dev_room_frac=args.dev_room_frac,
        seed=args.seed,
    )
    split_guard_sha256 = split_info["split_guard_sha256"]
    cap_to_rec = split_info["cap_to_rec"]
    print(
        json.dumps(
            {
                "event": "ZERO_LEAK_GUARD_VERIFIED",
                "split_guard_sha256": split_guard_sha256,
                "train_rooms": len(split_info["train_rooms"]),
                "train_dev_rooms": len(split_info["train_dev_rooms"]),
                "train_captures": len(split_info["train_captures"]),
                "train_dev_captures": len(split_info["train_dev_captures"]),
                "by_dataset_rooms": split_info["by_dataset_rooms"],
                "canaries": {
                    "e05": f"{split_info['canary_report']['e05_canaries_passed']}/{split_info['canary_report']['e05_canaries_total']}",
                    "k1": split_info["canary_report"]["k1_canaries_passed"],
                    "extra": split_info["canary_report"]["extra_canaries_passed"],
                },
            }
        ),
        flush=True,
    )

    # 2. Snapshot E05 v2 boxes (v2_s1 + live v2_s2) and plan all three streams
    e05_boxes, e05_snap_stats = snapshot_e05_boxes(Path(args.e05_s1), Path(args.e05_s2), split_info)
    frame_tasks, plan_stats = plan_all_candidates(
        e05_boxes,
        split_info,
        max_k1_frames_per_cap=args.max_k1_frames_per_cap,
        k1_micro_per_cap=args.k1_micro_per_cap,
        k1_ordinary_per_cap=args.k1_ordinary_per_cap,
        k1_empty_per_cap=args.k1_empty_per_cap,
        seed=args.seed,
    )
    print(
        json.dumps({"event": "CANDIDATES_PLANNED", "e05_snapshot": e05_snap_stats, "plan": plan_stats}),
        flush=True,
    )

    # 3. Load SAM 3 (1008x1008) + C2 rank-16 LoRA checkpoint (`final_c2_lora.pt`)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    t_load = time.perf_counter()
    model = build_sam3_image_model(
        checkpoint_path=str(G.SAM3_CHECKPOINT),
        device=str(device),
        eval_mode=True,
        load_from_HF=False,
        enable_segmentation=True,
    )
    attach_c2_lora_and_heads(model, lora_rank=16, lora_alpha=32.0, train_bbox_head=True)
    ckpt = torch.load(args.c2_ckpt, map_location=device, weights_only=False)
    missing, unexpected = model.load_state_dict(ckpt["state_dict"], strict=False)
    if unexpected:
        raise RuntimeError(f"Unexpected keys when loading C2 checkpoint {args.c2_ckpt}: {unexpected[:5]}")
    model.eval()
    c2_ckpt_sha256 = hashlib.sha256(Path(args.c2_ckpt).read_bytes()).hexdigest()
    print(
        json.dumps(
            {
                "event": "C2_SAM3_LOADED",
                "c2_ckpt": str(args.c2_ckpt),
                "c2_step": ckpt.get("step"),
                "c2_ckpt_sha256": c2_ckpt_sha256[:16],
                "load_seconds": round(time.perf_counter() - t_load, 2),
                "device": str(device),
            }
        ),
        flush=True,
    )

    # 4. Pre-encode all unique text prompts ONCE on GPU (massive speedup!)
    all_frame_keys = sorted(frame_tasks.keys())
    if args.max_frames_smoke > 0:
        all_frame_keys = all_frame_keys[: args.max_frames_smoke]

    unique_texts = sorted({q["query_text"] for fk in all_frame_keys for q in frame_tasks[fk]})
    t_txt = time.perf_counter()
    text_cache: Dict[str, Dict[str, torch.Tensor]] = {}
    with torch.inference_mode(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
        txt_bs = 64
        for s in range(0, len(unique_texts), txt_bs):
            batch_txt = unique_texts[s : s + txt_bs]
            t_out = model.backbone.forward_text(batch_txt, device=device)
            # language_features: (seq, B, D), language_mask: (B, seq), language_embeds: (seq, B, D)
            for bi, txt in enumerate(batch_txt):
                text_cache[txt] = {
                    "language_features": t_out["language_features"][:, bi : bi + 1, :].detach().cpu(),
                    "language_mask": t_out["language_mask"][bi : bi + 1, :].detach().cpu(),
                    "language_embeds": t_out["language_embeds"][:, bi : bi + 1, :].detach().cpu(),
                }
    print(
        json.dumps(
            {
                "event": "TEXT_CACHE_READY",
                "unique_texts": len(text_cache),
                "seconds": round(time.perf_counter() - t_txt, 2),
            }
        ),
        flush=True,
    )

    # 5. Main batched frame processing loop
    # Cache capture GT arrays one capture at a time since `all_frame_keys` is sorted by `(capture_id, frame_idx)`!
    cur_gt_cap: Optional[str] = None
    cur_gt_inst: Optional[np.ndarray] = None

    def get_gt_mask(cap: str, slot: int, iid: Optional[int]) -> Optional[np.ndarray]:
        nonlocal cur_gt_cap, cur_gt_inst
        if iid is None:
            return None
        if cur_gt_cap != cap:
            with np.load(cap_to_rec[cap].gt_path, allow_pickle=False) as z:
                cur_gt_inst = z["inst"].copy()
            cur_gt_cap = cap
        return (cur_gt_inst[slot] == int(iid))

    # Acceptance & rejection telemetry by (source, pre_bucket)
    eval_stats: Dict[str, Any] = {
        "by_source": defaultdict(Counter),
        "e05_by_gt_area_bucket": defaultdict(Counter),
        "k1_pos_by_gt_area_bucket": defaultdict(Counter),
        "reject_reasons": defaultdict(Counter),
    }

    accepted_all: List[Dict[str, Any]] = []
    # Keep mask arrays temporarily keyed by integer candidate ID to save RAM & write per-capture NPZs after selection
    temp_masks: Dict[int, Tuple[np.ndarray, np.ndarray]] = {}
    cand_counter = 0

    find_stage_1 = _make_empty_find_stage(1, device)
    orig_seg_head = model.segmentation_head

    t_run = time.perf_counter()
    n_frames = len(all_frame_keys)
    bs = max(1, int(args.img_batch_size))

    with torch.inference_mode(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
        for start in range(0, n_frames, bs):
            batch_keys = all_frame_keys[start : start + bs]
            pil_imgs = []
            img_paths = []
            for cap, slot in batch_keys:
                fp = cap_to_rec[cap].anchor_frame_paths[slot]
                img_paths.append(fp)
                with Image.open(fp) as im:
                    pil_imgs.append(im.convert("RGB"))

            img_t = preprocess_pil_for_sam3(pil_imgs, device=device, resolution=1008)
            vis_out = model.backbone.forward_image(img_t)
            del img_t

            for b_i, (cap, slot) in enumerate(batch_keys):
                queries = frame_tasks[(cap, slot)]
                if not queries:
                    continue
                fp = img_paths[b_i]

                # Slice per-frame FPN & pos encodings
                fpn_levels = [lvl[b_i : b_i + 1] for lvl in vis_out["backbone_fpn"]]
                pos_levels = [pos[b_i : b_i + 1] for pos in vis_out["vision_pos_enc"]]
                top_fpn = fpn_levels[-1]
                top_pos = pos_levels[-1]

                # 5A. Batched text-only C2-LoRA presence scoring for ALL queries on this frame
                nq = len(queries)
                q_texts = [q["query_text"] for q in queries]
                lang_feats = torch.cat([text_cache[t]["language_features"] for t in q_texts], dim=1).to(device)
                lang_mask = torch.cat([text_cache[t]["language_mask"] for t in q_texts], dim=0).to(device)
                lang_embeds = torch.cat([text_cache[t]["language_embeds"] for t in q_texts], dim=1).to(device)

                tiled_fpn = top_fpn.expand(nq, -1, -1, -1)
                tiled_pos = top_pos.expand(nq, -1, -1, -1)
                pres_backbone = {
                    "vision_features": tiled_fpn,
                    "backbone_fpn": [tiled_fpn],
                    "vision_pos_enc": [tiled_pos],
                    "language_features": lang_feats,
                    "language_mask": lang_mask,
                    "language_embeds": lang_embeds,
                }
                model.segmentation_head = None
                try:
                    raw_pres = model.forward_grounding(
                        backbone_out=pres_backbone,
                        find_input=_make_empty_find_stage(nq, device),
                        find_target=None,
                        geometric_prompt=model._get_dummy_prompt(num_prompts=nq),
                    )
                finally:
                    model.segmentation_head = orig_seg_head

                c2_pres_arr = raw_pres["presence_logit_dec"].sigmoid().squeeze(-1).float().cpu().numpy()
                c2_q_arr = raw_pres["pred_logits"].sigmoid().squeeze(-1).float().cpu().numpy()
                if c2_pres_arr.ndim == 0:
                    c2_pres_arr = np.array([float(c2_pres_arr)])
                if c2_q_arr.ndim == 1:
                    c2_q_arr = c2_q_arr[None, :]

                # 5B. Process each query on this frame
                for qi, q in enumerate(queries):
                    src = q["source"]
                    c2_pres = float(c2_pres_arr[qi])
                    c2_joint = float(np.max(c2_q_arr[qi]) * c2_pres)
                    eval_stats["by_source"][src]["evaluated"] += 1

                    # Empty hard negative path
                    if q["is_present"] == 0:
                        # Filter out probable unannotated positives (extreme high C2 confidence)
                        if c2_pres >= 0.85 and c2_joint >= 0.70:
                            eval_stats["by_source"][src]["rejected"] += 1
                            eval_stats["reject_reasons"][src]["c2_probable_unannotated_positive"] += 1
                            continue
                        eval_stats["by_source"][src]["accepted"] += 1
                        cid = cand_counter
                        cand_counter += 1
                        temp_masks[cid] = (
                            np.zeros((28, 28), dtype=np.uint8),
                            np.zeros((56, 56), dtype=np.uint8),
                        )
                        accepted_all.append({
                            "_cid": cid,
                            "split": q["split"],
                            "capture_id": cap,
                            "scene_id": cap,
                            "room_id": q["room_id"],
                            "dataset": q["dataset"],
                            "frame_idx": slot,
                            "frame_1idx": slot + 1,
                            "image_path": fp,
                            "query_text": q["query_text"],
                            "is_present": 0,
                            "area_bucket": "empty",
                            "sampling_tag": "empty_hardneg_30",
                            "box_1000": None,
                            "box_cxcywh": None,
                            "source": src,
                            "c2_presence_score": round(c2_pres, 5),
                            "c2_joint_score": round(c2_joint, 5),
                            "box_mask_fill_ratio": 0.0,
                            "mask_28x28_fill_ratio": 0.0,
                            "mask_area_frac": 0.0,
                            "eroded_px": 0,
                            "sam3_gt_iou_raw": None,
                            "sam3_gt_iou_eroded": None,
                            "e05_shard": None,
                            "e05_argon_carbon_iou": None,
                            "neg_type": q["neg_type"],
                            "split_guard_sha256": split_guard_sha256,
                        })
                        continue

                    # Positive path: box-prompted C2-LoRA SAM 3 1008x1008 mask extraction + 1-px erosion
                    gt_m = get_gt_mask(cap, slot, q["instance_id"])
                    gt_area_frac = float(gt_m.sum()) / float(gt_m.size) if gt_m is not None else 0.02
                    pre_bucket = classify_area_bucket(gt_area_frac, is_present=1)

                    if src == "e05_v2_c2_eroded":
                        eval_stats["e05_by_gt_area_bucket"][pre_bucket]["evaluated"] += 1
                    else:
                        eval_stats["k1_pos_by_gt_area_bucket"][pre_bucket]["evaluated"] += 1

                    b1000 = q["box_1000"]
                    cx, cy, bw, bh = box_1000_to_cxcywh(b1000)

                    t_entry = text_cache[q["query_text"]]
                    box_backbone = {
                        "vision_features": top_fpn,
                        "backbone_fpn": fpn_levels,
                        "vision_pos_enc": pos_levels,
                        "language_features": t_entry["language_features"].to(device),
                        "language_mask": t_entry["language_mask"].to(device),
                        "language_embeds": t_entry["language_embeds"].to(device),
                    }
                    geo_prompt = model._get_dummy_prompt(num_prompts=1)
                    geo_prompt.append_boxes(
                        torch.tensor([cx, cy, bw, bh], device=device, dtype=torch.float32).view(1, 1, 4),
                        torch.tensor([True], device=device, dtype=torch.bool).view(1, 1),
                    )
                    raw_box = model.forward_grounding(
                        backbone_out=box_backbone,
                        find_input=find_stage_1,
                        find_target=None,
                        geometric_prompt=geo_prompt,
                    )
                    cond_b = raw_box["pred_logits"].sigmoid().reshape(-1).float()
                    pres_b = float(raw_box["presence_logit_dec"].sigmoid().item())
                    best_q = int(torch.argmax(cond_b * pres_b).item())
                    native_logits = raw_box["pred_masks"].reshape(-1, *raw_box["pred_masks"].shape[-2:])[best_q]

                    min_gt_iou = None
                    if src == "k1_gt_c2_verified":
                        min_gt_iou = 0.35 if gt_area_frac < MICRO_AREA_THRESH else 0.45

                    mres = erode_and_filter_mask(
                        native_logits,
                        b1000,
                        gt_mask_hw=gt_m,
                        min_raw_gt_iou=min_gt_iou,
                    )
                    if not mres["accepted"]:
                        eval_stats["by_source"][src]["rejected"] += 1
                        eval_stats["reject_reasons"][src][mres["reject_reason"]] += 1
                        if src == "e05_v2_c2_eroded":
                            eval_stats["e05_by_gt_area_bucket"][pre_bucket]["rejected"] += 1
                        else:
                            eval_stats["k1_pos_by_gt_area_bucket"][pre_bucket]["rejected"] += 1
                        continue

                    eval_stats["by_source"][src]["accepted"] += 1
                    if src == "e05_v2_c2_eroded":
                        eval_stats["e05_by_gt_area_bucket"][pre_bucket]["accepted"] += 1
                    else:
                        eval_stats["k1_pos_by_gt_area_bucket"][pre_bucket]["accepted"] += 1

                    eroded_bucket = classify_area_bucket(mres["mask_area_frac"], is_present=1)
                    stag = sampling_tag_for_bucket(eroded_bucket)
                    cid = cand_counter
                    cand_counter += 1
                    temp_masks[cid] = (mres["mask_28x28_u8"], mres["mask_56x56_u8"])
                    accepted_all.append({
                        "_cid": cid,
                        "split": q["split"],
                        "capture_id": cap,
                        "scene_id": cap,
                        "room_id": q["room_id"],
                        "dataset": q["dataset"],
                        "frame_idx": slot,
                        "frame_1idx": slot + 1,
                        "image_path": fp,
                        "query_text": q["query_text"],
                        "is_present": 1,
                        "area_bucket": eroded_bucket,
                        "sampling_tag": stag,
                        "box_1000": b1000,
                        "box_cxcywh": [round(v, 6) for v in (cx, cy, bw, bh)],
                        "source": src,
                        "c2_presence_score": round(c2_pres, 5),
                        "c2_joint_score": round(c2_joint, 5),
                        "box_mask_fill_ratio": mres["box_mask_fill_ratio"],
                        "mask_28x28_fill_ratio": mres["mask_28x28_fill_ratio"],
                        "mask_area_frac": mres["mask_area_frac"],
                        "eroded_px": mres["eroded_px"],
                        "sam3_gt_iou_raw": mres["sam3_gt_iou_raw"],
                        "sam3_gt_iou_eroded": mres["sam3_gt_iou_eroded"],
                        "e05_shard": q["e05_shard"],
                        "e05_argon_carbon_iou": q["e05_argon_carbon_iou"],
                        "neg_type": None,
                        "split_guard_sha256": split_guard_sha256,
                    })

            del vis_out
            done_f = min(n_frames, start + bs)
            if done_f % 200 < bs or done_f == n_frames:
                peak_vram = torch.cuda.max_memory_allocated() / (1024 ** 3) if torch.cuda.is_available() else 0.0
                print(
                    json.dumps(
                        {
                            "event": "PROGRESS",
                            "frames_done": done_f,
                            "frames_total": n_frames,
                            "accepted_so_far": len(accepted_all),
                            "elapsed_s": round(time.perf_counter() - t_run, 1),
                            "peak_vram_gib": round(peak_vram, 2),
                        }
                    ),
                    flush=True,
                )

    # 6. Exact balanced 40% / 30% / 30% selection inside BOTH `train` and `train_dev`
    raw_train = [r for r in accepted_all if r["split"] == "train"]
    raw_dev = [r for r in accepted_all if r["split"] == "train_dev"]

    sel_train, meta_train = select_balanced_split(raw_train, seed=args.seed)
    sel_dev, meta_dev = select_balanced_split(raw_dev, seed=args.seed + 1)
    selected_all = sel_train + sel_dev

    # 7. Write per-capture compressed NPZ masklets + finalize manifest rows
    by_cap_rows: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for idx_global, row in enumerate(selected_all):
        row["item_id"] = f"s1b_{idx_global:06d}"
        by_cap_rows[row["capture_id"]].append(row)

    total_npz_bytes = 0
    for cap, rows in sorted(by_cap_rows.items()):
        stub = cap.replace("/", "__")
        npz_path = masks_dir / f"{stub}.npz"
        m28_list = []
        m56_list = []
        item_ids = []
        for local_i, r in enumerate(rows):
            cid = r.pop("_cid")
            m28, m56 = temp_masks[cid]
            m28_list.append(m28)
            m56_list.append(m56)
            item_ids.append(r["item_id"])
            r["mask_28x28_npz"] = str(npz_path)
            r["mask_npz_index"] = local_i
        np.savez_compressed(
            npz_path,
            mask_28x28=np.stack(m28_list, axis=0),
            mask_56x56=np.stack(m56_list, axis=0),
            item_ids=np.asarray(item_ids),
        )
        total_npz_bytes += npz_path.stat().st_size

    # Free temporary masks
    temp_masks.clear()

    # Write JSONL manifests
    def _write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    _write_jsonl(out_dir / "manifest_train.jsonl", sel_train)
    _write_jsonl(out_dir / "manifest_train_dev.jsonl", sel_dev)
    _write_jsonl(out_dir / "manifest_all.jsonl", selected_all)

    # 8. Compute comprehensive summary stats + train-dev G2 FPR<=5% calibration
    def _summarize_rows(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
        pos = [r for r in rows if r["is_present"] == 1]
        neg = [r for r in rows if r["is_present"] == 0]
        fills = [r["box_mask_fill_ratio"] for r in pos]
        m28_fills = [r["mask_28x28_fill_ratio"] for r in pos]
        e05_ious = [r["sam3_gt_iou_eroded"] for r in pos if r["source"] == "e05_v2_c2_eroded" and r["sam3_gt_iou_eroded"] is not None]
        k1_ious = [r["sam3_gt_iou_eroded"] for r in pos if r["source"] == "k1_gt_c2_verified" and r["sam3_gt_iou_eroded"] is not None]
        y = [r["is_present"] for r in rows]
        p_scores = [r["c2_presence_score"] for r in rows]
        j_scores = [r["c2_joint_score"] for r in rows]

        def _quantiles(arr: List[float]) -> Dict[str, float]:
            if not arr:
                return {}
            a = np.asarray(arr, dtype=np.float64)
            return {
                "mean": round(float(np.mean(a)), 4),
                "p10": round(float(np.percentile(a, 10)), 4),
                "p25": round(float(np.percentile(a, 25)), 4),
                "median": round(float(np.median(a)), 4),
                "p75": round(float(np.percentile(a, 75)), 4),
                "p90": round(float(np.percentile(a, 90)), 4),
                "max": round(float(np.max(a)), 4),
            }

        return {
            "total_rows": len(rows),
            "positives": len(pos),
            "empty_negatives": len(neg),
            "distinct_captures": len({r["capture_id"] for r in rows}),
            "distinct_rooms": len({r["room_id"] for r in rows}),
            "distinct_frames": len({(r["capture_id"], r["frame_idx"]) for r in rows}),
            "by_source": dict(Counter(r["source"] for r in rows)),
            "by_area_bucket": dict(Counter(r["area_bucket"] for r in rows)),
            "by_sampling_tag": dict(Counter(r["sampling_tag"] for r in rows)),
            "by_dataset": dict(Counter(r["dataset"] for r in rows)),
            "by_source_x_bucket": {
                f"{s}::{b}": cnt
                for (s, b), cnt in sorted(Counter((r["source"], r["area_bucket"]) for r in rows).items())
            },
            "neg_by_type": dict(Counter(r["neg_type"] for r in neg)),
            "box_mask_fill_ratio": _quantiles(fills),
            "mask_28x28_fill_ratio": _quantiles(m28_fills),
            "e05_sam3_gt_iou_eroded": _quantiles(e05_ious),
            "k1_sam3_gt_iou_eroded": _quantiles(k1_ious),
            "c2_presence_auroc_pct": round(100.0 * compute_auroc(y, p_scores), 2),
            "c2_joint_auroc_pct": round(100.0 * compute_auroc(y, j_scores), 2),
            "c2_presence_pos_mean": round(float(np.mean([r["c2_presence_score"] for r in pos])), 4) if pos else 0.0,
            "c2_presence_neg_mean": round(float(np.mean([r["c2_presence_score"] for r in neg])), 4) if neg else 0.0,
        }

    # Train-dev G2 threshold calibration (empty-frame FPR <= 5%)
    dev_y = [r["is_present"] for r in sel_dev]
    dev_pres = [r["c2_presence_score"] for r in sel_dev]
    dev_joint = [r["c2_joint_score"] for r in sel_dev]
    g2_cal_presence = calibrate_fpr_threshold(dev_y, dev_pres, max_fpr=0.05)
    g2_cal_joint = calibrate_fpr_threshold(dev_y, dev_joint, max_fpr=0.05)

    split_manifest = {
        "schema": "stage1b-mask-targets-split-v1",
        "split_guard_sha256": split_guard_sha256,
        "canary_report": split_info["canary_report"],
        "k1_audit": split_info["k1_audit"],
        "dev_room_frac": args.dev_room_frac,
        "seed": args.seed,
        "train_rooms": split_info["train_rooms"],
        "train_dev_rooms": split_info["train_dev_rooms"],
        "train_captures": split_info["train_captures"],
        "train_dev_captures": split_info["train_dev_captures"],
        "by_dataset_rooms": split_info["by_dataset_rooms"],
        "train_vs_train_dev_room_overlap": 0,
        "train_vs_heldout_room_overlap": 0,
    }
    (out_dir / "split_manifest.json").write_text(json.dumps(split_manifest, indent=2), encoding="utf-8")

    peak_vram_final = torch.cuda.max_memory_allocated() / (1024 ** 3) if torch.cuda.is_available() else 0.0
    build_summary = {
        "schema": "stage1b-mask-targets-summary-v1",
        "out_dir": str(out_dir),
        "c2_ckpt": str(args.c2_ckpt),
        "c2_step": ckpt.get("step"),
        "c2_ckpt_sha256": c2_ckpt_sha256,
        "split_guard_sha256": split_guard_sha256,
        "e05_snapshot": e05_snap_stats,
        "plan_stats": plan_stats,
        "extraction_eval": {
            "by_source": {k: dict(v) for k, v in eval_stats["by_source"].items()},
            "e05_by_gt_area_bucket": {k: dict(v) for k, v in eval_stats["e05_by_gt_area_bucket"].items()},
            "k1_pos_by_gt_area_bucket": {k: dict(v) for k, v in eval_stats["k1_pos_by_gt_area_bucket"].items()},
            "reject_reasons": {k: dict(v) for k, v in eval_stats["reject_reasons"].items()},
        },
        "selection": {"train": meta_train, "train_dev": meta_dev},
        "summary_all": _summarize_rows(selected_all),
        "summary_train": _summarize_rows(sel_train),
        "summary_train_dev": _summarize_rows(sel_dev),
        "train_dev_g2_fpr5_calibration": {
            "c2_presence_score": g2_cal_presence,
            "c2_joint_score": g2_cal_joint,
        },
        "storage": {
            "npz_files": len(by_cap_rows),
            "total_npz_mb": round(total_npz_bytes / (1024 ** 2), 2),
        },
        "runtime": {
            "total_seconds": round(time.perf_counter() - t0, 2),
            "gpu_extract_seconds": round(time.perf_counter() - t_run, 2),
            "peak_vram_gib": round(peak_vram_final, 2),
        },
    }
    (out_dir / "build_summary.json").write_text(json.dumps(build_summary, indent=2), encoding="utf-8")

    print(
        json.dumps(
            {
                "event": "BUILD_COMPLETE",
                "total_rows": len(selected_all),
                "train_rows": len(sel_train),
                "train_dev_rows": len(sel_dev),
                "npz_files": len(by_cap_rows),
                "total_npz_mb": round(total_npz_bytes / (1024 ** 2), 2),
                "total_seconds": round(time.perf_counter() - t0, 1),
                "peak_vram_gib": round(peak_vram_final, 2),
            }
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
