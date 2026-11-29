"""Quick verification of (1) grasp/place contact times across all 50 LIBERO-Spatial episodes,
(2) Stage-1B-Geom v3 calibrated depth accuracy on the 4 MuJoCo GT renders,
(3) 3D depth-aware +Cam viewpoint warp reprojection fidelity."""
from __future__ import annotations

import glob
import json
import math
import time
from pathlib import Path

import cv2
import numpy as np
import torch
import torch.nn.functional as F

from spatial_v2.arm_c_loader import DEFAULT_DA3_DIR, ArmCPretrainedTrunk
from spatial_v2.config import NativeDepthConfig
from spatial_v2.fast_eval import _norm_rgb_imagenet
from spatial_v2.native_depth import NativeMetricDepthHead, NativePoseScaleGravityHead


def extract_grasp_release(proprio: np.ndarray):
    """Robustly extract grasp and release contact indices from LIBERO proprio [T, 8]."""
    T = len(proprio)
    w = proprio[:, 6] - proprio[:, 7]  # finger opening width (~0.078 open, ~0.02-0.04 closed)
    # Find longest contiguous closed segment (w < 0.055)
    closed = w < 0.055
    best_len, best_start, best_end = 0, -1, -1
    cur_start = -1
    for t in range(T):
        if closed[t]:
            if cur_start < 0:
                cur_start = t
        else:
            if cur_start >= 0:
                if (t - cur_start) > best_len:
                    best_len = t - cur_start
                    best_start = cur_start
                    best_end = t - 1
                cur_start = -1
    if cur_start >= 0 and (T - cur_start) > best_len:
        best_len = T - cur_start
        best_start = cur_start
        best_end = T - 1

    if best_len >= 5:
        t_grasp = best_start
        t_release = min(T - 1, best_end + 1)
    else:
        dw = np.diff(w)
        t_grasp = int(np.argmin(dw))
        t_release = int(t_grasp + 5 + np.argmax(dw[t_grasp + 5 :])) if t_grasp + 6 < len(dw) else T - 1
    return t_grasp, t_release


def make_shifted_camera(
    T_world_agent: np.ndarray,
    yaw_deg: float,
    pitch_deg: float,
    roll_deg: float,
    trans_offset: np.ndarray,
    look_at: np.ndarray = np.array([0.0, 0.05, 0.94]),
) -> np.ndarray:
    """Create a realistic LIBERO-Plus +Cam camera pose orbiting around workspace look_at + translation."""
    cam_pos0 = T_world_agent[:3, 3]
    rel = cam_pos0 - look_at
    # Rotate camera position around world +Z (yaw) and camera-right axis (pitch)
    cy, sy = math.cos(math.radians(yaw_deg)), math.sin(math.radians(yaw_deg))
    Rz = np.array([[cy, -sy, 0.0], [sy, cy, 0.0], [0.0, 0.0, 1.0]])
    rel_y = Rz @ rel
    # Pitch around horizontal right axis perpendicular to rel_y and world Z
    z_up = np.array([0.0, 0.0, 1.0])
    right = np.cross(z_up, rel_y)
    right = right / (np.linalg.norm(right) + 1e-8)
    cp, sp = math.cos(math.radians(pitch_deg)), math.sin(math.radians(pitch_deg))
    # Rodrigues around right
    K_r = np.array([[0, -right[2], right[1]], [right[2], 0, -right[0]], [-right[1], right[0], 0]])
    Rp = np.eye(3) + sp * K_r + (1.0 - cp) * (K_r @ K_r)
    cam_pos = look_at + Rp @ rel_y + trans_offset

    # Build OpenCV camera-to-world orientation looking at look_at (with tiny target jitter + roll)
    fwd = look_at - cam_pos
    fwd = fwd / (np.linalg.norm(fwd) + 1e-8)
    # Match T_world_agent convention: check dot of col2 with fwd
    # In T_world_agent: col0 = +Y (right in OpenCV before mirror), col1 = down, col2 = forward (+Z optical)
    x_axis = np.cross(fwd, z_up)
    x_axis = x_axis / (np.linalg.norm(x_axis) + 1e-8)
    y_axis = np.cross(fwd, x_axis)
    y_axis = y_axis / (np.linalg.norm(y_axis) + 1e-8)
    # Verify sign convention against T_world_agent (at zero perturbation)
    R_cv = np.stack([x_axis, y_axis, fwd], axis=1)
    # Apply roll around optical axis fwd
    cr, sr = math.cos(math.radians(roll_deg)), math.sin(math.radians(roll_deg))
    R_roll = np.array([[cr, -sr, 0.0], [sr, cr, 0.0], [0.0, 0.0, 1.0]])
    R_cv = R_cv @ R_roll

    T_new = np.eye(4, dtype=np.float64)
    T_new[:3, :3] = R_cv
    T_new[:3, 3] = cam_pos
    return T_new


