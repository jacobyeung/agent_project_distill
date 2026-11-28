#!/usr/bin/env python3
"""End-to-End Fast-Falsification Benchmark & Latency Profiler for `QMGToSE3SlotBridge`.

Wires:
  `QwenMicroGrounder` (`ab_768_premerge_lora_last2` & `ab_640_premerge_lora_last2`, ZERO SAM 3)
    -> Native `Stage-1B-Geom v3` (`ckpt_best.pt`, `da3_metric_exported=False`, ZERO `da3_metric`)
    -> `QMGToSE3SlotBridge` (`DifferentiableMasklet3DLifter` + `SE3PrecisionBeliefFuser`, `R Sigma R^T`)

Evaluates strictly on the EXACT 22 unseen K1 `eval_dev` rooms (25 captures, ZERO `K1-heldout`
or `DEV-MASK 117` overlap, `ZeroLeakSplitGuard` verified):
  A. Single-View 3D Lifting (`manifest_train_dev.jsonl`, n=733: 292 micro <1%, 219 ord, 220 empty)
     - Native `Stage-1B v3` `z_final` (20x20) vs DualDPT-guided `z_hi` (280x280, still zero `da3_metric`)
     - Eroded `28x28` mask + Cauchy IRLS vs uniform box mask (depth edge-bleeding ablation)
     - Oracle GT depth (`320x240`) + QMG mask (isolating 2D mask error vs native depth error)
     - Oracle GT box+mask + native `Stage-1B v3` depth (isolating pure native depth error)
  B. Multi-View `SE(3)` Precision-Weighted Belief Fusion (real multi-view query tracks across all
     22 unseen `eval_dev` rooms, including `<1%` micro tracks, mixed visible+empty views, and
     room-level empty hard negatives — BOTH pose-free native Stage-1B v3 poses AND odometry poses!)
  C. Exact `BS3` Physical Viewpoint-Change Pairs (`multiview_eval_dev.jsonl`: 115 pairs, 408/419
     shared instances with `baseline >= 0.35m` or `rot >= 15 deg`, direct apples-to-apples vs
     `BS3-DA3`'s 0.4468 m mean / 0.3259 m median!)
  D. Batch-1 GPU Latency & Peak VRAM Profiling on RTX 6000 Ada (`QMG + 3D Lift + SE(3) Fusion`).
"""
from __future__ import annotations

import json
import math
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image
import torch
import torch.nn as nn
import torch.nn.functional as F
from safetensors import safe_open

ROOT = Path("/scratch/jjyeung/orch_home_distill")
WORK = ROOT / "work_qmg_se3_bridge"
QMG_DIR = ROOT / "work_qwen_micro_grounder"
QMG_CACHE = QMG_DIR / "cache"
BS3_DATA = ROOT / "work_bs3_slots_probe" / "probe_data"
STAGE1B_MASK_DIR = ROOT / "stage1b_mask_targets"
STAGE1B_V3_CKPT = ROOT / "spatial_v2" / "runs" / "stage1b_geom_v1" / "v3" / "ckpt_best.pt"
QWEN_DIR = ROOT / "work_vla_where_cache" / "m544_full_weights"

for _p in (str(ROOT), str(WORK), str(QMG_DIR), str(ROOT / "work_c2_mask_targets")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from bridge import (  # noqa: E402
    QMGSE3BridgeConfig,
    QMGToSE3SlotBridge,
    smooth_spd3_principal_extents,
    transform_se3_points_and_cov,
)
from model import (  # noqa: E402
    QwenMergerAdapter,
    QwenMicroGrounder,
    QwenMicroGrounderConfig,
    cxcywh_to_xyxy,
    xyxy_to_cxcywh,
)
from train_eval import (  # noqa: E402
    QwenLast2BlocksLoRA,
    box_1000_to_xyxy,
    calibrate_threshold_for_fpr,
    compute_auroc,
    load_jsonl,
)
from split_guard import load_verified_k1_train_and_dev_split  # noqa: E402
from spatial_v2.data_k1_local import (  # noqa: E402
    IMAGENET_MEAN,
    IMAGENET_STD,
    _load_rgb_tensor,
    _masked_downsample_depth,
    _scale_intrinsics,
)
from spatial_v2.eval_stage1a import compute_clip_geometry_metrics  # noqa: E402
from spatial_v2.eval_stage1b_geom import load_stage1b_deployable_model  # noqa: E402
from spatial_v2.geo_heads import compute_gravity_leveled_poses  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers: K1 GT Instance Extraction & Metrics
# ---------------------------------------------------------------------------


def _inst_gt_3d(
    inst_hw: np.ndarray,
    depth_hw: np.ndarray,
    K_hw: np.ndarray,
    c2w: np.ndarray,
    iid: int,
    obb_c: Optional[np.ndarray],
    obb_l: Optional[np.ndarray],
) -> Optional[Dict[str, Any]]:
    """Compute K1 GT visible-surface 3D centroid (camera & world) + OBB center/extents."""
    h, w = inst_hw.shape
    mask = inst_hw == iid
    n_px = int(mask.sum())
    if n_px < 8:
        return None
    ys, xs = np.where(mask)
    x1, x2 = float(xs.min()) / float(w), float(xs.max() + 1) / float(w)
    y1, y2 = float(ys.min()) / float(h), float(ys.max() + 1) / float(h)

    d = depth_hw[mask]
    valid = np.isfinite(d) & (d > 0.10) & (d < 15.0)
    if int(valid.sum()) < 6:
        return None
    xv = xs[valid].astype(np.float64) + 0.5
    yv = ys[valid].astype(np.float64) + 0.5
    zv = d[valid].astype(np.float64)

    fx, fy = float(K_hw[0, 0]), float(K_hw[1, 1])
    px, py = float(K_hw[0, 2]), float(K_hw[1, 2])
    if abs(fx) < 1e-3 or abs(fy) < 1e-3:
        return None

    pts_cam = np.stack([(xv - px) * zv / fx, (yv - py) * zv / fy, zv], axis=-1)
    c_cam_surf = np.median(pts_cam, axis=0)
    R_c2w = c2w[:3, :3].astype(np.float64)
    t_c2w = c2w[:3, 3].astype(np.float64)
    c_world_surf = R_c2w @ c_cam_surf + t_c2w
    if not np.isfinite(c_world_surf).all():
        return None

    R_w2c = R_c2w.T
    t_w2c = -(R_w2c @ t_c2w)
    has_obb = (
        obb_c is not None
        and obb_l is not None
        and np.isfinite(obb_c).all()
        and np.isfinite(obb_l).all()
        and np.all(obb_l > 1e-4)
    )
    if has_obb:
        c_world_obb = obb_c.astype(np.float64)
        c_cam_obb = R_w2c @ c_world_obb + t_w2c
        ext_sorted = np.sort(obb_l.astype(np.float64))  # ascending (L0 <= L1 <= L2)
    else:
        c_world_obb = c_world_surf
        c_cam_obb = c_cam_surf
        ext_sorted = np.sort(np.percentile(pts_cam, 95, axis=0) - np.percentile(pts_cam, 5, axis=0))

    return {
        "iid": int(iid),
        "n_px": n_px,
        "area_frac": float(n_px) / float(h * w),
        "box_xyxy": (x1, y1, x2, y2),
        "box_cxcywh": (0.5 * (x1 + x2), 0.5 * (y1 + y2), max(1e-3, x2 - x1), max(1e-3, y2 - y1)),
        "c_cam_surf": c_cam_surf.astype(np.float32),
        "c_world_surf": c_world_surf.astype(np.float32),
        "c_cam_obb": c_cam_obb.astype(np.float32),
        "c_world_obb": c_world_obb.astype(np.float32),
        "obb_ext_sorted": ext_sorted.astype(np.float32),
        "has_obb": bool(has_obb),
    }


def _box_iou_xyxy(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
    inter = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    ua = max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))
    ub = max(1e-6, (b[2] - b[0]) * (b[3] - b[1]))
    return float(inter / max(1e-6, ua + ub - inter))


def _summarize_errors(errs: Sequence[float]) -> Dict[str, Any]:
    if not errs:
        return {"n": 0, "mean": float("nan"), "median": float("nan"), "p75": float("nan"), "rec_030": 0.0, "rec_050": 0.0, "rec_100": 0.0}
    arr = np.asarray(errs, dtype=np.float64)
    return {
        "n": int(arr.size),
        "mean": round(float(np.mean(arr)), 4),
        "median": round(float(np.median(arr)), 4),
        "p75": round(float(np.percentile(arr, 75)), 4),
        "rec_030": round(float(np.mean(arr <= 0.30)), 4),
        "rec_050": round(float(np.mean(arr <= 0.50)), 4),
        "rec_100": round(float(np.mean(arr <= 1.00)), 4),
    }


