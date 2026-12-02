"""Pre-registered analysis for the three-pass LIBERO protocol (reports/design_libero_three_pass_protocol.md, version 2).

Written and hashed into the protocol before any pass under it finished. Pure Python (no scipy).

Usage:
  python -B -I analyze_3pass.py --manifest passes.json --plus-ids plus_camera_ids.json --mode pilot|final --out <prefix>
manifest: a JSON list of {"arm": "N"|"B0"|"B1", "suite": "plus"|"spatial", "seed": 7, "dir": <dir holding the pass's
  w*.jsonl>, "seed_file": <the pass's logs/client_seed.txt> or "seed_recorded": <the seed the pass recorded>, and for a
  pass through the Spatial-V2 path also "path": "S", "s_strict_merge_ok": true, "s_nonfinite_chunks": 0}.

1. Validation (fails closed, exit 2): every pass has exactly the expected episode keys (Spatial: tasks 0-9 x init states
   0-49; +Cam: the pinned ids x init state 0), no duplicate key, a boolean success, the same task name for a key in every
   pass that records one, the seed file equal to the manifest seed; every (arm, suite) has the same seed set; one pass per
   (arm, suite, seed).
2. Pass means P(a, u, s) for arm a, suite u, seed s.
3. Model per suite: additive arm + seed on the pass means; residual mean square MS_u with (A - 1)(k - 1) df (A arms).
   Contrast N - B: D_u = mean over seeds of P(N,u,s) - P(B,u,s); Var(D_u) = 2 MS_u / k.
   Pooled endpoint: D = (376 D_plus + 500 D_spatial) / 876; df by Welch-Satterthwaite.
4. Decision (mode final): N beats B when the one-sided t-test of the pooled D has p < 0.05 and no suite has D_u < 0 with
   two-sided p < 0.05. N beats both when it beats B0 and beats B1 (intersection-union). Per-baseline claims made
   separately use Holm over the 2 baselines; per-suite claims use Holm over the 4 one-sided suite x baseline tests.
5. Variance-only pilot (mode pilot, baselines only): the residual MS of the B0/B1 model per suite plans k = the smallest
   of 3..6 passes per arm whose pooled one-sided MDD (alpha 0.05, power 0.8, 3 arms) is at most 3.0 points; 6 if none.
   It reads no N pass and does not use the B0-B1 difference.
6. Descriptive only (no decision): per-pass rates, episode-level paired mean differences, discordance.
"""
import argparse, glob, json, math, os, sys
from statistics import NormalDist

W = {"plus": 376, "spatial": 500}


def betacf(a, b, x):
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
    h = d
    for m in range(1, 400):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d; d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
        c = 1.0 + aa / c if abs(c) > 1e-300 else 1e300
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d; d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
        c = 1.0 + aa / c if abs(c) > 1e-300 else 1e300
        de = d * c
        h *= de
        if abs(de - 1.0) < 3e-14:
            break
    return h


def betainc(a, b, x):
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x)
    if x < (a + 1) / (a + b + 2):
        return math.exp(lbt) * betacf(a, b, x) / a
    return 1.0 - math.exp(lbt) * betacf(b, a, 1 - x) / b


def t_cdf(t, df):
    x = df / (df + t * t)
    tail = 0.5 * betainc(df / 2.0, 0.5, x)
    return 1.0 - tail if t >= 0 else tail


def t_ppf(p, df):
    lo, hi = -50.0, 50.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if t_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def expected_keys(suite, plus_ids):
    if suite == "spatial":
        return {(t, k) for t in range(10) for k in range(50)}
    return {(i, 0) for i in plus_ids}


def load_pass(e, plus_ids, names, errors):
    tag = f"{e['arm']}/{e['suite']}/s{e['seed']}"
    files = sorted(glob.glob(os.path.join(e["dir"], "w*.jsonl")))
    if not files:
        errors.append(f"{tag}: no w*.jsonl in {e['dir']}")
        return None
    rows = {}
    for f in files:
        for ln, line in enumerate(open(f), 1):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except ValueError:
                errors.append(f"{tag}: unparsable line {f}:{ln}")
                continue
            try:
                k = (int(r["task_id"]), int(r["trial"]))
            except (KeyError, TypeError, ValueError):
                errors.append(f"{tag}: row without integer task_id/trial at {f}:{ln}")
                continue
            if k in rows:
                errors.append(f"{tag}: duplicate key {k}")
            if not isinstance(r.get("success"), bool):
                errors.append(f"{tag}: non-boolean success at {k}")
            rows[k] = bool(r.get("success"))
            nm = r.get("task")
            if nm is not None:
                if k in names and names[k] != nm:
                    errors.append(f"{tag}: task name mismatch at {k}: {nm!r} vs {names[k]!r}")
                names.setdefault(k, nm)
    want = expected_keys(e["suite"], plus_ids)
    if set(rows) != want:
        errors.append(f"{tag}: {len(set(rows) - want)} unexpected and {len(want - set(rows))} missing keys (n={len(rows)})")
    if e.get("seed_file") is not None:
        try:
            got = open(e["seed_file"]).read().strip()
        except OSError as ex:
            got = f"<{ex}>"
    elif e.get("seed_recorded") is not None:
        got = str(e["seed_recorded"])
    else:
        got = "<no seed record>"
    if got != str(e["seed"]):
        errors.append(f"{tag}: recorded seed {got!r}, manifest seed {e['seed']}")
    if e.get("path") == "S" and not (e.get("s_strict_merge_ok") is True and e.get("s_nonfinite_chunks") == 0):
        errors.append(f"{tag}: S pass without a strict merge or with non-finite action chunks")
    return rows


