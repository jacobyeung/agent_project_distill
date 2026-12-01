#!/usr/bin/env bash
# Read-only watchdog for the debug_env_shift confirmation job (B0, +Cam, two passes; lane libero_confirm_b0_plus_2pass).
# usage: setsid nohup bash watch_confirm_2pass.sh <JOBID> > <log> 2>&1 < /dev/null &
# Copy of stage/libero_env_parity/watch_parity_v3.sh. Changes: the live-log and output prefixes and the status file point
# at confirm_b0_plus_2pass, and each line carries per-pass progress (pass1 = eval/step_10000_plus, pass2 =
# eval/step_10000_plus_r2; "<episodes>ok<successes>", of 376 each).
# One `ssh orchard` call per poll (squeue + sacct), serialized with the lane's other watchdogs through the shared flock and
# timestamp (never more than one ssh session at a time, never more than one poll a minute).
# Cadence: PENDING (held or queued) one line per 5 min; RUNNING one line per minute for the first 10 min, then per 5 min.
# Ends with a WATCH_EXIT line carrying the sacct state when the job leaves the queue, or when ssh fails twice in a row.
# Never cancels, releases, resubmits or deletes anything.
J=${1:?jobid}
BASE=/scratch/jjyeung/orch_home_distill/bluesky_20261128
STATUS=${BASE}/logs/libero_env_parity_confirm_b0_plus_2pass_watch_status.txt
LOCK=${BASE}/stage/libero_env_parity/.watch_ssh.lock
STAMP=${BASE}/stage/libero_env_parity/.watch_ssh.stamp
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
LIVE=gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/debug_env_shift/live/confirm_b0_plus_2pass/job_${J}.out
OUT=gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/debug_env_shift/confirm_b0_plus_2pass

et() { TZ=America/New_York date '+%F %T %Z'; }
say() { echo "$*" >> "${STATUS}"; }
poll() {  # serialized across this lane's watchdogs: >= 60 s between ssh calls, one session at a time
  exec 9>"${LOCK}"; flock 9
  local last now d; last=$(cat "${STAMP}" 2>/dev/null || echo 0); now=$(date +%s); d=$((60 - (now - last)))
  [ "${d}" -gt 0 ] && sleep "${d}"
  date +%s > "${STAMP}"
  timeout 90 ssh orchard "echo \"SQ=\$(squeue -j ${J} -h -o '%T|%M|%N|%r' 2>/dev/null)\"; echo \"SA=\$(sacct -j ${J} -X -n -P -o State,ExitCode,Elapsed,NodeList 2>/dev/null | head -n 1)\"" 2>/dev/null
  flock -u 9; exec 9>&-
}
passes() {  # per-pass counts from the last [progress] line
  local p="$1" a b
  a=$(printf '%s\n' "${p}" | grep -oE 'step_10000_plus/[a-z_]+=[0-9]+ok[0-9]+' | sed 's/.*=//')
  b=$(printf '%s\n' "${p}" | grep -oE 'step_10000_plus_r2/[a-z_]+=[0-9]+ok[0-9]+' | sed 's/.*=//')
  echo "pass1=${a:--}/376 pass2=${b:--}/376"
}

fails=0; t_run=""; last_prog=""; t_prog=$(date +%s)
say "$(et) WATCH_START job=${J} arm=b0 two-pass pid=$$ live=${LIVE} out=${OUT}/"
while true; do
  out=$(poll)
  if ! printf '%s\n' "${out}" | grep -q '^SA='; then
    fails=$((fails + 1)); say "$(et) ssh_failed (${fails} in a row)"
    if [ "${fails}" -ge 2 ]; then say "$(et) WATCH_EXIT ssh failed twice in a row; job state unknown"; exit 3; fi
    sleep 300; continue
  fi
  fails=0
  sq=$(printf '%s\n' "${out}" | sed -n 's/^SQ=//p' | head -n 1)
  sa=$(printf '%s\n' "${out}" | sed -n 's/^SA=//p' | head -n 1)
  state=${sq%%|*}
  now=$(date +%s)
  if [ -z "${sq}" ]; then  # left the queue
    live=$(timeout 60 "${G}" storage cat "${LIVE}" 2>/dev/null)
    lastlines=$(printf '%s\n' "${live}" | grep -E 'PARITY_DONE|PARITY_FATAL|PARITY_FAILED|PARITY_CELL_FAIL|\[parity\] unit .* rc=' | tail -n 4 | tr '\n' ' ' | cut -c1-800)
    pp=$(passes "$(printf '%s\n' "${live}" | grep -E '\[progress\]' | tail -n 1)")
    counts=$(timeout 60 "${G}" storage cat "${OUT}/logs/final_counts.txt" 2>/dev/null | tr '\n' ' ')
    say "$(et) WATCH_EXIT sacct=[${sa}] ${pp} final_counts=[${counts}] live=[${lastlines}]"
    exit 0
  fi
  case "${state}" in
    RUNNING)
      [ -n "${t_run}" ] || { t_run=${now}; say "$(et) RUNNING_START node=$(printf '%s' "${sq}" | cut -d'|' -f3)"; }
      live=$(timeout 60 "${G}" storage cat "${LIVE}" 2>/dev/null)
      lastp=$(printf '%s\n' "${live}" | grep -E '\[parity\]' | tail -n 1 | cut -c1-220)
      prog=$(printf '%s\n' "${live}" | grep -E '\[progress\]' | tail -n 1)
      bad=$(printf '%s\n' "${live}" | grep -m1 -E 'PARITY_FATAL|PARITY_FAILED|PARITY_CELL_FAIL|Traceback' | cut -c1-200)
      sig="${lastp}|${prog}"
      if [ "${sig}" != "${last_prog}" ]; then last_prog=${sig}; t_prog=${now}; fi
      say "$(et) RUNNING elapsed=$(printf '%s' "${sq}" | cut -d'|' -f2) node=$(printf '%s' "${sq}" | cut -d'|' -f3) $(passes "${prog}") last=[${lastp}]"
      [ -n "${bad}" ] && say "$(et) ALERT live log: ${bad}"
      [ $((now - t_prog)) -ge 1200 ] && say "$(et) ALERT no new launcher or progress line for $(( (now - t_prog) / 60 )) min"
      if [ $((now - t_run)) -lt 600 ]; then sleep 1; else sleep 240; fi ;;
    *)
      say "$(et) ${state:-?} reason=$(printf '%s' "${sq}" | cut -d'|' -f4) sacct=[${sa}]"
      sleep 240 ;;
  esac
done
