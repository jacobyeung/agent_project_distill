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
    assert fp32_count == 72, f"Expected 72 fp32 GatedDeltaNet tensors, got {fp32_count}"
    assert len(fp32_names) == 72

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
    assert fp32_after == 72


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
    assert manifest["gated_deltanet_fp32_count"] == 72
    assert (bundle_dir / "policy_weights.safetensors").is_file()
    assert (bundle_dir / "dtype_manifest.json").is_file()
    assert (bundle_dir / "nav_policy_config.json").is_file()

    reloaded, rel_meta = load_nav_policy_bundle(bundle_dir, device="cpu", param_dtype=torch.bfloat16)
    reloaded.eval()
    assert rel_meta["verified_fp32_count"] == 72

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


def test_action_class_weights_microbatch_one_scaling() -> None:
    from train_nav_vla import compute_action_class_weights

    class _DummyShardDS:
        index = {"action_counts": {"stop": 1082, "forward": 40396, "turn_left": 10881, "turn_right": 10390}}

        def __len__(self) -> int:
            return 62749

    w, info = compute_action_class_weights("auto", _DummyShardDS(), weight_cap=4.0)
    assert w is not None and info is not None
    assert abs(float(w[0] / w[1]) - 4.0) < 1e-4
    # Expected sample weight on dataset distribution must equal 1.0
    probs = np.array([1082, 40396, 10881, 10390], dtype=np.float64) / 62749.0
    assert abs(float(np.dot(probs, w.numpy())) - 1.0) < 1e-5

    # Verify micro-batch size 1 does NOT cancel weights!
    torch.manual_seed(41)
    cfg = NavPolicyConfig(
        arm_name="TINY_WCE",
        image_size=64,
        history_frames=2,
        head_dim=64,
        head_num_heads=4,
        head_num_layers=1,
        use_aux_polar=False,
        aux_polar_weight=0.0,
        tiny=True,
    )
    policy = Qwen35NavPolicy.from_backbone(cfg=cfg, param_dtype=torch.float32)
    policy.eval()
    ds = SyntheticCausalNavDataset(num_samples=2, history_frames=2, image_size=64, seed=41)
    batch = nav_collate_fn([ds[0]])
    out_unw = policy(
        rgb_history=batch["rgb_history"],
        frame_mask=batch["frame_mask"],
        instructions=batch["instructions"],
        proprio=batch["proprio"],
        action_gt=torch.tensor([0], dtype=torch.long),
        action_class_weights=None,
    )
    out_w = policy(
        rgb_history=batch["rgb_history"],
        frame_mask=batch["frame_mask"],
        instructions=batch["instructions"],
        proprio=batch["proprio"],
        action_gt=torch.tensor([0], dtype=torch.long),
        action_class_weights=w,
    )
    ratio = float(out_w["action_loss"].item() / out_unw["action_loss"].item())
    assert abs(ratio - float(w[0].item())) < 1e-5, f"bs=1 weight scaling failed: {ratio} vs {float(w[0])}"


def test_drop_prev_action_invariance() -> None:
    torch.manual_seed(53)
    cfg = NavPolicyConfig(
        arm_name="TINY_DROP_PREV",
        image_size=64,
        history_frames=2,
        head_dim=64,
        head_num_heads=4,
        head_num_layers=1,
        drop_prev_action=True,
        tiny=True,
    )
    policy = Qwen35NavPolicy.from_backbone(cfg=cfg, param_dtype=torch.float32)
    policy.eval()
    ds = SyntheticCausalNavDataset(num_samples=2, history_frames=2, image_size=64, seed=53)
    batch = nav_collate_fn([ds[0]])
    p_a = batch["proprio"].clone()
    p_b = batch["proprio"].clone()
    p_a[..., 4:8] = torch.tensor([0.0, 1.0, 0.0, 0.0])
    p_b[..., 4:8] = torch.tensor([0.0, 0.0, 0.0, 1.0])
    with torch.no_grad():
        out_a = policy(
            rgb_history=batch["rgb_history"],
            frame_mask=batch["frame_mask"],
            instructions=batch["instructions"],
            proprio=p_a,
        )
        out_b = policy(
            rgb_history=batch["rgb_history"],
            frame_mask=batch["frame_mask"],
            instructions=batch["instructions"],
            proprio=p_b,
        )
    diff = float((out_a["action_logits"] - out_b["action_logits"]).abs().max().item())
    assert diff == 0.0, f"drop_prev_action leaked prev_action_onehot into logits: diff={diff}"


