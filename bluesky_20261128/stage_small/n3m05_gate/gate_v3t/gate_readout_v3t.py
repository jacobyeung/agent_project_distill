"""Gate read-out v3t: gate_readout_v3s.py (stage/n3_gate/gate_v3s, 6b8a9552; itself gate_readout_v3.py, frozen 3c3c9ed1,
changed for S3NN_NATIVE_BINDING_RULING) changed only for N3M05_NATIVE_BINDING_RULING (stage/n3m05_gate/make_gate_v3t.py).
It reads one candidate: label n3m05_native, weights sha 3c1d7039, a merged checkpoint (language model 0.5 x N3 + 0.5 x the
matched control, every other tensor N3's), given --native-ruled by gate_verdict_v3t.sh; its shard receipts must carry the
ruled builder_kwargs (else exit 3); the freeze check also needs the user's USER_THIRD_LOOK_RULING line naming this sha,
before a binding ruling line that names that line's sha256 and FROZEN_MANIFEST_V3T.sha256; claims use MERGE_CLAIM_RULING's
words and carry the four disclosures (third candidate, merged recipe, selected on development data, development rule).
Everything else is the frozen tool.

Gate read-out v3 for R1-dev predictions: T3, T4(i), T4(ii), T4(v), the flag and the outcome.

Specification: stage/gate_v3/GATE_V3.md (rule tags V1-V7). Like v2.1 (stage/gate_v2/gate_readout_v2_1.py, from which this is
copied), it reads stored predictions and re-scores them with the evaluator's own scorer (eval_7bench_qa.py from the R1-dev
code tar, loaded by path); it produces and grades no answer. Per-item gold is read from the R1-dev manifest only to re-score,
to group items by family and room, and to confirm the composition constants (declaration rule 4 allows this tool to load it).

Changes from gate_readout_v2_1.py:
  V1    set r1_dev (10,446 items, 58 rooms); identities, item-set hash and receipts checked for every arm; B1' readings are bound
        by hf_model_id, protocol and the B1P_STAGE_OK export sha in their live log (V1.3).
  V2    T4(v), new: candidate vs the B1' reading(s) chosen by V2.1 (like with like, and the comparison rule's pair when it is
        cross-protocol); macro (registry) and micro differences; 95% interval = union of the room-bootstrap percentile interval
        and D_raw +- 1.96 SE sqrt(G/(G-1)); BEATS / MATCHES / TRAILS with margin 2.0, a comparison-rule LOSS never MATCHES,
        and the claim's wording set by the lower bounds reached (V2.4-V2.5); the macro without room size, room size's
        share of the macro variance and ROOM-SIZE NOTEs for T4(i) and T4(v) (V2.7); the slot drop >= 1.0 pp printed (V2.8).
  V3.2  T4(ii) SEs are room-level bootstrap SEs (same draws as V2.3); m_f from R1-dev family sizes; the rest of A2 unchanged.
  V4    T3 bands from R1-dev's gold by v2.1's rule, gold-centred; composition constants checked against the manifest.
  V5    outcomes 1S, 1W, 2, 3, PENDING.

Usage (python >= 3.8 with numpy; e.g. /scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -B -I):
  gate_readout_v3.py --candidate P --candidate-receipt R --candidate-sha SHA [--candidate-label L]
                     --v11 P --v11-receipt R --b0 P --b0-receipt R [--v12b P --v12b-receipt R]
                     --b1p-r0dev-micro lr2e-6_primary=52.83 ... (all four, or --b1p-hi-unavailable "<ruling>")
                     --b1p NAME=P --b1p-receipt NAME=R --b1p-livelog NAME=F [--b1p-export-sha lr1e-5=SHA]
                     [--geom-verdict J] [--slot-verdict J] [--manifest M] [--scorer S]
                     [--reference-test --candidate-source bundle|hf_baseline] [--constructed-test]
  gate_readout_v3.py --no-qa "<why>" --candidate-sha SHA [--geom-verdict J] [--slot-verdict J]
NAME is one of lr2e-6_primary, lr2e-6_secondary, lr1e-5_primary, lr1e-5_secondary.
--constructed-test accepts any header identity and skips the B1' live-log binding (constructed files carry no real weights);
every other check runs, and the outcome line says CONSTRUCTED TEST (never a gate verdict).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import statistics
import subprocess
import sys
import tarfile
from collections import Counter
from pathlib import Path

import numpy as np

WS = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
DEFAULT_MANIFEST = WS / "stage/r1dev/set/r1_dev.jsonl"
DEFAULT_SCORER = WS / "stage/r1dev/code/spatial_v2/eval_7bench_qa.py"
BENCH = "r1_dev"
MANIFEST_SHA256 = "0d233c9adfc50a0da1f8c387076ba65b8ec2f406af041dc312b9beabd418543f"   # V1.1 (DECLARATION.md)
SCORER_SHA256 = "efcce1f6380c6b4f61f86596656c166c5458799bd4c0f645fcd4ef291d6a8206"     # V1.1 (code tar 87ae2da1)
ITEMSET_SHA256 = "62322fdf2e6938be7089573a0921fbd6bb5e8d8423a1b7c4dfb3cffb0808a3dd"    # V1.1 (DECLARATION.md)
N_ITEMS, N_ROOMS, N_LETTERED = 10446, 58, 6271                                          # V1.1, stats.json
FAMILY_N = {                                                                           # V1.1, stats.json per_family
    "obj_appearance_order": 1143, "object_abs_distance": 1820, "object_counting": 1212,
    "object_rel_direction_easy": 1328, "object_rel_direction_hard": 1326, "object_rel_direction_medium": 1328,
    "object_rel_distance": 1146, "object_size_estimation": 1085, "room_size_estimation": 58,
}
FAMILIES = sorted(FAMILY_N)
REF_SHA = {  # V1.2
    "v11": "9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad",
    "b0": "017d6fcd99c21be1711b2e8a2136e2d9def97fd935553ec346660f7977ed7aa4",
    "v12b": "c0cb4050368be98e8660fe850b6b7899e53c8f683245c8dd25ddee03ebb2970e",
    "b1p": "2ecaebaba084aadf6e3cb18f2a4c8db66629a2128d450462e99639de91e8d95b",
}
# N3M05_NATIVE_BINDING_RULING (1), (4): the one ruled exception to V5.2 rule 6 and its inference configuration
NATIVE_LABEL, NATIVE_SHA = "n3m05_native", "3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129"
NATIVE_BKW = {"num_views": 16, "vis_placement": "user_turn", "vis_markers": "on", "mrope_mode": "native"}
# MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING: the merged candidate's two parents, the merge, and the claim subject
MERGE_PARENT_N3 = "e58af63c1efccd3ec880a541c1e109102a2cfb368a2401cbc31406c42b35c428"
MERGE_PARENT_B1P = "1aaaf5c3104640d4567a2f818e4a194202295a9c43d4c475111841dd8c92be89"
MERGE_TOOL_SHA, MERGE_JOB = "18815588148d92bc5017c8dd29914158c0690006ca47f0967438fee6a94b9c44", "180128"
N3M05_SUBJECT = ("one Spatial-V2 checkpoint, whose language model averages the Spatial-V2 and the matched-control weights "
                 f"(n3m05, weights {NATIVE_SHA[:16]}...: 0.5 x Spatial-V2 N3 {MERGE_PARENT_N3[:16]}... + 0.5 x the matched "
                 f"control B1' LR 2e-6 {MERGE_PARENT_B1P[:16]}...; every other tensor N3's), read with the backbone's native "
                 "input layout,")
N3M05_CLAIM_TAIL = ("; it was the third checkpoint read on R1-dev, read after two verdicts were known; half of its language "
                    "model is the matched control's own weights, so this is a comparison with one of its own two parents, "
                    "not between independent models; interpolation strength 0.5 was kept among three read on development "
                    "data; the development rule fixed beforehand was INCONCLUSIVE (one R0-dev habit band, counting answers "
                    "of 1, 15.32% against a ceiling of 15.00%; the control reads 15.58%); no sentence about the geometry "
                    "stages or the geometry pathway (MERGE_CLAIM_RULING, V2.5, V2.8)")
NATIVE_SHARDS_WANT = None   # N3M05_NATIVE_BINDING_RULING (4): the shard count the registration note records
NATIVE_SWITCH_KEYS = ("vis_placement", "vis_markers", "mrope_mode")
NATIVE_CODE_SHA = "5333ddb64e4799e3d08c2ba82364fc7cda89abf955f8cdf431b605df8ff1c9fa"
NATIVE_SWITCHES = "--bundle-vis-placement user_turn --bundle-vis-markers on --bundle-mrope native"
B1P_NAMES = ("lr2e-6_primary", "lr2e-6_secondary", "lr1e-5_primary", "lr1e-5_secondary")
B1P_EXPORT_SHA = {"lr2e-6": "1aaaf5c3104640d4567a2f818e4a194202295a9c43d4c475111841dd8c92be89"}  # V1.3; lr1e-5 given at run time
B1P_ROWS_SHA256 = "42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792"  # V2.0: the QA rows file B1' trained on
PROTOCOL = {  # V1.3 (COMPARISON_RULE.md section 2); B0 is read in the secondary protocol exactly
    "primary": {"think_mode": "strip", "hf_format_instruction": False, "hf_prefill_answer": False, "max_new_tokens": 32,
                "do_sample": False, "num_beams": 1, "images_per_item": 16, "image_hw": [320, 320], "stop_strings": []},
    "secondary": {"think_mode": "nothink", "hf_format_instruction": True, "hf_prefill_answer": True, "max_new_tokens": 32,
                  "do_sample": False, "num_beams": 1, "images_per_item": 16, "image_hw": [320, 320],
                  "stop_strings": ["</answer>"]},
}
BUNDLE_GEN = {"max_new_tokens": 32, "decode": "greedy"}   # the candidate's, v1.1's and v1.2b's bundle protocol (V2.1)
RECEIPT_KIND = "eval_7bench_qa_merged"                     # V1.2: merged receipt facts every arm must carry
HF_PROCESSOR_PREFIX, HF_DTYPE = "ImageOnlyVLProcessor", "bf16"   # V1.3 (COMPARISON_RULE.md section 2: image_only, bf16)

# ---- T3 (V4.1): gold counts from stats.json; bands = gold share +- 15 pp (shares) or factor 2 (medians) ----
COUNT_N = 1212
COUNT_GOLD_K = {"count_eq1": 0, "count_eq2": 594, "count_3to4": 395, "count_ge5": 223}
COUNT_TOL_PP = 15.0                    # design 324
COUNT_NONE_MAX = 15.0                  # A4.6
LETTER_UNIFORM_FROZEN = {"A": 32.0589, "B": 32.0589, "C": 21.4705, "D": 14.4116}  # V4.1 (1/k per item over its k options)
LETTER_GOLD_K = {"A": 2023, "B": 1961, "C": 1389, "D": 898}                         # stats.json (composition check only)
LETTER_TOL_PP = 5.0                    # design 337
OUT_OF_RANGE_MAX_PCT = 1.0             # design 338
SIZE_N, SIZE_GOLD_MEDIAN_CM, SIZE_LT25_K, SIZE_GE200_K = 1085, 51.0, 242, 154
ABS_N, ABS_GOLD_MEDIAN_M = 1820, 1.86
HARD_N, HARD_FRONT_K = 1326, 757
MEDIUM_N, MEDIUM_BACK_K = 1328, 368
ROOM_GOLD_MEDIAN = 15.755              # stats.json (composition check only; T3(c) exempt)
SHARE_TOL_PP = 15.0                    # design 348-354
MEDIAN_FACTOR = 2.0                    # design 347, 358


def share_band(k, n, tol):
    g = 100.0 * k / n
    return (max(0.0, g - tol), g + tol)


COUNT_BANDS = {s: share_band(k, COUNT_N, COUNT_TOL_PP) for s, k in COUNT_GOLD_K.items()}
COUNT_NONE_BAND = (0.0, COUNT_NONE_MAX)
SIZE_MEDIAN_BAND_CM = (SIZE_GOLD_MEDIAN_CM / MEDIAN_FACTOR, SIZE_GOLD_MEDIAN_CM * MEDIAN_FACTOR)
SIZE_LT25_BAND = share_band(SIZE_LT25_K, SIZE_N, SHARE_TOL_PP)
SIZE_GE200_BAND = share_band(SIZE_GE200_K, SIZE_N, SHARE_TOL_PP)
HARD_FRONT_BAND = share_band(HARD_FRONT_K, HARD_N, SHARE_TOL_PP)
MEDIUM_BACK_BAND = share_band(MEDIUM_BACK_K, MEDIUM_N, SHARE_TOL_PP)
ABSDIST_MEDIAN_BAND_M = (ABS_GOLD_MEDIAN_M / MEDIAN_FACTOR, ABS_GOLD_MEDIAN_M * MEDIAN_FACTOR)

# ---- T4 ----
GAIN_MIN_PP = 1.0                      # V3.1 (design 362)
NONREG_BASE, NONREG_REF_N = 3.7, 80    # V3.2 (design 365)
NONREG_M = {"obj_appearance_order": 1, "object_abs_distance": 1, "object_counting": 1, "object_rel_direction_easy": 1,
            "object_rel_direction_hard": 1, "object_rel_direction_medium": 1, "object_rel_distance": 1,
            "object_size_estimation": 2, "room_size_estimation": 5}     # V3.2 table (checked against the formula)
UNCOVERED_FAMILIES = {"room_size_estimation"}   # V3.3 / A2.3: no B0 floor
QA_SE_MULT, QA_CAP_PP = 2.0, 9.0       # A2.2 (V3.2)
TS_RE = r"\[\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\]"   # the launcher's log() prefix, [UTC]
BOOT_B, BOOT_SEED = 10000, 20261202    # V2.3 / V3.2: room resamples; one fresh generator per reference
ITEM_BOOT_SEED = 0                     # V2.5: the comparison rule's own LOSS interval (COMPARISON_RULE.md section 4)
BEAT_MIN_PP = 1.0                      # V2.5 (COMPARISON_RULE.md section 5 WIN margin)
TIE_MARGIN_PP = 1.0                    # V2.5 (COMPARISON_RULE.md section 5 LOSS margin; the 1-point wording tier)
NI_MARGIN_PP = 2.0                     # V2.4
ROOM = "room_size_estimation"          # V3.3 / V2.6: macro without room size and its variance share are printed
MICRO_FLAG_PP = 3.0                    # V3.6 (design 400)
GEOM_VERDICT_KIND = "gate_v2_1_geom_verdict"   # V3.4 (A1.5)
SLOT_VERDICT_KIND = "gate_v2_slot_verdict"     # V3.5
T4V_RANK = {"BEATS": 2, "MATCHES": 1, "TRAILS": 0}

CAT = {"count": "object_counting", "size": "object_size_estimation", "abs": "object_abs_distance",
       "room": "room_size_estimation", "hard": "object_rel_direction_hard", "medium": "object_rel_direction_medium"}

OUTCOMES = {  # V5.1
    "1S": ("SEAL, strong claim", "T3, T4(i), T4(ii), T4(iii), T4(iv) pass and T4(v) BEATS every required B1' reading",
           "Seal. The LIBERO fine-tune and navigation start from it; the six benchmarks are read once, and B1' is read once on "
           "the five verdict benchmarks in the comparison rule's pair only (COMPARISON_RULE.md section 3.3; the like-with-like "
           "reading, when different, is an R1-dev reading only). R1-dev supports the strong claim in the words printed under "
           "T4(v); each benchmark sentence still needs its own WIN against B0 and B1' (COMPARISON_RULE.md section 6)."),
    "1W": ("SEAL, weak claim", "T3, T4(i), T4(ii), T4(iii), T4(iv) pass and T4(v) MATCHES (the less favourable result)",
           "Seal; the same downstream actions. The QA claim is the one-sided wording printed under T4(v) ('no more than 2 "
           "points below the matched control', or 'no more than 1 point below' when every lower bound clears -1.0), on R1-dev; "
           "never 'no cost' or 'matches' without that bound, no sentence credits the geometry stages for QA, says the answers "
           "use the geometry pathway (that needs the D-WS diagnostic and a slot drop of at least 1.0 pp) or claims action "
           "performance (that needs the downstream results)."),
    "2": ("DO NOT SEAL: geometry or slot", "T4(iii) or T4(iv) fails, whatever else fails",
          "Do not seal. v1.1 stays the checkpoint downstream starts from unless the orchestrator rules otherwise. "
          "Diagnose the regression. No automatic retraining."),
    "3": ("DO NOT SEAL: habit, score or matched control",
          "T3, T4(i) or T4(ii) fails, or T4(v) TRAILS, while neither T4(iii) nor T4(iv) fails",
          "Do not seal. Diagnose on R0-dev. No automatic retraining. v1.1 stays the reference unless the orchestrator rules "
          "otherwise; no benchmark read and no fine-tune starts from the candidate."),
}
# A4 reading 4 (unchanged): the whole answer segment is one letter, optionally after "answer:" / "the answer is"
_WHOLE_LETTER_RE = re.compile(r"^(?:(?:the\s+)?answer\s*(?:is)?\s*[:\-]?\s*)?\**\(?([A-Za-z])\)?\**[\.\):]?$",
                              re.IGNORECASE | re.ASCII)


def load_scorer(path: Path):
    spec = importlib.util.spec_from_file_location("eval_7bench_qa_scorer_v3", str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def sha256(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


MEM_PREDS, MEM_RECEIPTS = {}, {}       # path string -> (header, rows) / receipt dict: the tests' hook, and the tars read below
MEM_LINES = {}                         # path string -> prediction lines read from a receipts tar in memory (never written)
GCLOUD = "/scratch/jjyeung/gcloud_local/gcloud_orchard.sh"


def fetch_bytes(uri):
    """A GCS object (or, in the local test mode GATE_V3_LOCAL_GCS, its mirror) into memory; nothing is written."""
    local = os.environ.get("GATE_V3_LOCAL_GCS")
    if uri.startswith("gs://"):
        if local:
            return Path(local, uri[5:]).read_bytes()
        try:
            r = subprocess.run([GCLOUD, "storage", "cat", uri], capture_output=True, timeout=900)
        except subprocess.TimeoutExpired:
            raise OSError(f"fetch timed out for {uri} (transport: re-run the verdict, never the evaluation)")
        if r.returncode != 0:
            raise OSError(f"fetch failed for {uri} (transport: re-run the verdict, never the evaluation)")
        return r.stdout
    return Path(uri).read_bytes()


def load_tar(uri, key, want_bkw=None, forbid_native=False):
    """V1.2 / V7: read a receipts tar into memory and register its predictions and receipt under `key`; returns
    (preds key, receipt key, tar sha256, predictions sha256, receipt bytes). The per-item file never reaches disk."""
    b = fetch_bytes(uri)   # OSError: transport (PENDING); anything raised below: a malformed evaluation output (INVALID)
    with tarfile.open(fileobj=io.BytesIO(b)) as tf:
        names = tf.getnames()
        if len(names) != len(set(names)):
            raise ValueError(f"{uri}: duplicate tar members")
        preds = tf.extractfile(tf.getmember("out/merged_preds.jsonl")).read()
        rc = tf.extractfile(tf.getmember("out/merged_receipt.json")).read()
        merged = json.loads(rc)
        members = {n_.split("/")[-1]: n_ for n_ in names if re.fullmatch(r"out/receipt_shard\d+of\d+\.json", n_)}
        listed = merged.get("shard_receipts")
        if not isinstance(listed, list) or not listed or len(set(listed)) != len(listed) or set(listed) != set(members):
            raise ValueError(f"{uri}: the shard receipts in the tar are not exactly the merged receipt's list (V1.2)")
        n_sh = len(listed)
        if want_bkw is not None and n_sh != NATIVE_SHARDS_WANT:   # N3M05_NATIVE_BINDING_RULING (4)
            raise ValueError(f"{uri}: {n_sh} shard receipts, not the {NATIVE_SHARDS_WANT} shard(s) the registration note records")
        if merged.get("num_shards") != n_sh or set(listed) != {f"receipt_shard{i:02d}of{n_sh:02d}.json" for i in range(n_sh)}:
            raise ValueError(f"{uri}: the merged receipt's shard count or shard names are not the producer's (V1.2)")
        idxs, shard_rows = [], {}
        for nm in listed:   # V1.2: every shard of this merge, from this run, with the runtime guard and 16 views
            sr = json.loads(tf.extractfile(tf.getmember(members[nm])).read())
            if sr.get("kind") != "eval_7bench_qa_shard" or sr.get("num_shards") != len(listed) or \
                    sr.get("model_identity_sha256") != merged.get("model_identity_sha256") or \
                    sr.get("full_item_set_sha256") != merged.get("full_item_set_sha256"):
                raise ValueError(f"{uri}: shard receipt {nm} does not belong to this merge (V1.2)")
            idxs.append(sr.get("shard_idx"))
            if (sr.get("zero_tool") or {}).get("runtime_guard") is not True:
                raise ValueError(f"{uri}: a shard ran without the runtime zero-tool guard (V1.2)")
            nv = (sr.get("builder_kwargs") or {}).get("num_views")
            if nv is not None and nv != 16:
                raise ValueError(f"{uri}: a shard showed {nv} views, not 16 (V1.2)")
            if want_bkw is not None and sr.get("builder_kwargs") != want_bkw:   # N3M05_NATIVE_BINDING_RULING (4)
                raise ValueError(f"{uri}: shard {nm} records builder_kwargs {sr.get('builder_kwargs')}, not the ruled "
                                 f"native-layout configuration {want_bkw}")
            if forbid_native and any(k_ in (sr.get("builder_kwargs") or {}) for k_ in NATIVE_SWITCH_KEYS):
                raise ValueError(f"{uri}: shard {nm} records layout switches; the v1.2b reference row is its raw-prefix "
                                 f"reading (N3M05_NATIVE_BINDING_RULING (1))")
            want_pf = f"preds_shard{sr.get('shard_idx', -1):02d}of{n_sh:02d}.jsonl" if isinstance(sr.get("shard_idx"), int) else None
            pf = f"out/{sr.get('preds_file')}"
            if sr.get("preds_file") != want_pf or pf not in names:
                raise ValueError(f"{uri}: shard {nm} names no prediction file of its own in the tar (V1.2)")
            sb = tf.extractfile(tf.getmember(pf)).read()
            if hashlib.sha256(sb).hexdigest() != sr.get("preds_sha256"):
                raise ValueError(f"{uri}: shard predictions differ from their receipt's digest (V1.2)")
            for ln in sb.decode().splitlines():
                o = json.loads(ln) if ln.strip() else {}
                if "qid" in o:
                    if o["qid"] in shard_rows:
                        raise ValueError(f"{uri}: a qid appears in two shards (V1.2)")
                    shard_rows[o["qid"]] = o
        if sorted(idxs) != list(range(n_sh)):
            raise ValueError(f"{uri}: shard indices are not 0..{n_sh - 1} (V1.2)")
        merged_rows = {}
        for ln in preds.decode().splitlines():
            o = json.loads(ln) if ln.strip() else {}
            if "qid" in o:
                merged_rows[o["qid"]] = o
        if merged_rows != shard_rows:   # the merge writes the shards' rows unchanged, sorted by qid
            raise ValueError(f"{uri}: the merged predictions are not the verified shards' rows (V1.2)")
    MEM_LINES[key] = preds.decode().splitlines()
    MEM_RECEIPTS[key + "#receipt"] = json.loads(rc)
    return key, key + "#receipt", hashlib.sha256(b).hexdigest(), hashlib.sha256(preds).hexdigest(), rc


def load_manifest(p: Path):
    rows = [json.loads(l) for l in Path(p).read_text().splitlines() if l.strip()]
    man = {}
    for r in rows:
        if r["qid"] in man:
            raise SystemExit("a duplicate qid in the manifest (V7: counts only)")
        man[r["qid"]] = r
    return man


def load_preds(p: Path):
    if str(p) in MEM_LINES:
        lines = MEM_LINES[str(p)]
    elif str(p) in MEM_PREDS:
        h, rr = MEM_PREDS[str(p)]
        lines = [json.dumps({"_header": h})] + [json.dumps(r) for r in rr]
    else:
        lines = Path(p).read_text().splitlines()
    hdr, rows, nh = {}, {}, 0
    for l in lines:
        if not l.strip():
            continue
        r = json.loads(l)
        if "_header" in r:
            nh += 1
            if nh > 1:
                raise SystemExit(f"{p}: more than one header (V1.2)")
            hdr = r["_header"]
            continue
        sc = r.get("score")
        if isinstance(sc, bool) or not isinstance(sc, (int, float)) or not math.isfinite(float(sc)):
            raise SystemExit(f"{p}: a non-numeric or non-finite stored score (V1.2)")
        if r.get("benchmark") != BENCH or r.get("slot_intervention_mode", "none") != "none":
            raise SystemExit(f"{p}: a row that is not an unshuffled {BENCH} prediction")
        if r["qid"] in rows:
            raise SystemExit(f"a duplicate qid in {p}")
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
    """A4 reading 4: an explicit letter beyond the item's options, read only when the scorer's own parse returned None."""
    seg = E._answer_segment(text).strip().strip("*`'\" \t\n")
    m = _WHOLE_LETTER_RE.match(seg)
    if not m:
        return None
    x = m.group(1).upper()
    if x not in E.LETTERS:   # an unexpected character never crashes the read-out
        return None
    return x if E.LETTERS.index(x) >= n_opts else None


class Ctx:
    """The manifest, grouped by family and room (V1.1)."""

    def __init__(self, man, E):
        self.man, self.E = man, E
        self.qids = sorted(man)
        self.by_cat = {}
        for q in self.qids:
            self.by_cat.setdefault(man[q]["category"], []).append(q)
        self.rooms = sorted({man[q]["scene_id"] for q in self.qids})
        self.ridx = {r: i for i, r in enumerate(self.rooms)}
        self.fidx = {f: i for i, f in enumerate(FAMILIES)}
        self.N = np.zeros((len(self.rooms), len(FAMILIES)))
        for q in self.qids:
            self.N[self.ridx[man[q]["scene_id"]], self.fidx[man[q]["category"]]] += 1


class Arm:
    def __init__(self, key, name, path, ctx: Ctx, want_sha, want_source=("bundle",), receipt=None, protocol=None,
                 constructed=False):
        man, E = ctx.man, ctx.E
        self.key, self.name, self.path = key, name, Path(path)
        self.hdr, self.rows = load_preds(self.path)
        self.identity = self.hdr.get("model_identity_sha256") or self.hdr.get("bundle_sha256")
        self.notes = []
        if want_sha and self.identity != want_sha:
            raise SystemExit(f"{key}: prediction header identity {self.identity} != expected {want_sha}")
        if not want_sha and not constructed:
            raise SystemExit(f"{key}: no expected identity")
        self.source = self.hdr.get("model_source")
        if self.source not in want_source:
            raise SystemExit(f"{key}: prediction header model_source {self.source!r} not in {want_source}")
        if self.hdr.get("full_item_set_sha256") != ITEMSET_SHA256:
            raise SystemExit(f"{key}: item-set hash {self.hdr.get('full_item_set_sha256')} != {ITEMSET_SHA256} (V1.1)")
        missing = sorted(set(man) - set(self.rows))
        extra = sorted(set(self.rows) - set(man))
        if missing or extra:
            raise SystemExit(f"{key}: {len(missing)} manifest qids missing, {len(extra)} extra")
        badcat = [q for q, r in self.rows.items() if r.get("category") != man[q]["category"]]
        if badcat:
            raise SystemExit(f"{key}: {len(badcat)} rows carry a category different from the manifest")
        self.receipt = self._check_receipt(receipt, protocol, constructed)
        self.rescore_mismatch = 0
        self.parsed, self.letter, self.oor, self.score = {}, {}, {}, {}
        scored = []
        for q in ctx.qids:
            r, m = self.rows[q], man[q]
            s, p = E.score_prediction(m["answer_type"], str(r["pred_text"]), m["gold"], m.get("options"), m.get("label_set"))
            if abs(s - float(r["score"])) > 1e-9:
                self.rescore_mismatch += 1
            self.parsed[q] = p
            self.score[q] = float(s)
            if m.get("options"):
                self.letter[q] = p
                self.oor[q] = out_of_range_letter(E, str(r["pred_text"]), len(m["options"])) if p is None else None
            scored.append({"qid": q, "benchmark": BENCH, "category": m["category"], "score": s})
        if self.rescore_mismatch:  # V1.2: a reference row or B1' reading becomes INVALID; a required arm stops the read-out
            raise SystemExit(f"{key}: stored scores disagree with the scorer on {self.rescore_mismatch} rows")
        self.agg = E.aggregate(scored, macro_benchmarks=[BENCH])[BENCH]
        sizes = {c: v["n"] for c, v in self.agg["per_category"].items()}
        if sizes != FAMILY_N:
            raise SystemExit(f"{key}: family sizes differ from V1.1: {sizes}")
        tb = ((self.receipt or {}).get("tables") or {}).get(BENCH)
        if tb is None and not constructed:
            raise SystemExit(f"{key}: the receipt carries no {BENCH} table (V1.2)")
        if tb is not None and not all(isinstance(tb.get(k_), (int, float)) and abs(tb[k_] - self.agg[k_]) <= 1.5e-4
                                      for k_ in ("official_pct", "micro_pct")):   # one unit of the receipt's 4-decimal rounding
            raise SystemExit(f"{key}: the receipt's table {tb.get('official_pct')}/{tb.get('micro_pct')} differs from the rescored "
                             f"{self.agg['official_pct']}/{self.agg['micro_pct']} (V1.2)")
        self.S = np.zeros_like(ctx.N)
        for q in ctx.qids:
            self.S[ctx.ridx[man[q]["scene_id"]], ctx.fidx[man[q]["category"]]] += self.score[q]
        self.raw_cat = {f: 100.0 * self.S[:, ctx.fidx[f]].sum() / ctx.N[:, ctx.fidx[f]].sum() for f in FAMILIES}
        self.raw_macro = math.fsum(self.raw_cat.values()) / len(FAMILIES)
        self.raw_micro = 100.0 * math.fsum(self.score.values()) / len(self.score)

    def _check_receipt(self, receipt, protocol, constructed):
        """V1.2-V1.3: one consistent identity across header and merged receipt, the item set, and the generation protocol."""
        if receipt is None:
            raise SystemExit(f"{self.key}: merged_receipt.json is required (V1.2)")
        d = MEM_RECEIPTS[str(receipt)] if str(receipt) in MEM_RECEIPTS else json.loads(Path(receipt).read_text())
        if d.get("model_identity_sha256") != self.identity:
            raise SystemExit(f"{self.key}: receipt identity {d.get('model_identity_sha256')} != prediction header {self.identity}")
        if d.get("model_source") != self.source:
            raise SystemExit(f"{self.key}: receipt model_source {d.get('model_source')} != header {self.source} (V1.2)")
        if d.get("full_item_set_sha256") != ITEMSET_SHA256 or d.get("n_items") != N_ITEMS:
            raise SystemExit(f"{self.key}: receipt item set {d.get('full_item_set_sha256')} n={d.get('n_items')} (V1.1)")
        if d.get("kind") != RECEIPT_KIND or (d.get("dataset_meta") or {}).get("benchmarks") != [BENCH]:
            raise SystemExit(f"{self.key}: receipt kind {d.get('kind')} / benchmarks {(d.get('dataset_meta') or {}).get('benchmarks')} "
                             f"is not a merged {BENCH} evaluation (V1.2)")
        if (d.get("zero_tool") or {}).get("tool_calls") != 0:
            raise SystemExit(f"{self.key}: receipt zero_tool {d.get('zero_tool')} (V1.2)")
        cnt = ((d.get("dataset_meta") or {}).get("counts") or {}).get(BENCH) or {}
        if (cnt.get("file_sha256"), cnt.get("n_raw"), cnt.get("n_eval")) != (MANIFEST_SHA256, N_ITEMS, N_ITEMS):
            raise SystemExit(f"{self.key}: receipt read manifest {str(cnt.get('file_sha256'))[:16]} with {cnt.get('n_raw')}/"
                             f"{cnt.get('n_eval')} items, not the declared R1-dev manifest (V1.1)")
        hb = self.hdr.get("bundle_sha256")
        if self.source == "hf_baseline":
            if hb is not None or d.get("bundle_sha256") is not None:
                raise SystemExit(f"{self.key}: an HF baseline must carry bundle_sha256 None (header {hb}) (V1.2)")
            g = d.get("hf_generation") or {}
            want = PROTOCOL[protocol]
            bad = {k: g.get(k) for k, v in want.items() if g.get(k) != v}
            if not str(g.get("processor_impl", "")).startswith(HF_PROCESSOR_PREFIX) or g.get("dtype") != HF_DTYPE:
                bad.update(processor_impl=g.get("processor_impl"), dtype=g.get("dtype"))
            st = d.get("hf_stop_strings")
            st_want = ({"requested_count": N_ITEMS, "fallback_count": 0, "stop_strings": ["</answer>"], "stop_strings_used": True}
                       if want["hf_prefill_answer"] else
                       {"requested_count": 0, "fallback_count": 0, "stop_strings": [], "stop_strings_used": False})
            if not isinstance(st, dict) or any(st.get(k_) != v_ for k_, v_ in st_want.items()):
                bad.update(hf_stop_strings=st)
            if bad:
                raise SystemExit(f"{self.key}: receipt generation {bad} is not the {protocol} protocol {want} (V1.3)")
        else:
            if hb != self.identity or d.get("bundle_sha256") != self.identity:
                raise SystemExit(f"{self.key}: bundle_sha256 header {hb} / receipt {d.get('bundle_sha256')} != identity "
                                 f"{self.identity} (V1.2)")
            g = d.get("bundle_generation") or {}
            bad = {k: g.get(k) for k, v in BUNDLE_GEN.items() if g.get(k) != v}
            if bad:
                raise SystemExit(f"{self.key}: receipt bundle_generation {bad} differs from {BUNDLE_GEN} (V2.1)")
        return d


def check(id_, chk, label, value, band, inputs, line):
    if band is None:
        return dict(id=id_, check=chk, label=label, value=value, band=None, verdict="EXEMPT", direction="ok", inputs=inputs, line=line)
    d = direction(value, band)
    return dict(id=id_, check=chk, label=label, value=value, band=band, verdict="PASS" if d == "ok" else "FAIL", direction=d,
                inputs=inputs, line=line)


def letter_uniform(ctx):
    L = ctx.E.LETTERS
    lq = [q for q in ctx.qids if ctx.man[q].get("options")]
    exact = Counter()
    for q in lq:
        k = len(ctx.man[q]["options"])
        for i in range(k):
            exact[L[i]] += 1.0 / k
    return {X: pct(exact[X], len(lq)) for X in "ABCD"}, lq


def t3(arm: Arm, ctx: Ctx):
    """T3 checks (V4.1), gold-centred bands."""
    out, man, E, by_cat = [], ctx.man, ctx.E, ctx.by_cat
    L = E.LETTERS
    qs = by_cat[CAT["count"]]
    num = [arm.parsed[q] for q in qs if isinstance(arm.parsed[q], (int, float))]
    k = {"count_eq1": sum(1 for v in num if v == 1), "count_eq2": sum(1 for v in num if v == 2),
         "count_3to4": sum(1 for v in num if 3 <= v <= 4), "count_ge5": sum(1 for v in num if v >= 5)}
    outside = len(num) - sum(k.values())
    unparsed = len(qs) - len(num)
    for sid, lab in (("count_eq1", "{1}"), ("count_eq2", "{2}"), ("count_3to4", "{3-4}"), ("count_ge5", ">=5")):
        out.append(check(sid, "T3(a)", f"counting share {lab}", pct(k[sid], len(qs)), COUNT_BANDS[sid],
                         f"{k[sid]}/{len(qs)} items (gold {pct(COUNT_GOLD_K[sid], COUNT_N):.2f}%); parsed-only "
                         f"{pct(k[sid], len(num)):.1f}% of {len(num)}; parsed outside every stratum {outside}; unparsed {unparsed}",
                         "V4.1; design 324"))
    vals_out = {v for v in num if not (v == 1 or v == 2 or 3 <= v <= 4 or v >= 5)}   # counted, never printed (V7)
    out.append(check("count_none", "T3(a)", "counting share in no stratum", pct(outside + unparsed, len(qs)), COUNT_NONE_BAND,
                     f"{outside + unparsed}/{len(qs)} items (gold 0.0%): parsed outside every stratum {outside} "
                     f"({len(vals_out)} distinct values), unparsed {unparsed}", "V4.1; A4.6"))
    uni, lq = letter_uniform(ctx)
    inr = [arm.letter[q] for q in lq if arm.letter[q] is not None]
    oor = [q for q in lq if arm.oor[q] is not None]
    nolet = len(lq) - len(inr) - len(oor)
    for X in "ABCD":
        band = (uni[X] - LETTER_TOL_PP, uni[X] + LETTER_TOL_PP)
        c = sum(1 for x in inr if x == X)
        out.append(check(f"letter_{X}", "T3(b)", f"letter {X} share", pct(c, len(lq)), band,
                         f"{c}/{len(lq)} lettered items (option-count rate {uni[X]:.4f}%, gold "
                         f"{pct(LETTER_GOLD_K[X], N_LETTERED):.2f}%); parsed-only {pct(c, len(inr) + len(oor)):.1f}%",
                         "V4.1; design 337"))
    out.append(check("letter_out_of_range", "T3(b)", "letters the item does not offer", pct(len(oor), len(lq)),
                     (0.0, OUT_OF_RANGE_MAX_PCT),
                     f"{len(oor)}/{len(lq)} lettered items; no letter read {nolet}", "V4.1; design 338"))
    rq = by_cat[CAT["room"]]
    rv = [arm.parsed[q] for q in rq if isinstance(arm.parsed[q], (int, float))]
    out.append(check("room_exempt", "T3(c)", "room size (exempt; uncovered)", statistics.median(rv) if rv else float("nan"), None,
                     f"predicted median m2 over {len(rv)}/{len(rq)} parsed (gold median {ROOM_GOLD_MEDIAN:.2f}); enters T4",
                     "design 344"))
    sq = by_cat[CAT["size"]]
    sv = [arm.parsed[q] for q in sq if isinstance(arm.parsed[q], (int, float))]
    out.append(check("size_median", "T3(d)", "object size median (cm)", statistics.median(sv) if sv else float("nan"),
                     SIZE_MEDIAN_BAND_CM, f"median of {len(sv)}/{len(sq)} parsed (gold {SIZE_GOLD_MEDIAN_CM} cm)",
                     "V4.1; design 347"))
    for sid, f, band, gk, lab in (("size_lt25", lambda x: x < 25, SIZE_LT25_BAND, SIZE_LT25_K, "< 25 cm"),
                                  ("size_ge200", lambda x: x >= 200, SIZE_GE200_BAND, SIZE_GE200_K, ">= 2 m")):
        c = sum(1 for x in sv if f(x))
        out.append(check(sid, "T3(d)", f"object size share {lab}", pct(c, len(sq)), band,
                         f"{c}/{len(sq)} items (gold {pct(gk, SIZE_N):.2f}%); parsed-only {pct(c, len(sv)):.1f}% of {len(sv)}",
                         "V4.1; design 348-349"))

    def opt_text(q):
        x = arm.letter.get(q)
        return None if x is None else E._strip_option_prefix(man[q]["options"][L.index(x)]).strip().lower()
    for sid, cat, want, band, gk, gn, lab in (
            ("hard_front", CAT["hard"], {"front-left", "front-right"}, HARD_FRONT_BAND, HARD_FRONT_K, HARD_N,
             "hard: front-left + front-right share"),
            ("medium_back", CAT["medium"], {"back"}, MEDIUM_BACK_BAND, MEDIUM_BACK_K, MEDIUM_N, "medium: 'back' share")):
        qs2 = by_cat[cat]
        texts = [opt_text(q) for q in qs2]
        c = sum(1 for t in texts if t in want)
        npar = sum(1 for t in texts if t is not None)
        out.append(check(sid, "T3(e)", lab, pct(c, len(qs2)), band,
                         f"{c}/{len(qs2)} items (gold {pct(gk, gn):.2f}%); parsed-only {pct(c, npar):.1f}% of {npar}",
                         "V4.1; design 353-354"))
    aq = by_cat[CAT["abs"]]
    av = [arm.parsed[q] for q in aq if isinstance(arm.parsed[q], (int, float))]
    out.append(check("absdist_median", "T3(f)", "absolute distance median (m)", statistics.median(av) if av else float("nan"),
                     ABSDIST_MEDIAN_BAND_M, f"median of {len(av)}/{len(aq)} parsed (gold {ABS_GOLD_MEDIAN_M} m)",
                     "V4.1; design 358"))
    return out


def composition_check(ctx):
    """V4.1: confirm the frozen composition constants on this manifest (gold read for composition only)."""
    man, E = ctx.man, ctx.E
    L = E.LETTERS
    g = {c: [float(man[q]["gold"]) for q in ctx.by_cat[c]] for c in (CAT["count"], CAT["size"], CAT["abs"], CAT["room"])}
    cnt, size, absd, room = g[CAT["count"]], g[CAT["size"]], g[CAT["abs"]], g[CAT["room"]]
    uni, lq = letter_uniform(ctx)
    gl = Counter(E.gold_letter(man[q]["gold"], man[q]["options"]) for q in lq)

    def ot(q):
        m = man[q]
        return E._strip_option_prefix(m["options"][L.index(E.gold_letter(m["gold"], m["options"]))]).strip().lower()
    got = {
        "n_items": len(man), "n_rooms": len(ctx.rooms), "n_lettered": len(lq),
        "count_eq1": sum(c == 1 for c in cnt), "count_eq2": sum(c == 2 for c in cnt),
        "count_3to4": sum(3 <= c <= 4 for c in cnt), "count_ge5": sum(c >= 5 for c in cnt),
        "count_none": sum(not (c == 1 or c == 2 or 3 <= c <= 4 or c >= 5) for c in cnt),
        "size_median": round(statistics.median(size), 2), "size_lt25": sum(x < 25 for x in size),
        "size_ge200": sum(x >= 200 for x in size), "absdist_median": round(statistics.median(absd), 2),
        "room_median": round(statistics.median(room), 3),
        **{f"uniform_{X}": round(uni[X], 4) for X in "ABCD"}, **{f"gold_{X}": gl[X] for X in "ABCD"},
        "hard_front": sum(ot(q) in ("front-left", "front-right") for q in ctx.by_cat[CAT["hard"]]),
        "medium_back": sum(ot(q) == "back" for q in ctx.by_cat[CAT["medium"]]),
    }
    want = {"n_items": N_ITEMS, "n_rooms": N_ROOMS, "n_lettered": N_LETTERED, **COUNT_GOLD_K, "count_none": 0,
            "size_median": SIZE_GOLD_MEDIAN_CM, "size_lt25": SIZE_LT25_K, "size_ge200": SIZE_GE200_K,
            "absdist_median": ABS_GOLD_MEDIAN_M, "room_median": ROOM_GOLD_MEDIAN,
            **{f"uniform_{X}": LETTER_UNIFORM_FROZEN[X] for X in "ABCD"}, **{f"gold_{X}": LETTER_GOLD_K[X] for X in "ABCD"},
            "hard_front": HARD_FRONT_K, "medium_back": MEDIUM_BACK_K}
    bad = {k: (got[k], want[k]) for k in want if (abs(got[k] - want[k]) > 1e-9)}
    return got, bad


def margin(n):
    return math.ceil(NONREG_BASE * math.sqrt(NONREG_REF_N / n))


def fmt(v):
    return "undefined" if (isinstance(v, float) and math.isnan(v)) else f"{v:.2f}"


def qa_allowance(m, se):
    """A2.2 (V3.2): a = min(max(m, 2 x SE), 9)."""
    return min(max(m, QA_SE_MULT * se), QA_CAP_PP)


def room_boot(Sc, Sr, N, B=BOOT_B, seed=BOOT_SEED):
    """V2.3: resample rooms with replacement; per draw, each family's paired mean difference (x100), macro and micro.
    Sc, Sr: (rooms x families) score sums of the two arms; N: item counts. Family means and the macro use the draws in which
    every family has an item (all of them on R1-dev, where room size has one item in every room); micro uses every draw.
    Returns (fam (B' x F), macro (B'), micro (B), num (B x F), den (B x F), dropped); num and den keep every draw."""
    G = N.shape[0]
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, G, size=(B, G))
    W = np.zeros((B, G))
    np.add.at(W, (np.repeat(np.arange(B), G), idx.ravel()), 1.0)
    num, den = W @ (Sc - Sr), W @ N
    micro = 100.0 * num.sum(axis=1) / den.sum(axis=1)
    ok = (den > 0).all(axis=1)
    fam = 100.0 * num[ok] / den[ok]
    return fam, fam.mean(axis=1), micro, num, den, int((~ok).sum())


def union_interval(raw, draws, G=N_ROOMS):
    """V2.3: union of the percentile interval and raw +- 1.96 SE sqrt(G/(G-1))."""
    se = float(np.std(draws, ddof=1))
    lo, hi = (float(x) for x in np.percentile(draws, [2.5, 97.5]))
    k = 1.96 * se * math.sqrt(G / (G - 1))
    return min(lo, raw - k), max(hi, raw + k), se, (lo, hi)


def item_se(ctx, A, R, fam):
    d = np.array([100.0 * (A.score[q] - R.score[q]) for q in ctx.by_cat[fam]])
    return float(d.std(ddof=1) / math.sqrt(len(d)))


class Pair:
    """Paired comparison A - R on R1-dev with room-level draws (V2.2-V2.3, V2.7, V3.2)."""

    def __init__(self, ctx, A, R):
        self.ctx, self.A, self.R = ctx, A, R
        self.fam_draws, self.macro_draws, self.micro_draws, num, den, self.dropped = room_boot(A.S, R.S, ctx.N)
        self.retained = len(self.macro_draws)
        self.D = A.agg["official_pct"] - R.agg["official_pct"]          # registry macro difference
        self.D_raw = A.raw_macro - R.raw_macro
        self.D_mu = A.raw_micro - R.raw_micro
        self.L, self.U, self.se, self.pct_ci = union_interval(self.D_raw, self.macro_draws)
        self.Lmu, self.Umu, self.se_mu, self.pct_ci_mu = union_interval(self.D_mu, self.micro_draws)
        self.fam = {}
        for f in FAMILIES:
            j = ctx.fidx[f]
            self.fam[f] = dict(diff=A.agg["per_category"][f]["score_pct"] - R.agg["per_category"][f]["score_pct"],
                               rawd=A.raw_cat[f] - R.raw_cat[f], se=float(np.std(self.fam_draws[:, j], ddof=1)),
                               se_item=item_se(ctx, A, R, f))
        self.se_item_macro = math.sqrt(sum(v["se_item"] ** 2 for v in self.fam.values())) / len(FAMILIES)
        dall = np.array([100.0 * (A.score[q] - R.score[q]) for q in ctx.qids])
        self.se_item_micro = float(dall.std(ddof=1) / math.sqrt(len(dall)))
        self.hw = (self.U - self.L) / 2.0
        # V2.7: the same comparison without room size (8 families, registry rounding; micro over their items), on the same draws
        k8 = [f for f in FAMILIES if f != ROOM]
        j8 = [ctx.fidx[f] for f in k8]
        self.D8 = round(math.fsum(A.agg["per_category"][f]["score_pct"] for f in k8) / 8, 4) - \
            round(math.fsum(R.agg["per_category"][f]["score_pct"] for f in k8) / 8, 4)   # the registry's own fsum
        self.D8_raw = sum(self.fam[f]["rawd"] for f in k8) / 8
        self.L8, self.U8, self.se8, _ = union_interval(self.D8_raw, self.fam_draws[:, j8].mean(axis=1))
        n8 = sum(FAMILY_N[f] for f in k8)
        self.D8_mu = 100.0 * sum(self.fam[f]["rawd"] / 100.0 * FAMILY_N[f] for f in k8) / n8
        d8 = den[:, j8].sum(axis=1)
        self.L8mu, self.U8mu, _, _ = union_interval(self.D8_mu, 100.0 * num[d8 > 0][:, j8].sum(axis=1) / d8[d8 > 0])
        vm = float(np.var(self.macro_draws, ddof=1))
        vr = float(np.var(self.fam_draws[:, ctx.fidx[ROOM]], ddof=1)) / len(FAMILIES) ** 2
        self.room_own_share = vr / vm if vm > 0 else float("nan")   # its own term only, covariance excluded
        # V2.6 diagnostic: leave-one-room-out influence on the macro difference (each room dropped in turn)
        dS, Nn = A.S - R.S, ctx.N
        tot_d, tot_n = dS.sum(axis=0), Nn.sum(axis=0)
        infl = []
        for r_ in range(Nn.shape[0]):
            nn = tot_n - Nn[r_]
            if (nn > 0).all():
                infl.append((abs(float(np.mean(100.0 * (tot_d - dS[r_]) / nn)) - self.D_raw), ctx.rooms[r_]))
        self.loo_max = max(infl) if infl else (float("nan"), None)
        self._item_ci = None

    def item_ci(self):
        """V2.5: the comparison rule's own interval (COMPARISON_RULE.md section 4): 10,000 draws of the questions with
        replacement, seed 0, both arms' registry-style macro (unrounded family means) recomputed per draw; 95% percentile.
        Returns ((lo, hi) over nine families, (lo, hi) over the eight without room size), from the same draws."""
        if self._item_ci is None:
            ctx, n = self.ctx, len(self.ctx.qids)
            fam_of = np.array([ctx.fidx[ctx.man[q]["category"]] for q in ctx.qids])
            d = np.array([100.0 * (self.A.score[q] - self.R.score[q]) for q in ctx.qids])
            rng = np.random.default_rng(ITEM_BOOT_SEED)
            out, out8 = [], []
            keep8 = [j for j, f in enumerate(FAMILIES) if f != ROOM]
            F = len(FAMILIES)
            for _ in range(BOOT_B // 500):
                idx = rng.integers(0, n, size=(500, n))
                flat = (np.repeat(np.arange(500), n) * F + fam_of[idx].ravel())
                sums = np.bincount(flat, weights=d[idx].ravel(), minlength=500 * F).reshape(500, F)
                cnts = np.bincount(flat, minlength=500 * F).reshape(500, F)
                with np.errstate(invalid="ignore", divide="ignore"):
                    out.append(np.nanmean(sums / cnts, axis=1))
                    out8.append(np.nanmean((sums / cnts)[:, keep8], axis=1))
            draws = np.concatenate(out)
            draws8 = np.concatenate(out8)
            self._item_ci = (tuple(float(x) for x in np.percentile(draws, [2.5, 97.5])),
                             tuple(float(x) for x in np.percentile(draws8, [2.5, 97.5])))
        return self._item_ci


def campaign_paired(sa, sb, ci, k, B=BOOT_B, seed=ITEM_BOOT_SEED):
    """V2.5: an exact replica of stage/b1prime/readout_b1p_r0dev.py paired(): macro(a) - macro(b) with per-arm bincount sums
    over the categories present, the seed-0 item bootstrap, and its strict unrounded LOSS test. sa, sb: per-item scores in
    sorted-qid order; ci: category index per item (sorted category names). Returns (diff, lo, hi, is LOSS)."""
    def mac(idx):
        c = ci[idx]
        cnt = np.bincount(c, minlength=k)
        ok = cnt > 0
        ma = (np.bincount(c, weights=sa[idx], minlength=k)[ok] / cnt[ok]).mean()
        mb = (np.bincount(c, weights=sb[idx], minlength=k)[ok] / cnt[ok]).mean()
        return 100.0 * (ma - mb)
    n = len(sa)
    diff = mac(np.arange(n))
    rng = np.random.default_rng(seed)
    draws = np.array([mac(rng.integers(0, n, size=n)) for _ in range(B)])
    lo, hi = np.percentile(draws, [2.5, 97.5])
    return float(diff), float(lo), float(hi), bool(diff < -1.0 and hi < 0)


def campaign_for(ctx, A, R, families):
    """campaign_paired() on the items of the given families, in the campaign's own order (sorted qids, sorted categories)."""
    qs = [q for q in ctx.qids if ctx.man[q]["category"] in families]
    cats = sorted(families)
    ci = np.array([cats.index(ctx.man[q]["category"]) for q in qs])
    return campaign_paired(np.array([A.score[q] for q in qs]), np.array([R.score[q] for q in qs]), ci, len(cats))


