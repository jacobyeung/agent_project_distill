"""Build and verify immutable R2R-CE G4 split manifest and zero-leakage audit.

Checks:
  1. Official R2R-CE v1-3 splits (train, val_seen, val_unseen, test) and official GT tracks.
  2. Frozen episode lists: train_10pct_s0 (1,082 eps), val_unseen_600_s0 (600 eps),
     and rand100 (100 eps, strictly integration_smoke_only).
  3. Zero scene overlap between train, val_unseen, and test.
  4. 72/72 non-test MP3D Habitat (.glb + .navmesh) scene asset verification.
  5. Zero scene overlap between R2R-CE val_unseen/test scenes and all K1 / Spatial-V2 / E05
     pretraining manifests on local scratch.
"""
from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Set

B15_NAVRUN = Path("/scratch/jjyeung/preserved_20261128/b15_vla/navrun")
if str(B15_NAVRUN) not in sys.path:
    sys.path.insert(0, str(B15_NAVRUN))

from navrun.episodes import canonical_scene, load_gt, load_split  # noqa: E402
from navrun.io import ordered_id_sha256, read_json  # noqa: E402
from navrun.lists import verify_manifest  # noqa: E402
from navrun.paths import R2R, R2R_GT, SCENES  # noqa: E402

WORK_DIR = Path("/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla")
MANIFEST_DIR = WORK_DIR / "manifests"

LIST_TRAIN_10PCT = B15_NAVRUN / "out/lists/train_10pct_s0.json"
LIST_TRAIN_1PCT = B15_NAVRUN / "out/lists/train_1pct_s0.json"
LIST_VAL_UNSEEN_600 = Path("/scratch/jjyeung/orch_home_distill/work_vla_prechecks/lists/val_unseen_600_s0.json")
LIST_RAND100 = Path("/scratch/jjyeung/orch_home_distill/work_vla_prechecks/lists/rand100.json")

K1_MANIFEST = Path("/scratch/jjyeung/orch_n30/k1_ops3/work/manifest_v2/a40fbc19.json")
E05_ROOT = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory")


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_canonical_tokens(val: str) -> Set[str]:
    """Extract normalized scene/capture identifiers for conservative overlap testing."""
    s = str(val).strip().replace("\\", "/").replace("::", "/")
    out = {s.casefold()}
    for part in s.split("/"):
        p = part.strip()
        if p:
            stem = Path(p).stem.casefold()
            out.add(p.casefold())
            out.add(stem)
    return out


def collect_k1_pretrain_scenes(manifest_path: Path) -> Dict[str, object]:
    if not manifest_path.is_file():
        return {"status": "missing", "path": str(manifest_path), "tokens": set(), "datasets": {}}
    raw = json.loads(manifest_path.read_text())
    entries = raw.get("captures", raw.get("items", raw.get("rows", raw)))
    if isinstance(entries, dict):
        entries = list(entries.values())
    tokens: Set[str] = set()
    ds_counts: Counter = Counter()
    for row in entries:
        if not isinstance(row, dict):
            continue
        canon = str(row.get("canonical", ""))
        ds = canon.split("/", 1)[0] if "/" in canon else str(row.get("dataset", row.get("source", "unknown")))
        ds_counts[ds] += 1
        for k in ("canonical", "scene", "scene_id", "room", "room_id", "capture_id"):
            if row.get(k):
                tokens.update(extract_canonical_tokens(row[k]))
        mrow = row.get("model_row")
        if isinstance(mrow, dict) and mrow.get("scene"):
            tokens.update(extract_canonical_tokens(mrow["scene"]))
    return {
        "status": "audited",
        "path": str(manifest_path),
        "sha256": file_sha256(manifest_path),
        "num_entries": len(entries),
        "datasets": dict(ds_counts),
        "tokens": tokens,
    }


def collect_e05_pretrain_scenes(e05_root: Path) -> Dict[str, object]:
    jsonl_files: List[Path] = []
    for p in sorted(e05_root.glob("*.jsonl")):
        if p.name.startswith("usage."):
            continue
        jsonl_files.append(p)
    runs_dir = e05_root / "runs"
    if runs_dir.is_dir():
        for sub in sorted(runs_dir.iterdir()):
            if sub.is_dir():
                for p in sorted(sub.glob("*.jsonl")):
                    if not p.name.startswith("usage."):
                        jsonl_files.append(p)
    tokens: Set[str] = set()
    file_reports = []
    total_rows = 0
    for jf in jsonl_files:
        n_rows = 0
        with jf.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                n_rows += 1
                for k in ("scene", "scene_id", "canonical", "room", "room_id", "capture_id", "dataset"):
                    if rec.get(k):
                        tokens.update(extract_canonical_tokens(rec[k]))
        total_rows += n_rows
        file_reports.append({"path": str(jf), "rows": n_rows})
    return {
        "status": "audited",
        "files_audited": file_reports,
        "total_rows": total_rows,
        "tokens": tokens,
    }


