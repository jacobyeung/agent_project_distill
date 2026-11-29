"""Typed streaming runtime state for Spatial-V2 v1.0 (`StreamState`, `ArmCKVCache`, `StructuredEntityState`).

Enforces:
  - Explicit observation identity `(episode_id, camera_id, frame_id)` so simultaneous multi-camera
    views (e.g., LIBERO agent + wrist sharing identical timestamp) are distinguished cleanly and
    never double-fused into entity beliefs.
  - Functional state updates (returns next state explicitly; zero in-place mutation during training
    activation checkpointing!).
  - Bounded FIFO eviction for `ArmCKVCache` and explicit `reset()` on episode boundaries.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

import torch


@dataclass(frozen=True)
class ObservationKey:
    """Unique identity for a single camera frame observation."""

    episode_id: str
    camera_id: int
    frame_id: int


@dataclass
class ArmCKVCache:
    """Explicit bounded per-global-layer KV cache for streaming Arm C inference.

    Each entry in `layer_kv[layer_idx]` stores `(k, v)` of shape `[B, H, N_views * T_per_view, D_head]`.
    """

    max_views: int = 8
    tokens_per_view: int = 0
    layer_kv: Dict[int, Tuple[torch.Tensor, torch.Tensor]] = field(default_factory=dict)
    observation_keys: List[ObservationKey] = field(default_factory=list)
    timestamps: List[float] = field(default_factory=list)
    episode_id: str = ""

    @classmethod
    def empty(cls, max_views: int = 8, episode_id: str = "") -> "ArmCKVCache":
        return cls(max_views=int(max_views), episode_id=str(episode_id))

    @property
    def num_cached_views(self) -> int:
        return len(self.timestamps)

    def clone_with_append(
        self,
        new_layer_kv: Dict[int, Tuple[torch.Tensor, torch.Tensor]],
        new_obs_keys: List[ObservationKey],
        new_timestamps: List[float],
        tokens_per_view: int,
    ) -> "ArmCKVCache":
        """Functional append + bounded FIFO eviction (never mutates `self` in place)."""
        all_keys = list(self.observation_keys) + list(new_obs_keys)
        all_ts = list(self.timestamps) + [float(t) for t in new_timestamps]
        drop_views = max(0, len(all_ts) - int(self.max_views))
        keep_keys = all_keys[drop_views:]
        keep_ts = all_ts[drop_views:]
        drop_toks = drop_views * int(tokens_per_view)

        trimmed_kv: Dict[int, Tuple[torch.Tensor, torch.Tensor]] = {}
        for lid, (k_full, v_full) in new_layer_kv.items():
            if drop_toks > 0:
                trimmed_kv[lid] = (k_full[:, :, drop_toks:, :].contiguous(), v_full[:, :, drop_toks:, :].contiguous())
            else:
                trimmed_kv[lid] = (k_full, v_full)

        return ArmCKVCache(
            max_views=self.max_views,
            tokens_per_view=int(tokens_per_view),
            layer_kv=trimmed_kv,
            observation_keys=keep_keys,
            timestamps=keep_ts,
            episode_id=self.episode_id,
        )

    def detach_state(self) -> "ArmCKVCache":
        return ArmCKVCache(
            max_views=self.max_views,
            tokens_per_view=self.tokens_per_view,
            layer_kv={lid: (k.detach(), v.detach()) for lid, (k, v) in self.layer_kv.items()},
            observation_keys=list(self.observation_keys),
            timestamps=list(self.timestamps),
            episode_id=self.episode_id,
        )


@dataclass
class StructuredEntityState:
    """Explicit FP32 SE(3) entity memory kept strictly separate from semantic descriptors."""

    pos_3d: torch.Tensor            # [B, E, 3] fp32 world/canonical centroids
    vel_3d: torch.Tensor            # [B, E, 3] fp32 world/canonical velocities (m/s)
    cov_3x3: torch.Tensor           # [B, E, 3, 3] fp32 SPD localization covariance
    cov_spatial_3x3: torch.Tensor   # [B, E, 3, 3] fp32 SPD physical object spread covariance
    semantic_desc: torch.Tensor     # [B, E, D] semantic descriptors
    conf: torch.Tensor              # [B, E] fp32 entity belief confidence in [0, 1]
    last_seen_ts: torch.Tensor      # [B, E] fp32 timestamp of last update

    def advance_dynamic(self, dt: torch.Tensor, process_sigma_per_s: float = 0.05) -> "StructuredEntityState":
        """Propagate entity positions and covariance forward by elapsed time `dt [B]` cleanly."""
        dt_f = dt.float().clamp(min=0.0)
        pos_next = self.pos_3d.float() + self.vel_3d.float() * dt_f[:, None, None]
        proc_var = (float(process_sigma_per_s) * dt_f) ** 2
        eye3 = torch.eye(3, device=self.cov_3x3.device, dtype=torch.float32).view(1, 1, 3, 3)
        cov_next = self.cov_3x3.float() + proc_var[:, None, None, None] * eye3
        cov_next = 0.5 * (cov_next + cov_next.transpose(-1, -2))
        return StructuredEntityState(
            pos_3d=pos_next,
            vel_3d=self.vel_3d.float(),
            cov_3x3=cov_next,
            cov_spatial_3x3=self.cov_spatial_3x3.float(),
            semantic_desc=self.semantic_desc,
            conf=self.conf.float(),
            last_seen_ts=self.last_seen_ts.float(),
        )

    def detach_state(self) -> "StructuredEntityState":
        return StructuredEntityState(
            pos_3d=self.pos_3d.detach(),
            vel_3d=self.vel_3d.detach(),
            cov_3x3=self.cov_3x3.detach(),
            cov_spatial_3x3=self.cov_spatial_3x3.detach(),
            semantic_desc=self.semantic_desc.detach(),
            conf=self.conf.detach(),
            last_seen_ts=self.last_seen_ts.detach(),
        )


@dataclass
class StreamState:
    """Unified typed runtime state keyed by `(episode_id, camera_id, frame_id)`."""

    episode_id: str = "default"
    seen_observations: Set[ObservationKey] = field(default_factory=set)
    arm_c_kv_cache: Optional[ArmCKVCache] = None
    slot_state: Optional[object] = None  # GeoSlotStreamState
    entity_state: Optional[StructuredEntityState] = None
    last_timestamp: Optional[torch.Tensor] = None  # [B]
    step_count: int = 0
    geometry_gauge: str = "gravity_leveled_view0"

    def has_seen(self, camera_id: int, frame_id: int) -> bool:
        return ObservationKey(self.episode_id, int(camera_id), int(frame_id)) in self.seen_observations

    def with_observations(
        self,
        obs_keys: List[ObservationKey],
        *,
        arm_c_kv_cache: Optional[ArmCKVCache] = None,
        slot_state: Optional[object] = None,
        entity_state: Optional[StructuredEntityState] = None,
        last_timestamp: Optional[torch.Tensor] = None,
        step_inc: int = 1,
    ) -> "StreamState":
        """Return a fresh updated StreamState (functional; never mutates prior checkpoint state)."""
        merged_seen = set(self.seen_observations)
        merged_seen.update(obs_keys)
        return StreamState(
            episode_id=self.episode_id,
            seen_observations=merged_seen,
            arm_c_kv_cache=arm_c_kv_cache if arm_c_kv_cache is not None else self.arm_c_kv_cache,
            slot_state=slot_state if slot_state is not None else self.slot_state,
            entity_state=entity_state if entity_state is not None else self.entity_state,
            last_timestamp=last_timestamp if last_timestamp is not None else self.last_timestamp,
            step_count=self.step_count + int(step_inc),
            geometry_gauge=self.geometry_gauge,
        )

    @classmethod
    def reset(cls, episode_id: str, max_kv_views: int = 8) -> "StreamState":
        return cls(
            episode_id=str(episode_id),
            seen_observations=set(),
            arm_c_kv_cache=ArmCKVCache(max_views=max_kv_views, episode_id=str(episode_id)),
            slot_state=None,
            entity_state=None,
            last_timestamp=None,
            step_count=0,
        )

    def detach_state(self) -> "StreamState":
        det_slot = (
            self.slot_state.detach_state()  # type: ignore[union-attr]
            if (self.slot_state is not None and hasattr(self.slot_state, "detach_state"))
            else self.slot_state
        )
        return StreamState(
            episode_id=self.episode_id,
            seen_observations=set(self.seen_observations),
            arm_c_kv_cache=self.arm_c_kv_cache.detach_state() if self.arm_c_kv_cache is not None else None,
            slot_state=det_slot,
            entity_state=self.entity_state.detach_state() if self.entity_state is not None else None,
            last_timestamp=self.last_timestamp.detach() if self.last_timestamp is not None else None,
            step_count=self.step_count,
            geometry_gauge=self.geometry_gauge,
        )
