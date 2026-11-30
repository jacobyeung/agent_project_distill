"""Build the calibration-only companion manifest `manifests/r2rce_train_cal_dev_manifest.json`.

`train_cal_dev` = the `train_10pct_s0` episodes whose scene is one of the 5 held-out calibration scenes, in
`train_10pct_s0` order. N0 / N1 / Spatial-V2 training excludes these scenes (`EXCLUDE_SCENES`), so the split is the
only place STOP thresholds or checkpoints may be selected. The frozen `r2rce_g4_split_manifest.json` is read, never
written. Output bytes are a pure function of the inputs (no timestamps), so rebuilding reproduces the same sha256.

Run where the R2R-CE train episodes exist (trinity-2-28 default paths):
    python -B build_train_cal_dev_manifest.py [--r2r-train-json .../train/train.json.gz] [--shard-index .../index.json]
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from pathlib import Path
from typing import Dict, List, Optional, Sequence

WORK_DIR = Path(__file__).resolve().parent
G4_MANIFEST = WORK_DIR / "manifests" / "r2rce_g4_split_manifest.json"
OUT_MANIFEST = WORK_DIR / "manifests" / "r2rce_train_cal_dev_manifest.json"
DEFAULT_R2R_TRAIN = Path(
    "/scratch/jjyeung/preserved_20261128/b15_vla/navrun_inputs/refs/r2r_vlnce/R2R_VLNCE_v1-3/train/train.json.gz"
)
TRAIN_CAL_DEV_SCENES = ("1LXtFkjw3qL", "5q7pvUzZiYa", "7y3sRwLe3Va", "VFuaQ6m2Qom", "VLzqgDo317F")
PARENT_SPLIT = "train_10pct_s0"
SPLIT_KEY = "train_cal_dev"
ROLE = "TRAIN_CAL_DEV_CALIBRATION_ONLY"
EVAL_SPLITS = ("val_unseen_600_s0", "val_unseen_full", "rand100", "test")


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def ordered_id_sha256(ids: Sequence[str]) -> str:
    """Same as `navrun.io.ordered_id_sha256`: UTF-8 ids, each LF-terminated, in order."""
    return hashlib.sha256("".join(str(i) + "\n" for i in ids).encode()).hexdigest()


def scene_name(scene_id: str) -> str:
    """`mp3d/1LXtFkjw3qL/1LXtFkjw3qL.glb` -> `1LXtFkjw3qL` (same as `navrun.episodes.scene_name`)."""
    return Path(str(scene_id)).name.split(".")[0]


def load_episode_scenes(r2r_train_json_gz: Path) -> Dict[str, str]:
    with gzip.open(str(r2r_train_json_gz), "rt", encoding="utf-8") as f:
        raw = json.load(f)
    return {str(ep["episode_id"]): scene_name(ep["scene_id"]) for ep in raw["episodes"]}


def build_manifest(
    g4_bytes: bytes,
    episode_scene: Dict[str, str],
    r2r_train_sha256: str,
    shard_num_steps: Optional[Dict[str, int]] = None,
    expected_episodes: int = 84,
    expected_train_scenes: int = 56,
) -> Dict[str, object]:
    g4 = json.loads(g4_bytes.decode("utf-8"))
    parent = g4["splits"][PARENT_SPLIT]
    parent_ids = [str(x) for x in parent["episode_ids"]]
    if ordered_id_sha256(parent_ids) != parent["ordered_id_sha256"]:
        raise RuntimeError(f"{PARENT_SPLIT} ordered_id_sha256 mismatch in the frozen G4 manifest")
    missing = [e for e in parent_ids if e not in episode_scene]
    if missing:
        raise RuntimeError(f"{len(missing)} {PARENT_SPLIT} episodes missing from R2R-CE train: {missing[:5]}")
    dev_set = {s.casefold() for s in TRAIN_CAL_DEV_SCENES}
    dev_ids = [e for e in parent_ids if episode_scene[e].casefold() in dev_set]
    dev_scenes = sorted({episode_scene[e] for e in dev_ids})
    train_scenes = sorted({episode_scene[e] for e in parent_ids if episode_scene[e].casefold() not in dev_set})
    if len(dev_ids) != expected_episodes:
        raise RuntimeError(f"train_cal_dev has {len(dev_ids)} episodes, expected {expected_episodes}")
    if sorted(s.casefold() for s in dev_scenes) != sorted(dev_set):
        raise RuntimeError(f"train_cal_dev scenes {dev_scenes} != {sorted(TRAIN_CAL_DEV_SCENES)}")
    if len(train_scenes) != expected_train_scenes:
        raise RuntimeError(f"{len(train_scenes)} remaining training scenes, expected {expected_train_scenes}")
    if sorted(set(dev_scenes) | set(train_scenes)) != sorted(parent["scene_ids"]):
        raise RuntimeError("train_cal_dev + training scenes do not partition the parent split scenes")

    audit: Dict[str, object] = {}
    dev_cf = {s.casefold() for s in dev_scenes}
    ov_train = sorted(dev_cf & {s.casefold() for s in train_scenes})
    audit["train_cal_dev_vs_56_train_scenes_overlap"] = ov_train
    all_ok = not ov_train
    for key in EVAL_SPLITS:
        if key in g4["splits"]:
            ov = sorted(dev_cf & {s.casefold() for s in g4["splits"][key].get("scene_ids", [])})
            audit[f"train_cal_dev_vs_{key}_scene_overlap"] = ov
            all_ok = all_ok and not ov
    if not all_ok:
        raise RuntimeError(f"train_cal_dev scene overlap detected: {audit}")
    audit["train_scenes_remaining"] = len(train_scenes)
    audit["all_checks_passed"] = True

    split: Dict[str, object] = {
        "raw_split": "train",
        "role": ROLE,
        "parent_split_key": PARENT_SPLIT,
        "episode_ids": dev_ids,
        "episodes": len(dev_ids),
        "scene_ids": dev_scenes,
        "scenes": len(dev_scenes),
        "ordered_id_sha256": ordered_id_sha256(dev_ids),
    }
    if shard_num_steps is not None:
        split["gt_frames"] = int(sum(int(shard_num_steps[e]) for e in dev_ids))
        split["gt_stop_frames"] = len(dev_ids)
    return {
        "schema": "r2rce_train_cal_dev_manifest_v1",
        "sources": {
            "g4_split_manifest": "manifests/r2rce_g4_split_manifest.json",
            "g4_split_manifest_sha256": sha256_bytes(g4_bytes),
            "parent_split_key": PARENT_SPLIT,
            "parent_ordered_id_sha256": parent["ordered_id_sha256"],
            "r2r_train_json_gz_sha256": r2r_train_sha256,
        },
        "splits": {SPLIT_KEY: split},
        "disjointness_audit": audit,
    }


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--g4-manifest", type=Path, default=G4_MANIFEST)
    ap.add_argument("--r2r-train-json", type=Path, default=DEFAULT_R2R_TRAIN)
    ap.add_argument("--shard-index", type=Path, default=None, help="Optional rendered train_10pct_s0 index.json (frame counts)")
    ap.add_argument("--out", type=Path, default=OUT_MANIFEST)
    args = ap.parse_args(argv)

    g4_bytes = args.g4_manifest.read_bytes()
    r2r_bytes = args.r2r_train_json.read_bytes()
    shard_steps = None
    if args.shard_index is not None:
        idx = json.loads(args.shard_index.read_text(encoding="utf-8"))
        shard_steps = {str(e["episode_id"]): int(e["num_steps"]) for e in idx["episodes"]}
    manifest = build_manifest(g4_bytes, load_episode_scenes(args.r2r_train_json), sha256_bytes(r2r_bytes), shard_steps)
    out_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(out_bytes)
    digest = sha256_bytes(out_bytes)
    (args.out.parent / (args.out.name + ".sha256")).write_text(f"{digest}  {args.out.name}\n", encoding="utf-8")
    if sha256_bytes(args.g4_manifest.read_bytes()) != sha256_bytes(g4_bytes):
        raise RuntimeError("Frozen G4 manifest changed during the build")
    sp = manifest["splits"][SPLIT_KEY]  # type: ignore[index]
    print(
        json.dumps(
            {
                "out": str(args.out),
                "sha256": digest,
                "episodes": sp["episodes"],
                "scenes": sp["scene_ids"],
                "gt_frames": sp.get("gt_frames"),
                "ordered_id_sha256": sp["ordered_id_sha256"],
                "g4_split_manifest_sha256": manifest["sources"]["g4_split_manifest_sha256"],  # type: ignore[index]
            }
        )
    )


if __name__ == "__main__":
    main()
