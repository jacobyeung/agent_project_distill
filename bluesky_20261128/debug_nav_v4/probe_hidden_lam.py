"""Leave-one-scene-out linear probes on the STOP head's own input h (512-d), from closed-loop traces (job F).

Question: does h, on the policy's OWN closed-loop states, carry goal proximity that a re-fit STOP head could read?
- probe_near1/near2/near3: logistic regression (IRLS, L2) on standardized h for "geodesic goal distance < r";
- probe_logd: ridge on log1p(goal distance); probe_logL: ridge on log1p(path length walked) (progress encoding);
each fit on 4 scenes and tested on the 5th (all 5 folds), compared with the model's own p_stop / remaining distance
and a progress-only score on the same held-out states.
Exact closed-loop consequence: STOP only ends an episode, so a new stop rule's SR on the traced trajectories is exact.
The probe's threshold is chosen on the 4 training scenes' episodes (max SR), then applied to the held-out scene.
Diagnostic only (probes are fit on train_cal_dev scenes; a deployable head would be fit on the 56 training scenes).
Usage: python -I -B probe_hidden.py <out_txt> <hidden.jsonl.gz>... -- <episodes.jsonl>...
"""
import gzip
import json
import sys

import numpy as np

args = sys.argv[2:]
k = args.index("--")
hid_files, ep_files = args[:k], args[k + 1:]
rows = []
for f in hid_files:
    with gzip.open(f, "rt", encoding="utf-8") as fh:
        for line in fh:
            rows.append(json.loads(line))
trace = {}
for f in ep_files:
    for line in open(f):
        if line.strip():
            r = json.loads(line)
            for t in r["stop_trace"]:
                trace[(str(r["episode_id"]), int(t[0]))] = t
keep = [r for r in rows if (r["episode_id"], r["step"]) in trace]
X = np.asarray([r["h"] for r in keep], np.float64)
d = np.asarray([r["d"] for r in keep]); p = np.asarray([r["p"] for r in keep], float)
rem = np.asarray([r["rem"] for r in keep], float)
L = np.asarray([trace[(r["episode_id"], r["step"])][4] for r in keep])
scene = np.asarray([r["scene"] for r in keep]); epi = np.asarray([r["episode_id"] for r in keep])
step = np.asarray([r["step"] for r in keep])
out = open(sys.argv[1], "w")


def say(s):
    print(s); out.write(s + "\n"); out.flush()


def auroc(s, l):
    s = np.asarray(s, float); l = np.asarray(l, bool)
    npos, nneg = int(l.sum()), int((~l).sum())
    if npos == 0 or nneg == 0:
        return float("nan")
    o = np.argsort(s, kind="mergesort"); ss = s[o]; rk = np.empty(len(s)); i = 0
    while i < len(s):
        j = i
        while j + 1 < len(s) and ss[j + 1] == ss[i]:
            j += 1
        rk[o[i:j + 1]] = 0.5 * (i + j) + 1; i = j + 1
    return (rk[l].sum() - npos * (npos + 1) / 2) / (npos * nneg)


def spear(a, b):
    return float(np.corrcoef(np.argsort(np.argsort(a)), np.argsort(np.argsort(b)))[0, 1])


def standardize(tr, te):
    mu, sd = tr.mean(0), tr.std(0) + 1e-6
    return (tr - mu) / sd, (te - mu) / sd


def ridge(Xtr, y, lam):
    A = np.c_[Xtr, np.ones(len(Xtr))]
    reg = lam * np.eye(A.shape[1]); reg[-1, -1] = 0
    return np.linalg.solve(A.T @ A + reg, A.T @ y)


def logistic(Xtr, y, lam, iters=25):
    A = np.c_[Xtr, np.ones(len(Xtr))]
    w = np.zeros(A.shape[1])
    reg = lam * np.eye(A.shape[1]); reg[-1, -1] = 0
    for _ in range(iters):
        z = np.clip(A @ w, -30, 30); mu = 1 / (1 + np.exp(-z))
        g = A.T @ (mu - y) + reg @ w
        H = (A * (mu * (1 - mu))[:, None]).T @ A + reg
        w -= np.linalg.solve(H, g)
    return w


def score(Xte, w):
    return np.c_[Xte, np.ones(len(Xte))] @ w


def first_cross_sr(idx_eps, s, tau):
    """SR / stops for episodes in idx_eps when STOP fires at the first step with s >= tau (trace order)."""
    succ = stops = 0
    for e in idx_eps:
        m = np.nonzero(epi == e)[0]
        m = m[np.argsort(step[m])]
        hit = np.nonzero(s[m] >= tau)[0]
        if len(hit):
            stops += 1
            succ += d[m[hit[0]]] < 3.0
    return succ, stops


