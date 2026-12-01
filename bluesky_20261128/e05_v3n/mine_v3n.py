#!/usr/bin/env python3
"""E05 v3n candidate miner (CPU, ground truth only; no API calls).

Produces, per new family, a candidate pool in sha256(row_id) order with every quantity computed from the
K1 training captures' ground truth (factory geo_solver). Pools:
  count_natural        every (capture, clean category) pair with >=1 visible instance (no range filter)
  object_size_natural  every unique clean referent (no size filter)
  mc_*                 per capture, the 12 lowest-hash candidates that pass the a-priori GT margins
Excludes dev_twins scenes and every same-room sibling, and every capture the factory guard blocks.
"""
from __future__ import annotations

import argparse
import heapq
import itertools
import json
import math
import sys
import time
from collections import Counter
from multiprocessing import Pool
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from exclusions import DEFAULT_PINNED_TRAIN, RoomExclusionGuard  # noqa: E402  (unchanged factory copy)
from geo_solver import (  # noqa: E402
    SKIP_STRUCTURAL_LABELS,
    UNIT_NAMES,
    PARAPHRASE_TEMPLATES,
    Scene3DGraph,
    camera_horizontal_axes,
    convert_length,
    ego_polar_metrics,
    format_scalar,
    obb_surface_gap_m,
)
from v3n_common import (  # noqa: E402
    DIRECTION_FRAMES,
    PER_CAPTURE_CAP_COMBINATORIAL,
    TEMPLATES,
    TELEMETRY_TOKEN_RE,
    TRANSLATION_OPTIONS,
    TURN_OPTIONS,
    angular_margin,
    diagonal_label,
    hash_int,
    quadrant_label,
    sha256_hex,
    slug,
    translation_label,
    turn_label,
)

DEFAULT_TRAIN_LABELS = Path("/scratch/jjyeung/orch_n30/sb_kbox4/train_labels.json")
K1_MANIFEST = Path("/scratch/jjyeung/orch_n30/k1_ops3/work/manifest_v2/a40fbc19.json")
UNITS = ("m", "cm", "ft", "in")


def is_clean_label(lab: str) -> bool:  # identical rule to pilot0_runner._is_clean_label
    s = lab.strip().lower()
    return bool(s) and len(s) >= 2 and s not in SKIP_STRUCTURAL_LABELS and "wall" not in s and "floor" not in s