def is_loss(D, U):
    """COMPARISON_RULE.md section 5: LOSS = difference below -1.0 with the interval below 0."""
    return round(D, 9) < -TIE_MARGIN_PP and round(U, 9) < 0


def t4v_decide(D, L, Lmu, loss):
    """V2.5: BEATS / MATCHES / TRAILS for one B1' reading and one family set. D: registry macro difference; L, Lmu: the
    room-level lower bounds of macro and micro; loss: a LOSS under the room-level or the comparison rule's own interval."""
    if round(D, 9) > BEAT_MIN_PP and round(L, 9) > 0 and round(Lmu, 9) > 0:
        return "BEATS"
    if loss:
        return "TRAILS"
    if round(L, 9) > -NI_MARGIN_PP and round(Lmu, 9) > -NI_MARGIN_PP:
        return "MATCHES"
    return "TRAILS"


def t4v_wording(res, lows):
    """V2.5: the one-sided words a MATCHES result supports, set by the lowest of its lower bounds (macro and micro, with and
    without room size)."""
    if res != "MATCHES":
        return ""
    if all(round(x, 9) > -TIE_MARGIN_PP for x in lows):
        return ("no more than 1 point below the matched control, the campaign's tie margin (every lower bound > -1.0; "
                "one-sided 97.5%)")
    return "no more than 2 points below the matched control (every lower bound > -2.0; one-sided 97.5%); not 'no cost'"