say(f"states {len(keep)} (dropped {len(rows)-len(keep)} without trace rows), episodes {len(set(epi))}, scenes {sorted(set(scene))}, h dim {X.shape[1]}")
say(f"label prevalence: d<1 {np.mean(d<1):.3f}  d<2 {np.mean(d<2):.3f}  d<3 {np.mean(d<3):.3f}")
say("model's own heads on all states: AUROC p_stop d<1 %.3f d<3 %.3f | -pred_rem d<1 %.3f d<3 %.3f | Spearman(pred_rem,d) %.3f (pred_rem,L) %.3f"
    % (auroc(p, d < 1), auroc(p, d < 3), auroc(-rem, d < 1), auroc(-rem, d < 3), spear(rem, d), spear(rem, L)))
say("progress-only on all states: AUROC(path length) d<1 %.3f d<3 %.3f" % (auroc(L, d < 1), auroc(L, d < 3)))
scenes = sorted(set(scene))
agg = {k: [] for k in ("near1", "near2", "near3", "own_p1", "own_p3", "prog1", "logd_rho", "logL_rho", "own_rem_rho")}
tot_succ = {"probe": 0, "own": 0, "eps": 0, "osr": 0}
for lam in (float(__import__("os").environ.get("PROBE_LAM", "10")),):
    for sc in scenes:
        tr, te = scene != sc, scene == sc
        Xtr, Xte = standardize(X[tr], X[te])
        res = {}
        for r_ in (1, 2, 3):
            w = logistic(Xtr, (d[tr] < r_).astype(float), lam)
            res[r_] = score(Xte, w)
            agg[f"near{r_}"].append(auroc(res[r_], d[te] < r_))
        wd = ridge(Xtr, np.log1p(d[tr]), lam); wl = ridge(Xtr, np.log1p(L[tr]), lam)
        agg["logd_rho"].append(spear(score(Xte, wd), d[te])); agg["logL_rho"].append(spear(score(Xte, wl), L[te]))
        agg["own_p1"].append(auroc(p[te], d[te] < 1)); agg["own_p3"].append(auroc(p[te], d[te] < 3)); agg["prog1"].append(auroc(L[te], d[te] < 1))
        agg["own_rem_rho"].append(spear(rem[te], d[te]))
        # exact closed-loop SR of a probe STOP rule (near2 probe), threshold chosen on the training scenes' episodes
        w2 = logistic(Xtr, (d[tr] < 2).astype(float), lam)
        s_all = score(np.r_[Xtr, Xte], w2)
        s_full = np.empty(len(X)); s_full[np.nonzero(tr)[0]] = s_all[: tr.sum()]; s_full[np.nonzero(te)[0]] = s_all[tr.sum():]
        eps_tr, eps_te = sorted(set(epi[tr])), sorted(set(epi[te]))
        taus = np.quantile(s_full[tr], np.linspace(0.5, 0.999, 60))
        best = max(taus, key=lambda t: first_cross_sr(eps_tr, s_full, t)[0])
        ps, pst = first_cross_sr(eps_te, s_full, best)
        ptaus = np.unique(np.quantile(p[tr], np.linspace(0.5, 0.999, 60)))
        pbest = max(ptaus, key=lambda t: first_cross_sr(eps_tr, p, t)[0])
        os_, ost = first_cross_sr(eps_te, p, pbest)
        osr = sum(1 for e in eps_te if d[epi == e].min() < 3.0)
        tot_succ["probe"] += ps; tot_succ["own"] += os_; tot_succ["eps"] += len(eps_te); tot_succ["osr"] += osr
        say(f"held-out scene {sc}: n={te.sum()} eps={len(eps_te)} | probe AUROC d<1 {agg['near1'][-1]:.3f} d<2 {agg['near2'][-1]:.3f} "
            f"d<3 {agg['near3'][-1]:.3f} | own p_stop d<1 {agg['own_p1'][-1]:.3f} | progress d<1 {agg['prog1'][-1]:.3f} | "
            f"rho(probe logd, d) {agg['logd_rho'][-1]:.3f} rho(probe logL, L) {agg['logL_rho'][-1]:.3f} | "
            f"SR probe-rule {ps}/{len(eps_te)} (stops {pst}) vs own p_stop best-on-train-scenes {os_}/{len(eps_te)} (stops {ost}); OSR {osr}")
say("MEAN over held-out scenes: " + ", ".join(f"{k} {np.nanmean(v):.3f}" for k, v in agg.items()))
say(f"EXACT closed-loop SR on these trajectories, thresholds chosen on the other 4 scenes: probe STOP rule {tot_succ['probe']}/{tot_succ['eps']}, "
    f"own p_stop rule {tot_succ['own']}/{tot_succ['eps']}, ceiling (ever within 3 m) {tot_succ['osr']}/{tot_succ['eps']}")
