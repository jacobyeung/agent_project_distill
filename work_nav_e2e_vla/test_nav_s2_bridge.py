"""CPU Verification Suite for the Spatial-V2 Stage-4b End-to-End Navigation VLA Bridge.

Verifies (strictly CPU-only, zero GPU calls, zero external tools, zero file deletions):
  1. QA-sealed (`vla_head_mode="none"`) tiny `SpatialV2` exported in BOTH unified
     (`bundle_config.json`) AND consolidated (`model_config.json`) formats cold-loads offline
     and cleanly attaches `FactorizedNavActionHead(factorized_stop=True, native_spatial_conditioning=True)`
     with `pmap_cam_latest` + `slot_tokens` conditioning, `72/72` FP32 `GatedDeltaNet`, exact
     `--proprio-mode none` / zero `prev_action` invariance, and normalized factorized probabilities.
  2. 2-step balanced (`1/3/2/2`) nav training (`--proprio-mode none`, `hybrid_4g4r` history) yields
     nonzero finite gradients into `FactorizedNavActionHead`, `StructuredSE3ControlSlots`,
     `slot_cross_attns`, `QwenMicroGrounder`, `Arm C` geometry (`depth_head`, `pose_head`, `trunk`),
     and `lm` while preserving `72/72` FP32 `GatedDeltaNet`.
  3. Real 2-rank Gloo FSDP2 (`apply_fsdp2_mixed_precision`) training step + asymmetric `frame_mask` +
     `export_consolidated_bundle` -> isolated offline cold reload verifying `72/72` FP32 `GatedDeltaNet`,
     `trained_subsystems` metadata, and EXACT `0.0` max abs diff on `nav_logits` & `stop_logit`!
  4. Closed-loop `act_step_cached` smoke (`hybrid_4g4r`), `action_exit_layer=24` exact `0.0` parity,
     strict causal future/masked-slot zero-leak invariance, `fast_deltanet` (`solve_triangular` parity
     + `triton_fwdsub` eval-only guard), episode-F1 `tau` calibration compatibility, and static AST audit.
"""
from __future__ import annotations

import ast
import json
import os
import socket
import subprocess
from pathlib import Path
from typing import Dict

import numpy as np
import pytest
import torch
import torch.distributed as dist
import torch.multiprocessing as mp
import torch.nn as nn

from calibrate_and_overfit_v3 import select_stop_threshold
from eval_nav_closed_loop import validate_eval_bundle_for_closed_loop
from nav_dataset import SyntheticCausalNavDataset, nav_collate_fn
from spatial_v2.config import SpatialV2UnifiedConfig
from spatial_v2.nav_head import FactorizedNavActionHead
from spatial_v2.stage2_model import SpatialV2Stage2Model
from spatial_v2.train_stage2 import export_consolidated_bundle
from spatial_v2_nav_bridge import (
    SpatialV2NavConfig,
    SpatialV2NavPolicy,
    detect_bundle_format,
    is_spatial_v2_bundle,
    load_any_nav_policy_bundle,
    right_align_valid_history,
    update_bundle_stop_threshold,
)
from train_nav_vla import BalancedQuotaStepSampler

WORK_DIR = Path(__file__).resolve().parent
ARTIFACT_DIR = WORK_DIR / "out" / "pytest_s2_bridge_artifacts"

FORBIDDEN_IMPORT_SUBSTRINGS = (
    "depth_anything",
    "da3",
    "sam3",
    "g3t",
    "pi3",
    "vggt",
    "mapanything",
    "depth_worker",
    "pixel_click",
    "click_solver",
    "openai",
    "anthropic",
    "google.genai",
    "vertexai",
)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _build_qa_sealed_tiny_s2(
    seed: int = 123,
    enable_relational_slots: bool = False,
) -> SpatialV2Stage2Model:
    """Build a QA-sealed (`vla_head_mode='none'`) tiny Spatial-V2 v1.0 model with StructuredSE3 slots + QMG."""
    torch.manual_seed(seed)
    cfg = SpatialV2UnifiedConfig.spatial_v2_v1(
        vla_head_mode="none",
        tiny=True,
        attention_mode="timestamp_causal",
        fast_deltanet_backend="reference",
        action_exit_layer=24,
        enable_relational_slots=enable_relational_slots,
    )
    model = SpatialV2Stage2Model.from_unified_config(cfg, gradient_checkpointing=False)
    with torch.no_grad():
        if hasattr(model.frontend, "fusion_gate"):
            model.frontend.fusion_gate.fill_(0.15)
        for sca in model.slot_cross_attns.values():
            sca.slot_gate.fill_(0.25)
    assert model.vla_head_mode == "none" and model.nav_action_head is None
    return model


def _max_grad(mod: nn.Module, substr: str = "") -> float:
    vals = [
        float(p.grad.detach().float().abs().max().item())
        for n, p in mod.named_parameters()
        if p.grad is not None and (not substr or substr in n)
    ]
    assert all(torch.isfinite(torch.tensor(v)) for v in vals), f"Non-finite grad in {substr}"
    return max(vals) if vals else 0.0


