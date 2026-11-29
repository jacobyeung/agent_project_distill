"""1-command fast-falsification evaluator producing paired JSON receipts.

Evaluates:
  1. `K1-heldout` (`n=53`) geometry:
     - `arm_c_parity`: verifies exact unmodified `Arm C` Step-0 and/or Step-N (`train_arm_c.py` checkpoint)
       parity through `arm_c_loader.py` (`rot_med <= 0.1 deg`, `delta1 <= 0.2 pp` vs reference JSON).
     - `native`: evaluates deployable `Arm C` + `NativeMetricDepthHead` + `NativePoseScaleGravityHead`
       (ZERO `da3_metric` ViT) or a consolidated single-checkpoint bundle.
  2. Habitat `E0` `90 deg` FoV depth (`habitat_rand100_smoke20_rgb_gtdepth_100frames.npz`):
     - Evaluates BOTH `raw` (no `K` supplied) and `fovfix` (`K` supplied, single focal scaling
       `zK = z0 * (|fx|/W)/(|fx_pred|/W)`), reporting `absrel`, `delta1`, `delta2`, `si_absrel`,
       and `median_scale_ratio`.
  3. `batch=1` p50 / p95 latency and peak GPU VRAM.
"""

from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn.functional as F
from torch.utils.data import DataLoader

from .arm_c_loader import DEFAULT_DA3_DIR, ArmCPretrainedTrunk, TinyArmCTrunk
from .config import NativeDepthConfig
from .data_k1_local import (
    DEFAULT_EXCL_DIR,
    DEFAULT_FRAMES_ROOT,
    DEFAULT_MANIFEST_PATH,
    LocalK1CaptureDataset,
    collate_k1_batch,
)
from .eval_stage1a import _aggregate_metrics, compute_clip_geometry_metrics
from .native_depth import NativeMetricDepthHead, NativePoseScaleGravityHead, apply_single_focal_scaling

DEFAULT_HABITAT_E0_NPZ = (
    "/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/"
    "habitat_rand100_smoke20_rgb_gtdepth_100frames.npz"
)
DEFAULT_IMAGENET_MEAN = (0.485, 0.456, 0.406)
DEFAULT_IMAGENET_STD = (0.229, 0.224, 0.225)


def _norm_rgb_imagenet(rgb_u8: np.ndarray, size_hw: Tuple[int, int]) -> torch.Tensor:
    """Convert `[N, H, W, 3]` uint8 RGB into ImageNet-normalized `[1, N, 3, H_out, W_out]` float32."""
    x = torch.from_numpy(rgb_u8).permute(0, 3, 1, 2).float() / 255.0
    if x.shape[-2:] != size_hw:
        x = F.interpolate(x, size=size_hw, mode="bilinear", align_corners=False, antialias=True)
    mean = torch.tensor(DEFAULT_IMAGENET_MEAN, dtype=torch.float32).view(1, 3, 1, 1)
    std = torch.tensor(DEFAULT_IMAGENET_STD, dtype=torch.float32).view(1, 3, 1, 1)
    return ((x - mean) / std).unsqueeze(0)


def _compute_depth_metrics_np(pred: np.ndarray, gt: np.ndarray, valid: np.ndarray) -> Dict[str, float]:
    p = np.asarray(pred, dtype=np.float64)[valid]
    g = np.asarray(gt, dtype=np.float64)[valid]
    keep = np.isfinite(p) & np.isfinite(g) & (p > 1e-4) & (g > 1e-4)
    if not np.any(keep):
        return {
            "absrel": float("nan"),
            "si_absrel": float("nan"),
            "delta1": float("nan"),
            "delta2": float("nan"),
            "median_scale_ratio": float("nan"),
        }
    p = p[keep]
    g = g[keep]
    ratio = p / g
    thresh = np.maximum(ratio, 1.0 / np.clip(ratio, 1e-8, None))
    s_align = float(np.median(g / p))
    return {
        "absrel": float(np.mean(np.abs(p - g) / g)),
        "si_absrel": float(np.mean(np.abs(p * s_align - g) / g)),
        "delta1": float(np.mean(thresh < 1.25)),
        "delta2": float(np.mean(thresh < 1.25**2)),
        "median_scale_ratio": float(np.median(ratio)),
    }


