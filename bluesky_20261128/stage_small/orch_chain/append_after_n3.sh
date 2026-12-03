#!/usr/bin/env bash
# append_after_n3.sh <order_file> <status_file> <placeholder_id> <n3_job_name> <stop_file> <stop_regex> <follower line>...
# Orchestrator's helper for the 4-GPU block after Stage 2. A follower line is "<jobid> comment"; the followers are HELD
# 4-GPU jobs that must run after Stage 3 (N3), whose job id is unknown until its waiter submits it. One of two events:
#  (a) a job named <n3_job_name> is in our advanced queue: append "<its id> N3" and the follower lines to the order file.
#      The release chain then releases the followers one by one once N3 runs.
#  (b) the stop file shows the stop regex (N3 will never come): append the follower lines, release the first follower,
#      confirm it is pending and no longer held, then cancel the placeholder if it is running, so the first follower takes
#      the node back to back. (The bridge must run WITHOUT its stop arguments, or it would cancel the placeholder first.)
# Appends lines to the order file; cancels nothing but the placeholder; releases nothing but the first follower in case (b).
set -u
ORDER="${1:?order file}"; ST="${2:?status file}"; PH="${3:?placeholder id}"; NAME="${4:?N3 job name}"
STOPF="${5:?stop file}"; STOPRE="${6:?stop regex}"; shift 6
[ "$#" -ge 1 ] || { echo "need at least one follower line" >&2; exit 2; }
FIRST=$(awk '{print $1}' <<<"$1")
log(){ echo "$(TZ=America/New_York date '+%F %T') EST $*" >> "${ST}"; }
sq(){ timeout 80 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard "$1" 2>/dev/null; }
add_followers(){ local l; for l in "$@"; do grep -q -E "^$(awk '{print $1}' <<<"${l}")( |\$)" "${ORDER}" || echo "${l}" >> "${ORDER}"; done; }
log "APPENDER_START pid $$ waits for a job named ${NAME} (or a stop line in ${STOPF}); followers: $*"
t0=$(date +%s)
while :; do
  [ $(( $(date +%s) - t0 )) -gt 129600 ] && { log "APPENDER_EXIT 36 h without ${NAME} or a stop line; nothing appended"; exit 0; }
  id=$(sq 'squeue -u jjyeung -h -p advanced -o "%i %j"' | awk -v n="${NAME}" '$2==n {print $1}' | head -1)
  if grep -q -E '^[0-9]+$' <<<"${id}"; then
    grep -q -E "^${id}( |\$)" "${ORDER}" || echo "${id} N3: Stage 3 on the native layout (submitted by its waiter; about 4:54)" >> "${ORDER}"
    add_followers "$@"
    log "APPENDER_DONE (a) N3 is job ${id}; order file now ends: $(awk 'NF{print $1}' "${ORDER}" | tail -$(( $# + 2 )) | tr '\n' ' ')"
    exit 0
  fi
  if grep -q -E "${STOPRE}" "${STOPF}" 2>/dev/null; then
    add_followers "$@"
    out=$(sq "scontrol release ${FIRST}; squeue -h -j ${FIRST} -o '%T %r'")
    log "APPENDER_STOP_SEEN stop line in ${STOPF}; followers appended; released ${FIRST}: '${out}'"
    k=0
    while [ "${k}" -lt 10 ]; do
      s=$(sq "squeue -h -j ${FIRST} -o '%T %r'")
      if grep -q -E '^(PENDING|RUNNING)' <<<"${s}" && ! grep -q 'JobHeldUser' <<<"${s}"; then
        ph=$(sq "squeue -h -j ${PH} -o %T" | head -1 | tr -d ' ')
        if [ "${ph}" = RUNNING ]; then
          c=$(sq "scancel ${PH} && echo CANCEL_OK")
          log "APPENDER_DONE (b) ${FIRST} is '${s}'; placeholder ${PH} was RUNNING: ${c:-cancel not confirmed}"
        else
          log "APPENDER_DONE (b) ${FIRST} is '${s}'; placeholder ${PH} is '${ph:-not in the queue}', left as it is"
        fi
        exit 0
      fi
      k=$((k+1)); sleep 30
    done
    log "APPENDER_ALERT ${FIRST} did not become pending and unheld after the stop line ('${s:-no squeue answer}'); placeholder ${PH} not cancelled"
    exit 1
  fi
  sleep 60
done
