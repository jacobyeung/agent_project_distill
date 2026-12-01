"""nav_v5 (lane spatial_v2_v11/nav_v5_onpolicy_test): corrected evaluator frames, the frame-path parity check, the
on-policy collector and the no-model reference rule. Runs inside the evaluator process (nav_habitat024, Python 3.9).

1. Frames (`TrainFramePipelineEnv`): the evaluator renders at 512 px and passes every frame through
   `nav_dataset.encode_rgb_jpeg(256, q90)` + `decode_rgb_jpeg`, the exact write/read path of the training shards.
   `--frame-pipeline native` keeps the old 256 px native render for reproducing earlier numbers only.
2. Parity check (`run_parity_check`): at the start of every train_cal_dev / collection job, K ground-truth training
   trajectories are replayed through the evaluator's input path (this env wrapper + PolicyIPCClient + worker) and
   compared frame by frame with the training-side validation code on the stored shard frames
   (`nav_v5_trainpath_check.py`, run before the worker loads). Fails closed.
3. Collector (`OnPolicyRecorder`): the policy acts (greedy move argmax, STOP suppressed); every visited state is
   stored in the training shard format plus the simulator's geodesic distance to the goal, the shortest-path
   follower's action at that state (labels only; never an input and never executed) and the v4 STOP target computed
   from the geodesic distance. Only the 56 training scenes are accepted (by construction).
4. No-model reference rule (`no_model_walk_rule`): STOP at the first step with >= 8.76 m walked (the median ground-
   truth path length of the 998 v4 training episodes), computed on the same trajectories as the model's numbers.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import numpy as np

COLLECT_SPLIT_KEY = "train_onpolicy_v5"
COLLECT_SPLIT_ROLE = "TRAIN_ONPOLICY_COLLECTION_ONLY"
TRAIN_CAL_DEV_SPLIT_KEY = "train_cal_dev"
TRAIN_CAL_DEV_SCENES = ("1LXtFkjw3qL", "5q7pvUzZiYa", "7y3sRwLe3Va", "VFuaQ6m2Qom", "VLzqgDo317F")
# The 56 scenes of the v4 training set (train_10pct_s0 minus the 5 train_cal_dev scenes).
TRAIN56_SCENES = (
    "17DRP5sb8fy", "1pXnuDYAj8r", "29hnd4uzFmX", "2n8kARJN3HM", "5LpN3gDmAk7", "759xd9YjKW5", "82sE5b5pLXE",
    "8WUmhLawc2A", "B6ByNegPMKs", "D7G3Y4RVNrH", "D7N2EKCX4Sj", "E9uDoFAP3SH", "EDJbREhghzL", "GdvgFV5R1Z5",
    "HxpKQynjfin", "JF19kD82Mey", "JeFG25nYj2p", "JmbYfDe2QKZ", "PX4nDJXEHrG", "Pm6F8kyY3z2", "PuKPg4mmafe",
    "S9hNv5qa7GM", "SN83YJsR3w2", "ULsKaCPVFJR", "Uxmj2M2itWa", "V2XKFyX4ASd", "VVfe2KiqLaN", "Vvot9Ly1tCj",
    "VzqfbhrpDEA", "XcA2TqTSSAj", "YmJkqBEsHnH", "ZMojNkEp431", "aayBHfsNo7d", "ac26ZMwG7aT", "b8cTxDM8gDG",
    "cV4RVeZvu5T", "dhjEzFoUFzH", "e9zR4mvMWw7", "gTV8FGcVJC9", "gZ6f7yhEvPG", "i5noydFURQK", "jh4fc5c5qoQ",
    "kEZ7cmS4wCh", "mJXqzFtmKg4", "p5wJjkQkbXX", "pRbA3pwrgk9", "qoiz87JEwZ2", "r1Q1Z4BcV1o", "r47D5H71a5s",
    "rPc6DW4iMge", "s8pcmisQ38h", "sKLMLpTHeUy", "sT4fr6TAbpF", "uNb9QFRL6hY", "ur6pFq6Qu1A", "vyrNrziPKCB",
)
_TRAIN56_LC = frozenset(s.lower() for s in TRAIN56_SCENES)
_CAL_LC = frozenset(s.lower() for s in TRAIN_CAL_DEV_SCENES)
assert len(TRAIN56_SCENES) == 56 and not (_TRAIN56_LC & _CAL_LC)

TRAIN_RENDER_PX = 512  # nav_dataset.render_r2rce_shards: Config(rgb_px=512)
TRAIN_JPEG_QUALITY = 90
FRAME_PIPELINE_TRAIN = "train_512_pil_bilinear_jpeg90"
FRAME_PIPELINE_NATIVE = "native"
FRAME_PIPELINES = (FRAME_PIPELINE_TRAIN, FRAME_PIPELINE_NATIVE)
FOLLOWER_GOAL_RADIUS_M = 0.5  # navrun.sim.Environment.follower default (also VLN-CE's shortest-path goal radius)
V4_STOP_RADIUS_M = 1.0  # v4 soft-STOP radius (nav_dataset.soft_stop_targets, --stop-radius-m 1.0)
NO_MODEL_WALK_M = 8.76  # median ground-truth path length of the 998 v4 training episodes (training data only)
BLOCKED_FORWARD_DISP_M = 0.125  # evaluator collision rule: a forward that moves < half a step is blocked
SUCCESS_RADIUS_M = 3.0
ONPOLICY_SHARD_SCHEMA = "r2rce_onpolicy_shards_v5"
ACTION_NAMES = ("stop", "forward", "turn_left", "turn_right")

# Parity check thresholds (evaluator input path vs training validation code on the same trajectories). The debug lane
# measured path D (512 px + training resize/JPEG) at |d stop_logit| median 0.000 / p90 0.016, move agreement 0.996,
# PSNR 44.9 dB, and the old native path C at 0.094 / 0.547, 0.829, 29.9 dB; the bars sit between the two.
PARITY_MAX_ABS_DSTOP_LOGIT_MEDIAN = 0.03
PARITY_MAX_ABS_DSTOP_LOGIT_P90 = 0.15
PARITY_MIN_MOVE_AGREEMENT = 0.97
PARITY_MAX_ABS_DREM_MEDIAN_M = 0.15
PARITY_MIN_PSNR_MEDIAN_DB = 38.0
PARITY_MAX_POS_ERR_M = 0.01


def ordered_ids_sha256(ids: Sequence[str]) -> str:
    """Same convention as eval_nav_closed_loop.ordered_id_sha256 (UTF-8 ids, each LF-terminated)."""
    return hashlib.sha256("".join(str(i) + "\n" for i in ids).encode()).hexdigest()


def scene_key(scene: object) -> str:
    name = Path(str(scene)).name
    if name.lower().endswith(".glb"):
        name = name[: -len(".glb")]
    return name.lower()


def _log(msg: str) -> None:
    print(f"[nav_v5 {time.strftime('%H:%M:%SZ', time.gmtime())}] {msg}", flush=True)


# ---------------------------------------------------------------- episode slice (both splits that allow it) ----------
def apply_episode_slice(ep_ids: Sequence[str], split_key: str) -> List[str]:
    """NAV_EPISODE_SLICE="a:b" keeps ep_ids[a:b] (train_cal_dev and the collection split only); unset = unchanged."""
    sl = os.environ.get("NAV_EPISODE_SLICE", "").strip()
    ids = [str(e) for e in ep_ids]
    if not sl:
        return ids
    if split_key not in (TRAIN_CAL_DEV_SPLIT_KEY, COLLECT_SPLIT_KEY):
        raise ValueError(f"NAV_EPISODE_SLICE is only allowed on {TRAIN_CAL_DEV_SPLIT_KEY} / {COLLECT_SPLIT_KEY}")
    a_s, b_s = sl.split(":")
    a, b = int(a_s), int(b_s)
    if not (0 <= a < b <= len(ids)):
        raise ValueError(f"NAV_EPISODE_SLICE={sl!r} out of range for {len(ids)} episodes")
    return ids[a:b]


# ---------------------------------------------------------------- 1. corrected frames ------------------------------
class TrainFramePipelineEnv:
    """Wraps navrun.sim.Environment rendered at 512 px: every frame from reset()/step() goes through
    nav_dataset.encode_rgb_jpeg(image_size, q90) and decode_rgb_jpeg, exactly as the training shards were written and
    read. `last_jpeg` keeps the bytes of the current frame (the collector stores them unchanged)."""

    def __init__(self, inner, image_size: int) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_size", int(image_size))
        object.__setattr__(self, "last_jpeg", None)
        object.__setattr__(self, "frame_pipeline", FRAME_PIPELINE_TRAIN)
        if int(getattr(inner.config, "rgb_px", -1)) != TRAIN_RENDER_PX:
            raise ValueError(f"TrainFramePipelineEnv needs a {TRAIN_RENDER_PX} px render, got {inner.config.rgb_px}")

    def _conv(self, rgb):
        if rgb is None:
            object.__setattr__(self, "last_jpeg", None)
            return rgb
        from nav_dataset import decode_rgb_jpeg, encode_rgb_jpeg

        blob = encode_rgb_jpeg(np.ascontiguousarray(rgb), image_size=self._size, quality=TRAIN_JPEG_QUALITY)
        object.__setattr__(self, "last_jpeg", blob)
        return decode_rgb_jpeg(blob, image_size=self._size)

    def reset(self, episode):
        return self._conv(self._inner.reset(episode))

    def step(self, action):
        return self._conv(self._inner.step(action))

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_inner"), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_inner"), name, value)


def render_px_for(frame_pipeline: str, image_size: int) -> int:
    if frame_pipeline not in FRAME_PIPELINES:
        raise ValueError(f"frame_pipeline must be one of {FRAME_PIPELINES}, got {frame_pipeline!r}")
    return TRAIN_RENDER_PX if frame_pipeline == FRAME_PIPELINE_TRAIN else int(image_size)


# ---------------------------------------------------------------- 3. collection scope --------------------------------
def assert_collect_manifest_allowed(manifest: dict, split_key: str, g4_manifest: dict) -> None:
    """Fail closed unless the split is the frozen on-policy collection split: role, raw train split, every scene one of
    the 56 training scenes, every episode a train_10pct_s0 episode outside the train_cal_dev ids and scenes."""
    from eval_nav_closed_loop import TRAIN_CAL_DEV_EPISODE_IDS  # frozen 84 ids

    problems: List[str] = []
    if split_key != COLLECT_SPLIT_KEY:
        problems.append(f"split_key={split_key!r} (need {COLLECT_SPLIT_KEY!r})")
    entry = manifest.get("splits", {}).get(split_key, {})
    entry = entry if isinstance(entry, dict) else {}
    if entry.get("role") != COLLECT_SPLIT_ROLE:
        problems.append(f"role={entry.get('role')!r}")
    if entry.get("raw_split") != "train":
        problems.append(f"raw_split={entry.get('raw_split')!r}")
    sc = entry.get("scene_ids")
    if not isinstance(sc, list) or not sc:
        problems.append("scene_ids missing")
    else:
        bad = sorted({str(s) for s in sc if scene_key(s) not in _TRAIN56_LC})
        if bad:
            problems.append(f"scenes outside the 56 training scenes: {bad[:10]}")
    ids = entry.get("episode_ids")
    if not isinstance(ids, list) or not ids:
        problems.append("episode_ids missing")
    else:
        ids = [str(e) for e in ids]
        if len(set(ids)) != len(ids):
            problems.append("duplicate episode_ids")
        parent = {str(e) for e in g4_manifest["splits"]["train_10pct_s0"]["episode_ids"]}
        outside = sorted(set(ids) - parent)
        if outside:
            problems.append(f"episode_ids outside train_10pct_s0: {outside[:10]}")
        cal = sorted(set(ids) & set(TRAIN_CAL_DEV_EPISODE_IDS))
        if cal:
            problems.append(f"train_cal_dev episode_ids: {cal[:10]}")
        eps_sc = entry.get("episode_scenes") or {}
        bad_ep = sorted(e for e in ids if scene_key(eps_sc.get(e, "")) not in _TRAIN56_LC)
        if bad_ep:
            problems.append(f"episodes without a training scene: {bad_ep[:10]}")
    if problems:
        raise ValueError("on-policy collection refused: " + "; ".join(problems))


def assert_collect_episodes_allowed(episodes: Sequence[object]) -> None:
    """Every LOADED episode must come from one of the 56 training scenes (never train_cal_dev, never eval scenes)."""
    bad = sorted({str(ep.scene) for ep in episodes if scene_key(ep.scene) not in _TRAIN56_LC})
    if bad or not len(episodes):
        raise ValueError(f"on-policy collection refuses {len(episodes)} episodes with scenes outside the 56: {bad[:10]}")


# ---------------------------------------------------------------- follower labels -----------------------------------
def make_follower(env, goal_radius: float = FOLLOWER_GOAL_RADIUS_M):
    """habitat_sim GreedyGeodesicFollower on the env's own pathfinder and agent, without its thrashing memory, so each
    label is a pure function of the current state (the agent executes the policy's actions, not the follower's)."""
    hs = env.hs
    return hs.nav.GreedyGeodesicFollower(
        env.pathfinder, env.agent, goal_radius=float(goal_radius), stop_key="stop", forward_key="forward",
        left_key="turn_left", right_key="turn_right", fix_thrashing=False,
    )


def follower_action_id(follower, goal) -> Optional[int]:
    """Shortest-path follower action at the agent's CURRENT state (0 stop, 1 forward, 2 left, 3 right); None when the
    follower cannot produce one (no path / error), which masks that state out of training."""
    try:
        key = follower.next_action_along(np.asarray(goal, dtype=np.float32))
    except Exception:  # habitat_sim.errors.GreedyFollowerError and navmesh failures
        return None
    if key is None or key not in ACTION_NAMES:
        return None
    return ACTION_NAMES.index(key)


def point_to_polyline_m(p: np.ndarray, poly: Sequence[Sequence[float]]) -> float:
    """3-D distance from p to the reference-path polyline (piecewise linear between waypoints)."""
    pts = np.asarray(poly, dtype=np.float64)
    q = np.asarray(p, dtype=np.float64)
    if pts.ndim != 2 or len(pts) == 0:
        return float("nan")
    if len(pts) == 1:
        return float(np.linalg.norm(q - pts[0]))
    a, b = pts[:-1], pts[1:]
    ab = b - a
    den = np.maximum((ab * ab).sum(1), 1e-12)
    t = np.clip(((q - a) * ab).sum(1) / den, 0.0, 1.0)
    proj = a + t[:, None] * ab
    return float(np.min(np.linalg.norm(q - proj, axis=1)))


# ---------------------------------------------------------------- 3. collector --------------------------------------
class OnPolicyRecorder:
    """One episode's on-policy states, in the training shard format plus the on-policy labels.

    Per state t (the observation the policy saw BEFORE choosing its action at t):
      jpeg bytes, position, heading, proprio (compute_causal_proprio, as the shards), geodesic distance to the goal,
      follower action, executed policy action, p_stop / predicted remaining distance (diagnostics only), blocked flag of
      the executed action, distance to the reference path. Label arrays: `actions` = follower action (the move/STOP
      label), `geodesic_m` (remaining-distance target), `stop_target` (v4 rule on the geodesic distance), `train_mask`.
    """

    def __init__(self, episode, stop_radius_m: float) -> None:
        self.ep = episode
        self.stop_radius_m = float(stop_radius_m)
        self.jpegs: List[bytes] = []
        self.positions: List[np.ndarray] = []
        self.headings: List[float] = []
        self.proprio: List[np.ndarray] = []
        self.geodesic: List[float] = []
        self.follower: List[int] = []
        self.follower_ok: List[bool] = []
        self.policy_act: List[int] = []
        self.p_stop: List[float] = []
        self.pred_rem: List[float] = []
        self.blocked: List[bool] = []
        self.ref_dev: List[float] = []

    def add_state(self, jpeg: bytes, pos, heading: float, proprio, geodesic_m: float, follower_act: Optional[int]) -> None:
        if not jpeg:
            raise RuntimeError("collector needs the training-pipeline JPEG bytes of every frame")
        self.jpegs.append(bytes(jpeg))
        self.positions.append(np.asarray(pos, dtype=np.float64).copy())
        self.headings.append(float(heading))
        self.proprio.append(np.asarray(proprio, dtype=np.float32).copy())
        self.geodesic.append(float(geodesic_m))
        ok = follower_act is not None and math.isfinite(float(geodesic_m))
        self.follower_ok.append(bool(ok))
        self.follower.append(int(follower_act) if follower_act is not None else -1)
        self.ref_dev.append(point_to_polyline_m(np.asarray(pos), getattr(self.ep, "reference_path", []) or []))

    def add_action(self, policy_act: int, p_stop: Optional[float], pred_rem: Optional[float], blocked: bool) -> None:
        if len(self.policy_act) != len(self.jpegs) - 1:
            raise RuntimeError("add_action must follow add_state for the same step")
        self.policy_act.append(int(policy_act))
        self.p_stop.append(float("nan") if p_stop is None else float(p_stop))
        self.pred_rem.append(float("nan") if pred_rem is None else float(pred_rem))
        self.blocked.append(bool(blocked))

    def arrays(self) -> Dict[str, np.ndarray]:
        from nav_dataset import AUX_POLAR_DIM, onpolicy_stop_targets

        n = len(self.jpegs)
        if n == 0 or len(self.policy_act) != n:
            raise RuntimeError(f"incomplete episode record: {n} states, {len(self.policy_act)} actions")
        offsets = np.zeros((n + 1,), dtype=np.int64)
        for i, b in enumerate(self.jpegs):
            offsets[i + 1] = offsets[i] + len(b)
        geo = np.asarray(self.geodesic, dtype=np.float64)
        ok = np.asarray(self.follower_ok, dtype=np.bool_) & np.isfinite(geo)
        acts = np.where(ok, np.asarray(self.follower, dtype=np.int64), 1).astype(np.int64)  # masked rows: any valid id
        geo_store = np.where(np.isfinite(geo), geo, np.nan)  # non-finite states are masked (train_mask False)
        # The v4 rule for demonstration frames (exact STOP action OR remaining distance <= radius), with the geodesic
        # distance to the goal in place of the remaining demonstration path (nav_dataset.onpolicy_stop_targets).
        stop_t = onpolicy_stop_targets(acts, geo, self.stop_radius_m)
        return {
            "jpeg_bytes": np.frombuffer(b"".join(self.jpegs), dtype=np.uint8),
            "jpeg_offsets": offsets,
            "proprio": np.stack(self.proprio, 0).astype(np.float32),
            "actions": acts,
            "aux_polar": np.zeros((n, AUX_POLAR_DIM), dtype=np.float32),
            "polar_valid": np.zeros((n,), dtype=np.float32),
            "positions": np.asarray(self.positions, dtype=np.float32),
            "headings": np.asarray(self.headings, dtype=np.float32),
            "geodesic_m": geo_store.astype(np.float32),
            "stop_target": stop_t.astype(np.float32),
            "train_mask": ok,
            "follower_ok": np.asarray(self.follower_ok, dtype=np.bool_),
            "policy_actions": np.asarray(self.policy_act, dtype=np.int64),
            "p_stop": np.asarray(self.p_stop, dtype=np.float32),
            "pred_rem_m": np.asarray(self.pred_rem, dtype=np.float32),
            "blocked_forward": np.asarray(self.blocked, dtype=np.bool_),
            "ref_path_dev_m": np.asarray(self.ref_dev, dtype=np.float32),
        }

    def save(self, shard_dir: Path) -> dict:
        arr = self.arrays()
        rel = f"episodes/ep_{self.ep.episode_id}.npz"
        path = shard_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp.npz")
        np.savez(str(tmp), **arr)
        os.replace(str(tmp), str(path))
        n = int(len(arr["actions"]))
        m = arr["train_mask"]
        blocked = arr["blocked_forward"]
        prev_blocked = np.concatenate([[False], blocked[:-1]])
        return {
            "episode_id": str(self.ep.episode_id),
            "trajectory_id": str(self.ep.trajectory_id),
            "scene": str(self.ep.scene),
            "instruction": str(self.ep.instruction),
            "num_steps": n,
            "shard_relpath": rel,
            "source": "onpolicy_v5",
            "train_states": int(m.sum()),
            "stop_target_states": int(((arr["stop_target"] > 0.5) & m).sum()),
            "follower_stop_states": int(((arr["actions"] == 0) & m).sum()),
            "follower_fail_states": int((~arr["follower_ok"]).sum()),
            "min_geodesic_m": float(np.min(arr["geodesic_m"][m])) if m.any() else None,
            "last_state_geodesic_m": float(arr["geodesic_m"][-1]) if math.isfinite(float(arr["geodesic_m"][-1])) else None,
            "off_path_1m_states": int((arr["ref_path_dev_m"] > 1.0).sum()),
            "off_path_3m_states": int((arr["ref_path_dev_m"] > 3.0).sum()),
            "policy_forward": int((arr["policy_actions"] == 1).sum()),
            "blocked_forward": int(blocked.sum()),
            "states_after_blocked_forward": int(prev_blocked.sum()),
            "policy_matches_follower": int(((arr["policy_actions"] == arr["actions"]) & m).sum()),
        }


def write_onpolicy_index(shard_dir: Path, records: Sequence[dict], meta: dict) -> dict:
    """index.json (dataset-compatible schema) + DONE.json with sha256 provenance. Episode order = collection order."""
    from nav_dataset import ACTION_NAMES as DS_ACTIONS, AUX_POLAR_DIM, PROPRIO_DIM

    scenes = sorted({r["scene"] for r in records})
    bad = sorted(s for s in scenes if scene_key(s) not in _TRAIN56_LC)
    if bad:
        raise RuntimeError(f"refusing to index scenes outside the 56 training scenes: {bad}")
    tot = lambda k: int(sum(int(r.get(k) or 0) for r in records))  # noqa: E731
    index = {
        "schema": ONPOLICY_SHARD_SCHEMA,
        "source": "onpolicy_v5",
        "action_names": list(DS_ACTIONS),
        "proprio_dim": PROPRIO_DIM,
        "aux_polar_dim": AUX_POLAR_DIM,
        "image_size": int(meta.get("image_size", 256)),
        "jpeg_quality": TRAIN_JPEG_QUALITY,
        "render_px": TRAIN_RENDER_PX,
        "frame_pipeline": FRAME_PIPELINE_TRAIN,
        "label_rules": {
            "actions": f"habitat_sim GreedyGeodesicFollower(goal_radius={FOLLOWER_GOAL_RADIUS_M}, fix_thrashing=False) at the state",
            "geodesic_m": "pathfinder geodesic distance from the state to the episode goal (remaining-distance target)",
            "stop_target": f"nav_dataset.soft_stop_targets(actions, geodesic_m, valid=1, stop_radius_m={meta.get('stop_radius_m')})",
            "train_mask": "follower produced an action and the geodesic distance is finite",
            "aux_polar": "zeros, polar_valid 0 (no demonstration lookahead exists off the demonstration path)",
        },
        "collection": meta,
        "num_episodes": len(records),
        "total_steps": tot("num_steps"),
        "totals": {k: tot(k) for k in ("train_states", "stop_target_states", "follower_stop_states",
                                        "follower_fail_states", "off_path_1m_states", "off_path_3m_states",
                                        "policy_forward", "blocked_forward", "states_after_blocked_forward",
                                        "policy_matches_follower")},
        "scenes": scenes,
        "episodes": list(records),
    }
    ip = shard_dir / "index.json"
    ip.write_text(json.dumps(index, indent=1) + "\n", encoding="utf-8")
    files = {}
    for r in records:
        h = hashlib.sha256((shard_dir / r["shard_relpath"]).read_bytes()).hexdigest()
        files[r["shard_relpath"]] = h
    done = {"status": "DONE", "schema": ONPOLICY_SHARD_SCHEMA, "num_episodes": len(records),
            "total_steps": index["total_steps"], "index_sha256": hashlib.sha256(ip.read_bytes()).hexdigest(),
            "files_sha256": files}
    (shard_dir / "DONE.json").write_text(json.dumps(done, indent=1) + "\n", encoding="utf-8")
    return index


# ---------------------------------------------------------------- 2. parity check -----------------------------------
def _stop_logit(p: float) -> float:
    p = min(max(float(p), 1e-7), 1.0 - 1e-7)
    return math.log(p / (1.0 - p))


def _psnr(a: np.ndarray, b: np.ndarray) -> float:
    d = a.astype(np.float32) - b.astype(np.float32)
    mse = float(np.mean(d * d))
    return 10.0 * math.log10(255.0 ** 2 / max(mse, 1e-6))


def pick_parity_episodes(shard_index: dict, candidate_ids: Sequence[str], k: int, max_steps: int = 10 ** 9) -> List[str]:
    """The first k of the job's own episodes that exist in the training shards and fit the env step cap."""
    have = {str(e["episode_id"]): int(e["num_steps"]) for e in shard_index["episodes"]}
    return [str(e) for e in candidate_ids if str(e) in have and have[str(e)] < int(max_steps)][: int(k)]


