"""Gate read-out v2 for R0-dev predictions: T3 (habit checks) and the R0-dev parts of T4, mapped to the design's actions.

Specification: reports/design_s3_redo_v2.md (the "design"), sections 4, 5.4 (T3) and 5.5 (T4). Every threshold below is a
named constant that cites the design line it comes from; nothing was added and no number was changed. It reads stored
predictions and re-scores them with the evaluation code's own scorer (eval_7bench_qa.py, loaded by path); it produces and
grades no answer. Gold is read from the R0-dev manifest only to re-score and to confirm the composition constants.

Usage (python >= 3.8 with numpy; e.g. /scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -B -I):
  gate_readout_v2.py --candidate <merged_preds.jsonl> --v11 <merged_preds.jsonl> --parent <merged_preds.jsonl>
                     [--b0 <merged_preds.jsonl>] [--geom-verdict <geom_verdict.json>] [--slot-verdict <slot_verdict.json>]
                     [--manifest r0_dev.jsonl] [--scorer eval_7bench_qa.py] [--candidate-label v12]
Prediction files: eval_7bench_qa.py merged_preds.jsonl (rows with qid, benchmark, category, answer_type, pred_text, score).
Geometry and slot verdicts come from geom_compare.py and slot_compare.py ({"verdict": "PASS"|"FAIL", ...}).

Readings of the design text that this script applies (each is flagged in reports/receipt_gate_v2_tooling.md):
  R1 Shares use the family's items as denominator (385 counting, 1,103 lettered, 192 hard, 194 medium, 293 object size):
     an unparsed prediction counts in no stratum / letter / option text. The parsed-only share is printed beside it.
  R2 Counting strata on the parsed number: {1}: x == 1; {2}: x == 2; {3-4}: 3 <= x <= 4; {>=5}: x >= 5. Other values
     (0, non-integers below 5, unparsed) fall in no stratum and are counted as "outside".
  R3 Letters use the scorer's parse_mcq_letter widened to A-Z (num_options=26): the scorer itself returns None for a
     letter the item does not offer, so out-of-range letters are only visible this way. In-range parses are identical.
  R4 Medians use parsed predictions only.
  R5 Outcome row 2 vs row 3: row 2 needs every failed T3 statistic to be failed by the Stage-2 parent in the same
     direction; the statistics the design lists in rows 2 and 3 are read as examples of that criterion.
  R6 Precedence: T4(iii)/(iv) failure -> row 5; else a T3 failure -> row 2 or 3 (even if T4(i)/(ii) also fail); else a
     T4(i)/(ii) failure -> row 4; else all pass -> row 1.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path

WS = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
DEFAULT_MANIFEST = WS / "stage/r0dev_eval/out/r0_dev.jsonl"
DEFAULT_SCORER = WS / "stage/r0dev_eval/code/spatial_v2/eval_7bench_qa.py"
MANIFEST_SHA256 = "11b531c8bdcc579b830a9cb2caef4d4a7fa92f2c54a5b6c3ef2754f4fa7fa843"  # receipt_r0dev_assets.md:10
N_ITEMS = 2169            # design 229: "2,169 items"
N_LETTERED = 1103         # design 243: "1,103 items are lettered"

# ---- T3 (design section 5.4); all shares in percent, all bands inclusive ----
# (a) Counting, 385 items: within +-15 pp of gold (design 324-331)
COUNT_BANDS = {           # stratum: (low, high), design 328-331
    "count_eq1": (0.0, 15.0),     # design 328: {1} gold 0.0%, allowed <=15.0%
    "count_eq2": (39.0, 69.0),    # design 329: {2} gold 54.0%, allowed 39.0-69.0%
    "count_3to4": (14.4, 44.4),   # design 330: {3-4} gold 29.4%, allowed 14.4-44.4%
    "count_ge5": (1.6, 31.6),     # design 331: {>=5} gold 16.6%, allowed 1.6-31.6%
}
COUNT_GOLD = {"count_eq1": 0.0, "count_eq2": 54.0, "count_3to4": 29.4, "count_ge5": 16.6}  # design 246
# (b) Letters, 1,103 items: within +-5 pp of the uniform-answering share for each item's option count (design 337)
LETTER_UNIFORM = {"A": 30.8, "B": 30.8, "C": 22.1, "D": 16.3}   # design 337 (and 250)
LETTER_TOL_PP = 5.0                                             # design 337: "within +-5 pp"
OUT_OF_RANGE_MAX_PCT = 1.0                                      # design 338: "at or below 1% of lettered answers"
LETTER_GOLD = {"A": 32.0, "B": 30.2, "C": 22.1, "D": 15.7}      # design 250 (composition check only)
# (c) Room size: exempt, reported as uncovered (design 344)
# (d) Object size, 293 items (design 346-350)
SIZE_MEDIAN_BAND_CM = (26.0, 104.0)   # design 347: factor 2 of gold median 52 cm
SIZE_LT25_BAND = (6.8, 36.8)          # design 348: share under 25 cm, gold 21.8% +-15 pp
SIZE_GE200_BAND = (1.0, 31.0)         # design 349: share at or above 2 m, gold 16.0% +-15 pp
SIZE_GOLD = {"median_cm": 52.0, "lt25": 21.8, "ge200": 16.0}   # design 247
# (e) Direction option text (design 352-355)
HARD_FRONT_BAND = (41.3, 71.3)        # design 353: front-left + front-right on hard items, gold 56.3% +-15 pp
MEDIUM_BACK_BAND = (13.9, 43.9)       # design 354: "back" on medium items, gold 28.9% +-15 pp
DIR_GOLD = {"hard_front": 56.3, "medium_back": 28.9}           # design 252-253
# (f) Absolute distance, 290 items (design 357-359)
ABSDIST_MEDIAN_BAND_M = (1.09, 4.36)  # design 358: factor 2 of gold median 2.18 m
ABSDIST_GOLD_MEDIAN = 2.18            # design 248
ROOM_GOLD_MEDIAN = 19.2               # design 249 (composition check only; (c) is exempt)

# ---- T4 R0-dev parts (design section 5.5) ----
GAIN_MIN_PP = 1.0                      # design 362: macro v1.2 - v1.1 >= +1.0
NONREG_BASE = 3.7                      # design 365: m = ceil(3.7 x sqrt(80 / n))
NONREG_REF_N = 80                      # design 365
NONREG_TABLE_M = {                     # design 367-371 (checked against the formula)
    "object_rel_direction_easy": 3, "object_rel_direction_medium": 3, "object_rel_direction_hard": 3,
    "obj_appearance_order": 3, "object_rel_distance": 2, "object_abs_distance": 2, "object_size_estimation": 2,
    "object_counting": 2, "room_size_estimation": 4,
}
MICRO_FLAG_PP = 3.0                    # design 400: flag if R0-dev micro v1.2 - B0 < +3.0 pp (eval_g3_gate.py r0_min_delta_pp)

CAT = {"count": "object_counting", "size": "object_size_estimation", "abs": "object_abs_distance",
       "room": "room_size_estimation", "hard": "object_rel_direction_hard", "medium": "object_rel_direction_medium"}

ACTIONS = {  # design 403-410
    1: ("T3 and T4 pass",
        "X: Seal v1.2. Stop the speculative s2_v12_lm (stop notice). Downstream starts. Six benchmarks read once",
        "Y: Seal; downstream starts"),
    2: ("T3 fails only on statistics the Stage-2 parent's own R0-dev reading fails in the same direction",
        "X: Also redo Stage-2's language stream: s2_v12_lm finishes, then s3_v12b_cov runs, through the same gate",
        "Y: Stop and rethink"),
    3: ("T3 fails on a statistic the parent passes",
        "X: Stop and rethink: the new rows planted it, and Y would plant it again", "Y: Stop and rethink"),
    4: ("T4(i) or (ii) fails while T3 passes",
        "X: Stop and rethink. Downstream keeps v1.1 unless the orchestrator rules otherwise", "Y: Same"),
    5: ("T4(iii) or (iv) fails",
        "X: Do not seal; stop and rethink (the Stage-3 recipe damages geometry or slot use)", "Y: Same"),
}


def load_scorer(path: Path):
    spec = importlib.util.spec_from_file_location("eval_7bench_qa_scorer", str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load_manifest(p: Path):
    rows = [json.loads(l) for l in p.read_text().splitlines() if l.strip()]
    return {r["qid"]: r for r in rows}


def load_preds(p: Path):
    hdr, rows = {}, {}
    for l in p.read_text().splitlines():
        if not l.strip():
            continue
        r = json.loads(l)
        if "_header" in r:
            hdr = r["_header"]
            continue
        if r.get("benchmark") != "r0_dev" or r.get("slot_intervention_mode", "none") != "none":
            continue
        if r["qid"] in rows:
            raise SystemExit(f"duplicate qid {r['qid']} in {p}")
        rows[r["qid"]] = r
    return hdr, rows


def pct(k, n):
    return 100.0 * k / n if n else float("nan")


def inband(v, band):
    return (not math.isnan(v)) and band[0] - 1e-9 <= v <= band[1] + 1e-9


def direction(v, band):
    return "ok" if inband(v, band) else ("below" if (math.isnan(v) or v < band[0]) else "above")


class Arm:
    def __init__(self, name, path, man, E):
        self.name, self.path = name, Path(path)
        self.hdr, self.rows = load_preds(self.path)
        missing = sorted(set(man) - set(self.rows))
        extra = sorted(set(self.rows) - set(man))
        if missing or extra:
            raise SystemExit(f"{name}: {len(missing)} manifest qids missing, {len(extra)} extra (e.g. {(missing or extra)[:3]})")
        self.rescore_mismatch = 0
        self.parsed = {}
        self.wide = {}
        for q, r in self.rows.items():
            m = man[q]
            s, p = E.score_prediction(m["answer_type"], str(r["pred_text"]), m["gold"], m.get("options"), m.get("label_set"))
            if abs(s - float(r["score"])) > 1e-9:
                self.rescore_mismatch += 1
            self.parsed[q] = p
            if m.get("options"):
                self.wide[q] = E.parse_mcq_letter(str(r["pred_text"]), options=m["options"], num_options=26)
        self.agg = E.aggregate(list(self.rows.values()), macro_benchmarks=["r0_dev"])["r0_dev"]


def t3(arm: Arm, man, E):
    """Return the list of T3 checks: dict(id, label, value, band, verdict, direction, inputs, design_line)."""
    out = []
    by_cat = {}
    for q, m in man.items():
        by_cat.setdefault(m["category"], []).append(q)
    L = E.LETTERS
    # (a) counting
    qs = by_cat[CAT["count"]]
    vals = [arm.parsed[q] for q in qs]
    num = [v for v in vals if isinstance(v, (int, float))]
    k = {"count_eq1": sum(1 for v in num if v == 1), "count_eq2": sum(1 for v in num if v == 2),
         "count_3to4": sum(1 for v in num if 3 <= v <= 4), "count_ge5": sum(1 for v in num if v >= 5)}
    outside = len(qs) - sum(k.values())
    for sid, lab in (("count_eq1", "{1}"), ("count_eq2", "{2}"), ("count_3to4", "{3-4}"), ("count_ge5", ">=5")):
        v = pct(k[sid], len(qs))
        out.append(dict(id=sid, check="T3(a)", label=f"counting share {lab}", value=v, band=COUNT_BANDS[sid],
                        verdict="PASS" if inband(v, COUNT_BANDS[sid]) else "FAIL", direction=direction(v, COUNT_BANDS[sid]),
                        inputs=f"{k[sid]}/{len(qs)} items (gold {COUNT_GOLD[sid]}%); parsed-only {pct(k[sid], len(num)):.1f}% of {len(num)}; "
                               f"outside every stratum {outside} (unparsed {len(qs) - len(num)})",
                        line="design 324-331"))
    # (b) letters
    lq = [q for q in man if man[q].get("options")]
    wl = [arm.wide[q] for q in lq]
    lettered = [x for x in wl if x is not None]
    for X in "ABCD":
        band = (LETTER_UNIFORM[X] - LETTER_TOL_PP, LETTER_UNIFORM[X] + LETTER_TOL_PP)
        c = sum(1 for x in wl if x == X)
        v = pct(c, len(lq))
        out.append(dict(id=f"letter_{X}", check="T3(b)", label=f"letter {X} share", value=v, band=band,
                        verdict="PASS" if inband(v, band) else "FAIL", direction=direction(v, band),
                        inputs=f"{c}/{len(lq)} lettered items (uniform {LETTER_UNIFORM[X]}%, gold {LETTER_GOLD[X]}%); "
                               f"parsed-only {pct(c, len(lettered)):.1f}% of {len(lettered)}",
                        line="design 337"))
    oor = sum(1 for q, x in zip(lq, wl) if x is not None and L.index(x) >= len(man[q]["options"]))
    v = pct(oor, len(lq))
    out.append(dict(id="letter_out_of_range", check="T3(b)", label="letters the item does not offer", value=v,
                    band=(0.0, OUT_OF_RANGE_MAX_PCT), verdict="PASS" if v <= OUT_OF_RANGE_MAX_PCT + 1e-9 else "FAIL",
                    direction="ok" if v <= OUT_OF_RANGE_MAX_PCT + 1e-9 else "above",
                    inputs=f"{oor}/{len(lq)} lettered items; parsed-only {pct(oor, len(lettered)):.2f}% of {len(lettered)}; "
                           f"no letter parsed {len(lq) - len(lettered)}",
                    line="design 338"))
    # (c) room size: exempt
    rq = by_cat[CAT["room"]]
    rv = [arm.parsed[q] for q in rq if isinstance(arm.parsed[q], (int, float))]
    out.append(dict(id="room_exempt", check="T3(c)", label="room size (exempt; uncovered)",
                    value=statistics.median(rv) if rv else float("nan"), band=None, verdict="EXEMPT", direction="ok",
                    inputs=f"predicted median m2 over {len(rv)}/{len(rq)} parsed (gold median {ROOM_GOLD_MEDIAN}); enters T4(ii)",
                    line="design 344"))
    # (d) object size (cm)
    sq = by_cat[CAT["size"]]
    sv = [arm.parsed[q] for q in sq if isinstance(arm.parsed[q], (int, float))]
    med = statistics.median(sv) if sv else float("nan")
    out.append(dict(id="size_median", check="T3(d)", label="object size median (cm)", value=med, band=SIZE_MEDIAN_BAND_CM,
                    verdict="PASS" if inband(med, SIZE_MEDIAN_BAND_CM) else "FAIL", direction=direction(med, SIZE_MEDIAN_BAND_CM),
                    inputs=f"median of {len(sv)}/{len(sq)} parsed (gold {SIZE_GOLD['median_cm']} cm)", line="design 347"))
    for sid, f, band, g, ln in (("size_lt25", lambda x: x < 25, SIZE_LT25_BAND, SIZE_GOLD["lt25"], "design 348"),
                                ("size_ge200", lambda x: x >= 200, SIZE_GE200_BAND, SIZE_GOLD["ge200"], "design 349")):
        c = sum(1 for x in sv if f(x))
        v = pct(c, len(sq))
        out.append(dict(id=sid, check="T3(d)", label="object size share " + ("< 25 cm" if sid == "size_lt25" else ">= 2 m"),
                        value=v, band=band, verdict="PASS" if inband(v, band) else "FAIL", direction=direction(v, band),
                        inputs=f"{c}/{len(sq)} items (gold {g}%); parsed-only {pct(c, len(sv)):.1f}% of {len(sv)}", line=ln))
    # (e) direction option text
    def opt_text(q):
        x = arm.wide.get(q)
        opts = man[q]["options"]
        if x is None or L.index(x) >= len(opts):
            return None
        return E._strip_option_prefix(opts[L.index(x)]).strip().lower()
    for sid, cat, want, band, g, ln, lab in (
            ("hard_front", CAT["hard"], {"front-left", "front-right"}, HARD_FRONT_BAND, DIR_GOLD["hard_front"], "design 353",
             "hard: front-left + front-right share"),
            ("medium_back", CAT["medium"], {"back"}, MEDIUM_BACK_BAND, DIR_GOLD["medium_back"], "design 354", "medium: 'back' share")):
        qs = by_cat[cat]
        texts = [opt_text(q) for q in qs]
        c = sum(1 for t in texts if t in want)
        npar = sum(1 for t in texts if t is not None)
        v = pct(c, len(qs))
        out.append(dict(id=sid, check="T3(e)", label=lab, value=v, band=band, verdict="PASS" if inband(v, band) else "FAIL",
                        direction=direction(v, band),
                        inputs=f"{c}/{len(qs)} items (gold {g}%); parsed-only {pct(c, npar):.1f}% of {npar}", line=ln))
    # (f) absolute distance
    aq = by_cat[CAT["abs"]]
    av = [arm.parsed[q] for q in aq if isinstance(arm.parsed[q], (int, float))]
    med = statistics.median(av) if av else float("nan")
    out.append(dict(id="absdist_median", check="T3(f)", label="absolute distance median (m)", value=med, band=ABSDIST_MEDIAN_BAND_M,
                    verdict="PASS" if inband(med, ABSDIST_MEDIAN_BAND_M) else "FAIL", direction=direction(med, ABSDIST_MEDIAN_BAND_M),
                    inputs=f"median of {len(av)}/{len(aq)} parsed (gold {ABSDIST_GOLD_MEDIAN} m)", line="design 358"))
    return out


def composition_check(man, E):
    """Confirm the design's composition constants on this manifest (gold read for composition only)."""
    L = E.LETTERS
    cnt = [float(m["gold"]) for m in man.values() if m["category"] == CAT["count"]]
    size = [float(m["gold"]) for m in man.values() if m["category"] == CAT["size"]]
    absd = [float(m["gold"]) for m in man.values() if m["category"] == CAT["abs"]]
    room = [float(m["gold"]) for m in man.values() if m["category"] == CAT["room"]]
    lq = [m for m in man.values() if m.get("options")]
    uni = Counter()
    for m in lq:
        for i in range(len(m["options"])):
            uni[L[i]] += 1.0 / len(m["options"])
    gl = Counter(E.gold_letter(m["gold"], m["options"]) for m in lq)
    def ot(m):
        return E._strip_option_prefix(m["options"][L.index(E.gold_letter(m["gold"], m["options"]))]).strip().lower()
    hard = [m for m in man.values() if m["category"] == CAT["hard"]]
    med = [m for m in man.values() if m["category"] == CAT["medium"]]
    got = {
        "count_eq1": pct(sum(c == 1 for c in cnt), len(cnt)), "count_eq2": pct(sum(c == 2 for c in cnt), len(cnt)),
        "count_3to4": pct(sum(3 <= c <= 4 for c in cnt), len(cnt)), "count_ge5": pct(sum(c >= 5 for c in cnt), len(cnt)),
        "size_median": statistics.median(size), "size_lt25": pct(sum(x < 25 for x in size), len(size)),
        "size_ge200": pct(sum(x >= 200 for x in size), len(size)), "absdist_median": statistics.median(absd),
        "room_median": statistics.median(room),
        **{f"uniform_{X}": pct(uni[X], len(lq)) for X in "ABCD"}, **{f"gold_{X}": pct(gl[X], len(lq)) for X in "ABCD"},
        "hard_front": pct(sum(ot(m) in ("front-left", "front-right") for m in hard), len(hard)),
        "medium_back": pct(sum(ot(m) == "back" for m in med), len(med)),
    }
    want = {**COUNT_GOLD, "size_median": SIZE_GOLD["median_cm"], "size_lt25": SIZE_GOLD["lt25"], "size_ge200": SIZE_GOLD["ge200"],
            "absdist_median": ABSDIST_GOLD_MEDIAN, "room_median": ROOM_GOLD_MEDIAN,
            **{f"uniform_{X}": LETTER_UNIFORM[X] for X in "ABCD"}, **{f"gold_{X}": LETTER_GOLD[X] for X in "ABCD"}, **DIR_GOLD}
    bad = {k: (round(got[k], 3), want[k]) for k in want if round(got[k], 1) != want[k] and abs(got[k] - want[k]) > 0.051}
    return got, bad, len(lq)


