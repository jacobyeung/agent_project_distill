"""Does the walked distance at the first p_stop >= tau crossing track each episode's ground-truth path length?
Usage: python -I -B stop_length_cue.py <train10pct_summary prefix> <episodes.jsonl> [tau]"""
import json, sys
import numpy as np
pre, epf = sys.argv[1], sys.argv[2]; tau = float(sys.argv[3]) if len(sys.argv) > 3 else 0.5
meta = json.load(open(pre + ".json")); z = np.load(pre + ".npz"); P, off = z["positions"].astype(float), z["offsets"]
Lgt = {str(m["episode_id"]): float(np.linalg.norm(np.diff(P[off[i]:off[i+1]], axis=0), axis=1).sum()) for i, m in enumerate(meta["episodes"])}
nw = {str(m["episode_id"]): len(m["instruction"].split()) for m in meta["episodes"]}
rows = [json.loads(l) for l in open(epf) if l.strip()]
xs, ys, ws = [], [], []
for r in rows:
    tr = r["stop_trace"]; k = next((i for i, t in enumerate(tr) if t[1] >= tau), None)
    if k is None: continue
    xs.append(Lgt[str(r["episode_id"])]); ys.append(tr[k][4]); ws.append(nw[str(r["episode_id"])])
xs, ys, ws = map(np.asarray, (xs, ys, ws))
rk = lambda a: np.argsort(np.argsort(a))
print(f"tau={tau}: stops {len(xs)}; walked at stop median {np.median(ys):.1f} m (IQR {np.percentile(ys,25):.1f}-{np.percentile(ys,75):.1f}); GT length median {np.median(xs):.1f} m")
if len(xs) > 4:
    print(f"Spearman(walked at stop, GT length) = {np.corrcoef(rk(ys), rk(xs))[0,1]:.3f}; Spearman(walked at stop, instruction words) = {np.corrcoef(rk(ys), rk(ws))[0,1]:.3f}; Spearman(GT length, words) = {np.corrcoef(rk(xs), rk(ws))[0,1]:.3f}")
