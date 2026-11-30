"""Single-Checkpoint End-to-End Spatial-V2 Stage-4b R2R-CE Navigation VLA Bridge.

Connects any sealed Spatial-V2 bundle — unified (`bundle_config.json` + `model.safetensors`)
OR consolidated (`model_config.json` + `dtype_manifest.json` + `model_consolidated.safetensors`) —
directly into the verified `work_nav_e2e_vla/` N1_v3 navigation recipe:
  - 100% single end-to-end differentiable checkpoint (`SpatialV2Stage2Model`):
    Qwen3.5 ViT + native Arm C (`pmap_cam_latest`) + `QwenMicroGrounder` (L8) +
    `StructuredSE3ControlSlots` (`slot_tokens`, L16/L24) + `FactorizedNavActionHead`
    (`factorized_stop=True`, `native_spatial_conditioning=True`, `detach_backbone=False`).
  - ZERO external depth, detector, pose, or pixel-click subprocesses at train or rollout.
  - Strictly admissible `--proprio-mode none` & zero `prev_action` (0.0 sensitivity to simulator state).
  - Causal `4-global + 4-recent` (`hybrid_4g4r`) multi-view history right-aligned so
    `pmap_cam[:, -1]` ALWAYS corresponds to the exact current observation `step_t`, while
    masked slots are zeroed prior to ViT and Arm C encoding (0.0 future/padding leakage).
  - Strict 72/72 FP32 `GatedDeltaNet` (`linear_attn.{A_log, dt_bias, norm.weight}`) protection,
    `apply_fsdp2_mixed_precision` multi-GPU training, single-checkpoint `export_consolidated_bundle`,
    and fast inference serving (`--fast-deltanet-backend triton_fwdsub`, `--action-exit-layer 24`).
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import weakref
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from safetensors import safe_open
from safetensors.torch import load_file as safetensors_load_file
from transformers import AutoTokenizer
from transformers.models.qwen3_5.configuration_qwen3_5 import Qwen3_5Config

from nav_dataset import (
    AUX_POLAR_DIM,
    NUM_ACTIONS,
    PROPRIO_DIM,
    select_causal_history_indices,
)
from nav_policy import (
    EXPECTED_DELTANET_FP32_COUNT,
    _SurrogateHashTokenizer,
    decide_stop,
    load_nav_policy_bundle,
    masked_rem_dist_loss,
    rem_dist_log_to_m,
    smoothed_stop_bce,
    validate_stop_decision_config,
)
from spatial_v2.config import (
    ArmCV1Config,
    FastDeltaNetConfig,
    MicroGrounderConfig,
    NavV1Config,
    ServingConfig,
    VisionLoRAConfig,
)
from spatial_v2.fast_deltanet import DeltaNetBackend, install_fast_deltanet_backend
from spatial_v2.nav_head import FactorizedNavActionHead
from spatial_v2.stage2_model import (
    SpatialV2Stage2Model,
    apply_fsdp2_mixed_precision,
    collect_fp32_dtype_manifest,
    verify_gated_deltanet_fp32,
)
from spatial_v2.train_stage2 import export_consolidated_bundle as _export_s2_consolidated_bundle

BundleFormat = Literal["consolidated", "unified", "legacy_nav"]


@dataclass
class SpatialV2NavConfig:
    """Configuration for the Spatial-V2 Stage-4b Navigation VLA bridge wrapper."""

    backbone_type: str = "spatial_v2"
    arm_name: str = "V2"
    spatial_v2_bundle: str = ""
    history_frames: int = 8
    history_mode: str = "hybrid_4g4r"
    image_size: int = 256
    da3_size_hw: Optional[Tuple[int, int]] = None
    max_text_tokens: int = 96
    num_actions: int = NUM_ACTIONS
    proprio_dim: int = PROPRIO_DIM
    aux_polar_dim: int = AUX_POLAR_DIM
    proprio_mode: str = "none"
    drop_prev_action: bool = True
    factorized_stop_head: bool = True
    subgoal_cond_move: bool = True
    native_spatial_conditioning: bool = True
    use_aux_polar: bool = True
    aux_polar_weight: float = 0.25
    stop_threshold: float = 0.5
    action_exit_layer: Optional[int] = 24
    fast_deltanet_backend: str = "reference"
    detach_backbone: bool = False
    freeze_qwen_vision: bool = False
    nav_head_trained: bool = False
    tiny: bool = False
    requires_teacher_files: bool = False
    # ---- Nav VLA v4 STOP-recipe fields (defaults = v3; bundles without these keys cold-load unchanged).
    # Spatial-V2's FactorizedNavActionHead always computes `stop_head(h)` (STOP never reads the polar-conditioned
    # `h_move`), so this is structurally False and recorded for provenance only.
    stop_uses_polar_cond: bool = False
    use_rem_dist_head: bool = False
    rem_dist_weight: float = 0.5
    stop_label_smoothing: float = 0.0
    stop_radius_m: float = 0.0
    stop_decision_mode: str = "prob"
    stop_rem_dist_m: float = 1.0
    # Provenance: True when `stop_threshold` came from an explicit `--stop-threshold` (or a calibration freeze), False
    # for the default 0.5. Bundles without the key cold-load as False.
    stop_threshold_explicit: bool = False


def detect_bundle_format(bundle_dir: str | Path) -> BundleFormat:
    """Auto-detect Spatial-V2 consolidated, Spatial-V2 unified, or legacy Qwen35NavPolicy bundle."""
    bdir = Path(bundle_dir)
    if (bdir / "model_config.json").is_file() and (bdir / "dtype_manifest.json").is_file():
        return "consolidated"
    if (bdir / "bundle_config.json").is_file() and (bdir / "model.safetensors").is_file():
        return "unified"
    if (bdir / "nav_policy_config.json").is_file():
        return "legacy_nav"
    raise FileNotFoundError(
        f"Unrecognized bundle directory {bdir}: expected model_config.json+dtype_manifest.json "
        "(Spatial-V2 consolidated), bundle_config.json+model.safetensors (Spatial-V2 unified), "
        "or nav_policy_config.json (legacy Qwen35NavPolicy)."
    )


def is_spatial_v2_bundle(bundle_dir: str | Path) -> bool:
    """Return True if `bundle_dir` is a Spatial-V2 unified or consolidated bundle."""
    bdir = Path(bundle_dir)
    if not bdir.is_dir():
        return False
    return (
        ((bdir / "model_config.json").is_file() and (bdir / "dtype_manifest.json").is_file())
        or ((bdir / "bundle_config.json").is_file() and (bdir / "model.safetensors").is_file())
    )


def _sha256_file(path: Path, chunk_bytes: int = 16 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            buf = f.read(chunk_bytes)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _atomic_write_text(path: Path, text: str) -> None:
    """`<path>.tmp` then `os.replace` (no partial config is ever visible; nothing is deleted)."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _log1mexp(log_p: torch.Tensor) -> torch.Tensor:
    """Numerically stable `log(1 - exp(log_p))` for `log_p < 0` in FP32."""
    x = log_p.float().clamp(max=-1e-7)
    # Threshold at -log(2) ~= -0.69314718056 for optimal precision across (-inf, 0)
    return torch.where(
        x > -0.6931471805599453,
        torch.log((-torch.expm1(x)).clamp_min(1e-30)),
        torch.log1p((-torch.exp(x)).clamp(min=-1.0 + 1e-7)),
    )


