#!/usr/bin/env python3
"""LIBERO-Spatial Stage-4 VLA Dataset with Offline Proprio Contact Targets & Paired +Cam Views.

100% Single-Checkpoint Differentiable Data Contract:
  - ZERO ground-truth object poses or camera extrinsics are read or required!
  - Offline robot-base contact targets `(p_target_gt, p_ref_gt)` and causal `gripper_vel` are
    extracted strictly from demo `proprio` gripper open/close transitions (exact BS4 #1 recipe).
  - Supports ALL existing local & Orchard LIBERO demo formats:
      1. `where_frames` NPZ directory (`work_vla_where_cache/where_frames/*.npz`, 50 `d5_s0` eps).
      2. Standard LIBERO HDF5 demos (`*_demo.hdf5`, supports `d1`/`d2`/`d5` demos/task or subset JSON).
      3. LeRobot parquet + mp4 (`IPEC-COMMUNITY/libero_spatial_no_noops_1.0.0_lerobot`, exact
         `orchard_kit` `d1_s0`/`d2_s0`/`d5_s0` episode subset JSONs).
      4. Fast zero-disk synthetic dataset (`SyntheticLiberoContactDataset`) for CPU/GPU smoke & FSDP2 tests.
  - Emits matched paired views `(rgb_clean, rgb_camaug)` with photometric + projective geometric
    camera-viewpoint perturbation applied strictly to the external `agentview` (view 1) while keeping
    the wrist camera (view 0) anchored to the gripper, for `paired_dist_out` consistency loss
    (`lambda_pair=0.35`, `lambda_contact=0.50`).
"""
from __future__ import annotations

import glob
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn.functional as F
from torch.utils.data import Dataset

# Exact normalization & scaling conventions matching BS4 #1 and orchard_kit (`arm_testL.yaml`)
DEFAULT_POS_SCALE_M = 0.015
DEFAULT_ROT_SCALE_RAD = 0.15
DEFAULT_GRIP_CLOSE_THRESH = 0.055
DEFAULT_CHUNK_SIZE = 8
DEFAULT_ACTION_DIM = 7
DEFAULT_PROPRIO_DIM = 8

IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)
QWEN_MEAN = (0.5, 0.5, 0.5)
QWEN_STD = (0.5, 0.5, 0.5)

LIBERO_SPATIAL_INSTRUCTIONS: Tuple[str, ...] = (
    "pick up the black bowl between the plate and the ramekin and place it on the plate",
    "pick up the black bowl next to the ramekin and place it on the plate",
    "pick up the black bowl from table center and place it on the plate",
    "pick up the black bowl on the cookie box and place it on the plate",
    "pick up the black bowl in the top drawer of the wooden cabinet and place it on the plate",
    "pick up the black bowl on the ramekin and place it on the plate",
    "pick up the black bowl next to the cookie box and place it on the plate",
    "pick up the black bowl on the stove and place it on the plate",
    "pick up the black bowl next to the plate and place it on the plate",
    "pick up the black bowl on the wooden cabinet and place it on the plate",
)

# Default read-only local/Orchard paths (never hard-required when overridden or --synthetic-data)
DEFAULT_LOCAL_WHERE_FRAMES = Path("/scratch/jjyeung/orch_home_distill/work_vla_where_cache/where_frames")
DEFAULT_LOCAL_SUBSETS_DIR = Path("/scratch/jjyeung/preserved_20261128/b15_vla/work/orchard_kit/kit/subsets")


# ---------------------------------------------------------------------------
# Exact SO(3) Kinematics & Offline Proprio Contact-Target Extractor
# ---------------------------------------------------------------------------


def axis_angle_to_rotmat(aa: np.ndarray) -> np.ndarray:
    """Rodrigues map from 3-D axis-angle vector -> 3x3 rotation matrix (fp64)."""
    aa = np.asarray(aa, dtype=np.float64)
    theta = float(np.linalg.norm(aa))
    if theta < 1e-8:
        return np.eye(3, dtype=np.float64)
    k = aa / theta
    K = np.array(
        [[0.0, -k[2], k[1]], [k[2], 0.0, -k[0]], [-k[1], k[0], 0.0]],
        dtype=np.float64,
    )
    return np.eye(3, dtype=np.float64) + math.sin(theta) * K + (1.0 - math.cos(theta)) * (K @ K)


def rotmat_to_axis_angle(R: np.ndarray) -> np.ndarray:
    """Logarithm map from 3x3 SO(3) rotation matrix -> 3-D axis-angle vector (fp64)."""
    R = np.asarray(R, dtype=np.float64)
    tr = float(np.trace(R))
    cos_t = float(np.clip((tr - 1.0) * 0.5, -1.0, 1.0))
    theta = math.acos(cos_t)
    if theta < 1e-7:
        return 0.5 * np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]], dtype=np.float64)
    s = 2.0 * math.sin(theta)
    if abs(s) < 1e-6:
        w, v = np.linalg.eigh(R)
        axis = v[:, int(np.argmax(w.real))].real
        return axis * theta
    axis = np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]], dtype=np.float64) / s
    return axis * theta


def quat_xyzw_to_axis_angle(q: np.ndarray) -> np.ndarray:
    """Exact robosuite/LIBERO `quat2axisangle` matching `orchard_kit/kit/vl_eval.py`."""
    q = np.asarray(q, dtype=np.float64)
    w = float(np.clip(q[3], -1.0, 1.0))
    den = math.sqrt(max(0.0, 1.0 - w * w))
    if math.isclose(den, 0.0, abs_tol=1e-12):
        return np.zeros(3, dtype=np.float64)
    return q[:3] * (2.0 * math.acos(w) / den)


@dataclass
class OfflineContactTrajectory:
    """Offline training-only contact points derived strictly from demo `proprio` gripper transitions."""

    t_grasp: int
    t_release: int
    p_grasp_base: np.ndarray    # [3] float32 robot-base grasp contact position
    p_place_base: np.ndarray    # [3] float32 robot-base placement contact position
    p_target_gt: np.ndarray     # [T, 3] float32 active phase target (grasp -> place)
    p_ref_gt: np.ndarray        # [T, 3] float32 reference object (place -> grasp)
    phase: np.ndarray           # [T] int64 (0 = pre-grasp/approach, 1 = transport/place)
    gripper_vel: np.ndarray     # [T, 3] float32 causal finite-difference EEF velocity (scaled)


