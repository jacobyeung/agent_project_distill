#!/usr/bin/env bash
# v3t (stage/n3m05_gate/make_gate_v3t.py): gate_verdict_v3s.sh (968c4feb, ruled in S3NN_NATIVE_BINDING_RULING) with
# n3m05's identity, the merged-candidate checks of gate_v3m (attestation names both parents, the merge tool and job;
# MERGE_CLAIM_RULING words), the four disclosures, and the user's decision: without exactly one USER_THIRD_LOOK_RULING
# line naming this sha, earlier than the binding ruling (which names its sha256), it stops before reading anything.
# Gate v3t verdict for n3m05_native only: gate_verdict_v3.sh (frozen, 7d201325) changed only for N3M05_NATIVE_BINDING_RULING
# items (1) label/sha exception and ruled prefixes, (2) native-layout slot ledger with summary, job-id and job-log checks,
# (4) candidate configuration binding, (5) freeze on the ruling line and FROZEN_MANIFEST_V3T.sha256, ruling before
# registration, verdict and lock directory (stage/n3m05_gate/make_gate_v3t.py; diff beside it).
#   bash gate_verdict_v3t.sh n3m05_native 3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129 <registered prefix> <attestation.json>
# Verdicts: logs/n3m05_gate/verdict_v3t_<label>/<UTC>/verdict.md. Below: the frozen shell's own description.
# Gate v3 verdict for one candidate on R1-dev, from results already on GCS (run on Trinity; CPU; a few minutes).
#   bash gate_verdict_v3.sh <label> <candidate_weights_sha256> <candidate_r1dev_eval_gcs_dir> <attestation.json>
# Specification: stage/gate_v3/GATE_V3.md (rules V1-V7). Copied from stage/gate_v2/gate_verdict_v2_1.sh and changed:
#   - freeze (V5.2 rule 7): sha256(GATE_V3.md) must equal the GATE_FIXED line of logs/gate_v3/status.txt, GATE_V3.md must
#     name the sha256 of FROZEN_MANIFEST.sha256, the manifest must list the required files and every one must verify;
#     otherwise the script stops before reading anything (local test mode: it continues, labelled NOT A GATE VERDICT).
#   - read order and attempts (V5.2 rules 1-2): the candidate's read must be registered in logs/gate_v3/r1dev_attempts.tsv
#     (registration time after GATE_FIXED) and its result prefix must be the one given here; references read their declared
#     prefixes or a ledger re-run (select_inputs_v3.py).
#   - no per-item file is written (V7): the read-out reads each receipts tar into memory; this script lists prefixes, and
#     fetches only B1' job logs, geometry and slot summaries.
#   - B1' (V1.3): for each reading, the one job log under its live-log prefix whose DONE line names the result prefix; an
#     incomplete listing or download leaves the reading unbound (INVALID), never "unique".
#   - geometry and slot (A3.2 as kept by V3.4-V3.5): attempts only from logs/gate_v2/reservations_v2_1, accepted only when
#     bound to this candidate's and v1.1's shas; v1.1's references and the tolerance file must match pinned digests.
#   - job logs are streamed and only their event lines (DONE, B1P_STAGE_OK, Bundle SHA-256 verified) reach disk; a listing or
#     download failure is a transport state (PENDING; re-run this script), never an invalid evaluation.
#   - the LR 1e-5 exception (V2.1) is read only from the orchestrator's ruling line in logs/gate_v3/rulings.txt.
# Local test mode (never a gate verdict): GATE_V3_LOCAL_GCS=<dir> reads gs://<bucket>/<path> from <dir>/<bucket>/<path>;
# GATE_V3_CONSTRUCTED=1 passes --constructed-test; GATE_V3_ACCEPT, GATE_V3_ATTEMPTS and GATE_V3_RULINGS replace the status
# file, the ledger and the rulings file.
# Every invocation writes into a fresh directory logs/gate_v3/verdict_v3_<label>/<UTC>/ (small files only); output verdict.md.
set -euo pipefail
LABEL="${1:?label}"; CSHA="${2:?candidate sha256}"; CAND_R1="${3:?candidate R1-dev eval dir}"; ATTEST="${4:?attestation json}"
[[ "${CSHA}" =~ ^[0-9a-f]{64}$ ]] || { echo "FATAL: candidate sha256 must be 64 hex" >&2; exit 2; }
[[ "${LABEL}" =~ ^[A-Za-z0-9_]+$ ]] || { echo "FATAL: label must be [A-Za-z0-9_]+" >&2; exit 2; }
case "${CSHA}" in  # V5.2 rule 6: a reference arm is never a gate candidate
  9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad|017d6fcd99c21be1711b2e8a2136e2d9def97fd935553ec346660f7977ed7aa4|\
  c0cb4050368be98e8660fe850b6b7899e53c8f683245c8dd25ddee03ebb2970e|2ecaebaba084aadf6e3cb18f2a4c8db66629a2128d450462e99639de91e8d95b)
    echo "FATAL: ${CSHA:0:16} is a reference arm (v1.1, B0, v1.2b or B1'); read it with gate_readout_v3.py --reference-test" >&2; exit 2;;
esac
NATIVE_LABEL=n3m05_native
NATIVE_SHA=3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129
[ "${LABEL}" = "${NATIVE_LABEL}" ] && [ "${CSHA}" = "${NATIVE_SHA}" ] || { echo "FATAL: gate_verdict_v3t.sh reads only label ${NATIVE_LABEL} with sha ${NATIVE_SHA:0:16} (N3M05_NATIVE_BINDING_RULING); every other candidate uses stage/gate_v3/gate_verdict_v3.sh" >&2; exit 2; }
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
GV="${WS}/stage/gate_v3"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
B=gs://cmu-gpucloud-jjyeung/spatial_v2
LEDGER="${WS}/logs/gate_v2/reservations_v2_1"
GVN="${WS}/stage/n3m05_gate/gate_v3t"
SLEDGER="${WS}/logs/n3m05_gate/reservations_native"   # N3M05_NATIVE_BINDING_RULING (2): native-layout slot attempts
VROOT="${WS}/logs/n3m05_gate"                          # N3M05_NATIVE_BINDING_RULING (5): verdicts and lock
NATIVE_CODE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/v12b_native_20261202/code/spatial_v2_code_s3_v11_r1dev_f5layout.tar.zst
NATIVE_CODE_SHA=5333ddb64e4799e3d08c2ba82364fc7cda89abf955f8cdf431b605df8ff1c9fa
NATIVE_SLOT_CODE_SHA=05b3cfd1fd970cc900d6ef64fc34d7a2388e6f839c6c29fd946f0db5c0e24ff8
NATIVE_LAYOUT="--bundle-vis-placement user_turn --bundle-vis-markers on --bundle-mrope native"
NATIVE_PRE=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/n3m05_native_3c1d7039   # attempt 1; a V5.2 rule 2 re-run uses ${NATIVE_PRE}_r2
NATIVE_LIVE=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/live_logs/n3m05_native_3c1d7039
ATT="${WS}/logs/gate_v3/r1dev_attempts.tsv"
ACCEPT="${WS}/logs/b1prime/accept_status.txt"
RULINGS="${WS}/logs/gate_v3/rulings.txt"
V11SHA=9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad
REQUIRED="gate_readout_v3.py gate_verdict_v3.sh select_inputs_v3.py geom_compare_v3.py slot_compare_v3.py"
PIN_GEOM_SUMMARY=9abfd3064d26ae9bf80c08efaa0f613618532d4e1581d0be7b83eebfbd4cb51b
PIN_GEOM_K1=d81e2689e9d71b52c208d5403b427c301b4d10d506bbed511bba92a6e2e63426
PIN_GEOM_HAB=25380ca83ede916ee37ec9c301d1f2d20b216d1b38c4c431eb2d58e604981baf
PIN_SLOT_V11=1a8d0e27e8ecccd4a0bba9485b6ed54b9e0cb5f59bdc25246031fe5e306a95fa
PIN_TOL=7d423ff18520d5e737ea32eaf4698c021728388b9b89adec3dea58c128a31bb3
TOLF="${WS}/stage/r0dev_eval/code/spatial_v2/eval_g3_gate.py"
LOCAL="${GATE_V3_LOCAL_GCS:-}"
if [ -n "${LOCAL}" ]; then ACCEPT="${GATE_V3_ACCEPT:-${ACCEPT}}"; ATT="${GATE_V3_ATTEMPTS:-${ATT}}"; RULINGS="${GATE_V3_RULINGS:-${RULINGS}}"; fi
if [ -n "${LOCAL}" ]; then SLEDGER="${GATE_V3T_SLOT_LEDGER:-${SLEDGER}}"; VROOT="${GATE_V3T_VERDICT_ROOT:-${VROOT}}"; fi
GWATCH="${WS}/logs/gate_v2/watch_jobs_v2_1.txt"; CONFIRM="${WS}/logs/n3m05_gate/status.txt"
if [ -n "${LOCAL}" ]; then LEDGER="${GATE_V3T_GEOM_LEDGER:-${LEDGER}}"; GWATCH="${GATE_V3T_GEOM_WATCH:-${GWATCH}}"; CONFIRM="${GATE_V3T_CONFIRM_FILE:-${CONFIRM}}"; fi   # tests only (local mirror, never a verdict)
sha() { sha256sum "$1" | cut -c1-64; }
NOTV=""
add_notv() { NOTV="${NOTV:+${NOTV}; }$1"; }
[ -n "${LOCAL}" ] && add_notv "local test mirror"
# ---- freeze (V5.2 rule 7): before anything is read ----
FIXED=$(grep -E "^[0-9-]+ [0-9:]+ E[SD]T GATE_FIXED [0-9a-f]{64}$" "${WS}/logs/gate_v3/status.txt" | tail -1 || true)
FREEZE_ERR=""
if [ -z "${FIXED}" ]; then FREEZE_ERR="gate not frozen (no GATE_FIXED line)"
elif [ "$(sha "${GV}/GATE_V3.md")" != "${FIXED##* }" ]; then FREEZE_ERR="GATE_V3.md differs from its GATE_FIXED hash"
else
  NAMED=$(grep -oE 'Frozen tool manifest: `FROZEN_MANIFEST\.sha256` sha256 `[0-9a-f]{64}`' "${GV}/GATE_V3.md" || true)
  if [ "$(printf '%s' "${NAMED}" | grep -c .)" != 1 ] || [ ! -s "${GV}/FROZEN_MANIFEST.sha256" ] \
     || [ "$(printf '%s' "${NAMED}" | grep -oE '[0-9a-f]{64}')" != "$(sha "${GV}/FROZEN_MANIFEST.sha256")" ]; then
    FREEZE_ERR="FROZEN_MANIFEST.sha256 is missing or not the one GATE_V3.md names in its designated field"
  elif grep -vqE '^[0-9a-f]{64}  [A-Za-z0-9_.]+$' "${GV}/FROZEN_MANIFEST.sha256"; then
    FREEZE_ERR="FROZEN_MANIFEST.sha256 has a malformed line"
  else
    for f in ${REQUIRED}; do
      [ "$(awk -v f="${f}" '$2 == f' "${GV}/FROZEN_MANIFEST.sha256" | wc -l)" = 1 ] || FREEZE_ERR="FROZEN_MANIFEST.sha256 does not list ${f} exactly once"
    done
    [ -n "${FREEZE_ERR}" ] || ( cd "${GV}" && sha256sum --quiet --strict -c FROZEN_MANIFEST.sha256 ) >/dev/null 2>&1 || FREEZE_ERR="tool files differ from FROZEN_MANIFEST.sha256"
  fi
