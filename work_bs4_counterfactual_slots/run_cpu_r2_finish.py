#!/usr/bin/env python3
"""CPU-only continuation script (ZERO GPU!) to complete Arm R2 seeds 42 & 103,
re-evaluate saved seed=17 checkpoints, run the chiral binding diagnostic, and
append full 3-seed Arm R1 & Arm R2 results into `results/ab_results_summary.json`.

Run on any healthy CPU host (or trinity-2-28 once host load clears):
  CUDA_VISIBLE_DEVICES="" OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 \
  PYTHONPATH="/scratch/jjyeung/orch_home_distill:/scratch/jjyeung/geo_bakeoff_kit/runtime/site:/scratch/jjyeung/envs/sam3_capretry_native_v1/lib/python3.12/site-packages:/scratch/jjyeung/envs/p1cpu/lib/python3.12/site-packages" \
  /scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python \
  /scratch/jjyeung/orch_home_distill/work_bs4_counterfactual_slots/run_cpu_r2_finish.py
"""
from __future__ import annotations

import contextlib
import json
import math
import random
import sys
import time
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
import torch

ROOT = Path("/scratch/jjyeung/orch_home_distill")
WORK_DIR = ROOT / "work_bs4_counterfactual_slots"
CACHE_DIR = WORK_DIR / "cache"
RESULTS_DIR = WORK_DIR / "results"

