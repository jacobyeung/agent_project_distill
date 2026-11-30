#!/usr/bin/env python3
"""Single-Checkpoint Pose-Free Closed-Loop Evaluator for Spatial-V2 on LIBERO-Spatial & LIBERO-Plus +Cam.

100% Single-Checkpoint Differentiable Inference Contract:
  - ZERO external detectors, ZERO external geometry/depth models, ZERO GT camera extrinsics!
  - Loads `LiberoSpatialV2PolicyModel` (`SpatialV2Stage2Model` + strict FP32 `LearnedGeoToBaseSE3Aligner`)
    so geometry-frame slot centers are transformed to robot-base coordinates (`geo_to_base_mode="learned_se3"`)
    BEFORE `CanonicalContactHead` computes `r_target_hat = p_target_base_hat - eef_pos_base`.
  - Calls `forward_unified(..., K=None, world_to_base_T=None, base_transform_valid=None)` with
    explicit `prompt_attention_mask` + `allow_full_prompt_slots=True` strictly on verified prompt-only
    instruction tokens (zero gold/assistant tokens).
  - Computes per-step adjacent-frame EEF velocity (`eef_t - eef_{t-1}`, `dt=1` step) across the entire
    rollout loop — matching `libero_contact_dataset.py:186-198` identically even when `replan_steps > 1`.
  - Fails closed if offline HF tokenizer is missing in real (non-tiny) mode, and explicitly verifies
    and logs the imported `libero` package root path + exact suite/episode IDs for both ordinary
    `LIBERO-Spatial` (500 eps, `LIBERO-master`) and `LIBERO-Plus +Cam` (376 eps, `LIBERO-plus-main`).
"""
from __future__ import annotations

import argparse
import collections
import glob
import hashlib
import importlib
import json
import math
import os
import pathlib
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import torch

THIS_DIR = Path(__file__).resolve().parent


def _resolve_code_root() -> Path:
    """Code root holding `spatial_v2/`: the parent of this directory first (portable on Orchard /tmp)."""
    for cand in (THIS_DIR.parent, Path("/scratch/jjyeung/orch_home_distill")):
        if (cand / "spatial_v2").is_dir():
            return cand
    return THIS_DIR.parent


