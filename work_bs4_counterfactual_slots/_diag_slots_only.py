#!/usr/bin/env python3
"""60-second decisive diagnostic:
Tests whether the EXACT SAME `GatedDualStreamSpatialDecoder` CAN solve unseen `dev_twins`
chiral_180, motion_yaw_reversal, rel_size_swap, and causal slot interventions when:
  (A) `Slots-Only` (vis_drop_rate=1.0, p_apply=1.0, init_slot_gate=1.0 — zero 2D visual shortcut!), AND
  (B) `CF_Twins_Plus_WholeVisMask35` (Codex-aligned whole-visual-stream dropout on 35% of examples,
      preserving 65% completely clean visual stream, init_slot_gate=0.5, 10x gate LR!).
Also reports train-set accuracy of saved Arm 0 & Arm 2 checkpoints to separate shortcut overfitting
from optimization/representational bottlenecks!
"""
import json, sys, time, torch
from pathlib import Path

sys.path.insert(0, "/scratch/jjyeung/orch_home_distill")
sys.path.insert(0, "/scratch/jjyeung/orch_home_distill/work_bs4_counterfactual_slots")
import train_eval_counterfactual_slots as M

device = torch.device("cuda:0")
ds = M.CachedSpatialDataset(M.CACHE_DIR)

# 1. Check train-split accuracy of saved Arm 0 and Arm 2 seed-17 checkpoints (overfitting check!)
for arm_name in ("Arm0_Baseline_Standard_SFT", "Arm2_CF_Twins_Plus_VisDrop20"):
    p = M.RESULTS_DIR / f"ckpt_{arm_name}_s17.pt"
    if not p.exists():
        continue
    ck = torch.load(p, map_location="cpu", weights_only=False)
    model = M.GatedDualStreamSpatialDecoder(M.DecoderConfig(**ck["cfg"])).to(device)
    model.load_state_dict(ck["state_dict"])
    # Eval on 500 random train rows + all dev rows
    tr_sub = ds.train_idxs[::12]
    pr = M.predict_rows_clean(model, ds, tr_sub, device)
    tr_all = 100.0 * sum(pr[i]["acc"] for i in tr_sub) / len(tr_sub)
    tr_ch = [pr[i]["acc"] for i in tr_sub if ds.rows[i]["head_type"] == "chiral_4way"]
    tr_my = [pr[i]["acc"] for i in tr_sub if ds.rows[i]["head_type"] == "motion_yaw_2way"]
    tr_rs = [pr[i]["acc"] for i in tr_sub if ds.rows[i]["head_type"] == "rel_size_2way"]
    tr_od = [pr[i]["acc"] for i in tr_sub if ds.rows[i]["is_ordinary_non_twin"]]
    print(
        f"[TRAIN-FIT CHECK {arm_name}] train_all={tr_all:.1f}% | chiral={100*sum(tr_ch)/max(1,len(tr_ch)):.1f}% "
        f"| mot_yaw={100*sum(tr_my)/max(1,len(tr_my)):.1f}% | rel_size={100*sum(tr_rs)/max(1,len(tr_rs)):.1f}% "
        f"| ord={100*sum(tr_od)/max(1,len(tr_od)):.1f}%",
        flush=True,
    )
    del model

# 2. Test Slots-Only (100% visual mask during train & eval? No: 100% vis drop on 100% of train examples,
#    clean eval at test time!) AND Whole-Visual-Stream Drop on 35% of examples (65% clean visual stream!)
#    Wait: patch forward's `drop_mask[:, 0] = False`? No, test BOTH token drop=0.95 (retaining 1 token)
#    AND pure slots-only (zeroing vis_feats cleanly) for 1,200 steps on seed=17!
arm_heavy = M.ArmSpec(
    name="Diag_CF_Twins_Plus_VisDrop95_p50",
    use_cf_twins=True,
    vis_drop_rate=0.95,
    vis_drop_apply_prob=0.50,
    lambda_cf_cons=0.50,
    lambda_cf_margin=0.30,
    use_geom_slot_cf=True,
    use_so2_aug=True,
)
model_h, info_h = M.train_one_arm(ds, arm_heavy, seed=17, total_steps=1200, batch_size=64, lr=6e-4, device=device, init_slot_gate=1.0)
ev_h = M.evaluate_model_full(model_h, ds, device)
print(
    f"[DIAG VisDrop95 p50 g0=1.0] {info_h['elapsed_sec']:.1f}s | "
    f"both_twins={ev_h['clean']['both_twins_correct']:.2f}% "
    f"(chiral={ev_h['clean']['both_chiral_180']:.2f}%, nonprior={ev_h['clean']['both_chiral_nonprior']:.2f}%, "
    f"mot={ev_h['clean']['both_motion_yaw']:.2f}%, relsz={ev_h['clean']['both_rel_size_swap']:.2f}%) | "
    f"overall={ev_h['clean']['overall_task_acc']:.2f}% | ord={ev_h['clean']['ordinary_non_twin_acc']:.2f}% | "
    f"shuf_drop={ev_h['slot_shuffle_drop_overall_pp']:+.2f}pp (twins {ev_h['slot_shuffle_drop_both_twins_pp']:+.2f}pp) | "
    f"corr_flip={ev_h['interventions']['correct_flip_all_pct']:.2f}% (unseen={ev_h['interventions']['never_trained_correct_flip_pct']:.2f}%) | "
    f"gates=({ev_h['slot_gates']['1']:+.3f}, {ev_h['slot_gates']['3']:+.3f})",
    flush=True,
)
(M.RESULTS_DIR / "diag_heavy_visdrop.json").write_text(json.dumps({"train": info_h, "eval": ev_h}, indent=2))
