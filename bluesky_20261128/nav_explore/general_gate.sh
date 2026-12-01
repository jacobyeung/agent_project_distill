#!/usr/bin/env bash
# Lane nav_explore_1201 (read only): wait until the orchestrator's condition for moving this lane's GPU jobs to `general`
# holds (fewer than 5 of our jobs on general AND no pending a15_nav5_collect job there), or until 14:30 ET with the same
# check. One `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard` every 3 minutes; prints one line and exits
# when the condition holds; gives up after 2 ssh failures in a row or at the deadline argument (epoch seconds).
LOG=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore/general_gate.log
DEADLINE="${1:-0}"
fails=0
while true; do
  out=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard \
    'echo "N=$(squeue -u jjyeung -p general -h | wc -l) PENDCOLL=$(squeue -u jjyeung -p general -h -t PENDING -o %j | grep -c a15_nav5_collect)"' 2>/dev/null | grep -E '^N=')
  now="$(TZ=America/New_York date '+%F %T %Z')"
  if [ -z "${out}" ]; then
    fails=$((fails + 1)); echo "${now} ssh_failed (${fails})" >>"${LOG}"
    [ "${fails}" -ge 2 ] && { echo "${now} GATE_EXIT ssh failed twice"; exit 3; }
  else
    fails=0
    echo "${now} ${out}" >>"${LOG}"
    n=$(echo "${out}" | sed -n 's/.*N=\([0-9]*\).*/\1/p'); pc=$(echo "${out}" | sed -n 's/.*PENDCOLL=\([0-9]*\).*/\1/p')
    if [ "${n}" -lt 5 ] && [ "${pc}" -eq 0 ]; then echo "${now} GATE_OPEN ${out}"; exit 0; fi
  fi
  if [ "${DEADLINE}" -gt 0 ] && [ "$(date +%s)" -ge "${DEADLINE}" ]; then echo "${now} GATE_DEADLINE ${out}"; exit 4; fi
  sleep 180
done