def run_parity_trainside(bundle_dir: str, worker_python: str, worker_pythonpath: str, cuda_visible_devices,
                         shard_dir: Path, episode_ids: Sequence[str], allowed_scenes: Sequence[str], out: Path,
                         timeout_s: float = 900.0) -> None:
    """Training-side validation code on the shard frames (nav_v5_trainpath_check.py), before the worker loads."""
    env = os.environ.copy()
    env["PYTHONPATH"] = worker_pythonpath
    env["PYTHONNOUSERSITE"] = "1"
    env["TOKENIZERS_PARALLELISM"] = "false"
    if "NAV_WORKER_LD_LIBRARY_PATH" in os.environ:
        env["LD_LIBRARY_PATH"] = os.environ["NAV_WORKER_LD_LIBRARY_PATH"]
    if cuda_visible_devices is not None:
        env["CUDA_VISIBLE_DEVICES"] = str(cuda_visible_devices)
    cmd = [worker_python, "-B", str(Path(__file__).resolve().parent / "nav_v5_trainpath_check.py"),
           "--bundle-dir", str(bundle_dir), "--shard-dir", str(shard_dir), "--out", str(out),
           "--episode-ids", ",".join(episode_ids), "--allowed-scenes", ",".join(allowed_scenes)]
    _log("parity train-side: " + " ".join(cmd))
    t0 = time.time()
    with out.with_suffix(".log").open("w") as lf:
        rc = subprocess.run(cmd, env=env, stdout=lf, stderr=subprocess.STDOUT, timeout=timeout_s).returncode
    _log(f"parity train-side rc={rc} in {time.time() - t0:.1f}s")
    if rc != 0:
        raise RuntimeError(f"parity check: training-side pass failed rc={rc} (see {out.with_suffix('.log')})")


