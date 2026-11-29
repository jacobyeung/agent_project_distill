#!/usr/bin/env python3
"""End-to-end differentiable FP32/FP64 Geometry-to-Robot-Base SE(3) Aligner for Stage-4 LIBERO VLA.

Remediates P0 #5 & P1 (FSDP2 FP32 protection for CanonicalContactHead + aligner) cleanly
inside `work_vla_libero_s2/` with ZERO edits to `spatial_v2/` and ZERO simulator extrinsics at inference:

  - When `world_to_base_T is None` (pose-free deployment), `StructuredSE3ControlSlots` emits entity
    slot centers `slot_pos_geo` in the model's geometry frame rather than the robot base frame.
  - `LearnedGeoToBaseSE3Aligner` predicts an exact rigid transform `(R, t) in SE(3)` (`R` via FP64
    Gram-Schmidt 6D rotation, `det(R) = +1`, `R^T R = I`) from the inference-available dual-view
    visual/slot summary + robot proprioception (`eef_pos_base`, orientation, fingers) and transforms
    `slot_pos_geo -> slot_pos_base_hat = R @ slot_pos_geo + t` BEFORE `CanonicalContactHead`
    computes `r_target_hat = p_target_base_hat - eef_pos_base`.
  - `LiberoSpatialV2PolicyModel` wraps `SpatialV2Stage2Model` + `LearnedGeoToBaseSE3Aligner` with a
    fail-closed pre-hook on `CanonicalContactHead` so raw geometry-frame coordinates can NEVER be
    silently subtracted from robot-base EEF proprioception, and explicitly asserts/logs
    `geo_to_base_mode="learned_se3"` vs `"calibrated_T"`.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F
from safetensors.torch import load_file as load_safetensors_file
from safetensors.torch import save_file as save_safetensors_file

from spatial_v2.stage2_model import SpatialV2Stage2Model

GEO_TO_BASE_WEIGHTS_FILE = "geo_to_base_aligner.safetensors"
GEO_TO_BASE_CONFIG_FILE = "geo_to_base_config.json"


def _sha256_file(path: Path, chunk_bytes: int = 16 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            buf = f.read(chunk_bytes)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def rotation_6d_to_so3_fp64(r6: torch.Tensor) -> torch.Tensor:
    """Differentiable FP64 Gram-Schmidt 6D rotation `[..., 6] -> SO(3) [..., 3, 3]`.

    Guarantees `R^T R = I_3` and `det(R) = +1` to machine precision without `.detach()`.
    """
    rf = r6.to(torch.float64)
    a1, a2 = rf[..., :3], rf[..., 3:6]
    e_x = torch.tensor([1.0, 0.0, 0.0], device=rf.device, dtype=torch.float64).expand_as(a1)
    e_y = torch.tensor([0.0, 1.0, 0.0], device=rf.device, dtype=torch.float64).expand_as(a1)
    e_z = torch.tensor([0.0, 0.0, 1.0], device=rf.device, dtype=torch.float64).expand_as(a1)

    a1_norm = torch.sqrt((a1 * a1).sum(dim=-1, keepdim=True) + 1e-18)
    a1_safe = torch.where(a1_norm < 1e-8, e_x, a1)
    b1 = a1_safe / torch.sqrt((a1_safe * a1_safe).sum(dim=-1, keepdim=True) + 1e-18)

    orth = a2 - (b1 * a2).sum(dim=-1, keepdim=True) * b1
    orth_norm = torch.sqrt((orth * orth).sum(dim=-1, keepdim=True) + 1e-18)
    alt_basis = torch.where(b1[..., 1:2].abs() < 0.9, e_y, e_z)
    alt_orth = alt_basis - (b1 * alt_basis).sum(dim=-1, keepdim=True) * b1
    orth_safe = torch.where(orth_norm < 1e-8, alt_orth, orth)
    b2 = orth_safe / torch.sqrt((orth_safe * orth_safe).sum(dim=-1, keepdim=True) + 1e-18)

    b3 = torch.cross(b1, b2, dim=-1)
    return torch.stack([b1, b2, b3], dim=-1)


@dataclass
class GeoToBaseAlignOutput:
    """Predicted SE(3) rigid alignment from model geometry frame -> robot-base frame."""

    slot_pos_base_hat: torch.Tensor  # [B, E, 3] float32
    R: torch.Tensor                  # [B, 3, 3] float32 in SO(3)
    t: torch.Tensor                  # [B, 3] float32 translation in robot-base meters
    ortho_err: float
    det_min: float


def _register_geo_to_base_pytree() -> None:
    """Register `GeoToBaseAlignOutput` with PyTorch PyTree so FSDP2 attaches pre-backward unshard hooks."""
    from torch.utils._pytree import SUPPORTED_NODES, register_pytree_node

    if GeoToBaseAlignOutput not in SUPPORTED_NODES:
        register_pytree_node(
            GeoToBaseAlignOutput,
            lambda o: ([o.slot_pos_base_hat, o.R, o.t], (o.ortho_err, o.det_min)),
            lambda leaves, aux: GeoToBaseAlignOutput(
                slot_pos_base_hat=leaves[0],
                R=leaves[1],
                t=leaves[2],
                ortho_err=aux[0],
                det_min=aux[1],
            ),
        )


_register_geo_to_base_pytree()


class LearnedGeoToBaseSE3Aligner(nn.Module):
    """Lightweight FP32/FP64 end-to-end differentiable SE(3) aligner (`geo -> robot_base`).

    Uses ONLY inference-available dual-view visual/slot summary + robot proprioception
    (`eef_pos_base`, orientation, gripper state) — ZERO simulator extrinsics!
    """

    def __init__(
        self,
        slot_dim: int,
        d_model: int,
        proprio_dim: int = 8,
        hidden_dim: int = 128,
    ) -> None:
        super().__init__()
        self.slot_dim = int(slot_dim)
        self.d_model = int(d_model)
        self.proprio_dim = int(proprio_dim)
        self.hidden_dim = int(hidden_dim)

        self.slot_norm = nn.LayerNorm(self.slot_dim)
        self.slot_proj = nn.Linear(self.slot_dim, self.hidden_dim)

        self.mem_norm = nn.LayerNorm(self.d_model)
        self.mem_proj = nn.Linear(self.d_model, self.hidden_dim)

        self.proprio_proj = nn.Sequential(
            nn.Linear(self.proprio_dim, self.hidden_dim),
            nn.SiLU(),
            nn.Linear(self.hidden_dim, self.hidden_dim),
        )

        # Features: [slot_pool (H), mem_pool (H), proprio_feat (H), slot_pos_mean (3), slot_pos_std (3), eef_pos_base (3)]
        fused_dim = 3 * self.hidden_dim + 9
        self.se3_mlp = nn.Sequential(
            nn.LayerNorm(fused_dim),
            nn.Linear(fused_dim, self.hidden_dim),
            nn.SiLU(),
            nn.Linear(self.hidden_dim, self.hidden_dim),
            nn.SiLU(),
            nn.Linear(self.hidden_dim, 9),  # [r6_delta (6), t_base (3)]
        )
        # Identity-centered small init so step-0 rotation starts near I_3 while giving live gradients immediately
        nn.init.normal_(self.se3_mlp[-1].weight, mean=0.0, std=1e-3)
        nn.init.zeros_(self.se3_mlp[-1].bias)

        # Enforce strict FP32 storage
        self.float()

    def export_config(self) -> Dict[str, Any]:
        return {
            "slot_dim": self.slot_dim,
            "d_model": self.d_model,
            "proprio_dim": self.proprio_dim,
            "hidden_dim": self.hidden_dim,
        }

    def verify_fp32(self) -> int:
        bad: List[str] = []
        cnt = 0
        for name, p in self.named_parameters():
            cnt += 1
            if p.dtype != torch.float32:
                bad.append(f"{name}={p.dtype}")
        if bad:
            raise RuntimeError(
                f"LearnedGeoToBaseSE3Aligner FP32 invariant violated on {len(bad)} params: {bad[:6]}"
            )
        return cnt

    def _prepare_proprio(
        self,
        proprio: Optional[torch.Tensor],
        bsz: int,
        device: torch.device,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        if proprio is None:
            pf = torch.zeros((bsz, self.proprio_dim), device=device, dtype=torch.float32)
        else:
            pf = proprio.to(device=device, dtype=torch.float32)
            if pf.shape[-1] < self.proprio_dim:
                pf = F.pad(pf, (0, self.proprio_dim - pf.shape[-1]))
            elif pf.shape[-1] > self.proprio_dim:
                pf = pf[:, : self.proprio_dim]
        eef_pos_base = pf[:, :3]
        return pf, eef_pos_base

    def forward(
        self,
        slot_pos_geo: torch.Tensor,              # [B, E, 3]
        slot_tokens: torch.Tensor,               # [B, E, slot_dim]
        slot_conf: torch.Tensor,                 # [B, E]
        memory: torch.Tensor,                    # [B, L_mem, d_model]
        proprio: Optional[torch.Tensor] = None,  # [B, proprio_dim]
        memory_mask: Optional[torch.Tensor] = None,  # [B, L_mem] bool
    ) -> GeoToBaseAlignOutput:
        bsz = int(slot_pos_geo.shape[0])
        device = slot_pos_geo.device

        # Execute ALL aligner ops in strict FP32/FP64 even inside outer CUDA BF16 autocast!
        with torch.amp.autocast(device_type=device.type, enabled=False):
            pos_f = slot_pos_geo.to(dtype=torch.float32)
            tok_f = slot_tokens.to(dtype=torch.float32)
            conf_f = slot_conf.to(dtype=torch.float32).clamp(min=1e-4, max=1.0)
            mem_f = memory.to(dtype=torch.float32)

            w_slot = conf_f / conf_f.sum(dim=-1, keepdim=True).clamp(min=1e-6)  # [B, E]
            slot_h = self.slot_proj(self.slot_norm(tok_f))                      # [B, E, H]
            slot_pool = (w_slot.unsqueeze(-1) * slot_h).sum(dim=1)              # [B, H]

            slot_pos_mean = (w_slot.unsqueeze(-1) * pos_f).sum(dim=1)           # [B, 3]
            pos_centered = pos_f - slot_pos_mean.unsqueeze(1)
            slot_pos_std = torch.sqrt((w_slot.unsqueeze(-1) * (pos_centered * pos_centered)).sum(dim=1) + 1e-6)

            if memory_mask is not None:
                m_w = memory_mask.to(device=device, dtype=torch.float32).unsqueeze(-1)
                mem_mean = (mem_f * m_w).sum(dim=1) / m_w.sum(dim=1).clamp(min=1.0)
            else:
                mem_mean = mem_f.mean(dim=1)
            mem_pool = self.mem_proj(self.mem_norm(mem_mean))                   # [B, H]

            prop_f, eef_pos_base = self._prepare_proprio(proprio, bsz=bsz, device=device)
            prop_pool = self.proprio_proj(prop_f)                               # [B, H]

            fused = torch.cat(
                [slot_pool, mem_pool, prop_pool, slot_pos_mean, slot_pos_std, eef_pos_base],
                dim=-1,
            )
            raw_se3 = self.se3_mlp(fused)                                       # [B, 9]

            r6_id = torch.tensor(
                [1.0, 0.0, 0.0, 0.0, 1.0, 0.0],
                device=device,
                dtype=torch.float64,
            ).unsqueeze(0).expand(bsz, -1)
            r6 = r6_id + raw_se3[:, :6].to(torch.float64)
            R_f64 = rotation_6d_to_so3_fp64(r6)                                 # [B, 3, 3] float64
            t_f64 = raw_se3[:, 6:9].to(torch.float64)                           # [B, 3] float64

            pos_f64 = slot_pos_geo.to(torch.float64)
            pos_base_f64 = torch.einsum("bij,bej->bei", R_f64, pos_f64) + t_f64.unsqueeze(1)

            with torch.no_grad():
                eye = torch.eye(3, device=device, dtype=torch.float64).unsqueeze(0)
                ortho_err = float((torch.matmul(R_f64.transpose(-1, -2), R_f64) - eye).abs().max().item())
                det_min = float(torch.linalg.det(R_f64).min().item())

        return GeoToBaseAlignOutput(
            slot_pos_base_hat=pos_base_f64.to(torch.float32),
            R=R_f64.to(torch.float32),
            t=t_f64.to(torch.float32),
            ortho_err=ortho_err,
            det_min=det_min,
        )


def _gather_module_state_dict_cpu(
    module: nn.Module,
    *,
    is_dist: bool = False,
    sharding: str = "none",
) -> Dict[str, torch.Tensor]:
    if is_dist and sharding == "fsdp2":
        from torch.distributed.checkpoint.state_dict import StateDictOptions, get_model_state_dict

        raw_sd = get_model_state_dict(
            module,
            options=StateDictOptions(full_state_dict=True, cpu_offload=True),
        )
    else:
        raw_sd = module.state_dict()
    out: Dict[str, torch.Tensor] = {}
    for k, v in raw_sd.items():
        t = v.full_tensor() if hasattr(v, "full_tensor") else v
        out[k] = t.detach().cpu().contiguous()
    return out


def export_geo_to_base_artifacts(
    bundle_dir: str | Path,
    aligner: Optional[LearnedGeoToBaseSE3Aligner],
    *,
    is_dist: bool = False,
    sharding: str = "none",
    rank: int = 0,
) -> Optional[Dict[str, Any]]:
    """Serialize `LearnedGeoToBaseSE3Aligner` in strict FP32 alongside the consolidated Spatial-V2 bundle.

    Must be called on ALL ranks under FSDP2 so state-dict gathering never deadlocks.
    """
    if aligner is None:
        return None
    full_sd = _gather_module_state_dict_cpu(aligner, is_dist=is_dist, sharding=sharding)
    if is_dist and rank != 0:
        return {"rank": rank, "exported_by_rank0": True}

    for k, t in full_sd.items():
        if t.dtype != torch.float32:
            raise RuntimeError(
                f"Refusing to export non-FP32 LearnedGeoToBaseSE3Aligner tensor {k!r} ({t.dtype})"
            )

    out_dir = Path(bundle_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    weights_path = out_dir / GEO_TO_BASE_WEIGHTS_FILE
    tmp_path = out_dir / f"{GEO_TO_BASE_WEIGHTS_FILE}.tmp"
    save_safetensors_file(full_sd, str(tmp_path))
    os.replace(tmp_path, weights_path)
    sha256 = _sha256_file(weights_path)

    cfg_payload: Dict[str, Any] = {
        "format": "learned_geo_to_base_se3_v1",
        "geo_to_base_mode": "learned_se3",
        "weights_file": GEO_TO_BASE_WEIGHTS_FILE,
        "weights_sha256": sha256,
        "config": aligner.export_config(),
        "fp32_tensors": {k: str(v.dtype) for k, v in sorted(full_sd.items())},
        "total_params": int(sum(v.numel() for v in full_sd.values())),
    }
    (out_dir / GEO_TO_BASE_CONFIG_FILE).write_text(
        json.dumps(cfg_payload, indent=2) + "\n", encoding="utf-8"
    )
    return cfg_payload


def load_geo_to_base_artifacts(
    bundle_dir: str | Path,
    *,
    device: str | torch.device = "cpu",
    verify_sha256: bool = True,
) -> Tuple[Optional[LearnedGeoToBaseSE3Aligner], Optional[Dict[str, Any]]]:
    """Cold-load `LearnedGeoToBaseSE3Aligner` in strict FP32 with SHA256 verification."""
    bdir = Path(bundle_dir)
    cfg_path = bdir / GEO_TO_BASE_CONFIG_FILE
    if not cfg_path.is_file():
        return None, None
    meta = json.loads(cfg_path.read_text(encoding="utf-8"))
    weights_path = bdir / str(meta.get("weights_file", GEO_TO_BASE_WEIGHTS_FILE))
    if not weights_path.is_file():
        raise FileNotFoundError(
            f"Found {cfg_path} but missing aligner weights at {weights_path}"
        )
    if verify_sha256:
        actual_sha = _sha256_file(weights_path)
        expected_sha = str(meta["weights_sha256"])
        if actual_sha != expected_sha:
            raise RuntimeError(
                f"LearnedGeoToBaseSE3Aligner SHA256 mismatch for {weights_path}: "
                f"expected {expected_sha}, got {actual_sha}"
            )
    sd = load_safetensors_file(str(weights_path), device="cpu")
    for k, v in sd.items():
        if v.dtype != torch.float32:
            raise RuntimeError(
                f"Reloaded LearnedGeoToBaseSE3Aligner tensor {k!r} has non-FP32 dtype {v.dtype}"
            )
    aligner = LearnedGeoToBaseSE3Aligner(**meta["config"])
    aligner.load_state_dict(sd, strict=True)
    aligner = aligner.to(device=device, dtype=torch.float32)
    aligner.verify_fp32()
    return aligner, meta


def verify_fsdp2_fp32_policy(module: nn.Module, name: str) -> Dict[str, str]:
    """Assert an FSDP2-sharded module uses strict FP32 `param_dtype` and `reduce_dtype`."""
    from torch.distributed.fsdp import fully_shard

    state = fully_shard.state(module)
    if state is None:
        raise RuntimeError(f"Expected {name} to be an FSDP2 module, but fully_shard.state(...) returned None.")
    pg = getattr(state, "_fsdp_param_group", None)
    if pg is None:
        raise RuntimeError(f"Expected {name} to own an FSDPParamGroup, got None.")
    mp = pg.mp_policy
    # torch 2.6 canonicalizes reduce_dtype==param_dtype to None (None reduces in param_dtype, i.e. FP32).
    if mp.param_dtype != torch.float32 or mp.reduce_dtype not in (None, torch.float32):
        raise RuntimeError(
            f"FSDP2 FP32 protection violated on {name}: "
            f"param_dtype={mp.param_dtype}, reduce_dtype={mp.reduce_dtype} (expected param float32, reduce float32 or None)"
        )
    return {
        "module": name,
        "param_dtype": str(mp.param_dtype),
        "reduce_dtype": str(mp.reduce_dtype),
    }


class LiberoSpatialV2PolicyModel(nn.Module):
    """LIBERO Stage-4 wrapper binding `SpatialV2Stage2Model` + FP32 `LearnedGeoToBaseSE3Aligner`.

    Guarantees:
      1. Never mutates `spatial_v2/` source files or adds unexpected keys to `s2.state_dict()`.
      2. Fail-closed pre-hook on `s2.qwen_oft_head.canonical_contact` transforms geometry-frame
         `slot_pos_geo -> slot_pos_base_hat` via `LearnedGeoToBaseSE3Aligner` whenever
         `world_to_base_T is None` (or `base_transform_valid` is False), BEFORE `CanonicalContactHead`
         computes `r_target_hat = p_target_base_hat - eef_pos_base`.
      3. Explicitly tracks and exposes `geo_to_base_mode` (`"learned_se3"`, `"calibrated_T"`,
         `"mixed"`, or `"disabled"`).
    """

    def __init__(
        self,
        s2: SpatialV2Stage2Model,
        geo_to_base: Optional[LearnedGeoToBaseSE3Aligner] = None,
    ) -> None:
        super().__init__()
        self.s2 = s2
        self.geo_to_base = geo_to_base
        self._active_frame_ctx: Optional[Dict[str, Any]] = None
        self._canon_hook_handle: Optional[Any] = None
        self.last_align_diag: Dict[str, Any] = {
            "geo_to_base_mode": "disabled" if not s2.canonical_contact_conditioning else "uninitialized",
            "applied_learned_se3": False,
        }
        self.install_canonical_contact_hook()

    def install_canonical_contact_hook(self) -> None:
        """Attach (or refresh) the fail-closed frame-alignment pre-hook on `CanonicalContactHead`."""
        if self._canon_hook_handle is not None:
            self._canon_hook_handle.remove()
            self._canon_hook_handle = None
        if self.s2.qwen_oft_head is not None and self.s2.qwen_oft_head.canonical_contact is not None:
            self._canon_hook_handle = self.s2.qwen_oft_head.canonical_contact.register_forward_pre_hook(
                self._canonical_contact_pre_hook,
                with_kwargs=True,
                prepend=False,
            )

    def _resolve_frame_mode(
        self,
        world_to_base_T: Optional[torch.Tensor],
        base_transform_valid: Optional[torch.Tensor],
    ) -> str:
        if not bool(self.s2.canonical_contact_conditioning):
            return "disabled"
        if world_to_base_T is not None and base_transform_valid is not None:
            bv = base_transform_valid.bool()
            if bool(bv.all().item()):
                return "calibrated_T"
            if bool(bv.any().item()):
                return "mixed"
        if world_to_base_T is not None and base_transform_valid is None:
            # Match native_slots.py:2381-2385 where base_transform_valid=None leaves slots in geo frame!
            return "learned_se3"
        return "learned_se3"

    def _canonical_contact_pre_hook(
        self,
        module: nn.Module,
        args: Tuple[Any, ...],
        kwargs: Dict[str, Any],
    ) -> Tuple[Tuple[Any, ...], Dict[str, Any]]:
        ctx = self._active_frame_ctx
        if ctx is None:
            raise RuntimeError(
                "Fail-closed frame mismatch guard: CanonicalContactHead was called outside "
                "LiberoSpatialV2PolicyModel frame context. Refusing to subtract robot-base EEF proprio "
                "from unverified geometry-frame slot coordinates!"
            )
        mode = str(ctx["mode"])
        if mode == "calibrated_T":
            self.last_align_diag = {
                "geo_to_base_mode": "calibrated_T",
                "applied_learned_se3": False,
                "R": None,
                "t": None,
                "ortho_err": 0.0,
                "det_min": 1.0,
            }
            return args, kwargs

        if self.geo_to_base is None:
            raise RuntimeError(
                f"Fail-closed frame mismatch guard: geo_to_base_mode={mode!r} requires a "
                "LearnedGeoToBaseSE3Aligner, but geo_to_base is None. Refusing to pass raw "
                "geometry-frame slot centers as slot_pos_base!"
            )

        slot_pos_geo = kwargs["slot_pos_base"]
        slot_tokens = kwargs["slot_tokens"]
        slot_conf = kwargs["slot_conf"]
        memory = kwargs["memory"]
        proprio = kwargs.get("proprio")
        memory_mask = kwargs.get("memory_mask")

        align_out = self.geo_to_base(
            slot_pos_geo=slot_pos_geo,
            slot_tokens=slot_tokens,
            slot_conf=slot_conf,
            memory=memory,
            proprio=proprio,
            memory_mask=memory_mask,
        )

        if mode == "mixed":
            bv = ctx["base_transform_valid"].to(device=slot_pos_geo.device).bool()
            if bv.shape[0] != slot_pos_geo.shape[0]:
                raise RuntimeError(
                    f"Mixed base_transform_valid batch size {bv.shape[0]} != slot_pos_geo batch {slot_pos_geo.shape[0]}"
                )
            slot_pos_aligned = torch.where(bv[:, None, None], slot_pos_geo.float(), align_out.slot_pos_base_hat)
        else:
            slot_pos_aligned = align_out.slot_pos_base_hat

        self.last_align_diag = {
            "geo_to_base_mode": mode,
            "applied_learned_se3": True,
            "R": align_out.R,
            "t": align_out.t,
            "slot_pos_base_hat": slot_pos_aligned,
            "ortho_err": align_out.ortho_err,
            "det_min": align_out.det_min,
        }
        new_kwargs = dict(kwargs)
        new_kwargs["slot_pos_base"] = slot_pos_aligned
        return args, new_kwargs

    def forward(self, *args: Any, **kwargs: Any) -> Any:
        world_to_base_T = kwargs.get("world_to_base_T")
        base_transform_valid = kwargs.get("base_transform_valid")
        mode = self._resolve_frame_mode(world_to_base_T, base_transform_valid)
        if mode in ("learned_se3", "mixed") and self.geo_to_base is None:
            raise RuntimeError(
                f"Fail-closed frame mismatch guard: CanonicalContactHead active in geo_to_base_mode={mode!r} "
                "with no LearnedGeoToBaseSE3Aligner attached!"
            )
        self._active_frame_ctx = {"mode": mode, "base_transform_valid": base_transform_valid}
        try:
            return self.s2(*args, **kwargs)
        finally:
            self._active_frame_ctx = None

    def forward_unified(self, *args: Any, **kwargs: Any) -> Any:
        world_to_base_T = kwargs.get("world_to_base_T")
        base_transform_valid = kwargs.get("base_transform_valid")
        mode = self._resolve_frame_mode(world_to_base_T, base_transform_valid)
        if mode in ("learned_se3", "mixed") and self.geo_to_base is None:
            raise RuntimeError(
                f"Fail-closed frame mismatch guard: CanonicalContactHead active in geo_to_base_mode={mode!r} "
                "with no LearnedGeoToBaseSE3Aligner attached!"
            )
        self._active_frame_ctx = {"mode": mode, "base_transform_valid": base_transform_valid}
        try:
            return self.s2.forward_unified(*args, **kwargs)
        finally:
            self._active_frame_ctx = None

    def enforce_fp32_protected(self) -> None:
        self.s2.enforce_gated_deltanet_fp32()
        if self.s2.qwen_oft_head is not None and self.s2.qwen_oft_head.canonical_contact is not None:
            self.s2.qwen_oft_head.canonical_contact.float()
        if self.geo_to_base is not None:
            self.geo_to_base.float()

    def build_param_groups(
        self,
        *,
        lm_lr: float,
        frontend_lr: float,
        head_lr: float,
        weight_decay: float,
    ) -> List[Dict[str, Any]]:
        groups = self.s2.build_param_groups(
            lm_lr=lm_lr,
            frontend_lr=frontend_lr,
            head_lr=head_lr,
            weight_decay=weight_decay,
        )
        if self.geo_to_base is not None:
            g_decay: List[nn.Parameter] = []
            g_no_decay: List[nn.Parameter] = []
            for name, p in self.geo_to_base.named_parameters():
                if not p.requires_grad:
                    continue
                if p.ndim <= 1 or name.endswith(".bias") or ("norm" in name.lower()):
                    g_no_decay.append(p)
                else:
                    g_decay.append(p)
            if g_decay:
                groups.append(
                    {
                        "name": "geo_to_base_decay",
                        "params": g_decay,
                        "lr": head_lr,
                        "base_lr": head_lr,
                        "weight_decay": weight_decay,
                    }
                )
            if g_no_decay:
                groups.append(
                    {
                        "name": "geo_to_base_no_decay",
                        "params": g_no_decay,
                        "lr": head_lr,
                        "base_lr": head_lr,
                        "weight_decay": 0.0,
                    }
                )
        return groups

    def parameter_counts(self) -> Dict[str, int]:
        counts = dict(self.s2.parameter_counts())
        g_total = sum(p.numel() for p in self.geo_to_base.parameters()) if self.geo_to_base is not None else 0
        g_train = (
            sum(p.numel() for p in self.geo_to_base.parameters() if p.requires_grad)
            if self.geo_to_base is not None
            else 0
        )
        counts["geo_to_base_total"] = int(g_total)
        counts["geo_to_base_trainable"] = int(g_train)
        counts["total_params"] = int(counts["total_params"] + g_total)
        counts["total_trainable"] = int(counts["total_trainable"] + g_train)
        return counts

    @torch.no_grad()
    def snapshot_subsystem_checksums(self) -> Dict[str, Tuple[float, float]]:
        ck = dict(self.s2.snapshot_subsystem_checksums())
        g_sum, g_sq = 0.0, 0.0
        if self.geo_to_base is not None:
            for p in self.geo_to_base.parameters():
                if not p.requires_grad:
                    continue
                loc = p.to_local() if hasattr(p, "to_local") else p
                if loc.numel() == 0:
                    continue
                lf = loc.detach().float()
                g_sum += float(lf.sum().item())
                g_sq += float((lf * lf).sum().item())
        ck["geo_to_base"] = (g_sum, g_sq)
        return ck

    @torch.no_grad()
    def record_trained_subsystems_delta(
        self,
        before: Dict[str, Tuple[float, float]],
        is_dist: bool = False,
        device: Optional[torch.device] = None,
    ) -> Dict[str, bool]:
        s2_before = {k: v for k, v in before.items() if k in ("lm", "geometry", "slots", "vla")}
        res = self.s2.record_trained_subsystems_delta(s2_before, is_dist=is_dist, device=device)
        if self.geo_to_base is not None and "geo_to_base" in before:
            after = self.snapshot_subsystem_checksums()["geo_to_base"]
            moved = 1.0 if (abs(after[0] - before["geo_to_base"][0]) > 0.0 or abs(after[1] - before["geo_to_base"][1]) > 0.0) else 0.0
            if is_dist and torch.distributed.is_available() and torch.distributed.is_initialized():
                dev = device if device is not None else next(self.geo_to_base.parameters()).device
                t = torch.tensor([moved], dtype=torch.float32, device=dev)
                torch.distributed.all_reduce(t, op=torch.distributed.ReduceOp.MAX)
                moved = float(t.item())
            if moved > 0.5:
                self.s2.trained_subsystems["geo_to_base"] = True
                res["geo_to_base"] = True
            else:
                self.s2.trained_subsystems.setdefault("geo_to_base", False)
                res["geo_to_base"] = bool(self.s2.trained_subsystems["geo_to_base"])
        return res