def residual_ms(P, arms, seeds):
    A, k = len(arms), len(seeds)
    g = sum(P[a][s] for a in arms for s in seeds) / (A * k)
    ra = {a: sum(P[a][s] for s in seeds) / k for a in arms}
    cs = {s: sum(P[a][s] for a in arms) / A for s in seeds}
    ss = sum((P[a][s] - ra[a] - cs[s] + g) ** 2 for a in arms for s in seeds)
    df = (A - 1) * (k - 1)
    return ss / df, df


def contrast(P, MS, df, seeds, b):
    out = {}
    for u in ("plus", "spatial"):
        d = sum(P[u]["N"][s] - P[u][b][s] for s in seeds) / len(seeds)
        v = 2 * MS[u] / len(seeds)
        out[u] = {"D": d, "var": v, "df": df[u]}
    wp, wsp = W["plus"] / 876, W["spatial"] / 876
    D = wp * out["plus"]["D"] + wsp * out["spatial"]["D"]
    ap, asp = wp ** 2 * out["plus"]["var"], wsp ** 2 * out["spatial"]["var"]
    V = ap + asp
    dfp = V ** 2 / ((ap ** 2 / df["plus"] if ap > 0 else 0) + (asp ** 2 / df["spatial"] if asp > 0 else 0) or 1e-300)
    out["pooled"] = {"D": D, "var": V, "df": dfp}
    for u, o in out.items():
        se = math.sqrt(o["var"]) if o["var"] > 0 else float("nan")
        t = o["D"] / se if se and se == se and se > 0 else float("nan")
        o["se"], o["t"] = se, t
        o["p_one_sided"] = 1 - t_cdf(t, o["df"]) if t == t else float("nan")
        o["p_two_sided"] = 2 * min(t_cdf(t, o["df"]), 1 - t_cdf(t, o["df"])) if t == t else float("nan")
        q = t_ppf(0.975, o["df"])
        o["ci95"] = [o["D"] - q * se, o["D"] + q * se]
    return out


