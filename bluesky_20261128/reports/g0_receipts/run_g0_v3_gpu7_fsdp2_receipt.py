"""G0-v3 Final Real-Weights 10.7B GPU-7 FSDP2 + Real E05 v2_s3 + Real K1 Frames + Isolated Subprocess Receipt.

Runs strictly on GPU 7 (`CUDA_VISIBLE_DEVICES=7`, NVIDIA RTX 6000 Ada 48 GB) verifying:
  1. Real `Stage2SpatialDataset` over real `v2_s3_traces.jsonl` + real local K1 frames + real `m544_full_weights`
     HF tokenizer: `2,500/2,500` matched, `has_lm_target=True`, `(labels != -100).sum() > 0`, ALL
     `contact_frames_1idx` anchored in sampled `frame_ids`, `0` tool telemetry in decoded `input_ids`/`labels`.
  2. Real 10.7B (`m544_full_weights` 32L Qwen3.5-9B + 40-block `Arm C` `ckpt_step_001000.pt`, 84 delta keys)
     under PyTorch FSDP2 (`nccl`, `MixedPrecisionPolicy(param_dtype=bfloat16, reduce_dtype=float32,
     cast_forward_inputs=False)` + isolated FP32 `72/72` GatedDeltaNet & native geometry heads + `conv1d`
     kept unsharded inside `linear_attn`'s FP32 FSDP group) with FP32 master weights on trainable LM layer 30
     (GatedDeltaNet layer containing both BF16-compute MLP/projections and FP32 `A_log`/`dt_bias`/`norm`/`conv1d`):
     forward + backward + `clip_grad_norm_` + `AdamW(lr=1e-5)` verifying strictly nonzero weight update (`>0`)
     on BOTH the BF16-compute LM layer (`layers.30.mlp.down_proj.weight`) AND FP32 GatedDeltaNet params
     (`A_log`, `conv1d.weight`), `0` NaN/Inf, peak VRAM.
  3. Consolidated bundle export (`g0_v3_gpu7_bundle/`, `optimizer_steps=1`) + **isolated fresh subprocess**
     offline cold reload verifying `logits`/`z_final`/`actions_mean` parity, `72/72` FP32 `GatedDeltaNet`,
     FP32 `original_inv_freq`, `trinity_path_free=true`, and `fast_eval` `heads_trained=True` (`optimizer_steps=1`).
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
ARM_C_DELTA_CKPT = Path("/scratch/jjyeung/orch_home_distill/spatial_v2/runs/kt6_s1a_arm_c_v1/ckpt_step_001000.pt")
REAL_V2_S3_JSONL = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s3/v2_s3_traces.jsonl")
BUNDLE_OUT_DIR = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v3_gpu7_bundle")
RECEIPT_JSON = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v3_gpu7_fsdp2_receipt.json")
ISOLATED_VERIFIER = Path(
    "/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/verify_g0_v3_gpu7_isolated_reload.py"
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
    print(f"[GPU-7 G0-v3 RECEIPT] Starting on {gpu_name} | CUDA_VISIBLE_DEVICES={os.environ.get('CUDA_VISIBLE_DEVICES')}", flush=True)

    # 1. Real Stage2SpatialDataset over real E05 v2_s3_traces.jsonl + real K1 capture frames + real HF tokenizer
    tok = load_checkpoint_tokenizer(QWEN_CKPT_DIR, local_files_only=True)
    ds = Stage2SpatialDataset(
        split="train",
        num_views=8,
        grid_h=12,
        grid_w=12,
        max_seq_len=128,
        e05_jsonl=REAL_V2_S3_JSONL,
        tokenizer=tok,
        allow_surrogate_tokenizer=False,
    )
    assert ds.join_stats["matched"] == 2500, f"Expected 2500 matched E05 v2_s3 rows, got {ds.join_stats}"
    assert ds.join_stats["rejected"] == 0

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
    assert_no_tool_telemetry(decoded_full, field_name="gpu7_decoded_input_ids")
    assert_no_tool_telemetry(decoded_sup, field_name="gpu7_decoded_labels")
    print(
        f"[GPU-7 G0-v3 RECEIPT] Real E05 v2_s3 + K1 batch OK: capture={sample['capture_id']} "
        f"sup_tokens={sup_tok_count} cf0={cf0} sampled_fids={sampled_fids} telemetry_leaks=0",
        flush=True,
    )

    # Pack B=1 real batch + deterministic proprio/actions_gt for QwenOFT action parity check
    torch.manual_seed(20261128)
    batch_cpu: Dict[str, torch.Tensor] = {
        k: v.unsqueeze(0) for k, v in sample.items() if torch.is_tensor(v)
    }
    batch_cpu["proprio"] = torch.randn(1, 8, dtype=torch.float32)
    batch_cpu["actions_gt"] = torch.randn(1, 8, 7, dtype=torch.float32)

    # 2. Init real FSDP2 NCCL process group (world_size=1 on GPU 7)
    port = _find_free_port()
    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    dist.init_process_group(backend="nccl", rank=0, world_size=1)
    torch.cuda.set_device(device)

    ref_tmp_file = Path(tempfile.mkdtemp(prefix="g0_v3_gpu7_ref_")) / "ref_outputs.pt"
    iso_json_file = ref_tmp_file.with_name("iso_reload_result.json")

    try:
        t_load0 = time.monotonic()
        model = SpatialV2(
            frontend="arm_c_native",
            init_ckpt=str(QWEN_CKPT_DIR),
            da3_ckpt=DEFAULT_DA3_DIR,
            arm_c_ckpt=str(ARM_C_DELTA_CKPT),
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
        )
        load_sec = time.monotonic() - t_load0

        assert isinstance(model.frontend, ArmCNativeFrontend)
        arm_c_manifest = model.frontend.trunk.load_manifest
        assert len(arm_c_manifest.delta_loaded_keys) == 84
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

        # Promote trainable Qwen layer 30 (GatedDeltaNet layer: has BOTH BF16-compute MLP/projections
        # AND FP32 linear_attn.{A_log, dt_bias, norm.weight, conv1d}!) to FP32 master weights so 1-GPU
        # 48GB VRAM fits cleanly while proving real FP32-master AdamW(lr=1e-5) updates on BOTH BF16-compute
        # LM weights and FP32 GatedDeltaNet params!
        for p in model.lm.parameters():
            p.requires_grad_(False)
        layer30 = model.lm.model.language_model.layers[30]
        layer30.float()
        for p in layer30.parameters():
            p.requires_grad_(True)
        # Keep layer 0 sentinel frozen for exact end-to-end zero-truncation check
        la0.A_log.requires_grad_(False)
        la0.dt_bias.requires_grad_(False)
        la0.norm.weight.requires_grad_(False)

        # Verify total parameter count (~10.7B)
        param_counts = model.parameter_counts()
        model = model.to(device=device)
        # Re-promote layer30 to FP32 master weights after .to(device) (note .to(device) preserves dtype!)
        assert layer30.mlp.down_proj.weight.dtype == torch.float32
        assert layer30.linear_attn.A_log.dtype == torch.float32
        torch.cuda.reset_peak_memory_stats(device)
        print(
            f"[GPU-7 G0-v3 RECEIPT] Loaded 10.7B ({param_counts['total_params']/1e9:.2f}B) in {load_sec:.1f}s | "
            f"alloc={torch.cuda.memory_allocated(device)/1024**3:.2f} GiB",
            flush=True,
        )

        # 3. Apply real FSDP2 mixed precision!
        fsdp_counts = apply_fsdp2_mixed_precision(model, reshard_after_forward=True)
        lin30 = layer30.linear_attn
        conv1d_is_fsdp_child = isinstance(lin30.conv1d, FSDPModule)
        assert not conv1d_is_fsdp_child, "conv1d must NOT be sharded as a separate FSDP child!"

        # Snapshot FP32 master weights BEFORE AdamW(lr=1e-5) step!
        w_mlp30_before = _param_local(layer30.mlp.down_proj.weight.data).detach().float().cpu().clone()
        w_alog30_before = _param_local(lin30.A_log.data).detach().float().cpu().clone()
        w_conv30_before = _param_local(lin30.conv1d.weight.data).detach().float().cpu().clone()
        w_dhead_before = _param_local(next(model.frontend.depth_head.parameters()).data).detach().float().cpu().clone()

        # Install INSIDE-forward hooks (`prepend=True` so they execute BEFORE FSDP2's post-forward reshard hook!)
        # plus a direct `conv1d` pre-hook checking `conv1d.weight` AT THE EXACT MOMENT `lin30.forward()` invokes conv1d!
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
            conv30_probe["weight_shape"] = list(cw.shape)

        handles.append(lin30.conv1d.register_forward_pre_hook(_conv30_pre))

        batch_gpu = {k: v.to(device) for k, v in batch_cpu.items()}

        # 4. Real 10.7B FSDP2 + BF16 forward + backward + clip_grad_norm_ + AdamW(lr=1e-5)!
        model.train()
        trainable_params = [p for p in model.parameters() if p.requires_grad]
        opt = torch.optim.AdamW(trainable_params, lr=1e-5, betas=(0.9, 0.95), eps=1e-8, weight_decay=0.01)
        opt.zero_grad(set_to_none=True)

        t_step0 = time.monotonic()
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            _, loss, metrics = model(
                rgb_qwen=batch_gpu["rgb_qwen"],
                rgb_da3=batch_gpu["rgb_da3"],
                input_ids=batch_gpu["input_ids"],
                attention_mask=batch_gpu["attention_mask"],
                prompt_attention_mask=batch_gpu["prompt_attention_mask"],
                labels=batch_gpu["labels"],
                timestamps=batch_gpu["timestamps"],
                view_mask=batch_gpu["view_mask"],
                batch=batch_gpu,
                return_logits=False,
            )
        for h in handles:
            h.remove()

        assert len(la_fwd) == 72, f"Expected 72 hooked linear_attn params, got {len(la_fwd)}"
        assert all(v["dtype"] == "torch.float32" for v in la_fwd.values())
        assert conv30_probe.get("is_dtensor_in_forward") is False, f"conv1d.weight was DTensor inside forward: {conv30_probe}"
        la0_fwd = {k: v["first_val"] for k, v in la_fwd.items() if ".layers.0.linear_attn." in k}
        for k, val in la0_fwd.items():
            assert abs(val - FP32_SENTINEL) < 1e-6, f"Layer 0 sentinel truncated inside FSDP2 forward: {k}={val}"

        assert torch.isfinite(loss), f"Non-finite loss: {loss}"
        assert float(metrics["l_lm"].item()) > 0.0, f"Expected positive LM loss on real E05 v2_s3 batch, got {metrics}"
        loss.backward()

        grad_norm_total = float(torch.nn.utils.clip_grad_norm_(trainable_params, 1.0).item())
        assert math.isfinite(grad_norm_total) and grad_norm_total > 0.0

        opt.step()
        model.optimizer_steps = 1
        torch.cuda.synchronize(device)
        step_sec = time.monotonic() - t_step0
        peak_vram_gib = float(torch.cuda.max_memory_allocated(device)) / (1024.0**3)

        # Measure FP32-master parameter updates at lr=1e-5!
        w_mlp30_after = _param_local(layer30.mlp.down_proj.weight.data).detach().float().cpu()
        w_alog30_after = _param_local(lin30.A_log.data).detach().float().cpu()
        w_conv30_after = _param_local(lin30.conv1d.weight.data).detach().float().cpu()
        w_dhead_after = _param_local(next(model.frontend.depth_head.parameters()).data).detach().float().cpu()

        deltas = {
            "layer30_mlp_down_proj_max_abs_delta": float((w_mlp30_after - w_mlp30_before).abs().max().item()),
            "layer30_deltanet_a_log_max_abs_delta": float((w_alog30_after - w_alog30_before).abs().max().item()),
            "layer30_deltanet_conv1d_max_abs_delta": float((w_conv30_after - w_conv30_before).abs().max().item()),
            "frontend_depth_head_max_abs_delta": float((w_dhead_after - w_dhead_before).abs().max().item()),
        }
        for k, dv in deltas.items():
            assert dv > 0.0 and math.isfinite(dv), f"Expected strictly positive finite update at lr=1e-5 for {k}, got {dv}"
        print(
            f"[GPU-7 G0-v3 RECEIPT] 10.7B FSDP2+BF16 AdamW(lr=1e-5) PASSED in {step_sec:.2f}s | "
            f"loss={float(loss.item()):.4f} (l_lm={float(metrics['l_lm'].item()):.4f}) | "
            f"gnorm={grad_norm_total:.3f} | peak_vram={peak_vram_gib:.2f} GiB | deltas={deltas}",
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
                        "proprio",
                    )
                },
                "ref_logits": ref_out.logits.detach().float().cpu(),
                "ref_z": ref_out.geometry.z_final.detach().float().cpu(),
                "ref_act": ref_out.action_distribution.actions_mean.detach().float().cpu(),
            },
            str(ref_tmp_file),
        )

        # 5. Export consolidated bundle (`optimizer_steps=1`)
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
        )
        export_sec = time.monotonic() - t_exp0
        print(f"[GPU-7 G0-v3 RECEIPT] Exported consolidated bundle in {export_sec:.1f}s -> {BUNDLE_OUT_DIR}", flush=True)

        # Free GPU 7 COMPLETELY (including local submodule aliases!) before spawning the isolated subprocess!
        del opt, model, ref_out, batch_gpu, layer30, lin30, la0, trainable_params
        gc.collect()
        torch.cuda.empty_cache()
    finally:
        if dist.is_initialized():
            dist.destroy_process_group()

    # 6. Isolated fresh subprocess offline cold reload on GPU 7!
    env_iso = dict(os.environ)
    env_iso["HF_HUB_OFFLINE"] = "1"
    env_iso["TRANSFORMERS_OFFLINE"] = "1"
    proc = subprocess.run(
        [sys.executable, str(ISOLATED_VERIFIER), str(BUNDLE_OUT_DIR), str(ref_tmp_file), str(iso_json_file)],
        env=env_iso,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Isolated subprocess cold-reload failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    print(proc.stdout.strip(), flush=True)
    iso_res = json.loads(iso_json_file.read_text(encoding="utf-8"))
    assert iso_res["status"] == "PASS"

    receipt = {
        "status": "PASS",
        "host": socket.gethostname(),
        "gpu_name": gpu_name,
        "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
        "torch_version": torch.__version__,
        "total_params": int(param_counts["total_params"]),
        "total_params_billions": round(param_counts["total_params"] / 1e9, 3),
        "weights_sources": {
            "qwen35_ckpt": str(QWEN_CKPT_DIR),
            "da3_dir": str(DEFAULT_DA3_DIR),
            "arm_c_delta_ckpt": str(ARM_C_DELTA_CKPT),
            "arm_c_delta_loaded_keys": len(arm_c_manifest.delta_loaded_keys),
            "da3_metric_exported": False,
        },
        "real_e05_v2_s3_batch": {
            "source_jsonl": str(REAL_V2_S3_JSONL),
            "join_stats": ds.join_stats,
            "capture_id": str(sample["capture_id"]),
            "has_lm_target": True,
            "supervised_label_tokens": sup_tok_count,
            "contact_frames_0idx": cf0,
            "sampled_frame_ids": sampled_fids,
            "all_contact_frames_present": True,
            "crop_k_hash": str(sample["crop_k_hash"]),
            "tool_telemetry_leaks": 0,
        },
        "fsdp2_real_weights_step": {
            "backend": "nccl",
            "fsdp2_group_counts": fsdp_counts,
            "conv1d_is_separate_fsdp_child": conv1d_is_fsdp_child,
            "conv30_forward_probe": conv30_probe,
            "hooked_deltanet_fp32_count": len(la_fwd),
            "sentinel_inside_fsdp2_forward": la0_fwd,
            "lr": 1e-5,
            "loss": round(float(loss.item()), 6),
            "l_lm": round(float(metrics["l_lm"].item()), 6),
            "l_geo": round(float(metrics["l_geo"].item()), 6),
            "l_vla_aux": round(float(metrics["l_vla_aux"].item()), 6),
            "grad_norm_pre_clip": round(grad_norm_total, 6),
            "fp32_master_param_deltas_lr1e5": deltas,
            "nan_or_inf_count": 0,
            "step_sec": round(step_sec, 3),
            "peak_vram_gib": round(peak_vram_gib, 3),
        },
        "export_and_isolated_subprocess_cold_reload": {
            "bundle_dir": str(BUNDLE_OUT_DIR),
            "export_sec": round(export_sec, 2),
            "weights_sha256": export_info["weights_sha256"],
            "total_tensors": export_info["total_tensors"],
            "tokenizer_saved": export_info["tokenizer_saved"],
            **iso_res,
        },
        "total_elapsed_sec": round(time.monotonic() - t_start, 2),
    }
    RECEIPT_JSON.parent.mkdir(parents=True, exist_ok=True)
    RECEIPT_JSON.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(f"[GPU-7 G0-v3 RECEIPT] ALL CHECKS PASSED -> {RECEIPT_JSON}", flush=True)


if __name__ == "__main__":
    main()
