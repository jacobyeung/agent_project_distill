"""Lane nav_explore_1201, analysis 1 (files only): is the move head an action-continuation ("copycat") predictor, and is the
instruction used where it matters (at the frames where the demonstrated action changes)?

Inputs (read only):
  stage/debug_nav_v4/train10pct_summary.{json,npz}   actions/positions/headings of the 1,082 10%-subset episodes
  logs/debug_nav_v4/results/dbgnav4_r1_step750/debug_trainpath.jsonl   step-750 outputs on the 84 train_cal_dev GT
      trajectories through the training validation code (variants val_b4 = all 4,840 frames; base_ep / instr_swap /
      recent4 / cur1 = the same 1,049-frame subset)
Usage: python -I -B an_copycat.py > logs/nav_explore/an_copycat.txt
"""
import json
import sys
from collections import Counter, defaultdict

import numpy as np

W = "/scratch/jjyeung/orch_home_distill/bluesky_20261128"
S = f"{W}/stage/debug_nav_v4/train10pct_summary"
R = f"{W}/logs/debug_nav_v4/results/dbgnav4_r1_step750/debug_trainpath.jsonl"
CAL = {"1LXtFkjw3qL", "5q7pvUzZiYa", "7y3sRwLe3Va", "VFuaQ6m2Qom", "VLzqgDo317F"}
NAMES = ["STOP", "F", "L", "R"]

meta = json.load(open(S + ".json"))
z = np.load(S + ".npz", allow_pickle=False)
acts_all, offs = z["actions"].astype(int), z["offsets"]
eps = {}
for i, e in enumerate(meta["episodes"]):
    eps[str(e["episode_id"])] = {"scene": e["scene"], "acts": acts_all[offs[i]:offs[i + 1]], "instr": e["instruction"]}


def kind(acts, t):
    """Frame type at step t of a demonstration: 'stop', 'cont' (same as previous action), 'init' (F -> turn),
    'term' (turn -> F), 'flip' (L <-> R), 't0' (first step)."""
    a = acts[t]
    if a == 0:
        return "stop"
    if t == 0:
        return "t0"
    p = acts[t - 1]
    if a == p:
        return "cont"
    if p == 1 and a in (2, 3):
        return "init"
    if p in (2, 3) and a == 1:
        return "term"
    if p in (2, 3) and a in (2, 3):
        return "flip"
    return "other"


print("== 1. Demonstration statistics (10% subset; train scenes vs train_cal_dev) ==")
for name, sel in (("train (56 scenes)", lambda s: s not in CAL), ("train_cal_dev (5 scenes)", lambda s: s in CAL)):
    c = Counter()
    run_len = defaultdict(list)
    for e in eps.values():
        if not sel(e["scene"]):
            continue
        a = e["acts"]
        for t in range(len(a)):
            c[kind(a, t)] += 1
        # turn-run lengths
        t = 0
        while t < len(a):
            if a[t] in (2, 3):
                u = t
                while u < len(a) and a[u] == a[t]:
                    u += 1
                run_len[NAMES[a[t]]].append(u - t)
                t = u
            else:
                t += 1
    n_move = sum(v for k, v in c.items() if k != "stop")
    print(f"{name}: move frames {n_move}; " + ", ".join(f"{k} {v} ({v / n_move:.3f})" for k, v in sorted(c.items()) if k != "stop"))
    for d in ("L", "R"):
        rl = np.asarray(run_len[d])
        print(f"   {d}-turn runs: n={len(rl)} median length {np.median(rl):.0f} steps (= {15 * np.median(rl):.0f} deg), p10/p90 {np.percentile(rl, 10):.0f}/{np.percentile(rl, 90):.0f}")
    print(f"   copycat baseline (predict previous action; F at t=0) on move frames: {(c['cont'] + c['t0'] * 0) / n_move:.3f} (+ t0 frames if F)")

rows = [json.loads(l) for l in open(R)]
by_var = defaultdict(dict)
for r in rows:
    by_var[r["variant"]][(str(r["episode_id"]), int(r["step"]))] = r


def pred_move(r):
    return 1 + int(np.argmax(r["move_logits"]))


def pmove(r):
    m = np.asarray(r["move_logits"], dtype=np.float64)
    e = np.exp(m - m.max())
    return e / e.sum()


print("\n== 2. Step-750 move head on the 84 train_cal_dev GT trajectories (val_b4, all frames) by frame type ==")
acc = defaultdict(lambda: [0, 0])
copy = defaultdict(lambda: [0, 0])
conf = defaultdict(Counter)
for (eid, t), r in by_var["val_b4"].items():
    a = eps[eid]["acts"]
    k = kind(a, t)
    if k == "stop":
        continue
    pm = pred_move(r)
    acc[k][0] += int(pm == a[t]); acc[k][1] += 1
    acc["all"][0] += int(pm == a[t]); acc["all"][1] += 1
    prev = a[t - 1] if t > 0 else 1
    copy[k][0] += int(pm == prev); copy[k][1] += 1
    conf[k][(NAMES[a[t]], NAMES[pm])] += 1
for k in ("all", "cont", "t0", "init", "term", "flip"):
    if acc[k][1]:
        line = f"{k:5s} n={acc[k][1]:5d} model acc {acc[k][0] / acc[k][1]:.3f}"
        if k != "all":
            line += f" | model repeats previous GT action {copy[k][0] / copy[k][1]:.3f}"
        print(line)
