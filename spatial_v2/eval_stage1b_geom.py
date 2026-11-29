"""Stage-1B Native Metric Geometry Evaluator (`eval_stage1b_geom.py`).

Evaluates a deployable (`da3_metric_exported=False`) Stage-1B checkpoint (`ArmCPretrainedTrunk` +
`NativeMetricDepthHead` + `NativePoseScaleGravityHead`) against ALL Astra 6.2 `G1` gates:
  1. `K1-heldout` (`n=53 x 16` views, exact `split_sha256`, strict finite denominators):
     - Overall + per-dataset (`arkitscenes`, `scannet`, `scannetpp`)
     - Both `raw` (predicted K) and `fovfix` (calibrated K supplied) depth reads
  2. Zero-shot `Habitat 90 deg E0` (`100` frames / `20` episodes):
     - Exact `run_depth_scale_diagnostic.py` protocol (`0.3m < d_gt < 10.0m`, bilinear upsample
       to `512x512`, waypoint click-lift leg error `L = clamp(r - 0.5, 0, 2.0)`, episode-clustered
       bootstrap 95% CIs)
     - Both `raw` and `fovfix` (`K` supplied), plus `20x20` grid metrics and causal-prefix check
  3. Signed-`fx` mirror & focal-scaling mathematical parity verification
  4. Batch-1 latency (`p50`/`p95`/`mean` ms) & peak VRAM (GiB) for `N in {1, 2, 4, 8, 16}`
     with `da3_metric_exported=False` (asserting `trunk.da3_metric is None`).
"""

from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn.functional as F
from torch.utils.data import DataLoader

from spatial_v2 import arm_c_loader as _acl
from spatial_v2.arm_c_loader import (
    DEFAULT_DA3_DIR,
    ArmCPretrainedTrunk,
    ArmCTrunkOutput,
    compute_file_sha256,
    compute_state_dict_sha256,
)
from spatial_v2.stream_state import ArmCKVCache

# Non-invasive runtime guard if shared arm_c_loader.build_da3_anyview_from_config passes cam_enc=None
_ORIG_BUILD_DA3_ANYVIEW = _acl.build_da3_anyview_from_config


def _safe_build_da3_anyview_from_config(arch_cfg: Optional[Dict[str, Any]] = None) -> torch.nn.Module:
    try:
        return _ORIG_BUILD_DA3_ANYVIEW(arch_cfg)
    except Exception:
        _acl.ensure_da3_importable()
        from depth_anything_3.model.cam_dec import CameraDec
        from depth_anything_3.model.da3 import DepthAnything3Net
        from depth_anything_3.model.dinov2.dinov2 import DinoV2
        from depth_anything_3.model.dualdpt import DualDPT

        cfg = arch_cfg or _acl.DEFAULT_DA3_ARCH_CONFIG
        any_cfg = cfg["anyview"] if "anyview" in cfg else cfg
        return DepthAnything3Net(
            net=DinoV2(**dict(any_cfg["net"])),
            head=DualDPT(**dict(any_cfg["head"])),
            cam_enc=torch.nn.Identity(),
            cam_dec=CameraDec(**dict(any_cfg["cam_dec"])),
            gs_head=None,
        )


_acl.build_da3_anyview_from_config = _safe_build_da3_anyview_from_config
from spatial_v2.config import NativeDepthConfig
from spatial_v2.data_k1_local import (
    DEFAULT_EXCL_DIR,
    DEFAULT_FRAMES_ROOT,
    DEFAULT_MANIFEST_PATH,
    IMAGENET_MEAN,
    IMAGENET_STD,
    LocalK1CaptureDataset,
    collate_k1_batch,
)
from spatial_v2.eval_stage1a import compute_clip_geometry_metrics
from spatial_v2.geo_heads import unproject_depth
from spatial_v2.native_depth import (
    NativeMetricDepthHead,
    NativePoseScaleGravityHead,
    apply_single_focal_scaling,
    build_signed_intrinsics_matrix,
)

DEFAULT_ARM_C_DELTA = (
    "/scratch/jjyeung/orch_home_distill/spatial_v2/runs/"
    "kt6_s1a_arm_c_v1/ckpt_step_001000.pt"
)
DEFAULT_HABITAT_E0_NPZ = (
    "/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/"
    "habitat_rand100_smoke20_rgb_gtdepth_100frames.npz"
)
DEFAULT_HABITAT_E0_META = (
    "/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/"
    "habitat_rand100_smoke20_rgb_gtdepth_100frames_meta.json"
)

PRIMARY_K1_KEYS: Tuple[str, ...] = (
    "rot_med_deg",
    "rot_mean_deg",
    "rot_acc_5deg",
    "rot_acc_15deg",
    "trans_dir_med_deg",
    "trans_dir_mean_deg",
    "trans_acc_15deg",
    "absrel",
    "si_absrel",
    "delta1",
    "scale_ratio",
    "gravity_err_deg",
    "fov_rel_err_pct",
)


def assert_no_da3_metric_in_checkpoint(ckpt_path: str | Path) -> Dict[str, Any]:
    """Load checkpoint metadata and assert ZERO `da3_metric` keys exist in the exported state dict."""
    payload = torch.load(str(ckpt_path), map_location="cpu", weights_only=False)
    sd = payload.get("trainable_state_dict", payload.get("model_state_dict", payload))
    if not isinstance(sd, dict):
        raise RuntimeError(f"Unrecognized checkpoint format at {ckpt_path}")
    bad = [k for k in sd.keys() if "da3_metric" in k]
    if bad:
        raise RuntimeError(
            f"Exported checkpoint {ckpt_path} illegally contains {len(bad)} da3_metric keys: {bad[:5]}"
        )
    return payload


def load_stage1b_deployable_model(
    device: torch.device,
    ckpt_path: Optional[str | Path] = None,
    da3_dir: str | Path = DEFAULT_DA3_DIR,
    arm_c_delta: str | Path = DEFAULT_ARM_C_DELTA,
    rope_max_coord: int = 27,
    compute_hashes: bool = True,
) -> Tuple[ArmCPretrainedTrunk, NativeMetricDepthHead, NativePoseScaleGravityHead, Dict[str, Any]]:
    """Build deployable (`da3_metric_exported=False`) Stage-1B model and load weights strictly."""
    trunk = ArmCPretrainedTrunk(
        da3_path=da3_dir,
        delta_ckpt=None,
        trunk_mode="frozen",
        rope_max_coord=rope_max_coord,
        include_metric_teacher=False,
        compute_file_hashes=compute_hashes,
    )
    if trunk.da3_metric is not None or trunk.include_metric_teacher:
        raise RuntimeError("Deployable Stage-1B trunk MUST have da3_metric=None.")

    depth_cfg = NativeDepthConfig(
        d_in=trunk.d_cat,
        d_hidden=256,
        depth_fov_norm=True,
        use_scale_anchor=True,
        use_4d_flow=True,
        rope_max_coord=rope_max_coord,
    )
    depth_head = NativeMetricDepthHead(depth_cfg)
    pose_head = NativePoseScaleGravityHead(depth_cfg)

    meta_info: Dict[str, Any] = {
        "da3_metric_exported": False,
        "trunk_da3_metric_is_none": trunk.da3_metric is None,
        "ckpt_path": str(ckpt_path) if ckpt_path else None,
    }

    if ckpt_path is not None and str(ckpt_path) != "":
        payload = assert_no_da3_metric_in_checkpoint(ckpt_path)
        manifest = trunk.load_arm_c_delta(
            delta_ckpt=ckpt_path,
            aux_modules={"depth_head": depth_head, "pose_head": pose_head},
            strict_trunk_keys=True,
            compute_file_hashes=compute_hashes,
        )
        # Verify BOTH depth_head and pose_head keys were loaded
        loaded_depth = [k for k in manifest.delta_loaded_keys if k.startswith("depth_head.")]
        loaded_pose = [k for k in manifest.delta_loaded_keys if k.startswith("pose_head.")]
        if not loaded_depth or not loaded_pose:
            raise RuntimeError(
                f"Stage-1B checkpoint {ckpt_path} missing native heads: "
                f"depth_keys={len(loaded_depth)}, pose_keys={len(loaded_pose)}"
            )
        meta_info["step"] = payload.get("step")
        meta_info["ckpt_sha256"] = compute_file_sha256(ckpt_path) if compute_hashes else None
        meta_info["loaded_depth_head_keys"] = len(loaded_depth)
        meta_info["loaded_pose_head_keys"] = len(loaded_pose)
    else:
        # Step-0 baseline: load Arm C step-1000 trunk only, keep native heads at fresh init
        trunk.load_arm_c_delta(
            delta_ckpt=arm_c_delta,
            aux_modules=None,
            strict_trunk_keys=True,
            compute_file_hashes=compute_hashes,
        )
        meta_info["step"] = 0
        meta_info["init_arm_c_delta"] = str(arm_c_delta)

    trunk = trunk.to(device).eval()
    depth_head = depth_head.to(device).eval()
    pose_head = pose_head.to(device).eval()
    meta_info["load_manifest"] = trunk.load_manifest.to_dict()
    return trunk, depth_head, pose_head, meta_info


def aggregate_k1_strict(
    records: List[Dict[str, Any]],
    fail_on_nan: bool = True,
) -> Dict[str, Any]:
    """Aggregate K1 per-clip metrics with explicit finite denominators."""
    if not records:
        raise RuntimeError("K1 evaluation received 0 clip records.")
    num_total = len(records)
    keys = [k for k in records[0].keys() if isinstance(records[0][k], (int, float))]
    out: Dict[str, Any] = {
        "num_clips_total": int(num_total),
        "metric_denominators": {},
    }
    for k in keys:
        vals = [float(r[k]) for r in records]
        finite = [v for v in vals if math.isfinite(v)]
        n_valid = len(finite)
        n_failed = num_total - n_valid
        out["metric_denominators"][k] = {
            "num_valid": int(n_valid),
            "num_total": int(num_total),
            "num_failed": int(n_failed),
        }
        if fail_on_nan and k in PRIMARY_K1_KEYS and n_failed > 0:
            raise RuntimeError(f"K1 metric {k!r} had {n_failed}/{num_total} non-finite clips!")
        out[k] = float(np.mean(finite)) if finite else float("nan")
        if k in ("rot_med_deg", "trans_dir_med_deg", "absrel", "gravity_err_deg", "fov_rel_err_pct"):
            out[f"{k}_median_over_clips"] = float(np.median(finite)) if finite else float("nan")
    return out


