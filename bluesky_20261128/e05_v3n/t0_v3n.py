#!/usr/bin/env python3
"""T0 data report for E05 v3n (design_s3_redo.md, "T0, data report").

Checks, over the assembled file:
  1. rows per family;
  2. letter positions per lettered family (max - min <= 1);
  3. ground-truth recompute (new rows: independent re-derivation from the GT npz; kept E05 v2 rows: the
     factory's own trace replay, recompute_and_verify_trace) agrees 100%;
  4. every row passes `verify_e05_v2_capture_join` against the Stage-2/3 K1 train records with the
     `Stage2RoomExclusionGuard` (0 hits), `assert_zero_tool_row`, and the telemetry regex; contact frames
     have valid finite poses;
  5. no new row sits on a dev_twins scene or a same-room sibling;
  6. every row encodes within SEQ_LEN=192 with the worst-case 16-index frame line
     (`encode_e05_student_qa`, reject_truncated_answer=True, Qwen3.5-9B tokenizer);
  7. option texts free of f<d>/s<dd> tokens;
  8. histograms per family from our data only.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "spatial_v2_ro"))

from exclusions import DEFAULT_PINNED_TRAIN  # noqa: E402
from geo_solver import (  # noqa: E402
    Scene3DGraph, camera_horizontal_axes, convert_length, ego_polar_metrics, format_scalar, obb_surface_gap_m,
    recompute_and_verify_trace,
)
from v3n_common import (  # noqa: E402
    DIRECTION_FRAMES, KEPT_V2_FAMILIES, LETTERS, MC_FAMILIES, NEW_FAMILIES, TARGET_PER_FAMILY,
    TELEMETRY_TOKEN_RE, angular_margin, diagonal_label, quadrant_label, translation_label, turn_label,
)
from spatial_v2.data_k1_local import build_clean_k1_splits  # noqa: E402
from spatial_v2.stage2_data import (  # noqa: E402
    Stage2RoomExclusionGuard, encode_e05_student_qa, format_frame_index_prompt, is_e05_v2_row,
    load_checkpoint_tokenizer, verify_e05_v2_capture_join,
)
from spatial_v2.stage3_data import assert_zero_tool_row  # noqa: E402

TRAIN_LABELS = Path("/scratch/jjyeung/orch_n30/sb_kbox4/train_labels.json")
WORST_FRAME_LINE_0IDX = list(range(16, 32))  # anchors 17..32: sixteen two-digit indices


def recompute_new(row: Dict[str, Any], scene: Scene3DGraph, gt_path: str) -> str:
    """Return '' if the stored answer is re-derived exactly, else a reason."""
    fam = row["task_family"]
    det = row["gt_detail"]
    by_id = {o.instance_id: o for o in scene.instances}
    if fam == "count_natural":
        with np.load(gt_path, allow_pickle=False) as z:
            inst = np.asarray(z["inst"], dtype=np.int32)
            ids = [int(x) for x in np.asarray(z["ids"]).tolist()]
            labels = [str(x).strip() for x in z["labels"]]
            valid = np.asarray(z["valid"], dtype=bool)
        lab = det["label"]
        vis = []
        cf = set(row["contact_frames_1idx"])
        covered = 0
        for i, l in dict(zip(ids, labels)).items():  # unique GT ids (an id may be listed twice)
            if l != lab:
                continue
            px = [int(np.count_nonzero(inst[f] == i)) if valid[f] else 0 for f in range(inst.shape[0])]
            if max(px) >= 80:
                vis.append(i)
                if any(px[f - 1] >= 80 for f in cf):
                    covered += 1
        if len(vis) != int(row["gt_solver"]["canonical_answer"]):
            return f"count {len(vis)} != {row['gt_solver']['canonical_answer']}"
        if covered != len(vis):
            return f"count cover {covered}/{len(vis)} instances visible in a contact frame"
        return ""
    if fam == "object_size_natural":
        o = by_id[det["instance_id"]]
        g = row["gt_solver"]
        _, s = format_scalar(convert_length(o.sorted_extents_m()[0], g["unit"]), g["unit"])
        return "" if s == g["canonical_answer"] else f"size {s} != {g['canonical_answer']}"
    # lettered: the option at the answer letter must equal the re-derived correct option, and be unique
    letter = row["gt_solver"]["canonical_answer"]
    opts = row["options"]
    if len(opts) != 4 or len(set(opts)) != 4 or letter not in LETTERS:
        return "bad options"
    got = opts[LETTERS.index(letter)]
    if fam == "mc_rel_direction":
        a, b, c = by_id[det["stand"]], by_id[det["face"]], by_id[det["target"]]
        fwd = np.array([b.centroid[0] - a.centroid[0], b.centroid[1] - a.centroid[1], 0.0])
        bdeg = float(ego_polar_metrics(a.centroid, fwd, c.centroid, facing="toward")["bearing_deg"])
        fr = det["frame"]
        if angular_margin(bdeg, DIRECTION_FRAMES[fr][1]) < 15.0:
            return "direction margin < 15"
        want = quadrant_label(bdeg) if fr == "quadrant" else diagonal_label(bdeg)
        if sorted(opts) != sorted(DIRECTION_FRAMES[fr][0]):
            return "direction options != frame sectors"
    elif fam == "mc_rel_distance":
        r = by_id[det["reference"]]
        cs = [by_id[i] for i in det["candidates"]]
        gaps = [obb_surface_gap_m(r.as_box_dict(), o.as_box_dict()) for o in cs]
        pick = int(np.argmin(gaps)) if det["mode"] == "closest" else int(np.argmax(gaps))
        if any(abs(gaps[pick] - g) < 0.2 for i, g in enumerate(gaps) if i != pick):
            return "distance margin < 0.2 m"
        want = cs[pick].label
        if sorted(opts) != sorted(o.label for o in cs):
            return "distance options != candidates"
    elif fam == "mc_appearance_order":
        objs = [by_id[i] for i in det["order_ids"]]
        seq = sorted(objs, key=lambda o: o.first_frame)
        ff = [o.first_frame for o in seq]
        if any(ff[i + 1] - ff[i] < 2 for i in range(len(ff) - 1)):
            return "order gap < 2"
        want = ", ".join(o.label for o in seq)
    elif fam == "mc_relative_size":
        cs = [by_id[i] for i in det["candidates"]]
        L = [o.sorted_extents_m()[0] for o in cs]
        pick = int(np.argmax(L)) if det["mode"] == "largest" else int(np.argmin(L))
        if any(max(L[pick], x) < 1.2 * min(L[pick], x) for i, x in enumerate(L) if i != pick):
            return "size ratio < 1.2"
        want = cs[pick].label
    elif fam == "mc_camera_motion":
        t0, t1 = det["t0"], det["t1"]
        if det["kind"] == "translation":
            p0, p1 = scene.c2w[t0 - 1, :3, 3], scene.c2w[t1 - 1, :3, 3]
            fwd0, right0 = camera_horizontal_axes(scene.c2w[t0 - 1])
            d = p1 - p0
            bdeg = math.degrees(math.atan2(float(np.dot(d[:2], right0[:2])), float(np.dot(d[:2], fwd0[:2]))))
            if angular_margin(bdeg, (-135.0, -45.0, 45.0, 135.0)) < 15.0:
                return "translation margin < 15"
            want = translation_label(bdeg)
        else:
            yaw = float(scene.camera_motion(t0, t1)["yaw_deg"])
            if angular_margin(yaw, (-180.0, -90.0, 0.0, 90.0)) < 15.0:
                return "turn margin < 15"
            want = turn_label(yaw)
    else:
        return f"unknown family {fam}"
    if got != want:
        return f"{fam}: letter {letter} -> {got!r} != recomputed {want!r}"
    if want != row["gt_solver"]["correct_option"]:
        return "correct_option field mismatch"
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--dev-twins", type=Path, required=True)
    ap.add_argument("--tokenizer", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seq-len", type=int, default=192)
    ap.add_argument("--num-views", type=int, default=16)
    ap.add_argument("--draw-report", type=Path, default=None)
    args = ap.parse_args()

    rows = [json.loads(l) for l in args.data.read_text(encoding="utf-8").splitlines() if l.strip()]
    rep: Dict[str, Any] = {"data": str(args.data), "n_rows": len(rows)}
    fails: Dict[str, List[str]] = defaultdict(list)

    # 1. rows per family
    fam_counts = Counter(r["task_family"] for r in rows)
    rep["rows_per_family"] = dict(sorted(fam_counts.items()))
    rep["rows_new"] = sum(fam_counts[f] for f in NEW_FAMILIES)
    rep["rows_kept_v2"] = sum(fam_counts[f] for f in KEPT_V2_FAMILIES)
    ids = [r["row_id"] for r in rows]
    if len(ids) != len(set(ids)):
        fails["duplicate_row_ids"].append(str(len(ids) - len(set(ids))))

    # 2. letter positions
    letters = {}
    for f in MC_FAMILIES:
        c = Counter(r["gt_solver"]["canonical_answer"] for r in rows if r["task_family"] == f)
        letters[f] = {L: c.get(L, 0) for L in LETTERS}
        if c and (max(letters[f].values()) - min(letters[f].values()) > 1 or set(c) - set(LETTERS)):
            fails["letter_balance"].append(f)
    rep["letter_positions"] = letters

    # 3. GT recompute
    pinned = {c["canonical"]: c for c in json.loads(DEFAULT_PINNED_TRAIN.read_bytes())["captures"]}
    convs = {r["capture"]: r["convention"] for r in json.loads(TRAIN_LABELS.read_bytes())["rows"]}
    scenes: Dict[str, Scene3DGraph] = {}

    def scene_of(c: str) -> Scene3DGraph:
        if c not in scenes:
            scenes[c] = Scene3DGraph.from_capture(pinned[c], known_conventions=convs)
        return scenes[c]

    rc = Counter()
    for r in rows:
        fam = r["task_family"]
        sc = scene_of(r["canonical_scene"])
        if fam in NEW_FAMILIES:
            why = recompute_new(r, sc, pinned[r["canonical_scene"]]["gt"]["path"])
        elif "trace_turns" not in r:  # new chiral rows (E05 v2 chiral rule, no teacher trace)
            by_id = {o.instance_id: o for o in sc.instances}
            dd = r["gt_detail"]
            a, b, c = by_id[dd["stand"]], by_id[dd["face"]], by_id[dd["target"]]
            fwd = np.array([b.centroid[0] - a.centroid[0], b.centroid[1] - a.centroid[1], 0.0])
            pol = ego_polar_metrics(a.centroid, fwd, c.centroid, facing=r["gt_solver"]["facing"])
            why = ""
            if pol["quadrant_4way"] != r["gt_solver"]["canonical_answer"]:
                why = f"chiral {pol['quadrant_4way']} != {r['gt_solver']['canonical_answer']}"
            elif pol["boundary_margin_deg"] < 15.0:
                why = "chiral margin < 15"
            elif np.linalg.norm(a.centroid[:2] - b.centroid[:2]) < 0.6 or np.linalg.norm(c.centroid[:2] - a.centroid[:2]) < 0.6:
                why = "chiral spacing < 0.6 m"
        else:
            turns = r["trace_turns"]
            sim = {}
            if turns and "tool_response" in turns[0]:
                resp0 = json.loads(turns[0]["tool_response"])
                for it in resp0.get("batch", [resp0]):
                    if "q" in it and "status" in it:
                        sim[str(it["q"])] = str(it["status"])
            res = recompute_and_verify_trace(sc, {"simulated_modes": sim, "gt_solver": r["gt_solver"]}, turns)
            why = "" if res["valid"] else res["reason"]
        rc[f"{fam}:{'ok' if not why else 'fail'}"] += 1
        if why:
            fails["gt_recompute"].append(f"{r['row_id']}: {why}")
    rep["gt_recompute"] = dict(sorted(rc.items()))

    # 4. loader join, guard, zero-tool, telemetry, valid contact poses
    train_recs, _val, _g, k1_summary = build_clean_k1_splits()
    rec_by = {r.canonical: r for r in train_recs}
    guard = Stage2RoomExclusionGuard()
    rep["k1_train_records"] = k1_summary
    rep["guard_expected_e05_exclusion_sha256"] = guard.expected_e05_exclusion_sha256
    jc = Counter()
    for r in rows:
        rec = rec_by.get(r["canonical_scene"])
        try:
            if rec is None:
                raise ValueError("scene_not_in_k1_train_split")
            if not is_e05_v2_row(r):
                raise ValueError("not_e05_v2_schema")
            cf0 = verify_e05_v2_capture_join(row=r, rec=rec, guard=guard, num_views=args.num_views,
                                             expected_exclusion_sha256=guard.expected_e05_exclusion_sha256,
                                             allow_deferred_crop_k_hash=True)
            assert_zero_tool_row(r)
            with np.load(rec.gt_path, allow_pickle=False) as z:
                K_all = z["K_frames"] if "K_frames" in z.files else np.broadcast_to(z["K"], (32, 3, 3))
                okv = np.asarray(z["valid"], bool) & np.isfinite(z["c2w"]).all(axis=(1, 2)) & np.isfinite(K_all).all(axis=(1, 2))
            if not all(bool(okv[f]) for f in cf0):
                raise ValueError("contact_frame_invalid_pose")
            jc["ok"] += 1
        except Exception as exc:
            jc["fail"] += 1
            fails["join_or_zero_tool"].append(f"{r['row_id']}: {str(exc)[:160]}")
    rep["join_guard_zero_tool"] = dict(jc)

    # 5. dev_twins scenes and same-room siblings (new rows must have none)
    dt = sorted({ln.split("#", 1)[0].strip() for ln in args.dev_twins.read_text().splitlines()} - {""})
    dt_rooms = {rec_by[s].room for s in dt if s in rec_by}
    sib_caps = sorted(c for c, rr in rec_by.items() if rr.room in dt_rooms and c not in dt)
    is_new = lambda r: r["task_family"] in NEW_FAMILIES or "trace_turns" not in r  # noqa: E731
    new_on_dt = [r["row_id"] for r in rows if is_new(r)
                 and (r["canonical_scene"] in dt or rec_by[r["canonical_scene"]].room in dt_rooms)]
    kept_on_dt = sum(1 for r in rows if not is_new(r)
                     and (r["canonical_scene"] in dt or rec_by[r["canonical_scene"]].room in dt_rooms))
    if new_on_dt:
        fails["new_rows_on_dev_twins"].extend(new_on_dt)
    rep["dev_twins"] = {"scenes": len(dt), "rooms": len(dt_rooms), "same_room_sibling_captures": sib_caps,
                        "new_rows_on_dev_twins_or_siblings": len(new_on_dt),
                        "kept_v2_rows_on_dev_twins_or_siblings": kept_on_dt,
                        "rows_in_file": len(rows),
                        "stage3_expected_rows_after_exclusion": len(rows) - kept_on_dt - len(new_on_dt)}

    # 6. encode with worst-case frame line
    tok = load_checkpoint_tokenizer(str(args.tokenizer), local_files_only=True)
    lens = defaultdict(list)
    for r in rows:
        try:
            p = format_frame_index_prompt(str(r["prompt"]), WORST_FRAME_LINE_0IDX)
            enc = encode_e05_student_qa(prompt=p, canonical_answer=str(r["gt_solver"]["canonical_answer"]),
                                        tokenizer=tok, max_seq_len=args.seq_len, reject_truncated_answer=True)
            lens[r["task_family"]].append(int(enc.attention_mask.sum().item()))
        except Exception as exc:
            fails["encode_seq_len"].append(f"{r['row_id']}: {str(exc)[:160]}")
    rep["encode_tokens_with_worst_frame_line"] = {
        f: {"max": max(v), "p50": int(np.median(v)), "n": len(v)} for f, v in sorted(lens.items())}
    rep["encode_max_tokens_all"] = max(max(v) for v in lens.values())
    rep["encode_seq_len"] = args.seq_len

    # 7. option texts
    bad_opt = [r["row_id"] for r in rows if r["task_family"] in MC_FAMILIES
               and any(TELEMETRY_TOKEN_RE.search(o) for o in r["options"])]
    if bad_opt:
        fails["option_telemetry_tokens"].extend(bad_opt)
    rep["option_texts_with_f_or_s_tokens"] = len(bad_opt)

    # 8. histograms (our data only)
    h: Dict[str, Any] = {}
    cn = [int(r["gt_solver"]["canonical_answer"]) for r in rows if r["task_family"] == "count_natural"]
    if cn:
        hc = Counter(min(x, 10) for x in cn)
        h["count_natural_answer"] = {("10+" if k == 10 else str(k)): hc[k] for k in sorted(hc)}
        h["count_natural_share_ge5"] = round(sum(1 for x in cn if x >= 5) / len(cn), 4)
    sz = [float(r["gt_solver"]["raw_m"]) for r in rows if r["task_family"] == "object_size_natural"]
    if sz:
        edges = [0, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 100]
        hs = np.histogram(sz, bins=edges)[0]
        h["object_size_natural_longest_side_m"] = {f"[{edges[i]},{edges[i+1]})": int(hs[i]) for i in range(len(hs))}
        h["object_size_natural_share_lt_0.30m"] = round(sum(1 for x in sz if x < 0.30) / len(sz), 4)
        h["object_size_natural_unit"] = dict(Counter(r["unit"] for r in rows if r["task_family"] == "object_size_natural"))
    for f in MC_FAMILIES:
        sub = [r for r in rows if r["task_family"] == f]
        if sub:
            h[f"{f}_subtype"] = dict(Counter(r["mc_subtype"] for r in sub))
            h[f"{f}_correct_option"] = dict(Counter(r["gt_solver"]["correct_option"] for r in sub).most_common(8))
    # label marginal for every family (old and new), our rows only
    marg: Dict[str, Any] = {}
    for f in sorted(fam_counts):
        sub = [r for r in rows if r["task_family"] == f]
        at = Counter(str(r["gt_solver"].get("answer_type")) for r in sub).most_common(1)[0][0]
        ans = [str(r["gt_solver"]["canonical_answer"]) for r in sub]
        if at == "numeric":
            vm = [float(r["gt_solver"]["raw_m"]) for r in sub if r["gt_solver"].get("raw_m") is not None]
            edges = [0, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0, 100]
            hh = np.histogram(vm, bins=edges)[0]
            marg[f] = {"answer_type": at, "n": len(sub), "histogram_metres": {f"[{edges[i]},{edges[i+1]})": int(hh[i]) for i in range(len(hh))},
                       "unit_share": {u: round(c / len(sub), 4) for u, c in Counter(r["unit"] for r in sub).most_common()}}
        elif at == "integer":
            c = Counter(min(int(a), 15) for a in ans)
            marg[f] = {"answer_type": at, "n": len(sub), "histogram": {("15+" if k == 15 else str(k)): c[k] for k in sorted(c)}}
        else:
            c = Counter(ans)
            marg[f] = {"answer_type": at, "n": len(sub), "distinct_values": len(c),
                       "top_value_shares": {k: round(v / len(sub), 4) for k, v in c.most_common(12)}}
    rep["label_marginals"] = marg
    h["new_rows_by_dataset"] = dict(Counter(r["dataset"] for r in rows if r["task_family"] in NEW_FAMILIES))
    h["new_rows_captures"] = len({r["canonical_scene"] for r in rows if r["task_family"] in NEW_FAMILIES})
    rep["histograms"] = h

    # ---- L1 sampling notice additions ----
    notice: Dict[str, Any] = {}
    if args.draw_report and args.draw_report.exists():
        dr = json.loads(args.draw_report.read_text())
        notice["stratum_tables"] = {f: v["strata"] for f, v in dr.items() if isinstance(v, dict)}
        exhausted = {(f, t["stratum"]) for f, v in dr.items() if isinstance(v, dict) for t in v["strata"]
                     if t["stratum_fully_decided"] and t["n_s"] == t["quota_s"] and t["quota_s"] < max(x["quota_s"] for x in v["strata"])}
    else:
        exhausted = set()
    # residual chiral label shares (rows Stage-3 trains on: outside dev_twins) and in the file
    for f in ("chiral_direction_toward", "chiral_direction_away"):
        sub = [r for r in rows if r["task_family"] == f]
        sub_tr = [r for r in sub if not (r["canonical_scene"] in dt or rec_by[r["canonical_scene"]].room in dt_rooms)]
        notice[f"{f}_label_shares_train"] = {k: round(v / max(1, len(sub_tr)), 4) for k, v in Counter(r["gt_solver"]["canonical_answer"] for r in sub_tr).most_common()}
        notice[f"{f}_label_shares_file"] = {k: round(v / max(1, len(sub)), 4) for k, v in Counter(r["gt_solver"]["canonical_answer"] for r in sub).most_common()}
        notice[f"{f}_new_rows"] = sum(1 for r in sub if "trace_turns" not in r)
    # blind baselines: best constant answer accuracy per family (exact match of the canonical answer)
    bc = {}
    for f in sorted(fam_counts):
        c = Counter(str(r["gt_solver"]["canonical_answer"]) for r in rows if r["task_family"] == f)
        v, n_ = c.most_common(1)[0]
        bc[f] = {"best_constant": v, "accuracy": round(n_ / sum(c.values()), 4)}
    notice["blind_best_constant_accuracy"] = bc
    # count_natural: leave-one-out accuracy predicting the count from the category word alone
    cnr = [(r["gt_detail"]["label"], int(r["gt_solver"]["canonical_answer"])) for r in rows if r["task_family"] == "count_natural"]
    if cnr:
        by_lab = defaultdict(Counter)
        allc = Counter(v for _, v in cnr)
        for l, v in cnr:
            by_lab[l][v] += 1
        hit = 0
        for l, v in cnr:
            cl = by_lab[l].copy(); cl[v] -= 1
            cl = +cl
            if cl:
                pred = max(sorted(cl), key=lambda k: cl[k])
            else:
                ca = allc.copy(); ca[v] -= 1
                pred = max(sorted(+ca), key=lambda k: ca[k])
            hit += int(pred == v)
        notice["count_natural_loo_accuracy_from_category_word"] = round(hit / len(cnr), 4)
        top_share = max(Counter(v for _, v in cnr).values()) / len(cnr)
        notice["count_natural_largest_single_value_share"] = round(top_share, 4)
        if top_share > 0.25:
            fails["count_largest_value_share_gt_25pct"].append(f"{top_share:.4f}")
    # option-text shares in stratified lettered families, per (frame|kind) group: 25% +- 1 row
    for f in ("mc_rel_direction", "mc_camera_motion"):
        grp = defaultdict(Counter)
        for r in rows:
            if r["task_family"] == f:
                g = r["gt_detail"]["frame"] if f == "mc_rel_direction" else r["gt_detail"]["kind"]
                grp[g][r["gt_solver"]["correct_option"]] += 1
        tab = {}
        for g, c in grp.items():
            n_ = sum(c.values())
            tab[g] = {k: {"rows": v, "share": round(v / n_, 4)} for k, v in sorted(c.items())}
            for k, v in c.items():
                if abs(v - n_ / 4.0) > 1.0 and (f, f"{g}|{k}") not in exhausted:
                    fails["option_text_share_off_25pct"].append(f"{f}:{g}:{k}={v}/{n_}")
        notice[f"{f}_option_text_shares"] = tab
    rep["notice_checks"] = notice
    rep["failures"] = {k: {"n": len(v), "first": v[:10]} for k, v in fails.items()}
    rep["T0_PASS"] = not fails and all(fam_counts[f] == TARGET_PER_FAMILY for f in NEW_FAMILIES)
    rep["T0_PASS_except_row_targets"] = not fails
    args.out.write_text(json.dumps(rep, indent=2) + "\n")
    print(json.dumps({k: v for k, v in rep.items() if k not in ("histograms",)}, indent=2)[:6000])
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
