#!/usr/bin/env python3
"""Spatial-V2 LIBERO policy worker: one single-checkpoint model, driven over stdin/stdout by the MuJoCo client.

Orchard splits the closed-loop eval across two pinned envs:
  - `e_lb` (MuJoCo 3.2.3, robosuite 1.4.0, bddl, torch 2.6 CPU, NO transformers/safetensors) runs
    `eval_spatial_v2_libero.py --policy-python <e_sv python>`, steps the simulator and keeps the per-step
    adjacent-frame EEF velocity tracker and the action-chunk buffer.
  - `e_sv` (torch 2.6 cu124, transformers 5.3, DA3 on PYTHONPATH, NO MuJoCo) runs this worker, which loads
    `LiberoSpatialV2PolicyModel` ONCE (strict FP32 GatedDeltaNet + `LearnedGeoToBaseSE3Aligner` +
    `CanonicalContactHead`) and answers each replan with `forward_unified(K=None, world_to_base_T=None,
    base_transform_valid=None, allow_full_prompt_slots=True)`. Zero external tools.

Protocol (newline-delimited JSON; every reply line starts with `IPC_JSON:`; fd 1 carries replies only, all
other prints are redirected to stderr):
  -> {"cmd": "predict", "instruction": str, "proprio": [8], "gripper_vel": [3],
      "wrist_rgb": {"shape": [H, W, 3], "b64": ...}, "agentview_rgb": {...}}
  <- {"ok": true, "action_chunk": [[7] x chunk], "latency_ms": float, "diag": {...}}
  -> {"cmd": "ping"}  <- {"ok": true, "event": "pong"}
  -> {"cmd": "quit"}  <- {"ok": true, "event": "quit"}
  Any failure -> {"ok": false, "error": "<traceback>", "nonfinite_action_chunk": bool}; the client raises
  (a NaN/Inf chunk raises `NonFiniteActionChunkError` and counts toward `nonfinite_action_chunks`).
  `--warmup-calls N` (default 1) runs N untimed dummy forwards before `ready`; `ready["warmup"]` records them.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, TextIO

THIS_DIR = Path(__file__).resolve().parent
for _p in (str(THIS_DIR), str(THIS_DIR.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

IPC_PREFIX = "IPC_JSON:"
MODEL_WEIGHT_FILES = ("model_consolidated.safetensors", "model.safetensors")
CONFIG_FILES = ("model_config.json", "bundle_config.json")
ALIGNER_WEIGHT_FILE = "geo_to_base_aligner.safetensors"


def _claim_protocol_stdout() -> TextIO:
    """Keep a private handle on the real stdout for IPC and point fd 1 (and `sys.stdout`) at stderr."""
    proto = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    sys.stdout.flush()
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return proto


def _emit(proto: TextIO, payload: Dict[str, Any]) -> None:
    proto.write(IPC_PREFIX + json.dumps(payload) + "\n")
    proto.flush()


def safetensors_tensor_names(path: Path) -> List[str]:
    """Tensor names from a `.safetensors` header (8-byte little-endian length + JSON); reads no tensor data."""
    with path.open("rb") as fh:
        n = int.from_bytes(fh.read(8), "little")
        header = json.loads(fh.read(n).decode("utf-8"))
    return [k for k in header if k != "__metadata__"]


def verify_single_checkpoint_bundle(bundle_dir: Path) -> Dict[str, Any]:
    """One model weight file + one config (+ the bundle's own FP32 aligner); DA3 metric head never exported."""
    weights = [n for n in MODEL_WEIGHT_FILES if (bundle_dir / n).is_file()]
    configs = [n for n in CONFIG_FILES if (bundle_dir / n).is_file()]
    extra = sorted(
        p.name for p in bundle_dir.glob("*.safetensors") if p.name not in MODEL_WEIGHT_FILES and p.name != ALIGNER_WEIGHT_FILE
    )
    cfg: Dict[str, Any] = {}
    if configs:
        cfg = json.loads((bundle_dir / configs[0]).read_text(encoding="utf-8"))
    metric_names = [n for n in safetensors_tensor_names(bundle_dir / weights[0]) if "da3_metric" in n.lower()] if len(weights) == 1 else []
    receipt = {
        "model_weight_files": weights,
        "config_files": configs,
        "extra_safetensors": extra,
        "has_geo_to_base_aligner": (bundle_dir / ALIGNER_WEIGHT_FILE).is_file(),
        "da3_metric_exported": bool(cfg.get("da3_metric_exported", False)) or bool(metric_names),
        "da3_metric_tensor_count": len(metric_names),
    }
    receipt["single_checkpoint_verified"] = bool(
        len(weights) == 1 and len(configs) >= 1 and not extra and not receipt["da3_metric_exported"]
    )
    return receipt


def main() -> None:
    ap = argparse.ArgumentParser(description="Spatial-V2 LIBERO single-checkpoint policy worker (stdin/stdout JSON IPC)")
    ap.add_argument("--bundle-dir", type=str, required=True)
    ap.add_argument("--device", type=str, default="auto")
    ap.add_argument("--dtype", type=str, default="auto", choices=["auto", "fp32", "bf16"])
    ap.add_argument("--fast-deltanet-backend", type=str, default="solve_triangular",
                    choices=["reference", "solve_triangular", "triton_fwdsub"])
    ap.add_argument("--action-exit-layer", type=int, default=None)
    ap.add_argument("--replan-steps", type=int, default=8)
    ap.add_argument("--pos-scale-m", type=float, default=None)
    ap.add_argument("--tokenizer-path", type=str, default="")
    ap.add_argument("--no-unmirror-x", action="store_true")
    ap.add_argument("--warmup-calls", type=int, default=1,
                    help="Untimed dummy forwards before `ready` (Triton JIT / CUDA init stay out of timed samples)")
    args = ap.parse_args()

    proto = _claim_protocol_stdout()
    t0 = time.time()
    try:
        bundle_dir = Path(args.bundle_dir)
        ckpt = verify_single_checkpoint_bundle(bundle_dir)
        if not ckpt["single_checkpoint_verified"]:  # fail before the model-stack imports and the 43 GB load
            raise RuntimeError(f"single checkpoint not verified for {bundle_dir}: {json.dumps(ckpt)}")

        import numpy as np
        import torch

        import eval_spatial_v2_libero as ev

        kw: Dict[str, Any] = {}
        if args.pos_scale_m is not None:
            kw["pos_scale_m"] = float(args.pos_scale_m)
        policy = ev.SpatialV2LiberoPolicy(
            bundle_dir=bundle_dir,
            device=ev.resolve_device(args.device),
            dtype=ev.resolve_dtype(args.dtype),
            fast_deltanet_backend=args.fast_deltanet_backend,
            action_exit_layer=args.action_exit_layer,
            replan_steps=args.replan_steps,
            unmirror_x=not args.no_unmirror_x,
            tokenizer_path=args.tokenizer_path or None,
            **kw,
        )
        if policy.model.canonical_contact_conditioning and policy.geo_to_base_mode != "learned_se3":
            raise RuntimeError(f"canonical contact bundle without learned SE(3) aligner: {policy.geo_to_base_mode}")
        chunk_size, action_dim = policy.chunk_shape
        warmup = policy.warmup(calls=args.warmup_calls)
        try:
            import transformers

            tf_version = transformers.__version__
        except Exception:  # noqa: BLE001 - version is informational only
            tf_version = None
        _emit(
            proto,
            {
                "ready": True,
                "bundle_dir": str(bundle_dir),
                "worker_python": sys.executable,
                "worker_torch": torch.__version__,
                "worker_transformers": tf_version,
                "device": str(policy.device),
                "compute_dtype": str(policy.dtype).replace("torch.", ""),
                "fast_deltanet_backend": policy.fast_deltanet_backend,
                "action_exit_layer": policy.action_exit_layer,
                "chunk_size": int(chunk_size),
                "action_dim": int(action_dim),
                "qwen_hw": list(policy.qwen_hw),
                "da3_hw": list(policy.da3_hw),
                "geo_to_base_mode": policy.geo_to_base_mode,
                "canonical_contact": bool(policy.model.canonical_contact_conditioning),
                "tokenizer_dir": str(policy.resolved_tokenizer_dir) if policy.resolved_tokenizer_dir else None,
                "fp32_receipt": policy.fp32_receipt,
                "pose_free_inference": True,
                "external_tools": 0,
                "load_s": round(time.time() - t0, 3),
                "warmup": warmup,
                **ckpt,
            },
        )
    except Exception:  # noqa: BLE001 - report the startup failure to the client, then exit non-zero
        _emit(proto, {"ok": False, "ready": False, "error": traceback.format_exc()})
        sys.exit(2)

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            cmd = req.get("cmd")
            if cmd == "quit":
                _emit(proto, {"ok": True, "event": "quit"})
                break
            if cmd == "ping":
                _emit(proto, {"ok": True, "event": "pong"})
                continue
            if cmd != "predict":
                raise ValueError(f"unknown cmd {cmd!r}")
            wrist = ev.decode_rgb_u8(req["wrist_rgb"])
            agent = ev.decode_rgb_u8(req["agentview_rgb"])
            proprio = np.asarray(req["proprio"], dtype=np.float32).reshape(-1)
            vel = np.asarray(req["gripper_vel"], dtype=np.float32).reshape(3)
            chunk, lat_ms, diag = policy.predict_action_chunk(
                wrist, agent, proprio, lang=str(req["instruction"]), gripper_vel=vel
            )
            _emit(
                proto,
                {
                    "ok": True,
                    "action_chunk": np.asarray(chunk, dtype=np.float32).tolist(),
                    "latency_ms": float(lat_ms),
                    "diag": diag,
                },
            )
        except Exception as exc:  # noqa: BLE001 - every failure goes back to the client, which fails closed
            _emit(proto, {"ok": False, "error": traceback.format_exc(),
                          "nonfinite_action_chunk": isinstance(exc, ev.NonFiniteActionChunkError)})


if __name__ == "__main__":
    main()