def select_contact_frames(scene: Scene3DGraph, must: Sequence[int]) -> List[int]:
    """Same rule as pilot0_runner._select_contact_frames, with total = max(6, |must|) so no must-frame drops."""
    must_u = sorted({int(f) for f in must})
    total = max(6, len(must_u))
    valid_1idx = [i + 1 for i, ok in enumerate(scene.valid_frames) if ok and i < len(scene.anchor_dense_paths)]
    chosen: List[int] = []
    for f in must_u:
        if f in valid_1idx and f not in chosen:
            chosen.append(f)
    if len(chosen) < total and valid_1idx:
        step = max(1, len(valid_1idx) // total)
        for f in valid_1idx[::step]:
            if f not in chosen:
                chosen.append(f)
            if len(chosen) >= total:
                break
        for f in valid_1idx:
            if len(chosen) >= total:
                break
            if f not in chosen:
                chosen.append(f)
    chosen.sort()
    out = chosen[:total]
    if not set(must_u).issubset(out):
        raise ValueError(f"must frames {must_u} not all valid/kept in contact frames {out}")
    if len(out) > 16:
        raise ValueError(f"contact frames exceed 16: {len(out)}")
    return out


def lowest_valid(gen_factory, check, k: int, first: int = 4000) -> List[Tuple[str, Any, Any]]:
    """Up to k (row_id, key, payload) with the lowest sha256(row_id) among generated keys passing check().

    `gen_factory()` yields (row_id, key). A first pass checks the `first` lowest hashes; only if that yields
    fewer than k valid candidates does a full sorted pass continue past them (same result, less memory).
    """
    out: List[Tuple[str, Any, Any]] = []
    head = heapq.nsmallest(first, ((sha256_hex(rid), rid, i) for i, (rid, _key) in enumerate(gen_factory())))
    keys_by_i = {}
    wanted = {i for _h, _r, i in head}
    for i, (rid, key) in enumerate(gen_factory()):
        if i in wanted:
            keys_by_i[i] = key
    for h, rid, i in head:
        payload = check(keys_by_i[i])
        if payload is not None:
            out.append((rid, keys_by_i[i], payload))
            if len(out) >= k:
                return out
    if len(head) < first:
        return out
    last_h = head[-1][0]
    rest = sorted((sha256_hex(rid), rid, key) for rid, key in gen_factory() if sha256_hex(rid) > last_h)
    for h, rid, key in rest:
        payload = check(key)
        if payload is not None:
            out.append((rid, key, payload))
            if len(out) >= k:
                break
    return out


def referent(scene: Scene3DGraph, o) -> Dict[str, Any]:
    return {
        "instance_id": int(o.instance_id),
        "label": o.label,
        "best_frame": int(o.best_frame),
        "best_frame_px": int(o.best_frame_px),
        "png_path": scene.anchor_dense_paths[o.best_frame - 1],
        "gt_box_1000": list(o.frame_boxes_1000[o.best_frame]),
        "multi_cat": len(scene.by_label.get(o.label, [])) > 1,
    }


def base_row(scene: Scene3DGraph, verdict: Dict[str, Any], family: str, rid: str) -> Dict[str, Any]:
    return {
        "row_id": rid,
        "row_hash": sha256_hex(rid),
        "task_family": family,
        "dataset": verdict["dataset"],
        "canonical_scene": verdict["canonical_scene"],
        "canonical_room": verdict["format_room"],
        "exclusion_sha256": verdict["exclusion_sha256"],
        "extent_calibration": scene.extent_convention,
    }


def gt_label_pixel_stats(gt_path: str) -> Tuple[Dict[int, str], Dict[int, Dict[int, int]], np.ndarray]:
    """Per GT id: label and {frame_1idx: px} over ALL anchor frames (valid or not), straight from the npz."""
    with np.load(gt_path, allow_pickle=False) as z:
        inst = np.asarray(z["inst"], dtype=np.int32)
        ids = [int(x) for x in np.asarray(z["ids"]).tolist()]
        labels = [str(x).strip() for x in z["labels"]]
        valid = np.asarray(z["valid"], dtype=bool)
    lab_by_id = {i: l for i, l in zip(ids, labels)}
    px: Dict[int, Dict[int, int]] = {}
    for f in range(inst.shape[0]):
        u, c = np.unique(inst[f], return_counts=True)
        for iid, n in zip(u.tolist(), c.tolist()):
            if iid >= 0:  # background is -1 in every K1 GT file; id 0 is a real instance (ARKit, ScanNet)
                px.setdefault(int(iid), {})[f + 1] = int(n)
    return lab_by_id, px, valid


def mine_scene(args: Tuple[Dict[str, Any], Dict[str, str], Dict[str, Any]]) -> Dict[str, Any]:
    cap, known_convs, verdict = args
    t_start = time.time()
    stats: Counter = Counter()
    out: Dict[str, List[Dict[str, Any]]] = {}
    try:
        scene = Scene3DGraph.from_capture(cap, known_conventions=known_convs)
    except Exception as exc:  # same behaviour as the factory miner: skip unloadable captures
        return {"canonical": cap["canonical"], "error": f"{type(exc).__name__}: {exc}", "cands": {}, "stats": {}}
    canon = scene.canonical_scene
    sl = slug(canon)
    lab_by_id, px_all, valid = gt_label_pixel_stats(cap["gt"]["path"])
    valid_frames_1idx = {i + 1 for i, ok in enumerate(scene.valid_frames) if ok}

    # Label uniqueness over every GT id with any pixels in any valid anchor frame
    any_px_count: Counter = Counter()
    for iid, fp in px_all.items():
        if any(f in valid_frames_1idx and n > 0 for f, n in fp.items()):
            any_px_count[lab_by_id.get(iid, "")] += 1

    singletons = [
        o for o in scene.instances
        if len(scene.by_label.get(o.label, [])) == 1 and any_px_count[o.label] == 1
        and is_clean_label(o.label) and o.best_frame_px >= 600
        and not TELEMETRY_TOKEN_RE.search(o.label)
    ]
    singletons.sort(key=lambda o: o.instance_id)
    by_iid = {o.instance_id: o for o in singletons}

    # ---------------- count_natural ----------------
    fam = "count_natural"
    out[fam] = []
    labels_present = sorted({lab_by_id[i] for i in px_all if i in lab_by_id})
    for cat in labels_present:
        if not is_clean_label(cat) or TELEMETRY_TOKEN_RE.search(cat):
            continue
        ids_cat = sorted(i for i, l in lab_by_id.items() if l == cat and i in px_all)
        vis_ids, ambiguous = [], False
        for i in ids_cat:
            fp_valid = {f: n for f, n in px_all[i].items() if f in valid_frames_1idx}
            mx = max(fp_valid.values()) if fp_valid else 0
            if mx >= 80:
                vis_ids.append(i)
            elif mx > 0 or any(n > 0 for n in px_all[i].values()):
                ambiguous = True
        if not vis_ids:
            continue
        stats["count_pairs_with_visible_instance"] += 1
        if ambiguous:
            stats["count_skip_ambiguous_tiny_instance"] += 1
            stats[f"count_skip_ambiguous_n{min(len(vis_ids), 10)}"] += 1
            continue
        # representative: instance with the largest single-frame pixel count (factory anchor_rep rule)
        def best(i):
            fp = {f: n for f, n in px_all[i].items() if f in valid_frames_1idx}
            f_best = max(fp, key=lambda f: (fp[f], -f))
            return f_best, fp[f_best]
        reps = sorted(((best(i)[1], -i, i) for i in vis_ids), reverse=True)
        rep_iid = reps[0][2]
        rep_f, rep_px = best(rep_iid)
        if rep_px < 500:
            stats["count_skip_rep_px_lt500"] += 1
            continue
        with np.load(cap["gt"]["path"], allow_pickle=False) as zz:
            m = np.asarray(zz["inst"][rep_f - 1]) == rep_iid
        H, W = m.shape
        ys, xs = np.nonzero(m)
        rep_box = [max(0, min(1000, int(round(float(ys.min()) / H * 1000.0)))),
                   max(0, min(1000, int(round(float(xs.min()) / W * 1000.0)))),
                   max(0, min(1000, int(round(float(ys.max() + 1) / H * 1000.0)))),
                   max(0, min(1000, int(round(float(xs.max() + 1) / W * 1000.0))))]
        rep_ref = {"instance_id": int(rep_iid), "label": cat, "best_frame": int(rep_f), "best_frame_px": int(rep_px),
                   "png_path": scene.anchor_dense_paths[rep_f - 1], "gt_box_1000": rep_box, "multi_cat": len(vis_ids) > 1}
        # greedy cover: every counted instance visible (>=80 px) in at least one contact frame
        vis_sets = {i: {f for f, n in px_all[i].items() if f in valid_frames_1idx and n >= 80} for i in vis_ids}
        uncovered = set(vis_ids)
        cover: List[int] = []
        while uncovered:
            cand = Counter()
            for i in uncovered:
                for f in vis_sets[i]:
                    cand[f] += 1
            f_pick = max(cand, key=lambda f: (cand[f], -f))
            cover.append(f_pick)
            uncovered = {i for i in uncovered if f_pick not in vis_sets[i]}
        must = sorted(set(cover) | {rep_f})
        if len(must) > 16:
            stats["count_skip_cover_gt16"] += 1
            continue
        try:
            cf = select_contact_frames(scene, must)
        except ValueError:
            stats["count_skip_contact"] += 1
            continue
        rid = f"e05_v3n_count_natural_{sl}_{sha256_hex(cat)[:10]}"
        n = len(vis_ids)
        t_idx = hash_int(rid + ":tpl") % len(PARAPHRASE_TEMPLATES["large_set_count"])
        prompt = PARAPHRASE_TEMPLATES["large_set_count"][t_idx].format(a=cat)
        row = base_row(scene, verdict, fam, rid)
        row.update({
            "unit": "count", "template_idx": t_idx, "template_source": "geo_solver.large_set_count",
            "contact_frames_1idx": cf, "prompt": prompt,
            "gt_solver": {"op": "count_3d_instances", "exact_val": n, "canonical_answer": str(n),
                          "answer_type": "integer",
                          "first_seen_frames": sorted(min(vis_sets[i]) for i in vis_ids)},
            "gt_detail": {"label": cat, "instance_ids": vis_ids, "cover_frames": sorted(cover)},
            "referents": [rep_ref],
        })
        out[fam].append(row)

    # ---------------- object_size_natural ----------------
    fam = "object_size_natural"
    out[fam] = []
    for o in singletons:
        rid = f"e05_v3n_object_size_natural_{sl}_i{o.instance_id}"
        u = UNITS[hash_int(rid + ":unit") % 4]
        u_long, u_short = UNIT_NAMES[u]
        max_m = o.sorted_extents_m()[0]
        val_u, val_str = format_scalar(convert_length(max_m, u), u)
        t_idx = hash_int(rid + ":tpl") % len(PARAPHRASE_TEMPLATES["small_object_size"])
        prompt = PARAPHRASE_TEMPLATES["small_object_size"][t_idx].format(a=o.label, unit_long=u_long, unit_short=u_short)
        try:
            cf = select_contact_frames(scene, [o.best_frame])
        except ValueError:
            stats["size_skip_contact"] += 1
            continue
        row = base_row(scene, verdict, fam, rid)
        row.update({
            "unit": u, "template_idx": t_idx, "template_source": "geo_solver.small_object_size",
            "contact_frames_1idx": cf, "prompt": prompt,
            "gt_solver": {"op": "obb_size", "raw_m": round(max_m, 6), "unit": u, "exact_val": val_u,
                          "canonical_answer": val_str, "answer_type": "numeric"},
            "gt_detail": {"instance_id": o.instance_id, "label": o.label},
            "referents": [referent(scene, o)],
        })
        out[fam].append(row)

    # ---------------- lettered families ----------------
    def mc_row(fam: str, rid: str, sub: str, question: str, t_idx: int, correct: str, distractors: List[str],
               must: List[int], refs: List, detail: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if len(distractors) != 3 or len({correct, *distractors}) != 4:
            return None
        for t in [question, correct, *distractors]:
            if TELEMETRY_TOKEN_RE.search(t):
                return None
        try:
            cf = select_contact_frames(scene, must)
        except ValueError:
            return None
        row = base_row(scene, verdict, fam, rid)
        row.update({
            "unit": "option", "template_idx": t_idx, "template_source": f"v3n.{sub}", "mc_subtype": sub,
            "contact_frames_1idx": cf, "question": question,
            "correct_option": correct, "distractor_options": distractors,
            "gt_solver": {"op": fam, "answer_type": "mc_letter", "correct_option": correct},
            "gt_detail": detail,
            "referents": [referent(scene, o) for o in refs],
        })
        return row

    S = singletons
    K = PER_CAPTURE_CAP_COMBINATORIAL

    # mc_rel_direction: ordered triples (a stand, b face, c target) x 4-sector frame
    fam = "mc_rel_direction"
    def keys():
        for a, b, c in itertools.permutations(S, 3):
            for fr in DIRECTION_FRAMES:
                yield (f"e05_v3n_mc_rel_direction_{sl}_{a.instance_id}_{b.instance_id}_{c.instance_id}_{fr}", (a, b, c, fr))

    def chk_dir(key):
        a, b, c, fr = key
        if np.linalg.norm(a.centroid[:2] - b.centroid[:2]) < 0.60 or np.linalg.norm(c.centroid[:2] - a.centroid[:2]) < 0.60:
            return None
        fwd = np.array([b.centroid[0] - a.centroid[0], b.centroid[1] - a.centroid[1], 0.0])
        pol = ego_polar_metrics(a.centroid, fwd, c.centroid, facing="toward")
        bdeg = float(pol["bearing_deg"])
        labels_fr, bounds = DIRECTION_FRAMES[fr]
        margin = angular_margin(bdeg, bounds)
        if margin < 15.0:
            return None
        correct = quadrant_label(bdeg) if fr == "quadrant" else diagonal_label(bdeg)
        return {"bearing_deg": round(bdeg, 2), "margin_deg": round(margin, 2), "correct": correct, "labels": list(labels_fr)}

    for rid, key, pay in lowest_valid(keys, chk_dir, K):
        a, b, c, fr = key
        t_idx = hash_int(rid + ":tpl") % len(TEMPLATES[fam])
        q = TEMPLATES[fam][t_idx].format(a=a.label, b=b.label, c=c.label)
        distract = [l for l in pay["labels"] if l != pay["correct"]]
        r = mc_row(fam, rid, f"direction_{fr}", q, t_idx, pay["correct"], distract,
                   [a.best_frame, b.best_frame, c.best_frame], [a, b, c],
                   {"frame": fr, "stand": a.instance_id, "face": b.instance_id, "target": c.instance_id,
                    "bearing_deg": pay["bearing_deg"], "margin_deg": pay["margin_deg"]})
        if r:
            out.setdefault(fam, []).append(r)
    out.setdefault(fam, [])

    gap_cache: Dict[Tuple[int, int], float] = {}

    def gap(x, y) -> float:
        k = (min(x.instance_id, y.instance_id), max(x.instance_id, y.instance_id))
        if k not in gap_cache:
            gap_cache[k] = obb_surface_gap_m(x.as_box_dict(), y.as_box_dict())
        return gap_cache[k]

    # mc_rel_distance: reference r + unordered 4-set of candidates, closest/farthest
    fam = "mc_rel_distance"
    def keys():
        if len(S) < 5:
            return
        for r_o in S:
            others = [o for o in S if o.instance_id != r_o.instance_id]
            for combo in itertools.combinations(others, 4):
                ids = "_".join(str(o.instance_id) for o in combo)
                for mode in ("closest", "farthest"):
                    yield (f"e05_v3n_mc_rel_distance_{sl}_r{r_o.instance_id}_{ids}_{mode}", (r_o, combo, mode))

    def chk_dist(key):
        r_o, combo, mode = key
        gaps = [gap(r_o, o) for o in combo]
        cdist = [float(np.linalg.norm(r_o.centroid - o.centroid)) for o in combo]
        pick = int(np.argmin(gaps)) if mode == "closest" else int(np.argmax(gaps))
        pick_c = int(np.argmin(cdist)) if mode == "closest" else int(np.argmax(cdist))
        if pick != pick_c:
            return None
        if any(abs(gaps[pick] - g) < 0.20 for i, g in enumerate(gaps) if i != pick):
            return None
        return {"gaps_m": [round(g, 4) for g in gaps], "centroid_m": [round(d, 4) for d in cdist], "pick": pick}

    for rid, key, pay in lowest_valid(keys, chk_dist, K):
        r_o, combo, mode = key
        tk = f"mc_rel_distance_{mode}"
        t_idx = hash_int(rid + ":tpl") % len(TEMPLATES[tk])
        q = TEMPLATES[tk][t_idx].format(r=r_o.label)
        correct = combo[pay["pick"]].label
        distract = [o.label for i, o in enumerate(combo) if i != pay["pick"]]
        rr = mc_row(fam, rid, f"distance_{mode}", q, t_idx, correct, distract,
                    [r_o.best_frame] + [o.best_frame for o in combo], [r_o, *combo],
                    {"mode": mode, "reference": r_o.instance_id, "candidates": [o.instance_id for o in combo],
                     "gaps_m": pay["gaps_m"], "centroid_m": pay["centroid_m"], "pick": pay["pick"]})
        if rr:
            out.setdefault(fam, []).append(rr)
    out.setdefault(fam, [])

    # mc_appearance_order: unordered 3- and 4-sets; first-seen anchors >=2 apart; options = 4 orderings
    fam = "mc_appearance_order"
    def keys():
        for kset in (3, 4):
            for combo in itertools.combinations(S, kset):
                ids = "_".join(str(o.instance_id) for o in combo)
                yield (f"e05_v3n_mc_appearance_order_{sl}_{ids}", combo)

    def first_any(o) -> int:
        return min(f for f, n in o.frame_px.items() if n >= 40)

    def chk_order(combo):
        seq = sorted(combo, key=lambda o: o.first_frame)
        ff = [o.first_frame for o in seq]
        if any(ff[i + 1] - ff[i] < 2 for i in range(len(ff) - 1)):
            return None
        fa = [first_any(o) for o in seq]
        if fa != sorted(fa) or len(set(fa)) != len(fa):
            return None
        return {"order_ids": [o.instance_id for o in seq], "first_frames": ff, "first_any_frames": fa}

    for rid, combo, pay in lowest_valid(keys, chk_order, K):
        by = {o.instance_id: o for o in combo}
        seq = [by[i] for i in pay["order_ids"]]
        correct = ", ".join(o.label for o in seq)
        perms = [p for p in itertools.permutations(seq) if list(p) != seq]
        perms.sort(key=lambda p: sha256_hex(rid + ":perm:" + ",".join(str(o.instance_id) for o in p)))
        distract = [", ".join(o.label for o in p) for p in perms[:3]]
        t_idx = hash_int(rid + ":tpl") % len(TEMPLATES[fam])
        q = TEMPLATES[fam][t_idx]
        rr = mc_row(fam, rid, f"order_{len(seq)}", q, t_idx, correct, distract,
                    [o.first_frame for o in seq] + [o.best_frame for o in seq], seq,
                    {"order_ids": pay["order_ids"], "first_frames": pay["first_frames"],
                     "first_any_frames": pay["first_any_frames"],
                     "distractor_orders": [[o.instance_id for o in p] for p in perms[:3]]})
        if rr:
            out.setdefault(fam, []).append(rr)
    out.setdefault(fam, [])

    # mc_relative_size: unordered 4-sets, largest/smallest by longest side (>=20% apart) and by volume
    fam = "mc_relative_size"
    def keys():
        for combo in itertools.combinations(S, 4):
            ids = "_".join(str(o.instance_id) for o in combo)
            for mode in ("largest", "smallest"):
                yield (f"e05_v3n_mc_relative_size_{sl}_{ids}_{mode}", (combo, mode))

    def chk_size(key):
        combo, mode = key
        L = [o.sorted_extents_m()[0] for o in combo]
        V = [float(np.prod(o.lengths)) for o in combo]
        pick = int(np.argmax(L)) if mode == "largest" else int(np.argmin(L))
        pick_v = int(np.argmax(V)) if mode == "largest" else int(np.argmin(V))
        if pick != pick_v:
            return None
        for i, x in enumerate(L):
            if i == pick:
                continue
            hi, lo = max(L[pick], x), min(L[pick], x)
            if hi < 1.2 * lo:
                return None
        return {"longest_m": [round(x, 4) for x in L], "volume_m3": [round(v, 5) for v in V], "pick": pick}

    for rid, key, pay in lowest_valid(keys, chk_size, K):
        combo, mode = key
        tk = f"mc_relative_size_{mode}"
        t_idx = hash_int(rid + ":tpl") % len(TEMPLATES[tk])
        q = TEMPLATES[tk][t_idx]
        correct = combo[pay["pick"]].label
        distract = [o.label for i, o in enumerate(combo) if i != pay["pick"]]
        rr = mc_row(fam, rid, f"size_{mode}", q, t_idx, correct, distract,
                    [o.best_frame for o in combo], list(combo),
                    {"mode": mode, "candidates": [o.instance_id for o in combo], "longest_m": pay["longest_m"],
                     "volume_m3": pay["volume_m3"], "pick": pay["pick"]})
        if rr:
            out.setdefault(fam, []).append(rr)
    out.setdefault(fam, [])

    # mc_camera_motion: frame pairs (gap >= 4), translation direction or turn
    fam = "mc_camera_motion"
    vf = sorted(valid_frames_1idx)
    def keys():
        for t0, t1 in itertools.combinations(vf, 2):
            if t1 - t0 < 4:
                continue
            for kind in ("translation", "turn"):
                yield (f"e05_v3n_mc_camera_motion_{sl}_{t0}_{t1}_{kind}", (t0, t1, kind))

    def chk_cam(key):
        t0, t1, kind = key
        mot = scene.camera_motion(t0, t1, unit="m")
        if kind == "translation":
            p0, p1 = scene.c2w[t0 - 1, :3, 3], scene.c2w[t1 - 1, :3, 3]
            fwd0, right0 = camera_horizontal_axes(scene.c2w[t0 - 1])
            d = p1 - p0
            dx, dy = float(np.dot(d[:2], fwd0[:2])), float(np.dot(d[:2], right0[:2]))
            horiz = math.hypot(dx, dy)
            if horiz < 0.5:
                return None
            b = math.degrees(math.atan2(dy, dx))
            m = angular_margin(b, (-135.0, -45.0, 45.0, 135.0))
            if m < 15.0:
                return None
            return {"correct": translation_label(b), "bearing_deg": round(b, 2), "margin_deg": round(m, 2),
                    "horiz_m": round(horiz, 4), "labels": list(TRANSLATION_OPTIONS)}
        yaw = float(mot["yaw_deg"])
        m = angular_margin(yaw, (-180.0, -90.0, 0.0, 90.0))
        if m < 15.0:
            return None
        return {"correct": turn_label(yaw), "yaw_left_deg": round(yaw, 2), "margin_deg": round(m, 2),
                "labels": list(TURN_OPTIONS)}

    for rid, key, pay in lowest_valid(keys, chk_cam, K):
        t0, t1, kind = key
        tk = "mc_camera_translation" if kind == "translation" else "mc_camera_turn"
        t_idx = hash_int(rid + ":tpl") % len(TEMPLATES[tk])
        q = TEMPLATES[tk][t_idx].format(t0=t0, t1=t1)
        distract = [l for l in pay["labels"] if l != pay["correct"]]
        detail = {k: v for k, v in pay.items() if k not in ("labels",)}
        detail.update({"t0": t0, "t1": t1, "kind": kind})
        rr = mc_row(fam, rid, f"camera_{kind}", q, t_idx, pay["correct"], distract, [t0, t1], [], detail)
        if rr:
            out.setdefault(fam, []).append(rr)
    out.setdefault(fam, [])

    stats["n_singletons"] = len(S)
    return {"canonical": canon, "error": None, "cands": out, "stats": dict(stats), "secs": round(time.time() - t_start, 1)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--dev-twins", type=Path, required=True)
    ap.add_argument("--procs", type=int, default=24)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    guard = RoomExclusionGuard()
    canary = guard.assert_canaries()
    pinned = json.loads(DEFAULT_PINNED_TRAIN.read_bytes())
    known_convs = {r["capture"]: r["convention"] for r in json.loads(DEFAULT_TRAIN_LABELS.read_bytes()).get("rows", [])}
    clean, blocked = guard.filter_captures(pinned["captures"])

    k1 = json.loads(K1_MANIFEST.read_bytes())
    k1_train = {c["canonical"]: c for c in k1["captures"] if c.get("k1_split", c.get("split")) == "train"}
    k1_room = {c["canonical"]: c["room"] for c in k1["captures"]}

    dt_scenes = [ln.split("#", 1)[0].strip() for ln in args.dev_twins.read_text().splitlines()]
    dt_scenes = sorted({s for s in dt_scenes if s})
    dt_rooms = set()
    for s in dt_scenes:
        dt_rooms.add(guard.resolve(s)["canonical_room"])
        if s in k1_room:
            dt_rooms.add(k1_room[s].replace("::", "/"))

    jobs, excl_log = [], Counter()
    for cap in clean:
        canon = cap["canonical"]
        v = guard.assert_clean(cap)
        room_guard = v["canonical_room"]
        room_k1 = k1_room.get(canon, "").replace("::", "/")
        if canon not in k1_train:
            excl_log["not_in_k1_train_a40fbc19"] += 1
            continue
        if canon in dt_scenes:
            excl_log["dev_twins_scene"] += 1
            continue
        if room_guard in dt_rooms or room_k1 in dt_rooms:
            excl_log["dev_twins_same_room_sibling"] += 1
            continue
        jobs.append((cap, known_convs, v))
    if args.limit:
        jobs = jobs[: args.limit]

    t0 = time.time()
    results = []
    with Pool(args.procs) as pool:
        for res in pool.imap_unordered(mine_scene, jobs, chunksize=1):
            results.append(res)
            print(f"[mine] {len(results)}/{len(jobs)} {res['canonical']} err={res['error']} secs={res.get('secs')}", flush=True)

    pools: Dict[str, List[Dict[str, Any]]] = {}
    agg: Counter = Counter()
    errors = []
    for res in results:
        if res["error"]:
            errors.append({"canonical": res["canonical"], "error": res["error"]})
            continue
        for k, v in res["stats"].items():
            agg[k] += v
        for fam, rows in res["cands"].items():
            pools.setdefault(fam, []).extend(rows)
    for fam, rows in pools.items():
        rows.sort(key=lambda r: r["row_hash"])
        ids = [r["row_id"] for r in rows]
        assert len(ids) == len(set(ids)), f"duplicate row ids in {fam}"
        with (args.out_dir / f"cands_{fam}.jsonl").open("w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    summary = {
        "guard_manifest_sha256": guard.manifest_sha256,
        "canaries": f"{canary['passed']}/{canary['total']}",
        "pinned_captures": len(pinned["captures"]),
        "guard_clean": len(clean),
        "guard_blocked": len(blocked),
        "capture_exclusions": dict(excl_log),
        "dev_twins_scenes": len(dt_scenes),
        "dev_twins_rooms": sorted(dt_rooms),
        "captures_mined": len(jobs),
        "capture_load_errors": errors,
        "pool_sizes": {f: len(v) for f, v in sorted(pools.items())},
        "pool_captures": {f: len({r["canonical_scene"] for r in v}) for f, v in sorted(pools.items())},
        "miner_stats": dict(agg),
        "wall_s": round(time.time() - t0, 1),
    }
    (args.out_dir / "mine_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "dev_twins_rooms"}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