def choose_b1p(micros, hi_unavailable=None):
    """V2.1: (LL, CR, reason) from B1' R0-dev micro scores; (None, None, reason) while the choice cannot be made."""
    have = {k: v for k, v in micros.items() if v is not None}
    for k, v in have.items():
        if not (isinstance(v, float) and math.isfinite(v) and 0.0 <= v <= 100.0):
            return None, None, f"invalid R0-dev micro for {k}: {v!r}"
    if hi_unavailable:   # V2.1: under the ruling only the two LR 2e-6 readings are ranked
        have = {k: v for k, v in have.items() if k.startswith("lr2e-6")}
    elif len(have) < 4:
        return None, None, f"B1' R0-dev readings present: {sorted(have)}; V2.1 needs all four (or the orchestrator's ruling)"
    if not ({"lr2e-6_primary", "lr2e-6_secondary"} <= set(have)):
        return None, None, "both LR 2e-6 R0-dev readings are required"

    def key(n):  # highest micro; ties go to LR 2e-6, then the primary protocol
        return (round(have[n], 9), n.startswith("lr2e-6"), n.endswith("primary"))
    cr = max(have, key=key)
    ll = max([n for n in have if n.endswith("primary")], key=key)
    return ll, cr, None


def load_verdict(path, kind, cand_sha, v11_sha):
    """A T4(iii)/(iv) verdict counts only if it has the expected kind, names this candidate's and v1.1's bundle shas and has
    no recorded problems (A3.2, unchanged)."""
    if not path:
        return "PENDING", "no verdict file given"
    p = Path(path)
    if not p.is_file():
        return "PENDING", f"{path} missing"
    try:
        d = json.loads(p.read_text())
    except Exception as e:
        return "INVALID", f"unreadable verdict {path}: {type(e).__name__}"
    if not isinstance(d, dict):
        return "INVALID", f"verdict {path} is not a JSON object"
    if d.get("kind") != kind:
        return "INVALID", f"kind {d.get('kind')} != {kind}"
    if d.get("candidate_bundle_sha256") != cand_sha or d.get("v11_bundle_sha256") != v11_sha:
        return "INVALID", (f"verdict is for candidate {str(d.get('candidate_bundle_sha256'))[:12]} / v1.1 "
                           f"{str(d.get('v11_bundle_sha256'))[:12]}, not {str(cand_sha)[:12]} / {str(v11_sha)[:12]}")
    if d.get("verdict") not in ("PASS", "FAIL"):
        return "INVALID", f"verdict {d.get('verdict')}: {d.get('reasons') or d.get('problems')}"
    if d["verdict"] == "PASS" and (d.get("reasons") or d.get("problems")):
        return "INVALID", f"PASS with recorded problems: {d.get('reasons') or d.get('problems')}"
    return d["verdict"], path