def _w2c_from_c2w(c2w: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    R_c2w = c2w[..., :3, :3].astype(np.float64)
    t_c2w = c2w[..., :3, 3].astype(np.float64)
    R_w2c = np.swapaxes(R_c2w, -1, -2)
    t_w2c = -np.einsum("...ij,...j->...i", R_w2c, t_c2w)
    return R_w2c.astype(np.float32), t_w2c.astype(np.float32)


def _canonical_transform_for_frames(c2w_sel: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return `(R_canon [V,3,3], t_canon [V,3], T_world_to_canon [4,4])` matching `data_k1_local.py`."""
    R_w2c, t_w2c = _w2c_from_c2w(c2w_sel)
    z_world = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    grav_cam = np.einsum("vij,j->vi", R_w2c.astype(np.float64), z_world)
    grav_cam = grav_cam / np.linalg.norm(grav_cam, axis=-1, keepdims=True).clip(min=1e-7)
    rc, tc = compute_gravity_leveled_poses(
        torch.from_numpy(R_w2c).unsqueeze(0),
        torch.from_numpy(t_w2c).unsqueeze(0),
        torch.from_numpy(grav_cam.astype(np.float32)).unsqueeze(0)[:, 0],
    )
    rc_np = rc.squeeze(0).numpy().astype(np.float64)
    tc_np = tc.squeeze(0).numpy().astype(np.float64)
    R_wc = rc_np[0].T @ R_w2c[0].astype(np.float64)
    t_wc = rc_np[0].T @ (t_w2c[0].astype(np.float64) - tc_np[0])
    T_wc = np.eye(4, dtype=np.float64)
    T_wc[:3, :3] = R_wc
    T_wc[:3, 3] = t_wc
    return rc_np.astype(np.float32), tc_np.astype(np.float32), T_wc.astype(np.float32)


# ---------------------------------------------------------------------------
# Step 1: Run Native Stage-1B-Geom v3 (`da3_metric_exported=False`) on 25 eval_dev captures
# ---------------------------------------------------------------------------


@torch.no_grad()
def run_stage1b_geom_v3_on_captures(
    eval_caps: List[str],
    cap_to_rec: Dict[str, Any],
    needed_frames_by_cap: Dict[str, List[int]],
    device: torch.device,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """Run deployable `Stage-1B-Geom v3` (`da3_metric_exported=False`) on each capture's frames.

    Uses a read-only forward hook on `trunk.da3.head` (ZERO edits to `spatial_v2/`) to also
    capture the already-computed 280x280 relative DualDPT depth `rel_depth_full` so we can
    construct `z_hi = rel_depth_full * bilinear_upsample(z_final / z_rel)` (still 100% native
    `da3_metric_exported=False`!) and compare against 20x20 `z_final`.
    """
    t0 = time.perf_counter()
    print(f"[STAGE1B] Loading deployable Stage-1B-Geom v3 from {STAGE1B_V3_CKPT} (da3_metric_exported=False)...", flush=True)
    trunk, depth_head, pose_head, load_meta = load_stage1b_deployable_model(
        device=device, ckpt_path=STAGE1B_V3_CKPT, compute_hashes=False
    )
    assert trunk.da3_metric is None and not load_meta["da3_metric_exported"], "da3_metric MUST be absent!"

    # Read-only hook on trunk.da3.head to record already-computed 280x280 rel_depth_full
    captured_rel: Dict[str, torch.Tensor] = {}

    def _head_hook(_mod: nn.Module, _inp: Any, out: Any) -> None:
        captured_rel["depth"] = out.depth.detach().float()
        captured_rel["conf"] = out.depth_conf.detach().float()

    hook_h = trunk.da3.head.register_forward_hook(_head_hook)

    grid_h, grid_w = 20, 20
    img_h, img_w = grid_h * 14, grid_w * 14  # 280x280 native DA3 grid

    cap_geom: Dict[str, Dict[str, Any]] = {}
    geom_diag_raw: List[Dict[str, float]] = []
    geom_diag_fix: List[Dict[str, float]] = []

    try:
        for cid in eval_caps:
            rec = cap_to_rec[cid]
            frames = sorted(needed_frames_by_cap[cid])
            n_f = len(frames)
            with np.load(rec.gt_path, allow_pickle=False) as z:
                depth_all = z["depth"][frames]  # [V, H_d, W_d]
                c2w_all = z["c2w"][frames]      # [V, 4, 4]
                K_all = (
                    z["K_frames"][frames]
                    if "K_frames" in z.files
                    else np.broadcast_to(z["K"], (32, 3, 3))[frames].copy()
                )
            src_h, src_w = depth_all.shape[1], depth_all.shape[2]
            K_fine_np = _scale_intrinsics(K_all, src_h, src_w, grid_h, grid_w)  # [V, 3, 3]
            K_hi_np = _scale_intrinsics(K_all, src_h, src_w, img_h, img_w)      # [V, 3, 3]
            depth_gt_20, depth_val_20 = _masked_downsample_depth(depth_all, grid_h, grid_w)
            rot_gt_c, trans_gt_c, T_w_to_canon_gt = _canonical_transform_for_frames(c2w_all)

            paths = [rec.anchor_frame_paths[f] for f in frames]
            rgb_da3 = _load_rgb_tensor(paths, img_h, img_w, IMAGENET_MEAN, IMAGENET_STD).unsqueeze(0).to(device)
            K_fine_t = torch.from_numpy(K_fine_np).unsqueeze(0).to(device)
            vm_t = torch.ones((1, n_f), dtype=torch.bool, device=device)

            # Run Stage-1B-Geom v3 in a single multi-view pass (n_f <= 26 fits easily in 49GB RTX 6000 Ada)
            captured_rel.clear()
            with torch.amp.autocast("cuda", dtype=torch.bfloat16):
                tout = trunk(rgb_da3, view_mask=vm_t)
            rel_full = captured_rel["depth"]  # [1, V, 280, 280]
            rel_conf_full = captured_rel["conf"]

            geo_raw = pose_head(tout, depth_head, K_supplied=None, view_mask=vm_t)
            geo_fix = pose_head(tout, depth_head, K_supplied=K_fine_t, K_ref_hw=(grid_h, grid_w), view_mask=vm_t)

            # Construct DualDPT-guided 280x280 native metric depth: z_hi = rel_full * upsample(z_final / z_rel)
            def _build_z_hi(geo_o: Any) -> torch.Tensor:
                ratio_20 = (geo_o.z_final.float() / geo_o.z_rel.float().clamp(min=1e-4)).clamp(min=0.05, max=50.0)
                ratio_hi = F.interpolate(
                    ratio_20.reshape(n_f, 1, grid_h, grid_w),
                    size=(img_h, img_w),
                    mode="bilinear",
                    align_corners=False,
                ).reshape(1, n_f, img_h, img_w)
                return (rel_full * ratio_hi).clamp(min=0.10, max=15.0)

            z_hi_raw = _build_z_hi(geo_raw)
            z_hi_fix = _build_z_hi(geo_fix)

            # Compute exact Stage-1B v3 geometry diagnostics on these 25 eval_dev captures
            R_w2c_gt, _ = _w2c_from_c2w(c2w_all)
            grav_gt = np.einsum("vij,j->vi", R_w2c_gt.astype(np.float64), np.array([0.0, 0.0, 1.0]))
            grav_gt = (grav_gt / np.linalg.norm(grav_gt, axis=-1, keepdims=True).clip(min=1e-7)).astype(np.float32)
            lfx_gt = np.log(np.clip(np.abs(K_all[:, 0, 0]) / float(src_w), 0.1, 10.0)).astype(np.float32)

            for tag, geo_o, dst in (("raw", geo_raw, geom_diag_raw), ("fovfix", geo_fix, geom_diag_fix)):
                m = compute_clip_geometry_metrics(
                    rot_pred=geo_o.pose_out.rot_canon[0],
                    trans_pred=geo_o.pose_out.trans_canon[0],
                    depth_pred=geo_o.z_final[0],
                    gravity_pred=geo_o.pose_out.gravity[0],
                    log_fx_w_pred=geo_o.pose_out.log_fx_w[0],
                    rot_gt=torch.from_numpy(rot_gt_c),
                    trans_gt=torch.from_numpy(trans_gt_c),
                    depth_gt=torch.from_numpy(depth_gt_20),
                    depth_valid=torch.from_numpy(depth_val_20),
                    gravity_gt=torch.from_numpy(grav_gt),
                    log_fx_w_gt=torch.from_numpy(lfx_gt),
                    view_mask=torch.ones(n_f, dtype=torch.bool),
                )
                dst.append(m)

            cap_geom[cid] = {
                "frames": frames,
                "frame_to_pos": {f: i for i, f in enumerate(frames)},
                "src_hw": (src_h, src_w),
                "depth_gt_full": depth_all.astype(np.float32),       # [V, H_d, W_d]
                "K_gt_full": K_all.astype(np.float32),               # [V, 3, 3]
                "c2w_gt": c2w_all.astype(np.float32),                # [V, 4, 4]
                "rot_gt_canon": rot_gt_c,                            # [V, 3, 3]
                "trans_gt_canon": trans_gt_c,                        # [V, 3]
                "T_w_to_canon_gt": T_w_to_canon_gt,                  # [4, 4]
                # Native Stage-1B v3 outputs (CPU float32)
                "z_final_raw": geo_raw.z_final[0].cpu().numpy(),     # [V, 20, 20]
                "z_final_fix": geo_fix.z_final[0].cpu().numpy(),     # [V, 20, 20]
                "z_hi_raw": z_hi_raw[0].cpu().numpy(),               # [V, 280, 280]
                "z_hi_fix": z_hi_fix[0].cpu().numpy(),               # [V, 280, 280]
                "z_conf_20": geo_raw.z_rel_conf[0].cpu().numpy(),    # [V, 20, 20]
                "z_conf_hi": rel_conf_full[0].cpu().numpy(),         # [V, 280, 280]
                "sigma_20": geo_raw.depth_out.sigma_depth[0].cpu().numpy(),  # [V, 20, 20]
                "K_pred_20": geo_raw.K_eff_fine[0].cpu().numpy(),    # [V, 3, 3] (on 20x20)
                "K_fix_20": geo_fix.K_eff_fine[0].cpu().numpy(),     # [V, 3, 3] (on 20x20)
                "rot_pred_raw": geo_raw.pose_out.rot_canon[0].cpu().numpy(),     # [V, 3, 3]
                "trans_pred_raw": geo_raw.pose_out.trans_canon[0].cpu().numpy(), # [V, 3]
                "rot_pred_fix": geo_fix.pose_out.rot_canon[0].cpu().numpy(),     # [V, 3, 3]
                "trans_pred_fix": geo_fix.pose_out.trans_canon[0].cpu().numpy(), # [V, 3]
            }
    finally:
        hook_h.remove()

    def _agg_geom(recs: List[Dict[str, float]]) -> Dict[str, float]:
        keys = ("absrel", "si_absrel", "delta1", "scale_ratio", "rot_med_deg", "rot_mean_deg", "trans_dir_med_deg", "gravity_err_deg", "fov_rel_err_pct")
        return {k: round(float(np.mean([r[k] for r in recs if math.isfinite(r[k])])), 4) for k in keys}

    diag = {
        "n_captures": len(eval_caps),
        "total_frames": sum(len(v) for v in needed_frames_by_cap.values()),
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "da3_metric_exported": False,
        "eval_dev_raw": _agg_geom(geom_diag_raw),
        "eval_dev_fovfix": _agg_geom(geom_diag_fix),
    }
    print(
        f"[STAGE1B] Done {diag['n_captures']} caps ({diag['total_frames']} frames) in {diag['elapsed_sec']}s | "
        f"raw d1={diag['eval_dev_raw']['delta1']*100:.1f}% absrel={diag['eval_dev_raw']['absrel']:.3f} "
        f"rot={diag['eval_dev_raw']['rot_med_deg']:.2f}deg grav={diag['eval_dev_raw']['gravity_err_deg']:.2f}deg | "
        f"fovfix d1={diag['eval_dev_fovfix']['delta1']*100:.1f}%",
        flush=True,
    )

    # Free GPU memory before loading Qwen ViT / QMG (we'll re-profile Stage-1B latency separately if needed)
    del trunk, depth_head, pose_head
    torch.cuda.empty_cache()
    return cap_geom, diag


# ---------------------------------------------------------------------------
# Step 2: Load QwenMicroGrounder + Extract Missing BS3 Frames via Native m544 ViT
# ---------------------------------------------------------------------------


@torch.no_grad()
def extract_extra_qwen_features(
    extra_paths: List[str],
    res: int,
    device: torch.device,
) -> Dict[str, Dict[str, np.ndarray]]:
    """Run native `m544` `Qwen3_5VisionModel` on extra `eval_dev` frames not in QMG cache (returns CPU fp16)."""
    if not extra_paths:
        return {}
    from transformers.models.qwen3_5.modeling_qwen3_5 import (
        Qwen3_5VisionConfig,
        Qwen3_5VisionModel,
        get_vision_bilinear_indices_and_weights,
        get_vision_cu_seqlens,
        get_vision_position_ids,
    )
    from cache_qwen_features import pack_qwen_patches_batch, unshuffle_premerge_batch

    t0 = time.perf_counter()
    print(f"[QWEN-VIT] Encoding {len(extra_paths)} extra eval_dev BS3 frames at {res}x{res}...", flush=True)
    cfg_dict = json.load(open(QWEN_DIR / "config.json"))
    vcfg = Qwen3_5VisionConfig(**cfg_dict["vision_config"])
    vis = Qwen3_5VisionModel(vcfg).to(device=device, dtype=torch.bfloat16).eval()
    sd = {}
    with safe_open(str(QWEN_DIR / "model-00005-of-00005.safetensors"), framework="pt", device="cpu") as f:
        for k in f.keys():
            if k.startswith("model.visual."):
                sd[k[len("model.visual.") :]] = f.get_tensor(k)
    vis.load_state_dict(sd, strict=True)

    h2 = w2 = res // 16
    hm = wm = h2 // 2
    bs = 4 if res >= 768 else 8
    pos_cache: Dict[int, Tuple] = {}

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
            pos_cache[cur_b] = (pe, cu, (emb.cos().to(torch.bfloat16), emb.sin().to(torch.bfloat16)))
        return pos_cache[cur_b]

    out: Dict[str, Dict[str, np.ndarray]] = {}
    for st in range(0, len(extra_paths), bs):
        batch_p = extra_paths[st : st + bs]
        cur_b = len(batch_p)
        imgs_res = []
        imgs_384 = []
        for p in batch_p:
            with Image.open(p) as im:
                im_rgb = im.convert("RGB")
                imgs_res.append(np.asarray(im_rgb.resize((res, res), Image.BILINEAR), dtype=np.float32))
                imgs_384.append(np.asarray(im_rgb.resize((384, 384), Image.BILINEAR), dtype=np.uint8).transpose(2, 0, 1))
        arr = torch.from_numpy(np.stack(imgs_res, axis=0)).permute(0, 3, 1, 2).to(device=device, dtype=torch.bfloat16)
        arr = arr / 127.5 - 1.0  # exact Qwen mean=0.5 std=0.5
        xb, _ = pack_qwen_patches_batch(arr, patch_size=16, m_size=2)
        pe, cu, pos_emb = get_pos(cur_b)

        hs = vis.patch_embed(xb) + pe
        x17 = x24 = None
        for i, blk in enumerate(vis.blocks):
            hs = blk(hs, cu_seqlens=cu, position_embeddings=pos_emb)
            if i == 17:
                x17 = unshuffle_premerge_batch(hs, cur_b, hm, wm).to(torch.float16).cpu().numpy()
            if i == 24:
                x24 = unshuffle_premerge_batch(hs, cur_b, hm, wm).to(torch.float16).cpu().numpy()
                break
        assert x17 is not None and x24 is not None
        for bi_i, p in enumerate(batch_p):
            out[p] = {"x17": x17[bi_i], "x24": x24[bi_i], "rgb_384": imgs_384[bi_i]}

    del vis, sd
    torch.cuda.empty_cache()
    print(f"[QWEN-VIT] Encoded {len(out)} extra frames in {time.perf_counter() - t0:.1f}s.", flush=True)
    return out


class QMGInferenceRunner:
    """Loads a trained `QwenMicroGrounder` checkpoint (`ab_768_premerge_lora_last2` or `ab_640_premerge_lora_last2`)
    and runs batched inference on `(image_path, query_text)` pairs using cached + extra native Qwen features.
    """

    def __init__(
        self,
        run_name: str,
        extra_vis: Dict[str, Dict[str, np.ndarray]],
        device: torch.device,
    ) -> None:
        self.run_name = run_name
        self.device = device
        self.extra_vis = extra_vis
        run_dir = QMG_DIR / "runs" / run_name
        self.summary = json.loads((run_dir / "summary.json").read_text())
        args = self.summary["args"]
        self.res = int(args["res"])
        self.h2 = self.w2 = self.res // 16
        self.text_layer = str(args["text_layer"])
        self.tau_published = float(self.summary["eval_dev"]["tau"])

        meta = json.loads((QMG_CACHE / "meta.json").read_text())
        self.img_to_idx = {p: i for i, p in enumerate(meta["unique_images"])}
        self.x17_mm = np.load(str(QMG_CACHE / f"vis_{self.res}_x17.npy"), mmap_mode="r")
        self.x24_mm = np.load(str(QMG_CACHE / f"vis_{self.res}_x24.npy"), mmap_mode="r")
        self.rgb_mm = np.load(str(QMG_CACHE / "rgb_384.npy"), mmap_mode="r")
        self.text_cache: Dict[str, Dict[str, torch.Tensor]] = torch.load(
            QMG_CACHE / "text_qwen_cache.pt", map_location="cpu", weights_only=True
        )
        tail_sd = torch.load(QMG_CACHE / "qwen_vis_tail.pt", map_location="cpu", weights_only=True)

        cfg = QwenMicroGrounderConfig(
            d_model=int(args["d_model"]),
            d_fpn=int(args["d_fpn"]),
            dropout=float(args["dropout"]),
            text_noise_std=0.0,
            use_roi_refine=not bool(args["no_roi_refine"]),
            feature_mode=str(args["feature_mode"]),
            use_mid_tap=not bool(args["no_mid_tap"]),
            use_rgb_stem=not bool(args["no_rgb_stem"]),
            use_dual_text=("+" in self.text_layer),
            merger_lora_rank=int(args["merger_lora_rank"]),
        )
        self.model = QwenMicroGrounder(cfg).to(device).eval()
        self.merger = QwenMergerAdapter(1152, 4096, lora_rank=int(args["merger_lora_rank"])).to(
            device=device, dtype=torch.bfloat16
        ).eval()
        self.merger.load_from_tail_sd(tail_sd["merger"])
        self.last2 = QwenLast2BlocksLoRA(tail_sd, self.h2, self.w2, lora_rank=16).to(
            device=device, dtype=torch.bfloat16
        ).eval()

        ckpt = torch.load(run_dir / "best_ckpt.pt", map_location="cpu", weights_only=True)
        self.model.load_state_dict(ckpt["model"], strict=True)
        if ckpt.get("merger") is not None:
            self.merger.load_state_dict(ckpt["merger"], strict=True)
        if ckpt.get("last2") is not None:
            self.last2.load_state_dict(ckpt["last2"], strict=True)

        # Ensure LoRA params match forward expectations
        for mod in (self.merger, self.last2):
            for n, p in mod.named_parameters():
                if "lora_" in n:
                    p.data = p.data.float()

        # Also calibrate a strict <=2.0% calib-FPR threshold on thresh_calib for ab_640 if needed
        self.tau_strict = self.tau_published

    @torch.no_grad()
    def predict_pairs(
        self,
        pairs: List[Tuple[str, str]],
        batch_size: int = 16,
    ) -> Dict[Tuple[str, str], Dict[str, Any]]:
        """Run batched QMG inference on unique `(image_path, query_text)` pairs.

        Returns per-pair dict with numpy arrays:
          - `presence_logit`: float
          - `p_present`: float
          - `boxes_cxcywh`: `[K, 4]` float32
          - `boxes_xyxy`: `[K, 4]` float32
          - `peak_scores`: `[K]` float32
          - `mask_logits_28`: `[K, 28, 28]` float16 (compact RAM!)
        """
        unique_pairs = list(dict.fromkeys(pairs))
        results: Dict[Tuple[str, str], Dict[str, Any]] = {}
        dual = "+" in self.text_layer
        la, lb = self.text_layer.split("+") if dual else (self.text_layer, "")
        target_hr = self.h2 * 8

        for st in range(0, len(unique_pairs), batch_size):
            sub = unique_pairs[st : st + batch_size]
            bsz = len(sub)
            x24_l, x17_l, rgb_l = [], [], []
            for p, _ in sub:
                if p in self.img_to_idx:
                    idx = self.img_to_idx[p]
                    x24_l.append(np.array(self.x24_mm[idx], copy=True))
                    x17_l.append(np.array(self.x17_mm[idx], copy=True))
                    rgb_l.append(np.array(self.rgb_mm[idx], copy=True))
                else:
                    ex = self.extra_vis[p]
                    x24_l.append(ex["x24"])
                    x17_l.append(ex["x17"])
                    rgb_l.append(ex["rgb_384"])

            x24 = torch.from_numpy(np.stack(x24_l, axis=0)).to(device=self.device, dtype=torch.bfloat16)
            x17 = torch.from_numpy(np.stack(x17_l, axis=0)).to(device=self.device, dtype=torch.bfloat16)
            rgb = torch.from_numpy(np.stack(rgb_l, axis=0)).float().to(self.device) / 127.5 - 1.0
            if rgb.shape[2] != target_hr:
                rgb = F.interpolate(rgb, size=(target_hr, target_hr), mode="bilinear", align_corners=False)
            rgb = rgb.to(torch.bfloat16)

            seqs_a = [self.text_cache[q][la] for _, q in sub]
            seqs_b = [self.text_cache[q][lb] for _, q in sub] if dual else None
            max_l = max(s.shape[0] for s in seqs_a)
            t_tok = torch.zeros((bsz, max_l, 4096), dtype=torch.float16)
            t_aux = torch.zeros((bsz, max_l, 4096), dtype=torch.float16) if dual else None
            t_mask = torch.zeros((bsz, max_l), dtype=torch.bool)
            for bi, sa in enumerate(seqs_a):
                l = sa.shape[0]
                t_tok[bi, :l] = sa
                t_mask[bi, :l] = True
                if dual and seqs_b is not None:
                    t_aux[bi, :l] = seqs_b[bi]

            t_tok = t_tok.to(device=self.device, dtype=torch.bfloat16)
            t_aux = t_aux.to(device=self.device, dtype=torch.bfloat16) if dual else None
            t_mask = t_mask.to(device=self.device)

            with torch.amp.autocast("cuda", dtype=torch.bfloat16):
                x26 = self.last2(x24)
                vis_m = self.merger.forward_postmerge(x26)
                out = self.model(
                    x26,
                    t_tok,
                    t_mask,
                    vis_mid=x17,
                    vis_merged=vis_m,
                    rgb_hr=rgb,
                    text_tokens_aux=t_aux,
                    gt_boxes_cxcywh=None,
                )

            plog = out["presence_logit"].float().cpu().numpy()
            ppres = torch.sigmoid(out["presence_logit"].float()).cpu().numpy()
            bcx = out["topk_boxes_cxcywh"].float().cpu().numpy()
            bxy = out["topk_boxes_xyxy"].float().cpu().numpy()
            pks = out["topk_peak_scores"].float().cpu().numpy()
            ml28 = out["topk_mask_logits_28"].float().cpu().numpy().astype(np.float16)

            for bi, key in enumerate(sub):
                results[key] = {
                    "presence_logit": float(plog[bi]),
                    "p_present": float(ppres[bi]),
                    "boxes_cxcywh": bcx[bi],
                    "boxes_xyxy": bxy[bi],
                    "peak_scores": pks[bi],
                    "mask_logits_28": ml28[bi],
                }
        return results

    def calibrate_strict_tau(self, calib_rows: List[Dict[str, Any]], target_fpr: float = 0.020) -> float:
        pairs = [(r["image_path"], r["query_text"]) for r in calib_rows]
        preds = self.predict_pairs(pairs)
        scores = np.array([preds[(r["image_path"], r["query_text"])]["p_present"] for r in calib_rows], dtype=np.float64)
        labels = np.array([int(r["is_present"]) for r in calib_rows], dtype=np.int32)
        tau, cfpr, ctpr = calibrate_threshold_for_fpr(scores, labels, target_fpr=target_fpr)
        self.tau_strict = float(tau)
        print(
            f"[CALIB {self.run_name}] target_fpr={target_fpr:.3f} -> tau={tau:.4f} "
            f"(calib_fpr={cfpr*100:.2f}%, calib_tpr={ctpr*100:.2f}%, pub_tau={self.tau_published:.4f})",
            flush=True,
        )
        return float(tau)


# ---------------------------------------------------------------------------
# Step 3: Benchmark A (Single-View), Benchmark B (Multi-View), Benchmark C (BS3 Pairs)
# ---------------------------------------------------------------------------


@torch.no_grad()
def evaluate_single_view_3d(
    dev_rows: List[Dict[str, Any]],
    qmg_preds: Dict[Tuple[str, str], Dict[str, Any]],
    cap_geom: Dict[str, Dict[str, Any]],
    cap_inst_gt: Dict[Tuple[str, int, int], Dict[str, Any]],
    row_to_iid: Dict[int, int],
    row_gt_masks28: Dict[int, np.ndarray],
    bridge: QMGToSE3SlotBridge,
    tau: float,
    device: torch.device,
) -> Dict[str, Any]:
    """Benchmark A: Single-View 3D Lifting across all 733 eval_dev rows (292 micro, 219 ord, 220 empty)."""
    # Evaluate Empty-Frame FPR & AUROC first (invariant across depth modes)
    all_scores = np.array([qmg_preds[(r["image_path"], r["query_text"])]["p_present"] for r in dev_rows], dtype=np.float64)
    all_labels = np.array([int(r["is_present"]) for r in dev_rows], dtype=np.int32)
    auroc = compute_auroc(all_scores, all_labels)
    empty_mask = all_labels == 0
    empty_fp = int((all_scores[empty_mask] >= tau).sum())
    empty_fpr = float(empty_fp / max(1, int(empty_mask.sum())))

    # Depth / mask ablation modes
    modes = [
        ("s1b_v3_z20_raw", "z_final_raw", "K_pred_20", (20, 20), "z_conf_20", "sigma_20", True, True, False),
        ("s1b_v3_z20_fovfix", "z_final_fix", "K_fix_20", (20, 20), "z_conf_20", "sigma_20", True, True, False),
        ("s1b_v3_zhi_raw", "z_hi_raw", "K_pred_20", (20, 20), "z_conf_hi", "sigma_20", True, True, False),
        ("s1b_v3_zhi_fovfix", "z_hi_fix", "K_fix_20", (20, 20), "z_conf_hi", "sigma_20", True, True, False),
        ("s1b_v3_zhi_raw_no_mask_no_irls", "z_hi_raw", "K_pred_20", (20, 20), "z_conf_hi", "sigma_20", False, False, False),
        ("s1b_v3_zhi_raw_mask_no_irls", "z_hi_raw", "K_pred_20", (20, 20), "z_conf_hi", "sigma_20", True, False, False),
        ("oracle_gt_depth_qmg_mask", "depth_gt_full", "K_gt_full", None, None, None, True, True, False),
        ("oracle_gt_boxmask_s1b_z20", "z_final_raw", "K_pred_20", (20, 20), "z_conf_20", "sigma_20", True, True, True),
        ("oracle_gt_boxmask_s1b_zhi", "z_hi_raw", "K_pred_20", (20, 20), "z_conf_hi", "sigma_20", True, True, True),
        ("oracle_gt_boxmask_gt_depth", "depth_gt_full", "K_gt_full", None, None, None, True, True, True),
    ]

    mode_results: Dict[str, Any] = {}
    eye3 = torch.eye(3, device=device, dtype=torch.float32).view(1, 1, 3, 3)
    zero3 = torch.zeros((1, 1, 3), device=device, dtype=torch.float32)

    for (
        mname, depth_key, k_key, k_ref, conf_key, sig_key, use_mask, use_irls, oracle_2d
    ) in modes:
        buckets: Dict[str, Dict[str, List[float]]] = {
            b: defaultdict(list) for b in ("micro", "ordinary", "all_pos")
        }
        e2e_hits: Dict[str, Dict[str, int]] = {
            b: {"n": 0, "det": 0, "hit_030": 0, "hit_050": 0, "hit_100": 0, "t5_030": 0, "t5_050": 0}
            for b in ("micro", "ordinary", "all_pos")
        }

        for r_idx, r in enumerate(dev_rows):
            if int(r["is_present"]) != 1 or r_idx not in row_to_iid:
                continue
            cid = r["capture_id"]
            f = int(r["frame_idx"])
            iid = row_to_iid[r_idx]
            gt = cap_inst_gt[(cid, f, iid)]
            bkt = "micro" if r["area_bucket"] == "micro_<1pct" else "ordinary"

            cg = cap_geom[cid]
            fpos = cg["frame_to_pos"][f]
            d_arr = cg[depth_key][fpos]  # [H, W]
            K_arr = cg[k_key][fpos]      # [3, 3]
            ref_hw = (d_arr.shape[0], d_arr.shape[1]) if k_ref is None else k_ref
            c_arr = cg[conf_key][fpos] if conf_key is not None else None
            s_arr = cg[sig_key][fpos] if sig_key is not None else None

            pred = qmg_preds[(r["image_path"], r["query_text"])]
            is_det = (pred["p_present"] >= tau) or oracle_2d

            if oracle_2d:
                gt_xyxy = box_1000_to_xyxy(r["box_1000"])
                gx1, gy1, gx2, gy2 = gt_xyxy
                boxes_t = torch.tensor(
                    [[[[0.5 * (gx1 + gx2), 0.5 * (gy1 + gy2), max(1e-3, gx2 - gx1), max(1e-3, gy2 - gy1)]]]],
                    device=device,
                    dtype=torch.float32,
                )
                m28_gt = torch.from_numpy(row_gt_masks28[r_idx]).float().to(device) / 255.0
                mlog_t = ((m28_gt * 8.0) - 4.0).view(1, 1, 1, 28, 28)
            else:
                boxes_t = torch.from_numpy(pred["boxes_cxcywh"]).to(device).view(1, 1, -1, 4)
                mlog_t = torch.from_numpy(pred["mask_logits_28"].astype(np.float32)).to(device).view(1, 1, -1, 28, 28)

            d_t = torch.from_numpy(d_arr).to(device).view(1, 1, d_arr.shape[0], d_arr.shape[1])
            K_t = torch.from_numpy(K_arr).to(device).view(1, 1, 3, 3)
            c_t = torch.from_numpy(c_arr).to(device).view(1, 1, c_arr.shape[0], c_arr.shape[1]) if c_arr is not None else None
            s_t = torch.from_numpy(s_arr).to(device).view(1, 1, s_arr.shape[0], s_arr.shape[1]) if s_arr is not None else None

            lift = bridge.lifter(
                boxes_t,
                mlog_t,
                d_t,
                K_t,
                eye3,
                zero3,
                depth_conf=c_t,
                depth_sigma=s_t,
                K_ref_hw=ref_hw,
                use_eroded_mask=use_mask,
                use_irls=use_irls,
            )

            mu_cam_k = lift.mu_cam[0, 0].cpu().numpy()   # [K, 3]
            ext_k = lift.extent_3d[0, 0].cpu().numpy()   # [K, 3]
            c_gt_surf = gt["c_cam_surf"]
            c_gt_obb = gt["c_cam_obb"]
            ext_gt = gt["obb_ext_sorted"]

            errs_surf_k = np.linalg.norm(mu_cam_k - c_gt_surf[None, :], axis=-1)
            errs_obb_k = np.linalg.norm(mu_cam_k - c_gt_obb[None, :], axis=-1)
            err_t1_surf = float(errs_surf_k[0])
            err_t5_surf = float(errs_surf_k.min())
            err_t1_obb = float(errs_obb_k[0])
            # Extent error: mean absolute error on the 2 largest (visible tangential) axes + all 3 axes
            ext_mae_3d = float(np.mean(np.abs(ext_k[0] - ext_gt)))
            ext_mae_vis2 = float(np.mean(np.abs(ext_k[0, 1:] - ext_gt[1:])))
            z_abs_err = float(abs(mu_cam_k[0, 2] - c_gt_surf[2]))

            for target_b in (bkt, "all_pos"):
                buckets[target_b]["surf_t1"].append(err_t1_surf)
                buckets[target_b]["surf_t5"].append(err_t5_surf)
                buckets[target_b]["obb_t1"].append(err_t1_obb)
                buckets[target_b]["z_abs"].append(z_abs_err)
                buckets[target_b]["ext_mae_3d"].append(ext_mae_3d)
                buckets[target_b]["ext_mae_vis2"].append(ext_mae_vis2)
                # Diagnostic error attribution: split by 2D box alignment (IoU >= 0.25 vs < 0.25)
                if not oracle_2d:
                    gt_xyxy_d = box_1000_to_xyxy(r["box_1000"])
                    p_xyxy_d = tuple(float(x) for x in pred["boxes_xyxy"][0])
                    iou_t1 = _box_iou_xyxy(p_xyxy_d, gt_xyxy_d)
                    if iou_t1 >= 0.25:
                        buckets[target_b]["surf_t1_box_hit25"].append(err_t1_surf)
                    else:
                        buckets[target_b]["surf_t1_box_miss25"].append(err_t1_surf)
                if is_det:
                    buckets[target_b]["surf_gated_t1"].append(err_t1_surf)
                    buckets[target_b]["ext_gated_vis2"].append(ext_mae_vis2)

                hdict = e2e_hits[target_b]
                hdict["n"] += 1
                if is_det:
                    hdict["det"] += 1
                    if err_t1_surf <= 0.30:
                        hdict["hit_030"] += 1
                    if err_t1_surf <= 0.50:
                        hdict["hit_050"] += 1
                    if err_t1_surf <= 1.00:
                        hdict["hit_100"] += 1
                    if err_t5_surf <= 0.30:
                        hdict["t5_030"] += 1
                    if err_t5_surf <= 0.50:
                        hdict["t5_050"] += 1

        res_m: Dict[str, Any] = {}
        for b in ("micro", "ordinary", "all_pos"):
            hd = e2e_hits[b]
            n_b = max(1, hd["n"])
            res_m[b] = {
                "n": hd["n"],
                "det_tpr": round(hd["det"] / n_b, 4),
                "surf_t1": _summarize_errors(buckets[b]["surf_t1"]),
                "surf_t5": _summarize_errors(buckets[b]["surf_t5"]),
                "surf_gated_t1": _summarize_errors(buckets[b]["surf_gated_t1"]),
                "surf_t1_box_hit25": _summarize_errors(buckets[b]["surf_t1_box_hit25"]),
                "surf_t1_box_miss25": _summarize_errors(buckets[b]["surf_t1_box_miss25"]),
                "obb_t1": _summarize_errors(buckets[b]["obb_t1"]),
                "z_abs_mean": round(float(np.mean(buckets[b]["z_abs"])), 4),
                "z_abs_median": round(float(np.median(buckets[b]["z_abs"])), 4),
                "ext_mae_3d_mean": round(float(np.mean(buckets[b]["ext_mae_3d"])), 4),
                "ext_mae_vis2_mean": round(float(np.mean(buckets[b]["ext_mae_vis2"])), 4),
                "ext_gated_vis2_mean": round(float(np.mean(buckets[b]["ext_gated_vis2"])), 4) if buckets[b]["ext_gated_vis2"] else float("nan"),
                "e2e_rec_030": round(hd["hit_030"] / n_b, 4),
                "e2e_rec_050": round(hd["hit_050"] / n_b, 4),
                "e2e_rec_100": round(hd["hit_100"] / n_b, 4),
                "e2e_t5_rec_030": round(hd["t5_030"] / n_b, 4),
                "e2e_t5_rec_050": round(hd["t5_050"] / n_b, 4),
            }
        mode_results[mname] = res_m

    return {
        "auroc_presence": round(float(auroc), 4),
        "tau": round(float(tau), 4),
        "empty_fpr": round(float(empty_fpr), 4),
        "empty_fp_count": empty_fp,
        "n_empty": int(empty_mask.sum()),
        "modes": mode_results,
    }


@torch.no_grad()
def evaluate_multiview_tracks(
    tracks: List[Dict[str, Any]],
    empty_mv_queries: List[Dict[str, Any]],
    qmg_preds: Dict[Tuple[str, str], Dict[str, Any]],
    cap_geom: Dict[str, Dict[str, Any]],
    cap_to_rec: Dict[str, Any],
    bridge: QMGToSE3SlotBridge,
    tau: float,
    device: torch.device,
) -> Dict[str, Any]:
    """Benchmark B: Multi-View SE(3) Precision-Weighted Belief Fusion on real unseen eval_dev tracks
    (mixed visible + real absent views, comparing Single-View vs Naive Avg vs `top1_precision` vs `topk_mahal`
    under BOTH Pose-Free Native Stage-1B v3 Poses AND Known/Odometry Poses, and Native vs Oracle Depth!).
    """
    configs = [
        # (name, depth_key, k_key, k_ref, conf_key, sig_key, pose_mode)
        ("native_s1b_z20_native_pose", "z_final_raw", "K_pred_20", (20, 20), "z_conf_20", "sigma_20", "pred_raw"),
        ("native_s1b_zhi_native_pose", "z_hi_raw", "K_pred_20", (20, 20), "z_conf_hi", "sigma_20", "pred_raw"),
        ("native_s1b_zhi_fovfix_native_pose", "z_hi_fix", "K_fix_20", (20, 20), "z_conf_hi", "sigma_20", "pred_fix"),
        ("native_s1b_z20_odom_pose", "z_final_raw", "K_pred_20", (20, 20), "z_conf_20", "sigma_20", "gt_odom"),
        ("native_s1b_zhi_odom_pose", "z_hi_raw", "K_pred_20", (20, 20), "z_conf_hi", "sigma_20", "gt_odom"),
        ("oracle_gt_depth_odom_pose", "depth_gt_full", "K_gt_full", None, None, None, "gt_odom"),
    ]

    out_all: Dict[str, Any] = {}

    # 1. Multi-view empty-frame rejection check on absent room queries
    per_view_empty_fp = 0
    per_view_empty_tot = 0
    mv_empty_ge1_fp = 0
    mv_empty_ge2_fp = 0
    mv_empty_cons_fp = 0
    for eq in empty_mv_queries:
        cid = eq["capture_id"]
        q = eq["query_text"]
        rec = cap_to_rec[cid]
        ps = [qmg_preds[(rec.anchor_frame_paths[f], q)]["p_present"] for f in eq["frames"]]
        n_fired = sum(1 for p in ps if p >= tau)
        per_view_empty_fp += n_fired
        per_view_empty_tot += len(ps)
        if n_fired >= 1:
            mv_empty_ge1_fp += 1
        if n_fired >= 2:
            mv_empty_ge2_fp += 1
            # Also check 3D geometric consistency among fired views using native Stage-1B v3
            cg = cap_geom[cid]
            fired_f = [f for f, p in zip(eq["frames"], ps) if p >= tau]
            fpos = [cg["frame_to_pos"][f] for f in fired_f]
            # Lift fired views with z_hi_raw + native pose
            boxes_l = [qmg_preds[(rec.anchor_frame_paths[f], q)]["boxes_cxcywh"] for f in fired_f]
            mlog_l = [qmg_preds[(rec.anchor_frame_paths[f], q)]["mask_logits_28"].astype(np.float32) for f in fired_f]
            d_t = torch.from_numpy(cg["z_hi_raw"][fpos]).unsqueeze(0).to(device)
            K_t = torch.from_numpy(cg["K_pred_20"][fpos]).unsqueeze(0).to(device)
            R_t = torch.from_numpy(cg["rot_pred_raw"][fpos]).unsqueeze(0).to(device)
            t_t = torch.from_numpy(cg["trans_pred_raw"][fpos]).unsqueeze(0).to(device)
            lift = bridge.lifter(
                torch.from_numpy(np.stack(boxes_l, axis=0)).unsqueeze(0).to(device),
                torch.from_numpy(np.stack(mlog_l, axis=0)).unsqueeze(0).to(device),
                d_t, K_t, R_t, t_t, K_ref_hw=(20, 20),
            )
            mus = lift.mu_world[0, :, 0].cpu().numpy()  # [Nf, 3]
            min_d = min(
                float(np.linalg.norm(mus[i] - mus[j]))
                for i in range(len(mus))
                for j in range(i + 1, len(mus))
            )
            if min_d < 0.75:
                mv_empty_cons_fp += 1

    out_all["empty_multiview_gating"] = {
        "n_empty_room_queries": len(empty_mv_queries),
        "n_empty_views_total": per_view_empty_tot,
        "per_view_empty_fpr": round(per_view_empty_fp / max(1, per_view_empty_tot), 4),
        "per_view_empty_fp_count": per_view_empty_fp,
        "room_ge1_view_fpr": round(mv_empty_ge1_fp / max(1, len(empty_mv_queries)), 4),
        "room_ge2_views_fpr": round(mv_empty_ge2_fp / max(1, len(empty_mv_queries)), 4),
        "room_ge2_consistent_3d_fpr": round(mv_empty_cons_fp / max(1, len(empty_mv_queries)), 4),
    }

    # 2. Positive multi-view tracks (with real absent views mixed in!)
    for (cname, d_key, k_key, k_ref, c_key, s_key, pose_mode) in configs:
        # Compare 4 strategies on the exact same tracks:
        #   - sv_all_vis: mean single-view error across all visible views
        #   - sv_best_p: single-view with highest p_present among all views (visible + absent)
        #   - mv_naive_avg: unweighted average of gated views (p >= tau)
        #   - mv_top1_prec: SE(3) precision-weighted fusion (top1_precision)
        #   - mv_topk_mahal: SE(3) Top-K Mahalanobis consensus + precision fusion (topk_mahal)
        methods = ("sv_all_vis", "sv_best_p", "mv_naive_avg", "mv_top1_prec", "mv_topk_mahal")
        errs: Dict[str, Dict[str, List[float]]] = {
            b: {m: [] for m in methods} for b in ("micro", "ordinary", "all")
        }
        errs_gated: Dict[str, Dict[str, List[float]]] = {
            b: {m: [] for m in methods} for b in ("micro", "ordinary", "all")
        }
        ext_errs: Dict[str, Dict[str, List[float]]] = {
            b: {"sv_best_p": [], "mv_top1_prec": [], "mv_topk_mahal": []} for b in ("micro", "ordinary", "all")
        }
        e2e_rec: Dict[str, Dict[str, Dict[str, int]]] = {
            b: {m: {"n": 0, "det": 0, "h030": 0, "h050": 0, "h100": 0} for m in ("sv_best_p", "mv_naive_avg", "mv_top1_prec", "mv_topk_mahal")}
            for b in ("micro", "ordinary", "all")
        }
        cross_view_cons: Dict[str, List[float]] = {b: [] for b in ("micro", "ordinary", "all")}
        absent_view_rejected = 0
        absent_view_total = 0

        for tr in tracks:
            cid = tr["capture_id"]
            q = tr["query_text"]
            vis_frames = tr["vis_frames"]
            abs_frames = tr["absent_frames"]
            all_frames = vis_frames + abs_frames
            n_vis = len(vis_frames)
            bkt = "micro" if tr["is_micro"] else "ordinary"

            rec = cap_to_rec[cid]
            cg = cap_geom[cid]
            fpos = [cg["frame_to_pos"][f] for f in all_frames]
            v_cnt = len(all_frames)

            d_arr = cg[d_key][fpos]
            K_arr = cg[k_key][fpos]
            ref_hw = (d_arr.shape[1], d_arr.shape[2]) if k_ref is None else k_ref
            c_arr = cg[c_key][fpos] if c_key is not None else None
            s_arr = cg[s_key][fpos] if s_key is not None else None

            if pose_mode == "gt_odom":
                R_w2c, t_w2c = _w2c_from_c2w(cg["c2w_gt"][fpos])
                gt_world = np.asarray(tr["gt_world_surf"], dtype=np.float64)
            else:
                # Native Stage-1B-Geom v3 canonical View-0 frame!
                # Express BOTH predicted fused 3D centroid and GT 3D centroid in the FIRST visible view's
                # camera frame so View-0 gravity roll/pitch gauge doesn't add constant offset while testing
                # ALL predicted relative multi-view SE(3) poses + metric scales honestly!
                if pose_mode == "pred_raw":
                    R_w2c = cg["rot_pred_raw"][fpos]
                    t_w2c = cg["trans_pred_raw"][fpos]
                else:
                    R_w2c = cg["rot_pred_fix"][fpos]
                    t_w2c = cg["trans_pred_fix"][fpos]
                # GT in first visible view's camera frame:
                R0_gt, t0_gt = _w2c_from_c2w(cg["c2w_gt"][fpos[0]])
                gt_in_cam0 = R0_gt.astype(np.float64) @ np.asarray(tr["gt_world_surf"], dtype=np.float64) + t0_gt.astype(np.float64)

            boxes_l, mlog_l, plog_l, pk_l, pp_l = [], [], [], [], []
            for f in all_frames:
                pr = qmg_preds[(rec.anchor_frame_paths[f], q)]
                boxes_l.append(pr["boxes_cxcywh"])
                mlog_l.append(pr["mask_logits_28"].astype(np.float32))
                plog_l.append(pr["presence_logit"])
                pk_l.append(pr["peak_scores"])
                pp_l.append(pr["p_present"])

            # Track absent-view rejection rate inside real mixed clips
            for p_abs in pp_l[n_vis:]:
                absent_view_total += 1
                if p_abs < tau:
                    absent_view_rejected += 1

            boxes_t = torch.from_numpy(np.stack(boxes_l, axis=0)).unsqueeze(0).to(device)
            mlog_t = torch.from_numpy(np.stack(mlog_l, axis=0)).unsqueeze(0).to(device)
            plog_t = torch.tensor(plog_l, device=device, dtype=torch.float32).unsqueeze(0)
            pk_t = torch.from_numpy(np.stack(pk_l, axis=0)).unsqueeze(0).to(device)
            d_t = torch.from_numpy(d_arr).unsqueeze(0).to(device)
            K_t = torch.from_numpy(K_arr).unsqueeze(0).to(device)
            R_t = torch.from_numpy(R_w2c).unsqueeze(0).to(device)
            t_t = torch.from_numpy(t_w2c).unsqueeze(0).to(device)
            c_t = torch.from_numpy(c_arr).unsqueeze(0).to(device) if c_arr is not None else None
            s_t = torch.from_numpy(s_arr).unsqueeze(0).to(device) if s_arr is not None else None

            out_t1 = bridge(
                boxes_t, mlog_t, plog_t, pk_t, d_t, K_t, R_t, t_t,
                depth_conf=c_t, depth_sigma=s_t, K_ref_hw=ref_hw,
                tau=tau, hard_gate=True, fusion_mode="top1_precision",
            )
            out_tk = bridge(
                boxes_t, mlog_t, plog_t, pk_t, d_t, K_t, R_t, t_t,
                depth_conf=c_t, depth_sigma=s_t, K_ref_hw=ref_hw,
                tau=tau, hard_gate=True, fusion_mode="topk_mahal",
            )
            # Also compute ungated (soft fallback on all views when track has <1 fired view) for localization ceiling
            out_t1_soft = bridge(
                boxes_t, mlog_t, plog_t, pk_t, d_t, K_t, R_t, t_t,
                depth_conf=c_t, depth_sigma=s_t, K_ref_hw=ref_hw,
                tau=0.0, hard_gate=False, fusion_mode="top1_precision",
            )
            out_tk_soft = bridge(
                boxes_t, mlog_t, plog_t, pk_t, d_t, K_t, R_t, t_t,
                depth_conf=c_t, depth_sigma=s_t, K_ref_hw=ref_hw,
                tau=0.0, hard_gate=False, fusion_mode="topk_mahal",
            )

            def _to_eval_err(pt_world: np.ndarray) -> float:
                if pose_mode == "gt_odom":
                    return float(np.linalg.norm(pt_world.astype(np.float64) - gt_world))
                # Map predicted world point into View-0 camera frame via Stage-1B's View-0 pose:
                p_cam0 = R_w2c[0].astype(np.float64) @ pt_world.astype(np.float64) + t_w2c[0].astype(np.float64)
                return float(np.linalg.norm(p_cam0 - gt_in_cam0))

            sv_pts = out_t1.single_view_pos_3d[0].cpu().numpy()  # [V, 3]
            sv_exts = out_t1.single_view_extent_3d[0].cpu().numpy()
            pp_arr = np.asarray(pp_l, dtype=np.float64)
            best_v = int(np.argmax(pp_arr))
            fired_idx = [i for i, p in enumerate(pp_l) if p >= tau]
            is_det = len(fired_idx) >= 1

            # Cross-view consistency across visible views (median pairwise 3D disagreement)
            vis_pts = sv_pts[:n_vis]
            if n_vis >= 2:
                dists_cv = [
                    float(np.linalg.norm(vis_pts[i] - vis_pts[j]))
                    for i in range(n_vis)
                    for j in range(i + 1, n_vis)
                ]
                cv_med = float(np.median(dists_cv))
            else:
                cv_med = 0.0

            # Errors for all methods (on gated tracks, use strictly gated outputs; for all-tracks localization, use gated if fired else soft)
            e_sv_all = float(np.mean([_to_eval_err(sv_pts[i]) for i in range(n_vis)]))
            e_sv_best = _to_eval_err(sv_pts[best_v])
            if is_det:
                naive_pt = sv_pts[fired_idx].mean(axis=0)
                t1_pt = out_t1.pos_3d[0].cpu().numpy()
                tk_pt = out_tk.pos_3d[0].cpu().numpy()
                t1_ext = out_t1.extent_3d[0].cpu().numpy()
                tk_ext = out_tk.extent_3d[0].cpu().numpy()
            else:
                naive_pt = sv_pts[:n_vis].mean(axis=0)
                t1_pt = out_t1_soft.pos_3d[0].cpu().numpy()
                tk_pt = out_tk_soft.pos_3d[0].cpu().numpy()
                t1_ext = out_t1_soft.extent_3d[0].cpu().numpy()
                tk_ext = out_tk_soft.extent_3d[0].cpu().numpy()

            e_naive = _to_eval_err(naive_pt)
            e_t1 = _to_eval_err(t1_pt)
            e_tk = _to_eval_err(tk_pt)

            gt_ext = np.asarray(tr["obb_ext_sorted"], dtype=np.float64)
            ext_sv = float(np.mean(np.abs(sv_exts[best_v, 1:] - gt_ext[1:])))
            ext_t1 = float(np.mean(np.abs(t1_ext[1:] - gt_ext[1:])))
            ext_tk = float(np.mean(np.abs(tk_ext[1:] - gt_ext[1:])))

            for tb in (bkt, "all"):
                cross_view_cons[tb].append(cv_med)
                errs[tb]["sv_all_vis"].append(e_sv_all)
                errs[tb]["sv_best_p"].append(e_sv_best)
                errs[tb]["mv_naive_avg"].append(e_naive)
                errs[tb]["mv_top1_prec"].append(e_t1)
                errs[tb]["mv_topk_mahal"].append(e_tk)
                ext_errs[tb]["sv_best_p"].append(ext_sv)
                ext_errs[tb]["mv_top1_prec"].append(ext_t1)
                ext_errs[tb]["mv_topk_mahal"].append(ext_tk)
                if is_det:
                    errs_gated[tb]["sv_all_vis"].append(e_sv_all)
                    errs_gated[tb]["sv_best_p"].append(e_sv_best)
                    errs_gated[tb]["mv_naive_avg"].append(e_naive)
                    errs_gated[tb]["mv_top1_prec"].append(e_t1)
                    errs_gated[tb]["mv_topk_mahal"].append(e_tk)

                for m_k, ev_v in (
                    ("sv_best_p", e_sv_best),
                    ("mv_naive_avg", e_naive),
                    ("mv_top1_prec", e_t1),
                    ("mv_topk_mahal", e_tk),
                ):
                    rec_d = e2e_rec[tb][m_k]
                    rec_d["n"] += 1
                    if is_det:
                        rec_d["det"] += 1
                        if ev_v <= 0.30:
                            rec_d["h030"] += 1
                        if ev_v <= 0.50:
                            rec_d["h050"] += 1
                        if ev_v <= 1.00:
                            rec_d["h100"] += 1

        cfg_res: Dict[str, Any] = {
            "absent_view_rejection_rate": round(absent_view_rejected / max(1, absent_view_total), 4),
            "absent_views_tested": absent_view_total,
        }
        for b in ("micro", "ordinary", "all"):
            b_dict: Dict[str, Any] = {
                "n_tracks": len(errs[b]["sv_best_p"]),
                "cross_view_consistency_mean": round(float(np.mean(cross_view_cons[b])), 4) if cross_view_cons[b] else float("nan"),
                "cross_view_consistency_median": round(float(np.median(cross_view_cons[b])), 4) if cross_view_cons[b] else float("nan"),
                "all_tracks": {m: _summarize_errors(errs[b][m]) for m in methods},
                "gated_tracks": {m: _summarize_errors(errs_gated[b][m]) for m in methods},
                "extent_vis2_mae": {
                    k: round(float(np.mean(v)), 4) if v else float("nan")
                    for k, v in ext_errs[b].items()
                },
                "e2e_recall": {},
            }
            for m_k, rd in e2e_rec[b].items():
                nb = max(1, rd["n"])
                b_dict["e2e_recall"][m_k] = {
                    "det_tpr": round(rd["det"] / nb, 4),
                    "e2e_030": round(rd["h030"] / nb, 4),
                    "e2e_050": round(rd["h050"] / nb, 4),
                    "e2e_100": round(rd["h100"] / nb, 4),
                }
            cfg_res[b] = b_dict
        out_all[cname] = cfg_res

    return out_all


@torch.no_grad()
def evaluate_bs3_viewpoint_pairs(
    mv_pairs: List[Dict[str, Any]],
    qmg_preds: Dict[Tuple[str, str], Dict[str, Any]],
    cap_geom: Dict[str, Dict[str, Any]],
    cap_to_rec: Dict[str, Any],
    cap_inst_gt: Dict[Tuple[str, int, int], Dict[str, Any]],
    bridge: QMGToSE3SlotBridge,
    tau: float,
    device: torch.device,
) -> Dict[str, Any]:
    """Benchmark C: Exact apples-to-apples on the 115 BS3 physical viewpoint-change pairs (`eval_dev`).

    For each shared instance in `(views_a, views_b)` with known `T_a_to_b`:
      - Lifts subset A -> `pos_A` in A's canonical frame, transforms `pos_A_in_B = T_a_to_b(pos_A)` -> error vs `pos_b` GT!
      - Measures cross-view consistency `||T_a_to_b(pos_A) - pos_B||`!
      - Fuses all 4 views (`views_a + views_b`) in B's canonical frame via `SE(3)` precision fusion -> error vs `pos_b` GT!
    Directly comparable to `BS3-DA3`'s `0.4468 m` mean (`0.3259 m` median) and `0.5338 m` cross-view consistency!
    """
    modes = [
        ("s1b_v3_z20_raw", "z_final_raw", "K_pred_20", (20, 20), "z_conf_20", "sigma_20"),
        ("s1b_v3_zhi_raw", "z_hi_raw", "K_pred_20", (20, 20), "z_conf_hi", "sigma_20"),
        ("oracle_gt_depth", "depth_gt_full", "K_gt_full", None, None, None),
    ]
    results: Dict[str, Any] = {}

    for (mname, d_key, k_key, k_ref, c_key, s_key) in modes:
        trans_err_all: List[float] = []
        trans_err_micro: List[float] = []
        cons_err_all: List[float] = []
        cons_err_micro: List[float] = []
        fused4_err_all: List[float] = []
        fused4_err_micro: List[float] = []
        sv_a0_err_all: List[float] = []
        sv_a0_err_micro: List[float] = []
        trans_err_gated: List[float] = []
        fused4_err_gated: List[float] = []

        for pair in mv_pairs:
            cid = pair["capture_id"]
            va = pair["views_a"]  # [fa0, fa1]
            vb = pair["views_b"]  # [fb0, fb1]
            T_a2b = np.asarray(pair["T_a_to_b"], dtype=np.float64)
            R_a2b, t_a2b = T_a2b[:3, :3], T_a2b[:3, 3]

            rec = cap_to_rec[cid]
            cg = cap_geom[cid]
            fa_pos = [cg["frame_to_pos"][f] for f in va]
            fb_pos = [cg["frame_to_pos"][f] for f in vb]

            # Exact canonical View-0 poses for subset A and subset B (matching build_k1_probe_data.py!)
            Ra_c, ta_c, _ = _canonical_transform_for_frames(cg["c2w_gt"][fa_pos])
            Rb_c, tb_c, _ = _canonical_transform_for_frames(cg["c2w_gt"][fb_pos])

            # Also express subset A's cameras directly in B's canonical frame for 4-view fusion:
            # p_B = R_a2b @ p_A + t_a2b ==> p_cam_A = Ra_c @ (R_a2b^T (p_B - t_a2b)) + ta_c
            Ra_in_B = np.einsum("vij,kj->vik", Ra_c.astype(np.float64), R_a2b).astype(np.float32)  # Ra @ R_a2b^T
            ta_in_B = (ta_c.astype(np.float64) - np.einsum("vij,j->vi", Ra_in_B.astype(np.float64), t_a2b)).astype(np.float32)
            R_4 = np.concatenate([Ra_in_B, Rb_c], axis=0)
            t_4 = np.concatenate([ta_in_B, tb_c], axis=0)
            f4_pos = fa_pos + fb_pos

            for obj in pair["shared_objs"]:
                lbl = str(obj["label"]).strip().lower()
                if (rec.anchor_frame_paths[va[0]], lbl) not in qmg_preds:
                    continue
                pos_b_gt = np.asarray(obj["pos_b"], dtype=np.float64)
                # Check if micro (<1% in either anchor view)
                gt_a0 = cap_inst_gt.get((cid, va[0], int(obj["iid"])))
                gt_b0 = cap_inst_gt.get((cid, vb[0], int(obj["iid"])))
                is_micro = (gt_a0 is not None and gt_a0["area_frac"] < 0.01) or (gt_b0 is not None and gt_b0["area_frac"] < 0.01)

                def _lift_subset(f_list: List[int], pos_list: List[int], R_np: np.ndarray, t_np: np.ndarray):
                    d_arr = cg[d_key][pos_list]
                    K_arr = cg[k_key][pos_list]
                    ref_hw = (d_arr.shape[1], d_arr.shape[2]) if k_ref is None else k_ref
                    c_arr = cg[c_key][pos_list] if c_key is not None else None
                    s_arr = cg[s_key][pos_list] if s_key is not None else None
                    boxes_l, mlog_l, plog_l, pk_l, pp_l = [], [], [], [], []
                    for f in f_list:
                        pr = qmg_preds[(rec.anchor_frame_paths[f], lbl)]
                        boxes_l.append(pr["boxes_cxcywh"])
                        mlog_l.append(pr["mask_logits_28"].astype(np.float32))
                        plog_l.append(pr["presence_logit"])
                        pk_l.append(pr["peak_scores"])
                        pp_l.append(pr["p_present"])
                    # Use calibrated empty-frame gating whenever >=1 view fires (rejects out-of-frustum views like fa1/fb1!)
                    any_fired = max(pp_l) >= tau
                    out = bridge(
                        torch.from_numpy(np.stack(boxes_l, axis=0)).unsqueeze(0).to(device),
                        torch.from_numpy(np.stack(mlog_l, axis=0)).unsqueeze(0).to(device),
                        torch.tensor(plog_l, device=device, dtype=torch.float32).unsqueeze(0),
                        torch.from_numpy(np.stack(pk_l, axis=0)).unsqueeze(0).to(device),
                        torch.from_numpy(d_arr).unsqueeze(0).to(device),
                        torch.from_numpy(K_arr).unsqueeze(0).to(device),
                        torch.from_numpy(R_np).unsqueeze(0).to(device),
                        torch.from_numpy(t_np).unsqueeze(0).to(device),
                        depth_conf=torch.from_numpy(c_arr).unsqueeze(0).to(device) if c_arr is not None else None,
                        depth_sigma=torch.from_numpy(s_arr).unsqueeze(0).to(device) if s_arr is not None else None,
                        K_ref_hw=ref_hw,
                        tau=tau if any_fired else 0.0,
                        hard_gate=any_fired,
                        fusion_mode="topk_mahal",
                    )
                    return out.pos_3d[0].cpu().numpy().astype(np.float64), out.single_view_pos_3d[0, 0].cpu().numpy().astype(np.float64), max(pp_l)

                pos_A, sv_A0, max_p_A = _lift_subset(va, fa_pos, Ra_c, ta_c)
                pos_B, _, max_p_B = _lift_subset(vb, fb_pos, Rb_c, tb_c)
                pos_4, _, max_p_4 = _lift_subset(va + vb, f4_pos, R_4, t_4)

                pos_A_in_B = R_a2b @ pos_A + t_a2b
                sv_A0_in_B = R_a2b @ sv_A0 + t_a2b

                e_trans = float(np.linalg.norm(pos_A_in_B - pos_b_gt))
                e_sv_a0 = float(np.linalg.norm(sv_A0_in_B - pos_b_gt))
                e_cons = float(np.linalg.norm(pos_A_in_B - pos_B))
                e_f4 = float(np.linalg.norm(pos_4 - pos_b_gt))

                trans_err_all.append(e_trans)
                sv_a0_err_all.append(e_sv_a0)
                cons_err_all.append(e_cons)
                fused4_err_all.append(e_f4)
                if max_p_A >= tau:
                    trans_err_gated.append(e_trans)
                if max_p_4 >= tau:
                    fused4_err_gated.append(e_f4)
                if is_micro:
                    trans_err_micro.append(e_trans)
                    sv_a0_err_micro.append(e_sv_a0)
                    cons_err_micro.append(e_cons)
                    fused4_err_micro.append(e_f4)

        results[mname] = {
            "n_shared": len(trans_err_all),
            "n_micro_shared": len(trans_err_micro),
            "sv_A0_transformed_err": _summarize_errors(sv_a0_err_all),
            "subA_2view_transformed_err": _summarize_errors(trans_err_all),
            "subA_2view_gated_err": _summarize_errors(trans_err_gated),
            "cross_view_consistency": _summarize_errors(cons_err_all),
            "fused_4view_err": _summarize_errors(fused4_err_all),
            "fused_4view_gated_err": _summarize_errors(fused4_err_gated),
            "micro_sv_A0_err": _summarize_errors(sv_a0_err_micro),
            "micro_subA_2view_err": _summarize_errors(trans_err_micro),
            "micro_fused_4view_err": _summarize_errors(fused4_err_micro),
            "micro_cross_view_cons": _summarize_errors(cons_err_micro),
        }

    return results


# ---------------------------------------------------------------------------
# Step 4: Batch-1 Latency & Peak VRAM Profiling (RTX 6000 Ada, GPU 5)
# ---------------------------------------------------------------------------


@torch.no_grad()
def profile_bridge_latency(
    qmg_runner: QMGInferenceRunner,
    bridge: QMGToSE3SlotBridge,
    device: torch.device,
) -> Dict[str, Any]:
    """Profile batch-1 latency (`mean / p50 / p95 ms`) & peak delta VRAM on RTX 6000 Ada:
      - `QMG` head only (`640` / `768`)
      - `3D Lift + SE(3) Fusion` (`V=1`, `V=4`, `V=8`, `top1_precision` & `topk_mahal`, `20x20` & `280x280`)
      - Combined **`QMG + 3D Lift + SE(3) Fusion`** (`V=1` single-view & `V=4` multi-view)
    """
    h2 = w2 = qmg_runner.h2
    hm = wm = h2 // 2
    hr = h2 * 8

    x26 = torch.randn(1, h2, w2, 1152, device=device, dtype=torch.bfloat16)
    x17 = torch.randn(1, h2, w2, 1152, device=device, dtype=torch.bfloat16)
    vm = torch.randn(1, hm, wm, 4096, device=device, dtype=torch.bfloat16)
    rgb = torch.randn(1, 3, hr, hr, device=device, dtype=torch.bfloat16)
    t_tok = torch.randn(1, 4, 4096, device=device, dtype=torch.bfloat16)
    t_aux = torch.randn(1, 4, 4096, device=device, dtype=torch.bfloat16)
    t_mask = torch.ones(1, 4, device=device, dtype=torch.bool)

    def _bench(fn, n_warm: int = 20, n_iter: int = 100) -> Dict[str, float]:
        for _ in range(n_warm):
            fn()
        torch.cuda.synchronize(device)
        torch.cuda.reset_peak_memory_stats(device)
        base_v = torch.cuda.memory_allocated(device) / (1024.0 ** 2)
        ts = []
        for _ in range(n_iter):
            t0 = time.perf_counter()
            fn()
            torch.cuda.synchronize(device)
            ts.append((time.perf_counter() - t0) * 1000.0)
        peak_v = torch.cuda.max_memory_allocated(device) / (1024.0 ** 2)
        arr = np.asarray(ts, dtype=np.float64)
        return {
            "mean_ms": round(float(arr.mean()), 3),
            "p50_ms": round(float(np.percentile(arr, 50)), 3),
            "p95_ms": round(float(np.percentile(arr, 95)), 3),
            "delta_vram_mib": round(float(max(0.0, peak_v - base_v)), 2),
        }

    # 1. QMG head alone (V=1)
    def _run_qmg_1():
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            return qmg_runner.model(x26, t_tok, t_mask, vis_mid=x17, vis_merged=vm, rgb_hr=rgb, text_tokens_aux=t_aux)

    prof: Dict[str, Any] = {
        "res": qmg_runner.res,
        "bridge_params": int(sum(p.numel() for p in bridge.parameters())),
        "qmg_head_params": int(sum(p.numel() for p in qmg_runner.model.parameters())),
        "qmg_head_v1": _bench(_run_qmg_1),
    }

    # 2. Bridge alone & Combined (QMG + 3D Lift + SE(3) Fusion) across V in {1, 4, 8}
    for v_cnt in (1, 4, 8):
        for d_hw, d_tag in (((20, 20), "z20"), ((280, 280), "zhi280")):
            boxes = torch.rand(1, v_cnt, 5, 4, device=device) * 0.4 + 0.3
            mlog = torch.randn(1, v_cnt, 5, 28, 28, device=device)
            plog = torch.randn(1, v_cnt, device=device) + 2.0
            pk = torch.sigmoid(torch.randn(1, v_cnt, 5, device=device))
            dmap = torch.empty(1, v_cnt, d_hw[0], d_hw[1], device=device).uniform_(0.8, 5.0)
            dconf = torch.ones_like(dmap)
            dsig = torch.full((1, v_cnt, 20, 20), 0.1, device=device)
            K = torch.eye(3, device=device).view(1, 1, 3, 3).repeat(1, v_cnt, 1, 1)
            K[..., 0, 0] = 20.0
            K[..., 1, 1] = 20.0
            K[..., 0, 2] = 10.0
            K[..., 1, 2] = 10.0
            R = torch.eye(3, device=device).view(1, 1, 3, 3).repeat(1, v_cnt, 1, 1)
            t = torch.zeros(1, v_cnt, 3, device=device)

            for fmode in ("top1_precision", "topk_mahal"):
                if v_cnt == 8 and d_tag == "z20" and fmode == "top1_precision":
                    continue
                prof[f"bridge_{fmode}_v{v_cnt}_{d_tag}"] = _bench(
                    lambda fm=fmode, b=boxes, ml=mlog, pl=plog, p=pk, dm=dmap, dc=dconf, ds=dsig, k=K, r=R, tt=t: bridge(
                        b, ml, pl, p, dm, k, r, tt, depth_conf=dc, depth_sigma=ds, K_ref_hw=(20, 20), fusion_mode=fm
                    )
                )

            if v_cnt in (1, 4) and d_tag == "zhi280":
                x26_v = x26.expand(v_cnt, -1, -1, -1).contiguous()
                x17_v = x17.expand(v_cnt, -1, -1, -1).contiguous()
                vm_v = vm.expand(v_cnt, -1, -1, -1).contiguous()
                rgb_v = rgb.expand(v_cnt, -1, -1, -1).contiguous()
                t_tok_v = t_tok.expand(v_cnt, -1, -1).contiguous()
                t_aux_v = t_aux.expand(v_cnt, -1, -1).contiguous()
                t_mask_v = t_mask.expand(v_cnt, -1).contiguous()

                def _run_combined(
                    vc=v_cnt, dm=dmap, dc=dconf, ds=dsig, k=K, r=R, tt=t,
                    x26_=x26_v, x17_=x17_v, vm_=vm_v, rgb_=rgb_v, tt_=t_tok_v, ta_=t_aux_v, tm_=t_mask_v
                ):
                    with torch.amp.autocast("cuda", dtype=torch.bfloat16):
                        qo = qmg_runner.model(x26_, tt_, tm_, vis_mid=x17_, vis_merged=vm_, rgb_hr=rgb_, text_tokens_aux=ta_)
                    return bridge(
                        qo["topk_boxes_cxcywh"].view(1, vc, 5, 4),
                        qo["topk_mask_logits_28"].view(1, vc, 5, 28, 28),
                        qo["presence_logit"].view(1, vc),
                        qo["topk_peak_scores"].view(1, vc, 5),
                        dm, k, r, tt,
                        depth_conf=dc, depth_sigma=ds, K_ref_hw=(20, 20),
                        fusion_mode="topk_mahal",
                    )

                prof[f"combined_qmg_plus_bridge_v{v_cnt}_{d_tag}"] = _bench(_run_combined)

    return prof


# ---------------------------------------------------------------------------
# Main Driver
# ---------------------------------------------------------------------------


def main() -> None:
    t_start = time.perf_counter()
    device = torch.device("cuda")
    print(f"[INIT] Running on {torch.cuda.get_device_name(0)} (CUDA_VISIBLE_DEVICES=5)", flush=True)

    # 1. Fail-closed zero-leak room split verification (EXACT 22 unseen eval_dev rooms!)
    sp = load_verified_k1_train_and_dev_split(dev_room_frac=0.10, seed=20261128)
    cap_to_rec = sp["cap_to_rec"]
    meta_qmg = json.loads((QMG_CACHE / "meta.json").read_text())
    meta_bs3 = json.loads((BS3_DATA / "meta.json").read_text())
    assert set(meta_qmg["eval_dev_rooms"]) == set(meta_bs3["eval_dev_rooms"])
    assert len(meta_qmg["eval_dev_rooms"]) == 22

    eval_rooms = set(meta_qmg["eval_dev_rooms"])
    calib_rooms = set(meta_qmg["thresh_calib_rooms"])
    eval_caps = sorted([cid for cid, r in sp["cap_to_phys_room"].items() if r in eval_rooms])
    img_cached_set = set(meta_qmg["unique_images"])
    text_cache = torch.load(QMG_CACHE / "text_qwen_cache.pt", map_location="cpu", weights_only=True)

    # Load manifest_train_dev (733 rows) & thresh_calib (606 rows from manifest_train)
    dev_rows = load_jsonl(STAGE1B_MASK_DIR / "manifest_train_dev.jsonl")
    train_rows_all = load_jsonl(STAGE1B_MASK_DIR / "manifest_train.jsonl")
    calib_rows = [r for r in train_rows_all if r["room_id"] in calib_rooms]
    mv_bs3_pairs = load_jsonl(BS3_DATA / "multiview_eval_dev.jsonl")
    print(
        f"[SPLIT] ZERO-LEAK verified (guard={sp['guard'].guard_sha256[:12]}): "
        f"eval_dev={len(eval_rooms)} rooms / {len(eval_caps)} caps, dev_rows={len(dev_rows)}, "
        f"calib_rows={len(calib_rows)}, bs3_mv_pairs={len(mv_bs3_pairs)}",
        flush=True,
    )

    # Collect all needed frames per eval_dev capture (QMG-cached frames UNION BS3 multiview frames)
    needed_frames_by_cap: Dict[str, List[int]] = {}
    extra_bs3_paths: List[str] = []
    extra_seen = set()
    for cid in eval_caps:
        rec = cap_to_rec[cid]
        fset = {f for f, p in enumerate(rec.anchor_frame_paths) if p in img_cached_set}
        for pair in mv_bs3_pairs:
            if pair["capture_id"] == cid:
                for f in pair["views_a"] + pair["views_b"]:
                    fset.add(int(f))
                    p = rec.anchor_frame_paths[int(f)]
                    if p not in img_cached_set and p not in extra_seen:
                        extra_seen.add(p)
                        extra_bs3_paths.append(p)
        needed_frames_by_cap[cid] = sorted(fset)

    # 2. Extract K1 GT instance 3D centroids/extents, match manifest_train_dev rows, build multi-view tracks
    cap_inst_gt: Dict[Tuple[str, int, int], Dict[str, Any]] = {}
    cap_cached_frames: Dict[str, List[int]] = {}
    cap_frame_labels: Dict[Tuple[str, int], set] = defaultdict(set)
    cap_inst_views: Dict[Tuple[str, int, str], List[Tuple[int, float]]] = defaultdict(list)
    cap_label_iids: Dict[Tuple[str, str], set] = defaultdict(set)

    row_to_iid: Dict[int, int] = {}
    row_gt_masks28: Dict[int, np.ndarray] = {}
    npz_cache: Dict[str, np.ndarray] = {}

    for r_idx, r in enumerate(dev_rows):
        if int(r["is_present"]) == 1:
            p_npz = r["mask_28x28_npz"]
            if p_npz not in npz_cache:
                npz_cache[p_npz] = np.load(p_npz)["mask_28x28"]
            row_gt_masks28[r_idx] = npz_cache[p_npz][int(r["mask_npz_index"])]

    for cid in eval_caps:
        rec = cap_to_rec[cid]
        cframes = [f for f, p in enumerate(rec.anchor_frame_paths) if p in img_cached_set]
        cap_cached_frames[cid] = cframes
        with np.load(rec.gt_path, allow_pickle=False) as z:
            inst = z["inst"]
            depth = z["depth"]
            c2w = z["c2w"]
            K_all = z["K_frames"] if "K_frames" in z.files else np.broadcast_to(z["K"], (32, 3, 3)).copy()
            ids = z["ids"]
            labels = z["labels"]
            obb_c = z["obb_centroid"]
            obb_l = z["obb_lengths"]
            valid = z["valid"].astype(bool)

        id2idx = {int(i): ix for ix, i in enumerate(ids)}
        id2lbl = {int(i): str(l).strip().lower() for i, l in zip(ids, labels)}

        for f in needed_frames_by_cap[cid]:
            if not valid[f]:
                continue
            u_ids, cnts = np.unique(inst[f], return_counts=True)
            for iid_v, cnt_v in zip(u_ids, cnts):
                iid = int(iid_v)
                if iid not in id2lbl or int(cnt_v) < 8:
                    continue
                lbl = id2lbl[iid]
                ix = id2idx[iid]
                st = _inst_gt_3d(inst[f], depth[f], K_all[f], c2w[f], iid, obb_c[ix], obb_l[ix])
                if st is None:
                    continue
                st["label"] = lbl
                cap_inst_gt[(cid, f, iid)] = st
                cap_frame_labels[(cid, f)].add(lbl)
                if f in cframes and lbl in text_cache:
                    cap_inst_views[(cid, iid, lbl)].append((f, st["area_frac"]))
                    cap_label_iids[(cid, lbl)].add(iid)

        # Match manifest_train_dev positive rows in this capture to exact K1 GT instances
        for r_idx, r in enumerate(dev_rows):
            if r["capture_id"] != cid or int(r["is_present"]) != 1:
                continue
            f = int(r["frame_idx"])
            q = str(r["query_text"]).strip().lower()
            b_gt = box_1000_to_xyxy(r["box_1000"])
            best_score, best_iid = 0.0, None
            for (c2, f2, iid), st in cap_inst_gt.items():
                if c2 != cid or f2 != f:
                    continue
                iou = _box_iou_xyxy(b_gt, st["box_xyxy"])
                sc = iou + (0.05 if st["label"] == q else 0.0)
                if sc > best_score:
                    best_score, best_iid = sc, iid
            if best_iid is not None and best_score >= 0.25:
                row_to_iid[r_idx] = best_iid

    # Build UNAMBIGUOUS multi-view query tracks (unique physical instance of `lbl` in capture, >= 2 visible views)
    # plus up to 4 real absent cached frames from the SAME capture to stress-test empty-frame gating!
    mv_tracks: List[Dict[str, Any]] = []
    for (cid, iid, lbl), f_list in sorted(cap_inst_views.items()):
        if len(f_list) < 2:
            continue
        if len(cap_label_iids[(cid, lbl)]) != 1:
            # Skip multi-instance ambiguous category labels (e.g. 5 chairs in one room) so 3D GT is 100% unambiguous!
            continue
        vis_frames = [f for f, _ in f_list]
        areas = [a for _, a in f_list]
        # Consistent 3D GT world surface centroid across visible views
        w_pts = np.stack([cap_inst_gt[(cid, f, iid)]["c_world_surf"] for f in vis_frames], axis=0)
        gt_world_surf = np.median(w_pts, axis=0)
        # Filter extreme GT depth glitches (> 0.6 m median spread)
        if float(np.median(np.linalg.norm(w_pts - gt_world_surf[None, :], axis=-1))) > 0.60:
            continue
        # Real absent cached frames in the SAME capture where `lbl` does NOT appear at all
        abs_frames = [f for f in cap_cached_frames[cid] if (f not in vis_frames) and (lbl not in cap_frame_labels[(cid, f)])][:4]
        mv_tracks.append(
            {
                "capture_id": cid,
                "iid": iid,
                "query_text": lbl,
                "vis_frames": vis_frames,
                "absent_frames": abs_frames,
                "median_area": float(np.median(areas)),
                "is_micro": bool(np.median(areas) < 0.01),
                "gt_world_surf": gt_world_surf.tolist(),
                "obb_ext_sorted": cap_inst_gt[(cid, vis_frames[0], iid)]["obb_ext_sorted"].tolist(),
            }
        )

    # Build room-level empty multi-view queries from the 220 manifest_train_dev empty hard negatives!
    empty_mv_queries: List[Dict[str, Any]] = []
    seen_eq = set()
    for r in dev_rows:
        if int(r["is_present"]) != 0:
            continue
        cid = r["capture_id"]
        q = str(r["query_text"]).strip().lower()
        if (cid, q) in seen_eq:
            continue
        seen_eq.add((cid, q))
        abs_f = [f for f in cap_cached_frames[cid] if q not in cap_frame_labels[(cid, f)]]
        if len(abs_f) >= 2:
            empty_mv_queries.append({"capture_id": cid, "query_text": q, "frames": abs_f[:6]})

    n_micro_tr = sum(1 for t in mv_tracks if t["is_micro"])
    print(
        f"[DATA] Single-view matched={len(row_to_iid)}/513 | Unambiguous MV tracks={len(mv_tracks)} "
        f"(micro<1%={n_micro_tr}, ord={len(mv_tracks)-n_micro_tr}, avg_vis={np.mean([len(t['vis_frames']) for t in mv_tracks]):.1f}, "
        f"avg_abs={np.mean([len(t['absent_frames']) for t in mv_tracks]):.1f}) | "
        f"Empty room-level MV queries={len(empty_mv_queries)}",
        flush=True,
    )

    # 3. Run Stage-1B-Geom v3 (`da3_metric_exported=False`) on all 25 eval_dev captures
    cap_geom, stage1b_diag = run_stage1b_geom_v3_on_captures(
        eval_caps, cap_to_rec, needed_frames_by_cap, device
    )

    # Collect all (image_path, query_text) pairs needed across Benchmarks A, B, and C
    needed_pairs: List[Tuple[str, str]] = []
    for r in dev_rows:
        needed_pairs.append((r["image_path"], r["query_text"]))
    for tr in mv_tracks:
        rec = cap_to_rec[tr["capture_id"]]
        for f in tr["vis_frames"] + tr["absent_frames"]:
            needed_pairs.append((rec.anchor_frame_paths[f], tr["query_text"]))
    for eq in empty_mv_queries:
        rec = cap_to_rec[eq["capture_id"]]
        for f in eq["frames"]:
            needed_pairs.append((rec.anchor_frame_paths[f], eq["query_text"]))
    for pair in mv_bs3_pairs:
        rec = cap_to_rec[pair["capture_id"]]
        for obj in pair["shared_objs"]:
            lbl = str(obj["label"]).strip().lower()
            if lbl in text_cache:
                for f in pair["views_a"] + pair["views_b"]:
                    needed_pairs.append((rec.anchor_frame_paths[f], lbl))
    needed_pairs = list(dict.fromkeys(needed_pairs))
    print(f"[QMG] Total unique (image, query) pairs across Benchmarks A+B+C: {len(needed_pairs)}", flush=True)

    # 4. Run BOTH flagship checkpoints (`ab_768_premerge_lora_last2` & `ab_640_premerge_lora_last2`)
    bridge = QMGToSE3SlotBridge(QMGSE3BridgeConfig()).to(device).eval()
    all_runs_summary: Dict[str, Any] = {
        "split_guard_sha256": sp["guard"].guard_sha256,
        "eval_dev_rooms": sorted(eval_rooms),
        "n_eval_rooms": len(eval_rooms),
        "n_eval_captures": len(eval_caps),
        "n_unambiguous_mv_tracks": len(mv_tracks),
        "n_micro_mv_tracks": n_micro_tr,
        "stage1b_geom_v3_diag": stage1b_diag,
        "runs": {},
    }

    for run_name, res in (("ab_768_premerge_lora_last2", 768), ("ab_640_premerge_lora_last2", 640)):
        print(f"\n================ EVALUATING {run_name} (res={res}) ================", flush=True)
        extra_vis = extract_extra_qwen_features(extra_bs3_paths, res=res, device=device)
        runner = QMGInferenceRunner(run_name, extra_vis=extra_vis, device=device)
        # Keep published thresh_calib tau for 768 (4.55% FPR); for 640 also calibrate strict <=2.0% calib FPR
        if run_name == "ab_640_premerge_lora_last2":
            tau_eval = runner.calibrate_strict_tau(calib_rows, target_fpr=0.020)
        else:
            tau_eval = runner.tau_published
            print(f"[CALIB {run_name}] Using published thresh_calib tau={tau_eval:.4f}", flush=True)

        t_q = time.perf_counter()
        qmg_preds = runner.predict_pairs(needed_pairs, batch_size=16)
        print(f"[QMG {run_name}] Predicted {len(qmg_preds)} pairs in {time.perf_counter() - t_q:.1f}s.", flush=True)

        res_sv = evaluate_single_view_3d(
            dev_rows, qmg_preds, cap_geom, cap_inst_gt, row_to_iid, row_gt_masks28, bridge, tau_eval, device
        )
        res_mv = evaluate_multiview_tracks(
            mv_tracks, empty_mv_queries, qmg_preds, cap_geom, cap_to_rec, bridge, tau_eval, device
        )
        res_bs3 = evaluate_bs3_viewpoint_pairs(
            mv_bs3_pairs, qmg_preds, cap_geom, cap_to_rec, cap_inst_gt, bridge, tau_eval, device
        )
        prof = profile_bridge_latency(runner, bridge, device)

        all_runs_summary["runs"][run_name] = {
            "res": res,
            "tau_eval": round(float(tau_eval), 5),
            "tau_published": round(float(runner.tau_published), 5),
            "benchmark_a_single_view": res_sv,
            "benchmark_b_multiview_tracks": res_mv,
            "benchmark_c_bs3_viewpoint_pairs": res_bs3,
            "latency_profile": prof,
        }

        # Print concise headline console summary
        sv_z20 = res_sv["modes"]["s1b_v3_z20_raw"]
        sv_zhi = res_sv["modes"]["s1b_v3_zhi_raw"]
        sv_orc = res_sv["modes"]["oracle_gt_depth_qmg_mask"]
        mv_nat = res_mv["native_s1b_zhi_native_pose"]
        mv_odo = res_mv["native_s1b_zhi_odom_pose"]
        bs3_zhi = res_bs3["s1b_v3_zhi_raw"]
        print(
            f">>> [{run_name}] AUROC={res_sv['auroc_presence']*100:.2f}% EmptyFPR={res_sv['empty_fpr']*100:.2f}% ({res_sv['empty_fp_count']}/{res_sv['n_empty']})\n"
            f"  [Single-View Micro <1%] z20 med={sv_z20['micro']['surf_t1']['median']:.3f}m (E2E@50={sv_z20['micro']['e2e_rec_050']*100:.1f}%) | "
            f"z_hi med={sv_zhi['micro']['surf_t1']['median']:.3f}m (E2E@50={sv_zhi['micro']['e2e_rec_050']*100:.1f}%) | "
            f"GTdepth med={sv_orc['micro']['surf_t1']['median']:.3f}m (E2E@50={sv_orc['micro']['e2e_rec_050']*100:.1f}%)\n"
            f"  [Multi-View Native Pose z_hi] ALL gated: SV={mv_nat['all']['gated_tracks']['sv_best_p']['median']:.3f}m -> "
            f"T1-Prec={mv_nat['all']['gated_tracks']['mv_top1_prec']['median']:.3f}m -> TopK-Mahal={mv_nat['all']['gated_tracks']['mv_topk_mahal']['median']:.3f}m | "
            f"MICRO gated: SV={mv_nat['micro']['gated_tracks']['sv_best_p']['median']:.3f}m -> TopK-Mahal={mv_nat['micro']['gated_tracks']['mv_topk_mahal']['median']:.3f}m\n"
            f"  [Multi-View Odom Pose z_hi]   ALL gated: SV={mv_odo['all']['gated_tracks']['sv_best_p']['median']:.3f}m -> "
            f"TopK-Mahal={mv_odo['all']['gated_tracks']['mv_topk_mahal']['median']:.3f}m | "
            f"MICRO gated: SV={mv_odo['micro']['gated_tracks']['sv_best_p']['median']:.3f}m -> TopK-Mahal={mv_odo['micro']['gated_tracks']['mv_topk_mahal']['median']:.3f}m\n"
            f"  [BS3 115 Pairs z_hi] 2v-trans mean/med={bs3_zhi['subA_2view_transformed_err']['mean']:.3f}/{bs3_zhi['subA_2view_transformed_err']['median']:.3f}m | "
            f"4v-fused={bs3_zhi['fused_4view_err']['mean']:.3f}/{bs3_zhi['fused_4view_err']['median']:.3f}m | "
            f"cons={bs3_zhi['cross_view_consistency']['mean']:.3f}/{bs3_zhi['cross_view_consistency']['median']:.3f}m\n"
            f"  [Latency b1] QMG={prof['qmg_head_v1']['mean_ms']:.2f}ms | Bridge(v1/v4 zhi)={prof['bridge_topk_mahal_v1_zhi280']['mean_ms']:.2f}/{prof['bridge_topk_mahal_v4_zhi280']['mean_ms']:.2f}ms | "
            f"Combined(v1)={prof['combined_qmg_plus_bridge_v1_zhi280']['mean_ms']:.2f}ms (deltaVRAM={prof['combined_qmg_plus_bridge_v1_zhi280']['delta_vram_mib']:.1f}MiB)",
            flush=True,
        )

        del runner, extra_vis
        torch.cuda.empty_cache()

    all_runs_summary["total_elapsed_sec"] = round(time.perf_counter() - t_start, 2)
    out_path = WORK / "eval_summary.json"
    out_path.write_text(json.dumps(all_runs_summary, indent=2))
    print(f"\n[DONE] Full JSON receipt saved -> {out_path} (total {all_runs_summary['total_elapsed_sec']}s)", flush=True)


if __name__ == "__main__":
    main()
