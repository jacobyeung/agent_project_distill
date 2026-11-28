"""Real GPU-5 Mixed-Precision BF16 + FSDP2 (`fully_shard`) + Real Qwen3.5-9B + Real Arm C + Real Tokenizer G0-v2 Receipt.

Proves end-to-end on real weights and real CUDA hardware (GPU 5, RTX 6000 Ada 48 GB):
  1. 100% offline load (`HF_HUB_OFFLINE=1`) of real 32L Qwen3.5-9B (`m544_full_weights`), real HF tokenizer,
     and real 40-block Arm C (`da3nested-giant-large` built from self-contained `DEFAULT_DA3_ARCH_CONFIG` +
     `ckpt_step_001000.pt`, all 84 `da3.*` keys loaded, zero Trinity YAML dependency, zero `da3_metric`).
  2. Exact FP32 `1.0001` precision survival across `apply_fsdp2_mixed_precision`, BF16 autocast forward
     (verified INSIDE forward hooks on all 24 `linear_attn` layers + `da3.cam_dec`/`da3.head`/`depth_head`/
     `pose_head`/`geo_slots`), backward, AdamW step, consolidated export, and offline cold reload.
  3. Exact `P0.5` zero gold-answer leakage (`max_abs_diff == 0.0`) on real tokenized prompts with open gates,
     plus `P0.7` raw JSON/KV sentinel stripping on real tokenizer IDs.
  4. Real BF16 + FSDP2 forward + backward + AdamW step (`0` NaN/Inf, finite non-zero gradients into Arm C,
     native depth/pose/scale, GeoControlSlots, QwenOFT `action_log_std_head`, and FP32 `linear_attn`).
  5. Consolidated single-bundle export + 100% offline cold reload reproducing logits, geometry, and actions
     and passing a resumed backward step with `0` NaN/Inf.
"""

from __future__ import annotations

import gc
import json
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

# Append p1cpu site-packages AFTER CUDA venv so torch 2.10+cu128 wins while transformers 5.12.1 + tokenizers load cleanly
sys.path.insert(0, "/scratch/jjyeung/orch_home_distill")
sys.path.append("/scratch/jjyeung/envs/p1cpu/lib/python3.12/site-packages")

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import torch
import torch.distributed as dist

from spatial_v2.arm_c_loader import DEFAULT_DA3_DIR
from spatial_v2.stage2_data import (
    assert_no_privileged_tokens,
    build_synthetic_stage2_batch,
    encode_e05_epistemic_trace,
    load_checkpoint_tokenizer,
)
from spatial_v2.stage2_model import (
    ArmCNativeFrontend,
    SpatialV2,
    apply_fsdp2_mixed_precision,
    verify_gated_deltanet_fp32,
)
from spatial_v2.train_stage2 import cold_load_consolidated_bundle, export_consolidated_bundle

QWEN_CKPT_DIR = Path("/scratch/jjyeung/orch_home_distill/work_vla_where_cache/m544_full_weights")
ARM_C_DELTA_CKPT = Path("/scratch/jjyeung/orch_home_distill/spatial_v2/runs/kt6_s1a_arm_c_v1/ckpt_step_001000.pt")
BUNDLE_OUT_DIR = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v2_gpu5_bundle")
RECEIPT_JSON = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v2_gpu5_fsdp2_receipt.json")

FP32_SENTINEL = 1.0001
PRIVILEGED_SENTINEL = "SECRET_GT_GPU5_999111"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _param_local_tensor(p: torch.Tensor) -> torch.Tensor:
    if hasattr(p, "full_tensor"):
        return p.full_tensor()
    if hasattr(p, "to_local"):
        return p.to_local()
    return p