def decide_outcome(hs_fail, v3, v4, t4v, pend_qa=()):
    """V5.1. hs_fail: failed T3/T4(i)/T4(ii) checks; v3, v4: T4(iii)/(iv) PASS/FAIL/PENDING/INVALID; t4v: BEATS, MATCHES,
    TRAILS, PENDING or INVALID. Returns (outcome '1S', '1W', '2', '3' or None for PENDING, reason)."""
    gs_fail = [f"T4({x})" for x, v in (("iii", v3), ("iv", v4)) if v == "FAIL"]
    fails = list(hs_fail) + (["T4(v) TRAILS"] if t4v == "TRAILS" else [])
    pend = [f"T4({x})={v}" for x, v in (("iii", v3), ("iv", v4)) if v not in ("PASS", "FAIL")]
    if t4v not in T4V_RANK:
        pend.append(f"T4(v)={t4v}")
    pend += list(pend_qa)
    if gs_fail:
        return "2", f"failed: {gs_fail + fails}"
    if fails:
        return "3", f"failed: {fails}" + (f"; still pending or invalid: {pend} (a geometry or slot FAIL there would make it "
                                          f"outcome 2; the decision not to seal is already final)" if pend else "")
    if pend:
        return None, f"no check fails; {pend}"
    return ("1S" if t4v == "BEATS" else "1W"), f"every check passes; T4(v) {t4v}"


