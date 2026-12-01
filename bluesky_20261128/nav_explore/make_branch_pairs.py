"""Lane nav_explore_1201: matched-branch pairs for the instruction test (plan rank 5), from R2R-CE TRAIN episodes of the
5 held-out training scenes (train_cal_dev) only. A pair = two episodes with different trajectories whose reference paths
arrive at node b along the same edge (a -> b) and leave b to different next nodes. Writes a small JSON shipped in the
probe's code tree (manifests/navx_branch_pairs_caldev.json). Usage: python -I -B make_branch_pairs.py <out.json>
"""
import gzip
import json
import sys
from collections import defaultdict

W = "/scratch/jjyeung/orch_home_distill/bluesky_20261128"
CAL = {"1LXtFkjw3qL", "5q7pvUzZiYa", "7y3sRwLe3Va", "VFuaQ6m2Qom", "VLzqgDo317F"}
raw = json.load(gzip.open(f"{W}/stage/nav_explore/r2r_train/train.json.gz", "rt"))["episodes"]
cal_ids = {str(e["episode_id"]) for e in json.load(open(f"{W}/stage/debug_nav_v4/train10pct_summary.json"))["episodes"]
           if e["scene"] in CAL}
eps = [e for e in raw if str(e["episode_id"]) in cal_ids]


def key(p):
    return tuple(round(v, 1) for v in p)


def scene(e):
    return e["scene_id"].split("/")[-1].split(".")[0]


by_edge = defaultdict(list)
for e in eps:
    rp = [list(map(float, p)) for p in e["reference_path"]]
    for a, b, c in zip(rp, rp[1:], rp[2:]):
        by_edge[(scene(e), key(a), key(b))].append({"episode_id": str(e["episode_id"]), "trajectory_id": str(e["trajectory_id"]),
                                                    "a": a, "b": b, "c": c})
pairs = []
for (sc, ka, kb), v in sorted(by_edge.items()):
    for i in range(len(v)):
        for j in range(i + 1, len(v)):
            if key(v[i]["c"]) != key(v[j]["c"]) and v[i]["trajectory_id"] != v[j]["trajectory_id"]:
                pairs.append({"scene": sc, "a": v[i]["a"], "b": v[i]["b"],
                              "ep_A": v[i]["episode_id"], "c_A": v[i]["c"], "ep_B": v[j]["episode_id"], "c_B": v[j]["c"]})
assert all(p["scene"] in CAL for p in pairs)
json.dump({"source": "R2R-CE train split, the 5 train_cal_dev scenes only (84 episodes of train_10pct_s0)",
           "rule": "same arrival edge a->b, different next node, different trajectory", "pairs": pairs},
          open(sys.argv[1], "w"), indent=1)
print(f"pairs {len(pairs)}, episodes {len({p['ep_A'] for p in pairs} | {p['ep_B'] for p in pairs})}")
