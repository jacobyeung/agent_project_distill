"""Planning estimate for n3m05 on the two conditions N3 failed (lane spatial_v2_v11/n3m05_gate_prep): a copy of
stage/diag_dir_medium/third_look.py (sha256 70b3f38a806b917e) whose model, inputs and sim() are unchanged, run at
n3m05's measured development gain instead of x = 2 / 3 / 4, plus two scenarios that also move direction easy and hard by
their measured DevDir-98 gains. Its original description follows.

What a third look at the holdout would be worth (lane spatial_v2_v11/diag_direction_medium).

Inputs: ONLY the aggregates printed in the two verdict files (N3's verdict, T4(ii) and T4(v) tables) plus stated
assumptions. No holdout item, prediction or score file is read. Monte Carlo, 2,000,000 draws, seed 0.

The fix F is a new checkpoint that shows F - N3 = +x on DevDir-98 medium with the other families unchanged there.
Pass = both conditions the two verdicts failed:
  G1  medium floor against v1.1: F's holdout medium >= 57.01 - a, a = min(max(1, 2 x SE_F), 9), SE_F = room SE of
      F - v1.1 on medium. N3's SE was 1.43 (a = 2.86, floor 54.15); v12b_native's was 1.25 (a = 2.51 as printed; the
      strict scenario passes SE 1.25, floor 54.51).
  G2  matched control: the lower bounds of the macro and of the micro difference against B1', each with and without room
      size, all above -2.0. N3: without room size macro -0.9708 [-2.059, ...], micro -1.0098 [-2.075, ...]; with room
      size macro +1.2061 [-0.246, ...], micro -0.9008 [-1.966, ...]. Half-widths are kept as printed.
F's holdout numbers = N3's printed numbers + the realised paired change F - N3 on the holdout's items:
  medium change ~ N(delta, s_med^2); every other family's change ~ N(0, s_f^2) (unchanged in expectation; a new training
  run is not N3 item for item). s_f = the verdict's printed room SE of N3 - B1' for that family, used as a stand-in for
  the unprinted SE of a paired difference between two Spatial-V2 checkpoints; the seven other non-room families' noise
  is scaled by 1.173 so that the eight families together reproduce the printed SE of the macro without room size
  (0.553 from the printed interval; independent families at their printed SEs give 0.478). Families are drawn
  independently although they share rooms; the bound widths are N3's; the floor's SE is drawn between the two
  candidates' printed values. None of this is calibrated: the table is a sensitivity analysis, and it covers only the
  two conditions the verdicts failed (the habit bands, the gain, the geometry and the slot checks must pass again too).
Scenarios for delta, the fix's true effect on the holdout's medium population, given x seen on DevDir-98:
  A  the brief's literal premise: delta = x and the other families do not move at all (s_f = 0 for them).
  B  delta = x; the other families are re-drawn with their sampling noise.
  C  B, and x is itself measured with error: delta ~ N(x, s_d^2), s_d = 1.1 (planning value for a paired medium
     difference on DevDir-98; replace by the measured SE).
  D  C, and the fix was picked because it looked good on development data: prior delta ~ N(0, tau^2), tau = 2.0
     (an assumption: fix effects on medium mostly within +-4), so delta | x ~ N(x tau^2 / (tau^2 + s_d^2), tau^2 s_d^2 / (tau^2 + s_d^2)).
Also printed: the pass probability of a checkpoint with NO true medium effect (delta = 0), the gate's false-pass rate on
a third look, and the same with the stricter floor 54.50.

usage: python -B -I third_look.py
"""
import numpy as np

N = 2_000_000
rng = np.random.default_rng(0)
# verdict aggregates (N3 = s3nn_native, logs/n3_gate/verdict_v3s_s3nn_native/20261203T203112Z/verdict.md)
N3_MED, V11_MED = 52.79, 57.01
FAM = {  # family: (n items, room SE of N3 - B1' from the T4(v) table)
    "app_order": (1143, 2.03), "abs_dist": (1820, 0.83), "counting": (1212, 1.02), "dir_easy": (1328, 1.36),
    "dir_hard": (1326, 1.51), "dir_medium": (1328, 1.20), "rel_dist": (1146, 1.38), "obj_size": (1085, 1.14),
    "room_size": (58, 4.66)}
LB = {"macro_noRS": -2.059, "micro_noRS": -2.075, "macro_RS": -0.246, "micro_RS": -1.966}
# seven other families scaled so that sqrt(SCALE^2 * sum_others s_f^2 + s_medium^2) / 8 = 0.553
_oth = sum(v[1] ** 2 for k, v in FAM.items() if k not in ("dir_medium", "room_size"))
SCALE = (((0.553 * 8) ** 2 - FAM["dir_medium"][1] ** 2) / _oth) ** 0.5
others = [f for f in FAM if f not in ("dir_medium", "room_size")]
n_noRS = sum(FAM[f][0] for f in FAM if f != "room_size")
n_all = sum(v[0] for v in FAM.values())