fi
# USER_THIRD_LOOK_RULING: a third R1-dev reading is the user's decision. Exactly one anchored decision line naming this
# weights sha256 as a whole field must exist; it is checked before every ruling check, so without it the shell stops before
# reading anything (outside the local test mirror). It must predate the binding ruling, whose line must name the decision
# line's sha256 ("user decision line sha256 <hex>"), the orchestrator's confirmation and the registration (checked below).
ULINE=""; UL_T=""; ULSHA=""
UL_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} E[SD]T USER_THIRD_LOOK_RULING '
if [ -z "${FREEZE_ERR}" ]; then
  ULINE=$( (grep -E "${UL_RE}" "${RULINGS}" 2>/dev/null || true) | (grep -E "authorises one third R1-dev reading, of n3m05 weights sha256 ${NATIVE_SHA}, under GATE_V3\.md unchanged\$" || true) )
  NUL=$(printf '%s' "${ULINE}" | grep -c . || true)
  NALL=$( (grep -E "${UL_RE}" "${RULINGS}" 2>/dev/null || true) | grep -cF -- "${NATIVE_SHA}" || true)
  if [ "${NUL}" != 1 ] || [ "${NALL}" != 1 ]; then
    FREEZE_ERR="logs/gate_v3/rulings.txt holds ${NUL:-0} USER_THIRD_LOOK_RULING lines naming ${NATIVE_SHA:0:16} affirmatively and ${NALL:-0} mentioning it; exactly one affirmative line, the user's decision to read a third checkpoint on R1-dev, is needed"
    ULINE=""
  else
    ULSHA=$(printf '%s' "${ULINE}" | sha256sum | cut -c1-64)
    UL_T=$(date -d "${ULINE:0:19} ${ULINE:20:3}" +%s 2>/dev/null || true)
    [ -n "${UL_T}" ] || FREEZE_ERR="the USER_THIRD_LOOK_RULING line's time is unreadable"
  fi
fi
# N3M05_NATIVE_BINDING_RULING (5): exactly one ruling line, naming this tool's manifest, both builds, the switches and the
# result prefix; its time must precede the candidate's registration (checked below)
NRULE_LINE=""; NRULE_T=""
if [ -z "${FREEZE_ERR}" ]; then
  NRL=$(grep -cE '^[0-9-]+ [0-9:]+ E[SD]T N3M05_NATIVE_BINDING_RULING ' "${RULINGS}" 2>/dev/null || true)
  NMS=$( (grep -E '^[0-9-]+ [0-9:]+ E[SD]T N3M05_NATIVE_BINDING_RULING ' "${RULINGS}" 2>/dev/null || true) | grep -oE 'manifest sha256 [0-9a-f]{64}([^0-9a-f]|$)' | awk '{print substr($3,1,64)}' || true)
  if [ "${NRL}" != 1 ] || [ "$(printf '%s' "${NMS}" | grep -c .)" != 1 ]; then
    FREEZE_ERR="logs/gate_v3/rulings.txt holds ${NRL:-0} N3M05_NATIVE_BINDING_RULING lines; exactly one, naming one manifest sha256, is needed"
  elif [ ! -s "${GVN}/FROZEN_MANIFEST_V3T.sha256" ] || [ "$(sha "${GVN}/FROZEN_MANIFEST_V3T.sha256")" != "${NMS}" ]; then
    FREEZE_ERR="FROZEN_MANIFEST_V3T.sha256 is missing or not the one the ruling names"
  elif grep -vqE '^[0-9a-f]{64}  [A-Za-z0-9_.]+$' "${GVN}/FROZEN_MANIFEST_V3T.sha256"; then
    FREEZE_ERR="FROZEN_MANIFEST_V3T.sha256 has a malformed line"
  else
    for f in gate_verdict_v3t.sh gate_readout_v3t.py; do
      [ "$(awk -v f="${f}" '$2 == f' "${GVN}/FROZEN_MANIFEST_V3T.sha256" | wc -l)" = 1 ] || FREEZE_ERR="FROZEN_MANIFEST_V3T.sha256 does not list ${f} exactly once"
    done
    [ -n "${FREEZE_ERR}" ] || ( cd "${GVN}" && sha256sum --quiet --strict -c FROZEN_MANIFEST_V3T.sha256 ) >/dev/null 2>&1 || FREEZE_ERR="v3t tool files differ from FROZEN_MANIFEST_V3T.sha256"
  fi
  if [ -z "${FREEZE_ERR}" ]; then
    NRULE_LINE=$(grep -E '^[0-9-]+ [0-9:]+ E[SD]T N3M05_NATIVE_BINDING_RULING ' "${RULINGS}")
    NRULE_T=$(date -d "${NRULE_LINE:0:19} ${NRULE_LINE:20:3}" +%s 2>/dev/null || true)
    for w in " ${NATIVE_SHA} " "${NATIVE_CODE_SHA}" "${NATIVE_SLOT_CODE_SHA}" "${NATIVE_LAYOUT}" " ${NATIVE_PRE} " " ${NATIVE_LIVE} "; do
      grep -qF -- "${w}" <<< "${NRULE_LINE}" || FREEZE_ERR="the N3M05_NATIVE_BINDING_RULING line does not name ${w} as a whole field"
    done
    [ -n "${FREEZE_ERR}" ] || grep -qF -- "user decision line sha256 ${ULSHA})" <<< "${NRULE_LINE}" \
      || FREEZE_ERR="the N3M05_NATIVE_BINDING_RULING line does not name the USER_THIRD_LOOK_RULING line's sha256 (${ULSHA:0:16}...)"
    if [ -z "${FREEZE_ERR}" ] && { [ -z "${UL_T}" ] || [ -z "${NRULE_T}" ] || [ "${UL_T}" -ge "${NRULE_T}" ]; }; then
      FREEZE_ERR="the USER_THIRD_LOOK_RULING line does not predate the N3M05_NATIVE_BINDING_RULING line"
    fi
  fi
fi
if [ -n "${FREEZE_ERR}" ]; then
  [ -n "${LOCAL}" ] || { echo "FATAL: ${FREEZE_ERR}; no gate verdict is printed and nothing is read" >&2; exit 2; }
  add_notv "${FREEZE_ERR}"
