#!/usr/bin/env python3
"""Independent zero-leak & integrity auditor for `clean_dyn4d_train_manifest.jsonl`."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path("/scratch/jjyeung/orch_home_distill")
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from spatial_v2.dynamic_4d_schema import Dynamic4DExclusionGuard

WORK_DIR = Path("/scratch/jjyeung/orch_home_distill/work_dyn4d_train")
MANIFEST_PATH = WORK_DIR / "clean_dyn4d_train_manifest.jsonl"
VQ3D_LIST_PATH = WORK_DIR / "vq3d_clip_uids.txt"
AV2_ROOT = Path("/data3/shared/datasets/ArgoVerse2/Sensor")


def main() -> None:
    guard = Dynamic4DExclusionGuard()
    bench_verdict = guard.verify_all_benchmarks_blocked()

    # Load VQ3D registered clip UIDs (strip _m1/_m2/.json suffixes)
    vq3d_uids = set()
    if VQ3D_LIST_PATH.is_file():
        for line in VQ3D_LIST_PATH.read_text().splitlines():
            s = line.strip()
            if s.endswith(".json"):
                s = s[:-5]
            if "_m" in s:
                s = s.split("_m", 1)[0]
            if s:
                vq3d_uids.add(s.lower())

    av2_val_test = {
        p.name.lower()
        for split in ("val", "test")
        for p in (AV2_ROOT / split).iterdir()
        if p.is_dir()
    }

    rows = [json.loads(line) for line in MANIFEST_PATH.read_text().splitlines() if line.strip()]
    assert len(rows) > 0, "Empty manifest!"

    seen_clips = set()
    seen_scenes = set()
    blocked_hits = 0
    vq3d_hits = 0
    av2_vt_hits = 0
    by_ds = {}

    for r in rows:
        cid = r["clip_id"]
        vid = r["video_id"]
        sid = r["scene_id"]
        ds = r["source_dataset"]
        assert cid not in seen_clips, f"Duplicate clip_id: {cid}"
        assert sid not in seen_scenes, f"Duplicate scene_id/parent_video_uid: {sid}"
        seen_clips.add(cid)
        seen_scenes.add(sid)
        by_ds[ds] = by_ds.get(ds, 0) + 1

        for ident, d_arg in [(cid, ds), (vid, ds), (vid, None), (sid, ds), (sid, None)]:
            hits = guard.hits_for_item(ident, dataset=d_arg)
            if hits:
                blocked_hits += 1
                raise RuntimeError(f"LEAKAGE DETECTED: {ident} ({d_arg}) -> {hits}")
        if vid.lower() in vq3d_uids or sid.lower() in vq3d_uids:
            vq3d_hits += 1
            raise RuntimeError(f"VQ3D LEAKAGE: {cid}")
        if ds.startswith("argoverse2") and vid.lower() in av2_val_test:
            av2_vt_hits += 1
            raise RuntimeError(f"AV2 VAL/TEST LEAKAGE: {cid}")

    # Positive canaries (must be blocked by Dynamic4DExclusionGuard)
    pos_canaries = {
        "vsti_450_scene0011_00": guard.hits_for_item("scannet/scene0011_00"),
        "resti_scannet_scene0075_00": guard.hits_for_item("sti_scene0075_00.npz"),
        "resti_waymo": guard.hits_for_item("10203656353524179475_7625_000_7645_000_camera_1.mp4", dataset="Waymo"),
        "resti_omni6d": guard.hits_for_item("sti_000001.npz"),
        "osi_0002": guard.hits_for_item("osi_0002.npz"),
        "dsi_hflip": guard.hits_for_item("DSI__hflip__row_000014.json", dataset="dsi"),
        "egoexo4d_take0": guard.hits_for_item("05367d8f-6e4b-4373-b5ad-ea192014bcaa", dataset="egoexo4d"),
        "hdepic_rec": guard.hits_for_item("P01-20240202-110250", dataset="hdepic"),
    }
    for k, v in pos_canaries.items():
        assert len(v) > 0, f"Positive canary NOT blocked: {k}"

    # Negative canaries (first 3 manifest clips must pass with 0 hits)
    neg_canaries = {
        r["clip_id"]: guard.hits_for_item(r["clip_id"], dataset=r["source_dataset"])
        for r in rows[:3]
    }
    for k, v in neg_canaries.items():
        assert len(v) == 0, f"Negative canary falsely blocked: {k} -> {v}"

    out = {
        "status": "AUDIT_PASS",
        "total_clips": len(rows),
        "unique_scenes": len(seen_scenes),
        "by_dataset": by_ds,
        "blocked_hits": blocked_hits,
        "vq3d_overlap": vq3d_hits,
        "vq3d_checked_count": len(vq3d_uids),
        "av2_valtest_overlap": av2_vt_hits,
        "av2_valtest_checked_count": len(av2_val_test),
        "benchmark_canaries": bench_verdict,
        "positive_canaries_hits": pos_canaries,
        "negative_canaries_hits": neg_canaries,
        "split_guard_sha256": rows[0]["split_guard_sha256"],
    }
    (WORK_DIR / "independent_audit_receipt.json").write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    print(json.dumps(out, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
