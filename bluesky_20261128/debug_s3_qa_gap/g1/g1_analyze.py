"""G1 read-out (lane debug_s3_qa_gap): Stage-2 parent vs sealed Stage-3 vs B0/B1 on the fixed slice.

Usage:
  python g1_analyze.py                      # reference values of NEW/B0/B1 on the slice (no S2 needed)
  python g1_analyze.py --s2-preds <merged_preds.jsonl>   # full read-out once G1 has run
Stored predictions and the official per-question `score` only; no answer is produced or graded here.
Decision rules D1-D3 are fixed in reports/debug_s3_qa_gap.md before G1 runs.
"""
import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
W = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
S2_SHA = "5529a5a3cf663e956210cb0927dbcc86b27595812e64df3537e83b9716f07385"
ARMS = {
    "NEW": [W / "logs/s3_v11_final_eval6/tar_x/out/merged_preds.jsonl"],
    "B0b": [W / "logs/b0_eval6_prefill_v1/receipts_tar/ex/out/merged_preds.jsonl"],
    "B0r": [W / "logs/eval_sameenv_b0_rest/results/tar_x/out/merged_preds.jsonl"],
    "B1b": [W / "logs/b1_m544_eval6/receipts_tar/out/merged_preds.jsonl"],
}


def load(paths):
    out, hdr = {}, None
    for p in paths:
        for l in Path(p).read_text().splitlines():
            if not l.strip():
                continue
            r = json.loads(l)
            if "_header" in r:
                hdr = r["_header"]
                continue
            out[r["qid"]] = r
    return out, hdr


def macro(rows):
    by = defaultdict(list)
    for r in rows:
        by[r["category"]].append(float(r["score"]))
    return 100.0 * float(np.mean([np.mean(v) for v in by.values()]))


def boot_diff(a_rows, b_rows, n=10000, seed=0):
    """Paired bootstrap of the macro difference (resample questions; same as the scoring receipt)."""
    rng = np.random.default_rng(seed)
    cats = sorted({r["category"] for r in a_rows})
    ci = np.array([cats.index(r["category"]) for r in a_rows])
    sa = np.array([float(r["score"]) for r in a_rows])
    sb = np.array([float(r["score"]) for r in b_rows])
    out = []
    for _ in range(n):
        idx = rng.integers(0, len(sa), len(sa))
        c = ci[idx]
        ma = np.mean([sa[idx][c == k].mean() for k in range(len(cats)) if (c == k).any()])
        mb = np.mean([sb[idx][c == k].mean() for k in range(len(cats)) if (c == k).any()])
        out.append(100.0 * (ma - mb))
    return float(np.percentile(out, 2.5)), float(np.percentile(out, 97.5))


