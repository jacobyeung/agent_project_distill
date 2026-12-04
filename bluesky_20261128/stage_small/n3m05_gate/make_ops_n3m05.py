"""Derive n3m05's operation scripts from the second candidate's (stage/n3_gate/, lane n3_to_gate; read only, pinned below).

usage: python3 -B make_ops_n3m05.py   (writes under stage/n3m05_gate/, each with a .vs_n3.diff)

Identity substitutions only (label, sha, bundle, prefixes, ledgers, status file, tool manifest, job names, script names),
plus three additions, each asserted:
  - every helper that reserves, registers or submits also requires the user's decision line: exactly one anchored
    USER_THIRD_LOOK_RULING line in logs/gate_v3/rulings.txt naming this weights sha256, earlier than the binding ruling,
    which must name that line's sha256 ("user decision line sha256 <hex>");
  - the R1-dev wrapper's development precondition is N3M05_SLOT in logs/n3m05_read/status.txt (N3's was N3_SLOT);
  - the slot finisher compares the clean answers with n3m05's own R0-dev reading (job 180152) and prints N3M05_SLOT,
    N3's official 1.20, v12b_native's 1.06 and v1.2b's 1.78 beside the result.
The geometry dry-run pair (geom_dry/) is a copy of the frozen stage/gate_v2/{dryrun_check_v2_1.sh, submit_gate_v2_1.sh} whose
only changes are the log and job-script directories (logs/n3m05_gate/geom_dry/) and a refusal of anything but DRY=1: the
official geometry attempt itself is submitted by the frozen stage/gate_v2/run_gate_jobs_v2_1.sh unchanged (GATE_V3.md V3.4).
"""
import difflib
import hashlib
from pathlib import Path

WS = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
N3G, OUT = WS / "stage/n3_gate", WS / "stage/n3m05_gate"
N3 = "e58af63c1efccd3ec880a541c1e109102a2cfb368a2401cbc31406c42b35c428"
M05 = "3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129"
FILES = {  # n3_gate source -> n3m05_gate target
    "r1dev/submit_candidate_held_n3.sh": "r1dev/submit_candidate_held_n3m05.sh",
    "r1dev/await_then_submit_n3.sh": "r1dev/await_then_submit_n3m05.sh",
    "r1dev/watch_candidate_n3.sh": "r1dev/watch_candidate_n3m05.sh",
    "submit_slot_n3.sh": "submit_slot_n3m05.sh",
    "run_slot_n3.sh": "run_slot_n3m05.sh",
    "dryrun_check_n3.sh": "dryrun_check_n3m05.sh",
    "await_ruling_then_slot_n3.sh": "await_ruling_then_slot_n3m05.sh",
    "finish_slot_n3.sh": "finish_slot_n3m05.sh",
    "finish_geom_official.sh": "finish_geom_official_n3m05.sh",
}
PINS = {}   # filled from the files as read now and printed, so a later change of a source is visible in the output


def sha(b):
    return hashlib.sha256(b).hexdigest()


