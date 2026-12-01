"""Lane nav_explore_1201, analysis 11 (files only): does the head's state h (512-d, the input of the STOP / move layers,
dumped per closed-loop step) carry "this forward step will be blocked", even though the move head ignores it (F4)?
Leave-one-scene-out logistic regression on h, forward steps only, label = the step's displacement < 5 cm. Reported for
all forward steps and for the first blocked step of each run (where recent frames do not yet repeat).
If h separates blocked states well, recovery labels can be learned on the current representation (cheap fine-tune);
if not, the backbone has to learn it too.
"""
import gzip
import json
from collections import defaultdict

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.preprocessing import StandardScaler

W = "/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs"
SETS = {
    "step1250(56)": [f"{W}/debug_nav_v4/results/x1250_trainpipe_t1/diag_N0_v4_step1250_trainpipe_caldev_trace_t1",
                     f"{W}/nav_explore/results/x1250_pos0_55/diag_N0_v4_step1250_trainpipe_caldev_trace_t2"],
    "step750(56)": [f"{W}/debug_nav_v4/results/x750_trainpipe_t12/dbgnav4_x750_trainpipe_t1",
                    f"{W}/debug_nav_v4/results/x750_trainpipe_t12/dbgnav4_x750_trainpipe_t2"],
}
for name, dirs in SETS.items():
    H, rec = {}, {}
    for d in dirs:
        with gzip.open(f"{d}/debug_hidden.jsonl.gz", "rt") as f:
            for line in f:
                r = json.loads(line)
                H[(r["episode_id"], int(r["step"]))] = (np.asarray(r["h"], np.float32), r["scene"], np.asarray(r["al"][1:]))
        for line in open(f"{d}/episodes.jsonl"):
            e = json.loads(line)
            rec[str(e["episode_id"])] = e["stop_trace"]
    X, y, sc, first, pF = [], [], [], [], []
    for eid, tr in rec.items():
        prev_blocked = False
        for i in range(len(tr) - 1):
            k = (eid, int(tr[i][0]))
            if k not in H:
                continue
            h, scene, ml = H[k]
            if 1 + int(np.argmax(ml)) != 1:
                prev_blocked = False
                continue
            b = (tr[i + 1][4] - tr[i][4]) < 0.05
            X.append(h); y.append(b); sc.append(scene); first.append(b and not prev_blocked)
            e = np.exp(ml - ml.max()); pF.append(e[0] / e.sum())
            prev_blocked = b
    X, y, sc, first, pF = np.stack(X), np.asarray(y), np.asarray(sc), np.asarray(first), np.asarray(pF)
    scores = np.zeros(len(y))
    for s in sorted(set(sc)):
        tr_m, te_m = sc != s, sc == s
        scal = StandardScaler().fit(X[tr_m])
        clf = LogisticRegression(C=0.05, max_iter=2000).fit(scal.transform(X[tr_m]), y[tr_m])
        scores[te_m] = clf.decision_function(scal.transform(X[te_m]))
    auc_all = roc_auc_score(y, scores)
    # first blocked step of each run vs free forwards (recent frames do not repeat yet)
    m_first = first | (~y)
    auc_first = roc_auc_score(y[m_first], scores[m_first])
    auc_pF = roc_auc_score(y, -pF)
    print(f"{name}: forward steps {len(y)}, blocked {int(y.sum())} | leave-one-scene-out probe on h: AUROC blocked vs free {auc_all:.3f}; "
          f"first blocked step of a run vs free {auc_first:.3f} (n_first={int(first.sum())}) | the move head's own 1 - p(F): {auc_pF:.3f}")
