"""T4(iii) geometry non-regression, v2.1: candidate vs v1.1 with a noise allowance (addendum A1).

Specification: reports/design_s3_redo_v2.md 5.5 (iii) (design 377-393) as amended by
reports/design_s3_redo_v2_1_gate_addendum.md, rules A1.1-A1.6 (each constant below cites its rule tag).

Rule (A1.1, A1.2): for each gated metric k with worse-sign s_k and tolerance tol_k (eval_g3_gate.py DEFAULT_THRESHOLDS,
read from the file as v2 does), let w_k = s_k * (candidate_k - v11_k) from the reported values (as v2), and SE_k the
bootstrap standard error of the mean paired per-unit difference s_k * (candidate_u - v11_u) over the units (K1-heldout:
the 53 clips, matched by capture_id; Hab90: the 20 episodes, matched by episode_id).
The allowance is a_k = min(max(tol_k, 2 * SE_k), 2 * tol_k); metric k FAILS iff w_k - a_k > 1e-12 (the float slack of v2's
reading 11). Equivalently: fail iff (w > tol and w > 2 SE) or w > 2 tol.
Validity (A1.3): both gated arms must have per-unit values for every metric (K1 per_clip in geom_k1_heldout.json; Hab90
per-episode rows in geom_hab90_per_episode.json, written by gate_job_body_v2_1.sh), 53 clips and 20 episodes, string clip
ids and integer episode ids without duplicates, numeric metric fields (NaN allowed; an infinity is malformed), the same unit
ids, and per-unit values that reproduce the arm's reported value (K1: mean of finite per-clip values within 1e-9; Hab90:
nanmean rounded to 5 decimals, exactly). Coverage: a candidate with no finite value on any unit where v1.1 has one FAILS
that metric (coverage loss is damage), even if it gains finite values elsewhere or its mean becomes undefined; otherwise
the candidate's finite units must equal v1.1's, and at least 2 are needed for an SE. Anything else, including an
unreadable or malformed file, makes the verdict INVALID (with --out, the INVALID verdict is still written).
No fallback (A1.4): when per-unit values cannot be had, T4(iii) stays INVALID; the gate never passes geometry whose
coverage it cannot check, and the orchestrator decides.
Latency is reported, not gated (design 389). The Stage-2 parent's reading, when given, is printed beside it (design 388).

Usage: python3 -B -I geom_compare_v2_1.py --candidate-dir D --v11-dir D [--parent-dir D] [--gate-script eval_g3_gate.py]
                                         [--out geom_verdict.json]
Each D holds geom_summary.json, geom_k1_heldout.json and (v2.1 jobs) geom_hab90_per_episode.json.
"""
import argparse
import ast
import json
import math
import traceback
from pathlib import Path

import numpy as np

DEFAULT_GATE = "/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r0dev_eval/code/spatial_v2/eval_g3_gate.py"
V11_SHA = "9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad"
K1_CLIPS, HAB_FRAMES, HAB_EPISODES = 53, 100, 20   # design 377: K1-heldout 53 captures; Hab90 100 frames in 20 episodes
FLOAT_SLACK = 1e-12                                 # receipt reading 11 (absorbs float error only)
SE_MULT = 2.0                                       # addendum A1.1: "more than twice the standard error"
CAP_MULT = 2.0                                      # addendum A1.2: allowance never above twice the tolerance
BOOT_B = 10000                                      # addendum A1.1: bootstrap resamples
BOOT_SEED = 20261201                                # addendum A1.1: fixed generator seed (numpy default_rng), one fresh generator per metric
K1_MEAN_TOL = 1e-9                                  # addendum A1.3: per-clip mean must reproduce the reported K1 value
# (key, worse_sign, threshold key, per-unit source, per-unit field): eval_g3_gate.py 286-292; design 379-385
CHECKS = (
    ("k1_rot_med_deg", +1, "geom_rot_med_tol_deg", "k1", "rot_med_deg"),
    ("k1_absrel", +1, "geom_absrel_tol", "k1", "absrel"),
    ("k1_delta1", -1, "geom_delta1_tol", "k1", "delta1"),
    ("hab90_fovfix_absrel", +1, "geom_absrel_tol", "hab", "absrel"),
    ("hab90_fovfix_delta1", -1, "geom_delta1_tol", "hab", "delta1"),
)
N_UNITS = {"k1": K1_CLIPS, "hab": HAB_EPISODES}


