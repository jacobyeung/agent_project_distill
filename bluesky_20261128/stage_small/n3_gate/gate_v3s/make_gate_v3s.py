"""Derive gate_verdict_v3s.sh and gate_readout_v3s.py for the second R1-dev candidate s3nn_native (N3; lane
spatial_v2_v11/n3_to_gate).

usage: python3 -B make_gate_v3s.py      (writes the two derived files, their diffs against the frozen gate_v3 files, against
                                          the primary's gate_v3n files and against the withdrawn secondary's gate_v3m files)

Method. The primary's generator stage/v12b_native/gate_v3n/make_gate_v3n.py (pinned below; read, never edited) holds every
change the ruled V12B_NATIVE_BINDING_RULING made to the frozen gate v3 files, as exact (anchor, replacement) pairs whose
anchors are frozen text. This script executes that generator's definitions with its constants set to this candidate, keeps
every anchor byte for byte, and changes only REPLACEMENT texts. It takes the generic tightenings of the withdrawn secondary's
generator stage/merge05_native/gate_v3m/make_gate_v3m.py (ruled in MERGE05_NATIVE_BINDING_RULING; pinned, read only):
  - V5.2 rule 6 is NOT relaxed: e58af63c is no reference arm, so the frozen refusal of the four reference shas stays in both
    files; the shell still reads only this label with this sha;
  - a slot attempt counts only if reserved after the ruling line; a geometry attempt counts only if its summary's label, body
    and job are the one geometry job the frozen launcher recorded for that ledger label (logs/gate_v2/watch_jobs_v2_1.txt);
  - attempt 1's registered prefixes must be the ruled ones; the orchestrator's confirmation line must predate the registration;
  - this sha is read only by the ruled shell (no generic 1S fallback);
and changes these items only:
  - identity: label s3nn_native, weights sha e58af63c..., ruled prefixes eval_r1dev_20261202/{,live_logs/}s3nn_native_e58af63c;
  - the ruling tag S3NN_NATIVE_BINDING_RULING (one tag per candidate: the freeze needs exactly one line);
  - its own slot ledger logs/n3_gate/reservations_native/sha_e58af63c1efccd3e__slot, verdict and lock directory
    logs/n3_gate/verdict_v3s_<label>/, tool directory and manifest stage/n3_gate/gate_v3s/FROZEN_MANIFEST_V3S.sha256;
  - the authorization event: CANDIDATE_CONFIRMED s3nn_native in logs/n3_gate/status.txt (no FAMILY_CHOICE, no merge parents);
  - claim and disclosure (S3NN_NATIVE_CLAIM_RULING, proposed): the verdict's title line names the second candidate; the shell
    prints the second-candidate and slot-reuse disclosures beside the candidate line; the read-out prints, for EVERY outcome
    (PENDING and not-a-verdict included), that this is the second candidate read on R1-dev after the first one's verdict was
    known, the inference configuration and the two-reader residual; the 1S and 1W wording names "a Spatial-V2 checkpoint
    trained and read on the backbone's native input layout"; the tool never prints "the geometry stages, as trained, improve
    question answering" (it prints the conditions under which the orchestrator may add it);
  - tests only: under GATE_V3_LOCAL_GCS (always labelled NOT A GATE VERDICT) the geometry ledger, the launcher record and the
    confirmation file may be redirected (GATE_V3S_GEOM_LEDGER, GATE_V3S_GEOM_WATCH, GATE_V3S_CONFIRM_FILE).
Unchanged from gate_v3n: the R1-dev switch build 5333ddb6, the R0-dev slot build 05b3cfd1, the three switches and
builder_kwargs, the job-side pin and its log line, code staging, stderr, sidecar, chronology (ruling before every
registration) and whole-field prefix checks, the slot-attempt binding, the v1.2b reference-row guard, every refusal label,
and the frozen read-out's computations. T4(iii) is read from the frozen v2.1 geometry ledger by this sha (GATE_V3.md V3.4).
"""
import difflib
import hashlib
from pathlib import Path

WS = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
GEN_N = WS / "stage/v12b_native/gate_v3n/make_gate_v3n.py"
GEN_N_SHA = "1f399edbed0d9638aa56080dd3b662ca4e5d5e01cb7a11013b350accf9fabcee"
GEN_M = WS / "stage/merge05_native/gate_v3m/make_gate_v3m.py"   # read only to pin which tightenings were ruled
GEN_M_SHA = "ca0085b37d2c70902148d4225ad4f0b9929db4df4f8f6ac26b84569450b31527"
OUT = WS / "stage/n3_gate/gate_v3s"
V12B_SHA = "c0cb4050368be98e8660fe850b6b7899e53c8f683245c8dd25ddee03ebb2970e"
S_SHA = "e58af63c1efccd3ec880a541c1e109102a2cfb368a2401cbc31406c42b35c428"
B = "gs://cmu-gpucloud-jjyeung/spatial_v2"
S_PRE = f"{B}/eval_r1dev_20261202/s3nn_native_e58af63c"

