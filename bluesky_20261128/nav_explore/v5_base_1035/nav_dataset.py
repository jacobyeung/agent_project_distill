"""Offline teacher-forced R2R-CE trajectory sharder and strictly causal PyTorch dataset.

Two cleanly separated stages (zero external depth/click/geometry teachers):
  1. Offline Habitat shard renderer (`render_r2rce_shards`, runs in `nav_habitat024`):
     Replays official R2R-CE `train_gt.json.gz` actions for episodes in the frozen
     `train_10pct_s0` split manifest (verified 0.0 m replay error in Habitat 0.2.4),
     saving compact JPEG-encoded RGB frames + strictly causal ego-frame proprioception
     + discrete GT action labels + optional offline lookahead polar subgoal targets.
  2. Causal PyTorch Dataset (`R2RCETrajectoryDataset`, runs in `sam3_capretry_native_v1`):
     Loads rendered shards with strict temporal causality (`t_hist <= t_now`, zero future
     leakage) for end-to-end training of `Qwen3.5NavPolicy` (`N0`, `N1`, `Spatial-V2`).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image

ACTION_NAMES: Tuple[str, ...] = ("stop", "forward", "turn_left", "turn_right")
ACTION_TO_ID: Dict[str, int] = {name: i for i, name in enumerate(ACTION_NAMES)}
NUM_ACTIONS: int = 4
PROPRIO_DIM: int = 8  # [dx_start, dz_start, sin_dyaw_start, cos_dyaw_start, prev_action_onehot(4)]
AUX_POLAR_DIM: int = 3  # [log1p(r_m), sin(yaw_rel), cos(yaw_rel)]

DEFAULT_SPLIT_MANIFEST = Path(
    "/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/manifests/r2rce_g4_split_manifest.json"
)
B15_NAVRUN = Path("/scratch/jjyeung/preserved_20261128/b15_vla/navrun")


def wrap_angle_rad(angle: float) -> float:
    return math.atan2(math.sin(angle), math.cos(angle))


def select_causal_history_indices(
    step_idx: int,
    history_frames: int = 8,
    mode: str = "uniform",
) -> List[int]:
    """Select strictly causal frame indices <= step_idx, always ending with step_idx.

    Modes:
      - `uniform`: uniformly spans `[0, step_idx]`.
      - `hybrid_4g4r`: keeps the `n_recent = history_frames // 2` most recent consecutive
        frames (`[step_idx - n_recent + 1 .. step_idx]`) so wall-contact optical-flow stalls
        and turn increments are immediately visible, plus `history_frames - n_recent` uniformly
        spaced global anchors across `[0, step_idx - n_recent]`.

    Guarantees:
      - All returned indices satisfy `0 <= idx <= step_idx` (strict temporal causality).
      - Indices are strictly increasing (no duplicates).
      - Final element is always `step_idx`.
      - Length is `min(step_idx + 1, history_frames)`.
    """
    if step_idx < 0:
        raise ValueError(f"step_idx must be >= 0, got {step_idx}")
    if history_frames <= 0:
        raise ValueError(f"history_frames must be > 0, got {history_frames}")
    n_avail = step_idx + 1
    if n_avail <= history_frames:
        return list(range(n_avail))

    if mode == "hybrid_4g4r" and history_frames >= 2:
        n_recent = max(1, history_frames // 2)
        n_global = history_frames - n_recent
        recent_start = step_idx - n_recent + 1
        recent = list(range(recent_start, step_idx + 1))
        if n_global == 1:
            glob = [0]
        else:
            raw_g = np.linspace(0, recent_start - 1, num=n_global)
            glob = [int(round(float(v))) for v in raw_g]
            glob[0] = 0
            glob[-1] = min(glob[-1], recent_start - 1)
            for i in range(1, len(glob)):
                if glob[i] <= glob[i - 1]:
                    glob[i] = glob[i - 1] + 1
            for i in range(len(glob) - 2, -1, -1):
                if glob[i] >= glob[i + 1]:
                    glob[i] = glob[i + 1] - 1
            if glob[-1] >= recent_start:
                glob = list(range(0, n_global))
        idxs = glob + recent
        assert len(idxs) == history_frames and idxs[-1] == step_idx
        assert all(0 <= x <= step_idx for x in idxs)
        assert all(idxs[i] < idxs[i + 1] for i in range(len(idxs) - 1))
        return idxs
    if mode != "uniform":
        raise ValueError(f"Unknown history mode: {mode!r} (expected 'uniform' or 'hybrid_4g4r')")

    # Uniformly span [0, step_idx] with integer rounding, guaranteeing strictly increasing unique indices
    raw = np.linspace(0, step_idx, num=history_frames)
    idxs = [int(round(float(v))) for v in raw]
    idxs[0] = 0
    idxs[-1] = step_idx
    # Enforce strict monotonicity
    for i in range(1, len(idxs)):
        if idxs[i] <= idxs[i - 1]:
            idxs[i] = idxs[i - 1] + 1
    for i in range(len(idxs) - 2, -1, -1):
        if idxs[i] >= idxs[i + 1]:
            idxs[i] = idxs[i + 1] - 1
    assert idxs[-1] == step_idx and all(0 <= x <= step_idx for x in idxs)
    assert all(idxs[i] < idxs[i + 1] for i in range(len(idxs) - 1))
    return idxs


def world_delta_to_ego(pos_cur: np.ndarray, heading_cur: float, target_pos: np.ndarray) -> Tuple[float, float, float]:
    """Convert target world position (Habitat XZ plane, -Z forward at heading=0) to ego-frame (dx_right, dz_fwd, yaw_left).

    Habitat heading convention (from `navrun/sim.py`):
      forward = rotate(rotation, [0, 0, -1])
      heading = atan2(-forward[0], -forward[2])
      => forward_unit = (-sin(heading), 0, -cos(heading))
      => left_unit    = (-cos(heading), 0,  sin(heading))
      => right_unit   = ( cos(heading), 0, -sin(heading))
    Returns:
      (r_m, sin_yaw_left, cos_yaw_left) where positive yaw_left is counter-clockwise (TURN_LEFT).
    """
    d = np.asarray(target_pos, dtype=np.float64) - np.asarray(pos_cur, dtype=np.float64)
    dx, dz = float(d[0]), float(d[2])
    fwd = -math.sin(heading_cur) * dx - math.cos(heading_cur) * dz
    left = -math.cos(heading_cur) * dx + math.sin(heading_cur) * dz
    r = math.hypot(fwd, left)
    if r < 1e-6:
        return 0.0, 0.0, 1.0
    yaw_left = math.atan2(left, fwd)
    return r, math.sin(yaw_left), math.cos(yaw_left)


def compute_causal_proprio(
    start_pos: np.ndarray,
    start_heading: float,
    cur_pos: np.ndarray,
    cur_heading: float,
    prev_action_id: Optional[int],
) -> np.ndarray:
    """Compute 8-D strictly causal proprioception at step t using ONLY state at 0 and t and action at t-1.

    Layout:
      [0]: ego_dx_from_start (metres, right-positive in episode start frame, clipped to [-25, 25])
      [1]: ego_dz_from_start (metres, forward-positive in episode start frame, clipped to [-25, 25])
      [2]: sin(cur_heading - start_heading)
      [3]: cos(cur_heading - start_heading)
      [4..7]: one-hot encoding of previous executed action (all zeros at t=0)
    """
    d = np.asarray(cur_pos, dtype=np.float64) - np.asarray(start_pos, dtype=np.float64)
    dx_w, dz_w = float(d[0]), float(d[2])
    fwd_s = -math.sin(start_heading) * dx_w - math.cos(start_heading) * dz_w
    right_s = math.cos(start_heading) * dx_w - math.sin(start_heading) * dz_w
    dyaw = wrap_angle_rad(cur_heading - start_heading)
    vec = np.zeros(PROPRIO_DIM, dtype=np.float32)
    vec[0] = float(np.clip(right_s, -25.0, 25.0))
    vec[1] = float(np.clip(fwd_s, -25.0, 25.0))
    vec[2] = float(math.sin(dyaw))
    vec[3] = float(math.cos(dyaw))
    if prev_action_id is not None and 0 <= int(prev_action_id) < NUM_ACTIONS:
        vec[4 + int(prev_action_id)] = 1.0
    return vec


def compute_aux_polar_subgoal(
    positions: Sequence[np.ndarray],
    headings: Sequence[float],
    actions: Sequence[int],
    step_idx: int,
    lookahead_m: float = 1.5,
) -> Tuple[np.ndarray, float]:
    """Compute offline training-only auxiliary polar subgoal [log1p(r), sin_yaw, cos_yaw] at step t.

    Strictly a supervision TARGET (never fed as an input!). Points from current pose `(pos[t], heading[t])`
    to the first future GT trajectory position at cumulative path distance >= `lookahead_m` (or final goal).
    """
    if int(actions[step_idx]) == ACTION_TO_ID["stop"]:
        return np.array([0.0, 0.0, 1.0], dtype=np.float32), 1.0
    pos_cur = np.asarray(positions[step_idx], dtype=np.float64)
    heading_cur = float(headings[step_idx])
    cum = 0.0
    target = np.asarray(positions[-1], dtype=np.float64)
    prev = pos_cur
    for j in range(step_idx + 1, len(positions)):
        pj = np.asarray(positions[j], dtype=np.float64)
        cum += float(np.linalg.norm(pj - prev))
        prev = pj
        if cum >= lookahead_m:
            target = pj
            break
    r_m, sin_y, cos_y = world_delta_to_ego(pos_cur, heading_cur, target)
    return np.array([math.log1p(max(r_m, 0.0)), sin_y, cos_y], dtype=np.float32), 1.0


def compute_remaining_path_m(positions: Optional[np.ndarray], actions: Optional[np.ndarray] = None) -> Tuple[np.ndarray, float]:
    """Exact cumulative remaining GT path length `rem[t]` (metres) from saved per-step `positions`.

    `rem[-1] = 0` and `rem[t] = rem[t + 1] + ||positions[t + 1] - positions[t]||_2`. Returns `(rem, valid)` where
    `valid = 1.0` only for a clean GT trajectory (finite `[T, 3]` positions whose last action is STOP when `actions`
    is given); otherwise `rem` is all zeros and `valid = 0.0` (e.g. wall-recovery shards without `positions`).
    """
    if positions is None:
        n = 0 if actions is None else int(len(actions))
        return np.zeros((n,), dtype=np.float32), 0.0
    pos = np.asarray(positions, dtype=np.float64)
    n = int(pos.shape[0])
    if pos.ndim != 2 or n == 0 or not np.all(np.isfinite(pos)):
        return np.zeros((n,), dtype=np.float32), 0.0
    if actions is not None and (len(actions) != n or int(actions[-1]) != ACTION_TO_ID["stop"]):
        return np.zeros((n,), dtype=np.float32), 0.0
    seg = np.linalg.norm(np.diff(pos, axis=0), axis=1) if n > 1 else np.zeros((0,), dtype=np.float64)
    rem = np.zeros((n,), dtype=np.float64)
    for t in range(n - 2, -1, -1):
        rem[t] = rem[t + 1] + float(seg[t])
    return rem.astype(np.float32), 1.0


def soft_stop_targets(
    actions: np.ndarray,
    rem_dist_m: np.ndarray,
    rem_valid: float,
    stop_radius_m: float,
    is_recovery: bool,
) -> np.ndarray:
    """Binary STOP targets: exact terminal STOP OR (clean GT, `stop_radius_m > 0`, `rem_dist_m <= stop_radius_m`)."""
    acts = np.asarray(actions, dtype=np.int64)
    tgt = acts == ACTION_TO_ID["stop"]
    if (not is_recovery) and float(stop_radius_m) > 0.0 and float(rem_valid) > 0.0 and len(rem_dist_m) == len(acts):
        tgt = tgt | (np.asarray(rem_dist_m, dtype=np.float64) <= float(stop_radius_m))
    return tgt.astype(np.float32)


ONPOLICY_SHARD_SCHEMA = "r2rce_onpolicy_shards_v5"


def onpolicy_stop_targets(actions: np.ndarray, geodesic_m: np.ndarray, stop_radius_m: float) -> np.ndarray:
    """v4 STOP rule on an on-policy state: follower STOP label OR geodesic distance to the goal <= stop_radius_m."""
    geo = np.asarray(geodesic_m, dtype=np.float64)
    geo = np.where(np.isfinite(geo), geo, np.inf)
    return soft_stop_targets(actions, geo, 1.0, stop_radius_m, False)


def encode_rgb_jpeg(rgb: np.ndarray, image_size: int = 256, quality: int = 90) -> bytes:
    img = Image.fromarray(rgb)
    if img.size != (image_size, image_size):
        img = img.resize((image_size, image_size), resample=Image.BILINEAR)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def decode_rgb_jpeg(blob: bytes, image_size: Optional[int] = None) -> np.ndarray:
    img = Image.open(io.BytesIO(blob)).convert("RGB")
    if image_size is not None and img.size != (image_size, image_size):
        img = img.resize((image_size, image_size), resample=Image.BILINEAR)
    return np.asarray(img, dtype=np.uint8)


def render_r2rce_shards(
    out_dir: Path,
    split_manifest_path: Path = DEFAULT_SPLIT_MANIFEST,
    split_key: str = "train_10pct_s0",
    max_episodes: Optional[int] = None,
    image_size: int = 256,
    jpeg_quality: int = 90,
    lookahead_m: float = 1.5,
    shard_size: int = 64,
) -> Dict[str, object]:
    """Render offline teacher-forced R2R-CE RGB trajectory shards via Habitat 0.2.4 (RGB-only).

    Run inside `nav_habitat024` (with `vnice.sh` on GPU for CUDA-EGL rendering).
    Writes compressed `.npz` episode shards + `index.json` + `DONE.json` with SHA256 provenance.
    """
    if str(B15_NAVRUN) not in sys.path:
        sys.path.insert(0, str(B15_NAVRUN))
    from navrun.config import Config
    from navrun.episodes import PRIMITIVES, load_gt, load_split
    from navrun.paths import R2R, R2R_GT, SCENES
    from navrun.sim import Environment

    manifest = json.loads(split_manifest_path.read_text(encoding="utf-8"))
    if split_key not in manifest["splits"]:
        raise ValueError(f"Unknown split_key {split_key!r} in {split_manifest_path}")
    ep_ids = list(manifest["splits"][split_key]["episode_ids"])
    if max_episodes is not None:
        ep_ids = ep_ids[: int(max_episodes)]

    # Guard against accidentally rendering val_unseen/test into a training shard directory
    if "val" in split_key or "test" in split_key or "rand100" in split_key:
        raise ValueError(f"Refusing to render eval split {split_key!r} as training trajectories")

    train_eps = load_split("train", R2R)
    by_id = {e.episode_id: e for e in train_eps}
    gt = load_gt("train", R2R_GT, train_eps)
    selected = [by_id[eid] for eid in ep_ids]

    # Sort by scene during rendering to minimize Habitat scene reloads, while preserving manifest order in index
    render_order = sorted(range(len(selected)), key=lambda i: (selected[i].scene, int(selected[i].episode_id)))

    out_dir = Path(out_dir)
    shards_dir = out_dir / "episodes"
    shards_dir.mkdir(parents=True, exist_ok=True)

    cfg = Config(render=True, rgb_px=512, hfov_deg=90.0, height_m=1.25, step_cap=500)
    env = Environment(cfg, scenes=SCENES)

    t0 = time.time()
    ep_records: List[Optional[dict]] = [None] * len(selected)
    total_steps = 0
    action_hist = [0, 0, 0, 0]

    try:
        for count, orig_idx in enumerate(render_order, start=1):
            ep = selected[orig_idx]
            track = gt[ep.episode_id]
            actions = [int(a) for a in track["actions"]]
            shard_path = shards_dir / f"ep_{ep.episode_id}.npz"

            rgb0 = env.reset(ep)
            start_pos = env.position.copy()
            start_heading = float(env.heading)

            frames_jpeg: List[bytes] = []
            positions: List[np.ndarray] = []
            headings: List[float] = []
            proprios: List[np.ndarray] = []

            cur_rgb = rgb0
            prev_act: Optional[int] = None
            for step_t, act_id in enumerate(actions):
                cur_pos = env.position.copy()
                cur_heading = float(env.heading)
                frames_jpeg.append(encode_rgb_jpeg(cur_rgb, image_size=image_size, quality=jpeg_quality))
                positions.append(cur_pos)
                headings.append(cur_heading)
                proprios.append(compute_causal_proprio(start_pos, start_heading, cur_pos, cur_heading, prev_act))
                action_hist[act_id] += 1

                if act_id == 0:
                    break
                cur_rgb = env.step(PRIMITIVES[act_id])
                prev_act = act_id

            n_steps = len(frames_jpeg)
            aux_polars = np.zeros((n_steps, AUX_POLAR_DIM), dtype=np.float32)
            polar_valids = np.zeros((n_steps,), dtype=np.float32)
            for step_t in range(n_steps):
                p_vec, p_ok = compute_aux_polar_subgoal(
                    positions, headings, actions[:n_steps], step_t, lookahead_m=lookahead_m
                )
                aux_polars[step_t] = p_vec
                polar_valids[step_t] = p_ok

            # Store variable-length JPEG bytes cleanly as flat uint8 buffer + offsets (no pickle required!)
            offsets = np.zeros((n_steps + 1,), dtype=np.int64)
            for i, b in enumerate(frames_jpeg):
                offsets[i + 1] = offsets[i] + len(b)
            jpeg_concat = np.frombuffer(b"".join(frames_jpeg), dtype=np.uint8)

            np.savez(
                shard_path,
                jpeg_bytes=jpeg_concat,
                jpeg_offsets=offsets,
                proprio=np.stack(proprios, axis=0).astype(np.float32),
                actions=np.asarray(actions[:n_steps], dtype=np.int64),
                aux_polar=aux_polars,
                polar_valid=polar_valids,
                positions=np.asarray(positions, dtype=np.float32),
                headings=np.asarray(headings, dtype=np.float32),
            )
            total_steps += n_steps
            ep_records[orig_idx] = {
                "episode_id": ep.episode_id,
                "trajectory_id": ep.trajectory_id,
                "scene": ep.scene,
                "instruction": ep.instruction,
                "num_steps": n_steps,
                "shard_relpath": f"episodes/ep_{ep.episode_id}.npz",
                "gt_source": track["source"],
            }
            if count % 20 == 0 or count == len(selected):
                dt = max(time.time() - t0, 1e-6)
                print(
                    f"[render_r2rce_shards] {count}/{len(selected)} eps, {total_steps} steps "
                    f"({count / dt:.2f} ep/s, {total_steps / dt:.1f} step/s)",
                    flush=True,
                )
    finally:
        env.close()

    valid_records = [r for r in ep_records if r is not None]
    index_payload = {
        "schema": "r2rce_e2e_causal_shards_v1",
        "split_key": split_key,
        "split_manifest_path": str(split_manifest_path),
        "split_manifest_sha256": hashlib.sha256(split_manifest_path.read_bytes()).hexdigest(),
        "image_size": image_size,
        "jpeg_quality": jpeg_quality,
        "lookahead_m": lookahead_m,
        "action_names": list(ACTION_NAMES),
        "proprio_dim": PROPRIO_DIM,
        "aux_polar_dim": AUX_POLAR_DIM,
        "num_episodes": len(valid_records),
        "total_steps": total_steps,
        "action_counts": {ACTION_NAMES[i]: int(action_hist[i]) for i in range(NUM_ACTIONS)},
        "scenes": sorted({r["scene"] for r in valid_records}),
        "episodes": valid_records,
    }
    index_path = out_dir / "index.json"
    index_path.write_text(json.dumps(index_payload, indent=2) + "\n", encoding="utf-8")
    done_payload = {
        "status": "DONE",
        "split_key": split_key,
        "num_episodes": len(valid_records),
        "total_steps": total_steps,
        "elapsed_s": round(time.time() - t0, 2),
        "index_sha256": hashlib.sha256(index_path.read_bytes()).hexdigest(),
    }
    (out_dir / "DONE.json").write_text(json.dumps(done_payload, indent=2) + "\n", encoding="utf-8")
    return done_payload


def _load_episode_npz(path: Path) -> Dict[str, np.ndarray]:
    with np.load(path, allow_pickle=False) as z:
        return {k: z[k] for k in z.files}


def _load_episode_npz_keys(path: Path, keys: Sequence[str]) -> Dict[str, np.ndarray]:
    """Read only the named arrays (zip members) of one episode shard; absent keys are skipped."""
    with np.load(path, allow_pickle=False) as z:
        return {k: z[k] for k in keys if k in z.files}


def _build_torch_datasets():
    import torch
    from torch.utils.data import Dataset

    class R2RCETrajectoryDataset(Dataset):
        """Strictly causal R2R-CE teacher-forced dataset reading offline RGB shards.

        Each item `(ep_idx, step_t)` returns ONLY RGB frames & proprioception with
        timestamps `<= step_t` (zero future leakage!).
        """

        def __init__(
            self,
            shard_dir: str | Path,
            history_frames: int = 8,
            image_size: int = 256,
            history_mode: str = "uniform",
            max_samples: Optional[int] = None,
            allowed_scenes: Optional[Sequence[str]] = None,
            blocked_scenes: Optional[Sequence[str]] = None,
            extra_shard_dirs: Optional[Sequence[str | Path]] = None,
            load_action_labels: bool = False,
            stop_radius_m: float = 0.0,
            onpolicy_shard_dirs: Optional[Sequence[str | Path]] = None,
        ) -> None:
            self.shard_dir = Path(shard_dir)
            self.index_path = self.shard_dir / "index.json"
            if not self.index_path.is_file():
                raise FileNotFoundError(f"Missing shard index: {self.index_path}")
            self.index = json.loads(self.index_path.read_text(encoding="utf-8"))
            self.history_frames = int(history_frames)
            self.image_size = int(image_size)
            self.history_mode = str(history_mode)
            # v3 default 0.0: STOP target == exact terminal STOP. v4 (1.0): soft STOP on clean GT frames <= 1 m from the end.
            self.stop_radius_m = float(stop_radius_m)
            if self.stop_radius_m < 0.0 or not math.isfinite(self.stop_radius_m):
                raise ValueError(f"stop_radius_m must be a finite value >= 0, got {stop_radius_m}")

            allowed_set = {s.casefold() for s in allowed_scenes} if allowed_scenes is not None else None
            blocked_set = {s.casefold() for s in blocked_scenes} if blocked_scenes is not None else set()

            self.episodes: List[dict] = []
            self.samples: List[Tuple[int, int]] = []
            self.sample_actions: List[int] = []
            self.sample_is_recovery: List[bool] = []
            # STOP-bucket membership (`stop_target == 1.0`) for the balanced sampler; filled whenever labels are loaded.
            self.sample_stop_flags: List[bool] = []
            # nav_v5: on-policy shards (schema r2rce_onpolicy_shards_v5) come LAST, so their samples form the tail.
            self.sample_is_onpolicy: List[bool] = []
            need_labels = bool(load_action_labels or self.stop_radius_m > 0.0)

            sources: List[Tuple[Path, dict, str]] = [(self.shard_dir, self.index, "demo")]
            if extra_shard_dirs:
                for edir in extra_shard_dirs:
                    epath = Path(edir)
                    eidx_p = epath / "index.json"
                    if not eidx_p.is_file():
                        raise FileNotFoundError(f"Missing extra shard index: {eidx_p}")
                    sources.append((epath, json.loads(eidx_p.read_text(encoding="utf-8")), "recovery"))
            for odir in onpolicy_shard_dirs or []:
                opath = Path(odir)
                oidx_p = opath / "index.json"
                if not oidx_p.is_file() or not (opath / "DONE.json").is_file():
                    raise FileNotFoundError(f"Missing on-policy shard index/DONE: {opath}")
                oidx = json.loads(oidx_p.read_text(encoding="utf-8"))
                if oidx.get("schema") != ONPOLICY_SHARD_SCHEMA:
                    raise ValueError(f"{oidx_p}: schema {oidx.get('schema')!r} != {ONPOLICY_SHARD_SCHEMA!r}")
                sources.append((opath, oidx, "onpolicy"))

            for root_dir, idx_obj, kind in sources:
                is_rec = kind == "recovery"
                is_onp = kind == "onpolicy"
                for ep in idx_obj["episodes"]:
                    sc_norm = str(ep["scene"]).casefold()
                    if sc_norm in blocked_set:
                        raise RuntimeError(f"Scene leakage blocked in R2RCETrajectoryDataset: {ep['scene']}")
                    if allowed_set is not None and sc_norm not in allowed_set:
                        if is_onp:  # on-policy data outside the training scenes is refused, never silently skipped
                            raise RuntimeError(f"On-policy shard episode {ep['episode_id']} in a non-training scene {ep['scene']}")
                        continue
                    ep_rec = dict(ep)
                    ep_rec["_shard_abspath"] = str(root_dir / ep["shard_relpath"])
                    ep_rec["_is_recovery"] = bool(is_rec)
                    ep_rec["_is_onpolicy"] = bool(is_onp)
                    ep_local_idx = len(self.episodes)
                    self.episodes.append(ep_rec)

                    if is_onp:
                        data = _load_episode_npz_keys(
                            Path(ep_rec["_shard_abspath"]), ("actions", "train_mask", "geodesic_m", "stop_target")
                        )
                        acts = data["actions"]
                        tmask = np.asarray(data["train_mask"], dtype=np.bool_)
                        if not bool(np.any(tmask)):
                            raise ValueError(f"{ep_rec['_shard_abspath']}: on-policy episode without a usable state")
                        stop_t = onpolicy_stop_targets(acts, data["geodesic_m"], self.stop_radius_m)
                        stored = np.asarray(data["stop_target"], dtype=np.float32)
                        if self.stop_radius_m > 0.0 and not np.array_equal(stop_t[tmask], stored[tmask]):
                            raise ValueError(f"{ep_rec['_shard_abspath']}: stored stop_target != v4 rule at stop_radius_m={self.stop_radius_m}")
                        for t in range(len(acts)):
                            if not bool(tmask[t]):
                                continue
                            self.samples.append((ep_local_idx, t))
                            self.sample_actions.append(int(acts[t]))
                            self.sample_is_recovery.append(False)
                            self.sample_is_onpolicy.append(True)
                            self.sample_stop_flags.append(bool(stop_t[t] > 0.5))
                            if max_samples is not None and len(self.samples) >= int(max_samples):
                                break
                    elif is_rec or need_labels:
                        data = _load_episode_npz_keys(
                            Path(ep_rec["_shard_abspath"]), ("actions", "train_mask", "positions")
                        )
                        acts = data["actions"]
                        tmask = data["train_mask"] if "train_mask" in data else np.ones((len(acts),), dtype=np.bool_)
                        rem_m, rem_ok = compute_remaining_path_m(
                            None if is_rec else data.get("positions"), acts
                        )
                        stop_t = soft_stop_targets(acts, rem_m, rem_ok, self.stop_radius_m, bool(is_rec))
                        for t in range(len(acts)):
                            if not bool(tmask[t]):
                                continue
                            self.samples.append((ep_local_idx, t))
                            self.sample_actions.append(int(acts[t]))
                            self.sample_is_recovery.append(bool(is_rec))
                            self.sample_is_onpolicy.append(False)
                            self.sample_stop_flags.append(bool(stop_t[t] > 0.5))
                            if max_samples is not None and len(self.samples) >= int(max_samples):
                                break
                    else:
                        for t in range(int(ep["num_steps"])):
                            self.samples.append((ep_local_idx, t))
                            self.sample_is_recovery.append(False)
                            self.sample_is_onpolicy.append(False)
                            if max_samples is not None and len(self.samples) >= int(max_samples):
                                break
                    if max_samples is not None and len(self.samples) >= int(max_samples):
                        break
                if max_samples is not None and len(self.samples) >= int(max_samples):
                    break

            self._ep_cache: Dict[int, Dict[str, np.ndarray]] = {}
            self._ep_cache_order: List[int] = []
            self._max_cached_eps = 48

        def __len__(self) -> int:
            return len(self.samples)

        def _get_ep_data(self, ep_local_idx: int) -> Dict[str, np.ndarray]:
            if ep_local_idx not in self._ep_cache:
                ep = self.episodes[ep_local_idx]
                shard_path = Path(ep.get("_shard_abspath", str(self.shard_dir / ep["shard_relpath"])))
                data = _load_episode_npz(shard_path)
                self._ep_cache[ep_local_idx] = data
                self._ep_cache_order.append(ep_local_idx)
                if len(self._ep_cache_order) > self._max_cached_eps:
                    evict = self._ep_cache_order.pop(0)
                    self._ep_cache.pop(evict, None)
            return self._ep_cache[ep_local_idx]

        def __getitem__(self, idx: int) -> Dict[str, object]:
            ep_local_idx, step_t = self.samples[idx]
            ep = self.episodes[ep_local_idx]
            data = self._get_ep_data(ep_local_idx)

            hist_idxs = select_causal_history_indices(step_t, self.history_frames, mode=self.history_mode)
            # Hard causality assertion: NO index > step_t may ever be touched
            assert max(hist_idxs) == step_t, f"Causality breach: {hist_idxs} vs step_t={step_t}"

            jpeg_bytes = data["jpeg_bytes"]
            offsets = data["jpeg_offsets"]
            k_valid = len(hist_idxs)

            is_rec = bool(ep.get("_is_recovery", False))
            acts_all = data["actions"]
            if "_rem_dist_m" not in data:
                if bool(ep.get("_is_onpolicy", False)):
                    # nav_v5 on-policy state: remaining-distance target = geodesic distance to the goal; STOP target =
                    # the v4 rule on that distance (exact STOP label OR distance <= stop_radius_m).
                    geo = np.asarray(data["geodesic_m"], dtype=np.float32)
                    data["_rem_dist_m"] = np.where(np.isfinite(geo), geo, 0.0).astype(np.float32)
                    data["_rem_valid"] = np.asarray(1.0, dtype=np.float32)
                    data["_stop_target"] = onpolicy_stop_targets(acts_all, geo, self.stop_radius_m)
                else:
                    rem_all, rem_ok = compute_remaining_path_m(None if is_rec else data.get("positions"), acts_all)
                    data["_rem_dist_m"] = rem_all
                    data["_rem_valid"] = np.asarray(rem_ok, dtype=np.float32)
                    data["_stop_target"] = soft_stop_targets(acts_all, rem_all, rem_ok, self.stop_radius_m, is_rec)
            rem_t = float(data["_rem_dist_m"][step_t]) if len(data["_rem_dist_m"]) > step_t else 0.0
            rem_valid_t = float(data["_rem_valid"])
            stop_target_t = float(data["_stop_target"][step_t])

            rgb_hist = np.zeros((self.history_frames, self.image_size, self.image_size, 3), dtype=np.uint8)
            proprio_hist = np.zeros((self.history_frames, PROPRIO_DIM), dtype=np.float32)
            frame_mask = np.zeros((self.history_frames,), dtype=np.bool_)

            for slot_i, t_idx in enumerate(hist_idxs):
                b0, b1 = int(offsets[t_idx]), int(offsets[t_idx + 1])
                rgb_hist[slot_i] = decode_rgb_jpeg(jpeg_bytes[b0:b1].tobytes(), image_size=self.image_size)
                proprio_hist[slot_i] = data["proprio"][t_idx]
                frame_mask[slot_i] = True

            rgb_tensor = torch.from_numpy(rgb_hist).permute(0, 3, 1, 2).contiguous()  # [K, 3, H, W] uint8
            return {
                "rgb_history": rgb_tensor,
                "frame_mask": torch.from_numpy(frame_mask),
                "proprio": torch.from_numpy(proprio_hist),
                "instruction": str(ep["instruction"]),
                "action_gt": torch.tensor(int(data["actions"][step_t]), dtype=torch.long),
                "aux_polar_gt": torch.from_numpy(data["aux_polar"][step_t].astype(np.float32)),
                "polar_valid": torch.tensor(float(data["polar_valid"][step_t]), dtype=torch.float32),
                "rem_dist_gt": torch.tensor(math.log1p(max(rem_t, 0.0)), dtype=torch.float32),
                "rem_dist_m": torch.tensor(rem_t, dtype=torch.float32),
                "rem_dist_valid": torch.tensor(rem_valid_t, dtype=torch.float32),
                "stop_target": torch.tensor(stop_target_t, dtype=torch.float32),
                "episode_id": str(ep["episode_id"]),
                "scene": str(ep["scene"]),
                "step_idx": int(step_t),
                "valid_frames": int(k_valid),
            }

    class SyntheticCausalNavDataset(Dataset):
        """Deterministic in-memory synthetic dataset strictly for CPU/unit testing."""

        def __init__(self, num_samples: int = 16, history_frames: int = 4, image_size: int = 64, seed: int = 0) -> None:
            self.num_samples = int(num_samples)
            self.history_frames = int(history_frames)
            self.image_size = int(image_size)
            self.seed = int(seed)

        def __len__(self) -> int:
            return self.num_samples

        def __getitem__(self, idx: int) -> Dict[str, object]:
            rng = np.random.default_rng(self.seed + idx * 9973)
            k_valid = min(self.history_frames, (idx % self.history_frames) + 1)
            rgb = np.zeros((self.history_frames, 3, self.image_size, self.image_size), dtype=np.uint8)
            rgb[:k_valid] = rng.integers(0, 256, size=(k_valid, 3, self.image_size, self.image_size), dtype=np.uint8)
            mask = np.zeros((self.history_frames,), dtype=np.bool_)
            mask[:k_valid] = True
            proprio = np.zeros((self.history_frames, PROPRIO_DIM), dtype=np.float32)
            proprio[:k_valid] = rng.normal(0.0, 0.5, size=(k_valid, PROPRIO_DIM)).astype(np.float32)
            act = int(idx % NUM_ACTIONS)
            yaw = float(rng.uniform(-math.pi, math.pi))
            r = 0.0 if act == 0 else float(rng.uniform(0.25, 2.0))
            rem_m = 0.0 if act == 0 else float(r + 0.25 * (idx % 7))
            return {
                "rgb_history": torch.from_numpy(rgb),
                "frame_mask": torch.from_numpy(mask),
                "proprio": torch.from_numpy(proprio),
                "instruction": f"Walk down the hallway and stop near table {idx % 5}.",
                "action_gt": torch.tensor(act, dtype=torch.long),
                "aux_polar_gt": torch.tensor([math.log1p(r), math.sin(yaw), math.cos(yaw)], dtype=torch.float32),
                "polar_valid": torch.tensor(1.0, dtype=torch.float32),
                "rem_dist_gt": torch.tensor(math.log1p(rem_m), dtype=torch.float32),
                "rem_dist_m": torch.tensor(rem_m, dtype=torch.float32),
                "rem_dist_valid": torch.tensor(1.0, dtype=torch.float32),
                "stop_target": torch.tensor(1.0 if act == 0 else 0.0, dtype=torch.float32),
                "episode_id": f"syn_{idx}",
                "scene": "synthetic_scene",
                "step_idx": int(k_valid - 1),
                "valid_frames": int(k_valid),
            }

    def _v4_field(b: Dict[str, object], key: str) -> "torch.Tensor":
        # Items from pre-v4 datasets carry no remaining-distance fields: zero targets with valid = 0 (masked out).
        val = b.get(key)
        return val if val is not None else torch.tensor(0.0, dtype=torch.float32)  # type: ignore[return-value]

    def nav_collate_fn(batch: List[Dict[str, object]]) -> Dict[str, object]:
        return {
            "rgb_history": torch.stack([b["rgb_history"] for b in batch], dim=0),
            "frame_mask": torch.stack([b["frame_mask"] for b in batch], dim=0),
            "proprio": torch.stack([b["proprio"] for b in batch], dim=0),
            "instructions": [str(b["instruction"]) for b in batch],
            "action_gt": torch.stack([b["action_gt"] for b in batch], dim=0),
            "aux_polar_gt": torch.stack([b["aux_polar_gt"] for b in batch], dim=0),
            "polar_valid": torch.stack([b["polar_valid"] for b in batch], dim=0),
            "rem_dist_gt": torch.stack([_v4_field(b, "rem_dist_gt") for b in batch], dim=0),
            "rem_dist_m": torch.stack([_v4_field(b, "rem_dist_m") for b in batch], dim=0),
            "rem_dist_valid": torch.stack([_v4_field(b, "rem_dist_valid") for b in batch], dim=0),
            "stop_target": torch.stack(
                [
                    b["stop_target"] if "stop_target" in b else (b["action_gt"] == 0).to(torch.float32)
                    for b in batch
                ],
                dim=0,
            ),
            "episode_ids": [str(b["episode_id"]) for b in batch],
            "scenes": [str(b["scene"]) for b in batch],
            "step_indices": [int(b["step_idx"]) for b in batch],
        }

    return R2RCETrajectoryDataset, SyntheticCausalNavDataset, nav_collate_fn


try:
    R2RCETrajectoryDataset, SyntheticCausalNavDataset, nav_collate_fn = _build_torch_datasets()
except ImportError:
    R2RCETrajectoryDataset = None  # type: ignore[assignment]
    SyntheticCausalNavDataset = None  # type: ignore[assignment]
    nav_collate_fn = None  # type: ignore[assignment]


def main() -> None:
    ap = argparse.ArgumentParser(description="Render offline teacher-forced R2R-CE RGB trajectory shards.")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--split-manifest", type=Path, default=DEFAULT_SPLIT_MANIFEST)
    ap.add_argument("--split-key", type=str, default="train_10pct_s0")
    ap.add_argument("--max-episodes", type=int, default=None)
    ap.add_argument("--image-size", type=int, default=256)
    ap.add_argument("--jpeg-quality", type=int, default=90)
    ap.add_argument("--lookahead-m", type=float, default=1.5)
    args = ap.parse_args()
    summary = render_r2rce_shards(
        out_dir=args.out_dir,
        split_manifest_path=args.split_manifest,
        split_key=args.split_key,
        max_episodes=args.max_episodes,
        image_size=args.image_size,
        jpeg_quality=args.jpeg_quality,
        lookahead_m=args.lookahead_m,
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
