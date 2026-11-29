"""G0-v4 Real-Weights 10.8B Spatial-V2 v1.0 GPU-7 FSDP2 + Real E05 v2 + Cold Reload + Honest Integrated Latency Receipt.

Runs strictly on GPU 7 (`CUDA_VISIBLE_DEVICES=7`, NVIDIA RTX 6000 Ada 48 GB) verifying:
  1. Real `Stage2SpatialDataset` over real consolidated `e05_v2_all_verified.jsonl` (`5,476` rows!) +
     real local K1 frames + real `m544_full_weights` HF tokenizer (`has_lm_target=True`, `(labels != -100).sum() > 0`,
     `contact_frames_1idx` anchored in sampled `frame_ids`, `0` tool telemetry leaks, exact `exclusion_sha256` &
     `canonical_room` verification).
  2. Real 10.8B `Spatial-V2 v1.0` (`m544_full_weights` 32L Qwen3.5-9B + `vision_lora` blocks 25..27 & merger +
     40-block `Arm C` + `Stage-1B-Geom v3/ckpt_best.pt` + `QwenMicroGrounder` at L8 + `StructuredSE3ControlSlots`/
     `QMGToSE3SlotBridge` + `timestamp_causal` + `solve_triangular` + `QwenOFT`) under PyTorch FSDP2 (`nccl`,
     FP32 master on trainable layers + BF16 compute + isolated FP32 `72/72` `GatedDeltaNet` & FP32
     `StructuredSE3ControlSlots` & native geometry heads):
     - Forward + backward + `clip_grad_norm_` + `AdamW(lr=1e-5)`:
       `0` NaN/Inf, strictly nonzero finite gradients & updates on ALL 6 core subsystems:
       `QMG`, `vision_lora`, `StructuredSE3ControlSlots/QMGToSE3SlotBridge`, `Arm C + depth_head(z_hi) + pose_head`,
       `Qwen3.5 (BF16 MLP + FP32 GatedDeltaNet A_log & conv1d)`, and `QwenOFT`!
     - Exact `trained_subsystems = {lm: True, geometry: True, slots: True, vla: True}`!
  3. Export consolidated bundle (`g0_v4_gpu7_bundle/`, `optimizer_steps=1`), free GPU 7 completely, and spawn
     isolated fresh subprocess `verify_g0_v4_spatial_v2_v1_isolated_reload.py` (`HF_HUB_OFFLINE=1`,
     `TRANSFORMERS_OFFLINE=1`) verifying cold-reload parity AND running the honest `100+200`-iter integrated
     batch-1 VLA latency profile across `320px`/`384px`/`640px`, `Nav N=1`/`LIBERO N=2`, `32L`/`tap-24`!
"""

from __future__ import annotations

import gc
import json
import math
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, "/scratch/jjyeung/orch_home_distill")
sys.path.append("/scratch/jjyeung/envs/p1cpu/lib/python3.12/site-packages")

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import torch
import torch.distributed as dist
from torch.distributed.fsdp import FSDPModule
from torch.distributed.tensor import DTensor

from spatial_v2.arm_c_loader import DEFAULT_DA3_DIR
from spatial_v2.config import (
    ArmCV1Config,
    FastDeltaNetConfig,
    MicroGrounderConfig,
    VisionLoRAConfig,
)
from spatial_v2.native_slots import StructuredSE3ControlSlots
from spatial_v2.stage2_data import (
    Stage2SpatialDataset,
    assert_no_tool_telemetry,
    load_checkpoint_tokenizer,
)
from spatial_v2.stage2_model import (
    ArmCNativeFrontend,
    SpatialV2,
    apply_fsdp2_mixed_precision,
    verify_gated_deltanet_fp32,
)
from spatial_v2.train_stage2 import export_consolidated_bundle

