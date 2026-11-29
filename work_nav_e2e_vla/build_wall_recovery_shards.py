"""Offline Train-Only Wall-Facing / Off-Path Obstacle Recovery Shard Generator.

Runs strictly offline inside `nav_habitat024` ONLY on training scenes (explicitly excluding
`val_unseen_full`, `val_unseen_600_s0`, `rand100`, `test`, and `train_cal_dev` scenes!).
Generates realistic perturbed trajectories where the agent drifts off-path or collides into a
wall (recording actual consecutive zero-optical-flow wall-stall frames in the causal history),
then queries Habitat's shortest-path geodesic follower offline to supervise 1..3 turn-away /
re-entry recovery steps.

Zero external solver is ever invoked during training or closed-loop evaluation; this script
produces offline `.npz` training shards only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import numpy as np

WORK_DIR = Path(__file__).resolve().parent
NAVRUN_ROOT = Path("/scratch/jjyeung/preserved_20261128/b15_vla/navrun")
for _p in (str(WORK_DIR), str(NAVRUN_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nav_dataset import (  # noqa: E402
    ACTION_NAMES,
    ACTION_TO_ID,
    AUX_POLAR_DIM,
    DEFAULT_SPLIT_MANIFEST,
    NUM_ACTIONS,
    PROPRIO_DIM,
    compute_causal_proprio,
    encode_rgb_jpeg,
    world_delta_to_ego,
)
from navrun.config import Config  # noqa: E402
from navrun.episodes import PRIMITIVES, load_gt, load_split  # noqa: E402
from navrun.paths import R2R, R2R_GT, SCENES  # noqa: E402
from navrun.sim import Environment  # noqa: E402


def compute_shortest_polar_subgoal(
    env: Environment,
    target_pos: np.ndarray,
    lookahead_m: float = 1.5,
) -> np.ndarray:
    pos_cur = env.position.copy()
    head_cur = float(env.heading)
    _dist, pts = env.path(pos_cur, target_pos)
    sub = np.asarray(target_pos, dtype=np.float64)
    if pts and len(pts) >= 2:
        cum = 0.0
        prev = np.asarray(pts[0], dtype=np.float64)
        for pj in pts[1:]:
            pj_arr = np.asarray(pj, dtype=np.float64)
            seg = float(np.linalg.norm(pj_arr - prev))
            if cum + seg >= lookahead_m and seg > 1e-6:
                frac = (lookahead_m - cum) / seg
                sub = prev + frac * (pj_arr - prev)
                break
            cum += seg
            prev = pj_arr
            sub = pj_arr
    r_m, sin_y, cos_y = world_delta_to_ego(pos_cur, head_cur, sub)
    return np.array([math.log1p(max(r_m, 0.0)), sin_y, cos_y], dtype=np.float32)


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate offline train-only wall-recovery causal shards.")
    ap.add_argument("--out-dir", type=Path, default=WORK_DIR / "out" / "shards_train_wall_recovery_v3")
    ap.add_argument("--split-manifest", type=Path, default=DEFAULT_SPLIT_MANIFEST)
    ap.add_argument(
        "--exclude-scenes",
        type=str,
        default="1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F",
        help="Comma-separated train_cal_dev scenes to strictly exclude alongside all eval splits",
    )
    ap.add_argument("--target-transitions", type=int, default=1200)
    ap.add_argument("--max-source-episodes", type=int, default=450)
    ap.add_argument("--image-size", type=int, default=256)
    ap.add_argument("--jpeg-quality", type=int, default=90)
    ap.add_argument("--seed", type=int, default=17)
    args = ap.parse_args()

    manifest = json.loads(args.split_manifest.read_text(encoding="utf-8"))
    blocked = set()
    for key in ("val_unseen_full", "val_unseen_600_s0", "rand100", "test"):
        if key in manifest["splits"]:
            blocked.update(s.casefold() for s in manifest["splits"][key].get("scene_ids", []))
    for sc in args.exclude_scenes.split(","):
        sc = sc.strip()
        if sc:
            blocked.add(sc.casefold())

    ep_ids = list(manifest["splits"]["train_10pct_s0"]["episode_ids"])
    train_eps = load_split("train", R2R)
    by_id = {e.episode_id: e for e in train_eps}
    gt = load_gt("train", R2R_GT, train_eps)

    rng = np.random.default_rng(args.seed)
    eligible = [by_id[eid] for eid in ep_ids if by_id[eid].scene.casefold() not in blocked]
    # Shuffle deterministically then sort selected subset by scene for fast Habitat rendering
    perm = rng.permutation(len(eligible))
    chosen = [eligible[int(i)] for i in perm[: min(args.max_source_episodes, len(eligible))]]
    chosen.sort(key=lambda e: (e.scene, int(e.episode_id)))

    out_dir = args.out_dir
    shards_dir = out_dir / "episodes"
    shards_dir.mkdir(parents=True, exist_ok=True)

    cfg = Config(render=True, rgb_px=args.image_size, hfov_deg=90.0, height_m=1.25, step_cap=500)
    env = Environment(cfg, scenes=SCENES)

    t0 = time.time()
    records: List[dict] = []
    action_hist = [0, 0, 0, 0]
    total_recovery_steps = 0
    total_wall_stall_steps = 0

    try:
        for ep_num, ep in enumerate(chosen, start=1):
            if total_recovery_steps >= args.target_transitions:
                break
            assert ep.scene.casefold() not in blocked, f"Leakage guard tripped on {ep.scene}"

            gt_actions = [int(a) for a in gt[ep.episode_id]["actions"]]
            if len(gt_actions) < 12:
                continue

            # Pick a branch point t_branch along the GT trajectory (15%..75% progress)
            t_lo = max(3, int(0.15 * (len(gt_actions) - 1)))
            t_hi = max(t_lo + 1, int(0.75 * (len(gt_actions) - 1)))
            t_branch = int(rng.integers(t_lo, t_hi + 1))

            # Replay cleanly up to t_branch, saving full causal frames + proprio
            cur_rgb = env.reset(ep)
            start_pos = env.position.copy()
            start_heading = float(env.heading)
            frames_jpeg: List[bytes] = []
            proprios: List[np.ndarray] = []
            actions_out: List[int] = []
            aux_polars: List[np.ndarray] = []
            polar_valids: List[float] = []
            train_mask: List[bool] = []  # ONLY True on the labeled recovery steps!

            prev_act: Optional[int] = None
            for step_t in range(t_branch):
                cur_pos = env.position.copy()
                cur_head = float(env.heading)
                frames_jpeg.append(encode_rgb_jpeg(cur_rgb, image_size=args.image_size, quality=args.jpeg_quality))
                proprios.append(compute_causal_proprio(start_pos, start_heading, cur_pos, cur_head, prev_act))
                actions_out.append(int(gt_actions[step_t]))
                aux_polars.append(np.zeros((AUX_POLAR_DIM,), dtype=np.float32))
                polar_valids.append(0.0)
                train_mask.append(False)
                cur_rgb = env.step(PRIMITIVES[gt_actions[step_t]])
                prev_act = int(gt_actions[step_t])

            # Perturb off-path / into a wall so the last 1..4 frames show real drift or wall stall
            turn_dir = "turn_left" if float(rng.random()) < 0.5 else "turn_right"
            n_turns = int(rng.integers(1, 5))  # 15..60 deg off course
            n_fwds = int(rng.integers(2, 7))   # push forward until collision/off-path
            hit_wall = False
            for _ in range(n_turns):
                cur_pos = env.position.copy()
                cur_head = float(env.heading)
                frames_jpeg.append(encode_rgb_jpeg(cur_rgb, image_size=args.image_size, quality=args.jpeg_quality))
                proprios.append(compute_causal_proprio(start_pos, start_heading, cur_pos, cur_head, prev_act))
                act_id = ACTION_TO_ID[turn_dir]
                actions_out.append(act_id)
                aux_polars.append(np.zeros((AUX_POLAR_DIM,), dtype=np.float32))
                polar_valids.append(0.0)
                train_mask.append(False)
                cur_rgb = env.step(turn_dir)
                prev_act = act_id

            for _ in range(n_fwds):
                pos_before = env.position.copy()
                cur_head = float(env.heading)
                frames_jpeg.append(encode_rgb_jpeg(cur_rgb, image_size=args.image_size, quality=args.jpeg_quality))
                proprios.append(compute_causal_proprio(start_pos, start_heading, pos_before, cur_head, prev_act))
                actions_out.append(1)
                aux_polars.append(np.zeros((AUX_POLAR_DIM,), dtype=np.float32))
                polar_valids.append(0.0)
                train_mask.append(False)
                cur_rgb = env.step("forward")
                prev_act = 1
                disp = float(np.linalg.norm(env.position - pos_before))
                if disp < 0.125:
                    hit_wall = True
                    # Add 1 extra wall-stall frame so recent history [t-3..t] explicitly shows stalled wall contact!
                    frames_jpeg.append(encode_rgb_jpeg(cur_rgb, image_size=args.image_size, quality=args.jpeg_quality))
                    proprios.append(compute_causal_proprio(start_pos, start_heading, env.position.copy(), float(env.heading), 1))
                    actions_out.append(1)
                    aux_polars.append(np.zeros((AUX_POLAR_DIM,), dtype=np.float32))
                    polar_valids.append(0.0)
                    train_mask.append(False)
                    cur_rgb = env.step("forward")
                    break

            # Choose nearest remaining reference waypoint >= 1.5m ahead (or final goal) for smooth path rejoin
            goal_target = np.asarray(ep.goal, dtype=np.float64)
            if ep.reference_path:
                cur_p = env.position.copy()
                # Find closest ref waypoint, then pick one ahead along the reference path
                ref_pts = [np.asarray(p, dtype=np.float64) for p in ep.reference_path]
                dists_ref = [float(np.linalg.norm(p - cur_p)) for p in ref_pts]
                i_near = int(np.argmin(dists_ref))
                i_tgt = min(len(ref_pts) - 1, i_near + 2)
                goal_target = ref_pts[i_tgt]

            follower = env.follower(radius=0.5)
            n_rec_steps = int(rng.integers(3, 7))
            ep_added = 0
            for _ in range(n_rec_steps):
                try:
                    rec_act_name = follower.next_action_along(goal_target.astype(np.float32))
                except Exception:
                    break
                if rec_act_name not in ("forward", "turn_left", "turn_right"):
                    break
                rec_act_id = ACTION_TO_ID[rec_act_name]
                cur_pos = env.position.copy()
                cur_head = float(env.heading)
                polar_vec = compute_shortest_polar_subgoal(env, goal_target, lookahead_m=1.5)

                # Execute action to verify forward does not immediately collide
                next_rgb = env.step(rec_act_name)
                if rec_act_id == 1 and float(np.linalg.norm(env.position - cur_pos)) < 0.125:
                    break

                frames_jpeg.append(encode_rgb_jpeg(cur_rgb, image_size=args.image_size, quality=args.jpeg_quality))
                proprios.append(compute_causal_proprio(start_pos, start_heading, cur_pos, cur_head, prev_act))
                actions_out.append(rec_act_id)
                aux_polars.append(polar_vec)
                polar_valids.append(1.0)
                train_mask.append(True)
                action_hist[rec_act_id] += 1
                ep_added += 1
                total_recovery_steps += 1
                if hit_wall and ep_added <= 2:
                    total_wall_stall_steps += 1

                cur_rgb = next_rgb
                prev_act = rec_act_id

            if ep_added == 0:
                continue

            n_total = len(frames_jpeg)
            offsets = np.zeros((n_total + 1,), dtype=np.int64)
            for i, b in enumerate(frames_jpeg):
                offsets[i + 1] = offsets[i] + len(b)
            jpeg_concat = np.frombuffer(b"".join(frames_jpeg), dtype=np.uint8)
            shard_name = f"rec_{ep.episode_id}_{ep_num}.npz"
            np.savez(
                shards_dir / shard_name,
                jpeg_bytes=jpeg_concat,
                jpeg_offsets=offsets,
                proprio=np.stack(proprios, axis=0).astype(np.float32),
                actions=np.asarray(actions_out, dtype=np.int64),
                aux_polar=np.stack(aux_polars, axis=0).astype(np.float32),
                polar_valid=np.asarray(polar_valids, dtype=np.float32),
                train_mask=np.asarray(train_mask, dtype=np.bool_),
            )
            records.append(
                {
                    "episode_id": f"rec_{ep.episode_id}_{ep_num}",
                    "source_episode_id": str(ep.episode_id),
                    "trajectory_id": str(ep.trajectory_id),
                    "scene": str(ep.scene),
                    "instruction": str(ep.instruction),
                    "num_steps": n_total,
                    "num_labeled_steps": ep_added,
                    "hit_wall": bool(hit_wall),
                    "shard_relpath": f"episodes/{shard_name}",
                }
            )
            if len(records) % 40 == 0 or total_recovery_steps >= args.target_transitions:
                dt = max(time.time() - t0, 1e-6)
                print(
                    f"[wall_recovery] {len(records)} rec_eps, {total_recovery_steps} recovery_steps "
                    f"(wall_stall={total_wall_stall_steps}, hist={action_hist}, {dt:.1f}s)",
                    flush=True,
                )
    finally:
        env.close()

    index_payload = {
        "schema": "r2rce_e2e_wall_recovery_shards_v1",
        "split_key": "train_10pct_s0_train56_only",
        "excluded_train_cal_dev_scenes": sorted(s.strip() for s in args.exclude_scenes.split(",") if s.strip()),
        "image_size": args.image_size,
        "action_names": list(ACTION_NAMES),
        "num_episodes": len(records),
        "total_labeled_steps": total_recovery_steps,
        "total_wall_stall_steps": total_wall_stall_steps,
        "action_counts": {ACTION_NAMES[i]: int(action_hist[i]) for i in range(NUM_ACTIONS)},
        "scenes": sorted({r["scene"] for r in records}),
        "episodes": records,
    }
    index_path = out_dir / "index.json"
    index_path.write_text(json.dumps(index_payload, indent=2) + "\n", encoding="utf-8")
    done_payload = {
        "status": "DONE",
        "num_episodes": len(records),
        "total_labeled_steps": total_recovery_steps,
        "total_wall_stall_steps": total_wall_stall_steps,
        "action_counts": index_payload["action_counts"],
        "num_scenes": len(index_payload["scenes"]),
        "elapsed_s": round(time.time() - t0, 2),
        "index_sha256": hashlib.sha256(index_path.read_bytes()).hexdigest(),
    }
    (out_dir / "DONE.json").write_text(json.dumps(done_payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(done_payload, indent=2), flush=True)


if __name__ == "__main__":
    main()
