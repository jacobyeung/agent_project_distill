"""Lane nav_explore_1201, analysis 10 (files only): what would the calibrated turn bias (b = 1.55 on the L/R move logits)
change at the states the policy actually visited in closed loop? Uses the corrected-frame hidden dumps (action logits
per step) of step 750 (positions 0-55) and step 1250 (positions 0-55). Only the first step where the rules differ is
causal (later states would differ in a real run), so this predicts direction, not size.
"""
import gzip
import json
from collections import defaultdict

import numpy as np

W = "/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs"
SETS = {
    "step750": [f"{W}/debug_nav_v4/results/x750_trainpipe_t12/dbgnav4_x750_trainpipe_t1",
                f"{W}/debug_nav_v4/results/x750_trainpipe_t12/dbgnav4_x750_trainpipe_t2"],
    "step1250": [f"{W}/debug_nav_v4/results/x1250_trainpipe_t1/diag_N0_v4_step1250_trainpipe_caldev_trace_t1",
                 f"{W}/nav_explore/results/x1250_pos0_55/diag_N0_v4_step1250_trainpipe_caldev_trace_t2"],
}
B = 1.55
for name, dirs in SETS.items():
    al, traces = {}, {}
    for d in dirs:
        with gzip.open(f"{d}/debug_hidden.jsonl.gz", "rt") as f:
            for line in f:
                r = json.loads(line)
                al[(r["episode_id"], int(r["step"]))] = np.asarray(r["al"][1:], np.float64)
        for line in open(f"{d}/episodes.jsonl"):
            e = json.loads(line)
            traces[str(e["episode_id"])] = e["stop_trace"]
    flip = defaultdict(lambda: [0, 0])
    first_diff = []
    for eid, tr in traces.items():
        fd = None
        for i in range(len(tr) - 1):
            m = al.get((eid, int(tr[i][0])))
            if m is None:
                continue
            a0 = 1 + int(np.argmax(m))
            a1 = 1 + int(np.argmax(m + np.array([0.0, B, B])))
            if a0 == 1:
                blocked = (tr[i + 1][4] - tr[i][4]) < 0.05
                k = "blocked F" if blocked else "free F"
                flip[k][0] += int(a1 != 1); flip[k][1] += 1
            if fd is None and a1 != a0:
                fd = i
        first_diff.append(fd if fd is not None else len(tr))
    print(f"{name}: {len(traces)} episodes; with b={B} the argmax turns at " +
          "; ".join(f"{k} {v[0] / max(v[1], 1):.3f} of {v[1]}" for k, v in sorted(flip.items())) +
          f"; first step where the rules differ: median {np.median(first_diff):.0f}")
