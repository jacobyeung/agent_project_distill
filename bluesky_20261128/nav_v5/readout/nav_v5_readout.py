"""nav_v5 read-out: the pre-registered pass criteria (logs/nav_v5/pass_criteria.txt, copied from
reports/debug_nav_v4_closed_loop.md line 198) on a train_cal_dev STOP trace, beside the no-model rule.

Input: one or more episodes.jsonl files of STOP-suppressed traces (TRACE_STOP_CURVE=1) whose union is the 84 episodes
(or a paired subset); optional --baseline for the step-1250 bundle traced under the same corrected evaluator.
Definitions (as in the diagnosis):
  SR            the bundle's own rule: STOP at the first traced step with p_stop >= 0.5; success = goal distance < 3 m
  AUROC         p_stop over every traced step, positive = goal distance < 1 m
  Spearman      predicted remaining distance vs true goal distance over every traced step
  STOP distance median goal distance at the rule's STOP step (episodes that stop)
  blocked share blocked forwards / forwards over the full traced trajectories (v5 per-step record)
  no-model rule STOP at the first step with >= 8.76 m walked (median training path length)
Usage: python nav_v5_readout.py --trace a/episodes.jsonl [b/episodes.jsonl ...] [--baseline c.jsonl ...] [--json out]
"""
from __future__ import annotations

import argparse
import json
import math
from typing import Dict, List, Optional, Sequence

import numpy as np

WALK_M = 8.76
RADIUS_M = 3.0
TAU = 0.5


def auroc(scores: Sequence[float], labels: Sequence[bool]) -> Optional[float]:
    sc = np.asarray(scores, dtype=np.float64)
    lb = np.asarray(labels, dtype=np.bool_)
    n_pos, n_neg = int(lb.sum()), int((~lb).sum())
    if n_pos == 0 or n_neg == 0:
        return None
    order = np.argsort(sc, kind="mergesort")
    ranks = np.empty(sc.size, dtype=np.float64)
    s = sc[order]
    i = 0
    while i < s.size:
        j = i
        while j + 1 < s.size and s[j + 1] == s[i]:
            j += 1
        ranks[order[i:j + 1]] = 0.5 * (i + j) + 1.0
        i = j + 1
    return float((ranks[lb].sum() - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg))


def _rank(x: np.ndarray) -> np.ndarray:
    order = np.argsort(x, kind="mergesort")
    r = np.empty(x.size, dtype=np.float64)
    s = x[order]
    i = 0
    while i < s.size:
        j = i
        while j + 1 < s.size and s[j + 1] == s[i]:
            j += 1
        r[order[i:j + 1]] = 0.5 * (i + j)
        i = j + 1
    return r


def spearman(a: Sequence[float], b: Sequence[float]) -> Optional[float]:
    x, y = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    if x.size < 3:
        return None
    rx, ry = _rank(x), _rank(y)
    rx, ry = rx - rx.mean(), ry - ry.mean()
    den = math.sqrt(float((rx * rx).sum() * (ry * ry).sum()))
    return float((rx * ry).sum() / den) if den > 0 else None


def load(paths: Sequence[str]) -> List[dict]:
    rows, seen = [], set()
    for p in paths:
        for ln in open(p, encoding="utf-8"):
            if ln.strip():
                r = json.loads(ln)
                if r["episode_id"] in seen:
                    raise SystemExit(f"duplicate episode {r['episode_id']} in {p}")
                if not isinstance(r.get("stop_trace"), list):
                    raise SystemExit(f"episode {r['episode_id']} has no stop_trace (need TRACE_STOP_CURVE=1)")
                seen.add(r["episode_id"])
                rows.append(r)
    return rows


