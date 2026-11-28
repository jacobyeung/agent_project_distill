#!/usr/bin/env python3
"""Build zero-leak K1 probe dataset + cache frozen Arm C Step-1k features for BS3 A/B probe.

Zero NFS IO, zero leaks (verified via `work_c2_mask_targets/split_guard.py`):
  - Splits clean K1 train (192 rooms) deterministically into:
      `train_fit`    (172 rooms) — gradient updates only
      `thresh_calib` (20 rooms)  — empty-frame threshold calibration only
  - Keeps ALL 22 `train_dev` rooms strictly untouched for final single-shot evaluation
    (NEVER touches K1-heldout or DEV-MASK 117).

Builds 3 unified real-K1 task streams over the exact same captures:
  1. Grounding stream (`stage1b_mask_targets`): <1% micro-positives, ordinary clutter,
     and GT-verified empty-frame hard negatives + eroded 28x28 masklets & 3D centroids.
  2. Relational identical-category stream: real K1 frames with >=2 distinct instances of
     the SAME category + distinct anchor(s) -> closest/farthest/left/right/between queries
     with exact target vs identical-category distractor 3D positions & 2D boxes.
  3. Physical multi-view viewpoint-change stream: pairs of disjoint real 2-view subsets
     (A vs B) from the same room with camera baseline >= 0.35m or rot >= 15 deg and >=2
     shared 3D instances, plus exact measured relative SE(3) transform T_{A->B}.

Caches real frozen `Arm C` Step-1k (`ckpt_step_001000.pt`) patch tokens (`20x20 x 3072` fp16)
and DualDPT `z_rel`/`z_rel_conf` for every used frame under `work_bs3_slots_probe/arm_c_cache/`.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
import torch
from PIL import Image

ORCH_HOME = Path("/scratch/jjyeung/orch_home_distill")
WORK_C2 = ORCH_HOME / "work_c2_mask_targets"
OUT_DIR = ORCH_HOME / "work_bs3_slots_probe" / "probe_data"
CACHE_DIR = OUT_DIR / "arm_c_cache"
S1B_DIR = ORCH_HOME / "stage1b_mask_targets"
ARM_C_DELTA = ORCH_HOME / "spatial_v2" / "runs" / "kt6_s1a_arm_c_v1" / "ckpt_step_001000.pt"

for _p in (ORCH_HOME, WORK_C2):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from split_guard import load_verified_k1_train_and_dev_split
from spatial_v2.arm_c_loader import ArmCPretrainedTrunk
from spatial_v2.data_k1_local import IMAGENET_MEAN, IMAGENET_STD, _load_rgb_tensor
from spatial_v2.geo_heads import compute_gravity_leveled_poses

EXCLUDED_LABELS: Set[str] = {
    "wall", "walls", "floor", "ceiling", "object", "objects", "remove", "split",
    "invalid", "none", "unknown", "unlabeled", "otherfurniture", "otherprop",
    "otherstructure", "structure", "miscellaneous", "misc", "background", "clutter",
    "doorframe", "door frame", "window frame", "doorway", "windowsill", "window sill",
    "pipe", "pipes", "electrical duct", "cord duct", "ceiling beam", "beam", "column",
    "pillar", "molding", "baseboard", "trim", "railing", "stairs",
}


def _inst_3d_stats(
    inst_hw: np.ndarray,
    depth_hw: np.ndarray,
    K: np.ndarray,
    c2w: np.ndarray,
    iid: int,
) -> Optional[Dict[str, Any]]:
    """Compute exact 2D box, area frac, camera-frame 3D centroid, and world-frame 3D centroid."""
    h, w = inst_hw.shape
    mask = inst_hw == iid
    n_px = int(mask.sum())
    if n_px < 12:
        return None
    ys, xs = np.where(mask)
    x1, x2 = float(xs.min()) / float(w), float(xs.max() + 1) / float(w)
    y1, y2 = float(ys.min()) / float(h), float(ys.max() + 1) / float(h)
    cx = 0.5 * (x1 + x2)
    cy = 0.5 * (y1 + y2)
    bw = max(0.015, x2 - x1)
    bh = max(0.015, y2 - y1)

    d = depth_hw[mask]
    valid = np.isfinite(d) & (d > 0.1) & (d < 15.0)
    if int(valid.sum()) < 8:
        return None
    xv = xs[valid].astype(np.float64) + 0.5
    yv = ys[valid].astype(np.float64) + 0.5
    zv = d[valid].astype(np.float64)

    fx, fy = float(K[0, 0]), float(K[1, 1])
    px, py = float(K[0, 2]), float(K[1, 2])
    if abs(fx) < 1e-3 or abs(fy) < 1e-3:
        return None

    X_c = (xv - px) * zv / fx
    Y_c = (yv - py) * zv / fy
    Z_c = zv
    pts_cam = np.stack([X_c, Y_c, Z_c], axis=-1)  # [M, 3]
    # Robust median centroid in camera frame
    c_cam = np.median(pts_cam, axis=0)
    # Transform to world frame via c2w
    R_c2w = c2w[:3, :3].astype(np.float64)
    t_c2w = c2w[:3, 3].astype(np.float64)
    c_world = R_c2w @ c_cam + t_c2w
    if not np.isfinite(c_world).all():
        return None

    return {
        "iid": int(iid),
        "n_px": n_px,
        "area_frac": float(n_px) / float(h * w),
        "box_cxcywh": [round(cx, 5), round(cy, 5), round(bw, 5), round(bh, 5)],
        "pos_cam": [round(float(v), 5) for v in c_cam],
        "pos_world": [round(float(v), 5) for v in c_world],
    }


def _canonical_frame_for_view(c2w_sel: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Return canonical +Z-up View-0 world->cam (R_canon [N,3,3], t_canon [N,3]) and T_world_to_canon [4,4].

    Matches `spatial_v2/data_k1_local.py::LocalK1CaptureDataset` exactly!
    """
    R_c2w = c2w_sel[:, :3, :3].astype(np.float64)
    t_c2w = c2w_sel[:, :3, 3].astype(np.float64)
    R_w2c = np.swapaxes(R_c2w, -1, -2)
    t_w2c = -np.einsum("nij,nj->ni", R_w2c, t_c2w)

    z_world = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    grav_cam = np.einsum("nij,j->ni", R_w2c, z_world)
    grav_cam = grav_cam / np.linalg.norm(grav_cam, axis=-1, keepdims=True).clip(min=1e-7)

    rot_t = torch.from_numpy(R_w2c.astype(np.float32)).unsqueeze(0)
    trans_t = torch.from_numpy(t_w2c.astype(np.float32)).unsqueeze(0)
    grav_t = torch.from_numpy(grav_cam.astype(np.float32)).unsqueeze(0)
    rot_canon, trans_canon = compute_gravity_leveled_poses(rot_t, trans_t, grav_t[:, 0])
    rc = rot_canon.squeeze(0).numpy().astype(np.float64)
    tc = trans_canon.squeeze(0).numpy().astype(np.float64)

    # Compute exact rigid transform T_w_to_canon mapping original world points P_w -> P_canon:
    # For view 0: R_canon[0] @ P_canon + t_canon[0] == R_w2c[0] @ P_w + t_w2c[0]
    # => P_canon = R_canon[0]^T @ (R_w2c[0] @ P_w + t_w2c[0] - t_canon[0])
    R_wc = rc[0].T @ R_w2c[0]
    t_wc = rc[0].T @ (t_w2c[0] - tc[0])
    T_wc = np.eye(4, dtype=np.float64)
    T_wc[:3, :3] = R_wc
    T_wc[:3, 3] = t_wc
    return rc.astype(np.float32), tc.astype(np.float32), T_wc.astype(np.float32)