SUBS = [
    ("f5_layout_20261202/s3_v12nn_native/consolidated_bundle", "diag_dir_medium_20261203/merge_n3/n3m05/consolidated_bundle"),
    ("s3nn_native_e58af63c", "n3m05_native_3c1d7039"),
    (N3, M05), ("e58af63c1efccd3e", "3c1d7039b7b02621"), ("e58af63c", "3c1d7039"),
    ("S3NN_NATIVE_BINDING_RULING", "N3M05_NATIVE_BINDING_RULING"), ("S3NN_NATIVE_CLAIM_RULING", "N3M05_NATIVE_CLAIM_RULING"),
    ("s3nn_native_slot_a1", "n3m05_native_slot_a1"), ("s3nn_native", "n3m05_native"), ("s3nn_e58af63c", "n3m05_3c1d7039"),
    ("a15_r1_s3nn_", "a15_r1_n3m05_"), ("a15_n3_slot_", "a15_n3m05_slot_"), ("grep a15_n3 ", "grep a15_n3m05 "),
    ("n3_gate_diag", "n3m05_gate_diag"),
    ("stage/n3_gate/gate_v3s/FROZEN_MANIFEST_V3S.sha256", "stage/n3m05_gate/gate_v3t/FROZEN_MANIFEST_V3T.sha256"),
    ("FROZEN_MANIFEST_V3S", "FROZEN_MANIFEST_V3T"), ("gate_v3s", "gate_v3t"), ("v3s", "v3t"),
    ("stage/n3_gate", "stage/n3m05_gate"), ("logs/n3_gate", "logs/n3m05_gate"),
    ("finish_geom_official.sh", "finish_geom_official_n3m05.sh"),
    ("_n3.sh", "_n3m05.sh"), ("n3_to_gate", "n3m05_gate_prep"),
]
USER_SH = r'''# USER_THIRD_LOOK_RULING (lane n3m05_gate_prep): exactly one user decision line naming this sha, earlier than the binding
# ruling, which names that line's sha256; nothing is reserved, registered or submitted without it
ULINES=$( (grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} E[SD]T USER_THIRD_LOOK_RULING ' "${WS}/logs/gate_v3/rulings.txt" 2>/dev/null || true) | (grep -E "authorises one third R1-dev reading, of n3m05 weights sha256 3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129, under GATE_V3\.md unchanged\$" || true) )
UBIND=$(grep -E '^[0-9-]+ [0-9:]+ E[SD]T N3M05_NATIVE_BINDING_RULING ' "${WS}/logs/gate_v3/rulings.txt" 2>/dev/null || true)
UALL=$( (grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} E[SD]T USER_THIRD_LOOK_RULING ' "${WS}/logs/gate_v3/rulings.txt" 2>/dev/null || true) | grep -cF 3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129 || true)
if [ "$(printf '%s' "${ULINES}" | grep -c . || true)" != 1 ] || [ "${UALL}" != 1 ]; then USER_OK="no single, uncontradicted, affirmative USER_THIRD_LOOK_RULING line for 3c1d7039b7b02621"
elif [ "$(printf '%s' "${UBIND}" | grep -c . || true)" != 1 ]; then USER_OK="not exactly one N3M05_NATIVE_BINDING_RULING line"
elif [ -n "${RL:-}" ] && [ "${UBIND}" != "${RL}" ]; then USER_OK="the N3M05_NATIVE_BINDING_RULING line is not the one approved above"
elif ! grep -qF -- "user decision line sha256 $(printf '%s' "${ULINES}" | sha256sum | cut -c1-64))" <<< "${UBIND}"; then USER_OK="the N3M05_NATIVE_BINDING_RULING line does not name the USER_THIRD_LOOK_RULING line's sha256"
elif ! [ "$(date -d "${ULINES:0:23}" +%s 2>/dev/null || echo 9999999999)" -lt "$(date -d "${UBIND:0:23}" +%s 2>/dev/null || echo 0)" ]; then USER_OK="the USER_THIRD_LOOK_RULING line does not predate the N3M05_NATIVE_BINDING_RULING line"
elif ! [ "$(date -d "${UBIND:0:23}" +%s 2>/dev/null || echo 9999999999)" -lt "$(date +%s)" ]; then USER_OK="the N3M05_NATIVE_BINDING_RULING line's time is not in the past"
else USER_OK=ok; fi
'''
EXTRA = {
    "r1dev/submit_candidate_held_n3m05.sh": [
        ("# 1a. the claim ruling exists once", USER_SH + '[ "${USER_OK}" = ok ] || die "${USER_OK}; a third R1-dev reading is the user\'s decision"\n'
         "# 1a. the claim ruling exists once", 1),
        ("""grep -qE '^[0-9-]+ [0-9:]+ E[SD]T N3_SLOT ' "${WS}/logs/qa_n3_eval/status.txt" || die "no N3_SLOT line in logs/qa_n3_eval/status.txt (the screen's slot part)\"""",
         """grep -qE '^[0-9-]+ [0-9:]+ E[SD]T N3M05_SLOT PASS ' "${WS}/logs/n3m05_read/status.txt" || die "no N3M05_SLOT PASS line in logs/n3m05_read/status.txt (the development rule's slot clause)\"""", 1),
        ("# 5. registration (GATE_V3.md V5.2 rule 1), then the one held submission\n",
         "# 5. registration (GATE_V3.md V5.2 rule 1), then the one held submission; the user's line and the ruling are checked again first\n"
         + USER_SH + '[ "${USER_OK}" = ok ] || die "${USER_OK} (re-checked before the registration)"\n', 1),
        ("before the registration) and N3_SLOT has been written", "before the registration) and N3M05_SLOT has been written", 1),
        ("(N3; the second candidate read on R1-dev, after v12b_native's verdict): weights 3c1d7039 trained and read on the native input layout,",
         "(merged: language model 0.5 x N3 + 0.5 x the matched control; the third candidate read on R1-dev, after two verdicts; strength 0.5 kept among three on development data; development rule INCONCLUSIVE; USER_THIRD_LOOK_RULING): weights 3c1d7039 read on N3's native input layout,", 1),
    ],
    "submit_slot_n3m05.sh": [
        ("(N3_SLOT is the diagnostic)", "(N3M05_SLOT is the development check)", 1),
        ('if [ "${DRY:-0}" != 1 ]; then\n  [ "${RL_N}" = 1 ]',
         USER_SH + 'if [ "${DRY:-0}" != 1 ]; then\n  [ "${USER_OK}" = ok ] || { echo "FATAL: ${USER_OK}; nothing reserved" >&2; exit 2; }\n  [ "${RL_N}" = 1 ]', 1),
    ],
    "finish_slot_n3m05.sh": [
        ("clean answers compared with N3's own R0-dev reading (job 180064) and v12b_native's (r4); the result line prints N3's diagnostic N3_SLOT,",
         "clean answers compared with n3m05's own R0-dev reading (job 180152) and v12b_native's (r4); the result line prints n3m05's development check N3M05_SLOT, N3's official 1.20,", 1),
        ('R4P="${WS}/logs/qa_n3_eval/readout/n3_r0_180064/x/out/merged_preds.jsonl"   # N3, native layout, R0-dev (job 180064)',
         'R4P="${WS}/stage/n3m05_read/r0dev/r0dev_n3m05_native_180152/x/out/merged_preds.jsonl"   # n3m05, native layout, R0-dev (job 180152)', 1),
        ('"n3_r0dev=${R4P}"', '"n3m05_r0dev=${R4P}"', 1),
        ("""N3D=$(grep -E '^[0-9-]+ [0-9:]+ E[SD]?T N3_SLOT ' "${WS}/logs/qa_n3_eval/status.txt\"""",
         """N3D=$(grep -E '^[0-9-]+ [0-9:]+ E[SD]?T N3M05_SLOT ' "${WS}/logs/n3m05_read/status.txt\"""", 1),
        ("beside: N3 diagnostic N3_SLOT {sys.argv[5]}, v12b_native native 1.06, v1.2b raw prefix 1.78)",
         "beside: n3m05 development check N3M05_SLOT {sys.argv[5]}, N3 official 1.20, v12b_native native 1.06, v1.2b raw prefix 1.78)", 1),
        ("f\"N3 R0-dev {i.get('identical_clean_answers_vs_n3_r0dev')}", "f\"n3m05 R0-dev {i.get('identical_clean_answers_vs_n3m05_r0dev')}", 1),
    ],
}
EXTRA["r1dev/await_then_submit_n3m05.sh"] = [
    ("#   setsid nohup bash stage/n3m05_gate/r1dev/await_then_submit_n3m05.sh > logs/n3m05_gate/r1dev/await.nohup 2>&1 < /dev/null &\n",
     "#   setsid nohup bash stage/n3m05_gate/r1dev/await_then_submit_n3m05.sh [adv4|gen1] > logs/n3m05_gate/r1dev/await.nohup 2>&1 < /dev/null &\n"
     "# (lane n3m05_gate_prep: the form is the first argument, default adv4; gen1 = 1 shard on 1 GPU on general, count limit 5)\n", 1),
    ("set -u\n", 'set -u\nFORM="${1:-adv4}"; case "${FORM}" in adv4) PARTN=advanced; LIM=10;; gen1) PARTN=general; LIM=5;; *) echo "form must be adv4 or gen1" >&2; exit 2;; esac\n', 1),
    ('running submit_candidate_held_n3m05.sh adv4"', 'running submit_candidate_held_n3m05.sh ${FORM}"', 1),
    ('submit_candidate_held_n3m05.sh" adv4 2>&1)', 'submit_candidate_held_n3m05.sh" "${FORM}" 2>&1)', 1),
    ("BLOCKED submit-limit on advanced (10 or more of ours); the watcher (pid $$) registers and submits the held candidate when the count is below 10: bash stage/n3m05_gate/r1dev/submit_candidate_held_n3m05.sh adv4",
     "BLOCKED submit-limit on ${PARTN} (${LIM} or more of ours); the watcher (pid $$) registers and submits the held candidate when the count is below ${LIM}: bash stage/n3m05_gate/r1dev/submit_candidate_held_n3m05.sh ${FORM}", 1),
]
EXTRA["r1dev/watch_candidate_n3m05.sh"] = [
    ('objs=$(timeout 120 "${G}" storage ls "${PRE}/" 2>/dev/null || true); logs=$(timeout 120 "${G}" storage ls "${LIVE}/" 2>/dev/null || true)',
     'lsrc=0; objs=$(timeout 120 "${G}" storage ls "${PRE}/" 2>/dev/null) || lsrc=1; logs=$(timeout 120 "${G}" storage ls "${LIVE}/" 2>/dev/null) || lsrc=1\n'
     '      if [ "${lsrc}" = 1 ]; then st "CANDIDATE_READING_UNKNOWN n3m05_native ${JID} COMPLETED elapsed ${el}, but a GCS listing failed (transport); nothing concluded or opened; the verdict command\'s own fetch decides, and the reading is never re-run for a listing failure"; wl "WATCH_EXIT listing failed"; exit 0; fi', 1),
]
for k in ("await_ruling_then_slot_n3m05.sh",
          "run_slot_n3m05.sh", "dryrun_check_n3m05.sh", "finish_geom_official_n3m05.sh"):
    EXTRA.setdefault(k, [])


