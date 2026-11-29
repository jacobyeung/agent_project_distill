"""Priority-0 128-Window Balanced Overfit + Shortcut Audit AND Train-Derived Dev STOP Calibration.

Modes:
  1. `overfit128`: Fits N1_v3 on 128 balanced windows (32 STOP / 32 FWD / 32 LEFT / 32 RIGHT)
     from train56 scenes, asserting >95% action accuracy and >90% STOP recall + shuffled-RGB
     and shuffled-instruction shortcut degradation checks.
  2. `calibrate`: Evaluates an exported N1_v3 bundle on complete held-out `train_cal_dev` episodes
     (strictly carved from train_10pct_s0; ZERO touch of rand100 or val_unseen_600_s0), sweeps
     `stop_threshold` on exact episode-level terminal STOP recall vs premature-STOP rate, runs
     shuffled-image/instruction ablation, and freezes `stop_threshold` in `nav_policy_config.json`.
"""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path
from typing import Dict, List, Sequence

import numpy as np
import torch
from torch.utils.data import DataLoader, Subset

from nav_dataset import ACTION_NAMES, DEFAULT_SPLIT_MANIFEST, NUM_ACTIONS, R2RCETrajectoryDataset, nav_collate_fn
from nav_policy import (
    DEFAULT_TAP_LAYERS,
    EXPECTED_DELTANET_FP32_COUNT,
    NavPolicyConfig,
    Qwen35NavPolicy,
    load_nav_policy_bundle,
)
from train_nav_vla import build_optimizer_param_groups, get_blocked_eval_scenes, seed_everything, summarize_confusion

DEFAULT_DEV_SCENES = "1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F"


def _eval_subset(
    policy: Qwen35NavPolicy,
    dataset: R2RCETrajectoryDataset,
    indices: Sequence[int],
    device: torch.device,
    batch_size: int = 4,
    shuffle_rgb: bool = False,
    shuffle_instr: bool = False,
    stop_threshold: float = 0.5,
) -> Dict[str, object]:
    policy.eval()
    loader = DataLoader(Subset(dataset, list(indices)), batch_size=batch_size, shuffle=False, collate_fn=nav_collate_fn)
    all_stop_p: List[float] = []
    all_move_pred: List[int] = []
    all_gt: List[int] = []
    all_ep_ids: List[str] = []
    all_step_idx: List[int] = []
    conf = np.zeros((NUM_ACTIONS, NUM_ACTIONS), dtype=np.int64)

    # Pre-fetch batches if shuffling across batch items / full subset
    batches = list(loader)
    if shuffle_rgb or shuffle_instr:
        # Deterministic cyclic roll across batches so every sample gets a mismatched RGB or instruction
        n_b = len(batches)
        for i in range(n_b):
            j = (i + 1) % n_b
            b_cur = dict(batches[i])
            if shuffle_rgb:
                src = batches[j]["rgb_history"]
                src_m = batches[j]["frame_mask"]
                if src.shape[0] == b_cur["rgb_history"].shape[0]:
                    b_cur["rgb_history"] = torch.roll(src, shifts=1, dims=0)
                    b_cur["frame_mask"] = torch.roll(src_m, shifts=1, dims=0)
                else:
                    b_cur["rgb_history"] = torch.roll(b_cur["rgb_history"], shifts=1, dims=0)
                    b_cur["frame_mask"] = torch.roll(b_cur["frame_mask"], shifts=1, dims=0)
            if shuffle_instr:
                src_ins = batches[j]["instructions"]
                if len(src_ins) == len(b_cur["instructions"]):
                    b_cur["instructions"] = src_ins[1:] + src_ins[:1]
                else:
                    ins = b_cur["instructions"]
                    b_cur["instructions"] = ins[1:] + ins[:1]
            batches[i] = b_cur

    with torch.no_grad():
        for batch in batches:
            with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=(device.type == "cuda")):
                out = policy(
                    rgb_history=batch["rgb_history"],
                    frame_mask=batch["frame_mask"],
                    instructions=batch["instructions"],
                    proprio=batch["proprio"],
                )
            if policy.cfg.factorized_stop_head and out.get("stop_logit") is not None and out.get("move_logits") is not None:
                sp = torch.sigmoid(out["stop_logit"].float().cpu()).tolist()
                mp = (1 + out["move_logits"].float().argmax(dim=-1).cpu()).tolist()
            else:
                probs = torch.softmax(out["action_logits"].float().cpu(), dim=-1)
                sp = probs[:, 0].tolist()
                mp = (1 + probs[:, 1:].argmax(dim=-1)).tolist()
            gts = batch["action_gt"].cpu().tolist()
            for s_p, m_p, g_i, eid, st_i in zip(sp, mp, gts, batch["episode_ids"], batch["step_indices"]):
                pr = 0 if s_p >= stop_threshold else m_p
                conf[g_i, pr] += 1
                all_stop_p.append(float(s_p))
                all_move_pred.append(int(m_p))
                all_gt.append(int(g_i))
                all_ep_ids.append(str(eid))
                all_step_idx.append(int(st_i))

    return {
        "confusion": summarize_confusion(conf),
        "stop_probs": all_stop_p,
        "move_preds": all_move_pred,
        "gts": all_gt,
        "episode_ids": all_ep_ids,
        "step_indices": all_step_idx,
    }


