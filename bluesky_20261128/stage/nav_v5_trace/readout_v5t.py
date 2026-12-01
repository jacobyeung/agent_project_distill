"""nav_v5t read-out: the fine-tuned (step-300) train_cal_dev traces against logs/nav_v5/pass_criteria.txt.

A wrapper around stage/nav_v5/readout/nav_v5_readout.py (unchanged; its load / readout / verdict compute every number
below). Adds: one line per pass criterion with value and PASS / FAIL, the no-model walk rule on the same trajectories,
the blank-ended episode count (nav_v5t trace rule), each job's parity record, and the paired comparison against the
step-1250 reference on the same episodes (wins / losses / ties of the model's own-rule success, and a paired bootstrap
95% interval of the success difference: 10,000 resamples of episodes, numpy default_rng(0)).

Usage:
  python -I -B readout_v5t.py --trace <dir or episodes.jsonl> [...] [--reference <episodes.jsonl> ...] [--json out]
A trace directory holds episodes.jsonl and, when downloaded, summary.json (parity and blank-end records).
Default reference: the step-1250 corrected-frame traces of positions 0-55
(logs/nav_explore/results/x1250_pos0_55/episodes_union.jsonl) plus positions 56-83 when
logs/nav_explore/results/x1250_all84/episodes_union.jsonl or logs/nav_v5_trace/ref/t3/episodes.jsonl exists.
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import numpy as np

ROOT = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
sys.path.insert(0, str(ROOT / "stage/nav_v5/readout"))
import nav_v5_readout as base  # noqa: E402  (the existing read-out, unchanged)

EVAL_SRC = ROOT / "stage/nav_v5/code/work_nav_e2e_vla/eval_nav_closed_loop.py"  # v5b tree, read only for the 84 ids
PASS_CRITERIA = ROOT / "logs/nav_v5/pass_criteria.txt"
PASS_CRITERIA_SHA256 = "9819cc90f629874503c4fc4025488e9ea2a167fe47cf5aa7d0f92d36006416df"
REF_0_55 = ROOT / "logs/nav_explore/results/x1250_pos0_55/episodes_union.jsonl"
REF_ALL84 = ROOT / "logs/nav_explore/results/x1250_all84/episodes_union.jsonl"
REF_T3_LOCAL = ROOT / "logs/nav_v5_trace/ref/t3/episodes.jsonl"
N_BOOT = 10000
BOOT_SEED = 0
BLANK_FLAG = "trace_blank_end_last_valid_step"


def frozen_ids() -> List[str]:
    tree = ast.parse(EVAL_SRC.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "TRAIN_CAL_DEV_EPISODE_ID_ORDER" for t in node.targets):
            ids = [str(x) for x in ast.literal_eval(node.value)]
            assert len(ids) == 84 and len(set(ids)) == 84
            return ids
    raise SystemExit("TRAIN_CAL_DEV_EPISODE_ID_ORDER not found")


def trace_files(items: Sequence[str]) -> List[Path]:
    out = []
    for it in items:
        p = Path(it)
        out.append(p / "episodes.jsonl" if p.is_dir() else p)
    return out


def fmt(x, nd=3):
    if x is None:
        return "n/a"
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def collision_blocked_share(rows: Sequence[dict]) -> Optional[float]:
    """Blocked share from the per-row counts (collisions / forward_steps; same rule: a forward moving < 0.125 m), for
    traces made before the per-step v5 records existed (the step-1250 reference)."""
    def _n(x):
        return isinstance(x, int) and not isinstance(x, bool) and x >= 0
    if not rows or not all(_n(r.get("collisions")) and _n(r.get("forward_steps")) for r in rows):
        return None  # any missing / null / malformed count: no fallback value
    fwd = sum(int(r["forward_steps"]) for r in rows)
    col = sum(int(r["collisions"]) for r in rows)
    return (col / fwd) if fwd else None


def null_prediction_steps(rows: Sequence[dict]) -> Dict[str, int]:
    """Traced steps without a STOP probability or a remaining-distance prediction (each would silently drop a
    possible STOP and an AUROC / Spearman observation)."""
    return {"p_stop": sum(1 for r in rows for t in r["stop_trace"] if t[1] is None),
            "pred_rem": sum(1 for r in rows for t in r["stop_trace"] if t[2] is None)}


def criteria_lines(m: Dict[str, object], v: Dict[str, object]) -> List[str]:
    vals = {
        "SR >= 10/84": f"{m['SR_own_rule']}/{m['n_episodes']}",
        "AUROC(p_stop, goal < 1 m) >= 0.80": fmt(m["auroc_pstop_goal_lt_1m"]),
        "Spearman(pred rem, goal dist) >= 0.5": fmt(m["spearman_predrem_vs_goal_dist"]),
        "median goal distance at STOP < 3 m": f"{fmt(m['median_goal_dist_at_stop_m'], 2)} m (n stops {m['n_stops']})",
        "blocked share of forwards <= 25%": fmt(m["blocked_share_of_forwards"]),
        "SR beats walk-8.76-m rule by >= 5 episodes": f"{m['model_minus_rule_episodes']:+d} ({m['SR_own_rule']} vs {m['no_model_rule_SR']})",
    }
    out = []
    partial = not v["population_complete_84"]
    for name, res in v["criteria"].items():
        tag = "PASS" if res is True else ("FAIL" if res is False else "N/A (input lacks the field)")
        if partial and res is not None:
            tag = f"(partial {m['n_episodes']}/84, no decision) {tag.lower()}"
        out.append(f"  {tag:4s}  {name:44s} value {vals[name]}")
    return out


def paired(cand: Dict[str, dict], ref: Dict[str, dict], ids: Sequence[str]) -> Dict[str, object]:
    c = np.asarray([int(cand[e]["model"]) for e in ids], dtype=np.float64)
    r = np.asarray([int(ref[e]["model"]) for e in ids], dtype=np.float64)
    d = c - r
    n = len(ids)
    rng = np.random.default_rng(BOOT_SEED)
    idx = rng.integers(0, n, size=(N_BOOT, n)) if n else np.zeros((0, 0), dtype=np.int64)
    boot = d[idx].mean(axis=1) if n else np.zeros(0)
    lo, hi = (float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5))) if n else (None, None)
    return {
        "n_paired": n, "candidate_successes": int(c.sum()), "reference_successes": int(r.sum()),
        "wins": int(((c == 1) & (r == 0)).sum()), "losses": int(((c == 0) & (r == 1)).sum()),
        "ties_both_success": int(((c == 1) & (r == 1)).sum()), "ties_both_fail": int(((c == 0) & (r == 0)).sum()),
        "success_diff_frac": float(d.mean()) if n else None,
        "bootstrap_ci95_frac": [lo, hi], "bootstrap": {"resamples": N_BOOT, "seed": BOOT_SEED, "rng": "numpy default_rng"},
    }


def main(argv: Optional[Sequence[str]] = None) -> Dict[str, object]:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trace", nargs="+", required=True)
    ap.add_argument("--reference", nargs="*", default=None)
    ap.add_argument("--json", default="")
    a = ap.parse_args(argv)

    import hashlib
    pc_sha = hashlib.sha256(PASS_CRITERIA.read_bytes()).hexdigest()
    if pc_sha != PASS_CRITERIA_SHA256:
        raise SystemExit(f"pass_criteria.txt sha256 {pc_sha} != the fixed {PASS_CRITERIA_SHA256}")
    order = frozen_ids()
    pos = {e: i for i, e in enumerate(order)}
    out: Dict[str, object] = {"pass_criteria_sha256": pc_sha}

    files = trace_files(a.trace)
    rows = base.load([str(f) for f in files])
    foreign = sorted({str(r["episode_id"]) for r in rows} - set(order))
    if foreign:
        raise SystemExit(f"episodes outside the frozen 84 train_cal_dev ids: {foreign[:10]}")
    ids = sorted((str(r["episode_id"]) for r in rows), key=pos.get)
    m = base.readout(rows)
    v = base.verdict(m)
    out["candidate"] = {k: x for k, x in m.items() if k != "per_episode"}
    out["verdict"] = v

    print(f"== nav_v5 read-out (criteria {PASS_CRITERIA.name}, sha256 {pc_sha[:12]}...; numbers from nav_v5_readout.py)")
    print(f"candidate: {len(files)} trace file(s), {m['n_episodes']} episodes "
          f"({'the full 84' if v['population_complete_84'] else 'INCOMPLETE: ' + str(84 - m['n_episodes']) + ' of 84 missing'})")
    for f in files:
        sp = f.parent / "summary.json"
        if sp.is_file():
            s = json.loads(sp.read_text(encoding="utf-8"))
            for p in s.get("parity_checks") or []:
                p = p or {}
                print(f"  parity {f.parent.name}: pass={p.get('pass')} frames={p.get('frames')} episodes={p.get('episodes')} "
                      f"move agreement {p.get('move_agreement')} (bar {(p.get('thresholds') or {}).get('move_agreement')}) "
                      f"PSNR {p.get('psnr_median_db')} dB")
            print(f"  summary {f.parent.name}: blank-ended episodes {s.get('trace_blank_end_count')} "
                  f"{s.get('trace_blank_end_episodes')}; blank frames seen {s.get('blank_frames_seen')}; bundle {s.get('bundle_dir')}")
    fail_rule = v["explicit_fail (SR <= 5/84 or AUROC < 0.70)"]
    nulls = null_prediction_steps(rows)
    out["null_prediction_steps"] = nulls
    invalid = bool(nulls["p_stop"] or nulls["pred_rem"])
    if invalid:  # no criterion is decided on input with missing per-step predictions
        v["all_pass"] = False
        v["explicit_fail (SR <= 5/84 or AUROC < 0.70)"] = False
        v["invalid_input_missing_predictions"] = True
    zero_p = sum(1 for r in rows for t in r["stop_trace"] if t[1] is not None and float(t[1]) == 0.0)
    out["exact_zero_p_stop_steps"] = zero_p
    print("pass criteria:")
    for ln in criteria_lines(m, v):
        print(("  (INVALID INPUT, no decision) " + ln.strip()) if invalid else ln)
    if zero_p:
        print(f"WARNING: {zero_p} traced steps carry p_stop exactly 0.0 (the evaluator writes 0.0 when the worker returns no "
              f"STOP probability); check the job log before reading the criteria")
    if invalid:
        print(f"INVALID INPUT: {nulls['p_stop']} traced steps lack p_stop and {nulls['pred_rem']} lack the remaining-distance "
              f"prediction; the criteria would silently skip them, so no verdict is given")
        verdict = "INVALID INPUT (missing per-step predictions: no verdict)"
    elif not v["population_complete_84"]:
        verdict = "INCOMPLETE (fewer than 84 episodes: no verdict)"
    elif v["all_pass"]:
        verdict = "PASS (all six criteria)"
    elif fail_rule:
        verdict = "FAIL (SR <= 5/84 or AUROC < 0.70)"
    else:
        verdict = "NEITHER PASS NOR FAIL (some criteria missed; the explicit fail rule not met)"
    out["verdict_line"] = verdict
    print(f"verdict: {verdict}")
    nmr = m["no_model_rule_SR"]
    print(f"no-model rule (STOP at the first step with >= {base.WALK_M} m walked, success < {base.RADIUS_M} m), same "
          f"trajectories: {nmr}/{m['n_episodes']}; model {m['SR_own_rule']}/{m['n_episodes']} (difference {m['model_minus_rule_episodes']:+d})")
    blank = [str(r["episode_id"]) for r in rows if r.get(BLANK_FLAG) is not None]
    out["blank_ended_episodes"] = blank
    print(f"blank-ended episodes (trace ended at the last valid step by an all-black frame; scored on the trace so far): "
          f"{len(blank)} {blank}")

    # Paired comparison against the step-1250 reference on the same episodes.
    if a.reference is None:
        refs = [REF_ALL84] if REF_ALL84.is_file() else [REF_0_55] + ([REF_T3_LOCAL] if REF_T3_LOCAL.is_file() else [])
    else:
        refs = [Path(x) for x in a.reference]
    ref_rows = base.load([str(f) for f in refs])
    rm = base.readout(ref_rows)
    if rm["blocked_share_of_forwards"] is None:
        rm["blocked_share_of_forwards_from_row_counts"] = collision_blocked_share(ref_rows)
    ref_ids = {str(r["episode_id"]) for r in ref_rows}
    common = [e for e in ids if e in ref_ids]
    missing_pos = [pos[e] for e in ids if e not in ref_ids]
    out["reference_files"] = [str(f) for f in refs]
    out["reference"] = {k: x for k, x in rm.items() if k != "per_episode"}
    print(f"reference (step 1250, corrected frames): {len(ref_rows)} episodes from {[str(f) for f in refs]}")
    print(f"  reference SR {rm['SR_own_rule']}/{rm['n_episodes']}, walk rule {rm['no_model_rule_SR']}/{rm['n_episodes']}, "
          f"AUROC {fmt(rm['auroc_pstop_goal_lt_1m'])}, Spearman {fmt(rm['spearman_predrem_vs_goal_dist'])}, "
          f"median d@STOP {fmt(rm['median_goal_dist_at_stop_m'], 2)} m, blocked/fwd "
          f"{fmt(rm['blocked_share_of_forwards']) if rm['blocked_share_of_forwards'] is not None else fmt(rm.get('blocked_share_of_forwards_from_row_counts')) + ' (from row collision counts)'}")
    if missing_pos:
        lo_p, hi_p = min(missing_pos), max(missing_pos)
        print(f"REFERENCE INCOMPLETE: no step-1250 reference for {len(missing_pos)} candidate episodes (positions "
              f"{lo_p}-{hi_p}); paired on the {len(common)} episodes available")
    pr = paired(m["per_episode"], rm["per_episode"], common)
    pr["reference_missing_positions"] = missing_pos
    out["paired_vs_step1250"] = pr
    ci = pr["bootstrap_ci95_frac"]
    n = pr["n_paired"]
    if n:
        print(f"paired vs step 1250 on {n} episodes (model's own rule): candidate {pr['candidate_successes']}, reference "
              f"{pr['reference_successes']}; wins {pr['wins']}, losses {pr['losses']}, ties {pr['ties_both_success'] + pr['ties_both_fail']} "
              f"({pr['ties_both_success']} both succeed, {pr['ties_both_fail']} both fail); success difference "
              f"{pr['success_diff_frac']:+.4f} ({pr['success_diff_frac'] * n:+.1f} episodes), paired bootstrap 95% interval "
              f"[{ci[0]:+.4f}, {ci[1]:+.4f}] ([{ci[0] * n:+.1f}, {ci[1] * n:+.1f}] episodes; {N_BOOT} resamples, seed {BOOT_SEED})")
    else:
        print("paired vs step 1250: no common episodes")
    print("(the paired comparison is reported beside the criteria; pass_criteria.txt sets no bar on it)")
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    return out


if __name__ == "__main__":
    main()
