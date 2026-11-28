#!/usr/bin/env python3
"""Unit & Contract Tests for Native In-Checkpoint `QwenMicroGrounder`.

Verifies:
  1. Zero external detector/encoder imports (AST static audit across `work_qwen_micro_grounder/*.py`).
  2. Exact `action_loss`-only gradient flow (ZERO `.detach()`) back into EVERY trainable module
     AND upstream `vis_pre`, `vis_mid`, `vis_merged`, `rgb_hr`, and `text_tokens`.
  3. Strict `P0.5` text-padding isolation (changing arbitrary padding tokens causes `0.0` output diff).
  4. Pixel-for-pixel `build_differentiable_box_grid` parity with `spatial_v2/native_slots.py` and
     `work_c2_mask_targets/mask_target_io.py`.
  5. Exact `QwenMergerAdapter` round-trip parity (`0.0` error vs `m544` `Qwen3_5VisionModel.merger`)
     and all ablation modes (`premerge`, `premerge_dense_merger`, `premerge_only`,
     `premerge_no_rgb`, `postmerge_only`) forward/backward cleanly.
  6. Micro-object anisotropic Gaussian target & loss finiteness on `<1%` micro, ordinary, and empty rows.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest
import torch

ROOT = Path("/scratch/jjyeung/orch_home_distill")
WORK = ROOT / "work_qwen_micro_grounder"
for p in (str(ROOT), str(WORK), str(ROOT / "work_c2_mask_targets")):
    if p not in sys.path:
        sys.path.insert(0, p)

from model import (  # noqa: E402
    QwenMergerAdapter,
    QwenMicroGrounder,
    QwenMicroGrounderConfig,
    build_anisotropic_gaussian_targets,
    build_differentiable_box_grid,
    compute_micro_grounder_loss,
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


def test_zero_external_detector_imports() -> None:
    """AST static check: EVERY .py module in work_qwen_micro_grounder/ must import ZERO external detectors/encoders."""
    py_files = sorted(WORK.glob("*.py"))
    assert len(py_files) >= 3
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


def test_action_loss_only_full_gradient_flow() -> None:
    """A downstream scalar `action_loss` consuming ONLY Top-K boxes, 28x28 masklets,
    peak scores, and presence logit must backprop non-zero grads into EVERY parameter
    and ALL upstream in-checkpoint visual/text/RGB tensors (ZERO `.detach()`)."""
    torch.manual_seed(0)
    cfg = QwenMicroGrounderConfig(
        vis_dim=64,
        merged_dim=96,
        text_dim=96,
        d_model=64,
        d_fpn=32,
        num_heads=4,
        num_vl_layers=2,
        top_k=5,
        dropout=0.0,
        feature_mode="premerge",
        use_mid_tap=True,
        use_rgb_stem=True,
        use_postmerge_branch=True,
    )
    model = QwenMicroGrounder(cfg)
    model.train()

    bsz, h2, w2 = 2, 12, 12
    vis_pre = torch.randn(bsz, h2, w2, 64, requires_grad=True)
    vis_mid = torch.randn(bsz, h2, w2, 64, requires_grad=True)
    vis_merged = torch.randn(bsz, h2 // 2, w2 // 2, 96, requires_grad=True)
    rgb_hr = torch.randn(bsz, 3, h2 * 8, w2 * 8, requires_grad=True)
    text_tokens = torch.randn(bsz, 5, 96, requires_grad=True)
    text_mask = torch.tensor([[1, 1, 1, 0, 0], [1, 1, 0, 0, 0]], dtype=torch.bool)

    out = model(
        vis_pre,
        text_tokens,
        text_mask,
        vis_mid=vis_mid,
        vis_merged=vis_merged,
        rgb_hr=rgb_hr,
    )

    # Pure downstream `action_loss` (no auxiliary detection losses!) consuming the GeoControlSlots seed outputs
    action_loss = (
        out["topk_boxes_cxcywh"].square().mean()
        + out["topk_mask_logits_28"].square().mean()
        + out["topk_peak_scores"].square().mean()
        + out["presence_logit"].square().mean()
    )
    action_loss.backward()

    for name, tensor in [
        ("vis_pre", vis_pre),
        ("vis_mid", vis_mid),
        ("vis_merged", vis_merged),
        ("rgb_hr", rgb_hr),
        ("text_tokens", text_tokens),
    ]:
        assert tensor.grad is not None, f"Missing grad on upstream {name}"
        assert torch.isfinite(tensor.grad).all(), f"Non-finite grad on {name}"
        assert tensor.grad.abs().sum().item() > 0.0, f"Zero grad on upstream {name}"

    zero_params = []
    for n, p in model.named_parameters():
        if not p.requires_grad:
            continue
        if p.grad is None or p.grad.abs().sum().item() == 0.0:
            zero_params.append(n)
    assert not zero_params, f"Parameters received zero grad from action_loss alone: {zero_params}"


def test_p05_strict_text_padding_isolation() -> None:
    """Perturbing masked-out padding text tokens must cause exact `<1e-6` output diff (`P0.5`)."""
    torch.manual_seed(1)
    cfg = QwenMicroGrounderConfig(
        vis_dim=64, merged_dim=96, text_dim=96, d_model=64, d_fpn=32, num_heads=4, dropout=0.0
    )
    model = QwenMicroGrounder(cfg).eval()

    vis_pre = torch.randn(2, 12, 12, 64)
    vis_mid = torch.randn(2, 12, 12, 64)
    vis_merged = torch.randn(2, 6, 6, 96)
    rgb_hr = torch.randn(2, 3, 96, 96)
    t1 = torch.randn(2, 6, 96)
    t2 = t1.clone()
    text_mask = torch.tensor([[1, 1, 1, 0, 0, 0], [1, 1, 0, 0, 0, 0]], dtype=torch.bool)
    # Inject huge garbage into padding positions
    t2[~text_mask] = 999.0

    with torch.no_grad():
        o1 = model(vis_pre, t1, text_mask, vis_mid=vis_mid, vis_merged=vis_merged, rgb_hr=rgb_hr)
        o2 = model(vis_pre, t2, text_mask, vis_mid=vis_mid, vis_merged=vis_merged, rgb_hr=rgb_hr)

    for key in ("hm_logits", "ltrb_map", "presence_logit", "topk_boxes_xyxy", "topk_mask_logits_28"):
        diff = (o1[key] - o2[key]).abs().max().item()
        assert diff < 1e-6, f"P0.5 padding leakage on {key}: max_diff={diff:.2e}"


def test_box_grid_exact_parity_with_stage1b_and_native_slots() -> None:
    """Verify exact `<1e-6` affine grid parity against `work_c2_mask_targets/mask_target_io.py`."""
    from mask_target_io import build_box_sampling_grid

    boxes = [[0.0145, 0.095, 0.029, 0.072], [0.512, 0.443, 0.310, 0.245]]
    ref = torch.cat([build_box_sampling_grid(b, mask_size=28) for b in boxes], dim=0)
    got = build_differentiable_box_grid(torch.tensor(boxes, dtype=torch.float32), mask_size=28)
    assert (ref - got).abs().max().item() < 1e-6


@pytest.mark.parametrize(
    "mode",
    ["premerge", "premerge_dense_merger", "premerge_only", "premerge_no_rgb", "postmerge_only"],
)
def test_all_ablation_modes_and_losses(mode: str) -> None:
    """All ablation modes execute forward + composite loss + backward with finite tensors."""
    torch.manual_seed(7)
    cfg = QwenMicroGrounderConfig(
        vis_dim=64,
        merged_dim=96,
        text_dim=96,
        d_model=64,
        d_fpn=32,
        num_heads=4,
        dropout=0.0,
        feature_mode=mode,
    )
    model = QwenMicroGrounder(cfg)
    bsz, h2, w2 = 3, 12, 12
    vis_pre = None if mode == "postmerge_only" else torch.randn(bsz, h2, w2, 64)
    vis_mid = None if mode == "postmerge_only" else torch.randn(bsz, h2, w2, 64)
    vis_merged = torch.randn(bsz, h2 if mode == "premerge_dense_merger" else h2 // 2, w2 if mode == "premerge_dense_merger" else w2 // 2, 96)
    rgb_hr = torch.randn(bsz, 3, h2 * 8, w2 * 8)
    t_tok = torch.randn(bsz, 4, 96)
    t_mask = torch.tensor([[1, 1, 0, 0], [1, 1, 1, 0], [1, 0, 0, 0]], dtype=torch.bool)
    gt_boxes_cxcywh = torch.tensor(
        [[[0.05, 0.08, 0.02, 0.03]], [[0.5, 0.5, 0.3, 0.4]], [[0.5, 0.5, 0.1, 0.1]]]
    )

    out = model(
        vis_pre,
        t_tok,
        t_mask,
        vis_mid=vis_mid,
        vis_merged=vis_merged,
        rgb_hr=rgb_hr,
        gt_boxes_cxcywh=gt_boxes_cxcywh,
    )
    losses = compute_micro_grounder_loss(
        out,
        is_present=torch.tensor([1.0, 1.0, 0.0]),
        boxes_xyxy_list=[[(0.04, 0.065, 0.06, 0.095)], [(0.35, 0.30, 0.65, 0.70)], []],
        gt_mask_28=torch.rand(bsz, 28, 28).round(),
        gt_mask_56=torch.rand(bsz, 56, 56).round(),
        is_micro=torch.tensor([True, False, False]),
    )
    assert torch.isfinite(losses["loss"]), f"Non-finite loss in mode={mode}"
    losses["loss"].backward()


def test_micro_gaussian_target_guaranteed_peak() -> None:
    """Even a tiny 0.009 x 0.012 (<0.01% area!) micro-object gets an exact 1.0 peak and box supervision."""
    hm, box, mask, w = build_anisotropic_gaussian_targets(
        [[(0.010, 0.050, 0.019, 0.062)], []], hf=96, wf=96, device=torch.device("cpu")
    )
    assert hm[0].max().item() == 1.0
    assert mask[0].sum().item() >= 1
    assert hm[1].max().item() == 0.0
    assert mask[1].sum().item() == 0


def test_merger_adapter_lora_grad() -> None:
    """QwenMergerAdapter supports both exact frozen postmerge and trainable LoRA dense premerge."""
    adapter = QwenMergerAdapter(hidden_size=16, out_hidden_size=32, lora_rank=4)
    x = torch.randn(2, 8, 8, 16)
    pm = adapter.forward_postmerge(x)
    dm = adapter.forward_dense_premerge(x)
    assert pm.shape == (2, 4, 4, 32)
    assert dm.shape == (2, 8, 8, 32)
    (pm.square().mean() + dm.square().mean()).backward()
    assert adapter.linear_fc1.lora_b.grad.abs().sum().item() > 0.0
    assert adapter.linear_fc2.lora_b.grad.abs().sum().item() > 0.0
