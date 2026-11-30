#!/usr/bin/env python3
"""Strictly CPU-only unit tests for Spatial-V2 Stage-4 LIBERO-Spatial + LIBERO-Plus +Cam VLA Bridge.

Verifies:
  1. QA-sealed (`vla_head_mode="none"`) `spatial_v2_v1_tiny` bundle -> cold load -> cleanly attach
     `QwenOFTHead` + FP32 `CanonicalContactHead` + FP32/FP64 `LearnedGeoToBaseSE3Aligner` ->
     fail-closed frame guard (no raw geometry-frame subtraction!) + `calibrated_T` vs `learned_se3` ->
     2-step paired-view training (one stacked `[clean; aug]` forward) -> nonzero finite gradients into
     `LearnedGeoToBaseSE3Aligner`, `CanonicalContactHead`, `StructuredSE3ControlSlots`, and `lm`
     (AST-verified zero `.detach()` in training/aligner paths) -> `export_libero_policy_bundle` ->
     isolated offline cold reload with exact `0.0` action, contact, and SE(3) parity + FP32 invariants.
  2. Real 2-rank Gloo FSDP2 (`apply_libero_fsdp2_mixed_precision`) protecting `CanonicalContactHead`
     (including `fusion_gate_mlp`) and `LearnedGeoToBaseSE3Aligner` in strict FP32 groups ->
     paired-view VLA step + rank-synchronized export + isolated cold-reload exact `0.0` parity!
  3. Fixed-schema distributed all-reduce (`reduce_fixed_schema_metrics`) on 2 Gloo ranks with rank-0
     observing `NaN` and rank-1 finite (verifies zero hang and exact valid-count mean!).
  4. Fail-closed missing `subset_json` / unmatched demo IDs and fail-closed missing offline tokenizer
     assertions (plus explicit `allow_synthetic_subset=True` unit-test slicing & exact JSON matching).
  5. Adjacent-frame EEF velocity parity (`eef_t - eef_{t-1}`, `dt=1`) across `replan_steps=8` vs
     `libero_contact_dataset.extract_offline_contact_targets`, plus `LIBERO-master` (500 eps) vs
     `LIBERO-plus-main` (376 eps) installation binding verification.
  6. Offline demo `proprio` contact-target extractor, `ActionNormStats`, projective `+Cam` augment,
     pose-free `SpatialV2LiberoPolicy` + `--action-exit-layer` + `solve_triangular` + paired Holm CI.
"""
from __future__ import annotations

import ast
import inspect
import json
import math
import os
import socket
import sys
import textwrap
from pathlib import Path
from typing import Dict, Optional, Tuple

import numpy as np
import pytest
import torch
import torch.distributed as dist
import torch.multiprocessing as mp

# Enforce strictly CPU-only execution even if invoked directly
os.environ["CUDA_VISIBLE_DEVICES"] = ""

