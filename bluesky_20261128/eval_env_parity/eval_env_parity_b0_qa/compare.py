import json, sys
def rows(p):
    out = {}
    for l in open(p):
        d = json.loads(l)
        if "qid" in d and d.get("benchmark") in ("vsti450", "revsi999"): out[d["qid"]] = d
    return out
old, new = rows(sys.argv[1]), rows(sys.argv[2])
for bm in ("vsti450", "revsi999"):
    o = {k: v for k, v in old.items() if v["benchmark"] == bm}; n = {k: v for k, v in new.items() if v["benchmark"] == bm}
    if not n: print(bm, "no new rows"); continue
    common = sorted(set(o) & set(n))
    txt = [q for q in common if o[q]["pred_text"] != n[q]["pred_text"]]
    par = [q for q in common if o[q]["parsed"] != n[q]["parsed"]]
    sc = [q for q in common if o[q]["score"] != n[q]["score"]]
    mo = 100 * sum(o[q]["score"] for q in common) / len(common); mn = 100 * sum(n[q]["score"] for q in common) / len(common)
    print(f"{bm}: banked n={len(o)} new n={len(n)} common={len(common)} missing_new={len(set(o)-set(n))} extra_new={len(set(n)-set(o))}")
    print(f"  pred_text identical {len(common)-len(txt)}/{len(common)}; parsed differ {len(par)}; score differ {len(sc)}; micro mean score banked {mo:.2f} new {mn:.2f}")
    print(f"  truncated banked {sum(bool(o[q]['truncated']) for q in common)} new {sum(bool(n[q]['truncated']) for q in common)}; parse_none banked {sum(o[q]['parsed'] is None for q in common)} new {sum(n[q]['parsed'] is None for q in common)}")
    for q in txt:
        print(f"  DIFF {q} | banked {o[q]['pred_text']!r} (parsed {o[q]['parsed']}, score {o[q]['score']}) | new {n[q]['pred_text']!r} (parsed {n[q]['parsed']}, score {n[q]['score']})")
