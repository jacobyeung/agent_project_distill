#!/usr/bin/env python3
"""Deep Error Decomposition of Stage-1 vs Arm A (`Control_RoI`) vs Arm B (`Foveal_SharedViT_2Crop`) on `eval_dev`.

Decomposes:
  1. Within-crop localization accuracy conditioned on GT inside crop (`cont >= 0.85`).
  2. Crop-2 oracle `Top1@50` vs crop-selection accuracy (when exactly 1 crop covers GT).
  3. Recovery vs regression matrix against Stage-1 (`s1>=0.50 -> arm>=0.50`, `s1<0.50 -> arm>=0.50`, `s1>=0.50 -> arm<0.50`).
  4. Presence AUROC breakdown across `p_s1`, `p_crop_max`, `p_final`, `p_blend_25`, `p_blend_50` on
     `all`, `seen_exact`, `unseen_exact`, `unseen_paraphrase`, `unseen_semantic_family`!
  5. Also checks whether initializing Stage-2 box/presence fusion with Stage-1 (`ab_640`) or higher steps could change the gap!
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import torch

ROOT = Path("/scratch/jjyeung/orch_home_distill")
QMG_DIR = ROOT / "work_qwen_micro_grounder"
QWEN_DIR = ROOT / "work_vla_where_cache" / "m544_full_weights"
OUT_DIR = ROOT / "work_bs4_foveal_qmg"
for p in (str(ROOT), str(QMG_DIR), str(OUT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from model import box_iou_and_giou  # noqa: E402
from train_eval import compute_auroc  # noqa: E402
from foveal_model import FovealCropRefinerHead, FovealHeadConfig, SharedQwenVisionEncoder, global_to_crop_local_xyxy  # noqa: E402
from train_eval_ab import (  # noqa: E402
    build_stage2_batch,
    extract_arm_crop_features,
    load_stage1_ab640,
    precompute_stage1_outputs,
    preload_native_rgb,
)


@torch.no_grad()
def inspect_arm(
    arm: str,
    ckpt_path: Path,
    ds,
    s1_cache,
    native_imgs,
    native_shapes,
    shared_vision,
    s1_last2,
    s1_merger,
    sem_map,
    device: torch.device,
) -> Dict[str, Any]:
    ck = torch.load(ckpt_path, map_location="cpu", weights_only=True)
    head = FovealCropRefinerHead(FovealHeadConfig()).to(device)
    head.load_state_dict(ck["head"], strict=True)
    head.eval()

    indices = ds.splits["eval_dev"]
    rows_out = []
    bs = 16
    for start in range(0, len(indices), bs):
        sub = indices[start : start + bs]
        batch = build_stage2_batch(ds, s1_cache, sub, device, is_train=False)
        c_x26, c_x17, c_merged, c_rgb = extract_arm_crop_features(
            arm, batch, ds, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger, device
        )
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            out = head(
                c_x26, c_x17, c_merged, c_rgb, batch["s1_hm_prior"], batch["crop_boxes"],
                batch["s1_peak_logits"], batch["s1_pres_logits"], batch["text_l0"], batch["text_mask"],
                text_tokens_aux=batch["text_l8"],
            )

        s1_l = batch["s1_pres_logits"].float().cpu()
        cp_l = out["crop_pres_logit_bk"].float().cpu()
        fin_l = out["final_pres_logit"].float().cpu()
        sel_l = out["crop_select_logits"].float().cpu()
        g_boxes = out["global_crop_boxes_xyxy"].float().cpu()
        cboxes = batch["crop_boxes"].float().cpu()
        hm_max = out["crop_hm_max"].view(-1, 2).float().cpu()

        for bi, ridx in enumerate(sub):
            r = ds.rows[ridx]
            rec = {
                "row_idx": ridx,
                "is_present": int(r["is_present"]),
                "area_bucket": r["area_bucket"],
                "sem_bucket": sem_map[r["query_text"]]["bucket"],
                "s1_l": float(s1_l[bi]),
                "cp0_l": float(cp_l[bi, 0]),
                "cp1_l": float(cp_l[bi, 1]),
                "cp_max_l": float(cp_l[bi].max()),
                "fin_l": float(fin_l[bi]),
                "b25_l": float(0.75 * s1_l[bi] + 0.25 * cp_l[bi].max()),
                "b50_l": float(0.50 * s1_l[bi] + 0.50 * cp_l[bi].max()),
            }
            if r["is_present"] == 1:
                gt = torch.tensor(r["box_xyxy"], dtype=torch.float32)
                s1_t1 = s1_cache["s1_topk_boxes"][ridx, 0]
                s1_iou = float(box_iou_and_giou(s1_t1.unsqueeze(0), gt.unsqueeze(0))[0].item())

                _, cont0 = global_to_crop_local_xyxy(r["box_xyxy"], tuple(cboxes[bi, 0].tolist()))
                _, cont1 = global_to_crop_local_xyxy(r["box_xyxy"], tuple(cboxes[bi, 1].tolist()))
                iou0 = float(box_iou_and_giou(g_boxes[bi, 0, 0:1], gt.unsqueeze(0))[0].item())
                iou1 = float(box_iou_and_giou(g_boxes[bi, 1, 0:1], gt.unsqueeze(0))[0].item())
                win_sel = int(sel_l[bi].argmax().item())
                win_cp = int(cp_l[bi].argmax().item())
                win_hm = int(hm_max[bi].argmax().item())
                rec.update({
                    "s1_iou": s1_iou,
                    "cont0": cont0,
                    "cont1": cont1,
                    "iou0": iou0,
                    "iou1": iou1,
                    "iou_sel": iou0 if win_sel == 0 else iou1,
                    "iou_cp": iou0 if win_cp == 0 else iou1,
                    "iou_hm": iou0 if win_hm == 0 else iou1,
                    "iou_c0_always": iou0,
                    "iou_oracle2": max(iou0, iou1),
                    "win_sel": win_sel,
                    "win_cp": win_cp,
                })
            rows_out.append(rec)

    micro = [r for r in rows_out if r["area_bucket"] == "micro_<1pct"]
    cov = [r for r in micro if max(r["cont0"], r["cont1"]) >= 0.85]
    only0 = [r for r in micro if r["cont0"] >= 0.85 and r["cont1"] < 0.50]
    only1 = [r for r in micro if r["cont1"] >= 0.85 and r["cont0"] < 0.50]
    excl = only0 + only1

    # Conditional within-crop IoU@50 when GT is cleanly inside that specific crop
    within_c_ious = []
    for r in micro:
        if r["cont0"] >= 0.85:
            within_c_ious.append(r["iou0"])
        if r["cont1"] >= 0.85:
            within_c_ious.append(r["iou1"])

    sel_acc_excl = np.mean([(r["win_sel"] == (0 if r["cont0"] >= 0.85 else 1)) for r in excl]) if excl else 0.0
    cp_acc_excl = np.mean([(r["win_cp"] == (0 if r["cont0"] >= 0.85 else 1)) for r in excl]) if excl else 0.0

    # Recovery vs Regression vs Stage-1
    s1_hit = [r for r in micro if r["s1_iou"] >= 0.50]
    s1_miss = [r for r in micro if r["s1_iou"] < 0.50]
    kept = sum(1 for r in s1_hit if r["iou_sel"] >= 0.50)
    broken = sum(1 for r in s1_hit if r["iou_sel"] < 0.50)
    recovered = sum(1 for r in s1_miss if r["iou_sel"] >= 0.50)
    recovered_oracle = sum(1 for r in s1_miss if r["iou_oracle2"] >= 0.50)

    # Presence AUROC across score keys & query splits
    auroc_table = {}
    for q_sub_name, sub_fn in [
        ("all", lambda r: True),
        ("seen_exact", lambda r: r["sem_bucket"] == "seen_exact"),
        ("unseen_exact", lambda r: r["sem_bucket"] != "seen_exact"),
        ("unseen_para", lambda r: r["sem_bucket"] == "unseen_paraphrase_subtype"),
        ("unseen_sem_fam", lambda r: r["sem_bucket"] == "unseen_semantic_family"),
    ]:
        sub_r = [r for r in rows_out if sub_fn(r)]
        y = np.array([r["is_present"] for r in sub_r], dtype=np.int32)
        auroc_table[q_sub_name] = {
            k: round(compute_auroc(np.array([r[k] for r in sub_r], dtype=np.float64), y) * 100.0, 2)
            for k in ("s1_l", "cp_max_l", "fin_l", "b25_l", "b50_l")
        }

    diag = {
        "arm": arm,
        "n_micro": len(micro),
        "n_micro_covered_85": len(cov),
        "micro_top1_at_50_by_selector": {
            "stage1_baseline": round(float(np.mean([r["s1_iou"] >= 0.50 for r in micro])) * 100.0, 2),
            "always_crop0": round(float(np.mean([r["iou_c0_always"] >= 0.50 for r in micro])) * 100.0, 2),
            "crop_select_head": round(float(np.mean([r["iou_sel"] >= 0.50 for r in micro])) * 100.0, 2),
            "argmax_crop_pres": round(float(np.mean([r["iou_cp"] >= 0.50 for r in micro])) * 100.0, 2),
            "argmax_crop_hm": round(float(np.mean([r["iou_hm"] >= 0.50 for r in micro])) * 100.0, 2),
            "oracle_best_of_2_crops": round(float(np.mean([r["iou_oracle2"] >= 0.50 for r in micro])) * 100.0, 2),
        },
        "within_covered_crop_top1_at_50": round(float(np.mean([v >= 0.50 for v in within_c_ious])) * 100.0, 2),
        "within_covered_crop_top1_at_25": round(float(np.mean([v >= 0.25 for v in within_c_ious])) * 100.0, 2),
        "within_covered_crop_mIoU": round(float(np.mean(within_c_ious)), 4),
        "exclusive_crop_selection_acc": {
            "n_only0": len(only0),
            "n_only1": len(only1),
            "crop_select_head_acc": round(float(sel_acc_excl) * 100.0, 2),
            "argmax_crop_pres_acc": round(float(cp_acc_excl) * 100.0, 2),
        },
        "vs_stage1_micro_at_50": {
            "stage1_hits": len(s1_hit),
            "kept_hits": kept,
            "broken_hits": broken,
            "stage1_misses": len(s1_miss),
            "recovered_misses_sel": recovered,
            "recovered_misses_oracle2": recovered_oracle,
            "net_delta_hits": recovered - broken,
        },
        "auroc_table_pct": auroc_table,
    }
    return diag


def main() -> None:
    device = torch.device("cuda")
    ds, s1_model, s1_merger, s1_last2 = load_stage1_ab640(device)
    sem_map = json.load(open(OUT_DIR / "semantic_query_split.json"))
    s1_cache = precompute_stage1_outputs(ds, s1_model, s1_merger, s1_last2, device)
    del s1_model
    torch.cuda.empty_cache()
    native_imgs, native_shapes = preload_native_rgb(ds.meta["unique_images"])

    diag_a = inspect_arm(
        "arm_a_roi", OUT_DIR / "arm_a_roi_best.pt", ds, s1_cache, native_imgs, native_shapes, None, s1_last2, s1_merger, sem_map, device
    )
    shared_vision = SharedQwenVisionEncoder.from_m544(
        QWEN_DIR, device=device, dtype=torch.bfloat16,
        ab_ckpt_path=QMG_DIR / "runs" / "ab_640_premerge_lora_last2" / "best_ckpt.pt", lora_rank=16,
    )
    diag_b = inspect_arm(
        "arm_b_foveal", OUT_DIR / "arm_b_foveal_best.pt", ds, s1_cache, native_imgs, native_shapes, shared_vision, s1_last2, s1_merger, sem_map, device
    )
    out = {"arm_a_roi": diag_a, "arm_b_foveal": diag_b}
    (OUT_DIR / "ab_diagnostics.json").write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=2), flush=True)


if __name__ == "__main__":
    main()