def _compare_to_reference(
    overall: Dict[str, float],
    ref_json_path: Optional[str | Path],
    rot_tol_deg: float = 0.1,
    delta1_tol_pp: float = 0.2,
    per_clip: Optional[Sequence[Dict[str, object]]] = None,
    per_clip_rot_tol_deg: float = 0.25,
    per_clip_delta1_tol_pp: float = 0.5,
) -> Optional[Dict[str, object]]:
    if ref_json_path is None or str(ref_json_path) == "":
        return None
    rp = Path(ref_json_path)
    if not rp.is_file():
        raise FileNotFoundError(f"Reference JSON not found: {rp}")
    ref_payload = json.loads(rp.read_text())
    ref_overall = ref_payload.get("overall", ref_payload)

    rot_pred = float(overall["rot_med_deg"])
    rot_ref = float(ref_overall["rot_med_deg"])
    rot_diff = abs(rot_pred - rot_ref)

    d1_pred = float(overall["delta1"])
    d1_ref = float(ref_overall["delta1"])
    d1_diff_pp = abs(d1_pred - d1_ref) * 100.0

    aggregate_passed = (rot_diff <= rot_tol_deg) and (d1_diff_pp <= delta1_tol_pp)
    per_clip_passed = True
    per_clip_summary: Optional[Dict[str, object]] = None

    ref_per_clip = ref_payload.get("per_clip")
    if per_clip is not None and isinstance(ref_per_clip, list) and len(ref_per_clip) > 0:
        ref_by_cap = {str(r["capture_id"]): r for r in ref_per_clip if isinstance(r, dict) and "capture_id" in r}
        pred_by_cap = {str(r["capture_id"]): r for r in per_clip if isinstance(r, dict) and "capture_id" in r}
        shared_caps = sorted(set(ref_by_cap.keys()) & set(pred_by_cap.keys()))
        max_rot_diff = 0.0
        max_d1_diff_pp = 0.0
        worst_rot_cap = ""
        worst_d1_cap = ""
        for cid in shared_caps:
            pr = pred_by_cap[cid]
            rr = ref_by_cap[cid]
            r_d = abs(float(pr.get("rot_med_deg", 0.0)) - float(rr.get("rot_med_deg", 0.0)))
            d1_d = abs(float(pr.get("delta1", 0.0)) - float(rr.get("delta1", 0.0))) * 100.0
            if r_d >= max_rot_diff:
                max_rot_diff = r_d
                worst_rot_cap = cid
            if d1_d >= max_d1_diff_pp:
                max_d1_diff_pp = d1_d
                worst_d1_cap = cid
        per_clip_passed = (
            len(shared_caps) > 0
            and max_rot_diff <= per_clip_rot_tol_deg
            and max_d1_diff_pp <= per_clip_delta1_tol_pp
        )
        per_clip_summary = {
            "matched_captures": len(shared_caps),
            "max_rot_diff_deg": round(max_rot_diff, 5),
            "worst_rot_capture": worst_rot_cap,
            "per_clip_rot_tol_deg": per_clip_rot_tol_deg,
            "max_delta1_diff_pp": round(max_d1_diff_pp, 5),
            "worst_delta1_capture": worst_d1_cap,
            "per_clip_delta1_tol_pp": per_clip_delta1_tol_pp,
            "per_clip_passed": per_clip_passed,
        }

    passed = aggregate_passed and per_clip_passed
    return {
        "reference_json": str(rp),
        "rot_med_deg_pred": rot_pred,
        "rot_med_deg_ref": rot_ref,
        "rot_med_diff_deg": rot_diff,
        "rot_tol_deg": rot_tol_deg,
        "delta1_pred": d1_pred,
        "delta1_ref": d1_ref,
        "delta1_diff_pp": d1_diff_pp,
        "delta1_tol_pp": delta1_tol_pp,
        "absrel_pred": float(overall.get("absrel", float("nan"))),
        "absrel_ref": float(ref_overall.get("absrel", float("nan"))),
        "si_absrel_pred": float(overall.get("si_absrel", float("nan"))),
        "si_absrel_ref": float(ref_overall.get("si_absrel", float("nan"))),
        "gravity_err_deg_pred": float(overall.get("gravity_err_deg", float("nan"))),
        "gravity_err_deg_ref": float(ref_overall.get("gravity_err_deg", float("nan"))),
        "aggregate_passed": aggregate_passed,
        "per_clip_check": per_clip_summary,
        "parity_passed": passed,
    }


