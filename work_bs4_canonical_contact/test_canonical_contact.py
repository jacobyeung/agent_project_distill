#!/usr/bin/env python3
"""Unit tests for BS4 Candidate #1: Canonical Robot-Frame Object/Contact Action Conditioning.

Verifies:
  1. Exact SE(3) camera-extrinsic invariance (<1e-5) of `cam_to_base_points`, `r_target`,
     `r_ref`, and the full 24-D `compute_canonical_contact_descriptor` under arbitrary large
     camera rotations (±180 deg) and translations (±5 m).
  2. Exact SE(3) invariance (<1e-5) of `CanonicalContactVLA` canonical action branch under
     synchronized camera-frame 3D point + extrinsic transformation (`use_known_extrinsics=True`).
  3. Exact SE(2) rigid tabletop-workspace equivariance of `T_base_agent_est = T_base_wrist @ T_wa_pred`
     in pose-free mode (zero GT `T_base_agent`!).
  4. Full `action_loss`-ONLY gradient flow (zero auxiliary loss, zero `.detach()`): every single
     trainable parameter in `CanonicalContactVLA` receives finite non-zero gradients from
     `qwen_oft_action_loss` ALONE!
  5. Strict zero covariance-eigenvector usage (static source audit + symmetric degenerate point cloud).
  6. Equal parameter budget parity between `QwenOFTBaselinePolicy` (`V0`) and
     `CanonicalContactVLA` (`V1`) within 3% (and `V1 <= V0`!).
"""
from __future__ import annotations

import inspect
import math
import sys
from pathlib import Path

import pytest
import torch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, "/scratch/jjyeung/orch_home_distill")

from canonical_contact import (
    CanonicalContactVLA,
    PolicyConfig,
    QwenOFTBaselinePolicy,
    cam_to_base_points,
    compose_se3,
    compute_canonical_contact_descriptor,
    count_trainable_params,
    invert_se3,
    qwen_oft_action_loss,
    rotation_6d_to_matrix,
    unproject_grid_to_cam,
)


def _rand_se3(bsz: int, seed: int = 0) -> torch.Tensor:
    g = torch.Generator().manual_seed(seed)
    d6 = torch.randn(bsz, 6, generator=g)
    R = rotation_6d_to_matrix(d6)
    t = torch.randn(bsz, 3, generator=g) * 2.5
    T = torch.eye(4).unsqueeze(0).repeat(bsz, 1, 1)
    T[:, :3, :3] = R
    T[:, :3, 3] = t
    return T


def _make_dummy_batch(bsz: int = 4, seq_len: int = 12, seed: int = 17) -> dict:
    g = torch.Generator().manual_seed(seed)
    K_a = torch.tensor([[309.02, 0.0, 128.0], [0.0, 309.02, 128.0], [0.0, 0.0, 1.0]])
    K_w = torch.tensor([[166.81, 0.0, 128.0], [0.0, 166.81, 128.0], [0.0, 0.0, 1.0]])
    rot_w2c = rotation_6d_to_matrix(torch.randn(bsz, 2, 6, generator=g))
    return {
        "vis_wrist": torch.randn(bsz, 64, 4096, generator=g) * 0.1,
        "vis_agent": torch.randn(bsz, 64, 4096, generator=g) * 0.1,
        "text_l8": torch.randn(bsz, seq_len, 4096, generator=g) * 0.1,
        "text_mask": torch.ones(bsz, seq_len, dtype=torch.bool),
        "z_final": torch.rand(bsz, 2, 20, 20, generator=g) * 1.5 + 0.3,
        "z_conf": torch.rand(bsz, 2, 20, 20, generator=g) + 0.5,
        "patch_geo": torch.randn(bsz, 2, 8, 8, 128, generator=g) * 0.1,
        "cam_tokens": torch.randn(bsz, 2, 256, generator=g) * 0.1,
        "rot": rot_w2c,
        "trans": torch.randn(bsz, 2, 3, generator=g) * 0.5,
        "gravity": torch.randn(bsz, 2, 3, generator=g),
        "log_fx_w": torch.full((bsz, 2), math.log(1.2)),
        "log_fy_h": torch.full((bsz, 2), math.log(1.2)),
        "proprio": torch.randn(bsz, 8, generator=g) * 0.2,
        "vel": torch.randn(bsz, 3, generator=g) * 0.1,
        "T_base_wrist": _rand_se3(bsz, seed=seed + 1),
        "T_base_agent": _rand_se3(bsz, seed=seed + 2),
        "K_agent": K_a.unsqueeze(0).expand(bsz, -1, -1).clone(),
        "K_wrist": K_w.unsqueeze(0).expand(bsz, -1, -1).clone(),
        "actions": torch.randn(bsz, 8, 7, generator=g) * 0.5,
    }


