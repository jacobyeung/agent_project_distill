#!/usr/bin/env bash
# Submit one gate job on Orchard with the v2.1 job body (run on Trinity; one plain `ssh orchard 'bash -s'`).
#   bash submit_gate_v2_1.sh <geom|slot> <label> <bundle_gcs_uri> <bundle_weights_sha256> [preempt|general]
#   DRY=1 bash submit_gate_v2_1.sh ...  -> prints "DRY RUN (not submitted):", the job script and `sbatch --test-only`; submits nothing.
# Differences from submit_gate.sh (reports/design_s3_redo_v2_1_gate_addendum.md, A1):
#   - body gate_job_body_v2_1.sh (geom saves per-episode Hab90 rows); job names start a15_gv21_.
#   - geom writes gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/<label>/geom_v2_1/ with --time=00:30:00 (v2 geom took <= 9 min 08 s);
#     slot writes .../<label>/slot/ with --time=01:30:00 as before.
#   - refuses to submit (and to dry-run) when the output prefix already holds any object, or when that cannot be confirmed,
#     so no GCS output is ever replaced; a real submission first reserves <label>/<kind> by creating
#     logs/gate_v2/reservations_v2_1/<label>__<kind> (mkdir is atomic) and refuses if it exists. Submit every v2.1 gate job
#     from this workspace on trinity-2-18. A re-run uses a new label (e.g. <label>_r2; addendum A3.2); each weights sha may
#     have at most two attempts per kind, numbered atomically (logs/gate_v2/reservations_v2_1/sha_<sha16>__<kind>/attempt<N>/
#     LABEL), and only a missing or INVALID first attempt justifies the second; gate_verdict_v2_1.sh selects from this ledger.
# Partition: preempt (default; qos preempt_qos) or general (qos general_qos). Never advanced. Nothing is deleted.
set -euo pipefail
KIND="${1:?kind}"; LABEL="${2:?label}"; BUNDLE_URI="${3:?bundle uri}"; BUNDLE_SHA="${4:?bundle sha256}"; PART="${5:-preempt}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
BODY="${WS}/stage/gate_v2/gate_job_body_v2_1.sh"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
[[ "${BUNDLE_SHA}" =~ ^[0-9a-f]{64}$ ]] || { echo "FATAL: bundle sha256 must be 64 hex" >&2; exit 2; }
[[ "${LABEL}" =~ ^[A-Za-z0-9_]+$ ]] || { echo "FATAL: label must be [A-Za-z0-9_]+" >&2; exit 2; }
case "${PART}" in
  preempt) QOS=preempt_qos ;;
  general) QOS=general_qos ;;
  *) echo "FATAL: partition must be preempt or general" >&2; exit 2 ;;
esac
OUTB="gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2"
case "${KIND}" in
  geom) RES=("--gpus-per-node=1" "-c 16" "--mem=256G" "--time=00:30:00"); OUT_URI="${OUTB}/${LABEL}/geom_v2_1"; SUMMARY=geom_summary.json ;;
  slot) RES=("--gpus-per-node=1" "-c 16" "--mem=256G" "--time=01:30:00"); OUT_URI="${OUTB}/${LABEL}/slot"; SUMMARY=slot_summary.json ;;
  *) echo "FATAL: kind must be geom or slot" >&2; exit 2 ;;
esac
ls_rc=0; ls_err="$("${G}" storage ls "${OUT_URI}/**" 2>&1 >/dev/null)" || ls_rc=$?  # set -e must not stop here
if [ "${ls_rc}" = 0 ]; then
  echo "FATAL: ${OUT_URI}/ already holds objects (expected ${SUMMARY} and job logs); use a new label so no output is replaced" >&2; exit 2
elif ! printf '%s' "${ls_err}" | grep -q 'matched no objects'; then
  echo "FATAL: cannot confirm that ${OUT_URI}/ is empty (gcloud storage ls rc=${ls_rc}); not submitting" >&2; exit 2
fi
RESV="${WS}/logs/gate_v2/reservations_v2_1/${LABEL}__${KIND}"
SHAR="${WS}/logs/gate_v2/reservations_v2_1/sha_${BUNDLE_SHA:0:16}__${KIND}"   # numbered attempts for these weights (addendum A3.2)
[ -e "${RESV}" ] && { echo "FATAL: ${LABEL}/${KIND} is already reserved (${RESV}); use a new label" >&2; exit 2; }
NEXT=""
for n in 1 2; do [ -e "${SHAR}/attempt${n}" ] || { NEXT="attempt${n}"; break; }; done
[ -n "${NEXT}" ] || { echo "FATAL: ${KIND} already has two attempts for sha ${BUNDLE_SHA:0:16} ($(cat "${SHAR}"/attempt*/LABEL 2>/dev/null | tr '\n' ' ')); A3.2 allows one re-run" >&2; exit 2; }
if [ "${DRY:-0}" != "1" ]; then
  mkdir -p "$(dirname "${RESV}")" "${SHAR}"
  mkdir "${RESV}" 2>/dev/null || { echo "FATAL: ${LABEL}/${KIND} is already reserved (${RESV}); use a new label" >&2; exit 2; }
  # mkdir is atomic: two concurrent submissions cannot both take the same attempt number
  if mkdir "${SHAR}/attempt1" 2>/dev/null; then NEXT=attempt1
  elif mkdir "${SHAR}/attempt2" 2>/dev/null; then NEXT=attempt2
  else echo "FATAL: ${KIND} already has two attempts for sha ${BUNDLE_SHA:0:16}; A3.2 allows one re-run" >&2; exit 2; fi
  echo "${LABEL}" > "${SHAR}/${NEXT}/LABEL"
  echo "$(TZ=America/New_York date '+%F %T %Z') reserved by submit_gate_v2_1.sh pid $$ host $(hostname -s)" > "${RESV}/RESERVED"
  echo "$(TZ=America/New_York date '+%F %T %Z') ${NEXT} label ${LABEL} (${KIND}) for sha ${BUNDLE_SHA}" > "${SHAR}/${NEXT}/ATTEMPT"
fi
echo "[submit_gate_v2_1] ${KIND} ${NEXT} for sha ${BUNDLE_SHA:0:16} (label ${LABEL})" >&2
JNAME="a15_gv21_${KIND}_${LABEL:0:12}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
JD="${WS}/logs/gate_v2/jobscripts_v2_1"; mkdir -p "${JD}"
JOB="${JD}/${KIND}_${LABEL}_${TS}.sh"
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
    echo "echo '  sbatch --parsable <job script below: ${JNAME}, partition ${PART}, qos ${QOS}, out ${OUT_URI}>'"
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
    echo 'echo "== squeue"; squeue -u jjyeung -h -o "%i %j %P %T %M %R" | grep a15_gv21 || true'
  } > "${PAY}"
fi
echo "[submit_gate_v2_1] job script ${JOB}" >&2
timeout 180 ssh orchard 'bash -s' < "${PAY}"