for k in ("init", "term"):
    print(f"   {k} confusion (gt,pred): " + ", ".join(f"{g}->{p}:{n}" for (g, p), n in sorted(conf[k].items())))
# accuracy of the trivial copycat on the same frames
cc = [0, 0]
for (eid, t), r in by_var["val_b4"].items():
    a = eps[eid]["acts"]
    if a[t] == 0:
        continue
    prev = a[t - 1] if t > 0 else 1
    cc[0] += int(prev == a[t]); cc[1] += 1
print(f"copycat rule (previous GT action, F at t=0) on the same {cc[1]} move frames: acc {cc[0] / cc[1]:.3f}")

print("\n== 3. Instruction swap at each frame type (1,049-frame subset; base_ep vs instr_swap) ==")
agree = defaultdict(lambda: [0, 0])
acc_b = defaultdict(lambda: [0, 0])
acc_s = defaultdict(lambda: [0, 0])
dlog = defaultdict(list)
for key, rb in by_var["base_ep"].items():
    rs = by_var["instr_swap"].get(key)
    if rs is None:
        continue
    eid, t = key
    a = eps[eid]["acts"]
    k = kind(a, t)
    if k == "stop":
        k = "stopfr"
    for kk in (k, "all"):
        if a[t] != 0:
            agree[kk][0] += int(pred_move(rb) == pred_move(rs)); agree[kk][1] += 1
            acc_b[kk][0] += int(pred_move(rb) == a[t]); acc_b[kk][1] += 1
            acc_s[kk][0] += int(pred_move(rs) == a[t]); acc_s[kk][1] += 1
            dlog[kk].append(float(np.abs(pmove(rb) - pmove(rs)).sum() / 2))
for k in ("all", "cont", "t0", "init", "term", "flip"):
    if agree[k][1]:
        print(f"{k:5s} n={agree[k][1]:4d} same move under swap {agree[k][0] / agree[k][1]:.3f} | acc true {acc_b[k][0] / acc_b[k][1]:.3f} "
              f"swapped {acc_s[k][0] / acc_s[k][1]:.3f} | median total-variation change of move probs {np.median(dlog[k]):.3f}")

print("\n== 4. History ablations by frame type (same subset): move accuracy ==")
for var in ("base_ep", "recent4", "cur1", "instr_swap"):
    a2 = defaultdict(lambda: [0, 0])
    for (eid, t), r in by_var[var].items():
        a = eps[eid]["acts"]
        k = kind(a, t)
        if k == "stop":
            continue
        for kk in (k, "all"):
            a2[kk][0] += int(pred_move(r) == a[t]); a2[kk][1] += 1
    print(f"{var:10s} " + " ".join(f"{k}={a2[k][0] / max(a2[k][1], 1):.3f}(n={a2[k][1]})" for k in ("all", "cont", "init", "term")))

print("\n== 5. Is the turn direction at turn initiations instruction-dependent? (val_b4 init frames) ==")
# fraction of init frames where the model turns at all, and when it turns, picks the right side
n_init = n_turn = n_right_side = 0
for (eid, t), r in by_var["val_b4"].items():
    a = eps[eid]["acts"]
    if kind(a, t) != "init":
        continue
    n_init += 1
    pm = pred_move(r)
    if pm in (2, 3):
        n_turn += 1
        n_right_side += int(pm == a[t])
print(f"init frames {n_init}: model turns on {n_turn} ({n_turn / max(n_init, 1):.3f}); of those, correct side {n_right_side} ({n_right_side / max(n_turn, 1):.3f})")

print("\n== 6. Prediction given (previous demonstrated action, demonstrated action), val_b4 all frames ==")
tab = defaultdict(Counter)
for (eid, t), r in by_var["val_b4"].items():
    a = eps[eid]["acts"]
    if a[t] == 0 or t == 0:
        continue
    tab[(NAMES[a[t - 1]], NAMES[a[t]])][NAMES[pred_move(r)]] += 1
for k in sorted(tab):
    n = sum(tab[k].values())
    print(f"prev={k[0]:4s} gt={k[1]:2s} n={n:5d} pred " + " ".join(f"{p}={tab[k][p] / n:.3f}" for p in ("F", "L", "R")))

print("\n== 7. Dependence of turning on the previous action: model vs demonstrations on the same GT frames (val_b4) ==")
cnt = {"F": [0, 0, 0], "T": [0, 0, 0]}  # [n, model turns (start or continue), demo turns]
for (eid, t), r in by_var["val_b4"].items():
    a = eps[eid]["acts"]
    if a[t] == 0 or t == 0:
        continue
    pm = pred_move(r)
    if a[t - 1] == 1:
        c = cnt["F"]; c[0] += 1; c[1] += int(pm in (2, 3)); c[2] += int(a[t] in (2, 3))
    elif a[t - 1] in (2, 3):
        c = cnt["T"]; c[0] += 1; c[1] += int(pm == a[t - 1]); c[2] += int(a[t] == a[t - 1])
mF, dF = cnt["F"][1] / cnt["F"][0], cnt["F"][2] / cnt["F"][0]
mT, dT = cnt["T"][1] / cnt["T"][0], cnt["T"][2] / cnt["T"][0]
print(f"after a forward step (n={cnt['F'][0]}): model starts a turn {mF:.3f}, demonstration {dF:.3f}")
print(f"after a turn step (n={cnt['T'][0]}): model continues it {mT:.3f}, demonstration {dT:.3f}")
print(f"ratio P(turn | previous turn) / P(turn | previous forward): model {mT / mF:.1f}x, demonstrations {dT / dF:.1f}x")
