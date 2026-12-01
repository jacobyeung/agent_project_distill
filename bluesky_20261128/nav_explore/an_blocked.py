"""Lane nav_explore_1201, analysis 3 (files only): what does the move head believe at blocked states in closed loop?

For closed-loop traces with corrected frames (step 750 positions 0-55; step 1250 positions 0-27), joins the per-step
hidden dump (action logits `al`) with the episode stop_trace ([step, p_stop, pred_rem, d, path_len]). The trace runs
with STOP suppressed, so the executed action is 1 + argmax(move logits). A forward step is "blocked" when path length
grows by < 5 cm.
Reports: p(forward | move) at blocked vs free forward steps; how often the runner-up move is a turn and how close it is;
how long blocked runs last; what a "never repeat a blocked forward" rule would choose.
Usage: python -I -B an_blocked.py > logs/nav_explore/an_blocked.txt
"""
import gzip
import json
from collections import defaultdict

import numpy as np

W = "/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/debug_nav_v4/results"
SETS = {
    "step750_corr(56)": [f"{W}/x750_trainpipe_t12/dbgnav4_x750_trainpipe_t1", f"{W}/x750_trainpipe_t12/dbgnav4_x750_trainpipe_t2"],
    "step1250_corr(56)": [f"{W}/x1250_trainpipe_t1/diag_N0_v4_step1250_trainpipe_caldev_trace_t1",
                          "/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore/results/x1250_pos0_55/diag_N0_v4_step1250_trainpipe_caldev_trace_t2"],
}


def softmax(x):
    x = np.asarray(x, dtype=np.float64)
    e = np.exp(x - x.max())
    return e / e.sum()


for name, dirs in SETS.items():
    al = {}
    traces = {}
    for d in dirs:
        with gzip.open(f"{d}/debug_hidden.jsonl.gz", "rt") as f:
            for line in f:
                r = json.loads(line)
                al[(r["episode_id"], int(r["step"]))] = r["al"]
        for line in open(f"{d}/episodes.jsonl"):
            e = json.loads(line)
            traces[str(e["episode_id"])] = e["stop_trace"]
    pf_blocked, pf_free, gap_blocked, second_turn_blocked = [], [], [], []
    run_lens = []
    n_fwd = n_blk = 0
    act_counts = defaultdict(int)
    turn_after_block = []
    for eid, tr in traces.items():
        run = 0
        for i in range(len(tr) - 1):
            step = int(tr[i][0])
            a = al.get((eid, step))
            if a is None:
                continue
            pm = softmax(a[1:])  # move distribution (F, L, R)
            act = 1 + int(np.argmax(pm))
            act_counts[act] += 1
            if act != 1:
                if run:
                    run_lens.append(run)
                run = 0
                continue
            n_fwd += 1
            dl = float(tr[i + 1][4]) - float(tr[i][4])
            srt = np.argsort(-pm)
            if dl < 0.05:
                n_blk += 1
                run += 1
                pf_blocked.append(pm[0])
                gap_blocked.append(pm[srt[0]] - pm[srt[1]])
                second_turn_blocked.append(int(srt[1] in (1, 2)))
            else:
                if run:
                    run_lens.append(run)
                run = 0
                pf_free.append(pm[0])
        if run:
            run_lens.append(run)
    tot = sum(act_counts.values())
    print(f"== {name}: {len(traces)} episodes, {tot} steps with logits; F/L/R share "
          + "/".join(f"{act_counts[k] / tot:.3f}" for k in (1, 2, 3)) + f"; forward steps {n_fwd}, blocked {n_blk} ({n_blk / max(n_fwd, 1):.3f})")
    pb, pfr = np.asarray(pf_blocked), np.asarray(pf_free)
    print(f"   p(F|move) at blocked forwards: median {np.median(pb):.3f}, p10 {np.percentile(pb, 10):.3f}, share > 0.9: {np.mean(pb > 0.9):.3f}, share < 0.6: {np.mean(pb < 0.6):.3f}")
    print(f"   p(F|move) at free forwards:    median {np.median(pfr):.3f}, p10 {np.percentile(pfr, 10):.3f}, share > 0.9: {np.mean(pfr > 0.9):.3f}")
    print(f"   runner-up is a turn at {np.mean(second_turn_blocked):.3f} of blocked forwards (trivially true with 3 classes); "
          f"top-1 minus top-2 prob gap median {np.median(gap_blocked):.3f}")
    rl = np.asarray(run_lens)
    print(f"   blocked-forward runs: n={len(rl)}, median length {np.median(rl):.0f}, p90 {np.percentile(rl, 90):.0f}, max {rl.max()}; "
          f"share of blocked forwards inside runs >= 10: {rl[rl >= 10].sum() / max(rl.sum(), 1):.3f}")
    # sampling at T=1 from the move distribution: expected number of steps to leave a blocked run = 1 / (1 - p_F)
    esc = 1.0 / np.clip(1.0 - pb, 1e-6, None)
    print(f"   if sampled at T=1, expected steps to the first non-forward at a blocked state: median {np.median(esc):.1f}, p90 {np.percentile(esc, 90):.1f}")

print("\n== closed-loop action transitions (executed actions = 1 + argmax move logits; STOP suppressed) ==")
for name, dirs in SETS.items():
    al = {}
    for d in dirs:
        with gzip.open(f"{d}/debug_hidden.jsonl.gz", "rt") as f:
            for line in f:
                r = json.loads(line)
                al[(r["episode_id"], int(r["step"]))] = 1 + int(np.argmax(softmax(r["al"][1:])))
    by_ep = defaultdict(dict)
    for (e, s), a in al.items():
        by_ep[e][s] = a
    trans = defaultdict(lambda: defaultdict(int))
    for e, d in by_ep.items():
        for s in sorted(d):
            if s - 1 in d:
                trans[d[s - 1]][d[s]] += 1
    names = {1: "F", 2: "L", 3: "R"}
    for p in (1, 2, 3):
        n = sum(trans[p].values())
        if n:
            print(f"   {name}: prev={names[p]} n={n:5d} next F/L/R " + "/".join(f"{trans[p][q] / n:.3f}" for q in (1, 2, 3)))
