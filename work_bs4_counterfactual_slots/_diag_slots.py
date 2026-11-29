#!/usr/bin/env python3
"""60-second surgical diagnostic on GPU 5:
1. Verify why `slot_gate=0.0` + separate `txt_proj` trapped all arms at |gate|~0.01.
2. Verify that sharing `m544` L8 semantic space (`shared_txt_proj`) + warmed/open `slot_gate`
   allows `GeoControlSlots` to actually solve unseen `dev_twins` chiral / motion_yaw / rel_size!
"""
import sys, time, json, torch
from pathlib import Path

sys.path.insert(0, "/scratch/jjyeung/orch_home_distill")
sys.path.insert(0, "/scratch/jjyeung/orch_home_distill/work_bs4_counterfactual_slots")
import train_eval_counterfactual_slots as M

device = torch.device("cuda:0")
ds = M.CachedSpatialDataset(M.CACHE_DIR)

# Check how many dev_twins object nouns are unseen or rare in train_rooms
train_lbls = set()
dev_lbls = set()
for cid, sc in ds.scenes.items():
    rm = None
    for r in ds.rows:
        if r["canonical_scene"] == cid:
            rm = r["split"]
            break
    if rm == "train":
        train_lbls.update(sc["obj_labels"])
    else:
        dev_lbls.update(sc["obj_labels"])
print(f"Unique slot labels: train={len(train_lbls)}, dev={len(dev_lbls)}, dev-only={len(dev_lbls - train_lbls)}", flush=True)

# Check slot-geometry solvability directly on dev_twins using real Stage-1B-Geom v3 slots (zero training!)
# 1. Motion yaw from Stage-1B-Geom v3 cam_slots directly:
mot_ok = 0; mot_tot = 0
for i in ds.dev_idxs:
    r = ds.rows[i]
    if r["head_type"] == "motion_yaw_2way":
        ci = int(ds.row_cap_idx[i].item())
        cs = ds.cam_slots[ci]  # [32, 16]
        fa = max(0, min(31, int(r["meta"]["fa"]) - 1))
        fb = max(0, min(31, int(r["meta"]["fb"]) - 1))
        yaw_a = float(torch.atan2(cs[fa, 12], cs[fa, 13]).item())
        yaw_b = float(torch.atan2(cs[fb, 12], cs[fb, 13]).item())
        dy = (yaw_b - yaw_a + 3.14159265) % (2 * 3.14159265) - 3.14159265
        # Check both signs (CW vs CCW convention)
        pred_pos = 1 if dy > 0 else 0
        mot_ok += int(pred_pos == int(r["target_cls"]))
        mot_tot += 1
print(f"Direct Stage-1B v3 cam_slots yaw accuracy on dev_twins (n={mot_tot}): pos_sign={100*mot_ok/mot_tot:.1f}%, neg_sign={100*(mot_tot-mot_ok)/mot_tot:.1f}%", flush=True)

# 2. Chiral 4-way from Stage-1B-Geom v3 obj_mu directly:
ch_ok_pos = 0; ch_ok_neg = 0; ch_tot = 0; ch_found = 0
for i in ds.dev_idxs:
    r = ds.rows[i]
    if r["head_type"] == "chiral_4way":
        ch_tot += 1
        ci = int(ds.row_cap_idx[i].item())
        lbls = ds.cap_obj_labels[ci]
        mu = ds.obj_mu[ci]
        m = r["meta"]
        ia = [k for k, l in enumerate(lbls) if l == m["anchor"]]
        ir = [k for k, l in enumerate(lbls) if l == m["ref"]]
        it = [k for k, l in enumerate(lbls) if l == m["target"]]
        if not (ia and ir and it):
            continue
        ch_found += 1
        pa = mu[ia[0], :2]; pr = mu[ir[0], :2]; pt = mu[it[0], :2]
        h = pr - pa
        if m["facing"] == "away":
            h = -h
        v = pt - pa
        dot = float((h[0]*v[0] + h[1]*v[1]).item())
        crs = float((h[0]*v[1] - h[1]*v[0]).item())
        # right-handed (+Z up): left has crs > 0, right has crs < 0
        if abs(dot) >= abs(crs):
            p_pos = 0 if dot >= 0 else 2
            p_neg = p_pos
        else:
            p_pos = 3 if crs > 0 else 1  # crs>0 -> left(3), crs<0 -> right(1)
            p_neg = 1 if crs > 0 else 3
        ch_ok_pos += int(p_pos == int(r["target_cls"]))
        ch_ok_neg += int(p_neg == int(r["target_cls"]))
print(f"Direct Stage-1B v3 obj_mu chiral accuracy on dev_twins (found={ch_found}/{ch_tot}): rh={100*ch_ok_pos/max(1,ch_found):.1f}%, lh={100*ch_ok_neg/max(1,ch_found):.1f}%", flush=True)

# 3. Relative size from Stage-1B-Geom v3 obj_ext directly:
rs_ok = 0; rs_found = 0; rs_tot = 0
for i in ds.dev_idxs:
    r = ds.rows[i]
    if r["head_type"] == "rel_size_2way":
        rs_tot += 1
        ci = int(ds.row_cap_idx[i].item())
        lbls = ds.cap_obj_labels[ci]
        ext = ds.obj_ext[ci]
        m = r["meta"]
        ia = [k for k, l in enumerate(lbls) if l == m["obj_a"]]
        ib = [k for k, l in enumerate(lbls) if l == m["obj_b"]]
        if not (ia and ib):
            continue
        rs_found += 1
        ea = float(ext[ia[0], 2].item())
        eb = float(ext[ib[0], 2].item())
        pred = 0 if ea >= eb else 1
        rs_ok += int(pred == int(r["target_cls"]))
print(f"Direct Stage-1B v3 obj_ext rel_size accuracy on dev_twins (found={rs_found}/{rs_tot}): {100*rs_ok/max(1,rs_found):.1f}%", flush=True)
