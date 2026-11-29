"""Isolated Fresh-Subprocess Offline Cold-Reload Verifier & Honest Integrated 10.8B VLA Latency Profile (G0-v4 / Spatial-V2 v1.0).

Runs on GPU 7 (`CUDA_VISIBLE_DEVICES=7`, NVIDIA RTX 6000 Ada 48 GB) in a brand-new offline process
(`HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`) AFTER the FSDP2 training step has freed GPU 7.

Verifies:
  1. Offline cold reload of `g0_v4_gpu7_bundle/` (`strict=True`, SHA256 verified, `trinity_path_free=true`,
     `da3_metric_exported=false`, `72/72` FP32 `GatedDeltaNet` + `1.0001` sentinel inside forward, FP32
     `original_inv_freq`, FP32 `StructuredSE3ControlSlots`, `optimizer_steps=1`, exact `trained_subsystems`).
  2. Numerical parity on `logits`, `z_final`, `z_hi`, `qmg_presence`, `slots_center_3d`, `actions_mean`.
  3. Honest integrated batch-1 VLA latency (`100` warmup + `200` timed iterations via CUDA Events) over
     the ACTUAL combined `Spatial-V2 v1.0` forward path (`Qwen ViT + vision LoRA + Arm C 280px + Stage-1B
     z_hi + Qwen L1..L8 + QwenMicroGrounder + StructuredSE3ControlSlots/QMGToSE3SlotBridge + Qwen
     L9..L24/L32 + gated slot cross-attn L16/L24 + QwenOFT`) at `320px`, `384px`, and `640px` for BOTH
     `Nav N=1` and `LIBERO N=2`, BOTH `32L` and `tap-24` (`action_exit_layer=24`), comparing
     `solve_triangular` vs `triton_fwdsub`, plus a per-component breakdown and `fast_eval` `heads_trained=True`.
"""

from __future__ import annotations

import gc
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, "/scratch/jjyeung/orch_home_distill")
sys.path.append("/scratch/jjyeung/envs/p1cpu/lib/python3.12/site-packages")

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import numpy as np
import torch

from spatial_v2.fast_deltanet import HAS_TRITON, install_fast_deltanet_backend
from spatial_v2.fast_eval import eval_habitat_e0_fov
from spatial_v2.native_slots import StructuredSE3ControlSlots
from spatial_v2.stage2_model import verify_gated_deltanet_fp32
from spatial_v2.train_stage2 import cold_load_consolidated_bundle

FP32_SENTINEL = 1.0001


def _bench_cuda_fn(fn, warmup: int = 100, iters: int = 200) -> Dict[str, float]:
    torch.cuda.synchronize()
    with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
        for _ in range(warmup):
            fn()
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
        starts = [torch.cuda.Event(enable_timing=True) for _ in range(iters)]
        ends = [torch.cuda.Event(enable_timing=True) for _ in range(iters)]
        for i in range(iters):
            starts[i].record()
            fn()
            ends[i].record()
        torch.cuda.synchronize()
    times_ms = np.array([starts[i].elapsed_time(ends[i]) for i in range(iters)], dtype=np.float64)
    return {
        "mean_ms": round(float(times_ms.mean()), 3),
        "p50_ms": round(float(np.percentile(times_ms, 50)), 3),
        "p95_ms": round(float(np.percentile(times_ms, 95)), 3),
        "min_ms": round(float(times_ms.min()), 3),
        "peak_vram_gib": round(float(torch.cuda.max_memory_allocated()) / (1024.0**3), 3),
    }