@torch.no_grad()
def evaluate_k1_heldout(
    trunk: ArmCPretrainedTrunk,
    depth_head: NativeMetricDepthHead,
    pose_head: NativePoseScaleGravityHead,
    val_loader: DataLoader,
    device: torch.device,
    fail_on_nan: bool = True,
    max_clips: Optional[int] = None,
) -> Dict[str, Any]:
    """Evaluate deployable (`da3_metric_exported=False`) Stage-1B model on K1-heldout (n=53)."""
    trunk.eval()
    depth_head.eval()
    pose_head.eval()

    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats(device)
        torch.cuda.synchronize(device)

    raw_records: List[Dict[str, Any]] = []
    fovfix_records: List[Dict[str, Any]] = []
    by_dataset: Dict[str, List[Dict[str, Any]]] = {}
    clip_times_ms: List[float] = []
    t_start = time.perf_counter()

    for idx, batch in enumerate(val_loader):
        if max_clips is not None and idx >= max_clips:
            break
        rgb_da3 = batch["rgb_da3"].to(device, non_blocking=True)
        vm = batch["view_mask"].to(device, non_blocking=True)
        K_fine = batch["K_fine"].to(device, non_blocking=True)
        h2, w2 = int(batch["depth_gt"].shape[-2]), int(batch["depth_gt"].shape[-1])

        if device.type == "cuda":
            torch.cuda.synchronize(device)
        t0 = time.perf_counter()

        tout = trunk(rgb_da3)
        geo_raw = pose_head(tout, depth_head, K_supplied=None, view_mask=vm)

        if device.type == "cuda":
            torch.cuda.synchronize(device)
        t1 = time.perf_counter()
        clip_times_ms.append((t1 - t0) * 1000.0 / max(1, rgb_da3.shape[0]))

        # Also evaluate fovfix (K supplied) on the same trunk output
        geo_fix = pose_head(tout, depth_head, K_supplied=K_fine, K_ref_hw=(h2, w2), view_mask=vm)

        bsz = rgb_da3.shape[0]
        for b in range(bsz):
            d_gt_b = batch["depth_gt"][b].detach().float().cpu()
            dv_b = batch["depth_valid"][b].detach().bool().cpu() & (d_gt_b > 1e-4) & batch["view_mask"][b].detach().bool().cpu()[:, None, None]

            def _compute_si_rmse(d_pred_b: torch.Tensor) -> Tuple[float, float]:
                if not dv_b.any():
                    return float("nan"), float("nan")
                dp_v = d_pred_b.detach().float().cpu()[dv_b].clamp_min(1e-4)
                dg_v = d_gt_b[dv_b].clamp_min(1e-4)
                log_diff = torch.log(dp_v) - torch.log(dg_v)
                si_log_rmse = float(torch.sqrt(torch.mean((log_diff - log_diff.mean()) ** 2)).item())
                s_med = float(torch.median(dg_v / dp_v).item())
                si_lin_rmse = float(torch.sqrt(torch.mean((dp_v * s_med - dg_v) ** 2)).item())
                return si_log_rmse, si_lin_rmse

            rec_raw = compute_clip_geometry_metrics(
                rot_pred=geo_raw.pose_out.rot_canon[b],
                trans_pred=geo_raw.pose_out.trans_canon[b],
                depth_pred=geo_raw.z_final[b],
                gravity_pred=geo_raw.pose_out.gravity[b],
                log_fx_w_pred=geo_raw.pose_out.log_fx_w[b],
                rot_gt=batch["rot_gt"][b],
                trans_gt=batch["trans_gt"][b],
                depth_gt=batch["depth_gt"][b],
                depth_valid=batch["depth_valid"][b],
                gravity_gt=batch["gravity_gt"][b],
                log_fx_w_gt=batch["log_fx_w_gt"][b],
                view_mask=batch["view_mask"][b],
            )
            si_rmse_raw, si_rmse_m_raw = _compute_si_rmse(geo_raw.z_final[b])
            rec_raw["si_rmse"] = si_rmse_raw
            rec_raw["si_rmse_m"] = si_rmse_m_raw
            rec_raw["capture_id"] = str(batch["capture_id"][b])
            ds_name = str(batch["dataset"][b])
            rec_raw["dataset"] = ds_name
            raw_records.append(rec_raw)
            by_dataset.setdefault(ds_name, []).append(rec_raw)

            rec_fix = compute_clip_geometry_metrics(
                rot_pred=geo_fix.pose_out.rot_canon[b],
                trans_pred=geo_fix.pose_out.trans_canon[b],
                depth_pred=geo_fix.z_final[b],
                gravity_pred=geo_fix.pose_out.gravity[b],
                log_fx_w_pred=geo_fix.pose_out.log_fx_w[b],
                rot_gt=batch["rot_gt"][b],
                trans_gt=batch["trans_gt"][b],
                depth_gt=batch["depth_gt"][b],
                depth_valid=batch["depth_valid"][b],
                gravity_gt=batch["gravity_gt"][b],
                log_fx_w_gt=batch["log_fx_w_gt"][b],
                view_mask=batch["view_mask"][b],
            )
            si_rmse_fix, si_rmse_m_fix = _compute_si_rmse(geo_fix.z_final[b])
            rec_fix["si_rmse"] = si_rmse_fix
            rec_fix["si_rmse_m"] = si_rmse_m_fix
            rec_fix["capture_id"] = str(batch["capture_id"][b])
            rec_fix["dataset"] = ds_name
            fovfix_records.append(rec_fix)

    elapsed = time.perf_counter() - t_start
    overall = aggregate_k1_strict(raw_records, fail_on_nan=fail_on_nan)
    overall_fovfix = aggregate_k1_strict(fovfix_records, fail_on_nan=fail_on_nan)
    by_ds_agg = {
        ds: aggregate_k1_strict(recs, fail_on_nan=fail_on_nan)
        for ds, recs in sorted(by_dataset.items())
    }
    lat_arr = np.asarray(clip_times_ms, dtype=np.float64)
    steady = lat_arr[1:] if lat_arr.size > 2 else lat_arr
    peak_vram_gib = (
        float(torch.cuda.max_memory_allocated(device)) / (1024.0 ** 3)
        if device.type == "cuda"
        else 0.0
    )

    return {
        "num_clips": len(raw_records),
        "elapsed_sec": round(elapsed, 3),
        "da3_metric_exported": False,
        "latency_ms_per_clip": {
            "p50": round(float(np.percentile(steady, 50)), 2) if steady.size else 0.0,
            "p95": round(float(np.percentile(steady, 95)), 2) if steady.size else 0.0,
            "mean": round(float(np.mean(steady)), 2) if steady.size else 0.0,
        },
        "peak_vram_gib": round(peak_vram_gib, 3),
        "overall": overall,
        "overall_fovfix": overall_fovfix,
        "by_dataset": by_ds_agg,
        "per_clip": raw_records,
    }


def _eval_habitat_frame_512(
    d_pred: np.ndarray,
    d_gt: np.ndarray,
    u_click: float,
    v_click: float,
    d_gt_click: float,
    leg_gt_click: float,
    hfov_deg: float = 90.0,
) -> Dict[str, float]:
    """Bit-exact Habitat E0 depth & click-lift leg evaluation matching `run_depth_scale_diagnostic.py`."""
    H, W = d_gt.shape
    valid = (
        np.isfinite(d_gt)
        & (d_gt > 0.3)
        & (d_gt < 10.0)
        & np.isfinite(d_pred)
        & (d_pred > 1e-3)
    )
    if int(np.sum(valid)) < 32:
        return {}

    p = d_pred[valid].astype(np.float64)
    g = d_gt[valid].astype(np.float64)
    ratios = p / g
    med_ratio = float(np.median(ratios))
    iqr_ratio = float(np.percentile(ratios, 75) - np.percentile(ratios, 25))
    abs_rel = float(np.mean(np.abs(p - g) / g))
    rmse_m = float(np.sqrt(np.mean((p - g) ** 2)))
    max_rg = np.maximum(p / g, g / p)
    delta1 = float(np.mean(max_rg < 1.25))
    delta2 = float(np.mean(max_rg < 1.25 ** 2))

    s_oracle = float(np.median(g / p))
    p_si = p * s_oracle
    si_abs_rel = float(np.mean(np.abs(p_si - g) / g))
    si_delta1 = float(np.mean(np.maximum(p_si / g, g / p_si) < 1.25))

    yy = np.arange(H)[:, None]
    lower_mask = valid & (yy >= int(0.50 * H)) & (yy < int(0.95 * H))
    if int(np.sum(lower_mask)) >= 16:
        pl = d_pred[lower_mask].astype(np.float64)
        gl = d_gt[lower_mask].astype(np.float64)
        l_med_ratio = float(np.median(pl / gl))
        l_abs_rel = float(np.mean(np.abs(pl - gl) / gl))
        l_delta1 = float(np.mean(np.maximum(pl / gl, gl / pl) < 1.25))
    else:
        l_med_ratio, l_abs_rel, l_delta1 = med_ratio, abs_rel, delta1

    # Click point evaluation (3x3 median around u_click, v_click)
    px_x = min(max(int(u_click * W), 0), W - 1)
    px_y = min(max(int(v_click * H), 0), H - 1)
    y0, y1 = max(0, px_y - 1), min(H, px_y + 2)
    x0, x1 = max(0, px_x - 1), min(W, px_x + 2)
    d_click_pred = float(np.median(d_pred[y0:y1, x0:x1]))

    f_px = float(W) / (2.0 * math.tan(math.radians(hfov_deg) / 2.0))
    px_pred = d_click_pred * (u_click * float(W) - float(W) / 2.0) / f_px
    rng_pred = math.hypot(px_pred, d_click_pred)
    leg_pred = max(0.0, min(2.0, rng_pred - 0.5))

    steps_gt = int(round(leg_gt_click / 0.25))
    steps_pred = int(round(leg_pred / 0.25))

    click_ratio = d_click_pred / max(d_gt_click, 0.1) if d_gt_click > 0.1 else 1.0
    click_abs_rel = abs(d_click_pred - d_gt_click) / max(d_gt_click, 0.1) if d_gt_click > 0.1 else 0.0
    leg_err_m = abs(leg_pred - leg_gt_click)
    step_err = abs(steps_pred - steps_gt)

    return {
        "med_ratio": med_ratio,
        "iqr_ratio": iqr_ratio,
        "abs_rel": abs_rel,
        "si_abs_rel": si_abs_rel,
        "rmse_m": rmse_m,
        "delta1": delta1,
        "delta2": delta2,
        "si_delta1": si_delta1,
        "lower_med_ratio": l_med_ratio,
        "lower_abs_rel": l_abs_rel,
        "lower_delta1": l_delta1,
        "click_ratio": click_ratio,
        "click_abs_rel": click_abs_rel,
        "leg_err_m": leg_err_m,
        "step_err": float(step_err),
        "leg_saturated_2m": float(leg_pred >= 1.999),
        "gt_saturated_2m": float(leg_gt_click >= 1.999),
    }


def _bootstrap_habitat(
    rows: List[Tuple[int, Dict[str, float]]],
    key: str,
    stat: str = "mean",
    n_boot: int = 2000,
    seed: int = 42,
) -> Dict[str, Any]:
    by_ep: Dict[int, List[float]] = {}
    all_vals: List[float] = []
    for ep, rec in rows:
        if key in rec and math.isfinite(rec[key]):
            by_ep.setdefault(ep, []).append(float(rec[key]))
            all_vals.append(float(rec[key]))
    if not all_vals:
        return {"point": float("nan"), "ci95": [float("nan"), float("nan")]}
    ep_vals = np.asarray(
        [np.mean(by_ep[k]) if stat == "mean" else np.median(by_ep[k]) for k in sorted(by_ep.keys())],
        dtype=np.float64,
    )
    arr_all = np.asarray(all_vals, dtype=np.float64)
    point = float(np.mean(arr_all) if stat == "mean" else np.median(arr_all))
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(ep_vals), size=(n_boot, len(ep_vals)))
    samp = ep_vals[idx]
    bstat = np.mean(samp, axis=1) if stat == "mean" else np.median(samp, axis=1)
    return {
        "point": round(point, 5),
        "ci95": [round(float(np.percentile(bstat, 2.5)), 5), round(float(np.percentile(bstat, 97.5)), 5)],
    }


