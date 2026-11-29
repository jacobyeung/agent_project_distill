#!/usr/bin/env python3
"""Single-Checkpoint Pose-Free Closed-Loop Evaluator for Spatial-V2 on LIBERO-Spatial & LIBERO-Plus +Cam.

100% Single-Checkpoint Differentiable Inference Contract:
  - ZERO external detectors, ZERO external geometry/depth models, ZERO GT camera extrinsics!
  - Calls `SpatialV2.forward_unified(..., K=None, world_to_base_T=None, base_transform_valid=None)`
    passing ONLY raw dual-view RGB `[wrist, agent]`, language instruction, robot `proprio`, and
    strictly causal finite-difference `gripper_vel`.
  - Supports `--fast-deltanet-backend {reference, solve_triangular, triton_fwdsub}` and
    `--action-exit-layer 24` (retaining all 72/72 protected checkpoint parameters intact).
  - Evaluates:
      * `libero_spatial:50` (500 ordinary episodes across 10 tasks)
      * `plus_camera:libero_spatial` (376 zero-demo unseen `+Cam` viewpoints from `plus_camera_ids.json`)
      * `--offline-smoke` (zero-MuJoCo pose-free inference & latency benchmark for CPU/GPU CI)
  - Saves exact `orchard_kit/kit/compare_arms.py`-compatible JSONL episode receipts, cell `summary.json`,
    batch-1 `p50/p95/p99` ms latency (`<= 150 ms` gate), and optional paired task-clustered Holm 95% CIs
    vs `B0` and `B1`.
"""
from __future__ import annotations

import argparse
import collections
import glob
import json
import math
import os
import pathlib
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch

ROOT = Path("/scratch/jjyeung/orch_home_distill")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from libero_contact_dataset import (
    DEFAULT_POS_SCALE_M,
    LIBERO_SPATIAL_INSTRUCTIONS,
    ActionNormStats,
    quat_xyzw_to_axis_angle,
    tokenize_instruction,
)
from spatial_v2.fast_deltanet import install_fast_deltanet_backend
from spatial_v2.stage2_model import SpatialV2Stage2Model
from train_spatial_v2_libero import load_spatial_v2_bundle_any, verify_all_vla_fp32_invariants

DUMMY_ACTION = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, -1.0]
MAX_STEPS_BY_SUITE = {"libero_spatial": 220, "libero_object": 280, "libero_goal": 300, "libero_10": 520}
DEFAULT_PLUS_CAMERA_IDS = Path("/scratch/jjyeung/preserved_20261128/b15_vla/work/orchard_kit/kit/plus_camera_ids.json")


