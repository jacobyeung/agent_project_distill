"""T4(iv) slot use: candidate's slot-shuffle drop vs v1.1's (design_s3_redo_v2.md 5.5 (iv), lines 395-398).

Rule (design 395): "v1.2's score drop under slot shuffling must be at least v1.1's drop - 2.0 pp."
The script's absolute shuffle_min_drop_pp (>= 10) is reported, not gated (design 397, section 10 item 5).
Both readings must come from the same 1,000-item subset file, the same shuffle seed and real bundles.

Usage: python3 -B -I slot_compare.py --candidate <slot_summary.json> --v11 <slot_summary.json> [--parent <slot_summary.json>]
                                     [--out slot_verdict.json]
Optional run-to-run check: --none-preds <preds_r0_dev_none.jsonl> --l3-preds <merged_preds.jsonl> compares the slot job's
unshuffled answers with the same checkpoint's R0-dev evaluation on the same 1,000 items (same weights, builder, views, decode).
"""
import argparse
import json
import math
from pathlib import Path

DROP_MARGIN_PP = 2.0      # design 395-396: candidate drop >= v1.1 drop - 2.0 pp
SUBSET_N = 1000           # design 395: fixed 1,000-item subset
SUBSET_SHA256 = "9c2a88dfd1fcfd169f42397d13117f954044f55e7647f04d3a04796dd2610a64"  # inputs/slot_subset_v1.jsonl (make_slot_subset.py)
SHUFFLE_SEED = 0
V11_SHA = "9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad"


