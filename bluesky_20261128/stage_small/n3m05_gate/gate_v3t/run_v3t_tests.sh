#!/usr/bin/env bash
# Tests of the derived verdict tool gate_v3t for the merged checkpoint n3m05_native (lane spatial_v2_v11/n3m05_gate_prep),
# derived by stage/n3m05_gate/make_gate_v3t.py from stage/n3_gate/gate_v3s/run_v3s_tests.sh (b2325515): identity, ruling tag,
# ledgers, the authorization events (USER_THIRD_LOOK_RULING, CANDIDATE_CONFIRMED n3m05_native), the merged-recipe
# attestation and the disclosure tests are this candidate's; E29-E34 and R11-R12 test the user's decision line and the
# attestation's parents. Every synthetic rulings file starts with a USER_THIRD_LOOK_RULING line 10 minutes before the
# binding ruling, which names that line's sha256 (filled from stage/n3m05_gate/PROPOSED_RULINGS_N3M05.txt line 1).
#   bash stage/n3m05_gate/gate_v3t/run_v3t_tests.sh   -> /tmp/n3m05_gate_$USER/tests_v3t/<UTC>/SUMMARY.md (ALL_TESTS_PASS or SOME_TESTS_FAIL),
#   copied to logs/n3m05_gate/tests_v3t_summaries/<UTC>_SUMMARY.md with a pointer file
# 1. Regression: the frozen gate's unit tests and constructed scenarios, run against gate_readout_v3t.py (path-substituted
#    copies of test_v3_units.py and test_v3_constructed.py; the derived changes are inert unless --native-ruled is given).
# 2. Refusals: the derived shell reads only label n3m05_native with sha 3c1d7039; V5.2 rule 6 stands in shell and read-out;
#    the read-out never reads the candidate from a loose prediction file, nor outside the ruled shell.
# Every synthetic rulings file holds the binding and the claim ruling at one time, every ledger note the true shard count
# ("1 shard(s)"), every confirmation falls after the ruling, and every confirmation file carries the CANDIDATE_SUBMITTED
# line naming the mirror's job and prefix, unless a scenario changes it.
# 3. The derived shell end to end on local mirrors (answer-free ALLZERO files from the frozen make_constructed_v3.py, read
#    into memory; every report is labelled by the local mirror and never a gate verdict). The synthetic ruling line is the
#    proposed ruling text (stage/n3m05_gate/PROPOSED_RULINGS_N3M05.txt) with a time before the registration. E1 is
#    the bound reading; E2-E21 each change one thing (builder_kwargs, staged build, sidecar, ruling line, slot summary without
#    its job log, missing stderr log, late ruling, unruled prefix, v1.2b reference row with switches, 8 views, swapped or
#    appended slot summary, sibling prefix, early retry, old receipts, slot reserved before the ruling, relabelled geometry,
#    late confirmation, attestation for another sha, unruled attempt-1 prefix, no claim ruling, late claim ruling,
#    confirmation before the ruling, a registration note naming another shard count or none, a job log whose job is not
#    the one the lane's CANDIDATE_SUBMITTED line names). A failed binding must label the outcome NOT
#    A GATE VERDICT. No per-item file or sentinel may reach a verdict directory, and no report prints the geometry sentence.
# No GCS, no job. Writes only under the new test directory and the summary copy.
set -uo pipefail
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
GV="${WS}/stage/gate_v3"; GVS="${WS}/stage/n3m05_gate/gate_v3t"
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
UTC="$(date -u +%Y%m%dT%H%M%SZ)"
T="/tmp/n3m05_gate_${USER:-jjyeung}/tests_v3t/${UTC}"; mkdir -p "${T}"   # work directory off /scratch (large); only SUMMARY.md is copied back
KEEP="${WS}/logs/n3m05_gate/tests_v3t_summaries"; mkdir -p "${KEEP}"
V12="${WS}/logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z"
NSHA=3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129
V12SHA=c0cb4050368be98e8660fe850b6b7899e53c8f683245c8dd25ddee03ebb2970e
LAYOUT="--bundle-vis-placement user_turn --bundle-vis-markers on --bundle-mrope native"
CODE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/v12b_native_20261202/code/spatial_v2_code_s3_v11_r1dev_f5layout.tar.zst
CODE_SHA=5333ddb64e4799e3d08c2ba82364fc7cda89abf955f8cdf431b605df8ff1c9fa
SLOT_SHA=05b3cfd1fd970cc900d6ef64fc34d7a2388e6f839c6c29fd946f0db5c0e24ff8
B=gs://cmu-gpucloud-jjyeung/spatial_v2
RPRE="eval_r1dev_20261202/n3m05_native_3c1d7039"            # the ruled result prefix (under ${B})
RLIVE="eval_r1dev_20261202/live_logs/n3m05_native_3c1d7039"
SUM="${T}/SUMMARY.md"; NFAIL=0
LATER="$(TZ=America/New_York date -d '+1 day' '+%Y-%m-%d %H:%M:%S') EST"   # a time after every synthetic registration of this run
{
  echo "# gate v3t tests ($(TZ=America/New_York date '+%F %T %Z'); host $(hostname -s))"; echo
  echo "Files under test (sha256):"
  for f in "${GVS}/gate_verdict_v3t.sh" "${GVS}/gate_readout_v3t.py" "${GVS}/make_gate_v3t.py" "${GVS}/run_v3t_tests.sh" \
           "${GVS}/FROZEN_MANIFEST_V3T.sha256" "${WS}/stage/n3m05_gate/PROPOSED_RULINGS_N3M05.txt" \
           "${GV}/gate_verdict_v3.sh" "${GV}/gate_readout_v3.py" "${GV}/select_inputs_v3.py" "${GV}/geom_compare_v3.py" "${GV}/slot_compare_v3.py"; do
    echo "- \`${f#${WS}/}\` $(sha256sum "${f}" 2>/dev/null | cut -c1-64)"
  done; echo
} > "${SUM}"
run() {  # <name> <expected rc: 0 or nonzero> <expected extended regex> <description> <command...>
  local n="$1" wrc="$2" want="$3" desc="$4"; shift 4
  "$@" > "${T}/${n}.md" 2>&1; local rc=$?
  local ok="as expected"
  if [ "${wrc}" = 0 ] && [ "${rc}" != 0 ]; then ok="**UNEXPECTED** (exit ${rc}, wanted 0)"; NFAIL=$((NFAIL + 1))
  elif [ "${wrc}" != 0 ] && [ "${rc}" = 0 ]; then ok="**UNEXPECTED** (exit 0, wanted nonzero)"; NFAIL=$((NFAIL + 1))
  elif [ -n "${want}" ] && ! grep -q -E -- "${want}" "${T}/${n}.md"; then ok="**UNEXPECTED** (wanted /${want}/)"; NFAIL=$((NFAIL + 1)); fi
  printf -- '- **%s** (rc %s, %s): %s\n' "${n}" "${rc}" "${ok}" "${desc}" >> "${SUM}"
}
absent() {  # <name> <regex that must NOT occur> <file> <description>
  local ok="as expected"
  if grep -q -E -- "$2" "$3"; then ok="**UNEXPECTED** (found /$2/)"; NFAIL=$((NFAIL + 1)); fi
  printf -- '- **%s** (%s): %s\n' "$1" "${ok}" "$4" >> "${SUM}"
}
# ---------------------------------------------------------------- 1. regression on the frozen tests
sed "s#${WS}/stage/gate_v3/gate_readout_v3.py#${GVS}/gate_readout_v3t.py#" "${GV}/test_v3_units.py" > "${T}/test_v3_units_on_v3t.py"
sed 's#G = load("gr3_constructed", SG / "gate_readout_v3.py")#G = load("gr3_constructed", Path("'"${GVS}"'/gate_readout_v3t.py"))#' \
  "${GV}/test_v3_constructed.py" > "${T}/test_v3_constructed_on_v3t.py"
run X0_substitution 0 '^SUBSTITUTED 1 1$' "the copied tests load gate_readout_v3t.py" \
  bash -c "echo SUBSTITUTED \$(grep -c 'gate_v3t/gate_readout_v3t.py' '${T}/test_v3_units_on_v3t.py') \$(grep -c 'gate_v3t/gate_readout_v3t.py' '${T}/test_v3_constructed_on_v3t.py')"
run U1_frozen_unit_tests_on_v3t 0 '^UNIT_TESTS_PASS' "the frozen unit tests (95 assertions) pass on the derived read-out" \
  "${PY}" -B -I "${T}/test_v3_units_on_v3t.py" "${T}/unit_logs"