def _summarize_habitat_arm(rows: List[Tuple[int, Dict[str, float]]]) -> Dict[str, Any]:
    if not rows:
        return {}
    all_recs = [r for _, r in rows]
    med_ratios = [r["med_ratio"] for r in all_recs]
    return {
        "num_frames": len(all_recs),
        "med_ratio_median": round(float(np.median(med_ratios)), 5),
        "med_ratio_mean": round(float(np.mean(med_ratios)), 5),
        "iqr_ratio_median": round(float(np.median([r["iqr_ratio"] for r in all_recs])), 5),
        "abs_rel": round(float(np.mean([r["abs_rel"] for r in all_recs])), 5),
        "si_abs_rel": round(float(np.mean([r["si_abs_rel"] for r in all_recs])), 5),
        "rmse_m": round(float(np.mean([r["rmse_m"] for r in all_recs])), 5),
        "delta1": round(float(np.mean([r["delta1"] for r in all_recs])), 5),
        "delta2": round(float(np.mean([r["delta2"] for r in all_recs])), 5),
        "si_delta1": round(float(np.mean([r["si_delta1"] for r in all_recs])), 5),
        "lower_med_ratio": round(float(np.median([r["lower_med_ratio"] for r in all_recs])), 5),
        "lower_abs_rel": round(float(np.mean([r["lower_abs_rel"] for r in all_recs])), 5),
        "lower_delta1": round(float(np.mean([r["lower_delta1"] for r in all_recs])), 5),
        "click_ratio_median": round(float(np.median([r["click_ratio"] for r in all_recs])), 5),
        "click_abs_rel": round(float(np.mean([r["click_abs_rel"] for r in all_recs])), 5),
        "leg_err_m": round(float(np.mean([r["leg_err_m"] for r in all_recs])), 5),
        "step_err": round(float(np.mean([r["step_err"] for r in all_recs])), 5),
        "leg_saturated_2m": round(float(np.mean([r["leg_saturated_2m"] for r in all_recs])), 5),
        "gt_saturated_2m": round(float(np.mean([r["gt_saturated_2m"] for r in all_recs])), 5),
        "bootstrap_ci95": {
            "med_ratio_median": _bootstrap_habitat(rows, "med_ratio", stat="median"),
            "abs_rel": _bootstrap_habitat(rows, "abs_rel", stat="mean"),
            "si_abs_rel": _bootstrap_habitat(rows, "si_abs_rel", stat="mean"),
            "delta1": _bootstrap_habitat(rows, "delta1", stat="mean"),
            "leg_err_m": _bootstrap_habitat(rows, "leg_err_m", stat="mean"),
        },
    }


def _norm_rgb_batch(rgb_u8: np.ndarray, size_hw: Tuple[int, int], device: torch.device) -> torch.Tensor:
    x = torch.from_numpy(rgb_u8).permute(0, 3, 1, 2).float().to(device) / 255.0
    if x.shape[-2:] != size_hw:
        x = F.interpolate(x, size=size_hw, mode="bilinear", align_corners=False)
    mean = torch.tensor(IMAGENET_MEAN, dtype=torch.float32, device=device).view(1, 3, 1, 1)
    std = torch.tensor(IMAGENET_STD, dtype=torch.float32, device=device).view(1, 3, 1, 1)
    return ((x - mean) / std).unsqueeze(0)


@torch.no_grad()
def evaluate_habitat_e0(
    trunk: ArmCPretrainedTrunk,
    depth_head: NativeMetricDepthHead,
    pose_head: NativePoseScaleGravityHead,
    device: torch.device,
    npz_path: str | Path = DEFAULT_HABITAT_E0_NPZ,
    meta_path: str | Path = DEFAULT_HABITAT_E0_META,
    grid_size: int = 20,
    hfov_deg: float = 90.0,
    eval_causal_prefix: bool = True,
) -> Dict[str, Any]:
    """Zero-shot Habitat 90 deg E0 evaluation (100 frames / 20 episodes, raw + fovfix + click-lift)."""
    trunk.eval()
    depth_head.eval()
    pose_head.eval()

    npz = np.load(str(npz_path), allow_pickle=True)
    rgbs = npz["rgb"]  # [100, 512, 512, 3] uint8
    gt_depths = npz["depth"] if "depth" in npz.files else npz["gt_depth"]  # [100, 512, 512]
    meta_records = json.loads(Path(meta_path).read_text())["records"]
    assert len(meta_records) == len(rgbs), f"Meta length {len(meta_records)} != rgb length {len(rgbs)}"

    by_ep: Dict[int, List[int]] = {}
    for i, rec in enumerate(meta_records):
        by_ep.setdefault(int(rec["ep_idx"]), []).append(i)
    episodes = sorted(by_ep.items())

    img_hw = (grid_size * 14, grid_size * 14)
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

    raw_rows_512: List[Tuple[int, Dict[str, float]]] = []
    fix_rows_512: List[Tuple[int, Dict[str, float]]] = []
    raw_rows_grid: List[Tuple[int, Dict[str, float]]] = []
    fix_rows_grid: List[Tuple[int, Dict[str, float]]] = []
    pred_fx_w_list: List[float] = []
    focal_ratio_list: List[float] = []

    for ep_idx, idxs in episodes:
        rgb_t = _norm_rgb_batch(rgbs[idxs], img_hw, device)
        n_v = rgb_t.shape[1]
        K_sup = K_unit.view(1, 1, 3, 3).expand(1, n_v, 3, 3)

        tout = trunk(rgb_t)
        geo_raw = pose_head(tout, depth_head, K_supplied=None)
        geo_fix = pose_head(tout, depth_head, K_supplied=K_sup, K_ref_hw=(grid_size, grid_size))

        pred_fx_w_list.extend(torch.exp(geo_raw.pose_out.log_fx_w[0]).cpu().tolist())
        focal_ratio_list.extend(geo_fix.focal_ratio[0].cpu().tolist())

        # Upsample 20x20 -> 512x512 bilinearly to match full-resolution Habitat E0 diagnostic
        d_raw_512 = (
            F.interpolate(geo_raw.z_final[0].unsqueeze(1), size=(512, 512), mode="bilinear", align_corners=False)
            .squeeze(1)
            .cpu()
            .numpy()
        )
        d_fix_512 = (
            F.interpolate(geo_fix.z_final[0].unsqueeze(1), size=(512, 512), mode="bilinear", align_corners=False)
            .squeeze(1)
            .cpu()
            .numpy()
        )
        d_raw_g = geo_raw.z_final[0].cpu().numpy()
        d_fix_g = geo_fix.z_final[0].cpu().numpy()

        for k, gi in enumerate(idxs):
            m_rec = meta_records[gi]
            d_gt = gt_depths[gi]
            r_raw = _eval_habitat_frame_512(
                d_raw_512[k],
                d_gt,
                float(m_rec["u_click"]),
                float(m_rec["v_click"]),
                float(m_rec["d_gt_click_m"]),
                float(m_rec["leg_gt_click_m"]),
                hfov_deg=hfov_deg,
            )
            r_fix = _eval_habitat_frame_512(
                d_fix_512[k],
                d_gt,
                float(m_rec["u_click"]),
                float(m_rec["v_click"]),
                float(m_rec["d_gt_click_m"]),
                float(m_rec["leg_gt_click_m"]),
                hfov_deg=hfov_deg,
            )
            if r_raw:
                raw_rows_512.append((ep_idx, r_raw))
            if r_fix:
                fix_rows_512.append((ep_idx, r_fix))

            # Also evaluate on 20x20 grid (matching fast_eval.py)
            gt_g = (
                F.interpolate(torch.from_numpy(d_gt).float()[None, None], size=(grid_size, grid_size), mode="nearest")
                .squeeze()
                .numpy()
            )
            r_raw_g = _eval_habitat_frame_512(
                d_raw_g[k], gt_g, float(m_rec["u_click"]), float(m_rec["v_click"]),
                float(m_rec["d_gt_click_m"]), float(m_rec["leg_gt_click_m"]), hfov_deg=hfov_deg,
            )
            r_fix_g = _eval_habitat_frame_512(
                d_fix_g[k], gt_g, float(m_rec["u_click"]), float(m_rec["v_click"]),
                float(m_rec["d_gt_click_m"]), float(m_rec["leg_gt_click_m"]), hfov_deg=hfov_deg,
            )
            if r_raw_g:
                raw_rows_grid.append((ep_idx, r_raw_g))
            if r_fix_g:
                fix_rows_grid.append((ep_idx, r_fix_g))

    pred_fx_arr = np.asarray(pred_fx_w_list, dtype=np.float64)
    pred_hfov_deg = np.degrees(2.0 * np.arctan(0.5 / np.clip(pred_fx_arr, 1e-3, 10.0)))

    result: Dict[str, Any] = {
        "npz_path": str(npz_path),
        "hfov_deg": hfov_deg,
        "num_episodes": len(episodes),
        "num_frames": len(meta_records),
        "grid_hw": [grid_size, grid_size],
        "da3_metric_exported": False,
        "pred_fx_w_median": round(float(np.median(pred_fx_arr)), 4),
        "pred_hfov_deg_median": round(float(np.median(pred_hfov_deg)), 2),
        "pred_hfov_deg_mean": round(float(np.mean(pred_hfov_deg)), 2),
        "median_focal_ratio_applied": round(float(np.median(focal_ratio_list)), 4),
        "raw": _summarize_habitat_arm(raw_rows_512),
        "fovfix": _summarize_habitat_arm(fix_rows_512),
        "grid_20x20_raw": _summarize_habitat_arm(raw_rows_grid),
        "grid_20x20_fovfix": _summarize_habitat_arm(fix_rows_grid),
    }

    if eval_causal_prefix:
        # Online causal episode-prefix evaluation (frames 0..t, matching run_depth_scale_diagnostic.py)
        c_raw_rows: List[Tuple[int, Dict[str, float]]] = []
        c_fix_rows: List[Tuple[int, Dict[str, float]]] = []
        for ep_idx, idxs in episodes:
            for step_k, gi in enumerate(idxs):
                prefix_idxs = idxs[: step_k + 1]
                rgb_t = _norm_rgb_batch(rgbs[prefix_idxs], img_hw, device)
                n_v = rgb_t.shape[1]
                K_sup = K_unit.view(1, 1, 3, 3).expand(1, n_v, 3, 3)
                tout = trunk(rgb_t)
                geo_raw = pose_head(tout, depth_head, K_supplied=None)
                geo_fix = pose_head(tout, depth_head, K_supplied=K_sup, K_ref_hw=(grid_size, grid_size))
                d_r = (
                    F.interpolate(geo_raw.z_final[0, -1:].unsqueeze(1), size=(512, 512), mode="bilinear", align_corners=False)[0, 0]
                    .cpu()
                    .numpy()
                )
                d_f = (
                    F.interpolate(geo_fix.z_final[0, -1:].unsqueeze(1), size=(512, 512), mode="bilinear", align_corners=False)[0, 0]
                    .cpu()
                    .numpy()
                )
                m_rec = meta_records[gi]
                d_gt = gt_depths[gi]
                rr = _eval_habitat_frame_512(
                    d_r, d_gt, float(m_rec["u_click"]), float(m_rec["v_click"]),
                    float(m_rec["d_gt_click_m"]), float(m_rec["leg_gt_click_m"]), hfov_deg=hfov_deg,
                )
                rf = _eval_habitat_frame_512(
                    d_f, d_gt, float(m_rec["u_click"]), float(m_rec["v_click"]),
                    float(m_rec["d_gt_click_m"]), float(m_rec["leg_gt_click_m"]), hfov_deg=hfov_deg,
                )
                if rr:
                    c_raw_rows.append((ep_idx, rr))
                if rf:
                    c_fix_rows.append((ep_idx, rf))
        result["causal_prefix_raw"] = _summarize_habitat_arm(c_raw_rows)
        result["causal_prefix_fovfix"] = _summarize_habitat_arm(c_fix_rows)

    return result


