"""Nav VLA v4 STOP-collapse recipe tests (CPU only).

Covers: exact remaining-path targets + soft STOP (<= 1 m) + recovery masking + move-label preservation; v3 bundle
backward compatibility; v4 forward/backward/cold-reload parity (stop, move, polar, rem-dist) and STOP/polar
decoupling; label smoothing; Spatial-V2 v4 bridge (72/72 FP32 GDN, da3_metric_exported=False); held-out
train_cal_dev open-loop validation + atomic best_bundle under 2-rank FSDP2 (N0/N1 and Spatial-V2); the companion
train_cal_dev manifest; `--trace-stop-curve` exact offline SR/SPL/OSR/steps and its fail-closed refusal on val_unseen; and
the three Orchard launchers' NAV_RECIPE=v4 wiring. Section 11 covers the Astra audit-7 fixes: trace admission bound to
raw `train` + the frozen train_cal_dev scenes, flat-head threshold parity, effective-STOP-rule merge checks, multi-rank
unsharded refusal, raw S2 STOP-logit gradients, crash-detectable best_bundle, the combined curve, non-finite
validation and hook lifetime. Section 12 covers the SIGBUS hardening: faulthandler + `file_system` sharing, the
launchers' `--num-workers 0` default, and the mid-run `--gcs-best-dst` best_bundle sync (READY marker last, fail-soft).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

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
    uses_stop_threshold_rule,
    validate_stop_decision_config,
)
from train_nav_vla import (
    BEST_BUNDLE_READY_NAME,
    BalancedQuotaStepSampler,
    binary_auroc,
    compute_open_loop_val_metrics,
    configure_crash_diagnostics_and_sharing,
    gcs_sync_best_bundle,
    mark_best_bundle_writing,
    parity_max_abs_diffs,
    run_open_loop_validation,
    select_is_best,
    select_val_indices,
    verify_best_bundle_ready,
    write_best_bundle_ready,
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
    "stop_threshold_explicit",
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
    # Audit-7 P1-2: BEST_BUNDLE_READY.json written last, READY, hashes match every file (python + both launchers)
    ready = verify_best_bundle_ready(best)
    assert ready["step"] == summary["best_val_step"] and ready["weights_file"] == weights_name
    assert ready["val_composite_score"] == summary["best_val_metrics"]["val_composite_score"]
    assert {"best_val.json", weights_name} <= set(ready["files_sha256"]) and not list(best.glob("*.tmp"))
    for sh in ("orchard_train_nav_vla.sh", "orchard_nav_s2_launch.sh"):
        r = _launcher_verify_best(sh, best)
        assert r.returncode == 0 and "READY step=" in r.stdout, (sh, r.stderr[-2000:])
    assert all(h["val_all_finite"] is True for h in hist)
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
    # Audit-7 P1-3: per-threshold prefix OSR / steps on both marginal curves and the combined prob_or_rem_dist grid,
    # against an independent first-crossing implementation (navrun: OSR = min(prefix goal distances) < 3 m)
    for r in rows:
        r["steps"] = len(r["stop_trace"]) + 7  # STOP-suppressed rollout ran to the step cap
        r["OSR"] = float(min(t[3] for t in r["stop_trace"]) < 3.0)

    def _indep(r: dict, tp: Optional[float], tr: Optional[float]) -> tuple:
        for i, t in enumerate(r["stop_trace"]):
            if (tp is not None and t[1] >= tp) or (tr is not None and t[2] <= tr):
                return float(min(x[3] for x in r["stop_trace"][: i + 1]) < 3.0), i + 1, i
        return r["OSR"], r["steps"], None

    curve = evm.compute_stop_calibration_curve(rows)
    for key, mk in (("stop_prob", lambda e: (e["tau"], None)), ("pred_rem_dist_m", lambda e: (None, e["tau"])),
                    ("prob_or_rem_dist", lambda e: (e["tau_prob"], e["tau_rem_dist_m"]))):
        assert curve[key], key
        for ent in curve[key]:
            outs = [_indep(r, *mk(ent)) for r in rows]
            assert abs(ent["OSR"] - np.mean([o[0] for o in outs])) < 1e-12, (key, ent)
            assert abs(ent["mean_steps"] - np.mean([o[1] for o in outs])) < 1e-12, (key, ent)
            assert abs(ent["stop_rate"] - np.mean([o[2] is not None for o in outs])) < 1e-12
    assert len(curve["prob_or_rem_dist"]) == 16
    assert {(e["tau_prob"], e["tau_rem_dist_m"]) for e in curve["prob_or_rem_dist"]} == {
        (a, b) for a in (0.1, 0.25, 0.5, 0.75) for b in (0.5, 1.0, 1.5, 2.0)}
    # Combined rule: distance crosses at step 2, probability at step 8 -> the live OR rule (and the curve) stop at 2
    tr = [[i, 0.9 if i >= 8 else 0.01, 0.4 if i >= 2 else 5.0, 10.0 - i, 0.25 * i] for i in range(12)]
    one = [{"stop_trace": tr, "stop_trace_shortest_m": 3.0, "shortest_m": 3.0, "NE": 0.0, "OSR": 1.0, "steps": 12}]
    c1 = evm.compute_stop_calibration_curve(one)
    e_or = next(e for e in c1["prob_or_rem_dist"] if e["tau_prob"] == 0.5 and e["tau_rem_dist_m"] == 0.5)
    assert e_or["mean_stop_step"] == 2 and e_or["NE"] == 8.0 and e_or["OSR"] == 0.0 and e_or["mean_steps"] == 3
    assert decide_stop(tr[2][1], tr[2][2], "prob_or_rem_dist", 0.5, 0.5) and not decide_stop(tr[1][1], tr[1][2], "prob_or_rem_dist", 0.5, 0.5)
    assert next(e for e in c1["stop_prob"] if abs(e["tau"] - 0.5) < 1e-9)["mean_stop_step"] == 8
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


FAKE_CAL_SCENE_MAP = {"sceneA": CAL_SCENES[0], "sceneB": CAL_SCENES[1], "sceneC": CAL_SCENES[2]}
FAKE_R2R = Path("refs/r2r_vlnce/R2R_VLNCE_v1-3")
# Fake episodes carry REAL frozen train_cal_dev ids (no test-only trace bypass): fake val_unseen episode k becomes
# train_cal_dev id TRAIN_CAL_DEV_EPISODE_ID_ORDER[k] in a frozen scene, and its relabeled twin (a real frozen id whose
# episode still lives in its val_unseen scene) gets TRAIN_CAL_DEV_EPISODE_ID_ORDER[k + 40].
FAKE_RELABEL_OFFSET = 40


def _fake_real_ids(fake: Dict[str, Path], relabeled: bool = False) -> List[str]:
    n = len(json.loads(fake["manifest"].read_text())["splits"]["val_unseen_600_s0"]["episode_ids"])
    off = FAKE_RELABEL_OFFSET if relabeled else 0
    return list(evm.TRAIN_CAL_DEV_EPISODE_ID_ORDER[off : off + n])


def _fake_train_split(fake: Dict[str, Path]) -> None:
    """Fake raw `train` split: every fake episode re-homed into a frozen train_cal_dev scene under a real frozen id
    (same geometry), plus a twin under another real frozen id that keeps its val_unseen scene (what a relabeled
    val_unseen episode looks like)."""
    raw_train = fake["inputs"] / FAKE_R2R / "train" / "train.json.gz"
    if raw_train.is_file():
        return
    with gzip.open(str(fake["inputs"] / FAKE_R2R / "val_unseen" / "val_unseen.json.gz"), "rt", encoding="utf-8") as f:
        eps = json.load(f)["episodes"]
    out = []
    for e, rid, vid in zip(eps, _fake_real_ids(fake), _fake_real_ids(fake, relabeled=True)):
        cal_sc = FAKE_CAL_SCENE_MAP[Path(e["scene_id"]).stem]
        out.append({**e, "episode_id": rid, "scene_id": f"mp3d/{cal_sc}/{cal_sc}.glb"})
        out.append({**e, "episode_id": vid})
    raw_train.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(str(raw_train), "wt", encoding="utf-8") as f:
        json.dump({"episodes": out}, f)
    for sc in FAKE_CAL_SCENE_MAP.values():
        d = fake["inputs"] / "scenes/mp3d" / sc
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{sc}.navmesh").write_bytes(b"navmesh")
        (d / f"{sc}.glb").write_bytes(b"glb")


_UNSET = object()


def _calib_manifest(fake: Dict[str, Path], role: str = "TRAIN_CAL_DEV_CALIBRATION_ONLY", raw_split: Optional[str] = "train",
                    relabeled: bool = False, scene_ids: object = _UNSET, key: str = "train_cal_dev",
                    ids: Optional[List[str]] = None) -> Path:
    _fake_train_split(fake)
    ids = list(ids) if ids is not None else _fake_real_ids(fake, relabeled=relabeled)
    entry: Dict[str, object] = {"role": role, "episode_ids": ids, "ordered_id_sha256": evm.ordered_id_sha256(ids),
                                "scene_ids": sorted(FAKE_CAL_SCENE_MAP.values()) if scene_ids is _UNSET else scene_ids}
    if raw_split is not None:
        entry["raw_split"] = raw_split
    m = {"splits": {key: entry}}
    p = fake["tmp"] / f"calib_{hashlib.sha256(json.dumps(m, sort_keys=True).encode()).hexdigest()[:12]}.json"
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
    assert ts["trace_stop_curve"] is True and ts["raw_split"] == "train" and ts["split_role"] == "TRAIN_CAL_DEV_CALIBRATION_ONLY"
    assert {r["scene"] for r in _rows(trace_out / "episodes.jsonl")} == set(FAKE_CAL_SCENE_MAP.values())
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
    # Audit-7 P1-3: prefix OSR and steps of the candidate STOP also reproduce the real thresholded run
    assert abs(ent["OSR"] - rs["metrics"]["OSR"]) < 1e-12
    assert abs(ent["mean_steps"] - rs["metrics"]["mean_steps"]) < 0.006
    meta = json.loads((trace_out / "eval_meta.json").read_text())
    assert meta["trace_stop_curve"] is True
    # Worker argv carried the suppression flag; merging traced shards without the role is refused
    assert "--suppress-stop" in fake["log"].read_text()
    bad = _calib_manifest(fake, role="G4_DECISIVE_CLOSED_LOOP_EVAL")
    r = _run_eval(fake, fake["tmp"] / "bad", "--split-key", "train_cal_dev", "--split-manifest", str(bad),
                  "--trace-stop-curve", check=False)
    assert r.returncode != 0 and "only allowed" in r.stderr


def test_eval_launcher_train_cal_dev_trace_and_refusal_on_val_unseen(fake: Dict[str, Path]) -> None:  # noqa: F811
    _fake_train_split(fake)  # before the sandbox packs navrun_inputs into the fake eval-assets tar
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
    assert 'publish_best_bundle "${OUT_DIR}/best_bundle" "${GCS_DST}/best_bundle"' in train_src
    s2_src = (WORK_DIR / "orchard_nav_s2_launch.sh").read_text(encoding="utf-8")
    assert 'publish_best_bundle "${OUT_DIR}/best_bundle" "${GCS_DST}/best_bundle"' in s2_src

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


# ============================================================================ 11. Astra audit-7 fixes


def _launcher_verify_best(script: str, bundle: Path) -> subprocess.CompletedProcess:
    """Run the launcher's own `verify_best_bundle_ready` shell function (extracted verbatim) on `bundle`."""
    src = (WORK_DIR / script).read_text(encoding="utf-8")
    start = src.index("verify_best_bundle_ready() {")
    end = src.index("\nPYV\n}\n", start) + len("\nPYV\n}\n")
    prog = src[start:end] + 'verify_best_bundle_ready "$1"\n'
    env = {**os.environ, "PYTHON_BIN": sys.executable}
    return subprocess.run(["bash", "-c", prog, "verify", str(bundle)], env=env, capture_output=True, text=True, timeout=120)


def test_trace_admission_rejects_relabeled_val_unseen_and_non_train_raw_split(fake: Dict[str, Path]) -> None:  # noqa: F811
    """P0-1: role alone never admits a trace; raw `train`, a non-eval key and the 5 frozen scenes are all required."""
    assert set(evm.TRAIN_CAL_DEV_SCENES) == set(CAL_SCENES)
    cal = json.loads(CAL_MANIFEST.read_bytes())
    assert sorted(cal["splits"]["train_cal_dev"]["scene_ids"]) == sorted(evm.TRAIN_CAL_DEV_SCENES)
    evm.assert_trace_allowed(cal, "train_cal_dev")
    evm.assert_trace_scenes_allowed(["1lxtfkjw3ql", "mp3d/VLzqgDo317F/VLzqgDo317F.glb", "5Q7PVUZZIYA"])
    for bad in (["sceneA"], ["2azQ1b91cZZ"], []):  # a val_unseen-style scene, a real val_unseen scene, nothing
        with pytest.raises(ValueError, match="only allowed"):
            evm.assert_trace_scenes_allowed(bad)

    def _refused(m: dict, key: str, why: str) -> None:
        with pytest.raises(ValueError, match="only allowed") as ei:
            evm.assert_trace_allowed(m, key)
        assert why in str(ei.value), (why, str(ei.value))

    entry = dict(cal["splits"]["train_cal_dev"])
    _refused({"splits": {"train_cal_dev": {**entry, "raw_split": "val_unseen"}}}, "train_cal_dev", "raw_split='val_unseen'")
    _refused({"splits": {"train_cal_dev": {k: v for k, v in entry.items() if k != "raw_split"}}}, "train_cal_dev", "raw_split=None")
    _refused({"splits": {"train_cal_dev": {**entry, "raw_split": "val_seen"}}}, "train_cal_dev", "raw_split='val_seen'")
    _refused({"splits": {"train_cal_dev": {**entry, "scene_ids": entry["scene_ids"] + ["2azQ1b91cZZ"]}}}, "train_cal_dev",
             "outside the frozen")
    _refused({"splits": {"train_cal_dev": {k: v for k, v in entry.items() if k != "scene_ids"}}}, "train_cal_dev",
             "scene_ids missing")
    for key in ("val_unseen_cal", "val_seen_x", "rand100_cal", "test_cal", "val_unseen_600_s0"):
        _refused({"splits": {key: entry}}, key, "evaluation/smoke")

    # CLI (evaluator, before any worker / simulator / output): the exact pre-fix bypass -- val_unseen episode ids with
    # raw_split=val_unseen relabeled as train_cal_dev -- is refused, and so are missing / foreign scene_ids.
    n_start = lambda: fake["log"].read_text().count("WORKER_START") if fake["log"].is_file() else 0  # noqa: E731
    before = n_start()
    for kw, why in ((dict(raw_split="val_unseen"), "raw_split='val_unseen'"), (dict(raw_split=None), "raw_split=None"),
                    (dict(scene_ids=["sceneA", "sceneB", "sceneC"]), "outside the frozen"),
                    (dict(scene_ids=None), "scene_ids missing")):
        man = _calib_manifest(fake, **kw)
        out = fake["tmp"] / f"refused_{why[:12].replace('=', '_').replace(chr(39), '')}"
        for extra in ((), ("--worker-idx", "0", "--num-workers", "2")):
            r = _run_eval(fake, out, "--split-key", "train_cal_dev", "--split-manifest", str(man), "--trace-stop-curve",
                          *extra, check=False)
            assert r.returncode != 0 and "only allowed" in r.stderr and why in r.stderr, (kw, r.stderr[-1500:])
        r = _run_eval(fake, out, "--split-key", "train_cal_dev", "--split-manifest", str(man), "--merge-only",
                      "--num-workers", "2", "--trace-stop-curve", check=False)
        assert r.returncode != 0 and "only allowed" in r.stderr, (kw, r.stderr[-1500:])
        assert not out.exists(), "refusal must precede every output"
    # A forged manifest that passes the manifest gate (role, raw_split=train, frozen scene_ids) but lists episodes that
    # live in val_unseen scenes is refused on the LOADED episodes, still before any worker / simulator / output.
    forged = _calib_manifest(fake, relabeled=True)
    evm.assert_trace_allowed(json.loads(forged.read_text()), "train_cal_dev")
    out = fake["tmp"] / "refused_loaded"
    r = _run_eval(fake, out, "--split-key", "train_cal_dev", "--split-manifest", str(forged), "--trace-stop-curve", check=False)
    assert r.returncode != 0 and "loaded episodes" in r.stderr and "sceneA" in r.stderr, r.stderr[-1500:]
    assert not out.exists() and n_start() == before, "no policy worker may start for a refused trace"

    # Merge: traced shards whose rows or metadata claim val_unseen are refused even with a valid calibration manifest
    man = _calib_manifest(fake)
    good = fake["tmp"] / "trace_ok"
    for w in range(2):
        _run_eval(fake, good, "--split-key", "train_cal_dev", "--split-manifest", str(man), "--worker-idx", str(w),
                  "--num-workers", "2", "--trace-stop-curve")
    assert n_start() == before + 2
    rows_p, meta_p = good / "w0_episodes.jsonl", good / "w0_meta.json"
    rows_txt, meta_txt = rows_p.read_text(), meta_p.read_text()
    rows = _rows(rows_p)
    rows[0]["scene"] = "sceneA"
    rows_p.write_text("".join(json.dumps(x) + "\n" for x in rows), encoding="utf-8")
    merge = ["--split-key", "train_cal_dev", "--split-manifest", str(man), "--merge-only", "--num-workers", "2"]
    for extra in (("--trace-stop-curve",), ()):  # also when the merge flag is omitted but the shards were traced
        r = _run_eval(fake, good, *merge, *extra, check=False)
        assert r.returncode != 0 and "merged episode rows" in r.stderr and "sceneA" in r.stderr, r.stderr[-1500:]
    rows_p.write_text(rows_txt, encoding="utf-8")
    for w in (0, 1):
        mp = good / f"w{w}_meta.json"
        mm = json.loads(mp.read_text())
        mm["raw_split"] = "val_unseen"
        mp.write_text(json.dumps(mm) + "\n", encoding="utf-8")
    r = _run_eval(fake, good, *merge, "--trace-stop-curve", check=False)
    assert r.returncode != 0 and "raw_split='train'" in r.stderr and "val_unseen" in r.stderr, r.stderr[-1500:]
    assert not (good / "summary.json").exists()
    meta_p.write_text(meta_txt, encoding="utf-8")
    m1 = json.loads((good / "w1_meta.json").read_text())
    m1["raw_split"] = "train"
    (good / "w1_meta.json").write_text(json.dumps(m1) + "\n", encoding="utf-8")
    _run_eval(fake, good, *merge, "--trace-stop-curve")
    assert json.loads((good / "summary.json").read_text())["raw_split"] == "train"