fi
mkdir -p "${VROOT}"
exec 9> "${VROOT}/verdict_v3t_${LABEL}.lock"
flock -n 9 || { echo "FATAL: another verdict run for ${LABEL} is active" >&2; exit 2; }
D="${VROOT}/verdict_v3t_${LABEL}/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$(dirname "${D}")"
mkdir "${D}"  # fails if another invocation made the same directory
lpath() { local u="${1#gs://}"; echo "${LOCAL%/}/${u}"; }
g_ls() {  # <gs uri or prefix/> -> object uris; rc 0 present, 1 absent, 2 error
  if [ -n "${LOCAL}" ]; then
    local p; p=$(lpath "$1")
    if [[ "$1" == */ ]]; then
      [ -d "${p}" ] || return 1
      local f any=0; for f in "${p}"*; do [ -f "${f}" ] && { echo "gs://${f#${LOCAL%/}/}"; any=1; }; done
      [ "${any}" = 1 ] || return 1; return 0
    fi
    [ -f "${p}" ] && { echo "$1"; return 0; }; return 1
  fi
  local out rc=0
  out=$("${G}" storage ls "$1" 2>"${D}/.ls_err") || rc=$?
  [ "${rc}" = 0 ] && { printf '%s\n' "${out}"; return 0; }
  grep -q 'matched no objects' "${D}/.ls_err" && return 1
  return 2
}
g_time() {  # <gs object> -> creation time as epoch seconds, or nothing
  if [ -n "${LOCAL}" ]; then stat -c %Y "$(lpath "$1")" 2>/dev/null || true; return 0; fi
  local t; t=$("${G}" storage ls -l "$1" 2>/dev/null | awk 'NF>=3 && $2 ~ /^[0-9]{4}-/ {print $2; exit}' || true)
  [ -n "${t}" ] && date -d "${t}" +%s 2>/dev/null || true
}
g_cp() { if [ -n "${LOCAL}" ]; then cp "$(lpath "$1")" "$2"; else "${G}" storage cp "$1" "$2" >/dev/null 2>&1; fi; }
# The launcher's own event grammar: log() lines "[UTC] DONE: <prefix>/merged_receipt.json (<model label>)" and
# "[UTC] Bundle SHA-256 verified: <sha>", and the stage block's bare "B1P_STAGE_OK <UTC> elapsed_s=<n> sha256=<sha> ...".
EV_LOG='^\[[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\] (DONE: gs://[^ ]+/merged_receipt\.json \((bundle [0-9a-f]{64}|hf_baseline [^ ()]+)\)|Bundle SHA-256 verified: [0-9a-f]{64})$'
EV_STAGE='^B1P_STAGE_OK [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z elapsed_s=[0-9]+ sha256=[0-9a-f]{64}( |$)'
g_events() {  # <gs object> -> only its event lines, stage lines cut to their fields; rc 3 on transport (nothing else reaches disk)
  local out rc=0
  if [ -n "${LOCAL}" ]; then out=$(cat "$(lpath "$1")" 2>/dev/null) || rc=3
  else out=$("${G}" storage cat "$1" 2>/dev/null) || rc=3; fi
  [ "${rc}" = 0 ] || return 3
  { grep -E "${EV_LOG}" <<< "${out}" || true; } 
  { grep -E "${EV_STAGE}" <<< "${out}" || true; } | sed -E 's/^(B1P_STAGE_OK [^ ]+ elapsed_s=[0-9]+ sha256=[0-9a-f]{64}).*/\1/'
}
job_events() {  # <live-log prefix> <result prefix> <out file> [bundle sha] -> JOB_STATE ok|none|many|transport
  local live="$1" uri="$2" out="$3" want="DONE: ${2%/}/merged_receipt.json (" objs rc=0 n=0 ev
  [ -n "${4:-}" ] && want="${want}bundle $4)"
  : > "${out}"; JOB_STATE=none
  objs=$(g_ls "${live%/}/" 2>/dev/null) || rc=$?
  [ "${rc}" = 2 ] && { JOB_STATE=transport; return 0; }
  for obj in $(printf '%s\n' "${objs}" | grep -E '/job_[0-9]+\.out$' || true); do
    ev=$(g_events "${obj}") || { JOB_STATE=transport; : > "${out}"; return 0; }
    if grep -qF -- "${want}" <<< "${ev}"; then n=$((n + 1)); printf '%s\n' "${ev}" >> "${out}"; fi
  done
  # many: every matching log's events stay, so the read-out sees two completions (INVALID), never "not published yet"
  if [ "${n}" = 1 ]; then JOB_STATE=ok; elif [ "${n}" -gt 1 ]; then JOB_STATE=many; fi
}
code_staging() {  # <live prefix> <result prefix> <out> -> CODE_STATE ok|transport|<reason> (N3M05_NATIVE_BINDING_RULING (4))
  # the job whose own stdout log carries the DONE line must have logged, in the same log, the ruled code build pinned and
  # verified with its job id and the verified code root, and its stderr log must show that one code tar staged; only the
  # matched lines reach disk
  local live="$1" uri="$2" out="$3" objs rc=0 n=0 ev id o e outl pinl donel errl errs allc base
  local want_done="DONE: ${2%/}/merged_receipt.json (bundle ${CSHA})"
  base="$(basename "${NATIVE_CODE_URI}")"
  : > "${out}"; CODE_STATE="no job log names the result prefix"
  objs=$(g_ls "${live%/}/" 2>/dev/null) || rc=$?
  [ "${rc}" = 2 ] && { CODE_STATE=transport; return 0; }
  for obj in $(printf '%s\n' "${objs}" | grep -E '/job_[0-9]+\.out$' || true); do
    ev=$(g_events "${obj}") || { CODE_STATE=transport; : > "${out}"; return 0; }
    grep -qF -- "${want_done}" <<< "${ev}" || continue
    n=$((n + 1)); id=$(basename "${obj}" .out); id="${id#job_}"
    if [ -n "${LOCAL}" ]; then
      o=$(cat "$(lpath "${obj}")" 2>/dev/null) || { CODE_STATE=transport; return 0; }
      e=$(cat "$(lpath "${obj%.out}.err")" 2>/dev/null) || { CODE_STATE="job_${id}.err is missing"; continue; }
    else
      o=$("${G}" storage cat "${obj}" 2>/dev/null) || { CODE_STATE=transport; return 0; }
      e=$("${G}" storage cat "${obj%.out}.err" 2>/dev/null) || { CODE_STATE="job_${id}.err is missing or unreadable"; continue; }
    fi
    donel=$(sed -E 's/^\[[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\] //' <<< "${o}" | grep -cxF -- "${want_done}" || true)
    outl=$(grep -cxF "[orch_submit] verified code at /tmp/orch_${id}/code; CODE_ROOT=/tmp/orch_${id}/code" <<< "${o}" || true)
    pinl=$(grep -cxF "[orch_submit] code tar pinned and verified: ${NATIVE_CODE_URI} sha256 ${NATIVE_CODE_SHA} job ${id}" <<< "${o}" || true)
    errl=$(grep -cxF "Copying ${NATIVE_CODE_URI} to file:///tmp/orch_${id}/stage/${base}" <<< "${e}" || true)
    errs=$(grep -cxF "Copying ${NATIVE_CODE_URI}.sha256 to file:///tmp/orch_${id}/stage/${base}.sha256" <<< "${e}" || true)
    allc=$(grep -cE "^Copying gs://[^ ]+ to file:///tmp/orch_${id}/stage/" <<< "${e}" || true)
    SUBID=$(grep -E '^[0-9-]+ [0-9:]+ E[SD]T CANDIDATE_SUBMITTED n3m05_native [0-9]+ HELD ' "${CONFIRM}" 2>/dev/null | grep -F -- " result ${2%/};" | awk '{print $6}' | sort -u || true)
    if [ "${SUBID}" != "${id}" ]; then CODE_STATE="job_${id} is not the job this lane submitted for ${2%/} (CANDIDATE_SUBMITTED: ${SUBID:-none}; N3M05_NATIVE_BINDING_RULING (4))"; continue; fi
    if [ "${donel}" = 1 ] && [ "${outl}" = 1 ] && [ "${pinl}" = 1 ] && [ "${errl}" = 1 ] && [ "${errs}" = 1 ] && [ "${allc}" = 2 ]; then
      printf '%s\n' "[orch_submit] code tar pinned and verified: ${NATIVE_CODE_URI} sha256 ${NATIVE_CODE_SHA} job ${id}" \
        "[orch_submit] verified code at /tmp/orch_${id}/code" "Copying ${NATIVE_CODE_URI} to file:///tmp/orch_${id}/stage/${base}" >> "${out}"
      CODE_STATE=ok
    else
      CODE_STATE="job_${id} shows ${donel} DONE, ${pinl} pinned-build, ${outl} verified-code, ${errl} ruled-build and ${errs} sidecar staging lines and ${allc} staged code objects (1, 1, 1, 1, 1 and 2 needed)"
    fi
  done
  [ "${n}" -gt 1 ] && CODE_STATE="${n} job logs name the result prefix"
  return 0
}
slot_job_events() {  # <label> <job id> <out> <fetched summary> -> SLOT_JOB_STATE ok|transport|<reason> (N3M05_NATIVE_BINDING_RULING (2))
  local sl="$1" j="$2" out="$3" t uri="${B}/gate_v2/$1/slot/job_$2.log" a b c d f same
  : > "${out}"
  if [ -n "${LOCAL}" ]; then t=$(cat "$(lpath "${uri}")" 2>/dev/null) || { SLOT_JOB_STATE="job_${j}.log is missing"; return 0; }
  else
    case "$(gcs_state "${uri}")" in absent) SLOT_JOB_STATE="job_${j}.log is missing"; return 0;; error) SLOT_JOB_STATE=transport; return 0;; esac
    t=$("${G}" storage cat "${uri}" 2>/dev/null) || { SLOT_JOB_STATE=transport; return 0; }
  fi
  a=$(grep -E "^host=[^ ]+ job=${j} kind=slot label=${sl} body=gate_job_body_v2_1_native " <<< "${t}" || true)
  b=$(grep -xF "[layout] code tar sha256 ${NATIVE_SLOT_CODE_SHA} switches ${NATIVE_LAYOUT}" <<< "${t}" || true)
  c=$(grep -E "^\[stage\] spatial_v2_code_s3_v11_r0dev_f5layout\.tar\.zst sha256 OK ${NATIVE_SLOT_CODE_SHA} " <<< "${t}" || true)
  d=$(grep -E "^\[slot\] eval_g3_gate start " <<< "${t}" | grep -F -- "${NATIVE_LAYOUT}" | grep -F -- "--expected-bundle-sha256 ${CSHA} " || true)
  f=$(grep -E "^SLOT_DONE label=${sl} " <<< "${t}" || true)
  # the summary the verdict compares must be the one block this job printed between its evaluator-exit line and SLOT_DONE
  same=$(printf '%s\n' "${t}" | "${PY}" -B -I -c 'import json,re,sys
L=sys.stdin.read().split("\n"); sl=sys.argv[2]
x=[i for i,l in enumerate(L) if l.startswith("[slot] eval_g3_gate exit ")]; d=[i for i,l in enumerate(L) if re.match(r"SLOT_DONE label="+re.escape(sl)+" ",l)]
p=None
if len(x)==1 and len(d)==1 and x[0]<d[0]:
    W=L[x[0]+1:d[0]]; s=[i for i,l in enumerate(W) if l=="{"]; e=[i for i,l in enumerate(W) if l=="}"]
    if len(s)==1 and len(e)==1 and s[0]<e[0]:
        try:
            p=json.loads("\n".join(W[s[0]:e[0]+1]))
        except Exception:
            p=None
print("SAME" if p is not None and p==json.load(open(sys.argv[1])) else "DIFFERENT")' "$4" "${sl}" 2>/dev/null || echo UNREADABLE)
  if [ "$(printf '%s' "${a}" | grep -c .)" = 1 ] && [ "$(printf '%s' "${b}" | grep -c .)" = 1 ] && [ "$(printf '%s' "${c}" | grep -c .)" = 1 ] \
     && [ "$(printf '%s' "${d}" | grep -c .)" = 1 ] && [ "$(printf '%s' "${f}" | grep -c .)" = 1 ] && [ "${same}" = SAME ]; then
    printf '%s\n' "${a%% start=*}" "${b}" "${c%% (*}" "${f%% (*}" >> "${out}"; SLOT_JOB_STATE=ok
  else
    SLOT_JOB_STATE="job_${j}.log lacks the native body's job/label, build, switch or completion lines, or the summary it printed is not the fetched one (${same})"
  fi
  return 0
}
gcs_state() { local rc=0; g_ls "$1" >/dev/null 2>&1 || rc=$?; case "${rc}" in 0) echo present;; 1) echo absent;; *) echo error;; esac; }
NOTES=()
one_tar() {  # <name> <gcs dir> -> prints the single eval7_receipts tar URI; a note otherwise
  local n="$1" u="$2" t cnt rc=0
  t=$(g_ls "${u%/}/") || rc=$?
  [ "${rc}" = 2 ] && { echo "${n}: LISTING ERROR under ${u} (transport; re-run this script, never the evaluation)" >> "${D}/notes"; return 1; }
  [ "${rc}" = 1 ] && { echo "${n}: no objects under ${u}" >> "${D}/notes"; return 1; }
  t=$(printf '%s\n' "${t}" | grep -E '/eval7_receipts_[^/]*\.tar$' || true)
  cnt=$(printf '%s' "${t}" | grep -c . || true)
  [ "${cnt}" = 1 ] || { echo "${n}: ${cnt} eval7_receipts tars under ${u} (exactly one needed)" >> "${D}/notes"; return 1; }
  echo "${t}"
}
fetch_obj() {  # <gcs object> <local path> -> prints the local path if present; nothing if confirmed absent; exit 3 on error
  local st; st=$(gcs_state "$1")
  [ "${st}" = absent ] && return 0
  [ "${st}" = error ] && { echo "LISTING ERROR: $1 (re-run this script)" >&2; return 3; }
  mkdir -p "$(dirname "${D}/$2")"
  g_cp "$1" "${D}/$2" && [ -s "${D}/$2" ] || { echo "DOWNLOAD ERROR: $1 (re-run this script)" >&2; return 3; }
  echo "${D}/$2"
}
fetch_geom() {  # <name> <label> -> prints the local dir, or nothing if no v2.1 summary exists; exit 3 on error
  local n="$1" l="$2" f got
  got=$(fetch_obj "${B}/gate_v2/${l}/geom_v2_1/geom_summary.json" "geom_${n}/geom_summary.json") || return 3
  [ -n "${got}" ] || return 0
  for f in geom_k1_heldout.json geom_hab90_per_episode.json; do
    got=$(fetch_obj "${B}/gate_v2/${l}/geom_v2_1/${f}" "geom_${n}/${f}") || return 3
    [ -n "${got}" ] || echo "${f} confirmed absent under gate_v2/${l}/geom_v2_1/" >> "${D}/geom_${n}/ABSENT"
  done
  echo "${D}/geom_${n}"
}
attempt_labels() {  # <kind> -> the ledger's labels in order (A3.2); slot from the native-layout ledger (N3M05_NATIVE_BINDING_RULING (2))
  local base="${LEDGER}"; [ "$1" = slot ] && base="${SLEDGER}"
  local dir="${base}/sha_${CSHA:0:16}__$1" n
  [ -e "${dir}/attempt1/LABEL" ] || return 0
  for n in 1 2; do [ -s "${dir}/attempt${n}/LABEL" ] && cat "${dir}/attempt${n}/LABEL"; done
  return 0
}
bound_verdict() {  # <verdict json> -> PASS, FAIL, INVALID (not this candidate's or v1.1's), MISSING or UNREADABLE
  [ -s "$1" ] || { echo MISSING; return 0; }
  "${PY}" -B -I -c 'import json,sys; d=json.load(open(sys.argv[1])); v=d.get("verdict"); print(v if d.get("candidate_bundle_sha256")==sys.argv[2] and d.get("v11_bundle_sha256")==sys.argv[3] else "INVALID")' \
    "$1" "${CSHA}" "${V11SHA}" 2>/dev/null || echo UNREADABLE
}
sel() {  # <arm> <declared uri> <declared live uri> -> sets SEL_URI, SEL_LIVE, SEL_ATT, SEL_REG, SEL_ATTEST or SEL_ERR
  local out; out=$("${PY}" -B -I "${GV}/select_inputs_v3.py" attempt "${ATT}" "$1" "$2" "$3" 2>&1) || out="ERROR the attempt selector failed: ${out##*$'\n'}"
  SEL_ERR=$(printf '%s\n' "${out}" | sed -n 's/^ERROR //p'); SEL_URI=$(printf '%s\n' "${out}" | sed -n 's/^URI //p')
  SEL_LIVE=$(printf '%s\n' "${out}" | sed -n 's/^LIVE //p'); SEL_ATT=$(printf '%s\n' "${out}" | sed -n 's/^ATTEMPT //p')
  SEL_REG=$(printf '%s\n' "${out}" | sed -n 's/^REGISTERED //p'); SEL_ATTEST=$(printf '%s\n' "${out}" | sed -n 's/^ATTEST //p')
}
# ---- B1' choice inputs (V2.1) and the LR 1e-5 export sha (V1.3) ----
MICRO_ARGS=(); EXPORT_ARGS=(); R0R=()
RULING=$( [ -s "${RULINGS}" ] && grep -E '^[0-9-]+ [0-9:]+ E[SD]T B1P_HI_UNAVAILABLE_RULING .+' "${RULINGS}" | tail -1 | cut -d' ' -f5- || true)
BOUT=$("${PY}" -B -I "${GV}/select_inputs_v3.py" b1p "${ACCEPT}" "${WS}/logs/b1prime/r0dev_readout" "${WS}/logs/b1prime/r0dev_readout_hi" "${RULING}" 2>&1) \
  || BOUT="ERROR the B1' input selector failed: ${BOUT##*$'\n'}"
