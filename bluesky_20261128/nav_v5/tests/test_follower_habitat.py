"""nav_v5 check on real Habitat 0.2.4 (CPU navmesh mode, no rendering): shortest-path follower labels, geodesic
distances, the STOP target rule and the recorder arrays, on 3 collection episodes (training scenes only).
Usage (nav_habitat024 python): python -B test_follower_habitat.py <code_dir> <navrun_root>
"""
import json
import sys
from pathlib import Path

import numpy as np

code_dir, navrun_root = sys.argv[1], sys.argv[2]
sys.path.insert(0, navrun_root)
sys.path.insert(0, code_dir)
import nav_v5_onpolicy as v5  # noqa: E402
from nav_dataset import compute_causal_proprio  # noqa: E402
from navrun.config import Config  # noqa: E402
from navrun.episodes import load_split  # noqa: E402
from navrun.paths import R2R  # noqa: E402
from navrun.sim import Environment  # noqa: E402

man = json.loads((Path(code_dir) / "manifests" / "r2rce_train_onpolicy_v5_manifest.json").read_text())
sp = man["splits"][v5.COLLECT_SPLIT_KEY]
g4 = json.loads((Path(code_dir) / "manifests" / "r2rce_g4_split_manifest.json").read_text())
v5.assert_collect_manifest_allowed(man, v5.COLLECT_SPLIT_KEY, g4)
print("MANIFEST_SCOPE_OK", len(sp["episode_ids"]), "episodes", len(sp["scene_ids"]), "scenes")
bad = dict(man)
bad_sp = dict(sp, scene_ids=sp["scene_ids"] + ["1LXtFkjw3qL"])
try:
    v5.assert_collect_manifest_allowed({"splits": {v5.COLLECT_SPLIT_KEY: bad_sp}}, v5.COLLECT_SPLIT_KEY, g4)
    raise SystemExit("FAIL: a train_cal_dev scene was accepted")
except ValueError as e:
    print("REFUSES_CAL_SCENE_OK", str(e)[:100])
try:
    v5.assert_collect_manifest_allowed(man, "train_cal_dev", g4)
    raise SystemExit("FAIL: wrong split key accepted")
except ValueError:
    print("REFUSES_OTHER_SPLIT_OK")

eps = {e.episode_id: e for e in load_split("train", R2R)}
picked, seen = [], set()
for eid in sp["episode_ids"]:
    e = eps[eid]
    if e.scene not in seen:
        picked.append(e)
        seen.add(e.scene)
    if len(picked) == 3:
        break
v5.assert_collect_episodes_allowed(picked)
env = Environment(config=Config(render=False, step_cap=400))
rng = np.random.default_rng(0)
for ep in picked:
    # (a) following the follower from the start reaches the goal and ends with its STOP label
    env.reset(ep)
    fol = v5.make_follower(env)
    d0 = env.distance()
    labels = []
    for t in range(400):
        a = v5.follower_action_id(fol, ep.goal)
        assert a is not None, "follower failed on a demonstration start"
        a2 = v5.follower_action_id(fol, ep.goal)
        assert a == a2, "follower label is not a pure function of the state"
        labels.append(a)
        if a == 0:
            break
        env.step(v5.ACTION_NAMES[a])
    d_end = env.distance()
    print(f"FOLLOW ep={ep.episode_id} scene={ep.scene} d0={d0:.2f} steps={len(labels)} d_end={d_end:.3f} last={labels[-1]}")
    assert labels[-1] == 0 and d_end <= v5.FOLLOWER_GOAL_RADIUS_M + 1e-3, "follower did not reach the goal radius"
    # (b) a perturbed rollout (biased random actions): labels at every visited state + recorder arrays
    env.reset(ep)
    fol = v5.make_follower(env)
    rec = v5.OnPolicyRecorder(ep, v5.V4_STOP_RADIUS_M)
    sp0, sh0 = env.position.copy(), float(env.heading)
    dists = [env.distance()]
    prev = -1
    for t in range(150):
        pos, hd = env.position.copy(), float(env.heading)
        rec.add_state(b"\xff\xd8fake", pos, hd, compute_causal_proprio(sp0, sh0, pos, hd, prev), dists[t],
                      v5.follower_action_id(fol, ep.goal))
        act = int(rng.choice([1, 1, 1, 2, 3])) if t % 3 else (rec.follower[-1] if rec.follower[-1] > 0 else 1)
        before = env.position.copy()
        env.step(v5.ACTION_NAMES[act])
        disp = float(np.linalg.norm(env.position - before))
        rec.add_action(act, 0.1, 5.0, act == 1 and disp < v5.BLOCKED_FORWARD_DISP_M)
        dists.append(env.distance())
        prev = act
    arr = rec.arrays()
    m = arr["train_mask"]
    geo = arr["geodesic_m"]
    want_stop = ((geo <= 1.0) | (arr["actions"] == 0)).astype(np.float32)
    assert np.array_equal(arr["stop_target"][m], want_stop[m]), "stop_target != v4 rule on geodesic distance"
    assert np.allclose(geo[m], np.asarray(dists[:150], dtype=np.float32)[m]), "geodesic attached to the wrong step"
    # follower STOP exactly where d <= goal radius
    assert np.all((arr["actions"][m] == 0) == (geo[m] <= v5.FOLLOWER_GOAL_RADIUS_M + 1e-4)), "follower STOP != d<=0.5"
    dev = arr["ref_path_dev_m"]
    print(f"ROLLOUT ep={ep.episode_id} states={len(m)} masked={int((~m).sum())} stop_tgt={int(arr['stop_target'][m].sum())} "
          f"blocked={int(arr['blocked_forward'].sum())} dev0={dev[0]:.3f} dev_max={dev.max():.2f} "
          f"labels={np.bincount(arr['actions'][m], minlength=4).tolist()} min_d={geo[m].min():.2f}")
    assert dev[0] < 0.05, "reference-path deviation at the start must be ~0"
env.close()
print("FOLLOWER_HABITAT_TESTS_PASS")
