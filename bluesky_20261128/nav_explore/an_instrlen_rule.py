"""Lane nav_explore_1201, analysis 13 (files only): a stronger no-model control. The walk-8.76 m rule ignores the
instruction; an instruction-length rule ("walk a + b * words metres, then STOP", a and b fit by least squares on the 998
TRAINING-scene demonstrations, never on train_cal_dev) uses the one instruction cue that needs no grounding. Scored on the
same closed-loop trajectories as the model (STOP suppressed traces; success = first step past the rule within 3 m).
"""
import json

import numpy as np

W = "/scratch/jjyeung/orch_home_distill/bluesky_20261128"
CAL = {"1LXtFkjw3qL", "5q7pvUzZiYa", "7y3sRwLe3Va", "VFuaQ6m2Qom", "VLzqgDo317F"}
meta = json.load(open(f"{W}/stage/debug_nav_v4/train10pct_summary.json"))
z = np.load(f"{W}/stage/debug_nav_v4/train10pct_summary.npz")
P, O = z["positions"].astype(np.float64), z["offsets"]
words, length, instr = [], [], {}
for i, e in enumerate(meta["episodes"]):
    p = P[O[i]:O[i + 1]]
    L = float(np.linalg.norm(np.diff(p, axis=0), axis=1).sum())
    instr[str(e["episode_id"])] = len(e["instruction"].split())
    if e["scene"] in CAL:
        continue
    words.append(len(e["instruction"].split())); length.append(L)
words, length = np.asarray(words, float), np.asarray(length, float)
b, a = np.polyfit(words, length, 1)
rho = np.corrcoef(np.argsort(np.argsort(words)), np.argsort(np.argsort(length)))[0, 1]
print(f"training scenes: {len(words)} demonstrations; Spearman(words, path length) {rho:.3f}; fit length = {a:.2f} + {b:.3f} * words; "
      f"median length {np.median(length):.2f} m")
for label, f in (("step750_corr_0-55", f"{W}/logs/debug_nav_v4/results/x750_trainpipe_t12/episodes_union.jsonl"),
                 ("step1250_corr_0-55", f"{W}/logs/nav_explore/results/x1250_pos0_55/episodes_union.jsonl")):
    rows = [json.loads(l) for l in open(f) if l.strip()]
    own = walk = ilen = 0
    for r in rows:
        tr = r["stop_trace"]
        k = next((i for i, t in enumerate(tr) if t[1] >= 0.5), None)
        own += int(k is not None and tr[k][3] < 3.0)
        k = next((i for i, t in enumerate(tr) if t[4] >= 8.76), None)
        walk += int(k is not None and tr[k][3] < 3.0)
        c = a + b * instr[str(r["episode_id"])]
        k = next((i for i, t in enumerate(tr) if t[4] >= c), None)
        ilen += int(k is not None and tr[k][3] < 3.0)
    print(f"{label:20s} n={len(rows)}: model p>=0.5 {own} | walk 8.76 m {walk} | walk (a + b * instruction words) m {ilen}")