def run_parity_evalside(env, client, episodes, shard_dir: Path, shard_index: dict, compute_causal_proprio,
                        out: Path) -> None:
    """Replays the shard's ground-truth actions through the evaluator's own input path (env wrapper -> IPC client ->
    worker) and records the worker outputs, the pose error against the shard poses and the PSNR against the shard frame."""
    from nav_dataset import decode_rgb_jpeg

    by_id = {str(e["episode_id"]): e for e in shard_index["episodes"]}
    with out.open("w", encoding="utf-8") as f:
        for ep in episodes:
            meta = by_id[str(ep.episode_id)]
            with np.load(shard_dir / meta["shard_relpath"], allow_pickle=False) as z:
                sh = {k: z[k] for k in ("jpeg_bytes", "jpeg_offsets", "actions", "positions", "headings")}
            if str(meta["instruction"]).strip() != str(ep.instruction).strip():
                raise RuntimeError(f"parity check: instruction differs for episode {ep.episode_id}")
            rgb = env.reset(ep)
            start_pos, start_heading = env.position.copy(), float(env.heading)
            client.reset(ep.episode_id, ep.instruction)
            prev = -1
            acts = [int(a) for a in sh["actions"]]
            for t, a in enumerate(acts):
                pos, hd = env.position.copy(), float(env.heading)
                b0, b1 = int(sh["jpeg_offsets"][t]), int(sh["jpeg_offsets"][t + 1])
                ref = decode_rgb_jpeg(sh["jpeg_bytes"][b0:b1].tobytes(), image_size=rgb.shape[0])
                proprio = compute_causal_proprio(start_pos, start_heading, pos, hd, prev)
                resp = client.step(rgb_hwc=rgb, proprio=proprio, temperature=0.0)
                al = [float(x) for x in resp["action_logits"]]
                f.write(json.dumps({
                    "episode_id": str(ep.episode_id), "step": t, "stop_prob": float(resp["stop_prob"]),
                    "move_argmax": 1 + int(np.argmax(al[1:])), "pred_rem_m": resp.get("pred_rem_dist_m"),
                    "pos_err_m": float(np.linalg.norm(pos - sh["positions"][t].astype(np.float64))),
                    "psnr_db": round(_psnr(rgb, ref), 3),
                }) + "\n")
                if a == 0:
                    break
                rgb = env.step(ACTION_NAMES[a])
                prev = a


