#!/usr/bin/env python3
"""Fast CPU-only diagnostic on saved `Arm R2 seed=17` checkpoint:
1. Measures exact `alpha_1/2/3` role-binding Top-1 accuracy on `train` vs unseen `dev_twins`!
2. Measures `s_face` (`toward` vs `away`) accuracy, `beta_a/beta_b` camera-binding accuracy,
   raw `cos_lk` cosine match Top-1 accuracy, and direct `atan2(sin_chiral, cos_chiral)` accuracy!
3. Benchmarks 10 training steps of `Arm R2` on CPU (`OMP_NUM_THREADS=4`) so we know exact wall clock.
"""
import math, sys, time, json
from pathlib import Path
import numpy as np
import torch
import torch.nn.functional as F

ROOT = Path("/scratch/jjyeung/orch_home_distill")
WORK = ROOT / "work_bs4_counterfactual_slots"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(WORK))

import train_eval_counterfactual_slots as BASE
import probe_relational_readout as PR

assert not torch.cuda.is_available(), "MUST RUN STRICTLY ON CPU (CUDA_VISIBLE_DEVICES='')!"
device = torch.device("cpu")
ds = BASE.CachedSpatialDataset(WORK / "cache")

# 1. Load saved Arm R2 seed=17 checkpoint and evaluate full metrics + internal role diagnostics
ckpt_r2 = WORK / "results" / "ckpt_ArmR2_SE3RelationalSlots_WholeVisMask25_AuxSlotReadout_s17.pt"
ck = torch.load(ckpt_r2, map_location="cpu", weights_only=False)
model = PR.UpgradedGatedDualStreamDecoder(PR.RelationalDecoderConfig(**ck["cfg"])).eval()
model.load_state_dict(ck["state_dict"])

