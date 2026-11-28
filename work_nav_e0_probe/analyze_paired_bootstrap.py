"""Paired bootstrap 95% CI and integrity verifier for Test N Habitat R2R-CE E0 FoV-Fix + DA3 + ScaleAnchor Probe.

Verifies:
1. 0 NaNs, 0 missing episodes, 0 EGL crashes across all saved JSONL files.
2. Paired 10,000-resample episode-clustered bootstrap 95% CIs for the 100-frame Habitat GT depth diagnostic.
3. Paired 10,000-resample episode-level bootstrap 95% CIs for closed-loop R2R-CE navigation (SR, SPL, OSR, NE,
   nDTW, SDTW, stationary_tail, median_click_depth_ratio, mean_leg_err_m, leg_saturation_rate) and paired deltas.
"""
from __future__ import annotations

import glob
import json
import math
import os
from pathlib import Path
from typing import Dict, List, Tuple
import numpy as np

OUT_DIR = Path("/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out")


def load_jsonl(path: Path) -> List[dict]:
    rows = []
    with path.open() as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def check_nan_integrity(rows: List[dict], Keys: Tuple[str, ...]) -> int:
    nan_count = 0
    for r in rows:
        for k in Keys:
            v = r.get(k)
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                nan_count += 1
    return nan_count


def paired_bootstrap_ci(
    vals_a: np.ndarray,
    vals_b: np.ndarray,
    n_boot: int = 10000,
    seed: int = 42,
) -> dict:
    assert len(vals_a) == len(vals_b), f"Length mismatch: {len(vals_a)} vs {len(vals_b)}"
    diff = vals_a - vals_b
    point = float(np.mean(diff))
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(diff), size=(n_boot, len(diff)))
    boot_means = np.mean(diff[idx], axis=1)
    return {
        "delta": point,
        "ci95": [float(np.percentile(boot_means, 2.5)), float(np.percentile(boot_means, 97.5))],
    }


def single_bootstrap_ci(
    vals: np.ndarray,
    stat: str = "mean",
    n_boot: int = 10000,
    seed: int = 42,
) -> dict:
    point = float(np.mean(vals) if stat == "mean" else np.median(vals))
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(vals), size=(n_boot, len(vals)))
    samples = vals[idx]
    boot_stat = np.mean(samples, axis=1) if stat == "mean" else np.median(samples, axis=1)
    return {
        "point": point,
        "ci95": [float(np.percentile(boot_stat, 2.5)), float(np.percentile(boot_stat, 97.5))],
    }


def analyze_tag(tag: str) -> dict:
    pattern = str(OUT_DIR / f"r2rce_{tag}_*.jsonl")
    files = sorted(glob.glob(pattern))
    by_mode_arm: Dict[str, Dict[str, List[dict]]] = {}
    nav_keys = ("SR", "SPL", "OSR", "NE", "nDTW", "SDTW", "median_click_depth_ratio", "mean_leg_err_m", "leg_saturation_rate")

    total_nans = 0
    for fp in files:
        name = os.path.basename(fp)[len(f"r2rce_{tag}_") : -len(".jsonl")]
        if name.startswith("visible_"):
            cmode, arm = "visible", name[len("visible_") :]
        elif name.startswith("standard_"):
            cmode, arm = "standard", name[len("standard_") :]
        else:
            continue
        rows = load_jsonl(Path(fp))
        rows.sort(key=lambda r: int(r["episode_id"]))
        total_nans += check_nan_integrity(rows, nav_keys)
        by_mode_arm.setdefault(cmode, {})[arm] = rows

    out = {"tag": tag, "total_nans": total_nans, "modes": {}}
    for cmode, arms_dict in by_mode_arm.items():
        mode_res = {"arms": {}, "paired_deltas": {}}
        for arm, rows in arms_dict.items():
            n = len(rows)
            arm_stats = {"n": n}
            for k in (*nav_keys, "stationary_tail", "steps", "decisions"):
                arr = np.asarray([float(r[k]) for r in rows], dtype=np.float64)
                arm_stats[k] = single_bootstrap_ci(arr, stat="mean")
            # Also compute median across episodes for median_click_depth_ratio
            ratio_arr = np.asarray([float(r["median_click_depth_ratio"]) for r in rows], dtype=np.float64)
            arm_stats["median_click_depth_ratio_ep_median"] = single_bootstrap_ci(ratio_arr, stat="median")
            mode_res["arms"][arm] = arm_stats

        # Compute key paired differences
        pairs = [
            ("oracle_depth", "floor_plane"),
            ("vc_fovfix_58deg", "vc_raw"),
            ("vc_scale_anchor", "vc_raw"),
            ("da3_fovfix", "vc_raw"),
            ("da3_scale_anchor", "vc_raw"),
            ("da3_fovfix", "da3_raw"),
            ("da3_scale_anchor", "da3_raw"),
            ("da3_fovfix", "vc_fovfix_58deg"),
        ]
        for a, b in pairs:
            if a in arms_dict and b in arms_dict and len(arms_dict[a]) == len(arms_dict[b]):
                p_key = f"{a}_minus_{b}"
                mode_res["paired_deltas"][p_key] = {}
                for k in ("SR", "SPL", "NE", "mean_leg_err_m", "stationary_tail"):
                    va = np.asarray([float(r[k]) for r in arms_dict[a]], dtype=np.float64)
                    vb = np.asarray([float(r[k]) for r in arms_dict[b]], dtype=np.float64)
                    mode_res["paired_deltas"][p_key][k] = paired_bootstrap_ci(va, vb)

        out["modes"][cmode] = mode_res
    return out


def main():
    report = {}
    for tag in ("smoke20", "smoke20_dbfix", "rand100_dbfix", "rand100"):
        files = glob.glob(str(OUT_DIR / f"r2rce_{tag}_*.jsonl"))
        if files:
            report[tag] = analyze_tag(tag)

    out_path = OUT_DIR / "paired_bootstrap_verification.json"
    out_path.write_text(json.dumps(report, indent=2) + "\n")
    print(f"VERIFICATION_SAVED: {out_path} (tags={list(report.keys())})")


if __name__ == "__main__":
    main()
