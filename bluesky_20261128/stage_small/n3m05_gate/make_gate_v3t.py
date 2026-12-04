"""Derive the verdict tool gate_v3t for the merged checkpoint n3m05 (lane spatial_v2_v11/n3m05_gate_prep).

usage: python3 -B make_gate_v3t.py      (writes stage/n3m05_gate/gate_v3t/{gate_verdict_v3t.sh, gate_readout_v3t.py,
                                          run_v3t_tests.sh} and their diffs against the v3s files)

Method. The second candidate's derived tool stage/n3_gate/gate_v3s/ (manifest dcb6d27b..., ruled in S3NN_NATIVE_BINDING_RULING)
already holds every binding of a native-layout bundle candidate: the R1-dev switch build 5333ddb6, the R0-dev slot build
05b3cfd1, the three switches and builder_kwargs, V5.2 rule 6 kept, the slot attempt reserved after the ruling, the geometry
attempt bound to the launcher record, attempt-1 prefixes, the shard count, the job id, the claim ruling and the
ruling < confirmation < registration order. This script reads those files at their pinned sha256 and changes them in two
mechanical steps, each checked:
  1. identity substitutions on the whole text (the table SUBS below): label s3nn_native -> n3m05_native, weights sha
     e58af63c... -> 3c1d7039..., prefixes eval_r1dev_20261202/{,live_logs/}n3m05_native_3c1d7039, ruling tags
     N3M05_NATIVE_BINDING_RULING / N3M05_NATIVE_CLAIM_RULING, ledgers, verdict directory and manifest under logs/n3m05_gate
     and stage/n3m05_gate/gate_v3t;
  2. line-range replacements at fixed line numbers of the pinned files (each range's first and last lines are asserted
     before it is replaced; applied bottom-up), which carry:
     - the merged-candidate checks of gate_v3m (stage/merge05_native/gate_v3m/, ruled in MERGE05_NATIVE_BINDING_RULING):
       the attestation must name both parents' sha256 values (here N3 e58af63c... and the control's export 1aaaf5c3...),
       plus the merge tool's sha256 18815588... and the merge job 180128; the claim words of MERGE_CLAIM_RULING (no
       sentence about the geometry stages or the geometry pathway); SLOT_REUSE_RULING beside the slot result;
     - the user's decision (new): exactly one anchored USER_THIRD_LOOK_RULING line naming this weights sha256 as a whole
       field must exist in logs/gate_v3/rulings.txt before anything is read (otherwise the shell stops: FATAL outside the
       local test mirror); it must predate the binding ruling, whose line must name its sha256 ("user decision line sha256
       <hex>"), the orchestrator's confirmation and the registration; the read-out's own freeze check repeats the first
       three conditions;
     - the four disclosures on the title line, beside the candidate line and beside every outcome of the read-out (third
       candidate read after two verdicts; merged recipe compared with one of its own parents; strength selected on
       development data among three; the development rule's INCONCLUSIVE result with the control's own value) and in
       every claim sentence.
No threshold, statistic, reference, band, margin or B1' rule changes. Tests: run_v3t_tests.sh (derived the same way from
run_v3s_tests.sh, with scenarios E29-E34 and refusals R11-R12 added).
"""
import difflib
import hashlib
import re
from pathlib import Path

WS = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
SRC = WS / "stage/n3_gate/gate_v3s"
OUT = WS / "stage/n3m05_gate/gate_v3t"
PIN = {"gate_verdict_v3s.sh": "968c4feb03577fbf45b059940da404a37ae4810d70cfb1524a213e8588976d6f",
       "gate_readout_v3s.py": "6b8a9552885021fc6c8b698f44aad394b48ff11e2c5699c7196bc916f7127fb9",
       "run_v3s_tests.sh": "b23255153d85821f1ef50beb511be537767b4a0fe1abd35b3de5473103d9434e"}
V3S_MANIFEST_SHA = "dcb6d27bb92ffaa28e971e8996a7836369d8784f1b874351e2897f9229331399"
N3 = "e58af63c1efccd3ec880a541c1e109102a2cfb368a2401cbc31406c42b35c428"
M05 = "3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129"
B1P = "1aaaf5c3104640d4567a2f818e4a194202295a9c43d4c475111841dd8c92be89"
TOOL = "18815588148d92bc5017c8dd29914158c0690006ca47f0967438fee6a94b9c44"
TITLE_BRACKET = ("[third candidate read on R1-dev, after two verdicts; merged recipe: language model = 0.5 x N3 + 0.5 x the "
                 "matched control; strength 0.5 kept among three on development data; development rule INCONCLUSIVE on a habit band the "
                 "control also fails]")

if hashlib.sha256((SRC / "FROZEN_MANIFEST_V3S.sha256").read_bytes()).hexdigest() != V3S_MANIFEST_SHA:
    raise SystemExit("stage/n3_gate/gate_v3s/FROZEN_MANIFEST_V3S.sha256 is not the ruled v3s manifest")

SUBS = [  # applied in order to every line of the three pinned files
    ("stage/n3_gate/PROPOSED_RULING_S3NN_NATIVE_BINDING.txt", "stage/n3m05_gate/PROPOSED_RULINGS_N3M05.txt"),
    ("stage/n3_gate/PROPOSED_RULINGS_N3.txt", "stage/n3m05_gate/PROPOSED_RULINGS_N3M05.txt"),
    ("/tmp/n3_gate_", "/tmp/n3m05_gate_"),
    (N3, M05),
    ("e58af63c1efccd3e", "3c1d7039b7b02621"),
    ("s3nn_native_e58af63c", "n3m05_native_3c1d7039"),
    ("e58af63c", "3c1d7039"),
    ("S3NN_NATIVE_BINDING_RULING", "N3M05_NATIVE_BINDING_RULING"),
    ("S3NN_NATIVE_CLAIM_RULING", "N3M05_NATIVE_CLAIM_RULING"),
    ("S3NN_SUBJECT", "N3M05_SUBJECT"),
    ("print_s3nn_disclosure", "print_n3m05_disclosure"),
    ("s3nn_native", "n3m05_native"),
    ("s3nn_other", "n3m05_other"),
    ("s3nt_geom", "n3mt_geom"),
    ("v3st_", "v3tt_"),
    ("stage/n3_gate/make_gate_v3s.py", "stage/n3m05_gate/make_gate_v3t.py"),
    ("stage/n3_gate/gate_v3s", "stage/n3m05_gate/gate_v3t"),
    ("logs/n3_gate", "logs/n3m05_gate"),
    ("FROZEN_MANIFEST_V3S", "FROZEN_MANIFEST_V3T"),
    ("GATE_V3S_", "GATE_V3T_"),
    ("V3S_", "V3T_"),
    ("gate_v3s", "gate_v3t"),
    ("v3s", "v3t"),
    ("V3S", "V3T"),
]


def ere(s):
    """Escape a literal for grep -E inside a bash double-quoted string."""
    return re.sub(r"([][(){}.*+?^$|\\])", r"\\\1", s)


TITLE_RE = ere("# Gate v3 verdict (v3t, N3M05_NATIVE_BINDING_RULING): n3m05_native " + TITLE_BRACKET)

