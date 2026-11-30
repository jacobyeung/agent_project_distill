"""Nav VLA v4 STOP-collapse recipe tests (CPU only).

Covers: exact remaining-path targets + soft STOP (<= 1 m) + recovery masking + move-label preservation; v3 bundle
backward compatibility; v4 forward/backward/cold-reload parity (stop, move, polar, rem-dist) and STOP/polar
decoupling; label smoothing; Spatial-V2 v4 bridge (72/72 FP32 GDN, da3_metric_exported=False); held-out
train_cal_dev open-loop validation + atomic best_bundle under 2-rank FSDP2 (N0/N1 and Spatial-V2); the companion
train_cal_dev manifest; `--trace-stop-curve` exact offline SR/SPL and its fail-closed refusal on val_unseen; and the
three Orchard launchers' NAV_RECIPE=v4 wiring.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import numpy as np
import pytest
import torch
import torch.nn as nn

from nav_dataset import (
    AUX_POLAR_DIM,
    PROPRIO_DIM,
    R2RCETrajectoryDataset,
    SyntheticCausalNavDataset,
    compute_remaining_path_m,
    encode_rgb_jpeg,
    nav_collate_fn,
)
from nav_policy import (
    DEFAULT_TAP_LAYERS,
    EXPECTED_DELTANET_FP32_COUNT,
    NavActionHead,
    NavPolicyConfig,
    Qwen35NavPolicy,
    decide_stop,
    load_nav_policy_bundle,
    save_nav_policy_bundle,
    smoothed_stop_bce,
    validate_stop_decision_config,
)
from train_nav_vla import (
    BalancedQuotaStepSampler,
    binary_auroc,
    compute_open_loop_val_metrics,
    parity_max_abs_diffs,
    run_open_loop_validation,
    select_val_indices,
)
import eval_nav_closed_loop as evm  # noqa: E402

WORK_DIR = Path(__file__).resolve().parent
ARTIFACT_DIR = WORK_DIR / "out" / "pytest_nav_v4_artifacts"
G4_MANIFEST = WORK_DIR / "manifests" / "r2rce_g4_split_manifest.json"
CAL_MANIFEST = WORK_DIR / "manifests" / "r2rce_train_cal_dev_manifest.json"
G4_SHA256 = "f164d97d2d1fc50310c67536c82b37b6b40793cbed18095bdab603b7fc0b9dd9"
CAL_SCENES = ["1LXtFkjw3qL", "5q7pvUzZiYa", "7y3sRwLe3Va", "VFuaQ6m2Qom", "VLzqgDo317F"]
V4_CFG_KEYS = (
    "stop_uses_polar_cond",
    "use_rem_dist_head",
    "rem_dist_weight",
    "stop_label_smoothing",
    "stop_radius_m",
    "stop_decision_mode",
    "stop_rem_dist_m",
)

# A: forwards at t = 0,1,3,5,6 (1.25 m); D: forwards at t = 1,3,4,5,7,8 (1.5 m). Turns move 0 m.
EP_A = [1, 1, 2, 1, 3, 1, 1, 0]
EP_D = [2, 1, 3, 1, 1, 1, 2, 1, 1, 0]


def _find_free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _positions_for(actions: Sequence[int], start: Sequence[float] = (0.0, 0.0, 0.0)) -> np.ndarray:
    """positions[t] = pose BEFORE action t (exactly how render_r2rce_shards records them)."""
    p = np.asarray(start, dtype=np.float64)
    h = 0.0
    out = []
    for a in actions:
        out.append(p.copy())
        if a == 1:
            p = p + 0.25 * np.array([-math.sin(h), 0.0, -math.cos(h)])
        elif a == 2:
            h += math.radians(15)
        elif a == 3:
            h -= math.radians(15)
    return np.asarray(out, dtype=np.float32)


def _expected_rem(actions: Sequence[int]) -> List[float]:
    fw_after = [sum(1 for a in actions[t:] if a == 1) for t in range(len(actions))]
    return [0.25 * n for n in fw_after]


def _write_shard_dir(root: Path, episodes: List[dict], image_size: int = 64, recovery: bool = False) -> None:
    ep_dir = root / "episodes"
    ep_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(7 if recovery else 3)
    recs = []
    for ep in episodes:
        acts = list(ep["actions"])
        n = len(acts)
        jpegs = [
            encode_rgb_jpeg(rng.integers(0, 256, size=(image_size, image_size, 3), dtype=np.uint8), image_size=image_size, quality=80)
            for _ in range(n)
        ]
        offsets = np.zeros((n + 1,), dtype=np.int64)
        for j, b in enumerate(jpegs):
            offsets[j + 1] = offsets[j] + len(b)
        arrays = dict(
            jpeg_bytes=np.frombuffer(b"".join(jpegs), dtype=np.uint8),
            jpeg_offsets=offsets,
            proprio=np.zeros((n, PROPRIO_DIM), dtype=np.float32),
            actions=np.asarray(acts, dtype=np.int64),
            aux_polar=np.tile(np.array([[0.5, 0.0, 1.0]], dtype=np.float32), (n, 1)),
            polar_valid=np.ones((n,), dtype=np.float32),
        )
        if ep.get("positions", True) and not recovery:
            arrays["positions"] = _positions_for(acts)
            arrays["headings"] = np.zeros((n,), dtype=np.float32)
        if recovery:
            arrays["train_mask"] = np.asarray(ep.get("train_mask", [True] * n), dtype=np.bool_)
        rel = f"episodes/ep_{ep['episode_id']}.npz"
        np.savez(root / rel, **arrays)
        recs.append(
            {
                "episode_id": ep["episode_id"],
                "trajectory_id": ep["episode_id"],
                "scene": ep["scene"],
                "instruction": f"Walk through {ep['scene']} and stop by the door.",
                "num_steps": n,
                "shard_relpath": rel,
            }
        )
    (root / "index.json").write_text(
        json.dumps({"schema": "r2rce_e2e_causal_shards_v1", "num_episodes": len(recs), "episodes": recs}, indent=2) + "\n",
        encoding="utf-8",
    )
    (root / "DONE.json").write_text("{}\n", encoding="utf-8")


# ============================================================================ 1. dataset targets


def test_remaining_path_targets_soft_stop_recovery_masking_and_move_labels(tmp_path: Path) -> None:
    main = tmp_path / "main"
    rec = tmp_path / "rec"
    _write_shard_dir(
        main,
        [
            {"episode_id": "A", "scene": "sceneX", "actions": EP_A},
            {"episode_id": "D", "scene": "sceneY", "actions": EP_D},
            {"episode_id": "NOPOS", "scene": "sceneX", "actions": EP_A, "positions": False},
            {"episode_id": "NOSTOP", "scene": "sceneY", "actions": [1, 1, 1, 2]},
        ],
    )
    _write_shard_dir(rec, [{"episode_id": "R", "scene": "sceneX", "actions": [1, 2, 1, 3], "train_mask": [1, 1, 0, 1]}], recovery=True)

    # Exact helper semantics
    rem, ok = compute_remaining_path_m(_positions_for(EP_A), np.asarray(EP_A))
    assert ok == 1.0 and np.allclose(rem, _expected_rem(EP_A), atol=1e-6) and rem[-1] == 0.0
    assert compute_remaining_path_m(None, np.asarray(EP_A))[1] == 0.0
    assert compute_remaining_path_m(_positions_for([1, 1, 2]), np.asarray([1, 1, 2]))[1] == 0.0  # no terminal STOP

    ds = R2RCETrajectoryDataset(shard_dir=main, history_frames=4, image_size=64, extra_shard_dirs=[rec], stop_radius_m=1.0)
    assert len(ds.sample_stop_flags) == len(ds) == len(ds.sample_actions) == len(ds.sample_is_recovery)
    n_soft_expected = 0
    for i in range(len(ds)):
        item = ds[i]
        ep = ds.episodes[ds.samples[i][0]]
        t = int(item["step_idx"])
        act = int(item["action_gt"])
        acts = {"A": EP_A, "D": EP_D, "NOPOS": EP_A, "NOSTOP": [1, 1, 1, 2], "R": [1, 2, 1, 3]}[str(ep["episode_id"])]
        assert act == acts[t], "action_gt (expert move label) must be unchanged"
        if ep["episode_id"] in ("A", "D"):
            exp = _expected_rem(acts)[t]
            assert abs(float(item["rem_dist_m"]) - exp) < 1e-5
            assert abs(float(item["rem_dist_gt"]) - math.log1p(exp)) < 1e-5
            assert float(item["rem_dist_valid"]) == 1.0
            soft = act == 0 or exp <= 1.0
            n_soft_expected += int(soft)
            assert float(item["stop_target"]) == (1.0 if soft else 0.0)
        else:
            # Missing positions / no terminal STOP / wall-recovery: masked, STOP only on the exact terminal label
            assert float(item["rem_dist_valid"]) == 0.0 and float(item["rem_dist_m"]) == 0.0
            n_soft_expected += int(act == 0)
            assert float(item["stop_target"]) == (1.0 if act == 0 else 0.0)
        assert ds.sample_stop_flags[i] == (float(item["stop_target"]) == 1.0)
        if bool(ep["_is_recovery"]):
            assert not ds.sample_stop_flags[i]
    # A: t1..t7 soft (7); D: t4..t9 soft (6); NOPOS: terminal only (1)
    assert n_soft_expected == sum(ds.sample_stop_flags) == 7 + 6 + 1
    # Soft frames keep their exact expert move labels (forward and both turns occur within 1 m)
    soft_moves = {ds.sample_actions[i] for i in range(len(ds)) if ds.sample_stop_flags[i] and ds.sample_actions[i] != 0}
    assert soft_moves == {1, 2, 3}
    # Recovery train_mask still honoured (masked t=2 dropped)
    assert sum(1 for i in range(len(ds)) if ds.sample_is_recovery[i]) == 3

    # v3 default: stop_target == exact terminal STOP; rem fields still exported for logging
    ds3 = R2RCETrajectoryDataset(shard_dir=main, history_frames=4, image_size=64)
    for i in range(len(ds3)):
        it = ds3[i]
        assert float(it["stop_target"]) == (1.0 if int(it["action_gt"]) == 0 else 0.0)

    # Collate carries the v4 fields; pre-v4 items (no fields) collate to masked zeros
    b = nav_collate_fn([ds[0], ds[1]])
    for k in ("rem_dist_gt", "rem_dist_m", "rem_dist_valid", "stop_target"):
        assert b[k].shape == (2,) and b[k].dtype == torch.float32
    legacy = {k: v for k, v in ds[0].items() if k not in ("rem_dist_gt", "rem_dist_m", "rem_dist_valid", "stop_target")}
    lb = nav_collate_fn([legacy])
    assert float(lb["rem_dist_valid"][0]) == 0.0 and float(lb["stop_target"][0]) == float(int(legacy["action_gt"]) == 0)
    syn = nav_collate_fn([SyntheticCausalNavDataset(num_samples=4, history_frames=4, image_size=64)[i] for i in range(4)])
    assert torch.equal(syn["stop_target"], (syn["action_gt"] == 0).float())

    # Balanced sampler: STOP bucket = ALL soft-STOP frames; quota 1,9,3,3 at 16 samples / rank-step
    sampler = BalancedQuotaStepSampler(
        sample_actions=ds.sample_actions,
        sample_is_recovery=ds.sample_is_recovery,
        quota=[1, 9, 3, 3],
        num_steps=40,
        step_samples_per_rank=16,
        sample_stop_flags=ds.sample_stop_flags,
        recovery_mix_frac=0.0,
    )
    flags = np.asarray(ds.sample_stop_flags)
    rec_arr = np.asarray(ds.sample_is_recovery)
    assert sorted(sampler.main_buckets[0].tolist()) == sorted(np.nonzero(flags & ~rec_arr)[0].tolist())
    for c in (1, 2, 3):
        assert not np.any(flags[sampler.main_buckets[c]]), "soft-STOP frames must leave the move buckets"
    idxs = list(iter(sampler))
    assert len(idxs) == 40 * 16
    drawn_soft = set()
    for blk in range(40):
        block = idxs[blk * 16 : (blk + 1) * 16]
        assert sum(int(flags[i]) for i in block) == 1
        drawn_soft.update(i for i in block if flags[i])
    assert len(drawn_soft) > 1 and any(ds.sample_actions[i] != 0 for i in drawn_soft)
    with pytest.raises(ValueError):
        BalancedQuotaStepSampler(
            sample_actions=[0, 1, 2, 3], sample_is_recovery=[False] * 4, quota=[1, 1, 1, 1], num_steps=1,
            step_samples_per_rank=4, sample_stop_flags=[False, False, False, False],
        )


def test_real_train_10pct_shards_soft_stop_counts_when_available() -> None:
    """On trinity-2-28 the rendered shards exist: count terminal vs <= 1 m soft STOP frames (receipt numbers)."""
    shard = Path("/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/shards_train_10pct_s0")
    if not (shard / "index.json").is_file():
        pytest.skip("rendered train_10pct_s0 shards not on this node")
    idx = json.loads((shard / "index.json").read_text(encoding="utf-8"))
    cal = {s.casefold() for s in CAL_SCENES}
    n_term = n_soft = n_frames = 0
    max_end_err = 0.0
    for ep in idx["episodes"]:
        if str(ep["scene"]).casefold() in cal:
            continue
        with np.load(shard / ep["shard_relpath"], allow_pickle=False) as z:
            acts, pos = z["actions"], z["positions"]
        rem, ok = compute_remaining_path_m(pos, acts)
        assert ok == 1.0 and abs(float(rem[-1])) == 0.0
        max_end_err = max(max_end_err, float(abs(rem[0] - np.linalg.norm(np.diff(pos.astype(np.float64), axis=0), axis=1).sum())))
        n_term += int((acts == 0).sum())
        n_soft += int(((acts == 0) | (rem <= 1.0)).sum())
        n_frames += len(acts)
    print(json.dumps({"train_episodes": n_term, "terminal_stop": n_term, "soft_stop_le_1m": n_soft, "frames": n_frames}))
    assert n_term == 998
    assert 4 * n_term <= n_soft <= 8 * n_term
    assert max_end_err < 1e-3


# ============================================================================ 2. v3 backward compatibility


def _tiny_cfg(**kw) -> NavPolicyConfig:
    base = dict(
        backbone_type="qwen35", arm_name="N0", init_ckpt="", tap_layers=DEFAULT_TAP_LAYERS, head_dim=64,
        head_num_heads=4, head_num_layers=2, image_size=64, history_frames=4, history_mode="hybrid_4g4r",
        proprio_mode="none", drop_prev_action=True, factorized_stop_head=True, subgoal_cond_move=True, tiny=True,
    )
    base.update(kw)
    return NavPolicyConfig(**base)


V4_KW = dict(
    stop_uses_polar_cond=False, use_rem_dist_head=True, rem_dist_weight=0.5, stop_label_smoothing=0.05, stop_radius_m=1.0
)


def _tiny_policy(seed: int, **kw) -> Qwen35NavPolicy:
    torch.manual_seed(seed)
    return Qwen35NavPolicy.from_backbone(cfg=_tiny_cfg(**kw), param_dtype=torch.float32, gradient_checkpointing=False)


def _batch(n: int = 4, seed: int = 0) -> Dict[str, object]:
    ds = SyntheticCausalNavDataset(num_samples=max(n, 4), history_frames=4, image_size=64, seed=seed)
    return nav_collate_fn([ds[i] for i in range(n)])


def _fwd(policy: nn.Module, b: Dict[str, object], **targets) -> Dict[str, object]:
    return policy(rgb_history=b["rgb_history"], frame_mask=b["frame_mask"], instructions=b["instructions"], proprio=b["proprio"], **targets)


def _heads(out: Dict[str, object]) -> Dict[str, Optional[torch.Tensor]]:
    return {
        k: (out[k].detach().float().clone() if isinstance(out.get(k), torch.Tensor) else None)
        for k in ("action_logits", "stop_logit", "move_logits", "aux_polar", "pred_rem_dist_log")
    }


def test_v3_bundle_without_new_keys_cold_loads_as_v3_and_head_init_is_unchanged(tmp_path: Path) -> None:
    cfg = NavPolicyConfig()
    assert (cfg.stop_uses_polar_cond, cfg.use_rem_dist_head, cfg.stop_label_smoothing, cfg.stop_radius_m) == (True, False, 0.0, 0.0)
    assert cfg.stop_decision_mode == "prob"

    pol = _tiny_policy(21)
    pol.eval()
    b = _batch()
    with torch.no_grad():
        ref = _heads(_fwd(pol, b))
    assert ref["pred_rem_dist_log"] is None
    bdir = tmp_path / "v3_bundle"
    save_nav_policy_bundle(pol, bdir)
    assert not (bdir / "policy_weights.safetensors.tmp").exists()
    cfg_p = bdir / "nav_policy_config.json"
    raw = json.loads(cfg_p.read_text(encoding="utf-8"))
    legacy = {k: v for k, v in raw.items() if k not in V4_CFG_KEYS}  # exactly what pre-v4 code wrote
    cfg_p.write_text(json.dumps(legacy, indent=2) + "\n", encoding="utf-8")
    rel, meta = load_nav_policy_bundle(bdir, device="cpu", param_dtype=torch.float32)
    rel.eval()
    for k in V4_CFG_KEYS:
        assert getattr(rel.cfg, k) == getattr(NavPolicyConfig(), k)
    assert rel.nav_head.rem_dist_head is None and rel.nav_head.stop_uses_polar_cond is True
    assert not any("rem_dist_head" in k for k in rel.state_dict())
    assert meta["verified_fp32_count"] == EXPECTED_DELTANET_FP32_COUNT
    with torch.no_grad():
        got = _heads(_fwd(rel, b))
    d = parity_max_abs_diffs(ref, got)
    assert d["logits_max_abs_diff"] == 0.0 and d["stop_max_abs_diff"] == 0.0 and d["move_max_abs_diff"] == 0.0
    assert d["polar_max_abs_diff"] == 0.0 and d["rem_dist_max_abs_diff"] is None

    # The v4 head is built LAST: every shared parameter gets the identical init under the same seed
    kw = dict(lm_hidden_size=32, tap_layers=(2, 3), d_model=32, num_heads=4, num_layers=1, factorized_stop_head=True, subgoal_cond_move=True)
    torch.manual_seed(5)
    h3 = NavActionHead(**kw)
    torch.manual_seed(5)
    h4 = NavActionHead(**kw, stop_uses_polar_cond=False, use_rem_dist_head=True)
    sd3, sd4 = h3.state_dict(), h4.state_dict()
    assert set(sd4) - set(sd3) == {k for k in sd4 if k.startswith("rem_dist_head.")} != set()
    assert all(torch.equal(sd3[k], sd4[k]) for k in sd3)


# ============================================================================ 3. v4 policy


def test_v4_forward_backward_decoupled_stop_cold_reload_parity_and_decisions(tmp_path: Path) -> None:
    pol = _tiny_policy(33, **V4_KW)
    assert pol.nav_head.rem_dist_head is not None and pol.nav_head.stop_uses_polar_cond is False
    b = _batch(4, seed=3)
    pol.train()
    out = _fwd(pol, b, action_gt=b["action_gt"], aux_polar_gt=b["aux_polar_gt"], polar_valid=b["polar_valid"],
               stop_target=b["stop_target"], rem_dist_gt=b["rem_dist_gt"], rem_dist_valid=b["rem_dist_valid"])
    assert out["pred_rem_dist_log"].shape == (4,) and torch.all(out["pred_rem_dist_m"] >= 0)
    assert torch.allclose(out["pred_rem_dist_m"], torch.expm1(out["pred_rem_dist_log"].clamp(min=0)))
    for k in ("loss", "action_loss", "polar_loss", "rem_dist_loss", "stop_loss", "move_loss"):
        assert torch.isfinite(out[k]).all(), k
    assert float(out["rem_dist_loss"].detach()) > 0.0
    out["loss"].backward()
    rem_g = max(float(p.grad.abs().max()) for p in pol.nav_head.rem_dist_head.parameters())
    assert rem_g > 0.0
    assert all(p.grad is not None for p in pol.nav_head.polar_cond_mlp.parameters()), "move head still reads h_dec"

    # Decoupling: d stop_logit / d polar_cond_mlp == 0 in v4, != 0 in v3
    def stop_grad_to_polar_cond(policy: Qwen35NavPolicy) -> float:
        policy.zero_grad(set_to_none=True)
        o = _fwd(policy, b)
        o["stop_logit"].sum().backward()
        gs = [p.grad for p in policy.nav_head.polar_cond_mlp.parameters()]
        return max(0.0 if g is None else float(g.abs().max()) for g in gs)

    assert stop_grad_to_polar_cond(pol) == 0.0
    assert stop_grad_to_polar_cond(_tiny_policy(33)) > 0.0

    # Soft targets only switch on with stop_radius_m > 0: same v3 loss when radius 0 even if stop_target is passed
    p3 = _tiny_policy(34)
    p3.eval()
    fake_tgt = torch.ones(4)
    with torch.no_grad():
        l_a = _fwd(p3, b, action_gt=b["action_gt"], stop_target=fake_tgt)["loss"]
        l_b = _fwd(p3, b, action_gt=b["action_gt"])["loss"]
    assert float(l_a) == float(l_b)

    # Cold-reload parity: stop_logit, move_logits, aux_polar, pred_rem_dist_log all exactly 0.0
    pol.eval()
    with torch.no_grad():
        ref = _heads(_fwd(pol, b))
    bdir = tmp_path / "v4_bundle"
    save_nav_policy_bundle(pol, bdir)
    saved_cfg = json.loads((bdir / "nav_policy_config.json").read_text(encoding="utf-8"))
    assert {k: saved_cfg[k] for k in V4_KW} == V4_KW
    rel, meta = load_nav_policy_bundle(bdir, device="cpu", param_dtype=torch.float32)
    rel.eval()
    with torch.no_grad():
        got = _heads(_fwd(rel, b))
    d = parity_max_abs_diffs(ref, got)
    assert meta["verified_fp32_count"] == EXPECTED_DELTANET_FP32_COUNT
    for name in ("logits_max_abs_diff", "stop_max_abs_diff", "move_max_abs_diff", "polar_max_abs_diff", "rem_dist_max_abs_diff"):
        assert d[name] == 0.0, (name, d)

    # Closed-loop step: pred_rem_dist_m returned; rem_dist / suppressed decisions
    rgb = np.random.default_rng(0).integers(0, 256, size=(64, 64, 3), dtype=np.uint8)
    prop = np.zeros((PROPRIO_DIM,), dtype=np.float32)
    o = rel.act_step_cached(rgb, "walk to the door", prop, {})
    assert isinstance(o["pred_rem_dist_m"], float) and o["pred_rem_dist_m"] >= 0.0
    rel.cfg.stop_decision_mode, rel.cfg.stop_rem_dist_m = "rem_dist", 1e9
    assert rel.act_step_cached(rgb, "walk to the door", prop, {})["action_id"] == 0
    rel.cfg.stop_threshold = float("inf")
    assert rel.act_step_cached(rgb, "walk to the door", prop, {})["action_id"] != 0


def test_label_smoothing_bounds_stop_logit_and_decision_rules() -> None:
    eps = 0.05
    z = torch.tensor([10.0], requires_grad=True)
    smoothed_stop_bce(z, torch.ones(1), eps).backward()
    assert float(z.grad) > 0.0  # smoothed target pushes a saturated positive logit back down
    z2 = torch.tensor([-10.0], requires_grad=True)
    smoothed_stop_bce(z2, torch.zeros(1), eps).backward()
    assert float(z2.grad) < 0.0  # ... and a saturated negative logit back up
    for e, expect_bounded in ((eps, True), (0.0, False)):
        w = torch.zeros(1, requires_grad=True)
        opt = torch.optim.SGD([w], lr=1.0)
        for _ in range(3000):
            opt.zero_grad()
            smoothed_stop_bce(w, torch.ones(1), e).backward()
            opt.step()
        if expect_bounded:
            assert abs(float(w) - math.log((1 - eps) / eps)) < 0.05
        else:
            assert float(w) > 6.0

    assert decide_stop(0.6, None, "prob", 0.5, 1.0) and not decide_stop(0.4, None, "prob", 0.5, 1.0)
    assert decide_stop(0.0, 0.8, "rem_dist", 0.5, 1.0) and not decide_stop(0.99, 1.2, "rem_dist", 0.5, 1.0)
    assert decide_stop(0.6, 5.0, "prob_or_rem_dist", 0.5, 1.0) and decide_stop(0.1, 0.5, "prob_or_rem_dist", 0.5, 1.0)
    assert not decide_stop(1.0, 0.0, "prob_or_rem_dist", float("inf"), 1.0)
    with pytest.raises(ValueError):
        decide_stop(0.5, None, "rem_dist", 0.5, 1.0)
    with pytest.raises(ValueError):
        validate_stop_decision_config(NavPolicyConfig(stop_decision_mode="rem_dist"))
    with pytest.raises(ValueError):
        validate_stop_decision_config(NavPolicyConfig(stop_label_smoothing=0.5))


# ============================================================================ 4. Spatial-V2 bridge


def test_spatial_v2_bridge_v4_rem_dist_head_loss_export_and_exact_cold_reload(tmp_path: Path) -> None:
    from spatial_v2.train_stage2 import export_consolidated_bundle
    from spatial_v2_nav_bridge import (
        REM_DIST_HEAD_PREFIX,
        SpatialV2NavConfig,
        SpatialV2NavPolicy,
        safetensors_tensor_names,
    )
    from test_nav_s2_bridge import _build_qa_sealed_tiny_s2

    sealed = tmp_path / "qa_sealed"
    export_consolidated_bundle(sealed, _build_qa_sealed_tiny_s2(seed=401), is_dist=False, sharding="none", rank=0)

    # v3 defaults from a pre-v4 bridge config / no flags
    c3 = SpatialV2NavConfig()
    assert (c3.use_rem_dist_head, c3.stop_radius_m, c3.stop_label_smoothing, c3.stop_uses_polar_cond) == (False, 0.0, 0.0, False)
    torch.manual_seed(401)
    p3, _ = SpatialV2NavPolicy.from_sealed_bundle(
        sealed, cfg=SpatialV2NavConfig(image_size=64, history_frames=4, tiny=True), device="cpu", param_dtype=torch.float32
    )
    assert not any(k.startswith(REM_DIST_HEAD_PREFIX) for k in p3.s2.state_dict())
    b = _batch(4, seed=9)
    p3.train()
    o3 = _fwd(p3, b, action_gt=b["action_gt"], stop_target=torch.ones(4), rem_dist_gt=b["rem_dist_gt"])
    assert o3["pred_rem_dist_log"] is None and float(o3["rem_dist_loss"]) == 0.0
    nll = torch.nn.functional.nll_loss(o3["nav_logits"], b["action_gt"])
    assert torch.allclose(o3["action_loss"], nll), "v3 bridge keeps the exact factorized NLL"
    with pytest.raises(ValueError):
        SpatialV2NavPolicy.from_sealed_bundle(
            sealed, cfg=SpatialV2NavConfig(image_size=64, history_frames=4, tiny=True, stop_uses_polar_cond=True),
            device="cpu", param_dtype=torch.float32,
        )

    cfg4 = SpatialV2NavConfig(image_size=64, history_frames=4, tiny=True, use_rem_dist_head=True, rem_dist_weight=0.5,
                              stop_label_smoothing=0.05, stop_radius_m=1.0)
    torch.manual_seed(402)
    pol, _ = SpatialV2NavPolicy.from_sealed_bundle(sealed, cfg=cfg4, device="cpu", param_dtype=torch.float32)
    pol.set_trainable_scope("full")
    assert any(k.startswith(REM_DIST_HEAD_PREFIX) for k in pol.s2.state_dict())
    head_group = [g for g in pol.build_optimizer_param_groups() if any(p is pol.nav_head.rem_dist_head[0].weight for p in g["params"])]
    assert len(head_group) == 1 and abs(float(head_group[0]["lr"]) - 2e-4) < 1e-12
    pol.train()
    tgt = b["stop_target"].clone()
    tgt[1] = 1.0  # a soft-STOP frame whose expert label is a move
    out = _fwd(pol, b, action_gt=b["action_gt"], aux_polar_gt=b["aux_polar_gt"], polar_valid=b["polar_valid"],
               stop_target=tgt, rem_dist_gt=b["rem_dist_gt"], rem_dist_valid=b["rem_dist_valid"])
    assert out["pred_rem_dist_log"].shape == (4,)
    for k in ("loss", "stop_loss", "move_loss", "rem_dist_loss"):
        assert torch.isfinite(out[k]).all() and float(out[k]) > 0.0, k
    eps = 0.05
    exp_stop = torch.nn.functional.binary_cross_entropy_with_logits(out["stop_logit"], tgt * (1 - 2 * eps) + eps)
    assert torch.allclose(out["stop_loss"], exp_stop)
    out["loss"].backward()
    assert max(float(p.grad.abs().max()) for p in pol.nav_head.rem_dist_head.parameters()) > 0.0
    assert float(pol.nav_head.stop_head.weight.grad.abs().max()) > 0.0

    pol.eval()
    with torch.no_grad():
        ref = _heads(_fwd(pol, b))
    bdir = tmp_path / "s2_v4_bundle"
    pol.export_consolidated_bundle(bdir, is_dist=False, sharding="none", rank=0)
    assert any(n.startswith(REM_DIST_HEAD_PREFIX) for n in safetensors_tensor_names(bdir / "model_consolidated.safetensors"))
    bcfg = json.loads((bdir / "nav_bridge_config.json").read_text(encoding="utf-8"))
    assert bcfg["use_rem_dist_head"] is True and bcfg["stop_radius_m"] == 1.0 and bcfg["stop_label_smoothing"] == 0.05
    assert bcfg["stop_uses_polar_cond"] is False and bcfg["da3_metric_exported"] is False
    mcfg = json.loads((bdir / "model_config.json").read_text(encoding="utf-8"))
    assert mcfg["da3_metric_exported"] is False
    rel, meta = SpatialV2NavPolicy.load_bundle(bdir, device="cpu", param_dtype=torch.float32, allow_untrained_nav_head=True)
    assert meta["verified_fp32_count"] == 72 and rel.cfg.use_rem_dist_head is True
    rel.verify_fp32_deltanet(expected_count=72)
    rel.eval()
    with torch.no_grad():
        got = _heads(_fwd(rel, b))
    d = parity_max_abs_diffs(ref, got)
    for name in ("logits_max_abs_diff", "stop_max_abs_diff", "move_max_abs_diff", "polar_max_abs_diff", "rem_dist_max_abs_diff"):
        assert d[name] == 0.0, (name, d)
    step = rel.act_step_cached(np.zeros((64, 64, 3), dtype=np.uint8) + 90, "go to the sofa", np.zeros(PROPRIO_DIM, np.float32), {})
    assert step["pred_rem_dist_m"] is not None and step["pred_rem_dist_m"] >= 0.0

    # A bridge config that disagrees with the weights fails closed
    bcfg["use_rem_dist_head"] = False
    (bdir / "nav_bridge_config.json").write_text(json.dumps(bcfg, indent=2) + "\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="rem_dist_head"):
        SpatialV2NavPolicy.load_bundle(bdir, device="cpu", param_dtype=torch.float32, allow_untrained_nav_head=True)


# ============================================================================ 5. open-loop validation metrics


def test_auroc_composite_metrics_and_padded_single_rank_validation() -> None:
    rng = np.random.default_rng(0)
    sc = np.round(rng.random(200), 1)  # many ties
    lb = rng.random(200) < 0.3
    pos, neg = sc[lb], sc[~lb]
    brute = float(np.mean([(1.0 if p > q else 0.5 if p == q else 0.0) for p in pos for q in neg]))
    assert abs(binary_auroc(sc, lb) - brute) < 1e-12
    assert binary_auroc([0.1, 0.2], [True, True]) is None

    m = compute_open_loop_val_metrics(
        stop_prob=[0.9, 0.6, 0.2, 0.1, 0.05],
        move_pred=[1, 1, 2, 1, 3],
        pred_rem_dist_m=[0.0, 0.5, 2.0, 3.0, 6.0],
        action_gt=[0, 1, 2, 3, 3],
        rem_dist_m=[0.0, 0.75, 1.5, 2.5, 4.0],
        rem_dist_valid=[1, 1, 1, 1, 1],
    )
    assert m["val_terminal_stop_auroc"] == 1.0 and m["val_near1m_stop_auroc"] == 1.0
    assert m["val_move3_acc"] == 0.75  # non-STOP frames: preds (1, 2, 1, 3) vs gt (1, 2, 3, 3)
    assert abs(m["val_rem_dist_mae_m"] - (0 + 0.25 + 0.5 + 0.5 + 2.0) / 5) < 1e-12
    exp = 0.5 * 1.0 + 0.3 * 0.75 + 0.2 * max(0.0, 1.0 - m["val_rem_dist_mae_m"] / 5.0)
    assert abs(m["val_composite_score"] - exp) < 1e-12
    m2 = compute_open_loop_val_metrics([0.9, 0.1], [1, 2], None, [0, 2], [0.0, 2.0], [1, 1])
    assert m2["val_rem_dist_mae_m"] is None and abs(m2["val_composite_score"] - (0.6 * 1.0 + 0.4 * 1.0)) < 1e-12
    assert select_val_indices(10, 0) == list(range(10))
    assert select_val_indices(100, 7, seed=0) == select_val_indices(100, 7, seed=0) and len(select_val_indices(100, 7)) == 7

    class _DS:
        def __getitem__(self, i: int) -> Dict[str, object]:
            it = SyntheticCausalNavDataset(num_samples=8, history_frames=4, image_size=64)[i % 8]
            it["action_gt"] = torch.tensor(i % 4)
            it["rem_dist_m"] = torch.tensor(float(i) * 0.3)
            return it

    class _Pol(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0
            self.lin = nn.Linear(1, 1)

        def forward(self, rgb_history, frame_mask, instructions, proprio):  # noqa: ANN001
            self.calls += 1
            n = rgb_history.shape[0]
            return {
                "stop_logit": torch.linspace(3.0, -3.0, n),
                "move_logits": torch.zeros(n, 3),
                "pred_rem_dist_m": torch.full((n,), 0.5),
                "action_logits": torch.zeros(n, 4),
            }

    pol = _Pol()
    pol.train()
    res = run_open_loop_validation(pol, _DS(), list(range(7)), batch_size=3, rank=0, world_size=1, device=torch.device("cpu"))
    assert pol.calls == 3 and pol.training is True
    assert res is not None and res["val_num_samples"] == 7  # padding rows never counted


# ============================================================================ 6/7. FSDP2 2-rank CLI with in-loop validation


def _v4_cli_shards(root: Path) -> Path:
    eps = []
    for sc in ("trainS1", "trainS2", "trainS3"):
        eps.append({"episode_id": f"{sc}_a", "scene": sc, "actions": EP_A})
        eps.append({"episode_id": f"{sc}_d", "scene": sc, "actions": EP_D})
    eps.append({"episode_id": "cal_a", "scene": "calScene", "actions": EP_A})
    eps.append({"episode_id": "cal_d", "scene": "calScene", "actions": EP_D})
    _write_shard_dir(root, eps, image_size=64)
    return root


def _run_cli(cmd: List[str]) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["CUDA_VISIBLE_DEVICES"] = ""
    env["PYTHONPATH"] = f"{WORK_DIR}:{WORK_DIR.parent}:{env.get('PYTHONPATH', '')}"
    return subprocess.run(cmd, env=env, capture_output=True, text=True, check=False, timeout=3000)


def _check_v4_run(out_dir: Path, n_val: int, weights_name: str) -> dict:
    assert (out_dir / "TRAIN_COMPLETE").is_file()
    summary = json.loads((out_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert summary["world_size"] == 2 and summary["sharding"] == "fsdp2"
    assert summary["val_every"] == 1 and summary["val_samples"] == n_val
    hist = summary["val_history"]
    assert [h["step"] for h in hist] == [1, 2]
    for h in hist:
        assert h["val_num_samples"] == n_val and h["val_num_terminal_stop"] == 2
        for k in ("val_terminal_stop_auroc", "val_near1m_stop_auroc", "val_rem_dist_mae_m", "val_move3_acc", "val_composite_score"):
            assert h[k] is not None and math.isfinite(float(h[k])), k
    assert summary["best_val_step"] in (1, 2) and summary["best_val_metrics"]["val_composite_score"] == max(
        h["val_composite_score"] for h in hist
    )
    best = out_dir / "best_bundle"
    assert (best / weights_name).is_file() and not (best / (weights_name + ".tmp")).exists()
    bv = json.loads((best / "best_val.json").read_text(encoding="utf-8"))
    assert bv["best_val_step"] == summary["best_val_step"] and not (best / "best_val.json.tmp").exists()
    vals = [json.loads(ln) for ln in (out_dir / "metrics.jsonl").read_text().splitlines() if '"event": "val"' in ln]
    assert len(vals) == 2
    assert summary["balanced_quota"]["stop_bucket"] == "soft_stop_target"
    assert summary["nav_recipe_v4"]["use_rem_dist_head"] is True and summary["nav_recipe_v4"]["stop_radius_m"] == 1.0
    assert summary["excluded_scenes"] == ["calScene"]
    return summary


def test_train_cli_qwen35_fsdp2_2rank_v4_heldout_validation_best_bundle_and_parity(tmp_path: Path) -> None:
    shards = _v4_cli_shards(tmp_path / "shards")
    out_dir = tmp_path / "train_out"
    cmd = [
        sys.executable, "-m", "torch.distributed.run", "--nproc_per_node=2", f"--master_port={_find_free_port()}",
        str(WORK_DIR / "train_nav_vla.py"), "--arm", "N0", "--backbone-type", "qwen35", "--sharding", "fsdp2",
        "--shard-dir", str(shards), "--split-manifest", str(G4_MANIFEST), "--exclude-scenes", "calScene",
        "--out-dir", str(out_dir), "--trainable-scope", "full", "--factorized-stop-head", "--subgoal-cond-move",
        "--drop-prev-action", "--proprio-mode", "none", "--balanced-batch-quota", "1,1,1,1", "--history-mode", "hybrid_4g4r",
        "--steps", "2", "--batch-size", "2", "--grad-accum", "2", "--history-frames", "4", "--image-size", "64",
        "--head-dim", "64", "--head-num-heads", "4", "--num-workers", "0", "--verify-cold-reload", "--tiny",
        "--stop-radius-m", "1.0", "--no-stop-uses-polar-cond", "--use-rem-dist-head", "--rem-dist-weight", "0.5",
        "--stop-label-smoothing", "0.05", "--val-every", "1",
    ]
    res = _run_cli(cmd)
    assert res.returncode == 0, f"rc={res.returncode}\nSTDOUT:\n{res.stdout[-3000:]}\nSTDERR:\n{res.stderr[-3000:]}"
    summary = _check_v4_run(out_dir, n_val=len(EP_A) + len(EP_D), weights_name="policy_weights.safetensors")
    r = summary["cold_reload_receipt"]
    assert r["passed"] is True and r["verified_fp32_count"] == EXPECTED_DELTANET_FP32_COUNT
    for k in ("logits_max_abs_diff", "polar_max_abs_diff", "stop_max_abs_diff", "move_max_abs_diff", "rem_dist_max_abs_diff"):
        assert r[k] == 0.0, (k, r)
    for bundle in ("final_bundle", "best_bundle"):
        c = json.loads((out_dir / bundle / "nav_policy_config.json").read_text(encoding="utf-8"))
        assert c["stop_uses_polar_cond"] is False and c["use_rem_dist_head"] is True and c["stop_radius_m"] == 1.0
        assert c["stop_label_smoothing"] == 0.05
        dm = json.loads((out_dir / bundle / "dtype_manifest.json").read_text(encoding="utf-8"))
        assert dm["gated_deltanet_fp32_count"] == EXPECTED_DELTANET_FP32_COUNT
    best, _ = load_nav_policy_bundle(out_dir / "best_bundle", device="cpu", param_dtype=torch.float32)
    assert best.nav_head.rem_dist_head is not None


def test_train_cli_spatial_v2_fsdp2_2rank_v4_heldout_validation_and_parity(tmp_path: Path) -> None:
    from spatial_v2.train_stage2 import export_consolidated_bundle
    from test_nav_s2_bridge import _build_qa_sealed_tiny_s2

    shards = _v4_cli_shards(tmp_path / "shards")
    sealed = tmp_path / "qa_sealed"
    export_consolidated_bundle(sealed, _build_qa_sealed_tiny_s2(seed=761), is_dist=False, sharding="none", rank=0)
    out_dir = tmp_path / "train_out"
    cmd = [
        sys.executable, "-m", "torch.distributed.run", "--nproc_per_node=2", f"--master_port={_find_free_port()}",
        str(WORK_DIR / "train_nav_vla.py"), "--arm", "V2", "--backbone-type", "spatial_v2", "--spatial-v2-bundle", str(sealed),
        "--sharding", "fsdp2", "--trainable-scope", "full", "--freeze-qwen-vision", "--gradient-checkpointing",
        "--shard-dir", str(shards), "--split-manifest", str(G4_MANIFEST), "--exclude-scenes", "calScene",
        "--out-dir", str(out_dir), "--steps", "2", "--batch-size", "2", "--grad-accum", "2", "--history-frames", "8",
        "--history-mode", "hybrid_4g4r", "--image-size", "64", "--balanced-batch-quota", "1,1,1,1", "--proprio-mode", "none",
        "--drop-prev-action", "--action-exit-layer", "24", "--num-workers", "0", "--verify-cold-reload", "--tiny",
        "--stop-radius-m", "1.0", "--use-rem-dist-head", "--rem-dist-weight", "0.5", "--stop-label-smoothing", "0.05",
        "--val-every", "1",
    ]
    res = _run_cli(cmd)
    assert res.returncode == 0, f"rc={res.returncode}\nSTDOUT:\n{res.stdout[-3000:]}\nSTDERR:\n{res.stderr[-3000:]}"
    summary = _check_v4_run(out_dir, n_val=len(EP_A) + len(EP_D), weights_name="model_consolidated.safetensors")
    r = summary["cold_reload_receipt"]
    assert r["passed"] is True and r["verified_fp32_count"] == 72 and r["da3_metric_exported"] is False
    for k in ("logits_max_abs_diff", "stop_max_abs_diff", "polar_max_abs_diff", "move_max_abs_diff", "rem_dist_max_abs_diff"):
        assert r[k] is not None and r[k] < 1e-5, (k, r)
    for bundle in ("final_bundle", "best_bundle"):
        bc = json.loads((out_dir / bundle / "nav_bridge_config.json").read_text(encoding="utf-8"))
        assert bc["use_rem_dist_head"] is True and bc["stop_uses_polar_cond"] is False and bc["da3_metric_exported"] is False
        mc = json.loads((out_dir / bundle / "model_config.json").read_text(encoding="utf-8"))
        assert mc["da3_metric_exported"] is False


# ============================================================================ 8. manifests


def test_train_cal_dev_manifest_84_episodes_5_scenes_disjoint_and_g4_frozen() -> None:
    g4_bytes = G4_MANIFEST.read_bytes()
    assert hashlib.sha256(g4_bytes).hexdigest() == G4_SHA256
    assert (WORK_DIR / "manifests" / "r2rce_g4_split_manifest.json.sha256").read_text().split()[0] == G4_SHA256
    cal_bytes = CAL_MANIFEST.read_bytes()
    assert (WORK_DIR / "manifests" / "r2rce_train_cal_dev_manifest.json.sha256").read_text().split()[0] == hashlib.sha256(cal_bytes).hexdigest()
    g4 = json.loads(g4_bytes)
    cal = json.loads(cal_bytes)
    sp = cal["splits"]["train_cal_dev"]
    assert sp["raw_split"] == "train" and sp["role"] == "TRAIN_CAL_DEV_CALIBRATION_ONLY"
    assert sp["episodes"] == len(sp["episode_ids"]) == 84 and sp["scenes"] == 5 and sp["scene_ids"] == CAL_SCENES
    assert sp["ordered_id_sha256"] == evm.ordered_id_sha256(sp["episode_ids"])
    assert cal["sources"]["g4_split_manifest_sha256"] == G4_SHA256
    parent = [str(x) for x in g4["splits"]["train_10pct_s0"]["episode_ids"]]
    pos = [parent.index(e) for e in sp["episode_ids"]]
    assert pos == sorted(pos), "train_10pct_s0 order must be preserved"
    train_scenes = set(g4["splits"]["train_10pct_s0"]["scene_ids"]) - set(CAL_SCENES)
    assert len(train_scenes) == 56 and not (set(CAL_SCENES) & train_scenes)
    assert not (set(CAL_SCENES) & set(g4["splits"]["val_unseen_600_s0"]["scene_ids"]))
    for key in ("val_unseen_full", "rand100", "test"):
        assert not (set(CAL_SCENES) & set(g4["splits"][key]["scene_ids"]))
    assert cal["disjointness_audit"]["all_checks_passed"] is True
    assert evm.resolve_raw_split(cal, "train_cal_dev") == "train"
    assert evm.resolve_raw_split(g4, "val_unseen_600_s0") == "val_unseen"
    assert evm.resolve_raw_split(g4, "train_10pct_s0") == "train"

    # Deterministic rebuild from the raw R2R-CE train episodes (trinity-2-28 only)
    import build_train_cal_dev_manifest as btm

    if not btm.DEFAULT_R2R_TRAIN.is_file():
        pytest.skip("R2R-CE train.json.gz not on this node")
    r2r = btm.DEFAULT_R2R_TRAIN.read_bytes()
    shard_idx = Path("/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/shards_train_10pct_s0/index.json")
    steps = None
    if shard_idx.is_file():
        steps = {str(e["episode_id"]): int(e["num_steps"]) for e in json.loads(shard_idx.read_text())["episodes"]}
    rebuilt = btm.build_manifest(g4_bytes, btm.load_episode_scenes(btm.DEFAULT_R2R_TRAIN), btm.sha256_bytes(r2r), steps)
    if steps is not None:
        assert (json.dumps(rebuilt, indent=2, sort_keys=True) + "\n").encode() == cal_bytes
        assert rebuilt["splits"]["train_cal_dev"]["gt_frames"] == 4840
    assert rebuilt["splits"]["train_cal_dev"]["episode_ids"] == sp["episode_ids"]


# ============================================================================ 9. trace-stop-curve


def _navrun_outcome(trace: List[list], shortest: float, final_ne: float, tau: float, col: int, le: bool):
    """Independent re-implementation of navrun.metrics SR/SPL for the first-crossing stop."""
    for row in trace:
        v = row[col]
        if v is not None and ((v <= tau) if le else (v >= tau)):
            ne, tl = row[3], row[4]
            sr = float(ne < 3.0)
            spl = (shortest / max(shortest, tl) if shortest > 0 else float(tl == 0)) if sr else 0.0
            return sr, spl, ne
    return 0.0, 0.0, final_ne


def test_offline_stop_curve_is_exact_and_refused_on_val_unseen(tmp_path: Path) -> None:
    rng = np.random.default_rng(4)
    rows = []
    for e in range(12):
        n = int(rng.integers(5, 30))
        d = np.abs(np.cumsum(rng.normal(-0.3, 0.6, n))) + rng.random() * 4
        tl = np.concatenate([[0.0], np.cumsum(rng.random(n - 1) * 0.25)])
        trace = [[i, float(rng.random() ** 3), float(abs(d[i] + rng.normal(0, 0.5))), float(d[i]), float(tl[i])] for i in range(n)]
        rows.append({"stop_trace": trace, "stop_trace_shortest_m": float(d[0] + 1.0), "shortest_m": round(float(d[0] + 1.0), 4), "NE": float(d[-1])})
    curve = evm.compute_stop_calibration_curve(rows)
    for col, key, le in ((1, "stop_prob", False), (2, "pred_rem_dist_m", True)):
        for ent in curve[key]:
            outs = [_navrun_outcome(r["stop_trace"], r["stop_trace_shortest_m"], r["NE"], ent["tau"], col, le) for r in rows]
            assert abs(ent["SR"] - np.mean([o[0] for o in outs])) < 1e-12
            assert abs(ent["SPL"] - np.mean([o[1] for o in outs])) < 1e-12
            assert abs(ent["NE"] - np.mean([o[2] for o in outs])) < 1e-12
    assert min(evm.STOP_PROB_TAU_GRID) == pytest.approx(1e-4) and max(evm.STOP_PROB_TAU_GRID) == pytest.approx(0.95)
    assert min(evm.REM_DIST_TAU_GRID_M) == 0.25 and max(evm.REM_DIST_TAU_GRID_M) == 3.0
    assert curve["best_stop_prob_by_SR"]["SR"] == max(e["SR"] for e in curve["stop_prob"])

    g4 = json.loads(G4_MANIFEST.read_bytes())
    cal = json.loads(CAL_MANIFEST.read_bytes())
    evm.assert_trace_allowed(cal, "train_cal_dev")
    for key in ("val_unseen_600_s0", "rand100", "val_unseen_full", "train_10pct_s0"):
        with pytest.raises(ValueError, match="only allowed"):
            evm.assert_trace_allowed(g4, key)
    # A forged role on an evaluation split key is still refused
    forged = {"splits": {"val_unseen_600_s0": {"role": "TRAIN_CAL_DEV_CALIBRATION_ONLY"}}}
    with pytest.raises(ValueError):
        evm.assert_trace_allowed(forged, "val_unseen_600_s0")
    with pytest.raises(ValueError, match="only allowed"):
        evm.evaluate_closed_loop(bundle_dir="", out_dir=tmp_path / "o", split_key="val_unseen_600_s0",
                                 split_manifest_path=G4_MANIFEST, tiny=True, trace_stop_curve=True)
    with pytest.raises(ValueError, match="only allowed"):
        evm.merge_worker_outputs(tmp_path / "o", 1, "val_unseen_600_s0", G4_MANIFEST, trace_stop_curve=True)
    assert not (tmp_path / "o").exists(), "refusal must happen before any output is written"


# Reuse the fake navrun / Habitat / policy-worker harness of the Orchard eval tests.
from test_nav_eval_orchard import (  # noqa: E402
    EVAL_PY,
    _launcher_sandbox,
    _run_eval,
    _run_launcher,
    _rows,
    fake,  # noqa: F401  (pytest fixture)
)


def _calib_manifest(fake: Dict[str, Path], role: str = "TRAIN_CAL_DEV_CALIBRATION_ONLY") -> Path:
    src = json.loads(fake["manifest"].read_text())["splits"]["val_unseen_600_s0"]
    ids = src["episode_ids"]
    m = {"splits": {"train_cal_dev": {"raw_split": "val_unseen", "role": role, "episode_ids": ids,
                                     "ordered_id_sha256": evm.ordered_id_sha256(ids)}}}
    p = fake["tmp"] / f"calib_{role}.json"
    p.write_text(json.dumps(m), encoding="utf-8")
    return p


def test_trace_stop_curve_fake_habitat_reproduces_real_threshold_run_exactly(fake: Dict[str, Path]) -> None:  # noqa: F811
    man = _calib_manifest(fake)
    common = ["--split-key", "train_cal_dev", "--split-manifest", str(man)]
    trace_out = fake["tmp"] / "trace"
    real_out = fake["tmp"] / "real"
    for w in range(2):
        _run_eval(fake, trace_out, *common, "--worker-idx", str(w), "--num-workers", "2", "--trace-stop-curve")
        _run_eval(fake, real_out, *common, "--worker-idx", str(w), "--num-workers", "2", "--stop-threshold", "0.5")
    _run_eval(fake, trace_out, *common, "--merge-only", "--num-workers", "2", "--trace-stop-curve")
    _run_eval(fake, real_out, *common, "--merge-only", "--num-workers", "2")
    ts = json.loads((trace_out / "summary.json").read_text())
    rs = json.loads((real_out / "summary.json").read_text())
    assert ts["trace_stop_curve"] is True and ts["raw_split"] == "val_unseen" and ts["split_role"] == "TRAIN_CAL_DEV_CALIBRATION_ONLY"
    assert rs["stop_threshold_override"] == 0.5 and "stop_calibration_curve" not in rs
    trows = _rows(trace_out / "episodes.jsonl")
    assert all(not r["stopped"] and r["stop_trace_fields"] == list(evm.STOP_TRACE_FIELDS) for r in trows)
    assert all(len(r["stop_trace"]) == r["steps"] for r in trows)
    # The fake policy emits p_stop ~0.71 exactly at its STOP steps (else ~0.09): tau = 0.5 must reproduce the real run
    ent = next(e for e in ts["stop_calibration_curve"]["stop_prob"] if abs(e["tau"] - 0.5) < 1e-9)
    assert rs["metrics"]["stop_rate"] == 1.0 and ent["stop_rate"] == 1.0
    assert abs(ent["SR"] - rs["metrics"]["SR"]) < 1e-12
    assert abs(ent["SPL"] - rs["metrics"]["SPL"]) < 1e-9
    assert abs(ent["NE"] - rs["metrics"]["NE"]) < 1e-9
    meta = json.loads((trace_out / "eval_meta.json").read_text())
    assert meta["trace_stop_curve"] is True
    # Worker argv carried the suppression flag; merging traced shards without the role is refused
    assert "--suppress-stop" in fake["log"].read_text()
    bad = _calib_manifest(fake, role="G4_DECISIVE_CLOSED_LOOP_EVAL")
    r = _run_eval(fake, fake["tmp"] / "bad", "--split-key", "train_cal_dev", "--split-manifest", str(bad),
                  "--trace-stop-curve", check=False)
    assert r.returncode != 0 and "only allowed" in r.stderr


def test_eval_launcher_train_cal_dev_trace_and_refusal_on_val_unseen(fake: Dict[str, Path]) -> None:  # noqa: F811
    sb = _launcher_sandbox(fake)
    r = _run_launcher(sb, TRACE_STOP_CURVE="1", SPLIT="val_unseen_600_s0")
    assert r.returncode == 2 and "TRACE_STOP_CURVE=1 is only allowed with SPLIT=train_cal_dev" in r.stderr
    r = _run_launcher(sb, STOP_DECISION_MODE="bogus")
    assert r.returncode == 2
    man = _calib_manifest(fake)
    r = _run_launcher(
        sb, SPLIT="train_cal_dev", SPLIT_MANIFEST=str(man), TRACE_STOP_CURVE="1", EVAL_WORKERS="2",
        GCS_EVAL_ASSETS_TAR="r2rce_val_unseen_eval_assets.tar.zst", STOP_REM_DIST_M="0.75",
    )
    assert r.returncode == 0, f"rc={r.returncode}\nSTDOUT:\n{r.stdout[-4000:]}\nSTDERR:\n{r.stderr[-4000:]}"
    assert "Staging eval assets gs://bkt/nav_e2e_vla/eval_assets/r2rce_val_unseen_eval_assets.tar.zst" in r.stdout
    dst = sb["gcs"] / "bkt" / "nav_e2e_vla" / "eval"  # type: ignore[operator]
    runs = [p for p in dst.iterdir() if "_train_cal_dev_trace_" in p.name]
    assert len(runs) == 1
    s = json.loads((runs[0] / "summary.json").read_text())
    assert s["trace_stop_curve"] is True and s["stop_rem_dist_m_override"] == 0.75
    assert len(s["stop_calibration_curve"]["stop_prob"]) == len(evm.STOP_PROB_TAU_GRID)
    hab = (sb["tmp"] / "hab_argv.log").read_text()  # type: ignore[operator]
    assert "--trace-stop-curve" in hab and "--stop-rem-dist-m 0.75" in hab
    assert hab.count("--merge-only") == 1 and "--merge-only --num-workers 2" in hab


# ============================================================================ 10. training launchers


FAKE_DF = """#!/usr/bin/env bash
echo "Filesystem 1G-blocks Used Available Use% Mounted on"
echo "fake 2000G 1G 1999G 1% /tmp"
"""
FAKE_PY = """#!/usr/bin/env bash
echo "PYARGV $*" >> "${FAKE_PY_LOG}"
exit 0
"""


def _launcher_dry_run(tmp: Path, script: str, extra_env: Dict[str, str], args: Sequence[str] = ()) -> tuple:
    fakebin = tmp / "fakebin"
    fakebin.mkdir(parents=True, exist_ok=True)
    for name, src in (("df", FAKE_DF), ("python", FAKE_PY), ("torchrun", FAKE_PY), ("nvidia-smi", "#!/usr/bin/env bash\necho fake-gpu\n"),
                      ("gcloud", "#!/usr/bin/env bash\necho \"GCLOUD $*\" >> \"${FAKE_PY_LOG}\"\nexit 0\n")):
        (fakebin / name).write_text(src, encoding="utf-8")
        (fakebin / name).chmod(0o755)
    shards = tmp / "shards"
    shards.mkdir(exist_ok=True)
    (shards / "index.json").write_text('{"episodes": []}', encoding="utf-8")
    (shards / "DONE.json").write_text("{}", encoding="utf-8")
    base = tmp / "base_hf"
    base.mkdir(exist_ok=True)
    (base / "config.json").write_text("{}", encoding="utf-8")
    gsrc = tmp / "gcloud_src"
    gsrc.mkdir(exist_ok=True)
    (gsrc / "credentials.db").write_text("fake", encoding="utf-8")
    log = tmp / "py.log"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NAV_RECIPE", "STOP_", "VAL_", "USE_REM", "REM_DIST", "BALANCED", "GCS_"))}
    env.update(
        {
            "PATH": f"{fakebin}{os.pathsep}{env.get('PATH', '')}",
            "ENV_BIN": str(fakebin),
            "FAKE_PY_LOG": str(log),
            "WORK_ROOT": str(tmp / "work"),
            "CLOUDSDK_CONFIG": str(tmp / "gcfg"),
            "LOCAL_SHARD_DIR": str(shards),
            "GCS_RECOVERY_TAR": "none",
            "BASE_HF_DIR": str(base),
            "ORCH_GCLOUD_SRC": str(gsrc),
            "SLURM_JOB_ID": "777",
        }
    )
    env.pop("GCS_LIVE_LOG_URI", None)
    env.update(extra_env)
    r = subprocess.run(["bash", str(WORK_DIR / script), *args], env=env, capture_output=True, text=True, timeout=300)
    argv = [ln for ln in (log.read_text().splitlines() if log.is_file() else []) if "train_nav_vla.py" in ln]
    return r, argv[-1] if argv else ""


def test_training_launchers_bash_n_and_nav_recipe_v4_arg_wiring(tmp_path: Path) -> None:
    for sh in ("orchard_train_nav_vla.sh", "orchard_nav_s2_launch.sh", "orchard_eval_nav_launch.sh"):
        assert subprocess.run(["bash", "-n", str(WORK_DIR / sh)], capture_output=True).returncode == 0, sh
        src = (WORK_DIR / sh).read_text(encoding="utf-8")
        for bad in ("rm -", "rmdir", "unlink", "shred", " -delete", "2>&1 | zstd", "2>&1 | tar"):
            assert bad not in src, (sh, bad)
    train_src = (WORK_DIR / "orchard_train_nav_vla.sh").read_text(encoding="utf-8")
    assert 'NAV_RECIPE="${NAV_RECIPE:-v3}"' in train_src and "nav_e2e_code_v4_fsdp2.tar.zst" in train_src
    assert 'gcloud storage cp -r "${OUT_DIR}/best_bundle" "${GCS_DST}/"' in train_src
    s2_src = (WORK_DIR / "orchard_nav_s2_launch.sh").read_text(encoding="utf-8")
    assert 'gcloud storage cp -r "${OUT_DIR}/best_bundle" "${GCS_DST}/"' in s2_src

    # v3 default: byte-identical v3 flag set (no v4 flags), quota 1,3,2,2
    r3, a3 = _launcher_dry_run(tmp_path / "n0v3", "orchard_train_nav_vla.sh", {}, ["N0", "5", "17"])
    assert r3.returncode == 0, r3.stderr[-3000:]
    assert "--balanced-batch-quota 1,3,2,2" in a3
    for flag in ("--stop-radius-m", "--use-rem-dist-head", "--stop-label-smoothing", "--val-every", "--no-stop-uses-polar-cond"):
        assert flag not in a3, flag
    # v4: every recipe default wired
    r4, a4 = _launcher_dry_run(tmp_path / "n0v4", "orchard_train_nav_vla.sh", {"NAV_RECIPE": "v4"}, ["N0", "5", "17"])
    assert r4.returncode == 0, r4.stderr[-3000:]
    for frag in ("--balanced-batch-quota 1,9,3,3", "--stop-radius-m 1.0", "--use-rem-dist-head --rem-dist-weight 0.5",
                 "--stop-label-smoothing 0.05", "--val-every 250", "--no-stop-uses-polar-cond",
                 "--exclude-scenes 1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F", "--sharding fsdp2"):
        assert frag in a4, (frag, a4)
    assert "NAV_RECIPE=v4" in r4.stdout and "nav_e2e_N0_v4_10pct_s17_k5_j777" in r4.stdout + a4
    # Explicit env wins over the v4 defaults; v4 + no held-out scenes refuses
    r5, a5 = _launcher_dry_run(tmp_path / "n0v4b", "orchard_train_nav_vla.sh",
                               {"NAV_RECIPE": "v4", "BALANCED_BATCH_QUOTA": "1,3,2,2", "VAL_EVERY": "0", "STOP_USES_POLAR_COND": "1"}, ["N0", "5", "17"])
    assert r5.returncode == 0 and "--balanced-batch-quota 1,3,2,2" in a5 and "--val-every" not in a5
    assert "--no-stop-uses-polar-cond" not in a5 and "--stop-radius-m 1.0" in a5
    r6, _ = _launcher_dry_run(tmp_path / "n0v4c", "orchard_train_nav_vla.sh", {"NAV_RECIPE": "v4", "EXCLUDE_SCENES": "NONE"}, ["N0", "5", "17"])
    assert r6.returncode == 2 and "needs the held-out EXCLUDE_SCENES" in r6.stderr
    r7, _ = _launcher_dry_run(tmp_path / "n0bad", "orchard_train_nav_vla.sh", {"NAV_RECIPE": "v9"}, ["N0", "5", "17"])
    assert r7.returncode == 2

    # Spatial-V2 Stage-4b launcher
    s2b = tmp_path / "s2bundle"
    s2b.mkdir()
    (s2b / "model_config.json").write_text("{}", encoding="utf-8")
    da3 = tmp_path / "da3"
    da3.mkdir()
    s2env = {"LOCAL_S2_BUNDLE_DIR": str(s2b), "DA3_SRC_DIR": str(da3), "DA3_DEPS_DIR": str(da3)}
    # The fake torchrun writes no TRAIN_COMPLETE, so the S2 launcher fails closed with rc 5 after logging its argv
    q3, b3 = _launcher_dry_run(tmp_path / "s2v3", "orchard_nav_s2_launch.sh", s2env, ["5", "17"])
    assert q3.returncode == 5 and "TRAIN_COMPLETE is missing" in q3.stderr, q3.stderr[-3000:]
    assert "--balanced-batch-quota 1,3,2,2" in b3 and "--use-rem-dist-head" not in b3 and "--val-every" not in b3
    q4, b4 = _launcher_dry_run(tmp_path / "s2v4", "orchard_nav_s2_launch.sh", {**s2env, "NAV_RECIPE": "v4"}, ["5", "17"])
    assert q4.returncode == 5, q4.stderr[-3000:]
    for frag in ("--balanced-batch-quota 1,9,3,3", "--stop-radius-m 1.0", "--use-rem-dist-head --rem-dist-weight 0.5",
                 "--stop-label-smoothing 0.05", "--val-every 250", "--spatial-v2-bundle"):
        assert frag in b4, (frag, b4)
    assert "--no-stop-uses-polar-cond" not in b4  # structural for Spatial-V2
    q5, _ = _launcher_dry_run(tmp_path / "s2v4b", "orchard_nav_s2_launch.sh", {**s2env, "NAV_RECIPE": "v4", "STOP_USES_POLAR_COND": "1"}, ["5", "17"])
    assert q5.returncode == 2
