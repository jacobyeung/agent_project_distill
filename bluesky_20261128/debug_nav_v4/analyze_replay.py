"""Compare the four input paths of the ground-truth replay (job R1) frame by frame.

A = training validation code path on shard frames (debug_trainpath.jsonl, variant val_b4)
B = shard frames through the evaluator's worker (act_step_cached)
C = native 256 px Habitat render through the evaluator's worker (the closed-loop input path)
D = Habitat 512 px -> training resize + JPEG -> worker
plus the ablations (base_ep, instr_swap, recent4, cur1) and a progress-only baseline.
Usage: python -I -B analyze_replay.py <replay_dir with debug_trainpath.jsonl + debug_replay_frames.jsonl> <train10pct_summary prefix>
"""
import json
import math
import sys
from collections import defaultdict

import numpy as np

rdir, pre = sys.argv[1], sys.argv[2]


def auroc(s, l):
    s = np.asarray(s, float); l = np.asarray(l, bool)
    npos, nneg = int(l.sum()), int((~l).sum())
    if npos == 0 or nneg == 0:
        return float("nan")
    o = np.argsort(s, kind="mergesort"); ss = s[o]; r = np.empty(len(s)); i = 0
    while i < len(s):
        j = i
        while j + 1 < len(s) and ss[j + 1] == ss[i]:
            j += 1
        r[o[i:j + 1]] = 0.5 * (i + j) + 1; i = j + 1
    return (r[l].sum() - npos * (npos + 1) / 2) / (npos * nneg)


def logit(p):
    p = min(max(float(p), 1e-7), 1 - 1e-7)
    return math.log(p / (1 - p))


tp = [json.loads(l) for l in open(f"{rdir}/debug_trainpath.jsonl")]
fr = [json.loads(l) for l in open(f"{rdir}/debug_replay_frames.jsonl")]
labels = {}
for r in tp:
    if r["variant"] == "val_b4":
        labels[(r["episode_id"], r["step"])] = (r["action_gt"], r["rem_dist_m"], r["rem_valid"], r["stop_target"])
paths = defaultdict(dict)
for r in tp:
    k = (r["episode_id"], r["step"])
    ml = np.asarray(r["move_logits"], float)
    ml = ml - np.log(np.exp(ml - ml.max()).sum()) - ml.max()
    paths["A_" + r["variant"]][k] = {"sl": r["stop_logit"], "p": r["p_stop"], "mv": int(np.argmax(ml)) + 1, "mls": ml,
                                     "rem": r["pred_rem_m"]}
for r in fr:
    k = (r["episode_id"], r["step"])
    al = np.asarray(r["action_logits"], float)
    p = float(r["stop_prob"])
    mls = al[1:] - math.log(max(1 - p, 1e-12))
    rec = {"sl": logit(p), "p": p, "mv": int(np.argmax(al[1:])) + 1, "mls": mls, "rem": r["pred_rem_m"]}
    for key in ("mad", "psnr", "pos_err_m", "dist_m", "mean_rgb", "mean_rgb_ref"):
        if key in r:
            rec[key] = r[key]
    paths[r["path"]][k] = rec
print("records per path:", {k: len(v) for k, v in paths.items()}, "labelled frames:", len(labels))


def metrics(name, d, keys=None):
    ks = [k for k in (keys if keys is not None else d.keys()) if k in labels and k in d]
    if not ks:
        return None
    ag = np.array([labels[k][0] for k in ks]); rem = np.array([labels[k][1] for k in ks])
    rv = np.array([labels[k][2] for k in ks]) > 0.5
    p = np.array([d[k]["p"] for k in ks]); mv = np.array([d[k]["mv"] for k in ks])
    pr = np.array([d[k]["rem"] if d[k]["rem"] is not None else np.nan for k in ks])
    term = ag == 0; near = rv & (rem <= 1.0)
    out = {"n": len(ks), "n_term": int(term.sum()), "n_near1m": int(near.sum()),
           "term_auroc": auroc(p, term), "near1m_auroc": auroc(p[rv], near[rv]),
           "rem_mae_m": float(np.nanmean(np.abs(pr[rv] - rem[rv]))),
           "rem_spearman": float(np.corrcoef(np.argsort(np.argsort(pr[rv])), np.argsort(np.argsort(rem[rv])))[0, 1]),
           "move3_acc": float(np.mean(mv[ag != 0] == ag[ag != 0])),
           "p50_term": float(np.median(p[term])) if term.any() else float("nan"),
           "p50_nonterm": float(np.median(p[~term])), "share_term_ge05": float(np.mean(p[term] >= 0.5)) if term.any() else float("nan")}
    print(f"{name:16s} n={out['n']:5d} term={out['n_term']:3d} near={out['n_near1m']:4d} | termAUC={out['term_auroc']:.3f} "
          f"near1mAUC={out['near1m_auroc']:.3f} remMAE={out['rem_mae_m']:.2f} remRho={out['rem_spearman']:.3f} "
          f"move3={out['move3_acc']:.3f} | p50 term={out['p50_term']:.3f} nonterm={out['p50_nonterm']:.3f} term>=.5={out['share_term_ge05']:.2f}")
    return out


print("\n== 1. Per-path open-loop metrics on ground-truth trajectories (reference best_val step 750: termAUC 0.885 near1mAUC 0.901 remMAE 2.04 move3 0.748) ==")
res = {}
for name in ("A_val_b4", "B", "C", "D"):
    if paths.get(name):
        res[name] = metrics(name, paths[name])
common = set(paths.get("B", {})) & set(paths.get("D", {})) & set(paths.get("C", {})) & set(paths.get("A_val_b4", {}))
if common:
    print(f"-- same frames only (episodes with B and D: {len({k[0] for k in common})}, frames {len(common)}) --")
    for name in ("A_val_b4", "B", "C", "D"):
        metrics(name + "@BDsub", paths[name], sorted(common))