def robot_state_from_obs(obs: Dict[str, Any]) -> np.ndarray:
    """Exact 8-D LIBERO robot proprioception matching `orchard_kit/kit/vl_eval.py::robot_state`."""
    return np.concatenate(
        [
            np.asarray(obs["robot0_eef_pos"], dtype=np.float64),
            quat_xyzw_to_axis_angle(obs["robot0_eef_quat"]),
            np.asarray(obs["robot0_gripper_qpos"], dtype=np.float64),
        ]
    ).astype(np.float32)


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
    ) -> None:
        self.bundle_dir = Path(bundle_dir)
        self.device = torch.device(device)
        self.dtype = dtype if dtype is not None else (torch.bfloat16 if self.device.type == "cuda" else torch.float32)
        self.replan_steps = max(1, int(replan_steps))
        self.unmirror_x = bool(unmirror_x)
        self.pos_scale_m = float(pos_scale_m)

        self.model, self.load_meta = load_spatial_v2_bundle_any(
            self.bundle_dir,
            device=self.device,
            param_dtype=self.dtype,
            gradient_checkpointing=False,
            offline=True,
        )
        self.model.eval()
        if self.model.vla_head_mode != "qwen_oft" or self.model.qwen_oft_head is None:
            raise RuntimeError(
                f"Bundle at {self.bundle_dir} does not have an active QwenOFTHead (vla_head_mode={self.model.vla_head_mode!r})."
            )

        # Preserve & verify 72/72 GatedDeltaNet FP32 invariant (or tiny layer count)
        self.fp32_receipt = verify_all_vla_fp32_invariants(self.model, check_canonical_head_fp32=False)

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

        # Load offline tokenizer if bundled alongside checkpoint
        self.tokenizer = None
        for tok_cand in (self.bundle_dir / "tokenizer", self.bundle_dir):
            if (tok_cand / "tokenizer.json").is_file() or (tok_cand / "tokenizer_config.json").is_file():
                if not self.model.tiny:
                    from transformers import AutoTokenizer

                    self.tokenizer = AutoTokenizer.from_pretrained(str(tok_cand), local_files_only=True)
                break

        self._tok_cache: Dict[str, Tuple[torch.Tensor, torch.Tensor]] = {}
        self._lang: str = ""
        self._prev_eef_pos: Optional[np.ndarray] = None
        self._chunk_buf: Optional[np.ndarray] = None
        self._chunk_idx: int = 0
        self.latencies_ms: List[float] = []

    def _extract_extra_meta(self) -> Dict[str, Any]:
        for k in ("dtype_manifest", "bundle_config", "model_config"):
            sub = self.load_meta.get(k)
            if isinstance(sub, dict) and isinstance(sub.get("extra_metadata"), dict):
                return sub["extra_metadata"]
        return {}

    def reset(self, task_description: str) -> None:
        self._lang = str(task_description).strip()
        self._prev_eef_pos = None
        self._chunk_buf = None
        self._chunk_idx = 0

    def _get_lang_tokens(self, lang: str) -> Tuple[torch.Tensor, torch.Tensor]:
        if lang not in self._tok_cache:
            ids, mask = tokenize_instruction(lang, seq_len=self.seq_len, vocab_size=self.vocab_size, tokenizer=self.tokenizer)
            self._tok_cache[lang] = (ids.unsqueeze(0).to(self.device), mask.unsqueeze(0).to(self.device))
        return self._tok_cache[lang]

    @torch.inference_mode()
    def predict_action_chunk(
        self,
        wrist_rgb_u8: np.ndarray,
        agent_rgb_u8: np.ndarray,
        proprio: np.ndarray,
        lang: Optional[str] = None,
    ) -> Tuple[np.ndarray, float, Dict[str, Any]]:
        """Strictly pose-free single-checkpoint forward pass (`K=None`, `world_to_base_T=None`).

        Returns `(env_action_chunk [chunk_size, 7], latency_ms, aux_diag)`.
        """
        eff_lang = self._lang if lang is None else str(lang).strip()
        input_ids, attn_mask = self._get_lang_tokens(eff_lang)

        pr = np.asarray(proprio, dtype=np.float32).reshape(-1)
        if self._prev_eef_pos is None:
            vel_np = np.zeros(3, dtype=np.float32)
        else:
            vel_np = ((pr[:3] - self._prev_eef_pos) / self.pos_scale_m).astype(np.float32)
        self._prev_eef_pos = pr[:3].copy()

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
            out = self.model.forward_unified(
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
                allow_full_prompt_slots=True,
                da3_size_hw=self.da3_hw,
                action_exit_layer=self.action_exit_layer,
            )

        if self.device.type == "cuda":
            torch.cuda.synchronize(self.device)
        lat_ms = (time.perf_counter() - t0) * 1000.0
        self.latencies_ms.append(lat_ms)

        dist_out = out.action_distribution
        assert dist_out is not None and dist_out.actions_mean is not None
        raw_pred = dist_out.actions_mean[0].float().cpu().numpy()  # [chunk_size, 7]
        env_chunk = self.action_norm.unnormalize_for_env(raw_pred)
        diag = {
            "has_canonical_contact": dist_out.p_target_base is not None,
            "p_target_base": dist_out.p_target_base[0].float().cpu().tolist() if dist_out.p_target_base is not None else None,
            "r_target": dist_out.r_target[0].float().cpu().tolist() if dist_out.r_target is not None else None,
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
        """Return next 7-D LIBERO action, replanning every `self.replan_steps` steps."""
        if self._chunk_buf is None or self._chunk_idx >= min(self.replan_steps, len(self._chunk_buf)):
            self._chunk_buf, _, _ = self.predict_action_chunk(wrist_rgb_u8, agent_rgb_u8, proprio, lang=lang)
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
    if plus_ids_path is not None and plus_ids_path.is_file():
        obj = json.loads(plus_ids_path.read_text(encoding="utf-8"))
        if suite_name in obj.get("ids", {}):
            return [int(x) for x in obj["ids"][suite_name]]
    libero_home = os.environ.get("LIBERO_HOME", "")
    tc_path = Path(libero_home) / "libero/libero/benchmark/task_classification.json"
    if tc_path.is_file():
        mapping = json.loads(tc_path.read_text(encoding="utf-8"))
        return [int(it["id"]) - 1 for it in mapping[suite_name] if it.get("category") == "Camera Viewpoints"]
    raise FileNotFoundError(
        f"Cannot resolve LIBERO-Plus Camera Viewpoints task IDs for {suite_name}: "
        f"pass --plus-camera-ids-json or set LIBERO_HOME."
    )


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
) -> Dict[str, Any]:
    """Run one closed-loop LIBERO or LIBERO-Plus +Cam cell with per-episode JSONL resume."""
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

    cell_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = cell_dir / f"w{worker}.jsonl"

    suite = benchmark.get_benchmark_dict()[suite_name]()
    pairs = [(t, k) for t in task_ids for k in range(trials)]
    pairs = pairs[worker::workers]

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
    """Zero-MuJoCo pose-free inference & latency benchmark (verifies zero GT extrinsics & output shapes)."""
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
        assert chunk.shape == (policy.model.vla_head_cfg.chunk_size, policy.model.vla_head_cfg.action_dim)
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
        "fp32_receipt": policy.fp32_receipt,
        "latency": lat,
    }
    (out_dir / "eval_summary.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Spatial-V2 Pose-Free LIBERO-Spatial & LIBERO-Plus +Cam Evaluator")
    ap.add_argument("--bundle-dir", type=str, required=True)
    ap.add_argument("--out-dir", type=str, required=True)
    ap.add_argument("--cells", type=str, default="libero_spatial:50,plus_camera:libero_spatial")
    ap.add_argument("--plus-camera-ids-json", type=str, default=str(DEFAULT_PLUS_CAMERA_IDS))
    ap.add_argument("--device", type=str, default="cuda" if torch.cuda.is_available() else "cpu")
    ap.add_argument("--dtype", type=str, default="auto", choices=["auto", "fp32", "bf16"])
    ap.add_argument("--fast-deltanet-backend", type=str, default="solve_triangular", choices=["reference", "solve_triangular", "triton_fwdsub"])
    ap.add_argument("--action-exit-layer", type=int, default=None)
    ap.add_argument("--replan-steps", type=int, default=8)
    ap.add_argument("--worker", type=int, default=0)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--limit-tasks", type=int, default=0)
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

    dtype = None
    if args.dtype == "fp32":
        dtype = torch.float32
    elif args.dtype == "bf16":
        dtype = torch.bfloat16

    policy = SpatialV2LiberoPolicy(
        bundle_dir=args.bundle_dir,
        device=args.device,
        dtype=dtype,
        fast_deltanet_backend=args.fast_deltanet_backend,
        action_exit_layer=args.action_exit_layer,
        replan_steps=args.replan_steps,
    )

    if args.offline_smoke:
        receipt = run_offline_pose_free_smoke(policy, out_dir=out_dir, num_steps=args.smoke_steps, seed=args.seed)
        print(json.dumps(receipt, indent=2), flush=True)
        return

    plus_ids = Path(args.plus_camera_ids_json) if args.plus_camera_ids_json else None
    cell_summaries: Dict[str, Any] = {}
    for cell in [c.strip() for c in args.cells.split(",") if c.strip()]:
        cell_summaries[cell] = run_libero_cell(
            policy,
            cell_spec=cell,
            out_dir=out_dir,
            worker=args.worker,
            workers=args.workers,
            seed=args.seed,
            limit_tasks=args.limit_tasks,
            plus_ids_path=plus_ids,
        )

    # Compute paired +Cam drop when both ordinary & plus_camera cells ran
    ord_rate = next((v["rate_pct"] for k, v in cell_summaries.items() if not k.startswith("plus_camera:")), None)
    cam_rate = next((v["rate_pct"] for k, v in cell_summaries.items() if k.startswith("plus_camera:")), None)
    cam_drop_pp = round(ord_rate - cam_rate, 2) if (ord_rate is not None and cam_rate is not None) else None

    baselines: Dict[str, str | Path] = {}
    if args.compare_b0:
        baselines["B0"] = args.compare_b0
    if args.compare_b1:
        baselines["B1"] = args.compare_b1
    holm_cmp = compute_paired_holm_comparison(out_dir, baselines) if baselines else None

    final_receipt = {
        "bundle_dir": str(args.bundle_dir),
        "pose_free_inference": True,
        "external_tools": 0,
        "fp32_receipt": policy.fp32_receipt,
        "cells": cell_summaries,
        "paired_cam_drop_pp": cam_drop_pp,
        "latency": policy.latency_summary(),
        "holm_comparison": holm_cmp,
    }
    (out_dir / "eval_summary.json").write_text(json.dumps(final_receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(final_receipt, indent=2), flush=True)


if __name__ == "__main__":
    main()