if hashlib.sha256(GEN_M.read_bytes()).hexdigest() != GEN_M_SHA:
    raise SystemExit(f"{GEN_M} is not the ruled v3m generator {GEN_M_SHA[:16]}")
raw = GEN_N.read_bytes()
if hashlib.sha256(raw).hexdigest() != GEN_N_SHA:
    raise SystemExit(f"{GEN_N} is not the ruled generator {GEN_N_SHA[:16]}")
src = raw.decode()
cut = src.index("\nOUT.mkdir(parents=True, exist_ok=True)\n")
src = src[:cut] + "\n"
for a, b in ((f'NATIVE_SHA = "{V12B_SHA}"\n', f'NATIVE_SHA = "{S_SHA}"\n'),
             (f'PRE = "{B}/eval_r1dev_20261202/v12b_native_c0cb4050"\n', f'PRE = "{S_PRE}"\n')):
    if src.count(a) != 1:
        raise SystemExit(f"generator constant not found once: {a!r}")
    src = src.replace(a, b)
ns = {"__name__": "make_gate_v3n_defs"}
exec(compile(src, str(GEN_N), "exec"), ns)
RO, SH, apply = list(ns["RO"]), list(ns["SH"]), ns["apply"]
GV = ns["GV"]
PIN = ns["PIN"]

SUBS = [  # applied, in order, to replacement texts only (anchors stay frozen bytes)
    ("v12b_native_20261202/", "@@CODE_PREFIX@@"),   # the ruled build's GCS directory keeps its name
    ("stage/v12b_native/gate_job_body_v2_1_native.sh", "@@SLOT_BODY@@"),   # the ruled native slot body is reused unchanged
    (V12B_SHA, S_SHA),
    ("V12B_NATIVE_BINDING_RULING", "S3NN_NATIVE_BINDING_RULING"),
    ("stage/v12b_native/gate_v3n/make_gate_v3n.py", "stage/n3_gate/make_gate_v3s.py"),
    ("stage/v12b_native/gate_v3n", "stage/n3_gate/gate_v3s"),
    ("logs/v12b_native", "logs/n3_gate"),
    ("weights sha c0cb4050", "weights sha e58af63c"),
    ("sha c0cb4050 under", "sha e58af63c under"),
    ("v12b_native_c0cb4050", "s3nn_native_e58af63c"),
    ("v12b_native", "s3nn_native"),
    ("V3N", "V3S"),
    ("v3n", "v3s"),
    ("@@CODE_PREFIX@@", "v12b_native_20261202/"),
    ("@@SLOT_BODY@@", "stage/v12b_native/gate_job_body_v2_1_native.sh"),
]


def sub(t):
    for a, b in SUBS:
        t = t.replace(a, b)
    return t


def swap(lst, pred, new_fn, name, drop=False):
    hits = [i for i, (o, n) in enumerate(lst) if pred(o, n)]
    if len(hits) != 1:
        raise SystemExit(f"{name}: {len(hits)} matching replacement pairs (need 1)")
    i = hits[0]
    if drop:
        del lst[i]
    else:
        lst[i] = (lst[i][0], new_fn(lst[i][0], lst[i][1]))


RO = [(o, sub(n)) for o, n in RO]
SH = [(o, sub(n)) for o, n in SH]

# ---- V5.2 rule 6 stays: drop the primary's two read-out bypasses (e58af63c is no reference arm)
_byp = [i for i, (o, n) in enumerate(RO)
        if o.startswith("    if a.candidate_sha in REF_SHA.values() and not (a.reference_test or a.constructed_test):\n")]
if len(_byp) != 2:
    raise SystemExit(f"rule-6 bypasses: {len(_byp)} pairs (need 2)")
RO = [p for i, p in enumerate(RO) if i not in _byp]

# ---- the shell: keep the frozen reference refusal, then accept only this label with this sha
swap(SH, lambda o, n: o.startswith('case "${CSHA}" in  # V5.2 rule 6'),
     lambda o, n: o + "".join(l + "\n" for l in n.splitlines() if not l.startswith("# S3NN_NATIVE_BINDING_RULING (1): this derived shell reads one candidate, the ruled exception")),
     "rule-6 case")

# ---- the read-out: the claim subject as a constant
swap(RO, lambda o, n: o == 'B1P_NAMES = ("lr2e-6_primary", "lr2e-6_secondary", "lr1e-5_primary", "lr1e-5_secondary")\n',
     lambda o, n: n.replace("NATIVE_SWITCH_KEYS = ",
                            "# S3NN_NATIVE_CLAIM_RULING: the subject every claim sentence of this candidate uses\n"
                            "S3NN_SUBJECT = (\"a Spatial-V2 checkpoint trained and read on the backbone's native input layout (N3, weights \"\n"
                            "                f\"{NATIVE_SHA[:16]}...; the second candidate read on R1-dev, read after the first candidate's verdict \"\n"
                            "                f\"(v12b_native, outcome 3, do not seal) was known)\")\n"
                            "NATIVE_SHARDS_WANT = None   # S3NN_NATIVE_BINDING_RULING (4): the shard count the registration note records\n"
                            "NATIVE_SWITCH_KEYS = ", 1),
     "constants")

