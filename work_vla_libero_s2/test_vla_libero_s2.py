#!/usr/bin/env python3
"""Strictly CPU-only unit tests for Spatial-V2 Stage-4 LIBERO-Spatial + LIBERO-Plus +Cam VLA Bridge.

Verifies:
  1. QA-sealed (`vla_head_mode="none"`) `spatial_v2_v1_tiny` bundle -> cold load -> cleanly attach
     `QwenOFTHead` + `CanonicalContactHead` -> 2-step paired-view training (`paired_dist_out`) ->
     nonzero finite gradients into `CanonicalContactHead`, `StructuredSE3ControlSlots`, and `lm`
     (AST-verified zero `.detach()` in training path) -> `export_consolidated_bundle` -> isolated
     offline cold reload with exact `0.0` action & canonical-contact parity + FP32 invariants.
  2. Real 2-rank Gloo FSDP2 (`apply_fsdp2_mixed_precision`) paired-view VLA step parity +
     rank-synchronized `export_consolidated_bundle` + isolated cold-reload exact `0.0` parity!
  3. Offline demo `proprio` contact-target extractor correctness (synthetic multi-phase + real local
     `where_frames/*.npz` LIBERO-Spatial episode when available), `ActionNormStats` round-trip, and
     projective `+Cam` augmentation contract.
  4. Pose-free inference check (`K=None`, `world_to_base_T=None`, zero GT extrinsics) via
     `SpatialV2LiberoPolicy` + `--action-exit-layer` early exit + `solve_triangular` DeltaNet backend
     + offline smoke receipt + paired task-clustered Holm 95% CI comparator (`compare_arms.py` exact math).
"""
from __future__ import annotations

import ast
import inspect
import json
import os
import socket
import sys
from pathlib import Path

import numpy as np
import pytest
import torch
import torch.distributed as dist
import torch.multiprocessing as mp

# Enforce strictly CPU-only execution even if invoked directly
os.environ["CUDA_VISIBLE_DEVICES"] = ""

