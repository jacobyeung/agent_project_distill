#!/usr/bin/env bash
# COPY for n3m05_native / N3 (lane spatial_v2_v11/n3m05_gate_prep) of stage/merge05_native/submit_slot_m05.sh, itself a copy of stage/v12b_native/submit_slot_native.sh: ledger logs/n3m05_gate/reservations_native, job scripts logs/n3m05_gate/jobscripts, job names a15_m05_slot_*; the native body stage/v12b_native/gate_job_body_v2_1_native.sh unchanged (pinned c5cc94ea, it takes the sha from the job header).
# Submit one native-layout slot job (T4(iv) measurement under the v12b_native inference configuration) on Orchard general (lane n3m05_gate_prep: general/general_qos, not held, no --nice).
# Lane spatial_v2_v11/v12b_native_to_gate. Copied from stage/f1_merge/submit_gate_f1.sh (diagnostic) and
# stage/s3_v12c_run/gate/submit_gate_v2_1_adv.sh (held, ledger); changed:
#   - body: stage/v12b_native/gate_job_body_v2_1_native.sh (pinned below; derived from gate_job_body_v2_1.sh 99c67a7a by
#     make_native_slot_body.py: layout-switch code tar 05b3cfd1 + the three switches; slot only);
#   - MODE=diag: NOT held, output gs://.../spatial_v2/v12b_native_gate_diag/<label>/slot/, no ledger (not a gate attempt);
#   - MODE=official: NOT held in this copy (HOLD=0; the n3m05_gate_prep brief submits it on general once the ruling exists), output gs://.../spatial_v2/gate_v2/<label>/slot/, attempt numbered atomically in
#     the lane's own ledger logs/v12b_native/reservations_native/sha_<sha16>__slot/attempt<N>/LABEL (at most two), never
#     in logs/gate_v2/reservations_v2_1/ (that ledger's attempt 1 for this sha is v1.2b's raw-prefix slot job);
#   - general/general_qos only in this copy; 1 GPU, -c 16, 256G, 01:30:00, --no-requeue (the gate's own requests).
#   bash submit_slot_native.sh <diag|official> <label> <bundle_gcs_uri> <weights_sha256>
#   DRY=1 bash submit_slot_native.sh ...  -> prints "DRY RUN (not submitted):", the job script and `sbatch --test-only`.
# Refuses when the output prefix already holds any object or that cannot be confirmed. Never deletes anything.
set -euo pipefail
MODE="${1:?mode}"; LABEL="${2:?label}"; BUNDLE_URI="${3:?bundle uri}"; BUNDLE_SHA="${4:?bundle sha256}"
KIND=slot; PART=general; QOS=general_qos   # n3m05_gate_prep brief: single-GPU jobs on general, no --nice, not held
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
BODY="${WS}/stage/v12b_native/gate_job_body_v2_1_native.sh"
BODY_SHA=c5cc94ea4512a9af681e40501343d3fc3703ca8bfb4d2da122f0abb023a42428
[ "$(sha256sum "${BODY}" | cut -d" " -f1)" = "${BODY_SHA}" ] || { echo "FATAL: native slot body changed" >&2; exit 2; }
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
[[ "${BUNDLE_SHA}" =~ ^[0-9a-f]{64}$ ]] || { echo "FATAL: bundle sha256 must be 64 hex" >&2; exit 2; }
[[ "${LABEL}" =~ ^[A-Za-z0-9_]+$ ]] || { echo "FATAL: label must be [A-Za-z0-9_]+" >&2; exit 2; }
case "${MODE}" in
  diag) OUT_URI="gs://cmu-gpucloud-jjyeung/spatial_v2/n3m05_gate_diag/${LABEL}/slot"; HOLD=0; JNAME="a15_n3m05_slot_diag" ;;
  official) OUT_URI="gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/${LABEL}/slot"; HOLD=0; JNAME="a15_n3m05_slot_off" ;;
  *) echo "FATAL: mode must be diag or official" >&2; exit 2 ;;