# ------------------------------------------------------------------------------------------------------------------ read-out
RO_EDITS = [  # (first line, last line, text the first line must contain, text the last line must contain, new text)
    (1, 5, '"""Gate read-out v3t: gate_readout_v3.py (frozen, 3c3c9ed1)', "a seal prints the claim qualifier", (
        '"""Gate read-out v3t: gate_readout_v3s.py (stage/n3_gate/gate_v3s, 6b8a9552; itself gate_readout_v3.py, frozen 3c3c9ed1,\n'
        'changed for S3NN_NATIVE_BINDING_RULING) changed only for N3M05_NATIVE_BINDING_RULING (stage/n3m05_gate/make_gate_v3t.py).\n'
        'It reads one candidate: label n3m05_native, weights sha 3c1d7039, a merged checkpoint (language model 0.5 x N3 + 0.5 x the\n'
        'matched control, every other tensor N3\'s), given --native-ruled by gate_verdict_v3t.sh; its shard receipts must carry the\n'
        'ruled builder_kwargs (else exit 3); the freeze check also needs the user\'s USER_THIRD_LOOK_RULING line naming this sha,\n'
        'before a binding ruling line that names that line\'s sha256 and FROZEN_MANIFEST_V3T.sha256; claims use MERGE_CLAIM_RULING\'s\n'
        'words and carry the four disclosures (third candidate, merged recipe, selected on development data, development rule).\n'
        'Everything else is the frozen tool.\n')),
    (80, 83, "# N3M05_NATIVE_CLAIM_RULING: the subject", "(v12b_native, outcome 3, do not seal) was known)", (
        "# MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING: the merged candidate's two parents, the merge, and the claim subject\n"
        f'MERGE_PARENT_N3 = "{N3}"\n'
        f'MERGE_PARENT_B1P = "{B1P}"\n'
        f'MERGE_TOOL_SHA, MERGE_JOB = "{TOOL}", "180128"\n'
        'N3M05_SUBJECT = ("one Spatial-V2 checkpoint, whose language model averages the Spatial-V2 and the matched-control weights "\n'
        '                 f"(n3m05, weights {NATIVE_SHA[:16]}...: 0.5 x Spatial-V2 N3 {MERGE_PARENT_N3[:16]}... + 0.5 x the matched "\n'
        '                 f"control B1\' LR 2e-6 {MERGE_PARENT_B1P[:16]}...; every other tensor N3\'s), read with the backbone\'s native "\n'
        '                 "input layout,")\n'
        'N3M05_CLAIM_TAIL = ("; it was the third checkpoint read on R1-dev, read after two verdicts were known; half of its language "\n'
        '                    "model is the matched control\'s own weights, so this is a comparison with one of its own two parents, "\n'
        '                    "not between independent models; interpolation strength 0.5 was kept among three read on development "\n'
        '                    "data; the development rule fixed beforehand was INCONCLUSIVE (one R0-dev habit band, counting answers "\n'
        '                    "of 1, 15.32% against a ceiling of 15.00%; the control reads 15.58%); no sentence about the geometry "\n'
        '                    "stages or the geometry pathway (MERGE_CLAIM_RULING, V2.5, V2.8)")\n')),
    (991, 1010, "def print_n3m05_disclosure():", '"size (V2.7)")', (
        "def print_n3m05_disclosure():\n"
        '    """N3M05_NATIVE_BINDING_RULING; N3M05_NATIVE_CLAIM_RULING; MERGE_CLAIM_RULING; SLOT_REUSE_RULING: beside every outcome."""\n'
        '    print("- Third candidate (N3M05_NATIVE_BINDING_RULING; USER_THIRD_LOOK_RULING): this candidate is the third one read on "\n'
        '          "R1-dev in this campaign, read after two verdicts were known: v12b_native (outcome 3, do not seal, 2026-12-03 01:36 "\n'
        '          "EST; logs/v12b_native/verdict_v3n_v12b_native/20261203T063657Z/verdict.md) and s3nn_native = N3, one of this "\n'
        '          "checkpoint\'s two parents (outcome 3, 2026-12-03 15:31 EST; logs/n3_gate/verdict_v3s_s3nn_native/20261203T203112Z/"\n'
        '          "verdict.md). Both failed the direction-medium floor against v1.1 and the matched-control comparison; this "\n'
        '          "checkpoint was built after both verdicts (N3M05_DEV_RULING, 2026-12-03 17:13 EST) to repair the family R1-dev "\n'
        '          "showed failing; a third read needs the user\'s decision line (USER_THIRD_LOOK_RULING; the verdict shell stops "\n'
        '          "without it). Every threshold of GATE_V3.md is unchanged. Treated as three separate valid tests, a candidate that "\n'
        '          "truly ties the control would show BEATS on at least one with nominal probability at most about 0.075; that "\n'
        '          "bound does not apply to a candidate designed after seeing which family failed on the holdout, as this one was.")\n'
        '    print(f"- Merged recipe (MERGE_CLAIM_RULING): half of this checkpoint\'s language model is the matched control\'s own "\n'
        '          f"weights: language model = 0.5 x Spatial-V2 N3 (sha256 {MERGE_PARENT_N3}) + 0.5 x the matched control B1\' LR "\n'
        '          f"2e-6 (sha256 {MERGE_PARENT_B1P}); every other tensor is N3\'s (merge tool sha256 {MERGE_TOOL_SHA}, job "\n'
        '          f"{MERGE_JOB}). A comparison against that control is therefore a comparison with one of its own two parents, not "\n'
        '          f"between independent models, and part of any closeness to the control is built in. Every outcome is attributed "\n'
        '          f"to the merged recipe, never to the geometry stages; \'the geometry stages, as trained, improve question "\n'
        '          f"answering\' is not available to this candidate.")\n'
        '    print("- Selected on development data: interpolation strength 0.5 was named before any merge existed (N3M05_DEV_RULING); "\n'
        '          "strengths 0.25 (n3m025) and 0.75 (n3m075) were read on the same development data as dose points before any "\n'
        '          "decision on a holdout reading (DOSE in logs/n3m05_read/status.txt; DOSE_RULE and DOSE_SUMMARY in "\n'
        '          "logs/merge_dose/status.txt), so the strength read here was kept after all three strengths\' development "\n'
        '          "numbers were known.")\n'
        '    print("- Development rule fixed beforehand (N3M05_DEV_RULING): INCONCLUSIVE (N3M05_RULE, logs/n3m05_read/status.txt). "\n'
        '          "Every clause passed except one R0-dev habit band: answers of 1 on counting, 15.32% against a ceiling of 15.00%; "\n'
        '          "the matched control itself reads 15.58% on that band (CONTEXT_HABITS, logs/merge_dose/status.txt).")\n'
        '    print(f"- Inference configuration: read through the bundle reader with the backbone\'s native input layout, N3\'s own "\n'
        '          f"layout (evaluator build {NATIVE_CODE_SHA[:16]}..., {NATIVE_SWITCHES}); the bundle\'s declared vis_layout is "\n'
        '          f"not read by that build, the switches carry the layout")\n'
        '    print("- Two readers: the difference against the control is measured between two readers (this bundle reader; the "\n'
        '          "control\'s HF native reader), whose residual on the control\'s own weights was +0.19 [-0.17, +0.57] macro on "\n'
        '          "R0-dev (F5 r1)")\n'
        '    print("- Slot use (SLOT_REUSE_RULING): the development rule used the gate\'s 1,000-item slot subset as a pass filter "\n'
        '          "(N3M05_SLOT, drop +2.28 pp), so the official slot attempt is not independent of this candidate\'s selection")\n'
        '    print("- Room size on R0-dev: room size contributed about +0.85 of the +2.52 macro difference against the control "\n'
        '          "(+7.65 on its 98 items); the gate counts the less favourable of its results with and without room size (V2.7)")\n')),
    (1018, 1039, "def native_freeze_ok():", 'return True, "frozen"', (
        "def native_freeze_ok():\n"
        '    """USER_THIRD_LOOK_RULING; N3M05_NATIVE_BINDING_RULING (5): exactly one user decision line naming this sha, then exactly\n'
        '    one binding ruling line, later than it, naming that line\'s sha256 and FROZEN_MANIFEST_V3T.sha256, whose files verify."""\n'
        '    rl = WS / "logs/gate_v3/rulings.txt"\n'
        '    txt = rl.read_text().splitlines() if rl.is_file() else []\n'
        '    ul = [l for l in txt if re.match(r"\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}:\\d{2} E[SD]T USER_THIRD_LOOK_RULING ", l)\n'
        '          and re.search(r"(^|[^0-9a-f])" + NATIVE_SHA + r"([^0-9a-f]|$)", l)]\n'
        '    if len(ul) != 1:\n'
        '        return False, (f"{len(ul)} USER_THIRD_LOOK_RULING lines naming {NATIVE_SHA[:16]} in logs/gate_v3/rulings.txt "\n'
        '                       "(exactly one, the user\'s decision, is needed)")\n'
        '    lines = [l for l in txt if re.match(r"\\S+ \\S+ E[SD]T N3M05_NATIVE_BINDING_RULING ", l)]\n'
        '    if len(lines) != 1:\n'
        '        return False, f"{len(lines)} N3M05_NATIVE_BINDING_RULING lines in logs/gate_v3/rulings.txt (exactly one needed)"\n'
        '    if f"user decision line sha256 {hashlib.sha256(ul[0].encode()).hexdigest()}" not in lines[0]:\n'
        '        return False, "the N3M05_NATIVE_BINDING_RULING line does not name the USER_THIRD_LOOK_RULING line\'s sha256"\n'
        '    if not ul[0][:19] < lines[0][:19]:\n'
        '        return False, "the USER_THIRD_LOOK_RULING line does not predate the N3M05_NATIVE_BINDING_RULING line"\n'
        '    named = re.findall(r"manifest sha256 ([0-9a-f]{64})", lines[0])\n'
        '    mf = V3T_DIR / "FROZEN_MANIFEST_V3T.sha256"\n'
        '    if len(named) != 1 or not mf.is_file() or sha256(mf) != named[0]:\n'
        '        return False, "FROZEN_MANIFEST_V3T.sha256 is not the one the ruling names"\n'
        '    rows = {}\n'
        '    for l in mf.read_text().splitlines():\n'
        '        m = re.fullmatch(r"([0-9a-f]{64})  (\\S+)", l)\n'
        '        if not m or m.group(2) in rows:\n'
        '            return False, "a malformed or duplicated v3t manifest line"\n'
        '        rows[m.group(2)] = m.group(1)\n'
        '    if any(f not in rows for f in V3T_REQUIRED):\n'
        '        return False, "the v3t manifest omits a verdict file"\n'
        '    if any(sha256(V3T_DIR / f) != h for f, h in rows.items()):\n'
        '        return False, "a v3t tool file differs from its manifest"\n'
        '    return True, "frozen"\n')),
    (1481, 1484, "if native_ok(a):   # N3M05_NATIVE_CLAIM_RULING", "this tool decides neither)\")", (
        "            if native_ok(a):   # MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING\n"
        '                print(f"  - slot-shuffle drop {dc:+.2f} pp (reported, not gated; under MERGE_CLAIM_RULING no sentence about the "\n'
        '                      f"geometry stages or the geometry pathway follows from this candidate\'s verdict)")\n')),
    (1500, 1503, 'if native_ok(a) and row in ("1S", "1W"):', "after the first one's verdict was known\")", (
        '        if native_ok(a) and row in ("1S", "1W"):   # MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING\n'
        '            print("- Merged-recipe scope (MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING): the claim words in the action above "\n'
        '                  "are replaced by the merged-recipe wording below, which names both parents; no sentence about the geometry "\n'
        '                  "stages or the geometry pathway is available to this candidate; every sentence citing this verdict carries "\n'
        '                  "the four disclosures printed after it (third candidate, merged recipe, selected on development data, the "\n'
        '                  "development rule\'s result)")\n')),
    (1505, 1511, "if native_ok(a):   # N3M05_NATIVE_CLAIM_RULING", "the geometry pathway (V2.5, V2.8)\")", (
        "            if native_ok(a):   # MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING\n"
        '                print(f"- Claim wording (V2.5, MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING), on R1-dev: {N3M05_SUBJECT} is "\n'
        "                      f\"{t4v_wording('MATCHES', [x for v in lows.values() for x in v])} on R1-dev (room-level bounds, the less \"\n"
        '                      f"favourable of its results with and without room size, V2.7){N3M05_CLAIM_TAIL}")\n')),
    (1517, 1527, "if native_ok(a):   # N3M05_NATIVE_CLAIM_RULING: no geometry sentence", "which change no outcome\")", (
        "            if native_ok(a):   # MERGE_CLAIM_RULING: the merged recipe, never the geometry stages\n"
        '                print(f"- Claim wording (V2.5, MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING), on R1-dev: {N3M05_SUBJECT} is "\n'
        '                      "above the matched control on R1-dev (" + "; ".join(parts) + "), with and without room size (V2.7)"\n'
        '                      + N3M05_CLAIM_TAIL)\n')),
]