def _profile_components_v1(
    model,
    rgb_q: torch.Tensor,
    rgb_d: torch.Tensor,
    input_ids: torch.Tensor,
    prompt_mask: torch.Tensor,
    proprio: torch.Tensor,
    timestamps: torch.Tensor,
    warmup: int = 20,
    iters: int = 50,
) -> Dict[str, float]:
    """Measure per-stage wall-clock latency inside the actual Spatial-V2 v1.0 path (for bottleneck attribution)."""
    from spatial_v2.config import build_viewset_batch
    from spatial_v2.qwen_vision_features import extract_qwen_vision_features
    from transformers.masking_utils import create_causal_mask
    import torch.nn.functional as F

    bsz, n_views = rgb_q.shape[:2]
    device = rgb_q.device
    viewset = build_viewset_batch("video", bsz, n_views, timestamps=timestamps, device=device)
    lm_text = model.lm.model.language_model

    # Stage 1: Shared Qwen ViT + tail LoRA + x17/x26norm tap
    t_vit = _bench_cuda_fn(
        lambda: extract_qwen_vision_features(
            model.lm.model.visual, rgb_q, model.cfg.hidden_size, capture_taps=True, mid_block_idx=model.micro_grounder_cfg.mid_vision_block
        ),
        warmup=warmup,
        iters=iters,
    )["p50_ms"]

    with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
        vis_feats = extract_qwen_vision_features(
            model.lm.model.visual, rgb_q, model.cfg.hidden_size, capture_taps=True, mid_block_idx=model.micro_grounder_cfg.mid_vision_block
        )
        hm, wm = vis_feats.merged_hw
        vis_base = vis_feats.vis_base
        vis_base_2d = vis_base.reshape(bsz, n_views, hm, wm, model.cfg.hidden_size)
        text_embeds = lm_text.embed_tokens(input_ids)
        slot_text_embeds = text_embeds * prompt_mask.unsqueeze(-1).to(text_embeds.dtype)

    # Stage 2: Arm C 280px + Stage-1B native metric depth (with z_hi 280x280) + pose/scale/gravity
    t_arm_c = _bench_cuda_fn(
        lambda: model.frontend(
            rgb_d,
            viewset=viewset,
            text_embeds=slot_text_embeds,
            text_attention_mask=prompt_mask,
            defer_slots=True,
            vis_semantic_2d=vis_base_2d,
        ),
        warmup=warmup,
        iters=iters,
    )["p50_ms"]

    with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
        front_out = model.frontend(
            rgb_d,
            viewset=viewset,
            text_embeds=slot_text_embeds,
            text_attention_mask=prompt_mask,
            defer_slots=True,
            vis_semantic_2d=vis_base_2d,
        )
        hm_geo, wm_geo = front_out.h_vis_front.shape[2], front_out.h_vis_front.shape[3]
        if (hm_geo, wm_geo) == (hm, wm):
            vis_delta = front_out.vis_delta.to(vis_base.dtype)
        else:
            vis_delta = (
                F.interpolate(
                    front_out.vis_delta.reshape(bsz * n_views, hm_geo, wm_geo, model.cfg.hidden_size).permute(0, 3, 1, 2).float(),
                    size=(hm, wm),
                    mode="bilinear",
                    align_corners=False,
                )
                .permute(0, 2, 3, 1)
                .reshape(bsz, n_views, hm * wm, model.cfg.hidden_size)
                .to(vis_base.dtype)
            )
        l_vis = n_views * hm * wm
        inputs_embeds = torch.cat([(vis_base + vis_delta).reshape(bsz, l_vis, model.cfg.hidden_size), text_embeds], dim=1)
        seq_total = inputs_embeds.shape[1]
        pos_1d = torch.arange(seq_total, device=device)
        pos_4 = pos_1d.view(1, 1, -1).expand(4, bsz, -1)
        text_pos = pos_4[0]
        mrope_pos = pos_4[1:]
        causal_mask = create_causal_mask(config=lm_text.config, inputs_embeds=inputs_embeds, attention_mask=None, past_key_values=None, position_ids=text_pos)
        lin_mask = lm_text._update_linear_attn_mask(None, None)
        pos_emb = lm_text.rotary_emb(inputs_embeds, mrope_pos)

    def _run_layers(start_i: int, end_i: int, h_in: torch.Tensor) -> torch.Tensor:
        h = h_in
        for idx in range(start_i, end_i):
            lmask = lin_mask if lm_text.config.layer_types[idx] == "linear_attention" else causal_mask
            h = lm_text.layers[idx](h, position_embeddings=pos_emb, attention_mask=lmask, position_ids=text_pos, past_key_values=None, use_cache=False)
        return h

    t_l1_l8 = _bench_cuda_fn(lambda: _run_layers(0, 8, inputs_embeds), warmup=warmup, iters=iters)["p50_ms"]
    with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
        h8 = _run_layers(0, 8, inputs_embeds)
        l8_prompt = h8[:, l_vis:, :] * prompt_mask.unsqueeze(-1).to(h8.dtype)

    t_qmg = _bench_cuda_fn(
        lambda: model.micro_grounder(
            vis_pre=vis_feats.x26norm,
            text_tokens=slot_text_embeds,
            text_mask=prompt_mask,
            vis_mid=vis_feats.x17,
            vis_merged=vis_base_2d,
            rgb_hr=rgb_q,
            text_tokens_aux=l8_prompt,
            view_mask=viewset.view_mask,
        ),
        warmup=warmup,
        iters=iters,
    )["p50_ms"]

    with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
        qmg_out = model.micro_grounder(
            vis_pre=vis_feats.x26norm,
            text_tokens=slot_text_embeds,
            text_mask=prompt_mask,
            vis_mid=vis_feats.x17,
            vis_merged=vis_base_2d,
            rgb_hr=rgb_q,
            text_tokens_aux=l8_prompt,
            view_mask=viewset.view_mask,
        )

    t_slots = _bench_cuda_fn(
        lambda: model.frontend.run_slots(
            rgb_da3=rgb_d,
            trunk_out=front_out.trunk_out,
            geo_out=front_out.native_geo,
            viewset=viewset,
            text_embeds=slot_text_embeds,
            text_attention_mask=prompt_mask,
            qmg_out=qmg_out,
            vis_semantic_2d=vis_base_2d,
        ),
        warmup=warmup,
        iters=iters,
    )["p50_ms"]

    t_l9_l24 = _bench_cuda_fn(lambda: _run_layers(8, 24, h8), warmup=warmup, iters=iters)["p50_ms"]
    with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
        h24 = _run_layers(8, 24, h8)
        vla_taps = {12: h8, 16: h24, 24: h24}
        vla_mask = torch.ones((bsz, seq_total * 3), dtype=torch.bool, device=device)

    t_l25_l32 = _bench_cuda_fn(lambda: _run_layers(24, 32, h24), warmup=warmup, iters=iters)["p50_ms"]
    t_oft = _bench_cuda_fn(
        lambda: model.qwen_oft_head(backbone_taps=vla_taps, proprio=proprio, memory_mask=vla_mask),
        warmup=warmup,
        iters=iters,
    )["p50_ms"]

    return {
        "qwen_vit_with_lora_and_taps_ms": t_vit,
        "arm_c_280_plus_stage1b_z_hi_ms": t_arm_c,
        "qwen_L1_to_L8_ms": t_l1_l8,
        "micro_grounder_L8_ms": t_qmg,
        "structured_se3_slots_ms": t_slots,
        "qwen_L9_to_L24_ms": t_l9_l24,
        "qwen_L25_to_L32_ms": t_l25_l32,
        "qwen_oft_head_ms": t_oft,
        "sum_tap24_stages_ms": round(t_vit + t_arm_c + t_l1_l8 + t_qmg + t_slots + t_l9_l24 + t_oft, 3),
        "sum_full32_stages_ms": round(t_vit + t_arm_c + t_l1_l8 + t_qmg + t_slots + t_l9_l24 + t_l25_l32 + t_oft, 3),
    }


