"""Verification suite for the Native End-to-End R2R-CE Navigation VLA Harness.

Covers:
  1. Split disjointness & zero-leakage manifest integrity (SHA256 + 0 train/val/K1 overlap + dataset blocklist).
  2. Strict temporal causality (`t <= now` index selection, masked future RGB/proprio zero-leak invariance,
     and cached vs full forward numerical parity).
  3. End-to-end `action_loss`-only gradient flow back into Qwen3.5 visual encoder, DeltaNet layer 1,
     tap layer 16, tap layer 24, and `NavActionHead`, PLUS strict 48-tensor `fp32` `GatedDeltaNet` invariant
     across load, `.bfloat16()`, `.to()`, AdamW step, export, and cold reload.
  4. Offline single-checkpoint export & cold-reload exact numerical parity.
  5. Zero-external-tool static AST check across all harness modules (no DA3, SAM3, G3T, Pi3, VGGT,
     click solvers, depth workers, or LLM API teachers; no oracle follower in closed-loop eval).
"""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
import torch

from nav_dataset import (
    DEFAULT_SPLIT_MANIFEST,
    PROPRIO_DIM,
    R2RCETrajectoryDataset,
    SyntheticCausalNavDataset,
    nav_collate_fn,
    select_causal_history_indices,
)
from nav_policy import (
    EXPECTED_DELTANET_FP32_COUNT,
    NavPolicyConfig,
    Qwen35NavPolicy,
    load_nav_policy_bundle,
    save_nav_policy_bundle,
)

WORK_DIR = Path(__file__).resolve().parent
ARTIFACT_DIR = WORK_DIR / "out" / "pytest_artifacts"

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


def test_split_manifest_sha256_and_zero_leakage() -> None:
    manifest_path = DEFAULT_SPLIT_MANIFEST
    sha_path = Path(str(manifest_path) + ".sha256")
    assert manifest_path.is_file(), f"Missing manifest: {manifest_path}"
    assert sha_path.is_file(), f"Missing SHA256 file: {sha_path}"

    expected_sha = sha_path.read_text(encoding="utf-8").strip().split()[0]
    actual_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    assert actual_sha == expected_sha, f"Manifest SHA mismatch: {actual_sha} != {expected_sha}"

    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    splits = m["splits"]
    train_scenes = {s.casefold() for s in splits["train_10pct_s0"]["scene_ids"]}
    val600_scenes = {s.casefold() for s in splits["val_unseen_600_s0"]["scene_ids"]}
    rand100_scenes = {s.casefold() for s in splits["rand100"]["scene_ids"]}
    test_scenes = {s.casefold() for s in splits["test"]["scene_ids"]}

    assert len(train_scenes) == 61
    assert len(val600_scenes) == 11
    assert len(splits["train_10pct_s0"]["episode_ids"]) == 1082
    assert len(splits["val_unseen_600_s0"]["episode_ids"]) == 600
    assert len(splits["rand100"]["episode_ids"]) == 100
    assert splits["rand100"]["role"] == "INTEGRATION_SMOKE_ONLY_NEVER_TUNE"

    # Zero scene overlap across splits
    assert len(train_scenes & val600_scenes) == 0
    assert len(train_scenes & rand100_scenes) == 0
    assert len(train_scenes & test_scenes) == 0
    assert len(val600_scenes & test_scenes) == 0

    # Zero scene overlap with K1 / Spatial-V2 pretraining manifests
    leaks = m["disjointness_audit"]
    assert leaks["all_checks_passed"] is True
    assert leaks["k1_pretrain_manifest"]["overlap_with_r2rce_val_unseen_or_test"] == []
    assert leaks["e05_pretrain_manifests"]["overlap_with_r2rce_val_unseen_or_test"] == []
    assert leaks["train_10pct_vs_val_unseen_600_overlap"] == []
    assert leaks["train_vs_test_overlap"] == []


def test_dataset_blocks_eval_scene_leakage() -> None:
    # Build a synthetic tiny shard index containing one val_unseen scene and verify blocklist raises
    leak_dir = ARTIFACT_DIR / "leak_guard_test"
    leak_dir.mkdir(parents=True, exist_ok=True)
    index_payload = {
        "schema": "r2rce_e2e_causal_shards_v1",
        "episodes": [
            {
                "episode_id": 999999,
                "trajectory_id": 999999,
                "scene": "zsNo4HB9uLZ",  # real R2R-CE val_unseen scene
                "instruction": "Walk to the door.",
                "num_steps": 3,
                "shard_relpath": "episodes/ep_999999.npz",
            }
        ],
    }
    (leak_dir / "index.json").write_text(json.dumps(index_payload), encoding="utf-8")
    with pytest.raises(RuntimeError, match="Scene leakage blocked"):
        R2RCETrajectoryDataset(shard_dir=leak_dir, blocked_scenes=["zsNo4HB9uLZ"])


