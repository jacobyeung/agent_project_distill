"""Exact SR of a model-free stop rule on traced trajectories: STOP at the first step whose walked distance >= c metres.
c comes from the TRAINING episodes (median ground-truth path length 8.76 m), never from the calibration scenes.
Usage: python -I -B progress_rule_sr.py <label> <episodes.jsonl> [<label> <episodes.jsonl> ...]"""
import json, sys
import numpy as np
args = sys.argv[1:]
for lab, f in zip(args[0::2], args[1::2]):
    rows = [json.loads(l) for l in open(f) if l.strip()]
    out = []
    for c in (6.0, 8.76, 10.0, 12.0):
        s = 0
        for r in rows:
            tr = r["stop_trace"]; k = next((i for i, t in enumerate(tr) if t[4] >= c), None)
            s += k is not None and tr[k][3] < 3.0
        out.append(f"c={c:g} m: {s}/{len(rows)}")
    own = sum(1 for r in rows if (lambda k: k is not None and r["stop_trace"][k][3] < 3.0)(next((i for i, t in enumerate(r["stop_trace"]) if t[1] >= 0.5), None)))
    print(f"{lab:24s} own p_stop>=0.5: {own}/{len(rows)} | progress-only rule " + " | ".join(out))