def compare_parity(train_jsonl: Path, eval_jsonl: Path) -> dict:
    tr = {}
    for ln in train_jsonl.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            r = json.loads(ln)
            tr[(str(r["episode_id"]), int(r["step"]))] = r
    n_train_lines = sum(1 for ln in train_jsonl.read_text(encoding="utf-8").splitlines() if ln.strip())
    ev = [json.loads(ln) for ln in eval_jsonl.read_text(encoding="utf-8").splitlines() if ln.strip()]
    keys = [(str(r["episode_id"]), int(r["step"])) for r in ev]
    # Identical UNIQUE (episode, step) sets on both sides; every compared value finite; remaining distance on both sides.
    if not ev or len(set(keys)) != len(keys) or n_train_lines != len(tr) or set(keys) != set(tr):
        return {"pass": False, "failed": ["frame_sets"], "reason": f"frame sets differ: eval {len(ev)} ({len(set(keys))} unique) "
                f"train {n_train_lines} ({len(tr)} unique) missing {sorted(set(tr) - set(keys))[:5]} extra {sorted(set(keys) - set(tr))[:5]}"}
    vals = [float(r["stop_prob"]) for r in ev] + [float(tr[k]["stop_logit"]) for k in keys]
    rem_both = [(r.get("pred_rem_m"), tr[k].get("pred_rem_m")) for r, k in zip(ev, keys)]
    if any(a is None or b is None for a, b in rem_both):
        return {"pass": False, "failed": ["rem_missing"], "reason": "remaining-distance prediction missing on one side"}
    vals += [float(a) for a, _ in rem_both] + [float(b) for _, b in rem_both] + [float(r["psnr_db"]) for r in ev]
    if not all(math.isfinite(v) for v in vals):
        return {"pass": False, "failed": ["nonfinite"], "reason": "non-finite parity value"}
    dsl = np.asarray([_stop_logit(r["stop_prob"]) - float(tr[k]["stop_logit"]) for r, k in zip(ev, keys)])
    agree = float(np.mean([int(r["move_argmax"]) == int(tr[k]["move_argmax"]) for r, k in zip(ev, keys)]))
    drem = np.asarray([abs(float(r["pred_rem_m"]) - float(tr[k]["pred_rem_m"])) for r, k in zip(ev, keys)
                       if r.get("pred_rem_m") is not None and tr[k].get("pred_rem_m") is not None])
    psnr = float(np.median([float(r["psnr_db"]) for r in ev]))
    pos_err = float(max(float(r["pos_err_m"]) for r in ev))
    res = {
        "frames": len(ev), "episodes": len({k[0] for k in keys}),
        "abs_dstop_logit_median": round(float(np.median(np.abs(dsl))), 4),
        "abs_dstop_logit_p90": round(float(np.percentile(np.abs(dsl), 90)), 4),
        "move_agreement": round(agree, 4),
        "abs_drem_median_m": round(float(np.median(drem)), 4) if drem.size else None,
        "psnr_median_db": round(psnr, 2), "pos_err_max_m": round(pos_err, 5),
        "thresholds": {"abs_dstop_logit_median": PARITY_MAX_ABS_DSTOP_LOGIT_MEDIAN,
                       "abs_dstop_logit_p90": PARITY_MAX_ABS_DSTOP_LOGIT_P90,
                       "move_agreement": PARITY_MIN_MOVE_AGREEMENT, "abs_drem_median_m": PARITY_MAX_ABS_DREM_MEDIAN_M,
                       "psnr_median_db": PARITY_MIN_PSNR_MEDIAN_DB, "pos_err_max_m": PARITY_MAX_POS_ERR_M},
    }
    fails = []
    if res["abs_dstop_logit_median"] > PARITY_MAX_ABS_DSTOP_LOGIT_MEDIAN:
        fails.append("abs_dstop_logit_median")
    if res["abs_dstop_logit_p90"] > PARITY_MAX_ABS_DSTOP_LOGIT_P90:
        fails.append("abs_dstop_logit_p90")
    if agree < PARITY_MIN_MOVE_AGREEMENT:
        fails.append("move_agreement")
    if res["abs_drem_median_m"] is not None and res["abs_drem_median_m"] > PARITY_MAX_ABS_DREM_MEDIAN_M:
        fails.append("abs_drem_median_m")
    if psnr < PARITY_MIN_PSNR_MEDIAN_DB:
        fails.append("psnr_median_db")
    if pos_err > PARITY_MAX_POS_ERR_M:
        fails.append("pos_err_max_m")
    res["failed"] = fails
    res["pass"] = not fails
    return res


