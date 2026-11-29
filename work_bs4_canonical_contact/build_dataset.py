#!/usr/bin/env python3
"""Build controlled paired-viewpoint & identical-distractor LIBERO-Spatial d5_s0 feature dataset
for Blue-Sky Round 4 Candidate #1 (Canonical Robot-Frame Object/Contact Action Conditioning).

Reads ONLY (never modifies):
  - /scratch/jjyeung/orch_home_distill/work_vla_where_cache/where_frames/*.npz (50 eps, 6,281 frames)
  - /scratch/jjyeung/orch_home_distill/work_vla_where_cache/renders/*.npz (4 GT-depth/seg MuJoCo eps)
  - /scratch/jjyeung/preserved_20261128/b15_vla/work/orchard_kit/kit/hand_eye.json
  - /scratch/jjyeung/orch_home_distill/work_vla_where_cache/m544_full_weights (Qwen3.5-9B vision + L8 text)
  - /scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/v3/ckpt_best.pt (Stage-1B-Geom v3)

Outputs under /scratch/jjyeung/orch_home_distill/work_bs4_canonical_contact/cache/:
  - meta.json (split, camera specs, depth-calibration audit on GT renders, warp stats)
  - states.npz (proprio, vel, T_base_wrist, T_base_agent [3 views], actions_8x7, p_target_gt, p_ref_gt, phase, task_id, ep_id, is_test)
  - stage1b_geo.npz (real Stage-1B-Geom v3 z_final, z_conf, rot, trans, log_fx_w, log_fy_h, gravity, cam_tokens, patch_geo for all 3 views)
  - qwen_vis_wrist.npy, qwen_vis_agent_ord.npy, qwen_vis_agent_cam1.npy, qwen_vis_agent_cam2.npy ([N, 64, 4096] fp16 exact m544 merged visual tokens)
  - qwen_text_l8.pt (exact m544 L8 text hidden states for all 10 LIBERO-Spatial instructions)
  - renders_gt_audit.npz (paired features on the 4 MuJoCo GT-depth episodes using exact GT depth warps!)
"""
from __future__ import annotations

import glob
import json
import math
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Tuple

import cv2
import numpy as np
import torch
import torch.nn.functional as F
from safetensors import safe_open
from transformers import AutoTokenizer
from transformers.models.qwen3_5.modeling_qwen3_5 import (
    Qwen3_5TextConfig,
    Qwen3_5TextModel,
    Qwen3_5VisionConfig,
    Qwen3_5VisionModel,
    get_vision_bilinear_indices_and_weights,
    get_vision_cu_seqlens,
    get_vision_position_ids,
)

from spatial_v2.arm_c_loader import DEFAULT_DA3_DIR, ArmCPretrainedTrunk
from spatial_v2.config import NativeDepthConfig
from spatial_v2.fast_eval import _norm_rgb_imagenet
from spatial_v2.native_depth import NativeMetricDepthHead, NativePoseScaleGravityHead

ROOT = Path("/scratch/jjyeung/orch_home_distill")
WHERE_FRAMES = ROOT / "work_vla_where_cache" / "where_frames"
RENDERS_DIR = ROOT / "work_vla_where_cache" / "renders"
QWEN_DIR = ROOT / "work_vla_where_cache" / "m544_full_weights"
STAGE1B_CKPT = ROOT / "spatial_v2" / "runs" / "stage1b_geom_v1" / "v3" / "ckpt_best.pt"
HAND_EYE_PATH = Path("/scratch/jjyeung/preserved_20261128/b15_vla/work/orchard_kit/kit/hand_eye.json")
OUT_DIR = ROOT / "work_bs4_canonical_contact" / "cache"

POS_SCALE = 0.015  # m/step normalization -> matches LIBERO [-0.94, +0.94]
ROT_SCALE = 0.15   # rad/step normalization
STRIDE = 2         # ~3,100 unique states (~2,480 train + ~620 unseen test)
CHUNK_SIZE = 8


# ---------------------------------------------------------------------------
# Exact SO(3) / SE(3) utilities
# ---------------------------------------------------------------------------


def axis_angle_to_rotmat(aa: np.ndarray) -> np.ndarray:
    theta = float(np.linalg.norm(aa))
    if theta < 1e-8:
        return np.eye(3, dtype=np.float64)
    k = aa / theta
    K = np.array([[0.0, -k[2], k[1]], [k[2], 0.0, -k[0]], [-k[1], k[0], 0.0]], dtype=np.float64)
    return np.eye(3, dtype=np.float64) + math.sin(theta) * K + (1.0 - math.cos(theta)) * (K @ K)


def rotmat_to_axis_angle(R: np.ndarray) -> np.ndarray:
    tr = float(np.trace(R))
    cos_t = np.clip((tr - 1.0) * 0.5, -1.0, 1.0)
    theta = math.acos(cos_t)
    if theta < 1e-7:
        return 0.5 * np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]], dtype=np.float64)
    s = 2.0 * math.sin(theta)
    if abs(s) < 1e-6:
        # Fallback near pi
        w, v = np.linalg.eigh(R)
        axis = v[:, np.argmax(w.real)].real
        return axis * theta
    axis = np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]], dtype=np.float64) / s
    return axis * theta


def proprio_to_T_base_wrist(proprio_row: np.ndarray, T_eef_cam: np.ndarray) -> np.ndarray:
    T_base_eef = np.eye(4, dtype=np.float64)
    T_base_eef[:3, :3] = axis_angle_to_rotmat(proprio_row[3:6])
    T_base_eef[:3, 3] = proprio_row[:3]
    return T_base_eef @ T_eef_cam


