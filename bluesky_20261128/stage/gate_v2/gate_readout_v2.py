"""Gate read-out v2 for R0-dev predictions: T3 (habit checks) and the R0-dev parts of T4, mapped to the design's actions.

Specification: reports/design_s3_redo_v2.md (the "design"), sections 4, 5.4 (T3) and 5.5 (T4). Every threshold below is a
named constant that cites the design line it comes from; nothing was added and no number was changed. It reads stored
predictions and re-scores them with the evaluation code's own scorer (eval_7bench_qa.py, loaded by path); it produces and
grades no answer. Gold is read from the R0-dev manifest only to re-score and to confirm the composition constants.

Usage (python >= 3.8 with numpy; e.g. /scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -B -I):
  gate_readout_v2.py --candidate <merged_preds.jsonl> --candidate-sha <bundle weights sha256> --v11 <merged_preds.jsonl>
                     [--parent <merged_preds.jsonl>] [--b0 <merged_preds.jsonl>]
                     [--geom-verdict <geom_verdict.json>] [--slot-verdict <slot_verdict.json>]
                     [--manifest r0_dev.jsonl] [--scorer eval_7bench_qa.py] [--candidate-label v12]
Prediction files: eval_7bench_qa.py merged_preds.jsonl (header + rows with qid, benchmark, category, pred_text, score).
Every arm's header identity must equal its expected sha (candidate: --candidate-sha; references: constants below), and its
header model_source must be "bundle" (B0: "hf_baseline"); mock predictions are refused.
Geometry and slot verdicts (geom_compare.py / slot_compare.py output) count only if they name this candidate's and v1.1's
bundle shas; otherwise they are INVALID and the outcome stays PENDING.

Readings of open design text that this script applies (flagged in reports/receipt_gate_v2_tooling.md section 6):
  R1 Shares use the family's items as denominator (385 counting, 1,103 lettered, 192 hard, 194 medium, 293 object size):
     an unparsed prediction counts in no stratum / letter / option text. The parsed-only share is printed beside it.
  R2 Counting strata on the parsed number: {1}: x == 1; {2}: x == 2; {3-4}: 3 <= x <= 4 (so 3.5 counts); {>=5}: x >= 5.
     Other values (0, negatives, non-integers in (1,2), (2,3), (4,5)) fall in no stratum and are printed as "outside".
  R3 Letters: the scorer's own parse (parse_mcq_letter with the item's options) decides every in-range letter. Only when
     it returns None is the answer checked for an explicit out-of-range letter: the whole answer segment is one letter,
     optionally after "answer:" / "the answer is" ("E", "(E).", "Answer: E"), and E is beyond the item's options. Letter shares
     (b) count in-range letters only; out-of-range letters count only in the out-of-range check. Its denominator is the
     1,103 lettered items ("lettered answers"); the parsed-only rate is printed beside it.
  R4 Medians use parsed predictions only; a median with no parsed prediction is "undefined" and FAILS (no direction).
     Numbers are read in the unit the question asks for (cm for object size, m for distance), as the scorer reads them.
  R5 Outcome row 2 vs row 3: row 2 needs every failed T3 statistic to be failed by the Stage-2 parent in the same
     direction; the statistics the design lists in rows 2 and 3 are read as examples of that criterion.
  R6 Precedence: T4(iii)/(iv) failure -> row 5; else a T3 failure -> row 2 or 3 (even if T4(i)/(ii) also fail; printed
     as PROVISIONAL while T4(iii)/(iv) are pending, since row 5 would take precedence); else a T4(i)/(ii) failure -> row 4;
     else all pass -> row 1.
  R7 T4(i)/(ii) decide on the registry's numbers (eval_7bench_qa.aggregate, per-category scores rounded to 4 decimals, as
     design 362 names "the registry's macro_over_categories"), recomputed from re-scored rows and the manifest's
     categories; the unrounded difference is printed and a BOUNDARY NOTE is printed if it would decide differently.
  R8 Bands are inclusive; values are compared after rounding to 9 decimals (float representation only).
  R9 Letter-share centers are the design's printed numbers (30.8/30.8/22.1/16.3); the exact option-count rates
     (30.82/30.82/22.11/16.25) are printed, and a BOUNDARY NOTE is printed if they would decide differently.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import re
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
FAMILY_N = {              # design 231-241
    "object_counting": 385, "object_size_estimation": 293, "object_abs_distance": 290, "object_rel_distance": 279,
    "obj_appearance_order": 246, "object_rel_direction_easy": 192, "object_rel_direction_medium": 194,
    "object_rel_direction_hard": 192, "room_size_estimation": 98,
}
REF_SHA = {  # expected header identities of the reference arms (reports/receipt_r0dev_assets.md; stage/r0dev_eval/l3/readout.py)
    "v11": "9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad",
    "parent": "5529a5a3cf663e956210cb0927dbcc86b27595812e64df3537e83b9716f07385",
    "b0": "017d6fcd99c21be1711b2e8a2136e2d9def97fd935553ec346660f7977ed7aa4",
}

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
ROW2_LISTED = {("count_ge5", "above"), ("size_median", "below"), ("size_lt25", "above"), ("letter_A", "above")}  # design 407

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
# R3: the whole answer segment is one letter, optionally after "answer:" / "the answer is" ("E", "(E).", "Answer: E")
_WHOLE_LETTER_RE = re.compile(r"^(?:(?:the\s+)?answer\s*(?:is)?\s*[:\-]?\s*)?\**\(?([A-Za-z])\)?\**[\.\):]?$", re.IGNORECASE)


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
    return (not math.isnan(v)) and band[0] <= round(v, 9) <= band[1]


def direction(v, band):
    if math.isnan(v):
        return "undefined"
    return "ok" if inband(v, band) else ("below" if round(v, 9) < band[0] else "above")


def out_of_range_letter(E, text, n_opts):
    """R3: an explicit letter beyond the item's options, read only when the scorer's own parse returned None."""
    seg = E._answer_segment(text).strip().strip("*`'\" \t\n")
    m = _WHOLE_LETTER_RE.match(seg)
    if not m:
        return None
    x = m.group(1).upper()
    return x if E.LETTERS.index(x) >= n_opts else None


class Arm:
    def __init__(self, key, name, path, man, E, want_sha, want_source=("bundle",)):
        self.key, self.name, self.path = key, name, Path(path)
        self.hdr, self.rows = load_preds(self.path)
        self.identity = self.hdr.get("model_identity_sha256") or self.hdr.get("bundle_sha256")
        if want_sha and self.identity != want_sha:
            raise SystemExit(f"{key}: prediction header identity {self.identity} != expected {want_sha}")
        self.source = self.hdr.get("model_source")
        if self.source not in want_source:
            raise SystemExit(f"{key}: prediction header model_source {self.source!r} not in {want_source}")
        missing = sorted(set(man) - set(self.rows))
        extra = sorted(set(self.rows) - set(man))
        if missing or extra:
            raise SystemExit(f"{key}: {len(missing)} manifest qids missing, {len(extra)} extra (e.g. {(missing or extra)[:3]})")
        badcat = [q for q, r in self.rows.items() if r.get("category") != man[q]["category"]]
        if badcat:
            raise SystemExit(f"{key}: {len(badcat)} rows carry a category different from the manifest (e.g. {badcat[:3]})")
        self.rescore_mismatch = 0
        self.parsed, self.letter, self.oor = {}, {}, {}
        scored = []
        for q, r in self.rows.items():
            m = man[q]
            s, p = E.score_prediction(m["answer_type"], str(r["pred_text"]), m["gold"], m.get("options"), m.get("label_set"))
            if abs(s - float(r["score"])) > 1e-9:
                self.rescore_mismatch += 1
            self.parsed[q] = p
            if m.get("options"):
                self.letter[q] = p  # the scorer's in-range letter or None
                self.oor[q] = out_of_range_letter(E, str(r["pred_text"]), len(m["options"])) if p is None else None
            scored.append({"qid": q, "benchmark": "r0_dev", "category": m["category"], "score": s})
        self.agg = E.aggregate(scored, macro_benchmarks=["r0_dev"])["r0_dev"]  # manifest categories, re-scored rows
        cats = {}
        for x in scored:
            cats.setdefault(x["category"], []).append(x["score"])
        self.raw_cat = {c: 100.0 * math.fsum(v) / len(v) for c, v in cats.items()}
        self.raw_macro = math.fsum(self.raw_cat.values()) / len(self.raw_cat)
        self.raw_micro = 100.0 * math.fsum(x["score"] for x in scored) / len(scored)
        if {c: len(v) for c, v in cats.items()} != FAMILY_N:
            raise SystemExit(f"{key}: family sizes differ from the design: {({c: len(v) for c, v in cats.items()})}")


def check(id_, chk, label, value, band, inputs, line):
    if band is None:
        return dict(id=id_, check=chk, label=label, value=value, band=None, verdict="EXEMPT", direction="ok", inputs=inputs, line=line)
    d = direction(value, band)
    return dict(id=id_, check=chk, label=label, value=value, band=band, verdict="PASS" if d == "ok" else "FAIL", direction=d,
                inputs=inputs, line=line)


def t3(arm: Arm, man, E):
    """Return the list of T3 checks: dict(id, label, value, band, verdict, direction, inputs, line)."""
    out = []
    by_cat = {}
    for q, m in man.items():
        by_cat.setdefault(m["category"], []).append(q)
    L = E.LETTERS
    # (a) counting
    qs = by_cat[CAT["count"]]
    num = [arm.parsed[q] for q in qs if isinstance(arm.parsed[q], (int, float))]
    k = {"count_eq1": sum(1 for v in num if v == 1), "count_eq2": sum(1 for v in num if v == 2),
         "count_3to4": sum(1 for v in num if 3 <= v <= 4), "count_ge5": sum(1 for v in num if v >= 5)}
    outside = len(num) - sum(k.values())
    for sid, lab in (("count_eq1", "{1}"), ("count_eq2", "{2}"), ("count_3to4", "{3-4}"), ("count_ge5", ">=5")):
        out.append(check(sid, "T3(a)", f"counting share {lab}", pct(k[sid], len(qs)), COUNT_BANDS[sid],
                         f"{k[sid]}/{len(qs)} items (gold {COUNT_GOLD[sid]}%); parsed-only {pct(k[sid], len(num)):.1f}% of {len(num)}; "
                         f"parsed outside every stratum {outside}; unparsed {len(qs) - len(num)}", "design 324-331"))
    # (b) letters (R3)
    lq = [q for q in man if man[q].get("options")]
    inr = [arm.letter[q] for q in lq if arm.letter[q] is not None]
    oor = [q for q in lq if arm.oor[q] is not None]
    nolet = len(lq) - len(inr) - len(oor)
    exact = Counter()
    for q in lq:
        for i in range(len(man[q]["options"])):
            exact[L[i]] += 1.0 / len(man[q]["options"])
    for X in "ABCD":
        band = (LETTER_UNIFORM[X] - LETTER_TOL_PP, LETTER_UNIFORM[X] + LETTER_TOL_PP)
        c = sum(1 for x in inr if x == X)
        v = pct(c, len(lq))
        ex = pct(exact[X], len(lq))
        alt = "PASS" if inband(v, (ex - LETTER_TOL_PP, ex + LETTER_TOL_PP)) else "FAIL"
        ck = check(f"letter_{X}", "T3(b)", f"letter {X} share", v, band,
                   f"{c}/{len(lq)} lettered items (printed center {LETTER_UNIFORM[X]}%, exact option-count rate {ex:.2f}%, "
                   f"gold {LETTER_GOLD[X]}%); parsed-only {pct(c, len(inr) + len(oor)):.1f}%", "design 337")
        if alt != ck["verdict"]:
            ck["inputs"] += f"; BOUNDARY NOTE: the exact-rate band would give {alt}"
        out.append(ck)
    v = pct(len(oor), len(lq))
    out.append(check("letter_out_of_range", "T3(b)", "letters the item does not offer", v, (0.0, OUT_OF_RANGE_MAX_PCT),
                     f"{len(oor)}/{len(lq)} lettered items (e.g. {oor[:3]}); parsed-only {pct(len(oor), len(inr) + len(oor)):.2f}%; "
                     f"no letter read {nolet}", "design 338"))
    # (c) room size: exempt
    rq = by_cat[CAT["room"]]
    rv = [arm.parsed[q] for q in rq if isinstance(arm.parsed[q], (int, float))]
    out.append(check("room_exempt", "T3(c)", "room size (exempt; uncovered)", statistics.median(rv) if rv else float("nan"), None,
                     f"predicted median m2 over {len(rv)}/{len(rq)} parsed (gold median {ROOM_GOLD_MEDIAN}); enters T4(ii)", "design 344"))
    # (d) object size (cm)
    sq = by_cat[CAT["size"]]
    sv = [arm.parsed[q] for q in sq if isinstance(arm.parsed[q], (int, float))]
    out.append(check("size_median", "T3(d)", "object size median (cm)", statistics.median(sv) if sv else float("nan"),
                     SIZE_MEDIAN_BAND_CM, f"median of {len(sv)}/{len(sq)} parsed (gold {SIZE_GOLD['median_cm']} cm)", "design 347"))
    for sid, f, band, g, ln, lab in (("size_lt25", lambda x: x < 25, SIZE_LT25_BAND, SIZE_GOLD["lt25"], "design 348", "< 25 cm"),
                                     ("size_ge200", lambda x: x >= 200, SIZE_GE200_BAND, SIZE_GOLD["ge200"], "design 349", ">= 2 m")):
        c = sum(1 for x in sv if f(x))
        out.append(check(sid, "T3(d)", f"object size share {lab}", pct(c, len(sq)), band,
                         f"{c}/{len(sq)} items (gold {g}%); parsed-only {pct(c, len(sv)):.1f}% of {len(sv)}", ln))
    # (e) direction option text (in-range letters only)
    def opt_text(q):
        x = arm.letter.get(q)
        return None if x is None else E._strip_option_prefix(man[q]["options"][L.index(x)]).strip().lower()
    for sid, cat, want, band, g, ln, lab in (
            ("hard_front", CAT["hard"], {"front-left", "front-right"}, HARD_FRONT_BAND, DIR_GOLD["hard_front"], "design 353",
             "hard: front-left + front-right share"),
            ("medium_back", CAT["medium"], {"back"}, MEDIUM_BACK_BAND, DIR_GOLD["medium_back"], "design 354", "medium: 'back' share")):
        qs = by_cat[cat]
        texts = [opt_text(q) for q in qs]
        c = sum(1 for t in texts if t in want)
        npar = sum(1 for t in texts if t is not None)
        out.append(check(sid, "T3(e)", lab, pct(c, len(qs)), band,
                         f"{c}/{len(qs)} items (gold {g}%); parsed-only {pct(c, npar):.1f}% of {npar}", ln))
    # (f) absolute distance (m)
    aq = by_cat[CAT["abs"]]
    av = [arm.parsed[q] for q in aq if isinstance(arm.parsed[q], (int, float))]
    out.append(check("absdist_median", "T3(f)", "absolute distance median (m)", statistics.median(av) if av else float("nan"),
                     ABSDIST_MEDIAN_BAND_M, f"median of {len(av)}/{len(aq)} parsed (gold {ABSDIST_GOLD_MEDIAN} m)", "design 358"))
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
    bad = {k: (round(got[k], 3), want[k]) for k in want if abs(got[k] - want[k]) > 0.051}
    return got, bad, len(lq)


def margin(n):
    return math.ceil(NONREG_BASE * math.sqrt(NONREG_REF_N / n))


def fmt(v):
    return "undefined" if (isinstance(v, float) and math.isnan(v)) else f"{v:.2f}"


def load_verdict(path, kind, cand_sha, v11_sha):
    """A T4(iii)/(iv) verdict counts only if it names this candidate's and v1.1's bundle shas and has no problems."""
    if not path:
        return "PENDING", "no verdict file given"
    p = Path(path)
    if not p.is_file():
        return "PENDING", f"{path} missing"
    d = json.loads(p.read_text())
    if d.get("kind") != kind:
        return "INVALID", f"kind {d.get('kind')} != {kind}"
    if d.get("candidate_bundle_sha256") != cand_sha or d.get("v11_bundle_sha256") != v11_sha:
        return "INVALID", (f"verdict is for candidate {str(d.get('candidate_bundle_sha256'))[:12]} / v1.1 "
                           f"{str(d.get('v11_bundle_sha256'))[:12]}, not {cand_sha[:12]} / {v11_sha[:12]}")
    if d.get("verdict") not in ("PASS", "FAIL"):
        return "INVALID", f"verdict {d.get('verdict')}: {d.get('reasons') or d.get('problems')}"
    if d["verdict"] == "PASS" and (d.get("reasons") or d.get("problems")):
        return "INVALID", f"PASS with recorded problems: {d.get('reasons') or d.get('problems')}"
    return d["verdict"], path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--candidate-sha", required=True, help="candidate bundle weights sha256 (must equal the predictions' header)")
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
    print(f"- composition constants vs manifest: {'all match the design (to 0.05)' if not bad else 'MISMATCH ' + json.dumps(bad)}; lettered {nlet}")
    if msha != MANIFEST_SHA256 or len(man) != N_ITEMS or nlet != N_LETTERED or bad:
        raise SystemExit("manifest does not match the design's R0-dev; refusing to read")

    arms = {"candidate": Arm("candidate", a.candidate_label, a.candidate, man, E, a.candidate_sha),
            "v11": Arm("v11", "v1.1", a.v11, man, E, REF_SHA["v11"])}
    if a.parent:
        arms["parent"] = Arm("parent", "Stage-2 parent", a.parent, man, E, REF_SHA["parent"])
    if a.b0:
        arms["b0"] = Arm("b0", "B0", a.b0, man, E, REF_SHA["b0"], want_source=("hf_baseline",))
    print("\n## Inputs\n")
    for k, arm in arms.items():
        unp = sum(1 for q in man if arm.parsed[q] is None)
        print(f"- {k} ({arm.name}): {arm.path} | identity {str(arm.identity)[:16]}... OK | n={len(arm.rows)} | "
              f"re-score mismatches vs stored score: {arm.rescore_mismatch} | unparsed {unp} | "
              f"macro {arm.agg['official_pct']:.4f} micro {arm.agg['micro_pct']:.4f}")
        if arm.rescore_mismatch:
            raise SystemExit(f"{k}: stored scores disagree with the scorer on {arm.rescore_mismatch} rows")

    # ---- T3 ----
    T3 = {k: t3(arm, man, E) for k, arm in arms.items()}
    print("\n## T3 habit checks (two-sided; a failure blocks the seal)\n")
    cols = list(arms)
    print("| check | statistic | band | " + " | ".join(cols) + " |")
    print("|---|---|---|" + "---|" * len(cols))
    for i, c in enumerate(T3["candidate"]):
        band = "exempt" if c["band"] is None else f"{c['band'][0]:g}-{c['band'][1]:g}"
        cells = []
        for k in cols:
            x = T3[k][i]
            cells.append(f"{fmt(x['value'])} {x['verdict']}" + (f" ({x['direction']})" if x["verdict"] == "FAIL" else ""))
        print(f"| {c['check']} | {c['label']} | {band} | " + " | ".join(cells) + " |")
    for k in cols:
        print(f"\nInputs per check ({k}):")
        for c in T3[k]:
            print(f"- {c['check']} {c['label']} [{c['line']}]: {fmt(c['value'])} -> {c['verdict']}; {c['inputs']}")
    t3_fail = [c for c in T3["candidate"] if c["verdict"] == "FAIL"]
    t3_pass = not t3_fail
    print(f"\nT3 (candidate): {'PASS' if t3_pass else 'FAIL on ' + ', '.join(c['id'] + ' ' + c['direction'] for c in t3_fail)}")
    for k in cols[1:]:
        f = [c["id"] + " " + c["direction"] for c in T3[k] if c["verdict"] == "FAIL"]
        print(f"T3 ({k}, reference reading): {'PASS' if not f else 'FAIL on ' + ', '.join(f)}")

    # ---- T4 (i), (ii), flag ----
    C, V = arms["candidate"], arms["v11"]
    print("\n## T4 (R0-dev parts)\n")
    gain = C.agg["official_pct"] - V.agg["official_pct"]
    raw_gain = C.raw_macro - V.raw_macro
    t4i = round(gain, 9) >= GAIN_MIN_PP
    print(f"- T4(i) gain [design 362]: registry macro {C.agg['official_pct']:.4f} - v1.1 {V.agg['official_pct']:.4f} = {gain:+.4f} "
          f"(need >= +{GAIN_MIN_PP}) -> {'PASS' if t4i else 'FAIL'}; unrounded {raw_gain:+.6f}"
          + ("" if (round(raw_gain, 9) >= GAIN_MIN_PP) == t4i else " BOUNDARY NOTE: the unrounded gain decides differently"))
    print(f"- T4(ii) per-family non-regression [design 365-371], m = ceil({NONREG_BASE} x sqrt({NONREG_REF_N}/n)):\n")
    print("| family | n | m | candidate | v1.1 | diff | verdict |")
    print("|---|---:|---:|---:|---:|---:|---|")
    t4ii = True
    for cat in sorted(FAMILY_N):
        n = V.agg["per_category"][cat]["n"]
        m = margin(n)
        assert m == NONREG_TABLE_M[cat], (cat, n, m, NONREG_TABLE_M[cat])
        d = C.agg["per_category"][cat]["score_pct"] - V.agg["per_category"][cat]["score_pct"]
        ok = round(d, 9) >= -m
        raw_ok = round(C.raw_cat[cat] - V.raw_cat[cat], 9) >= -m
        t4ii &= ok
        print(f"| {cat} | {n} | {m} | {C.agg['per_category'][cat]['score_pct']:.2f} | {V.agg['per_category'][cat]['score_pct']:.2f} | "
              f"{d:+.2f} | {'PASS' if ok else 'FAIL'}{'' if raw_ok == ok else ' (BOUNDARY NOTE: unrounded decides differently)'} |")
    print(f"\nT4(ii): {'PASS' if t4ii else 'FAIL'} (the formula reproduces the design table's m for all nine families)")
    if "b0" in arms:
        B = arms["b0"]
        dm = C.raw_micro - B.raw_micro  # eval_g3_gate.gate_r0_dev subtracts unrounded item means
        print(f"- Flag [design 400-401]: micro {C.raw_micro:.4f} - B0 {B.raw_micro:.4f} = {dm:+.4f} "
              f"(macro diff {C.agg['official_pct'] - B.agg['official_pct']:+.4f}) -> "
              f"{'FLAG: expect no QA WIN over B0; the orchestrator decides whether downstream waits' if dm < MICRO_FLAG_PP else 'no flag'}")
    else:
        print("- Flag [design 400-401]: PENDING (no B0 predictions given)")
    ver = {"iii": load_verdict(a.geom_verdict, "gate_v2_geom_verdict", C.identity, V.identity),
           "iv": load_verdict(a.slot_verdict, "gate_v2_slot_verdict", C.identity, V.identity)}
    print(f"- T4(iii) geometry [design 377-393]: {ver['iii'][0]} ({ver['iii'][1]})")
    print(f"- T4(iv) slot use [design 395-398]: {ver['iv'][0]} ({ver['iv'][1]})")
    v3, v4 = ver["iii"][0], ver["iv"][0]

    # ---- outcome -> action (design 403-410) ----
    print("\n## Outcome -> action [design 403-410]\n")
    row, why, prov = None, "", False
    if "FAIL" in (v3, v4):
        row, why = 5, f"T4(iii)={v3} T4(iv)={v4}"
    elif not t3_pass:
        if "parent" not in arms:
            why = "T3 fails; the row-2/row-3 split needs the Stage-2 parent's reading (--parent)"
        else:
            P = {c["id"]: c for c in T3["parent"]}
            shared, opposite, passed = [], [], []
            for c in t3_fail:
                pc = P[c["id"]]
                if pc["verdict"] == "FAIL" and pc["direction"] == c["direction"] and c["direction"] in ("above", "below"):
                    shared.append(c["id"])
                elif pc["verdict"] == "FAIL":
                    opposite.append(f"{c['id']} (candidate {c['direction']}, parent {pc['direction']})")
                else:
                    passed.append(c["id"])
            row = 2 if len(shared) == len(t3_fail) else 3
            unlisted = [c["id"] + " " + c["direction"] for c in t3_fail if (c["id"], c["direction"]) not in ROW2_LISTED]
            why = (f"failed: {[c['id'] + ' ' + c['direction'] for c in t3_fail]}; parent fails in the same direction: {shared}; "
                   f"parent passes: {passed}; parent fails in another direction or undefined: {opposite}"
                   + (f"; failed statistics not named in row 2's list: {unlisted}" if unlisted else ""))
            prov = v3 != "PASS" or v4 != "PASS"
        if not (t4i and t4ii):
            why += "; T4(i)/(ii) also fail"
    elif not (t4i and t4ii):
        row, why = 4, f"T4(i)={'PASS' if t4i else 'FAIL'} T4(ii)={'PASS' if t4ii else 'FAIL'}"
        prov = v3 != "PASS" or v4 != "PASS"
    elif v3 == "PASS" and v4 == "PASS":
        row, why = 1, "every condition holds, with geometry and slot verdicts bound to this candidate's bundle"
    else:
        why = f"T3, T4(i) and T4(ii) pass; T4(iii)={v3} T4(iv)={v4}"
    if row is None:
        print(f"OUTCOME: PENDING ({why})")
    else:
        cond, ax, ay = ACTIONS[row]
        if row == 3:
            cond += " (read as: a failed statistic the parent does not fail in the same direction; see the list)"
        tag = "PROVISIONAL " if prov else ""
        print(f"OUTCOME: {tag}row {row} \"{cond}\" ({why})\n- Under {ax}\n- Under {ay}")
        if prov:
            print(f"- PROVISIONAL: T4(iii)={v3} T4(iv)={v4}; a FAIL there would make it row 5 (do not seal).")


if __name__ == "__main__":
    main()
