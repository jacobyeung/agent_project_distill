"""Paired closed-loop comparison of STOP-suppressed train_cal_dev traces (baseline vs probe) on their common episodes:
reaching (oracle success = ever within 3 m; closest approach < 1 m), STOP read-outs (own p_stop >= 0.5 rule; the no-model
walk-8.76 m rule), and behaviour (action shares from action_counts, blocked share = collisions / forward steps).
Usage: python -I -B compare_cl.py <name_a> <episodes_a.jsonl[,more]> <name_b> <episodes_b.jsonl[,more]>
"""
import json
import sys

import numpy as np


def load(spec):
    rows = {}
    for f in spec.split(","):
        for line in open(f):
            if line.strip():
                r = json.loads(line)
                rows[str(r["episode_id"])] = r
    return rows


def first(tr, pred):
    return next((i for i, t in enumerate(tr) if pred(t)), None)


def summ(r):
    tr = r["stop_trace"]
    d = [t[3] for t in tr]
    k_own = first(tr, lambda t: t[1] >= 0.5)
    k_walk = first(tr, lambda t: t[4] >= 8.76)
    ac = r.get("action_counts", {})
    n = max(sum(ac.values()), 1)
    return {"osr": min(d) < 3.0, "close1": min(d) < 1.0, "sr_own": k_own is not None and tr[k_own][3] < 3.0,
            "sr_walk": k_walk is not None and tr[k_walk][3] < 3.0, "fwd": ac.get("forward", 0) / n,
            "turn": (ac.get("turn_left", 0) + ac.get("turn_right", 0)) / n, "coll": r.get("collisions", 0),
            "fsteps": r.get("forward_steps", 0), "mind": min(d), "esc": r.get("navx_escapes")}


na, sa, nb, sb = sys.argv[1:5]
A, B = load(sa), load(sb)
common = sorted(set(A) & set(B))
print(f"common episodes: {len(common)} ({na}: {len(A)}, {nb}: {len(B)})")
res = {}
for name, R in ((na, A), (nb, B)):
    s = [summ(R[e]) for e in common]
    res[name] = s
    blocked = sum(x["coll"] for x in s) / max(sum(x["fsteps"] for x in s), 1)
    esc = [x["esc"] for x in s if x["esc"] is not None]
    print(f"{name:22s} oracle(3 m) {sum(x['osr'] for x in s):3d} | closest<1 m {sum(x['close1'] for x in s):3d} | SR own p>=0.5 "
          f"{sum(x['sr_own'] for x in s):3d} | SR walk-8.76 m {sum(x['sr_walk'] for x in s):3d} | forward share "
          f"{np.mean([x['fwd'] for x in s]):.3f} turn share {np.mean([x['turn'] for x in s]):.3f} | blocked share of forwards "
          f"{blocked:.3f} | median closest {np.median([x['mind'] for x in s]):.2f} m" + (f" | escapes/ep {np.mean(esc):.1f}" if esc else ""))
a, b = res[na], res[nb]
for key in ("osr", "close1", "sr_own", "sr_walk"):
    only_a = sum(1 for x, y in zip(a, b) if x[key] and not y[key])
    only_b = sum(1 for x, y in zip(a, b) if y[key] and not x[key])
    print(f"paired {key:7s}: both {sum(1 for x, y in zip(a, b) if x[key] and y[key])}, only {na} {only_a}, only {nb} {only_b}")
