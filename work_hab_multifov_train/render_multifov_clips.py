"""Render 120 clean, strictly train-only multi-FoV (55/72/90/105 deg) Matterport3D clips via Habitat 0.2.4.

Strict zero-leak guarantee:
  - Samples ONLY from the 61 `train_10pct_s0` Matterport3D scenes & episodes in
    `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/manifests/r2rce_g4_split_manifest.json`.
  - Asserts ZERO scene overlap with:
      * `val_unseen_600_s0` & `val_unseen_full`
      * `test`
      * `rand100` (both manifest and `work_vla_prechecks/lists/rand100.json`)
      * `work_nav_e0_probe/out/habitat_rand100_smoke20_rgb_gtdepth_100frames*.{npz,json}`
      * `K1-heldout` and ALL 5 canonical lab room-exclusion blocklists under
        `/scratch/jjyeung/orch_n30/nvkey1/work/excl/` (`R0`, `dev-S1`, `BENCH_v2`,
        `withheld-80`, `K1-heldout`).
  - Writes verified leak-audit JSON to `out/leak_audit.json`.

Coordinate convention (`opencv_c2w_zup_world_v1`, 100% identical to `spatial_v2/data_k1_local.py`):
  - Camera frame: OpenCV (`+X` right, `+Y` down, `+Z` forward along optical axis).
  - World frame: Right-handed `+Z`-up derived from Habitat `+Y`-up world via rigid rotation
        T_zup_from_hab = [[1, 0,  0],
                          [0, 0, -1],
                          [0, 1,  0]]   (det = +1)
    and camera basis conversion OpenCV -> OpenGL:
        T_gl_from_cv   = diag(1, -1, -1) (det = +1)
    giving:
        R_c2w = T_zup_from_hab @ R_hab_sensor @ T_gl_from_cv
        t_c2w = T_zup_from_hab @ t_hab_sensor
  - `c2w`: float32 [16, 4, 4] mapping OpenCV camera coordinates to +Z-up world coordinates:
        p_world = R_c2w @ p_cam + t_c2w.
  - `K`: float32 [16, 3, 3] for pixel-center grid `(u + 0.5, v + 0.5)`:
        fx = fy = W / (2 * tan(hfov_rad / 2)), cx = W / 2, cy = H / 2.
  - `gravity_cam`: float32 [16, 3] = normalized(R_c2w^T @ [0, 0, 1]) (world +Z up in OpenCV camera frame;
    equals [0, -1, 0] for a level camera).
  - `depth_m`: float16 [16, 280, 280] exact metric z-depth along camera +Z in meters (0.0 = MP3D mesh hole).
  - `rgb`: uint8 [16, 280, 280, 3].
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np

B15_NAVRUN = Path("/scratch/jjyeung/preserved_20261128/b15_vla/navrun")
DEFAULT_MANIFEST = Path(
    "/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/manifests/r2rce_g4_split_manifest.json"
)
DEFAULT_RAND100 = Path(
    "/scratch/jjyeung/orch_home_distill/work_vla_prechecks/lists/rand100.json"
)
DEFAULT_SMOKE20_NPZ = Path(
    "/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/habitat_rand100_smoke20_rgb_gtdepth_100frames.npz"
)
DEFAULT_SMOKE20_META = Path(
    "/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/habitat_rand100_smoke20_rgb_gtdepth_100frames_meta.json"
)
DEFAULT_EXCL_DIR = Path("/scratch/jjyeung/orch_n30/nvkey1/work/excl")
DEFAULT_OUT_DIR = Path("/scratch/jjyeung/orch_home_distill/work_hab_multifov_train/out")

T_ZUP_FROM_HAB = np.array(
    [
        [1.0, 0.0, 0.0],
        [0.0, 0.0, -1.0],
        [0.0, 1.0, 0.0],
    ],
    dtype=np.float64,
)
T_GL_FROM_CV = np.diag([1.0, -1.0, -1.0]).astype(np.float64)
Z_UP_WORLD = np.array([0.0, 0.0, 1.0], dtype=np.float64)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _expand_scene_tokens(raw: str) -> Set[str]:
    toks: Set[str] = set()
    s = raw.strip()
    if not s:
        return toks
    norm = s.replace("::", "/")
    toks.add(norm)
    toks.add(norm.lower())
    if "/" in norm:
        tail = norm.split("/", 1)[1]
        toks.add(tail)
        toks.add(tail.lower())
    return toks


def _load_canonical_lab_blocklists(excl_dir: Path) -> Dict[str, Set[str]]:
    """Load all 5 canonical lab room-exclusion lists (matching spatial_v2/data_k1_local.py)."""
    buckets: Dict[str, Set[str]] = {
        "R0": set(),
        "dev-S1": set(),
        "BENCH_v2": set(),
        "withheld-80": set(),
        "K1-heldout": set(),
    }

    def add_items(bucket: str, items: Sequence[Any]) -> None:
        tgt = buckets[bucket]
        for x in items:
            if isinstance(x, str) and x.strip():
                tgt.update(_expand_scene_tokens(x))

    r0_p = excl_dir / "R0_ROOMS.txt"
    dev_p = excl_dir / "dev_scene_exclusions.json"
    bm_p = excl_dir / "benchmark_scene_exclusions.json"
    w80_p = excl_dir / "WITHHELD_ROOMS_80.json"
    k1_p = excl_dir / "K1_SPLIT.json"
    for p in (r0_p, dev_p, bm_p, w80_p, k1_p):
        if not p.is_file():
            raise FileNotFoundError(f"Required lab exclusion file missing: {p}")

    add_items("R0", [l.strip() for l in r0_p.read_text().splitlines() if l.strip()])

    dev_ex = json.loads(dev_p.read_text())
    for k in ("rooms", "physical_groups", "natives"):
        add_items("dev-S1", dev_ex.get(k, []))
    aliases = dev_ex.get("aliases", {})
    if isinstance(aliases, dict):
        add_items("dev-S1", list(aliases.keys()))
        for v in aliases.values():
            add_items("dev-S1", v if isinstance(v, list) else [v])

    bm_ex = json.loads(bm_p.read_text())
    for k in ("physical_groups", "scenes", "rung1_tokens"):
        add_items("BENCH_v2", bm_ex.get(k, []))

    w80 = json.loads(w80_p.read_text())
    add_items("withheld-80", w80.get("rooms", []))
    w80_a = w80.get("aliases", {})
    if isinstance(w80_a, dict):
        add_items("withheld-80", list(w80_a.keys()))
        for v in w80_a.values():
            add_items("withheld-80", v if isinstance(v, list) else [v])

    k1s = json.loads(k1_p.read_text())
    for entry in k1s.get("heldout", []):
        if isinstance(entry, str):
            add_items("K1-heldout", [entry])
        elif isinstance(entry, dict):
            add_items(
                "K1-heldout",
                [entry.get("canonical", ""), entry.get("room", ""), entry.get("scene", "")],
            )
    return buckets


def run_strict_leak_audit(
    manifest_path: Path,
    rand100_path: Path,
    smoke20_npz_path: Path,
    smoke20_meta_path: Path,
    excl_dir: Path,
) -> Tuple[List[str], List[str], Dict[str, Any]]:
    """Audit train_10pct_s0 scenes for 100% strict zero-leak against every eval/heldout list."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    splits = manifest["splits"]

    train_scenes = sorted(set(splits["train_10pct_s0"]["scene_ids"]))
    train_ep_ids = [str(e) for e in splits["train_10pct_s0"]["episode_ids"]]
    assert len(train_scenes) == 61, f"Expected 61 train_10pct_s0 scenes, got {len(train_scenes)}"

    # Forbidden Matterport3D splits
    val_unseen_600_scenes = sorted(set(splits["val_unseen_600_s0"]["scene_ids"]))
    val_unseen_full_scenes = sorted(set(splits["val_unseen_full"]["scene_ids"]))
    test_scenes = sorted(set(splits["test"]["scene_ids"]))
    rand100_manifest_scenes = sorted(set(splits["rand100"]["scene_ids"]))

    rand100_raw = json.loads(rand100_path.read_text(encoding="utf-8"))
    rand100_file_scenes = sorted(set(rand100_raw.get("scene_counts", {}).keys()))
    if not rand100_file_scenes and "records" in rand100_raw:
        rand100_file_scenes = sorted({r["scene"] for r in rand100_raw["records"] if "scene" in r})
    rand100_all_scenes = sorted(set(rand100_manifest_scenes) | set(rand100_file_scenes))

    if not smoke20_npz_path.is_file():
        raise FileNotFoundError(f"Smoke20 npz missing: {smoke20_npz_path}")
    smoke20_meta = json.loads(smoke20_meta_path.read_text(encoding="utf-8"))
    smoke20_scenes = sorted({r["scene"] for r in smoke20_meta["records"]})

    # Canonical lab room-exclusion lists (incl. K1-heldout)
    lab_blocklists = _load_canonical_lab_blocklists(excl_dir)

    train_set = set(train_scenes)
    overlaps: Dict[str, List[str]] = {
        "train_10pct_s0_vs_val_unseen_600_s0": sorted(train_set & set(val_unseen_600_scenes)),
        "train_10pct_s0_vs_val_unseen_full": sorted(train_set & set(val_unseen_full_scenes)),
        "train_10pct_s0_vs_test": sorted(train_set & set(test_scenes)),
        "train_10pct_s0_vs_rand100": sorted(train_set & set(rand100_all_scenes)),
        "train_10pct_s0_vs_smoke20_e0": sorted(train_set & set(smoke20_scenes)),
    }

    for bname, bset in lab_blocklists.items():
        hits = []
        for s in train_scenes:
            cand = {s, s.lower(), f"mp3d/{s}", f"mp3d/{s.lower()}", f"matterport3d/{s}", f"matterport3d/{s.lower()}"}
            if cand & bset:
                hits.append(s)
        overlaps[f"train_10pct_s0_vs_{bname}"] = sorted(hits)

    # Also verify K1-heldout raw count & zero overlap with MP3D train scenes
    all_zero = all(len(v) == 0 for v in overlaps.values())
    if not all_zero:
        raise RuntimeError(f"LEAK AUDIT FAILED! Non-zero overlaps: {overlaps}")

    # Note: R2R-VLNCE numbers episode_id independently starting from 1 inside each split file
    # (train vs val_unseen), so canonical episode identity is (split, scene_id, episode_id).
    # Verify (scene_id, episode_id) pairs are 100% disjoint (implied by scene disjointness and double-checked).
    smoke20_scene_eps = {f"{r['scene']}::{r['episode_id']}" for r in smoke20_meta["records"]}
    rand100_scene_eps = {
        f"{r['scene']}::{r['id']}" for r in rand100_raw.get("records", []) if "scene" in r and "id" in r
    }
    scene_ep_audit = {
        "note": "R2R-VLNCE episode_id resets to 1 per split JSON; canonical identity is (scene_id, episode_id).",
        "smoke20_scene_ep_count": len(smoke20_scene_eps),
        "rand100_scene_ep_count": len(rand100_scene_eps),
        "train_scene_in_smoke20_scene_eps": sorted(s for s in train_scenes if any(x.startswith(f"{s}::") for x in smoke20_scene_eps)),
        "train_scene_in_rand100_scene_eps": sorted(s for s in train_scenes if any(x.startswith(f"{s}::") for x in rand100_scene_eps)),
    }
    assert not scene_ep_audit["train_scene_in_smoke20_scene_eps"]
    assert not scene_ep_audit["train_scene_in_rand100_scene_eps"]

    audit = {
        "schema": "habitat_multifov_train_leak_audit_v1",
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "all_checks_passed": True,
        "sources": {
            "split_manifest_path": str(manifest_path),
            "split_manifest_sha256": sha256_file(manifest_path),
            "rand100_path": str(rand100_path),
            "rand100_sha256": sha256_file(rand100_path),
            "smoke20_npz_path": str(smoke20_npz_path),
            "smoke20_npz_sha256": sha256_file(smoke20_npz_path),
            "smoke20_meta_path": str(smoke20_meta_path),
            "smoke20_meta_sha256": sha256_file(smoke20_meta_path),
            "excl_dir": str(excl_dir),
        },
        "counts": {
            "train_10pct_s0_scenes": len(train_scenes),
            "train_10pct_s0_episodes": len(train_ep_ids),
            "val_unseen_600_s0_scenes": len(val_unseen_600_scenes),
            "val_unseen_full_scenes": len(val_unseen_full_scenes),
            "test_scenes": len(test_scenes),
            "rand100_scenes": len(rand100_all_scenes),
            "smoke20_e0_scenes": len(smoke20_scenes),
            "lab_blocklist_token_counts": {k: len(v) for k, v in lab_blocklists.items()},
        },
        "train_10pct_s0_scenes": train_scenes,
        "forbidden_mp3d_scenes": {
            "val_unseen_600_s0": val_unseen_600_scenes,
            "val_unseen_full": val_unseen_full_scenes,
            "test": test_scenes,
            "rand100": rand100_all_scenes,
            "smoke20_e0": smoke20_scenes,
        },
        "scene_overlaps": overlaps,
        "scene_episode_pair_audit": scene_ep_audit,
    }
    return train_scenes, train_ep_ids, audit


