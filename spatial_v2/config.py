"""Clean-sheet configuration and ViewSet-Unified packing for Spatial-V2."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Literal, Optional, Sequence, Tuple

import torch

ViewSetMode = Literal["video", "multiview", "robot_wrist_exo"]
StemType = Literal["epi_adapter", "da3_small"]
UnifiedFrontendType = Literal["arm_c_native", "da3_nested", "corresp_stem"]
VLAHeadMode = Literal["qwen_oft", "flow_expert", "nav_head", "none"]

QWEN35_9B_FULL_ATTN_LAYERS: Tuple[int, ...] = (4, 8, 12, 16, 20, 24, 28, 32)
QWEN35_9B_DELTANET_LAYERS: Tuple[int, ...] = tuple(
    i for i in range(1, 33) if i not in QWEN35_9B_FULL_ATTN_LAYERS
)


@dataclass
class EpiAdapterConfig:
    vit_hidden_size: int = 1152
    vit_tap_layers: Tuple[int, ...] = (9, 17, 25)
    fine_dim: int = 256
    d_model: int = 768
    num_blocks: int = 6
    num_heads: int = 12
    mlp_ratio: float = 4.0
    max_streams: int = 16
    dropout: float = 0.0
    da3_small_dim: int = 384


@dataclass
class GeoHeadsConfig:
    depth_hidden_dim: int = 256
    depth_cross_blocks: int = 2
    depth_num_heads: int = 8
    flow_horizons: Tuple[int, ...] = (-1, 1, 4, 16)
    pose_hidden_dim: int = 768
    pose_num_layers: int = 4
    pose_num_heads: int = 12
    pose_refine_iters: int = 4
    min_log_depth: float = -4.0
    max_log_depth: float = 6.0
    min_log_var: float = -6.0
    max_log_var: float = 4.0
    min_log_focal: float = -2.5
    max_log_focal: float = 2.5


@dataclass
class TTBAConfig:
    num_steps: int = 5
    init_damping: float = 1e-2
    min_damping: float = 1e-6
    max_damping: float = 1e4
    huber_delta_px: float = 4.0
    huber_delta_logz: float = 0.15
    depth_weight: float = 1.0
    reproj_weight: float = 1.0
    trigger_yaw_deg: float = 2.5
    min_improvement_ratio: float = 0.10
    min_depth: float = 0.05


@dataclass
class Metric3DRoPEConfig:
    num_heads: int = 32
    head_dim: int = 128
    rotary_dim: int = 128
    omega_min: float = 0.1
    omega_max: float = 20.0
    fourier_bands: int = 8
    injector_hidden_dim: int = 512
    max_coord_abs: float = 1e4


@dataclass
class DeltaGeoBiasConfig:
    num_heads: int = 32
    cue_dim: int = 4  # [log_depth, confidence, p_stat, pose_step_norm]


@dataclass
class SpatialForcing2Config:
    tap_layers: Tuple[int, ...] = (16, 24)
    teacher_dim: int = 1024
    probe_hidden_dim: int = 1024
    gram_num_samples: int = 512


@dataclass
class FlowExpertConfig:
    tap_layers: Tuple[int, ...] = (12, 16, 24)
    d_model: int = 1280
    num_layers: int = 7  # ~298M params at qwen35_9b scale
    num_heads: int = 16
    mlp_ratio: float = 4.0
    action_dim: int = 7
    chunk_size: int = 8
    proprio_dim: int = 8
    subgoal_dim: int = 9  # 6D rot + 3D trans in world frame
    geo_token_dim: int = 7  # [P(3), dP(3), p_stat(1)]
    detach_backbone: bool = False
    ca_gate_init: float = 0.0
    beta_alpha: float = 1.5
    beta_beta: float = 1.0
    default_ode_steps: int = 10


@dataclass
class LossWeightsConfig:
    sf2_feat: float = 0.5
    sf2_gram: float = 0.5
    depth: float = 0.4
    pose: float = 1.5
    ray: float = 0.4
    pmap: float = 0.4
    rigidity: float = 0.3
    flow: float = 0.4
    flow_sparsity: float = 0.05
    gravity: float = 0.3
    fov: float = 0.2
    reversal: float = 0.2


@dataclass
class SpatialV2Config:
    """Top-level configuration aligned to Qwen3.5-9B's 32-layer hybrid topology."""

    num_layers: int = 32
    hidden_size: int = 4096
    num_attention_heads: int = 32
    head_dim: int = 128
    full_attn_layers: Tuple[int, ...] = QWEN35_9B_FULL_ATTN_LAYERS
    deltanet_layers: Tuple[int, ...] = QWEN35_9B_DELTANET_LAYERS
    l_geo: int = 16
    stem_type: StemType = "epi_adapter"
    viewset_mode: ViewSetMode = "video"
    use_delta_geo_bias: bool = False
    use_metric_3d_rope: bool = False

    epi: EpiAdapterConfig = field(default_factory=EpiAdapterConfig)
    geo_heads: GeoHeadsConfig = field(default_factory=GeoHeadsConfig)
    ttba: TTBAConfig = field(default_factory=TTBAConfig)
    rope3d: Metric3DRoPEConfig = field(default_factory=Metric3DRoPEConfig)
    delta_bias: DeltaGeoBiasConfig = field(default_factory=DeltaGeoBiasConfig)
    sf2: SpatialForcing2Config = field(default_factory=SpatialForcing2Config)
    flow_expert: FlowExpertConfig = field(default_factory=FlowExpertConfig)
    loss_weights: LossWeightsConfig = field(default_factory=LossWeightsConfig)

    def __post_init__(self) -> None:
        if self.l_geo not in (12, 16):
            raise ValueError(f"l_geo must be 12 or 16, got {self.l_geo}")
        if self.stem_type not in ("epi_adapter", "da3_small"):
            raise ValueError(f"Unsupported stem_type: {self.stem_type}")
        if self.viewset_mode not in ("video", "multiview", "robot_wrist_exo"):
            raise ValueError(f"Unsupported viewset_mode: {self.viewset_mode}")
        if len(self.full_attn_layers) + len(self.deltanet_layers) != self.num_layers:
            raise ValueError("full_attn_layers + deltanet_layers must partition num_layers")
        if set(self.full_attn_layers) & set(self.deltanet_layers):
            raise ValueError("full_attn_layers and deltanet_layers must be disjoint")

    @property
    def lower_full_attn_layers(self) -> Tuple[int, ...]:
        return tuple(l for l in self.full_attn_layers if l <= self.l_geo)

    @property
    def upper_full_attn_layers(self) -> Tuple[int, ...]:
        return tuple(l for l in self.full_attn_layers if l > self.l_geo)

    @property
    def upper_deltanet_layers(self) -> Tuple[int, ...]:
        return tuple(l for l in self.deltanet_layers if l > self.l_geo)

    @classmethod
    def qwen35_9b(
        cls, l_geo: int = 16, stem_type: StemType = "epi_adapter", viewset_mode: ViewSetMode = "video"
    ) -> "SpatialV2Config":
        return cls(l_geo=l_geo, stem_type=stem_type, viewset_mode=viewset_mode)

    @classmethod
    def tiny(
        cls, l_geo: int = 16, stem_type: StemType = "epi_adapter", viewset_mode: ViewSetMode = "video"
    ) -> "SpatialV2Config":
        return cls(
            hidden_size=128,
            num_attention_heads=4,
            head_dim=32,
            l_geo=l_geo,
            stem_type=stem_type,
            viewset_mode=viewset_mode,
            epi=EpiAdapterConfig(vit_hidden_size=64, fine_dim=32, d_model=64, num_blocks=2, num_heads=4, da3_small_dim=48),
            geo_heads=GeoHeadsConfig(
                depth_hidden_dim=32, depth_cross_blocks=1, depth_num_heads=4,
                flow_horizons=(1,), pose_hidden_dim=64, pose_num_layers=2, pose_num_heads=4, pose_refine_iters=2,
            ),
            rope3d=Metric3DRoPEConfig(num_heads=4, head_dim=32, rotary_dim=32, fourier_bands=4, injector_hidden_dim=64),
            delta_bias=DeltaGeoBiasConfig(num_heads=4, cue_dim=4),
            sf2=SpatialForcing2Config(tap_layers=(16, 24), teacher_dim=64, probe_hidden_dim=64, gram_num_samples=32),
            flow_expert=FlowExpertConfig(
                tap_layers=(12, 16, 24), d_model=64, num_layers=2, num_heads=4, mlp_ratio=2.0,
                action_dim=7, chunk_size=8, proprio_dim=8, default_ode_steps=4,
            ),
        )