def extract_grasp_release_indices(
    proprio: np.ndarray,
    close_thresh: float = DEFAULT_GRIP_CLOSE_THRESH,
    min_closed_len: int = 5,
) -> Tuple[int, int]:
    """Identify grasp and release timesteps strictly from LIBERO `proprio [T, 8]` gripper width.

    In LIBERO/Panda proprioception, `width = proprio[:, 6] - proprio[:, 7]` (~0.078 m open,
    ~0.02–0.04 m closed around a bowl). Finds the longest contiguous closed segment; falls back
    cleanly to sharpest closing/opening derivatives on very short trajectories.
    """
    pr = np.asarray(proprio, dtype=np.float64)
    T = int(pr.shape[0])
    if T <= 2:
        return 0, max(0, T - 1)
    w = pr[:, 6] - pr[:, 7]
    closed = w < float(close_thresh)
    best_len, best_start, best_end = 0, -1, -1
    cur_start = -1
    for t in range(T):
        if closed[t]:
            if cur_start < 0:
                cur_start = t
        else:
            if cur_start >= 0:
                seg_len = t - cur_start
                if seg_len > best_len:
                    best_len, best_start, best_end = seg_len, cur_start, t - 1
                cur_start = -1
    if cur_start >= 0 and (T - cur_start) > best_len:
        best_len, best_start, best_end = T - cur_start, cur_start, T - 1

    if best_len >= min_closed_len:
        return int(best_start), int(min(T - 1, best_end + 1))

    dw = np.diff(w)
    t_g = int(np.argmin(dw))
    if t_g + 2 < len(dw):
        t_r = int(t_g + 2 + np.argmax(dw[t_g + 2 :]))
    else:
        t_r = T - 1
    return t_g, min(T - 1, max(t_g, t_r))


def extract_offline_contact_targets(
    proprio: np.ndarray,
    pos_scale_m: float = DEFAULT_POS_SCALE_M,
    close_thresh: float = DEFAULT_GRIP_CLOSE_THRESH,
) -> OfflineContactTrajectory:
    """Derive robot-base `(p_target_gt, p_ref_gt, phase, gripper_vel)` purely from demo `proprio`.

    Zero ground-truth object poses or camera extrinsics are ever touched.
    """
    pr = np.asarray(proprio, dtype=np.float64)
    T = int(pr.shape[0])
    t_grasp, t_release = extract_grasp_release_indices(pr, close_thresh=close_thresh)
    p_grasp = pr[t_grasp, :3].astype(np.float32)
    p_place = pr[t_release, :3].astype(np.float32)

    p_target = np.empty((T, 3), dtype=np.float32)
    p_ref = np.empty((T, 3), dtype=np.float32)
    phase = np.zeros((T,), dtype=np.int64)
    gripper_vel = np.zeros((T, 3), dtype=np.float32)

    for t in range(T):
        if t <= t_grasp:
            p_target[t] = p_grasp
            p_ref[t] = p_place
            phase[t] = 0
        else:
            p_target[t] = p_place
            p_ref[t] = p_grasp
            phase[t] = 1
        if t > 0:
            gripper_vel[t] = ((pr[t, :3] - pr[t - 1, :3]) / float(pos_scale_m)).astype(np.float32)

    return OfflineContactTrajectory(
        t_grasp=t_grasp,
        t_release=t_release,
        p_grasp_base=p_grasp,
        p_place_base=p_place,
        p_target_gt=p_target,
        p_ref_gt=p_ref,
        phase=phase,
        gripper_vel=gripper_vel,
    )


def extract_kinematic_action_chunk(
    proprio: np.ndarray,
    t: int,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    pos_scale_m: float = DEFAULT_POS_SCALE_M,
    rot_scale_rad: float = DEFAULT_ROT_SCALE_RAD,
    close_thresh: float = DEFAULT_GRIP_CLOSE_THRESH,
) -> np.ndarray:
    """Compute 8-step robot-base OSC_POSE delta action chunk `[chunk_size, 7]` from `proprio`."""
    pr = np.asarray(proprio, dtype=np.float64)
    T = int(pr.shape[0])
    w = pr[:, 6] - pr[:, 7]
    chunk = np.zeros((chunk_size, 7), dtype=np.float32)
    for k in range(chunk_size):
        t0 = min(t + k, max(0, T - 2))
        t1 = min(t0 + 1, T - 1)
        dp = (pr[t1, :3] - pr[t0, :3]) / float(pos_scale_m)
        R0 = axis_angle_to_rotmat(pr[t0, 3:6])
        R1 = axis_angle_to_rotmat(pr[t1, 3:6])
        drot = rotmat_to_axis_angle(R1 @ R0.T) / float(rot_scale_rad)
        closing = (w[t1] < float(close_thresh)) or ((w[t1] - w[t0]) < -0.0025)
        chunk[k, :3] = np.clip(dp, -1.5, 1.5)
        chunk[k, 3:6] = np.clip(drot, -1.5, 1.5)
        chunk[k, 6] = 1.0 if closing else -1.0
    return chunk


def slice_raw_action_chunk(actions: np.ndarray, t: int, chunk_size: int = DEFAULT_CHUNK_SIZE) -> np.ndarray:
    """Slice `[chunk_size, 7]` from recorded demo actions, padding past episode end with final action."""
    act = np.asarray(actions, dtype=np.float32)
    T = int(act.shape[0])
    out = np.zeros((chunk_size, act.shape[-1]), dtype=np.float32)
    for k in range(chunk_size):
        idx = min(t + k, T - 1)
        out[k] = act[idx]
    return out


# ---------------------------------------------------------------------------
# Action & Proprio Normalization (Exact `orchard_kit` `minmax_subset_v1` Contract)
# ---------------------------------------------------------------------------