THIS_DIR = Path(__file__).resolve().parent
ROOT = THIS_DIR.parent if (THIS_DIR.parent / "spatial_v2").is_dir() else Path("/scratch/jjyeung/orch_home_distill")
for _p in (str(ROOT), str(THIS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import eval_spatial_v2_libero as eval_mod
import geo_to_base as g2b_mod
import libero_contact_dataset as data_mod
import train_spatial_v2_libero as train_mod
from spatial_v2.config import SpatialV2UnifiedConfig
from spatial_v2.stage2_model import SpatialV2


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
# Test 1: QA-Sealed Bundle -> Attach QwenOFT + CanonicalContact + LearnedGeoToBaseSE3Aligner
#         -> Fail-Closed Frame Guard -> 2-Step Paired Training -> Live Gradients ->
#         Export -> Exact 0.0 Cold-Reload Parity
# ---------------------------------------------------------------------------


def test_qa_sealed_bundle_attach_train_grad_flow_and_exact_cold_reload_parity(tmp_path: Path):
    qa_bundle = _build_qa_sealed_tiny_bundle(tmp_path / "qa_sealed_bundle", seed=17)

    # 1. Cold-load QA-sealed bundle & cleanly attach QwenOFTHead + CanonicalContactHead + LearnedGeoToBaseSE3Aligner
    policy_model, load_info = train_mod.load_libero_policy_bundle(
        qa_bundle, device="cpu", param_dtype=torch.float32, require_geo_to_base=False
    )
    assert load_info["bundle_format"] == "unified_bundle"
    assert policy_model.s2.vla_head_mode == "none" and policy_model.s2.qwen_oft_head is None

    train_mod.seed_everything(17)
    attach_info = train_mod.attach_libero_qwen_oft_head(
        policy_model,
        enable_canonical_contact=True,
        lambda_pair=0.35,
        lambda_contact=0.50,
        keep_canonical_head_fp32=True,
    )
    assert attach_info["attached_fresh_qwen_oft_head"] is True
    assert attach_info["attached_fresh_geo_to_base_aligner"] is True
    assert attach_info["canonical_contact_enabled"] is True
    assert attach_info["geo_to_base_mode"] == "learned_se3"
    assert attach_info["geo_to_base_params"] > 0
    assert policy_model.s2.vla_head_mode == "qwen_oft"
    assert policy_model.s2.qwen_oft_head is not None and policy_model.s2.qwen_oft_head.canonical_contact is not None
    assert policy_model.geo_to_base is not None
    fp32_info = train_mod.verify_all_vla_fp32_invariants(
        policy_model, check_canonical_head_fp32=True, check_geo_to_base_fp32=True
    )
    assert fp32_info["canonical_contact_fp32_params"] > 0
    assert fp32_info["geo_to_base_fp32_params"] > 0

    # 2. Verify zero `.detach()` AST calls in run_paired_vla_microstep & LearnedGeoToBaseSE3Aligner.forward
    for fn_obj in (train_mod.run_paired_vla_microstep, g2b_mod.LearnedGeoToBaseSE3Aligner.forward):
        src = textwrap.dedent(inspect.getsource(fn_obj))
        tree = ast.parse(src)
        bad_detaches = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "detach":
                if not (isinstance(node.func.value, ast.Name) and node.func.value.id == "total_loss"):
                    bad_detaches.append(node.lineno)
        assert not bad_detaches, f"Forbidden .detach() on live tensors in {fn_obj.__qualname__}: {bad_detaches}"

    # 3. Verify fail-closed frame guards (direct s2 call without frame context OR missing aligner must raise!)
    ds = data_mod.SyntheticLiberoContactDataset(
        num_samples=8, qwen_hw=(128, 128), da3_hw=(112, 112), seq_len=16,
        vocab_size=int(policy_model.s2.lm.config.text_config.vocab_size), seed=17,
    )
    probe0 = data_mod.collate_libero_contact_batch([ds[0], ds[1]])
    with pytest.raises(RuntimeError, match="Fail-closed frame mismatch guard"):
        policy_model.s2(
            rgb_qwen=probe0["rgb_qwen"],
            rgb_da3=probe0["rgb_da3"],
            input_ids=probe0["input_ids"],
            attention_mask=probe0["attention_mask"],
            prompt_attention_mask=probe0["prompt_attention_mask"],
            timestamps=probe0["timestamps"],
            view_mask=probe0["view_mask"],
            proprio=probe0["proprio"],
            gripper_vel=probe0["gripper_vel"],
            return_logits=False,
            return_action_distribution=True,
        )

    saved_aligner = policy_model.geo_to_base
    policy_model.geo_to_base = None
    with pytest.raises(RuntimeError, match="Fail-closed frame mismatch guard"):
        policy_model(
            rgb_qwen=probe0["rgb_qwen"],
            rgb_da3=probe0["rgb_da3"],
            input_ids=probe0["input_ids"],
            attention_mask=probe0["attention_mask"],
            prompt_attention_mask=probe0["prompt_attention_mask"],
            timestamps=probe0["timestamps"],
            view_mask=probe0["view_mask"],
            world_to_base_T=None,
            base_transform_valid=None,
            proprio=probe0["proprio"],
            gripper_vel=probe0["gripper_vel"],
            return_logits=False,
            return_action_distribution=True,
        )
    policy_model.geo_to_base = saved_aligner

    # 4. Verify calibrated_T mode vs learned_se3 mode explicitly
    eye_T = torch.eye(4, dtype=torch.float32).unsqueeze(0).expand(2, -1, -1).clone()
    valid_T = torch.ones((2,), dtype=torch.bool)
    with torch.no_grad():
        policy_model(
            rgb_qwen=probe0["rgb_qwen"],
            rgb_da3=probe0["rgb_da3"],
            input_ids=probe0["input_ids"],
            attention_mask=probe0["attention_mask"],
            prompt_attention_mask=probe0["prompt_attention_mask"],
            timestamps=probe0["timestamps"],
            view_mask=probe0["view_mask"],
            world_to_base_T=eye_T,
            base_transform_valid=valid_T,
            proprio=probe0["proprio"],
            gripper_vel=probe0["gripper_vel"],
            return_logits=False,
            return_action_distribution=True,
        )
    assert policy_model.last_align_diag["geo_to_base_mode"] == "calibrated_T"
    assert policy_model.last_align_diag["applied_learned_se3"] is False

    # 5. Run 2 paired-view pose-free training steps & assert nonzero finite gradients into
    #    LearnedGeoToBaseSE3Aligner, CanonicalContactHead, StructuredSE3ControlSlots, and LM!
    opt = torch.optim.AdamW(
        policy_model.build_param_groups(lm_lr=1e-3, frontend_lr=1e-3, head_lr=2e-3, weight_decay=0.01),
        betas=(0.9, 0.95),
    )
    policy_model.train()

    for step in range(2):
        batch = data_mod.collate_libero_contact_batch([ds[step * 2], ds[step * 2 + 1]])
        opt.zero_grad(set_to_none=True)
        loss, metrics = train_mod.run_paired_vla_microstep(
            train_engine=policy_model,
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
        assert policy_model.last_align_diag["geo_to_base_mode"] == "learned_se3"
        assert policy_model.last_align_diag["applied_learned_se3"] is True
        assert policy_model.last_align_diag["ortho_err"] < 1e-6
        assert policy_model.last_align_diag["det_min"] > 0.999999
        loss.backward()

        # Check live nonzero finite gradients in ALL 4 target subsystems on step 0!
        if step == 0:
            aligner_grads = [
                p.grad.abs().max().item()
                for p in policy_model.geo_to_base.parameters()
                if p.requires_grad and p.grad is not None and torch.isfinite(p.grad).all()
            ]
            canon_grads = [
                p.grad.abs().max().item()
                for p in policy_model.s2.qwen_oft_head.canonical_contact.parameters()
                if p.requires_grad and p.grad is not None and torch.isfinite(p.grad).all()
            ]
            slot_grads = [
                p.grad.abs().max().item()
                for p in policy_model.s2.frontend.geo_slots.parameters()
                if p.requires_grad and p.grad is not None and torch.isfinite(p.grad).all()
            ]
            lm_grads = [
                p.grad.abs().max().item()
                for p in policy_model.s2.lm.model.language_model.parameters()
                if p.requires_grad and p.grad is not None and torch.isfinite(p.grad).all()
            ]
            assert aligner_grads and max(aligner_grads) > 0.0, "LearnedGeoToBaseSE3Aligner received 0 gradient!"
            assert canon_grads and max(canon_grads) > 0.0, "CanonicalContactHead received 0 gradient!"
            assert slot_grads and max(slot_grads) > 0.0, "StructuredSE3ControlSlots received 0 gradient!"
            assert lm_grads and max(lm_grads) > 0.0, "Qwen3.5 LM received 0 gradient!"

        pre = policy_model.snapshot_subsystem_checksums()
        torch.nn.utils.clip_grad_norm_(policy_model.parameters(), 1.0)
        opt.step()
        policy_model.s2.optimizer_steps += 1
        policy_model.record_trained_subsystems_delta(pre, is_dist=False, device=torch.device("cpu"))

    assert policy_model.s2.trained_subsystems["geo_to_base"] is True
    assert policy_model.s2.trained_subsystems["vla"] is True
    assert policy_model.s2.trained_subsystems["slots"] is True
    assert policy_model.s2.trained_subsystems["lm"] is True
    assert policy_model.s2.optimizer_steps == 2

    # 6. Export consolidated deployment bundle -> cold reload offline -> exact 0.0 action/contact/SE(3) parity!
    export_dir = tmp_path / "vla_exported_bundle"
    train_mod.export_libero_policy_bundle(
        bundle_dir=export_dir,
        policy_model=policy_model,
        action_norm=ds.action_norm,
        proprio_stats=ds.proprio_stats,
        metrics={"step": 2},
        is_dist=False,
        sharding="none",
        rank=0,
    )
    assert (export_dir / g2b_mod.GEO_TO_BASE_WEIGHTS_FILE).is_file()
    assert (export_dir / g2b_mod.GEO_TO_BASE_CONFIG_FILE).is_file()

    policy_model.eval()
    reloaded, rel_info = train_mod.load_libero_policy_bundle(
        export_dir, device="cpu", param_dtype=torch.float32, offline=True, require_geo_to_base=True
    )
    reloaded.eval()
    assert rel_info["geo_to_base_mode"] == "learned_se3"
    assert reloaded.s2.vla_head_mode == "qwen_oft"
    assert reloaded.s2.qwen_oft_head is not None and reloaded.s2.qwen_oft_head.canonical_contact is not None
    assert reloaded.geo_to_base is not None
    assert reloaded.s2.optimizer_steps == 2
    assert reloaded.s2.trained_subsystems["vla"] is True
    assert reloaded.s2.trained_subsystems["geo_to_base"] is True
    train_mod.verify_all_vla_fp32_invariants(reloaded, check_canonical_head_fp32=True, check_geo_to_base_fp32=True)

    probe = data_mod.collate_libero_contact_batch([ds[6], ds[7]])
    with torch.no_grad():
        out_orig = policy_model(
            rgb_qwen=probe["rgb_qwen"],
            rgb_da3=probe["rgb_da3"],
            input_ids=probe["input_ids"],
            attention_mask=probe["attention_mask"],
            prompt_attention_mask=probe["prompt_attention_mask"],
            timestamps=probe["timestamps"],
            view_mask=probe["view_mask"],
            world_to_base_T=None,
            base_transform_valid=None,
            proprio=probe["proprio"],
            gripper_vel=probe["gripper_vel"],
            return_logits=False,
            return_action_distribution=True,
        )
        R_orig = policy_model.last_align_diag["R"].clone()
        t_orig = policy_model.last_align_diag["t"].clone()

        out_rel = reloaded(
            rgb_qwen=probe["rgb_qwen"],
            rgb_da3=probe["rgb_da3"],
            input_ids=probe["input_ids"],
            attention_mask=probe["attention_mask"],
            prompt_attention_mask=probe["prompt_attention_mask"],
            timestamps=probe["timestamps"],
            view_mask=probe["view_mask"],
            world_to_base_T=None,
            base_transform_valid=None,
            proprio=probe["proprio"],
            gripper_vel=probe["gripper_vel"],
            return_logits=False,
            return_action_distribution=True,
        )
        R_rel = reloaded.last_align_diag["R"].clone()
        t_rel = reloaded.last_align_diag["t"].clone()

    assert out_orig.action_distribution is not None and out_rel.action_distribution is not None
    act_diff = (out_orig.action_distribution.actions_mean - out_rel.action_distribution.actions_mean).abs().max().item()
    pt_diff = (out_orig.action_distribution.p_target_base - out_rel.action_distribution.p_target_base).abs().max().item()
    rt_diff = (out_orig.action_distribution.r_target - out_rel.action_distribution.r_target).abs().max().item()
    R_diff = (R_orig - R_rel).abs().max().item()
    t_diff = (t_orig - t_rel).abs().max().item()
    assert act_diff == 0.0, f"Expected exact 0.0 cold-reload action parity, got {act_diff}"
    assert pt_diff == 0.0, f"Expected exact 0.0 cold-reload p_target_base parity, got {pt_diff}"
    assert rt_diff == 0.0, f"Expected exact 0.0 cold-reload r_target parity, got {rt_diff}"
    assert R_diff == 0.0, f"Expected exact 0.0 cold-reload aligner R parity, got {R_diff}"
    assert t_diff == 0.0, f"Expected exact 0.0 cold-reload aligner t parity, got {t_diff}"


# ---------------------------------------------------------------------------
# Test 2: 2-Rank Gloo FSDP2 Step Parity, FP32 Protection & Consolidated Export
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
            assert summary["geo_to_base_mode"] == "learned_se3"
            assert summary["fsdp_counts"]["fp32_groups"] > 0
            assert summary["fsdp_counts"]["bf16_groups"] > 0
            assert summary["fsdp_counts"]["vla_fp32_protected_groups"] == 3
            prot_names = {r["module"] for r in summary["fsdp_counts"]["vla_fp32_protected_receipts"]}
            assert prot_names == {"canonical_contact.fusion_gate_mlp", "canonical_contact", "geo_to_base"}
            for rec in summary["fsdp_counts"]["vla_fp32_protected_receipts"]:
                assert rec["param_dtype"] == "torch.float32"
                assert rec["reduce_dtype"] in ("torch.float32", "None")
            assert summary["trained_subsystems"]["geo_to_base"] is True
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
    assert (export_dir / g2b_mod.GEO_TO_BASE_WEIGHTS_FILE).is_file()
    assert (export_dir / g2b_mod.GEO_TO_BASE_CONFIG_FILE).is_file()
    assert (export_dir / "action_norm.json").is_file()

    # Cold-load FSDP2-exported bundle on single process & verify finite pose-free actions + FP32 invariants
    reloaded_a, info_a = train_mod.load_libero_policy_bundle(
        export_dir, device="cpu", param_dtype=torch.float32, offline=True, require_geo_to_base=True
    )
    reloaded_b, _ = train_mod.load_libero_policy_bundle(
        export_dir, device="cpu", param_dtype=torch.float32, offline=True, require_geo_to_base=True
    )
    assert info_a["geo_to_base_mode"] == "learned_se3"
    train_mod.verify_all_vla_fp32_invariants(reloaded_a, check_canonical_head_fp32=True, check_geo_to_base_fp32=True)
    assert reloaded_a.s2.optimizer_steps == 2
    assert reloaded_a.s2.trained_subsystems["vla"] is True
    assert reloaded_a.s2.trained_subsystems["geo_to_base"] is True

    # Deterministic exact 0.0 cold-reload parity on pose-free forward
    reloaded_a.eval()
    reloaded_b.eval()
    ds = data_mod.SyntheticLiberoContactDataset(
        num_samples=4, qwen_hw=(128, 128), da3_hw=(112, 112), seq_len=16,
        vocab_size=int(reloaded_a.s2.lm.config.text_config.vocab_size), seed=17,
    )
    probe = data_mod.collate_libero_contact_batch([ds[0], ds[1]])
    with torch.no_grad():
        out_a = reloaded_a(
            rgb_qwen=probe["rgb_qwen"],
            rgb_da3=probe["rgb_da3"],
            input_ids=probe["input_ids"],
            attention_mask=probe["attention_mask"],
            prompt_attention_mask=probe["prompt_attention_mask"],
            timestamps=probe["timestamps"],
            view_mask=probe["view_mask"],
            world_to_base_T=None,
            base_transform_valid=None,
            proprio=probe["proprio"],
            gripper_vel=probe["gripper_vel"],
            return_logits=False,
            return_action_distribution=True,
        )
        out_b = reloaded_b(
            rgb_qwen=probe["rgb_qwen"],
            rgb_da3=probe["rgb_da3"],
            input_ids=probe["input_ids"],
            attention_mask=probe["attention_mask"],
            prompt_attention_mask=probe["prompt_attention_mask"],
            timestamps=probe["timestamps"],
            view_mask=probe["view_mask"],
            world_to_base_T=None,
            base_transform_valid=None,
            proprio=probe["proprio"],
            gripper_vel=probe["gripper_vel"],
            return_logits=False,
            return_action_distribution=True,
        )
    assert (out_a.action_distribution.actions_mean - out_b.action_distribution.actions_mean).abs().max().item() == 0.0
    assert (out_a.action_distribution.r_target - out_b.action_distribution.r_target).abs().max().item() == 0.0
    assert reloaded_a.last_align_diag["geo_to_base_mode"] == "learned_se3"

    # Compare step-0 QA init vs FSDP2 exported weights (must update cleanly & stay finite!)
    qa_orig, _ = train_mod.load_spatial_v2_bundle_any(qa_bundle, device="cpu", param_dtype=torch.float32, offline=True)
    lm_delta = (
        reloaded_a.s2.lm.model.language_model.layers[0].mlp.gate_proj.weight.float()
        - qa_orig.lm.model.language_model.layers[0].mlp.gate_proj.weight.float()
    ).abs().max().item()
    assert lm_delta > 0.0 and np.isfinite(lm_delta), f"FSDP2 LM weights did not update cleanly: delta={lm_delta}"


# ---------------------------------------------------------------------------
# Test 3: Fixed-Schema All-Reduce (Rank-0 NaN, Rank-1 Finite -> Zero Hang & Exact Mean)
# ---------------------------------------------------------------------------


def _metric_allreduce_worker(rank: int, world_size: int, port: int, out_dir_str: str) -> None:
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    os.environ["RANK"] = str(rank)
    os.environ["LOCAL_RANK"] = str(rank)
    os.environ["WORLD_SIZE"] = str(world_size)

    dist.init_process_group(backend="gloo", rank=rank, world_size=world_size)
    try:
        # Rank 0 observes NaN on tgt_err_cm (count=0) and 2 valid microsteps on total_loss;
        # Rank 1 observes finite tgt_err_cm=12.5 (count=1) and 1 valid microstep on total_loss;
        # Both ranks observe NaN on l_contact (count=0).
        if rank == 0:
            sums = {"total_loss": 4.0, "l_action": 1.0, "l_contact": 0.0, "l_pair_cons": 0.5, "pair_act_l1": 0.2, "tgt_err_cm": 0.0}
            cnts = {"total_loss": 2, "l_action": 1, "l_contact": 0, "l_pair_cons": 1, "pair_act_l1": 1, "tgt_err_cm": 0}
        else:
            sums = {"total_loss": 5.0, "l_action": 3.0, "l_contact": 0.0, "l_pair_cons": 1.5, "pair_act_l1": 0.4, "tgt_err_cm": 12.5}
            cnts = {"total_loss": 1, "l_action": 1, "l_contact": 0, "l_pair_cons": 1, "pair_act_l1": 1, "tgt_err_cm": 1}

        reduced = train_mod.reduce_fixed_schema_metrics(
            sums,
            cnts,
            is_dist=True,
            device=torch.device("cpu"),
        )
        (Path(out_dir_str) / f"rank{rank}.json").write_text(json.dumps(reduced), encoding="utf-8")
    finally:
        dist.destroy_process_group()


def test_fixed_schema_all_reduce_nan_on_rank0_finite_on_rank1(tmp_path: Path):
    port = _find_free_port()
    mp.spawn(
        _metric_allreduce_worker,
        args=(2, port, str(tmp_path)),
        nprocs=2,
        join=True,
    )
    for r in (0, 1):
        res = json.loads((tmp_path / f"rank{r}.json").read_text(encoding="utf-8"))
        assert res["tgt_err_cm"] == pytest.approx(12.5, abs=1e-9)  # Exact valid-count mean (12.5 / 1), NOT 6.25 or NaN!
        assert res["total_loss"] == pytest.approx(3.0, abs=1e-9)   # (4.0 + 5.0) / (2 + 1) = 3.0
        assert res["l_action"] == pytest.approx(2.0, abs=1e-9)     # (1.0 + 3.0) / (1 + 1) = 2.0
        assert res["l_pair_cons"] == pytest.approx(1.0, abs=1e-9)
        assert res["pair_act_l1"] == pytest.approx(0.3, abs=1e-9)
        assert res["l_contact"] is None


# ---------------------------------------------------------------------------
# Test 4: Fail-Closed Subset JSON & Missing Offline Tokenizer Assertions
# ---------------------------------------------------------------------------


def _write_dummy_npz_episode(path: Path, ep_num: int, instruction: str) -> None:
    T = 12
    rng = np.random.default_rng(ep_num)
    agent = rng.integers(0, 255, size=(T, 32, 32, 3), dtype=np.uint8)
    wrist = rng.integers(0, 255, size=(T, 32, 32, 3), dtype=np.uint8)
    proprio = np.zeros((T, 8), dtype=np.float32)
    for t in range(T):
        proprio[t, :3] = np.array([-0.1 + 0.01 * t, 0.05, 0.95], dtype=np.float32)
        w = 0.03 if 4 <= t <= 8 else 0.078
        proprio[t, 6] = 0.5 * w
        proprio[t, 7] = -0.5 * w
    actions = np.zeros((T, 7), dtype=np.float32)
    actions[:, 6] = -1.0
    np.savez(
        path,
        episode=np.array(f"libero_spatial/task00/ep{ep_num:06d}"),
        instruction=np.array(instruction),
        agent=agent,
        wrist=wrist,
        proprio=proprio,
        actions=actions,
    )


def test_fail_closed_subset_json_and_missing_tokenizer_guards(tmp_path: Path):
    npz_dir = tmp_path / "dummy_npz"
    npz_dir.mkdir(parents=True)
    for ep_id in (3, 7, 11):
        _write_dummy_npz_episode(npz_dir / f"ep_{ep_id:03d}.npz", ep_id, data_mod.LIBERO_SPATIAL_INSTRUCTIONS[0])

    # 1. Fail closed when subset_json / d5_s0 is missing (never silently degrade to "first five"!)
    with pytest.raises(FileNotFoundError, match="Fail-closed subset error"):
        data_mod.LiberoContactDataset(
            data_root=npz_dir,
            subset="nonexistent_d5_s0_subset",
            allow_surrogate_tokenizer=True,
        )
    with pytest.raises(FileNotFoundError, match="Fail-closed subset error"):
        data_mod.LiberoContactDataset(
            data_root=npz_dir,
            subset_json=tmp_path / "missing_d5_s0.json",
            allow_surrogate_tokenizer=True,
        )

    # 2. Fail closed when subset_json specifies demo IDs that cannot all be matched!
    bad_json = tmp_path / "unmatched_subset.json"
    bad_json.write_text(json.dumps({"episodes": [3, 999], "demos_per_task": 2}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="Fail-closed subset error"):
        data_mod.LiberoContactDataset(
            data_root=npz_dir,
            subset_json=bad_json,
            allow_surrogate_tokenizer=True,
        )

    # 3. Exact subset_json matching loads ONLY the exact requested demo IDs
    good_json = tmp_path / "exact_subset.json"
    good_json.write_text(json.dumps({"episodes": [7, 11], "demos_per_task": 2}), encoding="utf-8")
    ds_exact = data_mod.LiberoContactDataset(
        data_root=npz_dir,
        subset_json=good_json,
        qwen_hw=(64, 64),
        da3_hw=(56, 56),
        seq_len=16,
        vocab_size=256,
        allow_surrogate_tokenizer=True,
    )
    assert len(ds_exact.episodes) == 2
    assert ds_exact.matched_episode_ids == [
        "libero_spatial/task00/ep000007",
        "libero_spatial/task00/ep000011",
    ]
    assert ds_exact.resolved_subset_path == str(good_json)

    # 4. Synthetic/unit-test slicing is allowed ONLY behind explicit allow_synthetic_subset=True
    ds_synth = data_mod.LiberoContactDataset(
        data_root=npz_dir,
        subset="d2",
        qwen_hw=(64, 64),
        da3_hw=(56, 56),
        seq_len=16,
        vocab_size=256,
        allow_synthetic_subset=True,
        allow_surrogate_tokenizer=True,
    )
    assert len(ds_synth.episodes) == 2

    # 5. Fail closed when tokenizer is missing in real (non-tiny) mode!
    with pytest.raises(FileNotFoundError, match="Fail-closed tokenizer error"):
        train_mod.load_required_tokenizer([tmp_path / "no_such_tok_dir", ""], is_tiny=False)

    with pytest.raises(ValueError, match="Fail-closed tokenizer guard"):
        data_mod.tokenize_instruction("pick up the black bowl", seq_len=16, vocab_size=256, tokenizer=None)

    with pytest.raises(ValueError, match="Fail-closed tokenizer error"):
        data_mod.LiberoContactDataset(
            data_root=npz_dir,
            subset_json=good_json,
            tokenizer=None,
            allow_surrogate_tokenizer=False,
        )

    # 6. Fail closed when eval loads a canonical-contact bundle lacking geo_to_base_aligner.safetensors
    qa_bundle = _build_qa_sealed_tiny_bundle(tmp_path / "qa_no_aligner", seed=17)
    s2_only, _ = train_mod.load_spatial_v2_bundle_any(qa_bundle, device="cpu", param_dtype=torch.float32)
    train_mod.attach_libero_qwen_oft_head(s2_only, enable_canonical_contact=True)
    unaligned_dir = tmp_path / "unaligned_vla_bundle"
    train_mod.export_consolidated_bundle(
        bundle_dir=unaligned_dir,
        model=s2_only,
        is_dist=False,
        sharding="none",
        rank=0,
    )
    with pytest.raises(FileNotFoundError, match="Fail-closed pose-free alignment error"):
        eval_mod.SpatialV2LiberoPolicy(bundle_dir=unaligned_dir, device="cpu", dtype=torch.float32)


# ---------------------------------------------------------------------------
# Test 5: Adjacent-Frame EEF Velocity Parity (`dt=1`) & LIBERO Binding Checks
# ---------------------------------------------------------------------------


def test_adjacent_frame_eef_velocity_parity_and_libero_installation_binding(tmp_path: Path):
    # 1. Nonlinear accelerating EEF trajectory over 25 steps -> 8-step jump != 1-step adjacent delta!
    T = 25
    pr = np.zeros((T, 8), dtype=np.float32)
    for t in range(T):
        # Quadratic + sinusoidal motion so eef[t] - eef[t-1] differs sharply from eef[t] - eef[t-8]
        pr[t, 0] = -0.20 + 0.002 * t + 0.0005 * (t * t)
        pr[t, 1] = 0.05 + 0.03 * np.sin(0.25 * t)
        pr[t, 2] = 1.00 - 0.003 * t
        w = 0.032 if 8 <= t <= 18 else 0.076
        pr[t, 6] = 0.5 * w
        pr[t, 7] = -0.5 * w

    ref_contacts = data_mod.extract_offline_contact_targets(pr, pos_scale_m=data_mod.DEFAULT_POS_SCALE_M)

    # Verify standalone AdjacentFrameVelocityTracker matches training identically at EVERY step
    tracker = eval_mod.AdjacentFrameVelocityTracker(pos_scale_m=data_mod.DEFAULT_POS_SCALE_M)
    for t in range(T):
        v_t = tracker.step(pr[t])
        assert np.allclose(v_t, ref_contacts.gripper_vel[t], atol=1e-6), f"Velocity mismatch at step {t}"

    # Verify SpatialV2LiberoPolicy.step_env_action passes exact dt=1 velocity at multi-step replans (replan_steps=8)!
    qa_bundle = _build_qa_sealed_tiny_bundle(tmp_path / "qa_vel", seed=17)
    train_args = train_mod.parse_args(
        [
            "--bundle-dir", str(qa_bundle),
            "--synthetic-data",
            "--out-dir", str(tmp_path / "run_vel"),
            "--export-bundle-dir", str(tmp_path / "vla_vel_bundle"),
            "--sharding", "none",
            "--steps", "1",
            "--batch-size", "1",
            "--qwen-size", "128",
            "--da3-size", "112",
            "--seq-len", "16",
            "--no-grad-ckpt",
            "--seed", "17",
        ]
    )
    train_mod.run_training(train_args)

    pol = eval_mod.SpatialV2LiberoPolicy(
        bundle_dir=tmp_path / "vla_vel_bundle",
        device="cpu",
        dtype=torch.float32,
        replan_steps=8,
    )
    pol.reset(data_mod.LIBERO_SPATIAL_INSTRUCTIONS[0])

    captured_replan_vels: dict[int, np.ndarray] = {}
    orig_predict = pol.predict_action_chunk

    def _spy_predict(w_img, a_img, proprio, lang=None, *, gripper_vel=None):
        step_idx = len(pol._vel_tracker.history) - 1
        assert gripper_vel is not None
        captured_replan_vels[step_idx] = np.asarray(gripper_vel, dtype=np.float32).copy()
        return orig_predict(w_img, a_img, proprio, lang=lang, gripper_vel=gripper_vel)

    pol.predict_action_chunk = _spy_predict  # type: ignore[method-assign]
    w_img = np.zeros((128, 128, 3), dtype=np.uint8)
    a_img = np.zeros((128, 128, 3), dtype=np.uint8)
    for t in range(T):
        act = pol.step_env_action(w_img, a_img, pr[t])
        assert act.shape == (7,) and np.all(np.isfinite(act))

    assert sorted(captured_replan_vels.keys()) == [0, 8, 16, 24]
    for t_rep, v_eval in captured_replan_vels.items():
        assert np.allclose(v_eval, ref_contacts.gripper_vel[t_rep], atol=1e-6), (
            f"Replan velocity at step {t_rep} diverged from adjacent-frame training velocity: "
            f"eval={v_eval} vs train={ref_contacts.gripper_vel[t_rep]}"
        )
    # Explicitly assert step 8 did NOT use buggy 8-step jump (eef_8 - eef_0) / pos_scale_m!
    buggy_jump_8 = ((pr[8, :3] - pr[0, :3]) / data_mod.DEFAULT_POS_SCALE_M).astype(np.float32)
    assert np.linalg.norm(captured_replan_vels[8] - buggy_jump_8) > 1.0

    # 2. Verify LIBERO-master (500 eps) vs LIBERO-plus-main (376 eps) installation binding checks
    master_dir = tmp_path / "LIBERO-master" / "libero"
    (master_dir / "libero" / "bddl_files").mkdir(parents=True)
    (master_dir / "libero" / "init_states").mkdir(parents=True)
    (master_dir / "__init__.py").write_text("", encoding="utf-8")

    plus_dir = tmp_path / "LIBERO-plus-main" / "libero"
    (plus_dir / "libero" / "benchmark").mkdir(parents=True)
    (plus_dir / "libero" / "bddl_files").mkdir(parents=True)
    (plus_dir / "libero" / "init_states").mkdir(parents=True)
    (plus_dir / "libero" / "benchmark" / "task_classification.json").write_text("{}", encoding="utf-8")
    (plus_dir / "__init__.py").write_text("", encoding="utf-8")

    ord_receipt = eval_mod.verify_libero_installation_binding(
        cell_spec="libero_spatial:50",
        suite_name="libero_spatial",
        is_plus_camera=False,
        suite_n_tasks=10,
        task_ids=list(range(10)),
        trials=50,
        libero_module_file=master_dir / "__init__.py",
        bddl_files_root=master_dir / "libero" / "bddl_files",
        init_states_root=master_dir / "libero" / "init_states",
        expected_libero_root=tmp_path / "LIBERO-master",
    )
    assert ord_receipt["installation_kind"] == "libero_master"
    assert ord_receipt["total_planned_episodes"] == 500

    cam_ids = list(range(100, 476))  # 376 unseen +Cam task IDs
    cam_receipt = eval_mod.verify_libero_installation_binding(
        cell_spec="plus_camera:libero_spatial",
        suite_name="libero_spatial",
        is_plus_camera=True,
        suite_n_tasks=2400,
        task_ids=cam_ids,
        trials=1,
        libero_module_file=plus_dir / "__init__.py",
        bddl_files_root=plus_dir / "libero" / "bddl_files",
        init_states_root=plus_dir / "libero" / "init_states",
        expected_libero_root=tmp_path / "LIBERO-plus-main",
    )
    assert cam_receipt["installation_kind"] == "libero_plus"
    assert cam_receipt["total_planned_episodes"] == 376

    # Cross-wiring MUST fail closed!
    with pytest.raises(RuntimeError, match="LIBERO-Plus"):
        eval_mod.verify_libero_installation_binding(
            cell_spec="libero_spatial:50",
            suite_name="libero_spatial",
            is_plus_camera=False,
            suite_n_tasks=2400,
            task_ids=list(range(2400)),
            trials=50,
            libero_module_file=plus_dir / "__init__.py",
            bddl_files_root=plus_dir / "libero" / "bddl_files",
            init_states_root=plus_dir / "libero" / "init_states",
        )
    with pytest.raises(RuntimeError, match="binding error"):
        eval_mod.verify_libero_installation_binding(
            cell_spec="plus_camera:libero_spatial",
            suite_name="libero_spatial",
            is_plus_camera=True,
            suite_n_tasks=10,
            task_ids=cam_ids,
            trials=1,
            libero_module_file=master_dir / "__init__.py",
            bddl_files_root=master_dir / "libero" / "bddl_files",
            init_states_root=master_dir / "libero" / "init_states",
        )


# ---------------------------------------------------------------------------
# Test 6: Offline Demo Proprio Contact Extractor + Norm + Camera Augmentation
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

    # 4. Real local `where_frames/*.npz` smoke read (read-only, explicit allow_synthetic_subset=True when staged locally)
    if data_mod.DEFAULT_LOCAL_WHERE_FRAMES.is_dir() and list(data_mod.DEFAULT_LOCAL_WHERE_FRAMES.glob("*.npz")):
        ds_real = data_mod.LiberoContactDataset(
            data_root=data_mod.DEFAULT_LOCAL_WHERE_FRAMES,
            subset="d1",
            qwen_hw=(128, 128),
            da3_hw=(112, 112),
            seq_len=24,
            vocab_size=256,
            frame_stride=10,
            max_episodes=1,
            seed=17,
            allow_synthetic_subset=True,
            allow_surrogate_tokenizer=True,
        )
        item = ds_real[0]
        assert item["rgb_qwen"].shape == (2, 3, 128, 128)
        assert item["rgb_da3"].shape == (2, 3, 112, 112)
        assert item["rgb_qwen_aug"].shape == (2, 3, 128, 128)
        assert item["actions_gt"].shape == (8, 7)
        assert item["p_target_gt"].shape == (3,) and item["p_ref_gt"].shape == (3,)
        assert torch.isfinite(item["p_target_gt"]).all() and torch.isfinite(item["actions_gt"]).all()


# ---------------------------------------------------------------------------
# Test 7: Pose-Free Inference Bridge + Action Early Exit + Paired Holm CI
# ---------------------------------------------------------------------------


def test_pose_free_inference_and_eval_bridge_latency_and_holm_ci(tmp_path: Path):
    # Export a tiny VLA bundle with CanonicalContactHead + LearnedGeoToBaseSE3Aligner enabled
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
    assert receipt["geo_to_base_mode"] == "learned_se3"
    assert receipt["applied_learned_se3"] is True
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
        with (d / "w0.jsonl").open("w", encoding="utf-8") as fh:
            for tid in range(10):
                for tr in range(15):  # 150 paired episodes (>= 100 pair threshold)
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


def test_verify_fsdp2_fp32_policy_accepts_none_reduce_dtype_rejects_low_precision(monkeypatch):
    from types import SimpleNamespace

    from torch.distributed.fsdp import MixedPrecisionPolicy, fully_shard

    def run(param_dtype, reduce_dtype):
        mp_policy = MixedPrecisionPolicy(param_dtype=param_dtype, reduce_dtype=reduce_dtype)
        fake = SimpleNamespace(_fsdp_param_group=SimpleNamespace(mp_policy=mp_policy))
        monkeypatch.setattr(fully_shard, "state", lambda module: fake, raising=False)
        return g2b_mod.verify_fsdp2_fp32_policy(torch.nn.Linear(1, 1), "m")

    assert run(torch.float32, None)["module"] == "m"
    assert run(torch.float32, torch.float32)["module"] == "m"
    for p_dt, r_dt in [(torch.float32, torch.bfloat16), (torch.float32, torch.float16),
                       (torch.bfloat16, torch.float32), (torch.bfloat16, None)]:
        with pytest.raises(RuntimeError, match="FP32 protection violated"):
            run(p_dt, r_dt)


def test_read_mp4_frames_pyav_first_cv2_fallback_and_fail_closed(monkeypatch, tmp_path: Path):
    vid = tmp_path / "x.mp4"
    rgb = [np.full((4, 5, 3), i, dtype=np.uint8) for i in range(3)]
    # PyAV path wins and cv2 is not consulted.
    monkeypatch.setattr(data_mod, "_read_mp4_frames_pyav", lambda p: list(rgb))
    monkeypatch.setattr(data_mod, "_read_mp4_frames_cv2", lambda p: pytest.fail("cv2 used"))
    assert data_mod._read_mp4_frames(vid).shape == (3, 4, 5, 3)
    # PyAV raises (e.g. av missing) -> OpenCV fallback.
    def boom(p):
        raise ImportError("no av")
    monkeypatch.setattr(data_mod, "_read_mp4_frames_pyav", boom)
    monkeypatch.setattr(data_mod, "_read_mp4_frames_cv2", lambda p: list(rgb[:2]))
    assert data_mod._read_mp4_frames(vid).shape[0] == 2
    # Both yield 0 frames -> fail closed.
    monkeypatch.setattr(data_mod, "_read_mp4_frames_cv2", lambda p: [])
    with pytest.raises(RuntimeError, match="Decoded 0 video frames"):
        data_mod._read_mp4_frames(vid)


def test_read_mp4_frames_real_pyav_roundtrip(tmp_path: Path):
    av = pytest.importorskip("av")
    vid = tmp_path / "r.mp4"
    with av.open(str(vid), "w") as c:
        st = c.add_stream("mpeg4", rate=10)
        st.width, st.height, st.pix_fmt = 32, 32, "yuv420p"
        for i in range(5):
            f = av.VideoFrame.from_ndarray(np.full((32, 32, 3), 40 * i, dtype=np.uint8), format="rgb24")
            for pk in st.encode(f):
                c.mux(pk)
        for pk in st.encode():
            c.mux(pk)
    out = data_mod._read_mp4_frames(vid)
    assert out.shape == (5, 32, 32, 3) and out.dtype == np.uint8


# ---------------------------------------------------------------------------
# Test: Single Stacked [clean; aug] Forward == Two-Forward Paired Recipe (one model.forward per microstep)
# ---------------------------------------------------------------------------

_VLA_BATCH_KEYS = ("actions_gt", "proprio", "gripper_vel", "p_target_gt", "p_ref_gt", "vla_valid")


def _two_forward_paired_reference(policy_model, batch, lambda_pair: float, lambda_contact: float):
    """Reference paired recipe with SEPARATE clean and aug forwards (live `paired_dist_out` on the aug pass)."""
    from spatial_v2.vla_expert import QwenOFTHead

    common = dict(
        input_ids=batch["input_ids"],
        attention_mask=batch["attention_mask"],
        prompt_attention_mask=batch["prompt_attention_mask"],
        timestamps=batch["timestamps"],
        view_mask=batch["view_mask"],
        world_to_base_T=None,
        base_transform_valid=None,
        return_logits=False,
        allow_full_prompt_slots=False,
        run_aux_tap_heads=False,
    )
    base = {k: batch[k] for k in _VLA_BATCH_KEYS}
    out_c, loss_c, _ = policy_model(rgb_qwen=batch["rgb_qwen"], rgb_da3=batch["rgb_da3"], batch=base, **common)
    dist_c = out_c.action_distribution
    aug_b = dict(base)
    aug_b["paired_dist_out"] = dist_c
    out_a, loss_a, _ = policy_model(rgb_qwen=batch["rgb_qwen_aug"], rgb_da3=batch["rgb_da3_aug"], batch=aug_b, **common)
    dist_a = out_a.action_distribution
    l_pair_extra = QwenOFTHead.compute_paired_view_consistency_loss(
        dist_a, dist_c, pair_action_weight=lambda_pair, pair_pos_weight=lambda_contact
    )
    total = 0.5 * (loss_c + loss_a) + 0.5 * l_pair_extra
    metrics = train_mod.compute_decomposed_vla_metrics(
        dist_clean=dist_c,
        dist_aug=dist_a,
        actions_gt=batch["actions_gt"],
        p_target_gt=batch["p_target_gt"],
        p_ref_gt=batch["p_ref_gt"],
        lambda_pair=lambda_pair,
        lambda_contact=lambda_contact,
    )
    metrics["total_loss"] = float(total.detach().item())
    return total, metrics, dist_c, dist_a


def _attach_tiny_policy(qa_bundle: Path):
    policy_model, _ = train_mod.load_libero_policy_bundle(
        qa_bundle, device="cpu", param_dtype=torch.float32, require_geo_to_base=False
    )
    train_mod.seed_everything(17)
    train_mod.attach_libero_qwen_oft_head(
        policy_model, enable_canonical_contact=True, lambda_pair=0.35, lambda_contact=0.50, keep_canonical_head_fp32=True
    )
    return policy_model


def _grads(model) -> dict:
    return {n: p.grad.detach().clone() for n, p in model.named_parameters() if p.grad is not None}


def test_paired_single_stacked_forward_matches_two_forward_losses_and_grads(tmp_path: Path):
    qa_bundle = _build_qa_sealed_tiny_bundle(tmp_path / "qa_bundle_stack", seed=17)
    policy_model = _attach_tiny_policy(qa_bundle)
    policy_model.eval()  # dropout off -> both recipes are deterministic

    ds = data_mod.SyntheticLiberoContactDataset(
        num_samples=8, qwen_hw=(128, 128), da3_hw=(112, 112), seq_len=16,
        vocab_size=int(policy_model.s2.lm.config.text_config.vocab_size), seed=17,
    )
    batch = data_mod.collate_libero_contact_batch([ds[0], ds[1], ds[2]])
    bsz = int(batch["rgb_qwen"].shape[0])
    assert not torch.equal(batch["rgb_qwen"], batch["rgb_qwen_aug"]), "synthetic aug view must differ from clean"

    # Stacking contract: [clean; aug] for image keys, [x; x] for shared keys, *_aug keys dropped
    stacked, n_clean = train_mod.stack_clean_aug_batch(batch)
    assert n_clean == bsz
    assert "rgb_qwen_aug" not in stacked and "rgb_da3_aug" not in stacked
    for k in ("rgb_qwen", "rgb_da3"):
        assert torch.equal(stacked[k][:bsz], batch[k]) and torch.equal(stacked[k][bsz:], batch[k + "_aug"])
    for k in ("input_ids", "attention_mask", "timestamps", "view_mask", "proprio", "actions_gt", "vla_valid"):
        assert torch.equal(stacked[k][:bsz], batch[k]) and torch.equal(stacked[k][bsz:], batch[k])

    calls = {"policy": 0, "s2": 0}
    captured = {}

    def _count(name):
        def _hook(_m, _a):
            calls[name] += 1
        return _hook

    def _capture(_m, _a, out):
        captured["dist"] = out[0].action_distribution

    h1 = policy_model.register_forward_pre_hook(_count("policy"))
    h2 = policy_model.s2.register_forward_pre_hook(_count("s2"))
    h3 = policy_model.register_forward_hook(_capture)
    policy_model.zero_grad(set_to_none=True)
    loss_new, m_new = train_mod.run_paired_vla_microstep(
        train_engine=policy_model, gpu_batch=batch, use_paired_views=True, lambda_pair=0.35, lambda_contact=0.50,
        amp_device_type="cpu", amp_dtype=torch.float32, use_amp=False,
    )
    assert calls == {"policy": 1, "s2": 1}, f"paired microstep must run exactly ONE model.forward, got {calls}"
    loss_new.backward()
    g_new = _grads(policy_model)
    h1.remove(); h2.remove(); h3.remove()
    dist_stacked = captured["dist"]
    assert dist_stacked.actions_mean.shape[0] == 2 * bsz

    policy_model.zero_grad(set_to_none=True)
    loss_ref, m_ref, dist_c, dist_a = _two_forward_paired_reference(policy_model, batch, 0.35, 0.50)
    loss_ref.backward()
    g_ref = _grads(policy_model)

    # Outputs: stacked halves equal the separate clean / aug forwards (no cross-batch coupling in forward)
    d_clean, d_aug = train_mod.split_action_distribution(dist_stacked, bsz)
    for fld in ("actions_mean", "actions_log_std", "p_target_base", "p_ref_base", "r_target", "r_ref", "actions_canon"):
        for half, ref in ((d_clean, dist_c), (d_aug, dist_a)):
            a, b = getattr(half, fld), getattr(ref, fld)
            assert (a is None) == (b is None), fld
            if a is not None:
                assert torch.allclose(a, b, atol=1e-5, rtol=1e-5), f"{fld} max diff {(a - b).abs().max().item()}"

    # Losses: identical total, l_action, l_contact, l_pair within 1e-5 FP32
    assert abs(float(loss_new.item()) - float(loss_ref.item())) <= 1e-5 * max(1.0, abs(float(loss_ref.item())))
    for k in ("total_loss", "l_action", "l_contact", "l_pair_cons", "pair_act_l1"):
        assert abs(m_new[k] - m_ref[k]) <= 1e-5 * max(1.0, abs(m_ref[k])), f"{k}: new={m_new[k]} ref={m_ref[k]}"
    assert m_new["l_pair_cons"] > 0.0 and m_new["l_action"] > 0.0 and m_new["l_contact"] > 0.0

    # Gradients: same parameter set, same values
    assert set(g_new) == set(g_ref)
    g_scale = max(float(g.abs().max().item()) for g in g_ref.values())
    worst = max(float((g_new[n] - g_ref[n]).abs().max().item()) for n in g_ref)
    assert g_scale > 0.0 and worst <= 1e-5 * max(1.0, g_scale), f"grad mismatch {worst} (scale {g_scale})"

    # Partial vla_valid: stacked path keeps [m; m] rows, equal to the two-forward recipe on the valid rows only
    part = dict(batch)
    part["vla_valid"] = torch.tensor([True, False, True])
    calls.update(policy=0, s2=0)
    h1 = policy_model.register_forward_pre_hook(_count("policy"))
    with torch.no_grad():
        loss_part, m_part = train_mod.run_paired_vla_microstep(
            train_engine=policy_model, gpu_batch=part, use_paired_views=True, lambda_pair=0.35, lambda_contact=0.50,
            amp_device_type="cpu", amp_dtype=torch.float32, use_amp=False,
        )
        h1.remove()
        sel = part["vla_valid"]
        sub = {k: v[sel] for k, v in part.items()}
        loss_sub, m_sub, _, _ = _two_forward_paired_reference(policy_model, sub, 0.35, 0.50)
    assert calls["policy"] == 1
    assert abs(float(loss_part.item()) - float(loss_sub.item())) <= 1e-5 * max(1.0, abs(float(loss_sub.item())))
    for k in ("l_action", "l_contact", "l_pair_cons"):
        assert abs(m_part[k] - m_sub[k]) <= 1e-5 * max(1.0, abs(m_sub[k])), f"partial {k}: {m_part[k]} vs {m_sub[k]}"

    # No paired views -> single clean forward, no pair term
    calls.update(policy=0, s2=0)
    h1 = policy_model.register_forward_pre_hook(_count("policy"))
    with torch.no_grad():
        _, m_clean = train_mod.run_paired_vla_microstep(
            train_engine=policy_model, gpu_batch=batch, use_paired_views=False, lambda_pair=0.35, lambda_contact=0.50,
            amp_device_type="cpu", amp_dtype=torch.float32, use_amp=False,
        )
    h1.remove()
    assert calls["policy"] == 1 and m_clean["l_pair_cons"] == 0.0


# ---------------------------------------------------------------------------
# Test: 2-Rank Gloo FSDP2 + Gradient Checkpointing Paired Step (JOB 177309 setup)
# ---------------------------------------------------------------------------


def _emulate_torch26_fsdp2_pre_forward() -> None:
    """Make FSDP2 `_pre_forward` skip the unshard for a unit in `PRE_BACKWARD`, as torch 2.6 does.

    torch >= 2.7 re-unshards there ("nested FSDP and multiple forward passes before backward"); torch 2.6
    (Orchard JOB 177309) returns early, so a checkpoint recompute after that unit's post-backward reshard
    sees a sharded DTensor weight. torch 2.6 FSDP2 itself cannot run nested units on CPU, so the CPU test
    reproduces the 2.6 branch on the installed torch. Call before `fully_shard` (hooks bind at wrap time).
    """
    from torch.distributed.fsdp._fully_shard._fsdp_common import TrainingState
    from torch.distributed.fsdp._fully_shard._fsdp_state import FSDPState

    if getattr(FSDPState, "_torch26_emulated", False):
        return
    orig = FSDPState._pre_forward

    def _pre_forward_torch26(self, module, args, kwargs):
        if self._training_state == TrainingState.PRE_BACKWARD:
            return args, kwargs
        return orig(self, module, args, kwargs)

    FSDPState._pre_forward = _pre_forward_torch26
    FSDPState._torch26_emulated = True


def _fsdp2_ckpt_paired_worker(
    rank: int, world_size: int, port: int, qa_bundle_str: str, out_dir_str: str, emulate_torch26: bool = False
) -> None:
    import datetime

    from torch.distributed.fsdp import FSDPModule

    if emulate_torch26:
        _emulate_torch26_fsdp2_pre_forward()

    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    os.environ["RANK"] = str(rank)
    os.environ["LOCAL_RANK"] = str(rank)
    os.environ["WORLD_SIZE"] = str(world_size)
    dist.init_process_group(backend="gloo", rank=rank, world_size=world_size, timeout=datetime.timedelta(seconds=300))
    res = {"rank": rank, "torch": torch.__version__, "emulate_torch26": bool(emulate_torch26)}
    try:
        # Same path as run_training: FP32 FSDP2 master weights + HF non-reentrant gradient checkpointing
        policy_model, _ = train_mod.load_or_init_model(
            bundle_dir=qa_bundle_str, tiny_synthetic_init=False, device=torch.device("cpu"), sharding="fsdp2",
            gradient_checkpointing=True, enable_canonical_contact=True, lambda_pair=0.35, lambda_contact=0.50,
            freeze_qwen_vision=False, seed=17,
        )
        lm_text = policy_model.s2.lm.model.language_model
        res["grad_ckpt_layers"] = sum(
            1 for m in lm_text.modules() if m is not lm_text and bool(getattr(m, "gradient_checkpointing", False))
        ) + int(bool(getattr(lm_text, "gradient_checkpointing", False)))
        train_mod.apply_libero_fsdp2_mixed_precision(policy_model)
        res["sharded_in_proj_qkv"] = sum(
            1 for n, m in policy_model.named_modules() if n.endswith("linear_attn.in_proj_qkv") and isinstance(m, FSDPModule)
        )
        train_mod.seed_everything(17 + rank)
        opt = torch.optim.AdamW(
            policy_model.build_param_groups(lm_lr=1e-3, frontend_lr=1e-3, head_lr=2e-3, weight_decay=0.01),
            betas=(0.9, 0.95),
        )
        ds = data_mod.SyntheticLiberoContactDataset(
            num_samples=16, qwen_hw=(128, 128), da3_hw=(112, 112), seq_len=16,
            vocab_size=int(policy_model.s2.lm.config.text_config.vocab_size), seed=17,
        )
        calls = {"n": 0}

        def _count(_m, _a):
            calls["n"] += 1

        hook = policy_model.register_forward_pre_hook(_count)
        policy_model.train()
        res["losses"], res["forwards"], res["grad_ok"] = [], [], []
        for step in range(2):
            i0 = rank * 8 + step * 2
            batch = data_mod.collate_libero_contact_batch([ds[i0], ds[i0 + 1]])
            opt.zero_grad(set_to_none=True)
            calls["n"] = 0
            loss, metrics = train_mod.run_paired_vla_microstep(
                train_engine=policy_model, gpu_batch=batch, use_paired_views=True, lambda_pair=0.35,
                lambda_contact=0.50, amp_device_type="cpu", amp_dtype=torch.float32, use_amp=False,
            )
            res["forwards"].append(calls["n"])
            loss.backward()
            gmax = [
                float(p.grad.full_tensor().abs().max().item()) if hasattr(p.grad, "full_tensor") else float(p.grad.abs().max().item())
                for p in policy_model.parameters()
                if p.grad is not None
            ]
            res["grad_ok"].append(bool(gmax) and all(np.isfinite(gmax)) and max(gmax) > 0.0)
            res["losses"].append(float(loss.item()))
            res["l_pair_cons"] = float(metrics["l_pair_cons"])
            opt.step()
        hook.remove()

        # Diagnostic: the two-forward-then-one-backward recipe under the same FSDP2 + checkpoint setup
        try:
            opt.zero_grad(set_to_none=True)
            batch = data_mod.collate_libero_contact_batch([ds[rank * 8 + 4], ds[rank * 8 + 5]])
            loss_ref, _, _, _ = _two_forward_paired_reference(policy_model, batch, 0.35, 0.50)
            loss_ref.backward()
            res["two_forward_error"] = None
        except RuntimeError as exc:
            res["two_forward_error"] = str(exc).splitlines()[0][:300]
        res["status"] = "OK"
    except Exception as exc:  # surface the worker failure in the parent assertion
        res["status"] = f"FAIL {type(exc).__name__}: {str(exc).splitlines()[0][:400] if str(exc) else ''}"
        raise
    finally:
        Path(out_dir_str, f"rank{rank}_emu{int(emulate_torch26)}.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
        dist.destroy_process_group()


def test_two_rank_gloo_fsdp2_grad_ckpt_paired_microstep_backward(tmp_path: Path):
    qa_bundle = _build_qa_sealed_tiny_bundle(tmp_path / "qa_bundle_ckpt", seed=17)
    out_dir = tmp_path / "fsdp2_ckpt"
    out_dir.mkdir()
    # emulate_torch26=True reproduces the JOB 177309 FSDP2 branch; False runs the installed torch as is
    for emulate in (True, False):
        mp.spawn(
            _fsdp2_ckpt_paired_worker,
            args=(2, _find_free_port(), str(qa_bundle), str(out_dir), emulate),
            nprocs=2,
            join=True,
        )
        for rank in range(2):
            res = json.loads((out_dir / f"rank{rank}_emu{int(emulate)}.json").read_text(encoding="utf-8"))
            assert res["status"] == "OK", res
            assert res["grad_ckpt_layers"] > 0, "gradient checkpointing must be active on the LM decoder"
            assert res["sharded_in_proj_qkv"] > 0, "linear_attn.in_proj_qkv must be its own FSDP2 unit (177309 setup)"
            assert res["forwards"] == [1, 1], res["forwards"]
            assert all(res["grad_ok"]) and all(np.isfinite(res["losses"])), res
            assert res["l_pair_cons"] > 0.0
            if emulate:
                # Two forwards before one backward fail exactly as JOB 177309 did; the stacked forward does not
                err = res["two_forward_error"]
                assert err is not None and "mixed torch.Tensor and DTensor" in err, res


# ---------------------------------------------------------------------------
# Carbon audit #2 (P1-1, P1-2, P1-4): multi-cell eval summary, invalid-VLA gating, Stage-4 step counters
# ---------------------------------------------------------------------------


def test_eval_summary_multi_cell_merge_and_paired_cam_drop(tmp_path: Path, monkeypatch):
    """Two launcher calls (`libero_spatial:50`, then `plus_camera:libero_spatial`) share one `--out-dir`."""

    class _StubPolicy:
        geo_to_base_mode = "learned_se3"
        fp32_receipt = {"ok": True}

        def __init__(self, **kw):
            self.kw = kw

        def latency_summary(self):
            return {"p50_ms": 1.0}

    rates = {"libero_spatial:50": 80.0, "plus_camera:libero_spatial": 62.5}

    def _stub_cell(policy, cell_spec, out_dir, **kw):
        head, _, tail = cell_spec.partition(":")
        suite = tail if head == "plus_camera" else head
        return {"cell": cell_spec, "suite": suite, "rate_pct": rates[cell_spec], "episodes": 8}

    monkeypatch.setattr(eval_mod, "SpatialV2LiberoPolicy", _StubPolicy)
    monkeypatch.setattr(eval_mod, "run_libero_cell", _stub_cell)
    out = tmp_path / "eval"
    ids_json = tmp_path / "plus_camera_ids.json"
    ids_json.write_text(json.dumps({"ids": {"libero_spatial": [3, 7]}}), encoding="utf-8")
    common = ["--bundle-dir", str(tmp_path / "bundle"), "--out-dir", str(out), "--device", "cpu",
              "--plus-camera-ids", str(ids_json)]
    eval_mod.main(common + ["--cells", "libero_spatial:50"])
    s1 = json.loads((out / "eval_summary.json").read_text())
    assert set(s1["cells"]) == {"libero_spatial:50"} and s1["paired_cam_drop_pp"] is None
    eval_mod.main(common + ["--cells", "plus_camera:libero_spatial"])
    s2 = json.loads((out / "eval_summary.json").read_text())
    assert set(s2["cells"]) == {"libero_spatial:50", "plus_camera:libero_spatial"}
    assert s2["cells"]["libero_spatial:50"]["rate_pct"] == 80.0
    assert s2["paired_cam_drop_pp"] == 17.5 and s2["paired_cam_drop_pp_by_suite"] == {"libero_spatial": 17.5}
    assert set(s2["latency_by_cell"]) == {"libero_spatial:50", "plus_camera:libero_spatial"}
    # Re-running one cell overwrites only that cell; a summary from another bundle fails closed.
    rates["plus_camera:libero_spatial"] = 70.0
    eval_mod.main(common + ["--cells", "plus_camera:libero_spatial"])
    s3 = json.loads((out / "eval_summary.json").read_text())
    assert len(s3["cells"]) == 2 and s3["paired_cam_drop_pp"] == 10.0
    with pytest.raises(RuntimeError, match="fresh --out-dir"):
        eval_mod.main(["--bundle-dir", str(tmp_path / "other"), "--out-dir", str(out), "--device", "cpu",
                       "--plus-camera-ids", str(ids_json), "--cells", "libero_spatial:50"])
    # Single-call two-cell path still pairs within the call.
    out2 = tmp_path / "eval2"
    eval_mod.main(["--bundle-dir", str(tmp_path / "bundle"), "--out-dir", str(out2), "--device", "cpu",
                   "--plus-camera-ids", str(ids_json), "--cells", "libero_spatial:50,plus_camera:libero_spatial"])
    assert json.loads((out2 / "eval_summary.json").read_text())["paired_cam_drop_pp"] == 10.0


def test_all_invalid_vla_batch_gates_pair_extra_to_zero_gradient(tmp_path: Path):
    """`vla_valid` all False: `0.5 * l_pair_extra` is gated by 0.0 and invalid targets never reach the metrics."""
    qa_bundle = _build_qa_sealed_tiny_bundle(tmp_path / "qa_bundle_invalid", seed=17)
    policy_model = _attach_tiny_policy(qa_bundle)
    policy_model.eval()
    ds = data_mod.SyntheticLiberoContactDataset(
        num_samples=4, qwen_hw=(128, 128), da3_hw=(112, 112), seq_len=16,
        vocab_size=int(policy_model.s2.lm.config.text_config.vocab_size), seed=17,
    )
    batch = data_mod.collate_libero_contact_batch([ds[0], ds[1]])

    def _run(b, lp, lc):
        policy_model.zero_grad(set_to_none=True)
        loss, m = train_mod.run_paired_vla_microstep(
            train_engine=policy_model, gpu_batch=b, use_paired_views=True, lambda_pair=lp, lambda_contact=lc,
            amp_device_type="cpu", amp_dtype=torch.float32, use_amp=False,
        )
        loss.backward()
        return loss, m, _grads(policy_model)

    # Sanity: on a valid batch the explicit pair term moves the gradients.
    _, m_v, g_v_hi = _run(batch, 5.0, 5.0)
    _, _, g_v_lo = _run(batch, 0.0, 0.0)
    assert m_v["l_pair_cons"] > 0.0 and m_v["vla_valid_rows"] == 2
    assert max(float((g_v_hi[n] - g_v_lo[n]).abs().max().item()) for n in g_v_hi if n in g_v_lo) > 0.0

    bad = dict(batch)
    bad["vla_valid"] = torch.zeros_like(batch["vla_valid"], dtype=torch.bool)
    loss_hi, m_hi, g_hi = _run(bad, 5.0, 5.0)
    loss_lo, m_lo, g_lo = _run(bad, 0.0, 0.0)
    assert m_hi == {"total_loss": float(loss_hi.detach().item()), "vla_valid_rows": 0}
    assert all(math.isfinite(float(v)) for v in m_hi.values())
    assert abs(float(loss_hi.item()) - float(loss_lo.item())) <= 1e-7 * max(1.0, abs(float(loss_lo.item())))
    assert set(g_hi) == set(g_lo)
    worst = max((float((g_hi[n] - g_lo[n]).abs().max().item()) for n in g_hi), default=0.0)
    assert worst == 0.0, f"pair-consistency gradient leaked on an all-invalid batch: {worst}"
    # The train loop's metric means skip the microbatch (no VLA keys -> NaN default -> not counted).
    assert all(k not in m_hi for k in ("l_action", "l_contact", "l_pair_cons", "pair_act_l1", "tgt_err_cm"))


def test_stage4_optimizer_steps_reset_and_parent_provenance(tmp_path: Path):
    train_mod.seed_everything(17)
    ucfg = SpatialV2UnifiedConfig.spatial_v2_v1(vla_head_mode="none", tiny=True, fast_deltanet_backend="solve_triangular",
                                                attention_mode="bidirectional", canonical_contact_conditioning=False)
    qa_model = SpatialV2.from_unified_config(ucfg, gradient_checkpointing=False, param_dtype=torch.float32)
    qa_model.optimizer_steps = 10
    qa_model.trained_subsystems = {"lm": True, "geometry": True, "slots": True, "vla": False}
    parent = tmp_path / "parent10"
    qa_model.save_unified_bundle(parent)
    args = train_mod.parse_args([
        "--bundle-dir", str(parent), "--synthetic-data", "--out-dir", str(tmp_path / "run"),
        "--export-bundle-dir", str(tmp_path / "vla_bundle"), "--sharding", "none", "--steps", "2",
        "--warmup-steps", "1", "--batch-size", "1", "--grad-accum", "1", "--qwen-size", "128", "--da3-size", "112",
        "--seq-len", "16", "--no-grad-ckpt", "--seed", "17", "--freeze-qwen-vision",
    ])
    summary = train_mod.run_training(args)
    assert summary["optimizer_steps"] == 2, summary["optimizer_steps"]
    assert summary["parent_optimizer_steps"] == 10 and summary["cumulative_optimizer_steps"] == 12
    assert summary["parent_trained_subsystems"] == {"lm": True, "geometry": True, "slots": True, "vla": False}
    assert summary["trained_subsystems"]["vla"] is True and summary["trained_subsystems"]["geo_to_base"] is True
    rs = json.loads((tmp_path / "run" / "run_summary.json").read_text())
    assert rs["optimizer_steps"] == 2 and rs["cumulative_optimizer_steps"] == 12
    reloaded, _ = train_mod.load_libero_policy_bundle(tmp_path / "vla_bundle", device="cpu", param_dtype=torch.float32,
                                                      offline=True, require_geo_to_base=True)
    assert reloaded.s2.optimizer_steps == 2
    meta_txt = "".join(p.read_text() for p in (tmp_path / "vla_bundle").glob("*.json"))
    assert '"cumulative_optimizer_steps": 12' in meta_txt and '"parent_optimizer_steps": 10' in meta_txt


# ---------------------------------------------------------------------------
# Split-env closed-loop eval: e_lb MuJoCo client <-> e_sv libero_policy_worker.py subprocess
# ---------------------------------------------------------------------------


def _build_tiny_vla_bundle(tmp_path: Path) -> Path:
    qa_bundle = _build_qa_sealed_tiny_bundle(tmp_path / "qa_w", seed=17)
    args = train_mod.parse_args(
        ["--bundle-dir", str(qa_bundle), "--synthetic-data", "--out-dir", str(tmp_path / "run_w"),
         "--export-bundle-dir", str(tmp_path / "vla_w"), "--sharding", "none", "--steps", "1", "--batch-size", "2",
         "--qwen-size", "128", "--da3-size", "112", "--seq-len", "16", "--no-grad-ckpt", "--seed", "17"]
    )
    train_mod.run_training(args)
    return tmp_path / "vla_w"


def _worker_pythonpath() -> str:
    return os.pathsep.join([str(THIS_DIR), str(ROOT), os.environ.get("PYTHONPATH", "")])


def test_libero_policy_worker_subprocess_roundtrip_matches_in_process(tmp_path: Path):
    """The e_sv worker returns bit-identical chunks to the in-process policy; replan velocity stays dt=1."""
    vla_dir = _build_tiny_vla_bundle(tmp_path)
    kw = dict(device="cpu", dtype=torch.float32, fast_deltanet_backend="solve_triangular", replan_steps=4)
    local = eval_mod.SpatialV2LiberoPolicy(bundle_dir=vla_dir, **kw)
    remote = eval_mod.RemoteSpatialV2LiberoPolicy(
        bundle_dir=vla_dir, policy_python=sys.executable, device="cpu", dtype_name="fp32",
        fast_deltanet_backend="solve_triangular", replan_steps=4, worker_pythonpath=_worker_pythonpath(),
        startup_timeout_s=600, call_timeout_s=300,
    )
    try:
        rd = remote.worker_ready
        assert rd["single_checkpoint_verified"] is True and rd["da3_metric_exported"] is False
        assert rd["model_weight_files"] and rd["extra_safetensors"] == [] and rd["has_geo_to_base_aligner"] is True
        assert rd["geo_to_base_mode"] == "learned_se3" and rd["external_tools"] == 0
        # One untimed startup warmup forward ran in the worker; the timed lists start empty
        assert rd["warmup"]["calls"] == 1 and len(rd["warmup"]["latency_ms"]) == 1 and remote.latencies_ms == []
        assert remote.warmup() == rd["warmup"] and remote.nonfinite_action_chunks == 0
        assert remote.chunk_shape == local.chunk_shape == (8, 7)
        assert remote.fp32_receipt == local.fp32_receipt
        rng = np.random.default_rng(3)
        lang = data_mod.LIBERO_SPATIAL_INSTRUCTIONS[0]
        # 1. Single replan: identical chunk + diagnostics
        w = rng.integers(0, 256, size=(256, 256, 3), dtype=np.uint8)
        a = rng.integers(0, 256, size=(256, 256, 3), dtype=np.uint8)
        p = np.array([-0.15, 0.10, 1.05, 3.14, 0.0, 0.0, 0.038, -0.038], dtype=np.float32)
        v = np.array([0.1, -0.2, 0.05], dtype=np.float32)
        c_l, _, d_l = local.predict_action_chunk(w, a, p, lang=lang, gripper_vel=v)
        c_r, lat_r, d_r = remote.predict_action_chunk(w, a, p, lang=lang, gripper_vel=v)
        np.testing.assert_array_equal(c_l, c_r)
        assert lat_r > 0.0 and d_r["applied_learned_se3"] is True and d_r["pose_free_inference"] is True
        assert d_r["gripper_vel"] == pytest.approx(d_l["gripper_vel"])
        # 2. 10 simulator steps with replan_steps=4: the client-side tracker feeds exact dt=1 velocity at each replan
        local.reset(lang)
        remote.reset(lang)
        for t in range(10):
            pt = p.copy()
            pt[:3] += 0.003 * t
            np.testing.assert_array_equal(local.step_env_action(w, a, pt), remote.step_env_action(w, a, pt))
            np.testing.assert_array_equal(local.last_gripper_vel, remote.last_gripper_vel)
        assert len(remote.latencies_ms) == 1 + 3  # one direct call + replans at t = 0, 4, 8
        lat = remote.latency_summary()
        assert lat["policy_runtime"] == "subprocess_worker" and lat["ipc_roundtrip_p50_ms"] > 0.0
        # 3. A bad request fails closed on the client
        remote._send({"cmd": "predict", "instruction": lang})
        with pytest.raises(RuntimeError, match="libero_policy_worker error"):
            remote._recv(timeout_s=120)
    finally:
        remote.close()
    assert remote._proc.poll() == 0

    # 4. CLI: --policy-python offline smoke writes the subprocess runtime receipt
    out = tmp_path / "eval_remote"
    old_pp = os.environ.get("POLICY_PYTHONPATH")
    os.environ["POLICY_PYTHONPATH"] = _worker_pythonpath()
    try:
        eval_mod.main(["--bundle-dir", str(vla_dir), "--out-dir", str(out), "--device", "cpu", "--dtype", "fp32",
                       "--policy-python", sys.executable, "--offline-smoke", "--smoke-steps", "3"])
    finally:
        if old_pp is None:
            os.environ.pop("POLICY_PYTHONPATH", None)
        else:
            os.environ["POLICY_PYTHONPATH"] = old_pp
    rec = json.loads((out / "eval_summary.json").read_text())
    assert rec["policy_runtime"]["mode"] == "subprocess_worker"
    assert rec["policy_runtime"]["single_checkpoint_verified"] is True
    assert rec["all_finite"] is True and rec["action_chunk_shape"] == [8, 7]


def test_eval_client_imports_no_model_stack_and_plus_ids_fail_closed(tmp_path: Path):
    """e_lb has no transformers/safetensors: importing the eval client must not pull the model stack."""
    import subprocess

    code = (
        "import sys; sys.path[:0] = [sys.argv[1]]; import eval_spatial_v2_libero as e; "
        "bad = [m for m in ('transformers', 'safetensors', 'spatial_v2', 'geo_to_base', 'train_spatial_v2_libero') "
        "if m in sys.modules]; assert not bad, bad; print('CLEAN', e.ROOT)"
    )
    res = subprocess.run([sys.executable, "-B", "-c", code, str(THIS_DIR)], capture_output=True, text=True,
                         env={**os.environ, "PYTHONPATH": ""}, check=False)
    assert res.returncode == 0 and "CLEAN" in res.stdout, res.stderr[-2000:]
    assert eval_mod.ROOT == THIS_DIR.parent  # portable code root (Orchard /tmp), not a Trinity path

    with pytest.raises(FileNotFoundError, match="does not exist"):
        eval_mod._load_plus_camera_task_ids("libero_spatial", tmp_path / "missing.json")
    ids = tmp_path / "ids.json"
    ids.write_text(json.dumps({"ids": {"libero_spatial": [5, 9, 11]}}), encoding="utf-8")
    assert eval_mod._load_plus_camera_task_ids("libero_spatial", ids) == [5, 9, 11]
    with pytest.raises(KeyError):
        eval_mod._load_plus_camera_task_ids("libero_goal", ids)
    prov = eval_mod.plus_camera_ids_provenance(ids)
    assert len(prov["plus_camera_ids_sha256"]) == 64
    missing_args = eval_mod.parse_args(["--bundle-dir", "b", "--out-dir", str(tmp_path / "o"),
                                        "--plus-camera-ids", str(tmp_path / "missing.json"),
                                        "--cells", "plus_camera:libero_spatial"])
    with pytest.raises(FileNotFoundError, match="plus_camera cell requested"):
        eval_mod._run_eval(missing_args, object(), tmp_path / "o")
    a = eval_mod.parse_args(["--bundle-dir", "b", "--out-dir", "o", "--max-tasks", "1", "--max-episodes-per-task", "1",
                             "--plus-camera-ids", str(ids)])
    assert a.limit_tasks == 1 and a.max_episodes_per_task == 1 and a.plus_camera_ids_json == str(ids)
    assert a.device == "auto" and a.policy_python == ""


_FAKE_GCLOUD = r"""#!/usr/bin/env bash
echo "gcloud $*" >> "${FAKE_LOG}"
map() { echo "${FAKE_GCS}/${1#gs://}"; }
[ "$1" = storage ] || exit 1; shift
op="$1"; shift
case "${op}" in
  cp)
    [ "$1" = -r ] && shift
    dst="${@: -1}"; srcs=("${@:1:$#-1}")
    [[ "${dst}" == gs://* ]] && dst="$(map "${dst}")"
    [[ "${dst}" == */ ]] && mkdir -p "${dst}"
    mkdir -p "$(dirname "${dst%/}")"
    for src in "${srcs[@]}"; do
      [[ "${src}" == gs://* ]] && src="$(map "${src}")"
      cp -r ${src} "${dst}"
    done ;;
  du)
    [ "$1" = -s ] && shift
    d="$(map "$1")"
    echo "$(find "${d}" -type f -printf '%s\n' | awk '{s += $1} END {printf "%.0f\n", s}')  $1" ;;
  ls)
    [ "$1" = -l ] && shift
    [ -e "$(map "${1%/}")" ] ;;
  *) exit 1 ;;
esac
"""

_FAKE_PY = r"""#!/usr/bin/env bash
{ echo "ARGV $*"; echo "ENV PYTHONPATH=${PYTHONPATH:-} HOME=${HOME} MUJOCO_GL=${MUJOCO_GL:-} LIBERO_CONFIG_PATH=${LIBERO_CONFIG_PATH:-} PYOPENGL_PLATFORM=${PYOPENGL_PLATFORM:-}"; } >> "${FAKE_PY_LOG}"
out=""; prev=""
for a in "$@"; do [ "${prev}" = "--out-dir" ] && out="${a}"; prev="${a}"; done
if [ -n "${out}" ]; then mkdir -p "${out}"; echo '{"cells": {}}' > "${out}/eval_summary.json"; fi
exit 0
"""


def _run_eval_only_launcher(tmp_path: Path, *, with_plus_ids: bool, env_over: Optional[Dict[str, str]] = None,
                            env_drop: Tuple[str, ...] = (), py_lb_body: Optional[str] = None, st_gl: Optional[str] = None,
                            kit_shim_files: Optional[Dict[str, str]] = None):
    import subprocess

    fake = tmp_path / "fake"
    (fake / "bin").mkdir(parents=True)
    gcloud = fake / "bin" / "gcloud"
    gcloud.write_text(_FAKE_GCLOUD)
    gcloud.chmod(0o755)
    py_sv, py_lb = fake / "e_sv_python", fake / "e_lb_python"
    for f in (py_sv, py_lb):
        f.write_text(_FAKE_PY)
        f.chmod(0o755)
    if py_lb_body is not None:
        py_lb.write_text(py_lb_body)
    # Fake GCS bundle (consolidated layout + aligner + tokenizer/)
    gb = fake / "gcs" / "bkt" / "vla" / "s4_smoke" / "vla_consolidated_bundle"
    (gb / "tokenizer").mkdir(parents=True)
    for n, body in (("model_config.json", "{}"), ("dtype_manifest.json", "{}"), ("model_consolidated.safetensors", "W" * 4096),
                    ("geo_to_base_config.json", "{}"), ("geo_to_base_aligner.safetensors", "A" * 512),
                    ("action_norm.json", "{}"), ("tokenizer/tokenizer.json", "{}")):
        (gb / n).write_text(body)
    # Fake Orchard project tree (read-only inputs)
    proj = fake / "project"
    for kind, root in (("libero", "LIBERO-master"), ("plus", "LIBERO-plus-main")):
        (proj / "src" / root / "libero" / "libero").mkdir(parents=True)
        (proj / "cfg" / kind).mkdir(parents=True)
        (proj / "cfg" / kind / "config.yaml").write_text(f"bddl_files: /x/{kind}/bddl\ninit_states: /x/{kind}/init\n")
    (proj / "kit" / "shims").mkdir(parents=True)
    for name, body in (kit_shim_files or {}).items():
        (proj / "kit" / "shims" / name).write_text(body)
    if st_gl is not None:
        (proj / "st").mkdir(parents=True)
        (proj / "st" / "gl").write_text(st_gl)
    if with_plus_ids:
        (proj / "kit" / "plus_camera_ids.json").write_text(json.dumps({"ids": {"libero_spatial": list(range(376))}}))
    for d in ("da3_src", "da3_deps", "gcloud_cfg"):
        (fake / d).mkdir()
    work = tmp_path / "work"
    env = {
        **os.environ,
        "PATH": f"{fake / 'bin'}:{os.environ['PATH']}",
        "FAKE_LOG": str(fake / "gcloud.log"), "FAKE_GCS": str(fake / "gcs"), "FAKE_PY_LOG": str(fake / "py.log"),
        "EVAL_ONLY_BUNDLE_GCS": "gs://bkt/vla/s4_smoke/vla_consolidated_bundle/",
        "EVAL_CELLS": "libero_spatial:1,plus_camera:libero_spatial",
        "EVAL_MAX_TASKS": "1", "EVAL_MAX_EPISODES_PER_TASK": "1",
        "ORCHARD_PROJECT": str(proj), "PYTHON_BIN": str(py_sv), "EVAL_PYTHON_BIN": str(py_lb),
        "DA3_SRC_DIR": str(fake / "da3_src"), "DA3_DEPS_DIR": str(fake / "da3_deps"),
        "CLOUDSDK_CONFIG": str(fake / "gcloud_cfg"), "ORCH_GCLOUD_SRC": str(fake / "gcloud_cfg"),
        "WORK_ROOT": str(work), "SKIP_TMP_SPACE_CHECK": "1", "SKIP_IMPORT_PREFLIGHT": "1",
        "GCS_OUT_PREFIX": "gs://bkt/out/evalonly_test", "MUJOCO_GL": "egl",
    }
    for k in ("GCS_LIVE_LOG_URI", "SLURM_JOB_ID", "GCS_SEALED_BUNDLE", "GCS_LIBERO_TAR", "SYNTHETIC_SMOKE", "RUN_ID",
              "PYTHONPATH", "PLUS_CAMERA_IDS_JSON", "LIBERO_MASTER_ROOT", "LIBERO_PLUS_ROOT"):
        env.pop(k, None)
    env.update(env_over or {})
    for k in env_drop:
        env.pop(k, None)
    res = subprocess.run(["bash", str(THIS_DIR / "orchard_vla_libero_s2_launch.sh")], env=env, capture_output=True,
                         text=True, check=False, timeout=300)
    return res, work, {"gcloud_log": fake / "gcloud.log", "py_log": fake / "py.log", "proj": proj, "py_sv": py_sv,
                       "gcs": fake / "gcs"}


def test_orchard_launcher_eval_only_bundle_split_env_dry_run(tmp_path: Path):
    """EVAL_ONLY_BUNDLE_GCS: no training/data staging, verified bundle pull, e_lb client + e_sv worker per cell."""
    import subprocess

    launcher = THIS_DIR / "orchard_vla_libero_s2_launch.sh"
    assert subprocess.run(["bash", "-n", str(launcher)], check=False).returncode == 0
    res, work, f = _run_eval_only_launcher(tmp_path / "ok", with_plus_ids=True)
    assert res.returncode == 0, f"STDOUT:\n{res.stdout[-3000:]}\nSTDERR:\n{res.stderr[-3000:]}"
    glog = f["gcloud_log"].read_text()
    pylog = f["py_log"].read_text()
    assert "storage cp -r gs://bkt/vla/s4_smoke/vla_consolidated_bundle/*" in glog
    assert "storage du -s gs://bkt/vla/s4_smoke/vla_consolidated_bundle" in glog
    assert "EVAL-ONLY bundle verified" in res.stdout
    # Training never ran and no Stage-3 bundle / dataset was staged
    assert "torch.distributed.run" not in pylog and "train_spatial_v2_libero.py" not in pylog
    assert not any(x in glog for x in ("sealed_bundle", "libero_data.tar", "da3_src.tar"))
    argvs = [ln for ln in pylog.splitlines() if ln.startswith("ARGV") and "eval_spatial_v2_libero.py" in ln]
    envs = [ln for ln, prev in zip(pylog.splitlines()[1:], pylog.splitlines()) if prev in argvs]
    assert len(argvs) == 2, pylog
    assert "--cells libero_spatial:1" in argvs[0] and "--cells plus_camera:libero_spatial" in argvs[1]
    for a, e in zip(argvs, envs):
        assert f"--policy-python {f['py_sv']}" in a and "--policy-pythonpath" in a
        assert "--max-tasks 1" in a and "--max-episodes-per-task 1" in a
        assert f"--plus-camera-ids {f['proj']}/kit/plus_camera_ids.json" in a
        assert f"HOME={work}/fake_home" in e and "MUJOCO_GL=egl" in e and "PYOPENGL_PLATFORM=egl" in e
        assert "da3_deps" not in e.split("HOME=")[0]  # client PYTHONPATH never carries DA3 deps
        assert f"{f['proj']}/kit/shims" in e
    assert f"PYTHONPATH={f['proj']}/src/LIBERO-master:" in envs[0] and "libero_cfg_master" in envs[0]
    assert f"PYTHONPATH={f['proj']}/src/LIBERO-plus-main:" in envs[1] and "libero_cfg_plus" in envs[1]
    assert (f["gcs"] / "bkt" / "out" / "evalonly_test" / "eval" / "eval_summary.json").is_file()
    assert any("libero_spatial:1" in ln for ln in res.stdout.splitlines() if "Eval: cells=" in ln)

    # Fail closed: plus_camera requested without kit/plus_camera_ids.json
    res2, _, f2 = _run_eval_only_launcher(tmp_path / "noids", with_plus_ids=False)
    assert res2.returncode != 0 and "requests plus_camera" in res2.stderr
    assert "eval_spatial_v2_libero.py" not in (f2["py_log"].read_text() if f2["py_log"].is_file() else "")




# ---------------------------------------------------------------------------
# Neon audit #3: worker DA3-metric key match + fail-fast, launcher preflight order / GL default / eval upload
# ---------------------------------------------------------------------------


def _write_header_only_safetensors(path: Path, names) -> None:
    hdr = {n: {"dtype": "F32", "shape": [1], "data_offsets": [4 * i, 4 * i + 4]} for i, n in enumerate(names)}
    hdr["__metadata__"] = {"format": "pt"}
    raw = json.dumps(hdr).encode("utf-8")
    path.write_bytes(len(raw).to_bytes(8, "little") + raw + b"\0" * (4 * len(names)))


def test_libero_worker_da3_metric_key_match_and_fail_fast_before_model_load(tmp_path: Path, monkeypatch):
    import io
    import types

    import libero_policy_worker as worker

    ok = tmp_path / "ok"
    ok.mkdir()
    _write_header_only_safetensors(ok / "model_consolidated.safetensors", ["geometric_head.w", "lm.symmetric.b", "metric_scale"])
    (ok / "model_config.json").write_text("{}")
    r = worker.verify_single_checkpoint_bundle(ok)
    assert r["da3_metric_tensor_count"] == 0 and r["da3_metric_exported"] is False and r["single_checkpoint_verified"] is True
    bad = tmp_path / "bad"
    bad.mkdir()
    _write_header_only_safetensors(bad / "model_consolidated.safetensors", ["a", "da3.DA3_METRIC_head.w"])
    (bad / "model_config.json").write_text("{}")
    r = worker.verify_single_checkpoint_bundle(bad)
    assert r["da3_metric_tensor_count"] == 1 and r["da3_metric_exported"] is True and r["single_checkpoint_verified"] is False

    # main(): an unverified bundle is rejected before the model stack is imported or SpatialV2LiberoPolicy is built.
    built = []
    stub = types.ModuleType("eval_spatial_v2_libero")

    class _NeverLoad:
        def __init__(self, **kw):
            built.append(kw)
            raise AssertionError("model load must not start for an unverified bundle")

    stub.SpatialV2LiberoPolicy = _NeverLoad
    stub.resolve_device = lambda d: d
    stub.resolve_dtype = lambda d: d
    monkeypatch.setitem(sys.modules, "eval_spatial_v2_libero", stub)
    for bdir, why in ((bad, '"da3_metric_exported": true'), (tmp_path / "missing", '"model_weight_files": []')):
        bdir.mkdir(exist_ok=True)
        proto = io.StringIO()
        monkeypatch.setattr(worker, "_claim_protocol_stdout", lambda: proto)
        monkeypatch.setattr(sys, "argv", ["libero_policy_worker.py", "--bundle-dir", str(bdir), "--device", "cpu"])
        with pytest.raises(SystemExit) as ei:
            worker.main()
        assert ei.value.code == 2 and built == []
        msg = json.loads(proto.getvalue().strip()[len(worker.IPC_PREFIX):])
        assert msg["ready"] is False and "single checkpoint not verified" in msg["error"] and why in msg["error"]


_FAILING_LB_PY = r"""#!/usr/bin/env bash
{ echo "ARGV $*"; echo "ENV PYTHONPATH=${PYTHONPATH:-}"; } >> "${FAKE_PY_LOG}"
exit 3
"""


def test_orchard_launcher_client_preflight_before_bundle_pull_gl_default_and_single_eval_prefix(tmp_path: Path):
    # 1. A broken e_lb env fails before the 43 GB bundle download.
    res, _, f = _run_eval_only_launcher(tmp_path / "pf", with_plus_ids=True, py_lb_body=_FAILING_LB_PY)
    assert res.returncode != 0 and "Eval client import preflight failed" in res.stderr, res.stderr[-2000:]
    glog = f["gcloud_log"].read_text() if f["gcloud_log"].is_file() else ""
    assert "vla_consolidated_bundle" not in glog, glog
    # 2. Passing run: the client preflight runs once, before the bundle pull (one shared log orders both fakes).
    shared = tmp_path / "ord" / "fake" / "gcloud.log"
    res, _, f = _run_eval_only_launcher(tmp_path / "ord", with_plus_ids=True, env_over={"FAKE_PY_LOG": str(shared)})
    assert res.returncode == 0, res.stderr[-3000:]
    lines = shared.read_text().splitlines()
    pre = [i for i, ln in enumerate(lines) if "eval client OK" in ln]
    pull = [i for i, ln in enumerate(lines) if "storage cp -r gs://bkt/vla/s4_smoke/vla_consolidated_bundle/*" in ln]
    assert len(pre) == 1 and len(pull) == 1 and pre[0] < pull[0], lines
    # 3. Empty / whitespace-only st/gl falls back to egl; a real value is whitespace-stripped.
    for gl, want in (("", "egl"), ("  \n", "egl"), ("osmesa\n", "osmesa")):
        res, _, f = _run_eval_only_launcher(tmp_path / f"gl{len(gl)}{want}", with_plus_ids=True, st_gl=gl,
                                            env_drop=("MUJOCO_GL", "PYOPENGL_PLATFORM"))
        assert res.returncode == 0, res.stderr[-3000:]
        envs = [ln for ln in f["py_log"].read_text().splitlines() if ln.startswith("ENV ")]
        assert envs and all(f"MUJOCO_GL={want} " in e and f"PYOPENGL_PLATFORM={want}" in e for e in envs), envs
        assert f"MUJOCO_GL={want}" in res.stdout
    # 4. A GCS_OUT_PREFIX that already ends in /eval never double-nests eval/eval/.
    for pref, root in (("gs://bkt/out/eo2/eval/", "eo2"), ("gs://bkt/out/eo3/eval", "eo3"), ("gs://bkt/out/eo4/", "eo4")):
        res, _, f = _run_eval_only_launcher(tmp_path / root, with_plus_ids=True, env_over={"GCS_OUT_PREFIX": pref})
        assert res.returncode == 0, res.stderr[-3000:]
        out = f["gcs"] / "bkt" / "out" / root
        assert (out / "eval" / "eval_summary.json").is_file() and not (out / "eval" / "eval").exists()


# ---------------------------------------------------------------------------
# Orchard JOB 177434: e_lb/bin/python and e_sv/bin/python are PEP-405 venv symlinks to one base python3.10
# ---------------------------------------------------------------------------

_FAKE_BASE_PY = r"""#!/usr/bin/env bash
{ echo "ARGV $*"; echo "ENV PYTHONPATH=${PYTHONPATH:-} HOME=${HOME} MUJOCO_GL=${MUJOCO_GL:-} LIBERO_CONFIG_PATH=${LIBERO_CONFIG_PATH:-} PYOPENGL_PLATFORM=${PYOPENGL_PLATFORM:-}"; echo "ARGV0 $0"; } >> "${FAKE_PY_LOG}"
out=""; prev=""
for a in "$@"; do [ "${prev}" = "--out-dir" ] && out="${a}"; prev="${a}"; done
if [ -n "${out}" ]; then mkdir -p "${out}"; echo '{"cells": {}}' > "${out}/eval_summary.json"; fi
exit 0
"""


def test_orchard_launcher_split_env_when_venv_pythons_symlink_same_base(tmp_path: Path):
    """Two venvs whose bin/python symlink to the SAME executable stay split: preflight first, then --policy-python."""
    root = tmp_path / "sym"
    base = root / "venvs" / "base" / "bin" / "python3.10"
    base.parent.mkdir(parents=True)
    base.write_text(_FAKE_BASE_PY)
    base.chmod(0o755)
    py = {}
    for env_name in ("e_lb", "e_sv"):
        (root / "venvs" / env_name / "bin").mkdir(parents=True)
        py[env_name] = root / "venvs" / env_name / "bin" / "python"
        py[env_name].symlink_to(base)
    assert os.path.realpath(py["e_lb"]) == os.path.realpath(py["e_sv"]) == os.path.realpath(base)

    shared = root / "fake" / "gcloud.log"
    res, _, f = _run_eval_only_launcher(root, with_plus_ids=True, env_over={
        "PYTHON_BIN": str(py["e_sv"]), "EVAL_PYTHON_BIN": str(py["e_lb"]), "FAKE_PY_LOG": str(shared)})
    assert res.returncode == 0, f"STDOUT:\n{res.stdout[-3000:]}\nSTDERR:\n{res.stderr[-3000:]}"
    assert "SPLIT_EVAL_ENV=1" in res.stdout, res.stdout[-3000:]
    lines = shared.read_text().splitlines()
    pre = [i for i, ln in enumerate(lines) if "eval client OK" in ln]  # inside the multi-line -c preflight script
    pull = [i for i, ln in enumerate(lines) if "storage cp -r gs://bkt/vla/s4_smoke/vla_consolidated_bundle/*" in ln]
    assert len(pre) == 1 and len(pull) == 1 and pre[0] < pull[0], lines
    argv0_after_pre = next(ln for ln in lines[pre[0]:] if ln.startswith("ARGV0 "))
    assert argv0_after_pre == f"ARGV0 {py['e_lb']}", lines  # preflight ran through the e_lb symlink, not base
    evals = [i for i, ln in enumerate(lines) if ln.startswith("ARGV ") and "eval_spatial_v2_libero.py" in ln]
    assert len(evals) == 2, lines
    for i in evals:
        assert f"--policy-python {py['e_sv']} " in lines[i] and "--policy-pythonpath" in lines[i], lines[i]
        assert lines[i + 2] == f"ARGV0 {py['e_lb']}", lines[i:i + 3]
        assert f"{f['proj']}/kit/shims" in lines[i + 1]

    # Control: the same venv interpreter reached through a symlinked bin dir stays in-process (no split).
    alias = root / "venvs" / "e_sv_alias_bin"
    alias.symlink_to(py["e_sv"].parent)
    shared2 = tmp_path / "same" / "fake" / "gcloud.log"
    res, _, _ = _run_eval_only_launcher(tmp_path / "same", with_plus_ids=True, env_over={
        "PYTHON_BIN": str(py["e_sv"]), "EVAL_PYTHON_BIN": str(alias / "python"), "FAKE_PY_LOG": str(shared2)})
    assert res.returncode == 0, res.stderr[-3000:]
    assert "SPLIT_EVAL_ENV=0" in res.stdout, res.stdout[-3000:]
    log2 = shared2.read_text()
    assert "eval client OK" not in log2 and "--policy-python" not in log2, log2


# ---------------------------------------------------------------------------
# Orchard JOB 177435: kit/shims/sitecustomize.py redirects /tmp/robosuite.log to ${VLA_LOG_DIR}, whose fallback
# (/scratch/...) does not exist on Orchard, so `import robosuite` failed whenever VLA_LOG_DIR was unset.
# ---------------------------------------------------------------------------

# Orchard's 9-line kit/shims/sitecustomize.py, verbatim except the fallback, which points at a path that must not exist.
_ORCHARD_SHIM_SITECUSTOMIZE = '''# robosuite 1.4.0 hardcodes /tmp/robosuite.log, which another user owns on this shared node: redirect it.
import logging, os
_Orig = logging.FileHandler
class _FH(_Orig):
    def __init__(self, filename, *a, **k):
        if str(filename) == "/tmp/robosuite.log":
            filename = os.path.join(os.environ.get("VLA_LOG_DIR", "@FALLBACK@"), "robosuite.log")
        super().__init__(filename, *a, **k)
logging.FileHandler = _FH
'''

# Stub robosuite: like robosuite 1.4.0's log_utils it opens FileHandler('/tmp/robosuite.log') at import time. It refuses
# to open the real /tmp file when the shim is not active, so a missing shim fails loudly instead of writing to /tmp.
_STUB_ROBOSUITE = '''import logging, os
__version__ = "1.4.0+stub"
if logging.FileHandler.__name__ != "_FH":
    raise ImportError("kit/shims/sitecustomize.py was not loaded: FileHandler is not the shim")
_fh = logging.FileHandler("/tmp/robosuite.log")
_log = logging.getLogger("robosuite_stub")
_log.addHandler(_fh)
_log.warning("stub robosuite import pid=%d tag=%s", os.getpid(), os.environ.get("STUB_ROBOSUITE_TAG", "?"))
_fh.flush()
LOG_FILE = _fh.baseFilename
'''

# Fake e_lb python: logs argv/env, then runs the REAL interpreter with stub mujoco/robosuite/bddl appended to PYTHONPATH
# (kit/shims stays first, so site imports the shim). eval_spatial_v2_libero.py is replaced by a driver that imports
# robosuite under the same env and writes eval_summary.json; the preflight `-c` script runs unchanged.
_SHIM_LB_PY = r"""#!/usr/bin/env bash
{ echo "ARGV $*"; echo "ENV PYTHONPATH=${PYTHONPATH:-} HOME=${HOME} VLA_LOG_DIR=${VLA_LOG_DIR-<unset>}"; } >> "${FAKE_PY_LOG}"
export PYTHONPATH="${PYTHONPATH:-}:${STUB_MODS}"
for a in "$@"; do
  case "${a}" in
    *eval_spatial_v2_libero.py)
      exec "${REAL_PY}" -B -c '
import json, os, sys
os.environ["STUB_ROBOSUITE_TAG"] = "eval"
import robosuite
out = sys.argv[sys.argv.index("--out-dir") + 1]
os.makedirs(out, exist_ok=True)
json.dump({"cells": {}, "robosuite_log": robosuite.LOG_FILE}, open(os.path.join(out, "eval_summary.json"), "w"))
print("[stub-eval] robosuite log ->", robosuite.LOG_FILE)
' "$@" ;;
  esac
done
STUB_ROBOSUITE_TAG=preflight exec "${REAL_PY}" "$@"
"""


def test_orchard_launcher_exports_vla_log_dir_for_kit_shim_robosuite_log(tmp_path: Path):
    """VLA_LOG_DIR unset: the launcher exports ${WORK_ROOT}/logs, creates it, and preflight + both eval cells import
    robosuite through the real kit shim without touching the shim's non-existent fallback (JOB 177435)."""
    stubs = tmp_path / "stub_mods"
    (stubs / "robosuite").mkdir(parents=True)
    (stubs / "robosuite" / "__init__.py").write_text(_STUB_ROBOSUITE)
    (stubs / "mujoco.py").write_text('__version__ = "3.1.0+stub"\n')
    (stubs / "bddl.py").write_text('__version__ = "1.0.1+stub"\n')
    fallback = tmp_path / "nonexistent_scratch" / "jjyeung" / "vla_env" / "logs"
    shim = _ORCHARD_SHIM_SITECUSTOMIZE.replace("@FALLBACK@", str(fallback))
    assert len(shim.splitlines()) == 9
    common = dict(with_plus_ids=True, py_lb_body=_SHIM_LB_PY, kit_shim_files={"sitecustomize.py": shim})
    base_env = {"REAL_PY": sys.executable, "STUB_MODS": str(stubs)}

    # 1. VLA_LOG_DIR unset (Orchard's sbatch env): the default lands inside WORK_ROOT.
    res, work, f = _run_eval_only_launcher(tmp_path / "unset", env_over=base_env, env_drop=("VLA_LOG_DIR",), **common)
    assert res.returncode == 0, f"STDOUT:\n{res.stdout[-3000:]}\nSTDERR:\n{res.stderr[-3000:]}"
    log_dir = work / "logs"
    assert log_dir.is_dir() and not fallback.exists() and not fallback.parent.parent.parent.exists()
    assert "[preflight] eval client OK" in res.stdout and "robosuite=1.4.0+stub" in res.stdout, res.stdout[-3000:]
    pylog = f["py_log"].read_text().splitlines()
    lb_envs = [e for e in pylog if e.startswith("ENV ") and "VLA_LOG_DIR=" in e]  # only the fake e_lb logs VLA_LOG_DIR
    assert len(lb_envs) == 3, pylog  # 1 preflight + 2 eval cells
    assert all(e.endswith(f"VLA_LOG_DIR={log_dir}") and f"{f['proj']}/kit/shims" in e for e in lb_envs), lb_envs
    rlog = (log_dir / "robosuite.log").read_text()
    assert rlog.count("stub robosuite import") == 3, rlog
    assert rlog.count("tag=preflight") == 1 and rlog.count("tag=eval") == 2, rlog
    summary = json.loads((f["gcs"] / "bkt" / "out" / "evalonly_test" / "eval" / "eval_summary.json").read_text())
    assert summary["robosuite_log"] == str(log_dir / "robosuite.log")

    # 2. An explicit VLA_LOG_DIR is honored (and created) instead of the WORK_ROOT default.
    custom = tmp_path / "custom_logs" / "nested"
    res, work, f = _run_eval_only_launcher(tmp_path / "set", env_over={**base_env, "VLA_LOG_DIR": str(custom)}, **common)
    assert res.returncode == 0, f"STDOUT:\n{res.stdout[-3000:]}\nSTDERR:\n{res.stderr[-3000:]}"
    assert (custom / "robosuite.log").read_text().count("stub robosuite import") == 3
    assert not (work / "logs" / "robosuite.log").exists() and not fallback.exists()


# ---------------------------------------------------------------------------
# Orchard JOB 177436: LIBERO-master and LIBERO-plus-main ship top-level libero/ as a PEP-420 namespace package
# (only libero/libero/__init__.py), so libero.__file__ is None; torch 2.6 rejects LIBERO's init_states pickles unless
# TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1 (kit/vl_env.sh:6).
# ---------------------------------------------------------------------------


def _make_namespace_libero_tree(root: Path, *, plus: bool) -> Path:
    """Orchard layout: <root>/libero/ has NO __init__.py; <root>/libero/libero/{__init__.py, benchmark/, ...}."""
    inner = root / "libero" / "libero"
    for d in ("benchmark", "bddl_files", "init_states"):
        (inner / d).mkdir(parents=True, exist_ok=True)
    (inner / "__init__.py").write_text("", encoding="utf-8")
    (inner / "benchmark" / "__init__.py").write_text("", encoding="utf-8")
    if plus:
        (inner / "benchmark" / "task_classification.json").write_text("{}", encoding="utf-8")
    assert not (root / "libero" / "__init__.py").exists()
    return root


_NS_BINDING_DRIVER = r"""
import json, sys
code_dir, cell, n_tasks, task_ids, trials, expected = sys.argv[1], sys.argv[2], int(sys.argv[3]), json.loads(sys.argv[4]), int(sys.argv[5]), sys.argv[6]
sys.path.append(code_dir)  # the LIBERO tree(s) come first through PYTHONPATH, as in the launcher
import libero
from libero.libero import benchmark
import eval_spatial_v2_libero as e
out = {"libero_file": libero.__file__, "ns_path": [str(p) for p in libero.__path__],
       "inner_file": libero.libero.__file__}
anchor = e._resolve_libero_module_file(libero, benchmark)
out["anchor"] = anchor
inner = libero.libero.__file__.rsplit("/", 1)[0]
try:
    r = e.verify_libero_installation_binding(
        cell_spec=cell, suite_name="libero_spatial", is_plus_camera=cell.startswith("plus_camera:"),
        suite_n_tasks=n_tasks, task_ids=task_ids, trials=trials, libero_module_file=anchor,
        bddl_files_root=inner + "/bddl_files", init_states_root=inner + "/init_states",
        expected_libero_root=expected or None)
    out["receipt"] = {k: r[k] for k in ("installation_kind", "libero_pkg_root", "has_task_classification_json",
                                         "total_planned_episodes")}
except RuntimeError as exc:
    out["error"] = str(exc)
print("NSJSON" + json.dumps(out))
"""


def _run_ns_binding(pythonpath: str, cell: str, n_tasks: int, task_ids, trials: int, expected: str = "") -> dict:
    import subprocess

    res = subprocess.run(
        [sys.executable, "-B", "-c", _NS_BINDING_DRIVER, str(THIS_DIR), cell, str(n_tasks), json.dumps(list(task_ids)),
         str(trials), expected],
        capture_output=True, text=True, check=False, env={**os.environ, "PYTHONPATH": pythonpath}, timeout=300,
    )
    lines = [ln for ln in res.stdout.splitlines() if ln.startswith("NSJSON")]
    assert res.returncode == 0 and lines, f"STDOUT:\n{res.stdout[-3000:]}\nSTDERR:\n{res.stderr[-3000:]}"
    return json.loads(lines[-1][len("NSJSON"):])


def test_libero_namespace_package_binding_master_and_plus_fail_closed(tmp_path: Path):
    """PEP-420 `libero` (__file__=None) binds LIBERO-master and LIBERO-plus-main by real import; cross-binding fails."""
    master = _make_namespace_libero_tree(tmp_path / "LIBERO-master", plus=False)
    plus = _make_namespace_libero_tree(tmp_path / "LIBERO-plus-main", plus=True)
    cam_ids = list(range(100, 476))

    # 1. Ordinary LIBERO-master cell, real namespace import.
    r = _run_ns_binding(str(master), "libero_spatial:50", 10, range(10), 50, str(master))
    assert r["libero_file"] is None and r["ns_path"] == [str(master / "libero")]
    assert r["anchor"] == str(master / "libero" / "libero" / "__init__.py")
    assert "error" not in r, r
    assert r["receipt"]["installation_kind"] == "libero_master" and r["receipt"]["total_planned_episodes"] == 500
    assert r["receipt"]["libero_pkg_root"] == str((master / "libero" / "libero").resolve())
    assert r["receipt"]["has_task_classification_json"] is False

    # 2. LIBERO-Plus +Cam cell: task_classification.json found at <libero/libero>/benchmark/.
    r = _run_ns_binding(str(plus), "plus_camera:libero_spatial", 2400, cam_ids, 1, str(plus))
    assert r["libero_file"] is None and "error" not in r, r
    assert r["receipt"]["installation_kind"] == "libero_plus" and r["receipt"]["total_planned_episodes"] == 376
    assert r["receipt"]["has_task_classification_json"] is True

    # 3. Cross-binding fails closed.
    r = _run_ns_binding(str(plus), "libero_spatial:50", 2400, range(2400), 50)  # ordinary cell -> LIBERO-plus-main
    assert "accidentally imported LIBERO-Plus" in r.get("error", ""), r
    r = _run_ns_binding(str(master), "plus_camera:libero_spatial", 10, cam_ids, 1)  # +Cam cell -> LIBERO-master
    assert "binding error" in r.get("error", ""), r
    r = _run_ns_binding(str(master), "libero_spatial:50", 10, range(10), 50, str(plus))  # wrong expected root
    assert "NOT inside expected root" in r.get("error", ""), r
    r = _run_ns_binding(str(plus), "plus_camera:libero_spatial", 2400, cam_ids, 1, str(master))
    assert "NOT inside expected root" in r.get("error", ""), r
    # A +Cam-sized suite without task_classification.json or a "plus" path marker still fails closed.
    other = _make_namespace_libero_tree(tmp_path / "LIBERO-other", plus=False)
    r = _run_ns_binding(str(other), "plus_camera:libero_spatial", 2400, cam_ids, 1)
    assert "lacks both" in r.get("error", ""), r

    # 4. Both trees on sys.path merge into one namespace; the anchor follows libero.libero, i.e. the FIRST tree.
    r = _run_ns_binding(f"{plus}:{master}", "plus_camera:libero_spatial", 2400, cam_ids, 1, str(plus))
    assert r["ns_path"] == [str(plus / "libero"), str(master / "libero")]
    assert r["anchor"].startswith(str(plus)) and "error" not in r, r
    r = _run_ns_binding(f"{plus}:{master}", "libero_spatial:50", 10, range(10), 50, str(master))
    assert "NOT inside expected root" in r.get("error", ""), r


def test_resolve_libero_module_file_fallback_chain_and_dir_anchor(tmp_path: Path):
    import types

    plus = _make_namespace_libero_tree(tmp_path / "LIBERO-plus-main", plus=True)
    inner = plus / "libero" / "libero"
    bench_file = str(inner / "benchmark" / "__init__.py")

    reg = types.SimpleNamespace(__name__="libero", __file__="/x/libero/__init__.py")
    assert eval_mod._resolve_libero_module_file(reg) == "/x/libero/__init__.py"
    ns_inner = types.SimpleNamespace(__name__="libero", __file__=None, __path__=[str(plus / "libero")],
                                     libero=types.SimpleNamespace(__file__=str(inner / "__init__.py")))
    assert eval_mod._resolve_libero_module_file(ns_inner) == str(inner / "__init__.py")
    # `libero.libero` not importable under this name -> benchmark.__file__, then the first __path__ entry.
    ns_bad = dict(__name__="libero_ns_fixture_missing", __file__=None, __path__=[str(plus / "libero")])
    assert eval_mod._resolve_libero_module_file(types.SimpleNamespace(**ns_bad),
                                                types.SimpleNamespace(__file__=bench_file)) == bench_file
    assert eval_mod._resolve_libero_module_file(types.SimpleNamespace(**ns_bad)) == str(plus / "libero")
    with pytest.raises(RuntimeError, match="Cannot locate the imported libero package"):
        eval_mod._resolve_libero_module_file(types.SimpleNamespace(__name__="libero_ns_fixture_missing", __file__=None,
                                                                   __path__=[]), types.SimpleNamespace(__file__=None))
    with pytest.raises(RuntimeError, match="libero_module_file is empty"):
        eval_mod.verify_libero_installation_binding(
            cell_spec="libero_spatial:50", suite_name="libero_spatial", is_plus_camera=False, suite_n_tasks=10,
            task_ids=list(range(10)), trials=50, libero_module_file=None, bddl_files_root=inner / "bddl_files",
            init_states_root=inner / "init_states")

    # Every anchor form (namespace dir, libero.libero file, benchmark file) finds task_classification.json.
    cam_ids = list(range(100, 476))
    for anchor in (plus / "libero", inner / "__init__.py", inner / "benchmark" / "__init__.py"):
        r = eval_mod.verify_libero_installation_binding(
            cell_spec="plus_camera:libero_spatial", suite_name="libero_spatial", is_plus_camera=True,
            suite_n_tasks=2400, task_ids=cam_ids, trials=1, libero_module_file=anchor,
            bddl_files_root=inner / "bddl_files", init_states_root=inner / "init_states", expected_libero_root=plus)
        assert r["has_task_classification_json"] is True, anchor
        assert r["libero_pkg_root"] == str(anchor.resolve() if anchor.is_dir() else anchor.resolve().parent)


_TORCH_ENV_LB_PY = r"""#!/usr/bin/env bash
{ echo "ARGV $*"; echo "ENV TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=${TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD-<unset>}"; } >> "${FAKE_PY_LOG}"
for a in "$@"; do
  case "${a}" in
    *eval_spatial_v2_libero.py)
      # Mirror LIBERO's suite.get_task_init_states(): a bare torch.load of a numpy pickle under the client env.
      "${REAL_PY}" -B -c 'import sys, torch; a = torch.load(sys.argv[1]); assert a.shape == (3, 9), a.shape; print("[stub-eval] init_states", a.shape)' "${INIT_STATES_FILE}" || exit 7
      out=""; prev=""
      for b in "$@"; do [ "${prev}" = "--out-dir" ] && out="${b}"; prev="${b}"; done
      mkdir -p "${out}"; echo '{"cells": {}}' > "${out}/eval_summary.json"; exit 0 ;;
  esac
done
exit 0
"""


def test_orchard_launcher_exports_torch_force_no_weights_only_load_to_eval_client(tmp_path: Path):
    """Section 8 exports TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1 to every e_lb eval client (kit vl_env.sh:6), so LIBERO's
    torch.load of numpy init_states pickles works under torch 2.6 (JOB 177436)."""
    import subprocess

    init_file = tmp_path / "task0.pruned_init"
    torch.save(np.arange(27, dtype=np.float64).reshape(3, 9), init_file)
    # Under torch >= 2.6 the same bare torch.load fails without the variable: the failure the export fixes.
    probe = subprocess.run(
        [sys.executable, "-B", "-c", "import sys, torch; torch.load(sys.argv[1])", str(init_file)],
        capture_output=True, text=True, check=False,
        env={k: v for k, v in os.environ.items() if k != "TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD"},
    )
    tv = tuple(int(x) for x in torch.__version__.split("+")[0].split(".")[:2])
    if tv >= (2, 6):
        assert probe.returncode != 0 and "weights_only" in probe.stderr, probe.stderr[-2000:]

    res, work, f = _run_eval_only_launcher(
        tmp_path / "run", with_plus_ids=True, py_lb_body=_TORCH_ENV_LB_PY,
        env_over={"REAL_PY": sys.executable, "INIT_STATES_FILE": str(init_file)},
        env_drop=("TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD",))
    assert res.returncode == 0, f"STDOUT:\n{res.stdout[-3000:]}\nSTDERR:\n{res.stderr[-3000:]}"
    lines = f["py_log"].read_text().splitlines()
    eval_envs = [e for a, e in zip(lines, lines[1:]) if a.startswith("ARGV") and "eval_spatial_v2_libero.py" in a]
    assert len(eval_envs) == 2, lines  # libero_spatial + plus_camera cells
    assert all(e == "ENV TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1" for e in eval_envs), eval_envs
    assert res.stdout.count("[stub-eval] init_states (3, 9)") == 2, res.stdout[-3000:]
    launcher = (THIS_DIR / "orchard_vla_libero_s2_launch.sh").read_text()
    sec8 = launcher[launcher.index("# 8. Closed-loop pose-free evaluation"):]
    assert sec8.index('export MESA_SHADER_CACHE_DIR=') < sec8.index("export TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1") \
        < sec8.index("COMMON_EVAL_ARGS=(")



# ---------------------------------------------------------------------------
# Stage-4a full eval: EVAL_WORKERS parallel shards (--no-merge) + one strict --merge-only pass, exact pooled latency
# across cells, startup warmup, and fail-closed nonfinite_action_chunks.
# ---------------------------------------------------------------------------


def _install_fake_libero(monkeypatch, root: Path, *, plus: bool) -> None:
    """In-process stand-in for LIBERO-master / LIBERO-plus-main: 10 (or 40) tasks, a cheap scripted env."""
    import types

    inner = root / "libero" / "libero"
    (inner / "benchmark").mkdir(parents=True, exist_ok=True)
    (inner / "__init__.py").write_text("", encoding="utf-8")
    if plus:
        (inner / "benchmark" / "task_classification.json").write_text("{}", encoding="utf-8")
    n_tasks = 40 if plus else 10

    class _Suite:
        def __init__(self):
            self.n_tasks = n_tasks

        def get_task(self, i):
            lang = f"pick up object {i}" + (" view 1 2 initstate 0" if plus else "")
            return types.SimpleNamespace(name=f"task{i}", language=lang, problem_folder="p", bddl_file=f"t{i}.bddl")

        def get_task_init_states(self, i):
            return [np.full(4, float(i * 100 + k)) for k in range(50)]

    class _Env:
        def __init__(self, bddl_file_name, **kw):
            self.bddl = bddl_file_name
            self.t = 0
            self.goal = None

        def seed(self, s):
            pass

        def reset(self):
            self.t = 0

        def _obs(self):
            img = np.full((8, 8, 3), 7, dtype=np.uint8)
            return {"agentview_image": img, "robot0_eye_in_hand_image": img,
                    "robot0_eef_pos": np.array([0.0, 0.0, 1.0]) + 0.001 * self.t,
                    "robot0_eef_quat": np.array([0.0, 0.0, 0.0, 1.0]), "robot0_gripper_qpos": np.array([0.04, -0.04])}

        def set_init_state(self, st):
            v = int(np.asarray(st).reshape(-1)[0])
            self.goal = 14 if (v // 100 + v % 100) % 2 == 0 else None  # (task + trial) even -> success at step 14
            return self._obs()

        def step(self, action):
            self.t += 1
            return self._obs(), 0.0, bool(self.goal is not None and self.t >= self.goal), {}

        def close(self):
            pass

    lib = types.ModuleType("libero")
    lib.__file__ = None
    lib.__path__ = [str(root / "libero")]
    libl = types.ModuleType("libero.libero")
    libl.__file__ = str(inner / "__init__.py")
    libl.get_libero_path = lambda k: str(inner / k)
    bm = types.ModuleType("libero.libero.benchmark")
    bm.__file__ = str(inner / "benchmark" / "__init__.py")
    bm.get_benchmark_dict = lambda: {"libero_spatial": _Suite}
    envs = types.ModuleType("libero.libero.envs")
    envs.OffScreenRenderEnv = _Env
    libl.benchmark, libl.envs, lib.libero = bm, envs, libl
    for name, mod in (("libero", lib), ("libero.libero", libl), ("libero.libero.benchmark", bm),
                      ("libero.libero.envs", envs)):
        monkeypatch.setitem(sys.modules, name, mod)


class _ShardStubPolicy(eval_mod.SpatialV2LiberoPolicy):
    """Real replan/velocity/warmup code; scripted forward: first-ever call is a 400 ms 'cold JIT' call."""

    nan_on_timed_call: Optional[int] = None

    def __init__(self, bundle_dir, **kw):
        self.bundle_dir = Path(bundle_dir)
        self.replan_steps = 8
        self.pos_scale_m = data_mod.DEFAULT_POS_SCALE_M
        self._vel_tracker = eval_mod.AdjacentFrameVelocityTracker(pos_scale_m=self.pos_scale_m)
        self._lang, self._chunk_buf, self._chunk_idx, self.last_gripper_vel = "", None, 0, None
        self.latencies_ms = []
        self.action_chunks_total = 0
        self.nonfinite_action_chunks = 0
        self.warmup_receipt = {"calls": 0}
        self.geo_to_base_mode = "learned_se3"
        self.fp32_receipt = {"deltanet_fp32_count": 72}
        self.fast_deltanet_backend = "solve_triangular"
        self.action_exit_layer = None
        self._ever = 0

    @property
    def chunk_shape(self):
        return (8, 7)

    def predict_action_chunk(self, wrist_rgb_u8, agent_rgb_u8, proprio, lang=None, *, gripper_vel=None):
        self._ever += 1
        lat = 400.0 if self._ever == 1 else 100.0 + float(len(self.latencies_ms) % 7)
        self.latencies_ms.append(lat)
        chunk = np.zeros((8, 7), dtype=np.float32)
        chunk[:, 6] = -1.0
        if self.nan_on_timed_call is not None and len(self.latencies_ms) == self.nan_on_timed_call:
            chunk[2, 3] = np.nan
        eval_mod.check_action_chunk_finite(self, chunk, source="shard stub")
        return chunk, lat, {}


def _meta_samples(cell_dir: Path, post: bool):
    out = []
    for _, fp in eval_mod.worker_meta_files(cell_dir):
        for r in json.loads(fp.read_text())["runs"]:
            lat = r["latencies_ms"]
            out += lat[1:] if (post and r["first_call_of_process"]) else lat
    return out


def test_eval_workers_no_merge_then_merge_only_union_pooled_latency_and_nonfinite_fail_closed(tmp_path: Path, monkeypatch):
    """`--workers 2 --worker 0/1 --no-merge` + `--merge-only`: exact episode union (0 duplicates), pooled top-level
    latency over both cells, nonfinite_action_chunks == 0; a NaN chunk fails closed; EVAL_WORKERS=1 still works."""
    monkeypatch.delenv("LIBERO_HOME", raising=False)
    monkeypatch.setattr(eval_mod, "SpatialV2LiberoPolicy", _ShardStubPolicy)
    master, plus = tmp_path / "LIBERO-master", tmp_path / "LIBERO-plus-main"
    ids_json = tmp_path / "plus_camera_ids.json"
    ids_json.write_text(json.dumps({"ids": {"libero_spatial": [3, 7, 11, 19, 23]}}), encoding="utf-8")
    bundle = tmp_path / "bundle"
    out = tmp_path / "eval"
    base = ["--bundle-dir", str(bundle), "--out-dir", str(out), "--device", "cpu", "--plus-camera-ids", str(ids_json)]
    ord_cell = ["--cells", "libero_spatial:50", "--max-tasks", "2", "--max-episodes-per-task", "3"]
    cam_cell = ["--cells", "plus_camera:libero_spatial", "--max-tasks", "5"]
    ord_dir, cam_dir = out / "libero_spatial", out / "plus_camera_libero_spatial"

    with pytest.raises(SystemExit):
        eval_mod.parse_args(base + ["--workers", "2", "--worker", "2"])
    with pytest.raises(SystemExit):
        eval_mod.parse_args(base + ["--merge-only", "--no-merge"])

    # 1. Ordinary cell: worker 0 (default 1 startup warmup) then worker 1 (--warmup-calls 0: its cold call is timed)
    _install_fake_libero(monkeypatch, master, plus=False)
    eval_mod.main(base + ord_cell + ["--workers", "2", "--worker", "0", "--no-merge"])
    assert not (ord_dir / "summary.json").exists() and not (out / "eval_summary.json").exists()
    with pytest.raises(RuntimeError, match=r"metas for workers \[0\], expected \[0, 1\]"):
        eval_mod.main(base + ord_cell + ["--workers", "2", "--merge-only"])
    eval_mod.main(base + ord_cell + ["--workers", "2", "--worker", "1", "--no-merge", "--warmup-calls", "0"])
    assert not (ord_dir / "summary.json").exists() and not (out / "eval_summary.json").exists()
    m0 = json.loads((ord_dir / "w0_meta.json").read_text())
    m1 = json.loads((ord_dir / "w1_meta.json").read_text())
    assert m0["worker_pairs"] == [[0, 0], [0, 2], [1, 1]] and m1["worker_pairs"] == [[0, 1], [1, 0], [1, 2]]
    assert m0["runs"][0]["warmup"]["calls"] == 1 and m1["runs"][0]["warmup"]["calls"] == 0
    assert max(m0["runs"][0]["latencies_ms"]) < 400.0 and m1["runs"][0]["latencies_ms"][0] == 400.0
    eval_mod.main(base + ord_cell + ["--workers", "2", "--merge-only"])
    s_ord = json.loads((ord_dir / "summary.json").read_text())
    rows = [json.loads(l) for w in (0, 1) for l in (ord_dir / f"w{w}.jsonl").read_text().splitlines() if l.strip()]
    keys = sorted((r["task_id"], r["trial"]) for r in rows)
    assert keys == [(t, k) for t in range(2) for k in range(3)] and len(set(keys)) == len(keys) == 6
    assert s_ord["episodes"] == s_ord["expected_episodes"] == 6 and s_ord["complete"] is True
    assert s_ord["duplicate_episode_rows"] == 0 and s_ord["workers_merged"] == [0, 1] and s_ord["eval_workers"] == 2
    assert s_ord["success"] == 3 and s_ord["rate_pct"] == 50.0  # (task + trial) even succeeds
    assert s_ord["nonfinite_action_chunks"] == 0 and s_ord["action_chunks_all_finite"] is True
    assert s_ord["action_chunks"] == len(_meta_samples(ord_dir, post=False)) > 0
    lat_o = s_ord["latency"]
    assert lat_o["all_calls"]["count"] == len(_meta_samples(ord_dir, post=False))
    assert lat_o["count"] == lat_o["post_warmup"]["count"] == lat_o["all_calls"]["count"] - 2  # 1st call of each process
    # worker 1's cold 400 ms call is in all_calls only; worker 0's was absorbed by its untimed startup warmup
    assert _meta_samples(ord_dir, post=False).count(400.0) == 1 and 400.0 not in _meta_samples(ord_dir, post=True)
    assert lat_o["all_calls"]["mean_ms"] > lat_o["post_warmup"]["mean_ms"] and lat_o["post_warmup"]["p99_ms"] < 110.0
    assert s_ord["libero_binding"]["worker_planned_episodes_by_worker"] == {"0": 3, "1": 3}

    # 2. +Cam cell (LIBERO-plus-main) with the same two-worker flow; the merge pools both cells
    _install_fake_libero(monkeypatch, plus, plus=True)
    for w in (0, 1):
        eval_mod.main(base + cam_cell + ["--workers", "2", "--worker", str(w), "--no-merge"])
    eval_mod.main(base + cam_cell + ["--workers", "2", "--merge-only"])
    s_cam = json.loads((cam_dir / "summary.json").read_text())
    assert s_cam["episodes"] == s_cam["expected_episodes"] == 5 and s_cam["complete"] is True
    assert s_cam["libero_binding"]["installation_kind"] == "libero_plus" and s_cam["nonfinite_action_chunks"] == 0
    ev = json.loads((out / "eval_summary.json").read_text())
    assert set(ev["cells"]) == {"libero_spatial:50", "plus_camera:libero_spatial"}
    assert ev["paired_cam_drop_pp"] == round(s_ord["rate_pct"] - s_cam["rate_pct"], 2)
    assert ev["nonfinite_action_chunks"] == 0 and ev["action_chunks_all_finite"] is True
    assert ev["action_chunks"] == s_ord["action_chunks"] + s_cam["action_chunks"]
    assert ev["policy_runtime"]["eval_workers"] == 2 and ev["fp32_receipt"] == {"deltanet_fp32_count": 72}
    top, by_cell = ev["latency"], ev["latency_by_cell"]
    assert set(by_cell) == set(ev["cells"]) and by_cell["plus_camera:libero_spatial"] == s_cam["latency"]
    pooled_post = _meta_samples(ord_dir, post=True) + _meta_samples(cam_dir, post=True)
    pooled_all = _meta_samples(ord_dir, post=False) + _meta_samples(cam_dir, post=False)
    assert top["count"] == len(pooled_post) == by_cell["libero_spatial:50"]["count"] + by_cell["plus_camera:libero_spatial"]["count"]
    assert top["all_calls"]["count"] == len(pooled_all)
    assert top["p50_ms"] == round(float(np.percentile(pooled_post, 50)), 3)
    assert top["p95_ms"] == round(float(np.percentile(pooled_post, 95)), 3)
    assert top["mean_ms"] == round(float(np.mean(pooled_post)), 3)
    assert top["cells_pooled"] == ["libero_spatial:50", "plus_camera:libero_spatial"] and "exact" in top["pooling"]
    assert top != by_cell["plus_camera:libero_spatial"]  # not the last cell repeated

    # 3. A duplicated (task_id, trial) row fails the merge closed
    dup = (ord_dir / "w0.jsonl").read_text().splitlines()[0]
    with (ord_dir / "w1.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(dup + "\n")
    with pytest.raises(RuntimeError, match="duplicate"):
        eval_mod.main(base + ord_cell + ["--workers", "2", "--merge-only"])

    # 4. NaN action chunk: the worker raises NonFiniteActionChunkError before stepping it, records the count, and
    #    neither the strict merge nor the lenient aggregate lets the cell through
    out_nan = tmp_path / "eval_nan"
    base_nan = ["--bundle-dir", str(bundle), "--out-dir", str(out_nan), "--device", "cpu", "--plus-camera-ids", str(ids_json)]
    _install_fake_libero(monkeypatch, master, plus=False)
    monkeypatch.setattr(_ShardStubPolicy, "nan_on_timed_call", 3)
    with pytest.raises(eval_mod.NonFiniteActionChunkError, match="non-finite action chunk"):
        eval_mod.main(base_nan + ord_cell + ["--workers", "2", "--worker", "0", "--no-merge"])
    monkeypatch.setattr(_ShardStubPolicy, "nan_on_timed_call", None)
    eval_mod.main(base_nan + ord_cell + ["--workers", "2", "--worker", "1", "--no-merge"])
    mn = json.loads((out_nan / "libero_spatial" / "w0_meta.json").read_text())
    assert mn["runs"][0]["nonfinite_action_chunks"] == 1 and mn["runs"][0]["completed"] is False
    assert "NonFiniteActionChunkError" in mn["runs"][0]["error"]
    with pytest.raises(RuntimeError, match="did not complete"):
        eval_mod.main(base_nan + ord_cell + ["--workers", "2", "--merge-only"])
    with pytest.raises(eval_mod.NonFiniteActionChunkError):
        eval_mod.aggregate_libero_cell(out_nan / "libero_spatial", "libero_spatial:50", strict=False)
    s_nan = json.loads((out_nan / "libero_spatial" / "summary.json").read_text())
    assert s_nan["nonfinite_action_chunks"] == 1 and s_nan["action_chunks_all_finite"] is False
    assert not (out_nan / "eval_summary.json").exists()

    # 5. Remote client: a worker NaN reply / worker-side NaN error both count and raise NonFiniteActionChunkError
    import queue as _queue

    rem = eval_mod.RemoteSpatialV2LiberoPolicy.__new__(eval_mod.RemoteSpatialV2LiberoPolicy)
    rem._chunk_shape, rem.latencies_ms, rem.ipc_roundtrip_ms = (8, 7), [], []
    rem.action_chunks_total, rem.nonfinite_action_chunks, rem._lang = 0, 0, "x"
    rem._vel_tracker, rem.call_timeout_s = eval_mod.AdjacentFrameVelocityTracker(), 5.0
    bad = np.zeros((8, 7)).tolist()
    bad[0][0] = float("nan")
    rem._send = lambda payload: None
    rem._recv = lambda timeout_s: {"ok": True, "action_chunk": bad, "latency_ms": 101.0, "diag": {}}
    img = np.zeros((8, 8, 3), dtype=np.uint8)
    with pytest.raises(eval_mod.NonFiniteActionChunkError):
        rem.predict_action_chunk(img, img, np.zeros(8, dtype=np.float32), gripper_vel=np.zeros(3, dtype=np.float32))
    assert rem.nonfinite_action_chunks == 1 and rem.action_chunks_total == 1
    del rem._recv
    rem._queue = _queue.Queue()
    rem._queue.put(eval_mod.IPC_PREFIX + json.dumps({"ok": False, "error": "NonFiniteActionChunkError", "nonfinite_action_chunk": True}))
    with pytest.raises(eval_mod.NonFiniteActionChunkError):
        eval_mod.RemoteSpatialV2LiberoPolicy._recv(rem, timeout_s=5.0)
    assert rem.nonfinite_action_chunks == 2 and rem.action_chunks_total == 2

    # 6. EVAL_WORKERS=1 (no shard flags): one process writes w0 shard + summary.json + eval_summary.json as before
    out1 = tmp_path / "eval_single"
    _install_fake_libero(monkeypatch, master, plus=False)
    eval_mod.main(["--bundle-dir", str(bundle), "--out-dir", str(out1), "--device", "cpu", "--plus-camera-ids",
                   str(ids_json)] + ord_cell)
    s1 = json.loads((out1 / "libero_spatial" / "summary.json").read_text())
    assert s1["episodes"] == 6 and s1["complete"] is True and s1["merge_mode"] == "single_process"
    assert sorted(p.name for p in (out1 / "libero_spatial").iterdir()) == ["summary.json", "w0.jsonl", "w0_meta.json"]
    ev1 = json.loads((out1 / "eval_summary.json").read_text())
    assert ev1["nonfinite_action_chunks"] == 0 and ev1["latency"]["count"] == s1["latency"]["count"]
    assert ev1["latency"]["startup_warmup_calls"] == [1] and ev1["latency"]["all_calls"]["p99_ms"] < 110.0


# Fake e_lb python for the EVAL_WORKERS launcher test: one log line per call (parallel-safe), scripted worker exits.
_EVAL_WORKERS_LB_PY = r"""#!/usr/bin/env bash
args="$*"
echo "CALL ${args} || ENV CUDA_VISIBLE_DEVICES=${CUDA_VISIBLE_DEVICES-<unset>} VLA_LOG_DIR=${VLA_LOG_DIR-} HOME=${HOME} MESA=${MESA_SHADER_CACHE_DIR-} TRITON=${TRITON_CACHE_DIR-} OMP=${OMP_NUM_THREADS-} LIBERO_CONFIG_PATH=${LIBERO_CONFIG_PATH-}" >> "${FAKE_PY_LOG}"
case "${args}" in *eval_spatial_v2_libero.py*) ;; *) exit 0 ;; esac
out=""; marker=""; prev=""
for a in "$@"; do
  [ "${prev}" = "--out-dir" ] && out="${a}"
  [ "${prev}" = "--ready-marker-file" ] && marker="${a}"
  prev="${a}"
done
if [[ "${args}" == *--no-merge* ]]; then
  w="$(sed -E 's/.*--worker ([0-9]+).*/\1/' <<< "${args}")"
  if [ -n "${FAIL_WORKER:-}" ] && [ "${w}" = "${FAIL_WORKER}" ]; then echo "EXIT w${w} rc=7" >> "${FAKE_PY_LOG}"; exit 7; fi
  if [ -n "${marker}" ] && [ "${NO_READY_MARKER:-0}" != "1" ]; then  # cold load + warmup, then the atomic marker
    sleep "${READY_DELAY_S:-0}"
    echo "{\"ready\": true, \"worker\": ${w}}" > "${marker}.tmp" && mv "${marker}.tmp" "${marker}"
    echo "READY w${w}" >> "${FAKE_PY_LOG}"
  fi
  [ -n "${FAIL_WORKER:-}" ] && exec sleep 60
  [ "${w}" = "0" ] && sleep 1
  echo "EXIT w${w} rc=0" >> "${FAKE_PY_LOG}"
  exit 0
fi
mkdir -p "${out}"; echo '{"cells": {}}' > "${out}/eval_summary.json"
exit 0
"""


def test_orchard_launcher_eval_workers_parallel_isolated_fail_closed_then_merge_only(tmp_path: Path):
    """EVAL_WORKERS=2: per cell, two shard clients on CUDA_VISIBLE_DEVICES=0/1 with their own VLA_LOG_DIR, HOME and
    GL/Triton caches; --merge-only runs only after both exit 0; a failing worker 1 stops the rest and skips the merge."""
    import subprocess
    import time as _time

    launcher = THIS_DIR / "orchard_vla_libero_s2_launch.sh"
    assert subprocess.run(["bash", "-n", str(launcher)], check=False).returncode == 0
    common = {"EVAL_SKIP_GPU_COUNT_CHECK": "1", "EVAL_WORKER_POLL_S": "0.2", "CUDA_VISIBLE_DEVICES": "",
              "SLURM_CPUS_PER_TASK": "32"}

    # 1. Success: 2 cells x (2 workers + 1 merge)
    res, work, f = _run_eval_only_launcher(tmp_path / "ok", with_plus_ids=True, py_lb_body=_EVAL_WORKERS_LB_PY, env_drop=("VLA_LOG_DIR",),
                                           env_over={**common, "EVAL_WORKERS": "2"})
    assert res.returncode == 0, f"STDOUT:\n{res.stdout[-3000:]}\nSTDERR:\n{res.stderr[-3000:]}"
    log = f["py_log"].read_text().splitlines()
    ev = [ln for ln in log if "eval_spatial_v2_libero.py" in ln]
    assert len(ev) == 6, log
    for cell, cfg in (("--cells libero_spatial:1", "libero_cfg_master"), ("--cells plus_camera:libero_spatial", "libero_cfg_plus")):
        cell_calls = [ln for ln in ev if cell in ln]
        assert len(cell_calls) == 3, cell_calls
        for w in (0, 1):
            (wl,) = [ln for ln in cell_calls if f"--workers 2 --worker {w} --no-merge" in ln]
            env = wl.split(" || ENV ")[1]
            assert f"CUDA_VISIBLE_DEVICES={w} " in env and f"VLA_LOG_DIR={work}/logs/w{w} " in env
            assert f"HOME={work}/fake_home/w{w} " in env and f"MESA={work}/cache/mesa/w{w} " in env
            assert f"TRITON={work}/cache/triton/w{w} " in env and env.endswith(cfg)
            assert " OMP=8 " in env  # 32 CPUs / (2 processes x 2 shards)
            assert "--max-tasks 1" in wl and f"--policy-python {f['py_sv']}" in wl
        (ml,) = [ln for ln in cell_calls if "--merge-only" in ln]
        assert "--workers 2 --merge-only" in ml and "--no-merge" not in ml and "--worker " not in ml
        assert "CUDA_VISIBLE_DEVICES= " in ml and f"VLA_LOG_DIR={work}/logs " in ml and f"HOME={work}/fake_home " in ml
    # --merge-only for each cell comes after BOTH of that cell's workers exited 0 (worker 0 is the slow one)
    merges = [i for i, ln in enumerate(log) if "--merge-only" in ln]
    exits = [i for i, ln in enumerate(log) if ln.startswith("EXIT w")]
    assert len(merges) == 2 and len(exits) == 4 and all(log[i].endswith("rc=0") for i in exits)
    assert exits[1] < merges[0] < exits[2] < exits[3] < merges[1]
    assert log[exits[1]] == "EXIT w0 rc=0"
    for w in (0, 1):
        assert (work / "logs" / f"w{w}").is_dir() and (work / "fake_home" / f"w{w}").is_dir()
    assert "[w0] " in res.stdout or "parallel workers" in res.stdout
    assert (f["gcs"] / "bkt" / "out" / "evalonly_test" / "eval" / "eval_summary.json").is_file()

    # 2. Slurm-style CUDA_VISIBLE_DEVICES list: worker w gets the w-th allocated GPU; too few GPUs fails closed
    res, work, f = _run_eval_only_launcher(tmp_path / "slurm", with_plus_ids=True, py_lb_body=_EVAL_WORKERS_LB_PY, env_drop=("VLA_LOG_DIR",),
                                           env_over={**common, "EVAL_WORKERS": "2", "CUDA_VISIBLE_DEVICES": "4,6"})
    assert res.returncode == 0, res.stderr[-3000:]
    wl = [ln for ln in f["py_log"].read_text().splitlines() if "--no-merge" in ln]
    assert sorted(ln.split("CUDA_VISIBLE_DEVICES=")[1].split()[0] for ln in wl) == ["4", "4", "6", "6"]
    res, _, f = _run_eval_only_launcher(tmp_path / "fewgpu", with_plus_ids=True, py_lb_body=_EVAL_WORKERS_LB_PY, env_drop=("VLA_LOG_DIR",),
                                        env_over={**common, "EVAL_WORKERS": "2", "CUDA_VISIBLE_DEVICES": "0"})
    assert res.returncode != 0 and "only 1 GPU(s) visible" in res.stderr
    for bad in ("0", "abc", "-1"):
        res, _, f = _run_eval_only_launcher(tmp_path / f"bad{bad}", with_plus_ids=True, py_lb_body=_EVAL_WORKERS_LB_PY, env_drop=("VLA_LOG_DIR",),
                                            env_over={**common, "EVAL_WORKERS": bad})
        assert res.returncode != 0 and "must be a positive integer" in res.stderr, res.stderr[-2000:]
        assert not f["py_log"].is_file() or "eval_spatial_v2_libero.py" not in f["py_log"].read_text()

    # 3. Worker 1 exits 7 while worker 0 is still running: the launcher stops worker 0, never merges, never uploads
    t0 = _time.monotonic()
    res, work, f = _run_eval_only_launcher(tmp_path / "fail", with_plus_ids=True, py_lb_body=_EVAL_WORKERS_LB_PY, env_drop=("VLA_LOG_DIR",),
                                           env_over={**common, "EVAL_WORKERS": "2", "FAIL_WORKER": "1"})
    assert _time.monotonic() - t0 < 45.0  # worker 0 sleeps 60 s unless the launcher stops it
    assert res.returncode != 0 and "worker(s) w1(rc=7) exited non-zero" in res.stderr, res.stderr[-3000:]
    log = f["py_log"].read_text()
    assert "--merge-only" not in log and "--cells plus_camera" not in log  # the second cell never started
    assert log.count("--no-merge") == 2 and "EXIT w1 rc=7" in log
    assert not (f["gcs"] / "bkt" / "out" / "evalonly_test" / "eval").exists()

    # 4. Default EVAL_WORKERS=1: unchanged single-process calls (no shard flags, GPU 0, shared logs/fake_home)
    res, work, f = _run_eval_only_launcher(tmp_path / "one", with_plus_ids=True, py_lb_body=_EVAL_WORKERS_LB_PY, env_drop=("VLA_LOG_DIR",),
                                           env_over=common)
    assert res.returncode == 0, res.stderr[-3000:]
    ev = [ln for ln in f["py_log"].read_text().splitlines() if "eval_spatial_v2_libero.py" in ln]
    assert len(ev) == 2 and not any(x in ln for ln in ev for x in ("--workers", "--no-merge", "--merge-only"))
    assert all(f"CUDA_VISIBLE_DEVICES=0 VLA_LOG_DIR={work}/logs HOME={work}/fake_home " in ln for ln in ev), ev


# ---------------------------------------------------------------------------
# Audit-4 P1 fixes: SIGTERM closes the policy worker, resume fails closed on a bundle/episode-set change, ready-marker
# serialized cold loads with early abort, and --merge-only checks the workers' smoke caps.
# ---------------------------------------------------------------------------

_FAKE_POLICY_WORKER = r'''
import json, os, sys, time
d = os.environ["FAKE_WORKER_DIR"]
with open(os.path.join(d, "worker.pid"), "w") as fh:
    fh.write(str(os.getpid()))
if os.environ["FAKE_WORKER_MODE"] == "hang_load":  # 43 GB cold load in progress: never reads stdin
    time.sleep(600)
    sys.exit(0)
ready = {"ready": True, "fp32_receipt": {}, "geo_to_base_mode": "learned_se3", "chunk_size": 8, "action_dim": 7,
         "single_checkpoint_verified": True, "warmup": {"calls": 1}}
sys.stdout.write(IPC_PREFIX + json.dumps(ready) + "\n")
sys.stdout.flush()
for line in sys.stdin:  # a predict is a long forward that never replies; quit exits cleanly
    if json.loads(line).get("cmd") == "quit":
        with open(os.path.join(d, "quit_received"), "w") as fh:
            fh.write("1")
        sys.exit(0)
'''


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_for(pred, timeout_s: float, what: str) -> None:
    import time as _time

    t_end = _time.monotonic() + timeout_s
    while not pred():
        assert _time.monotonic() < t_end, f"timed out waiting for {what}"
        _time.sleep(0.1)


def test_sigterm_closes_policy_worker_subprocess_during_cold_load_and_after_ready(tmp_path: Path):
    """P1-1: SIGTERM to the e_lb client (what run_eval_cell sends a sibling) exits 143 and stops the e_sv worker:
    a worker stuck in its cold load is terminated; a ready worker gets `quit` from `finally: policy.close()`."""
    import signal
    import subprocess
    import time as _time

    worker = tmp_path / "fake_policy_worker.py"
    worker.write_text(f"IPC_PREFIX = {eval_mod.IPC_PREFIX!r}\n" + _FAKE_POLICY_WORKER, encoding="utf-8")
    client_code = ("import sys; from pathlib import Path; import eval_spatial_v2_libero as e; "
                   "e.WORKER_SCRIPT = Path(sys.argv[1]); e.main(sys.argv[2:])")
    for mode in ("hang_load", "ready_then_hang"):
        d = tmp_path / mode
        d.mkdir()
        marker = d / "ready.json"
        env = {**os.environ, "FAKE_WORKER_MODE": mode, "FAKE_WORKER_DIR": str(d), "CUDA_VISIBLE_DEVICES": "",
               "PYTHONPATH": os.pathsep.join([p for p in (os.environ.get("PYTHONPATH", ""), str(ROOT), str(THIS_DIR)) if p]),
               "PYTHONDONTWRITEBYTECODE": "1"}
        cmd = [sys.executable, "-B", "-c", client_code, str(worker), "--bundle-dir", str(d / "bundle"),
               "--out-dir", str(d / "out"), "--device", "cpu", "--policy-python", sys.executable,
               "--offline-smoke", "--ready-marker-file", str(marker)]
        proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            _wait_for(lambda: (d / "worker.pid").is_file() and (d / "worker.pid").read_text().strip(), 180.0, "worker pid")
            wpid = int((d / "worker.pid").read_text())
            if mode == "ready_then_hang":
                _wait_for(marker.is_file, 60.0, "ready marker")
                assert json.loads(marker.read_text())["ready"] is True
                _time.sleep(1.0)  # client now blocks on the predict reply
            else:
                _time.sleep(1.0)
                assert not marker.exists()  # never marked ready during the cold load
            assert _pid_alive(wpid) and proc.poll() is None
            t0 = _time.monotonic()
            proc.send_signal(signal.SIGTERM)
            out, _ = proc.communicate(timeout=90)
        finally:
            if proc.poll() is None:
                proc.kill()
        assert proc.returncode == 143, out[-3000:]
        assert _time.monotonic() - t0 < eval_mod.SIGTERM_QUIT_GRACE_S + 30.0
        _wait_for(lambda: not _pid_alive(wpid), 10.0, f"worker {wpid} to exit ({mode})")
        assert (d / "quit_received").is_file() == (mode == "ready_then_hang")


def test_resume_fails_closed_on_bundle_or_episode_set_change_and_merge_only_checks_smoke_caps(tmp_path: Path, monkeypatch):
    """P1-2: resuming into an --out-dir written for another bundle or episode set fails closed (an equivalent path to
    the same bundle resumes). P1-4: --merge-only fails closed unless every worker meta's smoke_caps match its CLI caps.
    P1-3 (client side): --ready-marker-file is written after warmup, before the first MuJoCo env exists."""
    monkeypatch.delenv("LIBERO_HOME", raising=False)
    monkeypatch.setattr(eval_mod, "SpatialV2LiberoPolicy", _ShardStubPolicy)
    master = tmp_path / "LIBERO-master"
    ids_json = tmp_path / "plus_camera_ids.json"
    ids_json.write_text(json.dumps({"ids": {"libero_spatial": [3, 7]}}), encoding="utf-8")
    bundle_a, bundle_b = tmp_path / "bundle_a", tmp_path / "bundle_b"
    bundle_a.mkdir()
    out = tmp_path / "eval"
    caps = ["--max-tasks", "2", "--max-episodes-per-task", "3"]
    cell = ["--cells", "libero_spatial:50"]

    def base(bundle) -> list:
        return ["--bundle-dir", str(bundle), "--out-dir", str(out), "--device", "cpu", "--plus-camera-ids", str(ids_json)]

    _install_fake_libero(monkeypatch, master, plus=False)
    marker = tmp_path / "ready" / "w0.ready.json"
    envs_mod = sys.modules["libero.libero.envs"]
    seen = []

    class _MarkerCheckEnv(envs_mod.OffScreenRenderEnv):
        def __init__(self, *a, **kw):
            seen.append(marker.is_file())
            super().__init__(*a, **kw)

    monkeypatch.setattr(envs_mod, "OffScreenRenderEnv", _MarkerCheckEnv)
    eval_mod.main(base(bundle_a) + cell + caps + ["--workers", "2", "--worker", "0", "--no-merge",
                                                   "--ready-marker-file", str(marker)])
    assert seen and all(seen)  # marker existed before the first env was built
    mk = json.loads(marker.read_text())
    assert mk["ready"] is True and mk["worker"] == 0 and mk["workers"] == 2 and mk["pid"] == os.getpid()
    eval_mod.main(base(bundle_a) + cell + caps + ["--workers", "2", "--worker", "1", "--no-merge"])
    cell_dir = out / "libero_spatial"
    m0 = json.loads((cell_dir / "w0_meta.json").read_text())
    assert m0["smoke_caps"] == {"max_tasks": 2, "max_episodes_per_task": 3}
    assert m0["episode_keys_sha256"] == m0["libero_binding"]["episode_keys_sha256"]

    # P1-2: Bundle B into Bundle A's --out-dir fails before any episode runs; w0 rows and runs stay untouched
    rows_before = (cell_dir / "w0.jsonl").read_text()
    with pytest.raises(RuntimeError, match="was written for bundle"):
        eval_mod.main(base(bundle_b) + cell + caps + ["--workers", "2", "--worker", "0", "--no-merge"])
    assert (cell_dir / "w0.jsonl").read_text() == rows_before
    assert json.loads((cell_dir / "w0_meta.json").read_text())["bundle_dir"] == str(bundle_a)
    # ... a different planned episode set (other caps) fails closed too
    with pytest.raises(RuntimeError, match="episode_keys_sha256"):
        eval_mod.main(base(bundle_a) + cell + ["--max-tasks", "2", "--max-episodes-per-task", "2", "--workers", "2",
                                               "--worker", "0", "--no-merge"])
    # ... while an equivalent path to the same bundle resumes (nothing left to do)
    eval_mod.main(base(tmp_path / "x" / ".." / "bundle_a") + cell + caps + ["--workers", "2", "--worker", "0", "--no-merge"])
    m0r = json.loads((cell_dir / "w0_meta.json").read_text())
    assert len(m0r["runs"]) == 2 and m0r["runs"][-1]["episodes_todo"] == 0 and m0r["runs"][-1]["completed"] is True
    assert (cell_dir / "w0.jsonl").read_text() == rows_before

    # P1-4: --merge-only without (or with other) smoke flags fails closed; the workers' exact flags merge
    assert not (out / "eval_summary.json").exists()
    with pytest.raises(RuntimeError, match="smoke_caps"):
        eval_mod.main(base(bundle_a) + cell + ["--workers", "2", "--merge-only"])
    with pytest.raises(RuntimeError, match="smoke_caps"):
        eval_mod.main(base(bundle_a) + cell + ["--max-tasks", "2", "--workers", "2", "--merge-only"])
    assert not (out / "eval_summary.json").exists()
    legacy = json.loads((cell_dir / "w1_meta.json").read_text())
    legacy_text = json.dumps(legacy)
    legacy.pop("smoke_caps")
    (cell_dir / "w1_meta.json").write_text(json.dumps(legacy))
    with pytest.raises(RuntimeError, match="smoke_caps=None"):
        eval_mod.main(base(bundle_a) + cell + caps + ["--workers", "2", "--merge-only"])
    (cell_dir / "w1_meta.json").write_text(legacy_text)
    eval_mod.main(base(bundle_a) + cell + caps + ["--workers", "2", "--merge-only"])
    ev = json.loads((out / "eval_summary.json").read_text())
    assert ev["smoke_caps"] == {"max_tasks": 2, "max_episodes_per_task": 3}
    assert ev["cells"]["libero_spatial:50"]["complete"] is True and ev["cells"]["libero_spatial:50"]["episodes"] == 6


def test_orchard_launcher_ready_marker_serializes_cold_loads_and_aborts_early_on_worker_crash(tmp_path: Path):
    """P1-3 + P1-1 (launcher): EVAL_WORKERS=2 with EVAL_WORKER_STAGGER_S=0 starts worker 1 only after worker 0's ready
    marker; worker 0 crashing before ready (ready or fixed-sleep stagger) stops the launch at once without spawning
    worker 1; a worker that never marks ready falls through after EVAL_WORKER_READY_TIMEOUT_S with a warning."""
    import time as _time

    common = {"EVAL_SKIP_GPU_COUNT_CHECK": "1", "EVAL_WORKER_POLL_S": "0.2", "CUDA_VISIBLE_DEVICES": "",
              "SLURM_CPUS_PER_TASK": "32", "EVAL_WORKERS": "2"}

    def run(name: str, **over):
        return _run_eval_only_launcher(tmp_path / name, with_plus_ids=True, py_lb_body=_EVAL_WORKERS_LB_PY,
                                       env_drop=("VLA_LOG_DIR",), env_over={**common, **over})

    # 1. Default ready mode: per cell, CALL w0 -> READY w0 (after a 1.5 s "cold load") -> CALL w1
    res, work, f = run("ready", READY_DELAY_S="1.5")
    assert res.returncode == 0, f"STDOUT:\n{res.stdout[-3000:]}\nSTDERR:\n{res.stderr[-3000:]}"
    assert "(stagger ready)" in res.stdout and "worker 0 ready; launching worker 1" in res.stdout
    log = f["py_log"].read_text().splitlines()
    for cell in ("--cells libero_spatial:1", "--cells plus_camera:libero_spatial"):
        (c0,) = [i for i, ln in enumerate(log) if cell in ln and "--worker 0 --no-merge" in ln]
        (c1,) = [i for i, ln in enumerate(log) if cell in ln and "--worker 1 --no-merge" in ln]
        (r0,) = [i for i, ln in enumerate(log) if ln == "READY w0" and c0 < i < c1]
        (mg,) = [i for i, ln in enumerate(log) if cell in ln and "--merge-only" in ln]
        assert c0 < r0 < c1 < mg
        assert "--ready-marker-file" in log[c0] and "--ready-marker-file" in log[c1]
        assert "--ready-marker-file" not in log[mg]
    markers = sorted((work / "eval_ready").glob("cell.*/w*.ready.json"))
    assert len(markers) == 4 and len({m.parent for m in markers}) == 2  # a fresh marker dir per cell

    # 2. Worker 0 crashes during its cold load: no worker 1, no merge, fails fast despite the 600 s ready timeout
    for name, over in (("crash_ready", {}), ("crash_sleep", {"EVAL_WORKER_STAGGER_S": "30"})):
        t0 = _time.monotonic()
        res, work, f = run(name, FAIL_WORKER="0", EVAL_WORKER_READY_TIMEOUT_S="600", **over)
        assert _time.monotonic() - t0 < 25.0, name
        assert res.returncode != 0 and "worker(s) w0(rc=7) exited non-zero" in res.stderr, res.stderr[-3000:]
        assert "launched 1 of 2" in res.stderr
        log = f["py_log"].read_text()
        assert log.count("--no-merge") == 1 and "--worker 1 " not in log and "--merge-only" not in log
        assert ("--ready-marker-file" in log) == (name == "crash_ready")
        assert not (f["gcs"] / "bkt" / "out" / "evalonly_test" / "eval").exists()

    # 3. Worker 1 crashes after worker 0 is ready: worker 0 (sleeping 60 s) is terminated
    t0 = _time.monotonic()
    res, _, f = run("crash_w1", FAIL_WORKER="1")
    assert _time.monotonic() - t0 < 25.0 and res.returncode != 0
    assert "worker(s) w1(rc=7) exited non-zero" in res.stderr and "launched 2 of 2" in res.stderr

    # 4. No ready marker ever: the 1 s timeout (or worker 0's exit) warns and launches worker 1; the run completes
    res, _, f = run("no_marker", NO_READY_MARKER="1", EVAL_WORKER_READY_TIMEOUT_S="1")
    assert res.returncode == 0, res.stderr[-3000:]
    assert "WARNING worker 0" in res.stderr and f["py_log"].read_text().count("--no-merge") == 4

    # 5. Bad stagger settings fail closed before any eval call
    for over, msg in (({"EVAL_WORKER_STAGGER_MODE": "bogus"}, "must be ready, sleep or none"),
                      ({"EVAL_WORKER_READY_TIMEOUT_S": "0"}, "EVAL_WORKER_READY_TIMEOUT_S=0"),
                      ({"EVAL_WORKER_STAGGER_S": "x"}, "EVAL_WORKER_STAGGER_S=x")):
        res, _, f = run("bad_" + "_".join(over), **over)
        assert res.returncode != 0 and msg in res.stderr, res.stderr[-2000:]
        assert not f["py_log"].is_file() or "eval_spatial_v2_libero.py" not in f["py_log"].read_text()
