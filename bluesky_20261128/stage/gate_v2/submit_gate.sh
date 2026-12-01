#!/usr/bin/env bash
# Submit one L8 gate job on Orchard (run on Trinity; ships the job script over one plain `ssh orchard 'bash -s'`).
#   bash submit_gate.sh <setup|geom|slot> <label> <bundle_gcs_uri> <bundle_weights_sha256> [preempt|general]
#   DRY=1 bash submit_gate.sh ...   -> prints "DRY RUN (not submitted):", the job script and `sbatch --test-only`; submits nothing.
# label: a short checkpoint name, e.g. v11_9d0dbf45, s2parent_5529a5a3, v12_<sha8>. Outputs go to
#   gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/<label>/<geom|slot>/   (setup: .../gate_v2/setup_check/)
# Partition: preempt (default; qos preempt_qos) or general (qos general_qos). Never advanced.
# The composed job script and remote payload are kept under logs/gate_v2/jobscripts/. Nothing is deleted.
set -euo pipefail
KIND="${1:?kind}"; LABEL="${2:?label}"; BUNDLE_URI="${3:?bundle uri}"; BUNDLE_SHA="${4:?bundle sha256}"; PART="${5:-preempt}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
BODY="${WS}/stage/gate_v2/gate_job_body.sh"
[[ "${BUNDLE_SHA}" =~ ^[0-9a-f]{64}$ ]] || { echo "FATAL: bundle sha256 must be 64 hex" >&2; exit 2; }
[[ "${LABEL}" =~ ^[A-Za-z0-9_]+$ ]] || { echo "FATAL: label must be [A-Za-z0-9_]+" >&2; exit 2; }
case "${PART}" in
  preempt) QOS=preempt_qos ;;
  general) QOS=general_qos ;;
  *) echo "FATAL: partition must be preempt or general" >&2; exit 2 ;;
esac
OUTB="gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2"
case "${KIND}" in
  setup) RES=("-c 8" "--mem=64G" "--time=00:30:00"); OUT_URI="${OUTB}/setup_check" ;;
  geom|slot) RES=("--gpus-per-node=1" "-c 16" "--mem=256G" "--time=01:30:00"); OUT_URI="${OUTB}/${LABEL}/${KIND}" ;;
  *) echo "FATAL: kind must be setup, geom or slot" >&2; exit 2 ;;
esac
JNAME="a15_gv2_${KIND}_${LABEL:0:12}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
JD="${WS}/logs/gate_v2/jobscripts"; mkdir -p "${JD}"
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
    echo 'echo "== squeue"; squeue -u jjyeung -h -o "%i %j %P %T %M %R" | grep a15_gv2 || true'
  } > "${PAY}"
fi
echo "[submit_gate] job script ${JOB}" >&2
timeout 180 ssh orchard 'bash -s' < "${PAY}"
