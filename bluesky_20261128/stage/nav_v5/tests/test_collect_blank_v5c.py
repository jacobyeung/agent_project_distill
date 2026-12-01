"""nav_v5c CPU test of the collection path when a step frame renders all black (lane nav_v5_collect_general).

Same harness as test_collect_pipeline.py (real Habitat navmesh + follower, frames synthesized from the pose, fake policy
worker). The environment renders an all-black frame from step BLANK_AT of the second collection episode onward.
Checks: (1) the collection completes; that episode ends right after the action that produced the first blank frame
(num_steps == BLANK_AT), no stored frame is blank, every stored frame equals the frame the policy saw, the policy never
saw a blank frame, positions / geodesic / follower labels replay exactly; the other episodes keep max_steps states;
the row carries v5c_blank_frame_end_step and the index meta lists the episode. (2) with the per-job limit at 0 the
same run raises (broken renderer). (3) a blank frame at reset still raises.
Usage: python -B test_collect_blank_v5c.py <code_dir> <navrun_root> <tmp_dir>
"""
import dataclasses
import hashlib
import json
import math
import os
import sys
import types
from pathlib import Path

import numpy as np

code_dir, navrun_root, tmp = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
tmp.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, navrun_root)
sys.path.insert(0, str(code_dir))
os.environ["NAV_EPISODE_SLICE"] = "0:3"
import navrun.sim as real_sim  # noqa: E402
import eval_nav_closed_loop as evm  # noqa: E402
import nav_v5_onpolicy as v5  # noqa: E402
from nav_dataset import ACTION_NAMES, decode_rgb_jpeg, encode_rgb_jpeg  # noqa: E402

BLANK_AT = 12
STATE = {"resets": 0, "steps": 0, "blank_reset": None, "blank_episode_reset": None}


def synth_frame(pos, heading, px):
    g = np.arange(px, dtype=np.float32)
    xx, yy = np.meshgrid(g, g)
    a = 40.0 * np.sin(xx * 0.37 + 3.0 * heading) + 40.0 * np.cos(yy * 0.29 + pos[0] * 2.0)
    b = 30.0 * np.sin((xx + yy) * 0.11 + pos[2] * 3.0)
    img = np.stack([128 + a, 128 + b, 128 + 0.5 * (a - b)], axis=-1)
    return np.clip(img, 0, 255).astype(np.uint8)


class CpuEnvironment(real_sim.Environment):
    def __init__(self, config=None, scenes=real_sim.SCENES):
        self.render_px = int(config.rgb_px)
        super().__init__(config=dataclasses.replace(config, render=False), scenes=scenes)

    def reset(self, *a, **k):
        STATE["resets"] += 1
        STATE["steps"] = 0
        return super().reset(*a, **k)

    def step(self, *a, **k):
        STATE["steps"] += 1
        return super().step(*a, **k)

    def frame(self):
        if STATE["blank_reset"] is not None and STATE["resets"] == STATE["blank_reset"] and STATE["steps"] == 0:
            return np.zeros((self.render_px, self.render_px, 3), np.uint8)
        if STATE["blank_episode_reset"] is not None and STATE["resets"] == STATE["blank_episode_reset"] \
                and STATE["steps"] >= BLANK_AT:
            return np.zeros((self.render_px, self.render_px, 3), np.uint8)
        return synth_frame(self.position, self.heading, self.render_px)


fake_sim = types.ModuleType("navrun.sim")
fake_sim.Environment = CpuEnvironment
sys.modules["navrun.sim"] = fake_sim


def fake_model(rgb):
    m = rgb.astype(np.float32).mean() / 255.0
    s = rgb[::7, ::5].astype(np.float32).std() / 255.0
    return {"stop_logit": float(5 * m - 2.6 + s), "move": [float(m), float(s), float(0.5 * m + s * 0.1)],
            "rem": float(10 * m + s)}


LOG = []


class FakeClient:
    def __init__(self, **kw):
        self.ready_info = {"ready": True, "fake": True}
        self.pid = 0

    def reset(self, episode_id, instruction):
        self.ep, self.t = str(episode_id), 0

    def step(self, rgb_hwc, proprio, temperature=0.0):
        out = fake_model(rgb_hwc)
        p = 1.0 / (1.0 + math.exp(-out["stop_logit"]))
        al = [out["stop_logit"]] + out["move"]
        act = 0 if p >= 0.5 else 1 + int(np.argmax(out["move"]))
        LOG.append({"ep": self.ep, "t": self.t, "md5": hashlib.md5(rgb_hwc.tobytes()).hexdigest(),
                    "blank": int(rgb_hwc.max()) == 0, "act": act})
        self.t += 1
        return {"action_id": act, "stop_prob": p, "action_probs": [p] + [(1 - p) / 3] * 3, "action_logits": al,
                "aux_polar": [0.0, 0.0, 1.0], "pred_rem_dist_m": out["rem"], "policy_ms": 1.0}

    def close(self, timeout_s=0):
        pass