def holm(pvals, alpha=0.05):
    order = sorted(pvals, key=lambda kv: kv[1])
    rej, m = {}, len(order)
    stop = False
    for i, (k, p) in enumerate(order):
        if not stop and p < alpha / (m - i):
            rej[k] = True
        else:
            stop = True
            rej[k] = False
    return rej


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--plus-ids", required=True)
    ap.add_argument("--mode", choices=["pilot", "final"], required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    plus_ids = json.load(open(a.plus_ids))["ids"]["libero_spatial"]
    assert len(plus_ids) == 376, len(plus_ids)
    man = json.load(open(a.manifest))
    errors, names, data = [], {}, {}
    for e in man:
        key = (e["arm"], e["suite"], int(e["seed"]))
        if key in data:
            errors.append(f"two passes for {key}")
        data[key] = load_pass(e, plus_ids, names, errors)
    arms = sorted({k[0] for k in data})
    need = {"pilot": {"B0", "B1"}, "final": {"N", "B0", "B1"}}[a.mode]
    if set(arms) != need:
        errors.append(f"arms {arms}, mode {a.mode} needs {sorted(need)}")
    seeds = sorted({k[2] for k in data})
    for ar in arms:
        for u in ("plus", "spatial"):
            if {k[2] for k in data if k[0] == ar and k[1] == u} != set(seeds):
                errors.append(f"{ar}/{u}: seed set differs from {seeds}")
    if len(seeds) < 3:
        errors.append(f"only {len(seeds)} seeds")
    if errors:
        print("VALIDATION_FAIL")
        for x in errors:
            print("  " + x)
        sys.exit(2)
    P = {u: {ar: {s: sum(data[(ar, u, s)].values()) / len(data[(ar, u, s)]) for s in seeds} for ar in arms} for u in ("plus", "spatial")}
    MS, DF = {}, {}
    for u in ("plus", "spatial"):
        MS[u], DF[u] = residual_ms(P[u], arms, seeds)
    if any(MS[u] <= 0 for u in MS):  # identical pass means leave no error estimate: fail closed, never divide by zero
        print(f"VALIDATION_FAIL degenerate residual mean square {MS} (pass means: {P})")
        sys.exit(2)
    rep = {"mode": a.mode, "seeds": seeds, "arms": arms, "pass_means": P, "residual_ms": MS, "residual_df": DF}
    lines = [f"mode {a.mode}; seeds {seeds}; arms {arms}"]
    if a.mode == "pilot":  # the pilot reports only variances: no pass means, so no B0-B1 difference is shown
        rep.pop("pass_means")
    for u in ("plus", "spatial"):
        for ar in (arms if a.mode == "final" else []):
            lines.append(f"  {u:7s} {ar:2s} " + " ".join(f"s{s}={100 * P[u][ar][s]:.2f}" for s in seeds)
                         + f"  mean={100 * sum(P[u][ar].values()) / len(seeds):.2f}")
        lines.append(f"  {u:7s} residual MS {1e4 * MS[u]:.3f} pts^2 (df {DF[u]})")
    if a.mode == "pilot":
        plan = None
        for k in range(3, 7):
            dfk = 2 * (k - 1)  # residual df per suite with 3 arms
            wp, wsp = W["plus"] / 876, W["spatial"] / 876
            vp, vs = wp ** 2 * 2 * MS["plus"] / k, wsp ** 2 * 2 * MS["spatial"] / k
            V = vp + vs
            dfp = V ** 2 / (vp ** 2 / dfk + vs ** 2 / dfk)
            mdd = 100 * math.sqrt(V) * (t_ppf(0.95, dfp) + t_ppf(0.80, dfp))
            lines.append(f"  plan k={k}: pooled MDD {mdd:.2f} pts (df {dfp:.1f})")
            if plan is None and mdd <= 3.0:
                plan = k
        plan = plan or 6
        rep["planned_passes_per_arm"] = plan
        lines.append(f"PILOT_PLAN passes_per_arm={plan} (smallest k in 3..6 with pooled MDD <= 3.0 points; 6 if none)")
    else:
        res = {b: contrast(P, MS, DF, seeds, b) for b in ("B0", "B1")}
        rep["contrasts"] = res
        beats = {}
        for b in ("B0", "B1"):
            r = res[b]
            veto = [u for u in ("plus", "spatial") if r[u]["D"] < 0 and r[u]["p_two_sided"] < 0.05]
            beats[b] = r["pooled"]["p_one_sided"] < 0.05 and not veto
            for u in ("pooled", "plus", "spatial"):
                o = r[u]
                lines.append(f"  N-{b} {u:7s} D={100 * o['D']:+.2f} pts SE={100 * o['se']:.2f} df={o['df']:.1f} "
                             f"p1={o['p_one_sided']:.4f} p2={o['p_two_sided']:.4f} CI95=[{100 * o['ci95'][0]:+.2f}, {100 * o['ci95'][1]:+.2f}]")
            lines.append(f"  N beats {b}: {beats[b]} (pooled one-sided p {r['pooled']['p_one_sided']:.4f}; suite veto {veto or 'none'})")
        both = beats["B0"] and beats["B1"]
        hb_raw = holm([(b, res[b]["pooled"]["p_one_sided"]) for b in ("B0", "B1")])
        vetoed = {b: any(res[b][u]["D"] < 0 and res[b][u]["p_two_sided"] < 0.05 for u in ("plus", "spatial")) for b in ("B0", "B1")}
        hb = {b: hb_raw[b] and not vetoed[b] for b in ("B0", "B1")}  # the suite veto applies to separate claims too
        hs = holm([(f"{b}/{u}", res[b][u]["p_one_sided"]) for b in ("B0", "B1") for u in ("plus", "spatial")])
        rep.update({"beats": beats, "beats_both": both, "holm_per_baseline": hb, "holm_per_suite": hs})
        lines.append(f"DECISION N beats both baselines on LIBERO: {both}")
        lines.append(f"  separate per-baseline claims (Holm over 2): {hb}")
        lines.append(f"  per-suite claims (Holm over 4, one-sided): {hs}")
        # descriptive: episode-level paired means and discordance (no decision)
        for b in ("B0", "B1"):
            for u in ("plus", "spatial"):
                keys = sorted(data[("N", u, seeds[0])])
                d = [sum(data[("N", u, s)][k] - data[(b, u, s)][k] for s in seeds) / len(seeds) for k in keys]
                disc = sum(data[("N", u, s)][k] != data[(b, u, s)][k] for s in seeds for k in keys)
                lines.append(f"  descriptive N-{b} {u}: episode-mean diff {100 * sum(d) / len(d):+.2f} pts, discordant (episode, seed) pairs {disc}")
    open(a.out + ".txt", "w").write("\n".join(lines) + "\n")
    json.dump(rep, open(a.out + ".json", "w"), indent=1, default=str)
    print("\n".join(lines))


if __name__ == "__main__":
    main()
