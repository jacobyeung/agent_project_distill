"""L3 read-out: R0-dev reference table, T3 health statistics, and the F1 format control.

Usage (readout.sh calls it): python3 -B -I readout.py <results_root> <slice_qids.json> <b1_free_banked_preds> <b1_free_rebuilt_preds>
Reads stored predictions and the official per-question `score` of eval_7bench_qa.py only. It produces and grades
no answer. Rules (design_s3_redo.md, fixed before any result):
  T3 (reference = B0's R0-dev predictions):
    (a) share of counting answers >= 5  <= max(2 x B0's share, 25%)
    (b) share of letter A among lettered answers <= B0's share + 10 points
    (c) median room-size answer within 0.5-2 x B0's median
    (d) share of object-size answers < 30 (asked in cm) <= max(2 x B0's share, 15%)
  F1: B1 prefill vs B1 free-form, macro, on the G1 slice (vsi5130 slice and dsi) and on R0-dev.
    within +-1.5 on both sets -> protocol does not matter (print B1's registered free-form numbers);
    prefill higher by > 1.5 on either set -> rerun B1's six benchmarks under prefill, print the better protocol;
    otherwise (lower) -> keep free-form.
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT, SLICE, B1_BANKED, B1_REBUILT = (Path(a) for a in sys.argv[1:5])
R0_ARMS = ["b0_prefill32", "v11_9d0dbf45", "s2parent_5529a5a3", "b1_free256", "b1_prefill32"]
EXPECT = {  # (receipt key, expected value)
    "b0_prefill32": ("model_identity_sha256", "017d6fcd99c21be1711b2e8a2136e2d9def97fd935553ec346660f7977ed7aa4"),
    "v11_9d0dbf45": ("bundle_sha256", "9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad"),
    "s2parent_5529a5a3": ("bundle_sha256", "5529a5a3cf663e956210cb0927dbcc86b27595812e64df3537e83b9716f07385"),
    "b1_free256": ("model_identity_sha256", "8f8d059a42e526f53ea656163fc799e7c6d71f6de92bb297e537b3afb84b3ea2"),
    "b1_prefill32": ("model_identity_sha256", "8f8d059a42e526f53ea656163fc799e7c6d71f6de92bb297e537b3afb84b3ea2"),
    "f1_b1_prefill_slice": ("model_identity_sha256", "8f8d059a42e526f53ea656163fc799e7c6d71f6de92bb297e537b3afb84b3ea2"),
}
LETTERS = {"A", "B", "C", "D", "E", "F"}


def load_preds(p):
    out = {}
    for line in Path(p).read_text().splitlines():
        if line.strip():
            r = json.loads(line)
            if "qid" in r:
                out[r["qid"]] = r
    return out


def macro(rows):
    by = defaultdict(list)
    for r in rows:
        by[r["category"]].append(float(r["score"]))
    return 100.0 * sum(sum(v) / len(v) for v in by.values()) / len(by) if by else float("nan")


def num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def health(rows):
    cnt = [num(r.get("parsed")) for r in rows if r["category"] == "object_counting"]
    cnt = [c for c in cnt if c is not None]
    let = [r.get("parsed") for r in rows if r["answer_type"] == "mcq"]
    let = [x for x in let if isinstance(x, str) and x in LETTERS]
    room = [num(r.get("parsed")) for r in rows if r["category"] == "room_size_estimation"]
    room = [x for x in room if x is not None]
    size = [num(r.get("parsed")) for r in rows if r["category"] == "object_size_estimation" and r.get("_cm")]
    size = [x for x in size if x is not None]
    pct = lambda xs, f: 100.0 * sum(map(f, xs)) / len(xs) if xs else float("nan")
    return {"count_ge5": pct(cnt, lambda c: c >= 5), "n_count": len(cnt),
            "letter_A": pct(let, lambda x: x == "A"), "n_letter": len(let),
            "room_median": statistics.median(room) if room else float("nan"), "n_room": len(room),
            "size_lt30": pct(size, lambda x: x < 30), "n_size": len(size)}


def arm_files(arm):
    d = ROOT / arm
    rec = d / "merged_receipt.json"
    preds = d / "x" / "out" / "merged_preds.jsonl"
    if not rec.exists() or not preds.exists():
        return None, None
    return json.loads(rec.read_text()), load_preds(preds)


print("# L3 read-out (R0-dev references and F1)\n")
res = {}
for arm in R0_ARMS:
    rec, preds = arm_files(arm)
    if rec is None:
        print(f"- {arm}: NO RESULTS YET under {ROOT / arm}")
        continue
    key, want = EXPECT[arm]
    ok = rec.get(key) == want
    oh = rec.get("output_health", {})
    rows = [r for r in preds.values() if r.get("benchmark") == "r0_dev"]
    res[arm] = {"rec": rec, "rows": rows, "preds": preds}
    print(f"- {arm}: {key}={str(rec.get(key))[:16]}... {'OK' if ok else 'MISMATCH (expected ' + want[:16] + ')'}; "
          f"n={len(rows)} (expected 2169); truncated={oh.get('truncated_count')} unparsed={oh.get('parse_none_count')}; "
          f"official={rec['tables']['r0_dev']['official_pct']:.2f} recomputed_macro={macro(rows):.2f}; "
          f"max_new_tokens={rec.get('hf_generation', {}).get('max_new_tokens', 'bundle')} "
          f"prefill={rec.get('hf_generation', {}).get('hf_prefill_answer', '-')}")

# object-size questions asked in centimetres (T3(d)); the manifest carries the question text
man = ROOT / "r0_dev.jsonl"
cm = set()
if man.exists():
    for line in man.read_text().splitlines():
        r = json.loads(line)
        if r["category"] == "object_size_estimation" and "centimeter" in r["question"].lower():
            cm.add(r["qid"])
for a in res:
    for r in res[a]["rows"]:
        r["_cm"] = r["qid"] in cm
print(f"\nObject-size questions asked in cm (from r0_dev.jsonl): {len(cm)}")

if res:
    cats = sorted({r["category"] for a in res for r in res[a]["rows"]})
    arms = list(res)
    print("\n## R0-dev score (official = macro over categories)\n")
    print("| category | n | " + " | ".join(arms) + " |")
    print("|---|---:|" + "---:|" * len(arms))
    for c in cats:
        n = len([r for r in res[arms[0]]["rows"] if r["category"] == c])
        vals = []
        for a in arms:
            s = [float(r["score"]) for r in res[a]["rows"] if r["category"] == c]
            vals.append(f"{100 * sum(s) / len(s):.1f}" if s else "-")
        print(f"| {c} | {n} | " + " | ".join(vals) + " |")
    print("| **macro (official)** | | " + " | ".join(f"{res[a]['rec']['tables']['r0_dev']['official_pct']:.2f}" for a in arms) + " |")
    print("| truncated | | " + " | ".join(str(res[a]['rec']['output_health'].get('truncated_count')) for a in arms) + " |")
    print("| unparsed | | " + " | ".join(str(res[a]['rec']['output_health'].get('parse_none_count')) for a in arms) + " |")

    print("\n## T3 health statistics on R0-dev predictions\n")
    H = {a: health(res[a]["rows"]) for a in arms}
    print("| statistic | " + " | ".join(arms) + " |")
    print("|---|" + "---:|" * len(arms))
    print("| (a) counting answers >= 5 (%) | " + " | ".join(f"{H[a]['count_ge5']:.1f} (n={H[a]['n_count']})" for a in arms) + " |")
    print("| (b) letter A among lettered answers (%) | " + " | ".join(f"{H[a]['letter_A']:.1f} (n={H[a]['n_letter']})" for a in arms) + " |")
    print("| (c) median room-size answer (m2) | " + " | ".join(f"{H[a]['room_median']:.2f} (n={H[a]['n_room']})" for a in arms) + " |")
    print("| (d) object-size answers < 30 cm (%) | " + " | ".join(f"{H[a]['size_lt30']:.1f} (n={H[a]['n_size']})" for a in arms) + " |")
    if "b0_prefill32" in H:
        b = H["b0_prefill32"]
        lim = {"a": max(2 * b["count_ge5"], 25.0), "b": b["letter_A"] + 10.0,
               "c": (0.5 * b["room_median"], 2.0 * b["room_median"]), "d": max(2 * b["size_lt30"], 15.0)}
        print(f"\nT3 limits from B0: (a) <= {lim['a']:.1f}%; (b) <= {lim['b']:.1f}%; (c) {lim['c'][0]:.2f}-{lim['c'][1]:.2f} m2; (d) <= {lim['d']:.1f}%")
        for a in arms:
            h = H[a]
            v = {"a": h["count_ge5"] <= lim["a"], "b": h["letter_A"] <= lim["b"],
                 "c": lim["c"][0] <= h["room_median"] <= lim["c"][1], "d": h["size_lt30"] <= lim["d"]}
            print(f"- {a}: " + " ".join(f"({k}) {'pass' if v[k] else 'FAIL'}" for k in "abcd")
                  + f" -> T3 {'PASS' if all(v.values()) else 'FAIL'} (informational for references)")
    else:
        print("\nT3 limits need B0's R0-dev predictions (b0_prefill32 has no results yet).")

# ---------------- F1 ----------------
print("\n## F1: B1 prefill (B0 protocol) vs B1 free-form\n")
sl = json.loads(SLICE.read_text())
vq, dq = sl["files"]["vsi5130"]["qids"], sl["files"]["dsi"]["qids"]
rec, f1 = arm_files("f1_b1_prefill_slice")
deltas = {}
if rec is None:
    print(f"- f1_b1_prefill_slice: NO RESULTS YET under {ROOT / 'f1_b1_prefill_slice'}")
else:
    key, want = EXPECT["f1_b1_prefill_slice"]
    oh = rec.get("output_health", {})
    print(f"- F1 run: {key} {'OK' if rec.get(key) == want else 'MISMATCH'}; n={len(f1)} (expected {len(vq) + len(dq)}); "
          f"truncated={oh.get('truncated_count')} unparsed={oh.get('parse_none_count')}; "
          f"prefill={rec.get('hf_generation', {}).get('hf_prefill_answer')} max_new_tokens={rec.get('hf_generation', {}).get('max_new_tokens')}")
    missing = set(vq + dq) - set(f1)
    if missing:
        print(f"  WARNING: {len(missing)} slice qids missing from the F1 predictions")
    for label, path in (("B1 free-form rebuilt env (job 178017)", B1_REBUILT), ("B1 free-form banked (job 177412)", B1_BANKED)):
        if not path.exists():
            print(f"- {label}: predictions not found at {path}")
            continue
        ref = load_preds(path)
        for bm, qs in (("vsi5130 slice", vq), ("dsi", dq)):
            qs = [q for q in qs if q in f1 and q in ref]
            p, f = macro([f1[q] for q in qs]), macro([ref[q] for q in qs])
            print(f"- {bm} (n={len(qs)}): prefill {p:.2f} vs {label} {f:.2f}: {p - f:+.2f}")
            if "rebuilt" in label:
                deltas[bm] = p - f
if "b1_free256" in res and "b1_prefill32" in res:
    p = res["b1_prefill32"]["rec"]["tables"]["r0_dev"]["official_pct"]
    f = res["b1_free256"]["rec"]["tables"]["r0_dev"]["official_pct"]
    deltas["R0-dev"] = p - f
    print(f"- R0-dev: b1_prefill32 {p:.2f} vs b1_free256 {f:.2f}: {p - f:+.2f}")
need = {"vsi5130 slice", "dsi", "R0-dev"}
if need <= set(deltas):
    slice_d = [deltas["vsi5130 slice"], deltas["dsi"]]
    if any(d > 1.5 for d in deltas.values()):
        verdict = "prefill higher by > 1.5 on at least one set -> rerun B1's six benchmarks under prefill; print B1's better protocol"
    elif all(abs(d) <= 1.5 for d in deltas.values()):
        verdict = "within +-1.5 on all sets -> protocol does not matter; print B1's registered free-form numbers"
    else:
        verdict = "prefill lower (and nowhere higher by > 1.5) -> keep free-form"
    print(f"\nF1 deltas (prefill - free-form, rebuilt env): " + ", ".join(f"{k} {v:+.2f}" for k, v in deltas.items()))
    print(f"F1 VERDICT: {verdict}")
    print("Note: the design names two sets (the G1 slice and R0-dev); the slice is read here as vsi5130 slice and dsi separately.")
else:
    print(f"\nF1 VERDICT: pending (have {sorted(deltas)}; need {sorted(need)})")
