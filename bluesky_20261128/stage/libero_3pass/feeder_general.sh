#!/usr/bin/env bash
# Filler feeder for the kit-baseline passes (B0, B1) of the three-pass LIBERO protocol on Orchard `general`, rule E of
# briefs/brief_libero_ft_harden_and_matched_arms.md. Lane spatial_v2_v11/libero_ft_harden_and_matched_arms, 2026-12-01.
# usage: setsid nohup bash stage/libero_3pass/feeder_general.sh > logs/libero_3pass/feeder_general.nohup 2>&1 < /dev/null &
# - Submits nothing before START_ET (default 22:30 America/New_York today).
# - One LIBERO pass of ours on `general` at a time. Before each submission a one-ssh gate probe
#   (submit_pass_general.sh ... gate); the submission itself re-checks rule E in the same ssh session right before
#   sbatch: at most 2 of our jobs on general, none named a15_r0_*/a15_gv21_*/a15_nav5t_*/a15_navx_*/a15_e*, no a15_lb*.
# - Order = protocol section 6: (B0,7,+Cam), (B1,7,+Cam), (B0,7,Sp), (B1,7,Sp), then seeds 8 and 9 in the same order.
#   The first two passes have `preempt` copies from the previous feeder (178833 = b0 s7 plus a2, 178835 = b1 s7 plus a1).
#   Their general attempt numbers are 3 and 2; the submission cancels the preempt copy only if it is still PENDING, in
#   the same ssh session, right before sbatch. If the copy is RUNNING (or ended), nothing is submitted for that pass and
#   the feeder follows the copy through its existing watchdog file instead.
# - Outcome of a pass (its watchdog's WATCH_EXIT line): COMPLETED 0:0 + PARITY_DONE + full final count -> done;
#   PREEMPTED or NODE_FAIL -> resubmitted at the front with the next attempt number (at most 4); anything else -> stop.
# - Stop: create logs/libero_3pass/FEEDER_GENERAL_STOP (checked every cycle). Status logs/libero_3pass/feeder_general_status.txt,
#   last line WATCH_EXIT. Its own ssh goes only through submit_pass_general.sh (lane lock, >= 60 s apart). Never holds,
#   releases or deletes anything; cancels only the two named preempt copies, under the conditions above.
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128 || exit 2
L=logs/libero_3pass
ST=${L}/feeder_general_status.txt
STOPF=${L}/FEEDER_GENERAL_STOP
SUB=stage/libero_3pass/submit_pass_general.sh
START_ET="${START_ET:-22:30}"
START_EPOCH=$(TZ=America/New_York date -d "today ${START_ET}" +%s) || exit 2
et() { TZ=America/New_York date '+%F %T %Z'; }
say() { echo "$(et) $*" >> "${ST}"; }
# entries: "arm seed suite attempt [pred_job pred_name pred_attempt]"
QUEUE=("b0 7 plus 3 178833 a15_lb3p_b0s7p2 2" "b1 7 plus 2 178835 a15_lb3p_b1s7p1 1"
       "b0 7 spatial 1" "b1 7 spatial 1" "b0 8 plus 1" "b1 8 plus 1" "b0 8 spatial 1" "b1 8 spatial 1"
       "b0 9 plus 1" "b1 9 plus 1" "b0 9 spatial 1" "b1 9 spatial 1")