while read -r k a b; do
  case "${k}" in
    MICRO) MICRO_ARGS+=(--b1p-r0dev-micro "${a}=${b}");;
    EXPORT) EXPORT_ARGS+=(--b1p-export-sha "${a}=${b}");;
    R0RECEIPT) R0R+=("${a}=${b}");;
    ERROR) MICRO_ARGS+=(--b1p-r0dev-micro "invalid=${a}"); NOTES+=("B1' input error: ${a} ${b}");;
  esac
done <<< "${BOUT}"
if [ -n "${RULING}" ]; then MICRO_ARGS+=(--b1p-hi-unavailable "${RULING}"); fi
# ---- R1-dev readings (V1.2, V5.2 rules 1-2): tar URIs only ----
QA=(--candidate-attestation "${ATTEST}")
sel "candidate:${CSHA:0:16}" "-" "-"
CTAR=""; CATT="${SEL_ATT}"; CREG="${SEL_REG}"; CATTEST="${SEL_ATTEST}"
if [ -n "${SEL_ERR}" ]; then NOTES+=("candidate: ${SEL_ERR}"); add_notv "candidate read not registered"
elif [ "${SEL_URI%/}" != "${CAND_R1%/}" ]; then echo "FATAL: the registered candidate prefix ${SEL_URI} is not ${CAND_R1}" >&2; exit 2
else
  # V5.2 rule 1: GATE_FIXED < registration <= receipts written; every time must be known, with or without a tar
  tf=$( [ -n "${FIXED}" ] && date -d "${FIXED:0:19} ${FIXED:20:3}" +%s 2>/dev/null || true)
  tr=$( [ -n "${SEL_REG}" ] && date -d "${SEL_REG}" +%s 2>/dev/null || true)
  if [ -z "${tf}" ] || [ -z "${tr}" ]; then add_notv "the GATE_FIXED or registration time is unknown"
  elif [ "${tr}" -le "${tf}" ]; then add_notv "candidate read registered before GATE_FIXED"; fi
  # N3M05_NATIVE_BINDING_RULING: the ruling predates the registration, and the registered prefixes are the ruled ones
  NATIVE_BAD=0
  R1REG=$(awk -F'\t' -v a="candidate:${CSHA:0:16}" '$1 == a && $2 == "1" {print $7; exit}' "${ATT}" 2>/dev/null || true)
  t1=$( [ -n "${R1REG}" ] && date -d "${R1REG}" +%s 2>/dev/null || true)
  R1PRE=$(awk -F'\t' -v a="candidate:${CSHA:0:16}" '$1 == a && $2 == "1" {print $3 "|" $4; exit}' "${ATT}" 2>/dev/null || true)
  if [ "${R1PRE}" != "${NATIVE_PRE}|${NATIVE_LIVE}" ]; then NATIVE_BAD=1; add_notv "attempt 1's registered prefixes are not the ruled ones"; fi
  CF_T=$(grep -E '^[0-9-]+ [0-9:]+ E[SD]T CANDIDATE_CONFIRMED n3m05_native( |$)' "${CONFIRM}" 2>/dev/null | head -n 1 | cut -c1-23 || true)
  cf=$( [ -n "${CF_T}" ] && date -d "${CF_T}" +%s 2>/dev/null || true)
  if [ -z "${cf}" ] || [ -z "${t1}" ] || [ "${cf}" -ge "${t1}" ]; then
    NATIVE_BAD=1; add_notv "CANDIDATE_CONFIRMED n3m05_native does not predate the candidate's registration (N3M05_NATIVE_BINDING_RULING (5))"
  fi
  if [ -z "${cf}" ] || [ -z "${NRULE_T}" ] || [ "${NRULE_T}" -ge "${cf}" ]; then
    NATIVE_BAD=1; add_notv "CANDIDATE_CONFIRMED n3m05_native is not after the N3M05_NATIVE_BINDING_RULING line (N3M05_NATIVE_BINDING_RULING (5))"
  fi
  NCL=$(grep -cE '^[0-9-]+ [0-9:]+ E[SD]T N3M05_NATIVE_CLAIM_RULING ' "${RULINGS}" 2>/dev/null || true)
  CL_T=$(grep -E '^[0-9-]+ [0-9:]+ E[SD]T N3M05_NATIVE_CLAIM_RULING ' "${RULINGS}" 2>/dev/null | head -n 1 | cut -c1-23 || true)
  cl=$( [ -n "${CL_T}" ] && date -d "${CL_T}" +%s 2>/dev/null || true)
  if [ "${NCL}" != 1 ] || [ -z "${cl}" ] || [ -z "${t1}" ] || [ "${cl}" -ge "${t1}" ]; then
    NATIVE_BAD=1; add_notv "exactly one N3M05_NATIVE_CLAIM_RULING line, written before the candidate's registration, is needed (N3M05_NATIVE_BINDING_RULING (5))"
  fi
  if [ -z "${UL_T}" ] || [ -z "${t1}" ] || [ -z "${tr}" ] || [ -z "${cf}" ] || [ "${UL_T}" -ge "${t1}" ] || [ "${UL_T}" -ge "${tr}" ] || [ "${UL_T}" -ge "${cf}" ]; then
    NATIVE_BAD=1; add_notv "no USER_THIRD_LOOK_RULING line naming this sha predates the orchestrator's confirmation and the candidate's registration (USER_THIRD_LOOK_RULING; N3M05_NATIVE_BINDING_RULING (5))"
  fi
  # MERGE_CLAIM_RULING (gate_v3m): the registered attestation names both parents; here also the merge tool and the merge job
  APAR=$("${PY}" -B -I -c 'import json,sys; d=json.load(open(sys.argv[1])); m=d.get("merge") or {}; p=m.get("parents_sha256") or {}; print("OK" if isinstance(p, dict) and len(p)==2 and sorted(p.values())==sorted(sys.argv[2:4]) and m.get("merge_tool_sha256")==sys.argv[4] and str(m.get("merge_job"))==sys.argv[5] else "MISSING")' "${ATTEST}" "e58af63c1efccd3ec880a541c1e109102a2cfb368a2401cbc31406c42b35c428" "1aaaf5c3104640d4567a2f818e4a194202295a9c43d4c475111841dd8c92be89" "18815588148d92bc5017c8dd29914158c0690006ca47f0967438fee6a94b9c44" "180128" 2>/dev/null || echo UNREADABLE)
  if [ "$(sha "${ATTEST}" 2>/dev/null || true)" != "${CATTEST:-none}" ]; then   # cross-check finding 6: the given file is the registered one
    NATIVE_BAD=1; add_notv "the attestation given is not the registered one (its sha256 differs from the registration's)"
  fi
  [ "${APAR}" = OK ] || add_notv "the attestation does not name both parents' sha256 values, the merge tool's sha256 and the merge job (MERGE_CLAIM_RULING; N3M05_NATIVE_BINDING_RULING)"
  if [ -z "${tf}" ] || [ -z "${tr}" ] || [ "${tr}" -le "${tf}" ]; then NATIVE_BAD=1; fi   # GATE_FIXED chronology (labelled above)
  if [ -z "${NRULE_T}" ] || [ -z "${tr}" ] || [ -z "${t1}" ] || [ "${NRULE_T}" -ge "${tr}" ] || [ "${NRULE_T}" -ge "${t1}" ]; then
    NATIVE_BAD=1; add_notv "the N3M05_NATIVE_BINDING_RULING line does not predate the candidate's registration (attempt 1 and the counted attempt)"
  fi
  case "${SEL_ATT}" in 1) WANT_PRE="${NATIVE_PRE}";; 2) WANT_PRE="${NATIVE_PRE}_r2";; *) WANT_PRE="";; esac
  WANT_LIVE="${B}/eval_r1dev_20261202/live_logs/$(basename "${WANT_PRE:-none}")"
  if [ -z "${WANT_PRE}" ] || [ "${SEL_URI%/}" != "${WANT_PRE}" ] || [ "${SEL_LIVE%/}" != "${WANT_LIVE}" ]; then
    NOTES+=("candidate: registered prefixes ${SEL_URI} / ${SEL_LIVE} are not the ruled ${WANT_PRE:-?} / ${WANT_LIVE}")
    NATIVE_BAD=1; add_notv "the candidate's registered prefixes are not the ruled ones"
  fi
  if [ "${NATIVE_BAD}" = 1 ]; then CTAR=""; NOTES+=("candidate: not read (N3M05_NATIVE_BINDING_RULING: prefix or ruling chronology)")   # never fetched
  else CTAR=$(one_tar candidate "${SEL_URI}" || true); fi
  [ -n "${CTAR}" ] || add_notv "no receipts tar under the registered prefix yet"
  if [ -n "${CTAR}" ]; then
    tc=$(g_time "${CTAR}" || true)
    if [ -z "${tc}" ]; then add_notv "the receipts tar's creation time is unknown"
    elif [ -n "${tr}" ] && [ "${tc}" -lt "${tr}" ]; then add_notv "candidate receipts written before the read was registered"; fi
    if [ -z "${tc}" ] || { [ -n "${tr}" ] && [ "${tc}" -lt "${tr}" ]; }; then   # N3M05_NATIVE_BINDING_RULING: never read
      CTAR=""; NOTES+=("candidate: not read (N3M05_NATIVE_BINDING_RULING: receipts chronology)"); fi
    CJL="${D}/candidate_job_events.txt"
    job_events "${SEL_LIVE}" "${SEL_URI}" "${CJL}" "${CSHA}"
    case "${JOB_STATE}" in
      ok) QA+=(--candidate-livelog "${CJL}")
          code_staging "${SEL_LIVE}" "${SEL_URI}" "${D}/candidate_code_events.txt"
          case "${CODE_STATE}" in
            ok) ;;
            transport) NOTES+=("candidate: the job logs could not be fetched for the code-build check (transport; re-run this script, never the evaluation)"); CTAR=""
                       add_notv "the candidate's code-build check could not fetch its job logs";;
            *) NOTES+=("candidate: reading not bound to the ruled configuration (N3M05_NATIVE_BINDING_RULING (4)): ${CODE_STATE}"); CTAR=""
               add_notv "the candidate's reading is not bound to the ruled configuration";;
          esac;;
      transport) NOTES+=("candidate: the live-log listing or a download failed (transport; re-run this script, never the evaluation)"); CTAR=""
                 add_notv "the candidate's job log could not be fetched";;
      none) NOTES+=("candidate: no job log under ${SEL_LIVE} shows DONE for ${SEL_URI%/} with bundle ${CSHA:0:16} yet (the launcher logs DONE after the tar; re-print later, never re-run the evaluation)"); CTAR=""
            add_notv "the candidate's final job log is not published yet";;
      *) NOTES+=("candidate: ${JOB_STATE} job logs under ${SEL_LIVE} name ${SEL_URI%/} with bundle ${CSHA:0:16} (exactly one needed; V1.2)")
         add_notv "two job logs claim the candidate's prefix";;
    esac
  fi