esac
RES=("--gpus-per-node=1" "-c 16" "--mem=256G" "--time=01:30:00")
ls_rc=0; ls_err="$("${G}" storage ls "${OUT_URI}/**" 2>&1 >/dev/null)" || ls_rc=$?  # set -e must not stop here
if [ "${ls_rc}" = 0 ]; then
  echo "FATAL: ${OUT_URI}/ already holds objects; use a new label so no output is replaced" >&2; exit 2
elif ! printf '%s' "${ls_err}" | grep -q 'matched no objects'; then
  echo "FATAL: cannot confirm that ${OUT_URI}/ is empty (gcloud storage ls rc=${ls_rc}); not submitting" >&2; exit 2
fi
NEXT="none"
# n3m05_gate_prep lane (as the merge05_native lane, cross-check finding 5): no diagnostic slot job, and the official attempt is reserved only after the
# one N3M05_NATIVE_BINDING_RULING line names this lane's tool manifest (checked here, in the lowest submitting helper)
[ "${MODE}" = official ] || { echo "FATAL: the n3m05_gate_prep lane runs no diagnostic slot job (N3M05_SLOT is the development check)" >&2; exit 2; }
[ "${BUNDLE_SHA}" = 3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129 ] && [ "${BUNDLE_URI}" = gs://cmu-gpucloud-jjyeung/spatial_v2/diag_dir_medium_20261203/merge_n3/n3m05/consolidated_bundle ] \
  || { echo "FATAL: this helper submits only the N3 bundle 3c1d7039" >&2; exit 2; }
RL_N=$(grep -cE '^[0-9-]+ [0-9:]+ E[SD]T N3M05_NATIVE_BINDING_RULING ' "${WS}/logs/gate_v3/rulings.txt" 2>/dev/null || true)
RL_M=$(grep -E '^[0-9-]+ [0-9:]+ E[SD]T N3M05_NATIVE_BINDING_RULING ' "${WS}/logs/gate_v3/rulings.txt" 2>/dev/null | grep -oE 'manifest sha256 [0-9a-f]{64}' | awk '{print $3}' || true)
# USER_THIRD_LOOK_RULING (lane n3m05_gate_prep): exactly one user decision line naming this sha, earlier than the binding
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
if [ "${DRY:-0}" != 1 ]; then
  [ "${USER_OK}" = ok ] || { echo "FATAL: ${USER_OK}; nothing reserved" >&2; exit 2; }
  [ "${RL_N}" = 1 ] && [ "${RL_M}" = "$(sha256sum "${WS}/stage/n3m05_gate/gate_v3t/FROZEN_MANIFEST_V3T.sha256" | cut -c1-64)" ] \
    || { echo "FATAL: no single N3M05_NATIVE_BINDING_RULING line naming this lane's v3t manifest; nothing reserved" >&2; exit 2; }
fi
if [ "${MODE}" = official ]; then
  RESV="${WS}/logs/n3m05_gate/reservations_native/${LABEL}__${KIND}"
  SHAR="${WS}/logs/n3m05_gate/reservations_native/sha_${BUNDLE_SHA:0:16}__${KIND}"
  [ -e "${RESV}" ] && { echo "FATAL: ${LABEL}/${KIND} is already reserved (${RESV}); use a new label" >&2; exit 2; }
  NEXT=""
  for n in 1 2; do [ -e "${SHAR}/attempt${n}" ] || { NEXT="attempt${n}"; break; }; done
  [ -n "${NEXT}" ] || { echo "FATAL: two native slot attempts already exist for sha ${BUNDLE_SHA:0:16}" >&2; exit 2; }
  if [ "${DRY:-0}" != "1" ]; then
    mkdir -p "$(dirname "${RESV}")" "${SHAR}"
    mkdir "${RESV}" 2>/dev/null || { echo "FATAL: ${LABEL}/${KIND} is already reserved (${RESV})" >&2; exit 2; }
    if mkdir "${SHAR}/attempt1" 2>/dev/null; then NEXT=attempt1
    elif mkdir "${SHAR}/attempt2" 2>/dev/null; then NEXT=attempt2
    else echo "FATAL: two native slot attempts already exist for sha ${BUNDLE_SHA:0:16}" >&2; exit 2; fi
    echo "${LABEL}" > "${SHAR}/${NEXT}/LABEL"
    echo "$(TZ=America/New_York date '+%F %T %Z') reserved by submit_slot_native.sh pid $$ host $(hostname -s)" > "${RESV}/RESERVED"
    echo "$(TZ=America/New_York date '+%F %T %Z') ${NEXT} label ${LABEL} (${KIND}, native layout, body ${BODY_SHA:0:16}) for sha ${BUNDLE_SHA}" > "${SHAR}/${NEXT}/ATTEMPT"
  fi
fi
echo "[submit_slot_native] ${MODE} ${KIND} ${NEXT} for sha ${BUNDLE_SHA:0:16} (label ${LABEL}) out ${OUT_URI}" >&2
TS="$(date -u +%Y%m%dT%H%M%SZ)"
JD="${WS}/logs/n3m05_gate/jobscripts"; mkdir -p "${JD}"
JOB="${JD}/${MODE}_${KIND}_${LABEL}_${TS}.sh"
{
  echo '#!/usr/bin/env bash'
  echo "#SBATCH -J ${JNAME}"
  echo "#SBATCH -A mt01"
  echo "#SBATCH -p ${PART}"
  echo "#SBATCH -q ${QOS}"
  echo "#SBATCH --nodes=1"
  echo "#SBATCH --ntasks=1"
  for r in "${RES[@]}"; do echo "#SBATCH ${r}"; done
  echo "#SBATCH --no-requeue"
  [ "${HOLD}" = 1 ] && echo "#SBATCH --hold"
  echo "#SBATCH --output=/tmp/${JNAME}_%j.out"
  echo "#SBATCH --error=/tmp/${JNAME}_%j.err"
  echo "KIND=${KIND}"
  echo "LABEL=${LABEL}"
  echo "BUNDLE_URI=${BUNDLE_URI}"
  echo "BUNDLE_SHA=${BUNDLE_SHA}"
  echo "OUT_URI=${OUT_URI}"
  cat "${BODY}"
} > "${JOB}"
grep -q '^JOB_EOF$' "${JOB}" && { echo "FATAL: job script contains the heredoc terminator" >&2; exit 2; }
PAY="${JOB%.sh}.payload.sh"
if [ "${DRY:-0}" = "1" ]; then
  {
    echo 'echo "DRY RUN (not submitted):"'
    echo "echo '  sbatch --parsable <job script below: ${JNAME}, partition ${PART}, qos ${QOS}, hold ${HOLD}, out ${OUT_URI}>'"
    echo "cat <<'JOB_EOF'"; cat "${JOB}"; echo 'JOB_EOF'
    echo 'echo "== sbatch --test-only (validates the request; submits nothing)"'
    echo "sbatch --test-only <<'JOB_EOF' 2>&1"; cat "${JOB}"; echo 'JOB_EOF'
    echo 'echo "TEST_ONLY_RC=$?"'
    echo 'echo "== squeue after"; squeue -u jjyeung -h -o "%i %j %P %T %M %R"; echo "SQUEUE_RC=$?"'
  } > "${PAY}"
else
  {
    echo 'echo "== submit"'
    echo "sbatch --parsable <<'JOB_EOF'"; cat "${JOB}"; echo 'JOB_EOF'
    echo 'echo "== squeue"; squeue -u jjyeung -h -o "%i %j %P %T %M %R" | grep a15_n3m05 || true'
  } > "${PAY}"
fi
echo "[submit_slot_native] job script ${JOB}" >&2
timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < "${PAY}"