# --------------------------------------------------------------------------------------------------------------------- shell
SH_USER_BLOCK = r'''# USER_THIRD_LOOK_RULING: a third R1-dev reading is the user's decision. Exactly one anchored decision line naming this
# weights sha256 as a whole field must exist; it is checked before every ruling check, so without it the shell stops before
# reading anything (outside the local test mirror). It must predate the binding ruling, whose line must name the decision
# line's sha256 ("user decision line sha256 <hex>"), the orchestrator's confirmation and the registration (checked below).
ULINE=""; UL_T=""; ULSHA=""
UL_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} E[SD]T USER_THIRD_LOOK_RULING '
if [ -z "${FREEZE_ERR}" ]; then
  ULINE=$( (grep -E "${UL_RE}" "${RULINGS}" 2>/dev/null || true) | (grep -E "(^|[^0-9a-f])${NATIVE_SHA}([^0-9a-f]|\$)" || true) )
  NUL=$(printf '%s' "${ULINE}" | grep -c . || true)
  if [ "${NUL}" != 1 ]; then
    FREEZE_ERR="logs/gate_v3/rulings.txt holds ${NUL:-0} USER_THIRD_LOOK_RULING lines naming ${NATIVE_SHA:0:16}; exactly one, the user's decision to read a third checkpoint on R1-dev, is needed"
    ULINE=""
  else
    ULSHA=$(printf '%s' "${ULINE}" | sha256sum | cut -c1-64)
    UL_T=$(date -d "${ULINE:0:19} ${ULINE:20:3}" +%s 2>/dev/null || true)
    [ -n "${UL_T}" ] || FREEZE_ERR="the USER_THIRD_LOOK_RULING line's time is unreadable"
  fi
fi
'''
SH_USER_VS_BINDING = r'''    [ -n "${FREEZE_ERR}" ] || grep -qF -- "user decision line sha256 ${ULSHA}" <<< "${NRULE_LINE}" \
      || FREEZE_ERR="the N3M05_NATIVE_BINDING_RULING line does not name the USER_THIRD_LOOK_RULING line's sha256 (${ULSHA:0:16}...)"
    if [ -z "${FREEZE_ERR}" ] && { [ -z "${UL_T}" ] || [ -z "${NRULE_T}" ] || [ "${UL_T}" -ge "${NRULE_T}" ]; }; then
      FREEZE_ERR="the USER_THIRD_LOOK_RULING line does not predate the N3M05_NATIVE_BINDING_RULING line"
    fi
'''
SH_CHRONO = (r'''  if [ -z "${UL_T}" ] || [ -z "${t1}" ] || [ -z "${tr}" ] || [ -z "${cf}" ] || [ "${UL_T}" -ge "${t1}" ] || [ "${UL_T}" -ge "${tr}" ] || [ "${UL_T}" -ge "${cf}" ]; then
    NATIVE_BAD=1; add_notv "no USER_THIRD_LOOK_RULING line naming this sha predates the orchestrator's confirmation and the candidate's registration (USER_THIRD_LOOK_RULING; N3M05_NATIVE_BINDING_RULING (5))"
  fi
  # MERGE_CLAIM_RULING (gate_v3m): the registered attestation names both parents; here also the merge tool and the merge job
  APAR=$("${PY}" -B -I -c 'import json,sys; d=json.load(open(sys.argv[1])); m=d.get("merge") or {}; p=m.get("parents_sha256") or {}; print("OK" if isinstance(p, dict) and len(p)==2 and sorted(p.values())==sorted(sys.argv[2:4]) and m.get("merge_tool_sha256")==sys.argv[4] and str(m.get("merge_job"))==sys.argv[5] else "MISSING")' "${ATTEST}" '''
             + f'"{N3}" "{B1P}" "{TOOL}" "180128"' + r''' 2>/dev/null || echo UNREADABLE)
  [ "${APAR}" = OK ] || add_notv "the attestation does not name both parents' sha256 values, the merge tool's sha256 and the merge job (MERGE_CLAIM_RULING; N3M05_NATIVE_BINDING_RULING)"
''')
SH_DISCLOSE = (
    '  echo "- provenance user decision: USER_THIRD_LOOK_RULING line sha256 ${ULSHA:-none}"\n'
    '  echo "- disclosure (N3M05_NATIVE_BINDING_RULING; USER_THIRD_LOOK_RULING): the third candidate read on R1-dev, read after two '
    'verdicts were known (v12b_native, and s3nn_native = N3, one of this checkpoint\'s parents; both outcome 3 on 2026-12-03); a '
    'third read needs the user\'s decision line (USER_THIRD_LOOK_RULING); every GATE_V3.md threshold unchanged"\n'
    f'  echo "- disclosure (MERGE_CLAIM_RULING): a merged recipe: language model = 0.5 x Spatial-V2 N3 {N3} + 0.5 x the matched '
    f'control B1\' LR 2e-6 {B1P}; every other tensor N3\'s. Half of its language model is the control\'s own weights, so the '
    'comparison with that control below is a comparison with one of its own parents, not between independent models; every outcome '
    'is attributed to the merged recipe, never to the geometry stages"\n'
    '  echo "- disclosure (N3M05_NATIVE_BINDING_RULING): selected on development data: strength 0.5 kept among three read there '
    '(0.25 and 0.75: DOSE, DOSE_RULE, DOSE_SUMMARY); the development rule fixed beforehand (N3M05_DEV_RULING) was INCONCLUSIVE on '
    'one R0-dev habit band (counting answers of 1: 15.32% against 15.00%; the control reads 15.58%)"\n'
    '  echo "- note: the development rule used the gate\'s slot subset as a pass filter (N3M05_SLOT); the official slot attempt '
    'below is not independent of that selection (SLOT_REUSE_RULING)"\n')