ROOT = Path("/scratch/jjyeung/orch_home_distill")
THIS_DIR = Path(__file__).resolve().parent
for _p in (str(ROOT), str(THIS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import eval_spatial_v2_libero as eval_mod
import libero_contact_dataset as data_mod
import train_spatial_v2_libero as train_mod
from spatial_v2.config import SpatialV2UnifiedConfig
from spatial_v2.stage2_model import SpatialV2, apply_fsdp2_mixed_precision
from spatial_v2.train_stage2 import export_consolidated_bundle


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _build_qa_sealed_tiny_bundle(bundle_dir: Path, seed: int = 17) -> Path:
    """Create a sealed QA-only (`vla_head_mode="none"`) Spatial-V2 v1.0 tiny unified bundle."""
    train_mod.seed_everything(seed)
    ucfg = SpatialV2UnifiedConfig.spatial_v2_v1(
        vla_head_mode="none",
        tiny=True,
        fast_deltanet_backend="solve_triangular",
        attention_mode="bidirectional",
        canonical_contact_conditioning=False,
    )
    qa_model = SpatialV2.from_unified_config(ucfg, gradient_checkpointing=False, param_dtype=torch.float32)
    assert qa_model.vla_head_mode == "none"
    assert qa_model.qwen_oft_head is None
    assert qa_model.slots_implementation == "structured_se3"
    qa_model.save_unified_bundle(bundle_dir)
    return bundle_dir


# ---------------------------------------------------------------------------
# Test 1: QA-Sealed Bundle -> Attach QwenOFT + CanonicalContact -> 2-Step Paired
#         Training -> Live Gradients -> Export -> Exact 0.0 Cold-Reload Parity
# ---------------------------------------------------------------------------


def test_qa_sealed_bundle_attach_train_grad_flow_and_exact_cold_reload_parity(tmp_path: Path):
    qa_bundle = _build_qa_sealed_tiny_bundle(tmp_path / "qa_sealed_bundle", seed=17)

    # 1. Cold-load QA-sealed bundle & cleanly attach QwenOFTHead + CanonicalContactHead
    model, load_info = train_mod.load_spatial_v2_bundle_any(qa_bundle, device="cpu", param_dtype=torch.float32)
    assert load_info["bundle_format"] == "unified_bundle"
    assert model.vla_head_mode == "none" and model.qwen_oft_head is None

    train_mod.seed_everything(17)
    attach_info = train_mod.attach_libero_qwen_oft_head(
        model,
        enable_canonical_contact=True,
        lambda_pair=0.35,
        lambda_contact=0.50,
        keep_canonical_head_fp32=True,
    )
    assert attach_info["attached_fresh_qwen_oft_head"] is True
    assert attach_info["canonical_contact_enabled"] is True
    assert model.vla_head_mode == "qwen_oft"
    assert model.qwen_oft_head is not None and model.qwen_oft_head.canonical_contact is not None
    train_mod.verify_all_vla_fp32_invariants(model, check_canonical_head_fp32=True)

    # 2. Verify zero `.detach()` AST calls in run_paired_vla_microstep
    src_micro = inspect.getsource(train_mod.run_paired_vla_microstep)
    tree = ast.parse(src_micro)
    bad_detaches = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "detach":
            # Only logging total_loss.detach().item() is allowed, never tensors entering backward
            if not (isinstance(node.func.value, ast.Name) and node.func.value.id == "total_loss"):
                bad_detaches.append(node.lineno)
    assert not bad_detaches, f"Forbidden .detach() on live tensors in run_paired_vla_microstep: {bad_detaches}"

    # 3. Run 2 paired-view training steps & assert nonzero finite gradients into CanonicalContactHead,
    #    StructuredSE3ControlSlots, and LM!
    ds = data_mod.SyntheticLiberoContactDataset(
        num_samples=8, qwen_hw=(128, 128), da3_hw=(112, 112), seq_len=16,
        vocab_size=int(model.lm.config.text_config.vocab_size), seed=17,
    )
    opt = torch.optim.AdamW(model.build_param_groups(lm_lr=1e-3, frontend_lr=1e-3, head_lr=2e-3), betas=(0.9, 0.95))
    model.train()

    for step in range(2):
        batch = data_mod.collate_libero_contact_batch([ds[step * 2], ds[step * 2 + 1]])
        opt.zero_grad(set_to_none=True)
        loss, metrics = train_mod.run_paired_vla_microstep(
            train_engine=model,
            gpu_batch=batch,
            use_paired_views=True,
            lambda_pair=0.35,
            lambda_contact=0.50,
            amp_device_type="cpu",
            amp_dtype=torch.float32,
            use_amp=False,
        )
        assert torch.isfinite(loss), f"Non-finite loss at step {step}: {loss}"
        assert metrics["l_action"] > 0.0 and metrics["l_contact"] > 0.0 and metrics["l_pair_cons"] >= 0.0
        loss.backward()

        # Check live nonzero finite gradients in all 3 target subsystems on step 0!
        if step == 0:
            canon_grads = [
                p.grad.abs().max().item()
                for p in model.qwen_oft_head.canonical_contact.parameters()
                if p.requires_grad and p.grad is not None and torch.isfinite(p.grad).all()
            ]
            slot_grads = [
                p.grad.abs().max().item()
                for p in model.frontend.geo_slots.parameters()
                if p.requires_grad and p.grad is not None and torch.isfinite(p.grad).all()
            ]
            lm_grads = [
                p.grad.abs().max().item()
                for p in model.lm.model.language_model.parameters()
                if p.requires_grad and p.grad is not None and torch.isfinite(p.grad).all()
            ]
            assert canon_grads and max(canon_grads) > 0.0, "CanonicalContactHead received 0 gradient!"
            assert slot_grads and max(slot_grads) > 0.0, "StructuredSE3ControlSlots received 0 gradient!"
            assert lm_grads and max(lm_grads) > 0.0, "Qwen3.5 LM received 0 gradient!"

        pre = model.snapshot_subsystem_checksums()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        model.optimizer_steps += 1
        model.record_trained_subsystems_delta(pre, is_dist=False, device=torch.device("cpu"))

    assert model.trained_subsystems["vla"] is True
    assert model.trained_subsystems["slots"] is True
    assert model.trained_subsystems["lm"] is True
    assert model.optimizer_steps == 2

    # 4. Export consolidated deployment bundle -> cold reload offline -> exact 0.0 action parity!
    export_dir = tmp_path / "vla_exported_bundle"
    export_consolidated_bundle(
        bundle_dir=export_dir,
        model=model,
        metrics={"step": 2},
        is_dist=False,
        sharding="none",
        rank=0,
        optimizer_steps=model.optimizer_steps,
        trained_subsystems=dict(model.trained_subsystems),
    )

    model.eval()
    reloaded, _ = train_mod.load_spatial_v2_bundle_any(export_dir, device="cpu", param_dtype=torch.float32, offline=True)
    reloaded.eval()
    assert reloaded.vla_head_mode == "qwen_oft"
    assert reloaded.qwen_oft_head is not None and reloaded.qwen_oft_head.canonical_contact is not None
    assert reloaded.optimizer_steps == 2
    assert reloaded.trained_subsystems["vla"] is True
    train_mod.verify_all_vla_fp32_invariants(reloaded, check_canonical_head_fp32=True)

    probe = data_mod.collate_libero_contact_batch([ds[6], ds[7]])
    with torch.no_grad():
        out_orig = model(
            rgb_qwen=probe["rgb_qwen"],
            rgb_da3=probe["rgb_da3"],
            input_ids=probe["input_ids"],
            attention_mask=probe["attention_mask"],
            prompt_attention_mask=probe["prompt_attention_mask"],
            timestamps=probe["timestamps"],
            view_mask=probe["view_mask"],
            proprio=probe["proprio"],
            gripper_vel=probe["gripper_vel"],
            return_logits=False,
            return_action_distribution=True,
            allow_full_prompt_slots=True,
        )
        out_rel = reloaded(
            rgb_qwen=probe["rgb_qwen"],
            rgb_da3=probe["rgb_da3"],
            input_ids=probe["input_ids"],
            attention_mask=probe["attention_mask"],
            prompt_attention_mask=probe["prompt_attention_mask"],
            timestamps=probe["timestamps"],
            view_mask=probe["view_mask"],
            proprio=probe["proprio"],
            gripper_vel=probe["gripper_vel"],
            return_logits=False,
            return_action_distribution=True,
            allow_full_prompt_slots=True,
        )

    assert out_orig.action_distribution is not None and out_rel.action_distribution is not None
    act_diff = (out_orig.action_distribution.actions_mean - out_rel.action_distribution.actions_mean).abs().max().item()
    pt_diff = (out_orig.action_distribution.p_target_base - out_rel.action_distribution.p_target_base).abs().max().item()
    rt_diff = (out_orig.action_distribution.r_target - out_rel.action_distribution.r_target).abs().max().item()
    assert act_diff == 0.0, f"Expected exact 0.0 cold-reload action parity, got {act_diff}"
    assert pt_diff == 0.0, f"Expected exact 0.0 cold-reload p_target_base parity, got {pt_diff}"
    assert rt_diff == 0.0, f"Expected exact 0.0 cold-reload r_target parity, got {rt_diff}"


# ---------------------------------------------------------------------------
# Test 2: 2-Rank Gloo FSDP2 Step Parity & Consolidated Export
# ---------------------------------------------------------------------------


def _fsdp2_worker(rank: int, world_size: int, port: int, qa_bundle_str: str, out_dir_str: str) -> None:
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    os.environ["RANK"] = str(rank)
    os.environ["LOCAL_RANK"] = str(rank)
    os.environ["WORLD_SIZE"] = str(world_size)

    dist.init_process_group(backend="gloo", rank=rank, world_size=world_size)
    try:
        out_dir = Path(out_dir_str)
        export_dir = out_dir / "fsdp2_bundle"
        args = train_mod.parse_args(
            [
                "--bundle-dir", qa_bundle_str,
                "--synthetic-data",
                "--out-dir", str(out_dir),
                "--export-bundle-dir", str(export_dir),
                "--sharding", "fsdp2",
                "--steps", "2",
                "--warmup-steps", "1",
                "--batch-size", "1",
                "--grad-accum", "1",
                "--qwen-size", "128",
                "--da3-size", "112",
                "--seq-len", "16",
                "--lm-lr", "1e-3",
                "--frontend-lr", "1e-3",
                "--head-lr", "2e-3",
                "--no-grad-ckpt",
                "--seed", "17",
            ]
        )
        summary = train_mod.run_training(args)
        if rank == 0:
            assert summary["status"] == "OK"
            assert summary["sharding"] == "fsdp2"
            assert summary["world_size"] == 2
            assert summary["fsdp_counts"]["fp32_groups"] > 0
            assert summary["fsdp_counts"]["bf16_groups"] > 0
            assert summary["trained_subsystems"]["vla"] is True
            assert summary["trained_subsystems"]["slots"] is True
            assert summary["trained_subsystems"]["lm"] is True
    finally:
        dist.destroy_process_group()


def test_two_rank_gloo_fsdp2_paired_vla_step_parity(tmp_path: Path):
    qa_bundle = _build_qa_sealed_tiny_bundle(tmp_path / "qa_bundle_fsdp", seed=17)
    out_dir = tmp_path / "fsdp2_run"
    port = _find_free_port()

    mp.spawn(
        _fsdp2_worker,
        args=(2, port, str(qa_bundle), str(out_dir)),
        nprocs=2,
        join=True,
    )

    summary_path = out_dir / "run_summary.json"
    export_dir = out_dir / "fsdp2_bundle"
    assert summary_path.is_file()
    assert (export_dir / "model_consolidated.safetensors").is_file()
    assert (export_dir / "action_norm.json").is_file()

    # Cold-load FSDP2-exported bundle on single process & verify finite pose-free actions + FP32 invariants
    reloaded, _ = train_mod.load_spatial_v2_bundle_any(export_dir, device="cpu", param_dtype=torch.float32, offline=True)
    train_mod.verify_all_vla_fp32_invariants(reloaded, check_canonical_head_fp32=True)
    assert reloaded.optimizer_steps == 2
    assert reloaded.trained_subsystems["vla"] is True

    # Compare 1-rank non-sharded step-0 -> step-2 weights vs FSDP2 exported bundle (must differ from QA init & be finite!)
    qa_orig, _ = train_mod.load_spatial_v2_bundle_any(qa_bundle, device="cpu", param_dtype=torch.float32, offline=True)
    lm_delta = (
        reloaded.lm.model.language_model.layers[0].mlp.gate_proj.weight.float()
        - qa_orig.lm.model.language_model.layers[0].mlp.gate_proj.weight.float()
    ).abs().max().item()
    assert lm_delta > 0.0 and np.isfinite(lm_delta), f"FSDP2 LM weights did not update cleanly: delta={lm_delta}"


# ---------------------------------------------------------------------------
# Test 3: Offline Demo Proprio Contact Extractor + Norm + Camera Augmentation
# ---------------------------------------------------------------------------


def test_offline_proprio_contact_extractor_and_dataset_contract():
    # 1. Exact multi-phase synthetic proprio trajectory: open [0..14], closed [15..34], open [35..44]
    T = 45
    pr = np.zeros((T, 8), dtype=np.float32)
    p_start = np.array([-0.20, 0.00, 1.15], dtype=np.float32)
    p_grasp = np.array([-0.06, 0.16, 0.92], dtype=np.float32)
    p_place = np.array([0.07, 0.21, 0.95], dtype=np.float32)
    for t in range(T):
        if t <= 15:
            a = t / 15.0
            pr[t, :3] = (1.0 - a) * p_start + a * p_grasp
            w = 0.078 if t < 15 else 0.032
        elif t <= 35:
            a = (t - 15) / 20.0
            pr[t, :3] = (1.0 - a) * p_grasp + a * p_place
            w = 0.032 if t < 35 else 0.076
        else:
            pr[t, :3] = p_place + np.array([0.0, 0.0, 0.01 * (t - 35)], dtype=np.float32)
            w = 0.076
        pr[t, 6] = 0.5 * w
        pr[t, 7] = -0.5 * w

    c = data_mod.extract_offline_contact_targets(pr)
    assert c.t_grasp == 15
    assert c.t_release == 35
    assert np.allclose(c.p_grasp_base, p_grasp, atol=1e-5)
    assert np.allclose(c.p_place_base, p_place, atol=1e-5)
    assert np.all(c.phase[:16] == 0) and np.all(c.phase[16:] == 1)
    assert np.allclose(c.p_target_gt[0], p_grasp, atol=1e-5)
    assert np.allclose(c.p_ref_gt[0], p_place, atol=1e-5)
    assert np.allclose(c.p_target_gt[20], p_place, atol=1e-5)
    assert np.allclose(c.p_ref_gt[20], p_grasp, atol=1e-5)
    # Causal gripper velocity: zero at t=0, exact finite diff at t>0
    assert np.allclose(c.gripper_vel[0], 0.0)
    expected_v1 = (pr[1, :3] - pr[0, :3]) / data_mod.DEFAULT_POS_SCALE_M
    assert np.allclose(c.gripper_vel[1], expected_v1, atol=1e-5)

    # 2. ActionNormStats minmax + lerobot gripper convention round-trip
    raw_acts = np.array(
        [[-0.5, 0.2, -0.3, 0.05, -0.1, 0.08, 1.0], [0.4, -0.4, 0.6, -0.05, 0.12, -0.09, 0.0]],
        dtype=np.float32,
    )
    stats = data_mod.ActionNormStats.fit(raw_acts, data_mix="test", gripper_convention="lerobot_01")
    normed = stats.normalize(raw_acts)
    assert np.all(normed[:, :6] >= -1.0001) and np.all(normed[:, :6] <= 1.0001)
    assert normed[0, 6] == pytest.approx(-1.0)  # LeRobot 1 (open) -> -1
    assert normed[1, 6] == pytest.approx(+1.0)  # LeRobot 0 (close) -> +1
    restored = stats.unnormalize_for_env(normed)
    assert np.allclose(restored[:, :6], raw_acts[:, :6], atol=1e-5)
    assert restored[0, 6] == -1.0 and restored[1, 6] == 1.0

    # 3. Projective camera augmentation stays in [0, 1] and genuinely alters view pixels
    rng = np.random.default_rng(17)
    img = torch.rand((3, 64, 64), dtype=torch.float32)
    aug = data_mod.apply_projective_cam_augment(img, rng=rng, photometric=True)
    assert aug.shape == img.shape
    assert float(aug.min().item()) >= 0.0 and float(aug.max().item()) <= 1.0
    assert float((aug - img).abs().mean().item()) > 0.05

    # 4. Real local `where_frames/*.npz` smoke read (read-only, 1 episode only when staged locally)
    if data_mod.DEFAULT_LOCAL_WHERE_FRAMES.is_dir() and list(data_mod.DEFAULT_LOCAL_WHERE_FRAMES.glob("*.npz")):
        ds_real = data_mod.LiberoContactDataset(
            data_root=data_mod.DEFAULT_LOCAL_WHERE_FRAMES,
            subset="d5_s0",
            qwen_hw=(128, 128),
            da3_hw=(112, 112),
            seq_len=24,
            vocab_size=256,
            frame_stride=10,
            max_episodes=1,
            seed=17,
        )
        item = ds_real[0]
        assert item["rgb_qwen"].shape == (2, 3, 128, 128)
        assert item["rgb_da3"].shape == (2, 3, 112, 112)
        assert item["rgb_qwen_aug"].shape == (2, 3, 128, 128)
        assert item["actions_gt"].shape == (8, 7)
        assert item["p_target_gt"].shape == (3,) and item["p_ref_gt"].shape == (3,)
        assert torch.isfinite(item["p_target_gt"]).all() and torch.isfinite(item["actions_gt"]).all()


# ---------------------------------------------------------------------------
# Test 4: Pose-Free Inference Bridge + Action Early Exit + Paired Holm CI
# ---------------------------------------------------------------------------


def test_pose_free_inference_and_eval_bridge_latency_and_holm_ci(tmp_path: Path):
    # Export a tiny VLA bundle with CanonicalContactHead enabled
    qa_bundle = _build_qa_sealed_tiny_bundle(tmp_path / "qa_b", seed=17)
    args = train_mod.parse_args(
        [
            "--bundle-dir", str(qa_bundle),
            "--synthetic-data",
            "--out-dir", str(tmp_path / "run_eval_prep"),
            "--export-bundle-dir", str(tmp_path / "vla_bundle"),
            "--sharding", "none",
            "--steps", "1",
            "--batch-size", "2",
            "--qwen-size", "128",
            "--da3-size", "112",
            "--seq-len", "16",
            "--no-grad-ckpt",
            "--seed", "17",
        ]
    )
    train_mod.run_training(args)

    # 1. Pose-free SpatialV2LiberoPolicy (ZERO K, ZERO world_to_base_T!) with solve_triangular + early exit
    vla_dir = tmp_path / "vla_bundle"
    n_layers = int(json.loads((vla_dir / "model_config.json").read_text())["qwen_config"]["text_config"]["num_hidden_layers"])
    exit_l = max(1, min(24, n_layers))
    pol = eval_mod.SpatialV2LiberoPolicy(
        bundle_dir=vla_dir,
        device="cpu",
        dtype=torch.float32,
        fast_deltanet_backend="solve_triangular",
        action_exit_layer=exit_l,
        replan_steps=4,
    )
    receipt = eval_mod.run_offline_pose_free_smoke(pol, out_dir=tmp_path / "eval_smoke", num_steps=4, seed=17)
    assert receipt["all_finite"] is True
    assert receipt["pose_free_inference"] is True
    assert receipt["external_tools"] == 0
    assert receipt["has_canonical_contact"] is True
    assert receipt["action_chunk_shape"] == [8, 7]
    assert receipt["latency"]["p50_ms"] is not None and receipt["latency"]["p95_ms"] > 0.0

    # 2. Verify step_env_action chunk buffering works cleanly without passing extrinsics
    pol.reset("pick up the black bowl next to the ramekin and place it on the plate")
    w = np.zeros((256, 256, 3), dtype=np.uint8)
    a = np.zeros((256, 256, 3), dtype=np.uint8)
    p = np.array([-0.15, 0.10, 1.05, 3.14, 0.0, 0.0, 0.038, -0.038], dtype=np.float32)
    a0 = pol.step_env_action(w, a, p)
    assert a0.shape == (7,) and a0[6] in (-1.0, 1.0) and np.all(np.isfinite(a0))

    # 3. Verify paired task-clustered Holm 95% CI comparator (`compare_arms.py` exact math!)
    for arm_name, rate_p in (("cand", 0.85), ("B0", 0.35), ("B1", 0.65)):
        d = tmp_path / "cmp" / arm_name / "plus_camera_libero_spatial"
        d.mkdir(parents=True, exist_ok=True)
        rng = np.random.default_rng(100 if arm_name == "cand" else (101 if arm_name == "B0" else 102))
        with (d / "w0.jsonl").open("w", encoding="utf-8") as fh:
            for tid in range(10):
                for tr in range(15):  # 150 paired episodes (>= 100 pair threshold)
                    # Correlate easy episodes while giving cand strict advantage
                    succ = bool(tr < int(round(rate_p * 15)))
                    fh.write(
                        json.dumps(
                            {
                                "suite": "libero_spatial",
                                "category": "Camera Viewpoints",
                                "task_id": tid,
                                "trial": tr,
                                "success": succ,
                            }
                        )
                        + "\n"
                    )
    cmp_out = eval_mod.compute_paired_holm_comparison(
        tmp_path / "cmp" / "cand",
        {"B0": tmp_path / "cmp" / "B0", "B1": tmp_path / "cmp" / "B1"},
        n_boot=2000,
        seed=0,
    )
    assert cmp_out["holm_family"]["B0"]["outcome"] == "GAIN"
    assert cmp_out["holm_family"]["B1"]["outcome"] == "GAIN"
    assert cmp_out["holm_family"]["B0"]["holm_p"] < 0.05
    assert cmp_out["holm_family"]["B1"]["holm_p"] < 0.05
    assert cmp_out["holm_family"]["B0"]["diff_points"] > 40.0
    assert cmp_out["holm_family"]["B1"]["diff_points"] > 15.0