# ---- the read-out: 1S wording with this subject; never the geometry sentence itself, only its conditions
swap(RO, lambda o, n: "the geometry stages, as trained, improve question answering on R1-dev\")\n" in o,
     None, "1S wording (primary's form)", drop=True)
RO.append(('            print("- Claim wording (V2.5): Spatial-V2 beats a plain fine-tune of its backbone on the same QA rows on R1-dev ("\n'
           '                  + "; ".join(parts) + "); the geometry stages, as trained, improve question answering on R1-dev")\n',
           '            if native_ok(a):   # S3NN_NATIVE_CLAIM_RULING: no geometry sentence from this tool\n'
           '                print(f"- Claim wording (V2.5, S3NN_NATIVE_CLAIM_RULING), on R1-dev: {S3NN_SUBJECT}, trained on the same QA "\n'
           '                      "rows as the matched control, is above that plain fine-tune of its backbone on R1-dev ("\n'
           '                      + "; ".join(parts) + "); on R0-dev room size alone contributed most of its screen difference "\n'
           '                      "against the control (+12.24 on 98 items), and this outcome holds with and without room size (V2.7)")\n'
           '                print("- Geometry sentence (S3NN_NATIVE_CLAIM_RULING): \'the geometry stages, as trained, improve question "\n'
           '                      "answering on R1-dev\' is NOT printed by this tool. It is available only if, besides this BEATS, N3\'s native "\n'
           '                      "slot-shuffle drop is >= 1.0 pp and its wrong-scene loss is >= 1.0 macro on R0-dev, each with item and "\n'
           '                      "scene-clustered 95% intervals excluding 0 (reports/design_qa_native_retrain.md section 3; that wrong-scene "\n'
           '                      "protocol is the design\'s, not GATE_V3.md V2.8\'s D-WS, so neither supports a sentence that the answers "\n'
           '                      "use the geometry pathway); the orchestrator decides it from those two diagnostics, which change no outcome")\n'
           '            else:\n'
           '                print("- Claim wording (V2.5): Spatial-V2 beats a plain fine-tune of its backbone on the same QA rows on R1-dev ("\n'
           '                      + "; ".join(parts) + "); the geometry stages, as trained, improve question answering on R1-dev")\n'))

# ---- the read-out: 1W wording with this subject (anchor is frozen text found once)
RO.append(("            print(f\"- Claim wording (V2.5): {t4v_wording('MATCHES', [x for v in lows.values() for x in v])}\")\n",
           "            if native_ok(a):   # S3NN_NATIVE_CLAIM_RULING\n"
           "                print(f\"- Claim wording (V2.5, S3NN_NATIVE_CLAIM_RULING), on R1-dev: {S3NN_SUBJECT} is \"\n"
           "                      f\"{t4v_wording('MATCHES', [x for v in lows.values() for x in v])}, the matched control being a plain QA \"\n"
           "                      f\"fine-tune of its backbone on the same rows (room-level bounds), on R1-dev; on R0-dev room size alone \"\n"
           "                      f\"contributed most of its screen difference against the control (+12.24 on 98 items), and the gate counted \"\n"
           "                      f\"the less favourable of its results with and without room size (V2.7); no sentence that the geometry \"\n"
           "                      f\"improves question answering or that the answers use the geometry pathway (V2.5, V2.8)\")\n"
           "            else:\n"
           "                print(f\"- Claim wording (V2.5): {t4v_wording('MATCHES', [x for v in lows.values() for x in v])}\")\n"))