@torch.no_grad()
def evaluate_habitat_e0_view_ablation(
    trunk: ArmCPretrainedTrunk,
    depth_head: NativeMetricDepthHead,
    pose_head: NativePoseScaleGravityHead,
    device: torch.device,
    npz_path: str | Path = DEFAULT_HABITAT_E0_NPZ,
    meta_path: str | Path = DEFAULT_HABITAT_E0_META,
    grid_size: int = 20,
    hfov_deg: float = 90.0,
) -> Dict[str, Any]:
    """Explicit N=1 vs N=5 vs N=16 diagnostic on Habitat 90 deg E0 (all 100 frames + matched 75 same-scene frames).

    Isolates single-view scale ambiguity (`N=1 -> N=5 -> N=16` trend) from wide-FoV / Habitat domain shift
    (residual gap remaining even at genuine 16-view same-scene `N=16`).
    """
    trunk.eval()
    depth_head.eval()
    pose_head.eval()

    npz = np.load(str(npz_path), allow_pickle=True)
    rgbs = npz["rgb"]
    gt_depths = npz["depth"] if "depth" in npz.files else npz["gt_depth"]
    meta_records = json.loads(Path(meta_path).read_text())["records"]

    img_hw = (grid_size * 14, grid_size * 14)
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

    def _eval_batches(batch_specs: List[Tuple[List[int], List[int]]]) -> Dict[str, Any]:
        """Each spec is (input_global_idxs, eval_positions_within_input)."""
        raw_rows: List[Tuple[int, Dict[str, float]]] = []
        fix_rows: List[Tuple[int, Dict[str, float]]] = []
        pred_fx_list: List[float] = []
        focal_ratios: List[float] = []
        for in_idxs, eval_pos in batch_specs:
            rgb_t = _norm_rgb_batch(rgbs[in_idxs], img_hw, device)
            n_v = rgb_t.shape[1]
            K_sup = K_unit.view(1, 1, 3, 3).expand(1, n_v, 3, 3)
            tout = trunk(rgb_t)
            geo_raw = pose_head(tout, depth_head, K_supplied=None)
            geo_fix = pose_head(tout, depth_head, K_supplied=K_sup, K_ref_hw=(grid_size, grid_size))
            d_raw_512 = (
                F.interpolate(geo_raw.z_final[0].unsqueeze(1), size=(512, 512), mode="bilinear", align_corners=False)
                .squeeze(1)
                .cpu()
                .numpy()
            )
            d_fix_512 = (
                F.interpolate(geo_fix.z_final[0].unsqueeze(1), size=(512, 512), mode="bilinear", align_corners=False)
                .squeeze(1)
                .cpu()
                .numpy()
            )
            fx_vec = torch.exp(geo_raw.pose_out.log_fx_w[0]).cpu().tolist()
            fr_vec = geo_fix.focal_ratio[0].cpu().tolist()
            for pos in eval_pos:
                gi = in_idxs[pos]
                m_rec = meta_records[gi]
                ep_idx = int(m_rec["ep_idx"])
                d_gt = gt_depths[gi]
                pred_fx_list.append(float(fx_vec[pos]))
                focal_ratios.append(float(fr_vec[pos]))
                rr = _eval_habitat_frame_512(
                    d_raw_512[pos], d_gt, float(m_rec["u_click"]), float(m_rec["v_click"]),
                    float(m_rec["d_gt_click_m"]), float(m_rec["leg_gt_click_m"]), hfov_deg=hfov_deg,
                )
                rf = _eval_habitat_frame_512(
                    d_fix_512[pos], d_gt, float(m_rec["u_click"]), float(m_rec["v_click"]),
                    float(m_rec["d_gt_click_m"]), float(m_rec["leg_gt_click_m"]), hfov_deg=hfov_deg,
                )
                if rr:
                    raw_rows.append((ep_idx, rr))
                if rf:
                    fix_rows.append((ep_idx, rf))
        fx_arr = np.asarray(pred_fx_list, dtype=np.float64)
        hfov_arr = np.degrees(2.0 * np.arctan(0.5 / np.clip(fx_arr, 1e-3, 10.0)))
        return {
            "num_frames": len(raw_rows),
            "pred_fx_w_median": round(float(np.median(fx_arr)), 4),
            "pred_hfov_deg_median": round(float(np.median(hfov_arr)), 2),
            "median_focal_ratio_applied": round(float(np.median(focal_ratios)), 4),
            "raw": _summarize_habitat_arm(raw_rows),
            "fovfix": _summarize_habitat_arm(fix_rows),
        }

    # 1. All 100 frames at N=1 (pure single-view)
    specs_n1_all = [([i], [0]) for i in range(len(meta_records))]

    # 2. All 100 frames at N=5 (standard episode grouping)
    by_ep: Dict[int, List[int]] = {}
    for i, rec in enumerate(meta_records):
        by_ep.setdefault(int(rec["ep_idx"]), []).append(i)
    specs_n5_all = [(idxs, list(range(len(idxs)))) for _, idxs in sorted(by_ep.items())]

    # 3. All 100 frames at N=16 (contiguous 16-frame chunks; last chunk [84:100] evaluated on 96..99)
    specs_n16_all: List[Tuple[List[int], List[int]]] = []
    for start in range(0, 96, 16):
        specs_n16_all.append((list(range(start, start + 16)), list(range(16))))
    specs_n16_all.append((list(range(84, 100)), [12, 13, 14, 15]))

    # 4. Matched 75-frame subset from the 3 Habitat scenes that have 25 frames each (genuine same-scene N=16!)
    by_scene: Dict[str, List[int]] = {}
    for i, rec in enumerate(meta_records):
        by_scene.setdefault(str(rec.get("scene", "unknown")), []).append(i)
    scenes_ge16 = {s: idxs for s, idxs in sorted(by_scene.items()) if len(idxs) >= 16}
    matched_idxs = sorted(i for idxs in scenes_ge16.values() for i in idxs)
    matched_set = set(matched_idxs)

    specs_n1_matched = [([i], [0]) for i in matched_idxs]
    specs_n5_matched = [
        (idxs, list(range(len(idxs))))
        for _, idxs in sorted(by_ep.items())
        if all(i in matched_set for i in idxs)
    ]
    specs_n16_same_scene: List[Tuple[List[int], List[int]]] = []
    for s, idxs in sorted(scenes_ge16.items()):
        # Window 1: first 16 frames evaluated on all 16; Window 2: last 16 frames evaluated on remaining tail
        specs_n16_same_scene.append((idxs[:16], list(range(16))))
        rem = len(idxs) - 16
        if rem > 0:
            win2 = idxs[-16:]
            specs_n16_same_scene.append((win2, list(range(16 - rem, 16))))

    return {
        "all_100": {
            "N1": _eval_batches(specs_n1_all),
            "N5_episode": _eval_batches(specs_n5_all),
            "N16_chunked": _eval_batches(specs_n16_all),
        },
        "matched_same_scene_75": {
            "scenes": {s: len(v) for s, v in sorted(scenes_ge16.items())},
            "N1": _eval_batches(specs_n1_matched),
            "N5_episode": _eval_batches(specs_n5_matched),
            "N16_same_scene": _eval_batches(specs_n16_same_scene),
        },
    }


@torch.no_grad()
def evaluate_k1_view_scale_diagnostic(
    trunk: ArmCPretrainedTrunk,
    depth_head: NativeMetricDepthHead,
    pose_head: NativePoseScaleGravityHead,
    val_loader: DataLoader,
    device: torch.device,
    view_counts: Sequence[int] = (1, 5, 16),
) -> Dict[str, Any]:
    """Compare K1-heldout metric scale, AbsRel, d1, and FoV across N=1, 5, 16 on the exact same 53 clips."""
    trunk.eval()
    depth_head.eval()
    pose_head.eval()
    out: Dict[str, Any] = {}
    cached_batches = list(val_loader)
    for n_v in view_counts:
        ratios, absrels, d1s, fov_errs = [], [], [], []
        for batch in cached_batches:
            rgb = batch["rgb_da3"][:, :n_v].to(device, non_blocking=True)
            vm = batch["view_mask"][:, :n_v].to(device, non_blocking=True)
            dgt = batch["depth_gt"][:, :n_v]
            dv = batch["depth_valid"][:, :n_v].bool() & (dgt > 1e-4) & batch["view_mask"][:, :n_v].bool()[:, :, None, None]
            tout = trunk(rgb)
            geo = pose_head(tout, depth_head, K_supplied=None, view_mask=vm)
            for b in range(rgb.shape[0]):
                m_b = dv[b]
                if not m_b.any():
                    continue
                dp = geo.z_final[b].detach().float().cpu()[m_b].clamp_min(1e-4)
                dg = dgt[b].float()[m_b].clamp_min(1e-4)
                r = dp / dg
                ratios.append(float(torch.median(r).item()))
                absrels.append(float(((dp - dg).abs() / dg).mean().item()))
                d1s.append(float((torch.maximum(r, 1.0 / r.clamp_min(1e-6)) < 1.25).float().mean().item()))
                vm_b = batch["view_mask"][b, :n_v].bool()
                fx_p = torch.exp(geo.pose_out.log_fx_w[b].detach().float().cpu()[vm_b])
                fx_g = torch.exp(batch["log_fx_w_gt"][b, :n_v].float()[vm_b])
                fov_errs.append(float(((fx_p - fx_g).abs() / fx_g.clamp_min(1e-6)).mean().item() * 100.0))
        arr_r = np.asarray(ratios, dtype=np.float64)
        out[f"N{n_v}"] = {
            "num_clips": len(ratios),
            "med_ratio_median": round(float(np.median(arr_r)), 5),
            "med_ratio_mean": round(float(np.mean(arr_r)), 5),
            "med_ratio_iqr": round(float(np.percentile(arr_r, 75) - np.percentile(arr_r, 25)), 5),
            "absrel": round(float(np.mean(absrels)), 5),
            "delta1": round(float(np.mean(d1s)), 5),
            "fov_rel_err_pct": round(float(np.mean(fov_errs)), 3),
        }
    return out