def test_hybrid_4g4r_history_and_factorized_subgoal_head_72_fp32() -> None:
    from train_nav_vla import BalancedQuotaStepSampler

    # 1. Hybrid 4-global + 4-recent history invariants
    for step_t in range(0, 80):
        idxs = select_causal_history_indices(step_t, history_frames=8, mode="hybrid_4g4r")
        assert len(idxs) == min(step_t + 1, 8)
        assert idxs[-1] == step_t
        assert idxs == sorted(idxs) and len(set(idxs)) == len(idxs)
        if step_t >= 7:
            assert idxs[0] == 0
            assert idxs[-4:] == [step_t - 3, step_t - 2, step_t - 1, step_t]

    # 2. Factorized STOP head + subgoal conditioning forward, backward, export & 72/72 reload
    torch.manual_seed(61)
    cfg = NavPolicyConfig(
        arm_name="TINY_V3",
        image_size=64,
        history_frames=8,
        history_mode="hybrid_4g4r",
        head_dim=64,
        head_num_heads=4,
        head_num_layers=1,
        use_aux_polar=True,
        aux_polar_weight=0.25,
        drop_prev_action=True,
        factorized_stop_head=True,
        subgoal_cond_move=True,
        stop_threshold=0.42,
        tiny=True,
    )
    policy = Qwen35NavPolicy.from_backbone(cfg=cfg, param_dtype=torch.bfloat16)
    fp32_n, _ = policy.verify_fp32_deltanet(expected_count=72)
    assert fp32_n == 72

    ds = SyntheticCausalNavDataset(num_samples=8, history_frames=8, image_size=64, seed=61)
    batch = nav_collate_fn([ds[0], ds[1], ds[2], ds[3]])
    out = policy(
        rgb_history=batch["rgb_history"],
        frame_mask=batch["frame_mask"],
        instructions=batch["instructions"],
        proprio=batch["proprio"],
        action_gt=batch["action_gt"],
        aux_polar_gt=batch["aux_polar_gt"],
        polar_valid=batch["polar_valid"],
    )
    assert out["stop_logit"].shape == (4,)
    assert out["move_logits"].shape == (4, 3)
    # Exact probability sum == 1.0 in factorized head
    probs = torch.exp(out["action_logits"].float())
    assert torch.allclose(probs.sum(dim=-1), torch.ones(4), atol=1e-4)
    out["loss"].backward()
    for mod in (policy.nav_head.stop_head, policy.nav_head.move_head, policy.nav_head.polar_cond_mlp, policy.nav_head.polar_subgoal_head):
        gn = sum(float(p.grad.detach().float().pow(2).sum().item()) for p in mod.parameters() if p.grad is not None)
        assert gn > 0.0, f"Zero grad in {mod}"

    bdir = ARTIFACT_DIR / "tiny_v3_bundle"
    m = save_nav_policy_bundle(policy, bdir)
    assert m["gated_deltanet_fp32_count"] == 72
    rel, rmeta = load_nav_policy_bundle(bdir, device="cpu", param_dtype=torch.bfloat16)
    assert rmeta["verified_fp32_count"] == 72
    assert rel.cfg.factorized_stop_head is True and rel.cfg.subgoal_cond_move is True
    assert rel.cfg.history_mode == "hybrid_4g4r" and abs(rel.cfg.stop_threshold - 0.42) < 1e-6

    # 3. BalancedQuotaStepSampler exact 1/3/2/2 quota verification
    acts = [0] * 10 + [1] * 40 + [2] * 20 + [3] * 20
    recs = [False] * 80 + [True] * 10
    smp = BalancedQuotaStepSampler(acts, recs, quota=[1, 3, 2, 2], num_steps=5, step_samples_per_rank=8, recovery_mix_frac=0.2, seed=17)
    idxs = list(iter(smp))
    assert len(idxs) == 40
    for s in range(5):
        chunk = [acts[i] for i in idxs[s * 8 : (s + 1) * 8]]
        assert [chunk.count(c) for c in range(4)] == [1, 3, 2, 2]