def test_qa_sealed_unified_and_consolidated_attach_and_proprio_invariance() -> None:
    """Both unified & consolidated QA-sealed Spatial-V2 bundles cold-load offline and attach FactorizedNavActionHead."""
    base_dir = ARTIFACT_DIR / "qa_sealed_dual_fmt"
    uni_dir = base_dir / "unified"
    con_dir = base_dir / "consolidated"

    # Exercise v1.1 relational slots enabled so we verify full v1.1 config roundtrip on BOTH formats!
    qa_model = _build_qa_sealed_tiny_s2(seed=201, enable_relational_slots=True)
    qa_model.save_unified_bundle(uni_dir)
    export_consolidated_bundle(con_dir, qa_model, is_dist=False, sharding="none", rank=0)

    assert detect_bundle_format(uni_dir) == "unified"
    assert detect_bundle_format(con_dir) == "consolidated"
    assert is_spatial_v2_bundle(uni_dir) and is_spatial_v2_bundle(con_dir)

    cfg_u = SpatialV2NavConfig(image_size=64, history_frames=4, history_mode="hybrid_4g4r", tiny=True)
    cfg_c = SpatialV2NavConfig(image_size=64, history_frames=4, history_mode="hybrid_4g4r", tiny=True)

    torch.manual_seed(777)
    pol_u, meta_u = SpatialV2NavPolicy.from_sealed_bundle(
        uni_dir, cfg=cfg_u, device="cpu", param_dtype=torch.float32, init_spatial_gate=0.1, offline=True
    )
    torch.manual_seed(777)
    pol_c, meta_c = SpatialV2NavPolicy.from_sealed_bundle(
        con_dir, cfg=cfg_c, device="cpu", param_dtype=torch.float32, init_spatial_gate=0.1, offline=True
    )

    assert meta_u["attached_new_nav_head"] is True and meta_c["attached_new_nav_head"] is True
    assert meta_u["verified_fp32_count"] == 72 and meta_c["verified_fp32_count"] == 72
    assert isinstance(pol_u.nav_head, FactorizedNavActionHead)
    assert isinstance(pol_c.nav_head, FactorizedNavActionHead)
    assert pol_u.s2.detach_vla_backbone is False
    assert pol_u.nav_head.nav_cfg.native_spatial_conditioning is True
    assert pol_u.s2.enable_relational_slots is True and pol_c.s2.enable_relational_slots is True

    pol_u.eval()
    pol_c.eval()
    ds = SyntheticCausalNavDataset(num_samples=4, history_frames=4, image_size=64, seed=201)
    batch = nav_collate_fn([ds[0], ds[1]])

    p_a = torch.full_like(batch["proprio"], 17.5)
    p_b = torch.full_like(batch["proprio"], -23.1)

    with torch.no_grad():
        out_u_a = pol_u(
            rgb_history=batch["rgb_history"],
            frame_mask=batch["frame_mask"],
            instructions=batch["instructions"],
            proprio=p_a,
        )
        out_u_b = pol_u(
            rgb_history=batch["rgb_history"],
            frame_mask=batch["frame_mask"],
            instructions=batch["instructions"],
            proprio=p_b,
        )
        out_c = pol_c(
            rgb_history=batch["rgb_history"],
            frame_mask=batch["frame_mask"],
            instructions=batch["instructions"],
            proprio=p_a,
        )

    # Exact 0.0 invariance to proprio / prev_action mutations (`--proprio-mode none`)
    assert float((out_u_a["nav_logits"] - out_u_b["nav_logits"]).abs().max().item()) == 0.0
    assert float((out_u_a["stop_logit"] - out_u_b["stop_logit"]).abs().max().item()) == 0.0

    # Exact 0.0 parity between unified-loaded and consolidated-loaded QA-sealed bundles!
    assert float((out_u_a["nav_logits"] - out_c["nav_logits"]).abs().max().item()) == 0.0
    assert float((out_u_a["stop_logit"] - out_c["stop_logit"]).abs().max().item()) == 0.0

    # Exact factorized probability normalization + exact stop_logit/move_logits recovery
    probs = torch.exp(out_u_a["nav_logits"].float())
    assert torch.allclose(probs.sum(dim=-1), torch.ones(2), atol=1e-5)
    p_stop_from_logit = torch.sigmoid(out_u_a["stop_logit"].float())
    assert torch.allclose(p_stop_from_logit, probs[:, 0], atol=1e-5)


def test_two_step_balanced_nav_training_full_gradient_flow() -> None:
    """2-step 1/3/2/2 balanced nav training flows nonzero finite grads into NavHead, SE(3) slots, Arm C, QMG, and LM."""
    sealed_dir = ARTIFACT_DIR / "qa_sealed_2step_grad"
    qa_model = _build_qa_sealed_tiny_s2(seed=307, enable_relational_slots=False)
    export_consolidated_bundle(sealed_dir, qa_model, is_dist=False, sharding="none", rank=0)

    cfg = SpatialV2NavConfig(
        image_size=64,
        history_frames=4,
        history_mode="hybrid_4g4r",
        proprio_mode="none",
        drop_prev_action=True,
        aux_polar_weight=0.25,
        tiny=True,
    )
    torch.manual_seed(307)
    policy, _ = SpatialV2NavPolicy.from_sealed_bundle(
        sealed_dir, cfg=cfg, device="cpu", param_dtype=torch.float32, init_spatial_gate=0.1, offline=True
    )
    counts = policy.set_trainable_scope("full")
    assert counts["trainable_params"] > 0
    policy.verify_fp32_deltanet(expected_count=72)

    ds = SyntheticCausalNavDataset(num_samples=32, history_frames=4, image_size=64, seed=307)
    sample_actions = [int(ds[i]["action_gt"]) for i in range(len(ds))]
    sampler = BalancedQuotaStepSampler(
        sample_actions=sample_actions,
        sample_is_recovery=[False] * len(ds),
        quota=[1, 3, 2, 2],
        num_steps=2,
        step_samples_per_rank=8,
        seed=17,
    )
    all_idxs = list(iter(sampler))
    assert len(all_idxs) == 16

    opt = torch.optim.AdamW(
        policy.build_optimizer_param_groups(lm_lr=2e-5, frontend_lr=5e-5, head_lr=2e-4, weight_decay=0.01),
        betas=(0.9, 0.95),
    )
    policy.train()

    for step_i in range(2):
        step_idxs = all_idxs[step_i * 8 : (step_i + 1) * 8]
        step_acts = [sample_actions[idx] for idx in step_idxs]
        assert [step_acts.count(c) for c in range(4)] == [1, 3, 2, 2]

        opt.zero_grad(set_to_none=True)
        # 2 micro-batches of 4 = 8 samples matching exact 1/3/2/2 quota
        for micro in range(2):
            mb = nav_collate_fn([ds[idx] for idx in step_idxs[micro * 4 : (micro + 1) * 4]])
            out = policy(
                rgb_history=mb["rgb_history"],
                frame_mask=mb["frame_mask"],
                instructions=mb["instructions"],
                proprio=mb["proprio"],
                action_gt=mb["action_gt"],
                aux_polar_gt=mb["aux_polar_gt"],
                polar_valid=mb["polar_valid"],
            )
            loss = out["loss"]
            assert torch.isfinite(loss)
            (loss / 2.0).backward()

        # Verify nonzero finite gradients across EVERY active subsystem on BOTH steps!
        assert _max_grad(policy.nav_head.stop_head) > 0.0
        assert _max_grad(policy.nav_head.move_head) > 0.0
        assert _max_grad(policy.nav_head.polar_subgoal_head) > 0.0
        assert _max_grad(policy.nav_head.subgoal_to_move) > 0.0
        assert _max_grad(policy.nav_head.freespace_enc) > 0.0
        assert _max_grad(policy.nav_head.slot_proj) > 0.0
        assert _max_grad(policy.nav_head.slot_attn) > 0.0
        assert _max_grad(policy.s2.frontend.geo_slots) > 0.0
        assert _max_grad(policy.s2.slot_cross_attns) > 0.0
        assert _max_grad(policy.s2.micro_grounder) > 0.0
        assert _max_grad(policy.s2.frontend.depth_head) > 0.0
        assert _max_grad(policy.s2.frontend.pose_head) > 0.0
        assert _max_grad(policy.s2.frontend.trunk) > 0.0
        assert _max_grad(policy.s2.lm.model.language_model) > 0.0
        assert _max_grad(policy.s2.lm.model.visual) > 0.0

        gn = float(torch.nn.utils.clip_grad_norm_(policy.parameters(), 1.0).item())
        assert np.isfinite(gn) and gn > 0.0
        opt.step()
        policy.enforce_gated_deltanet_fp32()

    fp32_cnt, _ = policy.verify_fp32_deltanet(expected_count=72)
    assert fp32_cnt == 72