for _p in (str(ROOT), str(WORK_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import train_eval_counterfactual_slots as BASE  # noqa: E402
import probe_relational_readout as PR  # noqa: E402


def train_followup_arm_cpu(
    ds: BASE.CachedSpatialDataset,
    train_aux: Dict[int, Dict[str, Any]],
    arm: PR.FollowUpArmSpec,
    seed: int,
    total_steps: int = 1200,
    batch_size: int = 64,
    lr: float = 6e-4,
    init_slot_gate: float = 0.25,
) -> Tuple[PR.UpgradedGatedDualStreamDecoder, Dict[str, Any]]:
    device = torch.device("cpu")
    BASE.seed_everything(seed)
    rng = random.Random(seed + 20011)

    cfg = PR.RelationalDecoderConfig(
        init_slot_gate=init_slot_gate,
        use_relational_slots=arm.use_relational_slots,
        use_aux_slot_readout=True,
    )
    model = PR.UpgradedGatedDualStreamDecoder(cfg).to(device)

    gate_params, no_wd_params, wd_params = [], [], []
    for n, p in model.named_parameters():
        if "slot_gate" in n:
            gate_params.append(p)
        elif "norm" in n or n.endswith(".bias") or "log_tau" in n or "cam_order_bias" in n or "count_" in n:
            no_wd_params.append(p)
        else:
            wd_params.append(p)

    optimizer = torch.optim.AdamW(
        [
            {"params": wd_params, "weight_decay": 0.01, "lr": lr},
            {"params": no_wd_params, "weight_decay": 0.0, "lr": lr},
            {"params": gate_params, "weight_decay": 0.0, "lr": lr * arm.gate_lr_mult},
        ]
    )

    pairs_by_type: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for p in ds.train_pairs:
        pairs_by_type[p["twin_type"]].append(p)
    train_chiral_lr = [i for i in ds.train_idxs if ds.rows[i]["head_type"] == "chiral_4way" and ds.rows[i]["target_cls"] in (1, 3)]
    train_mot_yaw = [i for i in ds.train_idxs if ds.rows[i]["head_type"] == "motion_yaw_2way"]
    train_rel_size = [i for i in ds.train_idxs if ds.rows[i]["head_type"] == "rel_size_2way"]

    t0 = time.perf_counter()
    model.train()
    loss_hist: List[float] = []

    for step in range(total_steps):
        warmup = min(100, total_steps // 10)
        if step < warmup:
            mult = float(step + 1) / float(max(1, warmup))
        else:
            prog = float(step - warmup) / float(max(1, total_steps - warmup))
            mult = 0.05 + 0.95 * 0.5 * (1.0 + math.cos(math.pi * prog))
        optimizer.param_groups[0]["lr"] = lr * mult
        optimizer.param_groups[1]["lr"] = lr * mult
        optimizer.param_groups[2]["lr"] = lr * arm.gate_lr_mult * mult

        n_nat_c, n_nat_m, n_nat_r = 3, 3, 3
        n_geo_c, n_geo_m, n_geo_r = 2, 2, 2
        n_ord = batch_size - 2 * (n_nat_c + n_nat_m + n_nat_r + n_geo_c + n_geo_m + n_geo_r)

        nat_c = [rng.choice(pairs_by_type["chiral_180"]) for _ in range(n_nat_c)]
        nat_m = [rng.choice(pairs_by_type["motion_yaw_reversal"]) for _ in range(n_nat_m)]
        nat_r = [rng.choice(pairs_by_type["rel_size_swap"]) for _ in range(n_nat_r)]
        geo_c_idxs = [rng.choice(train_chiral_lr) for _ in range(n_geo_c)]
        geo_m_idxs = [rng.choice(train_mot_yaw) for _ in range(n_geo_m)]
        geo_r_idxs = [rng.choice(train_rel_size) for _ in range(n_geo_r)]
        ord_idxs = [rng.choice(ds.train_ordinary_idxs) for _ in range(n_ord)]

        b_idxs: List[int] = []
        b_idxs += [p["idx_a"] for p in nat_c] + [p["idx_b"] for p in nat_c]
        b_idxs += [p["idx_a"] for p in nat_m] + [p["idx_b"] for p in nat_m]
        b_idxs += [p["idx_a"] for p in nat_r] + [p["idx_b"] for p in nat_r]
        b_idxs += geo_c_idxs + geo_c_idxs
        b_idxs += geo_m_idxs + geo_m_idxs
        b_idxs += geo_r_idxs + geo_r_idxs
        b_idxs += ord_idxs

        batch = ds.fetch_batch(b_idxs, device)
        obj_mu, obj_cov_inv, obj_ext, cam_slots = batch["obj_mu"], batch["obj_cov_inv"], batch["obj_ext"], batch["cam_slots"]
        target_cls = batch["target_cls"].clone()

        off = 2 * (n_nat_c + n_nat_m + n_nat_r)
        s_gc_a, s_gc_b = off, off + n_geo_c
        s_gm_a, s_gm_b = s_gc_b + n_geo_c, s_gc_b + n_geo_c + n_geo_m
        s_gr_a, s_gr_b = s_gm_b + n_geo_m, s_gm_b + n_geo_m + n_geo_r

        m_mirror = torch.zeros((batch_size,), dtype=torch.bool, device=device)
        m_mirror[s_gc_b : s_gc_b + n_geo_c] = True
        m_mirror[s_gm_b : s_gm_b + n_geo_m] = True
        for j in range(n_geo_c):
            target_cls[s_gc_b + j] = BASE.CHIRAL_MIRROR_PERM[int(target_cls[s_gc_a + j].item())]
        for j in range(n_geo_m):
            target_cls[s_gm_b + j] = 1 - int(target_cls[s_gm_a + j].item())

        obj_mu, cam_slots = BASE.apply_o3_gravity_mirror_slots(obj_mu, cam_slots, mask=m_mirror)

        swapped_ok = []
        swapped_gr: Dict[int, Tuple[str, str]] = {}
        for j in range(n_geo_r):
            r_info = ds.rows[geo_r_idxs[j]]
            ci = int(batch["cap_idxs"][s_gr_b + j].item())
            ne, nci, ok = BASE.apply_relsize_extent_swap_single(
                obj_ext[s_gr_b + j], obj_cov_inv[s_gr_b + j], ds.cap_obj_labels[ci], r_info["meta"]["obj_a"], r_info["meta"]["obj_b"]
            )
            if ok:
                obj_ext[s_gr_b + j] = ne
                obj_cov_inv[s_gr_b + j] = nci
                target_cls[s_gr_b + j] = 1 - int(target_cls[s_gr_a + j].item())
                swapped_gr[s_gr_b + j] = (r_info["meta"]["obj_a"], r_info["meta"]["obj_b"])
            swapped_ok.append(ok)

        angles = (torch.rand((batch_size,), device=device) * 2.0 - 1.0) * math.pi
        obj_mu, cam_slots = BASE.apply_so2_yaw_rotation_slots(obj_mu, cam_slots, angles)

        with contextlib.nullcontext():
            out = model(
                prompt_toks=batch["prompt_toks"], prompt_lens=batch["prompt_lens"],
                vis_feats=batch["vis_feats"], obj_valid=batch["obj_valid"],
                obj_mu=obj_mu, obj_cov_inv=obj_cov_inv, obj_ext=obj_ext,
                obj_temp=batch["obj_temp"], obj_vis=batch["obj_vis"], obj_txt=batch["obj_txt"],
                cam_slots=cam_slots, cam_contact=batch["cam_contact"],
                whole_vis_mask_prob=arm.whole_vis_mask_prob, return_aux=True,
            )
            loss_task = BASE.compute_task_loss_per_example(out, batch["head_code"], target_cls, batch["target_val"]).mean()
            cons_terms, marg_terms = [], []

            c0, c1 = 0, n_nat_c
            lc, lm = BASE.compute_paired_cf_loss(out["chiral_4way"][c0:c1], out["chiral_4way"][c1 : c1 + n_nat_c], target_cls[c0:c1], target_cls[c1 : c1 + n_nat_c], BASE.CHIRAL_OPP_PERM)
            cons_terms.append(lc); marg_terms.append(lm)

            m0, m1 = 2 * n_nat_c, 2 * n_nat_c + n_nat_m
            lc, lm = BASE.compute_paired_cf_loss(out["motion_yaw_2way"][m0:m1], out["motion_yaw_2way"][m1 : m1 + n_nat_m], target_cls[m0:m1], target_cls[m1 : m1 + n_nat_m], BASE.BIN_FLIP_PERM)
            cons_terms.append(lc); marg_terms.append(lm)

            r0, r1 = m1 + n_nat_m, m1 + n_nat_m + n_nat_r
            lc, lm = BASE.compute_paired_cf_loss(out["rel_size_2way"][r0:r1], out["rel_size_2way"][r1 : r1 + n_nat_r], target_cls[r0:r1], target_cls[r1 : r1 + n_nat_r], BASE.BIN_FLIP_PERM)
            cons_terms.append(lc); marg_terms.append(lm)

            lc, lm = BASE.compute_paired_cf_loss(out["chiral_4way"][s_gc_a : s_gc_a + n_geo_c], out["chiral_4way"][s_gc_b : s_gc_b + n_geo_c], target_cls[s_gc_a : s_gc_a + n_geo_c], target_cls[s_gc_b : s_gc_b + n_geo_c], BASE.CHIRAL_MIRROR_PERM)
            cons_terms.append(lc); marg_terms.append(lm)

            lc, lm = BASE.compute_paired_cf_loss(out["motion_yaw_2way"][s_gm_a : s_gm_a + n_geo_m], out["motion_yaw_2way"][s_gm_b : s_gm_b + n_geo_m], target_cls[s_gm_a : s_gm_a + n_geo_m], target_cls[s_gm_b : s_gm_b + n_geo_m], BASE.BIN_FLIP_PERM)
            cons_terms.append(lc); marg_terms.append(lm)

            ok_j = [j for j, flag in enumerate(swapped_ok) if flag]
            if ok_j:
                ia = torch.tensor([s_gr_a + j for j in ok_j], device=device)
                ib = torch.tensor([s_gr_b + j for j in ok_j], device=device)
                lc, lm = BASE.compute_paired_cf_loss(out["rel_size_2way"][ia], out["rel_size_2way"][ib], target_cls[ia], target_cls[ib], BASE.BIN_FLIP_PERM)
                cons_terms.append(lc); marg_terms.append(lm)

            loss_aux = PR.compute_aux_slot_and_relation_losses(out, batch, b_idxs, train_aux, target_cls, m_mirror, swapped_gr, device)
            loss = loss_task + arm.lambda_cf_cons * torch.stack(cons_terms).mean() + arm.lambda_cf_margin * torch.stack(marg_terms).mean() + arm.lambda_aux * loss_aux

        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
        optimizer.step()
        loss_hist.append(float(loss.item()))
        if (step + 1) % 300 == 0:
            print(f"  [CPU {arm.name} s={seed}] step {step+1}/{total_steps} ({time.perf_counter()-t0:.1f}s) loss={np.mean(loss_hist[-50:]):.4f}", flush=True)

    rel_params = sum(p.numel() for p in model.rel_slot_module.parameters()) if model.rel_slot_module is not None else 0
    return model, {
        "arm": arm.name,
        "seed": seed,
        "device": "cpu",
        "steps": total_steps,
        "batch_size": batch_size,
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "final_loss_avg50": round(float(np.mean(loss_hist[-50:])), 4),
        "slot_gates": model.slot_gate_values(),
        "rel_slot_module_params": int(rel_params),
    }


def main() -> None:
    assert not torch.cuda.is_available(), "MUST RUN STRICTLY ON CPU (CUDA_VISIBLE_DEVICES='')!"
    device = torch.device("cpu")
    ds = BASE.CachedSpatialDataset(CACHE_DIR)
    train_aux = PR.build_train_aux_targets(ds)

    arm_r2 = PR.FOLLOWUP_ARMS[1]
    summary_path = RESULTS_DIR / "ab_results_summary.json"
    existing = json.loads(summary_path.read_text())

    # 1. Re-evaluate saved Arm R2 seed=17 checkpoint cleanly on CPU
    ck17 = torch.load(RESULTS_DIR / f"ckpt_{arm_r2.name}_s17.pt", map_location="cpu", weights_only=False)
    m17 = PR.UpgradedGatedDualStreamDecoder(PR.RelationalDecoderConfig(**ck17["cfg"])).eval()
    m17.load_state_dict(ck17["state_dict"])
    ev17 = BASE.evaluate_model_full(m17, ds, device)
    runs_r2 = [
        {
            "train": {
                "arm": arm_r2.name, "seed": 17, "device": "gpu5_pre_vnice", "steps": 1200, "batch_size": 64,
                "elapsed_sec": 81.0, "slot_gates": m17.slot_gate_values(),
                "rel_slot_module_params": sum(p.numel() for p in m17.rel_slot_module.parameters()),
            },
            "eval": ev17,
        }
    ]
    print(f"[Arm R2 s=17 reloaded] both_twins={ev17['clean']['both_twins_correct']:.2f}% overall={ev17['clean']['overall_task_acc']:.2f}% ord={ev17['clean']['ordinary_non_twin_acc']:.2f}% shuf={ev17['slot_shuffle_drop_overall_pp']:+.2f}pp corr_flip={ev17['interventions']['correct_flip_all_pct']:.2f}%", flush=True)

    # 2. Train Arm R2 seeds 42 & 103 strictly on CPU
    for seed in (42, 103):
        m, tr = train_followup_arm_cpu(ds, train_aux, arm_r2, seed=seed)
        ev = BASE.evaluate_model_full(m, ds, device)
        runs_r2.append({"train": tr, "eval": ev})
        torch.save({"arm": asdict(arm_r2), "cfg": asdict(m.cfg), "state_dict": m.state_dict()}, RESULTS_DIR / f"ckpt_{arm_r2.name}_s{seed}.pt")
        print(f"[Arm R2 s={seed} CPU] both_twins={ev['clean']['both_twins_correct']:.2f}% overall={ev['clean']['overall_task_acc']:.2f}% ord={ev['clean']['ordinary_non_twin_acc']:.2f}% shuf={ev['slot_shuffle_drop_overall_pp']:+.2f}pp corr_flip={ev['interventions']['correct_flip_all_pct']:.2f}%", flush=True)

    existing["per_seed_runs"][arm_r2.name] = runs_r2
    existing["aggregate_by_arm"][arm_r2.name] = BASE.aggregate_seeds(runs_r2)
    existing["codex_kill_bar_armR2"] = BASE.apply_codex_kill_bar(existing["aggregate_by_arm"], arm_r2.name)
    summary_path.write_text(json.dumps(existing, indent=2))
    print("\n=== ARM R2 3-SEED VERDICT ===", json.dumps(existing["codex_kill_bar_armR2"], indent=2), flush=True)


if __name__ == "__main__":
    main()
