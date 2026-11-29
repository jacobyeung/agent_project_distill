"""Real Closed-Loop Habitat R2R-CE Evaluator (Zero Click Solver, Zero External Geometry).

Runs inside `nav_habitat024` (Python 3.9 + `habitat_sim 0.2.4` CUDA-EGL) and drives an
isolated `nav_policy_worker.py` subprocess (`sam3_capretry_native_v1`, PyTorch 2.10)
over a RAM-backed `/dev/shm` RGB buffer + stdin/stdout `IPC_JSON:` protocol.

Strictly enforces:
  - RGB-only Habitat sensor (NO oracle depth, NO oracle clicks, NO shortest-path calls
    visible to the policy — `env.distance()` is computed strictly AFTER action selection
    purely for offline VLN-CE metric scoring).
  - Real closed-loop rollout reporting:
      SR, SPL, OSR, NE, nDTW, SDTW, collision_rate, batch-1 p50/p95 step latency (ms),
      per-episode JSONL (`episodes.jsonl`), and scene-clustered bootstrap 95% CIs!
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

# Ensure local modules & navrun are importable with zero NFS IO
WORK_DIR = Path(__file__).resolve().parent
NAVRUN_ROOT = Path("/scratch/jjyeung/preserved_20261128/b15_vla/navrun")
for _p in (str(WORK_DIR), str(NAVRUN_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nav_dataset import ACTION_NAMES, DEFAULT_SPLIT_MANIFEST, compute_causal_proprio  # noqa: E402

DEFAULT_WORKER_PYTHON = "/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python"
DEFAULT_WORKER_PYTHONPATH = ":".join(
    [
        "/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla",
        "/scratch/jjyeung/orch_home_distill",
        "/scratch/jjyeung/geo_bakeoff_kit/runtime/site",
        "/scratch/jjyeung/envs/sam3_scipy_ovl",
        "/scratch/jjyeung/envs/sam3_scipy_ovl/lib/python3.12/site-packages",
        "/scratch/jjyeung/envs/sam3_capretry_native_v1/lib/python3.12/site-packages",
        "/scratch/jjyeung/envs/p1cpu/lib/python3.12/site-packages",
    ]
)

SPLIT_TO_DATASET = {
    "val_unseen_600_s0": "val_unseen",
    "rand100": "val_unseen",
    "val_unseen_full": "val_unseen",
    "train_10pct_s0": "train",
}


def scene_clustered_bootstrap_ci(
    rows: Sequence[dict],
    metric_keys: Sequence[str] = ("SR", "SPL", "OSR", "NE", "nDTW", "SDTW", "collision_rate"),
    n_boot: int = 2000,
    seed: int = 17,
) -> Dict[str, Dict[str, Optional[float]]]:
    """Compute scene-clustered non-parametric bootstrap 95% CIs (resampling MP3D scenes with replacement)."""
    by_scene: Dict[str, List[dict]] = {}
    for r in rows:
        by_scene.setdefault(str(r["scene"]), []).append(r)
    scenes = sorted(by_scene.keys())
    n_scenes = len(scenes)
    rng = np.random.default_rng(seed)

    out: Dict[str, Dict[str, Optional[float]]] = {}
    for k in metric_keys:
        vals_all = [float(r[k]) for r in rows if r.get(k) is not None and math.isfinite(float(r[k]))]
        if not vals_all:
            out[k] = {"mean": None, "ci95_lo": None, "ci95_hi": None, "n_scenes": n_scenes}
            continue
        point = float(np.mean(vals_all))
        if n_scenes < 2:
            out[k] = {"mean": round(point, 5), "ci95_lo": round(point, 5), "ci95_hi": round(point, 5), "n_scenes": n_scenes}
            continue
        boot_means: List[float] = []
        for _ in range(n_boot):
            sampled = rng.integers(0, n_scenes, size=n_scenes)
            s_vals = [
                float(r[k])
                for idx in sampled
                for r in by_scene[scenes[int(idx)]]
                if r.get(k) is not None and math.isfinite(float(r[k]))
            ]
            if s_vals:
                boot_means.append(float(np.mean(s_vals)))
        lo, hi = np.percentile(boot_means, [2.5, 97.5])
        out[k] = {
            "mean": round(point, 5),
            "ci95_lo": round(float(lo), 5),
            "ci95_hi": round(float(hi), 5),
            "n_scenes": n_scenes,
        }
    return out


def validate_eval_bundle_for_closed_loop(
    bundle_dir: str | Path,
    allow_untrained_nav_head: bool = False,
) -> None:
    """Fail-closed pre-flight check refusing QA-only or untrained Spatial-V2 bundles at eval time.

    Pure-Python (zero PyTorch imports) so it runs inside `nav_habitat024` (Python 3.9) BEFORE
    spawning Habitat or the policy worker; `nav_policy_worker.py` enforces the same check again
    against the actual safetensors `nav_action_head.*` weights via `SpatialV2NavPolicy.load_bundle`.
    """
    if allow_untrained_nav_head or not bundle_dir:
        return
    bdir = Path(bundle_dir)
    if not bdir.is_dir():
        return
    is_consolidated = (bdir / "model_config.json").is_file() and (bdir / "dtype_manifest.json").is_file()
    is_unified = (bdir / "bundle_config.json").is_file() and (bdir / "model.safetensors").is_file()
    if not (is_consolidated or is_unified):
        return

    cfg_path = bdir / ("model_config.json" if is_consolidated else "bundle_config.json")
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    if str(cfg.get("vla_head_mode", "none")) != "nav_head":
        raise RuntimeError(
            f"Refusing closed-loop eval on QA-only Spatial-V2 bundle {bdir}: "
            f"vla_head_mode={cfg.get('vla_head_mode')!r} (expected 'nav_head'). "
            "Train a navigation checkpoint via train_nav_vla.py first, or pass unit-test-only "
            "--allow-untrained-nav-head."
        )
    subsys = cfg.get("trained_subsystems")
    if isinstance(subsys, dict) and not bool(subsys.get("vla", False)):
        raise RuntimeError(
            f"Refusing closed-loop eval on Spatial-V2 bundle {bdir}: "
            f"trained_subsystems['vla']={subsys.get('vla')!r} (nav head is untrained). "
            "Train via train_nav_vla.py first, or pass unit-test-only --allow-untrained-nav-head."
        )
    bcfg_path = bdir / "nav_bridge_config.json"
    if bcfg_path.is_file():
        bcfg = json.loads(bcfg_path.read_text(encoding="utf-8"))
        if bcfg.get("nav_head_trained") is False:
            raise RuntimeError(
                f"Refusing closed-loop eval on Spatial-V2 bundle {bdir}: "
                "nav_bridge_config.json reports nav_head_trained=False."
            )


class PolicyIPCClient:
    """Drives `nav_policy_worker.py` over `/dev/shm` memmap + stdin/stdout `IPC_JSON:` lines."""

    def __init__(
        self,
        bundle_dir: str,
        shm_path: Path,
        image_size: int = 256,
        worker_python: str = DEFAULT_WORKER_PYTHON,
        worker_pythonpath: str = DEFAULT_WORKER_PYTHONPATH,
        tiny: bool = False,
        device: str = "cuda",
        stderr_log: Optional[Path] = None,
        spatial_v2_bundle: str = "",
        fast_deltanet_backend: str = "",
        action_exit_layer: Optional[int] = None,
        allow_untrained_nav_head: bool = False,
    ) -> None:
        if not tiny:
            validate_eval_bundle_for_closed_loop(
                spatial_v2_bundle or bundle_dir,
                allow_untrained_nav_head=allow_untrained_nav_head,
            )
        self.shm_path = shm_path
        self.image_size = int(image_size)
        self.shm_path.parent.mkdir(parents=True, exist_ok=True)
        # Overwrite fixed-size memmap in place (zero unlink / zero deletion!)
        self.rgb_buf = np.memmap(
            str(self.shm_path),
            dtype=np.uint8,
            mode="w+",
            shape=(self.image_size, self.image_size, 3),
        )
        self.rgb_buf[:] = 0
        self.rgb_buf.flush()

        cmd = [
            worker_python,
            str(WORK_DIR / "nav_policy_worker.py"),
            "--shm-path",
            str(self.shm_path),
            "--image-size",
            str(self.image_size),
            "--device",
            device,
        ]
        if tiny:
            cmd.append("--tiny")
        elif spatial_v2_bundle:
            cmd.extend(["--spatial-v2-bundle", str(spatial_v2_bundle)])
        else:
            cmd.extend(["--bundle-dir", str(bundle_dir)])
        if fast_deltanet_backend:
            cmd.extend(["--fast-deltanet-backend", str(fast_deltanet_backend)])
        if action_exit_layer is not None:
            cmd.extend(["--action-exit-layer", str(int(action_exit_layer))])
        if allow_untrained_nav_head:
            cmd.append("--allow-untrained-nav-head")

        env = os.environ.copy()
        env["PYTHONPATH"] = worker_pythonpath
        env["PYTHONNOUSERSITE"] = "1"
        env["TOKENIZERS_PARALLELISM"] = "false"

        self._stderr_fh = stderr_log.open("w", encoding="utf-8") if stderr_log is not None else None
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr_fh if self._stderr_fh is not None else subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
        )
        self.ready_info = self._read_ipc()
        if not self.ready_info.get("ready"):
            raise RuntimeError(f"Policy worker failed to become ready: {self.ready_info}")

    def _read_ipc(self) -> Dict[str, object]:
        assert self.proc.stdout is not None
        while True:
            line = self.proc.stdout.readline()
            if not line:
                rc = self.proc.poll()
                err_txt = ""
                if self.proc.stderr is not None:
                    err_txt = self.proc.stderr.read()[-2000:]
                raise RuntimeError(f"Policy worker exited unexpectedly (rc={rc}): {err_txt}")
            if line.startswith("IPC_JSON:"):
                return json.loads(line[len("IPC_JSON:") :])

    def _send(self, payload: Dict[str, object]) -> Dict[str, object]:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        return self._read_ipc()

    def reset(self, episode_id: str, instruction: str) -> Dict[str, object]:
        return self._send({"cmd": "reset", "episode_id": str(episode_id), "instruction": str(instruction)})

    def step(self, rgb_hwc: np.ndarray, proprio: np.ndarray, temperature: float = 0.0) -> Dict[str, object]:
        if rgb_hwc.shape != (self.image_size, self.image_size, 3):
            raise ValueError(f"Expected RGB shape {(self.image_size, self.image_size, 3)}, got {rgb_hwc.shape}")
        self.rgb_buf[:] = rgb_hwc
        self.rgb_buf.flush()
        return self._send({"cmd": "step", "proprio": [float(x) for x in proprio], "temperature": float(temperature)})

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                self._send({"cmd": "quit"})
            except Exception:
                pass
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
        if self._stderr_fh is not None:
            self._stderr_fh.close()


def load_eval_episodes(
    split_manifest_path: Path,
    split_key: str,
    max_episodes: int = 0,
) -> Tuple[List[object], dict]:
    from navrun.episodes import load_episodes
    from navrun.paths import R2R

    manifest = json.loads(split_manifest_path.read_text(encoding="utf-8"))
    if split_key not in manifest["splits"]:
        raise KeyError(f"Unknown split_key={split_key!r}; available: {sorted(manifest['splits'].keys())}")
    split_info = manifest["splits"][split_key]
    ep_ids = [str(eid) for eid in split_info["episode_ids"]]
    if max_episodes > 0:
        ep_ids = ep_ids[:max_episodes]
    ep_id_set = set(ep_ids)

    raw_split = SPLIT_TO_DATASET[split_key]
    raw_path = R2R / raw_split / f"{raw_split}.json.gz"
    by_id = {str(ep.episode_id): ep for ep in load_episodes(raw_path) if str(ep.episode_id) in ep_id_set}
    # Preserve deterministic manifest order
    ordered = [by_id[eid] for eid in ep_ids if eid in by_id]
    return ordered, manifest


def evaluate_closed_loop(
    bundle_dir: str,
    out_dir: Path,
    split_key: str = "rand100",
    split_manifest_path: Path = DEFAULT_SPLIT_MANIFEST,
    max_episodes: int = 0,
    max_steps: int = 200,
    image_size: int = 256,
    hfov_deg: float = 90.0,
    temperature: float = 0.0,
    min_stop_steps: int = 0,
    shm_path: Optional[Path] = None,
    worker_python: str = DEFAULT_WORKER_PYTHON,
    tiny: bool = False,
    device: str = "cuda",
    spatial_v2_bundle: str = "",
    fast_deltanet_backend: str = "",
    action_exit_layer: Optional[int] = None,
    allow_untrained_nav_head: bool = False,
) -> dict:
    if not tiny:
        validate_eval_bundle_for_closed_loop(
            spatial_v2_bundle or bundle_dir,
            allow_untrained_nav_head=allow_untrained_nav_head,
        )
    from navrun.config import Config
    from navrun.metrics import aggregate, metrics as vln_metrics
    from navrun.sim import Environment

    out_dir.mkdir(parents=True, exist_ok=True)
    episodes, manifest = load_eval_episodes(split_manifest_path, split_key, max_episodes=max_episodes)
    if not episodes:
        raise RuntimeError(f"No episodes selected for split_key={split_key}")

    gpu_tag = os.environ.get("CUDA_VISIBLE_DEVICES", "0").replace(",", "_")
    if shm_path is None:
        shm_path = Path(f"/dev/shm/nav_e2e_vla_ipc_rgb_g{gpu_tag}.bin")

    client = PolicyIPCClient(
        bundle_dir=bundle_dir,
        shm_path=shm_path,
        image_size=image_size,
        worker_python=worker_python,
        tiny=tiny,
        device=device,
        stderr_log=out_dir / "policy_worker.stderr.log",
        spatial_v2_bundle=spatial_v2_bundle,
        fast_deltanet_backend=fast_deltanet_backend,
        action_exit_layer=action_exit_layer,
        allow_untrained_nav_head=allow_untrained_nav_head,
    )

    cfg = Config(render=True, rgb_px=image_size, hfov_deg=hfov_deg, step_cap=max_steps)
    env = Environment(config=cfg)

    episodes_jsonl = out_dir / "episodes.jsonl"
    episode_rows: List[dict] = []
    all_policy_ms: List[float] = []
    all_total_step_ms: List[float] = []
    action_counts = {name: 0 for name in ACTION_NAMES}

    # Group by scene to avoid repeated GLB reloads while keeping deterministic episode_id order per scene
    by_scene: Dict[str, List[object]] = {}
    for ep in episodes:
        by_scene.setdefault(ep.scene, []).append(ep)
    ordered_eps = [ep for sc in sorted(by_scene.keys()) for ep in by_scene[sc]]

    t_eval_start = time.time()
    try:
        with episodes_jsonl.open("w", encoding="utf-8") as jf:
            for idx, ep in enumerate(ordered_eps, start=1):
                t_ep = time.time()
                rgb = env.reset(ep)
                start_pos = env.position.copy()
                start_heading = float(env.heading)
                client.reset(ep.episode_id, ep.instruction)

                distances = [float(env.distance())]
                shortest = float(distances[0])
                prev_act = -1
                forward_steps = 0
                collisions = 0
                ep_actions: List[int] = []
                ep_policy_ms: List[float] = []
                ep_step_ms: List[float] = []
                ep_stop_probs: List[float] = []
                ep_polar_r_m: List[float] = []

                for step_i in range(max_steps):
                    t_step_total = time.perf_counter()
                    cur_pos = env.position.copy()
                    cur_heading = float(env.heading)
                    proprio = compute_causal_proprio(start_pos, start_heading, cur_pos, cur_heading, prev_act)

                    resp = client.step(rgb_hwc=rgb, proprio=proprio, temperature=temperature)
                    act_probs = resp.get("action_probs")
                    if act_probs is not None and len(act_probs) > 0:
                        ep_stop_probs.append(float(act_probs[0]))
                    aux_p = resp.get("aux_polar")
                    if aux_p is not None and len(aux_p) > 0:
                        ep_polar_r_m.append(float(math.expm1(max(float(aux_p[0]), 0.0))))
                    act_id = int(resp["action_id"])
                    if min_stop_steps > 0 and act_id == 0 and step_i < min_stop_steps:
                        # Optional diagnostic guard (default 0 = pure greedy policy)
                        logits = resp["action_logits"]
                        act_id = 1 + int(np.argmax(logits[1:]))

                    act_name = ACTION_NAMES[act_id]
                    action_counts[act_name] += 1
                    ep_actions.append(act_id)
                    p_ms = float(resp["policy_ms"])
                    ep_policy_ms.append(p_ms)
                    all_policy_ms.append(p_ms)

                    pos_before = env.position.copy()
                    rgb = env.step(act_name)
                    pos_after = env.position.copy()
                    step_disp = float(np.linalg.norm(pos_after - pos_before))
                    if act_id == 1:
                        forward_steps += 1
                        if step_disp < 0.125:
                            collisions += 1

                    # Metric-only distance query AFTER action execution (never seen by policy)
                    distances.append(float(env.distance()))
                    step_ms = (time.perf_counter() - t_step_total) * 1000.0
                    ep_step_ms.append(step_ms)
                    all_total_step_ms.append(step_ms)
                    prev_act = act_id

                    if act_id == 0:
                        break

                m = vln_metrics(
                    path=env.positions,
                    reference=ep.reference_path,
                    distances=distances,
                    shortest=shortest,
                    stopped=env.stopped,
                    radius=3.0,
                    dtw="fast",
                )
                coll_rate = float(collisions / forward_steps) if forward_steps > 0 else 0.0
                ep_act_counts = {
                    ACTION_NAMES[i]: int(sum(1 for a in ep_actions if a == i))
                    for i in range(len(ACTION_NAMES))
                }
                row = {
                    "episode_id": str(ep.episode_id),
                    "trajectory_id": str(ep.trajectory_id),
                    "scene": str(ep.scene),
                    "steps": int(len(ep_actions)),
                    "stopped": bool(env.stopped),
                    "forward_steps": int(forward_steps),
                    "collisions": int(collisions),
                    "collision_rate": round(coll_rate, 5),
                    "action_counts": ep_act_counts,
                    "max_stop_prob": round(float(max(ep_stop_probs)), 5) if ep_stop_probs else None,
                    "mean_stop_prob": round(float(np.mean(ep_stop_probs)), 5) if ep_stop_probs else None,
                    "min_pred_polar_r_m": round(float(min(ep_polar_r_m)), 4) if ep_polar_r_m else None,
                    "min_dist_to_goal_m": round(float(min(distances)), 4),
                    "shortest_m": round(shortest, 4),
                    "SR": m["SR"],
                    "SPL": m["SPL"],
                    "OSR": m["OSR"],
                    "NE": m["NE"],
                    "TL": m["TL"],
                    "nDTW": m["nDTW"],
                    "SDTW": m["SDTW"],
                    "p50_policy_ms": round(float(np.percentile(ep_policy_ms, 50)), 3) if ep_policy_ms else None,
                    "p95_policy_ms": round(float(np.percentile(ep_policy_ms, 95)), 3) if ep_policy_ms else None,
                    "elapsed_s": round(time.time() - t_ep, 2),
                }
                episode_rows.append(row)
                jf.write(json.dumps(row) + "\n")
                jf.flush()
                print(
                    f"[eval {idx}/{len(ordered_eps)}] ep={ep.episode_id} scene={ep.scene} "
                    f"steps={row['steps']} stopped={row['stopped']} SR={row['SR']:.0f} "
                    f"SPL={row['SPL']:.3f} NE={row['NE']:.2f}m coll={row['collision_rate']:.2f} "
                    f"p50={row['p50_policy_ms']}ms",
                    flush=True,
                )
    finally:
        env.close()
        client.close()

    agg = aggregate(episode_rows)
    total_fwd = sum(r["forward_steps"] for r in episode_rows)
    total_coll = sum(r["collisions"] for r in episode_rows)
    mean_ep_coll = float(np.mean([r["collision_rate"] for r in episode_rows])) if episode_rows else 0.0
    micro_coll = float(total_coll / total_fwd) if total_fwd > 0 else 0.0

    boot_ci = scene_clustered_bootstrap_ci(episode_rows)
    summary = {
        "status": "EVAL_COMPLETE",
        "split_key": split_key,
        "split_role": manifest["splits"][split_key].get("role"),
        "split_manifest_sha256": hashlib.sha256(split_manifest_path.read_bytes()).hexdigest(),
        "bundle_dir": str(bundle_dir),
        "worker_ready": client.ready_info,
        "num_episodes": len(episode_rows),
        "num_scenes": len({r["scene"] for r in episode_rows}),
        "max_steps": max_steps,
        "image_size": image_size,
        "hfov_deg": hfov_deg,
        "metrics": {
            "SR": agg["SR"],
            "SPL": agg["SPL"],
            "OSR": agg["OSR"],
            "NE": agg["NE"],
            "TL": agg["TL"],
            "nDTW": agg["nDTW"],
            "SDTW": agg["SDTW"],
            "collision_rate_mean_ep": round(mean_ep_coll, 5),
            "collision_rate_micro_fwd": round(micro_coll, 5),
            "total_forward_steps": total_fwd,
            "total_collisions": total_coll,
            "mean_steps": round(float(np.mean([r["steps"] for r in episode_rows])), 2),
            "stop_rate": round(float(np.mean([1.0 if r["stopped"] else 0.0 for r in episode_rows])), 4),
        },
        "scene_clustered_bootstrap_ci95": boot_ci,
        "latency_ms": {
            "policy_p50_ms": round(float(np.percentile(all_policy_ms, 50)), 3) if all_policy_ms else None,
            "policy_p95_ms": round(float(np.percentile(all_policy_ms, 95)), 3) if all_policy_ms else None,
            "policy_mean_ms": round(float(np.mean(all_policy_ms)), 3) if all_policy_ms else None,
            "e2e_step_p50_ms": round(float(np.percentile(all_total_step_ms, 50)), 3) if all_total_step_ms else None,
            "e2e_step_p95_ms": round(float(np.percentile(all_total_step_ms, 95)), 3) if all_total_step_ms else None,
            "total_steps_timed": len(all_policy_ms),
        },
        "action_counts": action_counts,
        "elapsed_s": round(time.time() - t_eval_start, 2),
        "episodes_jsonl": str(episodes_jsonl),
    }
    (out_dir / "eval_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (out_dir / "EVAL_COMPLETE").write_text("ok\n", encoding="utf-8")
    print("[EVAL_COMPLETE] " + json.dumps(summary, indent=2), flush=True)
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Real closed-loop Habitat R2R-CE evaluator (zero external geometry).")
    ap.add_argument("--bundle-dir", type=str, default="", help="Exported offline NavPolicy or Spatial-V2 bundle directory")
    ap.add_argument(
        "--spatial-v2-bundle",
        type=str,
        default="",
        help="Explicit sealed/exported Spatial-V2 Nav-VLA bundle directory",
    )
    ap.add_argument(
        "--fast-deltanet-backend",
        type=str,
        default="",
        choices=["", "reference", "solve_triangular", "triton_fwdsub"],
        help="Optional Spatial-V2 inference GatedDeltaNet backend (e.g. triton_fwdsub)",
    )
    ap.add_argument(
        "--action-exit-layer",
        type=int,
        default=None,
        help="Optional Spatial-V2 inference action early-exit layer (e.g. 24)",
    )
    ap.add_argument("--tiny", action="store_true", help="Use tiny random policy (integration test only)")
    ap.add_argument("--split-key", type=str, default="rand100", choices=sorted(SPLIT_TO_DATASET.keys()))
    ap.add_argument("--split-manifest", type=Path, default=DEFAULT_SPLIT_MANIFEST)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--max-episodes", type=int, default=0, help="0 = full split")
    ap.add_argument("--max-steps", type=int, default=200)
    ap.add_argument("--image-size", type=int, default=256)
    ap.add_argument("--hfov-deg", type=float, default=90.0)
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--min-stop-steps", type=int, default=0)
    ap.add_argument("--worker-python", type=str, default=DEFAULT_WORKER_PYTHON)
    ap.add_argument("--device", type=str, default="cuda")
    ap.add_argument(
        "--allow-untrained-nav-head",
        action="store_true",
        help="Unit tests only: allow evaluating an untrained Spatial-V2 nav head or QA-only bundle",
    )
    args = ap.parse_args()

    evaluate_closed_loop(
        bundle_dir=args.bundle_dir,
        out_dir=args.out_dir,
        split_key=args.split_key,
        split_manifest_path=args.split_manifest,
        max_episodes=args.max_episodes,
        max_steps=args.max_steps,
        image_size=args.image_size,
        hfov_deg=args.hfov_deg,
        temperature=args.temperature,
        min_stop_steps=args.min_stop_steps,
        worker_python=args.worker_python,
        tiny=args.tiny,
        device=args.device,
        spatial_v2_bundle=args.spatial_v2_bundle,
        fast_deltanet_backend=args.fast_deltanet_backend,
        action_exit_layer=args.action_exit_layer,
        allow_untrained_nav_head=args.allow_untrained_nav_head,
    )


if __name__ == "__main__":
    main()
