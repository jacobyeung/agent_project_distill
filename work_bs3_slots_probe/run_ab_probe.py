#!/usr/bin/env python3
"""Equal-Budget Controlled A/B Falsification Probe: G0 `GeoControlSlots` vs BS3 `GeoControlSlotsV2`.

Runs strictly on GPU 7 (`CUDA_VISIBLE_DEVICES=7`, wrapped in `vnice.sh`), zero NFS IO,
zero leaks (`train_fit`=172 rooms, `thresh_calib`=20 rooms, `eval_dev`=22 rooms; NEVER
touches K1-heldout or DEV-MASK 117).

Both arms share:
  - Identical frozen Arm C Step-1k patch tokens (20x20 x 3072) + real K1 metric depth/poses
  - Identical `GeoControlSlotsConfig` (K=32, slot_dim=256, stem_dim=64, mask_size=28, heads=8)
  - Identical `PromptTextEncoder` (prompt tokens ONLY, explicit mask, P0.5 strictly enforced)
  - Identical optimizer (`AdamW`), LR schedule, seed, batch ordering, and step budget
  - Identical single-shot evaluation on room-disjoint `eval_dev` + threshold calibration on `thresh_calib`
  - Surgical causal slot-coordinate swap intervention check + batch-1 GPU latency/VRAM profiling
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import sys
import time
from collections import OrderedDict, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

ORCH_HOME = Path("/scratch/jjyeung/orch_home_distill")
WORK_DIR = ORCH_HOME / "work_bs3_slots_probe"
WORK_C2 = ORCH_HOME / "work_c2_mask_targets"
DATA_DIR = WORK_DIR / "probe_data"
CACHE_DIR = DATA_DIR / "arm_c_cache"
RESULTS_DIR = WORK_DIR / "results"

for _p in (ORCH_HOME, WORK_DIR, WORK_C2):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from spatial_v2.config import GeoControlSlotsConfig
from spatial_v2.data_k1_local import (
    IMAGENET_MEAN,
    IMAGENET_STD,
    _load_rgb_tensor,
    _masked_downsample_depth,
    _scale_intrinsics,
)
from spatial_v2.epi_adapter import RMSNorm
from spatial_v2.geo_heads import (
    GeoDepthOutput,
    GeoPoseOutput,
    compute_gravity_leveled_poses,
    compute_plucker_rays,
    matrix_to_rotation_6d,
    unproject_depth,
)
from spatial_v2.native_depth import NativeGeometryOutput
from spatial_v2.native_slots import GeoControlSlots, GeoControlSlotsOutput

from geo_slots_v2 import GeoControlSlotsV2, GeoControlSlotsV2Output, soft_match_se3_slot_loss
from split_guard import load_verified_k1_train_and_dev_split


# ---------------------------------------------------------------------------
# Box / Mask Geometry Helpers
# ---------------------------------------------------------------------------


def cxcywh_to_xyxy(boxes: torch.Tensor) -> torch.Tensor:
    cx, cy, w, h = boxes.unbind(dim=-1)
    x1 = (cx - 0.5 * w).clamp(0.0, 1.0)
    y1 = (cy - 0.5 * h).clamp(0.0, 1.0)
    x2 = (cx + 0.5 * w).clamp(0.0, 1.0)
    y2 = (cy + 0.5 * h).clamp(0.0, 1.0)
    return torch.stack([x1, y1, x2, y2], dim=-1)


def box_iou_and_giou(pred_cxcywh: torch.Tensor, gt_cxcywh: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
    """Elementwise IoU and GIoU for normalized cxcywh tensors of broadcastable shape [..., 4]."""
    p = cxcywh_to_xyxy(pred_cxcywh)
    g = cxcywh_to_xyxy(gt_cxcywh)

    ix1 = torch.maximum(p[..., 0], g[..., 0])
    iy1 = torch.maximum(p[..., 1], g[..., 1])
    ix2 = torch.minimum(p[..., 2], g[..., 2])
    iy2 = torch.minimum(p[..., 3], g[..., 3])
    inter = (ix2 - ix1).clamp(min=0.0) * (iy2 - iy1).clamp(min=0.0)

    area_p = (p[..., 2] - p[..., 0]).clamp(min=0.0) * (p[..., 3] - p[..., 1]).clamp(min=0.0)
    area_g = (g[..., 2] - g[..., 0]).clamp(min=0.0) * (g[..., 3] - g[..., 1]).clamp(min=0.0)
    union = (area_p + area_g - inter).clamp(min=1e-6)
    iou = inter / union

    ex1 = torch.minimum(p[..., 0], g[..., 0])
    ey1 = torch.minimum(p[..., 1], g[..., 1])
    ex2 = torch.maximum(p[..., 2], g[..., 2])
    ey2 = torch.maximum(p[..., 3], g[..., 3])
    area_enc = ((ex2 - ex1).clamp(min=0.0) * (ey2 - ey1).clamp(min=0.0)).clamp(min=1e-6)
    giou = iou - (area_enc - union) / area_enc
    return iou, giou


def dice_loss_with_logits(logits: torch.Tensor, target: torch.Tensor) -> torch.Tensor:
    prob = torch.sigmoid(logits)
    inter = (prob * target).sum(dim=(-2, -1))
    denom = prob.sum(dim=(-2, -1)) + target.sum(dim=(-2, -1)) + 1e-5
    return (1.0 - (2.0 * inter + 1e-5) / denom).mean()


def greedy_distinct_box_match(
    pred_boxes: torch.Tensor, gt_boxes: torch.Tensor
) -> List[int]:
    """Assign each GT box [M, 4] to a distinct slot index in 0..K-1 minimizing L1 + 0.5*(1 - GIoU)."""
    k = pred_boxes.shape[0]
    m = gt_boxes.shape[0]
    iou, giou = box_iou_and_giou(pred_boxes.unsqueeze(1), gt_boxes.unsqueeze(0))  # [K, M]
    l1 = (pred_boxes.unsqueeze(1) - gt_boxes.unsqueeze(0)).abs().sum(dim=-1)     # [K, M]
    cost = l1 + 0.5 * (1.0 - giou)  # [K, M]

    used: set[int] = set()
    assigned = [-1] * m
    # Assign smallest-area (hardest) GT boxes first so micro-objects get clean matches
    areas = (gt_boxes[:, 2] * gt_boxes[:, 3]).tolist()
    order = sorted(range(m), key=lambda i: areas[i])
    for gi in order:
        c_col = cost[:, gi].detach().cpu().tolist()
        best_k = min((ki for ki in range(k) if ki not in used), key=lambda ki: c_col[ki])
        used.add(best_k)
        assigned[gi] = best_k
    return assigned


def binary_auroc(scores: Sequence[float], labels: Sequence[int]) -> float:
    pairs = sorted(zip(scores, labels), key=lambda x: -x[0])
    n_pos = sum(1 for _, y in pairs if y == 1)
    n_neg = len(pairs) - n_pos
    if n_pos == 0 or n_neg == 0:
        return 0.5
    tp = 0
    fp = 0
    auc = 0.0
    prev_fp = 0
    prev_tp = 0
    i = 0
    while i < len(pairs):
        j = i
        while j < len(pairs) and pairs[j][0] == pairs[i][0]:
            if pairs[j][1] == 1:
                tp += 1
            else:
                fp += 1
            j += 1
        auc += (fp - prev_fp) * 0.5 * (tp + prev_tp)
        prev_fp, prev_tp = fp, tp
        i = j
    return auc / float(n_pos * n_neg)


# ---------------------------------------------------------------------------
# Identical Prompt-Only Text Encoder (P0.5: NEVER sees gold answers or unmasked pad!)
# ---------------------------------------------------------------------------


class PromptTextEncoder(nn.Module):
    """Deterministic train_fit-vocab + char-trigram Transformer prompt encoder (shared arch across G0 & BS3)."""

    def __init__(
        self,
        d_text: int = 256,
        max_len: int = 16,
        vocab: Optional[Dict[str, int]] = None,
        char_buckets: int = 2048,
    ) -> None:
        super().__init__()
        self.d_text = int(d_text)
        self.max_len = int(max_len)
        self.vocab: Dict[str, int] = {} if vocab is None else dict(vocab)
        self.unk_id = len(self.vocab) + 1
        self.word_buckets = max(self.unk_id + 1, 512)
        self.char_buckets = int(char_buckets)

        self.word_emb = nn.Embedding(self.word_buckets, d_text)
        self.char_emb = nn.Embedding(char_buckets, d_text)
        self.pos_emb = nn.Parameter(torch.randn(1, max_len, d_text) * 0.02)
        enc_layer = nn.TransformerEncoderLayer(
            d_model=d_text, nhead=4, dim_feedforward=d_text * 2, dropout=0.0,
            activation="gelu", batch_first=True, norm_first=True,
        )
        self.encoder = nn.TransformerEncoder(enc_layer, num_layers=2)
        self.out_norm = RMSNorm(d_text)

    @staticmethod
    def build_train_fit_vocab(prompts: Sequence[str]) -> Dict[str, int]:
        words = sorted({tok for p in prompts for tok in re.findall(r"[a-z0-9]+", p.strip().lower())})
        return {w: i + 1 for i, w in enumerate(words)}

    @staticmethod
    def _stable_hash(s: str, mod: int) -> int:
        return int(hashlib.md5(s.encode("utf-8")).hexdigest()[:8], 16) % mod

    def tokenize_batch(
        self, prompts: Sequence[str], device: torch.device
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        bsz = len(prompts)
        w_ids = torch.zeros((bsz, self.max_len), dtype=torch.long)
        c_ids = torch.zeros((bsz, self.max_len, 6), dtype=torch.long)
        c_cnt = torch.ones((bsz, self.max_len), dtype=torch.float32)
        mask = torch.zeros((bsz, self.max_len), dtype=torch.bool)

        for b, text in enumerate(prompts):
            toks = re.findall(r"[a-z0-9]+", text.strip().lower())[: self.max_len]
            if not toks:
                toks = ["object"]
            for t_idx, tok in enumerate(toks):
                w_ids[b, t_idx] = self.vocab.get(tok, self.unk_id)
                padded = f"<{tok}>"
                tris = [padded[i : i + 3] for i in range(max(1, len(padded) - 2))][:6]
                for ci, tri in enumerate(tris):
                    c_ids[b, t_idx, ci] = 1 + self._stable_hash(tri, self.char_buckets - 1)
                c_cnt[b, t_idx] = float(len(tris))
                mask[b, t_idx] = True
        return w_ids.to(device), c_ids.to(device), c_cnt.to(device), mask.to(device)

    def forward(self, prompts: Sequence[str], device: torch.device) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        w_ids, c_ids, c_cnt, mask = self.tokenize_batch(prompts, device)
        we = self.word_emb(w_ids)
        ce = self.char_emb(c_ids).sum(dim=2) / c_cnt.unsqueeze(-1)
        x = we + 0.5 * ce + self.pos_emb[:, : w_ids.shape[1], :]
        x = self.encoder(x, src_key_padding_mask=~mask)
        x = self.out_norm(x) * mask.float().unsqueeze(-1)
        t_ctx = x.sum(dim=1) / mask.float().sum(dim=1, keepdim=True).clamp_min(1.0)
        return x, mask, t_ctx


# ---------------------------------------------------------------------------
# Unified Arm Wrapper (Fair Equal-Readout Wrapper for BOTH G0 and BS3)
# ---------------------------------------------------------------------------


class SafeG0GeoControlSlots(GeoControlSlots):
    """Compatibility subclass insulating the A/B probe from concurrent edits to `_transform_to_robot_base`."""

    def _transform_to_robot_base(self, *args, **kwargs):
        if len(args) == 5 and not kwargs:
            center_3d, extent_3d, world_disp_4d, world_to_base_T, _base_valid = args
            if world_to_base_T is None:
                return (
                    center_3d,
                    extent_3d,
                    world_disp_4d,
                    torch.zeros((center_3d.shape[0],), dtype=torch.bool, device=center_3d.device),
                )
        return super()._transform_to_robot_base(*args, **kwargs)


class SlotProbeSystem(nn.Module):
    """Wraps either G0 `GeoControlSlots` or BS3 `GeoControlSlotsV2` with identical text encoder & readout."""

    def __init__(
        self,
        arm: str,
        cfg: GeoControlSlotsConfig,
        d_patch_in: int = 3072,
        d_text: int = 256,
        vocab: Optional[Dict[str, int]] = None,
    ) -> None:
        super().__init__()
        self.arm = arm
        self.cfg = cfg
        self.text_enc = PromptTextEncoder(d_text=d_text, vocab=vocab)

        if arm == "g0":
            self.slots = SafeG0GeoControlSlots(cfg, d_patch_in=d_patch_in, d_text_in=d_text)
            # Equally expressive readout head for G0 (matching BS3's target_head & present_head!)
            self.g0_target_head = nn.Sequential(
                nn.Linear(cfg.slot_dim + d_text, cfg.slot_dim),
                nn.SiLU(),
                RMSNorm(cfg.slot_dim),
                nn.Linear(cfg.slot_dim, 1),
            )
            self.g0_present_head = nn.Sequential(
                nn.Linear(cfg.slot_dim + d_text + 2, cfg.slot_dim),
                nn.SiLU(),
                RMSNorm(cfg.slot_dim),
                nn.Linear(cfg.slot_dim, 1),
            )
        elif arm == "bs3":
            self.slots = GeoControlSlotsV2(cfg, d_patch_in=d_patch_in, d_text_in=d_text, comp_iters=2, rel_rounds=2)
        else:
            raise ValueError(f"Unknown arm={arm!r}")

    def forward_with_readout(
        self,
        rgb: torch.Tensor,
        patch_tokens: torch.Tensor,
        geo_out: NativeGeometryOutput,
        prompts: Sequence[str],
        view_mask: Optional[torch.Tensor] = None,
    ) -> Dict[str, Any]:
        device = rgb.device
        text_emb, text_mask, text_ctx = self.text_enc(prompts, device)

        if self.arm == "bs3":
            out: GeoControlSlotsV2Output = self.slots(
                rgb=rgb,
                patch_tokens=patch_tokens,
                geo_out=geo_out,
                text_embeds=text_emb,
                view_mask=view_mask,
                text_attention_mask=text_mask,
            )
            t_kv = self.slots.text_norm(self.slots.text_proj(text_emb.float()))
            return {
                "out": out,
                "target_logits": out.target_logits,
                "target_weights": out.target_weights,
                "target_present_logit": out.target_present_logit,
                "slot_desc": out.inv_scalars,
                "text_ctx": text_ctx,
                "text_kv": t_kv,
                "text_kpm": ~text_mask,
                "has_any_tok": text_mask.any(dim=1),
            }

        # G0 baseline: pass prompt-only text_embeds (zero-masked on padding)
        out_g0: GeoControlSlotsOutput = self.slots(
            rgb=rgb,
            patch_tokens=patch_tokens,
            geo_out=geo_out,
            text_embeds=text_emb,
            view_mask=view_mask,
        )
        ent_tok = out_g0.slot_tokens[:, 1:, :]  # [B, 31, D]
        bsz, k, _ = ent_tok.shape
        t_exp = text_ctx.unsqueeze(1).expand(bsz, k, -1)
        target_logits = self.g0_target_head(torch.cat([ent_tok, t_exp], dim=-1)).squeeze(-1)  # [B, 31]
        target_weights = F.softmax(target_logits, dim=-1)
        tgt_feat = torch.einsum("bk,bkd->bd", target_weights, ent_tok)
        max_pres = out_g0.presence_prob.amax(dim=(1, 2))
        tgt_vis = (target_weights * out_g0.visibility.mean(dim=1)).sum(dim=-1)
        target_present_logit = self.g0_present_head(
            torch.cat([tgt_feat, text_ctx, torch.stack([max_pres, tgt_vis], dim=-1)], dim=-1)
        ).squeeze(-1)
        return {
            "out": out_g0,
            "target_logits": target_logits,
            "target_weights": target_weights,
            "target_present_logit": target_present_logit,
            "slot_desc": ent_tok,
            "text_ctx": text_ctx,
        }


# ---------------------------------------------------------------------------
# Fast LRU Feature & Geometry Store (Zero NFS IO, Cached Arm C Step-1k + K1 GT)
# ---------------------------------------------------------------------------


class K1ProbeFeatureStore:
    """In-memory LRU store assembling real RGB + Arm C Step-1k patches + K1 metric NativeGeometryOutput."""

    def __init__(self, max_cached_caps: int = 120) -> None:
        sp = load_verified_k1_train_and_dev_split(dev_room_frac=0.10, seed=20261128)
        self.cap_to_rec = sp["cap_to_rec"]
        self.max_cached_caps = int(max_cached_caps)
        self._cap_cache: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        self._mask_npz_cache: OrderedDict[str, Dict[str, np.ndarray]] = OrderedDict()

    def _get_cap_bundle(self, cid: str) -> Dict[str, Any]:
        if cid in self._cap_cache:
            self._cap_cache.move_to_end(cid)
            return self._cap_cache[cid]

        rec = self.cap_to_rec[cid]
        stub = cid.replace("/", "__")
        armc = torch.load(CACHE_DIR / f"{stub}.pt", map_location="cpu", weights_only=True)
        idx_map = {int(f): i for i, f in enumerate(armc["frame_indices"])}

        with np.load(rec.gt_path, allow_pickle=False) as z:
            depth = z["depth"].astype(np.float32)
            inst = z["inst"].astype(np.int32)
            c2w = z["c2w"].astype(np.float64)
            K_all = (
                z["K_frames"].astype(np.float32)
                if "K_frames" in z.files
                else np.broadcast_to(z["K"], (32, 3, 3)).astype(np.float32).copy()
            )
            valid = z["valid"].astype(bool)

        bundle = {
            "rec": rec,
            "idx_map": idx_map,
            "patch_tokens": armc["patch_tokens"],  # [M, 400, 3072] fp16
            "z_rel": armc["z_rel"],                # [M, 20, 20] fp16
            "z_rel_conf": armc["z_rel_conf"],      # [M, 20, 20] fp16
            "depth": depth,
            "inst": inst,
            "c2w": c2w,
            "K_all": K_all,
            "valid": valid,
            "rgb_cache": {},
            "boxes_cache": {},
        }
        self._cap_cache[cid] = bundle
        while len(self._cap_cache) > self.max_cached_caps:
            self._cap_cache.popitem(last=False)
        return bundle

    def get_frame_gt_boxes(self, cid: str, frame_idx: int, max_objs: int = 12) -> Optional[torch.Tensor]:
        """Return up to `max_objs` visible GT instance boxes [M, 4] (cxcywh) in this K1 frame."""
        b = self._get_cap_bundle(cid)
        if frame_idx not in b["boxes_cache"]:
            inst_f = b["inst"][frame_idx]
            h, w = inst_f.shape
            iids = [int(x) for x in np.unique(inst_f) if x > 0]
            boxes = []
            for iid in iids:
                ys, xs = np.nonzero(inst_f == iid)
                if len(ys) < 16:
                    continue
                x1, x2 = float(xs.min()) / w, float(xs.max() + 1) / w
                y1, y2 = float(ys.min()) / h, float(ys.max() + 1) / h
                bw, bh = max(0.015, x2 - x1), max(0.015, y2 - y1)
                if bw * bh > 0.80:
                    continue  # skip whole-room background shell
                boxes.append((bw * bh, [0.5 * (x1 + x2), 0.5 * (y1 + y2), bw, bh]))
            # Keep smallest/most informative objects first (including micro-objects!)
            boxes.sort(key=lambda t: t[0])
            b["boxes_cache"][frame_idx] = (
                torch.tensor([bx for _, bx in boxes[:max_objs]], dtype=torch.float32) if boxes else None
            )
        return b["boxes_cache"][frame_idx]

    def get_mask_targets(self, npz_path: str, idx: int) -> Tuple[torch.Tensor, torch.Tensor]:
        if npz_path not in self._mask_npz_cache:
            with np.load(npz_path, allow_pickle=False) as z:
                self._mask_npz_cache[npz_path] = {
                    "m28": z["mask_28x28"].copy(),
                    "m56": z["mask_56x56"].copy(),
                }
            while len(self._mask_npz_cache) > 120:
                self._mask_npz_cache.popitem(last=False)
        d = self._mask_npz_cache[npz_path]
        m28 = torch.from_numpy(d["m28"][idx].astype(np.float32) / 255.0)
        m56 = torch.from_numpy(d["m56"][idx].astype(np.float32) / 255.0)
        return m28, m56

    def build_view_tensors(
        self, cid: str, frame_indices: Sequence[int], device: torch.device
    ) -> Tuple[torch.Tensor, torch.Tensor, NativeGeometryOutput]:
        """Return (rgb [1, N, 3, 280, 280], patch_tokens [1, N, 400, 3072], geo_out) on `device`."""
        b = self._get_cap_bundle(cid)
        rec = b["rec"]
        idx_map = b["idx_map"]
        grid_h, grid_w = 20, 20
        img_h, img_w = 280, 280
        n_views = len(frame_indices)

        rgbs = []
        p_toks = []
        z_rels = []
        z_confs = []
        for f in frame_indices:
            if f not in b["rgb_cache"]:
                b["rgb_cache"][f] = _load_rgb_tensor(
                    [rec.anchor_frame_paths[f]], img_h, img_w, IMAGENET_MEAN, IMAGENET_STD
                )[0]  # [3, 280, 280]
            rgbs.append(b["rgb_cache"][f])
            ci = idx_map[int(f)]
            p_toks.append(b["patch_tokens"][ci].float())
            z_rels.append(b["z_rel"][ci].float())
            z_confs.append(b["z_rel_conf"][ci].float())

        rgb = torch.stack(rgbs, dim=0).unsqueeze(0).to(device)               # [1, N, 3, 280, 280]
        patch_tokens = torch.stack(p_toks, dim=0).unsqueeze(0).to(device)    # [1, N, 400, 3072]
        z_rel = torch.stack(z_rels, dim=0).unsqueeze(0).to(device)
        z_rel_conf = torch.stack(z_confs, dim=0).unsqueeze(0).to(device)

        sel = list(frame_indices)
        depth_sel = b["depth"][sel]
        K_sel = b["K_all"][sel]
        c2w_sel = b["c2w"][sel]
        src_h, src_w = depth_sel.shape[1], depth_sel.shape[2]

        # Canonical gravity-leveled View-0 world->cam poses
        R_c2w = c2w_sel[:, :3, :3]
        t_c2w = c2w_sel[:, :3, 3]
        R_w2c = np.swapaxes(R_c2w, -1, -2)
        t_w2c = -np.einsum("nij,nj->ni", R_w2c, t_c2w)
        z_world = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        grav_cam = np.einsum("nij,j->ni", R_w2c, z_world)
        grav_cam = grav_cam / np.linalg.norm(grav_cam, axis=-1, keepdims=True).clip(min=1e-7)

        rot_t = torch.from_numpy(R_w2c.astype(np.float32)).unsqueeze(0).to(device)
        trans_t = torch.from_numpy(t_w2c.astype(np.float32)).unsqueeze(0).to(device)
        grav_t = torch.from_numpy(grav_cam.astype(np.float32)).unsqueeze(0).to(device)
        rot_canon, trans_canon = compute_gravity_leveled_poses(rot_t, trans_t, grav_t[:, 0])

        depth_fine_np, depth_valid_np = _masked_downsample_depth(depth_sel, grid_h, grid_w)
        # Fill invalid depth patches smoothly with valid median so grid_sample never sees 0 depth
        for vi in range(n_views):
            v_m = depth_valid_np[vi]
            fill_v = float(np.median(depth_fine_np[vi][v_m])) if v_m.any() else 2.5
            depth_fine_np[vi] = np.where(v_m, depth_fine_np[vi], fill_v)
        depth_t = torch.from_numpy(depth_fine_np).unsqueeze(0).to(device).clamp(min=0.05, max=25.0)
        log_depth = torch.log(depth_t)
        valid_t = torch.from_numpy(depth_valid_np).unsqueeze(0).to(device)
        log_var_depth = torch.where(valid_t, torch.full_like(depth_t, -2.5), torch.full_like(depth_t, 2.0))

        K_fine = torch.from_numpy(_scale_intrinsics(K_sel, src_h, src_w, grid_h, grid_w)).unsqueeze(0).to(device)
        K_merged = torch.from_numpy(_scale_intrinsics(K_sel, src_h, src_w, grid_h // 2, grid_w // 2)).unsqueeze(0).to(device)

        pmap_world = unproject_depth(depth_t, K_fine, rot_canon, trans_canon)
        pmap_cam = torch.einsum("bnij,bnhwj->bnhwi", rot_canon, pmap_world) + trans_canon[:, :, None, None, :]
        plucker_fine = compute_plucker_rays(K_fine, rot_canon, trans_canon, grid_h, grid_w)
        plucker_merged = compute_plucker_rays(K_merged, rot_canon, trans_canon, grid_h // 2, grid_w // 2)

        fx_w = np.clip(np.abs(K_sel[:, 0, 0]) / float(src_w), 0.1, 10.0)
        fy_h = np.clip(np.abs(K_sel[:, 1, 1]) / float(src_h), 0.1, 10.0)
        log_fx_w = torch.from_numpy(np.log(fx_w).astype(np.float32)).unsqueeze(0).to(device)
        log_fy_h = torch.from_numpy(np.log(fy_h).astype(np.float32)).unsqueeze(0).to(device)

        p_stat = torch.ones_like(depth_t) * 0.95
        delta_p_obj = torch.zeros((1, n_views, grid_h, grid_w, 4, 3), device=device, dtype=torch.float32)
        log_var_flow = torch.full((1, n_views, grid_h, grid_w, 4), -2.0, device=device, dtype=torch.float32)

        depth_out = GeoDepthOutput(
            log_depth=log_depth,
            depth=depth_t,
            d_shape=log_depth - log_depth.mean(dim=(-2, -1), keepdim=True),
            mu_view=torch.zeros((1, n_views), device=device),
            log_gamma_scene=torch.zeros((1,), device=device),
            log_var_depth=log_var_depth,
            sigma_depth=torch.exp(0.5 * log_var_depth),
            rigidity_logits=torch.full_like(depth_t, 3.0),
            p_stat=p_stat,
            delta_p_obj=delta_p_obj,
            log_var_flow=log_var_flow,
        )
        pose_out = GeoPoseOutput(
            rot_6d=matrix_to_rotation_6d(rot_canon),
            rot=rot_canon,
            trans=trans_canon,
            gravity=grav_t,
            log_fx_w=log_fx_w,
            log_fy_h=log_fy_h,
            pose_cov_log_diag=torch.zeros((1, n_views, 6), device=device),
            plucker_pred=plucker_merged,
            rot_canon=rot_canon,
            trans_canon=trans_canon,
        )
        geo_out = NativeGeometryOutput(
            depth_out=depth_out,
            pose_out=pose_out,
            z0=depth_t,
            zK=depth_t,
            z_final=depth_t,
            z_rel=z_rel,
            z_rel_conf=z_rel_conf,
            s_cam=torch.ones((1,), device=device),
            s_anchor=torch.ones((1,), device=device),
            scale_uncertainty=torch.full((1,), 0.05, device=device),
            focal_ratio=torch.ones((1, n_views), device=device),
            focal_scaling_applied=False,
            K_eff_fine=K_fine,
            K_eff_merged=K_merged,
            pmap_world=pmap_world,
            pmap_cam=pmap_cam,
            plucker_fine=plucker_fine,
            plucker_merged=plucker_merged,
            floor_prob=torch.zeros_like(depth_t),
        )
        return rgb, patch_tokens, geo_out


# ---------------------------------------------------------------------------
# Multi-Task Loss Steps (Matched Across G0 & BS3 + BS3 Intervention Losses)
# ---------------------------------------------------------------------------


def compute_grounding_loss(
    model: SlotProbeSystem,
    store: K1ProbeFeatureStore,
    row: Dict[str, Any],
    device: torch.device,
) -> torch.Tensor:
    rgb, patches, geo = store.build_view_tensors(row["capture_id"], [int(row["frame_idx"])], device)
    res = model.forward_with_readout(rgb, patches, geo, [row["query_text"]])
    out = res["out"]
    tgt_logits = res["target_logits"][0]         # [31]
    pres_logit = res["target_present_logit"][0]  # scalar
    boxes = out.box_cxcywh[0, 0]                 # [31, 4]
    slot_pres = out.presence_logits[0, 0]        # [31]

    is_pos = int(row["is_present"]) == 1
    l_pres = F.binary_cross_entropy_with_logits(
        pres_logit, torch.tensor(1.0 if is_pos else 0.0, device=device)
    )

    if not is_pos:
        # Empty hard negative: suppress scene presence, max slot presence, AND (for BS3) push pixels to bg!
        l_slot_empty = F.binary_cross_entropy_with_logits(
            slot_pres, torch.zeros_like(slot_pres)
        )
        loss = 2.0 * l_pres + 0.5 * l_slot_empty
        if model.arm == "bs3":
            assert isinstance(out, GeoControlSlotsV2Output)
            # Push all pixels on empty frames toward the explicit background slot!
            bg_p = out.bg_assign_prob[0, 0].clamp(1e-5, 1.0 - 1e-5)
            l_bg = -torch.log(bg_p).mean()
            loss = loss + 0.6 * l_bg
        return loss

    # Positive (micro <1% or ordinary clutter)
    gt_box = torch.tensor(row["box_cxcywh"], dtype=torch.float32, device=device)
    m28_gt, m56_gt = store.get_mask_targets(row["mask_28x28_npz"], int(row["mask_npz_index"]))
    m28_gt = m28_gt.to(device)
    m56_gt = m56_gt.to(device)

    # Match best slot by box L1 + GIoU (with micro-positive weighting!)
    k_star = greedy_distinct_box_match(boxes, gt_box.unsqueeze(0))[0]
    w_micro = 1.6 if row["area_bucket"] == "micro_<1pct" else 1.0

    pred_box = boxes[k_star]
    l_l1 = F.l1_loss(pred_box, gt_box)
    _, giou = box_iou_and_giou(pred_box, gt_box)
    l_giou = 1.0 - giou

    # Masklet supervision (28x28 BCE + Dice)
    m_logits = out.masklet_logits[0, 0, k_star]
    l_mask = F.binary_cross_entropy_with_logits(m_logits, m28_gt) + dice_loss_with_logits(m_logits, m28_gt)

    # Target slot routing CE + slot presence BCE
    l_route = F.cross_entropy(tgt_logits.unsqueeze(0), torch.tensor([k_star], device=device))
    p_tgt = torch.zeros_like(slot_pres)
    p_tgt[k_star] = 1.0
    l_spres = F.binary_cross_entropy_with_logits(slot_pres[k_star], torch.tensor(1.0, device=device))

    loss = l_pres + w_micro * (2.5 * l_l1 + 1.5 * l_giou + 0.8 * l_mask + 1.0 * l_route + 0.5 * l_spres)

    # Identical scene-level multi-instance auxiliary box supervision for BOTH G0 & BS3
    # so all 31 slots decompose the scene into sharp distinct objects instead of collapsing!
    scene_boxes = store.get_frame_gt_boxes(row["capture_id"], int(row["frame_idx"]), max_objs=10)
    if scene_boxes is not None and len(scene_boxes) > 0:
        sb = scene_boxes.to(device)
        ks_all = greedy_distinct_box_match(boxes, sb)
        pb_all = boxes[ks_all]
        _, giou_all = box_iou_and_giou(pb_all, sb)
        loss = loss + 0.8 * (F.l1_loss(pb_all, sb) + 0.6 * (1.0 - giou_all).mean())

    # BS3 Pre-Box High-Res Pixel-to-Slot Competition Supervision!
    if model.arm == "bs3":
        assert isinstance(out, GeoControlSlotsV2Output)
        # Upsample 56x56 full-frame foreground mask to stride-4 slot_assign_prob resolution (70x70)
        hs, ws = out.slot_assign_prob.shape[-2:]
        fg_gt = F.interpolate(m56_gt[None, None], size=(hs, ws), mode="bilinear", align_corners=False)[0, 0].clamp(0.0, 1.0)
        slot_p = out.slot_assign_prob[0, 0, k_star].clamp(1e-5, 1.0 - 1e-5)
        # Positive-weighted pixel competition loss so <1% micro-objects claim sharp stride-4 pixels!
        fg_bin = (fg_gt > 0.25).float()
        n_fg = fg_bin.sum().clamp(min=1.0)
        l_fg_pos = -(fg_bin * torch.log(slot_p)).sum() / n_fg
        # Dice on soft assignment probability
        inter = (slot_p * fg_gt).sum()
        l_fg_dice = 1.0 - (2.0 * inter + 1e-4) / (slot_p.sum() + fg_gt.sum() + 1e-4)
        # Background pixels should go to background (not k_star)
        bg_mask = (fg_gt < 0.05).float()
        l_fg_bg = -(bg_mask * torch.log((1.0 - slot_p).clamp(min=1e-5))).sum() / bg_mask.sum().clamp(min=1.0)
        loss = loss + w_micro * (1.2 * l_fg_pos + 1.2 * l_fg_dice + 0.4 * l_fg_bg)

    return loss


def compute_relational_loss(
    model: SlotProbeSystem,
    store: K1ProbeFeatureStore,
    row: Dict[str, Any],
    device: torch.device,
) -> torch.Tensor:
    rgb, patches, geo = store.build_view_tensors(row["capture_id"], [int(row["frame_idx"])], device)
    res = model.forward_with_readout(rgb, patches, geo, [row["query_text"]])
    out = res["out"]
    tgt_logits = res["target_logits"][0]  # [31]
    boxes = out.box_cxcywh[0, 0]          # [31, 4]
    slot_pres = out.presence_logits[0, 0]

    gt_boxes = torch.tensor(
        [row["target_box"], row["distractor_box"], row["anchor_box"]],
        dtype=torch.float32,
        device=device,
    )
    # Distinct slot assignment for target, identical-category distractor, and anchor!
    k_tgt, k_dist, k_anc = greedy_distinct_box_match(boxes, gt_boxes)

    # Box + presence supervision for all 3 participating instances
    pred_3 = boxes[[k_tgt, k_dist, k_anc]]
    l_l1 = F.l1_loss(pred_3, gt_boxes)
    _, giou = box_iou_and_giou(pred_3, gt_boxes)
    l_giou = (1.0 - giou).mean()
    l_pres = F.binary_cross_entropy_with_logits(
        slot_pres[[k_tgt, k_dist, k_anc]], torch.ones(3, device=device)
    )

    # Relational referent disambiguation: target slot MUST beat identical-category distractor!
    l_ce = F.cross_entropy(tgt_logits.unsqueeze(0), torch.tensor([k_tgt], device=device))
    l_pair = F.binary_cross_entropy_with_logits(
        tgt_logits[k_tgt] - tgt_logits[k_dist], torch.tensor(1.0, device=device)
    )
    loss = 1.5 * l_l1 + 1.0 * l_giou + 0.3 * l_pres + 1.5 * l_ce + 2.0 * l_pair

    # BS3 Counterfactual Coordinate-Swap Intervention Loss!
    if model.arm == "bs3":
        assert isinstance(out, GeoControlSlotsV2Output)
        # Supervise pre-box competition to keep target, distractor, and anchor in DISTINCT spatial basins!
        hs, ws = out.slot_assign_prob.shape[-2:]
        lin_y = torch.linspace(0.5 / hs, 1.0 - 0.5 / hs, hs, device=device)
        lin_x = torch.linspace(0.5 / ws, 1.0 - 0.5 / ws, ws, device=device)
        gy, gx = torch.meshgrid(lin_y, lin_x, indexing="ij")
        l_sep = torch.tensor(0.0, device=device)
        for ki, gbox in ((k_tgt, gt_boxes[0]), (k_dist, gt_boxes[1]), (k_anc, gt_boxes[2])):
            # Gaussian blob inside GT box
            sx = (gbox[2] * 0.35).clamp(min=0.025)
            sy = (gbox[3] * 0.35).clamp(min=0.025)
            blob = torch.exp(-0.5 * (((gx - gbox[0]) / sx) ** 2 + ((gy - gbox[1]) / sy) ** 2))
            p_k = out.slot_assign_prob[0, 0, ki].clamp(1e-5, 1.0 - 1e-5)
            inter = (p_k * blob).sum()
            l_sep = l_sep + (1.0 - (2.0 * inter + 1e-4) / (p_k.sum() + blob.sum() + 1e-4))
        loss = loss + 0.5 * (l_sep / 3.0)

        # Counterfactual 3D coordinate swap between k_tgt and k_dist (keeping real appearance UNTOUCHED!)
        # -> forces the relational refiner to rely causally on 3D geometry rather than appearance shortcuts!
        pos_swap = out.pos_3d.clone()
        cov_swap = out.cov_3x3.clone()
        pos_swap[:, k_tgt], pos_swap[:, k_dist] = out.pos_3d[:, k_dist].clone(), out.pos_3d[:, k_tgt].clone()
        cov_swap[:, k_tgt], cov_swap[:, k_dist] = out.cov_3x3[:, k_dist].clone(), out.cov_3x3[:, k_tgt].clone()

        inv_pre = out.inv_scalars_per_view[:, 0]
        ref_axes = geo.pose_out.rot_canon[:, 0].float()
        _, logits_swap, _ = model.slots.rel_refiner(
            inv_pre, pos_swap, out.vel_3d, cov_swap, out.visibility[:, 0], ref_axes, res["text_ctx"],
            text_kv=res["text_kv"], text_kpm=res["text_kpm"], has_any_tok=res["has_any_tok"],
        )
        l_cf = F.binary_cross_entropy_with_logits(
            logits_swap[0, k_dist] - logits_swap[0, k_tgt], torch.tensor(1.0, device=device)
        )
        loss = loss + 1.5 * l_cf

    return loss


def compute_multiview_loss(
    model: SlotProbeSystem,
    store: K1ProbeFeatureStore,
    row: Dict[str, Any],
    device: torch.device,
) -> torch.Tensor:
    rgb_a, p_a, geo_a = store.build_view_tensors(row["capture_id"], row["views_a"], device)
    rgb_b, p_b, geo_b = store.build_view_tensors(row["capture_id"], row["views_b"], device)
    T_ab = torch.tensor(row["T_a_to_b"], dtype=torch.float32, device=device).unsqueeze(0)  # [1, 4, 4]

    objs = row["shared_objs"]
    prompt = ", ".join(sorted({o["label"] for o in objs}))
    res_a = model.forward_with_readout(rgb_a, p_a, geo_a, [prompt])
    res_b = model.forward_with_readout(rgb_b, p_b, geo_b, [prompt])
    out_a, out_b = res_a["out"], res_b["out"]

    gt_boxes_a = torch.tensor([o["box_a"] for o in objs], dtype=torch.float32, device=device)
    gt_boxes_b = torch.tensor([o["box_b"] for o in objs], dtype=torch.float32, device=device)
    gt_pos_a = torch.tensor([o["pos_a"] for o in objs], dtype=torch.float32, device=device)
    gt_pos_b = torch.tensor([o["pos_b"] for o in objs], dtype=torch.float32, device=device)

    ka = greedy_distinct_box_match(out_a.box_cxcywh[0, 0], gt_boxes_a)
    kb = greedy_distinct_box_match(out_b.box_cxcywh[0, 0], gt_boxes_b)

    # Matched observed box + 3D center supervision on BOTH arms
    l_box = F.l1_loss(out_a.box_cxcywh[0, 0, ka], gt_boxes_a) + F.l1_loss(out_b.box_cxcywh[0, 0, kb], gt_boxes_b)
    _, giou_a = box_iou_and_giou(out_a.box_cxcywh[0, 0, ka], gt_boxes_a)
    _, giou_b = box_iou_and_giou(out_b.box_cxcywh[0, 0, kb], gt_boxes_b)
    l_giou = (1.0 - giou_a).mean() + (1.0 - giou_b).mean()

    l_3d = F.smooth_l1_loss(out_a.center_3d[0, ka], gt_pos_a) + F.smooth_l1_loss(out_b.center_3d[0, kb], gt_pos_b)
    loss = 1.0 * l_box + 0.6 * l_giou + 1.0 * l_3d

    # BS3 Physical Viewpoint-Change Intervention Loss:
    #   (1) Soft-matched SE(3) transported belief loss d_soft-match(S_B, T_{A->B}(S_A))
    #   (2) Paired cross-view 3D transformed position consistency + contrastive slot identity!
    if model.arm == "bs3":
        assert isinstance(out_a, GeoControlSlotsV2Output) and isinstance(out_b, GeoControlSlotsV2Output)
        sm = soft_match_se3_slot_loss(out_a, out_b, T_ab, tau=0.10)

        R_ab = T_ab[0, :3, :3]
        t_ab = T_ab[0, :3, 3]
        pos_a_in_b = torch.einsum("ij,mj->mi", R_ab, out_a.pos_3d[0, ka]) + t_ab.unsqueeze(0)
        l_trans_pos = F.smooth_l1_loss(pos_a_in_b, out_b.pos_3d[0, kb]) + F.smooth_l1_loss(pos_a_in_b, gt_pos_b)

        # Contrastive cross-view identity matching across the M shared instances
        da = F.normalize(out_a.inv_scalars[0, ka], dim=-1)  # [M, D]
        db = F.normalize(out_b.inv_scalars[0, kb], dim=-1)  # [M, D]
        sim_mat = (da @ db.T) / 0.15  # [M, M]
        labels_id = torch.arange(len(objs), device=device)
        l_id = 0.5 * (F.cross_entropy(sim_mat, labels_id) + F.cross_entropy(sim_mat.T, labels_id))

        loss = loss + 0.5 * sm["total"] + 1.2 * l_trans_pos + 0.8 * l_id

    return loss


# ---------------------------------------------------------------------------
# Evaluation Suite (Strict Room-Disjoint Calib + Single-Shot Eval + Causal Swap)
# ---------------------------------------------------------------------------


@torch.no_grad()
def calibrate_empty_threshold(
    model: SlotProbeSystem,
    store: K1ProbeFeatureStore,
    calib_grounding: Sequence[Dict[str, Any]],
    device: torch.device,
    target_fpr: float = 0.045,
) -> Dict[str, float]:
    """Select presence threshold strictly on `thresh_calib` empty hard negatives (NEVER `eval_dev`!)."""
    model.eval()
    empty_scores = []
    pos_scores = []
    for row in calib_grounding:
        rgb, patches, geo = store.build_view_tensors(row["capture_id"], [int(row["frame_idx"])], device)
        res = model.forward_with_readout(rgb, patches, geo, [row["query_text"]])
        p = float(torch.sigmoid(res["target_present_logit"][0]).item())
        if int(row["is_present"]) == 0:
            empty_scores.append(p)
        else:
            pos_scores.append(p)

    arr = np.sort(np.asarray(empty_scores, dtype=np.float64))
    q_idx = min(len(arr) - 1, max(0, int(math.ceil((1.0 - target_fpr) * len(arr))) - 1))
    tau = float(arr[q_idx]) + 1e-4
    calib_fpr = float((arr >= tau).mean())
    calib_auroc = binary_auroc(pos_scores + empty_scores, [1] * len(pos_scores) + [0] * len(empty_scores))
    return {"tau": tau, "calib_empty_n": len(empty_scores), "calib_fpr": calib_fpr, "calib_auroc": calib_auroc}


@torch.no_grad()
def evaluate_eval_dev(
    model: SlotProbeSystem,
    store: K1ProbeFeatureStore,
    eval_grounding: Sequence[Dict[str, Any]],
    eval_relational: Sequence[Dict[str, Any]],
    eval_multiview: Sequence[Dict[str, Any]],
    tau: float,
    device: torch.device,
) -> Dict[str, Any]:
    """Single-shot held-out evaluation on all 22 strictly room-disjoint `eval_dev` rooms."""
    model.eval()

    # 1. Grounding (<1% micro-positive recall, ordinary recall, empty FPR, mask IoU, proposal coverage)
    g_stats: Dict[str, Dict[str, float]] = {
        "micro_<1pct": defaultdict(float),
        "ordinary": defaultdict(float),
        "empty": defaultdict(float),
    }
    all_pres_scores = []
    all_pres_labels = []

    for row in eval_grounding:
        rgb, patches, geo = store.build_view_tensors(row["capture_id"], [int(row["frame_idx"])], device)
        res = model.forward_with_readout(rgb, patches, geo, [row["query_text"]])
        out = res["out"]
        p_pres = float(torch.sigmoid(res["target_present_logit"][0]).item())
        is_pos = int(row["is_present"]) == 1
        all_pres_scores.append(p_pres)
        all_pres_labels.append(1 if is_pos else 0)

        if not is_pos:
            bkt = g_stats["empty"]
            bkt["n"] += 1
            if p_pres >= tau:
                bkt["fp"] += 1
            bkt["score_sum"] += p_pres
            continue

        bkt_name = "micro_<1pct" if row["area_bucket"] == "micro_<1pct" else "ordinary"
        bkt = g_stats[bkt_name]
        bkt["n"] += 1

        gt_box = torch.tensor(row["box_cxcywh"], dtype=torch.float32, device=device)
        boxes = out.box_cxcywh[0, 0]  # [31, 4]
        ious_all, _ = box_iou_and_giou(boxes, gt_box.unsqueeze(0))  # [31]
        best_iou = float(ious_all.max().item())
        best_k = int(ious_all.argmax().item())

        k_pred = int(res["target_logits"][0].argmax().item())
        pred_iou = float(ious_all[k_pred].item())

        # Masklet IoU on predicted slot vs eroded 28x28 target
        m28_gt, _ = store.get_mask_targets(row["mask_28x28_npz"], int(row["mask_npz_index"]))
        m_pred_bin = (out.masklet_weights[0, 0, k_pred].cpu() > 0.5).float()
        m_gt_bin = (m28_gt > 0.5).float()
        m_inter = float((m_pred_bin * m_gt_bin).sum().item())
        m_union = float(((m_pred_bin + m_gt_bin) > 0.5).float().sum().item())
        m_iou = m_inter / max(m_union, 1.0)

        detected = p_pres >= tau
        if detected:
            bkt["pres_recall"] += 1
        if best_iou >= 0.25:
            bkt["prop_cov_25"] += 1
        if best_iou >= 0.50:
            bkt["prop_cov_50"] += 1
        if detected and pred_iou >= 0.25:
            bkt["recall_25"] += 1
        if detected and pred_iou >= 0.50:
            bkt["recall_50"] += 1
        if detected and pred_iou >= 0.25 and m_iou >= 0.30:
            bkt["mask_recall"] += 1
        bkt["iou_sum"] += pred_iou
        bkt["best_iou_sum"] += best_iou
        bkt["mask_iou_sum"] += m_iou

    grounding_summary: Dict[str, Any] = {
        "auroc": round(binary_auroc(all_pres_scores, all_pres_labels), 4),
        "empty_n": int(g_stats["empty"]["n"]),
        "empty_fpr": round(g_stats["empty"]["fp"] / max(g_stats["empty"]["n"], 1.0), 4),
        "empty_mean_score": round(g_stats["empty"]["score_sum"] / max(g_stats["empty"]["n"], 1.0), 4),
    }
    for name in ("micro_<1pct", "ordinary"):
        bkt = g_stats[name]
        n = max(bkt["n"], 1.0)
        grounding_summary[name] = {
            "n": int(bkt["n"]),
            "pres_recall": round(bkt["pres_recall"] / n, 4),
            "prop_cov_25": round(bkt["prop_cov_25"] / n, 4),
            "prop_cov_50": round(bkt["prop_cov_50"] / n, 4),
            "recall_25": round(bkt["recall_25"] / n, 4),
            "recall_50": round(bkt["recall_50"] / n, 4),
            "mask_recall": round(bkt["mask_recall"] / n, 4),
            "mean_pred_iou": round(bkt["iou_sum"] / n, 4),
            "mean_best_iou": round(bkt["best_iou_sum"] / n, 4),
            "mean_mask_iou": round(bkt["mask_iou_sum"] / n, 4),
        }

    # 2. Identical-Category Relational Disambiguation + Both-Twins-Correct + Causal Slot-Swap Intervention!
    rel_total = 0
    rel_rank_ok = 0
    rel_e2e_ok = 0
    rel_by_type: Dict[str, Dict[str, int]] = defaultdict(lambda: {"n": 0, "rank_ok": 0, "e2e_ok": 0})
    twin_groups: Dict[Tuple[str, int, str, int, int], List[bool]] = defaultdict(list)

    # Causal intervention tracking
    swap_eligible = 0
    swap_flipped = 0

    for row in eval_relational:
        rgb, patches, geo = store.build_view_tensors(row["capture_id"], [int(row["frame_idx"])], device)
        res = model.forward_with_readout(rgb, patches, geo, [row["query_text"]])
        out = res["out"]
        tgt_logits = res["target_logits"][0]  # [31]
        boxes = out.box_cxcywh[0, 0]          # [31, 4]

        gt_boxes = torch.tensor(
            [row["target_box"], row["distractor_box"], row["anchor_box"]],
            dtype=torch.float32,
            device=device,
        )
        k_tgt, k_dist, k_anc = greedy_distinct_box_match(boxes, gt_boxes)

        # (a) Candidate ranking: does target slot outscore identical-category distractor slot?
        rank_ok = float(tgt_logits[k_tgt].item()) > float(tgt_logits[k_dist].item())

        # (b) End-to-end selected slot accuracy: argmax slot lands closer to target than distractor (and IoU >= 0.15 or dist < 0.18)
        k_pred = int(tgt_logits.argmax().item())
        p_box = boxes[k_pred]
        iou_t, _ = box_iou_and_giou(p_box, gt_boxes[0])
        iou_d, _ = box_iou_and_giou(p_box, gt_boxes[1])
        cd_t = float(torch.norm(p_box[:2] - gt_boxes[0, :2]).item())
        cd_d = float(torch.norm(p_box[:2] - gt_boxes[1, :2]).item())
        e2e_ok = (float(iou_t.item()) > float(iou_d.item()) + 1e-4) or (
            abs(float(iou_t.item()) - float(iou_d.item())) <= 1e-4 and cd_t < cd_d
        )
        e2e_ok = e2e_ok and (float(iou_t.item()) >= 0.15 or cd_t < 0.18)

        rel_total += 1
        rel_rank_ok += int(rank_ok)
        rel_e2e_ok += int(e2e_ok)
        rt = row["rel_type"]
        rel_by_type[rt]["n"] += 1
        rel_by_type[rt]["rank_ok"] += int(rank_ok)
        rel_by_type[rt]["e2e_ok"] += int(e2e_ok)

        # Pair opposite twins (closest/farthest or left_of/right_of on same frame & pair of instances)
        pair_fam = "dist" if rt in ("closest", "farthest") else ("lr" if rt in ("left_of", "right_of") else None)
        if pair_fam is not None:
            ids_pair = tuple(sorted((int(row["target_iid"]), int(row["distractor_iid"]))))
            tkey = (row["capture_id"], int(row["frame_idx"]), pair_fam, ids_pair[0], ids_pair[1])
            twin_groups[tkey].append(rank_ok)

        # Causal Slot-Intervention Check: swap ONLY 3D geometry between k_tgt and k_dist!
        if rank_ok:
            swap_eligible += 1
            if model.arm == "bs3":
                assert isinstance(out, GeoControlSlotsV2Output)
                pos_sw = out.pos_3d.clone()
                cov_sw = out.cov_3x3.clone()
                pos_sw[:, k_tgt], pos_sw[:, k_dist] = out.pos_3d[:, k_dist].clone(), out.pos_3d[:, k_tgt].clone()
                cov_sw[:, k_tgt], cov_sw[:, k_dist] = out.cov_3x3[:, k_dist].clone(), out.cov_3x3[:, k_tgt].clone()
                # Keep real appearance UNTOUCHED — swap ONLY 3D coordinates & covariance!
                inv_pre = out.inv_scalars_per_view[:, 0]
                ref_axes = geo.pose_out.rot_canon[:, 0].float()
                _, l_sw, _ = model.slots.rel_refiner(
                    inv_pre, pos_sw, out.vel_3d, cov_sw, out.visibility[:, 0], ref_axes, res["text_ctx"],
                    text_kv=res["text_kv"], text_kpm=res["text_kpm"], has_any_tok=res["has_any_tok"],
                )
                flipped = float(l_sw[0, k_dist].item()) > float(l_sw[0, k_tgt].item())
            else:
                # G0 surgical 3D swap: swap center_3d, extent_3d, cov_3d between k_tgt and k_dist,
                # keeping real visual/query features untouched and updating only entity_geo_enc!
                c3 = out.center_3d.clone()
                e3 = out.extent_3d.clone()
                cv3 = out.cov_3d.clone()
                c3[:, k_tgt], c3[:, k_dist] = out.center_3d[:, k_dist].clone(), out.center_3d[:, k_tgt].clone()
                e3[:, k_tgt], e3[:, k_dist] = out.extent_3d[:, k_dist].clone(), out.extent_3d[:, k_tgt].clone()
                cv3[:, k_tgt], cv3[:, k_dist] = out.cov_3d[:, k_dist].clone(), out.cov_3d[:, k_tgt].clone()
                vis_c = out.visibility.mean(dim=1)
                geo_orig = torch.cat(
                    [
                        out.center_3d.clamp(-20.0, 20.0),
                        out.extent_3d.clamp(0.0, 20.0),
                        torch.log(out.cov_3d.clamp(min=1e-5, max=1e2)),
                        vis_c.unsqueeze(-1),
                        out.rigidity_p_stat.unsqueeze(-1),
                        out.world_disp_4d.reshape(1, 31, -1).clamp(-10.0, 10.0),
                        out.residual_rot_flow.clamp(0.0, 10.0),
                    ],
                    dim=-1,
                )
                geo_swap = torch.cat(
                    [
                        c3.clamp(-20.0, 20.0),
                        e3.clamp(0.0, 20.0),
                        torch.log(cv3.clamp(min=1e-5, max=1e2)),
                        vis_c.unsqueeze(-1),
                        out.rigidity_p_stat.unsqueeze(-1),
                        out.world_disp_4d.reshape(1, 31, -1).clamp(-10.0, 10.0),
                        out.residual_rot_flow.clamp(0.0, 10.0),
                    ],
                    dim=-1,
                )
                delta_geo = model.slots.entity_geo_enc(geo_swap) - model.slots.entity_geo_enc(geo_orig)
                ent_sw = model.slots.entity_out_norm(out.slot_tokens[:, 1:, :] + delta_geo)
                t_exp = res["text_ctx"].unsqueeze(1).expand(1, 31, -1)
                l_sw = model.g0_target_head(torch.cat([ent_sw, t_exp], dim=-1)).squeeze(-1)
                flipped = float(l_sw[0, k_dist].item()) > float(l_sw[0, k_tgt].item())
            swap_flipped += int(flipped)

    twins_n = sum(1 for v in twin_groups.values() if len(v) == 2)
    twins_both = sum(1 for v in twin_groups.values() if len(v) == 2 and all(v))

    relational_summary = {
        "n": rel_total,
        "rank_acc": round(rel_rank_ok / max(rel_total, 1), 4),
        "e2e_acc": round(rel_e2e_ok / max(rel_total, 1), 4),
        "twins_n": twins_n,
        "both_twins_correct": round(twins_both / max(twins_n, 1), 4),
        "causal_swap_eligible": swap_eligible,
        "causal_swap_flip_rate": round(swap_flipped / max(swap_eligible, 1), 4),
        "by_type": {
            rt: {
                "n": d["n"],
                "rank_acc": round(d["rank_ok"] / max(d["n"], 1), 4),
                "e2e_acc": round(d["e2e_ok"] / max(d["n"], 1), 4),
            }
            for rt, d in sorted(rel_by_type.items())
        },
    }

    # 3. Physical Viewpoint-Change Transformed 3D Position Error & Cross-View Identity Match!
    err_trans_gt_list = []
    err_trans_consist_list = []
    id_app_ok = 0
    id_joint_ok = 0
    id_total = 0

    for row in eval_multiview:
        rgb_a, p_a, geo_a = store.build_view_tensors(row["capture_id"], row["views_a"], device)
        rgb_b, p_b, geo_b = store.build_view_tensors(row["capture_id"], row["views_b"], device)
        T_ab = torch.tensor(row["T_a_to_b"], dtype=torch.float32, device=device)
        R_ab, t_ab = T_ab[:3, :3], T_ab[:3, 3]

        objs = row["shared_objs"]
        prompt = ", ".join(sorted({o["label"] for o in objs}))
        res_a = model.forward_with_readout(rgb_a, p_a, geo_a, [prompt])
        res_b = model.forward_with_readout(rgb_b, p_b, geo_b, [prompt])
        out_a, out_b = res_a["out"], res_b["out"]

        gt_boxes_a = torch.tensor([o["box_a"] for o in objs], dtype=torch.float32, device=device)
        gt_boxes_b = torch.tensor([o["box_b"] for o in objs], dtype=torch.float32, device=device)
        gt_pos_b = torch.tensor([o["pos_b"] for o in objs], dtype=torch.float32, device=device)

        ka = greedy_distinct_box_match(out_a.box_cxcywh[0, 0], gt_boxes_a)
        kb = greedy_distinct_box_match(out_b.box_cxcywh[0, 0], gt_boxes_b)

        pos_a_in_b = torch.einsum("ij,mj->mi", R_ab, out_a.center_3d[0, ka]) + t_ab.unsqueeze(0)  # [M, 3]
        pos_b_pred = out_b.center_3d[0, kb]  # [M, 3]

        e_gt = torch.norm(pos_a_in_b - gt_pos_b, dim=-1).cpu().tolist()
        e_con = torch.norm(pos_a_in_b - pos_b_pred, dim=-1).cpu().tolist()
        err_trans_gt_list.extend(e_gt)
        err_trans_consist_list.extend(e_con)

        # Cross-view identity retrieval among the M shared objects
        da = F.normalize(res_a["slot_desc"][0, ka], dim=-1)  # [M, D]
        db = F.normalize(res_b["slot_desc"][0, kb], dim=-1)  # [M, D]
        sim_app = da @ db.T  # [M, M]
        dist_mat = torch.cdist(pos_a_in_b, pos_b_pred)  # [M, M]
        sim_joint = sim_app - 0.5 * dist_mat

        m_cnt = len(objs)
        pred_app = sim_app.argmax(dim=-1).cpu().tolist()
        pred_joint = sim_joint.argmax(dim=-1).cpu().tolist()
        for mi in range(m_cnt):
            id_total += 1
            id_app_ok += int(pred_app[mi] == mi)
            id_joint_ok += int(pred_joint[mi] == mi)

    multiview_summary = {
        "n_pairs": len(eval_multiview),
        "n_shared_instances": id_total,
        "trans_3d_err_vs_gt_mean_m": round(float(np.mean(err_trans_gt_list)), 4),
        "trans_3d_err_vs_gt_median_m": round(float(np.median(err_trans_gt_list)), 4),
        "trans_3d_consist_mean_m": round(float(np.mean(err_trans_consist_list)), 4),
        "trans_3d_consist_median_m": round(float(np.median(err_trans_consist_list)), 4),
        "cross_view_id_app_top1": round(id_app_ok / max(id_total, 1), 4),
        "cross_view_id_joint_top1": round(id_joint_ok / max(id_total, 1), 4),
    }

    return {
        "tau": round(tau, 4),
        "grounding": grounding_summary,
        "relational": relational_summary,
        "multiview": multiview_summary,
    }


@torch.no_grad()
def profile_latency_and_vram(
    model: SlotProbeSystem,
    store: K1ProbeFeatureStore,
    sample_mv_row: Dict[str, Any],
    device: torch.device,
    warmup: int = 50,
    iters: int = 200,
) -> Dict[str, float]:
    """Profile batch-1, 2-view forward latency (ms mean/p50/p95) and peak VRAM (MiB) on GPU."""
    model.eval()
    rgb, patches, geo = store.build_view_tensors(sample_mv_row["capture_id"], sample_mv_row["views_a"], device)
    text_emb, text_mask, _ = model.text_enc(["the chair closest to the desk"], device)

    def _run_once():
        if model.arm == "bs3":
            return model.slots(rgb, patches, geo, text_embeds=text_emb, text_attention_mask=text_mask)
        return model.slots(rgb, patches, geo, text_embeds=text_emb)

    for _ in range(warmup):
        _run_once()
    torch.cuda.synchronize(device)
    torch.cuda.reset_peak_memory_stats(device)
    base_mem = torch.cuda.memory_allocated(device)

    times_ms = []
    for _ in range(iters):
        t0 = time.perf_counter()
        _run_once()
        torch.cuda.synchronize(device)
        times_ms.append((time.perf_counter() - t0) * 1000.0)

    peak_mem = torch.cuda.max_memory_allocated(device)
    n_params = sum(p.numel() for p in model.slots.parameters())
    arr = np.asarray(times_ms, dtype=np.float64)
    return {
        "slot_params_m": round(n_params / 1e6, 3),
        "latency_mean_ms": round(float(arr.mean()), 3),
        "latency_p50_ms": round(float(np.percentile(arr, 50)), 3),
        "latency_p95_ms": round(float(np.percentile(arr, 95)), 3),
        "peak_delta_vram_mib": round((peak_mem - base_mem) / (1024.0 ** 2), 2),
        "peak_total_vram_mib": round(peak_mem / (1024.0 ** 2), 2),
    }


# ---------------------------------------------------------------------------
# Equal-Budget Training Driver
# ---------------------------------------------------------------------------


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    with path.open() as f:
        return [json.loads(line) for line in f if line.strip()]


def train_and_eval_arm(
    arm: str,
    steps: int,
    lr: float,
    seed: int,
    store: K1ProbeFeatureStore,
    splits_data: Dict[str, List[Dict[str, Any]]],
    vocab: Dict[str, int],
    tag: str,
    device: torch.device,
) -> Dict[str, Any]:
    torch.manual_seed(seed)
    np.random.seed(seed)
    random.seed(seed)

    cfg = GeoControlSlotsConfig(
        num_slots=32,
        slot_dim=256,
        stem_dim=64,
        mask_size=28,
        num_heads=8,
        multiscale_grid_sizes=(4, 8),
        flow_horizons=(-1, 1, 4, 16),
    )
    model = SlotProbeSystem(arm=arm, cfg=cfg, d_patch_in=3072, d_text=256, vocab=vocab).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-2)

    def _lr_lambda(step: int) -> float:
        warmup = min(50, max(1, steps // 10))
        if step < warmup:
            return float(step + 1) / float(warmup)
        prog = float(step - warmup) / float(max(1, steps - warmup))
        return 0.05 + 0.95 * 0.5 * (1.0 + math.cos(math.pi * prog))

    sched = torch.optim.lr_scheduler.LambdaLR(opt, _lr_lambda)

    # Bucket grounding train_fit rows by tag for exact 40% micro / 30% empty / 30% ordinary sampling
    g_fit = splits_data["grounding_train_fit"]
    g_micro = [r for r in g_fit if r["area_bucket"] == "micro_<1pct"]
    g_empty = [r for r in g_fit if int(r["is_present"]) == 0]
    g_ord = [r for r in g_fit if int(r["is_present"]) == 1 and r["area_bucket"] != "micro_<1pct"]
    rel_fit = splits_data["relational_train_fit"]
    mv_fit = splits_data["multiview_train_fit"]

    # Deterministic identical batch sequence for both arms!
    rng = random.Random(seed + 1000)

    print(
        f"\n================ ARM [{arm.upper()}] START (steps={steps}, lr={lr}, seed={seed}) ================",
        flush=True,
    )
    t_start = time.time()
    torch.cuda.reset_peak_memory_stats(device)
    loss_hist = []

    model.train()
    for step in range(1, steps + 1):
        opt.zero_grad(set_to_none=True)

        # Matched multi-task mini-batch: 4 grounding (2 micro, 1 empty, 1 ordinary) + 2 relational + 1 multiview
        g_batch = [
            rng.choice(g_micro),
            rng.choice(g_micro),
            rng.choice(g_empty),
            rng.choice(g_ord),
        ]
        r_batch = [rng.choice(rel_fit), rng.choice(rel_fit)]
        m_row = rng.choice(mv_fit)

        l_g = sum(compute_grounding_loss(model, store, row, device) for row in g_batch) / float(len(g_batch))
        l_r = sum(compute_relational_loss(model, store, row, device) for row in r_batch) / float(len(r_batch))
        l_m = compute_multiview_loss(model, store, m_row, device)

        total_loss = l_g + 0.9 * l_r + 0.6 * l_m
        total_loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        sched.step()

        loss_hist.append((float(total_loss.item()), float(l_g.item()), float(l_r.item()), float(l_m.item())))
        if step % 50 == 0 or step == 1 or step == steps:
            recent = loss_hist[-50:]
            avg_t = sum(x[0] for x in recent) / len(recent)
            avg_g = sum(x[1] for x in recent) / len(recent)
            avg_r = sum(x[2] for x in recent) / len(recent)
            avg_m = sum(x[3] for x in recent) / len(recent)
            dt = time.time() - t_start
            print(
                f"[{arm.upper()}] step={step:4d}/{steps} loss={avg_t:.3f} "
                f"(g={avg_g:.3f}, r={avg_r:.3f}, mv={avg_m:.3f}) "
                f"lr={sched.get_last_lr()[0]:.2e} elapsed={dt:.1f}s",
                flush=True,
            )

    train_wall_s = time.time() - t_start
    train_peak_vram_mib = torch.cuda.max_memory_allocated(device) / (1024.0 ** 2)

    # Save checkpoint
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    torch.save(model.state_dict(), RESULTS_DIR / f"ckpt_{arm}_{tag}.pt")

    # Threshold calibration strictly on `thresh_calib` (20 unseen rooms)
    calib = calibrate_empty_threshold(model, store, splits_data["grounding_thresh_calib"], device, target_fpr=0.045)
    print(f"[{arm.upper()}] CALIB (20 unseen rooms): {calib}", flush=True)

    # Single-shot evaluation on strictly room-disjoint `eval_dev` (22 unseen rooms)
    t_eval = time.time()
    eval_res = evaluate_eval_dev(
        model,
        store,
        splits_data["grounding_eval_dev"],
        splits_data["relational_eval_dev"],
        splits_data["multiview_eval_dev"],
        tau=calib["tau"],
        device=device,
    )
    eval_wall_s = time.time() - t_eval
    print(f"[{arm.upper()}] EVAL_DEV (22 unseen rooms, {eval_wall_s:.1f}s): {json.dumps(eval_res)}", flush=True)

    # Latency & VRAM profiling (batch 1, 2 views)
    prof = profile_latency_and_vram(model, store, splits_data["multiview_eval_dev"][0], device)
    print(f"[{arm.upper()}] PROFILE (batch=1, 2-view): {prof}", flush=True)

    return {
        "arm": arm,
        "steps": steps,
        "lr": lr,
        "seed": seed,
        "train_wall_s": round(train_wall_s, 2),
        "ms_per_step": round(1000.0 * train_wall_s / max(steps, 1), 2),
        "train_peak_vram_mib": round(train_peak_vram_mib, 2),
        "final_loss_avg50": round(sum(x[0] for x in loss_hist[-50:]) / len(loss_hist[-50:]), 4),
        "calib": calib,
        "eval_dev": eval_res,
        "profile": prof,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--steps", type=int, default=1600)
    parser.add_argument("--lr", type=float, default=5e-4)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--tag", type=str, default="v2")
    args = parser.parse_args()

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"[INIT] Running controlled G0 vs BS3 A/B probe (tag={args.tag}) on {device} ({torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'cpu'})", flush=True)

    splits_data = {
        "grounding_train_fit": load_jsonl(DATA_DIR / "grounding_train_fit.jsonl"),
        "grounding_thresh_calib": load_jsonl(DATA_DIR / "grounding_thresh_calib.jsonl"),
        "grounding_eval_dev": load_jsonl(DATA_DIR / "grounding_eval_dev.jsonl"),
        "relational_train_fit": load_jsonl(DATA_DIR / "relational_train_fit.jsonl"),
        "relational_eval_dev": load_jsonl(DATA_DIR / "relational_eval_dev.jsonl"),
        "multiview_train_fit": load_jsonl(DATA_DIR / "multiview_train_fit.jsonl"),
        "multiview_eval_dev": load_jsonl(DATA_DIR / "multiview_eval_dev.jsonl"),
    }
    # Build exact word vocab STRICTLY from train_fit prompts ONLY (zero eval_dev leakage!)
    fit_prompts = (
        [r["query_text"] for r in splits_data["grounding_train_fit"]]
        + [r["query_text"] for r in splits_data["relational_train_fit"]]
        + [", ".join(sorted({o["label"] for o in r["shared_objs"]})) for r in splits_data["multiview_train_fit"]]
    )
    vocab = PromptTextEncoder.build_train_fit_vocab(fit_prompts)
    print(f"[VOCAB] Built train_fit-only vocab with {len(vocab)} unique words (zero eval_dev leakage)", flush=True)

    store = K1ProbeFeatureStore(max_cached_caps=140)

    res_g0 = train_and_eval_arm("g0", args.steps, args.lr, args.seed, store, splits_data, vocab, args.tag, device)
    torch.cuda.empty_cache()
    res_bs3 = train_and_eval_arm("bs3", args.steps, args.lr, args.seed, store, splits_data, vocab, args.tag, device)

    # Evaluate strict Astra BS3 Kill/Promote Criteria!
    g0_e = res_g0["eval_dev"]
    b3_e = res_bs3["eval_dev"]

    d_micro_pp = 100.0 * (b3_e["grounding"]["micro_<1pct"]["recall_25"] - g0_e["grounding"]["micro_<1pct"]["recall_25"])
    d_rel_rank_pp = 100.0 * (b3_e["relational"]["rank_acc"] - g0_e["relational"]["rank_acc"])
    d_rel_e2e_pp = 100.0 * (b3_e["relational"]["e2e_acc"] - g0_e["relational"]["e2e_acc"])
    d_twins_pp = 100.0 * (b3_e["relational"]["both_twins_correct"] - g0_e["relational"]["both_twins_correct"])
    b3_fpr_pct = 100.0 * b3_e["grounding"]["empty_fpr"]

    g0_err = g0_e["multiview"]["trans_3d_err_vs_gt_mean_m"]
    b3_err = b3_e["multiview"]["trans_3d_err_vs_gt_mean_m"]
    rel_err_red_pct = 100.0 * (g0_err - b3_err) / max(g0_err, 1e-6)

    g0_con = g0_e["multiview"]["trans_3d_consist_mean_m"]
    b3_con = b3_e["multiview"]["trans_3d_consist_mean_m"]
    rel_con_red_pct = 100.0 * (g0_con - b3_con) / max(g0_con, 1e-6)

    checks = {
        "micro_recall_delta_pp": round(d_micro_pp, 2),
        "micro_recall_pass_ge_15pp": d_micro_pp >= 15.0,
        "rel_rank_delta_pp": round(d_rel_rank_pp, 2),
        "rel_e2e_delta_pp": round(d_rel_e2e_pp, 2),
        "rel_twins_delta_pp": round(d_twins_pp, 2),
        "rel_pass_ge_15pp": max(d_rel_rank_pp, d_rel_e2e_pp) >= 15.0,
        "empty_fpr_pct": round(b3_fpr_pct, 2),
        "empty_fpr_pass_le_5pct": b3_fpr_pct <= 5.0,
        "trans_3d_err_reduction_pct": round(rel_err_red_pct, 2),
        "trans_3d_consist_reduction_pct": round(rel_con_red_pct, 2),
        "trans_3d_err_pass_ge_20pct": rel_err_red_pct >= 20.0,
        "causal_swap_flip_rate_pct": round(100.0 * b3_e["relational"]["causal_swap_flip_rate"], 2),
        "causal_swap_pass": b3_e["relational"]["causal_swap_flip_rate"] >= 0.70,
    }
    all_pass = (
        checks["micro_recall_pass_ge_15pp"]
        and checks["rel_pass_ge_15pp"]
        and checks["empty_fpr_pass_le_5pct"]
        and checks["trans_3d_err_pass_ge_20pct"]
        and checks["causal_swap_pass"]
    )
    verdict = "PROMOTE" if all_pass else "PARTIAL_OR_KILL"

    summary = {
        "verdict": verdict,
        "checks": checks,
        "g0": res_g0,
        "bs3": res_bs3,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = RESULTS_DIR / f"ab_probe_summary_{args.tag}.json"
    out_path.write_text(json.dumps(summary, indent=2))
    print(f"\n================ FINAL A/B SUMMARY ({verdict}) ================", flush=True)
    print(json.dumps(checks, indent=2), flush=True)
    print(f"Saved full results -> {out_path}", flush=True)


if __name__ == "__main__":
    main()