def hab_sensor_state_to_c2w_cv_zup(
    position: np.ndarray, rotation_quat: Any
) -> Tuple[np.ndarray, np.ndarray]:
    """Convert Habitat sensor state (pos in +Y-up world, quat OpenGL-cam->Hab-world) to OpenCV c2w in +Z-up world.

    Returns:
      c2w: [4, 4] float64 OpenCV camera -> +Z-up world
      gravity_cam: [3] float64 unit vector of world +Z up expressed in OpenCV camera coordinates
    """
    import quaternion

    R_hab = quaternion.as_rotation_matrix(rotation_quat).astype(np.float64)
    t_hab = np.asarray(position, dtype=np.float64)

    R_c2w = T_ZUP_FROM_HAB @ R_hab @ T_GL_FROM_CV
    t_c2w = T_ZUP_FROM_HAB @ t_hab

    c2w = np.eye(4, dtype=np.float64)
    c2w[:3, :3] = R_c2w
    c2w[:3, 3] = t_c2w

    grav = R_c2w.T @ Z_UP_WORLD
    grav = grav / max(float(np.linalg.norm(grav)), 1e-12)
    return c2w, grav


def build_intrinsics_pinhole(width: int, height: int, hfov_deg: float) -> np.ndarray:
    """Build pinhole K [3, 3] float32 matching Habitat square sensor and pixel-center grid (u+0.5, v+0.5)."""
    fx = float(width) / (2.0 * math.tan(math.radians(float(hfov_deg)) / 2.0))
    fy = fx  # square pixels; for width==height, vfov==hfov
    K = np.array(
        [
            [fx, 0.0, 0.5 * float(width)],
            [0.0, fy, 0.5 * float(height)],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float32,
    )
    return K


def _rotation_angle_deg(R_a: np.ndarray, R_b: np.ndarray) -> float:
    R_rel = R_a.T @ R_b
    tr = float(np.trace(R_rel))
    cos_th = max(-1.0, min(1.0, 0.5 * (tr - 1.0)))
    return math.degrees(math.acos(cos_th))


def verify_clip_geometry(
    rgb: np.ndarray,
    depth_m: np.ndarray,
    K: np.ndarray,
    c2w: np.ndarray,
    gravity_cam: np.ndarray,
    hfov_deg: float,
    run_negative_convention_check: bool = False,
) -> Dict[str, Any]:
    """Run exhaustive geometric, sanity, and adjacent-view 3D reprojection consistency checks."""
    N, H, W, C = rgb.shape
    assert (N, H, W, C) == (16, 280, 280, 3), f"Unexpected rgb shape: {rgb.shape}"
    assert rgb.dtype == np.uint8
    assert depth_m.shape == (16, 280, 280) and depth_m.dtype == np.float16
    assert K.shape == (16, 3, 3) and K.dtype == np.float32
    assert c2w.shape == (16, 4, 4) and c2w.dtype == np.float32
    assert gravity_cam.shape == (16, 3) and gravity_cam.dtype == np.float32

    d_f32 = depth_m.astype(np.float32)
    assert np.isfinite(d_f32).all(), "Non-finite values in depth_m"
    assert np.isfinite(K).all() and np.isfinite(c2w).all() and np.isfinite(gravity_cam).all()

    rgb_std = float(rgb.astype(np.float32).std())
    assert rgb_std > 5.0, f"Degenerate near-constant RGB (std={rgb_std:.2f})"

    valid_mask = (d_f32 > 0.1) & (d_f32 < 25.0)
    per_view_valid_frac = valid_mask.reshape(N, -1).mean(axis=1)
    min_valid_frac = float(per_view_valid_frac.min())
    med_depth = float(np.median(d_f32[valid_mask])) if valid_mask.any() else 0.0
    assert 0.1 < med_depth < 15.0, f"Median depth out of bounds: {med_depth:.3f}m"
    assert min_valid_frac >= 0.80, f"Too many invalid depth pixels: min_valid_frac={min_valid_frac:.3f}"

    # SO(3) & gravity assertions
    max_det_err = 0.0
    max_orth_err = 0.0
    max_grav_err = 0.0
    max_grav_norm_err = 0.0
    I3 = np.eye(3, dtype=np.float64)
    for i in range(N):
        R = c2w[i, :3, :3].astype(np.float64)
        det = float(np.linalg.det(R))
        max_det_err = max(max_det_err, abs(det - 1.0))
        max_orth_err = max(max_orth_err, float(np.linalg.norm(R.T @ R - I3, ord="fro")))
        g_exp = R.T @ Z_UP_WORLD
        g_exp = g_exp / max(float(np.linalg.norm(g_exp)), 1e-12)
        g_i = gravity_cam[i].astype(np.float64)
        max_grav_err = max(max_grav_err, float(np.linalg.norm(g_i - g_exp)))
        max_grav_norm_err = max(max_grav_norm_err, abs(float(np.linalg.norm(g_i)) - 1.0))

    assert max_det_err < 1e-5, f"det(R) != +1: max_det_err={max_det_err}"
    assert max_orth_err < 1e-5, f"||R^T R - I|| too large: {max_orth_err}"
    assert max_grav_err < 1e-5, f"gravity_cam mismatch: {max_grav_err}"
    assert max_grav_norm_err < 1e-5, f"gravity_cam not unit: {max_grav_norm_err}"

    # Motion baseline checks
    pos = c2w[:, :3, 3].astype(np.float64)
    step_trans = np.linalg.norm(pos[1:] - pos[:-1], axis=-1)
    step_rots = np.array(
        [_rotation_angle_deg(c2w[i, :3, :3].astype(np.float64), c2w[i + 1, :3, :3].astype(np.float64)) for i in range(N - 1)],
        dtype=np.float64,
    )
    path_len_m = float(step_trans.sum())
    net_disp_m = float(np.linalg.norm(pos[-1] - pos[0]))
    total_rot_deg = float(step_rots.sum())
    max_step_motion = float(np.maximum(step_trans, step_rots / 45.0).min())
    assert path_len_m > 0.5, f"Degenerate camera path length: {path_len_m:.3f}m"
    assert total_rot_deg > 1.0 or path_len_m > 1.5, f"Degenerate motion: path={path_len_m:.2f}m rot={total_rot_deg:.2f}deg"

    # Adjacent-view 3D reprojection consistency
    def _eval_reproj(c2w_eval: np.ndarray) -> Dict[str, float]:
        # Subsample interior grid (stride 4 -> 64x64 candidates) avoiding depth edges
        ys = np.arange(8, H - 8, 4)
        xs = np.arange(8, W - 8, 4)
        uu, vv = np.meshgrid(xs, ys)
        uu = uu.reshape(-1)
        vv = vv.reshape(-1)

        all_z_errs: List[np.ndarray] = []
        all_rgb_errs: List[np.ndarray] = []
        inlier_fracs: List[float] = []
        n_covis_total = 0

        for i in range(N - 1):
            d0 = d_f32[i]
            d1 = d_f32[i + 1]
            # Smoothness mask to exclude depth discontinuity silhouettes
            gx = np.abs(d0[vv, np.minimum(uu + 1, W - 1)] - d0[vv, np.maximum(uu - 1, 0)])
            gy = np.abs(d0[np.minimum(vv + 1, H - 1), uu] - d0[np.maximum(vv - 1, 0), uu])
            z0 = d0[vv, uu]
            ok = (z0 > 0.25) & (z0 < 12.0) & (gx < 0.12) & (gy < 0.12)
            if ok.sum() < 20:
                continue

            u_k = uu[ok].astype(np.float64) + 0.5
            v_k = vv[ok].astype(np.float64) + 0.5
            z_k = z0[ok].astype(np.float64)

            K0 = K[i].astype(np.float64)
            K1 = K[i + 1].astype(np.float64)
            R0 = c2w_eval[i, :3, :3].astype(np.float64)
            t0 = c2w_eval[i, :3, 3].astype(np.float64)
            R1 = c2w_eval[i + 1, :3, :3].astype(np.float64)
            t1 = c2w_eval[i + 1, :3, 3].astype(np.float64)

            x_cam0 = (u_k - K0[0, 2]) / K0[0, 0] * z_k
            y_cam0 = (v_k - K0[1, 2]) / K0[1, 1] * z_k
            p_cam0 = np.stack([x_cam0, y_cam0, z_k], axis=-1)  # [M, 3]
            p_world = p_cam0 @ R0.T + t0[None, :]
            p_cam1 = (p_world - t1[None, :]) @ R1  # R1^T @ (p_world - t1)

            z1_proj = p_cam1[:, 2]
            in_front = z1_proj > 0.20
            if in_front.sum() < 10:
                continue
            p_cam1 = p_cam1[in_front]
            z1_proj = z1_proj[in_front]
            u0_sel = uu[ok][in_front]
            v0_sel = vv[ok][in_front]

            u1_f = K1[0, 0] * (p_cam1[:, 0] / z1_proj) + K1[0, 2] - 0.5
            v1_f = K1[1, 1] * (p_cam1[:, 1] / z1_proj) + K1[1, 2] - 0.5
            u1_i = np.rint(u1_f).astype(np.int64)
            v1_i = np.rint(v1_f).astype(np.int64)
            in_bounds = (u1_i >= 1) & (u1_i < W - 1) & (v1_i >= 1) & (v1_i < H - 1)
            if in_bounds.sum() < 10:
                continue

            u1_i = u1_i[in_bounds]
            v1_i = v1_i[in_bounds]
            z1_proj = z1_proj[in_bounds]
            u0_sel = u0_sel[in_bounds]
            v0_sel = v0_sel[in_bounds]

            z1_obs = d1[v1_i, u1_i].astype(np.float64)
            valid1 = (z1_obs > 0.20) & (z1_obs < 15.0)
            if valid1.sum() < 10:
                continue

            z_err = np.abs(z1_proj[valid1] - z1_obs[valid1])
            n_covis_total += int(valid1.sum())
            inliers = z_err < 0.05  # 5 cm strict 3D geometric agreement
            inlier_fracs.append(float(inliers.mean()))
            all_z_errs.append(z_err)

            c0 = rgb[i, v0_sel[valid1], u0_sel[valid1]].astype(np.float32)
            c1 = rgb[i + 1, v1_i[valid1], u1_i[valid1]].astype(np.float32)
            all_rgb_errs.append(np.abs(c0 - c1).mean(axis=-1))

        if not all_z_errs:
            return {
                "n_covis_pts": 0,
                "reproj_z_med_err_m": 999.0,
                "reproj_z_p75_err_m": 999.0,
                "reproj_inlier_5cm_frac": 0.0,
                "reproj_rgb_mae": 255.0,
            }
        z_cat = np.concatenate(all_z_errs)
        rgb_cat = np.concatenate(all_rgb_errs)
        return {
            "n_covis_pts": int(n_covis_total),
            "reproj_z_med_err_m": round(float(np.median(z_cat)), 5),
            "reproj_z_p75_err_m": round(float(np.percentile(z_cat, 75)), 5),
            "reproj_inlier_5cm_frac": round(float(np.mean(inlier_fracs)), 4),
            "reproj_rgb_mae": round(float(np.median(rgb_cat)), 2),
        }

    reproj = _eval_reproj(c2w)
    assert reproj["n_covis_pts"] >= 500, f"Too few co-visible reprojection points: {reproj}"
    assert reproj["reproj_z_med_err_m"] < 0.025, (
        f"Adjacent-view 3D reprojection z error too high: {reproj}"
    )
    assert reproj["reproj_inlier_5cm_frac"] >= 0.70, (
        f"Adjacent-view 5cm reprojection inlier frac too low: {reproj}"
    )

    neg_check: Optional[Dict[str, Any]] = None
    if run_negative_convention_check:
        # Perturb convention (wrong OpenGL sign without T_gl_from_cv) and confirm reprojection FAILS sharply
        c2w_bad = c2w.copy()
        c2w_bad[:, :3, :3] = np.einsum("nij,jk->nik", c2w[:, :3, :3], T_GL_FROM_CV.astype(np.float32))
        bad_res = _eval_reproj(c2w_bad)
        # Also test wrong transposed rotation
        c2w_bad_t = c2w.copy()
        c2w_bad_t[:, :3, :3] = np.swapaxes(c2w[:, :3, :3], -1, -2)
        bad_t_res = _eval_reproj(c2w_bad_t)
        assert (
            bad_res["reproj_z_med_err_m"] > 10.0 * max(reproj["reproj_z_med_err_m"], 1e-3)
            and bad_res["reproj_inlier_5cm_frac"] < reproj["reproj_inlier_5cm_frac"] - 0.35
        ), f"Negative sign check failed: pos={reproj} bad={bad_res}"
        assert (
            bad_t_res["reproj_z_med_err_m"] > 10.0 * max(reproj["reproj_z_med_err_m"], 1e-3)
            or bad_t_res["reproj_inlier_5cm_frac"] < reproj["reproj_inlier_5cm_frac"] - 0.35
        ), f"Negative transpose check failed: pos={reproj} bad_t={bad_t_res}"
        neg_check = {
            "wrong_gl_sign_reproj": bad_res,
            "wrong_transpose_R_reproj": bad_t_res,
            "verified_convention_discriminative": True,
        }

    return {
        "hfov_deg": float(hfov_deg),
        "rgb_std": round(rgb_std, 2),
        "median_depth_m": round(med_depth, 4),
        "min_view_valid_depth_frac": round(min_valid_frac, 4),
        "max_det_err": float(f"{max_det_err:.3e}"),
        "max_orth_err": float(f"{max_orth_err:.3e}"),
        "max_grav_err": float(f"{max_grav_err:.3e}"),
        "path_len_m": round(path_len_m, 3),
        "net_disp_m": round(net_disp_m, 3),
        "total_rot_deg": round(total_rot_deg, 2),
        "min_step_motion_score": round(max_step_motion, 4),
        **reproj,
        **({"negative_convention_check": neg_check} if neg_check is not None else {}),
    }


def select_16_nondegenerate_indices(
    positions: Sequence[np.ndarray],
    rotations: Sequence[np.ndarray],
    valid_fracs: Sequence[float],
    num_views: int = 16,
) -> Optional[List[int]]:
    """Select 16 temporally ordered non-degenerate trajectory frames with healthy depth & motion."""
    T = len(positions)
    if T < num_views:
        return None

    # Filter out frames with degenerate depth or exact zero-motion duplicates
    keep = [0]
    for t in range(1, T):
        if valid_fracs[t] < 0.80:
            continue
        dp = float(np.linalg.norm(positions[t] - positions[keep[-1]]))
        dr = _rotation_angle_deg(rotations[keep[-1]], rotations[t])
        if dp >= 0.05 or dr >= 2.0:
            keep.append(t)

    # Ensure index 0 has valid depth; if not, shift start to first valid frame
    if valid_fracs[keep[0]] < 0.80:
        keep = [t for t in keep if valid_fracs[t] >= 0.80]

    if len(keep) < num_views:
        # Relax duplicate threshold if needed, keeping valid depth frames
        keep = [t for t in range(T) if valid_fracs[t] >= 0.80]
        if len(keep) < num_views:
            return None

    # Uniformly span `keep` with strictly increasing indices
    raw = np.linspace(0, len(keep) - 1, num=num_views)
    pos_idx = [int(round(float(x))) for x in raw]
    pos_idx[0] = 0
    pos_idx[-1] = len(keep) - 1
    for i in range(1, num_views):
        if pos_idx[i] <= pos_idx[i - 1]:
            pos_idx[i] = pos_idx[i - 1] + 1
    for i in range(num_views - 2, -1, -1):
        if pos_idx[i] >= pos_idx[i + 1]:
            pos_idx[i] = pos_idx[i + 1] - 1
    if not all(0 <= pos_idx[i] < len(keep) for i in range(num_views)):
        return None
    if not all(pos_idx[i] < pos_idx[i + 1] for i in range(num_views - 1)):
        return None
    return [keep[i] for i in pos_idx]


class MultiFoVHabitatRenderer:
    """Habitat 0.2.4 RGB + exact GT metric depth + exact sensor pose renderer at arbitrary HFOV/pitch."""

    def __init__(self, scenes_root: Path, resolution: int = 280) -> None:
        import habitat_sim as hs

        self.hs = hs
        self.scenes_root = scenes_root
        self.resolution = int(resolution)
        self.simulator = None
        self.agent = None
        self.pathfinder = None
        self._cur_key: Optional[Tuple[str, float, float]] = None

    def _load(self, scene: str, hfov_deg: float, pitch_deg: float) -> None:
        key = (scene, round(float(hfov_deg), 3), round(float(pitch_deg), 3))
        if key == self._cur_key:
            return
        self.close()
        hs = self.hs
        cfg = hs.agent.AgentConfiguration()
        cfg.height, cfg.radius = 1.5, 0.10

        pitch_rad = math.radians(float(pitch_deg))

        rgb_spec = hs.CameraSensorSpec()
        rgb_spec.uuid = "rgb"
        rgb_spec.sensor_type = hs.SensorType.COLOR
        rgb_spec.resolution = [self.resolution, self.resolution]
        rgb_spec.position = [0.0, 1.25, 0.0]
        rgb_spec.orientation = [pitch_rad, 0.0, 0.0]
        rgb_spec.hfov = float(hfov_deg)

        depth_spec = hs.CameraSensorSpec()
        depth_spec.uuid = "depth"
        depth_spec.sensor_type = hs.SensorType.DEPTH
        depth_spec.resolution = [self.resolution, self.resolution]
        depth_spec.position = [0.0, 1.25, 0.0]
        depth_spec.orientation = [pitch_rad, 0.0, 0.0]
        depth_spec.hfov = float(hfov_deg)

        cfg.sensor_specifications = [rgb_spec, depth_spec]
        cfg.action_space = {
            "forward": hs.agent.ActionSpec("move_forward", hs.agent.ActuationSpec(amount=0.25)),
            "turn_left": hs.agent.ActionSpec("turn_left", hs.agent.ActuationSpec(amount=15)),
            "turn_right": hs.agent.ActionSpec("turn_right", hs.agent.ActuationSpec(amount=15)),
        }

        glb_path = self.scenes_root / scene / f"{scene}.glb"
        navmesh_path = self.scenes_root / scene / f"{scene}.navmesh"
        sc = hs.SimulatorConfiguration()
        sc.scene_id = str(glb_path)
        sc.create_renderer = True
        sc.enable_physics = False
        sc.gpu_device_id = 0  # Respects CUDA_VISIBLE_DEVICES=5

        self.simulator = hs.Simulator(hs.Configuration(sc, [cfg]))
        self.pathfinder = self.simulator.pathfinder
        self.agent = self.simulator.get_agent(0)
        if not self.pathfinder.load_nav_mesh(str(navmesh_path)):
            raise ValueError(f"Could not load navmesh {navmesh_path}")
        self.pathfinder.seed(0)
        self.agent.controls.move_filter_fn = self.pathfinder.try_step
        self._cur_key = key

    def capture_frame(self) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        raw = self.simulator.get_sensor_observations()
        rgb = np.ascontiguousarray(raw["rgb"][..., :3], dtype=np.uint8)
        depth = np.ascontiguousarray(raw["depth"], dtype=np.float32)
        s_rgb = self.agent.state.sensor_states["rgb"]
        c2w, grav = hab_sensor_state_to_c2w_cv_zup(s_rgb.position, s_rgb.rotation)
        return rgb, depth, c2w, grav

    def render_episode_clip(
        self,
        ep: Any,
        actions: Sequence[int],
        hfov_deg: float,
        pitch_deg: float,
        num_views: int = 16,
    ) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, List[int]]]:
        import quaternion

        self._load(ep.scene, hfov_deg=hfov_deg, pitch_deg=pitch_deg)
        s = self.hs.AgentState()
        s.position = np.array(ep.start_position, dtype=np.float32)
        x, y, z, w = ep.start_rotation
        s.rotation = np.quaternion(w, x, y, z)
        self.agent.set_state(s)

        primitives = {1: "forward", 2: "turn_left", 3: "turn_right"}
        rgbs: List[np.ndarray] = []
        depths: List[np.ndarray] = []
        c2ws: List[np.ndarray] = []
        gravs: List[np.ndarray] = []
        positions: List[np.ndarray] = []
        rotations: List[np.ndarray] = []
        valid_fracs: List[float] = []

        # Frame 0
        r0, d0, c0, g0 = self.capture_frame()
        rgbs.append(r0)
        depths.append(d0)
        c2ws.append(c0)
        gravs.append(g0)
        positions.append(c0[:3, 3])
        rotations.append(c0[:3, :3])
        valid_fracs.append(float(((d0 > 0.1) & (d0 < 25.0) & np.isfinite(d0)).mean()))

        for act_id in actions:
            aid = int(act_id)
            if aid == 0:
                break
            act_name = primitives.get(aid)
            if act_name is None:
                continue
            self.agent.act(act_name)
            r, d, c, g = self.capture_frame()
            rgbs.append(r)
            depths.append(d)
            c2ws.append(c)
            gravs.append(g)
            positions.append(c[:3, 3])
            rotations.append(c[:3, :3])
            valid_fracs.append(float(((d > 0.1) & (d < 25.0) & np.isfinite(d)).mean()))

        sel = select_16_nondegenerate_indices(positions, rotations, valid_fracs, num_views=num_views)
        if sel is None:
            return None

        rgb_arr = np.stack([rgbs[i] for i in sel], axis=0).astype(np.uint8)
        depth_raw = np.stack([depths[i] for i in sel], axis=0).astype(np.float32)
        depth_clean = np.where(np.isfinite(depth_raw) & (depth_raw >= 0.0), np.clip(depth_raw, 0.0, 60000.0), 0.0)
        depth_arr = depth_clean.astype(np.float16)
        c2w_arr = np.stack([c2ws[i] for i in sel], axis=0).astype(np.float32)
        grav_arr = np.stack([gravs[i] for i in sel], axis=0).astype(np.float32)
        K_single = build_intrinsics_pinhole(self.resolution, self.resolution, hfov_deg)
        K_arr = np.broadcast_to(K_single[None, :, :], (num_views, 3, 3)).copy()
        return rgb_arr, depth_arr, K_arr, c2w_arr, grav_arr, sel

    def close(self) -> None:
        self.agent = None
        if self.simulator is not None:
            self.simulator.close()
        self.simulator = None
        self.pathfinder = None
        self._cur_key = None