ROOT = _resolve_code_root()
for _p in (str(THIS_DIR), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Simulator-side imports only (numpy + torch). The model stack (`geo_to_base`, `spatial_v2`, `transformers`,
# `safetensors`) loads lazily inside `SpatialV2LiberoPolicy`, so this file also runs in Orchard's `e_lb` MuJoCo env
# (torch 2.6 CPU, no transformers) and drives the model through `libero_policy_worker.py` in `e_sv`.
from libero_contact_dataset import (
    DEFAULT_POS_SCALE_M,
    LIBERO_SPATIAL_INSTRUCTIONS,
    ActionNormStats,
    quat_xyzw_to_axis_angle,
    tokenize_instruction,
)

DUMMY_ACTION = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, -1.0]
MAX_STEPS_BY_SUITE = {"libero_spatial": 220, "libero_object": 280, "libero_goal": 300, "libero_10": 520}
# Pinned LIBERO-Plus 'Camera Viewpoints' task ids (`kit/plus_camera_ids.json`, written by the Orchard kit's
# prep_checks.sh). The launcher passes `--plus-camera-ids ${ORCHARD_LIBERO_ROOT}/kit/plus_camera_ids.json`.
DEFAULT_PLUS_CAMERA_IDS = Path(
    os.environ.get("PLUS_CAMERA_IDS_JSON", "/project/community/jjyeung/45e92888780e/kit/plus_camera_ids.json")
)
WORKER_SCRIPT = THIS_DIR / "libero_policy_worker.py"
IPC_PREFIX = "IPC_JSON:"


def robot_state_from_obs(obs: Dict[str, Any]) -> np.ndarray:
    """Exact 8-D LIBERO robot proprioception matching `orchard_kit/kit/vl_eval.py::robot_state`."""
    return np.concatenate(
        [
            np.asarray(obs["robot0_eef_pos"], dtype=np.float64),
            quat_xyzw_to_axis_angle(obs["robot0_eef_quat"]),
            np.asarray(obs["robot0_gripper_qpos"], dtype=np.float64),
        ]
    ).astype(np.float32)


class AdjacentFrameVelocityTracker:
    """Per-step causal EEF velocity tracker (`eef_t - eef_{t-1}`, `dt=1` step).

    Matches `libero_contact_dataset.py:186-198` identically regardless of `replan_steps`:
      - Step `t == 0`: `[0, 0, 0]`
      - Step `t >= 1`: `((eef_t - eef_{t-1}) / pos_scale_m).astype(np.float32)`
    """

    def __init__(self, pos_scale_m: float = DEFAULT_POS_SCALE_M) -> None:
        self.pos_scale_m = float(pos_scale_m)
        self.history: List[np.ndarray] = []

    def reset(self) -> None:
        self.history.clear()

    def step(self, proprio: np.ndarray) -> np.ndarray:
        eef_t = np.asarray(proprio, dtype=np.float64).reshape(-1)[:3].copy()
        self.history.append(eef_t)
        if len(self.history) <= 1:
            return np.zeros(3, dtype=np.float32)
        return ((self.history[-1] - self.history[-2]) / self.pos_scale_m).astype(np.float32)


# ---------------------------------------------------------------------------
# Single-Checkpoint Pose-Free Policy Runtime (`<= 150 ms p95` Gate)
# ---------------------------------------------------------------------------


class SpatialV2LiberoPolicy:
    """Self-contained pose-free single-checkpoint Spatial-V2 policy wrapper for LIBERO & LIBERO-Plus +Cam."""

    def __init__(
        self,
        bundle_dir: str | Path,
        *,
        device: str | torch.device = "cpu",
        dtype: Optional[torch.dtype] = None,
        fast_deltanet_backend: str = "solve_triangular",
        action_exit_layer: Optional[int] = None,
        replan_steps: int = 8,
        qwen_hw: Optional[Tuple[int, int]] = None,
        da3_hw: Optional[Tuple[int, int]] = None,
        unmirror_x: bool = True,
        pos_scale_m: float = DEFAULT_POS_SCALE_M,
        tokenizer_path: Optional[str | Path] = None,
    ) -> None:
        self.bundle_dir = Path(bundle_dir)
        self.device = torch.device(device)
        self.dtype = dtype if dtype is not None else (torch.bfloat16 if self.device.type == "cuda" else torch.float32)
        self.replan_steps = max(1, int(replan_steps))
        self.unmirror_x = bool(unmirror_x)
        self.pos_scale_m = float(pos_scale_m)

        # Model stack imports stay local so the `e_lb` simulator process never needs transformers/safetensors.
        from spatial_v2.fast_deltanet import install_fast_deltanet_backend
        from train_spatial_v2_libero import (
            load_libero_policy_bundle,
            load_required_tokenizer,
            verify_all_vla_fp32_invariants,
        )

        # Load SpatialV2Stage2Model + FP32 LearnedGeoToBaseSE3Aligner (fails closed if aligner missing!)
        self.policy_model, self.load_meta = load_libero_policy_bundle(
            self.bundle_dir,
            device=self.device,
            param_dtype=self.dtype,
            gradient_checkpointing=False,
            offline=True,
            require_geo_to_base=True,
        )
        self.model = self.policy_model.s2
        self.policy_model.eval()
        self.model.eval()
        if self.model.vla_head_mode != "qwen_oft" or self.model.qwen_oft_head is None:
            raise RuntimeError(
                f"Bundle at {self.bundle_dir} does not have an active QwenOFTHead (vla_head_mode={self.model.vla_head_mode!r})."
            )

        # Verify 72/72 GatedDeltaNet + rotary + geometry + CanonicalContactHead + LearnedGeoToBaseSE3Aligner FP32!
        self.fp32_receipt = verify_all_vla_fp32_invariants(
            self.policy_model,
            check_canonical_head_fp32=True,
            check_geo_to_base_fp32=True,
        )
        self.geo_to_base_mode: str = (
            "learned_se3" if self.model.canonical_contact_conditioning else "disabled"
        )

        # Install optional fast GatedDeltaNet backend (`solve_triangular` or `triton_fwdsub` on CUDA)
        eff_backend = fast_deltanet_backend
        if eff_backend == "triton_fwdsub" and self.device.type != "cuda":
            eff_backend = "solve_triangular"
        self.fast_deltanet_backend = eff_backend
        if eff_backend != "reference":
            install_fast_deltanet_backend(self.model.lm, backend=eff_backend)

        n_layers = int(self.model.lm.model.language_model.config.num_hidden_layers)
        if action_exit_layer is not None:
            if not (1 <= int(action_exit_layer) <= n_layers):
                raise ValueError(f"action_exit_layer={action_exit_layer} out of range [1, {n_layers}]")
            self.action_exit_layer: Optional[int] = int(action_exit_layer)
        else:
            self.action_exit_layer = None

        # Read bundled image resolution & action_norm.json when co-located
        extra_meta = self._extract_extra_meta()
        default_q = (128, 128) if self.model.tiny else (320, 320)
        default_d = (112, 112) if self.model.tiny else (280, 280)
        self.qwen_hw: Tuple[int, int] = (
            tuple(int(x) for x in qwen_hw)
            if qwen_hw is not None
            else tuple(int(x) for x in extra_meta.get("qwen_hw", default_q))
        )
        self.da3_hw: Tuple[int, int] = (
            tuple(int(x) for x in da3_hw)
            if da3_hw is not None
            else tuple(int(x) for x in extra_meta.get("da3_hw", default_d))
        )
        self.seq_len = 16 if self.model.tiny else 48
        self.vocab_size = int(self.model.lm.config.text_config.vocab_size)

        norm_path = self.bundle_dir / "action_norm.json"
        if norm_path.is_file():
            self.action_norm = ActionNormStats.from_dict(json.loads(norm_path.read_text(encoding="utf-8")))
        else:
            self.action_norm = ActionNormStats.identity(gripper_convention="pm1")

        # Fail-closed offline HF tokenizer loading in real (non-tiny) mode!
        self.tokenizer, self.resolved_tokenizer_dir = load_required_tokenizer(
            [
                tokenizer_path,
                self.bundle_dir / "tokenizer",
                self.bundle_dir,
            ],
            is_tiny=bool(self.model.tiny),
        )

        self._tok_cache: Dict[str, Tuple[torch.Tensor, torch.Tensor]] = {}
        self._lang: str = ""
        self._vel_tracker = AdjacentFrameVelocityTracker(pos_scale_m=self.pos_scale_m)
        self.last_gripper_vel: Optional[np.ndarray] = None
        self._chunk_buf: Optional[np.ndarray] = None
        self._chunk_idx: int = 0
        self.latencies_ms: List[float] = []

        print(
            f"[LIBERO Eval Policy] bundle={self.bundle_dir} geo_to_base_mode={self.geo_to_base_mode} "
            f"canonical_contact={self.model.canonical_contact_conditioning} "
            f"fp32_canon_params={self.fp32_receipt['canonical_contact_fp32_params']} "
            f"fp32_aligner_params={self.fp32_receipt['geo_to_base_fp32_params']} "
            f"tokenizer={self.resolved_tokenizer_dir or ('tiny_surrogate' if self.model.tiny else 'MISSING')}",
            flush=True,
        )

    @property
    def chunk_shape(self) -> Tuple[int, int]:
        return int(self.model.vla_head_cfg.chunk_size), int(self.model.vla_head_cfg.action_dim)

    def _extract_extra_meta(self) -> Dict[str, Any]:
        for k in ("dtype_manifest", "bundle_config", "model_config"):
            sub = self.load_meta.get(k)
            if isinstance(sub, dict) and isinstance(sub.get("extra_metadata"), dict):
                return sub["extra_metadata"]
        return {}

    def reset(self, task_description: str) -> None:
        self._lang = str(task_description).strip()
        self._vel_tracker.reset()
        self.last_gripper_vel = None
        self._chunk_buf = None
        self._chunk_idx = 0

    def _get_lang_tokens(self, lang: str) -> Tuple[torch.Tensor, torch.Tensor]:
        if lang not in self._tok_cache:
            ids, mask = tokenize_instruction(
                lang,
                seq_len=self.seq_len,
                vocab_size=self.vocab_size,
                tokenizer=self.tokenizer,
                allow_surrogate=bool(self.model.tiny),
            )
            self._tok_cache[lang] = (ids.unsqueeze(0).to(self.device), mask.unsqueeze(0).to(self.device))
        return self._tok_cache[lang]

    @torch.inference_mode()
    def predict_action_chunk(
        self,
        wrist_rgb_u8: np.ndarray,
        agent_rgb_u8: np.ndarray,
        proprio: np.ndarray,
        lang: Optional[str] = None,
        *,
        gripper_vel: Optional[np.ndarray] = None,
    ) -> Tuple[np.ndarray, float, Dict[str, Any]]:
        """Strictly pose-free single-checkpoint forward pass (`K=None`, `world_to_base_T=None`).

        Uses `LearnedGeoToBaseSE3Aligner` (`geo_to_base_mode="learned_se3"`) before `CanonicalContactHead`
        and adjacent-frame `gripper_vel` (`eef_t - eef_{t-1}`).
        Returns `(env_action_chunk [chunk_size, 7], latency_ms, aux_diag)`.
        """
        eff_lang = self._lang if lang is None else str(lang).strip()
        input_ids, attn_mask = self._get_lang_tokens(eff_lang)
        # Verify prompt-only instruction mask (zero assistant/gold tokens) before opting in to prompt-only slots
        if attn_mask is None or not bool(attn_mask.any().item()):
            raise RuntimeError("Verified prompt-only instruction attention_mask is empty!")

        pr = np.asarray(proprio, dtype=np.float32).reshape(-1)
        if gripper_vel is not None:
            vel_np = np.asarray(gripper_vel, dtype=np.float32).reshape(3)
        else:
            vel_np = self._vel_tracker.step(pr)
        self.last_gripper_vel = vel_np.copy()

        # Unmirror LIBERO images so standard right-handed OpenCV fx > 0 matches Stage-1B-Geom
        w_im = np.ascontiguousarray(wrist_rgb_u8[:, ::-1]) if self.unmirror_x else np.ascontiguousarray(wrist_rgb_u8)
        a_im = np.ascontiguousarray(agent_rgb_u8[:, ::-1]) if self.unmirror_x else np.ascontiguousarray(agent_rgb_u8)
        rgb_pair = np.stack([w_im, a_im], axis=0)  # [2, H, W, 3] (view 0=wrist, view 1=agent)
        rgb_t = torch.from_numpy(rgb_pair).permute(0, 3, 1, 2).unsqueeze(0).to(self.device)  # [1, 2, 3, H, W] uint8

        # Resize cleanly to bundled Qwen resolution if needed (forward_unified handles DA3 resize + normalization!)
        if tuple(rgb_t.shape[-2:]) != self.qwen_hw:
            rgb_t = torch.nn.functional.interpolate(
                rgb_t.float().reshape(2, 3, rgb_t.shape[-2], rgb_t.shape[-1]),
                size=self.qwen_hw,
                mode="bilinear",
                align_corners=False,
                antialias=True,
            ).reshape(1, 2, 3, self.qwen_hw[0], self.qwen_hw[1]).clamp(0.0, 255.0)

        prop_t = torch.from_numpy(pr).unsqueeze(0).to(self.device)
        vel_t = torch.from_numpy(vel_np).unsqueeze(0).to(self.device)
        ts_t = torch.zeros((1, 2), device=self.device, dtype=torch.float32)
        valid_t = torch.ones((1, 2), device=self.device, dtype=torch.bool)

        if self.device.type == "cuda":
            torch.cuda.synchronize(self.device)
        t0 = time.perf_counter()

        use_amp = self.device.type == "cuda" and self.dtype == torch.bfloat16
        with torch.amp.autocast(device_type=self.device.type, dtype=self.dtype, enabled=use_amp):
            # Verified prompt-only instruction inference call (explicit prompt_attention_mask + zero gold tokens)
            out = self.policy_model.forward_unified(
                rgb=rgb_t,
                input_ids=input_ids,
                timestamps=ts_t,
                valid=valid_t,
                attention_mask=attn_mask,
                prompt_attention_mask=attn_mask,
                K=None,                      # STRICTLY POSE-FREE / CALIBRATION-FREE!
                world_to_base_T=None,        # ZERO GT CAMERA EXTRINSICS AT INFERENCE!
                base_transform_valid=None,
                proprio=prop_t,
                gripper_vel=vel_t,
                return_logits=False,
                allow_full_prompt_slots=True,  # Verified prompt-only robot instruction inference!
                da3_size_hw=self.da3_hw,
                action_exit_layer=self.action_exit_layer,
            )

        if self.device.type == "cuda":
            torch.cuda.synchronize(self.device)
        lat_ms = (time.perf_counter() - t0) * 1000.0
        self.latencies_ms.append(lat_ms)

        align_diag = self.policy_model.last_align_diag
        if self.model.canonical_contact_conditioning:
            if align_diag.get("geo_to_base_mode") != "learned_se3" or not align_diag.get("applied_learned_se3"):
                raise RuntimeError(
                    f"Pose-free canonical contact inference did not run LearnedGeoToBaseSE3Aligner: {align_diag}"
                )

        dist_out = out.action_distribution
        assert dist_out is not None and dist_out.actions_mean is not None
        raw_pred = dist_out.actions_mean[0].float().cpu().numpy()  # [chunk_size, 7]
        env_chunk = self.action_norm.unnormalize_for_env(raw_pred)
        diag = {
            "has_canonical_contact": dist_out.p_target_base is not None,
            "geo_to_base_mode": str(align_diag.get("geo_to_base_mode", "disabled")),
            "applied_learned_se3": bool(align_diag.get("applied_learned_se3", False)),
            "p_target_base": dist_out.p_target_base[0].float().cpu().tolist() if dist_out.p_target_base is not None else None,
            "r_target": dist_out.r_target[0].float().cpu().tolist() if dist_out.r_target is not None else None,
            "gripper_vel": vel_np.tolist(),
            "pose_free_inference": True,
            "external_tools": 0,
        }
        return env_chunk, lat_ms, diag

    def step_env_action(
        self,
        wrist_rgb_u8: np.ndarray,
        agent_rgb_u8: np.ndarray,
        proprio: np.ndarray,
        lang: Optional[str] = None,
    ) -> np.ndarray:
        """Return next 7-D LIBERO action, recording EEF history EVERY step for exact `dt=1` velocity parity."""
        # Record per-step EEF position EVERY simulator step so replan velocity == (eef_t - eef_{t-1})!
        vel_np = self._vel_tracker.step(proprio)
        if self._chunk_buf is None or self._chunk_idx >= min(self.replan_steps, len(self._chunk_buf)):
            self._chunk_buf, _, _ = self.predict_action_chunk(
                wrist_rgb_u8,
                agent_rgb_u8,
                proprio,
                lang=lang,
                gripper_vel=vel_np,
            )
            self._chunk_idx = 0
        act = self._chunk_buf[self._chunk_idx]
        self._chunk_idx += 1
        return act

    def latency_summary(self) -> Dict[str, Any]:
        if not self.latencies_ms:
            return {"count": 0, "p50_ms": None, "p95_ms": None, "p99_ms": None, "gate_le_150ms": None}
        # Exclude single warmup call when > 5 samples exist
        vals = np.asarray(self.latencies_ms[1:] if len(self.latencies_ms) > 5 else self.latencies_ms, dtype=np.float64)
        p50 = float(np.percentile(vals, 50))
        p95 = float(np.percentile(vals, 95))
        p99 = float(np.percentile(vals, 99))
        return {
            "count": int(len(vals)),
            "p50_ms": round(p50, 3),
            "p95_ms": round(p95, 3),
            "p99_ms": round(p99, 3),
            "gate_le_150ms": bool(p95 <= 150.0),
            "target_le_140ms": bool(p95 <= 140.0),
            "fast_deltanet_backend": self.fast_deltanet_backend,
            "action_exit_layer": self.action_exit_layer,
        }


# ---------------------------------------------------------------------------
# Split-Env Runtime: `e_lb` (MuJoCo) drives a `libero_policy_worker.py` subprocess in `e_sv` (model stack)
# ---------------------------------------------------------------------------


def encode_rgb_u8(img: np.ndarray) -> Dict[str, Any]:
    """`[H, W, 3]` uint8 image -> JSON-safe `{shape, b64}` (raw bytes, no lossy compression)."""
    import base64

    arr = np.ascontiguousarray(np.asarray(img, dtype=np.uint8))
    if arr.ndim != 3 or arr.shape[-1] != 3:
        raise ValueError(f"expected [H, W, 3] uint8 RGB, got shape {arr.shape}")
    return {"shape": [int(x) for x in arr.shape], "b64": base64.b64encode(arr.tobytes()).decode("ascii")}


def decode_rgb_u8(obj: Mapping[str, Any]) -> np.ndarray:
    import base64

    shape = tuple(int(x) for x in obj["shape"])
    buf = base64.b64decode(obj["b64"])
    if len(buf) != int(np.prod(shape)):
        raise ValueError(f"RGB payload has {len(buf)} bytes, expected {int(np.prod(shape))} for shape {shape}")
    return np.frombuffer(buf, dtype=np.uint8).reshape(shape).copy()


class RemoteSpatialV2LiberoPolicy(SpatialV2LiberoPolicy):
    """Same replan/velocity contract as `SpatialV2LiberoPolicy`, with the forward pass in a worker subprocess.

    The simulator process (Orchard `e_lb`: MuJoCo 3.2.3, robosuite 1.4.0, torch 2.6 CPU, no transformers) keeps the
    per-step `AdjacentFrameVelocityTracker` and the action-chunk buffer, so `step_env_action` is the inherited code.
    At each replan it sends `(agentview_rgb, wrist_rgb, proprio_8d, vel_3d, instruction)` as one newline-delimited
    JSON request on the worker's stdin; the worker (Orchard `e_sv`: torch 2.6 cu124, transformers 5.3, DA3) loads the
    single checkpoint once and answers with the action chunk, its forward latency and the pose-free diagnostics.
    """

    def __init__(
        self,
        bundle_dir: str | Path,
        *,
        policy_python: str,
        device: str = "auto",
        dtype_name: str = "auto",
        fast_deltanet_backend: str = "solve_triangular",
        action_exit_layer: Optional[int] = None,
        replan_steps: int = 8,
        pos_scale_m: float = DEFAULT_POS_SCALE_M,
        tokenizer_path: Optional[str | Path] = None,
        unmirror_x: bool = True,
        worker_pythonpath: Optional[str] = None,
        startup_timeout_s: float = 3600.0,
        call_timeout_s: float = 900.0,
        worker_script: Optional[str | Path] = None,
    ) -> None:
        import atexit
        import queue
        import subprocess
        import threading

        self.bundle_dir = Path(bundle_dir)
        self.replan_steps = max(1, int(replan_steps))
        self.unmirror_x = bool(unmirror_x)
        self.pos_scale_m = float(pos_scale_m)
        self.call_timeout_s = float(call_timeout_s)
        self._lang = ""
        self._vel_tracker = AdjacentFrameVelocityTracker(pos_scale_m=self.pos_scale_m)
        self.last_gripper_vel: Optional[np.ndarray] = None
        self._chunk_buf: Optional[np.ndarray] = None
        self._chunk_idx = 0
        self.latencies_ms: List[float] = []
        self.ipc_roundtrip_ms: List[float] = []
        self._queue: "queue.Queue[Optional[str]]" = queue.Queue()

        script = Path(worker_script) if worker_script else WORKER_SCRIPT
        if not script.is_file():
            raise FileNotFoundError(f"libero_policy_worker.py not found at {script}")
        if not (Path(policy_python).is_file() and os.access(policy_python, os.X_OK)):
            raise FileNotFoundError(f"--policy-python {policy_python!r} is not an executable file")
        cmd = [
            str(policy_python), "-B", str(script),
            "--bundle-dir", str(self.bundle_dir),
            "--device", str(device),
            "--dtype", str(dtype_name),
            "--fast-deltanet-backend", str(fast_deltanet_backend),
            "--replan-steps", str(self.replan_steps),
            "--pos-scale-m", repr(self.pos_scale_m),
        ]
        if action_exit_layer is not None:
            cmd += ["--action-exit-layer", str(int(action_exit_layer))]
        if tokenizer_path:
            cmd += ["--tokenizer-path", str(tokenizer_path)]
        if not self.unmirror_x:
            cmd += ["--no-unmirror-x"]
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        if worker_pythonpath is not None:
            env["PYTHONPATH"] = str(worker_pythonpath)
        print(f"[LIBERO Eval Policy] spawning worker: {' '.join(cmd)} (PYTHONPATH={env.get('PYTHONPATH', '')})", flush=True)
        # stderr is inherited (worker logs land in the job log); stdout carries IPC_JSON lines only.
        self._proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None, env=env, text=True, bufsize=1,
        )

        def _pump() -> None:
            assert self._proc.stdout is not None
            for line in self._proc.stdout:
                self._queue.put(line)
            self._queue.put(None)

        self._reader = threading.Thread(target=_pump, name="libero_policy_worker_stdout", daemon=True)
        self._reader.start()
        atexit.register(self.close)

        ready = self._recv(timeout_s=float(startup_timeout_s))
        if not ready.get("ready"):
            self.close()
            raise RuntimeError(f"libero_policy_worker failed to start: {ready}")
        self.worker_ready = ready
        self.fp32_receipt = ready["fp32_receipt"]
        self.geo_to_base_mode = str(ready["geo_to_base_mode"])
        self._chunk_shape = (int(ready["chunk_size"]), int(ready["action_dim"]))
        self.fast_deltanet_backend = ready.get("fast_deltanet_backend")
        self.action_exit_layer = ready.get("action_exit_layer")
        if not ready.get("single_checkpoint_verified"):
            self.close()
            raise RuntimeError(f"libero_policy_worker did not verify the single checkpoint: {ready}")
        self.runtime_receipt = {
            "mode": "subprocess_worker",
            "client_python": sys.executable,
            "client_torch": torch.__version__,
            "policy_python": str(policy_python),
            "worker_pid": int(self._proc.pid),
            "worker_pythonpath": env.get("PYTHONPATH", ""),
            **{k: v for k, v in ready.items() if k not in ("fp32_receipt", "ready")},
        }
        print(f"[LIBERO Eval Policy] worker ready: {json.dumps(self.runtime_receipt)}", flush=True)

    @property
    def chunk_shape(self) -> Tuple[int, int]:
        return self._chunk_shape

    def _recv(self, timeout_s: float) -> Dict[str, Any]:
        import queue

        deadline = time.monotonic() + float(timeout_s)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"libero_policy_worker sent no IPC reply within {timeout_s:.0f} s")
            try:
                line = self._queue.get(timeout=min(remaining, 30.0))
            except queue.Empty:
                if self._proc.poll() is not None:
                    raise RuntimeError(f"libero_policy_worker exited with code {self._proc.returncode}")
                continue
            if line is None:
                raise RuntimeError(f"libero_policy_worker closed stdout (exit code {self._proc.wait(timeout=60)})")
            if not line.startswith(IPC_PREFIX):
                sys.stderr.write(f"[worker stdout] {line}")
                continue
            msg = json.loads(line[len(IPC_PREFIX):])
            if msg.get("ok") is False:
                raise RuntimeError(f"libero_policy_worker error: {msg.get('error')}")
            return msg

    def _send(self, payload: Dict[str, Any]) -> None:
        if self._proc.poll() is not None:
            raise RuntimeError(f"libero_policy_worker already exited with code {self._proc.returncode}")
        assert self._proc.stdin is not None
        self._proc.stdin.write(json.dumps(payload) + "\n")
        self._proc.stdin.flush()

    def predict_action_chunk(
        self,
        wrist_rgb_u8: np.ndarray,
        agent_rgb_u8: np.ndarray,
        proprio: np.ndarray,
        lang: Optional[str] = None,
        *,
        gripper_vel: Optional[np.ndarray] = None,
    ) -> Tuple[np.ndarray, float, Dict[str, Any]]:
        eff_lang = self._lang if lang is None else str(lang).strip()
        pr = np.asarray(proprio, dtype=np.float32).reshape(-1)
        if gripper_vel is not None:
            vel_np = np.asarray(gripper_vel, dtype=np.float32).reshape(3)
        else:
            vel_np = self._vel_tracker.step(pr)
        self.last_gripper_vel = vel_np.copy()
        t0 = time.perf_counter()
        self._send(
            {
                "cmd": "predict",
                "instruction": eff_lang,
                "proprio": [float(x) for x in pr],
                "gripper_vel": [float(x) for x in vel_np],
                "wrist_rgb": encode_rgb_u8(wrist_rgb_u8),
                "agentview_rgb": encode_rgb_u8(agent_rgb_u8),
            }
        )
        reply = self._recv(timeout_s=self.call_timeout_s)
        self.ipc_roundtrip_ms.append((time.perf_counter() - t0) * 1000.0)
        chunk = np.asarray(reply["action_chunk"], dtype=np.float32)
        if chunk.shape != tuple(self._chunk_shape) or not np.all(np.isfinite(chunk)):
            raise RuntimeError(f"worker returned a bad action chunk: shape={chunk.shape}, expected {self._chunk_shape}")
        lat_ms = float(reply["latency_ms"])
        self.latencies_ms.append(lat_ms)
        return chunk, lat_ms, dict(reply.get("diag") or {})

    def latency_summary(self) -> Dict[str, Any]:
        out = super().latency_summary()
        rt = self.ipc_roundtrip_ms[1:] if len(self.ipc_roundtrip_ms) > 5 else self.ipc_roundtrip_ms
        out["ipc_roundtrip_p50_ms"] = round(float(np.percentile(rt, 50)), 3) if rt else None
        out["ipc_roundtrip_p95_ms"] = round(float(np.percentile(rt, 95)), 3) if rt else None
        out["policy_runtime"] = "subprocess_worker"
        return out

    def close(self) -> None:
        proc = getattr(self, "_proc", None)
        if proc is None or proc.poll() is not None:
            return
        try:
            self._send({"cmd": "quit"})
            proc.wait(timeout=60)
        except Exception:  # noqa: BLE001 - shutdown is best effort; terminate below
            pass
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except Exception:  # noqa: BLE001
                proc.kill()