def derive(src_rel, dst_rel, text):
    for a, b in SUBS:
        text = text.replace(a, b)
    for a, b, n in EXTRA[dst_rel]:
        if text.count(a) != n:
            raise SystemExit(f"{dst_rel}: anchor found {text.count(a)} times: {a[:80]!r}")
        text = text.replace(a, b)
    probe = text.replace("N3 official 1.20", "").replace("0.5 x N3 + 0.5", "")
    for bad in ("s3nn", "S3NN", "e58af63c", "n3_gate/", "qa_n3_eval", "N3_SLOT", "v3s"):
        if bad in probe:
            i = probe.index(bad)
            raise SystemExit(f"{dst_rel}: {bad!r} left near {probe[max(0, i - 100):i + 60]!r}")
    return text


written = {}
for s, d in FILES.items():
    raw = (N3G / s).read_bytes()
    PINS[s] = sha(raw)
    t = derive(s, d, raw.decode())
    p = OUT / d
    p.parent.mkdir(parents=True, exist_ok=True)
    written[d] = t
# the R1-dev wrapper pins its dry and submit scripts and the attestation: point those pins at this lane's files
w = written["r1dev/submit_candidate_held_n3m05.sh"]
R = OUT / "r1dev"
pins = {"adv4": (sha((R / "r1dev_n3m05_native_3c1d7039_adv4_dry.sh").read_bytes()), sha((R / "r1dev_n3m05_native_3c1d7039_adv4_submit.sh").read_bytes())),
        "gen1": (sha((R / "r1dev_n3m05_native_3c1d7039_gen1_dry.sh").read_bytes()), sha((R / "r1dev_n3m05_native_3c1d7039_gen1_submit.sh").read_bytes()))}
