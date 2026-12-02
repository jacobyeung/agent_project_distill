#!/usr/bin/env bash
# n2n3_bridge.sh <placeholder_jobid> <next_job_name> <status_file> [<stop_file> <stop_regex>]
# Orchestrator's bridge for a gap between two 4-GPU jobs. A placeholder 4-GPU job (it only sleeps) sits in the release
# chain right after the first job and so takes the node the moment that job ends. This helper waits until the next real
# job (submitted by another waiter, known only by its job NAME) is in our queue, then cancels the placeholder, so the next
# job starts back to back on the same four GPUs. It also cancels the placeholder if the stop file shows the stop regex
# (the next job will never come). It touches only the placeholder; one poll a minute.
set -u
PH="${1:?placeholder job id}"; NAME="${2:?next job name}"; ST="${3:?status file}"; STOPF="${4:-}"; STOPRE="${5:-}"
log(){ echo "$(TZ=America/New_York date '+%F %T') EST $*" >> "${ST}"; }
sq(){ timeout 80 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard "$1" 2>/dev/null; }
log "BRIDGE_START pid $$ placeholder ${PH} waits for a job named ${NAME}"
t0=$(date +%s)
while :; do
  [ $(( $(date +%s) - t0 )) -gt 129600 ] && { log "BRIDGE_EXIT 36 h without the next job; placeholder ${PH} left as it is"; exit 0; }
  q=$(sq 'squeue -u jjyeung -h -p advanced -o "%i %j %T"')
  if [ -n "${q}" ]; then
    ph=$(echo "${q}" | awk -v id="${PH}" '$1==id {print $3}')
    nx=$(echo "${q}" | awk -v n="${NAME}" '$2==n {print $1" "$3}' | head -1)
    if [ -z "${ph}" ]; then
      fin=$(sq "sacct -n -X -j ${PH} -o State" | head -1 | awk '{print $1}')
      case "${fin}" in COMPLETED|FAILED|TIMEOUT|CANCELLED*|NODE_FAIL|OUT_OF_MEMORY|PREEMPTED) log "BRIDGE_EXIT placeholder ${PH} ended ${fin} (next job: ${nx:-not seen})"; exit 0;; esac
    fi
    if [ -n "${nx}" ] && [ -n "${ph}" ]; then
      out=$(sq "scancel ${PH} && echo CANCEL_OK")
      if echo "${out}" | grep -q CANCEL_OK; then log "BRIDGE_CANCELLED placeholder ${PH} (was ${ph}) because the next job is queued: ${nx}"; exit 0; fi
      log "BRIDGE_CANCEL_FAILED placeholder ${PH}; retry in 60 s"
    fi
    if [ -n "${STOPF}" ] && [ -n "${STOPRE}" ] && [ "${ph}" = RUNNING ] && grep -q -E "${STOPRE}" "${STOPF}" 2>/dev/null; then
      out=$(sq "scancel ${PH} && echo CANCEL_OK")
      echo "${out}" | grep -q CANCEL_OK && { log "BRIDGE_CANCELLED placeholder ${PH}: stop line found in ${STOPF}; the next job will not come"; exit 0; }
    fi
  fi
  sleep 60
done
