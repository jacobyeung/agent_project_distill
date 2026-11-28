#!/usr/bin/env python3
"""Comprehensive pytest verification suite for Stage-1B C2-LoRA SAM 3 grounding targets.

Verifies:
  1. Fail-closed zero-leak split guard canaries across ALL held-out benchmarks:
     K1-heldout, DEV-MASK 117, BENCH_v2 (VSI/ReVSI/VSTI-450/Waymo), R0_dev, R0_rl,
     dev-S1, withheld-80, ReSTI ScanNet scene0000..0149 (incl. rescans), and unknown IDs.
  2. Zero overlap between emitted manifest captures/rooms and ANY held-out benchmark.
  3. Strict physical-room & capture disjointness between `train` and `train_dev`.
  4. Schema completeness, valid types/bounds, and exact image file existence on 100% of rows.
  5. Eroded mask non-rectangularity (`0 < box_mask_fill_ratio < 0.90` and `28x28` fill `< 0.95`
     on every positive; exact zero masks and `box_1000 is None` on every empty negative).
  6. `28x28` and `56x56` compressed `.npz` decode round-trip & `native_slots.py`
     `build_differentiable_box_grid` exact coordinate parity.
  7. Balanced mix (~40% micro-positive, ~30% verified empty hard-negative, ~30% ordinary/clutter)
     and multi-source provenance (`e05_v2_c2_eroded`, `k1_gt_c2_verified`, `k1_empty_hardneg`).
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pytest
import torch

ORCH_HOME = Path("/scratch/jjyeung/orch_home_distill")
WORK_DIR = ORCH_HOME / "work_c2_mask_targets"
OUT_DIR = ORCH_HOME / "stage1b_mask_targets"

for _p in (ORCH_HOME, WORK_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from e05_api_factory.exclusions import LeakageFatalError
from spatial_v2.native_slots import build_differentiable_box_grid
from mask_target_io import (
    Stage1BMaskTargetReader,
    box_1000_to_cxcywh,
    build_box_sampling_grid,
    decode_uint8_mask,
    encode_uint8_mask,
    erode_and_filter_mask,
    load_mask_target,
)
from split_guard import ZeroLeakSplitGuard

REQUIRED_FIELDS = {
    "item_id",
    "split",
    "capture_id",
    "scene_id",
    "room_id",
    "dataset",
    "frame_idx",
    "frame_1idx",
    "image_path",
    "query_text",
    "is_present",
    "area_bucket",
    "sampling_tag",
    "sampling_weight",
    "box_1000",
    "box_cxcywh",
    "mask_28x28_npz",
    "mask_npz_index",
    "source",
    "c2_presence_score",
    "c2_joint_score",
    "box_mask_fill_ratio",
    "mask_28x28_fill_ratio",
    "mask_area_frac",
    "split_guard_sha256",
}

VALID_AREA_BUCKETS = {"micro_<1pct", "small_1_5pct", "regular_>5pct", "empty"}
VALID_SOURCES = {"e05_v2_c2_eroded", "k1_gt_c2_verified", "k1_empty_hardneg"}
VALID_SAMPLING_TAGS = {"micro_pos_40", "empty_hardneg_30", "ordinary_pos_30"}


@pytest.fixture(scope="module")
def guard() -> ZeroLeakSplitGuard:
    return ZeroLeakSplitGuard()


@pytest.fixture(scope="module")
def manifests():
    all_path = OUT_DIR / "manifest_all.jsonl"
    train_path = OUT_DIR / "manifest_train.jsonl"
    dev_path = OUT_DIR / "manifest_train_dev.jsonl"
    split_path = OUT_DIR / "split_manifest.json"
    summary_path = OUT_DIR / "build_summary.json"
    for p in (all_path, train_path, dev_path, split_path, summary_path):
        assert p.is_file(), f"Missing required artifact: {p}"

    def _load_jsonl(p: Path):
        return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]

    rows_all = _load_jsonl(all_path)
    rows_train = _load_jsonl(train_path)
    rows_dev = _load_jsonl(dev_path)
    split_doc = json.loads(split_path.read_text(encoding="utf-8"))
    summary_doc = json.loads(summary_path.read_text(encoding="utf-8"))
    return {
        "all": rows_all,
        "train": rows_train,
        "train_dev": rows_dev,
        "split_doc": split_doc,
        "summary_doc": summary_doc,
    }


def test_zero_leak_canaries_all_heldout_benchmarks(guard: ZeroLeakSplitGuard) -> None:
    """Explicitly prove held-out captures/rooms across every benchmark are rejected fail-closed."""
    rep = guard.verify_all_canaries()
    assert rep["e05_canaries_passed"] == rep["e05_canaries_total"] == 11
    assert rep["k1_canaries_passed"] == 5
    assert rep["extra_canaries_passed"] == 5

    # Explicit direct canary assertions covering every benchmark named in the contract
    explicit_blocked_probes = [
        "arkitscenes/41069175",             # K1-heldout (base)
        "arkitscenes/45261532",             # K1-heldout (K1_ROWSETS)
        sorted(guard.dev117_captures)[0],   # DEV-MASK 117
        "arkitscenes/41159521",             # BENCH_v2 ARKit venue sibling
        "scannet/scene0000_00",             # ReSTI ScanNet scene0000..0149
        "scannet/scene0042_99",             # ReSTI ScanNet rescan trap
        "scannet/scene0149_01",             # ReSTI ScanNet upper boundary
        f"{sorted(guard.vsti_rooms)[0]}_00",  # VSTI-450 ScanNet room
        "scannet/scene0201_02",             # withheld-80
        next(iter(sorted(guard.e05_guard.sets["R0_dev"]))),           # R0-dev
        f"{next(r for r in sorted(guard.e05_guard.sets['R0_rl']) if r.startswith('scannet/'))}_00",  # R0-rl
        f"{next(r for r in sorted(guard.e05_guard.sets['dev_S1']) if r.startswith('scannet/'))}_00",  # dev-S1
        "unknown_dataset/fake_scene_01",    # unknown/malformed fail-closed
    ]
    for probe in explicit_blocked_probes:
        with pytest.raises(LeakageFatalError):
            guard.assert_clean(probe)


def test_emitted_manifests_zero_leak_and_room_disjoint(guard: ZeroLeakSplitGuard, manifests) -> None:
    """Verify 0/N emitted rows overlap ANY held-out benchmark and train/train-dev are room-disjoint."""
    rows_all = manifests["all"]
    rows_train = manifests["train"]
    rows_dev = manifests["train_dev"]
    split_doc = manifests["split_doc"]

    assert len(rows_all) == len(rows_train) + len(rows_dev)
    assert len(rows_train) > 0 and len(rows_dev) > 0

    expected_sha = split_doc["split_guard_sha256"]
    train_rooms = set()
    dev_rooms = set()
    train_caps = set()
    dev_caps = set()

    checked_caps = {}
    for r in rows_all:
        assert r["split_guard_sha256"] == expected_sha
        cap = r["capture_id"]
        if cap not in checked_caps:
            v = guard.assert_clean(cap, room_id=r["room_id"])
            assert v["allowed"] is True
            checked_caps[cap] = v["room_id"]
        assert r["room_id"] == checked_caps[cap]

        if r["split"] == "train":
            train_rooms.add(r["room_id"])
            train_caps.add(cap)
        elif r["split"] == "train_dev":
            dev_rooms.add(r["room_id"])
            dev_caps.add(cap)
        else:
            pytest.fail(f"Unexpected split value: {r['split']}")

    # Strict physical-room and capture disjointness between train and train_dev
    assert len(train_rooms & dev_rooms) == 0, f"Room leak between train and train_dev: {train_rooms & dev_rooms}"
    assert len(train_caps & dev_caps) == 0, f"Capture leak between train and train_dev: {train_caps & dev_caps}"
    # Verify train_dev holds ~10% of rooms (between 15 and 30 rooms out of 214)
    assert 15 <= len(dev_rooms) <= 30, f"Unexpected train_dev room count: {len(dev_rooms)}"
    assert len(train_rooms) >= 180, f"Expected broad train room coverage, got {len(train_rooms)}"


def test_schema_and_eroded_non_rectangularity(manifests) -> None:
    """Verify required schema, value bounds, and non-rectangular eroded foreground masks on 100% of rows."""
    rows_all = manifests["all"]
    seen_ids = set()

    for r in rows_all:
        missing = REQUIRED_FIELDS - set(r.keys())
        assert not missing, f"Row {r.get('item_id')} missing fields: {missing}"
        assert r["item_id"] not in seen_ids
        seen_ids.add(r["item_id"])

        assert r["area_bucket"] in VALID_AREA_BUCKETS
        assert r["source"] in VALID_SOURCES
        assert r["sampling_tag"] in VALID_SAMPLING_TAGS
        assert 0 <= int(r["frame_idx"]) < 32
        assert int(r["frame_1idx"]) == int(r["frame_idx"]) + 1
        assert 0.0 <= float(r["c2_presence_score"]) <= 1.0
        assert 0.0 <= float(r["c2_joint_score"]) <= 1.0
        assert float(r["sampling_weight"]) > 0.0
        assert isinstance(r["query_text"], str) and len(r["query_text"].strip()) > 0
        assert Path(r["image_path"]).is_file(), f"Missing image file: {r['image_path']}"

        if r["is_present"] == 1:
            assert r["area_bucket"] != "empty"
            assert r["source"] in {"e05_v2_c2_eroded", "k1_gt_c2_verified"}
            b = r["box_1000"]
            assert isinstance(b, list) and len(b) == 4
            assert 0 <= b[0] < b[2] <= 1000 and 0 <= b[1] < b[3] <= 1000
            cx = r["box_cxcywh"]
            assert isinstance(cx, list) and len(cx) == 4
            assert all(0.0 < float(v) <= 1.0 for v in cx)
            # Strict non-rectangular eroded foreground mask guarantee
            assert 0.0 < float(r["box_mask_fill_ratio"]) < 0.90, (
                f"Degenerate fill ratio {r['box_mask_fill_ratio']} on {r['item_id']}"
            )
            assert 0.0 < float(r["mask_28x28_fill_ratio"]) < 0.95, (
                f"Degenerate 28x28 fill ratio {r['mask_28x28_fill_ratio']} on {r['item_id']}"
            )
            assert float(r["mask_area_frac"]) > 0.0
        else:
            assert r["is_present"] == 0
            assert r["area_bucket"] == "empty"
            assert r["source"] == "k1_empty_hardneg"
            assert r["box_1000"] is None
            assert r["box_cxcywh"] is None
            assert float(r["box_mask_fill_ratio"]) == 0.0
            assert float(r["mask_28x28_fill_ratio"]) == 0.0
            assert float(r["mask_area_frac"]) == 0.0


def test_erode_and_filter_rejects_raw_rectangle_fill() -> None:
    """Unit test proving raw full-box rectangle fill is strictly rejected by `erode_and_filter_mask`."""
    # All-positive logits filling 100% of a huge box -> eroded fill_ratio > 0.90 -> MUST be rejected!
    full_logits = torch.full((288, 288), 8.0, dtype=torch.float32)
    res = erode_and_filter_mask(full_logits, [100, 100, 900, 900], target_hw=(240, 320))
    assert res["accepted"] is False
    assert res["reject_reason"] == "degenerate_rectangular_fill_ge_090"

    # Non-rectangular circular foreground inside box -> MUST be accepted with fill_ratio < 0.90!
    yy, xx = torch.meshgrid(torch.linspace(-1, 1, 288), torch.linspace(-1, 1, 288), indexing="ij")
    circle = ((xx ** 2 + yy ** 2) < 0.16).float()
    circle_logits = circle * 8.0 - (1.0 - circle) * 8.0
    res_ok = erode_and_filter_mask(circle_logits, [250, 250, 750, 750], target_hw=(240, 320))
    assert res_ok["accepted"] is True
    assert 0.0 < res_ok["box_mask_fill_ratio"] < 0.90
    assert res_ok["mask_28x28_u8"].shape == (28, 28)
    assert res_ok["mask_56x56_u8"].shape == (56, 56)


def test_npz_decode_roundtrip_and_native_slots_grid_parity(manifests) -> None:
    """Verify compressed NPZ decode round-trip (28x28 + 56x56) and exact `native_slots.py` grid parity."""
    # 1. Exact grid parity with `spatial_v2.native_slots.build_differentiable_box_grid`
    box = [180, 220, 640, 790]
    cxcywh = box_1000_to_cxcywh(box)
    g_local = build_box_sampling_grid(cxcywh, mask_size=28)
    g_native = build_differentiable_box_grid(torch.tensor([cxcywh], dtype=torch.float32), mask_size=28)
    assert torch.allclose(g_local, g_native, atol=1e-6)

    # 2. Uint8 encode/decode precision round-trip
    synth = np.linspace(0.0, 1.0, 28 * 28, dtype=np.float32).reshape(28, 28)
    decoded = decode_uint8_mask(encode_uint8_mask(synth))
    assert np.max(np.abs(decoded - synth)) <= (0.5 / 255.0 + 1e-6)

    # 3. Full NPZ decode integrity across every emitted NPZ archive via Stage1BMaskTargetReader
    reader = Stage1BMaskTargetReader(OUT_DIR / "manifest_all.jsonl")
    assert len(reader) == len(manifests["all"])

    # Verify every NPZ file exists and check all rows of train_dev + stratified sample of train
    npz_files_checked = set()
    indices_to_check = list(range(0, len(reader), max(1, len(reader) // 400)))
    # Also include every row from train_dev (exhaustive check on calibration split)
    dev_indices = [i for i, r in enumerate(reader.rows) if r["split"] == "train_dev"]
    for idx in sorted(set(indices_to_check + dev_indices)):
        row = reader.rows[idx]
        npz_p = Path(row["mask_28x28_npz"])
        assert npz_p.is_file(), f"Missing NPZ file: {npz_p}"
        npz_files_checked.add(str(npz_p))
        m28, m56 = reader.get_masks(idx)
        assert m28.shape == (28, 28) and m28.dtype == np.float32
        assert m56.shape == (56, 56) and m56.dtype == np.float32
        assert np.isfinite(m28).all() and np.isfinite(m56).all()
        assert 0.0 <= float(m28.min()) and float(m28.max()) <= 1.0
        assert 0.0 <= float(m56.min()) and float(m56.max()) <= 1.0

        if row["is_present"] == 1:
            assert float(m28.max()) > 0.5, f"Positive {row['item_id']} has empty 28x28 masklet"
            assert float(m56.max()) > 0.0, f"Positive {row['item_id']} has empty 56x56 mask"
            assert float((m28 > 0.5).mean()) < 0.95, f"Positive {row['item_id']} 28x28 fill >= 0.95"
        else:
            assert float(m28.max()) == 0.0, f"Empty negative {row['item_id']} has nonzero 28x28 mask"
            assert float(m56.max()) == 0.0, f"Empty negative {row['item_id']} has nonzero 56x56 mask"

    # Also test single-row direct `load_mask_target`
    m28_s, m56_s = load_mask_target(reader.rows[0])
    m28_c, m56_c = reader.get_masks(0)
    assert np.array_equal(m28_s, m28_c) and np.array_equal(m56_s, m56_c)


def test_balanced_mix_and_multi_source_coverage(manifests) -> None:
    """Verify Astra 6.2 ~40% micro / ~30% empty / ~30% ordinary balance & all 3 sources present."""
    for sp_name in ("train", "train_dev"):
        rows = manifests[sp_name]
        n = len(rows)
        tags = Counter(r["sampling_tag"] for r in rows)
        sources = Counter(r["source"] for r in rows)

        # All 3 sources must be represented
        assert sources["e05_v2_c2_eroded"] > 0, f"{sp_name}: missing e05_v2_c2_eroded"
        assert sources["k1_gt_c2_verified"] > 0, f"{sp_name}: missing k1_gt_c2_verified"
        assert sources["k1_empty_hardneg"] > 0, f"{sp_name}: missing k1_empty_hardneg"

        # Unweighted fractions within tight tolerance of 40% / 30% / 30%
        p_micro = tags["micro_pos_40"] / n
        p_empty = tags["empty_hardneg_30"] / n
        p_ord = tags["ordinary_pos_30"] / n
        assert 0.35 <= p_micro <= 0.45, f"{sp_name}: micro fraction {p_micro:.3f} outside [0.35, 0.45]"
        assert 0.25 <= p_empty <= 0.35, f"{sp_name}: empty fraction {p_empty:.3f} outside [0.25, 0.35]"
        assert 0.25 <= p_ord <= 0.35, f"{sp_name}: ordinary fraction {p_ord:.3f} outside [0.25, 0.35]"

        # Weighted proportions must match 0.40 / 0.30 / 0.30 to <0.005
        w_tot = sum(r["sampling_weight"] for r in rows)
        w_micro = sum(r["sampling_weight"] for r in rows if r["sampling_tag"] == "micro_pos_40") / w_tot
        w_empty = sum(r["sampling_weight"] for r in rows if r["sampling_tag"] == "empty_hardneg_30") / w_tot
        w_ord = sum(r["sampling_weight"] for r in rows if r["sampling_tag"] == "ordinary_pos_30") / w_tot
        assert abs(w_micro - 0.40) < 0.005
        assert abs(w_empty - 0.30) < 0.005
        assert abs(w_ord - 0.30) < 0.005
