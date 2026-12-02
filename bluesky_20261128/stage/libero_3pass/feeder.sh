#!/usr/bin/env bash
# Queue feeder for the baseline passes of the three-pass LIBERO protocol (lane spatial_v2_v11/libero_three_pass_protocol).
# usage: setsid nohup bash stage/libero_3pass/feeder.sh > logs/libero_3pass/feeder.nohup 2>&1 < /dev/null &
# Keeps at most 2 of this lane's passes queued or running on Orchard `preempt` by submitting the next pass of the fixed
# order below (through submit_pass.sh: dry run, slot check, submit, watchdog) when a watched pass leaves the queue.
# It reads only the watchdogs' status files (no ssh of its own except through submit_pass.sh).
# Outcome of a finished pass (its watchdog's WATCH_EXIT line):
#   COMPLETED 0:0 with PARITY_DONE           -> done;
#   PREEMPTED or NODE_FAIL                   -> resubmitted (next attempt number, at most attempt 4), at the front of the queue;
#   anything else, a fifth attempt, or a COMPLETED pass whose final_counts lack the full cell -> FEEDER_STOP: no further
#   submissions; the cause is written below. (Attempt numbers start at 2 for b0 s7 +Cam: its attempt 1 was cancelled before start.)
# Stop it by creating logs/libero_3pass/FEEDER_STOP (it exits at its next check, within 5 min).
# Status: logs/libero_3pass/feeder_status.txt, last line WATCH_EXIT. Never cancels, holds, releases or deletes anything.
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128 || exit 2
L=logs/libero_3pass
ST=${L}/feeder_status.txt
STOPF=${L}/FEEDER_STOP
et() { TZ=America/New_York date '+%F %T %Z'; }
say() { echo "$(et) $*" >> "${ST}"; }
# Fixed order (protocol section 6); the first two (b0/b1 seed 7 +Cam) were submitted by hand as 178833 and 178835.
QUEUE=("b0 7 spatial 1" "b1 7 spatial 1" "b0 8 plus 1" "b1 8 plus 1" "b0 8 spatial 1" "b1 8 spatial 1"
       "b0 9 plus 1" "b1 9 plus 1" "b0 9 spatial 1" "b1 9 spatial 1")
declare -A ACTIVE=([178833]="b0 7 plus 2" [178835]="b1 7 plus 1")
say "FEEDER_START pid=$$ active=${!ACTIVE[*]} queue=${#QUEUE[@]}"
expect() { case "$1" in plus) echo 376;; spatial) echo 500;; esac; }
while true; do
  if [ -e "${STOPF}" ]; then say "WATCH_EXIT stop file present; queue left: ${QUEUE[*]:-none}"; exit 0; fi
  for j in "${!ACTIVE[@]}"; do
    read -r arm seed suite att <<< "${ACTIVE[$j]}"
    wf="${L}/watch_${arm}_s${seed}_${suite}_a${att}_${j}.txt"
    line=$(grep 'WATCH_EXIT' "${wf}" 2>/dev/null | tail -n 1)
    [ -n "${line}" ] || continue
    unset "ACTIVE[$j]"
    n_exp=$(expect "${suite}")
    if [[ "${line}" == *"sacct=[COMPLETED|0:0|"* ]] && [[ "${line}" == *"PARITY_DONE"* ]] && [[ "${line}" =~ final_counts=\[[^]]*/${n_exp}[[:space:]] ]]; then
      say "DONE job=${j} ${arm} s${seed} ${suite} a${att}: $(printf '%s' "${line}" | grep -oE 'final_counts=\[[^]]*\]')"
    elif [[ "${line}" =~ sacct=\[(PREEMPTED|NODE_FAIL) ]] && [ "${att}" -lt 4 ]; then
      say "REQUEUE job=${j} ${arm} s${seed} ${suite} a${att} ended ${BASH_REMATCH[1]}; resubmitting as attempt $((att + 1))"
      QUEUE=("${arm} ${seed} ${suite} $((att + 1))" "${QUEUE[@]}")
    else
      say "FEEDER_STOP job=${j} ${arm} s${seed} ${suite} a${att} ended: ${line:0:400}"
      say "WATCH_EXIT no further submissions; queue left: ${QUEUE[*]:-none}; active: ${!ACTIVE[*]:-none}"
      exit 1
    fi
  done
  while [ "${#ACTIVE[@]}" -lt 2 ] && [ "${#QUEUE[@]}" -gt 0 ]; do
    read -r arm seed suite att <<< "${QUEUE[0]}"
    out=$(bash stage/libero_3pass/submit_pass.sh "${arm}" "${seed}" "${suite}" "${att}" submit 2>&1); rc=$?
    printf '%s\n' "${out}" > "${L}/feeder_submit_${arm}_s${seed}_${suite}_a${att}.log"
    job=$(printf '%s\n' "${out}" | sed -n 's/^PASS_SUBMITTED tag=[^ ]* job=\([0-9]*\).*/\1/p')
    if [ -n "${job}" ]; then
      ACTIVE[$job]="${arm} ${seed} ${suite} ${att}"; QUEUE=("${QUEUE[@]:1}")
      say "SUBMITTED job=${job} ${arm} s${seed} ${suite} a${att}"
    elif [ "${rc}" = 3 ]; then
      say "SLOT_FULL at submit time (another a15_lb3p_ job counted); retry at next check"; break
    else
      say "FEEDER_STOP submit of ${arm} s${seed} ${suite} a${att} failed rc=${rc}: $(printf '%s\n' "${out}" | grep -E 'FAIL|rc=' | tail -n 2 | tr '\n' ' ')"
      say "WATCH_EXIT no further submissions; queue left: ${QUEUE[*]}; active: ${!ACTIVE[*]:-none}"
      exit 1
    fi
  done
  if [ "${#ACTIVE[@]}" -eq 0 ] && [ "${#QUEUE[@]}" -eq 0 ]; then say "WATCH_EXIT all passes of the fixed order finished"; exit 0; fi
  say "CHECK active=${!ACTIVE[*]} queue_left=${#QUEUE[@]}"
  sleep 300
done