def test_flat_head_stop_threshold_parity_with_offline_curve(tmp_path: Path) -> None:
    """P0-2: a flat N0/N1 head keeps the v3 argmax by default, but an explicit tau uses p_stop >= tau like the curve."""
    from nav_policy_worker import apply_stop_overrides
    from spatial_v2_nav_bridge import update_bundle_stop_threshold

    flat = dict(factorized_stop_head=False, subgoal_cond_move=False)
    pol = _tiny_policy(55, **flat)
    pol.eval()
    probs = torch.tensor([[0.40, 0.30, 0.20, 0.10]])
    pol.forward = lambda **kw: {"action_logits": probs.log(), "aux_polar": None, "pred_rem_dist_m": None}  # type: ignore[method-assign]
    rgb = np.zeros((64, 64, 3), dtype=np.uint8) + 40
    prop = np.zeros((PROPRIO_DIM,), dtype=np.float32)

    def act() -> Dict[str, object]:
        return pol.act_step_cached(rgb, "go to the door", prop, {})

    # Legacy v3 (no explicit threshold): exact 4-way argmax -> STOP, since 0.40 is the largest class
    assert pol.cfg.stop_threshold == 0.5 and not uses_stop_threshold_rule(pol.cfg)
    assert act()["action_id"] == 0
    eff = apply_stop_overrides(pol.cfg, stop_threshold=0.5)
    assert eff["uses_threshold_rule"] is True and eff["stop_threshold"] == 0.5 and pol.cfg.stop_threshold_explicit is True
    o = act()
    assert o["action_id"] == 1 and abs(float(o["stop_prob"]) - 0.4) < 1e-6  # 0.40 < 0.5 -> best move (0.30 = FORWARD)
    for tau in (0.05, 0.35, 0.4, 0.41, 0.5, 0.9):
        pol.cfg.stop_threshold = tau
        live = act()["action_id"] == 0
        offline = evm._first_stop_index([[0, float(o["stop_prob"]), None, 5.0, 0.0]], tau, None) == 0
        assert live == offline, tau
    assert evm._first_stop_index([[0, float(o["stop_prob"]), None, 5.0, 0.0]], 0.5, None) is None
    # Calibration trace (suppressed STOP) uses the threshold rule and never stops
    pol.cfg.stop_threshold_explicit = False
    eff = apply_stop_overrides(pol.cfg, suppress_stop=True)
    assert eff["uses_threshold_rule"] is True and eff["suppress_stop"] is True and eff["stop_threshold"] is None
    assert act()["action_id"] == 1

    # Freezing a calibrated tau into a flat bundle switches it to the threshold rule; a bundle without the key is v3
    p2 = _tiny_policy(56, **flat)
    bdir = tmp_path / "flat_bundle"
    save_nav_policy_bundle(p2, bdir)
    rel, _ = load_nav_policy_bundle(bdir, device="cpu", param_dtype=torch.float32)
    assert rel.cfg.stop_threshold_explicit is False and not uses_stop_threshold_rule(rel.cfg)
    update_bundle_stop_threshold(bdir, 0.45)
    rel2, _ = load_nav_policy_bundle(bdir, device="cpu", param_dtype=torch.float32)
    assert rel2.cfg.stop_threshold == 0.45 and rel2.cfg.stop_threshold_explicit is True and uses_stop_threshold_rule(rel2.cfg)
    eff = apply_stop_overrides(rel2.cfg)
    assert eff["uses_threshold_rule"] is True and eff["stop_threshold"] == 0.45
    assert uses_stop_threshold_rule(NavPolicyConfig(factorized_stop_head=True))


def test_merge_fails_closed_on_different_effective_loaded_stop_rules(fake: Dict[str, Path]) -> None:  # noqa: F811
    """P0-3: shards with null CLI overrides but different loaded STOP rules are never pooled."""
    from nav_policy_worker import apply_stop_overrides
    from test_nav_eval_orchard import _shard_all

    eff = apply_stop_overrides(NavPolicyConfig())
    for k in ("stop_threshold", "stop_rem_dist_m", "stop_decision_mode", "suppress_stop", "uses_threshold_rule"):
        assert k in evm.MERGE_EQUAL_READY_KEYS and k in eff, k
    out = fake["tmp"] / "stoprule"
    _shard_all(fake, out, 2)
    base = {w: json.loads((out / f"w{w}_meta.json").read_text()) for w in (0, 1)}
    assert base[1]["stop_threshold_override"] is None and base[1]["stop_decision_mode_override"] is None
    for w in (0, 1):  # both shards report the bundle's effective v3 rule
        base[w]["worker_ready"] = dict(base[w].get("worker_ready") or {}, **eff)
        (out / f"w{w}_meta.json").write_text(json.dumps(base[w]) + "\n", encoding="utf-8")
    for key, val in (("stop_threshold", 0.3), ("stop_rem_dist_m", 0.75), ("stop_decision_mode", "prob_or_rem_dist"),
                     ("suppress_stop", True), ("uses_threshold_rule", True)):
        m1 = json.loads(json.dumps(base[1]))
        m1["worker_ready"][key] = val
        (out / "w1_meta.json").write_text(json.dumps(m1) + "\n", encoding="utf-8")
        r = _run_eval(fake, out, "--merge-only", "--num-workers", "2", check=False)
        assert r.returncode != 0 and f"workers disagree on worker_ready.{key}" in r.stderr, (key, r.stderr[-2000:])
        assert not (out / "summary.json").exists()
    (out / "w1_meta.json").write_text(json.dumps(base[1]) + "\n", encoding="utf-8")
    _run_eval(fake, out, "--merge-only", "--num-workers", "2")
    summ = json.loads((out / "summary.json").read_text())
    assert [w["stop_threshold"] for w in summ["worker_ready"]] == [0.5, 0.5]


def test_multi_rank_unsharded_training_is_rejected(tmp_path: Path) -> None:
    """P0-4: WORLD_SIZE > 1 with --sharding none fails before any process group, optimizer or output."""
    env = {**os.environ, "CUDA_VISIBLE_DEVICES": "", "WORLD_SIZE": "2", "RANK": "0", "LOCAL_RANK": "0",
           "PYTHONPATH": f"{WORK_DIR}:{WORK_DIR.parent}:{os.environ.get('PYTHONPATH', '')}"}
    env.pop("MASTER_ADDR", None)
    out = tmp_path / "o"
    r = subprocess.run([sys.executable, "-B", str(WORK_DIR / "train_nav_vla.py"), "--tiny", "--sharding", "none",
                        "--out-dir", str(out), "--steps", "1"], env=env, capture_output=True, text=True, timeout=600)
    assert r.returncode != 0
    assert "Multi-rank training requires --sharding fsdp2 (or deepspeed); --sharding none is single-rank only" in r.stderr
    assert not out.exists()


def test_s2_raw_stop_logit_gradient_at_plus20_and_hook_lifetime(tmp_path: Path) -> None:
    """P1-1: the S2 STOP BCE is clamp-free (exact sigmoid(s) - t gradient at raw logit +20, FP32 and BF16).
    P1-5: the forward hooks capture only a plain dict, so `del policy` frees it with cyclic GC disabled."""
    import gc
    import weakref

    import torch.nn.functional as F
    from spatial_v2.train_stage2 import export_consolidated_bundle
    from spatial_v2_nav_bridge import (
        SpatialV2NavConfig,
        SpatialV2NavPolicy,
        decompose_factorized_nav_logits,
        factorized_smoothed_stop_bce,
    )
    from test_nav_s2_bridge import _build_qa_sealed_tiny_s2

    eps = 0.05
    want = 1.0 / (1.0 + math.exp(-20.0)) - (1.0 - eps)  # d BCE / d s at s = +20, smoothed target 0.95
    for dt in (torch.float32, torch.bfloat16):
        s_old = torch.tensor([20.0], dtype=dt, requires_grad=True)
        lp = F.logsigmoid(s_old.float()).unsqueeze(-1)
        nav = torch.cat([lp, F.logsigmoid(-s_old.float()).unsqueeze(-1) + torch.log(torch.full((1, 3), 1 / 3))], dim=-1).to(dt)
        rec, _ = decompose_factorized_nav_logits(nav)
        smoothed_stop_bce(rec, torch.ones(1), eps).backward()
        assert s_old.grad is None or float(s_old.grad.float().abs().max()) == 0.0, "pre-fix path: clamp kills the gradient"
        s_new = torch.tensor([20.0], dtype=dt, requires_grad=True)
        nav = torch.cat([F.logsigmoid(s_new.float()).unsqueeze(-1),
                         F.logsigmoid(-s_new.float()).unsqueeze(-1) + torch.log(torch.full((1, 3), 1 / 3))], dim=-1).to(dt)
        bce, mlp = factorized_smoothed_stop_bce(nav, torch.ones(1), eps)
        assert torch.allclose(mlp.exp().sum(-1), torch.ones(1), atol=1e-2)
        bce.backward()
        assert abs(float(s_new.grad.float()) - want) < 2e-3 and float(s_new.grad.float()) > 0.04, dt
    # Exact value: equals BCE-with-logits on the raw logit across the range (FP32)
    s = torch.tensor([-30.0, -5.0, 0.0, 3.0, 16.5, 20.0, 40.0], dtype=torch.float64)
    nav = torch.cat([F.logsigmoid(s).unsqueeze(-1), F.logsigmoid(-s).unsqueeze(-1) + torch.log(torch.full((7, 3), 1 / 3,
                     dtype=torch.float64))], dim=-1).float()
    t = torch.tensor([1.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0])
    got, _ = factorized_smoothed_stop_bce(nav, t, eps)
    assert abs(float(got) - float(smoothed_stop_bce(s.float(), t, eps))) < 1e-5

    sealed = tmp_path / "qa_sealed"
    export_consolidated_bundle(sealed, _build_qa_sealed_tiny_s2(seed=771), is_dist=False, sharding="none", rank=0)
    cfg4 = SpatialV2NavConfig(image_size=64, history_frames=4, tiny=True, use_rem_dist_head=True, rem_dist_weight=0.5,
                              stop_label_smoothing=eps, stop_radius_m=1.0)
    torch.manual_seed(771)
    pol, _ = SpatialV2NavPolicy.from_sealed_bundle(sealed, cfg=cfg4, device="cpu", param_dtype=torch.float32)
    pol.set_trainable_scope("full")
    head = pol.nav_head
    with torch.no_grad():
        head.stop_head.weight.zero_()
        head.stop_head.bias.fill_(20.0)
    b = _batch(4, seed=11)
    pol.train()
    for autocast in (False, True):  # FP32, then BF16 autocast (the FSDP2 compute dtype)
        pol.zero_grad(set_to_none=True)
        with torch.autocast(device_type="cpu", dtype=torch.bfloat16, enabled=autocast):
            out = _fwd(pol, b, action_gt=b["action_gt"], stop_target=torch.ones(4), rem_dist_gt=b["rem_dist_gt"],
                       rem_dist_valid=b["rem_dist_valid"])
        assert torch.allclose(out["stop_logit_raw"], torch.full((4,), 20.0)), out["stop_logit_raw"]
        assert float(out["stop_logit"].max()) < 17.0, "decomposed logit saturates (the pre-fix BCE input)"
        assert not out["stop_logit_raw"].requires_grad, "diagnostic only: no side-channel gradient (FSDP2-safe)"
        assert torch.allclose(out["stop_loss"], smoothed_stop_bce(out["stop_logit_raw"], torch.ones(4), eps),
                              atol=0.01 if autocast else 1e-6)
        # The v4 move NLL uses exact log_softmax(move): no gradient path into the STOP logit (pre-fix: -sigmoid(s))
        assert torch.allclose(out["move_log_probs_exact"].exp().sum(-1), torch.ones(4), atol=1e-2 if autocast else 1e-5)
        assert float(out["move_logits"].exp().sum(-1).max()) < 0.5, "decomposed move log-probs are shifted at s=+20"
        out["loss"].backward()
        g = float(head.stop_head.bias.grad.float().sum())
        assert abs(g - want) < 2e-3 and g > 0.04, (autocast, g)
        assert not pol._hook_stash, "per-forward hook outputs are consumed"

    # P1-5: no hook closure or bound method refers to the policy
    hooks = [h for m in (head.stop_head, head.out_norm) for h in m._forward_hooks.values()]
    assert len(hooks) == 2
    for hk in hooks:
        assert getattr(hk, "__self__", None) is None, "bound-method hook keeps the policy alive"
        assert all(c.cell_contents is not pol for c in (hk.__closure__ or ()))
    del out, head, hooks, hk
    ref = weakref.ref(pol)
    gc.collect()
    gc.disable()
    try:
        del pol
        assert ref() is None, "policy survived `del` without cyclic GC (hook reference cycle)"
    finally:
        gc.enable()

    # The same check catches the pre-fix pattern (a bound-method hook on the policy's own submodule)
    torch.manual_seed(772)
    old, _ = SpatialV2NavPolicy.from_sealed_bundle(sealed, cfg=cfg4, device="cpu", param_dtype=torch.float32)
    old.s2.nav_action_head.out_norm.register_forward_hook(old.train.__func__.__get__(old))  # bound to `old`
    ref_old = weakref.ref(old)
    gc.collect()
    gc.disable()
    try:
        del old
        assert ref_old() is not None, "a bound-method hook must keep the policy alive until cyclic GC"
    finally:
        gc.enable()
    gc.collect()
    assert ref_old() is None


def test_best_bundle_ready_marker_detects_interrupted_or_mismatched_export(tmp_path: Path) -> None:
    """P1-2: READY marker written last; python and both launchers refuse WRITING, missing or mismatched bundles."""
    for wname in ("policy_weights.safetensors", "model_consolidated.safetensors"):
        bdir = tmp_path / wname.split(".")[0]
        bdir.mkdir()
        (bdir / wname).write_bytes(b"weights-step-250" * 64)
        (bdir / "nav_policy_config.json").write_text('{"step": 250}\n', encoding="utf-8")
        (bdir / "best_val.json").write_text('{"best_val_step": 250}\n', encoding="utf-8")
        m = write_best_bundle_ready(bdir, 250, 0.71)
        assert m["weights_file"] == wname and m["weights_sha256"] == hashlib.sha256((bdir / wname).read_bytes()).hexdigest()
        assert m["files_sha256"]["best_val.json"] and BEST_BUNDLE_READY_NAME not in m["files_sha256"]
        assert verify_best_bundle_ready(bdir)["step"] == 250

        def _launchers_ok() -> List[bool]:
            return [_launcher_verify_best(sh, bdir).returncode == 0 for sh in ("orchard_train_nav_vla.sh", "orchard_nav_s2_launch.sh")]

        assert _launchers_ok() == [True, True]
        ready_txt = (bdir / BEST_BUNDLE_READY_NAME).read_text()
        # 1. Crash right after the new weights replaced the old ones (marker still names the step-250 hash)
        (bdir / wname).write_bytes(b"weights-step-500" * 64)
        with pytest.raises(RuntimeError, match="sha256"):
            verify_best_bundle_ready(bdir)
        assert _launchers_ok() == [False, False]
        # 2. Crash mid-export: the marker was flipped to WRITING first
        mark_best_bundle_writing(bdir, 500)
        with pytest.raises(RuntimeError, match="WRITING"):
            verify_best_bundle_ready(bdir)
        r = _launcher_verify_best("orchard_nav_s2_launch.sh", bdir)
        assert r.returncode != 0 and "interrupted export" in r.stderr
        # 3. Weights consistent but the config / best_val.json from another step
        (bdir / wname).write_bytes(b"weights-step-250" * 64)
        (bdir / BEST_BUNDLE_READY_NAME).write_text(ready_txt, encoding="utf-8")
        assert _launchers_ok() == [True, True]
        (bdir / "best_val.json").write_text('{"best_val_step": 500}\n', encoding="utf-8")
        assert _launchers_ok() == [False, False]
        # 4. No marker at all
        empty = tmp_path / f"empty_{wname.split('.')[0]}"
        empty.mkdir()
        (empty / wname).write_bytes(b"x")
        assert _launcher_verify_best("orchard_train_nav_vla.sh", empty).returncode != 0
    # Both launchers gate the best_bundle upload on the check and never pipe stderr into an archiver
    for sh in ("orchard_train_nav_vla.sh", "orchard_nav_s2_launch.sh"):
        src = (WORK_DIR / sh).read_text(encoding="utf-8")
        i_check = src.index('verify_best_bundle_ready "${OUT_DIR}/best_bundle"')
        assert i_check < src.index('publish_best_bundle "${OUT_DIR}/best_bundle" "${GCS_DST}/best_bundle"'), sh
        assert 'gcloud storage cp -r "${OUT_DIR}/best_bundle"' not in src, sh


