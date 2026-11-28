import sys
import json
import types
from pathlib import Path
import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image

for p in (
    "/scratch/jjyeung/orch_n30/lever8/j1/pyextra",
    "/scratch/jjyeung/b01ec87a6f29b/d/s/sam3",
    "/scratch/jjyeung/orch_home_distill",
    "/scratch/jjyeung/orch_n30/lever8/j1/kit",
):
    if p not in sys.path:
        sys.path.insert(0, p)

from scipy.ndimage import binary_erosion

_tm = types.ModuleType("torchmetrics")
_tm.functional = types.SimpleNamespace(
    f1_score=lambda preds, target, **kw: torch.tensor(0.0, device=preds.device)
)
sys.modules.setdefault("torchmetrics", _tm)

import j1_common as G
from spatial_v2.data_k1_local import build_clean_k1_splits
from work_c2_sam3.train_c2_sam3_lora import attach_c2_lora_and_heads, preprocess_pil_for_sam3
from sam3.model_builder import build_sam3_image_model
from sam3.model.data_misc import FindStage


def main():
    device = torch.device("cuda")
    train_recs, _, _, _ = build_clean_k1_splits()
    rec_by_cap = {r.canonical: r for r in train_recs}

    boxes = [
        json.loads(l)
        for l in open("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s1/v2_s1_boxes.jsonl")
        if l.strip()
    ]

    def box_area_frac(b):
        return max(0, b[2] - b[0]) * max(0, b[3] - b[1]) / 1e6

    boxes_sorted = sorted(boxes, key=lambda r: box_area_frac(r["consensus_box_1000"]))
    sample = boxes_sorted[:15] + boxes_sorted[len(boxes_sorted) // 2 : len(boxes_sorted) // 2 + 15]

    model = build_sam3_image_model(
        checkpoint_path=str(G.SAM3_CHECKPOINT),
        device="cuda",
        eval_mode=True,
        load_from_HF=False,
        enable_segmentation=True,
    )

    def eval_mode(label_mode: str, tag: str):
        ious, fills_raw, fills_eroded, pres_list, nonempty, over90 = [], [], [], [], 0, 0
        vis_txt = model.backbone.forward_text(["visual"], device=device)
        find_stage = FindStage(
            img_ids=torch.tensor([0], device=device, dtype=torch.long),
            text_ids=torch.tensor([0], device=device, dtype=torch.long),
            input_boxes=torch.empty((0, 1, 4), device=device, dtype=torch.float32),
            input_boxes_mask=torch.empty((1, 0), device=device, dtype=torch.bool),
            input_boxes_label=torch.empty((0, 1), device=device, dtype=torch.long),
            input_points=torch.empty((0, 1, 2), device=device, dtype=torch.float32),
            input_points_mask=torch.empty((1, 0), device=device, dtype=torch.bool),
            object_ids=None,
        )
        for row in sample:
            rec = rec_by_cap[row["canonical_scene"]]
            slot = row["frame_1idx"] - 1
            im = Image.open(rec.anchor_frame_paths[slot]).convert("RGB")
            with np.load(rec.gt_path, allow_pickle=False) as z:
                gt_m = z["inst"][slot] == int(row["instance_id"])
            H_gt, W_gt = gt_m.shape
            y1, x1, y2, x2 = row["consensus_box_1000"]
            cx = 0.5 * (x1 + x2) / 1000.0
            cy = 0.5 * (y1 + y2) / 1000.0
            bw = max(1e-4, (x2 - x1) / 1000.0)
            bh = max(1e-4, (y2 - y1) / 1000.0)
            with torch.inference_mode(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
                img_t = preprocess_pil_for_sam3([im], device=device, resolution=1008)
                vis_out = model.backbone.forward_image(img_t)
                t_out = vis_txt if label_mode == "visual" else model.backbone.forward_text([row["label"]], device=device)
                backbone_out = {
                    "vision_features": vis_out["backbone_fpn"][-1],
                    "backbone_fpn": list(vis_out["backbone_fpn"]),
                    "vision_pos_enc": list(vis_out["vision_pos_enc"]),
                    "language_features": t_out["language_features"],
                    "language_mask": t_out["language_mask"],
                    "language_embeds": t_out["language_embeds"],
                }
                prompt = model._get_dummy_prompt(num_prompts=1)
                prompt.append_boxes(
                    torch.tensor([cx, cy, bw, bh], device=device, dtype=torch.float32).view(1, 1, 4),
                    torch.tensor([True], device=device, dtype=torch.bool).view(1, 1),
                )
                raw = model.forward_grounding(
                    backbone_out=backbone_out,
                    find_input=find_stage,
                    geometric_prompt=prompt,
                    find_target=None,
                )
            cond = raw["pred_logits"].sigmoid().reshape(-1).float()
            pres = float(raw["presence_logit_dec"].sigmoid().item())
            prob = cond * pres
            i = int(torch.argmax(prob).item())
            pres_list.append(pres)
            native = raw["pred_masks"].reshape(-1, *raw["pred_masks"].shape[-2:])[i]  # 288x288
            m_gt_res = (
                F.interpolate(native[None, None].float(), (H_gt, W_gt), mode="bilinear", align_corners=False)[0, 0] > 0
            ).cpu().numpy()
            bx1 = max(0, int(round(x1 * W_gt / 1000.0)))
            bx2 = min(W_gt, max(bx1 + 1, int(round(x2 * W_gt / 1000.0))))
            by1 = max(0, int(round(y1 * H_gt / 1000.0)))
            by2 = min(H_gt, max(by1 + 1, int(round(y2 * H_gt / 1000.0))))
            box_area = max(1, (bx2 - bx1) * (by2 - by1))
            m_clip = np.zeros_like(m_gt_res)
            m_clip[by1:by2, bx1:bx2] = m_gt_res[by1:by2, bx1:bx2]
            m_eroded = binary_erosion(m_clip, iterations=1)
            inter = np.logical_and(m_eroded, gt_m).sum()
            union = np.logical_or(m_eroded, gt_m).sum()
            ious.append(float(inter) / max(1, float(union)))
            fr_raw = float(m_clip.sum()) / box_area
            fr_ero = float(m_eroded.sum()) / box_area
            fills_raw.append(fr_raw)
            fills_eroded.append(fr_ero)
            if m_eroded.any():
                nonempty += 1
            if fr_ero >= 0.90:
                over90 += 1
        print(
            f"[{tag} | {label_mode}] nonempty={nonempty}/30 over90={over90}/30 "
            f"gt_iou_mean={np.mean(ious):.4f} med={np.median(ious):.4f} "
            f"fill_raw={np.mean(fills_raw):.3f} fill_ero={np.mean(fills_eroded):.3f} "
            f"max_fill_ero={np.max(fills_eroded):.3f} pres_mean={np.mean(pres_list):.3f}"
        )

    eval_mode("visual", "frozen_sam3")
    eval_mode("label", "frozen_sam3")

    attach_c2_lora_and_heads(model, lora_rank=16, lora_alpha=32.0, train_bbox_head=True)
    ck = torch.load(
        "/scratch/jjyeung/orch_home_distill/work_c2_sam3/run_v1/final_c2_lora.pt",
        map_location="cuda",
        weights_only=False,
    )
    missing, unexpected = model.load_state_dict(ck["state_dict"], strict=False)
    print("Loaded C2 final_c2_lora.pt: unexpected=", len(unexpected))
    model.eval()
    eval_mode("visual", "c2_step1000")
    eval_mode("label", "c2_step1000")


if __name__ == "__main__":
    main()