@torch.no_grad()
def verify_signed_fx_and_focal_parity(
    depth_head: NativeMetricDepthHead,
    device: torch.device,
) -> Dict[str, Any]:
    """Verify exact signed-fx mirror unprojection parity and single-application focal scaling."""
    bsz, n_v, h2, w2 = 1, 2, 20, 20
    z0 = torch.linspace(1.0, 3.0, bsz * n_v * h2 * w2, device=device).reshape(bsz, n_v, h2, w2)
    lfx_p = torch.full((bsz, n_v), math.log(0.8), device=device)
    lfy_p = torch.full((bsz, n_v), math.log(0.8), device=device)
    cx_p = torch.full((bsz, n_v), 0.5, device=device)
    cy_p = torch.full((bsz, n_v), 0.5, device=device)

    # Signed-fx mirrored K: fx = -0.5 * W, cx = W - cx_orig
    K_pos = build_signed_intrinsics_matrix(
        torch.full((bsz, n_v), math.log(0.5), device=device),
        torch.full((bsz, n_v), math.log(0.5), device=device),
        torch.full((bsz, n_v), 0.45, device=device),
        torch.full((bsz, n_v), 0.52, device=device),
        width=float(w2),
        height=float(h2),
    )
    K_neg = K_pos.clone()
    K_neg[..., 0, 0] = -K_pos[..., 0, 0]
    K_neg[..., 0, 2] = float(w2) - K_pos[..., 0, 2]

    zK_pos, lfx1, lfy1, cx1, cy1, sx1, sy1, fr1, app1 = apply_single_focal_scaling(
        z0, lfx_p, lfy_p, cx_p, cy_p, K_supplied=K_pos, K_ref_hw=(h2, w2), depth_fov_norm=True
    )
    zK_neg, lfx2, lfy2, cx2, cy2, sx2, sy2, fr2, app2 = apply_single_focal_scaling(
        z0.flip(-1), lfx_p, lfy_p, cx_p, cy_p, K_supplied=K_neg, K_ref_hw=(h2, w2), depth_fov_norm=True
    )
    K_eff_pos = build_signed_intrinsics_matrix(lfx1, lfy1, cx1, cy1, float(w2), float(h2), sx1, sy1)
    K_eff_neg = build_signed_intrinsics_matrix(lfx2, lfy2, cx2, cy2, float(w2), float(h2), sx2, sy2)

    eye_r = torch.eye(3, device=device).view(1, 1, 3, 3).expand(bsz, n_v, 3, 3)
    zero_t = torch.zeros((bsz, n_v, 3), device=device)
    p_pos = unproject_depth(zK_pos, K_eff_pos, eye_r, zero_t)
    p_neg = unproject_depth(zK_neg, K_eff_neg, eye_r, zero_t).flip(-2)

    # Pixel center u = x + 0.5 -> mirrored pixel x' = W - 1 - x has u' = W - u => (u' - (W - cx))/(-fx) == (u - cx)/fx!
    max_unproj_err = float((p_pos - p_neg).abs().max().item())
    pos_depth_ok = bool((zK_neg > 0).all().item())

    # Check focal-equivariance slope of trained NativeMetricDepthHead across log(fx/W) in [-0.7, +0.2]
    torch.manual_seed(0)
    fake_patch = torch.randn((1, 4, h2 * w2, depth_head.cfg.d_in), device=device) * 0.5
    fake_zrel = torch.rand((1, 4, h2, w2), device=device) * 2.0 + 0.5
    fake_conf = torch.ones((1, 4, h2, w2), device=device)
    out_a, _ = depth_head(
        fake_patch, fake_zrel, fake_conf,
        torch.full((1, 4), math.log(0.50), device=device),
        torch.full((1, 4), math.log(0.50), device=device),
        (h2, w2),
    )
    out_b, _ = depth_head(
        fake_patch, fake_zrel, fake_conf,
        torch.full((1, 4), math.log(0.90), device=device),
        torch.full((1, 4), math.log(0.90), device=device),
        (h2, w2),
    )
    expected_delta = math.log(0.90 / 0.50)
    measured_delta = float((out_b.log_gamma_scene - out_a.log_gamma_scene).mean().item())
    equiv_slope = measured_delta / expected_delta

    return {
        "signed_fx_max_unproj_err": max_unproj_err,
        "signed_fx_depth_positive": pos_depth_ok,
        "focal_scaling_applied_once": bool(app1 and app2),
        "focal_equiv_measured_delta": round(measured_delta, 4),
        "focal_equiv_expected_delta": round(expected_delta, 4),
        "focal_equiv_slope_50_to_90": round(equiv_slope, 4),
        "passed": bool(pos_depth_ok and max_unproj_err < 1e-4),
    }


@torch.no_grad()
def profile_latency_and_vram(
    trunk: ArmCPretrainedTrunk,
    depth_head: NativeMetricDepthHead,
    pose_head: NativePoseScaleGravityHead,
    device: torch.device,
    view_counts: Sequence[int] = (1, 2, 4, 8, 16),
    grid_size: int = 20,
    warmup: int = 2,
    iters: int = 8,
) -> Dict[str, Any]:
    """Profile batch-1 latency & peak VRAM for N in {1, 2, 4, 8, 16} with da3_metric_exported=False."""
    assert trunk.da3_metric is None, "da3_metric MUST NOT be present during latency profiling!"
    trunk.eval()
    depth_head.eval()
    pose_head.eval()

    img_hw = (grid_size * 14, grid_size * 14)
    out: Dict[str, Any] = {"da3_metric_exported": False, "grid_hw": [grid_size, grid_size], "by_n_views": {}}

    for n_v in view_counts:
        x = torch.randn((1, int(n_v), 3, img_hw[0], img_hw[1]), device=device, dtype=torch.float32)
        if device.type == "cuda":
            torch.cuda.empty_cache()
            torch.cuda.reset_peak_memory_stats(device)

        for _ in range(warmup):
            tout = trunk(x)
            _ = pose_head(tout, depth_head, K_supplied=None)
        if device.type == "cuda":
            torch.cuda.synchronize(device)
            torch.cuda.reset_peak_memory_stats(device)

        times_ms: List[float] = []
        for _ in range(iters):
            if device.type == "cuda":
                torch.cuda.synchronize(device)
            t0 = time.perf_counter()
            tout = trunk(x)
            _ = pose_head(tout, depth_head, K_supplied=None)
            if device.type == "cuda":
                torch.cuda.synchronize(device)
            times_ms.append((time.perf_counter() - t0) * 1000.0)

        arr = np.asarray(times_ms, dtype=np.float64)
        peak_gib = (
            float(torch.cuda.max_memory_allocated(device)) / (1024.0 ** 3)
            if device.type == "cuda"
            else 0.0
        )
        out["by_n_views"][str(n_v)] = {
            "p50_ms": round(float(np.percentile(arr, 50)), 2),
            "p95_ms": round(float(np.percentile(arr, 95)), 2),
            "mean_ms": round(float(np.mean(arr)), 2),
            "peak_vram_gib": round(peak_gib, 3),
        }

    # Also profile N=8 single-pass timestamp-causal and N=1 streaming KV step (cache=7->8)
    x8 = torch.randn((1, 8, 3, img_hw[0], img_hw[1]), device=device, dtype=torch.float32)
    ts8 = torch.arange(8, dtype=torch.float32, device=device).unsqueeze(0)
    for _ in range(warmup):
        t_c = trunk(x8, streaming_causal=True, attention_mode="timestamp_causal", timestamps=ts8)
        _ = pose_head(t_c, depth_head, K_supplied=None, streaming_causal=True)
    c_times: List[float] = []
    for _ in range(iters):
        if device.type == "cuda":
            torch.cuda.synchronize(device)
        t0 = time.perf_counter()
        t_c = trunk(x8, streaming_causal=True, attention_mode="timestamp_causal", timestamps=ts8)
        _ = pose_head(t_c, depth_head, K_supplied=None, streaming_causal=True)
        if device.type == "cuda":
            torch.cuda.synchronize(device)
        c_times.append((time.perf_counter() - t0) * 1000.0)
    c_arr = np.asarray(c_times, dtype=np.float64)
    out["causal_8v_single_pass"] = {
        "p50_ms": round(float(np.percentile(c_arr, 50)), 2),
        "p95_ms": round(float(np.percentile(c_arr, 95)), 2),
        "mean_ms": round(float(np.mean(c_arr)), 2),
    }

    # Prefill 7 views into bounded FIFO KV cache (max_views=8), then time N=1 step (cache=7->8)
    x7 = torch.randn((1, 7, 3, img_hw[0], img_hw[1]), device=device, dtype=torch.float32)
    x1 = torch.randn((1, 1, 3, img_hw[0], img_hw[1]), device=device, dtype=torch.float32)
    ts7 = torch.arange(7, dtype=torch.float32, device=device).unsqueeze(0)
    ts1 = torch.tensor([[7.0]], dtype=torch.float32, device=device)
    base_cache = ArmCKVCache.empty(max_views=8, episode_id="lat_prof")
    t_pre = trunk(x7, streaming_causal=True, attention_mode="timestamp_causal", timestamps=ts7, kv_cache=base_cache)
    warm_cache = t_pre.next_kv_cache
    for _ in range(warmup):
        t_kv = trunk(x1, streaming_causal=True, attention_mode="timestamp_causal", timestamps=ts1, kv_cache=warm_cache, frame_ids=[7])
        _ = pose_head(t_kv, depth_head, K_supplied=None, streaming_causal=True)
    kv_times: List[float] = []
    for _ in range(iters):
        if device.type == "cuda":
            torch.cuda.synchronize(device)
        t0 = time.perf_counter()
        t_kv = trunk(x1, streaming_causal=True, attention_mode="timestamp_causal", timestamps=ts1, kv_cache=warm_cache, frame_ids=[7])
        _ = pose_head(t_kv, depth_head, K_supplied=None, streaming_causal=True)
        if device.type == "cuda":
            torch.cuda.synchronize(device)
        kv_times.append((time.perf_counter() - t0) * 1000.0)
    kv_arr = np.asarray(kv_times, dtype=np.float64)
    out["kv_cached_n1_cache7to8"] = {
        "p50_ms": round(float(np.percentile(kv_arr, 50)), 2),
        "p95_ms": round(float(np.percentile(kv_arr, 95)), 2),
        "mean_ms": round(float(np.mean(kv_arr)), 2),
    }
    return out


def _stack_trunk_outputs(touts: Sequence[ArmCTrunkOutput]) -> ArmCTrunkOutput:
    """Concatenate per-step streaming ArmCTrunkOutputs along view dim=1 without recomputing trunk."""
    return ArmCTrunkOutput(
        patch_tokens=torch.cat([t.patch_tokens for t in touts], dim=1),
        cam_tokens=torch.cat([t.cam_tokens for t in touts], dim=1),
        r_base=torch.cat([t.r_base for t in touts], dim=1),
        t_base=torch.cat([t.t_base for t in touts], dim=1),
        log_fx_w_base=torch.cat([t.log_fx_w_base for t in touts], dim=1),
        log_fy_h_base=torch.cat([t.log_fy_h_base for t in touts], dim=1),
        cx_norm_base=torch.cat([t.cx_norm_base for t in touts], dim=1),
        cy_norm_base=torch.cat([t.cy_norm_base for t in touts], dim=1),
        z_rel=torch.cat([t.z_rel for t in touts], dim=1),
        z_rel_conf=torch.cat([t.z_rel_conf for t in touts], dim=1),
        ixts_raw=torch.cat([t.ixts_raw for t in touts], dim=1),
        grid_hw=touts[0].grid_hw,
        da3_metric_depth=None,
        da3_metric_scale=None,
        rel_depth_full=(
            torch.cat([t.rel_depth_full for t in touts], dim=1)
            if touts[0].rel_depth_full is not None
            else None
        ),
        rel_conf_full=(
            torch.cat([t.rel_conf_full for t in touts], dim=1)
            if touts[0].rel_conf_full is not None
            else None
        ),
        next_kv_cache=touts[-1].next_kv_cache,
    )


def _depth_hi_metrics(d_pred: torch.Tensor, d_gt: torch.Tensor, valid: torch.Tensor) -> Dict[str, float]:
    """Compute exact metric & scale-invariant depth metrics on 280x280 high-res raster."""
    dp_c = d_pred.detach().float().cpu()
    dg_c = d_gt.detach().float().cpu()
    v_c = valid.detach().bool().cpu()
    m = v_c & (dg_c > 0.05) & (dg_c < 25.0) & torch.isfinite(dg_c) & torch.isfinite(dp_c) & (dp_c > 1e-4)
    if not m.any():
        return {
            "zhi_absrel": float("nan"),
            "zhi_si_absrel": float("nan"),
            "zhi_si_rmse": float("nan"),
            "zhi_delta1": float("nan"),
            "zhi_scale_ratio": float("nan"),
        }
    p = dp_c[m].clamp_min(1e-4)
    g = dg_c[m].clamp_min(1e-4)
    r = p / g
    s_med = float(torch.median(g / p).item())
    log_diff = torch.log(p) - torch.log(g)
    return {
        "zhi_absrel": float(((p - g).abs() / g).mean().item()),
        "zhi_si_absrel": float(((p * s_med - g).abs() / g).mean().item()),
        "zhi_si_rmse": float(torch.sqrt(torch.mean((log_diff - log_diff.mean()) ** 2)).item()),
        "zhi_delta1": float((torch.maximum(r, 1.0 / r.clamp_min(1e-6)) < 1.25).float().mean().item()),
        "zhi_scale_ratio": float(torch.median(r).item()),
    }


