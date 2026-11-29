#!/usr/bin/env python3
"""Exact Batch-1 GPU Latency & Delta VRAM Profiling for BS4 #2 on RTX 6000 Ada (GPU 4).

Measures:
  1. Stage-1 Full-Frame (`640x640` shared `m544` `Qwen3_5VisionModel` + `QwenMicroGrounder`)
  2. Stage-2 2-Crop Shared-ViT Pass (`2 x 384x384` differentiable RGB `grid_sample` -> EXACT SAME `Qwen3_5VisionModel`)
  3. Stage-2 Foveal Refinement Head (`FovealCropRefinerHead`)
  4. Combined End-to-End Batch-1 Latency & Peak Delta VRAM (explicitly separating single-pass vs 2-crop foveal overhead!).
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

ROOT = Path("/scratch/jjyeung/orch_home_distill")
QMG_DIR = ROOT / "work_qwen_micro_grounder"
QWEN_DIR = ROOT / "work_vla_where_cache" / "m544_full_weights"
OUT_DIR = ROOT / "work_bs4_foveal_qmg"
for p in (str(ROOT), str(QMG_DIR), str(OUT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from model import QwenMicroGrounder, QwenMicroGrounderConfig  # noqa: E402
from foveal_model import (  # noqa: E402
    FovealCropRefinerHead,
    FovealHeadConfig,
    FullSingleCheckpointFovealGrounder,
    SharedQwenVisionEncoder,
    build_crop_sampling_grid,
    extract_foveal_crop_proposals,
)


@torch.no_grad()
def main() -> None:
    device = torch.device("cuda")
    shared_vis = SharedQwenVisionEncoder.from_m544(
        QWEN_DIR,
        device=device,
        dtype=torch.bfloat16,
        ab_ckpt_path=QMG_DIR / "runs" / "ab_640_premerge_lora_last2" / "best_ckpt.pt",
        lora_rank=16,
    )
    s1_cfg = QwenMicroGrounderConfig(
        feature_mode="premerge", use_mid_tap=True, use_rgb_stem=True, use_roi_refine=True, use_dual_text=True
    )
    s1_head = QwenMicroGrounder(s1_cfg).to(device=device, dtype=torch.bfloat16).eval()
    fov_head = FovealCropRefinerHead(FovealHeadConfig()).to(device=device, dtype=torch.bfloat16).eval()

    full_model = FullSingleCheckpointFovealGrounder(shared_vis, s1_head, fov_head, stage1_res=640).eval()

    # Verify parameter identity (ZERO duplicate ViT weights)
    qwen_param_count = sum(p.numel() for p in shared_vis.parameters())
    s1_param_count = sum(p.numel() for p in s1_head.parameters())
    fov_param_count = sum(p.numel() for p in fov_head.parameters())
    total_unique_params = sum(p.numel() for p in full_model.parameters())
    assert total_unique_params == qwen_param_count + s1_param_count + fov_param_count

    rgb_full = torch.randn(1, 3, 480, 640, device=device, dtype=torch.bfloat16)
    t_l0 = torch.randn(1, 4, 4096, device=device, dtype=torch.bfloat16)
    t_l8 = torch.randn(1, 4, 4096, device=device, dtype=torch.bfloat16)
    t_mask = torch.ones(1, 4, device=device, dtype=torch.bool)

    def run_stage1():
        rgb_s1 = F.interpolate(rgb_full, size=(640, 640), mode="bilinear", align_corners=False)
        x26, x17, merged = shared_vis.encode_images(rgb_s1)
        rgb_hr = F.interpolate(rgb_full, size=(320, 320), mode="bilinear", align_corners=False)
        s1_out = s1_head(x26, t_l0, t_mask, vis_mid=x17, vis_merged=merged, rgb_hr=rgb_hr, text_tokens_aux=t_l8)
        return s1_out

    def run_stage2_vit_only(crop_boxes):
        flat_c = crop_boxes.reshape(2, 4)
        grids = build_crop_sampling_grid(flat_c, out_size=384)
        rgb_rep = rgb_full.expand(2, -1, -1, -1)
        c_rgb = F.grid_sample(rgb_rep.float(), grids.float(), mode="bilinear", padding_mode="border", align_corners=False).to(torch.bfloat16)
        c_x26, c_x17, c_merged = shared_vis.encode_images(c_rgb)
        return c_x26, c_x17, c_merged, c_rgb

    # Warmup
    with torch.amp.autocast("cuda", dtype=torch.bfloat16):
        for _ in range(10):
            _ = full_model(rgb_full, t_l0, t_mask, text_tokens_aux=t_l8)
        torch.cuda.synchronize()

        s1_out = run_stage1()
        crop_boxes, _, s1_pk, _ = extract_foveal_crop_proposals(s1_out["hm_logits"], s1_out["ltrb_map"], k_crops=2)
        c_x26, c_x17, c_merged, c_rgb = run_stage2_vit_only(crop_boxes)
        s1_hm_prior = torch.rand(1, 2, 1, 48, 48, device=device, dtype=torch.bfloat16)
        torch.cuda.synchronize()

        def bench(fn, iters=60):
            times = []
            torch.cuda.reset_peak_memory_stats()
            base = torch.cuda.memory_allocated() / 1024**2
            for _ in range(iters):
                t0 = time.perf_counter()
                _ = fn()
                torch.cuda.synchronize()
                times.append((time.perf_counter() - t0) * 1000.0)
            peak = torch.cuda.max_memory_allocated() / 1024**2
            arr = np.array(times)
            return {
                "mean_ms": float(arr.mean()),
                "p50_ms": float(np.percentile(arr, 50)),
                "p95_ms": float(np.percentile(arr, 95)),
                "base_vram_mib": float(base),
                "peak_vram_mib": float(peak),
                "delta_vram_mib": float(max(0.0, peak - base)),
            }

        p_s1 = bench(run_stage1, iters=60)
        p_s2_vit = bench(lambda: run_stage2_vit_only(crop_boxes), iters=60)
        p_s2_head = bench(
            lambda: fov_head(
                c_x26.view(1, 2, 24, 24, 1152),
                c_x17.view(1, 2, 24, 24, 1152),
                c_merged.view(1, 2, 12, 12, 4096),
                c_rgb.view(1, 2, 3, 384, 384),
                s1_hm_prior,
                crop_boxes,
                s1_pk,
                s1_out["presence_logit"],
                t_l0,
                t_mask,
                text_tokens_aux=t_l8,
            ),
            iters=100,
        )
        p_full = bench(lambda: full_model(rgb_full, t_l0, t_mask, text_tokens_aux=t_l8), iters=60)

    report = {
        "gpu": torch.cuda.get_device_name(0),
        "params": {
            "shared_qwen_vision_params": int(qwen_param_count),
            "stage1_head_params": int(s1_param_count),
            "stage2_foveal_head_params": int(fov_param_count),
            "total_unique_params": int(total_unique_params),
            "duplicate_vit_params": 0,
        },
        "stage1_full_640": p_s1,
        "stage2_2crop_384_shared_vit": p_s2_vit,
        "stage2_foveal_head_only": p_s2_head,
        "full_e2e_stage1_plus_stage2": p_full,
        "incremental_stage2_ms": float(p_full["mean_ms"] - p_s1["mean_ms"]),
        "incremental_stage2_peak_vram_mib": float(max(0.0, p_full["peak_vram_mib"] - p_s1["peak_vram_mib"])),
    }
    out_p = OUT_DIR / "profile_foveal_receipt.json"
    out_p.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    main()