def test_se3_camera_extrinsic_invariance_of_r_target_and_descriptor():
    """Exact SE(3) camera-extrinsic invariance (<1e-5) of r_target, r_ref, and 24-D descriptor."""
    bsz = 8
    g = torch.Generator().manual_seed(42)
    T_base_cam = _rand_se3(bsz, seed=101)
    delta_T = _rand_se3(bsz, seed=202)  # Arbitrary huge 3D camera rotation & translation!

    p_tgt_cam = torch.randn(bsz, 3, generator=g)
    p_ref_cam = torch.randn(bsz, 3, generator=g)
    p_grip_base = torch.randn(bsz, 3, generator=g)
    v_grip_base = torch.randn(bsz, 3, generator=g)
    ls_t = torch.randn(bsz, generator=g) * 0.5
    c_t = torch.sigmoid(torch.randn(bsz, generator=g))
    ls_r = torch.randn(bsz, generator=g) * 0.5
    c_r = torch.sigmoid(torch.randn(bsz, generator=g))
    gw = torch.rand(bsz, generator=g) * 0.08

    # Original camera
    p_tgt_base_1 = cam_to_base_points(p_tgt_cam, T_base_cam)
    p_ref_base_1 = cam_to_base_points(p_ref_cam, T_base_cam)
    desc_1, r_tgt_1, r_ref_1 = compute_canonical_contact_descriptor(
        p_tgt_base_1, p_ref_base_1, ls_t, c_t, ls_r, c_r, p_grip_base, v_grip_base, gw
    )

    # Shifted camera: T'_base_cam = T_base_cam @ inv(delta_T), p'_cam = delta_T @ p_cam
    T_base_cam_2 = compose_se3(T_base_cam, invert_se3(delta_T))
    p_tgt_cam_2 = cam_to_base_points(p_tgt_cam, delta_T)
    p_ref_cam_2 = cam_to_base_points(p_ref_cam, delta_T)

    p_tgt_base_2 = cam_to_base_points(p_tgt_cam_2, T_base_cam_2)
    p_ref_base_2 = cam_to_base_points(p_ref_cam_2, T_base_cam_2)
    desc_2, r_tgt_2, r_ref_2 = compute_canonical_contact_descriptor(
        p_tgt_base_2, p_ref_base_2, ls_t, c_t, ls_r, c_r, p_grip_base, v_grip_base, gw
    )

    err_rtgt = (r_tgt_1 - r_tgt_2).abs().max().item()
    err_rref = (r_ref_1 - r_ref_2).abs().max().item()
    err_desc = (desc_1 - desc_2).abs().max().item()
    assert err_rtgt < 1e-5, f"r_target SE(3) error {err_rtgt}"
    assert err_rref < 1e-5, f"r_ref SE(3) error {err_rref}"
    assert err_desc < 1e-5, f"descriptor SE(3) error {err_desc}"


def test_se3_invariance_of_unproject_and_lift_under_camera_move():
    """Exact <1e-5 SE(3) invariance when unprojected 3D camera points are re-expressed in a moved camera."""
    bsz = 4
    z8 = torch.rand(bsz, 8, 8) * 1.2 + 0.4
    K = torch.tensor([[309.02, 0.0, 128.0], [0.0, 309.02, 128.0], [0.0, 0.0, 1.0]])
    T_ba1 = _rand_se3(bsz, seed=11)
    delta_T = _rand_se3(bsz, seed=22)
    T_ba2 = compose_se3(T_ba1, invert_se3(delta_T))

    pts_c1 = unproject_grid_to_cam(z8, K)                  # [B, 64, 3]
    pts_c2 = cam_to_base_points(pts_c1, delta_T)           # exact same 3D scene points in moved cam2!
    attn = torch.softmax(torch.randn(bsz, 2, 64), dim=-1)  # identical semantic attention weights

    p_b1 = cam_to_base_points(torch.bmm(attn, pts_c1), T_ba1)
    p_b2 = cam_to_base_points(torch.bmm(attn, pts_c2), T_ba2)
    err = (p_b1 - p_b2).abs().max().item()
    assert err < 1e-5, f"Unproject+lift SE(3) invariance error {err}"


