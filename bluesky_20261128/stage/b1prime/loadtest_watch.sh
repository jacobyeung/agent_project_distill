#!/usr/bin/env bash
# Watchdog for the B1prime eval-path CPU load test (derived from smoke_watch.sh) (run on Trinity; reads only; never acts on the job).
# usage: setsid nohup stage/b1prime/smoke_watch.sh <jobid> > logs/b1prime/smoke_watch.nohup 2>&1 < /dev/null &
# Cadence: one line a minute while PENDING and for the first 20 min of RUNNING (and while an alarm is active), then every
# 5 min. Each check reads Slurm state (one plain `ssh orchard`, BatchMode, ConnectTimeout 45, under timeout 90) AND the
# job's live log on GCS (latest stage marker / step line). An ssh failure alone raises no alarm. Alarms: error signature
# in the live log, no log progress for 15 min while RUNNING. Ends with WATCH_EXIT and the sacct state.
set -uo pipefail
JID="${1:?jobid}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
ST="${WS}/logs/b1prime/loadtest_watch_status.txt"
LOGURI="gs://cmu-gpucloud-jjyeung/orchard_live_logs/b1prime_v1/eval_loadtest/job_${JID}.log"
SNAP="${WS}/logs/b1prime/loadtest_live_${JID}.log"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
run_start=""; last_sig=""; last_sig_t=$(date +%s)
note() { echo "$(TZ=America/New_York date '+%F %T %Z') $*" >> "${ST}"; }
note "WATCH_START job=${JID} live=${LOGURI} pid=$$"
while true; do
  now=$(date +%s)
  q=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard \
      "squeue -j ${JID} -h -o '%T|%M|%N|%r' 2>/dev/null; echo '#'; sacct -j ${JID} -X -n -P -o State,ExitCode,Elapsed,MaxRSS 2>/dev/null | head -1" 2>/dev/null)
  sshrc=$?
  sq=$(printf '%s\n' "${q}" | sed -n '1{/^#$/d;p}'); sa=$(printf '%s\n' "${q}" | sed -n '/^#$/{n;p}')
  state="${sq%%|*}"; [ -z "${state}" ] && state="$(printf '%s' "${sa}" | cut -d'|' -f1)"
  timeout 120 "${G}" storage cp "${LOGURI}" "${SNAP}" >/dev/null 2>&1
  nlines=$(wc -l < "${SNAP}" 2>/dev/null || echo 0)
  step=$(grep -a -o 'LOADTEST_ANSWER protocol=[a-z]* row=[^ ]*.*' "${SNAP}" 2>/dev/null | tail -1)
  marks=$(grep -a -o -E '(LOADTEST|B1P_STAGE)_[A-Z0-9_]+' "${SNAP}" 2>/dev/null | tail -1)
  err=$(grep -a -c -E 'Traceback|B1PRIME_[A-Z_]*FAIL|ok=False|non-finite|NCCL (WARN|error)|CUDA out of memory|OutOfMemoryError|Killed' "${SNAP}" 2>/dev/null | head -1); err=${err:-0}
  sig="${nlines}|${step}"
  [ "${sig}" != "${last_sig}" ] && { last_sig="${sig}"; last_sig_t=${now}; }
  alarm=""
  [ "${err}" != "0" ] && alarm+="error_signature_x${err} "
  if [ "${state}" = "RUNNING" ]; then
    [ -z "${run_start}" ] && run_start=${now}
    [ $((now - last_sig_t)) -gt 900 ] && alarm+="no_log_progress_15min "
  fi
  note "job=${state:-?} ssh_rc=${sshrc} sq=[${sq}] sacct=[${sa}] log_lines=${nlines} last_mark=[${marks:-none}] last_step=[${step:-none}] errors=${err} ${alarm:+ALARM=${alarm}}"
  case "${state}" in
    COMPLETED|FAILED|CANCELLED*|TIMEOUT|OUT_OF_MEMORY|NODE_FAIL|PREEMPTED|BOOT_FAIL|DEADLINE)
      sleep 90; timeout 120 "${G}" storage cp "${LOGURI}" "${SNAP}" >/dev/null 2>&1
      sa2=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard "sacct -j ${JID} -n -P -o JobID,State,ExitCode,Elapsed,MaxRSS 2>/dev/null" 2>/dev/null | tr '\n' ';')
      note "WATCH_EXIT state=${state} sacct=[${sa2:-${sa}}]"; exit 0;;
  esac
  if [ -n "${alarm}" ] || [ "${state}" != "RUNNING" ]; then interval=60
  elif [ $((now - run_start)) -lt 1200 ]; then interval=60
  else interval=300; fi
  sleep "${interval}"
done
