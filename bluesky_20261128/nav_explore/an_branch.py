"""Lane nav_explore_1201, analysis 7 (files only; R2R-CE TRAIN episodes of the 56 training scenes): how often does a
demonstration pass a place where another training path leaves in a different direction (so only the instruction can
tell the policy which way to go), in the 10% subset vs the full training split?

Reference paths are sequences of navigation-graph node positions; a node is a branch node in a dataset when the
trajectories through it continue to at least two different next nodes. Reports, per dataset, the share of path nodes
(excluding the last) that are branch nodes, and the share of episodes with at least one.
Usage: python -I -B an_branch.py
"""
import gzip
import json
from collections import defaultdict

import numpy as np

W = "/scratch/jjyeung/orch_home_distill/bluesky_20261128"
CAL = {"1LXtFkjw3qL", "5q7pvUzZiYa", "7y3sRwLe3Va", "VFuaQ6m2Qom", "VLzqgDo317F"}
raw = json.load(gzip.open(f"{W}/stage/nav_explore/r2r_train/train.json.gz", "rt"))
eps = raw["episodes"] if isinstance(raw, dict) else raw
sub = {str(e["episode_id"]) for e in json.load(open(f"{W}/stage/debug_nav_v4/train10pct_summary.json"))["episodes"]}


def scene_of(e):
    return e["scene_id"].split("/")[-1].split(".")[0]


def key(p):
    return (round(p[0], 1), round(p[1], 1), round(p[2], 1))


train = [e for e in eps if scene_of(e) not in CAL]
print(f"full train episodes in the 56 scenes: {len(train)}; unique trajectories {len({e['trajectory_id'] for e in train})}; "
      f"10% subset episodes found: {sum(1 for e in train if str(e['episode_id']) in sub)}")


def stats(ds, label):
    nxt = defaultdict(set)
    seen_traj = set()
    for e in ds:
        if e["trajectory_id"] in seen_traj:
            continue
        seen_traj.add(e["trajectory_id"])
        rp = [key(p) for p in e["reference_path"]]
        for a, b in zip(rp[:-1], rp[1:]):
            nxt[(scene_of(e), a)].add(b)
    shares, any_b = [], []
    for e in ds:
        rp = [key(p) for p in e["reference_path"]]
        nodes = rp[:-1]
        if not nodes:
            continue
        nb = sum(1 for a in nodes if len(nxt[(scene_of(e), a)]) >= 2)
        shares.append(nb / len(nodes))
        any_b.append(nb > 0)
    print(f"{label:10s}: episodes {len(ds):5d}, unique trajectories {len(seen_traj):5d}, nodes per path median "
          f"{np.median([len(e['reference_path']) for e in ds]):.0f} | branch-node share of path nodes mean {np.mean(shares):.3f} "
          f"| episodes with >= 1 branch node {np.mean(any_b):.3f}")


stats([e for e in train if str(e["episode_id"]) in sub], "10% subset")
rng = np.random.default_rng(0)
trajs = sorted({e["trajectory_id"] for e in train})
for frac in (0.25, 0.5):
    keep = set(rng.choice(trajs, size=int(frac * len(trajs)), replace=False).tolist())
    stats([e for e in train if e["trajectory_id"] in keep], f"{int(frac * 100)}% trajs")
stats(train, "full")


print("\n-- stricter: decision points where trajectories ARRIVE ALONG THE SAME EDGE (a -> b) and leave b to different nodes --")


def stats_edge(ds, label):
    nxt = defaultdict(set)
    for e in ds:
        rp = [key(p) for p in e["reference_path"]]
        for a, b, c in zip(rp, rp[1:], rp[2:]):
            nxt[(scene_of(e), a, b)].add(c)
    shares, any_b = [], []
    for e in ds:
        rp = [key(p) for p in e["reference_path"]]
        if len(rp) < 3:
            continue
        nb = sum(1 for a, b in zip(rp[:-2], rp[1:-1]) if len(nxt[(scene_of(e), a, b)]) >= 2)
        shares.append(nb / (len(rp) - 2))
        any_b.append(nb > 0)
    print(f"{label:10s}: interior path nodes that are same-edge decision points, mean share {np.mean(shares):.3f}; "
          f"episodes with >= 1: {np.mean(any_b):.3f}")


stats_edge([e for e in train if str(e["episode_id"]) in sub], "10% subset")
stats_edge(train, "full")
