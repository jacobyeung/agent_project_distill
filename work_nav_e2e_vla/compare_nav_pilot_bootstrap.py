"""Paired scene-clustered bootstrap comparison for matched N0 vs N1 closed-loop R2R-CE rollouts.

Reads `episodes.jsonl` and `eval_summary.json` for arm A (baseline, e.g. N0) and arm B
(candidate, e.g. N1), verifies exact episode_id + scene pairing, and computes:
  - Per-arm point estimates + scene-clustered 95% bootstrap CIs
  - Paired `B - A` deltas + scene-clustered 95% paired bootstrap CIs + two-sided bootstrap p-value
  - Action distribution, stop-step diagnostics, collision breakdown, and latency p50/p95
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Dict, List, Sequence

import numpy as np


def load_episodes_jsonl(path: Path) -> List[dict]:
    rows: List[dict] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def extract_metric(row: dict, key: str) -> float:
    if key == "stop_rate":
        return 1.0 if row.get("stopped") else 0.0
    if key == "steps":
        return float(row["steps"])
    if key == "policy_p50_ms":
        return float(row["p50_policy_ms"])
    if key == "policy_p95_ms":
        return float(row["p95_policy_ms"])
    return float(row[key])


def paired_scene_bootstrap(
    rows_a: Sequence[dict],
    rows_b: Sequence[dict],
    metric_keys: Sequence[str] = (
        "SR",
        "SPL",
        "OSR",
        "NE",
        "TL",
        "nDTW",
        "SDTW",
        "stop_rate",
        "collision_rate",
        "steps",
    ),
    n_boot: int = 5000,
    seed: int = 17,
) -> Dict[str, dict]:
    map_a = {str(r["episode_id"]): r for r in rows_a}
    map_b = {str(r["episode_id"]): r for r in rows_b}
    common_ids = sorted(set(map_a.keys()) & set(map_b.keys()), key=lambda x: int(x) if x.isdigit() else x)
    if len(common_ids) != len(rows_a) or len(common_ids) != len(rows_b):
        raise RuntimeError(
            f"Episode mismatch: len(A)={len(rows_a)}, len(B)={len(rows_b)}, common={len(common_ids)}"
        )

    pairs_by_scene: Dict[str, List[tuple[dict, dict]]] = {}
    for eid in common_ids:
        ra, rb = map_a[eid], map_b[eid]
        if str(ra["scene"]) != str(rb["scene"]):
            raise RuntimeError(f"Scene mismatch for episode {eid}: {ra['scene']} vs {rb['scene']}")
        pairs_by_scene.setdefault(str(ra["scene"]), []).append((ra, rb))

    scenes = sorted(pairs_by_scene.keys())
    n_scenes = len(scenes)
    rng = np.random.default_rng(seed)

    # Pre-draw scene resamples so all metrics use identical bootstrap draws
    scene_draws = rng.integers(0, n_scenes, size=(n_boot, n_scenes))

    out: Dict[str, dict] = {}
    for key in metric_keys:
        va_all = [extract_metric(map_a[eid], key) for eid in common_ids]
        vb_all = [extract_metric(map_b[eid], key) for eid in common_ids]
        mean_a = float(np.mean(va_all))
        mean_b = float(np.mean(vb_all))
        delta = mean_b - mean_a

        if n_scenes < 2:
            out[key] = {
                "mean_a": round(mean_a, 5),
                "mean_b": round(mean_b, 5),
                "delta_b_minus_a": round(delta, 5),
                "a_ci95": [round(mean_a, 5), round(mean_a, 5)],
                "b_ci95": [round(mean_b, 5), round(mean_b, 5)],
                "delta_ci95": [round(delta, 5), round(delta, 5)],
                "p_b_gt_a": None,
                "n_episodes": len(common_ids),
                "n_scenes": n_scenes,
            }
            continue

        # Pre-compute per-scene arrays for fast vectorized bootstrap
        scene_a = [np.array([extract_metric(ra, key) for ra, _ in pairs_by_scene[sc]], dtype=np.float64) for sc in scenes]
        scene_b = [np.array([extract_metric(rb, key) for _, rb in pairs_by_scene[sc]], dtype=np.float64) for sc in scenes]
        scene_n = np.array([len(arr) for arr in scene_a], dtype=np.float64)
        scene_sum_a = np.array([float(arr.sum()) for arr in scene_a], dtype=np.float64)
        scene_sum_b = np.array([float(arr.sum()) for arr in scene_b], dtype=np.float64)

        boot_n = scene_n[scene_draws].sum(axis=1)
        boot_a = scene_sum_a[scene_draws].sum(axis=1) / boot_n
        boot_b = scene_sum_b[scene_draws].sum(axis=1) / boot_n
        boot_d = boot_b - boot_a

        a_lo, a_hi = np.percentile(boot_a, [2.5, 97.5])
        b_lo, b_hi = np.percentile(boot_b, [2.5, 97.5])
        d_lo, d_hi = np.percentile(boot_d, [2.5, 97.5])
        p_gt = float(np.mean(boot_d > 0.0))
        p_lt = float(np.mean(boot_d < 0.0))
        out[key] = {
            "mean_a": round(mean_a, 5),
            "mean_b": round(mean_b, 5),
            "delta_b_minus_a": round(delta, 5),
            "a_ci95": [round(float(a_lo), 5), round(float(a_hi), 5)],
            "b_ci95": [round(float(b_lo), 5), round(float(b_hi), 5)],
            "delta_ci95": [round(float(d_lo), 5), round(float(d_hi), 5)],
            "p_b_gt_a": round(p_gt, 4),
            "p_b_lt_a": round(p_lt, 4),
            "n_episodes": len(common_ids),
            "n_scenes": n_scenes,
        }
    return out


def diagnose_episodes(rows: Sequence[dict]) -> dict:
    n = max(len(rows), 1)
    stopped = [r for r in rows if r.get("stopped")]
    trunc = [r for r in rows if not r.get("stopped")]
    act_totals = {"stop": 0, "forward": 0, "turn_left": 0, "turn_right": 0}
    spin_eps = 0
    wall_bang_eps = 0
    early_stop_eps = 0
    for r in rows:
        ac = r.get("action_counts") or {}
        for k in act_totals:
            act_totals[k] += int(ac.get(k, 0))
        steps = max(int(r.get("steps", 0)), 1)
        turns = int(ac.get("turn_left", 0)) + int(ac.get("turn_right", 0))
        if turns / float(steps) > 0.65 and float(r.get("TL", 0.0)) < 1.5:
            spin_eps += 1
        if float(r.get("collision_rate", 0.0)) >= 0.5 and int(r.get("forward_steps", 0)) >= 20:
            wall_bang_eps += 1
        if r.get("stopped") and int(r.get("steps", 0)) <= 10:
            early_stop_eps += 1
    tot_act = max(sum(act_totals.values()), 1)
    return {
        "num_episodes": len(rows),
        "stopped_count": len(stopped),
        "truncated_count": len(trunc),
        "mean_stop_step": round(float(np.mean([r["steps"] for r in stopped])), 2) if stopped else None,
        "early_stop_le10_count": early_stop_eps,
        "spin_loop_count": spin_eps,
        "wall_bang_ge50pct_coll_count": wall_bang_eps,
        "action_counts": act_totals,
        "action_fracs": {k: round(v / float(tot_act), 5) for k, v in act_totals.items()},
        "mean_TL_m": round(float(np.mean([float(r["TL"]) for r in rows])), 3),
        "mean_shortest_m": round(float(np.mean([float(r["shortest_m"]) for r in rows])), 3),
        "frac_NE_lt_shortest": round(
            float(np.mean([1.0 if float(r["NE"]) < float(r["shortest_m"]) else 0.0 for r in rows])), 4
        ),
        "mean_progress_m": round(
            float(np.mean([float(r["shortest_m"]) - float(r["NE"]) for r in rows])), 4
        ),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval-a", type=Path, required=True, help="Baseline eval dir (e.g. N0)")
    ap.add_argument("--eval-b", type=Path, required=True, help="Candidate eval dir (e.g. N1)")
    ap.add_argument("--name-a", type=str, default="N0")
    ap.add_argument("--name-b", type=str, default="N1")
    ap.add_argument("--n-boot", type=int, default=5000)
    ap.add_argument("--seed", type=int, default=17)
    ap.add_argument("--out-json", type=Path, required=True)
    args = ap.parse_args()

    sum_a = json.loads((args.eval_a / "eval_summary.json").read_text(encoding="utf-8"))
    sum_b = json.loads((args.eval_b / "eval_summary.json").read_text(encoding="utf-8"))
    rows_a = load_episodes_jsonl(args.eval_a / "episodes.jsonl")
    rows_b = load_episodes_jsonl(args.eval_b / "episodes.jsonl")

    paired = paired_scene_bootstrap(rows_a, rows_b, n_boot=args.n_boot, seed=args.seed)

    # Also compute paired progress_m (shortest_m - NE) bootstrap!
    rows_a_aug = [dict(r, progress_m=float(r["shortest_m"]) - float(r["NE"])) for r in rows_a]
    rows_b_aug = [dict(r, progress_m=float(r["shortest_m"]) - float(r["NE"])) for r in rows_b]
    paired_prog = paired_scene_bootstrap(rows_a_aug, rows_b_aug, metric_keys=("progress_m",), n_boot=args.n_boot, seed=args.seed)
    paired["progress_m"] = paired_prog["progress_m"]

    payload = {
        "name_a": args.name_a,
        "name_b": args.name_b,
        "eval_a": str(args.eval_a),
        "eval_b": str(args.eval_b),
        "split_key": sum_a["split_key"],
        "n_boot": args.n_boot,
        "seed": args.seed,
        "paired_metrics": paired,
        "latency_a": sum_a["latency_ms"],
        "latency_b": sum_b["latency_ms"],
        "diagnostics_a": diagnose_episodes(rows_a),
        "diagnostics_b": diagnose_episodes(rows_b),
    }
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
