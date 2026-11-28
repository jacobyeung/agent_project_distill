#!/usr/bin/env python3
"""Profile End-to-End Single-Checkpoint Latency & VRAM on `trinity-2-28` GPU 7:
  1. Real `m544_full_weights` `Qwen3_5VisionModel` (at 384, 640, 768)
  2. Real `m544_full_weights` `embed_tokens` (L0)
  3. Native `QwenMicroGrounder` (head-only AND combined single-pass total!)
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
from safetensors import safe_open
from transformers.models.qwen3_5.modeling_qwen3_5 import (
    Qwen3_5VisionConfig,
    Qwen3_5VisionModel,
    get_vision_bilinear_indices_and_weights,
    get_vision_cu_seqlens,
    get_vision_position_ids,
)

ROOT = Path("/scratch/jjyeung/orch_home_distill")
WORK = ROOT / "work_qwen_micro_grounder"
QWEN_DIR = ROOT / "work_vla_where_cache" / "m544_full_weights"
sys.path.insert(0, str(WORK))

from model import QwenMicroGrounder, QwenMicroGrounderConfig  # noqa: E402


@torch.no_grad()
def main() -> None:
    device = torch.device("cuda")
    cfg_dict = json.load(open(QWEN_DIR / "config.json"))
    vcfg = Qwen3_5VisionConfig(**cfg_dict["vision_config"])
    vis = Qwen3_5VisionModel(vcfg).to(device=device, dtype=torch.bfloat16).eval()
    sd = {}
    with safe_open(str(QWEN_DIR / "model-00005-of-00005.safetensors"), framework="pt", device="cpu") as f:
        for k in f.keys():
            if k.startswith("model.visual."):
                sd[k[len("model.visual.") :]] = f.get_tensor(k)
    vis.load_state_dict(sd, strict=True)

    results = {}
    for res in (384, 640, 768):
        h2 = w2 = res // 16
        hm = wm = h2 // 2

        gcfg = QwenMicroGrounderConfig(feature_mode="premerge", use_mid_tap=True, use_rgb_stem=True, use_roi_refine=True)
        head = QwenMicroGrounder(gcfg).to(device=device, dtype=torch.bfloat16).eval()

        # Pre-allocate batch=1 inputs
        xb = torch.randn(hm * wm * 4, 3 * 2 * 16 * 16, device=device, dtype=torch.bfloat16)
        grid = torch.tensor([[1, h2, w2]], device=device, dtype=torch.long)
        rgb_hr = torch.randn(1, 3, h2 * 8, w2 * 8, device=device, dtype=torch.bfloat16)
        t_tok = torch.randn(1, 4, 4096, device=device, dtype=torch.bfloat16)
        t_mask = torch.ones(1, 4, device=device, dtype=torch.bool)

        bi, bw = get_vision_bilinear_indices_and_weights(
            grid, num_grid_per_side=vis.num_grid_per_side, spatial_merge_size=2, kwargs={}
        )
        pids = get_vision_position_ids(grid, vis.spatial_merge_size, kwargs={})
        cu = get_vision_cu_seqlens(grid, kwargs={})
        pe = (vis.pos_embed(bi) * bw[:, :, None]).sum(0).to(torch.bfloat16)
        rpe = vis.rotary_pos_emb(pids).reshape(pe.size(0), -1)
        emb = torch.cat((rpe, rpe), dim=-1)
        pos_emb = (emb.cos().to(torch.bfloat16), emb.sin().to(torch.bfloat16))

        def run_vit():
            hs = vis.patch_embed(xb) + pe
            x17 = None
            for i, blk in enumerate(vis.blocks):
                hs = blk(hs, cu_seqlens=cu, position_embeddings=pos_emb)
                if i == 17:
                    x17 = hs.view(1, hm, wm, 2, 2, 1152).permute(0, 1, 3, 2, 4, 5).contiguous().view(1, h2, w2, 1152)
            x26n_raw = vis.merger.norm(hs)
            x26n = x26n_raw.view(1, hm, wm, 2, 2, 1152).permute(0, 1, 3, 2, 4, 5).contiguous().view(1, h2, w2, 1152)
            merged = vis.merger.linear_fc2(vis.merger.act_fn(vis.merger.linear_fc1(x26n_raw.view(-1, 4608)))).view(1, hm, wm, 4096)
            return x26n, x17, merged

        # Warmup
        for _ in range(10):
            x26n, x17, merged = run_vit()
            _ = head(x26n, t_tok, t_mask, vis_mid=x17, vis_merged=merged, rgb_hr=rgb_hr)
        torch.cuda.synchronize()

        # 1. ViT only
        t_vit = []
        for _ in range(50):
            t0 = time.perf_counter()
            x26n, x17, merged = run_vit()
            torch.cuda.synchronize()
            t_vit.append((time.perf_counter() - t0) * 1000.0)

        # 2. Head only (incremental overhead when ViT already runs inside Spatial-V2!)
        torch.cuda.reset_peak_memory_stats()
        base_vram = torch.cuda.memory_allocated() / 1024**2
        t_head = []
        for _ in range(100):
            t0 = time.perf_counter()
            _ = head(x26n, t_tok, t_mask, vis_mid=x17, vis_merged=merged, rgb_hr=rgb_hr)
            torch.cuda.synchronize()
            t_head.append((time.perf_counter() - t0) * 1000.0)
        head_peak = torch.cuda.max_memory_allocated() / 1024**2

        # 3. Combined ViT + Head end-to-end
        torch.cuda.reset_peak_memory_stats()
        t_e2e = []
        for _ in range(50):
            t0 = time.perf_counter()
            x26n, x17, merged = run_vit()
            _ = head(x26n, t_tok, t_mask, vis_mid=x17, vis_merged=merged, rgb_hr=rgb_hr)
            torch.cuda.synchronize()
            t_e2e.append((time.perf_counter() - t0) * 1000.0)
        e2e_peak = torch.cuda.max_memory_allocated() / 1024**2

        results[str(res)] = {
            "res": res,
            "premerge_grid": f"{h2}x{w2}",
            "postmerge_grid": f"{hm}x{wm}",
            "head_params": int(sum(p.numel() for p in head.parameters())),
            "vit_mean_ms": float(np.mean(t_vit)),
            "vit_p95_ms": float(np.percentile(t_vit, 95)),
            "head_mean_ms": float(np.mean(t_head)),
            "head_p95_ms": float(np.percentile(t_head, 95)),
            "e2e_mean_ms": float(np.mean(t_e2e)),
            "e2e_p95_ms": float(np.percentile(t_e2e, 95)),
            "head_delta_vram_mib": float(max(0.0, head_peak - base_vram)),
            "e2e_total_vram_mib": float(e2e_peak),
        }
        r = results[str(res)]
        print(
            f"[PROFILE res={res}] pre={h2}x{w2} | ViT={r['vit_mean_ms']:.2f}ms | "
            f"Head={r['head_mean_ms']:.2f}ms (p95={r['head_p95_ms']:.2f}ms) | "
            f"E2E={r['e2e_mean_ms']:.2f}ms (p95={r['e2e_p95_ms']:.2f}ms) | "
            f"head_delta_vram={r['head_delta_vram_mib']:.1f}MiB | e2e_vram={r['e2e_total_vram_mib']:.0f}MiB",
            flush=True,
        )
        del head
        torch.cuda.empty_cache()

    out_path = WORK / "e2e_profile_receipt.json"
    out_path.write_text(json.dumps(results, indent=2))
    print(f"[DONE] Saved -> {out_path}", flush=True)


if __name__ == "__main__":
    main()
