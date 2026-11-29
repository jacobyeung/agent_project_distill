"""Spatial-V2 clean-sheet GeoLoop-Delta + Spatial-Forcing^2 PyTorch modules."""

from .arm_c_loader import (
    ArmCLoadManifest,
    ArmCPretrainedTrunk,
    ArmCTrunkOutput,
    TinyArmCTrunk,
)
from .causal_arm_c import (
    arm_c_kv_cache_context,
    build_timestamp_causal_token_mask,
    build_timestamp_causal_view_mask,
)
from .config import (
    ArmCV1Config,
    DeltaGeoBiasConfig,
    EpiAdapterConfig,
    FastDeltaNetConfig,
    FlowExpertConfig,
    GaugeTwinConfig,
    GeoControlSlotsConfig,
    GeoHeadsConfig,
    LossWeightsConfig,
    MODEL_REGISTRY,
    Metric3DRoPEConfig,
    MicroGrounderConfig,
    NativeDepthConfig,
    NavV1Config,
    QWEN35_9B_DELTANET_LAYERS,
    QWEN35_9B_FULL_ATTN_LAYERS,
    ServingConfig,
    SpatialForcing2Config,
    SpatialV2Config,
    SpatialV2UnifiedConfig,
    TTBAConfig,
    VLAActionHeadConfig,
    ViewSetBatch,
    VisionLoRAConfig,
    build_unified_config,
    build_viewset_batch,
)
from .fast_deltanet import (
    install_fast_deltanet_backend,
    make_chunk_gated_delta_rule,
    solve_tril_inv_triangular,
    solve_tril_inv_triton_fwdsub,
)
from .micro_grounder import QwenMicroGrounder, QwenMicroGrounderOutput
from .nav_head import FactorizedNavActionHead, build_differentiable_polar_freespace_grid
from .qwen_vision_features import (
    QwenVisionFeaturesOutput,
    QwenVisionLoRALinear,
    extract_qwen_vision_features,
    install_qwen_vision_lora,
)
from .stream_state import ArmCKVCache, ObservationKey, StreamState, StructuredEntityState
from .epi_adapter import (
    DA3SmallStemAdapter, EpiAdapter, EpiAdapterOutput, EpiBlock,
    RMSNorm, apply_2d_axial_rope, pack_views_for_temporal_patch2, prevent_temporal_patch_bleeding,
)
from .geo_heads import (
    GeoDepthHead, GeoDepthOutput, GeoPoseHead, GeoPoseOutput,
    build_intrinsics_matrix, compute_gravity_leveled_poses, compute_plucker_rays,
    matrix_to_rotation_6d, project_points, rotation_6d_to_matrix,
    se3_exp, se3_log, so3_exp, so3_log, unproject_depth,
)
from .losses import DecoupledDepthLoss, PoseAnd4DLoss, SpatialForcing2Loss, SpatialV2CompositeLoss
from .metric_3d_rope import DeltaGeoBias, Metric3DRoPE, PluckerGeoInjector, apply_rope_phases, deltanet_3d_step
from .native_depth import (
    NativeGeometryOutput,
    NativeMetricDepthHead,
    NativePoseScaleGravityHead,
    apply_single_focal_scaling,
    build_signed_intrinsics_matrix,
)
from .native_slots import (
    DifferentiableMasklet3DLifter,
    GatedSlotCrossAttention,
    GeoControlSlots,
    GeoControlSlotsOutput,
    GeoSlotStreamState,
    HighResRGBStem,
    PerViewLiftOutput,
    QMGSE3BridgeOutput,
    QMGToSE3SlotBridge,
    SE3PrecisionBeliefFuser,
    StructuredSE3ControlSlots,
    build_differentiable_box_grid,
)
from .ttba import TTBA, TTBADiagnostics, TTBAOutput, compute_ray_yaw_disagreement_deg
from .vla_expert import ActionDistributionOutput, FlowExpert, FlowMemoryCache, NavActionHead, QwenOFTHead

__all__ = [
    "QWEN35_9B_FULL_ATTN_LAYERS", "QWEN35_9B_DELTANET_LAYERS", "SpatialV2Config",
    "SpatialV2UnifiedConfig", "MODEL_REGISTRY", "build_unified_config",
    "NativeDepthConfig", "GeoControlSlotsConfig", "GaugeTwinConfig", "VLAActionHeadConfig",
    "EpiAdapterConfig", "GeoHeadsConfig", "TTBAConfig", "Metric3DRoPEConfig",
    "DeltaGeoBiasConfig", "SpatialForcing2Config", "FlowExpertConfig", "LossWeightsConfig",
    "ViewSetBatch", "build_viewset_batch", "RMSNorm", "EpiBlock", "EpiAdapter",
    "EpiAdapterOutput", "DA3SmallStemAdapter", "apply_2d_axial_rope",
    "pack_views_for_temporal_patch2", "prevent_temporal_patch_bleeding", "GeoDepthHead", "GeoDepthOutput", "GeoPoseHead",
    "GeoPoseOutput", "so3_exp", "so3_log", "se3_exp", "se3_log", "rotation_6d_to_matrix",
    "matrix_to_rotation_6d", "build_intrinsics_matrix", "compute_gravity_leveled_poses",
    "compute_plucker_rays", "unproject_depth", "project_points", "TTBA", "TTBAOutput",
    "TTBADiagnostics", "compute_ray_yaw_disagreement_deg", "Metric3DRoPE",
    "PluckerGeoInjector", "DeltaGeoBias", "apply_rope_phases", "deltanet_3d_step",
    "SpatialForcing2Loss", "DecoupledDepthLoss", "PoseAnd4DLoss", "SpatialV2CompositeLoss",
    "FlowExpert", "FlowMemoryCache", "ActionDistributionOutput", "QwenOFTHead", "NavActionHead",
    "ArmCLoadManifest", "ArmCPretrainedTrunk", "ArmCTrunkOutput", "TinyArmCTrunk",
    "NativeGeometryOutput", "NativeMetricDepthHead", "NativePoseScaleGravityHead",
    "apply_single_focal_scaling", "build_signed_intrinsics_matrix",
    "GeoSlotStreamState", "GeoControlSlotsOutput", "HighResRGBStem",
    "build_differentiable_box_grid", "GeoControlSlots", "GatedSlotCrossAttention",
]
