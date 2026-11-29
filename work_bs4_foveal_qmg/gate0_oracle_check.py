#!/usr/bin/env python3
"""Gate-0 Oracle Headroom Check for BS4 #2: Native Two-Crop Foveal Refinement.

Strictly read-only over `work_qwen_micro_grounder/` and `stage1b_mask_targets/`.
Verifies `ZeroLeakSplitGuard` (K1-heldout untouched!), inspects native RGB image resolutions,
and measures exact oracle crop coverage on `thresh_calib` and `eval_dev` (`<1%` micro, ordinary, all)
for `ab_640_premerge_lora_last2` and `ab_768_premerge_lora_last2` under:
  - Raw 3x3 NMS Top-K peaks (K=1,2,3,5)
  - Spatial-diversity NMS Top-K peaks (min center separation d_sep in {0.12, 0.18, 0.22, 0.28})
  - Crop sizes S in {0.25, 0.30, 0.35, 0.40, 0.45} (and adaptive max(S, 1.5*box_max))
  - Containment thresholds >= 0.85, >= 0.95, == 1.0, plus center-in-crop.
"""
from __future__ import annotations

import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
from PIL import Image
import torch
import torch.nn.functional as F

ROOT = Path("/scratch/jjyeung/orch_home_distill")
QMG_DIR = ROOT / "work_qwen_micro_grounder"
OUT_DIR = ROOT / "work_bs4_foveal_qmg"
OUT_DIR.mkdir(parents=True, exist_ok=True)

for p in (str(ROOT), str(QMG_DIR), str(ROOT / "work_c2_mask_targets")):
    if p not in sys.path:
        sys.path.insert(0, p)

from split_guard import ZeroLeakSplitGuard  # noqa: E402
from model import QwenMergerAdapter, QwenMicroGrounder, QwenMicroGrounderConfig, box_iou_and_giou  # noqa: E402
from train_eval import CachedStage1BDataset, QwenLast2BlocksLoRA, forward_step  # noqa: E402


def verify_zero_leak(ds: CachedStage1BDataset) -> str:
    guard = ZeroLeakSplitGuard()
    guard.verify_all_canaries()
    assert len(ds.fit_rooms & ds.calib_rooms) == 0
    assert len(ds.fit_rooms & ds.eval_rooms) == 0
    assert len(ds.calib_rooms & ds.eval_rooms) == 0
    seen_caps = set()
    for r in ds.rows:
        cap = r["capture_id"]
        if cap not in seen_caps:
            guard.assert_clean(cap, room_id=r["room_id"])
            seen_caps.add(cap)
    return guard.guard_sha256


def make_shifted_crop_box(cx: float, cy: float, cw: float, ch: float) -> Tuple[float, float, float, float]:
    """Square/rect crop of size (cw, ch) centered at (cx, cy), shifted into [0, 1] so size is preserved."""
    cw = min(1.0, max(1e-3, cw))
    ch = min(1.0, max(1e-3, ch))
    x1 = cx - 0.5 * cw
    y1 = cy - 0.5 * ch
    x1 = max(0.0, min(1.0 - cw, x1))
    y1 = max(0.0, min(1.0 - ch, y1))
    return (x1, y1, x1 + cw, y1 + ch)