SH_EDITS = [  # bottom-up order does not matter here: build() sorts
    (2, 2, "# Gate v3t verdict for n3m05_native only:", "# Gate v3t verdict for n3m05_native only:", None),   # kept; header added below
    (96, 96, "# N3M05_NATIVE_BINDING_RULING (5): exactly one ruling line", "# N3M05_NATIVE_BINDING_RULING (5)", "PREPEND_USER"),
    (119, 119, "    done", "    done", "APPEND_USER_VS_BINDING"),
    (347, 347, "  fi", "  fi", "APPEND_CHRONO"),
    (448, 448, '  echo "# Gate v3 verdict (v3t, N3M05_NATIVE_BINDING_RULING): ${LABEL} [second candidate', "${NOTV:+ - NOT A GATE VERDICT: ${NOTV}}\"",
     '  echo "# Gate v3 verdict (v3t, N3M05_NATIVE_BINDING_RULING): ${LABEL} ' + TITLE_BRACKET
     + ' ($(TZ=America/New_York date \'+%F %T %Z\'))${NOTV:+ - NOT A GATE VERDICT: ${NOTV}}"\n'),
    (454, 455, '  echo "- disclosure (N3M05_NATIVE_BINDING_RULING): the second candidate', "(N3_SLOT); the official slot attempt", SH_DISCLOSE),
]
SH_HEADER = ("# v3t (stage/n3m05_gate/make_gate_v3t.py): gate_verdict_v3s.sh (968c4feb, ruled in S3NN_NATIVE_BINDING_RULING) with\n"
             "# n3m05's identity, the merged-candidate checks of gate_v3m (attestation names both parents, the merge tool and job;\n"
             "# MERGE_CLAIM_RULING words), the four disclosures, and the user's decision: without exactly one USER_THIRD_LOOK_RULING\n"
             "# line naming this sha, earlier than the binding ruling (which names its sha256), it stops before reading anything.\n")

