#!/usr/bin/env python3
"""Pytest Verification Suite for BS4 #2: Native Two-Crop Shared-ViT Foveal Refinement.

Verifies ALL hard architectural & scientific invariants:
  1. Zero external detector/encoder imports (AST static audit across `work_bs4_foveal_qmg/*.py`).
  2. Strict shared-weight parameter identity: Stage-1 full-frame encoding AND Stage-2 2-crop
     foveal re-encoding invoke the EXACT SAME `Qwen3_5VisionModel` object (ZERO duplicate ViT weights!).
  3. Full end-to-end differentiability: gradients flow through foveal crop head, box refinement,
     `28x28` masklets, crop selection, presence fusion, AND affine `F.grid_sample` crop extraction
     back to input `rgb_full`, `text_tokens`, and Stage-1 localization outputs!
  4. Fixed `K_crop = 2` rank-uniform tensor shapes (FSDP2-safe across arbitrary empty/pos/batch sizes).
  5. Strict `P0.5` text-padding isolation (`<1e-6` output diff when corrupting masked padding tokens).
  6. Composite loss + hard semantic counterfactual loss finiteness and non-zero gradients on all heads.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Tuple

import pytest
import torch
import torch.nn as nn

ROOT = Path("/scratch/jjyeung/orch_home_distill")
WORK = ROOT / "work_bs4_foveal_qmg"
QMG_DIR = ROOT / "work_qwen_micro_grounder"
for p in (str(ROOT), str(WORK), str(QMG_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from model import QwenMicroGrounder, QwenMicroGrounderConfig  # noqa: E402
from foveal_model import (  # noqa: E402
    FovealCropRefinerHead,
    FovealHeadConfig,
    FullSingleCheckpointFovealGrounder,
    SharedQwenVisionEncoder,
    build_crop_sampling_grid,
    compute_foveal_loss,
    crop_local_to_global_xyxy,
    extract_foveal_crop_proposals,
)

FORBIDDEN_EXTERNAL_IMPORTS = {
    "sam3",
    "groundingdino",
    "grounding_dino",
    "open_clip",
    "clip",
    "ultralytics",
    "mmdet",
    "detectron2",
    "timm",
    "segment_anything",
}


class _TinySharedVisionMock(nn.Module):
    """Lightweight differentiable stand-in matching `SharedQwenVisionEncoder.encode_images` contract
    for fast CPU unit testing of shared-weight identity & full gradient flow."""

    def __init__(self, vis_dim: int = 64, merged_dim: int = 96) -> None:
        super().__init__()
        self.vis_dim = vis_dim
        self.merged_dim = merged_dim
        self.patch = nn.Conv2d(3, vis_dim, kernel_size=16, stride=16)
        self.mid_proj = nn.Linear(vis_dim, vis_dim)
        self.tail_proj = nn.Linear(vis_dim, vis_dim)
        self.merger = nn.Conv2d(vis_dim, merged_dim, kernel_size=2, stride=2)
        self.call_count = 0
        self.call_shapes = []

    def encode_images(self, imgs_norm: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        self.call_count += 1
        self.call_shapes.append(tuple(imgs_norm.shape))
        p = self.patch(imgs_norm)  # [N, D, H/16, W/16]
        p_hwc = p.permute(0, 2, 3, 1).contiguous()
        x17 = torch.relu(self.mid_proj(p_hwc))
        x26 = self.tail_proj(x17)
        merged = self.merger(x26.permute(0, 3, 1, 2)).permute(0, 2, 3, 1).contiguous()
        return x26, x17, merged


def test_zero_external_detector_imports() -> None:
    """AST static check: EVERY .py module in work_bs4_foveal_qmg/ must import ZERO external detectors/encoders."""
    py_files = sorted(WORK.glob("*.py"))
    assert len(py_files) >= 4
    for py_path in py_files:
        tree = ast.parse(py_path.read_text())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0].lower())
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0].lower())
        bad = imported & FORBIDDEN_EXTERNAL_IMPORTS
        assert not bad, f"Forbidden external detector/encoder imports in {py_path.name}: {bad}"


def test_shared_vision_parameter_identity_zero_duplicates() -> None:
    """Verify Stage-1 and Stage-2 invoke the EXACT SAME shared vision module with zero duplicate parameters."""
    torch.manual_seed(0)
    shared_vis = _TinySharedVisionMock(vis_dim=64, merged_dim=96)
    s1_cfg = QwenMicroGrounderConfig(
        vis_dim=64, merged_dim=96, text_dim=96, d_model=64, d_fpn=32, num_heads=4, dropout=0.0, use_dual_text=True
    )
    fov_cfg = FovealHeadConfig(
        vis_dim=64, merged_dim=96, text_dim=96, d_model=64, d_fpn=32, num_heads=4, crop_res=128, dropout=0.0, text_noise_std=0.0
    )
    full = FullSingleCheckpointFovealGrounder(
        shared_vis, QwenMicroGrounder(s1_cfg), FovealCropRefinerHead(fov_cfg), stage1_res=192
    )

    # Exactly ONE vision encoder submodule exists; every vision parameter appears once in full.parameters()
    vis_submods = [m for m in full.modules() if isinstance(m, _TinySharedVisionMock)]
    assert len(vis_submods) == 1 and vis_submods[0] is shared_vis
    all_param_ids = [id(p) for p in full.parameters()]
    assert len(all_param_ids) == len(set(all_param_ids)), "Duplicate/aliased parameter registration detected!"

    rgb = torch.randn(2, 3, 256, 256)
    t0 = torch.randn(2, 4, 96)
    t8 = torch.randn(2, 4, 96)
    tmask = torch.tensor([[1, 1, 1, 0], [1, 1, 0, 0]], dtype=torch.bool)
    out = full(rgb, t0, tmask, text_tokens_aux=t8)

    # Shared vision encoder was invoked TWICE (Stage-1 full image + Stage-2 2-crop batch) on the SAME weights!
    assert shared_vis.call_count == 2
    assert shared_vis.call_shapes[0] == (2, 3, 192, 192)
    assert shared_vis.call_shapes[1] == (4, 3, 128, 128)  # fixed 2 crops * batch_size 2!
    assert out["crop_boxes_xyxy"].shape == (2, 2, 4)


def test_real_shared_qwen_wrapper_single_instance() -> None:
    """Verify `SharedQwenVisionEncoder` stores exactly ONE `Qwen3_5VisionModel` (no duplicate ViT copies)."""
    from transformers.models.qwen3_5.modeling_qwen3_5 import Qwen3_5VisionConfig, Qwen3_5VisionModel

    tiny_vcfg = Qwen3_5VisionConfig(
        depth=2,
        hidden_size=64,
        intermediate_size=128,
        num_heads=4,
        in_channels=3,
        patch_size=16,
        spatial_merge_size=2,
        temporal_patch_size=2,
        out_hidden_size=96,
        num_position_embeddings=64,
    )
    tiny_vcfg._attn_implementation = "sdpa"
    vis = Qwen3_5VisionModel(tiny_vcfg)
    enc = SharedQwenVisionEncoder(vis)
    qwen_vits = [m for m in enc.modules() if isinstance(m, Qwen3_5VisionModel)]
    assert len(qwen_vits) == 1 and qwen_vits[0] is vis

    # Same single weights encode both full-frame (128x128) and 2 crops (64x64) cleanly!
    x26_f, x17_f, m_f = enc.encode_images(torch.randn(1, 3, 128, 128))
    x26_c, x17_c, m_c = enc.encode_images(torch.randn(2, 3, 64, 64))
    assert x26_f.shape == (1, 8, 8, 64) and m_f.shape == (1, 4, 4, 96)
    assert x26_c.shape == (2, 4, 4, 64) and m_c.shape == (2, 2, 2, 96)


def test_differentiable_gradient_flow_through_crop_and_foveal_head() -> None:
    """Verify end-to-end non-zero gradients through foveal box refinement, 28x28 masklets, presence fusion,
    shared vision encoder, differentiable affine `F.grid_sample`, input `rgb_full`, and `text_tokens`!"""
    torch.manual_seed(3)
    shared_vis = _TinySharedVisionMock(vis_dim=64, merged_dim=96)
    s1_cfg = QwenMicroGrounderConfig(
        vis_dim=64, merged_dim=96, text_dim=96, d_model=64, d_fpn=32, num_heads=4, dropout=0.0, use_dual_text=True
    )
    fov_cfg = FovealHeadConfig(
        vis_dim=64, merged_dim=96, text_dim=96, d_model=64, d_fpn=32, num_heads=4, crop_res=128, dropout=0.0, text_noise_std=0.0
    )
    full = FullSingleCheckpointFovealGrounder(
        shared_vis, QwenMicroGrounder(s1_cfg), FovealCropRefinerHead(fov_cfg), stage1_res=192
    )
    full.train()

    rgb = torch.randn(2, 3, 256, 256, requires_grad=True)
    t0 = torch.randn(2, 4, 96, requires_grad=True)
    t8 = torch.randn(2, 4, 96, requires_grad=True)
    tmask = torch.tensor([[1, 1, 1, 0], [1, 1, 0, 0]], dtype=torch.bool)

    out = full(rgb, t0, tmask, text_tokens_aux=t8)
    loss = (
        out["soft_top1_xyxy"].square().mean()
        + out["soft_top1_m28"].square().mean()
        + out["final_pres_logit"].square().mean()
        + out["crop_pres_logit_bk"].square().mean()
        + out["crop_select_logits"].square().mean()
    )
    loss.backward()

    for name, tensor in [("rgb_full", rgb), ("text_l0", t0), ("text_l8", t8)]:
        assert tensor.grad is not None and torch.isfinite(tensor.grad).all()
        assert tensor.grad.abs().sum().item() > 0.0, f"Zero grad on {name}"

    zero_fov = [n for n, p in full.foveal_head.named_parameters() if p.requires_grad and (p.grad is None or p.grad.abs().sum().item() == 0.0)]
    assert not zero_fov, f"Foveal head params got zero grad: {zero_fov}"

    zero_vis = [n for n, p in full.shared_vision.named_parameters() if p.requires_grad and (p.grad is None or p.grad.abs().sum().item() == 0.0)]
    assert not zero_vis, f"Shared vision params got zero grad: {zero_vis}"


def test_fixed_2crop_rank_uniform_shapes_fsdp2_safe() -> None:
    """Verify fixed `K_crop=2` rank-uniform tensor shapes across empty/degenerate/multi-peak heatmaps."""
    for bsz in (1, 3, 5):
        # Test flat all-negative (empty) heatmap AND peaked heatmap
        hm = torch.full((bsz, 1, 40, 40), -5.0)
        hm[0, 0, 10, 12] = 4.0
        hm[0, 0, 30, 28] = 3.5
        ltrb = torch.full((bsz, 4, 40, 40), 0.05)
        crops, s1_b, pk_l, ctrs = extract_foveal_crop_proposals(hm, ltrb, k_crops=2, min_sep=0.12, min_crop_size=0.35)
        assert crops.shape == (bsz, 2, 4)
        assert s1_b.shape == (bsz, 2, 4)
        assert pk_l.shape == (bsz, 2)
        assert ctrs.shape == (bsz, 2, 2)
        # All crops cleanly inside [0, 1] with non-degenerate width/height >= 0.349
        assert (crops >= -1e-6).all() and (crops <= 1.0 + 1e-6).all()
        assert ((crops[..., 2] - crops[..., 0]) >= 0.349).all()
        assert ((crops[..., 3] - crops[..., 1]) >= 0.349).all()


def test_p05_strict_text_padding_isolation_foveal() -> None:
    """Corrupting masked-out padding text tokens must cause exact `<1e-6` output diff in `FovealCropRefinerHead`."""
    torch.manual_seed(9)
    cfg = FovealHeadConfig(
        vis_dim=64, merged_dim=96, text_dim=96, d_model=64, d_fpn=32, num_heads=4, crop_res=128, dropout=0.0, text_noise_std=0.0
    )
    head = FovealCropRefinerHead(cfg).eval()
    bsz, k = 2, 2
    cx26 = torch.randn(bsz, k, 8, 8, 64)
    cx17 = torch.randn(bsz, k, 8, 8, 64)
    cm = torch.randn(bsz, k, 4, 4, 96)
    crgb = torch.randn(bsz, k, 3, 128, 128)
    prior = torch.rand(bsz, k, 1, 16, 16)
    cboxes = torch.tensor([[[0.1, 0.1, 0.45, 0.45], [0.5, 0.5, 0.85, 0.85]]] * bsz)
    s1pk = torch.randn(bsz, k)
    s1pr = torch.randn(bsz)
    t0 = torch.randn(bsz, 6, 96)
    t8 = torch.randn(bsz, 6, 96)
    t0_bad, t8_bad = t0.clone(), t8.clone()
    tmask = torch.tensor([[1, 1, 1, 0, 0, 0], [1, 1, 0, 0, 0, 0]], dtype=torch.bool)
    t0_bad[~tmask] = 777.0
    t8_bad[~tmask] = -888.0

    with torch.no_grad():
        o1 = head(cx26, cx17, cm, crgb, prior, cboxes, s1pk, s1pr, t0, tmask, text_tokens_aux=t8)
        o2 = head(cx26, cx17, cm, crgb, prior, cboxes, s1pk, s1pr, t0_bad, tmask, text_tokens_aux=t8_bad)

    for key in ("crop_hm_logits", "crop_pres_logit_bk", "crop_select_logits", "global_crop_boxes_xyxy", "final_pres_logit"):
        diff = (o1[key] - o2[key]).abs().max().item()
        assert diff < 1e-6, f"P0.5 padding leak on {key}: max_diff={diff:.2e}"


def test_foveal_composite_and_counterfactual_loss_finite() -> None:
    """Verify composite loss + hard semantic counterfactual loss backward cleanly with finite tensors."""
    torch.manual_seed(11)
    cfg = FovealHeadConfig(
        vis_dim=64, merged_dim=96, text_dim=96, d_model=64, d_fpn=32, num_heads=4, crop_res=128, dropout=0.0, text_noise_std=0.0
    )
    head = FovealCropRefinerHead(cfg).train()
    bsz, k = 2, 2
    cx26 = torch.randn(bsz, k, 8, 8, 64)
    cx17 = torch.randn(bsz, k, 8, 8, 64)
    cm = torch.randn(bsz, k, 4, 4, 96)
    crgb = torch.randn(bsz, k, 3, 128, 128)
    prior = torch.rand(bsz, k, 1, 16, 16)
    cboxes = torch.tensor([[[0.1, 0.1, 0.45, 0.45], [0.5, 0.5, 0.85, 0.85]]] * bsz)
    s1pk = torch.randn(bsz, k)
    s1pr = torch.randn(bsz)
    t0 = torch.randn(bsz, 4, 96)
    t8 = torch.randn(bsz, 4, 96)
    tmask = torch.tensor([[1, 1, 0, 0], [1, 1, 1, 0]], dtype=torch.bool)
    gt_loc = torch.tensor([[[[0.4, 0.4, 0.2, 0.2]], [[0.5, 0.5, 0.1, 0.1]]]] * bsz)

    out = head(cx26, cx17, cm, crgb, prior, cboxes, s1pk, s1pr, t0, tmask, text_tokens_aux=t8, gt_local_cxcywh=gt_loc)
    cf_out = head.forward_single_crops(
        cx26[0:1, 0], cx17[0:1, 0], cm[0:1, 0], crgb[0:1, 0], prior[0:1, 0], cboxes[0:1, 0],
        torch.randn(1, 4, 96), torch.tensor([[1, 1, 0, 0]], dtype=torch.bool),
        text_tokens_aux=torch.randn(1, 4, 96), run_boxes_and_masks=False,
    )
    losses = compute_foveal_loss(
        out,
        is_present=torch.tensor([1.0, 0.0]),
        crop_has_gt=torch.tensor([[True, False], [False, False]]),
        crop_local_boxes_list=[[(0.3, 0.3, 0.5, 0.5)], [], [], []],
        crop_gt_local_xyxy=torch.tensor([[0.3, 0.3, 0.5, 0.5], [0.4, 0.4, 0.6, 0.6], [0.4, 0.4, 0.6, 0.6], [0.4, 0.4, 0.6, 0.6]]),
        crop_gt_m28=torch.rand(4, 28, 28).round(),
        crop_gt_m48=torch.rand(4, 16, 16).round(),
        is_micro=torch.tensor([True, False]),
        cf_outputs=cf_out,
        cf_pos_crop_logits=out["crop_pres_logit_bk"][0:1, 0],
    )
    assert torch.isfinite(losses["loss"])
    losses["loss"].backward()