def test_non_finite_validation_never_selected_as_best() -> None:
    """P1-4: NaN / Inf in STOP probs, move logits or rem-dist predictions -> val_all_finite False, score -inf."""
    base = dict(stop_prob=[0.9, 0.6, 0.2, 0.1], move_pred=[1, 1, 2, 3], pred_rem_dist_m=[0.0, 0.5, 2.0, 3.0],
                action_gt=[0, 1, 2, 3], rem_dist_m=[0.0, 0.75, 1.5, 2.5], rem_dist_valid=[1, 1, 1, 1])
    ok = compute_open_loop_val_metrics(**base)
    assert ok["val_all_finite"] is True and math.isfinite(ok["val_composite_score"])
    assert select_is_best(ok, None) and not select_is_best(ok, ok)
    bad_cases = [
        {**base, "stop_prob": [float("nan"), 0.6, 0.2, 0.1]},
        {**base, "pred_rem_dist_m": [0.0, float("inf"), 2.0, 3.0]},
        {**base, "move_logits_finite": [True, False, True, True]},
    ]
    for kw in bad_cases:
        m = compute_open_loop_val_metrics(**kw)
        assert m["val_all_finite"] is False and m["val_composite_score"] == float("-inf"), kw
        assert not select_is_best(m, None), "a non-finite FIRST validation must not become best"
        assert not select_is_best(m, ok)
    assert not select_is_best({"val_all_finite": True, "val_composite_score": float("nan")}, None)

    class _DS:
        def __getitem__(self, i: int) -> Dict[str, object]:
            it = SyntheticCausalNavDataset(num_samples=8, history_frames=4, image_size=64)[i % 8]
            it["action_gt"] = torch.tensor(i % 4)
            it["rem_dist_m"] = torch.tensor(float(i) * 0.3)
            return it

    class _Pol(nn.Module):
        def __init__(self, nan_move: bool, flat: bool) -> None:
            super().__init__()
            self.nan_move, self.flat = nan_move, flat
            self.lin = nn.Linear(1, 1)

        def forward(self, rgb_history, frame_mask, instructions, proprio):  # noqa: ANN001
            n = rgb_history.shape[0]
            mv = torch.zeros(n, 3)
            al = torch.zeros(n, 4)
            if self.nan_move:
                mv[0, 1] = float("nan")
                al[0, 2] = float("nan")
            if self.flat:
                return {"action_logits": al}
            return {"stop_logit": torch.linspace(3.0, -3.0, n), "move_logits": mv, "pred_rem_dist_m": torch.full((n,), 0.5),
                    "action_logits": al}

    for flat in (False, True):
        good = run_open_loop_validation(_Pol(False, flat), _DS(), list(range(7)), 3, 0, 1, torch.device("cpu"))
        nanr = run_open_loop_validation(_Pol(True, flat), _DS(), list(range(7)), 3, 0, 1, torch.device("cpu"))
        assert good is not None and good["val_all_finite"] is True and select_is_best(good, None), flat
        assert nanr is not None and nanr["val_all_finite"] is False and nanr["val_composite_score"] == float("-inf"), flat
        assert not select_is_best(nanr, None)


# ============================================================================ 12. SIGBUS hardening + mid-run GCS best_bundle sync


def test_faulthandler_enabled_and_file_system_sharing_only_with_workers() -> None:
    import faulthandler

    orig = torch.multiprocessing.get_sharing_strategy()
    try:
        info0 = configure_crash_diagnostics_and_sharing(0)
        assert faulthandler.is_enabled() and info0["faulthandler"] is True
        assert info0["num_workers"] == 0 and info0["sharing_strategy"] == orig  # no workers: strategy untouched
        info2 = configure_crash_diagnostics_and_sharing(2)
        assert faulthandler.is_enabled() and info2["sharing_strategy"] == "file_system"
        assert torch.multiprocessing.get_sharing_strategy() == "file_system"
    finally:
        torch.multiprocessing.set_sharing_strategy(orig)


FAKE_GCLOUD_PY = r"""
import json, os, shutil, sys, time
from pathlib import Path
args = sys.argv[1:]
log = os.environ["FAKE_GCLOUD_LOG"]
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\n")
cnt = Path(log + ".count")
n = int(cnt.read_text()) if cnt.is_file() else 0
cnt.write_text(str(n + 1))
time.sleep(float(os.environ.get("FAKE_GCLOUD_SLEEP", "0") or 0))
if n < int(os.environ.get("FAKE_GCLOUD_FAIL_FIRST", "0") or 0):
    sys.exit(1)
pat = os.environ.get("FAKE_GCLOUD_FAIL_MATCH", "")
if pat and any(pat in a for a in args):
    sys.exit(1)
verb_fail = os.environ.get("FAKE_GCLOUD_FAIL_VERB", "")
if verb_fail and len(args) > 1 and args[1] == verb_fail:
    sys.stderr.write("ERROR: (gcloud.storage.%s) HTTPError 503: injected transient backend error\n" % verb_fail)
    sys.exit(1)
root = Path(os.environ["FAKE_GCS_ROOT"])
def loc(u):
    return root / u[5:].rstrip("/") if u.startswith("gs://") else Path(u)
if args[:2] == ["storage", "cat"]:
    p = loc(args[2])
    if not p.is_file():
        sys.stderr.write("ERROR: (gcloud.storage.cat) The following URLs matched no objects or files:\n%s\n" % args[2])
        sys.exit(1)
    sys.stdout.write(p.read_text(encoding="utf-8"))
    sys.exit(0)
if args[:2] == ["storage", "ls"]:
    assert "-r" in args[2:], args
    u = [a for a in args[2:] if a != "-r"][0]
    p = loc(u)
    objs = sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else []
    if not objs:
        sys.stderr.write("ERROR: (gcloud.storage.ls) One or more URLs matched no objects.\n")
        sys.exit(1)
    base = u.rstrip("/")
    dirs = sorted({x.parent for x in objs})
    for d in dirs:  # real `ls -r` layout: "<prefix>/:" headers, objects, blank lines
        rel = d.relative_to(p).as_posix()
        hdr = base + "/" + ("" if rel == "." else rel + "/")
        sys.stdout.write(hdr + ":\n")
        for x in objs:
            if x.parent == d:
                sys.stdout.write(base + "/" + x.relative_to(p).as_posix() + "\n")
        sys.stdout.write("\n")
    sys.exit(0)
assert args[:2] == ["storage", "cp"], args
rest = [a for a in args[2:] if a not in ("-r", "--no-clobber")]
recursive = "-r" in args[2:]
no_clobber = "--no-clobber" in args[2:]
srcs, dst = rest[:-1], rest[-1]
plant = os.environ.get("FAKE_GCLOUD_PLANT_EXTRA", "")  # a concurrent writer adds an object during the upload
if plant and not loc(plant).exists():
    loc(plant).parent.mkdir(parents=True, exist_ok=True)
    loc(plant).write_text("stale", encoding="utf-8")
drop = os.environ.get("FAKE_GCLOUD_DROP_MATCH", "")  # an upload that reports success but loses this object
for s in map(loc, srcs):
    assert s.exists(), f"No URLs matched: {s}"
    if drop and drop in str(s):
        continue
    target = loc(dst) / s.name if dst.endswith("/") else loc(dst)
    target.parent.mkdir(parents=True, exist_ok=True)
    if s.is_dir():
        assert recursive, "directory without -r"
        for f in sorted(x for x in s.rglob("*") if x.is_file()):
            t = target / f.relative_to(s)
            if no_clobber and t.exists():
                continue
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, t)
    elif not (no_clobber and target.exists()):
        shutil.copyfile(s, target)
"""


def _fake_gcloud(tmp: Path, monkeypatch: pytest.MonkeyPatch, **env: str) -> Dict[str, Path]:
    tmp.mkdir(parents=True, exist_ok=True)
    stub = tmp / "fake_gcloud.py"
    stub.write_text(FAKE_GCLOUD_PY, encoding="utf-8")
    log, root = tmp / "gcloud_calls.jsonl", tmp / "gcs"
    root.mkdir(exist_ok=True)
    monkeypatch.setenv("GCLOUD_BIN", f"{sys.executable} -I -B {stub}")
    monkeypatch.setenv("FAKE_GCLOUD_LOG", str(log))
    monkeypatch.setenv("FAKE_GCS_ROOT", str(root))
    for k in ("FAKE_GCLOUD_SLEEP", "FAKE_GCLOUD_FAIL_FIRST", "FAKE_GCLOUD_FAIL_MATCH", "FAKE_GCLOUD_FAIL_VERB",
              "FAKE_GCLOUD_PLANT_EXTRA", "FAKE_GCLOUD_DROP_MATCH"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return {"log": log, "root": root}


def _gcloud_calls(log: Path) -> List[List[str]]:
    calls = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []
    for c in calls:  # copy / list / read only: never a delete / move / rsync verb or flag
        assert c[:2] in (["storage", "cp"], ["storage", "ls"], ["storage", "cat"]), c
        assert not any(a.startswith("--delete") or a in ("-d", "mv", "rsync") for a in c), c
    return calls


def _snapshot_calls(calls: List[List[str]], snap: str) -> List[List[str]]:
    return [c for c in calls if c[1] == "cp" and c[-1].startswith(snap + "/")]


def _assert_snapshot_ready_last_pointer_after(calls: List[List[str]], bdir: Path, run: str, step: int, root: Path,
                                              snap: str) -> None:
    """Fresh immutable snapshot `<run>/best_snapshots/step_<step>_<uid>/`: exactly the listed files uploaded --no-clobber
    (per relative directory, never `-r`), `ls -r` of the snapshot, the READY marker LAST inside it, then
    `<run>/best_bundle_pointer.json`; the remote snapshot verifies byte-for-byte."""
    assert re.fullmatch(re.escape(f"{run}/best_snapshots/step_{step}_") + r"[0-9a-f]{12}", snap), snap
    scalls = _snapshot_calls(calls, snap)
    assert scalls and all("--no-clobber" in c and "-r" not in c for c in scalls), scalls
    assert scalls[-1][-2:] == [str(bdir / BEST_BUNDLE_READY_NAME), f"{snap}/{BEST_BUNDLE_READY_NAME}"]
    i_ready = calls.index(scalls[-1])
    i_ls = max(i for i, c in enumerate(calls) if c[:3] == ["storage", "ls", "-r"] and c[-1] == f"{snap}/")
    assert all(calls.index(c) < i_ls for c in scalls[:-1]) and i_ls < i_ready
    i_ptr = max(i for i, c in enumerate(calls) if c[1] == "cp" and c[-1] == f"{run}/best_bundle_pointer.json")
    i_cat = max(i for i, c in enumerate(calls) if c[:2] == ["storage", "cat"] and c[-1] == f"{run}/best_bundle_pointer.json")
    assert i_ready < i_cat < i_ptr and not any(c[-1].startswith(snap + "/") for c in calls[i_ready + 1 :] if c[1] == "cp")
    uploaded = sorted(Path(src).relative_to(bdir).as_posix() for c in scalls[:-1] for src in c[3:-1])
    marker = json.loads((bdir / BEST_BUNDLE_READY_NAME).read_text(encoding="utf-8"))
    assert uploaded == sorted(marker["files_sha256"]), "exactly the READY payload is uploaded"
    remote = root / snap[len("gs://"):]
    rmarker = verify_best_bundle_ready(remote)  # recursive hashes + exact file set, on the uploaded copy
    assert rmarker["step"] == step
    for p in sorted(bdir.rglob("*")):
        if p.is_file():
            assert (remote / p.relative_to(bdir)).read_bytes() == p.read_bytes(), p


def _remote_pointer(root: Path, run: str) -> Dict[str, object]:
    return json.loads((root / run[len("gs://"):] / "best_bundle_pointer.json").read_text(encoding="utf-8"))


def _tiny_ready_bundle(root: Path, step: int, score: Optional[float] = None, weights_tag: str = "") -> Path:
    bdir = root / "best_bundle"
    (bdir / "tokenizer").mkdir(parents=True, exist_ok=True)
    (bdir / "lm_config").mkdir(parents=True, exist_ok=True)
    (bdir / "tokenizer" / "surrogate_vocab.json").write_text(f'{{"vocab_size": 7, "step": {step}}}\n', encoding="utf-8")
    (bdir / "lm_config" / "config.json").write_text(f'{{"layers": 2, "step": {step}}}\n', encoding="utf-8")
    (bdir / "policy_weights.safetensors").write_bytes(f"w{step}{weights_tag}".encode() * 512)
    (bdir / "nav_policy_config.json").write_text('{"x": 1}\n', encoding="utf-8")
    (bdir / "bundle_manifest.json").write_text('{"m": 1}\n', encoding="utf-8")
    (bdir / "best_val.json").write_text(json.dumps({"best_val_step": step}) + "\n", encoding="utf-8")
    write_best_bundle_ready(bdir, step, 0.5 + step / 10000.0 if score is None else score)
    return bdir


def _tree_bytes(d: Path) -> Dict[str, bytes]:
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file()}


