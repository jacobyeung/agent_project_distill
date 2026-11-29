#!/usr/bin/env python3
"""Targeted Diagnostic Ablation (Arm B2: `Foveal_BaseViT_Plus_GlobalContext`):
Tests BOTH confounders exposed by the Arm A vs Arm B error decomposition:
  1. Removes `ab_640` full-frame LoRA mismatch from crops (uses pure base `m544` `Qwen3_5VisionModel` on crops).
  2. Preserves Stage-1 full-room global context by fusing Arm A's global-context RoI features (`40x40` full-room ViT)
     WITH Arm B's fresh `384x384` foveal RGB shared-ViT crop features (`0.5 * s1_roi + 0.5 * foveal_vit`).

Runs 1,200 steps on GPU 4 with identical seed, hyperparameters, counterfactuals, and `thresh_calib` frozen `tau`.
"""
from __future__ import annotations

import json
import math
import random
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
import torch

ROOT = Path("/scratch/jjyeung/orch_home_distill")
QMG_DIR = ROOT / "work_qwen_micro_grounder"
QWEN_DIR = ROOT / "work_vla_where_cache" / "m544_full_weights"
OUT_DIR = ROOT / "work_bs4_foveal_qmg"
for p in (str(ROOT), str(QMG_DIR), str(OUT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from train_eval import set_seed  # noqa: E402
from semantic_splits import HardSemanticCounterfactualSampler  # noqa: E402
from foveal_model import (  # noqa: E402
    FovealCropRefinerHead,
    FovealHeadConfig,
    SharedQwenVisionEncoder,
    compute_foveal_loss,
)
from train_eval_ab import (  # noqa: E402
    build_stage2_batch,
    extract_arm_crop_features,
    load_stage1_ab640,
    pad_text_batch,
    precompute_stage1_outputs,
    preload_native_rgb,
    print_eval_summary,
    summarize_records,
)
from model import box_iou_and_giou  # noqa: E402
from train_eval import project_mask28_to_canvas  # noqa: E402


def extract_fused_features(
    batch, ds, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger, device
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
    a_x26, a_x17, a_m, _ = extract_arm_crop_features(
        "arm_a_roi", batch, ds, native_imgs, native_shapes, None, s1_last2, s1_merger, device
    )
    b_x26, b_x17, b_m, b_rgb = extract_arm_crop_features(
        "arm_b_foveal", batch, ds, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger, device
    )
    # Context-preserving residual fusion (global room context + local high-res foveal shared ViT)
    return 0.5 * (a_x26 + b_x26), 0.5 * (a_x17 + b_x17), 0.5 * (a_m + b_m), b_rgb


@torch.no_grad()
def eval_b2(head, ds, s1_cache, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger, sem_map, split_name, device, tau=None, score_key=None, compute_masks=True):
    head.eval()
    indices = ds.splits[split_name]
    records = []
    for start in range(0, len(indices), 16):
        sub = indices[start : start + 16]
        batch = build_stage2_batch(ds, s1_cache, sub, device, is_train=False)
        c_x26, c_x17, c_m, c_rgb = extract_fused_features(
            batch, ds, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger, device
        )
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            out = head(
                c_x26, c_x17, c_m, c_rgb, batch["s1_hm_prior"], batch["crop_boxes"],
                batch["s1_peak_logits"], batch["s1_pres_logits"], batch["text_l0"], batch["text_mask"],
                text_tokens_aux=batch["text_l8"],
            )
        s1_l = batch["s1_pres_logits"].float().cpu()
        cp_l = out["crop_pres_logit_bk"].float().cpu()
        cm_l = cp_l.max(dim=1).values
        fin_l = out["final_pres_logit"].float().cpu()
        sel_l = out["crop_select_logits"].float().cpu()
        g_boxes = out["global_crop_boxes_xyxy"].float().cpu()
        m28_c = torch.sigmoid(out["top1_per_crop_m28"].float()).cpu()

        for bi, ridx in enumerate(sub):
            r = ds.rows[ridx]
            sem_b = sem_map[r["query_text"]]["bucket"] if r["query_text"] in sem_map else (
                "seen_exact" if r["query_text"] in ds.fit_queries else "unseen_semantic_family"
            )
            rec = {
                "row_idx": ridx,
                "is_present": int(r["is_present"]),
                "area_bucket": r["area_bucket"],
                "sem_bucket": sem_b,
                "p_final": float(torch.sigmoid(fin_l[bi]).item()),
                "p_crop_max": float(torch.sigmoid(cm_l[bi]).item()),
                "p_s1": float(torch.sigmoid(s1_l[bi]).item()),
                "p_blend_25": float(torch.sigmoid(0.75 * s1_l[bi] + 0.25 * cm_l[bi]).item()),
                "p_blend_50": float(torch.sigmoid(0.50 * s1_l[bi] + 0.50 * cm_l[bi]).item()),
                "p_blend_75": float(torch.sigmoid(0.25 * s1_l[bi] + 0.75 * cm_l[bi]).item()),
            }
            if r["is_present"] == 1:
                gt = torch.tensor(r["box_xyxy"], dtype=torch.float32)
                win_c = int(sel_l[bi].argmax().item())
                other_c = 1 - win_c
                cand_boxes = torch.stack(
                    [g_boxes[bi, win_c, 0], g_boxes[bi, other_c, 0], g_boxes[bi, win_c, 1], g_boxes[bi, other_c, 1], s1_cache["s1_topk_boxes"][ridx, 0]],
                    dim=0,
                )
                ious, _ = box_iou_and_giou(cand_boxes, gt.unsqueeze(0).expand_as(cand_boxes))
                rec["top1_iou"] = float(ious[0].item())
                rec["top5_iou"] = float(ious.max().item())
                iou0 = float(box_iou_and_giou(g_boxes[bi, 0, 0:1], gt.unsqueeze(0))[0].item())
                iou1 = float(box_iou_and_giou(g_boxes[bi, 1, 0:1], gt.unsqueeze(0))[0].item())
                rec["crop2_oracle_iou"] = max(iou0, iou1)
                if compute_masks:
                    gt_m = torch.from_numpy(ds.masks_28[ridx]).float() / 255.0
                    pred_c = project_mask28_to_canvas(m28_c[bi, win_c], tuple(g_boxes[bi, win_c, 0].tolist()), size=112) >= 0.5
                    gt_c = project_mask28_to_canvas(gt_m, r["box_xyxy"], size=112) >= 0.5
                    inter = float((pred_c & gt_c).sum().item())
                    union = float((pred_c | gt_c).sum().item())
                    s_tot = float(pred_c.sum().item() + gt_c.sum().item())
                    rec["e2e_mask_iou"] = inter / union if union > 0 else 0.0
                    rec["e2e_mask_dice"] = (2.0 * inter) / s_tot if s_tot > 0 else 0.0
            records.append(rec)

    res = summarize_records(records, split_name, tau=tau, score_key=score_key, calib_target_fpr=0.015, compute_masks=compute_masks)
    micro_o = [r["crop2_oracle_iou"] for r in records if r["area_bucket"] == "micro_<1pct"]
    res["micro"]["crop2_oracle_rec_050"] = float(np.mean([v >= 0.50 for v in micro_o])) if micro_o else 0.0
    return res


def main() -> None:
    device = torch.device("cuda")
    set_seed(42)
    rng = random.Random(42)
    steps = 1200
    eval_every = 400
    batch_size = 16
    n_cf = 8

    ds, s1_model, s1_merger, s1_last2 = load_stage1_ab640(device)
    sem_map = json.load(open(OUT_DIR / "semantic_query_split.json"))
    cf_sampler = HardSemanticCounterfactualSampler(ds.rows, ds.splits["train_fit"], ds.text_cache)
    s1_cache = precompute_stage1_outputs(ds, s1_model, s1_merger, s1_last2, device)
    del s1_model
    torch.cuda.empty_cache()
    native_imgs, native_shapes = preload_native_rgb(ds.meta["unique_images"])

    # Pure base m544 Qwen3_5VisionModel (ab_ckpt_path=None -> ZERO Stage-1 full-frame LoRA mismatch!)
    shared_vision = SharedQwenVisionEncoder.from_m544(QWEN_DIR, device=device, dtype=torch.bfloat16, ab_ckpt_path=None)
    head = FovealCropRefinerHead(FovealHeadConfig()).to(device)
    optimizer = torch.optim.AdamW(head.parameters(), lr=3e-4, weight_decay=4e-2)
    warmup = 120
    scheduler = torch.optim.lr_scheduler.LambdaLR(
        optimizer,
        lambda s: float(s + 1) / warmup if s < warmup else 0.05 + 0.95 * 0.5 * (1.0 + math.cos(math.pi * (s - warmup) / (steps - warmup))),
    )

    fit_micro = [i for i in ds.splits["train_fit"] if ds.rows[i]["area_bucket"] == "micro_<1pct"]
    fit_empty = [i for i in ds.splits["train_fit"] if ds.rows[i]["area_bucket"] == "empty"]
    fit_ord = [i for i in ds.splits["train_fit"] if ds.rows[i]["area_bucket"] in ("small_1_5pct", "regular_>5pct")]

    best_sel = -1.0
    best_step = 0
    best_state = None
    t0 = time.perf_counter()

    for step in range(1, steps + 1):
        head.train()
        batch_idx = rng.choices(fit_micro, k=7) + rng.choices(fit_empty, k=5) + rng.choices(fit_ord, k=4)
        batch = build_stage2_batch(ds, s1_cache, batch_idx, device, is_train=True, rng=rng)
        c_x26, c_x17, c_m, c_rgb = extract_fused_features(
            batch, ds, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger, device
        )

        optimizer.zero_grad(set_to_none=True)
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            out = head(
                c_x26, c_x17, c_m, c_rgb, batch["s1_hm_prior"], batch["crop_boxes"],
                batch["s1_peak_logits"], batch["s1_pres_logits"], batch["text_l0"], batch["text_mask"],
                text_tokens_aux=batch["text_l8"], gt_local_cxcywh=batch["crop_gt_local_cxcywh"],
            )
            pos_coords = torch.nonzero(batch["crop_has_gt"], as_tuple=False)
            cf_out = cf_pos_logits = None
            if pos_coords.shape[0] > 0:
                m_cf = min(n_cf, pos_coords.shape[0])
                sel_pairs = pos_coords[torch.randperm(pos_coords.shape[0], device=device)[:m_cf]]
                bis, cis = sel_pairs[:, 0], sel_pairs[:, 1]
                cf_qs = [cf_sampler.sample_counterfactual(ds.rows[batch["indices"][bi]]["img_idx"], ds.rows[batch["indices"][bi]]["room_id"], ds.rows[batch["indices"][bi]]["query_text"], rng) for bi in bis.tolist()]
                cf_l0, cf_l8, cf_mask = pad_text_batch(ds.text_cache, cf_qs, device)
                cf_out = head.forward_single_crops(
                    c_x26[bis, cis], c_x17[bis, cis], c_m[bis, cis], c_rgb[bis, cis],
                    batch["s1_hm_prior"][bis, cis], batch["crop_boxes"][bis, cis],
                    cf_l0, cf_mask, text_tokens_aux=cf_l8, run_boxes_and_masks=False,
                )
                cf_pos_logits = out["crop_pres_logit_bk"][bis, cis]
            losses = compute_foveal_loss(
                out, is_present=batch["is_present"], crop_has_gt=batch["crop_has_gt"],
                crop_local_boxes_list=batch["crop_local_boxes_list"], crop_gt_local_xyxy=batch["crop_gt_local_xyxy"],
                crop_gt_m28=batch["crop_gt_m28"], crop_gt_m48=batch["crop_gt_m48"], is_micro=batch["is_micro"],
                cf_outputs=cf_out, cf_pos_crop_logits=cf_pos_logits,
            )
        losses["loss"].backward()
        torch.nn.utils.clip_grad_norm_(head.parameters(), 1.0)
        optimizer.step()
        scheduler.step()

        if step == 1 or step % 200 == 0:
            print(f"[arm_b2_fused] step={step:4d}/{steps} loss={losses['loss'].item():.3f} t={time.perf_counter()-t0:.1f}s", flush=True)
        if step % eval_every == 0 or step == steps:
            cal = eval_b2(head, ds, s1_cache, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger, sem_map, "thresh_calib", device, compute_masks=False)
            sel = 0.25 * cal["auroc_selected"] + 0.15 * cal["pos_tpr"] + 0.40 * cal["micro"]["top1_rec_050"] + 0.20 * cal["ordinary"]["top1_rec_050"]
            print(
                f"  [CALIB arm_b2_fused step={step}] key={cal['score_key']} AUROC={cal['auroc_selected']*100:.2f}% "
                f"(crop_only={cal['aurocs_by_key']['p_crop_max']*100:.2f}%) FPR={cal['empty_fpr']*100:.2f}% "
                f"micro t1@50={cal['micro']['top1_rec_050']*100:.2f}% (oracle2={cal['micro']['crop2_oracle_rec_050']*100:.2f}%) "
                f"ord t1@50={cal['ordinary']['top1_rec_050']*100:.2f}% sel={sel:.4f}",
                flush=True,
            )
            if sel > best_sel:
                best_sel = sel
                best_step = step
                best_state = {k: v.cpu().clone() for k, v in head.state_dict().items()}

    head.load_state_dict(best_state)
    cal_full = eval_b2(head, ds, s1_cache, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger, sem_map, "thresh_calib", device, compute_masks=True)
    ev_full = eval_b2(head, ds, s1_cache, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger, sem_map, "eval_dev", device, tau=cal_full["tau"], score_key=cal_full["score_key"], compute_masks=True)
    print_eval_summary("Arm_B2_Foveal_BaseViT_Plus_GlobalContext", ev_full)
    out_j = {
        "arm": "arm_b2_fused_base_vit_plus_global_ctx",
        "steps": steps,
        "best_step": best_step,
        "train_seconds": float(time.perf_counter() - t0),
        "thresh_calib": cal_full,
        "eval_dev": ev_full,
    }
    (OUT_DIR / "arm_b2_results.json").write_text(json.dumps(out_j, indent=2))
    print("[DONE] Saved arm_b2_results.json", flush=True)


if __name__ == "__main__":
    main()