@torch.no_grad()
def evaluate_k1_v5_causal_kv_and_zhi(
    trunk: ArmCPretrainedTrunk,
    depth_head: NativeMetricDepthHead,
    pose_head: NativePoseScaleGravityHead,
    val_ds: LocalK1CaptureDataset,
    device: torch.device,
    grid_size: int = 20,
    max_clips: Optional[int] = None,
) -> Dict[str, Any]:
    """Full untouched K1-heldout (n=53) v5 suite: 16v bidir, 8v bidir, 8v causal, 8v KV-cached, z_final & z_hi."""
    trunk.eval()
    depth_head.eval()
    pose_head.eval()
    out_h, out_w = grid_size * 14, grid_size * 14
    sel8 = [0, 2, 4, 6, 8, 10, 12, 14]
    ts8 = torch.arange(8, dtype=torch.float32, device=device).unsqueeze(0)

    buckets: Dict[str, List[Dict[str, Any]]] = {
        "16v_bidir_raw": [],
        "16v_bidir_fovfix": [],
        "8v_bidir_raw": [],
        "8v_bidir_fovfix": [],
        "8v_causal_raw": [],
        "8v_causal_fovfix": [],
        "8v_kv_raw": [],
        "8v_kv_fovfix": [],
    }
    by_ds_16b: Dict[str, List[Dict[str, Any]]] = {}
    by_ds_8c: Dict[str, List[Dict[str, Any]]] = {}
    kv_diffs_r: List[float] = []
    kv_diffs_z: List[float] = []
    kv_diffs_zhi: List[float] = []

    n_eval = len(val_ds) if max_clips is None else min(len(val_ds), max_clips)
    for idx in range(n_eval):
        sample = val_ds[idx]
        rec = val_ds.records[idx]
        batch = collate_k1_batch([sample])

        # Load exact native source depth for 280x280 z_hi ground truth (nearest resize, matching LocalK1CaptureDataset sel16)
        with np.load(rec.gt_path, allow_pickle=False) as z:
            d_all = z["depth"].astype(np.float32)
            v_all = z["valid"].astype(bool)
        sel16 = np.linspace(0, len(v_all) - 1, 16).round().astype(np.int64)
        d_sel = torch.from_numpy(d_all[sel16])  # [16, H_src, W_src]
        d_hi_16 = F.interpolate(d_sel.unsqueeze(1), size=(out_h, out_w), mode="nearest").squeeze(1)
        vm16_cpu = batch["view_mask"][0].bool()
        d_hi_val_16 = torch.isfinite(d_hi_16) & (d_hi_16 > 0.05) & (d_hi_16 < 25.0) & vm16_cpu[:, None, None]

        rgb16 = batch["rgb_da3"].to(device)
        vm16 = batch["view_mask"].to(device)
        K16 = batch["K_fine"].to(device)
        ds_name = str(batch["dataset"][0])

        def _score_one(geo, sl, d_hi_gt, d_hi_v):
            m = compute_clip_geometry_metrics(
                rot_pred=geo.pose_out.rot_canon[0],
                trans_pred=geo.pose_out.trans_canon[0],
                depth_pred=geo.z_final[0],
                gravity_pred=geo.pose_out.gravity[0],
                log_fx_w_pred=geo.pose_out.log_fx_w[0],
                rot_gt=batch["rot_gt"][0, sl],
                trans_gt=batch["trans_gt"][0, sl],
                depth_gt=batch["depth_gt"][0, sl],
                depth_valid=batch["depth_valid"][0, sl],
                gravity_gt=batch["gravity_gt"][0, sl],
                log_fx_w_gt=batch["log_fx_w_gt"][0, sl],
                view_mask=batch["view_mask"][0, sl],
            )
            # Also add z_final SI-RMSE
            dv_s = batch["depth_valid"][0, sl].bool() & (batch["depth_gt"][0, sl] > 1e-4) & batch["view_mask"][0, sl].bool()[:, None, None]
            if dv_s.any():
                dp_v = geo.z_final[0].detach().float().cpu()[dv_s].clamp_min(1e-4)
                dg_v = batch["depth_gt"][0, sl].float()[dv_s].clamp_min(1e-4)
                ld = torch.log(dp_v) - torch.log(dg_v)
                m["si_rmse"] = float(torch.sqrt(torch.mean((ld - ld.mean()) ** 2)).item())
            else:
                m["si_rmse"] = float("nan")
            if geo.z_hi is not None:
                m.update(_depth_hi_metrics(geo.z_hi[0], d_hi_gt, d_hi_v))
            m["capture_id"] = str(batch["capture_id"][0])
            m["dataset"] = ds_name
            return m

        # 1. 16v bidir
        sl16 = list(range(16))
        t16 = trunk(rgb16, streaming_causal=False, attention_mode="bidirectional", view_mask=vm16)
        g16_r = pose_head(t16, depth_head, K_supplied=None, view_mask=vm16, streaming_causal=False)
        g16_f = pose_head(t16, depth_head, K_supplied=K16, K_ref_hw=(grid_size, grid_size), view_mask=vm16, streaming_causal=False)
        m16_r = _score_one(g16_r, sl16, d_hi_16, d_hi_val_16)
        buckets["16v_bidir_raw"].append(m16_r)
        buckets["16v_bidir_fovfix"].append(_score_one(g16_f, sl16, d_hi_16, d_hi_val_16))
        by_ds_16b.setdefault(ds_name, []).append(m16_r)

        # 2. 8v bidir
        rgb8 = rgb16[:, sel8]
        vm8 = vm16[:, sel8]
        K8 = K16[:, sel8]
        d_hi_8 = d_hi_16[sel8]
        d_hi_val_8 = d_hi_val_16[sel8]
        t8b = trunk(rgb8, streaming_causal=False, attention_mode="bidirectional", view_mask=vm8)
        g8b_r = pose_head(t8b, depth_head, K_supplied=None, view_mask=vm8, streaming_causal=False)
        g8b_f = pose_head(t8b, depth_head, K_supplied=K8, K_ref_hw=(grid_size, grid_size), view_mask=vm8, streaming_causal=False)
        buckets["8v_bidir_raw"].append(_score_one(g8b_r, sel8, d_hi_8, d_hi_val_8))
        buckets["8v_bidir_fovfix"].append(_score_one(g8b_f, sel8, d_hi_8, d_hi_val_8))

        # 3. 8v single-pass timestamp-causal
        t8c = trunk(rgb8, streaming_causal=True, attention_mode="timestamp_causal", timestamps=ts8, view_mask=vm8)
        g8c_r = pose_head(t8c, depth_head, K_supplied=None, view_mask=vm8, streaming_causal=True)
        g8c_f = pose_head(t8c, depth_head, K_supplied=K8, K_ref_hw=(grid_size, grid_size), view_mask=vm8, streaming_causal=True)
        m8c_r = _score_one(g8c_r, sel8, d_hi_8, d_hi_val_8)
        buckets["8v_causal_raw"].append(m8c_r)
        buckets["8v_causal_fovfix"].append(_score_one(g8c_f, sel8, d_hi_8, d_hi_val_8))
        by_ds_8c.setdefault(ds_name, []).append(m8c_r)

        # 4. 8v streaming KV-cached (8 incremental N=1 steps -> stacked causal head)
        cache = ArmCKVCache.empty(max_views=8, episode_id=f"k1_{idx}")
        t_steps: List[ArmCTrunkOutput] = []
        for t_i in range(8):
            tt = trunk(
                rgb8[:, t_i : t_i + 1],
                streaming_causal=True,
                attention_mode="timestamp_causal",
                timestamps=ts8[:, t_i : t_i + 1],
                view_mask=vm8[:, t_i : t_i + 1],
                kv_cache=cache,
                frame_ids=[t_i],
            )
            cache = tt.next_kv_cache
            t_steps.append(tt)
        t8_kv = _stack_trunk_outputs(t_steps)
        g8kv_r = pose_head(t8_kv, depth_head, K_supplied=None, view_mask=vm8, streaming_causal=True)
        g8kv_f = pose_head(t8_kv, depth_head, K_supplied=K8, K_ref_hw=(grid_size, grid_size), view_mask=vm8, streaming_causal=True)
        buckets["8v_kv_raw"].append(_score_one(g8kv_r, sel8, d_hi_8, d_hi_val_8))
        buckets["8v_kv_fovfix"].append(_score_one(g8kv_f, sel8, d_hi_8, d_hi_val_8))

        kv_diffs_r.append(float((t8_kv.r_base - t8c.r_base).abs().max().item()))
        kv_diffs_z.append(float((g8kv_r.z_final - g8c_r.z_final).abs().max().item()))
        if g8kv_r.z_hi is not None and g8c_r.z_hi is not None:
            kv_diffs_zhi.append(float((g8kv_r.z_hi - g8c_r.z_hi).abs().max().item()))

    agg = {k: aggregate_k1_strict(v, fail_on_nan=(max_clips is None)) for k, v in buckets.items()}
    b8 = agg["8v_bidir_raw"]
    c8 = agg["8v_causal_raw"]
    kv8 = agg["8v_kv_raw"]
    kv_gates = {
        "delta_d1_8v_causal_minus_bidir_pp": round((c8["delta1"] - b8["delta1"]) * 100.0, 3),
        "delta_d1_8v_kv_minus_bidir_pp": round((kv8["delta1"] - b8["delta1"]) * 100.0, 3),
        "delta_zhi_d1_8v_causal_minus_bidir_pp": round((c8["zhi_delta1"] - b8["zhi_delta1"]) * 100.0, 3),
        "delta_zhi_d1_8v_kv_minus_bidir_pp": round((kv8["zhi_delta1"] - b8["zhi_delta1"]) * 100.0, 3),
        "delta_rot_8v_causal_minus_bidir_deg": round(c8["rot_med_deg"] - b8["rot_med_deg"], 3),
        "delta_rot_8v_kv_minus_bidir_deg": round(kv8["rot_med_deg"] - b8["rot_med_deg"], 3),
        "kv_parity_max_r_base_diff": float(np.max(kv_diffs_r)),
        "kv_parity_max_z_final_diff": float(np.max(kv_diffs_z)),
        "kv_parity_max_z_hi_diff": float(np.max(kv_diffs_zhi)) if kv_diffs_zhi else float("nan"),
        "pass_depth_le_1pp_causal": bool((c8["delta1"] - b8["delta1"]) * 100.0 >= -1.0),
        "pass_depth_le_1pp_kv": bool((kv8["delta1"] - b8["delta1"]) * 100.0 >= -1.0),
        "pass_rot_le_0p5deg_causal": bool((c8["rot_med_deg"] - b8["rot_med_deg"]) <= 0.5),
        "pass_rot_le_0p5deg_kv": bool((kv8["rot_med_deg"] - b8["rot_med_deg"]) <= 0.5),
    }
    return {
        "num_clips": n_eval,
        "modes": agg,
        "by_dataset_16v_bidir_raw": {ds: aggregate_k1_strict(rs, fail_on_nan=(max_clips is None)) for ds, rs in sorted(by_ds_16b.items())},
        "by_dataset_8v_causal_raw": {ds: aggregate_k1_strict(rs, fail_on_nan=(max_clips is None)) for ds, rs in sorted(by_ds_8c.items())},
        "codex_kv_admission_gates": kv_gates,
    }


