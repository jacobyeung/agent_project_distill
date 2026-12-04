"""Habit forecast for n3m05 (lane spatial_v2_v11/n3m05_gate_prep): stage/n3_gate/habit_forecast_n3.py (sha256 221707698bc76b16) with two more R0-dev arms,
n3m05 (job 180152) and the matched control B1' primary, and a calibration against the holdout: for v12b_native, N3
and the control, the R1-dev band values that the two printed verdicts show (their aggregate T3 tables, typed in below;
no R1-dev file is read) beside each arm's own forecast. A forecast for the orchestrator and the user, not a gate input.

usage: python3 -B -I habit_forecast_n3m05.py      (prints aggregates only; reads no R1-dev file)
- R0-dev T3: the gate v2.1 read-out's own Arm and t3() (stage/gate_v2/gate_readout_v2_1.py, pinned), which load the R0-dev
  manifest and the scorer exactly as that gate did; nothing per item is printed.
- R1-dev forecast: each statistic's R0-dev conditional answer distribution given the item's gold bin (counting stratum, number
  of options, object-size bin, gold direction class), re-weighted by R1-dev's gold composition taken from the frozen gate's
  aggregate constants (stage/gate_v3/gate_readout_v3.py: COUNT_GOLD_K, LETTER_UNIFORM_FROZEN, SIZE_*_K, HARD_FRONT_K,
  MEDIUM_BACK_K, ABS_GOLD_MEDIAN_M); medians are scaled by the ratio of R1-dev's to R0-dev's gold median. It cannot see
  composition shifts inside a gold bin (R1-dev counting is 56% "multiple" questions against R0-dev's 25%).
"""
import hashlib
import importlib.util
import math
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

WS = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
PIN = {"stage/gate_v2/gate_readout_v2_1.py": None, "stage/gate_v3/gate_readout_v3.py":
       "3c3c9ed1f04b1e10ca86e75a60c998feae40e4b0400bad0e9c8ca04e50741280"}
ARMS = {"v1.2b raw prefix": WS / "logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z/candidate/x/out/merged_preds.jsonl",
        "v12b_native (r4)": WS / "logs/f5_layout/readout/r4/x/out/merged_preds.jsonl",
        "s3nn_native (N3)": WS / "logs/qa_n3_eval/readout/n3_r0_180064/x/out/merged_preds.jsonl",
        "n3m05": WS / "stage/n3m05_read/r0dev/r0dev_n3m05_native_180152/x/out/merged_preds.jsonl",
        "control B1' primary": WS / "logs/b1prime/r0dev_readout/primary/x/out/merged_preds.jsonl"}
SHA = {"v1.2b raw prefix": "c0cb4050368be98e8660fe850b6b7899e53c8f683245c8dd25ddee03ebb2970e",
       "v12b_native (r4)": "c0cb4050368be98e8660fe850b6b7899e53c8f683245c8dd25ddee03ebb2970e",
       "s3nn_native (N3)": "e58af63c1efccd3ec880a541c1e109102a2cfb368a2401cbc31406c42b35c428",
       "n3m05": "3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129",
       "control B1' primary": "2ecaebaba084aadf6e3cb18f2a4c8db66629a2128d450462e99639de91e8d95b"}


def load(name, rel):
    p = WS / rel
    if PIN[rel] and hashlib.sha256(p.read_bytes()).hexdigest() != PIN[rel]:
        raise SystemExit(f"{rel} differs from its pin")
    spec = importlib.util.spec_from_file_location(name, str(p))
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


G2 = load("gr21_habit", "stage/gate_v2/gate_readout_v2_1.py")
G3 = load("gr3_habit", "stage/gate_v3/gate_readout_v3.py")   # R1-dev aggregate constants only (no file of R1-dev is read)
if G2.sha256(G2.DEFAULT_MANIFEST) != G2.MANIFEST_SHA256:
    raise SystemExit("R0-dev manifest digest differs")
E = G2.load_scorer(G2.DEFAULT_SCORER)
man = G2.load_manifest(G2.DEFAULT_MANIFEST)
L = E.LETTERS