# ---------------------------------------------------------------- 4. no-model reference rule ------------------------
def walk_rule_episode(trace: Sequence[Sequence[float]], stopped: bool, walk_m: float = NO_MODEL_WALK_M,
                      radius_m: float = SUCCESS_RADIUS_M) -> dict:
    """Per-episode outcome of the no-model rule on one trajectory ([step, p, rem, goal distance, path walked] rows)."""
    k = next((i for i, t in enumerate(trace) if float(t[4]) >= walk_m), None)
    if k is None:
        return {"success": False, "stops": False, "censored": bool(stopped)}
    return {"success": bool(float(trace[k][3]) < radius_m), "stops": True, "censored": False}


def no_model_walk_rule(rows: Sequence[dict], walk_m: float = NO_MODEL_WALK_M, radius_m: float = SUCCESS_RADIUS_M) -> dict:
    """SR of "STOP at the first step with >= walk_m walked" on the SAME trajectories as the model's numbers.

    Traced rows (STOP suppressed): exact. Untraced rows (the policy stopped itself): the per-episode outcome computed
    online (`v5_walk_rule`); a trajectory the model's own STOP ended before walk_m is censored and counted as a failure,
    so the SR is then a LOWER BOUND (reported with the censored count)."""
    n, succ, stops, cens = 0, 0, 0, 0
    for r in rows:
        tr = r.get("stop_trace")
        o = walk_rule_episode(tr, False, walk_m, radius_m) if tr else r.get("v5_walk_rule")
        if not o:
            continue
        n += 1
        succ += int(o["success"])
        stops += int(o["stops"])
        cens += int(o["censored"])
    return {"rule": f"STOP at the first step with >= {walk_m} m walked (median training path length)",
            "walk_m": float(walk_m), "radius_m": float(radius_m), "n_episodes": n, "successes": succ,
            "SR": (succ / n) if n else None, "stops": stops, "censored_by_model_stop": cens,
            "SR_is_lower_bound": bool(cens > 0)}
