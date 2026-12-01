# Per-question and per-benchmark comparison of banked B1 (job 177412) against the rebuilt-env B1 run.
# usage: compare6.py <banked merged_preds.jsonl> <new merged_preds.jsonl> <banked merged_receipt.json> <new merged_receipt.json>
import json, sys
BMS = ("vsi5130", "revsi999", "vsti450", "dsi", "egoexo4d_2ab", "dev_twins")
def rows(p):
    out = {}
    for l in open(p):
        d = json.loads(l)
        if "qid" in d: out[d["qid"]] = d
    return out
old, new = rows(sys.argv[1]), rows(sys.argv[2])
ro, rn = json.load(open(sys.argv[3])), json.load(open(sys.argv[4]))
print("identity banked", ro["model_identity_sha256"], "new", rn["model_identity_sha256"], "equal", ro["model_identity_sha256"] == rn["model_identity_sha256"])
print("item_set banked", ro["full_item_set_sha256"][:16], "new", rn["full_item_set_sha256"][:16], "equal", ro["full_item_set_sha256"] == rn["full_item_set_sha256"])
print("hf_generation equal (ignoring keys only in new):", all(rn["hf_generation"].get(k) == v for k, v in ro["hf_generation"].items()), "new-only keys:", sorted(set(rn["hf_generation"]) - set(ro["hf_generation"])))
print(f"{'benchmark':14s} {'banked':>8s} {'new':>8s} {'change':>7s} {'max(b,new)':>10s}  n  text_same  score_diff  trunc_b/n  none_b/n")
for bm in BMS:
    o = {k: v for k, v in old.items() if v["benchmark"] == bm}; n = {k: v for k, v in new.items() if v["benchmark"] == bm}
    c = sorted(set(o) & set(n))
    bo, bn = ro["tables"][bm]["official_pct"], rn["tables"].get(bm, {}).get("official_pct")
    same = sum(o[q]["pred_text"] == n[q]["pred_text"] for q in c); sd = sum(o[q]["score"] != n[q]["score"] for q in c)
    print(f"{bm:14s} {bo:8.2f} {bn:8.2f} {bn-bo:+7.2f} {max(bo,bn):10.2f}  {len(c)}/{len(o)}  {same}  {sd}  "
          f"{sum(bool(o[q].get('truncated')) for q in c)}/{sum(bool(n[q].get('truncated')) for q in c)}  "
          f"{sum(o[q]['parsed'] is None for q in c)}/{sum(n[q]['parsed'] is None for q in c)}")
