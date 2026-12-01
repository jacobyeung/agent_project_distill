"""nav_v5t CPU test case: one trace-mode run of the evaluator (as the launcher runs it: worker 0 of 1, then the merge).

Same harness as stage/nav_v5/tests/test_collect_blank_v5c.py: real Habitat navmesh (CPU, render off), frames
synthesized from the pose, fake policy worker that logs every frame it is shown, fake training-side parity pass.
Episodes: the first N ids of the on-policy collection manifest (56 training scenes; never a train_cal_dev scene),
placed under a test manifest key `train_cal_dev` so the trace-mode code path runs; the trace-population gates are
patched to no-ops for this test only (they are not what is tested).

Scenario JSON keys: n_eps, max_steps, parity_episodes, blank {episode_id: [first_blank_frame_index, end_or_null]}
(frame index k = the frame after the k-th action; blank for k in [first, end)), blank_reset [episode_id ...];
a key "#k" names the k-th episode in evaluation order.
Writes <out>/result.json: status ok|raised, error, policy log, merged summary fields.
Usage: python -B trace_case.py <code_dir> <navrun_root> <out_dir> '<scenario json>'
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

code_dir, navrun_root, out_root, scen = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), json.loads(sys.argv[4])
out_root.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, navrun_root)
sys.path.insert(0, str(code_dir))
os.environ.pop("NAV_EPISODE_SLICE", None)
import navrun.sim as real_sim  # noqa: E402
import eval_nav_closed_loop as evm  # noqa: E402
import nav_v5_onpolicy as v5  # noqa: E402
from nav_dataset import ACTION_NAMES, decode_rgb_jpeg, encode_rgb_jpeg  # noqa: E402

N_EPS = int(scen.get("n_eps", 7))
MAX_STEPS = int(scen.get("max_steps", 40))
PARITY_K = int(scen.get("parity_episodes", 4))
WORKERS = int(scen.get("workers", 1))
BLANK = {str(k): v for k, v in (scen.get("blank") or {}).items()}
BLANK_RESET = {str(e) for e in (scen.get("blank_reset") or [])}
STATE = {"resets": 0, "steps": 0, "ep": None, "inject": False}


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

    def reset(self, episode, *a, **k):
        STATE["resets"] += 1
        STATE["steps"] = 0
        STATE["ep"] = str(episode.episode_id)
        return super().reset(episode, *a, **k)

    def step(self, *a, **k):
        STATE["steps"] += 1
        return super().step(*a, **k)

    def frame(self):
        # Injection only in the trace phase (after the parity replays), never in the parity replays.
        trace_phase = STATE["inject"] and STATE["resets"] > PARITY_K
        if trace_phase and STATE["steps"] == 0 and STATE["ep"] in BLANK_RESET:
            return np.zeros((self.render_px, self.render_px, 3), np.uint8)
        if trace_phase and STATE["ep"] in BLANK:
            first, end = BLANK[STATE["ep"]]
            if STATE["steps"] >= first and (end is None or STATE["steps"] < end):
                return np.zeros((self.render_px, self.render_px, 3), np.uint8)
        return synth_frame(self.position, self.heading, self.render_px)


fake_sim = types.ModuleType("navrun.sim")
fake_sim.Environment = CpuEnvironment
sys.modules["navrun.sim"] = fake_sim


def fake_model(rgb):
    m = rgb.astype(np.float32).mean() / 255.0
    s = rgb[::7, ::5].astype(np.float32).std() / 255.0
    return {"stop_logit": float(9 * s - 1.2), "move": [float(m), float(s), float(0.5 * m + s * 0.1)],
            "rem": float(10 * m + s)}


LOG = []


class FakeClient:
    def __init__(self, **kw):
        self.ready_info = {"ready": True, "fake": True, "stop_decision_mode": "prob", "suppress_stop": bool(kw.get("suppress_stop")),
                           "uses_threshold_rule": True, "stop_threshold": 0.5}
        self.pid = 0

    def reset(self, episode_id, instruction):
        self.ep, self.t = str(episode_id), 0

    def step(self, rgb_hwc, proprio, temperature=0.0):
        out = fake_model(rgb_hwc)
        p = 1.0 / (1.0 + math.exp(-out["stop_logit"]))
        al = [out["stop_logit"]] + out["move"]
        act = 0 if p >= 0.5 else 1 + int(np.argmax(out["move"]))
        LOG.append({"ep": self.ep, "t": self.t, "md5": hashlib.md5(rgb_hwc.tobytes()).hexdigest(),
                    "blank": int(rgb_hwc.max()) == 0, "phase": "trace" if STATE["resets"] > PARITY_K else "parity"})
        self.t += 1
        return {"action_id": act, "stop_prob": p, "action_probs": [p] + [(1 - p) / 3] * 3, "action_logits": al,
                "aux_polar": [0.0, 0.0, 1.0], "pred_rem_dist_m": out["rem"], "policy_ms": 1.0}

    def close(self, timeout_s=0):
        pass


evm.PolicyIPCClient = FakeClient
evm.validate_eval_bundle_for_closed_loop = lambda *a, **k: None
# Test-only: admit the training-scene test episodes under the trace path (the population gates are not under test).
evm.assert_trace_allowed = lambda *a, **k: None
evm.assert_trace_scenes_allowed = lambda *a, **k: None
evm.assert_trace_episode_ids_allowed = lambda *a, **k: None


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

coll_man = json.loads((code_dir / "manifests" / "r2rce_train_onpolicy_v5_manifest.json").read_text())
ids = [str(e) for e in coll_man["splits"][v5.COLLECT_SPLIT_KEY]["episode_ids"][:N_EPS]]
from navrun.config import Config  # noqa: E402
from navrun.episodes import load_split  # noqa: E402
from navrun.paths import R2R  # noqa: E402

eps = {str(e.episode_id): e for e in load_split("train", R2R)}
scenes = sorted({v5.scene_key(eps[i].scene) for i in ids})
assert all(s in {x.lower() for x in v5.TRAIN56_SCENES} for s in scenes), scenes
man_path = out_root / "test_manifest.json"
man_path.write_text(json.dumps({"splits": {"train_cal_dev": {
    "role": "TRAIN_CAL_DEV_CALIBRATION_ONLY", "raw_split": "train", "episode_ids": ids,
    "scene_ids": sorted({str(eps[i].scene) for i in ids})}}}))

# Parity shards for the first PARITY_K episodes in evaluation order (follower-driven demonstrations, as the v5c test).
by_scene = {}
for i in ids:
    by_scene.setdefault(eps[i].scene, []).append(i)
ordered = [i for sc in sorted(by_scene) for i in by_scene[sc]]
# Scenario keys "#k" = the k-th episode in evaluation order.
BLANK = {(ordered[int(k[1:])] if k.startswith("#") else k): v for k, v in BLANK.items()}
BLANK_RESET = {(ordered[int(k[1:])] if k.startswith("#") else k) for k in BLANK_RESET}
shards = out_root / "demo_shards"
(shards / "episodes").mkdir(parents=True, exist_ok=True)
env = CpuEnvironment(Config(render=True, rgb_px=512, step_cap=500))
recs = []
for eid in ordered[:max(PARITY_K, 4)]:
    ep = eps[eid]
    env.reset(ep)
    fol = v5.make_follower(env)
    jp, pos, hds, acts = [], [], [], []
    for t in range(35):
        a = v5.follower_action_id(fol, ep.goal)
        jp.append(encode_rgb_jpeg(env.frame(), image_size=256, quality=90))
        pos.append(env.position.copy())
        hds.append(env.heading)
        a = 0 if (t == 34 or a is None) else a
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

STATE.update(resets=0, steps=0, ep=None, inject=True)
out = out_root / "eval_out"
res = {"scenario": scen, "code_dir": str(code_dir), "ordered_ids": ordered, "parity_threshold_move_agreement":
       v5.PARITY_MIN_MOVE_AGREEMENT}
try:
    for w in range(WORKERS):
        STATE.update(resets=0, steps=0, ep=None, inject=True)
        meta = evm.evaluate_closed_loop(bundle_dir=str(out_root / "nobundle"), out_dir=out, split_key="train_cal_dev",
                                        split_manifest_path=man_path, max_steps=MAX_STEPS, image_size=256, worker_idx=w,
                                        num_workers=WORKERS, trace_stop_curve=True, parity_shard_dir=shards,
                                        parity_episodes=PARITY_K)
    res["worker_meta"] = {k: meta.get(k) for k in ("status", "parity_check", "trace_blank_end_episodes",
                                                    "trace_blank_end_count", "blank_frames_seen")}
    summ = evm.merge_worker_outputs(out_dir=out, num_workers=WORKERS, split_key="train_cal_dev", split_manifest_path=man_path,
                                    trace_stop_curve=True)
    res["summary"] = {k: summ.get(k) for k in ("num_episodes", "trace_blank_end_episodes", "trace_blank_end_count",
                                                "blank_frames_seen", "no_model_rule", "parity_checks")}
    res["status"] = "ok"
except Exception as e:  # recorded; the checker decides whether raising was expected
    res["status"] = "raised"
    res["error"] = f"{type(e).__name__}: {e}"
res["policy_log"] = LOG
(out_root / "result.json").write_text(json.dumps(res))
print("CASE_DONE", out_root.name, res["status"], res.get("error", "")[:160])
