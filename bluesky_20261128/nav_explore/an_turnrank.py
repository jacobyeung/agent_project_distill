"""Lane nav_explore_1201, analysis 4 (files only): does the step-750 move head RANK turn initiations correctly even though
its argmax never turns (a prior/weighting problem), or are turn initiations invisible in its features?

Frames whose previous demonstrated action is FORWARD (t >= 1): positives = the demonstration turns now (init frames),
negatives = it keeps going forward. Score = p(L) + p(R) from the move head. Also: side accuracy (L vs R) at init frames,
and what a single forward-logit offset (chosen on nothing but this ranking; reported as a curve, not a tuned rule) does.
Inputs as in an_copycat.py. Variants: val_b4 (all frames) and the 1,049-frame subset variants (base_ep, cur1,
instr_swap).
"""
import json
from collections import defaultdict

import numpy as np

W = "/scratch/jjyeung/orch_home_distill/bluesky_20261128"
S = f"{W}/stage/debug_nav_v4/train10pct_summary"
R = f"{W}/logs/debug_nav_v4/results/dbgnav4_r1_step750/debug_trainpath.jsonl"

meta = json.load(open(S + ".json"))
z = np.load(S + ".npz", allow_pickle=False)
A, O = z["actions"].astype(int), z["offsets"]
acts = {str(e["episode_id"]): A[O[i]:O[i + 1]] for i, e in enumerate(meta["episodes"])}


def auroc(pos, neg):
    pos, neg = np.asarray(pos), np.asarray(neg)
    allv = np.concatenate([pos, neg])
    ranks = allv.argsort().argsort().astype(np.float64) + 1
    # average ties
    order = np.argsort(allv)
    sv = allv[order]
    r = np.empty_like(ranks)
    i = 0
    while i < len(sv):
        j = i
        while j + 1 < len(sv) and sv[j + 1] == sv[i]:
            j += 1
        r[order[i:j + 1]] = (i + j) / 2.0 + 1
        i = j + 1
    rp = r[: len(pos)].sum()
    return (rp - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg))


def sm(x):
    x = np.asarray(x, np.float64)
    e = np.exp(x - x.max())
    return e / e.sum()


rows = defaultdict(list)
for line in open(R):
    r = json.loads(line)
    rows[r["variant"]].append(r)

for var in ("val_b4", "base_ep", "instr_swap", "cur1", "recent4"):
    pos, neg, side_ok, side_n = [], [], 0, 0
    big_pos = []
    for r in rows[var]:
        a = acts[str(r["episode_id"])]
        t = int(r["step"])
        if t == 0 or a[t] == 0 or a[t - 1] != 1:
            continue
        p = sm(r["move_logits"])
        s = p[1] + p[2]
        if a[t] in (2, 3):
            pos.append(s)
            side_n += 1
            side_ok += int((2 if p[1] >= p[2] else 3) == a[t])
            u = t
            while u < len(a) and a[u] == a[t]:
                u += 1
            if u - t >= 3:
                big_pos.append(s)
        else:
            neg.append(s)
    if not pos or not neg:
        continue
    print(f"{var:10s} prev=F frames: init {len(pos)} vs keep-forward {len(neg)} | AUROC p(turn) {auroc(pos, neg):.3f} "
          f"| big-turn starts (>=45 deg) AUROC {auroc(big_pos, neg):.3f} (n={len(big_pos)}) | side correct at init {side_ok / side_n:.3f} "
          f"| median p(turn) init {np.median(pos):.3f} vs keep {np.median(neg):.3f}")