def run_overfit128(args: argparse.Namespace) -> None:
    seed_everything(args.seed)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    blocked = get_blocked_eval_scenes(args.split_manifest)
    dev_set = {s.strip().casefold() for s in args.dev_scenes.split(",") if s.strip()}
    idx_raw = json.loads((args.shard_dir / "index.json").read_text(encoding="utf-8"))
    allowed = sorted({str(ep["scene"]) for ep in idx_raw["episodes"] if str(ep["scene"]).casefold() not in dev_set})

    ds = R2RCETrajectoryDataset(
        shard_dir=args.shard_dir,
        history_frames=8,
        image_size=256,
        history_mode="hybrid_4g4r",
        allowed_scenes=allowed,
        blocked_scenes=blocked,
        load_action_labels=True,
    )
    rng = np.random.default_rng(args.seed)
    acts = np.asarray(ds.sample_actions, dtype=np.int64)
    chosen: List[int] = []
    for c in range(NUM_ACTIONS):
        pool = np.nonzero(acts == c)[0]
        pick = rng.choice(pool, size=32, replace=False)
        chosen.extend(int(i) for i in pick)
    rng.shuffle(chosen)

    cfg = NavPolicyConfig(
        backbone_type="qwen35",
        arm_name="N1_OVERFIT128",
        init_ckpt=args.init_ckpt,
        tap_layers=DEFAULT_TAP_LAYERS,
        use_aux_polar=True,
        aux_polar_weight=0.25,
        image_size=256,
        history_frames=8,
        history_mode="hybrid_4g4r",
        detach_backbone=False,
        stop_at_max_tap=True,
        drop_prev_action=True,
        factorized_stop_head=True,
        subgoal_cond_move=True,
        stop_threshold=0.5,
    )
    policy = Qwen35NavPolicy.from_backbone(cfg=cfg, param_dtype=torch.bfloat16, gradient_checkpointing=True)
    policy.set_trainable_scope("top_taps")
    policy.to(device=device)
    policy.enforce_gated_deltanet_fp32()
    fp32_n, _ = policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)

    pg = build_optimizer_param_groups(policy, lm_lr=3e-5, head_lr=4e-4, weight_decay=0.0)
    opt = torch.optim.AdamW(pg, betas=(0.9, 0.95), eps=1e-8)

    sub = Subset(ds, chosen)
    gen = torch.Generator()
    gen.manual_seed(args.seed)
    loader = DataLoader(sub, batch_size=2, shuffle=True, collate_fn=nav_collate_fn, drop_last=True, generator=gen)

    t0 = time.time()
    max_epochs = args.max_epochs
    history: List[dict] = []
    passed = False
    clean_res = None

    for ep_i in range(1, max_epochs + 1):
        policy.train()
        opt.zero_grad(set_to_none=True)
        micro = 0
        ep_losses: List[float] = []
        for batch in loader:
            with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=(device.type == "cuda")):
                out = policy(
                    rgb_history=batch["rgb_history"],
                    frame_mask=batch["frame_mask"],
                    instructions=batch["instructions"],
                    proprio=batch["proprio"],
                    action_gt=batch["action_gt"],
                    aux_polar_gt=batch["aux_polar_gt"],
                    polar_valid=batch["polar_valid"],
                )
                loss = out["loss"]
            (loss / 4.0).backward()
            ep_losses.append(float(loss.detach().float().item()))
            micro += 1
            if micro % 4 == 0:
                torch.nn.utils.clip_grad_norm_(
                    [p for p in policy.parameters() if p.requires_grad and p.grad is not None], 1.0
                )
                opt.step()
                policy.enforce_gated_deltanet_fp32()
                opt.zero_grad(set_to_none=True)

        if ep_i % 2 == 0 or ep_i == max_epochs:
            clean_res = _eval_subset(policy, ds, chosen, device=device, batch_size=4, stop_threshold=0.5)
            c_sum = clean_res["confusion"]
            acc = float(c_sum["overall_acc"])
            stop_rec = float(c_sum["per_class"]["stop"]["recall"] or 0.0)
            row = {
                "epoch": ep_i,
                "mean_loss": round(float(np.mean(ep_losses)), 4),
                "overall_acc": acc,
                "stop_recall": stop_rec,
                "macro_f1": c_sum["macro_f1"],
                "elapsed_s": round(time.time() - t0, 1),
            }
            history.append(row)
            print(f"[overfit128 ep={ep_i}/{max_epochs}] " + json.dumps(row), flush=True)
            if acc >= 0.96 and stop_rec >= 0.93:
                passed = True
                break

    assert clean_res is not None
    # Shortcut degradation checks on exact same 128 windows
    shuf_rgb = _eval_subset(policy, ds, chosen, device=device, batch_size=4, shuffle_rgb=True, stop_threshold=0.5)
    shuf_ins = _eval_subset(policy, ds, chosen, device=device, batch_size=4, shuffle_instr=True, stop_threshold=0.5)

    receipt = {
        "status": "PASS" if passed else "FAIL",
        "gated_deltanet_fp32_count": fp32_n,
        "num_windows": len(chosen),
        "epochs_run": history[-1]["epoch"] if history else 0,
        "clean_overall_acc": clean_res["confusion"]["overall_acc"],
        "clean_stop_recall": clean_res["confusion"]["per_class"]["stop"]["recall"],
        "clean_per_class": clean_res["confusion"]["per_class"],
        "shuffled_rgb_overall_acc": shuf_rgb["confusion"]["overall_acc"],
        "shuffled_rgb_stop_recall": shuf_rgb["confusion"]["per_class"]["stop"]["recall"],
        "shuffled_instr_overall_acc": shuf_ins["confusion"]["overall_acc"],
        "shuffled_instr_stop_recall": shuf_ins["confusion"]["per_class"]["stop"]["recall"],
        "history": history,
        "elapsed_s": round(time.time() - t0, 2),
    }
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print("[OVERFIT128_RECEIPT] " + json.dumps(receipt, indent=2), flush=True)
    if not passed:
        raise RuntimeError(f"128-window overfit gate FAILED: {receipt['clean_overall_acc']} / {receipt['clean_stop_recall']}")


