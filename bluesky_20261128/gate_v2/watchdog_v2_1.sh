#!/usr/bin/env bash
# Detached watchdog for the v2.1 gate jobs: watchdog_v2.sh with its own registry and pid file, so it never shares state
# with a v2 watchdog. One `ssh orchard` poll per cycle covers every registered job (never more often than once a minute).
#   register:  echo "<jobid> <label> <kind> <out_uri>" >> logs/gate_v2/watch_jobs_v2_1.txt
#   start:     setsid nohup bash watchdog_v2_1.sh >> logs/gate_v2/watchdog_v2_1.nohup 2>&1 < /dev/null &
# Per job it appends to logs/gate_v2/watch_<jobid>_status.txt: time (ET), squeue/sacct state, node, the job's GCS log
# size and last line; a terminal sacct state ends the file with "WATCH_EXIT <state> <exitcode> elapsed=<t>".
# Cadence: 60 s while any job is pending, younger than 10 min running, new, just exited, or showed no new log output at
# the last check; else 300 s. Exits when every registered job has WATCH_EXIT. Never cancels, holds or modifies any job.
set -uo pipefail
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
L="${WS}/logs/gate_v2"
REG="${L}/watch_jobs_v2_1.txt"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PIDF="${L}/watchdog_v2_1.pid"
echo $$ > "${PIDF}"
declare -A LASTSIZE STALL SEEN
while true; do
  live=()
  while read -r id label kind uri; do
    [ -n "${id:-}" ] || continue
    st="${L}/watch_${id}_status.txt"
    if [ -f "${st}" ] && tail -n 1 "${st}" | grep -q '^WATCH_EXIT'; then continue; fi
    live+=("${id}|${label}|${kind}|${uri}")
  done < <(cat "${REG}" 2>/dev/null)
  if [ "${#live[@]}" -eq 0 ]; then echo "$(TZ=America/New_York date '+%F %T %Z') no live jobs; watchdog_v2_1 exits"; break; fi
  ids=$(printf '%s\n' "${live[@]}" | cut -d'|' -f1 | paste -sd,)
  snap=$(timeout 90 ssh orchard "squeue -j ${ids} -h -o '%i|%T|%M|%R' 2>/dev/null; echo '==SACCT'; sacct -j ${ids} -X -n -P -o JobID,State,ExitCode,Elapsed,NodeList 2>/dev/null" 2>/dev/null)
  ok=$?
  fast=0
  now=$(TZ=America/New_York date '+%F %T %Z')
  for rec in "${live[@]}"; do
    IFS='|' read -r id label kind uri <<<"${rec}"
    st="${L}/watch_${id}_status.txt"
    [ -n "${SEEN[$id]:-}" ] || { SEEN[$id]=1; fast=1; }
    if [ "${ok}" -ne 0 ]; then echo "${now} POLL_FAIL ssh rc=${ok}" >> "${st}"; fast=1; continue; fi
    sq=$(printf '%s\n' "${snap}" | awk '/^==SACCT$/{exit} {print}' | grep "^${id}|" | head -n 1)
    sa=$(printf '%s\n' "${snap}" | awk 'f{print} /^==SACCT$/{f=1}' | grep "^${id}|" | head -n 1)
    state=$(echo "${sa}" | cut -d'|' -f2); exitc=$(echo "${sa}" | cut -d'|' -f3); elapsed=$(echo "${sa}" | cut -d'|' -f4); node=$(echo "${sa}" | cut -d'|' -f5)
    loginfo=$("${G}" storage ls -l "${uri%/}/job_${id}.log" 2>/dev/null | head -n 1 | awk '{print $1}')
    size="${loginfo:-0}"
    lastline=""
    if [ "${size}" != "0" ]; then lastline=$("${G}" storage cat "${uri%/}/job_${id}.log" 2>/dev/null | grep -v '^\s*$' | tail -n 1 | cut -c1-200); fi
    prev="${LASTSIZE[$id]:-0}"
    grew=$([ "${size}" != "${prev}" ] && echo yes || echo no)
    LASTSIZE[$id]="${size}"
    echo "${now} squeue=[${sq:-none}] sacct=[${state:-?} ${exitc:-?} ${elapsed:-?} ${node:-?}] log_bytes=${size} grew=${grew} last=[${lastline}]" >> "${st}"
    case "${state}" in
      COMPLETED|FAILED|CANCELLED*|TIMEOUT|PREEMPTED|NODE_FAIL|OUT_OF_MEMORY|BOOT_FAIL|DEADLINE)
        echo "WATCH_EXIT ${state} ${exitc} elapsed=${elapsed} node=${node}" >> "${st}"; fast=1; continue ;;
    esac
    if [ "${state}" = "RUNNING" ] && [ "${grew}" = "no" ]; then
      STALL[$id]=$(( ${STALL[$id]:-0} + 1 ))
      [ "${STALL[$id]}" -ge 2 ] && echo "${now} ALERT no new log output for ${STALL[$id]} checks" >> "${st}"
      fast=1
    else
      STALL[$id]=0
    fi
    secs=0
    if [[ "${elapsed:-}" =~ ^([0-9]+-)?([0-9]+):([0-9]+):([0-9]+)$ ]]; then secs=$(( 10#${BASH_REMATCH[2]} * 3600 + 10#${BASH_REMATCH[3]} * 60 + 10#${BASH_REMATCH[4]} )); fi
    if [ "${state}" != "RUNNING" ] || [ "${secs}" -lt 600 ]; then fast=1; fi
  done
  if [ "${fast}" = 1 ]; then sleep 60; else sleep 300; fi
done