def _rotation_angle_deg(R_a: np.ndarray, R_b: np.ndarray) -> float:
    R_rel = R_a.T @ R_b
    tr = float(np.trace(R_rel))
    cos_th = max(-1.0, min(1.0, 0.5 * (tr - 1.0)))
    return math.degrees(math.acos(cos_th))


def main() -> None:
    t0 = time.time()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Fail-closed zero-leak split
    sp = load_verified_k1_train_and_dev_split(dev_room_frac=0.10, seed=20261128)
    cap_to_rec = sp["cap_to_rec"]
    cap_to_room = sp["cap_to_phys_room"]
    cap_to_s1b_split = sp["cap_to_split"]

    # Deterministically carve 20 room-disjoint calibration rooms out of the 192 train rooms
    rng = random.Random(20261128)
    train_rooms_sorted = sorted(sp["train_rooms"])
    rng.shuffle(train_rooms_sorted)
    calib_rooms = set(train_rooms_sorted[:20])
    fit_rooms = set(train_rooms_sorted[20:])
    eval_rooms = set(sp["train_dev_rooms"])
    assert len(fit_rooms & calib_rooms) == 0
    assert len(fit_rooms & eval_rooms) == 0
    assert len(calib_rooms & eval_rooms) == 0

    def _assign_probe_split(cap_id: str) -> str:
        r = cap_to_room[cap_id]
        if r in eval_rooms:
            return "eval_dev"
        if r in calib_rooms:
            return "thresh_calib"
        return "train_fit"

    print(
        f"[SPLIT] ZERO-LEAK verified (guard={sp['guard'].guard_sha256[:12]}): "
        f"train_fit={len(fit_rooms)} rooms, thresh_calib={len(calib_rooms)} rooms, "
        f"eval_dev={len(eval_rooms)} rooms",
        flush=True,
    )

    # 2. Load stage1b_mask_targets grounding rows (micro_<1pct, ordinary, empty)
    grounding_rows: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    needed_frames_by_cap: Dict[str, Set[int]] = defaultdict(set)

    for mf_name in ("manifest_train.jsonl", "manifest_train_dev.jsonl"):
        with (S1B_DIR / mf_name).open() as f:
            for line in f:
                row = json.loads(line)
                cid = row["capture_id"]
                if cid not in cap_to_rec:
                    continue
                psplit = _assign_probe_split(cid)
                fidx = int(row["frame_idx"])
                needed_frames_by_cap[cid].add(fidx)
                grounding_rows[psplit].append(
                    {
                        "task": "grounding",
                        "split": psplit,
                        "capture_id": cid,
                        "room_id": cap_to_room[cid],
                        "frame_idx": fidx,
                        "query_text": str(row["query_text"]).strip().lower(),
                        "is_present": int(row["is_present"]),
                        "area_bucket": str(row["area_bucket"]),
                        "box_cxcywh": row["box_cxcywh"],
                        "mask_28x28_npz": row["mask_28x28_npz"],
                        "mask_npz_index": int(row["mask_npz_index"]),
                        "mask_area_frac": float(row.get("mask_area_frac", 0.0)),
                    }
                )

    # 3. Scan K1 GT npz across all 233 captures to extract:
    #    (a) Exact 3D centroids for grounding rows where box overlaps an instance
    #    (b) Identical-category multi-instance relational queries (closest/farthest/left/right/between)
    #    (c) Physical multi-view viewpoint-change pairs (disjoint 2-view subsets A vs B with shared 3D instances)
    relational_rows: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    multiview_rows: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for cid in sorted(cap_to_rec.keys()):
        rec = cap_to_rec[cid]
        psplit = _assign_probe_split(cid)
        with np.load(rec.gt_path, allow_pickle=False) as z:
            inst = z["inst"]      # (32, H, W)
            depth = z["depth"]    # (32, H, W)
            c2w = z["c2w"]        # (32, 4, 4)
            K_all = z["K_frames"] if "K_frames" in z.files else np.broadcast_to(z["K"], (32, 3, 3)).copy()
            ids = z["ids"]
            labels = z["labels"]
            valid = z["valid"].astype(bool)

        finite_pose = np.isfinite(c2w).all(axis=(1, 2)) & np.isfinite(K_all).all(axis=(1, 2))
        valid_frames = [f for f in range(32) if bool(valid[f] and finite_pose[f]) and Path(rec.anchor_frame_paths[f]).is_file()]
        id2lbl = {
            int(i): str(l).strip().lower()
            for i, l in zip(ids, labels)
            if str(l).strip().lower() and str(l).strip().lower() not in EXCLUDED_LABELS
        }

        # Per-frame instance 3D stats
        frame_stats: Dict[int, List[Dict[str, Any]]] = {}
        for f in valid_frames:
            u_ids, cnts = np.unique(inst[f], return_counts=True)
            objs = []
            for iid_v, cnt_v in zip(u_ids, cnts):
                iid_i = int(iid_v)
                if iid_i not in id2lbl or int(cnt_v) < 16:
                    continue
                st = _inst_3d_stats(inst[f], depth[f], K_all[f], c2w[f], iid_i)
                if st is not None:
                    st["label"] = id2lbl[iid_i]
                    objs.append(st)
            if objs:
                frame_stats[f] = objs

        # 3a. Relational identical-category queries (cap per capture so rooms stay balanced)
        cap_rel: List[Dict[str, Any]] = []
        for f, objs in frame_stats.items():
            by_cat: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for o in objs:
                by_cat[o["label"]].append(o)

            dup_cats = [c for c, lst in by_cat.items() if len(lst) >= 2]
            if not dup_cats or len(by_cat) < 2:
                continue

            # Unique anchor categories on this frame
            anchors = [lst[0] for c, lst in by_cat.items() if len(lst) == 1]
            if not anchors:
                continue

            for cat in dup_cats:
                cands = sorted(by_cat[cat], key=lambda x: -x["n_px"])[:3]
                # Check pairs of identical-category instances (c0, c1)
                for ia in range(len(cands)):
                    for ib in range(ia + 1, len(cands)):
                        o0, o1 = cands[ia], cands[ib]
                        p0 = np.array(o0["pos_cam"], dtype=np.float64)
                        p1 = np.array(o1["pos_cam"], dtype=np.float64)
                        sep_3d = float(np.linalg.norm(p0 - p1))
                        if sep_3d < 0.30:
                            continue

                        # Closest / Farthest to anchor (strictly unambiguous margin >= 0.30m!)
                        for anc in anchors[:3]:
                            pa = np.array(anc["pos_cam"], dtype=np.float64)
                            d0 = float(np.linalg.norm(p0 - pa))
                            d1 = float(np.linalg.norm(p1 - pa))
                            if abs(d0 - d1) >= 0.30:
                                closer, farther = (o0, o1) if d0 < d1 else (o1, o0)
                                for rel_type, tgt, dist_o in (
                                    ("closest", closer, farther),
                                    ("farthest", farther, closer),
                                ):
                                    q_str = (
                                        f"the {cat} closest to the {anc['label']}"
                                        if rel_type == "closest"
                                        else f"the {cat} farthest from the {anc['label']}"
                                    )
                                    cap_rel.append(
                                        {
                                            "task": "relational",
                                            "split": psplit,
                                            "capture_id": cid,
                                            "room_id": cap_to_room[cid],
                                            "frame_idx": f,
                                            "rel_type": rel_type,
                                            "query_text": q_str,
                                            "category": cat,
                                            "anchor_label": anc["label"],
                                            "target_iid": tgt["iid"],
                                            "distractor_iid": dist_o["iid"],
                                            "anchor_iid": anc["iid"],
                                            "target_box": tgt["box_cxcywh"],
                                            "distractor_box": dist_o["box_cxcywh"],
                                            "anchor_box": anc["box_cxcywh"],
                                            "target_pos_cam": tgt["pos_cam"],
                                            "distractor_pos_cam": dist_o["pos_cam"],
                                            "anchor_pos_cam": anc["pos_cam"],
                                        }
                                    )

                            # Left of / Right of anchor in camera X (unambiguous opposite sides or >= 0.30m)
                            dx0 = float(p0[0] - pa[0])
                            dx1 = float(p1[0] - pa[0])
                            if (dx0 < -0.15 and dx1 > 0.15) or (dx1 < -0.15 and dx0 > 0.15):
                                left_o, right_o = (o0, o1) if dx0 < dx1 else (o1, o0)
                                for rel_type, tgt, dist_o in (
                                    ("left_of", left_o, right_o),
                                    ("right_of", right_o, left_o),
                                ):
                                    q_str = (
                                        f"the {cat} to the left of the {anc['label']}"
                                        if rel_type == "left_of"
                                        else f"the {cat} to the right of the {anc['label']}"
                                    )
                                    cap_rel.append(
                                        {
                                            "task": "relational",
                                            "split": psplit,
                                            "capture_id": cid,
                                            "room_id": cap_to_room[cid],
                                            "frame_idx": f,
                                            "rel_type": rel_type,
                                            "query_text": q_str,
                                            "category": cat,
                                            "anchor_label": anc["label"],
                                            "target_iid": tgt["iid"],
                                            "distractor_iid": dist_o["iid"],
                                            "anchor_iid": anc["iid"],
                                            "target_box": tgt["box_cxcywh"],
                                            "distractor_box": dist_o["box_cxcywh"],
                                            "anchor_box": anc["box_cxcywh"],
                                            "target_pos_cam": tgt["pos_cam"],
                                            "distractor_pos_cam": dist_o["pos_cam"],
                                            "anchor_pos_cam": anc["pos_cam"],
                                        }
                                    )

                        # Between two distinct anchors A1, A2
                        if len(anchors) >= 2:
                            a1, a2 = anchors[0], anchors[1]
                            p_a1 = np.array(a1["pos_cam"], dtype=np.float64)
                            p_a2 = np.array(a2["pos_cam"], dtype=np.float64)
                            seg = p_a2 - p_a1
                            seg_len = float(np.linalg.norm(seg))
                            if seg_len >= 0.50:
                                u_seg = seg / seg_len
                                def _mid_score(pt: np.ndarray) -> Tuple[float, float]:
                                    proj = float(np.dot(pt - p_a1, u_seg)) / seg_len
                                    perp = float(np.linalg.norm((pt - p_a1) - np.clip(proj, 0.0, 1.0) * seg))
                                    return proj, perp
                                pr0, pe0 = _mid_score(p0)
                                pr1, pe1 = _mid_score(p1)
                                in0 = (0.15 <= pr0 <= 0.85) and (pe0 < 0.45)
                                in1 = (0.15 <= pr1 <= 0.85) and (pe1 < 0.45)
                                if in0 and (not in1) and (pe1 - pe0 >= 0.25):
                                    tgt, dist_o = o0, o1
                                elif in1 and (not in0) and (pe0 - pe1 >= 0.25):
                                    tgt, dist_o = o1, o0
                                else:
                                    tgt = None
                                if tgt is not None:
                                    cap_rel.append(
                                        {
                                            "task": "relational",
                                            "split": psplit,
                                            "capture_id": cid,
                                            "room_id": cap_to_room[cid],
                                            "frame_idx": f,
                                            "rel_type": "between",
                                            "query_text": f"the {cat} between the {a1['label']} and the {a2['label']}",
                                            "category": cat,
                                            "anchor_label": f"{a1['label']}|{a2['label']}",
                                            "target_iid": tgt["iid"],
                                            "distractor_iid": dist_o["iid"],
                                            "anchor_iid": a1["iid"],
                                            "target_box": tgt["box_cxcywh"],
                                            "distractor_box": dist_o["box_cxcywh"],
                                            "anchor_box": a1["box_cxcywh"],
                                            "target_pos_cam": tgt["pos_cam"],
                                            "distractor_pos_cam": dist_o["pos_cam"],
                                            "anchor_pos_cam": a1["pos_cam"],
                                        }
                                    )

        # Subsample relational rows per capture (prefer frames already needed by grounding to keep cache compact!)
        rng_cap = random.Random(hash((cid, 20261128)))
        cap_rel_pref = [r for r in cap_rel if r["frame_idx"] in needed_frames_by_cap[cid]]
        cap_rel_other = [r for r in cap_rel if r["frame_idx"] not in needed_frames_by_cap[cid]]
        rng_cap.shuffle(cap_rel_pref)
        rng_cap.shuffle(cap_rel_other)
        chosen_rel = (cap_rel_pref + cap_rel_other)[:24]
        for r in chosen_rel:
            needed_frames_by_cap[cid].add(r["frame_idx"])
            relational_rows[psplit].append(r)

        # 3b. Physical multi-view viewpoint-change pairs: 2-view subset A vs 2-view subset B
        # Prefer frames already needed so we reuse cached Arm C features seamlessly!
        cand_frames = sorted(f for f in frame_stats.keys() if len(frame_stats[f]) >= 2)
        cap_mv: List[Dict[str, Any]] = []
        if len(cand_frames) >= 4:
            for idx_a in range(0, len(cand_frames) - 3, 2):
                fa0, fa1 = cand_frames[idx_a], cand_frames[idx_a + 1]
                for idx_b in range(idx_a + 2, min(idx_a + 6, len(cand_frames) - 1), 2):
                    fb0, fb1 = cand_frames[idx_b], cand_frames[idx_b + 1]
                    # Check real physical viewpoint change between anchor view fa0 and fb0
                    baseline = float(np.linalg.norm(c2w[fa0, :3, 3] - c2w[fb0, :3, 3]))
                    rot_deg = _rotation_angle_deg(c2w[fa0, :3, :3], c2w[fb0, :3, :3])
                    if baseline < 0.35 and rot_deg < 15.0:
                        continue
                    # Shared visible 3D instances across anchor frames fa0 and fb0
                    map_a = {o["iid"]: o for o in frame_stats[fa0]}
                    map_b = {o["iid"]: o for o in frame_stats[fb0]}
                    shared_ids = sorted(set(map_a.keys()) & set(map_b.keys()))
                    if len(shared_ids) < 2:
                        continue

                    _, _, T_w_to_A = _canonical_frame_for_view(c2w[[fa0, fa1]])
                    _, _, T_w_to_B = _canonical_frame_for_view(c2w[[fb0, fb1]])
                    # Exact transform from A's canonical frame -> B's canonical frame: T_A_to_B = T_w_to_B @ inv(T_w_to_A)
                    T_A_to_B = T_w_to_B @ np.linalg.inv(T_w_to_A.astype(np.float64))

                    shared_objs = []
                    for sid in shared_ids[:6]:
                        pw = np.array(map_a[sid]["pos_world"], dtype=np.float64)
                        pw_b = np.array(map_b[sid]["pos_world"], dtype=np.float64)
                        # Require consistent 3D depth across both views (< 0.4m GT measurement discrepancy)
                        if float(np.linalg.norm(pw - pw_b)) > 0.40:
                            continue
                        p_in_A = (T_w_to_A[:3, :3] @ pw + T_w_to_A[:3, 3]).tolist()
                        p_in_B = (T_w_to_B[:3, :3] @ pw_b + T_w_to_B[:3, 3]).tolist()
                        shared_objs.append(
                            {
                                "iid": int(sid),
                                "label": map_a[sid]["label"],
                                "box_a": map_a[sid]["box_cxcywh"],
                                "box_b": map_b[sid]["box_cxcywh"],
                                "pos_a": [round(float(x), 5) for x in p_in_A],
                                "pos_b": [round(float(x), 5) for x in p_in_B],
                            }
                        )
                    if len(shared_objs) < 2:
                        continue
                    cap_mv.append(
                        {
                            "task": "multiview",
                            "split": psplit,
                            "capture_id": cid,
                            "room_id": cap_to_room[cid],
                            "views_a": [int(fa0), int(fa1)],
                            "views_b": [int(fb0), int(fb1)],
                            "baseline_m": round(baseline, 3),
                            "rot_deg": round(rot_deg, 2),
                            "T_a_to_b": [[round(float(v), 6) for v in row] for row in T_A_to_B],
                            "shared_objs": shared_objs,
                        }
                    )
        rng_cap.shuffle(cap_mv)
        chosen_mv = cap_mv[:10]
        for r in chosen_mv:
            for f in r["views_a"] + r["views_b"]:
                needed_frames_by_cap[cid].add(f)
            multiview_rows[psplit].append(r)

    total_unique_frames = sum(len(v) for v in needed_frames_by_cap.values())
    print(
        f"[PLAN] Grounding: fit={len(grounding_rows['train_fit'])}, calib={len(grounding_rows['thresh_calib'])}, eval={len(grounding_rows['eval_dev'])}\n"
        f"[PLAN] Relational: fit={len(relational_rows['train_fit'])}, calib={len(relational_rows['thresh_calib'])}, eval={len(relational_rows['eval_dev'])}\n"
        f"[PLAN] MultiView:  fit={len(multiview_rows['train_fit'])}, calib={len(multiview_rows['thresh_calib'])}, eval={len(multiview_rows['eval_dev'])}\n"
        f"[PLAN] Total unique frames to encode with frozen Arm C Step-1k: {total_unique_frames}",
        flush=True,
    )

    # Save manifests immediately
    meta = {
        "split_guard_sha256": sp["guard"].guard_sha256,
        "train_fit_rooms": sorted(fit_rooms),
        "thresh_calib_rooms": sorted(calib_rooms),
        "eval_dev_rooms": sorted(eval_rooms),
        "counts": {
            "grounding": {k: len(v) for k, v in grounding_rows.items()},
            "relational": {k: len(v) for k, v in relational_rows.items()},
            "multiview": {k: len(v) for k, v in multiview_rows.items()},
        },
        "total_unique_frames": total_unique_frames,
    }
    (OUT_DIR / "meta.json").write_text(json.dumps(meta, indent=2))
    for name, bucket in (
        ("grounding", grounding_rows),
        ("relational", relational_rows),
        ("multiview", multiview_rows),
    ):
        for sp_name in ("train_fit", "thresh_calib", "eval_dev"):
            p = OUT_DIR / f"{name}_{sp_name}.jsonl"
            with p.open("w") as wf:
                for row in bucket[sp_name]:
                    wf.write(json.dumps(row) + "\n")

    # 4. Extract & cache frozen Arm C Step-1k features on GPU 7 (bf16, chunked 8 views per pass)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"[ARM_C] Loading frozen Arm C Step-1k from {ARM_C_DELTA} onto {device}...", flush=True)
    trunk = ArmCPretrainedTrunk(
        delta_ckpt=ARM_C_DELTA,
        trunk_mode="frozen",
        include_metric_teacher=False,
        compute_file_hashes=False,
    ).to(device=device).eval()

    grid_h, grid_w = 20, 20
    img_h, img_w = grid_h * 14, grid_w * 14  # 280x280 native DA3 grid

    done_frames = 0
    t_enc = time.time()
    for cap_idx, cid in enumerate(sorted(needed_frames_by_cap.keys())):
        frames_sorted = sorted(needed_frames_by_cap[cid])
        if not frames_sorted:
            continue
        stub = cid.replace("/", "__")
        cache_path = CACHE_DIR / f"{stub}.pt"
        if cache_path.is_file():
            done_frames += len(frames_sorted)
            continue

        rec = cap_to_rec[cid]
        paths = [rec.anchor_frame_paths[f] for f in frames_sorted]
        rgb_all = _load_rgb_tensor(paths, img_h, img_w, IMAGENET_MEAN, IMAGENET_STD)  # [M, 3, 280, 280]

        patch_chunks = []
        zrel_chunks = []
        zconf_chunks = []
        with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
            for st in range(0, len(frames_sorted), 8):
                ed = min(len(frames_sorted), st + 8)
                x = rgb_all[st:ed].unsqueeze(0).to(device=device)  # [1, V, 3, 280, 280]
                out = trunk(x, streaming_causal=False)
                patch_chunks.append(out.patch_tokens.squeeze(0).to(torch.float16).cpu())
                zrel_chunks.append(out.z_rel.squeeze(0).to(torch.float16).cpu())
                zconf_chunks.append(out.z_rel_conf.squeeze(0).to(torch.float16).cpu())

        torch.save(
            {
                "capture_id": cid,
                "frame_indices": frames_sorted,
                "patch_tokens": torch.cat(patch_chunks, dim=0),   # [M, 400, 3072] fp16
                "z_rel": torch.cat(zrel_chunks, dim=0),           # [M, 20, 20] fp16
                "z_rel_conf": torch.cat(zconf_chunks, dim=0),     # [M, 20, 20] fp16
            },
            cache_path,
        )
        done_frames += len(frames_sorted)
        if (cap_idx + 1) % 25 == 0 or (cap_idx + 1) == len(needed_frames_by_cap):
            dt = time.time() - t_enc
            vram = torch.cuda.max_memory_allocated() / (1024 ** 3) if torch.cuda.is_available() else 0.0
            print(
                f"[ARM_C] caps={cap_idx + 1}/{len(needed_frames_by_cap)} "
                f"frames={done_frames}/{total_unique_frames} elapsed={dt:.1f}s peak_vram={vram:.2f}GiB",
                flush=True,
            )

    print(f"[DONE] Probe data & Arm C Step-1k cache complete in {time.time() - t0:.1f}s -> {OUT_DIR}", flush=True)


if __name__ == "__main__":
    main()