# ---------------------------------------------------------------------------
# LIBERO Installation Binding & Exact Suite/Episode Provenance Verification
# ---------------------------------------------------------------------------


def _resolve_libero_module_file(libero_mod: Any, benchmark_mod: Any = None) -> str:
    """Return a filesystem anchor for the imported `libero` package.

    LIBERO-master and LIBERO-plus-main ship top-level `libero/` as a PEP-420 namespace package (no `__init__.py`), so
    `libero.__file__` is None. Fallback order: `libero.__file__`, `libero.libero.__file__`, `benchmark.__file__`,
    then the first `libero.__path__` entry (a directory). Fails closed when every candidate is None.
    """
    mod_file = getattr(libero_mod, "__file__", None)
    if mod_file:
        return str(mod_file)
    inner = getattr(libero_mod, "libero", None)
    if inner is None:
        try:
            inner = importlib.import_module(f"{libero_mod.__name__}.libero")
        except ImportError:
            inner = None
    inner_file = getattr(inner, "__file__", None) if inner is not None else None
    if inner_file:
        return str(inner_file)
    bench_file = getattr(benchmark_mod, "__file__", None) if benchmark_mod is not None else None
    if bench_file:
        return str(bench_file)
    ns_path = list(getattr(libero_mod, "__path__", None) or [])
    if ns_path and ns_path[0]:
        return str(ns_path[0])
    raise RuntimeError(
        f"Cannot locate the imported libero package {getattr(libero_mod, '__name__', libero_mod)!r}: __file__, "
        "libero.libero.__file__, benchmark.__file__ and __path__ are all empty — verify PYTHONPATH points to "
        "LIBERO-master or LIBERO-plus-main!"
    )


