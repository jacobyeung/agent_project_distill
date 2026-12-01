#!/usr/bin/env bash
# Lane nav_explore_1201: submit this lane's dry-run-checked probe jobs in order, keeping at most 2 of the lane's jobs
# queued or running (jobs.txt minus ENDED lines in the watchdog status). Local file reads only; each submission goes
# through dry_submit.sh (refuses stale or failed dry checks and bA_* jobs). Never cancels or deletes anything.
# Usage: slot_queue.sh <job name>...   (log: logs/nav_explore/slot_queue.log)
L=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore
S=/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_explore
LOG=${L}/slot_queue.log
et() { TZ=America/New_York date '+%F %T %Z'; }
echo "$(et) QUEUE_START $*" >>"${LOG}"
for name in "$@"; do
  while true; do
    sub=$(grep -cE '^[0-9]+ ' "${L}/jobs.txt" 2>/dev/null || echo 0)
    ended=$(grep -oE 'J=[0-9]+ ENDED' "${L}/watch_status.txt" 2>/dev/null | sort -u | wc -l)
    active=$((sub - ended))
    [ "${active}" -lt 2 ] && break
    sleep 20
  done
  echo "$(et) submitting ${name} (active=${active})" >>"${LOG}"
  bash "${S}/dry_submit.sh" "${name}" submit >>"${LOG}" 2>&1 || echo "$(et) submit of ${name} refused or failed" >>"${LOG}"
  sleep 30
done
echo "$(et) QUEUE_DONE" >>"${LOG}"