def _resolve_geometry_heads_trained(model_cfg: object) -> Tuple[bool, int, Dict[str, bool]]:
    """Require actual geometry-subsystem training provenance for `heads_trained=True` (reject LM-only steps!)."""
    if not isinstance(model_cfg, dict):
        return False, 0, {"lm": False, "geometry": False, "slots": False, "vla": False}
    opt_steps = int(model_cfg.get("optimizer_steps", 0))
    ts = model_cfg.get("trained_subsystems")
    if isinstance(ts, dict):
        ts_clean = {k: bool(v) for k, v in ts.items()}
        return bool(ts_clean.get("geometry", False)), opt_steps, ts_clean
    # Legacy pre-v4 bundle without per-subsystem provenance: require optimizer_steps > 0
    return bool(opt_steps > 0), opt_steps, {"lm": False, "geometry": bool(opt_steps > 0), "slots": False, "vla": False}


@torch.no_grad()
def eval_k1_arm_c_parity(
    device: torch.device,
    da3_dir: str | Path = DEFAULT_DA3_DIR,
    delta_ckpt: Optional[str | Path] = None,
    trunk_mode: str = "last4",
    rope_max_coord: int = 27,
    manifest_path: str = DEFAULT_MANIFEST_PATH,
    frames_root: str = DEFAULT_FRAMES_ROOT,
    excl_dir: str = DEFAULT_EXCL_DIR,
    gt_root: Optional[str | Path] = None,
    num_views: int = 16,
    grid_size: int = 20,
    max_clips: Optional[int] = None,
    ref_json: Optional[str | Path] = None,
    use_stage1a_heads_for_delta: bool = True,
) -> Dict[str, object]:
    """Run exact `K1-heldout` (`n=53`) evaluation through `arm_c_loader.py` for Step-0 or Step-N parity."""
    from .stage1a_arm_c import ArmCGeoDepthHead, ArmCGeoPoseHead

    trunk = ArmCPretrainedTrunk(
        da3_path=da3_dir,
        delta_ckpt=None,
        trunk_mode=trunk_mode,  # type: ignore[arg-type]
        rope_max_coord=rope_max_coord,
        include_metric_teacher=True,  # Reference metric scale strictly for Stage-1A Arm C parity check
        compute_file_hashes=True,
    )

    pose_head = ArmCGeoPoseHead(d_in=trunk.d_cat, d_hidden=512)
    depth_head = ArmCGeoDepthHead(d_in=trunk.d_cat, d_hidden=384)

    if delta_ckpt is not None and str(delta_ckpt) != "":
        aux = {"pose_head": pose_head, "depth_head": depth_head} if use_stage1a_heads_for_delta else None
        trunk.load_arm_c_delta(
            delta_ckpt=delta_ckpt,
            aux_modules=aux,
            strict_trunk_keys=True,
            compute_file_hashes=True,
        )

    trunk = trunk.to(device).eval()
    pose_head = pose_head.to(device).eval()
    depth_head = depth_head.to(device).eval()

    val_ds = LocalK1CaptureDataset(
        split="val",
        num_views=num_views,
        grid_h=grid_size,
        grid_w=grid_size,
        manifest_path=manifest_path,
        frames_root=frames_root,
        excl_dir=excl_dir,
        gt_root=gt_root,
        random_subsample=False,
    )
    loader = DataLoader(val_ds, batch_size=1, shuffle=False, num_workers=2, collate_fn=collate_k1_batch)

    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats(device)

    per_clip: List[Dict[str, object]] = []
    by_dataset: Dict[str, List[Dict[str, object]]] = {}
    clip_latencies_ms: List[float] = []
    t0 = time.monotonic()

    for idx, batch in enumerate(loader):
        if max_clips is not None and idx >= max_clips:
            break
        rgb_da3 = batch["rgb_da3"].to(device, non_blocking=True)
        vm = batch["view_mask"].to(device, non_blocking=True)

        if device.type == "cuda":
            torch.cuda.synchronize(device)
        tc0 = time.monotonic()

        tout = trunk(rgb_da3)
        assert tout.da3_metric_depth is not None and tout.da3_metric_scale is not None
        h2, w2 = tout.grid_hw
        bsz = rgb_da3.shape[0]
        pose_out = pose_head(
            cam_tokens=tout.cam_tokens,
            patch_tokens=tout.patch_tokens,
            grid_hw=tout.grid_hw,
            merged_hw=(h2 // 2, w2 // 2),
            r_da3=tout.r_base,
            t_da3=tout.t_base * tout.da3_metric_scale.view(bsz, 1, 1),
            log_fx_w_da3=tout.log_fx_w_base,
            log_fy_h_da3=tout.log_fy_h_base,
        )
        depth_out = depth_head(
            patch_tokens=tout.patch_tokens,
            grid_hw=tout.grid_hw,
            da3_depth_grid=tout.da3_metric_depth,
            da3_conf_grid=tout.z_rel_conf,
        )

        if device.type == "cuda":
            torch.cuda.synchronize(device)
        clip_latencies_ms.append((time.monotonic() - tc0) * 1000.0)

        m = compute_clip_geometry_metrics(
            rot_pred=pose_out.rot_canon[0],
            trans_pred=pose_out.trans_canon[0],
            depth_pred=depth_out.depth[0],
            gravity_pred=pose_out.gravity[0],
            log_fx_w_pred=pose_out.log_fx_w[0],
            rot_gt=batch["rot_gt"][0],
            trans_gt=batch["trans_gt"][0],
            depth_gt=batch["depth_gt"][0],
            depth_valid=batch["depth_valid"][0],
            gravity_gt=batch["gravity_gt"][0],
            log_fx_w_gt=batch["log_fx_w_gt"][0],
            view_mask=batch["view_mask"][0],
        )
        ds_name = str(batch["dataset"][0])
        row: Dict[str, object] = {
            "capture_id": str(batch["capture_id"][0]),
            "dataset": ds_name,
            **m,
        }
        per_clip.append(row)
        by_dataset.setdefault(ds_name, []).append(row)

    elapsed_s = time.monotonic() - t0
    overall = _aggregate_metrics(per_clip)
    by_ds_agg = {ds: _aggregate_metrics(rows) for ds, rows in sorted(by_dataset.items())}
    lat_arr = np.asarray(clip_latencies_ms, dtype=np.float64)
    steady = lat_arr[1:] if lat_arr.size > 2 else lat_arr

    peak_vram_gib = (
        float(torch.cuda.max_memory_allocated(device)) / (1024.0**3) if device.type == "cuda" else 0.0
    )
    comparison = _compare_to_reference(overall, ref_json, per_clip=per_clip)

    return {
        "eval_mode": "arm_c_parity",
        "num_clips": len(per_clip),
        "elapsed_sec": round(elapsed_s, 3),
        "latency_batch1_ms": {
            "p50": round(float(np.percentile(steady, 50)), 2) if steady.size else 0.0,
            "p95": round(float(np.percentile(steady, 95)), 2) if steady.size else 0.0,
            "mean": round(float(np.mean(steady)), 2) if steady.size else 0.0,
        },
        "peak_vram_gib": round(peak_vram_gib, 3),
        "load_manifest": trunk.load_manifest.to_dict(),
        "overall": overall,
        "by_dataset": by_ds_agg,
        "per_clip": per_clip,
        "parity_check": comparison,
    }


@torch.no_grad()
def eval_k1_native_bundle(
    device: torch.device,
    bundle_dir: str | Path,
    manifest_path: str = DEFAULT_MANIFEST_PATH,
    frames_root: str = DEFAULT_FRAMES_ROOT,
    excl_dir: str = DEFAULT_EXCL_DIR,
    gt_root: Optional[str | Path] = None,
    num_views: int = 16,
    grid_size: int = 20,
    max_clips: Optional[int] = None,
    ref_json: Optional[str | Path] = None,
    offline: bool = True,
) -> Dict[str, object]:
    """Evaluate a cold-loaded consolidated Spatial-V2 bundle on `K1-heldout` (ZERO `da3_metric` ViT, P1.10)."""
    from .stage2_model import ArmCNativeFrontend
    from .train_stage2 import cold_load_consolidated_bundle

    load_dtype = torch.bfloat16 if device.type == "cuda" else None
    model, meta = cold_load_consolidated_bundle(bundle_dir, device=device, dtype=load_dtype, offline=offline)
    model.eval()
    if not isinstance(model.frontend, ArmCNativeFrontend):
        raise RuntimeError(
            f"eval_k1_native_bundle requires frontend='arm_c_native', got {type(model.frontend).__name__}"
        )

    trunk = model.frontend.trunk
    depth_head = model.frontend.depth_head
    pose_head = model.frontend.pose_head

    val_ds = LocalK1CaptureDataset(
        split="val",
        num_views=num_views,
        grid_h=grid_size,
        grid_w=grid_size,
        manifest_path=manifest_path,
        frames_root=frames_root,
        excl_dir=excl_dir,
        gt_root=gt_root,
        random_subsample=False,
    )
    loader = DataLoader(val_ds, batch_size=1, shuffle=False, num_workers=2, collate_fn=collate_k1_batch)

    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats(device)

    per_clip: List[Dict[str, object]] = []
    by_dataset: Dict[str, List[Dict[str, object]]] = {}
    clip_latencies_ms: List[float] = []
    t0 = time.monotonic()

    for idx, batch in enumerate(loader):
        if max_clips is not None and idx >= max_clips:
            break
        rgb_da3 = batch["rgb_da3"].to(device, non_blocking=True)
        vm = batch["view_mask"].to(device, non_blocking=True)

        if device.type == "cuda":
            torch.cuda.synchronize(device)
        tc0 = time.monotonic()

        tout = trunk(rgb_da3, view_mask=vm)
        geo_out = pose_head(tout, depth_head, K_supplied=None, view_mask=vm)

        if device.type == "cuda":
            torch.cuda.synchronize(device)
        clip_latencies_ms.append((time.monotonic() - tc0) * 1000.0)

        m = compute_clip_geometry_metrics(
            rot_pred=geo_out.pose_out.rot_canon[0],
            trans_pred=geo_out.pose_out.trans_canon[0],
            depth_pred=geo_out.z_final[0],
            gravity_pred=geo_out.pose_out.gravity[0],
            log_fx_w_pred=geo_out.pose_out.log_fx_w[0],
            rot_gt=batch["rot_gt"][0],
            trans_gt=batch["trans_gt"][0],
            depth_gt=batch["depth_gt"][0],
            depth_valid=batch["depth_valid"][0],
            gravity_gt=batch["gravity_gt"][0],
            log_fx_w_gt=batch["log_fx_w_gt"][0],
            view_mask=batch["view_mask"][0],
        )
        ds_name = str(batch["dataset"][0])
        row: Dict[str, object] = {
            "capture_id": str(batch["capture_id"][0]),
            "dataset": ds_name,
            **m,
        }
        per_clip.append(row)
        by_dataset.setdefault(ds_name, []).append(row)

    elapsed_s = time.monotonic() - t0
    overall = _aggregate_metrics(per_clip)
    by_ds_agg = {ds: _aggregate_metrics(rows) for ds, rows in sorted(by_dataset.items())}
    lat_arr = np.asarray(clip_latencies_ms, dtype=np.float64)
    steady = lat_arr[1:] if lat_arr.size > 2 else lat_arr

    peak_vram_gib = (
        float(torch.cuda.max_memory_allocated(device)) / (1024.0**3) if device.type == "cuda" else 0.0
    )
    comparison = _compare_to_reference(overall, ref_json, per_clip=per_clip)

    model_cfg = meta.get("model_config", {})
    geom_trained, opt_steps, trained_subsystems = _resolve_geometry_heads_trained(model_cfg)
    return {
        "eval_mode": "native_k1",
        "bundle_dir": str(bundle_dir),
        "heads_trained": geom_trained,
        "optimizer_steps": opt_steps,
        "trained_subsystems": trained_subsystems,
        "da3_metric_exported": False,
        "verified_fp32_count": meta.get("verified_fp32_count"),
        "num_clips": len(per_clip),
        "elapsed_sec": round(elapsed_s, 3),
        "latency_batch1_ms": {
            "p50": round(float(np.percentile(steady, 50)), 2) if steady.size else 0.0,
            "p95": round(float(np.percentile(steady, 95)), 2) if steady.size else 0.0,
            "mean": round(float(np.mean(steady)), 2) if steady.size else 0.0,
        },
        "peak_vram_gib": round(peak_vram_gib, 3),
        "overall": overall,
        "by_dataset": by_ds_agg,
        "per_clip": per_clip,
        "parity_check": comparison,
    }


@torch.no_grad()
def eval_habitat_e0_fov(
    device: torch.device,
    npz_path: str | Path = DEFAULT_HABITAT_E0_NPZ,
    da3_dir: str | Path = DEFAULT_DA3_DIR,
    delta_ckpt: Optional[str | Path] = None,
    bundle_dir: Optional[str | Path] = None,
    grid_size: int = 20,
    rope_max_coord: int = 27,
    max_episodes: Optional[int] = None,
    tiny: bool = False,
    offline: bool = True,
) -> Dict[str, object]:
    """Evaluate Habitat `E0` `90 deg` FoV depth (`raw` vs single-focal-scaled `fovfix`) + separate single-pass latency.

    When `bundle_dir` is supplied, cold-loads the trained native heads from the consolidated bundle
    (`heads_trained=True`). Otherwise explicitly marks `heads_trained=False` so untrained-head smoke
    metrics are never confused with trained checkpoint performance (P1.10, P2).
    """
    npz = np.load(str(npz_path), allow_pickle=True)
    rgbs = npz["rgb"]  # [100, 512, 512, 3] uint8
    gt_depths = npz["gt_depth"] if "gt_depth" in npz.files else npz["depth"]  # [100, 512, 512] float32
    episode_ids = npz["episode_ids"] if "episode_ids" in npz.files else (np.arange(len(rgbs)) // 5)
    hfov_deg = float(npz["hfov_deg"].item()) if "hfov_deg" in npz.files else 90.0

    # Group frames by episode
    ep_to_indices: Dict[int, List[int]] = {}
    for i, ep in enumerate(episode_ids.tolist()):
        ep_to_indices.setdefault(int(ep), []).append(i)
    episodes = sorted(ep_to_indices.items())
    if max_episodes is not None:
        episodes = episodes[:max_episodes]

    img_hw = (grid_size * 14, grid_size * 14)
    heads_trained = False
    optimizer_steps = 0
    trained_subsystems: Dict[str, bool] = {"lm": False, "geometry": False, "slots": False, "vla": False}
    weights_source = "random_init_native_heads"

    if bundle_dir is not None and str(bundle_dir) != "":
        from .stage2_model import ArmCNativeFrontend
        from .train_stage2 import cold_load_consolidated_bundle

        load_dtype = torch.bfloat16 if device.type == "cuda" else None
        bundle_model, meta = cold_load_consolidated_bundle(bundle_dir, device=device, dtype=load_dtype, offline=offline)
        bundle_model.eval()
        if not isinstance(bundle_model.frontend, ArmCNativeFrontend):
            raise RuntimeError(
                f"eval_habitat_e0_fov requires frontend='arm_c_native', got {type(bundle_model.frontend).__name__}"
            )
        trunk: ArmCPretrainedTrunk | TinyArmCTrunk = bundle_model.frontend.trunk
        native_depth = bundle_model.frontend.depth_head
        native_pose = bundle_model.frontend.pose_head
        b_cfg = meta.get("model_config", {})
        heads_trained, optimizer_steps, trained_subsystems = _resolve_geometry_heads_trained(b_cfg)
        weights_source = str(bundle_dir)
    elif tiny:
        trunk = TinyArmCTrunk(hidden_size=64, num_heads=4).to(device).eval()
        d_in = trunk.d_cat
        depth_cfg = NativeDepthConfig(d_in=d_in, d_hidden=64)
        native_depth = NativeMetricDepthHead(depth_cfg).to(device).eval()
        native_pose = NativePoseScaleGravityHead(depth_cfg).to(device).eval()
        weights_source = "tiny_random_init"
    else:
        trunk = ArmCPretrainedTrunk(
            da3_path=da3_dir,
            delta_ckpt=None,
            trunk_mode="frozen",
            rope_max_coord=rope_max_coord,
            include_metric_teacher=False,
            compute_file_hashes=False,
        ).to(device).eval()
        d_in = trunk.d_cat
        depth_cfg = NativeDepthConfig(d_in=d_in, d_hidden=256)
        native_depth = NativeMetricDepthHead(depth_cfg).to(device).eval()
        native_pose = NativePoseScaleGravityHead(depth_cfg).to(device).eval()
        if delta_ckpt is not None and str(delta_ckpt) != "":
            manifest = trunk.load_arm_c_delta(
                delta_ckpt=delta_ckpt,
                aux_modules={"depth_head": native_depth, "pose_head": native_pose},
                strict_trunk_keys=True,
                compute_file_hashes=False,
            )
            native_depth = native_depth.to(device).eval()
            native_pose = native_pose.to(device).eval()
            loaded_aux = [k for k in manifest.delta_key_map.values() if k.startswith(("depth_head.", "pose_head."))]
            heads_trained = len(loaded_aux) > 0
            weights_source = str(delta_ckpt) if heads_trained else f"trunk:{delta_ckpt}+random_init_native_heads"

    # Known Habitat pinhole K for HFOV=90 deg on (grid_size, grid_size): fx = fy = W / (2 tan(hfov/2)) = W / 2
    fx_frac = 1.0 / (2.0 * math.tan(math.radians(hfov_deg) * 0.5))
    K_unit = torch.tensor(
        [
            [fx_frac * grid_size, 0.0, 0.5 * grid_size],
            [0.0, fx_frac * grid_size, 0.5 * grid_size],
            [0.0, 0.0, 1.0],
        ],
        dtype=torch.float32,
        device=device,
    )

    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats(device)

    raw_rows: List[Dict[str, float]] = []
    fovfix_rows: List[Dict[str, float]] = []
    focal_ratios: List[float] = []
    raw_latencies_ms: List[float] = []
    fovfix_latencies_ms: List[float] = []

    for _, idxs in episodes:
        rgb_t = _norm_rgb_imagenet(rgbs[idxs], img_hw).to(device)
        n_v = rgb_t.shape[1]
        gt_t = torch.from_numpy(gt_depths[idxs]).float()  # [N, 512, 512]
        gt_grid = F.interpolate(
            gt_t.unsqueeze(1), size=(grid_size, grid_size), mode="nearest"
        ).squeeze(1).numpy()
        valid_grid = np.isfinite(gt_grid) & (gt_grid > 0.1) & (gt_grid < 20.0)

        K_sup = K_unit.view(1, 1, 3, 3).expand(1, n_v, 3, 3)

        # Single-pass RAW timing (trunk + native_pose raw only)
        if device.type == "cuda":
            torch.cuda.synchronize(device)
        t_raw0 = time.monotonic()
        tout = trunk(rgb_t)
        geo_raw = native_pose(tout, native_depth, K_supplied=None)
        if device.type == "cuda":
            torch.cuda.synchronize(device)
        raw_latencies_ms.append((time.monotonic() - t_raw0) * 1000.0)

        # Single-pass FOVFIX timing (trunk + native_pose fovfix only)
        if device.type == "cuda":
            torch.cuda.synchronize(device)
        t_fix0 = time.monotonic()
        tout_fix = trunk(rgb_t)
        geo_fix = native_pose(tout_fix, native_depth, K_supplied=K_sup, K_ref_hw=(grid_size, grid_size))
        if device.type == "cuda":
            torch.cuda.synchronize(device)
        fovfix_latencies_ms.append((time.monotonic() - t_fix0) * 1000.0)

        raw_rows.append(_compute_depth_metrics_np(geo_raw.z_final[0].cpu().numpy(), gt_grid, valid_grid))
        fovfix_rows.append(_compute_depth_metrics_np(geo_fix.z_final[0].cpu().numpy(), gt_grid, valid_grid))
        focal_ratios.extend(geo_fix.focal_ratio[0].cpu().tolist())

    def _agg(rows: Sequence[Dict[str, float]]) -> Dict[str, float]:
        keys = ("absrel", "si_absrel", "delta1", "delta2", "median_scale_ratio")
        return {
            k: round(float(np.nanmean([r[k] for r in rows])), 5) for k in keys
        }

    def _lat_stats(ms_list: List[float]) -> Dict[str, float]:
        arr = np.asarray(ms_list, dtype=np.float64)
        st = arr[1:] if arr.size > 2 else arr
        return {
            "p50": round(float(np.percentile(st, 50)), 2) if st.size else 0.0,
            "p95": round(float(np.percentile(st, 95)), 2) if st.size else 0.0,
            "mean": round(float(np.mean(st)), 2) if st.size else 0.0,
        }

    peak_vram_gib = (
        float(torch.cuda.max_memory_allocated(device)) / (1024.0**3) if device.type == "cuda" else 0.0
    )

    return {
        "eval_mode": "habitat_e0_fov",
        "npz_path": str(npz_path),
        "hfov_deg": hfov_deg,
        "num_episodes": len(episodes),
        "num_frames": sum(len(idxs) for _, idxs in episodes),
        "grid_hw": [grid_size, grid_size],
        "da3_metric_exported": False,
        "heads_trained": heads_trained,
        "optimizer_steps": optimizer_steps,
        "trained_subsystems": trained_subsystems,
        "weights_source": weights_source,
        "raw": _agg(raw_rows),
        "fovfix": _agg(fovfix_rows),
        "median_focal_ratio_applied": round(float(np.median(focal_ratios)), 4) if focal_ratios else 1.0,
        "latency_batch1_ms": _lat_stats(fovfix_latencies_ms),
        "raw_latency_batch1_ms": _lat_stats(raw_latencies_ms),
        "fovfix_latency_batch1_ms": _lat_stats(fovfix_latencies_ms),
        "peak_vram_gib": round(peak_vram_gib, 3),
    }


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Spatial-V2 Fast-Falsification Evaluator (K1-heldout + Habitat E0 + Latency).")
    ap.add_argument(
        "--mode",
        type=str,
        choices=("arm_c_parity", "native_k1", "habitat_e0", "all"),
        default="arm_c_parity",
    )
    ap.add_argument("--da3-dir", type=str, default=DEFAULT_DA3_DIR)
    ap.add_argument("--delta-ckpt", type=str, default=None, help="Optional Stage-1A Arm C delta checkpoint")
    ap.add_argument("--bundle-dir", type=str, default=None, help="Consolidated Spatial-V2 bundle directory for trained native eval")
    ap.add_argument("--trunk-mode", type=str, choices=("last4", "lora16", "frozen"), default="last4")
    ap.add_argument("--rope-max-coord", type=int, default=27)
    ap.add_argument("--manifest", type=str, default=DEFAULT_MANIFEST_PATH)
    ap.add_argument("--frames-root", type=str, default=DEFAULT_FRAMES_ROOT)
    ap.add_argument("--gt-root", type=str, default=None, help="Optional relocated GT .npz root for Orchard staging")
    ap.add_argument("--excl-dir", type=str, default=DEFAULT_EXCL_DIR)
    ap.add_argument("--habitat-npz", type=str, default=DEFAULT_HABITAT_E0_NPZ)
    ap.add_argument("--num-views", type=int, default=16)
    ap.add_argument("--grid-size", type=int, default=20)
    ap.add_argument("--max-clips", type=int, default=None)
    ap.add_argument("--max-episodes", type=int, default=None)
    ap.add_argument("--ref-json", type=str, default=None, help="Reference JSON for paired parity check")
    ap.add_argument("--out-json", type=str, required=True, help="Output JSON receipt path")
    ap.add_argument("--tiny", action="store_true", help="Use TinyArmCTrunk for fast CPU smoke test")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    receipt: Dict[str, object] = {
        "device": str(device),
        "gpu_name": torch.cuda.get_device_name(device) if device.type == "cuda" else "cpu",
        "mode": args.mode,
    }

    if args.mode == "native_k1" or (args.mode == "all" and args.bundle_dir):
        if not args.bundle_dir:
            raise ValueError("--bundle-dir is required when --mode native_k1 is selected.")
        receipt["native_k1_heldout"] = eval_k1_native_bundle(
            device=device,
            bundle_dir=args.bundle_dir,
            manifest_path=args.manifest,
            frames_root=args.frames_root,
            excl_dir=args.excl_dir,
            gt_root=args.gt_root,
            num_views=args.num_views,
            grid_size=args.grid_size,
            max_clips=args.max_clips,
            ref_json=args.ref_json,
        )

    if args.mode in ("arm_c_parity", "all") and not (args.mode == "all" and args.bundle_dir):
        receipt["k1_heldout"] = eval_k1_arm_c_parity(
            device=device,
            da3_dir=args.da3_dir,
            delta_ckpt=args.delta_ckpt,
            trunk_mode=args.trunk_mode,
            rope_max_coord=args.rope_max_coord,
            manifest_path=args.manifest,
            frames_root=args.frames_root,
            excl_dir=args.excl_dir,
            gt_root=args.gt_root,
            num_views=args.num_views,
            grid_size=args.grid_size,
            max_clips=args.max_clips,
            ref_json=args.ref_json,
        )

    if args.mode in ("habitat_e0", "all"):
        receipt["habitat_e0"] = eval_habitat_e0_fov(
            device=device,
            npz_path=args.habitat_npz,
            da3_dir=args.da3_dir,
            delta_ckpt=args.delta_ckpt,
            bundle_dir=args.bundle_dir,
            grid_size=args.grid_size,
            rope_max_coord=args.rope_max_coord,
            max_episodes=args.max_episodes,
            tiny=args.tiny,
        )

    out_p = Path(args.out_json)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt, indent=2), flush=True)


if __name__ == "__main__":
    main()