# -------------------------------------------------------------------------------------------------------------------- tests
T_USERFN = r'''userline() {  # <ET time> -> a synthetic USER_THIRD_LOOK_RULING line naming this sha (the form the proposed rulings give)
  printf '%s USER_THIRD_LOOK_RULING (SYNTHETIC test line; the decision of the user, relayed verbatim) "yes, read n3m05 once on R1-dev" authorises one third R1-dev reading, of n3m05 weights sha256 %s, under GATE_V3.md unchanged\n' "$1" "${NSHA}"
}
fill_binding() {  # <user line> -> the proposed binding ruling with that line's time and sha256 filled in
  local us; us=$(printf '%s' "$1" | sha256sum | cut -c1-64)
  sed -n 1p "${WS}/stage/n3m05_gate/PROPOSED_RULINGS_N3M05.txt" | sed -e "s/@@USER_LINE_TIME@@/${1:0:23}/" -e "s/@@USER_LINE_SHA256@@/${us}/"
}
'''
T_EDITS = [
    (2, 4, "# Tests of the derived verdict tool gate_v3t", "the disclosure tests are this candidate's.", (
        "# Tests of the derived verdict tool gate_v3t for the merged checkpoint n3m05_native (lane spatial_v2_v11/n3m05_gate_prep),\n"
        "# derived by stage/n3m05_gate/make_gate_v3t.py from stage/n3_gate/gate_v3s/run_v3s_tests.sh (b2325515): identity, ruling tag,\n"
        "# ledgers, the authorization events (USER_THIRD_LOOK_RULING, CANDIDATE_CONFIRMED n3m05_native), the merged-recipe\n"
        "# attestation and the disclosure tests are this candidate's; E29-E34 and R11-R12 test the user's decision line and the\n"
        "# attestation's parents. Every synthetic rulings file starts with a USER_THIRD_LOOK_RULING line 10 minutes before the\n"
        "# binding ruling, which names that line's sha256 (filled from stage/n3m05_gate/PROPOSED_RULINGS_N3M05.txt line 1).\n")),
    (205, 207, '  printf \'%s %s\\n\' "${7:-2026-12-02 08:00:00 EST}"', "B1P_HI_UNAVAILABLE_RULING local test only (SYNTHETIC)", (
        '  local RT="${7:-2026-12-02 08:00:00 EST}" UT UL\n'
        '  UT="$(TZ=America/New_York date -d "@$(( $(date -d "${RT}" +%s) - 600 ))" \'+%Y-%m-%d %H:%M:%S\') EST"   # the user line, 10 min before the ruling\n'
        '  UL="$(userline "${UT}")"\n'
        '  printf \'%s\\n\' "${UL}" > "${T}/rulings_$1.txt"\n'
        '  printf \'%s %s\\n\' "${RT}" "$(fill_binding "${UL}")" >> "${T}/rulings_$1.txt"\n'
        '  printf \'%s %s\\n\' "${RT}" "$(sed -n 2p "${WS}/stage/n3m05_gate/PROPOSED_RULINGS_N3M05.txt")" >> "${T}/rulings_$1.txt"   # the claim ruling, same time\n'
        '  printf \'%s\\n\' "2026-12-02 08:00:01 EST B1P_HI_UNAVAILABLE_RULING local test only (SYNTHETIC)" >> "${T}/rulings_$1.txt"\n')),
    (209, 212, "printf '{\"weights_sha256\": \"%s\"", "$(printf '0%.0s' {1..64})\" > \"${T}/attestation_othersha.json\"", (
        "MERGEJ='\"merge\": {\"parents_sha256\": {\"spatial_v2_n3_s3nn_native\": \"" + N3 + "\", \"matched_control_b1prime_lr2e-6_export\": \"" + B1P + "\"}, \"merge_tool_sha256\": \"" + TOOL + "\", \"merge_job\": \"180128\"}'\n"
        "printf '{\"weights_sha256\": \"%s\", \"qa_rows_sha256_stage2\": \"%s\", \"qa_rows_sha256_stage3\": \"%s\", \"design_file\": \"SYNTHETIC\", \"design_sha256\": \"%s\", \"training_finished_et\": \"2026-12-03 17:26:13 EST\", \"attested_by\": \"run_v3t_tests.sh (SYNTHETIC)\", %s}\\n' \\\n"
        "  \"${NSHA}\" 42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792 42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792 \"$(printf '0%.0s' {1..64})\" \"${MERGEJ}\" > \"${T}/attestation_synthetic.json\"\n"
        "printf '{\"weights_sha256\": \"%s\", \"qa_rows_sha256_stage2\": \"%s\", \"qa_rows_sha256_stage3\": \"%s\", \"design_file\": \"SYNTHETIC\", \"design_sha256\": \"%s\", \"training_finished_et\": \"2026-12-03 17:26:13 EST\", \"attested_by\": \"run_v3t_tests.sh (SYNTHETIC, another weights sha)\", %s}\\n' \\\n"
        "  \"$(printf 'cd%.0s' {1..32})\" 42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792 42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792 \"$(printf '0%.0s' {1..64})\" \"${MERGEJ}\" > \"${T}/attestation_othersha.json\"\n"
        "printf '{\"weights_sha256\": \"%s\", \"qa_rows_sha256_stage2\": \"%s\", \"qa_rows_sha256_stage3\": \"%s\", \"design_file\": \"SYNTHETIC\", \"design_sha256\": \"%s\", \"training_finished_et\": \"2026-12-03 17:26:13 EST\", \"attested_by\": \"run_v3t_tests.sh (SYNTHETIC, no merge parents)\"}\\n' \\\n"
        "  \"${NSHA}\" 42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792 42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792 \"$(printf '0%.0s' {1..64})\" > \"${T}/attestation_noparents.json\"\n")),
    (229, 229, "printf '%s\\n' \"2026-12-02 08:00:01 EST B1P_HI_UNAVAILABLE_RULING", "rulings_E5_none.txt\"", (
        "printf '%s\\n' \"$(userline '2026-12-02 07:50:00 EST')\" \"2026-12-02 08:00:01 EST B1P_HI_UNAVAILABLE_RULING local test only (SYNTHETIC)\" > \"${T}/rulings_E5_none.txt\"   # the user's line, no binding ruling\n")),
    (280, 280, "run E1g_only_mirror_label 0", "local test mirror$\" \\", (
        f'run E1g_only_mirror_label 0 "^{TITLE_RE} .* - NOT A GATE VERDICT: local test mirror$" \\\n')),
    (352, 359, "run E1k_disclosure_shell 0", "run E2k_disclosure_on_failed_binding", (
        'run E1k_disclosure_shell 0 "^- disclosure \\(N3M05_NATIVE_BINDING_RULING; USER_THIRD_LOOK_RULING\\): the third candidate read on R1-dev" \\\n'
        '  "E1: the shell prints the third-candidate disclosure beside the candidate line" cat "${F1}"\n'
        'run E1k2_merged_shell 0 "^- disclosure \\(MERGE_CLAIM_RULING\\): a merged recipe: .*a comparison with one of its own parents, not between independent models" \\\n'
        '  "E1: the shell prints the merged-recipe disclosure (both parents, not independent models)" cat "${F1}"\n'
        'run E1k3_selection_shell 0 "^- disclosure \\(N3M05_NATIVE_BINDING_RULING\\): selected on development data: .*INCONCLUSIVE .*15\\.32% against 15\\.00%; the control reads 15\\.58%" \\\n'
        '  "E1: the shell prints the selection and development-rule disclosure" cat "${F1}"\n'
        'run E1k4_user_provenance 0 "^- provenance user decision: USER_THIRD_LOOK_RULING line sha256 [0-9a-f]{64}$" "E1: the user decision line\'s digest is provenance (a reprint compares it)" cat "${F1}"\n'
        'run E1l_slot_reuse_shell 0 "^- note: the development rule used the gate\'s slot subset as a pass filter \\(N3M05_SLOT\\)" "E1: the shell prints the slot-reuse statement" cat "${F1}"\n'
        'run E1m_disclosure_readout 0 "^- Third candidate \\(N3M05_NATIVE_BINDING_RULING; USER_THIRD_LOOK_RULING\\): this candidate is the third one read on R1-dev" \\\n'
        '  "E1: the read-out prints the third-candidate disclosure beside its outcome" cat "${F1}"\n'
        'run E1m2_merged_readout 0 "^- Merged recipe \\(MERGE_CLAIM_RULING\\): half of this checkpoint\'s language model is the matched control\'s own weights" "E1: the read-out prints the merged-recipe disclosure" cat "${F1}"\n'
        'run E1m3_selected_readout 0 "^- Selected on development data: interpolation strength 0\\.5" "E1: the read-out prints the selection disclosure" cat "${F1}"\n'
        'run E1m4_devrule_readout 0 "^- Development rule fixed beforehand \\(N3M05_DEV_RULING\\): INCONCLUSIVE" "E1: the read-out prints the development rule\'s result" cat "${F1}"\n'
        'run E1p_two_readers_readout 0 "^- Two readers:" "E1: the read-out prints the two-reader statement beside its outcome" cat "${F1}"\n'
        'run E1n_slot_reuse_readout 0 "^- Slot use \\(SLOT_REUSE_RULING\\): the development rule used" "E1: the read-out prints the slot-reuse statement beside its outcome" cat "${F1}"\n'
        'run E2k_disclosure_on_failed_binding 0 "^- Third candidate \\(N3M05_NATIVE_BINDING_RULING; USER_THIRD_LOOK_RULING\\)" "E2: the disclosure is printed when the binding fails too (labelled outcome)" cat "${T}/E2_builder_kwargs_off.md"\n'
        'absent E1r_no_user_or_parent_defect "no USER_THIRD_LOOK_RULING line naming this sha predates|does not name both parents|USER_THIRD_LOOK_RULING lines naming|does not name the USER_THIRD_LOOK_RULING" "${F1}" "E1: the user decision line and the attestation\'s parents raise nothing for the bound reading"\n')),
    (360, 368, "for n in E1 E2 E3", "done", None),   # replaced by T_TAIL below (title loop, geometry check, scenarios E29-E34)
]
T_TAIL = (
    "# ---------------------------------------------------------------- 4. the user's decision line and the merged attestation (v3t)\n"
    "OTHER64=$(printf 'ab%.0s' {1..32})\n"
    "mk_mirror E29 \"${BKW_NATIVE}\" \"${CODE_URI}\" yes ok\n"
    "grep -v ' USER_THIRD_LOOK_RULING ' \"${T}/rulings_E29.txt\" > \"${T}/rulings_E29_nouser.txt\"   # no user decision line\n"
    "mk_mirror E30 \"${BKW_NATIVE}\" \"${CODE_URI}\" yes ok\n"
    "UL30=\"$(userline '2026-12-02 07:50:00 EST' | sed \"s/${NSHA}/${OTHER64}/\")\"   # the user's line names another sha\n"
    "{ echo \"${UL30}\"; printf '%s %s\\n' '2026-12-02 08:00:00 EST' \"$(fill_binding \"${UL30}\")\"; sed -n '3,$p' \"${T}/rulings_E30.txt\"; } > \"${T}/rulings_E30_othersha.txt\"\n"
    "mk_mirror E31 \"${BKW_NATIVE}\" \"${CODE_URI}\" yes ok\n"
    "{ head -n 1 \"${T}/rulings_E31.txt\"; cat \"${T}/rulings_E31.txt\"; } > \"${T}/rulings_E31_two.txt\"   # two user lines naming this sha\n"
    "mk_mirror E32 \"${BKW_NATIVE}\" \"${CODE_URI}\" yes ok\n"
    "UL32=\"$(userline '2026-12-02 08:10:00 EST')\"   # the user's line after the binding ruling, which names it\n"
    "{ echo \"${UL32}\"; printf '%s %s\\n' '2026-12-02 08:00:00 EST' \"$(fill_binding \"${UL32}\")\"; sed -n '3,$p' \"${T}/rulings_E32.txt\"; } > \"${T}/rulings_E32_late_user.txt\"\n"
    "mk_mirror E33 \"${BKW_NATIVE}\" \"${CODE_URI}\" yes ok\n"
    "sed '1s/(SYNTHETIC test line;/(SYNTHETIC test line, edited after the ruling;/' \"${T}/rulings_E33.txt\" > \"${T}/rulings_E33_edited_user.txt\"   # the ruling names the old line's sha256\n"
    "mk_mirror E34 \"${BKW_NATIVE}\" \"${CODE_URI}\" yes ok\n"
    "sed -i \"s/${ATS}/$(sha256sum \"${T}/attestation_noparents.json\" | cut -c1-64)/\" \"${T}/attempts_E34.tsv\"   # the registered attestation names no parents\n"
    "run E29_no_user_line 0 \"NOT A GATE VERDICT: local test mirror; logs/gate_v3/rulings.txt holds 0 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16}\" \\\n"
    "  \"E29 no USER_THIRD_LOOK_RULING line: the freeze fails (outside the mirror the shell stops before reading anything)\" shell_run E29 \"${RPRE}\" \"${T}/rulings_E29_nouser.txt\"\n"
    "run E30_user_line_other_sha 0 \"holds 0 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16}\" \"E30 a user line naming another sha does not authorise this one\" shell_run E30 \"${RPRE}\" \"${T}/rulings_E30_othersha.txt\"\n"
    "run E31_two_user_lines 0 \"holds 2 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16}\" \"E31 two user lines naming this sha: refused (exactly one)\" shell_run E31 \"${RPRE}\" \"${T}/rulings_E31_two.txt\"\n"
    "run E32_user_line_after_ruling 0 \"the USER_THIRD_LOOK_RULING line does not predate the N3M05_NATIVE_BINDING_RULING line\" \"E32 the user's line dated after the binding ruling: refused\" shell_run E32 \"${RPRE}\" \"${T}/rulings_E32_late_user.txt\"\n"
    "run E33_user_line_edited 0 \"does not name the USER_THIRD_LOOK_RULING line's sha256\" \"E33 the user's line edited after the binding ruling named its digest: refused\" shell_run E33 \"${RPRE}\" \"${T}/rulings_E33_edited_user.txt\"\n"
    "run E34_attestation_without_parents 0 \"the attestation does not name both parents' sha256 values, the merge tool's sha256 and the merge job\" \"E34 a registered attestation without the merge parents: labelled\" shell_run E34 \"${RPRE}\" \"\" \"${T}/attestation_noparents.json\"\n"
    "mk_mirror E35 \"${BKW_NATIVE}\" \"${CODE_URI}\" yes ok\n"
    "sed -i '1s/^2026-12-02 09:00:00 EST/2026-12-02 07:00:00 EST/' \"${T}/geomledger_E35/sha_${NSHA:0:16}__geom/attempt1/ATTEMPT\"   # geometry reserved before the ruling\n"
    "mk_mirror E36 \"${BKW_NATIVE}\" \"${CODE_URI}\" yes ok\n"
    "cp \"${T}/attestation_synthetic.json\" \"${T}/attestation_copy_E36.json\"; echo ' ' >> \"${T}/attestation_copy_E36.json\"   # same statements, not the registered bytes\n"
    "mk_mirror E37 \"${BKW_NATIVE}\" \"${CODE_URI}\" yes ok\n"
    "UL37=\"2026-12-02 07:50:00 EST USER_THIRD_LOOK_RULING (SYNTHETIC) the user declined a third R1-dev reading of n3m05 weights sha256 ${NSHA}\"   # names the sha, no affirmative phrase\n"
    "{ echo \"${UL37}\"; printf '%s %s\\n' '2026-12-02 08:00:00 EST' \"$(fill_binding \"${UL37}\")\"; sed -n '3,$p' \"${T}/rulings_E37.txt\"; } > \"${T}/rulings_E37_declined.txt\"\n"
    "mk_mirror E38 \"${BKW_NATIVE}\" \"${CODE_URI}\" yes ok\n"
    "sed -i 's/SYNTHETIC registration, 1 shard(s)/SYNTHETIC registration, 2 shard(s)/' \"${T}/attempts_E38.tsv\"   # a form that is neither pinned form\n"
    "run E35_geometry_reserved_before_ruling 0 \"^- geometry attempt 1 \\(n3m05_3c1d7039\\): INVALID \\(reserved at 2026-12-02 07:00:00 EST, not after the N3M05_NATIVE_BINDING_RULING line\" \"E35 a geometry attempt reserved before the binding ruling does not count\" shell_run E35\n"
    "run E36_attestation_not_registered 0 \"the attestation given is not the registered one\" \"E36 an attestation file with the right statements but not the registered bytes: labelled, candidate not read\" shell_run E36 \"${RPRE}\" \"\" \"${T}/attestation_copy_E36.json\"\n"
    "run E37_declining_user_line 0 \"holds 0 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16}\" \"E37 a user line that names the sha without the affirmative phrase authorises nothing\" shell_run E37 \"${RPRE}\" \"${T}/rulings_E37_declined.txt\"\n"
    "run E38_unpinned_form 0 \"the registration names no pinned form\" \"E38 a registration note of 2 shard(s): not a pinned form, labelled\" shell_run E38\n"
    "run R13_readout_wrong_sha_native_label 1 \"label n3m05_native is read only with weights sha 3c1d7039\" \"read-out: another sha under the native label is refused\" \\\n"
    "  \"${PY}\" -B -I \"${GVS}/gate_readout_v3t.py\" --native-ruled --no-qa x --candidate-sha \"$(printf 'ab%.0s' {1..32})\" --candidate-label n3m05_native\n"
    "mk_mirror E39 \"${BKW_NATIVE}\" \"${CODE_URI}\" yes ok\n"
    "{ cat \"${T}/rulings_E39.txt\"; echo \"2026-12-02 08:20:00 EST USER_THIRD_LOOK_RULING (SYNTHETIC) the user withdrew the decision on n3m05 weights sha256 ${NSHA}\"; } > \"${T}/rulings_E39_withdrawn.txt\"   # a later contradicting record\n"
    "mk_mirror E40 \"${BKW_NATIVE}\" \"${CODE_URI}\" yes ok\n"
    "echo \"n3m05_other\" > \"${T}/geomledger_E40/sha_${NSHA:0:16}__geom/attempt1/LABEL\"   # not the ruled geometry label\n"
    "G40=\"${T}/mirror_E40/cmu-gpucloud-jjyeung/spatial_v2/gate_v2\"; mkdir -p \"${G40}/n3m05_other/geom_v2_1\"; for f in geom_summary.json geom_k1_heldout.json geom_hab90_per_episode.json; do cp \"${G40}/n3m05_3c1d7039/geom_v2_1/${f}\" \"${G40}/n3m05_other/geom_v2_1/${f}\"; done   # its files exist, so only the label decides\n"
    "run E39_contradicting_user_record 0 \"holds 1 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16} affirmatively and 2 mentioning it\" \"E39 a later record contradicting the affirmative line: refused\" shell_run E39 \"${RPRE}\" \"${T}/rulings_E39_withdrawn.txt\"\n"
    "run E40_geometry_other_label 0 \"^- geometry attempt 1 \\(n3m05_other\\): INVALID \\(not the ruled label n3m05_3c1d7039\" \"E40 a geometry attempt under another label does not count\" shell_run E40\n"
    "for n in E29 E30 E31 E36 E37 E39; do\n"
    "  absent \"${n}b_candidate_not_read\" \"^- provenance candidate: \" \"$(ls -1 \"${T}/${n}\"_*.md | head -1)\" \"${n}: without the user's line for this sha the candidate's tar is never fetched or read\"\n"
    "done\n"
    "for n in E29 E30 E31 E32 E33 E34 E35 E36 E37 E38 E39 E40; do\n"
    "  absent \"${n}c_no_unlabelled_outcome\" \"^OUTCOME: (1S|1W|2|3|PENDING)\" \"$(ls -1 \"${T}/${n}\"_*.md | head -1)\" \"${n}: no unlabelled outcome line\"\n"
    "done\n"
    "run R11_shell_refuses_without_user_line 1 \"^FATAL: logs/gate_v3/rulings.txt holds 0 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16} .*no gate verdict is printed and nothing is read\" \\\n"
    "  \"real mode (no mirror) against the live rulings file, which holds no user decision line: the shell stops before reading anything\" \\\n"
    "  bash \"${GVS}/gate_verdict_v3t.sh\" n3m05_native \"${NSHA}\" \"${B}/${RPRE}\" \"${WS}/stage/n3m05_gate/attestation_n3m05_native.json\"\n"
    "run R12_readout_freeze_needs_user_line 0 \"^\\(False, .0 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16}\" \"the read-out's own freeze check, against the live rulings file, fails first on the missing user decision line\" \\\n"
    "  \"${PY}\" -B -I -c \"import importlib.util as u; s=u.spec_from_file_location('ro', '${GVS}/gate_readout_v3t.py'); m=u.module_from_spec(s); s.loader.exec_module(m); print(m.native_freeze_ok())\"\n"
    "for n in E1 E2 E3 E4 E5 E6 E7 E8 E9 E10 E11 E12 E13 E14 E15 E16 E17 E18 E19 E20 E21 E22 E23 E24 E25 E26 E27 E28 E29 E30 E31 E32 E33 E34 E35 E36 E37 E38 E39 E40; do\n"
    "  f=$(ls -1 \"${T}/${n}\"_*.md 2>/dev/null | grep -v -e _no_per_item_files -e _title_discloses | head -1)\n"
    f"  run \"${{n}}_title_discloses\" 0 \"^{TITLE_RE}\" \\\n"
    "    \"${n}: the verdict's first line names the third candidate, the merged recipe, the selection and the development rule\" head -1 \"${f}\"\n"
    "done\n"
    "for f in \"${T}\"/E*.md; do\n"
    "  absent \"geometry_sentence_$(basename \"${f}\" .md)\" \"the geometry stages, as trained, improve question answering on R1-dev|^- Claim qualifier: the unchanged v1.2b checkpoint|the answers use the geometry pathway needs|^- Geometry sentence\" \"${f}\" \\\n"
    "    \"$(basename \"${f}\" .md): no geometry sentence and no geometry-sentence line (MERGE_CLAIM_RULING), nor the primary's qualifier\"\n"
    "done\n")