run C1_frozen_scenarios_on_v3t 0 '^CONSTRUCTED_TESTS_PASS' "the frozen constructed scenarios (199 assertions) pass on the derived read-out" \
  "${PY}" -B -I "${T}/test_v3_constructed_on_v3t.py" "${T}/scenarios"
# ---------------------------------------------------------------- 2. refusals
RO=("${PY}" -B -I "${GVS}/gate_readout_v3t.py")
run R1_readout_native_needs_tar 1 "read only from its receipts tar" "derived read-out: the candidate is never read from a loose prediction file" \
  "${RO[@]}" --native-ruled --candidate /dev/null --candidate-sha "${NSHA}" --candidate-label n3m05_native
run R2_readout_rule6_stands 1 "the candidate sha is a reference arm's" "derived read-out: V5.2 rule 6 is not relaxed (v1.2b's sha under this label and --native-ruled is refused)" \
  "${RO[@]}" --native-ruled --candidate /dev/null --v11 /dev/null --b0 /dev/null --candidate-sha "${V12SHA}" --candidate-label n3m05_native
run R3_noqa_rule6_stands 1 "the candidate sha is a reference arm's" "derived read-out, no-QA path: v1.2b's sha is refused" \
  "${RO[@]}" --native-ruled --no-qa x --candidate-sha "${V12SHA}" --candidate-label n3m05_native
run R4_shell_rule6_stands 1 "FATAL: c0cb4050368be98e is a reference arm" "derived shell: v1.2b's sha is refused by the frozen case statement before anything else" \
  bash "${GVS}/gate_verdict_v3t.sh" n3m05_native "${V12SHA}" gs://cmu-gpucloud-jjyeung/none /dev/null
run R5_shell_refuses_other_label 1 "FATAL: gate_verdict_v3t.sh reads only label n3m05_native" "derived shell: another label with this sha is refused before anything is read" \
  bash "${GVS}/gate_verdict_v3t.sh" n3m05_other "${NSHA}" gs://cmu-gpucloud-jjyeung/none /dev/null
run R6_shell_refuses_other_sha 1 "FATAL: gate_verdict_v3t.sh reads only label n3m05_native" "derived shell: another sha is refused (every other candidate uses its own tool)" \
  bash "${GVS}/gate_verdict_v3t.sh" n3m05_native "$(printf 'ab%.0s' {1..32})" gs://cmu-gpucloud-jjyeung/none /dev/null
run R8_readout_needs_ruled_mode 1 "is read only by gate_verdict_v3t.sh" "derived read-out: this sha without --native-ruled is refused (no generic 1S fallback)" \
  "${RO[@]}" --candidate /dev/null --v11 /dev/null --b0 /dev/null --candidate-sha "${NSHA}" --candidate-label n3m05_native
run R9_readout_other_label 1 "is read only by gate_verdict_v3t.sh" "derived read-out: this sha under another label is refused even with --native-ruled" \
  "${RO[@]}" --native-ruled --candidate /dev/null --v11 /dev/null --b0 /dev/null --candidate-sha "${NSHA}" --candidate-label n3m05_other
run R10_noqa_needs_ruled_mode 1 "is read only by gate_verdict_v3t.sh" "derived read-out, no-QA path: this sha without --native-ruled is refused" \
  "${RO[@]}" --no-qa x --candidate-sha "${NSHA}" --candidate-label n3m05_native
run R7_shell_refuses_primary_label 1 "FATAL: c0cb4050368be98e is a reference arm" "derived shell: the primary's label and sha are refused (the primary has its own tool)" \
  bash "${GVS}/gate_verdict_v3t.sh" v12b_native "${V12SHA}" gs://cmu-gpucloud-jjyeung/none /dev/null