def stats(arm_rows, qids_by_cat):
    s = {}
    cnt = [arm_rows[q].get("parsed") for q in qids_by_cat["object_counting"]]
    cnt = [c for c in cnt if isinstance(c, (int, float))]
    s["count_share_ge5"] = 100.0 * float(np.mean([c >= 5 for c in cnt])) if cnt else float("nan")
    s["count_mode"] = Counter(cnt).most_common(1)[0] if cnt else None
    room = [arm_rows[q].get("parsed") for q in qids_by_cat["room_size_estimation"]]
    room = [x for x in room if isinstance(x, (int, float))]
    s["room_median_m2"] = float(np.median(room)) if room else float("nan")
    size = [arm_rows[q].get("parsed") for q in qids_by_cat["object_size_estimation"]]
    size = [x for x in size if isinstance(x, (int, float))]
    s["size_share_lt30"] = 100.0 * float(np.mean([x < 30 for x in size])) if size else float("nan")
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--s2-preds", default=None)
    args = ap.parse_args()
    summ = json.loads((HERE / "slice_qids.json").read_text())
    vq, dq = summ["files"]["vsi5130"]["qids"], summ["files"]["dsi"]["qids"]
    arms = {a: load(p)[0] for a, p in ARMS.items()}
    if args.s2_preds:
        s2, hdr = load([args.s2_preds])
        assert hdr and hdr.get("bundle_sha256") == S2_SHA, f"S2 predictions are not from bundle {S2_SHA[:12]}: {hdr}"
        assert set(vq + dq) == set(s2), f"S2 item set != slice ({len(set(vq + dq) ^ set(s2))} differ)"
        arms = {"S2": s2, **arms}
    by_cat = defaultdict(list)
    for q in vq:
        by_cat[arms["NEW"][q]["category"]].append(q)
    lines = ["# G1 read-out: Stage-2 parent vs sealed Stage-3 on the fixed slice", ""]
    lines.append("Slice: vsi5130 1,330 items (fixed K per category, answer-blind sha256 order) + dsi 1,000 (full). "
                 "Slice macro = mean over the slice's categories of the official per-question score (not the official full-set number).")
    lines.append("")
    hdr_arms = list(arms)
    lines.append("| vsi5130 category | n | " + " | ".join(hdr_arms) + " |")
    lines.append("|---|---:|" + "---:|" * len(hdr_arms))
    for c in sorted(by_cat):
        qs = by_cat[c]
        lines.append(f"| {c} | {len(qs)} | " + " | ".join(f"{100 * np.mean([arms[a][q]['score'] for q in qs]):.1f}" for a in hdr_arms) + " |")
    lines.append(f"| **slice macro** | {len(vq)} | " + " | ".join(f"{macro([arms[a][q] for q in vq]):.2f}" for a in hdr_arms) + " |")
    lines.append(f"| **dsi official macro** | {len(dq)} | " + " | ".join(f"{macro([arms[a][q] for q in dq]):.2f}" for a in hdr_arms) + " |")
    lines.append("")
    lines.append("| answer statistic (vsi5130 slice) | " + " | ".join(hdr_arms) + " |")
    lines.append("|---|" + "---:|" * len(hdr_arms))
    st = {a: stats(arms[a], by_cat) for a in hdr_arms}
    lines.append("| counting answers >= 5 (%) | " + " | ".join(f"{st[a]['count_share_ge5']:.1f}" for a in hdr_arms) + " |")
    lines.append("| counting modal answer (value, n) | " + " | ".join(f"{st[a]['count_mode']}" for a in hdr_arms) + " |")
    lines.append("| room size median (m2) | " + " | ".join(f"{st[a]['room_median_m2']:.2f}" for a in hdr_arms) + " |")
    lines.append("| object size answers < 30 (%) | " + " | ".join(f"{st[a]['size_share_lt30']:.1f}" for a in hdr_arms) + " |")
    for b, qs in (("vsi5130 MC", [q for q in vq if arms["NEW"][q]["answer_type"] == "mcq"]), ("dsi", dq)):
        lines.append(f"| {b}: share of letter A (%) | " + " | ".join(
            f"{100 * np.mean([arms[a][q].get('parsed') == 'A' for q in qs]):.1f}" for a in hdr_arms) + " |")
    lines.append("")
    pairs = [("NEW", "B0b"), ("NEW", "B0r"), ("B0b", "B0r"), ("NEW", "B1b")]
    if "S2" in arms:
        pairs = [("S2", "NEW"), ("S2", "B0b"), ("S2", "B0r")] + pairs
    lines.append("| identical parsed answers (%) | vsi5130 slice | dsi |")
    lines.append("|---|---:|---:|")
    for x, y in pairs:
        def ag(qs):
            v = []
            for q in qs:
                px, py = arms[x][q].get("parsed"), arms[y][q].get("parsed")
                v.append(px is not None and py is not None and (abs(float(px) - float(py)) < 1e-9 if isinstance(px, (int, float)) and isinstance(py, (int, float)) else str(px) == str(py)))
            return 100.0 * float(np.mean(v))
        lines.append(f"| {x} = {y} | {ag(vq):.1f} | {ag(dq):.1f} |")
    if "S2" in arms:
        lines.append("")
        lines.append("Paired bootstrap 95% CI of macro differences (10,000 draws, seed 0):")
        for b, qs in (("vsi5130 slice", vq), ("dsi", dq)):
            for x, y in (("S2", "B0b"), ("S2", "B0r"), ("NEW", "S2")):
                lo, hi = boot_diff([arms[x][q] for q in qs], [arms[y][q] for q in qs])
                d = macro([arms[x][q] for q in qs]) - macro([arms[y][q] for q in qs])
                lines.append(f"- {b}: {x} - {y} = {d:+.2f} [{lo:+.2f}, {hi:+.2f}]")
    out = HERE / ("g1_readout.md" if "S2" in arms else "g1_reference_before_run.md")
    out.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
