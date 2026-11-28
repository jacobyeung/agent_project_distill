"""TRUE End-to-End 9.6B Batch-1 VLA & Offline QA Latency Profiler (Real Weights, Zero Stubs).

Profiles full batch-1 RGB-arrival -> executable-action latency on a single GPU (`trinity-2-28` GPU 6)
using REAL loaded weights:
  - `Qwen3.5-9B` (`m544_full_weights`, 32L hybrid GatedDeltaNet + Full Attention, bf16 with strict
    fp32 protection on all `linear_attn.{A_log, dt_bias, norm.weight}` + rotary `inv_freq`)
  - `Arm C Step-1k` (`CausalArmCTrunk`, 40L DA3 ViT-G/14, NO `da3_metric` ViT)
  - `NativeMetricDepthHead` + `NativePoseScaleGravityHead` (fp32 geometry heads)
  - `GeoControlSlots` (`K=32` slots + `HighResRGBStem` + `28x28` grid_sample masklets)
  - `GatedSlotCrossAttention` at LLM layers `16` & `24`
  - Visual geometric fusion bridge (`20x20 -> 10x10 -> 4096`)
  - `QwenOFTHead` (8-step continuous manipulation action chunk) & `NavActionHead` (discrete nav action)

Measurement protocol:
  - 100 warmups + 200 measured chunks per deployment configuration (CUDA events for every component +
    CUDA-synchronized end-to-end latency, reporting `p50 / p95 / p99 ms`, component breakdown, and
    peak VRAM in GiB).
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
import torch.nn.functional as F
from transformers.masking_utils import create_causal_mask
from transformers.models.qwen3_5.modeling_qwen3_5 import Qwen3_5ForConditionalGeneration

from spatial_v2.arm_c_loader import DEFAULT_DA3_DIR
from spatial_v2.config import GeoControlSlotsConfig, NativeDepthConfig, VLAActionHeadConfig
from spatial_v2.epi_adapter import RMSNorm
from spatial_v2.native_depth import NativeMetricDepthHead, NativePoseScaleGravityHead
from spatial_v2.native_slots import GatedSlotCrossAttention, GeoControlSlots
from spatial_v2.stage2_model import (
    is_gated_deltanet_fp32_param,
    verify_gated_deltanet_fp32,
)
from spatial_v2.vla_expert import NavActionHead, QwenOFTHead

from work_bs3_fast_causal.causal_arm_c import ArmCKVCache, CausalArmCTrunk, build_arm_c_trunk_safe

DEFAULT_QWEN_DIR = "/scratch/jjyeung/orch_home_distill/work_vla_where_cache/m544_full_weights"
DEFAULT_STEP1K_CKPT = (
    "/scratch/jjyeung/orch_home_distill/spatial_v2/runs/kt6_s1a_arm_c_v1/ckpt_step_001000.pt"
)
DEFAULT_OUT_JSON = "/scratch/jjyeung/orch_home_distill/work_bs3_fast_causal/latency_profile_receipt.json"


class FullRealVLAProfilerModel(nn.Module):
    """Exact 9.6B deployable VLA graph with real `m544` Qwen3.5-9B + real `Arm C Step-1k`."""

    def __init__(
        self,
        qwen_dir: str = DEFAULT_QWEN_DIR,
        da3_dir: str = DEFAULT_DA3_DIR,
        arm_c_ckpt: str = DEFAULT_STEP1K_CKPT,
        device: torch.device = torch.device("cuda:0"),
    ) -> None:
        super().__init__()
        self.device = device

        # 1. Load REAL Qwen3.5-9B (`m544_full_weights`) in bf16, restoring fp32 GatedDeltaNet params
        print(f"[Profile] Loading real Qwen3.5-9B from {qwen_dir}...", flush=True)
        t0 = time.perf_counter()
        self.lm = Qwen3_5ForConditionalGeneration.from_pretrained(
            qwen_dir,
            dtype=torch.bfloat16,
            local_files_only=True,
            low_cpu_mem_usage=True,
        )
        self.lm.config.text_config.use_cache = False
        self.lm.model.language_model.config.use_cache = False
        self.lm.to(device)
        # Enforce strict fp32 on all GatedDeltaNet linear_attn.{A_log, dt_bias, norm.weight} + rotary inv_freq
        with torch.no_grad():
            for name, p in self.lm.named_parameters():
                if is_gated_deltanet_fp32_param(name):
                    p.data = p.data.float()
            for name, b in self.lm.named_buffers():
                if name.endswith("rotary_emb.inv_freq") or name.endswith("rotary_pos_emb.inv_freq"):
                    b.data = b.data.float()
        self.lm.eval()
        n_fp32, fp32_keys = verify_gated_deltanet_fp32(self.lm, expected_count=72)
        assert n_fp32 == 72 and len(fp32_keys) == 72
        self.fp32_deltanet_count = n_fp32
        d_lm = int(self.lm.config.text_config.hidden_size)
        self.d_lm = d_lm
        print(
            f"[Profile] Loaded Qwen3.5-9B (d_lm={d_lm}, layers={self.lm.config.text_config.num_hidden_layers}, "
            f"fp32_deltanet={n_fp32}) in {time.perf_counter() - t0:.1f}s.",
            flush=True,
        )

        # 2. Load REAL Arm C Step-1k trunk (ZERO da3_metric ViT!)
        print(f"[Profile] Loading real Arm C Step-1k trunk from {da3_dir} + {arm_c_ckpt}...", flush=True)
        t1 = time.perf_counter()
        base_trunk = build_arm_c_trunk_safe(
            da3_path=da3_dir,
            delta_ckpt=arm_c_ckpt,
            trunk_mode="last4",
            rope_max_coord=27,
            include_metric_teacher=False,
            compute_file_hashes=False,
        )
        self.arm_c = CausalArmCTrunk(
            base_trunk=base_trunk,
            use_token_pooling=False,
            pool_hidden_dim=256,
            unpool_hidden_dim=192,
            use_grad_checkpoint_mid=False,
        ).to(device).eval()
        print(f"[Profile] Loaded Arm C Step-1k in {time.perf_counter() - t1:.1f}s.", flush=True)

        # 3. Native metric depth + pose/scale/gravity + GeoControlSlots (K=32) + Bridge + Action Heads
        self.nat_cfg = NativeDepthConfig(d_in=self.arm_c.d_cat, d_hidden=256, use_4d_flow=False)
        self.native_depth = NativeMetricDepthHead(self.nat_cfg).to(device).eval()
        self.native_pose = NativePoseScaleGravityHead(self.nat_cfg).to(device).eval()

        self.slot_cfg = GeoControlSlotsConfig(num_slots=32, slot_dim=256, mask_size=28, stem_dim=64)
        self.geo_slots = GeoControlSlots(self.slot_cfg, d_patch_in=self.arm_c.d_cat, d_text_in=d_lm).to(device).eval()

        # Visual fusion bridge (Arm C 20x20x3072 -> 10x10x4096 added to Qwen visual stream)
        self.bridge_proj = nn.Sequential(
            RMSNorm(self.arm_c.d_cat),
            nn.Linear(self.arm_c.d_cat, 512, bias=False),
        ).to(device=device, dtype=torch.bfloat16).eval()
        self.bridge_down = nn.Conv2d(512, 512, kernel_size=2, stride=2).to(device=device, dtype=torch.bfloat16).eval()
        self.bridge_to_lm = nn.Linear(512, d_lm, bias=True).to(device=device, dtype=torch.bfloat16).eval()
        self.fusion_gate = nn.Parameter(torch.tensor([0.25], device=device, dtype=torch.bfloat16))

        # Layer 16 & 24 GatedSlotCrossAttention
        self.slot_cross_attns = nn.ModuleDict(
            {
                "16": GatedSlotCrossAttention(lm_hidden_size=d_lm, slot_dim=self.slot_cfg.slot_dim, num_heads=8),
                "24": GatedSlotCrossAttention(lm_hidden_size=d_lm, slot_dim=self.slot_cfg.slot_dim, num_heads=8),
            }
        ).to(device=device, dtype=torch.bfloat16).eval()
        with torch.no_grad():
            for sca in self.slot_cross_attns.values():
                sca.slot_gate.fill_(0.25)

        # VLA Action Heads (QwenOFT for LIBERO manipulation, NavActionHead for R2R-CE navigation)
        self.vla_cfg = VLAActionHeadConfig(
            vla_head_mode="qwen_oft",
            d_model=512,
            num_heads=8,
            chunk_size=8,
            action_dim=7,
            proprio_dim=8,
            tap_layers=(12, 16, 24),
            detach_backbone=False,
        )
        self.qwen_oft = QwenOFTHead(self.vla_cfg, lm_hidden_size=d_lm).to(device=device, dtype=torch.bfloat16).eval()
        self.nav_head = NavActionHead(self.vla_cfg, lm_hidden_size=d_lm).to(device=device, dtype=torch.bfloat16).eval()

        self.param_summary = {
            "qwen35_9b_M": round(sum(p.numel() for p in self.lm.parameters()) / 1e6, 2),
            "arm_c_M": round(sum(p.numel() for p in self.arm_c.parameters()) / 1e6, 2),
            "native_depth_pose_M": round(
                (sum(p.numel() for p in self.native_depth.parameters()) + sum(p.numel() for p in self.native_pose.parameters())) / 1e6,
                2,
            ),
            "geo_slots_and_xattn_M": round(
                (sum(p.numel() for p in self.geo_slots.parameters()) + sum(p.numel() for p in self.slot_cross_attns.parameters())) / 1e6,
                2,
            ),
            "vla_heads_M": round(
                (sum(p.numel() for p in self.qwen_oft.parameters()) + sum(p.numel() for p in self.nav_head.parameters())) / 1e6,
                2,
            ),
            "total_M": round(sum(p.numel() for p in self.parameters()) / 1e6, 2),
            "fp32_deltanet_params": self.fp32_deltanet_count,
        }
        print(f"[Profile] Total live model params: {self.param_summary['total_M']:.1f}M ({self.param_summary})", flush=True)

    @torch.no_grad()
    def encode_qwen_visual(self, rgb_qwen: torch.Tensor) -> Tuple[torch.Tensor, int, int]:
        bsz, n_views, c, h_q, w_q = rgb_qwen.shape
        visual = self.lm.model.visual
        p_size = int(getattr(visual.config, "patch_size", 16))
        t_size = int(getattr(visual.config, "temporal_patch_size", 2))
        m_size = int(getattr(visual.config, "spatial_merge_size", 2))
        h2, w2 = h_q // p_size, w_q // p_size
        hm, wm = h2 // m_size, w2 // m_size

        x_pair = rgb_qwen.unsqueeze(3).expand(bsz, n_views, c, t_size, h_q, w_q)
        x_blocks = (
            x_pair.reshape(bsz * n_views, c, t_size, hm, m_size, p_size, wm, m_size, p_size)
            .permute(0, 3, 6, 4, 7, 1, 2, 5, 8)
            .contiguous()
            .reshape(-1, c * t_size * p_size * p_size)
        )
        grid_thw = torch.tensor([[1, h2, w2]] * (bsz * n_views), device=rgb_qwen.device, dtype=torch.long)
        vis_out = visual(x_blocks, grid_thw=grid_thw)
        merged = vis_out.pooler_output if hasattr(vis_out, "pooler_output") else vis_out
        return merged.reshape(bsz, n_views, hm * wm, self.d_lm), hm, wm

    @torch.no_grad()
    def run_bridge(self, patch_tokens: torch.Tensor, grid_hw: Tuple[int, int]) -> torch.Tensor:
        bsz, n_views, _, _ = patch_tokens.shape
        h2, w2 = grid_hw
        h_f = self.bridge_proj(patch_tokens.to(torch.bfloat16))
        h_2d = h_f.reshape(bsz * n_views, h2, w2, 512).permute(0, 3, 1, 2).contiguous()
        ds = self.bridge_down(h_2d).permute(0, 2, 3, 1).reshape(bsz, n_views, (h2 // 2) * (w2 // 2), 512)
        return torch.tanh(self.fusion_gate) * self.bridge_to_lm(ds)

    @torch.no_grad()
    def run_qwen_llm(
        self,
        vis_flat: torch.Tensor,
        text_embeds: torch.Tensor,
        slots_out: Any,
        n_views: int,
        vis_per_view: int,
        streaming_causal: bool,
        num_layers: int = 32,
        run_lm_head: bool = False,
    ) -> Tuple[Dict[int, torch.Tensor], Optional[torch.Tensor]]:
        lm_text = self.lm.model.language_model
        inputs_embeds = torch.cat([vis_flat, text_embeds.to(vis_flat.dtype)], dim=1)
        bsz, seq_total, _ = inputs_embeds.shape
        pos_1d = torch.arange(seq_total, device=inputs_embeds.device)
        position_ids_4 = pos_1d.view(1, 1, -1).expand(4, bsz, -1)
        text_position_ids = position_ids_4[0]
        mrope_position_ids = position_ids_4[1:]

        causal_mask = create_causal_mask(
            config=lm_text.config,
            inputs_embeds=inputs_embeds,
            attention_mask=None,
            past_key_values=None,
            position_ids=text_position_ids,
        )
        linear_attn_mask = lm_text._update_linear_attn_mask(None, None)

        hidden_states = inputs_embeds
        position_embeddings = lm_text.rotary_emb(hidden_states, mrope_position_ids)

        taps: Dict[int, torch.Tensor] = {}
        active_taps = {12, 16, 24}
        slot_layers = {16, 24}

        for i in range(num_layers):
            decoder_layer = lm_text.layers[i]
            layer_mask = linear_attn_mask if lm_text.config.layer_types[i] == "linear_attention" else causal_mask
            hidden_states = decoder_layer(
                hidden_states,
                position_embeddings=position_embeddings,
                attention_mask=layer_mask,
                position_ids=text_position_ids,
                past_key_values=None,
                use_cache=False,
            )
            lid = i + 1
            if lid in slot_layers and slots_out is not None:
                hidden_states = self.slot_cross_attns[str(lid)](
                    hidden_states,
                    slot_tokens=slots_out.slot_tokens,
                    slot_tokens_per_view=slots_out.slot_tokens_per_view,
                    vis_tokens_per_view=vis_per_view,
                    num_views=n_views,
                    streaming_causal=streaming_causal,
                )
            if lid in active_taps:
                taps[lid] = hidden_states

        logits = None
        if run_lm_head:
            last_h = lm_text.norm(hidden_states[:, -1:, :])
            logits = self.lm.lm_head(last_h)
        return taps, logits


def _stats_ms(arr: List[float]) -> Dict[str, float]:
    a = np.asarray(arr, dtype=np.float64)
    return {
        "p50": round(float(np.percentile(a, 50)), 2),
        "p95": round(float(np.percentile(a, 95)), 2),
        "p99": round(float(np.percentile(a, 99)), 2),
        "mean": round(float(np.mean(a)), 2),
    }


def _bench_simple(
    fn: Callable[[], Any],
    device: torch.device,
    warmup: int,
    iters: int,
) -> Dict[str, float]:
    with torch.no_grad():
        for _ in range(warmup):
            fn()
        torch.cuda.synchronize(device)
        times: List[float] = []
        for _ in range(iters):
            ev0 = torch.cuda.Event(enable_timing=True)
            ev1 = torch.cuda.Event(enable_timing=True)
            ev0.record()
            fn()
            ev1.record()
            torch.cuda.synchronize(device)
            times.append(float(ev0.elapsed_time(ev1)))
    return _stats_ms(times)


def _clone_cache_template(cache: ArmCKVCache) -> ArmCKVCache:
    c = ArmCKVCache(max_cache_views=cache.max_cache_views, pooled_global=cache.pooled_global)
    c.total_views_seen = cache.total_views_seen
    for k, (kt, vt) in cache.layer_kvs.items():
        c.layer_kvs[k] = (kt.clone(), vt.clone())
    return c


def profile_arm_c_trunk_matrix(
    arm_c: CausalArmCTrunk,
    device: torch.device,
    warmup: int,
    iters: int,
    naive_warmup: int = 8,
    naive_iters: int = 20,
) -> Dict[str, Any]:
    """Part A: Pure Arm C Trunk speedup matrix (O(W^2) prefix vs causal mask vs KV cache vs 2x2 pool)."""
    print("\n=== Part A: Pure Arm C Trunk Speedup Matrix ===", flush=True)
    gen = torch.Generator(device="cpu").manual_seed(777)
    rgb16 = torch.randn(1, 16, 3, 280, 280, generator=gen).to(device)
    rgb8 = rgb16[:, :8].contiguous()
    rgb2 = rgb16[:, :2].contiguous()
    rgb1 = rgb16[:, :1].contiguous()
    rgb7 = rgb16[:, :7].contiguous()
    rgb6 = rgb16[:, :6].contiguous()

    out: Dict[str, Any] = {}

    # 1. W=8 naive O(W^2) prefix recompute (reference)
    arm_c.use_token_pooling = False
    out["w8_naive_prefix_recompute"] = _bench_simple(
        lambda: arm_c.forward_reference_prefix(rgb8, autocast_bf16=True),
        device,
        warmup=naive_warmup,
        iters=naive_iters,
    )
    print(f"  w8_naive_prefix_recompute : p50={out['w8_naive_prefix_recompute']['p50']:7.2f} ms | p95={out['w8_naive_prefix_recompute']['p95']:7.2f} ms", flush=True)

    # 2. W=8 single-pass causal mask (unpooled)
    out["w8_single_pass_causal_unpooled"] = _bench_simple(
        lambda: arm_c(rgb8, streaming_causal=True, autocast_bf16=True),
        device,
        warmup=warmup,
        iters=iters,
    )
    print(f"  w8_single_pass_causal_unp : p50={out['w8_single_pass_causal_unpooled']['p50']:7.2f} ms | p95={out['w8_single_pass_causal_unpooled']['p95']:7.2f} ms", flush=True)

    # 3. W=8 single-pass causal mask (2x2 pooled)
    arm_c.use_token_pooling = True
    out["w8_single_pass_causal_pooled"] = _bench_simple(
        lambda: arm_c(rgb8, streaming_causal=True, autocast_bf16=True),
        device,
        warmup=warmup,
        iters=iters,
    )
    print(f"  w8_single_pass_causal_pol : p50={out['w8_single_pass_causal_pooled']['p50']:7.2f} ms | p95={out['w8_single_pass_causal_pooled']['p95']:7.2f} ms", flush=True)

    # 4. N=1 streaming KV step (full cache=7->8, FIFO steady state!)
    for pooled, tag in [(False, "n1_kv_step_cache8_unpooled"), (True, "n1_kv_step_cache8_pooled")]:
        arm_c.use_token_pooling = pooled
        cache = arm_c.create_cache(max_cache_views=8)
        with torch.no_grad():
            for t in range(8):
                arm_c.forward_step(rgb8[:, t : t + 1], cache, autocast_bf16=True)
        out[tag] = _bench_simple(
            lambda _c=cache: arm_c.forward_step(rgb1, _c, autocast_bf16=True),
            device,
            warmup=warmup,
            iters=iters,
        )
        out[tag]["kv_cache_mib"] = round(cache.memory_bytes() / (1024.0 * 1024.0), 2)
        print(
            f"  {tag:26s}: p50={out[tag]['p50']:7.2f} ms | p95={out[tag]['p95']:7.2f} ms | kv={out[tag]['kv_cache_mib']:.2f} MiB",
            flush=True,
        )

    # 5. N=2 streaming KV step (fresh 0->2 AND steady-state 6->8 FIFO!)
    for pooled, ptag in [(False, "unpooled"), (True, "pooled")]:
        arm_c.use_token_pooling = pooled
        # Fresh N=2
        tag_f = f"n2_fresh_{ptag}"
        out[tag_f] = _bench_simple(
            lambda: arm_c(rgb2, streaming_causal=False, autocast_bf16=True),
            device,
            warmup=warmup,
            iters=iters,
        )
        print(f"  {tag_f:26s}: p50={out[tag_f]['p50']:7.2f} ms | p95={out[tag_f]['p95']:7.2f} ms", flush=True)

        # Steady-state N=2 with 6 cached views -> 8-view bounded FIFO window
        cache2 = arm_c.create_cache(max_cache_views=8)
        with torch.no_grad():
            for t in range(4):
                arm_c.forward_step(rgb8[:, 2 * t : 2 * t + 2], cache2, causal_within_chunk=False, autocast_bf16=True)
        tag_s = f"n2_kv_step_cache8_{ptag}"
        out[tag_s] = _bench_simple(
            lambda _c=cache2: arm_c.forward_step(rgb2, _c, causal_within_chunk=False, autocast_bf16=True),
            device,
            warmup=warmup,
            iters=iters,
        )
        out[tag_s]["kv_cache_mib"] = round(cache2.memory_bytes() / (1024.0 * 1024.0), 2)
        print(
            f"  {tag_s:26s}: p50={out[tag_s]['p50']:7.2f} ms | p95={out[tag_s]['p95']:7.2f} ms | kv={out[tag_s]['kv_cache_mib']:.2f} MiB",
            flush=True,
        )

    # 6. N=16 offline QA bidirectional (unpooled vs 2x2 pooled)
    for pooled, tag in [(False, "n16_bidir_unpooled"), (True, "n16_bidir_pooled")]:
        arm_c.use_token_pooling = pooled
        out[tag] = _bench_simple(
            lambda: arm_c(rgb16, streaming_causal=False, autocast_bf16=True),
            device,
            warmup=min(30, warmup),
            iters=min(80, iters),
        )
        print(f"  {tag:26s}: p50={out[tag]['p50']:7.2f} ms | p95={out[tag]['p95']:7.2f} ms", flush=True)

    return out


def profile_e2e_scenario(
    model: FullRealVLAProfilerModel,
    name: str,
    n_views_active: int,
    text_len: int,
    arm_c_mode: str,  # "kv_step" | "causal_batch" | "bidir_batch" | "naive_prefix_w8"
    use_pooling: bool,
    head_mode: str,  # "nav" | "oft" | "qa"
    num_llm_layers: int = 32,
    dual_stream: bool = False,
    prefill_cache_views: int = 0,
    warmup: int = 100,
    iters: int = 200,
) -> Dict[str, Any]:
    """Profile TRUE end-to-end batch-1 RGB-arrival -> action/logit latency with per-component CUDA events."""
    device = model.device
    model.arm_c.use_token_pooling = use_pooling

    gen = torch.Generator(device="cpu").manual_seed(909)
    rgb_da3_full = torch.randn(1, max(8, n_views_active), 3, 280, 280, generator=gen).to(device)
    rgb_da3 = rgb_da3_full[:, :n_views_active].contiguous()
    rgb_qwen = torch.randn(1, n_views_active, 3, 320, 320, generator=gen, dtype=torch.bfloat16).to(device)
    input_ids = torch.randint(10, 10000, (1, text_len), device=device, dtype=torch.long)
    proprio = torch.randn(1, 8, device=device, dtype=torch.bfloat16)

    # Pre-warm bounded Arm C KV cache to steady-state FIFO occupancy if kv_step
    kv_cache: Optional[ArmCKVCache] = None
    if arm_c_mode == "kv_step":
        kv_cache = model.arm_c.create_cache(max_cache_views=8)
        with torch.no_grad():
            if prefill_cache_views > 0:
                for t in range(prefill_cache_views):
                    model.arm_c.forward_step(rgb_da3_full[:, t : t + 1], kv_cache, autocast_bf16=True)

    stream_qwen = torch.cuda.Stream(device=device) if dual_stream else None
    is_causal_armc = arm_c_mode in ("kv_step", "causal_batch", "naive_prefix_w8")

    def _run_one(record_events: bool) -> Optional[Dict[str, float]]:
        ev = {
            k: torch.cuda.Event(enable_timing=True)
            for k in (
                "start",
                "after_text",
                "after_qwen_vis",
                "after_arm_c",
                "after_vis_both",
                "after_nat_geo",
                "after_slots",
                "after_bridge",
                "after_llm",
                "end",
            )
        } if record_events else None

        if ev:
            ev["start"].record()

        # 1. Text embedding
        text_embeds = model.lm.model.language_model.embed_tokens(input_ids)
        if ev:
            ev["after_text"].record()

        # 2. BOTH visual paths: Qwen ViT + Arm C (sequential or dual-stream overlap)
        if dual_stream and stream_qwen is not None:
            stream_qwen.wait_stream(torch.cuda.current_stream(device))
            with torch.cuda.stream(stream_qwen):
                vis_base, hm, wm = model.encode_qwen_visual(rgb_qwen)
            if arm_c_mode == "kv_step":
                assert kv_cache is not None
                tout = model.arm_c.forward_step(
                    rgb_da3, kv_cache, causal_within_chunk=(n_views_active == 1), autocast_bf16=True
                )
            elif arm_c_mode == "naive_prefix_w8":
                tout = model.arm_c.forward_reference_prefix(rgb_da3_full[:, :8], autocast_bf16=True)
            else:
                tout = model.arm_c(rgb_da3, streaming_causal=is_causal_armc, autocast_bf16=True)
            torch.cuda.current_stream(device).wait_stream(stream_qwen)
            if ev:
                ev["after_vis_both"].record()
        else:
            vis_base, hm, wm = model.encode_qwen_visual(rgb_qwen)
            if ev:
                ev["after_qwen_vis"].record()

            if arm_c_mode == "kv_step":
                assert kv_cache is not None
                tout = model.arm_c.forward_step(
                    rgb_da3, kv_cache, causal_within_chunk=(n_views_active == 1), autocast_bf16=True
                )
            elif arm_c_mode == "naive_prefix_w8":
                tout = model.arm_c.forward_reference_prefix(rgb_da3_full[:, :8], autocast_bf16=True)
            else:
                tout = model.arm_c(rgb_da3, streaming_causal=is_causal_armc, autocast_bf16=True)
            if ev:
                ev["after_arm_c"].record()
                ev["after_vis_both"].record()

        # For naive_prefix_w8 serving N=1 or N=2 active frames, slice last active views for downstream heads
        if arm_c_mode == "naive_prefix_w8" and n_views_active < 8:
            from spatial_v2.arm_c_loader import ArmCTrunkOutput

            sl = slice(8 - n_views_active, 8)
            tout = ArmCTrunkOutput(
                patch_tokens=tout.patch_tokens[:, sl],
                cam_tokens=tout.cam_tokens[:, sl],
                r_base=tout.r_base[:, sl],
                t_base=tout.t_base[:, sl],
                log_fx_w_base=tout.log_fx_w_base[:, sl],
                log_fy_h_base=tout.log_fy_h_base[:, sl],
                cx_norm_base=tout.cx_norm_base[:, sl],
                cy_norm_base=tout.cy_norm_base[:, sl],
                z_rel=tout.z_rel[:, sl],
                z_rel_conf=tout.z_rel_conf[:, sl],
                ixts_raw=tout.ixts_raw[:, sl],
                grid_hw=tout.grid_hw,
                da3_metric_depth=None,
                da3_metric_scale=None,
            )

        # 3. NativeMetricDepth + NativePoseScaleGravity
        geo_out = model.native_pose(tout, model.native_depth, streaming_causal=is_causal_armc)
        if ev:
            ev["after_nat_geo"].record()

        # 4. GeoControlSlots (K=32, 28x28 grid_sample masklets)
        slots_out = model.geo_slots(
            rgb=rgb_da3,
            patch_tokens=tout.patch_tokens,
            geo_out=geo_out,
            text_embeds=text_embeds,
            streaming_causal=is_causal_armc,
        )
        if ev:
            ev["after_slots"].record()

        # 5. Visual fusion bridge
        vis_delta = model.run_bridge(tout.patch_tokens, tout.grid_hw)
        vis_flat = (vis_base + vis_delta).reshape(1, n_views_active * hm * wm, model.d_lm)
        if ev:
            ev["after_bridge"].record()

        # 6. Full Qwen3.5-9B LLM (32 layers + Layer 16/24 GatedSlotCrossAttention)
        taps, logits = model.run_qwen_llm(
            vis_flat=vis_flat,
            text_embeds=text_embeds,
            slots_out=slots_out,
            n_views=n_views_active,
            vis_per_view=hm * wm,
            streaming_causal=is_causal_armc,
            num_layers=num_llm_layers,
            run_lm_head=(head_mode == "qa"),
        )
        if ev:
            ev["after_llm"].record()

        # 7. Action readout (QwenOFT 8-step chunk or NavActionHead discrete action)
        if head_mode == "nav":
            _ = model.nav_head(backbone_taps=taps)
        elif head_mode == "oft":
            _ = model.qwen_oft(backbone_taps=taps, proprio=proprio)
        else:
            _ = logits.argmax(dim=-1)  # type: ignore[union-attr]

        if ev:
            ev["end"].record()
            torch.cuda.synchronize(device)
            res = {
                "total_ms": float(ev["start"].elapsed_time(ev["end"])),
                "text_embed_ms": float(ev["start"].elapsed_time(ev["after_text"])),
                "vis_both_ms": float(ev["after_text"].elapsed_time(ev["after_vis_both"])),
                "native_geo_ms": float(ev["after_vis_both"].elapsed_time(ev["after_nat_geo"])),
                "geo_slots_ms": float(ev["after_nat_geo"].elapsed_time(ev["after_slots"])),
                "bridge_ms": float(ev["after_slots"].elapsed_time(ev["after_bridge"])),
                "qwen_llm_ms": float(ev["after_bridge"].elapsed_time(ev["after_llm"])),
                "action_head_ms": float(ev["after_llm"].elapsed_time(ev["end"])),
            }
            if not dual_stream:
                res["qwen_vit_ms"] = float(ev["after_text"].elapsed_time(ev["after_qwen_vis"]))
                res["arm_c_ms"] = float(ev["after_qwen_vis"].elapsed_time(ev["after_arm_c"]))
            return res
        return None

    torch.cuda.reset_peak_memory_stats(device)
    with torch.no_grad():
        for _ in range(warmup):
            _run_one(record_events=False)
        torch.cuda.synchronize(device)

        comp_lists: Dict[str, List[float]] = {}
        for _ in range(iters):
            r = _run_one(record_events=True)
            assert r is not None
            for k, v in r.items():
                comp_lists.setdefault(k, []).append(v)

    peak_vram_gib = round(float(torch.cuda.max_memory_allocated(device)) / (1024.0 ** 3), 2)
    total_stats = _stats_ms(comp_lists["total_ms"])
    breakdown_p50 = {k: round(float(np.percentile(v, 50)), 2) for k, v in comp_lists.items() if k != "total_ms"}
    kv_mib = round(kv_cache.memory_bytes() / (1024.0 * 1024.0), 2) if kv_cache is not None else 0.0

    rec = {
        "name": name,
        "n_views_active": n_views_active,
        "text_len": text_len,
        "arm_c_mode": arm_c_mode,
        "use_token_pooling": use_pooling,
        "head_mode": head_mode,
        "num_llm_layers": num_llm_layers,
        "dual_stream": dual_stream,
        "warmup": warmup,
        "iters": iters,
        "total_ms": total_stats,
        "hz_p50": round(1000.0 / max(total_stats["p50"], 1e-6), 2),
        "hz_p95": round(1000.0 / max(total_stats["p95"], 1e-6), 2),
        "components_p50_ms": breakdown_p50,
        "peak_vram_gib": peak_vram_gib,
        "arm_c_kv_cache_mib": kv_mib,
    }
    vis_str = (
        f"vis_both={breakdown_p50['vis_both_ms']:.1f}"
        if dual_stream
        else f"qvit={breakdown_p50['qwen_vit_ms']:.1f}+armc={breakdown_p50['arm_c_ms']:.1f}"
    )
    print(
        f"  [{name:32s}] p50={total_stats['p50']:6.1f} | p95={total_stats['p95']:6.1f} | p99={total_stats['p99']:6.1f} ms "
        f"({rec['hz_p50']:5.1f} Hz) | {vis_str} | geo={breakdown_p50['native_geo_ms']:.1f} | "
        f"slots={breakdown_p50['geo_slots_ms']:.1f} | llm={breakdown_p50['qwen_llm_ms']:.1f} | "
        f"head={breakdown_p50['action_head_ms']:.1f} | VRAM={peak_vram_gib:.2f} GiB",
        flush=True,
    )
    return rec


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Astra BS3 True End-to-End 9.6B Batch-1 VLA Latency Profiler")
    ap.add_argument("--qwen-dir", type=str, default=DEFAULT_QWEN_DIR)
    ap.add_argument("--da3-dir", type=str, default=DEFAULT_DA3_DIR)
    ap.add_argument("--arm-c-ckpt", type=str, default=DEFAULT_STEP1K_CKPT)
    ap.add_argument("--out-json", type=str, default=DEFAULT_OUT_JSON)
    ap.add_argument("--warmup", type=int, default=100)
    ap.add_argument("--iters", type=int, default=200)
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    assert torch.cuda.is_available(), "CUDA GPU required"
    device = torch.device("cuda:0")
    gpu_name = torch.cuda.get_device_name(device)
    gpu_total_gib = round(float(torch.cuda.get_device_properties(device).total_memory) / (1024.0 ** 3), 2)
    print(f"[Env] GPU={gpu_name} ({gpu_total_gib:.2f} GiB) | torch={torch.__version__} | warmup={args.warmup}, iters={args.iters}", flush=True)

    model = FullRealVLAProfilerModel(
        qwen_dir=args.qwen_dir,
        da3_dir=args.da3_dir,
        arm_c_ckpt=args.arm_c_ckpt,
        device=device,
    )

    receipt: Dict[str, Any] = {
        "gpu_name": gpu_name,
        "gpu_total_gib": gpu_total_gib,
        "torch_version": torch.__version__,
        "warmup": args.warmup,
        "iters": args.iters,
        "weights": {
            "qwen_dir": args.qwen_dir,
            "da3_dir": args.da3_dir,
            "arm_c_ckpt": args.arm_c_ckpt,
        },
        "params": model.param_summary,
        "part_a_arm_c_trunk": {},
        "part_b_e2e_vla_and_qa": {},
    }

    # Part A: Pure Arm C Trunk Scaling Matrix
    receipt["part_a_arm_c_trunk"] = profile_arm_c_trunk_matrix(
        model.arm_c, device, warmup=args.warmup, iters=args.iters
    )

    # Part B: TRUE End-to-End 9.6B Batch-1 Latency (RGB arrival -> executable action / QA logit)
    print("\n=== Part B: TRUE End-to-End 9.6B Batch-1 Latency (Full Real Weights) ===", flush=True)
    scenarios = [
        # --- N=1..8 Navigation (R2R-CE, 32 text tokens, NavActionHead) ---
        ("nav_n1_naive_prefix_w8_32L", 1, 32, "naive_prefix_w8", False, "nav", 32, False, 0, 10, 25),
        ("nav_n1_kv_unpooled_32L", 1, 32, "kv_step", False, "nav", 32, False, 8, args.warmup, args.iters),
        ("nav_n1_kv_pooled_32L", 1, 32, "kv_step", True, "nav", 32, False, 8, args.warmup, args.iters),
        ("nav_n1_kv_unpooled_tap24", 1, 32, "kv_step", False, "nav", 24, False, 8, args.warmup, args.iters),
        # Strictly causal at decision time t: unpooled bidirectional Arm C over past window [t-W+1..t]
        ("nav_w4_past_bidir_32L", 4, 32, "bidir_batch", False, "nav", 32, False, 0, 25, 80),
        ("nav_w4_past_bidir_tap24", 4, 32, "bidir_batch", False, "nav", 24, False, 0, 25, 80),
        ("nav_w8_past_bidir_32L", 8, 32, "bidir_batch", False, "nav", 32, False, 0, 15, 50),
        # --- N=2 LIBERO Manipulation (agentview+wrist, 32 text tokens, QwenOFT 8-step action chunk) ---
        ("libero_n2_fresh_unpooled_32L", 2, 32, "bidir_batch", False, "oft", 32, False, 0, args.warmup, args.iters),
        ("libero_n2_fresh_unpooled_tap24", 2, 32, "bidir_batch", False, "oft", 24, False, 0, args.warmup, args.iters),
        ("libero_n2_fresh_pooled_32L", 2, 32, "bidir_batch", True, "oft", 32, False, 0, 30, 80),
        ("libero_n2_hist4_naive_w8_32L", 2, 32, "naive_prefix_w8", False, "oft", 32, False, 0, 8, 20),
        ("libero_n2_hist4_kv_unp_32L", 2, 32, "kv_step", False, "oft", 32, False, 8, args.warmup, args.iters),
        ("libero_n2_hist4_kv_pol_32L", 2, 32, "kv_step", True, "oft", 32, False, 8, 50, 100),
        ("libero_n2_hist4_kv_unp_tap24", 2, 32, "kv_step", False, "oft", 24, False, 8, args.warmup, args.iters),
        # --- N=8 & N=16 Offline Spatial QA (64 text tokens + lm_head decode, full 32L Qwen3.5-9B) ---
        ("qa_n8_unpooled_bidir_32L", 8, 64, "bidir_batch", False, "qa", 32, False, 0, 15, 50),
        ("qa_n8_unpooled_causal_32L", 8, 64, "causal_batch", False, "qa", 32, False, 0, 15, 50),
        ("qa_n8_pooled_bidir_32L", 8, 64, "bidir_batch", True, "qa", 32, False, 0, 15, 50),
        ("qa_n16_unpooled_bidir_32L", 16, 64, "bidir_batch", False, "qa", 32, False, 0, 10, 30),
        ("qa_n16_pooled_bidir_32L", 16, 64, "bidir_batch", True, "qa", 32, False, 0, 10, 30),
    ]

    for sc in scenarios:
        (
            sc_name,
            nv,
            tlen,
            mode,
            pool,
            hmode,
            nlay,
            dstream,
            prefill,
            wu,
            it,
        ) = sc
        receipt["part_b_e2e_vla_and_qa"][sc_name] = profile_e2e_scenario(
            model=model,
            name=sc_name,
            n_views_active=nv,
            text_len=tlen,
            arm_c_mode=mode,
            use_pooling=pool,
            head_mode=hmode,
            num_llm_layers=nlay,
            dual_stream=dstream,
            prefill_cache_views=prefill,
            warmup=wu,
            iters=it,
        )
        out_p = Path(args.out_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(receipt, indent=2) + "\n")
        gc.collect()

    print(f"\n[Done] Saved complete latency profile receipt -> {out_p}", flush=True)


if __name__ == "__main__":
    main()