USER_TAIL_RE = r"authorises one third R1-dev reading, of n3m05 weights sha256 {sha}, under GATE_V3\.md unchanged$"
POST = {
  "gate_readout_v3t.py": [
    ('    if len(ul) != 1:\n        return False, (f"{len(ul)} USER_THIRD_LOOK_RULING lines naming',
     '    ul_all = [l for l in txt if re.match(r"\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}:\\d{2} E[SD]T USER_THIRD_LOOK_RULING ", l) and NATIVE_SHA in l]\n'
     '    if len(ul) != 1 or len(ul_all) != 1:   # pass-2 finding 2: a later refusal or a second record contradicts\n'
     '        return False, (f"{len(ul)} USER_THIRD_LOOK_RULING lines naming', 1),
    ('    if f"user decision line sha256 {hashlib.sha256(ul[0].encode()).hexdigest()}" not in lines[0]:',
     '    if f"user decision line sha256 {hashlib.sha256(ul[0].encode()).hexdigest()})" not in lines[0]:', 1),
    ('          and re.search(r"(^|[^0-9a-f])" + NATIVE_SHA + r"([^0-9a-f]|$)", l)]\n',
     '          and l.endswith(f"authorises one third R1-dev reading, of n3m05 weights sha256 {NATIVE_SHA}, under GATE_V3.md unchanged")]\n', 1),
    ('    if not ul[0][:19] < lines[0][:19]:\n',
     '    if _et_epoch(ul[0]) is None or _et_epoch(lines[0]) is None or not _et_epoch(ul[0]) < _et_epoch(lines[0]):\n', 1),
    ('def native_freeze_ok():\n',
     'def _et_epoch(line):\n'
     '    """\'YYYY-MM-DD HH:MM:SS EST|EDT ...\' -> UTC epoch seconds, or None."""\n'
     '    import calendar, time\n'
     '    off = {"EST": 5, "EDT": 4}.get(line[20:23])\n'
     '    try:\n'
     '        return calendar.timegm(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S")) + 3600 * off if off else None\n'
     '    except ValueError:\n'
     '        return None\n\n\n'
     'def native_freeze_ok():\n', 1),
    ('        return False, "a v3t tool file differs from its manifest"\n    return True, "frozen"\n',
     '        return False, "a v3t tool file differs from its manifest"\n'
     '    # cross-check finding 1: the read-out, run directly, also needs the claim ruling, the confirmation and the registration\n'
     '    cl = [l for l in txt if re.match(r"\\S+ \\S+ E[SD]T N3M05_NATIVE_CLAIM_RULING ", l)]\n'
     '    stf = WS / "logs/n3m05_gate/status.txt"\n'
     '    cf = [l for l in (stf.read_text().splitlines() if stf.is_file() else [])\n'
     '          if re.match(r"\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}:\\d{2} E[SD]T CANDIDATE_CONFIRMED n3m05_native( |$)", l)]\n'
     '    atf = WS / "logs/gate_v3/r1dev_attempts.tsv"\n'
     '    reg = [r.split("\\t") for r in (atf.read_text().splitlines() if atf.is_file() else []) if r.startswith(f"candidate:{NATIVE_SHA[:16]}\\t1\\t")]\n'
     '    tb = _et_epoch(lines[0])\n'
     '    if len(cl) != 1 or not cf or not reg or len(reg[0]) < 7:\n'
     '        return False, "no single claim ruling, confirmation and attempt-1 registration of this candidate yet"\n'
     '    tc, tr = _et_epoch(cf[0]), _et_epoch(reg[0][6])\n'
     '    if None in (tb, tc, tr, _et_epoch(cl[0])) or not (_et_epoch(cl[0]) < tr and tb < tc < tr):\n'
     '        return False, "the binding ruling, claim ruling, confirmation and registration are not in order"\n'
     '    return True, "frozen"\n', 1),
    ('    NATIVE_SHARDS_WANT = a.native_shards   # N3M05_NATIVE_BINDING_RULING (4)\n',
     '    NATIVE_SHARDS_WANT = a.native_shards   # N3M05_NATIVE_BINDING_RULING (4)\n'
     '    if a.candidate_label == NATIVE_LABEL and a.candidate_sha != NATIVE_SHA and a.candidate_sha not in REF_SHA.values():   # finding 5 (reference shas: V5.2 rule 6 refuses them below)\n'
     '        raise SystemExit("label n3m05_native is read only with weights sha 3c1d7039... (N3M05_NATIVE_BINDING_RULING (1))")\n', 1),
    ('    if a.candidate_sha == NATIVE_SHA and not native_ok(a) and not (a.reference_test or a.constructed_test):   # N3M05_NATIVE_BINDING_RULING\n',
     '    if a.candidate_sha == NATIVE_SHA and not native_ok(a):   # N3M05_NATIVE_BINDING_RULING; no reference or constructed exception (finding 8)\n', 2),
  ],
  "gate_verdict_v3t.sh": [
    # pass 2, finding 2: every user line mentioning this sha counts; exactly one may exist, and it must be the affirmative one
    ('  if [ "${NUL}" != 1 ]; then\n',
     '  NALL=$( (grep -E "${UL_RE}" "${RULINGS}" 2>/dev/null || true) | grep -cF -- "${NATIVE_SHA}" || true)\n'
     '  if [ "${NUL}" != 1 ] || [ "${NALL}" != 1 ]; then\n', 1),
    ('"logs/gate_v3/rulings.txt holds ${NUL:-0} USER_THIRD_LOOK_RULING lines naming ${NATIVE_SHA:0:16}; exactly one',
     '"logs/gate_v3/rulings.txt holds ${NUL:-0} USER_THIRD_LOOK_RULING lines naming ${NATIVE_SHA:0:16} affirmatively and ${NALL:-0} mentioning it; exactly one affirmative line', 1),
    ('grep -qF -- "user decision line sha256 ${ULSHA}" <<< "${NRULE_LINE}"', 'grep -qF -- "user decision line sha256 ${ULSHA})" <<< "${NRULE_LINE}"', 1),
    ("grep -oE 'manifest sha256 [0-9a-f]{64}' | awk '{print $3}' || true)", "grep -oE 'manifest sha256 [0-9a-f]{64}([^0-9a-f]|$)' | awk '{print substr($3,1,64)}' || true)", 1),
    # pass 2, finding 4: the ruled geometry labels, and the ATTEMPT record names the same label and the full sha
    ('    if [ "${GP}" != BOUND ]; then echo',
     '    GREC=$(head -n 1 "${LEDGER}/sha_${CSHA:0:16}__geom/attempt${i}/ATTEMPT" 2>/dev/null | cut -d" " -f4-10 || true)\n'
     '    if [ "${gl}" != "n3m05_3c1d7039$( [ "${i}" = 2 ] && echo _a2 )" ] || [ "${GREC}" != "attempt${i} label ${gl} (geom) for sha ${CSHA}" ]; then echo "- geometry attempt ${i} (${gl}): INVALID (not the ruled label n3m05_3c1d7039$( [ "${i}" = 2 ] && echo _a2 ), or its ATTEMPT record does not name that label and this sha; N3M05_NATIVE_BINDING_RULING (3))"; continue; fi\n'
     '    if [ "${GP}" != BOUND ]; then echo', 1),
    # pass 2, finding 5: one shard count in the note, equal to the pinned form the submission line records
    ('[ -n "${CTAR}" ] && echo "- candidate: registration note records ${NSH_REG:-no} shard(s) (N3M05_NATIVE_BINDING_RULING (4))" >> "${D}/notes"\n',
     '[ -n "${CTAR}" ] && echo "- candidate: registration note records ${NSH_REG:-no} shard(s) (N3M05_NATIVE_BINDING_RULING (4))" >> "${D}/notes"\n'
     'NSH_N=$(awk -F\'\\t\' -v a="candidate:${CSHA:0:16}" -v n="${SEL_ATT}" \'$1 == a && $2 == n {print $6; exit}\' "${ATT}" 2>/dev/null | grep -oE \'[0-9]+ shard\\(s\\)\' | wc -l || true)\n'
     'SUBF=$(grep -E \'^[0-9-]+ [0-9:]+ E[SD]T CANDIDATE_SUBMITTED n3m05_native [0-9]+ HELD \' "${CONFIRM}" 2>/dev/null | grep -F -- " result ${SEL_URI%/};" | grep -oE \'form (adv4|gen1): [0-9]+ shard\\(s\\)\' | sort -u || true)\n'
     'case "${SUBF}" in "form adv4: 4 shard(s)") WANT_NSH=4;; "form gen1: 1 shard(s)") WANT_NSH=1;; *) WANT_NSH="";; esac\n'
     'if [ -n "${CTAR}" ] && [ -n "${NSH_REG}" ] && { [ "${NSH_N}" != 1 ] || [ "${WANT_NSH}" != "${NSH_REG}" ]; }; then   # pass-2 finding 5\n'
     '  NOTES+=("candidate: the submission line records ${SUBF:-no form} and the registration note ${NSH_N} shard count(s) (${NSH_REG}); one pinned form is needed (adv4: 4 shards, gen1: 1 shard)"); CTAR=""\n'
     '  add_notv "the submitted form and the registration note are not one pinned form"\n'
     'fi\n', 1),
    ('(grep -E "(^|[^0-9a-f])${NATIVE_SHA}([^0-9a-f]|\\$)" || true)',
     '(grep -E "authorises one third R1-dev reading, of n3m05 weights sha256 ${NATIVE_SHA}, under GATE_V3\\.md unchanged\\$" || true)', 1),
    ('    for w in "${NATIVE_CODE_SHA}" "${NATIVE_SLOT_CODE_SHA}" "${NATIVE_LAYOUT}" " ${NATIVE_PRE} " " ${NATIVE_LIVE} "; do\n',
     '    for w in " ${NATIVE_SHA} " "${NATIVE_CODE_SHA}" "${NATIVE_SLOT_CODE_SHA}" "${NATIVE_LAYOUT}" " ${NATIVE_PRE} " " ${NATIVE_LIVE} "; do\n', 1),
    ('if [ -n "${CTAR}" ] && [ -n "${NSH_REG}" ]; then QA+=(--native-shards "${NSH_REG}"); fi',
     'if [ -n "${CTAR}" ] && [ -n "${NSH_REG}" ] && [ "${NSH_REG}" != 1 ] && [ "${NSH_REG}" != 4 ]; then   # cross-check finding 5: the two pinned forms only\n'
     '  NOTES+=("candidate: the registration note records ${NSH_REG} shard(s), not one of the two pinned forms (1 or 4)"); CTAR=""; add_notv "the registration names no pinned form"\n'
     'fi\n'
     'if [ -n "${CTAR}" ] && [ -n "${NSH_REG}" ]; then QA+=(--native-shards "${NSH_REG}"); fi', 1),
    ('    if [ "${GP}" != BOUND ]; then echo',
     '    GRSV=$(head -n 1 "${LEDGER}/sha_${CSHA:0:16}__geom/attempt${i}/ATTEMPT" 2>/dev/null | awk \'{print $1" "$2" "$3}\')   # cross-check finding 4\n'
     '    grsv_t=$( [ -n "${GRSV}" ] && date -d "${GRSV}" +%s 2>/dev/null || true)\n'
     '    if [ -z "${grsv_t}" ] || [ -z "${NRULE_T}" ] || [ "${grsv_t}" -le "${NRULE_T}" ]; then echo "- geometry attempt ${i} (${gl}): INVALID (reserved at ${GRSV:-unknown}, not after the N3M05_NATIVE_BINDING_RULING line; N3M05_NATIVE_BINDING_RULING (3))"; continue; fi\n'
     '    if [ "${GP}" != BOUND ]; then echo', 1),
    ('  [ "${APAR}" = OK ] || add_notv',
     '  if [ "$(sha "${ATTEST}" 2>/dev/null || true)" != "${CATTEST:-none}" ]; then   # cross-check finding 6: the given file is the registered one\n'
     '    NATIVE_BAD=1; add_notv "the attestation given is not the registered one (its sha256 differs from the registration\'s)"\n'
     '  fi\n'
     '  [ "${APAR}" = OK ] || add_notv', 1),
  ],
  "run_v3t_tests.sh": [
    ('(form adv4: 1 shard(s) on advanced;', '(form gen1: 1 shard(s) on general;', 1),
    ('run E25_note_four_shards 0 "^OUTCOME: NOT A GATE VERDICT \\\\(local test mirror; the candidate\'s R1-dev reading could not be read as bound"',
     'run E25_note_four_shards 0 "^OUTCOME: NOT A GATE VERDICT \\\\(local test mirror; the submitted form and the registration note are not one pinned form"', 1),
    ('  echo "n3m05_3c1d7039" > "${T}/geomledger_$1/sha_${NSHA:0:16}__geom/attempt1/LABEL"\n',
     '  echo "n3m05_3c1d7039" > "${T}/geomledger_$1/sha_${NSHA:0:16}__geom/attempt1/LABEL"\n'
     '  echo "2026-12-02 09:00:00 EST attempt1 label n3m05_3c1d7039 (geom) for sha ${NSHA} (SYNTHETIC reservation, after the test ruling)" > "${T}/geomledger_$1/sha_${NSHA:0:16}__geom/attempt1/ATTEMPT"\n', 1),
  ],
}


