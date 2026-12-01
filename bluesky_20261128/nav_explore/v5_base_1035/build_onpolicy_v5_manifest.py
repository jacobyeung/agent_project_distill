"""Build the frozen on-policy collection manifest (nav_v5): 150 TRAINING episodes from the 56 training scenes.

Population: `train_10pct_s0` (r2rce_g4_split_manifest.json) minus every episode in the 5 held-out `train_cal_dev`
scenes = the 998 episodes / 56 scenes the v4 policy was trained on. Selection: sort by
sha256("nav_v5_onpolicy|<episode_id>") and keep the first N (a fixed hash rule over episode ids only; no outcome,
score or evaluation data is read). Output order: by (scene, int(episode_id)), so contiguous slices load few scenes.

Usage: python build_onpolicy_v5_manifest.py --g4-manifest manifests/r2rce_g4_split_manifest.json \
         --raw-train <navrun_inputs>/refs/r2r_vlnce/R2R_VLNCE_v1-3/train/train.json.gz --out manifests/... [--n 150]
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from pathlib import Path

from nav_v5_onpolicy import (
    COLLECT_SPLIT_KEY,
    COLLECT_SPLIT_ROLE,
    TRAIN56_SCENES,
    TRAIN_CAL_DEV_SCENES,
    ordered_ids_sha256,
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--g4-manifest", type=Path, required=True)
    ap.add_argument("--raw-train", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--n", type=int, default=150)
    args = ap.parse_args()
    g4_bytes = args.g4_manifest.read_bytes()
    g4 = json.loads(g4_bytes)
    parent = g4["splits"]["train_10pct_s0"]
    raw = json.loads(gzip.open(args.raw_train, "rt", encoding="utf-8").read())
    by_id = {str(e["episode_id"]): e for e in raw["episodes"]}

    def scene(eid: str) -> str:
        return Path(str(by_id[eid]["scene_id"])).stem

    pop = [str(e) for e in parent["episode_ids"] if scene(str(e)) not in TRAIN_CAL_DEV_SCENES]
    pop_scenes = sorted({scene(e) for e in pop})
    if tuple(pop_scenes) != tuple(sorted(TRAIN56_SCENES)):
        raise SystemExit(f"population scenes != TRAIN56_SCENES: {sorted(set(pop_scenes) ^ set(TRAIN56_SCENES))}")
    ranked = sorted(pop, key=lambda e: hashlib.sha256(f"nav_v5_onpolicy|{e}".encode()).hexdigest())
    chosen = sorted(ranked[: args.n], key=lambda e: (scene(e), int(e)))
    scenes = sorted({scene(e) for e in chosen})
    out = {
        "schema": "r2rce_split_manifest_v1",
        "created_by": "build_onpolicy_v5_manifest.py (lane spatial_v2_v11/nav_v5_onpolicy_test)",
        "sources": {"g4_manifest_sha256": hashlib.sha256(g4_bytes).hexdigest(),
                    "raw_train_sha256": hashlib.sha256(args.raw_train.read_bytes()).hexdigest()},
        "splits": {
            COLLECT_SPLIT_KEY: {
                "role": COLLECT_SPLIT_ROLE,
                "raw_split": "train",
                "parent_split_key": "train_10pct_s0",
                "population": "train_10pct_s0 minus the 5 train_cal_dev scenes (998 episodes, 56 scenes)",
                "population_episodes": len(pop),
                "selection_rule": "first N by sha256('nav_v5_onpolicy|<episode_id>'), then ordered by (scene, int(id))",
                "excluded_scenes": list(TRAIN_CAL_DEV_SCENES),
                "episodes": len(chosen),
                "episode_ids": chosen,
                "episode_scenes": {e: scene(e) for e in chosen},
                "scenes": len(scenes),
                "scene_ids": scenes,
                "ordered_id_sha256": ordered_ids_sha256(chosen),
            }
        },
    }
    args.out.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    sha = hashlib.sha256(args.out.read_bytes()).hexdigest()
    Path(str(args.out) + ".sha256").write_text(f"{sha}  {args.out.name}\n", encoding="utf-8")
    print(json.dumps({"n": len(chosen), "scenes": len(scenes), "population": len(pop),
                      "ordered_id_sha256": out["splits"][COLLECT_SPLIT_KEY]["ordered_id_sha256"], "sha256": sha}))


if __name__ == "__main__":
    main()
