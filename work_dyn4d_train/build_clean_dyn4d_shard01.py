#!/usr/bin/env python3
"""Build audited, zero-leak train-only dynamic 4D shard01 (150 NEW EGO4D v1 train + 150 NEW Argoverse-2 Sensor train).

Strict guarantees:
  - Excludes ALL clips, video IDs, and parent videos/scenes already used in shard00.
  - Runs Dynamic4DExclusionGuard.verify_all_benchmarks_blocked() + custom positive/negative canaries.
  - Enforces parent-video-level disjointness on EGO4D v1 (excludes all val/test/vq splits + VQ3D UIDs).
  - Enforces log-level disjointness on Argoverse-2 Sensor (train/ only; excludes val/test).
  - Decodes 32 continuous frames (~8s @ ~4 Hz) per clip for dense 4D Point4D tracking.
  - Throttles actual /data3 read bandwidth (measured via /proc/self/io rchar + file bytes) to <= 6 MB/s.
  - Zero deletions, zero edits outside work_dyn4d_train/.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tarfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

import av
import numpy as np
from PIL import Image

REPO_ROOT = Path("/scratch/jjyeung/orch_home_distill")
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from spatial_v2.dynamic_4d_schema import Dynamic4DExclusionGuard

EGO4D_ROOT = Path("/data3/shared/datasets/EGO4D")
AV2_ROOT = Path("/data3/shared/datasets/ArgoVerse2/Sensor")
FRAME_COUNT = 32
MAX_DIM = 518  # Exact Point4D MODEL_HW long side (294x518)


def read_proc_rchar() -> int:
    """Return process read bytes from /proc/self/io (includes NFS reads)."""
    try:
        for line in Path("/proc/self/io").read_text().splitlines():
            if line.startswith("rchar:"):
                return int(line.split(":", 1)[1].strip())
    except Exception:
        pass
    return 0


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resize_preserve_aspect(img: Image.Image, max_dim: int = MAX_DIM) -> Image.Image:
    w, h = img.size
    if max(w, h) <= max_dim:
        return img
    scale = max_dim / float(max(w, h))
    nw = max(2, int(round(w * scale)))
    nh = max(2, int(round(h * scale)))
    return img.resize((nw, nh), Image.Resampling.BILINEAR)


def load_prior_exclusions(manifest_paths: List[Path]) -> Tuple[Set[str], Set[str], Set[str]]:
    ex_clips: Set[str] = set()
    ex_vids: Set[str] = set()
    ex_scenes: Set[str] = set()
    for mp in manifest_paths:
        if not mp.is_file():
            raise FileNotFoundError(f"Required prior manifest not found: {mp}")
        for line in mp.read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("clip_id"):
                ex_clips.add(str(r["clip_id"]))
            if r.get("video_id"):
                ex_vids.add(str(r["video_id"]))
            for k in ("scene_id", "subject_id"):
                if r.get(k):
                    ex_scenes.add(str(r[k]))
    return ex_clips, ex_vids, ex_scenes


def load_vq3d_uids(vq3d_path: Path) -> Set[str]:
    uids: Set[str] = set()
    if vq3d_path.is_file():
        for line in vq3d_path.read_text().splitlines():
            s = line.strip()
            if s.endswith(".json"):
                s = s[:-5]
            if "_m" in s:
                s = s.split("_m", 1)[0]
            if s:
                uids.add(s.lower())
    return uids


def load_ego4d_strict_train_pool(
    ex_clips: Set[str],
    ex_vids: Set[str],
    ex_scenes: Set[str],
    vq3d_uids: Set[str],
) -> Tuple[List[List[Dict[str, Any]]], Dict[str, Any]]:
    """Return list of parent-video candidate groups (each group has >=1 clips sorted by size),
    strictly excluding val/test/vq splits, VQ3D UIDs, and all prior shard00 clips/parents."""
    ann = EGO4D_ROOT / "v1" / "annotations"
    clips_dir = EGO4D_ROOT / "v1" / "clips"
    clips_on_disk = {p.stem: p.stat().st_size for p in clips_dir.iterdir() if p.suffix == ".mp4"}

    meta = json.loads((EGO4D_ROOT / "ego4d.json").read_text())
    vid_by_uid = {v["video_uid"]: v for v in meta.get("videos", [])}
    clip_to_vid: Dict[str, str] = {}
    for c in meta.get("clips", []):
        cu, vu = c.get("clip_uid"), c.get("video_uid")
        if cu and vu:
            clip_to_vid[str(cu)] = str(vu)

    def extract_uids(path: Path) -> Tuple[Set[str], Set[str]]:
        d = json.loads(path.read_text())
        cuids: Set[str] = set()
        vuids: Set[str] = set()
        if isinstance(d, dict):
            for c in d.get("clips", []):
                if isinstance(c, dict):
                    if c.get("clip_uid"):
                        cuids.add(str(c["clip_uid"]))
                    for k in ("video_uid", "parent_video_uid"):
                        if c.get(k):
                            vuids.add(str(c[k]))
            for v in d.get("videos", []):
                if isinstance(v, dict):
                    if v.get("video_uid"):
                        vuids.add(str(v["video_uid"]))
                    for c in v.get("clips", []):
                        if c.get("clip_uid"):
                            cuids.add(str(c["clip_uid"]))
        for cu in list(cuids):
            if cu in clip_to_vid:
                vuids.add(clip_to_vid[cu])
        return cuids, vuids

    train_files = [
        "fho_hands_train.json",
        "fho_lta_train.json",
        "fho_sta_train.json",
        "nlq_train.json",
        "moments_train.json",
    ]
    block_files = [
        "fho_hands_val.json",
        "fho_hands_test_unannotated.json",
        "fho_lta_val.json",
        "fho_lta_test_unannotated.json",
        "fho_sta_val.json",
        "fho_sta_test_unannotated.json",
        "fho_oscc-pnr_val.json",
        "fho_oscc-pnr_test_unannotated.json",
        "fho_scod_val.json",
        "nlq_val.json",
        "nlq_test_unannotated.json",
        "moments_val.json",
        "moments_test_unannotated.json",
        "av_val.json",
        "av_test_unannotated.json",
        "vq_train.json",
        "vq_val.json",
    ]

    train_c, train_v = set(), set()
    for fn in train_files:
        p = ann / fn
        if p.is_file():
            c, v = extract_uids(p)
            train_c |= c
            train_v |= v

    block_c, block_v = set(), set()
    sample_val_clip = None
    sample_vq_clip = None
    for fn in block_files:
        p = ann / fn
        if p.is_file():
            c, v = extract_uids(p)
            if fn == "fho_hands_val.json" and c:
                sample_val_clip = sorted(c & set(clips_on_disk))[0] if (c & set(clips_on_disk)) else sorted(c)[0]
            if fn == "vq_val.json" and c:
                sample_vq_clip = sorted(c & set(clips_on_disk))[0] if (c & set(clips_on_disk)) else sorted(c)[0]
            block_c |= c
            block_v |= v

    def is_ego_clip_allowed(cu: str) -> Tuple[bool, str]:
        if cu not in train_c:
            return False, "not_in_train_annotations"
        if cu in block_c:
            return False, "in_val_test_or_vq_clip_blocklist"
        vu = clip_to_vid.get(cu)
        if not vu:
            return False, "missing_parent_video_uid"
        if vu in block_v:
            return False, "parent_video_in_val_test_or_vq_blocklist"
        if cu.lower() in vq3d_uids or vu.lower() in vq3d_uids:
            return False, "vq3d_registered_uid"
        if f"ego4d_{cu}" in ex_clips or cu in ex_vids or vu in ex_scenes:
            return False, "already_used_in_prior_shard"
        return True, "ok"

    assert sample_val_clip is not None and not is_ego_clip_allowed(sample_val_clip)[0], "EGO4D val canary leaked!"
    assert sample_vq_clip is not None and not is_ego_clip_allowed(sample_vq_clip)[0], "EGO4D vq canary leaked!"

    by_parent: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for cu, sz in sorted(clips_on_disk.items(), key=lambda kv: (kv[1], kv[0])):
        if sz < 3_000_000:
            continue
        ok, _ = is_ego_clip_allowed(cu)
        if not ok:
            continue
        vu = clip_to_vid[cu]
        vinfo = vid_by_uid.get(vu, {})
        by_parent[vu].append(
            {
                "clip_uid": cu,
                "parent_video_uid": vu,
                "path": str(clips_dir / f"{cu}.mp4"),
                "file_bytes": int(sz),
                "scenarios": vinfo.get("scenarios", []),
                "university_uid": vinfo.get("university_uid", ""),
            }
        )

    # Sort parent groups by smallest available clip file size ascending (minimizes /data3 IO)
    groups = sorted(by_parent.values(), key=lambda grp: (grp[0]["file_bytes"], grp[0]["clip_uid"]))

    info = {
        "clips_on_disk": len(clips_on_disk),
        "remaining_unique_parent_pool": len(groups),
        "excluded_prior_scenes": len(ex_scenes),
        "positive_canaries_blocked": {
            "ego4d_fho_hands_val": sample_val_clip,
            "ego4d_vq_val": sample_vq_clip,
        },
    }
    return groups, info


def load_av2_strict_train_pool(
    ex_clips: Set[str],
    ex_vids: Set[str],
    ex_scenes: Set[str],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    train_logs = sorted(p.name for p in (AV2_ROOT / "train").iterdir() if p.is_dir())
    val_logs = {p.name for p in (AV2_ROOT / "val").iterdir() if p.is_dir()}
    test_logs = {p.name for p in (AV2_ROOT / "test").iterdir() if p.is_dir()}
    blocked = val_logs | test_logs
    overlap = set(train_logs) & blocked
    assert len(overlap) == 0, f"AV2 train/val/test overlap: {overlap}"

    sample_val = sorted(val_logs)[0]
    sample_test = sorted(test_logs)[0]
    assert sample_val not in set(train_logs) and sample_test not in set(train_logs)

    pool = [
        {
            "log_id": lid,
            "log_dir": str(AV2_ROOT / "train" / lid),
            "camera": "stereo_front_left",
        }
        for lid in train_logs
        if lid not in blocked
        and f"av2_{lid}" not in ex_clips
        and lid not in ex_vids
        and lid not in ex_scenes
    ]
    info = {
        "train_logs": len(train_logs),
        "remaining_train_logs": len(pool),
        "val_logs": len(val_logs),
        "test_logs": len(test_logs),
        "train_valtest_overlap": 0,
        "positive_canaries_blocked": {
            "av2_val": sample_val,
            "av2_test": sample_test,
        },
    }
    return pool, info


def decode_ego4d_32f(mp4_path: Path, out_dir: Path, target_span_s: float = 8.0) -> Tuple[Dict[str, Any], int]:
    """Seek to an active ~8s window in an EGO4D MP4 and decode 32 evenly spaced frames (~4 Hz).
    Returns (record, actual_rchar_bytes_read)."""
    r0 = read_proc_rchar()
    with av.open(str(mp4_path)) as container:
        stream = container.streams.video[0]
        fps = float(stream.average_rate) if stream.average_rate else 30.0
        dur = float(container.duration / av.time_base) if container.duration else 0.0
        if dur < 4.0:
            raise ValueError(f"Clip too short ({dur:.2f}s): {mp4_path.name}")
        span_s = min(target_span_s, max(3.5, dur - 1.0))
        start_s = min(max(1.0, dur * 0.20), max(0.0, dur - span_s - 0.5))
        end_s = start_s + span_s
        target_times = np.linspace(start_s, end_s, FRAME_COUNT, dtype=np.float64)

        seek_ts = int(max(0.0, start_s - 0.5) / float(stream.time_base))
        container.seek(seek_ts, stream=stream, backward=True, any_frame=False)

        picked: List[Tuple[float, int, Image.Image]] = []
        next_idx = 0
        frame_counter = 0
        orig_hw = None
        for frame in container.decode(stream):
            t_s = float(frame.pts * stream.time_base) if frame.pts is not None else (frame_counter / fps)
            frame_counter += 1
            if t_s + 1e-4 < target_times[next_idx]:
                continue
            img = frame.to_image().convert("RGB")
            if orig_hw is None:
                orig_hw = [img.height, img.width]
            while next_idx < FRAME_COUNT and t_s >= target_times[next_idx] - (0.5 / max(fps, 1.0)):
                picked.append((t_s, int(round(t_s * fps)), img))
                next_idx += 1
                if next_idx >= FRAME_COUNT:
                    break
            if next_idx >= FRAME_COUNT:
                break
    r1 = read_proc_rchar()
    bytes_read = max(0, r1 - r0)

    if len(picked) < FRAME_COUNT:
        raise ValueError(f"Decoded only {len(picked)}/{FRAME_COUNT} frames from {mp4_path.name}")

    arr0 = np.asarray(resize_preserve_aspect(picked[0][2]), dtype=np.float32)
    arr_mid = np.asarray(resize_preserve_aspect(picked[16][2]), dtype=np.float32)
    arr_end = np.asarray(resize_preserve_aspect(picked[-1][2]), dtype=np.float32)
    if float(arr0.std()) < 5.0 or float(np.abs(arr_end - arr0).mean()) < 1.5:
        raise ValueError(f"Degenerate/static frame content in {mp4_path.name}")

    out_dir.mkdir(parents=True, exist_ok=True)
    frame_names: List[str] = []
    png_shas: List[str] = []
    timestamps_s: List[float] = []
    source_indices: List[int] = []
    saved_hw = None
    t0 = picked[0][0]
    for i, (t_s, src_idx, img) in enumerate(picked[:FRAME_COUNT]):
        resized = resize_preserve_aspect(img, MAX_DIM)
        if saved_hw is None:
            saved_hw = [resized.height, resized.width]
        fn = f"frame_{i:04d}"
        out_p = out_dir / f"{fn}.png"
        resized.save(out_p, format="PNG", compress_level=4)
        frame_names.append(fn)
        png_shas.append(sha256_file(out_p))
        timestamps_s.append(round(float(t_s - t0), 6))
        source_indices.append(int(src_idx))

    eff_fps = round((FRAME_COUNT - 1) / max(timestamps_s[-1] - timestamps_s[0], 1e-3), 4)
    return (
        {
            "frame_names": frame_names,
            "png_sha256": png_shas,
            "timestamps_s": timestamps_s,
            "indices": source_indices,
            "fps": eff_fps,
            "native_fps": round(fps, 4),
            "window_start_s": round(start_s, 3),
            "window_end_s": round(end_s, 3),
            "orig_hw": orig_hw,
            "saved_hw": saved_hw,
            "mean_l1_motion": round(float(0.5 * (np.abs(arr_mid - arr0).mean() + np.abs(arr_end - arr_mid).mean())), 3),
        },
        bytes_read,
    )


def decode_av2_32f(log_dir: Path, cam: str, out_dir: Path, stride: int = 5) -> Tuple[Dict[str, Any], int]:
    """Read exactly 32 frames at stride=5 (~4 Hz, ~7.75 s) from an Argoverse-2 train camera directory."""
    cam_dir = log_dir / "sensors" / "cameras" / cam
    if not cam_dir.is_dir():
        raise FileNotFoundError(f"Missing camera {cam} in {log_dir.name}")
    jpgs = sorted(cam_dir.glob("*.jpg"))
    start = 40 if len(jpgs) >= 40 + (FRAME_COUNT - 1) * stride + 1 else 0
    if len(jpgs) < start + (FRAME_COUNT - 1) * stride + 1:
        if len(jpgs) < FRAME_COUNT:
            raise ValueError(f"Too few frames ({len(jpgs)}) in {log_dir.name}/{cam}")
        sel_idx = np.linspace(0, len(jpgs) - 1, FRAME_COUNT).round().astype(int).tolist()
    else:
        sel_idx = [start + i * stride for i in range(FRAME_COUNT)]

    out_dir.mkdir(parents=True, exist_ok=True)
    frame_names: List[str] = []
    png_shas: List[str] = []
    timestamps_s: List[float] = []
    source_indices: List[int] = []
    bytes_read = 0
    orig_hw = None
    saved_hw = None
    t0 = int(jpgs[sel_idx[0]].stem) * 1e-9
    sample_arrs = []
    for i, idx in enumerate(sel_idx):
        jp = jpgs[idx]
        bytes_read += jp.stat().st_size
        with Image.open(jp) as im:
            rgb = im.convert("RGB")
            if orig_hw is None:
                orig_hw = [rgb.height, rgb.width]
            resized = resize_preserve_aspect(rgb, MAX_DIM)
            if saved_hw is None:
                saved_hw = [resized.height, resized.width]
            if i in (0, 16, FRAME_COUNT - 1):
                sample_arrs.append(np.asarray(resized, dtype=np.float32))
            fn = f"frame_{i:04d}"
            out_p = out_dir / f"{fn}.png"
            resized.save(out_p, format="PNG", compress_level=4)
        frame_names.append(fn)
        png_shas.append(sha256_file(out_p))
        timestamps_s.append(round(float(int(jp.stem) * 1e-9 - t0), 6))
        source_indices.append(int(idx))

    eff_fps = round((FRAME_COUNT - 1) / max(timestamps_s[-1] - timestamps_s[0], 1e-3), 4)
    l1_mot = float(0.5 * (np.abs(sample_arrs[1] - sample_arrs[0]).mean() + np.abs(sample_arrs[2] - sample_arrs[1]).mean()))
    return (
        {
            "frame_names": frame_names,
            "png_sha256": png_shas,
            "timestamps_s": timestamps_s,
            "indices": source_indices,
            "fps": eff_fps,
            "native_fps": 20.0,
            "orig_hw": orig_hw,
            "saved_hw": saved_hw,
            "mean_l1_motion": round(l1_mot, 3),
        },
        bytes_read,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work-dir", type=Path, default=Path("/scratch/jjyeung/orch_home_distill/work_dyn4d_train"))
    parser.add_argument("--exclude-manifest", type=Path, action="append", default=None)
    parser.add_argument("--n-ego4d", type=int, default=150)
    parser.add_argument("--n-av2", type=int, default=150)
    parser.add_argument("--max-read-mbps", type=float, default=5.5)
    args = parser.parse_args()

    work_dir = args.work_dir.resolve()
    exclude_manifests = args.exclude_manifest or [work_dir / "clean_dyn4d_train_manifest.jsonl"]
    ex_clips, ex_vids, ex_scenes = load_prior_exclusions(exclude_manifests)
    vq3d_uids = load_vq3d_uids(work_dir / "vq3d_clip_uids.txt")
    print(
        f"[exclude] prior_clips={len(ex_clips)} prior_vids={len(ex_vids)} prior_scenes={len(ex_scenes)} vq3d={len(vq3d_uids)}",
        flush=True,
    )

    stage_dir = work_dir / "shard01_stage"
    frames_root = stage_dir / "frames32"
    frames_root.mkdir(parents=True, exist_ok=True)

    # 1. Fail-closed Dynamic4DExclusionGuard pre-flight + positive canaries
    guard = Dynamic4DExclusionGuard()
    bench_canaries = guard.verify_all_benchmarks_blocked()
    print("[guard] verify_all_benchmarks_blocked PASS:", json.dumps(bench_canaries, sort_keys=True), flush=True)

    # 2. Load strictly filtered non-overlapping train-only pools
    ego_groups, ego_info = load_ego4d_strict_train_pool(ex_clips, ex_vids, ex_scenes, vq3d_uids)
    av2_pool, av2_info = load_av2_strict_train_pool(ex_clips, ex_vids, ex_scenes)
    print(f"[pools] EGO4D remaining parent groups={len(ego_groups)}, AV2 remaining train logs={len(av2_pool)}", flush=True)
    if len(ego_groups) < args.n_ego4d:
        raise RuntimeError(f"Insufficient EGO4D parent groups: {len(ego_groups)} < {args.n_ego4d}")
    if len(av2_pool) < args.n_av2:
        raise RuntimeError(f"Insufficient AV2 train logs: {len(av2_pool)} < {args.n_av2}")

    manifest_rows: List[Dict[str, Any]] = []
    scene_inputs: Dict[str, Any] = {"schema": "spatial_v2.dyn4d_train_inputs.v1", "shard": "shard01", "scenes": {}}
    total_data3_bytes = 0
    t_start = time.monotonic()

    def throttle_io(added_bytes: int) -> None:
        nonlocal total_data3_bytes
        total_data3_bytes += max(0, int(added_bytes))
        elapsed = max(time.monotonic() - t_start, 1e-3)
        target_elapsed = (total_data3_bytes / 1e6) / max(args.max_read_mbps, 0.5)
        if target_elapsed > elapsed:
            time.sleep(target_elapsed - elapsed)

    # 3. Decode N_EGO4D brand-new parent-video-disjoint train clips
    ego_done = 0
    ego_skipped = 0
    used_parents: Set[str] = set()
    for group in ego_groups:
        if ego_done >= args.n_ego4d:
            break
        decoded_group = False
        for item in group:
            cu = item["clip_uid"]
            vu = item["parent_video_uid"]
            if vu in used_parents:
                break
            clip_id = f"ego4d_{cu}"
            assert clip_id not in ex_clips and cu not in ex_vids and vu not in ex_scenes
            for ident, ds in [
                (clip_id, "ego4d_v1_train"),
                (cu, "ego4d_v1_train"),
                (cu, None),
                (vu, "ego4d_v1_train"),
                (vu, None),
            ]:
                hits = guard.hits_for_item(ident, dataset=ds)
                if hits:
                    raise RuntimeError(f"BLOCKED HIT on EGO4D candidate {ident} ({ds}): {hits}")
            out_dir = frames_root / clip_id
            r_before = read_proc_rchar()
            try:
                rec, b_read = decode_ego4d_32f(Path(item["path"]), out_dir)
            except Exception as e:
                ego_skipped += 1
                throttle_io(max(0, read_proc_rchar() - r_before))
                print(f"[ego4d skip] {cu}: {e}", flush=True)
                continue
            throttle_io(max(b_read, 1_000_000))
            used_parents.add(vu)
            ego_done += 1
            decoded_group = True
            row = {
                "clip_id": clip_id,
                "source_dataset": "ego4d_v1_train",
                "video_id": cu,
                "subject_id": vu,
                "scene_id": vu,
                "uri": f"file://{item['path']}",
                "gcs_input_archive": "gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_inputs_v1/shard01_inputs.tar",
                "num_frames": FRAME_COUNT,
                "fps": rec["fps"],
                "native_fps": rec["native_fps"],
                "orig_hw": rec["orig_hw"],
                "saved_hw": rec["saved_hw"],
                "scenarios": item["scenarios"],
                "mean_l1_motion": rec["mean_l1_motion"],
                "guard_hits": [],
            }
            manifest_rows.append(row)
            scene_inputs["scenes"][clip_id] = {
                "clip_id": clip_id,
                "source_dataset": "ego4d_v1_train",
                "video_id": cu,
                "scene_id": vu,
                **rec,
            }
            if ego_done % 15 == 0 or ego_done == args.n_ego4d:
                rate = (total_data3_bytes / 1e6) / max(time.monotonic() - t_start, 1e-3)
                print(
                    f"[ego4d] {ego_done}/{args.n_ego4d} done (skipped={ego_skipped}, read={total_data3_bytes/1e6:.1f} MB @ {rate:.2f} MB/s)",
                    flush=True,
                )
            break
        if not decoded_group:
            continue

    if ego_done != args.n_ego4d:
        raise RuntimeError(f"Decoded only {ego_done}/{args.n_ego4d} EGO4D clips (skipped={ego_skipped})")

    # 4. Decode N_AV2 brand-new train-only logs
    av2_done = 0
    av2_skipped = 0
    for item in av2_pool:
        if av2_done >= args.n_av2:
            break
        lid = item["log_id"]
        cam = item["camera"]
        clip_id = f"av2_{lid}"
        assert clip_id not in ex_clips and lid not in ex_vids and lid not in ex_scenes
        for ident, ds in [
            (clip_id, "argoverse2_sensor_train"),
            (lid, "argoverse2_sensor_train"),
            (lid, None),
        ]:
            hits = guard.hits_for_item(ident, dataset=ds)
            if hits:
                raise RuntimeError(f"BLOCKED HIT on AV2 candidate {ident} ({ds}): {hits}")
        out_dir = frames_root / clip_id
        try:
            rec, b_read = decode_av2_32f(Path(item["log_dir"]), cam, out_dir)
        except Exception as e:
            av2_skipped += 1
            print(f"[av2 skip] {lid}: {e}", flush=True)
            continue
        throttle_io(b_read)
        av2_done += 1
        row = {
            "clip_id": clip_id,
            "source_dataset": "argoverse2_sensor_train",
            "video_id": lid,
            "subject_id": lid,
            "scene_id": lid,
            "camera": cam,
            "uri": f"file://{item['log_dir']}/sensors/cameras/{cam}",
            "gcs_input_archive": "gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_inputs_v1/shard01_inputs.tar",
            "num_frames": FRAME_COUNT,
            "fps": rec["fps"],
            "native_fps": rec["native_fps"],
            "orig_hw": rec["orig_hw"],
            "saved_hw": rec["saved_hw"],
            "mean_l1_motion": rec["mean_l1_motion"],
            "guard_hits": [],
        }
        manifest_rows.append(row)
        scene_inputs["scenes"][clip_id] = {
            "clip_id": clip_id,
            "source_dataset": "argoverse2_sensor_train",
            "video_id": lid,
            "scene_id": lid,
            "camera": cam,
            **rec,
        }
        if av2_done % 15 == 0 or av2_done == args.n_av2:
            rate = (total_data3_bytes / 1e6) / max(time.monotonic() - t_start, 1e-3)
            print(
                f"[av2] {av2_done}/{args.n_av2} done (skipped={av2_skipped}, read={total_data3_bytes/1e6:.1f} MB @ {rate:.2f} MB/s)",
                flush=True,
            )

    if av2_done != args.n_av2:
        raise RuntimeError(f"Decoded only {av2_done}/{args.n_av2} AV2 logs (skipped={av2_skipped})")

    # 5. Compute deterministic split_guard_sha256 and seal manifest + receipts
    guard_payload = {
        "shard": "shard01",
        "excluded_prior_manifests": [str(p) for p in exclude_manifests],
        "excluded_prior_clip_count": len(ex_clips),
        "prior_overlap_count": 0,
        "benchmark_canaries": bench_canaries,
        "ego4d_pool_audit": ego_info,
        "av2_pool_audit": av2_info,
        "clip_ids": [r["clip_id"] for r in manifest_rows],
        "scene_ids": [r["scene_id"] for r in manifest_rows],
        "total_clips": len(manifest_rows),
        "ego4d_clips": ego_done,
        "av2_clips": av2_done,
        "blocked_hits": 0,
    }
    split_guard_sha256 = hashlib.sha256(
        json.dumps(guard_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    guard_payload["split_guard_sha256"] = split_guard_sha256
    scene_inputs["split_guard_sha256"] = split_guard_sha256

    for r in manifest_rows:
        r["split_guard_sha256"] = split_guard_sha256

    manifest_path = work_dir / "clean_dyn4d_train_manifest_shard01.jsonl"
    manifest_path.write_text("\n".join(json.dumps(r, sort_keys=True) for r in manifest_rows) + "\n")

    receipt_path = work_dir / "zero_leak_canary_receipt_shard01.json"
    receipt_path.write_text(json.dumps(guard_payload, indent=2, sort_keys=True) + "\n")

    scene_inputs_path = stage_dir / "SCENE_INPUTS.json"
    scene_inputs_path.write_text(json.dumps(scene_inputs, indent=2, sort_keys=True) + "\n")

    order_path = stage_dir / "SHARD01_ORDER.txt"
    order_path.write_text("\n".join(r["clip_id"] for r in manifest_rows) + "\n")

    (stage_dir / "MANIFEST.jsonl").write_text(manifest_path.read_text())
    (stage_dir / "ZERO_LEAK_RECEIPT.json").write_text(receipt_path.read_text())

    # 6. Package shard01_inputs.tar cleanly (only the 300 selected clips in frames32)
    tar_path = work_dir / "shard01_inputs.tar"
    with tarfile.open(tar_path, "w") as tf:
        for rel in ["SCENE_INPUTS.json", "SHARD01_ORDER.txt", "MANIFEST.jsonl", "ZERO_LEAK_RECEIPT.json"]:
            tf.add(stage_dir / rel, arcname=rel)
        for r in manifest_rows:
            cid = r["clip_id"]
            tf.add(frames_root / cid, arcname=f"frames32/{cid}")

    tar_sha = sha256_file(tar_path)
    tar_bytes = tar_path.stat().st_size
    elapsed_total = time.monotonic() - t_start
    summary = {
        "status": "READY",
        "shard": "shard01",
        "total_clips": len(manifest_rows),
        "ego4d_clips": ego_done,
        "av2_clips": av2_done,
        "ego4d_skipped": ego_skipped,
        "av2_skipped": av2_skipped,
        "split_guard_sha256": split_guard_sha256,
        "tar_path": str(tar_path),
        "tar_bytes": tar_bytes,
        "tar_mb": round(tar_bytes / 1e6, 2),
        "tar_sha256": tar_sha,
        "measured_data3_read_mb": round(total_data3_bytes / 1e6, 2),
        "avg_read_mbps": round((total_data3_bytes / 1e6) / max(elapsed_total, 1e-3), 3),
        "wall_s": round(elapsed_total, 2),
    }
    (work_dir / "shard01_build_summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    print("[COMPLETE]", json.dumps(summary, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
