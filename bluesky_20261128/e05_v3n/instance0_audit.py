#!/usr/bin/env python3
"""Instance-0 audit of E05 v2 rows (orchestrator ruling on L1 deviation 3).

Rule. GT background is -1; GT id 0 is a real object that the factory skipped. Instance 0 is PRESENT in a
capture if it has >= 1 pixel in any valid anchor frame. A row is AFFECTED iff instance 0 is present and
  - (object rows) a label the row's question grounds (every `locate` query in its trace) equals instance 0's
    label, so the "unique" referent is no longer unique; except
  - (multi_instance_disambig, the multi-instance target label) the referent is "the <a> first visible in
    frame f": affected only if instance 0's first-visible frame equals f (else the referent stays unique and
    the GT gap is unchanged); its second, singleton label follows the object rule;
  - (large_set_count_ge5) the counted category equals instance 0's label (the count changes or becomes
    ambiguous).
Camera-motion rows ground no object and are never affected.
First-visible frame of instance 0 follows the factory: first valid frame with >= 0.2% of the image, else the
first valid frame with >= 80 px, else the first valid frame with any pixel.
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

import numpy as np

E05_V2 = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/e05_v2_all_verified.jsonl")
PINNED = Path("/scratch/jjyeung/orch_n30/sb_kbox4/pinned_train.json")
K1 = Path("/scratch/jjyeung/orch_n30/k1_ops3/work/manifest_v2/a40fbc19.json")
KEPT = ("metric_distance", "chiral_direction_toward", "chiral_direction_away", "relative_size_neighbor_guard",
        "camera_motion_forward", "camera_motion_reversed", "ego_polar_out_of_view_cam_k", "multi_instance_disambig")
GEO_RE = re.compile(r"<geo>(.*?)</geo>", re.S)


def inst0_info(gt_path: str):
    with np.load(gt_path, allow_pickle=False) as z:
        ids = [int(x) for x in z["ids"]]
        if 0 not in ids:
            return None
        lab = str(z["labels"][ids.index(0)]).strip()
        inst = np.asarray(z["inst"])
        valid = np.asarray(z["valid"], bool)
    H, W = inst.shape[1:]
    px = {f + 1: int(np.count_nonzero(inst[f] == 0)) for f in range(inst.shape[0]) if valid[f]}
    px = {f: n for f, n in px.items() if n > 0}
    if not px:
        return {"label": lab, "present": False}
    share = [f for f in sorted(px) if px[f] >= max(40, int(np.ceil(0.002 * H * W)))]
    vis80 = [f for f in sorted(px) if px[f] >= 80]
    first = share[0] if share else (vis80[0] if vis80 else min(px))
    return {"label": lab, "present": True, "first_frame": first, "max_px": max(px.values())}


def main() -> int:
    out_dir = Path(sys.argv[1])
    dev_twins = Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    caps = {c["canonical"]: c for c in json.loads(PINNED.read_bytes())["captures"]}
    room_of = {c["canonical"]: c["room"].replace("::", "/") for c in json.loads(K1.read_bytes())["captures"]}
    dt = sorted({ln.split("#", 1)[0].strip() for ln in dev_twins.read_text().splitlines()} - {""})
    dt_rooms = {room_of[s] for s in dt if s in room_of}
    info = {}
    rows_out, cnt = [], Counter()
    for line in E05_V2.read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        sc, fam = r["canonical_scene"], r["task_family"]
        if sc not in info:
            info[sc] = inst0_info(caps[sc]["gt"]["path"])
        i0 = info[sc]
        in_dt = sc in dt or room_of.get(sc) in dt_rooms
        reason = None
        if i0 and i0["present"]:
            L = i0["label"]
            qs = []
            for t in r.get("trace_turns", []):
                for blk in GEO_RE.findall(str(t.get("call") or "")):
                    for sub in blk.split(";"):
                        sub = sub.strip()
                        if sub:
                            c = json.loads(sub)
                            if c.get("op") == "locate":
                                qs.append((str(c["q"]).strip(), c.get("max_k")))
            if fam == "large_set_count_ge5":
                if any(q == L for q, _ in qs):
                    reason = "count_category_equals_instance0_label"
            elif fam == "multi_instance_disambig":
                tgt = qs[0][0] if qs else None
                m = re.search(r"frame (\d+)", r["prompt"])
                f = int(m.group(1)) if m else None
                if tgt == L and f is not None and i0["first_frame"] == f:
                    reason = "disambig_target_shares_label_and_first_frame_with_instance0"
                if any(q == L for q, _ in qs[1:]):
                    reason = "singleton_label_equals_instance0_label"
            elif fam not in ("camera_motion_forward", "camera_motion_reversed"):
                if any(q == L for q, _ in qs):
                    reason = "singleton_label_equals_instance0_label"
        cnt[(fam, "all")] += 1
        if reason:
            cnt[(fam, "affected_dt" if in_dt else "affected_outside_dt")] += 1
            rows_out.append({"row_id": r["row_id"], "family": fam, "scene": sc, "on_dev_twins": in_dt, "reason": reason,
                             "kept_family": fam in KEPT})
    with (out_dir / "dropped_instance0_rows.txt").open("w") as fh:
        fh.write("# row_id\tfamily\tscene\ton_dev_twins_or_sibling\treason  (kept E05 v2 families only; these rows are removed in r2)\n")
        for x in rows_out:
            if x["kept_family"]:
                fh.write(f"{x['row_id']}\t{x['family']}\t{x['scene']}\t{int(x['on_dev_twins'])}\t{x['reason']}\n")
    fams = sorted({f for f, _ in cnt})
    summary = {"per_family": {f: {"rows": cnt[(f, "all")], "affected_outside_dev_twins": cnt[(f, "affected_outside_dt")],
                                  "affected_on_dev_twins": cnt[(f, "affected_dt")]} for f in fams},
               "captures_with_instance0_present": sum(1 for v in info.values() if v and v["present"]),
               "captures": len(info)}
    tot = lambda key, kept=None: sum(v[key] for f, v in summary["per_family"].items() if kept is None or (f in KEPT) == kept)  # noqa: E731
    summary["all_e05_v2_affected"] = tot("affected_outside_dev_twins") + tot("affected_on_dev_twins")
    summary["all_e05_v2_affected_on_dev_twins"] = tot("affected_on_dev_twins")
    summary["kept_families_affected"] = tot("affected_outside_dev_twins", True) + tot("affected_on_dev_twins", True)
    summary["kept_families_affected_on_dev_twins"] = tot("affected_on_dev_twins", True)
    (out_dir / "instance0_audit.json").write_text(json.dumps(summary, indent=2) + "\n")
    (out_dir / "instance0_affected_all_families.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows_out))
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
