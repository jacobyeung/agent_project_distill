"""Benchmark REAL 10.72B batch-1 VLA inference paths on GPU 5 (zero compression, strict 72/72 fp32 GatedDeltaNet).

Reuses `FullRealVLAProfilerModel` read-only from `work_bs3_fast_causal/profile_e2e_vla_latency.py`
without editing `spatial_v2/` or `work_bs3_fast_causal/`.

Tests:
  0. Micro-benchmark & exact fp32/bf16 parity of `fast_chunk_gated_delta_rule` solvers
     (`neumann_log2`, `solve_triangular`, `triton_tril_inv`) vs `transformers`'s `torch_chunk_gated_delta_rule`.
  1. End-to-end 10.72B batch-1 latency (100 warmups + 200 measured iters, CUDA events per component +
     synchronized E2E p50/p95/p99 ms, peak VRAM GiB) + exact BF16 output parity vs eager reference
     (`max_abs_diff < 1e-2` on LLM taps {12, 16, 24}, final hidden L32, and action outputs) for:
       - `Nav N=1` (`Arm C` KV cache `cache=7->8`, unpooled, `32` txt tok, `NavActionHead`) at `24L` & `32L`
       - `LIBERO N=2` (`Arm C` fresh `N=2` bidir, unpooled, `32` txt tok, `QwenOFTHead`) at `24L` & `32L`
     Across paths:
       (A) `eager_unmod`: unmodified eager PyTorch baseline
       (B) `eager_fast_gdn`: eager PyTorch + exact `fast_chunk_gated_delta_rule` (isolates 63-loop removal)
       (C) `compile_default_unmod`: `torch.compile(fullgraph=False, mode="default")` on unmodified 32L/24L layers
       (D) `compile_default_fast_gdn`: `torch.compile(fullgraph=False, mode="default")` + exact fast GDN
       (E) `compile_reduce_overhead_fast_gdn`: `torch.compile(fullgraph=False, mode="reduce-overhead")` + exact fast GDN
       (F) `compile_cudagraph_llm_fast_gdn`: `torch.compile(mode="default")` layers captured in a single CUDA graph for the LLM stack (keeping `Arm C` + `Qwen ViT` eager)
       (G) `compile_cudagraph_full_e2e`: single-graph compiled LLM + `torch.compile(mode="reduce-overhead")` / CUDA-graphed vision+geo+slots+head path (where static-shape compatible)
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import torch
import torch.nn as nn
import transformers
from transformers.masking_utils import create_causal_mask
from transformers.models.qwen3_5.modeling_qwen3_5 import torch_chunk_gated_delta_rule

from spatial_v2.stage2_model import verify_gated_deltanet_fp32
from work_bs3_fast_causal.causal_arm_c import ArmCKVCache
from work_bs3_fast_causal.profile_e2e_vla_latency import (
    DEFAULT_DA3_DIR,
    DEFAULT_QWEN_DIR,
    DEFAULT_STEP1K_CKPT,
    FullRealVLAProfilerModel,
    _stats_ms,
)
from work_fast_vla_kernels.fast_deltanet import HAS_TRITON, make_fast_chunk_gated_delta_rule

DEFAULT_OUT_JSON = "/scratch/jjyeung/orch_home_distill/work_fast_vla_kernels/out/fast_vla_kernels_receipt.json"


def _set_gdn_chunk_fn(lm: nn.Module, fn: Callable) -> int:
    """Replace `chunk_gated_delta_rule` on all 24 Qwen3_5GatedDeltaNet layers."""
    count = 0
    for layer in lm.model.language_model.layers:
        if hasattr(layer, "linear_attn"):
            layer.linear_attn.chunk_gated_delta_rule = fn
            count += 1
    assert count == 24, f"Expected 24 GatedDeltaNet layers, found {count}"
    return count


def run_micro_deltanet_bench(device: torch.device) -> Dict[str, Any]:
    """Micro-benchmark & exact numerical parity of fast GDN chunk solvers vs eager transformers."""
    print("\n=== Stage 0: Micro GatedDeltaNet Chunk Solver Parity & Latency ===", flush=True)
    results: Dict[str, Any] = {"has_triton": HAS_TRITON, "seq_lens": {}}

    for seq_len in (132, 232):
        gen = torch.Generator(device="cpu").manual_seed(1234 + seq_len)
        # Real Qwen3.5-9B linear_attn dimensions: B=1, T=seq_len, H=32, Dk=128, Dv=128
        q = torch.randn(1, seq_len, 32, 128, generator=gen, dtype=torch.bfloat16).to(device)
        k = torch.randn(1, seq_len, 32, 128, generator=gen, dtype=torch.bfloat16).to(device)
        v = torch.randn(1, seq_len, 32, 128, generator=gen, dtype=torch.bfloat16).to(device)
        # Realistic negative log-decay g in [-1.5, -0.01] and beta in (0, 1)
        g = -torch.rand(1, seq_len, 32, generator=gen, dtype=torch.float32).to(device) * 1.2 - 0.02
        beta = torch.rand(1, seq_len, 32, generator=gen, dtype=torch.bfloat16).to(device)

        with torch.no_grad():
            ref_out, _ = torch_chunk_gated_delta_rule(
                q, k, v, g=g, beta=beta, use_qk_l2norm_in_kernel=True
            )
            # Also check fp32 input parity
            ref_f32, _ = torch_chunk_gated_delta_rule(
                q.float(), k.float(), v.float(), g=g, beta=beta.float(), use_qk_l2norm_in_kernel=True
            )

        def _time_fn(fn: Callable, wu: int = 30, it: int = 100) -> Dict[str, float]:
            with torch.no_grad():
                for _ in range(wu):
                    fn()
                torch.cuda.synchronize(device)
                ts = []
                for _ in range(it):
                    e0 = torch.cuda.Event(enable_timing=True)
                    e1 = torch.cuda.Event(enable_timing=True)
                    e0.record()
                    fn()
                    e1.record()
                    torch.cuda.synchronize(device)
                    ts.append(float(e0.elapsed_time(e1)))
            st = _stats_ms(ts)
            st["x24_layers_p50_ms"] = round(st["p50"] * 24.0, 2)
            return st

        seq_res: Dict[str, Any] = {}
        seq_res["eager_torch_ref"] = {
            **_time_fn(lambda: torch_chunk_gated_delta_rule(q, k, v, g=g, beta=beta, use_qk_l2norm_in_kernel=True)),
            "bf16_max_abs_diff": 0.0,
            "fp32_max_abs_diff": 0.0,
        }
        print(
            f"  [T={seq_len}] eager_torch_ref    : 1L={seq_res['eager_torch_ref']['p50']:.3f} ms "
            f"(24L={seq_res['eager_torch_ref']['x24_layers_p50_ms']:.2f} ms)",
            flush=True,
        )

        solvers = ["solve_triangular", "neumann_log2"]
        if HAS_TRITON:
            solvers = ["triton_fwdsub", "solve_triangular", "neumann_log2", "triton_tril_inv"]

        for sname in solvers:
            fn = make_fast_chunk_gated_delta_rule(solver=sname)  # type: ignore[arg-type]
            with torch.no_grad():
                out_bf16, _ = fn(q, k, v, g=g, beta=beta, use_qk_l2norm_in_kernel=True)
                out_f32, _ = fn(q.float(), k.float(), v.float(), g=g, beta=beta.float(), use_qk_l2norm_in_kernel=True)
            diff_bf16 = float((out_bf16.float() - ref_out.float()).abs().max().item())
            diff_f32 = float((out_f32 - ref_f32).abs().max().item())
            assert diff_f32 < 1e-4, f"FP32 parity failed for {sname}: {diff_f32}"
            assert diff_bf16 < 1e-2, f"BF16 parity failed for {sname}: {diff_bf16}"
            st = _time_fn(lambda _f=fn: _f(q, k, v, g=g, beta=beta, use_qk_l2norm_in_kernel=True))
            st["bf16_max_abs_diff"] = float(f"{diff_bf16:.3e}")
            st["fp32_max_abs_diff"] = float(f"{diff_f32:.3e}")
            seq_res[sname] = st
            print(
                f"  [T={seq_len}] {sname:18s} : 1L={st['p50']:.3f} ms (24L={st['x24_layers_p50_ms']:.2f} ms) "
                f"| fp32_diff={diff_f32:.2e} | bf16_diff={diff_bf16:.2e}",
                flush=True,
            )

        results["seq_lens"][str(seq_len)] = seq_res
    return results


class StaticLLMRunner(nn.Module):
    """Thin module wrapping Qwen3.5-9B layers [0..num_layers) + L16/L24 GatedSlotCrossAttention.

    Takes precomputed `(vis_flat, text_embeds, slot_tokens, slot_tokens_per_view)` and cached static
    `position_embeddings`, `causal_mask`, `text_position_ids` for exact fixed-shape batch-1 inference.
    """

    def __init__(
        self,
        model: FullRealVLAProfilerModel,
        layers: Sequence[nn.Module],
        num_layers: int,
        n_views: int,
        vis_per_view: int,
        streaming_causal: bool,
    ) -> None:
        super().__init__()
        self.layers = nn.ModuleList(layers[:num_layers])
        self.layer_types = list(model.lm.model.language_model.config.layer_types[:num_layers])
        self.slot_cross_attns = model.slot_cross_attns
        self.num_layers = num_layers
        self.n_views = n_views
        self.vis_per_view = vis_per_view
        self.streaming_causal = streaming_causal

    def forward(
        self,
        vis_flat: torch.Tensor,
        text_embeds: torch.Tensor,
        slot_tokens: torch.Tensor,
        slot_tokens_per_view: torch.Tensor,
        cos: torch.Tensor,
        sin: torch.Tensor,
        causal_mask: Optional[torch.Tensor],
        text_position_ids: torch.Tensor,
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        hidden_states = torch.cat([vis_flat, text_embeds.to(vis_flat.dtype)], dim=1)
        pos_emb = (cos, sin)
        tap12 = hidden_states
        tap16 = hidden_states
        tap24 = hidden_states

        for i in range(self.num_layers):
            layer_mask = None if self.layer_types[i] == "linear_attention" else causal_mask
            hidden_states = self.layers[i](
                hidden_states,
                position_embeddings=pos_emb,
                attention_mask=layer_mask,
                position_ids=text_position_ids,
                past_key_values=None,
                use_cache=False,
            )
            lid = i + 1
            if lid == 16:
                hidden_states = self.slot_cross_attns["16"](
                    hidden_states,
                    slot_tokens=slot_tokens,
                    slot_tokens_per_view=slot_tokens_per_view,
                    vis_tokens_per_view=self.vis_per_view,
                    num_views=self.n_views,
                    streaming_causal=self.streaming_causal,
                )
                tap16 = hidden_states
            elif lid == 24:
                hidden_states = self.slot_cross_attns["24"](
                    hidden_states,
                    slot_tokens=slot_tokens,
                    slot_tokens_per_view=slot_tokens_per_view,
                    vis_tokens_per_view=self.vis_per_view,
                    num_views=self.n_views,
                    streaming_causal=self.streaming_causal,
                )
                tap24 = hidden_states
            elif lid == 12:
                tap12 = hidden_states

        return tap12, tap16, tap24, hidden_states


class CUDAGraphedLLM:
    """Captures a `StaticLLMRunner` into a single reusable CUDA Graph with static I/O buffers."""

    def __init__(
        self,
        runner: StaticLLMRunner,
        sample_inputs: Tuple[torch.Tensor, ...],
        device: torch.device,
        warmup_runs: int = 5,
    ) -> None:
        self.device = device
        self.runner = runner
        self.static_inputs = tuple(x.clone() if x is not None else None for x in sample_inputs)
        # Warmup on a dedicated capture stream (PyTorch CUDA graph best practice)
        s = torch.cuda.Stream(device=device)
        s.wait_stream(torch.cuda.current_stream(device))
        with torch.cuda.stream(s), torch.no_grad():
            for _ in range(warmup_runs):
                _ = self.runner(*self.static_inputs)
        torch.cuda.current_stream(device).wait_stream(s)
        torch.cuda.synchronize(device)

        self.graph = torch.cuda.CUDAGraph()
        with torch.no_grad(), torch.cuda.graph(self.graph):
            self.static_outputs = self.runner(*self.static_inputs)
        torch.cuda.synchronize(device)

    def __call__(
        self,
        vis_flat: torch.Tensor,
        text_embeds: torch.Tensor,
        slot_tokens: torch.Tensor,
        slot_tokens_per_view: torch.Tensor,
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        self.static_inputs[0].copy_(vis_flat)  # type: ignore[union-attr]
        self.static_inputs[1].copy_(text_embeds)  # type: ignore[union-attr]
        self.static_inputs[2].copy_(slot_tokens)  # type: ignore[union-attr]
        self.static_inputs[3].copy_(slot_tokens_per_view)  # type: ignore[union-attr]
        self.graph.replay()
        return self.static_outputs


def _prepare_scenario_inputs(
    model: FullRealVLAProfilerModel,
    n_views_active: int,
    text_len: int,
    arm_c_mode: str,
) -> Dict[str, Any]:
    device = model.device
    gen = torch.Generator(device="cpu").manual_seed(909)
    rgb_da3_full = torch.randn(1, max(8, n_views_active), 3, 280, 280, generator=gen).to(device)
    rgb_da3 = rgb_da3_full[:, :n_views_active].contiguous()
    rgb_qwen = torch.randn(1, n_views_active, 3, 320, 320, generator=gen, dtype=torch.bfloat16).to(device)
    input_ids = torch.randint(10, 10000, (1, text_len), device=device, dtype=torch.long)
    proprio = torch.randn(1, 8, device=device, dtype=torch.bfloat16)

    kv_cache_template: Optional[ArmCKVCache] = None
    if arm_c_mode == "kv_step":
        kv_cache_template = model.arm_c.create_cache(max_cache_views=8)
        with torch.no_grad():
            for t in range(8):
                model.arm_c.forward_step(rgb_da3_full[:, t : t + 1], kv_cache_template, autocast_bf16=True)

    # Precompute static position embeddings & causal mask for exact fixed seq_len = n_views*100 + text_len
    lm_text = model.lm.model.language_model
    seq_total = n_views_active * 100 + text_len
    dummy_embeds = torch.empty(1, seq_total, model.d_lm, device=device, dtype=torch.bfloat16)
    pos_1d = torch.arange(seq_total, device=device)
    position_ids_4 = pos_1d.view(1, 1, -1).expand(4, 1, -1)
    text_position_ids = position_ids_4[0].contiguous()
    mrope_position_ids = position_ids_4[1:].contiguous()
    causal_mask = create_causal_mask(
        config=lm_text.config,
        inputs_embeds=dummy_embeds,
        attention_mask=None,
        past_key_values=None,
        position_ids=text_position_ids,
    )
    with torch.no_grad():
        cos, sin = lm_text.rotary_emb(dummy_embeds, mrope_position_ids)
        cos = cos.contiguous()
        sin = sin.contiguous()

    return {
        "rgb_da3": rgb_da3,
        "rgb_qwen": rgb_qwen,
        "input_ids": input_ids,
        "proprio": proprio,
        "kv_cache_template": kv_cache_template,
        "cos": cos,
        "sin": sin,
        "causal_mask": causal_mask,
        "text_position_ids": text_position_ids,
    }


def _clone_cache(cache: Optional[ArmCKVCache]) -> Optional[ArmCKVCache]:
    if cache is None:
        return None
    c = ArmCKVCache(max_cache_views=cache.max_cache_views, pooled_global=cache.pooled_global)
    c.total_views_seen = cache.total_views_seen
    for k, (kt, vt) in cache.layer_kvs.items():
        c.layer_kvs[k] = (kt.clone(), vt.clone())
    return c


def _extract_action_tensor(head_out: Any) -> torch.Tensor:
    if torch.is_tensor(head_out):
        return head_out
    for attr in ("nav_logits", "actions_mean", "action_logits", "actions", "action_chunk", "logits"):
        if hasattr(head_out, attr):
            val = getattr(head_out, attr)
            if torch.is_tensor(val):
                return val
    if isinstance(head_out, dict):
        for k in ("nav_logits", "actions_mean", "action_logits", "actions", "action_chunk", "logits"):
            if k in head_out and torch.is_tensor(head_out[k]):
                return head_out[k]
        for v in head_out.values():
            if torch.is_tensor(v):
                return v
    if isinstance(head_out, (tuple, list)) and torch.is_tensor(head_out[0]):
        return head_out[0]
    raise TypeError(f"Cannot extract tensor from head output of type {type(head_out)}")


def _run_e2e_once(
    model: FullRealVLAProfilerModel,
    inp: Dict[str, Any],
    kv_cache: Optional[ArmCKVCache],
    n_views_active: int,
    arm_c_mode: str,
    head_mode: str,
    llm_call: Callable[[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor], Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]],
    qwen_vis_fn: Optional[Callable[[torch.Tensor], Tuple[torch.Tensor, int, int]]] = None,
    record_events: bool = False,
) -> Tuple[Optional[Dict[str, float]], Dict[str, torch.Tensor]]:
    device = model.device
    is_causal_armc = arm_c_mode == "kv_step"
    ev = (
        {
            k: torch.cuda.Event(enable_timing=True)
            for k in (
                "start",
                "after_text",
                "after_qwen_vis",
                "after_arm_c",
                "after_nat_geo",
                "after_slots",
                "after_bridge",
                "after_llm",
                "end",
            )
        }
        if record_events
        else None
    )

    if ev:
        ev["start"].record()

    text_embeds = model.lm.model.language_model.embed_tokens(inp["input_ids"])
    if ev:
        ev["after_text"].record()

    if qwen_vis_fn is not None:
        vis_base, hm, wm = qwen_vis_fn(inp["rgb_qwen"])
    else:
        vis_base, hm, wm = model.encode_qwen_visual(inp["rgb_qwen"])
    if ev:
        ev["after_qwen_vis"].record()

    if arm_c_mode == "kv_step":
        assert kv_cache is not None
        tout = model.arm_c.forward_step(
            inp["rgb_da3"], kv_cache, causal_within_chunk=(n_views_active == 1), autocast_bf16=True
        )
    else:
        tout = model.arm_c(inp["rgb_da3"], streaming_causal=False, autocast_bf16=True)
    if ev:
        ev["after_arm_c"].record()

    geo_out = model.native_pose(tout, model.native_depth, streaming_causal=is_causal_armc)
    if ev:
        ev["after_nat_geo"].record()

    slots_out = model.geo_slots(
        rgb=inp["rgb_da3"],
        patch_tokens=tout.patch_tokens,
        geo_out=geo_out,
        text_embeds=text_embeds,
        streaming_causal=is_causal_armc,
    )
    if ev:
        ev["after_slots"].record()

    vis_delta = model.run_bridge(tout.patch_tokens, tout.grid_hw)
    vis_flat = (vis_base + vis_delta).reshape(1, n_views_active * hm * wm, model.d_lm)
    if ev:
        ev["after_bridge"].record()

    tap12, tap16, tap24, last_h = llm_call(
        vis_flat,
        text_embeds,
        slots_out.slot_tokens,
        slots_out.slot_tokens_per_view,
    )
    if ev:
        ev["after_llm"].record()

    taps = {12: tap12, 16: tap16, 24: tap24}
    if head_mode == "nav":
        head_out = model.nav_head(backbone_taps=taps)
    else:
        head_out = model.qwen_oft(backbone_taps=taps, proprio=inp["proprio"])

    if ev:
        ev["end"].record()
        torch.cuda.synchronize(device)
        timings = {
            "total_ms": float(ev["start"].elapsed_time(ev["end"])),
            "text_embed_ms": float(ev["start"].elapsed_time(ev["after_text"])),
            "qwen_vit_ms": float(ev["after_text"].elapsed_time(ev["after_qwen_vis"])),
            "arm_c_ms": float(ev["after_qwen_vis"].elapsed_time(ev["after_arm_c"])),
            "native_geo_ms": float(ev["after_arm_c"].elapsed_time(ev["after_nat_geo"])),
            "geo_slots_ms": float(ev["after_nat_geo"].elapsed_time(ev["after_slots"])),
            "bridge_ms": float(ev["after_slots"].elapsed_time(ev["after_bridge"])),
            "qwen_llm_ms": float(ev["after_bridge"].elapsed_time(ev["after_llm"])),
            "action_head_ms": float(ev["after_llm"].elapsed_time(ev["end"])),
        }
    else:
        timings = None

    outputs = {
        "tap12": tap12,
        "tap16": tap16,
        "tap24": tap24,
        "last_h": last_h,
        "action": _extract_action_tensor(head_out),
    }
    return timings, outputs


def compute_parity_vs_ref(
    cand: Dict[str, torch.Tensor], ref: Dict[str, torch.Tensor]
) -> Dict[str, Any]:
    diffs: Dict[str, float] = {}
    max_all = 0.0
    for k in ("tap12", "tap16", "tap24", "last_h", "action"):
        a = cand[k].detach().float()
        b = ref[k].detach().float()
        mad = float((a - b).abs().max().item())
        mean_ad = float((a - b).abs().mean().item())
        cos = float(torch.nn.functional.cosine_similarity(a.reshape(1, -1), b.reshape(1, -1)).item())
        diffs[f"{k}_max_abs"] = float(f"{mad:.4e}")
        diffs[f"{k}_mean_abs"] = float(f"{mean_ad:.4e}")
        diffs[f"{k}_cos"] = round(cos, 6)
        max_all = max(max_all, mad)
    diffs["overall_max_abs_diff"] = float(f"{max_all:.4e}")
    diffs["action_passes_1e2_bf16_gate"] = bool(diffs["action_max_abs"] < 1e-2)
    diffs["passes_1e2_bf16_gate"] = bool(max_all < 1e-2)
    return diffs


def benchmark_variant(
    model: FullRealVLAProfilerModel,
    variant_name: str,
    scenario_name: str,
    inp: Dict[str, Any],
    n_views_active: int,
    arm_c_mode: str,
    head_mode: str,
    num_layers: int,
    llm_call: Callable,
    ref_outputs: Optional[Dict[str, torch.Tensor]],
    warmup: int,
    iters: int,
    mark_cudagraph_step: bool = False,
) -> Tuple[Dict[str, Any], Dict[str, torch.Tensor]]:
    device = model.device
    # 1. Exact parity check using a FRESH clone of the pre-filled KV cache (deterministic!)
    parity_cache = _clone_cache(inp["kv_cache_template"])
    with torch.no_grad():
        if mark_cudagraph_step:
            torch.compiler.cudagraph_mark_step_begin()
        _, parity_out = _run_e2e_once(
            model=model,
            inp=inp,
            kv_cache=parity_cache,
            n_views_active=n_views_active,
            arm_c_mode=arm_c_mode,
            head_mode=head_mode,
            llm_call=llm_call,
            record_events=False,
        )
        # Clone outputs immediately so CUDA graph static buffers are not overwritten
        parity_out = {k: v.detach().clone() for k, v in parity_out.items()}
    torch.cuda.synchronize(device)

    parity = compute_parity_vs_ref(parity_out, ref_outputs) if ref_outputs is not None else {
        "overall_max_abs_diff": 0.0,
        "passes_1e2_bf16_gate": True,
    }

    # Verify strict 72/72 fp32 GatedDeltaNet param protection still intact!
    n_fp32, _ = verify_gated_deltanet_fp32(model.lm, expected_count=72)
    assert n_fp32 == 72, f"FP32 GatedDeltaNet count drifted to {n_fp32}!"

    # 2. Latency benchmark (warmup + measured iters)
    bench_cache = _clone_cache(inp["kv_cache_template"])
    torch.cuda.reset_peak_memory_stats(device)
    t_wu0 = time.perf_counter()
    with torch.no_grad():
        for _ in range(warmup):
            if mark_cudagraph_step:
                torch.compiler.cudagraph_mark_step_begin()
            _run_e2e_once(
                model=model,
                inp=inp,
                kv_cache=bench_cache,
                n_views_active=n_views_active,
                arm_c_mode=arm_c_mode,
                head_mode=head_mode,
                llm_call=llm_call,
                record_events=False,
            )
        torch.cuda.synchronize(device)
        warmup_wall_s = round(time.perf_counter() - t_wu0, 2)

        comp_lists: Dict[str, List[float]] = {}
        for _ in range(iters):
            if mark_cudagraph_step:
                torch.compiler.cudagraph_mark_step_begin()
            r, _ = _run_e2e_once(
                model=model,
                inp=inp,
                kv_cache=bench_cache,
                n_views_active=n_views_active,
                arm_c_mode=arm_c_mode,
                head_mode=head_mode,
                llm_call=llm_call,
                record_events=True,
            )
            assert r is not None
            for k, v in r.items():
                comp_lists.setdefault(k, []).append(v)

    peak_vram_gib = round(float(torch.cuda.max_memory_allocated(device)) / (1024.0 ** 3), 2)
    total_stats = _stats_ms(comp_lists["total_ms"])
    breakdown_p50 = {k: round(float(np.percentile(v, 50)), 2) for k, v in comp_lists.items() if k != "total_ms"}
    llm_stats = _stats_ms(comp_lists["qwen_llm_ms"])

    rec = {
        "variant": variant_name,
        "scenario": scenario_name,
        "num_llm_layers": num_layers,
        "n_views_active": n_views_active,
        "arm_c_mode": arm_c_mode,
        "head_mode": head_mode,
        "warmup": warmup,
        "iters": iters,
        "warmup_incl_compile_s": warmup_wall_s,
        "fp32_deltanet_params": n_fp32,
        "total_ms": total_stats,
        "qwen_llm_ms_stats": llm_stats,
        "hz_p50": round(1000.0 / max(total_stats["p50"], 1e-6), 2),
        "hz_p95": round(1000.0 / max(total_stats["p95"], 1e-6), 2),
        "passes_150ms_p95_gate": bool(total_stats["p95"] <= 150.0),
        "components_p50_ms": breakdown_p50,
        "peak_vram_gib": peak_vram_gib,
        "parity_vs_eager": parity,
    }
    gate_str = "PASS<=150ms" if rec["passes_150ms_p95_gate"] else f"FAIL(+{total_stats['p95']-150.0:.1f}ms)"
    print(
        f"  [{variant_name:32s} | {scenario_name:18s}] "
        f"p50={total_stats['p50']:6.2f} p95={total_stats['p95']:6.2f} p99={total_stats['p99']:6.2f} ms "
        f"({gate_str}) | llm={breakdown_p50['qwen_llm_ms']:5.2f} | armc={breakdown_p50['arm_c_ms']:5.2f} | "
        f"qvit={breakdown_p50['qwen_vit_ms']:4.2f} | VRAM={peak_vram_gib:.2f}G | "
        f"act_max={parity.get('action_max_abs', 0.0):.2e} tap24_cos={parity.get('tap24_cos', 1.0):.6f}",
        flush=True,
    )
    return rec, parity_out


def main() -> None:
    ap = argparse.ArgumentParser(description="Benchmark fast zero-compression 10.72B VLA inference recipes")
    ap.add_argument("--qwen-dir", type=str, default=DEFAULT_QWEN_DIR)
    ap.add_argument("--da3-dir", type=str, default=DEFAULT_DA3_DIR)
    ap.add_argument("--arm-c-ckpt", type=str, default=DEFAULT_STEP1K_CKPT)
    ap.add_argument("--out-json", type=str, default=DEFAULT_OUT_JSON)
    ap.add_argument("--warmup", type=int, default=100)
    ap.add_argument("--iters", type=int, default=200)
    args = ap.parse_args()

    assert torch.cuda.is_available(), "CUDA GPU required"
    device = torch.device("cuda:0")
    gpu_name = torch.cuda.get_device_name(device)
    gpu_total_gib = round(float(torch.cuda.get_device_properties(device).total_memory) / (1024.0 ** 3), 2)
    print(
        f"[Env] GPU={gpu_name} ({gpu_total_gib:.2f} GiB) | torch={torch.__version__} | "
        f"cuda={torch.version.cuda} | transformers={transformers.__version__} | "
        f"triton_ok={HAS_TRITON} | warmup={args.warmup} iters={args.iters}",
        flush=True,
    )

    receipt: Dict[str, Any] = {
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "gpu_name": gpu_name,
        "gpu_total_gib": gpu_total_gib,
        "torch_version": torch.__version__,
        "cuda_version": torch.version.cuda,
        "transformers_version": transformers.__version__,
        "has_triton": HAS_TRITON,
        "warmup": args.warmup,
        "iters": args.iters,
        "stage0_micro_deltanet": {},
        "stage1_e2e_10p72b": {},
    }

    # Stage 0: Micro GatedDeltaNet kernel bench & exact fp32/bf16 parity
    receipt["stage0_micro_deltanet"] = run_micro_deltanet_bench(device)
    out_p = Path(args.out_json)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

    # Pick fastest conditioned exact solver from Stage 0 (prefer triton_fwdsub / solve_triangular over neumann_log2 for 32L conditioning)
    s132 = receipt["stage0_micro_deltanet"]["seq_lens"]["132"]
    cand_solvers = [k for k in ("triton_fwdsub", "solve_triangular") if k in s132]
    best_solver = min(cand_solvers, key=lambda k: s132[k]["p50"])
    print(f"\n[Stage0] Selected fastest well-conditioned exact GDN solver: {best_solver}", flush=True)
    receipt["selected_fast_gdn_solver"] = best_solver

    # Load REAL 10.72B model once on GPU 5
    model = FullRealVLAProfilerModel(
        qwen_dir=args.qwen_dir,
        da3_dir=args.da3_dir,
        arm_c_ckpt=args.arm_c_ckpt,
        device=device,
    )
    receipt["params"] = model.param_summary

    # Prepare the 4 core scenarios: (Nav N=1 KV cache=7->8, LIBERO N=2 fresh bidir) x (tap-24, 32L)
    scenario_specs = [
        ("nav_n1_kv_tap24", 1, 32, "kv_step", "nav", 24),
        ("nav_n1_kv_32L", 1, 32, "kv_step", "nav", 32),
        ("libero_n2_tap24", 2, 32, "bidir_batch", "oft", 24),
        ("libero_n2_32L", 2, 32, "bidir_batch", "oft", 32),
    ]
    inp_by_nv = {
        1: _prepare_scenario_inputs(model, n_views_active=1, text_len=32, arm_c_mode="kv_step"),
        2: _prepare_scenario_inputs(model, n_views_active=2, text_len=32, arm_c_mode="bidir_batch"),
    }

    eager_layers = list(model.lm.model.language_model.layers)
    ref_outputs: Dict[str, Dict[str, torch.Tensor]] = {}

    def _save_receipt() -> None:
        out_p.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

    # ------------------------------------------------------------------
    # Path A: Unmodified Eager PyTorch Baseline (exact reference)
    # ------------------------------------------------------------------
    print("\n=== Path A: Unmodified Eager PyTorch Baseline (Reference) ===", flush=True)
    _set_gdn_chunk_fn(model.lm, torch_chunk_gated_delta_rule)
    for sc_name, nv, tlen, mode, hmode, nlay in scenario_specs:
        inp = inp_by_nv[nv]
        runner = StaticLLMRunner(model, eager_layers, nlay, nv, 100, mode == "kv_step")
        llm_call = lambda vf, te, st, stv, _r=runner, _inp=inp: _r(
            vf, te, st, stv, _inp["cos"], _inp["sin"], _inp["causal_mask"], _inp["text_position_ids"]
        )
        rec, out = benchmark_variant(
            model, "A_eager_unmod", sc_name, inp, nv, mode, hmode, nlay, llm_call, None, args.warmup, args.iters
        )
        ref_outputs[sc_name] = out
        receipt["stage1_e2e_10p72b"].setdefault("A_eager_unmod", {})[sc_name] = rec
        _save_receipt()

    # ------------------------------------------------------------------
    # Path B: Eager PyTorch + Exact Fast GDN Solver (zero compile, isolates 63-loop removal)
    # ------------------------------------------------------------------
    print(f"\n=== Path B: Eager PyTorch + Exact Fast GDN ({best_solver}) ===", flush=True)
    fast_gdn_best = make_fast_chunk_gated_delta_rule(solver=best_solver)  # type: ignore[arg-type]
    _set_gdn_chunk_fn(model.lm, fast_gdn_best)
    for sc_name, nv, tlen, mode, hmode, nlay in scenario_specs:
        inp = inp_by_nv[nv]
        runner = StaticLLMRunner(model, eager_layers, nlay, nv, 100, mode == "kv_step")
        llm_call = lambda vf, te, st, stv, _r=runner, _inp=inp: _r(
            vf, te, st, stv, _inp["cos"], _inp["sin"], _inp["causal_mask"], _inp["text_position_ids"]
        )
        rec, _ = benchmark_variant(
            model,
            f"B_eager_fast_gdn_{best_solver}",
            sc_name,
            inp,
            nv,
            mode,
            hmode,
            nlay,
            llm_call,
            ref_outputs[sc_name],
            args.warmup,
            args.iters,
        )
        receipt["stage1_e2e_10p72b"].setdefault(f"B_eager_fast_gdn_{best_solver}", {})[sc_name] = rec
        _save_receipt()

    # Use exact forward-substitution Triton custom_op (or solve_triangular) for all compiled paths (exact 32L conditioning!)
    fast_gdn_compile = make_fast_chunk_gated_delta_rule(solver="triton_fwdsub" if HAS_TRITON else "solve_triangular")

    # ------------------------------------------------------------------
    # Path C: torch.compile(fullgraph=False, mode="default") on UNMODIFIED Qwen3.5-9B layers
    # ------------------------------------------------------------------
    print('\n=== Path C: torch.compile(fullgraph=False, mode="default") on UNMODIFIED layers ===', flush=True)
    torch._dynamo.reset()
    _set_gdn_chunk_fn(model.lm, torch_chunk_gated_delta_rule)
    compiled_unmod_default = [
        torch.compile(layer, fullgraph=False, mode="default") for layer in eager_layers
    ]
    for sc_name, nv, tlen, mode, hmode, nlay in scenario_specs:
        inp = inp_by_nv[nv]
        runner = StaticLLMRunner(model, compiled_unmod_default, nlay, nv, 100, mode == "kv_step")
        llm_call = lambda vf, te, st, stv, _r=runner, _inp=inp: _r(
            vf, te, st, stv, _inp["cos"], _inp["sin"], _inp["causal_mask"], _inp["text_position_ids"]
        )
        try:
            rec, _ = benchmark_variant(
                model,
                "C_compile_default_unmod",
                sc_name,
                inp,
                nv,
                mode,
                hmode,
                nlay,
                llm_call,
                ref_outputs[sc_name],
                args.warmup,
                args.iters,
            )
            receipt["stage1_e2e_10p72b"].setdefault("C_compile_default_unmod", {})[sc_name] = rec
        except Exception as exc:
            print(f"  [C_compile_default_unmod | {sc_name}] ERROR: {exc}", flush=True)
            receipt["stage1_e2e_10p72b"].setdefault("C_compile_default_unmod", {})[sc_name] = {"error": str(exc)}
        _save_receipt()
    del compiled_unmod_default
    gc.collect()
    torch.cuda.empty_cache()

    # ------------------------------------------------------------------
    # Path C2: torch.compile(fullgraph=False, mode="reduce-overhead") on UNMODIFIED layers
    # ------------------------------------------------------------------
    print('\n=== Path C2: torch.compile(fullgraph=False, mode="reduce-overhead") on UNMODIFIED layers ===', flush=True)
    torch._dynamo.reset()
    _set_gdn_chunk_fn(model.lm, torch_chunk_gated_delta_rule)
    compiled_unmod_ro = [
        torch.compile(layer, fullgraph=False, mode="reduce-overhead") for layer in eager_layers
    ]
    for sc_name, nv, tlen, mode, hmode, nlay in scenario_specs:
        inp = inp_by_nv[nv]
        runner = StaticLLMRunner(model, compiled_unmod_ro, nlay, nv, 100, mode == "kv_step")
        llm_call = lambda vf, te, st, stv, _r=runner, _inp=inp: _r(
            vf, te, st, stv, _inp["cos"], _inp["sin"], _inp["causal_mask"], _inp["text_position_ids"]
        )
        try:
            rec, _ = benchmark_variant(
                model,
                "C2_compile_ro_unmod",
                sc_name,
                inp,
                nv,
                mode,
                hmode,
                nlay,
                llm_call,
                ref_outputs[sc_name],
                args.warmup,
                args.iters,
                mark_cudagraph_step=True,
            )
            receipt["stage1_e2e_10p72b"].setdefault("C2_compile_ro_unmod", {})[sc_name] = rec
        except Exception as exc:
            print(f"  [C2_compile_ro_unmod | {sc_name}] ERROR: {exc}", flush=True)
            receipt["stage1_e2e_10p72b"].setdefault("C2_compile_ro_unmod", {})[sc_name] = {"error": str(exc)}
        _save_receipt()
    del compiled_unmod_ro
    gc.collect()
    torch.cuda.empty_cache()

    # ------------------------------------------------------------------
    # Path D: torch.compile(fullgraph=False, mode="default") + Exact Fast GDN (triton_fwdsub)
    # ------------------------------------------------------------------
    print('\n=== Path D: torch.compile(fullgraph=False, mode="default") + Fast GDN (triton_fwdsub) ===', flush=True)
    torch._dynamo.reset()
    _set_gdn_chunk_fn(model.lm, fast_gdn_compile)
    compiled_fast_default = [
        torch.compile(layer, fullgraph=False, mode="default") for layer in eager_layers
    ]
    for sc_name, nv, tlen, mode, hmode, nlay in scenario_specs:
        inp = inp_by_nv[nv]
        runner = StaticLLMRunner(model, compiled_fast_default, nlay, nv, 100, mode == "kv_step")
        llm_call = lambda vf, te, st, stv, _r=runner, _inp=inp: _r(
            vf, te, st, stv, _inp["cos"], _inp["sin"], _inp["causal_mask"], _inp["text_position_ids"]
        )
        rec, _ = benchmark_variant(
            model,
            "D_compile_default_fast_gdn",
            sc_name,
            inp,
            nv,
            mode,
            hmode,
            nlay,
            llm_call,
            ref_outputs[sc_name],
            args.warmup,
            args.iters,
        )
        receipt["stage1_e2e_10p72b"].setdefault("D_compile_default_fast_gdn", {})[sc_name] = rec
        _save_receipt()

    # ------------------------------------------------------------------
    # Path E: Compiled (mode="default") Fast GDN layers + Single Whole-LLM CUDA Graph Capture
    #         (Zero Python loop overhead across all 24L/32L + L16/L24 SlotCrossAttn!)
    # ------------------------------------------------------------------
    print("\n=== Path E: Compiled Fast GDN Layers + Whole-LLM Single CUDA Graph ===", flush=True)
    for sc_name, nv, tlen, mode, hmode, nlay in scenario_specs:
        inp = inp_by_nv[nv]
        runner = StaticLLMRunner(model, compiled_fast_default, nlay, nv, 100, mode == "kv_step")
        # Build realistic sample tensors for graph capture
        with torch.no_grad():
            sample_te = model.lm.model.language_model.embed_tokens(inp["input_ids"])
            sample_vf = torch.randn(1, nv * 100, model.d_lm, device=device, dtype=torch.bfloat16)
            sample_st = torch.randn(1, 32, 256, device=device, dtype=torch.bfloat16)
            sample_stv = torch.randn(1, nv, 32, 256, device=device, dtype=torch.bfloat16)
        cg_llm = CUDAGraphedLLM(
            runner=runner,
            sample_inputs=(
                sample_vf,
                sample_te,
                sample_st,
                sample_stv,
                inp["cos"],
                inp["sin"],
                inp["causal_mask"],
                inp["text_position_ids"],
            ),
            device=device,
            warmup_runs=5,
        )
        rec, _ = benchmark_variant(
            model,
            "E_compile_cudagraph_llm",
            sc_name,
            inp,
            nv,
            mode,
            hmode,
            nlay,
            cg_llm,
            ref_outputs[sc_name],
            args.warmup,
            args.iters,
        )
        receipt["stage1_e2e_10p72b"].setdefault("E_compile_cudagraph_llm", {})[sc_name] = rec
        _save_receipt()
        del cg_llm
        gc.collect()
        torch.cuda.empty_cache()

    del compiled_fast_default
    gc.collect()
    torch.cuda.empty_cache()

    # ------------------------------------------------------------------
    # Path F: torch.compile(fullgraph=False, mode="reduce-overhead") on Fast GDN layers
    # ------------------------------------------------------------------
    print('\n=== Path F: torch.compile(fullgraph=False, mode="reduce-overhead") + Fast GDN ===', flush=True)
    torch._dynamo.reset()
    _set_gdn_chunk_fn(model.lm, fast_gdn_compile)
    compiled_fast_ro = [
        torch.compile(layer, fullgraph=False, mode="reduce-overhead") for layer in eager_layers
    ]
    for sc_name, nv, tlen, mode, hmode, nlay in scenario_specs:
        inp = inp_by_nv[nv]
        runner = StaticLLMRunner(model, compiled_fast_ro, nlay, nv, 100, mode == "kv_step")
        llm_call = lambda vf, te, st, stv, _r=runner, _inp=inp: _r(
            vf, te, st, stv, _inp["cos"], _inp["sin"], _inp["causal_mask"], _inp["text_position_ids"]
        )
        try:
            rec, _ = benchmark_variant(
                model,
                "F_compile_reduce_overhead_fast",
                sc_name,
                inp,
                nv,
                mode,
                hmode,
                nlay,
                llm_call,
                ref_outputs[sc_name],
                args.warmup,
                args.iters,
                mark_cudagraph_step=True,
            )
            receipt["stage1_e2e_10p72b"].setdefault("F_compile_reduce_overhead_fast", {})[sc_name] = rec
        except Exception as exc:
            print(f"  [F_compile_reduce_overhead_fast | {sc_name}] ERROR: {exc}", flush=True)
            receipt["stage1_e2e_10p72b"].setdefault("F_compile_reduce_overhead_fast", {})[sc_name] = {"error": str(exc)}
        _save_receipt()
    del compiled_fast_ro
    gc.collect()
    torch.cuda.empty_cache()

    # ------------------------------------------------------------------
    # Path G: Full E2E Fast Recipe — Whole-LLM CUDA Graph + Compiled Qwen ViT + Compiled DA3 MLPs/Local Blocks
    # ------------------------------------------------------------------
    print("\n=== Path G: Full E2E Fast Recipe (Compiled Fast-GDN Whole-LLM CUDA Graph + Compiled Vision/Arm C) ===", flush=True)
    torch._dynamo.reset()
    _set_gdn_chunk_fn(model.lm, fast_gdn_compile)
    compiled_fast_default_g = [
        torch.compile(layer, fullgraph=False, mode="default") for layer in eager_layers
    ]
    orig_visual = model.lm.model.visual
    da3_blocks = model.arm_c.base_trunk.da3.backbone.pretrained.blocks
    orig_da3_mlps = [blk.mlp for blk in da3_blocks]
    try:
        model.lm.model.visual = torch.compile(orig_visual, fullgraph=False, mode="default")
        # Compile SwiGLU MLPs across all 40 DA3 ViT-G/14 blocks (preserves blk.norm1/attn attributes for CausalArmCTrunk)
        for bi, blk in enumerate(da3_blocks):
            blk.mlp = torch.compile(orig_da3_mlps[bi], fullgraph=False, mode="default")

        for sc_name, nv, tlen, mode, hmode, nlay in scenario_specs:
            inp = inp_by_nv[nv]
            runner = StaticLLMRunner(model, compiled_fast_default_g, nlay, nv, 100, mode == "kv_step")
            with torch.no_grad():
                sample_te = model.lm.model.language_model.embed_tokens(inp["input_ids"])
                sample_vf = torch.randn(1, nv * 100, model.d_lm, device=device, dtype=torch.bfloat16)
                sample_st = torch.randn(1, 32, 256, device=device, dtype=torch.bfloat16)
                sample_stv = torch.randn(1, nv, 32, 256, device=device, dtype=torch.bfloat16)
            cg_llm = CUDAGraphedLLM(
                runner=runner,
                sample_inputs=(
                    sample_vf,
                    sample_te,
                    sample_st,
                    sample_stv,
                    inp["cos"],
                    inp["sin"],
                    inp["causal_mask"],
                    inp["text_position_ids"],
                ),
                device=device,
                warmup_runs=5,
            )
            rec, _ = benchmark_variant(
                model,
                "G_full_e2e_compiled_cg",
                sc_name,
                inp,
                nv,
                mode,
                hmode,
                nlay,
                cg_llm,
                ref_outputs[sc_name],
                args.warmup,
                args.iters,
            )
            receipt["stage1_e2e_10p72b"].setdefault("G_full_e2e_compiled_cg", {})[sc_name] = rec
            _save_receipt()
            del cg_llm
            gc.collect()
            torch.cuda.empty_cache()
    except Exception as exc:
        print(f"  [G_full_e2e_compiled_cg] ERROR: {exc}", flush=True)
        receipt["stage1_e2e_10p72b"]["G_full_e2e_compiled_cg"] = {"error": str(exc)}
        _save_receipt()
    finally:
        model.lm.model.visual = orig_visual
        for bi, blk in enumerate(da3_blocks):
            blk.mlp = orig_da3_mlps[bi]

    print(f"\n[DONE] Saved complete fast-VLA kernel receipt -> {out_p}", flush=True)


if __name__ == "__main__":
    main()