def isnum(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def fnum(x, f="{:+.2f}"):
    return f.format(x) if isnum(x) else str(x)


def load(p):
    d = json.loads(Path(p).read_text())
    if d.get("kind") == "g3_gate_receipt":  # accept the raw receipt as well
        d = {"label": None, "job": None, "bundle_sha256": d["bundle_sha256"], "slot_shuffle_drop": d["gates"]["slot_shuffle_drop"],
             "inputs": d["inputs"], "thresholds": d["thresholds"], "model_source": d["model_source"]}
    return d


def rows(p):
    out = {}
    for l in Path(p).read_text().splitlines():
        if l.strip():
            r = json.loads(l)
            if "qid" in r and r.get("slot_intervention_mode", "none") == "none":
                out[r["qid"]] = r
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--v11", required=True)
    ap.add_argument("--parent", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--none-preds", default=None)
    ap.add_argument("--l3-preds", default=None)
    a = ap.parse_args()
    S = {k: load(p) for k, p in (("candidate", a.candidate), ("v11", a.v11), ("parent", a.parent)) if p}
    print("# T4(iv) slot use (design 395-398)\n")
    problems, notes = [], []
    for k, s in S.items():
        g = s["slot_shuffle_drop"]
        inp = s["inputs"]
        print(f"- {k}: label {s.get('label')} job {s.get('job')} bundle {str(s['bundle_sha256'])[:16]}... n={g.get('n')} "
              f"acc none {g.get('acc_none_pct')} shuffle {g.get('acc_shuffle_pct')} drop {g.get('drop_pp')} pp; "
              f"subset sha {str(inp.get('r0_dev_sha256'))[:16]}... seed {inp.get('shuffle_seed')} source {s.get('model_source')}")
        bad = []
        if g.get("n") != SUBSET_N or not all(isnum(g.get(k)) for k in ("drop_pp", "acc_none_pct", "acc_shuffle_pct")):
            bad.append(f"n={g.get('n')} drop={g.get('drop_pp')}")
        if s.get("model_source") != "bundle" or inp.get("shuffle_on") != "r0":
            bad.append(f"source={s.get('model_source')} shuffle_on={inp.get('shuffle_on')}")
        if inp.get("r0_dev_sha256") != SUBSET_SHA256 or inp.get("shuffle_seed") != SHUFFLE_SEED:
            bad.append(f"subset {inp.get('r0_dev_sha256')} seed {inp.get('shuffle_seed')} (expected {SUBSET_SHA256[:16]}... seed {SHUFFLE_SEED})")
        # the gated comparison is candidate vs v1.1; a parent discrepancy is reported, never gating
        (problems if k in ("candidate", "v11") else notes).extend(f"{k}: {b}" for b in bad)
    if S["v11"]["bundle_sha256"] != V11_SHA:
        problems.append(f"v11 summary is for bundle {S['v11']['bundle_sha256']}, not {V11_SHA}")
    dc, dv = S["candidate"]["slot_shuffle_drop"]["drop_pp"], S["v11"]["slot_shuffle_drop"]["drop_pp"]
    need = dv - DROP_MARGIN_PP if isnum(dv) else float("nan")
    ok = (not problems) and round(dc - need, 9) >= 0
    abs_min = S["candidate"]["thresholds"].get("shuffle_min_drop_pp")
    print(f"\nRule: candidate drop {fnum(dc, '{:+.4f}')} >= v1.1 drop {fnum(dv, '{:+.4f}')} - {DROP_MARGIN_PP} = {fnum(need, '{:+.4f}')} -> "
          f"{'INVALID' if problems else ('PASS' if ok else 'FAIL')}")
    print(f"Reported, not gated (design 397): absolute drop >= {abs_min} pp: "
          + ", ".join(f"{k} {fnum(s['slot_shuffle_drop'].get('drop_pp'))} "
                      f"({('meets' if s['slot_shuffle_drop']['drop_pp'] >= abs_min else 'misses') if isnum(s['slot_shuffle_drop'].get('drop_pp')) else 'n/a'})"
                      for k, s in S.items()))
    for k, s in S.items():
        print(f"  {k} drop by split: {s['slot_shuffle_drop'].get('drop_by_split_pp')}")
    if problems:
        print("PROBLEMS (verdict INVALID): " + "; ".join(problems))
    if notes:
        print("Notes (parent, not gating): " + "; ".join(notes))
    r2r = None
    if a.none_preds and a.l3_preds:
        g, l3 = rows(a.none_preds), rows(a.l3_preds)
        qs = sorted(g)
        same = sum(1 for q in qs if str(g[q]["pred_text"]).strip() == str(l3[q]["pred_text"]).strip())
        sg = 100.0 * sum(float(g[q]["score"]) for q in qs) / len(qs)
        sl = 100.0 * sum(float(l3[q]["score"]) for q in qs) / len(qs)
        r2r = {"n": len(qs), "identical_pred_text": same, "acc_slot_job_none": round(sg, 4), "acc_l3_eval": round(sl, 4)}
        print(f"\nRun-to-run (same weights): slot job unshuffled vs R0-dev eval on the same {len(qs)} items: "
              f"identical answers {same}/{len(qs)}; item mean {sg:.2f} vs {sl:.2f} ({sg - sl:+.2f})")
    verdict = "INVALID" if problems else ("PASS" if ok else "FAIL")
    print(f"\nT4(iv): {verdict}")
    res = {"kind": "gate_v2_slot_verdict", "verdict": verdict, "candidate_drop_pp": dc, "v11_drop_pp": dv, "required_min_pp": need,
           "candidate_bundle_sha256": S["candidate"]["bundle_sha256"], "v11_bundle_sha256": S["v11"]["bundle_sha256"],
           "parent_bundle_sha256": S["parent"]["bundle_sha256"] if "parent" in S else None,
           "parent_drop_pp": S["parent"]["slot_shuffle_drop"].get("drop_pp") if "parent" in S else None, "notes": notes,
           "absolute_min_drop_pp_reported": abs_min, "problems": problems, "run_to_run": r2r,
           "inputs": {"candidate": a.candidate, "v11": a.v11, "parent": a.parent}}
    if a.out:
        Path(a.out).write_text(json.dumps(res, indent=2) + "\n")
        print(f"verdict written to {a.out}")


if __name__ == "__main__":
    main()