src_w = (N3G / "r1dev/submit_candidate_held_n3.sh").read_text()
import re
old = re.findall(r"DRY_SHA=([0-9a-f]{64}); SUB_SHA=([0-9a-f]{64})", src_w)
assert len(old) == 2
for (od, osb), form in zip(old, ("adv4", "gen1")):
    assert w.count(f"DRY_SHA={od}; SUB_SHA={osb}") == 1
    w = w.replace(f"DRY_SHA={od}; SUB_SHA={osb}", f"DRY_SHA={pins[form][0]}; SUB_SHA={pins[form][1]}")
oatt = re.findall(r"ATT_SHA=([0-9a-f]{64})", src_w)
assert len(oatt) == 1 and w.count(oatt[0]) == 1
w = w.replace(f"ATT_SHA={oatt[0]}", "ATT_SHA=" + sha((OUT / "attestation_n3m05_native.json").read_bytes()))
written["r1dev/submit_candidate_held_n3m05.sh"] = w
for d, t in written.items():
    s = [k for k, v in FILES.items() if v == d][0]
    (OUT / d).write_text(t)
    old_t = (N3G / s).read_text()
    (OUT / f"{d}.vs_n3.diff").write_text("".join(difflib.unified_diff(old_t.splitlines(True), t.splitlines(True), f"stage/n3_gate/{s}", f"stage/n3m05_gate/{d}")))
    print(f"stage/n3m05_gate/{d} sha256 {sha(t.encode())} (from stage/n3_gate/{s} {PINS[s][:16]})")

