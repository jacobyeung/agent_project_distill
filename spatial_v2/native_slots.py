"""100% Differentiable Live GeoControlSlots (K=32) + High-Res RGB Stem + Gated Layer 16/24 Cross-Attn.

Implements Astra 6.2 Deployable Graph items 5–8 & Blocker B fixes:
  - Shallow shared high-res RGB stem + differentiable `F.grid_sample` (`28x28` masklets) +
    fixed full-frame multiscale grid so missed coarse boxes can recover (NO argmax crop, NO
    thresholded mask, NO external SAM 3 call, ZERO `.detach()` on student depth/pose/memory!).
  - `K = 32` soft queries (`1` camera/scale + `31` entity/region slots) predicting per-view
    presence, occlusion (separate from empty-space absence), soft box center/extent, foreground
    masklet weights, 3D center/extent, visibility, covariance, rigidity `p_stat`, and ego-decoupled
    4D world displacement at offsets `{-1, +1, +4, +16}` (plus per-patch residual flow norm).
  - Optional world->robot-base or gravity-level nav transform via calibrated hand-eye/FK with
    explicit validity flag (view-0 gravity-leveled fallback if unknown, never oracle extrinsics).
  - Causal streaming state (`GeoSlotStreamState`) with soft confidence-weighted read/write across
    overlapping windows and strictly causal per-timestep slot tokens (`t <= now` only).
  - Zero-init `GatedSlotCrossAttention` reading the 32 slots at LLM layers 16 and 24 with
    normal-init projections (`tanh(g) * W(...)`, never double zero-init!).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

from .config import GeoControlSlotsConfig
from .epi_adapter import RMSNorm
from .micro_grounder import QwenMicroGrounderOutput
from .native_depth import NativeGeometryOutput
from .stream_state import StructuredEntityState


@dataclass
class GeoSlotStreamState:
    """Bounded 32-slot recurrent streaming state updated by soft confidence-weighted read/write."""

    slot_tokens: torch.Tensor   # [B, 32, slot_dim]
    slot_conf: torch.Tensor     # [B, 32, 1]
    step_count: int = 0
    last_timestamp: Optional[torch.Tensor] = None  # [B] latest valid frame timestamp summarized into state

    def detach_state(self) -> "GeoSlotStreamState":
        return GeoSlotStreamState(
            slot_tokens=self.slot_tokens.detach(),
            slot_conf=self.slot_conf.detach(),
            step_count=self.step_count,
            last_timestamp=self.last_timestamp.detach() if self.last_timestamp is not None else None,
        )


@dataclass
class GeoControlSlotsOutput:
    """Unified 32-slot grounding, 3D geometry, and 4D motion representation."""

    slot_tokens: torch.Tensor               # [B, 32, slot_dim] (slot 0 = cam/scale, slots 1..31 = entities)
    slot_tokens_per_view: torch.Tensor      # [B, N, 32, slot_dim] (causal per-view slots for streaming)
    presence_logits: torch.Tensor           # [B, N, 31]
    presence_prob: torch.Tensor             # [B, N, 31]
    occlusion_prob: torch.Tensor            # [B, N, 31]
    empty_prob: torch.Tensor                # [B, N, 31]
    box_cxcywh: torch.Tensor                # [B, N, 31, 4] normalized (cx, cy, w, h) in (0, 1)
    masklet_logits: torch.Tensor            # [B, N, 31, 28, 28]
    masklet_weights: torch.Tensor           # [B, N, 31, 28, 28]
    center_3d: torch.Tensor                 # [B, 31, 3] (in robot base frame if valid else canonical view-0)
    extent_3d: torch.Tensor                 # [B, 31, 3]
    cov_3d: torch.Tensor                    # [B, 31, 3]
    visibility: torch.Tensor                # [B, N, 31]
    rigidity_p_stat: torch.Tensor           # [B, 31]
    world_disp_4d: torch.Tensor             # [B, 31, H_flow, 3]
    residual_rot_flow: torch.Tensor         # [B, 31, H_flow]
    base_transform_valid: torch.Tensor      # [B] bool
    next_state: GeoSlotStreamState          # updated streaming state
    cov_3x3: Optional[torch.Tensor] = None          # [B, 31, 3, 3] full SPD localization cov (structured_se3)
    cov_spatial_3x3: Optional[torch.Tensor] = None  # [B, 31, 3, 3] full SPD spatial extent cov (structured_se3)
    qmg_bridge_out: Optional[object] = None         # QMGSE3BridgeOutput for query-conditioned primary slot
    entity_state: Optional[StructuredEntityState] = None  # Explicit FP32 structured geometric memory
    # Spatial-V2 v1.1 QueryConditionedSE3RelationalSlots outputs (all None when enable_relational_slots=False)
    rel_tokens: Optional[torch.Tensor] = None       # [B, 4, slot_dim] relational slot tokens
    rel_alpha: Optional[torch.Tensor] = None        # [B, 3, 31] sharp role-binding weights
    rel_beta: Optional[torch.Tensor] = None         # [B, 2, N] camera-binding weights
    rel_cos_chiral: Optional[torch.Tensor] = None   # [B] gravity-aligned chiral cosine
    rel_sin_chiral: Optional[torch.Tensor] = None   # [B] gravity-aligned chiral sine (O(3) mirror antisymmetric)


class HighResRGBStem(nn.Module):
    """Shallow shared high-res RGB stem preserving <1%-area micro-object details for 28x28 masklets."""

    def __init__(self, out_dim: int = 64) -> None:
        super().__init__()
        mid = max(out_dim // 2, 16)
        self.net = nn.Sequential(
            nn.Conv2d(3, mid, kernel_size=3, stride=2, padding=1),
            nn.GroupNorm(min(8, mid), mid),
            nn.SiLU(),
            nn.Conv2d(mid, out_dim, kernel_size=3, stride=1, padding=1),
            nn.GroupNorm(min(8, out_dim), out_dim),
            nn.SiLU(),
        )

    def forward(self, rgb: torch.Tensor) -> torch.Tensor:
        # rgb: [B, N, 3, H, W] -> [B, N, stem_dim, H/2, W/2]
        bsz, n_views, c, h, w = rgb.shape
        y = self.net(rgb.reshape(bsz * n_views, c, h, w).float())
        return y.reshape(bsz, n_views, y.shape[1], y.shape[2], y.shape[3])


def build_differentiable_box_grid(
    box_cxcywh: torch.Tensor,
    mask_size: int = 28,
) -> torch.Tensor:
    """Build differentiable `F.grid_sample` affine sampling grid `[..., mask_size, mask_size, 2]`.

    `box_cxcywh` holds normalized `(cx, cy, w, h)` in `(0, 1)`. Maps linearly into `[-1, 1]`
    with zero discrete indexing, zero argmax cropping, and full gradient flow wrt `(cx, cy, w, h)`.
    """
    cx = box_cxcywh[..., 0:1] * 2.0 - 1.0
    cy = box_cxcywh[..., 1:2] * 2.0 - 1.0
    bw = box_cxcywh[..., 2:3]  # half-span in [-1, 1] equals w
    bh = box_cxcywh[..., 3:4]

    lin = torch.linspace(-1.0, 1.0, mask_size, device=box_cxcywh.device, dtype=torch.float32)
    gy, gx = torch.meshgrid(lin, lin, indexing="ij")  # [M, M]

    prefix_shape = box_cxcywh.shape[:-1]
    view_ones = [1] * len(prefix_shape)
    gx_e = gx.view(*view_ones, mask_size, mask_size)
    gy_e = gy.view(*view_ones, mask_size, mask_size)

    grid_x = cx.unsqueeze(-1) + bw.unsqueeze(-1) * gx_e
    grid_y = cy.unsqueeze(-1) + bh.unsqueeze(-1) * gy_e
    return torch.stack([grid_x, grid_y], dim=-1)


class GeoControlSlots(nn.Module):
    """K=32 differentiable soft grounding, 3D lift, and 4D motion slots (`1` camera + `31` entities)."""

    def __init__(self, cfg: GeoControlSlotsConfig, d_patch_in: int, d_text_in: int) -> None:
        super().__init__()
        if cfg.num_slots < 2:
            raise ValueError(f"GeoControlSlots requires num_slots >= 2, got {cfg.num_slots}")
        self.cfg = cfg
        self.num_slots = int(cfg.num_slots)
        self.num_entities = self.num_slots - 1
        self.slot_dim = int(cfg.slot_dim)
        self.mask_size = int(cfg.mask_size)
        self.n_horiz = len(cfg.flow_horizons)

        # 1. Shared shallow high-res RGB stem for differentiable 28x28 masklet sampling
        self.rgb_stem = HighResRGBStem(out_dim=cfg.stem_dim)

        # 2. Learned 32 soft queries (slot 0 = camera/scale, slots 1..31 = entities)
        self.slot_queries = nn.Parameter(torch.randn(1, self.num_slots, self.slot_dim) * 0.02)

        # Optional instruction conditioning for entity queries
        self.text_proj = nn.Linear(d_text_in, self.slot_dim, bias=False)
        self.text_norm = RMSNorm(self.slot_dim)
        self.text_cross_attn = nn.MultiheadAttention(self.slot_dim, cfg.num_heads, batch_first=True)

        # 3. Multiscale full-frame context grid (so a missed coarse box can recover!)
        # Combines pre-merge patch features + stem features + 3D pointmap + depth + confidence
        self.patch_proj = nn.Linear(d_patch_in + 5, self.slot_dim)
        self.ms_norm = RMSNorm(self.slot_dim)
        self.ms_cross_attn = nn.MultiheadAttention(self.slot_dim, cfg.num_heads, batch_first=True)
        self.ms_ffn = nn.Sequential(
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, self.slot_dim * 2),
            nn.GELU(),
            nn.Linear(self.slot_dim * 2, self.slot_dim),
        )

        # 4. Per-view soft box, presence, and occlusion predictor for the 31 entity slots
        self.box_head = nn.Sequential(
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, self.slot_dim),
            nn.SiLU(),
            nn.Linear(self.slot_dim, 6),  # [cx_logit, cy_logit, w_logit, h_logit, presence_logit, occ_logit]
        )
        # Spread initial soft boxes over the image canvas so every slot samples distinct regions on step 0
        with torch.no_grad():
            self.box_head[-1].bias.zero_()
            self.box_head[-1].bias[2] = -0.5  # moderate initial box width (~0.38)
            self.box_head[-1].bias[3] = -0.5

        # 5. Differentiable 28x28 masklet foreground weight predictor on grid_sampled high-res stem + 3D
        sample_ch = cfg.stem_dim + 3 + 1 + 1 + self.n_horiz * 3  # stem + P_world + conf + p_stat + flow_4d
        self.mask_query_proj = nn.Linear(self.slot_dim, cfg.stem_dim)
        self.masklet_conv = nn.Sequential(
            nn.Conv2d(sample_ch, cfg.stem_dim, kernel_size=3, padding=1),
            nn.GroupNorm(min(8, cfg.stem_dim), cfg.stem_dim),
            nn.SiLU(),
            nn.Conv2d(cfg.stem_dim, 1, kernel_size=1),
        )
        self.mask_feat_proj = nn.Linear(cfg.stem_dim, self.slot_dim)

        # 6. 3D + 4D geometric summary encoder into entity slot tokens
        # [center(3), extent(3), cov(3), visibility_mean(1), p_stat(1), disp_4d(H*3), res_rot_flow(H)]
        ent_geo_dim = 3 + 3 + 3 + 1 + 1 + self.n_horiz * 3 + self.n_horiz
        self.entity_geo_enc = nn.Sequential(
            nn.Linear(ent_geo_dim, self.slot_dim),
            nn.SiLU(),
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, self.slot_dim),
        )
        self.entity_out_norm = RMSNorm(self.slot_dim)

        # 7. Camera/scale slot (index 0) encoder
        # [rot_6d_mean(6), trans_mean(3), gravity_mean(3), log_fx(1), log_fy(1), log_s_cam(1), log_s_anchor(1), scale_unc(1), base_valid(1)]
        self.cam_slot_enc = nn.Sequential(
            nn.Linear(18, self.slot_dim),
            nn.SiLU(),
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, self.slot_dim),
        )
        self.cam_out_norm = RMSNorm(self.slot_dim)

        # 8. Soft confidence-weighted streaming state update gate
        self.stream_gate = nn.Sequential(
            nn.Linear(self.slot_dim * 2 + 2, self.slot_dim),
            nn.SiLU(),
            nn.Linear(self.slot_dim, self.slot_dim),
        )
        self.stream_conf_head = nn.Linear(self.slot_dim, 1)

    def _snapshot_fp32(self) -> dict[str, torch.Tensor]:
        return {
            k: v.detach().float().clone()
            for k, v in self.state_dict().items()
            if torch.is_floating_point(v)
        }

    def _restore_fp32(self, snap: dict[str, torch.Tensor]) -> None:
        super().float()
        cur = dict(self.named_parameters())
        cur.update(dict(self.named_buffers()))
        with torch.no_grad():
            for k, saved in snap.items():
                if k in cur and torch.is_floating_point(cur[k]):
                    cur[k].data.copy_(saved.to(device=cur[k].device, dtype=torch.float32))

    def to(self, *args, **kwargs) -> "GeoControlSlots":
        snap = self._snapshot_fp32()
        res = super().to(*args, **kwargs)
        self._restore_fp32(snap)
        return res

    def bfloat16(self) -> "GeoControlSlots":
        snap = self._snapshot_fp32()
        res = super().bfloat16()
        self._restore_fp32(snap)
        return res

    def half(self) -> "GeoControlSlots":
        snap = self._snapshot_fp32()
        res = super().half()
        self._restore_fp32(snap)
        return res

    @staticmethod
    def _transform_to_robot_base(
        center_3d: torch.Tensor,
        extent_3d: torch.Tensor,
        cov_3x3: torch.Tensor,
        world_disp_4d: torch.Tensor,
        world_to_base_T: Optional[torch.Tensor],
        base_transform_valid: Optional[torch.Tensor],
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        """Convert world->robot-base via calibrated hand-eye/FK when valid; view-0 fallback otherwise.

        Transforms 3D covariance properly as `Sigma_base = R_wb @ Sigma_world @ R_wb^T` and extracts
        its robot-base diagonal variances so X/Y variances rotate consistently with centers & extents.
        """
        bsz = center_3d.shape[0]
        device = center_3d.device
        cov_diag_world = torch.diagonal(cov_3x3, dim1=-2, dim2=-1).clamp(min=1e-5)
        if world_to_base_T is None:
            return (
                center_3d,
                extent_3d,
                cov_diag_world,
                world_disp_4d,
                torch.zeros((bsz,), dtype=torch.bool, device=device),
            )

        T = world_to_base_T.float()
        finite_T = torch.isfinite(T).all(dim=(-2, -1))
        if base_transform_valid is None:
            valid = finite_T
        else:
            valid = base_transform_valid.bool().view(bsz) & finite_T

        T_safe = torch.where(
            valid[:, None, None],
            T,
            torch.eye(4, device=device, dtype=torch.float32).unsqueeze(0).expand(bsz, 4, 4),
        )
        R_wb = T_safe[:, :3, :3]  # [B, 3, 3]
        t_wb = T_safe[:, :3, 3]   # [B, 3]

        c_base = torch.einsum("bij,bkj->bki", R_wb, center_3d) + t_wb.unsqueeze(1)
        # Exact covariance transform in robot base frame: Sigma_base = R_wb @ Sigma_world @ R_wb^T
        cov_3x3_base = torch.einsum("bij,bkjl,bml->bkim", R_wb, cov_3x3, R_wb)
        cov_diag_base = torch.diagonal(cov_3x3_base, dim1=-2, dim2=-1).clamp(min=1e-5)
        e_base = torch.sqrt(cov_diag_base + 1e-6)
        d_base = torch.einsum("bij,bkhj->bkhi", R_wb, world_disp_4d)

        v3 = valid[:, None, None]
        v4 = valid[:, None, None, None]
        return (
            torch.where(v3, c_base, center_3d),
            torch.where(v3, e_base, extent_3d),
            torch.where(v3, cov_diag_base, cov_diag_world),
            torch.where(v4, d_base, world_disp_4d),
            valid,
        )

    def _encode_camera_slot(
        self,
        geo_out: NativeGeometryOutput,
        base_valid_f: torch.Tensor,
        view_mask: torch.Tensor,
        streaming_causal: bool = False,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """Encode Slot 0 (camera/scale/gravity/validity summary) both clip-level and causal per-view."""
        bsz, n_views = view_mask.shape
        vm_f = view_mask.float()

        r6 = geo_out.pose_out.rot_6d.float()  # [B, N, 6]
        tr = geo_out.pose_out.trans_canon.float()  # [B, N, 3]
        gr = geo_out.pose_out.gravity.float()  # [B, N, 3]
        lfx = geo_out.pose_out.log_fx_w.float().unsqueeze(-1)  # [B, N, 1]
        lfy = geo_out.pose_out.log_fy_h.float().unsqueeze(-1)  # [B, N, 1]

        s_cam_log = torch.log(geo_out.s_cam.float().clamp(min=1e-4))
        s_cam_bn = s_cam_log.unsqueeze(-1) if s_cam_log.ndim == 2 else s_cam_log[:, None, None].expand(bsz, n_views, 1)
        s_anc_log = torch.log(geo_out.s_anchor.float().clamp(min=1e-4))
        s_anc_bn = s_anc_log.unsqueeze(-1) if s_anc_log.ndim == 2 else s_anc_log[:, None, None].expand(bsz, n_views, 1)
        s_unc_bn = (
            geo_out.scale_uncertainty.float().unsqueeze(-1)
            if geo_out.scale_uncertainty.ndim == 2
            else geo_out.scale_uncertainty.float()[:, None, None].expand(bsz, n_views, 1)
        )
        bv_bn = base_valid_f[:, None, None].expand(bsz, n_views, 1)

        per_view_vec = torch.cat([r6, tr, gr, lfx, lfy, s_cam_bn, s_anc_bn, s_unc_bn, bv_bn], dim=-1)  # [B, N, 18]
        if streaming_causal and n_views > 1:
            cum_vm = torch.cumsum(vm_f, dim=1).clamp_min(1.0).unsqueeze(-1)
            per_view_pool = torch.cumsum(per_view_vec * vm_f.unsqueeze(-1), dim=1) / cum_vm
        else:
            per_view_pool = per_view_vec
        cam_slot_per_view = self.cam_out_norm(
            self.slot_queries[:, 0:1, :].float().expand(bsz, n_views, -1) + self.cam_slot_enc(per_view_pool)
        )  # [B, N, D]

        clip_vec = (per_view_vec * vm_f.unsqueeze(-1)).sum(dim=1) / vm_f.sum(dim=1, keepdim=True).clamp_min(1.0)
        cam_slot_clip = self.cam_out_norm(
            self.slot_queries[:, 0, :].float().expand(bsz, -1) + self.cam_slot_enc(clip_vec)
        )  # [B, D]
        return cam_slot_clip, cam_slot_per_view

    def forward(
        self,
        rgb: torch.Tensor,
        patch_tokens: torch.Tensor,
        geo_out: NativeGeometryOutput,
        text_embeds: Optional[torch.Tensor] = None,
        text_attention_mask: Optional[torch.Tensor] = None,
        view_mask: Optional[torch.Tensor] = None,
        world_to_base_T: Optional[torch.Tensor] = None,
        base_transform_valid: Optional[torch.Tensor] = None,
        prev_state: Optional[GeoSlotStreamState] = None,
        timestamps: Optional[torch.Tensor] = None,
        streaming_causal: bool = False,
    ) -> GeoControlSlotsOutput:
        device_type = rgb.device.type
        with torch.amp.autocast(device_type=device_type, enabled=False):
            return self._forward_fp32(
                rgb=rgb,
                patch_tokens=patch_tokens,
                geo_out=geo_out,
                text_embeds=text_embeds,
                text_attention_mask=text_attention_mask,
                view_mask=view_mask,
                world_to_base_T=world_to_base_T,
                base_transform_valid=base_transform_valid,
                prev_state=prev_state,
                timestamps=timestamps,
                streaming_causal=streaming_causal,
            )

    def _forward_fp32(
        self,
        rgb: torch.Tensor,
        patch_tokens: torch.Tensor,
        geo_out: NativeGeometryOutput,
        text_embeds: Optional[torch.Tensor] = None,
        text_attention_mask: Optional[torch.Tensor] = None,
        view_mask: Optional[torch.Tensor] = None,
        world_to_base_T: Optional[torch.Tensor] = None,
        base_transform_valid: Optional[torch.Tensor] = None,
        prev_state: Optional[GeoSlotStreamState] = None,
        timestamps: Optional[torch.Tensor] = None,
        streaming_causal: bool = False,
    ) -> GeoControlSlotsOutput:
        bsz, n_views, _, h_rgb, w_rgb = rgb.shape
        h2, w2 = geo_out.pmap_world.shape[2], geo_out.pmap_world.shape[3]
        device = rgb.device
        k_ent = self.num_entities
        m = self.mask_size

        vm = torch.ones((bsz, n_views), dtype=torch.bool, device=device) if view_mask is None else view_mask.bool()
        vm_f = vm.float()

        # Fail-closed guard against overlapping / non-finite streaming windows (P1.1)
        cur_last_ts: Optional[torch.Tensor] = None
        if streaming_causal and prev_state is not None:
            if prev_state.last_timestamp is None:
                raise ValueError(
                    "Causal streaming with prev_state requires a finite prev_state.last_timestamp (got None); "
                    "refusing to blend unverified state into current window."
                )
            prev_ts = prev_state.last_timestamp.to(device=device, dtype=torch.float32).view(bsz)
            if not bool(torch.isfinite(prev_ts).all()):
                raise ValueError(
                    f"Non-finite prev_state.last_timestamp rejected in causal streaming mode: {prev_ts.tolist()}"
                )
            if timestamps is None:
                raise ValueError(
                    "Causal streaming with prev_state requires explicit finite timestamps to verify non-overlapping window ordering."
                )

        if timestamps is not None:
            ts_f = timestamps.float()
            if ts_f.ndim == 2 and ts_f.shape == (bsz, n_views):
                if streaming_causal and bool(vm.any()):
                    valid_ts_vals = ts_f[vm]
                    if not bool(torch.isfinite(valid_ts_vals).all()):
                        raise ValueError(
                            "Non-finite timestamp detected on a valid frame in causal streaming mode; failing closed."
                        )
                if streaming_causal and prev_state is not None:
                    assert prev_state.last_timestamp is not None
                    prev_ts = prev_state.last_timestamp.to(device=device, dtype=torch.float32).view(bsz)
                    # Check earliest valid timestamp in current window
                    inf_pos = torch.full_like(ts_f, float("inf"))
                    earliest_valid_ts = torch.where(vm, ts_f, inf_pos).min(dim=1).values
                    has_valid = vm.any(dim=1)
                    if bool((has_valid & (earliest_valid_ts <= prev_ts)).any()):
                        raise ValueError(
                            "Overlapping causal streaming window rejected: current window contains frame(s) "
                            f"at timestamp <= prev_state.last_timestamp ({earliest_valid_ts.tolist()} <= {prev_ts.tolist()}). "
                            "Blending prev_state computed from a later frame into an earlier overlapping frame violates streaming causality."
                        )
                neg_inf = torch.full_like(ts_f, float("-inf"))
                cur_last_ts = torch.where(vm, ts_f, neg_inf).max(dim=1).values
                cur_last_ts = torch.where(
                    vm.any(dim=1),
                    cur_last_ts,
                    prev_state.last_timestamp.to(device=device, dtype=torch.float32)
                    if (prev_state is not None and prev_state.last_timestamp is not None)
                    else torch.zeros((bsz,), device=device, dtype=torch.float32),
                )
            elif streaming_causal and prev_state is not None:
                raise ValueError(
                    f"Causal streaming with prev_state requires timestamps of shape {(bsz, n_views)}, got {tuple(ts_f.shape)}"
                )

        # 1. Shallow high-res RGB stem [B, N, C_stem, H/2, W/2]
        hi_rgb = self.rgb_stem(rgb)  # fp32 live

        # 2. Build instruction-conditioned entity queries [B, 31, D]
        # CRITICAL (P0.5): mask out ALL assistant answer tokens AND padding tokens so no future
        # gold-answer token can leak through GeoControlSlots back to earlier LM positions!
        q_ent = self.slot_queries[:, 1:, :].float().expand(bsz, -1, -1)
        if text_embeds is not None and text_embeds.shape[1] > 0:
            if text_attention_mask is not None:
                t_mask = text_attention_mask.bool()  # [B, L_text], True = allowed prompt token
                has_any_tok = t_mask.any(dim=1)  # [B]
                # Zero out masked positions BEFORE projection so masked tokens contribute exact 0.0
                safe_text = torch.where(
                    t_mask.unsqueeze(-1),
                    text_embeds.float(),
                    torch.zeros_like(text_embeds.float()),
                )
                t_kv = self.text_norm(self.text_proj(safe_text))
                # Guard all-masked batch rows against NaN in MultiheadAttention by keeping index 0 unmasked
                # during the call and zeroing the cross-attention output for all-masked rows.
                safe_mask = t_mask.clone()
                if not bool(has_any_tok.all()):
                    safe_mask[~has_any_tok, 0] = True
                q_txt, _ = self.text_cross_attn(
                    q_ent, t_kv, t_kv, key_padding_mask=~safe_mask, need_weights=False
                )
                q_txt = q_txt * has_any_tok.float()[:, None, None]
                q_ent = q_ent + q_txt
            else:
                t_kv = self.text_norm(self.text_proj(text_embeds.float()))
                q_txt, _ = self.text_cross_attn(q_ent, t_kv, t_kv, need_weights=False)
                q_ent = q_ent + q_txt

        # 3. Fixed full-frame multiscale grid (so missed coarse boxes can always recover!)
        p_grid = patch_tokens.float().reshape(bsz, n_views, h2, w2, -1)
        conf_grid = torch.exp(-0.5 * geo_out.depth_out.log_var_depth.float()).clamp(0.05, 20.0)
        geo_cat = torch.cat(
            [
                p_grid,
                geo_out.pmap_world.float().clamp(-20.0, 20.0),
                geo_out.depth_out.log_depth.float().unsqueeze(-1),
                conf_grid.unsqueeze(-1),
            ],
            dim=-1,
        )  # [B, N, H2, W2, d_patch + 5]
        patch_d = self.patch_proj(geo_cat).permute(0, 1, 4, 2, 3).reshape(bsz * n_views, self.slot_dim, h2, w2)

        ms_parts = []
        for g_sz in self.cfg.multiscale_grid_sizes:
            pooled = F.adaptive_avg_pool2d(patch_d, (g_sz, g_sz))
            ms_parts.append(pooled.flatten(2).transpose(1, 2))  # [B*N, g^2, D]
        ms_mem = self.ms_norm(torch.cat(ms_parts, dim=1))  # [B*N, L_ms, D]

        q_view = q_ent.unsqueeze(1).expand(bsz, n_views, k_ent, self.slot_dim).reshape(bsz * n_views, k_ent, self.slot_dim)
        q_ms, _ = self.ms_cross_attn(q_view, ms_mem, ms_mem, need_weights=False)
        q_view = q_view + q_ms
        q_view = q_view + self.ms_ffn(q_view)  # [B*N, 31, D]
        q_view_bn = q_view.reshape(bsz, n_views, k_ent, self.slot_dim)

        # 4. Predict per-view soft boxes (cx, cy, w, h), presence, and occlusion (separate from empty space)
        box_raw = self.box_head(q_view_bn)  # [B, N, 31, 6]
        cx = torch.sigmoid(box_raw[..., 0])
        cy = torch.sigmoid(box_raw[..., 1])
        bw = 0.04 + 0.96 * torch.sigmoid(box_raw[..., 2])
        bh = 0.04 + 0.96 * torch.sigmoid(box_raw[..., 3])
        box_cxcywh = torch.stack([cx, cy, bw, bh], dim=-1)  # [B, N, 31, 4]

        presence_logits = box_raw[..., 4]
        presence_prob = torch.sigmoid(presence_logits) * vm_f.unsqueeze(-1)
        occlusion_prob = torch.sigmoid(box_raw[..., 5])
        empty_prob = (1.0 - presence_prob) * vm_f.unsqueeze(-1)
        visibility = (presence_prob * (1.0 - occlusion_prob)).clamp(min=1e-4, max=1.0) * vm_f.unsqueeze(-1)

        # 5. Differentiable F.grid_sample (28x28 masklets) on high-res RGB stem + live 3D + 4D flow
        grid_bnk = build_differentiable_box_grid(box_cxcywh, mask_size=m).reshape(bsz * n_views * k_ent, m, m, 2)

        pmap_ch = geo_out.pmap_world.float().permute(0, 1, 4, 2, 3).reshape(bsz * n_views, 3, h2, w2)
        conf_ch = conf_grid.reshape(bsz * n_views, 1, h2, w2)
        pstat_ch = geo_out.depth_out.p_stat.float().reshape(bsz * n_views, 1, h2, w2)
        flow_ch = (
            geo_out.depth_out.delta_p_obj.float()
            .reshape(bsz * n_views, h2, w2, self.n_horiz * 3)
            .permute(0, 3, 1, 2)
        )
        geo_map = torch.cat([pmap_ch, conf_ch, pstat_ch, flow_ch], dim=1)  # [B*N, 5+3H, H2, W2]

        hi_flat = hi_rgb.reshape(bsz * n_views, hi_rgb.shape[2], hi_rgb.shape[3], hi_rgb.shape[4])
        grid_v = grid_bnk.reshape(bsz * n_views, k_ent * m, m, 2)
        sampled_rgb = F.grid_sample(hi_flat, grid_v, mode="bilinear", padding_mode="border", align_corners=False)
        sampled_geo = F.grid_sample(geo_map, grid_v, mode="bilinear", padding_mode="border", align_corners=False)

        sampled_rgb = sampled_rgb.reshape(bsz * n_views, hi_rgb.shape[2], k_ent, m, m).permute(0, 2, 1, 3, 4).reshape(bsz * n_views * k_ent, hi_rgb.shape[2], m, m)
        sampled_geo = sampled_geo.reshape(bsz * n_views, geo_map.shape[1], k_ent, m, m).permute(0, 2, 1, 3, 4).reshape(bsz * n_views * k_ent, geo_map.shape[1], m, m)

        q_cond = self.mask_query_proj(q_view.reshape(bsz * n_views * k_ent, self.slot_dim))[:, :, None, None]
        mask_in = torch.cat([sampled_rgb + q_cond, sampled_geo], dim=1)
        masklet_logits = self.masklet_conv(mask_in).reshape(bsz, n_views, k_ent, m, m)
        masklet_weights = torch.sigmoid(masklet_logits)

        # 6. Uncertainty-weighted 3D lift (full 3x3 covariance!) & 4D flow aggregation strictly in fp32
        s_pmap = sampled_geo[:, 0:3].reshape(bsz, n_views, k_ent, 3, m, m)
        s_conf = sampled_geo[:, 3:4].reshape(bsz, n_views, k_ent, 1, m, m).clamp(min=1e-4)
        s_pstat = sampled_geo[:, 4:5].reshape(bsz, n_views, k_ent, 1, m, m).clamp(min=0.0, max=1.0)
        s_flow = sampled_geo[:, 5:].reshape(bsz, n_views, k_ent, self.n_horiz, 3, m, m)
        s_app = sampled_rgb.reshape(bsz, n_views, k_ent, hi_rgb.shape[2], m, m)

        w_pix = (masklet_weights.unsqueeze(3) * s_conf).clamp(min=1e-6)  # [B, N, K, 1, M, M]
        w_pix_norm = w_pix / w_pix.sum(dim=(-2, -1), keepdim=True).clamp_min(1e-6)

        c3d_view = (w_pix_norm * s_pmap).sum(dim=(-2, -1))  # [B, N, K, 3]
        diff_3d = s_pmap - c3d_view[..., None, None]  # [B, N, K, 3, M, M]
        # Full 3x3 spatial covariance per view [B, N, K, 3, 3] so R @ Sigma @ R^T is exact under rotation!
        w_cov = w_pix_norm.squeeze(3)  # [B, N, K, M, M]
        cov3x3_view = torch.einsum("bnkhw,bnkihw,bnkjhw->bnkij", w_cov, diff_3d, diff_3d)
        cov3x3_view = cov3x3_view + 1e-5 * torch.eye(3, device=device, dtype=torch.float32).view(1, 1, 1, 3, 3)
        var3d_view = torch.diagonal(cov3x3_view, dim1=-2, dim2=-1).clamp(min=1e-5)  # [B, N, K, 3]
        ext3d_view = torch.sqrt(var3d_view + 1e-6)

        pstat_view = (w_pix_norm * s_pstat).sum(dim=(-2, -1)).squeeze(-1)  # [B, N, K]
        app_view = self.mask_feat_proj((w_pix_norm * s_app).sum(dim=(-2, -1)))  # [B, N, K, D]

        w_pix_flow = w_pix_norm.unsqueeze(3)  # [B, N, K, 1, 1, M, M]
        disp4d_view = (w_pix_flow * s_flow).sum(dim=(-2, -1))  # [B, N, K, H, 3]
        res_flow = s_flow - disp4d_view[..., None, None]
        res_rot_view = torch.sqrt((w_pix_flow * (res_flow * res_flow)).sum(dim=(-3, -2, -1)).clamp(min=1e-6))  # [B, N, K, H]

        # 7. Cross-view fusion (strictly zeroing invalid views; both full clip and causal prefix!)
        v_w = (visibility + 1e-4) * vm_f.unsqueeze(-1)  # [B, N, K], exact 0 on invalid views

        cum_vw = torch.cumsum(v_w, dim=1).clamp_min(1e-6)  # [B, N, K]
        c3d_causal = torch.cumsum(v_w.unsqueeze(-1) * c3d_view, dim=1) / cum_vw.unsqueeze(-1)
        ext3d_causal = torch.cumsum(v_w.unsqueeze(-1) * ext3d_view, dim=1) / cum_vw.unsqueeze(-1)
        cov3x3_causal = torch.cumsum(v_w[..., None, None] * cov3x3_view, dim=1) / cum_vw[..., None, None]
        pstat_causal = torch.cumsum(v_w * pstat_view, dim=1) / cum_vw
        vis_causal = torch.cumsum(visibility, dim=1) / torch.cumsum(vm_f, dim=1).clamp_min(1.0).unsqueeze(-1)
        disp4d_causal = torch.cumsum(v_w[:, :, :, None, None] * disp4d_view, dim=1) / cum_vw[:, :, :, None, None]
        rotf_causal = torch.cumsum(v_w.unsqueeze(-1) * res_rot_view, dim=1) / cum_vw.unsqueeze(-1)
        app_causal = torch.cumsum(v_w.unsqueeze(-1) * app_view, dim=1) / cum_vw.unsqueeze(-1)

        if streaming_causal:
            center_3d = c3d_causal[:, -1]
            extent_3d = ext3d_causal[:, -1]
            cov_3x3_clip = cov3x3_causal[:, -1]
            rigidity_p_stat = pstat_causal[:, -1]
            world_disp_4d = disp4d_causal[:, -1]
            residual_rot_flow = rotf_causal[:, -1]
            app_clip = app_causal[:, -1]
            vis_clip = vis_causal[:, -1]
            q_clip = torch.cumsum(v_w.unsqueeze(-1) * q_view_bn, dim=1)[:, -1] / cum_vw[:, -1].unsqueeze(-1)
        else:
            vw_sum = v_w.sum(dim=1).clamp_min(1e-6)  # [B, K]
            v_norm = v_w / vw_sum.unsqueeze(1)  # [B, N, K]
            center_3d = (v_norm.unsqueeze(-1) * c3d_view).sum(dim=1)
            extent_3d = (v_norm.unsqueeze(-1) * ext3d_view).sum(dim=1)
            cov_3x3_clip = (v_norm[..., None, None] * cov3x3_view).sum(dim=1)
            rigidity_p_stat = (v_norm * pstat_view).sum(dim=1)
            world_disp_4d = (v_norm[:, :, :, None, None] * disp4d_view).sum(dim=1)
            residual_rot_flow = (v_norm.unsqueeze(-1) * res_rot_view).sum(dim=1)
            app_clip = (v_norm.unsqueeze(-1) * app_view).sum(dim=1)
            vis_clip = visibility.sum(dim=1) / vm_f.sum(dim=1, keepdim=True).clamp_min(1.0)
            q_clip = (v_norm.unsqueeze(-1) * q_view_bn).sum(dim=1)

        # 8. Optional world -> robot-base transform (transforms center, extent, FULL covariance R Sigma R^T, & 4D disp!)
        center_3d, extent_3d, cov_3d, world_disp_4d, base_valid = self._transform_to_robot_base(
            center_3d, extent_3d, cov_3x3_clip, world_disp_4d, world_to_base_T, base_transform_valid
        )
        c3d_c_flat, ext3d_c_flat, cov3d_c_flat, disp4d_c_flat, _ = self._transform_to_robot_base(
            c3d_causal.reshape(bsz, n_views * k_ent, 3),
            ext3d_causal.reshape(bsz, n_views * k_ent, 3),
            cov3x3_causal.reshape(bsz, n_views * k_ent, 3, 3),
            disp4d_causal.reshape(bsz, n_views * k_ent, self.n_horiz, 3),
            world_to_base_T,
            base_transform_valid,
        )
        c3d_causal = c3d_c_flat.reshape(bsz, n_views, k_ent, 3)
        ext3d_causal = ext3d_c_flat.reshape(bsz, n_views, k_ent, 3)
        cov3d_causal = cov3d_c_flat.reshape(bsz, n_views, k_ent, 3)
        disp4d_causal = disp4d_c_flat.reshape(bsz, n_views, k_ent, self.n_horiz, 3)

        # 9. Assemble entity slot tokens & camera/scale slot (index 0)
        ent_geo_clip = torch.cat(
            [
                center_3d.clamp(-20.0, 20.0),
                extent_3d.clamp(0.0, 20.0),
                torch.log(cov_3d.clamp(min=1e-5, max=1e2)),
                vis_clip.unsqueeze(-1),
                rigidity_p_stat.unsqueeze(-1),
                world_disp_4d.reshape(bsz, k_ent, self.n_horiz * 3).clamp(-10.0, 10.0),
                residual_rot_flow.clamp(0.0, 10.0),
            ],
            dim=-1,
        )
        ent_slots_clip = self.entity_out_norm(q_clip + app_clip + self.entity_geo_enc(ent_geo_clip))

        ent_geo_causal = torch.cat(
            [
                c3d_causal.clamp(-20.0, 20.0),
                ext3d_causal.clamp(0.0, 20.0),
                torch.log(cov3d_causal.clamp(min=1e-5, max=1e2)),
                vis_causal.unsqueeze(-1),
                pstat_causal.unsqueeze(-1),
                disp4d_causal.reshape(bsz, n_views, k_ent, self.n_horiz * 3).clamp(-10.0, 10.0),
                rotf_causal.clamp(0.0, 10.0),
            ],
            dim=-1,
        )
        q_causal = torch.cumsum(v_w.unsqueeze(-1) * q_view_bn, dim=1) / cum_vw.unsqueeze(-1)
        ent_slots_per_view = self.entity_out_norm(q_causal + app_causal + self.entity_geo_enc(ent_geo_causal))

        cam_slot_clip, cam_slot_per_view = self._encode_camera_slot(
            geo_out, base_valid.float(), vm, streaming_causal=streaming_causal
        )

        slot_tokens = torch.cat([cam_slot_clip.unsqueeze(1), ent_slots_clip], dim=1)  # [B, 32, D]
        slot_tokens_per_view = torch.cat(
            [cam_slot_per_view.unsqueeze(2), ent_slots_per_view], dim=2
        )  # [B, N, 32, D]

        # 10. Soft confidence-weighted streaming state read/write across non-overlapping windows
        new_conf = torch.sigmoid(self.stream_conf_head(slot_tokens))  # [B, 32, 1]
        if prev_state is not None:
            gate_in = torch.cat(
                [prev_state.slot_tokens.float(), slot_tokens, prev_state.slot_conf.float(), new_conf], dim=-1
            )
            alpha = torch.sigmoid(self.stream_gate(gate_in))
            slot_tokens = (1.0 - alpha) * prev_state.slot_tokens.float() + alpha * slot_tokens
            # Strictly causal per-view state blend (never reads future views in current window)
            p_exp = prev_state.slot_tokens.float().unsqueeze(1).expand_as(slot_tokens_per_view)
            pc_exp = prev_state.slot_conf.float().unsqueeze(1).expand(bsz, n_views, self.num_slots, 1)
            new_conf_pv = torch.sigmoid(self.stream_conf_head(slot_tokens_per_view))
            gate_in_pv = torch.cat([p_exp, slot_tokens_per_view, pc_exp, new_conf_pv], dim=-1)
            alpha_pv = torch.sigmoid(self.stream_gate(gate_in_pv))
            slot_tokens_per_view = (1.0 - alpha_pv) * p_exp + alpha_pv * slot_tokens_per_view
            merged_conf = (1.0 - alpha.mean(dim=-1, keepdim=True)) * prev_state.slot_conf.float() + alpha.mean(
                dim=-1, keepdim=True
            ) * new_conf
            next_state = GeoSlotStreamState(
                slot_tokens=slot_tokens,
                slot_conf=merged_conf,
                step_count=prev_state.step_count + n_views,
                last_timestamp=cur_last_ts,
            )
        else:
            next_state = GeoSlotStreamState(
                slot_tokens=slot_tokens,
                slot_conf=new_conf,
                step_count=n_views,
                last_timestamp=cur_last_ts,
            )

        return GeoControlSlotsOutput(
            slot_tokens=slot_tokens,
            slot_tokens_per_view=slot_tokens_per_view,
            presence_logits=presence_logits,
            presence_prob=presence_prob,
            occlusion_prob=occlusion_prob,
            empty_prob=empty_prob,
            box_cxcywh=box_cxcywh,
            masklet_logits=masklet_logits,
            masklet_weights=masklet_weights,
            center_3d=center_3d,
            extent_3d=extent_3d,
            cov_3d=cov_3d,
            visibility=visibility,
            rigidity_p_stat=rigidity_p_stat,
            world_disp_4d=world_disp_4d,
            residual_rot_flow=residual_rot_flow,
            base_transform_valid=base_valid,
            next_state=next_state,
        )


class GatedSlotCrossAttention(nn.Module):
    """Zero-init gated residual cross-attention reading the 32 GeoControlSlots at LLM layers 16 & 24.

    Normal-init projections + single zero-init `slot_gate` (`tanh(g) * W(...)`, never double zero-init):
      - At `slot_gate == 0`: exact `0.0` perturbation to Qwen3.5 hidden states / parent logits.
      - Once `slot_gate != 0`: full end-to-end gradient flow from LLM / QA / VLA action heads into
        all 32 `GeoControlSlots` and upstream mask sampler, depth/scale, pose, 4D flow, & Arm C tail!
    """

    def __init__(
        self,
        lm_hidden_size: int,
        slot_dim: int,
        num_heads: int = 8,
        gate_init: float = 0.0,
    ) -> None:
        super().__init__()
        self.lm_hidden_size = int(lm_hidden_size)
        self.slot_dim = int(slot_dim)
        self.num_heads = int(num_heads)
        self.gate_init = float(gate_init)
        self.head_dim = self.lm_hidden_size // self.num_heads
        if self.head_dim * self.num_heads != self.lm_hidden_size:
            raise ValueError(
                f"lm_hidden_size ({lm_hidden_size}) must be divisible by num_heads ({num_heads})"
            )

        self.q_norm = RMSNorm(self.lm_hidden_size)
        self.kv_norm = RMSNorm(self.slot_dim)
        self.q_proj = nn.Linear(self.lm_hidden_size, self.lm_hidden_size, bias=False)
        self.kv_proj = nn.Linear(self.slot_dim, 2 * self.lm_hidden_size, bias=False)
        self.out_proj = nn.Linear(self.lm_hidden_size, self.lm_hidden_size, bias=False)
        # Normal init on projections (never double zero-init!)
        nn.init.normal_(self.out_proj.weight, mean=0.0, std=0.02)

        # Single residual gate (default 0.0 for legacy parity; 0.25 in Spatial-V2 v1.1; no weight decay)
        self.slot_gate = nn.Parameter(torch.full((1,), self.gate_init))

    def no_weight_decay_parameters(self) -> list[nn.Parameter]:
        return [self.slot_gate]

    def set_gate_zero(self) -> None:
        with torch.no_grad():
            self.slot_gate.zero_()

    def _cross_attend(self, x: torch.Tensor, slots: torch.Tensor) -> torch.Tensor:
        # x: [B, L, D], slots: [B, K, S]
        bsz, seqlen, dim = x.shape
        n_k = slots.shape[1]
        q = self.q_proj(self.q_norm(x)).view(bsz, seqlen, self.num_heads, self.head_dim).transpose(1, 2)
        kv = self.kv_proj(self.kv_norm(slots.to(x.dtype))).view(bsz, n_k, 2, self.num_heads, self.head_dim)
        k, v = kv.unbind(dim=2)
        out = F.scaled_dot_product_attention(q, k.transpose(1, 2), v.transpose(1, 2), is_causal=False)
        return self.out_proj(out.transpose(1, 2).contiguous().view(bsz, seqlen, dim))

    def forward(
        self,
        hidden_states: torch.Tensor,
        slot_tokens: torch.Tensor,
        slot_tokens_per_view: Optional[torch.Tensor] = None,
        vis_tokens_per_view: Optional[int] = None,
        num_views: Optional[int] = None,
        streaming_causal: bool = False,
    ) -> torch.Tensor:
        gate = torch.tanh(self.slot_gate.to(hidden_states.dtype))

        if (
            streaming_causal
            and slot_tokens_per_view is not None
            and vis_tokens_per_view is not None
            and num_views is not None
            and num_views > 0
        ):
            bsz, seqlen, dim = hidden_states.shape
            l_vis = num_views * vis_tokens_per_view
            vis_h = hidden_states[:, :l_vis, :].reshape(bsz * num_views, vis_tokens_per_view, dim)
            slots_v = slot_tokens_per_view.reshape(bsz * num_views, slot_tokens_per_view.shape[2], -1)
            vis_delta = self._cross_attend(vis_h, slots_v).reshape(bsz, l_vis, dim)
            if seqlen > l_vis:
                txt_h = hidden_states[:, l_vis:, :]
                txt_delta = self._cross_attend(txt_h, slot_tokens_per_view[:, -1])
                delta = torch.cat([vis_delta, txt_delta], dim=1)
            else:
                delta = vis_delta
            return hidden_states + gate * delta

        delta = self._cross_attend(hidden_states, slot_tokens)
        return hidden_states + gate * delta


# ===========================================================================
# Spatial-V2 v1.0 Structured SE(3) Lifting, Covariance Transport & Belief Fusion
# (Ported strictly from verified winners: QMGToSE3SlotBridge + BS3 structured state)
# ===========================================================================


def sym3_regularize(M: torch.Tensor, eps: float = 1e-4) -> torch.Tensor:
    """Symmetrize a `[..., 3, 3]` matrix in fp32 and add isotropic `eps * I_3`."""
    Mf = M.float()
    Ms = 0.5 * (Mf + Mf.transpose(-1, -2))
    if eps > 0.0:
        Ms = Ms + float(eps) * torch.eye(3, device=Ms.device, dtype=torch.float32)
    return Ms


def sym3_det(M: torch.Tensor) -> torch.Tensor:
    """Exact determinant of `[..., 3, 3]` matrix."""
    a00, a01, a02 = M[..., 0, 0], M[..., 0, 1], M[..., 0, 2]
    a10, a11, a12 = M[..., 1, 0], M[..., 1, 1], M[..., 1, 2]
    a20, a21, a22 = M[..., 2, 0], M[..., 2, 1], M[..., 2, 2]
    return (
        a00 * (a11 * a22 - a12 * a21)
        - a01 * (a10 * a22 - a12 * a20)
        + a02 * (a10 * a21 - a11 * a20)
    )


def sym3_inv_and_logdet(M: torch.Tensor, eps: float = 1e-4) -> Tuple[torch.Tensor, torch.Tensor]:
    """Closed-form inverse and log-determinant of `[..., 3, 3]` SPD matrix (fp64 internal, fp32 out).

    Exact SE(3) invariants: `inv(R M R^T) == R inv(M) R^T` and `logdet(R M R^T) == logdet(M)`.
    """
    Md = M.to(torch.float64)
    A = 0.5 * (Md + Md.transpose(-1, -2))
    if eps > 0.0:
        A = A + float(eps) * torch.eye(3, device=A.device, dtype=torch.float64)

    a00, a01, a02 = A[..., 0, 0], A[..., 0, 1], A[..., 0, 2]
    a11, a12 = A[..., 1, 1], A[..., 1, 2]
    a22 = A[..., 2, 2]

    c00 = a11 * a22 - a12 * a12
    c01 = a02 * a12 - a01 * a22
    c02 = a01 * a12 - a02 * a11
    c11 = a00 * a22 - a02 * a02
    c12 = a01 * a02 - a00 * a12
    c22 = a00 * a11 - a01 * a01

    det = (a00 * c00 + a01 * c01 + a02 * c02).clamp(min=1e-18)
    inv_det = 1.0 / det

    row0 = torch.stack([c00, c01, c02], dim=-1)
    row1 = torch.stack([c01, c11, c12], dim=-1)
    row2 = torch.stack([c02, c12, c22], dim=-1)
    inv_A = torch.stack([row0, row1, row2], dim=-2) * inv_det[..., None, None]
    logdet = torch.log(det)
    return inv_A.to(torch.float32), logdet.to(torch.float32)


def cov3_se3_invariants(cov_3x3: torch.Tensor, eps: float = 1e-5) -> torch.Tensor:
    """Smooth, strictly SE(3)-invariant scalar summary `[..., 4]` of SPD `[..., 3, 3]` covariance."""
    Md = cov_3x3.to(torch.float64)
    S = 0.5 * (Md + Md.transpose(-1, -2)) + float(eps) * torch.eye(3, device=Md.device, dtype=torch.float64)
    tr1 = (S[..., 0, 0] + S[..., 1, 1] + S[..., 2, 2]).clamp(min=1e-12)
    tr2 = (S * S).sum(dim=(-2, -1)).clamp(min=1e-18)
    det = sym3_det(S).clamp(min=1e-18)
    return torch.stack(
        [
            torch.log(tr1),
            0.5 * torch.log(tr2),
            torch.log(det) / 3.0,
            torch.sqrt(tr1 / 3.0),
        ],
        dim=-1,
    ).to(torch.float32)


def smooth_spd3_principal_extents(
    cov_3x3: torch.Tensor,
    eps: float = 1e-5,
    scale: float = math.sqrt(12.0),
) -> torch.Tensor:
    """Differentiable SE(3)-invariant principal 3D extents `[..., 3]` via fp64 Cardano eigenvalues."""
    S = cov_3x3.to(torch.float64)
    S = 0.5 * (S + S.transpose(-1, -2))
    eye = torch.eye(3, device=S.device, dtype=torch.float64)
    S = S + float(eps) * eye

    q = (S[..., 0, 0] + S[..., 1, 1] + S[..., 2, 2]) / 3.0
    B = S - q[..., None, None] * eye
    p2 = (B * B).sum(dim=(-2, -1)) / 6.0
    p = torch.sqrt(p2 + 1e-14)
    C = B / p[..., None, None]
    r = 0.5 * sym3_det(C)
    r_safe = torch.clamp(r, min=-1.0 + 1e-7, max=1.0 - 1e-7)
    phi = torch.acos(r_safe) / 3.0

    lam2 = q + 2.0 * p * torch.cos(phi)
    lam0 = q + 2.0 * p * torch.cos(phi + (2.0 * math.pi / 3.0))
    lam1 = 3.0 * q - lam0 - lam2

    eigs = torch.stack([lam0, lam1, lam2], dim=-1).clamp(min=1e-8)
    return (float(scale) * torch.sqrt(eigs)).to(torch.float32)


def transform_se3_points_and_cov(
    pos_3d: torch.Tensor,
    cov_3x3: torch.Tensor,
    R: torch.Tensor,
    t: torch.Tensor,
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Exact rigid SE(3) transport: `pos' = R @ pos + t`, `cov' = R @ cov @ R^T`."""
    Rf = R.float()
    tf = t.float()
    pf = pos_3d.float()
    cf = cov_3x3.float()
    extra = pf.ndim - 2
    pos_out = torch.einsum("bij,b...j->b...i", Rf, pf) + tf.view(Rf.shape[0], *([1] * extra), 3)
    cov_out = torch.einsum("bij,b...jk,blk->b...il", Rf, cf, Rf)
    cov_out = 0.5 * (cov_out + cov_out.transpose(-1, -2))
    return pos_out, cov_out