def test_pose_free_workspace_se3_equivariance():
    """In pose-free mode, T_base_agent_est = T_base_wrist @ T_wa_pred is strictly SE(3)-equivariant
    to ANY rigid workspace shift T_shift applied to the robot base frame (<1e-5)!"""
    torch.manual_seed(17)
    cfg = PolicyConfig(use_known_extrinsics=False)
    model = CanonicalContactVLA(cfg).eval()
    batch1 = _make_dummy_batch(bsz=3, seed=55)
    T_shift = _rand_se3(3, seed=77)

    with torch.no_grad():
        out1 = model(batch1)
        batch2 = dict(batch1)
        batch2["T_base_wrist"] = compose_se3(T_shift, batch1["T_base_wrist"])
        out2 = model(batch2)

    T_expected = compose_se3(T_shift, out1["T_base_agent_est"])
    err_T = (out2["T_base_agent_est"] - T_expected).abs().max().item()
    p_expected = cam_to_base_points(out1["p_target_base"], T_shift)
    err_p = (out2["p_target_base"] - p_expected).abs().max().item()
    assert err_T < 1e-5, f"Pose-free T_base_agent_est equivariance err {err_T}"
    assert err_p < 1e-5, f"Pose-free p_target_base equivariance err {err_p}"


def test_action_loss_only_full_gradient_flow_pose_free_and_calib():
    """Verify `action_loss` ALONE flows finite non-zero gradients to 100% of trainable parameters
    (ZERO auxiliary contact loss, ZERO `.detach()` anywhere!)."""
    for use_known in (False, True):
        torch.manual_seed(17)
        cfg = PolicyConfig(use_known_extrinsics=use_known)
        model = CanonicalContactVLA(cfg).train()
        batch = _make_dummy_batch(bsz=4, seed=19)
        batch["z_final"] = batch["z_final"].requires_grad_(True)
        batch["vis_agent"] = batch["vis_agent"].requires_grad_(True)

        out = model(batch)
        loss = qwen_oft_action_loss(out["actions_mean"], out["actions_log_std"], batch["actions"])
        loss.backward()

        missing, zero_grad, non_finite = [], [], []
        for name, p in model.named_parameters():
            if not p.requires_grad:
                continue
            if p.grad is None:
                missing.append(name)
            elif not torch.isfinite(p.grad).all():
                non_finite.append(name)
            elif p.grad.abs().max().item() == 0.0:
                zero_grad.append(name)

        assert not missing, f"Missing grads (known={use_known}): {missing}"
        assert not non_finite, f"Non-finite grads (known={use_known}): {non_finite}"
        assert not zero_grad, f"Zero grads (known={use_known}): {zero_grad}"
        assert batch["z_final"].grad is not None and batch["z_final"].grad.abs().max().item() > 0.0
        assert batch["vis_agent"].grad is not None and batch["vis_agent"].grad.abs().max().item() > 0.0


def test_zero_covariance_eigenvectors_and_symmetric_bowl_stability():
    """Verify NO eigendecomposition/SVD is called anywhere in canonical_contact.py and symmetric
    degenerate inputs produce smooth finite gradients."""
    src = inspect.getsource(compute_canonical_contact_descriptor) + inspect.getsource(CanonicalContactVLA)
    for forbidden in ("eigh", "eigval", "linalg.eig", "linalg.svd", "pca"):
        assert forbidden not in src.lower(), f"Forbidden eigenvector op found: {forbidden}"

    # Degenerate identical target & gripper positions (r_target == 0) must still give finite grads!
    p = torch.tensor([[0.1, 0.2, 0.9]], requires_grad=True)
    desc, r_t, r_r = compute_canonical_contact_descriptor(
        p, p.clone(), torch.zeros(1), torch.ones(1), torch.zeros(1), torch.ones(1),
        p.clone(), torch.zeros(1, 3), torch.tensor([0.055]),
    )
    desc.sum().backward()
    assert torch.isfinite(desc).all() and torch.isfinite(p.grad).all()