# geometry dry-run pair: frozen launcher's dry check and submit wrapper, log and job-script directories moved, DRY only
GD = OUT / "geom_dry"; GD.mkdir(exist_ok=True)
for name, subs in (("dryrun_check_v2_1.sh", [('D="${WS}/logs/gate_v2/dryruns_v2_1"', 'D="${WS}/logs/n3m05_gate/geom_dry/dryruns"', 1),
                                              ('DRY=1 bash "${WS}/stage/gate_v2/submit_gate_v2_1.sh"', 'DRY=1 bash "${WS}/stage/n3m05_gate/geom_dry/submit_gate_v2_1_dryonly.sh"', 1)]),
                   ("submit_gate_v2_1.sh", [('JD="${WS}/logs/gate_v2/jobscripts_v2_1"', 'JD="${WS}/logs/n3m05_gate/geom_dry/jobscripts"', 1),
                                            ("set -euo pipefail\n", 'set -euo pipefail\n[ "${DRY:-0}" = 1 ] || { echo "FATAL: dry-run copy (lane n3m05_gate_prep); the official geometry attempt uses stage/gate_v2/run_gate_jobs_v2_1.sh unchanged" >&2; exit 2; }\n', 1)])):
    src = WS / "stage/gate_v2" / name
    t = src.read_text()
    for a, b, n in subs:
        if t.count(a) != n:
            raise SystemExit(f"{name}: anchor {a!r} found {t.count(a)} times")
        t = t.replace(a, b)
    dst = GD / (name if name.startswith("dryrun") else "submit_gate_v2_1_dryonly.sh")
    dst.write_text(t)
    (GD / f"{dst.name}.vs_frozen.diff").write_text("".join(difflib.unified_diff(src.read_text().splitlines(True), t.splitlines(True), f"stage/gate_v2/{name}", f"stage/n3m05_gate/geom_dry/{dst.name}")))
    print(f"stage/n3m05_gate/geom_dry/{dst.name} sha256 {sha(t.encode())} (from stage/gate_v2/{name} {sha(src.read_bytes())[:16]})")