def subst(text):
    if "run_v3s_tests" in text[:400] or "Tests of the derived verdict tool gate_v3" in text[:400]:
        text = text.replace("s3nt_geom_E1\\)", "n3m05_3c1d7039\\)").replace("s3nt_geom_E18", "n3m05_3c1d7039").replace("s3nt_geom_$1", "n3m05_3c1d7039")
    for a, b in SUBS:
        text = text.replace(a, b)
    return text


def build(src_name, out_name, edits, extra=None):
    raw = (SRC / src_name).read_bytes()
    if hashlib.sha256(raw).hexdigest() != PIN[src_name]:
        raise SystemExit(f"{src_name} is not the pinned v3s file")
    old = raw.decode()
    lines = subst(old).splitlines(True)
    for first, last, want_first, want_last, new in sorted(edits, key=lambda e: -e[0]):
        if want_first not in lines[first - 1] or want_last not in lines[last - 1]:
            raise SystemExit(f"{out_name}: lines {first}-{last} are not the expected text:\n{lines[first - 1]!r}\n{lines[last - 1]!r}")
        if new is None:
            continue
        if new == "PREPEND_USER":
            lines[first - 1:first - 1] = [SH_USER_BLOCK]
        elif new == "APPEND_USER_VS_BINDING":
            lines[last:last] = [SH_USER_VS_BINDING]
        elif new == "APPEND_CHRONO":
            lines[last:last] = [SH_CHRONO]
        else:
            lines[first - 1:last] = [new]
    if extra:
        lines = extra(lines)
    new_text = "".join(lines)
    for a, b, n in POST.get(out_name, []):
        if new_text.count(a) != n:
            raise SystemExit(f"{out_name}: post anchor found {new_text.count(a)} times (need {n}): {a[:90]!r}")
        new_text = new_text.replace(a, b)
    probe = new_text
    for ok in ("gate_readout_v3s.py (stage/n3_gate/gate_v3s, 6b8a9552", "logs/n3_gate/verdict_v3s_s3nn_native/20261203T203112Z/",
               "s3nn_native = N3", '"spatial_v2_n3_s3nn_native"', N3, "stage/n3_gate/gate_v3s", "gate_verdict_v3s.sh (968c4feb", "run_v3s_tests.sh (b2325515",
               "S3NN_NATIVE_BINDING_RULING) with", "changed for S3NN_NATIVE_BINDING_RULING)"):
        probe = probe.replace(ok, "")
    for bad in ("s3nn", "S3NN", "e58af63c", "second candidate", "Second candidate", "N3_SLOT", "N3_WEAK", "v3s", "V3S",
                "+12.24", "n3_gate/") + (() if out_name.startswith("run_") else ("@@",)):
        if bad in probe:
            i = probe.index(bad)
            raise SystemExit(f"{out_name}: {bad!r} left near {probe[max(0, i - 120):i + 60]!r}")
    (OUT / out_name).write_text(new_text)
    d = "".join(difflib.unified_diff(old.splitlines(True), new_text.splitlines(True), f"stage/n3_gate/gate_v3s/{src_name}",
                                     f"stage/n3m05_gate/gate_v3t/{out_name}"))
    (OUT / f"{out_name}.vs_v3s.diff").write_text(d)
    n = sum(1 for l in d.splitlines() if l[:1] in "+-" and l[:3] not in ("+++", "---"))
    print(f"{out_name} sha256 {hashlib.sha256(new_text.encode()).hexdigest()} ({n} changed lines vs {src_name})")


def sh_header(lines):
    return lines[:1] + [SH_HEADER] + lines[1:]


def tests_tail(lines):
    i = next(k for k, l in enumerate(lines) if l.startswith("for n in E1 E2 E3 E4 E5 E6 E7 E8 E9 E10 E11 E12 E13 E14 E15 E16 E17 E18"))
    j = next(k for k, l in enumerate(lines) if l == 'echo >> "${SUM}"\n')
    assert i < j
    k = next(k for k, l in enumerate(lines) if l.startswith("shell_run() {"))
    return lines[:k] + [T_USERFN] + lines[k:i] + [T_TAIL] + lines[j:]


OUT.mkdir(parents=True, exist_ok=True)
build("gate_readout_v3s.py", "gate_readout_v3t.py", RO_EDITS)
build("gate_verdict_v3s.sh", "gate_verdict_v3t.sh", SH_EDITS, sh_header)
build("run_v3s_tests.sh", "run_v3t_tests.sh", T_EDITS, tests_tail)