evm.PolicyIPCClient = FakeClient
evm.validate_eval_bundle_for_closed_loop = lambda *a, **k: None


def fake_trainside(bundle_dir, worker_python, worker_pythonpath, cvd, shard_dir, episode_ids, allowed_scenes, out,
                   timeout_s=900.0):
    idx = json.loads((Path(shard_dir) / "index.json").read_text())
    by = {e["episode_id"]: e for e in idx["episodes"]}
    with open(out, "w") as f:
        for eid in episode_ids:
            with np.load(Path(shard_dir) / by[eid]["shard_relpath"]) as z:
                jb, off, acts = z["jpeg_bytes"], z["jpeg_offsets"], z["actions"]
            for t in range(len(acts)):
                o = fake_model(decode_rgb_jpeg(jb[off[t]:off[t + 1]].tobytes(), image_size=256))
                f.write(json.dumps({"episode_id": eid, "step": t, "stop_logit": o["stop_logit"],
                                    "move_argmax": 1 + int(np.argmax(o["move"])), "pred_rem_m": o["rem"]}) + "\n")


v5.run_parity_trainside = fake_trainside

man_path = code_dir / "manifests" / "r2rce_train_onpolicy_v5_manifest.json"
man = json.loads(man_path.read_text())
ids = man["splits"][v5.COLLECT_SPLIT_KEY]["episode_ids"][:3]
from navrun.config import Config  # noqa: E402
from navrun.episodes import load_split  # noqa: E402
from navrun.paths import R2R  # noqa: E402

eps = {e.episode_id: e for e in load_split("train", R2R)}
shards = tmp / "demo_shards"
(shards / "episodes").mkdir(parents=True, exist_ok=True)
env = CpuEnvironment(Config(render=True, rgb_px=512, step_cap=500))
recs = []
for eid in ids:
    ep = eps[eid]
    env.reset(ep)
    fol = v5.make_follower(env)
    jp, pos, hds, acts = [], [], [], []
    for t in range(35):
        a = v5.follower_action_id(fol, ep.goal)
        jp.append(encode_rgb_jpeg(env.frame(), image_size=256, quality=90))
        pos.append(env.position.copy())
        hds.append(env.heading)
        a = 0 if t == 34 else a
        acts.append(a)
        if a == 0:
            break
        env.step(ACTION_NAMES[a])
    off = np.zeros(len(jp) + 1, dtype=np.int64)
    for i, b in enumerate(jp):
        off[i + 1] = off[i] + len(b)
    np.savez(shards / "episodes" / f"ep_{eid}.npz", jpeg_bytes=np.frombuffer(b"".join(jp), dtype=np.uint8),
             jpeg_offsets=off, actions=np.asarray(acts), positions=np.asarray(pos, np.float32),
             headings=np.asarray(hds, np.float32), proprio=np.zeros((len(jp), 8), np.float32),
             aux_polar=np.zeros((len(jp), 3), np.float32), polar_valid=np.ones(len(jp), np.float32))
    recs.append({"episode_id": eid, "trajectory_id": ep.trajectory_id, "scene": ep.scene, "instruction": ep.instruction,
                 "num_steps": len(jp), "shard_relpath": f"episodes/ep_{eid}.npz"})
env.close()
(shards / "index.json").write_text(json.dumps({"schema": "r2rce_e2e_causal_shards_v1", "episodes": recs}))
(shards / "DONE.json").write_text(json.dumps({"status": "DONE"}))

MAX_STEPS = 40
common = dict(bundle_dir=str(tmp / "nobundle"), split_key=v5.COLLECT_SPLIT_KEY, split_manifest_path=man_path,
              max_steps=MAX_STEPS, image_size=256, worker_idx=0, num_workers=1, parity_shard_dir=shards, parity_episodes=2)