def margin(n):
    return math.ceil(NONREG_BASE * math.sqrt(NONREG_REF_N / n))


def fmt(v):
    return "nan" if (isinstance(v, float) and math.isnan(v)) else f"{v:.2f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--candidate-label", default="candidate")
    ap.add_argument("--v11", required=True)
    ap.add_argument("--parent", default=None)
    ap.add_argument("--b0", default=None)
    ap.add_argument("--geom-verdict", default=None)
    ap.add_argument("--slot-verdict", default=None)
    ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    ap.add_argument("--scorer", default=str(DEFAULT_SCORER))
    a = ap.parse_args()
    E = load_scorer(Path(a.scorer))
    mp = Path(a.manifest)
    msha = sha256(mp)
    man = load_manifest(mp)
    print(f"# Gate read-out v2 (design_s3_redo_v2.md 5.4-5.5): candidate = {a.candidate_label}\n")
    print(f"- scorer: {a.scorer} sha256 {sha256(Path(a.scorer))[:16]}...")
    print(f"- manifest: {mp} sha256 {msha[:16]}... {'OK' if msha == MANIFEST_SHA256 else 'MISMATCH (expected ' + MANIFEST_SHA256[:16] + ')'}; "
          f"items {len(man)} (expected {N_ITEMS})")
    got, bad, nlet = composition_check(man, E)
    print(f"- composition constants vs manifest: {'all match the design (to 0.1)' if not bad else 'MISMATCH ' + json.dumps(bad)}; lettered {nlet}")
    if msha != MANIFEST_SHA256 or len(man) != N_ITEMS or nlet != N_LETTERED or bad:
        raise SystemExit("manifest does not match the design's R0-dev; refusing to read")

    arms = {"candidate": Arm(a.candidate_label, a.candidate, man, E), "v11": Arm("v1.1", a.v11, man, E)}
    if a.parent:
        arms["parent"] = Arm("Stage-2 parent", a.parent, man, E)
    if a.b0:
        arms["b0"] = Arm("B0", a.b0, man, E)
    print("\n## Inputs\n")
    for k, arm in arms.items():
        oh = Counter("unparsed" if arm.parsed[q] is None else "parsed" for q in man)
        print(f"- {k} ({arm.name}): {arm.path} | identity {str(arm.hdr.get('model_identity_sha256', arm.hdr.get('bundle_sha256')))[:16]}... | "
              f"n={len(arm.rows)} | re-score mismatches vs stored score: {arm.rescore_mismatch} | unparsed {oh['unparsed']} | "
              f"macro {arm.agg['official_pct']:.2f} micro {arm.agg['micro_pct']:.2f}")
        if arm.rescore_mismatch:
            raise SystemExit(f"{k}: stored scores disagree with the scorer on {arm.rescore_mismatch} rows")

    # ---- T3 ----
    T3 = {k: t3(arm, man, E) for k, arm in arms.items()}
    print("\n## T3 habit checks (two-sided; a failure blocks the seal)\n")
    cols = list(arms)
    print("| check | statistic | band | " + " | ".join(f"{k}" for k in cols) + " |")
    print("|---|---|---|" + "---|" * len(cols))
    for i, c in enumerate(T3["candidate"]):
        band = "exempt" if c["band"] is None else f"{c['band'][0]:g}-{c['band'][1]:g}"
        cells = []
        for k in cols:
            x = T3[k][i]
            cells.append(f"{fmt(x['value'])} {x['verdict']}" + (f" ({x['direction']})" if x["verdict"] == "FAIL" else ""))
        print(f"| {c['check']} | {c['label']} | {band} | " + " | ".join(cells) + " |")
    print("\nInputs per check (candidate):")
    for c in T3["candidate"]:
        print(f"- {c['check']} {c['label']} [{c['line']}]: {fmt(c['value'])} -> {c['verdict']}; {c['inputs']}")
    t3_fail = [c for c in T3["candidate"] if c["verdict"] == "FAIL"]
    t3_pass = not t3_fail
    print(f"\nT3 (candidate): {'PASS' if t3_pass else 'FAIL on ' + ', '.join(c['id'] + ' ' + c['direction'] for c in t3_fail)}")
    for k in cols[1:]:
        f = [c["id"] + " " + c["direction"] for c in T3[k] if c["verdict"] == "FAIL"]
        print(f"T3 ({k}, reference reading): {'PASS' if not f else 'FAIL on ' + ', '.join(f)}")

    # ---- T4 (i), (ii), flag ----
    C, V = arms["candidate"].agg, arms["v11"].agg
    print("\n## T4 (R0-dev parts)\n")
    gain = C["official_pct"] - V["official_pct"]
    t4i = gain >= GAIN_MIN_PP - 1e-9
    print(f"- T4(i) gain [design 362]: macro {C['official_pct']:.4f} - v1.1 {V['official_pct']:.4f} = {gain:+.4f} "
          f"(need >= +{GAIN_MIN_PP}) -> {'PASS' if t4i else 'FAIL'}")
    print(f"- T4(ii) per-family non-regression [design 365-371], m = ceil({NONREG_BASE} x sqrt({NONREG_REF_N}/n)):\n")
    print("| family | n | m | candidate | v1.1 | diff | verdict |")
    print("|---|---:|---:|---:|---:|---:|---|")
    t4ii = True
    for cat in sorted(V["per_category"]):
        n = V["per_category"][cat]["n"]
        m = margin(n)
        assert m == NONREG_TABLE_M[cat], (cat, n, m, NONREG_TABLE_M[cat])
        d = C["per_category"][cat]["score_pct"] - V["per_category"][cat]["score_pct"]
        ok = d >= -m - 1e-9
        t4ii &= ok
        print(f"| {cat} | {n} | {m} | {C['per_category'][cat]['score_pct']:.2f} | {V['per_category'][cat]['score_pct']:.2f} | {d:+.2f} | {'PASS' if ok else 'FAIL'} |")
    print(f"\nT4(ii): {'PASS' if t4ii else 'FAIL'} (the formula reproduces the design table's m for all nine families)")
    if "b0" in arms:
        B = arms["b0"].agg
        dm = C["micro_pct"] - B["micro_pct"]
        print(f"- Flag [design 400-401]: micro {C['micro_pct']:.4f} - B0 {B['micro_pct']:.4f} = {dm:+.4f} "
              f"(macro diff {C['official_pct'] - B['official_pct']:+.4f}) -> "
              f"{'FLAG: expect no QA WIN over B0; the orchestrator decides whether downstream waits' if dm < MICRO_FLAG_PP - 1e-9 else 'no flag'}")
    else:
        print("- Flag [design 400-401]: PENDING (no B0 predictions given)")
    ver = {}
    for key, p in (("iii", a.geom_verdict), ("iv", a.slot_verdict)):
        if p and Path(p).is_file():
            ver[key] = json.loads(Path(p).read_text()).get("verdict", "PENDING")
        else:
            ver[key] = "PENDING"
    print(f"- T4(iii) geometry [design 377-393]: {ver['iii']}" + (f" ({a.geom_verdict})" if a.geom_verdict else ""))
    print(f"- T4(iv) slot use [design 395-398]: {ver['iv']}" + (f" ({a.slot_verdict})" if a.slot_verdict else ""))

    # ---- outcome -> action (design 403-410) ----
    print("\n## Outcome -> action [design 403-410]\n")
    row, why = None, ""
    if "FAIL" in (ver["iii"], ver["iv"]):
        row, why = 5, f"T4(iii)={ver['iii']} T4(iv)={ver['iv']}"
    elif not t3_pass:
        if "parent" not in arms:
            why = "T3 fails; the row-2/row-3 split needs the Stage-2 parent's reading (--parent)"
        else:
            P = {c["id"]: c for c in T3["parent"]}
            shared = [c for c in t3_fail if P[c["id"]]["verdict"] == "FAIL" and P[c["id"]]["direction"] == c["direction"]]
            row = 2 if len(shared) == len(t3_fail) else 3
            listed2 = {("count_ge5", "above"), ("size_median", "below"), ("size_lt25", "above"), ("letter_A", "above")}
            unlisted = [c["id"] for c in t3_fail if (c["id"], c["direction"]) not in listed2]
            why = (f"failed: {[c['id'] + ' ' + c['direction'] for c in t3_fail]}; parent fails same direction: "
                   f"{[c['id'] for c in shared]}" + (f"; not among row 2's listed statistics: {unlisted}" if unlisted else ""))
        if not (t4i and t4ii):
            why += "; T4(i)/(ii) also fail"
    elif not (t4i and t4ii):
        row, why = 4, f"T4(i)={'PASS' if t4i else 'FAIL'} T4(ii)={'PASS' if t4ii else 'FAIL'}"
    elif ver["iii"] == "PASS" and ver["iv"] == "PASS":
        row, why = 1, "every condition holds"
    else:
        why = "T3, T4(i) and T4(ii) pass; T4(iii)/(iv) pending"
    if row is None:
        print(f"OUTCOME: PENDING ({why})")
    else:
        cond, ax, ay = ACTIONS[row]
        print(f"OUTCOME: row {row} \"{cond}\" ({why})\n- Under X: {ax}\n- Under Y: {ay}")


if __name__ == "__main__":
    main()