# ---------------------------------------------------------------- 3. end to end on local mirrors
BKW_NATIVE='{"num_views": 16, "vis_placement": "user_turn", "vis_markers": "on", "mrope_mode": "native"}'
BKW_OFF='{"num_views": 16}'
mk_tar() {  # <src dir name> <dst dir> <identity sha> <builder_kwargs json>: the ALLZERO set re-labelled, tarred and its standalone receipt
  local src="${T}/allzero/$1" dst="$2"
  "${PY}" -B -I -c "import importlib.util,sys; s=importlib.util.spec_from_file_location('mk','${GV}/make_constructed_v3.py'); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); m.write_allzero(sys.argv[1], 'bundle', 'bundle', sys.argv[2])" "${src}" "$1" || return 1
  "${PY}" -B -I - "${src}" "$3" "$4" <<'PY' || return 1
import hashlib, json, sys
from pathlib import Path
d, sha, bkw = Path(sys.argv[1]), sys.argv[2], json.loads(sys.argv[3])
lines = (d / "merged_preds.jsonl").read_text().splitlines()
h = json.loads(lines[0]); h["_header"]["bundle_sha256"] = sha; h["_header"]["model_identity_sha256"] = sha
body = "\n".join([json.dumps(h, sort_keys=True)] + lines[1:]) + "\n"
(d / "merged_preds.jsonl").write_text(body); (d / "preds_shard00of01.jsonl").write_text(body)
rc = json.loads((d / "merged_receipt.json").read_text())
rc["model_identity_sha256"] = sha; rc["bundle_sha256"] = sha; rc.pop("constructed", None)
rc["tables"] = {"r1_dev": {"official_pct": 0.0, "micro_pct": 0.0}}
(d / "merged_receipt.json").write_text(json.dumps(rc, indent=1) + "\n")
sr = json.loads((d / "receipt_shard00of01.json").read_text())
sr["model_identity_sha256"] = sha; sr["builder_kwargs"] = bkw; sr["preds_sha256"] = hashlib.sha256(body.encode()).hexdigest()
(d / "receipt_shard00of01.json").write_text(json.dumps(sr, indent=1) + "\n")
PY
  mkdir -p "${dst}" "${T}/tarsrc/$1/out"
  cp "${src}/merged_preds.jsonl" "${src}/merged_receipt.json" "${src}/receipt_shard00of01.json" "${src}/preds_shard00of01.jsonl" "${T}/tarsrc/$1/out/"
  tar -C "${T}/tarsrc/$1" -cf "${dst}/eval7_receipts_localtest.tar" out
  cp "${src}/merged_receipt.json" "${dst}/merged_receipt.json"
}
mk_slot() {  # <mirror spatial_v2 dir> <ledger dir> <attempt n> <label> <job id> <summary: raw|native|nativefail|nativeswap> <job log: yes|no>
  local M="$1" SL="$2/sha_${NSHA:0:16}__slot/attempt$3" lab="$4" j="$5"
  mkdir -p "${SL}" "${M}/gate_v2/${lab}/slot"; echo "${lab}" > "${SL}/LABEL"; echo "${j}" > "${SL}/JOB"
  echo "2026-12-02 09:00:00 EST attempt$3 label ${lab} (SYNTHETIC reservation, after the test ruling)" > "${SL}/ATTEMPT"
  "${PY}" -B -I - "${V12}/cand1_slot_summary.json" "${M}/gate_v2/${lab}/slot" "$6" "${lab}" "${j}" "${SLOT_SHA}" "${LAYOUT}" "$7" "${NSHA}" "${B}" <<'PY'
import json, sys
src, dst, kind, lab, job, code, layout, log, nsha, b = sys.argv[1:11]
d = json.load(open(src))
if kind != "raw":
    d["label"], d["job"], d["code_tar_sha256"], d["layout_args"] = lab, job, code, layout
    d["bundle_sha256"] = nsha
if kind == "nativefail":   # SYNTHETIC: a slot drop of -1.0 pp, below v1.1's 1.72 - 2.0
    d["slot_shuffle_drop"] = {**d["slot_shuffle_drop"], "acc_none_pct": 50.0, "acc_shuffle_pct": 51.0, "drop_pp": -1.0}
printed = json.dumps(d, indent=2)                         # what the job printed before SLOT_DONE
appended = None
if kind in ("nativeswap", "nativeappend"):   # SYNTHETIC: the fetched summary is another measurement than the one printed
    d["slot_shuffle_drop"] = {**d["slot_shuffle_drop"], "acc_none_pct": 52.0, "acc_shuffle_pct": 49.0, "drop_pp": 3.0}
    if kind == "nativeappend":                 # ... and that other summary is appended to the log after SLOT_DONE
        appended = json.dumps(d, indent=2)
open(f"{dst}/slot_summary.json", "w").write(json.dumps(d, indent=2) + "\n")
if log == "yes":
    lines = [f"host=orchard-test job={job} kind=slot label={lab} body=gate_job_body_v2_1_native start=2026-12-02T17:00:00Z gpus=0 nvidia_smi=1",
             f"bundle={b}/f5_layout_20261202/s3_v12nn_native/consolidated_bundle sha={nsha} out={b}/gate_v2/{lab}/slot",
             f"[stage] spatial_v2_code_s3_v11_r0dev_f5layout.tar.zst sha256 OK {code} (3s)",
             f"[layout] code tar sha256 {code} switches {layout}",
             f"[slot] eval_g3_gate start (60s): gate --bundle-dir /tmp/gate_{job}/bundle --expected-bundle-sha256 {nsha} --r0-dev-jsonl /tmp/x --log-every 50 {layout}",
             "SENTINEL_SLOT_LOG_LINE q000 answer=SENTINEL", '{"overall": "FAIL", "r0_dev_delta": "FAIL"}',
             "[slot] eval_g3_gate exit 1 (1990s); 1 is expected (r0_dev_delta and dev_twins FAIL by construction)", printed,
             f"Copying file:///tmp/gate_{job}/out/slot_summary.json to {b}/gate_v2/{lab}/slot/slot_summary.json",
             f"SLOT_DONE label={lab} (2000s)", f"EXIT rc=0 kind=slot label={lab} at 2026-12-02T17:40:00Z"] + ([appended] if appended else [])
else:
    lines = [f"host=orchard-test job={job} kind=slot label={lab} body=gate_job_body_v2_1 start=2026-12-02T17:00:00Z", f"SLOT_DONE label={lab} (2000s)"]
open(f"{dst}/job_{job}.log", "w").write("\n".join(lines) + "\n")
PY
}
mk_mirror() {  # <scenario> <builder_kwargs json> <staged code uri> <err log: yes|no> <slot plan: ok|fail|fake> [result dir under spatial_v2] [ruling time]
  local s="$1" M="${T}/mirror_$1/cmu-gpucloud-jjyeung/spatial_v2" pre="${6:-${RPRE}}" j=7"$((RANDOM % 90 + 10))"
  local live="eval_r1dev_20261202/live_logs/$(basename "${pre}")"
  mk_tar "cand_$1" "${M}/${pre}" "${NSHA}" "$2" || return 1
  mkdir -p "${M}/${live}"
  printf '%s\n' "[orch_submit] code tar pinned and verified: $3 sha256 ${CODE_SHA} job ${j}" \
    "[orch_submit] verified code at /tmp/orch_${j}/code; CODE_ROOT=/tmp/orch_${j}/code" \
    "[2026-12-02T20:00:00Z] Config: model_mode=bundle hf_prefill_answer=0 max_new_tokens=32 benchmarks=r1_dev num_shards=1" \
    "[2026-12-02T20:00:01Z] Bundle SHA-256 verified: ${NSHA}" "SENTINEL_NON_EVENT_LINE q000 answer=SENTINEL" \
    "[2026-12-02T21:00:00Z] DONE: ${B}/${pre}/merged_receipt.json (bundle ${NSHA})" > "${M}/${live}/job_${j}.out"
  if [ "$4" = yes ]; then
    printf '%s\n' "Copying $3 to file:///tmp/orch_${j}/stage/$(basename "$3")" "Copying $3.sha256 to file:///tmp/orch_${j}/stage/$(basename "$3").sha256" \
      "Copying ${B}/stage2_data_v1/da3_src.tar.zst to file:///tmp/a15_s3_eval7_${j}/stage/da3_src.tar.zst" "SENTINEL_ERR_LINE q000 answer=SENTINEL" > "${M}/${live}/job_${j}.err"
  fi
  mkdir -p "${M}/v12b_native_20261202/code" "${M}/gate_v2/v12b_c0cb4050/geom_v2_1" "${M}/gate_v2/v11_9d0dbf45/geom_v2_1" "${M}/gate_v2/v11_9d0dbf45/slot"
  echo "${CODE_SHA}  $(basename "${CODE_URI}")" > "${M}/v12b_native_20261202/code/$(basename "${CODE_URI}").sha256"
  cp "${V12}/geom_cand1/geom_summary.json" "${V12}/geom_cand1/geom_k1_heldout.json" "${V12}/geom_cand1/geom_hab90_per_episode.json" "${M}/gate_v2/v12b_c0cb4050/geom_v2_1/"
  cp "${V12}/geom_v11/geom_summary.json" "${V12}/geom_v11/geom_k1_heldout.json" "${V12}/geom_v11/geom_hab90_per_episode.json" "${M}/gate_v2/v11_9d0dbf45/geom_v2_1/"
  cp "${V12}/v11_slot_summary.json" "${M}/gate_v2/v11_9d0dbf45/slot/slot_summary.json"
  mkdir -p "${M}/gate_v2/n3m05_3c1d7039/geom_v2_1" "${T}/geomledger_$1/sha_${NSHA:0:16}__geom/attempt1"
  cp "${V12}/geom_cand1/geom_k1_heldout.json" "${V12}/geom_cand1/geom_hab90_per_episode.json" "${M}/gate_v2/n3m05_3c1d7039/geom_v2_1/"
  sed -e "s/${V12SHA}/${NSHA}/g" -e "s/\"label\": \"v12b_c0cb4050\"/\"label\": \"n3m05_3c1d7039\"/" -e "s/\"job\": \"178826\"/\"job\": \"8800\"/" \
    "${V12}/geom_cand1/geom_summary.json" > "${M}/gate_v2/n3m05_3c1d7039/geom_v2_1/geom_summary.json"
  echo "8800 n3m05_3c1d7039 geom ${B}/gate_v2/n3m05_3c1d7039/geom_v2_1" > "${T}/geomwatch_$1.txt"   # what the frozen launcher records
  echo "2026-12-02 08:30:00 EST CANDIDATE_CONFIRMED n3m05_native (SYNTHETIC)" > "${T}/confirm_$1.txt"
  echo "2026-12-02 08:31:00 EST CANDIDATE_SUBMITTED n3m05_native ${j} HELD release: x (form gen1: 1 shard(s) on general; result ${B}/${pre}; live ${B}/${live}) (SYNTHETIC)" > "${T}/submitted_$1.txt"
  cat "${T}/submitted_$1.txt" >> "${T}/confirm_$1.txt"   # the lane's submission line for this mirror's job (the shell binds the job log to it)
  echo "n3m05_3c1d7039" > "${T}/geomledger_$1/sha_${NSHA:0:16}__geom/attempt1/LABEL"
  echo "2026-12-02 09:00:00 EST attempt1 label n3m05_3c1d7039 (geom) for sha ${NSHA} (SYNTHETIC reservation, after the test ruling)" > "${T}/geomledger_$1/sha_${NSHA:0:16}__geom/attempt1/ATTEMPT"
  local L="${T}/ledger_$1"
  case "$5" in
    ok)   mk_slot "${M}" "${L}" 1 "v3tt_${s}_a1" 9001 raw no; mk_slot "${M}" "${L}" 2 "v3tt_${s}_a2" 9002 native yes;;
    fail) mk_slot "${M}" "${L}" 1 "v3tt_${s}_a1" 9001 nativefail yes;;
    fake) mk_slot "${M}" "${L}" 1 "v3tt_${s}_a1" 9001 native no;;
    swap) mk_slot "${M}" "${L}" 1 "v3tt_${s}_a1" 9001 nativeswap yes;;
    append) mk_slot "${M}" "${L}" 1 "v3tt_${s}_a1" 9001 nativeappend yes;;
  esac
  if [ "${8:-}" = retry ]; then   # attempt 1 registered before the ruling and marked INFRA_FAILED; attempt 2 (this prefix, _r2) now
    printf 'candidate:%s\t1\t%s\t%s\tINFRA_FAILED\tSYNTHETIC registration, 1 shard(s)\t%s\t%s\n' "${NSHA:0:16}" "${B}/${RPRE}" "${B}/${RLIVE}" "2026-12-02 07:40:00 EST" "${ATS}" > "${T}/attempts_$1.tsv"
    printf 'candidate:%s\t2\t%s\t%s\tOK\tSYNTHETIC registration, 1 shard(s)\t%s\t%s\n' "${NSHA:0:16}" "${B}/${pre}" "${B}/${live}" "$(TZ=America/New_York date '+%Y-%m-%d %H:%M:%S %Z')" "${ATS}" >> "${T}/attempts_$1.tsv"
  else
    printf 'candidate:%s\t1\t%s\t%s\tOK\tSYNTHETIC registration, 1 shard(s)\t%s\t%s\n' "${NSHA:0:16}" "${B}/${pre}" "${B}/${live}" \
      "$(TZ=America/New_York date '+%Y-%m-%d %H:%M:%S %Z')" "${ATS}" > "${T}/attempts_$1.tsv"
  fi
  sleep 1; touch "${M}/${pre}/eval7_receipts_localtest.tar"   # receipts written after the registration
  local RT="${7:-2026-12-02 08:00:00 EST}" UT UL
  UT="$(TZ=America/New_York date -d "@$(( $(date -d "${RT}" +%s) - 600 ))" '+%Y-%m-%d %H:%M:%S') EST"   # the user line, 10 min before the ruling
  UL="$(userline "${UT}")"
  printf '%s\n' "${UL}" > "${T}/rulings_$1.txt"
  printf '%s %s\n' "${RT}" "$(fill_binding "${UL}")" >> "${T}/rulings_$1.txt"
  printf '%s %s\n' "${RT}" "$(sed -n 2p "${WS}/stage/n3m05_gate/PROPOSED_RULINGS_N3M05.txt")" >> "${T}/rulings_$1.txt"   # the claim ruling, same time
  printf '%s\n' "2026-12-02 08:00:01 EST B1P_HI_UNAVAILABLE_RULING local test only (SYNTHETIC)" >> "${T}/rulings_$1.txt"
}
MERGEJ='"merge": {"parents_sha256": {"spatial_v2_n3_s3nn_native": "e58af63c1efccd3ec880a541c1e109102a2cfb368a2401cbc31406c42b35c428", "matched_control_b1prime_lr2e-6_export": "1aaaf5c3104640d4567a2f818e4a194202295a9c43d4c475111841dd8c92be89"}, "merge_tool_sha256": "18815588148d92bc5017c8dd29914158c0690006ca47f0967438fee6a94b9c44", "merge_job": "180128"}'
printf '{"weights_sha256": "%s", "qa_rows_sha256_stage2": "%s", "qa_rows_sha256_stage3": "%s", "design_file": "SYNTHETIC", "design_sha256": "%s", "training_finished_et": "2026-12-03 17:26:13 EST", "attested_by": "run_v3t_tests.sh (SYNTHETIC)", %s}\n' \
  "${NSHA}" 42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792 42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792 "$(printf '0%.0s' {1..64})" "${MERGEJ}" > "${T}/attestation_synthetic.json"