def paired(a, b):
    ks = sorted(set(paths[a]) & set(paths[b]))
    if not ks:
        return
    dsl = np.array([paths[b][k]["sl"] - paths[a][k]["sl"] for k in ks])
    drem = np.array([(paths[b][k]["rem"] or 0) - (paths[a][k]["rem"] or 0) for k in ks])
    agree = np.mean([paths[b][k]["mv"] == paths[a][k]["mv"] for k in ks])
    dml = np.array([np.max(np.abs(paths[b][k]["mls"] - paths[a][k]["mls"])) for k in ks])
    print(f"{b} vs {a}: n={len(ks)} |d stop_logit| median {np.median(np.abs(dsl)):.3f} p90 {np.percentile(np.abs(dsl),90):.3f} "
          f"mean signed {dsl.mean():+.3f} | |d rem| median {np.median(np.abs(drem)):.2f} m | move argmax agree {agree:.3f} | "
          f"max|d move logp| median {np.median(dml):.3f}")


print("\n== 2. Frame-wise differences (same frames) ==")
for a, b in (("A_val_b4", "B"), ("A_val_b4", "C"), ("A_val_b4", "D"), ("B", "C"), ("B", "D"), ("D", "C")):
    if paths.get(a) and paths.get(b):
        paired(a, b)

print("\n== 3. Pixels: rendered frame vs training shard frame ==")
for name in ("C", "D"):
    if paths.get(name):
        v = [x for x in paths[name].values() if "psnr" in x]
        if v:
            print(f"{name}: MAD median {np.median([x['mad'] for x in v]):.2f} (p90 {np.percentile([x['mad'] for x in v],90):.2f}) "
                  f"PSNR median {np.median([x['psnr'] for x in v]):.1f} dB; mean RGB frame {np.mean([x['mean_rgb'] for x in v],0).round(1)} "
                  f"vs shard {np.mean([x['mean_rgb_ref'] for x in v],0).round(1)}; pos err max {max(x.get('pos_err_m',0) for x in v):.4f} m")

print("\n== 4. Ablations (training path, no padding, same frame subset) ==")
for v in ("A_base_ep", "A_instr_swap", "A_recent4", "A_cur1"):
    if paths.get(v):
        metrics(v, paths[v], sorted(set(paths["A_base_ep"]) & set(paths[v])) if paths.get("A_base_ep") else None)
if paths.get("A_base_ep") and paths.get("A_instr_swap"):
    ks = sorted(set(paths["A_base_ep"]) & set(paths["A_instr_swap"]))
    term = [k for k in ks if labels[k][0] == 0]
    d = np.array([paths["A_instr_swap"][k]["sl"] - paths["A_base_ep"][k]["sl"] for k in ks])
    dt = np.array([paths["A_instr_swap"][k]["sl"] - paths["A_base_ep"][k]["sl"] for k in term])
    print(f"instr_swap - base: d stop_logit all frames median {np.median(d):+.3f} (|d| median {np.median(np.abs(d)):.3f}); "
          f"terminal frames median {np.median(dt):+.3f}; move agree "
          f"{np.mean([paths['A_instr_swap'][k]['mv']==paths['A_base_ep'][k]['mv'] for k in ks]):.3f}")

print("\n== 5. Progress-only baselines on the same 84 ground-truth trajectories ==")
meta = json.load(open(pre + ".json")); z = np.load(pre + ".npz")
P, off = z["positions"].astype(float), z["offsets"]
trav = {}
for i, m in enumerate(meta["episodes"]):
    p = P[off[i]:off[i + 1]]
    t = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))])
    for s in range(len(t)):
        trav[(str(m["episode_id"]), s)] = t[s]
ks = [k for k in labels if k in trav]
ag = np.array([labels[k][0] for k in ks]); rem = np.array([labels[k][1] for k in ks]); tr = np.array([trav[k] for k in ks])
st = np.array([k[1] for k in ks])
print(f"travelled distance: termAUC {auroc(tr, ag==0):.3f} near1mAUC {auroc(tr, rem<=1.0):.3f}; step index: termAUC {auroc(st, ag==0):.3f} near1mAUC {auroc(st, rem<=1.0):.3f}")
print("\n== 6. Stop-only success on ground-truth paths (agent walks the GT path; STOP at the first frame with p_stop >= tau) ==")
dist = {k: v["dist_m"] for k, v in paths.get("C", {}).items() if "dist_m" in v}
if dist:
    for name in ("A_val_b4", "B", "C", "D"):
        d_ = paths.get(name)
        if not d_:
            continue
        eps = sorted({k[0] for k in d_ if k in dist})
        for tau in (0.5, 0.3, 0.2, 0.1):
            succ = 0; early = 0; never = 0
            for e in eps:
                ks = sorted((k for k in d_ if k[0] == e and k in dist), key=lambda k: k[1])
                hit = next((k for k in ks if d_[k]["p"] >= tau), None)
                if hit is None:
                    never += 1
                elif dist[hit] < 3.0:
                    succ += 1
                else:
                    early += 1
            print(f"{name:10s} tau={tau:.1f}: SR {succ}/{len(eps)}  (stopped early >=3 m: {early}, never stopped: {never})")
    term_c = [k for k in dist if labels.get(k, (1,))[0] == 0]
    print(f"geodesic distance at GT terminal frames: median {np.median([dist[k] for k in term_c]):.2f} m, max {max(dist[k] for k in term_c):.2f} m")

json.dump({k: v for k, v in res.items() if v}, open(f"{rdir}/analyze_replay_metrics.json", "w"), indent=1)
