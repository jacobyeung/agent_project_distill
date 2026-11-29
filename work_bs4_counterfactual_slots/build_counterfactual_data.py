#!/usr/bin/env python3
"""Build Zero-Leak Room-Disjoint Counterfactual Twin Dataset & Real Dual-Stream Feature Cache.

Strict Zero-Leak & Single-Checkpoint Contract:
  1. Uses `Stage2RoomExclusionGuard` (6 canonical lab blocklists: R0, dev-S1, BENCH_v2,
     withheld-80, K1-heldout, ReSTI_ScanNet scene0000..0149) + `exclusion_sha256` +
     `assert_no_tool_telemetry` on EVERY row of `e05_v2_all_verified.jsonl`.
  2. Carves clean room-disjoint `train_rooms` (171 rooms) vs `dev_twins` (28 completely unseen
     rooms = 22 canonical BS3/QMG `eval_dev_rooms` + 6 deterministic stratified `thresh_calib`
     rooms across scannet/scannetpp/arkitscenes) strictly inside K1 train!
  3. Extracts REAL dual-stream features for all 213 captures (zero GT poses, zero GT depth,
     zero `da3_metric`, zero external detectors):
       - Real `Stage-1B-Geom v3` (`da3_metric_exported=False`, `v3/ckpt_best.pt`) native metric
         depth `z_hi_raw` (280x280) + native `K_pred` + native gravity-leveled SE(3) poses across
         all 32 anchor frames (two overlapping 16/17-view passes aligned rigidly at shared frame 15).
       - Real `SE(3)` `GeoControlSlots` lifted strictly through Stage-1B-Geom v3 depth & poses
         using Cauchy IRLS + `SE3PrecisionBeliefFuser` (`R Sigma R^T`, `cov3_se3_invariants`,
         `smooth_spd3_principal_extents` from `spatial_v2/native_slots.py`) + 32 native Camera SE(3) slots.
       - Real `m544` (`Qwen3.5-9B step-544`) `Qwen3_5VisionModel` (384x384 -> 4x4 spatial tokens
         per frame + per-slot mask-pooled visual appearance embeddings).
       - Real `m544` (`Qwen3.5-9B step-544`) `Qwen3_5TextModel` (L8, layers 0..7, fp32 GatedDeltaNet)
         token embeddings for all clean prompts + semantic category embeddings.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image
import torch
import torch.nn as nn
import torch.nn.functional as F
from safetensors import safe_open

ROOT = Path("/scratch/jjyeung/orch_home_distill")
WORK_DIR = ROOT / "work_bs4_counterfactual_slots"
CACHE_DIR = WORK_DIR / "cache"
E05_JSONL = ROOT / "e05_api_factory" / "runs" / "e05_v2_all_verified.jsonl"
BS3_META = ROOT / "work_bs3_slots_probe" / "probe_data" / "meta.json"
STAGE1B_V3_CKPT = ROOT / "spatial_v2" / "runs" / "stage1b_geom_v1" / "v3" / "ckpt_best.pt"
QWEN_DIR = ROOT / "work_vla_where_cache" / "m544_full_weights"

for _p in (str(ROOT), str(ROOT / "work_qwen_micro_grounder")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from spatial_v2.data_k1_local import (  # noqa: E402
    DEFAULT_EXCL_DIR,
    DEFAULT_FRAMES_ROOT,
    DEFAULT_MANIFEST_PATH,
    IMAGENET_MEAN,
    IMAGENET_STD,
    _load_rgb_tensor,
    _masked_downsample_depth,
    _scale_intrinsics,
    build_clean_k1_splits,
    canonical_room_keys,
)
from spatial_v2.eval_stage1a import compute_clip_geometry_metrics  # noqa: E402
from spatial_v2.eval_stage1b_geom import load_stage1b_deployable_model  # noqa: E402
from spatial_v2.geo_heads import compute_gravity_leveled_poses  # noqa: E402
from spatial_v2.native_slots import (  # noqa: E402
    cov3_se3_invariants,
    smooth_spd3_principal_extents,
    sym3_inv_and_logdet,
)
from spatial_v2.stage2_data import (  # noqa: E402
    Stage2RoomExclusionGuard,
    assert_no_tool_telemetry,
)

MAX_OBJ_SLOTS = 48
MAX_PROMPT_TOKENS = 40
CHIRAL_LABELS = ("front", "right", "back", "left")
CHIRAL_LABEL_TO_IDX = {k: i for i, k in enumerate(CHIRAL_LABELS)}
CHIRAL_OPPOSITE_IDX = (2, 3, 0, 1)


# ---------------------------------------------------------------------------
# Clean Prompt-Only Parsers (ZERO Trace / Tool Telemetry Access!)
# ---------------------------------------------------------------------------


def parse_relative_size_pair(prompt: str) -> Optional[Tuple[str, str]]:
    pats = [
        r"from (?:the )?(.+?) vs\.? (?:the )?(.+?)[\.\?]?$",
        r"larger:\s*(?:the )?(.+?)\s+or\s+(?:the )?(.+?)(?:\?|\.|Answer|$)",
        r"in this room,\s*(?:the )?(.+?)\s+or\s+(?:the )?(.+?)\??$",
        r"Between (?:the )?(.+?)\s+and\s+(?:the )?(.+?),\s+identify",
        r"is (?:the )?(.+?)\s+or\s+(?:the )?(.+?)\s+larger along",
    ]
    for pat in pats:
        m = re.search(pat, prompt, flags=re.IGNORECASE)
        if m:
            a = m.group(1).strip(" .?,\"'")
            b = m.group(2).strip(" .?,\"'")
            if a and b:
                return a, b
    return None


def parse_motion_frames(prompt: str) -> Optional[Tuple[int, int]]:
    fs = [int(x) for x in re.findall(r"(?:frame|pose)\s*#?(\d+)", prompt, flags=re.IGNORECASE)]
    if len(fs) == 2:
        return fs[0], fs[1]
    return None


def parse_chiral_prompt(prompt: str) -> Optional[Tuple[str, str, str, str]]:
    """Extract (anchor, ref, target, facing) strictly from clean prompt text."""
    pats = [
        # Rebase coordinates to the X facing toward/away from the Y; state whether the Z is in ...
        r"Rebase coordinates to (?:the )?(.+?) facing (toward|away from) (?:the )?(.+?);\s*state whether (?:the )?(.+?) is in",
        # Positioned at the X with heading directed toward/away from the Y, report the quadrant (...) of the Z.
        r"Positioned at (?:the )?(.+?) with heading directed (toward|away from) (?:the )?(.+?),\s*report the quadrant.*?of (?:the )?(.+?)[\.\?]?$",
        # From the position of the X while turned toward/away from the Y, classify the bearing of the Z as ...
        r"From the position of (?:the )?(.+?) while turned (toward|away from) (?:the )?(.+?),\s*classify the bearing of (?:the )?(.+?) as",
        # Anchor at the X oriented toward/away from the Y in a gravity-leveled frame: is the Z to your ...
        r"Anchor at (?:the )?(.+?) oriented (toward|away from) (?:the )?(.+?) in a gravity-leveled frame:\s*is (?:the )?(.+?) to your",
        # Imagine standing at the X and facing directly toward/away from the Y. In which quadrant (...) does the Z lie?
        r"Imagine standing at (?:the )?(.+?) and facing directly (toward|away from) (?:the )?(.+?)\.\s*In which quadrant.*?does (?:the )?(.+?) lie",
        # If a robot stands at the X looking toward/away from the Y, which 4-way egocentric sector (...) contains the Z?
        r"If a robot stands at (?:the )?(.+?) looking (toward|away from) (?:the )?(.+?),\s*which 4-way egocentric sector.*?contains (?:the )?(.+?)[\.\?]?$",
    ]
    for pat in pats:
        m = re.search(pat, prompt, flags=re.IGNORECASE)
        if m:
            anchor = m.group(1).strip(" .?,\"'")
            facing_raw = m.group(2).strip().lower()
            facing = "toward" if "toward" in facing_raw else "away"
            ref = m.group(3).strip(" .?,\"'")
            target = m.group(4).strip(" .?,\"'")
            return anchor, ref, target, facing
    return None


def parse_disambig_prompt(prompt: str) -> Optional[Tuple[str, int, str]]:
    """Extract (disambig_obj, first_frame_1idx, other_obj) strictly from clean prompt text."""
    m_obj = re.search(r"'([^']+)'", prompt)
    m_f = re.search(r"frame\s*#?(\d+)", prompt, flags=re.IGNORECASE)
    if not m_obj or not m_f:
        return None
    obj1 = m_obj.group(1).strip()
    f1 = int(m_f.group(1))
    # Extract second object after "to the " or "from the "
    m2 = re.search(r"(?:to|from) (?:the )?([a-z0-9][a-z0-9 _\-]+?)(?:\s+in\s+(?:meters|centimeters|feet|inches)|\s*\(|[\.\?]$)", prompt, flags=re.IGNORECASE)
    obj2 = m2.group(1).strip(" .?,\"'") if m2 else ""
    return obj1, f1, obj2


def normalize_room(room: str) -> str:
    return room.strip().replace("::", "/")


# ---------------------------------------------------------------------------
# Step 1: Zero-Leak Split & Exact Counterfactual Twin Dataset
# ---------------------------------------------------------------------------


def build_split_and_rows() -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    guard = Stage2RoomExclusionGuard(DEFAULT_EXCL_DIR)
    train_caps, heldout_caps, _, k1_stats = build_clean_k1_splits(
        DEFAULT_MANIFEST_PATH, DEFAULT_FRAMES_ROOT, DEFAULT_EXCL_DIR
    )
    cap_by_can = {c.canonical: c for c in train_caps}
    heldout_rooms = set()
    for c in heldout_caps:
        heldout_rooms.update(canonical_room_keys(c.canonical, c.room))

    raw_rows = [json.loads(line) for line in E05_JSONL.open("r") if line.strip()]
    assert len(raw_rows) == 5476, f"Expected 5476 E05 v2 rows, got {len(raw_rows)}"

    # Fail-closed exclusion + zero-tool telemetry audit on EVERY SINGLE ROW
    e05_rooms_all = set()
    e05_caps_all = set()
    for r in raw_rows:
        scene = str(r["canonical_scene"]).strip()
        room = normalize_room(str(r["canonical_room"]))
        hits = guard.hits_for_capture(scene, room)
        if hits:
            raise RuntimeError(f"LEAKAGE DETECTED in E05 row {r['row_id']}: {scene} hits {hits}")
        if r.get("exclusion_sha256") != guard.expected_e05_exclusion_sha256:
            raise RuntimeError(f"exclusion_sha256 mismatch on {r['row_id']}")
        if scene not in cap_by_can:
            raise RuntimeError(f"Capture {scene} not in clean K1 train split!")
        if canonical_room_keys(scene, room) & heldout_rooms:
            raise RuntimeError(f"Room overlap with K1-heldout detected for {scene}!")
        assert_no_tool_telemetry(str(r["prompt"]), "prompt")
        assert_no_tool_telemetry(str(r["gt_solver"]["canonical_answer"]), "canonical_answer")
        e05_rooms_all.add(room)
        e05_caps_all.add(scene)

    # Identify exact chiral 180-deg twin pairs & motion fwd/rev pairs first for stratified split audit
    chiral_buckets: Dict[Tuple[str, str, str, str, float], List[Dict[str, Any]]] = defaultdict(list)
    chiral_parsed = 0
    for r in raw_rows:
        if r["task_family"].startswith("chiral_direction_"):
            parsed = parse_chiral_prompt(r["prompt"])
            assert parsed is not None, f"Failed chiral prompt parse: {r['prompt']}"
            chiral_parsed += 1
            anchor, ref, target, facing = parsed
            r["_parsed_chiral"] = (anchor.lower(), ref.lower(), target.lower(), facing)
            margin = round(float(r["gt_solver"]["boundary_margin_deg"]), 2)
            chiral_buckets[(r["canonical_scene"], anchor.lower(), ref.lower(), target.lower(), margin)].append(r)

    chiral_pair_rows: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    chiral_paired_ids = set()
    for k, grp in sorted(chiral_buckets.items()):
        tows = sorted([x for x in grp if x["task_family"] == "chiral_direction_toward"], key=lambda x: x["row_id"])
        aways = sorted([x for x in grp if x["task_family"] == "chiral_direction_away"], key=lambda x: x["row_id"])
        for t, a in zip(tows, aways):
            bt = float(t["gt_solver"]["bearing_deg"])
            ba = float(a["gt_solver"]["bearing_deg"])
            ang_diff = abs(((bt - ba + 180.0) % 360.0) - 180.0)
            yt = CHIRAL_LABEL_TO_IDX[str(t["gt_solver"]["canonical_answer"]).strip().lower()]
            ya = CHIRAL_LABEL_TO_IDX[str(a["gt_solver"]["canonical_answer"]).strip().lower()]
            if abs(ang_diff - 180.0) < 0.25 and CHIRAL_OPPOSITE_IDX[yt] == ya:
                chiral_pair_rows.append((t, a))
                chiral_paired_ids.add(t["row_id"])
                chiral_paired_ids.add(a["row_id"])

    # Exact E05 motion fwd/rev pairs
    mot_buckets: Dict[Tuple[str, int, int], List[Dict[str, Any]]] = defaultdict(list)
    for r in raw_rows:
        if r["task_family"].startswith("camera_motion_"):
            fp = parse_motion_frames(r["prompt"])
            assert fp is not None, f"Failed motion frame parse: {r['prompt']}"
            r["_parsed_motion_frames"] = fp
            mot_buckets[(r["canonical_scene"], min(fp), max(fp))].append(r)

    exact_e05_mot_pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    for k, grp in sorted(mot_buckets.items()):
        fwds = sorted([x for x in grp if x["task_family"] == "camera_motion_forward"], key=lambda x: x["row_id"])
        revs = sorted([x for x in grp if x["task_family"] == "camera_motion_reversed"], key=lambda x: x["row_id"])
        for f, rv in zip(fwds, revs):
            if (
                abs(float(f["gt_solver"]["raw_m"]) - float(rv["gt_solver"]["raw_m"])) < 1e-3
                and abs(float(f["gt_solver"]["yaw_deg"]) + float(rv["gt_solver"]["yaw_deg"])) < 0.25
            ):
                exact_e05_mot_pairs.append((f, rv))

    # Room-disjoint split strictly inside K1 train:
    # Start with all 22 canonical BS3/QMG `eval_dev_rooms` (strictly unseen by QMG) +
    # 6 deterministic stratified `thresh_calib_rooms` (2 per dataset) -> 28 unseen `dev_twins` rooms!
    bs3_meta = json.loads(BS3_META.read_text())
    eval22 = set(normalize_room(x) for x in bs3_meta["eval_dev_rooms"])
    calib20 = set(normalize_room(x) for x in bs3_meta["thresh_calib_rooms"])
    assert eval22.issubset(e05_rooms_all)
    assert calib20.issubset(e05_rooms_all)

    room_chiral_cnt = Counter(normalize_room(t["canonical_room"]) for t, _ in chiral_pair_rows)
    room_mot_cnt = Counter(normalize_room(f["canonical_room"]) for f, _ in exact_e05_mot_pairs)
    room_disambig_cnt = Counter(
        normalize_room(r["canonical_room"]) for r in raw_rows if r["task_family"] == "multi_instance_disambig"
    )

    extra_dev: List[str] = []
    for ds in ("scannet", "scannetpp", "arkitscenes"):
        cands = [rm for rm in sorted(calib20) if rm.startswith(f"{ds}/")]
        cands.sort(
            key=lambda rm: (
                -(room_chiral_cnt[rm] + 2 * room_mot_cnt[rm] + (1 if room_disambig_cnt[rm] > 0 else 0)),
                rm,
            )
        )
        extra_dev.extend(cands[:2])

    dev_twins_rooms = sorted(eval22 | set(extra_dev))
    train_rooms = sorted(e05_rooms_all - set(dev_twins_rooms))
    assert len(dev_twins_rooms) == 28, f"Expected 28 dev_twins rooms, got {len(dev_twins_rooms)}"
    assert len(train_rooms) == len(e05_rooms_all) - 28

    # Hard ScanNet rescan prefix disjointness check!
    train_keys = set()
    for rm in train_rooms:
        train_keys.update(canonical_room_keys(rm, rm))
    dev_keys = set()
    for rm in dev_twins_rooms:
        dev_keys.update(canonical_room_keys(rm, rm))
    assert len(train_keys & dev_keys) == 0, f"Room/rescan overlap between train and dev_twins: {train_keys & dev_keys}"
    assert len(train_keys & heldout_rooms) == 0
    assert len(dev_keys & heldout_rooms) == 0

    dev_set = set(dev_twins_rooms)

    # Build unified dataset rows + exact twin pair list
    # Task types:
    #   - "chiral_4way"      : 4-way classification {front, right, back, left} (exact E05 v2 chiral rows)
    #   - "motion_yaw_2way"  : 2-way classification {ccw_left=0, cw_right=1} (exact temporal reversal twins from E05 camera_motion yaw_deg)
    #   - "rel_size_2way"    : 2-way classification {first_obj=0, second_obj=1} (exact E05 relative_size + order-swap twins)
    #   - "reg_distance_m"   : numeric regression raw_m (metric_distance, multi_instance_disambig, ego_polar_out_of_view_cam_k, camera_motion distance)
    #   - "reg_size_m"       : numeric regression raw_m (small_object_size_lt30cm)
    #   - "reg_count"        : numeric regression count (large_set_count_ge5)
    dataset_rows: List[Dict[str, Any]] = []
    row_id_to_idx: Dict[str, int] = {}

    def _add_row(entry: Dict[str, Any]) -> int:
        idx = len(dataset_rows)
        entry["idx"] = idx
        dataset_rows.append(entry)
        row_id_to_idx[entry["row_id"]] = idx
        return idx

    # 1. Add ALL 5,476 exact verified E05 v2 rows
    for r in raw_rows:
        fam = str(r["task_family"])
        room = normalize_room(str(r["canonical_room"]))
        split = "dev_twins" if room in dev_set else "train"
        gt = r["gt_solver"]
        cf0 = [int(f) - 1 for f in r["contact_frames_1idx"]]
        base = {
            "row_id": str(r["row_id"]),
            "source": "e05_v2_exact",
            "split": split,
            "canonical_scene": str(r["canonical_scene"]),
            "canonical_room": room,
            "dataset": str(r["dataset"]),
            "task_family": fam,
            "prompt": str(r["prompt"]),
            "contact_frames_0idx": cf0,
            "is_twin_member": False,
            "is_ordinary_non_twin": False,
        }

        if fam in ("chiral_direction_toward", "chiral_direction_away"):
            anchor, ref, target, facing = r["_parsed_chiral"]
            ans = str(gt["canonical_answer"]).strip().lower()
            base.update(
                {
                    "head_type": "chiral_4way",
                    "target_cls": CHIRAL_LABEL_TO_IDX[ans],
                    "target_val": float(gt["bearing_deg"]),
                    "canonical_answer": ans,
                    "is_twin_member": r["row_id"] in chiral_paired_ids,
                    "meta": {
                        "anchor": anchor,
                        "ref": ref,
                        "target": target,
                        "facing": facing,
                        "bearing_deg": float(gt["bearing_deg"]),
                        "boundary_margin_deg": float(gt["boundary_margin_deg"]),
                    },
                }
            )
        elif fam == "relative_size_neighbor_guard":
            pair = parse_relative_size_pair(r["prompt"])
            assert pair is not None, f"Failed relative_size parse: {r['prompt']}"
            obj_a, obj_b = pair
            ans = str(gt["canonical_answer"]).strip().lower()
            if ans == obj_a.lower():
                cls = 0
            elif ans == obj_b.lower():
                cls = 1
            else:
                raise RuntimeError(f"Answer {ans!r} not in parsed pair {pair} for {r['prompt']}")
            base.update(
                {
                    "head_type": "rel_size_2way",
                    "target_cls": cls,
                    "target_val": float(gt["raw_m"]),
                    "canonical_answer": ans,
                    "is_twin_member": True,
                    "meta": {"obj_a": obj_a.lower(), "obj_b": obj_b.lower(), "raw_diff_m": float(gt["raw_m"])},
                }
            )
        elif fam in ("camera_motion_forward", "camera_motion_reversed"):
            fa, fb = r["_parsed_motion_frames"]
            base.update(
                {
                    "head_type": "reg_distance_m",
                    "target_cls": -1,
                    "target_val": float(gt["raw_m"]),
                    "canonical_answer": str(gt["canonical_answer"]),
                    "is_ordinary_non_twin": True,
                    "meta": {"fa": fa, "fb": fb, "yaw_deg": float(gt["yaw_deg"]), "unit": str(gt["unit"])},
                }
            )
        elif fam == "multi_instance_disambig":
            dp = parse_disambig_prompt(r["prompt"])
            base.update(
                {
                    "head_type": "reg_distance_m",
                    "target_cls": -1,
                    "target_val": float(gt["raw_m"]),
                    "canonical_answer": str(gt["canonical_answer"]),
                    "is_ordinary_non_twin": False,
                    "meta": {
                        "disambig_obj": dp[0].lower() if dp else "",
                        "first_frame_1idx": dp[1] if dp else 1,
                        "other_obj": dp[2].lower() if dp else "",
                        "unit": str(gt["unit"]),
                    },
                }
            )
        elif fam in ("metric_distance", "ego_polar_out_of_view_cam_k"):
            base.update(
                {
                    "head_type": "reg_distance_m",
                    "target_cls": -1,
                    "target_val": float(gt["raw_m"]),
                    "canonical_answer": str(gt["canonical_answer"]),
                    "is_ordinary_non_twin": True,
                    "meta": {"unit": str(gt["unit"])},
                }
            )
        elif fam == "small_object_size_lt30cm":
            base.update(
                {
                    "head_type": "reg_size_m",
                    "target_cls": -1,
                    "target_val": float(gt["raw_m"]),
                    "canonical_answer": str(gt["canonical_answer"]),
                    "is_ordinary_non_twin": True,
                    "meta": {"unit": str(gt["unit"])},
                }
            )
        elif fam == "large_set_count_ge5":
            base.update(
                {
                    "head_type": "reg_count",
                    "target_cls": -1,
                    "target_val": float(gt["exact_val"]),
                    "canonical_answer": str(gt["canonical_answer"]),
                    "is_ordinary_non_twin": True,
                    "meta": {},
                }
            )
        else:
            raise RuntimeError(f"Unknown E05 task family: {fam}")

        _add_row(base)

    # 2. Build exact Twin Pairs list across 4 counterfactual twin types!
    twin_pairs: List[Dict[str, Any]] = []

    # (a) Exact Chiral 180-deg Twins (505 exact pairs from E05 v2)
    for t, a in chiral_pair_rows:
        idx_a = row_id_to_idx[t["row_id"]]
        idx_b = row_id_to_idx[a["row_id"]]
        assert dataset_rows[idx_a]["split"] == dataset_rows[idx_b]["split"]
        assert dataset_rows[idx_a]["canonical_room"] == dataset_rows[idx_b]["canonical_room"]
        twin_pairs.append(
            {
                "pair_id": f"chiral_{len(twin_pairs):04d}",
                "twin_type": "chiral_180",
                "split": dataset_rows[idx_a]["split"],
                "canonical_scene": dataset_rows[idx_a]["canonical_scene"],
                "canonical_room": dataset_rows[idx_a]["canonical_room"],
                "idx_a": idx_a,
                "idx_b": idx_b,
                "is_non_prior": dataset_rows[idx_a]["target_cls"] != 0,  # not default toward->front
                "is_exact_e05_pair": True,
            }
        )

    # (b) Exact Motion Reversal Yaw Twins (from E05 v2 camera_motion exact yaw_deg, |yaw_deg| > 10 deg)
    # Build one paired (fa->fb, fb->fa) motion_yaw_2way twin per unique (scene, min(fa,fb), max(fa,fb))
    exact_e05_mot_keys = set(
        (f["canonical_scene"], min(f["_parsed_motion_frames"]), max(f["_parsed_motion_frames"]))
        for f, _ in exact_e05_mot_pairs
    )
    for (scene, f_lo, f_hi), grp in sorted(mot_buckets.items()):
        # Prefer forward row (fa < fb) as canonical reference; otherwise flip sign cleanly
        ref_row = None
        for x in grp:
            fa, fb = x["_parsed_motion_frames"]
            if fa < fb:
                ref_row = x
                yaw_lo_to_hi = float(x["gt_solver"]["yaw_deg"])
                break
        if ref_row is None:
            ref_row = grp[0]
            yaw_lo_to_hi = -float(ref_row["gt_solver"]["yaw_deg"])
        if abs(yaw_lo_to_hi) <= 10.0:
            continue

        room = normalize_room(str(ref_row["canonical_room"]))
        split = "dev_twins" if room in dev_set else "train"
        # Construct 6 evenly spaced frames spanning [f_lo..f_hi] in forward vs reversed order!
        cf_fwd = [int(round(x)) - 1 for x in np.linspace(f_lo, f_hi, 6)]
        cf_rev = list(reversed(cf_fwd))
        cls_fwd = 1 if yaw_lo_to_hi > 0.0 else 0
        cls_rev = 1 - cls_fwd

        idx_fwd = _add_row(
            {
                "row_id": f"motyaw_fwd_{scene.replace('/', '_')}_{f_lo}_{f_hi}",
                "source": "e05_v2_motion_yaw_twin",
                "split": split,
                "canonical_scene": scene,
                "canonical_room": room,
                "dataset": str(ref_row["dataset"]),
                "task_family": "motion_yaw_forward",
                "head_type": "motion_yaw_2way",
                "prompt": (
                    f"Tracking camera motion forward from frame {f_lo} to frame {f_hi} in a gravity-leveled frame, "
                    f"did the camera turn clockwise (right) or counterclockwise (left)?"
                ),
                "contact_frames_0idx": cf_fwd,
                "target_cls": cls_fwd,
                "target_val": float(yaw_lo_to_hi),
                "canonical_answer": "clockwise" if cls_fwd == 1 else "counterclockwise",
                "is_twin_member": True,
                "is_ordinary_non_twin": False,
                "meta": {"fa": f_lo, "fb": f_hi, "yaw_deg": float(yaw_lo_to_hi), "raw_m": float(ref_row["gt_solver"]["raw_m"])},
            }
        )
        idx_rev = _add_row(
            {
                "row_id": f"motyaw_rev_{scene.replace('/', '_')}_{f_hi}_{f_lo}",
                "source": "e05_v2_motion_yaw_twin",
                "split": split,
                "canonical_scene": scene,
                "canonical_room": room,
                "dataset": str(ref_row["dataset"]),
                "task_family": "motion_yaw_reversed",
                "head_type": "motion_yaw_2way",
                "prompt": (
                    f"Tracking camera motion in reverse from frame {f_hi} to frame {f_lo} in a gravity-leveled frame, "
                    f"did the camera turn clockwise (right) or counterclockwise (left)?"
                ),
                "contact_frames_0idx": cf_rev,
                "target_cls": cls_rev,
                "target_val": float(-yaw_lo_to_hi),
                "canonical_answer": "clockwise" if cls_rev == 1 else "counterclockwise",
                "is_twin_member": True,
                "is_ordinary_non_twin": False,
                "meta": {"fa": f_hi, "fb": f_lo, "yaw_deg": float(-yaw_lo_to_hi), "raw_m": float(ref_row["gt_solver"]["raw_m"])},
            }
        )
        twin_pairs.append(
            {
                "pair_id": f"motyaw_{len(twin_pairs):04d}",
                "twin_type": "motion_yaw_reversal",
                "split": split,
                "canonical_scene": scene,
                "canonical_room": room,
                "idx_a": idx_fwd,
                "idx_b": idx_rev,
                "is_non_prior": True,
                "is_exact_e05_pair": (scene, f_lo, f_hi) in exact_e05_mot_keys,
            }
        )

    # (c) Exact Relative-Size Order-Swap Twins (611 exact E05 rows paired with swapped (obj_b, obj_a)!)
    orig_rel_indices = [r["idx"] for r in dataset_rows if r["task_family"] == "relative_size_neighbor_guard"]
    for idx_orig in orig_rel_indices:
        ro = dataset_rows[idx_orig]
        oa = ro["meta"]["obj_a"]
        ob = ro["meta"]["obj_b"]
        idx_swap = _add_row(
            {
                "row_id": f"{ro['row_id']}_orderswap",
                "source": "e05_v2_relsize_orderswap_twin",
                "split": ro["split"],
                "canonical_scene": ro["canonical_scene"],
                "canonical_room": ro["canonical_room"],
                "dataset": ro["dataset"],
                "task_family": "relative_size_neighbor_guard_swap",
                "head_type": "rel_size_2way",
                "prompt": f"Based on 3D oriented box dimensions, name whichever is larger: {ob} or {oa}.",
                "contact_frames_0idx": list(ro["contact_frames_0idx"]),
                "target_cls": 1 - int(ro["target_cls"]),
                "target_val": float(ro["target_val"]),
                "canonical_answer": ro["canonical_answer"],
                "is_twin_member": True,
                "is_ordinary_non_twin": False,
                "meta": {"obj_a": ob, "obj_b": oa, "raw_diff_m": ro["meta"]["raw_diff_m"]},
            }
        )
        twin_pairs.append(
            {
                "pair_id": f"relsize_{len(twin_pairs):04d}",
                "twin_type": "rel_size_swap",
                "split": ro["split"],
                "canonical_scene": ro["canonical_scene"],
                "canonical_room": ro["canonical_room"],
                "idx_a": idx_orig,
                "idx_b": idx_swap,
                "is_non_prior": True,
                "is_exact_e05_pair": True,
            }
        )

    # (d) Exact E05 Multi-Instance Disambiguation Same-(scene, obj, other_obj) pairs
    dis_buckets: Dict[Tuple[str, str, str], List[int]] = defaultdict(list)
    for r in dataset_rows:
        if r["task_family"] == "multi_instance_disambig":
            m = r["meta"]
            if m["disambig_obj"] and m["other_obj"]:
                dis_buckets[(r["canonical_scene"], m["disambig_obj"], m["other_obj"])].append(r["idx"])
    for k, idxs in sorted(dis_buckets.items()):
        # Pick pairs referencing DIFFERENT first_frame_1idx instances with meaningfully different distance
        by_f: Dict[int, int] = {}
        for idx in idxs:
            f1 = int(dataset_rows[idx]["meta"]["first_frame_1idx"])
            if f1 not in by_f:
                by_f[f1] = idx
        uniq_idxs = [by_f[f] for f in sorted(by_f)]
        if len(uniq_idxs) >= 2:
            ia, ib = uniq_idxs[0], uniq_idxs[1]
            dataset_rows[ia]["is_twin_member"] = True
            dataset_rows[ib]["is_twin_member"] = True
            twin_pairs.append(
                {
                    "pair_id": f"disambig_{len(twin_pairs):04d}",
                    "twin_type": "multi_instance_disambig",
                    "split": dataset_rows[ia]["split"],
                    "canonical_scene": dataset_rows[ia]["canonical_scene"],
                    "canonical_room": dataset_rows[ia]["canonical_room"],
                    "idx_a": ia,
                    "idx_b": ib,
                    "is_non_prior": True,
                    "is_exact_e05_pair": True,
                }
            )

    # Summarize split stats
    split_counts = {
        "n_train_rooms": len(train_rooms),
        "n_dev_twins_rooms": len(dev_twins_rooms),
        "n_captures": len(e05_caps_all),
        "train_rows": sum(1 for r in dataset_rows if r["split"] == "train"),
        "dev_twins_rows": sum(1 for r in dataset_rows if r["split"] == "dev_twins"),
        "dev_twins_e05_exact_rows": sum(1 for r in dataset_rows if r["split"] == "dev_twins" and r["source"] == "e05_v2_exact"),
        "dev_twins_ordinary_rows": sum(1 for r in dataset_rows if r["split"] == "dev_twins" and r["is_ordinary_non_twin"]),
        "twin_pairs_by_split_type": {
            f"{sp}:{tt}": sum(1 for p in twin_pairs if p["split"] == sp and p["twin_type"] == tt)
            for sp in ("train", "dev_twins")
            for tt in ("chiral_180", "motion_yaw_reversal", "rel_size_swap", "multi_instance_disambig")
        },
        "exact_e05_motion_pairs_total": len(exact_e05_mot_pairs),
    }

    split_manifest = {
        "exclusion_dir_sha256": guard.excl_dir_sha256,
        "expected_e05_exclusion_sha256": guard.expected_e05_exclusion_sha256,
        "k1_split_sha256": k1_stats["split_sha256"],
        "train_rooms": train_rooms,
        "dev_twins_rooms": dev_twins_rooms,
        "dev_twins_eval22_rooms": sorted(eval22),
        "dev_twins_extra_calib6_rooms": sorted(extra_dev),
        "captures": sorted(e05_caps_all),
        "counts": split_counts,
    }
    split_manifest["manifest_sha256"] = hashlib.sha256(
        json.dumps(
            {"train_rooms": train_rooms, "dev_twins_rooms": dev_twins_rooms, "captures": sorted(e05_caps_all)},
            sort_keys=True,
        ).encode()
    ).hexdigest()

    print("[SPLIT] Zero-leak split built:", json.dumps(split_counts, indent=2), flush=True)
    return split_manifest, dataset_rows, twin_pairs, cap_by_can


# ---------------------------------------------------------------------------
# Step 2: Real Stage-1B-Geom v3 (da3_metric_exported=False) + SE(3) GeoControlSlots
# ---------------------------------------------------------------------------


def _w2c_from_c2w_np(c2w: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    R_c2w = c2w[:, :3, :3].astype(np.float64)
    t_c2w = c2w[:, :3, 3].astype(np.float64)
    R_w2c = np.transpose(R_c2w, (0, 2, 1))
    t_w2c = -np.einsum("vij,vj->vi", R_w2c, t_c2w)
    return R_w2c.astype(np.float32), t_w2c.astype(np.float32)


def _canonical_gt_poses_np(c2w: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    R_w2c, t_w2c = _w2c_from_c2w_np(c2w)
    g0 = R_w2c[0] @ np.array([0.0, 0.0, 1.0], dtype=np.float32)
    rot_c, trans_c = compute_gravity_leveled_poses(
        torch.from_numpy(R_w2c).unsqueeze(0),
        torch.from_numpy(t_w2c).unsqueeze(0),
        torch.from_numpy(g0).unsqueeze(0),
    )
    return rot_c[0].numpy(), trans_c[0].numpy()


def _lift_and_fuse_object_slot_se3(
    inst_masks_all: np.ndarray,   # [32, H_d, W_d] int32
    iid: int,
    z_hi_raw: np.ndarray,         # [32, 280, 280] float32
    K_pred_hi: np.ndarray,        # [32, 3, 3] float32 (scaled to 280x280)
    R_w2c_pred: np.ndarray,       # [32, 3, 3] float32 (gravity-leveled)
    t_w2c_pred: np.ndarray,       # [32, 3] float32 (gravity-leveled)
) -> Optional[Dict[str, Any]]:
    """Lift one 2D object track through REAL Stage-1B-Geom v3 depth & poses via Cauchy IRLS + R Sigma R^T fusion."""
    V, H_m, W_m = inst_masks_all.shape
    H_d, W_d = z_hi_raw.shape[1], z_hi_raw.shape[2]

    vis_frames: List[int] = []
    obs_mu_w: List[np.ndarray] = []
    obs_cov_loc_w: List[np.ndarray] = []
    obs_cov_sp_w: List[np.ndarray] = []
    obs_weights: List[float] = []
    per_frame_px: Dict[int, int] = {}

    scale_y = float(H_d) / float(H_m)
    scale_x = float(W_d) / float(W_m)

    for v in range(V):
        m = inst_masks_all[v] == iid
        n_px = int(m.sum())
        if n_px < 10:
            continue
        vis_frames.append(v)
        per_frame_px[v] = n_px

        ys, xs = np.where(m)
        # Subsample up to 256 pixels evenly for crisp fast Cauchy IRLS
        if len(ys) > 256:
            step = max(1, len(ys) // 256)
            ys = ys[::step][:256]
            xs = xs[::step][:256]

        yd = np.clip(np.round((ys + 0.5) * scale_y - 0.5).astype(np.int64), 0, H_d - 1)
        xd = np.clip(np.round((xs + 0.5) * scale_x - 0.5).astype(np.int64), 0, W_d - 1)
        zv = z_hi_raw[v, yd, xd].astype(np.float64)
        valid = np.isfinite(zv) & (zv > 0.12) & (zv < 14.0)
        if int(valid.sum()) < 6:
            continue
        xd = xd[valid].astype(np.float64) + 0.5
        yd = yd[valid].astype(np.float64) + 0.5
        zv = zv[valid]

        # Asymmetric Cauchy IRLS against background depth-edge bleed (matching QMGToSE3SlotBridge)
        w = np.ones_like(zv)
        for _ in range(2):
            z_bar = np.sum(w * zv) / max(1e-9, np.sum(w))
            mad = max(0.08, float(np.median(np.abs(zv - z_bar))))
            resid = (zv - z_bar) / (1.4 * mad)
            resid = np.where(zv > z_bar, resid * 1.5, resid)
            w = 1.0 / (1.0 + resid * resid)
        w = w / max(1e-9, np.sum(w))

        fx = float(K_pred_hi[v, 0, 0])
        fy = float(K_pred_hi[v, 1, 1])
        cx = float(K_pred_hi[v, 0, 2])
        cy = float(K_pred_hi[v, 1, 2])
        if abs(fx) < 1.0 or abs(fy) < 1.0:
            continue

        pts_cam = np.stack([(xd - cx) * zv / fx, (yd - cy) * zv / fy, zv], axis=-1)  # [P, 3]
        mu_cam = np.sum(w[:, None] * pts_cam, axis=0)
        diff = pts_cam - mu_cam[None, :]
        cov_sp_cam = np.einsum("p,pi,pj->ij", w, diff, diff) + 1e-4 * np.eye(3)

        # Anisotropic viewing-ray measurement covariance (tight lateral, wider radial)
        r_norm = max(0.15, float(np.linalg.norm(mu_cam)))
        ray_u = mu_cam / r_norm
        sig_rad = max(0.08, 0.12 * r_norm)
        sig_lat = max(0.06, 0.02 * r_norm)
        outer = np.outer(ray_u, ray_u)
        cov_loc_cam = (sig_rad ** 2) * outer + (sig_lat ** 2) * (np.eye(3) - outer) + 0.10 * cov_sp_cam

        # Exact SE(3) transport into Stage-1B-Geom v3 gravity-leveled world frame:
        # mu_w = R_c2w @ mu_cam + t_c2w = R_w2c^T @ (mu_cam - t_w2c)
        # cov_w = R_c2w @ cov_cam @ R_c2w^T
        R_w2c = R_w2c_pred[v].astype(np.float64)
        t_w2c = t_w2c_pred[v].astype(np.float64)
        R_c2w = R_w2c.T
        mu_w = R_c2w @ (mu_cam - t_w2c)
        cov_loc_w = R_c2w @ cov_loc_cam @ R_c2w.T
        cov_sp_w = R_c2w @ cov_sp_cam @ R_c2w.T

        if not (np.isfinite(mu_w).all() and np.isfinite(cov_loc_w).all()):
            continue

        obs_mu_w.append(mu_w)
        obs_cov_loc_w.append(0.5 * (cov_loc_w + cov_loc_w.T))
        obs_cov_sp_w.append(0.5 * (cov_sp_w + cov_sp_w.T))
        obs_weights.append(math.sqrt(float(n_px)))

    if not obs_mu_w:
        return None

    # Exact fp64 SE(3) precision-weighted Gaussian belief fusion (Sigma^{-1} = sum_v Lambda_v)
    mu_arr = torch.from_numpy(np.stack(obs_mu_w, axis=0)).float()        # [M, 3]
    cov_loc_arr = torch.from_numpy(np.stack(obs_cov_loc_w, axis=0)).float()  # [M, 3, 3]
    cov_sp_arr = torch.from_numpy(np.stack(obs_cov_sp_w, axis=0)).float()    # [M, 3, 3]
    wt_arr = torch.tensor(obs_weights, dtype=torch.float32)
    wt_norm = wt_arr / wt_arr.sum().clamp_min(1e-6)

    prec_arr, _ = sym3_inv_and_logdet(cov_loc_arr, eps=1e-4)  # [M, 3, 3]
    # Center around weighted mean for numerical stability
    mu_init = (wt_norm[:, None] * mu_arr).sum(dim=0)
    prec_sum = prec_arr.sum(dim=0)  # [3, 3]
    cov_fused_loc, _ = sym3_inv_and_logdet(prec_sum.unsqueeze(0), eps=1e-4)
    cov_fused_loc = cov_fused_loc[0]
    rhs = torch.einsum("mij,mj->i", prec_arr, mu_arr - mu_init[None, :])
    mu_fused = mu_init + cov_fused_loc @ rhs

    # Fused spatial covariance (combining per-view extent + multi-view point spread)
    dv = mu_arr - mu_fused[None, :]
    cov_sp_fused = (wt_norm[:, None, None] * cov_sp_arr).sum(dim=0) + 0.35 * torch.einsum(
        "m,mi,mj->ij", wt_norm, dv, dv
    )
    cov_sp_fused = 0.5 * (cov_sp_fused + cov_sp_fused.T)

    cov_inv = cov3_se3_invariants(cov_sp_fused.unsqueeze(0))[0].numpy()
    ext_3d = smooth_spd3_principal_extents(cov_sp_fused.unsqueeze(0))[0].numpy()  # sorted ascending (m)

    best_f = max(per_frame_px.items(), key=lambda kv: kv[1])[0]
    first_f = min(vis_frames)
    last_f = max(vis_frames)
    temporal = np.array(
        [
            float(first_f) / 31.0,
            float(best_f) / 31.0,
            float(last_f) / 31.0,
            float(len(vis_frames)) / 32.0,
            math.log1p(float(len(vis_frames))) / 3.5,
        ],
        dtype=np.float32,
    )

    return {
        "iid": int(iid),
        "mu_world": mu_fused.numpy().astype(np.float32),
        "cov_world": cov_sp_fused.numpy().astype(np.float32),
        "cov_inv": cov_inv.astype(np.float32),
        "extent_3d": ext_3d.astype(np.float32),
        "temporal": temporal,
        "vis_frames": vis_frames,
        "best_frame": int(best_f),
        "first_frame": int(first_f),
        "total_px": int(sum(per_frame_px.values())),
    }


@torch.no_grad()
def extract_stage1b_geom_and_slots(
    captures: List[str],
    cap_by_can: Dict[str, Any],
    device: torch.device,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    t0 = time.perf_counter()
    print(f"[STAGE1B] Loading deployable Stage-1B-Geom v3 ({STAGE1B_V3_CKPT}, da3_metric_exported=False)...", flush=True)
    trunk, depth_head, pose_head, load_meta = load_stage1b_deployable_model(
        device=device, ckpt_path=STAGE1B_V3_CKPT, compute_hashes=False
    )
    assert trunk.da3_metric is None and not load_meta["da3_metric_exported"], "da3_metric MUST be absent!"
    trunk.eval()
    depth_head.eval()
    pose_head.eval()

    captured_rel: Dict[str, torch.Tensor] = {}

    def _head_hook(_mod: nn.Module, _inp: Any, out: Any) -> None:
        captured_rel["depth"] = out.depth.detach().float()

    hook_h = trunk.da3.head.register_forward_hook(_head_hook)
    grid_h, grid_w = 20, 20
    img_h, img_w = 280, 280

    scene_slots: Dict[str, Dict[str, Any]] = {}
    geom_diags: List[Dict[str, float]] = []

    try:
        for ci, cid in enumerate(captures):
            rec = cap_by_can[cid]
            paths = list(rec.anchor_frame_paths)
            assert len(paths) == 32, f"Expected 32 anchor frames for {cid}, got {len(paths)}"

            # Two overlapping passes [0..15] and [15..31] rigidly aligned at shared frame 15
            rgb_all = _load_rgb_tensor(paths, img_h, img_w, IMAGENET_MEAN, IMAGENET_STD)  # [32, 3, 280, 280]

            def _run_chunk(idx_slice: List[int]) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
                n_v = len(idx_slice)
                x_c = rgb_all[idx_slice].unsqueeze(0).to(device)
                vm_c = torch.ones((1, n_v), dtype=torch.bool, device=device)
                captured_rel.clear()
                with torch.amp.autocast("cuda", dtype=torch.bfloat16):
                    tout = trunk(x_c, view_mask=vm_c)
                rel_full = captured_rel["depth"]  # [1, n_v, 280, 280]
                geo = pose_head(tout, depth_head, K_supplied=None, view_mask=vm_c)
                ratio_20 = (geo.z_final.float() / geo.z_rel.float().clamp(min=1e-4)).clamp(min=0.05, max=50.0)
                ratio_hi = F.interpolate(
                    ratio_20.reshape(n_v, 1, grid_h, grid_w),
                    size=(img_h, img_w),
                    mode="bilinear",
                    align_corners=False,
                ).reshape(1, n_v, img_h, img_w)
                z_hi = (rel_full * ratio_hi).clamp(min=0.10, max=15.0)[0].cpu().numpy()
                z_20 = geo.z_final[0].float().cpu().numpy()
                R_p = geo.pose_out.rot_canon[0].float().cpu().numpy()      # [n_v, 3, 3]
                t_p = geo.pose_out.trans_canon[0].float().cpu().numpy()    # [n_v, 3]
                K_20 = geo.K_eff_fine[0].float().cpu().numpy()             # [n_v, 3, 3]
                grav = geo.pose_out.gravity[0].float().cpu().numpy()
                lfx = geo.pose_out.log_fx_w[0].float().cpu().numpy()
                return z_hi, z_20, R_p, t_p, K_20, grav, lfx

            z_hi_1, z_20_1, R1, t1, K1, g1, lfx1 = _run_chunk(list(range(0, 16)))
            z_hi_2, z_20_2, R2, t2, K2, g2, lfx2 = _run_chunk(list(range(15, 32)))

            # Rigid SE(3) + scale alignment of Pass 2 onto Pass 1 using shared anchor frame 15!
            # Frame 15 is index 15 in Pass 1 and index 0 in Pass 2:
            # In world1: X_cam15 = R1[15] X_w1 + t1[15]
            # In world2: X_cam15 = R2[0]  X_w2 + t2[0]
            # Also match metric depth scale on shared frame 15
            med1 = float(np.median(z_hi_1[15]))
            med2 = float(np.median(z_hi_2[0]))
            s12 = float(np.clip(med1 / max(med2, 1e-4), 0.5, 2.0))
            z_hi_2_s = z_hi_2 * s12
            t2_s = t2 * s12
            # Align world2 -> world1 so R2_aligned[0] == R1[15], t2_aligned[0] == t1[15]
            # R_rel_w = R2[0]^T @ R1[15]
            # X_w2 = R_rel_w @ X_w1 + (R2[0]^T @ (t1[15] - t2_s[0]))
            R_w2_from_w1 = R2[0].T @ R1[15]
            t_w2_from_w1 = R2[0].T @ (t1[15] - t2_s[0])
            R2_al = np.einsum("vij,jk->vik", R2, R_w2_from_w1)
            t2_al = t2_s + np.einsum("vij,j->vi", R2, t_w2_from_w1)

            z_hi_full = np.concatenate([z_hi_1, z_hi_2_s[1:]], axis=0).astype(np.float32)  # [32, 280, 280]
            R_w2c_full = np.concatenate([R1, R2_al[1:]], axis=0).astype(np.float32)        # [32, 3, 3]
            t_w2c_full = np.concatenate([t1, t2_al[1:]], axis=0).astype(np.float32)        # [32, 3]
            K_20_full = np.concatenate([K1, K2[1:]], axis=0).astype(np.float32)            # [32, 3, 3]
            K_hi_full = _scale_intrinsics(K_20_full, grid_h, grid_w, img_h, img_w).astype(np.float32)

            # Diagnostic geometry check on Pass 1 (16 views, zero leaks)
            with np.load(rec.gt_path, allow_pickle=True) as z:
                depth_gt_16, val_gt_16 = _masked_downsample_depth(z["depth"][:16], grid_h, grid_w)
                c2w_gt_16 = z["c2w"][:16]
                K_gt_16 = z["K_frames"][:16] if "K_frames" in z.files else np.broadcast_to(z["K"], (32, 3, 3))[:16]
                src_h, src_w = z["depth"].shape[1], z["depth"].shape[2]
                rot_gt_c, trans_gt_c = _canonical_gt_poses_np(c2w_gt_16)
                R_w2c_gt, _ = _w2c_from_c2w_np(c2w_gt_16)
                grav_gt = np.einsum("vij,j->vi", R_w2c_gt.astype(np.float64), np.array([0.0, 0.0, 1.0]))
                grav_gt = (grav_gt / np.linalg.norm(grav_gt, axis=-1, keepdims=True).clip(min=1e-7)).astype(np.float32)
                lfx_gt = np.log(np.clip(np.abs(K_gt_16[:, 0, 0]) / float(src_w), 0.1, 10.0)).astype(np.float32)

                m = compute_clip_geometry_metrics(
                    rot_pred=torch.from_numpy(R1),
                    trans_pred=torch.from_numpy(t1),
                    depth_pred=torch.from_numpy(z_20_1),
                    gravity_pred=torch.from_numpy(g1),
                    log_fx_w_pred=torch.from_numpy(lfx1),
                    rot_gt=torch.from_numpy(rot_gt_c),
                    trans_gt=torch.from_numpy(trans_gt_c),
                    depth_gt=torch.from_numpy(depth_gt_16),
                    depth_valid=torch.from_numpy(val_gt_16),
                    gravity_gt=torch.from_numpy(grav_gt),
                    log_fx_w_gt=torch.from_numpy(lfx_gt),
                    view_mask=torch.ones(16, dtype=torch.bool),
                )
                geom_diags.append(m)

                inst_all = z["inst"]       # [32, H_d, W_d]
                ids_all = z["ids"]         # [M]
                labels_all = [str(x).strip().lower() for x in z["labels"]]

            # Build native Stage-1B-Geom v3 Camera Trajectory SE(3) Slots [32, 16]
            # c2w: R_c2w = R_w2c^T, t_c2w = -R_w2c^T @ t_w2c
            R_c2w_full = np.transpose(R_w2c_full, (0, 2, 1))
            t_c2w_full = -np.einsum("vij,vj->vi", R_c2w_full, t_w2c_full)
            cam_slots = np.zeros((32, 16), dtype=np.float32)
            for v in range(32):
                cam_right = R_c2w_full[v, :, 0]
                cam_down = R_c2w_full[v, :, 1]
                cam_fwd = R_c2w_full[v, :, 2]
                yaw = math.atan2(float(cam_fwd[1]), float(cam_fwd[0]))
                cam_slots[v, 0:3] = t_c2w_full[v]
                cam_slots[v, 3:6] = cam_fwd
                cam_slots[v, 6:9] = cam_right
                cam_slots[v, 9:12] = cam_down
                cam_slots[v, 12] = math.sin(yaw)
                cam_slots[v, 13] = math.cos(yaw)
                cam_slots[v, 14] = float(v) / 31.0
                cam_slots[v, 15] = 1.0  # valid camera slot indicator

            # Lift visible object instances strictly through Stage-1B-Geom v3 depth + poses!
            # Keep deterministic visibility-sorted top MAX_OBJ_SLOTS (zero question peeking!)
            id_to_label = {int(i): lbl for i, lbl in zip(ids_all, labels_all)}
            # Fast single pass pixel histogram to rank visible instances
            flat_inst = inst_all.reshape(-1)
            uniq_ids, counts = np.unique(flat_inst[flat_inst > 0], return_counts=True)
            order = np.argsort(-counts)

            obj_list: List[Dict[str, Any]] = []
            for idx_u in order:
                iid = int(uniq_ids[idx_u])
                if iid not in id_to_label:
                    continue
                if len(obj_list) >= MAX_OBJ_SLOTS:
                    break
                lifted = _lift_and_fuse_object_slot_se3(
                    inst_all, iid, z_hi_full, K_hi_full, R_w2c_full, t_w2c_full
                )
                if lifted is None:
                    continue
                lifted["label"] = id_to_label[iid]
                obj_list.append(lifted)

            scene_slots[cid] = {
                "cam_slots": cam_slots,           # [32, 16] fp32
                "R_c2w_pred": R_c2w_full,         # [32, 3, 3] fp32
                "t_c2w_pred": t_c2w_full,         # [32, 3] fp32
                "objects": obj_list,              # list[<=48] of SE(3) lifted object slots
            }

            if (ci + 1) % 25 == 0 or (ci + 1) == len(captures):
                el = time.perf_counter() - t0
                d1_m = float(np.mean([d["delta1"] for d in geom_diags]))
                rot_m = float(np.mean([d["rot_med_deg"] for d in geom_diags]))
                print(
                    f"[STAGE1B] {ci+1}/{len(captures)} ({el:.1f}s) | native raw d1={d1_m*100:.1f}% rot_med={rot_m:.2f}deg | "
                    f"mean_obj_slots={np.mean([len(v['objects']) for v in scene_slots.values()]):.1f}",
                    flush=True,
                )
    finally:
        hook_h.remove()

    del trunk, depth_head, pose_head
    torch.cuda.empty_cache()

    keys = ("absrel", "si_absrel", "delta1", "scale_ratio", "rot_med_deg", "trans_dir_med_deg", "gravity_err_deg", "fov_rel_err_pct")
    summary = {
        "da3_metric_exported": False,
        "n_captures": len(captures),
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "mean_obj_slots": round(float(np.mean([len(v["objects"]) for v in scene_slots.values()])), 2),
        "native_raw_metrics": {k: round(float(np.mean([d[k] for d in geom_diags if math.isfinite(d[k])])), 4) for k in keys},
    }
    print("[STAGE1B] Summary:", json.dumps(summary, indent=2), flush=True)
    return scene_slots, summary


# ---------------------------------------------------------------------------
# Step 3: Real m544 Qwen3.5-9B Vision (384x384) + Per-Slot Visual Pooling
# ---------------------------------------------------------------------------


@torch.no_grad()
def extract_m544_vision_features(
    captures: List[str],
    cap_by_can: Dict[str, Any],
    scene_slots: Dict[str, Dict[str, Any]],
    device: torch.device,
) -> Dict[str, Any]:
    from transformers.models.qwen3_5.modeling_qwen3_5 import (
        Qwen3_5VisionConfig,
        Qwen3_5VisionModel,
        get_vision_bilinear_indices_and_weights,
        get_vision_cu_seqlens,
        get_vision_position_ids,
    )
    from cache_qwen_features import pack_qwen_patches_batch, unshuffle_premerge_batch

    t0 = time.perf_counter()
    print(f"[M544-VIS] Loading Qwen3_5VisionModel from {QWEN_DIR}...", flush=True)
    cfg_dict = json.loads((QWEN_DIR / "config.json").read_text())
    vcfg = Qwen3_5VisionConfig(**cfg_dict["vision_config"])
    vis = Qwen3_5VisionModel(vcfg).to(device=device, dtype=torch.bfloat16).eval()
    sd = {}
    with safe_open(str(QWEN_DIR / "model-00005-of-00005.safetensors"), framework="pt", device="cpu") as f:
        for k in f.keys():
            if k.startswith("model.visual."):
                sd[k[len("model.visual.") :]] = f.get_tensor(k)
    vis.load_state_dict(sd, strict=True)

    res = 384
    h2 = w2 = res // 16  # 24
    hm = wm = h2 // 2    # 12
    bs = 32  # exact 1 capture = 32 anchor frames per batch!

    g = torch.tensor([[1, h2, w2]] * bs, device=device, dtype=torch.long)
    bi, bw = get_vision_bilinear_indices_and_weights(
        g, num_grid_per_side=vis.num_grid_per_side, spatial_merge_size=2, kwargs={}
    )
    pids = get_vision_position_ids(g, vis.spatial_merge_size, kwargs={})
    cu = get_vision_cu_seqlens(g, kwargs={})
    pe = (vis.pos_embed(bi) * bw[:, :, None]).sum(0).to(torch.bfloat16)
    rpe = vis.rotary_pos_emb(pids).reshape(pe.size(0), -1)
    emb = torch.cat((rpe, rpe), dim=-1)
    pos_emb = (emb.cos(), emb.sin())

    n_caps = len(captures)
    vis_tokens_mm = np.lib.format.open_memmap(
        str(CACHE_DIR / "vis_tokens_4x4.npy"),
        mode="w+",
        dtype=np.float16,
        shape=(n_caps, 32, 16, 1152),
    )

    for ci, cid in enumerate(captures):
        rec = cap_by_can[cid]
        imgs = []
        for p in rec.anchor_frame_paths:
            with Image.open(p) as im:
                im_r = im.convert("RGB").resize((res, res), Image.BILINEAR)
                arr = (np.asarray(im_r, dtype=np.float32) / 255.0 - 0.5) / 0.5
                imgs.append(arr.transpose(2, 0, 1))
        x_img = torch.from_numpy(np.stack(imgs, axis=0)).to(device=device, dtype=torch.bfloat16)
        xb, _ = pack_qwen_patches_batch(x_img)
        hs = vis.patch_embed(xb) + pe
        for blk in vis.blocks:
            hs = blk(hs, cu_seqlens=cu, position_embeddings=pos_emb)
        x26n = unshuffle_premerge_batch(vis.merger.norm(hs), bs, hm, wm)  # [32, 24, 24, 1152]

        # 4x4 spatial grid tokens for the 2D visual stream: [32, 16, 1152]
        x_4x4 = F.adaptive_avg_pool2d(x26n.permute(0, 3, 1, 2).float(), (4, 4))  # [32, 1152, 4, 4]
        vis_tokens_mm[ci] = x_4x4.flatten(2).transpose(1, 2).to(torch.float16).cpu().numpy()

        # Mask-pooled m544 visual appearance feature [1152] per lifted object slot!
        x26_np = x26n.float().cpu().numpy()  # [32, 24, 24, 1152]
        with np.load(rec.gt_path, allow_pickle=True) as z:
            inst_all = z["inst"]  # [32, H_d, W_d]
        inst_24 = F.interpolate(
            torch.from_numpy(inst_all).unsqueeze(1).float(), size=(24, 24), mode="nearest"
        ).squeeze(1).numpy().astype(np.int32)

        for obj in scene_slots[cid]["objects"]:
            iid = obj["iid"]
            m24 = inst_24 == iid  # [32, 24, 24]
            if m24.any():
                feat = x26_np[m24].mean(axis=0)
            else:
                bf = obj["best_frame"]
                feat = x26_np[bf].mean(axis=(0, 1))
            obj["vis_feat"] = feat.astype(np.float16)

        if (ci + 1) % 35 == 0 or (ci + 1) == n_caps:
            print(f"[M544-VIS] {ci+1}/{n_caps} captures ({time.perf_counter()-t0:.1f}s)", flush=True)

    vis_tokens_mm.flush()
    del vis
    torch.cuda.empty_cache()
    return {"elapsed_sec": round(time.perf_counter() - t0, 2), "n_captures": n_caps, "n_frames": n_caps * 32}


# ---------------------------------------------------------------------------
# Step 4: Real m544 Qwen3.5-9B Text L8 Embeddings (Prompts + Slot Labels)
# ---------------------------------------------------------------------------


@torch.no_grad()
def extract_m544_text_l8(
    dataset_rows: List[Dict[str, Any]],
    scene_slots: Dict[str, Dict[str, Any]],
    device: torch.device,
) -> Dict[str, Any]:
    from transformers import AutoTokenizer
    from transformers.models.qwen3_5.modeling_qwen3_5 import Qwen3_5TextConfig, Qwen3_5TextModel

    t0 = time.perf_counter()
    print(f"[M544-TXT] Loading Qwen3_5TextModel L0..7 from {QWEN_DIR} (fp32 GatedDeltaNet)...", flush=True)
    tok = AutoTokenizer.from_pretrained(str(QWEN_DIR), local_files_only=True)
    cfg = json.loads((QWEN_DIR / "config.json").read_text())
    idx_map = json.loads((QWEN_DIR / "model.safetensors.index.json").read_text())["weight_map"]
    tcfg_8 = Qwen3_5TextConfig(
        **{
            **cfg["text_config"],
            "num_hidden_layers": 8,
            "layer_types": cfg["text_config"]["layer_types"][:8],
        }
    )
    lm8 = Qwen3_5TextModel(tcfg_8).to(dtype=torch.bfloat16)
    needed_prefix = ("model.language_model.embed_tokens.",) + tuple(
        f"model.language_model.layers.{i}." for i in range(8)
    )
    by_shard: Dict[str, List[str]] = defaultdict(list)
    for k, shard in idx_map.items():
        if k.startswith(needed_prefix):
            by_shard[shard].append(k)
    sd = {}
    for shard, keys in by_shard.items():
        with safe_open(str(QWEN_DIR / shard), framework="pt", device="cpu") as f:
            for k in keys:
                sd[k[len("model.language_model.") :]] = f.get_tensor(k)
    lm8.load_state_dict(sd, strict=False)
    for n, p in lm8.named_parameters():
        if any(s in n for s in ("A_log", "dt_bias", "linear_attn.norm")):
            p.data = p.data.float()
    lm8 = lm8.to(device).eval()

    pad_id = tok.pad_token_id if tok.pad_token_id is not None else tok.eos_token_id
    d_lm = int(cfg["text_config"]["hidden_size"])

    # 1. Encode all unique object labels -> [4096] fp16
    uniq_labels = sorted(set(obj["label"] for sc in scene_slots.values() for obj in sc["objects"]))
    label_embs: Dict[str, np.ndarray] = {}
    prefix_ids = tok.encode("Indoor 3D object:", add_special_tokens=False)
    plen = len(prefix_ids)
    bs = 64
    for s in range(0, len(uniq_labels), bs):
        batch_l = uniq_labels[s : s + bs]
        q_ids = [tok.encode(" " + lb, add_special_tokens=False) for lb in batch_l]
        seqs = [prefix_ids + q for q in q_ids]
        mlen = max(len(x) for x in seqs)
        inp = torch.full((len(batch_l), mlen), pad_id, dtype=torch.long, device=device)
        mask = torch.zeros((len(batch_l), mlen), dtype=torch.long, device=device)
        for bi, seq in enumerate(seqs):
            inp[bi, : len(seq)] = torch.tensor(seq, dtype=torch.long, device=device)
            mask[bi, : len(seq)] = 1
        out = lm8(input_ids=inp, attention_mask=mask, output_hidden_states=True)
        h8 = out.hidden_states[8]
        for bi, (lb, q) in enumerate(zip(batch_l, q_ids)):
            emb = h8[bi, plen : plen + len(q)].float().mean(dim=0)
            assert torch.isfinite(emb).all(), f"Non-finite label emb for {lb}"
            label_embs[lb] = emb.to(torch.float16).cpu().numpy()

    print(f"[M544-TXT] Encoded {len(label_embs)} unique object labels ({time.perf_counter()-t0:.1f}s)", flush=True)

    # 2. Encode all dataset prompts -> token sequence [N, MAX_PROMPT_TOKENS, 4096] fp16 + lengths
    # Also save compact prompt_mean [N, 4096] + per-token [N, MAX_PROMPT_TOKENS, 512] via exact
    # deterministic orthogonal projection? Wait: 6,900 * 40 * 4096 * 2B = 2.26 GB (fits easily!),
    # OR let's check exact row count: ~6,900 rows -> 2.2 GB! Let's store FULL 4096-d mean [N, 4096]
    # PLUS full 4096-d token sequence [N, 40, 4096] so ZERO information is lost!
    uniq_prompts = sorted(set(r["prompt"] for r in dataset_rows))
    prompt_to_uid = {p: i for i, p in enumerate(uniq_prompts)}
    for r in dataset_rows:
        r["prompt_uid"] = prompt_to_uid[r["prompt"]]

    n_p = len(uniq_prompts)
    p_tok_mm = np.lib.format.open_memmap(
        str(CACHE_DIR / "prompt_l8_tokens.npy"),
        mode="w+",
        dtype=np.float16,
        shape=(n_p, MAX_PROMPT_TOKENS, d_lm),
    )
    p_len = np.zeros((n_p,), dtype=np.int16)

    for s in range(0, n_p, bs):
        batch_p = uniq_prompts[s : s + bs]
        id_lists = [tok.encode(p, add_special_tokens=False)[:MAX_PROMPT_TOKENS] for p in batch_p]
        mlen = max(len(x) for x in id_lists)
        inp = torch.full((len(batch_p), mlen), pad_id, dtype=torch.long, device=device)
        mask = torch.zeros((len(batch_p), mlen), dtype=torch.long, device=device)
        for bi, seq in enumerate(id_lists):
            inp[bi, : len(seq)] = torch.tensor(seq, dtype=torch.long, device=device)
            mask[bi, : len(seq)] = 1
        out = lm8(input_ids=inp, attention_mask=mask, output_hidden_states=True)
        h8 = out.hidden_states[8]
        for bi, seq in enumerate(id_lists):
            L = len(seq)
            h_cur = h8[bi, :L].to(torch.float16).cpu().numpy()
            assert np.isfinite(h_cur).all()
            p_tok_mm[s + bi, :L] = h_cur
            if L < MAX_PROMPT_TOKENS:
                p_tok_mm[s + bi, L:] = 0.0
            p_len[s + bi] = L

        if (s + bs) % 1024 < bs or (s + bs) >= n_p:
            print(f"[M544-TXT] Prompts {min(s+bs, n_p)}/{n_p} ({time.perf_counter()-t0:.1f}s)", flush=True)

    p_tok_mm.flush()
    np.save(CACHE_DIR / "prompt_l8_lens.npy", p_len)
    torch.save({k: torch.from_numpy(v) for k, v in label_embs.items()}, CACHE_DIR / "label_l8_embs.pt")

    del lm8
    torch.cuda.empty_cache()
    return {
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "n_unique_prompts": n_p,
        "n_unique_labels": len(label_embs),
        "d_lm": d_lm,
    }


def pack_scene_slots_cache(
    captures: List[str],
    scene_slots: Dict[str, Dict[str, Any]],
) -> None:
    """Pack per-capture SE(3) object slots + camera trajectory slots into compact torch bundle."""
    label_embs = torch.load(CACHE_DIR / "label_l8_embs.pt", map_location="cpu", weights_only=False)
    packed: Dict[str, Any] = {
        "captures": captures,
        "cap_to_idx": {c: i for i, c in enumerate(captures)},
        "max_obj_slots": MAX_OBJ_SLOTS,
        "scenes": {},
    }
    for ci, cid in enumerate(captures):
        sc = scene_slots[cid]
        objs = sc["objects"]
        k_n = len(objs)
        mu_w = np.zeros((MAX_OBJ_SLOTS, 3), dtype=np.float32)
        cov_w = np.zeros((MAX_OBJ_SLOTS, 3, 3), dtype=np.float32)
        cov_inv = np.zeros((MAX_OBJ_SLOTS, 4), dtype=np.float32)
        ext_3d = np.zeros((MAX_OBJ_SLOTS, 3), dtype=np.float32)
        temporal = np.zeros((MAX_OBJ_SLOTS, 5), dtype=np.float32)
        vis_f = np.zeros((MAX_OBJ_SLOTS, 1152), dtype=np.float16)
        txt_f = np.zeros((MAX_OBJ_SLOTS, 4096), dtype=np.float16)
        valid = np.zeros((MAX_OBJ_SLOTS,), dtype=np.bool_)
        labels: List[str] = []
        first_frames: List[int] = []

        for j, obj in enumerate(objs[:MAX_OBJ_SLOTS]):
            mu_w[j] = obj["mu_world"]
            cov_w[j] = obj["cov_world"]
            cov_inv[j] = obj["cov_inv"]
            ext_3d[j] = obj["extent_3d"]
            temporal[j] = obj["temporal"]
            vis_f[j] = obj["vis_feat"]
            txt_f[j] = label_embs[obj["label"]].numpy()
            valid[j] = True
            labels.append(obj["label"])
            first_frames.append(int(obj["first_frame"]) + 1)

        packed["scenes"][cid] = {
            "cap_idx": ci,
            "n_obj": k_n,
            "obj_valid": torch.from_numpy(valid),
            "obj_mu_world": torch.from_numpy(mu_w),
            "obj_cov_world": torch.from_numpy(cov_w),
            "obj_cov_inv": torch.from_numpy(cov_inv),
            "obj_extent_3d": torch.from_numpy(ext_3d),
            "obj_temporal": torch.from_numpy(temporal),
            "obj_vis_feat": torch.from_numpy(vis_f),
            "obj_txt_feat": torch.from_numpy(txt_f),
            "obj_labels": labels,
            "obj_first_frames_1idx": first_frames,
            "cam_slots": torch.from_numpy(sc["cam_slots"]),
            "R_c2w_pred": torch.from_numpy(sc["R_c2w_pred"]),
            "t_c2w_pred": torch.from_numpy(sc["t_c2w_pred"]),
        }

    torch.save(packed, CACHE_DIR / "scene_se3_slots.pt")
    print(f"[PACK] Saved {CACHE_DIR / 'scene_se3_slots.pt'} ({len(captures)} captures)", flush=True)


def main() -> None:
    t_all = time.perf_counter()
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    device = torch.device("cuda:0")

    split_manifest, dataset_rows, twin_pairs, cap_by_can = build_split_and_rows()
    captures = split_manifest["captures"]

    scene_slots, s1b_summary = extract_stage1b_geom_and_slots(captures, cap_by_can, device)
    vis_summary = extract_m544_vision_features(captures, cap_by_can, scene_slots, device)
    txt_summary = extract_m544_text_l8(dataset_rows, scene_slots, device)
    pack_scene_slots_cache(captures, scene_slots)

    split_manifest["stage1b_geom_v3_summary"] = s1b_summary
    split_manifest["m544_vision_summary"] = vis_summary
    split_manifest["m544_text_l8_summary"] = txt_summary
    split_manifest["total_build_sec"] = round(time.perf_counter() - t_all, 2)

    (CACHE_DIR / "split_manifest.json").write_text(json.dumps(split_manifest, indent=2))
    (CACHE_DIR / "dataset_rows.json").write_text(json.dumps(dataset_rows))
    (CACHE_DIR / "twin_pairs.json").write_text(json.dumps(twin_pairs))

    print(f"[DONE] Built complete zero-leak counterfactual cache in {time.perf_counter()-t_all:.1f}s -> {CACHE_DIR}", flush=True)


if __name__ == "__main__":
    main()