printf '{"weights_sha256": "%s", "qa_rows_sha256_stage2": "%s", "qa_rows_sha256_stage3": "%s", "design_file": "SYNTHETIC", "design_sha256": "%s", "training_finished_et": "2026-12-03 17:26:13 EST", "attested_by": "run_v3t_tests.sh (SYNTHETIC, another weights sha)", %s}\n' \
  "$(printf 'cd%.0s' {1..32})" 42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792 42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792 "$(printf '0%.0s' {1..64})" "${MERGEJ}" > "${T}/attestation_othersha.json"
printf '{"weights_sha256": "%s", "qa_rows_sha256_stage2": "%s", "qa_rows_sha256_stage3": "%s", "design_file": "SYNTHETIC", "design_sha256": "%s", "training_finished_et": "2026-12-03 17:26:13 EST", "attested_by": "run_v3t_tests.sh (SYNTHETIC, no merge parents)"}\n' \
  "${NSHA}" 42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792 42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792 "$(printf '0%.0s' {1..64})" > "${T}/attestation_noparents.json"
ATS=$(sha256sum "${T}/attestation_synthetic.json" | cut -c1-64)
printf '%s\n' "2026-12-02 03:32:28 EST R0DEV_RESULT primary micro=52.83 macro=52.60 (SYNTHETIC)" \
  "2026-12-02 03:32:28 EST R0DEV_RESULT secondary micro=48.85 macro=48.32 (SYNTHETIC)" > "${T}/accept_status_synthetic.txt"
userline() {  # <ET time> -> a synthetic USER_THIRD_LOOK_RULING line naming this sha (the form the proposed rulings give)
  printf '%s USER_THIRD_LOOK_RULING (SYNTHETIC test line; the decision of the user, relayed verbatim) "yes, read n3m05 once on R1-dev" authorises one third R1-dev reading, of n3m05 weights sha256 %s, under GATE_V3.md unchanged\n' "$1" "${NSHA}"
}
fill_binding() {  # <user line> -> the proposed binding ruling with that line's time and sha256 filled in
  local us; us=$(printf '%s' "$1" | sha256sum | cut -c1-64)
  sed -n 1p "${WS}/stage/n3m05_gate/PROPOSED_RULINGS_N3M05.txt" | sed -e "s/@@USER_LINE_TIME@@/${1:0:23}/" -e "s/@@USER_LINE_SHA256@@/${us}/"
}
shell_run() {  # <scenario> [result dir under spatial_v2] [rulings file] [attestation]
  local s="$1" pre="${2:-${RPRE}}"
  env GATE_V3_LOCAL_GCS="${T}/mirror_${s}" GATE_V3_ACCEPT="${T}/accept_status_synthetic.txt" GATE_V3_ATTEMPTS="${T}/attempts_${s}.tsv" \
    GATE_V3_RULINGS="${3:-${T}/rulings_${s}.txt}" GATE_V3T_SLOT_LEDGER="${T}/ledger_${s}" GATE_V3T_VERDICT_ROOT="${T}/vroot_${s}" GATE_V3T_GEOM_LEDGER="${T}/geomledger_${s}" \
    GATE_V3T_GEOM_WATCH="${T}/geomwatch_${s}.txt" GATE_V3T_CONFIRM_FILE="${T}/confirm_${s}.txt" \
    bash "${GVS}/gate_verdict_v3t.sh" n3m05_native "${NSHA}" "${B}/${pre}" "${4:-${T}/attestation_synthetic.json}"
}
mk_mirror E1 "${BKW_NATIVE}" "${CODE_URI}" yes ok
mk_mirror E2 "${BKW_OFF}" "${CODE_URI}" yes fail
mk_mirror E3 "${BKW_NATIVE}" "${B}/stage3_eval_r1dev_v1/code/spatial_v2_code_s3_v11_r1dev.tar.zst" yes ok
mk_mirror E4 "${BKW_NATIVE}" "${CODE_URI}" yes ok
echo "$(printf 'ee%.0s' {1..32})  $(basename "${CODE_URI}")" > "${T}/mirror_E4/cmu-gpucloud-jjyeung/spatial_v2/v12b_native_20261202/code/$(basename "${CODE_URI}").sha256"
mk_mirror E5 "${BKW_NATIVE}" "${CODE_URI}" yes ok
printf '%s\n' "$(userline '2026-12-02 07:50:00 EST')" "2026-12-02 08:00:01 EST B1P_HI_UNAVAILABLE_RULING local test only (SYNTHETIC)" > "${T}/rulings_E5_none.txt"   # the user's line, no binding ruling
mk_mirror E6 "${BKW_NATIVE}" "${CODE_URI}" yes fake
mk_mirror E7 "${BKW_NATIVE}" "${CODE_URI}" no fail
mk_mirror E8 "${BKW_NATIVE}" "${CODE_URI}" yes ok "${RPRE}" "${LATER}"
mk_mirror E9 "${BKW_NATIVE}" "${CODE_URI}" yes ok "eval_r1dev_20261202/n3m05_native_unruled"
mk_mirror E10 "${BKW_NATIVE}" "${CODE_URI}" yes ok
mk_mirror E11 '{"num_views": 8, "vis_placement": "user_turn", "vis_markers": "on", "mrope_mode": "native"}' "${CODE_URI}" yes fail
mk_mirror E12 "${BKW_NATIVE}" "${CODE_URI}" yes swap
mk_mirror E13 "${BKW_NATIVE}" "${CODE_URI}" yes ok
sed "s#${B}/${RPRE} #${B}/${RPRE}_sib #g" "${T}/rulings_E13.txt" > "${T}/rulings_E13_sibling.txt"
mk_mirror E14 "${BKW_NATIVE}" "${CODE_URI}" yes ok "${RPRE}_r2" "" retry
mk_mirror E15 "${BKW_NATIVE}" "${CODE_URI}" yes append
mk_mirror E16 "${BKW_NATIVE}" "${CODE_URI}" yes ok
touch -d "2026-12-02 07:30:00 EST" "${T}/mirror_E16/cmu-gpucloud-jjyeung/spatial_v2/${RPRE}/eval7_receipts_localtest.tar"   # written before the registration
mk_mirror E17 "${BKW_NATIVE}" "${CODE_URI}" yes ok
mk_mirror E18 "${BKW_NATIVE}" "${CODE_URI}" yes ok
cp "${V12}/geom_cand1/geom_summary.json" "${T}/mirror_E18/cmu-gpucloud-jjyeung/spatial_v2/gate_v2/n3m05_3c1d7039/geom_v2_1/geom_summary.json"   # v1.2b's own summary under this candidate's ledger label
sed -i "s/${V12SHA}/${NSHA}/g" "${T}/mirror_E18/cmu-gpucloud-jjyeung/spatial_v2/gate_v2/n3m05_3c1d7039/geom_v2_1/geom_summary.json"   # ... with only its sha relabelled (cross-check finding 1)
mk_mirror E19 "${BKW_NATIVE}" "${CODE_URI}" yes ok
echo "${LATER} CANDIDATE_CONFIRMED n3m05_native (SYNTHETIC, after the registration)" > "${T}/confirm_E19.txt"; cat "${T}/submitted_E19.txt" >> "${T}/confirm_E19.txt"
mk_mirror E20 "${BKW_NATIVE}" "${CODE_URI}" yes ok
sed -i "s/${ATS}/$(sha256sum "${T}/attestation_othersha.json" | cut -c1-64)/" "${T}/attempts_E20.tsv"   # the other-sha attestation is the registered one
mk_mirror E21 "${BKW_NATIVE}" "${CODE_URI}" yes ok "${RPRE}_r2" "2026-12-02 07:00:00 EST" retry
sed -i "s#\t${B}/${RPRE}\t${B}/${RLIVE}\tINFRA_FAILED#\t${B}/${RPRE}_unruled\t${B}/${RLIVE}_unruled\tINFRA_FAILED#" "${T}/attempts_E21.tsv"
printf '%s\n' "2026-12-02 07:31:00 EST CANDIDATE_CONFIRMED n3m05_native (SYNTHETIC)" > "${T}/confirm_E21.txt"; cat "${T}/submitted_E21.txt" >> "${T}/confirm_E21.txt"
mk_mirror E28 "${BKW_NATIVE}" "${CODE_URI}" yes ok "${RPRE}_r2" "2026-12-02 07:00:00 EST" retry
sed -i "/\tINFRA_FAILED\t/s/SYNTHETIC registration, 1 shard(s)/SYNTHETIC registration, 4 shard(s)/" "${T}/attempts_E28.tsv"   # attempt 1 in the 4-shard form, the re-run in the 1-shard form
printf '%s\n' "2026-12-02 07:31:00 EST CANDIDATE_CONFIRMED n3m05_native (SYNTHETIC)" > "${T}/confirm_E28.txt"; cat "${T}/submitted_E28.txt" >> "${T}/confirm_E28.txt"
mk_mirror E27 "${BKW_NATIVE}" "${CODE_URI}" yes ok
sed -i -E "s/ CANDIDATE_SUBMITTED n3m05_native [0-9]+ HELD / CANDIDATE_SUBMITTED n3m05_native 9999999 HELD /" "${T}/confirm_E27.txt"   # the lane submitted another job for this prefix
mk_mirror E22 "${BKW_NATIVE}" "${CODE_URI}" yes ok
grep -v ' N3M05_NATIVE_CLAIM_RULING ' "${T}/rulings_E22.txt" > "${T}/rulings_E22_noclaim.txt"   # no claim-ruling line
mk_mirror E23 "${BKW_NATIVE}" "${CODE_URI}" yes ok
sed -i "s/^2026-12-02 08:00:00 EST N3M05_NATIVE_CLAIM_RULING /${LATER} N3M05_NATIVE_CLAIM_RULING /" "${T}/rulings_E23.txt"   # claim ruling after the registration
mk_mirror E24 "${BKW_NATIVE}" "${CODE_URI}" yes ok
echo "2026-12-02 07:59:00 EST CANDIDATE_CONFIRMED n3m05_native (SYNTHETIC, before the ruling)" > "${T}/confirm_E24.txt"; cat "${T}/submitted_E24.txt" >> "${T}/confirm_E24.txt"
mk_mirror E25 "${BKW_NATIVE}" "${CODE_URI}" yes ok
sed -i "s/SYNTHETIC registration, 1 shard(s)/SYNTHETIC registration, 4 shard(s)/" "${T}/attempts_E25.tsv"   # the note names 4 shards over a 1-shard reading
mk_mirror E26 "${BKW_NATIVE}" "${CODE_URI}" yes ok
sed -i "s/SYNTHETIC registration, 1 shard(s)/SYNTHETIC registration/" "${T}/attempts_E26.tsv"   # the note names no shard count
echo "2026-12-02 07:00:00 EST attempt2 label v3tt_E17_a2 (SYNTHETIC reservation BEFORE the ruling)" > "${T}/ledger_E17/sha_${NSHA:0:16}__slot/attempt2/ATTEMPT"
mk_tar ref_v12b_native "${T}/mirror_E10/cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/v12b_c0cb4050" "${V12SHA}" "${BKW_NATIVE}"
run E1_native_local_mirror 0 "^- provenance candidate configuration: every shard receipt records builder_kwargs" \
  "E1 bound reading: registered at the ruled prefix, one job log, builder_kwargs, pinned build event, staging lines and sidecar checked; read, not refused" shell_run E1