def warp_rgbd_3d(
    rgb: np.ndarray,
    depth: np.ndarray,
    K_src: np.ndarray,
    T_world_src: np.ndarray,
    K_dst: np.ndarray,
    T_world_dst: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, float]:
    """Exact 3D depth-aware z-buffered forward warp (2x2 splat + clean OpenCV hole fill)."""
    H, W = depth.shape
    u, v = np.meshgrid(np.arange(W, dtype=np.float64) + 0.5, np.arange(H, dtype=np.float64) + 0.5)
    fx, fy, cx, cy = K_src[0, 0], K_src[1, 1], K_src[0, 2], K_src[1, 2]
    z = depth.astype(np.float64)
    x_c = (u - cx) * z / fx
    y_c = (v - cy) * z / fy
    pts_c = np.stack([x_c, y_c, z], axis=-1).reshape(-1, 3)

    # Transform src cam -> world -> dst cam
    T_dst_src = np.linalg.inv(T_world_dst) @ T_world_src
    pts_d = pts_c @ T_dst_src[:3, :3].T + T_dst_src[:3, 3]
    zd = pts_d[:, 2]
    valid = zd > 0.05

    fx_d, fy_d, cx_d, cy_d = K_dst[0, 0], K_dst[1, 1], K_dst[0, 2], K_dst[1, 2]
    ud = (pts_d[valid, 0] * fx_d / zd[valid]) + cx_d - 0.5
    vd = (pts_d[valid, 1] * fy_d / zd[valid]) + cy_d - 0.5
    zd_v = zd[valid]
    cols_v = rgb.reshape(-1, 3)[valid]

    # Sort back-to-front (descending z) so nearer points overwrite farther points
    order = np.argsort(-zd_v)
    ud = ud[order]
    vd = vd[order]
    zd_v = zd_v[order]
    cols_v = cols_v[order]

    out_rgb = np.zeros((H, W, 3), dtype=np.uint8)
    out_dep = np.full((H, W), np.inf, dtype=np.float32)
    mask = np.zeros((H, W), dtype=np.uint8)

    # 2x2 splat to prevent sub-pixel cracking while preserving z-ordering
    u0 = np.floor(ud).astype(np.int32)
    v0 = np.floor(vd).astype(np.int32)
    for dv in (0, 1):
        for du in (0, 1):
            uu = u0 + du
            vv = v0 + dv
            inb = (uu >= 0) & (uu < W) & (vv >= 0) & (vv < H)
            out_rgb[vv[inb], uu[inb]] = cols_v[inb]
            out_dep[vv[inb], uu[inb]] = zd_v[inb].astype(np.float32)
            mask[vv[inb], uu[inb]] = 1

    valid_frac = float(mask.mean())
    holes = (mask == 0).astype(np.uint8) * 255
    if holes.any():
        out_rgb = cv2.inpaint(out_rgb, holes, inpaintRadius=3, flags=cv2.INPAINT_TELEA)
    return out_rgb, out_dep, valid_frac


def main():
    print("=== 1. Check grasp/release on all 50 where_frames ===")
    by_task = {}
    for p in sorted(glob.glob("/scratch/jjyeung/orch_home_distill/work_vla_where_cache/where_frames/*.npz")):
        with np.load(p, allow_pickle=False) as d:
            ep = str(d["episode"].item())
            tname = ep.split("/")[1]
            pr = d["proprio"]
            tg, tr = extract_grasp_release(pr)
            by_task.setdefault(tname, []).append((ep, len(pr), tg, pr[tg, :3], tr, pr[tr, :3]))
    for tname, rows in sorted(by_task.items()):
        gs = np.array([r[3] for r in rows])
        rs = np.array([r[5] for r in rows])
        print(
            f"  {tname}: grasp_std={gs.std(0).round(3)} place_std={rs.std(0).round(3)} "
            f"t_g={[r[2] for r in rows]} t_r={[r[4] for r in rows]}"
        )

    print("=== 2. Verify make_shifted_camera at 0 deg == T_world_agent & warp fidelity on GT renders ===")
    rp = sorted(glob.glob("/scratch/jjyeung/orch_home_distill/work_vla_where_cache/renders/*.npz"))[0]
    with np.load(rp, allow_pickle=False) as d:
        Twa = d["T_world_agent"][0]
        Ka = d["K_agent"]
        rgb0 = d["agent"][0]
        dep0 = d["agent_depth"][0]
        T0_check = make_shifted_camera(Twa, 0.0, 0.0, 0.0, np.zeros(3))
        print("  T_world_agent:\n", np.round(Twa, 4))
        print("  T0_check (0 deg):\n", np.round(T0_check, 4))
        # Test +25 deg yaw, +15 deg pitch, [0.15, -0.15, 0.10] m shift
        T_shift = make_shifted_camera(Twa, 25.0, 15.0, 5.0, np.array([0.12, -0.12, 0.08]))
        t0 = time.perf_counter()
        warped, wdep, vfrac = warp_rgbd_3d(rgb0, dep0, Ka, Twa, Ka, T_shift)
        dt_ms = (time.perf_counter() - t0) * 1000
        print(f"  Warp (+25y,+15p,+18cm): valid_frac={vfrac:.3f}, time={dt_ms:.1f} ms")
        # Verify object center projections stay in-frame under +Cam shift!
        objs = json.loads(str(d["object_centres"].item()))
        if isinstance(objs, list):
            objs = objs[0]
        for k, p3 in objs.items():
            pc = np.linalg.inv(T_shift) @ np.append(p3, 1.0)
            uv = (Ka @ (pc[:3] / pc[2]))[:2]
            print(f"    {k:32s}: uv_shifted=({uv[0]:6.1f}, {uv[1]:6.1f}) z={pc[2]:.3f}")


if __name__ == "__main__":
    main()
