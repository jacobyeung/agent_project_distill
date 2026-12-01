"""Summarise navx_headprobe_metrics.json against the criteria stated in reports/nav_exploration_plan.md before the run.
Usage: python -I -B summarize_headprobe.py <navx_headprobe_metrics.json>
"""
import json
import sys

m = json.load(open(sys.argv[1]))


def f(x, nd=3):
    return "n/a" if x is None else (f"{x:.{nd}f}" if isinstance(x, (int, float)) else str(x))


print("stream  head    steps | init  cont  term  all | turnAUC predTurn/expTurn side | swapSame init/all | "
      "near1m true/trunc walkOnly true/trunc rho(p,walked) true/trunc")
for mode, st in m["streams"].items():
    for hn, r in st.items():
        if not isinstance(r, dict) or "move_acc" not in r:
            continue
        a = r["move_acc"]
        print(f"{mode:7s} {hn:7s} {st.get('train_steps_done', 0):5d} | {f(a.get('init'), 2)} {f(a.get('cont'), 2)} {f(a.get('term'), 2)} "
              f"{f(a.get('all'), 2)} | {f(r['prevF_turn_auroc'])} {f(r['prevF_pred_turn_rate'], 2)}/{f(r['prevF_expert_turn_rate'], 2)} "
              f"{f(r['init_side_acc'], 2)} | {f(r['swap_same_move'].get('init'))}/{f(r['swap_same_move'].get('all'))} | "
              f"{f(r['stop_true']['auroc_near1m'])}/{f(r['stop_trunc']['auroc_near1m'])} "
              f"{f(r['stop_true']['walked_only_auroc_near1m'])}/{f(r['stop_trunc']['walked_only_auroc_near1m'])} "
              f"{f(r['stop_true']['spearman_pstop_walked_nonstop'])}/{f(r['stop_trunc']['spearman_pstop_walked_nonstop'])}")

print("\nPre-stated criteria (plan section 2):")
for mode, st in m["streams"].items():
    for hn, r in st.items():
        if not isinstance(r, dict) or "move_acc" not in r or hn == "v4orig":
            continue
        a = r["move_acc"]
        ratio = (r["prevF_pred_turn_rate"] / r["prevF_expert_turn_rate"]) if r["prevF_expert_turn_rate"] else None
        rank1 = (a.get("init", 0) >= 0.25 and a.get("cont", 0) >= 0.80 and ratio is not None and 0.5 <= ratio <= 1.5)
        kill1 = a.get("init", 0) <= 0.15
        swap_ok = r["swap_same_move"].get("init") is not None and (1 - r["swap_same_move"]["init"]) >= 0.10
        st_t, st_r = r["stop_true"], r["stop_trunc"]
        rho = st_r["spearman_pstop_walked_nonstop"]
        rank3 = (st_r["auroc_near1m"] or 0) >= 0.80 and (st_t["auroc_near1m"] or 0) >= 0.85 and rho is not None and abs(rho) <= 0.2
        kill3 = (st_r["auroc_near1m"] or 0) < 0.70
        print(f"{mode:7s} {hn:4s}: copycat bar {'PASS' if rank1 else ('KILL' if kill1 else 'between')} "
              f"(init {f(a.get('init'), 2)}, cont {f(a.get('cont'), 2)}, turn-rate ratio {f(ratio, 2)}) | "
              f"instruction bar {'PASS' if swap_ok else 'no'} | odometer bar {'PASS' if rank3 else ('KILL' if kill3 else 'between')} "
              f"(trunc near1m {f(st_r['auroc_near1m'])}, true {f(st_t['auroc_near1m'])}, rho {f(rho)})")
ts = m.get("tap_sensitivity")
if ts:
    print("\nTap sensitivity to the instruction (median relative change; frame tokens vs last text token):")
    for k, v in ts.items():
        if isinstance(v, dict) and "frames" in v:
            print(f"  {k}: " + "; ".join(f"{t}: frame {v[t]['frame_rel_change']['median']:.3f} pooled-cos "
                                         f"{v[t]['frame_pool_cos']['median']:.4f} text-last {v[t]['text_last_rel_change']['median']:.3f}"
                                         for t in v if t.startswith('tap')))
        else:
            print(f"  {k}: {v}")
if m.get("tap_sensitivity_error"):
    print("tap phase error:", m["tap_sensitivity_error"])
print("elapsed_s", m.get("elapsed_s"))
print("\nMatched-branch instruction test (fraction of instances; chance 0.5 for 'moves toward'):")
for mode, st in m["streams"].items():
    for hn, r in (st.get("branch_test") or {}).items():
        print(f"  {mode:7s} {hn:7s} n={r['n']} subgoal moves toward other branch {r['subgoal_moves_toward_other_branch']:.3f} | "
              f"own instr -> own branch {r['own_instruction_points_to_own_branch']:.3f} | swapped instr -> other branch "
              f"{r['swapped_instruction_points_to_other_branch']:.3f} | turn logit toward other side {r['turn_logit_moves_toward_other_side']:.3f}")
print("\nStatic recent frames (hybrid stream; same anchors and frame count, no visible motion) vs true history:")
for hn, r in m["streams"].get("hybrid", {}).items():
    if isinstance(r, dict) and "static_recent" in r:
        sr = r["static_recent"]
        print(f"  {hn:7s} true: init {f(r['move_acc'].get('init'), 2)} cont {f(r['move_acc'].get('cont'), 2)} turn-after-F {f(r['prevF_pred_turn_rate'], 2)} "
              f"AUROC {f(r['prevF_turn_auroc'])} | static: init {f(sr['move_acc'].get('init'), 2)} cont {f(sr['move_acc'].get('cont'), 2)} "
              f"turn-after-F {f(sr['prevF_pred_turn_rate'], 2)} AUROC {f(sr['prevF_turn_auroc'])}")