F1="${T}/E1_native_local_mirror.md"
run E1a_bound 0 "^- provenance candidate: .*one job log: DONE for .* and Bundle SHA-256 verified ${NSHA:0:16}" "E1: tar receipt = standalone receipt; one job log names the prefix and the sha" cat "${F1}"
run E1b_code_build 0 "^- provenance candidate code build: ${CODE_URI} sha256 ${CODE_SHA}; job-log staging check ok;" "E1: the job's own log pinned and verified the ruled build; its stderr staged that tar and its sidecar only" cat "${F1}"
run E1c_ruling_provenance 0 "^- provenance native ruling: line sha256 [0-9a-f]{64}; v3t manifest [0-9a-f]{64}" "E1: the ruling line's and the manifest's digests are provenance (a reprint compares them)" cat "${F1}"
run E1d_geometry_from_v21_ledger 0 "^- geometry attempt 1 \(n3m05_3c1d7039\): PASS" "E1: T4(iii) is a v2.1 geometry attempt bound to this sha in the geometry ledger (synthetic: v1.2b's files, sha rewritten)" cat "${F1}"
run E1e_slot_raw_invalid 0 "^- slot attempt 1 \(v3tt_E1_a1\): INVALID \(summary NOT_NATIVE" "E1: v1.2b's raw summary in the native ledger is not counted" cat "${F1}"
run E1f_slot_native_counts 0 "^- slot attempt 2 \(v3tt_E1_a2\): PASS" "E1: the native attempt whose summary, reserved job id and job log agree is compared by the frozen comparator" cat "${F1}"
run E1g_only_mirror_label 0 "^# Gate v3 verdict \(v3t, N3M05_NATIVE_BINDING_RULING\): n3m05_native \[third candidate read on R1-dev, after two verdicts; merged recipe: language model = 0\.5 x N3 \+ 0\.5 x the matched control; strength 0\.5 kept among three on development data; development rule INCONCLUSIVE on a habit band the control also fails\] .* - NOT A GATE VERDICT: local test mirror$" \
  "E1: the freeze (ruling line naming the manifest, builds, switches, prefix), the ruling time and the prefixes pass: the only label is the mirror's" cat "${F1}"
run E1h_outcome 0 "^OUTCOME: NOT A GATE VERDICT \(local test mirror; read-out run outside" "E1: every outcome line labelled, by the mirror only" cat "${F1}"
run E2_builder_kwargs_off 0 "^OUTCOME: NOT A GATE VERDICT \(local test mirror; the candidate's shard receipts do not record the ruled configuration.*\): 2 DO NOT SEAL" \
  "E2 shard builder_kwargs without the switches, slot FAIL: outcome 2 is printed but labelled NOT A GATE VERDICT" shell_run E2
run E3_other_build_staged 0 "^OUTCOME: NOT A GATE VERDICT \(local test mirror; the candidate's reading is not bound to the ruled configuration.*\): " \
  "E3 the job staged and pinned another code tar: not bound, labelled" shell_run E3
run E4_sidecar_changed 0 "^OUTCOME: NOT A GATE VERDICT \(local test mirror; the ruled code build's sidecar is absent or names another sha256.*\): " \
  "E4 the ruled build's sidecar names another sha256: labelled" shell_run E4
run E5_no_ruling_line 0 "NOT A GATE VERDICT: local test mirror; logs/gate_v3/rulings.txt holds 0 N3M05_NATIVE_BINDING_RULING lines" \
  "E5 without the ruling line the freeze fails (outside the mirror the shell would stop before reading anything)" shell_run E5 "${RPRE}" "${T}/rulings_E5_none.txt"
run E6_native_summary_without_job_log 0 "^- slot attempt 1 \(v3tt_E6_a1\): INVALID \(job_9001.log lacks the native body" \
  "E6 a summary that claims the native build and switches but whose job log is the raw body's is not counted (cross-check finding 4)" shell_run E6