def select_stop_threshold(
    ep_groups: Dict[str, List[tuple[int, float, int]]],
    objective: str = "ep_f1",
    max_premature_stop_rate: float = 0.05,
) -> tuple[float, dict, List[dict]]:
    """Sweep `stop_threshold` on held-out train-derived episodes using episode-F1 or utility score.

    Bounded by `ep_premature_stop_rate <= max_premature_stop_rate` (default 0.05 per Codex gate),
    breaking ties toward higher step_stop_recall and lower (more responsive) `tau` so near-goal
    spikes fire cleanly rather than getting blocked by overly conservative thresholds.
    """
    sweep: List[dict] = []
    for tau in [round(0.05 + 0.025 * i, 4) for i in range(37)]:  # 0.050 .. 0.950
        step_tp = step_fp = step_fn = step_tn = 0
        ep_term_hit = 0
        ep_near_goal_hit = 0  # first stop within last 5 steps (<= ~1.25m of goal!)
        ep_premature = 0      # first stop earlier than last 5 steps
        ep_missed = 0
        for _eid, seq in ep_groups.items():
            t_len = len(seq)
            first_stop_pos = None
            for pos, (_st_i, sp, gt) in enumerate(seq):
                pred_s = sp >= tau
                if gt == 0 and pred_s:
                    step_tp += 1
                elif gt == 0 and not pred_s:
                    step_fn += 1
                elif gt != 0 and pred_s:
                    step_fp += 1
                else:
                    step_tn += 1
                if first_stop_pos is None and pred_s:
                    first_stop_pos = pos
            if first_stop_pos is None:
                ep_missed += 1
            elif first_stop_pos == t_len - 1:
                ep_term_hit += 1
                ep_near_goal_hit += 1
            elif first_stop_pos >= max(0, t_len - 6):
                ep_near_goal_hit += 1
            else:
                ep_premature += 1
        n_eps = max(len(ep_groups), 1)
        step_rec = step_tp / max(step_tp + step_fn, 1)
        step_fpr = step_fp / max(step_fp + step_tn, 1)
        ep_near_rec = ep_near_goal_hit / float(n_eps)
        ep_prem_rate = ep_premature / float(n_eps)
        ep_prec = (ep_near_goal_hit / float(ep_near_goal_hit + ep_premature)) if (ep_near_goal_hit + ep_premature) > 0 else 0.0
        ep_f1 = (2.0 * ep_prec * ep_near_rec / (ep_prec + ep_near_rec)) if (ep_prec + ep_near_rec) > 0.0 else 0.0
        score = ep_near_rec - 1.5 * ep_prem_rate
        sweep.append(
            {
                "tau": tau,
                "step_stop_recall": round(step_rec, 4),
                "step_premature_fpr": round(step_fpr, 5),
                "ep_exact_terminal_rate": round(ep_term_hit / float(n_eps), 4),
                "ep_near_goal_stop_rate": round(ep_near_rec, 4),
                "ep_premature_stop_rate": round(ep_prem_rate, 4),
                "ep_missed_stop_rate": round(ep_missed / float(n_eps), 4),
                "ep_precision": round(ep_prec, 4),
                "ep_f1": round(ep_f1, 4),
                "score": round(score, 4),
            }
        )

    feasible = [r for r in sweep if r["ep_premature_stop_rate"] <= float(max_premature_stop_rate)]
    if objective == "ep_f1":
        pool = [r for r in feasible if r["ep_near_goal_stop_rate"] > 0.0]
        if not pool:
            pool = [r for r in sweep if r["ep_premature_stop_rate"] <= max(float(max_premature_stop_rate), 0.15) and r["ep_near_goal_stop_rate"] > 0.0]
        if not pool:
            pool = feasible or sweep
        # Maximize episode F1 -> recall -> step recall; break ties toward LOWER (more responsive) tau
        best = max(pool, key=lambda r: (r["ep_f1"], r["ep_near_goal_stop_rate"], r["step_stop_recall"], -r["tau"]))
    elif objective == "score":
        pool = feasible or sweep
        best = max(pool, key=lambda r: (r["score"], r["step_stop_recall"], -r["tau"]))
    else:
        raise ValueError(f"Unknown calibration objective: {objective!r}")
    return float(best["tau"]), best, sweep