fi
if [ -n "${CTAR}" ]; then  # N3M05_NATIVE_BINDING_RULING (4): the ruled build's sidecar still names its sha256
  if SCS=$(fetch_obj "${NATIVE_CODE_URI}.sha256" native_code.sha256); then
    if [ -z "${SCS}" ] || [ "$(awk '{print $1; exit}' "${SCS}")" != "${NATIVE_CODE_SHA}" ]; then
      NOTES+=("candidate: the ruled code build's sidecar is absent or names another sha256 (N3M05_NATIVE_BINDING_RULING (4))"); CTAR=""
      add_notv "the ruled code build's sidecar is absent or names another sha256"
    fi
  else NOTES+=("candidate: the ruled code build's sidecar could not be listed or fetched (transport; re-run this script)"); CTAR=""
       add_notv "the ruled code build's sidecar could not be fetched"; fi
fi
[ -n "${CTAR}" ] && QA+=(--candidate-tar "${CTAR}" --candidate-uri "${SEL_URI%/}" --attestation-registered-sha "${CATTEST:-none}")
NSH_REG=$(awk -F'\t' -v a="candidate:${CSHA:0:16}" -v n="${SEL_ATT}" '$1 == a && $2 == n {print $6; exit}' "${ATT}" 2>/dev/null | grep -oE '(^|[ ,;(])[0-9]+ shard\(s\)' | grep -oE '[0-9]+' | head -n 1 || true)
NSH_A1=$(awk -F'\t' -v a="candidate:${CSHA:0:16}" '$1 == a && $2 == "1" {print $6; exit}' "${ATT}" 2>/dev/null | grep -oE '(^|[ ,;(])[0-9]+ shard\(s\)' | grep -oE '[0-9]+' | head -n 1 || true)
if [ -n "${CTAR}" ] && [ "${SEL_ATT}" = 2 ] && [ "${NSH_A1}" != "${NSH_REG}" ]; then   # V5.2 rule 2: the re-run is unchanged, so its form is attempt 1's
  NOTES+=("candidate: attempt 2 records ${NSH_REG:-no} shard(s), attempt 1 ${NSH_A1:-no} (V5.2 rule 2: an unchanged re-run)"); CTAR=""; add_notv "the re-run is not in attempt 1's form"