# ---- the read-out: the disclosure for every outcome (QA and no-QA paths)
DISCLOSE_FN = (
    '\n\ndef print_s3nn_disclosure():\n'
    '    """S3NN_NATIVE_BINDING_RULING; S3NN_NATIVE_CLAIM_RULING: printed beside every outcome of this candidate."""\n'
    '    print("- Second candidate (S3NN_NATIVE_BINDING_RULING): this candidate is the second one registered for R1-dev in this "\n'
    '          "campaign. The first, v12b_native (v1.2b weights read with the native layout), got outcome 3, do not seal, on "\n'
    '          "2026-12-03 (logs/v12b_native/verdict_v3n_v12b_native/20261203T063657Z/verdict.md); its verdict and its "\n'
    '          "per-family R1-dev numbers were known while this checkpoint was trained and when it was screened on R0-dev. Its "\n'
    '          "recipe and its R0-dev screen were fixed before that verdict (reports/design_qa_native_retrain.md section 3); "\n'
    '          "N3_WEAK_CLAIM_SCREEN_RULING was written after it. Every threshold of GATE_V3.md is unchanged. Over two reads, a "\n'
    '          "candidate that truly ties the control shows BEATS on at least one with nominal probability at most about 0.05.")\n'
    '    print(f"- Inference configuration: trained on the backbone\'s native input layout and read through the bundle reader "\n'
    '          f"with the same layout (evaluator build {NATIVE_CODE_SHA[:16]}..., {NATIVE_SWITCHES}); the bundle\'s declared "\n'
    '          f"vis_layout is not read by that build, the switches carry the layout")\n'
    '    print("- Two readers: the difference against the control is measured between two readers (this bundle reader; the "\n'
    '          "control\'s HF native reader), whose residual on the control\'s own weights was +0.19 [-0.17, +0.57] macro on "\n'
    '          "R0-dev (F5 r1)")\n'
    '    print("- Slot use: the R0-dev screen used the gate\'s 1,000-item slot subset as a pass filter (N3_SLOT), so the "\n'
    '          "official slot attempt is not independent of this candidate\'s selection")\n'
    '    print("- Room size on R0-dev: room size alone contributed most of the screen\'s +1.56 macro difference against the "\n'
    '          "control (+12.24 on its 98 items); the gate counts the less favourable of its results with and without room "\n'
    '          "size (V2.7)")\n'
)
swap(RO, lambda o, n: o == '\n\ndef main():\n',
     lambda o, n: n.replace('\n\ndef native_ok(a):\n', DISCLOSE_FN + '\n\ndef native_ok(a):\n', 1), "disclosure function")
swap(RO, lambda o, n: o == '    if t4v not in T4V_RANK:\n        print(f"- T4(v) detail: {t4v_why}")\n',
     lambda o, n: ('    if native_ok(a):   # S3NN_NATIVE_BINDING_RULING; S3NN_NATIVE_CLAIM_RULING (every outcome)\n'
                   '        print_s3nn_disclosure()\n'
                   + o),
     "disclosure")
RO.append(('        print(f"OUTCOME: {tag}PENDING (QA checks unavailable: {a.no_qa}; T4(iii)={v3[0]} T4(iv)={v4[0]}). Fetch or repair the "\n'
           '              f"R1-dev predictions and print the verdict again; a completed R1-dev evaluation is never repeated (V5.2).")\n',
           '        print(f"OUTCOME: {tag}PENDING (QA checks unavailable: {a.no_qa}; T4(iii)={v3[0]} T4(iv)={v4[0]}). Fetch or repair the "\n'
           '              f"R1-dev predictions and print the verdict again; a completed R1-dev evaluation is never repeated (V5.2).")\n'
           '    if native_ok(a):   # S3NN_NATIVE_BINDING_RULING: the disclosure on the no-QA path too\n'
           '        print_s3nn_disclosure()\n'))

# ---- the shell: the title line names the second candidate; disclosure beside the candidate line
swap(SH, lambda o, n: o == '  echo "# Gate v3 verdict: ${LABEL} (',
     lambda o, n: '  echo "# Gate v3 verdict (v3s, S3NN_NATIVE_BINDING_RULING): ${LABEL} [second candidate read on R1-dev; trained and read on the native input layout] (',
     "title")
swap(SH, lambda o, n: o.startswith('  echo "- candidate: registered attempt ${CATT:-?} at ${CREG:-?}; tar ${CTAR:-none}; attestation ${ATTEST}"\n'),
     lambda o, n: n + ('  echo "- disclosure (S3NN_NATIVE_BINDING_RULING): the second candidate read on R1-dev; the first (v12b_native) got outcome 3 on 2026-12-03 and its verdict and per-family R1-dev numbers were known while this checkpoint was trained and screened; every GATE_V3.md threshold unchanged"\n'
                       '  echo "- note: the R0-dev screen used the gate' + "'" + 's slot subset as a pass filter (N3_SLOT); the official slot attempt below is not independent of that selection"\n'),
     "disclosure lines")

# ---- the shell: a slot attempt counts only if it was reserved after the ruling line
swap(SH, lambda o, n: o.startswith('    if [ "${SC}" != CONSISTENT ]; then echo "- slot attempt ${i} (${sl}): INVALID (summary ${SC}'),
     lambda o, n: n.replace('    slot_job_events "${sl}" "${NJ}" "${D}/slot_attempt${i}_job_events.txt" "${CS}"\n',
                            '    RSV=$(head -n 1 "${SLEDGER}/sha_${CSHA:0:16}__slot/attempt${i}/ATTEMPT" 2>/dev/null | awk \'{print $1" "$2" "$3}\')\n'
                            '    rsv_t=$( [ -n "${RSV}" ] && date -d "${RSV}" +%s 2>/dev/null || true)\n'
                            '    if [ -z "${rsv_t}" ] || [ -z "${NRULE_T}" ] || [ "${rsv_t}" -le "${NRULE_T}" ]; then echo "- slot attempt ${i} (${sl}): INVALID (reserved at ${RSV:-unknown}, not after the S3NN_NATIVE_BINDING_RULING line; S3NN_NATIVE_BINDING_RULING (2))"; continue; fi\n'
                            '    slot_job_events "${sl}" "${NJ}" "${D}/slot_attempt${i}_job_events.txt" "${CS}"\n', 1)
     if n.count('    slot_job_events "${sl}" "${NJ}" "${D}/slot_attempt${i}_job_events.txt" "${CS}"\n') == 1 else (_ for _ in ()).throw(SystemExit("slot anchor")),
     "slot reservation after the ruling")

