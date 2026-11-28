#!/usr/bin/env python3
"""Aggregate all `runs/*/summary.json` receipts into clean markdown comparison tables."""
from __future__ import annotations

import json
from pathlib import Path

RUNS_DIR = Path("/scratch/jjyeung/orch_home_distill/work_qwen_micro_grounder/runs")

ORDER = [
    "ab_384_postmerge",
    "ab_384_premerge",
    "ab_640_postmerge",
    "ab_640_premerge",
    "ab_640_premerge_lora_last2",
    "ab_768_postmerge",
    "ab_768_premerge_no_rgb",
    "ab_768_premerge_l0",
    "ab_768_premerge_full",
    "ab_768_premerge_lora_last2_l0",
    "ab_768_premerge_lora_last2",
    "qmg_640_premerge_l0l8",
    "qmg_768_premerge_v2_l0l8",
]


def pct(v: float) -> str:
    return f"{v*100:.2f}%"


def main() -> None:
    found = {p.parent.name: json.loads(p.read_text()) for p in RUNS_DIR.glob("*/summary.json")}
    names = [n for n in ORDER if n in found] + sorted(n for n in found if n not in ORDER)

    print("### Table 1: Micro (<1%, n=293) & Empty-Veto (n=220) on `eval_dev` (22 Unseen Rooms)")
    print(
        "| Run | Res | Mode | Text | AUROC (P) | Empty FPR | Pos TPR@tau | TPR@5%FPR | "
        "Micro T1@25 | Micro T1@50 | Micro T1@70 | Micro T5@50 | Micro E2E@25 | Micro E2E@50 | Micro mIoU | Micro Mask Dice/IoU (GT28) |"
    )
    print("|---|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for n in names:
        d = found[n]
        a = d["args"]
        ev = d["eval_dev"]
        m = ev["micro"]
        print(
            f"| `{n}` | {a['res']} | `{a['feature_mode']}` | `{a['text_layer']}` | "
            f"{pct(ev['auroc_presence'])} | {pct(ev['empty_fpr'])} ({ev['empty_fp_count']}/{ev['n_empty']}) | "
            f"{pct(ev['pos_tpr'])} | {pct(ev['tpr_at_exact_5pct_fpr_pres'])} | "
            f"{pct(m['top1_rec_025'])} | {pct(m['top1_rec_050'])} | {pct(m['top1_rec_070'])} | "
            f"{pct(m['top5_rec_050'])} | {pct(m['e2e_rec_025'])} | {pct(m['e2e_rec_050'])} | "
            f"{m['mean_top1_iou']:.4f} | {m['e2e_mask_dice']:.3f}/{m['e2e_mask_iou']:.3f} ({m['oracle_m28_dice']:.3f}) |"
        )

    print("\n### Table 2: Ordinary (1-5% & >5%, n=220), Seen vs Unseen Queries, and Latency/VRAM Profile")
    print(
        "| Run | Small 1-5% T1@50/70 | Reg >5% T1@50/70 | Ord T1@50 | Ord T1@70 | Ord T5@50 | "
        "Ord mIoU | Ord Mask Dice/IoU | Seen/Unseen AUROC | Seen/Unseen T1@50 | Params | b1 ms (p95) | Delta VRAM |"
    )
    print("|---|---|---|---|---:|---:|---:|---:|---|---|---|---|---|")
    for n in names:
        d = found[n]
        ev = d["eval_dev"]
        sm = ev["small_1_5pct"]
        rg = ev["regular_gt5pct"]
        od = ev["ordinary"]
        sn = ev["seen_queries"]
        un = ev["unseen_queries"]
        pr = d["profile"]
        print(
            f"| `{n}` | {pct(sm['top1_rec_050'])}/{pct(sm['top1_rec_070'])} | "
            f"{pct(rg['top1_rec_050'])}/{pct(rg['top1_rec_070'])} | "
            f"{pct(od['top1_rec_050'])} | {pct(od['top1_rec_070'])} | {pct(od['top5_rec_050'])} | "
            f"{od['mean_top1_iou']:.4f} | {od['e2e_mask_dice']:.3f}/{od['e2e_mask_iou']:.3f} | "
            f"{pct(sn['auroc'])}/{pct(un['auroc'])} | {pct(sn['top1_rec_050'])}/{pct(un['top1_rec_050'])} | "
            f"{pr['head_params']/1e6:.2f}M ({pr['trainable_params']/1e6:.2f}M) | "
            f"{pr['batch1_mean_ms']:.2f} ({pr['batch1_p95_ms']:.2f}) | {pr['peak_delta_vram_mib']:.1f} MiB |"
        )


if __name__ == "__main__":
    main()
