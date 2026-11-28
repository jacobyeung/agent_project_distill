"""Closed-Loop Habitat R2R-CE (controller_v2) Live Probe for Test N:
N-Baseline (V-C Raw) vs N-FoVFix (V-C + Analytical FoV Correction) vs N-DA3 (DA3-Nested + ScaleAnchor / FoVFix).

Runs in `nav_habitat024` (Python 3.9, `habitat_sim 0.2.4`) and spawns `depth_worker.py` in
`sam3_capretry_native_v1` (Python 3.12, PyTorch 2.10 + Qwen3.5 V-C + DA3-Nested) on the same GPU
over `/dev/shm` memmap + stdin/stdout JSON lines.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import numpy as np

from navrun.config import Config
from navrun.episodes import load_split, load_gt
from navrun.metrics import metrics, aggregate
from navrun.click import label, lead_point, project, relative
from navrun.controller_v2 import ControllerV2
from navrun.prompts import history_indices
from navrun.vendor import nav_text as NT
from vla_where.nav import floor_plane, bearing_range, travel, controller, focal, SENSOR, CLICK

from export_habitat_rgb_depth20 import RGBDEnvironment

LIST_PATH = Path("/scratch/jjyeung/orch_home_distill/work_vla_prechecks/lists/rand100.json")
OUT_DIR = Path("/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out")
SHM_RGB_PATH = Path("/dev/shm/jjyeung_nav_e0_rgb_ipc.dat")
WORKER_SCRIPT = Path("/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/depth_worker.py")
MAX_CLIP = 4
H, W = 512, 512


class DepthWorkerClient:
    """IPC client to persistent `depth_worker.py` running in `sam3_capretry_native_v1`."""

    def __init__(self, need_vc: bool = True, need_da3: bool = True):
        self.rgb_mmap = np.memmap(str(SHM_RGB_PATH), dtype=np.uint8, mode="w+", shape=(MAX_CLIP, H, W, 3))
        vla_tree = "/scratch/jjyeung/orch_cd/leg_s1_tree/work/tree_s1_admissionfix_168872"
        py_path = ":".join([
            "/scratch/jjyeung/orch_home_distill/work_nav_e0_probe",
            "/scratch/jjyeung/preserved_20261128/b15_vla/work/orchard_kit/kit/ext_where",
            "/scratch/jjyeung/preserved_20261128/b15_vla/work/orchard_kit/kit/ext_v2/vla_heads",
            "/scratch/jjyeung/preserved_20261128/b15_vla/navrun",
            vla_tree,
            "/scratch/jjyeung/geo_bakeoff_kit/runtime/site",
            "/scratch/jjyeung/envs/sam3_scipy_ovl",
            "/scratch/jjyeung/envs/sam3_scipy_ovl/lib/python3.12/site-packages",
            "/scratch/jjyeung/envs/sam3_capretry_native_v1/lib/python3.12/site-packages",
            "/scratch/jjyeung/envs/p1cpu/lib/python3.12/site-packages",
        ])
        env = dict(os.environ)
        env["PYTHONPATH"] = py_path
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        cmd = ["/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python", str(WORKER_SCRIPT)]
        if need_vc:
            cmd.append("--vc")
        if need_da3:
            cmd.append("--da3")

        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
        )
        ready = self._recv()
        if not ready.get("ready"):
            raise RuntimeError(f"Depth worker failed to start: {ready}")

    def _recv(self) -> dict:
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("Depth worker stdout closed unexpectedly")
            line = line.strip()
            if line.startswith("IPC_JSON:"):
                return json.loads(line[len("IPC_JSON:"):])

    def reset_ep(self, arm: str, ep_id: int):
        self.proc.stdin.write(json.dumps({"cmd": "reset_ep", "arm": arm, "ep_id": ep_id}) + "\n")
        self.proc.stdin.flush()
        self._recv()

    def query(self, arm: str, frames: List[np.ndarray], u: float, v: float, ep_id: int) -> dict:
        # Use single current frame [frames[-1]] for fast, deterministic frame-local depth & FoV inference
        clip = [frames[-1]]
        k = len(clip)
        for i in range(k):
            self.rgb_mmap[i] = clip[i]
        self.proc.stdin.write(
            json.dumps({"cmd": "query", "arm": arm, "k": k, "u": u, "v": v, "ep_id": ep_id}) + "\n"
        )
        self.proc.stdin.flush()
        return self._recv()

    def close(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                self.proc.stdin.flush()
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()


class DepthLiftBackend:
    """ClickTranslator-compatible backend lifting `<goal frame=k x=u y=v>` clicks via the specified depth arm."""

    def __init__(
        self,
        mode: str,
        worker: Optional[DepthWorkerClient] = None,
        history_frames: int = 32,
        deadband_fix: bool = False,
    ):
        self.mode = mode
        self.worker = worker
        self.history_frames = history_frames
        self.deadband_fix = deadband_fix
        self.sensor = dict(SENSOR)
        self.click = dict(CLICK)
        if deadband_fix and mode != "floor_plane":
            # Waypoint clicks target a path location to reach (not an object to stop 0.5m short of),
            # and must never emit an empty no-op primitive list [] that bypasses ControllerV2 recovery.
            self.click["standoff_m"] = 0.0
        self.ep_id = 0
        self.reset()

    def reset(self, ep_id: int = 0):
        self.ep_id = ep_id
        self.commanded_m = []
        self.depth_ratio_history = []
        self.leg_err_history = []
        self.saturated_history = []
        if self.worker is not None and (self.mode.startswith("vc_") or self.mode.startswith("da3_")):
            self.worker.reset_ep(self.mode, ep_id)

    def executed_commanded(self, metres: float):
        self.commanded_m.append(float(metres))

    def decide(self, text: str, obs: dict, gt_depth: Optional[np.ndarray] = None):
        decision = NT.parse(text, "click", self.history_frames)
        if decision is None:
            return None, None, {}
        if not isinstance(decision, NT.Click):
            primitives = NT.primitives(decision)
            stop = decision == "stop"
            turn = {"turn_left 90": 90.0, "turn_right 90": -90.0, "turn_around": 180.0}.get(decision, 0.0)
            return primitives, dict(heading_deg=turn, distance_m=0.0, stop=stop), dict(decision=decision)

        x, y = float(decision.x), float(decision.y)
        frame_idx = int(decision.frame)
        W_px = int(self.sensor["rgb_px"])
        hfov = float(self.sensor["hfov_deg"])
        h_cam = float(self.sensor["height_m"])
        f_px = focal(W_px, hfov)

        # Compute GT depth & GT travel leg at click (x, y) for telemetry
        d_gt_val = None
        leg_gt = None
        if gt_depth is not None:
            Hd, Wd = gt_depth.shape
            px_x = min(max(int(x * Wd), 0), Wd - 1)
            px_y = min(max(int(y * Hd), 0), Hd - 1)
            y0, y1 = max(0, px_y - 1), min(Hd, px_y + 2)
            x0, x1 = max(0, px_x - 1), min(Wd, px_x + 2)
            gt_patch = gt_depth[y0:y1, x0:x1]
            valid_gt = gt_patch[np.isfinite(gt_patch) & (gt_patch > 0.1) & (gt_patch < 20.0)]
            if valid_gt.size > 0:
                d_gt_val = float(np.median(valid_gt))
                px_gt = d_gt_val * (x * W_px - W_px / 2.0) / f_px
                _, rng_gt = bearing_range(px_gt, d_gt_val)
                leg_gt = travel(rng_gt, self.click["standoff_m"], self.click["max_leg_m"], self.click["undefined_leg_m"])

        if self.mode == "floor_plane":
            px, pz = floor_plane(x, y, W_px, hfov, h_cam)
            d_val = pz
            info = {"range_source": "floor_plane", "click": {"frame": frame_idx, "x": x, "y": y}}
        elif self.mode == "oracle_depth":
            d_val = d_gt_val
            if d_val is not None and np.isfinite(d_val) and d_val > 0.05:
                pz = d_val
                px = pz * (x * W_px - W_px / 2.0) / f_px
                info = {"range_source": "oracle_depth", "d_click_m": d_val, "click": {"frame": frame_idx, "x": x, "y": y}}
            else:
                px, pz = floor_plane(x, y, W_px, hfov, h_cam)
                info = {"range_source": "floor_plane_fallback", "click": {"frame": frame_idx, "x": x, "y": y}}
        else:
            res = self.worker.query(self.mode, obs["frames"], x, y, self.ep_id)
            d_val = float(res["d_click"])
            if np.isfinite(d_val) and d_val > 0.05:
                pz = d_val
                px = pz * (x * W_px - W_px / 2.0) / f_px
                info = {
                    "range_source": self.mode,
                    "d_click_m": d_val,
                    "scale": res.get("scale", 1.0),
                    "click": {"frame": frame_idx, "x": x, "y": y},
                }
            else:
                px, pz = floor_plane(x, y, W_px, hfov, h_cam)
                info = {"range_source": "floor_plane_fallback", "click": {"frame": frame_idx, "x": x, "y": y}}

        beta, rng = bearing_range(px, pz)
        dist = travel(
            rng,
            self.click["standoff_m"],
            self.click["max_leg_m"],
            self.click["undefined_leg_m"],
        )

        if d_gt_val is not None and d_val is not None and np.isfinite(d_val):
            self.depth_ratio_history.append(float(d_val) / d_gt_val)
        if leg_gt is not None:
            self.leg_err_history.append(abs(dist - leg_gt))
        self.saturated_history.append(1.0 if dist >= 1.999 else 0.0)

        primitives = controller(beta, dist, self.click["turn_quantum_deg"], self.click["forward_step_m"])
        if self.deadband_fix and not primitives:
            # Prevent zero-action stationary deadlock when |beta| < 7.5 deg and dist < 0.125m:
            # emit one forward probe step so either the agent advances or ControllerV2 recovery triggers.
            primitives = ["forward"]
        walked = primitives.count("forward") * self.click["forward_step_m"]
        waypoint = dict(heading_deg=beta, distance_m=walked, stop=False)
        info.update(decision="click", x=x, y=y, bearing_deg=beta, range_m=rng, leg_m=dist)
        return primitives, waypoint, info


class WaypointClickPolicy:
    """Evaluates either:
    1. `standard` (`allow_occlusion=True`, lead_m=2.0m): navrun's standard OracleClickPolicy.
    2. `visible` (`allow_occlusion=False`): clicks the farthest visible unoccluded floor point along the
       shortest geodesic path in [0.75m, 1.75m], modeling a visual VLM clicker that clicks a visible
       floor waypoint in the current RGB view.
    """

    def __init__(self, env: RGBDEnvironment, allow_occlusion: bool = False):
        self.env = env
        self.allow_occlusion = allow_occlusion

    def reset(self, episode_id: int):
        pass

    def act(self, history_frames: List[np.ndarray], instruction: str, state: dict, current_gt_depth: Optional[np.ndarray] = None) -> str:
        distance, path = self.env.path(self.env.position, self.env.episode.goal)
        if not path:
            return "stop"
        if distance < 1.0:
            return "stop"

        if self.allow_occlusion or current_gt_depth is None:
            return label(self.env.position, self.env.heading, lead_point(path, 2.0), distance, len(history_frames))[0]

        H_d, W_d = current_gt_depth.shape
        # Check candidate visible floor waypoints from 1.75m down to 0.75m so the true leg L in [0.25m, 1.25m]
        # lies in the active non-saturated dynamic range of ClickTranslator (L = clamp(r - 0.5, 0, 2.0)).
        for cand_m in (1.65, 1.45, 1.25, 1.05, 0.85):
            pt = lead_point(path, min(cand_m, max(0.70, distance)))
            x_rel, z_rel, _ = relative(pt, self.env.position, self.env.heading)
            uv = project(pt, self.env.position, self.env.heading)
            if uv is not None and 0.03 <= uv[0] <= 0.97 and 0.52 <= uv[1] <= 0.97 and z_rel > 0.35:
                px_x = min(max(int(uv[0] * W_d), 0), W_d - 1)
                px_y = min(max(int(uv[1] * H_d), 0), H_d - 1)
                d_surf = float(current_gt_depth[px_y, px_x])
                if d_surf > 0.25 and abs(d_surf - z_rel) <= 0.40:
                    return NT.click_text(len(history_frames), uv[0], uv[1])

        return label(self.env.position, self.env.heading, lead_point(path, 1.65), distance, len(history_frames))[0]


def run_episode_closed_loop(
    env: RGBDEnvironment,
    episode,
    reference,
    policy: WaypointClickPolicy,
    backend: DepthLiftBackend,
    config: Config,
) -> dict:
    start = time.monotonic()
    rgb0, depth0 = env.reset(episode)
    frames = [rgb0]
    current_gt_depth = depth0
    policy.reset(episode.episode_id)
    backend.reset(episode.episode_id)
    ctrl_v2 = ControllerV2()

    executed = []
    decisions = 0
    distances = [env.distance()]
    shortest = distances[0]
    termination = "step_cap"
    decision_positions = []

    while env.steps < config.step_cap and decisions < config.step_cap:
        indices = history_indices(env.steps, config.history_frames)
        history = [frames[i] for i in indices]
        obs = dict(
            frames=history,
            instruction=episode.instruction,
            executed=tuple(executed),
            decision_index=decisions,
            constants=config.constants(),
        )
        state = {k: obs[k] for k in ("executed", "decision_index", "constants")}
        answer = policy.act(history, episode.instruction, state, current_gt_depth=current_gt_depth)
        primitives, waypoint, info = backend.decide(answer, obs, gt_depth=current_gt_depth)
        if primitives is None:
            primitives = list(NT.FALLBACK)
        else:
            primitives, info = ctrl_v2.decide(primitives, waypoint, info)

        decision_positions.append(env.position.copy())
        decisions += 1
        commanded = 0.0
        for action in primitives:
            if env.steps >= config.step_cap:
                break
            before = env.position.copy()
            if action == "stop":
                env.stopped = True
                env.steps += 1
                env.positions.append(env.position.copy())
            else:
                env.agent.act(action)
                env.steps += 1
                env.positions.append(env.position.copy())
                frames.append(frames[-1])
            displacement = float(np.linalg.norm(env.position - before))
            executed.append(action)
            if action == "forward":
                commanded += config.forward_m
            distances.append(env.distance())
            if env.stopped:
                termination = "stop"
                break
            if ctrl_v2.executed(action, displacement):
                break
        if not env.stopped and primitives and env.steps < config.step_cap:
            rgb_next, depth_next = env.obs()
            frames[-1] = rgb_next
            current_gt_depth = depth_next
        backend.executed_commanded(commanded)
        if env.stopped:
            break

    tail = np.asarray(decision_positions[-20:])
    tail_span = float(np.linalg.norm(tail - tail[-1], axis=1).max()) if len(tail) > 0 else 0.0
    stationary = bool(len(tail) == 20 and tail_span < 1e-4)

    m = metrics(
        env.positions,
        reference if reference is not None else episode.reference_path,
        distances,
        shortest,
        env.stopped,
        config.success_radius,
        config.dtw,
    )
    m.update(
        episode_id=episode.episode_id,
        scene=episode.scene,
        trajectory_id=episode.trajectory_id,
        steps=len(executed),
        decisions=decisions,
        actions=executed,
        parse_events=[],
        termination=termination,
        wall_seconds=time.monotonic() - start,
        stationary_tail=stationary,
        tail_span_from_last_m=tail_span,
        median_click_depth_ratio=float(np.median(backend.depth_ratio_history)) if backend.depth_ratio_history else 1.0,
        mean_leg_err_m=float(np.mean(backend.leg_err_history)) if backend.leg_err_history else 0.0,
        leg_saturation_rate=float(np.mean(backend.saturated_history)) if backend.saturated_history else 0.0,
    )
    return m


def bootstrap_nav_ci(records: List[dict], key: str, n_boot: int = 5000, seed: int = 42) -> dict:
    vals = np.asarray([float(r[key]) for r in records], dtype=np.float64)
    point = float(np.mean(vals))
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(vals), size=(n_boot, len(vals)))
    means = np.mean(vals[idx], axis=1)
    return {
        "mean": point,
        "ci95": [float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n-episodes", type=int, default=20, help="Number of rand100 episodes (20 or 100)")
    parser.add_argument(
        "--arms",
        type=str,
        default="oracle_depth,floor_plane,vc_raw,vc_fovfix_58deg,vc_scale_anchor,da3_raw,da3_fovfix,da3_scale_anchor",
    )
    parser.add_argument("--click-mode", type=str, default="both", choices=["standard", "visible", "both"])
    parser.add_argument("--deadband-fix", action="store_true", help="Eliminate 0.5m standoff deadband & empty primitives=[] no-op")
    parser.add_argument("--skip-existing", action="store_true", help="Reuse existing JSONL if n_episodes matches")
    parser.add_argument("--tag", type=str, default="smoke20")
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    spec = json.loads(LIST_PATH.read_text())
    target_ids = list(spec["ids"][: args.n_episodes])
    all_eps = load_split("val_unseen")
    ep_map = {e.episode_id: e for e in all_eps}
    # Sort episodes by scene so each Matterport3D .glb is loaded only once per arm (10 loads instead of 81 for rand100)
    episodes = sorted([ep_map[eid] for eid in target_ids], key=lambda e: (e.scene, e.episode_id))
    references = {k: v["locations"] for k, v in load_gt("val_unseen", episodes=episodes).items()}

    arm_list = [a.strip() for a in args.arms.split(",") if a.strip()]
    need_vc = any(a.startswith("vc_") for a in arm_list)
    need_da3 = any(a.startswith("da3_") for a in arm_list)

    worker = DepthWorkerClient(need_vc=need_vc, need_da3=need_da3) if (need_vc or need_da3) else None

    cfg = Config(output_format="click", controller_version="v2", render=True)
    env = RGBDEnvironment(cfg)
    orig_reset = env.reset
    orig_step = env.step

    def tracked_reset(ep):
        res = orig_reset(ep)
        env.positions = [env.position.copy()]
        return res

    def tracked_step(act):
        res = orig_step(act)
        env.positions.append(env.position.copy())
        return res

    env.reset = tracked_reset
    env.step = tracked_step

    click_modes = ["visible", "standard"] if args.click_mode == "both" else [args.click_mode]
    all_summaries = {cmode: {} for cmode in click_modes}
    order_map = {eid: i for i, eid in enumerate(target_ids)}

    # Pre-load any complete existing JSONL files if --skip-existing is set
    records_by_mode_arm: Dict[Tuple[str, str], Dict[int, dict]] = {}
    pending_pairs: List[Tuple[str, str]] = []
    for cmode in click_modes:
        for arm_name in arm_list:
            key = (cmode, arm_name)
            records_by_mode_arm[key] = {}
            jsonl_path = OUT_DIR / f"r2rce_{args.tag}_{cmode}_{arm_name}.jsonl"
            if args.skip_existing and jsonl_path.exists():
                existing = [json.loads(line) for line in jsonl_path.read_text().splitlines() if line.strip()]
                if len(existing) == len(episodes):
                    records_by_mode_arm[key] = {int(r["episode_id"]): r for r in existing}
                    continue
            pending_pairs.append(key)

    # Group episodes by scene so each Matterport3D .glb is loaded ONCE across all modes and arms
    scenes_order = []
    by_scene: Dict[str, List] = {}
    for ep in episodes:
        if ep.scene not in by_scene:
            scenes_order.append(ep.scene)
            by_scene[ep.scene] = []
        by_scene[ep.scene].append(ep)

    policies = {cmode: WaypointClickPolicy(env, allow_occlusion=(cmode == "standard")) for cmode in click_modes}
    backends = {
        (cmode, arm_name): DepthLiftBackend(
            mode=arm_name,
            worker=worker,
            history_frames=cfg.history_frames,
            deadband_fix=args.deadband_fix,
        )
        for cmode, arm_name in pending_pairs
    }
    arm_wall: Dict[Tuple[str, str], float] = {k: 0.0 for k in records_by_mode_arm}

    try:
        if pending_pairs:
            for s_idx, s_name in enumerate(scenes_order):
                t_scene = time.monotonic()
                s_eps = by_scene[s_name]
                for ep in s_eps:
                    for cmode, arm_name in pending_pairs:
                        t0_ep = time.monotonic()
                        rec = run_episode_closed_loop(
                            env,
                            ep,
                            references[ep.episode_id],
                            policies[cmode],
                            backends[(cmode, arm_name)],
                            cfg,
                        )
                        records_by_mode_arm[(cmode, arm_name)][int(ep.episode_id)] = rec
                        arm_wall[(cmode, arm_name)] += time.monotonic() - t0_ep
                print(
                    f"[Scene {s_idx+1}/{len(scenes_order)} {s_name} | {len(s_eps)} eps x {len(pending_pairs)} arms] "
                    f"done in {time.monotonic() - t_scene:.1f}s",
                    flush=True,
                )

        for cmode in click_modes:
            for arm_name in arm_list:
                key = (cmode, arm_name)
                ep_records = list(records_by_mode_arm[key].values())
                ep_records.sort(key=lambda r: order_map.get(r["episode_id"], 0))
                jsonl_path = OUT_DIR / f"r2rce_{args.tag}_{cmode}_{arm_name}.jsonl"
                with jsonl_path.open("w") as f:
                    for r in ep_records:
                        f.write(json.dumps(r) + "\n")

                agg = aggregate(ep_records)
                wall_arm = arm_wall[key]
                ci_summary = {
                    k: bootstrap_nav_ci(ep_records, k)
                    for k in (
                        "SR",
                        "SPL",
                        "OSR",
                        "NE",
                        "nDTW",
                        "SDTW",
                        "path_length",
                        "steps",
                        "decisions",
                        "collision_rate",
                        "recovery_triggers",
                        "stationary_tail",
                        "median_click_depth_ratio",
                        "mean_leg_err_m",
                        "leg_saturation_rate",
                    )
                    if k in ep_records[0]
                }
                arm_out = {
                    "click_mode": cmode,
                    "arm": arm_name,
                    "n_episodes": len(ep_records),
                    "wall_seconds": round(wall_arm, 2),
                    "aggregate": agg,
                    "bootstrap_ci95": ci_summary,
                }
                all_summaries[cmode][arm_name] = arm_out

                print(
                    f"[{cmode:8s} | {arm_name:16s} | n={len(ep_records)}] "
                    f"SR={agg['SR']:.3f} SPL={agg['SPL']:.3f} OSR={agg['OSR']:.3f} "
                    f"NE={agg['NE']:.3f}m nDTW={agg['nDTW']:.3f} SDTW={agg['SDTW']:.3f} "
                    f"ratio={ci_summary['median_click_depth_ratio']['mean']:.3f} "
                    f"leg_err={ci_summary['mean_leg_err_m']['mean']:.3f}m "
                    f"sat={ci_summary['leg_saturation_rate']['mean']:.2f} ({wall_arm:.1f}s)",
                    flush=True,
                )
    finally:
        env.close()
        if worker is not None:
            worker.close()

    summary_path = OUT_DIR / f"r2rce_{args.tag}_closed_loop_summary.json"
    summary_path.write_text(json.dumps(all_summaries, indent=2) + "\n")
    print(f"CLOSED_LOOP_SUMMARY_SAVED: {summary_path}", flush=True)


if __name__ == "__main__":
    main()