# The evaluator resets: 2 parity replays, then the 3 collection episodes. Blank from step BLANK_AT of collection ep 2.
# ---- (1) collection completes; the blank episode ends early ----
STATE.update(resets=0, blank_episode_reset=None, blank_reset=None)
LOG.clear()
r0 = STATE["resets"]
STATE["blank_episode_reset"] = r0 + 2 + 2  # resets are counted inside the run (parity 1, 2; collection 3, 4, 5)
out = tmp / "collect_out"
shard_out = out / "onpolicy_shard"
meta = evm.evaluate_closed_loop(**dict(common, out_dir=out, collect_onpolicy_dir=shard_out))
assert meta["parity_check"]["pass"] is True, meta["parity_check"]
idx = json.loads((shard_out / "index.json").read_text())
assert idx["num_episodes"] == 3
blank_ep = idx["collection"]["episode_ids"][1]
assert idx["collection"]["blank_frame_end_episodes"] == [blank_ep], idx["collection"]["blank_frame_end_episodes"]
coll = [r for r in LOG if True][-(MAX_STEPS + BLANK_AT + MAX_STEPS):]
by_ep = {}
for r in coll:
    by_ep.setdefault(r["ep"], []).append(r)
assert not any(r["blank"] for r in LOG), "the policy was shown a blank frame"
rows = {json.loads(l)["episode_id"]: json.loads(l) for l in (out / "w0_episodes.jsonl").read_text().splitlines()}
env2 = CpuEnvironment(Config(render=True, rgb_px=512, step_cap=500))
STATE["blank_episode_reset"] = None
for rec in idx["episodes"]:
    with np.load(shard_out / rec["shard_relpath"]) as z:
        arr = {k: z[k] for k in z.files}
    n = len(arr["actions"])
    want = BLANK_AT if rec["episode_id"] == blank_ep else MAX_STEPS
    assert n == rec["num_steps"] == want == len(by_ep[rec["episode_id"]]), (rec["episode_id"], n, want)
    assert rows[rec["episode_id"]]["v5c_blank_frame_end_step"] == (BLANK_AT if rec["episode_id"] == blank_ep else None)
    assert rows[rec["episode_id"]]["steps"] == n
    seen = by_ep[rec["episode_id"]]
    for t in range(n):
        fr = decode_rgb_jpeg(arr["jpeg_bytes"][arr["jpeg_offsets"][t]:arr["jpeg_offsets"][t + 1]].tobytes(), image_size=256)
        assert int(fr.max()) > 0, f"blank frame stored at t={t}"
        assert hashlib.md5(fr.tobytes()).hexdigest() == seen[t]["md5"], f"frame/state misaligned at t={t}"
    ep = eps[rec["episode_id"]]
    env2.reset(ep)
    fol = v5.make_follower(env2)
    for t in range(n):
        assert np.allclose(env2.position, arr["positions"][t], atol=1e-4), f"position misaligned at t={t}"
        assert abs(env2.distance() - float(arr["geodesic_m"][t])) < 1e-3, f"geodesic misaligned at t={t}"
        assert v5.follower_action_id(fol, ep.goal) == int(arr["actions"][t]), f"follower label misaligned at t={t}"
        env2.step(ACTION_NAMES[int(arr["policy_actions"][t])])
    print(f"EPISODE_OK {rec['episode_id']} n={n} blank_end={rows[rec['episode_id']]['v5c_blank_frame_end_step']}")
env2.close()
print("BLANK_END_OK", blank_ep, "num_steps", BLANK_AT)

# ---- (2) per-job limit: more blank-ended episodes than allowed raises ----
evm.COLLECT_BLANK_END_MAX_EPISODES = 0
STATE.update(resets=0)
STATE["blank_episode_reset"] = 4
try:
    evm.evaluate_closed_loop(**dict(common, out_dir=tmp / "collect_out_limit", collect_onpolicy_dir=tmp / "collect_out_limit" / "onpolicy_shard"))
    raise SystemExit("FAIL: blank-ended episode beyond the limit accepted")
except RuntimeError as e:
    assert "renderer is broken" in str(e), e
    print("LIMIT_RAISES_OK", str(e)[:100])
evm.COLLECT_BLANK_END_MAX_EPISODES = 5

# ---- (3) blank frame at reset still raises ----
STATE.update(resets=0, blank_episode_reset=None, blank_reset=3)
try:
    evm.evaluate_closed_loop(**dict(common, out_dir=tmp / "collect_out_reset", collect_onpolicy_dir=tmp / "collect_out_reset" / "onpolicy_shard"))
    raise SystemExit("FAIL: blank reset frame accepted")
except RuntimeError as e:
    assert "at episode reset" in str(e), e
    print("RESET_BLANK_RAISES_OK", str(e)[:100])
print("COLLECT_BLANK_V5C_TESTS_PASS")
