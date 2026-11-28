"""Exact Arm C (DA3 40-block ViT-G/14 + CameraDec + relative DualDPT + calibrated RoPE) loader.

Resolves G0 Blocker A:
  - Loads unmodified real Arm C pretrained weights with strict 100% expected-key verification and
    SHA256 manifest (zero silent fallback, NO compact dummy trunk substitution).
  - Supports explicit key-mapped loading of `train_arm_c.py`'s `trainable_state_dict` delta
    checkpoint (blocks 36..39, backbone norm, `cam_dec`, optional LoRA, and optional residual heads).
  - Keeps `da3_metric` strictly optional (`include_metric_teacher=False` by default) so the second
    Nested metric ViT is NEVER exported in the deployable student checkpoint.
  - Runs trainable tail blocks, `cam_dec`, and relative `DualDPT` with live differentiable tensors
    (ZERO `.detach()` on student paths) and supports strict causal streaming mode.
"""

from __future__ import annotations

import hashlib
import math
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F
from safetensors import safe_open

from .epi_adapter import RMSNorm

DEFAULT_DA3_DIR = "/scratch/jjyeung/geo_bakeoff_kit/assets/da3"
DEFAULT_DA3_CKPT = "/scratch/jjyeung/geo_bakeoff_kit/assets/da3/model.safetensors"
DEFAULT_DA3_SRC = (
    "/scratch/jjyeung/geo_bakeoff_kit/assets/da3-src/"
    "Depth-Anything-3-3d835ec1a5802d64a8b8b15f817a1ab54809bfe4/src"
)
DEFAULT_BAKEOFF_SITE = "/scratch/jjyeung/geo_bakeoff_kit/runtime/site"


def ensure_da3_importable() -> None:
    """Ensure local Depth-Anything-3 source is importable without silently falling back."""
    for p in (DEFAULT_DA3_SRC, DEFAULT_BAKEOFF_SITE):
        if Path(p).is_dir() and p not in sys.path:
            sys.path.insert(0, p)
    import depth_anything_3  # noqa: F401


def compute_file_sha256(path: str | Path, chunk_bytes: int = 8 * 1024 * 1024) -> str:
    """Compute streaming SHA256 digest of a checkpoint file."""
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while True:
            buf = f.read(chunk_bytes)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def compute_state_dict_sha256(state_dict: Dict[str, torch.Tensor]) -> str:
    """Compute deterministic SHA256 over sorted key names, shapes, dtypes, and tensor bytes."""
    h = hashlib.sha256()
    for k in sorted(state_dict.keys()):
        t = state_dict[k].detach().cpu().contiguous()
        h.update(k.encode("utf-8"))
        h.update(str(tuple(t.shape)).encode("utf-8"))
        h.update(str(t.dtype).encode("utf-8"))
        # View raw bytes safely across all dtypes (including bfloat16)
        h.update(t.view(torch.uint8).numpy().tobytes())
    return h.hexdigest()


class CalibratedPositionGetter:
    """2D RoPE patch coordinate generator calibrated to DA3's native FoV grid (`max_coord=27`)."""

    def __init__(self, max_coord: int = 27) -> None:
        self.max_coord = int(max_coord)
        self._cache: Dict[Tuple[int, int, int, torch.device], torch.Tensor] = {}

    def __call__(self, batch_size: int, height: int, width: int, device: torch.device) -> torch.Tensor:
        key = (height, width, self.max_coord, device)
        if key not in self._cache:
            if self.max_coord <= 0 or (height == self.max_coord + 1 and width == self.max_coord + 1):
                y = torch.arange(height, device=device)
                x = torch.arange(width, device=device)
            else:
                y = torch.linspace(0, self.max_coord, height, device=device).round().long()
                x = torch.linspace(0, self.max_coord, width, device=device).round().long()
            self._cache[key] = torch.cartesian_prod(y, x)
        return self._cache[key].reshape(1, height * width, 2).expand(batch_size, -1, -1).clone()


class ArmCLoRALinear(nn.Module):
    """LoRA wrapper matching `stage1a_arm_c.py` key names (`base`, `lora_a`, `lora_b`)."""

    def __init__(self, base: nn.Linear, rank: int = 16, alpha: float = 16.0) -> None:
        super().__init__()
        self.base = base
        for p in self.base.parameters():
            p.requires_grad_(False)
        self.rank = int(rank)
        self.scale = float(alpha) / float(max(rank, 1))
        self.lora_a = nn.Linear(base.in_features, self.rank, bias=False, dtype=base.weight.dtype, device=base.weight.device)
        self.lora_b = nn.Linear(self.rank, base.out_features, bias=False, dtype=base.weight.dtype, device=base.weight.device)
        nn.init.kaiming_uniform_(self.lora_a.weight, a=math.sqrt(5))
        nn.init.zeros_(self.lora_b.weight)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        out = self.base(x)
        delta = self.lora_b(self.lora_a(x.to(self.lora_a.weight.dtype))).to(out.dtype)
        return out + self.scale * delta


@dataclass
class ArmCLoadManifest:
    """Auditable verification manifest for Arm C pretrained + delta loading."""

    is_real_arm_c: bool
    trunk_mode: str
    rope_max_coord: int
    include_metric_teacher: bool
    base_path: Optional[str] = None
    base_sha256: Optional[str] = None
    expected_pretrained_keys: int = 0
    loaded_pretrained_keys: int = 0
    missing_pretrained_keys: List[str] = field(default_factory=list)
    unexpected_pretrained_keys: List[str] = field(default_factory=list)
    delta_path: Optional[str] = None
    delta_sha256: Optional[str] = None
    delta_format: Optional[str] = None
    delta_loaded_keys: List[str] = field(default_factory=list)
    delta_deferred_head_keys: List[str] = field(default_factory=list)
    delta_key_map: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ArmCTrunkOutput:
    """Live differentiable outputs from the Arm C multi-view trunk."""

    patch_tokens: torch.Tensor       # [B, N, H2*W2, d_cat]
    cam_tokens: torch.Tensor         # [B, N, d_cat]
    r_base: torch.Tensor             # [B, N, 3, 3] world->cam rotation (fp32)
    t_base: torch.Tensor             # [B, N, 3] world->cam relative translation (fp32)
    log_fx_w_base: torch.Tensor      # [B, N] log(|fx|/W) (fp32)
    log_fy_h_base: torch.Tensor      # [B, N] log(|fy|/H) (fp32)
    cx_norm_base: torch.Tensor       # [B, N] cx/W (fp32)
    cy_norm_base: torch.Tensor       # [B, N] cy/H (fp32)
    z_rel: torch.Tensor              # [B, N, H2, W2] relative optical-axis depth from DualDPT (fp32)
    z_rel_conf: torch.Tensor         # [B, N, H2, W2] DualDPT depth confidence (fp32)
    ixts_raw: torch.Tensor           # [B, N, 3, 3] raw CameraDec intrinsics on input (H, W) (fp32)
    grid_hw: Tuple[int, int]         # (H2, W2)
    da3_metric_depth: Optional[torch.Tensor] = None  # Only populated if include_metric_teacher=True
    da3_metric_scale: Optional[torch.Tensor] = None  # Only populated if include_metric_teacher=True


def resolve_da3_weights_path(da3_path: str | Path) -> Path:
    """Resolve either a DA3 directory containing `model.safetensors` or a direct `.safetensors` path."""
    p = Path(da3_path)
    if p.is_dir():
        cand = p / "model.safetensors"
        if not cand.is_file():
            raise FileNotFoundError(f"Expected DA3 weights at {cand}, but file does not exist.")
        return cand
    if not p.is_file():
        raise FileNotFoundError(f"DA3 weights file not found: {p}")
    return p