fi
if [ -n "${CTAR}" ] && [ -n "${NSH_REG}" ] && [ "${NSH_REG}" != 1 ] && [ "${NSH_REG}" != 4 ]; then   # cross-check finding 5: the two pinned forms only
  NOTES+=("candidate: the registration note records ${NSH_REG} shard(s), not one of the two pinned forms (1 or 4)"); CTAR=""; add_notv "the registration names no pinned form"
fi
if [ -n "${CTAR}" ] && [ -n "${NSH_REG}" ]; then QA+=(--native-shards "${NSH_REG}"); fi   # N3M05_NATIVE_BINDING_RULING (4); absent: the read-out refuses
[ -n "${CTAR}" ] && echo "- candidate: registration note records ${NSH_REG:-no} shard(s) (N3M05_NATIVE_BINDING_RULING (4))" >> "${D}/notes"
NSH_N=$(awk -F'\t' -v a="candidate:${CSHA:0:16}" -v n="${SEL_ATT}" '$1 == a && $2 == n {print $6; exit}' "${ATT}" 2>/dev/null | grep -oE '[0-9]+ shard\(s\)' | wc -l || true)
SUBF=$(grep -E '^[0-9-]+ [0-9:]+ E[SD]T CANDIDATE_SUBMITTED n3m05_native [0-9]+ HELD ' "${CONFIRM}" 2>/dev/null | grep -F -- " result ${SEL_URI%/};" | grep -oE 'form (adv4|gen1): [0-9]+ shard\(s\)' | sort -u || true)
case "${SUBF}" in "form adv4: 4 shard(s)") WANT_NSH=4;; "form gen1: 1 shard(s)") WANT_NSH=1;; *) WANT_NSH="";; esac
if [ -n "${CTAR}" ] && [ -n "${NSH_REG}" ] && { [ "${NSH_N}" != 1 ] || [ "${WANT_NSH}" != "${NSH_REG}" ]; }; then   # pass-2 finding 5
  NOTES+=("candidate: the submission line records ${SUBF:-no form} and the registration note ${NSH_N} shard count(s) (${NSH_REG}); one pinned form is needed (adv4: 4 shards, gen1: 1 shard)"); CTAR=""
  add_notv "the submitted form and the registration note are not one pinned form"
fi
for spec in "v11|eval_r1dev_20261202/v11_9d0dbf45" "b0|eval_r1dev_20261202/b0_prefill32" "v12b|eval_r1dev_20261202/v12b_c0cb4050"; do
  IFS='|' read -r arm pre <<< "${spec}"
  sel "${arm}" "${B}/${pre}" "${B}/eval_r1dev_20261202/live_logs/${pre##*/}"
  if [ -n "${SEL_ERR}" ]; then NOTES+=("${arm}: ${SEL_ERR}"); continue; fi
  t=$(one_tar "${arm}" "${SEL_URI}" || true)
  [ -n "${t}" ] && QA+=(--"${arm}"-tar "${t}")
done
for name in lr2e-6_primary lr2e-6_secondary lr1e-5_primary lr1e-5_secondary; do
  sel "b1p_${name}" "${B}/b1prime_v1/eval_r1dev/r1dev_${name}" "${B}/b1prime_v1/eval_r1dev/live_logs/r1dev_${name}"
  [ -z "${SEL_ERR}" ] || { NOTES+=("b1p_${name}: ${SEL_ERR}"); continue; }
  t=$(one_tar "b1p_${name}" "${SEL_URI}" || true)
  [ -n "${t}" ] || continue
  JL="${D}/b1p_${name}_job_events.txt"
  job_events "${SEL_LIVE}" "${SEL_URI}" "${JL}"
  case "${JOB_STATE}" in
    ok) ;;
    transport) QA+=(--b1p-transport "${name}=transport: the live-log listing or a download failed; re-run this script");;
    none) QA+=(--b1p-transport "${name}=no job log under ${SEL_LIVE} shows DONE for this prefix yet (the launcher logs DONE after the tar; re-print later, never re-run the evaluation)");;
    *) NOTES+=("b1p_${name}: ${JOB_STATE} job logs name ${SEL_URI%/} (exactly one, from a complete listing, is needed; INVALID)");;
  esac
  QA+=(--b1p-tar "${name}=${t}" --b1p-livelog "${name}=${JL}" --b1p-uri "${name}=${SEL_URI%/}")