# ---- the shell: a geometry attempt counts only if it is the launcher-recorded job for its ledger label
SH.append(('    if [ -z "${CG}" ] || [ -z "${VG}" ] || [ "${REFOK}" = 0 ]; then echo "T4(iii) attempt ${i} (${gl}): PENDING (candidate ${CG:-missing}, v1.1 ${VG:-missing}, references pinned ${REFOK})"; continue; fi\n',
           '    if [ -z "${CG}" ] || [ -z "${VG}" ] || [ "${REFOK}" = 0 ]; then echo "T4(iii) attempt ${i} (${gl}): PENDING (candidate ${CG:-missing}, v1.1 ${VG:-missing}, references pinned ${REFOK})"; continue; fi\n'
           '    GP=$("${PY}" -B -I -c \'import json,sys\nd=json.load(open(sys.argv[1])); lab=sys.argv[2]; j=str(d.get("job"))\nrows=[l.split() for l in open(sys.argv[3]).read().splitlines()]\nok=d.get("label")==lab and d.get("body")=="gate_job_body_v2_1" and j.isdigit() and sum(1 for r in rows if len(r)>=3 and r[1]==lab and r[2]=="geom")==1 and any(len(r)>=3 and r[0]==j and r[1]==lab and r[2]=="geom" for r in rows)\nprint("BOUND" if ok else "UNBOUND")\' "${CG}/geom_summary.json" "${gl}" "${GWATCH}" 2>/dev/null || echo UNREADABLE)\n'
           '    if [ "${GP}" != BOUND ]; then echo "- geometry attempt ${i} (${gl}): INVALID (${GP}: its summary\'s label, body or job is not the v2.1 geometry job the frozen launcher recorded for this ledger label in logs/gate_v2/watch_jobs_v2_1.txt; S3NN_NATIVE_BINDING_RULING (3))"; continue; fi\n'))
swap(SH, lambda o, n: o.startswith('if [ -n "${LOCAL}" ]; then ACCEPT="${GATE_V3_ACCEPT:-${ACCEPT}}"'),
     lambda o, n: n + ('GWATCH="${WS}/logs/gate_v2/watch_jobs_v2_1.txt"; CONFIRM="${WS}/logs/n3_gate/status.txt"\n'
                       'if [ -n "${LOCAL}" ]; then LEDGER="${GATE_V3S_GEOM_LEDGER:-${LEDGER}}"; GWATCH="${GATE_V3S_GEOM_WATCH:-${GWATCH}}"; '
                       'CONFIRM="${GATE_V3S_CONFIRM_FILE:-${CONFIRM}}"; fi   # tests only (local mirror, never a verdict)\n'),
     "local overrides")
# ---- the shell: attempt 1's prefixes are the ruled ones; CANDIDATE_CONFIRMED s3nn_native predates attempt 1's registration
swap(SH, lambda o, n: o == '  elif [ "${tr}" -le "${tf}" ]; then add_notv "candidate read registered before GATE_FIXED"; fi\n',
     lambda o, n: n.replace("  t1=$( [ -n \"${R1REG}\" ] && date -d \"${R1REG}\" +%s 2>/dev/null || true)\n",
                            "  t1=$( [ -n \"${R1REG}\" ] && date -d \"${R1REG}\" +%s 2>/dev/null || true)\n"
                            "  R1PRE=$(awk -F'\\t' -v a=\"candidate:${CSHA:0:16}\" '$1 == a && $2 == \"1\" {print $3 \"|\" $4; exit}' \"${ATT}\" 2>/dev/null || true)\n"
                            "  if [ \"${R1PRE}\" != \"${NATIVE_PRE}|${NATIVE_LIVE}\" ]; then NATIVE_BAD=1; add_notv \"attempt 1's registered prefixes are not the ruled ones\"; fi\n"
                            "  CF_T=$(grep -E '^[0-9-]+ [0-9:]+ E[SD]T CANDIDATE_CONFIRMED s3nn_native( |$)' \"${CONFIRM}\" 2>/dev/null | head -n 1 | cut -c1-23 || true)\n"
                            "  cf=$( [ -n \"${CF_T}\" ] && date -d \"${CF_T}\" +%s 2>/dev/null || true)\n"
                            "  if [ -z \"${cf}\" ] || [ -z \"${t1}\" ] || [ \"${cf}\" -ge \"${t1}\" ]; then\n"
                            "    NATIVE_BAD=1; add_notv \"CANDIDATE_CONFIRMED s3nn_native does not predate the candidate's registration (S3NN_NATIVE_BINDING_RULING (5))\"\n"
                            "  fi\n", 1)
     if n.count("  t1=$( [ -n \"${R1REG}\" ] && date -d \"${R1REG}\" +%s 2>/dev/null || true)\n") == 1 else (_ for _ in ()).throw(SystemExit("t1 anchor")),
     "attempt-1 prefixes, authorization event")