def build_clip_plan(
    train_scenes: Sequence[str],
    eps_by_scene: Dict[str, List[Tuple[Any, List[int]]]],
) -> List[Dict[str, Any]]:
    """Build deterministic 120-clip plan across all 61 train_10pct_s0 scenes.

    Exact FoV quota: 60x 90.0 deg, 20x 55.0 deg, 20x 72.0 deg, 20x 105.0 deg.
    Every clip uses a unique train_10pct_s0 episode; all 61 scenes are represented.
    """
    scenes_sorted = sorted(train_scenes)
    assert len(scenes_sorted) == 61

    # Identify scenes with <2 episodes, and choose total 2 one-clip scenes + 59 two-clip scenes = 120 clips
    one_clip_scenes: List[str] = [s for s in scenes_sorted if len(eps_by_scene.get(s, [])) < 2]
    for s in scenes_sorted:
        if len(one_clip_scenes) >= 2:
            break
        if s not in one_clip_scenes:
            one_clip_scenes.append(s)
    assert len(one_clip_scenes) == 2
    two_clip_scenes = [s for s in scenes_sorted if s not in one_clip_scenes]
    assert len(two_clip_scenes) == 59

    # Assign FoVs:
    # - 59 two-clip scenes: slot 0 -> 90.0 (59 clips), slot 1 -> cycle [55.0, 72.0, 105.0] (20, 20, 19)
    # - 2 one-clip scenes: first -> 90.0 (brings 90.0 to 60), second -> 105.0 (brings 105.0 to 20)
    non90_cycle = [55.0, 72.0, 105.0]
    pitch_cycle_non90 = [0.0, -8.0, 0.0, 8.0, 0.0, -4.0, 0.0, 4.0]

    plan: List[Dict[str, Any]] = []
    non90_idx = 0

    for idx, scene in enumerate(two_clip_scenes):
        # Slot 0: 90.0 deg level (exact Habitat R2R-CE)
        plan.append({"scene_id": scene, "slot_in_scene": 0, "hfov_deg": 90.0, "pitch_deg": 0.0})
        # Slot 1: 55 / 72 / 105 deg (50% level, 50% mild pitch +-4..8 deg)
        fov = non90_cycle[idx % 3]
        pitch = pitch_cycle_non90[non90_idx % len(pitch_cycle_non90)]
        non90_idx += 1
        plan.append({"scene_id": scene, "slot_in_scene": 1, "hfov_deg": fov, "pitch_deg": pitch})

    # The 2 single-clip scenes
    plan.append({"scene_id": one_clip_scenes[0], "slot_in_scene": 0, "hfov_deg": 90.0, "pitch_deg": 0.0})
    plan.append({"scene_id": one_clip_scenes[1], "slot_in_scene": 0, "hfov_deg": 105.0, "pitch_deg": 0.0})

    # Verify exact quotas
    from collections import Counter

    c = Counter(p["hfov_deg"] for p in plan)
    assert len(plan) == 120, len(plan)
    assert c == {90.0: 60, 55.0: 20, 72.0: 20, 105.0: 20}, f"Bad FoV counts: {c}"
    assert len({p["scene_id"] for p in plan}) == 61
    # Sort by (scene_id, hfov_deg, pitch_deg) to group scene loads cleanly
    plan.sort(key=lambda p: (p["scene_id"], p["slot_in_scene"]))
    return plan