declare -A ACTIVE=()   # job -> "arm seed suite attempt partition"
expect() { case "$1" in plus) echo 376;; spatial) echo 500;; esac; }
gen_active() { local j; for j in "${!ACTIVE[@]}"; do [[ "${ACTIVE[$j]}" == *" general" ]] && return 0; done; return 1; }
say "FEEDER_GENERAL_START pid=$$ start_after=$(TZ=America/New_York date -d @"${START_EPOCH}" '+%F %T %Z') queue=${#QUEUE[@]}"
while true; do
  if [ -e "${STOPF}" ]; then say "WATCH_EXIT stop file present; queue left: ${QUEUE[*]:-none}; active: ${!ACTIVE[*]:-none}"; exit 0; fi
  for j in "${!ACTIVE[@]}"; do
    read -r arm seed suite att part <<< "${ACTIVE[$j]}"
    wf="${L}/watch_${arm}_s${seed}_${suite}_a${att}_${j}.txt"
    line=$(grep 'WATCH_EXIT' "${wf}" 2>/dev/null | tail -n 1)
    [ -n "${line}" ] || continue
    unset "ACTIVE[$j]"
    n_exp=$(expect "${suite}")
    if [[ "${line}" == *"sacct=[COMPLETED|0:0|"* ]] && [[ "${line}" == *"PARITY_DONE"* ]] && [[ "${line}" =~ final_counts=\[[^]]*/${n_exp}[[:space:]] ]]; then
      say "DONE job=${j} ${arm} s${seed} ${suite} a${att} (${part}): $(printf '%s' "${line}" | grep -oE 'final_counts=\[[^]]*\]')"
    elif [[ "${line}" =~ sacct=\[(PREEMPTED|NODE_FAIL) ]] && [ "${att}" -lt 4 ]; then
      say "REQUEUE job=${j} ${arm} s${seed} ${suite} a${att} (${part}) ended ${BASH_REMATCH[1]}; next on general as attempt $((att + 1))"
      case "${arm}:${seed}:${suite}" in   # these two passes always name their (by then cancelled or ended) preempt copy
        b0:7:plus) QUEUE=("${arm} ${seed} ${suite} $((att + 1)) 178833 a15_lb3p_b0s7p2 2" "${QUEUE[@]}");;
        b1:7:plus) QUEUE=("${arm} ${seed} ${suite} $((att + 1)) 178835 a15_lb3p_b1s7p1 1" "${QUEUE[@]}");;
        *) QUEUE=("${arm} ${seed} ${suite} $((att + 1))" "${QUEUE[@]}");;
      esac
    else
      say "FEEDER_STOP job=${j} ${arm} s${seed} ${suite} a${att} (${part}) ended: ${line:0:400}"
      say "WATCH_EXIT no further submissions; queue left: ${QUEUE[*]:-none}; active: ${!ACTIVE[*]:-none}"
      exit 1
    fi
  done
  now=$(date +%s)
  if [ "${now}" -lt "${START_EPOCH}" ]; then
    say "WAIT start at ${START_ET} ET; active=${!ACTIVE[*]:-none} queue_left=${#QUEUE[@]}"; sleep 300; continue
  fi
  if ! gen_active && [ "${#QUEUE[@]}" -gt 0 ]; then
    read -r arm seed suite att pj pn pa <<< "${QUEUE[0]}"
    g=$(bash "${SUB}" "${arm}" "${seed}" "${suite}" "${att}" gate 2>&1); grc=$?
    gl=$(printf '%s\n' "${g}" | grep -E '^GATE_|^GENERAL_STATE' | tr '\n' ' ' | cut -c1-400)
    if [ "${grc}" = 3 ]; then
      say "GATE_CLOSED for ${arm} s${seed} ${suite} a${att}: ${gl}"
    elif [ "${grc}" = 0 ]; then
      out=$(bash "${SUB}" "${arm}" "${seed}" "${suite}" "${att}" submit ${pj:+${pj} ${pn}} 2>&1); rc=$?
      printf '%s\n' "${out}" > "${L}/feeder_general_submit_${arm}_s${seed}_${suite}_a${att}.log"
      job=$(printf '%s\n' "${out}" | sed -n 's/^PASS_SUBMITTED tag=[^ ]* job=\([0-9]*\).*/\1/p')
      pl=$(printf '%s\n' "${out}" | grep -E '^PRED_' | tr '\n' ' ' | cut -c1-300)
      if [ -n "${job}" ]; then
        ACTIVE[$job]="${arm} ${seed} ${suite} ${att} general"; QUEUE=("${QUEUE[@]:1}")
        say "SUBMITTED job=${job} ${arm} s${seed} ${suite} a${att} on general ${pl}"
      elif [ "${rc}" = 3 ]; then
        say "GATE_CLOSED at submit time for ${arm} s${seed} ${suite} a${att}; retry next cycle"
      elif [ "${rc}" = 4 ] && [ -n "${pj}" ]; then
        # The preempt copy started or ended: follow it through its existing watchdog file
        # (watch_<arm>_s<seed>_<suite>_a<pa>_<pj>.txt); its WATCH_EXIT decides done / requeue / stop like any pass.
        QUEUE=("${QUEUE[@]:1}")
        ACTIVE[$pj]="${arm} ${seed} ${suite} ${pa} preempt"
        say "ON_PREEMPT ${arm} s${seed} ${suite}: copy ${pj} a${pa} is not pending there; nothing submitted; following its watchdog; ${pl}"
      else
        say "FEEDER_STOP submit of ${arm} s${seed} ${suite} a${att} failed rc=${rc}: $(printf '%s\n' "${out}" | grep -E 'FAIL|rc=|PRED_' | tail -n 3 | tr '\n' ' ')"
        say "WATCH_EXIT no further submissions; queue left: ${QUEUE[*]}; active: ${!ACTIVE[*]:-none}"; exit 1
      fi
    else
      say "FEEDER_STOP gate probe failed rc=${grc}: $(printf '%s\n' "${g}" | tail -n 2 | tr '\n' ' ')"
      say "WATCH_EXIT no further submissions; queue left: ${QUEUE[*]}; active: ${!ACTIVE[*]:-none}"; exit 1
    fi
  fi
  if [ "${#ACTIVE[@]}" -eq 0 ] && [ "${#QUEUE[@]}" -eq 0 ]; then say "WATCH_EXIT all passes of the fixed order finished"; exit 0; fi
  say "CHECK active=$(for j in "${!ACTIVE[@]}"; do printf '%s:%s ' "${j}" "${ACTIVE[$j]// /_}"; done) queue_left=${#QUEUE[@]}"
  sleep 300
done
