"""Smallest detectable difference for the three-pass LIBERO protocol, from the per-episode data on disk.

Inputs (read only): banked B0/B1 single passes (zp_work/libero_eps/...), and the two rebuilt-environment B0 +Cam passes of
job 178331 (logs/libero_env_parity/debug_env_shift/readout/dl/eval/step_10000_plus{,_r2}/...).
Model: each episode e of an arm has a success probability p_e over run-to-run variation; a pass is one Bernoulli draw per
episode. Arm difference D = mean_e (m_{A,e} - m_{B,e}), m = mean over k passes. With no true difference,
Var(D) = 2 * vbar / (k * n), vbar = mean_e p_e (1 - p_e). Two unbiased estimators of vbar from the B0 data:
  (a) two passes: mean_e (y1 - y2)^2 / 2           (b) three runs: mean_e of the unbiased sample variance.
MDD = (z_alpha + z_beta) * SE_k, power 0.8; one-sided alpha 0.05 (z 1.645) and two-sided 0.05 (z 1.960).
A null simulation with p_e = per-episode mean of the three runs checks the analytic SE.
Usage: python -B -I mdd_two_pass.py <workspace root>
"""
import glob, json, math, os, random, sys

ROOT = sys.argv[1]
Z1, Z2, ZB = 1.6449, 1.9600, 0.8416


def load(pattern):
    rows = {}
    for f in sorted(glob.glob(os.path.join(ROOT, pattern))):
        for line in open(f):
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            k = (r["task_id"], r["trial"])
            assert k not in rows, (pattern, k)
            rows[k] = int(bool(r["success"]))
    return rows


B = "zp_work/libero_eps/{}_spd5_s0_s17_k10/eval/{}/w*.jsonl"
D = "logs/libero_env_parity/debug_env_shift/readout/dl/eval/{}/plus_camera_libero_spatial/w*.jsonl"
runs = {
    "banked_b0_cam": load(B.format("B0", "step_10000_plus/plus_camera_libero_spatial")),
    "pass1_b0_cam": load(D.format("step_10000_plus")),
    "pass2_b0_cam": load(D.format("step_10000_plus_r2")),
    "banked_b1_cam": load(B.format("B1", "step_10000_plus/plus_camera_libero_spatial")),
    "banked_b0_spatial": load(B.format("B0", "step_10000/libero_spatial")),
    "banked_b1_spatial": load(B.format("B1", "step_10000/libero_spatial")),
}
for k, v in runs.items():
    print(f"{k:20s} n={len(v)} success={sum(v.values())} rate={sum(v.values()) / max(len(v), 1):.4f}")

keys = sorted(runs["pass1_b0_cam"])
assert set(keys) == set(runs["pass2_b0_cam"]) == set(runs["banked_b0_cam"]) and len(keys) == 376
y1 = [runs["pass1_b0_cam"][k] for k in keys]
y2 = [runs["pass2_b0_cam"][k] for k in keys]
y0 = [runs["banked_b0_cam"][k] for k in keys]
n_cam = len(keys)
disc12 = sum(a != b for a, b in zip(y1, y2))
v_a = sum((a - b) ** 2 for a, b in zip(y1, y2)) / 2 / n_cam
s2 = []
pbar = []
for a, b, c in zip(y0, y1, y2):
    m = (a + b + c) / 3
    pbar.append(m)
    s2.append(((a - m) ** 2 + (b - m) ** 2 + (c - m) ** 2) / 2)
v_b = sum(s2) / n_cam
varying = sum(1 for p in pbar if 0 < p < 1)
print(f"\n+Cam B0: pass1 vs pass2 discordant {disc12}/{n_cam}; vbar (a) two passes = {v_a:.4f}; "
      f"vbar (b) banked+pass1+pass2 = {v_b:.4f}; episodes varying across the 3 runs = {varying}")

# Spatial: no replicate exists. Two assumptions: (S1) the +Cam vbar per episode; (S2) +Cam vbar scaled by the ratio of
# Bernoulli variances at the arms' mean success rates (banked B0: Spatial 0.872, +Cam 0.832).
r_sp = sum(runs["banked_b0_spatial"].values()) / len(runs["banked_b0_spatial"])
r_cam = sum(y0) / n_cam
scale = (r_sp * (1 - r_sp)) / (r_cam * (1 - r_cam))
print(f"Spatial vbar scale (S2) = {scale:.3f} (banked B0 rates Spatial {r_sp:.3f}, +Cam {r_cam:.3f})")


def se(vbar, n, k):
    return math.sqrt(2 * vbar / (k * n))


def table(label, vbar, n):
    print(f"\n{label}: vbar={vbar:.4f} n={n}")
    print(" k | SE (pts) | MDD one-sided 0.05, power 0.8 | MDD two-sided 0.05, power 0.8")
    for k in range(1, 7):
        s = 100 * se(vbar, n, k)
        print(f" {k} | {s:5.2f}    | {s * (Z1 + ZB):5.2f}                          | {s * (Z2 + ZB):5.2f}")
    for z, name in ((Z1, "one-sided"), (Z2, "two-sided")):
        need = 2 * vbar / n * ((z + ZB) / 0.03) ** 2
        print(f"   passes per arm for a 3.0-point MDD ({name}): {need:.2f} -> {math.ceil(need - 1e-9)}")


for lab, v in (("(a) two-pass", v_a), ("(b) three-run", v_b)):
    table(f"+Cam, vbar {lab}", v, 376)
    table(f"Spatial S1 (+Cam vbar), vbar {lab}", v, 500)
    table(f"Spatial S2 (scaled), vbar {lab}", v * scale, 500)
    pooled = (376 * v + 500 * v * scale) / 876
    table(f"Pooled 876 (+Cam vbar on +Cam, S2 on Spatial), vbar {lab}", pooled, 876)
    table(f"Pooled 876 (+Cam vbar everywhere), vbar {lab}", v, 876)

# Null simulation (+Cam): both arms draw from p_e = three-run mean; k = 3 passes each.
rng = random.Random(20261201)
for k in (1, 3):
    ds = []
    for _ in range(4000):
        tot = 0.0
        for p in pbar:
            a = sum(rng.random() < p for _ in range(k)) / k
            b = sum(rng.random() < p for _ in range(k)) / k
            tot += a - b
        ds.append(tot / n_cam)
    m = sum(ds) / len(ds)
    sd = math.sqrt(sum((x - m) ** 2 for x in ds) / (len(ds) - 1))
    print(f"\nnull simulation +Cam k={k}: SD(D) = {100 * sd:.2f} pts (analytic with p_e = 3-run mean: "
          f"{100 * math.sqrt(2 * sum(p * (1 - p) for p in pbar) / n_cam / (k * n_cam)):.2f})")
