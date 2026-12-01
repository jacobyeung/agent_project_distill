#!/usr/bin/env python3
"""New chiral_direction_toward / chiral_direction_away candidates through the E05 v2 chiral generator rule.

Same rule as pilot0_runner bucket 4 (facing twins): singleton triple (a stand, b look-at, c target),
|ab_xy| >= 0.6 m, |ac_xy| >= 0.6 m, ego_polar toward margin >= 15 deg, both twins (toward + away) emitted,
`facing_direction` templates (index by hash), op `ego_polar_quadrant`. Only triples whose TOWARD label is
back, left or right are mined (their away twins are front, right, left), per the L1 sampling notice.
Captures: guard-clean K1 train captures minus dev_twins scenes and same-room siblings (as mine_v3n).
Per capture, the 24 lowest-hash valid triples are kept.
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mine_v3n as M  # noqa: E402
from geo_solver import PARAPHRASE_TEMPLATES, Scene3DGraph, ego_polar_metrics  # noqa: E402
from v3n_common import PER_CAPTURE_CAP_COMBINATORIAL, TELEMETRY_TOKEN_RE, hash_int, sha256_hex, slug  # noqa: E402

WANT_TOWARD = ("back", "left", "right")


def mine_scene(args):
    cap, known_convs, verdict = args
    try:
        scene = Scene3DGraph.from_capture(cap, known_conventions=known_convs)
    except Exception as exc:
        return {"canonical": cap["canonical"], "error": str(exc), "rows": []}
    lab_by_id, px_all, valid = M.gt_label_pixel_stats(cap["gt"]["path"])
    vf = {i + 1 for i, ok in enumerate(scene.valid_frames) if ok}
    any_px = {}
    for iid, fp in px_all.items():
        if any(f in vf and n > 0 for f, n in fp.items()):
            l = lab_by_id.get(iid, "")
            any_px[l] = any_px.get(l, 0) + 1
    S = sorted([o for o in scene.instances
                if len(scene.by_label.get(o.label, [])) == 1 and any_px.get(o.label, 0) == 1
                and M.is_clean_label(o.label) and o.best_frame_px >= 600 and not TELEMETRY_TOKEN_RE.search(o.label)],
               key=lambda o: o.instance_id)
    sl = slug(scene.canonical_scene)

    def keys():
        for a, b, c in itertools.permutations(S, 3):
            yield (f"e05_v3n_chiral_{sl}_{a.instance_id}_{b.instance_id}_{c.instance_id}", (a, b, c))

    def chk(key):
        a, b, c = key
        if np.linalg.norm(a.centroid[:2] - b.centroid[:2]) < 0.60 or np.linalg.norm(c.centroid[:2] - a.centroid[:2]) < 0.60:
            return None
        fwd = np.array([b.centroid[0] - a.centroid[0], b.centroid[1] - a.centroid[1], 0.0])
        pt = ego_polar_metrics(a.centroid, fwd, c.centroid, facing="toward")
        pa = ego_polar_metrics(a.centroid, fwd, c.centroid, facing="away")
        if pt["boundary_margin_deg"] < 15.0 or pt["quadrant_4way"] not in WANT_TOWARD:
            return None
        return {"toward": pt, "away": pa}

    rows = []
    for tid, (a, b, c), pay in M.lowest_valid(keys, chk, PER_CAPTURE_CAP_COMBINATORIAL):
        try:
            cf = M.select_contact_frames(scene, [a.best_frame, b.best_frame, c.best_frame])
        except ValueError:
            continue
        for facing, phrase in (("toward", "toward"), ("away", "away from")):
            rid = f"{tid}_{facing}"
            pol = pay[facing]
            t_idx = hash_int(rid + ":tpl") % len(PARAPHRASE_TEMPLATES["facing_direction"])
            prompt = PARAPHRASE_TEMPLATES["facing_direction"][t_idx].format(a=a.label, b=b.label, c=c.label, facing_phrase=phrase)
            r = M.base_row(scene, verdict, f"chiral_direction_{facing}", rid)
            r.update({
                "stream": "S5_adversarial_twins", "epistemic_mode": "CHIRAL_180_TWIN", "unit": "deg",
                "template_idx": t_idx, "template_source": "geo_solver.facing_direction", "twin_of": tid,
                "contact_frames_1idx": cf, "prompt": prompt,
                "gt_solver": {"op": "ego_polar_quadrant", "facing": facing, "bearing_deg": pol["bearing_deg"],
                              "boundary_margin_deg": pol["boundary_margin_deg"], "exact_val": pol["quadrant_4way"],
                              "canonical_answer": pol["quadrant_4way"], "answer_type": "categorical"},
                "gt_detail": {"stand": a.instance_id, "face": b.instance_id, "target": c.instance_id, "facing": facing},
                "referents": [M.referent(scene, o) for o in (a, b, c)],
            })
            rows.append(r)
    return {"canonical": scene.canonical_scene, "error": None, "rows": rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--dev-twins", type=Path, required=True)
    ap.add_argument("--procs", type=int, default=24)
    args = ap.parse_args()
    guard = M.RoomExclusionGuard()
    guard.assert_canaries()
    pinned = json.loads(M.DEFAULT_PINNED_TRAIN.read_bytes())
    convs = {r["capture"]: r["convention"] for r in json.loads(M.DEFAULT_TRAIN_LABELS.read_bytes()).get("rows", [])}
    clean, _ = guard.filter_captures(pinned["captures"])
    k1 = json.loads(M.K1_MANIFEST.read_bytes())
    k1_train = {c["canonical"] for c in k1["captures"] if c.get("k1_split", c.get("split")) == "train"}
    k1_room = {c["canonical"]: c["room"] for c in k1["captures"]}
    dt = sorted({ln.split("#", 1)[0].strip() for ln in args.dev_twins.read_text().splitlines()} - {""})
    dt_rooms = set()
    for s in dt:
        dt_rooms.add(guard.resolve(s)["canonical_room"])
        if s in k1_room:
            dt_rooms.add(k1_room[s].replace("::", "/"))
    jobs = []
    for cap in clean:
        v = guard.assert_clean(cap)
        c = cap["canonical"]
        if c not in k1_train or c in dt or v["canonical_room"] in dt_rooms or k1_room.get(c, "").replace("::", "/") in dt_rooms:
            continue
        jobs.append((cap, convs, v))
    out = {"chiral_direction_toward": [], "chiral_direction_away": []}
    with Pool(args.procs) as pool:
        for res in pool.imap_unordered(mine_scene, jobs):
            for r in res["rows"]:
                out[r["task_family"]].append(r)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    summ = {"captures": len(jobs)}
    for fam, rows in out.items():
        rows.sort(key=lambda r: r["row_hash"])
        with (args.out_dir / f"cands_{fam}.jsonl").open("w") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        from collections import Counter
        summ[fam] = {"n": len(rows), "labels": dict(Counter(r["gt_solver"]["canonical_answer"] for r in rows))}
    (args.out_dir / "mine_chiral_summary.json").write_text(json.dumps(summ, indent=2) + "\n")
    print(json.dumps(summ, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