done
[ -s "${D}/notes" ] && while read -r l; do NOTES+=("${l}"); done < "${D}/notes"
# ---- geometry and slot references (pinned) ----
REFOK=1
VG=$(fetch_geom v11 v11_9d0dbf45) || { VG=""; NOTES+=("v1.1 geometry: transport failure (re-run this script)"); }
VS=$(fetch_obj "${B}/gate_v2/v11_9d0dbf45/slot/slot_summary.json" v11_slot_summary.json) || { VS=""; NOTES+=("v1.1 slot summary: transport failure (re-run this script)"); }
if [ -n "${VG}" ]; then
  [ "$(sha "${VG}/geom_summary.json")" = "${PIN_GEOM_SUMMARY}" ] && [ "$(sha "${VG}/geom_k1_heldout.json")" = "${PIN_GEOM_K1}" ] \
    && [ "$(sha "${VG}/geom_hab90_per_episode.json")" = "${PIN_GEOM_HAB}" ] || { REFOK=0; NOTES+=("v1.1 geometry files differ from the pinned digests"); }
fi
[ -z "${VS}" ] || [ "$(sha "${VS}")" = "${PIN_SLOT_V11}" ] || { VS=""; NOTES+=("v1.1 slot summary differs from its pinned digest"); }
[ "$(sha "${TOLF}")" = "${PIN_TOL}" ] || { REFOK=0; NOTES+=("tolerance file ${TOLF} differs from its pinned digest"); }
mapfile -t GATT < <(attempt_labels geom)
mapfile -t SATT < <(attempt_labels slot)
EXTRA=()
if [ "${GATE_V3_CONSTRUCTED:-0}" = 1 ]; then
  [ -n "${LOCAL}" ] || { echo "FATAL: GATE_V3_CONSTRUCTED is allowed only with GATE_V3_LOCAL_GCS" >&2; exit 2; }
  EXTRA+=(--constructed-test)
