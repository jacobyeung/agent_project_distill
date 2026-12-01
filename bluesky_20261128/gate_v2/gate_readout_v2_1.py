"""Gate read-out v2.1 for R0-dev predictions: T3 and the R0-dev parts of T4, as amended, mapped to the v2.1 outcomes.

Specification: reports/design_s3_redo_v2.md (the "design") sections 4, 5.4 (T3) and 5.5 (T4), as amended by
reports/design_s3_redo_v2_1_gate_addendum.md (the "addendum"). Constants that the addendum changed or added cite its rule
tag (A2.x, A3.x, A4.x); every other constant is the v2 value with its design line. Like v2, it reads stored predictions
and re-scores them with the evaluation code's own scorer (eval_7bench_qa.py, loaded by path); it produces and grades no
answer. Gold is read from the R0-dev manifest only to re-score and to confirm the composition constants.

Changes from gate_readout_v2.py (and nothing else):
  A4.6 T3(a) gains one statistic: the share of the 385 counting items whose answer falls in no stratum (parsed but outside
       {1}, {2}, {3-4}, >=5, i.e. 0, negatives and non-integers below 5 outside [3, 4], or unparsed) must be <= 15.0%: the
       design's own +-15 pp rule applied to a pseudo-stratum whose gold share is 0.0%.
  A2   T4(ii) per-family non-regression has two floors per family, each with a noise allowance:
         v1.1 floor (all nine families):            cand_f - v11_f >= -a_f(v1.1)
         B0 floor (the eight covered families):     cand_f - b0_f  >= -a_f(B0)     (room size: uncovered, reported only)
       with a_f(ref) = min(max(m_f, 2 x SE_f(ref)), 9); m_f = ceil(3.7 x sqrt(80 / n_f)) as in the design (365-371); SE_f(ref) the
       bootstrap SE of the mean paired per-item score difference (x100) over the family's items. Differences use the
       registry numbers (reading 10). T4(i) (+1.0 macro over v1.1) is unchanged; its paired SE is printed, not gated.
  A3   Outcomes (both stages redone): 1 seal; 2 do not seal, geometry or slot (T4(iii)/(iv) FAIL); 3 do not seal, habit or
       score (T3, T4(i) or T4(ii) FAIL with T4(iii) and T4(iv) not failing); PENDING otherwise. The old row-2/row-3 split is
       printed as a diagnostic only.
  A1   T4(iii) counts only a v2.1 geometry verdict (geom_compare_v2_1.py, kind gate_v2_1_geom_verdict).
  B0 predictions are required (they now gate T4(ii)); --reference-test allows a reference arm as the candidate; --no-qa
  decides on T4(iii)/(iv) alone when the candidate's predictions are unavailable (A3.2).

Usage (python >= 3.8 with numpy; e.g. /scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -B -I):
  gate_readout_v2_1.py --candidate <merged_preds.jsonl> --candidate-sha <bundle weights sha256> --v11 <merged_preds.jsonl>
                       --b0 <merged_preds.jsonl> [--parent <merged_preds.jsonl>]
                       [--geom-verdict <geom_verdict_v2_1.json>] [--slot-verdict <slot_verdict.json>]
                       [--manifest r0_dev.jsonl] [--scorer eval_7bench_qa.py] [--candidate-label v12b]
                       [--reference-test --candidate-source bundle|hf_baseline]
  gate_readout_v2_1.py --no-qa "<why the candidate's predictions are unavailable>" --candidate-sha <sha>
                       [--geom-verdict ...] [--slot-verdict ...]      (addendum A3.2: outcome 2 on a T4(iii)/(iv) FAIL, else PENDING)
Prediction files: eval_7bench_qa.py merged_preds.jsonl (header + rows with qid, benchmark, category, pred_text, score).
Every arm's header identity must equal its expected sha (candidate: --candidate-sha; references: constants below), and its
header model_source must be "bundle" (B0: "hf_baseline"); mock predictions are refused.
Geometry and slot verdicts (geom_compare_v2_1.py / slot_compare.py output) count only if they have the expected kind and name
this candidate's and v1.1's bundle shas; otherwise they are INVALID and the outcome cannot be 1.

Readings of open design text that this script applies (receipt section 6; ruled on in addendum A4):
  R1 Shares use the family's items as denominator (385 counting, 1,103 lettered, 192 hard, 194 medium, 293 object size):
     an unparsed prediction counts in no stratum / letter / option text. The parsed-only share is printed beside it.
  R2 Counting strata on the parsed number: {1}: x == 1; {2}: x == 2; {3-4}: 3 <= x <= 4 (so 3.5 counts); {>=5}: x >= 5.
     Other values (0, negatives, non-integers in (1,2), (2,3), (4,5)) fall in no stratum and are printed as "outside";
     A4.6 bounds their share together with unparsed answers.
  R3 Letters: the scorer's own parse (parse_mcq_letter with the item's options) decides every in-range letter. Only when
     it returns None is the answer checked for an explicit out-of-range letter: the whole answer segment is one letter,
     optionally after "answer:" / "the answer is" ("E", "(E).", "Answer: E"), and E is beyond the item's options. Letter shares
     (b) count in-range letters only; out-of-range letters count only in the out-of-range check. Its denominator is the
     1,103 lettered items ("lettered answers"); the parsed-only rate is printed beside it.
  R4 Medians use parsed predictions only; a median with no parsed prediction is "undefined" and FAILS (no direction).
     Numbers are read in the unit the question asks for (cm for object size, m for distance), as the scorer reads them.
  R5, R6 (row 2 vs row 3; precedence of rows 2-5) are replaced by the A3 outcomes.
  R7 T4(i)/(ii) decide on the registry's numbers (eval_7bench_qa.aggregate, per-category scores rounded to 4 decimals, as
     design 362 names "the registry's macro_over_categories"), recomputed from re-scored rows and the manifest's
     categories; the unrounded difference is printed and a BOUNDARY NOTE is printed if it would decide differently.
     A2's standard errors use the unrounded per-item scores.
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

import numpy as np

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
COUNT_NONE_BAND = (0.0, 15.0)   # addendum A4.6: no-stratum share, gold 0.0% (design 246 shares sum to 100%) +-15 pp (design 324)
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

# ---- T4 R0-dev parts (design section 5.5, amended) ----
GAIN_MIN_PP = 1.0                      # design 362: macro v1.2 - v1.1 >= +1.0 (unchanged, addendum A2.4)
NONREG_BASE = 3.7                      # design 365: m = ceil(3.7 x sqrt(80 / n)) (unchanged)
NONREG_REF_N = 80                      # design 365
NONREG_TABLE_M = {                     # design 367-371 (checked against the formula)
    "object_rel_direction_easy": 3, "object_rel_direction_medium": 3, "object_rel_direction_hard": 3,
    "obj_appearance_order": 3, "object_rel_distance": 2, "object_abs_distance": 2, "object_size_estimation": 2,
    "object_counting": 2, "room_size_estimation": 4,
}
UNCOVERED_FAMILIES = {"room_size_estimation"}   # addendum A2.3: no E05 v3n rows (design 200, 344); B0 floor reported only
QA_SE_MULT = 2.0                       # addendum A2.2: allowance a = min(max(m, 2 x SE), QA_CAP_PP)
QA_CAP_PP = 9.0                        # addendum A2.2: no family may lose more than 9 points (1.0 macro point over nine
                                       # families: the whole gain T4(i) requires, design 362), whatever its SE
QA_BOOT_B = 10000                      # addendum A2.2: bootstrap resamples (items within the family, paired)
QA_BOOT_SEED = 20261201                # addendum A2.2: numpy default_rng seed, one fresh generator per (family, reference)
MICRO_FLAG_PP = 3.0                    # design 400: flag if R0-dev micro v1.2 - B0 < +3.0 pp (eval_g3_gate.py r0_min_delta_pp)
GEOM_VERDICT_KIND = "gate_v2_1_geom_verdict"   # addendum A1.5
SLOT_VERDICT_KIND = "gate_v2_slot_verdict"     # T4(iv) unchanged (addendum A5)

CAT = {"count": "object_counting", "size": "object_size_estimation", "abs": "object_abs_distance",
       "room": "room_size_estimation", "hard": "object_rel_direction_hard", "medium": "object_rel_direction_medium"}

OUTCOMES = {  # addendum A3.1
    1: ("SEAL", "every check passes (T3, T4(i), T4(ii), T4(iii), T4(iv)), each bound to this candidate's bundle",
        "Seal the candidate. Downstream fine-tunes start from it. The six benchmarks are read once."),
    2: ("DO NOT SEAL: geometry or slot", "T4(iii) or T4(iv) fails, whatever else fails",
        "Do not seal. v1.1 stays the reference checkpoint downstream starts from unless the orchestrator rules otherwise. "
        "Diagnose the geometry or slot regression. No automatic retraining."),
    3: ("DO NOT SEAL: habit or score", "T3, T4(i) or T4(ii) fails while neither T4(iii) nor T4(iv) fails",
        "Do not seal. Diagnose. No further automatic retraining (both stages are already redone). v1.1 stays the reference "
        "checkpoint unless the orchestrator rules otherwise."),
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
        self.parsed, self.letter, self.oor, self.score = {}, {}, {}, {}
        scored = []
        for q, r in self.rows.items():
            m = man[q]
            s, p = E.score_prediction(m["answer_type"], str(r["pred_text"]), m["gold"], m.get("options"), m.get("label_set"))
            if abs(s - float(r["score"])) > 1e-9:
                self.rescore_mismatch += 1
            self.parsed[q] = p
            self.score[q] = float(s)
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
    unparsed = len(qs) - len(num)
    for sid, lab in (("count_eq1", "{1}"), ("count_eq2", "{2}"), ("count_3to4", "{3-4}"), ("count_ge5", ">=5")):
        out.append(check(sid, "T3(a)", f"counting share {lab}", pct(k[sid], len(qs)), COUNT_BANDS[sid],
                         f"{k[sid]}/{len(qs)} items (gold {COUNT_GOLD[sid]}%); parsed-only {pct(k[sid], len(num)):.1f}% of {len(num)}; "
                         f"parsed outside every stratum {outside}; unparsed {unparsed}", "design 324-331"))
    vals_out = sorted({v for v in num if not (v == 1 or v == 2 or 3 <= v <= 4 or v >= 5)}, key=lambda x: (x != x, x))[:8]
    out.append(check("count_none", "T3(a)", "counting share in no stratum", pct(outside + unparsed, len(qs)), COUNT_NONE_BAND,
                     f"{outside + unparsed}/{len(qs)} items (gold 0.0%): parsed outside every stratum {outside} (values e.g. {vals_out}), "
                     f"unparsed {unparsed}", "addendum A4.6"))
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
        "count_none": pct(sum(not (c == 1 or c == 2 or 3 <= c <= 4 or c >= 5) for c in cnt), len(cnt)),
        "size_median": statistics.median(size), "size_lt25": pct(sum(x < 25 for x in size), len(size)),
        "size_ge200": pct(sum(x >= 200 for x in size), len(size)), "absdist_median": statistics.median(absd),
        "room_median": statistics.median(room),
        **{f"uniform_{X}": pct(uni[X], len(lq)) for X in "ABCD"}, **{f"gold_{X}": pct(gl[X], len(lq)) for X in "ABCD"},
        "hard_front": pct(sum(ot(m) in ("front-left", "front-right") for m in hard), len(hard)),
        "medium_back": pct(sum(ot(m) == "back" for m in med), len(med)),
    }
    want = {**COUNT_GOLD, "count_none": 0.0, "size_median": SIZE_GOLD["median_cm"], "size_lt25": SIZE_GOLD["lt25"],
            "size_ge200": SIZE_GOLD["ge200"], "absdist_median": ABSDIST_GOLD_MEDIAN, "room_median": ROOM_GOLD_MEDIAN,
            **{f"uniform_{X}": LETTER_UNIFORM[X] for X in "ABCD"}, **{f"gold_{X}": LETTER_GOLD[X] for X in "ABCD"}, **DIR_GOLD}
    bad = {k: (round(got[k], 3), want[k]) for k in want if abs(got[k] - want[k]) > 0.051}
    return got, bad, len(lq)


def margin(n):
    return math.ceil(NONREG_BASE * math.sqrt(NONREG_REF_N / n))


def fmt(v):
    return "undefined" if (isinstance(v, float) and math.isnan(v)) else f"{v:.2f}"


def qa_allowance(m, se):
    """Addendum A2.2: a = min(max(m, 2 x SE), 9)."""
    return min(max(m, QA_SE_MULT * se), QA_CAP_PP)


def boot_se(d):
    rng = np.random.default_rng(QA_BOOT_SEED)
    idx = rng.integers(0, len(d), size=(QA_BOOT_B, len(d)))
    return float(d[idx].mean(axis=1).std(ddof=1))


def load_verdict(path, kind, cand_sha, v11_sha):
    """A T4(iii)/(iv) verdict counts only if it has the expected kind, names this candidate's and v1.1's bundle shas and
    has no recorded problems."""
    if not path:
        return "PENDING", "no verdict file given"
    p = Path(path)
    if not p.is_file():
        return "PENDING", f"{path} missing"
    try:
        d = json.loads(p.read_text())
    except Exception as e:  # a malformed verdict is INVALID, never a crash (addendum A3.2)
        return "INVALID", f"unreadable verdict {path}: {type(e).__name__}"
    if not isinstance(d, dict):
        return "INVALID", f"verdict {path} is not a JSON object"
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


def decide_outcome(hs_fail, v3, v4):
    """Addendum A3.1-A3.2. hs_fail: failed habit/score checks (T3, T4(i), T4(ii)); v3, v4: T4(iii)/(iv) verdicts
    (PASS, FAIL, PENDING or INVALID). Returns (outcome 1/2/3 or None for PENDING, reason)."""
    gs_fail = [f"T4({x})" for x, v in (("iii", v3), ("iv", v4)) if v == "FAIL"]
    pend = [f"T4({x})={v}" for x, v in (("iii", v3), ("iv", v4)) if v not in ("PASS", "FAIL")]
    if gs_fail:
        return 2, f"failed: {gs_fail + list(hs_fail)}"
    if hs_fail:
        return 3, f"failed: {list(hs_fail)}" + (f"; still pending or invalid: {pend} (a FAIL there would make it outcome 2; "
                                                f"the decision not to seal is already final)" if pend else "")
    if not pend:
        return 1, "every condition holds, with geometry and slot verdicts bound to this candidate's bundle"
    return None, f"T3, T4(i) and T4(ii) pass; {pend}"


def no_qa(a):
    """Addendum A3.2: with the QA checks unavailable, a geometry or slot FAIL still decides outcome 2; otherwise PENDING."""
    print(f"# Gate read-out v2.1, QA checks unavailable ({a.no_qa}): candidate = {a.candidate_label}\n")
    v11 = REF_SHA["v11"]
    v3 = load_verdict(a.geom_verdict, GEOM_VERDICT_KIND, a.candidate_sha, v11)
    v4 = load_verdict(a.slot_verdict, SLOT_VERDICT_KIND, a.candidate_sha, v11)
    print(f"- T3, T4(i), T4(ii): UNAVAILABLE ({a.no_qa})")
    print(f"- T4(iii) geometry [addendum A1]: {v3[0]} ({v3[1]})")
    print(f"- T4(iv) slot use [design 395-398, unchanged]: {v4[0]} ({v4[1]})")
    print("\n## Outcome -> action [addendum A3.1-A3.2]\n")
    if "FAIL" in (v3[0], v4[0]):
        name, cond, act = OUTCOMES[2]
        print(f"OUTCOME: 2 {name}: {cond} (T4(iii)={v3[0]} T4(iv)={v4[0]}; QA checks unavailable)\n- Action: {act}")
    else:
        print(f"OUTCOME: PENDING (QA checks unavailable: {a.no_qa}; T4(iii)={v3[0]} T4(iv)={v4[0]}). Fetch or repair the "
              f"candidate's R0-dev predictions and run the verdict again; a completed R0-dev evaluation is never repeated (design 261).")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate", default=None)
    ap.add_argument("--candidate-sha", required=True, help="candidate bundle weights sha256 (must equal the predictions' header)")
    ap.add_argument("--candidate-label", default="candidate")
    ap.add_argument("--v11", default=None)
    ap.add_argument("--b0", default=None)
    ap.add_argument("--parent", default=None)
    ap.add_argument("--geom-verdict", default=None)
    ap.add_argument("--slot-verdict", default=None)
    ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    ap.add_argument("--scorer", default=str(DEFAULT_SCORER))
    ap.add_argument("--reference-test", action="store_true", help="a reference arm read as the candidate (never a gate verdict)")
    ap.add_argument("--candidate-source", default="bundle", choices=("bundle", "hf_baseline"))
    ap.add_argument("--no-qa", default=None, metavar="REASON",
                    help="the candidate's R0-dev predictions are unavailable or unreadable: decide on T4(iii)/(iv) only (addendum A3.2)")
    a = ap.parse_args()
    if a.no_qa is not None:
        return no_qa(a)
    if not (a.candidate and a.v11 and a.b0):
        raise SystemExit("--candidate, --v11 and --b0 are required unless --no-qa is given")
    if a.candidate_source != "bundle" and not a.reference_test:
        raise SystemExit("--candidate-source other than bundle is allowed only with --reference-test")
    E = load_scorer(Path(a.scorer))
    mp = Path(a.manifest)
    msha = sha256(mp)
    man = load_manifest(mp)
    tag = "REFERENCE TEST (not a gate verdict): " if a.reference_test else ""
    print(f"# Gate read-out v2.1 (design 5.4-5.5 as amended by the v2.1 addendum): {tag}candidate = {a.candidate_label}\n")
    print(f"- scorer: {a.scorer} sha256 {sha256(Path(a.scorer))[:16]}...")
    print(f"- manifest: {mp} sha256 {msha[:16]}... {'OK' if msha == MANIFEST_SHA256 else 'MISMATCH (expected ' + MANIFEST_SHA256[:16] + ')'}; "
          f"items {len(man)} (expected {N_ITEMS})")
    got, bad, nlet = composition_check(man, E)
    print(f"- composition constants vs manifest: {'all match the design (to 0.05)' if not bad else 'MISMATCH ' + json.dumps(bad)}; "
          f"lettered {nlet}; counting gold outside every stratum {got['count_none']:.1f}%")
    if msha != MANIFEST_SHA256 or len(man) != N_ITEMS or nlet != N_LETTERED or bad:
        raise SystemExit("manifest does not match the design's R0-dev; refusing to read")

    arms = {"candidate": Arm("candidate", a.candidate_label, a.candidate, man, E, a.candidate_sha, want_source=(a.candidate_source,)),
            "v11": Arm("v11", "v1.1", a.v11, man, E, REF_SHA["v11"]),
            "b0": Arm("b0", "B0", a.b0, man, E, REF_SHA["b0"], want_source=("hf_baseline",))}
    if a.parent:  # diagnostic only: an unreadable parent is a note, never a reason to drop the candidate's checks
        try:
            arms["parent"] = Arm("parent", "Stage-2 parent (old, 5529a5a3)", a.parent, man, E, REF_SHA["parent"])
        except (SystemExit, Exception) as e:
            print(f"- note: the old parent's predictions could not be used ({e}); its diagnostic columns are omitted")
    print("\n## Inputs\n")
    for k, arm in arms.items():
        unp = sum(1 for q in man if arm.parsed[q] is None)
        print(f"- {k} ({arm.name}): {arm.path} | identity {str(arm.identity)[:16]}... OK | source {arm.source} | n={len(arm.rows)} | "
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
    C, V, B = arms["candidate"], arms["v11"], arms["b0"]
    by_cat = {}
    for q, m in man.items():
        by_cat.setdefault(m["category"], []).append(q)
    print("\n## T4 (R0-dev parts)\n")
    gain = C.agg["official_pct"] - V.agg["official_pct"]
    raw_gain = C.raw_macro - V.raw_macro
    t4i = round(gain, 9) >= GAIN_MIN_PP
    se_fam_v = {}
    for cat in sorted(FAMILY_N):
        d = np.array([100.0 * (C.score[q] - V.score[q]) for q in by_cat[cat]])
        se_fam_v[cat] = boot_se(d)
    se_macro = math.sqrt(sum(s * s for s in se_fam_v.values())) / len(se_fam_v)
    print(f"- T4(i) gain [design 362; unchanged, addendum A2.4]: registry macro {C.agg['official_pct']:.4f} - v1.1 "
          f"{V.agg['official_pct']:.4f} = {gain:+.4f} (need >= +{GAIN_MIN_PP}) -> {'PASS' if t4i else 'FAIL'}; unrounded {raw_gain:+.6f}"
          + ("" if (round(raw_gain, 9) >= GAIN_MIN_PP) == t4i else " BOUNDARY NOTE: the unrounded gain decides differently")
          + f"; paired SE of the macro difference {se_macro:.2f} (reported, not gated)")
    print(f"- T4(ii) per-family non-regression [design 365-371 as amended, addendum A2.1-A2.3]: two floors per family; "
          f"allowance a = min(max(m, {QA_SE_MULT:g} x SE), {QA_CAP_PP:g}), m = ceil({NONREG_BASE} x sqrt({NONREG_REF_N}/n)), SE = bootstrap SE of the mean "
          f"paired per-item difference x100 ({QA_BOOT_B} resamples, seed {QA_BOOT_SEED}); room size has no B0 floor (uncovered)\n")
    print("| family | n | m | candidate | v1.1 | diff vs v1.1 (unrounded) | SE | a | v1.1 floor | B0 | diff vs B0 (unrounded) | SE | a | B0 floor | verdict |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|")
    t4ii = True
    fam_rows = []
    for cat in sorted(FAMILY_N):
        n = V.agg["per_category"][cat]["n"]
        m = margin(n)
        assert m == NONREG_TABLE_M[cat], (cat, n, m, NONREG_TABLE_M[cat])
        res = {}
        for ref, R in (("v11", V), ("b0", B)):
            diff = C.agg["per_category"][cat]["score_pct"] - R.agg["per_category"][cat]["score_pct"]
            rawd = C.raw_cat[cat] - R.raw_cat[cat]
            d = np.array([100.0 * (C.score[q] - R.score[q]) for q in by_cat[cat]])
            se = boot_se(d)
            se_a = float(d.std(ddof=1) / math.sqrt(len(d)))
            allow = qa_allowance(m, se)
            gated = not (ref == "b0" and cat in UNCOVERED_FAMILIES)
            ok = round(diff + allow, 9) >= 0
            notes = []
            if (round(rawd + allow, 9) >= 0) != ok:
                notes.append("unrounded decides differently")
            if (round(diff + qa_allowance(m, se_a), 9) >= 0) != ok:
                notes.append("analytic SE decides differently")
            if ok and round(diff + m, 9) < 0:
                notes.append("below the bare margin; passes on the noise allowance")
            res[ref] = dict(diff=diff, rawd=rawd, se=se, se_analytic=se_a, allow=allow, gated=gated, ok=ok, notes=notes)
            if gated:
                t4ii &= ok
        rv, rb = res["v11"], res["b0"]
        def cell(r):
            if not r["gated"]:
                return "reported only (uncovered)"
            return ("PASS" if r["ok"] else "FAIL") + (f" ({'; '.join(r['notes'])})" if r["notes"] else "")
        fam_ok = rv["ok"] and (rb["ok"] or not rb["gated"])
        fam_rows.append((cat, fam_ok, rv, rb))
        print(f"| {cat} | {n} | {m} | {C.agg['per_category'][cat]['score_pct']:.2f} | {V.agg['per_category'][cat]['score_pct']:.2f} | "
              f"{rv['diff']:+.2f} ({rv['rawd']:+.4f}) | {rv['se']:.2f} | {rv['allow']:.2f} | {cell(rv)} | {B.agg['per_category'][cat]['score_pct']:.2f} | "
              f"{rb['diff']:+.2f} ({rb['rawd']:+.4f}) | {rb['se']:.2f} | {rb['allow']:.2f} | {cell(rb)} | {'PASS' if fam_ok else 'FAIL'} |")
    fam_fail = []
    for c, ok, rv, rb in fam_rows:
        if not ok:
            floors = (["v1.1"] if not rv["ok"] else []) + (["B0"] if (rb["gated"] and not rb["ok"]) else [])
            fam_fail.append(f"{c} ({' and '.join(floors)} floor)")
    print(f"\nT4(ii) v2.1: {'PASS' if t4ii else 'FAIL on ' + ', '.join(fam_fail)} "
          f"(the formula reproduces the design table's m for all nine families)")
    dm = C.raw_micro - B.raw_micro  # eval_g3_gate.gate_r0_dev subtracts unrounded item means
    print(f"- Flag [design 400-401]: micro {C.raw_micro:.4f} - B0 {B.raw_micro:.4f} = {dm:+.4f} "
          f"(macro diff {C.agg['official_pct'] - B.agg['official_pct']:+.4f}) -> "
          f"{'FLAG: expect no QA WIN over B0; the orchestrator decides whether downstream waits' if dm < MICRO_FLAG_PP else 'no flag'}")
    ver = {"iii": load_verdict(a.geom_verdict, GEOM_VERDICT_KIND, C.identity, V.identity),
           "iv": load_verdict(a.slot_verdict, SLOT_VERDICT_KIND, C.identity, V.identity)}
    print(f"- T4(iii) geometry [design 377-393 as amended, addendum A1]: {ver['iii'][0]} ({ver['iii'][1]})")
    print(f"- T4(iv) slot use [design 395-398, unchanged]: {ver['iv'][0]} ({ver['iv'][1]})")
    v3, v4 = ver["iii"][0], ver["iv"][0]

    # ---- outcome -> action (addendum A3) ----
    print("\n## Outcome -> action [addendum A3.1]\n")
    hs_fail = ([f"T3 ({', '.join(c['id'] + ' ' + c['direction'] for c in t3_fail)})"] if t3_fail else []) \
        + ([] if t4i else ["T4(i)"]) + ([] if t4ii else [f"T4(ii) ({', '.join(fam_fail)})"])
    row, why = decide_outcome(hs_fail, v3, v4)
    if row is None:
        print(f"OUTCOME: {tag}PENDING ({why}). Re-run a missing or INVALID geometry or slot job once under a new label (addendum A3.2).")
    else:
        name, cond, act = OUTCOMES[row]
        print(f"OUTCOME: {tag}{row} {name}: {cond} ({why})\n- Action: {act}")
    if t3_fail and "parent" in arms:  # the old row-2 criterion, diagnostic only (addendum A3.3)
        P = {c["id"]: c for c in T3["parent"]}
        shared = [c["id"] + " " + c["direction"] for c in t3_fail
                  if P[c["id"]]["verdict"] == "FAIL" and P[c["id"]]["direction"] == c["direction"] and c["direction"] in ("above", "below")]
        new = [c["id"] + " " + c["direction"] for c in t3_fail if (c["id"] + " " + c["direction"]) not in shared]
        print(f"- Diagnostic only (addendum A3.3): failed T3 statistics the old Stage-2 parent 5529a5a3 also fails in the same "
              f"direction: {shared}; not shared: {new}")


if __name__ == "__main__":
    main()
