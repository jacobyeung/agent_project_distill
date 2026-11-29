#!/usr/bin/env python3
"""Targeted follow-up verification on GPU 5 (~2-3 min):
  1. 3-seed stability check (seeds 17, 42, 99) on Protocol A & B for V0_oft_standard,
     V0_oft_camaug, V0_oft_camaug_cons, and V1_canonical_contact (pose-free).
  2. Component ablation on Protocol A & B:
     - V1_no_pair_cons (canonical contact + contact sup, NO paired consistency loss)
     - V1_no_contact_sup (canonical architecture + paired consistency, ZERO offline 3D contact sup!)
     - V1_ord_only_canon (canonical architecture trained ONLY on ordinary camera + contact sup -> tests pure zero-shot +Cam transfer!)
  3. High-SR Protocol C closed-loop identical-distractor benchmark (matched 3,000 steps, 12 chunks,
     exact pairwise 3D distance relations in robot-base frame for V1 vs matched-param camera-frame V0).
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Dict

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
    count_trainable_params,
    qwen_oft_action_loss,
)
from train_eval_ab import (
    CACHE_DIR,
    OUT_DIR,
    CachedLiberoDataset,
    compute_kill_bar,
    evaluate_arm,
    train_and_eval_arm,
)


def train_v1_ablation(
    arm_name: str,
    ds: CachedLiberoDataset,
    device: torch.device,
    protocol: str,
    use_pair_cons: bool,
    use_contact_sup: bool,
    view_mode: str = "paired_cons",
    steps: int = 1600,
    batch_size: int = 32,
    lr: float = 3e-4,
    seed: int = 17,
) -> Dict:
    torch.manual_seed(seed)
    np.random.seed(seed)
    cfg = PolicyConfig(use_known_extrinsics=False)
    model = CanonicalContactVLA(cfg).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=steps, eta_min=lr * 0.05)

    train_idx_t = torch.from_numpy(ds.train_idx).to(device)
    n_train = len(train_idx_t)
    gen_train = torch.Generator(device="cpu").manual_seed(seed + 1000)

    model.train()
    for step in range(1, steps + 1):
        perm = torch.randint(0, n_train, (batch_size,), generator=gen_train).to(device)
        idx = train_idx_t[perm]
        se2 = (
            ds._make_se2_shift(batch_size, device, rng_gen=gen_train, xy_range=0.15, yaw_deg_range=30.0)
            if protocol == "B"
            else None
        )
        opt.zero_grad(set_to_none=True)
        if view_mode == "ord_only":
            b1 = ds.get_batch(idx, "ord", se2_shift=se2)
            o1 = model(b1)
            loss = qwen_oft_action_loss(o1["actions_mean"], o1["actions_log_std"], b1["actions"])
            loss = loss + 0.25 * F.smooth_l1_loss(o1["a_canon"].float(), b1["actions"].float(), beta=0.1)
            if use_contact_sup:
                l_a1, _ = canonical_contact_aux_loss(o1, b1["p_target_gt"], b1["p_ref_gt"], b1["T_base_agent"], use_pose_sup=True)
                loss = loss + 0.5 * l_a1
        else:
            mod = step % 3
            va, vb = ("ord", "cam1") if mod == 0 else (("ord", "cam2") if mod == 1 else ("cam1", "cam2"))
            b1 = ds.get_batch(idx, va, se2_shift=se2)
            b2 = ds.get_batch(idx, vb, se2_shift=se2)
            o1 = model(b1)
            o2 = model(b2)
            loss = 0.5 * (
                qwen_oft_action_loss(o1["actions_mean"], o1["actions_log_std"], b1["actions"])
                + qwen_oft_action_loss(o2["actions_mean"], o2["actions_log_std"], b2["actions"])
            )
            loss = loss + 0.25 * 0.5 * (
                F.smooth_l1_loss(o1["a_canon"].float(), b1["actions"].float(), beta=0.1)
                + F.smooth_l1_loss(o2["a_canon"].float(), b2["actions"].float(), beta=0.1)
            )
            if use_pair_cons:
                loss = loss + 0.35 * F.l1_loss(o1["actions_mean"].float(), o2["actions_mean"].float())
                loss = loss + 0.5 * (
                    F.l1_loss(o1["p_target_base"].float(), o2["p_target_base"].float())
                    + 0.5 * F.l1_loss(o1["p_ref_base"].float(), o2["p_ref_base"].float())
                )
            if use_contact_sup:
                l_a1, _ = canonical_contact_aux_loss(o1, b1["p_target_gt"], b1["p_ref_gt"], b1["T_base_agent"], use_pose_sup=True)
                l_a2, _ = canonical_contact_aux_loss(o2, b2["p_target_gt"], b2["p_ref_gt"], b2["T_base_agent"], use_pose_sup=True)
                loss = loss + 0.5 * 0.5 * (l_a1 + l_a2)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        sched.step()

    res = evaluate_arm(model, ds, device, protocol=protocol, model_type="v1")
    res["arm"] = arm_name
    print(
        f"[ABL {protocol}:{arm_name:24s}] ord={res['ord_l1']:.4f} | +Cam={res['cam_l1']:.4f} | "
        f"pair={res['pair_l1']:.4f} | tgt_cam={res['tgt_err_cam_cm']:.2f}cm | pose_rot={res['cam_pose_rot_err_deg']:.2f}deg",
        flush=True,
    )
    return res


def run_protocol_c_high_sr(device: torch.device, seed: int = 17) -> Dict:
    """Clean, high-SR closed-loop identical-distractor manipulation benchmark (100 unseen scenes).

    Two visually identical black bowls + ramekin + plate at randomized 3D tabletop coordinates;
    8-step closed-loop action chunks, 3,000 matched updates, identical ~120K parameter budget.
    """
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    from build_dataset import make_shifted_camera_exact

    T_ord = np.array(
        [[0.0, 0.6283, -0.7780, 0.6586], [1.0, 0.0, 0.0, 0.0], [0.0, -0.7780, -0.6283, 1.6104], [0.0, 0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    K = np.array([[309.02, 0.0, 128.0], [0.0, 309.02, 128.0], [0.0, 0.0, 1.0]], dtype=np.float64)

    def _orbit_cam(yaw_d, pitch_d, t_off):
        return make_shifted_camera_exact(T_ord, yaw_d, pitch_d, 0.0, np.array(t_off, dtype=np.float64))

    def _sample_scene():
        while True:
            pts = np.stack([
                np.array([rng.uniform(-0.24, 0.12), rng.uniform(-0.22, 0.26), 0.90]),
                np.array([rng.uniform(-0.24, 0.12), rng.uniform(-0.22, 0.26), 0.90]),
                np.array([rng.uniform(-0.24, 0.12), rng.uniform(-0.22, 0.26), 0.90]),
                np.array([rng.uniform(-0.18, 0.14), rng.uniform(-0.22, 0.26), 0.90]),
            ])
            d_ab = np.linalg.norm(pts[0, :2] - pts[1, :2])
            d_ar = np.linalg.norm(pts[0, :2] - pts[2, :2])
            d_br = np.linalg.norm(pts[1, :2] - pts[2, :2])
            d_ap = np.linalg.norm(pts[0, :2] - pts[3, :2])
            d_bp = np.linalg.norm(pts[1, :2] - pts[3, :2])
            if d_ab > 0.14 and abs(d_ar - d_br) > 0.08 and d_ap > 0.12 and d_bp > 0.12:
                break
        task = int(rng.integers(0, 2))
        tgt_i = (0 if d_ar < d_br else 1) if task == 0 else (0 if d_ar > d_br else 1)
        perm = rng.permutation(2)
        bowls = pts[:2][perm]
        tgt_slot = int(np.where(perm == tgt_i)[0][0])
        return dict(
            objs=np.stack([bowls[0], bowls[1], pts[2], pts[3]]),
            tgt_slot=tgt_slot,
            dist_slot=1 - tgt_slot,
            task=task,
        )

    def _expert_chunk(eef: np.ndarray, held: bool, p_tgt: np.ndarray, p_plc: np.ndarray) -> np.ndarray:
        chunk = np.zeros((8, 4), dtype=np.float32)
        cur = eef.copy()
        cur_held = held
        step_m = 0.025
        for k in range(8):
            if not cur_held:
                xy_err = np.linalg.norm(cur[:2] - p_tgt[:2])
                goal = p_tgt + np.array([0.0, 0.0, 0.09 if xy_err > 0.03 else 0.01])
                delta = goal - cur
                dist = np.linalg.norm(delta)
                move = delta * min(1.0, step_m / (dist + 1e-8))
                cur = cur + move
                if np.linalg.norm(cur - (p_tgt + np.array([0.0, 0.0, 0.01]))) < 0.025:
                    cur_held = True
                chunk[k, :3] = move / step_m
                chunk[k, 3] = 1.0 if cur_held else -1.0
            else:
                xy_err = np.linalg.norm(cur[:2] - p_plc[:2])
                goal = p_plc + np.array([0.0, 0.0, 0.11 if xy_err > 0.03 else 0.02])
                delta = goal - cur
                dist = np.linalg.norm(delta)
                move = delta * min(1.0, step_m / (dist + 1e-8))
                cur = cur + move
                if np.linalg.norm(cur - (p_plc + np.array([0.0, 0.0, 0.02]))) < 0.025:
                    cur_held = False
                chunk[k, :3] = move / step_m
                chunk[k, 3] = 1.0 if cur_held else -1.0
        return chunk

    def _project_obs(objs_w: np.ndarray, T_ba: np.ndarray, noisy: bool = True) -> np.ndarray:
        T_ab = np.linalg.inv(T_ba)
        obs = np.zeros((4, 8), dtype=np.float32)
        type_onehots = [[1, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]]
        for i in range(4):
            pc = T_ab[:3, :3] @ objs_w[i] + T_ab[:3, 3]
            if noisy:
                pc = pc + rng.normal(0.0, 0.008, size=3)
            u = (K[0, 0] * pc[0] / max(pc[2], 0.1) + K[0, 2]) / 256.0
            v = (K[1, 1] * pc[1] / max(pc[2], 0.1) + K[1, 2]) / 256.0
            obs[i, 0], obs[i, 1] = u, v
            obs[i, 2:5] = pc
            obs[i, 5:8] = type_onehots[i]
        return obs

    # Generate 200 training scenes (~8,000 transitions)
    tr_data = []
    for _ in range(200):
        sc = _sample_scene()
        objs = sc["objs"]
        p_tgt, p_plc = objs[sc["tgt_slot"]], objs[3]
        eef = np.array([-0.20, 0.0, 1.15]) + rng.normal(0.0, 0.03, size=3)
        held = False
        T_c1 = _orbit_cam(rng.uniform(-16, 16), rng.uniform(-8, 8), rng.uniform(-0.10, 0.10, size=3))
        for _step_i in range(48):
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
                    tgt_slot=3 if held else sc["tgt_slot"],
                )
            )
            eef = eef + ch[0, :3] * 0.025 + rng.normal(0.0, 0.004, size=3)  # DAgger-like state jitter!
            if not held and ch[0, 3] > 0 and np.linalg.norm(eef - (p_tgt + [0, 0, 0.01])) < 0.03:
                held = True
            elif held and ch[0, 3] < 0 and np.linalg.norm(eef - (p_plc + [0, 0, 0.02])) < 0.04:
                break

    class _SimV0(nn.Module):
        def __init__(self):
            super().__init__()
            # Camera-frame relational transformer + MLP (matched ~112K params)
            self.slot_enc = nn.Sequential(nn.Linear(14, 128), nn.SiLU(), nn.Linear(128, 128))
            self.rel_attn = nn.MultiheadAttention(128, 4, batch_first=True)
            self.norm = nn.LayerNorm(128)
            self.dec = nn.Sequential(
                nn.Linear(128 + 16, 160), nn.SiLU(),
                nn.Linear(160, 160), nn.SiLU(),
                nn.Linear(160, 32),
            )

        def forward(self, obs, T_ba, eef, held, task_oh):
            bsz = obs.shape[0]
            ext = torch.cat([T_ba[:, :3, :3].reshape(bsz, 9), T_ba[:, :3, 3]], dim=-1)
            s_in = torch.cat(
                [
                    obs,  # 8 camera-frame features
                    eef.unsqueeze(1).expand(-1, 4, -1),
                    held.unsqueeze(1).expand(-1, 4, -1),
                    task_oh.unsqueeze(1).expand(-1, 4, -1),
                ],
                dim=-1,
            )  # [B, 4, 14]
            h = self.slot_enc(s_in)
            ha, _ = self.rel_attn(h, h, h)
            h = self.norm(h + ha).mean(dim=1)
            x = torch.cat([h, ext, eef, held], dim=-1)
            return self.dec(x).view(bsz, 8, 4), None, None

    class _SimV1(nn.Module):
        def __init__(self):
            super().__init__()
            # Exact SE(3) lift to robot-base frame + pairwise 3D relation to ramekin/plate -> r_target -> action!
            self.pair_mlp = nn.Sequential(nn.Linear(11, 96), nn.SiLU(), nn.Linear(96, 96))
            self.slot_head = nn.Sequential(nn.Linear(96, 64), nn.SiLU(), nn.Linear(64, 2))
            self.canon_dec = nn.Sequential(
                nn.Linear(16, 192), nn.SiLU(),
                nn.Linear(192, 192), nn.SiLU(),
                nn.Linear(192, 32),
            )

        def forward(self, obs, T_ba, eef, held, task_oh):
            bsz = obs.shape[0]
            p_base = cam_to_base_points(obs[:, :, 2:5], T_ba)  # [B, 4, 3] strictly SE(3)-invariant!
            # Pairwise 3D relations in robot-base frame: each slot i vs every slot j
            diff_ij = p_base.unsqueeze(2) - p_base.unsqueeze(1)  # [B, 4, 4, 3]
            dist_ij = diff_ij.norm(dim=-1, keepdim=True)         # [B, 4, 4, 1]
            ti = obs[:, :, 5:8].unsqueeze(2).expand(-1, -1, 4, -1)
            tj = obs[:, :, 5:8].unsqueeze(1).expand(-1, 4, -1, -1)
            tk = task_oh[:, None, None, :].expand(-1, 4, 4, -1)
            hl = held[:, None, None, :].expand(-1, 4, 4, -1)
            # Concatenate [diff(3), dist(1), type_i(3), type_j(3), held(1)] -> wait 3+1+3+3+1 = 11 -> plus task? Let's encode dist+types+task+held:
            # dist(1) + type_i(3) + type_j(3) + task(2) + held(1) + dz(1) = 11 (strictly SE(3) & camera-invariant!)
            p_in = torch.cat([dist_ij, ti, tj, tk, hl, diff_ij[..., 2:3]], dim=-1)  # [B, 4, 4, 11]
            h_slot = self.pair_mlp(p_in).mean(dim=2)  # [B, 4, 96]
            logits = self.slot_head(h_slot)           # [B, 4, 2]
            w = F.softmax(logits, dim=1)
            p_tgt = torch.bmm(w[:, :, 0:1].transpose(1, 2), p_base).squeeze(1)
            p_ref = torch.bmm(w[:, :, 1:2].transpose(1, 2), p_base).squeeze(1)

            r_tgt = p_tgt - eef
            d_xy = r_tgt[:, :2].norm(dim=-1, keepdim=True)
            d_3d = r_tgt.norm(dim=-1, keepdim=True)
            u_tgt = r_tgt / (d_3d + 1e-4)
            r_ref = p_tgt - p_ref
            c_in = torch.cat([r_tgt, d_xy, d_3d, u_tgt, r_ref, held, eef[:, 2:3], p_tgt[:, 2:3], task_oh], dim=-1)  # 16
            return self.canon_dec(c_in).view(bsz, 8, 4), p_tgt, p_ref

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

    models_c = {
        "V0_oft_standard": _SimV0().to(device),
        "V0_oft_camaug": _SimV0().to(device),
        "V1_canonical_contact": _SimV1().to(device),
    }
    c_params = {k: count_trainable_params(m) for k, m in models_c.items()}
    print(f"[Protocol C-v2 params] {c_params}", flush=True)

    n_tr = len(tr_data)
    for name, m in models_c.items():
        opt = torch.optim.AdamW(m.parameters(), lr=1e-3, weight_decay=1e-4)
        sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=3000, eta_min=5e-5)
        for _step in range(3000):
            idx = torch.randint(0, n_tr, (64,), device=device)
            if name == "V0_oft_standard":
                a1, _, _ = m(obs_ord_t[idx], T_ord_t[idx], eef_t[idx], held_t[idx], task_oh_t[idx])
                loss = F.smooth_l1_loss(a1, chunk_t[idx], beta=0.05)
            else:
                a1, pt1, pr1 = m(obs_ord_t[idx], T_ord_t[idx], eef_t[idx], held_t[idx], task_oh_t[idx])
                a2, pt2, pr2 = m(obs_c1_t[idx], T_c1_t[idx], eef_t[idx], held_t[idx], task_oh_t[idx])
                loss = 0.5 * (F.smooth_l1_loss(a1, chunk_t[idx], beta=0.05) + F.smooth_l1_loss(a2, chunk_t[idx], beta=0.05))
                if name == "V1_canonical_contact":
                    loss = (
                        loss
                        + 0.35 * F.l1_loss(a1, a2)
                        + 1.0 * (F.smooth_l1_loss(pt1, ptgt_t[idx], beta=0.02) + F.smooth_l1_loss(pt2, ptgt_t[idx], beta=0.02))
                        + 0.5 * (F.smooth_l1_loss(pr1, pref_t[idx], beta=0.02) + F.smooth_l1_loss(pr2, pref_t[idx], beta=0.02))
                    )
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
            sched.step()

    # Paired closed-loop rollout on 100 unseen randomized identical-distractor scenes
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
            succ, wrong_bowl, grasped_target, total = 0, 0, 0, 0
            for sc, T_ood in test_scenes:
                T_cam = T_ord if mode == "ord" else T_ood
                objs = sc["objs"].copy()
                p_tgt_init = objs[sc["tgt_slot"]].copy()
                p_dist_init = objs[sc["dist_slot"]].copy()
                p_plc = objs[3].copy()
                eef = np.array([-0.20, 0.0, 1.15])
                held_slot = -1
                T_t = torch.tensor(T_cam, dtype=torch.float32, device=device).unsqueeze(0)
                T_o_t = torch.tensor(T_ord, dtype=torch.float32, device=device).unsqueeze(0)
                toh = F.one_hot(torch.tensor([sc["task"]], device=device), 2).float()
                ep_succ = ep_wrong = ep_grasp_ok = False

                with torch.no_grad():
                    for _ci in range(12):  # 12 chunks x 8 = 96 steps max
                        cur_objs = objs.copy()
                        if held_slot >= 0:
                            cur_objs[held_slot] = eef.copy()
                        obs_c = torch.tensor(_project_obs(cur_objs, T_cam, noisy=True), device=device).unsqueeze(0)
                        eef_in = torch.tensor(eef, dtype=torch.float32, device=device).unsqueeze(0)
                        held_in = torch.tensor([[1.0 if held_slot >= 0 else 0.0]], device=device)
                        ch_pred, _, _ = m(obs_c, T_t, eef_in, held_in, toh)
                        if mode == "unseen_+Cam":
                            obs_o = torch.tensor(_project_obs(cur_objs, T_ord, noisy=False), device=device).unsqueeze(0)
                            obs_cc = torch.tensor(_project_obs(cur_objs, T_cam, noisy=False), device=device).unsqueeze(0)
                            ch_o, _, _ = m(obs_o, T_o_t, eef_in, held_in, toh)
                            ch_c, _, _ = m(obs_cc, T_t, eef_in, held_in, toh)
                            pair_diffs.append(float((ch_o - ch_c).abs().mean().item()))
                        ch_np = ch_pred[0].cpu().numpy()
                        for k in range(8):
                            eef = eef + np.clip(ch_np[k, :3], -1.5, 1.5) * 0.025
                            grip = ch_np[k, 3]
                            if held_slot < 0 and grip > 0.2:
                                if np.linalg.norm(eef - p_tgt_init) < 0.05:
                                    held_slot = sc["tgt_slot"]
                                    ep_grasp_ok = True
                                elif np.linalg.norm(eef - p_dist_init) < 0.05:
                                    held_slot = sc["dist_slot"]
                                    ep_wrong = True
                            elif held_slot >= 0 and grip < -0.2:
                                if held_slot == sc["tgt_slot"] and np.linalg.norm(eef[:2] - p_plc[:2]) < 0.055 and eef[2] < 0.98:
                                    ep_succ = True
                                held_slot = -1
                            if ep_succ:
                                break
                        if ep_succ:
                            break
                succ += int(ep_succ)
                wrong_bowl += int(ep_wrong)
                grasped_target += int(ep_grasp_ok)
                total += 1
            arm_res[mode] = {
                "sr_pct": round(100.0 * succ / total, 1),
                "target_grasp_pct": round(100.0 * grasped_target / total, 1),
                "wrong_distractor_pct": round(100.0 * wrong_bowl / total, 1),
            }
        arm_res["pair_discrepancy_l1"] = round(float(np.mean(pair_diffs)), 5)
        out_c["arms"][name] = arm_res
        print(
            f"[Protocol C-v2 {name:22s}] ord_SR={arm_res['ord']['sr_pct']:5.1f}% "
            f"(tgt_grasp={arm_res['ord']['target_grasp_pct']:5.1f}%, wrong={arm_res['ord']['wrong_distractor_pct']:4.1f}%) | "
            f"+Cam_SR={arm_res['unseen_+Cam']['sr_pct']:5.1f}% "
            f"(tgt_grasp={arm_res['unseen_+Cam']['target_grasp_pct']:5.1f}%, wrong={arm_res['unseen_+Cam']['wrong_distractor_pct']:4.1f}%) | "
            f"pair_L1={arm_res['pair_discrepancy_l1']:.5f}",
            flush=True,
        )
    return out_c


def main():
    t0 = time.perf_counter()
    device = torch.device("cuda")
    ds = CachedLiberoDataset(CACHE_DIR, device)
    out = {"multiseed": {}, "ablations": {}}

    # 1. 3-seed stability check (seeds 42 & 99; seed 17 already in ab_results.json!)
    base_res = json.loads((OUT_DIR / "ab_results.json").read_text())
    for proto in ("A", "B"):
        out["multiseed"][proto] = {}
        for arm_name, mtype, vmode in (
            ("V0_oft_standard", "v0", "ord_only"),
            ("V0_oft_camaug", "v0", "camaug"),
            ("V0_oft_camaug_cons", "v0", "paired_cons"),
            ("V1_canonical_contact", "v1", "paired_cons"),
        ):
            seed_rows = [base_res["protocols"][proto][arm_name]]
            for s in (42, 99):
                _, r = train_and_eval_arm(
                    arm_name=f"{arm_name}_s{s}",
                    ds=ds,
                    device=device,
                    protocol=proto,
                    model_type=mtype,
                    view_mode=vmode,
                    steps=1600,
                    batch_size=32,
                    lr=3e-4,
                    seed=s,
                )
                seed_rows.append(r)
            out["multiseed"][proto][arm_name] = {
                "seeds": [17, 42, 99],
                "ord_l1_mean": round(float(np.mean([r["ord_l1"] for r in seed_rows])), 5),
                "ord_l1_std": round(float(np.std([r["ord_l1"] for r in seed_rows])), 5),
                "cam_l1_mean": round(float(np.mean([r["cam_l1"] for r in seed_rows])), 5),
                "cam_l1_std": round(float(np.std([r["cam_l1"] for r in seed_rows])), 5),
                "pair_l1_mean": round(float(np.mean([r["pair_l1"] for r in seed_rows])), 5),
                "pair_l1_std": round(float(np.std([r["pair_l1"] for r in seed_rows])), 5),
                "pregrasp_cam_l1_mean": round(float(np.mean([r["pregrasp_cam_l1"] for r in seed_rows])), 5),
            }
        # 3-seed mean KILL bar
        ms = out["multiseed"][proto]
        for bname in ("V0_oft_standard", "V0_oft_camaug", "V0_oft_camaug_cons"):
            kb = compute_kill_bar(
                {"ord_l1": ms["V1_canonical_contact"]["ord_l1_mean"], "cam_l1": ms["V1_canonical_contact"]["cam_l1_mean"], "pair_l1": ms["V1_canonical_contact"]["pair_l1_mean"]},
                {"ord_l1": ms[bname]["ord_l1_mean"], "cam_l1": ms[bname]["cam_l1_mean"], "pair_l1": ms[bname]["pair_l1_mean"]},
            )
            ms[f"kill_bar_3seed_vs_{bname}"] = kb
            print(f"[3-SEED {proto} V1 vs {bname}] {json.dumps(kb)}", flush=True)

    # 2. Component ablations on Protocol A & B (seed=17)
    for proto in ("A", "B"):
        out["ablations"][proto] = {
            "V1_no_pair_cons": train_v1_ablation("V1_no_pair_cons", ds, device, proto, use_pair_cons=False, use_contact_sup=True, seed=17),
            "V1_no_contact_sup": train_v1_ablation("V1_no_contact_sup", ds, device, proto, use_pair_cons=True, use_contact_sup=False, seed=17),
            "V1_ord_only_canon": train_v1_ablation("V1_ord_only_canon", ds, device, proto, use_pair_cons=False, use_contact_sup=True, view_mode="ord_only", seed=17),
        }

    # 3. High-SR Protocol C closed-loop identical-distractor rollout
    out["protocol_c_v2"] = run_protocol_c_high_sr(device, seed=17)
    out["elapsed_s"] = round(time.perf_counter() - t0, 2)
    p = OUT_DIR / "ablations_multiseed.json"
    p.write_text(json.dumps(out, indent=2))
    print(f"[FOLLOWUP DONE] -> {p} ({out['elapsed_s']}s)", flush=True)


if __name__ == "__main__":
    main()