def test_causal_history_index_selection() -> None:
    for k in (1, 4, 8, 12):
        for step_t in range(0, 65):
            idxs = select_causal_history_indices(step_t, history_frames=k)
            assert len(idxs) >= 1
            assert len(idxs) <= k
            assert idxs[-1] == step_t, f"Last index must be current step_t={step_t}, got {idxs}"
            assert all(0 <= i <= step_t for i in idxs), f"Future frame leak: {idxs} for step_t={step_t}"
            assert idxs == sorted(idxs), f"Non-monotonic history indices: {idxs}"
            assert len(set(idxs)) == len(idxs), f"Duplicate history indices: {idxs}"


def test_strict_temporal_causality_future_slots_zero_leak() -> None:
    torch.manual_seed(7)
    cfg = NavPolicyConfig(
        arm_name="TINY_CAUSAL",
        image_size=64,
        history_frames=6,
        head_dim=64,
        head_num_heads=4,
        head_num_layers=1,
        tiny=True,
    )
    policy = Qwen35NavPolicy.from_backbone(cfg=cfg, param_dtype=torch.float32)
    policy.eval()

    bsz, k_frames = 2, 6
    rgb_a = torch.randint(0, 256, (bsz, k_frames, 3, 64, 64), dtype=torch.uint8)
    proprio_a = torch.randn(bsz, k_frames, PROPRIO_DIM, dtype=torch.float32)
    frame_mask = torch.tensor(
        [
            [True, True, True, False, False, False],
            [True, True, False, False, False, False],
        ],
        dtype=torch.bool,
    )
    instructions = ["Go down the hallway and turn left.", "Walk past the couch and stop."]

    # Construct version B where ALL masked (future) slots are violently altered
    rgb_b = rgb_a.clone()
    proprio_b = proprio_a.clone()
    rgb_b[0, 3:] = 255 - rgb_a[0, 3:]
    rgb_b[1, 2:] = torch.randint(0, 256, rgb_b[1, 2:].shape, dtype=torch.uint8)
    proprio_b[0, 3:] = 999.0
    proprio_b[1, 2:] = -777.0

    with torch.no_grad():
        out_a = policy(rgb_history=rgb_a, frame_mask=frame_mask, instructions=instructions, proprio=proprio_a)
        out_b = policy(rgb_history=rgb_b, frame_mask=frame_mask, instructions=instructions, proprio=proprio_b)

    logits_diff = float((out_a["action_logits"] - out_b["action_logits"]).abs().max().item())
    polar_diff = float((out_a["aux_polar"] - out_b["aux_polar"]).abs().max().item())
    assert logits_diff == 0.0, f"Future masked slot leaked into action_logits: max_diff={logits_diff}"
    assert polar_diff == 0.0, f"Future masked slot leaked into aux_polar: max_diff={polar_diff}"

    # Verify changing a VALID slot (<= t_now) DOES change outputs (non-degenerate policy)
    rgb_c = rgb_a.clone()
    rgb_c[0, 2] = 255 - rgb_a[0, 2]
    with torch.no_grad():
        out_c = policy(rgb_history=rgb_c, frame_mask=frame_mask, instructions=instructions, proprio=proprio_a)
    valid_diff = float((out_a["action_logits"][0] - out_c["action_logits"][0]).abs().max().item())
    assert valid_diff > 1e-5, f"Valid current-frame perturbation had no effect: diff={valid_diff}"