@torch.no_grad()
def evaluate_habitat_e0_v5_zhi_and_kv(
    trunk: ArmCPretrainedTrunk,
    depth_head: NativeMetricDepthHead,
    pose_head: NativePoseScaleGravityHead,
    device: torch.device,
    npz_path: str | Path = DEFAULT_HABITAT_E0_NPZ,
    meta_path: str | Path = DEFAULT_HABITAT_E0_META,
    grid_size: int = 20,
    hfov_deg: float = 90.0,
) -> Dict[str, Any]:
    """Full Habitat 90 deg E0 v5 suite: N=5 bidir & causal_prefix (z_final & z_hi) + N=1 cold vs warm-KV (cache=7->8)."""
    trunk.eval()
    depth_head.eval()
    pose_head.eval()

    npz = np.load(str(npz_path), allow_pickle=True)
    rgbs = npz["rgb"]
    gt_depths = npz["depth"] if "depth" in npz.files else npz["gt_depth"]
    meta_records = json.loads(Path(meta_path).read_text())["records"]

    img_hw = (grid_size * 14, grid_size * 14)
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

    by_ep: Dict[int, List[int]] = {}
    for i, rec in enumerate(meta_records):
        by_ep.setdefault(int(rec["ep_idx"]), []).append(i)
    episodes = sorted(by_ep.items())

    def _eval_tensor_frames(z_t: torch.Tensor, ep_idx: int, idxs: Sequence[int]) -> List[Tuple[int, Dict[str, float]]]:
        d512 = F.interpolate(z_t.unsqueeze(1), size=(512, 512), mode="bilinear", align_corners=False).squeeze(1).cpu().numpy()
        rows: List[Tuple[int, Dict[str, float]]] = []
        for k, gi in enumerate(idxs):
            m_rec = meta_records[gi]
            r = _eval_habitat_frame_512(
                d512[k], gt_depths[gi], float(m_rec["u_click"]), float(m_rec["v_click"]),
                float(m_rec["d_gt_click_m"]), float(m_rec["leg_gt_click_m"]), hfov_deg=hfov_deg,
            )
            if r:
                rows.append((ep_idx, r))
        return rows

    # 1. N=5 bidir vs N=5 causal_prefix (both z_final 20x20 AND z_hi 280x280, both raw & fovfix!)
    b5_raw_zf, b5_fix_zf, b5_raw_zh, b5_fix_zh = [], [], [], []
    c5_raw_zf, c5_fix_zf, c5_raw_zh, c5_fix_zh = [], [], [], []
    hfov_b5, hfov_c5 = [], []

    for ep_idx, idxs in episodes:
        rgb_t = _norm_rgb_batch(rgbs[idxs], img_hw, device)
        n_v = rgb_t.shape[1]
        K_sup = K_unit.view(1, 1, 3, 3).expand(1, n_v, 3, 3)
        ts = torch.arange(n_v, dtype=torch.float32, device=device).unsqueeze(0)

        # N=5 bidir
        tb = trunk(rgb_t, streaming_causal=False, attention_mode="bidirectional")
        gb_r = pose_head(tb, depth_head, K_supplied=None, streaming_causal=False)
        gb_f = pose_head(tb, depth_head, K_supplied=K_sup, K_ref_hw=(grid_size, grid_size), streaming_causal=False)
        hfov_b5.extend(np.degrees(2.0 * np.arctan(0.5 / np.clip(torch.exp(gb_r.pose_out.log_fx_w[0]).cpu().numpy(), 1e-3, 10.0))).tolist())
        b5_raw_zf.extend(_eval_tensor_frames(gb_r.z_final[0], ep_idx, idxs))
        b5_fix_zf.extend(_eval_tensor_frames(gb_f.z_final[0], ep_idx, idxs))
        if gb_r.z_hi is not None:
            b5_raw_zh.extend(_eval_tensor_frames(gb_r.z_hi[0], ep_idx, idxs))
            b5_fix_zh.extend(_eval_tensor_frames(gb_f.z_hi[0], ep_idx, idxs))

        # N=5 timestamp-causal (identical to KV-cached online causal_prefix t=1..5!)
        tc = trunk(rgb_t, streaming_causal=True, attention_mode="timestamp_causal", timestamps=ts)
        gc_r = pose_head(tc, depth_head, K_supplied=None, streaming_causal=True)
        gc_f = pose_head(tc, depth_head, K_supplied=K_sup, K_ref_hw=(grid_size, grid_size), streaming_causal=True)
        hfov_c5.extend(np.degrees(2.0 * np.arctan(0.5 / np.clip(torch.exp(gc_r.pose_out.log_fx_w[0]).cpu().numpy(), 1e-3, 10.0))).tolist())
        c5_raw_zf.extend(_eval_tensor_frames(gc_r.z_final[0], ep_idx, idxs))
        c5_fix_zf.extend(_eval_tensor_frames(gc_f.z_final[0], ep_idx, idxs))
        if gc_r.z_hi is not None:
            c5_raw_zh.extend(_eval_tensor_frames(gc_r.z_hi[0], ep_idx, idxs))
            c5_fix_zh.extend(_eval_tensor_frames(gc_f.z_hi[0], ep_idx, idxs))

    # 2. N=1 cold-start (cache=0->1) vs N=1 warm-KV (cache=7->8) on matched same-scene frames (3 scenes x 18 = 54 frames)
    by_scene: Dict[str, List[int]] = {}
    for i, rec in enumerate(meta_records):
        by_scene.setdefault(str(rec.get("scene", "unknown")), []).append(i)
    scenes_ge8 = {s: idxs for s, idxs in sorted(by_scene.items()) if len(idxs) >= 8}

    cold_raw_zf, cold_fix_zf, cold_raw_zh, cold_fix_zh = [], [], [], []
    warm_full_raw_zf, warm_full_fix_zf, warm_full_raw_zh, warm_full_fix_zh = [], [], [], []
    warm_1v_raw_zf, warm_1v_fix_zf, warm_1v_raw_zh, warm_1v_fix_zh = [], [], [], []
    hfov_cold, hfov_warm = [], []

    for sc_name, sc_idxs in sorted(scenes_ge8.items()):
        # Stream all frames of this scene incrementally through bounded ArmCKVCache(max_views=8)
        cache = ArmCKVCache.empty(max_views=8, episode_id=f"hab_{sc_name}")
        window_touts: List[ArmCTrunkOutput] = []
        for pos_i, gi in enumerate(sc_idxs):
            rgb1 = _norm_rgb_batch(rgbs[[gi]], img_hw, device)
            ts1 = torch.tensor([[float(pos_i)]], dtype=torch.float32, device=device)
            K1 = K_unit.view(1, 1, 3, 3)
            ep_idx = int(meta_records[gi]["ep_idx"])

            t_step = trunk(
                rgb1,
                streaming_causal=True,
                attention_mode="timestamp_causal",
                timestamps=ts1,
                kv_cache=cache,
                frame_ids=[pos_i],
            )
            cache = t_step.next_kv_cache
            window_touts.append(t_step)
            if len(window_touts) > 8:
                window_touts = window_touts[-8:]

            # Evaluate once KV cache is warm (cache=7->8, i.e., pos_i >= 7) vs cold-start N=1 on exact same frame!
            if pos_i >= 7:
                # Cold-start N=1 (cache=0->1)
                t_cold = trunk(rgb1, streaming_causal=True, attention_mode="timestamp_causal", timestamps=torch.zeros((1, 1), device=device))
                gc1_r = pose_head(t_cold, depth_head, K_supplied=None, streaming_causal=True)
                gc1_f = pose_head(t_cold, depth_head, K_supplied=K1, K_ref_hw=(grid_size, grid_size), streaming_causal=True)
                hfov_cold.append(float(np.degrees(2.0 * np.arctan(0.5 / max(float(torch.exp(gc1_r.pose_out.log_fx_w[0, 0]).item()), 1e-3)))))
                cold_raw_zf.extend(_eval_tensor_frames(gc1_r.z_final[0], ep_idx, [gi]))
                cold_fix_zf.extend(_eval_tensor_frames(gc1_f.z_final[0], ep_idx, [gi]))
                if gc1_r.z_hi is not None:
                    cold_raw_zh.extend(_eval_tensor_frames(gc1_r.z_hi[0], ep_idx, [gi]))
                    cold_fix_zh.extend(_eval_tensor_frames(gc1_f.z_hi[0], ep_idx, [gi]))

                # Warm-KV N=1 single-frame head (trunk has 7 cached views, head sees current frame only)
                gw1_r = pose_head(t_step, depth_head, K_supplied=None, streaming_causal=True)
                gw1_f = pose_head(t_step, depth_head, K_supplied=K1, K_ref_hw=(grid_size, grid_size), streaming_causal=True)
                hfov_warm.append(float(np.degrees(2.0 * np.arctan(0.5 / max(float(torch.exp(gw1_r.pose_out.log_fx_w[0, 0]).item()), 1e-3)))))
                warm_1v_raw_zf.extend(_eval_tensor_frames(gw1_r.z_final[0], ep_idx, [gi]))
                warm_1v_fix_zf.extend(_eval_tensor_frames(gw1_f.z_final[0], ep_idx, [gi]))
                if gw1_r.z_hi is not None:
                    warm_1v_raw_zh.extend(_eval_tensor_frames(gw1_r.z_hi[0], ep_idx, [gi]))
                    warm_1v_fix_zh.extend(_eval_tensor_frames(gw1_f.z_hi[0], ep_idx, [gi]))

                # Warm-KV full causal streaming head (trunk has 7 cached views + causal running head over 8-frame window)
                t_win = _stack_trunk_outputs(window_touts)
                K8 = K_unit.view(1, 1, 3, 3).expand(1, len(window_touts), 3, 3)
                gwf_r = pose_head(t_win, depth_head, K_supplied=None, streaming_causal=True)
                gwf_f = pose_head(t_win, depth_head, K_supplied=K8, K_ref_hw=(grid_size, grid_size), streaming_causal=True)
                warm_full_raw_zf.extend(_eval_tensor_frames(gwf_r.z_final[0, -1:], ep_idx, [gi]))
                warm_full_fix_zf.extend(_eval_tensor_frames(gwf_f.z_final[0, -1:], ep_idx, [gi]))
                if gwf_r.z_hi is not None:
                    warm_full_raw_zh.extend(_eval_tensor_frames(gwf_r.z_hi[0, -1:], ep_idx, [gi]))
                    warm_full_fix_zh.extend(_eval_tensor_frames(gwf_f.z_hi[0, -1:], ep_idx, [gi]))

    return {
        "n5_bidir": {
            "pred_hfov_deg_median": round(float(np.median(hfov_b5)), 2),
            "z_final_raw": _summarize_habitat_arm(b5_raw_zf),
            "z_final_fovfix": _summarize_habitat_arm(b5_fix_zf),
            "z_hi_raw": _summarize_habitat_arm(b5_raw_zh),
            "z_hi_fovfix": _summarize_habitat_arm(b5_fix_zh),
        },
        "n5_causal_prefix": {
            "pred_hfov_deg_median": round(float(np.median(hfov_c5)), 2),
            "z_final_raw": _summarize_habitat_arm(c5_raw_zf),
            "z_final_fovfix": _summarize_habitat_arm(c5_fix_zf),
            "z_hi_raw": _summarize_habitat_arm(c5_raw_zh),
            "z_hi_fovfix": _summarize_habitat_arm(c5_fix_zh),
        },
        "n1_cold_vs_warm_kv_cache7to8": {
            "num_matched_frames": len(cold_raw_zf),
            "scenes": {s: len(v) - 7 for s, v in sorted(scenes_ge8.items())},
            "pred_hfov_cold_median": round(float(np.median(hfov_cold)), 2) if hfov_cold else float("nan"),
            "pred_hfov_warm_kv_median": round(float(np.median(hfov_warm)), 2) if hfov_warm else float("nan"),
            "cold_n1_z_final_raw": _summarize_habitat_arm(cold_raw_zf),
            "cold_n1_z_final_fovfix": _summarize_habitat_arm(cold_fix_zf),
            "cold_n1_z_hi_raw": _summarize_habitat_arm(cold_raw_zh),
            "cold_n1_z_hi_fovfix": _summarize_habitat_arm(cold_fix_zh),
            "warm_kv_1vhead_z_final_raw": _summarize_habitat_arm(warm_1v_raw_zf),
            "warm_kv_1vhead_z_final_fovfix": _summarize_habitat_arm(warm_1v_fix_zf),
            "warm_kv_1vhead_z_hi_raw": _summarize_habitat_arm(warm_1v_raw_zh),
            "warm_kv_1vhead_z_hi_fovfix": _summarize_habitat_arm(warm_1v_fix_zh),
            "warm_kv_causalhead_z_final_raw": _summarize_habitat_arm(warm_full_raw_zf),
            "warm_kv_causalhead_z_final_fovfix": _summarize_habitat_arm(warm_full_fix_zf),
            "warm_kv_causalhead_z_hi_raw": _summarize_habitat_arm(warm_full_raw_zh),
            "warm_kv_causalhead_z_hi_fovfix": _summarize_habitat_arm(warm_full_fix_zh),
        },
    }