@dataclass
class ActionNormStats:
    """Min-max normalization for dims 0..5 + unnormalized gripper (`g = 1 - 2 a6` or `±1`)."""

    kind: str = "minmax_subset_v1"
    min_vals: Tuple[float, ...] = (-1.0, -1.0, -1.0, -1.0, -1.0, -1.0)
    max_vals: Tuple[float, ...] = (1.0, 1.0, 1.0, 1.0, 1.0, 1.0)
    gripper_convention: str = "pm1"  # "pm1" (-1 open / +1 close) or "lerobot_01" (1 open / 0 close -> g=1-2a6)
    count: int = 0
    data_mix: str = "libero_spatial"

    @classmethod
    def fit(cls, actions: np.ndarray, data_mix: str = "libero_spatial", gripper_convention: str = "pm1") -> "ActionNormStats":
        arr = np.asarray(actions, dtype=np.float64).reshape(-1, actions.shape[-1])
        lo = np.min(arr[:, :6], axis=0)
        hi = np.max(arr[:, :6], axis=0)
        # Guard against zero-span dimensions
        span = np.where((hi - lo) < 1e-6, 1.0, hi - lo)
        hi = np.where((hi - lo) < 1e-6, lo + span, hi)
        return cls(
            kind="minmax_subset_v1",
            min_vals=tuple(float(x) for x in lo.tolist()),
            max_vals=tuple(float(x) for x in hi.tolist()),
            gripper_convention=gripper_convention,
            count=int(arr.shape[0]),
            data_mix=data_mix,
        )

    @classmethod
    def identity(cls, gripper_convention: str = "pm1") -> "ActionNormStats":
        return cls(
            kind="identity_v1",
            min_vals=(-1.0,) * 6,
            max_vals=(1.0,) * 6,
            gripper_convention=gripper_convention,
            count=0,
            data_mix="identity",
        )

    def normalize(self, act: np.ndarray) -> np.ndarray:
        """Map raw demo action `[..., 7]` -> `[-1, 1]` on dims 0..5, gripper in `[-1, +1]`."""
        out = np.asarray(act, dtype=np.float32).copy()
        if self.kind != "identity_v1":
            lo = np.asarray(self.min_vals, dtype=np.float32)
            hi = np.asarray(self.max_vals, dtype=np.float32)
            denom = np.maximum(hi - lo, 1e-6)
            out[..., :6] = 2.0 * (out[..., :6] - lo) / denom - 1.0
        if self.gripper_convention == "lerobot_01":
            # Exact orchard_kit formula: LeRobot a6 in {0 (close), 1 (open)} -> env grip = 1 - 2*a6 in {+1, -1}
            out[..., 6] = 1.0 - 2.0 * out[..., 6]
        return out

    def unnormalize_for_env(self, pred: np.ndarray) -> np.ndarray:
        """Map predicted policy action `[..., 7]` back to LIBERO env action (`dp, drot, grip in {-1, +1}`)."""
        out = np.asarray(pred, dtype=np.float32).copy()
        if self.kind != "identity_v1":
            lo = np.asarray(self.min_vals, dtype=np.float32)
            hi = np.asarray(self.max_vals, dtype=np.float32)
            out[..., :6] = 0.5 * (out[..., :6] + 1.0) * (hi - lo) + lo
        # Binary LIBERO env gripper command: +1 = close, -1 = open
        out[..., 6] = np.where(out[..., 6] >= 0.0, 1.0, -1.0)
        return out

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "min": list(self.min_vals),
            "max": list(self.max_vals),
            "count": int(self.count),
            "data_mix": self.data_mix,
            "gripper_convention": self.gripper_convention,
            "gripper": "g = 1 - 2 a6, not normalised" if self.gripper_convention == "lerobot_01" else "pm1 (+1 close, -1 open)",
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ActionNormStats":
        g_conv = d.get("gripper_convention")
        if g_conv is None:
            g_conv = "lerobot_01" if "1 - 2" in str(d.get("gripper", "")) else "pm1"
        return cls(
            kind=str(d.get("kind", "minmax_subset_v1")),
            min_vals=tuple(float(x) for x in d["min"]),
            max_vals=tuple(float(x) for x in d["max"]),
            gripper_convention=str(g_conv),
            count=int(d.get("count", 0)),
            data_mix=str(d.get("data_mix", "libero_spatial")),
        )


# ---------------------------------------------------------------------------
# Pure-PyTorch Paired Camera Augmentation (Geometric Homography + Photometric)
# ---------------------------------------------------------------------------


def apply_projective_cam_augment(
    img_chw_unit: torch.Tensor,
    rng: np.random.Generator,
    max_yaw_deg: float = 18.0,
    max_pitch_deg: float = 12.0,
    max_roll_deg: float = 7.0,
    max_shift_frac: float = 0.12,
    zoom_range: Tuple[float, float] = (0.86, 1.14),
    photometric: bool = True,
) -> torch.Tensor:
    """Apply pure-PyTorch projective 3D camera-viewpoint warp + photometric jitter to `[3, H, W]` in `[0, 1]`.

    Simulates unseen external `agentview` viewpoint shifts (`+Cam`) cleanly without OpenCV or GT depth:
      - Samples a 3D camera rotation `R(yaw, pitch, roll)` around normalized optical rays `f_norm = 1.2`
        plus 2D translation/zoom -> exact projective homography `H = K R K^{-1}` evaluated via
        `F.grid_sample(..., padding_mode="border")`!
      - Applies mild brightness/contrast/gamma/saturation jitter when `photometric=True`.
    """
    assert img_chw_unit.ndim == 3 and img_chw_unit.shape[0] == 3
    _, h, w = img_chw_unit.shape
    device = img_chw_unit.device

    # Sample projective rotation (avoid near-zero shifts so paired views carry real parallax/shift!)
    yaw_sign = -1.0 if float(rng.random()) < 0.5 else 1.0
    yaw = math.radians(yaw_sign * float(rng.uniform(0.35 * max_yaw_deg, max_yaw_deg)))
    pitch = math.radians(float(rng.uniform(-max_pitch_deg, max_pitch_deg)))
    roll = math.radians(float(rng.uniform(-max_roll_deg, max_roll_deg)))
    zoom = float(rng.uniform(zoom_range[0], zoom_range[1]))
    tx = float(rng.uniform(-max_shift_frac, max_shift_frac))
    ty = float(rng.uniform(-max_shift_frac, max_shift_frac))

    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cr, sr = math.cos(roll), math.sin(roll)

    Ry = np.array([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]], dtype=np.float32)
    Rx = np.array([[1.0, 0.0, 0.0], [0.0, cp, -sp], [0.0, sp, cp]], dtype=np.float32)
    Rz = np.array([[cr, -sr, 0.0], [sr, cr, 0.0], [0.0, 0.0, 1.0]], dtype=np.float32)
    R = Rz @ Rx @ Ry

    # Normalized intrinsics (f_norm = 2 * 309 / 256 ~ 2.41 in [-1, 1] NDC coordinates)
    f_ndc = 2.41
    K = np.array([[f_ndc, 0.0, 0.0], [0.0, f_ndc, 0.0], [0.0, 0.0, 1.0]], dtype=np.float32)
    K_inv = np.array([[1.0 / f_ndc, 0.0, 0.0], [0.0, 1.0 / f_ndc, 0.0], [0.0, 0.0, 1.0]], dtype=np.float32)
    S_t = np.array([[1.0 / zoom, 0.0, tx], [0.0, 1.0 / zoom, ty], [0.0, 0.0, 1.0]], dtype=np.float32)
    H_inv = S_t @ (K @ R.T @ K_inv)  # maps dst NDC -> src NDC

    ys = torch.linspace(-1.0, 1.0, h, device=device, dtype=torch.float32)
    xs = torch.linspace(-1.0, 1.0, w, device=device, dtype=torch.float32)
    gy, gx = torch.meshgrid(ys, xs, indexing="ij")
    ones = torch.ones_like(gx)
    hom = torch.stack([gx, gy, ones], dim=-1)  # [H, W, 3]
    H_t = torch.from_numpy(H_inv).to(device=device, dtype=torch.float32)
    src = torch.einsum("ij,hwj->hwi", H_t, hom)
    denom = src[..., 2:3].clamp(min=0.15)
    grid = (src[..., :2] / denom).unsqueeze(0)  # [1, H, W, 2]

    warped = F.grid_sample(
        img_chw_unit.float().unsqueeze(0),
        grid,
        mode="bilinear",
        padding_mode="border",
        align_corners=False,
    ).squeeze(0)

    if photometric:
        bright = float(rng.uniform(0.88, 1.12))
        contrast = float(rng.uniform(0.88, 1.12))
        gamma = float(rng.uniform(0.90, 1.10))
        mean_rgb = warped.mean(dim=(1, 2), keepdim=True)
        warped = ((warped - mean_rgb) * contrast + mean_rgb) * bright
        warped = warped.clamp(0.0, 1.0).pow(gamma)

    return warped.clamp(0.0, 1.0)


