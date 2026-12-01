"""T4(iii) geometry non-regression: candidate vs v1.1 (design_s3_redo_v2.md 5.5 (iii), lines 377-393).

Applies eval_g3_gate.py's own tolerances (DEFAULT_THRESHOLDS, lines 48-57, read from the file with ast.literal_eval)
and its comparison rule (lines 286-297: a metric regresses when worse_sign * (current - reference) > tol). Latency is
reported, not gated (design 389). The Stage-2 parent's reading, when given, is printed beside it (design 388).

Usage: python3 -B -I geom_compare.py --candidate <geom_summary.json> --v11 <geom_summary.json> [--parent <geom_summary.json>]
                                    [--gate-script eval_g3_gate.py] [--out geom_verdict.json]
geom_summary.json is written by the geom job (gate_job_body.sh) next to geom_k1_heldout.json and geom_hab90.json.
"""
import argparse
import ast
import json
import math
import sys
from pathlib import Path

DEFAULT_GATE = "/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r0dev_eval/code/spatial_v2/eval_g3_gate.py"
V11_SHA = "9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad"
K1_CLIPS, HAB_FRAMES, HAB_EPISODES = 53, 100, 20   # design 377: K1-heldout 53 captures; Hab90 100 frames in 20 episodes
GATED = ("k1_rot_med_deg", "k1_absrel", "k1_delta1", "hab90_fovfix_absrel", "hab90_fovfix_delta1")


def isnum(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def num(x):
    return f"{float(x):.5f}" if isinstance(x, (int, float)) else str(x)


def gate_thresholds(path):
    tree = ast.parse(Path(path).read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "DEFAULT_THRESHOLDS" for t in node.targets):
            return ast.literal_eval(node.value)
    raise SystemExit(f"DEFAULT_THRESHOLDS not found in {path}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--v11", required=True)
    ap.add_argument("--parent", default=None)
    ap.add_argument("--gate-script", default=DEFAULT_GATE)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    th = gate_thresholds(a.gate_script)
    # (key, worse_sign, tolerance): eval_g3_gate.py lines 286-292; design 379-385
    checks = (
        ("k1_rot_med_deg", +1, th["geom_rot_med_tol_deg"]),      # K1 rot_med <= +0.5 deg
        ("k1_absrel", +1, th["geom_absrel_tol"]),                # K1 absrel <= +0.005
        ("k1_delta1", -1, th["geom_delta1_tol"]),                # K1 delta1 >= -0.005
        ("hab90_fovfix_absrel", +1, th["geom_absrel_tol"]),      # Hab90 fovfix absrel <= +0.005
        ("hab90_fovfix_delta1", -1, th["geom_delta1_tol"]),      # Hab90 fovfix delta1 >= -0.005
    )
    S = {k: json.loads(Path(p).read_text()) for k, p in (("candidate", a.candidate), ("v11", a.v11), ("parent", a.parent)) if p}
    cur, ref = S["candidate"]["current"], S["v11"]["current"]
    invalid = []
    if S["v11"].get("bundle_sha256") != V11_SHA:
        invalid.append(f"v1.1 summary is for bundle {S['v11'].get('bundle_sha256')}, not {V11_SHA}")
    for k in ("candidate", "v11"):  # validity of the two gated readings (the parent is reported only)
        s = S[k]
        if (s.get("k1_num_clips"), s.get("hab90_num_frames"), s.get("hab90_num_episodes")) != (K1_CLIPS, HAB_FRAMES, HAB_EPISODES):
            invalid.append(f"{k}: cohort {s.get('k1_num_clips')} K1 clips / {s.get('hab90_num_frames')} Hab90 frames / "
                           f"{s.get('hab90_num_episodes')} episodes, expected {K1_CLIPS}/{HAB_FRAMES}/{HAB_EPISODES}")
        bad = [m for m in GATED if not isnum(s["current"].get(m))]
        if bad:
            invalid.append(f"{k}: non-finite or missing {bad}")
    print("# T4(iii) geometry non-regression (design 377-393; tolerances eval_g3_gate.py 48-57, rule 286-297)\n")
    print(f"- tolerances read from {a.gate_script}: rot {th['geom_rot_med_tol_deg']} deg, absrel {th['geom_absrel_tol']}, delta1 {th['geom_delta1_tol']}")
    for k, s in S.items():
        print(f"- {k}: label {s.get('label')} job {s.get('job')} bundle {str(s.get('bundle_sha256'))[:16]}... "
              f"K1 clips {s.get('k1_num_clips')} Hab90 frames {s.get('hab90_num_frames')} heads_trained {s.get('k1_heads_trained')}")
    hdr = "| metric | allowed change | candidate | v1.1 | change | verdict |" + (" parent |" if "parent" in S else "")
    print("\n" + hdr)
    print("|---|---|---:|---:|---:|---|" + ("---:|" if "parent" in S else ""))
    reasons, rows = [], []
    for key, sign, tol in checks:
        c, r = cur.get(key), ref.get(key)
        ok_vals = all(isnum(x) for x in (c, r))
        ch = (float(c) - float(r)) if ok_vals else None
        if not ok_vals:
            verdict = "INVALID"
        elif sign * ch - tol > 1e-12:  # eval_g3_gate.py 296 rule; 1e-12 absorbs float error only, so a change of exactly the tolerance passes
            verdict = "FAIL"
            reasons.append(f"{key} regressed: {c} vs v1.1 {r} (tol {tol})")
        else:
            verdict = "PASS"
        allowed = f"{'<= +' if sign > 0 else '>= -'}{tol}"
        par = S["parent"]["current"].get(key) if "parent" in S else None
        rows.append({"metric": key, "candidate": c, "v11": r, "change": ch, "allowed": allowed, "verdict": verdict, "parent": par})
        print(f"| {key} | {allowed} | {num(c)} | {num(r)} | {'n/a' if ch is None else f'{ch:+.5f}'} | {verdict} |"
              + (f" {num(par)} |" if "parent" in S else ""))
    lat = {k: s["current"].get("latency_p95_ms") for k, s in S.items()}
    print(f"\nLatency (K1 batch-1 p95 ms, reported, not gated; design 389; script limit {th['latency_max_p95_ms']}): "
          + ", ".join(f"{k} {v}" for k, v in lat.items()))
    verdict = "INVALID" if invalid else ("FAIL" if reasons else "PASS")
    print(f"\nT4(iii): {verdict}" + (f" ({'; '.join(invalid + reasons)})" if (invalid or reasons) else ""))
    res = {"kind": "gate_v2_geom_verdict", "verdict": verdict, "reasons": invalid + reasons, "rows": rows, "latency_p95_ms": lat,
           "candidate_bundle_sha256": S["candidate"].get("bundle_sha256"), "v11_bundle_sha256": S["v11"].get("bundle_sha256"),
           "parent_bundle_sha256": S["parent"].get("bundle_sha256") if "parent" in S else None,
           "tolerances": {k: th[k] for k in ("geom_rot_med_tol_deg", "geom_absrel_tol", "geom_delta1_tol")},
           "inputs": {"candidate": a.candidate, "v11": a.v11, "parent": a.parent}}
    if a.out:
        Path(a.out).write_text(json.dumps(res, indent=2) + "\n")
        print(f"verdict written to {a.out}")


if __name__ == "__main__":
    main()