# ---- the read-out: this sha is read only in the ruled mode
for second in ('        raise SystemExit("the candidate sha is a reference arm\'s; it can be read only with --reference-test (V5.2 rule 6)")\n',
               '        raise SystemExit("the candidate sha is a reference arm\'s (v1.1, B0, v1.2b or B1\'); it can be read only with "\n'):
    first = '    if a.candidate_sha in REF_SHA.values() and not (a.reference_test or a.constructed_test):\n'
    RO.append((first + second,
               '    if a.candidate_sha == NATIVE_SHA and not native_ok(a) and not (a.reference_test or a.constructed_test):   # S3NN_NATIVE_BINDING_RULING\n'
               '        raise SystemExit("s3nn_native (e58af63c) is read only by gate_verdict_v3s.sh: label s3nn_native with --native-ruled")\n'
               + first + second))
RO.append(('            print(f"  - slot-shuffle drop {dc:+.2f} pp: {\'at least\' if round(dc, 9) >= 1.0 else \'below\'} 1.0 pp (reported, not "\n'
           '                  f"gated; with the wrong-scene diagnostic D-WS it is what a sentence that the answers use the geometry pathway needs)")\n',
           '            if native_ok(a):   # S3NN_NATIVE_CLAIM_RULING\n'
           '                print(f"  - slot-shuffle drop {dc:+.2f} pp: {\'at least\' if round(dc, 9) >= 1.0 else \'below\'} 1.0 pp (reported, not "\n'
           '                      f"gated; a geometry sentence also needs its item and scene-clustered intervals to exclude 0 and N3\'s "\n'
           '                      f"wrong-scene loss >= 1.0 macro with intervals excluding 0, S3NN_NATIVE_CLAIM_RULING; this tool decides neither)")\n'
           '            else:\n'
           '                print(f"  - slot-shuffle drop {dc:+.2f} pp: {\'at least\' if round(dc, 9) >= 1.0 else \'below\'} 1.0 pp (reported, not "\n'
           '                      f"gated; with the wrong-scene diagnostic D-WS it is what a sentence that the answers use the geometry pathway needs)")\n'))
RO.append(('        print(f"OUTCOME: {tag}{row} {name}: {cond} ({why})\\n{act_label}: {act}")\n',
           '        print(f"OUTCOME: {tag}{row} {name}: {cond} ({why})\\n{act_label}: {act}")\n'
           '        if native_ok(a) and row in ("1S", "1W"):   # S3NN_NATIVE_CLAIM_RULING\n'
           '            print("- Scope (S3NN_NATIVE_CLAIM_RULING): the claim words in the action above are replaced by the wording "\n'
           '                  "below, which names this checkpoint and its layout; any sentence citing this verdict states that it is "\n'
           '                  "the second candidate read on R1-dev, after the first one\'s verdict was known")\n'))

# ---- cross-check pass 1 (Codex gpt-6.2-astra, 13:41-13:52 EST; stage/n3_gate/codex_read/final_v1.md)
# finding 2: the receipts' shard count must equal the count the registration note of the counted attempt records ("<n> shard(s)")
RO.append(("        n_sh = len(listed)\n",
           "        n_sh = len(listed)\n"
           "        if want_bkw is not None and n_sh != NATIVE_SHARDS_WANT:   # S3NN_NATIVE_BINDING_RULING (4)\n"
           "            raise ValueError(f\"{uri}: {n_sh} shard receipts, not the {NATIVE_SHARDS_WANT} shard(s) the registration note records\")\n"))
swap(RO, lambda o, n: 'ap.add_argument("--native-ruled", action="store_true",' in n and 'ap.add_argument("--native-shards"' not in n,
     lambda o, n: n.replace('    ap.add_argument("--native-ruled", action="store_true",',
                            '    ap.add_argument("--native-shards", type=int, default=None,\n'
                            '                    help="set only by gate_verdict_v3s.sh: the shard count the counted attempt\'s registration note records")\n'
                            '    ap.add_argument("--native-ruled", action="store_true",', 1),
     "native-shards argument")
