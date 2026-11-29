"""CPU Verification Suite for Stage-4b Qwen3.5 (`N0`/`N1`) FSDP2 FP32-Master Alignment & Leak-Free EXCLUDE_SCENES.

Verifies (strictly CPU-only, zero GPU calls, zero file deletions):
  1. Real 2-rank Gloo FSDP2 (`apply_qwen35_fsdp2`, reusing Spatial-V2's exact MixedPrecisionPolicy)
     on tiny `Qwen35NavPolicy` (`trainable_scope='full'`, v3 factorized-stop + subgoal-cond-move +
     `--proprio-mode none` + `--drop-prev-action` + `gradient_checkpointing=True`):
       - All 72/72 GatedDeltaNet params (`linear_attn.{A_log, dt_bias, norm.weight}`) and
         `linear_attn.conv1d.weight` remain strict `torch.float32` before FSDP2 wrap, after FSDP2
         wrap, and after optimizer steps.
       - 2-step FSDP2 training succeeds with finite loss, nonzero gradients on `nav_head`, visual
         encoder, and LM layers `0..max_tap-1`, and zero/None gradients on frozen layers `24..31`,
         `language_model.norm`, and `lm_head`.
       - Consolidated checkpoint export via `get_model_state_dict(..., full_state_dict=True)` on all
         ranks (zero deadlocks) + cold-reload into a fresh `Qwen35NavPolicy` achieves exact `0.0`
         (`<= 1e-6`) parity on `action_logits`, `stop_logit`, `move_logits`, and `aux_polar`.
  2. End-to-end 2-rank `torch.distributed.run` CLI smoke of `train_nav_vla.py --backbone-type qwen35
     --sharding fsdp2 --verify-cold-reload` verifying `run_summary.json` and `TRAIN_COMPLETE`.
  3. `EXCLUDE_SCENES` filtering on `R2RCETrajectoryDataset` (main + recovery shards) excludes all 5
     `train_cal_dev` scenes while `EXCLUDE_SCENES=NONE` allows explicit opt-out.
"""
from __future__ import annotations

import copy
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

import numpy as np
import pytest
import torch
import torch.distributed as dist
import torch.multiprocessing as mp
import torch.nn as nn

from nav_dataset import (
    AUX_POLAR_DIM,
    PROPRIO_DIM,
    R2RCETrajectoryDataset,
    SyntheticCausalNavDataset,
    encode_rgb_jpeg,
    nav_collate_fn,
)
from nav_policy import (
    DEFAULT_TAP_LAYERS,
    EXPECTED_DELTANET_FP32_COUNT,
    NavPolicyConfig,
    Qwen35NavPolicy,
    load_nav_policy_bundle,
    resolve_spatial_v2_tokenizer_dir,
)
from train_nav_vla import (
    _build_qwen35_from_state_dict,
    apply_qwen35_fsdp2,
    build_optimizer_param_groups,
    export_qwen35_bundle_from_state_dict,
    filter_excluded_scenes,
    gather_qwen35_fsdp2_state_dict,
    parse_excluded_scenes,
)

WORK_DIR = Path(__file__).resolve().parent
ARTIFACT_DIR = WORK_DIR / "out" / "pytest_qwen35_fsdp2_artifacts"
DEFAULT_TRAIN_CAL_DEV_SCENES = "1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _assert_all_gdn_and_conv1d_fp32(policy: Qwen35NavPolicy) -> int:
    cnt, _ = policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)
    assert cnt == EXPECTED_DELTANET_FP32_COUNT
    conv_cnt = 0
    for layer in policy.lm.model.language_model.layers:
        lin = getattr(layer, "linear_attn", None)
        if lin is None:
            continue
        assert lin.A_log.dtype == torch.float32
        assert lin.dt_bias.dtype == torch.float32
        assert lin.norm.weight.dtype == torch.float32
        if hasattr(lin, "conv1d") and lin.conv1d is not None:
            assert lin.conv1d.weight.dtype == torch.float32
            conv_cnt += 1
    assert conv_cnt == 24
    return cnt


def _grad_abs_max(mod: nn.Module) -> float:
    """Global max abs gradient across all FSDP2 ranks (handles dim-0 < world_size params like `stop_head`)."""
    local_max = 0.0
    for p in mod.parameters():
        if p.grad is not None:
            g = p.grad.to_local() if hasattr(p.grad, "to_local") else p.grad
            if g.numel() > 0:
                v = float(g.detach().float().abs().max().item())
                assert np.isfinite(v), f"Non-finite gradient detected: {v}"
                if v > local_max:
                    local_max = v
    if dist.is_initialized():
        t = torch.tensor(local_max, dtype=torch.float32)
        dist.all_reduce(t, op=dist.ReduceOp.MAX)
        return float(t.item())
    return local_max