def num(v):
    """A gold or parsed value as a number (the manifest stores some golds as strings), else None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip())
    except ValueError:
        return None


def stratum(v):
    v = num(v)
    if v is None:
        return "none"
    return "1" if v == 1 else "2" if v == 2 else "3-4" if 3 <= v <= 4 else ">=5" if v >= 5 else "none"


def sbin(v):
    v = num(v)
    return None if v is None else "lt25" if v < 25 else "ge200" if v >= 200 else "mid"


def opt_text(arm, q):
    x = arm.letter.get(q)
    return None if x is None else E._strip_option_prefix(man[q]["options"][L.index(x)]).strip().lower()


def gold_text(q):
    g = man[q]["gold"]
    if isinstance(g, str) and len(g.strip()) == 1 and g.strip().upper() in L and man[q].get("options"):
        return E._strip_option_prefix(man[q]["options"][L.index(g.strip().upper())]).strip().lower()
    return str(g).strip().lower()


# R1-dev gold composition (aggregates from the frozen gate's constants)
r1_count = {"2": G3.COUNT_GOLD_K["count_eq2"] / G3.COUNT_N, "3-4": G3.COUNT_GOLD_K["count_3to4"] / G3.COUNT_N,
            ">=5": G3.COUNT_GOLD_K["count_ge5"] / G3.COUNT_N, "1": G3.COUNT_GOLD_K["count_eq1"] / G3.COUNT_N}
U = G3.LETTER_UNIFORM_FROZEN
r1_k = {4: 4 * U["D"] / 100, 3: 3 * (U["C"] - U["D"]) / 100, 2: 2 * (U["A"] - U["C"]) / 100}
r1_size = {"lt25": G3.SIZE_LT25_K / G3.SIZE_N, "ge200": G3.SIZE_GE200_K / G3.SIZE_N}
r1_size["mid"] = 1 - r1_size["lt25"] - r1_size["ge200"]
r1_hard = G3.HARD_FRONT_K / G3.HARD_N
r1_med = G3.MEDIUM_BACK_K / G3.MEDIUM_N
BANDS = {"count_eq1": G3.COUNT_BANDS["count_eq1"], "count_eq2": G3.COUNT_BANDS["count_eq2"], "count_3to4": G3.COUNT_BANDS["count_3to4"],
         "count_ge5": G3.COUNT_BANDS["count_ge5"], "count_none": G3.COUNT_NONE_BAND,
         "letter_A": (U["A"] - 5, U["A"] + 5), "letter_B": (U["B"] - 5, U["B"] + 5), "letter_C": (U["C"] - 5, U["C"] + 5),
         "letter_D": (U["D"] - 5, U["D"] + 5), "letter_out_of_range": (0.0, 1.0),
         "size_median": G3.SIZE_MEDIAN_BAND_CM, "size_lt25": G3.SIZE_LT25_BAND, "size_ge200": G3.SIZE_GE200_BAND,
         "hard_front": G3.HARD_FRONT_BAND, "medium_back": G3.MEDIUM_BACK_BAND, "absdist_median": G3.ABSDIST_MEDIAN_BAND_M}
by_cat = defaultdict(list)
for q, m in man.items():
    by_cat[m["category"]].append(q)
res = {}
for name, path in ARMS.items():
    arm = G2.Arm(name, name, path, man, E, SHA[name], ("bundle", "hf_baseline"))
    r0 = {c["id"]: c for c in G2.t3(arm, man, E)}
    fc = {}
    # counting: P(answer stratum | gold stratum) re-weighted by R1-dev gold strata
    cq = by_cat[G2.CAT["count"]]
    cond = defaultdict(Counter)
    for q in cq:
        cond[stratum(man[q]["gold"])][stratum(arm.parsed[q])] += 1
    if sum(cond["none"].values()):
        raise SystemExit(f"{name}: {sum(cond['none'].values())} counting golds not numeric")
    for sid, s in (("count_eq1", "1"), ("count_eq2", "2"), ("count_3to4", "3-4"), ("count_ge5", ">=5"), ("count_none", "none")):
        fc[sid] = 100 * sum(w * cond[g][s] / max(1, sum(cond[g].values())) for g, w in r1_count.items() if sum(cond[g].values()))
    # letters: P(letter | number of options) re-weighted by R1-dev's option-count mix
    lq = [q for q in man if man[q].get("options")]
    condk = defaultdict(Counter)
    for q in lq:
        k = len(man[q]["options"])
        x = arm.letter[q] if arm.letter[q] is not None else ("oor" if arm.oor[q] is not None else "none")
        condk[k][x] += 1
    for X in ("A", "B", "C", "D", "oor"):
        sid = f"letter_{X}" if X != "oor" else "letter_out_of_range"
        fc[sid] = 100 * sum(w * condk[k][X] / max(1, sum(condk[k].values())) for k, w in r1_k.items() if sum(condk[k].values()))
    # object size: P(answer bin | gold bin) re-weighted; median scaled by the gold-median ratio
    sq = by_cat[G2.CAT["size"]]
    conds = defaultdict(Counter)
    for q in sq:
        conds[sbin(man[q]["gold"])][sbin(arm.parsed[q]) or "none"] += 1
    if sum(conds[None].values()):
        raise SystemExit(f"{name}: {sum(conds[None].values())} size golds not numeric")
    for sid, b in (("size_lt25", "lt25"), ("size_ge200", "ge200")):
        fc[sid] = 100 * sum(w * conds[g][b] / max(1, sum(conds[g].values())) for g, w in r1_size.items() if sum(conds[g].values()))
    fc["size_median"] = r0["size_median"]["value"] * G3.SIZE_GOLD_MEDIAN_CM / G2.SIZE_GOLD["median_cm"]
    # direction text: P(answer in class | gold in class) re-weighted
    for sid, cat, want, share in (("hard_front", G2.CAT["hard"], {"front-left", "front-right"}, r1_hard),
                                  ("medium_back", G2.CAT["medium"], {"back"}, r1_med)):
        qs = by_cat[cat]
        cin, cout = Counter(), Counter()
        for q in qs:
            (cin if gold_text(q) in want else cout)[opt_text(arm, q) in want] += 1
        p_in = cin[True] / max(1, sum(cin.values()))
        p_out = cout[True] / max(1, sum(cout.values()))
        fc[sid] = 100 * (share * p_in + (1 - share) * p_out)
    fc["absdist_median"] = r0["absdist_median"]["value"] * G3.ABS_GOLD_MEDIAN_M / G2.ABSDIST_GOLD_MEDIAN
    res[name] = (r0, fc)


# R1-dev T3 values printed in the two verdicts (aggregate tables only): v12b_native's
# (logs/v12b_native/verdict_v3n_v12b_native/20261203T063657Z/verdict.md) and N3's
# (logs/n3_gate/verdict_v3s_s3nn_native/20261203T203112Z/verdict.md); the control's column is the same in both
PRINTED = {
    "v12b_native (r4)": dict(count_eq1=8.25, count_eq2=57.34, count_3to4=18.73, count_ge5=15.68, count_none=0.00, letter_A=32.74,
                             letter_B=32.31, letter_C=22.63, letter_D=12.33, letter_out_of_range=0.00, size_median=45.40,
                             size_lt25=17.79, size_ge200=18.34, hard_front=59.43, medium_back=30.05, absdist_median=1.45),
    "s3nn_native (N3)": dict(count_eq1=7.67, count_eq2=52.64, count_3to4=19.39, count_ge5=20.30, count_none=0.00, letter_A=31.16,
                             letter_B=32.66, letter_C=22.88, letter_D=13.30, letter_out_of_range=0.00, size_median=45.30,
                             size_lt25=24.06, size_ge200=18.89, hard_front=59.95, medium_back=29.22, absdist_median=1.39),
    "control B1' primary": dict(count_eq1=7.84, count_eq2=52.64, count_3to4=25.33, count_ge5=14.11, count_none=0.08, letter_A=32.79,
                                letter_B=31.16, letter_C=22.32, letter_D=13.73, letter_out_of_range=0.00, size_median=46.20,
                                size_lt25=16.96, size_ge200=18.99, hard_front=57.84, medium_back=24.40, absdist_median=1.50),
}
n0c, n0l = len(by_cat[G2.CAT["count"]]), sum(1 for q in man if man[q].get("options"))
n0s, n0h, n0m = len(by_cat[G2.CAT["size"]]), len(by_cat[G2.CAT["hard"]]), len(by_cat[G2.CAT["medium"]])
N_FAM = {**{s: (G3.COUNT_N, n0c) for s in ("count_eq1", "count_eq2", "count_3to4", "count_ge5", "count_none")},
         **{f"letter_{X}": (G3.N_LETTERED, n0l) for X in "ABCD"}, "letter_out_of_range": (G3.N_LETTERED, n0l),
         "size_lt25": (G3.SIZE_N, n0s), "size_ge200": (G3.SIZE_N, n0s), "hard_front": (G3.HARD_N, n0h), "medium_back": (G3.MEDIUM_N, n0m)}


def pfail(sid, f, lo, hi):
    margin = min(f - lo if lo > 0 else float("inf"), hi - f)
    if sid not in N_FAM or not math.isfinite(margin):
        return margin, None
    n1, n0 = N_FAM[sid]
    p_ = min(max(f / 100, 1e-4), 1 - 1e-4)
    se = 100 * math.sqrt(p_ * (1 - p_) * (1 / n1 + 1 / n0))
    return margin, 0.5 * math.erfc(margin / se / math.sqrt(2))


CAL = ("v12b_native (r4)", "s3nn_native (N3)", "control B1' primary")
print("| statistic | R1-dev band | n3m05 R0-dev | n3m05 forecast | P(fail) | shift: printed - forecast (v12b_native / N3 / control) | n3m05 forecast + mean shift | P(fail) after shift |")
print("|---|---|---:|---:|---:|---|---:|---:|")
OUTP = {}
for sid, (lo, hi) in BANDS.items():
    r0, fc = res["n3m05"][0].get(sid), res["n3m05"][1].get(sid)
    if r0 is None or fc is None:
        continue
    shifts = [PRINTED[a][sid] - res[a][1][sid] for a in CAL]
    ms = sum(shifts) / len(shifts)
    m0, p0 = pfail(sid, fc, lo, hi)
    m1, p1 = pfail(sid, fc + ms, lo, hi)
    OUTP[sid] = (p0, p1)
    f = lambda p: "-" if p is None else f"{p:.2f}"
    print(f"| {sid} | {lo:.2f}-{hi:.2f} | {r0['value']:.2f} {r0['verdict']} | {fc:.2f} | {f(p0)} | "
          + " / ".join(f"{s:+.2f}" for s in shifts) + f" | {fc + ms:.2f} | {f(p1)} |")
print()
print("| arm | count_eq1 R0-dev | its forecast for R1-dev | printed on R1-dev |")
print("|---|---:|---:|---:|")
for a in CAL + ("n3m05",):
    print(f"| {a} | {res[a][0]['count_eq1']['value']:.2f} | {res[a][1]['count_eq1']:.2f} | "
          + (f"{PRINTED[a]['count_eq1']:.2f}" if a in PRINTED else "not read (the holdout is not opened)") + " |")
for k, nm in ((0, "raw forecast"), (1, "forecast + mean shift")):
    ps = [OUTP[s][k] for s in OUTP if s.startswith("count_") and OUTP[s][k] is not None]
    allp = [OUTP[s][k] for s in OUTP if OUTP[s][k] is not None]
    print(f"T3a_counting n3m05 ({nm}): P(any counting band fails) between {max(ps):.2f} and {1 - math.prod(1 - p for p in ps):.2f}; "
          f"any T3 band: between {max(allp):.2f} and {1 - math.prod(1 - p for p in allp):.2f}")
eq = res["n3m05"]
sh = [PRINTED[a]["count_eq1"] - res[a][1]["count_eq1"] for a in CAL]
print(f"HABIT_FORECAST count_eq1 (R1-dev ceiling 15.00): n3m05 R0-dev {eq[0]['count_eq1']['value']:.2f} (FAIL vs 15.00), forecast "
      f"{eq[1]['count_eq1']:.2f}; printed on R1-dev: N3 {PRINTED['s3nn_native (N3)']['count_eq1']:.2f}, control "
      f"{PRINTED[chr(99) + 'ontrol B1' + chr(39) + ' primary']['count_eq1']:.2f}, v12b_native {PRINTED['v12b_native (r4)']['count_eq1']:.2f}; "
      f"the forecast over-predicted those three by {-max(sh):.2f} to {-min(sh):.2f} pp")