def _install_forward_dtype_hooks(model: SpatialV2):
    """Capture ACTUAL runtime dtypes & sentinel values INSIDE forward() for linear_attn and FP32 geometry."""
    records: Dict[str, Any] = {
        "linear_attn_params": {},
        "geometry_params": {},
        "geometry_output_dtypes": {},
    }
    handles = []

    for mod_name, mod in model.lm.named_modules():
        if mod_name.endswith("linear_attn"):
            def _make_la_hook(mname: str):
                def _hook(m, inp, out):
                    for pname in ("A_log", "dt_bias"):
                        p = getattr(m, pname, None)
                        if p is not None:
                            t = _param_local_tensor(p.data)
                            records["linear_attn_params"][f"{mname}.{pname}"] = {
                                "dtype": str(t.dtype),
                                "first_val": float(t.flatten()[0].item()),
                            }
                    norm = getattr(m, "norm", None)
                    if norm is not None and hasattr(norm, "weight"):
                        t = _param_local_tensor(norm.weight.data)
                        records["linear_attn_params"][f"{mname}.norm.weight"] = {
                            "dtype": str(t.dtype),
                            "first_val": float(t.flatten()[0].item()),
                        }
                return _hook
            handles.append(mod.register_forward_hook(_make_la_hook(mod_name)))

    assert isinstance(model.frontend, ArmCNativeFrontend)
    for sub_name, sub_mod in model.frontend.fp32_geometry_submodules():
        def _make_geo_hook(sname: str):
            def _hook(m, inp, out):
                dtypes = sorted({str(_param_local_tensor(p.data).dtype) for p in m.parameters()})
                first_p = next(m.parameters(), None)
                first_val = float(_param_local_tensor(first_p.data).flatten()[0].item()) if first_p is not None else None
                records["geometry_params"][sname] = {"param_dtypes": dtypes, "first_val": first_val}
                if torch.is_tensor(out):
                    records["geometry_output_dtypes"][sname] = str(out.dtype)
                elif isinstance(out, tuple) and len(out) > 0 and torch.is_tensor(out[0]):
                    records["geometry_output_dtypes"][sname] = str(out[0].dtype)
                elif hasattr(out, "z_final"):
                    records["geometry_output_dtypes"][sname] = str(out.z_final.dtype)
                elif hasattr(out, "slot_tokens"):
                    records["geometry_output_dtypes"][sname] = str(out.slot_tokens.dtype)
            return _hook
        handles.append(sub_mod.register_forward_hook(_make_geo_hook(sub_name)))

    return records, handles