def tag_of(a):
    """Every output path carries its test or non-verdict label (V5.2 rules 6-7)."""
    t = ("CONSTRUCTED TEST (not a gate verdict): " if a.constructed_test else
         "REFERENCE TEST (not a gate verdict): " if a.reference_test else "")
    verified = a.from_verified_shell and freeze_ok()[0]
    why = [x for x in (a.not_a_verdict, None if (verified or t) else
                       "read-out run outside gate_verdict_v3.sh's verified path, or the freeze does not verify") if x]
    return (f"NOT A GATE VERDICT ({'; '.join(why)}): " + t) if why else t


def check_attestation(path, cand_sha, registered_sha=None):
    """V2.0: the launching lane's attestation, bound to the weights sha: both language-model stages on B1' rows."""
    if not path:
        return False, "no attestation given"
    try:
        raw = Path(path).read_bytes()   # one read: the digest and the statements come from the same bytes
        d = json.loads(raw)
    except Exception as e:
        return False, f"unreadable attestation ({type(e).__name__})"
    if not isinstance(d, dict):
        return False, "the attestation is not a JSON object"
    hexes = ("weights_sha256", "qa_rows_sha256_stage2", "qa_rows_sha256_stage3", "design_sha256")
    if any(not (isinstance(d.get(k), str) and re.fullmatch(r"[0-9a-f]{64}", d[k])) for k in hexes) or \
            not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} E[SD]T", str(d.get("training_finished_et", ""))) or \
            not (isinstance(d.get("attested_by"), str) and d["attested_by"].strip()) or \
            not (isinstance(d.get("design_file"), str) and d["design_file"].strip()):
        return False, "the attestation's fields are missing or malformed (64-hex shas, an ET time, the design file, attested_by)"
    if d.get("weights_sha256") != cand_sha:
        return False, f"attestation is for weights {str(d.get('weights_sha256'))[:16]}, not {cand_sha[:16]}"
    rows = (d.get("qa_rows_sha256_stage2"), d.get("qa_rows_sha256_stage3"))
    if rows != (B1P_ROWS_SHA256, B1P_ROWS_SHA256):
        return False, f"QA rows {rows} are not B1' rows {B1P_ROWS_SHA256[:16]} in both stages"
    if registered_sha is not None and hashlib.sha256(raw).hexdigest() != registered_sha:
        return False, "the attestation is not the one registered with the candidate's read (r1dev_attempts.tsv)"
    return True, (f"weights {cand_sha[:16]}...; both stages on B1' rows; design {d['design_file']} ({str(d['design_sha256'])[:12]}); "
                  f"training finished {d['training_finished_et']}; attested by {d['attested_by']}")


def no_qa(a):
    """V5.1 / A3.2: with the QA checks unavailable, a geometry or slot FAIL still decides outcome 2; otherwise PENDING."""
    if a.candidate_sha == NATIVE_SHA and not native_ok(a):   # N3M05_NATIVE_BINDING_RULING; no reference or constructed exception (finding 8)
        raise SystemExit("n3m05_native (3c1d7039) is read only by gate_verdict_v3t.sh: label n3m05_native with --native-ruled")
    if a.candidate_sha in REF_SHA.values() and not (a.reference_test or a.constructed_test):
        raise SystemExit("the candidate sha is a reference arm's; it can be read only with --reference-test (V5.2 rule 6)")
    tag = tag_of(a)
    print(f"# Gate read-out v3, QA checks unavailable ({a.no_qa}): {tag}candidate = {a.candidate_label}\n")
    v3 = load_verdict(a.geom_verdict, GEOM_VERDICT_KIND, a.candidate_sha, REF_SHA["v11"])
    v4 = load_verdict(a.slot_verdict, SLOT_VERDICT_KIND, a.candidate_sha, REF_SHA["v11"])
    print(f"- T3, T4(i), T4(ii), T4(v): UNAVAILABLE ({a.no_qa})")
    print(f"- T4(iii) geometry [V3.4, A1]: {v3[0]} ({v3[1]})")
    print(f"- T4(iv) slot use [V3.5]: {v4[0]} ({v4[1]})")
    print("\n## Outcome -> action [V5.1]\n")
    if "FAIL" in (v3[0], v4[0]):
        name, cond, act = OUTCOMES["2"]
        print(f"OUTCOME: {tag}2 {name}: {cond} (T4(iii)={v3[0]} T4(iv)={v4[0]}; QA checks unavailable)\n"
              f"{'- Action (applies only to a gate verdict; this is not one)' if tag else '- Action'}: {act}")
    else:
        print(f"OUTCOME: {tag}PENDING (QA checks unavailable: {a.no_qa}; T4(iii)={v3[0]} T4(iv)={v4[0]}). Fetch or repair the "
              f"R1-dev predictions and print the verdict again; a completed R1-dev evaluation is never repeated (V5.2).")
    if native_ok(a):   # N3M05_NATIVE_BINDING_RULING: the disclosure on the no-QA path too
        print_n3m05_disclosure()


def kv(items, what, keys=B1P_NAMES):
    """NAME=VALUE arguments; an unknown or repeated name is an error (raised as ValueError, kept local to T4(v))."""
    out = {}
    for s in items or []:
        if "=" not in s:
            raise ValueError(f"{what}: expected NAME=VALUE, got {s!r}")
        k, v = s.split("=", 1)
        if keys is not None and k not in keys:
            raise ValueError(f"{what}: unknown name {k!r} (one of {keys})")
        if k in out:
            raise ValueError(f"{what}: {k} given twice")
        out[k] = v
    return out


def b1p_bound(name, livelog, uri, export_sha, constructed):
    """V1.3: the reading's own job log (the one whose 'DONE: <uri>/merged_receipt.json' line names the prefix its predictions
    came from) must carry exactly one B1P_STAGE_OK line, with the arm's pinned export sha."""
    lr = name.split("_")[0]
    want = export_sha.get(lr)
    if constructed:
        return True, "constructed test: live-log binding not checked"
    if not want or not re.fullmatch(r"[0-9a-f]{64}", want):
        return False, f"no pinned export sha for {lr} (the shell reads it from the EXPORT_OK B1phi line)"
    if not uri:
        return False, f"no result URI for {name} (the shell passes --b1p-uri)"
    if not livelog or not Path(livelog).is_file():
        return False, f"job log for {name} not available"
    text = Path(livelog).read_text(errors="replace").splitlines()
    done_line = f"DONE: {uri.rstrip('/')}/merged_receipt.json"
    done = [l for l in text if re.fullmatch(TS_RE + " " + re.escape(done_line) + r" \(hf_baseline [^ ()]+\)", l)]
    if not done:   # the launcher uploads the tar before it logs DONE: the final log may still be in transit
        return None, f"no '{done_line}' event in the job log yet (PENDING: re-print the verdict later, never re-run the evaluation)"
    if len(done) != 1:
        return False, f"{len(done)} '{done_line}' events in the job log (exactly one needed)"
    lines = [l for l in text if "B1P_STAGE_OK" in l]
    m = re.fullmatch(r"B1P_STAGE_OK \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z elapsed_s=\d+ sha256=([0-9a-f]{64})(?: .*)?", lines[0]) \
        if len(lines) == 1 else None
    if len(lines) != 1 or not m:
        return False, f"{len(lines)} B1P_STAGE_OK lines in the job log, or one in an unexpected format (exactly one needed)"
    if m.group(1) != want:
        return False, f"B1P_STAGE_OK sha {m.group(1)} != pinned {want[:12]} for {lr}"
    return True, f"one job log: B1P_STAGE_OK sha256={want[:12]}... and {done_line}"


def candidate_bound(livelog, uri, cand_sha):
    """V1.2: the candidate's own job log (under its registered live-log prefix) names its result prefix in one DONE line and
    verified its full weights sha."""
    if not uri or not livelog or not Path(livelog).is_file():
        return False, "the candidate's job log or result prefix is not available"
    text = Path(livelog).read_text(errors="replace").splitlines()
    done_line = f"DONE: {uri.rstrip('/')}/merged_receipt.json (bundle {cand_sha})"   # the launcher's DONE line names the bundle
    done = [l for l in text if re.fullmatch(TS_RE + " " + re.escape(done_line), l)]
    ver = [l for l in text if re.fullmatch(TS_RE + " Bundle SHA-256 verified: " + cand_sha, l)]
    if len(done) != 1 or len(ver) != 1:
        return False, f"{len(done)} DONE lines for {uri} and {len(ver)} 'Bundle SHA-256 verified' lines for this sha (one each needed)"
    return True, f"one job log: DONE for {uri} and Bundle SHA-256 verified {cand_sha[:16]}..."


REQUIRED_FILES = ("gate_readout_v3.py", "gate_verdict_v3.sh", "select_inputs_v3.py", "geom_compare_v3.py", "slot_compare_v3.py")


def freeze_ok():
    """V5.2 rule 7, re-checked by the read-out itself: GATE_V3.md matches its GATE_FIXED line, names the manifest's sha256 in
    its one designated field, and the manifest lists the verdict files once each with hashes that verify."""
    st = WS / "logs/gate_v3/status.txt"
    fixed = [l for l in st.read_text().splitlines() if re.fullmatch(r"\S+ \S+ E[SD]T GATE_FIXED [0-9a-f]{64}", l)] if st.is_file() else []
    if not fixed:
        return False, "no GATE_FIXED line"
    gd = WS / "stage/gate_v3/GATE_V3.md"
    if sha256(gd) != fixed[-1].split()[-1]:
        return False, "GATE_V3.md differs from its GATE_FIXED hash"
    named = re.findall(r"Frozen tool manifest: `FROZEN_MANIFEST\.sha256` sha256 `([0-9a-f]{64})`", gd.read_text())
    mf = WS / "stage/gate_v3/FROZEN_MANIFEST.sha256"
    if len(named) != 1 or not mf.is_file() or sha256(mf) != named[0]:
        return False, "FROZEN_MANIFEST.sha256 is not the one GATE_V3.md names"
    rows = {}
    for l in mf.read_text().splitlines():
        m = re.fullmatch(r"([0-9a-f]{64})  (\S+)", l)
        if not m or m.group(2) in rows:
            return False, "a malformed or duplicated manifest line"
        rows[m.group(2)] = m.group(1)
    if any(f not in rows for f in REQUIRED_FILES):
        return False, "the manifest omits a verdict file"
    if any(sha256(WS / "stage/gate_v3" / f) != h for f, h in rows.items()):
        return False, "a tool file differs from the manifest"
    ok_n, why_n = native_freeze_ok()   # N3M05_NATIVE_BINDING_RULING (5)
    if not ok_n:
        return False, why_n
    return True, "frozen"


V3T_DIR = WS / "stage/n3m05_gate/gate_v3t"
V3T_REQUIRED = ("gate_verdict_v3t.sh", "gate_readout_v3t.py")


def print_n3m05_disclosure():
    """N3M05_NATIVE_BINDING_RULING; N3M05_NATIVE_CLAIM_RULING; MERGE_CLAIM_RULING; SLOT_REUSE_RULING: beside every outcome."""
    print("- Third candidate (N3M05_NATIVE_BINDING_RULING; USER_THIRD_LOOK_RULING): this candidate is the third one read on "
          "R1-dev in this campaign, read after two verdicts were known: v12b_native (outcome 3, do not seal, 2026-12-03 01:36 "
          "EST; logs/v12b_native/verdict_v3n_v12b_native/20261203T063657Z/verdict.md) and s3nn_native = N3, one of this "
          "checkpoint's two parents (outcome 3, 2026-12-03 15:31 EST; logs/n3_gate/verdict_v3s_s3nn_native/20261203T203112Z/"
          "verdict.md). Both failed the direction-medium floor against v1.1 and the matched-control comparison; this "
          "checkpoint was built after both verdicts (N3M05_DEV_RULING, 2026-12-03 17:13 EST) to repair the family R1-dev "
          "showed failing; a third read needs the user's decision line (USER_THIRD_LOOK_RULING; the verdict shell stops "
          "without it). Every threshold of GATE_V3.md is unchanged. Treated as three separate valid tests, a candidate that "
          "truly ties the control would show BEATS on at least one with nominal probability at most about 0.075; that "
          "bound does not apply to a candidate designed after seeing which family failed on the holdout, as this one was.")
    print(f"- Merged recipe (MERGE_CLAIM_RULING): half of this checkpoint's language model is the matched control's own "
          f"weights: language model = 0.5 x Spatial-V2 N3 (sha256 {MERGE_PARENT_N3}) + 0.5 x the matched control B1' LR "
          f"2e-6 (sha256 {MERGE_PARENT_B1P}); every other tensor is N3's (merge tool sha256 {MERGE_TOOL_SHA}, job "
          f"{MERGE_JOB}). A comparison against that control is therefore a comparison with one of its own two parents, not "
          f"between independent models, and part of any closeness to the control is built in. Every outcome is attributed "
          f"to the merged recipe, never to the geometry stages; 'the geometry stages, as trained, improve question "
          f"answering' is not available to this candidate.")
    print("- Selected on development data: interpolation strength 0.5 was named before any merge existed (N3M05_DEV_RULING); "
          "strengths 0.25 (n3m025) and 0.75 (n3m075) were read on the same development data as dose points before any "
          "decision on a holdout reading (DOSE in logs/n3m05_read/status.txt; DOSE_RULE and DOSE_SUMMARY in "
          "logs/merge_dose/status.txt), so the strength read here was kept after all three strengths' development "
          "numbers were known.")
    print("- Development rule fixed beforehand (N3M05_DEV_RULING): INCONCLUSIVE (N3M05_RULE, logs/n3m05_read/status.txt). "
          "Every clause passed except one R0-dev habit band: answers of 1 on counting, 15.32% against a ceiling of 15.00%; "
          "the matched control itself reads 15.58% on that band (CONTEXT_HABITS, logs/merge_dose/status.txt).")
    print(f"- Inference configuration: read through the bundle reader with the backbone's native input layout, N3's own "
          f"layout (evaluator build {NATIVE_CODE_SHA[:16]}..., {NATIVE_SWITCHES}); the bundle's declared vis_layout is "
          f"not read by that build, the switches carry the layout")
    print("- Two readers: the difference against the control is measured between two readers (this bundle reader; the "
          "control's HF native reader), whose residual on the control's own weights was +0.19 [-0.17, +0.57] macro on "
          "R0-dev (F5 r1)")
    print("- Slot use (SLOT_REUSE_RULING): the development rule used the gate's 1,000-item slot subset as a pass filter "
          "(N3M05_SLOT, drop +2.28 pp), so the official slot attempt is not independent of this candidate's selection")
    print("- Room size on R0-dev: room size contributed about +0.85 of the +2.52 macro difference against the control "
          "(+7.65 on its 98 items); the gate counts the less favourable of its results with and without room size (V2.7)")