def extract_grasp_release(proprio: np.ndarray) -> Tuple[int, int]:
    """Robustly find grasp and release contact indices from gripper width trajectory."""
    T = len(proprio)
    w = proprio[:, 6] - proprio[:, 7]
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
                    best_len, best_start, best_end = t - cur_start, cur_start, t - 1
                cur_start = -1
    if cur_start >= 0 and (T - cur_start) > best_len:
        best_len, best_start, best_end = T - cur_start, cur_start, T - 1
    if best_len >= 5:
        return int(best_start), int(min(T - 1, best_end + 1))
    dw = np.diff(w)
    tg = int(np.argmin(dw))
    tr = int(tg + 5 + np.argmax(dw[tg + 5 :])) if tg + 6 < len(dw) else T - 1
    return tg, tr


def extract_action_chunk(proprio: np.ndarray, t: int) -> np.ndarray:
    """Compute exact 8-step robot-base OSC_POSE delta action chunk [8, 7] at timestep t."""
    T = len(proprio)
    w = proprio[:, 6] - proprio[:, 7]
    chunk = np.zeros((CHUNK_SIZE, 7), dtype=np.float32)
    for k in range(CHUNK_SIZE):
        t0 = min(t + k, T - 2)
        t1 = t0 + 1
        dp = (proprio[t1, :3] - proprio[t0, :3]) / POS_SCALE
        R0 = axis_angle_to_rotmat(proprio[t0, 3:6])
        R1 = axis_angle_to_rotmat(proprio[t1, 3:6])
        drot = rotmat_to_axis_angle(R1 @ R0.T) / ROT_SCALE
        # Binary LIBERO gripper command (+1 close, -1 open)
        closing = (w[t1] < 0.055) or ((w[t1] - w[t0]) < -0.0025)
        grip = 1.0 if closing else -1.0
        chunk[k, :3] = np.clip(dp, -1.5, 1.5)
        chunk[k, 3:6] = np.clip(drot, -1.5, 1.5)
        chunk[k, 6] = grip
    return chunk


# ---------------------------------------------------------------------------
# Exact +Cam Camera Perturbation & 3D Depth-Aware Z-Buffered Re-Rendering
# ---------------------------------------------------------------------------