def preprocess_dual_views(
    wrist_u8: np.ndarray,
    agent_u8: np.ndarray,
    qwen_hw: Tuple[int, int],
    da3_hw: Tuple[int, int],
    unmirror_x: bool = True,
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Convert raw uint8 `(wrist, agent)` `[H, W, 3]` -> `(rgb_qwen [2,3,Hq,Wq], rgb_da3 [2,3,Hd,Wd])`.

    View ordering is fixed strictly as `[view 0 = wrist, view 1 = agent]`.
    When `unmirror_x=True` (LIBERO default), flips horizontally (`[:, ::-1]`) so images obey
    standard right-handed OpenCV `fx > 0` matching `Stage-1B-Geom`.
    """
    w_im = np.ascontiguousarray(wrist_u8[:, ::-1]) if unmirror_x else np.ascontiguousarray(wrist_u8)
    a_im = np.ascontiguousarray(agent_u8[:, ::-1]) if unmirror_x else np.ascontiguousarray(agent_u8)
    pair_u = torch.from_numpy(np.stack([w_im, a_im], axis=0)).permute(0, 3, 1, 2).float() / 255.0
    return normalize_unit_views_to_qwen_da3(pair_u, qwen_hw=qwen_hw, da3_hw=da3_hw)


def normalize_unit_views_to_qwen_da3(
    pair_unit: torch.Tensor,  # [2, 3, H, W] in [0, 1]
    qwen_hw: Tuple[int, int],
    da3_hw: Tuple[int, int],
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Resize & normalize unit `[2, 3, H, W]` -> separate Qwen (`mean=0.5`) & DA3 (`ImageNet`) streams."""
    q_mean = torch.tensor(QWEN_MEAN, device=pair_unit.device, dtype=torch.float32).view(1, 3, 1, 1)
    q_std = torch.tensor(QWEN_STD, device=pair_unit.device, dtype=torch.float32).view(1, 3, 1, 1)
    d_mean = torch.tensor(IMAGENET_MEAN, device=pair_unit.device, dtype=torch.float32).view(1, 3, 1, 1)
    d_std = torch.tensor(IMAGENET_STD, device=pair_unit.device, dtype=torch.float32).view(1, 3, 1, 1)

    if tuple(pair_unit.shape[-2:]) == tuple(qwen_hw):
        q_u = pair_unit
    else:
        q_u = F.interpolate(pair_unit, size=qwen_hw, mode="bilinear", align_corners=False, antialias=True)

    if tuple(pair_unit.shape[-2:]) == tuple(da3_hw):
        d_u = pair_unit
    else:
        d_u = F.interpolate(pair_unit, size=da3_hw, mode="bilinear", align_corners=False, antialias=True)

    rgb_qwen = (q_u - q_mean) / q_std
    rgb_da3 = (d_u - d_mean) / d_std
    return rgb_qwen, rgb_da3


# ---------------------------------------------------------------------------
# Surrogate & HF Tokenizer Helper (Offline-Safe, Zero Network Calls)
# ---------------------------------------------------------------------------


def tokenize_instruction(
    instruction: str,
    seq_len: int,
    vocab_size: int,
    tokenizer: Optional[Any] = None,
    *,
    allow_surrogate: bool = False,
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Encode instruction into `(input_ids [L], attention_mask [L])` using HF tokenizer (or explicit test surrogate)."""
    prompt = f"Robot manipulation task: {instruction.strip()}"
    if tokenizer is not None:
        enc = tokenizer(
            prompt,
            truncation=True,
            max_length=seq_len,
            padding="max_length",
            return_tensors="pt",
        )
        ids = enc["input_ids"].squeeze(0).long()
        mask = enc["attention_mask"].squeeze(0).bool()
        if not bool(mask.any().item()):
            mask[0] = True
        return ids, mask

    if not allow_surrogate:
        raise ValueError(
            "Fail-closed tokenizer guard: tokenizer is None and allow_surrogate=False. "
            "Refusing to substitute surrogate hash token IDs! Supply a real offline HF tokenizer, "
            "or pass allow_surrogate=True strictly for tiny/unit tests."
        )

    # Deterministic surrogate tokenizer strictly for tiny CPU/GPU smoke tests
    words = prompt.lower().split()
    ids_list = [1]  # BOS
    for w in words[: max(1, seq_len - 1)]:
        h = 2166136261
        for ch in w.encode("utf-8"):
            h = ((h ^ ch) * 16777619) & 0xFFFFFFFF
        ids_list.append(2 + (h % max(vocab_size - 3, 1)))
    ids = torch.zeros((seq_len,), dtype=torch.long)
    mask = torch.zeros((seq_len,), dtype=torch.bool)
    n_tok = min(len(ids_list), seq_len)
    ids[:n_tok] = torch.tensor(ids_list[:n_tok], dtype=torch.long)
    mask[:n_tok] = True
    return ids, mask


# ---------------------------------------------------------------------------
# Episode Loaders (NPZ where_frames, LIBERO HDF5, LeRobot Parquet+MP4)
# ---------------------------------------------------------------------------


@dataclass
class LoadedEpisode:
    episode_id: str
    instruction: str
    agent_rgb: np.ndarray            # [T, H, W, 3] uint8
    wrist_rgb: np.ndarray            # [T, H, W, 3] uint8
    proprio: np.ndarray              # [T, 8] float32 (eef_xyz, eef_axis_angle, finger_l, finger_r)
    actions: Optional[np.ndarray]    # [T, 7] float32 raw demo actions (None -> kinematic from proprio)
    contacts: OfflineContactTrajectory
    unmirror_x: bool = True


def _load_subset_episode_ids(
    subset_spec: Optional[str | Path],
    *,
    allow_synthetic_subset: bool = False,
) -> Tuple[Optional[set[int]], Optional[int], Optional[Path]]:
    """Parse `subset_spec` (`d1_s0`, `d2_s0`, `d5_s0`, or JSON path) with fail-closed exact ID semantics.

    In real runs (`allow_synthetic_subset=False`), missing subset JSONs ALWAYS fail closed
    and NEVER silently degrade to taking the "first K" demos.
    """
    if subset_spec is None or str(subset_spec).strip() == "":
        return None, None, None
    s = str(subset_spec).strip()
    p = Path(s)
    checked = [str(p)]
    if not p.is_file():
        cand = DEFAULT_LOCAL_SUBSETS_DIR / f"{s}.json"
        checked.append(str(cand))
        if cand.is_file():
            p = cand
    if p.is_file():
        obj = json.loads(p.read_text(encoding="utf-8"))
        raw_eps = obj.get("episodes")
        if not isinstance(raw_eps, list) or len(raw_eps) == 0:
            raise ValueError(
                f"Fail-closed subset JSON error: {p} must define a non-empty integer list under 'episodes'."
            )
        eps = {int(x) for x in raw_eps}
        dpt = int(obj["demos_per_task"]) if "demos_per_task" in obj else None
        return eps, dpt, p

    if allow_synthetic_subset and s.startswith("d") and s[1:].split("_")[0].isdigit():
        k = int(s[1:].split("_")[0])
        if k > 0:
            return None, k, None

    raise FileNotFoundError(
        f"Fail-closed subset error: subset JSON for {subset_spec!r} not found (checked {checked}). "
        "Refusing to silently degrade to 'first-K' demos! Provide an existing subset JSON path, "
        "or pass allow_synthetic_subset=True strictly for tiny unit tests."
    )


def _extract_npz_episode_num(eid: str, stem: str) -> Optional[int]:
    if "/ep" in eid:
        tail = eid.split("/ep")[-1]
        if tail.isdigit():
            return int(tail)
    for token in (eid, stem):
        if token.startswith("episode_") and token[len("episode_") :].isdigit():
            return int(token[len("episode_") :])
        if token.startswith("ep") and token[2:].isdigit():
            return int(token[2:])
    return None


def _load_from_where_frames_npz(
    data_dir: Path,
    subset_ids: Optional[set[int]],
    demos_per_task: Optional[int],
    max_episodes: int = 0,
    *,
    allow_synthetic_subset: bool = False,
) -> List[LoadedEpisode]:
    npz_paths = sorted(data_dir.glob("*.npz"))
    if not npz_paths:
        raise FileNotFoundError(f"No .npz episode files found in {data_dir}")
    if subset_ids is None and demos_per_task is not None and not allow_synthetic_subset:
        raise ValueError(
            "Fail-closed subset error: refusing to slice first-K NPZ episodes without exact subset JSON "
            "(pass allow_synthetic_subset=True strictly for tiny unit tests)."
        )
    per_task_count: Dict[str, int] = {}
    matched_ids: set[int] = set()
    episodes: List[LoadedEpisode] = []
    for p in npz_paths:
        with np.load(p, allow_pickle=False) as d:
            eid = str(np.asarray(d["episode"]).item()) if "episode" in d.files else p.stem
            ins = str(np.asarray(d["instruction"]).item())
            ep_num = _extract_npz_episode_num(eid, p.stem)
            if subset_ids is not None:
                if ep_num is None or ep_num not in subset_ids:
                    continue
                matched_ids.add(ep_num)
            elif demos_per_task is not None and per_task_count.get(ins, 0) >= demos_per_task:
                continue
            agent = np.asarray(d["agent"], dtype=np.uint8)
            wrist = np.asarray(d["wrist"], dtype=np.uint8)
            proprio = np.asarray(d["proprio"], dtype=np.float32)
            actions = np.asarray(d["actions"], dtype=np.float32) if "actions" in d.files else None
        contacts = extract_offline_contact_targets(proprio)
        episodes.append(
            LoadedEpisode(
                episode_id=eid,
                instruction=ins,
                agent_rgb=agent,
                wrist_rgb=wrist,
                proprio=proprio,
                actions=actions,
                contacts=contacts,
                unmirror_x=True,
            )
        )
        per_task_count[ins] = per_task_count.get(ins, 0) + 1
        if max_episodes > 0 and len(episodes) >= max_episodes:
            break
    if subset_ids is not None and max_episodes == 0 and not allow_synthetic_subset:
        missing = sorted(subset_ids - matched_ids)
        if missing:
            raise RuntimeError(
                f"Fail-closed subset error: requested {len(subset_ids)} exact demo IDs from {data_dir}, "
                f"but {len(missing)} were missing (first 10: {missing[:10]})."
            )
    return episodes


def _load_from_libero_hdf5(
    data_dir: Path,
    subset_ids: Optional[set[int]],
    demos_per_task: Optional[int],
    max_episodes: int = 0,
    *,
    allow_synthetic_subset: bool = False,
) -> List[LoadedEpisode]:
    import h5py  # Lazy import so CPU environments without h5py still run NPZ/synthetic cleanly

    h5_paths = sorted(data_dir.glob("*.hdf5")) if data_dir.is_dir() else [data_dir]
    if not h5_paths:
        raise FileNotFoundError(f"No LIBERO .hdf5 demo files found in {data_dir}")
    if subset_ids is None and demos_per_task is not None and not allow_synthetic_subset:
        raise ValueError(
            "Fail-closed subset error: refusing to slice first-K LIBERO HDF5 demos without exact subset JSON "
            "(pass allow_synthetic_subset=True strictly for tiny unit tests)."
        )
    episodes: List[LoadedEpisode] = []
    matched_ids: set[int] = set()
    global_ep_idx = 0
    for h5p in h5_paths:
        stem = h5p.name
        lang = stem[: -len("_demo.hdf5")].replace("_", " ") if stem.endswith("_demo.hdf5") else h5p.stem.replace("_", " ")
        with h5py.File(str(h5p), "r") as f:
            demos = sorted(f["data"].keys(), key=lambda k: int(k.split("_")[1]) if "_" in k else 0)
            if subset_ids is None and demos_per_task is not None:
                demos = demos[:demos_per_task]
            for dk in demos:
                grp = f["data"][dk]
                ep_idx = int(grp.attrs["episode_index"]) if "episode_index" in grp.attrs else global_ep_idx
                global_ep_idx += 1
                if subset_ids is not None:
                    if ep_idx not in subset_ids:
                        continue
                    matched_ids.add(ep_idx)
                obs = grp["obs"]
                # Support standard robosuite/LIBERO HDF5 key variants
                a_key = "agentview_rgb" if "agentview_rgb" in obs else "agentview_image"
                w_key = "eye_in_hand_rgb" if "eye_in_hand_rgb" in obs else "robot0_eye_in_hand_image"
                agent = np.asarray(obs[a_key][()], dtype=np.uint8)
                wrist = np.asarray(obs[w_key][()], dtype=np.uint8)
                # Flip vertically/horizontally to match eval client orientation if stored upside-down
                if "ee_states" in obs:
                    ee_st = np.asarray(obs["ee_states"][()], dtype=np.float32)  # [T, 6] pos + axis-angle
                else:
                    ee_pos = np.asarray(obs["ee_pos"][()], dtype=np.float32)
                    if "ee_ori" in obs:
                        ee_ori = np.asarray(obs["ee_ori"][()], dtype=np.float32)
                    elif "robot0_eef_quat" in obs:
                        ee_ori = np.stack([quat_xyzw_to_axis_angle(q) for q in obs["robot0_eef_quat"][()]], axis=0).astype(np.float32)
                    else:
                        ee_ori = np.zeros_like(ee_pos)
                    ee_st = np.concatenate([ee_pos, ee_ori], axis=-1)
                grip = np.asarray(obs["gripper_states"][()], dtype=np.float32)
                proprio = np.concatenate([ee_st[:, :6], grip[:, :2]], axis=-1).astype(np.float32)
                actions = np.asarray(grp["actions"][()], dtype=np.float32) if "actions" in grp else None
                contacts = extract_offline_contact_targets(proprio)
                episodes.append(
                    LoadedEpisode(
                        episode_id=f"{h5p.stem}/{dk}/ep{ep_idx:06d}",
                        instruction=lang,
                        agent_rgb=agent,
                        wrist_rgb=wrist,
                        proprio=proprio,
                        actions=actions,
                        contacts=contacts,
                        unmirror_x=False,
                    )
                )
                if max_episodes > 0 and len(episodes) >= max_episodes:
                    return episodes
    if subset_ids is not None and max_episodes == 0 and not allow_synthetic_subset:
        missing = sorted(subset_ids - matched_ids)
        if missing:
            raise RuntimeError(
                f"Fail-closed subset error: requested {len(subset_ids)} exact demo IDs from HDF5 {data_dir}, "
                f"but {len(missing)} were missing (first 10: {missing[:10]})."
            )
    return episodes


def _read_mp4_frames_pyav(video_path: Path) -> List[np.ndarray]:
    import av

    frames: List[np.ndarray] = []
    with av.open(str(video_path)) as container:
        for frame in container.decode(video=0):
            frames.append(frame.to_ndarray(format="rgb24"))
    return frames


def _read_mp4_frames_cv2(video_path: Path) -> List[np.ndarray]:
    import cv2

    cap = cv2.VideoCapture(str(video_path))
    frames: List[np.ndarray] = []
    try:
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            frames.append(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    finally:
        cap.release()
    return frames


def _read_mp4_frames(video_path: Path) -> np.ndarray:
    """Decode with PyAV first (handles AV1 via libdav1d); fall back to OpenCV; fail closed on 0 frames."""
    frames: List[np.ndarray] = []
    try:
        frames = _read_mp4_frames_pyav(video_path)
    except Exception:  # av missing or decode error -> OpenCV fallback
        frames = []
    if not frames:
        frames = _read_mp4_frames_cv2(video_path)
    if not frames:
        raise RuntimeError(f"Decoded 0 video frames from {video_path}")
    return np.stack(frames, axis=0)


def _load_from_lerobot_dir(
    data_dir: Path,
    subset_ids: Optional[set[int]],
    demos_per_task: Optional[int],
    max_episodes: int = 0,
    *,
    allow_synthetic_subset: bool = False,
) -> List[LoadedEpisode]:
    """Load `IPEC-COMMUNITY/libero_spatial_no_noops_1.0.0_lerobot` parquet + mp4 demos (exact Orchard layout)."""
    import pyarrow.parquet as pq  # Lazy import

    if subset_ids is None and demos_per_task is not None and not allow_synthetic_subset:
        raise ValueError(
            "Fail-closed subset error: refusing to slice first-K LeRobot episodes without exact subset JSON "
            "(pass allow_synthetic_subset=True strictly for tiny unit tests)."
        )

    tasks_map: Dict[int, str] = {}
    tasks_jsonl = data_dir / "meta" / "tasks.jsonl"
    if tasks_jsonl.is_file():
        for line in tasks_jsonl.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                tasks_map[int(row["task_index"])] = str(row["task"])

    parquets = sorted(data_dir.glob("data/chunk-*/episode_*.parquet"))
    if not parquets:
        raise FileNotFoundError(f"No LeRobot parquet files found under {data_dir}/data/chunk-*/")

    per_task_count: Dict[str, int] = {}
    matched_ids: set[int] = set()
    episodes: List[LoadedEpisode] = []
    for pqp in parquets:
        ep_idx = int(pqp.stem.split("_")[-1])
        if subset_ids is not None:
            if ep_idx not in subset_ids:
                continue
            matched_ids.add(ep_idx)
        tbl = pq.read_table(str(pqp)).to_pydict()
        tid = int(tbl["task_index"][0])
        ins = tasks_map.get(tid, LIBERO_SPATIAL_INSTRUCTIONS[tid % len(LIBERO_SPATIAL_INSTRUCTIONS)])
        if subset_ids is None and demos_per_task is not None and per_task_count.get(ins, 0) >= demos_per_task:
            continue

        chunk_dir = pqp.parent.name
        vid_root = data_dir / "videos" / chunk_dir
        a_mp4 = vid_root / "observation.images.image" / f"episode_{ep_idx:06d}.mp4"
        w_mp4 = vid_root / "observation.images.wrist_image" / f"episode_{ep_idx:06d}.mp4"
        if not a_mp4.is_file() or not w_mp4.is_file():
            raise FileNotFoundError(f"Missing LeRobot videos for ep {ep_idx}: {a_mp4}, {w_mp4}")

        agent = _read_mp4_frames(a_mp4)
        wrist = _read_mp4_frames(w_mp4)
        proprio = np.asarray(tbl["observation.state"], dtype=np.float32)
        actions = np.asarray(tbl["action"], dtype=np.float32)
        T = min(len(agent), len(wrist), len(proprio), len(actions))
        agent, wrist, proprio, actions = agent[:T], wrist[:T], proprio[:T], actions[:T]
        contacts = extract_offline_contact_targets(proprio)
        episodes.append(
            LoadedEpisode(
                episode_id=f"libero_spatial/task{tid:02d}/ep{ep_idx:06d}",
                instruction=ins,
                agent_rgb=agent,
                wrist_rgb=wrist,
                proprio=proprio,
                actions=actions,
                contacts=contacts,
                unmirror_x=True,
            )
        )
        per_task_count[ins] = per_task_count.get(ins, 0) + 1
        if max_episodes > 0 and len(episodes) >= max_episodes:
            break
    if subset_ids is not None and max_episodes == 0 and not allow_synthetic_subset:
        missing = sorted(subset_ids - matched_ids)
        if missing:
            raise RuntimeError(
                f"Fail-closed subset error: requested {len(subset_ids)} exact demo IDs from LeRobot {data_dir}, "
                f"but {len(missing)} were missing (first 10: {missing[:10]})."
            )
    return episodes


# ---------------------------------------------------------------------------
# PyTorch Datasets: Real LIBERO Contact Dataset + Zero-Disk Synthetic Dataset
# ---------------------------------------------------------------------------


class LiberoContactDataset(Dataset):
    """LIBERO-Spatial dataset yielding clean + camera-augmented paired views & offline proprio contact targets."""

    def __init__(
        self,
        data_root: str | Path,
        subset: Optional[str | Path] = "d5_s0",
        subset_json: Optional[str | Path] = None,
        qwen_hw: Tuple[int, int] = (320, 320),
        da3_hw: Tuple[int, int] = (280, 280),
        seq_len: int = 48,
        vocab_size: int = 248320,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        frame_stride: int = 1,
        tokenizer: Optional[Any] = None,
        action_norm: Optional[ActionNormStats] = None,
        paired_cam_aug: bool = True,
        seed: int = 17,
        max_episodes: int = 0,
        allow_synthetic_subset: bool = False,
        allow_surrogate_tokenizer: bool = False,
    ) -> None:
        super().__init__()
        self.data_root = Path(data_root)
        self.qwen_hw = tuple(int(x) for x in qwen_hw)
        self.da3_hw = tuple(int(x) for x in da3_hw)
        self.seq_len = int(seq_len)
        self.vocab_size = int(vocab_size)
        self.chunk_size = int(chunk_size)
        self.tokenizer = tokenizer
        self.paired_cam_aug = bool(paired_cam_aug)
        self.seed = int(seed)
        self.allow_synthetic_subset = bool(allow_synthetic_subset)
        self.allow_surrogate_tokenizer = bool(allow_surrogate_tokenizer)
        self._epoch = 0

        if self.tokenizer is None and not self.allow_surrogate_tokenizer:
            raise ValueError(
                "Fail-closed tokenizer error: LiberoContactDataset requires a real offline HF tokenizer "
                "(refusing to substitute surrogate token IDs unless allow_surrogate_tokenizer=True for tiny/unit tests)."
            )

        eff_subset = subset_json if (subset_json is not None and str(subset_json).strip() != "") else subset
        eff_allow_synth = False if (subset_json is not None and str(subset_json).strip() != "") else self.allow_synthetic_subset
        subset_ids, demos_per_task, resolved_subset_path = _load_subset_episode_ids(
            eff_subset,
            allow_synthetic_subset=eff_allow_synth,
        )
        self.subset_spec = str(eff_subset) if eff_subset is not None else ""
        self.resolved_subset_path = str(resolved_subset_path) if resolved_subset_path is not None else None

        if self.data_root.is_file() and self.data_root.suffix == ".hdf5":
            self.data_format = "libero_hdf5"
            self.episodes = _load_from_libero_hdf5(
                self.data_root,
                subset_ids=subset_ids,
                demos_per_task=demos_per_task,
                max_episodes=max_episodes,
                allow_synthetic_subset=eff_allow_synth,
            )
        elif (self.data_root / "data").is_dir() and list(self.data_root.glob("data/chunk-*/episode_*.parquet")):
            self.data_format = "lerobot_parquet"
            self.episodes = _load_from_lerobot_dir(
                self.data_root,
                subset_ids=subset_ids,
                demos_per_task=demos_per_task,
                max_episodes=max_episodes,
                allow_synthetic_subset=eff_allow_synth,
            )
        elif list(self.data_root.glob("*.hdf5")):
            self.data_format = "libero_hdf5"
            self.episodes = _load_from_libero_hdf5(
                self.data_root,
                subset_ids=subset_ids,
                demos_per_task=demos_per_task,
                max_episodes=max_episodes,
                allow_synthetic_subset=eff_allow_synth,
            )
        elif list(self.data_root.glob("*.npz")):
            self.data_format = "where_frames_npz"
            self.episodes = _load_from_where_frames_npz(
                self.data_root,
                subset_ids=subset_ids,
                demos_per_task=demos_per_task,
                max_episodes=max_episodes,
                allow_synthetic_subset=eff_allow_synth,
            )
        else:
            raise FileNotFoundError(
                f"No supported LIBERO dataset (where_frames/*.npz, *.hdf5, or LeRobot data/chunk-*) found in {self.data_root}"
            )

        if not self.episodes:
            raise RuntimeError(f"Loaded 0 episodes from {self.data_root} with subset={eff_subset!r}")
        self.matched_episode_ids = [ep.episode_id for ep in self.episodes]

        # Build action normalization statistics (training split only!)
        if action_norm is not None:
            self.action_norm = action_norm
        else:
            has_raw = all(ep.actions is not None for ep in self.episodes)
            if has_raw:
                all_acts = np.concatenate([ep.actions for ep in self.episodes if ep.actions is not None], axis=0)
                g_conv = "lerobot_01" if self.data_format == "lerobot_parquet" else "pm1"
                self.action_norm = ActionNormStats.fit(all_acts, data_mix=f"libero_spatial_{eff_subset or 'all'}", gripper_convention=g_conv)
            else:
                self.action_norm = ActionNormStats.identity(gripper_convention="pm1")

        # Precompute proprio mean/std metadata (saved to proprio_norm.json for audit parity)
        all_prop = np.concatenate([ep.proprio for ep in self.episodes], axis=0)
        self.proprio_stats = {
            "mean": [float(x) for x in all_prop.mean(axis=0).tolist()],
            "std": [float(x) for x in np.maximum(all_prop.std(axis=0), 1e-4).tolist()],
            "min": [float(x) for x in all_prop.min(axis=0).tolist()],
            "max": [float(x) for x in all_prop.max(axis=0).tolist()],
            "count": int(all_prop.shape[0]),
        }

        # Index (ep_idx, t) pairs
        stride = max(1, int(frame_stride))
        self.index: List[Tuple[int, int]] = []
        for ei, ep in enumerate(self.episodes):
            T = int(ep.proprio.shape[0])
            for t in range(0, max(1, T - 1), stride):
                self.index.append((ei, t))

        # Cache tokenized instructions per unique string
        self._tok_cache: Dict[str, Tuple[torch.Tensor, torch.Tensor]] = {}
        for ep in self.episodes:
            if ep.instruction not in self._tok_cache:
                self._tok_cache[ep.instruction] = tokenize_instruction(
                    ep.instruction,
                    seq_len=self.seq_len,
                    vocab_size=self.vocab_size,
                    tokenizer=self.tokenizer,
                    allow_surrogate=self.allow_surrogate_tokenizer,
                )

    def set_epoch(self, epoch: int) -> None:
        self._epoch = int(epoch)

    def __len__(self) -> int:
        return len(self.index)

    def __getitem__(self, idx: int) -> Dict[str, torch.Tensor]:
        ei, t = self.index[idx]
        ep = self.episodes[ei]

        w_im = np.ascontiguousarray(ep.wrist_rgb[t][:, ::-1]) if ep.unmirror_x else np.ascontiguousarray(ep.wrist_rgb[t])
        a_im = np.ascontiguousarray(ep.agent_rgb[t][:, ::-1]) if ep.unmirror_x else np.ascontiguousarray(ep.agent_rgb[t])
        w_unit = torch.from_numpy(w_im).permute(2, 0, 1).float() / 255.0
        a_unit = torch.from_numpy(a_im).permute(2, 0, 1).float() / 255.0

        pair_clean = torch.stack([w_unit, a_unit], dim=0)  # [2, 3, H, W] (0=wrist, 1=agent)
        rgb_qwen, rgb_da3 = normalize_unit_views_to_qwen_da3(pair_clean, self.qwen_hw, self.da3_hw)

        if self.paired_cam_aug:
            rng = np.random.default_rng([self.seed, self._epoch, idx])
            a_aug = apply_projective_cam_augment(a_unit, rng=rng, photometric=True)
            # Mild photometric-only jitter on wrist (wrist camera remains mounted on gripper!)
            w_bright = float(rng.uniform(0.94, 1.06))
            w_aug = (w_unit * w_bright).clamp(0.0, 1.0)
            pair_aug = torch.stack([w_aug, a_aug], dim=0)
            rgb_qwen_aug, rgb_da3_aug = normalize_unit_views_to_qwen_da3(pair_aug, self.qwen_hw, self.da3_hw)
        else:
            rgb_qwen_aug = rgb_qwen.clone()
            rgb_da3_aug = rgb_da3.clone()

        if ep.actions is not None:
            raw_chunk = slice_raw_action_chunk(ep.actions, t, chunk_size=self.chunk_size)
            act_chunk = self.action_norm.normalize(raw_chunk)
        else:
            act_chunk = extract_kinematic_action_chunk(ep.proprio, t, chunk_size=self.chunk_size)

        input_ids, attn_mask = self._tok_cache[ep.instruction]
        return {
            "rgb_qwen": rgb_qwen,
            "rgb_da3": rgb_da3,
            "rgb_qwen_aug": rgb_qwen_aug,
            "rgb_da3_aug": rgb_da3_aug,
            "input_ids": input_ids.clone(),
            "attention_mask": attn_mask.clone(),
            "prompt_attention_mask": attn_mask.clone(),
            "proprio": torch.from_numpy(ep.proprio[t].astype(np.float32)),
            "gripper_vel": torch.from_numpy(ep.contacts.gripper_vel[t].astype(np.float32)),
            "actions_gt": torch.from_numpy(act_chunk.astype(np.float32)),
            "p_target_gt": torch.from_numpy(ep.contacts.p_target_gt[t].astype(np.float32)),
            "p_ref_gt": torch.from_numpy(ep.contacts.p_ref_gt[t].astype(np.float32)),
            "phase": torch.tensor(int(ep.contacts.phase[t]), dtype=torch.long),
            "timestamps": torch.tensor([0.0, 0.0], dtype=torch.float32),
            "view_mask": torch.tensor([True, True], dtype=torch.bool),
            "vla_valid": torch.tensor(True, dtype=torch.bool),
        }


class SyntheticLiberoContactDataset(Dataset):
    """Fast deterministic zero-disk synthetic LIBERO-Spatial paired-view dataset for CPU/GPU smoke tests."""

    def __init__(
        self,
        num_samples: int = 64,
        qwen_hw: Tuple[int, int] = (128, 128),
        da3_hw: Tuple[int, int] = (112, 112),
        seq_len: int = 16,
        vocab_size: int = 256,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        action_dim: int = DEFAULT_ACTION_DIM,
        proprio_dim: int = DEFAULT_PROPRIO_DIM,
        seed: int = 17,
    ) -> None:
        super().__init__()
        self.num_samples = int(num_samples)
        self.qwen_hw = tuple(int(x) for x in qwen_hw)
        self.da3_hw = tuple(int(x) for x in da3_hw)
        self.seq_len = int(seq_len)
        self.vocab_size = int(vocab_size)
        self.chunk_size = int(chunk_size)
        self.action_dim = int(action_dim)
        self.proprio_dim = int(proprio_dim)
        self.seed = int(seed)
        self._epoch = 0
        self.data_format = "synthetic"
        self.action_norm = ActionNormStats.identity(gripper_convention="pm1")
        self.proprio_stats = {"mean": [0.0] * proprio_dim, "std": [1.0] * proprio_dim, "count": num_samples}

    def set_epoch(self, epoch: int) -> None:
        self._epoch = int(epoch)

    def __len__(self) -> int:
        return self.num_samples

    def __getitem__(self, idx: int) -> Dict[str, torch.Tensor]:
        rng = np.random.default_rng([self.seed, self._epoch, idx])
        h, w = max(self.qwen_hw[0], 64), max(self.qwen_hw[1], 64)
        # Synthesize structured tabletop+bowl RGB patterns in [0, 1]
        base = torch.from_numpy(rng.uniform(0.15, 0.85, size=(2, 3, h, w)).astype(np.float32))
        rgb_qwen, rgb_da3 = normalize_unit_views_to_qwen_da3(base, self.qwen_hw, self.da3_hw)
        a_aug = apply_projective_cam_augment(base[1], rng=rng, photometric=True)
        pair_aug = torch.stack([(base[0] * float(rng.uniform(0.95, 1.05))).clamp(0.0, 1.0), a_aug], dim=0)
        rgb_qwen_aug, rgb_da3_aug = normalize_unit_views_to_qwen_da3(pair_aug, self.qwen_hw, self.da3_hw)

        ins = LIBERO_SPATIAL_INSTRUCTIONS[idx % len(LIBERO_SPATIAL_INSTRUCTIONS)]
        input_ids, attn_mask = tokenize_instruction(
            ins,
            seq_len=self.seq_len,
            vocab_size=self.vocab_size,
            allow_surrogate=True,
        )

        # Physically consistent synthetic gripper trajectory & contact targets
        p_grip = np.array([rng.uniform(-0.22, 0.05), rng.uniform(-0.15, 0.25), rng.uniform(0.92, 1.18)], dtype=np.float32)
        p_tgt = np.array([rng.uniform(-0.20, 0.12), rng.uniform(-0.20, 0.32), rng.uniform(0.90, 1.12)], dtype=np.float32)
        p_ref = np.array([0.06, 0.20, 0.94], dtype=np.float32)
        phase = int(idx % 2)
        w_grip = 0.03 if phase == 1 else 0.076
        proprio = np.zeros((self.proprio_dim,), dtype=np.float32)
        proprio[:3] = p_grip
        proprio[3:6] = np.array([3.14, 0.0, 0.0], dtype=np.float32)
        proprio[6] = 0.5 * w_grip
        proprio[7] = -0.5 * w_grip
        vel = np.clip((p_tgt - p_grip) * 0.2, -1.0, 1.0).astype(np.float32)

        # Synthetic expert delta actions pointing smoothly toward p_tgt
        actions = np.zeros((self.chunk_size, self.action_dim), dtype=np.float32)
        direction = (p_tgt - p_grip) / (np.linalg.norm(p_tgt - p_grip) + 1e-4)
        for k in range(self.chunk_size):
            actions[k, :3] = direction * 0.5
            actions[k, 3:6] = rng.normal(0.0, 0.03, size=3)
            actions[k, 6] = 1.0 if phase == 1 else -1.0

        return {
            "rgb_qwen": rgb_qwen,
            "rgb_da3": rgb_da3,
            "rgb_qwen_aug": rgb_qwen_aug,
            "rgb_da3_aug": rgb_da3_aug,
            "input_ids": input_ids,
            "attention_mask": attn_mask,
            "prompt_attention_mask": attn_mask.clone(),
            "proprio": torch.from_numpy(proprio),
            "gripper_vel": torch.from_numpy(vel),
            "actions_gt": torch.from_numpy(actions),
            "p_target_gt": torch.from_numpy(p_tgt),
            "p_ref_gt": torch.from_numpy(p_ref),
            "phase": torch.tensor(phase, dtype=torch.long),
            "timestamps": torch.tensor([0.0, 0.0], dtype=torch.float32),
            "view_mask": torch.tensor([True, True], dtype=torch.bool),
            "vla_valid": torch.tensor(True, dtype=torch.bool),
        }


def collate_libero_contact_batch(items: Sequence[Dict[str, torch.Tensor]]) -> Dict[str, torch.Tensor]:
    """Stack dict items cleanly into batched tensors."""
    keys = items[0].keys()
    return {k: torch.stack([it[k] for it in items], dim=0) for k in keys}