run E6a_t4iv_pending 0 "T4\(iv\) slot use \[V3.5\]: PENDING" "E6: with no valid native attempt T4(iv) stays PENDING" cat "${T}/E6_native_summary_without_job_log.md"
run E7_missing_stderr_slot_fail 0 "^OUTCOME: NOT A GATE VERDICT \(local test mirror; the candidate's reading is not bound to the ruled configuration.*\): 2 DO NOT SEAL" \
  "E7 the job's stderr log is missing, slot FAIL: labelled, never the first decided verdict" shell_run E7
run E8_late_ruling 0 "the N3M05_NATIVE_BINDING_RULING line does not predate the candidate's registration" "E8 a ruling dated after the registration: labelled" shell_run E8
run E9_unruled_prefix 0 "the candidate's registered prefixes are not the ruled ones" "E9 a registered prefix other than the ruled one: labelled" shell_run E9 "eval_r1dev_20261202/n3m05_native_unruled"
run E10_reference_row_with_switches 0 "^- provenance v12b: .*records layout switches; the v1.2b reference row is its raw-prefix reading" \
  "E10 a v1.2b reference tar recording the layout switches is not used as v1.2b's row" shell_run E10
run E11_eight_views_slot_fail 0 "^OUTCOME: NOT A GATE VERDICT \\(local test mirror; the candidate's R1-dev reading could not be read as bound \\(read-out exit 1\\).*\\): 2 DO NOT SEAL" \
  "E11 a shard with 8 views (a generic binding failure, exit 1) and a slot FAIL: outcome 2 labelled (pass-2 finding 1)" shell_run E11
run E12_swapped_slot_summary 0 "^- slot attempt 1 \\(v3tt_E12_a1\\): INVALID \\(job_9001.log .*not the fetched one \\(DIFFERENT\\)" \
  "E12 a genuine native job log but another measurement in the fetched summary: not counted (pass-2 finding 2)" shell_run E12
run E13_sibling_prefix_ruling 0 "NOT A GATE VERDICT: local test mirror; the N3M05_NATIVE_BINDING_RULING line does not name  ${B}/${RPRE}  as a whole field" \
  "E13 a ruling naming a sibling prefix with the same stem fails the freeze (pass-2 finding 3)" shell_run E13 "${RPRE}" "${T}/rulings_E13_sibling.txt"
run E14_retry_after_early_attempt 0 "the N3M05_NATIVE_BINDING_RULING line does not predate the candidate's registration \\(attempt 1 and the counted attempt\\)" \
  "E14 attempt 1 registered before the ruling, attempt 2 (_r2) after it: labelled (pass-2 finding 3)" shell_run E14 "${RPRE}_r2"
run E15_summary_appended_after_done 0 "^- slot attempt 1 \\(v3tt_E15_a1\\): INVALID \\(job_9001.log .*not the fetched one \\(DIFFERENT\\)" \
  "E15 a second summary appended after SLOT_DONE that matches the fetched file is not the one the job printed: not counted (pass-3 finding 2)" shell_run E15
run E16_receipts_before_registration 0 "candidate receipts written before the read was registered" \
  "E16 a receipts tar older than the registration: labelled and never read (pass-3 finding 4)" shell_run E16
