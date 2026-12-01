#!/usr/bin/env python3
"""Final draw (L1 sampling notice): water-filling equal quotas over fixed strata, sha256 order within strata.

Writes <out>/selected_<family>.txt (row ids in sha256 order) and <out>/draw_report.json (per-stratum
n_s, quota_s, distinct captures, completeness). A stratum that is not fully decided contributes only its
decided hash-order prefix; the draw is valid only if every such stratum still exceeds q (checked).
Chiral families: the pool is the kept E05 v2 rows outside dev_twins (taken first, hash order) + new rows.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from strata_v3n import CHIRAL_FAMILIES, strata_of, stratum, target_of, water_fill, water_level  # noqa: E402
from v3n_common import NEW_FAMILIES, sha256_hex  # noqa: E402

E05_V2 = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/e05_v2_all_verified.jsonl")
K1 = Path("/scratch/jjyeung/orch_n30/k1_ops3/work/manifest_v2/a40fbc19.json")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cands-dir", type=Path, required=True)
    ap.add_argument("--chiral-cands-dir", type=Path, required=True)
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--dev-twins", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--exclude-kept", type=Path, default=None, help="row ids (first column) of kept E05 v2 rows to drop")
    ap.add_argument("--no-new-verification", action="store_true",
                    help="r2: no further verification; undecided strata count their decided prefix only and any gap is a shortfall")
    args = ap.parse_args()
    excl = set()
    if args.exclude_kept:
        excl = {l.split("\t")[0].strip() for l in args.exclude_kept.read_text().splitlines() if l.strip() and not l.startswith("#")}
    args.out.mkdir(parents=True, exist_ok=True)
    dec = {}
    for l in (args.run_dir / "decisions.jsonl").read_text().splitlines():
        if l.strip():
            d = json.loads(l)
            dec[d["row_id"]] = d
    dt = sorted({ln.split("#", 1)[0].strip() for ln in args.dev_twins.read_text().splitlines()} - {""})
    room_of = {c["canonical"]: c["room"].replace("::", "/") for c in json.loads(K1.read_bytes())["captures"]}
    dt_rooms = {room_of[s] for s in dt if s in room_of}
    kept = defaultdict(list)
    for l in E05_V2.read_text().splitlines():
        if l.strip():
            r = json.loads(l)
            if r["row_id"] in excl:
                continue
            if r["task_family"] in CHIRAL_FAMILIES and not (r["canonical_scene"] in dt or room_of.get(r["canonical_scene"]) in dt_rooms):
                kept[r["task_family"]].append(r)
    report, ok = {}, True
    for fam in tuple(NEW_FAMILIES) + CHIRAL_FAMILIES:
        src = args.chiral_cands_dir if fam in CHIRAL_FAMILIES else args.cands_dir
        cands = [json.loads(l) for l in (src / f"cands_{fam}.jsonl").read_text().splitlines() if l.strip()]
        cands.sort(key=lambda r: r["row_hash"])
        order = list(strata_of(fam))
        pool = {s: [] for s in order}       # passing rows usable, in draw order
        complete = {s: True for s in order}
        kept_ids = set()
        for r in sorted(kept.get(fam, []), key=lambda r: sha256_hex(r["row_id"])):
            pool[stratum(fam, r)].append(r)
            kept_ids.add(r["row_id"])
        open_prefix = {s: True for s in order}
        for r in cands:
            s = stratum(fam, r)
            d = dec.get(r["row_id"])
            if d is None:
                open_prefix[s] = False
                complete[s] = False
                continue
            if d["verdict"] == "pass" and open_prefix[s]:
                pool[s].append(r)
        n = [len(pool[s]) for s in order]
        T = target_of(fam)
        quota = water_fill(n, T)
        if sum(n) <= T:
            q = None
            bad = [s for s in order if not complete[s]]
        else:
            q = water_level(n, T)
            bad = [s for s, ns in zip(order, n) if not complete[s] and ns < q + 1]
        if bad and not args.no_new_verification:
            ok = False
        sel = []
        table = []
        for s, x, ns in zip(order, quota, n):
            take = pool[s][:x]
            sel.extend(take)
            table.append({"stratum": s, "n_s": ns, "stratum_fully_decided": complete[s], "quota_s": x,
                          "kept_v2_taken": sum(1 for r in take if r["row_id"] in kept_ids),
                          "new_taken": sum(1 for r in take if r["row_id"] not in kept_ids),
                          "distinct_captures": len({r["canonical_scene"] for r in take})})
        ids = sorted((r["row_id"] for r in sel), key=sha256_hex)
        (args.out / f"selected_{fam}.txt").write_text("\n".join(ids) + "\n")
        report[fam] = {"target": T, "selected": len(ids), "shortfall": max(0, T - len(ids)), "q": q,
                       "strata": table, "undecided_strata_limiting": bad,
                       "kept_v2_pool_outside_dev_twins": len(kept.get(fam, []))}
    report["valid"] = ok
    (args.out / "draw_report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({f: (v if not isinstance(v, dict) else {k: v[k] for k in ("selected", "shortfall", "q", "undecided_strata_limiting")}) for f, v in report.items()}, indent=1))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
