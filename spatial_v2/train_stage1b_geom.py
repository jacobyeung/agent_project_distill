"""Stage-1B Native Metric Depth, FoV-Normalized Scale, Gravity & Pose Distillation (`train_stage1b_geom.py`).

Starts from exact `Arm C` (`da3nested-giant-large` + `kt6_s1a_arm_c_v1/ckpt_step_001000.pt`) and
trains `NativeMetricDepthHead` + `NativePoseScaleGravityHead` + top 4 alternating ViT-G blocks
(`blocks[36..39]`, `vit.norm`, `cam_dec`) so the deployable student (`da3_metric_exported=False`)
clears ALL Astra 6.2 `G1` gates on both `K1-heldout` (`n=53 x 16`) and zero-shot `Habitat 90 deg E0`.

Key design properties:
  1. Unconflicted pinhole focal-normalized depth supervision: supervises `zK = z0 * (|fx_gt|/W)/(|fx_pred|/W)`
     (with detached `log_fx_w_pred`) against GT RGB-D using BOTH `DecoupledDepthLoss` AND direct
     unweighted L1 log-depth + scene-scale L1 + AbsRel losses (eliminating heteroscedastic
     regression-to-the-mean and `z0` vs `zK` conflict).
  2. Two-sided L1 pinhole focal-equivariance + aspect-invariance loss on `NativeMetricDepthHead`
     spanning wide (`-0.95..-0.45`, covering Habitat 90 deg at `-0.693`) and narrow (`+0.05..+0.55`)
     focal ranges so `z0` scales with exact unit slope wrt `|fx|/W` across 32 deg - 105 deg HFOV.
  3. Mixed view-count training (`N in {1, 2, 5, 8, 16}`) eliminating scale/IQR drift between
     16-view K1, 5-view Habitat episodes, and 1-view streaming inference.
  4. Train-only frozen `da3_metric` distillation (with `0.5*(fx+fy)` consistency) on GT holes &
     dense SI shape guidance; `da3_metric` is NEVER exported (`da3_metric_exported=False`).
  5. Pixel-exact source-resolution `GaugeTwin` augmentations (isotropic & 1:1 square crop, physical
     horizontal mirror `M = diag(-1, 1, 1)`, view reversal) with deterministic `(seed, epoch, idx)`
     RNG and fail-closed 6-blocklist `Stage2RoomExclusionGuard`.
  6. Astra 6.2 P0.3/P1.2/P1.3 compliance: FP32 autocast-disabled geometry/pose/scale math,
     canonical `(rot_canon, trans_canon)` pose loss, exact `log(focal_ratio)` consistency, and
     L2-SP trunk anchor preserving `Arm C`'s pose & wide-FoV calibration.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image
from torch.utils.data import DataLoader, Dataset

# Importing eval_stage1b_geom installs the non-invasive cam_enc guard if needed
from spatial_v2.eval_stage1b_geom import (
    DEFAULT_ARM_C_DELTA,
    DEFAULT_HABITAT_E0_META,
    DEFAULT_HABITAT_E0_NPZ,
    compute_g1_verdict,
    evaluate_habitat_e0,
    evaluate_k1_heldout,
    verify_signed_fx_and_focal_parity,
)
from spatial_v2.arm_c_loader import (
    DEFAULT_DA3_DIR,
    ArmCPretrainedTrunk,
    compute_state_dict_sha256,
)
from spatial_v2.config import NativeDepthConfig
from spatial_v2.data_k1_local import (
    DEFAULT_EXCL_DIR,
    DEFAULT_FRAMES_ROOT,
    DEFAULT_MANIFEST_PATH,
    IMAGENET_MEAN,
    IMAGENET_STD,
    CaptureRecord,
    LocalK1CaptureDataset,
    _masked_downsample_depth,
    _scale_intrinsics,
    build_clean_k1_splits,
    collate_k1_batch,
)
from spatial_v2.geo_heads import (
    GeoDepthOutput,
    GeoPoseOutput,
    compute_gravity_leveled_poses,
    compute_plucker_rays,
    unproject_depth,
)
from spatial_v2.losses import DecoupledDepthLoss, PoseAnd4DLoss
from spatial_v2.native_depth import (
    NativeMetricDepthHead,
    NativePoseScaleGravityHead,
    apply_single_focal_scaling,
)
from spatial_v2.stage2_data import Stage2RoomExclusionGuard


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def _load_rgb_cropped_tensor(
    paths: Sequence[str],
    out_h: int,
    out_w: int,
    crop_frac_box: Optional[Tuple[float, float, float, float]] = None,
    hflip: bool = False,
) -> torch.Tensor:
    """Load RGB frames with exact fractional crop [ry0, ry1, rx0, rx1], optional hflip, and resize."""
    imgs: List[np.ndarray] = []
    for p in paths:
        with Image.open(p) as im:
            im_rgb = im.convert("RGB")
            w_im, h_im = im_rgb.size
            if crop_frac_box is not None:
                ry0, ry1, rx0, rx1 = crop_frac_box
                x0 = max(0, min(w_im - 2, int(round(rx0 * w_im))))
                x1 = max(x0 + 2, min(w_im, int(round(rx1 * w_im))))
                y0 = max(0, min(h_im - 2, int(round(ry0 * h_im))))
                y1 = max(y0 + 2, min(h_im, int(round(ry1 * h_im))))
                im_rgb = im_rgb.crop((x0, y0, x1, y1))
            if hflip:
                im_rgb = im_rgb.transpose(Image.FLIP_LEFT_RIGHT)
            im_rgb = im_rgb.resize((out_w, out_h), resample=Image.BILINEAR)
            imgs.append(np.asarray(im_rgb, dtype=np.float32) / 255.0)
    arr = np.stack(imgs, axis=0)  # [N, H, W, 3]
    t = torch.from_numpy(arr).permute(0, 3, 1, 2).contiguous()
    m = torch.tensor(IMAGENET_MEAN, dtype=torch.float32).view(1, 3, 1, 1)
    s = torch.tensor(IMAGENET_STD, dtype=torch.float32).view(1, 3, 1, 1)
    return (t - m) / s


DEFAULT_K1_SPLIT_MANIFEST = (
    "/scratch/jjyeung/orch_home_distill/stage1b_mask_targets/split_manifest.json"
)


def _resize_depth_hi(
    depth_sel: np.ndarray,
    vm_sel: np.ndarray,
    out_h: int,
    out_w: int,
    min_depth: float = 0.05,
    max_depth: float = 25.0,
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Nearest-neighbor resize of source metric depth [N, H, W] -> ([N, out_h, out_w], valid_mask)."""
    d = torch.from_numpy(depth_sel.astype(np.float32))
    if d.shape[-2:] != (out_h, out_w):
        d = F.interpolate(d.unsqueeze(1), size=(out_h, out_w), mode="nearest").squeeze(1)
    valid = (
        torch.isfinite(d)
        & (d > min_depth)
        & (d < max_depth)
        & torch.from_numpy(vm_sel.astype(bool))[:, None, None]
    )
    d_clean = torch.where(valid, d, torch.zeros_like(d))
    return d_clean, valid


