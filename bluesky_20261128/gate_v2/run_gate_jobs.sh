#!/usr/bin/env bash
# Submit the T4(iii) geometry and T4(iv) slot jobs for one bundle, each after a passing self-checking dry run, and put
# them under the detached watchdog. Run on Trinity.
#   bash run_gate_jobs.sh <label> <bundle_gcs_uri> <weights_sha256> [preempt|general] [geom|slot|both]
# Outputs: gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/<label>/{geom,slot}/; status: logs/gate_v2/watch_<jobid>_status.txt
set -euo pipefail
LABEL="${1:?label}"; URI="${2:?bundle uri}"; SHA="${3:?sha256}"; PART="${4:-preempt}"; WHICH="${5:-both}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
GV="${WS}/stage/gate_v2"; L="${WS}/logs/gate_v2"
kinds=(geom slot); [ "${WHICH}" = both ] || kinds=("${WHICH}")
for k in "${kinds[@]}"; do
  bash "${GV}/dryrun_check.sh" "${k}" "${LABEL}" "${URI}" "${SHA}" "${PART}" | tee -a "${L}/dryrun_checks.log" | grep -q '^DRYRUN_CHECK_PASS$' \
    || { echo "dry run failed for ${k} ${LABEL}; not submitting" >&2; exit 1; }
  sleep 20
  out=$(bash "${GV}/submit_gate.sh" "${k}" "${LABEL}" "${URI}" "${SHA}" "${PART}" 2>&1 | grep -v -E 'NumPy|cloud.google.com/iap|^WARNING|^$')
  echo "${out}" | tee -a "${L}/submissions.log"
  id=$(echo "${out}" | sed -n '/^== submit$/{n;p}' | grep -E '^[0-9]+$' || true)
  [ -n "${id}" ] || { echo "no job id parsed for ${k} ${LABEL}" >&2; exit 1; }
  echo "${id} ${LABEL} ${k} gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/${LABEL}/${k}" >> "${L}/watch_jobs.txt"
  echo "$(TZ=America/New_York date '+%F %T %Z') submitted ${k} ${LABEL} job ${id} on ${PART}" | tee -a "${L}/submissions.log"
  sleep 20
done
if ! { [ -f "${L}/watchdog.pid" ] && kill -0 "$(cat "${L}/watchdog.pid")" 2>/dev/null; }; then
  setsid nohup bash "${GV}/watchdog_v2.sh" >> "${L}/watchdog.nohup" 2>&1 < /dev/null &
  sleep 1; echo "watchdog started pid $(cat "${L}/watchdog.pid")"
else
  echo "watchdog already running pid $(cat "${L}/watchdog.pid")"
fi
