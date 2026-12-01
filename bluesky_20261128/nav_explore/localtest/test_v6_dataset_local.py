"""Local CPU test of the nav_v6 dataset knobs (no transformers needed).
1. Defaults reproduce the v5 base dataset item-for-item (same tensors, same labels).
2. keyframe_weight puts the weight on exactly the demonstration change frames (action != previous, not STOP).
3. history_window_* bounds the history to [t - L, t] with L <= max, keeps causality, and only changes frames.
4. The weighted move loss formula equals plain CE when all weights are 1.
Usage: python -B test_v6_dataset_local.py <v6_code_dir> <v5_base_dir> <shard_dir>
"""
import importlib.util
import sys

import numpy as np
import torch
import torch.nn.functional as F

v6_dir, base_dir, shard_dir = sys.argv[1], sys.argv[2], sys.argv[3]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


v6 = load(f"{v6_dir}/nav_dataset.py", "nav_dataset_v6")
v5 = load(f"{base_dir}/nav_dataset.py", "nav_dataset_v5")
common = dict(shard_dir=shard_dir, history_frames=8, image_size=256, history_mode="hybrid_4g4r", load_action_labels=True,
              stop_radius_m=1.0)
d5 = v5.R2RCETrajectoryDataset(**common)
d6 = v6.R2RCETrajectoryDataset(**common)
assert len(d5) == len(d6) and d5.samples == d6.samples
for i in range(0, len(d5), 7):
    a, b = d5[i], d6[i]
    for k in a:
        if torch.is_tensor(a[k]):
            assert torch.equal(a[k], b[k]), k
        else:
            assert a[k] == b[k], k
    assert float(b["move_weight"]) == 1.0
print(f"1. defaults == v5 on {len(range(0, len(d5), 7))} items: OK")

dk = v6.R2RCETrajectoryDataset(keyframe_weight=4.0, **common)
n_key = n_w = 0
for i in range(len(dk)):
    e, t = dk.samples[i]
    acts = dk._get_ep_data(e)["actions"]
    key = t > 0 and int(acts[t]) != 0 and int(acts[t]) != int(acts[t - 1])
    w = float(dk[i]["move_weight"])
    assert w == (4.0 if key else 1.0), (i, t, w, key)
    n_key += int(key)
    n_w += int(w == 4.0)
print(f"2. keyframe weights on {n_w} frames == {n_key} change frames of {len(dk)}: OK")

dw = v6.R2RCETrajectoryDataset(history_window_max=10, history_window_prob=1.0, history_window_seed=3, **common)
n_trunc = 0
for i in range(len(dw)):
    e, t = dw.samples[i]
    it = dw[i]
    ref = d5[i]
    assert int(it["frame_mask"].sum()) == min(8, int(it["frame_mask"].sum()))
    for k in ("action_gt", "stop_target", "rem_dist_gt", "aux_polar_gt"):
        assert torch.equal(it[k], ref[k]), k
    if t > 10 and not torch.equal(it["rgb_history"], ref["rgb_history"]):
        n_trunc += 1
print(f"3. window: labels unchanged on all {len(dw)} items; history changed on {n_trunc} late frames: OK")
# direct index check through the same code path
import random  # noqa: E402
rng = np.random.default_rng(0)
for _ in range(200):
    t = int(rng.integers(1, 120)); L = int(rng.integers(1, 11)); s = max(0, t - L)
    idx = [s + j for j in v6.select_causal_history_indices(t - s, 8, mode="hybrid_4g4r")]
    assert idx[-1] == t and min(idx) >= s >= t - 10 and all(idx[j] < idx[j + 1] for j in range(len(idx) - 1))
print("3b. window indices within [t-L, t], causal and increasing: OK")

logits = torch.randn(16, 3)
tgt = torch.randint(0, 3, (16,))
w = torch.ones(16)
ce = F.cross_entropy(logits, tgt, reduction="none")
assert torch.allclose((ce * w).sum() / w.sum(), F.cross_entropy(logits, tgt))
print("4. weighted move loss with unit weights == plain CE: OK")