class Stage1BGaugeTwinK1Dataset(Dataset):
    """Leakage-verified K1 train dataset with mixed view counts & pixel-exact GaugeTwin augmentations."""

    def __init__(
        self,
        manifest_path: str | Path = DEFAULT_MANIFEST_PATH,
        frames_root: str | Path = DEFAULT_FRAMES_ROOT,
        excl_dir: str | Path = DEFAULT_EXCL_DIR,
        num_views: int = 16,
        mixed_views: bool = True,
        mixed_causal_prob: float = 0.0,
        grid_h: int = 20,
        grid_w: int = 20,
        seed: int = 42,
        enable_gauge_twins: bool = True,
        prob_clean: float = 0.55,
        prob_crop: float = 0.25,
        prob_mirror: float = 0.15,
        allowed_captures: Optional[set[str]] = None,
    ) -> None:
        super().__init__()
        train_recs, val_recs, _, summary = build_clean_k1_splits(
            manifest_path=manifest_path, frames_root=frames_root, excl_dir=excl_dir
        )
        guard2 = Stage2RoomExclusionGuard(excl_dir=excl_dir)
        for rec in train_recs:
            guard2.assert_room_allowed_for_train(rec.canonical, rec.room, k1_split=rec.k1_split)
        guard2.assert_clean_split(train_recs, val_recs)

        if allowed_captures is not None:
            train_recs = [r for r in train_recs if r.canonical in allowed_captures]
            if not train_recs:
                raise RuntimeError("allowed_captures filter left 0 K1 train records!")

        self.records: List[CaptureRecord] = list(train_recs)
        self.split_summary = summary
        self.num_views = int(num_views)
        self.mixed_views = bool(mixed_views)
        self.mixed_causal_prob = float(mixed_causal_prob)
        self.grid_h = int(grid_h)
        self.grid_w = int(grid_w)
        self.hm = self.grid_h // 2
        self.wm = self.grid_w // 2
        self.seed = int(seed)
        self.epoch = 0
        self.enable_gauge_twins = bool(enable_gauge_twins)
        self.prob_clean = float(prob_clean)
        self.prob_crop = float(prob_crop)
        self.prob_mirror = float(prob_mirror)

    @property
    def split_sha256(self) -> str:
        return str(self.split_summary["split_sha256"])

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)

    def __len__(self) -> int:
        return len(self.records)

    def _sample_mode_and_views(self, rng: np.random.Generator) -> Tuple[bool, int]:
        if self.mixed_causal_prob > 0.0:
            is_causal = bool(float(rng.random()) < self.mixed_causal_prob)
            if is_causal:
                # Timestamp-causal N in {4, 8} (supervises all prefixes 1..N including cold-start N=1 & N=5!)
                return True, (8 if float(rng.random()) < 0.65 else 4)
            # Bidirectional N in {2, 4, 8, 16}
            u = float(rng.random())
            if u < 0.45:
                return False, 16
            if u < 0.70:
                return False, 8
            if u < 0.90:
                return False, 4
            return False, 2
        if not self.mixed_views:
            return False, self.num_views
        u = float(rng.random())
        if u < 0.50:
            return False, 16
        if u < 0.70:
            return False, 5
        if u < 0.85:
            return False, 8
        if u < 0.95:
            return False, 2
        return False, 1

    def _select_indices(self, valid_flags: np.ndarray, n_views: int, rng: np.random.Generator) -> np.ndarray:
        n_total = len(valid_flags)
        valid_idx = np.where(valid_flags)[0]
        pool = valid_idx if len(valid_idx) >= n_views else np.arange(n_total)
        if n_views == 1:
            return np.asarray([pool[int(rng.integers(0, len(pool)))]], dtype=np.int64)
        if len(pool) == n_views:
            return pool.astype(np.int64)
        # For smaller clips (N=2, 5, 8), sample either full-room span OR short contiguous nav-like snippet
        if n_views <= 8 and len(pool) >= n_views * 2 and float(rng.random()) < 0.45:
            span = min(len(pool), n_views * int(rng.integers(1, 3)) + 2)
            start = int(rng.integers(0, max(1, len(pool) - span + 1)))
            sub_pool = pool[start : start + span]
            pos = np.linspace(0, len(sub_pool) - 1, n_views).round().astype(np.int64)
            return sub_pool[pos].astype(np.int64)
        edges = np.linspace(0, len(pool), n_views + 1)
        chosen = []
        for i in range(n_views):
            lo = int(math.floor(edges[i]))
            hi = max(lo + 1, int(math.floor(edges[i + 1])))
            hi = min(hi, len(pool))
            chosen.append(pool[int(rng.integers(lo, hi))])
        return np.asarray(chosen, dtype=np.int64)

    def __getitem__(self, idx: int) -> Dict[str, object]:
        return self.get_item_with_draw(idx, draw_id=0)

    def get_item_with_draw(self, idx: int, draw_id: int = 0) -> Dict[str, object]:
        rng = np.random.default_rng([self.seed, self.epoch, int(idx), int(draw_id)])
        rec = self.records[idx]

        with np.load(rec.gt_path, allow_pickle=False) as z:
            depth_all = z["depth"]  # [32, H_d, W_d]
            K_all = (
                z["K_frames"].copy()
                if "K_frames" in z.files
                else np.broadcast_to(z["K"], (32, 3, 3)).copy()
            )
            c2w_all = z["c2w"]  # [32, 4, 4]
            valid_all = z["valid"].astype(bool)

        finite_pose = np.isfinite(c2w_all).all(axis=(1, 2)) & np.isfinite(K_all).all(axis=(1, 2))
        is_causal, n_views = self._sample_mode_and_views(rng)
        sel = self._select_indices(valid_all & finite_pose, n_views, rng)

        aug_mode = "clean"
        do_crop = False
        do_mirror = False
        do_reverse = False
        if self.enable_gauge_twins:
            u = float(rng.random())
            if u < self.prob_clean:
                aug_mode = "clean"
            elif u < self.prob_clean + self.prob_crop:
                aug_mode = "intrinsics_crop"
                do_crop = True
            elif u < self.prob_clean + self.prob_crop + self.prob_mirror:
                aug_mode = "mirror"
                do_mirror = True
                if float(rng.random()) < 0.35:
                    do_crop = True
            else:
                aug_mode = "reversal"
                do_reverse = True
                if float(rng.random()) < 0.35:
                    do_crop = True

        if do_reverse and n_views > 1:
            sel = sel[::-1].copy()

        depth_sel = depth_all[sel].astype(np.float32)  # [N, H_d, W_d]
        K_sel = K_all[sel].astype(np.float64)          # [N, 3, 3]
        c2w_sel = c2w_all[sel].astype(np.float64)      # [N, 4, 4]
        vm_sel = (valid_all & finite_pose)[sel]
        src_h, src_w = int(depth_sel.shape[1]), int(depth_sel.shape[2])

        # Exact source-resolution intrinsics crop (45% 1:1 square aspect matching Habitat, 55% isotropic zoom)
        crop_frac_box: Optional[Tuple[float, float, float, float]] = None
        if do_crop:
            if float(rng.random()) < 0.45 and src_h != src_w:
                side = min(src_h, src_w)
                s_extra = float(rng.uniform(0.80, 1.0))
                ch = max(16, int(round(side * s_extra)))
                cw = ch
            else:
                s = float(rng.uniform(0.65, 0.95))
                ch = max(16, int(round(src_h * s)))
                cw = max(16, int(round(src_w * s)))

            max_dy = max(0, (src_h - ch) // 2)
            max_dx = max(0, (src_w - cw) // 2)
            cy_off = int(rng.integers(-max_dy // 2, max_dy // 2 + 1)) if max_dy >= 2 else 0
            cx_off = int(rng.integers(-max_dx // 2, max_dx // 2 + 1)) if max_dx >= 2 else 0
            y0_d = max(0, min(src_h - ch, (src_h - ch) // 2 + cy_off))
            x0_d = max(0, min(src_w - cw, (src_w - cw) // 2 + cx_off))
            y1_d = y0_d + ch
            x1_d = x0_d + cw

            depth_sel = depth_sel[:, y0_d:y1_d, x0_d:x1_d]
            K_sel[:, 0, 2] -= float(x0_d)
            K_sel[:, 1, 2] -= float(y0_d)
            crop_frac_box = (
                float(y0_d) / float(src_h),
                float(y1_d) / float(src_h),
                float(x0_d) / float(src_w),
                float(x1_d) / float(src_w),
            )
            src_h, src_w = ch, cw

        R_c2w = c2w_sel[:, :3, :3]
        t_c2w = c2w_sel[:, :3, 3]
        R_w2c = np.swapaxes(R_c2w, -1, -2)
        t_w2c = -np.einsum("nij,nj->ni", R_w2c, t_c2w)

        z_world = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        grav_cam = np.einsum("nij,j->ni", R_w2c, z_world)
        grav_cam = grav_cam / np.linalg.norm(grav_cam, axis=-1, keepdims=True).clip(min=1e-7)

        rot_t = torch.from_numpy(R_w2c.astype(np.float32)).unsqueeze(0)
        trans_t = torch.from_numpy(t_w2c.astype(np.float32)).unsqueeze(0)
        grav_t = torch.from_numpy(grav_cam.astype(np.float32)).unsqueeze(0)
        rot_canon, trans_canon = compute_gravity_leveled_poses(rot_t, trans_t, grav_t[:, 0])
        rot_gt = rot_canon.squeeze(0)
        trans_gt = trans_canon.squeeze(0)
        gravity_gt = grav_t.squeeze(0)

        if do_mirror:
            depth_sel = np.ascontiguousarray(depth_sel[:, :, ::-1])
            K_sel[:, 0, 2] = float(src_w) - K_sel[:, 0, 2]
            M = torch.diag(torch.tensor([-1.0, 1.0, 1.0], dtype=torch.float32))
            rot_gt = M @ rot_gt @ M
            trans_gt = torch.einsum("ij,nj->ni", M, trans_gt)
            gravity_gt = torch.einsum("ij,nj->ni", M, gravity_gt)

        fx_w = np.clip(np.abs(K_sel[:, 0, 0]) / float(src_w), 0.1, 10.0)
        fy_h = np.clip(np.abs(K_sel[:, 1, 1]) / float(src_h), 0.1, 10.0)
        log_fx_w_gt = torch.from_numpy(np.log(fx_w).astype(np.float32))
        log_fy_h_gt = torch.from_numpy(np.log(fy_h).astype(np.float32))

        depth_fine, depth_valid = _masked_downsample_depth(depth_sel, self.grid_h, self.grid_w)
        depth_gt = torch.from_numpy(depth_fine)
        depth_valid_t = torch.from_numpy(depth_valid) & torch.from_numpy(vm_sel)[:, None, None]
        depth_gt_hi, depth_valid_hi = _resize_depth_hi(
            depth_sel, vm_sel, out_h=self.grid_h * 14, out_w=self.grid_w * 14
        )

        K_fine = torch.from_numpy(_scale_intrinsics(K_sel, src_h, src_w, self.grid_h, self.grid_w))
        K_merged = torch.from_numpy(_scale_intrinsics(K_sel, src_h, src_w, self.hm, self.wm))

        plucker_gt = compute_plucker_rays(K_merged, rot_gt, trans_gt, self.hm, self.wm)
        pmap_gt = unproject_depth(depth_gt, K_fine, rot_gt, trans_gt)
        pmap_gt = torch.where(depth_valid_t.unsqueeze(-1), pmap_gt, torch.zeros_like(pmap_gt))

        frame_paths = [rec.anchor_frame_paths[int(i)] for i in sel]
        rgb_da3 = _load_rgb_cropped_tensor(
            frame_paths,
            out_h=self.grid_h * 14,
            out_w=self.grid_w * 14,
            crop_frac_box=crop_frac_box,
            hflip=do_mirror,
        )

        return {
            "rgb_da3": rgb_da3,
            "depth_gt": depth_gt,
            "depth_valid": depth_valid_t,
            "depth_gt_hi": depth_gt_hi,
            "depth_valid_hi": depth_valid_hi,
            "rot_gt": rot_gt,
            "trans_gt": trans_gt,
            "gravity_gt": gravity_gt,
            "log_fx_w_gt": log_fx_w_gt,
            "log_fy_h_gt": log_fy_h_gt,
            "K_fine": K_fine,
            "K_merged": K_merged,
            "plucker_gt": plucker_gt,
            "pmap_gt": pmap_gt,
            "timestamps": torch.arange(n_views, dtype=torch.float32),
            "is_causal": torch.tensor(1.0 if is_causal else 0.0, dtype=torch.float32),
            "metric_scale_locked": torch.tensor(1.0, dtype=torch.float32),
            "use_da3_teacher": torch.tensor(1.0, dtype=torch.float32),
            "view_mask": torch.from_numpy(vm_sel.astype(bool)),
            "capture_id": rec.canonical,
            "room_id": rec.room,
            "dataset": rec.dataset,
            "aug_mode": aug_mode,
            "n_views": int(n_views),
        }


DEFAULT_MP3D_MULTIFOV_MANIFEST = (
    "/scratch/jjyeung/orch_home_distill/work_hab_multifov_train/out/manifest.jsonl"
)


class MultiFovMP3DTrainDataset(Dataset):
    """Zero-leak multi-FoV (55/72/90/105 deg) Matterport3D train dataset in exact K1 OpenCV +Z-up convention."""

    def __init__(
        self,
        manifest_jsonl: str | Path = DEFAULT_MP3D_MULTIFOV_MANIFEST,
        habitat_meta: str | Path = DEFAULT_HABITAT_E0_META,
        excl_dir: str | Path = DEFAULT_EXCL_DIR,
        grid_h: int = 20,
        grid_w: int = 20,
        mixed_views: bool = True,
        mixed_causal_prob: float = 0.0,
        seed: int = 42,
        enable_gauge_twins: bool = True,
        allowed_scenes: Optional[set[str]] = None,
        excluded_scenes: Optional[set[str]] = None,
    ) -> None:
        super().__init__()
        mpath = Path(manifest_jsonl)
        if not mpath.is_file():
            raise FileNotFoundError(f"MP3D multi-FoV manifest not found: {mpath}")
        self.root = mpath.parent
        rows = [json.loads(l) for l in mpath.read_text().splitlines() if l.strip()]
        if not rows:
            raise RuntimeError(f"Empty MP3D multi-FoV manifest: {mpath}")

        # Fail-closed leakage verification against leak_audit.json, Habitat E0 meta, and 6-blocklist guard
        audit_path = self.root / "leak_audit.json"
        if not audit_path.is_file():
            raise FileNotFoundError(f"Required MP3D leak_audit.json missing next to manifest: {audit_path}")
        audit = json.loads(audit_path.read_text())
        if not audit.get("all_checks_passed", False):
            raise RuntimeError(f"MP3D leak_audit.json failed checks: {audit_path}")

        forbidden_scenes: set[str] = set()
        for sc_list in audit.get("forbidden_mp3d_scenes", {}).values():
            forbidden_scenes.update(str(s) for s in sc_list)
        if Path(habitat_meta).is_file():
            hm = json.loads(Path(habitat_meta).read_text())
            for r in hm.get("records", []):
                sc = r.get("scene") or r.get("scene_id")
                if sc:
                    forbidden_scenes.add(str(sc))

        guard2 = Stage2RoomExclusionGuard(excl_dir=excl_dir)
        for r in rows:
            sc = str(r["scene_id"])
            if sc in forbidden_scenes:
                raise RuntimeError(f"Forbidden MP3D eval/test scene leaked into train manifest: {sc}")
            if guard2.is_forbidden_for_train(f"mp3d/{sc}", sc, k1_split="train"):
                raise RuntimeError(f"MP3D scene blocked by Stage2RoomExclusionGuard: {sc}")
            if str(r.get("coord_convention", "")) != "opencv_c2w_zup_world_v1":
                raise RuntimeError(f"Unexpected MP3D coord_convention: {r.get('coord_convention')}")
            clip_p = self.root / r["clip_relpath"]
            if not clip_p.is_file():
                raise FileNotFoundError(f"MP3D clip file missing: {clip_p}")

        if allowed_scenes is not None:
            rows = [r for r in rows if str(r["scene_id"]) in allowed_scenes]
        if excluded_scenes is not None:
            rows = [r for r in rows if str(r["scene_id"]) not in excluded_scenes]
        if not rows:
            raise RuntimeError("Scene filter left 0 MP3D multi-FoV records!")

        self.records: List[Dict[str, Any]] = rows
        self.grid_h = int(grid_h)
        self.grid_w = int(grid_w)
        self.hm = self.grid_h // 2
        self.wm = self.grid_w // 2
        self.mixed_views = bool(mixed_views)
        self.mixed_causal_prob = float(mixed_causal_prob)
        self.seed = int(seed)
        self.epoch = 0
        self.enable_gauge_twins = bool(enable_gauge_twins)

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)

    def __len__(self) -> int:
        return len(self.records)

    def _sample_mode_and_views(self, rng: np.random.Generator) -> Tuple[bool, int]:
        if self.mixed_causal_prob > 0.0:
            is_causal = bool(float(rng.random()) < self.mixed_causal_prob)
            if is_causal:
                return True, (8 if float(rng.random()) < 0.65 else 4)
            u = float(rng.random())
            if u < 0.35:
                return False, 16
            if u < 0.60:
                return False, 8
            if u < 0.85:
                return False, 4
            return False, 2
        if not self.mixed_views:
            return False, 16
        u = float(rng.random())
        if u < 0.35:
            return False, 16
        if u < 0.70:
            return False, 5
        if u < 0.85:
            return False, 8
        if u < 0.93:
            return False, 2
        return False, 1

    def _select_indices(self, n_total: int, n_views: int, rng: np.random.Generator) -> np.ndarray:
        if n_views >= n_total:
            return np.arange(n_total, dtype=np.int64)
        if n_views == 1:
            return np.asarray([int(rng.integers(0, n_total))], dtype=np.int64)
        # 50% contiguous sub-trajectory snippet (online nav prefix), 50% full-clip span (Habitat E0 episode)
        if n_views <= 8 and float(rng.random()) < 0.50:
            max_span = min(n_total, max(n_views, n_views * 2))
            span = int(rng.integers(n_views, max_span + 1))
            start = int(rng.integers(0, max(1, n_total - span + 1)))
            pos = np.linspace(start, start + span - 1, n_views).round().astype(np.int64)
            return np.clip(pos, 0, n_total - 1)
        edges = np.linspace(0, n_total, n_views + 1)
        chosen = []
        for i in range(n_views):
            lo = int(math.floor(edges[i]))
            hi = min(n_total, max(lo + 1, int(math.floor(edges[i + 1]))))
            chosen.append(int(rng.integers(lo, hi)))
        return np.asarray(chosen, dtype=np.int64)

    def __getitem__(self, idx: int) -> Dict[str, object]:
        return self.get_item_with_draw(idx, draw_id=0)

    def get_item_with_draw(self, idx: int, draw_id: int = 0) -> Dict[str, object]:
        rng = np.random.default_rng([self.seed + 7919, self.epoch, int(idx), int(draw_id)])
        rec = self.records[idx]
        clip_p = self.root / rec["clip_relpath"]

        with np.load(clip_p, allow_pickle=False) as z:
            rgb_all = z["rgb"]                      # [16, 280, 280, 3] uint8
            depth_all = z["depth_m"].astype(np.float32)  # [16, 280, 280]
            K_all = z["K"].astype(np.float64)       # [16, 3, 3]
            c2w_all = z["c2w"].astype(np.float64)   # [16, 4, 4]

        n_total = int(rgb_all.shape[0])
        is_causal, n_views = self._sample_mode_and_views(rng)
        sel = self._select_indices(n_total, n_views, rng)

        # Preserve exact rendered multi-FoV (55/72/90/105 deg): clean / physical mirror / reversal (NO zoom-in crop!)
        aug_mode = "clean"
        do_mirror = False
        do_reverse = False
        if self.enable_gauge_twins:
            u = float(rng.random())
            if u < 0.65:
                aug_mode = "clean"
            elif u < 0.85:
                aug_mode = "mirror"
                do_mirror = True
            else:
                aug_mode = "reversal"
                do_reverse = True

        if do_reverse and n_views > 1:
            sel = sel[::-1].copy()

        rgb_sel = rgb_all[sel]           # [N, H, W, 3] uint8
        depth_sel = depth_all[sel]       # [N, H, W] float32
        K_sel = K_all[sel].copy()        # [N, 3, 3] float64
        c2w_sel = c2w_all[sel]           # [N, 4, 4] float64
        vm_sel = np.isfinite(c2w_sel).all(axis=(1, 2)) & np.isfinite(K_sel).all(axis=(1, 2))
        src_h, src_w = int(depth_sel.shape[1]), int(depth_sel.shape[2])

        R_c2w = c2w_sel[:, :3, :3]
        t_c2w = c2w_sel[:, :3, 3]
        R_w2c = np.swapaxes(R_c2w, -1, -2)
        t_w2c = -np.einsum("nij,nj->ni", R_w2c, t_c2w)

        z_world = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        grav_cam = np.einsum("nij,j->ni", R_w2c, z_world)
        grav_cam = grav_cam / np.linalg.norm(grav_cam, axis=-1, keepdims=True).clip(min=1e-7)

        rot_t = torch.from_numpy(R_w2c.astype(np.float32)).unsqueeze(0)
        trans_t = torch.from_numpy(t_w2c.astype(np.float32)).unsqueeze(0)
        grav_t = torch.from_numpy(grav_cam.astype(np.float32)).unsqueeze(0)
        rot_canon, trans_canon = compute_gravity_leveled_poses(rot_t, trans_t, grav_t[:, 0])
        rot_gt = rot_canon.squeeze(0)
        trans_gt = trans_canon.squeeze(0)
        gravity_gt = grav_t.squeeze(0)

        if do_mirror:
            rgb_sel = np.ascontiguousarray(rgb_sel[:, :, ::-1, :])
            depth_sel = np.ascontiguousarray(depth_sel[:, :, ::-1])
            K_sel[:, 0, 2] = float(src_w) - K_sel[:, 0, 2]
            M = torch.diag(torch.tensor([-1.0, 1.0, 1.0], dtype=torch.float32))
            rot_gt = M @ rot_gt @ M
            trans_gt = torch.einsum("ij,nj->ni", M, trans_gt)
            gravity_gt = torch.einsum("ij,nj->ni", M, gravity_gt)

        fx_w = np.clip(np.abs(K_sel[:, 0, 0]) / float(src_w), 0.1, 10.0)
        fy_h = np.clip(np.abs(K_sel[:, 1, 1]) / float(src_h), 0.1, 10.0)
        log_fx_w_gt = torch.from_numpy(np.log(fx_w).astype(np.float32))
        log_fy_h_gt = torch.from_numpy(np.log(fy_h).astype(np.float32))

        depth_fine, depth_valid = _masked_downsample_depth(depth_sel, self.grid_h, self.grid_w)
        depth_gt = torch.from_numpy(depth_fine)
        depth_valid_t = torch.from_numpy(depth_valid) & torch.from_numpy(vm_sel)[:, None, None]
        out_h, out_w = self.grid_h * 14, self.grid_w * 14
        depth_gt_hi, depth_valid_hi = _resize_depth_hi(depth_sel, vm_sel, out_h=out_h, out_w=out_w)

        K_fine = torch.from_numpy(_scale_intrinsics(K_sel, src_h, src_w, self.grid_h, self.grid_w))
        K_merged = torch.from_numpy(_scale_intrinsics(K_sel, src_h, src_w, self.hm, self.wm))

        plucker_gt = compute_plucker_rays(K_merged, rot_gt, trans_gt, self.hm, self.wm)
        pmap_gt = unproject_depth(depth_gt, K_fine, rot_gt, trans_gt)
        pmap_gt = torch.where(depth_valid_t.unsqueeze(-1), pmap_gt, torch.zeros_like(pmap_gt))

        rgb_t = torch.from_numpy(rgb_sel.astype(np.float32) / 255.0).permute(0, 3, 1, 2).contiguous()
        if rgb_t.shape[-2:] != (out_h, out_w):
            rgb_t = F.interpolate(rgb_t, size=(out_h, out_w), mode="bilinear", align_corners=False)
        m = torch.tensor(IMAGENET_MEAN, dtype=torch.float32).view(1, 3, 1, 1)
        s = torch.tensor(IMAGENET_STD, dtype=torch.float32).view(1, 3, 1, 1)
        rgb_da3 = (rgb_t - m) / s

        return {
            "rgb_da3": rgb_da3,
            "depth_gt": depth_gt,
            "depth_valid": depth_valid_t,
            "depth_gt_hi": depth_gt_hi,
            "depth_valid_hi": depth_valid_hi,
            "rot_gt": rot_gt,
            "trans_gt": trans_gt,
            "gravity_gt": gravity_gt,
            "log_fx_w_gt": log_fx_w_gt,
            "log_fy_h_gt": log_fy_h_gt,
            "K_fine": K_fine,
            "K_merged": K_merged,
            "plucker_gt": plucker_gt,
            "pmap_gt": pmap_gt,
            "timestamps": torch.arange(n_views, dtype=torch.float32),
            "is_causal": torch.tensor(1.0 if is_causal else 0.0, dtype=torch.float32),
            "metric_scale_locked": torch.tensor(1.0, dtype=torch.float32),
            "use_da3_teacher": torch.tensor(0.0, dtype=torch.float32),
            "view_mask": torch.from_numpy(vm_sel.astype(bool)),
            "capture_id": f"mp3d/{rec['scene_id']}_ep{rec['episode_id']}_fov{int(round(rec['hfov_deg']))}",
            "room_id": str(rec["scene_id"]),
            "dataset": "hab_multifov_train",
            "aug_mode": aug_mode,
            "n_views": int(n_views),
        }


class BalancedMultiSourceDataset(Dataset):
    """Dataset-balanced deterministic schedule across K1 datasets and optional multi-FoV MP3D train clips."""

    def __init__(
        self,
        k1_ds: Stage1BGaugeTwinK1Dataset,
        mp3d_ds: Optional[MultiFovMP3DTrainDataset] = None,
        mp3d_prob: float = 0.28,
        seed: int = 42,
    ) -> None:
        super().__init__()
        self.k1_ds = k1_ds
        self.mp3d_ds = mp3d_ds
        self.seed = int(seed)
        self.epoch = 0

        # Group K1 indices by dataset name
        self.k1_groups: Dict[str, List[int]] = {}
        for i, rec in enumerate(k1_ds.records):
            self.k1_groups.setdefault(rec.dataset, []).append(i)

        k1_total_prob = 1.0 - float(mp3d_prob) if mp3d_ds is not None else 1.0
        # Target K1 ratios: slightly emphasize scannet & scannetpp while keeping strong arkitscenes coverage
        # Default with mp3d_prob=0.28 -> arkitscenes=0.26, scannet=0.23, scannetpp=0.23, hab_multifov_train=0.28
        raw_k1_weights = {"arkitscenes": 0.26, "scannet": 0.23, "scannetpp": 0.23}
        self.group_names: List[str] = []
        self.group_probs: List[float] = []
        k1_names = sorted(self.k1_groups.keys())
        k1_w = [raw_k1_weights.get(n, 0.23) for n in k1_names]
        k1_w_sum = sum(k1_w)
        for n, w in zip(k1_names, k1_w):
            self.group_names.append(n)
            self.group_probs.append(k1_total_prob * (w / k1_w_sum))
        if mp3d_ds is not None:
            self.group_names.append("hab_multifov_train")
            self.group_probs.append(float(mp3d_prob))

        self.epoch_len = len(k1_ds) + (len(mp3d_ds) if mp3d_ds is not None else 0)
        self.schedule: List[Tuple[str, int, int]] = []
        self.set_epoch(0)

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)
        self.k1_ds.set_epoch(epoch)
        if self.mp3d_ds is not None:
            self.mp3d_ds.set_epoch(epoch)

        rng = np.random.default_rng([self.seed + 31337, self.epoch])
        counts = [int(round(p * self.epoch_len)) for p in self.group_probs]
        diff = self.epoch_len - sum(counts)
        if diff != 0:
            counts[0] += diff

        slots: List[Tuple[str, int, int]] = []
        for gname, cnt in zip(self.group_names, counts):
            pool = list(range(len(self.mp3d_ds))) if gname == "hab_multifov_train" else list(self.k1_groups[gname])
            # Draw via shuffled full passes so every clip in the group is visited evenly, with unique draw_id
            drawn: List[int] = []
            while len(drawn) < cnt:
                perm = rng.permutation(pool).tolist()
                drawn.extend(perm)
            drawn = drawn[:cnt]
            seen_cnt: Dict[int, int] = {}
            for idx in drawn:
                d_id = seen_cnt.get(idx, 0)
                seen_cnt[idx] = d_id + 1
                slots.append((gname, int(idx), int(d_id)))

        order = rng.permutation(len(slots))
        self.schedule = [slots[int(i)] for i in order]

    def __len__(self) -> int:
        return len(self.schedule)

    def __getitem__(self, slot_idx: int) -> Dict[str, object]:
        gname, idx, draw_id = self.schedule[slot_idx]
        if gname == "hab_multifov_train":
            assert self.mp3d_ds is not None
            return self.mp3d_ds.get_item_with_draw(idx, draw_id=draw_id)
        return self.k1_ds.get_item_with_draw(idx, draw_id=draw_id)


def build_deployable_state_dict(
    trunk: ArmCPretrainedTrunk,
    depth_head: NativeMetricDepthHead,
    pose_head: NativePoseScaleGravityHead,
) -> Dict[str, torch.Tensor]:
    """Extract deployable Stage-1B delta state dict with ZERO `da3_metric` tensors."""
    sd: Dict[str, torch.Tensor] = {}
    trunk_prefixes = (
        "da3.cam_dec.",
        "da3.backbone.pretrained.norm.",
        "da3.backbone.pretrained.blocks.36.",
        "da3.backbone.pretrained.blocks.37.",
        "da3.backbone.pretrained.blocks.38.",
        "da3.backbone.pretrained.blocks.39.",
    )
    for k, v in trunk.state_dict().items():
        if "da3_metric" in k:
            continue
        if any(k.startswith(pfx) for pfx in trunk_prefixes) or "lora_" in k:
            sd[k] = v.detach().cpu().clone()
    for k, v in depth_head.state_dict().items():
        sd[f"depth_head.{k}"] = v.detach().cpu().clone()
    for k, v in pose_head.state_dict().items():
        sd[f"pose_head.{k}"] = v.detach().cpu().clone()

    bad = [k for k in sd.keys() if "da3_metric" in k]
    if bad:
        raise RuntimeError(f"Refusing to export da3_metric keys: {bad[:5]}")
    return sd


def compute_selection_score(k1_res: Dict[str, Any], hab_res: Dict[str, Any], verdict: Dict[str, Any]) -> float:
    """Balanced scalar selection score prioritizing G1 gates, then equal-weight K1 + Habitat E0."""
    ov = k1_res["overall"]
    hf = hab_res["fovfix"]
    hr = hab_res["raw"]
    g1_bonus = 100.0 if verdict["overall_g1_pass"] else 0.0
    k1_gates_passed = sum(1 for v in verdict["k1_gates"].values() if v)
    hab_gates_passed = sum(1 for v in verdict["habitat_e0_fovfix_gates"].values() if v)
    raw_gates_passed = sum(1 for v in verdict["habitat_e0_raw_gates"].values() if v)

    score = (
        g1_bonus
        + 5.0 * k1_gates_passed
        + 5.0 * hab_gates_passed
        + 1.5 * raw_gates_passed
        + 25.0 * float(ov["delta1"])
        - 20.0 * float(ov["absrel"])
        - 10.0 * float(ov["si_absrel"])
        - 0.25 * float(ov["rot_med_deg"])
        - 0.25 * float(ov["trans_dir_med_deg"])
        - 0.30 * float(ov["gravity_err_deg"])
        - 0.20 * float(ov["fov_rel_err_pct"])
        + 8.0 * float(hf["delta1"])
        + 7.0 * float(hr["delta1"])
        - 8.0 * float(hf["abs_rel"])
        - 7.0 * float(hr["abs_rel"])
        - 10.0 * float(hf["si_abs_rel"])
        - 3.0 * float(hf["leg_err_m"])
        - 2.0 * float(hr["leg_err_m"])
    )
    return float(score)


def compute_two_sided_focal_equivariance_loss(
    depth_head: NativeMetricDepthHead,
    patch_tokens: torch.Tensor,
    z_rel: torch.Tensor,
    z_rel_conf: torch.Tensor,
    log_fx_w_pred: torch.Tensor,
    log_fy_h_pred: torch.Tensor,
    base_depth_out: GeoDepthOutput,
    grid_hw: Tuple[int, int],
    view_mask: torch.Tensor,
) -> Tuple[torch.Tensor, Dict[str, float]]:
    """Two-sided L1 pinhole focal-equivariance + aspect-invariance loss across 32 deg - 105 deg HFOV.

    Evaluates BOTH a wide shift (`target_lfx in [-0.95, -0.45]`, covering Habitat 90 deg at -0.693)
    and a narrow shift (`target_lfx in [+0.05, +0.55]`), with independent aspect jitter
    `d_aspect in [-0.30, +0.30]`, enforcing:
      log z0(patch, log_fx + dx, log_fy + dx + d_aspect) = log z0(patch, log_fx, log_fy) + dx
    """
    bsz = log_fx_w_pred.shape[0]
    device = log_fx_w_pred.device
    lfx_base = log_fx_w_pred.detach().float()
    lfy_base = log_fy_h_pred.detach().float()
    lfx_clip_mean = lfx_base.mean(dim=1)  # [B]

    total = lfx_base.new_zeros(())
    gamma_errs: List[float] = []
    shape_errs: List[float] = []

    for lo, hi in ((-0.95, -0.45), (0.05, 0.55)):
        target_lfx = torch.empty((bsz,), device=device).uniform_(lo, hi)
        dx = (target_lfx - lfx_clip_mean).clamp(-1.35, 1.0)
        d_aspect = torch.empty((bsz,), device=device).uniform_(-0.30, 0.30)

        lfx_sh = (lfx_base + dx[:, None]).clamp(-1.5, 1.5)
        dx_eff = (lfx_sh - lfx_base).mean(dim=1)
        lfy_sh = (lfy_base + dx_eff[:, None] + d_aspect[:, None]).clamp(-1.5, 1.5)

        sh_out, _ = depth_head(
            patch_tokens=patch_tokens.detach(),
            z_rel=z_rel.detach(),
            z_rel_conf=z_rel_conf.detach(),
            log_fx_w_pred=lfx_sh,
            log_fy_h_pred=lfy_sh,
            grid_hw=grid_hw,
            view_mask=view_mask,
            streaming_causal=False,
        )
        gamma_diff = sh_out.log_gamma_scene.float() - base_depth_out.log_gamma_scene.detach().float()
        l_gamma = F.l1_loss(gamma_diff, dx_eff)
        l_shape = F.l1_loss(sh_out.d_shape.float(), base_depth_out.d_shape.detach().float())
        l_mu = F.l1_loss(sh_out.mu_view.float(), base_depth_out.mu_view.detach().float())
        total = total + 0.5 * (2.5 * l_gamma + 0.5 * l_shape + 0.5 * l_mu)
        gamma_errs.append(float(l_gamma.detach().item()))
        shape_errs.append(float(l_shape.detach().item()))

    return total, {
        "equiv_total": float(total.detach().item()),
        "equiv_gamma": float(np.mean(gamma_errs)),
        "equiv_shape": float(np.mean(shape_errs)),
    }


def compute_direct_metric_depth_loss(
    zK: torch.Tensor,
    log_zK: torch.Tensor,
    depth_gt: torch.Tensor,
    gt_valid: torch.Tensor,
) -> Tuple[torch.Tensor, Dict[str, float]]:
    """Direct unweighted metric log-L1 + clip & per-view scale L1 + AbsRel (supervises EVERY causal prefix!)."""
    m = gt_valid.float()
    m_sum = m.sum(dim=(1, 2, 3)).clamp_min(1.0)
    safe_gt = torch.where(gt_valid, depth_gt.float(), torch.ones_like(depth_gt, dtype=torch.float32)).clamp(min=0.05)
    log_gt = torch.log(safe_gt)

    diff_log = (log_zK.float() - log_gt) * m
    # 1. Per-pixel log-depth L1
    l_log_l1 = (diff_log.abs().sum(dim=(1, 2, 3)) / m_sum).mean()
    # 2. Per-clip AND per-view scene-scale L1 (prevents prefix cancellation in causal mode; supervises N=1..N!)
    clip_scale_err = (diff_log.sum(dim=(1, 2, 3)) / m_sum).abs().mean()
    v_sum = m.sum(dim=(2, 3))  # [B, N]
    v_has = (v_sum >= 8.0).float()
    view_scale_err = ((diff_log.sum(dim=(2, 3)) / v_sum.clamp_min(1.0)).abs() * v_has).sum() / v_has.sum().clamp_min(1.0)
    # 3. Direct AbsRel on valid pixels
    absrel_pix = ((zK.float() - safe_gt).abs() / safe_gt.clamp_min(0.10)) * m
    l_absrel = (absrel_pix.sum(dim=(1, 2, 3)) / m_sum).mean()

    total = 2.5 * l_log_l1 + 1.5 * clip_scale_err + 1.5 * view_scale_err + 1.5 * l_absrel
    return total, {
        "direct_log_l1": float(l_log_l1.detach().item()),
        "direct_scale_l1": float(clip_scale_err.detach().item()),
        "direct_view_scale_l1": float(view_scale_err.detach().item()),
        "direct_absrel": float(l_absrel.detach().item()),
    }


def compute_highres_zhi_loss(
    z_hi_zK: torch.Tensor,
    depth_gt_hi: torch.Tensor,
    gt_valid_hi: torch.Tensor,
) -> Tuple[torch.Tensor, Dict[str, float]]:
    """Direct 280x280 high-res native metric + per-view SI-log-L1 loss on DualDPT-guided `z_hi`."""
    m = gt_valid_hi.float()
    m_sum = m.sum(dim=(1, 2, 3)).clamp_min(1.0)
    safe_gt = torch.where(gt_valid_hi, depth_gt_hi.float(), torch.ones_like(depth_gt_hi, dtype=torch.float32)).clamp(min=0.05)
    log_gt = torch.log(safe_gt)
    log_zh = torch.log(z_hi_zK.float().clamp(min=0.05, max=25.0))

    diff = (log_zh - log_gt) * m
    l_log = (diff.abs().sum(dim=(1, 2, 3)) / m_sum).mean()

    v_sum = m.sum(dim=(2, 3))  # [B, N]
    v_has = (v_sum >= 64.0).float()
    v_mean = diff.sum(dim=(2, 3)) / v_sum.clamp_min(1.0)  # [B, N]
    l_vscale = (v_mean.abs() * v_has).sum() / v_has.sum().clamp_min(1.0)

    # Per-view scale-invariant log-L1 directly sharpens high-res DualDPT boundaries & crushes SI-AbsRel!
    si_diff = (diff - v_mean[:, :, None, None]) * m
    l_si = ((si_diff.abs().sum(dim=(2, 3)) / v_sum.clamp_min(1.0)) * v_has).sum() / v_has.sum().clamp_min(1.0)

    absrel_pix = ((z_hi_zK.float() - safe_gt).abs() / safe_gt.clamp_min(0.10)) * m
    l_ar = (absrel_pix.sum(dim=(1, 2, 3)) / m_sum).mean()

    total = 1.5 * l_log + 1.5 * l_vscale + 2.0 * l_si + 1.0 * l_ar
    return total, {
        "zhi_loss": float(total.detach().item()),
        "zhi_si_l1": float(l_si.detach().item()),
        "zhi_absrel": float(l_ar.detach().item()),
    }


def _eval_depth_metrics_np(d_pred: np.ndarray, d_gt: np.ndarray, min_d: float = 0.05, max_d: float = 25.0) -> Dict[str, float]:
    valid = np.isfinite(d_gt) & (d_gt > min_d) & (d_gt < max_d) & np.isfinite(d_pred) & (d_pred > 1e-3)
    if int(np.sum(valid)) < 32:
        return {}
    p = d_pred[valid].astype(np.float64)
    g = d_gt[valid].astype(np.float64)
    r = p / g
    s_med = float(np.median(g / p))
    p_si = p * s_med
    return {
        "med_ratio": float(np.median(r)),
        "absrel": float(np.mean(np.abs(p - g) / g)),
        "si_absrel": float(np.mean(np.abs(p_si - g) / g)),
        "delta1": float(np.mean(np.maximum(r, 1.0 / np.clip(r, 1e-6, None)) < 1.25)),
    }


@torch.no_grad()
def evaluate_train_dev_bundle(
    trunk: ArmCPretrainedTrunk,
    depth_head: NativeMetricDepthHead,
    pose_head: NativePoseScaleGravityHead,
    k1_dev_records: Sequence[CaptureRecord],
    hab_dev_rows: Sequence[Dict[str, Any]],
    hab_root: Optional[Path],
    device: torch.device,
    grid_size: int = 20,
) -> Dict[str, Any]:
    """Strict train-derived model-selection eval on room-disjoint K1 `train_dev` + scene-disjoint `hab_train_dev`.

    Evaluates BOTH bidirectional (`16v`, `8v`) AND timestamp-causal (`8v`, `N=5`), BOTH `z_final` (20x20)
    AND `z_hi` (280x280), with ZERO access to `K1-heldout` or `Habitat 90 deg E0`.
    """
    from spatial_v2.eval_stage1a import compute_clip_geometry_metrics

    trunk.eval()
    depth_head.eval()
    pose_head.eval()
    out_h, out_w = grid_size * 14, grid_size * 14

    def _agg(rows: List[Dict[str, float]]) -> Dict[str, float]:
        if not rows:
            return {}
        keys = [k for k in rows[0].keys() if isinstance(rows[0][k], (int, float))]
        return {k: round(float(np.mean([r[k] for r in rows if math.isfinite(r[k])])), 5) for k in keys}

    k1_b16_rows: List[Dict[str, float]] = []
    k1_b8_rows: List[Dict[str, float]] = []
    k1_c8_rows: List[Dict[str, float]] = []
    sel8 = [0, 2, 4, 6, 8, 10, 12, 14]
    ts8 = torch.arange(8, dtype=torch.float32, device=device).unsqueeze(0)

    for rec in k1_dev_records:
        with np.load(rec.gt_path, allow_pickle=False) as z:
            depth_all = z["depth"].astype(np.float32)
            K_all = z["K_frames"].copy() if "K_frames" in z.files else np.broadcast_to(z["K"], (32, 3, 3)).copy()
            c2w_all = z["c2w"].astype(np.float64)
            valid_all = z["valid"].astype(bool)
        finite_pose = np.isfinite(c2w_all).all(axis=(1, 2)) & np.isfinite(K_all).all(axis=(1, 2))
        sel16 = np.linspace(0, len(valid_all) - 1, 16).round().astype(np.int64)
        depth_sel = depth_all[sel16]
        K_sel = K_all[sel16].astype(np.float64)
        c2w_sel = c2w_all[sel16]
        vm_sel = (valid_all & finite_pose)[sel16]
        src_h, src_w = int(depth_sel.shape[1]), int(depth_sel.shape[2])

        R_w2c = np.swapaxes(c2w_sel[:, :3, :3], -1, -2)
        t_w2c = -np.einsum("nij,nj->ni", R_w2c, c2w_sel[:, :3, 3])
        grav_cam = np.einsum("nij,j->ni", R_w2c, np.array([0.0, 0.0, 1.0]))
        grav_cam = grav_cam / np.linalg.norm(grav_cam, axis=-1, keepdims=True).clip(min=1e-7)
        rot_c, trans_c = compute_gravity_leveled_poses(
            torch.from_numpy(R_w2c.astype(np.float32)).unsqueeze(0),
            torch.from_numpy(t_w2c.astype(np.float32)).unsqueeze(0),
            torch.from_numpy(grav_cam.astype(np.float32)).unsqueeze(0)[:, 0],
        )
        rot_gt = rot_c.squeeze(0)
        trans_gt = trans_c.squeeze(0)
        grav_gt = torch.from_numpy(grav_cam.astype(np.float32))
        log_fx_gt = torch.from_numpy(np.log(np.clip(np.abs(K_sel[:, 0, 0]) / float(src_w), 0.1, 10.0)).astype(np.float32))
        d_fine, d_val = _masked_downsample_depth(depth_sel, grid_size, grid_size)
        d_gt = torch.from_numpy(d_fine)
        d_val_t = torch.from_numpy(d_val) & torch.from_numpy(vm_sel)[:, None, None]
        d_hi_gt, d_hi_val = _resize_depth_hi(depth_sel, vm_sel, out_h, out_w)
        vm_t = torch.from_numpy(vm_sel)

        frame_paths = [rec.anchor_frame_paths[int(i)] for i in sel16]
        rgb16 = _load_rgb_cropped_tensor(frame_paths, out_h=out_h, out_w=out_w).unsqueeze(0).to(device)
        vm16_d = vm_t.unsqueeze(0).to(device)

        # 16v bidir
        t16 = trunk(rgb16, streaming_causal=False, attention_mode="bidirectional", view_mask=vm16_d)
        g16 = pose_head(t16, depth_head, K_supplied=None, view_mask=vm16_d, streaming_causal=False)
        m16 = compute_clip_geometry_metrics(
            g16.pose_out.rot_canon[0], g16.pose_out.trans_canon[0], g16.z_final[0],
            g16.pose_out.gravity[0], g16.pose_out.log_fx_w[0],
            rot_gt, trans_gt, d_gt, d_val_t, grav_gt, log_fx_gt, view_mask=vm_t,
        )
        if g16.z_hi is not None:
            m_hi = _eval_depth_metrics_np(g16.z_hi[0].cpu().numpy(), d_hi_gt.numpy())
            for k_hi, v_hi in m_hi.items():
                m16[f"zhi_{k_hi}"] = v_hi
        k1_b16_rows.append(m16)

        # 8v bidir vs 8v timestamp-causal
        rgb8 = rgb16[:, sel8]
        vm8_d = vm16_d[:, sel8]
        vm8_c = vm_t[sel8]
        t8b = trunk(rgb8, streaming_causal=False, attention_mode="bidirectional", view_mask=vm8_d)
        g8b = pose_head(t8b, depth_head, K_supplied=None, view_mask=vm8_d, streaming_causal=False)
        m8b = compute_clip_geometry_metrics(
            g8b.pose_out.rot_canon[0], g8b.pose_out.trans_canon[0], g8b.z_final[0],
            g8b.pose_out.gravity[0], g8b.pose_out.log_fx_w[0],
            rot_gt[sel8], trans_gt[sel8], d_gt[sel8], d_val_t[sel8], grav_gt[sel8], log_fx_gt[sel8], view_mask=vm8_c,
        )
        if g8b.z_hi is not None:
            m_hi = _eval_depth_metrics_np(g8b.z_hi[0].cpu().numpy(), d_hi_gt[sel8].numpy())
            for k_hi, v_hi in m_hi.items():
                m8b[f"zhi_{k_hi}"] = v_hi
        k1_b8_rows.append(m8b)

        t8c = trunk(rgb8, streaming_causal=True, attention_mode="timestamp_causal", timestamps=ts8, view_mask=vm8_d)
        g8c = pose_head(t8c, depth_head, K_supplied=None, view_mask=vm8_d, streaming_causal=True)
        m8c = compute_clip_geometry_metrics(
            g8c.pose_out.rot_canon[0], g8c.pose_out.trans_canon[0], g8c.z_final[0],
            g8c.pose_out.gravity[0], g8c.pose_out.log_fx_w[0],
            rot_gt[sel8], trans_gt[sel8], d_gt[sel8], d_val_t[sel8], grav_gt[sel8], log_fx_gt[sel8], view_mask=vm8_c,
        )
        if g8c.z_hi is not None:
            m_hi = _eval_depth_metrics_np(g8c.z_hi[0].cpu().numpy(), d_hi_gt[sel8].numpy())
            for k_hi, v_hi in m_hi.items():
                m8c[f"zhi_{k_hi}"] = v_hi
        k1_c8_rows.append(m8c)

    hab_b5_raw, hab_b5_fix, hab_c5_raw, hab_c5_fix = [], [], [], []
    hab_90_hfovs: List[float] = []
    sel5 = [0, 4, 8, 12, 15]
    ts5 = torch.arange(5, dtype=torch.float32, device=device).unsqueeze(0)
    m_im = torch.tensor(IMAGENET_MEAN, dtype=torch.float32).view(1, 3, 1, 1)
    s_im = torch.tensor(IMAGENET_STD, dtype=torch.float32).view(1, 3, 1, 1)

    if hab_root is not None:
        for rec in hab_dev_rows:
            with np.load(hab_root / rec["clip_relpath"], allow_pickle=False) as z:
                rgb_s = z["rgb"][sel5]
                d_s = z["depth_m"][sel5].astype(np.float32)
                K_s = z["K"][sel5].astype(np.float64)
            src_h, src_w = int(d_s.shape[1]), int(d_s.shape[2])
            rgb_t = torch.from_numpy(rgb_s.astype(np.float32) / 255.0).permute(0, 3, 1, 2).contiguous()
            if rgb_t.shape[-2:] != (out_h, out_w):
                rgb_t = F.interpolate(rgb_t, size=(out_h, out_w), mode="bilinear", align_corners=False)
            rgb5 = ((rgb_t - m_im) / s_im).unsqueeze(0).to(device)
            K5_fine = torch.from_numpy(_scale_intrinsics(K_s, src_h, src_w, grid_size, grid_size)).unsqueeze(0).to(device)
            hfov_gt = float(rec["hfov_deg"])

            for is_c, out_raw, out_fix in ((False, hab_b5_raw, hab_b5_fix), (True, hab_c5_raw, hab_c5_fix)):
                tt = trunk(
                    rgb5,
                    streaming_causal=is_c,
                    attention_mode=("timestamp_causal" if is_c else "bidirectional"),
                    timestamps=(ts5 if is_c else None),
                )
                gr = pose_head(tt, depth_head, K_supplied=None, streaming_causal=is_c)
                gf = pose_head(tt, depth_head, K_supplied=K5_fine, K_ref_hw=(grid_size, grid_size), streaming_causal=is_c)
                if (not is_c) and abs(hfov_gt - 90.0) < 1.0:
                    fx_pred = torch.exp(gr.pose_out.log_fx_w[0]).cpu().numpy()
                    hab_90_hfovs.extend(np.degrees(2.0 * np.arctan(0.5 / np.clip(fx_pred, 1e-3, 10.0))).tolist())

                for g_out, bucket in ((gr, out_raw), (gf, out_fix)):
                    d_up = F.interpolate(g_out.z_final[0].unsqueeze(1), size=(src_h, src_w), mode="bilinear", align_corners=False).squeeze(1).cpu().numpy()
                    row = _eval_depth_metrics_np(d_up, d_s, min_d=0.3, max_d=10.0)
                    if g_out.z_hi is not None:
                        z_hi_np = g_out.z_hi[0].cpu().numpy()
                        r_hi = _eval_depth_metrics_np(z_hi_np, d_s, min_d=0.3, max_d=10.0)
                        for k_hi, v_hi in r_hi.items():
                            row[f"zhi_{k_hi}"] = v_hi
                    if row:
                        bucket.append(row)

    k1_b16 = _agg(k1_b16_rows)
    k1_b8 = _agg(k1_b8_rows)
    k1_c8 = _agg(k1_c8_rows)
    return {
        "k1_train_dev": {
            "num_clips": len(k1_b16_rows),
            "bidir_16v": k1_b16,
            "bidir_8v": k1_b8,
            "causal_8v": k1_c8,
            "delta_8v_causal_minus_bidir": {
                "d1_pp": round((k1_c8.get("delta1", 0.0) - k1_b8.get("delta1", 0.0)) * 100.0, 3),
                "zhi_d1_pp": round((k1_c8.get("zhi_delta1", 0.0) - k1_b8.get("zhi_delta1", 0.0)) * 100.0, 3),
                "rot_deg": round(k1_c8.get("rot_med_deg", 0.0) - k1_b8.get("rot_med_deg", 0.0), 3),
            },
        },
        "hab_train_dev": {
            "num_clips": len(hab_dev_rows),
            "pred_hfov_90_median": round(float(np.median(hab_90_hfovs)), 2) if hab_90_hfovs else float("nan"),
            "bidir_5v_raw": _agg(hab_b5_raw),
            "bidir_5v_fovfix": _agg(hab_b5_fix),
            "causal_5v_raw": _agg(hab_c5_raw),
            "causal_5v_fovfix": _agg(hab_c5_fix),
        },
    }


def compute_train_dev_selection_score(td_res: Dict[str, Any]) -> float:
    """Strict train-derived selection score balancing K1 bidir + K1 causal + Hab multi-FoV bidir/causal + z_hi."""
    b16 = td_res["k1_train_dev"]["bidir_16v"]
    b8 = td_res["k1_train_dev"]["bidir_8v"]
    c8 = td_res["k1_train_dev"]["causal_8v"]
    hb_r = td_res["hab_train_dev"]["bidir_5v_raw"]
    hb_f = td_res["hab_train_dev"]["bidir_5v_fovfix"]
    hc_f = td_res["hab_train_dev"]["causal_5v_fovfix"]
    hfov90 = float(td_res["hab_train_dev"].get("pred_hfov_90_median", 90.0))

    d1_gap = max(0.0, float(b8["delta1"]) - float(c8["delta1"]))
    rot_gap = max(0.0, float(c8["rot_med_deg"]) - float(b8["rot_med_deg"]))
    hfov_err = abs(hfov90 - 90.0) if math.isfinite(hfov90) else 0.0

    score = (
        # K1 16v bidir quality (z_final + z_hi + pose/grav/FoV)
        20.0 * float(b16["delta1"])
        + 10.0 * float(b16.get("zhi_delta1", b16["delta1"]))
        - 15.0 * float(b16["absrel"])
        - 10.0 * float(b16.get("zhi_si_absrel", b16["si_absrel"]))
        - 0.25 * float(b16["rot_med_deg"])
        - 0.30 * float(b16["gravity_err_deg"])
        - 0.25 * float(b16["fov_rel_err_pct"])
        # K1 8v causal quality + explicit causal-vs-bidir parity reward
        + 18.0 * float(c8["delta1"])
        + 8.0 * float(c8.get("zhi_delta1", c8["delta1"]))
        - 12.0 * float(c8["absrel"])
        - 0.25 * float(c8["rot_med_deg"])
        - 15.0 * d1_gap
        - 0.30 * rot_gap
    )
    if hb_f and hc_f:
        score += (
            10.0 * float(hb_f.get("zhi_delta1", hb_f["delta1"]))
            + 8.0 * float(hb_r.get("zhi_delta1", hb_r["delta1"]))
            + 10.0 * float(hc_f.get("zhi_delta1", hc_f["delta1"]))
            - 10.0 * float(hb_f.get("zhi_absrel", hb_f["absrel"]))
            - 10.0 * float(hc_f.get("zhi_absrel", hc_f["absrel"]))
            - 12.0 * float(hb_f.get("zhi_si_absrel", hb_f["si_absrel"]))
            - 0.20 * hfov_err
        )
    return float(score)


def compute_da3_teacher_distill_loss(
    depth_out_zK: GeoDepthOutput,
    da3_metric_depth: torch.Tensor,
    log_fx_w_base: torch.Tensor,
    log_fy_h_base: torch.Tensor,
    log_fx_w_gt: torch.Tensor,
    log_fy_h_gt: torch.Tensor,
    depth_gt: torch.Tensor,
    gt_valid: torch.Tensor,
    view_mask: torch.Tensor,
) -> Tuple[torch.Tensor, Dict[str, float]]:
    """0.5*(fx+fy)-consistent frozen `da3_metric` distillation on GT holes + dense SI shape."""
    # Rescale da3_metric_depth using its exact 0.5*(fx+fy) focal convention, then median-align to GT
    f_base = 0.5 * (torch.exp(log_fx_w_base.detach().float()) + torch.exp(log_fy_h_base.detach().float()))
    f_gt = 0.5 * (torch.exp(log_fx_w_gt.float()) + torch.exp(log_fy_h_gt.float()))
    tea_ratio = (f_gt / f_base.clamp_min(1e-3)).clamp(0.4, 2.5)
    tea = (da3_metric_depth.detach().float() * tea_ratio[:, :, None, None]).clamp(0.05, 25.0)
    tea_valid = torch.isfinite(tea) & (tea > 0.05) & (tea < 25.0) & view_mask.bool()[:, :, None, None]

    bsz = tea.shape[0]
    aligned_list = []
    for b in range(bsz):
        both = gt_valid[b] & tea_valid[b]
        if int(both.sum().item()) >= 16:
            ratio = (depth_gt[b][both].float() / tea[b][both].clamp_min(1e-3)).clamp(0.4, 2.5)
            s_tea = torch.median(ratio).clamp(0.4, 2.5)
        else:
            s_tea = torch.ones((), device=tea.device, dtype=torch.float32)
        aligned_list.append((tea[b] * s_tea).clamp(0.05, 25.0))
    tea_aligned = torch.stack(aligned_list, dim=0)
    log_tea = torch.log(tea_aligned)

    # 1. Metric L1 log-depth on GT holes (pixels where GT RGB-D has missing sensor returns)
    hole_mask = (~gt_valid) & tea_valid
    n_holes = int(hole_mask.sum().item())
    if n_holes >= 8:
        hm = hole_mask.float()
        l_hole = ((depth_out_zK.log_depth.float() - log_tea).abs() * hm).sum() / hm.sum().clamp_min(1.0)
    else:
        l_hole = depth_out_zK.log_depth.new_zeros(())

    # 2. Dense scale-invariant L1 shape + inter-view consistency against da3_metric
    n_tea = int(tea_valid.sum().item())
    if n_tea >= 16:
        tm = tea_valid.float()
        tm_sum = tm.sum(dim=(1, 2, 3)).clamp_min(1.0)
        r = (depth_out_zK.d_shape.float() + depth_out_zK.mu_view.float()[:, :, None, None] - log_tea) * tm
        r_mean = (r.sum(dim=(1, 2, 3)) / tm_sum)[:, None, None, None]
        l_dense_si = ((r - r_mean).abs() * tm).sum(dim=(1, 2, 3)) / tm_sum
        l_dense_si = l_dense_si.mean()
    else:
        l_dense_si = depth_out_zK.log_depth.new_zeros(())

    total = 0.50 * l_hole + 0.40 * l_dense_si
    return total, {
        "tea_distill": float(total.detach().item()),
        "tea_hole_l1": float(l_hole.detach().item()),
        "tea_si_l1": float(l_dense_si.detach().item()),
        "tea_hole_px": float(n_holes),
    }


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Stage-1B Native Metric Geometry Distillation Trainer")
    p.add_argument("--da3-dir", type=str, default=DEFAULT_DA3_DIR)
    p.add_argument("--arm-c-delta", type=str, default=DEFAULT_ARM_C_DELTA)
    p.add_argument("--manifest", type=str, default=DEFAULT_MANIFEST_PATH)
    p.add_argument("--frames-root", type=str, default=DEFAULT_FRAMES_ROOT)
    p.add_argument("--excl-dir", type=str, default=DEFAULT_EXCL_DIR)
    p.add_argument("--habitat-npz", type=str, default=DEFAULT_HABITAT_E0_NPZ)
    p.add_argument("--habitat-meta", type=str, default=DEFAULT_HABITAT_E0_META)
    p.add_argument("--out-dir", type=str, required=True)
    p.add_argument("--num-views", type=int, default=16)
    p.add_argument("--no-mixed-views", action="store_true")
    p.add_argument("--grid-size", type=int, default=20)
    p.add_argument("--rope-max-coord", type=int, default=27)
    p.add_argument("--batch-size", type=int, default=1)
    p.add_argument("--grad-accum", type=int, default=4)
    p.add_argument("--max-steps", type=int, default=1500)
    p.add_argument("--eval-every", type=int, default=250)
    p.add_argument("--log-every", type=int, default=25)
    p.add_argument("--trunk-lr", type=float, default=1e-5)
    p.add_argument("--cam-dec-lr", type=float, default=5e-6)
    p.add_argument("--head-lr", type=float, default=3e-4)
    p.add_argument("--weight-decay", type=float, default=0.01)
    p.add_argument("--warmup-steps", type=int, default=50)
    p.add_argument("--max-grad-norm", type=float, default=1.0)
    p.add_argument("--l2sp-trunk", type=float, default=1e-3)
    p.add_argument("--w-decoupled-zk", type=float, default=0.8)
    p.add_argument("--w-direct-metric", type=float, default=1.0)
    p.add_argument("--w-focal-equiv", type=float, default=0.0)
    p.add_argument("--w-da3-distill", type=float, default=1.0)
    p.add_argument("--w-pose", type=float, default=1.5)
    p.add_argument("--w-gravity", type=float, default=1.0)
    p.add_argument("--w-fov", type=float, default=3.5)
    p.add_argument("--w-ray", type=float, default=0.4)
    p.add_argument("--w-pmap", type=float, default=0.5)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--num-workers", type=int, default=2)
    p.add_argument("--no-gauge-twins", action="store_true")
    p.add_argument("--resume", type=str, default=None, help="Resume Stage-1B checkpoint (.pt) cleanly")
    p.add_argument(
        "--init-weights",
        type=str,
        default=None,
        help="Warm-start model weights ONLY from a Stage-1B checkpoint (.pt) with fresh step=0 optimizer/schedule",
    )
    p.add_argument(
        "--resume-warmup-steps",
        type=int,
        default=20,
        help="Short LR ramp when resuming from a weights-only checkpoint without optimizer state",
    )
    p.add_argument(
        "--mp3d-manifest",
        type=str,
        default=None,
        help="Optional zero-leak multi-FoV Matterport3D train manifest.jsonl",
    )
    p.add_argument(
        "--mp3d-prob",
        type=float,
        default=0.28,
        help="Batch sampling probability for multi-FoV MP3D train clips (when --mp3d-manifest is set)",
    )
    p.add_argument(
        "--balanced-sampling",
        action="store_true",
        help="Use dataset-balanced sampling across arkitscenes, scannet, scannetpp, and optional hab_multifov_train",
    )
    p.add_argument(
        "--mixed-causal-prob",
        type=float,
        default=0.0,
        help="Probability of sampling timestamp-causal N={4,8} batch vs bidirectional N={2,4,8,16} (v5: 0.5)",
    )
    p.add_argument(
        "--w-zhi",
        type=float,
        default=0.0,
        help="Weight for direct 280x280 DualDPT-guided high-res metric depth z_hi supervision (v5: 0.6)",
    )
    p.add_argument(
        "--strict-train-dev",
        action="store_true",
        help="Hold out room-disjoint K1 train_dev + scene-disjoint hab_train_dev for selection; NEVER touch K1-heldout or Hab90 E0 during training",
    )
    p.add_argument(
        "--k1-split-manifest",
        type=str,
        default=DEFAULT_K1_SPLIT_MANIFEST,
        help="Canonical room-disjoint train/train_dev split manifest JSON (stage1b_mask_targets/split_manifest.json)",
    )
    p.add_argument(
        "--hab-dev-scenes",
        type=int,
        default=8,
        help="Number of unseen-safe MP3D train scenes reserved for hab_train_dev when --strict-train-dev is set",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()
    seed_everything(args.seed)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "train_log.jsonl"
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    if args.resume and args.init_weights:
        raise ValueError("Pass at most one of --resume and --init-weights.")

    # 1. Build leakage-verified K1 train (+ optional zero-leak multi-FoV MP3D train) & strict train_dev OR val datasets
    k1_fit_caps: Optional[set[str]] = None
    k1_dev_records: List[CaptureRecord] = []
    hab_dev_scenes: Optional[set[str]] = None
    hab_dev_rows: List[Dict[str, Any]] = []
    hab_root_dir: Optional[Path] = None

    if args.strict_train_dev:
        sm_path = Path(args.k1_split_manifest)
        if not sm_path.is_file():
            raise FileNotFoundError(f"Canonical K1 train_dev split manifest missing: {sm_path}")
        sm = json.loads(sm_path.read_text())
        k1_fit_caps = set(str(c) for c in sm["train_captures"])
        k1_dev_caps = set(str(c) for c in sm["train_dev_captures"])
        if k1_fit_caps & k1_dev_caps:
            raise RuntimeError("FATAL: K1 train_fit and train_dev captures overlap!")
        all_k1_tr, _, _, _ = build_clean_k1_splits(
            manifest_path=args.manifest, frames_root=args.frames_root, excl_dir=args.excl_dir
        )
        k1_dev_records = [r for r in all_k1_tr if r.canonical in k1_dev_caps]
        fit_rooms = {r.room for r in all_k1_tr if r.canonical in k1_fit_caps}
        dev_rooms = {r.room for r in k1_dev_records}
        if fit_rooms & dev_rooms:
            raise RuntimeError(f"FATAL: K1 train_fit and train_dev rooms overlap: {sorted(fit_rooms & dev_rooms)[:5]}")

        if args.mp3d_manifest:
            mpath = Path(args.mp3d_manifest)
            hab_root_dir = mpath.parent
            mp_all = [json.loads(l) for l in mpath.read_text().splitlines() if l.strip()]
            by_sc: Dict[str, List[Dict[str, Any]]] = {}
            for r in mp_all:
                by_sc.setdefault(str(r["scene_id"]), []).append(r)
            rng_sp = np.random.default_rng(20261128)
            multi_sc = sorted(
                s for s, rs in by_sc.items()
                if len(rs) >= 2 and any(int(round(float(x["hfov_deg"]))) == 90 for x in rs)
            )
            chosen_dev = set(rng_sp.permutation(multi_sc).tolist()[: int(args.hab_dev_scenes)])
            hab_dev_scenes = chosen_dev
            hab_dev_rows = [r for r in mp_all if str(r["scene_id"]) in chosen_dev]

    k1_train_ds = Stage1BGaugeTwinK1Dataset(
        manifest_path=args.manifest,
        frames_root=args.frames_root,
        excl_dir=args.excl_dir,
        num_views=args.num_views,
        mixed_views=not args.no_mixed_views,
        mixed_causal_prob=args.mixed_causal_prob,
        grid_h=args.grid_size,
        grid_w=args.grid_size,
        seed=args.seed,
        enable_gauge_twins=not args.no_gauge_twins,
        allowed_captures=k1_fit_caps,
    )
    mp3d_train_ds: Optional[MultiFovMP3DTrainDataset] = None
    if args.mp3d_manifest:
        mp3d_train_ds = MultiFovMP3DTrainDataset(
            manifest_jsonl=args.mp3d_manifest,
            habitat_meta=args.habitat_meta,
            excl_dir=args.excl_dir,
            grid_h=args.grid_size,
            grid_w=args.grid_size,
            mixed_views=not args.no_mixed_views,
            mixed_causal_prob=args.mixed_causal_prob,
            seed=args.seed,
            enable_gauge_twins=not args.no_gauge_twins,
            excluded_scenes=hab_dev_scenes,
        )
        if hab_dev_scenes is not None:
            tr_mp_sc = {str(r["scene_id"]) for r in mp3d_train_ds.records}
            if tr_mp_sc & hab_dev_scenes:
                raise RuntimeError("FATAL: hab_train and hab_train_dev scenes overlap!")
    use_balanced_loader = bool(args.balanced_sampling or mp3d_train_ds is not None)
    if use_balanced_loader:
        train_ds: Dataset = BalancedMultiSourceDataset(
            k1_ds=k1_train_ds,
            mp3d_ds=mp3d_train_ds,
            mp3d_prob=args.mp3d_prob,
            seed=args.seed,
        )
    else:
        train_ds = k1_train_ds

    val_ds: Optional[LocalK1CaptureDataset] = None
    val_loader: Optional[DataLoader] = None
    if not args.strict_train_dev:
        val_ds = LocalK1CaptureDataset(
            split="val",
            num_views=args.num_views,
            grid_h=args.grid_size,
            grid_w=args.grid_size,
            manifest_path=args.manifest,
            frames_root=args.frames_root,
            excl_dir=args.excl_dir,
            random_subsample=False,
            load_qwen_rgb=False,
            load_da3_rgb=True,
        )
        val_loader = DataLoader(
            val_ds,
            batch_size=1,
            shuffle=False,
            num_workers=args.num_workers,
            collate_fn=collate_k1_batch,
            pin_memory=(device.type == "cuda"),
        )

    # 2. Build Arm C trunk (train-only frozen da3_metric teacher; NEVER exported) + Native Heads
    trunk = ArmCPretrainedTrunk(
        da3_path=args.da3_dir,
        delta_ckpt=None,
        trunk_mode="last4",
        rope_max_coord=args.rope_max_coord,
        include_metric_teacher=True,
        compute_file_hashes=True,
    )
    trunk.load_arm_c_delta(
        delta_ckpt=args.arm_c_delta,
        aux_modules=None,
        strict_trunk_keys=True,
        compute_file_hashes=True,
    )
    depth_cfg = NativeDepthConfig(
        d_in=trunk.d_cat,
        d_hidden=256,
        depth_fov_norm=True,
        use_scale_anchor=True,
        use_4d_flow=True,
        rope_max_coord=args.rope_max_coord,
    )
    depth_head = NativeMetricDepthHead(depth_cfg)
    pose_head = NativePoseScaleGravityHead(depth_cfg)
    # Start fov_film at exact identity (gamma=0, beta=0) so OOD wide-FoV (90 deg) has zero random shift
    with torch.no_grad():
        nn.init.zeros_(depth_head.fov_film[-1].weight)
        nn.init.zeros_(depth_head.fov_film[-1].bias)

    # Snapshot L2-SP anchor at exact Arm C step-1000 BEFORE any --resume weights are loaded
    trunk_init_snapshot: Dict[str, torch.Tensor] = {
        n: p.detach().to(device=device, dtype=torch.bfloat16).clone()
        for n, p in trunk.named_parameters()
        if p.requires_grad
    }

    resume_step = 0
    resume_epoch: Optional[int] = None
    resume_opt_state: Optional[Dict[str, Any]] = None
    resume_payload: Optional[Dict[str, Any]] = None
    warm_ckpt_path = args.resume or args.init_weights
    if warm_ckpt_path:
        ckpt_p = Path(warm_ckpt_path)
        if not ckpt_p.is_file():
            raise FileNotFoundError(f"Checkpoint not found: {ckpt_p}")
        ckpt_loaded = torch.load(str(ckpt_p), map_location="cpu", weights_only=False)
        sd_check = ckpt_loaded.get("trainable_state_dict", ckpt_loaded)
        bad_keys = [k for k in sd_check.keys() if "da3_metric" in k]
        if bad_keys:
            raise RuntimeError(f"Checkpoint illegally contains da3_metric keys: {bad_keys[:5]}")
        res_manifest = trunk.load_arm_c_delta(
            delta_ckpt=ckpt_p,
            aux_modules={"depth_head": depth_head, "pose_head": pose_head},
            strict_trunk_keys=True,
            compute_file_hashes=True,
        )
        loaded_depth = {
            k[len("depth_head.") :]
            for k in res_manifest.delta_loaded_keys
            if k.startswith("depth_head.")
        }
        loaded_pose = {
            k[len("pose_head.") :]
            for k in res_manifest.delta_loaded_keys
            if k.startswith("pose_head.")
        }
        miss_depth = sorted(set(depth_head.state_dict().keys()) - loaded_depth)
        miss_pose = sorted(set(pose_head.state_dict().keys()) - loaded_pose)
        if miss_depth or miss_pose:
            raise RuntimeError(
                f"Checkpoint {ckpt_p} missing native head keys: "
                f"depth={miss_depth[:5]}, pose={miss_pose[:5]}"
            )
        if args.resume:
            resume_payload = ckpt_loaded
            resume_step = int(resume_payload.get("step", 0))
            if "epoch" in resume_payload:
                resume_epoch = int(resume_payload["epoch"])
            if "optimizer_state_dict" in resume_payload:
                resume_opt_state = resume_payload["optimizer_state_dict"]
            else:
                opt_sidecar = ckpt_p.parent / "resume_opt_state.pt"
                if opt_sidecar.is_file():
                    side_payload = torch.load(str(opt_sidecar), map_location="cpu", weights_only=False)
                    if int(side_payload.get("step", -1)) == resume_step and "optimizer_state_dict" in side_payload:
                        resume_opt_state = side_payload["optimizer_state_dict"]
                        if "epoch" in side_payload:
                            resume_epoch = int(side_payload["epoch"])

    trunk = trunk.to(device)
    depth_head = depth_head.to(device)
    pose_head = pose_head.to(device)

    # 3. Optimizer parameter groups (respecting depth_head.no_weight_decay_parameters())
    no_decay_ids = {id(p) for p in depth_head.no_weight_decay_parameters()}
    fov_film_ids = {id(p) for p in depth_head.fov_film.parameters()}
    heads_decay: List[nn.Parameter] = []
    heads_fov_film: List[nn.Parameter] = []
    heads_no_decay: List[nn.Parameter] = []
    for mod in (depth_head, pose_head):
        for n, p in mod.named_parameters():
            if not p.requires_grad:
                continue
            if id(p) in fov_film_ids:
                heads_fov_film.append(p)
            elif id(p) in no_decay_ids or p.ndim <= 1 or n.endswith(".bias"):
                heads_no_decay.append(p)
            else:
                heads_decay.append(p)
    trunk_blocks_params = [
        p for n, p in trunk.named_parameters() if p.requires_grad and not n.startswith("da3.cam_dec.")
    ]
    cam_dec_params = [
        p for n, p in trunk.named_parameters() if p.requires_grad and n.startswith("da3.cam_dec.")
    ]
    trunk_params = trunk_blocks_params + cam_dec_params

    optimizer = torch.optim.AdamW(
        [
            {"params": heads_decay, "lr": args.head_lr, "weight_decay": args.weight_decay, "name": "heads_decay"},
            {"params": heads_fov_film, "lr": args.head_lr, "weight_decay": 0.05, "name": "heads_fov_film"},
            {"params": heads_no_decay, "lr": args.head_lr, "weight_decay": 0.0, "name": "heads_no_decay"},
            {"params": trunk_blocks_params, "lr": args.trunk_lr, "weight_decay": args.weight_decay, "name": "trunk_tail"},
            {"params": cam_dec_params, "lr": args.cam_dec_lr, "weight_decay": args.weight_decay, "name": "cam_dec"},
        ]
    )
    all_trainable = heads_decay + heads_fov_film + heads_no_decay + trunk_blocks_params + cam_dec_params

    has_restored_opt = False
    if resume_opt_state is not None:
        optimizer.load_state_dict(resume_opt_state)
        has_restored_opt = True

    decoupled_depth_loss = DecoupledDepthLoss().to(device)
    pose_4d_loss = PoseAnd4DLoss().to(device)

    n_trunk_tr = sum(p.numel() for p in trunk_params)
    n_depth_tr = sum(p.numel() for p in depth_head.parameters() if p.requires_grad)
    n_pose_tr = sum(p.numel() for p in pose_head.parameters() if p.requires_grad)
    sampling_mix = (
        dict(zip(train_ds.group_names, [round(p, 4) for p in train_ds.group_probs]))
        if isinstance(train_ds, BalancedMultiSourceDataset)
        else {"k1_uniform": 1.0}
    )
    run_meta = {
        "stage": "stage1b_geom_v5" if args.strict_train_dev else ("stage1b_geom_v4" if args.mp3d_manifest else "stage1b_geom_v2"),
        "da3_metric_exported": False,
        "train_only_da3_metric_teacher": True,
        "strict_train_dev": bool(args.strict_train_dev),
        "mixed_causal_prob": float(args.mixed_causal_prob),
        "w_zhi": float(args.w_zhi),
        "init_weights": str(args.init_weights) if args.init_weights else None,
        "resumed_from": str(args.resume) if args.resume else None,
        "resumed_step": resume_step,
        "restored_optimizer_state": has_restored_opt,
        "split_sha256": k1_train_ds.split_sha256,
        "train_captures": len(k1_train_ds),
        "train_rooms": len({r.room for r in k1_train_ds.records}),
        "train_dev_captures": len(k1_dev_records),
        "train_dev_rooms": len({r.room for r in k1_dev_records}),
        "mp3d_train_clips": len(mp3d_train_ds) if mp3d_train_ds is not None else 0,
        "mp3d_train_scenes": len({str(r["scene_id"]) for r in mp3d_train_ds.records}) if mp3d_train_ds is not None else 0,
        "mp3d_train_dev_clips": len(hab_dev_rows),
        "mp3d_train_dev_scenes": sorted(hab_dev_scenes) if hab_dev_scenes is not None else [],
        "sampling_mix": sampling_mix,
        "val_captures": len(val_ds) if val_ds is not None else 0,
        "val_rooms": val_ds.split_summary["val_rooms"] if val_ds is not None else 0,
        "mixed_views": not args.no_mixed_views,
        "trainable_params": {
            "trunk_tail_and_cam_dec": n_trunk_tr,
            "native_depth_head": n_depth_tr,
            "native_pose_scale_gravity_head": n_pose_tr,
            "total": n_trunk_tr + n_depth_tr + n_pose_tr,
        },
        "load_manifest": trunk.load_manifest.to_dict(),
        "args": vars(args),
    }
    meta_name = "run_meta_resume.json" if args.resume else "run_meta.json"
    (out_dir / meta_name).write_text(json.dumps(run_meta, indent=2) + "\n")
    print(
        f"[Stage1B-Geom Init] k1_fit={len(k1_train_ds)} ({len({r.room for r in k1_train_ds.records})} rooms) "
        f"mp3d_fit={len(mp3d_train_ds) if mp3d_train_ds is not None else 0} | "
        + (
            f"STRICT_TRAIN_DEV: k1_dev={len(k1_dev_records)} ({len({r.room for r in k1_dev_records})} rooms) "
            f"hab_dev={len(hab_dev_rows)} ({len(hab_dev_scenes) if hab_dev_scenes else 0} scenes) [K1-heldout & Hab90 E0 UNTOUCHED] | "
            if args.strict_train_dev
            else f"val={len(val_ds)} (sha256={k1_train_ds.split_sha256[:12]}) | "
        )
        + f"trainable={(n_trunk_tr+n_depth_tr+n_pose_tr)/1e6:.2f}M | "
        f"mix={sampling_mix} | mixed_causal={args.mixed_causal_prob:.2f} w_zhi={args.w_zhi:.2f} "
        f"head_lr={args.head_lr} trunk_lr={args.trunk_lr} cam_dec_lr={args.cam_dec_lr}"
        + (f" | INIT_WEIGHTS={Path(args.init_weights).name}" if args.init_weights else "")
        + (f" | RESUME step={resume_step} opt_restored={has_restored_opt}" if args.resume else ""),
        flush=True,
    )

    def lr_scale(step_idx: int) -> float:
        if step_idx < args.warmup_steps:
            base_sc = float(step_idx + 1) / float(max(1, args.warmup_steps))
        else:
            prog = float(step_idx - args.warmup_steps) / float(max(1, args.max_steps - args.warmup_steps))
            base_sc = 0.05 + 0.95 * 0.5 * (1.0 + math.cos(math.pi * min(1.0, prog)))
        if args.resume and not has_restored_opt and args.resume_warmup_steps > 0:
            since_resume = step_idx - resume_step
            if since_resume < args.resume_warmup_steps:
                ramp = float(max(0, since_resume) + 1) / float(args.resume_warmup_steps)
                return base_sc * ramp
        return base_sc

    def _run_deployable_eval(step_idx: int) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
        saved_flag = trunk.include_metric_teacher
        trunk.include_metric_teacher = False
        try:
            k1_res = evaluate_k1_heldout(
                trunk=trunk,
                depth_head=depth_head,
                pose_head=pose_head,
                val_loader=val_loader,
                device=device,
                fail_on_nan=True,
            )
            k1_res["split_sha256"] = k1_train_ds.split_sha256
            hab_res = evaluate_habitat_e0(
                trunk=trunk,
                depth_head=depth_head,
                pose_head=pose_head,
                device=device,
                npz_path=args.habitat_npz,
                meta_path=args.habitat_meta,
                grid_size=args.grid_size,
                eval_causal_prefix=False,
            )
            parity = verify_signed_fx_and_focal_parity(depth_head, device)
        finally:
            trunk.include_metric_teacher = saved_flag
        verdict = compute_g1_verdict(k1_res, hab_res)
        payload = {
            "step": step_idx,
            "da3_metric_exported": False,
            "g1_verdict": verdict,
            "k1_heldout": k1_res,
            "habitat_e0": hab_res,
            "signed_fx_and_focal_parity": parity,
        }
        (out_dir / f"eval_step_{step_idx:06d}.json").write_text(json.dumps(payload, indent=2) + "\n")
        return k1_res, hab_res, verdict

    def _run_train_dev_eval(step_idx: int) -> Tuple[Dict[str, Any], float]:
        saved_flag = trunk.include_metric_teacher
        trunk.include_metric_teacher = False
        try:
            td_res = evaluate_train_dev_bundle(
                trunk=trunk,
                depth_head=depth_head,
                pose_head=pose_head,
                k1_dev_records=k1_dev_records,
                hab_dev_rows=hab_dev_rows,
                hab_root=hab_root_dir,
                device=device,
                grid_size=args.grid_size,
            )
            parity = verify_signed_fx_and_focal_parity(depth_head, device)
        finally:
            trunk.include_metric_teacher = saved_flag
        sel_score = compute_train_dev_selection_score(td_res)
        payload = {
            "step": step_idx,
            "da3_metric_exported": False,
            "selection_source": "strict_train_dev_and_hab_train_dev",
            "selection_score": sel_score,
            "train_dev": td_res,
            "signed_fx_and_focal_parity": parity,
        }
        (out_dir / f"eval_train_dev_step_{step_idx:06d}.json").write_text(json.dumps(payload, indent=2) + "\n")
        return td_res, sel_score

    def _save_checkpoint(
        step_idx: int,
        k1_res: Optional[Dict[str, Any]],
        hab_res: Optional[Dict[str, Any]],
        verdict: Optional[Dict[str, Any]],
        filename: str,
        train_dev_res: Optional[Dict[str, Any]] = None,
    ) -> Path:
        sd = build_deployable_state_dict(trunk, depth_head, pose_head)
        sd_sha = compute_state_dict_sha256(sd)
        ckpt_manifest = trunk.load_manifest.to_dict()
        ckpt_manifest["include_metric_teacher"] = False
        ckpt_payload: Dict[str, Any] = {
            "step": step_idx,
            "stage": "stage1b_geom_v5" if args.strict_train_dev else "stage1b_geom_v1",
            "trunk_mode": "last4",
            "rope_max_coord": args.rope_max_coord,
            "da3_metric_exported": False,
            "state_dict_sha256": sd_sha,
            "depth_cfg": {
                "d_in": depth_cfg.d_in,
                "d_hidden": depth_cfg.d_hidden,
                "depth_fov_norm": depth_cfg.depth_fov_norm,
                "use_scale_anchor": depth_cfg.use_scale_anchor,
                "use_4d_flow": depth_cfg.use_4d_flow,
                "rope_max_coord": depth_cfg.rope_max_coord,
            },
            "load_manifest": ckpt_manifest,
            "trainable_state_dict": sd,
        }
        if k1_res is not None:
            ckpt_payload["eval_k1_overall"] = k1_res["overall"]
            ckpt_payload["eval_k1_overall_fovfix"] = k1_res["overall_fovfix"]
        if hab_res is not None:
            ckpt_payload["eval_habitat_e0_raw"] = hab_res["raw"]
            ckpt_payload["eval_habitat_e0_fovfix"] = hab_res["fovfix"]
        if verdict is not None:
            ckpt_payload["g1_verdict"] = verdict
        if train_dev_res is not None:
            ckpt_payload["eval_train_dev"] = train_dev_res
        p = out_dir / filename
        torch.save(ckpt_payload, p)
        return p

    # 4. Training loop
    best_score = -1e9
    best_step = -1

    if args.resume:
        # Re-score prior eval JSONs (up to resume_step) under the balanced selection score
        for ev_p in sorted(out_dir.glob("eval_step_*.json")):
            try:
                ev_data = json.loads(ev_p.read_text())
                ev_st = int(ev_data.get("step", -1))
                if 0 < ev_st <= resume_step and "k1_heldout" in ev_data and "habitat_e0" in ev_data:
                    ev_sc = compute_selection_score(
                        ev_data["k1_heldout"], ev_data["habitat_e0"], ev_data["g1_verdict"]
                    )
                    print(
                        f"  [Resume Prior Eval] step={ev_st} balanced_score={ev_sc:.2f}",
                        flush=True,
                    )
                    if ev_sc > best_score:
                        best_score = ev_sc
                        best_step = ev_st
            except Exception:
                pass
        # If the resumed step itself beats prior steps under the balanced score, promote it to ckpt_best.pt
        if best_step == resume_step and resume_payload is not None and "eval_k1_overall" in resume_payload:
            cur_best_p = out_dir / "ckpt_best.pt"
            cur_best_step = -1
            if cur_best_p.is_file():
                try:
                    cur_best_step = int(torch.load(str(cur_best_p), map_location="cpu", weights_only=False).get("step", -1))
                except Exception:
                    cur_best_step = -1
            if cur_best_step != resume_step:
                k1_r = {"overall": resume_payload["eval_k1_overall"], "overall_fovfix": resume_payload["eval_k1_overall_fovfix"]}
                hab_r = {"raw": resume_payload["eval_habitat_e0_raw"], "fovfix": resume_payload["eval_habitat_e0_fovfix"]}
                p_best = _save_checkpoint(resume_step, k1_r, hab_r, resume_payload["g1_verdict"], "ckpt_best.pt")
                print(
                    f"  -> Promoted resumed step={resume_step} (balanced_score={best_score:.2f}) -> {p_best}",
                    flush=True,
                )

    def _set_train_modes() -> None:
        trunk.train()
        trunk.da3.head.eval()
        if trunk.da3_metric is not None:
            trunk.da3_metric.eval()
        depth_head.train()
        pose_head.train()

    _set_train_modes()
    optimizer.zero_grad(set_to_none=True)

    step = resume_step
    micro_step = resume_step * args.grad_accum
    if resume_epoch is not None:
        epoch = resume_epoch
    elif resume_step > 0:
        epoch = (resume_step * args.grad_accum) // max(1, len(train_ds)) + 1
    else:
        epoch = 0
    t_interval = time.perf_counter()

    while step < args.max_steps:
        train_ds.set_epoch(epoch)
        loader_gen = torch.Generator()
        loader_gen.manual_seed(args.seed + epoch * 10007)
        train_loader = DataLoader(
            train_ds,
            batch_size=args.batch_size,
            shuffle=(not use_balanced_loader),
            num_workers=args.num_workers,
            collate_fn=collate_k1_batch,
            pin_memory=(device.type == "cuda"),
            drop_last=True,
            generator=loader_gen if not use_balanced_loader else None,
        )

        for batch in train_loader:
            if step >= args.max_steps:
                break

            rgb_da3 = batch["rgb_da3"].to(device, non_blocking=True)
            depth_gt = batch["depth_gt"].to(device, non_blocking=True)
            depth_valid = batch["depth_valid"].to(device, non_blocking=True)
            depth_gt_hi = batch["depth_gt_hi"].to(device, non_blocking=True) if "depth_gt_hi" in batch else None
            depth_valid_hi = batch["depth_valid_hi"].to(device, non_blocking=True) if "depth_valid_hi" in batch else None
            rot_gt = batch["rot_gt"].to(device, non_blocking=True)
            trans_gt = batch["trans_gt"].to(device, non_blocking=True)
            gravity_gt = batch["gravity_gt"].to(device, non_blocking=True)
            log_fx_w_gt = batch["log_fx_w_gt"].to(device, non_blocking=True)
            log_fy_h_gt = batch["log_fy_h_gt"].to(device, non_blocking=True)
            K_fine = batch["K_fine"].to(device, non_blocking=True)
            plucker_gt = batch["plucker_gt"].to(device, non_blocking=True)
            pmap_gt = batch["pmap_gt"].to(device, non_blocking=True)
            locked = batch["metric_scale_locked"].to(device, non_blocking=True)
            vm = batch["view_mask"].to(device, non_blocking=True)
            timestamps_b = batch["timestamps"].to(device, non_blocking=True) if "timestamps" in batch else None
            use_causal_batch = (
                bool(batch["is_causal"][0].item() > 0.5)
                if "is_causal" in batch
                else False
            )

            gt_valid = (
                depth_valid.bool()
                & torch.isfinite(depth_gt)
                & (depth_gt > 0.05)
                & (depth_gt < 25.0)
                & vm.bool()[:, :, None, None]
            )
            n_valid_gt = int(gt_valid.sum().item())
            if n_valid_gt < 32:
                continue

            # P0.3: keep CameraDec, DualDPT, SE(3) pose & scale math strictly in FP32
            use_teacher_batch = (
                bool(batch["use_da3_teacher"][0].item() > 0.5)
                if "use_da3_teacher" in batch
                else True
            )
            with torch.amp.autocast(device_type=device.type, enabled=False):
                saved_tea_flag = trunk.include_metric_teacher
                trunk.include_metric_teacher = bool(saved_tea_flag and use_teacher_batch and args.w_da3_distill > 0.0)
                try:
                    tout = trunk(
                        rgb_da3,
                        streaming_causal=use_causal_batch,
                        attention_mode=("timestamp_causal" if use_causal_batch else "bidirectional"),
                        timestamps=(timestamps_b if use_causal_batch else None),
                        view_mask=vm,
                    )
                finally:
                    trunk.include_metric_teacher = saved_tea_flag
                geo_raw = pose_head(
                    tout,
                    depth_head,
                    K_supplied=None,
                    view_mask=vm,
                    streaming_causal=use_causal_batch,
                )

                # Single focal-normalized depth zK (detached log_fx_w_pred -> ZERO z0 vs zK conflict!)
                h2, w2 = tout.grid_hw
                (
                    zK_tr,
                    _lfx_eff,
                    _lfy_eff,
                    _cx_eff,
                    _cy_eff,
                    _sx,
                    _sy,
                    focal_ratio_tr,
                    _applied,
                ) = apply_single_focal_scaling(
                    z0=geo_raw.z0,
                    log_fx_w_pred=geo_raw.pose_out.log_fx_w.detach(),
                    log_fy_h_pred=geo_raw.pose_out.log_fy_h.detach(),
                    cx_norm_pred=tout.cx_norm_base.detach(),
                    cy_norm_pred=tout.cy_norm_base.detach(),
                    K_supplied=K_fine,
                    K_ref_hw=(h2, w2),
                    depth_fov_norm=True,
                    already_applied=False,
                )
                log_zK_tr = torch.log(zK_tr.clamp(min=depth_cfg.min_depth, max=depth_cfg.max_depth))
                # Exact causal-safe log-depth decomposition matching native_depth.py
                vm_f_dec = vm.float()
                v_means_zk = log_zK_tr.mean(dim=(-2, -1))
                d_shape_zk = log_zK_tr - v_means_zk[:, :, None, None]
                if use_causal_batch and log_zK_tr.shape[1] > 1:
                    ref_i = vm_f_dec.argmax(dim=1)
                    log_gamma_zk = v_means_zk[torch.arange(log_zK_tr.shape[0], device=device), ref_i]
                else:
                    log_gamma_zk = (torch.where(vm.bool(), v_means_zk, torch.zeros_like(v_means_zk)).sum(dim=1)
                                    / vm_f_dec.sum(dim=1).clamp_min(1.0))
                mu_view_zk = (v_means_zk - log_gamma_zk[:, None]) * vm_f_dec
                depth_out_zK = GeoDepthOutput(
                    log_depth=log_zK_tr,
                    depth=zK_tr,
                    d_shape=d_shape_zk,
                    mu_view=mu_view_zk,
                    log_gamma_scene=log_gamma_zk,
                    log_var_depth=geo_raw.depth_out.log_var_depth,
                    sigma_depth=geo_raw.depth_out.sigma_depth,
                    rigidity_logits=geo_raw.depth_out.rigidity_logits,
                    p_stat=geo_raw.depth_out.p_stat,
                    delta_p_obj=geo_raw.depth_out.delta_p_obj,
                    log_var_flow=geo_raw.depth_out.log_var_flow,
                )

                # Term 1: DecoupledDepthLoss on focal-normalized zK
                l_decoupled_zk, m_dzk = decoupled_depth_loss(
                    depth_out_zK, depth_gt, gt_valid, locked, view_mask=vm
                )

                # Term 2: Direct unweighted metric log-L1 + clip/per-view scale L1 + AbsRel (no s_hat escape!)
                l_direct_m, m_direct = compute_direct_metric_depth_loss(
                    zK=zK_tr, log_zK=log_zK_tr, depth_gt=depth_gt, gt_valid=gt_valid
                )

                # Term 2b: High-res 280x280 DualDPT-guided native metric depth `z_hi` supervision (ZERO extra FLOPs!)
                if (
                    args.w_zhi > 0.0
                    and geo_raw.z_hi is not None
                    and depth_gt_hi is not None
                    and depth_valid_hi is not None
                    and int(depth_valid_hi.sum().item()) >= 128
                ):
                    z_hi_zK = (geo_raw.z_hi.float() * focal_ratio_tr[:, :, None, None]).clamp(
                        min=depth_cfg.min_depth, max=depth_cfg.max_depth
                    )
                    l_zhi, m_zhi = compute_highres_zhi_loss(
                        z_hi_zK=z_hi_zK, depth_gt_hi=depth_gt_hi, gt_valid_hi=depth_valid_hi
                    )
                else:
                    l_zhi = rgb_da3.new_zeros(())
                    m_zhi = {"zhi_loss": 0.0, "zhi_si_l1": 0.0, "zhi_absrel": 0.0}

                # Term 3: Optional focal-equivariance loss (disabled by default: w_focal_equiv=0.0 to avoid
                # double-scaling on top of Arm C patch_tokens that already encode wide-FoV perspective)
                if args.w_focal_equiv > 0.0:
                    l_equiv, m_equiv = compute_two_sided_focal_equivariance_loss(
                        depth_head=depth_head,
                        patch_tokens=tout.patch_tokens,
                        z_rel=tout.z_rel,
                        z_rel_conf=tout.z_rel_conf,
                        log_fx_w_pred=geo_raw.pose_out.log_fx_w,
                        log_fy_h_pred=geo_raw.pose_out.log_fy_h,
                        base_depth_out=geo_raw.depth_out,
                        grid_hw=tout.grid_hw,
                        view_mask=vm,
                    )
                else:
                    l_equiv = rgb_da3.new_zeros(())
                    m_equiv = {"equiv_total": 0.0, "equiv_gamma": 0.0, "equiv_shape": 0.0}

                # Term 4: 0.5*(fx+fy)-consistent frozen da3_metric distillation on K1 GT holes + dense SI
                # (Skipped on exact synthetic multi-FoV MP3D clips where dense GT depth/pose/FoV are exact!)
                if use_teacher_batch and tout.da3_metric_depth is not None and args.w_da3_distill > 0.0:
                    l_tea, m_tea = compute_da3_teacher_distill_loss(
                        depth_out_zK=depth_out_zK,
                        da3_metric_depth=tout.da3_metric_depth,
                        log_fx_w_base=tout.log_fx_w_base,
                        log_fy_h_base=tout.log_fy_h_base,
                        log_fx_w_gt=log_fx_w_gt,
                        log_fy_h_gt=log_fy_h_gt,
                        depth_gt=depth_gt,
                        gt_valid=gt_valid,
                        view_mask=vm,
                    )
                else:
                    l_tea = rgb_da3.new_zeros(())
                    m_tea = {"tea_distill": 0.0, "tea_hole_l1": 0.0, "tea_si_l1": 0.0, "tea_hole_px": 0.0}

                # Term 5: Pose, gravity, strong L1 FoV, Plucker ray, and masked world pointmap loss
                # Use focal-scaled pmap_world with GT K during pmap loss for consistent scale supervision
                pmap_zK = unproject_depth(zK_tr, K_fine, geo_raw.pose_out.rot_canon, geo_raw.pose_out.trans_canon)
                valid_mask_3 = gt_valid.unsqueeze(-1)
                pmap_pred_masked = torch.where(valid_mask_3, pmap_zK, torch.zeros_like(pmap_zK))
                pmap_gt_masked = torch.where(valid_mask_3, pmap_gt, torch.zeros_like(pmap_gt))

                pose_out_for_loss = GeoPoseOutput(
                    rot_6d=geo_raw.pose_out.rot_6d,
                    rot=geo_raw.pose_out.rot_canon,
                    trans=geo_raw.pose_out.trans_canon,
                    gravity=geo_raw.pose_out.gravity,
                    log_fx_w=geo_raw.pose_out.log_fx_w,
                    log_fy_h=geo_raw.pose_out.log_fy_h,
                    pose_cov_log_diag=geo_raw.pose_out.pose_cov_log_diag,
                    plucker_pred=geo_raw.pose_out.plucker_pred,
                    rot_canon=geo_raw.pose_out.rot_canon,
                    trans_canon=geo_raw.pose_out.trans_canon,
                )
                p4d_terms, p4d_m = pose_4d_loss(
                    pose_out=pose_out_for_loss,
                    depth_out=depth_out_zK,
                    rot_gt=rot_gt,
                    trans_gt=trans_gt,
                    gravity_gt=gravity_gt,
                    log_fx_w_gt=log_fx_w_gt,
                    log_fy_h_gt=log_fy_h_gt,
                    plucker_gt=plucker_gt,
                    metric_scale_locked=locked,
                    pmap_pred=pmap_pred_masked,
                    pmap_gt=pmap_gt_masked,
                    view_mask=vm,
                    pmap_valid=gt_valid,
                )

                # Direct L1 FoV loss (replaces weak quadratic Huber that stalled K1 FoV at 11-16%)
                vm_f = vm.float()
                fov_l1 = (
                    ((geo_raw.pose_out.log_fx_w.float() - log_fx_w_gt.float()).abs()
                     + (geo_raw.pose_out.log_fy_h.float() - log_fy_h_gt.float()).abs())
                    * vm_f
                ).sum() / vm_f.sum().clamp_min(1.0)

                # Term 6: Gentle L2-SP anchor on trainable trunk weights toward Arm C step-1000
                l_l2sp = rgb_da3.new_zeros(())
                if args.l2sp_trunk > 0.0:
                    sq_sum = rgb_da3.new_zeros(())
                    cnt = 0
                    for n, p in trunk.named_parameters():
                        if p.requires_grad:
                            diff = p.float() - trunk_init_snapshot[n].float()
                            sq_sum = sq_sum + (diff * diff).sum()
                            cnt += p.numel()
                    l_l2sp = sq_sum / float(max(cnt, 1))

                total_loss = (
                    args.w_decoupled_zk * l_decoupled_zk
                    + args.w_direct_metric * l_direct_m
                    + args.w_zhi * l_zhi
                    + args.w_focal_equiv * l_equiv
                    + args.w_da3_distill * l_tea
                    + args.w_pose * p4d_terms["pose"]
                    + args.w_gravity * p4d_terms["gravity"]
                    + args.w_fov * fov_l1
                    + args.w_ray * p4d_terms["ray"]
                    + args.w_pmap * p4d_terms["pmap"]
                    + args.l2sp_trunk * l_l2sp
                )

            if not torch.isfinite(total_loss):
                raise RuntimeError(
                    f"Non-finite total_loss at step={step} micro={micro_step}: "
                    f"dzk={l_decoupled_zk.item()}, direct={l_direct_m.item()}, equiv={l_equiv.item()}, "
                    f"pose={p4d_terms['pose'].item()}, fov={fov_l1.item()}"
                )

            (total_loss / float(args.grad_accum)).backward()
            micro_step += 1

            if micro_step % args.grad_accum == 0:
                sc = lr_scale(step)
                for pg in optimizer.param_groups:
                    if pg["name"] == "trunk_tail":
                        base_lr = args.trunk_lr
                    elif pg["name"] == "cam_dec":
                        base_lr = args.cam_dec_lr
                    else:
                        base_lr = args.head_lr
                    pg["lr"] = base_lr * sc

                grad_norm = torch.nn.utils.clip_grad_norm_(all_trainable, args.max_grad_norm)
                optimizer.step()
                optimizer.zero_grad(set_to_none=True)
                step += 1

                if step % args.log_every == 0 or step == 1 or (args.resume and step == resume_step + 1):
                    dt = time.perf_counter() - t_interval
                    t_interval = time.perf_counter()
                    denom_steps = 1 if (step == 1 or (args.resume and step == resume_step + 1)) else args.log_every
                    rec = {
                        "step": step,
                        "epoch": epoch,
                        "lr_head": float(optimizer.param_groups[0]["lr"]),
                        "lr_trunk": float(optimizer.param_groups[-1]["lr"]),
                        "grad_norm": float(grad_norm.item() if isinstance(grad_norm, torch.Tensor) else grad_norm),
                        "sec_per_step": round(dt / float(denom_steps), 3),
                        "loss_total": float(total_loss.detach().item()),
                        "loss_decoupled_zk": float(l_decoupled_zk.detach().item()),
                        "loss_direct_metric": float(l_direct_m.detach().item()),
                        "fov_l1": float(fov_l1.detach().item()),
                        "valid_gt_px": n_valid_gt,
                        "n_views": int(rgb_da3.shape[1]),
                        "is_causal": bool(use_causal_batch),
                        "dataset": str(batch["dataset"][0]),
                        "aug_mode": str(batch["aug_mode"][0]),
                        **m_direct,
                        **m_zhi,
                        **m_equiv,
                        **m_tea,
                        **{k: float(v.item()) for k, v in p4d_m.items() if k in ("pose", "gravity", "ray", "pmap")},
                    }
                    with open(log_path, "a") as f:
                        f.write(json.dumps(rec) + "\n")
                    mode_tag = "C" if use_causal_batch else "B"
                    print(
                        f"[Stage1B] step={step}/{args.max_steps} ds={rec['dataset'][:8]:8s} {mode_tag}{rec['n_views']:2d} loss={rec['loss_total']:.3f} "
                        f"(scL1={rec['direct_scale_l1']:.3f} vSc={rec['direct_view_scale_l1']:.3f} zhi={rec['zhi_absrel']:.3f}/si={rec['zhi_si_l1']:.3f} "
                        f"tea={rec['tea_distill']:.3f} pose={rec['pose']:.3f} grav={rec['gravity']:.4f} fovL1={rec['fov_l1']:.3f}) "
                        f"gnorm={rec['grad_norm']:.2f} ({rec['sec_per_step']:.2f}s/step)",
                        flush=True,
                    )

                if step % args.eval_every == 0 or step == args.max_steps:
                    if args.strict_train_dev:
                        td_res, sel_score = _run_train_dev_eval(step)
                        b16 = td_res["k1_train_dev"]["bidir_16v"]
                        b8 = td_res["k1_train_dev"]["bidir_8v"]
                        c8 = td_res["k1_train_dev"]["causal_8v"]
                        d8 = td_res["k1_train_dev"]["delta_8v_causal_minus_bidir"]
                        hd = td_res["hab_train_dev"]
                        hb_f = hd["bidir_5v_fovfix"]
                        hc_f = hd["causal_5v_fovfix"]
                        print(
                            f"[TrainDev step={step}] "
                            f"K1_dev(n={td_res['k1_train_dev']['num_clips']}): "
                            f"16vB rot={b16['rot_med_deg']:.2f}d d1={b16['delta1']*100:.1f}% (zhi={b16.get('zhi_delta1',0)*100:.1f}%, SI={b16.get('zhi_si_absrel',0):.4f}) grav={b16['gravity_err_deg']:.2f}d FoV={b16['fov_rel_err_pct']:.2f}% | "
                            f"8vB->8vC rot={b8['rot_med_deg']:.2f}->{c8['rot_med_deg']:.2f} (d={d8['rot_deg']:+.2f}d) "
                            f"d1={b8['delta1']*100:.1f}%->{c8['delta1']*100:.1f}% (d={d8['d1_pp']:+.2f}pp, zhi={d8['zhi_d1_pp']:+.2f}pp) | "
                            f"HabDev(n={hd['num_clips']}, hfov90={hd['pred_hfov_90_median']:.1f}d): "
                            f"5vB_fix d1={hb_f.get('delta1',0)*100:.1f}% (zhi={hb_f.get('zhi_delta1',0)*100:.1f}%, SI={hb_f.get('zhi_si_absrel',0):.4f}) "
                            f"5vC_fix d1={hc_f.get('delta1',0)*100:.1f}% (zhi={hc_f.get('zhi_delta1',0)*100:.1f}%) | "
                            f"score={sel_score:.2f}",
                            flush=True,
                        )
                        _save_checkpoint(step, None, None, None, "ckpt_latest.pt", train_dev_res=td_res)
                        if step % args.eval_every == 0 or step in (250, 500, 750, 1000, 1250, 1500) or step == args.max_steps:
                            _save_checkpoint(step, None, None, None, f"ckpt_step_{step:06d}.pt", train_dev_res=td_res)
                        if sel_score > best_score:
                            best_score = sel_score
                            best_step = step
                            p_best = _save_checkpoint(step, None, None, None, "ckpt_best.pt", train_dev_res=td_res)
                            print(f"  -> New best checkpoint (strict train_dev) saved at step={step} (score={best_score:.2f}) -> {p_best}", flush=True)
                        torch.save(
                            {
                                "step": step,
                                "epoch": epoch,
                                "best_score": best_score,
                                "best_step": best_step,
                                "optimizer_state_dict": optimizer.state_dict(),
                            },
                            out_dir / "resume_opt_state.pt",
                        )
                        _set_train_modes()
                    else:
                        k1_res, hab_res, verdict = _run_deployable_eval(step)
                        ov = k1_res["overall"]
                        ovf = k1_res["overall_fovfix"]
                        hf = hab_res["fovfix"]
                        hr = hab_res["raw"]
                        sel_score = compute_selection_score(k1_res, hab_res, verdict)
                        print(
                            f"[Eval step={step}] "
                            f"K1: rot={ov['rot_med_deg']:.2f}deg (<15={ov['rot_acc_15deg']*100:.1f}%) "
                            f"trans={ov['trans_dir_med_deg']:.2f}deg AbsRel={ov['absrel']:.4f} (fix={ovf['absrel']:.4f}) "
                            f"SI={ov['si_absrel']:.4f} d1={ov['delta1']*100:.2f}% (fix={ovf['delta1']*100:.2f}%) "
                            f"grav={ov['gravity_err_deg']:.2f}deg FoV={ov['fov_rel_err_pct']:.2f}% | "
                            f"Hab90 raw: ratio={hr['med_ratio_median']:.3f} AbsRel={hr['abs_rel']:.4f} d1={hr['delta1']*100:.1f}% leg={hr['leg_err_m']:.3f}m | "
                            f"Hab90 fix: ratio={hf['med_ratio_median']:.3f} AbsRel={hf['abs_rel']:.4f} d1={hf['delta1']*100:.1f}% "
                            f"SI={hf['si_abs_rel']:.4f} leg={hf['leg_err_m']:.3f}m (predHFOV={hab_res['pred_hfov_deg_median']:.1f}deg) | "
                            f"G1_PASS={verdict['overall_g1_pass']} score={sel_score:.2f}",
                            flush=True,
                        )
                        _save_checkpoint(step, k1_res, hab_res, verdict, "ckpt_latest.pt")
                        torch.save(
                            {
                                "step": step,
                                "epoch": epoch,
                                "best_score": best_score,
                                "best_step": best_step,
                                "optimizer_state_dict": optimizer.state_dict(),
                            },
                            out_dir / "resume_opt_state.pt",
                        )
                        if step % args.eval_every == 0 or step in (250, 500, 750, 1000, 1250, 1500) or step == args.max_steps:
                            _save_checkpoint(step, k1_res, hab_res, verdict, f"ckpt_step_{step:06d}.pt")
                        if sel_score > best_score:
                            best_score = sel_score
                            best_step = step
                            p_best = _save_checkpoint(step, k1_res, hab_res, verdict, "ckpt_best.pt")
                            print(f"  -> New best checkpoint saved at step={step} (score={best_score:.2f}) -> {p_best}", flush=True)
                        _set_train_modes()

        epoch += 1

    print(
        f"[Stage1B-Geom Complete] best_step={best_step} best_score={best_score:.2f} | "
        f"ckpt_best={out_dir / 'ckpt_best.pt'}",
        flush=True,
    )


if __name__ == "__main__":
    main()
