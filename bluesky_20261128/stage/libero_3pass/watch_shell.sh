#!/usr/bin/env bash
# Read-only watchdog for a Stage-2 step-0 shell job (submit_shell_s2step0.sh). Lane libero_ft_harden_and_matched_arms.
# usage: setsid nohup bash stage/libero_3pass/watch_shell.sh <JOBID> <b0|b1> > logs/libero_3pass/watch_shell_<arm>_<JOBID>.nohup 2>&1 < /dev/null &
# Status file logs/libero_3pass/watch_shell_<arm>_<JOBID>.txt, last line WATCH_EXIT. One ssh per poll (squeue + sacct)
# under the lane lock (one session at a time, >= 60 s apart). Cadence: PENDING/held one line per 5 min; on the change to
# RUNNING one line per minute for the first 30 min, then per 5 min. While RUNNING it reads the live log
# gs://cmu-gpucloud-jjyeung/orchard_live_logs/lb_shell_<arm>_s2step0/job_<JOBID>.out and reports milestones (m544 staging,
# training launch, cold-reload verification, verified upload, completion) and ALERTs on Traceback/FATAL/Error lines and on
# 20 min without a new milestone. On exit it lists the bundle prefix. Never cancels, releases or deletes anything.
J=${1:?jobid}; ARM=${2:?arm}
BASE=/scratch/jjyeung/orch_home_distill/bluesky_20261128
STATUS=${BASE}/logs/libero_3pass/watch_shell_${ARM}_${J}.txt
LOCK=${BASE}/stage/libero_3pass/.ssh.lock
STAMP=${BASE}/stage/libero_3pass/.ssh.stamp
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
LIVE=gs://cmu-gpucloud-jjyeung/orchard_live_logs/lb_shell_${ARM}_s2step0/job_${J}.out
BUNDLE=gs://cmu-gpucloud-jjyeung/spatial_v2/lb_shell_${ARM}_s2step0/consolidated_bundle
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
MILE='Starting Spatial-V2 Stage-2|M544_STAGE_OK|M544_SHELL_HF_OK|Launching 4x H100|Stage-2 DONE|Running isolated offline cold-reload|Cold-Reload Verify PASS|Uploading run receipts|Verified GCS upload|Stage-2 complete'
BAD='Traceback|FATAL|Error|M544_STAGE_REFUSED|Killed|out of memory'
TERMINAL='^(COMPLETED|FAILED|CANCELLED|TIMEOUT|PREEMPTED|NODE_FAIL|OUT_OF_MEMORY|BOOT_FAIL|DEADLINE)'
fails=0; odd=0; t_run=""; last_mile=""; t_mile=$(date +%s); alerted=""
say "$(et) WATCH_START job=${J} arm=${ARM} pid=$$ live=${LIVE} bundle=${BUNDLE}"
while true; do
  out=$(poll)
  if ! printf '%s\n' "${out}" | grep -q '^SA='; then
    fails=$((fails + 1)); say "$(et) ssh_failed (${fails} in a row)"
    if [ "${fails}" -ge 2 ]; then say "$(et) WATCH_EXIT ssh failed twice in a row; job state unknown"; exit 3; fi
    sleep 120; continue
  fi
  fails=0
  sq=$(printf '%s\n' "${out}" | sed -n 's/^SQ=//p' | head -n 1)
  sa=$(printf '%s\n' "${out}" | sed -n 's/^SA=//p' | head -n 1)
  state=${sq%%|*}; now=$(date +%s)
  if [ -z "${sq}" ] && ! [[ "${sa}" =~ ${TERMINAL} ]]; then
    odd=$((odd + 1)); say "$(et) no squeue line but sacct=[${sa}] is not terminal (${odd} in a row)"
    if [ "${odd}" -ge 3 ]; then say "$(et) WATCH_EXIT state unknown after 3 inconsistent polls"; exit 4; fi
    sleep 60; continue
  fi
  odd=0
  if [ -n "${t_run}" ] || [ -z "${sq}" ]; then live=$(timeout 60 "${G}" storage cat "${LIVE}" 2>/dev/null); fi
  if [ -z "${sq}" ]; then
    tailx=$(printf '%s\n' "${live}" | grep -E "${MILE}|${BAD}" | tail -n 4 | tr '\n' ' ' | cut -c1-700)
    bl=$(timeout 60 "${G}" storage ls -l "${BUNDLE}/" 2>&1 | grep -E 'model_consolidated|TOTAL|matched no objects' | tr '\n' ' ' | cut -c1-400)
    sha=$(timeout 60 "${G}" storage cat "${BUNDLE}/model_consolidated.safetensors.sha256" 2>/dev/null | awk '{print $1}')
    say "$(et) WATCH_EXIT sacct=[${sa}] bundle=[${bl}] weights_sha256=${sha:-none} live=[${tailx}]"; exit 0
  fi
  if [ "${state}" = RUNNING ]; then
    [ -n "${t_run}" ] || { t_run=${now}; t_mile=${now}; say "$(et) RUNNING_START node=$(printf '%s' "${sq}" | cut -d'|' -f3)"; live=$(timeout 60 "${G}" storage cat "${LIVE}" 2>/dev/null); }
    m=$(printf '%s\n' "${live}" | grep -E "${MILE}" | tail -n 1 | cut -c1-200)
    if [ -n "${m}" ] && [ "${m}" != "${last_mile}" ]; then last_mile=${m}; t_mile=${now}; fi
    bad=$(printf '%s\n' "${live}" | grep -m1 -E "${BAD}" | cut -c1-240)
    say "$(et) RUNNING elapsed=$(printf '%s' "${sq}" | cut -d'|' -f2) last=[${last_mile:-no milestone yet}] livelines=$(printf '%s\n' "${live}" | grep -c .)"
    if [ -n "${bad}" ] && [ "${bad}" != "${alerted}" ]; then alerted=${bad}; say "$(et) ALERT live log: ${bad}"; fi
    [ $((now - t_mile)) -ge 1200 ] && say "$(et) ALERT no new milestone for $(( (now - t_mile) / 60 )) min"
    if [ $((now - t_run)) -lt 1800 ]; then sleep 1; else sleep 240; fi
  else
    say "$(et) ${state:-?} reason=$(printf '%s' "${sq}" | cut -d'|' -f4) sacct=[${sa}]"; sleep 240
  fi
done
