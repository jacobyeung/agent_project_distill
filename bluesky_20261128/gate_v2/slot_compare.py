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
from pathlib import Path

DROP_MARGIN_PP = 2.0      # design 395-396: candidate drop >= v1.1 drop - 2.0 pp
SUBSET_N = 1000           # design 395: fixed 1,000-item subset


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
    problems = []
    sub = {k: s["inputs"]["r0_dev_sha256"] for k, s in S.items()}
    seed = {k: s["inputs"]["shuffle_seed"] for k, s in S.items()}
    for k, s in S.items():
        g = s["slot_shuffle_drop"]
        print(f"- {k}: label {s.get('label')} job {s.get('job')} bundle {str(s['bundle_sha256'])[:16]}... n={g.get('n')} "
              f"acc none {g.get('acc_none_pct')} shuffle {g.get('acc_shuffle_pct')} drop {g.get('drop_pp')} pp; "
              f"subset sha {sub[k][:16]}... seed {seed[k]} source {s.get('model_source')}")
        if g.get("n") != SUBSET_N or s.get("model_source") != "bundle" or s["inputs"].get("shuffle_on") != "r0":
            problems.append(f"{k}: n={g.get('n')} source={s.get('model_source')} shuffle_on={s['inputs'].get('shuffle_on')}")
    if len(set(sub.values())) != 1 or len(set(seed.values())) != 1:
        problems.append(f"readings differ in subset or seed: {sub} {seed}")
    dc, dv = S["candidate"]["slot_shuffle_drop"]["drop_pp"], S["v11"]["slot_shuffle_drop"]["drop_pp"]
    need = dv - DROP_MARGIN_PP
    ok = (not problems) and dc >= need - 1e-9
    abs_min = S["candidate"]["thresholds"].get("shuffle_min_drop_pp")
    print(f"\nRule: candidate drop {dc:+.4f} >= v1.1 drop {dv:+.4f} - {DROP_MARGIN_PP} = {need:+.4f} -> {'PASS' if ok else 'FAIL'}")
    print(f"Reported, not gated (design 397): absolute drop >= {abs_min} pp: "
          + ", ".join(f"{k} {s['slot_shuffle_drop']['drop_pp']:+.2f} ({'meets' if s['slot_shuffle_drop']['drop_pp'] >= abs_min else 'misses'})"
                      for k, s in S.items()))
    for k, s in S.items():
        print(f"  {k} drop by split: {s['slot_shuffle_drop'].get('drop_by_split_pp')}")
    if problems:
        print("PROBLEMS: " + "; ".join(problems))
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
    verdict = "PASS" if ok else "FAIL"
    print(f"\nT4(iv): {verdict}")
    res = {"kind": "gate_v2_slot_verdict", "verdict": verdict, "candidate_drop_pp": dc, "v11_drop_pp": dv, "required_min_pp": need,
           "absolute_min_drop_pp_reported": abs_min, "problems": problems, "run_to_run": r2r,
           "inputs": {"candidate": a.candidate, "v11": a.v11, "parent": a.parent}}
    if a.out:
        Path(a.out).write_text(json.dumps(res, indent=2) + "\n")
        print(f"verdict written to {a.out}")


if __name__ == "__main__":
    main()
