#!/usr/bin/env bash
# Watchdog for one B1' Orchard job (run on Trinity; never acts on the job).
# usage: watch_b1prime.sh <jobid> <gs://live-log-prefix> [status_file]
#   e.g. setsid nohup stage/b1prime/watch_b1prime.sh 178xxx gs://cmu-gpucloud-jjyeung/orchard_live_logs/b1prime_v1/full_lr2e-6 \
#        logs/b1prime/watch_178xxx.txt > logs/b1prime/watch_178xxx.nohup 2>&1 &
# Cadence (USER RULING 2026-09-16): 5 min while PENDING; every 1 min for the first 30 min of RUNNING and while an alarm
# is active; then 2, 5 and 10 min once steps keep landing. Each check reads BOTH Slurm state (one ssh, BatchMode,
# ConnectTimeout 45, timeout 90, plain `ssh orchard`) AND the live log on GCS (outputs landing: the latest
# `[B1P] phase=.. step=..` line). Alarms: no new step for 15 min while RUNNING (after the first step), no first step
# within 45 min of RUNNING, an error signature (Traceback, B1PRIME_*_FAIL, non-finite, NCCL, CUDA out of memory),
# two ssh failures in a row, or a terminal state other than COMPLETED. Ends with WATCH_EXIT <state>.
set -uo pipefail
JID="${1:?jobid}"; LIVE="${2:?gs live-log prefix}"
ST="${3:-/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/b1prime/watch_${JID}.txt}"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
LOGURI="${LIVE%/}/job_${JID}.log"
SNAP="$(dirname "${ST}")/live_${JID}.log"
ssh_fail=0; run_start=""; last_step=""; last_step_t=$(date +%s); interval=300; stable=0
note() { echo "$(TZ=America/New_York date '+%F %T %Z') $*" >> "${ST}"; }
note "WATCH_START job=${JID} live=${LOGURI}"
while true; do
  now=$(date +%s)
  q=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard \
      "squeue -j ${JID} -h -o '%T|%M|%N|%r' 2>/dev/null; sacct -j ${JID} -X -n -P -o State,ExitCode,Elapsed 2>/dev/null | head -1" 2>/dev/null)
  if [ $? -ne 0 ] || [ -z "${q}" ]; then ssh_fail=$((ssh_fail + 1)); else ssh_fail=0; fi
  sq=$(printf '%s\n' "${q}" | sed -n 1p); sa=$(printf '%s\n' "${q}" | sed -n 2p)
  state="${sq%%|*}"; [ -z "${state}" ] && state="$(printf '%s' "${sa}" | cut -d'|' -f1)"
  timeout 120 "${G}" storage cp "${LOGURI}" "${SNAP}" >/dev/null 2>&1
  step=$(grep -a -o '\[B1P\] phase=[0-9]* step=[0-9]*/[0-9]*[^\n]*' "${SNAP}" 2>/dev/null | tail -1)
  marks=$(grep -a -o -E 'B1PRIME_(ROWS_FILE|DATA_OK|SCHEDULE_PIN|MODEL|FSDP2|PHASE_START|PHASE1_SAVED|EXPORT_TAR|RELOAD|DONE|TRAIN_END|CPU_PROOF|TIMING)[^ ]*( [^ ]*){0,3}' "${SNAP}" 2>/dev/null | tail -2 | tr '\n' ';')
  err=$(grep -a -c -E 'Traceback|B1PRIME_[A-Z_]*FAIL|non-finite|NCCL (WARN|error)|CUDA out of memory|OutOfMemoryError' "${SNAP}" 2>/dev/null | head -1); err=${err:-0}
  alarm=""
  [ "${ssh_fail}" -ge 2 ] && alarm+="ssh_fail_x${ssh_fail} "
  [ "${err}" != "0" ] && alarm+="error_signature_x${err} "
  if [ "${state}" = "RUNNING" ]; then
    [ -z "${run_start}" ] && run_start=${now}
    if [ -n "${step}" ] && [ "${step}" != "${last_step}" ]; then last_step="${step}"; last_step_t=${now}; stable=$((stable + 1)); fi
    if [ -z "${last_step}" ] && [ $((now - run_start)) -gt 2700 ]; then alarm+="no_first_step_45min "; fi
    if [ -n "${last_step}" ] && [ $((now - last_step_t)) -gt 900 ]; then alarm+="no_new_step_15min "; fi
  fi
  note "job=${state:-?} sq=[${sq}] sacct=[${sa}] last=[${step:-none}] marks=[${marks}] errors=${err} ${alarm:+ALARM=${alarm}}"
  case "${state}" in
    COMPLETED|FAILED|CANCELLED*|TIMEOUT|OUT_OF_MEMORY|NODE_FAIL|PREEMPTED|BOOT_FAIL|DEADLINE)
      note "WATCH_EXIT state=${state} sacct=[${sa}]"; exit 0;;
  esac
  if [ -n "${alarm}" ]; then interval=60
  elif [ "${state}" = "RUNNING" ]; then
    if [ $((now - run_start)) -lt 1800 ]; then interval=60
    elif [ "${stable}" -lt 10 ]; then interval=120
    elif [ "${stable}" -lt 20 ]; then interval=300
    else interval=600; fi
  else interval=300; fi
  sleep "${interval}"
done