def sim(delta, other_noise=True, floor_se=None):
    """delta: array of true medium effects (len N). -> pass probabilities."""
    med = delta + rng.normal(0, FAM["dir_medium"][1], N)
    oth = {f: (rng.normal(0, FAM[f][1] * SCALE, N) if other_noise else np.zeros(N)) for f in others}
    room = rng.normal(0, FAM["room_size"][1], N) if other_noise else np.zeros(N)
    se_f = rng.uniform(1.25, 1.43, N) if floor_se is None else np.full(N, floor_se)
    g1 = (N3_MED + med) >= (V11_MED - np.maximum(1.0, 2.0 * se_f))
    s_macro_no = (med + sum(oth.values())) / 8.0
    s_micro_no = (FAM["dir_medium"][0] * med + sum(FAM[f][0] * oth[f] for f in others)) / n_noRS
    s_macro_rs = (med + sum(oth.values()) + room) / 9.0
    s_micro_rs = (FAM["dir_medium"][0] * med + sum(FAM[f][0] * oth[f] for f in others) + FAM["room_size"][0] * room) / n_all
    g2 = ((LB["macro_noRS"] + s_macro_no > -2.0) & (LB["micro_noRS"] + s_micro_no > -2.0)
          & (LB["macro_RS"] + s_macro_rs > -2.0) & (LB["micro_RS"] + s_micro_rs > -2.0))
    return float(g1.mean()), float(g2.mean()), float((g1 & g2).mean())



# n3m05's development measurements (DevDir-98, 6,782 direction items, 97 rooms; N3M05_DD98, room-clustered 95% intervals)
X_MED, CI_MED = 2.25, (0.65, 3.86)
X_EASY, CI_EASY = 2.52, (0.89, 4.20)
X_HARD, CI_HARD = 2.22, (0.44, 4.05)
SE = lambda ci: (ci[1] - ci[0]) / (2 * 1.96)


def sim_dir(d_med, d_easy, d_hard, floor_se=None):
    """sim() with direction easy and hard also moved by d_easy, d_hard (arrays of true effects); every other family unchanged."""
    med = d_med + rng.normal(0, FAM["dir_medium"][1], N)
    oth = {f: rng.normal(0, FAM[f][1] * SCALE, N) for f in others}
    oth["dir_easy"] = oth["dir_easy"] + d_easy
    oth["dir_hard"] = oth["dir_hard"] + d_hard
    room = rng.normal(0, FAM["room_size"][1], N)
    se_f = rng.uniform(1.25, 1.43, N) if floor_se is None else np.full(N, floor_se)
    g1 = (N3_MED + med) >= (V11_MED - np.maximum(1.0, 2.0 * se_f))
    s_macro_no = (med + sum(oth.values())) / 8.0
    s_micro_no = (FAM["dir_medium"][0] * med + sum(FAM[f][0] * oth[f] for f in others)) / n_noRS
    s_macro_rs = (med + sum(oth.values()) + room) / 9.0
    s_micro_rs = (FAM["dir_medium"][0] * med + sum(FAM[f][0] * oth[f] for f in others) + FAM["room_size"][0] * room) / n_all
    g2 = ((LB["macro_noRS"] + s_macro_no > -2.0) & (LB["micro_noRS"] + s_micro_no > -2.0)
          & (LB["macro_RS"] + s_macro_rs > -2.0) & (LB["micro_RS"] + s_micro_rs > -2.0))
    return float(g1.mean()), float(g2.mean()), float((g1 & g2).mean())


def shrink(x, s, tau=2.0):
    return rng.normal(x * tau ** 2 / (tau ** 2 + s ** 2), np.sqrt(tau ** 2 * s ** 2 / (tau ** 2 + s ** 2)), N)


def main():
    s_m = SE(CI_MED)
    rows = [
        ("A: medium moves by exactly +2.25, nothing else moves", sim(np.full(N, X_MED), other_noise=False)),
        ("B: A, other families re-drawn with their sampling noise", sim(np.full(N, X_MED))),
        (f"C: B, +2.25 itself uncertain (SE {s_m:.2f}, measured)", sim(rng.normal(X_MED, s_m, N))),
        ("D: C, shrunk for selection (prior N(0, 2^2))", sim(shrink(X_MED, s_m))),
        ("E: C, and direction easy / hard also move by +2.52 / +2.22 (measured, with their SEs)",
         sim_dir(rng.normal(X_MED, s_m, N), rng.normal(X_EASY, SE(CI_EASY), N), rng.normal(X_HARD, SE(CI_HARD), N))),
        ("F: E, all three shrunk for selection (prior N(0, 2^2))",
         sim_dir(shrink(X_MED, s_m), shrink(X_EASY, SE(CI_EASY)), shrink(X_HARD, SE(CI_HARD)))),
        ("F with the stricter floor 54.51", sim_dir(shrink(X_MED, s_m), shrink(X_EASY, SE(CI_EASY)), shrink(X_HARD, SE(CI_HARD)), floor_se=1.25)),
    ]
    print("| scenario | medium floor vs v1.1 | matched control (all four lower bounds > -2.0) | both |")
    print("|---|---:|---:|---:|")
    for name, (g1, g2, both) in rows:
        print(f"| {name} | {g1:.2f} | {g2:.2f} | {both:.2f} |")
    g1, g2, both = sim(np.zeros(N))
    print(f"\nNo true medium effect (a re-roll of N3): floor {g1:.3f}, control {g2:.3f}, both {both:.3f}")
    d = dict((r[0].split(":")[0], r[1]) for r in rows)
    print("THIRD_LOOK_N3M05 " + "; ".join(f"{k}: floor {v[0]:.2f}, control {v[1]:.2f}, both {v[2]:.2f}" for k, v in d.items() if k in ("C", "D", "E", "F")))


if __name__ == "__main__":
    main()