def test_gcs_best_sync_immutable_snapshots_pointer_last_and_prior_best_survives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit-7b P0+P1 and audit-7c P1-A/B/C: every sync uploads exactly the READY payload into a FRESH
    best_snapshots/step_<N>_<uid>/ (remote set checked, READY last, read back), then the pointer unless the published
    pointer is better or newer; a failed / retried / replayed sync never invalidates or regresses the published best."""
    import train_nav_vla as tnv
    from train_nav_vla import BEST_BUNDLE_POINTER_NAME, check_gcs_best_dst, pointer_update_refusal

    run = "gs://fakebkt/nav_run"
    local = lambda fk, uri: fk["root"] / uri[len("gs://"):]  # noqa: E731
    # 1. Success at step 250 (no pointer yet = NotFound): snapshot + READY last + pointer after; metrics_live.jsonl
    fk = _fake_gcloud(tmp_path / "gcs1", monkeypatch)
    out = tmp_path / "out250"
    bdir = _tiny_ready_bundle(out, 250)
    marker250 = json.loads((bdir / BEST_BUNDLE_READY_NAME).read_text())
    assert marker250["hash_scope"] == "recursive" and {"tokenizer/surrogate_vocab.json", "lm_config/config.json"} <= set(marker250["files_sha256"])
    metrics = out / "metrics.jsonl"
    metrics.write_text('{"step": 250}\n', encoding="utf-8")
    rec = gcs_sync_best_bundle(bdir, run + "/", 250, metrics, timeout_s=120)
    assert rec["ok"] is True and rec["snapshot_ok"] is True and rec["pointer_ok"] is True and rec["metrics_live_ok"] is True
    assert rec["pointer_existing"] == "absent" and rec["pointer_regression_refused"] is False and rec["step"] == 250
    snap250_uri = str(rec["snapshot_uri"])
    assert snap250_uri == f"{run}/best_snapshots/step_250_{rec['attempt_uid']}" and rec["n_files"] == 6 and rec["n_subdirs"] == 2
    calls = _gcloud_calls(fk["log"])
    _assert_snapshot_ready_last_pointer_after(calls, bdir, run, 250, fk["root"], snap250_uri)
    assert ["storage", "cp", "--no-clobber", str(bdir / "tokenizer" / "surrogate_vocab.json"), f"{snap250_uri}/tokenizer/"] in calls
    assert not any(c[1] == "cp" and c[-1].startswith(f"{run}/best_bundle/") for c in calls), "the mutable best_bundle/ prefix is never written mid-run"
    ptr = _remote_pointer(fk["root"], run)
    assert ptr["step"] == 250 and ptr["gcs_uri"] == snap250_uri and ptr["status"] == "READY" and ptr["attempt_uid"] == rec["attempt_uid"]
    assert ptr["weights_sha256"] == marker250["weights_sha256"] and ptr["weights_file"] == "policy_weights.safetensors"
    assert ptr["ready_sha256"] == hashlib.sha256((bdir / BEST_BUNDLE_READY_NAME).read_bytes()).hexdigest()
    assert ptr["val_composite_score"] == marker250["val_composite_score"]
    assert calls[-1][-1] == f"{run}/metrics_live.jsonl"
    ev = json.loads((fk["root"] / "fakebkt/nav_run/metrics_live.jsonl").read_text().splitlines()[-1])
    assert ev["event"] == "best_bundle_gcs_sync" and ev["ok"] is True and ev["step"] == 250
    snap250 = local(fk, snap250_uri)
    before250 = _tree_bytes(snap250)

    # 2. P1-A: the NEXT best (step 500) fails mid-upload (tokenizer/ group): fail soft, pointer still 250, the partial
    #    attempt prefix has no READY marker. The retry of that SAME step (re-exported, different weights) goes to a NEW
    #    step_500_<uid2>/: zero stale --no-clobber weights, and the partial attempt prefix is never touched again.
    monkeypatch.setenv("FAKE_GCLOUD_FAIL_MATCH", "tokenizer")
    bdir500 = _tiny_ready_bundle(tmp_path / "out500", 500, weights_tag="a")
    rec2 = gcs_sync_best_bundle(bdir500, run, 500, tmp_path / "out500" / "metrics.jsonl", timeout_s=120)
    assert rec2["ok"] is False and rec2["snapshot_ok"] is False and rec2["pointer_ok"] is False and "rc=1" in str(rec2["error"])
    assert rec2["metrics_live_ok"] is True and _remote_pointer(fk["root"], run)["step"] == 250
    part = local(fk, str(rec2["snapshot_uri"]))
    assert (part / "policy_weights.safetensors").read_bytes() == b"w500a" * 512  # the torn attempt's stale weights
    assert not (part / BEST_BUNDLE_READY_NAME).exists()
    part_before = _tree_bytes(part)
    assert verify_best_bundle_ready(snap250)["step"] == 250 and _tree_bytes(snap250) == before250
    monkeypatch.delenv("FAKE_GCLOUD_FAIL_MATCH")
    bdir500 = _tiny_ready_bundle(tmp_path / "out500", 500, weights_tag="b")
    rec2b = gcs_sync_best_bundle(bdir500, run, 500, None, timeout_s=120)
    assert rec2b["ok"] is True and rec2b["attempt_uid"] != rec2["attempt_uid"]
    snap500 = local(fk, str(rec2b["snapshot_uri"]))
    assert (snap500 / "policy_weights.safetensors").read_bytes() == b"w500b" * 512  # fresh weights, never the stale ones
    assert verify_best_bundle_ready(snap500)["step"] == 500 and _remote_pointer(fk["root"], run)["gcs_uri"] == rec2b["snapshot_uri"]
    assert _tree_bytes(part) == part_before
    # 3. GCS healthy: step 750 lands, pointer moves; every earlier published snapshot is intact
    bdir750 = _tiny_ready_bundle(tmp_path / "out750", 750)
    rec3 = gcs_sync_best_bundle(bdir750, run, 750, None, timeout_s=120)
    assert rec3["ok"] is True and _remote_pointer(fk["root"], run)["step"] == 750 and rec3["pointer_existing"] == "present"
    _assert_snapshot_ready_last_pointer_after(_gcloud_calls(fk["log"]), bdir750, run, 750, fk["root"], str(rec3["snapshot_uri"]))
    ptr750 = _remote_pointer(fk["root"], run)
    # 4. P1-B + P1-C: retrying the already-published step 250 (different content, lower score) writes only a new
    #    attempt prefix; step_250_<uid1> stays byte-identical and still passes the exact-file-set check; the pointer
    #    refuses to regress. Replaying an older step at the SAME score, or step 750 itself again, is refused too.
    (bdir / "best_val.json").write_text('{"best_val_step": 999}\n', encoding="utf-8")
    write_best_bundle_ready(bdir, 250, 0.1)
    r4 = gcs_sync_best_bundle(bdir, run, 250, None, timeout_s=120)
    assert r4["ok"] is False and r4["snapshot_ok"] is True and r4["pointer_ok"] is False and r4["pointer_regression_refused"] is True
    assert "pointer_regression_refused" in str(r4["error"]) and r4["snapshot_uri"] != snap250_uri
    assert _tree_bytes(snap250) == before250 and verify_best_bundle_ready(snap250)["step"] == 250
    assert _remote_pointer(fk["root"], run) == ptr750
    older = _tiny_ready_bundle(tmp_path / "out700", 700, score=float(ptr750["val_composite_score"]))
    r5 = gcs_sync_best_bundle(older, run, 700, None, timeout_s=120)
    assert r5["pointer_regression_refused"] is True and _remote_pointer(fk["root"], run) == ptr750
    r6 = gcs_sync_best_bundle(bdir750, run, 750, None, timeout_s=120)  # identical replay of the published step
    assert r6["pointer_regression_refused"] is True and _remote_pointer(fk["root"], run) == ptr750
    assert verify_best_bundle_ready(local(fk, str(r6["snapshot_uri"])))["step"] == 750  # its own fresh prefix only
    # 5. A transient pointer-read error (5xx/auth, not NotFound) never overwrites the pointer, even for a better step
    monkeypatch.setenv("FAKE_GCLOUD_FAIL_VERB", "cat")
    better = _tiny_ready_bundle(tmp_path / "out1000", 1000)
    r7 = gcs_sync_best_bundle(better, run, 1000, None, timeout_s=120)
    assert r7["ok"] is False and r7["snapshot_ok"] is True and r7["pointer_existing"] == "error"
    assert "pointer_read_failed" in str(r7["error"]) and r7["pointer_regression_refused"] is False
    assert _remote_pointer(fk["root"], run) == ptr750
    monkeypatch.delenv("FAKE_GCLOUD_FAIL_VERB")
    r8 = gcs_sync_best_bundle(better, run, 1000, None, timeout_s=120)  # GCS recovered: the better step moves it
    assert r8["ok"] is True and _remote_pointer(fk["root"], run)["step"] == 1000
    # Every published snapshot still verifies; no snapshot was ever written twice
    for r in (rec, rec2b, rec3, r4, r5, r6, r8):
        verify_best_bundle_ready(local(fk, str(r["snapshot_uri"])))
    assert len({r["attempt_uid"] for r in (rec, rec2, rec2b, rec3, r4, r5, r6, r7, r8)}) == 9
    # 6. Remote file-set check: an object planted by a concurrent writer, or an upload that silently lost a file,
    #    blocks READY + pointer; a non-empty "fresh" prefix is refused before any upload
    fkx = _fake_gcloud(tmp_path / "gcsx", monkeypatch)
    monkeypatch.setattr(tnv, "new_snapshot_attempt_uid", lambda: "fixeduid0001")
    fixed = f"{run}/best_snapshots/step_250_fixeduid0001"
    monkeypatch.setenv("FAKE_GCLOUD_PLANT_EXTRA", f"{fixed}/tokenizer/zz_stale.json")
    bx = _tiny_ready_bundle(tmp_path / "outx", 250)
    rx = gcs_sync_best_bundle(bx, run, 250, None, timeout_s=120)
    assert rx["ok"] is False and "extra=['tokenizer/zz_stale.json']" in str(rx["error"])
    assert not (local(fkx, fixed) / BEST_BUNDLE_READY_NAME).exists() and not (fkx["root"] / "fakebkt/nav_run" / BEST_BUNDLE_POINTER_NAME).exists()
    monkeypatch.delenv("FAKE_GCLOUD_PLANT_EXTRA")
    ry = gcs_sync_best_bundle(bx, run, 250, None, timeout_s=120)  # same (forced) uid again: prefix is not fresh
    assert ry["ok"] is False and "already holds" in str(ry["error"])
    monkeypatch.setattr(tnv, "new_snapshot_attempt_uid", lambda: "fixeduid0002")
    monkeypatch.setenv("FAKE_GCLOUD_DROP_MATCH", "lm_config")
    rz = gcs_sync_best_bundle(bx, run, 250, None, timeout_s=120)
    assert rz["ok"] is False and "missing=['lm_config/config.json']" in str(rz["error"])
    assert not (fkx["root"] / "fakebkt/nav_run" / BEST_BUNDLE_POINTER_NAME).exists()
    monkeypatch.delenv("FAKE_GCLOUD_DROP_MATCH")
    monkeypatch.undo()  # restore the real attempt uid (and env) for the rest
    # 7. An existing unparseable pointer may be replaced; the pure guard's ordering rules
    fkp = _fake_gcloud(tmp_path / "gcsp", monkeypatch)
    (fkp["root"] / "fakebkt/nav_run").mkdir(parents=True, exist_ok=True)
    (fkp["root"] / "fakebkt/nav_run" / BEST_BUNDLE_POINTER_NAME).write_text("{not json", encoding="utf-8")
    rp = gcs_sync_best_bundle(_tiny_ready_bundle(tmp_path / "outp", 250), run, 250, None, timeout_s=120)
    assert rp["ok"] is True and rp["pointer_existing"] == "invalid" and _remote_pointer(fkp["root"], run)["step"] == 250
    assert pointer_update_refusal(None, 5, 0.5) is None
    assert pointer_update_refusal({"step": 10, "val_composite_score": 0.6}, 20, 0.5) is not None  # lower score
    assert pointer_update_refusal({"step": 10, "val_composite_score": 0.5}, 10, 0.5) is not None  # same step, same score
    assert pointer_update_refusal({"step": 10, "val_composite_score": 0.5}, 9, 0.5) is not None  # older step, same score
    assert pointer_update_refusal({"step": 10, "val_composite_score": 0.5}, 11, 0.5) is None  # newer step, same score
    assert pointer_update_refusal({"step": 10, "val_composite_score": 0.5}, 2, 0.7) is None  # higher score
    assert pointer_update_refusal({"step": 10, "val_composite_score": 0.5}, 20, float("nan")) is not None
    assert pointer_update_refusal({"step": True, "val_composite_score": 0.9}, 20, 0.5) is None  # unusable existing

    # 8. A hung gcloud is killed at the budget; a missing binary, a non-READY or non-recursive marker, a file set that
    #    differs from the marker, and the old `<run>/best_bundle` destination all fail soft without any upload
    _fake_gcloud(tmp_path / "hang", monkeypatch, FAKE_GCLOUD_SLEEP="60")
    b3 = _tiny_ready_bundle(tmp_path / "hang" / "out", 1000)
    t0 = __import__("time").time()
    r3 = gcs_sync_best_bundle(b3, run, 1000, None, timeout_s=2)
    assert r3["ok"] is False and "timeout" in str(r3["error"]) and __import__("time").time() - t0 < 30
    monkeypatch.setenv("GCLOUD_BIN", str(tmp_path / "no_such_gcloud"))
    assert "FileNotFoundError" in str(gcs_sync_best_bundle(b3, run, 1000, None, timeout_s=10)["error"])
    fk6 = _fake_gcloud(tmp_path / "refuse", monkeypatch)
    (b3 / "tokenizer" / "extra_unlisted.json").write_text("{}\n", encoding="utf-8")
    assert "unlisted" in str(gcs_sync_best_bundle(b3, run, 1000, None, timeout_s=10)["error"])
    write_best_bundle_ready(b3, 1000, 0.5)
    assert gcs_sync_best_bundle(b3, run + "/best_bundle", 1000, None, timeout_s=10)["ok"] is False
    with pytest.raises(ValueError, match="run prefix"):
        check_gcs_best_dst(run + "/best_bundle")
    m = json.loads((b3 / BEST_BUNDLE_READY_NAME).read_text())
    (b3 / BEST_BUNDLE_READY_NAME).write_text(json.dumps({**m, "hash_scope": None}), encoding="utf-8")
    assert "hash_scope" in str(gcs_sync_best_bundle(b3, run, 1000, None, timeout_s=10)["error"])
    mark_best_bundle_writing(b3, 1250)
    assert "WRITING" in str(gcs_sync_best_bundle(b3, run, 1250, None, timeout_s=10)["error"])
    assert not fk6["log"].exists()
    assert BEST_BUNDLE_POINTER_NAME == "best_bundle_pointer.json"


def test_best_bundle_ready_hashes_tokenizer_and_lm_config_recursively(tmp_path: Path) -> None:
    """Audit-7b P1-2: a changed, lost or extra tokenizer/ or lm_config/ file fails the python and both launcher checks."""
    bdir = _tiny_ready_bundle(tmp_path / "b", 250)
    assert verify_best_bundle_ready(bdir)["n_files"] == 6

    def _all_refuse(why: str) -> None:
        with pytest.raises(RuntimeError, match=why):
            verify_best_bundle_ready(bdir)
        for sh in ("orchard_train_nav_vla.sh", "orchard_nav_s2_launch.sh"):
            r = _launcher_verify_best(sh, bdir)
            assert r.returncode != 0, (sh, r.stdout)

    def _all_accept() -> None:
        verify_best_bundle_ready(bdir)
        for sh in ("orchard_train_nav_vla.sh", "orchard_nav_s2_launch.sh"):
            assert _launcher_verify_best(sh, bdir).returncode == 0, sh

    _all_accept()
    tok = bdir / "tokenizer" / "surrogate_vocab.json"
    good = tok.read_bytes()
    tok.write_text('{"vocab_size": 8}\n', encoding="utf-8")  # changed tokenizer
    _all_refuse("sha256")
    tok.write_bytes(good)
    _all_accept()
    aside = tmp_path / "aside"
    aside.mkdir()
    os.replace(bdir / "lm_config" / "config.json", aside / "config.json")  # lost lm_config file (moved, not deleted)
    _all_refuse("missing")
    os.replace(aside / "config.json", bdir / "lm_config" / "config.json")
    _all_accept()
    (bdir / "tokenizer" / "added.json").write_text("{}\n", encoding="utf-8")  # unlisted extra file
    _all_refuse("unlisted")
    os.replace(bdir / "tokenizer" / "added.json", aside / "added.json")
    _all_accept()
    (bdir / "tokenizer" / "partial.json.tmp").write_text("x", encoding="utf-8")  # audit-7c P2-A: *.tmp is NOT exempt
    _all_refuse("unlisted")
    os.replace(bdir / "tokenizer" / "partial.json.tmp", aside / "partial.json.tmp")
    _all_accept()


def _qwen_v4_cli_cmd(shards: Path, out_dir: Path, num_workers: int, extra: Sequence[str]) -> List[str]:
    return [
        sys.executable, "-m", "torch.distributed.run", "--nproc_per_node=2", f"--master_port={_find_free_port()}",
        str(WORK_DIR / "train_nav_vla.py"), "--arm", "N0", "--backbone-type", "qwen35", "--sharding", "fsdp2",
        "--shard-dir", str(shards), "--split-manifest", str(G4_MANIFEST), "--exclude-scenes", "calScene",
        "--out-dir", str(out_dir), "--trainable-scope", "full", "--factorized-stop-head", "--subgoal-cond-move",
        "--drop-prev-action", "--proprio-mode", "none", "--balanced-batch-quota", "1,1,1,1", "--history-mode", "hybrid_4g4r",
        "--steps", "2", "--batch-size", "2", "--grad-accum", "2", "--history-frames", "4", "--image-size", "64",
        "--head-dim", "64", "--head-num-heads", "4", "--num-workers", str(num_workers), "--tiny",
        "--stop-radius-m", "1.0", "--no-stop-uses-polar-cond", "--use-rem-dist-head", "--rem-dist-weight", "0.5",
        "--stop-label-smoothing", "0.05", "--val-every", "1", *extra,
    ]


def test_train_cli_fsdp2_2rank_gcs_best_sync_and_transient_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shards = _v4_cli_shards(tmp_path / "shards")
    run = "gs://fakebkt/nav_cli"
    # 1. Healthy GCS, num_workers=0: one immutable snapshot per new best (READY last, then the pointer); the pointer
    #    names the final best and its snapshot equals the final local best_bundle byte-for-byte
    fk = _fake_gcloud(tmp_path / "ok", monkeypatch)
    out_dir = tmp_path / "ok" / "train_out"
    res = _run_cli(_qwen_v4_cli_cmd(shards, out_dir, 0, ["--gcs-best-dst", run]))
    assert res.returncode == 0, f"rc={res.returncode}\nSTDOUT:\n{res.stdout[-3000:]}\nSTDERR:\n{res.stderr[-3000:]}"
    summary = json.loads((out_dir / "run_summary.json").read_text(encoding="utf-8"))
    best_steps = [h["step"] for h in summary["val_history"] if h["is_best"]]
    syncs = summary["gcs_best_syncs"]
    assert best_steps and len(syncs) == len(best_steps) and all(s["ok"] and s["pointer_ok"] and s["metrics_live_ok"] for s in syncs)
    assert [s["step"] for s in syncs] == best_steps
    assert [s["snapshot_uri"] for s in syncs] == [f"{run}/best_snapshots/step_{st}_{s['attempt_uid']}" for st, s in zip(best_steps, syncs)]
    assert all(re.fullmatch(r"[0-9a-f]{12}", s["attempt_uid"]) for s in syncs) and len({s["attempt_uid"] for s in syncs}) == len(syncs)
    assert summary["crash_and_sharing"]["faulthandler"] is True and summary["crash_and_sharing"]["num_workers"] == 0
    assert summary["gcs_best_dst"] == run
    calls = _gcloud_calls(fk["log"])
    _assert_snapshot_ready_last_pointer_after(calls, out_dir / "best_bundle", run, best_steps[-1], fk["root"], syncs[-1]["snapshot_uri"])
    for st, sy in zip(best_steps, syncs):  # every earlier snapshot stays complete and verifiable
        assert verify_best_bundle_ready(fk["root"] / sy["snapshot_uri"][len("gs://"):])["step"] == st
    ptr = _remote_pointer(fk["root"], run)
    assert ptr["step"] == summary["best_val_step"] == best_steps[-1]
    assert ptr["weights_sha256"] == verify_best_bundle_ready(out_dir / "best_bundle")["weights_sha256"]
    assert ptr["gcs_uri"] == syncs[-1]["snapshot_uri"] and ptr["attempt_uid"] == syncs[-1]["attempt_uid"]
    assert not any(c[-1].startswith(f"{run}/best_bundle/") for c in calls)
    ev = [json.loads(ln) for ln in (out_dir / "metrics.jsonl").read_text().splitlines() if "best_bundle_gcs_sync" in ln]
    assert len(ev) == len(best_steps) and all(e["ok"] is True and e["dst"] == run for e in ev)
    live = (fk["root"] / "fakebkt/nav_cli/metrics_live.jsonl").read_text()
    assert '"event": "best_bundle_gcs_sync"' in live
    start = json.loads(next(ln for ln in res.stdout.splitlines() if ln.startswith('{"event": "train_start"')))
    assert start["crash_and_sharing"]["faulthandler"] is True and "/dev/shm" in start["disk_free_gib"]
    assert all("disk_free_gib" in h for h in summary["val_history"])

    # 2. Transient GCS failure (first gcloud call fails), num_workers=2: training still completes, sync fails soft,
    #    workers use the file_system sharing strategy
    fk2 = _fake_gcloud(tmp_path / "flaky", monkeypatch, FAKE_GCLOUD_FAIL_FIRST="1")
    out2 = tmp_path / "flaky" / "train_out"
    res2 = _run_cli(_qwen_v4_cli_cmd(shards, out2, 2, ["--gcs-best-dst", run]))
    assert res2.returncode == 0, f"rc={res2.returncode}\nSTDOUT:\n{res2.stdout[-3000:]}\nSTDERR:\n{res2.stderr[-3000:]}"
    s2 = json.loads((out2 / "run_summary.json").read_text(encoding="utf-8"))
    assert (out2 / "TRAIN_COMPLETE").is_file() and s2["gcs_best_syncs"][0]["ok"] is False
    assert all(s["ok"] for s in s2["gcs_best_syncs"][1:])
    assert s2["crash_and_sharing"]["sharing_strategy"] == "file_system" and s2["crash_and_sharing"]["num_workers"] == 2
    assert "[WARN] best_bundle GCS sync failed" in res2.stdout
    verify_best_bundle_ready(out2 / "best_bundle")
    _gcloud_calls(fk2["log"])
    # 3. The old mutable `<run>/best_bundle` destination is refused at argument parsing
    res3 = _run_cli(_qwen_v4_cli_cmd(shards, tmp_path / "bad_dst", 0, ["--gcs-best-dst", run + "/best_bundle"]))
    assert res3.returncode != 0 and "run prefix" in res3.stderr


def test_training_launchers_v4_num_workers_zero_and_gcs_best_dst_wiring(tmp_path: Path) -> None:
    s2b = tmp_path / "s2bundle"
    s2b.mkdir()
    (s2b / "model_config.json").write_text("{}", encoding="utf-8")
    da3 = tmp_path / "da3"
    da3.mkdir()
    s2env = {"LOCAL_S2_BUNDLE_DIR": str(s2b), "DA3_SRC_DIR": str(da3), "DA3_DEPS_DIR": str(da3)}
    cases = (("orchard_train_nav_vla.sh", {}, ["N0", "5", "17"], 0, "nav_e2e_N0_v4_10pct_s17_k5_j777"),
             ("orchard_nav_s2_launch.sh", s2env, ["5", "17"], 5, "nav_e2e_V2_s2bridge_v4_10pct_s17_k5_j777"))
    for sh, env0, argv, ok_rc, run_id in cases:
        src = (WORK_DIR / sh).read_text(encoding="utf-8")
        assert "df -h /dev/shm /tmp" in src and 'V4_FLAGS+=(--gcs-best-dst "${GCS_DST}")' in src
        tag = sh.split("_")[1]
        # v4 default: --num-workers 0 and --gcs-best-dst <GCS_DST> (the run prefix; snapshots + pointer go under it)
        r, a = _launcher_dry_run(tmp_path / f"{tag}_v4", sh, {**env0, "NAV_RECIPE": "v4"}, argv)
        assert r.returncode == ok_rc, r.stderr[-3000:]
        tok = a.split()
        assert "--num-workers 0" in a and tok[tok.index("--gcs-best-dst") + 1] == f"gs://cmu-gpucloud-jjyeung/nav_e2e_vla/{run_id}", a
        # explicit GCS_DST + NUM_WORKERS win
        r, a = _launcher_dry_run(tmp_path / f"{tag}_v4dst", sh, {**env0, "NAV_RECIPE": "v4", "GCS_DST": "gs://b/x", "NUM_WORKERS": "2"}, argv)
        tok = a.split()
        assert r.returncode == ok_rc and tok[tok.index("--gcs-best-dst") + 1] == "gs://b/x" and "--num-workers 2" in a, a
        # SKIP_GCS_UPLOAD=1: no mid-run sync flag; workers still 0
        r, a = _launcher_dry_run(tmp_path / f"{tag}_v4skip", sh, {**env0, "NAV_RECIPE": "v4", "SKIP_GCS_UPLOAD": "1"}, argv)
        assert r.returncode == ok_rc and "--gcs-best-dst" not in a and "--num-workers 0" in a, a
        # v3: byte-identical (neither flag)
        r, a = _launcher_dry_run(tmp_path / f"{tag}_v3", sh, dict(env0), argv)
        assert r.returncode == ok_rc and "--gcs-best-dst" not in a and "--num-workers" not in a, a
        # bad NUM_WORKERS refuses
        r, _ = _launcher_dry_run(tmp_path / f"{tag}_bad", sh, {**env0, "NAV_RECIPE": "v4", "NUM_WORKERS": "two"}, argv)
        assert r.returncode == 2 and "NUM_WORKERS must be a non-negative integer" in r.stderr


# ============================================================================ 13. Astra re-audit #7b fixes


def test_trace_population_bound_to_frozen_84_ids_unique_and_unbypassable(fake: Dict[str, Path]) -> None:  # noqa: F811
    """P0-1: a trace needs unique ids from the frozen 84 train_cal_dev ids, in every mode (manifest gate, loaded
    episodes, single worker, shards, merge), with no test-only bypass."""
    cal_bytes = CAL_MANIFEST.read_bytes()
    assert hashlib.sha256(cal_bytes).hexdigest() == evm.TRAIN_CAL_DEV_MANIFEST_SHA256
    sp = json.loads(cal_bytes)["splits"]["train_cal_dev"]
    assert list(evm.TRAIN_CAL_DEV_EPISODE_ID_ORDER) == sp["episode_ids"] and len(evm.TRAIN_CAL_DEV_EPISODE_IDS) == 84
    assert evm.ordered_id_sha256(evm.TRAIN_CAL_DEV_EPISODE_ID_ORDER) == evm.TRAIN_CAL_DEV_ORDERED_ID_SHA256 == sp["ordered_id_sha256"]
    cal = json.loads(cal_bytes)
    evm.assert_trace_allowed(cal, "train_cal_dev")
    entry = dict(cal["splits"]["train_cal_dev"])
    for ids, why in ((entry["episode_ids"] + [entry["episode_ids"][0]], "duplicate episode_ids"),
                     ([entry["episode_ids"][0]] * 3, "duplicate episode_ids"),
                     (entry["episode_ids"][:83] + ["99999"], "outside the frozen 84"),
                     (["1", "2", "3"], "outside the frozen 84"),
                     ([], "episode_ids missing"), (None, "episode_ids missing")):
        m = {"splits": {"train_cal_dev": {**entry, "episode_ids": ids}}}
        with pytest.raises(ValueError, match="only allowed") as ei:
            evm.assert_trace_allowed(m, "train_cal_dev")
        assert why in str(ei.value), (ids, str(ei.value))
    evm.assert_trace_episode_ids_allowed(list(evm.TRAIN_CAL_DEV_EPISODE_ID_ORDER[:5]))
    with pytest.raises(ValueError, match="frozen train_cal_dev episodes"):
        evm.assert_trace_episode_ids_allowed(["7430", "7430"])
    info = evm.trace_population_info(evm.TRAIN_CAL_DEV_EPISODE_ID_ORDER)
    assert info["is_full_frozen_train_cal_dev"] is True and info["n_episodes"] == 84
    assert evm.trace_population_info(evm.TRAIN_CAL_DEV_EPISODE_ID_ORDER[:7])["is_full_frozen_train_cal_dev"] is False

    # CLI: duplicate ids (single worker repeating one allowed id, or a repeated id across shards) and an id outside the
    # frozen 84 are refused before any worker / simulator / output, in single, sharded and merge modes
    _fake_train_split(fake)
    real = _fake_real_ids(fake)
    n_start = lambda: fake["log"].read_text().count("WORKER_START") if fake["log"].is_file() else 0  # noqa: E731
    before = n_start()
    for ids, why in (([real[0]] * 3, "duplicate episode_ids"), (real + [real[1]], "duplicate episode_ids"),
                     (real[:-1] + ["99999"], "outside the frozen 84")):
        man = _calib_manifest(fake, ids=ids)
        out = fake["tmp"] / f"refused_ids_{len(ids)}_{why[:3]}"
        for extra in ((), ("--worker-idx", "0", "--num-workers", "2"), ("--worker-idx", "1", "--num-workers", "2")):
            r = _run_eval(fake, out, "--split-key", "train_cal_dev", "--split-manifest", str(man), "--trace-stop-curve",
                          *extra, check=False)
            assert r.returncode != 0 and "only allowed" in r.stderr and why in r.stderr, (ids, extra, r.stderr[-1500:])
        r = _run_eval(fake, out, "--split-key", "train_cal_dev", "--split-manifest", str(man), "--merge-only",
                      "--num-workers", "2", "--trace-stop-curve", check=False)
        assert r.returncode != 0 and why in r.stderr, r.stderr[-1500:]
        assert not out.exists()
    assert n_start() == before, "no policy worker may start for a refused trace"
    # The same refusals hold for an untraced merge of traced shards (the merge reads trace_stop_curve from the shards)
    man = _calib_manifest(fake)
    good = fake["tmp"] / "trace_ids_ok"
    _run_eval(fake, good, "--split-key", "train_cal_dev", "--split-manifest", str(man), "--trace-stop-curve")
    s1 = json.loads((good / "eval_summary.json").read_text())
    assert s1["trace_population"]["n_episodes"] == len(real) and s1["trace_population"]["is_full_frozen_train_cal_dev"] is False
    assert s1["trace_population"]["frozen_ordered_id_sha256"] == evm.TRAIN_CAL_DEV_ORDERED_ID_SHA256
    good2 = fake["tmp"] / "trace_ids_ok_sharded"
    for w in range(2):
        _run_eval(fake, good2, "--split-key", "train_cal_dev", "--split-manifest", str(man), "--worker-idx", str(w),
                  "--num-workers", "2", "--trace-stop-curve")
    _run_eval(fake, good2, "--split-key", "train_cal_dev", "--split-manifest", str(man), "--merge-only", "--num-workers", "2")
    s2 = json.loads((good2 / "summary.json").read_text())
    assert s2["trace_stop_curve"] is True and s2["trace_population"]["ordered_id_sha256"] == evm.ordered_id_sha256(real)


def test_merge_fails_closed_when_shards_omit_or_null_the_effective_stop_rule(fake: Dict[str, Path]) -> None:  # noqa: F811
    """P0-3: all shards omitting `worker_ready` (or nulling the same STOP field) can no longer merge as 'equal'."""
    from nav_policy_worker import apply_stop_overrides
    from test_nav_eval_orchard import _shard_all

    eff = apply_stop_overrides(NavPolicyConfig())
    assert evm.worker_ready_stop_rule_problems([{"worker_idx": 0, "worker_ready": dict(eff)}]) == []
    assert all(k in eff for k in evm.REQUIRED_READY_STOP_KEYS)
    out = fake["tmp"] / "nullrule"
    _shard_all(fake, out, 2)
    base = {w: json.loads((out / f"w{w}_meta.json").read_text()) for w in (0, 1)}
    for w in (0, 1):  # the (fake) worker reports its effective STOP rule exactly like nav_policy_worker
        for k in evm.REQUIRED_READY_STOP_KEYS:
            assert base[w]["worker_ready"][k] is not None, (w, k)

    def _merge_with(mut) -> subprocess.CompletedProcess:  # noqa: ANN001
        for w in (0, 1):
            m = json.loads(json.dumps(base[w]))
            mut(m)
            (out / f"w{w}_meta.json").write_text(json.dumps(m) + "\n", encoding="utf-8")
        return _run_eval(fake, out, "--merge-only", "--num-workers", "2", check=False)

    def _set_ready(val):  # noqa: ANN001, ANN202
        return lambda m: m.__setitem__("worker_ready", val)

    def _null(*keys: str):  # noqa: ANN202
        return lambda m: m["worker_ready"].update({k: None for k in keys})

    def _pop(*keys: str):  # noqa: ANN202
        return lambda m: [m["worker_ready"].pop(k, None) for k in keys]

    cases = [
        (lambda m: m.pop("worker_ready"), "worker_ready missing or empty"),
        (_set_ready(None), "worker_ready missing or empty"),
        (_set_ready({}), "worker_ready missing or empty"),
        (_null("stop_decision_mode"), "stop_decision_mode"),
        (_null("suppress_stop"), "suppress_stop"),
        (_null("uses_threshold_rule"), "uses_threshold_rule"),
        (_pop("stop_decision_mode", "suppress_stop", "uses_threshold_rule"), "stop_decision_mode"),
        (lambda m: m["worker_ready"].update(uses_threshold_rule=True, stop_threshold=None), "stop_threshold"),
        (lambda m: m["worker_ready"].update(uses_threshold_rule=True, stop_decision_mode="rem_dist", stop_rem_dist_m=None),
         "stop_rem_dist_m"),
        (lambda m: m["worker_ready"].update(stop_decision_mode="bogus"), "not in"),
    ]
    for mut, why in cases:
        r = _merge_with(mut)
        assert r.returncode != 0 and "MERGE_FAILED" in r.stderr and why in r.stderr, (why, r.stderr[-2000:])
        assert not (out / "summary.json").exists()
    # A suppressed calibration trace legitimately has stop_threshold=None (tau = inf): accepted
    r = _merge_with(lambda m: m["worker_ready"].update(uses_threshold_rule=True, suppress_stop=True, stop_threshold=None))
    assert r.returncode == 0, r.stderr[-2000:]
    # Restore and merge; a single-shard merge is held to the same rule
    _merge_with(lambda m: None)
    _run_eval(fake, out, "--merge-only", "--num-workers", "2")
    one = fake["tmp"] / "nullrule1"
    _shard_all(fake, one, 1)
    m0 = json.loads((one / "w0_meta.json").read_text())
    m0["worker_ready"] = None
    (one / "w0_meta.json").write_text(json.dumps(m0) + "\n", encoding="utf-8")
    r = _run_eval(fake, one, "--merge-only", "--num-workers", "1", check=False)
    assert r.returncode != 0 and "worker_ready missing" in r.stderr and not (one / "summary.json").exists()


def test_nan_aux_polar_validation_is_non_finite_and_never_best() -> None:
    """P1-4: finite action / STOP logits with a NaN or Inf aux_polar prediction can never win is_best."""

    class _DS:
        def __getitem__(self, i: int) -> Dict[str, object]:
            it = SyntheticCausalNavDataset(num_samples=8, history_frames=4, image_size=64)[i % 8]
            it["action_gt"] = torch.tensor(i % 4)
            it["rem_dist_m"] = torch.tensor(float(i) * 0.3)
            return it

    class _Pol(nn.Module):
        def __init__(self, bad: Optional[float], flat: bool) -> None:
            super().__init__()
            self.bad, self.flat = bad, flat
            self.lin = nn.Linear(1, 1)

        def forward(self, rgb_history, frame_mask, instructions, proprio):  # noqa: ANN001
            n = rgb_history.shape[0]
            pol = torch.zeros(n, AUX_POLAR_DIM)
            if self.bad is not None:
                pol[0, 1] = self.bad
            al = torch.zeros(n, 4)
            if self.flat:
                return {"action_logits": al, "aux_polar": pol}
            return {"stop_logit": torch.linspace(3.0, -3.0, n), "move_logits": torch.zeros(n, 3), "action_logits": al,
                    "pred_rem_dist_m": torch.full((n,), 0.5), "aux_polar": pol}

    for flat in (False, True):
        good = run_open_loop_validation(_Pol(None, flat), _DS(), list(range(7)), 3, 0, 1, torch.device("cpu"))
        assert good is not None and good["val_all_finite"] is True and select_is_best(good, None), flat
        for bad in (float("nan"), float("inf")):
            m = run_open_loop_validation(_Pol(bad, flat), _DS(), list(range(7)), 3, 0, 1, torch.device("cpu"))
            assert m is not None and m["val_all_finite"] is False and m["val_composite_score"] == float("-inf"), (flat, bad)
            assert not select_is_best(m, None) and not select_is_best(m, good)
        # no aux_polar output at all (polar head disabled) is fine
        nop = _Pol(None, flat)
        orig = nop.forward
        nop.forward = lambda **kw: {k: v for k, v in orig(**kw).items() if k != "aux_polar"}  # type: ignore[method-assign]
        assert run_open_loop_validation(nop, _DS(), list(range(7)), 3, 0, 1, torch.device("cpu"))["val_all_finite"] is True


def test_process_group_timeout_is_30_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    """New P1: rank-0 export + hashing + a 300 s GCS snapshot can never trip the (10-min default) NCCL watchdog."""
    import datetime

    import train_nav_vla as tnv

    assert tnv.DIST_PG_TIMEOUT == datetime.timedelta(minutes=30)
    seen: Dict[str, object] = {}
    monkeypatch.setattr(tnv.dist, "init_process_group", lambda **kw: seen.update(kw))
    tnv.init_default_process_group("nccl")
    assert seen == {"backend": "nccl", "timeout": datetime.timedelta(minutes=30)}
    src = (WORK_DIR / "train_nav_vla.py").read_text(encoding="utf-8")
    assert src.count("dist.init_process_group(") == 1 and "init_default_process_group(backend)" in src
    assert "deepspeed.init_distributed(timeout=DIST_PG_TIMEOUT)" in src
    # The real gloo group in this process gets the 30-minute timeout too
    monkeypatch.undo()
    monkeypatch.setenv("MASTER_ADDR", "127.0.0.1")
    monkeypatch.setenv("MASTER_PORT", str(_find_free_port()))
    monkeypatch.setenv("RANK", "0")
    monkeypatch.setenv("WORLD_SIZE", "1")
    if not tnv.dist.is_initialized():
        tnv.init_default_process_group("gloo")
        try:
            from torch.distributed.distributed_c10d import _get_default_group

            opts = getattr(_get_default_group(), "options", None)
            if opts is not None and hasattr(opts, "_timeout"):
                assert opts._timeout == datetime.timedelta(minutes=30)
        finally:
            tnv.dist.destroy_process_group()


def test_explicit_training_stop_threshold_survives_cold_reload(tmp_path: Path) -> None:
    """New P1: `--stop-threshold` on the training CLI stores stop_threshold_explicit=True, so a flat bundle keeps the
    threshold rule after reload without an eval override; omitting it keeps the v3 argmax."""
    from train_nav_vla import parse_args

    a = parse_args(["--out-dir", str(tmp_path / "x"), "--stop-threshold", "0.35"])
    assert a.stop_threshold == 0.35 and a.stop_threshold_explicit is True
    d = parse_args(["--out-dir", str(tmp_path / "x")])
    assert d.stop_threshold == 0.5 and d.stop_threshold_explicit is False
    assert parse_args(["--out-dir", str(tmp_path / "x"), "--stop-threshold", "0.5"]).stop_threshold_explicit is True
    with pytest.raises(SystemExit):
        parse_args(["--out-dir", str(tmp_path / "x"), "--stop-threshold", "1.5"])
    with pytest.raises(SystemExit):
        parse_args(["--out-dir", str(tmp_path / "x"), "--gcs-best-dst", "gs://b/run/best_bundle"])
    assert parse_args(["--out-dir", str(tmp_path / "x"), "--gcs-best-dst", "gs://b/run/"]).gcs_best_dst == "gs://b/run"

    shards = _v4_cli_shards(tmp_path / "shards")
    for tag, extra, want_explicit in (("explicit", ["--stop-threshold", "0.35"], True), ("default", [], False)):
        out_dir = tmp_path / f"flat_{tag}"
        cmd = [
            sys.executable, str(WORK_DIR / "train_nav_vla.py"), "--arm", "N0", "--backbone-type", "qwen35",
            "--sharding", "none", "--shard-dir", str(shards), "--split-manifest", str(G4_MANIFEST),
            "--exclude-scenes", "calScene", "--out-dir", str(out_dir), "--trainable-scope", "full", "--drop-prev-action",
            "--proprio-mode", "none", "--history-mode", "hybrid_4g4r", "--steps", "1", "--batch-size", "2",
            "--grad-accum", "1", "--history-frames", "4", "--image-size", "64", "--head-dim", "64",
            "--head-num-heads", "4", "--num-workers", "0", "--tiny", *extra,
        ]
        res = _run_cli(cmd)
        assert res.returncode == 0, f"rc={res.returncode}\nSTDOUT:\n{res.stdout[-3000:]}\nSTDERR:\n{res.stderr[-3000:]}"
        summary = json.loads((out_dir / "run_summary.json").read_text(encoding="utf-8"))
        assert summary["stop_threshold_explicit"] is want_explicit
        rel, _ = load_nav_policy_bundle(out_dir / "final_bundle", device="cpu", param_dtype=torch.float32)
        assert not rel.cfg.factorized_stop_head
        assert rel.cfg.stop_threshold_explicit is want_explicit
        assert uses_stop_threshold_rule(rel.cfg) is want_explicit
        if want_explicit:
            assert abs(rel.cfg.stop_threshold - 0.35) < 1e-9


def test_nondefault_radius_osr_on_no_crossing_episode_uses_trace_minimum() -> None:
    """New P1: a no-crossing rollout whose closest approach is 4 m has OSR 1 on a 5 m curve (stored 3 m OSR is 0)."""
    trace = [[i, 0.01, None, d, 0.25 * i] for i, d in enumerate([9.0, 7.0, 5.5, 4.0, 4.5, 6.0])]
    row = {"stop_trace": trace, "stop_trace_shortest_m": 9.0, "shortest_m": 9.0, "NE": 6.5, "OSR": 0.0, "steps": 6}
    c5 = evm.compute_stop_calibration_curve([row], radius_m=5.0)
    e5 = next(e for e in c5["stop_prob"] if abs(e["tau"] - 0.5) < 1e-9)
    assert e5["stop_rate"] == 0.0 and e5["OSR"] == 1.0 and e5["SR"] == 0.0 and e5["NE"] == 6.5
    c3 = evm.compute_stop_calibration_curve([row], radius_m=3.0)
    assert next(e for e in c3["stop_prob"] if abs(e["tau"] - 0.5) < 1e-9)["OSR"] == 0.0
    # The final position (NE) counts too: closest approach only at the end
    row2 = {**row, "stop_trace": [[i, 0.01, None, d, 0.0] for i, d in enumerate([9.0, 8.0])], "NE": 4.0}
    assert next(e for e in evm.compute_stop_calibration_curve([row2], radius_m=5.0)["stop_prob"] if abs(e["tau"] - 0.5) < 1e-9)["OSR"] == 1.0
    # With a crossing the prefix minimum at the given radius still applies
    tr3 = [[0, 0.01, None, 9.0, 0.0], [1, 0.01, None, 4.0, 0.25], [2, 0.9, None, 6.0, 0.5], [3, 0.01, None, 1.0, 0.75]]
    row3 = {"stop_trace": tr3, "stop_trace_shortest_m": 9.0, "shortest_m": 9.0, "NE": 1.0, "OSR": 1.0, "steps": 4}
    e = next(x for x in evm.compute_stop_calibration_curve([row3], radius_m=5.0)["stop_prob"] if abs(x["tau"] - 0.5) < 1e-9)
    assert e["stop_rate"] == 1.0 and e["OSR"] == 1.0 and e["NE"] == 6.0 and e["SR"] == 0.0


def _launcher_publish_best(script: str, bundle: Path, dst: str, fakebin: Path) -> subprocess.CompletedProcess:
    """Run the launcher's own `publish_best_bundle` shell function (extracted verbatim) with a fake `gcloud` in PATH."""
    src = (WORK_DIR / script).read_text(encoding="utf-8")
    start = src.index("publish_best_bundle() {")
    end = src.index("\n}\n", start) + len("\n}\n")
    prog = "set -euo pipefail\n" + src[start:end] + 'publish_best_bundle "$1" "$2"\n'
    env = {**os.environ, "PATH": f"{fakebin}{os.pathsep}{os.environ.get('PATH', '')}", "PYTHON_BIN": sys.executable}
    return subprocess.run(["bash", "-c", prog, "publish", str(bundle), dst], env=env, capture_output=True, text=True, timeout=120)


