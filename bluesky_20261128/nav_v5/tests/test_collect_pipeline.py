"""nav_v5 end-to-end CPU test of the evaluator's collection path (nav_habitat024 python, real Habitat navmesh + real
follower + real navrun metrics; frames synthesized from the pose at 512 px because CPU mode has no renderer; the
policy worker is replaced by an in-process fake that logs exactly what it was shown).

Checks: the collector refuses non-collection splits / scenes; the parity check passes on training-pipeline frames and
FAILS on native frames; every stored state's frame bytes decode to exactly the frame the policy saw at that step;
geodesic distance / follower label / proprio are attached to the same step; STOP is suppressed; index/DONE hashes.
Usage: python -B test_collect_pipeline.py <code_dir> <navrun_root> <tmp_dir>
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
from nav_dataset import ACTION_NAMES, compute_causal_proprio, decode_rgb_jpeg, encode_rgb_jpeg  # noqa: E402


def synth_frame(pos, heading, px):
    """Deterministic pose-dependent image with fine texture (so resize/JPEG differences are visible)."""
    g = np.arange(px, dtype=np.float32)
    xx, yy = np.meshgrid(g, g)
    a = 40.0 * np.sin(xx * 0.37 + 3.0 * heading) + 40.0 * np.cos(yy * 0.29 + pos[0] * 2.0)
    b = 30.0 * np.sin((xx + yy) * 0.11 + pos[2] * 3.0)
    img = np.stack([128 + a, 128 + b, 128 + 0.5 * (a - b)], axis=-1)
    return np.clip(img, 0, 255).astype(np.uint8)


class CpuEnvironment(real_sim.Environment):
    """Real navmesh agent (CPU mode); frame() synthesizes a config.rgb_px image from the pose."""

    def __init__(self, config=None, scenes=real_sim.SCENES):
        self.render_px = int(config.rgb_px)
        super().__init__(config=dataclasses.replace(config, render=False), scenes=scenes)

    def frame(self):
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
        self.suppress = kw.get("suppress_stop")
        self.ready_info = {"ready": True, "fake": True, "suppress_stop": self.suppress}
        self.pid = 0
        self.t = 0

    def reset(self, episode_id, instruction):
        self.ep, self.t = str(episode_id), 0

    def step(self, rgb_hwc, proprio, temperature=0.0):
        out = fake_model(rgb_hwc)
        p = 1.0 / (1.0 + math.exp(-out["stop_logit"]))
        al = [out["stop_logit"]] + out["move"]
        act = 0 if p >= 0.5 else 1 + int(np.argmax(out["move"]))
        LOG.append({"ep": self.ep, "t": self.t, "md5": hashlib.md5(rgb_hwc.tobytes()).hexdigest(),
                    "proprio": [float(x) for x in proprio], "act": act})
        self.t += 1
        probs = [p] + [(1 - p) / 3] * 3
        return {"action_id": act, "stop_prob": p, "action_probs": probs, "action_logits": al,
                "aux_polar": [0.0, 0.0, 1.0], "pred_rem_dist_m": out["rem"], "policy_ms": 1.0}

    def close(self, timeout_s=0):
        pass


evm.PolicyIPCClient = FakeClient
evm.validate_eval_bundle_for_closed_loop = lambda *a, **k: None


def fake_trainside(bundle_dir, worker_python, worker_pythonpath, cvd, shard_dir, episode_ids, allowed_scenes, out,
                   timeout_s=900.0):
    """Training-side stand-in: the same fake model on the STORED shard frames (decoded as the dataset decodes)."""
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

# ---- demonstration shards for the parity check: follower paths rendered at 512 + training resize/JPEG ----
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
print("DEMO_SHARDS", [(r["episode_id"], r["scene"], r["num_steps"]) for r in recs])

common = dict(bundle_dir=str(tmp / "nobundle"), split_key=v5.COLLECT_SPLIT_KEY, split_manifest_path=man_path,
              max_steps=40, image_size=256, worker_idx=0, num_workers=1, parity_shard_dir=shards, parity_episodes=2)

# ---- refusals ----
for bad in ({"split_key": "train_cal_dev"}, {"collect_onpolicy_dir": None}, {"frame_pipeline": v5.FRAME_PIPELINE_NATIVE},
            {"temperature": 0.5}):
    kw = dict(common, collect_onpolicy_dir=tmp / "refused", out_dir=tmp / "refused_out")
    kw.update(bad)
    try:
        evm.evaluate_closed_loop(**kw)
        raise SystemExit(f"FAIL: accepted {bad}")
    except (ValueError, RuntimeError) as e:
        print("REFUSED_OK", bad, str(e)[:90])

# ---- parity must FAIL on native 256 px frames (the pre-v5 evaluator input) ----
nat_env = CpuEnvironment(Config(render=True, rgb_px=256, step_cap=500))
LOG.clear()
v5.run_parity_evalside(nat_env, FakeClient(), [eps[i] for i in ids[:2]], shards, json.loads((shards / "index.json").read_text()),
                       compute_causal_proprio, tmp / "native_parity_eval.jsonl")
fake_trainside(None, None, None, None, shards, ids[:2], None, tmp / "native_parity_train.jsonl")
res_nat = v5.compare_parity(tmp / "native_parity_train.jsonl", tmp / "native_parity_eval.jsonl")
print("NATIVE_PARITY", json.dumps({k: res_nat[k] for k in ("pass", "failed", "psnr_median_db", "abs_dstop_logit_median")}))
assert res_nat["pass"] is False, "parity check must fail on native frames"

# ---- the real collection run (train pipeline) ----
LOG.clear()
out = tmp / "collect_out"
shard_out = out / "onpolicy_shard"
meta = evm.evaluate_closed_loop(**dict(common, out_dir=out, collect_onpolicy_dir=shard_out))
pc = meta["parity_check"]
print("PARITY", json.dumps({k: pc[k] for k in ("pass", "frames", "psnr_median_db", "abs_dstop_logit_median", "move_agreement")}))
assert pc["pass"] is True
assert meta["frame_pipeline"] == v5.FRAME_PIPELINE_TRAIN and meta["render_px"] == 512 and meta["collect_onpolicy"]
idx = json.loads((shard_out / "index.json").read_text())
done = json.loads((shard_out / "DONE.json").read_text())
assert done["index_sha256"] == hashlib.sha256((shard_out / "index.json").read_bytes()).hexdigest()
assert idx["num_episodes"] == 3 and all(v5.scene_key(s) in {x.lower() for x in v5.TRAIN56_SCENES} for s in idx["scenes"])
# The collection LOG entries come after the parity replays: take the last 3 x 40 policy calls.
coll = LOG[-3 * 40:]
by_ep = {}
for r in coll:
    by_ep.setdefault(r["ep"], []).append(r)
env2 = CpuEnvironment(Config(render=True, rgb_px=512, step_cap=500))
for rec in idx["episodes"]:
    with np.load(shard_out / rec["shard_relpath"]) as z:
        arr = {k: z[k] for k in z.files}
    seen = by_ep[rec["episode_id"]]
    n = len(arr["actions"])
    assert n == len(seen) == 40, (n, len(seen))
    for t in range(n):
        fr = decode_rgb_jpeg(arr["jpeg_bytes"][arr["jpeg_offsets"][t]:arr["jpeg_offsets"][t + 1]].tobytes(), image_size=256)
        assert hashlib.md5(fr.tobytes()).hexdigest() == seen[t]["md5"], f"frame/state misaligned at t={t}"
        assert np.allclose(arr["proprio"][t], seen[t]["proprio"]), f"proprio misaligned at t={t}"
        assert arr["policy_actions"][t] != 0, "STOP not suppressed"
        assert arr["policy_actions"][t] == (seen[t]["act"] if seen[t]["act"] != 0 else arr["policy_actions"][t])
    # replay the executed policy actions in a fresh env: geodesic distance and follower label of state t
    ep = eps[rec["episode_id"]]
    env2.reset(ep)
    fol = v5.make_follower(env2)
    for t in range(n):
        assert np.allclose(env2.position, arr["positions"][t], atol=1e-4), f"position misaligned at t={t}"
        d = env2.distance()
        assert abs(d - float(arr["geodesic_m"][t])) < 1e-3, f"geodesic misaligned at t={t}"
        assert v5.follower_action_id(fol, ep.goal) == int(arr["actions"][t]), f"follower label misaligned at t={t}"
        assert float(arr["stop_target"][t]) == float(d <= 1.0 or int(arr["actions"][t]) == 0)
        env2.step(ACTION_NAMES[int(arr["policy_actions"][t])])
    print(f"EPISODE_OK {rec['episode_id']} n={n} stop_tgt={rec['stop_target_states']} blocked={rec['blocked_forward']} "
          f"off1m={rec['off_path_1m_states']} match_follower={rec['policy_matches_follower']}")
env2.close()
rows = [json.loads(l) for l in (out / "w0_episodes.jsonl").read_text().splitlines()]
assert all(len(r["v5_actions"]) == r["steps"] == len(r["v5_trace"]) for r in rows)
print("NO_MODEL_RULE", json.dumps(v5.no_model_walk_rule(rows)))
print("COLLECT_PIPELINE_TESTS_PASS")