def readout(rows: List[dict]) -> Dict[str, object]:
    succ = rule_succ = 0
    stop_d, ps, lab, rem, dist = [], [], [], [], []
    fwd = blocked = 0
    have_blocked = all("v5_blocked_forward" in r and "v5_actions" in r for r in rows)
    per_ep = {}
    for r in rows:
        tr = r["stop_trace"]
        k = next((i for i, t in enumerate(tr) if t[1] is not None and float(t[1]) >= TAU), None)
        ok = k is not None and float(tr[k][3]) < RADIUS_M
        succ += int(ok)
        if k is not None:
            stop_d.append(float(tr[k][3]))
        kr = next((i for i, t in enumerate(tr) if float(t[4]) >= WALK_M), None)
        rok = kr is not None and float(tr[kr][3]) < RADIUS_M
        rule_succ += int(rok)
        per_ep[r["episode_id"]] = {"model": bool(ok), "rule": bool(rok)}
        for t in tr:
            if t[1] is not None:
                ps.append(float(t[1]))
                lab.append(float(t[3]) < 1.0)
            if t[2] is not None:
                rem.append(float(t[2]))
                dist.append(float(t[3]))
        if have_blocked:
            acts, bl = r["v5_actions"], r["v5_blocked_forward"]
            fwd += sum(1 for a in acts if a == 1)
            blocked += sum(int(b) for b in bl)
    n = len(rows)
    return {
        "n_episodes": n,
        "SR_own_rule": succ, "SR_own_rule_frac": succ / n if n else None,
        "auroc_pstop_goal_lt_1m": auroc(ps, lab),
        "spearman_predrem_vs_goal_dist": spearman(rem, dist),
        "median_goal_dist_at_stop_m": float(np.median(stop_d)) if stop_d else None, "n_stops": len(stop_d),
        "blocked_share_of_forwards": (blocked / fwd) if (have_blocked and fwd) else None,
        "no_model_rule_SR": rule_succ, "model_minus_rule_episodes": succ - rule_succ,
        "per_episode": per_ep,
    }


def verdict(m: Dict[str, object], n_full: int = 84) -> Dict[str, object]:
    """Pass criteria verbatim (logs/nav_v5/pass_criteria.txt); SR bars are stated on 84 episodes."""
    def ge(x, v):
        return None if x is None else bool(x >= v)

    def lt(x, v):
        return None if x is None else bool(x < v)

    crit = {
        "SR >= 10/84": ge(m["SR_own_rule"], 10),
        "AUROC(p_stop, goal < 1 m) >= 0.80": ge(m["auroc_pstop_goal_lt_1m"], 0.80),
        "Spearman(pred rem, goal dist) >= 0.5": ge(m["spearman_predrem_vs_goal_dist"], 0.5),
        "median goal distance at STOP < 3 m": lt(m["median_goal_dist_at_stop_m"], 3.0),
        "blocked share of forwards <= 25%": None if m["blocked_share_of_forwards"] is None else bool(m["blocked_share_of_forwards"] <= 0.25),
        "SR beats walk-8.76-m rule by >= 5 episodes": ge(m["model_minus_rule_episodes"], 5),
    }
    fail = (m["SR_own_rule"] <= 5) or (m["auroc_pstop_goal_lt_1m"] is not None and m["auroc_pstop_goal_lt_1m"] < 0.70)
    complete = m["n_episodes"] == n_full
    return {"criteria": crit, "all_pass": complete and all(v is True for v in crit.values()),
            "explicit_fail (SR <= 5/84 or AUROC < 0.70)": bool(fail and complete), "population_complete_84": complete}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trace", nargs="+", required=True)
    ap.add_argument("--baseline", nargs="*", default=[])
    ap.add_argument("--json", default="")
    args = ap.parse_args()
    rows = load(args.trace)
    out = {"candidate": readout(rows)}
    out["verdict"] = verdict(out["candidate"])
    if args.baseline:
        base = load(args.baseline)
        common = sorted(set(r["episode_id"] for r in rows) & set(r["episode_id"] for r in base))
        out["baseline"] = readout(base)
        out["paired_episodes"] = len(common)
        cm, bm = out["candidate"]["per_episode"], out["baseline"]["per_episode"]
        out["paired_SR"] = {"both": sum(cm[e]["model"] and bm[e]["model"] for e in common),
                            "only_candidate": sum(cm[e]["model"] and not bm[e]["model"] for e in common),
                            "only_baseline": sum(bm[e]["model"] and not cm[e]["model"] for e in common)}
    for k in ("candidate", "baseline"):
        if k in out:
            m = out[k]
            print(f"[{k}] n={m['n_episodes']} SR(p>=0.5)={m['SR_own_rule']} | no-model walk-8.76m rule={m['no_model_rule_SR']} "
                  f"(diff {m['model_minus_rule_episodes']:+d}) | AUROC(<1m)={m['auroc_pstop_goal_lt_1m']} | "
                  f"Spearman(rem,d)={m['spearman_predrem_vs_goal_dist']} | median d@STOP={m['median_goal_dist_at_stop_m']} "
                  f"(n={m['n_stops']}) | blocked/fwd={m['blocked_share_of_forwards']}")
    print("[verdict] " + json.dumps(out["verdict"]))
    if "paired_SR" in out:
        print(f"[paired] {out['paired_episodes']} episodes: {json.dumps(out['paired_SR'])}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({k: ({kk: vv for kk, vv in v.items() if kk != "per_episode"} if isinstance(v, dict) and "per_episode" in v else v)
                       for k, v in out.items()}, f, indent=1)


if __name__ == "__main__":
    main()
