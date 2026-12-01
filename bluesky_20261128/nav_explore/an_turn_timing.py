"""Lane nav_explore_1201, analysis 12 (files only; reply to the cross-check): turn initiations scored with a one-step timing
tolerance, split into one-step corrections and turns of >= 45 deg, for the step-750 move head (argmax), the calibrated
turn bias (b = 1.55) and the current-frame-only ablation, on the 84 train_cal_dev GT trajectories.
An initiation at step t (demonstration: forward at t-1, turn at t) counts as hit when the rule turns the same way at
t-1, t or t+1 (frames where a variant has no output are skipped). Also reports the turn rate after a forward step and
the AUROC of p(turn) on the same frames for each variant (val_b4: all frames; cur1/base_ep: the 1,049-frame subset).
"""
import json
from collections import defaultdict

import numpy as np

W = "/scratch/jjyeung/orch_home_distill/bluesky_20261128"
meta = json.load(open(f"{W}/stage/debug_nav_v4/train10pct_summary.json"))
z = np.load(f"{W}/stage/debug_nav_v4/train10pct_summary.npz")
A, O = z["actions"].astype(int), z["offsets"]
acts = {str(e["episode_id"]): A[O[i]:O[i + 1]] for i, e in enumerate(meta["episodes"])}
rows = defaultdict(dict)
for line in open(f"{W}/logs/debug_nav_v4/results/dbgnav4_r1_step750/debug_trainpath.jsonl"):
    r = json.loads(line)
    rows[r["variant"]][(r["episode_id"], int(r["step"]))] = np.asarray(r["move_logits"], np.float64)


def auroc(pos, neg):
    s = np.concatenate([pos, neg]); lab = np.r_[np.ones(len(pos)), np.zeros(len(neg))].astype(bool)
    o = np.argsort(s, kind="mergesort"); r = np.empty(len(s)); i = 0
    while i < len(s):
        j = i
        while j + 1 < len(s) and s[o[j + 1]] == s[o[i]]:
            j += 1
        r[o[i:j + 1]] = 0.5 * (i + j) + 1; i = j + 1
    return (r[lab].sum() - lab.sum() * (lab.sum() + 1) / 2) / (lab.sum() * (~lab).sum())


for var, b in (("val_b4", 0.0), ("val_b4", 1.55), ("base_ep", 0.0), ("cur1", 0.0)):
    M = rows[var]
    pred = {k: 1 + int(np.argmax(m + np.array([0.0, b, b]))) for k, m in M.items()}
    hit = defaultdict(lambda: [0, 0])
    after_f = [0, 0]
    pos, neg = [], []
    for (eid, t), pa in pred.items():
        a = acts[eid]
        if t == 0 or a[t] == 0 or a[t - 1] != 1:
            continue
        m = M[(eid, t)] + np.array([0.0, b, b])
        p = np.exp(m - m.max()); p /= p.sum()
        after_f[0] += int(pa in (2, 3)); after_f[1] += 1
        if a[t] in (2, 3):
            pos.append(p[1] + p[2])
            u = t
            while u < len(a) and a[u] == a[t]:
                u += 1
            kind = "one-step" if u - t == 1 else ("two-step" if u - t == 2 else ">=45deg")
            ok = any(pred.get((eid, s)) == a[t] for s in (t - 1, t, t + 1))
            exact = pa == a[t]
            for kk in (kind, "all"):
                hit[kk][0] += int(ok); hit[kk][1] += 1
                hit[kk + " exact"][0] += int(exact); hit[kk + " exact"][1] += 1
        else:
            neg.append(p[1] + p[2])
    label = f"{var}{' +bias ' + str(b) if b else ''}"
    print(f"{label:16s} turn rate after forward {after_f[0] / after_f[1]:.3f} | AUROC p(turn) {auroc(np.array(pos), np.array(neg)):.3f} | "
          + " ".join(f"{k}={v[0] / v[1]:.2f}(n={v[1]})" for k, v in sorted(hit.items())))
