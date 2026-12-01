"""Lane nav_explore_1201, analysis 9: calibrate a constant turn-logit bias b for the step-750 move head (move logits
[F, L, R] + [0, b, b]) so that, on ground-truth frames, the model starts a turn after a forward step as often as the
demonstrations do. Calibrated on the 56 train_cal_dev episodes OUTSIDE closed-loop positions 0-27 (the probe's test
episodes), then reported on both sets. Files only (step-750 replay outputs, job 178411).
"""
import json
from collections import defaultdict

import numpy as np

W = "/scratch/jjyeung/orch_home_distill/bluesky_20261128"
meta = json.load(open(f"{W}/stage/debug_nav_v4/train10pct_summary.json"))
z = np.load(f"{W}/stage/debug_nav_v4/train10pct_summary.npz")
A, O = z["actions"].astype(int), z["offsets"]
acts = {str(e["episode_id"]): A[O[i]:O[i + 1]] for i, e in enumerate(meta["episodes"])}
test = {json.loads(l)["episode_id"] for l in open(f"{W}/logs/debug_nav_v4/results/x750_trainpipe_t1/episodes_union.jsonl")}
rows = [json.loads(l) for l in open(f"{W}/logs/debug_nav_v4/results/dbgnav4_r1_step750/debug_trainpath.jsonl")]
rows = [r for r in rows if r["variant"] == "val_b4"]


def stats(rs, b):
    c = defaultdict(lambda: [0, 0])
    tF = [0, 0]
    for r in rs:
        a = acts[r["episode_id"]]
        t = r["step"]
        if a[t] == 0 or t == 0:
            continue
        m = np.asarray(r["move_logits"], np.float64) + np.array([0.0, b, b])
        pm = 1 + int(np.argmax(m))
        p = a[t - 1]
        k = "cont" if a[t] == p else ("init" if p == 1 else ("term" if a[t] == 1 else "flip"))
        for kk in (k, "all"):
            c[kk][0] += int(pm == a[t]); c[kk][1] += 1
        if p == 1:
            tF[0] += int(pm in (2, 3)); tF[1] += 1
    return {k: v[0] / v[1] for k, v in c.items()}, tF[0] / max(tF[1], 1)


cal = [r for r in rows if r["episode_id"] not in test]
tst = [r for r in rows if r["episode_id"] in test]
demo_rate = np.mean([acts[r["episode_id"]][r["step"]] in (2, 3) for r in cal
                     if r["step"] > 0 and acts[r["episode_id"]][r["step"]] != 0 and acts[r["episode_id"]][r["step"] - 1] == 1])
best = None
for b in np.arange(0.0, 4.01, 0.05):
    _, rate = stats(cal, b)
    if best is None or abs(rate - demo_rate) < abs(best[1] - demo_rate):
        best = (round(float(b), 2), rate)
b = best[0]
acc_cal, r_cal = stats(cal, b)
acc_tst, r_tst = stats(tst, b)
acc0, r0 = stats(tst, 0.0)
print(f"calibration episodes {len({r['episode_id'] for r in cal})}, test episodes {len({r['episode_id'] for r in tst})}; "
      f"demonstration turn-start rate after forward (calibration) {demo_rate:.3f}")
print(f"chosen bias b = {b} (turn-start rate after forward on calibration {r_cal:.3f})")
print(f"calibration frames at b: " + " ".join(f"{k}={v:.3f}" for k, v in sorted(acc_cal.items())))
print(f"test frames at b:        " + " ".join(f"{k}={v:.3f}" for k, v in sorted(acc_tst.items())) + f" | turn-start rate {r_tst:.3f}")
print(f"test frames at b = 0:    " + " ".join(f"{k}={v:.3f}" for k, v in sorted(acc0.items())) + f" | turn-start rate {r0:.3f}")