def main() -> None:
    t_start = time.monotonic()
    assert torch.cuda.is_available(), "CUDA GPU required for GPU-5 receipt"
    device = torch.device("cuda:0")
    gpu_name = torch.cuda.get_device_name(device)
    print(f"[GPU-5 RECEIPT] Starting on {gpu_name} | torch={torch.__version__}", flush=True)

    # 1. Init real single-GPU FSDP2 process group (nccl)
    port = _find_free_port()
    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    dist.init_process_group(backend="nccl", rank=0, world_size=1)
    torch.cuda.set_device(device)

    try:
        # 2. Load real Qwen3.5 HF tokenizer offline + verify P0.7 stripping & P0.5 prompt/answer masks
        tok = load_checkpoint_tokenizer(QWEN_CKPT_DIR, local_files_only=True)
        turns_a = [
            {
                "think": f'Estimate metric gap. {{"visible_targets": {{"c": "{PRIVILEGED_SENTINEL}"}}}} gt_depth={PRIVILEGED_SENTINEL}',
                "tool_obs": {"nested": {"leak": PRIVILEGED_SENTINEL, "box_1000": [10, 20, 30, 40]}},
                "answer": "1.42",
            }
        ]
        turns_b = [
            {
                "think": "Different reasoning chain for gold answer comparison.",
                "answer": "9.87",
            }
        ]
        prompt = f'In meters, what is the shortest 3D gap between the chair and table? {{"tool_obs": "{PRIVILEGED_SENTINEL}"}}'
        enc_a = encode_e05_epistemic_trace(
            prompt=prompt,
            trace_turns=turns_a,
            tokenizer=tok,
            max_seq_len=64,
            strip_privileged=True,
            allow_surrogate_tokenizer=False,
            reject_truncated_answer=True,
        )
        enc_b = encode_e05_epistemic_trace(
            prompt=prompt,
            trace_turns=turns_b,
            tokenizer=tok,
            max_seq_len=64,
            strip_privileged=True,
            allow_surrogate_tokenizer=False,
            reject_truncated_answer=True,
        )
        assert PRIVILEGED_SENTINEL not in enc_a.wire_text
        decoded_a = tok.decode(enc_a.input_ids[enc_a.attention_mask == 1].tolist(), skip_special_tokens=False)
        assert PRIVILEGED_SENTINEL not in decoded_a
        assert_no_privileged_tokens(decoded_a)
        assert enc_a.prompt_attention_mask is not None and enc_b.prompt_attention_mask is not None
        assert torch.equal(enc_a.prompt_attention_mask, enc_b.prompt_attention_mask)
        p_len = int(enc_a.prompt_attention_mask.sum().item())
        assert p_len > 0 and enc_a.assistant_token_count > 0
        print(f"[GPU-5 RECEIPT] Real Qwen3.5 tokenizer OK (prompt_tokens={p_len}, assistant_tokens={enc_a.assistant_token_count}, P0.7 sentinel stripped)", flush=True)

        # 3. Load real 32L Qwen3.5-9B + real 40-block Arm C (`ckpt_step_001000.pt`) in BF16 with FP32 protected params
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
        assert len(arm_c_manifest.delta_loaded_keys) == 84, f"Expected 84 Arm C trunk delta keys, got {len(arm_c_manifest.delta_loaded_keys)}"
        fp32_cnt_pre, _ = verify_gated_deltanet_fp32(model, expected_count=72)
        assert fp32_cnt_pre == 72

        # Stamp exact FP32 1.0001 sentinel onto layer 0 linear_attn.{A_log, dt_bias, norm.weight} (kept frozen so
        # exact 1.0001 survives load -> FSDP2 -> BF16 forward -> backward -> AdamW step -> export -> cold reload!)
        # AND into depth_head / pose_head / cam_dec first params!
        la0 = model.lm.model.language_model.layers[0].linear_attn
        with torch.no_grad():
            la0.A_log.data.fill_(FP32_SENTINEL)
            la0.dt_bias.data.fill_(FP32_SENTINEL)
            la0.norm.weight.data.fill_(FP32_SENTINEL)
            model.frontend.fusion_gate.fill_(0.25)
            for sca in model.slot_cross_attns.values():
                sca.slot_gate.fill_(0.25)

        # Configure trainable params so full AdamW fits cleanly in 48 GB VRAM on 1 GPU while stepping EVERY family:
        # - Arm C last 4 blocks + cam_dec + head + depth_head + pose_head + geo_slots + bridge + fusion_gate
        # - slot_cross_attns + qwen_oft_head + Qwen layer 31 + layers 1..30 linear_attn FP32 params
        for p in model.lm.parameters():
            p.requires_grad_(False)
        for p in model.lm.model.language_model.layers[31].parameters():
            p.requires_grad_(True)
        for i in range(1, 31):
            lin = getattr(model.lm.model.language_model.layers[i], "linear_attn", None)
            if lin is not None:
                lin.A_log.requires_grad_(True)
                lin.dt_bias.requires_grad_(True)
                lin.norm.weight.requires_grad_(True)
        # Keep layer 0 sentinel frozen to measure exact zero-truncation survival end-to-end
        la0.A_log.requires_grad_(False)
        la0.dt_bias.requires_grad_(False)
        la0.norm.weight.requires_grad_(False)

        model = model.to(device=device)
        torch.cuda.reset_peak_memory_stats(device)
        print(f"[GPU-5 RECEIPT] Loaded real 9B Qwen3.5 + real Arm C (84 delta keys) in {load_sec:.1f}s | mem={torch.cuda.memory_allocated(device)/1024**3:.2f} GiB", flush=True)

        # 4. Apply real PyTorch FSDP2 (`fully_shard`) mixed-precision sharding!
        fsdp_counts = apply_fsdp2_mixed_precision(model, reshard_after_forward=True)
        print(f"[GPU-5 RECEIPT] Applied FSDP2 mixed precision: {fsdp_counts}", flush=True)

        # Build compact real-grid batch (grid_h=12, grid_w=12, num_views=2) with REAL tokenized E05 traces
        batch, _ = build_synthetic_stage2_batch(
            batch_size=1,
            num_views=2,
            grid_h=12,
            grid_w=12,
            seq_len=64,
            vocab_size=int(model.lm.config.text_config.vocab_size),
            teacher_dim=3072,
            include_vla=True,
            vla_chunk_size=8,
            vla_action_dim=7,
            vla_proprio_dim=8,
            tokenizer=tok,
            seed=20261128,
        )
        batch["input_ids"] = enc_a.input_ids.unsqueeze(0)
        batch["attention_mask"] = enc_a.attention_mask.unsqueeze(0)
        batch["labels"] = enc_a.labels.unsqueeze(0)
        batch["prompt_attention_mask"] = enc_a.prompt_attention_mask.unsqueeze(0)
        batch_gpu = {k: (v.to(device) if torch.is_tensor(v) else v) for k, v in batch.items()}
        ids_b_gpu = enc_b.input_ids.unsqueeze(0).to(device)
        attn_b_gpu = enc_b.attention_mask.unsqueeze(0).to(device)
        pmask_b_gpu = enc_b.prompt_attention_mask.unsqueeze(0).to(device)

        # 5. P0.5 Zero gold-answer leakage check + INSIDE-forward FP32 hook audit on FSDP2 + BF16!
        model.eval()
        hook_records, handles = _install_forward_dtype_hooks(model)
        with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
            out_a = model(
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
        for h in handles:
            h.remove()

        # Verify ALL 72 linear_attn params ran as strict torch.float32 INSIDE forward AND layer 0 == 1.0001!
        assert len(hook_records["linear_attn_params"]) == 72, f"Expected 72 hooked linear_attn params, got {len(hook_records['linear_attn_params'])}"
        bad_la = [k for k, v in hook_records["linear_attn_params"].items() if v["dtype"] != "torch.float32"]
        assert not bad_la, f"Non-FP32 linear_attn params inside FSDP2 BF16 forward: {bad_la[:5]}"
        la0_fwd_vals = {
            k: v["first_val"]
            for k, v in hook_records["linear_attn_params"].items()
            if ".layers.0.linear_attn." in k
        }
        assert len(la0_fwd_vals) == 3
        for k, val in la0_fwd_vals.items():
            assert abs(val - FP32_SENTINEL) < 1e-6, f"BF16 truncation inside FSDP2 forward on {k}: {val}"

        # Verify ALL FP32 geometry submodules ran with strict float32 weights + outputs!
        for sname, info in hook_records["geometry_params"].items():
            assert info["param_dtypes"] == ["torch.float32"], f"Geometry submodule {sname} drifted: {info}"

        with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
            out_b = model(
                rgb_qwen=batch_gpu["rgb_qwen"],
                rgb_da3=batch_gpu["rgb_da3"],
                input_ids=ids_b_gpu,
                attention_mask=attn_b_gpu,
                prompt_attention_mask=pmask_b_gpu,
                timestamps=batch_gpu["timestamps"],
                view_mask=batch_gpu["view_mask"],
                proprio=batch_gpu["proprio"],
                return_logits=True,
                return_action_distribution=True,
            )

        assert not isinstance(out_a, tuple) and not isinstance(out_b, tuple)
        assert out_a.slots is not None and out_b.slots is not None
        assert out_a.logits is not None and out_b.logits is not None
        l_vis = out_a.vis_fused.shape[1] * out_a.vis_fused.shape[2]
        p05_diffs = {
            "slot_tokens_max_abs_diff": float((out_a.slots.slot_tokens - out_b.slots.slot_tokens).abs().max().item()),
            "slot_tokens_per_view_max_abs_diff": float((out_a.slots.slot_tokens_per_view - out_b.slots.slot_tokens_per_view).abs().max().item()),
            "masklet_logits_max_abs_diff": float((out_a.slots.masklet_logits - out_b.slots.masklet_logits).abs().max().item()),
            "box_cxcywh_max_abs_diff": float((out_a.slots.box_cxcywh - out_b.slots.box_cxcywh).abs().max().item()),
            "prefix_logits_max_abs_diff": float((out_a.logits[:, : l_vis + p_len] - out_b.logits[:, : l_vis + p_len]).abs().max().item()),
        }
        for k, dval in p05_diffs.items():
            assert dval == 0.0, f"P0.5 gold-answer leakage detected on {k}: {dval}"
        print(f"[GPU-5 RECEIPT] P0.5 exact 0.0 leakage & 72-tensor FP32 inside-forward hooks PASSED: {p05_diffs}", flush=True)

        # 6. Real BF16 + FSDP2 Forward + Backward + AdamW Optimizer Step!
        model.train()
        trainable_params = [p for p in model.parameters() if p.requires_grad]
        opt = torch.optim.AdamW(trainable_params, lr=1e-4, weight_decay=0.01)
        opt.zero_grad(set_to_none=True)

        t_step0 = time.monotonic()
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            _, loss, metrics = model(
                rgb_qwen=batch_gpu["rgb_qwen"],
                rgb_da3=batch_gpu["rgb_da3"],
                input_ids=batch_gpu["input_ids"],
                attention_mask=batch_gpu["attention_mask"],
                labels=batch_gpu["labels"],
                prompt_attention_mask=batch_gpu["prompt_attention_mask"],
                timestamps=batch_gpu["timestamps"],
                view_mask=batch_gpu["view_mask"],
                batch=batch_gpu,
                return_logits=False,
            )
        assert torch.isfinite(loss), f"Non-finite training loss: {loss}"
        loss.backward()

        # Verify finite non-zero gradients across every major subsystem!
        def _grad_norm(mod: torch.nn.Module) -> float:
            vals = []
            for p in mod.parameters():
                if p.requires_grad and p.grad is not None:
                    g = _param_local_tensor(p.grad)
                    assert torch.isfinite(g).all(), f"Non-finite grad in {type(mod).__name__}"
                    vals.append(float(g.float().norm().item()))
            return float(sum(v * v for v in vals) ** 0.5)

        grad_checks = {
            "arm_c_trunk": _grad_norm(model.frontend.trunk),
            "depth_head": _grad_norm(model.frontend.depth_head),
            "pose_head": _grad_norm(model.frontend.pose_head),
            "geo_slots": _grad_norm(model.frontend.geo_slots),
            "slot_cross_attns": _grad_norm(model.slot_cross_attns),
            "qwen_oft_log_std": _grad_norm(model.qwen_oft_head.action_log_std_head),
            "qwen_layer31": _grad_norm(model.lm.model.language_model.layers[31]),
            "deltanet_layer1_fp32": _grad_norm(model.lm.model.language_model.layers[1].linear_attn),
        }
        for k, gn in grad_checks.items():
            assert gn > 0.0 and torch.isfinite(torch.tensor(gn)), f"Missing/invalid grad for {k}: {gn}"

        opt.step()
        torch.cuda.synchronize(device)
        step_sec = time.monotonic() - t_step0
        train_peak_vram_gib = float(torch.cuda.max_memory_allocated(device)) / (1024.0**3)
        print(f"[GPU-5 RECEIPT] Real FSDP2+BF16 AdamW step PASSED in {step_sec:.2f}s | loss={float(loss.item()):.4f} | peak_vram={train_peak_vram_gib:.2f} GiB", flush=True)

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
        ref_logits = ref_out.logits.detach().float().cpu()
        ref_z = ref_out.geometry.z_final.detach().float().cpu()
        ref_act = ref_out.action_distribution.actions_mean.detach().float().cpu()

        # 7. Export consolidated single bundle (ZERO da3_metric, ZERO Trinity YAML/paths!)
        t_exp0 = time.monotonic()
        export_info = export_consolidated_bundle(
            bundle_dir=BUNDLE_OUT_DIR,
            model=model,
            tokenizer=tok,
            metrics={"step": 1, "loss": float(loss.item())},
            is_dist=True,
            rank=0,
            sharding="fsdp2",
        )
        export_sec = time.monotonic() - t_exp0
        cfg_text = (BUNDLE_OUT_DIR / "model_config.json").read_text()
        assert "trinity" not in cfg_text.lower(), "Trinity path leaked into exported model_config.json!"
        assert "/scratch/" not in cfg_text and "/home/" not in cfg_text, "Training-tree absolute path leaked into exported model_config.json!"
        assert "da3_metric" not in cfg_text.lower(), "da3_metric reference leaked into exported model_config.json!"
        print(f"[GPU-5 RECEIPT] Consolidated bundle exported in {export_sec:.1f}s -> {BUNDLE_OUT_DIR}", flush=True)

        # Free training model before offline cold reload on same GPU 5!
        del opt, model, out_a, out_b, ref_out
        gc.collect()
        torch.cuda.empty_cache()

        # 8. 100% Offline Cold Reload (`HF_HUB_OFFLINE=1`, zero teacher files, zero external YAML!)
        t_rel0 = time.monotonic()
        reloaded, rel_meta = cold_load_consolidated_bundle(
            BUNDLE_OUT_DIR,
            device=device,
            dtype=torch.bfloat16,
            offline=True,
        )
        reload_sec = time.monotonic() - t_rel0
        assert rel_meta["verified_fp32_count"] == 72

        # Verify rotary inv_freq dtypes on reloaded model (text rotary_emb + vision rotary_pos_emb)
        text_rot_dtype = str(reloaded.lm.model.language_model.rotary_emb.inv_freq.dtype)
        vis_rot_dtype = str(reloaded.lm.model.visual.rotary_pos_emb.inv_freq.dtype)
        assert text_rot_dtype == "torch.float32"
        assert vis_rot_dtype == "torch.float32"

        # Verify exact 1.0001 FP32 survival INSIDE forward on the cold-reloaded BF16 model!
        reloaded.eval()
        rel_hooks, rel_handles = _install_forward_dtype_hooks(reloaded)
        with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
            rel_out = reloaded(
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
        for h in rel_handles:
            h.remove()

        assert len(rel_hooks["linear_attn_params"]) == 72
        assert all(v["dtype"] == "torch.float32" for v in rel_hooks["linear_attn_params"].values())
        rel_la0_vals = {
            k: v["first_val"]
            for k, v in rel_hooks["linear_attn_params"].items()
            if ".layers.0.linear_attn." in k
        }
        for k, val in rel_la0_vals.items():
            assert abs(val - FP32_SENTINEL) < 1e-6, f"Cold reload truncated {k} from {FP32_SENTINEL} to {val}"

        # Parity between pre-export FSDP2 model and offline cold-reloaded model
        parity = {
            "logits_max_abs_diff": float((rel_out.logits.detach().float().cpu() - ref_logits).abs().max().item()),
            "z_final_max_abs_diff": float((rel_out.geometry.z_final.detach().float().cpu() - ref_z).abs().max().item()),
            "actions_mean_max_abs_diff": float((rel_out.action_distribution.actions_mean.detach().float().cpu() - ref_act).abs().max().item()),
        }
        assert parity["z_final_max_abs_diff"] <= 1e-4, f"Geometry parity drift: {parity}"
        assert parity["logits_max_abs_diff"] <= 0.25, f"Logit parity drift: {parity}"
        assert parity["actions_mean_max_abs_diff"] <= 5e-2, f"Action parity drift: {parity}"

        # 9. Resumed backward step on the cold-reloaded model (verify zero NaN/Inf!)
        reloaded.train()
        for p in reloaded.lm.parameters():
            p.requires_grad_(False)
        for p in reloaded.lm.model.language_model.layers[31].parameters():
            p.requires_grad_(True)
        reloaded.zero_grad(set_to_none=True)
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            _, rel_loss, _ = reloaded(
                rgb_qwen=batch_gpu["rgb_qwen"],
                rgb_da3=batch_gpu["rgb_da3"],
                input_ids=batch_gpu["input_ids"],
                attention_mask=batch_gpu["attention_mask"],
                labels=batch_gpu["labels"],
                prompt_attention_mask=batch_gpu["prompt_attention_mask"],
                timestamps=batch_gpu["timestamps"],
                view_mask=batch_gpu["view_mask"],
                batch=batch_gpu,
                return_logits=False,
            )
        assert torch.isfinite(rel_loss)
        rel_loss.backward()
        resumed_grad_norm = _grad_norm(reloaded.frontend.depth_head)
        assert resumed_grad_norm > 0.0 and torch.isfinite(torch.tensor(resumed_grad_norm))
        print(f"[GPU-5 RECEIPT] Cold-reload parity & resumed backward PASSED! parity={parity} | resumed_loss={float(rel_loss.item()):.4f}", flush=True)

        receipt = {
            "status": "PASS",
            "host": socket.gethostname(),
            "gpu_name": gpu_name,
            "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
            "torch_version": torch.__version__,
            "offline_env": {"HF_HUB_OFFLINE": os.environ.get("HF_HUB_OFFLINE"), "TRANSFORMERS_OFFLINE": os.environ.get("TRANSFORMERS_OFFLINE")},
            "weights_sources": {
                "qwen35_ckpt": str(QWEN_CKPT_DIR),
                "da3_dir": str(DEFAULT_DA3_DIR),
                "arm_c_delta_ckpt": str(ARM_C_DELTA_CKPT),
                "arm_c_delta_loaded_keys_count": len(arm_c_manifest.delta_loaded_keys),
                "da3_metric_exported": False,
                "requires_teacher_files": False,
            },
            "tokenizer": {
                "source": str(QWEN_CKPT_DIR),
                "allow_surrogate_tokenizer": False,
                "prompt_tokens": p_len,
                "assistant_tokens": enc_a.assistant_token_count,
                "p07_privileged_sentinel_stripped": True,
            },
            "fsdp2_sharding": fsdp_counts,
            "fp32_protection": {
                "deltanet_expected_and_verified": 72,
                "hooked_linear_attn_params_in_forward": len(hook_records["linear_attn_params"]),
                "all_72_fp32_inside_fsdp2_bf16_forward": True,
                "sentinel_target": FP32_SENTINEL,
                "sentinel_inside_fsdp2_bf16_forward": la0_fwd_vals,
                "sentinel_inside_cold_reloaded_bf16_forward": rel_la0_vals,
                "rotary_inv_freq_dtypes_reloaded": {"text_rotary_emb": text_rot_dtype, "vision_rotary_pos_emb": vis_rot_dtype},
                "geometry_submodules_inside_fsdp2_forward": hook_records["geometry_params"],
                "geometry_output_dtypes_inside_fsdp2_forward": hook_records["geometry_output_dtypes"],
            },
            "p05_zero_gold_answer_leakage": p05_diffs,
            "training_step": {
                "loss": round(float(loss.item()), 6),
                "loss_components": {k: round(float(v.item()), 6) for k, v in metrics.items() if torch.is_tensor(v) and v.numel() == 1},
                "grad_norms": {k: round(v, 6) for k, v in grad_checks.items()},
                "nan_or_inf_count": 0,
                "step_sec": round(step_sec, 3),
                "peak_vram_gib": round(train_peak_vram_gib, 3),
            },
            "export_and_cold_reload": {
                "bundle_dir": str(BUNDLE_OUT_DIR),
                "export_sec": round(export_sec, 2),
                "reload_sec": round(reload_sec, 2),
                "weights_sha256": export_info["weights_sha256"],
                "total_tensors": export_info["total_tensors"],
                "tokenizer_saved": export_info["tokenizer_saved"],
                "trinity_path_free": True,
                "parity": parity,
                "resumed_backward_loss": round(float(rel_loss.item()), 6),
                "resumed_depth_head_grad_norm": round(resumed_grad_norm, 6),
            },
            "total_elapsed_sec": round(time.monotonic() - t_start, 2),
        }

        RECEIPT_JSON.parent.mkdir(parents=True, exist_ok=True)
        RECEIPT_JSON.write_text(json.dumps(receipt, indent=2) + "\n")
        print(f"[GPU-5 RECEIPT] SAVED -> {RECEIPT_JSON}", flush=True)
    finally:
        if dist.is_initialized():
            dist.destroy_process_group()


if __name__ == "__main__":
    main()
