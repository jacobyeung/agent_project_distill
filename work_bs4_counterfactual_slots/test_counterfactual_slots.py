#!/usr/bin/env python3
"""Unit tests for BS4 #4 Counterfactual Slot-Use Probe (`work_bs4_counterfactual_slots/`).

Verifies:
  1. Zero room overlap (including ScanNet rescan prefix `sceneXXXX`) between `train_rooms` and `dev_twins`.
  2. Zero overlap with `K1-heldout` and ALL 6 canonical lab blocklists (`Stage2RoomExclusionGuard`).
  3. Zero tool telemetry leaks (`<geo>`, `<tool_response>`, `box_1000`, `slot_id`) across all prompts & answers.
  4. Exact twin pairing validity (180-deg chiral opposite quadrants, motion yaw exact sign flip,
     relative-size exact order swap, same scene & split for both twins).
  5. Deployable geometry (`da3_metric_exported == False`) & finite cached `SE(3)` slot tensors.
  6. Exact `O(3)` gravity-mirror & `SO(2)` yaw rotation mathematical invariants on `SE(3)` slots.
  7. Exact Step-0 `slot_gate == 0.0` identity in `GatedDualStreamSpatialDecoder` (changing slots causes exact 0.0 diff).
  8. Strict ZERO inference-time visual-evidence dropout (`model.eval()` drops 0 tokens and is 100% deterministic
     even if a caller erroneously passes `vis_drop_rate > 0`).
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest
import torch

ROOT = Path("/scratch/jjyeung/orch_home_distill")
WORK_DIR = ROOT / "work_bs4_counterfactual_slots"
CACHE_DIR = WORK_DIR / "cache"

for _p in (str(ROOT), str(WORK_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from spatial_v2.data_k1_local import (
    DEFAULT_EXCL_DIR,
    DEFAULT_FRAMES_ROOT,
    DEFAULT_MANIFEST_PATH,
    build_clean_k1_splits,
    canonical_room_keys,
)
from spatial_v2.stage2_data import Stage2RoomExclusionGuard, assert_no_tool_telemetry

from train_eval_counterfactual_slots import (
    CHIRAL_OPP_PERM,
    DecoderConfig,
    GatedDualStreamSpatialDecoder,
    MAX_OBJ_SLOTS,
    N_CAM_SLOTS,
    apply_o3_gravity_mirror_slots,
    apply_so2_yaw_rotation_slots,
    compute_mra,
)


def _load_cache_meta():
    manifest = json.loads((CACHE_DIR / "split_manifest.json").read_text())
    rows = json.loads((CACHE_DIR / "dataset_rows.json").read_text())
    pairs = json.loads((CACHE_DIR / "twin_pairs.json").read_text())
    return manifest, rows, pairs


def test_zero_room_and_rescan_overlap_between_train_and_dev_twins() -> None:
    manifest, rows, _ = _load_cache_meta()
    train_rooms = set(manifest["train_rooms"])
    dev_rooms = set(manifest["dev_twins_rooms"])

    assert len(train_rooms) >= 150
    assert len(dev_rooms) == 28
    assert len(train_rooms & dev_rooms) == 0, "Direct room overlap detected!"

    # Verify ScanNet rescan prefix (sceneXXXX) disjointness
    train_keys = set()
    for rm in train_rooms:
        train_keys.update(canonical_room_keys(rm, rm))
    dev_keys = set()
    for rm in dev_rooms:
        dev_keys.update(canonical_room_keys(rm, rm))
    assert len(train_keys & dev_keys) == 0, f"ScanNet rescan overlap: {train_keys & dev_keys}"

    # Verify every row's split label strictly matches its canonical_room
    for r in rows:
        rm = r["canonical_room"]
        if r["split"] == "dev_twins":
            assert rm in dev_rooms and rm not in train_rooms
        else:
            assert r["split"] == "train"
            assert rm in train_rooms and rm not in dev_rooms


def test_zero_heldout_and_6blocklist_leakage() -> None:
    manifest, rows, _ = _load_cache_meta()
    guard = Stage2RoomExclusionGuard(DEFAULT_EXCL_DIR)
    _, heldout_caps, _, _ = build_clean_k1_splits(DEFAULT_MANIFEST_PATH, DEFAULT_FRAMES_ROOT, DEFAULT_EXCL_DIR)

    heldout_keys = set()
    for c in heldout_caps:
        heldout_keys.update(canonical_room_keys(c.canonical, c.room))

    assert manifest["stage1b_geom_v3_summary"]["da3_metric_exported"] is False

    seen_caps = set()
    for r in rows:
        sc = r["canonical_scene"]
        rm = r["canonical_room"]
        if sc not in seen_caps:
            hits = guard.hits_for_capture(sc, rm)
            assert hits == [], f"Blocklist hit for {sc}/{rm}: {hits}"
            assert not (canonical_room_keys(sc, rm) & heldout_keys), f"K1-heldout leak: {sc}/{rm}"
            seen_caps.add(sc)
        assert_no_tool_telemetry(r["prompt"], "prompt")
        assert_no_tool_telemetry(str(r["canonical_answer"]), "canonical_answer")


def test_exact_twin_pairing_validity() -> None:
    _, rows, pairs = _load_cache_meta()
    assert len(pairs) >= 1500
    dev_pairs = [p for p in pairs if p["split"] == "dev_twins"]
    assert len(dev_pairs) >= 200

    for p in pairs:
        ra = rows[p["idx_a"]]
        rb = rows[p["idx_b"]]
        assert ra["split"] == rb["split"] == p["split"]
        assert ra["canonical_scene"] == rb["canonical_scene"] == p["canonical_scene"]
        assert ra["canonical_room"] == rb["canonical_room"] == p["canonical_room"]

        tt = p["twin_type"]
        if tt == "chiral_180":
            assert ra["task_family"] == "chiral_direction_toward"
            assert rb["task_family"] == "chiral_direction_away"
            assert CHIRAL_OPP_PERM[ra["target_cls"]] == rb["target_cls"]
            bt = float(ra["meta"]["bearing_deg"])
            ba = float(rb["meta"]["bearing_deg"])
            ang = abs(((bt - ba + 180.0) % 360.0) - 180.0)
            assert abs(ang - 180.0) < 0.25
        elif tt == "motion_yaw_reversal":
            assert ra["head_type"] == rb["head_type"] == "motion_yaw_2way"
            assert ra["target_cls"] == 1 - rb["target_cls"]
            assert abs(float(ra["meta"]["yaw_deg"]) + float(rb["meta"]["yaw_deg"])) < 1e-4
            assert ra["contact_frames_0idx"] == list(reversed(rb["contact_frames_0idx"]))
        elif tt == "rel_size_swap":
            assert ra["head_type"] == rb["head_type"] == "rel_size_2way"
            assert ra["target_cls"] == 1 - rb["target_cls"]
            assert ra["meta"]["obj_a"] == rb["meta"]["obj_b"]
            assert ra["meta"]["obj_b"] == rb["meta"]["obj_a"]
        elif tt == "multi_instance_disambig":
            assert ra["task_family"] == rb["task_family"] == "multi_instance_disambig"
            assert ra["meta"]["first_frame_1idx"] != rb["meta"]["first_frame_1idx"]
        else:
            raise AssertionError(f"Unexpected twin_type: {tt}")


def test_cached_se3_slots_finite_and_valid() -> None:
    bundle = torch.load(CACHE_DIR / "scene_se3_slots.pt", map_location="cpu", weights_only=False)
    assert len(bundle["scenes"]) == 213
    for cid, sc in bundle["scenes"].items():
        assert sc["n_obj"] >= 1, f"Scene {cid} has 0 object slots"
        for key in ("obj_mu_world", "obj_cov_world", "obj_cov_inv", "obj_extent_3d", "obj_temporal", "cam_slots"):
            t = sc[key]
            assert torch.isfinite(t).all(), f"Non-finite {key} in {cid}"


def test_o3_mirror_and_so2_rotation_exact_geometry() -> None:
    torch.manual_seed(7)
    mu = torch.randn(4, MAX_OBJ_SLOTS, 3)
    cam = torch.randn(4, N_CAM_SLOTS, 16)
    # Normalize fwd vector & set exact sin/cos yaw
    fwd = cam[..., 3:6]
    yaw = torch.atan2(fwd[..., 1], fwd[..., 0])
    cam[..., 12] = torch.sin(yaw)
    cam[..., 13] = torch.cos(yaw)

    # Pairwise distances must be exact invariants under BOTH SO(2) rotation and O(3) mirror
    d_orig = torch.cdist(mu, mu, compute_mode="donot_use_mm_for_euclid_dist")
    ang = torch.tensor([0.3, -1.2, 2.4, -0.7])
    mu_r, cam_r = apply_so2_yaw_rotation_slots(mu, cam, ang)
    assert torch.allclose(torch.cdist(mu_r, mu_r, compute_mode="donot_use_mm_for_euclid_dist"), d_orig, atol=1e-5)
    assert torch.allclose(mu_r[..., 2], mu[..., 2], atol=1e-6)

    mu_m, cam_m = apply_o3_gravity_mirror_slots(mu, cam)
    assert torch.allclose(torch.cdist(mu_m, mu_m, compute_mode="donot_use_mm_for_euclid_dist"), d_orig, atol=1e-5)
    # Double mirror is exact identity
    mu_mm, cam_mm = apply_o3_gravity_mirror_slots(mu_m, cam_m)
    assert torch.allclose(mu_mm, mu, atol=1e-6)
    assert torch.allclose(cam_mm, cam, atol=1e-6)
    # Mirror negates 2D cross product (chiral left <-> right) while preserving dot product (front/back)
    h = mu[:, 1, :2] - mu[:, 0, :2]
    v = mu[:, 2, :2] - mu[:, 0, :2]
    hm = mu_m[:, 1, :2] - mu_m[:, 0, :2]
    vm = mu_m[:, 2, :2] - mu_m[:, 0, :2]
    dot_orig = (h * v).sum(dim=-1)
    dot_mir = (hm * vm).sum(dim=-1)
    cross_orig = h[:, 0] * v[:, 1] - h[:, 1] * v[:, 0]
    cross_mir = hm[:, 0] * vm[:, 1] - hm[:, 1] * vm[:, 0]
    assert torch.allclose(dot_mir, dot_orig, atol=1e-5)
    assert torch.allclose(cross_mir, -cross_orig, atol=1e-5)


def test_step0_slot_gate_identity_and_zero_inference_dropout() -> None:
    torch.manual_seed(11)
    cfg = DecoderConfig(d_model=64, slot_dim=64, n_heads=4, n_layers=4, n_slot_rel_layers=1, d_txt_in=32, d_vis_in=16)
    model = GatedDualStreamSpatialDecoder(cfg)

    # 1. Verify exact Step-0 slot_gate == 0.0 identity: drastically altering slots gives EXACT 0.0 diff!
    gates = model.slot_gate_values()
    assert all(abs(v) == 0.0 for v in gates.values())
    model.eval()

    B = 3
    inp = dict(
        prompt_toks=torch.randn(B, 12, 32),
        prompt_lens=torch.tensor([12, 8, 5]),
        vis_feats=torch.randn(B, 6, 16, 16),
        obj_valid=torch.ones(B, MAX_OBJ_SLOTS, dtype=torch.bool),
        obj_mu=torch.randn(B, MAX_OBJ_SLOTS, 3),
        obj_cov_inv=torch.randn(B, MAX_OBJ_SLOTS, 4),
        obj_ext=torch.rand(B, MAX_OBJ_SLOTS, 3),
        obj_temp=torch.rand(B, MAX_OBJ_SLOTS, 5),
        obj_vis=torch.randn(B, MAX_OBJ_SLOTS, 16),
        obj_txt=torch.randn(B, MAX_OBJ_SLOTS, 32),
        cam_slots=torch.randn(B, N_CAM_SLOTS, 16),
        cam_contact=torch.zeros(B, N_CAM_SLOTS, 2),
    )
    out1 = model(**inp)
    inp_pert = dict(inp)
    inp_pert["obj_mu"] = torch.randn(B, MAX_OBJ_SLOTS, 3) * 100.0
    inp_pert["cam_slots"] = torch.randn(B, N_CAM_SLOTS, 16) * 100.0
    out2 = model(**inp_pert)
    for k in out1:
        assert torch.max(torch.abs(out1[k] - out2[k])).item() == 0.0, f"Step-0 gate identity broken on {k}!"

    # 2. Verify STRICT ZERO inference-time visual-evidence dropout even if vis_drop_rate=0.5 is passed in eval mode!
    out_eval_a = model(**inp, vis_drop_rate=0.5, vis_drop_apply_prob=1.0)
    assert model._last_dropped_vis_tokens == 0
    out_eval_b = model(**inp, vis_drop_rate=0.0, vis_drop_apply_prob=0.0)
    assert model._last_dropped_vis_tokens == 0
    for k in out_eval_a:
        assert torch.equal(out_eval_a[k], out_eval_b[k]), f"Eval mode non-deterministic or dropped visual tokens on {k}!"

    # 3. Verify training mode DOES apply bounded visual-evidence dropout when requested
    model.train()
    _ = model(**inp, vis_drop_rate=0.20, vis_drop_apply_prob=1.0)
    assert model._last_dropped_vis_tokens > 0
    # And never drops all tokens on any example
    assert model._last_dropped_vis_tokens < B * 96


def test_mra_scoring_exact() -> None:
    assert compute_mra(2.0, 2.0) == 1.0
    assert compute_mra(2.0, 10.0) == 0.0  # 80% error > 50%
    # 12% rel error: passes 0.50..0.85 (8/10 thresholds), fails 0.90 (10%) and 0.95 (5%)
    assert abs(compute_mra(1.12, 1.0) - 0.8) < 1e-9
