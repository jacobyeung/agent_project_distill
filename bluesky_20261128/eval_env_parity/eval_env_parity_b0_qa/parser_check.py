import json, sys, importlib.util
def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path); m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m; spec.loader.exec_module(m); return m
prev = load(sys.argv[1], "ev_prev"); cur = load(sys.argv[2], "ev_cur")
n = diff = 0; ex = []
for l in open(sys.argv[3]):
    d = json.loads(l)
    if d.get("benchmark") not in ("vsti450", "revsi999"): continue
    n += 1
    a, b = prev._answer_segment(d["pred_text"]), cur._answer_segment(d["pred_text"])
    if a != b: diff += 1; ex.append((d["qid"], d["pred_text"], a, b))
print("items", n, "answer_segment differs", diff); [print(e) for e in ex[:20]]
