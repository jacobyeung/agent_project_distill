#!/usr/bin/env python3
"""Orchard 1x H100 Point4D + MapAnything + Gravity 4D Teacher Extractor for Spatial-V2 Clean Train Shards.

Produces exact `spatial_v2/dynamic_4d_schema.py::load_point4d_store_to_sample`-compatible stores:
  - point4d_32/<clip_id>.npz          (depth_z, intrinsics, camera_poses, conf, mask, pts3d_world, timestamps_s, ...)
  - point4d_32/tracks/<clip_id>.npz   (tracks_world, track_confidence, query_source_slots, query_uv)
  - gravity/stores/<clip_id>.npz      (common_to_world, up_vector_common, up_vector_world, up_available)
  - receipts/<clip_id>.json           (per-clip geometry, dynamic-flow, and validation metrics)
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import signal
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, Tuple

import numpy as np

FRAME_COUNT = 32
MAP_REVISION = "a1d87e9086706fb9974f3be5a3e3a0ca5401c5aa"
POINT4D_SHA = "dacdabdd8678da9f247f6ac51aefcd1771a94af4b677166a5683b6971a4950cb"
MAP_SHA = "981f060c64664dff3272b5f5a823d350abe71a2f144444db4cfc325f3ed5a3a0"
FLOW_HORIZONS: Tuple[int, ...] = (-1, 1, 4, 16)

STOP_REQUESTED = False


def _handle_signal(signum: int, _frame: Any) -> None:
    global STOP_REQUESTED
    STOP_REQUESTED = True
    print(json.dumps({"event": "signal_received", "signum": signum}), flush=True)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_mod(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def save_npz_atomic(path: Path, arrays: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.npz")
    with tmp.open("wb") as f:
        np.savez_compressed(f, **arrays)
    tmp.replace(path)


def write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")
    tmp.replace(path)


def validate_saved_store(p3d_path: Path, tracks_path: Path, grav_path: Path) -> Dict[str, Any]:
    """Validate saved `.npz` files directly against Spatial-V2 `dynamic_4d_schema.py` invariants."""
    with np.load(p3d_path, allow_pickle=False) as d3:
        depth = d3["depth_z"].astype(np.float32)
        intr = d3["intrinsics"].astype(np.float32)
        c2w = d3["camera_poses"].astype(np.float64)
        conf = d3["conf"].astype(np.float32)
        mask = d3["mask"].astype(bool)
        pts3d = d3["pts3d_world"].astype(np.float32)
        ts = d3["timestamps_s"].astype(np.float32)

    N, H, W = depth.shape
    assert N == FRAME_COUNT, f"Expected {FRAME_COUNT} frames, got {N}"
    assert c2w.shape == (N, 4, 4) and intr.shape == (N, 3, 3)

    # SO(3) check
    R = c2w[:, :3, :3]
    eye = np.eye(3, dtype=np.float64)[None]
    ortho_err = float(np.abs(np.matmul(np.transpose(R, (0, 2, 1)), R) - eye).max())
    det_err = float(np.abs(np.linalg.det(R) - 1.0).max())
    if ortho_err > 1e-3 or det_err > 1e-3:
        raise ValueError(f"SO(3) failure: ortho={ortho_err}, det={det_err}")

    valid = mask & np.isfinite(depth) & (depth > 1e-3) & (conf >= 0.25)
    valid_frac = float(valid.mean())
    if valid_frac < 0.05:
        raise ValueError(f"Too few valid depth pixels: {valid_frac:.4f}")
    if not np.isfinite(depth[valid]).all() or float(depth[valid].min()) <= 0.0:
        raise ValueError("Invalid depth inside valid mask")

    cloud = pts3d[valid]
    extent = max(float(np.linalg.norm(np.quantile(cloud, 0.95, axis=0) - np.quantile(cloud, 0.05, axis=0))), 0.5)
    tau_stat = 0.01 * extent
    tau_temp = max(0.0025 * extent, 1e-4)

    # Ego camera path length
    cam_centers = c2w[:, :3, 3]
    ego_path_m = float(np.linalg.norm(cam_centers[1:] - cam_centers[:-1], axis=-1).sum())
    ego_net_m = float(np.linalg.norm(cam_centers[-1] - cam_centers[0]))

    with np.load(tracks_path, allow_pickle=False) as dt:
        tr = dt["tracks_world"].astype(np.float32)
        tc = dt["track_confidence"].astype(np.float32)
        qs = dt["query_source_slots"].astype(np.int64)
        quv = dt["query_uv"].astype(np.float32)

    assert tr.shape[0] == N and tc.shape == tr.shape[:2] and qs.shape[0] == tr.shape[1] and quv.shape == (tr.shape[1], 2)

    # Compute p_dyn and horizon flow validity identically to dynamic_4d_schema.py
    p_dyn_vals = []
    flow_ok_total = 0
    flow_slots_total = 0
    for t in range(N):
        q_idx = np.where(qs == t)[0]
        if len(q_idx) == 0:
            continue
        xyz_src = tr[t, q_idx]
        conf_src = tc[t, q_idx]
        all_xyz = tr[:, q_idx, :]
        all_conf = tc[:, q_idx]
        vt = np.isfinite(all_xyz).all(axis=-1) & (all_conf >= 0.20)
        disp = np.where(vt, np.linalg.norm(all_xyz - xyz_src[None], axis=-1), 0.0)
        max_disp = disp.max(axis=0)
        has_v = vt.sum(axis=0) >= 2
        z = np.clip((max_disp - tau_stat) / tau_temp, -20.0, 20.0)
        p_dyn = np.where(has_v, 1.0 / (1.0 + np.exp(-z)), 0.0)
        p_dyn_vals.append(float(p_dyn.mean()))
        src_ok = np.isfinite(xyz_src).all(axis=-1) & (conf_src >= 0.20)
        for dh in FLOW_HORIZONS:
            flow_slots_total += len(q_idx)
            t_tgt = t + dh
            if 0 <= t_tgt < N:
                pair_ok = src_ok & np.isfinite(all_xyz[t_tgt]).all(axis=-1) & (all_conf[t_tgt] >= 0.20)
                flow_ok_total += int(pair_ok.sum())

    with np.load(grav_path, allow_pickle=False) as dg:
        up_avail = bool(dg["up_available"].item())
        R_g = dg["common_to_world"][:3, :3].astype(np.float64)
        g_ortho = float(np.abs(R_g.T @ R_g - np.eye(3)).max())
        if g_ortho > 1e-4:
            raise ValueError(f"Gravity rotation non-orthogonal: {g_ortho}")

    return {
        "raster_hw": [H, W],
        "so3_ortho_max_err": ortho_err,
        "so3_det_max_err": det_err,
        "valid_depth_fraction": round(valid_frac, 4),
        "depth_med_m": round(float(np.median(depth[valid])), 4),
        "scene_extent_m": round(extent, 4),
        "ego_path_length_m": round(ego_path_m, 4),
        "ego_net_disp_m": round(ego_net_m, 4),
        "mean_p_dyn": round(float(np.mean(p_dyn_vals)) if p_dyn_vals else 0.0, 4),
        "flow_valid_fraction": round(flow_ok_total / max(flow_slots_total, 1), 4),
        "gravity_up_available": up_avail,
        "timestamps_span_s": round(float(ts[-1] - ts[0]), 4),
        "schema_valid": True,
    }


def extract_one_clip(
    point_model: Any,
    metric_model: Any,
    clip_id: str,
    record: Dict[str, Any],
    frames_dir: Path,
    out_dir: Path,
    extractor: Any,
    scaling: Any,
    gravity: Any,
    probe: Any,
    storage: Any,
    pixel_geom: Any,
    load_receipts: list,
) -> Dict[str, Any]:
    import cv2
    import torch
    from point4d.inference.geometry import unproject_depth_map, unproject_uv, w2c_matrix
    from point4d.inference.longtrack import LongTrackConfig, _decode, _encode_chunk

    started = time.monotonic()
    frame_names = record["frame_names"]
    paths = [frames_dir / f"{fn}.png" for fn in frame_names]
    if len(paths) != FRAME_COUNT:
        raise ValueError(f"{clip_id}: expected {FRAME_COUNT} frames, got {len(paths)}")
    for p, expected_sha in zip(paths, record["png_sha256"]):
        if not p.is_file():
            raise FileNotFoundError(f"Missing frame {p}")
        if sha256_file(p) != expected_sha:
            raise ValueError(f"Frame SHA mismatch: {p}")

    # 1. MapAnything metric scale anchor
    anchor = extractor.process_scene(metric_model, str(frames_dir), clip_id, list(range(FRAME_COUNT)), frame_names)

    # 2. Point4D 32f dense geometry + 4,608 Lagrangian 3D tracks
    images = np.stack([cv2.cvtColor(cv2.imread(str(p)), cv2.COLOR_BGR2RGB) for p in paths])
    images, mapping = pixel_geom.letterbox(images)
    config = dict(probe.CONFIG)
    cfg = LongTrackConfig(
        image_hw=tuple(config["image_hw"]),
        geometry_stride=config["geometry_stride"],
        query_chunk_size=config["query_chunk_size"],
    )
    device = torch.device("cuda")
    torch.cuda.reset_peak_memory_stats()
    torch.cuda.synchronize()
    t_p4d = time.monotonic()
    with torch.inference_mode():
        cache = _encode_chunk(point_model, images, list(range(FRAME_COUNT)), cfg, device)
        pred = cache["predictions"]
        for key in ("depth", "depth_conf", "extrinsics", "intrinsics"):
            pred[key] = pred[key].float()
        points = np.stack([unproject_depth_map(cache, i) for i in range(FRAME_COUNT)])
        poses = np.stack([
            w2c_matrix(cache, 0) @ np.linalg.inv(w2c_matrix(cache, i))
            for i in range(FRAME_COUNT)
        ])
        depth = pred["depth"][0].cpu().numpy().copy()
        raw_conf = pred["depth_conf"][0].cpu().numpy()
        conf = np.zeros_like(raw_conf)
        good = np.isfinite(raw_conf) & (raw_conf > 0)
        conf[good] = raw_conf[good] / (raw_conf[good] + 0.5)
        valid = np.isfinite(points).all(-1) & np.isfinite(depth) & (depth > 0)
        store = dict(
            pts3d_world=points,
            depth_z=depth,
            conf=conf,
            mask=valid,
            camera_poses=poses,
            intrinsics=pred["intrinsics"][0].cpu().numpy().copy(),
            indices=np.arange(FRAME_COUNT, dtype=np.int64),
        )
        store = pixel_geom.crop_dense(store, mapping)
        scalar = scaling.scene_scale(store, anchor, min_frames=1)
        if scalar is None or not np.isfinite(scalar) or scalar <= 0:
            raise ValueError(f"{clip_id}: invalid MapAnything metric anchor scalar={scalar}")
        for key in ("pts3d_world", "depth_z"):
            store[key] *= np.float32(scalar)
        store["camera_poses"][:, :3, 3] *= np.float32(scalar)
        uv, padded_uv, yy, xx = pixel_geom.image_query_grid(mapping, config["grid_hw"])
        count = len(uv)
        trajectories, confidences = [], []
        for source in range(FRAME_COUNT):
            xyz = unproject_uv(cache, padded_uv[:, 0], padded_uv[:, 1], source, device) / cache["scale"]
            query = np.zeros((FRAME_COUNT, count, 7), dtype=np.float32)
            query[..., :3] = xyz
            query[..., 3] = source
            query[..., 4] = source
            query[..., 5] = np.arange(FRAME_COUNT)[:, None]
            track, confidence = _decode(
                point_model, cache, query.reshape(-1, 7), np.tile(padded_uv, (FRAME_COUNT, 1)), device, cfg
            )
            trajectories.append(track.reshape(FRAME_COUNT, count, 3) * np.float32(cache["scale"] * scalar))
            confidences.append(confidence.reshape(FRAME_COUNT, count))
        trajectories = np.stack(trajectories)
        confidences = np.stack(confidences)
        torch.cuda.synchronize()
        p4d_s = time.monotonic() - t_p4d
        peak_gb = torch.cuda.max_memory_allocated() / 1e9
        del pred, cache

    # 3. Static mask + floor gravity alignment
    points, valid = store["pts3d_world"], store["mask"]
    cloud = points[valid]
    extent = float(np.linalg.norm(np.quantile(cloud, 0.95, axis=0) - np.quantile(cloud, 0.05, axis=0)))
    if not np.isfinite(extent) or extent <= 0:
        raise ValueError(f"{clip_id}: degenerate scene extent {extent}")
    source_values = trajectories[np.arange(FRAME_COUNT), np.arange(FRAME_COUNT)]
    displacement = np.linalg.norm(trajectories - source_values[:, None], axis=-1).max(axis=1)
    static = np.isfinite(trajectories).all(axis=(1, 3)) & (displacement < config["static_fraction"] * extent)
    static_mask = np.zeros_like(valid)
    static_mask[:, yy.ravel(), xx.ravel()] = static
    static_mask &= valid
    unaligned, _, fit = gravity.make_variants(store, static_mask)
    check = probe.geometry_checks(unaligned)
    if check["depth_relative_max"] >= 1e-3 or check["reprojection_pixel_max"] >= 0.1:
        raise ValueError(f"{clip_id}: geometry check failed: {check}")
    if check["rotation_orthogonality_max"] >= 1e-4:
        raise ValueError(f"{clip_id}: rotation non-orthogonal: {check}")

    # 4. Save Spatial-V2 schema stores (`point4d_32`, `point4d_32/tracks`, `gravity/stores`)
    poses_u = unaligned["camera_poses"].astype(np.float64)
    transform = np.linalg.inv(poses_u[0])
    pts_common = unaligned["pts3d_world"].astype(np.float32)
    pts_common = np.einsum("ij,thwj->thwi", transform[:3, :3], pts_common, optimize=True) + transform[:3, 3]
    common = dict(
        depth_z=unaligned["depth_z"].astype(np.float16),
        intrinsics=unaligned["intrinsics"].astype(np.float32),
        camera_poses=(transform @ poses_u).astype(np.float32),
        conf=unaligned["conf"].astype(np.float16),
        mask=unaligned["mask"].astype(bool),
        pts3d_world=pts_common.astype(np.float16),
        indices=np.arange(FRAME_COUNT, dtype=np.int64),
        source_indices=np.asarray(record["indices"], dtype=np.int64),
        baseline_slots=np.arange(FRAME_COUNT, dtype=np.int64),
        native_to_world=transform.astype(np.float32),
        timestamps_s=np.asarray(record["timestamps_s"], dtype=np.float64),
    )
    meta = dict(
        schema="spatial_v2.dyn4d_teacher.v1",
        backbone="point4d_32",
        source_dataset=record["source_dataset"],
        video_id=record["video_id"],
        scene_id=record["scene_id"],
        units="estimated_metres",
        world="first_camera",
        axes="OpenCV: x right, y down, z forward",
        scale_source="MapAnything median-depth ratio",
        metric_scale_estimated=True,
        fps=record["fps"],
    )
    common["metadata_json"] = np.asarray(json.dumps(meta, sort_keys=True))

    xyz = trajectories.astype(np.float32)
    sc, tc_n, gc, _ = xyz.shape
    xyz = xyz.transpose(1, 0, 2, 3).reshape(tc_n, sc * gc, 3)
    xyz = np.einsum("ij,tqj->tqi", transform[:3, :3], xyz, optimize=True) + transform[:3, 3]
    tracks_arr = dict(
        tracks_world=xyz.astype(np.float32),
        track_confidence=confidences.transpose(1, 0, 2).reshape(tc_n, -1).astype(np.float16),
        query_source_slots=np.repeat(np.arange(sc), gc),
        query_uv=np.tile(uv, (sc, 1)).astype(np.float32),
        metadata_json=np.asarray(json.dumps({"world": "first_camera", "units": "estimated_metres"}, sort_keys=True)),
    )

    p3d_path = out_dir / "point4d_32" / f"{clip_id}.npz"
    tracks_path = out_dir / "point4d_32" / "tracks" / f"{clip_id}.npz"
    grav_path = out_dir / "gravity" / "stores" / f"{clip_id}.npz"

    common_stats = storage.save_store(p3d_path, common, meta)
    save_npz_atomic(tracks_path, tracks_arr)

    g_tf = np.eye(4, dtype=np.float64)
    up_common, up_world = np.zeros(3, dtype=np.float64), np.zeros(3, dtype=np.float64)
    if fit["converged"]:
        up_common = transform[:3, :3] @ np.asarray(fit["up_vector"], dtype=np.float64)
        up_common /= np.linalg.norm(up_common)
        g_tf[:3, :3] = gravity.rotation_to_z(up_common)
        up_world = g_tf[:3, :3] @ up_common
    save_npz_atomic(
        grav_path,
        dict(
            common_to_world=g_tf,
            up_vector_common=up_common,
            up_vector_world=up_world,
            up_available=np.asarray(bool(fit["converged"]), dtype=bool),
            source_indices=common["source_indices"],
            baseline_slots=common["baseline_slots"],
            fit_receipt_json=np.asarray(json.dumps(fit, sort_keys=True)),
        ),
    )

    # 5. Immediate post-save validation (exact Spatial-V2 schema invariants)
    val_metrics = validate_saved_store(p3d_path, tracks_path, grav_path)
    wall_s = time.monotonic() - started
    receipt = {
        "clip_id": clip_id,
        "source_dataset": record["source_dataset"],
        "video_id": record["video_id"],
        "scene_id": record["scene_id"],
        "status": "COMPLETE",
        "mapanything_scalar": float(scalar),
        "gravity_converged": bool(fit["converged"]),
        "gravity_reason": fit.get("reason", ""),
        "point4d_gpu_s": round(p4d_s, 3),
        "wall_s": round(wall_s, 3),
        "peak_allocated_gb": round(peak_gb, 3),
        "valid_fraction": common_stats["valid_fraction"],
        "validation": val_metrics,
        "p3d_bytes": p3d_path.stat().st_size,
        "tracks_bytes": tracks_path.stat().st_size,
        "grav_bytes": grav_path.stat().st_size,
        "host": os.uname().nodename,
        "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    write_json_atomic(out_dir / "receipts" / f"{clip_id}.json", receipt)
    return receipt


def main() -> None:
    signal.signal(signal.SIGUSR1, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    parser = argparse.ArgumentParser()
    parser.add_argument("--dyn4d-root", type=Path, required=True)
    parser.add_argument("--weights-dir", type=Path, required=True)
    parser.add_argument("--inputs-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--progress-log", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    dyn4d_root = args.dyn4d_root.resolve()
    weights_dir = args.weights_dir.resolve()
    inputs_dir = args.inputs_dir.resolve()
    out_dir = args.output_dir.resolve()

    for sub in ("point4d_32/tracks", "gravity/stores", "receipts", "failures"):
        (out_dir / sub).mkdir(parents=True, exist_ok=True)

    # Verify weight SHA256s in /tmp
    p4d_ckpt = weights_dir / "point4d_final.pt"
    map_dir = weights_dir / "mapanything"
    assert sha256_file(p4d_ckpt) == POINT4D_SHA, f"Point4D SHA mismatch on {p4d_ckpt}"
    assert sha256_file(map_dir / "model.safetensors") == MAP_SHA, f"MapAnything SHA mismatch on {map_dir}"

    source = dyn4d_root / "upstream"
    for d in (dyn4d_root / "pydeps", dyn4d_root / "code_v2", source / "Point4D", dyn4d_root / "sources/map-anything", source / "producer"):
        if str(d) not in sys.path:
            sys.path.insert(0, str(d))

    pixel_geom = load_mod("pixel_geometry", dyn4d_root / "code_v2/pixel_geometry.py")
    probe = load_mod("dsi_probe", source / "producer/point4d_probe.py")
    scaling = load_mod("dsi_scaling", source / "producer/mmsi_scale_r970.py")
    gravity = load_mod("dsi_gravity", source / "producer/gravity_alignment.py")
    storage = load_mod("dsi_common_store", source / "dsi/common_store.py")
    extractor = load_mod("dsi_mapanything", source / "producer/extract_mapanything_dense.py")

    import torch
    from point4d.loader import load_model

    assert torch.cuda.is_available(), "CUDA GPU required!"
    torch.manual_seed(0)
    np.random.seed(0)

    # Pin local DINOv2 torch.hub source (fully offline on compute node)
    native_hub_load = torch.hub.load

    def pinned_hub_load(repo, model_name, *pos, **kw):
        if repo not in ("facebookresearch/dinov2", "facebookresearch/dinov2:main"):
            raise RuntimeError(f"Unregistered torch.hub repo: {repo}")
        kw["source"] = "local"
        return native_hub_load(str(dyn4d_root / "sources/dinov2"), model_name, *pos, **kw)

    torch.hub.load = pinned_hub_load
    load_receipts = []
    try:
        metric_model = extractor.MapAnything.from_pretrained(str(map_dir)).to("cuda").eval()
        point_model = load_model(checkpoint_path=str(p4d_ckpt), device="cuda")
        load_receipts.append({"mapanything": "ok", "point4d": "ok", "gpu": torch.cuda.get_device_name(0)})
    finally:
        torch.hub.load = native_hub_load

    print(json.dumps({"event": "models_loaded", "receipts": load_receipts, "torch": torch.__version__}), flush=True)

    scene_inputs = json.loads((inputs_dir / "SCENE_INPUTS.json").read_text())
    order = [line.strip() for line in (inputs_dir / "SHARD00_ORDER.txt").read_text().splitlines() if line.strip()]
    if args.limit > 0:
        order = order[: args.limit]

    # Copy audit receipts into output dir
    for fn in ("MANIFEST.jsonl", "ZERO_LEAK_RECEIPT.json", "SCENE_INPUTS.json", "SHARD00_ORDER.txt"):
        src = inputs_dir / fn
        if src.is_file():
            (out_dir / fn).write_text(src.read_text())

    done_receipts = []
    failed_clips = []
    t_all = time.monotonic()

    for idx, clip_id in enumerate(order, start=1):
        if STOP_REQUESTED:
            print(json.dumps({"event": "stopping_gracefully", "completed": len(done_receipts), "total": len(order)}), flush=True)
            break
        rec = scene_inputs["scenes"][clip_id]
        frames_dir = inputs_dir / "frames32" / clip_id
        try:
            r = extract_one_clip(
                point_model=point_model,
                metric_model=metric_model,
                clip_id=clip_id,
                record=rec,
                frames_dir=frames_dir,
                out_dir=out_dir,
                extractor=extractor,
                scaling=scaling,
                gravity=gravity,
                probe=probe,
                storage=storage,
                pixel_geom=pixel_geom,
                load_receipts=load_receipts,
            )
            done_receipts.append(r)
            line = {
                "event": "clip_complete",
                "idx": idx,
                "total": len(order),
                "clip_id": clip_id,
                "dataset": rec["source_dataset"],
                "wall_s": r["wall_s"],
                "peak_gb": r["peak_allocated_gb"],
                "valid_depth_frac": r["validation"]["valid_depth_fraction"],
                "flow_valid_frac": r["validation"]["flow_valid_fraction"],
                "mean_p_dyn": r["validation"]["mean_p_dyn"],
                "ego_path_m": r["validation"]["ego_path_length_m"],
                "gravity_up": r["validation"]["gravity_up_available"],
            }
            print(json.dumps(line, sort_keys=True), flush=True)
            with args.progress_log.open("a") as pf:
                pf.write(json.dumps(line, sort_keys=True) + "\n")
        except Exception as e:
            err = traceback.format_exc()
            failed_clips.append({"clip_id": clip_id, "error": str(e)})
            write_json_atomic(out_dir / "failures" / f"{clip_id}.json", {"clip_id": clip_id, "error": err})
            print(json.dumps({"event": "clip_failed", "idx": idx, "clip_id": clip_id, "error": str(e)}), flush=True)

    summary = {
        "schema": "spatial_v2.dyn4d_teacher_shard.v1",
        "shard": "shard00",
        "split_guard_sha256": scene_inputs.get("split_guard_sha256"),
        "requested_clips": len(order),
        "completed_clips": len(done_receipts),
        "failed_clips": len(failed_clips),
        "failures": failed_clips,
        "by_dataset": {
            ds: sum(1 for r in done_receipts if r["source_dataset"] == ds)
            for ds in sorted({r["source_dataset"] for r in done_receipts})
        },
        "mean_wall_s": round(float(np.mean([r["wall_s"] for r in done_receipts])), 3) if done_receipts else 0.0,
        "mean_valid_depth_frac": round(float(np.mean([r["validation"]["valid_depth_fraction"] for r in done_receipts])), 4) if done_receipts else 0.0,
        "mean_flow_valid_frac": round(float(np.mean([r["validation"]["flow_valid_fraction"] for r in done_receipts])), 4) if done_receipts else 0.0,
        "mean_p_dyn": round(float(np.mean([r["validation"]["mean_p_dyn"] for r in done_receipts])), 4) if done_receipts else 0.0,
        "gravity_converged_count": sum(1 for r in done_receipts if r["gravity_converged"]),
        "total_wall_s": round(time.monotonic() - t_all, 2),
        "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    write_json_atomic(out_dir / "SHARD_SUMMARY.json", summary)
    print(json.dumps({"event": "shard_done", **summary}, sort_keys=True), flush=True)
    if len(done_receipts) == 0 or len(failed_clips) > max(5, int(0.15 * len(order))):
        sys.exit(1)


if __name__ == "__main__":
    main()