def diag_split(name, idxs):
    ch_idxs = [i for i in idxs if ds.rows[i]["head_type"] == "chiral_4way"]
    my_idxs = [i for i in idxs if ds.rows[i]["head_type"] == "motion_yaw_2way"]
    rs_idxs = [i for i in idxs if ds.rows[i]["head_type"] == "rel_size_2way"]

    # Chiral diagnostic
    r_hit = [0, 0, 0]; r_tot = [0, 0, 0]
    cos_raw_hit = [0, 0, 0]
    sface_ok = 0; sface_tot = 0
    rel_ang_ok = 0; head_ok = 0; rel_found = 0
    alpha_ent = []

    with torch.no_grad():
        batch = ds.fetch_batch(ch_idxs, device)
        out = model(
            prompt_toks=batch["prompt_toks"], prompt_lens=batch["prompt_lens"],
            vis_feats=batch["vis_feats"], obj_valid=batch["obj_valid"],
            obj_mu=batch["obj_mu"], obj_cov_inv=batch["obj_cov_inv"],
            obj_ext=batch["obj_ext"], obj_temp=batch["obj_temp"],
            obj_vis=batch["obj_vis"], obj_txt=batch["obj_txt"],
            cam_slots=batch["cam_slots"], cam_contact=batch["cam_contact"],
            return_aux=True,
        )
        ro = out["rel_out"]
        alpha = ro["alpha"]  # [N, 3, K]
        s_face = ro["s_face"]
        cos_c = ro["cos_chiral"]
        sin_c = ro["sin_chiral"]
        pred_cls = out["chiral_4way"].argmax(dim=-1)

        # Also check raw max_l cos_lk matching per slot
        p_norm = F.normalize(batch["prompt_toks"].float(), dim=-1, eps=1e-6)
        s_norm = F.normalize(batch["obj_txt"].float(), dim=-1, eps=1e-6)
        cos_lk = torch.einsum("bld,bkd->blk", p_norm, s_norm)  # [N, L, K]

        for j, i in enumerate(ch_idxs):
            r = ds.rows[i]
            ci = int(ds.row_cap_idx[i].item())
            lbls = ds.cap_obj_labels[ci]
            m = r["meta"]
            gt_face = 1.0 if m["facing"] == "toward" else -1.0
            sface_ok += int((float(s_face[j]) >= 0) == (gt_face >= 0))
            sface_tot += 1
            head_ok += int(int(pred_cls[j]) == int(r["target_cls"]))
            ent = float(-(alpha[j] * torch.log(alpha[j].clamp(min=1e-8))).sum(dim=-1).mean())
            alpha_ent.append(ent)

            role_names = (m["anchor"], m["ref"], m["target"])
            all_present = True
            for ri, rn in enumerate(role_names):
                hits = [k for k, lb in enumerate(lbls) if lb == rn]
                if hits:
                    r_tot[ri] += 1
                    pred_k = int(alpha[j, ri].argmax().item())
                    r_hit[ri] += int(pred_k in hits)
                    # Check if ANY token in prompt has argmax_k in hits
                    plen = int(batch["prompt_lens"][j].item())
                    valid_k = batch["obj_valid"][j]
                    c_sub = cos_lk[j, :plen].masked_fill(~valid_k.unsqueeze(0), -1e4)
                    top_per_tok = c_sub.argmax(dim=-1).tolist()
                    cos_raw_hit[ri] += int(any(tk in hits for tk in top_per_tok))
                else:
                    all_present = False
            if all_present:
                rel_found += 1
                cc, sc = float(cos_c[j]), float(sin_c[j])
                if abs(cc) >= abs(sc):
                    p_ang = 0 if cc >= 0 else 2
                else:
                    p_ang = 1 if sc >= 0 else 3
                rel_ang_ok += int(p_ang == int(r["target_cls"]))

        # Motion yaw beta binding check
        bm = ds.fetch_batch(my_idxs, device)
        om = model(
            prompt_toks=bm["prompt_toks"], prompt_lens=bm["prompt_lens"],
            vis_feats=bm["vis_feats"], obj_valid=bm["obj_valid"],
            obj_mu=bm["obj_mu"], obj_cov_inv=bm["obj_cov_inv"],
            obj_ext=bm["obj_ext"], obj_temp=bm["obj_temp"],
            obj_vis=bm["obj_vis"], obj_txt=bm["obj_txt"],
            cam_slots=bm["cam_slots"], cam_contact=bm["cam_contact"],
            return_aux=True,
        )
        beta = om["rel_out"]["beta"]
        ba_ok = 0; bb_ok = 0
        for j, i in enumerate(my_idxs):
            m = ds.rows[i]["meta"]
            fa = max(0, min(31, int(m["fa"]) - 1))
            fb = max(0, min(31, int(m["fb"]) - 1))
            ba_ok += int(int(beta[j, 0].argmax()) == fa)
            bb_ok += int(int(beta[j, 1].argmax()) == fb)

        # Rel-size binding check
        br = ds.fetch_batch(rs_idxs, device)
        or_ = model(
            prompt_toks=br["prompt_toks"], prompt_lens=br["prompt_lens"],
            vis_feats=br["vis_feats"], obj_valid=br["obj_valid"],
            obj_mu=br["obj_mu"], obj_cov_inv=br["obj_cov_inv"],
            obj_ext=br["obj_ext"], obj_temp=br["obj_temp"],
            obj_vis=br["obj_vis"], obj_txt=br["obj_txt"],
            cam_slots=br["cam_slots"], cam_contact=br["cam_contact"],
            return_aux=True,
        )
        ar = or_["rel_out"]["alpha"]
        rs_hit = [0, 0]; rs_tot = [0, 0]
        for j, i in enumerate(rs_idxs):
            ci = int(ds.row_cap_idx[i].item())
            lbls = ds.cap_obj_labels[ci]
            m = ds.rows[i]["meta"]
            for ri, rn in enumerate((m["obj_a"], m["obj_b"])):
                hits = [k for k, lb in enumerate(lbls) if lb == rn]
                if hits:
                    rs_tot[ri] += 1
                    rs_hit[ri] += int(int(ar[j, ri].argmax()) in hits)

    print(f"\n=== {name} DIAGNOSTIC (Arm R2 seed=17) ===")
    print(f"  Chiral s_face acc       : {100*sface_ok/max(1,sface_tot):.1f}% ({sface_ok}/{sface_tot})")
    print(f"  Chiral alpha Top-1 acc  : anchor={100*r_hit[0]/max(1,r_tot[0]):.1f}% ({r_hit[0]}/{r_tot[0]}), ref={100*r_hit[1]/max(1,r_tot[1]):.1f}% ({r_hit[1]}/{r_tot[1]}), target={100*r_hit[2]/max(1,r_tot[2]):.1f}% ({r_hit[2]}/{r_tot[2]})")
    print(f"  Chiral raw cos_lk recall: anchor={100*cos_raw_hit[0]/max(1,r_tot[0]):.1f}%, ref={100*cos_raw_hit[1]/max(1,r_tot[1]):.1f}%, target={100*cos_raw_hit[2]/max(1,r_tot[2]):.1f}%")
    print(f"  Chiral alpha mean ent   : {np.mean(alpha_ent):.3f} | direct rel_angle acc (all3 found)={100*rel_ang_ok/max(1,rel_found):.1f}% | head acc={100*head_ok/max(1,len(ch_idxs)):.1f}%")
    print(f"  Chiral tau_sem learned  : {[round(float(x), 2) for x in torch.exp(model.rel_slot_module.log_tau_sem).tolist()]}")
    print(f"  Motion beta Top-1 acc   : beta_a={100*ba_ok/max(1,len(my_idxs)):.1f}%, beta_b={100*bb_ok/max(1,len(my_idxs)):.1f}%")
    print(f"  RelSize alpha Top-1 acc : obj_a={100*rs_hit[0]/max(1,rs_tot[0]):.1f}%, obj_b={100*rs_hit[1]/max(1,rs_tot[1]):.1f}%")

diag_split("TRAIN (sub)", ds.train_idxs[::5])
diag_split("DEV_TWINS (unseen)", ds.dev_idxs)

# 2. Quick 5-step CPU timing benchmark for Arm R2 (bs=64)
model.train()
opt = torch.optim.AdamW(model.parameters(), lr=6e-4)
b_idxs = ds.train_idxs[:64]
t0 = time.perf_counter()
for _ in range(5):
    b = ds.fetch_batch(b_idxs, device)
    o = model(
        prompt_toks=b["prompt_toks"], prompt_lens=b["prompt_lens"],
        vis_feats=b["vis_feats"], obj_valid=b["obj_valid"],
        obj_mu=b["obj_mu"], obj_cov_inv=b["obj_cov_inv"],
        obj_ext=b["obj_ext"], obj_temp=b["obj_temp"],
        obj_vis=b["obj_vis"], obj_txt=b["obj_txt"],
        cam_slots=b["cam_slots"], cam_contact=b["cam_contact"],
        whole_vis_mask_prob=0.25, return_aux=True,
    )
    loss = BASE.compute_task_loss_per_example(o, b["head_code"], b["target_cls"], b["target_val"]).mean()
    opt.zero_grad(); loss.backward(); opt.step()
dt = (time.perf_counter() - t0) / 5.0
print(f"\n[CPU BENCHMARK] Arm R2 bs=64 step time = {dt*1000:.1f} ms/step -> 1200 steps = {dt*1200/60:.2f} min", flush=True)