def native_ok(a):
    """N3M05_NATIVE_BINDING_RULING (1): the one exception to V5.2 rule 6, set only by gate_verdict_v3t.sh."""
    return bool(getattr(a, "native_ruled", False)) and a.candidate_sha == NATIVE_SHA and a.candidate_label == NATIVE_LABEL


def _et_epoch(line):
    """'YYYY-MM-DD HH:MM:SS EST|EDT ...' -> UTC epoch seconds, or None."""
    import calendar, time
    off = {"EST": 5, "EDT": 4}.get(line[20:23])
    try:
        return calendar.timegm(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S")) + 3600 * off if off else None
    except ValueError:
        return None


def native_freeze_ok():
    """USER_THIRD_LOOK_RULING; N3M05_NATIVE_BINDING_RULING (5): exactly one user decision line naming this sha, then exactly
    one binding ruling line, later than it, naming that line's sha256 and FROZEN_MANIFEST_V3T.sha256, whose files verify."""
    rl = WS / "logs/gate_v3/rulings.txt"
    txt = rl.read_text().splitlines() if rl.is_file() else []
    ul = [l for l in txt if re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} E[SD]T USER_THIRD_LOOK_RULING ", l)
          and l.endswith(f"authorises one third R1-dev reading, of n3m05 weights sha256 {NATIVE_SHA}, under GATE_V3.md unchanged")]
    ul_all = [l for l in txt if re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} E[SD]T USER_THIRD_LOOK_RULING ", l) and NATIVE_SHA in l]
    if len(ul) != 1 or len(ul_all) != 1:   # pass-2 finding 2: a later refusal or a second record contradicts
        return False, (f"{len(ul)} USER_THIRD_LOOK_RULING lines naming {NATIVE_SHA[:16]} in logs/gate_v3/rulings.txt "
                       "(exactly one, the user's decision, is needed)")
    lines = [l for l in txt if re.match(r"\S+ \S+ E[SD]T N3M05_NATIVE_BINDING_RULING ", l)]
    if len(lines) != 1:
        return False, f"{len(lines)} N3M05_NATIVE_BINDING_RULING lines in logs/gate_v3/rulings.txt (exactly one needed)"
    if f"user decision line sha256 {hashlib.sha256(ul[0].encode()).hexdigest()})" not in lines[0]:
        return False, "the N3M05_NATIVE_BINDING_RULING line does not name the USER_THIRD_LOOK_RULING line's sha256"
    if _et_epoch(ul[0]) is None or _et_epoch(lines[0]) is None or not _et_epoch(ul[0]) < _et_epoch(lines[0]):
        return False, "the USER_THIRD_LOOK_RULING line does not predate the N3M05_NATIVE_BINDING_RULING line"
    named = re.findall(r"manifest sha256 ([0-9a-f]{64})", lines[0])
    mf = V3T_DIR / "FROZEN_MANIFEST_V3T.sha256"
    if len(named) != 1 or not mf.is_file() or sha256(mf) != named[0]:
        return False, "FROZEN_MANIFEST_V3T.sha256 is not the one the ruling names"
    rows = {}
    for l in mf.read_text().splitlines():
        m = re.fullmatch(r"([0-9a-f]{64})  (\S+)", l)
        if not m or m.group(2) in rows:
            return False, "a malformed or duplicated v3t manifest line"
        rows[m.group(2)] = m.group(1)
    if any(f not in rows for f in V3T_REQUIRED):
        return False, "the v3t manifest omits a verdict file"
    if any(sha256(V3T_DIR / f) != h for f, h in rows.items()):
        return False, "a v3t tool file differs from its manifest"
    # cross-check finding 1: the read-out, run directly, also needs the claim ruling, the confirmation and the registration
    cl = [l for l in txt if re.match(r"\S+ \S+ E[SD]T N3M05_NATIVE_CLAIM_RULING ", l)]
    stf = WS / "logs/n3m05_gate/status.txt"
    cf = [l for l in (stf.read_text().splitlines() if stf.is_file() else [])
          if re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} E[SD]T CANDIDATE_CONFIRMED n3m05_native( |$)", l)]
    atf = WS / "logs/gate_v3/r1dev_attempts.tsv"
    reg = [r.split("\t") for r in (atf.read_text().splitlines() if atf.is_file() else []) if r.startswith(f"candidate:{NATIVE_SHA[:16]}\t1\t")]
    tb = _et_epoch(lines[0])
    if len(cl) != 1 or not cf or not reg or len(reg[0]) < 7:
        return False, "no single claim ruling, confirmation and attempt-1 registration of this candidate yet"
    tc, tr = _et_epoch(cf[0]), _et_epoch(reg[0][6])
    if None in (tb, tc, tr, _et_epoch(cl[0])) or not (_et_epoch(cl[0]) < tr and tb < tc < tr):
        return False, "the binding ruling, claim ruling, confirmation and registration are not in order"
    return True, "frozen"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate")
    ap.add_argument("--candidate-receipt")
    ap.add_argument("--candidate-sha", required=True)
    ap.add_argument("--candidate-label", default="candidate")
    ap.add_argument("--candidate-attestation", default=None,
                    help="JSON: weights_sha256, qa_rows_sha256_stage2, qa_rows_sha256_stage3, design_file, design_sha256, "
                         "training_finished_et, attested_by (V2.0)")
    ap.add_argument("--v11")
    ap.add_argument("--v11-receipt")
    ap.add_argument("--b0")
    ap.add_argument("--b0-receipt")
    ap.add_argument("--v12b")
    ap.add_argument("--v12b-receipt")
    ap.add_argument("--b1p", action="append", default=[], metavar="NAME=merged_preds.jsonl")
    ap.add_argument("--b1p-receipt", action="append", default=[], metavar="NAME=merged_receipt.json")
    ap.add_argument("--b1p-livelog", action="append", default=[], metavar="NAME=the reading's job log")
    ap.add_argument("--b1p-uri", action="append", default=[], metavar="NAME=gs result prefix")
    ap.add_argument("--b1p-export-sha", action="append", default=[], metavar="lr1e-5=SHA")
    ap.add_argument("--b1p-r0dev-micro", action="append", default=[], metavar="NAME=micro")
    ap.add_argument("--b1p-hi-unavailable", default=None, metavar="RULING")
    ap.add_argument("--geom-verdict")
    ap.add_argument("--slot-verdict")
    ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    ap.add_argument("--scorer", default=str(DEFAULT_SCORER))
    ap.add_argument("--reference-test", action="store_true")
    ap.add_argument("--constructed-test", action="store_true")
    ap.add_argument("--from-verified-shell", action="store_true",
                    help="set only by gate_verdict_v3.sh after its freeze, ledger and binding checks pass (V5.2 rule 7)")
    ap.add_argument("--not-a-verdict", default=None, metavar="REASON")
    ap.add_argument("--candidate-source", default="bundle", choices=("bundle", "hf_baseline"))
    ap.add_argument("--candidate-protocol", default="primary", choices=("primary", "secondary"),
                    help="only for --reference-test with an hf_baseline candidate")
    ap.add_argument("--no-qa", default=None, metavar="REASON")
    for x in ("candidate", "v11", "b0", "v12b"):
        ap.add_argument(f"--{x}-tar", default=None, metavar="gs://.../eval7_receipts_*.tar",
                        help="read the receipts tar into memory (V7); replaces --X and --X-receipt")
    ap.add_argument("--b1p-tar", action="append", default=[], metavar="NAME=gs://.../eval7_receipts_*.tar")
    ap.add_argument("--b1p-transport", action="append", default=[], metavar="NAME=reason",
                    help="the shell could not list or download this reading's job logs: PENDING, never INVALID")
    ap.add_argument("--candidate-uri", default=None, help="the candidate's registered result prefix (V5.2 rule 1)")
    ap.add_argument("--candidate-livelog", default=None, help="the candidate's own job log from its registered live-log prefix")
    ap.add_argument("--attestation-registered-sha", default=None, help="the attestation sha256 registered with the read")
    ap.add_argument("--native-shards", type=int, default=None,
                    help="set only by gate_verdict_v3t.sh: the shard count the counted attempt's registration note records")
    ap.add_argument("--native-ruled", action="store_true",
                    help="set only by gate_verdict_v3t.sh: read label n3m05_native / sha 3c1d7039 under N3M05_NATIVE_BINDING_RULING")
    a = ap.parse_args()
    global NATIVE_SHARDS_WANT
    NATIVE_SHARDS_WANT = a.native_shards   # N3M05_NATIVE_BINDING_RULING (4)
    if a.candidate_label == NATIVE_LABEL and a.candidate_sha != NATIVE_SHA and a.candidate_sha not in REF_SHA.values():   # finding 5 (reference shas: V5.2 rule 6 refuses them below)
        raise SystemExit("label n3m05_native is read only with weights sha 3c1d7039... (N3M05_NATIVE_BINDING_RULING (1))")
    if a.no_qa is not None:
        return no_qa(a)
    if a.candidate_sha == NATIVE_SHA and not native_ok(a):   # N3M05_NATIVE_BINDING_RULING; no reference or constructed exception (finding 8)
        raise SystemExit("n3m05_native (3c1d7039) is read only by gate_verdict_v3t.sh: label n3m05_native with --native-ruled")
    if a.candidate_sha in REF_SHA.values() and not (a.reference_test or a.constructed_test):
        raise SystemExit("the candidate sha is a reference arm's (v1.1, B0, v1.2b or B1'); it can be read only with "
                         "--reference-test, which never produces a gate verdict (V5.2 rule 6)")
    prov = {}
    if a.candidate_tar:   # any failure here stops the read-out; the verdict shell then decides without QA (outcome 2 or PENDING)
        try:
            a.candidate, a.candidate_receipt, th, ph, rcb = load_tar(a.candidate_tar, "tar:candidate",
                                                                    NATIVE_BKW if native_ok(a) else None)
        except ValueError as e:   # N3M05_NATIVE_BINDING_RULING (4): not the ruled configuration -> exit 3, never a verdict
            if native_ok(a) and "not the ruled native-layout configuration" in str(e):
                print(f"NATIVE_CONFIGURATION_MISMATCH: {e}")
                sys.exit(3)
            raise
        prov["candidate"] = f"{a.candidate_tar} tar sha256 {th} predictions sha256 {ph}"
        if native_ok(a):   # N3M05_NATIVE_BINDING_RULING (4); a reprint compares this line too (V5.2 rule 4)
            prov["candidate configuration"] = (f"every shard receipt records builder_kwargs {json.dumps(NATIVE_BKW, sort_keys=True)}; "
                                               f"code build {NATIVE_CODE_SHA[:16]}... bound by the verdict shell")
        if not a.constructed_test or a.candidate_uri:   # the verdict shell always passes the registered prefix
            pre = (a.candidate_uri or "").rstrip("/")
            if not pre or not a.candidate_tar.startswith(pre + "/") or fetch_bytes(pre + "/merged_receipt.json") != rcb:
                raise SystemExit("the candidate's tar receipt is not the standalone receipt under its registered prefix (V1.2)")
            ok_c, why_c = candidate_bound(a.candidate_livelog, pre, a.candidate_sha)
            if not ok_c:
                raise SystemExit(f"the candidate's reading is not bound to its job: {why_c} (V1.2)")
            prov["candidate"] += f"; {why_c}"
    if not a.candidate:
        raise SystemExit("--candidate (or --candidate-tar) is required unless --no-qa is given")
    if native_ok(a) and not a.candidate_tar:
        raise SystemExit("the native-layout candidate is read only from its receipts tar (N3M05_NATIVE_BINDING_RULING (4))")
    if a.candidate_source != "bundle" and not (a.reference_test or a.constructed_test):
        raise SystemExit("--candidate-source other than bundle is allowed only with --reference-test")
    cons = a.constructed_test
    tag = tag_of(a)
    msha, ssha = sha256(Path(a.manifest)), sha256(Path(a.scorer))
    if msha != MANIFEST_SHA256 or ssha != SCORER_SHA256:  # checked before the scorer is imported
        raise SystemExit(f"manifest {msha[:16]} or scorer {ssha[:16]} differs from V1.1; refusing to read")
    E = load_scorer(Path(a.scorer))
    man = load_manifest(Path(a.manifest))
    ctx = Ctx(man, E)
    print(f"# Gate read-out v3 (stage/gate_v3/GATE_V3.md): {tag}candidate = {a.candidate_label}\n")
    print(f"- scorer: {a.scorer} sha256 {ssha[:16]}... OK")
    print(f"- manifest: {a.manifest} sha256 {msha[:16]}... OK; items {len(man)}, rooms {len(ctx.rooms)}")
    got, bad = composition_check(ctx)
    print(f"- composition constants vs manifest: {'all match V4.1' if not bad else 'MISMATCH ' + json.dumps(bad)}")
    if bad:
        raise SystemExit("composition does not match V4.1; refusing to read")

    def want(k):
        return None if cons else REF_SHA[k]
    arms = {"candidate": Arm("candidate", a.candidate_label, a.candidate, ctx, a.candidate_sha, (a.candidate_source,),
                             a.candidate_receipt, a.candidate_protocol, cons)}
    ref_missing = {}
    for key in ("v11", "b0", "v12b"):
        uri = getattr(a, f"{key}_tar")
        if not uri:
            continue
        try:
            pk, rk, th, ph, _ = load_tar(uri, f"tar:{key}", forbid_native=(key == "v12b"))
            setattr(a, key, pk)
            setattr(a, f"{key}_receipt", rk)
            prov[key] = f"{uri} tar sha256 {th} predictions sha256 {ph}"
        except Exception as e:  # transport or format failure: this reference stays missing; its checks stay PENDING
            prov[key] = f"{uri}: {type(e).__name__}: {e}"
    for key, name, path, rc, src, proto in (("v11", "v1.1", a.v11, a.v11_receipt, ("bundle",), None),
                                            ("b0", "B0", a.b0, a.b0_receipt, ("hf_baseline",), "secondary")):
        if not path:
            ref_missing[key] = prov.get(key, "not given")
            continue
        try:
            arms[key] = Arm(key, name, path, ctx, want(key), src, rc, proto, cons)
        except (SystemExit, Exception) as e:   # the checks that need this reference stay PENDING; the others are decided
            ref_missing[key] = f"unusable: {e}"
    if a.v12b:  # reference row only (V1.2): an unusable file is a note, never a reason to drop the candidate's checks
        try:
            arms["v12b"] = Arm("v12b", "v1.2b (reference row)", a.v12b, ctx, want("v12b"), ("bundle",), a.v12b_receipt, None, cons)
        except (SystemExit, Exception) as e:
            print(f"- note: v1.2b's predictions could not be used ({e}); its reference row is omitted")
    # ---- B1' inputs (V1.3, V2.1); every error here stays local to T4(v) ----
    b1p_err, notes = None, []
    b1p_paths, b1p_rcpt, b1p_logs, b1p_uris, cli_export, micros = {}, {}, {}, {}, {}, {n: None for n in B1P_NAMES}
    b1p_tars, b1p_tar_err, b1p_transport = {}, {}, {}
    try:
        b1p_paths, b1p_rcpt = kv(a.b1p, "--b1p"), kv(a.b1p_receipt, "--b1p-receipt")
        b1p_logs, b1p_uris = kv(a.b1p_livelog, "--b1p-livelog"), kv(a.b1p_uri, "--b1p-uri")
        b1p_tars = kv(a.b1p_tar, "--b1p-tar")
        b1p_transport = kv(a.b1p_transport, "--b1p-transport")
        cli_export = kv(a.b1p_export_sha, "--b1p-export-sha", keys=("lr2e-6", "lr1e-5"))
        for n, v in kv(a.b1p_r0dev_micro, "--b1p-r0dev-micro").items():
            micros[n] = float(v)
    except (ValueError, TypeError) as e:
        b1p_err = f"B1' inputs invalid: {e}"
    if cli_export.get("lr2e-6") not in (None, B1P_EXPORT_SHA["lr2e-6"]):
        notes.append("a different LR 2e-6 export sha was given and ignored: the pin stands (V1.3)")
    if a.b1p_hi_unavailable and any(micros[n] is not None for n in B1P_NAMES if n.startswith("lr1e-5")):
        notes.append("LR 1e-5 R0-dev scores are present but the ruling excludes them from the choice (V2.1)")
    export_sha = {**cli_export, **B1P_EXPORT_SHA}
    if b1p_err:
        ll, cr, why_choice = None, None, b1p_err
    else:
        ll, cr, why_choice = choose_b1p(micros, a.b1p_hi_unavailable)
    choice_state = "INVALID" if (b1p_err or (why_choice or "").startswith(("invalid", "both"))) else "PENDING"
    need = [] if ll is None else sorted({ll, cr}, key=B1P_NAMES.index)
    for n in need:   # V1.3, V2.1: B1' R1-dev data are opened only after the choice, and only for the required readings
        if n in b1p_transport:
            b1p_tar_err[n] = ("PENDING", b1p_transport[n])
            continue
        uri = b1p_tars.get(n)
        if not uri:
            continue
        try:
            pk, rk, th, ph, rcb = load_tar(uri, f"tar:b1p_{n}")
            pre = b1p_uris.get(n, "").rstrip("/")
            if not pre or not uri.startswith(pre + "/") or fetch_bytes(pre + "/merged_receipt.json") != rcb:
                raise ValueError(f"the tar's receipt is not the standalone receipt under its result prefix {pre or '(none)'}")
            b1p_paths[n], b1p_rcpt[n] = pk, rk
            prov[f"b1p_{n}"] = f"{uri} tar sha256 {th} predictions sha256 {ph}"
        except OSError as e:
            b1p_tar_err[n] = ("PENDING", f"transport: {e}")
        except Exception as e:
            b1p_tar_err[n] = ("INVALID", f"{type(e).__name__}: {e}")
    b1p_state = {}
    for n in B1P_NAMES:
        if n in b1p_tar_err:
            b1p_state[n] = b1p_tar_err[n]
            continue
        if n not in need:
            continue   # V2.1: not required (or the choice is not made): never opened
        if n not in b1p_paths:
            if n in need:
                b1p_state[n] = ("PENDING", "R1-dev reading not given")
            continue
        try:
            ok, why = b1p_bound(n, b1p_logs.get(n), b1p_uris.get(n), export_sha, False)
            arm = Arm(f"b1p_{n}", f"B1' {n}", b1p_paths[n], ctx, want("b1p"), ("hf_baseline",), b1p_rcpt.get(n),
                      n.split("_")[1], cons)
            lr = n.split("_")[0]
            if arm.receipt.get("hf_model_id") != f"B1prime/b1prime_v1_{lr}":
                raise SystemExit(f"b1p_{n}: receipt hf_model_id {arm.receipt.get('hf_model_id')} != B1prime/b1prime_v1_{lr} (V1.3)")
        except (SystemExit, Exception) as e:
            b1p_state[n] = ("INVALID", f"{e}")
            continue
        if ok is None:
            b1p_state[n] = ("PENDING", why)
            continue
        if not ok:
            b1p_state[n] = ("INVALID", why)
            continue
        arms[f"b1p_{n}"] = arm
        b1p_state[n] = ("OK", why)
    if not cons and not a.attestation_registered_sha:
        att_ok, att_why = False, "no attestation digest registered with the candidate's read (V5.2 rule 1)"
    else:
        att_ok, att_why = check_attestation(a.candidate_attestation, a.candidate_sha, a.attestation_registered_sha)
    att_digest = sha256(Path(a.candidate_attestation)) if a.candidate_attestation and Path(a.candidate_attestation).is_file() else "missing"
    prov["attestation"] = f"sha256 {att_digest}; {'OK' if att_ok else 'NOT ESTABLISHED'}"   # V5.2 rule 4: a reprint compares this too
    for n in need:
        st_, why_ = b1p_state.get(n, ("PENDING", "R1-dev reading not given"))
        prov[f"b1p_{n} binding"] = f"{st_}: {why_[:200]}"

    print("\n## Inputs\n")
    for k, v in prov.items():
        print(f"- provenance {k}: {v}")
    for k, arm in arms.items():
        unp = sum(1 for q in man if arm.parsed[q] is None)
        print(f"- {k} ({arm.name}): identity {str(arm.identity)[:16]}... | source {arm.source} | n={len(arm.rows)} | "
              f"re-score mismatches: {arm.rescore_mismatch} | unparsed {unp} | macro {arm.agg['official_pct']:.4f} "
              f"micro {arm.agg['micro_pct']:.4f}")
    for k, why in ref_missing.items():
        print(f"- {k}: MISSING ({why}); the checks that need it are PENDING")
    print(f"- B1' R0-dev micro scores (V2.1): {micros}; "
          + (f"B1'-LL = {ll}, B1'-CR = {cr}" + (" (the same reading)" if ll == cr else " (cross-protocol: both compared)")
             if ll else f"choice {choice_state}: {why_choice}")
          + (f"; orchestrator ruling: {a.b1p_hi_unavailable}" if a.b1p_hi_unavailable else ""))
    for x in notes:
        print(f"- note: {x}")
    print(f"- matched-control attestation (V2.0): {'OK' if att_ok else 'NOT ESTABLISHED'} ({att_why})")
    for n, (st, why) in b1p_state.items():
        print(f"- B1' {n}: {st} ({why}){' [required by V2.1]' if n in need else ' [not required]'}")

    # ---- T3 ----
    T3 = {k: t3(arm, ctx) for k, arm in arms.items()}
    print("\n## T3 habit checks (V4; gold-centred bands; a failure blocks the seal)\n")
    cols = list(arms)
    print("| check | statistic | band | " + " | ".join(cols) + " |")
    print("|---|---|---|" + "---|" * len(cols))
    for i, c in enumerate(T3["candidate"]):
        band = "exempt" if c["band"] is None else f"{c['band'][0]:.2f}-{c['band'][1]:.2f}"
        cells = [f"{fmt(T3[k][i]['value'])} {T3[k][i]['verdict']}" + (f" ({T3[k][i]['direction']})" if T3[k][i]["verdict"] == "FAIL"
                                                                       else "") for k in cols]
        print(f"| {c['check']} | {c['label']} | {band} | " + " | ".join(cells) + " |")
    for k in cols:
        print(f"\nInputs per check ({k}):")
        for c in T3[k]:
            print(f"- {c['check']} {c['label']} [{c['line']}]: {fmt(c['value'])} -> {c['verdict']}; {c['inputs']}")
    t3_fail = [c for c in T3["candidate"] if c["verdict"] == "FAIL"]
    print(f"\nT3 (candidate): {'PASS' if not t3_fail else 'FAIL on ' + ', '.join(c['id'] + ' ' + c['direction'] for c in t3_fail)}")
    for k in cols[1:]:
        f = [c["id"] + " " + c["direction"] for c in T3[k] if c["verdict"] == "FAIL"]
        print(f"T3 ({k}, reference reading): {'PASS' if not f else 'FAIL on ' + ', '.join(f)}")
    if t3_fail and ll and f"b1p_{ll}" in T3:  # V4.3 diagnostic only
        P = {c["id"]: c for c in T3[f"b1p_{ll}"]}
        shared = [c["id"] + " " + c["direction"] for c in t3_fail if P[c["id"]]["verdict"] == "FAIL"
                  and P[c["id"]]["direction"] == c["direction"]]
        print(f"- Diagnostic only (V4.3): failed T3 statistics that B1'-LL ({ll}) also fails in the same direction: {shared}; "
              f"the FAIL stands")

    # ---- T4 (i), (ii), flag; a missing reference leaves only its own checks PENDING ----
    C = arms["candidate"]
    V, B = arms.get("v11"), arms.get("b0")
    pv = Pair(ctx, C, V) if V else None
    pb = Pair(ctx, C, B) if B else None
    print("\n## T4 (R1-dev parts)\n")
    pend_qa = []
    if pv:
        t4i = round(pv.D, 9) >= GAIN_MIN_PP
        print(f"- T4(i) gain [V3.1; design 362]: registry macro {C.agg['official_pct']:.4f} - v1.1 {V.agg['official_pct']:.4f} = "
              f"{pv.D:+.4f} (need >= +{GAIN_MIN_PP}) -> {'PASS' if t4i else 'FAIL'}; unrounded {pv.D_raw:+.6f}"
              + ("" if (round(pv.D_raw, 9) >= GAIN_MIN_PP) == t4i else " BOUNDARY NOTE: the unrounded gain decides differently")
              + f"; room-level SE {pv.se:.2f}, 95% interval [{pv.L:+.2f}, {pv.U:+.2f}] (reported, not gated); item-level SE "
              f"{pv.se_item_macro:.2f}, interval [{pv.D_raw - 1.96 * pv.se_item_macro:+.2f}, {pv.D_raw + 1.96 * pv.se_item_macro:+.2f}]; "
              f"room draws retained {pv.retained}/{BOOT_B}")
        print(f"  - without room size (8 families, reported): {pv.D8:+.4f} [{pv.L8:+.2f}, {pv.U8:+.2f}]; room size's own term "
              f"(covariance excluded) is {pv.room_own_share:.2f} of the macro's bootstrap variance"
              + ("" if (round(pv.D8, 9) >= GAIN_MIN_PP) == t4i else
                 " ROOM-SIZE NOTE: the 58 room-size items decide T4(i); without them it would "
                 + ("PASS" if round(pv.D8, 9) >= GAIN_MIN_PP else "FAIL")))
    else:
        t4i = None
        pend_qa.append("T4(i)=PENDING (v1.1 reading missing)")
        print("- T4(i) gain [V3.1]: PENDING (v1.1's R1-dev reading missing)")
    print(f"- T4(ii) per-family floors [V3.2-V3.3; A2]: a = min(max(m, {QA_SE_MULT:g} x SE), {QA_CAP_PP:g}), m = ceil({NONREG_BASE} x "
          f"sqrt({NONREG_REF_N}/n)), SE = room-level bootstrap SE ({BOOT_B} room resamples, seed {BOOT_SEED}); room size has no B0 floor\n")
    print("| family | n | m | candidate | v1.1 floor: diff (unrounded), SE room (item), a, verdict | B0 floor: diff (unrounded), SE room "
          "(item), a, verdict | verdict |")
    print("|---|---:|---:|---:|---|---|---|")
    t4ii_fail, t4ii_pend, fam_fail = False, False, []
    for f in FAMILIES:
        n = FAMILY_N[f]
        m = margin(n)
        assert m == NONREG_M[f], (f, n, m)
        cells, floors_failed = [], []
        for ref, P, label in (("v11", pv, "v1.1"), ("b0", pb, "B0")):
            gated = not (ref == "b0" and f in UNCOVERED_FAMILIES)
            if P is None:
                cells.append("PENDING (reading missing)" if gated else "reported only (uncovered)")
                t4ii_pend |= gated
                continue
            r = dict(P.fam[f])
            allow = qa_allowance(m, r["se"])
            ok = round(r["diff"] + allow, 9) >= 0
            nts = []
            if (round(r["rawd"] + allow, 9) >= 0) != ok:
                nts.append("unrounded decides differently")
            if (round(r["diff"] + qa_allowance(m, r["se_item"]), 9) >= 0) != ok:
                nts.append("item-level SE decides differently")
            if ok and round(r["diff"] + m, 9) < 0:
                nts.append("below the bare margin; passes on the noise allowance")
            if f == ROOM and gated:
                nts.append("58 items, one per room: a collapse guard (V3.3)")
            verdict = ("reported only (uncovered)" if not gated else ("PASS" if ok else "FAIL")) + (f" ({'; '.join(nts)})" if nts else "")
            cells.append(f"{r['diff']:+.2f} ({r['rawd']:+.4f}), {r['se']:.2f} ({r['se_item']:.2f}), {allow:.2f}, {verdict}")
            if gated and not ok:
                floors_failed.append(label)
        if floors_failed:
            t4ii_fail = True
            fam_fail.append(f"{f} ({' and '.join(floors_failed)} floor{'; 58 items' if f == ROOM else ''})")
        print(f"| {f} | {n} | {m} | {C.agg['per_category'][f]['score_pct']:.2f} | {cells[0]} | {cells[1]} | "
              f"{'FAIL' if floors_failed else ('PENDING' if (pv is None or (pb is None and f not in UNCOVERED_FAMILIES)) else 'PASS')} |")
    t4ii_state = "FAIL" if t4ii_fail else ("PENDING" if t4ii_pend else "PASS")
    print(f"\nT4(ii) v3: {t4ii_state}" + (f" on {', '.join(fam_fail)}" if t4ii_fail else ""))
    if t4ii_state == "PENDING":
        pend_qa.append("T4(ii)=PENDING (a reference reading missing)")
    if pb:
        dm = C.raw_micro - B.raw_micro
        print(f"- Flag [V3.6; design 400]: micro {C.raw_micro:.4f} - B0 {B.raw_micro:.4f} = {dm:+.4f} (macro diff {pb.D:+.4f}) -> "
              f"{'FLAG: expect no QA WIN over B0; the orchestrator decides whether downstream waits' if dm < MICRO_FLAG_PP else 'no flag'}")

    # ---- T4(v) matched control ----
    print("\n## T4(v) matched control [V2]\n")
    results, lows, desc, cap_note = {}, {}, {}, ""
    if not att_ok:
        t4v, t4v_why = "INVALID", f"matched control not established (V2.0): {att_why}"
    elif ll is None:
        t4v, t4v_why = choice_state, why_choice
    else:
        for n in need:
            st, why = b1p_state.get(n, ("PENDING", "not given"))
            if st != "OK":
                results[n] = (st, why)
                continue
            P = Pair(ctx, C, arms[f"b1p_{n}"])
            c9 = campaign_for(ctx, C, arms[f"b1p_{n}"], FAMILIES)                      # the campaign's own label, exactly
            c8 = campaign_for(ctx, C, arms[f"b1p_{n}"], [f for f in FAMILIES if f != ROOM])
            loss9 = (is_loss(P.D, P.U), c9[3])     # the gate's predicate (registry, room interval) and the campaign's literal one
            loss8 = (is_loss(P.D8, P.U8), c8[3])
            res9 = t4v_decide(P.D, P.L, P.Lmu, any(loss9))
            res8 = t4v_decide(P.D8, P.L8, P.L8mu, any(loss8))
            res = min((res9, res8), key=lambda x: T4V_RANK[x])   # V2.7: room size can lower a result, never raise it
            basis8 = T4V_RANK[res8] < T4V_RANK[res9]
            sub = ""
            if res == "TRAILS":   # V2.5: name every failed predicate, for both family sets
                parts = []
                for lf, Dd, Dmu, r_, fs in ((loss9, P.D, P.D_mu, res9, "with room size"), (loss8, P.D8, P.D8_mu, res8, "without room size")):
                    if r_ != "TRAILS":
                        continue
                    if any(lf):
                        parts.append(f"a LOSS by COMPARISON_RULE.md section 5, {fs}: "
                                     + ", ".join(x for x, y in (("room-level interval", lf[0]), ("the campaign's own seed-0 computation", lf[1])) if y))
                    elif round(Dd, 9) < -NI_MARGIN_PP or round(Dmu, 9) < -NI_MARGIN_PP:
                        parts.append(f"trails, {fs}")
                    else:
                        parts.append(f"not shown to be no more than 2 points below, {fs}")
                sub = " (" + "; ".join(parts) + ")"
            bn = []
            if (round(P.D_raw, 9) > BEAT_MIN_PP) != (round(P.D, 9) > BEAT_MIN_PP):
                bn.append("the unrounded difference crosses +1.0 differently (with room size)")
            if (round(P.D8_raw, 9) > BEAT_MIN_PP) != (round(P.D8, 9) > BEAT_MIN_PP):
                bn.append("the unrounded difference crosses +1.0 differently (without room size)")
            for fs, Dr, Dg, U_, c_ in (("with room size", P.D_raw, P.D, P.U, c9), ("without room size", P.D8_raw, P.D8, P.U8, c8)):
                if is_loss(Dr, U_) != is_loss(Dg, U_):
                    bn.append(f"the gate's LOSS predicate decides differently on the unrounded difference ({fs})")
                if (round(c_[0], 9) < -TIE_MARGIN_PP and round(c_[2], 9) < 0) != c_[3]:
                    bn.append(f"the campaign's LOSS sits at a rounding boundary ({fs})")
            rn = "" if res8 == res9 else (f" ROOM-SIZE NOTE: with room size {res9}, without it {res8}; the less favourable counts")
            lows[n] = [P.L, P.Lmu, P.L8, P.L8mu]
            lr, proto = n.split("_")
            desc[n] = (lr, proto, P.D, P.L, P.U)
            results[n] = (res, f"macro D {P.D:+.4f} (unrounded {P.D_raw:+.4f}), 95% room interval [{P.L:+.3f}, {P.U:+.3f}], "
                               f"half-width {P.hw:.3f} (percentile [{P.pct_ci[0]:+.3f}, {P.pct_ci[1]:+.3f}], SE {P.se:.3f}); "
                               f"item-level: SE {P.se_item_macro:.3f}; the campaign's own computation: D {c9[0]:+.6f}, seed-0 interval "
                               f"[{c9[1]:+.3f}, {c9[2]:+.3f}]{' LOSS' if c9[3] else ''}; micro D {P.D_mu:+.4f}, room interval [{P.Lmu:+.3f}, {P.Umu:+.3f}] (item-level SE "
                               f"{P.se_item_micro:.3f}); without room size: macro {P.D8:+.4f} [{P.L8:+.3f}, {P.U8:+.3f}] (campaign "
                               f"{c8[0]:+.6f} [{c8[1]:+.3f}, {c8[2]:+.3f}]{' LOSS' if c8[3] else ''}), micro {P.D8_mu:+.4f} [{P.L8mu:+.3f}, {P.U8mu:+.3f}]; room size's own "
                               f"term is {P.room_own_share:.2f} of the macro variance; room draws retained {P.retained}/{BOOT_B}; the most "
                               f"influential room moves the macro difference by {P.loo_max[0]:.3f} when dropped{sub}"
                               f"{(' BOUNDARY NOTE: ' + '; '.join(bn)) if bn else ''}{rn}")
            print(f"| family | candidate | B1' {n} | diff | room SE |\n|---|---:|---:|---:|---:|")
            for f in FAMILIES:
                print(f"| {f} | {C.agg['per_category'][f]['score_pct']:.2f} | {arms['b1p_' + n].agg['per_category'][f]['score_pct']:.2f} | "
                      f"{P.fam[f]['diff']:+.2f} | {P.fam[f]['se']:.2f} |")
            print()
        states = [r[0] for r in results.values()]
        if "TRAILS" in states:      # a valid TRAILS against any required reading is decisive, whatever the others are
            t4v = "TRAILS"
        elif "INVALID" in states:
            t4v = "INVALID"
        elif "PENDING" in states:
            t4v = "PENDING"
        else:
            t4v = min(states, key=lambda x: T4V_RANK[x])
        if t4v == "BEATS" and a.b1p_hi_unavailable:
            t4v = "MATCHES"
            cap_note = ("BEATS counted as MATCHES: the strong claim needs B1'-hi's readings (COMPARISON_RULE.md section 1), "
                        "which the orchestrator ruled unavailable")
        t4v_why = "; ".join(f"{n}: {r[0]} - {r[1]}" for n, r in results.items())
    for n, r in results.items():
        print(f"- T4(v) vs B1' {n} [V2.2-V2.7]: {r[0]}: {r[1]}")
    print(f"\nT4(v): {t4v} (BEATS: D > +{BEAT_MIN_PP} and both lower bounds > 0; MATCHES: both lower bounds > -{NI_MARGIN_PP} and "
          f"not a LOSS (D < -{TIE_MARGIN_PP} with the room-level or the seed-0 item interval below 0); each with and without room "
          f"size, the less favourable counting; over {need or 'the V2.1 readings'}, a TRAILS against any reading decides)")
    if cap_note:
        print(f"- {cap_note}")
    for n in B1P_NAMES:  # V2.6 diagnostics
        k = f"b1p_{n}"
        if k in arms:
            for rn_, R in (("B0", B), ("v1.1", V)):
                if R is None:
                    continue
                P = Pair(ctx, arms[k], R)
                print(f"- Diagnostic (V2.6): B1' {n} - {rn_}: macro {P.D:+.2f} [{P.L:+.2f}, {P.U:+.2f}], micro {P.D_mu:+.2f} "
                      f"[{P.Lmu:+.2f}, {P.Umu:+.2f}]")
            if n not in need:
                P = Pair(ctx, C, arms[k])
                print(f"- Diagnostic (V2.6): candidate - B1' {n} (not required): macro {P.D:+.2f} [{P.L:+.2f}, {P.U:+.2f}]")

    # ---- geometry, slot, outcome ----
    v11_sha = V.identity if V else REF_SHA["v11"]
    ver = {"iii": load_verdict(a.geom_verdict, GEOM_VERDICT_KIND, C.identity, v11_sha),
           "iv": load_verdict(a.slot_verdict, SLOT_VERDICT_KIND, C.identity, v11_sha)}
    print(f"\n- T4(iii) geometry [V3.4, A1]: {ver['iii'][0]} ({ver['iii'][1]})")
    print(f"- T4(iv) slot use [V3.5]: {ver['iv'][0]} ({ver['iv'][1]})")
    if ver["iv"][0] in ("PASS", "FAIL"):  # V2.8 diagnostic only: an absolute slot-shuffle drop of at least 1.0 pp
        try:
            dc = float(json.loads(Path(a.slot_verdict).read_text())["candidate_drop_pp"])
            if native_ok(a):   # MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING
                print(f"  - slot-shuffle drop {dc:+.2f} pp (reported, not gated; under MERGE_CLAIM_RULING no sentence about the "
                      f"geometry stages or the geometry pathway follows from this candidate's verdict)")
            else:
                print(f"  - slot-shuffle drop {dc:+.2f} pp: {'at least' if round(dc, 9) >= 1.0 else 'below'} 1.0 pp (reported, not "
                      f"gated; with the wrong-scene diagnostic D-WS it is what a sentence that the answers use the geometry pathway needs)")
        except Exception as e:  # never decides anything
            print(f"  - slot-shuffle drop unreadable for the diagnostic ({type(e).__name__})")
    print("\n## Outcome -> action [V5.1]\n")
    hs_fail = ([f"T3 ({', '.join(c['id'] + ' ' + c['direction'] for c in t3_fail)})"] if t3_fail else []) \
        + (["T4(i)"] if t4i is False else []) + ([f"T4(ii) ({', '.join(fam_fail)})"] if t4ii_fail else [])
    row, why = decide_outcome(hs_fail, ver["iii"][0], ver["iv"][0], t4v, pend_qa)
    act_label = "- Action (applies only to a gate verdict; this is not one)" if tag else "- Action"
    if row is None:
        print(f"OUTCOME: {tag}PENDING ({why}). Repair or fetch the missing input once (V5.2) and print the verdict again.")
    else:
        name, cond, act = OUTCOMES[row]
        print(f"OUTCOME: {tag}{row} {name}: {cond} ({why})\n{act_label}: {act}")
        if native_ok(a) and row in ("1S", "1W"):   # MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING
            print("- Merged-recipe scope (MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING): the claim words in the action above "
                  "are replaced by the merged-recipe wording below, which names both parents; no sentence about the geometry "
                  "stages or the geometry pathway is available to this candidate; every sentence citing this verdict carries "
                  "the four disclosures printed after it (third candidate, merged recipe, selected on development data, the "
                  "development rule's result)")
        if row == "1W":
            if native_ok(a):   # MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING
                print(f"- Claim wording (V2.5, MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING), on R1-dev: {N3M05_SUBJECT} is "
                      f"{t4v_wording('MATCHES', [x for v in lows.values() for x in v])} on R1-dev (room-level bounds, the less "
                      f"favourable of its results with and without room size, V2.7){N3M05_CLAIM_TAIL}")
            else:
                print(f"- Claim wording (V2.5): {t4v_wording('MATCHES', [x for v in lows.values() for x in v])}")
        elif row == "1S":
            parts = [f"B1' trained on the same QA rows at LR {d[0][2:]}, read in the {d[1]} protocol: +{d[2]:.2f} macro points, "
                     f"room-level 95% interval [{d[3]:+.2f}, {d[4]:+.2f}]" for d in desc.values()]
            if native_ok(a):   # MERGE_CLAIM_RULING: the merged recipe, never the geometry stages
                print(f"- Claim wording (V2.5, MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING), on R1-dev: {N3M05_SUBJECT} is "
                      "above the matched control on R1-dev (" + "; ".join(parts) + "), with and without room size (V2.7)"
                      + N3M05_CLAIM_TAIL)
            else:
                print("- Claim wording (V2.5): Spatial-V2 beats a plain fine-tune of its backbone on the same QA rows on R1-dev ("
                      + "; ".join(parts) + "); the geometry stages, as trained, improve question answering on R1-dev")
    if native_ok(a):   # N3M05_NATIVE_BINDING_RULING; N3M05_NATIVE_CLAIM_RULING (every outcome)
        print_n3m05_disclosure()
    if t4v not in T4V_RANK:
        print(f"- T4(v) detail: {t4v_why}")


if __name__ == "__main__":
    main()