DEFAULT_DA3_ARCH_CONFIG: Dict[str, Any] = {
    "anyview": {
        "net": {
            "name": "vitg",
            "out_layers": [19, 27, 33, 39],
            "alt_start": 13,
            "qknorm_start": 13,
            "rope_start": 13,
            "cat_token": True,
        },
        "head": {
            "dim_in": 3072,
            "output_dim": 2,
            "features": 256,
            "out_channels": [256, 512, 1024, 1024],
        },
        "cam_dec": {
            "dim_in": 3072,
        },
    },
    "metric": {
        "net": {
            "name": "vitl",
            "out_layers": [4, 11, 17, 23],
            "alt_start": -1,
            "qknorm_start": -1,
            "rope_start": -1,
            "cat_token": False,
        },
        "head": {
            "dim_in": 1024,
            "output_dim": 1,
            "features": 256,
            "out_channels": [256, 512, 1024, 1024],
        },
    },
}


def build_da3_anyview_from_config(arch_cfg: Optional[Dict[str, Any]] = None) -> nn.Module:
    """Build DA3 anyview (`DinoV2` ViT-G/14 + `DualDPT` + `CameraDec`) without any Trinity YAML path."""
    ensure_da3_importable()
    from depth_anything_3.model.cam_dec import CameraDec
    from depth_anything_3.model.da3 import DepthAnything3Net
    from depth_anything_3.model.dinov2.dinov2 import DinoV2
    from depth_anything_3.model.dualdpt import DualDPT

    cfg = arch_cfg or DEFAULT_DA3_ARCH_CONFIG
    any_cfg = cfg["anyview"] if "anyview" in cfg else cfg
    net_cfg = dict(any_cfg["net"])
    head_cfg = dict(any_cfg["head"])
    cam_dec_cfg = dict(any_cfg["cam_dec"])

    net = DinoV2(**net_cfg)
    head = DualDPT(**head_cfg)
    cam_dec = CameraDec(**cam_dec_cfg)
    # DepthAnything3Net.__init__ invokes create_object(cam_enc) when cam_dec is set and cam_enc is None.
    # Pass an empty Identity sentinel, then clear cam_enc=None so zero uninitialized cam_enc params exist.
    da3_net = DepthAnything3Net(net=net, head=head, cam_enc=nn.Identity(), cam_dec=cam_dec, gs_head=None)
    da3_net.cam_enc = None
    return da3_net


def build_da3_metric_from_config(arch_cfg: Optional[Dict[str, Any]] = None) -> nn.Module:
    """Build offline DA3 metric teacher (`DinoV2` ViT-L/14 + `DPT`) strictly for parity audits."""
    ensure_da3_importable()
    from depth_anything_3.model.da3 import DepthAnything3Net
    from depth_anything_3.model.dinov2.dinov2 import DinoV2
    from depth_anything_3.model.dpt import DPT

    cfg = arch_cfg or DEFAULT_DA3_ARCH_CONFIG
    met_cfg = cfg["metric"] if "metric" in cfg else DEFAULT_DA3_ARCH_CONFIG["metric"]
    net = DinoV2(**dict(met_cfg["net"]))
    head = DPT(**dict(met_cfg["head"]))
    return DepthAnything3Net(net=net, head=head, cam_enc=None, cam_dec=None, gs_head=None)


