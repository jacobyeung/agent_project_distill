#!/usr/bin/env python3
"""Write the verified pools for the numeric families (every candidate that passed the visual consensus).

pool_<family>.jsonl rows: the full candidate row (schema as mined) + `verify` (decision audit) + `exact_value`
(count, or longest calibrated OBB side in metres). Rows are in sha256(row_id) order. Also writes
pool_histograms.json with the natural histogram of each pool (our data only).
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import numpy as np

FAMS = ("count_natural", "object_size_natural")
SIZE_EDGES = [0, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 100]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cands-dir", type=Path, required=True)
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    dec = {}
    for l in (args.run_dir / "decisions.jsonl").read_text().splitlines():
        if l.strip():
            d = json.loads(l)
            dec[d["row_id"]] = d
    hist = {}
    for fam in FAMS:
        cands = [json.loads(l) for l in (args.cands_dir / f"cands_{fam}.jsonl").read_text().splitlines() if l.strip()]
        cands.sort(key=lambda r: r["row_hash"])
        n_pass = n_fail = n_undec = 0
        vals_all, vals_pass = [], []
        with (args.out_dir / f"pool_{fam}.jsonl").open("w", encoding="utf-8") as fh:
            for r in cands:
                v = int(r["gt_solver"]["exact_val"]) if fam == "count_natural" else float(r["gt_solver"]["raw_m"])
                vals_all.append(v)
                d = dec.get(r["row_id"])
                if d is None:
                    n_undec += 1
                    continue
                if d["verdict"] != "pass":
                    n_fail += 1
                    continue
                n_pass += 1
                vals_pass.append(v)
                fh.write(json.dumps({**r, "exact_value": v, "verify": d}, ensure_ascii=False) + "\n")

        def h(vals):
            if fam == "count_natural":
                c = Counter(min(x, 15) for x in vals)
                return {("15+" if k == 15 else str(k)): c[k] for k in sorted(c)}
            hh = np.histogram(vals, bins=SIZE_EDGES)[0]
            return {f"[{SIZE_EDGES[i]},{SIZE_EDGES[i+1]}) m": int(hh[i]) for i in range(len(hh))}

        hist[fam] = {"candidates": len(cands), "verified_pass": n_pass, "verified_fail": n_fail,
                     "undecided": n_undec, "histogram_candidates": h(vals_all), "histogram_verified_pool": h(vals_pass)}
        if fam == "count_natural" and vals_pass:
            hist[fam]["verified_share_eq1"] = round(sum(x == 1 for x in vals_pass) / len(vals_pass), 4)
            hist[fam]["verified_share_ge5"] = round(sum(x >= 5 for x in vals_pass) / len(vals_pass), 4)
            hist[fam]["verified_max"] = max(vals_pass)
        if fam == "object_size_natural" and vals_pass:
            hist[fam]["verified_share_lt_0.30m"] = round(sum(x < 0.30 for x in vals_pass) / len(vals_pass), 4)
            hist[fam]["verified_quantiles_m"] = {q: round(float(np.quantile(vals_pass, q)), 3) for q in (0.1, 0.25, 0.5, 0.75, 0.9)}
    (args.out_dir / "pool_histograms.json").write_text(json.dumps(hist, indent=2) + "\n")
    print(json.dumps(hist, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
