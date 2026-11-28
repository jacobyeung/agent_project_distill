"""Astra BS3 Fast-Causal 2x2 Pooled + Sparse-View (2v / 4v / 8v / 1v+cache) Distillation Probe.

Controlled K1 distillation probe (0 leaks verified by `RoomExclusionGuard`):
  - Teacher: Frozen full-resolution (`20x20`, `401` tok/view) 16-view `Arm C Step-1k`
    (`da3` + `kt6_s1a_arm_c_v1/ckpt_step_001000.pt` + `da3_metric` reference scale).
  - Student: `CausalArmCTrunk(use_token_pooling=True)` (`101` tok/view in `blocks[13..39]`,
    preserving full-res `20x20` local skips via `HighResSkipUnpooler`) with mergeable rank-16
    LoRA on `blocks[13..35]`, live tail `blocks[36..39]`, `norm`, `cam_dec`, matched Stage-1A
    heads (`ArmCGeoPoseHead`, `ArmCGeoDepthHead`), AND deployable native heads
    (`NativeMetricDepthHead`, `NativePoseScaleGravityHead`, ZERO `da3_metric` ViT!).
  - Evaluates exact matched observable subsets on `K1-heldout` (`n=53`):
      * `16v` full-res bidirectional teacher (`Arm C Step-1k`)
      * `8v` (`[0,2,4,6,8,10,12,14]`): unpooled bidir vs unpooled causal vs pooled causal (Step-0 & Distilled)
        AND `1v+cache` streaming (`max_cache_views=8`)
      * `4v` (`[0,4,8,12]`): unpooled causal vs pooled causal (Step-0 & Distilled)
      * `2v` (`[0,4]`): unpooled vs pooled (Step-0 & Distilled; both synchronized bidir & causal)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.data import DataLoader

from spatial_v2.arm_c_loader import DEFAULT_DA3_DIR
from spatial_v2.config import NativeDepthConfig
from spatial_v2.data_k1_local import (
    DEFAULT_EXCL_DIR,
    DEFAULT_FRAMES_ROOT,
    DEFAULT_MANIFEST_PATH,
    LocalK1CaptureDataset,
    collate_k1_batch,
)
from spatial_v2.eval_stage1a import _aggregate_metrics, compute_clip_geometry_metrics
from spatial_v2.geo_heads import so3_log
from spatial_v2.losses import DecoupledDepthLoss
from spatial_v2.native_depth import NativeMetricDepthHead, NativePoseScaleGravityHead
from spatial_v2.stage1a_arm_c import ArmCGeoDepthHead, ArmCGeoPoseHead

from work_bs3_fast_causal.causal_arm_c import CausalArmCTrunk, build_arm_c_trunk_safe

DEFAULT_STEP1K_CKPT = (
    "/scratch/jjyeung/orch_home_distill/spatial_v2/runs/kt6_s1a_arm_c_v1/ckpt_step_001000.pt"
)
DEFAULT_OUT_DIR = "/scratch/jjyeung/orch_home_distill/work_bs3_fast_causal/distill_out"

# Nested deterministic observable view subsets across 16-frame K1 clips:
# 2v subset of 4v subset of 8v subset of 16v
EVAL_VIEW_SUBSETS: Dict[str, List[int]] = {
    "2v": [0, 4],
    "4v": [0, 4, 8, 12],
    "8v": [0, 2, 4, 6, 8, 10, 12, 14],
    "16v": list(range(16)),
}


def compute_split_sha256(train_ids: Sequence[str], val_ids: Sequence[str]) -> str:
    h = hashlib.sha256()
    h.update(("TRAIN:" + ",".join(sorted(train_ids)) + "|VAL:" + ",".join(sorted(val_ids))).encode())
    return h.hexdigest()


def verify_zero_leakage(
    train_ds: LocalK1CaptureDataset,
    val_ds: LocalK1CaptureDataset,
    excl_dir: str = DEFAULT_EXCL_DIR,
) -> str:
    from spatial_v2.data_k1_local import RoomExclusionGuard

    guard = RoomExclusionGuard(excl_dir)
    guard.assert_clean_split(train_ds.records, val_ds.records)
    train_ids = [str(r.canonical) for r in train_ds.records]
    val_ids = [str(r.canonical) for r in val_ds.records]
    if len(val_ds) != 53:
        raise RuntimeError(f"Expected 53 K1-heldout captures, got {len(val_ds)}")
    return compute_split_sha256(train_ids, val_ids)


def _slice_batch_views(batch: Dict[str, object], idxs: Sequence[int], device: torch.device) -> Dict[str, torch.Tensor]:
    idx_t = torch.tensor(list(idxs), dtype=torch.long)
    out: Dict[str, torch.Tensor] = {}
    for k in (
        "rgb_da3",
        "rot_gt",
        "trans_gt",
        "depth_gt",
        "depth_valid",
        "gravity_gt",
        "log_fx_w_gt",
        "log_fy_h_gt",
        "view_mask",
    ):
        v = batch[k]
        assert torch.is_tensor(v)
        out[k] = v[:, idx_t].to(device, non_blocking=True)
    out["metric_scale_locked"] = batch["metric_scale_locked"].to(device, non_blocking=True)  # type: ignore[union-attr]
    return out


def _pairwise_pose_loss(
    rot_pred: torch.Tensor,
    trans_pred: torch.Tensor,
    rot_tgt: torch.Tensor,
    trans_tgt: torch.Tensor,
    min_baseline: float = 0.05,
) -> torch.Tensor:
    """Pairwise relative SO(3) geodesic + unit-translation-direction loss."""
    bsz, n_v = rot_pred.shape[:2]
    if n_v < 2:
        return rot_pred.new_zeros(())
    idx_i, idx_j = torch.triu_indices(n_v, n_v, offset=1, device=rot_pred.device)
    r_ij_p = rot_pred[:, idx_j] @ rot_pred[:, idx_i].transpose(-1, -2)
    r_ij_g = rot_tgt[:, idx_j] @ rot_tgt[:, idx_i].transpose(-1, -2)
    w_err = so3_log(r_ij_g.transpose(-1, -2) @ r_ij_p)
    l_rot = w_err.norm(dim=-1).mean()

    t_ij_p = trans_pred[:, idx_j] - (r_ij_p @ trans_pred[:, idx_i].unsqueeze(-1)).squeeze(-1)
    t_ij_g = trans_tgt[:, idx_j] - (r_ij_g @ trans_tgt[:, idx_i].unsqueeze(-1)).squeeze(-1)
    g_norm = t_ij_g.norm(dim=-1)
    valid = g_norm > min_baseline
    if valid.any():
        u_g = t_ij_g[valid] / g_norm[valid].unsqueeze(-1)
        u_p = t_ij_p[valid] / t_ij_p[valid].norm(dim=-1).clamp_min(1e-5).unsqueeze(-1)
        l_trans = (1.0 - (u_g * u_p).sum(dim=-1).clamp(-1.0, 1.0)).mean()
    else:
        l_trans = rot_pred.new_zeros(())
    return l_rot + 0.5 * l_trans


def _si_log_depth_loss(pred: torch.Tensor, tgt: torch.Tensor, valid: Optional[torch.Tensor] = None) -> torch.Tensor:
    lp = torch.log(pred.float().clamp(min=1e-4, max=1e3))
    lt = torch.log(tgt.float().clamp(min=1e-4, max=1e3))
    diff = lp - lt
    if valid is not None:
        m = valid.float()
        denom = m.sum(dim=(-2, -1), keepdim=True).clamp_min(1.0)
        mean_d = (diff * m).sum(dim=(-2, -1), keepdim=True) / denom
        si = ((diff - mean_d).abs() * m).sum() / m.sum().clamp_min(1.0)
        l1 = (diff.abs() * m).sum() / m.sum().clamp_min(1.0)
    else:
        mean_d = diff.mean(dim=(-2, -1), keepdim=True)
        si = (diff - mean_d).abs().mean()
        l1 = diff.abs().mean()
    return si + 0.25 * l1


def _feature_distill_loss(
    stu_patch: torch.Tensor,
    tea_patch: torch.Tensor,
    stu_cam: torch.Tensor,
    tea_cam: torch.Tensor,
) -> torch.Tensor:
    # Align both the LayerNorm'd global half [..., 1536:] and full token direction + scale
    sp = stu_patch.float()
    tp = tea_patch.detach().float()
    sc = stu_cam.float()
    tc = tea_cam.detach().float()

    cos_p_full = (1.0 - F.cosine_similarity(sp, tp, dim=-1, eps=1e-6)).mean()
    cos_p_glb = (1.0 - F.cosine_similarity(sp[..., 1536:], tp[..., 1536:], dim=-1, eps=1e-6)).mean()
    l1_p_glb = F.smooth_l1_loss(sp[..., 1536:], tp[..., 1536:])
    cos_c = (1.0 - F.cosine_similarity(sc, tc, dim=-1, eps=1e-6)).mean()
    l1_c = F.smooth_l1_loss(sc / (tc.abs().mean().clamp_min(1.0)), tc / (tc.abs().mean().clamp_min(1.0)))
    return cos_p_full + cos_p_glb + 0.25 * l1_p_glb + cos_c + 0.5 * l1_c


@torch.no_grad()
def evaluate_k1_mode(
    trunk: CausalArmCTrunk,
    pose_head: ArmCGeoPoseHead,
    depth_head: ArmCGeoDepthHead,
    val_loader: DataLoader,
    device: torch.device,
    view_idxs: Sequence[int],
    streaming_causal: bool,
    use_kv_streaming_step1: bool = False,
    native_depth_head: Optional[NativeMetricDepthHead] = None,
    native_pose_head: Optional[NativePoseScaleGravityHead] = None,
    teacher_metric_trunk: Optional[CausalArmCTrunk] = None,
    max_clips: Optional[int] = None,
) -> Dict[str, object]:
    """Evaluate a specific view count + causal/pooled/streaming mode on `K1-heldout` (`n=53`)."""
    trunk.eval()
    pose_head.eval()
    depth_head.eval()
    if native_depth_head is not None:
        native_depth_head.eval()
    if native_pose_head is not None:
        native_pose_head.eval()

    rows_armc: List[Dict[str, object]] = []
    rows_native: List[Dict[str, object]] = []
    latencies_ms: List[float] = []

    for clip_i, batch in enumerate(val_loader):
        if max_clips is not None and clip_i >= max_clips:
            break
        sb = _slice_batch_views(batch, view_idxs, device)
        rgb = sb["rgb_da3"]
        bsz, n_v = rgb.shape[:2]

        torch.cuda.synchronize(device)
        t0 = time.perf_counter()

        if use_kv_streaming_step1:
            cache = trunk.create_cache(max_cache_views=8)
            outs = [trunk.forward_step(rgb[:, t : t + 1], cache, autocast_bf16=True) for t in range(n_v)]
            # Re-pack step outputs into a single ArmCTrunkOutput
            from spatial_v2.arm_c_loader import ArmCTrunkOutput

            tout = ArmCTrunkOutput(
                patch_tokens=torch.cat([o.patch_tokens for o in outs], dim=1),
                cam_tokens=torch.cat([o.cam_tokens for o in outs], dim=1),
                r_base=torch.cat([o.r_base for o in outs], dim=1),
                t_base=torch.cat([o.t_base for o in outs], dim=1),
                log_fx_w_base=torch.cat([o.log_fx_w_base for o in outs], dim=1),
                log_fy_h_base=torch.cat([o.log_fy_h_base for o in outs], dim=1),
                cx_norm_base=torch.cat([o.cx_norm_base for o in outs], dim=1),
                cy_norm_base=torch.cat([o.cy_norm_base for o in outs], dim=1),
                z_rel=torch.cat([o.z_rel for o in outs], dim=1),
                z_rel_conf=torch.cat([o.z_rel_conf for o in outs], dim=1),
                ixts_raw=torch.cat([o.ixts_raw for o in outs], dim=1),
                grid_hw=outs[0].grid_hw,
                da3_metric_depth=None,
                da3_metric_scale=None,
            )
        else:
            tout = trunk(
                rgb,
                ref_view_strategy="first" if streaming_causal else "saddle_balanced",
                streaming_causal=streaming_causal,
                autocast_bf16=True,
            )

        torch.cuda.synchronize(device)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

        h2, w2 = tout.grid_hw

        # Obtain matched DA3-metric scale strictly for apples-to-apples Stage-1A head comparison
        metric_depth = tout.da3_metric_depth
        metric_scale = tout.da3_metric_scale
        if metric_depth is None and teacher_metric_trunk is not None and teacher_metric_trunk.base_trunk.da3_metric is not None:
            rel_full = F.interpolate(
                tout.z_rel.reshape(bsz * n_v, 1, h2, w2),
                size=(rgb.shape[-2], rgb.shape[-1]),
                mode="bilinear",
                align_corners=False,
            ).reshape(bsz, n_v, rgb.shape[-2], rgb.shape[-1])
            conf_full = F.interpolate(
                tout.z_rel_conf.reshape(bsz * n_v, 1, h2, w2),
                size=(rgb.shape[-2], rgb.shape[-1]),
                mode="bilinear",
                align_corners=False,
            ).reshape(bsz, n_v, rgb.shape[-2], rgb.shape[-1])
            metric_depth, metric_scale = teacher_metric_trunk.base_trunk._compute_reference_metric_depth(
                rgb, rel_full, conf_full, tout.ixts_raw, (h2, w2)
            )

        if metric_depth is not None and metric_scale is not None:
            pose_out = pose_head(
                cam_tokens=tout.cam_tokens,
                patch_tokens=tout.patch_tokens,
                grid_hw=(h2, w2),
                merged_hw=(h2 // 2, w2 // 2),
                r_da3=tout.r_base,
                t_da3=tout.t_base * metric_scale.view(bsz, 1, 1),
                log_fx_w_da3=tout.log_fx_w_base,
                log_fy_h_da3=tout.log_fy_h_base,
            )
            depth_out = depth_head(
                patch_tokens=tout.patch_tokens,
                grid_hw=(h2, w2),
                da3_depth_grid=metric_depth,
                da3_conf_grid=tout.z_rel_conf,
            )
            m_armc = compute_clip_geometry_metrics(
                rot_pred=pose_out.rot_canon[0],
                trans_pred=pose_out.trans_canon[0],
                depth_pred=depth_out.depth[0],
                gravity_pred=pose_out.gravity[0],
                log_fx_w_pred=pose_out.log_fx_w[0],
                rot_gt=sb["rot_gt"][0],
                trans_gt=sb["trans_gt"][0],
                depth_gt=sb["depth_gt"][0],
                depth_valid=sb["depth_valid"][0],
                gravity_gt=sb["gravity_gt"][0],
                log_fx_w_gt=sb["log_fx_w_gt"][0],
                view_mask=sb["view_mask"][0],
            )
            rows_armc.append(m_armc)

        # Deployable single-trunk native heads (ZERO da3_metric ViT!)
        if native_depth_head is not None and native_pose_head is not None:
            geo_nat = native_pose_head(
                tout,
                native_depth_head,
                view_mask=sb["view_mask"],
                streaming_causal=streaming_causal,
            )
            m_nat = compute_clip_geometry_metrics(
                rot_pred=geo_nat.pose_out.rot_canon[0],
                trans_pred=geo_nat.pose_out.trans_canon[0],
                depth_pred=geo_nat.z_final[0],
                gravity_pred=geo_nat.pose_out.gravity[0],
                log_fx_w_pred=geo_nat.pose_out.log_fx_w[0],
                rot_gt=sb["rot_gt"][0],
                trans_gt=sb["trans_gt"][0],
                depth_gt=sb["depth_gt"][0],
                depth_valid=sb["depth_valid"][0],
                gravity_gt=sb["gravity_gt"][0],
                log_fx_w_gt=sb["log_fx_w_gt"][0],
                view_mask=sb["view_mask"][0],
            )
            rows_native.append(m_nat)

    lat = np.asarray(latencies_ms, dtype=np.float64)
    steady = lat[2:] if lat.size > 4 else lat
    res: Dict[str, object] = {
        "num_views": len(view_idxs),
        "view_idxs": list(view_idxs),
        "streaming_causal": streaming_causal,
        "use_kv_streaming_step1": use_kv_streaming_step1,
        "use_token_pooling": trunk.use_token_pooling,
        "trunk_latency_ms": {
            "p50": round(float(np.percentile(steady, 50)), 2) if steady.size else 0.0,
            "p95": round(float(np.percentile(steady, 95)), 2) if steady.size else 0.0,
            "mean": round(float(np.mean(steady)), 2) if steady.size else 0.0,
        },
        "armc_heads": _aggregate_metrics(rows_armc) if rows_armc else None,
        "native_heads": _aggregate_metrics(rows_native) if rows_native else None,
    }
    return res


def _fmt_row(tag: str, res: Dict[str, object], key: str = "armc_heads") -> str:
    m = res.get(key)
    lat = res["trunk_latency_ms"]  # type: ignore[index]
    if not isinstance(m, dict):
        return f"[{tag}] (no metrics)"
    return (
        f"[{tag:28s}] rot_med={m['rot_med_deg']:5.2f} deg | d1={m['delta1']*100:5.2f}% | "
        f"AbsRel={m['absrel']:.4f} | SI-AbsRel={m['si_absrel']:.4f} | "
        f"grav={m['gravity_err_deg']:4.2f} deg | trunk_p50={lat['p50']:6.1f} ms"
    )


def sample_sparse_train_indices(n_total: int, n_views: int, rng: random.Random) -> List[int]:
    """Sample a temporally ordered sparse view subset matching deployment (2v, 4v, 8v)."""
    if n_views >= n_total:
        return list(range(n_total))
    if n_views == 2:
        # Mix short/medium baselines (stride 2..7 frames) matching manipulation/nav pairs
        gap = rng.randint(2, min(7, n_total - 1))
        start = rng.randint(0, n_total - 1 - gap)
        return [start, start + gap]
    if n_views == 4:
        stride = rng.choice([2, 3, 4])
        span = stride * 3
        start = rng.randint(0, max(0, n_total - 1 - span))
        return [min(n_total - 1, start + k * stride) for k in range(4)]
    if n_views == 8:
        stride = rng.choice([1, 2])
        span = stride * 7
        start = rng.randint(0, max(0, n_total - 1 - span))
        return [min(n_total - 1, start + k * stride) for k in range(8)]
    return sorted(rng.sample(range(n_total), n_views))


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Astra BS3 Sparse-View & 2x2 Pooled Arm C Distillation Probe")
    ap.add_argument("--da3-dir", type=str, default=DEFAULT_DA3_DIR)
    ap.add_argument("--step1k-ckpt", type=str, default=DEFAULT_STEP1K_CKPT)
    ap.add_argument("--manifest", type=str, default=DEFAULT_MANIFEST_PATH)
    ap.add_argument("--frames-root", type=str, default=DEFAULT_FRAMES_ROOT)
    ap.add_argument("--excl-dir", type=str, default=DEFAULT_EXCL_DIR)
    ap.add_argument("--out-dir", type=str, default=DEFAULT_OUT_DIR)
    ap.add_argument("--max-steps", type=int, default=550)
    ap.add_argument("--max-wall-minutes", type=float, default=22.0)
    ap.add_argument("--grad-accum", type=int, default=3)
    ap.add_argument("--eval-every", type=int, default=200)
    ap.add_argument("--lora-rank", type=int, default=16)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--no-pooling", action="store_true", help="Disable 2x2 token pooling (unpooled causal-only control).")
    ap.add_argument("--skip-unpooled-baselines", action="store_true", help="Skip re-evaluating frozen unpooled baselines.")
    ap.add_argument("--eval-step0-only", action="store_true")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    device = torch.device("cuda:0")

    torch.manual_seed(args.seed)
    np.random.seed(args.seed)
    rng = random.Random(args.seed)

    # 1. Load leakage-verified K1 train (233) & K1-heldout val (53)
    train_ds = LocalK1CaptureDataset(
        split="train",
        num_views=16,
        grid_h=20,
        grid_w=20,
        manifest_path=args.manifest,
        frames_root=args.frames_root,
        excl_dir=args.excl_dir,
        random_subsample=False,
    )
    val_ds = LocalK1CaptureDataset(
        split="val",
        num_views=16,
        grid_h=20,
        grid_w=20,
        manifest_path=args.manifest,
        frames_root=args.frames_root,
        excl_dir=args.excl_dir,
        random_subsample=False,
    )
    split_sha = verify_zero_leakage(train_ds, val_ds)
    print(
        f"[Data] K1 train={len(train_ds)}, K1-heldout={len(val_ds)} (0 leaks verified, sha256={split_sha[:12]})",
        flush=True,
    )

    val_loader = DataLoader(val_ds, batch_size=1, shuffle=False, num_workers=2, collate_fn=collate_k1_batch)

    # 2. Build frozen 16v full-res Arm C Step-1k Teacher (with da3_metric strictly offline!)
    print("[Init] Loading frozen 16v full-res Arm C Step-1k Teacher...", flush=True)
    teacher_base = build_arm_c_trunk_safe(
        da3_path=args.da3_dir,
        delta_ckpt=None,
        trunk_mode="last4",
        rope_max_coord=27,
        include_metric_teacher=True,
        compute_file_hashes=False,
    )
    teacher_pose_head = ArmCGeoPoseHead(d_in=teacher_base.d_cat, d_hidden=512)
    teacher_depth_head = ArmCGeoDepthHead(d_in=teacher_base.d_cat, d_hidden=384)
    teacher_base.load_arm_c_delta(
        args.step1k_ckpt,
        aux_modules={"pose_head": teacher_pose_head, "depth_head": teacher_depth_head},
        strict_trunk_keys=True,
        compute_file_hashes=False,
    )
    teacher = CausalArmCTrunk(base_trunk=teacher_base, use_token_pooling=False).to(device).eval()
    teacher_pose_head = teacher_pose_head.to(device).eval()
    teacher_depth_head = teacher_depth_head.to(device).eval()
    for mod in (teacher, teacher_pose_head, teacher_depth_head):
        for p in mod.parameters():
            p.requires_grad_(False)

    # 3. Build Trainable 2x2-Pooled Causal Student (ZERO da3_metric ViT!)
    print("[Init] Loading 2x2-Pooled Causal Student from Arm C Step-1k...", flush=True)
    student_base = build_arm_c_trunk_safe(
        da3_path=args.da3_dir,
        delta_ckpt=None,
        trunk_mode="last4",
        rope_max_coord=27,
        include_metric_teacher=False,
        compute_file_hashes=False,
    )
    student_pose_head = ArmCGeoPoseHead(d_in=student_base.d_cat, d_hidden=512)
    student_depth_head = ArmCGeoDepthHead(d_in=student_base.d_cat, d_hidden=384)
    student_base.load_arm_c_delta(
        args.step1k_ckpt,
        aux_modules={"pose_head": student_pose_head, "depth_head": student_depth_head},
        strict_trunk_keys=True,
        compute_file_hashes=False,
    )
    use_pooling = not args.no_pooling
    student = CausalArmCTrunk(
        base_trunk=student_base,
        use_token_pooling=use_pooling,
        pool_hidden_dim=256,
        unpool_hidden_dim=192,
        use_grad_checkpoint_mid=True,
    ).to(device)
    student_pose_head = student_pose_head.to(device)
    student_depth_head = student_depth_head.to(device)

    # Deployable native metric depth + pose/scale/gravity heads (ZERO da3_metric ViT!)
    nat_cfg = NativeDepthConfig(d_in=student.d_cat, d_hidden=256, use_4d_flow=False)
    native_depth_head = NativeMetricDepthHead(nat_cfg).to(device)
    native_pose_head = NativePoseScaleGravityHead(nat_cfg).to(device)

    results: Dict[str, object] = {
        "split_sha256": split_sha,
        "use_token_pooling": use_pooling,
        "train_captures": len(train_ds),
        "val_captures": len(val_ds),
        "eval_view_subsets": EVAL_VIEW_SUBSETS,
        "baselines_unpooled": {},
        "student_step0_pooled": {},
        "student_distilled_pooled": {},
        "train_history": [],
    }

    # 4. Evaluate Unpooled Baselines on K1-heldout (n=53)
    if not args.skip_unpooled_baselines:
        print("\n=== Step-0 Unpooled Baselines on K1-heldout (n=53) ===", flush=True)
        baseline_specs = [
            ("16v_unpooled_bidir", EVAL_VIEW_SUBSETS["16v"], False, False),
            ("8v_unpooled_bidir", EVAL_VIEW_SUBSETS["8v"], False, False),
            ("8v_unpooled_causal", EVAL_VIEW_SUBSETS["8v"], True, False),
            ("8v_unpooled_kv_1v", EVAL_VIEW_SUBSETS["8v"], True, True),
            ("4v_unpooled_bidir", EVAL_VIEW_SUBSETS["4v"], False, False),
            ("4v_unpooled_causal", EVAL_VIEW_SUBSETS["4v"], True, False),
            ("2v_unpooled_bidir", EVAL_VIEW_SUBSETS["2v"], False, False),
            ("2v_unpooled_causal", EVAL_VIEW_SUBSETS["2v"], True, False),
        ]
        for name, idxs, is_causal, use_kv in baseline_specs:
            r = evaluate_k1_mode(
                trunk=teacher,
                pose_head=teacher_pose_head,
                depth_head=teacher_depth_head,
                val_loader=val_loader,
                device=device,
                view_idxs=idxs,
                streaming_causal=is_causal,
                use_kv_streaming_step1=use_kv,
                teacher_metric_trunk=teacher,
            )
            results["baselines_unpooled"][name] = r  # type: ignore[index]
            print(_fmt_row(name, r, "armc_heads"), flush=True)

    # 5. Evaluate Student Step-0 (before distillation)
    if use_pooling:
        print("\n=== Step-0 2x2-Pooled Student (Pre-Distillation) on K1-heldout (n=53) ===", flush=True)
        pooled_specs = [
            ("16v_pooled_bidir", EVAL_VIEW_SUBSETS["16v"], False, False),
            ("8v_pooled_bidir", EVAL_VIEW_SUBSETS["8v"], False, False),
            ("8v_pooled_causal", EVAL_VIEW_SUBSETS["8v"], True, False),
            ("4v_pooled_causal", EVAL_VIEW_SUBSETS["4v"], True, False),
            ("2v_pooled_bidir", EVAL_VIEW_SUBSETS["2v"], False, False),
            ("2v_pooled_causal", EVAL_VIEW_SUBSETS["2v"], True, False),
        ]
        for name, idxs, is_causal, use_kv in pooled_specs:
            r = evaluate_k1_mode(
                trunk=student,
                pose_head=student_pose_head,
                depth_head=student_depth_head,
                val_loader=val_loader,
                device=device,
                view_idxs=idxs,
                streaming_causal=is_causal,
                use_kv_streaming_step1=use_kv,
                teacher_metric_trunk=teacher,
            )
            results["student_step0_pooled"][name] = r  # type: ignore[index]
            print(_fmt_row("step0_" + name, r, "armc_heads"), flush=True)

    (out_dir / "distill_results.json").write_text(json.dumps(results, indent=2) + "\n")
    if args.eval_step0_only:
        print(f"Saved Step-0 results to {out_dir / 'distill_results.json'}", flush=True)
        return

    # 6. Inject mergeable LoRA into mid blocks 13..35 for zero-overhead adaptation to 101-token grid
    n_lora = student.add_mid_block_lora(rank=args.lora_rank, alpha=float(args.lora_rank), start_block=13, end_block=36)
    student.to(device)
    print(
        f"\n[Distill] Injected {n_lora} mergeable rank-{args.lora_rank} LoRA adapters on blocks[13..35].",
        flush=True,
    )

    # Parameter groups
    vit_s = student.base_trunk.da3.backbone.pretrained
    pool_unpool_params = (
        list(student.pooler.parameters()) + list(student.skip_unpooler.parameters())
        if use_pooling
        else []
    )
    lora_params = [
        p
        for idx in range(13, 36)
        for p in vit_s.blocks[idx].parameters()
        if p.requires_grad
    ]
    tail_params = (
        [p for idx in range(36, 40) for p in vit_s.blocks[idx].parameters() if p.requires_grad]
        + [p for p in vit_s.norm.parameters() if p.requires_grad]
        + [p for p in student.base_trunk.da3.cam_dec.parameters() if p.requires_grad]
    )
    head_params = (
        list(student_pose_head.parameters())
        + list(student_depth_head.parameters())
        + list(native_depth_head.parameters())
        + list(native_pose_head.parameters())
    )

    total_trainable = sum(p.numel() for grp in (pool_unpool_params, lora_params, tail_params, head_params) for p in grp)
    print(
        f"[Distill] Mode={'2x2-pooled' if use_pooling else 'unpooled-causal'} | Trainable params: {total_trainable / 1e6:.2f}M "
        f"(pool+unpool={sum(p.numel() for p in pool_unpool_params)/1e6:.2f}M, "
        f"mid_lora={sum(p.numel() for p in lora_params)/1e6:.2f}M, "
        f"tail+camdec={sum(p.numel() for p in tail_params)/1e6:.2f}M, "
        f"heads={sum(p.numel() for p in head_params)/1e6:.2f}M)",
        flush=True,
    )

    param_groups = [
        {"params": lora_params, "lr": 1.5e-4, "weight_decay": 0.01},
        {"params": tail_params, "lr": 1.5e-5, "weight_decay": 0.01},
        {"params": head_params, "lr": 2.5e-4, "weight_decay": 0.01},
    ]
    if pool_unpool_params:
        param_groups.insert(0, {"params": pool_unpool_params, "lr": 3e-4, "weight_decay": 0.01})
    optimizer = torch.optim.AdamW(param_groups)
    decoupled_depth_loss = DecoupledDepthLoss()

    def _lr_mult(step: int) -> float:
        warmup = 35
        if step < warmup:
            return float(step + 1) / float(warmup)
        prog = float(step - warmup) / float(max(1, args.max_steps - warmup))
        return 0.1 + 0.9 * 0.5 * (1.0 + math.cos(math.pi * min(1.0, prog)))

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, lr_lambda=_lr_mult)

    # 7. Controlled Distillation Loop (Amortized: 1x 16v teacher forward -> 3 sparse student subsets: 8v, 4v, 2v)
    t_train_start = time.monotonic()
    wall_cap_s = args.max_wall_minutes * 60.0
    train_order = list(range(len(train_ds)))
    rng.shuffle(train_order)
    cursor = 0
    opt_step = 0
    micro_step = 0

    optimizer.zero_grad(set_to_none=True)
    running_losses: Dict[str, List[float]] = {k: [] for k in ("total", "feat", "zrel", "pose", "armc_d", "nat_d")}

    print(
        f"\n[Distill] Starting up to {args.max_steps} optimizer steps (cap={args.max_wall_minutes:.1f} min, 3 sparse passes/clip)...",
        flush=True,
    )

    while opt_step < args.max_steps and (time.monotonic() - t_train_start) < wall_cap_s:
        if cursor >= len(train_order):
            rng.shuffle(train_order)
            cursor = 0
        sample = train_ds[train_order[cursor]]
        cursor += 1
        batch = collate_k1_batch([sample])

        # 16v frozen full-res teacher pass (amortized across 8v, 4v, 2v student passes!)
        rgb_16 = batch["rgb_da3"].to(device, non_blocking=True)
        with torch.no_grad():
            t_out = teacher(rgb_16, ref_view_strategy="saddle_balanced", streaming_causal=False, autocast_bf16=True)
            assert t_out.da3_metric_depth is not None and t_out.da3_metric_scale is not None
            t_pose = teacher_pose_head(
                cam_tokens=t_out.cam_tokens,
                patch_tokens=t_out.patch_tokens,
                grid_hw=t_out.grid_hw,
                merged_hw=(t_out.grid_hw[0] // 2, t_out.grid_hw[1] // 2),
                r_da3=t_out.r_base,
                t_da3=t_out.t_base * t_out.da3_metric_scale.view(1, 1, 1),
                log_fx_w_da3=t_out.log_fx_w_base,
                log_fy_h_da3=t_out.log_fy_h_base,
            )
            t_depth = teacher_depth_head(
                patch_tokens=t_out.patch_tokens,
                grid_hw=t_out.grid_hw,
                da3_depth_grid=t_out.da3_metric_depth,
                da3_conf_grid=t_out.z_rel_conf,
            )

        # Balanced exposure: 8v (75% causal, 25% bidir), 4v (75% causal, 25% bidir), 2v (50% bidir, 50% causal)
        sub_specs = [
            (8, (opt_step % 4) != 3),
            (4, (opt_step % 4) != 2),
            (2, (opt_step % 2) == 0),
        ]
        optimizer.zero_grad(set_to_none=True)
        valid_subs = 0

        for n_s, is_causal in sub_specs:
            idxs = sample_sparse_train_indices(16, n_s, rng)
            idx_t = torch.tensor(idxs, dtype=torch.long, device=device)
            sb = _slice_batch_views(batch, idxs, device)

            student.train()
            student_pose_head.train()
            student_depth_head.train()
            native_depth_head.train()
            native_pose_head.train()

            s_out = student(
                sb["rgb_da3"],
                ref_view_strategy="first",
                streaming_causal=is_causal,
                autocast_bf16=True,
            )

            # (a) Feature distillation against 16v teacher at exact view indices
            l_feat = _feature_distill_loss(
                s_out.patch_tokens,
                t_out.patch_tokens[:, idx_t],
                s_out.cam_tokens,
                t_out.cam_tokens[:, idx_t],
            )

            # (b) Relative DualDPT depth distillation against 16v teacher
            l_zrel = _si_log_depth_loss(s_out.z_rel, t_out.z_rel[:, idx_t])

            # (c) CameraDec pose + FoV distillation (both 16v teacher AND K1 GT)
            l_pose_tea = _pairwise_pose_loss(
                s_out.r_base, s_out.t_base, t_pose.rot_canon[:, idx_t], t_pose.trans_canon[:, idx_t]
            )
            l_pose_gt = _pairwise_pose_loss(
                s_out.r_base, s_out.t_base, sb["rot_gt"], sb["trans_gt"]
            )
            l_fov = (
                F.smooth_l1_loss(s_out.log_fx_w_base, sb["log_fx_w_gt"])
                + F.smooth_l1_loss(s_out.log_fy_h_base, sb["log_fy_h_gt"])
            )

            # (d) Matched Stage-1A heads (using teacher metric scale from 16v)
            h2, w2 = s_out.grid_hw
            s_pose = student_pose_head(
                cam_tokens=s_out.cam_tokens,
                patch_tokens=s_out.patch_tokens,
                grid_hw=(h2, w2),
                merged_hw=(h2 // 2, w2 // 2),
                r_da3=s_out.r_base,
                t_da3=s_out.t_base * t_out.da3_metric_scale.view(1, 1, 1),
                log_fx_w_da3=s_out.log_fx_w_base,
                log_fy_h_da3=s_out.log_fy_h_base,
            )
            s_depth = student_depth_head(
                patch_tokens=s_out.patch_tokens,
                grid_hw=(h2, w2),
                da3_depth_grid=t_out.da3_metric_depth[:, idx_t],
                da3_conf_grid=s_out.z_rel_conf,
            )
            l_pose_head = _pairwise_pose_loss(
                s_pose.rot_canon, s_pose.trans_canon, sb["rot_gt"], sb["trans_gt"]
            ) + 0.5 * _pairwise_pose_loss(
                s_pose.rot_canon, s_pose.trans_canon, t_pose.rot_canon[:, idx_t], t_pose.trans_canon[:, idx_t]
            )
            l_grav = (1.0 - (s_pose.gravity * sb["gravity_gt"]).sum(dim=-1).clamp(-1.0, 1.0)).mean()
            l_armc_d, _ = decoupled_depth_loss(
                s_depth, sb["depth_gt"], sb["depth_valid"], sb["metric_scale_locked"], view_mask=sb["view_mask"]
            )
            l_armc_d_tea = _si_log_depth_loss(s_depth.depth, t_depth.depth[:, idx_t])

            # (e) Deployable NativeMetricDepthHead + NativePoseScaleGravityHead (ZERO da3_metric ViT!)
            geo_nat = native_pose_head(
                s_out,
                native_depth_head,
                view_mask=sb["view_mask"],
                streaming_causal=is_causal,
            )
            l_nat_d_gt, _ = decoupled_depth_loss(
                geo_nat.depth_out, sb["depth_gt"], sb["depth_valid"], sb["metric_scale_locked"], view_mask=sb["view_mask"]
            )
            l_nat_d_tea = F.smooth_l1_loss(
                torch.log(geo_nat.z_final.clamp(min=1e-3)),
                torch.log(t_depth.depth[:, idx_t].detach().clamp(min=1e-3)),
            )
            l_nat_pose = _pairwise_pose_loss(
                geo_nat.pose_out.rot_canon, geo_nat.pose_out.trans_canon, sb["rot_gt"], sb["trans_gt"]
            )
            l_nat_grav = (1.0 - (geo_nat.pose_out.gravity * sb["gravity_gt"]).sum(dim=-1).clamp(-1.0, 1.0)).mean()

            total_loss = (
                1.5 * l_feat
                + 1.0 * l_zrel
                + 1.5 * (l_pose_gt + 0.5 * l_pose_tea)
                + 0.3 * l_fov
                + 1.0 * l_pose_head
                + 0.3 * l_grav
                + 0.6 * l_armc_d
                + 0.4 * l_armc_d_tea
                + 0.6 * l_nat_d_gt
                + 0.6 * l_nat_d_tea
                + 0.8 * l_nat_pose
                + 0.3 * l_nat_grav
            )

            if not torch.isfinite(total_loss):
                print(f"[Warn] Non-finite loss at micro_step={micro_step}, skipping.", flush=True)
                micro_step += 1
                continue

            (total_loss / float(len(sub_specs))).backward()
            micro_step += 1
            valid_subs += 1

            running_losses["total"].append(float(total_loss.item()))
            running_losses["feat"].append(float(l_feat.item()))
            running_losses["zrel"].append(float(l_zrel.item()))
            running_losses["pose"].append(float((l_pose_gt + l_pose_head).item()))
            running_losses["armc_d"].append(float(l_armc_d.item()))
            running_losses["nat_d"].append(float(l_nat_d_tea.item()))

        if valid_subs > 0:
            all_params = pool_unpool_params + lora_params + tail_params + head_params
            gnorm = float(torch.nn.utils.clip_grad_norm_(all_params, max_norm=1.0).item())
            optimizer.step()
            scheduler.step()
            optimizer.zero_grad(set_to_none=True)
            opt_step += 1

            if opt_step % 25 == 0 or opt_step == 1:
                elapsed_m = (time.monotonic() - t_train_start) / 60.0
                avg = {k: float(np.mean(v[-75:])) for k, v in running_losses.items()}
                row = {
                    "step": opt_step,
                    "elapsed_min": round(elapsed_m, 2),
                    "lr_main": scheduler.get_last_lr()[0],
                    "gnorm": round(gnorm, 2),
                    **{k: round(val, 4) for k, val in avg.items()},
                }
                results["train_history"].append(row)  # type: ignore[union-attr]
                print(
                    f"[Distill step={opt_step:4d}/{args.max_steps} | {elapsed_m:4.1f}m] "
                    f"loss={avg['total']:.3f} (feat={avg['feat']:.3f} zrel={avg['zrel']:.3f} "
                    f"pose={avg['pose']:.3f} armc_d={avg['armc_d']:.3f} nat_d={avg['nat_d']:.3f}) "
                    f"gnorm={gnorm:.2f}",
                    flush=True,
                )

            if args.eval_every > 0 and opt_step % args.eval_every == 0 and opt_step < args.max_steps:
                print(f"\n--- Mid-run Eval at step {opt_step} (8v & 2v) ---", flush=True)
                for tag, idxs, ic in [("8v_causal", EVAL_VIEW_SUBSETS["8v"], True), ("8v_bidir", EVAL_VIEW_SUBSETS["8v"], False), ("2v_bidir", EVAL_VIEW_SUBSETS["2v"], False)]:
                    r_mid = evaluate_k1_mode(
                        trunk=student,
                        pose_head=student_pose_head,
                        depth_head=student_depth_head,
                        val_loader=val_loader,
                        device=device,
                        view_idxs=idxs,
                        streaming_causal=ic,
                        native_depth_head=native_depth_head,
                        native_pose_head=native_pose_head,
                        teacher_metric_trunk=teacher,
                    )
                    print(_fmt_row(f"s{opt_step}_{tag}_armc", r_mid, "armc_heads"), flush=True)
                    print(_fmt_row(f"s{opt_step}_{tag}_nat", r_mid, "native_heads"), flush=True)

    total_train_min = (time.monotonic() - t_train_start) / 60.0
    print(f"\n[Distill] Completed {opt_step} optimizer steps in {total_train_min:.2f} min.", flush=True)

    # 8. Merge mid-block LoRA back into weights for ZERO inference overhead!
    n_merged = student.merge_mid_block_lora(start_block=13, end_block=36)
    print(f"[Distill] Merged {n_merged} LoRA adapters back into blocks[13..35] (zero inference overhead).", flush=True)

    # 9. Final Full Evaluation on K1-heldout (n=53) across 2v, 4v, 8v, 1v+cache (8v), 16v
    print("\n=== Final Distilled 2x2-Pooled Student on K1-heldout (n=53) ===", flush=True)
    final_specs = [
        ("16v_pooled_bidir", EVAL_VIEW_SUBSETS["16v"], False, False),
        ("8v_pooled_bidir", EVAL_VIEW_SUBSETS["8v"], False, False),
        ("8v_pooled_causal", EVAL_VIEW_SUBSETS["8v"], True, False),
        ("8v_pooled_kv_1v", EVAL_VIEW_SUBSETS["8v"], True, True),
        ("4v_pooled_causal", EVAL_VIEW_SUBSETS["4v"], True, False),
        ("2v_pooled_bidir", EVAL_VIEW_SUBSETS["2v"], False, False),
        ("2v_pooled_causal", EVAL_VIEW_SUBSETS["2v"], True, False),
    ]
    for name, idxs, is_causal, use_kv in final_specs:
        r = evaluate_k1_mode(
            trunk=student,
            pose_head=student_pose_head,
            depth_head=student_depth_head,
            val_loader=val_loader,
            device=device,
            view_idxs=idxs,
            streaming_causal=is_causal,
            use_kv_streaming_step1=use_kv,
            native_depth_head=native_depth_head,
            native_pose_head=native_pose_head,
            teacher_metric_trunk=teacher,
        )
        results["student_distilled_pooled"][name] = r  # type: ignore[index]
        print(_fmt_row(name + "_armc", r, "armc_heads"), flush=True)
        print(_fmt_row(name + "_nat", r, "native_heads"), flush=True)

    results["training_summary"] = {
        "optimizer_steps": opt_step,
        "micro_steps": micro_step,
        "elapsed_min": round(total_train_min, 2),
        "lora_rank": args.lora_rank,
        "lora_merged": n_merged,
    }

    # Save merged student checkpoint & JSON receipt
    ckpt_path = out_dir / "student_merged.pt"
    torch.save(
        {
            "pooler": student.pooler.state_dict(),
            "skip_unpooler": student.skip_unpooler.state_dict(),
            "blocks_13_39": {
                str(i): student.base_trunk.da3.backbone.pretrained.blocks[i].state_dict()
                for i in range(13, 40)
            },
            "norm": student.base_trunk.da3.backbone.pretrained.norm.state_dict(),
            "cam_dec": student.base_trunk.da3.cam_dec.state_dict(),
            "student_pose_head": student_pose_head.state_dict(),
            "student_depth_head": student_depth_head.state_dict(),
            "native_depth_head": native_depth_head.state_dict(),
            "native_pose_head": native_pose_head.state_dict(),
            "meta": results["training_summary"],
        },
        str(ckpt_path),
    )
    res_path = out_dir / "distill_results.json"
    res_path.write_text(json.dumps(results, indent=2) + "\n")
    print(f"\n[Done] Saved merged student checkpoint -> {ckpt_path} and results -> {res_path}", flush=True)


if __name__ == "__main__":
    main()