RO.append(("    a = ap.parse_args()\n",
           "    a = ap.parse_args()\n"
           "    global NATIVE_SHARDS_WANT\n"
           "    NATIVE_SHARDS_WANT = a.native_shards   # S3NN_NATIVE_BINDING_RULING (4)\n"))
SH.append(('[ -n "${CTAR}" ] && QA+=(--candidate-tar "${CTAR}" --candidate-uri "${SEL_URI%/}" --attestation-registered-sha "${CATTEST:-none}")\n',
           '[ -n "${CTAR}" ] && QA+=(--candidate-tar "${CTAR}" --candidate-uri "${SEL_URI%/}" --attestation-registered-sha "${CATTEST:-none}")\n'
           'NSH_REG=$(awk -F\'\\t\' -v a="candidate:${CSHA:0:16}" -v n="${SEL_ATT}" \'$1 == a && $2 == n {print $6; exit}\' "${ATT}" 2>/dev/null | grep -oE \'(^|[ ,;(])[0-9]+ shard\\(s\\)\' | grep -oE \'[0-9]+\' | head -n 1 || true)\n'
           'NSH_A1=$(awk -F\'\\t\' -v a="candidate:${CSHA:0:16}" \'$1 == a && $2 == "1" {print $6; exit}\' "${ATT}" 2>/dev/null | grep -oE \'(^|[ ,;(])[0-9]+ shard\\(s\\)\' | grep -oE \'[0-9]+\' | head -n 1 || true)\n'
           'if [ -n "${CTAR}" ] && [ "${SEL_ATT}" = 2 ] && [ "${NSH_A1}" != "${NSH_REG}" ]; then   # V5.2 rule 2: the re-run is unchanged, so its form is attempt 1\'s\n'
           '  NOTES+=("candidate: attempt 2 records ${NSH_REG:-no} shard(s), attempt 1 ${NSH_A1:-no} (V5.2 rule 2: an unchanged re-run)"); CTAR=""; add_notv "the re-run is not in attempt 1\'s form"\n'
           'fi\n'
           'if [ -n "${CTAR}" ] && [ -n "${NSH_REG}" ]; then QA+=(--native-shards "${NSH_REG}"); fi   # S3NN_NATIVE_BINDING_RULING (4); absent: the read-out refuses\n'
           '[ -n "${CTAR}" ] && echo "- candidate: registration note records ${NSH_REG:-no} shard(s) (S3NN_NATIVE_BINDING_RULING (4))" >> "${D}/notes"\n'))
# finding 1: the claim ruling exists once and predates the registration; the binding ruling precedes the confirmation
swap(SH, lambda o, n: o == '  elif [ "${tr}" -le "${tf}" ]; then add_notv "candidate read registered before GATE_FIXED"; fi\n',
     lambda o, n: n.replace('    NATIVE_BAD=1; add_notv "CANDIDATE_CONFIRMED s3nn_native does not predate the candidate\'s registration (S3NN_NATIVE_BINDING_RULING (5))"\n  fi\n',
                            '    NATIVE_BAD=1; add_notv "CANDIDATE_CONFIRMED s3nn_native does not predate the candidate\'s registration (S3NN_NATIVE_BINDING_RULING (5))"\n  fi\n'
                            '  if [ -z "${cf}" ] || [ -z "${NRULE_T}" ] || [ "${NRULE_T}" -ge "${cf}" ]; then\n'
                            '    NATIVE_BAD=1; add_notv "CANDIDATE_CONFIRMED s3nn_native is not after the S3NN_NATIVE_BINDING_RULING line (S3NN_NATIVE_BINDING_RULING (5))"\n  fi\n'
                            '  NCL=$(grep -cE \'^[0-9-]+ [0-9:]+ E[SD]T S3NN_NATIVE_CLAIM_RULING \' "${RULINGS}" 2>/dev/null || true)\n'
                            '  CL_T=$(grep -E \'^[0-9-]+ [0-9:]+ E[SD]T S3NN_NATIVE_CLAIM_RULING \' "${RULINGS}" 2>/dev/null | head -n 1 | cut -c1-23 || true)\n'
                            '  cl=$( [ -n "${CL_T}" ] && date -d "${CL_T}" +%s 2>/dev/null || true)\n'
                            '  if [ "${NCL}" != 1 ] || [ -z "${cl}" ] || [ -z "${t1}" ] || [ "${cl}" -ge "${t1}" ]; then\n'
                            '    NATIVE_BAD=1; add_notv "exactly one S3NN_NATIVE_CLAIM_RULING line, written before the candidate\'s registration, is needed (S3NN_NATIVE_BINDING_RULING (5))"\n  fi\n', 1)
     if n.count('    NATIVE_BAD=1; add_notv "CANDIDATE_CONFIRMED s3nn_native does not predate the candidate\'s registration (S3NN_NATIVE_BINDING_RULING (5))"\n  fi\n') == 1 else (_ for _ in ()).throw(SystemExit("confirm anchor")),
     "claim ruling and confirmation order")