class ArmCPretrainedTrunk(nn.Module):
    """Unmodified real Arm C trunk: 40-block DA3 ViT-G/14 + CameraDec + relative DualDPT + calibrated RoPE.

    Zero silent fallback: raises immediately if pretrained weights or `depth_anything_3` are missing
    or if any expected pretrained key fails strict loading.
    Self-contained architecture reconstruction: builds directly from packaged `da3_arch_config`
    without requiring Trinity-specific YAML paths on deployment hosts.
    Explicit FP32 storage + compute policy: `da3.cam_dec` and `da3.head` stay strictly `torch.float32`
    even when the model/backbone is cast to `bfloat16`.
    """

    def __init__(
        self,
        da3_path: str | Path = DEFAULT_DA3_DIR,
        delta_ckpt: Optional[str | Path] = None,
        trunk_mode: Literal["last4", "lora16", "frozen"] = "last4",
        rope_max_coord: int = 27,
        lora_rank: int = 16,
        include_metric_teacher: bool = False,
        compute_file_hashes: bool = True,
        skip_pretrained_load: bool = False,
        da3_arch_config: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__()
        ensure_da3_importable()
        from depth_anything_3.model.utils.transform import pose_encoding_to_extri_intri
        from depth_anything_3.utils.geometry import affine_inverse

        self._affine_inverse = affine_inverse
        self._pose_encoding_to_extri_intri = pose_encoding_to_extri_intri

        self.trunk_mode = str(trunk_mode)
        self.rope_max_coord = int(rope_max_coord)
        self.include_metric_teacher = bool(include_metric_teacher)
        self.split_block_idx = 36
        self.patch_size = 14
        self.d_cat = 3072

        import copy as _copy

        self.arch_config: Dict[str, Any] = _copy.deepcopy(
            da3_arch_config if da3_arch_config is not None else DEFAULT_DA3_ARCH_CONFIG
        )
        self.da3 = build_da3_anyview_from_config(self.arch_config)
        self.da3.cam_enc = None
        self.da3.gs_head = None

        if self.include_metric_teacher:
            from depth_anything_3.utils.alignment import (
                apply_metric_scaling,
                compute_alignment_mask,
                compute_sky_mask,
                least_squares_scale_scalar,
                sample_tensor_for_quantile,
            )

            self._apply_metric_scaling = apply_metric_scaling
            self._compute_alignment_mask = compute_alignment_mask
            self._compute_sky_mask = compute_sky_mask
            self._least_squares_scale_scalar = least_squares_scale_scalar
            self._sample_tensor_for_quantile = sample_tensor_for_quantile
            self.da3_metric: Optional[nn.Module] = build_da3_metric_from_config(self.arch_config)
            self.da3_metric.requires_grad_(False)
            self.da3_metric.eval()
        else:
            # Never carry or export the second Nested metric ViT in the deployable student graph
            self.da3_metric = None

        if self.rope_max_coord > 0:
            self.da3.backbone.pretrained.position_getter = CalibratedPositionGetter(
                max_coord=self.rope_max_coord
            )

        self.load_manifest = ArmCLoadManifest(
            is_real_arm_c=True,
            trunk_mode=self.trunk_mode,
            rope_max_coord=self.rope_max_coord,
            include_metric_teacher=self.include_metric_teacher,
        )

        if not skip_pretrained_load:
            self._load_pretrained_strict(da3_path, compute_file_hashes=compute_file_hashes)

        self._configure_trunk_mode(trunk_mode=self.trunk_mode, lora_rank=lora_rank)

        if delta_ckpt is not None:
            self.load_arm_c_delta(delta_ckpt, compute_file_hashes=compute_file_hashes)

        self.enforce_fp32_geometry()

    def fp32_protected_submodules(self) -> List[nn.Module]:
        """Submodules that MUST remain in FP32 for both storage and compute (`CameraDec`, `DualDPT`)."""
        return [self.da3.cam_dec, self.da3.head]

    def enforce_fp32_geometry(self) -> None:
        """Keep `CameraDec` and `DualDPT` weights/buffers strictly FP32."""
        for sub in self.fp32_protected_submodules():
            super(nn.Module, sub)
            sub.float()

    def _snapshot_fp32_geometry(self) -> List[Tuple[nn.Module, Dict[str, torch.Tensor]]]:
        snaps: List[Tuple[nn.Module, Dict[str, torch.Tensor]]] = []
        for sub in self.fp32_protected_submodules():
            sd = {
                k: v.detach().float().clone()
                for k, v in sub.state_dict().items()
                if torch.is_floating_point(v)
            }
            snaps.append((sub, sd))
        return snaps

    @staticmethod
    def _restore_fp32_geometry(snaps: List[Tuple[nn.Module, Dict[str, torch.Tensor]]]) -> None:
        for sub, sd in snaps:
            sub.float()
            cur = dict(sub.named_parameters())
            cur.update(dict(sub.named_buffers()))
            with torch.no_grad():
                for k, saved in sd.items():
                    if k in cur and torch.is_floating_point(cur[k]):
                        cur[k].data.copy_(saved.to(device=cur[k].device, dtype=torch.float32))

    def to(self, *args: Any, **kwargs: Any) -> "ArmCPretrainedTrunk":
        snaps = self._snapshot_fp32_geometry()
        res = super().to(*args, **kwargs)
        self._restore_fp32_geometry(snaps)
        return res

    def bfloat16(self) -> "ArmCPretrainedTrunk":
        snaps = self._snapshot_fp32_geometry()
        res = super().bfloat16()
        self._restore_fp32_geometry(snaps)
        return res

    def half(self) -> "ArmCPretrainedTrunk":
        snaps = self._snapshot_fp32_geometry()
        res = super().half()
        self._restore_fp32_geometry(snaps)
        return res

    def _load_pretrained_strict(self, da3_path: str | Path, compute_file_hashes: bool = True) -> None:
        wt_path = resolve_da3_weights_path(da3_path)
        self.load_manifest.base_path = str(wt_path)
        if compute_file_hashes:
            self.load_manifest.base_sha256 = compute_file_sha256(wt_path)

        submodules: List[Tuple[str, nn.Module]] = [
            ("da3.backbone", self.da3.backbone),
            ("da3.cam_dec", self.da3.cam_dec),
            ("da3.head", self.da3.head),
        ]
        if self.include_metric_teacher and self.da3_metric is not None:
            submodules.append(("da3_metric", self.da3_metric))

        expected_by_sub: Dict[str, set[str]] = {
            pfx: set(mod.state_dict().keys()) for pfx, mod in submodules
        }
        loaded_by_sub: Dict[str, Dict[str, torch.Tensor]] = {pfx: {} for pfx, _ in submodules}

        with safe_open(str(wt_path), framework="pt", device="cpu") as f:
            for raw_k in f.keys():
                k = raw_k[len("model.") :] if raw_k.startswith("model.") else raw_k
                for pfx, _ in submodules:
                    prefix_dot = pfx + "."
                    if k.startswith(prefix_dot):
                        sub_k = k[len(prefix_dot) :]
                        loaded_by_sub[pfx][sub_k] = f.get_tensor(raw_k)
                        break

        missing_all: List[str] = []
        unexpected_all: List[str] = []
        total_expected = 0
        total_loaded = 0

        # Official DA3-Nested safetensors intentionally omits unused aux ray-head norms 1..3
        known_optional_da3_keys = {
            f"da3.head.scratch.output_conv2_aux.{i}.2.{wb}"
            for i in (1, 2, 3)
            for wb in ("weight", "bias")
        }

        for pfx, mod in submodules:
            exp = expected_by_sub[pfx]
            got = set(loaded_by_sub[pfx].keys())
            missing = sorted(m for m in (exp - got) if f"{pfx}.{m}" not in known_optional_da3_keys)
            unexpected = sorted(got - exp)
            missing_all.extend(f"{pfx}.{m}" for m in missing)
            unexpected_all.extend(f"{pfx}.{u}" for u in unexpected)
            req_exp = {k for k in exp if f"{pfx}.{k}" not in known_optional_da3_keys}
            total_expected += len(req_exp)
            total_loaded += len(got & req_exp)

        self.load_manifest.expected_pretrained_keys = total_expected
        self.load_manifest.loaded_pretrained_keys = total_loaded
        self.load_manifest.missing_pretrained_keys = missing_all
        self.load_manifest.unexpected_pretrained_keys = unexpected_all

        if missing_all or unexpected_all:
            raise RuntimeError(
                f"Arm C strict pretrained verification failed for {wt_path}: "
                f"missing={len(missing_all)} ({missing_all[:5]}), "
                f"unexpected={len(unexpected_all)} ({unexpected_all[:5]})."
            )

        for pfx, mod in submodules:
            opt_in_sub = [k for k in expected_by_sub[pfx] if f"{pfx}.{k}" in known_optional_da3_keys]
            res = mod.load_state_dict(loaded_by_sub[pfx], strict=(len(opt_in_sub) == 0))
            bad_missing = [k for k in res.missing_keys if f"{pfx}.{k}" not in known_optional_da3_keys]
            if bad_missing or res.unexpected_keys:
                raise RuntimeError(
                    f"Arm C strict load_state_dict failed for {pfx}: missing={bad_missing}, unexpected={res.unexpected_keys}"
                )

    def _configure_trunk_mode(self, trunk_mode: str, lora_rank: int = 16) -> None:
        vit = self.da3.backbone.pretrained
        self.da3.backbone.requires_grad_(False)
        self.da3.cam_dec.requires_grad_(False)
        # Keep DualDPT parameters frozen by default (so relative depth preserves Arm C Step-0 geometry),
        # while still letting gradients flow THROUGH DualDPT back to blocks[36..39] during forward!
        self.da3.head.requires_grad_(False)

        if trunk_mode == "frozen":
            return
        if trunk_mode == "last4":
            for idx in range(self.split_block_idx, len(vit.blocks)):
                vit.blocks[idx].requires_grad_(True)
            vit.norm.requires_grad_(True)
            self.da3.cam_dec.requires_grad_(True)
        elif trunk_mode == "lora16":
            for idx in range(13, len(vit.blocks)):
                blk = vit.blocks[idx]
                blk.attn.qkv = ArmCLoRALinear(blk.attn.qkv, rank=lora_rank, alpha=float(lora_rank))
                blk.attn.proj = ArmCLoRALinear(blk.attn.proj, rank=lora_rank, alpha=float(lora_rank))
            vit.norm.requires_grad_(True)
            self.da3.cam_dec.requires_grad_(True)
        else:
            raise ValueError(f"Unsupported trunk_mode={trunk_mode!r}; expected 'last4', 'lora16', or 'frozen'.")

    def expected_required_delta_trunk_keys(self) -> set[str]:
        """Complete set of required trunk state_dict keys for this `trunk_mode`."""
        trunk_keys = set(self.state_dict().keys())
        vit = self.da3.backbone.pretrained
        norm_cam = {
            k
            for k in trunk_keys
            if k.startswith("da3.backbone.pretrained.norm.") or k.startswith("da3.cam_dec.")
        }
        if self.trunk_mode == "lora16":
            lora_keys = {
                k
                for k in trunk_keys
                if ".lora_a." in k or ".lora_b." in k
            }
            return lora_keys | norm_cam
        # Both 'last4' and 'frozen' (when loading a Stage-1A last4 delta) require blocks 36..39 + norm + cam_dec
        last4_prefixes = tuple(
            f"da3.backbone.pretrained.blocks.{idx}." for idx in range(self.split_block_idx, len(vit.blocks))
        )
        last4_keys = {k for k in trunk_keys if k.startswith(last4_prefixes)}
        return last4_keys | norm_cam

    def load_arm_c_delta(
        self,
        delta_ckpt: str | Path,
        aux_modules: Optional[Dict[str, nn.Module]] = None,
        strict_trunk_keys: bool = True,
        compute_file_hashes: bool = True,
    ) -> ArmCLoadManifest:
        """Explicitly map and load `train_arm_c.py`'s `trainable_state_dict` onto Arm C submodules.

        Zero silent skipping: every key in the checkpoint must either map cleanly (with exact shape
        equality) to this trunk or an explicit `aux_modules` target, or be explicitly classified as
        a Stage-1A head/bridge key (`pose_head.*`, `depth_head.*`, `vlm_bridge.*`) when not passed.
        Any unknown or shape-mismatched key raises `RuntimeError`.
        When `strict_trunk_keys=True`, verifies that the COMPLETE mode-specific required trunk key
        set (`blocks.36..39 + vit.norm + cam_dec` for `last4`/`frozen`; `lora_a/lora_b + vit.norm +
        cam_dec` for `lora16`) is present and loaded.
        """
        ckpt_path = Path(delta_ckpt)
        if not ckpt_path.is_file():
            raise FileNotFoundError(f"Arm C delta checkpoint not found: {ckpt_path}")

        payload = torch.load(str(ckpt_path), map_location="cpu", weights_only=False)
        if isinstance(payload, dict) and "trainable_state_dict" in payload:
            raw_sd: Dict[str, torch.Tensor] = payload["trainable_state_dict"]
            fmt = "trainable_state_dict"
        elif isinstance(payload, dict) and "model_state_dict" in payload:
            raw_sd = payload["model_state_dict"]
            fmt = "model_state_dict"
        elif isinstance(payload, dict) and all(torch.is_tensor(v) for v in payload.values()):
            raw_sd = payload
            fmt = "raw_state_dict"
        else:
            raise RuntimeError(
                f"Unrecognized Arm C checkpoint payload at {ckpt_path}; keys={list(payload.keys()) if isinstance(payload, dict) else type(payload)}"
            )

        if not raw_sd:
            raise RuntimeError(f"Arm C delta checkpoint {ckpt_path} contains 0 tensors.")

        trunk_sd = self.state_dict()
        aux_sds: Dict[str, Dict[str, torch.Tensor]] = {
            pfx: mod.state_dict() for pfx, mod in (aux_modules or {}).items()
        }

        loaded_keys: List[str] = []
        deferred_head_keys: List[str] = []
        key_map: Dict[str, str] = {}
        unknown_keys: List[str] = []
        shape_mismatches: List[str] = []

        updated_trunk: Dict[str, torch.Tensor] = {}
        updated_aux: Dict[str, Dict[str, torch.Tensor]] = {pfx: {} for pfx in aux_sds}

        known_stage1a_head_prefixes = ("pose_head.", "depth_head.", "vlm_bridge.")

        for src_k, tensor in raw_sd.items():
            # Normalize optional "model." prefix if present
            norm_k = src_k[len("model.") :] if src_k.startswith("model.") else src_k
            if norm_k in trunk_sd:
                if tuple(trunk_sd[norm_k].shape) != tuple(tensor.shape):
                    shape_mismatches.append(
                        f"{src_k}: ckpt={tuple(tensor.shape)} vs model={tuple(trunk_sd[norm_k].shape)}"
                    )
                    continue
                updated_trunk[norm_k] = tensor.to(dtype=trunk_sd[norm_k].dtype)
                loaded_keys.append(norm_k)
                key_map[src_k] = norm_k
                continue

            matched_aux = False
            for pfx, a_sd in aux_sds.items():
                pdot = pfx + "."
                if norm_k.startswith(pdot):
                    sub_k = norm_k[len(pdot) :]
                    if sub_k in a_sd:
                        if tuple(a_sd[sub_k].shape) != tuple(tensor.shape):
                            shape_mismatches.append(
                                f"{src_k}: ckpt={tuple(tensor.shape)} vs {pfx}.{sub_k}={tuple(a_sd[sub_k].shape)}"
                            )
                        else:
                            updated_aux[pfx][sub_k] = tensor.to(dtype=a_sd[sub_k].dtype)
                            loaded_keys.append(norm_k)
                            key_map[src_k] = f"{pfx}.{sub_k}"
                        matched_aux = True
                        break
            if matched_aux:
                continue

            if norm_k.startswith(known_stage1a_head_prefixes):
                deferred_head_keys.append(norm_k)
            else:
                unknown_keys.append(src_k)

        if shape_mismatches:
            raise RuntimeError(f"Arm C delta shape mismatches in {ckpt_path}: {shape_mismatches}")
        if unknown_keys:
            raise RuntimeError(f"Arm C delta unrecognized keys in {ckpt_path}: {unknown_keys[:10]}")
        if strict_trunk_keys:
            required_keys = self.expected_required_delta_trunk_keys()
            missing_required = sorted(required_keys - set(updated_trunk.keys()))
            if not updated_trunk or missing_required:
                raise RuntimeError(
                    f"Arm C delta {ckpt_path} incomplete for trunk_mode={self.trunk_mode!r}: "
                    f"loaded={len(updated_trunk)}/{len(required_keys)} required trunk keys; "
                    f"missing={len(missing_required)} ({missing_required[:10]})."
                )

        # Apply updates strictly
        if updated_trunk:
            merged_trunk = dict(trunk_sd)
            merged_trunk.update(updated_trunk)
            self.load_state_dict(merged_trunk, strict=True)
        for pfx, mod in (aux_modules or {}).items():
            if updated_aux[pfx]:
                merged_aux = dict(aux_sds[pfx])
                merged_aux.update(updated_aux[pfx])
                mod.load_state_dict(merged_aux, strict=True)

        self.enforce_fp32_geometry()

        self.load_manifest.delta_path = str(ckpt_path)
        self.load_manifest.delta_format = fmt
        if compute_file_hashes:
            self.load_manifest.delta_sha256 = compute_file_sha256(ckpt_path)
        self.load_manifest.delta_loaded_keys = sorted(loaded_keys)
        self.load_manifest.delta_deferred_head_keys = sorted(deferred_head_keys)
        self.load_manifest.delta_key_map = key_map
        return self.load_manifest

    def _run_backbone_live(
        self,
        rgb: torch.Tensor,
        ref_view_strategy: str = "saddle_balanced",
        streaming_causal: bool = False,
    ) -> List[Tuple[torch.Tensor, torch.Tensor]]:
        """Run DA3 40-block ViT-G/14 keeping live blocks & norm differentiable and enforcing streaming causality."""
        from depth_anything_3.model.reference_view_selector import (
            reorder_by_reference,
            restore_original_order,
            select_reference_view,
        )
        from depth_anything_3.utils.constants import THRESH_FOR_REF_SELECTION

        vit = self.da3.backbone.pretrained
        bsz, n_views, _, h, w = rgb.shape
        patch_start = 1 + vit.num_register_tokens

        # In causal streaming mode, never reorder views based on future frames!
        effective_ref = "first" if streaming_causal else ref_view_strategy

        # Non-streaming lora16 can use native backbone forward directly;
        # streaming_causal lora16 MUST run the explicit causal loop so global attention is masked!
        if self.trunk_mode == "lora16" and not streaming_causal:
            feats, _ = self.da3.backbone(
                rgb, cam_token=None, export_feat_layers=[], ref_view_strategy=effective_ref
            )
            return list(feats)

        # Split frozen stem vs live differentiable tail:
        #   - lora16: blocks 0..12 frozen, blocks 13..39 live differentiable (with causal global attn!)
        #   - last4 / frozen: blocks 0..35 frozen, blocks 36..39 live differentiable
        live_start = 13 if self.trunk_mode == "lora16" else self.split_block_idx

        with torch.no_grad():
            x = vit.prepare_tokens_with_masks(rgb)
            pos, pos_nodiff = vit._prepare_rope(bsz, n_views, h, w, x.device)
            out_early: List[Tuple[torch.Tensor, torch.Tensor]] = []
            local_x: Optional[torch.Tensor] = None
            b_idx: Optional[torch.Tensor] = None

            for i in range(live_start):
                blk = vit.blocks[i]
                g_pos, l_pos = (None, None) if (i < vit.rope_start or vit.rope is None) else (pos_nodiff, pos)

                if (
                    (not streaming_causal)
                    and vit.alt_start != -1
                    and i == vit.alt_start - 1
                    and x.shape[1] >= THRESH_FOR_REF_SELECTION
                ):
                    b_idx = select_reference_view(x, strategy=effective_ref)
                    x = reorder_by_reference(x, b_idx)
                    local_x = reorder_by_reference(local_x, b_idx)

                if vit.alt_start != -1 and i == vit.alt_start:
                    ref_token = vit.camera_token[:, :1].expand(bsz, -1, -1)
                    src_token = vit.camera_token[:, 1:].expand(bsz, n_views - 1, -1)
                    cam_token = torch.cat([ref_token, src_token], dim=1)
                    x[:, :, 0] = cam_token

                if vit.alt_start != -1 and i >= vit.alt_start and i % 2 == 1:
                    if streaming_causal and n_views > 1:
                        x = self._causal_global_step(vit, x, blk, pos=g_pos)
                    else:
                        x = vit.process_attention(x, blk, "global", pos=g_pos)
                else:
                    x = vit.process_attention(x, blk, "local", pos=l_pos)
                    local_x = x

                if i in (19, 27, 33):
                    out_x = torch.cat([local_x, x], dim=-1)
                    if b_idx is not None:
                        out_x = restore_original_order(out_x, b_idx)
                    cam_i = out_x[:, :, 0]
                    patch_i = torch.cat(
                        [out_x[..., : vit.embed_dim], vit.norm(out_x[..., vit.embed_dim :])],
                        dim=-1,
                    )[..., patch_start:, :]
                    out_early.append((patch_i, cam_i))

            x_stem = x.detach()
            local_x_stem = local_x.detach() if local_x is not None else x.detach()

        # Live differentiable tail (blocks live_start..39 + norm)
        x_s = x_stem
        local_s = local_x_stem
        for idx in range(live_start, len(vit.blocks)):
            blk = vit.blocks[idx]
            g_pos, l_pos = (None, None) if (idx < vit.rope_start or vit.rope is None) else (pos_nodiff, pos)

            if vit.alt_start != -1 and idx == vit.alt_start:
                ref_token = vit.camera_token[:, :1].expand(bsz, -1, -1)
                src_token = vit.camera_token[:, 1:].expand(bsz, n_views - 1, -1)
                cam_token = torch.cat([ref_token, src_token], dim=1)
                x_s = x_s.clone()
                x_s[:, :, 0] = cam_token

            if vit.alt_start != -1 and idx >= vit.alt_start and idx % 2 == 1:
                if streaming_causal and n_views > 1:
                    x_s = self._causal_global_step(vit, x_s, blk, pos=g_pos)
                else:
                    x_s = vit.process_attention(x_s, blk, "global", pos=g_pos)
            else:
                x_s = vit.process_attention(x_s, blk, "local", pos=l_pos)
                local_s = x_s

            if idx in (19, 27, 33):
                out_x = torch.cat([local_s, x_s], dim=-1)
                if b_idx is not None:
                    out_x = restore_original_order(out_x, b_idx)
                cam_i = out_x[:, :, 0]
                patch_i = torch.cat(
                    [out_x[..., : vit.embed_dim], vit.norm(out_x[..., vit.embed_dim :])],
                    dim=-1,
                )[..., patch_start:, :]
                out_early.append((patch_i, cam_i))

        out_39 = torch.cat([local_s, x_s], dim=-1)
        if b_idx is not None:
            out_39 = restore_original_order(out_39, b_idx)
        c_39 = out_39[:, :, 0]
        p_39 = torch.cat(
            [out_39[..., : vit.embed_dim], vit.norm(out_39[..., vit.embed_dim :])],
            dim=-1,
        )[..., patch_start:, :]

        return out_early + [(p_39, c_39)]

    @staticmethod
    def _causal_global_step(
        vit: nn.Module, x: torch.Tensor, blk: nn.Module, pos: Optional[torch.Tensor]
    ) -> torch.Tensor:
        """Strictly causal view-prefix global attention: view t only attends to views <= t."""
        n_views = x.shape[1]
        outs = []
        for t in range(n_views):
            x_prefix = x[:, : t + 1]
            p_prefix = pos[:, : t + 1] if (pos is not None and pos.ndim >= 3 and pos.shape[1] == n_views) else pos
            y_prefix = vit.process_attention(x_prefix, blk, "global", pos=p_prefix)
            outs.append(y_prefix[:, -1:])
        return torch.cat(outs, dim=1)

    @torch.no_grad()
    def _compute_reference_metric_depth(
        self,
        rgb: torch.Tensor,
        rel_depth: torch.Tensor,
        rel_conf: torch.Tensor,
        ixts_da3: torch.Tensor,
        grid_hw: Tuple[int, int],
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """Offline reference DA3-Nested metric depth strictly for Step-0 parity audit (NEVER exported)."""
        assert self.da3_metric is not None
        bsz, n_views, _, h, w = rgb.shape
        h2, w2 = grid_hw
        ph, pw = h // h2, w // w2
        with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=rgb.is_cuda):
            metric_out = self.da3_metric(rgb)
        metric_depth = metric_out.depth.float()
        metric_sky = metric_out.sky.float()
        metric_scaled = self._apply_metric_scaling(metric_depth, ixts_da3.detach().float())
        non_sky_mask = self._compute_sky_mask(metric_sky, threshold=0.3)

        scale_factors: List[torch.Tensor] = []
        scaled_depths: List[torch.Tensor] = []
        for b in range(bsz):
            ns_b = non_sky_mask[b]
            if ns_b.sum() > 10:
                conf_ns = rel_conf[b][ns_b]
                conf_sampled = self._sample_tensor_for_quantile(conf_ns, max_samples=100000)
                median_conf = torch.quantile(conf_sampled, 0.5)
                align_mask = self._compute_alignment_mask(
                    rel_conf[b], ns_b, rel_depth[b], metric_scaled[b], median_conf
                )
                if align_mask.sum() > 10:
                    sf = self._least_squares_scale_scalar(
                        metric_scaled[b][align_mask], rel_depth[b][align_mask]
                    ).clamp(min=0.05, max=50.0)
                else:
                    sf = torch.ones((), device=rgb.device, dtype=torch.float32)
            else:
                sf = torch.ones((), device=rgb.device, dtype=torch.float32)
            scale_factors.append(sf)
            scaled_depths.append((rel_depth[b] * sf).clamp(min=1e-2, max=100.0))

        scale_factor = torch.stack(scale_factors, dim=0)
        metric_full = torch.stack(scaled_depths, dim=0)
        depth_grid = F.avg_pool2d(
            metric_full.reshape(bsz * n_views, 1, h, w), kernel_size=(ph, pw), stride=(ph, pw)
        ).reshape(bsz, n_views, h2, w2)
        return depth_grid, scale_factor

    def _forward_unmasked(
        self,
        rgb_da3: torch.Tensor,
        ref_view_strategy: str = "saddle_balanced",
        streaming_causal: bool = False,
    ) -> ArmCTrunkOutput:
        bsz, n_views, _, h, w = rgb_da3.shape
        h2, w2 = h // self.patch_size, w // self.patch_size
        ph, pw = h // h2, w // w2
        device_type = rgb_da3.device.type

        # Match backbone input dtype (supports both BF16 and FP32 backbone weights cleanly)
        backbone_dtype = self.da3.backbone.pretrained.patch_embed.proj.weight.dtype
        rgb_bb = rgb_da3.to(dtype=backbone_dtype)

        # 1. Live multi-view ViT-G/14 alternating-attention trunk
        with torch.amp.autocast(
            device_type=device_type,
            dtype=torch.bfloat16,
            enabled=(device_type == "cuda" and backbone_dtype == torch.bfloat16),
        ):
            feats = self._run_backbone_live(
                rgb_bb,
                ref_view_strategy=ref_view_strategy,
                streaming_causal=streaming_causal,
            )
        patch_tokens_39, cam_tokens_39 = feats[-1]

        # 2. Live fp32 CameraDec & relative DualDPT (explicit FP32 storage + compute, NO .detach()!)
        with torch.amp.autocast(device_type=device_type, enabled=False):
            pose_enc = self.da3.cam_dec(cam_tokens_39.float())  # [B, N, 9]
            c2w_da3, ixts_da3 = self._pose_encoding_to_extri_intri(pose_enc, (h, w))
            w2c_da3 = self._affine_inverse(c2w_da3)  # [B, N, 3, 4]

            feats_fp32 = [(p.float(), c.float()) for p, c in feats]
            rel_out = self.da3.head(feats_fp32, h, w, patch_start_idx=0)
            rel_depth_full = rel_out.depth.float().clamp(min=1e-4)
            rel_conf_full = rel_out.depth_conf.float().clamp(min=1e-4)

        z_rel = F.avg_pool2d(
            rel_depth_full.reshape(bsz * n_views, 1, h, w), kernel_size=(ph, pw), stride=(ph, pw)
        ).reshape(bsz, n_views, h2, w2)
        z_rel_conf = F.avg_pool2d(
            rel_conf_full.reshape(bsz * n_views, 1, h, w), kernel_size=(ph, pw), stride=(ph, pw)
        ).reshape(bsz, n_views, h2, w2)

        fov_rope_scale = (
            (float(h2) / float(self.rope_max_coord + 1)) ** 0.75
            if (self.rope_max_coord > 0 and (self.rope_max_coord + 1) != h2)
            else 1.0
        )
        r_base = w2c_da3[:, :, :3, :3].float()
        t_base = w2c_da3[:, :, :3, 3].float()
        fx_norm = (ixts_da3[:, :, 0, 0].abs() * fov_rope_scale / float(w)).clamp(min=0.2, max=4.0)
        fy_norm = (ixts_da3[:, :, 1, 1].abs() * fov_rope_scale / float(h)).clamp(min=0.2, max=4.0)
        cx_norm = (ixts_da3[:, :, 0, 2] / float(w)).clamp(min=0.1, max=0.9)
        cy_norm = (ixts_da3[:, :, 1, 2] / float(h)).clamp(min=0.1, max=0.9)

        metric_depth = None
        metric_scale = None
        if self.include_metric_teacher and self.da3_metric is not None:
            metric_depth, metric_scale = self._compute_reference_metric_depth(
                rgb_da3, rel_depth_full.detach(), rel_conf_full.detach(), ixts_da3.detach(), (h2, w2)
            )

        return ArmCTrunkOutput(
            patch_tokens=patch_tokens_39.float(),
            cam_tokens=cam_tokens_39.float(),
            r_base=r_base,
            t_base=t_base,
            log_fx_w_base=torch.log(fx_norm),
            log_fy_h_base=torch.log(fy_norm),
            cx_norm_base=cx_norm,
            cy_norm_base=cy_norm,
            z_rel=z_rel,
            z_rel_conf=z_rel_conf,
            ixts_raw=ixts_da3.float(),
            grid_hw=(h2, w2),
            da3_metric_depth=metric_depth,
            da3_metric_scale=metric_scale,
        )

    def forward(
        self,
        rgb_da3: torch.Tensor,
        ref_view_strategy: str = "saddle_balanced",
        streaming_causal: bool = False,
        view_mask: Optional[torch.Tensor] = None,
    ) -> ArmCTrunkOutput:
        if view_mask is None or bool(view_mask.bool().all()):
            return self._forward_unmasked(
                rgb_da3,
                ref_view_strategy=ref_view_strategy,
                streaming_causal=streaming_causal,
            )

        # Strictly exclude invalid views BEFORE global cross-view attention, CameraDec, and DualDPT
        # so mutating invalid-view pixels produces exact 0.0 change on every valid-view output.
        bsz, n_views, _, h, w = rgb_da3.shape
        h2, w2 = h // self.patch_size, w // self.patch_size
        n_p = h2 * w2
        device = rgb_da3.device
        vm = view_mask.bool()

        patch_tokens = torch.zeros((bsz, n_views, n_p, self.d_cat), device=device, dtype=torch.float32)
        cam_tokens = torch.zeros((bsz, n_views, self.d_cat), device=device, dtype=torch.float32)
        r_base = torch.eye(3, device=device, dtype=torch.float32).view(1, 1, 3, 3).expand(bsz, n_views, 3, 3).clone()
        t_base = torch.zeros((bsz, n_views, 3), device=device, dtype=torch.float32)
        log_fx_w = torch.zeros((bsz, n_views), device=device, dtype=torch.float32)
        log_fy_h = torch.zeros((bsz, n_views), device=device, dtype=torch.float32)
        cx_norm = torch.full((bsz, n_views), 0.5, device=device, dtype=torch.float32)
        cy_norm = torch.full((bsz, n_views), 0.5, device=device, dtype=torch.float32)
        z_rel = torch.ones((bsz, n_views, h2, w2), device=device, dtype=torch.float32)
        z_rel_conf = torch.ones((bsz, n_views, h2, w2), device=device, dtype=torch.float32)
        ixts_raw = torch.eye(3, device=device, dtype=torch.float32).view(1, 1, 3, 3).expand(bsz, n_views, 3, 3).clone()
        metric_depth = (
            torch.ones((bsz, n_views, h2, w2), device=device, dtype=torch.float32)
            if (self.include_metric_teacher and self.da3_metric is not None)
            else None
        )
        metric_scale = (
            torch.ones((bsz,), device=device, dtype=torch.float32)
            if (self.include_metric_teacher and self.da3_metric is not None)
            else None
        )

        for b in range(bsz):
            v_idx = vm[b].nonzero(as_tuple=False).squeeze(-1)
            if v_idx.numel() == 0:
                continue
            sub = self._forward_unmasked(
                rgb_da3[b : b + 1, v_idx],
                ref_view_strategy=ref_view_strategy,
                streaming_causal=streaming_causal,
            )
            patch_tokens[b, v_idx] = sub.patch_tokens[0]
            cam_tokens[b, v_idx] = sub.cam_tokens[0]
            r_base[b, v_idx] = sub.r_base[0]
            t_base[b, v_idx] = sub.t_base[0]
            log_fx_w[b, v_idx] = sub.log_fx_w_base[0]
            log_fy_h[b, v_idx] = sub.log_fy_h_base[0]
            cx_norm[b, v_idx] = sub.cx_norm_base[0]
            cy_norm[b, v_idx] = sub.cy_norm_base[0]
            z_rel[b, v_idx] = sub.z_rel[0]
            z_rel_conf[b, v_idx] = sub.z_rel_conf[0]
            ixts_raw[b, v_idx] = sub.ixts_raw[0]
            if metric_depth is not None and sub.da3_metric_depth is not None:
                metric_depth[b, v_idx] = sub.da3_metric_depth[0]
            if metric_scale is not None and sub.da3_metric_scale is not None:
                metric_scale[b] = sub.da3_metric_scale[0]

        return ArmCTrunkOutput(
            patch_tokens=patch_tokens,
            cam_tokens=cam_tokens,
            r_base=r_base,
            t_base=t_base,
            log_fx_w_base=log_fx_w,
            log_fy_h_base=log_fy_h,
            cx_norm_base=cx_norm,
            cy_norm_base=cy_norm,
            z_rel=z_rel,
            z_rel_conf=z_rel_conf,
            ixts_raw=ixts_raw,
            grid_hw=(h2, w2),
            da3_metric_depth=metric_depth,
            da3_metric_scale=metric_scale,
        )


class TinyArmCTrunk(nn.Module):
    """Explicit unit-test-only tiny Arm C trunk (ONLY constructed when `tiny=True`).

    Mirrors the exact `ArmCTrunkOutput` contract (live `patch_tokens`, `cam_tokens`, `CameraDec`
    relative poses, `DualDPT` relative depth + conf, FP32 geometry head protection, `view_mask`
    gating before global attention, `lora16`/`last4`/`frozen` modes, and strict causal streaming
    attention) for fast CPU G0 admission tests. Never substituted silently for real Arm C!
    """

    def __init__(
        self,
        hidden_size: int = 64,
        num_heads: int = 4,
        patch_size: int = 14,
        trunk_mode: Literal["last4", "lora16", "frozen"] = "last4",
        lora_rank: int = 8,
    ) -> None:
        super().__init__()
        self.hidden_size = int(hidden_size)
        self.d_cat = self.hidden_size * 2
        self.patch_size = int(patch_size)
        self.trunk_mode = str(trunk_mode)

        self.patch_embed = nn.Conv2d(3, self.hidden_size, kernel_size=patch_size, stride=patch_size)
        self.cam_token = nn.Parameter(torch.randn(1, 1, 1, self.hidden_size) * 0.02)

        # Alternating local (intra-view) and global (cross-view) tail blocks
        self.local_norm = RMSNorm(self.hidden_size)
        self.local_attn = nn.MultiheadAttention(self.hidden_size, num_heads, batch_first=True)
        self.global_norm = RMSNorm(self.hidden_size)
        self.global_attn = nn.MultiheadAttention(self.hidden_size, num_heads, batch_first=True)
        self.tail_mlp = nn.Sequential(
            RMSNorm(self.hidden_size),
            nn.Linear(self.hidden_size, self.hidden_size * 2),
            nn.GELU(),
            nn.Linear(self.hidden_size * 2, self.hidden_size),
        )
        self.norm = RMSNorm(self.hidden_size)

        if self.trunk_mode == "lora16":
            self.tail_mlp[1] = ArmCLoRALinear(self.tail_mlp[1], rank=lora_rank, alpha=float(lora_rank))
            self.tail_mlp[3] = ArmCLoRALinear(self.tail_mlp[3], rank=lora_rank, alpha=float(lora_rank))

        # Lightweight CameraDec & relative DualDPT stand-ins (strictly FP32 storage + compute)
        self.cam_dec = nn.Sequential(
            nn.Linear(self.d_cat, self.hidden_size),
            nn.SiLU(),
            nn.Linear(self.hidden_size, 10),  # [rot_w(3), trans(3), log_fx(1), log_fy(1), dcx(1), dcy(1)]
        )
        self.rel_dpt = nn.Sequential(
            nn.Conv2d(self.d_cat, self.hidden_size, kernel_size=3, padding=1),
            nn.SiLU(),
            nn.Conv2d(self.hidden_size, 2, kernel_size=1),  # [log_z_rel, log_conf]
        )
        self.load_manifest = ArmCLoadManifest(
            is_real_arm_c=False,
            trunk_mode=f"tiny_{self.trunk_mode}",
            rope_max_coord=0,
            include_metric_teacher=False,
        )
        self.enforce_fp32_geometry()

    def fp32_protected_submodules(self) -> List[nn.Module]:
        return [self.cam_dec, self.rel_dpt]

    def enforce_fp32_geometry(self) -> None:
        for sub in self.fp32_protected_submodules():
            sub.float()

    def _snapshot_fp32_geometry(self) -> List[Tuple[nn.Module, Dict[str, torch.Tensor]]]:
        snaps: List[Tuple[nn.Module, Dict[str, torch.Tensor]]] = []
        for sub in self.fp32_protected_submodules():
            sd = {
                k: v.detach().float().clone()
                for k, v in sub.state_dict().items()
                if torch.is_floating_point(v)
            }
            snaps.append((sub, sd))
        return snaps

    @staticmethod
    def _restore_fp32_geometry(snaps: List[Tuple[nn.Module, Dict[str, torch.Tensor]]]) -> None:
        for sub, sd in snaps:
            sub.float()
            cur = dict(sub.named_parameters())
            cur.update(dict(sub.named_buffers()))
            with torch.no_grad():
                for k, saved in sd.items():
                    if k in cur and torch.is_floating_point(cur[k]):
                        cur[k].data.copy_(saved.to(device=cur[k].device, dtype=torch.float32))

    def to(self, *args: Any, **kwargs: Any) -> "TinyArmCTrunk":
        snaps = self._snapshot_fp32_geometry()
        res = super().to(*args, **kwargs)
        self._restore_fp32_geometry(snaps)
        return res

    def bfloat16(self) -> "TinyArmCTrunk":
        snaps = self._snapshot_fp32_geometry()
        res = super().bfloat16()
        self._restore_fp32_geometry(snaps)
        return res

    def half(self) -> "TinyArmCTrunk":
        snaps = self._snapshot_fp32_geometry()
        res = super().half()
        self._restore_fp32_geometry(snaps)
        return res

    def _forward_unmasked(
        self,
        rgb_da3: torch.Tensor,
        ref_view_strategy: str = "saddle_balanced",
        streaming_causal: bool = False,
    ) -> ArmCTrunkOutput:
        from .geo_heads import so3_exp

        bsz, n_views, _, h, w = rgb_da3.shape
        h2, w2 = h // self.patch_size, w // self.patch_size
        n_p = h2 * w2
        device_type = rgb_da3.device.type

        trunk_dtype = self.patch_embed.weight.dtype
        rgb_in = rgb_da3.to(dtype=trunk_dtype)

        p = self.patch_embed(rgb_in.reshape(bsz * n_views, 3, h, w))
        patches = p.flatten(2).transpose(1, 2).reshape(bsz, n_views, n_p, self.hidden_size)
        toks = torch.cat([self.cam_token.to(dtype=trunk_dtype).expand(bsz, n_views, 1, self.hidden_size), patches], dim=2)

        # Local intra-view attention
        toks_flat = toks.reshape(bsz * n_views, n_p + 1, self.hidden_size)
        h_loc = self.local_norm(toks_flat)
        loc_out, _ = self.local_attn(h_loc, h_loc, h_loc, need_weights=False)
        local_x = (toks_flat + loc_out).reshape(bsz, n_views, n_p + 1, self.hidden_size)

        # Global cross-view attention (strictly causal across views when streaming_causal=True)
        g_in = self.global_norm(local_x).reshape(bsz, n_views * (n_p + 1), self.hidden_size)
        attn_mask = None
        if streaming_causal and n_views > 1:
            t_per_tok = torch.arange(n_views, device=rgb_da3.device).repeat_interleave(n_p + 1)
            # Disallow attending to strictly future views (key_view > query_view)
            attn_mask = t_per_tok.unsqueeze(0) > t_per_tok.unsqueeze(1)
        g_out, _ = self.global_attn(g_in, g_in, g_in, attn_mask=attn_mask, need_weights=False)
        x = local_x + g_out.reshape(bsz, n_views, n_p + 1, self.hidden_size)
        x = x + self.tail_mlp(x)

        cat = torch.cat([local_x, self.norm(x)], dim=-1)  # [B, N, P+1, d_cat]
        cam_tokens = cat[:, :, 0, :]
        patch_tokens = cat[:, :, 1:, :]

        # CameraDec & relative DualDPT strictly in FP32 storage + compute
        with torch.amp.autocast(device_type=device_type, enabled=False):
            cam_raw = self.cam_dec(cam_tokens.float())
            r_base = so3_exp(0.2 * torch.tanh(cam_raw[..., :3]))
            t_base = 0.5 * torch.tanh(cam_raw[..., 3:6])
            log_fx_w = (0.5 * torch.tanh(cam_raw[..., 6])).clamp(-1.5, 1.5)
            log_fy_h = (0.5 * torch.tanh(cam_raw[..., 7])).clamp(-1.5, 1.5)
            cx_norm = 0.5 + 0.05 * torch.tanh(cam_raw[..., 8])
            cy_norm = 0.5 + 0.05 * torch.tanh(cam_raw[..., 9])

            p_2d = patch_tokens.float().transpose(2, 3).reshape(bsz * n_views, self.d_cat, h2, w2)
            dpt_raw = self.rel_dpt(p_2d)
            z_rel = torch.exp(dpt_raw[:, 0].clamp(-2.0, 3.0)).reshape(bsz, n_views, h2, w2)
            z_rel_conf = (F.softplus(dpt_raw[:, 1]) + 0.1).reshape(bsz, n_views, h2, w2)

        fx = torch.exp(log_fx_w) * float(w)
        fy = torch.exp(log_fy_h) * float(h)
        cx = cx_norm * float(w)
        cy = cy_norm * float(h)
        z0 = torch.zeros_like(fx)
        o1 = torch.ones_like(fx)
        ixts_raw = torch.stack(
            [
                torch.stack([fx, z0, cx], dim=-1),
                torch.stack([z0, fy, cy], dim=-1),
                torch.stack([z0, z0, o1], dim=-1),
            ],
            dim=-2,
        )

        return ArmCTrunkOutput(
            patch_tokens=patch_tokens.float(),
            cam_tokens=cam_tokens.float(),
            r_base=r_base,
            t_base=t_base,
            log_fx_w_base=log_fx_w,
            log_fy_h_base=log_fy_h,
            cx_norm_base=cx_norm,
            cy_norm_base=cy_norm,
            z_rel=z_rel,
            z_rel_conf=z_rel_conf,
            ixts_raw=ixts_raw,
            grid_hw=(h2, w2),
        )

    def forward(
        self,
        rgb_da3: torch.Tensor,
        ref_view_strategy: str = "saddle_balanced",
        streaming_causal: bool = False,
        view_mask: Optional[torch.Tensor] = None,
    ) -> ArmCTrunkOutput:
        if view_mask is None or bool(view_mask.bool().all()):
            return self._forward_unmasked(
                rgb_da3,
                ref_view_strategy=ref_view_strategy,
                streaming_causal=streaming_causal,
            )

        # Exclude invalid views strictly BEFORE global attention so invalid pixels cannot affect valid views.
        bsz, n_views, _, h, w = rgb_da3.shape
        h2, w2 = h // self.patch_size, w // self.patch_size
        n_p = h2 * w2
        device = rgb_da3.device
        vm = view_mask.bool()

        patch_tokens = torch.zeros((bsz, n_views, n_p, self.d_cat), device=device, dtype=torch.float32)
        cam_tokens = torch.zeros((bsz, n_views, self.d_cat), device=device, dtype=torch.float32)
        r_base = torch.eye(3, device=device, dtype=torch.float32).view(1, 1, 3, 3).expand(bsz, n_views, 3, 3).clone()
        t_base = torch.zeros((bsz, n_views, 3), device=device, dtype=torch.float32)
        log_fx_w = torch.zeros((bsz, n_views), device=device, dtype=torch.float32)
        log_fy_h = torch.zeros((bsz, n_views), device=device, dtype=torch.float32)
        cx_norm = torch.full((bsz, n_views), 0.5, device=device, dtype=torch.float32)
        cy_norm = torch.full((bsz, n_views), 0.5, device=device, dtype=torch.float32)
        z_rel = torch.ones((bsz, n_views, h2, w2), device=device, dtype=torch.float32)
        z_rel_conf = torch.ones((bsz, n_views, h2, w2), device=device, dtype=torch.float32)
        ixts_raw = torch.eye(3, device=device, dtype=torch.float32).view(1, 1, 3, 3).expand(bsz, n_views, 3, 3).clone()

        for b in range(bsz):
            v_idx = vm[b].nonzero(as_tuple=False).squeeze(-1)
            if v_idx.numel() == 0:
                continue
            sub = self._forward_unmasked(
                rgb_da3[b : b + 1, v_idx],
                ref_view_strategy=ref_view_strategy,
                streaming_causal=streaming_causal,
            )
            patch_tokens[b, v_idx] = sub.patch_tokens[0]
            cam_tokens[b, v_idx] = sub.cam_tokens[0]
            r_base[b, v_idx] = sub.r_base[0]
            t_base[b, v_idx] = sub.t_base[0]
            log_fx_w[b, v_idx] = sub.log_fx_w_base[0]
            log_fy_h[b, v_idx] = sub.log_fy_h_base[0]
            cx_norm[b, v_idx] = sub.cx_norm_base[0]
            cy_norm[b, v_idx] = sub.cy_norm_base[0]
            z_rel[b, v_idx] = sub.z_rel[0]
            z_rel_conf[b, v_idx] = sub.z_rel_conf[0]
            ixts_raw[b, v_idx] = sub.ixts_raw[0]

        return ArmCTrunkOutput(
            patch_tokens=patch_tokens,
            cam_tokens=cam_tokens,
            r_base=r_base,
            t_base=t_base,
            log_fx_w_base=log_fx_w,
            log_fy_h_base=log_fy_h,
            cx_norm_base=cx_norm,
            cy_norm_base=cy_norm,
            z_rel=z_rel,
            z_rel_conf=z_rel_conf,
            ixts_raw=ixts_raw,
            grid_hw=(h2, w2),
        )
