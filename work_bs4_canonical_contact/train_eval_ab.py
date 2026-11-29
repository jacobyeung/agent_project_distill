#!/usr/bin/env python3
"""Equal-budget A/B falsification suite for BS4 Candidate #1:
Canonical Robot-Frame Object/Contact Action Conditioning (`r_target = p_target^base - p_gripper^base`).

Runs ALL three protocols on GPU 5 (`seed=17`, matched param count `V1 <= V0`, identical optimizer budget):
  - Protocol A: Pure real LIBERO-Spatial `d5_s0` (40 train / 10 unseen test eps across all 10 tasks,
                real m544 Qwen3.5 + Stage-1B-Geom v3 features, strictly disjoint unseen `+Cam` 20-30 deg / 16-24 cm).
  - Protocol B: Zero-shortcut randomized tabletop SE(2) workspace placement (±15 cm, ±30 deg) on the
                same 50 real LIBERO-Spatial episodes + unseen `+Cam` (kills `text -> fixed_xyz` shortcut!).
  - Protocol C: Paired closed-loop identical-distractor manipulation rollout (2 identical black bowls +
                ramekin + plate, 100 unseen randomized layouts x {ordinary, unseen +Cam}, 8-step chunks,
                transparently labeled kinematic 3D projective rollout since MuJoCo is absent locally).
  - Latency & VRAM benchmark (Batch-1 RTX 6000 Ada overhead of `V1` vs `V0`).

Strict Codex KILL Bar (`bs4_spatial_v2_v1_codex.md:467`):
  PROMOTE ONLY IF:
    - Paired-view action discrepancy (`Δ_pair`) drops >= 20%
    - AND `+Cam` action L1 error (`Δ_+cam`) drops >= 10%
    - AND ordinary-view action L1 error (`Δ_ord`) does NOT worsen by > 5%
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, "/scratch/jjyeung/orch_home_distill")

from canonical_contact import (
    CanonicalContactVLA,
    PolicyConfig,
    QwenOFTBaselinePolicy,
    cam_to_base_points,
    canonical_contact_aux_loss,
    compose_se3,
    compute_canonical_contact_descriptor,
    count_trainable_params,
    invert_se3,
    qwen_oft_action_loss,
)

ROOT = Path("/scratch/jjyeung/orch_home_distill/work_bs4_canonical_contact")
CACHE_DIR = ROOT / "cache"
OUT_DIR = ROOT / "results"


# ---------------------------------------------------------------------------
# Data Loading & Protocol B Rigid Tabletop SE(2) Augmentation
# ---------------------------------------------------------------------------


class CachedLiberoDataset:
    """In-memory GPU/CPU store of all cached m544 + Stage-1B-Geom v3 features across 3 views."""

    def __init__(self, cache_dir: Path, device: torch.device) -> None:
        self.meta = json.loads((cache_dir / "meta.json").read_text())
        st = np.load(cache_dir / "states.npz", allow_pickle=False)
        geo = np.load(cache_dir / "stage1b_geo.npz", allow_pickle=False)
        txt = torch.load(cache_dir / "qwen_text_l8.pt", map_location="cpu", weights_only=False)

        self.N = int(st["proprio"].shape[0])
        self.is_test = st["is_test"].astype(bool)
        self.train_idx = np.where(~self.is_test)[0]
        self.test_idx = np.where(self.is_test)[0]

        # States (keep on GPU — tiny!)
        self.proprio = torch.from_numpy(st["proprio"]).float().to(device)
        self.vel = torch.from_numpy(st["vel"]).float().to(device)
        self.T_base_wrist = torch.from_numpy(st["T_base_wrist"]).float().to(device)
        self.T_base_agent = {
            "ord": torch.from_numpy(st["T_base_agent_ord"]).float().to(device),
            "cam1": torch.from_numpy(st["T_base_agent_cam1"]).float().to(device),
            "cam2": torch.from_numpy(st["T_base_agent_cam2"]).float().to(device),
        }
        self.K_agent = torch.from_numpy(st["K_agent_std"]).float().to(device)
        self.K_wrist = torch.from_numpy(st["K_wrist_std"]).float().to(device)
        self.actions = torch.from_numpy(st["actions"]).float().to(device)
        self.p_target_gt = torch.from_numpy(st["p_target_gt"]).float().to(device)
        self.p_ref_gt = torch.from_numpy(st["p_ref_gt"]).float().to(device)
        self.phase = torch.from_numpy(st["phase"]).long().to(device)
        self.task_id = torch.from_numpy(st["task_id"]).long().to(device)
        self.ep_idx = torch.from_numpy(st["ep_idx"]).long().to(device)

        # Text L8 [10, L, 4096]
        self.text_l8 = txt["l8"].to(device=device, dtype=torch.float16)
        self.text_mask = txt["attn_mask"].to(device=device, dtype=torch.bool)

        # Stage-1B geometry per view (keep on GPU — ~250 MB total!)
        self.geo: Dict[str, Dict[str, torch.Tensor]] = {}
        for v in ("ord", "cam1", "cam2"):
            self.geo[v] = {
                "z_final": torch.from_numpy(geo[f"{v}_z_final"]).to(device=device, dtype=torch.float16),
                "z_conf": torch.from_numpy(geo[f"{v}_z_conf"]).to(device=device, dtype=torch.float16),
                "rot": torch.from_numpy(geo[f"{v}_rot"]).to(device=device, dtype=torch.float32),
                "trans": torch.from_numpy(geo[f"{v}_trans"]).to(device=device, dtype=torch.float32),
                "log_fx_w": torch.from_numpy(geo[f"{v}_log_fx_w"]).to(device=device, dtype=torch.float32),
                "log_fy_h": torch.from_numpy(geo[f"{v}_log_fy_h"]).to(device=device, dtype=torch.float32),
                "gravity": torch.from_numpy(geo[f"{v}_gravity"]).to(device=device, dtype=torch.float32),
                "cam_tokens": torch.from_numpy(geo[f"{v}_cam_tokens"]).to(device=device, dtype=torch.float16),
                "patch_geo": torch.from_numpy(geo[f"{v}_patch_geo"]).to(device=device, dtype=torch.float16),
            }

        # Qwen3.5 merged visual tokens [N, 64, 4096] fp16 (load to GPU directly: ~1.5 GB x 4 = 6.0 GB on 48GB Ada!)
        t0 = time.perf_counter()
        self.vis_wrist = torch.from_numpy(np.load(cache_dir / "qwen_vis_wrist.npy")).to(device=device, dtype=torch.float16)
        self.vis_agent = {
            "ord": torch.from_numpy(np.load(cache_dir / "qwen_vis_agent_ord.npy")).to(device=device, dtype=torch.float16),
            "cam1": torch.from_numpy(np.load(cache_dir / "qwen_vis_agent_cam1.npy")).to(device=device, dtype=torch.float16),
            "cam2": torch.from_numpy(np.load(cache_dir / "qwen_vis_agent_cam2.npy")).to(device=device, dtype=torch.float16),
        }
        print(
            f"[DATA LOADED to GPU in {time.perf_counter()-t0:.1f}s] "
            f"N={self.N} (train={len(self.train_idx)}, test={len(self.test_idx)}) "
            f"vram={torch.cuda.memory_allocated()/1024**3:.2f} GiB",
            flush=True,
        )

    @staticmethod
    def _make_se2_shift(bsz: int, device: torch.device, rng_gen: Optional[torch.Generator] = None,
                        xy_range: float = 0.15, yaw_deg_range: float = 30.0) -> Tuple[torch.Tensor, torch.Tensor]:
        """Sample random rigid tabletop SE(2) transform T_shift = (R_z(yaw), [dx, dy, 0]) in robot-base frame."""
        if rng_gen is not None:
            u = torch.rand((bsz, 3), generator=rng_gen, device="cpu").to(device)
        else:
            u = torch.rand((bsz, 3), device=device)
        dx = (u[:, 0] * 2.0 - 1.0) * xy_range
        dy = (u[:, 1] * 2.0 - 1.0) * xy_range
        yaw = (u[:, 2] * 2.0 - 1.0) * math.radians(yaw_deg_range)
        c, s = torch.cos(yaw), torch.sin(yaw)
        R = torch.zeros((bsz, 3, 3), device=device, dtype=torch.float32)
        R[:, 0, 0] = c; R[:, 0, 1] = -s
        R[:, 1, 0] = s; R[:, 1, 1] = c
        R[:, 2, 2] = 1.0
        T = torch.eye(4, device=device, dtype=torch.float32).unsqueeze(0).repeat(bsz, 1, 1)
        T[:, :3, :3] = R
        T[:, 0, 3] = dx
        T[:, 1, 3] = dy
        return T, R

    @staticmethod
    def _apply_se2_to_batch(batch: Dict[str, torch.Tensor], T_shift: torch.Tensor, R_shift: torch.Tensor) -> Dict[str, torch.Tensor]:
        """Consistently transform robot-base proprio, vel, FK, extrinsics, actions, and 3D targets by T_shift."""
        out = dict(batch)
        prop = batch["proprio"].clone()
        # Rotate & translate EEF xyz; rotate EEF axis-angle vector (exact SO(3) adjoint: R_z @ aa)!
        p_new = cam_to_base_points(prop[:, :3], T_shift)
        aa_new = torch.bmm(R_shift, prop[:, 3:6].unsqueeze(-1)).squeeze(-1)
        prop[:, :3] = p_new
        prop[:, 3:6] = aa_new
        out["proprio"] = prop

        out["vel"] = torch.bmm(R_shift, batch["vel"].unsqueeze(-1)).squeeze(-1)
        out["T_base_wrist"] = compose_se3(T_shift, batch["T_base_wrist"])
        out["T_base_agent"] = compose_se3(T_shift, batch["T_base_agent"])
        out["p_target_gt"] = cam_to_base_points(batch["p_target_gt"], T_shift)
        out["p_ref_gt"] = cam_to_base_points(batch["p_ref_gt"], T_shift)

        # Rotate 8-step robot-base delta actions (dp and drot are free vectors in base frame!)
        act = batch["actions"].clone()
        act[:, :, :3] = torch.bmm(act[:, :, :3], R_shift.transpose(1, 2))
        act[:, :, 3:6] = torch.bmm(act[:, :, 3:6], R_shift.transpose(1, 2))
        out["actions"] = act
        return out

    def get_batch(
        self,
        idx: torch.Tensor,
        view: str,
        se2_shift: Optional[Tuple[torch.Tensor, torch.Tensor]] = None,
    ) -> Dict[str, torch.Tensor]:
        bsz = idx.shape[0]
        tid = self.task_id[idx]
        g = self.geo[view]
        batch = {
            "vis_wrist": self.vis_wrist[idx],
            "vis_agent": self.vis_agent[view][idx],
            "text_l8": self.text_l8[tid],
            "text_mask": self.text_mask[tid],
            "z_final": g["z_final"][idx],
            "z_conf": g["z_conf"][idx],
            "rot": g["rot"][idx],
            "trans": g["trans"][idx],
            "log_fx_w": g["log_fx_w"][idx],
            "log_fy_h": g["log_fy_h"][idx],
            "gravity": g["gravity"][idx],
            "cam_tokens": g["cam_tokens"][idx],
            "patch_geo": g["patch_geo"][idx],
            "proprio": self.proprio[idx],
            "vel": self.vel[idx],
            "T_base_wrist": self.T_base_wrist[idx],
            "T_base_agent": self.T_base_agent[view][idx],
            "K_agent": self.K_agent.unsqueeze(0).expand(bsz, -1, -1),
            "K_wrist": self.K_wrist.unsqueeze(0).expand(bsz, -1, -1),
            "actions": self.actions[idx],
            "p_target_gt": self.p_target_gt[idx],
            "p_ref_gt": self.p_ref_gt[idx],
            "phase": self.phase[idx],
            "task_id": tid,
        }
        if se2_shift is not None:
            batch = self._apply_se2_to_batch(batch, se2_shift[0], se2_shift[1])
        return batch


# ---------------------------------------------------------------------------
# Equal-Budget Trainer & Multi-Slice Evaluator (Protocols A & B)
# ---------------------------------------------------------------------------


def train_and_eval_arm(
    arm_name: str,
    ds: CachedLiberoDataset,
    device: torch.device,
    protocol: str,
    model_type: str,  # "v0" or "v1"
    view_mode: str,   # "ord_only", "camaug", "paired_cons"
    use_known_extrinsics: bool = False,
    blind_visual: bool = False,
    steps: int = 1600,
    batch_size: int = 32,
    lr: float = 3e-4,
    seed: int = 17,
) -> Tuple[nn.Module, Dict]:
    """Train one arm at exact equal optimizer step budget & evaluate on all unseen slices."""
    torch.manual_seed(seed)
    np.random.seed(seed)

    cfg = PolicyConfig(use_known_extrinsics=use_known_extrinsics, blind_visual=blind_visual)
    model: nn.Module = CanonicalContactVLA(cfg) if model_type == "v1" else QwenOFTBaselinePolicy(cfg)
    model = model.to(device)
    n_params = count_trainable_params(model)

    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=steps, eta_min=lr * 0.05)

    train_idx_t = torch.from_numpy(ds.train_idx).to(device)
    n_train = len(train_idx_t)
    gen_train = torch.Generator(device="cpu").manual_seed(seed + 1000)

    t0 = time.perf_counter()
    model.train()
    last_log = {}
    for step in range(1, steps + 1):
        perm = torch.randint(0, n_train, (batch_size,), generator=gen_train).to(device)
        idx = train_idx_t[perm]

        se2 = None
        if protocol == "B":
            # Random per-sample tabletop SE(2) workspace placement (+/-15cm, +/-30deg)
            se2 = ds._make_se2_shift(batch_size, device, rng_gen=gen_train, xy_range=0.15, yaw_deg_range=30.0)

        opt.zero_grad(set_to_none=True)
        if view_mode == "ord_only":
            b0 = ds.get_batch(idx, "ord", se2_shift=se2)
            o0 = model(b0)
            loss = qwen_oft_action_loss(o0["actions_mean"], o0["actions_log_std"], b0["actions"])
            if model_type == "v1":
                l_aux, aux_s = canonical_contact_aux_loss(
                    o0, b0["p_target_gt"], b0["p_ref_gt"], b0["T_base_agent"], use_pose_sup=(not use_known_extrinsics)
                )
                loss = loss + 0.5 * l_aux
        elif view_mode == "camaug":
            # Sample 2 views per state (ord + random shifted cam1/cam2) for exact matched update compute
            v2 = "cam1" if (step % 2 == 0) else "cam2"
            b1 = ds.get_batch(idx, "ord", se2_shift=se2)
            b2 = ds.get_batch(idx, v2, se2_shift=se2)
            o1 = model(b1)
            o2 = model(b2)
            loss = 0.5 * (
                qwen_oft_action_loss(o1["actions_mean"], o1["actions_log_std"], b1["actions"])
                + qwen_oft_action_loss(o2["actions_mean"], o2["actions_log_std"], b2["actions"])
            )
            if model_type == "v1":
                l_a1, _ = canonical_contact_aux_loss(
                    o1, b1["p_target_gt"], b1["p_ref_gt"], b1["T_base_agent"], use_pose_sup=(not use_known_extrinsics)
                )
                l_a2, _ = canonical_contact_aux_loss(
                    o2, b2["p_target_gt"], b2["p_ref_gt"], b2["T_base_agent"], use_pose_sup=(not use_known_extrinsics)
                )
                loss = loss + 0.5 * 0.5 * (l_a1 + l_a2)
        elif view_mode == "paired_cons":
            # Same-state paired camera views: rotate pairs across (ord, cam1), (ord, cam2), (cam1, cam2)
            mod = step % 3
            va, vb = ("ord", "cam1") if mod == 0 else (("ord", "cam2") if mod == 1 else ("cam1", "cam2"))
            b1 = ds.get_batch(idx, va, se2_shift=se2)
            b2 = ds.get_batch(idx, vb, se2_shift=se2)
            o1 = model(b1)
            o2 = model(b2)
            l_act = 0.5 * (
                qwen_oft_action_loss(o1["actions_mean"], o1["actions_log_std"], b1["actions"])
                + qwen_oft_action_loss(o2["actions_mean"], o2["actions_log_std"], b2["actions"])
            )
            l_pair_act = F.l1_loss(o1["actions_mean"].float(), o2["actions_mean"].float())
            loss = l_act + 0.35 * l_pair_act
            if model_type == "v1":
                l_a1, aux1 = canonical_contact_aux_loss(
                    o1, b1["p_target_gt"], b1["p_ref_gt"], b1["T_base_agent"], use_pose_sup=(not use_known_extrinsics)
                )
                l_a2, aux2 = canonical_contact_aux_loss(
                    o2, b2["p_target_gt"], b2["p_ref_gt"], b2["T_base_agent"], use_pose_sup=(not use_known_extrinsics)
                )
                l_pair_pos = F.l1_loss(o1["p_target_base"].float(), o2["p_target_base"].float()) + 0.5 * F.l1_loss(
                    o1["p_ref_base"].float(), o2["p_ref_base"].float()
                )
                # Also supervise a_canon directly so canonical branch stays crisp & invariant!
                l_canon_act = 0.5 * (
                    F.smooth_l1_loss(o1["a_canon"].float(), b1["actions"].float(), beta=0.1)
                    + F.smooth_l1_loss(o2["a_canon"].float(), b2["actions"].float(), beta=0.1)
                )
                loss = loss + 0.5 * 0.5 * (l_a1 + l_a2) + 0.5 * l_pair_pos + 0.25 * l_canon_act
                last_log = {
                    "tgt_cm": 0.5 * (aux1["l_tgt_cm"] + aux2["l_tgt_cm"]),
                    "gate": float(o1["fusion_gate_mean"].item()),
                }
        else:
            raise ValueError(view_mode)

        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        sched.step()

    train_s = time.perf_counter() - t0

    # Evaluate deterministically on ALL unseen test episodes across {ord, cam1 (+Cam_R), cam2 (+Cam_L)}
    metrics = evaluate_arm(model, ds, device, protocol=protocol, model_type=model_type)
    metrics["arm"] = arm_name
    metrics["protocol"] = protocol
    metrics["params"] = n_params
    metrics["steps"] = steps
    metrics["train_s"] = round(train_s, 2)
    metrics["train_last"] = last_log
    print(
        f"[{protocol}:{arm_name:24s}] params={n_params:,} ({train_s:.1f}s) | "
        f"ord={metrics['ord_l1']:.4f} ({metrics['ord_xyz_mm']:.1f}mm) | "
        f"+Cam={metrics['cam_l1']:.4f} ({metrics['cam_xyz_mm']:.1f}mm) | "
        f"pair={metrics['pair_l1']:.4f} | distractor_+Cam={metrics['pregrasp_cam_l1']:.4f}",
        flush=True,
    )
    return model, metrics


@torch.no_grad()
def evaluate_arm(
    model: nn.Module,
    ds: CachedLiberoDataset,
    device: torch.device,
    protocol: str,
    model_type: str,
) -> Dict:
    model.eval()
    test_idx_t = torch.from_numpy(ds.test_idx).to(device)
    n_test = len(test_idx_t)

    # Fixed deterministic per-episode tabletop SE(2) shifts for Protocol B evaluation (identical across ALL arms!)
    se2_all = None
    if protocol == "B":
        g_ev = torch.Generator(device="cpu").manual_seed(9999)
        ep_ids = ds.ep_idx[test_idx_t].cpu().numpy()
        uniq_eps = sorted(set(ep_ids.tolist()))
        T_ep, R_ep = ds._make_se2_shift(len(uniq_eps), device, rng_gen=g_ev, xy_range=0.15, yaw_deg_range=30.0)
        ep_to_i = {e: i for i, e in enumerate(uniq_eps)}
        map_idx = torch.tensor([ep_to_i[e] for e in ep_ids.tolist()], device=device, dtype=torch.long)
        se2_all = (T_ep[map_idx], R_ep[map_idx])

    preds: Dict[str, torch.Tensor] = {}
    p_tgt_preds: Dict[str, torch.Tensor] = {}
    T_est_preds: Dict[str, torch.Tensor] = {}
    gates: Dict[str, float] = {}
    gt_actions = None
    gt_ptgt = None
    gt_Tba: Dict[str, torch.Tensor] = {}

    bs = 128
    for v in ("ord", "cam1", "cam2"):
        a_list, p_list, T_list, g_list, gt_a_l, gt_p_l, gt_T_l = [], [], [], [], [], [], []
        for s in range(0, n_test, bs):
            e = min(n_test, s + bs)
            sub_idx = test_idx_t[s:e]
            sub_se2 = (se2_all[0][s:e], se2_all[1][s:e]) if se2_all is not None else None
            b = ds.get_batch(sub_idx, v, se2_shift=sub_se2)
            out = model(b)
            a_list.append(out["actions_mean"].float())
            gt_a_l.append(b["actions"].float())
            gt_p_l.append(b["p_target_gt"].float())
            gt_T_l.append(b["T_base_agent"].float())
            if model_type == "v1":
                p_list.append(out["p_target_base"].float())
                T_list.append(out["T_base_agent_est"].float())
                g_list.append(float(out["fusion_gate_mean"].item()))
        preds[v] = torch.cat(a_list, dim=0)
        gt_actions = torch.cat(gt_a_l, dim=0)
        gt_ptgt = torch.cat(gt_p_l, dim=0)
        gt_Tba[v] = torch.cat(gt_T_l, dim=0)
        if model_type == "v1":
            p_tgt_preds[v] = torch.cat(p_list, dim=0)
            T_est_preds[v] = torch.cat(T_list, dim=0)
            gates[v] = float(np.mean(g_list))

    phase_t = ds.phase[test_idx_t]
    task_t = ds.task_id[test_idx_t]
    pregrasp_mask = phase_t == 0                           # Identical-distractor pre-grasp slice!
    elevated_mask = (task_t == 4) | (task_t == 9)          # Elevated drawer/cabinet 3D parallax slice!
    pos_scale_mm = float(ds.meta["pos_scale_m"]) * 1000.0  # 15.0 mm per unit

    def _slice_stats(mask: torch.Tensor):
        a_ord = preds["ord"][mask]
        a_c1 = preds["cam1"][mask]
        a_c2 = preds["cam2"][mask]
        gt = gt_actions[mask]
        ord_l1 = float((a_ord - gt).abs().mean().item())
        cam_l1 = float(0.5 * ((a_c1 - gt).abs().mean().item() + (a_c2 - gt).abs().mean().item()))
        # Paired-view action discrepancy across ALL 3 view pairs (ord-c1, ord-c2, c1-c2)
        p_oc1 = float((a_ord - a_c1).abs().mean().item())
        p_oc2 = float((a_ord - a_c2).abs().mean().item())
        p_c12 = float((a_c1 - a_c2).abs().mean().item())
        pair_l1 = (p_oc1 + p_oc2 + p_c12) / 3.0
        # Physical 3D translation error (mm/step L2 norm)
        ord_xyz_mm = float((a_ord[..., :3] - gt[..., :3]).norm(dim=-1).mean().item() * pos_scale_mm)
        cam_xyz_mm = float(
            0.5
            * (
                (a_c1[..., :3] - gt[..., :3]).norm(dim=-1).mean().item()
                + (a_c2[..., :3] - gt[..., :3]).norm(dim=-1).mean().item()
            )
            * pos_scale_mm
        )
        # Cumulative 8-step trajectory endpoint error (mm)
        ord_end_mm = float((a_ord[..., :3].sum(dim=1) - gt[..., :3].sum(dim=1)).norm(dim=-1).mean().item() * pos_scale_mm)
        cam_end_mm = float(
            0.5
            * (
                (a_c1[..., :3].sum(dim=1) - gt[..., :3].sum(dim=1)).norm(dim=-1).mean().item()
                + (a_c2[..., :3].sum(dim=1) - gt[..., :3].sum(dim=1)).norm(dim=-1).mean().item()
            )
            * pos_scale_mm
        )
        grip_ord = float(((a_ord[..., 6] > 0) == (gt[..., 6] > 0)).float().mean().item() * 100.0)
        grip_cam = float(
            0.5
            * (
                ((a_c1[..., 6] > 0) == (gt[..., 6] > 0)).float().mean().item()
                + ((a_c2[..., 6] > 0) == (gt[..., 6] > 0)).float().mean().item()
            )
            * 100.0
        )
        return dict(
            ord_l1=ord_l1,
            cam_l1=cam_l1,
            pair_l1=pair_l1,
            pair_ord_cam=0.5 * (p_oc1 + p_oc2),
            pair_cam1_cam2=p_c12,
            ord_xyz_mm=ord_xyz_mm,
            cam_xyz_mm=cam_xyz_mm,
            ord_end_mm=ord_end_mm,
            cam_end_mm=cam_end_mm,
            grip_ord_pct=grip_ord,
            grip_cam_pct=grip_cam,
        )

    all_m = torch.ones(n_test, device=device, dtype=torch.bool)
    s_all = _slice_stats(all_m)
    s_pre = _slice_stats(pregrasp_mask)
    s_elv = _slice_stats(elevated_mask)

    res = dict(
        **s_all,
        n_test=n_test,
        n_pregrasp=int(pregrasp_mask.sum().item()),
        n_elevated=int(elevated_mask.sum().item()),
        pregrasp_ord_l1=s_pre["ord_l1"],
        pregrasp_cam_l1=s_pre["cam_l1"],
        pregrasp_pair_l1=s_pre["pair_l1"],
        pregrasp_cam_end_mm=s_pre["cam_end_mm"],
        elevated_ord_l1=s_elv["ord_l1"],
        elevated_cam_l1=s_elv["cam_l1"],
        elevated_pair_l1=s_elv["pair_l1"],
    )

    if model_type == "v1":
        res["tgt_err_ord_cm"] = float((p_tgt_preds["ord"] - gt_ptgt).norm(dim=-1).mean().item() * 100.0)
        res["tgt_err_cam_cm"] = float(
            0.5
            * (
                (p_tgt_preds["cam1"] - gt_ptgt).norm(dim=-1).mean().item()
                + (p_tgt_preds["cam2"] - gt_ptgt).norm(dim=-1).mean().item()
            )
            * 100.0
        )
        res["tgt_pair_cm"] = float(
            (
                (p_tgt_preds["ord"] - p_tgt_preds["cam1"]).norm(dim=-1).mean().item()
                + (p_tgt_preds["ord"] - p_tgt_preds["cam2"]).norm(dim=-1).mean().item()
                + (p_tgt_preds["cam1"] - p_tgt_preds["cam2"]).norm(dim=-1).mean().item()
            )
            / 3.0
            * 100.0
        )
        # Camera pose error on unseen +Cam
        rot_errs, trans_errs = [], []
        for vc in ("cam1", "cam2"):
            R_e = T_est_preds[vc][:, :3, :3]
            R_g = gt_Tba[vc][:, :3, :3]
            tr = (R_e * R_g).sum(dim=(-2, -1))  # trace(R_e R_g^T)
            ang = torch.acos(((tr - 1.0) * 0.5).clamp(-1.0, 1.0)) * (180.0 / math.pi)
            rot_errs.append(float(ang.mean().item()))
            trans_errs.append(float((T_est_preds[vc][:, :3, 3] - gt_Tba[vc][:, :3, 3]).norm(dim=-1).mean().item() * 100.0))
        res["cam_pose_rot_err_deg"] = float(np.mean(rot_errs))
        res["cam_pose_trans_err_cm"] = float(np.mean(trans_errs))
        res["fusion_gate_ord"] = gates["ord"]
        res["fusion_gate_cam"] = 0.5 * (gates["cam1"] + gates["cam2"])

    return res


# ---------------------------------------------------------------------------
# Protocol C: Paired Closed-Loop Identical-Distractor Kinematic Rollout
# (Two identical black bowls + ramekin + plate, randomized 3D positions,
#  8-step action-chunk closed-loop execution under ordinary & unseen +Cam!)
# ---------------------------------------------------------------------------


def run_protocol_c_closed_loop(device: torch.device, seed: int = 17) -> Dict:
    """Self-contained paired closed-loop identical-distractor manipulation benchmark.

    Transparently uses exact 3D pinhole projective geometry + kinematic tabletop execution
    (because MuJoCo/LIBERO sim is not installed locally on trinity-2-28).
    Every scene has 4 objects in 3D robot-base frame:
      - 2 visually IDENTICAL black bowls (identical appearance embedding; distinguished ONLY
        by 3D proximity to the reference ramekin: instruction = "pick bowl next to ramekin" vs
        "pick bowl farthest from ramekin"!)
      - 1 reference ramekin
      - 1 target placement plate
    At every step, camera-frame 2D/3D observations are projected into the active camera
    (ordinary OR unseen +Cam ±22-32 deg yaw, ±15 deg pitch, ±20 cm shift) with realistic depth noise
    (sigma=1.5 cm). Both equal-budget models (`V0_oft_camaug` vs `V1_canonical_contact`) execute
    8-step closed-loop action chunks on 100 unseen randomized test scenes!
    """
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)

    # Exact LIBERO agentview base pose
    T_ord = np.array(
        [[0.0, 0.6283, -0.7780, 0.6586], [1.0, 0.0, 0.0, 0.0], [0.0, -0.7780, -0.6283, 1.6104], [0.0, 0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    K = np.array([[309.02, 0.0, 128.0], [0.0, 309.02, 128.0], [0.0, 0.0, 1.0]], dtype=np.float64)

    def _orbit_cam(yaw_d, pitch_d, t_off):
        from build_dataset import make_shifted_camera_exact
        return make_shifted_camera_exact(T_ord, yaw_d, pitch_d, 0.0, np.array(t_off, dtype=np.float64))

    def _sample_scene():
        # Randomize all 4 objects on tabletop z=0.90m with minimum 14cm separation
        while True:
            pts = np.stack([
                np.array([rng.uniform(-0.25, 0.12), rng.uniform(-0.22, 0.28), 0.90]),  # bowl A
                np.array([rng.uniform(-0.25, 0.12), rng.uniform(-0.22, 0.28), 0.90]),  # bowl B (identical!)
                np.array([rng.uniform(-0.25, 0.12), rng.uniform(-0.22, 0.28), 0.90]),  # ramekin
                np.array([rng.uniform(-0.18, 0.15), rng.uniform(-0.22, 0.28), 0.90]),  # plate
            ])
            # Ensure well-separated and unambiguous closest bowl to ramekin
            d_ab = np.linalg.norm(pts[0, :2] - pts[1, :2])
            d_ar = np.linalg.norm(pts[0, :2] - pts[2, :2])
            d_br = np.linalg.norm(pts[1, :2] - pts[2, :2])
            d_ap = np.linalg.norm(pts[0, :2] - pts[3, :2])
            d_bp = np.linalg.norm(pts[1, :2] - pts[3, :2])
            if d_ab > 0.14 and abs(d_ar - d_br) > 0.08 and d_ap > 0.12 and d_bp > 0.12:
                break
        # Task 0: pick bowl CLOSEST to ramekin; Task 1: pick bowl FARTHEST from ramekin
        task = int(rng.integers(0, 2))
        if (task == 0 and d_ar < d_br) or (task == 1 and d_ar > d_br):
            tgt_i, dist_i = 0, 1
        else:
            tgt_i, dist_i = 1, 0
        # Shuffle slot presentation order of the 2 identical bowls so index NEVER leaks identity!
        perm = rng.permutation(2)
        bowls = pts[:2][perm]
        tgt_slot = int(np.where(perm == tgt_i)[0][0])
        dist_slot = 1 - tgt_slot
        return dict(
            objs=np.stack([bowls[0], bowls[1], pts[2], pts[3]]),  # [bowl0, bowl1, ramekin, plate]
            tgt_slot=tgt_slot,
            dist_slot=dist_slot,
            task=task,
        )

    def _expert_chunk(eef: np.ndarray, held: bool, p_tgt: np.ndarray, p_plc: np.ndarray) -> np.ndarray:
        """Smooth kinematic pick-and-place expert producing 8-step [dx, dy, dz, grip] chunks."""
        chunk = np.zeros((8, 4), dtype=np.float32)
        cur = eef.copy()
        cur_held = held
        step_m = 0.025
        for k in range(8):
            if not cur_held:
                # Approach above target, descend, grasp
                xy_err = np.linalg.norm(cur[:2] - p_tgt[:2])
                goal = p_tgt + np.array([0.0, 0.0, 0.10 if xy_err > 0.03 else 0.01])
                delta = goal - cur
                dist = np.linalg.norm(delta)
                move = delta * min(1.0, step_m / (dist + 1e-8))
                cur = cur + move
                close = np.linalg.norm(cur - (p_tgt + np.array([0.0, 0.0, 0.01]))) < 0.025
                if close:
                    cur_held = True
                chunk[k, :3] = move / step_m
                chunk[k, 3] = 1.0 if cur_held else -1.0
            else:
                # Lift, move over plate, descend, release
                xy_err = np.linalg.norm(cur[:2] - p_plc[:2])
                goal = p_plc + np.array([0.0, 0.0, 0.12 if xy_err > 0.03 else 0.02])
                delta = goal - cur
                dist = np.linalg.norm(delta)
                move = delta * min(1.0, step_m / (dist + 1e-8))
                cur = cur + move
                at_place = np.linalg.norm(cur - (p_plc + np.array([0.0, 0.0, 0.02]))) < 0.025
                if at_place:
                    cur_held = False
                chunk[k, :3] = move / step_m
                chunk[k, 3] = 1.0 if cur_held else -1.0
        return chunk

    def _project_obs(objs_w: np.ndarray, T_ba: np.ndarray, noisy: bool = True) -> np.ndarray:
        """Return 4 camera-frame visual slot observations [4, 7]: [u_norm, v_norm, z_cam, p_cam(3), type_id].
        CRITICAL: bowl0 and bowl1 have IDENTICAL type_id=0 (identical visual appearance!)."""
        T_ab = np.linalg.inv(T_ba)
        obs = np.zeros((4, 8), dtype=np.float32)
        type_onehots = [[1, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]]  # bowl, bowl (IDENTICAL!), ramekin, plate
        for i in range(4):
            pc = T_ab[:3, :3] @ objs_w[i] + T_ab[:3, 3]
            if noisy:
                pc = pc + rng.normal(0.0, 0.008, size=3)  # ~1.4 cm 3D lift noise (matches DA3-Nested 1.52cm!)
            u = (K[0, 0] * pc[0] / max(pc[2], 0.1) + K[0, 2]) / 256.0
            v = (K[1, 1] * pc[1] / max(pc[2], 0.1) + K[1, 2]) / 256.0
            obs[i, 0] = u
            obs[i, 1] = v
            obs[i, 2:5] = pc
            obs[i, 5:8] = type_onehots[i]
        return obs

    # Generate 120 training scenes -> ~4,800 transitions (each with ord + 1 train-band shifted cam <= 16 deg)
    tr_data = []
    for _ in range(120):
        sc = _sample_scene()
        objs = sc["objs"]
        p_tgt, p_plc = objs[sc["tgt_slot"]], objs[3]
        eef = np.array([-0.20, 0.0, 1.15]) + rng.normal(0.0, 0.02, size=3)
        held = False
        T_c1 = _orbit_cam(rng.uniform(-16, 16), rng.uniform(-8, 8), rng.uniform(-0.10, 0.10, size=3))
        for step_i in range(42):
            ch = _expert_chunk(eef, held, p_tgt, p_plc)
            tr_data.append(
                dict(
                    obs_ord=_project_obs(objs, T_ord, noisy=True),
                    obs_c1=_project_obs(objs, T_c1, noisy=True),
                    T_ord=T_ord.astype(np.float32),
                    T_c1=T_c1.astype(np.float32),
                    eef=eef.astype(np.float32),
                    held=float(held),
                    task=sc["task"],
                    chunk=ch,
                    p_tgt=(p_plc if held else p_tgt).astype(np.float32),
                    p_ref=(objs[2] if not held else p_tgt).astype(np.float32),
                )
            )
            # Step kinematic env by 1 step
            eef = eef + ch[0, :3] * 0.025
            if not held and ch[0, 3] > 0 and np.linalg.norm(eef - (p_tgt + [0, 0, 0.01])) < 0.03:
                held = True
            elif held and ch[0, 3] < 0 and np.linalg.norm(eef - (p_plc + [0, 0, 0.02])) < 0.04:
                break

    # Equal-budget small policies for Protocol C (identical ~90K params!)
    class _SimV0(nn.Module):
        def __init__(self):
            super().__init__()
            # Takes camera-frame slot obs [4*8=32] + T_ba [12] + eef [3] + held [1] + task [2] = 50 -> [8, 4]
            self.net = nn.Sequential(
                nn.Linear(50, 192), nn.SiLU(),
                nn.Linear(192, 192), nn.SiLU(),
                nn.Linear(192, 192), nn.SiLU(),
                nn.Linear(192, 32),
            )

        def forward(self, obs, T_ba, eef, held, task_oh):
            bsz = obs.shape[0]
            ext = torch.cat([T_ba[:, :3, :3].reshape(bsz, 9), T_ba[:, :3, 3]], dim=-1)
            x = torch.cat([obs.reshape(bsz, -1), ext, eef, held, task_oh], dim=-1)
            return self.net(x).view(bsz, 8, 4), None, None

    class _SimV1(nn.Module):
        def __init__(self):
            super().__init__()
            # Lifts slots to robot-base via SE(3), resolves identical distractors in 3D base frame,
            # predicts p_target^base & p_ref^base, computes r_target = p_target^base - p_eef^base!
            self.slot_enc = nn.Sequential(nn.Linear(10, 96), nn.SiLU(), nn.Linear(96, 96))
            self.rel_attn = nn.MultiheadAttention(96, 4, batch_first=True)
            self.slot_norm = nn.LayerNorm(96)
            self.role_head = nn.Linear(96, 2)  # [target_logit, ref_logit]
            self.canon_dec = nn.Sequential(
                nn.Linear(14, 160), nn.SiLU(),
                nn.Linear(160, 160), nn.SiLU(),
                nn.Linear(160, 32),
            )

        def forward(self, obs, T_ba, eef, held, task_oh):
            bsz = obs.shape[0]
            # Transform camera-frame 3D slot centers -> canonical robot-base frame via SE(3)!
            p_cam = obs[:, :, 2:5]  # [B, 4, 3]
            p_base = cam_to_base_points(p_cam, T_ba)  # [B, 4, 3]
            # Per-slot features: robot-base relative to gripper + type + task + held (ZERO camera-frame coords!)
            r_slot = p_base - eef.unsqueeze(1)  # [B, 4, 3]
            s_in = torch.cat(
                [
                    r_slot,
                    obs[:, :, 5:8],
                    task_oh.unsqueeze(1).expand(-1, 4, -1),
                    held.unsqueeze(1).expand(-1, 4, -1),
                    p_base[:, :, 2:3],
                ],
                dim=-1,
            )  # [B, 4, 10]
            h = self.slot_enc(s_in)
            ha, _ = self.rel_attn(h, h, h)
            h = self.slot_norm(h + ha)
            w = F.softmax(self.role_head(h), dim=1)  # [B, 4, 2]
            p_tgt = torch.bmm(w[:, :, 0:1].transpose(1, 2), p_base).squeeze(1)  # [B, 3]
            p_ref = torch.bmm(w[:, :, 1:2].transpose(1, 2), p_base).squeeze(1)  # [B, 3]

            r_tgt = p_tgt - eef
            d_tgt = r_tgt.norm(dim=-1, keepdim=True)
            u_tgt = r_tgt / (d_tgt + 1e-4)
            r_ref = p_tgt - p_ref
            c_in = torch.cat([r_tgt, d_tgt, u_tgt, r_ref, held, eef[:, 2:3], task_oh], dim=-1)  # [B, 14]
            act = self.canon_dec(c_in).view(bsz, 8, 4)
            return act, p_tgt, p_ref

    # Stack training tensors
    obs_ord_t = torch.tensor(np.stack([d["obs_ord"] for d in tr_data]), device=device)
    obs_c1_t = torch.tensor(np.stack([d["obs_c1"] for d in tr_data]), device=device)
    T_ord_t = torch.tensor(np.stack([d["T_ord"] for d in tr_data]), device=device)
    T_c1_t = torch.tensor(np.stack([d["T_c1"] for d in tr_data]), device=device)
    eef_t = torch.tensor(np.stack([d["eef"] for d in tr_data]), device=device)
    held_t = torch.tensor(np.array([[d["held"]] for d in tr_data], dtype=np.float32), device=device)
    task_oh_t = F.one_hot(torch.tensor([d["task"] for d in tr_data], device=device), 2).float()
    chunk_t = torch.tensor(np.stack([d["chunk"] for d in tr_data]), device=device)
    ptgt_t = torch.tensor(np.stack([d["p_tgt"] for d in tr_data]), device=device)
    pref_t = torch.tensor(np.stack([d["p_ref"] for d in tr_data]), device=device)

    models_c = {"V0_oft_camaug": _SimV0().to(device), "V1_canonical_contact": _SimV1().to(device)}
    c_params = {k: count_trainable_params(m) for k, m in models_c.items()}
    print(f"[Protocol C params] {c_params}", flush=True)

    for name, m in models_c.items():
        opt = torch.optim.AdamW(m.parameters(), lr=1e-3, weight_decay=1e-4)
        n_tr = len(tr_data)
        for step in range(1500):
            idx = torch.randint(0, n_tr, (64,), device=device)
            a1, pt1, pr1 = m(obs_ord_t[idx], T_ord_t[idx], eef_t[idx], held_t[idx], task_oh_t[idx])
            a2, pt2, pr2 = m(obs_c1_t[idx], T_c1_t[idx], eef_t[idx], held_t[idx], task_oh_t[idx])
            loss = 0.5 * (F.smooth_l1_loss(a1, chunk_t[idx]) + F.smooth_l1_loss(a2, chunk_t[idx]))
            if name == "V1_canonical_contact":
                loss = (
                    loss
                    + 0.35 * F.l1_loss(a1, a2)
                    + 0.5 * (F.smooth_l1_loss(pt1, ptgt_t[idx]) + F.smooth_l1_loss(pt2, ptgt_t[idx]))
                    + 0.25 * (F.smooth_l1_loss(pr1, pref_t[idx]) + F.smooth_l1_loss(pr2, pref_t[idx]))
                )
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()

    # Closed-loop rollout on 100 unseen identical-distractor scenes x {ordinary, unseen +Cam (22-32 deg, 18-24 cm)}!
    test_scenes = []
    for _ in range(100):
        sc = _sample_scene()
        yaw_s = float(rng.choice([-1.0, 1.0]) * rng.uniform(22.0, 32.0))
        pitch_s = float(rng.choice([-1.0, 1.0]) * rng.uniform(12.0, 18.0))
        u = rng.normal(size=3); u /= np.linalg.norm(u) + 1e-8
        T_ood = _orbit_cam(yaw_s, pitch_s, u * rng.uniform(0.18, 0.24))
        test_scenes.append((sc, T_ood))

    out_c = {"n_unseen_scenes": 100, "params": c_params, "arms": {}}
    for name, m in models_c.items():
        m.eval()
        arm_res = {}
        pair_diffs = []
        for mode in ("ord", "unseen_+Cam"):
            succ, wrong_bowl, total = 0, 0, 0
            for sc, T_ood in test_scenes:
                T_cam = T_ord if mode == "ord" else T_ood
                objs = sc["objs"].copy()
                p_tgt_init = objs[sc["tgt_slot"]].copy()
                p_dist_init = objs[sc["dist_slot"]].copy()
                p_plc = objs[3].copy()
                eef = np.array([-0.20, 0.0, 1.15])
                held_slot = -1  # -1=none, 0/1=which bowl
                T_t = torch.tensor(T_cam, dtype=torch.float32, device=device).unsqueeze(0)
                T_o_t = torch.tensor(T_ord, dtype=torch.float32, device=device).unsqueeze(0)
                toh = F.one_hot(torch.tensor([sc["task"]], device=device), 2).float()
                ep_succ = False
                ep_wrong = False

                with torch.no_grad():
                    for _chunk_i in range(8):  # up to 64 steps (8 chunks of 8)
                        cur_objs = objs.copy()
                        if held_slot >= 0:
                            cur_objs[held_slot] = eef.copy()
                        obs_c = torch.tensor(_project_obs(cur_objs, T_cam, noisy=True), device=device).unsqueeze(0)
                        eef_in = torch.tensor(eef, dtype=torch.float32, device=device).unsqueeze(0)
                        held_in = torch.tensor([[1.0 if held_slot >= 0 else 0.0]], device=device)
                        ch_pred, _, _ = m(obs_c, T_t, eef_in, held_in, toh)
                        if mode == "unseen_+Cam":
                            obs_o = torch.tensor(_project_obs(cur_objs, T_ord, noisy=False), device=device).unsqueeze(0)
                            obs_c_clean = torch.tensor(_project_obs(cur_objs, T_cam, noisy=False), device=device).unsqueeze(0)
                            ch_o, _, _ = m(obs_o, T_o_t, eef_in, held_in, toh)
                            ch_cc, _, _ = m(obs_c_clean, T_t, eef_in, held_in, toh)
                            pair_diffs.append(float((ch_o - ch_cc).abs().mean().item()))

                        ch_np = ch_pred[0].cpu().numpy()
                        for k in range(8):
                            eef = eef + np.clip(ch_np[k, :3], -1.5, 1.5) * 0.025
                            grip = ch_np[k, 3]
                            if held_slot < 0 and grip > 0.2:
                                if np.linalg.norm(eef - p_tgt_init) < 0.055:
                                    held_slot = sc["tgt_slot"]
                                elif np.linalg.norm(eef - p_dist_init) < 0.055:
                                    held_slot = sc["dist_slot"]
                                    ep_wrong = True
                            elif held_slot >= 0 and grip < -0.2:
                                if held_slot == sc["tgt_slot"] and np.linalg.norm(eef[:2] - p_plc[:2]) < 0.06 and eef[2] < 0.98:
                                    ep_succ = True
                                held_slot = -1
                            if ep_succ:
                                break
                        if ep_succ:
                            break
                succ += int(ep_succ)
                wrong_bowl += int(ep_wrong)
                total += 1
            arm_res[mode] = {
                "sr_pct": round(100.0 * succ / total, 1),
                "wrong_distractor_pct": round(100.0 * wrong_bowl / total, 1),
            }
        arm_res["pair_discrepancy_l1"] = round(float(np.mean(pair_diffs)), 5)
        out_c["arms"][name] = arm_res
        print(
            f"[Protocol C {name:22s}] ord_SR={arm_res['ord']['sr_pct']:5.1f}% "
            f"(wrong_bowl={arm_res['ord']['wrong_distractor_pct']:4.1f}%) | "
            f"+Cam_SR={arm_res['unseen_+Cam']['sr_pct']:5.1f}% "
            f"(wrong_bowl={arm_res['unseen_+Cam']['wrong_distractor_pct']:4.1f}%) | "
            f"pair_L1={arm_res['pair_discrepancy_l1']:.5f}",
            flush=True,
        )
    return out_c


# ---------------------------------------------------------------------------
# Batch-1 Head Latency & VRAM Overhead Benchmark on GPU 5
# ---------------------------------------------------------------------------


@torch.no_grad()
def benchmark_head_latency(ds: CachedLiberoDataset, device: torch.device) -> Dict:
    idx = torch.tensor([int(ds.test_idx[0])], device=device)
    b = ds.get_batch(idx, "cam1")
    out = {}
    for name, cls in (("V0_oft_standard", QwenOFTBaselinePolicy), ("V1_canonical_contact", CanonicalContactVLA)):
        m = cls(PolicyConfig(use_known_extrinsics=False)).to(device).eval()
        for _ in range(30):
            _ = m(b)
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
        times = []
        for _ in range(200):
            t0 = time.perf_counter()
            _ = m(b)
            torch.cuda.synchronize()
            times.append((time.perf_counter() - t0) * 1000.0)
        arr = np.array(times)
        out[name] = {
            "p50_ms": round(float(np.percentile(arr, 50)), 3),
            "p95_ms": round(float(np.percentile(arr, 95)), 3),
            "peak_vram_mib": round(torch.cuda.max_memory_allocated() / 1024**2, 1),
            "params": count_trainable_params(m),
        }
    return out


# ---------------------------------------------------------------------------
# Main Orchestration & Strict KILL Bar Adjudication
# ---------------------------------------------------------------------------


def compute_kill_bar(cand: Dict, base: Dict) -> Dict:
    """Apply Codex's exact KILL bar (`bs4_spatial_v2_v1_codex.md:467`):
      - pair_drop >= 20%
      - cam_drop >= 10%
      - ord_worsen <= 5%
    """
    pair_drop = 100.0 * (base["pair_l1"] - cand["pair_l1"]) / max(base["pair_l1"], 1e-8)
    cam_drop = 100.0 * (base["cam_l1"] - cand["cam_l1"]) / max(base["cam_l1"], 1e-8)
    ord_delta = 100.0 * (cand["ord_l1"] - base["ord_l1"]) / max(base["ord_l1"], 1e-8)  # positive = worse
    pass_pair = pair_drop >= 20.0
    pass_cam = cam_drop >= 10.0
    pass_ord = ord_delta <= 5.0
    return {
        "pair_drop_pct": round(pair_drop, 2),
        "cam_drop_pct": round(cam_drop, 2),
        "ord_delta_pct": round(ord_delta, 2),
        "pass_pair_ge20": pass_pair,
        "pass_cam_ge10": pass_cam,
        "pass_ord_le5": pass_ord,
        "verdict": "PROMOTE" if (pass_pair and pass_cam and pass_ord) else "KILL",
    }


def main():
    t_all = time.perf_counter()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    device = torch.device("cuda")
    ds = CachedLiberoDataset(CACHE_DIR, device)

    all_results: Dict = {"meta": ds.meta, "protocols": {}}

    for proto in ("A", "B"):
        print(f"\n==================== PROTOCOL {proto} ====================", flush=True)
        proto_res = {}
        arms = [
            # (name, model_type, view_mode, use_known_extrinsics, blind_visual)
            ("V0_blind_text_proprio", "v0", "ord_only", False, True),
            ("V0_oft_standard", "v0", "ord_only", False, False),
            ("V0_oft_camaug", "v0", "camaug", False, False),
            ("V0_oft_camaug_cons", "v0", "paired_cons", False, False),
            ("V1_canonical_contact", "v1", "paired_cons", False, False),
            ("V0_oft_camaug_calib", "v0", "paired_cons", True, False),
            ("V1_canonical_calib", "v1", "paired_cons", True, False),
        ]
        for name, mtype, vmode, known, blind in arms:
            _, res = train_and_eval_arm(
                arm_name=name,
                ds=ds,
                device=device,
                protocol=proto,
                model_type=mtype,
                view_mode=vmode,
                use_known_extrinsics=known,
                blind_visual=blind,
                steps=1600,
                batch_size=32,
                lr=3e-4,
                seed=17,
            )
            proto_res[name] = res

        proto_res["kill_bar_v1_vs_v0_standard"] = compute_kill_bar(
            proto_res["V1_canonical_contact"], proto_res["V0_oft_standard"]
        )
        proto_res["kill_bar_v1_vs_v0_camaug"] = compute_kill_bar(
            proto_res["V1_canonical_contact"], proto_res["V0_oft_camaug"]
        )
        proto_res["kill_bar_v1_vs_v0_camaug_cons"] = compute_kill_bar(
            proto_res["V1_canonical_contact"], proto_res["V0_oft_camaug_cons"]
        )
        proto_res["kill_bar_v1calib_vs_v0calib"] = compute_kill_bar(
            proto_res["V1_canonical_calib"], proto_res["V0_oft_camaug_calib"]
        )
        print(f"--- Protocol {proto} KILL BAR SUMMARY ---", flush=True)
        for k in (
            "kill_bar_v1_vs_v0_standard",
            "kill_bar_v1_vs_v0_camaug",
            "kill_bar_v1_vs_v0_camaug_cons",
            "kill_bar_v1calib_vs_v0calib",
        ):
            print(f"  {k}: {json.dumps(proto_res[k])}", flush=True)
        all_results["protocols"][proto] = proto_res

    print("\n==================== PROTOCOL C (CLOSED-LOOP IDENTICAL DISTRACTOR) ====================", flush=True)
    all_results["protocols"]["C"] = run_protocol_c_closed_loop(device, seed=17)

    print("\n==================== HEAD LATENCY & VRAM BENCHMARK ====================", flush=True)
    all_results["latency"] = benchmark_head_latency(ds, device)
    print(json.dumps(all_results["latency"], indent=2), flush=True)

    all_results["total_elapsed_s"] = round(time.perf_counter() - t_all, 2)
    out_json = OUT_DIR / "ab_results.json"
    out_json.write_text(json.dumps(all_results, indent=2))
    print(f"\n[DONE] Saved full results -> {out_json} (elapsed {all_results['total_elapsed_s']}s)", flush=True)


if __name__ == "__main__":
    main()