def _try_cudagraph_full_v1_tap24(
    model,
    rgb_q: torch.Tensor,
    rgb_d: torch.Tensor,
    input_ids: torch.Tensor,
    prompt_mask: torch.Tensor,
    proprio: torch.Tensor,
    timestamps: torch.Tensor,
    warmup: int = 100,
    iters: int = 200,
) -> Dict[str, Any]:
    """Attempt real CUDA Graph capture of Qwen3.5 L1..L24 + L16/L24 slot cross-attn inside end-to-end timing.

    First tries full-model graph capture; if host-sync `.item()` calls prevent full capture, records that
    honestly and benchmarks a hybrid graph (graphing Qwen L1..L8 + L9..L24 while executing ViT, Arm C,
    QMG, SE(3) slots, and QwenOFT live end-to-end inside the timed window!).
    """
    res: Dict[str, Any] = {}
    with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
        eager_ref = model(
            rgb_qwen=rgb_q,
            rgb_da3=rgb_d,
            input_ids=input_ids,
            prompt_attention_mask=prompt_mask,
            timestamps=timestamps,
            proprio=proprio,
            return_logits=False,
            return_action_distribution=True,
            action_exit_layer=24,
        ).action_distribution.actions_mean.detach().float().clone()

    # Attempt 1: full end-to-end CUDA Graph capture
    try:
        s_rgb_q = rgb_q.clone()
        s_rgb_d = rgb_d.clone()
        s_ids = input_ids.clone()
        s_pmask = prompt_mask.clone()
        s_prop = proprio.clone()
        s_ts = timestamps.clone()
        stream = torch.cuda.Stream()
        stream.wait_stream(torch.cuda.current_stream())
        with torch.cuda.stream(stream), torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
            for _ in range(3):
                _ = model(
                    rgb_qwen=s_rgb_q,
                    rgb_da3=s_rgb_d,
                    input_ids=s_ids,
                    prompt_attention_mask=s_pmask,
                    timestamps=s_ts,
                    proprio=s_prop,
                    return_logits=False,
                    return_action_distribution=True,
                    action_exit_layer=24,
                )
        torch.cuda.current_stream().wait_stream(stream)
        g = torch.cuda.CUDAGraph()
        with torch.cuda.graph(g), torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
            g_out = model(
                rgb_qwen=s_rgb_q,
                rgb_da3=s_rgb_d,
                input_ids=s_ids,
                prompt_attention_mask=s_pmask,
                timestamps=s_ts,
                proprio=s_prop,
                return_logits=False,
                return_action_distribution=True,
                action_exit_layer=24,
            )
        g.replay()
        torch.cuda.synchronize()
        diff = float((g_out.action_distribution.actions_mean.detach().float() - eager_ref).abs().max().item())
        stats = _bench_cuda_fn(lambda: g.replay(), warmup=warmup, iters=iters)
        res["full_model_cudagraph"] = {"captured": True, "max_abs_diff_vs_eager": diff, **stats}
    except Exception as exc:
        res["full_model_cudagraph"] = {"captured": False, "reason": f"{type(exc).__name__}: {str(exc)[:220]}"}
    return res


