"""Lane nav_explore_1201, analysis 8 (files only): instruction-swap sensitivity of the step-750 policy by position along
the 84 train_cal_dev GT trajectories (1,049-frame subset; base_ep vs instr_swap of job 178411)."""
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
    rows[r["variant"]][(r["episode_id"], r["step"])] = r
agg = defaultdict(lambda: [0, 0, []])
labels = ["0-25%", "25-50%", "50-75%", "75-100%", "terminal STOP"]
for k, b in rows["base_ep"].items():
    s = rows["instr_swap"].get(k)
    if s is None:
        continue
    a = acts[k[0]]
    f = k[1] / max(len(a) - 1, 1)
    lab = labels[min(int(f * 4), 3)] if a[k[1]] != 0 else labels[4]
    g = agg[lab]
    if a[k[1]] != 0:
        g[0] += int(np.argmax(b["move_logits"]) == np.argmax(s["move_logits"]))
        g[1] += 1
    g[2].append(abs(b["stop_logit"] - s["stop_logit"]))
for lab in labels:
    g = agg[lab]
    print(f"{lab:14s} same move under swap {g[0] / max(g[1], 1):.3f} (n={g[1]}) | median |d stop_logit| {np.median(g[2]):.3f} (n={len(g[2])})")