def containment_ratio(gt: Tuple[float, float, float, float], crop: Tuple[float, float, float, float]) -> float:
    gx1, gy1, gx2, gy2 = gt
    cx1, cy1, cx2, cy2 = crop
    ix1 = max(gx1, cx1)
    iy1 = max(gy1, cy1)
    ix2 = min(gx2, cx2)
    iy2 = min(gy2, cy2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    area_g = max(1e-8, (gx2 - gx1) * (gy2 - gy1))
    return inter / area_g


def extract_diverse_peaks(
    hm_logits: torch.Tensor,
    ltrb_map: torch.Tensor,
    top_k: int,
    min_sep: float,
    soft_argmax_temp: float = 0.15,
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """Vectorized greedy peak selection on `[B, 1, H, W]` with circular suppression radius `min_sep` (in [0,1]).
    If `min_sep <= 0`, falls back to standard 3x3 NMS top-K.
    Returns: centers `[B, K, 2]`, boxes_xyxy `[B, K, 4]`, peak_logits `[B, K]`.
    """
    bsz, _, hf, wf = hm_logits.shape
    device = hm_logits.device
    dtype = hm_logits.dtype

    ys = (torch.arange(hf, device=device, dtype=torch.float32) + 0.5) / float(hf)
    xs = (torch.arange(wf, device=device, dtype=torch.float32) + 0.5) / float(wf)
    gy, gx = torch.meshgrid(ys, xs, indexing="ij")  # [H, W]
    coords = torch.stack([gx, gy], dim=0).unsqueeze(0).expand(bsz, -1, -1, -1)  # [B, 2, H, W]

    hm_f = hm_logits.float()
    if min_sep <= 0.0:
        hm_max = F.max_pool2d(hm_f, kernel_size=3, stride=1, padding=1)
        nms_score = torch.where(hm_f == hm_max, hm_f, hm_f - 1e4)
        _, topk_idx = torch.topk(nms_score.flatten(1), k=min(top_k, hf * wf), dim=1)
    else:
        # Iterative greedy max with fixed circular suppression mask (rank-uniform K iterations!)
        work = hm_f[:, 0].clone()  # [B, H, W]
        gx_flat = gx.reshape(1, hf, wf)
        gy_flat = gy.reshape(1, hf, wf)
        idxs = []
        r2 = float(min_sep) ** 2
        for _ in range(top_k):
            flat_idx = work.flatten(1).argmax(dim=1)  # [B]
            idxs.append(flat_idx)
            py = (flat_idx // wf).float()
            px = (flat_idx % wf).float()
            cy = ((py + 0.5) / float(hf)).view(bsz, 1, 1)
            cx = ((px + 0.5) / float(wf)).view(bsz, 1, 1)
            dist2 = (gx_flat - cx) ** 2 + (gy_flat - cy) ** 2
            work = work.masked_fill(dist2 <= r2, -1e4)
        topk_idx = torch.stack(idxs, dim=1)  # [B, K]

    # Local 3x3 soft-argmax refinement around each chosen peak
    hm_pad = F.pad(hm_f, (1, 1, 1, 1), mode="constant", value=-1e4)
    hm_u = F.unfold(hm_pad, kernel_size=3, padding=0)
    c_u = F.unfold(F.pad(coords, (1, 1, 1, 1), mode="replicate"), kernel_size=3, padding=0)
    b_u = F.unfold(F.pad(ltrb_map.float(), (1, 1, 1, 1), mode="replicate"), kernel_size=3, padding=0)

    local_hm = torch.gather(hm_u, 2, topk_idx.unsqueeze(1).expand(-1, 9, -1)).transpose(1, 2)
    local_c = torch.gather(c_u, 2, topk_idx.unsqueeze(1).expand(-1, 18, -1)).transpose(1, 2).view(bsz, -1, 2, 9)
    local_b = torch.gather(b_u, 2, topk_idx.unsqueeze(1).expand(-1, 36, -1)).transpose(1, 2).view(bsz, -1, 4, 9)

    w_local = F.softmax(local_hm / soft_argmax_temp, dim=-1)
    cxcy = (local_c * w_local.unsqueeze(2)).sum(dim=-1)
    ltrb = (local_b * w_local.unsqueeze(2)).sum(dim=-1)

    x1 = (cxcy[..., 0] - ltrb[..., 0]).clamp(0.0, 1.0)
    y1 = (cxcy[..., 1] - ltrb[..., 1]).clamp(0.0, 1.0)
    x2 = (cxcy[..., 0] + ltrb[..., 2]).clamp(0.0, 1.0)
    y2 = (cxcy[..., 1] + ltrb[..., 3]).clamp(0.0, 1.0)
    x2 = torch.maximum(x2, (x1 + 1e-3).clamp(max=1.0))
    y2 = torch.maximum(y2, (y1 + 1e-3).clamp(max=1.0))
    boxes = torch.stack([x1, y1, x2, y2], dim=-1)
    peak_logits = (local_hm * w_local).sum(dim=-1)
    return cxcy.to(dtype), boxes.to(dtype), peak_logits.to(dtype)


def load_stage1_ckpt(run_name: str, device: torch.device):
    run_dir = QMG_DIR / "runs" / run_name
    summary = json.load(open(run_dir / "summary.json"))
    a = summary["args"]
    ds = CachedStage1BDataset(res=a["res"], text_layer=a["text_layer"], load_x24=a["lora_last2"])
    tail_sd = torch.load(QMG_DIR / "cache" / "qwen_vis_tail.pt", map_location="cpu", weights_only=True)

    cfg = QwenMicroGrounderConfig(
        d_model=a["d_model"],
        d_fpn=a["d_fpn"],
        dropout=a["dropout"],
        text_noise_std=a["text_noise"],
        use_roi_refine=not a["no_roi_refine"],
        feature_mode=a["feature_mode"],
        use_mid_tap=not a["no_mid_tap"],
        use_rgb_stem=not a["no_rgb_stem"],
        use_dual_text=("+" in a["text_layer"]),
        merger_lora_rank=a["merger_lora_rank"],
    )
    model = QwenMicroGrounder(cfg).to(device)
    merger = QwenMergerAdapter(1152, 4096, lora_rank=a["merger_lora_rank"]).to(device=device, dtype=torch.bfloat16)
    merger.load_from_tail_sd(tail_sd["merger"])
    for n, p in merger.named_parameters():
        if "lora_" in n:
            p.data = p.data.float()

    last2 = None
    if a["lora_last2"]:
        last2 = QwenLast2BlocksLoRA(tail_sd, ds.h2, ds.w2, lora_rank=16).to(device=device, dtype=torch.bfloat16)
        for n, p in last2.named_parameters():
            if "lora_" in n:
                p.data = p.data.float()

    ckpt = torch.load(run_dir / "best_ckpt.pt", map_location="cpu", weights_only=True)
    model.load_state_dict(ckpt["model"], strict=True)
    if ckpt.get("merger") is not None:
        merger.load_state_dict(ckpt["merger"], strict=True)
    if ckpt.get("last2") is not None and last2 is not None:
        last2.load_state_dict(ckpt["last2"], strict=True)

    model.eval()
    merger.eval()
    if last2 is not None:
        last2.eval()
    return ds, model, merger, last2, summary


@torch.no_grad()
def analyze_run(run_name: str, device: torch.device) -> Dict[str, Any]:
    t0 = time.perf_counter()
    ds, model, merger, last2, summary = load_stage1_ckpt(run_name, device)
    guard_sha = verify_zero_leak(ds)
    print(f"[{run_name}] Loaded ckpt & verified ZeroLeakSplitGuard={guard_sha[:16]} ({time.perf_counter()-t0:.1f}s)", flush=True)

    # Check native RGB image sizes once
    size_counts = Counter()
    for p in ds.meta["unique_images"]:
        with Image.open(p) as im:
            size_counts[f"{im.size[0]}x{im.size[1]}"] += 1

    min_seps = [0.0, 0.12, 0.18, 0.22, 0.28]
    crop_sizes = [0.25, 0.30, 0.35, 0.40, 0.45]
    ks = [1, 2, 3, 5]

    out_results: Dict[str, Any] = {
        "run_name": run_name,
        "guard_sha256": guard_sha,
        "image_size_distribution": dict(size_counts.most_common(20)),
        "splits": {},
    }

    for split_name in ("thresh_calib", "eval_dev"):
        indices = ds.splits[split_name]
        # Collect heatmap & ltrb predictions once per row
        hm_list = []
        ltrb_list = []
        s1_top1_ious = []
        s1_top5_ious = []
        row_meta = []

        bs = 16
        for start in range(0, len(indices), bs):
            sub = indices[start : start + bs]
            batch = ds.fetch_batch(sub, device, hflip=False, use_x24=(last2 is not None))
            with torch.amp.autocast("cuda", dtype=torch.bfloat16):
                out = forward_step(model, merger, last2, batch, pass_gt_boxes=False)
            hm_cpu = out["hm_logits"].float().cpu()
            ltrb_cpu = out["ltrb_map"].float().cpu()
            top_boxes = out["topk_boxes_xyxy"].float().cpu()
            for bi, ridx in enumerate(sub):
                r = ds.rows[ridx]
                if r["is_present"] != 1:
                    continue
                hm_list.append(hm_cpu[bi : bi + 1])
                ltrb_list.append(ltrb_cpu[bi : bi + 1])
                gt = torch.tensor(r["box_xyxy"], dtype=torch.float32)
                ious, _ = box_iou_and_giou(top_boxes[bi], gt.unsqueeze(0).expand_as(top_boxes[bi]))
                s1_top1_ious.append(float(ious[0].item()))
                s1_top5_ious.append(float(ious.max().item()))
                row_meta.append({
                    "row_idx": ridx,
                    "area_bucket": r["area_bucket"],
                    "box_xyxy": r["box_xyxy"],
                    "query_text": r["query_text"],
                    "top1_iou": float(ious[0].item()),
                    "top5_iou": float(ious.max().item()),
                })

        hm_all = torch.cat(hm_list, dim=0).to(device)
        ltrb_all = torch.cat(ltrb_list, dim=0).to(device)
        n_pos = len(row_meta)
        micro_mask = np.array([m["area_bucket"] == "micro_<1pct" for m in row_meta], dtype=bool)
        ord_mask = ~micro_mask

        split_res: Dict[str, Any] = {
            "n_pos": n_pos,
            "n_micro": int(micro_mask.sum()),
            "n_ordinary": int(ord_mask.sum()),
            "stage1_micro_top1_at_50": float(np.mean([m["top1_iou"] >= 0.50 for m in row_meta if m["area_bucket"] == "micro_<1pct"])),
            "stage1_micro_top5_at_50": float(np.mean([m["top5_iou"] >= 0.50 for m in row_meta if m["area_bucket"] == "micro_<1pct"])),
            "stage1_micro_top5_at_25": float(np.mean([m["top5_iou"] >= 0.25 for m in row_meta if m["area_bucket"] == "micro_<1pct"])),
            "coverage": {},
        }

        for min_sep in min_seps:
            sep_key = "raw_3x3_nms" if min_sep == 0.0 else f"diverse_sep_{min_sep:.2f}"
            centers, pred_boxes, _ = extract_diverse_peaks(hm_all, ltrb_all, top_k=5, min_sep=min_sep)
            centers_np = centers.cpu().numpy()  # [N, 5, 2]
            pboxes_np = pred_boxes.cpu().numpy()  # [N, 5, 4]

            # Check peak-1 to peak-2 distance distribution
            d12 = np.linalg.norm(centers_np[:, 0] - centers_np[:, 1], axis=-1)
            sep_dict: Dict[str, Any] = {
                "mean_p1_p2_dist": float(d12.mean()),
                "median_p1_p2_dist": float(np.median(d12)),
                "frac_p1_p2_lt_005": float((d12 < 0.05).mean()),
                "fixed_crops": {},
                "adaptive_crops": {},
            }

            for S in crop_sizes:
                s_key = f"S_{int(round(S*100))}"
                # Precompute containment matrix [N, 5] for fixed crop size S
                cont_fixed = np.zeros((n_pos, 5), dtype=np.float32)
                ctr_in_fixed = np.zeros((n_pos, 5), dtype=bool)
                cont_adapt = np.zeros((n_pos, 5), dtype=np.float32)

                for i, m in enumerate(row_meta):
                    gt = m["box_xyxy"]
                    gcx = 0.5 * (gt[0] + gt[2])
                    gcy = 0.5 * (gt[1] + gt[3])
                    for k_idx in range(5):
                        px, py = float(centers_np[i, k_idx, 0]), float(centers_np[i, k_idx, 1])
                        cbox = make_shifted_crop_box(px, py, S, S)
                        cont_fixed[i, k_idx] = containment_ratio(gt, cbox)
                        ctr_in_fixed[i, k_idx] = (cbox[0] <= gcx <= cbox[2]) and (cbox[1] <= gcy <= cbox[3])

                        # Adaptive crop: cover at least S and 1.6x Stage-1 predicted box
                        pb = pboxes_np[i, k_idx]
                        bw = max(S, 1.6 * float(pb[2] - pb[0]))
                        bh = max(S, 1.6 * float(pb[3] - pb[1]))
                        side = min(1.0, max(bw, bh))
                        abox = make_shifted_crop_box(px, py, side, side)
                        cont_adapt[i, k_idx] = containment_ratio(gt, abox)

                s_fixed = {}
                s_adapt = {}
                for k in ks:
                    max_c = cont_fixed[:, :k].max(axis=1)
                    any_ctr = ctr_in_fixed[:, :k].any(axis=1)
                    max_ca = cont_adapt[:, :k].max(axis=1)
                    s_fixed[f"top{k}"] = {
                        "micro_cont85": float((max_c[micro_mask] >= 0.85).mean()),
                        "micro_cont95": float((max_c[micro_mask] >= 0.95).mean()),
                        "micro_cont100": float((max_c[micro_mask] >= 0.999).mean()),
                        "micro_ctr_in": float(any_ctr[micro_mask].mean()),
                        "ord_cont85": float((max_c[ord_mask] >= 0.85).mean()),
                        "all_cont85": float((max_c >= 0.85).mean()),
                    }
                    s_adapt[f"top{k}"] = {
                        "micro_cont85": float((max_ca[micro_mask] >= 0.85).mean()),
                        "ord_cont85": float((max_ca[ord_mask] >= 0.85).mean()),
                        "all_cont85": float((max_ca >= 0.85).mean()),
                    }
                sep_dict["fixed_crops"][s_key] = s_fixed
                sep_dict["adaptive_crops"][s_key] = s_adapt

            split_res["coverage"][sep_key] = sep_dict

        out_results["splits"][split_name] = split_res

    return out_results


def print_table(res: Dict[str, Any]) -> None:
    print(f"\n================ GATE-0 REPORT: {res['run_name']} ================")
    print("Native image sizes (top 10):", res["image_size_distribution"])
    for sp in ("thresh_calib", "eval_dev"):
        sr = res["splits"][sp]
        print(
            f"\n--- Split: {sp} (n_micro={sr['n_micro']}, n_ord={sr['n_ordinary']}) | "
            f"Stage1 Micro Top1@50={sr['stage1_micro_top1_at_50']*100:.2f}%, "
            f"Top5@50={sr['stage1_micro_top5_at_50']*100:.2f}%, Top5@25={sr['stage1_micro_top5_at_25']*100:.2f}% ---"
        )
        print(f"{'NMS Mode':<18} {'d(p1,p2)':>8} {'CropS':>6} | {'K=1 u@85':>8} {'K=2 u@85':>8} {'K=2 u@95':>8} {'K=2 u100':>8} {'K=3 u@85':>8} {'K=2 ordA':>8}")
        for sep_key, sd in sr["coverage"].items():
            for s_key in ("S_25", "S_30", "S_35", "S_40", "S_45"):
                f1 = sd["fixed_crops"][s_key]["top1"]
                f2 = sd["fixed_crops"][s_key]["top2"]
                f3 = sd["fixed_crops"][s_key]["top3"]
                a2 = sd["adaptive_crops"][s_key]["top2"]
                print(
                    f"{sep_key:<18} {sd['median_p1_p2_dist']:8.3f} {s_key:>6} | "
                    f"{f1['micro_cont85']*100:7.2f}% {f2['micro_cont85']*100:7.2f}% "
                    f"{f2['micro_cont95']*100:7.2f}% {f2['micro_cont100']*100:7.2f}% "
                    f"{f3['micro_cont85']*100:7.2f}% {a2['ord_cont85']*100:7.2f}%"
                )


def main() -> None:
    device = torch.device("cuda")
    all_out = {}
    for run_name in ("ab_640_premerge_lora_last2", "ab_768_premerge_lora_last2"):
        res = analyze_run(run_name, device)
        all_out[run_name] = res
        print_table(res)
    out_path = OUT_DIR / "gate0_oracle_coverage.json"
    out_path.write_text(json.dumps(all_out, indent=2))
    print(f"\n[DONE] Saved Gate-0 coverage JSON -> {out_path}", flush=True)


if __name__ == "__main__":
    main()