def test_proprio_mode_admissibility_and_ep_f1_calibration() -> None:
    from calibrate_and_overfit_v3 import select_stop_threshold

    ds = SyntheticCausalNavDataset(num_samples=2, history_frames=2, image_size=64, seed=71)
    batch = nav_collate_fn([ds[0]])

    # 1. proprio_mode="none": zero sensitivity to ALL 8 proprio dims (dx, dz, sin, cos, prev_action)
    torch.manual_seed(71)
    cfg_none = NavPolicyConfig(
        arm_name="TINY_PNONE",
        image_size=64,
        history_frames=2,
        head_dim=64,
        head_num_heads=4,
        head_num_layers=1,
        proprio_mode="none",
        factorized_stop_head=True,
        subgoal_cond_move=True,
        tiny=True,
    )
    pol_none = Qwen35NavPolicy.from_backbone(cfg=cfg_none, param_dtype=torch.float32)
    pol_none.eval()
    p_a = torch.full_like(batch["proprio"], 12.34)
    p_b = torch.full_like(batch["proprio"], -9.87)
    with torch.no_grad():
        oa = pol_none(rgb_history=batch["rgb_history"], frame_mask=batch["frame_mask"], instructions=batch["instructions"], proprio=p_a)
        ob = pol_none(rgb_history=batch["rgb_history"], frame_mask=batch["frame_mask"], instructions=batch["instructions"], proprio=p_b)
    assert float((oa["action_logits"] - ob["action_logits"]).abs().max().item()) == 0.0
    assert float((oa["stop_logit"] - ob["stop_logit"]).abs().max().item()) == 0.0

    # 2. proprio_mode="heading_only" + drop_prev_action: zero sensitivity to dx/dz & prev_action, non-zero to sin/cos
    torch.manual_seed(73)
    cfg_h = NavPolicyConfig(
        arm_name="TINY_PHEAD",
        image_size=64,
        history_frames=2,
        head_dim=64,
        head_num_heads=4,
        head_num_layers=1,
        proprio_mode="heading_only",
        drop_prev_action=True,
        tiny=True,
    )
    pol_h = Qwen35NavPolicy.from_backbone(cfg=cfg_h, param_dtype=torch.float32)
    pol_h.eval()
    ph_a = torch.zeros_like(batch["proprio"])
    ph_a[..., 0:2] = 15.0
    ph_a[..., 2:4] = torch.tensor([0.0, 1.0])
    ph_a[..., 4:8] = torch.tensor([0.0, 1.0, 0.0, 0.0])
    ph_b = ph_a.clone()
    ph_b[..., 0:2] = -20.0
    ph_b[..., 4:8] = torch.tensor([0.0, 0.0, 0.0, 1.0])
    ph_c = ph_a.clone()
    ph_c[..., 2:4] = torch.tensor([1.0, 0.0])
    with torch.no_grad():
        ha = pol_h(rgb_history=batch["rgb_history"], frame_mask=batch["frame_mask"], instructions=batch["instructions"], proprio=ph_a)
        hb = pol_h(rgb_history=batch["rgb_history"], frame_mask=batch["frame_mask"], instructions=batch["instructions"], proprio=ph_b)
        hc = pol_h(rgb_history=batch["rgb_history"], frame_mask=batch["frame_mask"], instructions=batch["instructions"], proprio=ph_c)
    assert float((ha["action_logits"] - hb["action_logits"]).abs().max().item()) == 0.0
    assert float((ha["action_logits"] - hc["action_logits"]).abs().max().item()) > 1e-6

    # 3. Episode-F1 threshold selection bounded by <=5% premature stop rate picks lower responsive tau on ties
    ep_groups = {}
    for i in range(20):
        # 20 episodes (len 11): early decoy at t=2 has p=0.40 (premature!), terminal t=10 spikes to 0.78 on 16 eps (0.85 on 8 eps)
        seq = [(t, 0.40 if t == 2 else 0.10, 1) for t in range(10)]
        term_p = 0.85 if i < 8 else (0.78 if i < 16 else 0.30)
        seq.append((10, term_p, 0))
        ep_groups[str(i)] = seq
    tau, best, _ = select_stop_threshold(ep_groups, objective="ep_f1", max_premature_stop_rate=0.05)
    assert best["ep_premature_stop_rate"] <= 0.05
    assert best["ep_near_goal_stop_rate"] == 0.8  # catches the 0.78 spikes (16/20) instead of blocking them at 0.80!
    assert 0.42 <= tau <= 0.78