# finding 2 (job id): the job log that carries DONE is the job this lane's wrapper submitted for the registered prefix, as its
# anchored "CANDIDATE_SUBMITTED s3nn_native <id> HELD ... result <prefix>;" status line records
swap(SH, lambda o, n: "      CODE_STATE=ok\n" in n and "code tar pinned and verified" in n,
     lambda o, n: n.replace('    if [ "${donel}" = 1 ] && [ "${outl}" = 1 ] && [ "${pinl}" = 1 ] && [ "${errl}" = 1 ] && [ "${errs}" = 1 ] && [ "${allc}" = 2 ]; then\n',
                            '    SUBID=$(grep -E \'^[0-9-]+ [0-9:]+ E[SD]T CANDIDATE_SUBMITTED s3nn_native [0-9]+ HELD \' "${CONFIRM}" 2>/dev/null | grep -F -- " result ${2%/};" | awk \'{print $6}\' | sort -u || true)\n'
                            '    if [ "${SUBID}" != "${id}" ]; then CODE_STATE="job_${id} is not the job this lane submitted for ${2%/} (CANDIDATE_SUBMITTED: ${SUBID:-none}; S3NN_NATIVE_BINDING_RULING (4))"; continue; fi\n'
                            '    if [ "${donel}" = 1 ] && [ "${outl}" = 1 ] && [ "${pinl}" = 1 ] && [ "${errl}" = 1 ] && [ "${errs}" = 1 ] && [ "${allc}" = 2 ]; then\n', 1)
     if n.count('    if [ "${donel}" = 1 ] && [ "${outl}" = 1 ] && [ "${pinl}" = 1 ] && [ "${errl}" = 1 ] && [ "${errs}" = 1 ] && [ "${allc}" = 2 ]; then\n') == 1 else (_ for _ in ()).throw(SystemExit("code_staging anchor")),
     "job id bound to CANDIDATE_SUBMITTED")

def build(src_name, out_name, repl, v3n_name, v3m_name):
    s = GV / src_name
    rb = s.read_bytes()
    if hashlib.sha256(rb).hexdigest() != PIN[src_name]:
        raise SystemExit(f"{s} is not the frozen file {PIN[src_name][:16]}")
    old = rb.decode()
    new = apply(old, repl, src_name)
    probe = new.replace("/v12b_native_20261202/code/", "/CODE_DIR/").replace("stage/v12b_native/gate_job_body_v2_1_native.sh", "SLOT_BODY").replace("logs/v12b_native/verdict_v3n_v12b_native/20261203T063657Z/verdict.md", "FIRST_VERDICT")
    for bad in ("V12B_NATIVE", "v3n", "V3N", "merge05", "MERGE05"):
        if bad in probe:
            raise SystemExit(f"{out_name}: {bad!r} left in the derived text")
    if new.count(V12B_SHA) != old.count(V12B_SHA):
        raise SystemExit(f"{out_name}: unexpected count of the v1.2b sha ({new.count(V12B_SHA)} vs {old.count(V12B_SHA)})")
    (OUT / out_name).write_text(new)
    d1 = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"stage/gate_v3/{src_name}",
                                      f"stage/n3_gate/gate_v3s/{out_name}"))
    (OUT / f"{out_name}.vs_frozen.diff").write_text(d1)
    vn = (WS / "stage/v12b_native/gate_v3n" / v3n_name).read_text()
    d2 = "".join(difflib.unified_diff(vn.splitlines(True), new.splitlines(True), f"stage/v12b_native/gate_v3n/{v3n_name}",
                                      f"stage/n3_gate/gate_v3s/{out_name}"))
    (OUT / f"{out_name}.vs_v3n.diff").write_text(d2)
    vm = (WS / "stage/merge05_native/gate_v3m" / v3m_name).read_text()
    d3 = "".join(difflib.unified_diff(vm.splitlines(True), new.splitlines(True), f"stage/merge05_native/gate_v3m/{v3m_name}",
                                      f"stage/n3_gate/gate_v3s/{out_name}"))
    (OUT / f"{out_name}.vs_v3m.diff").write_text(d3)
    cnt = lambda d: sum(1 for l in d.splitlines() if l[:1] in "+-" and l[:3] not in ("+++", "---"))
    print(f"{out_name} sha256 {hashlib.sha256(new.encode()).hexdigest()} ({len(repl)} replacements; {cnt(d1)} lines vs frozen, "
          f"{cnt(d2)} vs gate_v3n, {cnt(d3)} vs gate_v3m)")


OUT.mkdir(parents=True, exist_ok=True)
build("gate_readout_v3.py", "gate_readout_v3s.py", RO, "gate_readout_v3n.py", "gate_readout_v3m.py")
build("gate_verdict_v3.sh", "gate_verdict_v3s.sh", SH, "gate_verdict_v3n.sh", "gate_verdict_v3m.sh")