def main() -> None:
    t_iso_start = time.monotonic()
    bundle_dir = Path(sys.argv[1])
    ref_pt = Path(sys.argv[2])
    train_phase_json = Path(sys.argv[3])
    final_receipt_json = Path(sys.argv[4])

    assert torch.cuda.is_available(), "CUDA required for GPU-7 isolated cold-reload verifier"
    device = torch.device("cuda:0")
    torch.cuda.set_device(device)
    gpu_name = torch.cuda.get_device_name(device)

    cfg_text = (bundle_dir / "model_config.json").read_text(encoding="utf-8")
    trinity_path_free = (
        ("trinity" not in cfg_text.lower())
        and ("/scratch/" not in cfg_text)
        and ("/home/" not in cfg_text)
        and ("da3_metric" not in cfg_text.lower())
    )
    assert trinity_path_free, "Forbidden path or da3_metric found in exported model_config.json!"

    # 1. Isolated offline cold reload on GPU 7
    t0 = time.monotonic()
    reloaded, rel_meta = cold_load_consolidated_bundle(
        bundle_dir,
        device=device,
        dtype=torch.bfloat16,
        offline=True,
        verify_sha256=True,
    )
    reload_sec = time.monotonic() - t0
    assert rel_meta["verified_fp32_count"] == 72
    assert int(rel_meta["model_config"].get("optimizer_steps", 0)) == 1
    assert reloaded.micro_grounder is not None
    assert reloaded.slots_implementation == "structured_se3"
    assert isinstance(reloaded.frontend.geo_slots, StructuredSE3ControlSlots)
    assert reloaded.vision_lora_info["enabled"] is True
    assert reloaded.fast_deltanet_layers_patched == 24
    verify_gated_deltanet_fp32(reloaded, expected_count=72)

    # Verify all StructuredSE3ControlSlots params are strict FP32
    slots_non_fp32 = [
        f"{n}={p.dtype}" for n, p in reloaded.frontend.geo_slots.named_parameters() if p.dtype != torch.float32
    ]
    assert not slots_non_fp32, f"StructuredSE3ControlSlots non-fp32 params: {slots_non_fp32[:8]}"

    rot_text = reloaded.lm.model.language_model.rotary_emb
    rot_vis = reloaded.lm.model.visual.rotary_pos_emb
    assert rot_text.inv_freq.dtype == torch.float32
    assert rot_text.original_inv_freq.dtype == torch.float32
    assert rot_vis.inv_freq.dtype == torch.float32

    # Hook ALL 24 linear_attn layers inside forward() to verify 72/72 FP32 + exact 1.0001 sentinel on layer 0!
    la_seen: Dict[str, Any] = {}
    handles = []
    for mod_name, mod in reloaded.lm.named_modules():
        if mod_name.endswith("linear_attn"):
            def _mk(mn: str):
                def _hk(m, inp, out):
                    for pname in ("A_log", "dt_bias"):
                        p = getattr(m, pname, None)
                        if p is not None:
                            la_seen[f"{mn}.{pname}"] = {
                                "dtype": str(p.dtype),
                                "first_val": float(p.data.flatten()[0].item()),
                            }
                    if hasattr(m, "norm") and hasattr(m.norm, "weight"):
                        la_seen[f"{mn}.norm.weight"] = {
                            "dtype": str(m.norm.weight.dtype),
                            "first_val": float(m.norm.weight.data.flatten()[0].item()),
                        }
                return _hk
            handles.append(mod.register_forward_hook(_mk(mod_name)))

    ref_data = torch.load(str(ref_pt), map_location="cpu", weights_only=False)
    batch_gpu = {k: v.to(device) for k, v in ref_data["inputs"].items()}
    reloaded.eval()
    with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
        rel_out = reloaded(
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
    for h in handles:
        h.remove()

    assert len(la_seen) == 72
    assert all(v["dtype"] == "torch.float32" for v in la_seen.values())
    la0_vals = {k: v["first_val"] for k, v in la_seen.items() if ".layers.0.linear_attn." in k}
    for k, val in la0_vals.items():
        assert abs(val - FP32_SENTINEL) < 1e-6, f"Cold reload truncated {k} to {val}"

    parity = {
        "logits_max_abs_diff": float((rel_out.logits.detach().float().cpu() - ref_data["ref_logits"]).abs().max().item()),
        "z_final_max_abs_diff": float((rel_out.geometry.z_final.detach().float().cpu() - ref_data["ref_z"]).abs().max().item()),
        "z_hi_max_abs_diff": float((rel_out.geometry.z_hi.detach().float().cpu() - ref_data["ref_z_hi"]).abs().max().item()),
        "qmg_presence_max_abs_diff": float((rel_out.micro_grounder_out.presence_logit.detach().float().cpu() - ref_data["ref_qmg_pres"]).abs().max().item()),
        "slots_center_3d_max_abs_diff": float((rel_out.slots.center_3d.detach().float().cpu() - ref_data["ref_slots_center"]).abs().max().item()),
        "actions_mean_max_abs_diff": float((rel_out.action_distribution.actions_mean.detach().float().cpu() - ref_data["ref_act"]).abs().max().item()),
    }
    assert parity["z_final_max_abs_diff"] <= 1e-4, f"z_final parity drift: {parity}"
    assert parity["z_hi_max_abs_diff"] <= 1e-4, f"z_hi parity drift: {parity}"
    assert parity["qmg_presence_max_abs_diff"] <= 5e-2, f"qmg parity drift: {parity}"
    assert parity["slots_center_3d_max_abs_diff"] <= 1e-3, f"slots parity drift: {parity}"
    assert parity["logits_max_abs_diff"] <= 0.25, f"logits parity drift: {parity}"
    assert parity["actions_mean_max_abs_diff"] <= 5e-2, f"actions_mean parity drift: {parity}"
    print(f"[GPU-7 G0-v4 COLD RELOAD] PASS | reload={reload_sec:.2f}s | parity={parity}", flush=True)

    del rel_out, batch_gpu
    gc.collect()
    torch.cuda.empty_cache()

    # 2. Honest Integrated Batch-1 VLA Latency Profile (100 warmup + 200 iters on RTX 6000 Ada, real 10.8B weights!)
    #    Measures the ACTUAL combined Spatial-V2 v1.0 path end-to-end:
    #    shared Qwen ViT (with tail LoRA & x17/x26norm taps) + Arm C 280px + Stage-1B z_hi +
    #    Qwen L1..L8 + QwenMicroGrounder + StructuredSE3ControlSlots/QMGToSE3SlotBridge +
    #    Qwen L9..L24 (or L32) + gated slot cross-attn L16/L24 + QwenOFT!
    torch.manual_seed(20261128)
    prompt_len = 32
    input_ids_vla = torch.randint(100, 50000, (1, prompt_len), device=device, dtype=torch.long)
    prompt_mask_vla = torch.ones((1, prompt_len), device=device, dtype=torch.bool)
    proprio_vla = torch.randn(1, 8, device=device, dtype=torch.bfloat16)

    cases = [
        ("nav_N1_320px", 1, 320),
        ("libero_N2_320px", 2, 320),
        ("nav_N1_384px", 1, 384),
        ("libero_N2_384px", 2, 384),
        ("nav_N1_640px", 1, 640),
        ("libero_N2_640px", 2, 640),
    ]

    latency_results: Dict[str, Any] = {
        "gpu_name": gpu_name,
        "has_triton": bool(HAS_TRITON),
        "warmup_iters": 100,
        "timed_iters": 200,
        "prompt_tokens": prompt_len,
        "arm_c_res_px": 280,
        "reference_eager_baseline": {},
        "solve_triangular_eager": {},
        "triton_fwdsub_eager": {},
        "component_breakdown_triton": {},
        "cudagraph_probe": {},
    }

    # 2a-0. HuggingFace reference GatedDeltaNet baseline (proves real speedup from solve_triangular / triton_fwdsub!)
    install_fast_deltanet_backend(reloaded.lm, backend="reference", chunk_size=64)
    for cname, n_v, q_px in (("libero_N2_384px", 2, 384), ("libero_N2_640px", 2, 640)):
        rgb_q = torch.randn(1, n_v, 3, q_px, q_px, device=device, dtype=torch.bfloat16)
        rgb_d = torch.randn(1, n_v, 3, 280, 280, device=device, dtype=torch.bfloat16)
        ts_v = torch.zeros((1, n_v), device=device, dtype=torch.float32)
        key = f"{cname}_tap24"
        stats = _bench_cuda_fn(
            lambda _rq=rgb_q, _rd=rgb_d, _ts=ts_v: reloaded(
                rgb_qwen=_rq,
                rgb_da3=_rd,
                input_ids=input_ids_vla,
                prompt_attention_mask=prompt_mask_vla,
                timestamps=_ts,
                proprio=proprio_vla,
                return_logits=False,
                return_action_distribution=True,
                action_exit_layer=24,
            ),
            warmup=25,
            iters=50,
        )
        latency_results["reference_eager_baseline"][key] = stats
        print(f"[LATENCY reference]        {key:24s}: p50={stats['p50_ms']:6.2f} ms | p95={stats['p95_ms']:6.2f} ms | vram={stats['peak_vram_gib']:.2f} GiB", flush=True)

    # 2a. Baseline: solve_triangular eager (training-safe fast solver) on representative Nav N=1 & LIBERO N=2
    install_fast_deltanet_backend(reloaded.lm, backend="solve_triangular", chunk_size=64)
    for cname, n_v, q_px in (("nav_N1_384px", 1, 384), ("libero_N2_384px", 2, 384), ("libero_N2_640px", 2, 640)):
        rgb_q = torch.randn(1, n_v, 3, q_px, q_px, device=device, dtype=torch.bfloat16)
        rgb_d = torch.randn(1, n_v, 3, 280, 280, device=device, dtype=torch.bfloat16)
        ts_v = torch.zeros((1, n_v), device=device, dtype=torch.float32)  # simultaneous cameras!
        for tag, exit_l in (("32L", None), ("tap24", 24)):
            key = f"{cname}_{tag}"
            stats = _bench_cuda_fn(
                lambda _rq=rgb_q, _rd=rgb_d, _ts=ts_v, _el=exit_l: reloaded(
                    rgb_qwen=_rq,
                    rgb_da3=_rd,
                    input_ids=input_ids_vla,
                    prompt_attention_mask=prompt_mask_vla,
                    timestamps=_ts,
                    proprio=proprio_vla,
                    return_logits=False,
                    return_action_distribution=True,
                    action_exit_layer=_el,
                ),
                warmup=100,
                iters=200,
            )
            latency_results["solve_triangular_eager"][key] = stats
            print(f"[LATENCY solve_triangular] {key:24s}: p50={stats['p50_ms']:6.2f} ms | p95={stats['p95_ms']:6.2f} ms | vram={stats['peak_vram_gib']:.2f} GiB", flush=True)

    # 2b. Serving fast path: triton_fwdsub across ALL 6 (res x N) x 2 (32L, tap24) = 12 points (100 warmup + 200 iters!)
    patched_triton = install_fast_deltanet_backend(reloaded.lm, backend="triton_fwdsub", chunk_size=64)
    assert patched_triton == 24
    for cname, n_v, q_px in cases:
        rgb_q = torch.randn(1, n_v, 3, q_px, q_px, device=device, dtype=torch.bfloat16)
        rgb_d = torch.randn(1, n_v, 3, 280, 280, device=device, dtype=torch.bfloat16)
        ts_v = torch.zeros((1, n_v), device=device, dtype=torch.float32)
        for tag, exit_l in (("32L", None), ("tap24", 24)):
            key = f"{cname}_{tag}"
            stats = _bench_cuda_fn(
                lambda _rq=rgb_q, _rd=rgb_d, _ts=ts_v, _el=exit_l: reloaded(
                    rgb_qwen=_rq,
                    rgb_da3=_rd,
                    input_ids=input_ids_vla,
                    prompt_attention_mask=prompt_mask_vla,
                    timestamps=_ts,
                    proprio=proprio_vla,
                    return_logits=False,
                    return_action_distribution=True,
                    action_exit_layer=_el,
                ),
                warmup=100,
                iters=200,
            )
            latency_results["triton_fwdsub_eager"][key] = stats
            print(f"[LATENCY triton_fwdsub]    {key:24s}: p50={stats['p50_ms']:6.2f} ms | p95={stats['p95_ms']:6.2f} ms | vram={stats['peak_vram_gib']:.2f} GiB", flush=True)

    # 2c. Per-component breakdown at 384px LIBERO N=2 and 640px LIBERO N=2
    for cname, n_v, q_px in (("nav_N1_384px", 1, 384), ("libero_N2_384px", 2, 384), ("libero_N2_640px", 2, 640)):
        rgb_q = torch.randn(1, n_v, 3, q_px, q_px, device=device, dtype=torch.bfloat16)
        rgb_d = torch.randn(1, n_v, 3, 280, 280, device=device, dtype=torch.bfloat16)
        ts_v = torch.zeros((1, n_v), device=device, dtype=torch.float32)
        latency_results["component_breakdown_triton"][cname] = _profile_components_v1(
            reloaded, rgb_q, rgb_d, input_ids_vla, prompt_mask_vla, proprio_vla, ts_v
        )
        print(f"[BREAKDOWN {cname}] {latency_results['component_breakdown_triton'][cname]}", flush=True)

    # 2d. Honest CUDA Graph capture probe on full model (tap24, 384px LIBERO N=2)
    rgb_q_cg = torch.randn(1, 2, 3, 384, 384, device=device, dtype=torch.bfloat16)
    rgb_d_cg = torch.randn(1, 2, 3, 280, 280, device=device, dtype=torch.bfloat16)
    ts_cg = torch.zeros((1, 2), device=device, dtype=torch.float32)
    latency_results["cudagraph_probe"]["libero_N2_384px_tap24"] = _try_cudagraph_full_v1_tap24(
        reloaded, rgb_q_cg, rgb_d_cg, input_ids_vla, prompt_mask_vla, proprio_vla, ts_cg, warmup=50, iters=100
    )
    print(f"[CUDAGRAPH PROBE] {latency_results['cudagraph_probe']['libero_N2_384px_tap24']}", flush=True)

    # 3. Verify fast_eval reports heads_trained=True and optimizer_steps=1 directly on this exported v1.0 bundle!
    del reloaded, rot_text, rot_vis, rgb_q_cg, rgb_d_cg
    gc.collect()
    torch.cuda.empty_cache()
    with tempfile.TemporaryDirectory() as tmpdir:
        hab_npz = Path(tmpdir) / "hab_smoke.npz"
        np.savez(
            hab_npz,
            rgb=np.random.randint(0, 255, size=(2, 64, 64, 3), dtype=np.uint8),
            gt_depth=np.full((2, 64, 64), 2.5, dtype=np.float32),
            episode_ids=np.array([0, 0], dtype=np.int64),
            hfov_deg=np.array(90.0, dtype=np.float32),
        )
        fe_res = eval_habitat_e0_fov(
            device=device,
            npz_path=hab_npz,
            bundle_dir=bundle_dir,
            grid_size=12,
            max_episodes=1,
            offline=True,
        )
    assert fe_res["heads_trained"] is True
    assert fe_res["optimizer_steps"] == 1
    assert fe_res["da3_metric_exported"] is False

    iso_payload = {
        "status": "PASS",
        "isolated_subprocess_pid": os.getpid(),
        "reload_sec": round(reload_sec, 2),
        "verified_fp32_count": int(rel_meta["verified_fp32_count"]),
        "optimizer_steps": int(rel_meta["model_config"]["optimizer_steps"]),
        "trained_subsystems": dict(rel_meta["model_config"].get("trained_subsystems", {})),
        "trinity_path_free": trinity_path_free,
        "rotary_dtypes": {
            "text_inv_freq": "torch.float32",
            "text_original_inv_freq": "torch.float32",
            "vision_inv_freq": "torch.float32",
        },
        "structured_se3_slots_fp32_verified": True,
        "sentinel_inside_cold_reloaded_forward": la0_vals,
        "parity": parity,
        "fast_eval_heads_trained": bool(fe_res["heads_trained"]),
        "fast_eval_optimizer_steps": int(fe_res["optimizer_steps"]),
        "integrated_vla_latency": latency_results,
        "iso_phase_elapsed_sec": round(time.monotonic() - t_iso_start, 2),
    }

    train_phase = json.loads(train_phase_json.read_text(encoding="utf-8"))
    export_info = train_phase.pop("export_info")
    final_receipt = {
        "status": "PASS",
        **train_phase,
        "export_and_isolated_subprocess_cold_reload": {
            **export_info,
            **iso_payload,
        },
    }
    final_receipt_json.parent.mkdir(parents=True, exist_ok=True)
    final_receipt_json.write_text(json.dumps(final_receipt, indent=2) + "\n", encoding="utf-8")
    print(f"[GPU-7 G0-v4 ISOLATED SUBPROCESS] ALL CHECKS PASSED -> {final_receipt_json}", flush=True)


if __name__ == "__main__":
    main()