def decompose_factorized_nav_logits(nav_logits: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
    """Recover exact FP32 `(stop_logit [B], move_logits [B, A-1])` from factorized log-probabilities.

    `FactorizedNavActionHead` emits:
      - `nav_logits[:, 0] = log_sigmoid(stop_logit)`
      - `nav_logits[:, 1:] = log_sigmoid(-stop_logit) + log_softmax(move_logits)`
    Therefore:
      - `stop_logit = log_p_stop - log(1 - p_stop)` (exact inverse of `log_sigmoid`)
      - `move_log_probs = nav_logits[:, 1:] - log(1 - p_stop)` (exact `log_softmax(move_logits)`).
    """
    log_p_stop = nav_logits[:, 0].float().clamp(max=-1e-7)
    log_not_stop = _log1mexp(log_p_stop)
    stop_logit = log_p_stop - log_not_stop
    move_log_probs = nav_logits[:, 1:].float() - log_not_stop.unsqueeze(-1)
    return stop_logit, move_log_probs


def _make_stash_hook(stash: Dict[str, Optional[torch.Tensor]], key: str):
    """Forward hook stashing a DETACHED copy of a head's raw output under `key` (diagnostics only).

    Detached on purpose: a loss built on a tensor taken from inside an FSDP2 unit bypasses that unit's pre-backward
    unshard hook (the weight storage is already resharded). The closure holds only the plain `stash` dict, never the
    policy, so the policy has no hook reference cycle.
    """

    def _hook(module: nn.Module, inputs: Any, output: torch.Tensor) -> None:
        _ = module, inputs
        stash[key] = output.detach()

    return _hook


def factorized_smoothed_stop_bce(
    nav_logits: torch.Tensor, stop_target: torch.Tensor, eps: float
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Exact label-smoothed STOP BCE and `log_softmax(move_logits)` from factorized log-probs, with no clamp.

    `nav_logits[:, 0] = log_sigmoid(s)` and `logsumexp(nav_logits[:, 1:]) = log_sigmoid(-s)` (the move probabilities sum
    to `1 - p_stop`), so `-(t log p + (1 - t) log(1 - p))` has gradient exactly `sigmoid(s) - t` at every `s`, unlike the
    decomposition whose `max=-1e-7` clamp freezes `s` at ~16.1 and zeroes it. The move log-probs
    `nav_logits[:, 1:] - logsumexp(...)` carry no gradient into `s`. Everything is computed from the head OUTPUT, so the
    FSDP2 pre-backward unshard hooks fire for every weight it touches.
    """
    lp = nav_logits.float()
    log_p_stop = lp[:, 0]
    log_not_stop = torch.logsumexp(lp[:, 1:], dim=-1)
    tgt = stop_target.to(device=lp.device, dtype=torch.float32)
    if eps > 0.0:
        tgt = tgt * (1.0 - 2.0 * float(eps)) + float(eps)
    bce = -(tgt * log_p_stop + (1.0 - tgt) * log_not_stop).mean()
    return bce, lp[:, 1:] - log_not_stop.unsqueeze(-1)


def _make_rem_dist_hook(stash: Dict[str, Optional[torch.Tensor]], head_ref: "weakref.ref[nn.Module]"):
    """Forward hook on `nav_action_head.out_norm`: run `rem_dist_head(h)` while FSDP2 has the head unsharded.

    Holds `stash` and a WEAK reference to the head only (no strong cycle head -> out_norm -> hook -> head / policy).
    """

    def _hook(module: nn.Module, inputs: Any, output: torch.Tensor) -> None:
        _ = module, inputs
        head = head_ref()
        if head is None or getattr(head, "rem_dist_head", None) is None:
            raise RuntimeError("rem-dist hook fired without a live nav_action_head.rem_dist_head")
        h = output.squeeze(1) if output.ndim == 3 else output
        stash["rem_dist"] = head.rem_dist_head(h).squeeze(-1)  # type: ignore[union-attr, operator]

    return _hook


def nav_dataset_to_s2_polar(aux_polar: torch.Tensor) -> torch.Tensor:
    """Convert `[..., 3]` polar targets from `nav_dataset` `[log1p(r), sin, cos]` -> Spatial-V2 `[sin, cos, log1p(r)]`."""
    return aux_polar[..., [1, 2, 0]]


def s2_to_nav_dataset_polar(s2_polar: torch.Tensor) -> torch.Tensor:
    """Convert `[..., 3]` polar predictions from Spatial-V2 `[sin, cos, log1p(r)]` -> `nav_dataset` `[log1p(r), sin, cos]`."""
    return s2_polar[..., [2, 0, 1]]


def right_align_valid_history(
    rgb_history: torch.Tensor,
    frame_mask: torch.Tensor,
    trim_leading_all_false: bool = False,
    fixed_history_len: Optional[int] = None,
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """Right-align chronological valid frames per sample so slot `-1` is ALWAYS the current observation `step_t`.

    Args:
        rgb_history: `[B, K, 3, H, W]` uint8 or float frames (masked slots ignored & zeroed).
        frame_mask: `[B, K]` bool mask (`True` for valid causal frames `<= step_t`).
        trim_leading_all_false: optional trimming of leading all-False columns (disabled by default;
            NEVER applied when `fixed_history_len` is set so FSDP2 ranks execute identical shapes).
        fixed_history_len: when set (e.g. `8` for `4g+4r`), pad/bucket every batch to exact length
            `fixed_history_len` with an explicit right-aligned valid mask so all ranks execute
            identical collective shapes and train/eval share the same history tensor layout.
    Returns:
        `(aligned_rgb [B, N, 3, H, W], aligned_mask [B, N] bool, timestamps [B, N] float32)`
    """
    if rgb_history.ndim != 5:
        raise ValueError(f"Expected rgb_history [B, K, 3, H, W], got {tuple(rgb_history.shape)}")
    bsz, k_frames, c_ch, h_px, w_px = rgb_history.shape
    if tuple(frame_mask.shape) != (bsz, k_frames):
        raise ValueError(f"frame_mask shape {tuple(frame_mask.shape)} != {(bsz, k_frames)}")
    device = rgb_history.device
    fmask_b = frame_mask.to(device=device, dtype=torch.bool)

    out_k = int(fixed_history_len) if fixed_history_len is not None else k_frames
    if out_k < 1:
        raise ValueError(f"fixed_history_len must be >= 1, got {out_k}")

    aligned_rgb = torch.zeros((bsz, out_k, c_ch, h_px, w_px), device=device, dtype=rgb_history.dtype)
    aligned_mask = torch.zeros((bsz, out_k), device=device, dtype=torch.bool)
    timestamps = torch.zeros((bsz, out_k), device=device, dtype=torch.float32)

    for b in range(bsz):
        valid_pos = torch.nonzero(fmask_b[b], as_tuple=False).squeeze(-1)
        n_val = int(valid_pos.numel())
        if n_val == 0:
            raise ValueError(f"Sample {b} has 0 valid frames in frame_mask.")
        if n_val > out_k:
            raise ValueError(f"Sample {b} has {n_val} valid frames > target history_len={out_k}.")
        start = out_k - n_val
        aligned_rgb[b, start:] = rgb_history[b].index_select(0, valid_pos)
        aligned_mask[b, start:] = True
        timestamps[b, start:] = torch.arange(n_val, device=device, dtype=torch.float32)

    if fixed_history_len is None and trim_leading_all_false and out_k > 1:
        col_any = aligned_mask.any(dim=0)
        first_valid_col = int(torch.nonzero(col_any, as_tuple=False)[0].item())
        if first_valid_col > 0:
            aligned_rgb = aligned_rgb[:, first_valid_col:].contiguous()
            aligned_mask = aligned_mask[:, first_valid_col:].contiguous()
            timestamps = timestamps[:, first_valid_col:].contiguous()

    return aligned_rgb, aligned_mask, timestamps


def preprocess_rgb_for_spatial_v2(
    rgb: torch.Tensor,
    valid: Optional[torch.Tensor],
    out_dtype: torch.dtype,
    target_image_size: Optional[int] = None,
    da3_size_hw: Optional[Tuple[int, int]] = None,
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Normalize and grid-align `[B, N, 3, H, W]` RGB strictly matching `SpatialV2Stage2Model.forward_unified`.

    Applies separate Qwen (`mean=0.5, std=0.5`) and ImageNet (`mean=(0.485,0.456,0.406), std=(0.229,0.224,0.225)`)
    normalizations while zeroing invalid pixels BEFORE scaling so masked views never leak into stats or features.
    """
    bsz, n_views, c, h, w = rgb.shape
    device = rgb.device
    qwen_mean = torch.tensor((0.5, 0.5, 0.5), device=device, dtype=torch.float32).view(1, 1, 3, 1, 1)
    qwen_std = torch.tensor((0.5, 0.5, 0.5), device=device, dtype=torch.float32).view(1, 1, 3, 1, 1)
    img_mean = torch.tensor((0.485, 0.456, 0.406), device=device, dtype=torch.float32).view(1, 1, 3, 1, 1)
    img_std = torch.tensor((0.229, 0.224, 0.225), device=device, dtype=torch.float32).view(1, 1, 3, 1, 1)

    val_b = valid.to(device=device, dtype=torch.bool) if valid is not None else None
    if val_b is not None and bool(val_b.any().item()):
        rgb_stats_src = rgb[val_b].detach()
        rgb_clean = torch.where(val_b[:, :, None, None, None], rgb, torch.zeros_like(rgb))
    elif val_b is not None:
        rgb_stats_src = rgb.detach()
        rgb_clean = torch.zeros_like(rgb)
    else:
        rgb_stats_src = rgb.detach()
        rgb_clean = rgb

    if rgb.dtype == torch.uint8:
        rgb_unit = rgb_clean.float() / 255.0
    else:
        r_min = float(rgb_stats_src.min().item()) if rgb_stats_src.numel() > 0 else 0.0
        r_max = float(rgb_stats_src.max().item()) if rgb_stats_src.numel() > 0 else 0.0
        if r_min >= 0.0 and r_max > 1.5 and r_max <= 255.0:
            rgb_unit = rgb_clean.float() / 255.0
        elif r_min >= 0.0 and r_max <= 1.0:
            rgb_unit = rgb_clean.float()
        else:
            rgb_unit = (rgb_clean.float() * qwen_std + qwen_mean).clamp(0.0, 1.0)

    rgb_q_src = ((rgb_unit - qwen_mean) / qwen_std).to(out_dtype)
    rgb_d_src = ((rgb_unit - img_mean) / img_std).to(out_dtype)
    if val_b is not None and not bool(val_b.all().item()):
        vm_f = val_b[:, :, None, None, None].to(out_dtype)
        rgb_q_src = rgb_q_src * vm_f
        rgb_d_src = rgb_d_src * vm_f

    ref_h = int(target_image_size) if target_image_size is not None else h
    ref_w = int(target_image_size) if target_image_size is not None else w
    if ref_h % 32 == 0 and ref_w % 32 == 0:
        grid_h, grid_w = ref_h // 16, ref_w // 16
    else:
        grid_h = max(2, int(round(ref_h / 32.0)) * 2)
        grid_w = max(2, int(round(ref_w / 32.0)) * 2)
    q_h, q_w = grid_h * 16, grid_w * 16

    if h == q_h and w == q_w:
        rgb_qwen = rgb_q_src
    else:
        rgb_qwen = (
            F.interpolate(
                rgb_q_src.reshape(bsz * n_views, c, h, w).float(),
                size=(q_h, q_w),
                mode="bilinear",
                align_corners=False,
                antialias=True,
            )
            .reshape(bsz, n_views, c, q_h, q_w)
            .to(out_dtype)
        )

    if da3_size_hw is not None:
        da3_h, da3_w = int(da3_size_hw[0]), int(da3_size_hw[1])
    else:
        da3_h, da3_w = grid_h * 14, grid_w * 14

    if h == da3_h and w == da3_w:
        rgb_da3 = rgb_d_src
    else:
        rgb_da3 = (
            F.interpolate(
                rgb_d_src.reshape(bsz * n_views, c, h, w).float(),
                size=(da3_h, da3_w),
                mode="bilinear",
                align_corners=False,
                antialias=True,
            )
            .reshape(bsz, n_views, c, da3_h, da3_w)
            .to(out_dtype)
        )

    if val_b is not None and not bool(val_b.all().item()):
        vm_f = val_b[:, :, None, None, None].to(out_dtype)
        rgb_qwen = rgb_qwen * vm_f
        rgb_da3 = rgb_da3 * vm_f

    return rgb_qwen, rgb_da3


def _build_s2_from_config_dict(
    cfg: Dict[str, Any],
    param_dtype: Optional[torch.dtype],
    gradient_checkpointing: bool,
) -> SpatialV2Stage2Model:
    """Instantiate `SpatialV2Stage2Model` forwarding ALL v1.0 & v1.1 fields from `model_config.json` / `bundle_config.json`."""
    qwen_cfg = (
        Qwen3_5Config.from_dict(cfg["qwen_config"])
        if isinstance(cfg.get("qwen_config"), dict)
        else None
    )
    mg_cfg = MicroGrounderConfig(**cfg["micro_grounder_cfg"]) if isinstance(cfg.get("micro_grounder_cfg"), dict) else None
    vl_cfg = VisionLoRAConfig(**cfg["vision_lora_cfg"]) if isinstance(cfg.get("vision_lora_cfg"), dict) else None
    ac_cfg = ArmCV1Config(**cfg["arm_c_v1_cfg"]) if isinstance(cfg.get("arm_c_v1_cfg"), dict) else None
    fd_cfg = FastDeltaNetConfig(**cfg["fast_deltanet_cfg"]) if isinstance(cfg.get("fast_deltanet_cfg"), dict) else None
    nv_cfg = NavV1Config(**cfg["nav_v1_cfg"]) if isinstance(cfg.get("nav_v1_cfg"), dict) else None
    sv_cfg = ServingConfig(**cfg["serving_cfg"]) if isinstance(cfg.get("serving_cfg"), dict) else None

    vla_cfg_d = cfg.get("vla_head_cfg", {}) if isinstance(cfg.get("vla_head_cfg"), dict) else {}
    gs_cfg_d = cfg.get("geo_slots_cfg", {}) if isinstance(cfg.get("geo_slots_cfg"), dict) else {}
    slots_impl = cfg.get("slots_implementation", gs_cfg_d.get("implementation", "legacy"))

    return SpatialV2Stage2Model(
        frontend=cfg["frontend"],
        init_ckpt=None,
        qwen_visual_ckpt=None,
        da3_ckpt=None,
        da3_arch_config=cfg.get("da3_arch_config"),
        qwen_config=qwen_cfg,
        stage1a_ckpt=None,
        arm_c_ckpt=None,
        teacher_dim=int(cfg.get("teacher_dim", 64 if cfg.get("tiny") else 3072)),
        tap_layers=tuple(int(x) for x in cfg.get("tap_layers", (16, 24))),
        slot_inject_layers=tuple(int(x) for x in cfg.get("slot_inject_layers", (16, 24))),
        freeze_scale_donor=bool(cfg.get("freeze_scale_donor", True)),
        scale_donor_enabled=bool(cfg.get("scale_donor_loaded", False)),
        freeze_qwen_vision=bool(cfg.get("freeze_qwen_vision", False)),
        lora_rank=int(cfg.get("lora_rank", 16)),
        lora_alpha=float(cfg.get("lora_alpha", 32.0)),
        lora_start_block=int(cfg.get("lora_start_block", 24)),
        unfreeze_last_k=int(cfg.get("unfreeze_last_k", 4)),
        arm_c_trunk_mode=cfg.get("arm_c_trunk_mode", "last4"),
        rope_max_coord=int(cfg.get("rope_max_coord", 27)),
        use_geo_slots=bool(cfg.get("use_geo_slots", True)),
        depth_fov_norm=bool(cfg.get("depth_fov_norm", True)),
        use_scale_anchor=bool(cfg.get("use_scale_anchor", True)),
        use_4d_flow=bool(cfg.get("use_4d_flow", True)),
        use_vla_aux=bool(cfg.get("use_vla_aux", False)),
        vla_head_mode=cfg.get("vla_head_mode", "none"),
        vla_chunk_size=cfg.get("vla_chunk_size"),
        vla_action_dim=cfg.get("vla_action_dim"),
        vla_proprio_dim=cfg.get("vla_proprio_dim"),
        detach_vla_backbone=bool(cfg.get("detach_vla_backbone", False)),
        allow_compact_fallback=bool(cfg.get("tiny", False)),
        skip_pretrained_load=True,
        gradient_checkpointing=gradient_checkpointing,
        tiny=bool(cfg.get("tiny", False)),
        param_dtype=param_dtype,
        micro_grounder_cfg=mg_cfg,
        vision_lora_cfg=vl_cfg,
        slots_implementation=slots_impl,
        arm_c_v1_cfg=ac_cfg,
        fast_deltanet_cfg=fd_cfg,
        nav_v1_cfg=nv_cfg,
        serving_cfg=sv_cfg,
        canonical_contact_conditioning=bool(vla_cfg_d.get("canonical_contact_conditioning", False)),
        canonical_pair_consistency_weight=float(vla_cfg_d.get("canonical_pair_consistency_weight", 0.35)),
        canonical_contact_aux_weight=float(vla_cfg_d.get("canonical_contact_aux_weight", 0.50)),
        enable_relational_slots=bool(cfg.get("enable_relational_slots", gs_cfg_d.get("enable_relational_slots", False))),
        relational_topk_slots=int(cfg.get("relational_topk_slots", gs_cfg_d.get("relational_topk_slots", 4))),
        relational_tau_max=float(cfg.get("relational_tau_max", gs_cfg_d.get("relational_tau_max", 64.0))),
        slot_gate_init=float(cfg.get("slot_gate_init", gs_cfg_d.get("slot_gate_init", 0.0))),
        whole_vis_mask_prob=float(cfg.get("whole_vis_mask_prob", gs_cfg_d.get("whole_vis_mask_prob", 0.0))),
        qmg_loss_weight=float(cfg.get("qmg_loss_weight", 0.5)),
        zhi_loss_weight=float(cfg.get("zhi_loss_weight", 0.3)),
    )


def cold_load_spatial_v2_model(
    bundle_dir: str | Path,
    device: str | torch.device = "cpu",
    param_dtype: Optional[torch.dtype] = None,
    gradient_checkpointing: bool = False,
    offline: bool = True,
    verify_sha256: bool = True,
) -> Tuple[SpatialV2Stage2Model, Dict[str, Any]]:
    """Cold-load ANY sealed Spatial-V2 bundle (consolidated OR unified) 100% offline with 72/72 FP32 verification."""
    bdir = Path(bundle_dir)
    fmt = detect_bundle_format(bdir)
    if fmt == "legacy_nav":
        raise ValueError(f"{bdir} is a legacy Qwen35NavPolicy bundle, not a Spatial-V2 bundle.")

    prev_hf_offline = os.environ.get("HF_HUB_OFFLINE")
    prev_tf_offline = os.environ.get("TRANSFORMERS_OFFLINE")
    try:
        if offline:
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"

        if fmt == "consolidated":
            model_cfg = json.loads((bdir / "model_config.json").read_text(encoding="utf-8"))
            manifest = json.loads((bdir / "dtype_manifest.json").read_text(encoding="utf-8"))
            weights_path = bdir / str(manifest["weights_file"])
            if not weights_path.is_file():
                raise FileNotFoundError(f"Missing consolidated weights at {weights_path}")
            if verify_sha256 and "weights_sha256" in manifest:
                actual_sha = _sha256_file(weights_path)
                expected_sha = str(manifest["weights_sha256"])
                if actual_sha != expected_sha:
                    raise RuntimeError(
                        f"Consolidated bundle SHA256 mismatch for {weights_path}: expected {expected_sha}, got {actual_sha}"
                    )
            model = _build_s2_from_config_dict(
                model_cfg,
                param_dtype=param_dtype,
                gradient_checkpointing=gradient_checkpointing,
            )
            model.enforce_gated_deltanet_fp32()
            sd = safetensors_load_file(str(weights_path), device="cpu")
            forbidden = [k for k in sd.keys() if "da3_metric" in k]
            if forbidden:
                raise RuntimeError(f"Consolidated bundle contains forbidden da3_metric weights: {forbidden[:5]}")
            has_nav_head_weights = any(k.startswith("nav_action_head.") for k in sd.keys()) and isinstance(
                model.nav_action_head, FactorizedNavActionHead
            )
            if has_nav_head_weights and any(k.startswith(REM_DIST_HEAD_PREFIX) for k in sd.keys()):
                attach_rem_dist_head(model)  # v4 bundle: rebuild the rem-dist MLP before the strict load
            model.load_state_dict(sd, strict=True)
            model.optimizer_steps = int(model_cfg.get("optimizer_steps", 0))
            if isinstance(model_cfg.get("trained_subsystems"), dict):
                model.trained_subsystems = {k: bool(v) for k, v in model_cfg["trained_subsystems"].items()}
            if param_dtype is not None:
                model = model.to(device=device, dtype=param_dtype)
            else:
                model = model.to(device=device)
            if model.scale_donor.log_gamma_donor is not None:
                model.scale_donor.log_gamma_donor.data = model.scale_donor.log_gamma_donor.data.float()
            model.enforce_gated_deltanet_fp32()

            exp_cnt = int(manifest.get("gated_deltanet_fp32_count", EXPECTED_DELTANET_FP32_COUNT))
            actual_cnt, _ = verify_gated_deltanet_fp32(model, expected_count=exp_cnt)
            loaded_manifest = collect_fp32_dtype_manifest(model)
            if loaded_manifest != manifest.get("gated_deltanet_fp32_tensors", loaded_manifest):
                raise RuntimeError("Reloaded GatedDeltaNet fp32 tensor manifest does not match exported manifest.")
            meta: Dict[str, Any] = {
                "format": "consolidated",
                "model_config": model_cfg,
                "dtype_manifest": manifest,
                "verified_fp32_count": actual_cnt,
                "has_nav_head_weights": bool(has_nav_head_weights),
                "has_rem_dist_head": has_rem_dist_head(model),
            }
            return model, meta

        # Unified bundle (`bundle_config.json` + `model.safetensors`)
        bundle_cfg = json.loads((bdir / "bundle_config.json").read_text(encoding="utf-8"))
        with safe_open(str(bdir / "model.safetensors"), framework="pt", device="cpu") as sf:
            unified_has_nav_keys = any(k.startswith("nav_action_head.") for k in sf.keys())
        model = SpatialV2Stage2Model.load_unified_bundle(
            bdir,
            device=device,
            param_dtype=param_dtype,
            gradient_checkpointing=gradient_checkpointing,
            strict=True,
        )
        has_nav_head_weights = unified_has_nav_keys and isinstance(model.nav_action_head, FactorizedNavActionHead)
        lm_layers = model.lm.model.language_model.layers
        exp_cnt = 3 * sum(1 for lyr in lm_layers if getattr(lyr, "linear_attn", None) is not None)
        actual_cnt, _ = verify_gated_deltanet_fp32(model, expected_count=exp_cnt)
        fp32_manifest = (
            json.loads((bdir / "fp32_manifest.json").read_text(encoding="utf-8"))
            if (bdir / "fp32_manifest.json").is_file()
            else {}
        )
        return model, {
            "format": "unified",
            "model_config": bundle_cfg,
            "fp32_manifest": fp32_manifest,
            "verified_fp32_count": actual_cnt,
            "has_nav_head_weights": bool(has_nav_head_weights),
        }
    finally:
        if offline:
            if prev_hf_offline is None:
                os.environ.pop("HF_HUB_OFFLINE", None)
            else:
                os.environ["HF_HUB_OFFLINE"] = prev_hf_offline
            if prev_tf_offline is None:
                os.environ.pop("TRANSFORMERS_OFFLINE", None)
            else:
                os.environ["TRANSFORMERS_OFFLINE"] = prev_tf_offline


def _load_bundle_tokenizer(
    bundle_dir: str | Path,
    vocab_size: int,
    allow_surrogate: bool = False,
) -> object:
    bdir = Path(bundle_dir)
    for cand in (bdir / "tokenizer", bdir):
        surrogate_f = cand / "surrogate_vocab.json"
        if surrogate_f.is_file():
            info = json.loads(surrogate_f.read_text(encoding="utf-8"))
            return _SurrogateHashTokenizer(vocab_size=int(info["vocab_size"]))
        if (cand / "tokenizer.json").is_file() or (cand / "tokenizer_config.json").is_file():
            return AutoTokenizer.from_pretrained(str(cand), local_files_only=True)
    if allow_surrogate:
        return _SurrogateHashTokenizer(vocab_size=int(vocab_size))
    raise FileNotFoundError(
        f"Spatial-V2 bundle at {bdir} is missing tokenizer files (expected {bdir}/tokenizer or {bdir}/tokenizer.json)."
    )


def attach_factorized_nav_head(
    s2_model: SpatialV2Stage2Model,
    stop_threshold: float = 0.5,
    native_spatial_conditioning: bool = True,
    init_spatial_gate: float = 0.1,
    detach_backbone: bool = False,
) -> bool:
    """Attach `FactorizedNavActionHead` onto a QA-sealed Spatial-V2 model (`vla_head_mode='none'`).

    If `s2_model.nav_action_head` is ALREADY a `FactorizedNavActionHead` with matching
    `native_spatial_conditioning`, preserves its trained weights untouched and returns `False`.
    Returns `True` when a new `FactorizedNavActionHead` was attached.
    """
    existing = getattr(s2_model, "nav_action_head", None)
    if (
        isinstance(existing, FactorizedNavActionHead)
        and bool(existing.nav_cfg.native_spatial_conditioning) == bool(native_spatial_conditioning)
    ):
        s2_model.vla_head_mode = "nav_head"
        s2_model.use_vla_aux = True
        s2_model.detach_vla_backbone = bool(detach_backbone)
        s2_model.vla_head_cfg.vla_head_mode = "nav_head"
        s2_model.vla_head_cfg.detach_backbone = bool(detach_backbone)
        s2_model.nav_v1_cfg.stop_threshold = float(stop_threshold)
        existing.nav_cfg.stop_threshold = float(stop_threshold)
        return False

    # Clear any non-nav VLA head if present before attaching FactorizedNavActionHead
    s2_model.qwen_oft_head = None
    s2_model.flow_expert = None

    s2_model.vla_head_mode = "nav_head"
    s2_model.use_vla_aux = True
    s2_model.detach_vla_backbone = bool(detach_backbone)
    s2_model.vla_loss_weight = 1.0
    s2_model.vla_head_cfg.vla_head_mode = "nav_head"
    s2_model.vla_head_cfg.detach_backbone = bool(detach_backbone)
    s2_model.vla_head_cfg.nav_num_actions = NUM_ACTIONS

    # Ensure tap layers are valid for this LM depth (default (12, 16, 24) for 32L Qwen3.5)
    n_layers = int(s2_model.lm.model.language_model.config.num_hidden_layers)
    valid_taps = tuple(lid for lid in s2_model.vla_head_cfg.tap_layers if 1 <= int(lid) <= n_layers)
    if not valid_taps:
        valid_taps = tuple(lid for lid in (12, 16, 24) if lid <= n_layers) or (n_layers,)
    s2_model.vla_head_cfg.tap_layers = valid_taps

    s2_model.nav_v1_cfg = NavV1Config(
        factorized_stop=True,
        native_spatial_conditioning=bool(native_spatial_conditioning),
        stop_threshold=float(stop_threshold),
    )

    ref_p = s2_model.lm.model.language_model.embed_tokens.weight
    nav_head = FactorizedNavActionHead(
        cfg=s2_model.vla_head_cfg,
        lm_hidden_size=int(s2_model.cfg.hidden_size),
        nav_cfg=s2_model.nav_v1_cfg,
        slot_dim=int(s2_model.geo_slots_cfg.slot_dim),
    ).to(device=ref_p.device, dtype=ref_p.dtype)

    if nav_head.spatial_gate is not None and init_spatial_gate != 0.0:
        with torch.no_grad():
            nav_head.spatial_gate.fill_(float(init_spatial_gate))

    s2_model.nav_action_head = nav_head
    s2_model.enforce_gated_deltanet_fp32()
    return True


REM_DIST_HEAD_PREFIX = "nav_action_head.rem_dist_head."


def has_rem_dist_head(s2_model: SpatialV2Stage2Model) -> bool:
    head = getattr(s2_model, "nav_action_head", None)
    return isinstance(head, FactorizedNavActionHead) and getattr(head, "rem_dist_head", None) is not None


def attach_rem_dist_head(s2_model: SpatialV2Stage2Model) -> bool:
    """Attach the v4 `rem_dist_head` MLP as `nav_action_head.rem_dist_head` (no-op if present; returns True if new).

    Living inside `nav_action_head` puts it in the exported state dict (`nav_action_head.rem_dist_head.*`, subsystem
    `vla`), the head optimizer group and the root FSDP2 group, without editing the shared `spatial_v2` package.
    """
    head = getattr(s2_model, "nav_action_head", None)
    if not isinstance(head, FactorizedNavActionHead):
        raise RuntimeError("attach_rem_dist_head requires an attached FactorizedNavActionHead")
    if getattr(head, "rem_dist_head", None) is not None:
        return False
    d = int(head.cfg.d_model)
    ref_p = head.stop_head.weight
    head.rem_dist_head = nn.Sequential(nn.Linear(d, d // 2), nn.SiLU(), nn.Linear(d // 2, 1)).to(
        device=ref_p.device, dtype=ref_p.dtype
    )
    return True


def _apply_freeze_qwen_vision_preserve_lora(s2_model: SpatialV2Stage2Model) -> None:
    """Freeze all base Qwen3.5 vision encoder/merger weights while preserving trainable Vision LoRA adapters."""
    s2_model.freeze_qwen_vision = True
    visual = s2_model.lm.model.visual
    visual.requires_grad_(False)
    for mod in visual.modules():
        if hasattr(mod, "lora_a") and hasattr(mod, "lora_b"):
            mod.lora_a.requires_grad_(True)
            mod.lora_b.requires_grad_(True)
            if hasattr(mod, "base"):
                mod.base.requires_grad_(False)


def gather_s2_fsdp2_state_dict(policy: "SpatialV2NavPolicy") -> Dict[str, torch.Tensor]:
    """Gather full unsharded CPU state dict of `policy.s2` across ALL FSDP2 ranks without deadlock."""
    from torch.distributed.checkpoint.state_dict import StateDictOptions, get_model_state_dict

    raw_sd = get_model_state_dict(
        policy.s2,
        options=StateDictOptions(full_state_dict=True, cpu_offload=True),
    )
    return {
        k: (v.full_tensor() if hasattr(v, "full_tensor") else v).detach().cpu().contiguous()
        for k, v in raw_sd.items()
    }


class SpatialV2NavPolicy(nn.Module):
    """Drop-in single-checkpoint Spatial-V2 Navigation VLA wrapper matching `work_nav_e2e_vla/`'s train & eval API."""

    def __init__(
        self,
        cfg: SpatialV2NavConfig,
        s2_model: SpatialV2Stage2Model,
        tokenizer: object,
    ) -> None:
        super().__init__()
        if cfg.proprio_mode != "none":
            raise ValueError(
                f"SpatialV2NavPolicy enforces strictly admissible --proprio-mode none; got {cfg.proprio_mode!r}"
            )
        if not isinstance(s2_model.nav_action_head, FactorizedNavActionHead):
            raise RuntimeError("SpatialV2NavPolicy requires an attached FactorizedNavActionHead on s2_model.")
        if bool(getattr(cfg, "stop_uses_polar_cond", False)):
            raise ValueError(
                "Spatial-V2 FactorizedNavActionHead computes stop_head(h) from the unconditioned hidden state; "
                "stop_uses_polar_cond=True cannot be honoured"
            )
        validate_stop_decision_config(cfg)
        if bool(cfg.use_rem_dist_head) != has_rem_dist_head(s2_model):
            raise RuntimeError(
                f"use_rem_dist_head={cfg.use_rem_dist_head} but nav_action_head.rem_dist_head is "
                f"{'present' if has_rem_dist_head(s2_model) else 'absent'}"
            )
        self.cfg = cfg
        self.s2 = s2_model
        self.tokenizer = tokenizer
        # Hook outputs live in a plain dict; the hook closures capture only this dict (plus a weakref to the head),
        # never `self`, so `del policy` frees the policy at once without cyclic GC.
        stash: Dict[str, Optional[torch.Tensor]] = {}
        self._hook_stash = stash
        head = s2_model.nav_action_head
        # Detached raw STOP logit (diagnostics / tests); the v4 loss uses `factorized_smoothed_stop_bce` on the output.
        self._hook_handles = [head.stop_head.register_forward_hook(_make_stash_hook(stash, "stop_logit_raw"))]
        if has_rem_dist_head(s2_model):
            # `h` (post out_norm, [B, 1, d]) is computed inside FactorizedNavActionHead.forward; the hook runs the
            # rem-dist MLP there, while the root FSDP2 group's parameters are unsharded.
            self._hook_handles.append(head.out_norm.register_forward_hook(_make_rem_dist_hook(stash, weakref.ref(head))))
        self.s2.enforce_gated_deltanet_fp32()
        # Preserve parameters already frozen by Spatial-V2 (e.g. frozen base Qwen ViT, Arm C stem, LoRA bases)
        self._initial_frozen_param_names: frozenset[str] = frozenset(
            name for name, p in self.s2.named_parameters() if not p.requires_grad
        )

    @property
    def lm(self) -> nn.Module:
        return self.s2.lm

    @property
    def nav_head(self) -> FactorizedNavActionHead:
        assert isinstance(self.s2.nav_action_head, FactorizedNavActionHead)
        return self.s2.nav_action_head

    @classmethod
    def from_sealed_bundle(
        cls,
        bundle_dir: str | Path,
        cfg: Optional[SpatialV2NavConfig] = None,
        device: str | torch.device = "cpu",
        param_dtype: Optional[torch.dtype] = None,
        gradient_checkpointing: bool = False,
        init_spatial_gate: float = 0.1,
        offline: bool = True,
        verify_sha256: bool = True,
    ) -> Tuple["SpatialV2NavPolicy", Dict[str, Any]]:
        """Cold-load any sealed Spatial-V2 bundle (unified or consolidated) and attach `FactorizedNavActionHead`."""
        bdir = Path(bundle_dir)
        s2_model, load_meta = cold_load_spatial_v2_model(
            bdir,
            device=device,
            param_dtype=param_dtype,
            gradient_checkpointing=gradient_checkpointing,
            offline=offline,
            verify_sha256=verify_sha256,
        )
        eff_cfg = cfg if cfg is not None else SpatialV2NavConfig(spatial_v2_bundle=str(bdir))
        eff_cfg.spatial_v2_bundle = str(bdir)
        eff_cfg.tiny = bool(s2_model.tiny)
        eff_cfg.proprio_mode = "none"
        eff_cfg.drop_prev_action = True
        eff_cfg.factorized_stop_head = True
        eff_cfg.subgoal_cond_move = True

        if eff_cfg.freeze_qwen_vision or bool(s2_model.freeze_qwen_vision):
            eff_cfg.freeze_qwen_vision = True
            _apply_freeze_qwen_vision_preserve_lora(s2_model)

        attached_new = attach_factorized_nav_head(
            s2_model,
            stop_threshold=eff_cfg.stop_threshold,
            native_spatial_conditioning=eff_cfg.native_spatial_conditioning,
            init_spatial_gate=init_spatial_gate,
            detach_backbone=eff_cfg.detach_backbone,
        )
        eff_cfg.nav_head_trained = bool(getattr(s2_model, "trained_subsystems", {}).get("vla", False)) and (
            not attached_new
        )
        validate_stop_decision_config(eff_cfg)
        if eff_cfg.use_rem_dist_head:
            attach_rem_dist_head(s2_model)
        elif has_rem_dist_head(s2_model):
            eff_cfg.use_rem_dist_head = True  # the sealed bundle already carries a trained rem-dist head

        # Configure serving early-exit layer & fast DeltaNet backend
        if eff_cfg.action_exit_layer is not None:
            max_tap = max(int(l) for l in s2_model.vla_head_cfg.tap_layers)
            if int(eff_cfg.action_exit_layer) < max_tap:
                raise ValueError(
                    f"action_exit_layer={eff_cfg.action_exit_layer} < max nav tap_layer={max_tap}"
                )
            s2_model.serving_cfg.action_exit_layer = int(eff_cfg.action_exit_layer)

        if eff_cfg.fast_deltanet_backend and eff_cfg.fast_deltanet_backend != "reference":
            patched = install_fast_deltanet_backend(
                s2_model.lm,
                backend=eff_cfg.fast_deltanet_backend,  # type: ignore[arg-type]
                chunk_size=s2_model.fast_deltanet_cfg.chunk_size,
            )
            s2_model.fast_deltanet_cfg.backend = eff_cfg.fast_deltanet_backend  # type: ignore[assignment]
            s2_model.fast_deltanet_layers_patched = patched

        tokenizer = _load_bundle_tokenizer(
            bdir,
            vocab_size=int(s2_model.lm.config.text_config.vocab_size),
            allow_surrogate=bool(s2_model.tiny),
        )
        policy = cls(cfg=eff_cfg, s2_model=s2_model, tokenizer=tokenizer)
        load_meta["attached_new_nav_head"] = attached_new
        return policy, load_meta

    @classmethod
    def from_state_dict(
        cls,
        s2_cfg_dict: Dict[str, Any],
        nav_cfg: SpatialV2NavConfig,
        tokenizer: object,
        state_dict: Dict[str, torch.Tensor],
        device: str | torch.device = "cpu",
        param_dtype: Optional[torch.dtype] = None,
    ) -> "SpatialV2NavPolicy":
        """Build an in-memory reference `SpatialV2NavPolicy` directly from a gathered state dict (zero disk reads)."""
        s2_model = _build_s2_from_config_dict(
            s2_cfg_dict,
            param_dtype=param_dtype,
            gradient_checkpointing=False,
        )
        s2_model.enforce_gated_deltanet_fp32()
        if any(k.startswith(REM_DIST_HEAD_PREFIX) for k in state_dict.keys()):
            attach_rem_dist_head(s2_model)
        s2_model.load_state_dict(state_dict, strict=True)
        s2_model.optimizer_steps = int(s2_cfg_dict.get("optimizer_steps", 0))
        if isinstance(s2_cfg_dict.get("trained_subsystems"), dict):
            s2_model.trained_subsystems = {k: bool(v) for k, v in s2_cfg_dict["trained_subsystems"].items()}
        if param_dtype is not None:
            s2_model = s2_model.to(device=device, dtype=param_dtype)
        else:
            s2_model = s2_model.to(device=device)
        if s2_model.scale_donor.log_gamma_donor is not None:
            s2_model.scale_donor.log_gamma_donor.data = s2_model.scale_donor.log_gamma_donor.data.float()
        s2_model.enforce_gated_deltanet_fp32()
        lm_layers = s2_model.lm.model.language_model.layers
        exp_cnt = 3 * sum(1 for lyr in lm_layers if getattr(lyr, "linear_attn", None) is not None)
        verify_gated_deltanet_fp32(s2_model, expected_count=exp_cnt)

        cfg = copy.deepcopy(nav_cfg)
        s2_model.nav_v1_cfg.stop_threshold = float(cfg.stop_threshold)
        assert isinstance(s2_model.nav_action_head, FactorizedNavActionHead)
        s2_model.nav_action_head.nav_cfg.stop_threshold = float(cfg.stop_threshold)

        policy = cls(cfg=cfg, s2_model=s2_model, tokenizer=tokenizer)
        if cfg.action_exit_layer is not None:
            policy.set_action_exit_layer(int(cfg.action_exit_layer))
        if cfg.fast_deltanet_backend != "reference":
            policy.set_fast_deltanet_backend(cfg.fast_deltanet_backend)  # type: ignore[arg-type]
        return policy

    @classmethod
    def load_bundle(
        cls,
        bundle_dir: str | Path,
        device: str | torch.device = "cpu",
        param_dtype: Optional[torch.dtype] = None,
        fast_deltanet_backend: Optional[DeltaNetBackend] = None,
        action_exit_layer: Optional[int] = None,
        offline: bool = True,
        verify_sha256: bool = True,
        allow_untrained_nav_head: bool = False,
    ) -> Tuple["SpatialV2NavPolicy", Dict[str, Any]]:
        """Cold-load a trained Spatial-V2 Nav-VLA consolidated/unified bundle offline with fail-closed eval guard."""
        bdir = Path(bundle_dir)
        s2_model, load_meta = cold_load_spatial_v2_model(
            bdir,
            device=device,
            param_dtype=param_dtype,
            gradient_checkpointing=False,
            offline=offline,
            verify_sha256=verify_sha256,
        )

        raw_bcfg: Dict[str, Any] = {}
        bridge_cfg_path = bdir / "nav_bridge_config.json"
        if bridge_cfg_path.is_file():
            raw_bcfg = json.loads(bridge_cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw_bcfg.get("da3_size_hw"), list):
                raw_bcfg["da3_size_hw"] = tuple(int(x) for x in raw_bcfg["da3_size_hw"])
            known_fields = set(SpatialV2NavConfig.__dataclass_fields__.keys())
            cfg = SpatialV2NavConfig(**{k: v for k, v in raw_bcfg.items() if k in known_fields})
        else:
            # No bridge config: the calibrated-threshold provenance comes from model_config.json (update_bundle_stop_threshold).
            mcfg_file = bdir / "model_config.json"
            mcfg_raw = json.loads(mcfg_file.read_text(encoding="utf-8")) if mcfg_file.is_file() else {}
            cfg = SpatialV2NavConfig(
                spatial_v2_bundle=str(bdir),
                stop_threshold=float(getattr(s2_model.nav_v1_cfg, "stop_threshold", 0.5)),
                stop_threshold_explicit=isinstance(mcfg_raw, dict) and mcfg_raw.get("stop_threshold_explicit") is True,
                native_spatial_conditioning=bool(getattr(s2_model.nav_v1_cfg, "native_spatial_conditioning", True)),
                action_exit_layer=getattr(s2_model.serving_cfg, "action_exit_layer", 24),
                fast_deltanet_backend=str(getattr(s2_model.fast_deltanet_cfg, "backend", "reference")),
                freeze_qwen_vision=bool(s2_model.freeze_qwen_vision),
                tiny=bool(s2_model.tiny),
            )

        has_nav_head_weights = bool(load_meta.get("has_nav_head_weights", False)) and isinstance(
            s2_model.nav_action_head, FactorizedNavActionHead
        )
        model_cfg = load_meta.get("model_config", {})
        has_subsys_field = isinstance(model_cfg, dict) and isinstance(model_cfg.get("trained_subsystems"), dict)
        vla_trained = bool(getattr(s2_model, "trained_subsystems", {}).get("vla", False))
        bridge_nav_flag = raw_bcfg.get("nav_head_trained", None) if bridge_cfg_path.is_file() else None
        if has_subsys_field:
            nav_head_trained = has_nav_head_weights and vla_trained and (bridge_nav_flag is not False)
        else:
            nav_head_trained = has_nav_head_weights and (
                (bridge_nav_flag is True) or (int(model_cfg.get("optimizer_steps", 0)) > 0)
            )

        # Fail closed on QA-only bundles (missing nav_action_head.*) or untrained nav heads unless explicitly allowed for unit tests
        if not has_nav_head_weights:
            if not allow_untrained_nav_head:
                raise RuntimeError(
                    f"Refusing to evaluate Spatial-V2 bundle at {bdir}: bundle has no trained "
                    f"FactorizedNavActionHead (vla_head_mode={getattr(s2_model, 'vla_head_mode', None)!r}, "
                    "missing nav_action_head.* weights). Train a navigation checkpoint via train_nav_vla.py "
                    "first, or pass unit-test-only allow_untrained_nav_head=True."
                )
            attach_factorized_nav_head(
                s2_model,
                stop_threshold=cfg.stop_threshold,
                native_spatial_conditioning=cfg.native_spatial_conditioning,
                init_spatial_gate=0.1,
                detach_backbone=cfg.detach_backbone,
            )
        elif not nav_head_trained and not allow_untrained_nav_head:
            raise RuntimeError(
                f"Refusing to evaluate Spatial-V2 bundle at {bdir}: FactorizedNavActionHead is untrained "
                f"(nav_head_trained={nav_head_trained}, trained_subsystems['vla']={vla_trained}, "
                f"optimizer_steps={getattr(s2_model, 'optimizer_steps', 0)}). Train via train_nav_vla.py "
                "first, or pass unit-test-only allow_untrained_nav_head=True."
            )

        cfg.nav_head_trained = bool(nav_head_trained)

        # v4 rem-dist head: the weights decide; a bridge config that disagrees with them fails closed.
        weights_have_rem = has_rem_dist_head(s2_model)
        if not has_nav_head_weights and cfg.use_rem_dist_head:
            attach_rem_dist_head(s2_model)  # unit-test-only untrained head
            weights_have_rem = True
        if bridge_cfg_path.is_file() and "use_rem_dist_head" in raw_bcfg and bool(raw_bcfg["use_rem_dist_head"]) != weights_have_rem:
            raise RuntimeError(
                f"Spatial-V2 bundle {bdir}: nav_bridge_config use_rem_dist_head={raw_bcfg['use_rem_dist_head']} "
                f"but weights {'carry' if weights_have_rem else 'lack'} nav_action_head.rem_dist_head.*"
            )
        cfg.use_rem_dist_head = bool(weights_have_rem)

        # Sync stop_threshold if model_config.json was updated by calibrate_and_overfit_v3.py
        if not bridge_cfg_path.is_file():
            cfg.stop_threshold = float(s2_model.nav_v1_cfg.stop_threshold)
        else:
            s2_model.nav_v1_cfg.stop_threshold = float(cfg.stop_threshold)
            assert isinstance(s2_model.nav_action_head, FactorizedNavActionHead)
            s2_model.nav_action_head.nav_cfg.stop_threshold = float(cfg.stop_threshold)

        tokenizer = _load_bundle_tokenizer(
            bdir,
            vocab_size=int(s2_model.lm.config.text_config.vocab_size),
            allow_surrogate=bool(s2_model.tiny),
        )
        policy = cls(cfg=cfg, s2_model=s2_model, tokenizer=tokenizer)

        if action_exit_layer is not None:
            policy.set_action_exit_layer(int(action_exit_layer))
        elif cfg.action_exit_layer is not None:
            policy.set_action_exit_layer(int(cfg.action_exit_layer))

        if fast_deltanet_backend is not None:
            policy.set_fast_deltanet_backend(fast_deltanet_backend)
        elif cfg.fast_deltanet_backend != "reference":
            policy.set_fast_deltanet_backend(cfg.fast_deltanet_backend)  # type: ignore[arg-type]

        load_meta["arm"] = cfg.arm_name
        load_meta["nav_head_trained"] = bool(nav_head_trained)
        load_meta["bridge_config"] = asdict(cfg)
        return policy, load_meta

    @classmethod
    def load_for_eval(
        cls,
        bundle_dir: str | Path,
        device: str | torch.device = "cpu",
        param_dtype: Optional[torch.dtype] = None,
        fast_deltanet_backend: Optional[DeltaNetBackend] = None,
        action_exit_layer: Optional[int] = None,
        offline: bool = True,
        verify_sha256: bool = True,
        allow_untrained_nav_head: bool = False,
    ) -> Tuple["SpatialV2NavPolicy", Dict[str, Any]]:
        """Fail-closed evaluation loader requiring a trained `FactorizedNavActionHead` (`nav_head_trained=True`)."""
        return cls.load_bundle(
            bundle_dir=bundle_dir,
            device=device,
            param_dtype=param_dtype,
            fast_deltanet_backend=fast_deltanet_backend,
            action_exit_layer=action_exit_layer,
            offline=offline,
            verify_sha256=verify_sha256,
            allow_untrained_nav_head=allow_untrained_nav_head,
        )

    def set_fast_deltanet_backend(self, backend: DeltaNetBackend) -> int:
        patched = install_fast_deltanet_backend(
            self.s2.lm,
            backend=backend,
            chunk_size=self.s2.fast_deltanet_cfg.chunk_size,
        )
        self.s2.fast_deltanet_cfg.backend = backend
        self.s2.fast_deltanet_layers_patched = patched
        self.cfg.fast_deltanet_backend = str(backend)
        return patched

    def set_action_exit_layer(self, layer: Optional[int]) -> None:
        if layer is not None:
            max_tap = max(int(l) for l in self.s2.vla_head_cfg.tap_layers)
            if int(layer) < max_tap:
                raise ValueError(f"action_exit_layer={layer} < max nav tap_layer={max_tap}")
            self.s2.serving_cfg.action_exit_layer = int(layer)
            self.cfg.action_exit_layer = int(layer)
        else:
            self.s2.serving_cfg.action_exit_layer = None
            self.cfg.action_exit_layer = None

    def enforce_gated_deltanet_fp32(self) -> int:
        self.s2.enforce_gated_deltanet_fp32()
        return len(collect_fp32_dtype_manifest(self.s2))

    def verify_fp32_deltanet(
        self,
        expected_count: Optional[int] = EXPECTED_DELTANET_FP32_COUNT,
    ) -> Tuple[int, List[str]]:
        return verify_gated_deltanet_fp32(self.s2, expected_count=expected_count)

    def to(self, *args, **kwargs) -> "SpatialV2NavPolicy":  # type: ignore[override]
        self.s2.to(*args, **kwargs)
        return self

    def bfloat16(self) -> "SpatialV2NavPolicy":  # type: ignore[override]
        self.s2.bfloat16()
        return self

    def apply_fsdp2(
        self,
        mesh: Optional[object] = None,
        reshard_after_forward: bool = True,
    ) -> Dict[str, int]:
        """Shard `self.s2` via Spatial-V2's uniform-dtype FP32/BF16 FSDP2 helper."""
        return apply_fsdp2_mixed_precision(
            self.s2,
            mesh=mesh,
            reshard_after_forward=reshard_after_forward,
        )

    def set_trainable_scope(
        self,
        scope: str = "full",
        freeze_qwen_vision: Optional[bool] = None,
    ) -> Dict[str, int]:
        """Configure trainable parameters cleanly for Orchard 4x H100 `full` FT, `top_taps`, or `head_only`.

        Preserves ALL previously frozen base parameters (frozen Arm C stem blocks, LoRA base weights,
        and frozen base Qwen3.5 ViT/merger when `freeze_qwen_vision` is active on either the bundle or
        CLI) while freezing unused Stage-2 QA/SF2/aux-tap heads (`tap_pose_heads`, `tap_depth_heads`,
        `tap_cam_projs`, `sf2_loss`, `front_sf2_probe`, `scale_donor`, `lm_head`, `layers[max_tap:]`).
        """
        max_tap = max(int(l) for l in self.s2.vla_head_cfg.tap_layers)
        lm_text = self.s2.lm.model.language_model
        eff_freeze_vision = (
            bool(self.s2.freeze_qwen_vision)
            or bool(self.cfg.freeze_qwen_vision)
            or (bool(freeze_qwen_vision) if freeze_qwen_vision is not None else False)
        )
        if eff_freeze_vision:
            self.cfg.freeze_qwen_vision = True
            self.s2.freeze_qwen_vision = True

        if scope == "full":
            for name, p in self.s2.named_parameters():
                p.requires_grad = name not in self._initial_frozen_param_names
            # Respect any frozen LoRA base weights installed by Spatial-V2 (Arm C / Qwen Vision LoRA)
            for mod in self.s2.modules():
                if hasattr(mod, "base") and (hasattr(mod, "lora_a") or hasattr(mod, "lora_A")):
                    mod.base.requires_grad_(False)
            # Freeze unused Stage-2 QA / SF2 / aux-tap heads not in the navigation forward graph
            for attr in ("tap_pose_heads", "tap_depth_heads", "tap_cam_projs", "sf2_loss", "front_sf2_probe", "scale_donor"):
                sub = getattr(self.s2, attr, None)
                if sub is not None:
                    sub.requires_grad_(False)
            for idx in range(max_tap, len(lm_text.layers)):
                lm_text.layers[idx].requires_grad_(False)
            lm_text.norm.requires_grad_(False)
            if hasattr(self.s2.lm, "lm_head"):
                self.s2.lm.lm_head.requires_grad_(False)
            # Ensure core nav geometry + slots + micro_grounder + nav_action_head are trainable
            self.nav_head.requires_grad_(True)
            self.s2.slot_cross_attns.requires_grad_(True)
            if self.s2.micro_grounder is not None:
                self.s2.micro_grounder.requires_grad_(True)
            if hasattr(self.s2.frontend, "geo_slots") and self.s2.frontend.geo_slots is not None:
                self.s2.frontend.geo_slots.requires_grad_(True)
            if hasattr(self.s2.frontend, "depth_head") and self.s2.frontend.depth_head is not None:
                self.s2.frontend.depth_head.requires_grad_(True)
            if hasattr(self.s2.frontend, "pose_head") and self.s2.frontend.pose_head is not None:
                self.s2.frontend.pose_head.requires_grad_(True)
            if eff_freeze_vision:
                _apply_freeze_qwen_vision_preserve_lora(self.s2)
        elif scope == "top_taps":
            for p in self.s2.parameters():
                p.requires_grad = False
            if hasattr(self.s2.lm.model.visual, "merger"):
                if eff_freeze_vision:
                    for mod in self.s2.lm.model.visual.merger.modules():
                        if hasattr(mod, "lora_a") and hasattr(mod, "lora_b"):
                            mod.lora_a.requires_grad_(True)
                            mod.lora_b.requires_grad_(True)
                else:
                    self.s2.lm.model.visual.merger.requires_grad_(True)
                    for mod in self.s2.lm.model.visual.merger.modules():
                        if hasattr(mod, "base") and (hasattr(mod, "lora_a") or hasattr(mod, "lora_A")):
                            mod.base.requires_grad_(False)
            for lid in self.s2.vla_head_cfg.tap_layers:
                for idx in (int(lid) - 2, int(lid) - 1):
                    if 0 <= idx < len(lm_text.layers):
                        lm_text.layers[idx].requires_grad_(True)
            self.s2.slot_cross_attns.requires_grad_(True)
            if self.s2.micro_grounder is not None:
                self.s2.micro_grounder.requires_grad_(True)
            if hasattr(self.s2.frontend, "geo_slots") and self.s2.frontend.geo_slots is not None:
                self.s2.frontend.geo_slots.requires_grad_(True)
            if hasattr(self.s2.frontend, "depth_head") and self.s2.frontend.depth_head is not None:
                self.s2.frontend.depth_head.requires_grad_(True)
            self.nav_head.requires_grad_(True)
        elif scope == "head_only":
            for p in self.s2.parameters():
                p.requires_grad = False
            self.nav_head.requires_grad_(True)
        else:
            raise ValueError(f"Unknown trainable scope: {scope!r}")

        total = sum(p.numel() for p in self.s2.parameters())
        trainable = sum(p.numel() for p in self.s2.parameters() if p.requires_grad)
        return {"total_params": total, "trainable_params": trainable}

    def build_optimizer_param_groups(
        self,
        lm_lr: float = 1.5e-5,
        frontend_lr: float = 5e-5,
        head_lr: float = 2e-4,
        weight_decay: float = 0.01,
    ) -> List[Dict[str, object]]:
        """Build Spatial-V2 optimizer param groups separating LM, Arm C frontend, and nav/slot heads."""
        return self.s2.build_param_groups(
            lm_lr=lm_lr,
            frontend_lr=frontend_lr,
            head_lr=head_lr,
            weight_decay=weight_decay,
        )

    def tokenize_instructions(
        self,
        instructions: Sequence[str],
        device: torch.device,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        prompts = [f"Navigate: {ins.strip()}\nAction:" for ins in instructions]
        if isinstance(self.tokenizer, _SurrogateHashTokenizer):
            ids, mask = self.tokenizer.encode_batch(prompts, max_length=self.cfg.max_text_tokens)
            return ids.to(device), mask.to(device)
        enc = self.tokenizer(
            prompts,
            return_tensors="pt",
            padding=True,
            truncation=True,
            max_length=self.cfg.max_text_tokens,
        )
        return enc["input_ids"].to(device), enc["attention_mask"].to(device).bool()

    def forward(
        self,
        rgb_history: torch.Tensor,
        frame_mask: torch.Tensor,
        instructions: Sequence[str],
        proprio: Optional[torch.Tensor] = None,
        action_gt: Optional[torch.Tensor] = None,
        aux_polar_gt: Optional[torch.Tensor] = None,
        polar_valid: Optional[torch.Tensor] = None,
        aux_polar_weight: Optional[float] = None,
        action_class_weights: Optional[torch.Tensor] = None,
        return_s2_out: bool = False,
        stop_target: Optional[torch.Tensor] = None,
        rem_dist_gt: Optional[torch.Tensor] = None,
        rem_dist_valid: Optional[torch.Tensor] = None,
    ) -> Dict[str, object]:
        """Single-checkpoint forward pass over causal `[B, K, 3, H, W]` RGB history + instruction text.

        Completely ignores `proprio` (enforcing `--proprio-mode none` and zero `prev_action`).
        """
        _ = proprio  # Deliberately unused: strictly admissible vision + language + native SE(3) geometry
        device = next(self.s2.parameters()).device
        vis_mod = self.s2.lm.model.visual
        out_dtype = (
            vis_mod.patch_embed.proj.weight.dtype
            if hasattr(vis_mod, "patch_embed")
            else self.s2.lm.model.language_model.embed_tokens.weight.dtype
        )

        # 1. Right-align valid frames into fixed configured `history_frames` (NO rank-local trimming!)
        #    so `pmap_cam[:, -1]` is ALWAYS exact `step_t` and all FSDP2 ranks share identical shapes.
        rgb_dev = rgb_history.to(device=device)
        fmask_dev = frame_mask.to(device=device, dtype=torch.bool)
        aligned_rgb, aligned_mask, timestamps = right_align_valid_history(
            rgb_dev,
            fmask_dev,
            trim_leading_all_false=False,
            fixed_history_len=int(self.cfg.history_frames),
        )
        rgb_qwen, rgb_da3 = preprocess_rgb_for_spatial_v2(
            aligned_rgb,
            valid=aligned_mask,
            out_dtype=out_dtype,
            target_image_size=self.cfg.image_size,
            da3_size_hw=self.cfg.da3_size_hw,
        )

        # 2. Tokenize verified prompt-only navigation instructions (zero gold action/answer tokens; P0.5 prompt mask)
        input_ids, text_mask = self.tokenize_instructions(instructions, device=device)

        # 3. Single-checkpoint end-to-end forward through Qwen3.5 + Arm C + QMG + SE(3) slots + FactorizedNavActionHead
        # IMPORTANT: call `self.s2(...)` (NEVER `self.s2.forward(...)`) so FSDP2 root pre-forward unshard hooks fire!
        eff_exit = None if self.training else self.cfg.action_exit_layer
        self._hook_stash.clear()
        s2_out = self.s2(
            rgb_qwen=rgb_qwen,
            rgb_da3=rgb_da3,
            input_ids=input_ids,
            attention_mask=text_mask.long(),
            prompt_attention_mask=text_mask,
            labels=None,
            timestamps=timestamps,
            view_mask=aligned_mask,
            batch=None,
            return_logits=False,
            return_action_distribution=True,
            allow_full_prompt_slots=True,  # Explicit opt-in: verified instruction-only prompt (zero gold tokens)
            action_exit_layer=eff_exit,
            run_aux_tap_heads=False,
        )
        assert not isinstance(s2_out, tuple)
        dist_out = s2_out.action_distribution
        assert dist_out is not None and dist_out.nav_logits is not None and dist_out.nav_polar_subgoal is not None

        nav_logits = dist_out.nav_logits.float()            # [B, 4] exact factorized log-probabilities
        nav_polar_s2 = dist_out.nav_polar_subgoal.float()   # [B, 3] [sin, cos, log1p(r)]
        aux_polar = s2_to_nav_dataset_polar(nav_polar_s2)   # [B, 3] [log1p(r), sin, cos]
        stop_logit, move_logits = decompose_factorized_nav_logits(nav_logits)
        raw_stop = self._hook_stash.pop("stop_logit_raw", None)
        rem_buf = self._hook_stash.pop("rem_dist", None)
        self._hook_stash.clear()
        rem_dist_log = rem_buf.float() if rem_buf is not None else None
        if self.cfg.use_rem_dist_head and rem_dist_log is None:
            raise RuntimeError("use_rem_dist_head=True but the rem-dist hook produced no output")
        # Detached raw FP32 STOP logit (the decomposed `stop_logit` saturates near 16.1 once logsigmoid(s) > -1e-7).
        stop_logit_raw = raw_stop.float().reshape(-1) if raw_stop is not None else None
        if stop_logit_raw is None or stop_logit_raw.shape != stop_logit.shape:
            raise RuntimeError(
                f"stop_head hook produced {None if raw_stop is None else tuple(raw_stop.shape)}, "
                f"expected a raw STOP logit of shape {tuple(stop_logit.shape)}"
            )

        result: Dict[str, object] = {
            "action_logits": nav_logits,
            "nav_logits": nav_logits,
            "stop_logit": stop_logit,
            "stop_logit_raw": stop_logit_raw,
            "move_logits": move_logits,
            "aux_polar": aux_polar,
            "pred_rem_dist_log": rem_dist_log,
            "pred_rem_dist_m": rem_dist_log_to_m(rem_dist_log) if rem_dist_log is not None else None,
            "nav_polar_subgoal": nav_polar_s2,
            "text_len": int(input_ids.shape[1]),
            "aligned_history_len": int(aligned_rgb.shape[1]),
        }
        if return_s2_out:
            result["s2_out"] = s2_out

        # 4. Compute exact factorized navigation loss + masked auxiliary polar subgoal loss
        if action_gt is not None:
            action_gt_dev = action_gt.to(device=device, dtype=torch.long)
            stop_eps = float(self.cfg.stop_label_smoothing)
            v4_stop = float(self.cfg.stop_radius_m) > 0.0 or stop_eps > 0.0
            if not v4_stop:
                # v3: exact factorized NLL on the joint log-probabilities
                per_sample_nll = F.nll_loss(nav_logits, action_gt_dev, reduction="none")
                if action_class_weights is not None:
                    w_dev = action_class_weights.to(device=device, dtype=torch.float32)
                    action_loss = (per_sample_nll * w_dev[action_gt_dev]).mean()
                else:
                    action_loss = per_sample_nll.mean()

                # Diagnostic decomposition matching N1_v3 logs
                with torch.no_grad():
                    is_stop_gt = (action_gt_dev == 0).float()
                    stop_loss = F.binary_cross_entropy_with_logits(stop_logit.detach(), is_stop_gt)
                    non_stop = action_gt_dev != 0
                    if bool(non_stop.any().item()):
                        move_loss = F.nll_loss(move_logits[non_stop].detach(), action_gt_dev[non_stop] - 1)
                    else:
                        move_loss = torch.zeros((), device=device, dtype=torch.float32)
            else:
                # v4: (soft, label-smoothed) STOP BCE + 3-way move NLL on every non-terminal frame (exact expert move
                # labels are kept on soft-STOP frames within stop_radius_m).
                if action_class_weights is not None:
                    raise ValueError("action_class_weights are not supported with the v4 STOP loss")
                is_stop_gt = (action_gt_dev == 0).float()
                if stop_target is not None and float(self.cfg.stop_radius_m) > 0.0:
                    is_stop_gt = stop_target.to(device=device, dtype=torch.float32)
                # Clamp-free exact STOP BCE + move log-probs (gradient sigmoid(s) - t even at s = +20)
                stop_loss, move_log_probs_exact = factorized_smoothed_stop_bce(nav_logits, is_stop_gt, stop_eps)
                result["move_log_probs_exact"] = move_log_probs_exact
                non_stop = action_gt_dev != 0
                if bool(non_stop.any().item()):
                    move_loss = F.nll_loss(move_log_probs_exact[non_stop], action_gt_dev[non_stop] - 1)
                else:
                    move_loss = torch.zeros((), device=device, dtype=torch.float32)
                action_loss = stop_loss + move_loss

            w_polar = self.cfg.aux_polar_weight if aux_polar_weight is None else float(aux_polar_weight)
            if self.cfg.use_aux_polar and aux_polar_gt is not None and w_polar > 0.0:
                s2_polar_gt = nav_dataset_to_s2_polar(aux_polar_gt.to(device=device, dtype=torch.float32))
                per_elem = F.smooth_l1_loss(
                    nav_polar_s2,
                    s2_polar_gt,
                    reduction="none",
                    beta=0.25,
                ).mean(dim=-1)
                if polar_valid is not None:
                    pv = polar_valid.to(device=device, dtype=torch.float32)
                    polar_loss = (per_elem * pv).sum() / pv.sum().clamp(min=1.0)
                else:
                    polar_loss = per_elem.mean()
                total_loss = action_loss + w_polar * polar_loss
            else:
                polar_loss = torch.zeros((), device=device, dtype=torch.float32)
                total_loss = action_loss

            w_rem = float(self.cfg.rem_dist_weight)
            if rem_dist_log is not None and rem_dist_gt is not None and w_rem > 0.0:
                rem_loss = masked_rem_dist_loss(rem_dist_log, rem_dist_gt, rem_dist_valid)
                total_loss = total_loss + w_rem * rem_loss
            else:
                rem_loss = torch.zeros((), device=device, dtype=torch.float32)

            result["loss"] = total_loss
            result["action_loss"] = action_loss
            result["stop_loss"] = stop_loss
            result["move_loss"] = move_loss
            result["polar_loss"] = polar_loss
            result["rem_dist_loss"] = rem_loss

        return result

    @torch.no_grad()
    def act_step_cached(
        self,
        rgb_hwc: np.ndarray,
        instruction: str,
        proprio_cur: np.ndarray,
        episode_cache: Dict[str, object],
        temperature: float = 0.0,
    ) -> Dict[str, object]:
        """Batch-1 causal closed-loop action selection using `4-global + 4-recent` window and early exit."""
        _ = proprio_cur  # Admissible vision+language+native-geometry only (`--proprio-mode none`)
        device = next(self.s2.parameters()).device
        rgb_t = torch.from_numpy(np.ascontiguousarray(rgb_hwc)).permute(2, 0, 1).contiguous()  # [3, H, W] uint8

        rgb_list: List[torch.Tensor] = episode_cache.setdefault("rgb_frames", [])  # type: ignore[assignment]
        rgb_list.append(rgb_t)
        step_t = len(rgb_list) - 1
        hist_idxs = select_causal_history_indices(
            step_t,
            self.cfg.history_frames,
            mode=self.cfg.history_mode,
        )
        k_valid = len(hist_idxs)

        rgb_hist = torch.stack([rgb_list[i] for i in hist_idxs], dim=0).unsqueeze(0).to(device=device)  # [1, k_valid, 3, H, W]
        fmask = torch.ones((1, k_valid), device=device, dtype=torch.bool)

        out = self.forward(
            rgb_history=rgb_hist,
            frame_mask=fmask,
            instructions=[instruction],
            proprio=None,
        )
        nav_logits = out["action_logits"].float()[0]  # type: ignore[index]
        stop_logit_0 = out["stop_logit"].float()[0]   # type: ignore[index]
        move_logits_0 = out["move_logits"].float()[0] # type: ignore[index]

        stop_prob = float(torch.sigmoid(stop_logit_0).item())
        rem_m_t = out.get("pred_rem_dist_m")
        pred_rem_dist_m = float(rem_m_t.float()[0].item()) if rem_m_t is not None else None  # type: ignore[union-attr]
        move_probs = F.softmax(move_logits_0, dim=-1)
        probs = torch.cat(
            [torch.tensor([stop_prob], device=move_probs.device, dtype=torch.float32), (1.0 - stop_prob) * move_probs],
            dim=0,
        )
        if temperature > 0.0:
            action_id = int(torch.multinomial(F.softmax(nav_logits / temperature, dim=-1), num_samples=1).item())
        else:
            if decide_stop(
                stop_prob,
                pred_rem_dist_m,
                str(self.cfg.stop_decision_mode),
                float(self.cfg.stop_threshold),
                float(self.cfg.stop_rem_dist_m),
            ):
                action_id = 0
            else:
                action_id = 1 + int(torch.argmax(move_logits_0).item())

        aux_polar = out["aux_polar"]
        polar_list = aux_polar.float()[0].cpu().tolist() if aux_polar is not None else None  # type: ignore[union-attr]
        return {
            "action_id": action_id,
            "stop_prob": stop_prob,
            "action_probs": probs.cpu().tolist(),
            "action_logits": nav_logits.cpu().tolist(),
            "aux_polar": polar_list,
            "pred_rem_dist_m": pred_rem_dist_m,
            "history_len": k_valid,
        }

    def export_consolidated_bundle(
        self,
        bundle_dir: str | Path,
        metrics: Optional[Dict[str, object]] = None,
        is_dist: bool = False,
        sharding: str = "none",
        rank: int = 0,
        extra_metadata: Optional[Dict[str, object]] = None,
        optimizer_steps: Optional[int] = None,
    ) -> Dict[str, object]:
        """Export one self-contained offline Spatial-V2 Nav-VLA bundle (must be called on ALL ranks under FSDP2!)."""
        self.s2.nav_v1_cfg.stop_threshold = float(self.cfg.stop_threshold)
        self.s2.serving_cfg.action_exit_layer = self.cfg.action_exit_layer
        self.s2.fast_deltanet_cfg.backend = self.cfg.fast_deltanet_backend  # type: ignore[assignment]
        self.cfg.freeze_qwen_vision = bool(self.cfg.freeze_qwen_vision or self.s2.freeze_qwen_vision)
        self.cfg.nav_head_trained = bool(getattr(self.s2, "trained_subsystems", {}).get("vla", False))

        hf_tok = None if isinstance(self.tokenizer, _SurrogateHashTokenizer) else self.tokenizer
        export_info = _export_s2_consolidated_bundle(
            bundle_dir=bundle_dir,
            model=self.s2,
            tokenizer=hf_tok,
            metrics=metrics,
            is_dist=is_dist,
            sharding=sharding,
            rank=rank,
            extra_metadata=extra_metadata,
            optimizer_steps=optimizer_steps,
        )

        if is_dist and rank != 0:
            return export_info

        out_dir = Path(bundle_dir)
        bridge_cfg = asdict(self.cfg)
        if isinstance(bridge_cfg.get("da3_size_hw"), tuple):
            bridge_cfg["da3_size_hw"] = list(bridge_cfg["da3_size_hw"])
        bridge_cfg["requires_teacher_files"] = False
        # Explicit DA3-metric + storage-dtype provenance (FP32 master weights on disk; BF16 is only a compute dtype).
        storage_meta = stamp_export_metadata(out_dir)
        bridge_cfg.update(storage_meta)
        export_info.update(storage_meta)
        _atomic_write_text(out_dir / "nav_bridge_config.json", json.dumps(bridge_cfg, indent=2) + "\n")

        if isinstance(self.tokenizer, _SurrogateHashTokenizer):
            tok_dir = out_dir / "tokenizer"
            tok_dir.mkdir(parents=True, exist_ok=True)
            (tok_dir / "surrogate_vocab.json").write_text(
                json.dumps({"vocab_size": int(self.tokenizer.vocab_size)}) + "\n",
                encoding="utf-8",
            )

        weights_p = Path(str(export_info["weights_path"]))
        export_info["weights_bytes"] = weights_p.stat().st_size if weights_p.is_file() else 0
        export_info["bridge_config_path"] = str(out_dir / "nav_bridge_config.json")
        return export_info


_SAFETENSORS_DTYPE_NAMES = {
    "F64": "float64", "F32": "float32", "F16": "float16", "BF16": "bfloat16",
    "I64": "int64", "I32": "int32", "I16": "int16", "I8": "int8", "U8": "uint8", "BOOL": "bool",
}


def safetensors_storage_dtypes(weights_path: str | Path) -> Dict[str, int]:
    """Tensor count per on-disk dtype from a `.safetensors` header (reads the header only, no tensor data)."""
    with Path(weights_path).open("rb") as fh:
        n = int.from_bytes(fh.read(8), "little")
        header = json.loads(fh.read(n).decode("utf-8"))
    counts: Dict[str, int] = {}
    for k, v in header.items():
        if k == "__metadata__" or not isinstance(v, dict):
            continue
        name = _SAFETENSORS_DTYPE_NAMES.get(str(v.get("dtype")), str(v.get("dtype")).lower())
        counts[name] = counts.get(name, 0) + 1
    return counts


def safetensors_tensor_names(weights_path: str | Path) -> List[str]:
    """Tensor names from a `.safetensors` header (reads the header only, no tensor data)."""
    with Path(weights_path).open("rb") as fh:
        n = int.from_bytes(fh.read(8), "little")
        header = json.loads(fh.read(n).decode("utf-8"))
    return [k for k in header if k != "__metadata__"]


def summarize_storage_dtype(counts: Mapping[str, int]) -> str:
    """`"float32"` when every tensor shares one dtype, else `"mixed"` (the per-dtype counts sit beside it)."""
    names = [k for k, v in counts.items() if v > 0]
    return names[0] if len(names) == 1 else ("mixed" if names else "unknown")


def stamp_export_metadata(bundle_dir: str | Path, compute_dtype: Optional[str] = None) -> Dict[str, Any]:
    """Write explicit `da3_metric_exported=False` and the on-disk `weight_storage_dtype` into `model_config.json`.

    `weight_storage_dtype` is what `model_consolidated.safetensors` stores (FP32 master weights -> `"float32"`);
    `compute_dtype` is the dtype a reload casts to for inference/parity (BF16 on CUDA). The loader reads config fields
    by name and verifies only the weights sha256, so the added keys change no load path.
    """
    bdir = Path(bundle_dir)
    mcfg_p = bdir / "model_config.json"
    manifest_p = bdir / "dtype_manifest.json"
    weights_name = "model_consolidated.safetensors"
    if manifest_p.is_file():
        weights_name = str(json.loads(manifest_p.read_text(encoding="utf-8")).get("weights_file", weights_name))
    counts = safetensors_storage_dtypes(bdir / weights_name)
    metric_keys = [k for k in safetensors_tensor_names(bdir / weights_name) if "da3_metric" in k.lower()]
    if metric_keys:
        raise RuntimeError(
            f"{weights_name} carries {len(metric_keys)} DA3 metric-head tensors (e.g. {metric_keys[:3]}); "
            "refusing to stamp da3_metric_exported=False"
        )
    meta: Dict[str, Any] = {
        "da3_metric_exported": False,
        "weight_storage_dtype": summarize_storage_dtype(counts),
        "weight_storage_dtype_counts": counts,
    }
    if compute_dtype is not None:
        meta["compute_dtype"] = str(compute_dtype).replace("torch.", "")
    if mcfg_p.is_file():
        mcfg = json.loads(mcfg_p.read_text(encoding="utf-8"))
        mcfg.update(meta)
        _atomic_write_text(mcfg_p, json.dumps(mcfg, indent=2) + "\n")
    return meta


def update_bundle_stop_threshold(bundle_dir: str | Path, stop_threshold: float) -> Path:
    """Freeze a calibrated `stop_threshold` into EITHER a Spatial-V2 Nav bundle or legacy Qwen35NavPolicy bundle."""
    bdir = Path(bundle_dir)
    tau = float(stop_threshold)
    if is_spatial_v2_bundle(bdir):
        bcfg_p = bdir / "nav_bridge_config.json"
        if bcfg_p.is_file():
            bcfg = json.loads(bcfg_p.read_text(encoding="utf-8"))
            bcfg["stop_threshold"] = tau
            bcfg["stop_threshold_explicit"] = True
            bcfg_p.write_text(json.dumps(bcfg, indent=2) + "\n", encoding="utf-8")
        mcfg_p = bdir / "model_config.json"
        if mcfg_p.is_file():
            mcfg = json.loads(mcfg_p.read_text(encoding="utf-8"))
            if isinstance(mcfg.get("nav_v1_cfg"), dict):
                mcfg["nav_v1_cfg"]["stop_threshold"] = tau
            else:
                mcfg["nav_v1_cfg"] = {"factorized_stop": True, "native_spatial_conditioning": True, "stop_threshold": tau}
            # Calibration provenance also lives here: a bundle without nav_bridge_config.json reloads it from this file.
            mcfg["stop_threshold_explicit"] = True
            mcfg_p.write_text(json.dumps(mcfg, indent=2) + "\n", encoding="utf-8")
        return bcfg_p if bcfg_p.is_file() else mcfg_p

    cfg_path = bdir / "nav_policy_config.json"
    cfg_json = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg_json["stop_threshold"] = tau
    # A flat N0/N1 head then applies `p_stop >= tau` (the calibrated rule) instead of the v3 4-way argmax
    cfg_json["stop_threshold_explicit"] = True
    cfg_path.write_text(json.dumps(cfg_json, indent=2) + "\n", encoding="utf-8")
    return cfg_path


def load_any_nav_policy_bundle(
    bundle_dir: str | Path,
    device: str | torch.device = "cuda",
    param_dtype: torch.dtype = torch.bfloat16,
    fast_deltanet_backend: Optional[DeltaNetBackend] = None,
    action_exit_layer: Optional[int] = None,
    offline: bool = True,
    verify_sha256: bool = True,
    allow_untrained_nav_head: bool = False,
) -> Tuple[nn.Module, Dict[str, Any]]:
    """Auto-detect and cold-load either a Spatial-V2 Nav-VLA bundle or legacy `Qwen35NavPolicy` bundle offline."""
    if is_spatial_v2_bundle(bundle_dir):
        return SpatialV2NavPolicy.load_bundle(
            bundle_dir=bundle_dir,
            device=device,
            param_dtype=param_dtype,
            fast_deltanet_backend=fast_deltanet_backend,
            action_exit_layer=action_exit_layer,
            offline=offline,
            verify_sha256=verify_sha256,
            allow_untrained_nav_head=allow_untrained_nav_head,
        )
    return load_nav_policy_bundle(bundle_dir=bundle_dir, device=device, param_dtype=param_dtype)