def verify_libero_installation_binding(
    *,
    cell_spec: str,
    suite_name: str,
    is_plus_camera: bool,
    suite_n_tasks: int,
    task_ids: Sequence[int],
    trials: int,
    libero_module_file: str | Path,
    bddl_files_root: str | Path,
    init_states_root: str | Path,
    limit_tasks: int = 0,
    expected_libero_root: Optional[str | Path] = None,
    worker_pairs_count: Optional[int] = None,
) -> Dict[str, Any]:
    """Verify & record exact imported `libero` package root and episode IDs (`LIBERO-master` vs `LIBERO-plus-main`).

    Fails closed if:
      - Ordinary `libero_spatial` accidentally binds `LIBERO-plus-main` (`n_tasks != 10` or `"plus"` in path).
      - `plus_camera:libero_spatial` accidentally binds plain `LIBERO-master` (`n_tasks <= max(task_ids)`
        or `len(task_ids) != 376` when `limit_tasks == 0`, or missing LIBERO-Plus marker).
      - `--expected-libero-root` is provided and does not contain the imported `libero` package.
    """
    if libero_module_file is None or str(libero_module_file).strip() == "":
        raise RuntimeError(
            f"LIBERO binding for {cell_spec!r}: libero_module_file is empty (namespace package without a resolved "
            "anchor) — resolve it with _resolve_libero_module_file()!"
        )
    mod_file = Path(libero_module_file).resolve()
    # A module file (`.../__init__.py`) anchors its parent directory; a namespace `__path__` entry is the directory.
    pkg_root = mod_file if mod_file.is_dir() else mod_file.parent
    bddl_root = Path(bddl_files_root).resolve()
    init_root = Path(init_states_root).resolve()
    tid_list = [int(t) for t in task_ids]

    if len(set(tid_list)) != len(tid_list):
        raise RuntimeError(f"Duplicate task_ids detected for cell {cell_spec!r}: count={len(tid_list)}, unique={len(set(tid_list))}")

    if expected_libero_root is not None and str(expected_libero_root).strip() != "":
        exp_root = Path(expected_libero_root).resolve()
        try:
            mod_file.relative_to(exp_root)
        except ValueError as exc:
            raise RuntimeError(
                f"LIBERO installation mismatch for {cell_spec!r}: imported libero from {mod_file}, "
                f"which is NOT inside expected root {exp_root}!"
            ) from exc

    path_hint = f"{pkg_root} {bddl_root}".lower()
    # pkg_root is `<root>/libero` (top-level file or namespace dir), `<root>/libero/libero` (libero.libero.__file__)
    # or `<root>/libero/libero/benchmark` (benchmark.__file__); task_classification.json lives in libero/libero/benchmark.
    has_plus_tc = any(
        p.is_file()
        for p in (
            pkg_root / "libero" / "benchmark" / "task_classification.json",
            pkg_root / "benchmark" / "task_classification.json",
            pkg_root / "task_classification.json",
        )
    )

    if is_plus_camera:
        if not tid_list:
            raise RuntimeError(f"LIBERO-Plus +Cam cell {cell_spec!r} resolved 0 task IDs!")
        if suite_n_tasks <= max(tid_list):
            raise RuntimeError(
                f"LIBERO-Plus +Cam binding error for {cell_spec!r}: suite.n_tasks={suite_n_tasks} <= "
                f"max(task_id)={max(tid_list)} (likely bound to ordinary LIBERO-master at {pkg_root} "
                "instead of LIBERO-plus-main!)."
            )
        if suite_name == "libero_spatial" and limit_tasks == 0 and len(tid_list) != 376:
            raise RuntimeError(
                f"LIBERO-Plus +Cam episode count mismatch for libero_spatial: expected 376 tasks, got {len(tid_list)}"
            )
        if not (has_plus_tc or "plus" in path_hint):
            raise RuntimeError(
                f"LIBERO-Plus +Cam cell {cell_spec!r} imported libero from {pkg_root}, which lacks both "
                "task_classification.json and a LIBERO-Plus path marker — verify PYTHONPATH points to LIBERO-plus-main!"
            )
    else:
        if "libero-plus" in path_hint or "libero_plus" in path_hint:
            raise RuntimeError(
                f"Ordinary LIBERO cell {cell_spec!r} accidentally imported LIBERO-Plus ({pkg_root}) "
                "instead of ordinary LIBERO-master!"
            )
        if suite_name == "libero_spatial":
            if suite_n_tasks != 10:
                raise RuntimeError(
                    f"Ordinary LIBERO-Spatial binding error: expected suite.n_tasks==10 (LIBERO-master), "
                    f"got {suite_n_tasks} from {pkg_root} (likely bound to LIBERO-plus-main!)."
                )
            if limit_tasks == 0:
                if tid_list != list(range(10)):
                    raise RuntimeError(f"Ordinary LIBERO-Spatial expected task_ids [0..9], got {tid_list}")
                if trials == 50 and len(tid_list) * trials != 500:
                    raise RuntimeError(f"Ordinary LIBERO-Spatial expected 500 episodes, got {len(tid_list) * trials}")

    all_pairs = [(t, k) for t in tid_list for k in range(int(trials))]
    receipt = {
        "cell": cell_spec,
        "suite": suite_name,
        "is_plus_camera": bool(is_plus_camera),
        "installation_kind": "libero_plus" if is_plus_camera else "libero_master",
        "libero_module_file": str(mod_file),
        "libero_pkg_root": str(pkg_root),
        "bddl_files_root": str(bddl_root),
        "init_states_root": str(init_root),
        "has_task_classification_json": bool(has_plus_tc),
        "suite_n_tasks": int(suite_n_tasks),
        "trials_per_task": int(trials),
        "total_planned_episodes": int(len(all_pairs)),
        "worker_planned_episodes": int(worker_pairs_count if worker_pairs_count is not None else len(all_pairs)),
        "task_ids_count": int(len(tid_list)),
        "task_ids_min": int(min(tid_list)) if tid_list else None,
        "task_ids_max": int(max(tid_list)) if tid_list else None,
        "task_ids_sha256": hashlib.sha256(json.dumps(tid_list).encode("utf-8")).hexdigest(),
        "episode_keys_sha256": hashlib.sha256(json.dumps(all_pairs).encode("utf-8")).hexdigest(),
        "task_ids": tid_list,
    }
    print(
        f"[LIBERO Binding] cell={cell_spec} kind={receipt['installation_kind']} "
        f"libero_root={pkg_root} suite_n_tasks={suite_n_tasks} "
        f"planned_eps={receipt['total_planned_episodes']} "
        f"task_ids=[{receipt['task_ids_min']}..{receipt['task_ids_max']}] (n={len(tid_list)}) "
        f"ep_sha={receipt['episode_keys_sha256'][:12]}",
        flush=True,
    )
    return receipt