def test_end_of_run_best_bundle_upload_ready_last_after_writing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both training launchers publish best_bundle/ as WRITING marker -> exactly the READY payload files -> remote
    `ls -r` set equality -> READY LAST; a failed upload or a stale extra remote object leaves WRITING (never an older
    READY next to half-replaced blobs, never READY over a mismatched prefix)."""
    for sh in ("orchard_train_nav_vla.sh", "orchard_nav_s2_launch.sh"):
        fk = _fake_gcloud(tmp_path / f"gcs_{sh}", monkeypatch)
        fakebin = tmp_path / f"bin_{sh}"
        fakebin.mkdir()
        (fakebin / "gcloud").write_text(f'#!/usr/bin/env bash\nexec {os.environ["GCLOUD_BIN"]} "$@"\n', encoding="utf-8")
        (fakebin / "gcloud").chmod(0o755)
        run = "gs://fakebkt/endrun"
        old = _tiny_ready_bundle(tmp_path / f"old_{sh}", 250)
        r = _launcher_publish_best(sh, old, f"{run}/best_bundle", fakebin)
        assert r.returncode == 0, r.stderr[-2000:]
        remote = fk["root"] / "fakebkt/endrun/best_bundle"
        assert verify_best_bundle_ready(remote)["step"] == 250
        calls = _gcloud_calls(fk["log"])
        assert calls[0][-1] == f"{run}/best_bundle/{BEST_BUNDLE_READY_NAME}" and calls[0][-2].endswith("_best_bundle_writing.json")
        assert calls[-1][-2:] == [str(old / BEST_BUNDLE_READY_NAME), f"{run}/best_bundle/{BEST_BUNDLE_READY_NAME}"]
        assert ["storage", "cp", str(old / "tokenizer" / "surrogate_vocab.json"), f"{run}/best_bundle/tokenizer/surrogate_vocab.json"] in calls
        assert not any("-r" in c and c[1] == "cp" for c in calls), "exact payload files only, never a recursive copy"
        assert ["storage", "ls", "-r", f"{run}/best_bundle/"] in calls
        # A retry with new weights whose weights upload fails: the remote marker is WRITING, never the old READY
        new = _tiny_ready_bundle(tmp_path / f"new_{sh}", 500)
        monkeypatch.setenv("FAKE_GCLOUD_FAIL_MATCH", "policy_weights")
        r = _launcher_publish_best(sh, new, f"{run}/best_bundle", fakebin)
        assert r.returncode != 0
        assert json.loads((remote / BEST_BUNDLE_READY_NAME).read_text())["status"] == "WRITING"
        with pytest.raises(RuntimeError, match="WRITING"):
            verify_best_bundle_ready(remote)
        monkeypatch.delenv("FAKE_GCLOUD_FAIL_MATCH")
        assert _launcher_publish_best(sh, new, f"{run}/best_bundle", fakebin).returncode == 0
        assert verify_best_bundle_ready(remote)["step"] == 500
        # Audit-7c P1-F: an object left in the remote best_bundle/ prefix by an earlier export (not in this READY
        # payload) fails the publish CLOSED: WRITING stays, READY is never uploaded, non-zero return
        (remote / "tokenizer" / "stale_from_old_export.json").write_text("{}", encoding="utf-8")
        newer = _tiny_ready_bundle(tmp_path / f"newer_{sh}", 750)
        n_calls = len(_gcloud_calls(fk["log"]))
        r = _launcher_publish_best(sh, newer, f"{run}/best_bundle", fakebin)
        assert r.returncode != 0 and "extra=['tokenizer/stale_from_old_export.json']" in r.stderr, r.stderr[-2000:]
        assert "WRITING marker left in place" in r.stderr
        assert json.loads((remote / BEST_BUNDLE_READY_NAME).read_text())["status"] == "WRITING"
        with pytest.raises(RuntimeError, match="WRITING"):
            verify_best_bundle_ready(remote)
        tail = _gcloud_calls(fk["log"])[n_calls:]
        assert tail[0][-1] == f"{run}/best_bundle/{BEST_BUNDLE_READY_NAME}" and tail[0][-2].endswith("_best_bundle_writing.json")
        assert tail[-1][:3] == ["storage", "ls", "-r"], "READY is never uploaded after a failed remote set check"
        assert not any(c[-2] == str(newer / BEST_BUNDLE_READY_NAME) for c in tail if c[1] == "cp")
        # A local stray nested *.tmp is not exempt: the launcher check refuses the bundle before any upload
        (newer / "tokenizer" / "junk.tmp").write_text("x", encoding="utf-8")
        rv = _launcher_verify_best(sh, newer)
        assert rv.returncode != 0 and "unlisted=['tokenizer/junk.tmp']" in rv.stderr, rv.stderr[-2000:]


def _eval_best_bundle(root: Path, step: int) -> Path:
    """Fake N0 best bundle (the eval launcher sandbox's file set) + best_val.json + a recursive READY marker."""
    b = root
    (b / "tokenizer").mkdir(parents=True, exist_ok=True)
    (b / "nav_policy_config.json").write_text("{}", encoding="utf-8")
    (b / "dtype_manifest.json").write_text('{"weights_file": "policy_weights.safetensors"}', encoding="utf-8")
    (b / "policy_weights.safetensors").write_bytes(b"\0" * 4096)
    (b / "tokenizer" / "surrogate_vocab.json").write_text('{"vocab_size": 64}', encoding="utf-8")
    (b / "best_val.json").write_text(json.dumps({"best_val_step": step}) + "\n", encoding="utf-8")
    write_best_bundle_ready(b, step, 0.5)
    return b


def test_eval_launcher_best_bundle_ready_gate_and_pointer(fake: Dict[str, Path]) -> None:  # noqa: F811
    """orchard_eval_nav_launch.sh verifies BEST_BUNDLE_READY.json (status + recursive sha256 + exact file set, and the
    pointer's weights / READY sha256) BEFORE any eval worker starts; best_bundle_pointer.json resolves to its snapshot."""
    sb = _launcher_sandbox(fake)
    gcs = sb["gcs"]  # type: ignore[assignment]
    run_rel = Path("bkt/nav_e2e_vla/nav_e2e_N0_fake_v4_k2500_j9")
    snap = _eval_best_bundle(gcs / run_rel / "best_snapshots" / "step_250", 250)  # type: ignore[operator]
    ready_raw = (snap / BEST_BUNDLE_READY_NAME).read_bytes()
    marker = json.loads(ready_raw)
    ptr = {"schema": "nav_best_bundle_pointer_v1", "status": "READY", "step": 250,
           "gcs_uri": f"gs://{run_rel}/best_snapshots/step_250", "weights_file": marker["weights_file"],
           "weights_sha256": marker["weights_sha256"], "ready_sha256": hashlib.sha256(ready_raw).hexdigest()}
    ptr_path = gcs / run_rel / "best_bundle_pointer.json"  # type: ignore[operator]
    ptr_path.write_text(json.dumps(ptr), encoding="utf-8")
    n_start = lambda: fake["log"].read_text().count("WORKER_START") if fake["log"].is_file() else 0  # noqa: E731
    n_run = [0]

    def _launch(**kw: str) -> subprocess.CompletedProcess:  # fresh WORK_ROOT + job id per launch (no stale staging)
        n_run[0] += 1
        return _run_launcher(sb, WORK_ROOT=str(fake["tmp"] / f"work_gate{n_run[0]}"), SLURM_JOB_ID=str(5000 + n_run[0]),
                             MAX_EPISODES="2", **kw)

    # 1. Pointer -> snapshot: verified and evaluated
    r = _launch(GCS_BUNDLE_URI=f"gs://{run_rel}/best_bundle_pointer.json")
    assert r.returncode == 0, f"rc={r.returncode}\nSTDOUT:\n{r.stdout[-4000:]}\nSTDERR:\n{r.stderr[-4000:]}"
    assert f"[bundle] pointer -> gs://{run_rel}/best_snapshots/step_250" in r.stdout
    assert "[bundle] BEST_BUNDLE_READY verified: step=250" in r.stdout
    started = n_start()
    assert started > 0
    # 2. Direct snapshot URI with a tampered tokenizer file -> refused before any worker
    tok = snap / "tokenizer" / "surrogate_vocab.json"
    tok_good = tok.read_bytes()
    tok.write_text('{"vocab_size": 65}', encoding="utf-8")
    r = _launch(GCS_BUNDLE_URI=f"gs://{run_rel}/best_snapshots/step_250")
    assert r.returncode == 3 and "failed its BEST_BUNDLE_READY.json check" in r.stderr and "sha256" in r.stderr, r.stderr[-3000:]
    assert n_start() == started
    tok.write_bytes(tok_good)
    # 3. A WRITING marker (interrupted upload) -> refused
    (snap / BEST_BUNDLE_READY_NAME).write_text(json.dumps({"status": "WRITING", "step": 500}), encoding="utf-8")
    r = _launch(GCS_BUNDLE_URI=f"gs://{run_rel}/best_snapshots/step_250")
    assert r.returncode == 3 and "status='WRITING'" in r.stderr, r.stderr[-3000:]
    (snap / BEST_BUNDLE_READY_NAME).write_bytes(ready_raw)
    # 4. An unlisted extra file -> refused
    (snap / "tokenizer" / "extra.json").write_text("{}", encoding="utf-8")
    r = _launch(GCS_BUNDLE_URI=f"gs://{run_rel}/best_snapshots/step_250")
    assert r.returncode == 3 and "unlisted" in r.stderr, r.stderr[-3000:]
    os.replace(snap / "tokenizer" / "extra.json", fake["tmp"] / "extra_aside.json")
    # 5. Pointer whose weights sha256 disagrees with the snapshot READY -> refused
    ptr_path.write_text(json.dumps({**ptr, "weights_sha256": "0" * 64}), encoding="utf-8")
    r = _launch(GCS_BUNDLE_URI=f"gs://{run_rel}/best_bundle_pointer.json")
    assert r.returncode == 3 and "pointer" in r.stderr, r.stderr[-3000:]
    # 6. Malformed pointer -> refused before the bundle pull
    ptr_path.write_text(json.dumps({**ptr, "gcs_uri": f"gs://{run_rel}/best_bundle"}), encoding="utf-8")
    r = _launch(GCS_BUNDLE_URI=f"gs://{run_rel}/best_bundle_pointer.json")
    assert r.returncode == 4 and "not a valid READY pointer" in r.stderr, r.stderr[-3000:]
    assert n_start() == started
    # 7. A final_bundle (no READY marker) is unaffected: the default sandbox bundle still evaluates
    r = _launch()
    assert r.returncode == 0 and "BEST_BUNDLE_READY verified" not in r.stdout, r.stderr[-3000:]


# ============================================================================ 14. Astra audit #7c fixes


def _plain_eval_bundle(root: Path) -> Path:
    """Fake N0 bundle files (the eval sandbox's set) WITHOUT a READY marker: an upload that stopped before READY."""
    (root / "tokenizer").mkdir(parents=True, exist_ok=True)
    (root / "nav_policy_config.json").write_text("{}", encoding="utf-8")
    (root / "dtype_manifest.json").write_text('{"weights_file": "policy_weights.safetensors"}', encoding="utf-8")
    (root / "policy_weights.safetensors").write_bytes(b"\0" * 4096)
    (root / "tokenizer" / "surrogate_vocab.json").write_text('{"vocab_size": 64}', encoding="utf-8")
    return root


def test_eval_launcher_best_admission_strict_pointer_and_no_tmp_exemption(fake: Dict[str, Path]) -> None:  # noqa: F811
    """Audit-7c P0-A + P1-D + P2-A: a best snapshot / best_bundle URI without BEST_BUNDLE_READY.json exits 3 before any
    worker; the pointer must stay inside its own run's best_snapshots/ and agree with READY on step + weights_file;
    a nested *.tmp file is an unlisted file."""
    sb = _launcher_sandbox(fake)
    gcs = sb["gcs"]  # type: ignore[assignment]
    run_rel = Path("bkt/nav_e2e_vla/nav_e2e_N0_fake_v4_k2500_j11")
    n_start = lambda: fake["log"].read_text().count("WORKER_START") if fake["log"].is_file() else 0  # noqa: E731
    n_run = [0]

    def _launch(**kw: str) -> subprocess.CompletedProcess:
        n_run[0] += 1
        return _run_launcher(sb, WORK_ROOT=str(fake["tmp"] / f"work7c_{n_run[0]}"), SLURM_JOB_ID=str(7000 + n_run[0]),
                             MAX_EPISODES="2", **kw)

    # 1. P0-A: direct best_snapshots/step_250_abc, and <run>/best_bundle (with or without '/'), uploaded without READY
    _plain_eval_bundle(gcs / run_rel / "best_snapshots" / "step_250_abc")  # type: ignore[operator]
    _plain_eval_bundle(gcs / run_rel / "best_bundle")  # type: ignore[operator]
    for uri in (f"gs://{run_rel}/best_snapshots/step_250_abc", f"gs://{run_rel}/best_snapshots/step_250_abc/",
                f"gs://{run_rel}/best_bundle", f"gs://{run_rel}/best_bundle/"):
        r = _launch(GCS_BUNDLE_URI=uri)
        assert r.returncode == 3 and "REQUIRE_BEST_BUNDLE_READY=1" in r.stdout, (uri, r.stdout[-2000:], r.stderr[-2000:])
        assert "BEST_BUNDLE_READY.json is missing" in r.stderr and "failed its BEST_BUNDLE_READY.json check" in r.stderr, uri
    assert n_start() == 0, "no eval worker may start for a best bundle without READY"
    # 2. A verified snapshot with an attempt uid, resolved through a strict pointer, evaluates
    snap = _eval_best_bundle(gcs / run_rel / "best_snapshots" / "step_250_0123abcd4567", 250)  # type: ignore[operator]
    ready_raw = (snap / BEST_BUNDLE_READY_NAME).read_bytes()
    marker = json.loads(ready_raw)
    ptr = {"schema": "nav_best_bundle_pointer_v2", "status": "READY", "step": 250, "attempt_uid": "0123abcd4567",
           "gcs_uri": f"gs://{run_rel}/best_snapshots/step_250_0123abcd4567", "weights_file": marker["weights_file"],
           "weights_sha256": marker["weights_sha256"], "ready_sha256": hashlib.sha256(ready_raw).hexdigest(),
           "val_composite_score": 0.5}
    ptr_path = gcs / run_rel / "best_bundle_pointer.json"  # type: ignore[operator]
    ptr_uri = f"gs://{run_rel}/best_bundle_pointer.json"
    ptr_path.write_text(json.dumps(ptr), encoding="utf-8")
    r = _launch(GCS_BUNDLE_URI=ptr_uri)
    assert r.returncode == 0, f"rc={r.returncode}\nSTDOUT:\n{r.stdout[-3000:]}\nSTDERR:\n{r.stderr[-3000:]}"
    assert f"[bundle] pointer -> gs://{run_rel}/best_snapshots/step_250_0123abcd4567 (step 250, policy_weights.safetensors" in r.stdout
    assert "[bundle] BEST_BUNDLE_READY verified: step=250" in r.stdout
    started = n_start()
    assert started > 0
    # 3. P1-D resolver (exit 4, before the bundle pull): cross-run target, '..' traversal, bad step / weights_file /
    #    sha fields, step that disagrees with the snapshot name
    other = "bkt/nav_e2e_vla/nav_e2e_N0_OTHER_RUN"
    _eval_best_bundle(gcs / other / "best_snapshots" / "step_250_0123abcd4567", 250)  # type: ignore[operator]
    bad_ptrs = [
        ({"gcs_uri": f"gs://{other}/best_snapshots/step_250_0123abcd4567"}, "cross-run"),
        ({"gcs_uri": f"gs://{run_rel}/best_snapshots/../../nav_e2e_N0_OTHER_RUN/best_snapshots/step_250_0123abcd4567"}, "'..'"),
        ({"gcs_uri": f"gs://{run_rel}/best_snapshots/step_250_0123abcd4567/.."}, "'..'"),
        ({"gcs_uri": f"gs://{run_rel}/best_bundle"}, "cross-run or malformed"),
        ({"step": 500}, "!= gcs_uri step_250"),
        ({"step": -1}, "need an int >= 0"),
        ({"step": "250"}, "need an int >= 0"),
        ({"weights_file": "../policy_weights.safetensors"}, "weights_file"),
        ({"weights_file": "sub/policy_weights.safetensors"}, "weights_file"),
        ({"weights_file": ""}, "weights_file"),
        ({"ready_sha256": "abc"}, "ready_sha256"),
        ({"weights_sha256": None}, "weights_sha256"),
    ]
    for upd, why in bad_ptrs:
        ptr_path.write_text(json.dumps({**ptr, **upd}), encoding="utf-8")
        r = _launch(GCS_BUNDLE_URI=ptr_uri)
        assert r.returncode == 4 and "not a valid READY pointer" in r.stderr and why in r.stderr, (upd, r.stderr[-2000:])
    # 4. P1-D step 5b agreement (exit 3): READY step != pointer step; READY weights_file != pointer weights_file
    snap500 = gcs / run_rel / "best_snapshots" / "step_500_feed"  # type: ignore[operator]
    import shutil as _sh  # copytree only (no deletion)

    _sh.copytree(str(snap), str(snap500))  # a step-250 READY marker under a step_500 name
    ptr_path.write_text(json.dumps({**ptr, "step": 500, "gcs_uri": f"gs://{run_rel}/best_snapshots/step_500_feed"}), encoding="utf-8")
    r = _launch(GCS_BUNDLE_URI=ptr_uri)
    assert r.returncode == 3 and "READY step=250 != best_bundle_pointer.json step=500" in r.stderr, r.stderr[-2000:]
    ptr_path.write_text(json.dumps({**ptr, "weights_file": "model_consolidated.safetensors"}), encoding="utf-8")
    r = _launch(GCS_BUNDLE_URI=ptr_uri)
    assert r.returncode == 3 and "weights_file" in r.stderr and "best_bundle_pointer.json" in r.stderr, r.stderr[-2000:]
    # 5. P2-A: a stray nested tokenizer/junk.tmp in a READY snapshot is an unlisted file
    ptr_path.write_text(json.dumps(ptr), encoding="utf-8")
    (snap / "tokenizer" / "junk.tmp").write_text("x", encoding="utf-8")
    r = _launch(GCS_BUNDLE_URI=ptr_uri)
    assert r.returncode == 3 and "unlisted=['tokenizer/junk.tmp']" in r.stderr, r.stderr[-2000:]
    assert n_start() == started
    # 6. Plain final_bundle without READY stays unaffected
    r = _launch()
    assert r.returncode == 0 and "REQUIRE_BEST_BUNDLE_READY=0" in r.stdout and "BEST_BUNDLE_READY verified" not in r.stdout, r.stderr[-3000:]


def _snapshot_dir(stdout: str, work: Path) -> Path:
    """The launcher's job-private `mktemp -d ${WORK_ROOT}/local_bundle_snapshot.XXXXXX` dir, read from its log line."""
    m = re.findall(r"-> job-private snapshot (\S+)", stdout)
    assert len(m) == 1, stdout[-3000:]
    d = Path(m[0])
    assert d.parent == work and re.fullmatch(r"local_bundle_snapshot\.[A-Za-z0-9]{6}", d.name), d
    return d


def test_eval_launcher_local_bundle_is_evaluated_from_a_job_private_snapshot(fake: Dict[str, Path]) -> None:  # noqa: F811
    """Audit-7c P0-B (+ P0-A, P2-A on LOCAL_BUNDLE_DIR): the live directory is copied into WORK_ROOT/local_bundle_snapshot,
    verified there, and only that copy reaches the workers; training re-exporting the live dir after staging cannot change
    any shard's weights, and a torn / unREADY / tmp-polluted / symlinked local best bundle exits 3 before any worker."""
    sb = _launcher_sandbox(fake)
    live = _eval_best_bundle(fake["tmp"] / "train_run" / "best_bundle", 250)
    good_w = (live / "policy_weights.safetensors").read_bytes()
    good_sha = hashlib.sha256(good_w).hexdigest()
    n_run = [0]

    def _launch(local: Path, **kw: str) -> Tuple[subprocess.CompletedProcess, Path]:
        n_run[0] += 1
        work = fake["tmp"] / f"work_local{n_run[0]}"
        r = _run_launcher(sb, WORK_ROOT=str(work), SLURM_JOB_ID=str(7100 + n_run[0]), MAX_EPISODES="2",
                          GCS_BUNDLE_URI="", LOCAL_BUNDLE_DIR=str(local), **kw)
        return r, work

    def _bundle_lines() -> List[str]:
        return [ln for ln in fake["log"].read_text().splitlines() if ln.startswith("WORKER_BUNDLE")] if fake["log"].is_file() else []

    # 1. Two shards; shard w0 re-exports the LIVE weights right after it staged (simulated training). w1 starts after
    #    that and must still see the staged copy: both shards load identical, verified weights from the snapshot.
    r, work = _launch(live, EVAL_WORKERS="2", FAKE_WORKER_HASH_BUNDLE="1",
                      FAKE_WORKER_MUTATE_PATH=str(live / "policy_weights.safetensors"))
    assert r.returncode == 0, f"rc={r.returncode}\nSTDOUT:\n{r.stdout[-3000:]}\nSTDERR:\n{r.stderr[-3000:]}"
    snapdir = _snapshot_dir(r.stdout, work)
    assert f"job-private snapshot {snapdir}" in r.stdout and "REQUIRE_BEST_BUNDLE_READY=1" in r.stdout
    assert "[bundle] BEST_BUNDLE_READY verified: step=250" in r.stdout
    lines = _bundle_lines()
    assert len(lines) == 2 and all(f"dir={snapdir} " in ln and ln.endswith(f"sha={good_sha}") for ln in lines), lines
    assert (live / "policy_weights.safetensors").read_bytes() != good_w, "the live dir really was mutated mid-eval"
    assert (snapdir / "policy_weights.safetensors").read_bytes() == good_w
    assert (snapdir / "policy_weights.safetensors").stat().st_ino != (live / "policy_weights.safetensors").stat().st_ino
    starts = [ln for ln in fake["log"].read_text().splitlines() if ln.startswith("WORKER_START")]
    assert starts and all(f"--bundle-dir {snapdir}" in ln and str(live) not in ln for ln in starts)
    n_started = len(starts)
    # 2. Mutated BEFORE staging (the live dir no longer matches its READY marker): hash mismatch, exit 3, no worker
    r, _ = _launch(live)
    assert r.returncode == 3 and "policy_weights.safetensors sha256" in r.stderr, r.stderr[-2000:]
    (live / "policy_weights.safetensors").write_bytes(good_w)
    # 3. A stray nested tokenizer/junk.tmp in the live best bundle -> unlisted -> exit 3
    (live / "tokenizer" / "junk.tmp").write_text("x", encoding="utf-8")
    r, _ = _launch(live)
    assert r.returncode == 3 and "unlisted=['tokenizer/junk.tmp']" in r.stderr, r.stderr[-2000:]
    aside = fake["tmp"] / "aside7c"
    aside.mkdir()
    os.replace(live / "tokenizer" / "junk.tmp", aside / "junk.tmp")
    # 4. A local best_bundle / best_snapshots/<x> without READY -> exit 3 (P0-A for local dirs)
    for d in (fake["tmp"] / "r2" / "best_bundle", fake["tmp"] / "r3" / "best_snapshots" / "step_9_x"):
        _plain_eval_bundle(d)
        r, _ = _launch(d)
        assert r.returncode == 3 and "BEST_BUNDLE_READY.json is missing" in r.stderr, (d, r.stderr[-2000:])
    # 5. A symlink inside the local bundle would keep pointing at mutable data: refused
    sl = _eval_best_bundle(fake["tmp"] / "r4" / "best_bundle", 250)
    os.replace(sl / "nav_policy_config.json", aside / "nav_policy_config.json")
    (sl / "nav_policy_config.json").symlink_to(aside / "nav_policy_config.json")
    r, _ = _launch(sl)
    assert r.returncode == 3 and "symlink" in r.stderr, r.stderr[-2000:]
    starts = [ln for ln in fake["log"].read_text().splitlines() if ln.startswith("WORKER_START")]
    assert len(starts) == n_started
    # 6. A plain local final_bundle (no READY) still evaluates, from its snapshot copy
    plain = _plain_eval_bundle(fake["tmp"] / "r5" / "final_bundle")
    r, work = _launch(plain)
    assert r.returncode == 0 and "REQUIRE_BEST_BUNDLE_READY=0" in r.stdout, r.stderr[-3000:]
    assert (_snapshot_dir(r.stdout, work) / "policy_weights.safetensors").is_file()


def test_effective_stop_rule_rem_dist_requires_threshold_rule_and_finite_radius(fake: Dict[str, Path]) -> None:  # noqa: F811
    """Audit-7c P1-E: `rem_dist` / `prob_or_rem_dist` with uses_threshold_rule=False and stop_rem_dist_m=None never
    merges (one shard or identical shards); radii and thresholds must be finite and in range."""
    from nav_policy_worker import apply_stop_overrides
    from test_nav_eval_orchard import _shard_all

    P = evm.worker_ready_stop_rule_problems
    base = {"stop_decision_mode": "prob", "suppress_stop": False, "uses_threshold_rule": False, "stop_threshold": 0.5,
            "stop_rem_dist_m": 1.0}
    w = lambda **kw: [{"worker_idx": 0, "worker_ready": {**base, **kw}}]  # noqa: E731
    assert P(w()) == []  # flat-head v3 argmax
    assert P(w(uses_threshold_rule=True)) == []
    assert P(w(stop_decision_mode="rem_dist", uses_threshold_rule=True, stop_threshold=None)) == []
    assert P(w(stop_decision_mode="prob_or_rem_dist", uses_threshold_rule=True)) == []
    assert P(w(stop_decision_mode="rem_dist", suppress_stop=True, uses_threshold_rule=True, stop_threshold=None)) == []
    for mode in ("rem_dist", "prob_or_rem_dist"):
        probs = P(w(stop_decision_mode=mode, uses_threshold_rule=False, stop_rem_dist_m=None))
        assert any("uses_threshold_rule=False" in x for x in probs) and any("stop_rem_dist_m" in x for x in probs), probs
        assert any("uses_threshold_rule" in x for x in P(w(stop_decision_mode=mode, uses_threshold_rule=False)))
        for bad in (None, 0.0, -1.0, float("nan"), float("inf"), "1.0", True):
            assert any("stop_rem_dist_m" in x for x in P(w(stop_decision_mode=mode, uses_threshold_rule=True, stop_rem_dist_m=bad))), (mode, bad)
    for bad in (None, 1.5, -0.1, float("nan"), "0.5", True):
        assert any("stop_threshold" in x for x in P(w(stop_decision_mode="prob_or_rem_dist", uses_threshold_rule=True, stop_threshold=bad))), bad
        assert any("stop_threshold" in x for x in P(w(uses_threshold_rule=True, stop_threshold=bad))), bad
    # The real worker's reported rule for a rem-dist bundle passes
    for mode in ("rem_dist", "prob_or_rem_dist", "prob"):
        cfg = NavPolicyConfig(factorized_stop_head=True, use_rem_dist_head=True)
        eff = apply_stop_overrides(cfg, stop_decision_mode=mode)
        assert eff["uses_threshold_rule"] is True and P([{"worker_idx": 0, "worker_ready": eff}]) == [], (mode, eff)

    # Real --merge-only: one shard alone, and two identical shards, reporting the ineffective rem_dist rule
    for n in (1, 2):
        out = fake["tmp"] / f"remrule{n}"
        _shard_all(fake, out, n)
        for i in range(n):
            m = json.loads((out / f"w{i}_meta.json").read_text())
            m["worker_ready"].update(stop_decision_mode="rem_dist", uses_threshold_rule=False, stop_rem_dist_m=None)
            (out / f"w{i}_meta.json").write_text(json.dumps(m) + "\n", encoding="utf-8")
        r = _run_eval(fake, out, "--merge-only", "--num-workers", str(n), check=False)
        assert r.returncode != 0 and "MERGE_FAILED" in r.stderr and "uses_threshold_rule=False" in r.stderr, r.stderr[-2000:]
        assert not (out / "summary.json").exists()
        for i in range(n):  # the effective rule (threshold rule + finite radius) merges
            m = json.loads((out / f"w{i}_meta.json").read_text())
            m["worker_ready"].update(uses_threshold_rule=True, stop_rem_dist_m=1.0)
            (out / f"w{i}_meta.json").write_text(json.dumps(m) + "\n", encoding="utf-8")
        r = _run_eval(fake, out, "--merge-only", "--num-workers", str(n), check=False)
        assert r.returncode == 0, r.stderr[-2000:]


def test_spatial_v2_explicit_training_stop_threshold_provenance_survives_cold_reload(tmp_path: Path) -> None:
    """Audit-7c P2-B: a Spatial-V2 bundle trained with --stop-threshold 0.35 cold-reloads with stop_threshold_explicit=True
    (False without the flag); a bundle whose nav_bridge_config.json predates the key reloads as False."""
    import shutil as _sh  # copytree only (no deletion)
    from spatial_v2.train_stage2 import export_consolidated_bundle
    from spatial_v2_nav_bridge import SpatialV2NavConfig, SpatialV2NavPolicy
    from test_nav_s2_bridge import _build_qa_sealed_tiny_s2

    assert SpatialV2NavConfig().stop_threshold_explicit is False
    sealed = tmp_path / "qa_sealed"
    export_consolidated_bundle(sealed, _build_qa_sealed_tiny_s2(seed=771), is_dist=False, sharding="none", rank=0)
    for tag, extra, want in (("explicit", ["--stop-threshold", "0.35"], True), ("default", [], False)):
        out_dir = tmp_path / f"s2_{tag}"
        cmd = [
            sys.executable, "-m", "torch.distributed.run", "--nproc_per_node=2", f"--master_port={_find_free_port()}",
            str(WORK_DIR / "train_nav_vla.py"), "--arm", "V2", "--backbone-type", "spatial_v2", "--spatial-v2-bundle", str(sealed),
            "--sharding", "fsdp2", "--trainable-scope", "full", "--freeze-qwen-vision", "--synthetic-data",
            "--out-dir", str(out_dir), "--steps", "1", "--batch-size", "2", "--grad-accum", "2", "--history-frames", "8",
            "--history-mode", "hybrid_4g4r", "--image-size", "64", "--balanced-batch-quota", "1,1,1,1", "--proprio-mode", "none",
            "--drop-prev-action", "--action-exit-layer", "24", "--num-workers", "0", "--tiny", *extra,
        ]
        res = _run_cli(cmd)
        assert res.returncode == 0, f"rc={res.returncode}\nSTDOUT:\n{res.stdout[-3000:]}\nSTDERR:\n{res.stderr[-3000:]}"
        summary = json.loads((out_dir / "run_summary.json").read_text(encoding="utf-8"))
        assert summary["stop_threshold_explicit"] is want
        bc = json.loads((out_dir / "final_bundle" / "nav_bridge_config.json").read_text(encoding="utf-8"))
        assert bc["stop_threshold_explicit"] is want and abs(bc["stop_threshold"] - (0.35 if want else 0.5)) < 1e-9
        pol, meta = SpatialV2NavPolicy.load_bundle(out_dir / "final_bundle", device="cpu", param_dtype=torch.float32)
        assert pol.cfg.stop_threshold_explicit is want and meta["bridge_config"]["stop_threshold_explicit"] is want
        assert abs(pol.cfg.stop_threshold - (0.35 if want else 0.5)) < 1e-9
        if want:  # an older bundle (no key in nav_bridge_config.json) reloads cleanly as False
            legacy = tmp_path / "s2_legacy_bundle"
            _sh.copytree(str(out_dir / "final_bundle"), str(legacy))
            bc_old = {k: v for k, v in bc.items() if k != "stop_threshold_explicit"}
            (legacy / "nav_bridge_config.json").write_text(json.dumps(bc_old, indent=2) + "\n", encoding="utf-8")
            pol_old, _ = SpatialV2NavPolicy.load_bundle(legacy, device="cpu", param_dtype=torch.float32)
            assert pol_old.cfg.stop_threshold_explicit is False and abs(pol_old.cfg.stop_threshold - 0.35) < 1e-9


# ============================================================================ 15. Astra audit #7d fixes


def test_eval_launcher_local_bundle_dot_alias_root_symlink_and_realpath_admission(fake: Dict[str, Path]) -> None:  # noqa: F811
    """Audit-7d P0: `.../best_bundle/.`, a root symlink alias (with or without `/` or `/.`) and a symlinked parent that
    hides `best_snapshots/` can never bypass REQUIRE_BEST_BUNDLE_READY=1: every one exits 3 before any worker starts."""
    sb = _launcher_sandbox(fake)
    n_run = [0]
    n_start = lambda: fake["log"].read_text().count("WORKER_START") if fake["log"].is_file() else 0  # noqa: E731

    def _launch(local: str) -> subprocess.CompletedProcess:
        n_run[0] += 1
        return _run_launcher(sb, WORK_ROOT=str(fake["tmp"] / f"work7d_sym{n_run[0]}"), SLURM_JOB_ID=str(7300 + n_run[0]),
                             MAX_EPISODES="2", GCS_BUNDLE_URI="", LOCAL_BUNDLE_DIR=local)

    root = fake["tmp"] / "t7d"
    best = _plain_eval_bundle(root / "run" / "best_bundle")  # an upload/export that stopped before READY
    for local in (f"{best}/.", f"{best}/./", f"{best}//."):
        r = _launch(local)
        assert r.returncode == 3 and "REQUIRE_BEST_BUNDLE_READY=1" in r.stdout, (local, r.stdout[-2000:], r.stderr[-2000:])
        assert "BEST_BUNDLE_READY.json is missing" in r.stderr, (local, r.stderr[-2000:])
    alias = root / "plain_name"
    alias.symlink_to(best, target_is_directory=True)
    for local in (str(alias), f"{alias}/"):
        r = _launch(local)
        assert r.returncode == 3 and "is a symlink" in r.stderr, (local, r.stderr[-2000:])
    r = _launch(f"{alias}/.")  # `-L` cannot see through `/.`; the normalized path is still the symlink
    assert r.returncode == 3 and "normalizes to the symlink" in r.stderr, r.stderr[-2000:]
    # A symlinked PARENT directory hides best_snapshots/ from the literal path; the realpath still names it
    _plain_eval_bundle(root / "r3" / "best_snapshots" / "step_9_x")
    lp = root / "lp"
    lp.symlink_to(root / "r3" / "best_snapshots", target_is_directory=True)
    r = _launch(str(lp / "step_9_x"))
    assert r.returncode == 3 and "REQUIRE_BEST_BUNDLE_READY=1" in r.stdout and "BEST_BUNDLE_READY.json is missing" in r.stderr, r.stderr[-2000:]
    assert f"-> canonical {os.path.realpath(lp / 'step_9_x')}" in r.stdout
    assert n_start() == 0, "no eval worker may start for any aliased best bundle without READY"
    # A READY best bundle reached through `/.` is admitted, verified and staged from its realpath
    good = _eval_best_bundle(root / "run_ok" / "best_bundle", 250)
    r = _launch(f"{good}/.")
    assert r.returncode == 0, f"rc={r.returncode}\nSTDOUT:\n{r.stdout[-3000:]}\nSTDERR:\n{r.stderr[-3000:]}"
    assert "[bundle] BEST_BUNDLE_READY verified: step=250" in r.stdout
    assert f"copying LOCAL_BUNDLE_DIR {os.path.realpath(good)} -> job-private snapshot" in r.stdout


def test_eval_launcher_local_snapshot_dir_is_always_a_fresh_mktemp_dir(fake: Dict[str, Path]) -> None:  # noqa: F811
    """Audit-7d P1: the local bundle snapshot is ALWAYS `mktemp -d ${WORK_ROOT}/local_bundle_snapshot.XXXXXX` (never a
    check-then-mkdir of a fixed name), so two launches sharing WORK_ROOT can never copy into the same directory."""
    src = (WORK_DIR / "orchard_eval_nav_launch.sh").read_text(encoding="utf-8")
    assert 'BUNDLE_DIR="$(mktemp -d "${WORK_ROOT}/local_bundle_snapshot.XXXXXX")"' in src
    assert 'BUNDLE_DIR="${WORK_ROOT}/local_bundle_snapshot"' not in src
    sb = _launcher_sandbox(fake)
    plain = _plain_eval_bundle(fake["tmp"] / "r7d" / "final_bundle")
    work = fake["tmp"] / "work7d_shared"
    # A pre-existing fixed-name dir (e.g. another launch's) is never reused or written
    (work / "local_bundle_snapshot").mkdir(parents=True)
    (work / "local_bundle_snapshot" / "other_launch.txt").write_text("other", encoding="utf-8")
    dirs = []
    for i in range(2):  # two launches sharing one WORK_ROOT
        r = _run_launcher(sb, WORK_ROOT=str(work), SLURM_JOB_ID=str(7400 + i), MAX_EPISODES="2", GCS_BUNDLE_URI="",
                          LOCAL_BUNDLE_DIR=str(plain))
        assert r.returncode == 0, f"rc={r.returncode}\nSTDOUT:\n{r.stdout[-3000:]}\nSTDERR:\n{r.stderr[-3000:]}"
        d = _snapshot_dir(r.stdout, work)
        assert (d / "policy_weights.safetensors").read_bytes() == (plain / "policy_weights.safetensors").read_bytes()
        dirs.append(d)
    assert dirs[0] != dirs[1]
    assert sorted(p.name for p in (work / "local_bundle_snapshot").iterdir()) == ["other_launch.txt"]


def test_gcs_ls_r_parsers_skip_only_directory_headers_and_keep_objects_ending_in_colon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Audit-7d P1: all three `gcloud storage ls -r` parsers skip only `^gs://.*/:$` directory headers; a stale object
    named `tokenizer/stale:` is a real object, so the remote set check sees it and refuses READY."""
    from train_nav_vla import _gcloud_ls_objects

    fk = _fake_gcloud(tmp_path / "gcs_py", monkeypatch)
    pre = fk["root"] / "fakebkt" / "lsrun"
    (pre / "tokenizer").mkdir(parents=True)
    (pre / "a.json").write_text("{}", encoding="utf-8")
    (pre / "tokenizer" / "stale:").write_text("x", encoding="utf-8")
    (pre / "tokenizer" / "vocab.json").write_text("{}", encoding="utf-8")
    ok, rels, err = _gcloud_ls_objects("gs://fakebkt/lsrun", 60.0)
    assert ok and err == "" and rels == ["a.json", "tokenizer/stale:", "tokenizer/vocab.json"], (ok, rels, err)
    raw = subprocess.run([sys.executable, "-I", "-B", str(tmp_path / "gcs_py" / "fake_gcloud.py"), "storage", "ls", "-r",
                          "gs://fakebkt/lsrun/"], capture_output=True, text=True, env=os.environ.copy()).stdout
    assert "gs://fakebkt/lsrun/tokenizer/:" in raw.splitlines() and "gs://fakebkt/lsrun/tokenizer/stale:" in raw.splitlines()
    # Both training launchers' end-of-run publish: a stale `tokenizer/stale:` object fails closed (WRITING stays)
    for sh in ("orchard_train_nav_vla.sh", "orchard_nav_s2_launch.sh"):
        fk = _fake_gcloud(tmp_path / f"gcs_{sh}", monkeypatch)
        fakebin = tmp_path / f"bin_{sh}"
        fakebin.mkdir()
        (fakebin / "gcloud").write_text(f'#!/usr/bin/env bash\nexec {os.environ["GCLOUD_BIN"]} "$@"\n', encoding="utf-8")
        (fakebin / "gcloud").chmod(0o755)
        run = "gs://fakebkt/colonrun"
        r = _launcher_publish_best(sh, _tiny_ready_bundle(tmp_path / f"old_{sh}", 250), f"{run}/best_bundle", fakebin)
        assert r.returncode == 0, r.stderr[-2000:]
        remote = fk["root"] / "fakebkt/colonrun/best_bundle"
        (remote / "tokenizer" / "stale:").write_text("x", encoding="utf-8")
        newer = _tiny_ready_bundle(tmp_path / f"newer_{sh}", 500)
        r = _launcher_publish_best(sh, newer, f"{run}/best_bundle", fakebin)
        assert r.returncode != 0 and "extra=['tokenizer/stale:']" in r.stderr, (sh, r.stderr[-2000:])
        assert json.loads((remote / BEST_BUNDLE_READY_NAME).read_text())["status"] == "WRITING"
        # Without the stale object, the same headers-only listing publishes READY
        os.replace(remote / "tokenizer" / "stale:", tmp_path / f"aside_{sh}")
        assert _launcher_publish_best(sh, newer, f"{run}/best_bundle", fakebin).returncode == 0
        assert verify_best_bundle_ready(remote)["step"] == 500


def test_merge_refuses_non_bool_suppress_stop_and_uses_threshold_rule(fake: Dict[str, Path]) -> None:  # noqa: F811
    """Audit-7d P1: `suppress_stop` / `uses_threshold_rule` must be real bools; numeric 0/1 or strings never skip the
    effective-rule validation (one shard or identical shards)."""
    from test_nav_eval_orchard import _shard_all

    P = evm.worker_ready_stop_rule_problems
    base = {"stop_decision_mode": "rem_dist", "suppress_stop": False, "uses_threshold_rule": True, "stop_threshold": 0.5,
            "stop_rem_dist_m": 1.0}
    w = lambda **kw: [{"worker_idx": 0, "worker_ready": {**base, **kw}}]  # noqa: E731
    assert P(w()) == []
    for bad in (0, 1, 0.0, "false", "False", "0"):
        probs = P(w(suppress_stop=bad, uses_threshold_rule=False, stop_rem_dist_m=None))
        assert any("suppress_stop=" in x and "must be a bool" in x for x in probs), (bad, probs)
        assert any("uses_threshold_rule=" in x and "must be a bool" in x for x in P(w(uses_threshold_rule=bad))), bad
    for n in (1, 2):
        out = fake["tmp"] / f"boolrule{n}"
        _shard_all(fake, out, n)
        for i in range(n):
            m = json.loads((out / f"w{i}_meta.json").read_text())
            m["worker_ready"].update(stop_decision_mode="rem_dist", suppress_stop=0, uses_threshold_rule=False, stop_rem_dist_m=None)
            (out / f"w{i}_meta.json").write_text(json.dumps(m) + "\n", encoding="utf-8")
        r = _run_eval(fake, out, "--merge-only", "--num-workers", str(n), check=False)
        assert r.returncode != 0 and "MERGE_FAILED" in r.stderr and "suppress_stop=0" in r.stderr and "must be a bool" in r.stderr, r.stderr[-2000:]
        assert not (out / "summary.json").exists()


def test_eval_launcher_pointer_fields_are_newline_delimited_and_space_safe(fake: Dict[str, Path]) -> None:  # noqa: F811
    """Audit-7d P2: the pointer resolver emits one field per line and the launcher reads them with `IFS= read -r`, so a
    run prefix with spaces keeps every pinned hash in place; a newline inside a pointer field exits 4."""
    src = (WORK_DIR / "orchard_eval_nav_launch.sh").read_text(encoding="utf-8")
    assert "IFS= read -r GCS_BUNDLE_URI" in src and "read -r GCS_BUNDLE_URI EXPECT_WEIGHTS_SHA256" not in src
    sb = _launcher_sandbox(fake)
    gcs = sb["gcs"]  # type: ignore[assignment]
    run_rel = "bkt/nav e2e space/nav_e2e_N0_fake_v4_k2500_j12"
    snap = _eval_best_bundle(gcs / run_rel / "best_snapshots" / "step_250_0123abcd4567", 250)  # type: ignore[operator]
    ready_raw = (snap / BEST_BUNDLE_READY_NAME).read_bytes()
    marker = json.loads(ready_raw)
    ptr = {"schema": "nav_best_bundle_pointer_v2", "status": "READY", "step": 250, "attempt_uid": "0123abcd4567",
           "gcs_uri": f"gs://{run_rel}/best_snapshots/step_250_0123abcd4567", "weights_file": marker["weights_file"],
           "weights_sha256": marker["weights_sha256"], "ready_sha256": hashlib.sha256(ready_raw).hexdigest(),
           "val_composite_score": 0.5}
    ptr_path = gcs / run_rel / "best_bundle_pointer.json"  # type: ignore[operator]
    ptr_path.write_text(json.dumps(ptr), encoding="utf-8")
    n_run = [0]

    def _launch() -> subprocess.CompletedProcess:
        n_run[0] += 1
        return _run_launcher(sb, WORK_ROOT=str(fake["tmp"] / f"work7d_ptr{n_run[0]}"), SLURM_JOB_ID=str(7500 + n_run[0]),
                             MAX_EPISODES="2", GCS_BUNDLE_URI=f"gs://{run_rel}/best_bundle_pointer.json")

    r = _launch()
    assert r.returncode == 0, f"rc={r.returncode}\nSTDOUT:\n{r.stdout[-3000:]}\nSTDERR:\n{r.stderr[-3000:]}"
    assert (f"[bundle] pointer -> gs://{run_rel}/best_snapshots/step_250_0123abcd4567 (step 250, policy_weights.safetensors "
            f"sha256 {marker['weights_sha256']})") in r.stdout
    assert "[bundle] BEST_BUNDLE_READY verified: step=250" in r.stdout
    for upd in ({"gcs_uri": f"gs://{run_rel}/best_snapshots/step_250_0123abcd4567\nx"},
                {"weights_file": "policy_weights.safetensors\n" + "0" * 64}):
        ptr_path.write_text(json.dumps({**ptr, **upd}), encoding="utf-8")
        r = _launch()
        assert r.returncode == 4 and "not a valid READY pointer" in r.stderr and "contains a newline" in r.stderr, (upd, r.stderr[-2000:])


def test_stop_rem_dist_zero_fails_fast_in_launcher_evaluator_and_worker(fake: Dict[str, Path]) -> None:  # noqa: F811
    """Audit-7d P2: an unsuppressed `rem_dist` / `prob_or_rem_dist` rule with radius <= 0 (or non-finite) is refused at
    launcher startup, evaluator argument parsing and worker startup, never only at merge."""
    from nav_policy_worker import apply_stop_overrides

    # Worker: overrides and the bundle's own radius
    for mode in ("rem_dist", "prob_or_rem_dist"):
        for bad in (0.0, float("inf")):
            cfg = NavPolicyConfig(factorized_stop_head=True, use_rem_dist_head=True)
            with pytest.raises(ValueError, match="stop.rem.dist.m"):
                apply_stop_overrides(cfg, stop_rem_dist_m=bad, stop_decision_mode=mode)
        cfg = NavPolicyConfig(factorized_stop_head=True, use_rem_dist_head=True, stop_decision_mode=mode, stop_rem_dist_m=0.0)
        with pytest.raises(ValueError, match="finite stop_rem_dist_m > 0"):
            apply_stop_overrides(cfg)
        cfg = NavPolicyConfig(factorized_stop_head=True, use_rem_dist_head=True)  # suppressed STOP: radius unused
        assert apply_stop_overrides(cfg, stop_rem_dist_m=0.0, stop_decision_mode=mode, suppress_stop=True)["suppress_stop"] is True
    cfg = NavPolicyConfig(factorized_stop_head=True, use_rem_dist_head=True)  # `prob` never reads the radius
    assert apply_stop_overrides(cfg, stop_rem_dist_m=0.0, stop_decision_mode="prob")["stop_decision_mode"] == "prob"
    # Evaluator: argparse error (exit 2) before any worker or Habitat start
    out = fake["tmp"] / "remzero_eval"
    r = _run_eval(fake, out, "--stop-decision-mode", "rem_dist", "--stop-rem-dist-m", "0", check=False)
    assert r.returncode == 2 and "needs a finite --stop-rem-dist-m > 0" in r.stderr, r.stderr[-2000:]
    assert not (out / "w0_meta.json").exists()
    # Launcher: exit 2 at startup (no bundle pull, no worker)
    sb = _launcher_sandbox(fake)
    for i, (mode, rad) in enumerate((("rem_dist", "0"), ("prob_or_rem_dist", "0.0"), ("rem_dist", "1e999"))):
        (sb["tmp"] / "gcloud.log").write_text("", encoding="utf-8")  # type: ignore[operator]
        r = _run_launcher(sb, WORK_ROOT=str(fake["tmp"] / f"work7d_rz{i}"), SLURM_JOB_ID=str(7600 + i), MAX_EPISODES="2",
                          STOP_DECISION_MODE=mode, STOP_REM_DIST_M=rad)
        assert r.returncode == 2 and "needs a finite STOP_REM_DIST_M > 0" in r.stderr, (mode, rad, r.stderr[-2000:])
        assert "final_bundle" not in (sb["tmp"] / "gcloud.log").read_text()  # type: ignore[operator]
    assert not fake["log"].is_file() or "WORKER_START" not in fake["log"].read_text()


def test_spatial_v2_model_config_only_calibration_persists_and_reloads_explicit(tmp_path: Path) -> None:
    """Audit-7d P2: a Spatial-V2 bundle WITHOUT nav_bridge_config.json records the calibrated threshold's provenance in
    model_config.json (`stop_threshold_explicit=True`) and cold reload reads it back; untouched bundles reload False."""
    import shutil as _sh  # copytree only (no deletion)
    from spatial_v2.train_stage2 import export_consolidated_bundle
    from spatial_v2_nav_bridge import SpatialV2NavConfig, SpatialV2NavPolicy, is_spatial_v2_bundle, update_bundle_stop_threshold
    from test_nav_s2_bridge import _build_qa_sealed_tiny_s2

    sealed = tmp_path / "qa_sealed"
    export_consolidated_bundle(sealed, _build_qa_sealed_tiny_s2(seed=773), is_dist=False, sharding="none", rank=0)
    cfg = SpatialV2NavConfig(arm_name="V2_7D", image_size=64, history_frames=8, history_mode="hybrid_4g4r",
                             stop_threshold=0.5, action_exit_layer=24, fast_deltanet_backend="reference", tiny=True)
    pol, _ = SpatialV2NavPolicy.from_sealed_bundle(sealed, cfg=cfg, device="cpu", param_dtype=torch.float32,
                                                   init_spatial_gate=0.1, offline=True)
    full = tmp_path / "s2_full"
    pol.export_consolidated_bundle(full, is_dist=False, sharding="none", rank=0, optimizer_steps=0)
    nob = tmp_path / "s2_no_bridge"
    _sh.copytree(str(full), str(nob), ignore=_sh.ignore_patterns("nav_bridge_config.json"))
    assert not (nob / "nav_bridge_config.json").exists() and is_spatial_v2_bundle(nob)

    def _load(b: Path):
        return SpatialV2NavPolicy.load_bundle(b, device="cpu", param_dtype=torch.float32, allow_untrained_nav_head=True)

    p0, m0 = _load(nob)
    assert p0.cfg.stop_threshold_explicit is False and m0["bridge_config"]["stop_threshold_explicit"] is False
    assert update_bundle_stop_threshold(nob, 0.42) == nob / "model_config.json"
    mc = json.loads((nob / "model_config.json").read_text(encoding="utf-8"))
    assert mc["stop_threshold_explicit"] is True and abs(mc["nav_v1_cfg"]["stop_threshold"] - 0.42) < 1e-9
    p1, m1 = _load(nob)
    assert p1.cfg.stop_threshold_explicit is True and m1["bridge_config"]["stop_threshold_explicit"] is True
    assert abs(p1.cfg.stop_threshold - 0.42) < 1e-9
    # Only a real JSON `true` counts
    (nob / "model_config.json").write_text(json.dumps({**mc, "stop_threshold_explicit": 1}, indent=2) + "\n", encoding="utf-8")
    assert _load(nob)[0].cfg.stop_threshold_explicit is False
    # A bundle WITH nav_bridge_config.json keeps both files in agreement
    assert update_bundle_stop_threshold(full, 0.37) == full / "nav_bridge_config.json"
    assert json.loads((full / "model_config.json").read_text(encoding="utf-8"))["stop_threshold_explicit"] is True
    p2, _ = _load(full)
    assert p2.cfg.stop_threshold_explicit is True and abs(p2.cfg.stop_threshold - 0.37) < 1e-9