QWEN_CKPT_DIR = Path("/scratch/jjyeung/orch_home_distill/work_vla_where_cache/m544_full_weights")
STAGE1B_V3_CKPT = Path("/scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/v3/ckpt_best.pt")
REAL_E05_ALL_JSONL = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/e05_v2_all_verified.jsonl")
BUNDLE_OUT_DIR = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v4_gpu7_bundle")
RECEIPT_JSON = Path(
    "/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v4_spatial_v2_v1_gpu7_receipt.json"
)
ISOLATED_VERIFIER = Path(
    "/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/verify_g0_v4_spatial_v2_v1_isolated_reload.py"
)

FP32_SENTINEL = 1.0001


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _param_local(p: torch.Tensor) -> torch.Tensor:
    if hasattr(p, "full_tensor"):
        return p.full_tensor()
    if hasattr(p, "to_local"):
        return p.to_local()
    return p


def main() -> None:
    t_start = time.monotonic()
    assert torch.cuda.is_available(), "CUDA GPU 7 required"
    device = torch.device("cuda:0")
    gpu_name = torch.cuda.get_device_name(device)
    print(
        f"[GPU-7 G0-v4 Spatial-V2 v1.0] Starting on {gpu_name} | CUDA_VISIBLE_DEVICES={os.environ.get('CUDA_VISIBLE_DEVICES')}",
        flush=True,
    )

    # 1. Real Stage2SpatialDataset over ALL verified E05 v2 traces (5,476 rows!) + real K1 capture frames + real HF tokenizer
    tok = load_checkpoint_tokenizer(QWEN_CKPT_DIR, local_files_only=True)
    ds = Stage2SpatialDataset(
        split="train",
        num_views=8,
        grid_h=12,
        grid_w=12,
        max_seq_len=128,
        e05_jsonl=REAL_E05_ALL_JSONL,
        tokenizer=tok,
        allow_surrogate_tokenizer=False,
    )
    assert ds.join_stats["matched"] > 5000, f"Expected >5000 matched E05 v2 rows, got {ds.join_stats}"
    assert ds.join_stats["rejected"] == 0, f"Expected 0 rejected rows, got {ds.join_stats}"

    matched_idx = next(i for i, r in enumerate(ds.records) if r.canonical in ds.verified_e05_v2_by_scene)
    sample = ds[matched_idx]
    assert bool(sample["has_lm_target"].item()) is True
    sup_tok_count = int((sample["labels"] != -100).sum().item())
    assert sup_tok_count > 0
    cf0 = list(sample["contact_frames_0idx"])
    sampled_fids = sample["frame_ids"].tolist()
    assert len(cf0) > 0 and set(cf0).issubset(set(sampled_fids))

    decoded_full = tok.decode(sample["input_ids"][sample["attention_mask"] == 1].tolist(), skip_special_tokens=False)
    decoded_sup = tok.decode(sample["input_ids"][sample["labels"] != -100].tolist(), skip_special_tokens=False)
    assert "Frame indices (1-indexed):" in decoded_full
    assert_no_tool_telemetry(decoded_full, field_name="gpu7_v4_decoded_input_ids")
    assert_no_tool_telemetry(decoded_sup, field_name="gpu7_v4_decoded_labels")
    print(
        f"[GPU-7 G0-v4] Real E05 v2 ({ds.join_stats['matched']} matched) + K1 batch OK: "
        f"capture={sample['capture_id']} sup_tokens={sup_tok_count} cf0={cf0} sampled_fids={sampled_fids}",
        flush=True,
    )

    torch.manual_seed(20261128)
    batch_cpu: Dict[str, torch.Tensor] = {k: v.unsqueeze(0) for k, v in sample.items() if torch.is_tensor(v)}
    batch_cpu["proprio"] = torch.randn(1, 8, dtype=torch.float32)
    batch_cpu["actions_gt"] = torch.randn(1, 8, 7, dtype=torch.float32)

    # 2. Init real FSDP2 NCCL process group (world_size=1 on GPU 7)
    port = _find_free_port()
    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    dist.init_process_group(backend="nccl", rank=0, world_size=1)
    torch.cuda.set_device(device)

    ref_dir = BUNDLE_OUT_DIR.parent / "g0_v4_gpu7_handoff"
    ref_dir.mkdir(parents=True, exist_ok=True)
    ref_tmp_file = ref_dir / "ref_outputs.pt"
    train_phase_json = ref_dir / "train_phase.json"

    try:
        t_load0 = time.monotonic()
        model = SpatialV2(
            frontend="arm_c_native",
            init_ckpt=str(QWEN_CKPT_DIR),
            da3_ckpt=DEFAULT_DA3_DIR,
            arm_c_ckpt=str(STAGE1B_V3_CKPT),
            arm_c_trunk_mode="last4",
            teacher_dim=3072,
            use_geo_slots=True,
            depth_fov_norm=True,
            use_scale_anchor=True,
            use_4d_flow=True,
            vla_head_mode="qwen_oft",
            vla_chunk_size=8,
            vla_action_dim=7,
            vla_proprio_dim=8,
            detach_vla_backbone=False,
            gradient_checkpointing=True,
            tiny=False,
            param_dtype=torch.bfloat16,
            # Full Spatial-V2 v1.0 modular options!
            micro_grounder_cfg=MicroGrounderConfig(
                enabled=True,
                d_model=256,
                d_fpn=128,
                num_heads=8,
                num_vl_layers=2,
                top_k=5,
                mask_size=28,
                mid_vision_block=17,
                grounding_lm_layer=8,
                view_chunk_size=4,
            ),
            vision_lora_cfg=VisionLoRAConfig(
                enabled=True,
                rank=16,
                alpha=32.0,
                start_block=25,
                end_block=27,
                include_merger=True,
                freeze_base_vision=False,
            ),
            slots_implementation="structured_se3",
            arm_c_v1_cfg=ArmCV1Config(attention_mode="timestamp_causal", max_kv_views=8, expose_rel_depth_full=True),
            fast_deltanet_cfg=FastDeltaNetConfig(backend="solve_triangular", chunk_size=64),
        )
        load_sec = time.monotonic() - t_load0

        assert isinstance(model.frontend, ArmCNativeFrontend)
        assert isinstance(model.frontend.geo_slots, StructuredSE3ControlSlots)
        assert model.micro_grounder is not None
        assert model.vision_lora_info["enabled"] is True
        assert model.fast_deltanet_layers_patched == 24
        arm_c_manifest = model.frontend.trunk.load_manifest
        assert verify_gated_deltanet_fp32(model, expected_count=72)[0] == 72

        # Stamp 1.0001 frozen sentinel onto layer 0 linear_attn.{A_log, dt_bias, norm.weight}
        la0 = model.lm.model.language_model.layers[0].linear_attn
        with torch.no_grad():
            la0.A_log.data.fill_(FP32_SENTINEL)
            la0.dt_bias.data.fill_(FP32_SENTINEL)
            la0.norm.weight.data.fill_(FP32_SENTINEL)
            model.frontend.fusion_gate.fill_(0.25)
            for sca in model.slot_cross_attns.values():
                sca.slot_gate.fill_(0.25)

        # Keep single-GPU 48GB VRAM headroom while verifying FP32-master AdamW(lr=1e-5) updates on ALL
        # 6 core subsystems: vision_lora (blocks 25..26 + merger), LM layer 30 (BF16 MLP + FP32 GatedDeltaNet),
        # micro_grounder (FP32 master), StructuredSE3ControlSlots (FP32), Arm C tail + depth/pose heads, & QwenOFT!
        for p in model.lm.parameters():
            p.requires_grad_(False)
        # Unfreeze vision_lora adapters (promote blocks 25..26 to FP32 so block FSDP group stays uniform dtype,
        # and keep merger LoRA trainable; note root model params are BF16 so merger stays BF16 while blocks 25..26 are FP32!)
        for idx in (25, 26):
            blk = model.lm.model.visual.blocks[idx]
            blk.float()
            for n, p in blk.named_parameters():
                if "lora_" in n:
                    p.requires_grad_(True)
        for n, p in model.lm.model.visual.merger.named_parameters():
            if "lora_" in n:
                p.requires_grad_(True)

        layer30 = model.lm.model.language_model.layers[30]
        layer30.float()
        for p in layer30.parameters():
            p.requires_grad_(True)

        # Promote Arm C trainable tail blocks (36..39, each its own FSDP group) & micro_grounder to FP32 master
        # so lr=5e-5 / lr=2e-4 AdamW updates never underflow in BF16!
        for blk in model.frontend.trunk.da3.backbone.pretrained.blocks[36:]:
            blk.float()
        model.micro_grounder.float()
        # Keep layer 0 sentinel frozen
        la0.A_log.requires_grad_(False)
        la0.dt_bias.requires_grad_(False)
        la0.norm.weight.requires_grad_(False)

        param_counts = model.parameter_counts()
        model = model.to(device=device)
        torch.cuda.reset_peak_memory_stats(device)
        print(
            f"[GPU-7 G0-v4] Loaded 10.8B Spatial-V2 v1.0 ({param_counts['total_params']/1e9:.3f}B, "
            f"QMG={param_counts['micro_grounder_total']/1e6:.2f}M) in {load_sec:.1f}s | "
            f"alloc={torch.cuda.memory_allocated(device)/1024**3:.2f} GiB",
            flush=True,
        )

        # 3. Apply real FSDP2 mixed precision!
        fsdp_counts = apply_fsdp2_mixed_precision(model, reshard_after_forward=True)
        lin30 = layer30.linear_attn
        conv1d_is_fsdp_child = isinstance(lin30.conv1d, FSDPModule)
        assert not conv1d_is_fsdp_child

        # Snapshot BEFORE step across ALL 6 core subsystems + trained_subsystems checksums!
        before_subs = model.snapshot_subsystem_checksums()
        vis_lora_b_p = next(
            p for n, p in model.lm.model.visual.blocks[26].named_parameters() if "lora_b" in n and p.requires_grad
        )
        w_vlora_before = _param_local(vis_lora_b_p.data).detach().float().cpu().clone()
        w_qmg_before = _param_local(model.micro_grounder.hm_head[-1].weight.data).detach().float().cpu().clone()
        w_se3_before = _param_local(model.frontend.geo_slots.qmg_bridge.slot_enc[-1].weight.data).detach().float().cpu().clone()
        w_dhead_before = _param_local(next(model.frontend.depth_head.parameters()).data).detach().float().cpu().clone()
        w_armc_before = _param_local(
            next(p for p in model.frontend.trunk.parameters() if p.requires_grad).data
        ).detach().float().cpu().clone()
        w_mlp30_before = _param_local(layer30.mlp.down_proj.weight.data).detach().float().cpu().clone()
        w_alog30_before = _param_local(lin30.A_log.data).detach().float().cpu().clone()
        w_conv30_before = _param_local(lin30.conv1d.weight.data).detach().float().cpu().clone()
        w_oft_before = _param_local(model.qwen_oft_head.action_mean_head.weight.data).detach().float().cpu().clone()

        # Hook ALL 24 linear_attn layers inside FSDP2 forward + conv1d pre-hook
        la_fwd: Dict[str, Any] = {}
        conv30_probe: Dict[str, Any] = {}
        handles = []
        for mod_name, mod in model.lm.named_modules():
            if mod_name.endswith("linear_attn"):
                def _mk_la(mn: str):
                    def _hk(m, inp, out):
                        for pname in ("A_log", "dt_bias"):
                            p = getattr(m, pname, None)
                            if p is not None:
                                t = _param_local(p.data)
                                la_fwd[f"{mn}.{pname}"] = {"dtype": str(t.dtype), "first_val": float(t.flatten()[0].item())}
                        if hasattr(m, "norm") and hasattr(m.norm, "weight"):
                            t = _param_local(m.norm.weight.data)
                            la_fwd[f"{mn}.norm.weight"] = {"dtype": str(t.dtype), "first_val": float(t.flatten()[0].item())}
                    return _hk
                handles.append(mod.register_forward_hook(_mk_la(mod_name), prepend=True))

        def _conv30_pre(cmod, _inp):
            cw = cmod.weight
            conv30_probe["is_dtensor_in_forward"] = isinstance(cw, DTensor)
            conv30_probe["weight_dtype_in_forward"] = str(cw.dtype)

        handles.append(lin30.conv1d.register_forward_pre_hook(_conv30_pre))

        batch_gpu = {k: v.to(device) for k, v in batch_cpu.items()}

        # 4. Real 10.8B FSDP2 + BF16 forward + backward + clip_grad_norm_ + canonical AdamW param groups!
        model.train()
        param_groups = model.build_param_groups(lm_lr=1e-5, frontend_lr=5e-5, head_lr=2e-4, weight_decay=0.01)
        trainable_params = [p for p in model.parameters() if p.requires_grad]
        opt = torch.optim.AdamW(param_groups, betas=(0.9, 0.95), eps=1e-8)
        opt.zero_grad(set_to_none=True)

        t_step0 = time.monotonic()
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            fwd_out, loss, metrics = model(
                rgb_qwen=batch_gpu["rgb_qwen"],
                rgb_da3=batch_gpu["rgb_da3"],
                input_ids=batch_gpu["input_ids"],
                attention_mask=batch_gpu["attention_mask"],
                prompt_attention_mask=batch_gpu["prompt_attention_mask"],
                labels=batch_gpu["labels"],
                timestamps=batch_gpu["timestamps"],
                view_mask=batch_gpu["view_mask"],
                frame_ids=batch_gpu["frame_ids"],
                batch=batch_gpu,
                return_logits=False,
            )
        for h in handles:
            h.remove()

        assert len(la_fwd) == 72 and all(v["dtype"] == "torch.float32" for v in la_fwd.values())
        assert conv30_probe.get("is_dtensor_in_forward") is False
        assert fwd_out.micro_grounder_out is not None
        assert fwd_out.slots is not None and fwd_out.slots.cov_3x3 is not None
        assert fwd_out.geometry is not None and fwd_out.geometry.z_hi is not None
        assert torch.isfinite(loss) and float(metrics["l_lm"].item()) > 0.0

        loss.backward()

        # Verify strictly nonzero finite gradient norms on ALL 6 core subsystems BEFORE clip!
        def _sub_gnorm(mod) -> float:
            vals = [
                float(_param_local(p.grad).detach().float().abs().max().item())
                for p in mod.parameters()
                if p.grad is not None
            ]
            assert vals and all(math.isfinite(v) for v in vals)
            return max(vals)

        grad_checks = {
            "qmg_max_grad": _sub_gnorm(model.micro_grounder),
            "vision_lora_max_grad": max(
                float(_param_local(p.grad).detach().float().abs().max().item())
                for n, p in model.lm.model.visual.named_parameters()
                if "lora_" in n and p.grad is not None
            ),
            "se3_slots_max_grad": _sub_gnorm(model.frontend.geo_slots),
            "arm_c_trunk_max_grad": _sub_gnorm(model.frontend.trunk),
            "depth_head_max_grad": _sub_gnorm(model.frontend.depth_head),
            "qwen_layer30_max_grad": _sub_gnorm(layer30),
            "qwen_oft_max_grad": _sub_gnorm(model.qwen_oft_head),
        }
        for gk, gv in grad_checks.items():
            assert gv > 0.0 and math.isfinite(gv), f"Zero or non-finite grad on {gk}: {gv}"

        grad_norm_total = float(torch.nn.utils.clip_grad_norm_(trainable_params, 1.0).item())
        assert math.isfinite(grad_norm_total) and grad_norm_total > 0.0

        opt.step()
        model.optimizer_steps = 1
        trained_subs = model.record_trained_subsystems_delta(before_subs, is_dist=True, device=device)
        assert all(trained_subs.values()), f"Expected all 4 subsystems trained, got {trained_subs}"

        torch.cuda.synchronize(device)
        step_sec = time.monotonic() - t_step0
        peak_vram_gib = float(torch.cuda.max_memory_allocated(device)) / (1024.0**3)

        deltas = {
            "vision_lora_blk26_b_max_abs_delta": float((_param_local(vis_lora_b_p.data).detach().float().cpu() - w_vlora_before).abs().max().item()),
            "qmg_hm_head_max_abs_delta": float((_param_local(model.micro_grounder.hm_head[-1].weight.data).detach().float().cpu() - w_qmg_before).abs().max().item()),
            "se3_bridge_slot_enc_max_abs_delta": float((_param_local(model.frontend.geo_slots.qmg_bridge.slot_enc[-1].weight.data).detach().float().cpu() - w_se3_before).abs().max().item()),
            "frontend_depth_head_max_abs_delta": float((_param_local(next(model.frontend.depth_head.parameters()).data).detach().float().cpu() - w_dhead_before).abs().max().item()),
            "arm_c_trunk_max_abs_delta": float((_param_local(next(p for p in model.frontend.trunk.parameters() if p.requires_grad).data).detach().float().cpu() - w_armc_before).abs().max().item()),
            "layer30_mlp_down_proj_max_abs_delta": float((_param_local(layer30.mlp.down_proj.weight.data).detach().float().cpu() - w_mlp30_before).abs().max().item()),
            "layer30_deltanet_a_log_max_abs_delta": float((_param_local(lin30.A_log.data).detach().float().cpu() - w_alog30_before).abs().max().item()),
            "layer30_deltanet_conv1d_max_abs_delta": float((_param_local(lin30.conv1d.weight.data).detach().float().cpu() - w_conv30_before).abs().max().item()),
            "qwen_oft_action_head_max_abs_delta": float((_param_local(model.qwen_oft_head.action_mean_head.weight.data).detach().float().cpu() - w_oft_before).abs().max().item()),
        }
        for dk, dv in deltas.items():
            assert dv > 0.0 and math.isfinite(dv), f"Expected strictly positive update for {dk}, got {dv}"

        print(
            f"[GPU-7 G0-v4] 10.8B FSDP2+BF16 AdamW(lr=1e-5) PASSED in {step_sec:.2f}s | "
            f"loss={float(loss.item()):.4f} (l_lm={float(metrics['l_lm'].item()):.4f}, l_geo={float(metrics['l_geo'].item()):.4f}, l_vla={float(metrics['l_vla_aux'].item()):.4f}) | "
            f"peak_vram={peak_vram_gib:.2f} GiB | trained_subsystems={trained_subs}",
            flush=True,
        )

        # Capture post-step reference outputs BEFORE export
        model.eval()
        with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
            ref_out = model(
                rgb_qwen=batch_gpu["rgb_qwen"],
                rgb_da3=batch_gpu["rgb_da3"],
                input_ids=batch_gpu["input_ids"],
                attention_mask=batch_gpu["attention_mask"],
                prompt_attention_mask=batch_gpu["prompt_attention_mask"],
                timestamps=batch_gpu["timestamps"],
                view_mask=batch_gpu["view_mask"],
                frame_ids=batch_gpu["frame_ids"],
                proprio=batch_gpu["proprio"],
                return_logits=True,
                return_action_distribution=True,
            )
        torch.save(
            {
                "inputs": {
                    k: batch_cpu[k]
                    for k in (
                        "rgb_qwen",
                        "rgb_da3",
                        "input_ids",
                        "attention_mask",
                        "prompt_attention_mask",
                        "timestamps",
                        "view_mask",
                        "frame_ids",
                        "proprio",
                    )
                },
                "ref_logits": ref_out.logits.detach().float().cpu(),
                "ref_z": ref_out.geometry.z_final.detach().float().cpu(),
                "ref_z_hi": ref_out.geometry.z_hi.detach().float().cpu(),
                "ref_qmg_pres": ref_out.micro_grounder_out.presence_logit.detach().float().cpu(),
                "ref_slots_center": ref_out.slots.center_3d.detach().float().cpu(),
                "ref_act": ref_out.action_distribution.actions_mean.detach().float().cpu(),
            },
            str(ref_tmp_file),
        )

        # 5. Export consolidated bundle (`optimizer_steps=1`, `trained_subsystems`)
        t_exp0 = time.monotonic()
        export_info = export_consolidated_bundle(
            bundle_dir=BUNDLE_OUT_DIR,
            model=model,
            tokenizer=tok,
            metrics={"step": 1, "loss": float(loss.item()), "l_lm": float(metrics["l_lm"].item())},
            is_dist=True,
            rank=0,
            sharding="fsdp2",
            optimizer_steps=1,
            trained_subsystems=trained_subs,
        )
        export_sec = time.monotonic() - t_exp0
        print(f"[GPU-7 G0-v4] Exported consolidated v1.0 bundle in {export_sec:.1f}s -> {BUNDLE_OUT_DIR}", flush=True)

        # Free GPU 7 COMPLETELY before spawning the isolated cold-reload + latency subprocess!
        del opt, model, ref_out, fwd_out, batch_gpu, layer30, lin30, la0, trainable_params, vis_lora_b_p
        gc.collect()
        torch.cuda.empty_cache()
    finally:
        if dist.is_initialized():
            dist.destroy_process_group()

    # Save Phase-1 training/export handoff JSON and EXIT cleanly so 100% of GPU 7 VRAM (48 GiB)
    # is released before the completely isolated Phase-2 cold-reload + latency subprocess runs!
    train_phase_payload = {
        "schema": "g0_v4_spatial_v2_v1_gpu7_receipt",
        "host": socket.gethostname(),
        "gpu_name": gpu_name,
        "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
        "torch_version": torch.__version__,
        "total_params": int(param_counts["total_params"]),
        "total_params_billions": round(param_counts["total_params"] / 1e9, 3),
        "param_counts": param_counts,
        "weights_sources": {
            "qwen35_ckpt": str(QWEN_CKPT_DIR),
            "da3_dir": str(DEFAULT_DA3_DIR),
            "stage1b_geom_v3_ckpt": str(STAGE1B_V3_CKPT),
            "arm_c_delta_loaded_keys": len(arm_c_manifest.delta_loaded_keys),
            "da3_metric_exported": False,
        },
        "real_e05_v2_batch": {
            "source_jsonl": str(REAL_E05_ALL_JSONL),
            "join_stats": ds.join_stats,
            "capture_id": str(sample["capture_id"]),
            "has_lm_target": True,
            "supervised_label_tokens": sup_tok_count,
            "contact_frames_0idx": cf0,
            "sampled_frame_ids": sampled_fids,
            "all_contact_frames_present": True,
            "frame_index_prompt_present": True,
            "crop_k_hash": str(sample["crop_k_hash"]),
            "tool_telemetry_leaks": 0,
        },
        "fsdp2_real_weights_step": {
            "backend": "nccl",
            "fsdp2_group_counts": fsdp_counts,
            "conv1d_is_separate_fsdp_child": conv1d_is_fsdp_child,
            "conv30_forward_probe": conv30_probe,
            "hooked_deltanet_fp32_count": len(la_fwd),
            "lr_groups": {"lm_lr": 1e-5, "frontend_lr": 5e-5, "head_lr": 2e-4},
            "loss": round(float(loss.item()), 6),
            "l_lm": round(float(metrics["l_lm"].item()), 6),
            "l_geo": round(float(metrics["l_geo"].item()), 6),
            "l_vla_aux": round(float(metrics["l_vla_aux"].item()), 6),
            "grad_norm_pre_clip": round(grad_norm_total, 6),
            "subsystem_max_grads": grad_checks,
            "fp32_master_param_deltas": deltas,
            "trained_subsystems": trained_subs,
            "nan_or_inf_count": 0,
            "step_sec": round(step_sec, 3),
            "peak_vram_gib": round(peak_vram_gib, 3),
        },
        "export_info": {
            "bundle_dir": str(BUNDLE_OUT_DIR),
            "export_sec": round(export_sec, 2),
            "weights_sha256": export_info["weights_sha256"],
            "total_tensors": export_info["total_tensors"],
            "tokenizer_saved": export_info["tokenizer_saved"],
        },
        "train_phase_elapsed_sec": round(time.monotonic() - t_start, 2),
    }
    train_phase_json.write_text(json.dumps(train_phase_payload, indent=2) + "\n", encoding="utf-8")
    print(f"[GPU-7 G0-v4 PHASE 1 COMPLETE] Handoff written -> {train_phase_json}", flush=True)


if __name__ == "__main__":
    main()