@dataclass
class QMGSE3BridgeConfig:
    """Configuration for `QMGToSE3SlotBridge` and `StructuredSE3ControlSlots`."""

    mask_size: int = 28
    mask_power: float = 2.0
    mask_temp: float = 1.0
    irls_iters: int = 2
    irls_scale: float = 1.4
    irls_asymmetric_bg: bool = True
    irls_min_mad: float = 0.08
    min_depth: float = 0.10
    max_depth: float = 15.0
    radial_rel_sigma: float = 0.12
    lateral_norm_sigma: float = 0.020
    lateral_min_sigma: float = 0.06
    spatial_in_loc_weight: float = 0.10
    cov_eps: float = 1e-4
    presence_tau: float = 0.50
    gate_temp: float = 0.05
    mahal_gate_sigma: float = 1.8
    mahal_temp: float = 0.5
    consensus_alpha: float = 1.2
    mv_irls_iters: int = 2
    mv_irls_scale: float = 2.0
    fusion_mode: str = "topk_mahal"
    slot_dim: int = 256
    extent_scale: float = math.sqrt(12.0)


@dataclass
class PerViewLiftOutput:
    """Per-view differentiable 3D lifted beliefs for `[B, V, K]` proposals."""

    mu_cam: torch.Tensor
    mu_world: torch.Tensor
    cov_loc_cam: torch.Tensor
    cov_loc_world: torch.Tensor
    cov_spatial_cam: torch.Tensor
    cov_spatial_world: torch.Tensor
    extent_3d: torch.Tensor
    z_robust: torch.Tensor
    z_spread: torch.Tensor
    valid_frac: torch.Tensor
    eff_mask_weights: torch.Tensor


