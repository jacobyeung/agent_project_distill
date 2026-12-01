"""Real Closed-Loop Habitat R2R-CE Evaluator (Zero Click Solver, Zero External Geometry).

Runs inside `nav_habitat024` (Python 3.9 + `habitat_sim 0.2.4` EGL) and drives an
isolated `nav_policy_worker.py` subprocess (PyTorch env) over a RAM-backed RGB memmap
(`--shm-dir`, default `/dev/shm`) + stdin/stdout `IPC_JSON:` protocol.

Strictly enforces:
  - RGB-only Habitat sensor (NO oracle depth, NO oracle clicks, NO shortest-path calls
    visible to the policy — `env.distance()` is computed strictly AFTER action selection
    purely for offline VLN-CE metric scoring).
  - Real closed-loop rollout reporting:
      SR, SPL, OSR, NE, nDTW, SDTW, collision_rate, batch-1 p50/p95 step latency (ms),
      per-episode JSONL (`episodes.jsonl`), and scene-clustered bootstrap 95% CIs.

Modes:
  - Single process (default, no `--worker-idx`): writes `episodes.jsonl`, `eval_summary.json`,
    `EVAL_COMPLETE` exactly as before.
  - Sharded (`--worker-idx i --num-workers N`): evaluates `episodes[i::N]` of the manifest order
    and writes `w{i}_episodes.jsonl` + `w{i}_meta.json` (with raw per-step latencies).
  - `--merge-only --num-workers N`: checks every shard is complete, has zero duplicate
    `episode_id`s and covers exactly the selected manifest episodes, then writes pooled
    `summary.json`, merged `episodes.jsonl`, `eval_meta.json`, `eval_summary.json`, `EVAL_COMPLETE`.

Blank-frame guard: an all-black RGB frame (max == 0) at any episode reset, or 3 consecutive all-black step frames,
raises `RuntimeError` (broken EGL / renderer or scene reload); isolated dark frames are counted in `blank_frames_seen`.
Renderer provenance (`habitat_gpu_mode`, `libgl_always_software`, `egl_vendor_files`, `habitat_numba`,
`lp_num_threads`, `blank_frames_seen`) is written to every meta / summary file; `--merge-only` refuses shards
rendered with different EGL backends.

Paths: `--navrun-root` > `$NAVRUN_ROOT` > the trinity-2-28 default. `navrun/paths.py` resolves
`navrun_inputs` as the sibling of the navrun project directory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import signal
import socket
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

WORK_DIR = Path(__file__).resolve().parent
DEFAULT_NAVRUN_ROOT = Path("/scratch/jjyeung/preserved_20261128/b15_vla/navrun")


def resolve_navrun_root(cli_value: str = "") -> Path:
    """`--navrun-root` > `$NAVRUN_ROOT` > trinity-2-28 default."""
    for cand in (cli_value, os.environ.get("NAVRUN_ROOT", "")):
        if cand:
            return Path(cand).expanduser()
    return DEFAULT_NAVRUN_ROOT


def activate_navrun_root(root: Path) -> Path:
    """Put `root` first on sys.path; refuse if `navrun` was already imported from elsewhere."""
    root_s = str(root)
    if root_s in sys.path:
        sys.path.remove(root_s)
    sys.path.insert(0, root_s)
    mod = sys.modules.get("navrun")
    if mod is not None and getattr(mod, "__file__", None):
        loaded = Path(mod.__file__).resolve().parent.parent
        if loaded != Path(root_s).resolve():
            raise RuntimeError(f"navrun already imported from {loaded}, not --navrun-root {root_s}")
    return root


NAVRUN_ROOT = resolve_navrun_root()
if str(WORK_DIR) not in sys.path:
    sys.path.insert(0, str(WORK_DIR))
if os.environ.get("NAVRUN_ROOT"):
    activate_navrun_root(NAVRUN_ROOT)
elif str(NAVRUN_ROOT) not in sys.path:
    # trinity default goes LAST so a PYTHONPATH-provided navrun always wins
    sys.path.append(str(NAVRUN_ROOT))

from nav_dataset import ACTION_NAMES, DEFAULT_SPLIT_MANIFEST as _NAV_DATASET_SPLIT_MANIFEST  # noqa: E402
from nav_dataset import compute_causal_proprio  # noqa: E402
import nav_v5_onpolicy as v5  # noqa: E402  (nav_v5: corrected frames, parity check, on-policy collector, no-model rule)

# Prefer the manifest shipped next to this file (portable code tar) over the absolute trinity path.
_LOCAL_SPLIT_MANIFEST = WORK_DIR / "manifests" / "r2rce_g4_split_manifest.json"
DEFAULT_SPLIT_MANIFEST = _LOCAL_SPLIT_MANIFEST if _LOCAL_SPLIT_MANIFEST.is_file() else _NAV_DATASET_SPLIT_MANIFEST

DEFAULT_WORKER_PYTHON = os.environ.get(
    "NAV_WORKER_PYTHON", "/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python"
)
_LEGACY_WORKER_PYTHONPATH = [
    "/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla",
    "/scratch/jjyeung/orch_home_distill",
    "/scratch/jjyeung/geo_bakeoff_kit/runtime/site",
    "/scratch/jjyeung/envs/sam3_scipy_ovl",
    "/scratch/jjyeung/envs/sam3_scipy_ovl/lib/python3.12/site-packages",
    "/scratch/jjyeung/envs/sam3_capretry_native_v1/lib/python3.12/site-packages",
    "/scratch/jjyeung/envs/p1cpu/lib/python3.12/site-packages",
]
DEFAULT_WORKER_PYTHONPATH = os.environ.get("NAV_WORKER_PYTHONPATH", ":".join(_LEGACY_WORKER_PYTHONPATH))

SPLIT_TO_DATASET = {
    "val_unseen_600_s0": "val_unseen",
    "rand100": "val_unseen",
    "val_unseen_full": "val_unseen",
    "train_10pct_s0": "train",
    "train_cal_dev": "train",
    v5.COLLECT_SPLIT_KEY: "train",  # nav_v5 on-policy collection only (56 training scenes); never a plain evaluation
}

METRIC_KEYS_VLN = ("NE", "SR", "SPL", "OSR", "TL", "nDTW", "SDTW")

# Only a split whose manifest role is exactly this may be traced for offline STOP-threshold calibration.
CALIBRATION_SPLIT_ROLE = "TRAIN_CAL_DEV_CALIBRATION_ONLY"
NEVER_TRACE_SPLIT_KEYS = ("val_unseen_600_s0", "val_unseen_full", "rand100", "test")
# Split keys with these prefixes are evaluation / smoke splits and are never traced, whatever their manifest says.
NEVER_TRACE_SPLIT_PREFIXES = ("val_unseen", "val_seen", "rand100", "test")
# The 5 frozen train_cal_dev scenes (manifests/r2rce_train_cal_dev_manifest.json, raw R2R-CE `train`). Tracing admits
# only episodes from these scenes, so no val_unseen episode can be relabeled into a calibration split.
TRAIN_CAL_DEV_SCENES = ("1LXtFkjw3qL", "5q7pvUzZiYa", "7y3sRwLe3Va", "VFuaQ6m2Qom", "VLzqgDo317F")
_TRAIN_CAL_DEV_SCENES_LC = frozenset(s.lower() for s in TRAIN_CAL_DEV_SCENES)
# The frozen 84 train_cal_dev episode ids, in manifest order (manifests/r2rce_train_cal_dev_manifest.json, sha256
# 9e7741e7a2b62676564e8a59947e8062a3d22c0b356be6a1c8efeb82c2579237). Tracing admits only unique ids from this set, so a
# replacement manifest can never select another population inside the 5 calibration scenes.
TRAIN_CAL_DEV_MANIFEST_SHA256 = "9e7741e7a2b62676564e8a59947e8062a3d22c0b356be6a1c8efeb82c2579237"
TRAIN_CAL_DEV_ORDERED_ID_SHA256 = "ac13956819dddf67092b082483de4d9b2741b89c5efa443de109ac836a0c1f17"
TRAIN_CAL_DEV_EPISODE_ID_ORDER = (
    "7430", "86", "4513", "591", "7133", "434", "3598", "8301", "2317", "9918", "7695", "3601", "9214", "9379",
    "1936", "9406", "4908", "4190", "6692", "5950", "10189", "3273", "2255", "10057", "9196", "7199", "2253",
    "6651", "9805", "5223", "6260", "965", "4871", "267", "3622", "2314", "7246", "2134", "443", "3150", "8828",
    "3001", "2639", "3504", "2328", "10618", "5961", "802", "3235", "1965", "3987", "2257", "10445", "2916", "1636",
    "5073", "4429", "5683", "801", "3947", "4315", "5934", "8921", "10320", "3671", "1499", "8998", "4747", "6220",
    "742", "8514", "5815", "6516", "10390", "4077", "10065", "3596", "7598", "964", "8284", "7134", "4427", "442",
    "1964",
)
TRAIN_CAL_DEV_EPISODE_IDS = frozenset(TRAIN_CAL_DEV_EPISODE_ID_ORDER)
TRACE_RAW_SPLIT = "train"
STOP_DECISION_MODES = ("prob", "rem_dist", "prob_or_rem_dist")
SUCCESS_RADIUS_M = 3.0
STOP_TRACE_FIELDS = ("step", "stop_prob", "pred_rem_dist_m", "dist_to_goal_m", "path_len_m")
# Offline grids: log-spaced 1e-4..1e-1 (4 per decade) + linear 0.10..0.95 for p_stop; 0.25..3.0 m for pred_rem_dist_m.
STOP_PROB_TAU_GRID = tuple(
    sorted({round(10.0 ** (-4.0 + 0.25 * i), 8) for i in range(13)} | {round(0.10 + 0.05 * i, 8) for i in range(18)})
)
REM_DIST_TAU_GRID_M = tuple(round(0.25 * i, 8) for i in range(1, 13))
# Compact grid for the combined `prob_or_rem_dist` rule (STOP at the first step with p_stop >= tp OR pred_rem <= tr).
COMBINED_PROB_TAU_GRID = (0.1, 0.25, 0.5, 0.75)
COMBINED_REM_DIST_TAU_GRID_M = (0.5, 1.0, 1.5, 2.0)


def resolve_raw_split(manifest: dict, split_key: str) -> str:
    """Raw R2R-CE split for a manifest split: explicit `raw_split`, else the built-in map, else `val_unseen`."""
    entry = manifest["splits"][split_key]
    return str(entry.get("raw_split") or SPLIT_TO_DATASET.get(split_key, "val_unseen"))


def _scene_key(scene: object) -> str:
    """Case-insensitive MP3D scene id from a bare id, `mp3d/<id>/<id>.glb` or a path."""
    name = Path(str(scene)).name
    if name.lower().endswith(".glb"):
        name = name[: -len(".glb")]
    return name.lower()


def _is_eval_split_key(split_key: str) -> bool:
    key = str(split_key).lower()
    return split_key in NEVER_TRACE_SPLIT_KEYS or key.startswith(NEVER_TRACE_SPLIT_PREFIXES)


def assert_trace_allowed(manifest: dict, split_key: str) -> None:
    """`--trace-stop-curve` tunes STOP thresholds, so it is refused on anything but the frozen calibration split.

    Requires ALL of: role `TRAIN_CAL_DEV_CALIBRATION_ONLY`, explicit `raw_split == "train"`, a split key that is not an
    eval / smoke split, a non-empty manifest `scene_ids` list inside the 5 frozen train_cal_dev scenes, and a
    non-empty, duplicate-free `episode_ids` list inside the frozen 84 train_cal_dev ids.
    """
    entry = manifest.get("splits", {}).get(split_key, {})
    entry = entry if isinstance(entry, dict) else {}
    role = entry.get("role")
    raw_split = entry.get("raw_split")
    scene_ids = entry.get("scene_ids")
    problems: List[str] = list(trace_episode_id_problems(entry.get("episode_ids")))
    if role != CALIBRATION_SPLIT_ROLE:
        problems.append(f"role={role!r}")
    if _is_eval_split_key(split_key):
        problems.append("split_key is an evaluation/smoke split")
    if raw_split != TRACE_RAW_SPLIT:
        problems.append(f"raw_split={raw_split!r} (need {TRACE_RAW_SPLIT!r})")
    if not isinstance(scene_ids, list) or not scene_ids:
        problems.append("manifest scene_ids missing")
    else:
        bad = sorted({str(sc) for sc in scene_ids if _scene_key(sc) not in _TRAIN_CAL_DEV_SCENES_LC})
        if bad:
            problems.append(f"scene_ids outside the frozen train_cal_dev scenes: {bad[:10]}")
    if problems:
        raise ValueError(
            f"--trace-stop-curve is only allowed on split_role={CALIBRATION_SPLIT_ROLE!r} with raw_split='train' and "
            f"the frozen train_cal_dev scenes; refusing split_key={split_key!r}: " + "; ".join(problems)
            + " (evaluation splits can never be tuned)"
        )


def trace_episode_id_problems(episode_ids: object) -> List[str]:
    """Problems with a traced episode-id list: missing / empty, duplicates, or ids outside the frozen 84."""
    if not isinstance(episode_ids, (list, tuple)) or not episode_ids:
        return ["episode_ids missing"]
    ids = [str(e) for e in episode_ids]
    problems: List[str] = []
    dups = sorted(e for e, c in Counter(ids).items() if c > 1)
    if dups:
        problems.append(f"duplicate episode_ids: {dups[:10]} ({len(dups)})")
    foreign = sorted({e for e in ids if e not in TRAIN_CAL_DEV_EPISODE_IDS})
    if foreign:
        problems.append(f"episode_ids outside the frozen 84 train_cal_dev ids: {foreign[:10]} ({len(foreign)})")
    return problems


def assert_trace_episode_ids_allowed(episode_ids: Sequence[object], what: str = "episodes") -> None:
    """Every traced episode id is unique and one of the frozen 84 train_cal_dev ids (raises otherwise)."""
    problems = trace_episode_id_problems(list(episode_ids))
    if problems:
        raise ValueError(
            f"--trace-stop-curve is only allowed on the frozen train_cal_dev episodes; refusing {len(episode_ids)} "
            f"{what}: " + "; ".join(problems)
        )


def trace_population_info(episode_ids: Sequence[object]) -> Dict[str, object]:
    """Which part of the frozen population a trace covers (the full 84 in frozen order, or a prefix / subset)."""
    ids = [str(e) for e in episode_ids]
    return {
        "n_episodes": len(ids),
        "ordered_id_sha256": ordered_id_sha256(ids),
        "is_full_frozen_train_cal_dev": tuple(ids) == TRAIN_CAL_DEV_EPISODE_ID_ORDER,
        "frozen_ordered_id_sha256": TRAIN_CAL_DEV_ORDERED_ID_SHA256,
    }


def assert_trace_scenes_allowed(scenes: Sequence[object], what: str = "episodes") -> None:
    """Every traced episode must come from a frozen train_cal_dev scene (catches relabeled val_unseen episodes)."""
    bad = sorted({str(sc) for sc in scenes if _scene_key(sc) not in _TRAIN_CAL_DEV_SCENES_LC})
    if bad or not len(scenes):
        raise ValueError(
            f"--trace-stop-curve is only allowed on the frozen train_cal_dev scenes; refusing {len(scenes)} {what} "
            f"with scenes outside them: {bad[:10]}"
        )


def _first_stop_index(trace: Sequence[list], prob_tau: Optional[float], rem_tau_m: Optional[float]) -> Optional[int]:
    """First trace step where the greedy rule fires: p_stop >= prob_tau OR pred_rem_dist_m <= rem_tau_m (None = off)."""
    for i, t in enumerate(trace):
        if prob_tau is not None and t[1] is not None and float(t[1]) >= float(prob_tau):
            return i
        if rem_tau_m is not None and t[2] is not None and float(t[2]) <= float(rem_tau_m):
            return i
    return None


def _offline_episode_outcome(row: dict, stop_idx: Optional[int], radius_m: float) -> Dict[str, object]:
    """SR / SPL / NE / OSR / steps of one traced episode had STOP fired at trace index `stop_idx` (navrun.metrics).

    The real thresholded rollout equals the STOP-suppressed trace up to `stop_idx`; STOP does not move the agent, so its
    goal distances are `dist_to_goal_m[:stop_idx + 1]` and its OSR is the prefix minimum (navrun: `min(d) < radius`).
    Without a crossing the real rollout IS the traced one: SR / SPL / NE / steps apply unchanged, and its OSR is
    recomputed at `radius_m` from every traced goal distance (the stored row `OSR` is the 3 m value only).
    """
    trace = row["stop_trace"]
    shortest = float(row.get("stop_trace_shortest_m", row["shortest_m"]))
    if stop_idx is None:
        osr = float(min([float(t[3]) for t in trace] + [float(row["NE"])]) < radius_m)
        return {"SR": 0.0, "SPL": 0.0, "NE": float(row["NE"]), "OSR": osr,
                "steps": int(row.get("steps", len(trace))), "stopped": False}
    dist = float(trace[stop_idx][3])
    tl = float(trace[stop_idx][4])
    sr = float(dist < radius_m)
    spl = (shortest / max(shortest, tl) if shortest > 0 else float(tl == 0)) if sr else 0.0
    osr = float(min(float(t[3]) for t in trace[: stop_idx + 1]) < radius_m)
    return {"SR": sr, "SPL": spl, "NE": dist, "OSR": osr, "steps": int(stop_idx) + 1, "stopped": True}


def _curve_entry(rows: Sequence[dict], prob_tau: Optional[float], rem_tau_m: Optional[float], radius_m: float) -> dict:
    outs, stop_steps = [], []
    for r in rows:
        idx = _first_stop_index(r["stop_trace"], prob_tau, rem_tau_m)
        outs.append(_offline_episode_outcome(r, idx, radius_m))
        if idx is not None:
            stop_steps.append(int(r["stop_trace"][idx][0]))
    n = max(len(rows), 1)
    return {
        "SR": float(sum(o["SR"] for o in outs) / n),
        "SPL": float(sum(o["SPL"] for o in outs) / n),
        "NE": float(sum(o["NE"] for o in outs) / n),
        "OSR": float(sum(o["OSR"] for o in outs) / n),
        "mean_steps": float(sum(o["steps"] for o in outs) / n),
        "stop_rate": float(sum(1 for o in outs if o["stopped"]) / n),
        "mean_stop_step": float(np.mean(stop_steps)) if stop_steps else None,
    }


def _curve_for(rows: Sequence[dict], col: int, taus: Sequence[float], radius_m: float) -> List[dict]:
    """Marginal curve: col 1 = p_stop >= tau, col 2 = pred_rem_dist_m <= tau."""
    return [
        {"tau": float(tau), **_curve_entry(rows, tau if col == 1 else None, tau if col == 2 else None, radius_m)}
        for tau in taus
    ]


def compute_stop_calibration_curve(
    rows: Sequence[dict],
    radius_m: float = SUCCESS_RADIUS_M,
    prob_taus: Sequence[float] = STOP_PROB_TAU_GRID,
    rem_taus_m: Sequence[float] = REM_DIST_TAU_GRID_M,
    combined_prob_taus: Sequence[float] = COMBINED_PROB_TAU_GRID,
    combined_rem_taus_m: Sequence[float] = COMBINED_REM_DIST_TAU_GRID_M,
) -> Dict[str, object]:
    """Exact offline SR / SPL / NE / OSR / mean_steps per threshold from STOP-suppressed greedy traces.

    Under greedy decoding the rollout with threshold tau is identical to the traced rollout up to the first step whose
    p_stop >= tau (or pred_rem_dist_m <= tau, or either for `prob_or_rem_dist`), where it stops; so one traced pass
    gives every threshold's navrun metrics on the prefix ending at that STOP.
    """
    traced = [r for r in rows if isinstance(r.get("stop_trace"), list)]
    if len(traced) != len(rows) or not rows:
        raise ValueError(f"stop calibration needs a stop_trace on every row ({len(traced)}/{len(rows)})")
    prob_curve = _curve_for(traced, 1, prob_taus, radius_m)
    has_rem = all(all(t[2] is not None for t in r["stop_trace"]) for r in traced)
    rem_curve = _curve_for(traced, 2, rem_taus_m, radius_m) if has_rem else None
    combined_curve = (
        [
            {"tau_prob": float(tp), "tau_rem_dist_m": float(tr), **_curve_entry(traced, tp, tr, radius_m)}
            for tp in combined_prob_taus
            for tr in combined_rem_taus_m
        ]
        if has_rem
        else None
    )

    def _best(curve: Optional[List[dict]], key: str) -> Optional[dict]:
        if not curve:
            return None
        return max(curve, key=lambda e: (e[key], e["SPL"] if key == "SR" else e["SR"]))

    return {
        "n_episodes": len(traced),
        "radius_m": float(radius_m),
        "fields": list(STOP_TRACE_FIELDS),
        "stop_prob": prob_curve,
        "pred_rem_dist_m": rem_curve,
        "best_stop_prob_by_SR": _best(prob_curve, "SR"),
        "best_stop_prob_by_SPL": _best(prob_curve, "SPL"),
        "best_pred_rem_dist_m_by_SR": _best(rem_curve, "SR"),
        "best_pred_rem_dist_m_by_SPL": _best(rem_curve, "SPL"),
        "prob_or_rem_dist": combined_curve,
        "best_prob_or_rem_dist_by_SR": _best(combined_curve, "SR"),
        "best_prob_or_rem_dist_by_SPL": _best(combined_curve, "SPL"),
    }


def _sigterm_to_systemexit(signum, frame) -> None:  # noqa: ARG001
    """SIGTERM -> SystemExit(143) so every `finally` closes Habitat and the policy worker."""
    raise SystemExit(143)


def install_sigterm_handler() -> None:
    signal.signal(signal.SIGTERM, _sigterm_to_systemexit)


def ordered_id_sha256(ids: Sequence[str]) -> str:
    """Same as `navrun.io.ordered_id_sha256`: UTF-8 ids, each LF-terminated, in evaluation order."""
    return hashlib.sha256("".join(str(i) + "\n" for i in ids).encode()).hexdigest()


def aggregate_vln(rows: Sequence[dict]) -> Dict[str, object]:
    """Same as `navrun.metrics.aggregate` (mean over non-None values) without importing scipy."""
    out: Dict[str, object] = {"n": len(rows)}
    for k in METRIC_KEYS_VLN:
        vals = [r[k] for r in rows if r.get(k) is not None]
        out[k] = float(np.mean(vals)) if vals else None
    return out


def _round_pct(vals: Sequence[float], q: float) -> Optional[float]:
    return round(float(np.percentile(vals, q)), 3) if len(vals) else None


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(str(tmp), str(path))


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


def _all_finite(vals: object) -> bool:
    if vals is None:
        return True
    try:
        arr = np.asarray(vals, dtype=np.float64)
    except (TypeError, ValueError):
        return False
    return bool(np.all(np.isfinite(arr)))


class PolicyIPCClient:
    """Drives `nav_policy_worker.py` over a memmap RGB buffer + stdin/stdout `IPC_JSON:` lines."""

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
        cuda_visible_devices: Optional[str] = None,
        stop_threshold: Optional[float] = None,
        stop_rem_dist_m: Optional[float] = None,
        stop_decision_mode: Optional[str] = None,
        suppress_stop: bool = False,
    ) -> None:
        if not tiny:
            validate_eval_bundle_for_closed_loop(
                spatial_v2_bundle or bundle_dir,
                allow_untrained_nav_head=allow_untrained_nav_head,
            )
        self.proc: Optional[subprocess.Popen] = None
        self._stderr_fh = None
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
        if stop_threshold is not None:
            cmd.extend(["--stop-threshold", repr(float(stop_threshold))])
        if stop_rem_dist_m is not None:
            cmd.extend(["--stop-rem-dist-m", repr(float(stop_rem_dist_m))])
        if stop_decision_mode:
            cmd.extend(["--stop-decision-mode", str(stop_decision_mode)])
        if suppress_stop:
            cmd.append("--suppress-stop")

        env = os.environ.copy()
        env["PYTHONPATH"] = worker_pythonpath
        env["PYTHONNOUSERSITE"] = "1"
        env["TOKENIZERS_PARALLELISM"] = "false"
        # The Habitat env's LD_LIBRARY_PATH (conda libstdc++) must never leak into the PyTorch worker.
        if "NAV_WORKER_LD_LIBRARY_PATH" in os.environ:
            env["LD_LIBRARY_PATH"] = os.environ["NAV_WORKER_LD_LIBRARY_PATH"]
        # Pins the PyTorch policy worker to its own GPU, independent of the Habitat process's CUDA_VISIBLE_DEVICES
        # (which may be unset so EGL sees every device). None = inherit.
        if cuda_visible_devices is not None:
            env["CUDA_VISIBLE_DEVICES"] = str(cuda_visible_devices)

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
        try:
            self.ready_info = self._read_ipc()
            if not self.ready_info.get("ready"):
                raise RuntimeError(f"Policy worker failed to become ready: {self.ready_info}")
        except BaseException:
            # SIGTERM / failure during the cold load must never orphan the worker.
            self.close()
            raise

    @property
    def pid(self) -> Optional[int]:
        return self.proc.pid if self.proc is not None else None

    def _read_ipc(self) -> Dict[str, object]:
        assert self.proc is not None and self.proc.stdout is not None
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
        assert self.proc is not None and self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        resp = self._read_ipc()
        if "error" in resp:
            raise RuntimeError(f"Policy worker error on {payload.get('cmd')}: {resp['error']}")
        return resp

    def reset(self, episode_id: str, instruction: str) -> Dict[str, object]:
        return self._send({"cmd": "reset", "episode_id": str(episode_id), "instruction": str(instruction)})

    def step(self, rgb_hwc: np.ndarray, proprio: np.ndarray, temperature: float = 0.0) -> Dict[str, object]:
        if rgb_hwc.shape != (self.image_size, self.image_size, 3):
            raise ValueError(f"Expected RGB shape {(self.image_size, self.image_size, 3)}, got {rgb_hwc.shape}")
        self.rgb_buf[:] = rgb_hwc
        self.rgb_buf.flush()
        resp = self._send({"cmd": "step", "proprio": [float(x) for x in proprio], "temperature": float(temperature)})
        # Fail closed on any non-finite policy output (the worker checks too).
        for key in ("action_logits", "action_probs", "aux_polar", "policy_ms", "pred_rem_dist_m"):
            if not _all_finite(resp.get(key)):
                raise RuntimeError(f"Non-finite policy output {key}={resp.get(key)!r}")
        act_id = resp.get("action_id")
        if not isinstance(act_id, int) or not (0 <= act_id < len(ACTION_NAMES)):
            raise RuntimeError(f"Invalid policy action_id={act_id!r}")
        return resp

    def close(self, timeout_s: float = 15.0) -> None:
        """Ask the worker to quit (never blocks on its reply), then terminate/kill it."""
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                    proc.stdin.flush()
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        if self._stderr_fh is not None:
            self._stderr_fh.close()
            self._stderr_fh = None


def _check_mesa_llvm_isolation(gpu_device_id: int) -> None:
    """Fail fast instead of segfaulting: Mesa llvmpipe (LIBGL_ALWAYS_SOFTWARE=1) JITs shaders with its own LLVM, and
    numba's llvmlite libLLVM-14 in the same process hijacks it through STB_GNU_UNIQUE statics. The launcher's mesa
    mode puts habitat_numba_stub/ first on PYTHONPATH so habitat_sim -> quaternion never loads llvmlite."""
    if int(gpu_device_id) == -1 and os.environ.get("LIBGL_ALWAYS_SOFTWARE") == "1" and "llvmlite" in sys.modules:
        raise RuntimeError(
            "Mesa software EGL with llvmlite loaded would segfault in llvmpipe's first shader JIT; "
            "put habitat_numba_stub/ first on PYTHONPATH for the Habitat process"
        )


BLANK_STREAK_LIMIT = 3  # consecutive all-black step frames that abort the run (a reset frame aborts at once)


def _rgb_is_blank(rgb: object) -> bool:
    a = np.asarray(rgb)
    return a.size == 0 or int(a.max()) == 0


def _blank_frame_error(ep: object, step: int, streak: int, habitat_gpu_mode: Optional[str] = None) -> RuntimeError:
    where = (
        "at episode reset (step 0)"
        if step == 0
        else f"for {streak} consecutive steps (steps {step - streak + 1}..{step})"
    )
    return RuntimeError(
        f"Blank RGB frame rendered {where}: episode_id={getattr(ep, 'episode_id', '?')} "
        f"scene={getattr(ep, 'scene', '?')} (all pixels 0). The EGL renderer or scene load is broken "
        f"(habitat_gpu_mode={habitat_gpu_mode!r}, "
        f"__EGL_VENDOR_LIBRARY_FILENAMES={os.environ.get('__EGL_VENDOR_LIBRARY_FILENAMES')!r}); "
        "refusing to score blank frames"
    )


def renderer_provenance(habitat_gpu_mode: Optional[str], blank_frames_seen: int) -> dict:
    """How this Habitat process rendered (EGL backend + numba stub state); identical across pooled shards."""
    return {
        "habitat_gpu_mode": habitat_gpu_mode or None,
        "libgl_always_software": os.environ.get("LIBGL_ALWAYS_SOFTWARE"),
        "egl_vendor_files": os.environ.get("__EGL_VENDOR_LIBRARY_FILENAMES"),
        "habitat_numba": getattr(sys.modules.get("numba"), "__version__", None),
        "lp_num_threads": os.environ.get("LP_NUM_THREADS"),
        "blank_frames_seen": int(blank_frames_seen),
    }


class _HabitatGpuProxy:
    """Delegates to `habitat_sim` but pins `SimulatorConfiguration().gpu_device_id` (CUDA device id matched against
    each EGL device's EGL_CUDA_DEVICE_NV; -1 = Magnum's default EGL device, selectable with MAGNUM_DEVICE)."""

    def __init__(self, hs_module: object, gpu_device_id: int) -> None:
        self._hs = hs_module
        self._gpu_device_id = int(gpu_device_id)

    def SimulatorConfiguration(self, *args, **kwargs):  # noqa: N802 (mirror habitat_sim API)
        _check_mesa_llvm_isolation(self._gpu_device_id)
        sc = self._hs.SimulatorConfiguration(*args, **kwargs)
        sc.gpu_device_id = self._gpu_device_id
        return sc

    def __getattr__(self, name: str):
        return getattr(self._hs, name)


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
    ep_ids = selected_manifest_episode_ids(manifest, split_key, max_episodes)
    ep_id_set = set(ep_ids)

    raw_split = resolve_raw_split(manifest, split_key)
    raw_path = R2R / raw_split / f"{raw_split}.json.gz"
    by_id = {str(ep.episode_id): ep for ep in load_episodes(raw_path) if str(ep.episode_id) in ep_id_set}
    # Preserve deterministic manifest order
    ordered = [by_id[eid] for eid in ep_ids if eid in by_id]
    return ordered, manifest


def selected_manifest_episode_ids(manifest: dict, split_key: str, max_episodes: int = 0) -> List[str]:
    ep_ids = [str(eid) for eid in manifest["splits"][split_key]["episode_ids"]]
    ep_ids = v5.apply_episode_slice(ep_ids, split_key)  # nav_v5: NAV_EPISODE_SLICE (train_cal_dev / collection only)
    if max_episodes > 0:
        ep_ids = ep_ids[:max_episodes]
    return ep_ids


def shard_episodes(items: Sequence[object], worker_idx: int, num_workers: int) -> List[object]:
    """Disjoint round-robin shard `items[worker_idx::num_workers]`."""
    if num_workers < 1 or not (0 <= worker_idx < num_workers):
        raise ValueError(f"Invalid shard worker_idx={worker_idx} num_workers={num_workers}")
    return list(items[worker_idx::num_workers])


def build_summary(
    episode_rows: Sequence[dict],
    all_policy_ms: Sequence[float],
    all_total_step_ms: Sequence[float],
    action_counts: Dict[str, int],
) -> Dict[str, object]:
    """Pooled metrics, scene-clustered bootstrap CIs and batch-1 latency percentiles."""
    agg = aggregate_vln(episode_rows)
    total_fwd = sum(r["forward_steps"] for r in episode_rows)
    total_coll = sum(r["collisions"] for r in episode_rows)
    mean_ep_coll = float(np.mean([r["collision_rate"] for r in episode_rows])) if episode_rows else 0.0
    micro_coll = float(total_coll / total_fwd) if total_fwd > 0 else 0.0
    return {
        "num_episodes": len(episode_rows),
        "num_scenes": len({r["scene"] for r in episode_rows}),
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
            "mean_steps": round(float(np.mean([r["steps"] for r in episode_rows])), 2) if episode_rows else None,
            "stop_rate": round(float(np.mean([1.0 if r["stopped"] else 0.0 for r in episode_rows])), 4)
            if episode_rows
            else None,
        },
        "scene_clustered_bootstrap_ci95": scene_clustered_bootstrap_ci(episode_rows),
        "latency_ms": {
            "policy_p50_ms": _round_pct(all_policy_ms, 50),
            "policy_p95_ms": _round_pct(all_policy_ms, 95),
            "policy_mean_ms": round(float(np.mean(all_policy_ms)), 3) if len(all_policy_ms) else None,
            "e2e_step_p50_ms": _round_pct(all_total_step_ms, 50),
            "e2e_step_p95_ms": _round_pct(all_total_step_ms, 95),
            "total_steps_timed": len(all_policy_ms),
        },
        "action_counts": dict(action_counts),
    }


def default_shm_path(shm_dir: Optional[Path], worker_idx: Optional[int], gpu: Optional[str] = None) -> Path:
    """Unique per process: GPU tag + worker index + PID, so parallel workers never share a buffer."""
    if shm_dir is None:
        dev_shm = Path("/dev/shm")
        shm_dir = dev_shm if (dev_shm.is_dir() and os.access(str(dev_shm), os.W_OK)) else Path(
            os.environ.get("TMPDIR", "/tmp")
        )
    gpu_src = gpu if gpu is not None else os.environ.get("CUDA_VISIBLE_DEVICES", "0")
    gpu_tag = gpu_src.replace(",", "_").replace("/", "_") or "none"
    w_tag = "s" if worker_idx is None else str(int(worker_idx))
    return Path(shm_dir) / f"nav_e2e_vla_ipc_rgb_g{gpu_tag}_w{w_tag}_p{os.getpid()}.bin"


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
    worker_pythonpath: str = DEFAULT_WORKER_PYTHONPATH,
    shm_dir: Optional[Path] = None,
    ready_marker_file: Optional[Path] = None,
    worker_idx: Optional[int] = None,
    num_workers: int = 1,
    habitat_gpu_device_id: Optional[int] = None,
    worker_cuda_visible_devices: Optional[str] = None,
    habitat_gpu_mode: Optional[str] = None,
    stop_threshold: Optional[float] = None,
    stop_rem_dist_m: Optional[float] = None,
    stop_decision_mode: Optional[str] = None,
    trace_stop_curve: bool = False,
    frame_pipeline: str = v5.FRAME_PIPELINE_TRAIN,
    collect_onpolicy_dir: Optional[Path] = None,
    parity_shard_dir: Optional[Path] = None,
    parity_episodes: int = 2,
) -> dict:
    sharded = worker_idx is not None
    collect = collect_onpolicy_dir is not None
    render_px = v5.render_px_for(frame_pipeline, image_size)  # raises on an unknown pipeline
    if collect or split_key == v5.COLLECT_SPLIT_KEY:
        # Fail closed BEFORE any simulator / policy start-up: collection runs only on the frozen collection split (56
        # training scenes), greedy, STOP suppressed, training-pipeline frames; that split is never evaluated plainly.
        if not collect or split_key != v5.COLLECT_SPLIT_KEY:
            raise ValueError(f"on-policy collection needs --collect-onpolicy-dir AND --split-key {v5.COLLECT_SPLIT_KEY}")
        if trace_stop_curve or float(temperature) != 0.0 or int(min_stop_steps) != 0:
            raise ValueError("on-policy collection needs --temperature 0, --min-stop-steps 0 and no --trace-stop-curve")
        if frame_pipeline != v5.FRAME_PIPELINE_TRAIN:
            raise ValueError("on-policy collection needs the training frame pipeline")
        if parity_shard_dir is None:
            raise ValueError("on-policy collection needs the parity check (--parity-shard-dir)")
        if int(num_workers) != 1:
            raise ValueError("on-policy collection writes one shard index per job: --num-workers 1 only")
        v5.assert_collect_manifest_allowed(
            json.loads(Path(split_manifest_path).read_text(encoding="utf-8")), split_key,
            json.loads((WORK_DIR / "manifests" / "r2rce_g4_split_manifest.json").read_text(encoding="utf-8")),
        )
    if stop_decision_mode is not None and stop_decision_mode not in STOP_DECISION_MODES:
        raise ValueError(f"stop_decision_mode must be one of {STOP_DECISION_MODES}, got {stop_decision_mode!r}")
    if trace_stop_curve:
        # Fail closed BEFORE any simulator / policy start-up: only the calibration-only split may be traced.
        assert_trace_allowed(json.loads(Path(split_manifest_path).read_text(encoding="utf-8")), split_key)
        if float(temperature) != 0.0 or int(min_stop_steps) != 0:
            raise ValueError("--trace-stop-curve needs greedy decoding: --temperature 0 and --min-stop-steps 0")
    if habitat_gpu_device_id is not None and int(habitat_gpu_device_id) < -1:
        raise ValueError(f"habitat_gpu_device_id must be >= -1 (-1 = default EGL device), got {habitat_gpu_device_id}")
    if not sharded and num_workers != 1:
        raise ValueError("--num-workers > 1 requires --worker-idx (or --merge-only)")
    if not tiny:
        validate_eval_bundle_for_closed_loop(
            spatial_v2_bundle or bundle_dir,
            allow_untrained_nav_head=allow_untrained_nav_head,
        )
    from navrun import paths as navrun_paths
    from navrun.config import Config
    from navrun.metrics import metrics as vln_metrics
    from navrun.sim import Environment

    episodes, manifest = load_eval_episodes(split_manifest_path, split_key, max_episodes=max_episodes)
    if not episodes:
        raise RuntimeError(f"No episodes selected for split_key={split_key}")
    if trace_stop_curve:
        # Second gate on the LOADED episodes (still before any output, worker or simulator): relabeled val_unseen
        # episodes or a non-train raw split never reach a trace.
        assert_trace_allowed(manifest, split_key)
        if resolve_raw_split(manifest, split_key) != TRACE_RAW_SPLIT:
            raise ValueError(f"--trace-stop-curve is only allowed on raw_split={TRACE_RAW_SPLIT!r}")
        assert_trace_scenes_allowed([ep.scene for ep in episodes], "loaded episodes")
        assert_trace_episode_ids_allowed([str(ep.episode_id) for ep in episodes], "loaded episodes")
    if collect:
        v5.assert_collect_episodes_allowed(episodes)
        if {str(ep.episode_id) for ep in episodes} & set(TRAIN_CAL_DEV_EPISODE_IDS):
            raise ValueError("on-policy collection refuses train_cal_dev episodes")
    out_dir.mkdir(parents=True, exist_ok=True)
    selected_ids = selected_manifest_episode_ids(manifest, split_key, max_episodes)
    if [str(ep.episode_id) for ep in episodes] != selected_ids:
        missing = sorted(set(selected_ids) - {str(ep.episode_id) for ep in episodes})
        raise RuntimeError(f"{len(missing)} manifest episodes missing from raw {split_key} data: {missing[:10]}")
    if sharded:
        episodes = shard_episodes(episodes, int(worker_idx), int(num_workers))
    prefix = f"w{int(worker_idx)}_" if sharded else ""

    if shm_path is None:
        shm_path = default_shm_path(shm_dir, worker_idx, gpu=worker_cuda_visible_devices)
    manifest_sha = hashlib.sha256(split_manifest_path.read_bytes()).hexdigest()

    client: Optional[PolicyIPCClient] = None
    env = None
    episodes_jsonl = out_dir / f"{prefix}episodes.jsonl"
    episode_rows: List[dict] = []
    all_policy_ms: List[float] = []
    all_total_step_ms: List[float] = []
    action_counts = {name: 0 for name in ACTION_NAMES}
    blank_frames_seen = 0

    # Group by scene to avoid repeated GLB reloads while keeping deterministic episode_id order per scene
    by_scene: Dict[str, List[object]] = {}
    for ep in episodes:
        by_scene.setdefault(ep.scene, []).append(ep)
    ordered_eps = [ep for sc in sorted(by_scene.keys()) for ep in by_scene[sc]]

    t_eval_start = time.time()
    parity_result: Optional[dict] = None
    parity_eps: List[object] = []
    parity_index: Optional[dict] = None
    onpolicy_records: List[dict] = []
    try:
        if parity_shard_dir is not None:
            # nav_v5 parity check, training side first (one model on the GPU at a time). Uses the job's own first
            # episodes that exist in the training shards (their scenes are in this job's asset tar).
            if not collect and split_key != "train_cal_dev":
                raise ValueError("the parity check runs on train_cal_dev or collection jobs only (training-scene assets)")
            parity_index = json.loads((Path(parity_shard_dir) / "index.json").read_text(encoding="utf-8"))
            pick = v5.pick_parity_episodes(parity_index, [str(ep.episode_id) for ep in ordered_eps], parity_episodes,
                                           max_steps=max_steps)
            if len(pick) < max(1, int(parity_episodes)):
                raise RuntimeError(f"parity check: only {len(pick)} of the job's episodes are in the training shards")
            parity_eps = [ep for ep in ordered_eps if str(ep.episode_id) in set(pick)]
            v5.run_parity_trainside(
                str(spatial_v2_bundle or bundle_dir), worker_python, worker_pythonpath, worker_cuda_visible_devices,
                Path(parity_shard_dir), [str(ep.episode_id) for ep in parity_eps],
                sorted({str(ep.scene) for ep in parity_eps}), out_dir / f"{prefix}parity_train.jsonl",
            )
        client = PolicyIPCClient(
            bundle_dir=bundle_dir,
            shm_path=shm_path,
            image_size=image_size,
            worker_python=worker_python,
            worker_pythonpath=worker_pythonpath,
            tiny=tiny,
            device=device,
            stderr_log=out_dir / f"{prefix}policy_worker.stderr.log",
            spatial_v2_bundle=spatial_v2_bundle,
            fast_deltanet_backend=fast_deltanet_backend,
            action_exit_layer=action_exit_layer,
            allow_untrained_nav_head=allow_untrained_nav_head,
            cuda_visible_devices=worker_cuda_visible_devices,
            stop_threshold=stop_threshold,
            stop_rem_dist_m=stop_rem_dist_m,
            stop_decision_mode=stop_decision_mode,
            suppress_stop=bool(trace_stop_curve or collect),
        )
        if ready_marker_file is not None:
            ready_marker_file.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write_text(
                ready_marker_file,
                json.dumps(
                    {
                        "worker_idx": worker_idx,
                        "pid": os.getpid(),
                        "policy_worker_pid": client.pid,
                        "ready_info": client.ready_info,
                        "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    }
                )
                + "\n",
            )

        # nav_v5: the default frame pipeline renders at the training shards' 512 px and feeds the policy the training
        # read path's frames (PIL bilinear to image_size + JPEG q90 + decode); `native` = the pre-v5 256 px render.
        cfg = Config(render=True, rgb_px=render_px, hfov_deg=hfov_deg, step_cap=max_steps)
        env = Environment(config=cfg)
        if habitat_gpu_device_id is not None:  # None = navrun default; -1 = Magnum default EGL device
            env.hs = _HabitatGpuProxy(env.hs, int(habitat_gpu_device_id))
        if frame_pipeline == v5.FRAME_PIPELINE_TRAIN:
            env = v5.TrainFramePipelineEnv(env, image_size)
        if parity_shard_dir is not None:
            ev_path = out_dir / f"{prefix}parity_eval.jsonl"
            v5.run_parity_evalside(env, client, parity_eps, Path(parity_shard_dir), parity_index or {},
                                   compute_causal_proprio, ev_path)
            parity_result = v5.compare_parity(out_dir / f"{prefix}parity_train.jsonl", ev_path)
            parity_result["episode_ids"] = [str(ep.episode_id) for ep in parity_eps]
            parity_result["frame_pipeline"] = frame_pipeline
            _atomic_write_text(out_dir / f"{prefix}parity_check.json", json.dumps(parity_result, indent=1) + "\n")
            print("[parity] " + json.dumps(parity_result), flush=True)
            if not parity_result["pass"]:
                raise RuntimeError(f"PARITY_CHECK_FAILED (fail-closed): {parity_result.get('failed') or parity_result.get('reason')}")
        follower = None

        with episodes_jsonl.open("w", encoding="utf-8") as jf:
            for idx, ep in enumerate(ordered_eps, start=1):
                t_ep = time.time()
                rgb = env.reset(ep)
                if _rgb_is_blank(rgb):  # broken EGL init or broken in-process scene reload
                    blank_frames_seen += 1
                    raise _blank_frame_error(ep, 0, 1, habitat_gpu_mode)
                blank_streak = 0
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
                ep_rem_pred_m: List[float] = []
                ep_trace: List[list] = []
                v5_trace: List[list] = []  # nav_v5: [step, p_stop, pred_rem, goal distance, path walked] every mode
                v5_actions: List[int] = []
                v5_blocked: List[int] = []
                rec = v5.OnPolicyRecorder(ep, v5.V4_STOP_RADIUS_M) if collect else None
                if collect:
                    follower = v5.make_follower(env)

                for step_i in range(max_steps):
                    t_step_total = time.perf_counter()
                    cur_pos = env.position.copy()
                    cur_heading = float(env.heading)
                    proprio = compute_causal_proprio(start_pos, start_heading, cur_pos, cur_heading, prev_act)
                    if rec is not None:
                        # Label of THIS state (the frame the policy is about to see): geodesic distance and the
                        # follower's action, both computed before the policy acts and never shown to the policy.
                        rec.add_state(env.last_jpeg, cur_pos, cur_heading, proprio, distances[step_i],
                                      v5.follower_action_id(follower, ep.goal))

                    resp = client.step(rgb_hwc=rgb, proprio=proprio, temperature=temperature)
                    act_probs = resp.get("action_probs")
                    if act_probs is not None and len(act_probs) > 0:
                        ep_stop_probs.append(float(act_probs[0]))
                    aux_p = resp.get("aux_polar")
                    if aux_p is not None and len(aux_p) > 0:
                        ep_polar_r_m.append(float(math.expm1(max(float(aux_p[0]), 0.0))))
                    rem_pred = resp.get("pred_rem_dist_m")
                    if rem_pred is not None:
                        ep_rem_pred_m.append(float(rem_pred))
                    act_id = int(resp["action_id"])
                    sp_v5 = resp.get("stop_prob")
                    v5_trace.append([
                        int(step_i), None if sp_v5 is None else float(sp_v5), None if rem_pred is None else float(rem_pred),
                        float(distances[step_i]),
                        float(np.linalg.norm(np.diff(np.asarray(env.positions, dtype=np.float64), axis=0), axis=1).sum())
                        if len(env.positions) > 1 else 0.0,
                    ])
                    if collect and act_id == 0:  # STOP suppressed during collection (the worker suppresses it too)
                        act_id = 1 + int(np.argmax(resp["action_logits"][1:]))
                    if trace_stop_curve:
                        # Metric-only per-step record (never seen by the policy); STOP is suppressed (tau = inf)
                        sp_raw = resp.get("stop_prob")
                        sp_val = float(sp_raw) if sp_raw is not None else (float(act_probs[0]) if act_probs else 0.0)
                        path_len = float(np.linalg.norm(np.diff(np.asarray(env.positions, dtype=np.float64), axis=0), axis=1).sum()) if len(env.positions) > 1 else 0.0
                        ep_trace.append(
                            [int(step_i), sp_val, None if rem_pred is None else float(rem_pred), float(distances[step_i]), path_len]
                        )
                        if act_id == 0:
                            logits = resp["action_logits"]
                            act_id = 1 + int(np.argmax(logits[1:]))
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
                    if _rgb_is_blank(rgb):
                        blank_frames_seen += 1
                        blank_streak += 1
                        if blank_streak >= BLANK_STREAK_LIMIT:
                            raise _blank_frame_error(ep, step_i + 1, blank_streak, habitat_gpu_mode)
                    else:
                        blank_streak = 0
                    pos_after = env.position.copy()
                    step_disp = float(np.linalg.norm(pos_after - pos_before))
                    blocked_now = bool(act_id == 1 and step_disp < v5.BLOCKED_FORWARD_DISP_M)
                    if act_id == 1:
                        forward_steps += 1
                        if step_disp < 0.125:
                            collisions += 1
                    v5_actions.append(int(act_id))
                    v5_blocked.append(int(blocked_now))
                    if rec is not None:
                        rec.add_action(act_id, resp.get("stop_prob"), rem_pred, blocked_now)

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
                    "min_pred_rem_dist_m": round(float(min(ep_rem_pred_m)), 4) if ep_rem_pred_m else None,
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
                if trace_stop_curve:
                    row["stop_trace_fields"] = list(STOP_TRACE_FIELDS)
                    row["stop_trace_shortest_m"] = float(shortest)
                    row["stop_trace"] = ep_trace
                elif split_key in ("train_cal_dev", v5.COLLECT_SPLIT_KEY):
                    row["v5_trace"] = v5_trace  # per-step signals are kept on training-scene splits only
                row["v5_walk_rule"] = v5.walk_rule_episode(v5_trace, bool(env.stopped))
                row["v5_actions"] = v5_actions
                row["v5_blocked_forward"] = v5_blocked
                row["frame_pipeline"] = frame_pipeline
                if rec is not None:
                    shard_rec = rec.save(Path(collect_onpolicy_dir))
                    onpolicy_records.append(shard_rec)
                    row["onpolicy"] = shard_rec
                if sharded:
                    row["worker_idx"] = int(worker_idx)
                episode_rows.append(row)
                jf.write(json.dumps(row) + "\n")
                jf.flush()
                print(
                    f"[eval{'' if not sharded else f' w{worker_idx}'} {idx}/{len(ordered_eps)}] "
                    f"ep={ep.episode_id} scene={ep.scene} "
                    f"steps={row['steps']} stopped={row['stopped']} SR={row['SR']:.0f} "
                    f"SPL={row['SPL']:.3f} NE={row['NE']:.2f}m coll={row['collision_rate']:.2f} "
                    f"p50={row['p50_policy_ms']}ms",
                    flush=True,
                )
        if collect:
            v5.write_onpolicy_index(Path(collect_onpolicy_dir), onpolicy_records, {
                "split_key": split_key, "split_manifest_sha256": hashlib.sha256(split_manifest_path.read_bytes()).hexdigest(),
                "bundle_dir": str(spatial_v2_bundle or bundle_dir), "max_steps": int(max_steps), "image_size": int(image_size),
                "stop_radius_m": v5.V4_STOP_RADIUS_M, "follower_goal_radius_m": v5.FOLLOWER_GOAL_RADIUS_M,
                "action_choice": "policy's own greedy action (move argmax; STOP suppressed); follower action = label only",
                "episode_end": f"after max_steps={int(max_steps)} policy actions (STOP suppressed, no early end)",
                "episode_ids": [str(ep.episode_id) for ep in ordered_eps],
                "scenes_used": sorted({str(ep.scene) for ep in ordered_eps}),
                "parity_check": parity_result,
                "worker_ready": client.ready_info if client is not None else None,
            })
    finally:
        interrupted = isinstance(sys.exc_info()[1], (SystemExit, KeyboardInterrupt))
        if env is not None:
            try:
                env.close()
            except Exception as exc:  # never mask the original error / SystemExit
                print(f"[eval] WARNING env.close() failed: {exc!r}", file=sys.stderr, flush=True)
        if client is not None:
            client.close(timeout_s=3.0 if interrupted else 15.0)

    elapsed_s = round(time.time() - t_eval_start, 2)
    common = {
        "split_key": split_key,
        "split_role": manifest["splits"][split_key].get("role"),
        "split_manifest_sha256": manifest_sha,
        "bundle_dir": str(spatial_v2_bundle or bundle_dir),
        "max_episodes": int(max_episodes),
        "max_steps": max_steps,
        "image_size": image_size,
        "hfov_deg": hfov_deg,
        "temperature": float(temperature),
        "min_stop_steps": int(min_stop_steps),
        "stop_threshold_override": None if stop_threshold is None else float(stop_threshold),
        "stop_rem_dist_m_override": None if stop_rem_dist_m is None else float(stop_rem_dist_m),
        "stop_decision_mode_override": stop_decision_mode,
        "trace_stop_curve": bool(trace_stop_curve),
        "frame_pipeline": frame_pipeline,
        "render_px": int(render_px),
        "collect_onpolicy": bool(collect),
        "parity_check": parity_result,
        "raw_split": resolve_raw_split(manifest, split_key),
        "navrun_root": str(Path(navrun_paths.ROOT)),
        "navrun_inputs": str(Path(navrun_paths.INPUTS)),
        **renderer_provenance(habitat_gpu_mode, blank_frames_seen),
    }

    if sharded:
        meta = {
            "status": "WORKER_COMPLETE",
            "worker_idx": int(worker_idx),
            "num_workers": int(num_workers),
            **common,
            "assigned_episode_ids": [str(ep.episode_id) for ep in episodes],
            "num_episodes": len(episode_rows),
            "worker_ready": client.ready_info if client is not None else None,
            "hostname": socket.gethostname(),
            "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
            "habitat_gpu_device_id": None if habitat_gpu_device_id is None else int(habitat_gpu_device_id),
            "worker_cuda_visible_devices": (
                worker_cuda_visible_devices
                if worker_cuda_visible_devices is not None
                else os.environ.get("CUDA_VISIBLE_DEVICES")
            ),
            "magnum_device": os.environ.get("MAGNUM_DEVICE"),
            "shm_path": str(shm_path),
            "action_counts": action_counts,
            "elapsed_s": elapsed_s,
            "step_latency_ms": {
                "policy": [round(float(x), 3) for x in all_policy_ms],
                "e2e": [round(float(x), 3) for x in all_total_step_ms],
            },
        }
        _atomic_write_text(out_dir / f"{prefix}meta.json", json.dumps(meta) + "\n")
        print(
            f"[WORKER_COMPLETE] w{worker_idx}/{num_workers} episodes={len(episode_rows)} elapsed_s={elapsed_s}",
            flush=True,
        )
        return meta

    summary = {
        "status": "EVAL_COMPLETE",
        **common,
        "worker_ready": client.ready_info if client is not None else None,
        **build_summary(episode_rows, all_policy_ms, all_total_step_ms, action_counts),
        "elapsed_s": elapsed_s,
        "episodes_jsonl": str(episodes_jsonl),
    }
    if trace_stop_curve:
        summary["stop_calibration_curve"] = compute_stop_calibration_curve(episode_rows)
        summary["trace_population"] = trace_population_info([str(r["episode_id"]) for r in episode_rows])
    summary["no_model_rule"] = v5.no_model_walk_rule(episode_rows)
    (out_dir / "eval_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (out_dir / "EVAL_COMPLETE").write_text("ok\n", encoding="utf-8")
    print("[EVAL_COMPLETE] " + json.dumps(summary, indent=2), flush=True)
    return summary


MERGE_EQUAL_META_KEYS = (
    "max_steps",
    "image_size",
    "hfov_deg",
    "temperature",
    "min_stop_steps",
    "stop_threshold_override",
    "stop_rem_dist_m_override",
    "stop_decision_mode_override",
    "trace_stop_curve",
    "frame_pipeline",
    # renderer provenance: pooling shards rendered on different EGL backends / numba stub states is invalid
    "habitat_gpu_mode",
    "libgl_always_software",
    "egl_vendor_files",
    "habitat_numba",
)
MERGE_PROVENANCE_KEYS = ("habitat_gpu_mode", "libgl_always_software", "egl_vendor_files", "habitat_numba")
# Effective loaded STOP rule per shard (bundle config + overrides): differing rules can never be pooled.
MERGE_EQUAL_READY_KEYS = (
    "fast_deltanet_backend",
    "action_exit_layer",
    "stop_threshold",
    "stop_rem_dist_m",
    "stop_decision_mode",
    "suppress_stop",
    "uses_threshold_rule",
)


# Every shard must report its effective STOP rule: these `worker_ready` fields may never be absent or null.
REQUIRED_READY_STOP_KEYS = ("stop_decision_mode", "suppress_stop", "uses_threshold_rule")


def worker_ready_stop_rule_problems(worker_meta: Sequence[dict]) -> List[str]:
    """Fail-closed: every shard's `worker_ready` is a non-empty dict naming its effective STOP rule.

    `stop_decision_mode`, `suppress_stop` and `uses_threshold_rule` must be non-null; a threshold rule that reads
    p_stop (`prob` / `prob_or_rem_dist`, STOP not suppressed) also needs `stop_threshold`, and one that reads the
    remaining-distance head (`rem_dist` / `prob_or_rem_dist`) needs `stop_rem_dist_m`. Otherwise equal `None`s on every
    shard would let pooled metrics publish without establishing which rule ran.

    With STOP not suppressed, the reported rule must also be effective: `rem_dist` / `prob_or_rem_dist` need
    `uses_threshold_rule=True` and a finite positive `stop_rem_dist_m`; `prob_or_rem_dist`, and `prob` with the
    threshold rule, need a finite `stop_threshold` in [0, 1].
    """
    problems: List[str] = []
    for i, m in enumerate(worker_meta):
        tag = f"w{m.get('worker_idx', i)}"
        r = m.get("worker_ready")
        if not isinstance(r, dict) or not r:
            problems.append(f"{tag}: worker_ready missing or empty (effective STOP rule unknown)")
            continue
        missing = [k for k in REQUIRED_READY_STOP_KEYS if r.get(k) is None]
        # `suppress_stop` / `uses_threshold_rule` must be real bools: numeric 0/1 or strings would skip both branches.
        not_bool = [k for k in ("suppress_stop", "uses_threshold_rule") if k not in missing and not isinstance(r.get(k), bool)]
        if not_bool:
            problems.append(f"{tag}: worker_ready {', '.join(f'{k}={r.get(k)!r}' for k in not_bool)} must be a bool "
                            "(effective STOP rule unknown)")
            continue
        mode = r.get("stop_decision_mode")
        if mode is not None and mode not in STOP_DECISION_MODES:
            problems.append(f"{tag}: worker_ready.stop_decision_mode={mode!r} not in {STOP_DECISION_MODES}")
        if r.get("uses_threshold_rule") is True:
            if mode in ("prob", "prob_or_rem_dist") and r.get("suppress_stop") is False and r.get("stop_threshold") is None:
                missing.append("stop_threshold")
            if mode in ("rem_dist", "prob_or_rem_dist") and r.get("stop_rem_dist_m") is None:
                missing.append("stop_rem_dist_m")
        if missing:
            problems.append(f"{tag}: worker_ready lacks non-null {missing} (effective STOP rule unknown)")
            continue
        if r.get("suppress_stop") is False:
            # A remaining-distance mode IS a threshold rule: the shard must say so and carry a finite positive radius.
            if mode in ("rem_dist", "prob_or_rem_dist"):
                if r.get("uses_threshold_rule") is not True:
                    problems.append(f"{tag}: worker_ready stop_decision_mode={mode!r} with uses_threshold_rule="
                                    f"{r.get('uses_threshold_rule')!r} (a remaining-distance STOP rule is a threshold rule)")
                if not _finite_number_in(r.get("stop_rem_dist_m"), lo=0.0, lo_open=True):
                    problems.append(f"{tag}: worker_ready stop_decision_mode={mode!r} needs a finite positive "
                                    f"stop_rem_dist_m, got {r.get('stop_rem_dist_m')!r}")
            if mode == "prob_or_rem_dist" or (mode == "prob" and r.get("uses_threshold_rule") is True):
                if not _finite_number_in(r.get("stop_threshold"), lo=0.0, hi=1.0):
                    problems.append(f"{tag}: worker_ready stop_decision_mode={mode!r} needs a finite stop_threshold in "
                                    f"[0, 1], got {r.get('stop_threshold')!r}")
    return problems


def _finite_number_in(x: object, lo: Optional[float] = None, hi: Optional[float] = None, lo_open: bool = False) -> bool:
    """`x` is a real (non-bool) finite number within [lo, hi] (`(lo, hi]` when `lo_open`)."""
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(float(x)):
        return False
    v = float(x)
    if lo is not None and (v <= lo if lo_open else v < lo):
        return False
    return hi is None or v <= hi


def cross_worker_config_mismatches(worker_meta: Sequence[dict]) -> List[str]:
    """Problems for every eval / policy-inference setting that differs across shards (pooling them is invalid), plus
    any shard that does not report its effective STOP rule (`worker_ready_stop_rule_problems`)."""
    problems: List[str] = worker_ready_stop_rule_problems(worker_meta)
    if len(worker_meta) < 2:
        return problems

    def _ready(m: dict) -> dict:
        r = m.get("worker_ready")
        return r if isinstance(r, dict) else {}

    for scope, keys, get in (
        ("", MERGE_EQUAL_META_KEYS, lambda m, k: m.get(k)),
        ("worker_ready.", MERGE_EQUAL_READY_KEYS, lambda m, k: _ready(m).get(k)),
    ):
        for key in keys:
            vals = [get(m, key) for m in worker_meta]
            if any(v != vals[0] for v in vals[1:]):
                by_w = {f"w{m.get('worker_idx', i)}": v for i, (m, v) in enumerate(zip(worker_meta, vals))}
                problems.append(f"workers disagree on {scope}{key}: {by_w}")
    return problems


def merge_worker_outputs(
    out_dir: Path,
    num_workers: int,
    split_key: str,
    split_manifest_path: Path = DEFAULT_SPLIT_MANIFEST,
    max_episodes: int = 0,
    trace_stop_curve: bool = False,
) -> dict:
    """Fail-closed merge of `w{i}_episodes.jsonl` + `w{i}_meta.json` into pooled `summary.json`."""
    if num_workers < 1:
        raise ValueError("--num-workers must be >= 1")
    manifest_bytes = split_manifest_path.read_bytes()
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    if split_key not in manifest["splits"]:
        raise KeyError(f"Unknown split_key={split_key!r}")
    expected_ids = selected_manifest_episode_ids(manifest, split_key, max_episodes)
    if not expected_ids:
        raise RuntimeError(f"No manifest episodes for split_key={split_key}")
    if trace_stop_curve:
        assert_trace_allowed(manifest, split_key)
    want_ordered = manifest["splits"][split_key].get("ordered_id_sha256")
    if max_episodes <= 0 and not os.environ.get("NAV_EPISODE_SLICE", "").strip() and want_ordered \
            and ordered_id_sha256(expected_ids) != want_ordered:
        raise RuntimeError(f"Manifest {split_key} ordered_id_sha256 mismatch")

    problems: List[str] = []
    all_rows: List[dict] = []
    policy_ms: List[float] = []
    e2e_ms: List[float] = []
    action_counts: Dict[str, int] = {name: 0 for name in ACTION_NAMES}
    worker_meta: List[dict] = []
    for w in range(num_workers):
        meta_p = out_dir / f"w{w}_meta.json"
        rows_p = out_dir / f"w{w}_episodes.jsonl"
        if not meta_p.is_file() or not rows_p.is_file():
            problems.append(f"w{w}: missing {meta_p.name if not meta_p.is_file() else rows_p.name}")
            continue
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        rows = [json.loads(ln) for ln in rows_p.read_text(encoding="utf-8").splitlines() if ln.strip()]
        checks = {
            "status": (meta.get("status"), "WORKER_COMPLETE"),
            "worker_idx": (meta.get("worker_idx"), w),
            "num_workers": (meta.get("num_workers"), num_workers),
            "split_key": (meta.get("split_key"), split_key),
            "split_manifest_sha256": (meta.get("split_manifest_sha256"), manifest_sha),
            "max_episodes": (meta.get("max_episodes"), int(max_episodes)),
            "assigned_episode_ids": (meta.get("assigned_episode_ids"), shard_episodes(expected_ids, w, num_workers)),
            "num_episodes": (meta.get("num_episodes"), len(rows)),
        }
        for key, (got, want) in checks.items():
            if got != want:
                shown = (f"{len(got)} ids" if isinstance(got, list) else got, f"{len(want)} ids" if isinstance(want, list) else want)
                problems.append(f"w{w}: {key} got={shown[0]!r} want={shown[1]!r}")
        row_ids = [str(r.get("episode_id")) for r in rows]
        if sorted(row_ids) != sorted(str(x) for x in (meta.get("assigned_episode_ids") or [])):
            problems.append(f"w{w}: episodes.jsonl ids differ from assigned_episode_ids")
        all_rows.extend(rows)
        lat = meta.get("step_latency_ms") or {}
        policy_ms.extend(float(x) for x in lat.get("policy", []))
        e2e_ms.extend(float(x) for x in lat.get("e2e", []))
        for k, v in (meta.get("action_counts") or {}).items():
            action_counts[k] = action_counts.get(k, 0) + int(v)
        worker_meta.append({k: v for k, v in meta.items() if k not in ("step_latency_ms", "assigned_episode_ids")})

    counts = Counter(str(r.get("episode_id")) for r in all_rows)
    dups = sorted(eid for eid, c in counts.items() if c > 1)
    if dups:
        problems.append(f"{len(dups)} duplicate episode_id(s): {dups[:10]}")
    got_set, want_set = set(counts.keys()), set(expected_ids)
    if got_set != want_set:
        problems.append(
            f"coverage mismatch: missing={sorted(want_set - got_set)[:10]} "
            f"({len(want_set - got_set)}) extra={sorted(got_set - want_set)[:10]} ({len(got_set - want_set)})"
        )
    bundle_dirs = sorted({str(m.get("bundle_dir")) for m in worker_meta})
    if len(bundle_dirs) > 1:
        problems.append(f"workers evaluated different bundles: {bundle_dirs}")
    problems.extend(cross_worker_config_mismatches(worker_meta))
    traced_meta = bool(worker_meta and worker_meta[0].get("trace_stop_curve"))
    if trace_stop_curve and worker_meta and not traced_meta:
        problems.append("--trace-stop-curve merge requested but worker shards were not traced")
    if problems:
        raise RuntimeError("MERGE_FAILED (fail-closed): " + "; ".join(problems))

    lp_threads = sorted({str(m.get("lp_num_threads")) for m in worker_meta})
    provenance = {
        **{k: worker_meta[0].get(k) for k in MERGE_PROVENANCE_KEYS},
        "lp_num_threads": (
            worker_meta[0].get("lp_num_threads")
            if len(lp_threads) == 1
            else [m.get("lp_num_threads") for m in worker_meta]
        ),
        "blank_frames_seen": int(sum(int(m.get("blank_frames_seen") or 0) for m in worker_meta)),
    }

    if traced_meta:
        assert_trace_allowed(manifest, split_key)
        bad_raw = sorted({str(m.get("raw_split")) for m in worker_meta if m.get("raw_split") != TRACE_RAW_SPLIT})
        if bad_raw:
            raise ValueError(f"--trace-stop-curve is only allowed on raw_split={TRACE_RAW_SPLIT!r}; shards report {bad_raw}")
        assert_trace_scenes_allowed([r.get("scene") for r in all_rows], "merged episode rows")
        assert_trace_episode_ids_allowed([str(r.get("episode_id")) for r in all_rows], "merged episode rows")
    order = {eid: i for i, eid in enumerate(expected_ids)}
    merged = sorted(all_rows, key=lambda r: order[str(r["episode_id"])])
    if sum(1 for r in merged if r.get("steps", 0) > 0) and len(policy_ms) != sum(int(r["steps"]) for r in merged):
        raise RuntimeError(
            f"MERGE_FAILED (fail-closed): {len(policy_ms)} timed policy steps != {sum(int(r['steps']) for r in merged)} episode steps"
        )

    summary = {
        "status": "EVAL_COMPLETE",
        "split_key": split_key,
        "split_role": manifest["splits"][split_key].get("role"),
        "split_manifest_sha256": manifest_sha,
        "ordered_id_sha256": ordered_id_sha256(expected_ids),
        "bundle_dir": bundle_dirs[0] if bundle_dirs else None,
        "num_workers": int(num_workers),
        "max_episodes": int(max_episodes),
        "max_steps": worker_meta[0].get("max_steps"),
        "image_size": worker_meta[0].get("image_size"),
        "hfov_deg": worker_meta[0].get("hfov_deg"),
        "temperature": worker_meta[0].get("temperature"),
        "min_stop_steps": worker_meta[0].get("min_stop_steps"),
        "stop_threshold_override": worker_meta[0].get("stop_threshold_override"),
        "stop_rem_dist_m_override": worker_meta[0].get("stop_rem_dist_m_override"),
        "stop_decision_mode_override": worker_meta[0].get("stop_decision_mode_override"),
        "trace_stop_curve": traced_meta,
        "raw_split": resolve_raw_split(manifest, split_key),
        **provenance,
        "worker_ready": [m.get("worker_ready") for m in worker_meta],
        **build_summary(merged, policy_ms, e2e_ms, action_counts),
        "elapsed_s_max_worker": max(float(m.get("elapsed_s", 0.0)) for m in worker_meta),
        "episodes_jsonl": str(out_dir / "episodes.jsonl"),
    }
    if traced_meta:
        summary["stop_calibration_curve"] = compute_stop_calibration_curve(merged)
        summary["trace_population"] = trace_population_info([str(r["episode_id"]) for r in merged])
    # nav_v5: every success number is reported beside the no-model "walk the median training path length" rule.
    summary["no_model_rule"] = v5.no_model_walk_rule(merged)
    summary["frame_pipeline"] = worker_meta[0].get("frame_pipeline")
    summary["parity_checks"] = [m.get("parity_check") for m in worker_meta]
    eval_meta = {
        "merged_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "num_workers": int(num_workers),
        "split_key": split_key,
        "split_manifest": str(split_manifest_path),
        "split_manifest_sha256": manifest_sha,
        "num_episodes_expected": len(expected_ids),
        "num_episodes_merged": len(merged),
        "duplicates": 0,
        "stop_threshold_override": worker_meta[0].get("stop_threshold_override"),
        "stop_rem_dist_m_override": worker_meta[0].get("stop_rem_dist_m_override"),
        "stop_decision_mode_override": worker_meta[0].get("stop_decision_mode_override"),
        "trace_stop_curve": traced_meta,
        **provenance,
        "workers": worker_meta,
    }
    with (out_dir / "episodes.jsonl").open("w", encoding="utf-8") as jf:
        for r in merged:
            jf.write(json.dumps(r) + "\n")
    _atomic_write_text(out_dir / "eval_meta.json", json.dumps(eval_meta, indent=2) + "\n")
    _atomic_write_text(out_dir / "summary.json", json.dumps(summary, indent=2) + "\n")
    _atomic_write_text(out_dir / "eval_summary.json", json.dumps(summary, indent=2) + "\n")
    (out_dir / "EVAL_COMPLETE").write_text("ok\n", encoding="utf-8")
    print("[EVAL_COMPLETE merged] " + json.dumps(summary, indent=2), flush=True)
    return summary


def main(argv: Optional[Sequence[str]] = None) -> None:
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
    ap.add_argument("--worker-python", type=str, default="", help="Policy worker interpreter (default $NAV_WORKER_PYTHON or trinity env)")
    ap.add_argument("--worker-pythonpath", type=str, default="", help="Policy worker PYTHONPATH (default $NAV_WORKER_PYTHONPATH or trinity paths)")
    ap.add_argument("--navrun-root", type=str, default="", help="navrun project dir (default $NAVRUN_ROOT or trinity-2-28 path)")
    ap.add_argument("--shm-dir", type=Path, default=None, help="RGB memmap dir (default /dev/shm, else $TMPDIR)")
    ap.add_argument("--ready-marker-file", type=Path, default=None, help="Written once the policy worker is ready")
    ap.add_argument("--worker-idx", type=int, default=None, help="Shard index; enables w{idx}_* outputs")
    ap.add_argument("--num-workers", type=int, default=1)
    ap.add_argument("--merge-only", action="store_true", help="Merge w{i}_* shards into pooled summary.json")
    ap.add_argument(
        "--habitat-gpu-device-id",
        "--gpu-id",
        dest="habitat_gpu_device_id",
        type=int,
        default=None,
        help="Habitat sim_cfg.gpu_device_id: 0..N = CUDA device id matched against EGL_CUDA_DEVICE_NV, "
        "-1 = Magnum default EGL device (MAGNUM_DEVICE / Mesa); unset = navrun default",
    )
    ap.add_argument(
        "--worker-cuda-visible-devices",
        type=str,
        default=None,
        help="CUDA_VISIBLE_DEVICES for the nav_policy_worker.py subprocess only (default $NAV_WORKER_CUDA_VISIBLE_DEVICES, "
        "else inherit); the Habitat process keeps its own CUDA_VISIBLE_DEVICES",
    )
    ap.add_argument(
        "--habitat-gpu-mode",
        type=str,
        default=os.environ.get("HABITAT_GPU_MODE") or None,
        choices=["auto", "index", "cvd", "scan", "default", "mesa"],
        help="Launcher-resolved Habitat EGL mode (recorded as renderer provenance; default $HABITAT_GPU_MODE)",
    )
    ap.add_argument("--device", type=str, default="cuda")
    ap.add_argument(
        "--allow-untrained-nav-head",
        action="store_true",
        help="Unit tests only: allow evaluating an untrained Spatial-V2 nav head or QA-only bundle",
    )
    ap.add_argument("--stop-threshold", type=float, default=None, help="Override the bundle's p(STOP) threshold")
    ap.add_argument("--stop-rem-dist-m", type=float, default=None, help="Override the bundle's remaining-distance STOP threshold (m)")
    ap.add_argument(
        "--stop-decision-mode",
        type=str,
        default=None,
        choices=list(STOP_DECISION_MODES),
        help="Override the bundle's STOP rule (prob | rem_dist | prob_or_rem_dist)",
    )
    ap.add_argument(
        "--trace-stop-curve",
        action="store_true",
        help=f"Calibration only (split role {CALIBRATION_SPLIT_ROLE}): suppress STOP, trace per-step p_stop / "
        "pred_rem_dist_m / goal distance / path length, and compute the exact offline SR(tau)/SPL(tau) curve",
    )
    ap.add_argument("--frame-pipeline", type=str, default=v5.FRAME_PIPELINE_TRAIN, choices=list(v5.FRAME_PIPELINES),
                    help="nav_v5 default: 512 px render + training resize/JPEG; 'native' = pre-v5 frames (reproduction only)")
    ap.add_argument("--collect-onpolicy-dir", type=Path, default=None,
                    help=f"nav_v5 on-policy collection into this shard dir (split {v5.COLLECT_SPLIT_KEY} only)")
    ap.add_argument("--parity-shard-dir", type=Path, default=None,
                    help="training shard dir: run the frame-path parity check first (fails closed)")
    ap.add_argument("--parity-episodes", type=int, default=2)
    args = ap.parse_args(argv)
    if args.habitat_gpu_device_id is not None and args.habitat_gpu_device_id < -1:
        ap.error(f"--habitat-gpu-device-id must be >= -1, got {args.habitat_gpu_device_id}")
    if (
        args.stop_rem_dist_m is not None
        and not (math.isfinite(args.stop_rem_dist_m) and args.stop_rem_dist_m > 0.0)
        and args.stop_decision_mode in ("rem_dist", "prob_or_rem_dist")
        and not args.trace_stop_curve
    ):
        ap.error(f"--stop-decision-mode {args.stop_decision_mode} needs a finite --stop-rem-dist-m > 0, got {args.stop_rem_dist_m}")
    if args.worker_cuda_visible_devices is None:
        args.worker_cuda_visible_devices = os.environ.get("NAV_WORKER_CUDA_VISIBLE_DEVICES")
    install_sigterm_handler()

    if args.merge_only:
        merge_worker_outputs(
            out_dir=args.out_dir,
            num_workers=args.num_workers,
            split_key=args.split_key,
            split_manifest_path=args.split_manifest,
            max_episodes=args.max_episodes,
            trace_stop_curve=args.trace_stop_curve,
        )
        return

    activate_navrun_root(resolve_navrun_root(args.navrun_root))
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
        worker_python=args.worker_python or DEFAULT_WORKER_PYTHON,
        worker_pythonpath=args.worker_pythonpath or DEFAULT_WORKER_PYTHONPATH,
        tiny=args.tiny,
        device=args.device,
        spatial_v2_bundle=args.spatial_v2_bundle,
        fast_deltanet_backend=args.fast_deltanet_backend,
        action_exit_layer=args.action_exit_layer,
        allow_untrained_nav_head=args.allow_untrained_nav_head,
        shm_dir=args.shm_dir,
        ready_marker_file=args.ready_marker_file,
        worker_idx=args.worker_idx,
        num_workers=args.num_workers,
        habitat_gpu_device_id=args.habitat_gpu_device_id,
        worker_cuda_visible_devices=args.worker_cuda_visible_devices,
        habitat_gpu_mode=args.habitat_gpu_mode,
        stop_threshold=args.stop_threshold,
        stop_rem_dist_m=args.stop_rem_dist_m,
        stop_decision_mode=args.stop_decision_mode,
        trace_stop_curve=args.trace_stop_curve,
        frame_pipeline=args.frame_pipeline,
        collect_onpolicy_dir=args.collect_onpolicy_dir,
        parity_shard_dir=args.parity_shard_dir,
        parity_episodes=args.parity_episodes,
    )


if __name__ == "__main__":
    main()