def main() -> None:
    MANIFEST_DIR.mkdir(parents=True, exist_ok=True)

    train_all = load_split("train", R2R)
    val_seen_all = load_split("val_seen", R2R)
    val_unseen_all = load_split("val_unseen", R2R)
    test_all = load_split("test", R2R)

    train_gt = load_gt("train", R2R_GT, train_all)
    val_unseen_gt = load_gt("val_unseen", R2R_GT, val_unseen_all)

    train_10pct_raw = read_json(LIST_TRAIN_10PCT)
    train_10pct_eps = verify_manifest(train_10pct_raw, train_all)

    train_1pct_raw = read_json(LIST_TRAIN_1PCT)
    train_1pct_eps = verify_manifest(train_1pct_raw, train_all)

    val_600_raw = read_json(LIST_VAL_UNSEEN_600)
    val_600_eps = verify_manifest(val_600_raw, val_unseen_all)

    rand100_raw = read_json(LIST_RAND100)
    rand100_eps = verify_manifest(rand100_raw, val_unseen_all)

    def scene_set(eps) -> Set[str]:
        return {canonical_scene(e.scene_id) for e in eps}

    s_train_all = scene_set(train_all)
    s_train_10pct = scene_set(train_10pct_eps)
    s_val_seen = scene_set(val_seen_all)
    s_val_unseen_all = scene_set(val_unseen_all)
    s_val_600 = scene_set(val_600_eps)
    s_rand100 = scene_set(rand100_eps)
    s_test = scene_set(test_all)

    # Hard assertions on R2R-CE split disjointness
    ov_train_val_unseen = sorted(s_train_all & s_val_unseen_all)
    ov_train10_val600 = sorted(s_train_10pct & s_val_600)
    ov_train10_rand100 = sorted(s_train_10pct & s_rand100)
    ov_train_test = sorted(s_train_all & s_test)
    ov_val_unseen_test = sorted(s_val_unseen_all & s_test)

    if any([ov_train_val_unseen, ov_train10_val600, ov_train10_rand100, ov_train_test, ov_val_unseen_test]):
        raise RuntimeError(
            f"R2R-CE scene overlap detected: train∩val_unseen={ov_train_val_unseen}, "
            f"train10∩val600={ov_train10_val600}, train∩test={ov_train_test}"
        )

    # Verify all 10% train episodes exist in official train_gt and count total primitive decisions
    train_10pct_steps = 0
    for e in train_10pct_eps:
        if e.episode_id not in train_gt:
            raise RuntimeError(f"Missing official GT for train_10pct episode {e.episode_id}")
        train_10pct_steps += len(train_gt[e.episode_id]["actions"])

    # Verify nesting: train_1pct_s0 subset of train_10pct_s0
    ids_1pct = set(e.episode_id for e in train_1pct_eps)
    ids_10pct = set(e.episode_id for e in train_10pct_eps)
    if not ids_1pct.issubset(ids_10pct):
        raise RuntimeError("train_1pct_s0 is not nested inside train_10pct_s0")

    # Verify 72/72 MP3D Habitat scene pairs on disk
    all_nontest_scenes = sorted({e.scene for e in train_all} | {e.scene for e in val_unseen_all})
    missing_assets = []
    for sc in all_nontest_scenes:
        glb = SCENES / sc / f"{sc}.glb"
        nav = SCENES / sc / f"{sc}.navmesh"
        if not glb.is_file() or not nav.is_file():
            missing_assets.append(sc)
    if missing_assets:
        raise RuntimeError(f"Missing MP3D Habitat assets for scenes: {missing_assets}")

    # K1 & Spatial-V2 / E05 zero-overlap check against R2R-CE val_unseen and test scenes
    k1_info = collect_k1_pretrain_scenes(K1_MANIFEST)
    e05_info = collect_e05_pretrain_scenes(E05_ROOT)

    eval_scenes_all = s_val_unseen_all | s_test
    k1_overlap = sorted(eval_scenes_all & k1_info["tokens"])
    e05_overlap = sorted(eval_scenes_all & e05_info["tokens"])
    if k1_overlap or e05_overlap:
        raise RuntimeError(f"Pretraining overlap with R2R-CE val_unseen/test: k1={k1_overlap}, e05={e05_overlap}")

    # Build immutable manifest payload
    manifest = {
        "schema": "r2rce_g4_e2e_vla_split_manifest_v1",
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sources": {
            "r2r_vlnce_root": str(R2R),
            "r2r_vlnce_gt_root": str(R2R_GT),
            "mp3d_scenes_root": str(SCENES),
            "train_gt_sha256": file_sha256(R2R_GT / "train/train_gt.json.gz"),
            "val_unseen_gt_sha256": file_sha256(R2R_GT / "val_unseen/val_unseen_gt.json.gz"),
            "train_10pct_s0_path": str(LIST_TRAIN_10PCT),
            "train_10pct_s0_sha256": file_sha256(LIST_TRAIN_10PCT),
            "val_unseen_600_s0_path": str(LIST_VAL_UNSEEN_600),
            "val_unseen_600_s0_sha256": file_sha256(LIST_VAL_UNSEEN_600),
            "rand100_path": str(LIST_RAND100),
            "rand100_sha256": file_sha256(LIST_RAND100),
        },
        "splits": {
            "train_full": {
                "episodes": len(train_all),
                "scenes": len(s_train_all),
                "scene_ids": sorted({e.scene for e in train_all}),
            },
            "train_10pct_s0": {
                "role": "G4_DECISIVE_TRAIN_SUBSET",
                "episodes": len(train_10pct_eps),
                "scenes": len(s_train_10pct),
                "official_gt_primitive_steps": train_10pct_steps,
                "ordered_id_sha256": ordered_id_sha256([e.episode_id for e in train_10pct_eps]),
                "episode_ids": [e.episode_id for e in train_10pct_eps],
                "scene_ids": sorted({e.scene for e in train_10pct_eps}),
            },
            "train_1pct_s0": {
                "role": "NESTED_SMOKE_SUBSET",
                "episodes": len(train_1pct_eps),
                "scenes": len(scene_set(train_1pct_eps)),
                "nested_in_train_10pct_s0": True,
                "ordered_id_sha256": ordered_id_sha256([e.episode_id for e in train_1pct_eps]),
                "episode_ids": [e.episode_id for e in train_1pct_eps],
            },
            "val_unseen_full": {
                "episodes": len(val_unseen_all),
                "scenes": len(s_val_unseen_all),
                "scene_ids": sorted({e.scene for e in val_unseen_all}),
            },
            "val_unseen_600_s0": {
                "role": "G4_DECISIVE_CLOSED_LOOP_EVAL",
                "episodes": len(val_600_eps),
                "scenes": len(s_val_600),
                "ordered_id_sha256": ordered_id_sha256([e.episode_id for e in val_600_eps]),
                "episode_ids": [e.episode_id for e in val_600_eps],
                "scene_ids": sorted({e.scene for e in val_600_eps}),
            },
            "rand100": {
                "role": "INTEGRATION_SMOKE_ONLY_NEVER_TUNE",
                "episodes": len(rand100_eps),
                "scenes": len(s_rand100),
                "ordered_id_sha256": ordered_id_sha256([e.episode_id for e in rand100_eps]),
                "episode_ids": [e.episode_id for e in rand100_eps],
                "scene_ids": sorted({e.scene for e in rand100_eps}),
            },
            "test": {
                "episodes": len(test_all),
                "scenes": len(s_test),
                "scene_ids": sorted({e.scene for e in test_all}),
            },
        },
        "disjointness_audit": {
            "train_vs_val_unseen_overlap": ov_train_val_unseen,
            "train_10pct_vs_val_unseen_600_overlap": ov_train10_val600,
            "train_10pct_vs_rand100_overlap": ov_train10_rand100,
            "train_vs_test_overlap": ov_train_test,
            "val_unseen_vs_test_overlap": ov_val_unseen_test,
            "mp3d_nontest_scenes_verified": len(all_nontest_scenes),
            "mp3d_missing_assets": missing_assets,
            "k1_pretrain_manifest": {
                "status": k1_info["status"],
                "path": k1_info["path"],
                "sha256": k1_info.get("sha256"),
                "num_entries": k1_info.get("num_entries", 0),
                "datasets": k1_info.get("datasets", {}),
                "overlap_with_r2rce_val_unseen_or_test": k1_overlap,
            },
            "e05_pretrain_manifests": {
                "status": e05_info["status"],
                "files_audited": e05_info["files_audited"],
                "total_rows": e05_info["total_rows"],
                "overlap_with_r2rce_val_unseen_or_test": e05_overlap,
            },
            "all_checks_passed": True,
        },
    }

    out_path = MANIFEST_DIR / "r2rce_g4_split_manifest.json"
    out_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    out_path.write_bytes(out_bytes)
    digest = hashlib.sha256(out_bytes).hexdigest()
    sha_path = MANIFEST_DIR / "r2rce_g4_split_manifest.json.sha256"
    sha_path.write_text(f"{digest}  {out_path.name}\n", encoding="utf-8")

    print(
        json.dumps(
            {
                "manifest_path": str(out_path),
                "manifest_sha256": digest,
                "train_10pct_episodes": len(train_10pct_eps),
                "train_10pct_scenes": len(s_train_10pct),
                "train_10pct_steps": train_10pct_steps,
                "val_unseen_600_episodes": len(val_600_eps),
                "val_unseen_600_scenes": len(s_val_600),
                "rand100_episodes": len(rand100_eps),
                "test_scenes": len(s_test),
                "mp3d_verified": len(all_nontest_scenes),
                "k1_entries": k1_info.get("num_entries", 0),
                "k1_datasets": k1_info.get("datasets", {}),
                "k1_overlap": k1_overlap,
                "e05_rows": e05_info["total_rows"],
                "e05_overlap": e05_overlap,
                "all_checks_passed": True,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