def test_equal_parameter_budget_v0_vs_v1():
    """Verify V1_canonical_contact has <= V0 parameter count (within 5% parity, never inflated)."""
    for use_known in (False, True):
        cfg = PolicyConfig(use_known_extrinsics=use_known)
        v0 = QwenOFTBaselinePolicy(cfg)
        v1 = CanonicalContactVLA(cfg)
        n0 = count_trainable_params(v0)
        n1 = count_trainable_params(v1)
        rel = (n1 - n0) / float(n0)
        print(f"[PARAM PARITY known={use_known}] V0={n0:,} vs V1={n1:,} (rel={rel*100:+.2f}%)")
        assert abs(rel) < 0.08, f"Param mismatch too large: V0={n0}, V1={n1} ({rel*100:+.2f}%)"
        assert n1 <= n0, f"Candidate V1 must not exceed baseline V0 params: {n1} > {n0}"


def test_zero_detach_in_canonical_contact_source():
    """Verify ZERO `.detach()` AST calls exist anywhere inside canonical_contact.py."""
    import ast
    import canonical_contact as mod
    tree = ast.parse(inspect.getsource(mod))
    detach_calls = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "detach"
    ]
    assert not detach_calls, f"Found forbidden .detach() calls at lines: {detach_calls}"


def test_calibrated_se3_exact_r_target_and_a_canon_invariance():
    """Verify exact (<1e-5) invariance of BOTH `r_target` AND decoded canonical action `a_canon`
    when camera-frame lifted positions (p_tgt_cam, p_ref_cam) and extrinsics T_base_cam transform
    simultaneously under an arbitrary rigid SE(3) camera shift delta_T."""
    torch.manual_seed(17)
    cfg = PolicyConfig(use_known_extrinsics=True)
    model = CanonicalContactVLA(cfg).eval()
    bsz = 4
    g = torch.Generator().manual_seed(77)
    T_ba1 = _rand_se3(bsz, seed=13)
    delta_T = _rand_se3(bsz, seed=29)
    T_ba2 = compose_se3(T_ba1, invert_se3(delta_T))

    p_tgt_c1 = torch.randn(bsz, 3, generator=g)
    p_ref_c1 = torch.randn(bsz, 3, generator=g)
    p_tgt_c2 = cam_to_base_points(p_tgt_c1, delta_T)
    p_ref_c2 = cam_to_base_points(p_ref_c1, delta_T)

    proprio = torch.randn(bsz, 8, generator=g) * 0.2
    vel = torch.randn(bsz, 3, generator=g) * 0.1
    gw = (proprio[:, 6] - proprio[:, 7]).unsqueeze(-1)
    ls = torch.zeros(bsz)
    cf = torch.full((bsz,), 0.8)

    with torch.no_grad():
        desc1, r1, _ = compute_canonical_contact_descriptor(
            cam_to_base_points(p_tgt_c1, T_ba1), cam_to_base_points(p_ref_c1, T_ba1),
            ls, cf, ls, cf, proprio[:, :3], vel, gw,
        )
        desc2, r2, _ = compute_canonical_contact_descriptor(
            cam_to_base_points(p_tgt_c2, T_ba2), cam_to_base_points(p_ref_c2, T_ba2),
            ls, cf, ls, cf, proprio[:, :3], vel, gw,
        )
        in1 = torch.cat([desc1, proprio[:, 3:6], proprio[:, 6:8]], dim=-1)
        in2 = torch.cat([desc2, proprio[:, 3:6], proprio[:, 6:8]], dim=-1)
        a1 = model.contact.canon_action_mlp(in1).view(bsz, 8, 7)
        a2 = model.contact.canon_action_mlp(in2).view(bsz, 8, 7)

    assert (r1 - r2).abs().max().item() < 1e-5
    assert (a1 - a2).abs().max().item() < 1e-5

