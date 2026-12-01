"""Lane nav_explore_1201, analysis 2 (files only): would a deterministic controller that turns toward the policy's own
predicted subgoal (aux_polar head: direction to the GT-path point 1.5 m ahead) act better than the move head's argmax,
in particular at turn initiations where the move head copies the previous action?

Step 1 (no model; 56 TRAINING scenes only): with the TRUE subgoal (compute_aux_polar_subgoal, lookahead 1.5 m), how well
does "turn toward it if |yaw| > theta, else forward" reproduce the demonstrated action? theta is chosen HERE, on the
training scenes, never on train_cal_dev.
Step 2 (step-750 model outputs on the 84 train_cal_dev GT trajectories, val_b4): the same controller on the PREDICTED
subgoal vs the move head's argmax, by frame type.
Usage: python -I -B an_polar.py > logs/nav_explore/an_polar.txt
"""
import json
import math
from collections import defaultdict

import numpy as np

W = "/scratch/jjyeung/orch_home_distill/bluesky_20261128"
S = f"{W}/stage/debug_nav_v4/train10pct_summary"
R = f"{W}/logs/debug_nav_v4/results/dbgnav4_r1_step750/debug_trainpath.jsonl"
CAL = {"1LXtFkjw3qL", "5q7pvUzZiYa", "7y3sRwLe3Va", "VFuaQ6m2Qom", "VLzqgDo317F"}


def ego(pos_cur, heading_cur, target):
    d = np.asarray(target, np.float64) - np.asarray(pos_cur, np.float64)
    dx, dz = float(d[0]), float(d[2])
    fwd = -math.sin(heading_cur) * dx - math.cos(heading_cur) * dz
    left = -math.cos(heading_cur) * dx + math.sin(heading_cur) * dz
    r = math.hypot(fwd, left)
    if r < 1e-6:
        return 0.0, 0.0
    return r, math.atan2(left, fwd)


def polar_targets(pos, hd, acts, look=1.5):
    out = []
    for t in range(len(acts)):
        if acts[t] == 0:
            out.append((0.0, 0.0))
            continue
        cum, prev, target = 0.0, pos[t], pos[-1]
        for j in range(t + 1, len(pos)):
            cum += float(np.linalg.norm(pos[j] - prev)); prev = pos[j]
            if cum >= look:
                target = pos[j]
                break
        out.append(ego(pos[t], float(hd[t]), target))
    return out


def kind(a, t):
    if a[t] == 0:
        return "stop"
    if t == 0:
        return "t0"
    p = a[t - 1]
    if a[t] == p:
        return "cont"
    if p == 1:
        return "init"
    if a[t] == 1:
        return "term"
    return "flip"


def ctrl(yaw, th):
    if yaw > th:
        return 2
    if yaw < -th:
        return 3
    return 1


meta = json.load(open(S + ".json"))
z = np.load(S + ".npz", allow_pickle=False)
A, P, H, O = z["actions"].astype(int), z["positions"].astype(np.float64), z["headings"].astype(np.float64), z["offsets"]
eps = {}
for i, e in enumerate(meta["episodes"]):
    sl = slice(O[i], O[i + 1])
    a = A[sl]
    eps[str(e["episode_id"])] = {"scene": e["scene"], "a": a, "pol": polar_targets(P[sl], H[sl], a)}

print("== 1. TRUE subgoal controller vs demonstrated action, 56 training scenes (theta chosen here) ==")
best = None
for th_deg in (5.0, 7.5, 10.0, 12.5, 15.0, 20.0):
    th = math.radians(th_deg)
    c = defaultdict(lambda: [0, 0])
    for e in eps.values():
        if e["scene"] in CAL:
            continue
        for t in range(len(e["a"])):
            k = kind(e["a"], t)
            if k == "stop":
                continue
            ok = int(ctrl(e["pol"][t][1], th) == e["a"][t])
            for kk in (k, "all"):
                c[kk][0] += ok; c[kk][1] += 1
    acc = c["all"][0] / c["all"][1]
    print(f"theta {th_deg:4.1f} deg: all {acc:.3f} cont {c['cont'][0] / c['cont'][1]:.3f} init {c['init'][0] / c['init'][1]:.3f} term {c['term'][0] / c['term'][1]:.3f}")
    if best is None or acc > best[1]:
        best = (th_deg, acc)
TH = math.radians(best[0])
print(f"chosen theta {best[0]} deg (best on training scenes)")

rows = [json.loads(l) for l in open(R)]
val = {(str(r["episode_id"]), int(r["step"])): r for r in rows if r["variant"] == "val_b4"}
print("\n== 2. train_cal_dev GT frames, step 750: move-head argmax vs controller on predicted / true subgoal ==")
c = defaultdict(lambda: defaultdict(lambda: [0, 0]))
yaw_err = []
yaw_err_k = defaultdict(list)
for (eid, t), r in val.items():
    e = eps[eid]
    k = kind(e["a"], t)
    if k == "stop":
        continue
    gt = e["a"][t]
    lr, s, co = r["aux_polar"]
    yaw_p = math.atan2(s, co)
    yaw_t = e["pol"][t][1]
    err = abs(math.atan2(math.sin(yaw_p - yaw_t), math.cos(yaw_p - yaw_t)))
    yaw_err.append(err); yaw_err_k[k].append(err)
    preds = {"move_head": 1 + int(np.argmax(r["move_logits"])), "ctrl_pred_polar": ctrl(yaw_p, TH), "ctrl_true_polar": ctrl(yaw_t, TH)}
    for name, pa in preds.items():
        for kk in (k, "all"):
            c[name][kk][0] += int(pa == gt); c[name][kk][1] += 1
for name in ("move_head", "ctrl_pred_polar", "ctrl_true_polar"):
    print(f"{name:16s} " + " ".join(f"{k}={c[name][k][0] / max(c[name][k][1], 1):.3f}" for k in ("all", "cont", "t0", "init", "term")))
print(f"predicted-subgoal yaw error: median {math.degrees(np.median(yaw_err)):.1f} deg, p75 {math.degrees(np.percentile(yaw_err, 75)):.1f}; "
      + " ".join(f"{k} median {math.degrees(np.median(v)):.1f}" for k, v in yaw_err_k.items()))

# how often the controller on the predicted subgoal turns, and to which side, at init frames
n = turn = side = 0
for (eid, t), r in val.items():
    e = eps[eid]
    if kind(e["a"], t) != "init":
        continue
    n += 1
    pa = ctrl(math.atan2(r["aux_polar"][1], r["aux_polar"][2]), TH)
    if pa in (2, 3):
        turn += 1; side += int(pa == e["a"][t])
print(f"init frames {n}: controller turns on {turn / n:.3f}; correct side when turning {side / max(turn, 1):.3f}")

print("\n== 3. Big turns: init frames that start a run of >= 3 turn steps (>= 45 deg) ==")
c3 = defaultdict(lambda: [0, 0])
for (eid, t), r in val.items():
    e = eps[eid]
    a = e["a"]
    if kind(a, t) != "init":
        continue
    u = t
    while u < len(a) and a[u] == a[t]:
        u += 1
    big = (u - t) >= 3
    key = "big" if big else "small"
    preds = {"move_head": 1 + int(np.argmax(r["move_logits"])), "ctrl_pred": ctrl(math.atan2(r["aux_polar"][1], r["aux_polar"][2]), TH)}
    for nm, pa in preds.items():
        c3[(nm, key)][0] += int(pa == a[t]); c3[(nm, key)][1] += 1
for k, v in sorted(c3.items()):
    print(f"{k}: acc {v[0] / v[1]:.3f} n={v[1]}")