def _fsdp2_qwen35_worker(
    rank: int,
    world_size: int,
    port: int,
    export_dir: str,
    status_file: str,
) -> None:
    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    os.environ["RANK"] = str(rank)
    os.environ["WORLD_SIZE"] = str(world_size)
    dist.init_process_group(backend="gloo", rank=rank, world_size=world_size)
    try:
        # Identical seed across ranks BEFORE model init & FSDP2 sharding
        torch.manual_seed(701)
        cfg = NavPolicyConfig(
            backbone_type="qwen35",
            arm_name="N1",
            init_ckpt="",
            tap_layers=DEFAULT_TAP_LAYERS,
            head_dim=64,
            head_num_heads=4,
            head_num_layers=2,
            use_aux_polar=True,
            aux_polar_weight=0.25,
            image_size=64,
            history_frames=4,
            history_mode="hybrid_4g4r",
            detach_backbone=False,
            stop_at_max_tap=True,
            drop_prev_action=True,
            proprio_mode="none",
            factorized_stop_head=True,
            subgoal_cond_move=True,
            stop_threshold=0.5,
            tiny=True,
        )
        policy = Qwen35NavPolicy.from_backbone(
            cfg=cfg,
            param_dtype=torch.float32,
            gradient_checkpointing=True,
        )
        counts = policy.set_trainable_scope("full")
        assert counts["trainable_params"] > 0
        max_tap = max(cfg.tap_layers)
        assert max_tap == 24

        # Check GDN FP32 BEFORE FSDP2 wrap
        _assert_all_gdn_and_conv1d_fp32(policy)

        fsdp_counts = apply_qwen35_fsdp2(policy)
        assert fsdp_counts["bf16_groups"] > 0
        assert fsdp_counts["fp32_groups"] >= 48  # 24 linear_attn + 24 linear_attn.norm

        # Check GDN FP32 AFTER FSDP2 wrap
        _assert_all_gdn_and_conv1d_fp32(policy)

        torch.manual_seed(701 + rank)
        param_groups = build_optimizer_param_groups(policy, lm_lr=2e-5, head_lr=2e-4, weight_decay=0.01)
        opt = torch.optim.AdamW(param_groups, betas=(0.9, 0.95), eps=1e-8)

        ds = SyntheticCausalNavDataset(num_samples=16, history_frames=4, image_size=64, seed=701 + rank)
        policy.train()
        losses: List[float] = []

        for step_i in range(2):
            opt.zero_grad(set_to_none=True)
            step_loss = 0.0
            for micro in range(2):
                base = (step_i * 4 + micro * 2) % len(ds)
                batch = nav_collate_fn([ds[base], ds[(base + 1) % len(ds)]])
                # Exercise asymmetric valid frame counts across ranks
                if rank == 1:
                    batch["frame_mask"] = torch.tensor(
                        [[True, True, False, False], [True, True, False, False]],
                        dtype=torch.bool,
                    )
                else:
                    batch["frame_mask"] = torch.ones((2, 4), dtype=torch.bool)
                out = policy(
                    rgb_history=batch["rgb_history"],
                    frame_mask=batch["frame_mask"],
                    instructions=batch["instructions"],
                    proprio=batch["proprio"],
                    action_gt=batch["action_gt"],
                    aux_polar_gt=batch["aux_polar_gt"],
                    polar_valid=batch["polar_valid"],
                )
                loss = out["loss"]
                assert torch.isfinite(loss), f"Non-finite loss at step={step_i} micro={micro}: {loss}"
                (loss / 2.0).backward()
                step_loss += float(loss.detach().float().item()) / 2.0

            losses.append(step_loss)

            # Verify nonzero gradients on trainable nav_head, visual, and LM layers 0..max_tap-1
            assert _grad_abs_max(policy.nav_head) > 0.0
            assert _grad_abs_max(policy.nav_head.stop_head) > 0.0
            assert _grad_abs_max(policy.nav_head.move_head) > 0.0
            assert _grad_abs_max(policy.nav_head.polar_subgoal_head) > 0.0
            assert _grad_abs_max(policy.lm.model.visual) > 0.0
            lm_layers = policy.lm.model.language_model.layers
            for idx in range(max_tap):
                assert _grad_abs_max(lm_layers[idx]) > 0.0, f"Zero grad on trainable LM layer {idx}"

            # Verify ZERO grad and requires_grad=False on frozen LM layers 24..31, final norm, and lm_head
            for idx in range(max_tap, len(lm_layers)):
                for p in lm_layers[idx].parameters():
                    assert p.requires_grad is False
                    assert p.grad is None, f"Unexpected grad on frozen LM layer {idx}"
            for p in policy.lm.model.language_model.norm.parameters():
                assert p.requires_grad is False
                assert p.grad is None
            for p in policy.lm.lm_head.parameters():
                assert p.requires_grad is False
                assert p.grad is None

            gn = float(
                torch.nn.utils.clip_grad_norm_(
                    [p for p in policy.parameters() if p.requires_grad and p.grad is not None],
                    1.0,
                ).item()
            )
            assert np.isfinite(gn) and gn > 0.0
            opt.step()

            # Check GDN FP32 AFTER optimizer step
            _assert_all_gdn_and_conv1d_fp32(policy)

        # Consolidated export across ALL ranks via get_model_state_dict(..., full_state_dict=True)
        full_sd = gather_qwen35_fsdp2_state_dict(policy)
        lm_cfg_copy = copy.deepcopy(policy.lm.config)
        tok_ref = policy.tokenizer
        export_sd = None
        if rank == 0:
            manifest, export_sd = export_qwen35_bundle_from_state_dict(
                policy_cfg=policy.cfg,
                lm_config=lm_cfg_copy,
                tokenizer=tok_ref,
                full_sd=full_sd,
                out_dir=export_dir,
                export_dtype=torch.float32,
                extra_meta={"arm": "N1", "steps": 2, "sharding": "fsdp2"},
            )
            assert int(manifest["gated_deltanet_fp32_count"]) == EXPECTED_DELTANET_FP32_COUNT
        del full_sd
        dist.barrier()

        if rank == 0:
            assert export_sd is not None
            ref_pol = _build_qwen35_from_state_dict(
                policy_cfg=cfg,
                lm_config=lm_cfg_copy,
                tokenizer=tok_ref,
                state_dict=export_sd,
                device="cpu",
                param_dtype=torch.float32,
            )
            ref_pol.eval()

            cold_pol, cold_meta = load_nav_policy_bundle(
                export_dir,
                device="cpu",
                param_dtype=torch.float32,
            )
            cold_pol.eval()
            assert int(cold_meta["verified_fp32_count"]) == EXPECTED_DELTANET_FP32_COUNT

            probe_ds = SyntheticCausalNavDataset(num_samples=2, history_frames=4, image_size=64, seed=999)
            probe = nav_collate_fn([probe_ds[0], probe_ds[1]])
            with torch.no_grad():
                o_ref = ref_pol(
                    rgb_history=probe["rgb_history"],
                    frame_mask=probe["frame_mask"],
                    instructions=probe["instructions"],
                    proprio=probe["proprio"],
                )
                o_cold = cold_pol(
                    rgb_history=probe["rgb_history"],
                    frame_mask=probe["frame_mask"],
                    instructions=probe["instructions"],
                    proprio=probe["proprio"],
                )

            logits_diff = float((o_ref["action_logits"] - o_cold["action_logits"]).abs().max().item())
            stop_diff = float((o_ref["stop_logit"] - o_cold["stop_logit"]).abs().max().item())
            move_diff = float((o_ref["move_logits"] - o_cold["move_logits"]).abs().max().item())
            polar_diff = float((o_ref["aux_polar"] - o_cold["aux_polar"]).abs().max().item())
            assert logits_diff < 1e-6, f"Cold-reload action_logits diff too high: {logits_diff}"
            assert stop_diff < 1e-6, f"Cold-reload stop_logit diff too high: {stop_diff}"
            assert move_diff < 1e-6, f"Cold-reload move_logits diff too high: {move_diff}"
            assert polar_diff < 1e-6, f"Cold-reload aux_polar diff too high: {polar_diff}"

            Path(status_file).write_text(
                json.dumps(
                    {
                        "ok": True,
                        "losses": losses,
                        "verified_fp32_count": int(cold_meta["verified_fp32_count"]),
                        "logits_diff": logits_diff,
                        "stop_diff": stop_diff,
                        "move_diff": move_diff,
                        "polar_diff": polar_diff,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
    finally:
        dist.destroy_process_group()


def test_qwen35_fsdp2_2rank_gloo_fp32_gdn_grads_and_cold_reload_parity() -> None:
    """2-rank CPU Gloo FSDP2 on tiny Qwen35NavPolicy: 72/72 FP32 GDN, 2-step grads, frozen layers, 0.0 reload parity."""
    run_dir = ARTIFACT_DIR / "fsdp2_2rank_qwen35"
    export_dir = run_dir / "exported_bundle"
    status_file = run_dir / "status.json"
    run_dir.mkdir(parents=True, exist_ok=True)

    port = _find_free_port()
    mp.spawn(
        _fsdp2_qwen35_worker,
        args=(2, port, str(export_dir), str(status_file)),
        nprocs=2,
        join=True,
    )
    receipt = json.loads(status_file.read_text(encoding="utf-8"))
    assert receipt["ok"] is True
    assert receipt["verified_fp32_count"] == EXPECTED_DELTANET_FP32_COUNT
    assert receipt["logits_diff"] == 0.0
    assert receipt["stop_diff"] == 0.0
    assert receipt["move_diff"] == 0.0
    assert receipt["polar_diff"] == 0.0


def test_train_nav_vla_cli_qwen35_fsdp2_2rank_verify_cold_reload() -> None:
    """End-to-end 2-rank torchrun CLI smoke for `train_nav_vla.py --backbone-type qwen35 --sharding fsdp2 --verify-cold-reload`."""
    out_dir = ARTIFACT_DIR / "cli_qwen35_fsdp2_2rank"
    out_dir.mkdir(parents=True, exist_ok=True)
    port = _find_free_port()

    cmd = [
        sys.executable,
        "-m",
        "torch.distributed.run",
        "--nproc_per_node=2",
        f"--master_port={port}",
        str(WORK_DIR / "train_nav_vla.py"),
        "--arm",
        "N1",
        "--backbone-type",
        "qwen35",
        "--sharding",
        "fsdp2",
        "--synthetic-data",
        "--out-dir",
        str(out_dir),
        "--trainable-scope",
        "full",
        "--gradient-checkpointing",
        "--factorized-stop-head",
        "--subgoal-cond-move",
        "--drop-prev-action",
        "--proprio-mode",
        "none",
        "--balanced-batch-quota",
        "1,1,1,1",
        "--history-mode",
        "hybrid_4g4r",
        "--steps",
        "2",
        "--batch-size",
        "2",
        "--grad-accum",
        "2",
        "--history-frames",
        "4",
        "--image-size",
        "64",
        "--head-dim",
        "64",
        "--head-num-heads",
        "4",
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
        f"2-rank FSDP2 CLI train_nav_vla.py failed (rc={res.returncode}):\n"
        f"STDOUT:\n{res.stdout[-2500:]}\nSTDERR:\n{res.stderr[-2500:]}"
    )
    assert (out_dir / "TRAIN_COMPLETE").is_file()
    summary = json.loads((out_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "TRAIN_COMPLETE"
    assert summary["backbone_type"] == "qwen35"
    assert summary["sharding"] == "fsdp2"
    assert summary["world_size"] == 2
    assert summary["gated_deltanet_fp32_count"] == EXPECTED_DELTANET_FP32_COUNT
    assert summary["proprio_mode"] == "none"
    assert summary["factorized_stop_head"] is True
    assert summary["subgoal_cond_move"] is True
    assert summary["drop_prev_action"] is True
    receipt = summary["cold_reload_receipt"]
    assert receipt is not None and receipt["passed"] is True
    assert receipt["verified_fp32_count"] == EXPECTED_DELTANET_FP32_COUNT
    assert receipt["logits_max_abs_diff"] == 0.0
    assert receipt["polar_max_abs_diff"] == 0.0


def _write_mini_shard_dir(root: Path, scene_ids: List[str], prefix: str) -> None:
    ep_dir = root / "episodes"
    ep_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(42)
    records = []
    for idx, sc in enumerate(scene_ids):
        n_steps = 3
        jpegs = [
            encode_rgb_jpeg(rng.integers(0, 256, size=(32, 32, 3), dtype=np.uint8), image_size=32, quality=80)
            for _ in range(n_steps)
        ]
        offsets = np.zeros((n_steps + 1,), dtype=np.int64)
        for j, blob in enumerate(jpegs):
            offsets[j + 1] = offsets[j] + len(blob)
        ep_id = f"{prefix}_{idx}"
        relpath = f"episodes/ep_{ep_id}.npz"
        np.savez(
            root / relpath,
            jpeg_bytes=np.frombuffer(b"".join(jpegs), dtype=np.uint8),
            jpeg_offsets=offsets,
            proprio=np.zeros((n_steps, PROPRIO_DIM), dtype=np.float32),
            actions=np.array([1, 2, 0], dtype=np.int64),
            aux_polar=np.zeros((n_steps, AUX_POLAR_DIM), dtype=np.float32),
            polar_valid=np.ones((n_steps,), dtype=np.float32),
        )
        records.append(
            {
                "episode_id": ep_id,
                "trajectory_id": idx,
                "scene": sc,
                "instruction": f"Walk through {sc} and stop.",
                "num_steps": n_steps,
                "shard_relpath": relpath,
            }
        )
    (root / "index.json").write_text(
        json.dumps(
            {
                "schema": "r2rce_e2e_causal_shards_v1",
                "num_episodes": len(records),
                "total_steps": len(records) * 3,
                "scenes": sorted(set(scene_ids)),
                "episodes": records,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def test_exclude_scenes_filters_nav_dataset_and_recovery_shards() -> None:
    """`EXCLUDE_SCENES` strictly excludes all 5 `train_cal_dev` scenes across main & recovery shards; `NONE` opts out."""
    base = ARTIFACT_DIR / "exclude_scenes_test"
    main_dir = base / "main_shards"
    rec_dir = base / "recovery_shards"
    excluded_scenes = [s.strip() for s in DEFAULT_TRAIN_CAL_DEV_SCENES.split(",")]
    kept_scenes = ["2azQ1b91cZZ", "8194nk5LbLH", "EU6Fwq7SyZv"]
    all_scenes = excluded_scenes + kept_scenes

    _write_mini_shard_dir(main_dir, all_scenes, prefix="main")
    _write_mini_shard_dir(rec_dir, [excluded_scenes[0], kept_scenes[0]], prefix="rec")

    # 1. Default 5-scene train_cal_dev exclusion filters out every excluded scene from main + recovery shards
    allowed, parsed_excl = filter_excluded_scenes(main_dir, DEFAULT_TRAIN_CAL_DEV_SCENES)
    assert parsed_excl == sorted(excluded_scenes)
    assert allowed == sorted(kept_scenes)

    ds_filtered = R2RCETrajectoryDataset(
        shard_dir=main_dir,
        history_frames=4,
        image_size=32,
        history_mode="hybrid_4g4r",
        allowed_scenes=allowed,
        blocked_scenes=[],
        extra_shard_dirs=[rec_dir],
        load_action_labels=True,
    )
    found_scenes = {ep["scene"] for ep in ds_filtered.episodes}
    assert found_scenes == set(kept_scenes)
    assert found_scenes.isdisjoint(set(excluded_scenes))
    assert len(ds_filtered.episodes) == len(kept_scenes) + 1  # 3 main + 1 kept recovery ep
    for i in range(len(ds_filtered)):
        assert ds_filtered[i]["scene"] not in excluded_scenes

    # 2. Explicit `EXCLUDE_SCENES=NONE` (or empty string) disables exclusion cleanly
    assert parse_excluded_scenes("NONE") == []
    assert parse_excluded_scenes("none") == []
    allowed_none, excl_none = filter_excluded_scenes(main_dir, "NONE")
    assert allowed_none is None and excl_none == []
    ds_all = R2RCETrajectoryDataset(
        shard_dir=main_dir,
        history_frames=4,
        image_size=32,
        history_mode="hybrid_4g4r",
        allowed_scenes=allowed_none,
        blocked_scenes=[],
        extra_shard_dirs=[rec_dir],
        load_action_labels=True,
    )
    assert {ep["scene"] for ep in ds_all.episodes} == set(all_scenes)


def _tiny_cpu_policy() -> Qwen35NavPolicy:
    torch.manual_seed(11)
    cfg = NavPolicyConfig(backbone_type="qwen35", arm_name="N0", init_ckpt="", tap_layers=DEFAULT_TAP_LAYERS,
                          head_dim=64, head_num_heads=4, head_num_layers=2, image_size=64, history_frames=4, tiny=True)
    return Qwen35NavPolicy.from_backbone(cfg=cfg, param_dtype=torch.float32, gradient_checkpointing=False)


def _rotary_buffers(policy: nn.Module) -> Dict[str, torch.Tensor]:
    suffixes = ("rotary_emb.inv_freq", "rotary_pos_emb.inv_freq", "rotary_emb.original_inv_freq",
                "rotary_pos_emb.original_inv_freq")
    return {n: b for n, b in policy.named_buffers() if n.endswith(suffixes)}


@pytest.mark.parametrize("cast", ["bfloat16", "to_dtype", "to_dtype_positional", "half"])
def test_qwen35_nav_policy_casts_keep_rotary_inv_freq_and_gdn_fp32(cast: str) -> None:
    """Carbon P1-8: `.bfloat16()` / `.to(dtype=bf16)` / `.half()` keep rotary `inv_freq` + 72 GDN params exact FP32."""
    policy = _tiny_cpu_policy()
    before = {n: b.detach().clone() for n, b in _rotary_buffers(policy).items()}
    assert any(n.endswith("language_model.rotary_emb.inv_freq") for n in before), sorted(before)
    assert all(b.dtype == torch.float32 for b in before.values())
    if cast == "bfloat16":
        out = policy.bfloat16()
    elif cast == "to_dtype":
        out = policy.to(dtype=torch.bfloat16)
    elif cast == "to_dtype_positional":
        out = policy.to("cpu", torch.bfloat16)
    else:
        out = policy.half()
    assert out is policy
    after = _rotary_buffers(policy)
    assert sorted(after) == sorted(before)
    for n, b in after.items():
        assert b.dtype == torch.float32, f"{n} downcast to {b.dtype}"
        assert torch.equal(b, before[n]), f"{n} lost FP32 precision"
    # 72 GatedDeltaNet params stay FP32 (conv1d FP32 is an FSDP2 grouping invariant, not a cast invariant).
    cnt, _ = policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)
    assert cnt == EXPECTED_DELTANET_FP32_COUNT
    want = torch.float16 if cast == "half" else torch.bfloat16
    assert policy.lm.model.language_model.embed_tokens.weight.dtype == want


def test_spatial_v2_backbone_uses_cold_loader_and_tokenizer_subdir(tmp_path: Path) -> None:
    """Carbon P1-7: the `spatial_v2` branch imports a real loader and finds `<bundle>/tokenizer/` (fallback `<bundle>/`)."""
    import inspect

    import nav_policy as NP

    src = inspect.getsource(NP.Qwen35NavPolicy.from_backbone)
    assert "cold_load_consolidated_bundle" in src and "load_consolidated_spatial_v2" not in src
    assert "param_dtype=param_dtype" not in src.split("cold_load_consolidated_bundle(", 1)[1].split(")", 1)[0]
    ts_src = (WORK_DIR.parent / "spatial_v2" / "train_stage2.py").read_text(encoding="utf-8")
    assert "def cold_load_consolidated_bundle(" in ts_src and "dtype: Optional[torch.dtype] = None" in ts_src
    bundle = tmp_path / "bundle"
    (bundle / "tokenizer").mkdir(parents=True)
    with pytest.raises(FileNotFoundError, match="missing tokenizer"):
        resolve_spatial_v2_tokenizer_dir(bundle)
    (bundle / "tokenizer_config.json").write_text("{}")
    assert resolve_spatial_v2_tokenizer_dir(bundle) == bundle
    (bundle / "tokenizer" / "tokenizer.json").write_text("{}")
    assert resolve_spatial_v2_tokenizer_dir(bundle) == bundle / "tokenizer"


def test_orchard_launcher_syntax_and_defaults() -> None:
    """`orchard_train_nav_vla.sh` passes `bash -n` and sets FSDP2 + leak-free EXCLUDE_SCENES + offline defaults."""
    launcher = WORK_DIR / "orchard_train_nav_vla.sh"
    res = subprocess.run(["bash", "-n", str(launcher)], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"bash -n failed: {res.stderr}"
    txt = launcher.read_text(encoding="utf-8")
    assert 'SHARDING="${SHARDING:-fsdp2}"' in txt
    assert f'EXCLUDE_SCENES="${{EXCLUDE_SCENES:-{DEFAULT_TRAIN_CAL_DEV_SCENES}}}"' in txt
    assert "export HF_HUB_OFFLINE=1" in txt
    assert "export TRANSFORMERS_OFFLINE=1" in txt
    assert "--verify-cold-reload" in txt
    assert "/project/community/jjyeung/45e92888780e/envs/e_sv/bin" in txt
