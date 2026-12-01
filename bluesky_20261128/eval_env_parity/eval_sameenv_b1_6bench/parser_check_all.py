import json, sys, importlib.util
def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path); m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m; spec.loader.exec_module(m); return m
prev = load(sys.argv[1], "ev_prev"); cur = load(sys.argv[2], "ev_cur")
n = diff = 0; ex = []; byb = {}
for l in open(sys.argv[3]):
    d = json.loads(l)
    if "_header" in d: continue
    n += 1
    a, b = prev._answer_segment(d["pred_text"]), cur._answer_segment(d["pred_text"])
    if a != b:
        diff += 1; byb[d["benchmark"]] = byb.get(d["benchmark"], 0) + 1; ex.append((d["qid"], d["pred_text"][:120], a[:60], b[:60]))
print("items", n, "answer_segment differs", diff, byb); [print(e) for e in ex[:15]]