def _fsdp2_nav_bridge_worker(
    rank: int,
    world_size: int,
    port: int,
    sealed_dir: str,
    export_dir: str,
    status_file: str,
) -> None:
    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    os.environ["RANK"] = str(rank)
    os.environ["WORLD_SIZE"] = str(world_size)
    dist.init_process_group(backend="gloo", rank=rank, world_size=world_size)
    try:
        # Identical seed across ranks BEFORE FSDP2 sharding so newly attached nav_action_head matches across ranks!
        torch.manual_seed(911)
        cfg = SpatialV2NavConfig(
            arm_name="V2_FSDP2_TEST",
            image_size=64,
            history_frames=8,
            history_mode="hybrid_4g4r",
            proprio_mode="none",
            drop_prev_action=True,
            aux_polar_weight=0.25,
            stop_threshold=0.45,
            action_exit_layer=24,
            fast_deltanet_backend="solve_triangular",
            tiny=True,
        )
        policy, _ = SpatialV2NavPolicy.from_sealed_bundle(
            sealed_dir,
            cfg=cfg,
            device="cpu",
            param_dtype=torch.float32,
            gradient_checkpointing=True,
            init_spatial_gate=0.1,
            offline=True,
        )
        policy.set_trainable_scope("full")
        counts = policy.apply_fsdp2()
        assert counts["bf16_groups"] > 0 and counts["fp32_groups"] > 0

        opt = torch.optim.AdamW(
            policy.build_optimizer_param_groups(lm_lr=2e-5, frontend_lr=5e-5, head_lr=2e-4, weight_decay=0.01),
            betas=(0.9, 0.95),
        )
        before = policy.s2.snapshot_subsystem_checksums()
        policy.train()

        # Asymmetric valid frame counts across ranks (rank 0: 8 valid frames, rank 1: 2 valid frames)
        # Fixed training history bucket MUST keep BOTH ranks at identical shape N=8!
        ds = SyntheticCausalNavDataset(num_samples=4, history_frames=8, image_size=64, seed=911 + rank)
        batch = nav_collate_fn([ds[0], ds[1]])
        if rank == 1:
            batch["frame_mask"] = torch.tensor(
                [
                    [True, True, False, False, False, False, False, False],
                    [True, True, False, False, False, False, False, False],
                ],
                dtype=torch.bool,
            )
        else:
            batch["frame_mask"] = torch.ones((2, 8), dtype=torch.bool)

        opt.zero_grad(set_to_none=True)
        out = policy(
            rgb_history=batch["rgb_history"],
            frame_mask=batch["frame_mask"],
            instructions=batch["instructions"],
            proprio=batch["proprio"],
            action_gt=batch["action_gt"],
            aux_polar_gt=batch["aux_polar_gt"],
            polar_valid=batch["polar_valid"],
        )
        assert int(out["aligned_history_len"]) == 8, (
            f"Rank {rank} trimmed history to {out['aligned_history_len']} instead of fixed bucket 8!"
        )
        loss = out["loss"]
        assert torch.isfinite(loss)
        loss.backward()
        gn = float(torch.nn.utils.clip_grad_norm_(policy.parameters(), 1.0).item())
        assert np.isfinite(gn) and gn > 0.0
        opt.step()
        policy.s2.optimizer_steps = 1
        trained_subs = policy.s2.record_trained_subsystems_delta(before, is_dist=True, device=torch.device("cpu"))

        # Gather unsharded full state dict on ALL ranks before export so rank 0 can verify EXACT 0.0 parity!
        from torch.distributed.checkpoint.state_dict import StateDictOptions, get_model_state_dict

        gathered_sd = get_model_state_dict(policy.s2, options=StateDictOptions(full_state_dict=True, cpu_offload=True))

        # Export single-checkpoint consolidated bundle cleanly across BOTH FSDP2 ranks
        policy.export_consolidated_bundle(
            export_dir,
            metrics={"loss": float(loss.item())},
            is_dist=True,
            sharding="fsdp2",
            rank=rank,
            optimizer_steps=1,
        )
        dist.barrier()

        if rank == 0:
            # Build in-memory reference policy directly from the FSDP2 gathered full state dict (NO disk read!)
            ref_pol, _ = SpatialV2NavPolicy.from_sealed_bundle(
                sealed_dir,
                cfg=cfg,
                device="cpu",
                param_dtype=torch.float32,
                gradient_checkpointing=False,
                init_spatial_gate=0.1,
                offline=True,
            )
            clean_ref_sd = {
                k: (v.full_tensor() if hasattr(v, "full_tensor") else v).detach().cpu().contiguous()
                for k, v in gathered_sd.items()
            }
            ref_pol.s2.load_state_dict(clean_ref_sd, strict=True)
            ref_pol.s2.enforce_gated_deltanet_fp32()
            ref_pol.eval()

            # Isolated offline cold reload from the exported consolidated bundle (fail-closed eval guard passes!)
            cold_pol, cold_meta = SpatialV2NavPolicy.load_for_eval(
                export_dir,
                device="cpu",
                param_dtype=torch.float32,
                offline=True,
                verify_sha256=True,
            )
            cold_pol.eval()
            assert int(cold_meta["verified_fp32_count"]) == 72
            assert cold_meta["nav_head_trained"] is True
            assert cold_pol.s2.optimizer_steps == 1
            assert cold_pol.s2.trained_subsystems == trained_subs
            assert all(trained_subs.values()), f"Expected all subsystems updated, got {trained_subs}"

            probe_ds = SyntheticCausalNavDataset(num_samples=2, history_frames=8, image_size=64, seed=555)
            probe = nav_collate_fn([probe_ds[0], probe_ds[1]])
            with torch.no_grad():
                o_ref = ref_pol(
                    rgb_history=probe["rgb_history"],
                    frame_mask=probe["frame_mask"],
                    instructions=probe["instructions"],
                )
                o_cold = cold_pol(
                    rgb_history=probe["rgb_history"],
                    frame_mask=probe["frame_mask"],
                    instructions=probe["instructions"],
                )

            nav_diff = float((o_ref["nav_logits"] - o_cold["nav_logits"]).abs().max().item())
            stop_diff = float((o_ref["stop_logit"] - o_cold["stop_logit"]).abs().max().item())
            polar_diff = float((o_ref["aux_polar"] - o_cold["aux_polar"]).abs().max().item())
            assert nav_diff == 0.0, f"Non-zero nav_logits cold-reload diff: {nav_diff}"
            assert stop_diff == 0.0, f"Non-zero stop_logit cold-reload diff: {stop_diff}"
            assert polar_diff == 0.0, f"Non-zero aux_polar cold-reload diff: {polar_diff}"

            Path(status_file).write_text(
                json.dumps(
                    {
                        "ok": True,
                        "verified_fp32_count": int(cold_meta["verified_fp32_count"]),
                        "trained_subsystems": trained_subs,
                        "aligned_history_len": int(out["aligned_history_len"]),
                        "nav_diff": nav_diff,
                        "stop_diff": stop_diff,
                        "polar_diff": polar_diff,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
    finally:
        dist.destroy_process_group()


def test_fsdp2_2rank_gloo_export_and_isolated_offline_cold_reload_exact_parity() -> None:
    """Real 2-rank Gloo FSDP2 step + consolidated export -> isolated offline cold reload exact 0.0 parity."""
    run_dir = ARTIFACT_DIR / "fsdp2_2rank_gloo"
    sealed_dir = run_dir / "qa_sealed_src"
    export_dir = run_dir / "exported_nav_bundle"
    status_file = run_dir / "status.json"
    run_dir.mkdir(parents=True, exist_ok=True)

    qa_model = _build_qa_sealed_tiny_s2(seed=409, enable_relational_slots=False)
    export_consolidated_bundle(sealed_dir, qa_model, is_dist=False, sharding="none", rank=0)

    port = _find_free_port()
    mp.spawn(
        _fsdp2_nav_bridge_worker,
        args=(2, port, str(sealed_dir), str(export_dir), str(status_file)),
        nprocs=2,
        join=True,
    )
    receipt = json.loads(status_file.read_text(encoding="utf-8"))
    assert receipt["ok"] is True
    assert receipt["verified_fp32_count"] == 72
    assert receipt["nav_diff"] == 0.0
    assert receipt["stop_diff"] == 0.0
    assert receipt["polar_diff"] == 0.0


def test_closed_loop_step_smoke_action_exit_causality_deltanet_and_ep_f1_calibration() -> None:
    """Closed-loop rollout smoke, L24 early-exit exact 0.0 parity, causal zero-leak, fast DeltaNet, & ep-F1 tau."""
    bundle_dir = ARTIFACT_DIR / "closed_loop_smoke_bundle"
    qa_model = _build_qa_sealed_tiny_s2(seed=517, enable_relational_slots=False)
    sealed_dir = ARTIFACT_DIR / "closed_loop_sealed_src"
    export_consolidated_bundle(sealed_dir, qa_model, is_dist=False, sharding="none", rank=0)

    cfg = SpatialV2NavConfig(
        arm_name="V2_CLOSED_LOOP",
        image_size=64,
        history_frames=8,
        history_mode="hybrid_4g4r",
        stop_threshold=0.5,
        action_exit_layer=24,
        fast_deltanet_backend="reference",
        tiny=True,
    )
    pol_src, _ = SpatialV2NavPolicy.from_sealed_bundle(
        sealed_dir, cfg=cfg, device="cpu", param_dtype=torch.float32, init_spatial_gate=0.1, offline=True
    )
    # Run 1 real optimizer step so the exported nav head is genuinely trained (passes fail-closed eval guard!)
    pol_src.set_trainable_scope("head_only")
    ds_train = SyntheticCausalNavDataset(num_samples=2, history_frames=8, image_size=64, seed=517)
    mb_train = nav_collate_fn([ds_train[0], ds_train[1]])
    opt_src = torch.optim.AdamW([p for p in pol_src.parameters() if p.requires_grad], lr=1e-3)
    pre_ck = pol_src.s2.snapshot_subsystem_checksums()
    pol_src.train()
    opt_src.zero_grad(set_to_none=True)
    pol_src(
        rgb_history=mb_train["rgb_history"],
        frame_mask=mb_train["frame_mask"],
        instructions=mb_train["instructions"],
        action_gt=mb_train["action_gt"],
        aux_polar_gt=mb_train["aux_polar_gt"],
        polar_valid=mb_train["polar_valid"],
    )["loss"].backward()
    opt_src.step()
    pol_src.s2.optimizer_steps = 1
    pol_src.s2.record_trained_subsystems_delta(pre_ck, is_dist=False, device=torch.device("cpu"))
    exp_info = pol_src.export_consolidated_bundle(bundle_dir, is_dist=False, sharding="none", rank=0, optimizer_steps=1)
    # Explicit DA3-metric + on-disk storage dtype in model_config.json / nav_bridge_config.json / export info.
    mcfg_x = json.loads((bundle_dir / "model_config.json").read_text(encoding="utf-8"))
    bcfg_x = json.loads((bundle_dir / "nav_bridge_config.json").read_text(encoding="utf-8"))
    for d in (mcfg_x, bcfg_x, exp_info):
        assert d["da3_metric_exported"] is False
        assert d["weight_storage_dtype"] == "float32"
        assert set(d["weight_storage_dtype_counts"]) == {"float32"}

    # Auto-detect & cold-load via `load_any_nav_policy_bundle` with explicit action_exit_layer=24
    policy, meta = load_any_nav_policy_bundle(
        bundle_dir,
        device="cpu",
        param_dtype=torch.float32,
        fast_deltanet_backend="reference",
        action_exit_layer=24,
        offline=True,
    )
    assert isinstance(policy, SpatialV2NavPolicy)
    assert meta["nav_head_trained"] is True
    assert int(meta["verified_fp32_count"]) == 72
    policy.eval()

    # 1. Exact 0.0 parity between action_exit_layer=24 and full 32-layer forward (action_exit_layer=None)
    ds = SyntheticCausalNavDataset(num_samples=2, history_frames=8, image_size=64, seed=517)
    batch = nav_collate_fn([ds[0]])
    with torch.no_grad():
        o_l24 = policy(
            rgb_history=batch["rgb_history"],
            frame_mask=batch["frame_mask"],
            instructions=batch["instructions"],
        )
        policy.set_action_exit_layer(None)
        o_l32 = policy(
            rgb_history=batch["rgb_history"],
            frame_mask=batch["frame_mask"],
            instructions=batch["instructions"],
        )
        policy.set_action_exit_layer(24)
    assert float((o_l24["nav_logits"] - o_l32["nav_logits"]).abs().max().item()) == 0.0
    assert float((o_l24["stop_logit"] - o_l32["stop_logit"]).abs().max().item()) == 0.0

    # 2. Strict causal future/masked-slot zero-leak invariance
    rgb_a = batch["rgb_history"].clone()
    rgb_b = batch["rgb_history"].clone()
    fmask = torch.tensor([[True, True, True, False, False, False, False, False]], dtype=torch.bool)
    rgb_b[:, 3:] = 255 - rgb_b[:, 3:]  # Perturb masked future slots completely
    with torch.no_grad():
        ca = policy(rgb_history=rgb_a, frame_mask=fmask, instructions=batch["instructions"])
        cb = policy(rgb_history=rgb_b, frame_mask=fmask, instructions=batch["instructions"])
    assert float((ca["nav_logits"] - cb["nav_logits"]).abs().max().item()) == 0.0
    assert float((ca["stop_logit"] - cb["stop_logit"]).abs().max().item()) == 0.0

    # 3. Closed-loop `act_step_cached` smoke over 10 steps (`hybrid_4g4r`) with exact 0.0 parity vs `forward()`
    rng = np.random.default_rng(517)
    frames = [rng.integers(0, 256, size=(64, 64, 3), dtype=np.uint8) for _ in range(10)]
    ep_cache: Dict[str, object] = {}
    instr = "Walk down the hallway and stop by the door."
    stop_probs_ep = []
    for t, fr in enumerate(frames):
        prop_dummy = rng.normal(size=(8,)).astype(np.float32)
        step_out = policy.act_step_cached(
            rgb_hwc=fr,
            instruction=instr,
            proprio_cur=prop_dummy,
            episode_cache=ep_cache,
            temperature=0.0,
        )
        assert step_out["action_id"] in (0, 1, 2, 3)
        assert 0.0 <= float(step_out["stop_prob"]) <= 1.0
        assert len(step_out["action_probs"]) == 4 and abs(sum(step_out["action_probs"]) - 1.0) < 1e-4
        assert len(step_out["aux_polar"]) == 3
        assert int(step_out["history_len"]) == min(t + 1, 8)
        stop_probs_ep.append(float(step_out["stop_prob"]))

        if t in (2, 9):
            # Compare against padded `forward()` using exact causal hybrid_4g4r indices
            from nav_dataset import select_causal_history_indices

            idxs = select_causal_history_indices(t, 8, mode="hybrid_4g4r")
            padded = torch.zeros((1, 8, 3, 64, 64), dtype=torch.uint8)
            pmask = torch.zeros((1, 8), dtype=torch.bool)
            for s_i, fi in enumerate(idxs):
                padded[0, s_i] = torch.from_numpy(frames[fi]).permute(2, 0, 1)
                pmask[0, s_i] = True
            with torch.no_grad():
                fwd_o = policy(rgb_history=padded, frame_mask=pmask, instructions=[instr])
            fwd_logits = fwd_o["action_logits"][0].cpu().tolist()
            max_diff = max(abs(a - b) for a, b in zip(step_out["action_logits"], fwd_logits))
            assert max_diff == 0.0, f"act_step_cached vs forward mismatch at t={t}: {max_diff}"

    # 4. Fast DeltaNet backends: `solve_triangular` matches `reference`, `triton_fwdsub` runs in eval & fails closed in autograd
    policy.set_fast_deltanet_backend("solve_triangular")
    with torch.no_grad():
        o_tri = policy(rgb_history=batch["rgb_history"], frame_mask=batch["frame_mask"], instructions=batch["instructions"])
    assert float((o_l24["nav_logits"] - o_tri["nav_logits"]).abs().max().item()) < 1e-4

    policy.set_fast_deltanet_backend("triton_fwdsub")
    with torch.no_grad():
        o_trit = policy(rgb_history=batch["rgb_history"], frame_mask=batch["frame_mask"], instructions=batch["instructions"])
    assert float((o_l24["nav_logits"] - o_trit["nav_logits"]).abs().max().item()) < 1e-4

    policy.train()
    with pytest.raises(RuntimeError, match="inference-only"):
        _ = policy(
            rgb_history=batch["rgb_history"],
            frame_mask=batch["frame_mask"],
            instructions=batch["instructions"],
            action_gt=batch["action_gt"],
        )
    policy.eval()

    # 5. Episode-F1 `tau` calibration compatibility + freezing into Spatial-V2 bundle config
    ep_groups = {}
    for i in range(20):
        seq = [(t, 0.35 if t == 2 else 0.08, 1) for t in range(10)]
        seq.append((10, 0.78 if i < 16 else 0.25, 0))
        ep_groups[str(i)] = seq
    tau, best, _ = select_stop_threshold(ep_groups, objective="ep_f1", max_premature_stop_rate=0.05)
    assert best["ep_premature_stop_rate"] <= 0.05 and 0.36 <= tau <= 0.78
    update_bundle_stop_threshold(bundle_dir, tau)

    reloaded_cal, _ = load_any_nav_policy_bundle(bundle_dir, device="cpu", param_dtype=torch.float32, offline=True)
    assert isinstance(reloaded_cal, SpatialV2NavPolicy)
    assert abs(float(reloaded_cal.cfg.stop_threshold) - tau) < 1e-6
    assert abs(float(reloaded_cal.s2.nav_v1_cfg.stop_threshold) - tau) < 1e-6

    # Verify stop_threshold governs STOP firing directly in `act_step_cached`
    reloaded_cal.eval()
    reloaded_cal.cfg.stop_threshold = 0.0  # force STOP immediately
    out_stop = reloaded_cal.act_step_cached(frames[0], instr, np.zeros((8,), dtype=np.float32), {})
    assert out_stop["action_id"] == 0
    reloaded_cal.cfg.stop_threshold = 1.01  # never STOP -> must choose move {1,2,3}
    out_move = reloaded_cal.act_step_cached(frames[0], instr, np.zeros((8,), dtype=np.float32), {})
    assert out_move["action_id"] in (1, 2, 3)


def test_train_nav_vla_cli_spatial_v2_bundle_smoke() -> None:
    """End-to-end CLI smoke for `train_nav_vla.py --spatial-v2-bundle` + cold reload verification."""
    import subprocess
    import sys

    run_dir = ARTIFACT_DIR / "cli_s2_smoke"
    sealed_dir = run_dir / "qa_sealed_src"
    out_dir = run_dir / "train_out"
    run_dir.mkdir(parents=True, exist_ok=True)

    qa_model = _build_qa_sealed_tiny_s2(seed=613, enable_relational_slots=False)
    export_consolidated_bundle(sealed_dir, qa_model, is_dist=False, sharding="none", rank=0)

    cmd = [
        sys.executable,
        str(WORK_DIR / "train_nav_vla.py"),
        "--arm",
        "V2",
        "--spatial-v2-bundle",
        str(sealed_dir),
        "--synthetic-data",
        "--out-dir",
        str(out_dir),
        "--steps",
        "2",
        "--batch-size",
        "2",
        "--grad-accum",
        "2",
        "--history-frames",
        "4",
        "--history-mode",
        "hybrid_4g4r",
        "--image-size",
        "64",
        "--balanced-batch-quota",
        "1,1,1,1",
        "--proprio-mode",
        "none",
        "--drop-prev-action",
        "--action-exit-layer",
        "24",
        "--num-workers",
        "0",
        "--verify-cold-reload",
        "--tiny",
    ]
    env = os.environ.copy()
    env["CUDA_VISIBLE_DEVICES"] = ""
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"CLI train_nav_vla.py failed (rc={res.returncode}):\nSTDOUT:\n{res.stdout[-2000:]}\nSTDERR:\n{res.stderr[-2000:]}"
    assert (out_dir / "TRAIN_COMPLETE").is_file()
    summary = json.loads((out_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "TRAIN_COMPLETE"
    assert summary["gated_deltanet_fp32_count"] == 72
    assert summary["proprio_mode"] == "none"
    assert summary["cold_reload_receipt"]["passed"] is True
    assert summary["cold_reload_receipt"]["nav_head_trained"] is True
    assert summary["cold_reload_receipt"]["logits_max_abs_diff"] < 1e-5
    assert summary["cold_reload_receipt"]["stop_max_abs_diff"] < 1e-5
    assert summary["cold_reload_receipt"]["polar_max_abs_diff"] < 1e-5
    # Compute dtype (reload/parity) vs on-disk storage dtype (FP32 master weights) are reported separately.
    rcpt = summary["cold_reload_receipt"]
    assert rcpt["export_dtype"] == "torch.float32" and rcpt["compute_dtype"] == "float32"
    assert rcpt["weight_storage_dtype"] == "float32" and rcpt["da3_metric_exported"] is False
    mcfg_cli = json.loads((out_dir / "final_bundle" / "model_config.json").read_text(encoding="utf-8"))
    assert mcfg_cli["da3_metric_exported"] is False and mcfg_cli["weight_storage_dtype"] == "float32"


def test_safetensors_storage_dtype_summary_and_nav_launcher_freeze_default(tmp_path: Path) -> None:
    from safetensors.torch import save_file

    from spatial_v2_nav_bridge import safetensors_storage_dtypes, stamp_export_metadata, summarize_storage_dtype

    save_file({"a": torch.zeros(2, dtype=torch.float32), "b": torch.zeros(3, dtype=torch.bfloat16)},
              str(tmp_path / "model_consolidated.safetensors"))
    counts = safetensors_storage_dtypes(tmp_path / "model_consolidated.safetensors")
    assert counts == {"float32": 1, "bfloat16": 1} and summarize_storage_dtype(counts) == "mixed"
    assert summarize_storage_dtype({"float32": 5}) == "float32"
    (tmp_path / "model_config.json").write_text(json.dumps({"keep": 1}), encoding="utf-8")
    meta = stamp_export_metadata(tmp_path, compute_dtype="torch.bfloat16")
    cfg = json.loads((tmp_path / "model_config.json").read_text(encoding="utf-8"))
    assert cfg["keep"] == 1 and cfg["da3_metric_exported"] is False and cfg["weight_storage_dtype"] == "mixed"
    assert meta["compute_dtype"] == "bfloat16"
    launcher = Path(__file__).resolve().parent / "orchard_nav_s2_launch.sh"
    assert subprocess.run(["bash", "-n", str(launcher)], check=False).returncode == 0
    assert 'FREEZE_QWEN_VISION="${FREEZE_QWEN_VISION:-1}"' in launcher.read_text(encoding="utf-8")


def test_stamp_export_metadata_refuses_da3_metric_tensors_and_launcher_freeze_flag_fails_closed(tmp_path: Path) -> None:
    """`stamp_export_metadata` self-verifies the weights header before writing `da3_metric_exported=False`;
    `FREEZE_QWEN_VISION` accepts only 0 or 1."""
    from safetensors.torch import save_file

    from spatial_v2_nav_bridge import safetensors_tensor_names, stamp_export_metadata

    ok = tmp_path / "ok"
    ok.mkdir()
    save_file({"geometric.w": torch.zeros(2), "lm.symmetric_proj.b": torch.zeros(1), "metric_scale": torch.zeros(1)},
              str(ok / "model_consolidated.safetensors"))
    (ok / "model_config.json").write_text(json.dumps({"keep": 1}), encoding="utf-8")
    assert sorted(safetensors_tensor_names(ok / "model_consolidated.safetensors")) == [
        "geometric.w", "lm.symmetric_proj.b", "metric_scale"]
    assert stamp_export_metadata(ok)["da3_metric_exported"] is False
    bad = tmp_path / "bad"
    bad.mkdir()
    save_file({"a": torch.zeros(1), "da3.da3_metric.head.weight": torch.zeros(1), "DA3_METRIC_scale": torch.zeros(1)},
              str(bad / "model_consolidated.safetensors"))
    (bad / "model_config.json").write_text(json.dumps({"keep": 1}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="2 DA3 metric-head tensors"):
        stamp_export_metadata(bad)
    assert json.loads((bad / "model_config.json").read_text(encoding="utf-8")) == {"keep": 1}  # nothing written

    launcher = Path(__file__).resolve().parent / "orchard_nav_s2_launch.sh"
    assert subprocess.run(["bash", "-n", str(launcher)], check=False).returncode == 0
    for val in ("true", "yes", "2", " 1", "on"):
        env = {**os.environ, "FREEZE_QWEN_VISION": val, "WORK_ROOT": str(tmp_path / "w"), "SLURM_JOB_ID": "t"}
        r = subprocess.run(["bash", str(launcher)], env=env, capture_output=True, text=True, timeout=60, check=False)
        assert r.returncode == 2 and "FREEZE_QWEN_VISION must be 0 or 1" in r.stderr, (val, r.stderr[-500:])


def test_eval_refuses_qa_only_and_untrained_nav_bundles() -> None:
    """Eval loaders FAIL CLOSED on QA-only bundles and untrained nav heads unless allow_untrained_nav_head=True."""
    base_dir = ARTIFACT_DIR / "eval_refusal_bundles"
    qa_uni = base_dir / "qa_unified"
    qa_con = base_dir / "qa_consolidated"
    untrained_nav = base_dir / "untrained_nav"

    qa_model = _build_qa_sealed_tiny_s2(seed=701, enable_relational_slots=False)
    qa_model.save_unified_bundle(qa_uni)
    export_consolidated_bundle(qa_con, qa_model, is_dist=False, sharding="none", rank=0)

    # Export a bundle with attached but UNTRAINED nav head (0 optimizer steps, trained_subsystems['vla']=False)
    pol_untrained, _ = SpatialV2NavPolicy.from_sealed_bundle(
        qa_con,
        cfg=SpatialV2NavConfig(image_size=64, history_frames=8, tiny=True),
        device="cpu",
        param_dtype=torch.float32,
        offline=True,
    )
    pol_untrained.export_consolidated_bundle(untrained_nav, is_dist=False, sharding="none", rank=0, optimizer_steps=0)

    for bad_dir in (qa_uni, qa_con, untrained_nav):
        with pytest.raises(RuntimeError, match="Refusing to evaluate"):
            SpatialV2NavPolicy.load_bundle(bad_dir, device="cpu", param_dtype=torch.float32, offline=True)
        with pytest.raises(RuntimeError, match="Refusing to evaluate"):
            SpatialV2NavPolicy.load_for_eval(bad_dir, device="cpu", param_dtype=torch.float32, offline=True)
        with pytest.raises(RuntimeError, match="Refusing to evaluate"):
            load_any_nav_policy_bundle(bad_dir, device="cpu", param_dtype=torch.float32, offline=True)
        with pytest.raises(RuntimeError, match="Refusing closed-loop eval"):
            validate_eval_bundle_for_closed_loop(bad_dir, allow_untrained_nav_head=False)

        # Explicit unit-test-only escape hatch succeeds
        validate_eval_bundle_for_closed_loop(bad_dir, allow_untrained_nav_head=True)
        pol_ok, meta_ok = SpatialV2NavPolicy.load_for_eval(
            bad_dir,
            device="cpu",
            param_dtype=torch.float32,
            offline=True,
            allow_untrained_nav_head=True,
        )
        assert isinstance(pol_ok, SpatialV2NavPolicy)
        assert meta_ok["nav_head_trained"] is False


def test_fixed_history_bucket_no_rank_local_trimming_and_forward_unified_guard() -> None:
    """History is right-aligned to fixed configured length (8) without trimming, and forward_unified fails closed."""
    rgb = torch.randint(0, 255, (2, 4, 3, 16, 16), dtype=torch.uint8)
    fmask = torch.tensor([[True, True, False, False], [True, False, False, False]], dtype=torch.bool)
    aligned_rgb, aligned_mask, ts = right_align_valid_history(
        rgb,
        fmask,
        trim_leading_all_false=False,
        fixed_history_len=8,
    )
    assert tuple(aligned_rgb.shape) == (2, 8, 3, 16, 16)
    assert tuple(aligned_mask.shape) == (2, 8)
    assert aligned_mask[0].tolist() == [False, False, False, False, False, False, True, True]
    assert aligned_mask[1].tolist() == [False, False, False, False, False, False, False, True]
    assert ts[0].tolist() == [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0]
    assert ts[1].tolist() == [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    assert int(aligned_rgb[0, :6].abs().sum().item()) == 0
    assert int(aligned_rgb[1, :7].abs().sum().item()) == 0

    # Verify SpatialV2Stage2Model.forward_unified fails closed when allow_full_prompt_slots is omitted
    qa_model = _build_qa_sealed_tiny_s2(seed=719, enable_relational_slots=False)
    qa_model.eval()
    with pytest.raises(ValueError, match="Refusing to admit all text tokens"):
        qa_model.forward_unified(
            rgb=torch.zeros((1, 2, 3, 64, 64), dtype=torch.float32),
            input_ids=torch.tensor([[1, 2, 3, 4]], dtype=torch.long),
            attention_mask=torch.ones((1, 4), dtype=torch.long),
        )


def test_freeze_qwen_vision_and_lora_base_preserved_under_full_scope() -> None:
    """`trainable_scope=full` preserves frozen base Qwen ViT (with or without Vision LoRA) and frozen Arm C stem."""
    # Case A: QA bundle WITHOUT vision LoRA (vision_lora.enabled=False) + explicit freeze_qwen_vision=True
    dir_a = ARTIFACT_DIR / "freeze_vis_no_lora"
    torch.manual_seed(733)
    cfg_a = SpatialV2UnifiedConfig.spatial_v2_v1(
        vla_head_mode="none",
        tiny=True,
        attention_mode="timestamp_causal",
        fast_deltanet_backend="reference",
        action_exit_layer=24,
        enable_relational_slots=False,
    )
    cfg_a.vision_lora.enabled = False
    qa_a = SpatialV2Stage2Model.from_unified_config(cfg_a, gradient_checkpointing=False, freeze_qwen_vision=False)
    export_consolidated_bundle(dir_a, qa_a, is_dist=False, sharding="none", rank=0)

    pol_a, _ = SpatialV2NavPolicy.from_sealed_bundle(
        dir_a,
        cfg=SpatialV2NavConfig(image_size=64, history_frames=4, freeze_qwen_vision=True, tiny=True),
        device="cpu",
        param_dtype=torch.float32,
        offline=True,
    )
    pol_a.set_trainable_scope("full", freeze_qwen_vision=True)
    vis_trainable_a = [n for n, p in pol_a.s2.lm.model.visual.named_parameters() if p.requires_grad]
    assert vis_trainable_a == [], f"Expected 0 trainable base Qwen ViT params, got {vis_trainable_a[:5]}"
    # Previously frozen Arm C stem params must stay frozen too
    assert all(
        not p.requires_grad
        for n, p in pol_a.s2.named_parameters()
        if n in pol_a._initial_frozen_param_names
    )

    vis_before_a = {n: p.detach().clone() for n, p in pol_a.s2.lm.model.visual.named_parameters()}
    nav_before_a = {n: p.detach().clone() for n, p in pol_a.nav_head.named_parameters()}
    opt_a = torch.optim.AdamW(
        pol_a.build_optimizer_param_groups(lm_lr=1e-3, frontend_lr=1e-3, head_lr=1e-3),
    )
    ds = SyntheticCausalNavDataset(num_samples=2, history_frames=4, image_size=64, seed=733)
    mb = nav_collate_fn([ds[0], ds[1]])
    pol_a.train()
    opt_a.zero_grad(set_to_none=True)
    pol_a(
        rgb_history=mb["rgb_history"],
        frame_mask=mb["frame_mask"],
        instructions=mb["instructions"],
        action_gt=mb["action_gt"],
        aux_polar_gt=mb["aux_polar_gt"],
        polar_valid=mb["polar_valid"],
    )["loss"].backward()
    opt_a.step()

    for n, p in pol_a.s2.lm.model.visual.named_parameters():
        assert p.grad is None, f"Frozen base ViT param {n} received grad!"
        assert float((p.detach() - vis_before_a[n]).abs().max().item()) == 0.0, f"Frozen base ViT param {n} moved!"
    assert any(
        float((p.detach() - nav_before_a[n]).abs().max().item()) > 0.0
        for n, p in pol_a.nav_head.named_parameters()
    )

    # Case B: QA bundle WITH freeze_qwen_vision=True + Vision LoRA adapters (base frozen, LoRA trainable!)
    dir_b = ARTIFACT_DIR / "freeze_vis_with_lora"
    torch.manual_seed(739)
    cfg_b = SpatialV2UnifiedConfig.spatial_v2_v1(
        vla_head_mode="none",
        tiny=True,
        attention_mode="timestamp_causal",
        fast_deltanet_backend="reference",
        action_exit_layer=24,
        enable_relational_slots=False,
    )
    cfg_b.vision_lora.enabled = True
    cfg_b.vision_lora.rank = 4
    qa_b = SpatialV2Stage2Model.from_unified_config(cfg_b, gradient_checkpointing=False, freeze_qwen_vision=True)
    export_consolidated_bundle(dir_b, qa_b, is_dist=False, sharding="none", rank=0)

    pol_b, _ = SpatialV2NavPolicy.from_sealed_bundle(
        dir_b,
        cfg=SpatialV2NavConfig(image_size=64, history_frames=4, tiny=True),
        device="cpu",
        param_dtype=torch.float32,
        offline=True,
    )
    pol_b.set_trainable_scope("full")  # Must preserve bundle's freeze_qwen_vision=True automatically!
    base_vis_trainable = [
        n
        for n, p in pol_b.s2.lm.model.visual.named_parameters()
        if p.requires_grad and ("lora_a" not in n and "lora_b" not in n)
    ]
    lora_vis_trainable = [
        n
        for n, p in pol_b.s2.lm.model.visual.named_parameters()
        if p.requires_grad and ("lora_a" in n or "lora_b" in n)
    ]
    assert base_vis_trainable == [], f"Base ViT params were unfrozen: {base_vis_trainable[:5]}"
    assert len(lora_vis_trainable) > 0, "Expected Vision LoRA adapters to remain trainable!"

    base_before_b = {
        n: p.detach().clone()
        for n, p in pol_b.s2.lm.model.visual.named_parameters()
        if ("lora_a" not in n and "lora_b" not in n)
    }
    opt_b = torch.optim.AdamW(
        pol_b.build_optimizer_param_groups(lm_lr=1e-3, frontend_lr=1e-3, head_lr=1e-3),
    )
    pol_b.train()
    opt_b.zero_grad(set_to_none=True)
    pol_b(
        rgb_history=mb["rgb_history"],
        frame_mask=mb["frame_mask"],
        instructions=mb["instructions"],
        action_gt=mb["action_gt"],
        aux_polar_gt=mb["aux_polar_gt"],
        polar_valid=mb["polar_valid"],
    )["loss"].backward()
    assert _max_grad(pol_b.s2.lm.model.visual, "lora_b") > 0.0
    opt_b.step()
    for n, p in pol_b.s2.lm.model.visual.named_parameters():
        if "lora_a" not in n and "lora_b" not in n:
            assert float((p.detach() - base_before_b[n]).abs().max().item()) == 0.0


def test_train_nav_vla_cli_spatial_v2_fsdp2_2rank_pre_post_export_parity() -> None:
    """2-rank torchrun CLI for `train_nav_vla.py --backbone-type spatial_v2 --sharding fsdp2 --verify-cold-reload`."""
    import subprocess
    import sys

    run_dir = ARTIFACT_DIR / "cli_s2_fsdp2_2rank"
    sealed_dir = run_dir / "qa_sealed_src"
    out_dir = run_dir / "train_out"
    run_dir.mkdir(parents=True, exist_ok=True)

    qa_model = _build_qa_sealed_tiny_s2(seed=751, enable_relational_slots=False)
    export_consolidated_bundle(sealed_dir, qa_model, is_dist=False, sharding="none", rank=0)

    port = _find_free_port()
    cmd = [
        sys.executable,
        "-m",
        "torch.distributed.run",
        "--nproc_per_node=2",
        f"--master_port={port}",
        str(WORK_DIR / "train_nav_vla.py"),
        "--arm",
        "V2",
        "--backbone-type",
        "spatial_v2",
        "--spatial-v2-bundle",
        str(sealed_dir),
        "--sharding",
        "fsdp2",
        "--trainable-scope",
        "full",
        "--freeze-qwen-vision",
        "--gradient-checkpointing",
        "--synthetic-data",
        "--out-dir",
        str(out_dir),
        "--steps",
        "1",
        "--batch-size",
        "2",
        "--grad-accum",
        "2",
        "--history-frames",
        "8",
        "--history-mode",
        "hybrid_4g4r",
        "--image-size",
        "64",
        "--balanced-batch-quota",
        "1,1,1,1",
        "--proprio-mode",
        "none",
        "--drop-prev-action",
        "--action-exit-layer",
        "24",
        "--num-workers",
        "0",
        "--verify-cold-reload",
        "--tiny",
    ]
    env = os.environ.copy()
    env["CUDA_VISIBLE_DEVICES"] = ""
    env["PYTHONPATH"] = f"{WORK_DIR}:{WORK_DIR.parent}:{env.get('PYTHONPATH', '')}"
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    assert res.returncode == 0, (
        f"2-rank FSDP2 spatial_v2 CLI failed (rc={res.returncode}):\n"
        f"STDOUT:\n{res.stdout[-2500:]}\nSTDERR:\n{res.stderr[-2500:]}"
    )
    assert (out_dir / "TRAIN_COMPLETE").is_file()
    summary = json.loads((out_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "TRAIN_COMPLETE"
    assert summary["sharding"] == "fsdp2"
    assert summary["world_size"] == 2
    assert summary["freeze_qwen_vision"] is True
    assert summary["gated_deltanet_fp32_count"] == 72
    receipt = summary["cold_reload_receipt"]
    assert receipt is not None and receipt["passed"] is True
    assert "offline_cold_reload_only" not in receipt
    assert receipt["nav_head_trained"] is True
    assert receipt["verified_fp32_count"] == 72
    assert receipt["logits_max_abs_diff"] < 1e-5
    assert receipt["stop_max_abs_diff"] < 1e-5
    assert receipt["polar_max_abs_diff"] < 1e-5


def test_orchard_nav_s2_launcher_syntax_and_leak_free_defaults() -> None:
    """`orchard_nav_s2_launch.sh` passes `bash -n`, defaults leak-free EXCLUDE_SCENES, and supports FREEZE_QWEN_VISION."""
    import subprocess

    for name in ("orchard_nav_s2_launch.sh", "orchard_train_nav_vla.sh"):
        res = subprocess.run(["bash", "-n", str(WORK_DIR / name)], capture_output=True, text=True, check=False)
        assert res.returncode == 0, f"bash -n failed on {name}: {res.stderr}"

    s2_txt = (WORK_DIR / "orchard_nav_s2_launch.sh").read_text(encoding="utf-8")
    assert 'EXCLUDE_SCENES="${EXCLUDE_SCENES:-1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F}"' in s2_txt
    assert '"${EXCLUDE_SCENES^^}" != "NONE"' in s2_txt
    assert "--exclude-scenes" in s2_txt
    assert "FREEZE_QWEN_VISION" in s2_txt
    assert "--freeze-qwen-vision" in s2_txt


def test_bridge_static_ast_zero_external_tools_and_zero_deletions() -> None:
    """Verify `spatial_v2_nav_bridge.py` imports zero external tools and performs zero file deletions."""
    fpath = WORK_DIR / "spatial_v2_nav_bridge.py"
    src = fpath.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(fpath))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod = alias.name.lower()
                for bad in FORBIDDEN_IMPORT_SUBSTRINGS:
                    assert bad not in mod, f"Forbidden import {mod!r} in {fpath.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                mod = node.module.lower()
                for bad in FORBIDDEN_IMPORT_SUBSTRINGS:
                    assert bad not in mod, f"Forbidden import {mod!r} in {fpath.name}"
        elif isinstance(node, ast.Attribute) and node.attr in ("unlink", "rmtree", "remove"):
            if isinstance(node.value, ast.Name) and node.value.id in ("os", "shutil", "path", "Path", "shm_path"):
                raise AssertionError(f"Disallowed deletion call {node.value.id}.{node.attr} in {fpath.name}")