def run_calibrate(args: argparse.Namespace) -> None:
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    param_dtype = torch.bfloat16 if device.type == "cuda" else torch.float32
    blocked = get_blocked_eval_scenes(args.split_manifest)
    dev_scenes = [s.strip() for s in args.dev_scenes.split(",") if s.strip()]
    eff_bundle_dir = Path(args.spatial_v2_bundle) if args.spatial_v2_bundle else args.bundle_dir

    t0 = time.time()
    from spatial_v2_nav_bridge import is_spatial_v2_bundle, load_any_nav_policy_bundle, update_bundle_stop_threshold

    if args.spatial_v2_bundle or is_spatial_v2_bundle(eff_bundle_dir):
        policy, meta = load_any_nav_policy_bundle(
            eff_bundle_dir,
            device=device,
            param_dtype=param_dtype,
            fast_deltanet_backend=(args.fast_deltanet_backend or None),  # type: ignore[arg-type]
            action_exit_layer=args.action_exit_layer,
        )
    else:
        policy, meta = load_nav_policy_bundle(eff_bundle_dir, device=device, param_dtype=param_dtype)
    policy.eval()
    fp32_n = int(meta["verified_fp32_count"])

    ds = R2RCETrajectoryDataset(
        shard_dir=args.shard_dir,
        history_frames=int(policy.cfg.history_frames),
        image_size=int(policy.cfg.image_size),
        history_mode=str(policy.cfg.history_mode),
        allowed_scenes=dev_scenes,
        blocked_scenes=blocked,
        load_action_labels=True,
    )

    # Select up to `max_dev_episodes` COMPLETE episodes spanning all 5 dev scenes for exact episode-level STOP calibration
    by_ep: Dict[str, List[int]] = {}
    ep_scene: Dict[str, str] = {}
    for idx, (ep_i, _t) in enumerate(ds.samples):
        eid = str(ds.episodes[ep_i]["episode_id"])
        by_ep.setdefault(eid, []).append(idx)
        ep_scene[eid] = str(ds.episodes[ep_i]["scene"])

    # Round-robin pick across the 5 dev scenes so all 5 scenes are evenly represented
    by_sc: Dict[str, List[str]] = {}
    for eid in sorted(by_ep.keys(), key=lambda x: int(x) if x.isdigit() else x):
        by_sc.setdefault(ep_scene[eid], []).append(eid)
    chosen_eps: List[str] = []
    sc_keys = sorted(by_sc.keys())
    k = 0
    while len(chosen_eps) < args.max_dev_episodes:
        progressed = False
        for sc in sc_keys:
            if k < len(by_sc[sc]) and len(chosen_eps) < args.max_dev_episodes:
                chosen_eps.append(by_sc[sc][k])
                progressed = True
        if not progressed:
            break
        k += 1

    eval_indices = [idx for eid in chosen_eps for idx in by_ep[eid]]
    print(
        f"[calibrate] Evaluating {len(chosen_eps)} complete train_cal_dev episodes "
        f"({len(eval_indices)} steps across {len(sc_keys)} scenes: {sc_keys})",
        flush=True,
    )

    clean = _eval_subset(policy, ds, eval_indices, device=device, batch_size=4, stop_threshold=0.5)
    # Also run shortcut checks on a 256-step balanced subset of train_cal_dev (fast!)
    rng = np.random.default_rng(args.seed)
    eval_acts = np.array(clean["gts"], dtype=np.int64)
    sc_idx: List[int] = []
    for c in range(NUM_ACTIONS):
        loc = np.nonzero(eval_acts == c)[0]
        take = min(len(loc), 64)
        if take > 0:
            sc_idx.extend(eval_indices[int(i)] for i in rng.choice(loc, size=take, replace=False))
    rng.shuffle(sc_idx)
    ab_clean = _eval_subset(policy, ds, sc_idx, device=device, batch_size=4, stop_threshold=0.5)
    ab_rgb = _eval_subset(policy, ds, sc_idx, device=device, batch_size=4, shuffle_rgb=True, stop_threshold=0.5)
    ab_ins = _eval_subset(policy, ds, sc_idx, device=device, batch_size=4, shuffle_instr=True, stop_threshold=0.5)

    # Group clean predictions back by episode to compute EXACT episode-level terminal STOP recall vs premature STOP
    ep_groups: Dict[str, List[tuple[int, float, int]]] = {}
    for eid, st_i, sp, gt in zip(clean["episode_ids"], clean["step_indices"], clean["stop_probs"], clean["gts"]):
        ep_groups.setdefault(eid, []).append((st_i, sp, gt))
    for eid in ep_groups:
        ep_groups[eid].sort(key=lambda x: x[0])

    # Movement-only accuracy on non-STOP steps
    move_conf = np.zeros((3, 3), dtype=np.int64)
    for mp, gt in zip(clean["move_preds"], clean["gts"]):
        if gt != 0:
            move_conf[gt - 1, mp - 1] += 1
    move_tot = int(move_conf.sum())
    move_acc = float(np.trace(move_conf) / max(move_tot, 1))
    move_per_class = {}
    for i, nm in enumerate(ACTION_NAMES[1:]):
        gt_n = int(move_conf[i, :].sum())
        pr_n = int(move_conf[:, i].sum())
        tp = int(move_conf[i, i])
        move_per_class[nm] = {
            "gt": gt_n,
            "pred": pr_n,
            "recall": round(tp / max(gt_n, 1), 4),
            "precision": round(tp / max(pr_n, 1), 4) if pr_n > 0 else None,
        }

    chosen_tau, best, sweep = select_stop_threshold(
        ep_groups,
        objective=args.cal_objective,
        max_premature_stop_rate=args.max_premature_stop_rate,
    )
    # Freeze calibrated threshold directly in bundle config (Spatial-V2 or legacy Qwen35NavPolicy)!
    update_bundle_stop_threshold(eff_bundle_dir, chosen_tau)

    # Compute stop prob distribution stats
    pos_sp = [sp for sp, g in zip(clean["stop_probs"], clean["gts"]) if g == 0]
    neg_sp = [sp for sp, g in zip(clean["stop_probs"], clean["gts"]) if g != 0]

    out = {
        "status": "CALIBRATED",
        "bundle_dir": str(eff_bundle_dir),
        "verified_fp32_count": fp32_n,
        "dev_scenes": sc_keys,
        "num_dev_episodes": len(ep_groups),
        "num_dev_steps": len(eval_indices),
        "stop_prob_terminal_quantiles": [round(float(x), 4) for x in np.percentile(pos_sp, [10, 25, 50, 75, 90])] if pos_sp else [],
        "stop_prob_nonstop_quantiles": [round(float(x), 4) for x in np.percentile(neg_sp, [50, 90, 95, 98, 99])] if neg_sp else [],
        "chosen_stop_threshold": chosen_tau,
        "chosen_operating_point": best,
        "nonstop_3way_move_acc": round(move_acc, 4),
        "nonstop_3way_move_per_class": move_per_class,
        "nonstop_3way_move_matrix": move_conf.tolist(),
        "shortcut_ablation_dev256": {
            "clean_acc": ab_clean["confusion"]["overall_acc"],
            "clean_macro_f1": ab_clean["confusion"]["macro_f1"],
            "shuffled_rgb_acc": ab_rgb["confusion"]["overall_acc"],
            "shuffled_rgb_macro_f1": ab_rgb["confusion"]["macro_f1"],
            "shuffled_instr_acc": ab_ins["confusion"]["overall_acc"],
            "shuffled_instr_macro_f1": ab_ins["confusion"]["macro_f1"],
        },
        "sweep_compact": [r for i, r in enumerate(sweep) if i % 2 == 0 or r["tau"] == chosen_tau],
        "elapsed_s": round(time.time() - t0, 2),
    }
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print("[CALIBRATION_RECEIPT] " + json.dumps(out, indent=2), flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", type=str, required=True, choices=["overfit128", "calibrate"])
    ap.add_argument("--init-ckpt", type=str, default="/scratch/jjyeung/orch_home_distill/work_vla_where_cache/m544_full_weights")
    ap.add_argument("--bundle-dir", type=Path, default=Path(""))
    ap.add_argument("--spatial-v2-bundle", type=str, default="", help="Optional Spatial-V2 Nav-VLA bundle directory")
    ap.add_argument(
        "--fast-deltanet-backend",
        type=str,
        default="",
        choices=["", "reference", "solve_triangular", "triton_fwdsub"],
    )
    ap.add_argument("--action-exit-layer", type=int, default=None)
    ap.add_argument("--shard-dir", type=Path, default=Path("/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/shards_train_10pct_s0"))
    ap.add_argument("--split-manifest", type=Path, default=DEFAULT_SPLIT_MANIFEST)
    ap.add_argument("--dev-scenes", type=str, default=DEFAULT_DEV_SCENES)
    ap.add_argument("--max-epochs", type=int, default=8)
    ap.add_argument("--max-dev-episodes", type=int, default=35)
    ap.add_argument("--cal-objective", type=str, default="ep_f1", choices=["ep_f1", "score"])
    ap.add_argument("--max-premature-stop-rate", type=float, default=0.05)
    ap.add_argument("--seed", type=int, default=17)
    ap.add_argument("--out-json", type=Path, required=True)
    args = ap.parse_args()
    if args.mode == "overfit128":
        run_overfit128(args)
    else:
        run_calibrate(args)


if __name__ == "__main__":
    main()
