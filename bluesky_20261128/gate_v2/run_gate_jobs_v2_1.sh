#!/usr/bin/env bash
# Submit the v2.1 geometry job (T4(iii), per-unit values saved) and the slot job (T4(iv), unchanged) for one bundle, each
# after a passing self-checking dry run, and put them under the v2.1 watchdog. Run on Trinity.
#   bash run_gate_jobs_v2_1.sh <label> <bundle_gcs_uri> <weights_sha256> [preempt|general] [geom|slot|both]
# Outputs: gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/<label>/{geom_v2_1,slot}/; status: logs/gate_v2/watch_<jobid>_status.txt
# Stops at the first failed dry run or unparsed job id (no retry loop). Never advanced.
set -euo pipefail
LABEL="${1:?label}"; URI="${2:?bundle uri}"; SHA="${3:?sha256}"; PART="${4:-preempt}"; WHICH="${5:-both}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
GV="${WS}/stage/gate_v2"; L="${WS}/logs/gate_v2"
kinds=(geom slot); [ "${WHICH}" = both ] || kinds=("${WHICH}")
for k in "${kinds[@]}"; do
  bash "${GV}/dryrun_check_v2_1.sh" "${k}" "${LABEL}" "${URI}" "${SHA}" "${PART}" | tee -a "${L}/dryrun_checks_v2_1.log" | grep -q '^DRYRUN_CHECK_PASS$' \
    || { echo "dry run failed for ${k} ${LABEL}; not submitting (see logs/gate_v2/dryrun_checks_v2_1.log)" >&2; exit 1; }
  sleep 20
  out=$(bash "${GV}/submit_gate_v2_1.sh" "${k}" "${LABEL}" "${URI}" "${SHA}" "${PART}" 2>&1 | grep -v -E 'NumPy|cloud.google.com/iap|^WARNING|^$')
  echo "${out}" | tee -a "${L}/submissions_v2_1.log"
  id=$(echo "${out}" | sed -n '/^== submit$/{n;p}' | grep -E '^[0-9]+$' || true)
  [ -n "${id}" ] || { echo "no job id parsed for ${k} ${LABEL}" >&2; exit 1; }
  sub=$([ "${k}" = geom ] && echo geom_v2_1 || echo slot)
  echo "${id} ${LABEL} ${k} gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/${LABEL}/${sub}" >> "${L}/watch_jobs_v2_1.txt"
  echo "$(TZ=America/New_York date '+%F %T %Z') submitted ${k} ${LABEL} job ${id} on ${PART}" | tee -a "${L}/submissions_v2_1.log"
  sleep 20
done
if ! { [ -f "${L}/watchdog_v2_1.pid" ] && kill -0 "$(cat "${L}/watchdog_v2_1.pid")" 2>/dev/null; }; then
  setsid nohup bash "${GV}/watchdog_v2_1.sh" >> "${L}/watchdog_v2_1.nohup" 2>&1 < /dev/null &
  sleep 1; echo "watchdog_v2_1 started pid $(cat "${L}/watchdog_v2_1.pid")"
else
  echo "watchdog_v2_1 already running pid $(cat "${L}/watchdog_v2_1.pid")"
fi
