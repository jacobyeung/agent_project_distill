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

from dataclasses import dataclass
from typing import Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

from .config import GeoControlSlotsConfig
from .epi_adapter import RMSNorm
from .native_depth import NativeGeometryOutput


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

    def __init__(self, lm_hidden_size: int, slot_dim: int, num_heads: int = 8) -> None:
        super().__init__()
        self.lm_hidden_size = int(lm_hidden_size)
        self.slot_dim = int(slot_dim)
        self.num_heads = int(num_heads)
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

        # Single zero-init residual gate (no weight decay)
        self.slot_gate = nn.Parameter(torch.zeros(1))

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