@dataclass
class QMGSE3BridgeOutput:
    """Unified differentiable SE(3) fused belief output for a query-conditioned slot."""

    per_view: PerViewLiftOutput
    pos_3d: torch.Tensor
    cov_3x3: torch.Tensor
    cov_spatial_3x3: torch.Tensor
    extent_3d: torch.Tensor
    slot_token: torch.Tensor
    inv_scalars: torch.Tensor
    view_weights: torch.Tensor
    proposal_weights: torch.Tensor
    fused_presence_prob: torch.Tensor
    n_active_views: torch.Tensor
    single_view_pos_3d: torch.Tensor
    single_view_extent_3d: torch.Tensor


class DifferentiableMasklet3DLifter(nn.Module):
    """Differentiable 28x28 eroded masklet + z_hi + signed K + asymmetric Cauchy IRLS + R Sigma R^T lifter."""

    def __init__(self, cfg: QMGSE3BridgeConfig) -> None:
        super().__init__()
        self.cfg = cfg
        self.register_buffer("_eye3", torch.eye(3, dtype=torch.float32), persistent=False)
        lin = torch.linspace(-1.0, 1.0, int(cfg.mask_size), dtype=torch.float32)
        gy, gx = torch.meshgrid(lin, lin, indexing="ij")
        self.register_buffer("_gx", gx, persistent=False)
        self.register_buffer("_gy", gy, persistent=False)

    def forward(
        self,
        boxes_cxcywh: torch.Tensor,          # [B, V, K, 4]
        mask_logits_28: torch.Tensor,        # [B, V, K, M, M]
        depth_map: torch.Tensor,             # [B, V, H_d, W_d]
        K_intr: torch.Tensor,                # [B, V, 3, 3]
        R_w2c: torch.Tensor,                 # [B, V, 3, 3]
        t_w2c: torch.Tensor,                 # [B, V, 3]
        *,
        depth_conf: Optional[torch.Tensor] = None,
        depth_sigma: Optional[torch.Tensor] = None,
        K_ref_hw: Optional[Tuple[int, int]] = None,
        use_eroded_mask: bool = True,
        use_irls: bool = True,
    ) -> PerViewLiftOutput:
        with torch.amp.autocast(device_type=depth_map.device.type, enabled=False):
            return self._forward_fp32(
                boxes_cxcywh=boxes_cxcywh,
                mask_logits_28=mask_logits_28,
                depth_map=depth_map,
                K_intr=K_intr,
                R_w2c=R_w2c,
                t_w2c=t_w2c,
                depth_conf=depth_conf,
                depth_sigma=depth_sigma,
                K_ref_hw=K_ref_hw,
                use_eroded_mask=use_eroded_mask,
                use_irls=use_irls,
            )

    def _forward_fp32(
        self,
        boxes_cxcywh: torch.Tensor,
        mask_logits_28: torch.Tensor,
        depth_map: torch.Tensor,
        K_intr: torch.Tensor,
        R_w2c: torch.Tensor,
        t_w2c: torch.Tensor,
        *,
        depth_conf: Optional[torch.Tensor],
        depth_sigma: Optional[torch.Tensor],
        K_ref_hw: Optional[Tuple[int, int]],
        use_eroded_mask: bool,
        use_irls: bool,
    ) -> PerViewLiftOutput:
        bsz, n_views, k_top, _ = boxes_cxcywh.shape
        m = int(mask_logits_28.shape[-1])
        h_d, w_d = int(depth_map.shape[-2]), int(depth_map.shape[-1])
        ref_h, ref_w = (float(h_d), float(w_d)) if K_ref_hw is None else (float(K_ref_hw[0]), float(K_ref_hw[1]))

        boxes_f = boxes_cxcywh.float()
        mlog_f = mask_logits_28.float()
        depth_f = depth_map.float()
        Kf = K_intr.float()
        Rf = R_w2c.float()
        tf = t_w2c.float()

        if m == int(self.cfg.mask_size):
            cx_g = boxes_f[..., 0:1] * 2.0 - 1.0
            cy_g = boxes_f[..., 1:2] * 2.0 - 1.0
            bw_g = boxes_f[..., 2:3].clamp(min=1e-4)
            bh_g = boxes_f[..., 3:4].clamp(min=1e-4)
            gx_e = self._gx.view(1, 1, 1, m, m)
            gy_e = self._gy.view(1, 1, 1, m, m)
            grid = torch.stack(
                [cx_g.unsqueeze(-1) + bw_g.unsqueeze(-1) * gx_e, cy_g.unsqueeze(-1) + bh_g.unsqueeze(-1) * gy_e],
                dim=-1,
            )
        else:
            grid = build_differentiable_box_grid(boxes_f, mask_size=m)

        bv = bsz * n_views
        grid_bv = grid.reshape(bv, k_top * m, m, 2)
        z_samp = F.grid_sample(
            depth_f.reshape(bv, 1, h_d, w_d), grid_bv, mode="bilinear", padding_mode="border", align_corners=False
        ).reshape(bsz, n_views, k_top, m * m)

        if depth_conf is not None:
            conf_samp = F.grid_sample(
                depth_conf.float().reshape(bv, 1, depth_conf.shape[-2], depth_conf.shape[-1]),
                grid_bv,
                mode="bilinear",
                padding_mode="border",
                align_corners=False,
            ).reshape(bsz, n_views, k_top, m * m).clamp(min=1e-3, max=100.0)
        else:
            conf_samp = torch.ones_like(z_samp)

        if depth_sigma is not None:
            sigma_samp = F.grid_sample(
                depth_sigma.float().reshape(bv, 1, depth_sigma.shape[-2], depth_sigma.shape[-1]),
                grid_bv,
                mode="bilinear",
                padding_mode="border",
                align_corners=False,
            ).reshape(bsz, n_views, k_top, m * m).clamp(min=0.02, max=2.0)
        else:
            sigma_samp = None

        finite_z = torch.isfinite(z_samp)
        z_clean = torch.where(finite_z, z_samp, torch.full_like(z_samp, self.cfg.min_depth))
        in_range = finite_z & (z_clean >= self.cfg.min_depth) & (z_clean <= self.cfg.max_depth)
        z_clamped = z_clean.clamp(min=self.cfg.min_depth, max=self.cfg.max_depth)

        u_norm = (0.5 * (grid[..., 0] + 1.0)).reshape(bsz, n_views, k_top, m * m)
        v_norm = (0.5 * (grid[..., 1] + 1.0)).reshape(bsz, n_views, k_top, m * m)

        # Signed focal lengths preserved cleanly (supports mirrored fx < 0!)
        fx_n = Kf[..., 0, 0] / max(ref_w, 1e-6)
        fy_n = Kf[..., 1, 1] / max(ref_h, 1e-6)
        cx_n = Kf[..., 0, 2] / max(ref_w, 1e-6)
        cy_n = Kf[..., 1, 2] / max(ref_h, 1e-6)
        fx_safe = torch.where(fx_n.abs() < 1e-4, torch.where(fx_n < 0, -1e-4, 1e-4), fx_n)
        fy_safe = torch.where(fy_n.abs() < 1e-4, torch.where(fy_n < 0, -1e-4, 1e-4), fy_n)

        ray_x = (u_norm - cx_n[:, :, None, None]) / fx_safe[:, :, None, None]
        ray_y = (v_norm - cy_n[:, :, None, None]) / fy_safe[:, :, None, None]
        pts_cam = torch.stack([ray_x * z_clamped, ray_y * z_clamped, z_clamped], dim=-1)

        if use_eroded_mask:
            m_prob = torch.sigmoid(mlog_f / float(self.cfg.mask_temp)).reshape(bsz, n_views, k_top, m * m)
            m_w = m_prob.clamp(min=1e-4) ** float(self.cfg.mask_power)
        else:
            m_w = torch.ones_like(z_clamped)

        valid_f = in_range.float()
        w_raw = m_w * conf_samp * valid_f
        raw_sum = w_raw.sum(dim=-1, keepdim=True)
        valid_frac = (valid_f * m_w).sum(dim=-1) / m_w.sum(dim=-1).clamp(min=1e-6)
        w0 = (w_raw + 1e-6 * m_w) / (raw_sum + 1e-6 * m_w.sum(dim=-1, keepdim=True)).clamp(min=1e-8)

        # Differentiable camera-frame asymmetric Cauchy IRLS against background depth-edge bleed
        w = w0
        n_irls = int(self.cfg.irls_iters) if use_irls else 0
        min_mad_sq = float(self.cfg.irls_min_mad) ** 2
        for _ in range(n_irls):
            z_bar = (w * z_clamped).sum(dim=-1, keepdim=True)
            dz = z_clamped - z_bar
            z_std = torch.sqrt((w * (dz * dz)).sum(dim=-1, keepdim=True) + min_mad_sq)
            if self.cfg.irls_asymmetric_bg:
                scale_m = torch.where(
                    dz > 0.0,
                    torch.full_like(dz, float(self.cfg.irls_scale) * 0.75),
                    torch.full_like(dz, float(self.cfg.irls_scale) * 1.25),
                )
            else:
                scale_m = float(self.cfg.irls_scale)
            r = dz / (scale_m * z_std).clamp(min=1e-4)
            w_next = w0 / (1.0 + r * r)
            w = w_next / w_next.sum(dim=-1, keepdim=True).clamp(min=1e-8)

        mu_cam = (w.unsqueeze(-1) * pts_cam).sum(dim=-2)
        z_robust = (w * z_clamped).sum(dim=-1)
        dz_final = z_clamped - z_robust.unsqueeze(-1)
        z_spread = torch.sqrt((w * dz_final * dz_final).sum(dim=-1) + 1e-6)

        diff_cam = pts_cam - mu_cam.unsqueeze(-2)
        cov_spatial_cam = sym3_regularize(
            torch.einsum("bvkn,bvkni,bvknj->bvkij", w, diff_cam, diff_cam), eps=1e-5
        )

        # Anisotropic viewing-ray measurement covariance (tight lateral, wider radial for triangulation)
        mu_norm = torch.sqrt((mu_cam * mu_cam).sum(dim=-1, keepdim=True) + 1e-6)
        u_ray = mu_cam / mu_norm
        P_rad = u_ray.unsqueeze(-1) * u_ray.unsqueeze(-2)
        P_lat = self._eye3.view(1, 1, 1, 3, 3) - P_rad

        rad_base = float(self.cfg.radial_rel_sigma) * z_robust
        if sigma_samp is not None:
            sig_log_w = (w * sigma_samp).sum(dim=-1)
            rad_head = sig_log_w * z_robust
            sigma_rad = torch.sqrt(rad_base * rad_base + 0.5 * rad_head * rad_head + 0.25 * z_spread * z_spread + 1e-4)
        else:
            sigma_rad = torch.sqrt(rad_base * rad_base + 0.25 * z_spread * z_spread + 1e-4)

        f_abs = 0.5 * (fx_safe.abs() + fy_safe.abs())[:, :, None]
        box_diag = torch.sqrt(boxes_f[..., 2] * boxes_f[..., 3] + 1e-6)
        lat_norm = float(self.cfg.lateral_norm_sigma) + 0.12 * box_diag
        sigma_lat = (lat_norm * z_robust / f_abs.clamp(min=0.1)).clamp(min=float(self.cfg.lateral_min_sigma), max=2.0)

        cov_ray_cam = (sigma_rad * sigma_rad)[..., None, None] * P_rad + (sigma_lat * sigma_lat)[..., None, None] * P_lat
        cov_loc_cam = sym3_regularize(
            cov_ray_cam + float(self.cfg.spatial_in_loc_weight) * cov_spatial_cam,
            eps=float(self.cfg.cov_eps),
        )

        # Exact SE(3) transport to world frame in fp64 internally
        Rd = Rf.to(torch.float64)
        td = tf.to(torch.float64)
        R_c2w = Rd.transpose(-1, -2)
        t_c2w = -torch.einsum("bvij,bvj->bvi", R_c2w, td)

        mu_world = (torch.einsum("bvij,bvkj->bvki", R_c2w, mu_cam.to(torch.float64)) + t_c2w[:, :, None, :]).to(
            torch.float32
        )
        cov_loc_world = torch.einsum("bvij,bvkjl,bvml->bvkim", R_c2w, cov_loc_cam.to(torch.float64), R_c2w)
        cov_loc_world = (0.5 * (cov_loc_world + cov_loc_world.transpose(-1, -2))).to(torch.float32)

        cov_spatial_world = torch.einsum("bvij,bvkjl,bvml->bvkim", R_c2w, cov_spatial_cam.to(torch.float64), R_c2w)
        cov_spatial_world = (0.5 * (cov_spatial_world + cov_spatial_world.transpose(-1, -2))).to(torch.float32)

        extent_3d = smooth_spd3_principal_extents(cov_spatial_cam, eps=1e-5, scale=self.cfg.extent_scale)

        return PerViewLiftOutput(
            mu_cam=mu_cam,
            mu_world=mu_world,
            cov_loc_cam=cov_loc_cam,
            cov_loc_world=cov_loc_world,
            cov_spatial_cam=cov_spatial_cam,
            cov_spatial_world=cov_spatial_world,
            extent_3d=extent_3d,
            z_robust=z_robust,
            z_spread=z_spread,
            valid_frac=valid_frac,
            eff_mask_weights=w.reshape(bsz, n_views, k_top, m, m),
        )