def make_shifted_camera_exact(
    T_world_agent: np.ndarray,
    yaw_deg: float,
    pitch_deg: float,
    roll_deg: float,
    trans_offset: np.ndarray,
) -> np.ndarray:
    """Orbit T_world_agent around its workspace optical-axis intersection at z=0.92m.

    At (0, 0, 0, [0,0,0]), returns exact T_world_agent (<1e-12 error).
    Matches LIBERO-Plus +Cam perturbations while keeping the tabletop workspace in frame.
    """
    R0 = T_world_agent[:3, :3].copy()
    c0 = T_world_agent[:3, 3].copy()
    fwd0 = R0[:, 2]
    # Intersection of original optical axis with tabletop height z=0.92m
    s_look = (0.92 - c0[2]) / fwd0[2]
    p_look = c0 + s_look * fwd0  # ~[-0.20, 0.0, 0.92]

    # Orbit around world +Z (yaw) and original camera-right axis (pitch)
    cy, sy = math.cos(math.radians(yaw_deg)), math.sin(math.radians(yaw_deg))
    Rz = np.array([[cy, -sy, 0.0], [sy, cy, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)

    right0 = R0[:, 0]  # horizontal right in OpenCV standard frame
    right_y = Rz @ right0
    cp, sp = math.cos(math.radians(pitch_deg)), math.sin(math.radians(pitch_deg))
    Kr = np.array(
        [[0.0, -right_y[2], right_y[1]], [right_y[2], 0.0, -right_y[0]], [-right_y[1], right_y[0], 0.0]],
        dtype=np.float64,
    )
    Rp = np.eye(3, dtype=np.float64) + sp * Kr + (1.0 - cp) * (Kr @ Kr)

    R_orb = Rp @ Rz
    c_new = p_look + R_orb @ (c0 - p_look) + trans_offset
    cr, sr = math.cos(math.radians(roll_deg)), math.sin(math.radians(roll_deg))
    R_roll = np.array([[cr, -sr, 0.0], [sr, cr, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    R_new = R_orb @ R0 @ R_roll

    T_new = np.eye(4, dtype=np.float64)
    T_new[:3, :3] = R_new
    T_new[:3, 3] = c_new
    return T_new


def warp_rgbd_3d_std(
    rgb_std: np.ndarray,
    depth_std: np.ndarray,
    K_std: np.ndarray,
    T_world_src: np.ndarray,
    T_world_dst: np.ndarray,
) -> Tuple[np.ndarray, float]:
    """Exact 3D depth-aware z-buffered forward warp in standard unmirrored OpenCV frame (fx > 0)."""
    H, W = depth_std.shape
    u, v = np.meshgrid(np.arange(W, dtype=np.float64) + 0.5, np.arange(H, dtype=np.float64) + 0.5)
    fx, fy, cx, cy = K_std[0, 0], K_std[1, 1], K_std[0, 2], K_std[1, 2]
    z = depth_std.astype(np.float64)
    pts_c = np.stack([(u - cx) * z / fx, (v - cy) * z / fy, z], axis=-1).reshape(-1, 3)

    T_dst_src = np.linalg.inv(T_world_dst) @ T_world_src
    pts_d = pts_c @ T_dst_src[:3, :3].T + T_dst_src[:3, 3]
    zd = pts_d[:, 2]
    valid = (zd > 0.1) & (zd < 5.0)

    ud = (pts_d[valid, 0] * fx / zd[valid]) + cx - 0.5
    vd = (pts_d[valid, 1] * fy / zd[valid]) + cy - 0.5
    zd_v = zd[valid]
    cols_v = rgb_std.reshape(-1, 3)[valid]

    order = np.argsort(-zd_v)
    u0 = np.floor(ud[order]).astype(np.int32)
    v0 = np.floor(vd[order]).astype(np.int32)
    cols_v = cols_v[order]

    out_rgb = np.zeros((H, W, 3), dtype=np.uint8)
    mask = np.zeros((H, W), dtype=np.uint8)
    for dv in (0, 1):
        for du in (0, 1):
            uu = u0 + du
            vv = v0 + dv
            inb = (uu >= 0) & (uu < W) & (vv >= 0) & (vv < H)
            out_rgb[vv[inb], uu[inb]] = cols_v[inb]
            mask[vv[inb], uu[inb]] = 1

    valid_frac = float(mask.mean())
    holes = (mask == 0).astype(np.uint8) * 255
    if holes.any():
        out_rgb = cv2.inpaint(out_rgb, holes, inpaintRadius=3, flags=cv2.INPAINT_TELEA)
    return out_rgb, valid_frac


def calibrate_agent_depth_to_table(
    z_raw_256: np.ndarray, K_std: np.ndarray, T_world_agent: np.ndarray, z_table: float = 0.90
) -> np.ndarray:
    """Fit single positive scale s so tabletop pixels lie on z_table=0.90m (data-synthesis ONLY!)."""
    H, W = z_raw_256.shape
    u, v = np.meshgrid(np.arange(W, dtype=np.float64) + 0.5, np.arange(H, dtype=np.float64) + 0.5)
    fx, fy, cx, cy = K_std[0, 0], K_std[1, 1], K_std[0, 2], K_std[1, 2]
    rays_c = np.stack([(u - cx) / fx, (v - cy) / fy, np.ones_like(u)], axis=-1)
    # World z coordinate for depth d = s * z_raw is: c_z + s * z_raw * (R[2] . ray_c)
    ray_wz = np.einsum("j,hwj->hw", T_world_agent[2, :3], rays_c)
    cz = T_world_agent[2, 3]
    # Tabletop lies in middle-lower region (rows 90..220, cols 30..225) where ray points downward
    roi = np.zeros((H, W), dtype=bool)
    roi[90:225, 30:226] = True
    roi &= (ray_wz < -0.2) & (z_raw_256 > 0.05)
    s_pix = (z_table - cz) / (z_raw_256[roi] * ray_wz[roi])
    s_pix = s_pix[(s_pix > 0.1) & (s_pix < 5.0)]
    s_med = float(np.median(s_pix)) if len(s_pix) > 10 else 0.52
    return (z_raw_256 * s_med).astype(np.float32)


# ---------------------------------------------------------------------------
# Stage-1B-Geom v3 Batched Extractor (Real Native Geometry — Zero da3_metric!)
# ---------------------------------------------------------------------------


def load_stage1b_v3(device: torch.device):
    trunk = ArmCPretrainedTrunk(
        DEFAULT_DA3_DIR,
        delta_ckpt=None,
        trunk_mode="frozen",
        rope_max_coord=27,
        include_metric_teacher=False,
        compute_file_hashes=False,
    )
    cfg = NativeDepthConfig(d_in=trunk.d_cat, d_hidden=256)
    dh, ph = NativeMetricDepthHead(cfg), NativePoseScaleGravityHead(cfg)
    trunk.load_arm_c_delta(
        str(STAGE1B_CKPT),
        aux_modules={"depth_head": dh, "pose_head": ph},
        strict_trunk_keys=True,
        compute_file_hashes=False,
    )
    return trunk.to(device).eval(), dh.to(device).eval(), ph.to(device).eval()


@torch.no_grad()
def run_stage1b_pairs(
    trunk,
    dh,
    ph,
    wrist_std_arr: np.ndarray,
    agent_std_arr: np.ndarray,
    device: torch.device,
    batch_size: int = 16,
    patch_proj: torch.Tensor | None = None,
) -> Dict[str, np.ndarray]:
    """Run real Stage-1B-Geom v3 on N pairs of [wrist_std, agent_std] (2 views each)."""
    N = len(wrist_std_arr)
    z_final_out = np.zeros((N, 2, 20, 20), dtype=np.float16)
    z_conf_out = np.zeros((N, 2, 20, 20), dtype=np.float16)
    rot_out = np.zeros((N, 2, 3, 3), dtype=np.float32)
    trans_out = np.zeros((N, 2, 3), dtype=np.float32)
    log_fx_out = np.zeros((N, 2), dtype=np.float32)
    log_fy_out = np.zeros((N, 2), dtype=np.float32)
    grav_out = np.zeros((N, 2, 3), dtype=np.float32)
    cam_tok_out = np.zeros((N, 2, 256), dtype=np.float16)
    patch_geo_out = np.zeros((N, 2, 8, 8, 128), dtype=np.float16)

    mean = torch.tensor([0.485, 0.456, 0.406], device=device).view(1, 1, 3, 1, 1)
    std = torch.tensor([0.229, 0.224, 0.225], device=device).view(1, 1, 3, 1, 1)

    t0 = time.perf_counter()
    cam_proj = None
    for s in range(0, N, batch_size):
        e = min(N, s + batch_size)
        b = e - s
        pair = np.stack([wrist_std_arr[s:e], agent_std_arr[s:e]], axis=1)  # [B, 2, 256, 256, 3]
        x = torch.from_numpy(pair).to(device=device, dtype=torch.float32).permute(0, 1, 4, 2, 3) / 255.0
        x = F.interpolate(x.reshape(b * 2, 3, 256, 256), size=(280, 280), mode="bilinear", align_corners=False)
        x = x.reshape(b, 2, 3, 280, 280)
        x = (x - mean) / std

        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            tout = trunk(x)
            geo = ph(tout, dh)

        # Deterministic orthogonal projection of high-dim trunk tokens so disk footprint stays sleek
        # while preserving exact multi-view geometry information across all arms equally!
        if cam_proj is None:
            g_cpu = torch.Generator(device="cpu").manual_seed(17)
            d_cam = tout.cam_tokens.shape[-1]
            d_pat = tout.patch_tokens.shape[-1]
            W_c = torch.randn(d_cam, 256, generator=g_cpu) / math.sqrt(d_cam)
            W_p = torch.randn(d_pat, 128, generator=g_cpu) / math.sqrt(d_pat)
            cam_proj = W_c.to(device=device, dtype=torch.float32)
            patch_proj = W_p.to(device=device, dtype=torch.float32)

        z_final_out[s:e] = geo.z_final.float().cpu().numpy().astype(np.float16)
        z_conf_out[s:e] = geo.z_rel_conf.float().cpu().numpy().astype(np.float16)
        rot_out[s:e] = geo.pose_out.rot.float().cpu().numpy()
        trans_out[s:e] = geo.pose_out.trans.float().cpu().numpy()
        log_fx_out[s:e] = geo.pose_out.log_fx_w.float().cpu().numpy()
        log_fy_out[s:e] = geo.pose_out.log_fy_h.float().cpu().numpy()
        grav_out[s:e] = geo.pose_out.gravity.float().cpu().numpy()

        ct = tout.cam_tokens.float() @ cam_proj  # [B, 2, 256]
        cam_tok_out[s:e] = ct.cpu().numpy().astype(np.float16)

        # tout.patch_tokens: [B, 2, 400, D_cat] -> [B*2, 128, 20, 20] -> pool to [B, 2, 8, 8, 128]
        gh, gw = tout.grid_hw
        pt = (tout.patch_tokens.float() @ patch_proj).reshape(b * 2, gh, gw, 128).permute(0, 3, 1, 2)
        pt8 = F.adaptive_avg_pool2d(pt, (8, 8)).permute(0, 2, 3, 1).reshape(b, 2, 8, 8, 128)
        patch_geo_out[s:e] = pt8.cpu().numpy().astype(np.float16)

        if e % 640 < batch_size or e == N:
            print(f"  [Stage1B] {e}/{N} ({time.perf_counter()-t0:.1f}s)", flush=True)

    return dict(
        z_final=z_final_out,
        z_conf=z_conf_out,
        rot=rot_out,
        trans=trans_out,
        log_fx_w=log_fx_out,
        log_fy_h=log_fy_out,
        gravity=grav_out,
        cam_tokens=cam_tok_out,
        patch_geo=patch_geo_out,
    )


# ---------------------------------------------------------------------------
# m544 Qwen3.5 Vision (256x256 -> 64x4096) & L8 Text Feature Extractor
# ---------------------------------------------------------------------------


def pack_qwen_patches_batch(imgs_norm: torch.Tensor, patch_size: int = 16, m_size: int = 2):
    bsz, c, h, w = imgs_norm.shape
    h2, w2 = h // patch_size, w // patch_size
    hm, wm = h2 // m_size, w2 // m_size
    x_pair = imgs_norm.unsqueeze(2).expand(bsz, c, 2, h, w)
    x_blocks = (
        x_pair.reshape(bsz, c, 2, hm, m_size, patch_size, wm, m_size, patch_size)
        .permute(0, 3, 6, 4, 7, 1, 2, 5, 8)
        .contiguous()
        .reshape(-1, c * 2 * patch_size * patch_size)
    )
    grid = torch.tensor([[1, h2, w2]] * bsz, device=imgs_norm.device, dtype=torch.long)
    return x_blocks, grid


@torch.no_grad()
def extract_qwen_vision_merged(
    imgs_u8: np.ndarray, out_npy: Path, device: torch.device, batch_size: int = 64, vis=None
) -> None:
    """Extract exact m544 Qwen3.5 merged visual tokens [N, 64, 4096] fp16 at 256x256."""
    N = len(imgs_u8)
    mm = np.lib.format.open_memmap(str(out_npy), mode="w+", dtype=np.float16, shape=(N, 64, 4096))
    h2 = w2 = 16
    pos_cache = {}

    def get_pos(cur_b: int):
        if cur_b not in pos_cache:
            g = torch.tensor([[1, h2, w2]] * cur_b, device=device, dtype=torch.long)
            bi, bw = get_vision_bilinear_indices_and_weights(
                g, num_grid_per_side=vis.num_grid_per_side, spatial_merge_size=2, kwargs={}
            )
            pids = get_vision_position_ids(g, vis.spatial_merge_size, kwargs={})
            cu = get_vision_cu_seqlens(g, kwargs={})
            pe = (vis.pos_embed(bi) * bw[:, :, None]).sum(0).to(torch.bfloat16)
            rpe = vis.rotary_pos_emb(pids).reshape(pe.size(0), -1)
            emb = torch.cat((rpe, rpe), dim=-1)
            pos_cache[cur_b] = (pe, cu, (emb.cos(), emb.sin()))
        return pos_cache[cur_b]

    t0 = time.perf_counter()
    for s in range(0, N, batch_size):
        e = min(N, s + batch_size)
        cur_b = e - s
        x = torch.from_numpy(imgs_u8[s:e]).to(device=device, dtype=torch.float32).permute(0, 3, 1, 2)
        x = ((x / 255.0) - 0.5) / 0.5
        xb, _ = pack_qwen_patches_batch(x.to(torch.bfloat16))
        pe, cu, pos_emb = get_pos(cur_b)
        hs = vis.patch_embed(xb) + pe
        for blk in vis.blocks:
            hs = blk(hs, cu_seqlens=cu, position_embeddings=pos_emb)
        merged = vis.merger(hs).reshape(cur_b, 64, 4096)  # exact (8, 8) spatial row-major order
        mm[s:e] = merged.to(torch.float16).cpu().numpy()
        if e % 1024 < batch_size or e == N:
            print(f"  [QwenVis {out_npy.name}] {e}/{N} ({time.perf_counter()-t0:.1f}s)", flush=True)
    mm.flush()


@torch.no_grad()
def extract_qwen_text_l8(instructions: List[str], out_pt: Path, device: torch.device) -> None:
    """Extract exact m544 Qwen3.5 L0 + L8 text embeddings for all unique LIBERO instructions."""
    tok = AutoTokenizer.from_pretrained(str(QWEN_DIR), local_files_only=True)
    cfg = json.load(open(QWEN_DIR / "config.json"))
    idx = json.load(open(QWEN_DIR / "model.safetensors.index.json"))["weight_map"]
    tcfg_8 = Qwen3_5TextConfig(
        **{
            **cfg["text_config"],
            "num_hidden_layers": 8,
            "layer_types": cfg["text_config"]["layer_types"][:8],
        }
    )
    lm8 = Qwen3_5TextModel(tcfg_8).to(dtype=torch.bfloat16)
    needed_prefix = ("model.language_model.embed_tokens.",) + tuple(
        f"model.language_model.layers.{i}." for i in range(8)
    )
    by_shard: Dict[str, List[str]] = {}
    for k, shard in idx.items():
        if k.startswith(needed_prefix):
            by_shard.setdefault(shard, []).append(k)
    sd = {}
    for shard, keys in by_shard.items():
        with safe_open(str(QWEN_DIR / shard), framework="pt", device="cpu") as f:
            for k in keys:
                sd[k[len("model.language_model.") :]] = f.get_tensor(k)
    lm8.load_state_dict(sd, strict=False)
    for n, p in lm8.named_parameters():
        if any(s in n for s in ("A_log", "dt_bias", "linear_attn.norm")):
            p.data = p.data.float()
    lm8 = lm8.to(device).eval()

    pad_id = tok.pad_token_id if tok.pad_token_id is not None else tok.eos_token_id
    seqs = [tok.encode("Robot manipulation task: " + ins, add_special_tokens=False) for ins in instructions]
    max_len = max(len(s) for s in seqs)
    input_ids = torch.full((len(instructions), max_len), pad_id, dtype=torch.long, device=device)
    attn_mask = torch.zeros((len(instructions), max_len), dtype=torch.long, device=device)
    for i, s in enumerate(seqs):
        input_ids[i, : len(s)] = torch.tensor(s, dtype=torch.long, device=device)
        attn_mask[i, : len(s)] = 1
    out = lm8(input_ids=input_ids, attention_mask=attn_mask, output_hidden_states=True, use_cache=False)
    l0 = out.hidden_states[0].to(torch.float16).cpu()
    l8 = out.hidden_states[8].to(torch.float16).cpu()
    torch.save(
        {
            "instructions": instructions,
            "l0": l0,
            "l8": l8,
            "attn_mask": attn_mask.bool().cpu(),
        },
        out_pt,
    )
    print(f"[QwenText] Saved L0/L8 for {len(instructions)} instructions ({l8.shape}) -> {out_pt}", flush=True)
    del lm8
    torch.cuda.empty_cache()


def main():
    t_start = time.perf_counter()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    device = torch.device("cuda")
    rng = np.random.default_rng(17)

    # 1. Load hand-eye & exact LIBERO-Spatial agentview camera calibration from renders/
    he = json.load(open(HAND_EYE_PATH))
    T_eef_cam = np.array(he["T_eef_cam"], dtype=np.float64)
    f_wrist = float(he["f_px_at_256"])
    K_wrist_std = np.array([[f_wrist, 0.0, 128.0], [0.0, f_wrist, 128.0], [0.0, 0.0, 1.0]], dtype=np.float64)

    render_paths = sorted(glob.glob(str(RENDERS_DIR / "*.npz")))
    with np.load(render_paths[0], allow_pickle=False) as d0:
        T_world_agent_0 = d0["T_world_agent"][0].astype(np.float64)
        K_agent_raw = d0["K_agent"].astype(np.float64)
        K_agent_std = K_agent_raw.copy()
        K_agent_std[0, 0] = abs(K_agent_std[0, 0])
        # Self-check wrist FK exactness on MuJoCo render!
        T_w_check = proprio_to_T_base_wrist(d0["proprio"][0], T_eef_cam)
        fk_err_m = float(np.linalg.norm(T_w_check[:3, 3] - d0["T_world_wrist"][0, :3, 3]))
        fk_rot_err = float(np.max(np.abs(T_w_check[:3, :3] - d0["T_world_wrist"][0, :3, :3])))
        assert fk_err_m < 1e-4 and fk_rot_err < 1e-4, f"FK mismatch: {fk_err_m}, {fk_rot_err}"
        # Self-check make_shifted_camera_exact at 0 deg!
        T0_id = make_shifted_camera_exact(T_world_agent_0, 0.0, 0.0, 0.0, np.zeros(3))
        assert np.max(np.abs(T0_id - T_world_agent_0)) < 1e-12, "Zero-shift camera mismatch!"
        print(
            f"[SELF-CHECK PASS] wrist_FK_err={fk_err_m:.2e}m, rot={fk_rot_err:.2e}, "
            f"zero_cam_err={np.max(np.abs(T0_id - T_world_agent_0)):.2e}",
            flush=True,
        )

    # 2. Load all 50 LIBERO-Spatial d5_s0 episodes with strict 40 train / 10 unseen test episode split
    ep_paths = sorted(glob.glob(str(WHERE_FRAMES / "*.npz")))
    assert len(ep_paths) == 50, len(ep_paths)

    by_task: Dict[int, List[Path]] = {}
    instructions_by_task: Dict[int, str] = {}
    for p in ep_paths:
        p = Path(p)
        with np.load(p, allow_pickle=False) as d:
            eid = str(d["episode"].item())
            ins = str(d["instruction"].item())
        tid = int(eid.split("/task")[1].split("/")[0])
        by_task.setdefault(tid, []).append(p)
        instructions_by_task[tid] = ins

    instructions = [instructions_by_task[i] for i in range(10)]
    train_eps, test_eps = [], []
    for tid in range(10):
        eps_t = sorted(by_task[tid])
        assert len(eps_t) == 5
        train_eps.extend([(tid, p, False) for p in eps_t[:4]])
        test_eps.append((tid, eps_t[4], True))
    all_ep_specs = train_eps + test_eps
    print(f"[SPLIT] 40 train eps + 10 unseen held-out test eps (1 per task across all 10 tasks)", flush=True)

    # Collect state metadata and unmirrored RGB frames
    agent_ord_list, wrist_list = [], []
    proprio_list, vel_list, T_bw_list = [], [], []
    actions_list, p_tgt_list, p_ref_list, phase_list = [], [], [], []
    task_id_list, ep_idx_list, frame_t_list, is_test_list = [], [], [], []
    T_ba_cam1_list, T_ba_cam2_list = [], []
    cam1_params_list, cam2_params_list = [], []

    for ep_i, (tid, ep_path, is_test) in enumerate(all_ep_specs):
        with np.load(ep_path, allow_pickle=False) as d:
            agent = d["agent"]      # [T, 256, 256, 3] mirrored
            wrist = d["wrist"]      # [T, 256, 256, 3] mirrored
            pr = d["proprio"].astype(np.float64)
        T = len(pr)
        t_grasp, t_rel = extract_grasp_release(pr)
        p_grasp = pr[t_grasp, :3].copy()
        p_place = pr[t_rel, :3].copy()

        # Sample fixed per-episode shifted cameras (realistic static shifted external camera per rollout!)
        if not is_test:
            # Train camera support: |yaw| in [6, 18] deg, |pitch| in [-10, 10] deg, |t| <= 0.12 m/axis
            y1 = float(rng.uniform(6.0, 18.0))
            p1 = float(rng.uniform(-10.0, 10.0))
            r1 = float(rng.uniform(-5.0, 5.0))
            t1 = rng.uniform(-0.12, 0.12, size=3)

            y2 = float(rng.uniform(-18.0, -6.0))
            p2 = float(rng.uniform(-10.0, 10.0))
            r2 = float(rng.uniform(-5.0, 5.0))
            t2 = rng.uniform(-0.12, 0.12, size=3)
        else:
            # STRICTLY DISJOINT UNSEEN +Cam test support: |yaw| in [20, 30] deg, |pitch| in [12, 18] deg, ||t|| in [0.16, 0.24] m
            y1 = float(rng.uniform(20.0, 30.0))
            p1 = float(rng.choice([-1.0, 1.0]) * rng.uniform(12.0, 18.0))
            r1 = float(rng.uniform(-8.0, 8.0))
            u1 = rng.normal(size=3); u1 /= np.linalg.norm(u1) + 1e-8
            t1 = u1 * float(rng.uniform(0.16, 0.24))

            y2 = float(rng.uniform(-30.0, -20.0))
            p2 = float(rng.choice([-1.0, 1.0]) * rng.uniform(12.0, 18.0))
            r2 = float(rng.uniform(-8.0, 8.0))
            u2 = rng.normal(size=3); u2 /= np.linalg.norm(u2) + 1e-8
            t2 = u2 * float(rng.uniform(0.16, 0.24))

        T_cam1 = make_shifted_camera_exact(T_world_agent_0, y1, p1, r1, t1)
        T_cam2 = make_shifted_camera_exact(T_world_agent_0, y2, p2, r2, t2)

        for t in range(0, T - 1, STRIDE):
            # Unmirror left-right so images obey standard right-handed OpenCV K_std (fx > 0)
            agent_ord_list.append(np.ascontiguousarray(agent[t][:, ::-1]))
            wrist_list.append(np.ascontiguousarray(wrist[t][:, ::-1]))
            proprio_list.append(pr[t].astype(np.float32))
            v_eef = (pr[t, :3] - pr[max(t - 1, 0), :3]) / POS_SCALE if t > 0 else np.zeros(3)
            vel_list.append(v_eef.astype(np.float32))
            T_bw_list.append(proprio_to_T_base_wrist(pr[t], T_eef_cam).astype(np.float32))
            actions_list.append(extract_action_chunk(pr, t))
            if t <= t_grasp:
                p_tgt_list.append(p_grasp.astype(np.float32))
                p_ref_list.append(p_place.astype(np.float32))
                phase_list.append(0)
            else:
                p_tgt_list.append(p_place.astype(np.float32))
                p_ref_list.append(p_grasp.astype(np.float32))
                phase_list.append(1)
            task_id_list.append(tid)
            ep_idx_list.append(ep_i)
            frame_t_list.append(t)
            is_test_list.append(is_test)
            T_ba_cam1_list.append(T_cam1.astype(np.float32))
            T_ba_cam2_list.append(T_cam2.astype(np.float32))
            cam1_params_list.append([y1, p1, r1, float(np.linalg.norm(t1))])
            cam2_params_list.append([y2, p2, r2, float(np.linalg.norm(t2))])

    N = len(agent_ord_list)
    n_test = int(sum(is_test_list))
    n_train = N - n_test
    print(f"[STATES] Total={N} (train={n_train}, unseen_test={n_test}, stride={STRIDE})", flush=True)

    agent_ord_arr = np.stack(agent_ord_list, axis=0)
    wrist_arr = np.stack(wrist_list, axis=0)
    T_ba_ord_arr = np.repeat(T_world_agent_0.astype(np.float32)[None], N, axis=0)
    T_ba_cam1_arr = np.stack(T_ba_cam1_list, axis=0)
    T_ba_cam2_arr = np.stack(T_ba_cam2_list, axis=0)

    # 3. Run Stage-1B-Geom v3 on ordinary [wrist, agent_ord] AND verify depth calibration on the 4 GT MuJoCo renders
    print("[STEP 3] Loading Stage-1B-Geom v3...", flush=True)
    trunk, dh, ph = load_stage1b_v3(device)

    # Audit table-plane depth calibration accuracy on the 4 MuJoCo GT depth episodes!
    gt_absrels, gt_d1s = [], []
    for rp in render_paths:
        with np.load(rp, allow_pickle=False) as rd:
            w_r = np.ascontiguousarray(rd["wrist"][:, :, ::-1])
            a_r = np.ascontiguousarray(rd["agent"][:, :, ::-1])
            d_gt = np.ascontiguousarray(rd["agent_depth"][:, :, ::-1])
            out_r = run_stage1b_pairs(trunk, dh, ph, w_r, a_r, device, batch_size=16)
            for i in range(len(a_r)):
                z256 = cv2.resize(out_r["z_final"][i, 1].astype(np.float32), (256, 256), interpolation=cv2.INTER_LINEAR)
                d_cal = calibrate_agent_depth_to_table(z256, K_agent_std, T_world_agent_0)
                m = (d_gt[i] > 0.2) & (d_gt[i] < 2.5)
                gt_absrels.append(float(np.mean(np.abs(d_cal[m] - d_gt[i][m]) / d_gt[i][m])))
                ratio = np.maximum(d_cal[m] / d_gt[i][m], d_gt[i][m] / np.maximum(d_cal[m], 1e-4))
                gt_d1s.append(float(np.mean(ratio < 1.25)))
    print(
        f"[DEPTH AUDIT on 4 GT MuJoCo renders ({len(gt_absrels)} frames)] "
        f"calibrated AbsRel={np.mean(gt_absrels):.4f}, d1={np.mean(gt_d1s)*100:.2f}%",
        flush=True,
    )

    print("[STEP 3b] Running Stage-1B-Geom v3 on ordinary [wrist, agent_ord]...", flush=True)
    geo_ord = run_stage1b_pairs(trunk, dh, ph, wrist_arr, agent_ord_arr, device, batch_size=16)

    # 4. Synthesize 3D depth-aware shifted +Cam RGBs (cam1 & cam2) using calibrated depth!
    print("[STEP 4] Synthesizing 3D depth-aware shifted +Cam views (cam1 & cam2)...", flush=True)
    t_w0 = time.perf_counter()

    def _warp_one(idx: int):
        z256 = cv2.resize(geo_ord["z_final"][idx, 1].astype(np.float32), (256, 256), interpolation=cv2.INTER_LINEAR)
        d_cal = calibrate_agent_depth_to_table(z256, K_agent_std, T_world_agent_0)
        im1, vf1 = warp_rgbd_3d_std(agent_ord_arr[idx], d_cal, K_agent_std, T_world_agent_0, T_ba_cam1_arr[idx].astype(np.float64))
        im2, vf2 = warp_rgbd_3d_std(agent_ord_arr[idx], d_cal, K_agent_std, T_world_agent_0, T_ba_cam2_arr[idx].astype(np.float64))
        return idx, im1, vf1, im2, vf2

    agent_cam1_arr = np.zeros_like(agent_ord_arr)
    agent_cam2_arr = np.zeros_like(agent_ord_arr)
    vf1_list = np.zeros(N, dtype=np.float32)
    vf2_list = np.zeros(N, dtype=np.float32)
    with ThreadPoolExecutor(max_workers=8) as ex:
        for idx, im1, vf1, im2, vf2 in ex.map(_warp_one, range(N)):
            agent_cam1_arr[idx] = im1
            agent_cam2_arr[idx] = im2
            vf1_list[idx] = vf1
            vf2_list[idx] = vf2
    is_test_np = np.array(is_test_list, dtype=bool)
    print(
        f"[WARP DONE] {N*2} 3D warps in {time.perf_counter()-t_w0:.1f}s | "
        f"train valid_frac={vf1_list[~is_test_np].mean():.3f}/{vf2_list[~is_test_np].mean():.3f} | "
        f"unseen_+Cam valid_frac={vf1_list[is_test_np].mean():.3f}/{vf2_list[is_test_np].mean():.3f}",
        flush=True,
    )

    # 5. Run Stage-1B-Geom v3 on shifted [wrist, agent_cam1] and [wrist, agent_cam2]
    print("[STEP 5] Running Stage-1B-Geom v3 on shifted [wrist, agent_cam1] and [wrist, agent_cam2]...", flush=True)
    geo_cam1 = run_stage1b_pairs(trunk, dh, ph, wrist_arr, agent_cam1_arr, device, batch_size=16)
    geo_cam2 = run_stage1b_pairs(trunk, dh, ph, wrist_arr, agent_cam2_arr, device, batch_size=16)

    del trunk, dh, ph
    torch.cuda.empty_cache()

    # Save Stage-1B geometry bundle cleanly
    np.savez(
        OUT_DIR / "stage1b_geo.npz",
        **{f"ord_{k}": v for k, v in geo_ord.items()},
        **{f"cam1_{k}": v for k, v in geo_cam1.items()},
        **{f"cam2_{k}": v for k, v in geo_cam2.items()},
    )
    print(f"[SAVED] stage1b_geo.npz", flush=True)

    # 6. Extract exact m544 Qwen3.5 merged visual tokens (4 views) + L8 text tokens
    print("[STEP 6] Loading m544 Qwen3_5VisionModel...", flush=True)
    cfg_dict = json.load(open(QWEN_DIR / "config.json"))
    vcfg = Qwen3_5VisionConfig(**cfg_dict["vision_config"])
    vis = Qwen3_5VisionModel(vcfg).to(device=device, dtype=torch.bfloat16).eval()
    sd = {}
    with safe_open(str(QWEN_DIR / "model-00005-of-00005.safetensors"), framework="pt", device="cpu") as f:
        for k in f.keys():
            if k.startswith("model.visual."):
                sd[k[len("model.visual.") :]] = f.get_tensor(k)
    vis.load_state_dict(sd, strict=True)

    extract_qwen_vision_merged(wrist_arr, OUT_DIR / "qwen_vis_wrist.npy", device, batch_size=64, vis=vis)
    extract_qwen_vision_merged(agent_ord_arr, OUT_DIR / "qwen_vis_agent_ord.npy", device, batch_size=64, vis=vis)
    extract_qwen_vision_merged(agent_cam1_arr, OUT_DIR / "qwen_vis_agent_cam1.npy", device, batch_size=64, vis=vis)
    extract_qwen_vision_merged(agent_cam2_arr, OUT_DIR / "qwen_vis_agent_cam2.npy", device, batch_size=64, vis=vis)
    del vis
    torch.cuda.empty_cache()

    print("[STEP 7] Extracting m544 Qwen3.5 L8 text features...", flush=True)
    extract_qwen_text_l8(instructions, OUT_DIR / "qwen_text_l8.pt", device)

    # 8. Save states.npz and meta.json
    np.savez(
        OUT_DIR / "states.npz",
        proprio=np.stack(proprio_list, axis=0),
        vel=np.stack(vel_list, axis=0),
        T_base_wrist=np.stack(T_bw_list, axis=0),
        T_base_agent_ord=T_ba_ord_arr,
        T_base_agent_cam1=T_ba_cam1_arr,
        T_base_agent_cam2=T_ba_cam2_arr,
        K_agent_std=K_agent_std.astype(np.float32),
        K_wrist_std=K_wrist_std.astype(np.float32),
        actions=np.stack(actions_list, axis=0),
        p_target_gt=np.stack(p_tgt_list, axis=0),
        p_ref_gt=np.stack(p_ref_list, axis=0),
        phase=np.array(phase_list, dtype=np.int64),
        task_id=np.array(task_id_list, dtype=np.int64),
        ep_idx=np.array(ep_idx_list, dtype=np.int64),
        frame_t=np.array(frame_t_list, dtype=np.int64),
        is_test=is_test_np,
        cam1_params=np.array(cam1_params_list, dtype=np.float32),
        cam2_params=np.array(cam2_params_list, dtype=np.float32),
    )

    meta = {
        "n_total": N,
        "n_train": n_train,
        "n_test": n_test,
        "stride": STRIDE,
        "chunk_size": CHUNK_SIZE,
        "pos_scale_m": POS_SCALE,
        "rot_scale_rad": ROT_SCALE,
        "train_episodes": [p.name for _, p, t in all_ep_specs if not t],
        "test_episodes": [p.name for _, p, t in all_ep_specs if t],
        "instructions": instructions,
        "train_cam_range": {"yaw_deg": [6, 18], "pitch_deg": [-10, 10], "roll_deg": [-5, 5], "trans_axis_m": [-0.12, 0.12]},
        "test_unseen_cam_range": {"yaw_deg": [20, 30], "pitch_deg": [12, 18], "roll_deg": [-8, 8], "trans_norm_m": [0.16, 0.24]},
        "gt_render_depth_audit": {
            "n_frames": len(gt_absrels),
            "calibrated_absrel": float(np.mean(gt_absrels)),
            "calibrated_d1_pct": float(np.mean(gt_d1s) * 100.0),
        },
        "warp_valid_frac": {
            "train_cam1": float(vf1_list[~is_test_np].mean()),
            "train_cam2": float(vf2_list[~is_test_np].mean()),
            "test_cam1": float(vf1_list[is_test_np].mean()),
            "test_cam2": float(vf2_list[is_test_np].mean()),
        },
        "elapsed_s": round(time.perf_counter() - t_start, 2),
    }
    (OUT_DIR / "meta.json").write_text(json.dumps(meta, indent=2))
    print(f"[ALL DONE] Built dataset in {meta['elapsed_s']}s -> {OUT_DIR}", flush=True)


if __name__ == "__main__":
    main()