@dataclass
class ViewSetBatch:
    """Order-agnostic ViewSet-Unified metadata for arbitrary N views."""

    mode: ViewSetMode
    stream_ids: torch.Tensor  # [B, N] long
    timestamps: torch.Tensor  # [B, N] float
    is_video: torch.Tensor  # [B, N] float
    view_mask: torch.Tensor  # [B, N] bool
    temporal_merge_allowed: torch.Tensor  # [B, N-1] bool
    mrope_time_ids: torch.Tensor  # [B, N] long


def build_viewset_batch(
    mode: ViewSetMode,
    batch_size: int,
    num_views: int,
    stream_ids: Optional[Sequence[int] | torch.Tensor] = None,
    timestamps: Optional[Sequence[float] | torch.Tensor] = None,
    valid_counts: Optional[Sequence[int]] = None,
    device: Optional[torch.device] = None,
) -> ViewSetBatch:
    """Pack ViewSet-Unified metadata and cross-camera temporal_patch=2 isolation mask."""
    if num_views < 1:
        raise ValueError(f"num_views must be >= 1, got {num_views}")

    if stream_ids is None:
        if mode == "video":
            s_ids = torch.zeros((batch_size, num_views), dtype=torch.long, device=device)
        elif mode == "multiview":
            s_ids = torch.arange(num_views, dtype=torch.long, device=device).unsqueeze(0).expand(batch_size, -1).clone()
        elif mode == "robot_wrist_exo":
            s_ids = (torch.arange(num_views, dtype=torch.long, device=device) % 2).unsqueeze(0).expand(batch_size, -1).clone()
        else:
            raise ValueError(f"Unsupported ViewSetMode: {mode}")
    else:
        s_ids = torch.as_tensor(stream_ids, dtype=torch.long, device=device)
        s_ids = s_ids.unsqueeze(0).expand(batch_size, -1).clone() if s_ids.ndim == 1 else s_ids.clone()

    if timestamps is None:
        if mode == "video":
            ts = torch.linspace(0.0, 1.0, num_views, device=device).unsqueeze(0).expand(batch_size, -1).clone()
        elif mode == "multiview":
            ts = torch.zeros((batch_size, num_views), dtype=torch.float32, device=device)
        else:
            pair_idx = (torch.arange(num_views, device=device) // 2).float()
            ts = (pair_idx / max(float(pair_idx.max().item()), 1.0)).unsqueeze(0).expand(batch_size, -1).clone()
    else:
        ts = torch.as_tensor(timestamps, dtype=torch.float32, device=device)
        ts = ts.unsqueeze(0).expand(batch_size, -1).clone() if ts.ndim == 1 else ts.clone()

    is_video = torch.full((batch_size, num_views), 1.0 if mode == "video" else 0.0, dtype=torch.float32, device=device)
    view_mask = torch.ones((batch_size, num_views), dtype=torch.bool, device=device)
    if valid_counts is not None:
        for b, cnt in enumerate(valid_counts):
            view_mask[b, cnt:] = False

    if num_views > 1:
        temporal_merge_allowed = (
            (s_ids[:, :-1] == s_ids[:, 1:])
            & view_mask[:, :-1]
            & view_mask[:, 1:]
            & (is_video[:, :-1] > 0.5)
            & (is_video[:, 1:] > 0.5)
        )
    else:
        temporal_merge_allowed = torch.zeros((batch_size, 0), dtype=torch.bool, device=device)

    if mode == "video":
        mrope_time_ids = torch.arange(num_views, dtype=torch.long, device=device).unsqueeze(0).expand(batch_size, -1).clone()
    elif mode == "multiview":
        mrope_time_ids = torch.zeros((batch_size, num_views), dtype=torch.long, device=device)
    else:
        mrope_time_ids = (torch.arange(num_views, dtype=torch.long, device=device) // 2).unsqueeze(0).expand(batch_size, -1).clone()

    return ViewSetBatch(mode, s_ids, ts, is_video, view_mask, temporal_merge_allowed, mrope_time_ids)


# ---------------------------------------------------------------------------
# Spatial-V2 Unified End-to-End G0 Configuration & Modular Registry
# ---------------------------------------------------------------------------


@dataclass
class NativeDepthConfig:
    """Native distilled metric log-depth, single focal scaling, SE(3) residual, gravity & ScaleAnchor."""

    d_in: int = 3072
    d_hidden: int = 256
    min_depth: float = 1e-2
    max_depth: float = 100.0
    min_log_var: float = -6.0
    max_log_var: float = 4.0
    max_rot_step_rad: float = 0.25
    max_trans_step_m: float = 0.35
    max_fov_step: float = 0.35
    depth_fov_norm: bool = True
    use_scale_anchor: bool = True
    use_4d_flow: bool = True
    flow_horizons: Tuple[int, ...] = (-1, 1, 4, 16)
    rope_max_coord: int = 27


@dataclass
class GeoControlSlotsConfig:
    """K=32 soft grounding/motion slots (1 camera/scale + 31 entity/region slots)."""

    num_slots: int = 32
    slot_dim: int = 256
    stem_dim: int = 64
    mask_size: int = 28
    num_heads: int = 8
    multiscale_grid_sizes: Tuple[int, ...] = (4, 8)
    flow_horizons: Tuple[int, ...] = (-1, 1, 4, 16)
    slot_inject_layers: Tuple[int, ...] = (16, 24)
    streaming_window: int = 8
    streaming_overlap: int = 2
    # Spatial-V2 v1.0 structured SE(3) slot options (legacy default preserves 100% identical behavior)
    implementation: Literal["legacy", "structured_se3"] = "legacy"
    num_query_proposals: int = 5
    fusion_mode: Literal["topk_mahal", "top1_precision"] = "topk_mahal"
    irls_iters: int = 2
    mv_irls_iters: int = 2
    mahal_gate_sigma: float = 1.8
    lateral_min_sigma: float = 0.06
    presence_tau: float = 0.50
    # Spatial-V2 v1.1 differentiable SE(3) relational slots + zero-gate trap & WholeVisMask25 controls
    # (ALL default off/legacy -> 0 extra params, exact 0.0 legacy parity!)
    enable_relational_slots: bool = False
    relational_topk_slots: int = 4
    relational_tau_max: float = 64.0
    slot_gate_init: float = 0.0
    whole_vis_mask_prob: float = 0.0
    # Stage-3 `AuxSlotReadout` (BS4 `Arm R2`): dense chiral-bearing / yaw / distance / size / count readout
    # over the injected slot tokens. Default off -> 0 extra params and exact 0.0 legacy parity.
    use_aux_slot_readout: bool = False
    aux_slot_readout_weight: float = 0.2
    aux_slot_readout_hidden: int = 256


@dataclass
class MicroGrounderConfig:
    """Native in-checkpoint QwenMicroGrounder executed at the L8 grounding boundary (v1.0)."""

    enabled: bool = False
    d_model: int = 256
    d_fpn: int = 128
    num_heads: int = 8
    num_vl_layers: int = 2
    top_k: int = 5
    mask_size: int = 28
    dropout: float = 0.15
    text_noise_std: float = 0.0
    soft_argmax_temp: float = 0.15
    use_roi_refine: bool = True
    use_mid_tap: bool = True
    use_rgb_stem: bool = True
    use_postmerge_branch: bool = True
    use_dual_text: bool = True
    mid_vision_block: int = 17
    grounding_lm_layer: int = 8
    presence_tau: float = 0.50
    view_chunk_size: int = 4


@dataclass
class VisionLoRAConfig:
    """In-place rank-r LoRA on shared Qwen3.5 vision tail blocks + merger (B=0 step-0 identity)."""

    enabled: bool = False
    rank: int = 16
    alpha: float = 32.0
    start_block: int = 25
    end_block: int = 27
    include_merger: bool = True
    freeze_base_vision: bool = False


@dataclass
class ArmCV1Config:
    """Arm C temporal attention and KV-cache controls (legacy default preserves existing behavior)."""

    attention_mode: Literal["legacy", "bidirectional", "timestamp_causal", "mixed"] = "legacy"
    max_kv_views: int = 8
    expose_rel_depth_full: bool = True


@dataclass
class FastDeltaNetConfig:
    """GatedDeltaNet chunk solver backend dispatch (training-safe vs inference-only Triton)."""

    backend: Literal["reference", "solve_triangular", "triton_fwdsub"] = "reference"
    chunk_size: int = 64


@dataclass
class NavV1Config:
    """Navigation action head v1.0 options (factorized STOP + native spatial conditioning)."""

    factorized_stop: bool = False
    native_spatial_conditioning: bool = False
    stop_threshold: float = 0.5
    horizon_steps: int = 1


@dataclass
class ServingConfig:
    """Inference-only serving controls (CUDA graphs and optional action-only L24 exit)."""

    cuda_graph: bool = False
    action_exit_layer: Optional[int] = None


@dataclass
class GaugeTwinConfig:
    """Exact matched-pair GaugeTwin geometric/temporal augmentation toggles."""

    enabled: bool = False
    intrinsics: bool = True
    mirror: bool = True
    reversal: bool = True
    reference_change: bool = True


@dataclass
class VLAActionHeadConfig:
    """Unified VLA readout configuration (QwenOFT / FlowExpert / NavActionHead)."""

    vla_head_mode: VLAHeadMode = "qwen_oft"
    tap_layers: Tuple[int, ...] = (12, 16, 24)
    d_model: int = 512
    num_heads: int = 8
    action_dim: int = 7
    chunk_size: int = 8
    proprio_dim: int = 8
    nav_num_actions: int = 4  # STOP, FORWARD, TURN_LEFT, TURN_RIGHT
    detach_backbone: bool = False
    # BS4 Candidate #1: Canonical robot-frame contact conditioning (`r_target = p_target^base - p_gripper^base`)
    # Strictly default False -> 0 extra params, 0 extra ops, exact 0.0 legacy identity!
    canonical_contact_conditioning: bool = False
    canonical_contact_dim: int = 24
    canonical_pair_consistency_weight: float = 0.35
    canonical_contact_aux_weight: float = 0.50


@dataclass
class SpatialV2UnifiedConfig:
    """Modular 1-flag configuration for the unified end-to-end Spatial-V2 G0 base."""

    frontend: UnifiedFrontendType = "arm_c_native"
    depth_fov_norm: bool = True
    use_geo_slots: bool = True
    use_4d_flow: bool = True
    use_gauge_twins: bool = False
    vla_head_mode: VLAHeadMode = "qwen_oft"
    streaming_mode: bool = False
    allow_compact_fallback: bool = False
    allow_surrogate_tokenizer: bool = False
    trunk_mode: Literal["last4", "lora16", "frozen"] = "last4"
    lora_rank: int = 16
    lora_alpha: float = 32.0
    unfreeze_last_k: int = 4
    tap_layers: Tuple[int, ...] = (16, 24)
    grid_hw: Tuple[int, int] = (20, 20)
    hidden_size: int = 4096
    tiny: bool = False
    zhi_loss_weight: float = 0.0

    native_depth: NativeDepthConfig = field(default_factory=NativeDepthConfig)
    geo_slots: GeoControlSlotsConfig = field(default_factory=GeoControlSlotsConfig)
    gauge_twins: GaugeTwinConfig = field(default_factory=GaugeTwinConfig)
    vla_head: VLAActionHeadConfig = field(default_factory=VLAActionHeadConfig)
    micro_grounder: MicroGrounderConfig = field(default_factory=MicroGrounderConfig)
    vision_lora: VisionLoRAConfig = field(default_factory=VisionLoRAConfig)
    arm_c: ArmCV1Config = field(default_factory=ArmCV1Config)
    fast_deltanet: FastDeltaNetConfig = field(default_factory=FastDeltaNetConfig)
    nav: NavV1Config = field(default_factory=NavV1Config)
    serving: ServingConfig = field(default_factory=ServingConfig)

    def __post_init__(self) -> None:
        self.native_depth.depth_fov_norm = bool(self.depth_fov_norm)
        self.native_depth.use_4d_flow = bool(self.use_4d_flow)
        self.gauge_twins.enabled = bool(self.use_gauge_twins)
        self.vla_head.vla_head_mode = self.vla_head_mode
        if self.frontend not in ("arm_c_native", "da3_nested", "corresp_stem"):
            raise ValueError(f"Unsupported frontend={self.frontend!r}")
        if self.vla_head_mode not in ("qwen_oft", "flow_expert", "nav_head", "none"):
            raise ValueError(f"Unsupported vla_head_mode={self.vla_head_mode!r}")
        if self.geo_slots.implementation not in ("legacy", "structured_se3"):
            raise ValueError(f"Unsupported slots.implementation={self.geo_slots.implementation!r}")
        if self.arm_c.attention_mode not in ("legacy", "bidirectional", "timestamp_causal", "mixed"):
            raise ValueError(f"Unsupported arm_c.attention_mode={self.arm_c.attention_mode!r}")
        if self.fast_deltanet.backend not in ("reference", "solve_triangular", "triton_fwdsub"):
            raise ValueError(f"Unsupported fast_deltanet.backend={self.fast_deltanet.backend!r}")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SpatialV2UnifiedConfig":
        d = dict(data)
        if isinstance(d.get("native_depth"), dict):
            nd = dict(d["native_depth"])
            if "flow_horizons" in nd:
                nd["flow_horizons"] = tuple(nd["flow_horizons"])
            d["native_depth"] = NativeDepthConfig(**nd)
        if isinstance(d.get("geo_slots"), dict):
            gs = dict(d["geo_slots"])
            for k in ("multiscale_grid_sizes", "flow_horizons", "slot_inject_layers"):
                if k in gs:
                    gs[k] = tuple(gs[k])
            d["geo_slots"] = GeoControlSlotsConfig(**gs)
        if isinstance(d.get("gauge_twins"), dict):
            d["gauge_twins"] = GaugeTwinConfig(**d["gauge_twins"])
        if isinstance(d.get("vla_head"), dict):
            vh = dict(d["vla_head"])
            if "tap_layers" in vh:
                vh["tap_layers"] = tuple(vh["tap_layers"])
            d["vla_head"] = VLAActionHeadConfig(**vh)
        if isinstance(d.get("micro_grounder"), dict):
            d["micro_grounder"] = MicroGrounderConfig(**d["micro_grounder"])
        if isinstance(d.get("vision_lora"), dict):
            d["vision_lora"] = VisionLoRAConfig(**d["vision_lora"])
        if isinstance(d.get("arm_c"), dict):
            d["arm_c"] = ArmCV1Config(**d["arm_c"])
        if isinstance(d.get("fast_deltanet"), dict):
            d["fast_deltanet"] = FastDeltaNetConfig(**d["fast_deltanet"])
        if isinstance(d.get("nav"), dict):
            d["nav"] = NavV1Config(**d["nav"])
        if isinstance(d.get("serving"), dict):
            d["serving"] = ServingConfig(**d["serving"])
        for k in ("tap_layers", "grid_hw"):
            if k in d and isinstance(d[k], list):
                d[k] = tuple(d[k])
        return cls(**d)

    @classmethod
    def spatial_v2_v1(
        cls,
        vla_head_mode: VLAHeadMode = "qwen_oft",
        tiny: bool = False,
        fast_deltanet_backend: Literal["reference", "solve_triangular", "triton_fwdsub"] = "solve_triangular",
        attention_mode: Literal["legacy", "bidirectional", "timestamp_causal", "mixed"] = "timestamp_causal",
        factorized_stop: bool = False,
        native_spatial_conditioning: bool = False,
        action_exit_layer: Optional[int] = None,
        canonical_contact_conditioning: Optional[bool] = None,
        enable_relational_slots: bool = True,
        relational_topk_slots: int = 4,
        relational_tau_max: float = 64.0,
        slot_gate_init: float = 0.25,
        whole_vis_mask_prob: float = 0.25,
        zhi_loss_weight: float = 0.30,
        use_aux_slot_readout: bool = False,
        aux_slot_readout_weight: float = 0.2,
    ) -> "SpatialV2UnifiedConfig":
        """Canonical Spatial-V2 v1.1 recipe enabling all promoted Blue-Sky winners cleanly."""
        use_canon = (vla_head_mode == "qwen_oft") if canonical_contact_conditioning is None else bool(canonical_contact_conditioning)
        if tiny:
            base = cls.tiny_g0(vla_head_mode=vla_head_mode)
            base.zhi_loss_weight = float(zhi_loss_weight)
            base.vla_head.canonical_contact_conditioning = use_canon
            base.geo_slots.implementation = "structured_se3"
            base.geo_slots.enable_relational_slots = bool(enable_relational_slots)
            base.geo_slots.relational_topk_slots = int(relational_topk_slots)
            base.geo_slots.relational_tau_max = float(relational_tau_max)
            base.geo_slots.slot_gate_init = float(slot_gate_init)
            base.geo_slots.whole_vis_mask_prob = float(whole_vis_mask_prob)
            base.geo_slots.use_aux_slot_readout = bool(use_aux_slot_readout)
            base.geo_slots.aux_slot_readout_weight = float(aux_slot_readout_weight)
            base.geo_slots.aux_slot_readout_hidden = 64
            base.micro_grounder = MicroGrounderConfig(
                enabled=True,
                d_model=64,
                d_fpn=32,
                num_heads=4,
                num_vl_layers=1,
                top_k=5,
                mask_size=28,
                mid_vision_block=2,
                grounding_lm_layer=8,
            )
            base.vision_lora = VisionLoRAConfig(
                enabled=True,
                rank=8,
                alpha=16.0,
                start_block=2,
                end_block=4,
                include_merger=True,
            )
            base.arm_c = ArmCV1Config(attention_mode=attention_mode, max_kv_views=8, expose_rel_depth_full=True)
            base.fast_deltanet = FastDeltaNetConfig(backend=fast_deltanet_backend, chunk_size=64)
            base.nav = NavV1Config(
                factorized_stop=factorized_stop,
                native_spatial_conditioning=native_spatial_conditioning,
            )
            base.serving = ServingConfig(cuda_graph=False, action_exit_layer=action_exit_layer)
            return base

        return cls(
            frontend="arm_c_native",
            depth_fov_norm=True,
            use_geo_slots=True,
            use_4d_flow=True,
            use_gauge_twins=False,
            vla_head_mode=vla_head_mode,
            zhi_loss_weight=float(zhi_loss_weight),
            vla_head=VLAActionHeadConfig(
                vla_head_mode=vla_head_mode,
                canonical_contact_conditioning=use_canon,
            ),
            geo_slots=GeoControlSlotsConfig(
                num_slots=32,
                slot_dim=256,
                implementation="structured_se3",
                num_query_proposals=5,
                fusion_mode="topk_mahal",
                irls_iters=2,
                mv_irls_iters=2,
                mahal_gate_sigma=1.8,
                lateral_min_sigma=0.06,
                enable_relational_slots=bool(enable_relational_slots),
                relational_topk_slots=int(relational_topk_slots),
                relational_tau_max=float(relational_tau_max),
                slot_gate_init=float(slot_gate_init),
                whole_vis_mask_prob=float(whole_vis_mask_prob),
                use_aux_slot_readout=bool(use_aux_slot_readout),
                aux_slot_readout_weight=float(aux_slot_readout_weight),
            ),
            micro_grounder=MicroGrounderConfig(
                enabled=True,
                d_model=256,
                d_fpn=128,
                num_heads=8,
                num_vl_layers=2,
                top_k=5,
                mask_size=28,
                mid_vision_block=17,
                grounding_lm_layer=8,
            ),
            vision_lora=VisionLoRAConfig(
                enabled=True,
                rank=16,
                alpha=32.0,
                start_block=25,
                end_block=27,
                include_merger=True,
            ),
            arm_c=ArmCV1Config(attention_mode=attention_mode, max_kv_views=8, expose_rel_depth_full=True),
            fast_deltanet=FastDeltaNetConfig(backend=fast_deltanet_backend, chunk_size=64),
            nav=NavV1Config(
                factorized_stop=factorized_stop,
                native_spatial_conditioning=native_spatial_conditioning,
            ),
            serving=ServingConfig(cuda_graph=False, action_exit_layer=action_exit_layer),
        )

    @classmethod
    def tiny_g0(
        cls,
        frontend: UnifiedFrontendType = "arm_c_native",
        vla_head_mode: VLAHeadMode = "qwen_oft",
        use_geo_slots: bool = True,
        use_4d_flow: bool = True,
        depth_fov_norm: bool = True,
        use_gauge_twins: bool = False,
        streaming_mode: bool = False,
    ) -> "SpatialV2UnifiedConfig":
        return cls(
            frontend=frontend,
            depth_fov_norm=depth_fov_norm,
            use_geo_slots=use_geo_slots,
            use_4d_flow=use_4d_flow,
            use_gauge_twins=use_gauge_twins,
            vla_head_mode=vla_head_mode,
            streaming_mode=streaming_mode,
            allow_compact_fallback=True,
            allow_surrogate_tokenizer=True,
            hidden_size=128,
            grid_hw=(8, 8),
            tiny=True,
            native_depth=NativeDepthConfig(
                d_in=128,
                d_hidden=64,
                depth_fov_norm=depth_fov_norm,
                use_4d_flow=use_4d_flow,
                flow_horizons=(-1, 1, 4, 16),
            ),
            geo_slots=GeoControlSlotsConfig(
                num_slots=32,
                slot_dim=64,
                stem_dim=32,
                mask_size=28,
                num_heads=4,
                multiscale_grid_sizes=(2, 4),
                flow_horizons=(-1, 1, 4, 16),
                slot_inject_layers=(16, 24),
                streaming_window=4,
                streaming_overlap=1,
            ),
            vla_head=VLAActionHeadConfig(
                vla_head_mode=vla_head_mode,
                tap_layers=(12, 16, 24),
                d_model=64,
                num_heads=4,
                action_dim=7,
                chunk_size=8,
                proprio_dim=8,
                nav_num_actions=4,
                detach_backbone=False,
            ),
        )


MODEL_REGISTRY: Dict[str, Dict[str, Any]] = {
    "g0_arm_c_qwen_oft": {
        "frontend": "arm_c_native",
        "depth_fov_norm": True,
        "use_geo_slots": True,
        "use_4d_flow": True,
        "use_gauge_twins": False,
        "vla_head_mode": "qwen_oft",
    },
    "g0_arm_c_flow_expert": {
        "frontend": "arm_c_native",
        "depth_fov_norm": True,
        "use_geo_slots": True,
        "use_4d_flow": True,
        "use_gauge_twins": False,
        "vla_head_mode": "flow_expert",
    },
    "g0_arm_c_nav": {
        "frontend": "arm_c_native",
        "depth_fov_norm": True,
        "use_geo_slots": True,
        "use_4d_flow": True,
        "use_gauge_twins": False,
        "vla_head_mode": "nav_head",
    },
    "g0_arm_c_qa_only": {
        "frontend": "arm_c_native",
        "depth_fov_norm": True,
        "use_geo_slots": True,
        "use_4d_flow": True,
        "use_gauge_twins": False,
        "vla_head_mode": "none",
    },
    "g0_arm_c_tiny": {
        "tiny": True,
        "frontend": "arm_c_native",
        "depth_fov_norm": True,
        "use_geo_slots": True,
        "use_4d_flow": True,
        "use_gauge_twins": False,
        "vla_head_mode": "qwen_oft",
    },
    "spatial_v2_v1": {
        "_recipe": "spatial_v2_v1",
        "vla_head_mode": "qwen_oft",
        "tiny": False,
    },
    "spatial_v2_v1_tiny": {
        "_recipe": "spatial_v2_v1",
        "vla_head_mode": "qwen_oft",
        "tiny": True,
    },
}


def build_unified_config(preset: str = "g0_arm_c_qwen_oft", **overrides: Any) -> SpatialV2UnifiedConfig:
    """Build a SpatialV2UnifiedConfig from the modular registry with 1-flag overrides."""
    if preset not in MODEL_REGISTRY:
        raise KeyError(f"Unknown Spatial-V2 preset {preset!r}. Available: {sorted(MODEL_REGISTRY.keys())}")
    spec = dict(MODEL_REGISTRY[preset])
    spec.update(overrides)
    if spec.pop("_recipe", None) == "spatial_v2_v1":
        return SpatialV2UnifiedConfig.spatial_v2_v1(**spec)
    if spec.pop("tiny", False):
        return SpatialV2UnifiedConfig.tiny_g0(**spec)
    return SpatialV2UnifiedConfig(**spec)