class SE3PrecisionBeliefFuser(nn.Module):
    """Calibrated empty-frame gated SE(3) precision-weighted Gaussian belief fuser (`topk_mahal` + world Cauchy IRLS)."""

    def __init__(self, cfg: QMGSE3BridgeConfig) -> None:
        super().__init__()
        self.cfg = cfg

    def _compute_view_gates(
        self,
        p_present: torch.Tensor,
        view_mask: Optional[torch.Tensor],
        tau: float,
        hard_gate: bool,
        presence_logit: Optional[torch.Tensor] = None,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        pf = p_present.float()
        vm = torch.ones_like(pf) if view_mask is None else view_mask.float()
        tau_c = min(max(float(tau), 1e-4), 1.0 - 1e-4)
        logit_tau = math.log(tau_c / (1.0 - tau_c))
        if presence_logit is not None:
            plog = presence_logit.float()
        else:
            pf_c = pf.clamp(min=1e-5, max=1.0 - 1e-5)
            plog = torch.log(pf_c / (1.0 - pf_c))
        margin_w = 1.0 + 0.5 * F.softplus(plog - logit_tau)
        if hard_gate:
            gate = (pf >= float(tau)).float() * pf * margin_w * vm
            active_cnt = ((pf >= float(tau)).float() * vm).sum(dim=-1)
        else:
            sig_gate = torch.sigmoid((pf - float(tau)) / max(float(self.cfg.gate_temp), 1e-3))
            gate = sig_gate * pf * margin_w * vm
            active_cnt = (sig_gate * vm).sum(dim=-1)
        return gate, active_cnt

    def forward(
        self,
        lift: PerViewLiftOutput,
        p_present: torch.Tensor,
        peak_scores: torch.Tensor,
        *,
        presence_logit: Optional[torch.Tensor] = None,
        view_mask: Optional[torch.Tensor] = None,
        tau: Optional[float] = None,
        hard_gate: bool = False,
        fusion_mode: Optional[str] = None,
    ) -> Tuple[
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
    ]:
        with torch.amp.autocast(device_type=p_present.device.type, enabled=False):
            return self._forward_fp32(
                lift=lift,
                p_present=p_present,
                peak_scores=peak_scores,
                presence_logit=presence_logit,
                view_mask=view_mask,
                tau=self.cfg.presence_tau if tau is None else float(tau),
                hard_gate=hard_gate,
                fusion_mode=self.cfg.fusion_mode if fusion_mode is None else fusion_mode,
            )

    def _forward_fp32(
        self,
        lift: PerViewLiftOutput,
        p_present: torch.Tensor,
        peak_scores: torch.Tensor,
        *,
        presence_logit: Optional[torch.Tensor],
        view_mask: Optional[torch.Tensor],
        tau: float,
        hard_gate: bool,
        fusion_mode: str,
    ) -> Tuple[
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
        torch.Tensor,
    ]:
        bsz, n_views, k_top, _ = lift.mu_world.shape
        device = lift.mu_world.device
        pf = p_present.float()
        pk = peak_scores.float().clamp(min=1e-4, max=1.0)
        vm = torch.ones((bsz, n_views), device=device, dtype=torch.float32) if view_mask is None else view_mask.float()

        view_gate, n_active = self._compute_view_gates(pf, vm, tau=tau, hard_gate=hard_gate, presence_logit=presence_logit)
        plog_fb = (
            presence_logit.float()
            if presence_logit is not None
            else torch.log(pf.clamp(1e-5, 1.0 - 1e-5) / (1.0 - pf.clamp(1e-5, 1.0 - 1e-5)))
        )
        soft_fallback = F.softmax(plog_fb + (vm - 1.0) * 1e4, dim=-1) * vm
        has_active = view_gate.sum(dim=-1, keepdim=True) > 1e-6

        if fusion_mode == "top1_precision" or (n_views == 1 and k_top == 1):
            prop_w = torch.zeros((bsz, n_views, k_top), device=device, dtype=torch.float32)
            prop_w[..., 0] = 1.0
            mu_v = lift.mu_world[:, :, 0, :]
            cov_v = lift.cov_loc_world[:, :, 0, :, :]
            cov_sp_v = lift.cov_spatial_world[:, :, 0, :, :]
            raw_w = view_gate * (pk[:, :, 0] ** 2) * lift.valid_frac[:, :, 0].clamp(min=0.05)
        elif fusion_mode == "topk_mahal":
            m_tot = n_views * k_top
            mu_flat = lift.mu_world.reshape(bsz, m_tot, 3)
            cov_flat = lift.cov_loc_world.reshape(bsz, m_tot, 3, 3)

            eff_gate = torch.where(has_active, view_gate, soft_fallback)
            eff_gate_norm = eff_gate / eff_gate.sum(dim=-1, keepdim=True).clamp(min=1e-6)
            hyp_score = (eff_gate_norm[:, :, None] * (pk ** 2) * lift.valid_frac.clamp(min=0.05)).reshape(bsz, m_tot)

            diff = mu_flat.unsqueeze(2) - mu_flat.unsqueeze(1)
            s_sum = sym3_regularize(cov_flat.unsqueeze(2) + cov_flat.unsqueeze(1), eps=1e-4)
            s_inv, _ = sym3_inv_and_logdet(s_sum, eps=1e-4)
            d_m2 = torch.einsum("bmni,bmnij,bmnj->bmn", diff, s_inv, diff).clamp(min=0.0, max=64.0)

            sig2 = float(self.cfg.mahal_gate_sigma) ** 2
            aff = torch.exp(-0.5 * d_m2 / sig2)

            view_ids = torch.arange(n_views, device=device).repeat_interleave(k_top)
            diff_view_mask = (view_ids[:, None] != view_ids[None, :]).float().unsqueeze(0)

            aff_v = (aff * diff_view_mask).reshape(bsz, m_tot, n_views, k_top)
            pair_w = aff_v * hyp_score.reshape(bsz, 1, n_views, k_top)
            pair_attn = F.softmax(pair_w / 0.05, dim=-1)
            cross_view_support = (pair_attn * pair_w).sum(dim=-1).sum(dim=-1)

            cons_score = hyp_score + float(self.cfg.consensus_alpha) * cross_view_support
            anchor_w = F.softmax(cons_score / max(float(self.cfg.mahal_temp) * 0.15, 1e-3), dim=-1)
            aff_to_anchor = torch.einsum("bj,bmj->bm", anchor_w, aff).reshape(bsz, n_views, k_top)

            prop_logits = 2.0 * torch.log(pk.clamp(min=1e-5)) + 4.0 * torch.log(aff_to_anchor.clamp(min=1e-4))
            prop_w = F.softmax(prop_logits, dim=-1)

            mu_v = torch.einsum("bvk,bvki->bvi", prop_w, lift.mu_world)
            d_prop = lift.mu_world - mu_v.unsqueeze(2)
            outer_prop = d_prop.unsqueeze(-1) * d_prop.unsqueeze(-2)
            cov_v = sym3_regularize(
                torch.einsum("bvk,bvkij->bvij", prop_w, lift.cov_loc_world + outer_prop),
                eps=float(self.cfg.cov_eps),
            )
            cov_sp_v = sym3_regularize(torch.einsum("bvk,bvkij->bvij", prop_w, lift.cov_spatial_world), eps=1e-5)

            view_aff = (prop_w * aff_to_anchor).sum(dim=-1)
            raw_w = view_gate * (prop_w * (pk ** 2) * lift.valid_frac.clamp(min=0.05)).sum(dim=-1) * (view_aff ** 2).clamp(min=1e-4)
        else:
            raise ValueError(f"Unknown fusion_mode: {fusion_mode!r}")

        use_active = raw_w.sum(dim=-1, keepdim=True) > 1e-6
        w_base = torch.where(use_active, raw_w, soft_fallback * 1e-3)
        lam_v, _ = sym3_inv_and_logdet(cov_v, eps=float(self.cfg.cov_eps))

        mu_v_d = mu_v.to(torch.float64)
        lam_v_d = lam_v.to(torch.float64)
        w_cur = w_base
        n_mv_irls = int(self.cfg.mv_irls_iters) if n_views > 1 else 0
        c_mv2 = float(self.cfg.mv_irls_scale) ** 2
        eye3_d = torch.eye(3, device=device, dtype=torch.float64)

        pos_fused: Optional[torch.Tensor] = None
        cov_fused: Optional[torch.Tensor] = None
        for irls_step in range(n_mv_irls + 1):
            w_cur_d = w_cur.to(torch.float64)
            w_norm_d = w_cur_d / w_cur_d.sum(dim=-1, keepdim=True).clamp(min=1e-12)
            lam_fused_d = torch.einsum("bv,bvij->bij", w_cur_d, lam_v_d)
            lam_fused_d = 0.5 * (lam_fused_d + lam_fused_d.transpose(-1, -2)) + 1e-6 * eye3_d
            cov_fused, _ = sym3_inv_and_logdet(lam_fused_d, eps=0.0)
            cov_fused = 0.5 * (cov_fused + cov_fused.transpose(-1, -2))

            cov_fused_d = cov_fused.to(torch.float64)
            mu_ref_d = torch.einsum("bv,bvi->bi", w_norm_d, mu_v_d)
            innov_d = mu_v_d - mu_ref_d.unsqueeze(1)
            rhs_d = torch.einsum("bv,bvij,bvj->bi", w_cur_d, lam_v_d, innov_d)
            pos_fused_d = mu_ref_d + torch.einsum("bij,bj->bi", cov_fused_d, rhs_d)
            pos_fused = pos_fused_d.to(torch.float32)

            if irls_step < n_mv_irls:
                res_d = mu_v_d - pos_fused_d.unsqueeze(1)
                r2 = torch.einsum("bvi,bvij,bvj->bv", res_d, lam_v_d, res_d).clamp(min=0.0, max=200.0).to(torch.float32)
                w_cur = (w_base / (1.0 + r2 / c_mv2)).clamp(min=0.0) + 1e-8 * w_base

        assert pos_fused is not None and cov_fused is not None
        w_final_norm = w_cur / w_cur.sum(dim=-1, keepdim=True).clamp(min=1e-8)

        cov_spatial_fused = sym3_regularize(torch.einsum("bv,bvij->bij", w_final_norm, cov_sp_v), eps=1e-5)
        extent_fused = smooth_spd3_principal_extents(cov_spatial_fused, eps=1e-5, scale=self.cfg.extent_scale)

        pf_masked = torch.where(vm > 0.5, pf, torch.zeros_like(pf))
        if n_views == 1:
            fused_pres = pf_masked[:, 0]
        else:
            p_max_w = F.softmax(pf_masked / 0.02 + (vm - 1.0) * 1e4, dim=-1)
            fused_pres = (p_max_w * pf_masked).sum(dim=-1).clamp(0.0, 1.0)

        return (
            pos_fused,
            cov_fused,
            cov_spatial_fused,
            extent_fused,
            torch.where(use_active, w_cur, torch.zeros_like(w_cur)),
            prop_w,
            fused_pres,
            n_active,
        )


class QMGToSE3SlotBridge(nn.Module):
    """End-to-end differentiable SE(3) bridge: `QwenMicroGrounder` -> `Stage-1B-Geom z_hi` -> SE(3) Slot."""

    INV_DIM = 16

    def __init__(self, cfg: Optional[QMGSE3BridgeConfig] = None) -> None:
        super().__init__()
        self.cfg = cfg if cfg is not None else QMGSE3BridgeConfig()
        self.lifter = DifferentiableMasklet3DLifter(self.cfg)
        self.fuser = SE3PrecisionBeliefFuser(self.cfg)
        d = int(self.cfg.slot_dim)
        self.slot_enc = nn.Sequential(
            nn.LayerNorm(self.INV_DIM),
            nn.Linear(self.INV_DIM, d),
            nn.SiLU(),
            nn.LayerNorm(d),
            nn.Linear(d, d),
        )

    def forward(
        self,
        boxes_cxcywh: torch.Tensor,
        mask_logits_28: torch.Tensor,
        presence_logit: torch.Tensor,
        peak_scores: torch.Tensor,
        depth_map: torch.Tensor,
        K_intr: torch.Tensor,
        R_w2c: torch.Tensor,
        t_w2c: torch.Tensor,
        *,
        depth_conf: Optional[torch.Tensor] = None,
        depth_sigma: Optional[torch.Tensor] = None,
        K_ref_hw: Optional[Tuple[int, int]] = None,
        view_mask: Optional[torch.Tensor] = None,
        tau: Optional[float] = None,
        hard_gate: bool = False,
        fusion_mode: Optional[str] = None,
    ) -> QMGSE3BridgeOutput:
        with torch.amp.autocast(device_type=depth_map.device.type, enabled=False):
            lift = self.lifter(
                boxes_cxcywh=boxes_cxcywh,
                mask_logits_28=mask_logits_28,
                depth_map=depth_map,
                K_intr=K_intr,
                R_w2c=R_w2c,
                t_w2c=t_w2c,
                depth_conf=depth_conf,
                depth_sigma=depth_sigma,
                K_ref_hw=K_ref_hw,
            )
            p_present = torch.sigmoid(presence_logit.float())
            (
                pos_3d,
                cov_3x3,
                cov_spatial_3x3,
                extent_3d,
                view_weights,
                prop_weights,
                fused_pres,
                n_active,
            ) = self.fuser(
                lift=lift,
                p_present=p_present,
                peak_scores=peak_scores,
                presence_logit=presence_logit,
                view_mask=view_mask,
                tau=tau,
                hard_gate=hard_gate,
                fusion_mode=fusion_mode,
            )

            pos_ref0 = torch.einsum("bij,bj->bi", R_w2c[:, 0].float(), pos_3d) + t_w2c[:, 0].float()
            inv_scalars = torch.cat(
                [
                    pos_ref0.clamp(-20.0, 20.0) / 5.0,
                    cov3_se3_invariants(cov_3x3, eps=1e-5),
                    cov3_se3_invariants(cov_spatial_3x3, eps=1e-5),
                    extent_3d.clamp(0.0, 10.0) / 2.0,
                    fused_pres.unsqueeze(-1),
                    torch.log1p(n_active.clamp(min=0.0)).unsqueeze(-1),
                ],
                dim=-1,
            )
            slot_token = self.slot_enc(inv_scalars)
            return QMGSE3BridgeOutput(
                per_view=lift,
                pos_3d=pos_3d,
                cov_3x3=cov_3x3,
                cov_spatial_3x3=cov_spatial_3x3,
                extent_3d=extent_3d,
                slot_token=slot_token,
                inv_scalars=inv_scalars,
                view_weights=view_weights,
                proposal_weights=prop_weights,
                fused_presence_prob=fused_pres,
                n_active_views=n_active,
                single_view_pos_3d=lift.mu_world[:, :, 0, :],
                single_view_extent_3d=lift.extent_3d[:, :, 0, :],
            )


class QueryConditionedSE3RelationalSlots(nn.Module):
    """Lightweight (<1M-param), 100% differentiable, exact SE(3)-invariant relational slot generator (v1.1).

    Ported from `work_bs4_counterfactual_slots/probe_relational_readout.py` with the sharp top-k
    entropy fix (`relational_topk_slots=4`, `relational_tau_max=64.0`) and strict FSDP2 1D-parameter
    and `P0.5` prompt-mask isolation guarantees.

    Produces `4` `RelationalSlotTokens` (`[B, 4, slot_dim]`) appended onto `StructuredSE3ControlSlots`:
      - Token 0: Gravity-aligned chiral projection (`cos`, `sin`, `proj_fwd`, `proj_right`, `s_face`, `d12`, `d13`, `d23`)
      - Token 1: Relative camera ΔSE(3) motion (`cos Δyaw`, `sin Δyaw`, `||Δt||`, `log1p||Δt||`, `Δtz`, cam->obj1 range)
      - Token 2: Pairwise 3D metric distance, surface-gap proxy, and 3D OBB log-extent ratio
      - Token 3: Differentiable soft category instance count + role-binding confidence / entropy summary

    Exact geometric invariants (computed internally in `torch.float64`):
      - `< 1e-5` exact invariance under arbitrary gravity-preserving rigid world transforms `(R_z(theta), t_0)`.
      - Exact `O(3)` gravity-mirror antisymmetry on `sin_chiral` (`(x, y, z) -> (-x, y, z)` flips sign).
      - Strictly `P0.5` zero gold-answer / padding leakage (exact `0.0` drift when masked tokens mutate).
    """

    def __init__(
        self,
        slot_dim: int = 256,
        d_prompt_in: Optional[int] = None,
        d_sem_in: Optional[int] = None,
        d_model: Optional[int] = None,
        n_heads: int = 4,
        relational_topk_slots: int = 4,
        relational_tau_max: float = 64.0,
    ) -> None:
        super().__init__()
        self.slot_dim = int(slot_dim)
        self.d_prompt_in = int(d_prompt_in if d_prompt_in is not None else self.slot_dim)
        self.d_sem_in = int(d_sem_in if d_sem_in is not None else self.slot_dim)
        d_m = int(d_model if d_model is not None else min(self.slot_dim, 128))
        eff_heads = int(n_heads)
        while eff_heads > 1 and (d_m % eff_heads != 0):
            eff_heads -= 1
        self.d_model = d_m
        self.n_heads = eff_heads
        self.head_dim = self.d_model // self.n_heads
        self.relational_topk_slots = int(relational_topk_slots)
        self.relational_tau_max = float(relational_tau_max)

        # Prompt projection + 1-layer prompt context encoder for syntactic role-token localization
        self.in_txt_norm = RMSNorm(self.d_prompt_in)
        self.in_txt_proj = nn.Linear(self.d_prompt_in, self.d_model)
        self.p_norm1 = RMSNorm(self.d_model)
        self.p_qkv = nn.Linear(self.d_model, 3 * self.d_model, bias=False)
        self.p_out = nn.Linear(self.d_model, self.d_model, bias=False)
        self.p_norm2 = RMSNorm(self.d_model)
        self.p_ffn = nn.Sequential(
            nn.Linear(self.d_model, self.d_model * 2),
            nn.GELU(),
            nn.Linear(self.d_model * 2, self.d_model),
        )
        self.p_final_norm = RMSNorm(self.d_model)

        # Semantic cosine matching subspace (strictly SE(3)-invariant!)
        self.sem_txt_proj = nn.Linear(self.d_model, self.d_model, bias=False)
        self.sem_obj_proj = nn.Linear(self.d_sem_in, self.d_model, bias=False)

        # Role token attention logits (3 roles: Anchor/Obj1, Ref/Obj2, Target) + facing predictor
        self.role_tok_head = nn.Linear(self.d_model, 3)
        self.facing_head = nn.Sequential(nn.Linear(self.d_model, 64), nn.GELU(), nn.Linear(64, 1))

        # SE(3)-invariant temporal/extent/covariance disambiguation bias: [temp(5), cov_inv(4), extent(3)] = 12
        self.slot_inv_proj = nn.Sequential(nn.Linear(12, 64), nn.GELU(), nn.Linear(64, 64))
        self.prompt_disambig_proj = nn.Linear(self.d_model, 3 * 64)
        # All scalar/vector params strictly 1D for FSDP2 compatibility!
        self.log_tau_sem = nn.Parameter(torch.tensor([2.8, 2.8, 2.8], dtype=torch.float32))
        self.count_gamma = nn.Parameter(torch.tensor([12.0], dtype=torch.float32))
        self.count_thresh = nn.Parameter(torch.tensor([0.55], dtype=torch.float32))

        # Camera-pose slot soft binding weights `beta_a, beta_b` (strictly SE(3)-invariant metadata!)
        # Per-camera invariant input: [is_valid(1), ord_01(1), f_norm(1), start_hint(1), end_hint(1)] = 5
        self.cam_inv_proj = nn.Sequential(nn.Linear(5, 64), nn.GELU(), nn.Linear(64, 64))
        self.prompt_cam_proj = nn.Linear(self.d_model, 2 * 64)
        self.cam_order_bias = nn.Parameter(torch.tensor([4.0, 4.0], dtype=torch.float32))

        # 4 explicit SE(3)-invariant RelationalSlotToken projections -> [B, 4, slot_dim]
        self.rel_chiral_proj = nn.Sequential(nn.Linear(11, self.slot_dim), nn.GELU(), nn.Linear(self.slot_dim, self.slot_dim))
        self.rel_motion_proj = nn.Sequential(nn.Linear(10, self.slot_dim), nn.GELU(), nn.Linear(self.slot_dim, self.slot_dim))
        self.rel_sizedist_proj = nn.Sequential(nn.Linear(16, self.slot_dim), nn.GELU(), nn.Linear(self.slot_dim, self.slot_dim))
        self.rel_count_proj = nn.Sequential(nn.Linear(10, self.slot_dim), nn.GELU(), nn.Linear(self.slot_dim, self.slot_dim))
        self.rel_type_emb = nn.Embedding(4, self.slot_dim)
        self.rel_norm = RMSNorm(self.slot_dim)

    def forward(
        self,
        prompt_tokens: torch.Tensor,  # [B, L, d_prompt_in] strictly P0.5 prompt-only
        prompt_mask: torch.Tensor,    # [B, L] bool
        obj_pos: torch.Tensor,        # [B, E, 3]
        obj_extent: torch.Tensor,     # [B, E, 3]
        obj_cov_inv: torch.Tensor,    # [B, E, 4]
        obj_temp: torch.Tensor,       # [B, E, 5]
        obj_sem: torch.Tensor,        # [B, E, d_sem_in]
        obj_valid: torch.Tensor,      # [B, E] bool
        cam_pos: torch.Tensor,        # [B, N, 3]
        cam_fwd_xy: torch.Tensor,     # [B, N, 2]
        cam_meta: torch.Tensor,       # [B, N, 5]
        cam_valid: torch.Tensor,      # [B, N] bool
    ) -> Dict[str, torch.Tensor]:
        with torch.amp.autocast(device_type=prompt_tokens.device.type, enabled=False):
            bsz, seq_l, _ = prompt_tokens.shape
            k_ent = obj_pos.shape[1]
            device = prompt_tokens.device

            # 1. Strictly P0.5-masked prompt contextualization (0.0 drift when masked tokens mutate!)
            p_valid = prompt_mask.to(device=device).bool()
            has_tok = p_valid.any(dim=-1, keepdim=True)  # [B, 1]
            safe_p_valid = p_valid.clone()
            safe_p_valid[:, 0:1] = safe_p_valid[:, 0:1] | (~has_tok)
            p_wt = p_valid.float()

            q_in = prompt_tokens.float() * p_wt.unsqueeze(-1)
            q_txt = self.in_txt_proj(self.in_txt_norm(q_in)) * p_wt.unsqueeze(-1)

            xn = self.p_norm1(q_txt)
            qkv = self.p_qkv(xn).view(bsz, seq_l, 3, self.n_heads, self.head_dim)
            q, k, v = [t.transpose(1, 2) for t in qkv.unbind(dim=2)]
            sa_mask = safe_p_valid.view(bsz, 1, 1, seq_l)
            attn_out = F.scaled_dot_product_attention(q, k, v, attn_mask=sa_mask)
            h = q_txt + self.p_out(attn_out.transpose(1, 2).contiguous().view(bsz, seq_l, self.d_model))
            h = h + self.p_ffn(self.p_norm2(h))
            h = self.p_final_norm(h) * p_wt.unsqueeze(-1)

            h_cls = (h * p_wt.unsqueeze(-1)).sum(dim=1) / p_wt.sum(dim=1, keepdim=True).clamp(min=1.0)

            r_logits = self.role_tok_head(h).transpose(1, 2)  # [B, 3, L]
            r_logits = r_logits.masked_fill(~safe_p_valid.unsqueeze(1), -1e9)
            w_role = F.softmax(r_logits, dim=-1) * p_wt.unsqueeze(1)
            w_role = w_role / w_role.sum(dim=-1, keepdim=True).clamp(min=1e-12)

            s_face = torch.tanh(self.facing_head(h_cls))  # [B, 1]

            # 2. Sharp role-binding alpha [B, 3, E] using ONLY SE(3)-invariant semantics + slot scalars
            p_sem = F.normalize(self.sem_txt_proj(h), dim=-1, eps=1e-6)
            s_sem = F.normalize(self.sem_obj_proj(obj_sem.float()), dim=-1, eps=1e-6)
            cos_lk = torch.einsum("bld,bed->ble", p_sem, s_sem)
            sem_score = torch.einsum("brl,ble->bre", w_role, cos_lk)  # [B, 3, E]

            slot_inv = torch.cat([obj_temp.float(), obj_cov_inv.float(), obj_extent.float()], dim=-1)  # [B, E, 12]
            s_inv_e = self.slot_inv_proj(slot_inv)  # [B, E, 64]
            p_dis = self.prompt_disambig_proj(h_cls).view(bsz, 3, 64)
            dis_bias = torch.einsum("brd,bed->bre", p_dis, s_inv_e) / math.sqrt(64.0)

            tau = torch.exp(self.log_tau_sem.float()).clamp(min=2.0, max=float(self.relational_tau_max)).view(1, 3, 1)
            ov_bool = obj_valid.to(device=device).bool()
            has_obj = ov_bool.any(dim=-1, keepdim=True)
            safe_ov = ov_bool.clone()
            safe_ov[:, 0:1] = safe_ov[:, 0:1] | (~has_obj)

            raw_alpha_logits = (tau * sem_score + dis_bias).masked_fill(~safe_ov.unsqueeze(1), -1e4)
            # Differentiable top-k binding fix: masks non-top-k background slots to -1e4 before softmax
            if self.relational_topk_slots > 0 and self.relational_topk_slots < k_ent:
                k_eff = min(int(self.relational_topk_slots), k_ent)
                _, topk_idx = torch.topk(raw_alpha_logits, k=k_eff, dim=-1)
                topk_mask = torch.zeros_like(raw_alpha_logits, dtype=torch.bool)
                topk_mask.scatter_(-1, topk_idx, True)
                topk_mask = topk_mask & safe_ov.unsqueeze(1)
                any_kept = topk_mask.any(dim=-1, keepdim=True)
                topk_mask = torch.where(any_kept, topk_mask, safe_ov.unsqueeze(1))
                alpha_logits = raw_alpha_logits.masked_fill(~topk_mask, -1e4)
            else:
                alpha_logits = raw_alpha_logits
            alpha = F.softmax(alpha_logits, dim=-1)  # [B, 3, E]

            # 3. Camera-pose soft binding beta_a, beta_b [B, N] (strictly SE(3)-invariant metadata!)
            cv_bool = cam_valid.to(device=device).bool()
            has_cam = cv_bool.any(dim=-1, keepdim=True)
            safe_cv = cv_bool.clone()
            safe_cv[:, 0:1] = safe_cv[:, 0:1] | (~has_cam)

            c_inv_e = self.cam_inv_proj(cam_meta.float())  # [B, N, 64]
            p_cam = self.prompt_cam_proj(h_cls).view(bsz, 2, 64)
            beta_logits = torch.einsum("bad,bnd->ban", p_cam, c_inv_e) / math.sqrt(64.0)
            start_hint = cam_meta[..., 3].float()
            end_hint = cam_meta[..., 4].float()
            beta_logits = beta_logits + torch.stack(
                [self.cam_order_bias[0].float() * start_hint, self.cam_order_bias[1].float() * end_hint],
                dim=1,
            )
            beta_logits = beta_logits.masked_fill(~safe_cv.unsqueeze(1), -1e9)
            beta = F.softmax(beta_logits, dim=-1)  # [B, 2, N]
            beta_a, beta_b = beta[:, 0, :], beta[:, 1, :]

            # 4. Exact differentiable SE(3)-invariant geometry strictly in float64 -> <1e-5 invariance!
            mu_d = obj_pos.to(torch.float64)
            ext_f = obj_extent.float()
            cpos_d = cam_pos.to(torch.float64)
            cfwd_d = cam_fwd_xy.to(torch.float64)
            alpha_d = alpha.to(torch.float64)
            alpha_d = alpha_d / alpha_d.sum(dim=-1, keepdim=True).clamp(min=1e-12)
            beta_a_d = beta_a.to(torch.float64)
            beta_a_d = beta_a_d / beta_a_d.sum(dim=-1, keepdim=True).clamp(min=1e-12)
            beta_b_d = beta_b.to(torch.float64)
            beta_b_d = beta_b_d / beta_b_d.sum(dim=-1, keepdim=True).clamp(min=1e-12)
            s_face_d = s_face.to(torch.float64)

            mu_roles = torch.einsum("bre,bed->brd", alpha_d, mu_d)  # [B, 3, 3] fp64
            ext_roles = torch.einsum("bre,bed->brd", alpha, ext_f)  # [B, 3, 3] fp32
            mu1, mu2, mu3 = mu_roles[:, 0], mu_roles[:, 1], mu_roles[:, 2]
            ext1, ext2, ext3 = ext_roles[:, 0], ext_roles[:, 1], ext_roles[:, 2]

            # (a) Signed gravity-aligned chiral projection (+Z gravity: u_right = (u_y, -u_x))
            h_xy = s_face_d * (mu2[:, :2] - mu1[:, :2])
            h_norm = torch.sqrt((h_xy * h_xy).sum(dim=-1, keepdim=True) + 1e-6)
            u_ab = h_xy / h_norm
            u_right = torch.stack([u_ab[:, 1], -u_ab[:, 0]], dim=-1)
            d_ac = mu3[:, :2] - mu1[:, :2]
            d_ac_norm = torch.sqrt((d_ac * d_ac).sum(dim=-1, keepdim=True) + 1e-6)
            d_ac_hat = d_ac / d_ac_norm
            proj_fwd = (d_ac * u_ab).sum(dim=-1).float()
            proj_right = (d_ac * u_right).sum(dim=-1).float()
            cos_chiral = (d_ac_hat * u_ab).sum(dim=-1).float()
            sin_chiral = (d_ac_hat * u_right).sum(dim=-1).float()

            # (b) Pairwise 3D metric distances & 3D OBB log-extent ratio
            d12 = torch.sqrt(((mu2 - mu1) ** 2).sum(dim=-1) + 1e-6).float()
            d13 = torch.sqrt(((mu3 - mu1) ** 2).sum(dim=-1) + 1e-6).float()
            d23 = torch.sqrt(((mu3 - mu2) ** 2).sum(dim=-1) + 1e-6).float()
            dz12 = (mu2[:, 2] - mu1[:, 2]).float()
            dz13 = (mu3[:, 2] - mu1[:, 2]).float()
            gap12 = F.softplus(d12 - 0.5 * (ext1[:, 1] + ext2[:, 1]))
            e1_max = ext1[:, 2].clamp(min=1e-3)
            e2_max = ext2[:, 2].clamp(min=1e-3)
            log_size_ratio = torch.log(e2_max / e1_max)
            size_diff = e2_max - e1_max

            # (c) Relative camera ΔSE(3) displacement & gravity-leveled Δyaw
            t_a = torch.einsum("bn,bnd->bd", beta_a_d, cpos_d)
            t_b = torch.einsum("bn,bnd->bd", beta_b_d, cpos_d)
            dt_cam = t_b - t_a
            cam_dist = torch.sqrt((dt_cam * dt_cam).sum(dim=-1) + 1e-6).float()
            cam_horiz = torch.sqrt((dt_cam[:, :2] ** 2).sum(dim=-1) + 1e-6).float()
            cam_dz = dt_cam[:, 2].float()

            fa_xy_raw = torch.einsum("bn,bnd->bd", beta_a_d, cfwd_d)
            fb_xy_raw = torch.einsum("bn,bnd->bd", beta_b_d, cfwd_d)
            fa_xy = fa_xy_raw / torch.sqrt((fa_xy_raw * fa_xy_raw).sum(dim=-1, keepdim=True) + 1e-6)
            fb_xy = fb_xy_raw / torch.sqrt((fb_xy_raw * fb_xy_raw).sum(dim=-1, keepdim=True) + 1e-6)
            cos_dyaw = (fa_xy * fb_xy).sum(dim=-1).float()
            sin_dyaw = (fa_xy[:, 0] * fb_xy[:, 1] - fa_xy[:, 1] * fb_xy[:, 0]).float()
            dt_fwd_a = (dt_cam[:, :2] * fa_xy).sum(dim=-1).float()
            dt_left_a = (dt_cam[:, 0] * (-fa_xy[:, 1]) + dt_cam[:, 1] * fa_xy[:, 0]).float()
            c_to_o1 = mu1 - t_a
            c_to_o1_horiz = torch.sqrt((c_to_o1[:, :2] ** 2).sum(dim=-1) + 1e-6).float()
            c_to_o1_dz = c_to_o1[:, 2].float()
            h_norm_f = h_norm.float()

            # (d) Differentiable soft category instance count & binding entropy summary
            gamma_c = self.count_gamma[0].float().clamp(min=1.0, max=30.0)
            thresh_c = self.count_thresh[0].float()
            match_probs = torch.sigmoid(gamma_c * (sem_score[:, 0, :] - thresh_c))
            soft_count = (match_probs * ov_bool.float()).sum(dim=-1)
            max_sem = sem_score.masked_fill(~safe_ov.unsqueeze(1), -1.0).max(dim=-1).values
            ent_alpha = -(alpha * torch.log(alpha.clamp(min=1e-7))).sum(dim=-1)  # [B, 3]
            n_valid_norm = ov_bool.float().sum(dim=-1) / float(max(k_ent, 1))

            # 5. Pack 4 explicit SE(3)-invariant relation vectors -> [B, 4, slot_dim]
            f_chiral = torch.stack(
                [
                    cos_chiral,
                    sin_chiral,
                    proj_fwd / 5.0,
                    proj_right / 5.0,
                    s_face.squeeze(-1),
                    torch.log1p(d12),
                    torch.log1p(d13),
                    torch.log1p(d23),
                    dz12 / 3.0,
                    dz13 / 3.0,
                    (h_norm_f.squeeze(-1) > 0.05).float(),
                ],
                dim=-1,
            )  # [B, 11]
            f_motion = torch.stack(
                [
                    cos_dyaw,
                    sin_dyaw,
                    cam_dist / 5.0,
                    torch.log1p(cam_dist),
                    cam_horiz / 5.0,
                    cam_dz / 3.0,
                    dt_fwd_a / 5.0,
                    dt_left_a / 5.0,
                    torch.log1p(c_to_o1_horiz),
                    c_to_o1_dz / 3.0,
                ],
                dim=-1,
            )  # [B, 10]
            f_sizedist = torch.cat(
                [
                    torch.stack(
                        [
                            d12 / 5.0,
                            torch.log1p(d12),
                            gap12 / 5.0,
                            torch.log1p(gap12),
                            log_size_ratio.clamp(min=-4.0, max=4.0),
                            size_diff.clamp(min=-3.0, max=3.0),
                            torch.log1p(e1_max),
                            torch.log1p(e2_max),
                            d13 / 5.0,
                            torch.log1p(d13),
                        ],
                        dim=-1,
                    ),
                    ext1,
                    ext2,
                ],
                dim=-1,
            )  # [B, 16]
            f_count = torch.cat(
                [
                    torch.stack(
                        [
                            soft_count / 10.0,
                            torch.log1p(soft_count),
                            n_valid_norm,
                            torch.log1p(c_to_o1_horiz),
                        ],
                        dim=-1,
                    ),
                    max_sem,
                    ent_alpha / 3.8,
                ],
                dim=-1,
            )  # [B, 10]

            t0 = self.rel_chiral_proj(f_chiral) + self.rel_type_emb.weight[0]
            t1 = self.rel_motion_proj(f_motion) + self.rel_type_emb.weight[1]
            t2 = self.rel_sizedist_proj(f_sizedist) + self.rel_type_emb.weight[2]
            t3 = self.rel_count_proj(f_count) + self.rel_type_emb.weight[3]
            rel_tokens = self.rel_norm(torch.stack([t0, t1, t2, t3], dim=1))  # [B, 4, slot_dim]

            return {
                "rel_tokens": rel_tokens,
                "alpha_logits": alpha_logits,
                "alpha": alpha,
                "beta_logits": beta_logits,
                "beta": beta,
                "s_face": s_face.squeeze(-1),
                "cos_chiral": cos_chiral,
                "sin_chiral": sin_chiral,
                "proj_fwd": proj_fwd,
                "proj_right": proj_right,
                "cos_dyaw": cos_dyaw,
                "sin_dyaw": sin_dyaw,
                "log_size_ratio": log_size_ratio,
                "cam_dist": cam_dist,
                "d12": d12,
                "gap12": gap12,
                "c_to_o1_horiz": c_to_o1_horiz,
                "soft_count": soft_count,
                "ent_alpha": ent_alpha,
            }


class StructuredSE3ControlSlots(nn.Module):
    """Spatial-V2 v1.0 Structured SE(3) Control Slots (`implementation='structured_se3'`).

    Fixed slot allocation (`32` total):
      - Slot `0`: camera/scale/gravity summary slot.
      - Slots `1..5` (`M=5`): query-conditioned slots lifted directly from `QwenMicroGrounder`'s
        predicted boxes + `28x28` eroded masklets + native `z_hi` via `QMGToSE3SlotBridge`
        (`topk_mahal` consensus + asymmetric Cauchy IRLS + world Cauchy IRLS + `R Sigma R^T`).
      - Slots `6..31` (`26`): ordinary scene entity slots lifted via `DifferentiableMasklet3DLifter`
        (`z_hi` + `R Sigma R^T` + FP64-internal precision fusion across views).

    Keeps FP32 geometric state (`pos_3d`, `cov_3x3`, `cov_spatial_3x3`, `extent_3d`) strictly
    separate from Qwen semantic descriptors (reuses Qwen visual features — zero scratch vocab!).
    Strict FP32 storage & compute with ZERO `.detach()` on student paths.
    """

    def __init__(
        self,
        cfg: GeoControlSlotsConfig,
        d_patch_in: int,
        d_text_in: int,
        d_vis_semantic: Optional[int] = None,
    ) -> None:
        super().__init__()
        self.cfg = cfg
        self.num_slots = int(cfg.num_slots)
        self.num_entities = self.num_slots - 1
        self.num_query_slots = min(int(cfg.num_query_proposals), self.num_entities)
        self.num_ordinary_slots = self.num_entities - self.num_query_slots
        self.slot_dim = int(cfg.slot_dim)
        self.mask_size = int(cfg.mask_size)
        self.n_horiz = len(cfg.flow_horizons)
        self.d_vis_semantic = int(d_vis_semantic if d_vis_semantic is not None else d_text_in)

        bridge_cfg = QMGSE3BridgeConfig(
            mask_size=self.mask_size,
            irls_iters=int(cfg.irls_iters),
            mv_irls_iters=int(cfg.mv_irls_iters),
            mahal_gate_sigma=float(cfg.mahal_gate_sigma),
            lateral_min_sigma=float(cfg.lateral_min_sigma),
            presence_tau=float(cfg.presence_tau),
            fusion_mode=str(cfg.fusion_mode),
            slot_dim=self.slot_dim,
        )
        self.qmg_bridge = QMGToSE3SlotBridge(bridge_cfg)
        self.ordinary_lifter = DifferentiableMasklet3DLifter(bridge_cfg)

        # Fallback query proposal head (used only when called standalone without QwenMicroGrounder)
        self.patch_proj = nn.Linear(d_patch_in + 5, self.slot_dim)
        self.ordinary_queries = nn.Parameter(torch.randn(1, self.num_entities, self.slot_dim) * 0.02)
        self.text_proj = nn.Linear(d_text_in, self.slot_dim, bias=False)
        self.text_norm = RMSNorm(self.slot_dim)
        self.text_cross_attn = nn.MultiheadAttention(self.slot_dim, cfg.num_heads, batch_first=True)
        self.ms_norm = RMSNorm(self.slot_dim)
        self.ms_cross_attn = nn.MultiheadAttention(self.slot_dim, cfg.num_heads, batch_first=True)

        # Ordinary (and fallback query) soft box + masklet logit predictor
        self.ordinary_box_head = nn.Sequential(
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, self.slot_dim),
            nn.SiLU(),
            nn.Linear(self.slot_dim, 6),  # [cx, cy, w, h, pres, occ]
        )
        with torch.no_grad():
            self.ordinary_box_head[-1].bias.zero_()
            self.ordinary_box_head[-1].bias[2] = -0.6
            self.ordinary_box_head[-1].bias[3] = -0.6
        self.ordinary_mask_head = nn.Sequential(
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, 7 * 7),
        )

        # Shared Qwen visual semantic descriptor projector (NO scratch vocab encoder!)
        self.sem_vis_proj = nn.Sequential(
            RMSNorm(self.d_vis_semantic),
            nn.Linear(self.d_vis_semantic, self.slot_dim),
        )
        # SE(3)-invariant geometry -> slot token encoder (View-0 pos + cov invariants + spatial invariants + extents + 4D + conf)
        # [pos_ref(3), cov_inv(4), sp_inv(4), extent(3), vis(1), p_stat(1), disp_4d_norm(H)] = 16 + H
        self.entity_geo_enc = nn.Sequential(
            nn.LayerNorm(16 + self.n_horiz),
            nn.Linear(16 + self.n_horiz, self.slot_dim),
            nn.SiLU(),
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, self.slot_dim),
        )
        self.entity_out_norm = RMSNorm(self.slot_dim)

        self.cam_slot_enc = nn.Sequential(
            nn.Linear(18, self.slot_dim),
            nn.SiLU(),
            RMSNorm(self.slot_dim),
            nn.Linear(self.slot_dim, self.slot_dim),
        )
        self.cam_out_norm = RMSNorm(self.slot_dim)

        self.stream_gate = nn.Sequential(
            nn.Linear(self.slot_dim * 2 + 2, self.slot_dim),
            nn.SiLU(),
            nn.Linear(self.slot_dim, self.slot_dim),
        )
        self.stream_conf_head = nn.Linear(self.slot_dim, 1)

        # Optional Spatial-V2 v1.1 QueryConditionedSE3RelationalSlots (+4 relational tokens -> 36 slots)
        self.enable_relational_slots = bool(getattr(cfg, "enable_relational_slots", False))
        if self.enable_relational_slots:
            self.relational_slots: Optional[QueryConditionedSE3RelationalSlots] = QueryConditionedSE3RelationalSlots(
                slot_dim=self.slot_dim,
                d_prompt_in=self.slot_dim,
                d_sem_in=self.slot_dim,
                d_model=min(self.slot_dim, 128),
                n_heads=min(int(cfg.num_heads), 4),
                relational_topk_slots=int(getattr(cfg, "relational_topk_slots", 4)),
                relational_tau_max=float(getattr(cfg, "relational_tau_max", 64.0)),
            )
        else:
            self.relational_slots = None

    def _snapshot_fp32(self) -> Dict[str, torch.Tensor]:
        return {k: v.detach().float().clone() for k, v in self.state_dict().items() if torch.is_floating_point(v)}

    def _restore_fp32(self, snap: Dict[str, torch.Tensor]) -> None:
        super().float()
        cur = dict(self.named_parameters())
        cur.update(dict(self.named_buffers()))
        with torch.no_grad():
            for k, saved in snap.items():
                if k in cur and torch.is_floating_point(cur[k]):
                    cur[k].data.copy_(saved.to(device=cur[k].device, dtype=torch.float32))

    def to(self, *args, **kwargs) -> "StructuredSE3ControlSlots":
        snap = self._snapshot_fp32()
        res = super().to(*args, **kwargs)
        self._restore_fp32(snap)
        return res

    def bfloat16(self) -> "StructuredSE3ControlSlots":
        snap = self._snapshot_fp32()
        res = super().bfloat16()
        self._restore_fp32(snap)
        return res

    def half(self) -> "StructuredSE3ControlSlots":
        snap = self._snapshot_fp32()
        res = super().half()
        self._restore_fp32(snap)
        return res

    @staticmethod
    def _precision_fuse_per_slot(
        mu_world: torch.Tensor,          # [B, N, K, 3]
        cov_loc_world: torch.Tensor,     # [B, N, K, 3, 3]
        cov_sp_world: torch.Tensor,      # [B, N, K, 3, 3]
        weights: torch.Tensor,           # [B, N, K] non-negative view weights
        streaming_causal: bool = False,
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        """Exact centered FP64 precision-weighted Gaussian fusion across views for K slots (both clip & causal prefix).

        Returns `(pos_clip [B,K,3], cov_clip [B,K,3,3], cov_sp_clip [B,K,3,3],
                  pos_causal [B,N,K,3], cov_causal [B,N,K,3,3], cov_sp_causal [B,N,K,3,3])`.
        """
        bsz, n_views, k_cnt, _ = mu_world.shape
        device = mu_world.device
        lam_v, _ = sym3_inv_and_logdet(cov_loc_world, eps=1e-4)  # [B, N, K, 3, 3]

        w_d = weights.to(torch.float64).clamp(min=0.0) + 1e-6
        mu_d = mu_world.to(torch.float64)
        lam_d = lam_v.to(torch.float64)
        csp_d = cov_sp_world.to(torch.float64)
        eye3_d = torch.eye(3, device=device, dtype=torch.float64)

        # Causal prefix precision fusion (strictly views 0..t, zero future leak!)
        cum_w = torch.cumsum(w_d, dim=1).clamp(min=1e-12)  # [B, N, K]
        cum_lam = torch.cumsum(w_d[..., None, None] * lam_d, dim=1)  # [B, N, K, 3, 3]
        cum_lam = 0.5 * (cum_lam + cum_lam.transpose(-1, -2)) + 1e-6 * eye3_d
        cov_causal, _ = sym3_inv_and_logdet(cum_lam, eps=0.0)
        cov_causal = 0.5 * (cov_causal + cov_causal.transpose(-1, -2))

        mu_ref_c = torch.cumsum(w_d.unsqueeze(-1) * mu_d, dim=1) / cum_w.unsqueeze(-1)
        # Centered algebra: sum(w L x) - (sum w L) mu_ref == sum(w L (x - mu_ref))
        cum_lx = torch.cumsum(torch.einsum("bnk,bnkij,bnkj->bnki", w_d, lam_d, mu_d), dim=1)
        rhs_c = cum_lx - torch.einsum("bnkij,bnkj->bnki", cum_lam, mu_ref_c)
        pos_causal = (mu_ref_c + torch.einsum("bnkij,bnkj->bnki", cov_causal.to(torch.float64), rhs_c)).to(torch.float32)
        cov_sp_causal = sym3_regularize(
            (torch.cumsum(w_d[..., None, None] * csp_d, dim=1) / cum_w[..., None, None]).to(torch.float32), eps=1e-5
        )

        if streaming_causal:
            return pos_causal[:, -1], cov_causal[:, -1], cov_sp_causal[:, -1], pos_causal, cov_causal, cov_sp_causal

        # Full bidirectional clip fusion
        w_sum = w_d.sum(dim=1).clamp(min=1e-12)  # [B, K]
        lam_clip = torch.einsum("bnk,bnkij->bkij", w_d, lam_d)
        lam_clip = 0.5 * (lam_clip + lam_clip.transpose(-1, -2)) + 1e-6 * eye3_d
        cov_clip, _ = sym3_inv_and_logdet(lam_clip, eps=0.0)
        cov_clip = 0.5 * (cov_clip + cov_clip.transpose(-1, -2))

        mu_ref = torch.einsum("bnk,bnki->bki", w_d / w_sum.unsqueeze(1), mu_d)
        innov = mu_d - mu_ref.unsqueeze(1)
        rhs = torch.einsum("bnk,bnkij,bnkj->bki", w_d, lam_d, innov)
        pos_clip = (mu_ref + torch.einsum("bkij,bkj->bki", cov_clip.to(torch.float64), rhs)).to(torch.float32)
        cov_sp_clip = sym3_regularize(
            torch.einsum("bnk,bnkij->bkij", w_d / w_sum.unsqueeze(1), csp_d).to(torch.float32), eps=1e-5
        )
        return pos_clip, cov_clip, cov_sp_clip, pos_causal, cov_causal, cov_sp_causal

    def _sample_semantic_descriptors(
        self,
        vis_sem_2d: Optional[torch.Tensor],   # [B, N, Hm, Wm, D_vis]
        boxes_cxcywh: torch.Tensor,           # [B, N, K, 4]
        fallback_q: torch.Tensor,             # [B, N, K, slot_dim]
    ) -> torch.Tensor:
        """Sample Qwen visual semantic descriptors inside each slot's 2D box via differentiable grid_sample."""
        bsz, n_views, k_cnt, _ = boxes_cxcywh.shape
        if vis_sem_2d is None:
            return fallback_q
        hm, wm, d_v = vis_sem_2d.shape[2], vis_sem_2d.shape[3], vis_sem_2d.shape[4]
        v_proj = self.sem_vis_proj(vis_sem_2d.float())  # [B, N, Hm, Wm, slot_dim]
        v_map = v_proj.permute(0, 1, 4, 2, 3).reshape(bsz * n_views, self.slot_dim, hm, wm)
        grid = build_differentiable_box_grid(boxes_cxcywh.float(), mask_size=4).reshape(bsz * n_views, k_cnt * 4, 4, 2)
        sampled = F.grid_sample(v_map, grid, mode="bilinear", padding_mode="border", align_corners=False)
        return sampled.reshape(bsz, n_views, self.slot_dim, k_cnt, 16).mean(dim=-1).permute(0, 1, 3, 2)

    def forward(
        self,
        rgb: torch.Tensor,
        patch_tokens: torch.Tensor,
        geo_out: NativeGeometryOutput,
        text_embeds: Optional[torch.Tensor] = None,
        text_attention_mask: Optional[torch.Tensor] = None,
        view_mask: Optional[torch.Tensor] = None,
        timestamps: Optional[torch.Tensor] = None,
        world_to_base_T: Optional[torch.Tensor] = None,
        base_transform_valid: Optional[torch.Tensor] = None,
        prev_state: Optional[GeoSlotStreamState] = None,
        streaming_causal: bool = False,
        *,
        qmg_out: Optional[QwenMicroGrounderOutput] = None,
        vis_semantic_2d: Optional[torch.Tensor] = None,
        prev_entity_state: Optional[StructuredEntityState] = None,
    ) -> GeoControlSlotsOutput:
        with torch.amp.autocast(device_type=rgb.device.type, enabled=False):
            return self._forward_fp32(
                rgb=rgb,
                patch_tokens=patch_tokens,
                geo_out=geo_out,
                text_embeds=text_embeds,
                text_attention_mask=text_attention_mask,
                view_mask=view_mask,
                timestamps=timestamps,
                world_to_base_T=world_to_base_T,
                base_transform_valid=base_transform_valid,
                prev_state=prev_state,
                streaming_causal=streaming_causal,
                qmg_out=qmg_out,
                vis_semantic_2d=vis_semantic_2d,
                prev_entity_state=prev_entity_state,
            )

    def _forward_fp32(
        self,
        rgb: torch.Tensor,
        patch_tokens: torch.Tensor,
        geo_out: NativeGeometryOutput,
        text_embeds: Optional[torch.Tensor],
        text_attention_mask: Optional[torch.Tensor],
        view_mask: Optional[torch.Tensor],
        timestamps: Optional[torch.Tensor],
        world_to_base_T: Optional[torch.Tensor],
        base_transform_valid: Optional[torch.Tensor],
        prev_state: Optional[GeoSlotStreamState],
        streaming_causal: bool,
        *,
        qmg_out: Optional[QwenMicroGrounderOutput],
        vis_semantic_2d: Optional[torch.Tensor],
        prev_entity_state: Optional[StructuredEntityState],
    ) -> GeoControlSlotsOutput:
        bsz, n_views, _, _, _ = rgb.shape
        h2, w2 = geo_out.z_final.shape[-2], geo_out.z_final.shape[-1]
        device = rgb.device
        vm = torch.ones((bsz, n_views), dtype=torch.bool, device=device) if view_mask is None else view_mask.bool()
        vm_f = vm.float()

        # Streaming overlap timestamp guard (identical to legacy GeoControlSlots!)
        cur_last_ts: Optional[torch.Tensor] = None
        if timestamps is not None:
            ts_f = timestamps.float()
            if not bool(torch.isfinite(ts_f).all().item()):
                raise ValueError("Non-finite timestamps passed to StructuredSE3ControlSlots!")
            cur_last_ts = torch.where(vm, ts_f, torch.full_like(ts_f, -1e9)).max(dim=1).values
            if prev_state is not None:
                if prev_state.last_timestamp is None or not bool(torch.isfinite(prev_state.last_timestamp).all().item()):
                    raise ValueError("Streaming prev_state missing valid finite last_timestamp!")
                first_valid_ts = torch.where(vm, ts_f, torch.full_like(ts_f, 1e9)).min(dim=1).values
                if bool((first_valid_ts <= prev_state.last_timestamp.float()).any().item()):
                    raise ValueError("Overlapping/replayed streaming window timestamps detected; failing closed!")

        # 1. Select native metric depth map (`z_hi` 280x280 when available, else `z_final` 20x20)
        depth_map = geo_out.z_hi.float() if geo_out.z_hi is not None else geo_out.z_final.float()
        depth_conf = geo_out.z_hi_conf.float() if geo_out.z_hi_conf is not None else geo_out.z_rel_conf.float()
        depth_sigma = geo_out.depth_out.sigma_depth.float()
        K_intr = geo_out.K_eff_fine.float()
        K_ref_hw = (h2, w2)
        R_w2c = geo_out.pose_out.rot_canon.float()
        t_w2c = geo_out.pose_out.trans_canon.float()

        # 2. Ordinary scene queries (and fallback query proposals when qmg_out is None)
        conf_grid = torch.exp(-0.5 * geo_out.depth_out.log_var_depth.float()).clamp(0.05, 20.0)
        p_in = torch.cat(
            [
                patch_tokens.float(),
                geo_out.pmap_world.float().reshape(bsz, n_views, h2 * w2, 3),
                geo_out.z_final.float().reshape(bsz, n_views, h2 * w2, 1),
                conf_grid.reshape(bsz, n_views, h2 * w2, 1),
            ],
            dim=-1,
        )
        p_feat = self.patch_proj(p_in).reshape(bsz * n_views, h2 * w2, self.slot_dim)

        q_base = self.ordinary_queries.expand(bsz, -1, -1)
        t_proj_for_rel: Optional[torch.Tensor] = None
        t_mask_for_rel: Optional[torch.Tensor] = None
        if text_embeds is not None:
            t_proj = self.text_norm(self.text_proj(text_embeds.float()))
            if text_attention_mask is not None:
                tm_bool = text_attention_mask.bool()
                t_proj = t_proj * tm_bool.unsqueeze(-1).float()
                has_tok = tm_bool.any(dim=-1, keepdim=True)
                safe_tm = tm_bool.clone()
                if not bool(has_tok.all().item()):
                    safe_tm[:, 0:1] = safe_tm[:, 0:1] | (~has_tok)
                t_attn, _ = self.text_cross_attn(q_base, t_proj, t_proj, key_padding_mask=~safe_tm, need_weights=False)
                t_attn = t_attn * has_tok.unsqueeze(-1).float()
                t_mask_for_rel = tm_bool
            else:
                t_attn, _ = self.text_cross_attn(q_base, t_proj, t_proj, need_weights=False)
                t_mask_for_rel = torch.ones((bsz, text_embeds.shape[1]), dtype=torch.bool, device=device)
            t_proj_for_rel = t_proj
            q_base = q_base + t_attn

        q_rep = q_base.unsqueeze(1).expand(bsz, n_views, self.num_entities, self.slot_dim).reshape(
            bsz * n_views, self.num_entities, self.slot_dim
        )
        q_ms, _ = self.ms_cross_attn(self.ms_norm(q_rep), p_feat, p_feat, need_weights=False)
        q_view = (q_rep + q_ms).reshape(bsz, n_views, self.num_entities, self.slot_dim)

        raw_ord = self.ordinary_box_head(q_view)
        ord_cx = torch.sigmoid(raw_ord[..., 0]).clamp(0.02, 0.98)
        ord_cy = torch.sigmoid(raw_ord[..., 1]).clamp(0.02, 0.98)
        ord_bw = torch.sigmoid(raw_ord[..., 2]).clamp(0.03, 0.95)
        ord_bh = torch.sigmoid(raw_ord[..., 3]).clamp(0.03, 0.95)
        ord_boxes = torch.stack([ord_cx, ord_cy, ord_bw, ord_bh], dim=-1)  # [B, N, 31, 4]
        ord_pres_logits = raw_ord[..., 4]
        ord_occ_prob = torch.sigmoid(raw_ord[..., 5])
        ord_mask_7 = self.ordinary_mask_head(q_view).reshape(bsz * n_views * self.num_entities, 1, 7, 7)
        ord_mask_28 = F.interpolate(
            ord_mask_7, size=(self.mask_size, self.mask_size), mode="bilinear", align_corners=False
        ).reshape(bsz, n_views, self.num_entities, self.mask_size, self.mask_size)

        # 3. Assemble 5 query-conditioned slots + 26 ordinary slots -> 31 entity slots
        mq = self.num_query_slots
        if qmg_out is not None and mq > 0:
            q_boxes = qmg_out.topk_boxes_cxcywh[:, :, :mq, :].float()
            q_masks = qmg_out.topk_mask_logits_28[:, :, :mq, :, :].float()
            q_pres_logit = qmg_out.presence_logit.float()
            q_peak_scores = qmg_out.topk_peak_scores[:, :, :mq].float()
            q_pres_per_slot = q_pres_logit.unsqueeze(-1).expand(bsz, n_views, mq)
            q_occ_per_slot = torch.zeros((bsz, n_views, mq), device=device, dtype=torch.float32)
        else:
            q_boxes = ord_boxes[:, :, :mq, :]
            q_masks = ord_mask_28[:, :, :mq, :, :]
            q_pres_per_slot = ord_pres_logits[:, :, :mq]
            q_pres_logit = q_pres_per_slot.mean(dim=-1)
            q_peak_scores = torch.sigmoid(q_pres_per_slot)
            q_occ_per_slot = ord_occ_prob[:, :, :mq]

        # Lift + fuse query-conditioned primary belief via QMGToSE3SlotBridge (`topk_mahal` + world Cauchy IRLS!)
        bridge_out = self.qmg_bridge(
            boxes_cxcywh=q_boxes,
            mask_logits_28=q_masks,
            presence_logit=q_pres_logit,
            peak_scores=q_peak_scores,
            depth_map=depth_map,
            K_intr=K_intr,
            R_w2c=R_w2c,
            t_w2c=t_w2c,
            depth_conf=depth_conf,
            depth_sigma=depth_sigma,
            K_ref_hw=K_ref_hw,
            view_mask=vm,
        )

        # Lift the 26 ordinary slots with the exact same z_hi + eroded masklet + asymmetric IRLS + R Sigma R^T lifter!
        o_boxes = ord_boxes[:, :, mq:, :]
        o_masks = ord_mask_28[:, :, mq:, :, :]
        o_pres_logits = ord_pres_logits[:, :, mq:]
        o_occ_prob = ord_occ_prob[:, :, mq:]
        ord_lift = self.ordinary_lifter(
            boxes_cxcywh=o_boxes,
            mask_logits_28=o_masks,
            depth_map=depth_map,
            K_intr=K_intr,
            R_w2c=R_w2c,
            t_w2c=t_w2c,
            depth_conf=depth_conf,
            depth_sigma=depth_sigma,
            K_ref_hw=K_ref_hw,
        )

        # Combine per-view lifted beliefs across all 31 entity slots: [5 query | 26 ordinary]
        boxes_all = torch.cat([q_boxes, o_boxes], dim=2)
        masks_all = torch.cat([q_masks, o_masks], dim=2)
        pres_logits_all = torch.cat([q_pres_per_slot, o_pres_logits], dim=2)
        pres_prob_all = torch.sigmoid(pres_logits_all) * vm_f.unsqueeze(-1)
        occ_prob_all = torch.cat([q_occ_per_slot, o_occ_prob], dim=2) * vm_f.unsqueeze(-1)
        empty_prob_all = ((1.0 - pres_prob_all) * (1.0 - occ_prob_all)).clamp(0.0, 1.0)
        visibility_all = (pres_prob_all * (1.0 - occ_prob_all)).clamp(0.0, 1.0) * vm_f.unsqueeze(-1)

        mu_w_all = torch.cat([bridge_out.per_view.mu_world, ord_lift.mu_world], dim=2)
        cov_l_all = torch.cat([bridge_out.per_view.cov_loc_world, ord_lift.cov_loc_world], dim=2)
        cov_s_all = torch.cat([bridge_out.per_view.cov_spatial_world, ord_lift.cov_spatial_world], dim=2)
        mask_w_all = torch.cat([bridge_out.per_view.eff_mask_weights, ord_lift.eff_mask_weights], dim=2)

        # Exact FP64-internal centered SE(3) precision fusion across views for all 31 slots
        pos_clip, cov_clip, cov_sp_clip, pos_causal, cov_causal, cov_sp_causal = self._precision_fuse_per_slot(
            mu_world=mu_w_all,
            cov_loc_world=cov_l_all,
            cov_sp_world=cov_s_all,
            weights=visibility_all,
            streaming_causal=streaming_causal,
        )
        # Slot 1 (index 0 of 31 entities) uses QMGToSE3SlotBridge's exact topk_mahal + world Cauchy IRLS consensus
        # for the window-end belief `pos_clip` (while `pos_causal[:, t]` stays strictly prefix-causal over 0..t)!
        if mq > 0:
            pos_clip = torch.cat([bridge_out.pos_3d.unsqueeze(1), pos_clip[:, 1:, :]], dim=1)
            cov_clip = torch.cat([bridge_out.cov_3x3.unsqueeze(1), cov_clip[:, 1:, :, :]], dim=1)
            cov_sp_clip = torch.cat([bridge_out.cov_spatial_3x3.unsqueeze(1), cov_sp_clip[:, 1:, :, :]], dim=1)

        # Advance optional previous dynamic entity state and softly fuse when provided
        if prev_entity_state is not None and timestamps is not None and prev_state is not None and prev_state.last_timestamp is not None:
            dt_step = (cur_last_ts - prev_state.last_timestamp.float()).clamp(min=0.0) if cur_last_ts is not None else torch.zeros((bsz,), device=device)
            adv_prev = prev_entity_state.advance_dynamic(dt_step)
            lam_prev, _ = sym3_inv_and_logdet(adv_prev.cov_3x3, eps=1e-4)
            lam_now, _ = sym3_inv_and_logdet(cov_clip, eps=1e-4)
            lam_tot = 0.5 * ((lam_prev + lam_now) + (lam_prev + lam_now).transpose(-1, -2))
            cov_merged, _ = sym3_inv_and_logdet(lam_tot, eps=1e-5)
            pos_merged = adv_prev.pos_3d + torch.einsum(
                "bkij,bkjm,bkm->bki", cov_merged, lam_now, pos_clip - adv_prev.pos_3d
            )
            vel_est = (pos_merged - adv_prev.pos_3d) / dt_step.clamp(min=0.1)[:, None, None]
            pos_clip = pos_merged
            cov_clip = cov_merged
        else:
            vel_est = torch.zeros_like(pos_clip)

        # 4. Exact SE(3) transport into optional calibrated robot-base frame (`R x + t`, `R Sigma R^T`)
        base_valid = (
            base_transform_valid.to(device=device).bool()
            if (world_to_base_T is not None and base_transform_valid is not None)
            else torch.zeros((bsz,), dtype=torch.bool, device=device)
        )
        if world_to_base_T is not None and bool(base_valid.any().item()):
            Tb = world_to_base_T.float()
            Rb = Tb[:, :3, :3]
            tb = Tb[:, :3, 3]
            pos_b, cov_b = transform_se3_points_and_cov(pos_clip, cov_clip, Rb, tb)
            _, cov_sp_b = transform_se3_points_and_cov(pos_clip, cov_sp_clip, Rb, tb)
            bv = base_valid
            pos_clip = torch.where(bv[:, None, None], pos_b, pos_clip)
            cov_clip = torch.where(bv[:, None, None, None], cov_b, cov_clip)
            cov_sp_clip = torch.where(bv[:, None, None, None], cov_sp_b, cov_sp_clip)

            pos_cb, cov_cb = transform_se3_points_and_cov(pos_causal, cov_causal, Rb, tb)
            _, cov_sp_cb = transform_se3_points_and_cov(pos_causal, cov_sp_causal, Rb, tb)
            pos_causal = torch.where(bv[:, None, None, None], pos_cb, pos_causal)
            cov_causal = torch.where(bv[:, None, None, None, None], cov_cb, cov_causal)
            cov_sp_causal = torch.where(bv[:, None, None, None, None], cov_sp_cb, cov_sp_causal)

        extent_clip = smooth_spd3_principal_extents(cov_sp_clip, eps=1e-5)
        extent_causal = smooth_spd3_principal_extents(cov_sp_causal, eps=1e-5)
        cov_diag_clip = torch.diagonal(cov_clip, dim1=-2, dim2=-1).clamp(min=1e-5)

        # 5. Sample Qwen visual semantic descriptors + encode strictly SE(3)-invariant entity slot tokens!
        #    Express positions in declared View-0 camera frame (or robot-base frame if transformed) so
        #    arbitrary rigid world gauge transforms `(R_G, t_G)` leave `slot_tokens` invariant to <1e-5!
        sem_per_view = self._sample_semantic_descriptors(vis_semantic_2d, boxes_all, q_view)  # [B, N, 31, D]
        vw_sum = (visibility_all + 1e-4) * vm_f.unsqueeze(-1)
        sem_clip = (vw_sum.unsqueeze(-1) * sem_per_view).sum(dim=1) / vw_sum.sum(dim=1).unsqueeze(-1).clamp(min=1e-6)
        sem_causal = torch.cumsum(vw_sum.unsqueeze(-1) * sem_per_view, dim=1) / torch.cumsum(vw_sum, dim=1).clamp(min=1e-6).unsqueeze(-1)

        # Project centroids into View-0 camera frame when in world frame -> exact SE(3) invariance!
        R0 = R_w2c[:, 0]
        t0 = t_w2c[:, 0]
        pos_ref0_clip = torch.einsum("bij,bkj->bki", R0, pos_clip) + t0[:, None, :]
        pos_ref0_clip = torch.where(base_valid[:, None, None], pos_clip, pos_ref0_clip)
        pos_ref0_causal = torch.einsum("bij,bnkj->bnki", R0, pos_causal) + t0[:, None, None, :]
        pos_ref0_causal = torch.where(base_valid[:, None, None, None], pos_causal, pos_ref0_causal)

        # 5b. Differentiably pool 4D rigidity (`p_stat`) and ego-decoupled 3D flow (`delta_p_obj`)
        #     through `boxes_all` + `mask_w_all` (ZERO `.detach()`, live gradients into `p_stat` & `delta_p_obj`!)
        m_sz = mask_w_all.shape[-1]
        grid_4d = build_differentiable_box_grid(boxes_all, mask_size=m_sz).reshape(
            bsz * n_views, self.num_entities * m_sz, m_sz, 2
        )
        pstat_ch = geo_out.depth_out.p_stat.float().reshape(bsz * n_views, 1, h2, w2)
        flow_ch = (
            geo_out.depth_out.delta_p_obj.float()
            .reshape(bsz * n_views, h2, w2, self.n_horiz * 3)
            .permute(0, 3, 1, 2)
        )
        dyn_map = torch.cat([pstat_ch, flow_ch], dim=1)  # [B*N, 1 + 3*H, H2, W2]
        sampled_dyn = F.grid_sample(dyn_map, grid_4d, mode="bilinear", padding_mode="border", align_corners=False)
        sampled_dyn = (
            sampled_dyn.reshape(bsz, n_views, 1 + self.n_horiz * 3, self.num_entities, m_sz, m_sz)
            .permute(0, 1, 3, 2, 4, 5)
            .contiguous()
        )
        s_pstat = sampled_dyn[:, :, :, 0:1].clamp(min=0.0, max=1.0)
        s_flow = sampled_dyn[:, :, :, 1:].reshape(bsz, n_views, self.num_entities, self.n_horiz, 3, m_sz, m_sz)

        w_m = mask_w_all.float().clamp(min=1e-6).unsqueeze(3)  # [B, N, E, 1, M, M]
        w_m_norm = w_m / w_m.sum(dim=(-2, -1), keepdim=True).clamp(min=1e-6)
        pstat_view = (w_m_norm * s_pstat).sum(dim=(-2, -1)).squeeze(-1)  # [B, N, E]
        w_m_flow = w_m_norm.unsqueeze(3)  # [B, N, E, 1, 1, M, M]
        disp4d_view = (w_m_flow * s_flow).sum(dim=(-2, -1))  # [B, N, E, H, 3]
        res_flow = s_flow - disp4d_view[..., None, None]
        res_rot_view = torch.sqrt(
            (w_m_flow * (res_flow * res_flow)).sum(dim=(-3, -2, -1)).clamp(min=1e-6)
        )  # [B, N, E, H]

        vw_4d = (visibility_all + 1e-4) * vm_f.unsqueeze(-1)
        cum_vw_4d = torch.cumsum(vw_4d, dim=1).clamp_min(1e-6)
        pstat_causal = torch.cumsum(vw_4d * pstat_view, dim=1) / cum_vw_4d
        disp4d_causal = torch.cumsum(vw_4d[:, :, :, None, None] * disp4d_view, dim=1) / cum_vw_4d[:, :, :, None, None]
        res_rot_causal = torch.cumsum(vw_4d.unsqueeze(-1) * res_rot_view, dim=1) / cum_vw_4d.unsqueeze(-1)

        if streaming_causal:
            pstat_clip = pstat_causal[:, -1]
            world_disp_4d = disp4d_causal[:, -1]
            res_rot_flow = res_rot_causal[:, -1]
        else:
            vw_4d_norm = vw_4d / vw_4d.sum(dim=1, keepdim=True).clamp_min(1e-6)
            pstat_clip = (vw_4d_norm * pstat_view).sum(dim=1)
            world_disp_4d = (vw_4d_norm[:, :, :, None, None] * disp4d_view).sum(dim=1)
            res_rot_flow = (vw_4d_norm.unsqueeze(-1) * res_rot_view).sum(dim=1)

        if world_to_base_T is not None and bool(base_valid.any().item()):
            Rb_4d = world_to_base_T.float()[:, :3, :3]
            disp_b = torch.einsum("bij,bkhj->bkhi", Rb_4d, world_disp_4d)
            world_disp_4d = torch.where(base_valid[:, None, None, None], disp_b, world_disp_4d)
            disp_cb = torch.einsum("bij,bnkhj->bnkhi", Rb_4d, disp4d_causal)
            disp4d_causal = torch.where(base_valid[:, None, None, None, None], disp_cb, disp4d_causal)

        # SE(3)-invariant 4D motion magnitude + residual rotation flow (live gradients to BOTH p_stat & delta_p_obj!)
        flow_cue_clip = torch.sqrt((world_disp_4d * world_disp_4d).sum(dim=-1) + 1e-6) + res_rot_flow
        flow_cue_causal = torch.sqrt((disp4d_causal * disp4d_causal).sum(dim=-1) + 1e-6) + res_rot_causal

        vis_mean_clip = visibility_all.sum(dim=1) / vm_f.sum(dim=1, keepdim=True).clamp(min=1.0)
        vis_mean_causal = torch.cumsum(visibility_all, dim=1) / torch.cumsum(vm_f, dim=1).clamp(min=1.0).unsqueeze(-1)

        cov_inv_clip = cov3_se3_invariants(cov_clip, eps=1e-5)
        cov_inv_causal = cov3_se3_invariants(cov_causal, eps=1e-5)

        geo_inv_clip = torch.cat(
            [
                pos_ref0_clip.clamp(-20.0, 20.0) / 5.0,
                cov_inv_clip,
                cov3_se3_invariants(cov_sp_clip, eps=1e-5),
                extent_clip.clamp(0.0, 10.0) / 2.0,
                vis_mean_clip.unsqueeze(-1),
                pstat_clip.unsqueeze(-1),
                flow_cue_clip.clamp(0.0, 10.0),
            ],
            dim=-1,
        )
        ent_slots_clip = self.entity_out_norm(sem_clip + self.entity_geo_enc(geo_inv_clip))
        if mq > 0:
            ent_slots_clip = torch.cat(
                [self.entity_out_norm(sem_clip[:, 0:1, :] + bridge_out.slot_token.unsqueeze(1)), ent_slots_clip[:, 1:, :]],
                dim=1,
            )

        geo_inv_causal = torch.cat(
            [
                pos_ref0_causal.clamp(-20.0, 20.0) / 5.0,
                cov_inv_causal,
                cov3_se3_invariants(cov_sp_causal, eps=1e-5),
                extent_causal.clamp(0.0, 10.0) / 2.0,
                vis_mean_causal.unsqueeze(-1),
                pstat_causal.unsqueeze(-1),
                flow_cue_causal.clamp(0.0, 10.0),
            ],
            dim=-1,
        )
        ent_slots_per_view = self.entity_out_norm(sem_causal + self.entity_geo_enc(geo_inv_causal))

        # 6. Camera / scene summary slot (slot 0)
        s_cam_log = torch.log(geo_out.s_cam.float().clamp(min=1e-4))
        s_cam_v = s_cam_log.unsqueeze(-1) if s_cam_log.ndim == 2 else s_cam_log[:, None, None].expand(bsz, n_views, 1)
        s_anc_log = torch.log(geo_out.s_anchor.float().clamp(min=1e-4))
        s_anc_v = s_anc_log.unsqueeze(-1) if s_anc_log.ndim == 2 else s_anc_log[:, None, None].expand(bsz, n_views, 1)
        s_unc_v = (
            geo_out.scale_uncertainty.float().unsqueeze(-1)
            if geo_out.scale_uncertainty.ndim == 2
            else geo_out.scale_uncertainty.float()[:, None, None].expand(bsz, n_views, 1)
        )
        cam_feat_v = torch.cat(
            [
                geo_out.pose_out.rot_6d.float(),
                geo_out.pose_out.trans_canon.float(),
                geo_out.pose_out.gravity.float(),
                geo_out.pose_out.log_fx_w.float().unsqueeze(-1),
                geo_out.pose_out.log_fy_h.float().unsqueeze(-1),
                s_cam_v,
                s_anc_v,
                s_unc_v,
                base_valid.float()[:, None, None].expand(bsz, n_views, 1),
            ],
            dim=-1,
        ) * vm_f.unsqueeze(-1)
        cum_vm = torch.cumsum(vm_f, dim=1).clamp_min(1.0).unsqueeze(-1)
        cam_causal_mean = torch.cumsum(cam_feat_v, dim=1) / cum_vm
        cam_slot_per_view = self.cam_out_norm(self.cam_slot_enc(cam_causal_mean))
        if streaming_causal:
            cam_slot_clip = cam_slot_per_view[:, -1]
        else:
            cam_slot_clip = self.cam_out_norm(
                self.cam_slot_enc(cam_feat_v.sum(dim=1) / vm_f.sum(dim=1, keepdim=True).clamp_min(1.0))
            )

        # 6b. Optional Spatial-V2 v1.1 QueryConditionedSE3RelationalSlots (+4 tokens: 32 -> 36 slots!)
        rel_tokens_out: Optional[torch.Tensor] = None
        rel_alpha_out: Optional[torch.Tensor] = None
        rel_beta_out: Optional[torch.Tensor] = None
        rel_cos_out: Optional[torch.Tensor] = None
        rel_sin_out: Optional[torch.Tensor] = None
        if self.relational_slots is not None:
            # FP64 camera centers and forward axes in canonical +Z-up world (or robot-base if transformed)
            R_c2w_d = R_w2c.to(torch.float64).transpose(-1, -2)
            cam_pos_d = -torch.einsum("bnij,bnj->bni", R_c2w_d, t_w2c.to(torch.float64))
            cam_fwd_d = R_c2w_d[..., :, 2]  # OpenCV camera +Z axis in world frame
            if world_to_base_T is not None and bool(base_valid.any().item()):
                Tb_d = world_to_base_T.to(torch.float64)
                Rb_d, tb_d = Tb_d[:, :3, :3], Tb_d[:, :3, 3]
                cam_pos_b = torch.einsum("bij,bnj->bni", Rb_d, cam_pos_d) + tb_d[:, None, :]
                cam_fwd_b = torch.einsum("bij,bnj->bni", Rb_d, cam_fwd_d)
                cam_pos_d = torch.where(base_valid[:, None, None], cam_pos_b, cam_pos_d)
                cam_fwd_d = torch.where(base_valid[:, None, None], cam_fwd_b, cam_fwd_d)
            cam_pos_f = cam_pos_d.to(torch.float32)
            cam_fwd_xy_f = cam_fwd_d[..., :2].to(torch.float32)

            # Strictly SE(3)-invariant normalized time & camera metadata
            if timestamps is not None:
                ts_raw = timestamps.float()
                ts_min = torch.where(vm, ts_raw, torch.full_like(ts_raw, 1e9)).min(dim=1, keepdim=True).values
                ts_max = torch.where(vm, ts_raw, torch.full_like(ts_raw, -1e9)).max(dim=1, keepdim=True).values
                f_norm = ((ts_raw - ts_min) / (ts_max - ts_min).clamp(min=1e-4)).clamp(0.0, 1.0)
            else:
                f_norm = torch.linspace(0.0, 1.0, n_views, device=device, dtype=torch.float32).unsqueeze(0).expand(bsz, -1)

            # Entity temporal/vis/rigidity invariants [B, E, 5] (clip + strictly causal per-view!)
            vw_rel = (visibility_all + 1e-4) * vm_f.unsqueeze(-1)
            vw_rel_norm = vw_rel / vw_rel.sum(dim=1, keepdim=True).clamp(min=1e-6)
            t_mean_clip = (vw_rel_norm * f_norm.unsqueeze(-1)).sum(dim=1)
            t_var_clip = (vw_rel_norm * (f_norm.unsqueeze(-1) - t_mean_clip.unsqueeze(1)) ** 2).sum(dim=1)
            t_std_clip = torch.sqrt(t_var_clip + 1e-6)
            vis_max_clip = (visibility_all * vm_f.unsqueeze(-1)).max(dim=1).values
            obj_temp_clip = torch.stack(
                [vis_mean_clip, vis_max_clip, t_mean_clip, t_std_clip, pstat_clip], dim=-1
            )  # [B, E, 5]

            cum_vw_rel = torch.cumsum(vw_rel, dim=1).clamp(min=1e-6)
            t_mean_causal = torch.cumsum(vw_rel * f_norm.unsqueeze(-1), dim=1) / cum_vw_rel
            t_sq_causal = torch.cumsum(vw_rel * (f_norm.unsqueeze(-1) ** 2), dim=1) / cum_vw_rel
            t_std_causal = torch.sqrt((t_sq_causal - t_mean_causal ** 2).clamp(min=0.0) + 1e-6)
            vis_max_causal = torch.cummax(visibility_all * vm_f.unsqueeze(-1), dim=1).values
            obj_temp_causal = torch.stack(
                [vis_mean_causal, vis_max_causal, t_mean_causal, t_std_causal, pstat_causal], dim=-1
            )  # [B, N, E, 5]

            # Build ONE batched call [B * (1 + N)] -> slot 0 = clip, slots 1..N = causal prefixes 0..N-1!
            # Guarantees identical single FSDP2 collective call regardless of streaming_causal / view_mask!
            if t_proj_for_rel is None or t_mask_for_rel is None:
                p_tok_rel = torch.zeros((bsz, 1, self.slot_dim), device=device, dtype=torch.float32)
                p_msk_rel = torch.ones((bsz, 1), device=device, dtype=torch.bool)
            else:
                p_tok_rel = t_proj_for_rel
                p_msk_rel = t_mask_for_rel

            n_cat = 1 + n_views
            p_tok_cat = p_tok_rel.unsqueeze(1).expand(bsz, n_cat, -1, -1).reshape(bsz * n_cat, p_tok_rel.shape[1], self.slot_dim)
            p_msk_cat = p_msk_rel.unsqueeze(1).expand(bsz, n_cat, -1).reshape(bsz * n_cat, p_msk_rel.shape[1])

            pos_cat = torch.cat([pos_clip.unsqueeze(1), pos_causal], dim=1).reshape(bsz * n_cat, self.num_entities, 3)
            ext_cat = torch.cat([extent_clip.unsqueeze(1), extent_causal], dim=1).reshape(bsz * n_cat, self.num_entities, 3)
            cov_cat = torch.cat([cov_inv_clip.unsqueeze(1), cov_inv_causal], dim=1).reshape(bsz * n_cat, self.num_entities, 4)
            tmp_cat = torch.cat([obj_temp_clip.unsqueeze(1), obj_temp_causal], dim=1).reshape(bsz * n_cat, self.num_entities, 5)
            sem_cat = torch.cat([sem_clip.unsqueeze(1), sem_causal], dim=1).reshape(bsz * n_cat, self.num_entities, self.slot_dim)
            ov_cat = torch.ones((bsz * n_cat, self.num_entities), dtype=torch.bool, device=device)

            # Strictly lower-triangular camera validity for causal prefixes 0..N-1 (no future view leakage!)
            tril_n = torch.tril(torch.ones((n_views, n_views), dtype=torch.bool, device=device))  # [N, N]
            cam_valid_causal = vm.unsqueeze(1) & tril_n.unsqueeze(0)  # [B, N, N]
            cam_valid_all = torch.cat([vm.unsqueeze(1), cam_valid_causal], dim=1)  # [B, 1+N, N]

            # Build per-prefix SE(3)-invariant camera metadata [is_valid, ord_01, f_norm, start_hint, end_hint]
            cv_f = cam_valid_all.float()
            cum_ord = torch.cumsum(cv_f, dim=-1) - 1.0  # [B, 1+N, N]
            cnt_valid = cv_f.sum(dim=-1, keepdim=True).clamp(min=1.0)
            ord_01 = torch.where(cnt_valid > 1.0, (cum_ord / (cnt_valid - 1.0).clamp(min=1.0)).clamp(0.0, 1.0), torch.zeros_like(cum_ord))
            ord_01 = ord_01 * cv_f
            f_norm_all = f_norm.unsqueeze(1).expand(bsz, n_cat, n_views) * cv_f
            start_hint_all = cv_f * (1.0 - ord_01)
            end_hint_all = cv_f * ord_01
            cam_meta_cat = torch.stack([cv_f, ord_01, f_norm_all, start_hint_all, end_hint_all], dim=-1).reshape(
                bsz * n_cat, n_views, 5
            )
            cam_pos_cat = cam_pos_f.unsqueeze(1).expand(bsz, n_cat, n_views, 3).reshape(bsz * n_cat, n_views, 3)
            cam_fwd_cat = cam_fwd_xy_f.unsqueeze(1).expand(bsz, n_cat, n_views, 2).reshape(bsz * n_cat, n_views, 2)
            cam_valid_cat = cam_valid_all.reshape(bsz * n_cat, n_views)

            rel_res = self.relational_slots(
                prompt_tokens=p_tok_cat,
                prompt_mask=p_msk_cat,
                obj_pos=pos_cat,
                obj_extent=ext_cat,
                obj_cov_inv=cov_cat,
                obj_temp=tmp_cat,
                obj_sem=sem_cat,
                obj_valid=ov_cat,
                cam_pos=cam_pos_cat,
                cam_fwd_xy=cam_fwd_cat,
                cam_meta=cam_meta_cat,
                cam_valid=cam_valid_cat,
            )
            rel_tok_all = rel_res["rel_tokens"].reshape(bsz, n_cat, 4, self.slot_dim)
            rel_tok_pv = rel_tok_all[:, 1:, :, :]  # [B, N, 4, slot_dim] strictly causal!
            clip_idx = n_cat - 1 if streaming_causal else 0
            rel_tokens_out = rel_tok_all[:, clip_idx, :, :]  # [B, 4, slot_dim]
            rel_alpha_out = rel_res["alpha"].reshape(bsz, n_cat, 3, self.num_entities)[:, clip_idx]
            rel_beta_out = rel_res["beta"].reshape(bsz, n_cat, 2, n_views)[:, clip_idx]
            rel_cos_out = rel_res["cos_chiral"].reshape(bsz, n_cat)[:, clip_idx]
            rel_sin_out = rel_res["sin_chiral"].reshape(bsz, n_cat)[:, clip_idx]

            slot_tokens = torch.cat([cam_slot_clip.unsqueeze(1), ent_slots_clip, rel_tokens_out], dim=1)  # [B, 36, D]
            slot_tokens_per_view = torch.cat(
                [cam_slot_per_view.unsqueeze(2), ent_slots_per_view, rel_tok_pv], dim=2
            )  # [B, N, 36, D]
        else:
            slot_tokens = torch.cat([cam_slot_clip.unsqueeze(1), ent_slots_clip], dim=1)
            slot_tokens_per_view = torch.cat([cam_slot_per_view.unsqueeze(2), ent_slots_per_view], dim=2)

        n_out_slots = slot_tokens.shape[1]
        new_conf = torch.sigmoid(self.stream_conf_head(slot_tokens))
        if prev_state is not None:
            alpha = torch.sigmoid(
                self.stream_gate(
                    torch.cat([prev_state.slot_tokens.float(), slot_tokens, prev_state.slot_conf.float(), new_conf], dim=-1)
                )
            )
            slot_tokens = (1.0 - alpha) * prev_state.slot_tokens.float() + alpha * slot_tokens
            p_exp = prev_state.slot_tokens.float().unsqueeze(1).expand_as(slot_tokens_per_view)
            pc_exp = prev_state.slot_conf.float().unsqueeze(1).expand(bsz, n_views, n_out_slots, 1)
            new_conf_pv = torch.sigmoid(self.stream_conf_head(slot_tokens_per_view))
            alpha_pv = torch.sigmoid(self.stream_gate(torch.cat([p_exp, slot_tokens_per_view, pc_exp, new_conf_pv], dim=-1)))
            slot_tokens_per_view = (1.0 - alpha_pv) * p_exp + alpha_pv * slot_tokens_per_view
            merged_conf = (1.0 - alpha.mean(dim=-1, keepdim=True)) * prev_state.slot_conf.float() + alpha.mean(
                dim=-1, keepdim=True
            ) * new_conf
            next_state = GeoSlotStreamState(
                slot_tokens=slot_tokens,
                slot_conf=merged_conf,
                step_count=prev_state.step_count + n_views,
                last_timestamp=cur_last_ts,
            )
        else:
            next_state = GeoSlotStreamState(
                slot_tokens=slot_tokens,
                slot_conf=new_conf,
                step_count=n_views,
                last_timestamp=cur_last_ts,
            )

        ts_entity = (
            cur_last_ts[:, None].expand(bsz, self.num_entities)
            if cur_last_ts is not None
            else torch.zeros((bsz, self.num_entities), device=device, dtype=torch.float32)
        )
        entity_state = StructuredEntityState(
            pos_3d=pos_clip,
            vel_3d=vel_est,
            cov_3x3=cov_clip,
            cov_spatial_3x3=cov_sp_clip,
            semantic_desc=sem_clip,
            conf=vis_mean_clip,
            last_seen_ts=ts_entity,
        )

        return GeoControlSlotsOutput(
            slot_tokens=slot_tokens,
            slot_tokens_per_view=slot_tokens_per_view,
            presence_logits=pres_logits_all,
            presence_prob=pres_prob_all,
            occlusion_prob=occ_prob_all,
            empty_prob=empty_prob_all,
            box_cxcywh=boxes_all,
            masklet_logits=masks_all,
            masklet_weights=mask_w_all,
            center_3d=pos_clip,
            extent_3d=extent_clip,
            cov_3d=cov_diag_clip,
            visibility=visibility_all,
            rigidity_p_stat=pstat_clip,
            world_disp_4d=world_disp_4d,
            residual_rot_flow=res_rot_flow,
            base_transform_valid=base_valid,
            next_state=next_state,
            cov_3x3=cov_clip,
            cov_spatial_3x3=cov_sp_clip,
            qmg_bridge_out=bridge_out,
            entity_state=entity_state,
            rel_tokens=rel_tokens_out,
            rel_alpha=rel_alpha_out,
            rel_beta=rel_beta_out,
            rel_cos_chiral=rel_cos_out,
            rel_sin_chiral=rel_sin_out,
        )



# ===========================================================================
# Stage-3 AuxSlotReadout (BS4 `Arm R2`) + LM-injection slot interventions (G3)
# ===========================================================================

# Task -> (target key `[B, D]` or `[B]`, validity key `[B]` bool) in the training batch.
AUX_SLOT_TARGET_KEYS: Dict[str, Tuple[str, str]] = {
    "chiral": ("aux_chiral_cossin", "aux_chiral_valid"),  # egocentric bearing (cos, sin)
    "yaw": ("aux_yaw_cossin", "aux_yaw_valid"),  # relative camera / object yaw (cos, sin)
    "dist": ("aux_log_dist", "aux_dist_valid"),  # log1p(metric distance in m)
    "size": ("aux_log_size", "aux_size_valid"),  # log1p(principal 3D extent in m)
    "count": ("aux_log1p_count", "aux_count_valid"),  # log1p(3D instance count)
}
AUX_SLOT_TASKS: Tuple[str, ...] = tuple(AUX_SLOT_TARGET_KEYS.keys())
_AUX_SLOT_OUT_DIMS: Dict[str, int] = {"chiral": 2, "yaw": 2, "dist": 1, "size": 1, "count": 1}
# Relational-token routing (QueryConditionedSE3RelationalSlots order: chiral, cam-motion, size/dist, count)
_AUX_SLOT_REL_ROUTE: Tuple[int, ...] = (0, 1, 2, 2, 3)


class AuxSlotReadout(nn.Module):
    """Lightweight auxiliary readout over injected slot tokens (`StructuredSE3ControlSlots` + relational tokens).

    Five learned task queries attention-pool all `K` slot tokens; each pooled vector is concatenated with
    its routed `RelationalSlotToken` (or the slot mean when relational slots are off) and read out by a
    2-layer MLP. Outputs (`float32`): `chiral` / `yaw` unit `(cos, sin)` `[B, 2]`, `dist` / `size` /
    `count` `[B]` log-space scalars. Training-only supervision: targets come from the batch, never from
    runtime inputs, and the readout never feeds the LM.
    """

    def __init__(self, slot_dim: int, hidden: int = 256, num_rel_tokens: int = 0) -> None:
        super().__init__()
        self.slot_dim = int(slot_dim)
        self.hidden = int(hidden)
        self.num_rel_tokens = int(num_rel_tokens)
        n_tasks = len(AUX_SLOT_TASKS)
        self.task_queries = nn.Parameter(torch.randn(n_tasks, self.slot_dim) * 0.02)
        self.in_norm = RMSNorm(self.slot_dim)
        self.k_proj = nn.Linear(self.slot_dim, self.slot_dim, bias=False)
        self.v_proj = nn.Linear(self.slot_dim, self.slot_dim, bias=False)
        self.heads = nn.ModuleDict(
            {
                t: nn.Sequential(
                    nn.Linear(2 * self.slot_dim, self.hidden),
                    nn.GELU(),
                    nn.Linear(self.hidden, _AUX_SLOT_OUT_DIMS[t]),
                )
                for t in AUX_SLOT_TASKS
            }
        )

    def forward(self, slot_tokens: torch.Tensor) -> Dict[str, torch.Tensor]:
        w_dtype = self.k_proj.weight.dtype
        with torch.amp.autocast(device_type=slot_tokens.device.type, enabled=False):
            x = self.in_norm(slot_tokens.to(w_dtype))  # [B, K, S]
            k = self.k_proj(x)
            v = self.v_proj(x)
            q = self.task_queries.to(w_dtype)  # [T, S]
            attn = torch.softmax(torch.einsum("ts,bks->btk", q, k) / math.sqrt(float(self.slot_dim)), dim=-1)
            pooled = torch.einsum("btk,bks->bts", attn, v)  # [B, T, S]
            if self.num_rel_tokens >= 4 and x.shape[1] >= 4:
                rel = x[:, -self.num_rel_tokens :][:, : 4]
                routed = rel[:, list(_AUX_SLOT_REL_ROUTE)]  # [B, T, S]
            else:
                routed = x.mean(dim=1, keepdim=True).expand(-1, len(AUX_SLOT_TASKS), -1)
            feats = torch.cat([pooled, routed], dim=-1)
            out: Dict[str, torch.Tensor] = {}
            for i, t in enumerate(AUX_SLOT_TASKS):
                o = self.heads[t](feats[:, i]).float()
                out[t] = F.normalize(o, dim=-1, eps=1e-6) if _AUX_SLOT_OUT_DIMS[t] == 2 else o.squeeze(-1)
            return out


def compute_aux_slot_readout_loss(
    aux_out: Dict[str, torch.Tensor],
    batch: Optional[Dict[str, object]],
) -> Tuple[torch.Tensor, Dict[str, torch.Tensor]]:
    """Masked aux slot readout loss (cosine for `(cos, sin)`, smooth-L1 for log scalars).

    Gated strictly on target-key presence (never on validity counts) and anchored with `0.0 * sum(outputs)`
    so every FSDP2 rank runs the same collective sequence even when ranks hold zero valid targets.
    """
    anchor = sum(v.float().sum() for v in aux_out.values()) * 0.0
    total = anchor
    metrics: Dict[str, torch.Tensor] = {}
    if batch is None:
        return total, metrics
    for task, (t_key, v_key) in AUX_SLOT_TARGET_KEYS.items():
        if t_key not in batch or v_key not in batch:
            continue
        pred = aux_out[task]
        tgt = torch.as_tensor(batch[t_key], device=pred.device).float()
        valid_f = torch.as_tensor(batch[v_key], device=pred.device).bool().reshape(-1).float()
        if pred.ndim == 2:
            tgt_n = F.normalize(tgt.reshape(pred.shape), dim=-1, eps=1e-6)
            per = 1.0 - (pred * tgt_n).sum(dim=-1)
        else:
            per = F.smooth_l1_loss(pred, tgt.reshape(pred.shape), reduction="none", beta=0.1)
        per = torch.where(valid_f > 0.0, per, torch.zeros_like(per))
        l_task = (per * valid_f).sum() / valid_f.sum().clamp_min(1.0)
        total = total + l_task
        metrics[f"aux_{task}"] = l_task.detach()
        metrics[f"aux_{task}_n"] = valid_f.sum().detach()
    return total, metrics


SLOT_INTERVENTION_MODES: Tuple[str, ...] = ("none", "shuffle", "zero")


def _seeded_derangement(n: int, gen: torch.Generator) -> torch.Tensor:
    """Uniform-ish fixed-point-free permutation: `sigma(i) = P[(P^{-1}(i) + r) % n]`, `r in [1, n-1]`."""
    if n < 2:
        return torch.arange(n, dtype=torch.long)
    perm = torch.randperm(n, generator=gen)
    inv = torch.empty_like(perm)
    inv[perm] = torch.arange(n, dtype=torch.long)
    r = int(torch.randint(1, n, (1,), generator=gen).item())
    return perm[(inv + r) % n]


def slot_shuffle_permutations(num_slots: int, slot_dim: int, seed: int = 0) -> torch.Tensor:
    """Deterministic per-channel-group slot derangements `[G, K]` (`G` = largest of 8/4/2 dividing `slot_dim`).

    `GatedSlotCrossAttention` carries no slot positional code, so permuting WHOLE slot tokens within a
    sample is an exact no-op on the LM. Deranging each channel group across slots independently instead
    rebinds every slot's content to other slots' content (per-channel marginals preserved), which destroys
    slot identity at any batch size, including `B=1`, with batch-composition-independent results.
    """
    groups = next((g for g in (8, 4, 2) if slot_dim % g == 0), 1)
    if groups == 1:
        raise ValueError(f"slot_dim={slot_dim} must be even for slot_intervention_mode='shuffle'")
    gen = torch.Generator(device="cpu").manual_seed(int(seed) + 7919 * int(num_slots))
    perms = [_seeded_derangement(num_slots, gen) for _ in range(groups)]
    if num_slots >= 3:
        for g in range(1, groups):
            tries = 0
            while torch.equal(perms[g], perms[0]) and tries < 16:
                perms[g] = _seeded_derangement(num_slots, gen)
                tries += 1
    return torch.stack(perms, dim=0)


def _shuffle_slot_channels(x: torch.Tensor, perms: torch.Tensor) -> torch.Tensor:
    groups, n_slots = perms.shape
    s_dim = x.shape[-1]
    xs = x.reshape(*x.shape[:-1], groups, s_dim // groups)  # [..., K, G, c]
    idx = perms.to(device=x.device)
    parts = [xs[..., idx[g], g, :] for g in range(groups)]  # each [..., K, c]
    return torch.stack(parts, dim=-2).reshape(x.shape)


def apply_slot_intervention(
    slot_tokens: torch.Tensor,
    mode: str = "none",
    seed: int = 0,
    slot_tokens_per_view: Optional[torch.Tensor] = None,
) -> Tuple[torch.Tensor, Optional[torch.Tensor]]:
    """Apply a G3 slot intervention to the tokens entering LM slot cross-attention.

    - `none`: returns the inputs unchanged (identity objects -> exact `0.0` parity).
    - `zero`: zeroes all injected slot tokens (`kv_norm(0) = 0` -> the slot residual vanishes).
    - `shuffle`: per-channel-group seeded slot derangement (see `slot_shuffle_permutations`).
    """
    if mode == "none":
        return slot_tokens, slot_tokens_per_view
    if mode == "zero":
        return torch.zeros_like(slot_tokens), (
            torch.zeros_like(slot_tokens_per_view) if slot_tokens_per_view is not None else None
        )
    if mode == "shuffle":
        perms = slot_shuffle_permutations(int(slot_tokens.shape[-2]), int(slot_tokens.shape[-1]), seed=seed)
        pv: Optional[torch.Tensor] = None
        if slot_tokens_per_view is not None:
            pv_perms = slot_shuffle_permutations(
                int(slot_tokens_per_view.shape[-2]), int(slot_tokens_per_view.shape[-1]), seed=seed
            )
            pv = _shuffle_slot_channels(slot_tokens_per_view, pv_perms)
        return _shuffle_slot_channels(slot_tokens, perms), pv
    raise ValueError(f"Unsupported slot_intervention_mode={mode!r}; expected one of {SLOT_INTERVENTION_MODES}")
