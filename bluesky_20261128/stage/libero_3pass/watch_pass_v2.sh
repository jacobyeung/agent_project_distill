#!/usr/bin/env bash
# Read-only watchdog for one three-pass LIBERO protocol job (lane spatial_v2_v11/libero_three_pass_protocol), version 2.
# usage: setsid nohup bash stage/libero_3pass/watch_pass_v2.sh <JOBID> <TAG e.g. b0_s7_plus_a1> <N_EXPECT 376|500> > <nohup log> 2>&1 < /dev/null &
# Change from watch_pass.sh (Gemini Neon review, 19:33 EST): the job counts as finished only when sacct reports a
# terminal state; an empty squeue line with a non-terminal or empty sacct state (squeue error, sacct lag, COMPLETING)
# is logged and polled again, and three such polls in a row end the watch as "state unknown".
# One ssh per poll (squeue + sacct) under this lane's lock (one session at a time, >= 60 s apart), with BatchMode and a
# 45 s connect timeout under `timeout 90`. Status file: logs/libero_3pass/watch_<TAG>_<JOBID>.txt. Cadence: PENDING one
# line per 5 min; RUNNING one line per minute for the first 10 min, then per 5 min; ALERT lines for fatal log lines and for
# 20 min without progress. Last line WATCH_EXIT. Never cancels, releases, resubmits or deletes anything.
J=${1:?jobid}; TAG=${2:?tag}; NEXP=${3:?expected episodes}
BASE=/scratch/jjyeung/orch_home_distill/bluesky_20261128
STATUS=${BASE}/logs/libero_3pass/watch_${TAG}_${J}.txt
LOCK=${BASE}/stage/libero_3pass/.ssh.lock
STAMP=${BASE}/stage/libero_3pass/.ssh.stamp
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
LIVE=gs://cmu-gpucloud-jjyeung/vla_libero/libero_3pass_20261201/live/${TAG}/job_${J}.out
OUT=gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/libero_3pass_20261201/${TAG}
TERMINAL='^(COMPLETED|FAILED|CANCELLED|TIMEOUT|PREEMPTED|NODE_FAIL|OUT_OF_MEMORY|BOOT_FAIL|DEADLINE)'

et() { TZ=America/New_York date '+%F %T %Z'; }
say() { echo "$*" >> "${STATUS}"; }
poll() {
  exec 9>"${LOCK}"; flock 9
  local last now d; last=$(cat "${STAMP}" 2>/dev/null || echo 0); now=$(date +%s); d=$((60 - (now - last)))
  [ "${d}" -gt 0 ] && sleep "${d}"
  timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard "echo \"SQ=\$(squeue -j ${J} -h -o '%T|%M|%N|%r' 2>/dev/null)\"; echo \"SA=\$(sacct -j ${J} -X -n -P -o State,ExitCode,Elapsed,NodeList 2>/dev/null | head -n 1)\"" 2>/dev/null
  date +%s > "${STAMP}"
  flock -u 9; exec 9>&-
}
count() { printf '%s\n' "$1" | grep -oE 'step_10000[a-z_0-9]*/[a-z_]+=[0-9]+ok[0-9]+' | tail -n 1 | sed 's/.*=//'; }

fails=0; odd=0; t_run=""; last_prog=""; t_prog=$(date +%s)
say "$(et) WATCH_START job=${J} tag=${TAG} pid=$$ script=watch_pass_v2.sh live=${LIVE} out=${OUT}/"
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
  if [ -z "${sq}" ]; then
    if ! [[ "${sa}" =~ ${TERMINAL} ]]; then
      odd=$((odd + 1)); say "$(et) no squeue line but sacct=[${sa}] is not terminal (${odd} in a row); polling again"
      if [ "${odd}" -ge 3 ]; then say "$(et) WATCH_EXIT state unknown after 3 inconsistent polls: sacct=[${sa}]"; exit 4; fi
      sleep 60; continue
    fi
    live=$(timeout 60 "${G}" storage cat "${LIVE}" 2>/dev/null)
    lastlines=$(printf '%s\n' "${live}" | grep -E 'PARITY_DONE|PARITY_FATAL|PARITY_FAILED|PARITY_CELL_FAIL|PARITY_TERM|\[parity\] unit .* rc=' | tail -n 4 | tr '\n' ' ' | cut -c1-800)
    c=$(count "$(printf '%s\n' "${live}" | grep -E '\[progress\]' | tail -n 1)")
    counts=$(timeout 60 "${G}" storage cat "${OUT}/logs/final_counts.txt" 2>/dev/null | tr '\n' ' ')
    say "$(et) WATCH_EXIT sacct=[${sa}] progress=${c:--}/${NEXP} final_counts=[${counts}] live=[${lastlines}]"
    exit 0
  fi
  odd=0
  case "${state}" in
    RUNNING)
      [ -n "${t_run}" ] || { t_run=${now}; say "$(et) RUNNING_START node=$(printf '%s' "${sq}" | cut -d'|' -f3)"; }
      live=$(timeout 60 "${G}" storage cat "${LIVE}" 2>/dev/null)
      lastp=$(printf '%s\n' "${live}" | grep -E '\[parity\]' | tail -n 1 | cut -c1-200)
      prog=$(printf '%s\n' "${live}" | grep -E '\[progress\]' | tail -n 1)
      bad=$(printf '%s\n' "${live}" | grep -m1 -E 'PARITY_FATAL|PARITY_FAILED|PARITY_CELL_FAIL|Traceback' | cut -c1-200)
      sig="${lastp}|${prog}"
      if [ "${sig}" != "${last_prog}" ]; then last_prog=${sig}; t_prog=${now}; fi
      c=$(count "${prog}")
      say "$(et) RUNNING elapsed=$(printf '%s' "${sq}" | cut -d'|' -f2) node=$(printf '%s' "${sq}" | cut -d'|' -f3) episodes=${c:--}/${NEXP} last=[${lastp}]"
      [ -n "${bad}" ] && say "$(et) ALERT live log: ${bad}"
      [ $((now - t_prog)) -ge 1200 ] && say "$(et) ALERT no new launcher or progress line for $(( (now - t_prog) / 60 )) min"
      if [ $((now - t_run)) -lt 600 ]; then sleep 1; else sleep 240; fi ;;
    *)
      say "$(et) ${state:-?} reason=$(printf '%s' "${sq}" | cut -d'|' -f4) sacct=[${sa}]"
      sleep 240 ;;
  esac
done