def test_cached_step_matches_full_forward_exactly() -> None:
    torch.manual_seed(11)
    cfg = NavPolicyConfig(
        arm_name="TINY_CACHE",
        image_size=64,
        history_frames=4,
        head_dim=64,
        head_num_heads=4,
        head_num_layers=1,
        tiny=True,
    )
    policy = Qwen35NavPolicy.from_backbone(cfg=cfg, param_dtype=torch.float32)
    policy.eval()

    rng = np.random.default_rng(11)
    frames_hwc = [rng.integers(0, 256, size=(64, 64, 3), dtype=np.uint8) for _ in range(5)]
    proprios = [rng.standard_normal(PROPRIO_DIM).astype(np.float32) for _ in range(5)]
    ins = "Turn right into the kitchen and stop near the table."
    cache = {}

    for step_t in range(5):
        cached = policy.act_step_cached(
            rgb_hwc=frames_hwc[step_t],
            instruction=ins,
            proprio_cur=proprios[step_t],
            episode_cache=cache,
        )
        # Re-run full uncached forward over exact causal history indices
        hist_idxs = select_causal_history_indices(step_t, cfg.history_frames)
        rgb_hist = np.zeros((1, cfg.history_frames, 3, 64, 64), dtype=np.uint8)
        prop_hist = np.zeros((1, cfg.history_frames, PROPRIO_DIM), dtype=np.float32)
        fmask = np.zeros((1, cfg.history_frames), dtype=np.bool_)
        for slot_i, tidx in enumerate(hist_idxs):
            rgb_hist[0, slot_i] = np.transpose(frames_hwc[tidx], (2, 0, 1))
            prop_hist[0, slot_i] = proprios[tidx]
            fmask[0, slot_i] = True
        with torch.no_grad():
            full_out = policy(
                rgb_history=torch.from_numpy(rgb_hist),
                frame_mask=torch.from_numpy(fmask),
                instructions=[ins],
                proprio=torch.from_numpy(prop_hist),
            )
        ref_logits = full_out["action_logits"][0].numpy()
        got_logits = np.asarray(cached["action_logits"], dtype=np.float32)
        diff = float(np.max(np.abs(ref_logits - got_logits)))
        assert diff < 1e-5, f"Step {step_t}: cached vs full forward mismatch: {diff}"


def test_action_loss_only_gradient_flow_and_48_fp32_deltanet() -> None:
    torch.manual_seed(23)
    cfg = NavPolicyConfig(
        arm_name="TINY_GRAD",
        image_size=64,
        history_frames=4,
        head_dim=64,
        head_num_heads=4,
        head_num_layers=1,
        use_aux_polar=False,
        aux_polar_weight=0.0,
        tiny=True,
    )
    policy = Qwen35NavPolicy.from_backbone(cfg=cfg, param_dtype=torch.bfloat16)
    # Explicitly test `.bfloat16()` and `.to(dtype=torch.bfloat16)` guards!
    policy = policy.bfloat16()
    policy = policy.to(dtype=torch.bfloat16)
    fp32_count, fp32_names = policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)
    assert fp32_count == 48, f"Expected 48 fp32 GatedDeltaNet tensors, got {fp32_count}"
    assert len(fp32_names) == 48

    policy.set_trainable_scope("full")
    ds = SyntheticCausalNavDataset(num_samples=4, history_frames=4, image_size=64, seed=23)
    batch = nav_collate_fn([ds[0], ds[1]])

    # Backward purely from `action_loss` (aux_polar_weight=0.0, zero auxiliary/teacher loss)
    out = policy(
        rgb_history=batch["rgb_history"],
        frame_mask=batch["frame_mask"],
        instructions=batch["instructions"],
        proprio=batch["proprio"],
        action_gt=batch["action_gt"],
        aux_polar_weight=0.0,
    )
    assert float(out["polar_loss"].item()) == 0.0
    action_loss = out["action_loss"]
    assert torch.isfinite(action_loss)
    action_loss.backward()

    def grad_norm_of(mod: torch.nn.Module) -> float:
        sq = 0.0
        for p in mod.parameters():
            if p.grad is not None:
                assert torch.isfinite(p.grad).all(), "Non-finite gradient detected!"
                sq += float(p.grad.detach().float().pow(2).sum().item())
        return sq**0.5

    gn_head = grad_norm_of(policy.nav_head)
    gn_tap24 = grad_norm_of(policy.lm.model.language_model.layers[23])
    gn_tap16 = grad_norm_of(policy.lm.model.language_model.layers[15])
    gn_layer1 = grad_norm_of(policy.lm.model.language_model.layers[0])
    gn_vis = grad_norm_of(policy.lm.model.visual)

    assert gn_head > 0.0, f"Zero grad in nav_head: {gn_head}"
    assert gn_tap24 > 0.0, f"Zero grad in LM tap layer 24: {gn_tap24}"
    assert gn_tap16 > 0.0, f"Zero grad in LM tap layer 16: {gn_tap16}"
    assert gn_layer1 > 0.0, f"Zero grad in LM layer 1 (DeltaNet): {gn_layer1}"
    assert gn_vis > 0.0, f"Zero grad in Qwen3.5 visual encoder: {gn_vis}"

    # Verify optimizer step + enforce keeps all 48 DeltaNet tensors strictly fp32
    opt = torch.optim.AdamW([p for p in policy.parameters() if p.requires_grad], lr=1e-4)
    opt.step()
    policy.enforce_gated_deltanet_fp32()
    fp32_after, _ = policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)
    assert fp32_after == 48


