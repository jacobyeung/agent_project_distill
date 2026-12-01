# Re-score banked per-question predictions (pred_text unchanged) with an eval_7bench_qa.py version's parser+scorer.
# usage: rescore_current_parser.py <eval_7bench_qa.py> <merged_preds.jsonl> <manifest.jsonl> [<manifest.jsonl> ...]
import json, sys, importlib.util
spec = importlib.util.spec_from_file_location("ev", sys.argv[1]); ev = importlib.util.module_from_spec(spec); sys.modules["ev"] = ev; spec.loader.exec_module(ev)
items = {}
for mf in sys.argv[3:]:
    for it in ev.load_items(mf): items[it.qid] = it
bms = {it.benchmark for it in items.values()}
rows, old_rows, changed = [], [], 0
for l in open(sys.argv[2]):
    d = json.loads(l)
    if "_header" in d or d["benchmark"] not in bms: continue
    it = items[d["qid"]]
    s, p = ev.score_prediction(it.answer_type, d["pred_text"], it.gold, it.options, it.label_set)
    if abs(s - float(d["score"])) > 1e-12: changed += 1
    rows.append({"qid": d["qid"], "benchmark": d["benchmark"], "category": d["category"], "score": s})
    old_rows.append({"qid": d["qid"], "benchmark": d["benchmark"], "category": d["category"], "score": float(d["score"])})
new, old = ev.aggregate(rows), ev.aggregate(old_rows)
print("rows", len(rows), "score_changed", changed)
for b in sorted(new): print(b, "banked_official", old[b]["official_pct"], "rescored_official", new[b]["official_pct"], "banked_micro", old[b]["micro_pct"], "rescored_micro", new[b]["micro_pct"])
