"""Lane nav_explore_1201, analysis 5 (files only; 56 training scenes only): how much of the distance-walked shortcut
survives random-start sub-trajectory training (history begins at a random earlier step s instead of step 0)?

For each training frame t (soft STOP target = remaining demonstration path <= 1.0 m), the odometer cue the model can
read from its history is the distance walked since the history's first frame. With probability p the history starts at
s ~ Uniform{0..t}; otherwise at 0. Reports AUROC of that walked distance (and of the step count) for STOP-positive vs
other frames, per p, plus the same for "remaining distance < 3 m". p = 0 reproduces the diagnosis (about 0.83).
"""
import json

import numpy as np

W = "/scratch/jjyeung/orch_home_distill/bluesky_20261128"
S = f"{W}/stage/debug_nav_v4/train10pct_summary"
CAL = {"1LXtFkjw3qL", "5q7pvUzZiYa", "7y3sRwLe3Va", "VFuaQ6m2Qom", "VLzqgDo317F"}


def auroc(sc, lb):
    sc = np.asarray(sc, np.float64); lb = np.asarray(lb, bool)
    order = np.argsort(sc, kind="mergesort"); s = sc[order]
    r = np.empty(len(sc)); i = 0
    while i < len(s):
        j = i
        while j + 1 < len(s) and s[j + 1] == s[i]:
            j += 1
        r[order[i:j + 1]] = 0.5 * (i + j) + 1; i = j + 1
    npos = lb.sum(); nneg = len(lb) - npos
    return (r[lb].sum() - npos * (npos + 1) / 2) / (npos * nneg)


meta = json.load(open(S + ".json"))
z = np.load(S + ".npz", allow_pickle=False)
A, P, O = z["actions"].astype(int), z["positions"].astype(np.float64), z["offsets"]
rng = np.random.default_rng(0)
frames = []  # (cum_walk array per episode, rem array)
for i, e in enumerate(meta["episodes"]):
    if e["scene"] in CAL:
        continue
    p = P[O[i]:O[i + 1]]
    seg = np.r_[0.0, np.linalg.norm(np.diff(p, axis=0), axis=1)]
    cum = np.cumsum(seg)
    rem = cum[-1] - cum
    frames.append((cum, rem))
print(f"training episodes {len(frames)}, frames {sum(len(c) for c, _ in frames)}")
for p_rs in (0.0, 0.25, 0.5, 0.75, 1.0):
    walk, steps, stop1, near3 = [], [], [], []
    for cum, rem in frames:
        n = len(cum)
        for t in range(n):
            s = int(rng.integers(0, t + 1)) if (t > 0 and rng.random() < p_rs) else 0
            walk.append(cum[t] - cum[s]); steps.append(t - s)
            stop1.append(rem[t] <= 1.0); near3.append(rem[t] <= 3.0)
    print(f"p_random_start {p_rs:.2f}: AUROC walked->STOP(<=1 m) {auroc(walk, stop1):.3f}  steps->STOP {auroc(steps, stop1):.3f}"
          f"  walked->(<=3 m) {auroc(walk, near3):.3f}  | Spearman-free check: STOP share {np.mean(stop1):.3f}")

print("\n-- history window of bounded length: s = max(0, t - L) --")
for mode in ("fixed8", "fixed16", "fixed32", "fixed64", "uniformL60", "uniformL120"):
    walk, stop1 = [], []
    for cum, rem in frames:
        for t in range(len(cum)):
            if mode.startswith("fixed"):
                L = int(mode[5:])
            else:
                L = int(rng.integers(1, int(mode[8:]) + 1))
            s = max(0, t - L)
            walk.append(cum[t] - cum[s]); stop1.append(rem[t] <= 1.0)
    print(f"{mode:11s}: AUROC walked->STOP(<=1 m) {auroc(walk, stop1):.3f}")
