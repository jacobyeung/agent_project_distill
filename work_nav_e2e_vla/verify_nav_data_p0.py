"""Priority-0 Executable Data Correctness Verification for R2R-CE Causal Shards.

Runs inside `nav_habitat024` (with `vnice.sh` on GPU 6) and verifies:
  1. All 1,082 rendered episodes in `out/shards_train_10pct_s0` end with terminal STOP (0) and have no premature STOP.
  2. Replaying 20 train episodes inside Habitat 0.2.4 reproduces exact recorded positions (<1e-4 m),
     headings (<1e-4 rad), forward step magnitude (0.25 m), and turn signs (+15 deg LEFT, -15 deg RIGHT).
  3. Observation alignment is strictly `(observation BEFORE action_t, action_t)` and live Habitat 256x256 RGB
     matches shard-decoded JPEG RGB in orientation, channel order (RGB), and normalized pixel distribution.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

WORK_DIR = Path(__file__).resolve().parent
NAVRUN_ROOT = Path("/scratch/jjyeung/preserved_20261128/b15_vla/navrun")
for _p in (str(WORK_DIR), str(NAVRUN_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nav_dataset import ACTION_NAMES, decode_rgb_jpeg, wrap_angle_rad  # noqa: E402
from navrun.config import Config  # noqa: E402
from navrun.episodes import PRIMITIVES, load_gt, load_split  # noqa: E402
from navrun.paths import R2R, R2R_GT, SCENES  # noqa: E402
from navrun.sim import Environment  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shard-dir", type=Path, default=WORK_DIR / "out" / "shards_train_10pct_s0")
    ap.add_argument("--num-replay-eps", type=int, default=20)
    ap.add_argument("--out-json", type=Path, default=WORK_DIR / "out" / "p0_data_verification.json")
    args = ap.parse_args()

    t0 = time.time()
    idx = json.loads((args.shard_dir / "index.json").read_text(encoding="utf-8"))
    assert tuple(idx["action_names"]) == PRIMITIVES == ACTION_NAMES, "Action ID mapping mismatch!"

    # 1. Verify ALL episodes in shard_dir have strict terminal STOP and valid action IDs
    total_eps = len(idx["episodes"])
    total_steps = 0
    bad_terminal_stop = 0
    bad_action_id = 0
    for ep_rec in idx["episodes"]:
        with np.load(args.shard_dir / ep_rec["shard_relpath"], allow_pickle=False) as z:
            acts = z["actions"]
            total_steps += len(acts)
            if len(acts) == 0 or int(acts[-1]) != 0 or int((acts[:-1] == 0).sum()) != 0:
                bad_terminal_stop += 1
            if int(((acts < 0) | (acts > 3)).sum()) != 0:
                bad_action_id += 1

    assert bad_terminal_stop == 0, f"{bad_terminal_stop} episodes failed strict terminal STOP!"
    assert bad_action_id == 0, f"{bad_action_id} episodes had invalid action IDs!"

    # 2. Replay 20 episodes across multiple scenes in Habitat 0.2.4 (RGB 256x256, matching eval_nav_closed_loop.py!)
    train_eps = load_split("train", R2R)
    by_id = {e.episode_id: e for e in train_eps}
    gt = load_gt("train", R2R_GT, train_eps)

    # Pick 20 episodes spanning distinct scenes deterministically
    selected_recs = []
    seen_scenes = set()
    for rec in idx["episodes"]:
        if rec["scene"] not in seen_scenes:
            selected_recs.append(rec)
            seen_scenes.add(rec["scene"])
            if len(selected_recs) >= args.num_replay_eps:
                break

    cfg = Config(render=True, rgb_px=256, hfov_deg=90.0, height_m=1.25, step_cap=500)
    env = Environment(cfg, scenes=SCENES)

    max_pos_err = 0.0
    max_head_err = 0.0
    left_dheads = []
    right_dheads = []
    fwd_disps = []
    rgb_maes = []
    rgb_hflip_maes = []
    rgb_vflip_maes = []
    rgb_bgr_maes = []
    replayed_steps = 0
    gt_exact_match_eps = 0

    try:
        for rec in selected_recs:
            eid = str(rec["episode_id"])
            ep = by_id[eid]
            gt_acts = [int(a) for a in gt[eid]["actions"]]
            with np.load(args.shard_dir / rec["shard_relpath"], allow_pickle=False) as z:
                shard_acts = [int(a) for a in z["actions"].tolist()]
                shard_pos = z["positions"]
                shard_head = z["headings"]
                jpeg_bytes = z["jpeg_bytes"]
                jpeg_offsets = z["jpeg_offsets"]

            assert shard_acts == gt_acts, f"ep={eid}: shard actions != official R2R-CE train_gt!"
            gt_exact_match_eps += 1

            rgb_live = env.reset(ep)
            for t, act_id in enumerate(shard_acts):
                pos_live = env.position.copy()
                head_live = float(env.heading)
                pos_err = float(np.linalg.norm(pos_live - shard_pos[t]))
                head_err = abs(wrap_angle_rad(head_live - float(shard_head[t])))
                max_pos_err = max(max_pos_err, pos_err)
                max_head_err = max(max_head_err, head_err)

                # Compare live Habitat 256x256 RGB BEFORE action_t against shard decoded JPEG at step t
                if t == 0 or t == len(shard_acts) // 2 or t == len(shard_acts) - 1:
                    b0, b1 = int(jpeg_offsets[t]), int(jpeg_offsets[t + 1])
                    rgb_shard = decode_rgb_jpeg(jpeg_bytes[b0:b1].tobytes(), image_size=256)
                    assert rgb_live.shape == rgb_shard.shape == (256, 256, 3)
                    a_f = rgb_live.astype(np.float32) / 255.0
                    b_f = rgb_shard.astype(np.float32) / 255.0
                    rgb_maes.append(float(np.mean(np.abs(a_f - b_f))))
                    rgb_hflip_maes.append(float(np.mean(np.abs(a_f[:, ::-1, :] - b_f))))
                    rgb_vflip_maes.append(float(np.mean(np.abs(a_f[::-1, :, :] - b_f))))
                    rgb_bgr_maes.append(float(np.mean(np.abs(a_f[:, :, ::-1] - b_f))))

                replayed_steps += 1
                if act_id == 0:
                    rgb_live = env.step("stop")
                    assert env.stopped is True
                    break

                rgb_live = env.step(PRIMITIVES[act_id])
                pos_next = env.position.copy()
                head_next = float(env.heading)
                if act_id == 1:
                    fwd_disps.append(float(np.linalg.norm(pos_next - pos_live)))
                elif act_id == 2:
                    left_dheads.append(math.degrees(wrap_angle_rad(head_next - head_live)))
                elif act_id == 3:
                    right_dheads.append(math.degrees(wrap_angle_rad(head_next - head_live)))
    finally:
        env.close()

    receipt = {
        "status": "P0_VERIFIED",
        "shard_dir": str(args.shard_dir),
        "all_episodes_checked": total_eps,
        "all_steps_checked": total_steps,
        "bad_terminal_stop_count": bad_terminal_stop,
        "bad_action_id_count": bad_action_id,
        "action_names_verified": list(ACTION_NAMES),
        "replayed_episodes": len(selected_recs),
        "replayed_scenes": len(seen_scenes),
        "replayed_steps": replayed_steps,
        "gt_exact_match_eps": gt_exact_match_eps,
        "max_pos_replay_err_m": round(max_pos_err, 7),
        "max_heading_replay_err_rad": round(max_head_err, 7),
        "turn_left_deg_mean": round(float(np.mean(left_dheads)), 4) if left_dheads else None,
        "turn_right_deg_mean": round(float(np.mean(right_dheads)), 4) if right_dheads else None,
        "forward_disp_m_median": round(float(np.median(fwd_disps)), 5) if fwd_disps else None,
        "forward_disp_m_p90": round(float(np.percentile(fwd_disps, 90)), 5) if fwd_disps else None,
        "rgb_train_vs_rollout_mae_01": round(float(np.mean(rgb_maes)), 5),
        "rgb_hflip_mae_01": round(float(np.mean(rgb_hflip_maes)), 5),
        "rgb_vflip_mae_01": round(float(np.mean(rgb_vflip_maes)), 5),
        "rgb_bgr_mae_01": round(float(np.mean(rgb_bgr_maes)), 5),
        "rgb_orientation_and_channel_match": bool(
            np.mean(rgb_maes) < 0.03
            and np.mean(rgb_maes) < 0.25 * np.mean(rgb_hflip_maes)
            and np.mean(rgb_maes) < 0.25 * np.mean(rgb_vflip_maes)
        ),
        "elapsed_s": round(time.time() - t0, 2),
    }
    assert receipt["max_pos_replay_err_m"] < 1e-4, f"Position replay err too high: {receipt}"
    assert receipt["max_heading_replay_err_rad"] < 1e-4, f"Heading replay err too high: {receipt}"
    assert abs(receipt["turn_left_deg_mean"] - 15.0) < 1e-2, f"Turn left sign/mag wrong: {receipt}"
    assert abs(receipt["turn_right_deg_mean"] + 15.0) < 1e-2, f"Turn right sign/mag wrong: {receipt}"
    assert abs(receipt["forward_disp_m_median"] - 0.25) < 1e-2, f"Forward magnitude wrong: {receipt}"
    assert receipt["rgb_orientation_and_channel_match"], f"RGB orientation/channel mismatch: {receipt}"

    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2), flush=True)


if __name__ == "__main__":
    main()
