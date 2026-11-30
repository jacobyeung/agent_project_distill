"""Isolated PyTorch 2.10 Policy Worker for Closed-Loop Habitat R2R-CE Evaluation.

Runs inside `sam3_capretry_native_v1` (Python 3.12 + PyTorch 2.10 + transformers 5.12.1).
Loads ONLY ONE self-contained offline `Qwen35NavPolicy` bundle via `load_nav_policy_bundle`
and communicates with `eval_nav_closed_loop.py` (`nav_habitat024`) over a RAM-backed
`/dev/shm` RGB buffer + stdin/stdout `IPC_JSON:` protocol. fd 1 carries `IPC_JSON:` replies only;
every other print (Python or C level) is redirected to stderr before the heavy imports.

Zero external depth, pose, geometry, SAM, DA3, or teacher processes.

Fail-closed: the untimed warmup and every timed step check that `action_logits`,
`action_probs` and `aux_polar` are finite; otherwise the worker emits an `error` payload
and exits with rc 3. The ready payload records the bundle format, the verified FP32
GatedDeltaNet tensor count and (Spatial-V2) `da3_metric_exported`.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, TextIO

IPC_PREFIX = "IPC_JSON:"
NONFINITE_EXIT_CODE = 3
_PROTO: Optional[TextIO] = None  # private dup of the real fd 1; only `emit` writes to it


def _claim_protocol_stdout() -> TextIO:
    """Keep a private handle on the real stdout for IPC and point fd 1 (and `sys.stdout`) at stderr."""
    proto = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    sys.stdout.flush()
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return proto


# Run as the worker: claim fd 1 BEFORE the heavy imports, so no print from torch / transformers / Triton /
# CUDA (Python or C level, with or without a newline) can reach the `IPC_JSON:` stream. Importing this module
# (preflight, tests) leaves stdout alone.
if __name__ == "__main__":
    _PROTO = _claim_protocol_stdout()

import numpy as np  # noqa: E402
import torch  # noqa: E402

from nav_policy import (  # noqa: E402
    STOP_DECISION_MODES,
    NavPolicyConfig,
    Qwen35NavPolicy,
    load_nav_policy_bundle,
    uses_stop_threshold_rule,
)


def emit(payload: Dict[str, object]) -> None:
    stream = _PROTO if _PROTO is not None else sys.stdout
    stream.write(IPC_PREFIX + json.dumps(payload) + "\n")
    stream.flush()


def nonfinite_fields(act_out: Dict[str, object]) -> List[str]:
    """Names of policy outputs holding any NaN/Inf (lists of floats or scalars)."""
    bad: List[str] = []
    for key in ("action_logits", "action_probs", "aux_polar", "stop_prob", "pred_rem_dist_m"):
        val = act_out.get(key)
        if val is None:
            continue
        flat = val if isinstance(val, (list, tuple)) else [val]
        try:
            if not all(math.isfinite(float(x)) for x in flat):
                bad.append(key)
        except (TypeError, ValueError):
            bad.append(key)
    return bad


def bundle_provenance(effective_bundle: str, meta: Dict[str, object], is_s2: bool) -> Dict[str, object]:
    """Bundle format + `da3_metric_exported` (Spatial-V2) for the ready payload; fails closed on exported DA3."""
    if not effective_bundle:
        return {"bundle_format": "tiny", "da3_metric_exported": None, "nav_bridge_config_present": False}
    bdir = Path(effective_bundle)
    if not is_s2:
        return {"bundle_format": "legacy_nav", "da3_metric_exported": None, "nav_bridge_config_present": False}
    model_cfg = meta.get("model_config") if isinstance(meta.get("model_config"), dict) else {}
    da3 = model_cfg.get("da3_metric_exported")  # type: ignore[union-attr]
    bcfg_p = bdir / "nav_bridge_config.json"
    if da3 is None and bcfg_p.is_file():
        da3 = json.loads(bcfg_p.read_text(encoding="utf-8")).get("da3_metric_exported")
    if da3 is True:
        raise RuntimeError(f"Refusing Spatial-V2 bundle {bdir}: da3_metric_exported=True (external geometry teacher)")
    return {
        "bundle_format": str(meta.get("format", "spatial_v2")),
        "da3_metric_exported": da3,
        "nav_bridge_config_present": bcfg_p.is_file(),
    }


def apply_stop_overrides(
    cfg: object,
    stop_threshold: Optional[float] = None,
    stop_rem_dist_m: Optional[float] = None,
    stop_decision_mode: Optional[str] = None,
    suppress_stop: bool = False,
) -> Dict[str, object]:
    """Apply eval-time STOP-rule overrides onto a loaded policy config; returns the effective settings.

    `suppress_stop` (calibration traces only) sets `stop_threshold = inf`, which `decide_stop` never crosses.
    """
    if stop_decision_mode is not None:
        if stop_decision_mode not in STOP_DECISION_MODES:
            raise ValueError(f"--stop-decision-mode must be one of {STOP_DECISION_MODES}, got {stop_decision_mode!r}")
        if stop_decision_mode != "prob" and not bool(getattr(cfg, "use_rem_dist_head", False)):
            raise ValueError(f"--stop-decision-mode {stop_decision_mode} needs a bundle with use_rem_dist_head=True")
        setattr(cfg, "stop_decision_mode", stop_decision_mode)
    if stop_threshold is not None:
        if not (0.0 <= float(stop_threshold) <= 1.0):
            raise ValueError(f"--stop-threshold must be in [0, 1], got {stop_threshold}")
        setattr(cfg, "stop_threshold", float(stop_threshold))
        setattr(cfg, "stop_threshold_explicit", True)  # flat heads: threshold rule, not the v3 argmax
    if stop_rem_dist_m is not None:
        if not (math.isfinite(float(stop_rem_dist_m)) and float(stop_rem_dist_m) >= 0.0):
            raise ValueError(f"--stop-rem-dist-m must be a finite value >= 0, got {stop_rem_dist_m}")
        setattr(cfg, "stop_rem_dist_m", float(stop_rem_dist_m))
    if suppress_stop:
        setattr(cfg, "stop_threshold", float("inf"))
    eff_mode = str(getattr(cfg, "stop_decision_mode", "prob"))
    eff_rem = float(getattr(cfg, "stop_rem_dist_m", 1.0))
    if not suppress_stop and eff_mode in ("rem_dist", "prob_or_rem_dist") and not (math.isfinite(eff_rem) and eff_rem > 0.0):
        # Fail at startup, not at merge: an unsuppressed remaining-distance rule needs a finite positive radius.
        raise ValueError(f"stop_decision_mode={eff_mode} needs a finite stop_rem_dist_m > 0, got {eff_rem}")
    thr = float(getattr(cfg, "stop_threshold", 0.5))
    # Effective loaded STOP rule (bundle config + overrides); the 4-rank merge requires these to agree across shards.
    return {
        "stop_threshold": thr if math.isfinite(thr) else None,
        "stop_suppressed": bool(suppress_stop),
        "suppress_stop": bool(suppress_stop),
        "uses_threshold_rule": bool(uses_stop_threshold_rule(cfg)),
        "stop_decision_mode": str(getattr(cfg, "stop_decision_mode", "prob")),
        "stop_rem_dist_m": float(getattr(cfg, "stop_rem_dist_m", 1.0)),
        "use_rem_dist_head": bool(getattr(cfg, "use_rem_dist_head", False)),
        "stop_uses_polar_cond": getattr(cfg, "stop_uses_polar_cond", None),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Closed-loop Qwen3.5 / Spatial-V2 Nav VLA policy worker over /dev/shm IPC.")
    ap.add_argument("--bundle-dir", type=str, default="", help="Exported offline NavPolicy or Spatial-V2 bundle directory")
    ap.add_argument(
        "--spatial-v2-bundle",
        type=str,
        default="",
        help="Explicit sealed/exported Spatial-V2 Nav-VLA bundle directory (overrides --bundle-dir)",
    )
    ap.add_argument(
        "--fast-deltanet-backend",
        type=str,
        default="",
        choices=["", "reference", "solve_triangular", "triton_fwdsub"],
        help="Optional Spatial-V2 inference GatedDeltaNet backend override (e.g. triton_fwdsub)",
    )
    ap.add_argument(
        "--action-exit-layer",
        type=int,
        default=None,
        help="Optional Spatial-V2 inference action early-exit layer override (e.g. 24)",
    )
    ap.add_argument("--tiny", action="store_true", help="Use tiny random policy (unit tests only)")
    ap.add_argument(
        "--allow-untrained-nav-head",
        action="store_true",
        help="Unit tests only: allow evaluating an untrained Spatial-V2 nav head or QA-only bundle",
    )
    ap.add_argument("--shm-path", type=Path, required=True, help="Path to shared uint8 RGB memmap [H,W,3]")
    ap.add_argument("--image-size", type=int, default=256)
    ap.add_argument("--device", type=str, default="cuda")
    ap.add_argument("--warmup-steps", type=int, default=2)
    ap.add_argument("--stop-threshold", type=float, default=None, help="Override the bundle's p(STOP) threshold")
    ap.add_argument("--stop-rem-dist-m", type=float, default=None, help="Override the remaining-distance STOP threshold (m)")
    ap.add_argument("--stop-decision-mode", type=str, default=None, choices=list(STOP_DECISION_MODES))
    ap.add_argument("--suppress-stop", action="store_true", help="Calibration traces only: never emit STOP (tau = inf)")
    args = ap.parse_args()

    device = torch.device(args.device if (args.device == "cuda" and torch.cuda.is_available()) else "cpu")
    param_dtype = torch.bfloat16 if device.type == "cuda" else torch.float32

    t0 = time.time()
    effective_bundle = args.spatial_v2_bundle or args.bundle_dir
    is_s2 = False
    if args.tiny:
        cfg = NavPolicyConfig(arm_name="TINY", image_size=args.image_size, tiny=True)
        policy = Qwen35NavPolicy.from_backbone(cfg=cfg, param_dtype=param_dtype).to(device)
        fp32_count, _ = policy.verify_fp32_deltanet()
        meta = {"arm": "TINY", "verified_fp32_count": fp32_count}
    else:
        if not effective_bundle:
            raise ValueError("Must pass --bundle-dir or --spatial-v2-bundle (or --tiny for unit tests).")
        from spatial_v2_nav_bridge import is_spatial_v2_bundle, load_any_nav_policy_bundle

        is_s2 = bool(args.spatial_v2_bundle or is_spatial_v2_bundle(effective_bundle))
        if is_s2:
            policy, meta = load_any_nav_policy_bundle(
                effective_bundle,
                device=device,
                param_dtype=param_dtype,
                fast_deltanet_backend=(args.fast_deltanet_backend or None),  # type: ignore[arg-type]
                action_exit_layer=args.action_exit_layer,
                allow_untrained_nav_head=bool(args.allow_untrained_nav_head),
            )
        else:
            policy, meta = load_nav_policy_bundle(effective_bundle, device=device, param_dtype=param_dtype)
    policy.eval()
    stop_settings = apply_stop_overrides(
        policy.cfg,
        stop_threshold=args.stop_threshold,
        stop_rem_dist_m=args.stop_rem_dist_m,
        stop_decision_mode=args.stop_decision_mode,
        suppress_stop=bool(args.suppress_stop),
    )
    provenance = bundle_provenance("" if args.tiny else effective_bundle, meta, is_s2)

    img_size = int(policy.cfg.image_size)
    if img_size != args.image_size:
        raise ValueError(f"Bundle image_size={img_size} != worker --image-size={args.image_size}")

    # Open RAM-backed shared RGB buffer (read-only; parent owns writes)
    rgb_buf = np.memmap(str(args.shm_path), dtype=np.uint8, mode="r", shape=(img_size, img_size, 3))

    # Warm up CUDA kernels so step latencies reflect steady-state batch-1 inference
    warm_cache: Dict[str, object] = {}
    dummy_rgb = np.zeros((img_size, img_size, 3), dtype=np.uint8)
    dummy_prop = np.zeros((policy.cfg.proprio_dim,), dtype=np.float32)
    warmup_ms: List[float] = []
    for _ in range(max(args.warmup_steps, 0)):
        t_w = time.perf_counter()
        with torch.no_grad(), torch.autocast(
            device_type=device.type,
            dtype=torch.bfloat16,
            enabled=(device.type == "cuda"),
        ):
            warm_out = policy.act_step_cached(
                rgb_hwc=dummy_rgb,
                instruction="Walk forward and stop.",
                proprio_cur=dummy_prop,
                episode_cache=warm_cache,
            )
        if device.type == "cuda":
            torch.cuda.synchronize(device)
        warmup_ms.append(round((time.perf_counter() - t_w) * 1000.0, 3))
        bad = nonfinite_fields(warm_out)
        if bad:
            emit({"ready": False, "error": f"non_finite_policy_output during warmup: {bad}"})
            sys.exit(NONFINITE_EXIT_CODE)
    warm_cache.clear()

    load_s = round(time.time() - t0, 3)
    peak_vram_gib = (
        round(torch.cuda.max_memory_allocated(device) / (1024.0**3), 3) if device.type == "cuda" else 0.0
    )
    emit(
        {
            "ready": True,
            "arm": meta.get("arm", policy.cfg.arm_name),
            "backbone_type": policy.cfg.backbone_type,
            "verified_fp32_count": int(meta.get("verified_fp32_count", 0)),
            **provenance,
            "device": str(device),
            "param_dtype": str(param_dtype).replace("torch.", ""),
            "warmup_steps": int(max(args.warmup_steps, 0)),
            "warmup_ms": warmup_ms,
            "image_size": img_size,
            "history_frames": int(policy.cfg.history_frames),
            "action_exit_layer": getattr(policy.cfg, "action_exit_layer", None),
            "fast_deltanet_backend": getattr(policy.cfg, "fast_deltanet_backend", None),
            **stop_settings,
            "load_s": load_s,
            "peak_vram_gib": peak_vram_gib,
        }
    )

    episode_cache: Dict[str, object] = {}
    current_instruction = ""

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        req = json.loads(line)
        cmd = req.get("cmd")
        if cmd == "quit":
            emit({"ok": True, "event": "quit"})
            break
        if cmd == "reset":
            episode_cache = {}
            current_instruction = str(req["instruction"])
            emit({"ok": True, "episode_id": req.get("episode_id")})
            continue
        if cmd == "step":
            proprio = np.asarray(req["proprio"], dtype=np.float32)
            temperature = float(req.get("temperature", 0.0))
            rgb_copy = np.array(rgb_buf, copy=True)

            if device.type == "cuda":
                torch.cuda.synchronize(device)
            t_s = time.perf_counter()
            with torch.no_grad(), torch.autocast(
                device_type=device.type,
                dtype=torch.bfloat16,
                enabled=(device.type == "cuda"),
            ):
                act_out = policy.act_step_cached(
                    rgb_hwc=rgb_copy,
                    instruction=current_instruction,
                    proprio_cur=proprio,
                    episode_cache=episode_cache,
                    temperature=temperature,
                )
            if device.type == "cuda":
                torch.cuda.synchronize(device)
            policy_ms = (time.perf_counter() - t_s) * 1000.0
            bad = nonfinite_fields(act_out)
            if bad or not math.isfinite(policy_ms):
                emit({"error": f"non_finite_policy_output: {bad or ['policy_ms']}"})
                sys.exit(NONFINITE_EXIT_CODE)
            act_out["policy_ms"] = round(policy_ms, 3)
            emit(act_out)
            continue
        emit({"error": f"unknown cmd: {cmd}"})


if __name__ == "__main__":
    main()