# ---------------------------------------------------------------------------
# Paired Task-Clustered Bootstrap 95% CI + Exact McNemar + Holm-Bonferroni
# (100% compatible with `orchard_kit/kit/compare_arms.py` receipts!)
# ---------------------------------------------------------------------------


def load_eval_jsonl_dir(eval_dir: str | Path, suites: Optional[Sequence[str]] = None) -> Dict[Tuple[str, str, int, int], bool]:
    """Load `(suite, category, task_id, trial) -> success` map from `**/w*.jsonl`."""
    want_suites = set(suites) if suites else set()
    rows: Dict[Tuple[str, str, int, int], bool] = {}
    for fp in sorted(glob.glob(os.path.join(str(eval_dir), "**", "*.jsonl"), recursive=True)):
        with open(fp, "r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                r = json.loads(line)
                if want_suites and r["suite"] not in want_suites:
                    continue
                key = (str(r["suite"]), str(r.get("category") or ""), int(r["task_id"]), int(r["trial"]))
                rows[key] = bool(r["success"])
    return rows


def _mcnemar_exact_p(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return float(min(1.0, 2.0 * sum(math.comb(n, i) for i in range(k + 1)) / (2.0**n)))


def _holm_adjust(pvals: Sequence[float]) -> List[float]:
    order = sorted(range(len(pvals)), key=lambda i: pvals[i])
    adj = [0.0] * len(pvals)
    run = 0.0
    m = len(pvals)
    for rank_i, idx in enumerate(order):
        run = max(run, min(1.0, (m - rank_i) * float(pvals[idx])))
        adj[idx] = run
    return adj


def compare_two_arms_paired(
    arm_a: Dict[Tuple[str, str, int, int], bool],
    arm_b: Dict[Tuple[str, str, int, int], bool],
    n_boot: int = 10000,
    seed: int = 0,
) -> Dict[str, Any]:
    """Exact paired task-stratified bootstrap 95%/90% CI + task-cluster CI + exact McNemar p."""
    keys = sorted(set(arm_a.keys()) & set(arm_b.keys()))
    n = len(keys)
    if n == 0:
        return {"pairs": 0, "outcome": "TOO_FEW_PAIRS"}
    x = np.array([arm_a[k] for k in keys], dtype=bool)
    y = np.array([arm_b[k] for k in keys], dtype=bool)
    b = int((x & ~y).sum())
    c = int((~x & y).sum())
    diff_pts = 100.0 * (b - c) / float(n)
    groups = np.array([f"{k[0]}|{k[1]}|{k[2]}" for k in keys])
    diff = x.astype(np.float64) - y.astype(np.float64)

    rng = np.random.default_rng(seed)
    boot_strat = np.zeros(n_boot, dtype=np.float64)
    uniq_g = np.unique(groups)
    members = []
    for g in uniq_g:
        m = diff[groups == g]
        members.append(np.flatnonzero(groups == g))
        boot_strat += m[rng.integers(0, len(m), (n_boot, len(m)))].sum(axis=1)
    boot_strat = boot_strat / float(n) * 100.0

    # Cluster bootstrap over whole tasks (sensitivity read)
    rng_t = np.random.default_rng(seed)
    boot_task = np.empty(n_boot, dtype=np.float64)
    for i in range(n_boot):
        ix = np.concatenate([members[j] for j in rng_t.integers(0, len(uniq_g), len(uniq_g))])
        boot_task[i] = diff[ix].mean() * 100.0

    ci95 = [float(np.percentile(boot_strat, 2.5)), float(np.percentile(boot_strat, 97.5))]
    ci90 = [float(np.percentile(boot_strat, 5.0)), float(np.percentile(boot_strat, 95.0))]
    ci95_task = [float(np.percentile(boot_task, 2.5)), float(np.percentile(boot_task, 97.5))]
    p_mc = _mcnemar_exact_p(b, c)
    return {
        "pairs": n,
        "rate_a": round(float(x.mean() * 100.0), 3),
        "rate_b": round(float(y.mean() * 100.0), 3),
        "b_a_only": b,
        "c_b_only": c,
        "diff_points": round(diff_pts, 3),
        "mcnemar_exact_p": p_mc,
        "ci95_boot_stratified": [round(ci95[0], 3), round(ci95[1], 3)],
        "ci90_boot_stratified": [round(ci90[0], 3), round(ci90[1], 3)],
        "ci95_boot_tasks": [round(ci95_task[0], 3), round(ci95_task[1], 3)],
    }


def compute_paired_holm_comparison(
    eval_dir_cand: str | Path,
    baselines: Dict[str, str | Path],
    suites: Optional[Sequence[str]] = None,
    n_boot: int = 10000,
    seed: int = 0,
) -> Dict[str, Any]:
    """Compute Holm-adjusted paired task-clustered comparison family (Spatial-V2 vs B0, B1, ...)."""
    cand_rows = load_eval_jsonl_dir(eval_dir_cand, suites=suites)
    names = list(baselines.keys())
    raw_comps = [compare_two_arms_paired(cand_rows, load_eval_jsonl_dir(baselines[nm], suites=suites), n_boot=n_boot, seed=seed) for nm in names]
    ps = [float(r.get("mcnemar_exact_p", 1.0)) for r in raw_comps]
    adj = _holm_adjust(ps)

    family_out: Dict[str, Any] = {}
    for nm, r, hp in zip(names, raw_comps, adj):
        r_copy = dict(r)
        r_copy["holm_p"] = float(hp)
        if r_copy["pairs"] < 100:
            r_copy["outcome"] = "TOO_FEW_PAIRS"
        elif hp < 0.05 and r_copy["ci95_boot_stratified"][0] > 0.0:
            r_copy["outcome"] = "GAIN"
        elif hp < 0.05 and r_copy["ci95_boot_stratified"][1] < 0.0:
            r_copy["outcome"] = "HARM"
        elif r_copy["ci90_boot_stratified"][0] > -3.0 and r_copy["ci90_boot_stratified"][1] < 3.0:
            r_copy["outcome"] = "EQUIVALENT"
        else:
            r_copy["outcome"] = "INCONCLUSIVE"
        family_out[nm] = r_copy
    return {"candidate_dir": str(eval_dir_cand), "holm_family": family_out}


# ---------------------------------------------------------------------------
# Closed-Loop LIBERO / LIBERO-Plus +Cam Runner + Zero-MuJoCo Offline Smoke
# ---------------------------------------------------------------------------


def _load_plus_camera_task_ids(suite_name: str, plus_ids_path: Optional[Path]) -> List[int]:
    """Pinned LIBERO-Plus 'Camera Viewpoints' ids from `plus_camera_ids.json` (`{"ids": {suite: [..]}}`).

    Fails closed when the JSON path is given but missing, or lacks the suite. Only an explicitly empty path
    (`--plus-camera-ids ""`) derives the ids from `$LIBERO_HOME/.../task_classification.json` instead.
    """
    if plus_ids_path is not None and str(plus_ids_path).strip() not in ("", "."):
        if not plus_ids_path.is_file():
            raise FileNotFoundError(f"plus_camera cell requested but --plus-camera-ids {plus_ids_path} does not exist")
        obj = json.loads(plus_ids_path.read_text(encoding="utf-8"))
        ids = obj.get("ids", {})
        if suite_name not in ids:
            raise KeyError(f"{plus_ids_path} has no ids for suite {suite_name!r} (has {sorted(ids)})")
        return [int(x) for x in ids[suite_name]]
    libero_home = os.environ.get("LIBERO_HOME", "")
    tc_path = Path(libero_home) / "libero/libero/benchmark/task_classification.json"
    if libero_home and tc_path.is_file():
        mapping = json.loads(tc_path.read_text(encoding="utf-8"))
        return [int(it["id"]) - 1 for it in mapping[suite_name] if it.get("category") == "Camera Viewpoints"]
    raise FileNotFoundError(
        f"Cannot resolve LIBERO-Plus Camera Viewpoints task IDs for {suite_name}: "
        f"pass --plus-camera-ids <kit/plus_camera_ids.json> or set LIBERO_HOME."
    )


def plus_camera_ids_provenance(plus_ids_path: Optional[Path]) -> Dict[str, Any]:
    """sha256 of the ids JSON and whether its pinned `task_classification_sha256` matches `$LIBERO_HOME`'s file."""
    out: Dict[str, Any] = {"plus_camera_ids_json": str(plus_ids_path) if plus_ids_path else None}
    if plus_ids_path is not None and plus_ids_path.is_file():
        raw = plus_ids_path.read_bytes()
        out["plus_camera_ids_sha256"] = hashlib.sha256(raw).hexdigest()
        pinned = json.loads(raw.decode("utf-8")).get("task_classification_sha256")
        out["pinned_task_classification_sha256"] = pinned
        tc = Path(os.environ.get("LIBERO_HOME", "")) / "libero/libero/benchmark/task_classification.json"
        if os.environ.get("LIBERO_HOME") and tc.is_file():
            live = hashlib.sha256(tc.read_bytes()).hexdigest()
            out["live_task_classification_sha256"] = live
            out["task_classification_match"] = bool(pinned == live)
            if pinned and pinned != live:
                print(f"[LIBERO Binding] WARN: {tc} sha256 {live[:12]} != pinned {str(pinned)[:12]} in {plus_ids_path}",
                      flush=True)
    return out


def run_libero_cell(
    policy: SpatialV2LiberoPolicy,
    cell_spec: str,
    out_dir: Path,
    *,
    worker: int = 0,
    workers: int = 1,
    seed: int = 7,
    wait_steps: int = 10,
    limit_tasks: int = 0,
    plus_ids_path: Optional[Path] = None,
    expected_libero_root: Optional[str | Path] = None,
    max_episodes_per_task: int = 0,
) -> Dict[str, Any]:
    """Run one closed-loop LIBERO or LIBERO-Plus +Cam cell with per-episode JSONL resume & binding receipt.

    `limit_tasks` keeps the first N task ids and `max_episodes_per_task` caps the trials per task (smoke runs only;
    both default to 0 = the full 500-episode LIBERO-Spatial / 376-episode +Cam cell).
    """
    import libero
    from libero.libero import benchmark, get_libero_path
    from libero.libero.envs import OffScreenRenderEnv

    head, tail = cell_spec.split(":", 1)
    if head == "plus_camera":
        suite_name = tail
        plus_category = "Camera Viewpoints"
        trials = 1
        cell_dir = out_dir / f"plus_camera_{suite_name}"
        task_ids = _load_plus_camera_task_ids(suite_name, plus_ids_path)
    else:
        suite_name = head
        plus_category = ""
        trials = int(tail)
        cell_dir = out_dir / suite_name
        suite_tmp = benchmark.get_benchmark_dict()[suite_name]()
        task_ids = list(range(suite_tmp.n_tasks))

    if limit_tasks > 0:
        task_ids = task_ids[:limit_tasks]
    if max_episodes_per_task > 0:
        trials = min(trials, int(max_episodes_per_task))

    cell_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = cell_dir / f"w{worker}.jsonl"

    suite = benchmark.get_benchmark_dict()[suite_name]()
    pairs = [(t, k) for t in task_ids for k in range(trials)]
    pairs = pairs[worker::workers]

    # Verify and log the exact imported `libero` installation & episode set BEFORE stepping the simulator!
    binding_receipt = verify_libero_installation_binding(
        cell_spec=cell_spec,
        suite_name=suite_name,
        is_plus_camera=bool(plus_category),
        suite_n_tasks=int(suite.n_tasks),
        task_ids=task_ids,
        trials=trials,
        libero_module_file=_resolve_libero_module_file(libero, benchmark),
        bddl_files_root=get_libero_path("bddl_files"),
        init_states_root=get_libero_path("init_states"),
        limit_tasks=limit_tasks,
        expected_libero_root=expected_libero_root or os.environ.get("EXPECTED_LIBERO_ROOT") or None,
        worker_pairs_count=len(pairs),
    )
    binding_receipt["max_episodes_per_task"] = int(max_episodes_per_task)
    if plus_category:
        binding_receipt.update(plus_camera_ids_provenance(plus_ids_path))

    done: set[Tuple[int, int]] = set()
    if jsonl_path.is_file():
        for line in jsonl_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                r = json.loads(line)
                done.add((int(r["task_id"]), int(r["trial"])))
            except ValueError:
                continue
    todo = [pk for pk in pairs if pk not in done]

    env, env_task = None, None
    init_states = None
    max_steps = MAX_STEPS_BY_SUITE.get(suite_name, 220)

    with jsonl_path.open("a", encoding="utf-8") as fh:
        for task_id, trial in todo:
            task = suite.get_task(task_id)
            if env_task != task_id:
                if env is not None:
                    env.close()
                bddl = pathlib.Path(get_libero_path("bddl_files")) / task.problem_folder / task.bddl_file
                env = OffScreenRenderEnv(bddl_file_name=str(bddl), camera_heights=256, camera_widths=256)
                env.seed(seed)
                env_task = task_id
                init_states = suite.get_task_init_states(task_id)

            lang = re.sub(r" view [\d ]+initstate \d+$", "", task.language) if plus_category else task.language
            policy.reset(lang)
            env.reset()
            obs = env.set_init_state(init_states[trial])

            t0 = time.perf_counter()
            t_sim, step, success = 0, 0, False
            ep_lat_start = len(policy.latencies_ms)
            while t_sim < max_steps + wait_steps:
                if t_sim < wait_steps:
                    obs, _, _, _ = env.step(DUMMY_ACTION)
                    t_sim += 1
                    continue
                agent_img = np.ascontiguousarray(obs["agentview_image"][::-1, ::-1])
                wrist_img = np.ascontiguousarray(obs["robot0_eye_in_hand_image"][::-1, ::-1])
                prop = robot_state_from_obs(obs)
                # step_env_action records EEF pos EVERY simulator step -> exact dt=1 velocity at every replan!
                action = policy.step_env_action(wrist_img, agent_img, prop, lang=lang)
                obs, _, done_flag, _ = env.step(action.tolist())
                if done_flag:
                    success = True
                    break
                t_sim += 1
                step += 1

            ep_lats = policy.latencies_ms[ep_lat_start:]
            rec = {
                "suite": suite_name,
                "category": plus_category or None,
                "task_id": int(task_id),
                "task": str(task.name),
                "lang": lang,
                "policy": "spatial_v2_single_ckpt",
                "geo_to_base_mode": policy.geo_to_base_mode,
                "libero_pkg_root": binding_receipt["libero_pkg_root"],
                "pose_free_inference": True,
                "trial": int(trial),
                "success": bool(success),
                "steps": int(step),
                "seconds": round(time.perf_counter() - t0, 2),
                "latency_ms_p50": round(float(np.percentile(ep_lats, 50)), 3) if ep_lats else None,
                "latency_ms_p95": round(float(np.percentile(ep_lats, 95)), 3) if ep_lats else None,
            }
            fh.write(json.dumps(rec) + "\n")
            fh.flush()

    if env is not None:
        env.close()

    # Aggregate all worker JSONLs in `cell_dir`
    all_rows = [json.loads(l) for fp in sorted(cell_dir.glob("w*.jsonl")) for l in fp.read_text().splitlines() if l.strip()]
    per_task = collections.defaultdict(lambda: [0, 0])
    for r in all_rows:
        per_task[int(r["task_id"])][0] += int(bool(r["success"]))
        per_task[int(r["task_id"])][1] += 1
    succ = sum(v[0] for v in per_task.values())
    n_eps = len(all_rows)
    summary = {
        "cell": cell_spec,
        "suite": suite_name,
        "category": plus_category or None,
        "episodes": n_eps,
        "success": succ,
        "rate": round(succ / float(max(n_eps, 1)), 5),
        "rate_pct": round(100.0 * succ / float(max(n_eps, 1)), 2),
        "per_task": {str(k): v for k, v in sorted(per_task.items())},
        "geo_to_base_mode": policy.geo_to_base_mode,
        "libero_binding": binding_receipt,
        "pose_free_inference": True,
        "external_tools": 0,
    }
    (cell_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def run_offline_pose_free_smoke(
    policy: SpatialV2LiberoPolicy,
    out_dir: Path,
    num_steps: int = 8,
    seed: int = 17,
) -> Dict[str, Any]:
    """Zero-MuJoCo pose-free inference & latency benchmark (verifies zero GT extrinsics & learned SE(3) alignment)."""
    rng = np.random.default_rng(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    policy.reset(LIBERO_SPATIAL_INSTRUCTIONS[0])
    chunks: List[np.ndarray] = []
    diags: List[Dict[str, Any]] = []

    for i in range(num_steps):
        w_img = rng.integers(0, 256, size=(256, 256, 3), dtype=np.uint8)
        a_img = rng.integers(0, 256, size=(256, 256, 3), dtype=np.uint8)
        prop = np.array([-0.15 + 0.01 * i, 0.10, 1.05, 3.14, 0.0, 0.0, 0.038, -0.038], dtype=np.float32)
        chunk, _, diag = policy.predict_action_chunk(w_img, a_img, prop)
        assert chunk.shape == tuple(policy.chunk_shape)
        assert np.all(np.isfinite(chunk)), "Non-finite action predicted in pose-free inference!"
        chunks.append(chunk)
        diags.append(diag)

    lat = policy.latency_summary()
    receipt = {
        "mode": "offline_pose_free_smoke",
        "bundle_dir": str(policy.bundle_dir),
        "num_calls": int(num_steps),
        "action_chunk_shape": list(chunks[-1].shape),
        "all_finite": True,
        "pose_free_inference": True,
        "external_tools": 0,
        "has_canonical_contact": bool(diags[-1]["has_canonical_contact"]),
        "geo_to_base_mode": str(diags[-1]["geo_to_base_mode"]),
        "applied_learned_se3": bool(diags[-1]["applied_learned_se3"]),
        "fp32_receipt": policy.fp32_receipt,
        "latency": lat,
        "policy_runtime": getattr(policy, "runtime_receipt", {"mode": "in_process"}),
    }
    (out_dir / "eval_summary.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt


def _cell_suite(key: str, summary: Mapping[str, Any]) -> str:
    if summary.get("suite"):
        return str(summary["suite"])
    head, _, tail = str(key).partition(":")
    return tail if head == "plus_camera" else head


def paired_cam_drops(cells: Mapping[str, Mapping[str, Any]]) -> Tuple[Optional[float], Dict[str, float]]:
    """Ordinary minus `plus_camera:` success rate (pp), per suite; the headline value is the first paired suite.

    Pairs each `plus_camera:<suite>` cell with the ordinary cell of the same suite. With no same-suite pair, the
    headline falls back to the first ordinary and first `plus_camera:` cells (the single-pair launcher default).
    """
    ords = {_cell_suite(k, v): v for k, v in cells.items() if not str(k).startswith("plus_camera:")}
    by_suite: Dict[str, float] = {}
    for k, v in cells.items():
        if not str(k).startswith("plus_camera:"):
            continue
        su = _cell_suite(k, v)
        o = ords.get(su)
        if o is not None and o.get("rate_pct") is not None and v.get("rate_pct") is not None:
            by_suite[su] = round(float(o["rate_pct"]) - float(v["rate_pct"]), 2)
    if by_suite:
        return next(iter(by_suite.values())), by_suite
    ord_rate = next((v.get("rate_pct") for k, v in cells.items() if not str(k).startswith("plus_camera:")), None)
    cam_rate = next((v.get("rate_pct") for k, v in cells.items() if str(k).startswith("plus_camera:")), None)
    drop = round(float(ord_rate) - float(cam_rate), 2) if (ord_rate is not None and cam_rate is not None) else None
    return drop, by_suite


def merge_eval_summary(out_dir: Path, new_receipt: Dict[str, Any]) -> Dict[str, Any]:
    """Merge this invocation's cells into an existing `eval_summary.json` in the same `--out-dir`.

    The launcher runs one process per LIBERO installation (`libero_spatial:50`, then `plus_camera:libero_spatial`)
    with the same `--out-dir`; each call keeps every earlier cell, overwrites only the cells it re-ran, and recomputes
    `paired_cam_drop_pp` over the combined cells. A summary from a different bundle fails closed. A non-cell summary
    (offline smoke) is kept as `eval_summary.pre_cells.json`, then replaced.
    """
    path = Path(out_dir) / "eval_summary.json"
    merged = dict(new_receipt)
    cells: Dict[str, Any] = {}
    latency_by_cell: Dict[str, Any] = {}
    if path.is_file():
        prev = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(prev.get("cells"), dict):
            if str(prev.get("bundle_dir")) != str(new_receipt.get("bundle_dir")):
                raise RuntimeError(f"{path} belongs to bundle {prev.get('bundle_dir')!r}, not {new_receipt.get('bundle_dir')!r}; "
                                   "use a fresh --out-dir per bundle")
            cells.update(prev["cells"])
            latency_by_cell.update(prev.get("latency_by_cell") or {})
        else:
            (Path(out_dir) / "eval_summary.pre_cells.json").write_text(json.dumps(prev, indent=2) + "\n", encoding="utf-8")
    new_cells = dict(new_receipt.get("cells") or {})
    cells.update(new_cells)
    for k in new_cells:
        latency_by_cell[k] = new_receipt.get("latency")
    drop, by_suite = paired_cam_drops(cells)
    merged.update(cells=cells, paired_cam_drop_pp=drop, paired_cam_drop_pp_by_suite=by_suite,
                  latency_by_cell=latency_by_cell)
    return merged


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Spatial-V2 Pose-Free LIBERO-Spatial & LIBERO-Plus +Cam Evaluator")
    ap.add_argument("--bundle-dir", type=str, required=True)
    ap.add_argument("--out-dir", type=str, required=True)
    ap.add_argument("--tokenizer-path", type=str, default="", help="Optional offline HF tokenizer dir (auto-detected from bundle)")
    ap.add_argument("--cells", type=str, default="libero_spatial:50,plus_camera:libero_spatial")
    ap.add_argument("--plus-camera-ids", "--plus-camera-ids-json", dest="plus_camera_ids_json", type=str,
                    default=str(DEFAULT_PLUS_CAMERA_IDS),
                    help="Pinned LIBERO-Plus Camera Viewpoints ids JSON (kit/plus_camera_ids.json); "
                         "'' derives them from $LIBERO_HOME task_classification.json")
    ap.add_argument("--expected-libero-root", type=str, default="", help="Assert imported libero package lives under this root")
    ap.add_argument("--device", type=str, default="auto", help="auto = cuda when the policy process sees a GPU")
    ap.add_argument("--dtype", type=str, default="auto", choices=["auto", "fp32", "bf16"])
    ap.add_argument("--fast-deltanet-backend", type=str, default="solve_triangular", choices=["reference", "solve_triangular", "triton_fwdsub"])
    ap.add_argument("--action-exit-layer", type=int, default=None)
    ap.add_argument("--replan-steps", type=int, default=8)
    ap.add_argument("--worker", type=int, default=0)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--limit-tasks", "--max-tasks", dest="limit_tasks", type=int, default=0,
                    help="Smoke only: keep the first N task ids per cell (0 = all)")
    ap.add_argument("--max-episodes-per-task", type=int, default=0,
                    help="Smoke only: cap trials per task (0 = the cell's full count)")
    ap.add_argument("--policy-python", type=str, default="",
                    help="Run the policy in a libero_policy_worker.py subprocess under this interpreter (Orchard e_sv); "
                         "omitted = in-process policy")
    ap.add_argument("--policy-pythonpath", type=str, default=None,
                    help="PYTHONPATH for the worker subprocess (default: inherit; env POLICY_PYTHONPATH also works)")
    ap.add_argument("--policy-startup-timeout", type=float, default=3600.0)
    ap.add_argument("--policy-call-timeout", type=float, default=900.0)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--offline-smoke", action="store_true", help="Run zero-MuJoCo pose-free inference + latency check")
    ap.add_argument("--smoke-steps", type=int, default=8)
    ap.add_argument("--compare-b0", type=str, default="", help="Optional B0 eval dir for paired Holm 95% CI")
    ap.add_argument("--compare-b1", type=str, default="", help="Optional B1 eval dir for paired Holm 95% CI")
    return ap.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> None:
    args = parse_args(argv)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.policy_python:
        policy = RemoteSpatialV2LiberoPolicy(
            bundle_dir=args.bundle_dir,
            policy_python=args.policy_python,
            device=args.device,
            dtype_name=args.dtype,
            fast_deltanet_backend=args.fast_deltanet_backend,
            action_exit_layer=args.action_exit_layer,
            replan_steps=args.replan_steps,
            tokenizer_path=args.tokenizer_path or None,
            worker_pythonpath=(args.policy_pythonpath if args.policy_pythonpath is not None
                               else os.environ.get("POLICY_PYTHONPATH")),
            startup_timeout_s=args.policy_startup_timeout,
            call_timeout_s=args.policy_call_timeout,
        )
    else:
        policy = SpatialV2LiberoPolicy(
            bundle_dir=args.bundle_dir,
            device=resolve_device(args.device),
            dtype=resolve_dtype(args.dtype),
            fast_deltanet_backend=args.fast_deltanet_backend,
            action_exit_layer=args.action_exit_layer,
            replan_steps=args.replan_steps,
            tokenizer_path=args.tokenizer_path or None,
        )
    try:
        _run_eval(args, policy, out_dir)
    finally:
        if hasattr(policy, "close"):
            policy.close()


def resolve_device(name: str) -> str:
    if name in ("", "auto"):
        return "cuda" if torch.cuda.is_available() else "cpu"
    return name


def resolve_dtype(name: str) -> Optional[torch.dtype]:
    return {"fp32": torch.float32, "bf16": torch.bfloat16}.get(name)


def _run_eval(args: argparse.Namespace, policy: Any, out_dir: Path) -> None:
    if args.offline_smoke:
        receipt = run_offline_pose_free_smoke(policy, out_dir=out_dir, num_steps=args.smoke_steps, seed=args.seed)
        print(json.dumps(receipt, indent=2), flush=True)
        return

    plus_ids = Path(args.plus_camera_ids_json) if args.plus_camera_ids_json else None
    cells = [c.strip() for c in args.cells.split(",") if c.strip()]
    if any(c.startswith("plus_camera:") for c in cells) and plus_ids is not None and not plus_ids.is_file():
        raise FileNotFoundError(f"plus_camera cell requested but --plus-camera-ids {plus_ids} does not exist")
    cell_summaries: Dict[str, Any] = {}
    for cell in cells:
        cell_summaries[cell] = run_libero_cell(
            policy,
            cell_spec=cell,
            out_dir=out_dir,
            worker=args.worker,
            workers=args.workers,
            seed=args.seed,
            limit_tasks=args.limit_tasks,
            plus_ids_path=plus_ids,
            expected_libero_root=args.expected_libero_root or None,
            max_episodes_per_task=args.max_episodes_per_task,
        )

    # Paired +Cam drop over this call's cells; merge_eval_summary recomputes it over every cell in --out-dir.
    cam_drop_pp, _ = paired_cam_drops(cell_summaries)

    baselines: Dict[str, str | Path] = {}
    if args.compare_b0:
        baselines["B0"] = args.compare_b0
    if args.compare_b1:
        baselines["B1"] = args.compare_b1
    holm_cmp = compute_paired_holm_comparison(out_dir, baselines) if baselines else None

    final_receipt = {
        "bundle_dir": str(args.bundle_dir),
        "geo_to_base_mode": policy.geo_to_base_mode,
        "pose_free_inference": True,
        "external_tools": 0,
        "fp32_receipt": policy.fp32_receipt,
        "cells": cell_summaries,
        "paired_cam_drop_pp": cam_drop_pp,
        "latency": policy.latency_summary(),
        "policy_runtime": getattr(policy, "runtime_receipt", {"mode": "in_process"}),
        "smoke_caps": {"max_tasks": int(args.limit_tasks), "max_episodes_per_task": int(args.max_episodes_per_task)},
        "holm_comparison": holm_cmp,
    }
    final_receipt = merge_eval_summary(out_dir, final_receipt)
    (out_dir / "eval_summary.json").write_text(json.dumps(final_receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(final_receipt, indent=2), flush=True)


if __name__ == "__main__":
    main()