def test_export_and_cold_reload_parity() -> None:
    torch.manual_seed(31)
    cfg = NavPolicyConfig(
        arm_name="TINY_EXPORT",
        image_size=64,
        history_frames=4,
        head_dim=64,
        head_num_heads=4,
        head_num_layers=1,
        tiny=True,
    )
    policy = Qwen35NavPolicy.from_backbone(cfg=cfg, param_dtype=torch.bfloat16)
    policy.eval()

    ds = SyntheticCausalNavDataset(num_samples=2, history_frames=4, image_size=64, seed=31)
    batch = nav_collate_fn([ds[0]])
    with torch.no_grad():
        ref_out = policy(
            rgb_history=batch["rgb_history"],
            frame_mask=batch["frame_mask"],
            instructions=batch["instructions"],
            proprio=batch["proprio"],
        )

    bundle_dir = ARTIFACT_DIR / "tiny_export_bundle"
    manifest = save_nav_policy_bundle(policy, bundle_dir, extra_meta={"test": "export_cold_reload"})
    assert manifest["gated_deltanet_fp32_count"] == 48
    assert (bundle_dir / "policy_weights.safetensors").is_file()
    assert (bundle_dir / "dtype_manifest.json").is_file()
    assert (bundle_dir / "nav_policy_config.json").is_file()

    reloaded, rel_meta = load_nav_policy_bundle(bundle_dir, device="cpu", param_dtype=torch.bfloat16)
    reloaded.eval()
    assert rel_meta["verified_fp32_count"] == 48

    with torch.no_grad():
        rel_out = reloaded(
            rgb_history=batch["rgb_history"],
            frame_mask=batch["frame_mask"],
            instructions=batch["instructions"],
            proprio=batch["proprio"],
        )
    diff_logits = float((ref_out["action_logits"].float() - rel_out["action_logits"].float()).abs().max().item())
    diff_polar = float((ref_out["aux_polar"].float() - rel_out["aux_polar"].float()).abs().max().item())
    assert diff_logits < 1e-4, f"Cold reload logits mismatch: {diff_logits}"
    assert diff_polar < 1e-4, f"Cold reload polar mismatch: {diff_polar}"


def test_zero_external_tool_static_imports_and_no_oracle_eval() -> None:
    target_files = [
        WORK_DIR / "nav_dataset.py",
        WORK_DIR / "nav_policy.py",
        WORK_DIR / "train_nav_vla.py",
        WORK_DIR / "nav_policy_worker.py",
        WORK_DIR / "eval_nav_closed_loop.py",
    ]
    for fpath in target_files:
        src = fpath.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(fpath))
        imported_modules = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_modules.append(alias.name.lower())
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported_modules.append(node.module.lower())
        for mod in imported_modules:
            for bad in FORBIDDEN_IMPORT_SUBSTRINGS:
                assert bad not in mod, f"Forbidden external tool import {mod!r} in {fpath.name}"

        # Ensure zero file-deletion calls (rm_guard policy compliance)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in ("unlink", "rmtree", "remove"):
                if isinstance(node.value, ast.Name) and node.value.id in ("os", "shutil", "path", "Path", "shm_path"):
                    raise AssertionError(f"Disallowed deletion call {node.value.id}.{node.attr} in {fpath.name}")

    # Verify closed-loop evaluator NEVER invokes Habitat oracle follower or shortest-path solver
    eval_src = (WORK_DIR / "eval_nav_closed_loop.py").read_text(encoding="utf-8")
    assert ".follower(" not in eval_src, "Closed-loop evaluator must NEVER invoke Habitat oracle follower"
    assert "GreedyGeodesicFollower" not in eval_src, "Closed-loop evaluator must NEVER use GreedyGeodesicFollower"
    assert "pixel_click" not in eval_src.lower(), "Closed-loop evaluator must NEVER use pixel-click solver"