fi
if [ -n "${NOTV}" ]; then EXTRA+=(--not-a-verdict "${NOTV}"); else EXTRA+=(--from-verified-shell); fi
OUT="${D}/verdict.md"
{
  echo "# Gate v3 verdict (v3t, N3M05_NATIVE_BINDING_RULING): ${LABEL} [third candidate read on R1-dev, after two verdicts; merged recipe: language model = 0.5 x N3 + 0.5 x the matched control; strength 0.5 kept among three on development data; development rule INCONCLUSIVE on a habit band the control also fails] ($(TZ=America/New_York date '+%F %T %Z'))${NOTV:+ - NOT A GATE VERDICT: ${NOTV}}"
  echo
  echo "- gate: GATE_V3.md sha256 $(sha "${GV}/GATE_V3.md"); ${FIXED:-no GATE_FIXED line}; manifest $( [ -s "${GV}/FROZEN_MANIFEST.sha256" ] && sha "${GV}/FROZEN_MANIFEST.sha256" || echo missing)"
  echo "- candidate: registered attempt ${CATT:-?} at ${CREG:-?}; tar ${CTAR:-none}; attestation ${ATTEST}"
  echo "- provenance candidate code build: ${NATIVE_CODE_URI} sha256 ${NATIVE_CODE_SHA}; job-log staging check ${CODE_STATE:-not reached}; switches ${NATIVE_LAYOUT}"
  echo "- provenance native ruling: line sha256 $(printf '%s' "${NRULE_LINE}" | sha256sum | cut -c1-64); v3t manifest $( [ -s "${GVN}/FROZEN_MANIFEST_V3T.sha256" ] && sha "${GVN}/FROZEN_MANIFEST_V3T.sha256" || echo missing)"
  echo "- provenance user decision: USER_THIRD_LOOK_RULING line sha256 ${ULSHA:-none}"
  echo "- disclosure (N3M05_NATIVE_BINDING_RULING; USER_THIRD_LOOK_RULING): the third candidate read on R1-dev, read after two verdicts were known (v12b_native, and s3nn_native = N3, one of this checkpoint's parents; both outcome 3 on 2026-12-03); a third read needs the user's decision line (USER_THIRD_LOOK_RULING); every GATE_V3.md threshold unchanged"
  echo "- disclosure (MERGE_CLAIM_RULING): a merged recipe: language model = 0.5 x Spatial-V2 N3 e58af63c1efccd3ec880a541c1e109102a2cfb368a2401cbc31406c42b35c428 + 0.5 x the matched control B1' LR 2e-6 1aaaf5c3104640d4567a2f818e4a194202295a9c43d4c475111841dd8c92be89; every other tensor N3's. Half of its language model is the control's own weights, so the comparison with that control below is a comparison with one of its own parents, not between independent models; every outcome is attributed to the merged recipe, never to the geometry stages"
  echo "- disclosure (N3M05_NATIVE_BINDING_RULING): selected on development data: strength 0.5 kept among three read there (0.25 and 0.75: DOSE, DOSE_RULE, DOSE_SUMMARY); the development rule fixed beforehand (N3M05_DEV_RULING) was INCONCLUSIVE on one R0-dev habit band (counting answers of 1: 15.32% against 15.00%; the control reads 15.58%)"
  echo "- note: the development rule used the gate's slot subset as a pass filter (N3M05_SLOT); the official slot attempt below is not independent of that selection (SLOT_REUSE_RULING)"
  echo "- provenance B1' choice inputs: ${MICRO_ARGS[*]:-none} ${EXPORT_ARGS[*]:-}; R0-dev receipts ${R0R[*]:-none}; ruling ${RULING:-none}"
  for x in "${NOTES[@]}"; do echo "- note: ${x}"; done
  echo "- geometry attempts for sha ${CSHA:0:16}: ${GATT[*]:-none (no ledger)}; slot attempts: ${SATT[*]:-none (no ledger)} (A3.2: the first PASS or FAIL bound to this candidate counts)"
  echo
  GVER=""; i=0
  for gl in "${GATT[@]}"; do
    i=$((i + 1))
    CG=$(fetch_geom "cand${i}" "${gl}") || { echo "T4(iii) attempt ${i} (${gl}): PENDING (transport failure; re-run this script)"; break; }
    if [ -z "${CG}" ] || [ -z "${VG}" ] || [ "${REFOK}" = 0 ]; then echo "T4(iii) attempt ${i} (${gl}): PENDING (candidate ${CG:-missing}, v1.1 ${VG:-missing}, references pinned ${REFOK})"; continue; fi
    GP=$("${PY}" -B -I -c 'import json,sys
d=json.load(open(sys.argv[1])); lab=sys.argv[2]; j=str(d.get("job"))
rows=[l.split() for l in open(sys.argv[3]).read().splitlines()]
ok=d.get("label")==lab and d.get("body")=="gate_job_body_v2_1" and j.isdigit() and sum(1 for r in rows if len(r)>=3 and r[1]==lab and r[2]=="geom")==1 and any(len(r)>=3 and r[0]==j and r[1]==lab and r[2]=="geom" for r in rows)
print("BOUND" if ok else "UNBOUND")' "${CG}/geom_summary.json" "${gl}" "${GWATCH}" 2>/dev/null || echo UNREADABLE)
    GREC=$(head -n 1 "${LEDGER}/sha_${CSHA:0:16}__geom/attempt${i}/ATTEMPT" 2>/dev/null | cut -d" " -f4-10 || true)
    if [ "${gl}" != "n3m05_3c1d7039$( [ "${i}" = 2 ] && echo _a2 )" ] || [ "${GREC}" != "attempt${i} label ${gl} (geom) for sha ${CSHA}" ]; then echo "- geometry attempt ${i} (${gl}): INVALID (not the ruled label n3m05_3c1d7039$( [ "${i}" = 2 ] && echo _a2 ), or its ATTEMPT record does not name that label and this sha; N3M05_NATIVE_BINDING_RULING (3))"; continue; fi
    GRSV=$(head -n 1 "${LEDGER}/sha_${CSHA:0:16}__geom/attempt${i}/ATTEMPT" 2>/dev/null | awk '{print $1" "$2" "$3}')   # cross-check finding 4
    grsv_t=$( [ -n "${GRSV}" ] && date -d "${GRSV}" +%s 2>/dev/null || true)
    if [ -z "${grsv_t}" ] || [ -z "${NRULE_T}" ] || [ "${grsv_t}" -le "${NRULE_T}" ]; then echo "- geometry attempt ${i} (${gl}): INVALID (reserved at ${GRSV:-unknown}, not after the N3M05_NATIVE_BINDING_RULING line; N3M05_NATIVE_BINDING_RULING (3))"; continue; fi
    if [ "${GP}" != BOUND ]; then echo "- geometry attempt ${i} (${gl}): INVALID (${GP}: its summary's label, body or job is not the v2.1 geometry job the frozen launcher recorded for this ledger label in logs/gate_v2/watch_jobs_v2_1.txt; N3M05_NATIVE_BINDING_RULING (3))"; continue; fi
    "${PY}" -B -I "${GV}/geom_compare_v3.py" --candidate-dir "${CG}" --v11-dir "${VG}" --gate-script "${TOLF}" --out "${D}/geom_verdict_attempt${i}.json" \
      || echo "geom_compare_v3.py exited non-zero on attempt ${i}"
    v=$(bound_verdict "${D}/geom_verdict_attempt${i}.json")
    echo "- geometry attempt ${i} (${gl}): ${v}"
    if [ "${v}" = PASS ] || [ "${v}" = FAIL ]; then
      GVER="${D}/geom_verdict_attempt${i}.json"
      echo "- provenance geometry: attempt ${i} (${gl}) ${v}; inputs sha256 $(cat "${CG}"/geom_*.json | sha256sum | cut -c1-64)"
      break
    fi
  done
  SVER=""; i=0
  for sl in "${SATT[@]}"; do
    i=$((i + 1))
    CS=$(fetch_obj "${B}/gate_v2/${sl}/slot/slot_summary.json" "cand${i}_slot_summary.json") || { echo "T4(iv) attempt ${i} (${sl}): PENDING (transport failure; re-run this script)"; break; }
    if [ -z "${CS}" ] || [ -z "${VS}" ]; then echo "T4(iv) attempt ${i} (${sl}): PENDING (slot summary: candidate ${CS:-missing}, v1.1 ${VS:-missing})"; continue; fi
    SC=$("${PY}" -B -I -c 'import json,math,sys
g=json.load(open(sys.argv[1])).get("slot_shuffle_drop") or {}
v=[g.get(k) for k in ("acc_none_pct","acc_shuffle_pct","drop_pp")]
ok=all(isinstance(x,(int,float)) and math.isfinite(x) for x in v) and 0<=v[0]<=100 and 0<=v[1]<=100 and abs(v[0]-v[1]-v[2])<=2e-4
print("CONSISTENT" if ok else "INCONSISTENT")' "${CS}" 2>/dev/null || echo UNREADABLE)
    if [ "${SC}" != CONSISTENT ]; then echo "- slot attempt ${i} (${sl}): INVALID (summary ${SC}: clean, shuffled and drop must agree to 0.0002 pp)"; continue; fi
    NJ=$(cat "${SLEDGER}/sha_${CSHA:0:16}__slot/attempt${i}/JOB" 2>/dev/null || true)
    NC=$("${PY}" -B -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print("NATIVE" if d.get("code_tar_sha256")==sys.argv[2] and d.get("layout_args")==sys.argv[3] and d.get("bundle_sha256")==sys.argv[4] and d.get("label")==sys.argv[5] and str(d.get("job"))==sys.argv[6] else "NOT_NATIVE")' "${CS}" "${NATIVE_SLOT_CODE_SHA}" "${NATIVE_LAYOUT}" "${CSHA}" "${sl}" "${NJ:-none}" 2>/dev/null || echo UNREADABLE)
    if [ "${NC}" != NATIVE ] || ! [[ "${NJ}" =~ ^[0-9]+$ ]]; then echo "- slot attempt ${i} (${sl}): INVALID (summary ${NC}, reserved job ${NJ:-none}: not a native-layout slot run of this sha, label and job with code ${NATIVE_SLOT_CODE_SHA:0:16} and ${NATIVE_LAYOUT}; N3M05_NATIVE_BINDING_RULING (2))"; continue; fi
    RSV=$(head -n 1 "${SLEDGER}/sha_${CSHA:0:16}__slot/attempt${i}/ATTEMPT" 2>/dev/null | awk '{print $1" "$2" "$3}')
    rsv_t=$( [ -n "${RSV}" ] && date -d "${RSV}" +%s 2>/dev/null || true)
    if [ -z "${rsv_t}" ] || [ -z "${NRULE_T}" ] || [ "${rsv_t}" -le "${NRULE_T}" ]; then echo "- slot attempt ${i} (${sl}): INVALID (reserved at ${RSV:-unknown}, not after the N3M05_NATIVE_BINDING_RULING line; N3M05_NATIVE_BINDING_RULING (2))"; continue; fi
    slot_job_events "${sl}" "${NJ}" "${D}/slot_attempt${i}_job_events.txt" "${CS}"
    if [ "${SLOT_JOB_STATE}" = transport ]; then echo "T4(iv) attempt ${i} (${sl}): PENDING (job log transport failure; re-run this script)"; break; fi
    if [ "${SLOT_JOB_STATE}" != ok ]; then echo "- slot attempt ${i} (${sl}): INVALID (${SLOT_JOB_STATE}; N3M05_NATIVE_BINDING_RULING (2))"; continue; fi
    CS_ORIG_SHA=$(sha "${CS}")
    CSF=$("${PY}" -B -I -c 'import json,math,sys
d=json.load(open(sys.argv[1])); v=json.load(open(sys.argv[2]))
t=d.get("thresholds") if isinstance(d.get("thresholds"),dict) else {}
x=t.get("shuffle_min_drop_pp")
if isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x): print(sys.argv[1]); raise SystemExit
d["thresholds"]={**t,"shuffle_min_drop_pp":v["thresholds"]["shuffle_min_drop_pp"]}
json.dump(d,open(sys.argv[3],"w")); print(sys.argv[3])' "${CS}" "${VS}" "${D}/cand${i}_slot_summary_diagfill.json" 2>/dev/null || echo "${CS}")
    [ "${CSF}" = "${CS}" ] || echo "- slot attempt ${i}: the summary lacks the diagnostic absolute-drop threshold; v1.1's value is supplied for that printed line only (V3.5)"
    CS="${CSF}"
    "${PY}" -B -I "${GV}/slot_compare_v3.py" --candidate "${CS}" --v11 "${VS}" --out "${D}/slot_verdict_attempt${i}.json" \
      || echo "slot_compare_v3.py exited non-zero on attempt ${i}"
    v=$(bound_verdict "${D}/slot_verdict_attempt${i}.json")
    echo "- slot attempt ${i} (${sl}): ${v}"
    if [ "${v}" = PASS ] || [ "${v}" = FAIL ]; then
      SVER="${D}/slot_verdict_attempt${i}.json"
      echo "- provenance slot: attempt ${i} (${sl}) ${v}; summary sha256 ${CS_ORIG_SHA}"
      break
    fi
  done
  echo
  VERD=()
  [ -n "${GVER}" ] && VERD+=(--geom-verdict "${GVER}")
  [ -n "${SVER}" ] && VERD+=(--slot-verdict "${SVER}")
  qa_ok=0; rq=0
  if [ -n "${CTAR}" ]; then
    "${PY}" -B -I "${GVN}/gate_readout_v3t.py" "${EXTRA[@]}" --native-ruled --candidate-sha "${CSHA}" --candidate-label "${LABEL}" "${QA[@]}" \
      "${MICRO_ARGS[@]}" "${EXPORT_ARGS[@]}" "${VERD[@]}" || rq=$?
    if [ "${rq}" = 0 ]; then qa_ok=1; else echo "gate_readout_v3t.py stopped on the candidate's R1-dev reading (see above)"; fi
    if [ "${rq}" != 0 ]; then   # N3M05_NATIVE_BINDING_RULING (4): only a positively bound reading may leave a report unlabelled
      if [ "${rq}" = 3 ]; then add_notv "the candidate's shard receipts do not record the ruled configuration"
      else add_notv "the candidate's R1-dev reading could not be read as bound (read-out exit ${rq})"; fi
      EX2=(); for x in "${EXTRA[@]}"; do [ "${x}" = --from-verified-shell ] || EX2+=("${x}"); done; EXTRA=("${EX2[@]}" --not-a-verdict "${NOTV}")
    fi
  fi
  if [ "${qa_ok}" = 0 ]; then
    "${PY}" -B -I "${GVN}/gate_readout_v3t.py" "${EXTRA[@]}" --native-ruled --no-qa "the candidate's R1-dev reading is unavailable or unusable (see notes above)" \
      --candidate-sha "${CSHA}" --candidate-label "${LABEL}" "${VERD[@]}"
  fi
} 2>&1 | tee "${OUT}"
# V5.2 rule 4: the first gate verdict for a label is the verdict; a reprint reports whether its inputs changed
FIRST=""   # the first decided (not PENDING) gate verdict for this label
for f in "${VROOT}/verdict_v3t_${LABEL}"/*/verdict.md; do
  [ -s "${f}" ] && [ "${f}" != "${OUT}" ] && ! head -1 "${f}" | grep -q "NOT A GATE VERDICT" \
    && grep -qE '^OUTCOME: (1S|1W|2|3) ' "${f}" && { FIRST="${f}"; break; }
done
if [ -n "${FIRST}" ]; then
  if diff <(grep -E '^- provenance ' "${FIRST}") <(grep -E '^- provenance ' "${OUT}") >/dev/null \
     && diff <(grep -E '^OUTCOME: ' "${FIRST}") <(grep -E '^OUTCOME: ' "${OUT}") >/dev/null; then
    echo "REPRINT: every input (QA, geometry, slot, attestation, B1' choice, ruling) equals that of the first decided gate verdict ${FIRST}, which stands" | tee -a "${OUT}"
  else
    echo "CHANGED INPUT OR DECISION since the first decided gate verdict ${FIRST}: the outcome and action printed above do not apply; that verdict stands until the orchestrator rules (V5.2 rule 4)" | tee -a "${OUT}"
  fi
fi
echo "verdict saved: ${OUT}"
