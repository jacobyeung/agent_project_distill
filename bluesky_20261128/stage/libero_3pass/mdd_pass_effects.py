"""Detectable difference for the pass-mean analysis of protocol v2 (pass-level effects included).

Model per suite: pass mean P(a,s) = mu + arm(a) + seed(s) + e(a,s), Var(e) = vbar/n + sigma_pass^2 (vbar: per-episode
Bernoulli variance; sigma_pass: shift of a whole pass from its server's numerics draw). Contrast N - B over k seeds:
Var = 2 Var(e) / k. Pooled endpoint = (376 D_cam + 500 D_spatial) / 876. Residual df per suite with 3 arms = 2 (k - 1);
pooled df by Welch-Satterthwaite. MDD = (t_{1-alpha, df} + t_{0.8, df}) * SE (one-sided alpha 0.05), the usual
approximation to noncentral-t power. sigma_pass is estimated from the B0 +Cam runs on disk (pass 1, pass 2, banked).
Usage: python -B -I mdd_pass_effects.py <workspace root>
"""
import glob, json, math, os, sys
from statistics import NormalDist

ROOT = sys.argv[1]


def t_ppf(p, df):
    # Cornish-Fisher expansion of Student t quantiles (adequate for df >= 2 at these probabilities)
    z = NormalDist().inv_cdf(p)
    g1 = (z ** 3 + z) / 4
    g2 = (5 * z ** 5 + 16 * z ** 3 + 3 * z) / 96
    g3 = (3 * z ** 7 + 19 * z ** 5 + 17 * z ** 3 - 15 * z) / 384
    g4 = (79 * z ** 9 + 776 * z ** 7 + 1482 * z ** 5 - 1920 * z ** 3 - 945 * z) / 92160
    return z + g1 / df + g2 / df ** 2 + g3 / df ** 3 + g4 / df ** 4


def load(pattern):
    rows = {}
    for f in sorted(glob.glob(os.path.join(ROOT, pattern))):
        for line in open(f):
            if line.strip():
                r = json.loads(line)
                rows[(r["task_id"], r["trial"])] = int(bool(r["success"]))
    return rows


D = "logs/libero_env_parity/debug_env_shift/readout/dl/eval/{}/plus_camera_libero_spatial/w*.jsonl"
p1, p2 = load(D.format("step_10000_plus")), load(D.format("step_10000_plus_r2"))
b0 = load("zp_work/libero_eps/B0_spd5_s0_s17_k10/eval/step_10000_plus/plus_camera_libero_spatial/w*.jsonl")
keys = sorted(p1)
n = len(keys)
y = [[b0[k], p1[k], p2[k]] for k in keys]
vbar = sum((r[1] - r[2]) ** 2 for r in y) / 2 / n
P = [sum(r[i] for r in y) / n for i in range(3)]
d12 = P[1] - P[2]
s2_12 = (d12 ** 2 - 2 * vbar / n) / 2
m = sum(P) / 3
varP = sum((x - m) ** 2 for x in P) / 2
s2_3 = varP - vbar / n
print(f"+Cam pass means banked/pass1/pass2 = {100*P[0]:.2f} / {100*P[1]:.2f} / {100*P[2]:.2f}; vbar = {vbar:.4f}; vbar/n = {100*100*vbar/n:.2f} pts^2")
print(f"pass1 - pass2 = {100*d12:.2f} pts; SD expected without pass effects = {100*math.sqrt(2*vbar/n):.2f} pts; "
      f"chi2(1) = {d12**2/(2*vbar/n):.2f}")
print(f"sigma_pass^2 estimates: from pass1/pass2 {1e4*s2_12:.2f} pts^2 (sigma {100*math.sqrt(max(s2_12,0)):.2f}); "
      f"from banked+pass1+pass2 {1e4*s2_3:.2f} pts^2 (sigma {100*math.sqrt(max(s2_3,0)):.2f}); chi2(2) = {2*varP/(vbar/n):.2f}")

v_cam = vbar / 376
v_sp_lo, v_sp_hi = 0.8 * vbar / 500, vbar / 500
w_cam, w_sp = 376 / 876, 500 / 876
print("\nOne-sided alpha 0.05, power 0.8. Columns: k passes per arm; SE and MDD in points for +Cam, Spatial (vbar x1.0), pooled.")
for sig in (0.0, 1.0, 2.2):
    s2 = (sig / 100) ** 2
    print(f"\nsigma_pass = {sig:.1f} pts")
    print(" k | +Cam SE  MDD  (df) | Spatial SE  MDD  (df) | pooled SE  MDD  (df)")
    for k in (3, 4, 5, 6, 8, 10):
        df_s = 2 * (k - 1)
        ve_cam, ve_sp = v_cam + s2, v_sp_hi + s2
        var_cam, var_sp = 2 * ve_cam / k, 2 * ve_sp / k
        a_cam, a_sp = w_cam ** 2 * var_cam, w_sp ** 2 * var_sp
        var_pool = a_cam + a_sp
        df_pool = var_pool ** 2 / (a_cam ** 2 / df_s + a_sp ** 2 / df_s)
        def mdd(var, df):
            return 100 * math.sqrt(var) * (t_ppf(0.95, df) + t_ppf(0.80, df))
        print(f" {k:2d} | {100*math.sqrt(var_cam):4.2f} {mdd(var_cam, df_s):5.2f} ({df_s:2d}) | "
              f"{100*math.sqrt(var_sp):4.2f} {mdd(var_sp, df_s):5.2f} ({df_s:2d}) | "
              f"{100*math.sqrt(var_pool):4.2f} {mdd(var_pool, df_pool):5.2f} ({df_pool:4.1f})")