def isnum(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def num(x, f="{:.5f}"):
    return f.format(float(x)) if isnum(x) else str(x)


def gate_thresholds(path):
    tree = ast.parse(Path(path).read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "DEFAULT_THRESHOLDS" for t in node.targets):
            return ast.literal_eval(node.value)
    raise SystemExit(f"DEFAULT_THRESHOLDS not found in {path}")


def load_arm(d, problems, name):
    """Summary plus per-unit values: {'k1': {capture_id: row}, 'hab': {episode_id: fovfix row}} (None when absent)."""
    d = Path(d)
    s = json.loads((d / "geom_summary.json").read_text())
    if not isinstance(s.get("current"), dict):
        raise ValueError(f"{name}: geom_summary.json has no 'current' mapping")
    units = {"k1": None, "hab": None}
    k1p = d / "geom_k1_heldout.json"
    if k1p.is_file():
        pc = json.loads(k1p.read_text())["native_k1_heldout"].get("per_clip") or []
        if not all(isinstance(r, dict) and isinstance(r.get("capture_id"), str) for r in pc):
            problems.append(f"{name}: K1 per_clip rows without a string capture_id")
        ids = [str(r.get("capture_id")) for r in pc if isinstance(r, dict)]
        if len(set(ids)) != len(ids):
            problems.append(f"{name}: duplicate capture_id in K1 per_clip")
        units["k1"] = {str(r.get("capture_id")): r for r in pc if isinstance(r, dict)}
    hp = d / "geom_hab90_per_episode.json"
    if hp.is_file():
        pe = json.loads(hp.read_text())
        if pe.get("receipt_reproduced") is not True:
            problems.append(f"{name}: Hab90 per-episode file did not reproduce its receipt: {pe.get('problems')}")
        eps = pe.get("episodes") or []
        good = [e for e in eps if isinstance(e, dict) and type(e.get("episode_id")) is int and isinstance(e.get("fovfix"), dict)]
        if len(good) != len(eps):
            problems.append(f"{name}: Hab90 per-episode rows with a non-integer episode_id or no fovfix mapping")
        ids = [e["episode_id"] for e in good]
        if len(set(ids)) != len(ids):
            problems.append(f"{name}: duplicate episode_id in the Hab90 per-episode file")
        units["hab"] = {e["episode_id"]: e["fovfix"] for e in good}
    for src in ("k1", "hab"):  # metric fields must be numbers; NaN is allowed, anything else is malformed (A1.3)
        for u, r in (units[src] or {}).items():
            for _, _, _, s2, fld in CHECKS:
                v = r.get(fld) if s2 == src else 0.0
                if s2 == src and (not (isinstance(v, (int, float)) and not isinstance(v, bool)) or (isinstance(v, float) and math.isinf(v))):
                    problems.append(f"{name}: {src} unit {u} has a malformed {fld} ({v!r})")
    return s, units


def validate_units(name, s, units, problems):
    """A1.3: per-unit values must reproduce the arm's reported values; a mismatch makes the verdict INVALID."""
    cur = s["current"]
    for src in ("k1", "hab"):
        if units[src] is not None and len(units[src]) != N_UNITS[src]:
            problems.append(f"{name}: {src} per-unit file has {len(units[src])} units, expected {N_UNITS[src]}")
    for key, _, _, src, fld in CHECKS:
        if units[src] is None or not isnum(cur.get(key)):  # a missing reported value is already INVALID
            continue
        vals = [float(r[fld]) for r in units[src].values() if isinstance(r, dict) and isnum(r.get(fld))]
        if not vals:
            problems.append(f"{name}: no finite per-unit {fld} for {key}")
            continue
        if src == "k1":
            if abs(float(np.mean(vals)) - float(cur[key])) > K1_MEAN_TOL:
                problems.append(f"{name}: K1 per-clip mean of {fld} does not reproduce the reported {key}")
        elif round(float(np.nanmean(vals)), 5) != cur[key]:
            problems.append(f"{name}: Hab90 per-episode nanmean of {fld} ({round(float(np.nanmean(vals)), 5)}) != reported {key} ({cur[key]})")


def finite_ids(units, src, fld):
    return {u for u, r in units[src].items() if isinstance(r, dict) and isnum(r.get(fld))}


def paired(units_c, units_v, src, fld, sign):
    """Paired per-unit differences sign * (candidate - v1.1). Returns (array or None, reason, invalid?)."""
    uc, uv = units_c[src], units_v[src]
    if uc is None or uv is None:
        return None, "per-unit values missing for " + ("candidate" if uc is None else "v1.1"), False
    if set(uc) != set(uv):
        return None, f"candidate and v1.1 unit ids differ ({len(set(uc) ^ set(uv))} not shared)", True
    fc, fv = finite_ids(units_c, src, fld), finite_ids(units_v, src, fld)
    if fv - fc:  # the candidate gives no finite value on units where v1.1 does: damage, not missing data (A1.3)
        return None, f"COVERAGE_LOSS: candidate has no finite {fld} on {len(fv - fc)} units where v1.1 has one", True
    if fc != fv:
        return None, f"units with finite {fld} differ between candidate ({len(fc)}) and v1.1 ({len(fv)})", True
    d = [sign * (float(uc[u][fld]) - float(uv[u][fld])) for u in sorted(fc)]
    if len(d) < 2:
        return None, f"fewer than 2 units with finite {fld}", True
    return np.asarray(d, dtype=np.float64), "", False


def boot_se(d):
    rng = np.random.default_rng(BOOT_SEED)
    idx = rng.integers(0, len(d), size=(BOOT_B, len(d)))
    return float(d[idx].mean(axis=1).std(ddof=1))


def compare(a, th):
    invalid, reasons, rows, notes = [], [], [], []
    S, U = {}, {}
    for k, p in (("candidate", a.candidate_dir), ("v11", a.v11_dir)):
        S[k], U[k] = load_arm(p, invalid, k)
    if a.parent_dir:  # the parent is reported only: its read errors are notes, never a reason to invalidate
        try:
            S["parent"], U["parent"] = load_arm(a.parent_dir, notes, "parent")
        except Exception as e:
            notes.append(f"parent could not be read ({type(e).__name__}: {e}); not shown")
    if S["v11"].get("bundle_sha256") != V11_SHA:
        invalid.append(f"v1.1 summary is for bundle {S['v11'].get('bundle_sha256')}, not {V11_SHA}")
    cov_loss = {}  # metric -> reason; a coverage loss is a FAIL even when it leaves the candidate's mean undefined (A1.3)
    for key, sign, _, src, fld in CHECKS:
        if U["candidate"][src] is not None and U["v11"][src] is not None and set(U["candidate"][src]) == set(U["v11"][src]):
            lost = finite_ids(U["v11"], src, fld) - finite_ids(U["candidate"], src, fld)
            if lost:
                cov_loss[key] = f"COVERAGE_LOSS: candidate has no finite {fld} on {len(lost)} units where v1.1 has one"
    for k in ("candidate", "v11"):  # validity of the two gated readings
        s = S[k]
        if (s.get("k1_num_clips"), s.get("hab90_num_frames"), s.get("hab90_num_episodes")) != (K1_CLIPS, HAB_FRAMES, HAB_EPISODES):
            invalid.append(f"{k}: cohort {s.get('k1_num_clips')} K1 clips / {s.get('hab90_num_frames')} Hab90 frames / "
                           f"{s.get('hab90_num_episodes')} episodes, expected {K1_CLIPS}/{HAB_FRAMES}/{HAB_EPISODES}")
        bad = [c[0] for c in CHECKS if not isnum(s["current"].get(c[0])) and not (k == "candidate" and c[0] in cov_loss)]
        if bad:
            invalid.append(f"{k}: non-finite or missing {bad}")
        vprobs = []
        validate_units(k, s, U[k], vprobs)
        invalid.extend(p for p in vprobs if not (k == "candidate" and any(m in p for m in cov_loss)))
    print(f"- tolerances read from {a.gate_script}: rot {th['geom_rot_med_tol_deg']} deg, absrel {th['geom_absrel_tol']}, "
          f"delta1 {th['geom_delta1_tol']}")
    print(f"- rule A1.1: fail iff worse_by > a, a = min(max(tol, {SE_MULT:g} x SE), {CAP_MULT:g} x tol); SE = bootstrap SE of the mean "
          f"paired per-unit difference ({BOOT_B} resamples, seed {BOOT_SEED}); no fallback for missing per-unit values (A1.4)")
    for k, s in S.items():
        print(f"- {k}: label {s.get('label')} job {s.get('job')} body {s.get('body', 'gate_job_body (v2)')} bundle "
              f"{str(s.get('bundle_sha256'))[:16]}... K1 clips {s.get('k1_num_clips')} (per-clip {'yes' if U[k]['k1'] else 'no'}) "
              f"Hab90 frames {s.get('hab90_num_frames')} (per-episode {'yes' if U[k]['hab'] else 'no'}) heads_trained {s.get('k1_heads_trained')}")
    print("\n| metric | tol | candidate | v1.1 | worse by | SE (boot / analytic, n) | SE source | allowance a | verdict |"
          + (" parent |" if "parent" in S else ""))
    print("|---|---:|---:|---:|---:|---|---|---:|---|" + ("---:|" if "parent" in S else ""))
    cur, ref = S["candidate"]["current"], S["v11"]["current"]
    for key, sign, thk, src, fld in CHECKS:
        tol = float(th[thk])
        c, r = cur.get(key), ref.get(key)
        ok_vals = isnum(c) and isnum(r)
        w = sign * (float(c) - float(r)) if ok_vals else None
        d, why, bad_units = paired(U["candidate"], U["v11"], src, fld, sign)
        if key in cov_loss:
            d, why, bad_units = None, cov_loss[key], True
        se_b = se_a = None
        n_units = 0
        if d is not None:
            n_units = len(d)
            se_b, se_a = boot_se(d), float(d.std(ddof=1) / math.sqrt(len(d)))
            se_src = f"paired per-{'clip' if src == 'k1' else 'episode'}"
        elif why.startswith("COVERAGE_LOSS"):
            se_src = "coverage loss"
        elif bad_units:
            invalid.append(f"{key}: {why}")
            se_src = f"INVALID ({why})"
        else:
            invalid.append(f"{key}: {why}; re-run the geometry job once with gate_job_body_v2_1.sh under a new label (A1.4, A3.2)")
            se_src = f"INVALID ({why})"
        allow = tol if se_b is None else min(max(tol, SE_MULT * se_b), CAP_MULT * tol)
        if se_src == "coverage loss":
            verdict = "FAIL"
            reasons.append(f"{key}: {why}")
        elif not ok_vals or se_src.startswith("INVALID"):
            verdict = "INVALID"
        elif w - allow > FLOAT_SLACK:
            verdict = "FAIL"
            reasons.append(f"{key} regressed by {w:.6f} > allowance {allow:.6f} (tol {tol}, SE {se_b})")
        else:
            verdict = "PASS"
        note = ""
        if verdict in ("PASS", "FAIL") and se_a is not None:  # would the analytic SE decide differently?
            alt = "FAIL" if w - min(max(tol, SE_MULT * se_a), CAP_MULT * tol) > FLOAT_SLACK else "PASS"
            if alt != verdict:
                note = f" BOUNDARY NOTE: the analytic SE gives {alt}"
        if verdict == "PASS" and w - tol > FLOAT_SLACK:
            note += " (fails v2's tolerance-only rule; passes on the noise allowance)"
        par = S["parent"]["current"].get(key) if "parent" in S else None
        rows.append({"metric": key, "candidate": c, "v11": r, "worse_by": w, "tol": tol, "se_boot": se_b, "se_analytic": se_a,
                     "n_units": n_units, "se_source": se_src, "allowance": allow, "verdict": verdict, "parent": par, "note": note.strip()})
        se_txt = "n/a" if se_b is None else (f"{se_b:.6f} / {se_a:.6f}, n={n_units}" if se_a is not None else f"{se_b:.6f}")
        print(f"| {key} | {tol:g} | {num(c)} | {num(r)} | {'n/a' if w is None else f'{w:+.6f}'} | {se_txt} | {se_src} | "
              f"{allow:.6f} | {verdict}{note} |" + (f" {num(par)} |" if "parent" in S else ""))
    lat = {k: s["current"].get("latency_p95_ms") for k, s in S.items()}
    print(f"\nLatency (K1 batch-1 p95 ms, reported, not gated; design 389; script limit {th['latency_max_p95_ms']}): "
          + ", ".join(f"{k} {v}" for k, v in lat.items()))
    for n in notes:
        print(f"- note: {n}")
    return S, invalid, reasons, rows, notes, lat


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate-dir", required=True)
    ap.add_argument("--v11-dir", required=True)
    ap.add_argument("--parent-dir", default=None)
    ap.add_argument("--gate-script", default=DEFAULT_GATE)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    th = gate_thresholds(a.gate_script)
    print("# T4(iii) geometry non-regression, v2.1 (design 377-393 as amended by addendum A1)\n")
    S, invalid, reasons, rows, notes, lat = {}, [], [], [], [], {}
    try:
        S, invalid, reasons, rows, notes, lat = compare(a, th)
    except Exception as e:  # A1.3: an unreadable or malformed input is INVALID, never a crash without a verdict
        invalid = [f"inputs could not be read: {type(e).__name__}: {e}"]
        print(traceback.format_exc(limit=2))
    verdict = "INVALID" if invalid else ("FAIL" if reasons else "PASS")
    print(f"\nT4(iii) v2.1: {verdict}" + (f" ({'; '.join(invalid + reasons)})" if (invalid or reasons) else ""))
    res = {"kind": "gate_v2_1_geom_verdict", "rule": "addendum A1.1-A1.4", "verdict": verdict, "reasons": invalid + reasons,
           "rows": rows, "notes": notes, "latency_p95_ms": lat,
           "candidate_bundle_sha256": S.get("candidate", {}).get("bundle_sha256"), "v11_bundle_sha256": S.get("v11", {}).get("bundle_sha256"),
           "parent_bundle_sha256": S["parent"].get("bundle_sha256") if "parent" in S else None,
           "tolerances": {k: th[k] for k in ("geom_rot_med_tol_deg", "geom_absrel_tol", "geom_delta1_tol")},
           "constants": {"SE_MULT": SE_MULT, "CAP_MULT": CAP_MULT, "BOOT_B": BOOT_B, "BOOT_SEED": BOOT_SEED},
           "inputs": {"candidate": a.candidate_dir, "v11": a.v11_dir, "parent": a.parent_dir}}
    if a.out:
        Path(a.out).write_text(json.dumps(res, indent=2) + "\n")
        print(f"verdict written to {a.out}")


if __name__ == "__main__":
    main()