for n in E1 E2 E3 E4 E5 E6 E7 E8 E9 E10 E11 E12 E13 E14 E15 E16; do
  d=$(ls -1d "${T}/vroot_${n}/verdict_v3t_n3m05_native"/*/ 2>/dev/null | tail -1)
  run "${n}_no_per_item_files" 0 '^NO_PER_ITEM_FILES$' "${n}: no prediction file, tar, job log or sentinel line in the verdict directory" \
    bash -c "d='${d}'; [ -d \"\$d\" ] || { echo 'no verdict directory'; exit 1; }; n=\$(find \"\$d\" -maxdepth 2 \\( -name 'merged_preds.jsonl' -o -name '*.tar' -o -name 'job_*' \\) | wc -l); s=\$(grep -rl SENTINEL \"\$d\" | wc -l); [ \"\$n\" = 0 ] && [ \"\$s\" = 0 ] && echo NO_PER_ITEM_FILES || echo \"\$n per-item files and \$s sentinel files in \$d\""
done
absent E1i_no_reference_refusal "is a reference arm|the candidate sha is a reference arm" "${F1}" "E1: the native candidate was not refused as a reference arm"
absent E1j_no_binding_label "not bound to the ruled|do not record the ruled|sidecar is absent|does not predate|are not the ruled ones" "${F1}" "E1: no binding defect is reported for the bound reading"
absent E8b_late_ruling_not_read "^- provenance candidate: " "${T}/E8_late_ruling.md" "E8: the candidate's tar is never fetched or read after a chronology failure (pass-2 finding 4)"
absent E9b_unruled_prefix_not_read "^- provenance candidate: " "${T}/E9_unruled_prefix.md" "E9: the candidate's tar is never fetched or read under an unruled prefix (pass-2 finding 4)"
absent E16b_old_receipts_not_read "^- provenance candidate: " "${T}/E16_receipts_before_registration.md" "E16: the candidate's tar is never read when its receipts predate the registration"
absent E11b_no_unlabelled_outcome "^OUTCOME: (1S|1W|2|3) " "${T}/E11_eight_views_slot_fail.md" "E11: no unlabelled outcome line"
absent E2b_no_unlabelled_outcome "^OUTCOME: (1S|1W|2|3) " "${T}/E2_builder_kwargs_off.md" "E2: no unlabelled outcome line (it could become the first decided verdict)"
absent E7b_no_unlabelled_outcome "^OUTCOME: (1S|1W|2|3) " "${T}/E7_missing_stderr_slot_fail.md" "E7: no unlabelled outcome line"
run E17_slot_reserved_before_ruling 0 "^- slot attempt 2 \(v3tt_E17_a2\): INVALID \(reserved at 2026-12-02 07:00:00 EST, not after the N3M05_NATIVE_BINDING_RULING line" \
  "E17 a native slot attempt reserved before the ruling line is not counted (the ruling's item (2))" shell_run E17
run E17a_t4iv_pending 0 "T4\(iv\) slot use \[V3.5\]: PENDING" "E17: with no valid attempt T4(iv) stays PENDING" cat "${T}/E17_slot_reserved_before_ruling.md"
run E18_relabelled_geometry 0 "^- geometry attempt 1 \(n3m05_3c1d7039\): INVALID \(UNBOUND" "E18 v1.2b's geometry summary with only its sha relabelled is not this candidate's attempt (cross-check finding 1)" shell_run E18
run E18a_t4iii_pending 0 "T4\(iii\) geometry \[V3.4, A1\]: PENDING" "E18: with no bound geometry attempt T4(iii) stays PENDING" cat "${T}/E18_relabelled_geometry.md"
run E19_confirmation_after_registration 0 "CANDIDATE_CONFIRMED n3m05_native does not predate the candidate's registration" "E19 the orchestrator's confirmation dated after the registration: labelled (finding 3)" shell_run E19
run E20_attestation_other_sha 0 "^- matched-control attestation \(V2.0\): NOT ESTABLISHED \(attestation is for weights cdcdcdcdcdcdcdcd, not 3c1d7039b7b02621\)" "E20 a registered attestation naming another weights sha: T4(v) INVALID" shell_run E20 "${RPRE}" "" "${T}/attestation_othersha.json"
run E21_retry_after_unruled_attempt1 0 "attempt 1's registered prefixes are not the ruled ones" "E21 attempt 1 under an unruled prefix, attempt 2 at the ruled _r2: labelled (finding 3)" shell_run E21 "${RPRE}_r2"
run E28_retry_in_another_form 0 "the re-run is not in attempt 1's form" "E28 attempt 1 registered as 4 shard(s), its _r2 re-run as 1 shard(s): labelled (V5.2 rule 2, cross-check 2)" shell_run E28 "${RPRE}_r2"
run E22_no_claim_ruling 0 "NOT A GATE VERDICT: .*exactly one N3M05_NATIVE_CLAIM_RULING line, written before the candidate's registration, is needed" \
  "E22 no N3M05_NATIVE_CLAIM_RULING line: labelled" shell_run E22 "${RPRE}" "${T}/rulings_E22_noclaim.txt"
run E23_late_claim_ruling 0 "NOT A GATE VERDICT: .*exactly one N3M05_NATIVE_CLAIM_RULING line, written before the candidate's registration, is needed" \
  "E23 a claim ruling dated after the registration: labelled" shell_run E23
run E24_confirmation_before_ruling 0 "NOT A GATE VERDICT: .*CANDIDATE_CONFIRMED n3m05_native is not after the N3M05_NATIVE_BINDING_RULING line" \
  "E24 CANDIDATE_CONFIRMED written before the binding ruling: labelled" shell_run E24
run E25_note_four_shards 0 "^OUTCOME: NOT A GATE VERDICT \\(local test mirror; the submitted form and the registration note are not one pinned form" "E25 a registration note naming 4 shard(s) over a 1-shard reading: the read-out stops, labelled" shell_run E25
run E26_note_without_shards 0 "^OUTCOME: NOT A GATE VERDICT \\(local test mirror; the candidate's R1-dev reading could not be read as bound" "E26 a registration note without a shard count: the read-out stops, labelled" shell_run E26
run E25a_note_shards_reported 0 "registration note records 4 shard\\(s\\)" "E25: the report names the note's shard count" cat "${T}/E25_note_four_shards.md"
run E26a_note_shards_reported 0 "registration note records no shard\\(s\\)" "E26: the report says the note has no shard count" cat "${T}/E26_note_without_shards.md"
run E27_job_not_submitted_one 0 "^- note: candidate: reading not bound to the ruled configuration .*job_7[0-9]+ is not the job this lane submitted for ${B}/${RPRE} \\(CANDIDATE_SUBMITTED: 9999999" \
  "E27 the job log carrying DONE is not the job the lane's CANDIDATE_SUBMITTED line names: labelled" shell_run E27
run E27a_outcome_labelled 0 "^OUTCOME: NOT A GATE VERDICT \\(local test mirror; the candidate's reading is not bound to the ruled configuration" "E27: the outcome is labelled" cat "${T}/E27_job_not_submitted_one.md"
for n in E22 E23 E24 E25 E26 E27; do
  absent "${n}b_no_unlabelled_outcome" "^OUTCOME: (1S|1W|2|3|PENDING)" "$(ls -1 "${T}/${n}"_*.md | head -1)" "${n}: no unlabelled outcome line"
done
run E1q_room_size_readout 0 "^- Room size on R0-dev:" "E1: the read-out prints the room-size statement beside its outcome" cat "${F1}"
absent E1o_geometry_bound "^- geometry attempt 1 \(n3m05_3c1d7039\): INVALID|CANDIDATE_CONFIRMED n3m05_native does not predate|attempt 1's registered prefixes" "${F1}" "E1: the bound geometry attempt, the authorization event and attempt 1's prefixes raise nothing"
run E1k_disclosure_shell 0 "^- disclosure \(N3M05_NATIVE_BINDING_RULING; USER_THIRD_LOOK_RULING\): the third candidate read on R1-dev" \
  "E1: the shell prints the third-candidate disclosure beside the candidate line" cat "${F1}"
run E1k2_merged_shell 0 "^- disclosure \(MERGE_CLAIM_RULING\): a merged recipe: .*a comparison with one of its own parents, not between independent models" \
  "E1: the shell prints the merged-recipe disclosure (both parents, not independent models)" cat "${F1}"
run E1k3_selection_shell 0 "^- disclosure \(N3M05_NATIVE_BINDING_RULING\): selected on development data: .*INCONCLUSIVE .*15\.32% against 15\.00%; the control reads 15\.58%" \
  "E1: the shell prints the selection and development-rule disclosure" cat "${F1}"
run E1k4_user_provenance 0 "^- provenance user decision: USER_THIRD_LOOK_RULING line sha256 [0-9a-f]{64}$" "E1: the user decision line's digest is provenance (a reprint compares it)" cat "${F1}"
run E1l_slot_reuse_shell 0 "^- note: the development rule used the gate's slot subset as a pass filter \(N3M05_SLOT\)" "E1: the shell prints the slot-reuse statement" cat "${F1}"
run E1m_disclosure_readout 0 "^- Third candidate \(N3M05_NATIVE_BINDING_RULING; USER_THIRD_LOOK_RULING\): this candidate is the third one read on R1-dev" \
  "E1: the read-out prints the third-candidate disclosure beside its outcome" cat "${F1}"
run E1m2_merged_readout 0 "^- Merged recipe \(MERGE_CLAIM_RULING\): half of this checkpoint's language model is the matched control's own weights" "E1: the read-out prints the merged-recipe disclosure" cat "${F1}"
run E1m3_selected_readout 0 "^- Selected on development data: interpolation strength 0\.5" "E1: the read-out prints the selection disclosure" cat "${F1}"
run E1m4_devrule_readout 0 "^- Development rule fixed beforehand \(N3M05_DEV_RULING\): INCONCLUSIVE" "E1: the read-out prints the development rule's result" cat "${F1}"
run E1p_two_readers_readout 0 "^- Two readers:" "E1: the read-out prints the two-reader statement beside its outcome" cat "${F1}"
run E1n_slot_reuse_readout 0 "^- Slot use \(SLOT_REUSE_RULING\): the development rule used" "E1: the read-out prints the slot-reuse statement beside its outcome" cat "${F1}"
run E2k_disclosure_on_failed_binding 0 "^- Third candidate \(N3M05_NATIVE_BINDING_RULING; USER_THIRD_LOOK_RULING\)" "E2: the disclosure is printed when the binding fails too (labelled outcome)" cat "${T}/E2_builder_kwargs_off.md"
absent E1r_no_user_or_parent_defect "no USER_THIRD_LOOK_RULING line naming this sha predates|does not name both parents|USER_THIRD_LOOK_RULING lines naming|does not name the USER_THIRD_LOOK_RULING" "${F1}" "E1: the user decision line and the attestation's parents raise nothing for the bound reading"
# ---------------------------------------------------------------- 4. the user's decision line and the merged attestation (v3t)
OTHER64=$(printf 'ab%.0s' {1..32})
mk_mirror E29 "${BKW_NATIVE}" "${CODE_URI}" yes ok
grep -v ' USER_THIRD_LOOK_RULING ' "${T}/rulings_E29.txt" > "${T}/rulings_E29_nouser.txt"   # no user decision line
mk_mirror E30 "${BKW_NATIVE}" "${CODE_URI}" yes ok
UL30="$(userline '2026-12-02 07:50:00 EST' | sed "s/${NSHA}/${OTHER64}/")"   # the user's line names another sha
{ echo "${UL30}"; printf '%s %s\n' '2026-12-02 08:00:00 EST' "$(fill_binding "${UL30}")"; sed -n '3,$p' "${T}/rulings_E30.txt"; } > "${T}/rulings_E30_othersha.txt"
mk_mirror E31 "${BKW_NATIVE}" "${CODE_URI}" yes ok
{ head -n 1 "${T}/rulings_E31.txt"; cat "${T}/rulings_E31.txt"; } > "${T}/rulings_E31_two.txt"   # two user lines naming this sha
mk_mirror E32 "${BKW_NATIVE}" "${CODE_URI}" yes ok
UL32="$(userline '2026-12-02 08:10:00 EST')"   # the user's line after the binding ruling, which names it
{ echo "${UL32}"; printf '%s %s\n' '2026-12-02 08:00:00 EST' "$(fill_binding "${UL32}")"; sed -n '3,$p' "${T}/rulings_E32.txt"; } > "${T}/rulings_E32_late_user.txt"
mk_mirror E33 "${BKW_NATIVE}" "${CODE_URI}" yes ok
sed '1s/(SYNTHETIC test line;/(SYNTHETIC test line, edited after the ruling;/' "${T}/rulings_E33.txt" > "${T}/rulings_E33_edited_user.txt"   # the ruling names the old line's sha256
mk_mirror E34 "${BKW_NATIVE}" "${CODE_URI}" yes ok
sed -i "s/${ATS}/$(sha256sum "${T}/attestation_noparents.json" | cut -c1-64)/" "${T}/attempts_E34.tsv"   # the registered attestation names no parents
run E29_no_user_line 0 "NOT A GATE VERDICT: local test mirror; logs/gate_v3/rulings.txt holds 0 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16}" \
  "E29 no USER_THIRD_LOOK_RULING line: the freeze fails (outside the mirror the shell stops before reading anything)" shell_run E29 "${RPRE}" "${T}/rulings_E29_nouser.txt"
run E30_user_line_other_sha 0 "holds 0 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16}" "E30 a user line naming another sha does not authorise this one" shell_run E30 "${RPRE}" "${T}/rulings_E30_othersha.txt"
run E31_two_user_lines 0 "holds 2 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16}" "E31 two user lines naming this sha: refused (exactly one)" shell_run E31 "${RPRE}" "${T}/rulings_E31_two.txt"
run E32_user_line_after_ruling 0 "the USER_THIRD_LOOK_RULING line does not predate the N3M05_NATIVE_BINDING_RULING line" "E32 the user's line dated after the binding ruling: refused" shell_run E32 "${RPRE}" "${T}/rulings_E32_late_user.txt"
run E33_user_line_edited 0 "does not name the USER_THIRD_LOOK_RULING line's sha256" "E33 the user's line edited after the binding ruling named its digest: refused" shell_run E33 "${RPRE}" "${T}/rulings_E33_edited_user.txt"
run E34_attestation_without_parents 0 "the attestation does not name both parents' sha256 values, the merge tool's sha256 and the merge job" "E34 a registered attestation without the merge parents: labelled" shell_run E34 "${RPRE}" "" "${T}/attestation_noparents.json"
mk_mirror E35 "${BKW_NATIVE}" "${CODE_URI}" yes ok
sed -i '1s/^2026-12-02 09:00:00 EST/2026-12-02 07:00:00 EST/' "${T}/geomledger_E35/sha_${NSHA:0:16}__geom/attempt1/ATTEMPT"   # geometry reserved before the ruling
mk_mirror E36 "${BKW_NATIVE}" "${CODE_URI}" yes ok
cp "${T}/attestation_synthetic.json" "${T}/attestation_copy_E36.json"; echo ' ' >> "${T}/attestation_copy_E36.json"   # same statements, not the registered bytes
mk_mirror E37 "${BKW_NATIVE}" "${CODE_URI}" yes ok
UL37="2026-12-02 07:50:00 EST USER_THIRD_LOOK_RULING (SYNTHETIC) the user declined a third R1-dev reading of n3m05 weights sha256 ${NSHA}"   # names the sha, no affirmative phrase
{ echo "${UL37}"; printf '%s %s\n' '2026-12-02 08:00:00 EST' "$(fill_binding "${UL37}")"; sed -n '3,$p' "${T}/rulings_E37.txt"; } > "${T}/rulings_E37_declined.txt"
mk_mirror E38 "${BKW_NATIVE}" "${CODE_URI}" yes ok
sed -i 's/SYNTHETIC registration, 1 shard(s)/SYNTHETIC registration, 2 shard(s)/' "${T}/attempts_E38.tsv"   # a form that is neither pinned form
run E35_geometry_reserved_before_ruling 0 "^- geometry attempt 1 \(n3m05_3c1d7039\): INVALID \(reserved at 2026-12-02 07:00:00 EST, not after the N3M05_NATIVE_BINDING_RULING line" "E35 a geometry attempt reserved before the binding ruling does not count" shell_run E35
run E36_attestation_not_registered 0 "the attestation given is not the registered one" "E36 an attestation file with the right statements but not the registered bytes: labelled, candidate not read" shell_run E36 "${RPRE}" "" "${T}/attestation_copy_E36.json"
run E37_declining_user_line 0 "holds 0 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16}" "E37 a user line that names the sha without the affirmative phrase authorises nothing" shell_run E37 "${RPRE}" "${T}/rulings_E37_declined.txt"
run E38_unpinned_form 0 "the registration names no pinned form" "E38 a registration note of 2 shard(s): not a pinned form, labelled" shell_run E38
run R13_readout_wrong_sha_native_label 1 "label n3m05_native is read only with weights sha 3c1d7039" "read-out: another sha under the native label is refused" \
  "${PY}" -B -I "${GVS}/gate_readout_v3t.py" --native-ruled --no-qa x --candidate-sha "$(printf 'ab%.0s' {1..32})" --candidate-label n3m05_native
mk_mirror E39 "${BKW_NATIVE}" "${CODE_URI}" yes ok
{ cat "${T}/rulings_E39.txt"; echo "2026-12-02 08:20:00 EST USER_THIRD_LOOK_RULING (SYNTHETIC) the user withdrew the decision on n3m05 weights sha256 ${NSHA}"; } > "${T}/rulings_E39_withdrawn.txt"   # a later contradicting record
mk_mirror E40 "${BKW_NATIVE}" "${CODE_URI}" yes ok
echo "n3m05_other" > "${T}/geomledger_E40/sha_${NSHA:0:16}__geom/attempt1/LABEL"   # not the ruled geometry label
G40="${T}/mirror_E40/cmu-gpucloud-jjyeung/spatial_v2/gate_v2"; mkdir -p "${G40}/n3m05_other/geom_v2_1"; for f in geom_summary.json geom_k1_heldout.json geom_hab90_per_episode.json; do cp "${G40}/n3m05_3c1d7039/geom_v2_1/${f}" "${G40}/n3m05_other/geom_v2_1/${f}"; done   # its files exist, so only the label decides
run E39_contradicting_user_record 0 "holds 1 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16} affirmatively and 2 mentioning it" "E39 a later record contradicting the affirmative line: refused" shell_run E39 "${RPRE}" "${T}/rulings_E39_withdrawn.txt"
run E40_geometry_other_label 0 "^- geometry attempt 1 \(n3m05_other\): INVALID \(not the ruled label n3m05_3c1d7039" "E40 a geometry attempt under another label does not count" shell_run E40
for n in E29 E30 E31 E36 E37 E39; do
  absent "${n}b_candidate_not_read" "^- provenance candidate: " "$(ls -1 "${T}/${n}"_*.md | head -1)" "${n}: without the user's line for this sha the candidate's tar is never fetched or read"
done
for n in E29 E30 E31 E32 E33 E34 E35 E36 E37 E38 E39 E40; do
  absent "${n}c_no_unlabelled_outcome" "^OUTCOME: (1S|1W|2|3|PENDING)" "$(ls -1 "${T}/${n}"_*.md | head -1)" "${n}: no unlabelled outcome line"
done
run R11_shell_refuses_without_user_line 1 "^FATAL: logs/gate_v3/rulings.txt holds 0 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16} .*no gate verdict is printed and nothing is read" \
  "real mode (no mirror) against the live rulings file, which holds no user decision line: the shell stops before reading anything" \
  bash "${GVS}/gate_verdict_v3t.sh" n3m05_native "${NSHA}" "${B}/${RPRE}" "${WS}/stage/n3m05_gate/attestation_n3m05_native.json"
run R12_readout_freeze_needs_user_line 0 "^\(False, .0 USER_THIRD_LOOK_RULING lines naming ${NSHA:0:16}" "the read-out's own freeze check, against the live rulings file, fails first on the missing user decision line" \
  "${PY}" -B -I -c "import importlib.util as u; s=u.spec_from_file_location('ro', '${GVS}/gate_readout_v3t.py'); m=u.module_from_spec(s); s.loader.exec_module(m); print(m.native_freeze_ok())"
for n in E1 E2 E3 E4 E5 E6 E7 E8 E9 E10 E11 E12 E13 E14 E15 E16 E17 E18 E19 E20 E21 E22 E23 E24 E25 E26 E27 E28 E29 E30 E31 E32 E33 E34 E35 E36 E37 E38 E39 E40; do
  f=$(ls -1 "${T}/${n}"_*.md 2>/dev/null | grep -v -e _no_per_item_files -e _title_discloses | head -1)
  run "${n}_title_discloses" 0 "^# Gate v3 verdict \(v3t, N3M05_NATIVE_BINDING_RULING\): n3m05_native \[third candidate read on R1-dev, after two verdicts; merged recipe: language model = 0\.5 x N3 \+ 0\.5 x the matched control; strength 0\.5 kept among three on development data; development rule INCONCLUSIVE on a habit band the control also fails\]" \
    "${n}: the verdict's first line names the third candidate, the merged recipe, the selection and the development rule" head -1 "${f}"
done
for f in "${T}"/E*.md; do
  absent "geometry_sentence_$(basename "${f}" .md)" "the geometry stages, as trained, improve question answering on R1-dev|^- Claim qualifier: the unchanged v1.2b checkpoint|the answers use the geometry pathway needs|^- Geometry sentence" "${f}" \
    "$(basename "${f}" .md): no geometry sentence and no geometry-sentence line (MERGE_CLAIM_RULING), nor the primary's qualifier"
done
echo >> "${SUM}"
if [ "${NFAIL}" = 0 ]; then echo "ALL_TESTS_PASS" >> "${SUM}"; else echo "SOME_TESTS_FAIL (${NFAIL})" >> "${SUM}"; fi
echo "tests written to ${T}" | tee -a "${SUM}"
cp "${SUM}" "${KEEP}/${UTC}_SUMMARY.md"; echo "work directory ${T} (SUMMARY copied to ${KEEP}/${UTC}_SUMMARY.md)" > "${KEEP}/${UTC}_POINTER.txt"
cat "${SUM}"
[ "${NFAIL}" = 0 ]