def compute_g1_verdict(k1_res: Dict[str, Any], hab_res: Dict[str, Any]) -> Dict[str, Any]:
    """Evaluate exact Astra 6.2 G1 PASS/FAIL gates (zero da3_metric exported)."""
    ov = k1_res["overall"]
    hab_fix = hab_res["fovfix"]
    hab_raw = hab_res["raw"]

    k1_gates = {
        "finite_53_of_53": k1_res["num_clips"] == 53
        and all(
            ov["metric_denominators"][k]["num_failed"] == 0 for k in PRIMARY_K1_KEYS
        ),
        "rot_med_le_11deg": float(ov["rot_med_deg"]) <= 11.0,
        "rot_acc_15deg_ge_82pct": float(ov["rot_acc_15deg"]) >= 0.82,
        "trans_dir_le_14deg": float(ov["trans_dir_med_deg"]) <= 14.0,
        "delta1_ge_90pct": float(ov["delta1"]) >= 0.90,
        "absrel_le_012": float(ov["absrel"]) <= 0.12,
        "gravity_le_6deg": float(ov["gravity_err_deg"]) <= 6.0,
        "fov_err_le_8pct": float(ov["fov_rel_err_pct"]) <= 8.0,
    }
    k1_stretch = {
        "rot_med_le_8deg": float(ov["rot_med_deg"]) <= 8.0,
        "rot_acc_15deg_ge_90pct": float(ov["rot_acc_15deg"]) >= 0.90,
        "delta1_ge_93pct": float(ov["delta1"]) >= 0.93,
        "gravity_le_4p8deg": float(ov["gravity_err_deg"]) <= 4.8,
    }
    hab_fovfix_gates = {
        "med_ratio_in_095_105": 0.95 <= float(hab_fix["med_ratio_median"]) <= 1.05,
        "absrel_le_013": float(hab_fix["abs_rel"]) <= 0.13,
        "delta1_ge_85pct": float(hab_fix["delta1"]) >= 0.85,
        "si_absrel_le_009": float(hab_fix["si_abs_rel"]) <= 0.09,
        "leg_err_le_010m": float(hab_fix["leg_err_m"]) <= 0.10,
    }
    hab_raw_gates = {
        "med_ratio_in_095_105": 0.95 <= float(hab_raw["med_ratio_median"]) <= 1.05,
        "absrel_le_013": float(hab_raw["abs_rel"]) <= 0.13,
        "delta1_ge_85pct": float(hab_raw["delta1"]) >= 0.85,
        "si_absrel_le_009": float(hab_raw["si_abs_rel"]) <= 0.09,
        "leg_err_le_010m": float(hab_raw["leg_err_m"]) <= 0.10,
    }

    k1_pass = all(k1_gates.values())
    hab_fovfix_pass = all(hab_fovfix_gates.values())
    hab_raw_pass = all(hab_raw_gates.values())
    overall_g1_pass = bool(k1_pass and hab_fovfix_pass)

    return {
        "overall_g1_pass": overall_g1_pass,
        "k1_heldout_pass": k1_pass,
        "habitat_e0_fovfix_pass": hab_fovfix_pass,
        "habitat_e0_raw_pass": hab_raw_pass,
        "k1_gates": k1_gates,
        "k1_stretch": k1_stretch,
        "habitat_e0_fovfix_gates": hab_fovfix_gates,
        "habitat_e0_raw_gates": hab_raw_gates,
    }


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Stage-1B Native Geometry G1 Evaluator (da3_metric_exported=False)")
    ap.add_argument("--ckpt", type=str, default=None, help="Stage-1B checkpoint (.pt); omit for Step-0 baseline")
    ap.add_argument("--da3-dir", type=str, default=DEFAULT_DA3_DIR)
    ap.add_argument("--arm-c-delta", type=str, default=DEFAULT_ARM_C_DELTA)
    ap.add_argument("--manifest", type=str, default=DEFAULT_MANIFEST_PATH)
    ap.add_argument("--frames-root", type=str, default=DEFAULT_FRAMES_ROOT)
    ap.add_argument("--excl-dir", type=str, default=DEFAULT_EXCL_DIR)
    ap.add_argument("--habitat-npz", type=str, default=DEFAULT_HABITAT_E0_NPZ)
    ap.add_argument("--habitat-meta", type=str, default=DEFAULT_HABITAT_E0_META)
    ap.add_argument("--num-views", type=int, default=16)
    ap.add_argument("--grid-size", type=int, default=20)
    ap.add_argument("--rope-max-coord", type=int, default=27)
    ap.add_argument("--num-workers", type=int, default=2)
    ap.add_argument("--max-clips", type=int, default=None)
    ap.add_argument("--skip-latency", action="store_true")
    ap.add_argument("--skip-causal-prefix", action="store_true")
    ap.add_argument("--skip-view-ablation", action="store_true")
    ap.add_argument("--also-eval-grid28", action="store_true", help="Also run Habitat E0 at 28x28 (392x392)")
    ap.add_argument(
        "--eval-v5-suite",
        action="store_true",
        help="Run full v5 causal/KV admission & 280x280 z_hi suite on K1-heldout + Habitat 90 deg E0",
    )
    ap.add_argument("--out-json", type=str, required=True)
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    trunk, depth_head, pose_head, load_info = load_stage1b_deployable_model(
        device=device,
        ckpt_path=args.ckpt,
        da3_dir=args.da3_dir,
        arm_c_delta=args.arm_c_delta,
        rope_max_coord=args.rope_max_coord,
        compute_hashes=True,
    )

    val_ds = LocalK1CaptureDataset(
        split="val",
        num_views=args.num_views,
        grid_h=args.grid_size,
        grid_w=args.grid_size,
        manifest_path=args.manifest,
        frames_root=args.frames_root,
        excl_dir=args.excl_dir,
        random_subsample=False,
        load_qwen_rgb=False,
        load_da3_rgb=True,
    )
    val_loader = DataLoader(
        val_ds,
        batch_size=1,
        shuffle=False,
        num_workers=args.num_workers,
        collate_fn=collate_k1_batch,
        pin_memory=(device.type == "cuda"),
    )

    k1_res = evaluate_k1_heldout(
        trunk=trunk,
        depth_head=depth_head,
        pose_head=pose_head,
        val_loader=val_loader,
        device=device,
        fail_on_nan=(args.max_clips is None),
        max_clips=args.max_clips,
    )
    k1_res["split_sha256"] = str(val_ds.split_summary["split_sha256"])

    hab_res = evaluate_habitat_e0(
        trunk=trunk,
        depth_head=depth_head,
        pose_head=pose_head,
        device=device,
        npz_path=args.habitat_npz,
        meta_path=args.habitat_meta,
        grid_size=args.grid_size,
        eval_causal_prefix=not args.skip_causal_prefix,
    )

    hab_res_28 = None
    if args.also_eval_grid28:
        hab_res_28 = evaluate_habitat_e0(
            trunk=trunk,
            depth_head=depth_head,
            pose_head=pose_head,
            device=device,
            npz_path=args.habitat_npz,
            meta_path=args.habitat_meta,
            grid_size=28,
            eval_causal_prefix=False,
        )

    hab_view_ablation = None
    k1_view_diagnostic = None
    if not args.skip_view_ablation:
        hab_view_ablation = evaluate_habitat_e0_view_ablation(
            trunk=trunk,
            depth_head=depth_head,
            pose_head=pose_head,
            device=device,
            npz_path=args.habitat_npz,
            meta_path=args.habitat_meta,
            grid_size=args.grid_size,
        )
        if args.max_clips is None:
            k1_view_diagnostic = evaluate_k1_view_scale_diagnostic(
                trunk=trunk,
                depth_head=depth_head,
                pose_head=pose_head,
                val_loader=val_loader,
                device=device,
                view_counts=(1, 5, 16),
            )

    v5_k1_suite = None
    v5_hab_suite = None
    if args.eval_v5_suite:
        v5_k1_suite = evaluate_k1_v5_causal_kv_and_zhi(
            trunk=trunk,
            depth_head=depth_head,
            pose_head=pose_head,
            val_ds=val_ds,
            device=device,
            grid_size=args.grid_size,
            max_clips=args.max_clips,
        )
        v5_hab_suite = evaluate_habitat_e0_v5_zhi_and_kv(
            trunk=trunk,
            depth_head=depth_head,
            pose_head=pose_head,
            device=device,
            npz_path=args.habitat_npz,
            meta_path=args.habitat_meta,
            grid_size=args.grid_size,
        )

    parity = verify_signed_fx_and_focal_parity(depth_head, device)
    latency = None
    if not args.skip_latency:
        latency = profile_latency_and_vram(
            trunk, depth_head, pose_head, device, view_counts=(1, 2, 4, 8, 16), grid_size=args.grid_size
        )

    verdict = compute_g1_verdict(k1_res, hab_res)

    receipt: Dict[str, Any] = {
        "device": str(device),
        "gpu_name": torch.cuda.get_device_name(device) if device.type == "cuda" else "cpu",
        "da3_metric_exported": False,
        "load_info": load_info,
        "g1_verdict": verdict,
        "k1_heldout": k1_res,
        "k1_view_scale_diagnostic": k1_view_diagnostic,
        "habitat_e0": hab_res,
        "habitat_e0_view_ablation": hab_view_ablation,
        "habitat_e0_grid28": hab_res_28,
        "v5_k1_causal_kv_zhi": v5_k1_suite,
        "v5_habitat_zhi_kv": v5_hab_suite,
        "signed_fx_and_focal_parity": parity,
        "latency_profile": latency,
    }

    out_p = Path(args.out_json)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(receipt, indent=2) + "\n")

    ov = k1_res["overall"]
    hf = hab_res["fovfix"]
    hr = hab_res["raw"]
    print(
        f"[Stage1B-Eval step={load_info.get('step')}] "
        f"K1(n={k1_res['num_clips']}): rot={ov['rot_med_deg']:.2f}deg (<15={ov['rot_acc_15deg']*100:.1f}%) "
        f"trans={ov['trans_dir_med_deg']:.2f}deg AbsRel={ov['absrel']:.4f} SI={ov['si_absrel']:.4f} "
        f"d1={ov['delta1']*100:.2f}% grav={ov['gravity_err_deg']:.2f}deg FoV={ov['fov_rel_err_pct']:.2f}% | "
        f"Hab90 raw: ratio={hr['med_ratio_median']:.3f} AbsRel={hr['abs_rel']:.4f} d1={hr['delta1']*100:.1f}% "
        f"SI={hr['si_abs_rel']:.4f} leg={hr['leg_err_m']:.3f}m | "
        f"Hab90 fovfix: ratio={hf['med_ratio_median']:.3f} AbsRel={hf['abs_rel']:.4f} d1={hf['delta1']*100:.1f}% "
        f"SI={hf['si_abs_rel']:.4f} leg={hf['leg_err_m']:.3f}m | "
        f"G1_PASS={verdict['overall_g1_pass']}",
        flush=True,
    )


if __name__ == "__main__":
    main()