def main() -> None:
    ap = argparse.ArgumentParser(description="Render 120 clean train-only multi-FoV Habitat MP3D clips")
    ap.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    ap.add_argument("--rand100", type=Path, default=DEFAULT_RAND100)
    ap.add_argument("--smoke20-npz", type=Path, default=DEFAULT_SMOKE20_NPZ)
    ap.add_argument("--smoke20-meta", type=Path, default=DEFAULT_SMOKE20_META)
    ap.add_argument("--excl-dir", type=Path, default=DEFAULT_EXCL_DIR)
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    ap.add_argument("--resolution", type=int, default=280)
    ap.add_argument("--num-views", type=int, default=16)
    ap.add_argument("--limit", type=int, default=0, help="If >0, render only first N clips (smoke test)")
    args = ap.parse_args()

    t0 = time.monotonic()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    clips_dir = args.out_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)

    # 1. Strict zero-leak scene & episode audit
    train_scenes, train_ep_ids, leak_audit = run_strict_leak_audit(
        manifest_path=args.manifest,
        rand100_path=args.rand100,
        smoke20_npz_path=args.smoke20_npz,
        smoke20_meta_path=args.smoke20_meta,
        excl_dir=args.excl_dir,
    )
    leak_audit_path = args.out_dir / "leak_audit.json"
    leak_audit_path.write_text(json.dumps(leak_audit, indent=2) + "\n", encoding="utf-8")
    print(
        f"[LeakAudit] PASS: 61 train_10pct_s0 scenes, 0 overlaps across val_unseen_600_s0/val_unseen_full/test/"
        f"rand100/smoke20/R0/dev-S1/BENCH_v2/withheld-80/K1-heldout -> {leak_audit_path}",
        flush=True,
    )

    # 2. Load train_10pct_s0 episodes & GT primitive trajectories
    if str(B15_NAVRUN) not in sys.path:
        sys.path.insert(0, str(B15_NAVRUN))
    from navrun.episodes import load_gt, load_split
    from navrun.paths import R2R, R2R_GT, SCENES

    train_ep_set = set(train_ep_ids)
    train_scene_set = set(train_scenes)
    all_train_eps = load_split("train", R2R)
    gt_map = load_gt("train", R2R_GT, all_train_eps)

    eps_by_scene: Dict[str, List[Tuple[Any, List[int]]]] = {s: [] for s in train_scenes}
    for ep in all_train_eps:
        if str(ep.episode_id) in train_ep_set:
            assert ep.scene in train_scene_set, f"Episode {ep.episode_id} scene {ep.scene} not in 61 train scenes!"
            acts = [int(a) for a in gt_map[ep.episode_id]["actions"]]
            eps_by_scene[ep.scene].append((ep, acts))

    # Rank episodes within each scene preferring healthy medium-long trajectories (~45-95 steps)
    def _ep_rank(item: Tuple[Any, List[int]]) -> Tuple[float, int]:
        ep, acts = item
        n = len(acts)
        # Prefer n >= 30 and close to 65 steps
        penalty = abs(n - 65.0) + (500.0 if n < 24 else 0.0)
        return (penalty, int(ep.episode_id))

    for s in eps_by_scene:
        eps_by_scene[s].sort(key=_ep_rank)

    plan = build_clip_plan(train_scenes, eps_by_scene)
    if args.limit > 0:
        plan = plan[: args.limit]

    renderer = MultiFoVHabitatRenderer(scenes_root=SCENES, resolution=args.resolution)
    manifest_rows: List[Dict[str, Any]] = []
    used_ep_ids: Set[str] = set()
    used_scenes: Set[str] = set()
    neg_check_record: Optional[Dict[str, Any]] = None

    try:
        for clip_idx, item in enumerate(plan):
            scene = item["scene_id"]
            hfov = float(item["hfov_deg"])
            pitch = float(item["pitch_deg"])
            cands = [(ep, acts) for ep, acts in eps_by_scene[scene] if str(ep.episode_id) not in used_ep_ids]
            if not cands:
                # Only possible if a 1-episode scene failed; never reuse across clips
                raise RuntimeError(f"No remaining unused candidate episodes for scene {scene}")

            rendered_ok = False
            last_err = ""
            for ep, acts in cands:
                try:
                    res = renderer.render_episode_clip(
                        ep=ep,
                        actions=acts,
                        hfov_deg=hfov,
                        pitch_deg=pitch,
                        num_views=args.num_views,
                    )
                    if res is None:
                        last_err = f"ep {ep.episode_id}: insufficient valid frames"
                        continue
                    rgb_arr, depth_arr, K_arr, c2w_arr, grav_arr, sel_steps = res
                    do_neg = clip_idx in (0, 1)  # Verify both 90-deg level and pitched non-90-deg
                    geom_stats = verify_clip_geometry(
                        rgb=rgb_arr,
                        depth_m=depth_arr,
                        K=K_arr,
                        c2w=c2w_arr,
                        gravity_cam=grav_arr,
                        hfov_deg=hfov,
                        run_negative_convention_check=do_neg,
                    )
                    if do_neg and "negative_convention_check" in geom_stats:
                        neg_check_record = {
                            "clip_idx": clip_idx,
                            "scene_id": scene,
                            "episode_id": str(ep.episode_id),
                            "hfov_deg": hfov,
                            "pitch_deg": pitch,
                            "positive_reproj_z_med_err_m": geom_stats["reproj_z_med_err_m"],
                            "positive_inlier_5cm_frac": geom_stats["reproj_inlier_5cm_frac"],
                            **geom_stats.pop("negative_convention_check"),
                        }

                    clip_name = f"clip_{clip_idx:03d}_{scene}_ep{ep.episode_id}_fov{int(round(hfov))}.npz"
                    clip_path = clips_dir / clip_name
                    np.savez_compressed(
                        clip_path,
                        rgb=rgb_arr,
                        depth_m=depth_arr,
                        K=K_arr,
                        c2w=c2w_arr,
                        gravity_cam=grav_arr,
                        hfov_deg=np.float32(hfov),
                        pitch_deg=np.float32(pitch),
                        scene_id=np.asarray(scene),
                        episode_id=np.asarray(str(ep.episode_id)),
                        selected_steps=np.asarray(sel_steps, dtype=np.int32),
                        coord_convention=np.asarray("opencv_c2w_zup_world_v1"),
                    )
                    used_ep_ids.add(str(ep.episode_id))
                    used_scenes.add(scene)
                    row = {
                        "clip_idx": clip_idx,
                        "clip_relpath": f"clips/{clip_name}",
                        "clip_bytes": int(clip_path.stat().st_size),
                        "scene_id": scene,
                        "episode_id": str(ep.episode_id),
                        "num_views": int(args.num_views),
                        "resolution": int(args.resolution),
                        "hfov_deg": hfov,
                        "pitch_deg": pitch,
                        "traj_total_steps": int(len(acts)),
                        "selected_steps": sel_steps,
                        "coord_convention": "opencv_c2w_zup_world_v1",
                        **geom_stats,
                    }
                    manifest_rows.append(row)
                    rendered_ok = True
                    break
                except Exception as exc:
                    last_err = f"ep {ep.episode_id}: {exc}"
                    continue

            if not rendered_ok:
                raise RuntimeError(
                    f"Failed to render clip {clip_idx} (scene={scene}, fov={hfov}, pitch={pitch}): {last_err}"
                )

            if (clip_idx + 1) % 10 == 0 or (clip_idx + 1) == len(plan):
                dt = time.monotonic() - t0
                print(
                    f"[Render] {clip_idx + 1:3d}/{len(plan)} clips | last={scene} fov={hfov:.0f} pitch={pitch:+.0f} | "
                    f"med_d={manifest_rows[-1]['median_depth_m']:.2f}m path={manifest_rows[-1]['path_len_m']:.2f}m "
                    f"reproj_z={manifest_rows[-1]['reproj_z_med_err_m']*1000:.2f}mm "
                    f"inlier5cm={manifest_rows[-1]['reproj_inlier_5cm_frac']*100:.1f}% | {dt:.1f}s",
                    flush=True,
                )
    finally:
        renderer.close()

    # Final post-render leak re-assertion on rendered scene/episode sets
    assert used_scenes.issubset(set(train_scenes)), "Rendered scene outside train_10pct_s0!"
    assert used_ep_ids.issubset(set(train_ep_ids)), "Rendered episode outside train_10pct_s0!"
    assert len(used_ep_ids) == len(manifest_rows), "Duplicate episode IDs rendered!"
    if args.limit == 0:
        assert len(manifest_rows) == 120
        assert len(used_scenes) == 61

    # Write manifest.jsonl
    manifest_jsonl_path = args.out_dir / "manifest.jsonl"
    with manifest_jsonl_path.open("w", encoding="utf-8") as f:
        for r in manifest_rows:
            f.write(json.dumps(r) + "\n")

    # Aggregate summary.json
    from collections import Counter

    fov_counts = Counter(int(round(r["hfov_deg"])) for r in manifest_rows)
    pitch_counts = Counter(round(float(r["pitch_deg"]), 1) for r in manifest_rows)
    total_bytes = sum(r["clip_bytes"] for r in manifest_rows)
    wall_s = round(time.monotonic() - t0, 2)

    def _agg(key: str) -> Dict[str, float]:
        vals = np.asarray([float(r[key]) for r in manifest_rows], dtype=np.float64)
        return {
            "min": round(float(vals.min()), 6),
            "median": round(float(np.median(vals)), 6),
            "mean": round(float(vals.mean()), 6),
            "p95": round(float(np.percentile(vals, 95)), 6),
            "max": round(float(vals.max()), 6),
        }

    summary = {
        "schema": "habitat_multifov_train_summary_v1",
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "wall_seconds": wall_s,
        "coord_convention": {
            "name": "opencv_c2w_zup_world_v1",
            "camera_axes": "+X right, +Y down, +Z forward (OpenCV pinhole)",
            "world_axes": "+Z up right-handed (T_zup_from_hab @ p_hab)",
            "c2w_definition": "p_world = c2w[:3,:3] @ p_cam + c2w[:3,3]",
            "gravity_cam_definition": "normalized(c2w[:3,:3].T @ [0, 0, 1]) == [0, -1, 0] for level camera",
            "pixel_grid_convention": "pixel centers (u+0.5, v+0.5), cx=W/2, cy=H/2, fx=fy=W/(2*tan(hfov/2))",
            "matches_k1_loader": "spatial_v2/data_k1_local.py & spatial_v2/train_stage1b_geom.py",
        },
        "npz_arrays": {
            "rgb": f"uint8 [{args.num_views}, {args.resolution}, {args.resolution}, 3]",
            "depth_m": f"float16 [{args.num_views}, {args.resolution}, {args.resolution}]",
            "K": f"float32 [{args.num_views}, 3, 3]",
            "c2w": f"float32 [{args.num_views}, 4, 4]",
            "gravity_cam": f"float32 [{args.num_views}, 3]",
            "hfov_deg": "float32 scalar",
            "pitch_deg": "float32 scalar",
            "scene_id": "unicode scalar",
            "episode_id": "unicode scalar",
        },
        "counts": {
            "num_clips": len(manifest_rows),
            "num_frames": len(manifest_rows) * int(args.num_views),
            "num_unique_scenes": len(used_scenes),
            "num_unique_episodes": len(used_ep_ids),
            "hfov_deg_histogram": {str(k): int(v) for k, v in sorted(fov_counts.items())},
            "pitch_deg_histogram": {str(k): int(v) for k, v in sorted(pitch_counts.items())},
            "total_disk_mb": round(total_bytes / (1024.0 * 1024.0), 2),
        },
        "leak_audit_path": str(leak_audit_path),
        "leak_audit_sha256": sha256_file(leak_audit_path),
        "manifest_jsonl_path": str(manifest_jsonl_path),
        "manifest_jsonl_sha256": sha256_file(manifest_jsonl_path),
        "verification_aggregates": {
            "median_depth_m": _agg("median_depth_m"),
            "min_view_valid_depth_frac": _agg("min_view_valid_depth_frac"),
            "max_det_err": _agg("max_det_err"),
            "max_orth_err": _agg("max_orth_err"),
            "max_grav_err": _agg("max_grav_err"),
            "path_len_m": _agg("path_len_m"),
            "net_disp_m": _agg("net_disp_m"),
            "total_rot_deg": _agg("total_rot_deg"),
            "reproj_z_med_err_m": _agg("reproj_z_med_err_m"),
            "reproj_z_p75_err_m": _agg("reproj_z_p75_err_m"),
            "reproj_inlier_5cm_frac": _agg("reproj_inlier_5cm_frac"),
            "reproj_rgb_mae": _agg("reproj_rgb_mae"),
        },
        "negative_convention_check": neg_check_record,
        "all_verification_assertions_passed": True,
    }
    summary_path = args.out_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(
        f"[DONE] Rendered {len(manifest_rows)} clips ({len(manifest_rows)*args.num_views} frames) across "
        f"{len(used_scenes)} train scenes in {wall_s:.1f}s | {summary['counts']['total_disk_mb']:.1f} MB | "
        f"median reproj_z={summary['verification_aggregates']['reproj_z_med_err_m']['median']*1000:.2f} mm | "
        f"median 5cm inliers={summary['verification_aggregates']['reproj_inlier_5cm_frac']['median']*100:.1f}%",
        flush=True,
    )


if __name__ == "__main__":
    main()
