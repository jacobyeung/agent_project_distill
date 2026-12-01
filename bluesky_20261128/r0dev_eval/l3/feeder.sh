#!/usr/bin/env bash
# L3 r0dev_refs feeder: feeds six 1-GPU `general` arms into Orchard one slot at a time.
# Start (detached):  setsid nohup bash stage/r0dev_eval/l3/feeder.sh >> logs/r0dev_refs_feeder.nohup 2>&1 < /dev/null &
# Record file (authoritative, read on every poll, so a restart never resubmits): logs/r0dev_refs_submit.txt
#   "<time> ATTEMPT arm=<arm> ..."        written BEFORE an arm's submit; an arm with ATTEMPT is never submitted again
#   "<time> SUBMITTED arm=<arm> job=<id>" job id from sbatch output or from a job-name lookup
#   "<time> RELEASE_DONE ..."             the two authorised releases were sent
#   "<time> JOB_ALERTED job=<id>"         a non-COMPLETED end state was alerted once
# Status file: logs/r0dev_refs_feeder_status.txt (one line per poll, FEEDER_ALERT lines, final FEEDER_DONE).
# It never cancels or holds anything, never deletes files, and submits each arm at most once.
set -u
W=/scratch/jjyeung/orch_home_distill/bluesky_20261128
L3="${W}/stage/r0dev_eval/l3"
REC="${W}/logs/r0dev_refs_submit.txt"
ST="${W}/logs/r0dev_refs_feeder_status.txt"
LOCK="${W}/logs/r0dev_refs_feeder.lock"
MAXSUB=5
# arm:job-name, in submission order
ARMS=(v11_9d0dbf45:a15_r0_v11 b0_prefill32:a15_r0_b0 s2parent_5529a5a3:a15_r0_s2p b1_free256:a15_r0_b1f b1_prefill32:a15_r0_b1p f1_b1_prefill_slice:a15_f1_b1p)
LAST_ARM=f1_b1_prefill_slice
HELD=(178265 178266)
TERMINAL_RE='^(COMPLETED|FAILED|CANCELLED|TIMEOUT|OUT_OF_MEMORY|NODE_FAIL|PREEMPTED|BOOT_FAIL|DEADLINE|REVOKED)$'

exec 9>>"${LOCK}"
flock -n 9 || { echo "$(date) another feeder holds ${LOCK}; exiting"; exit 1; }

now() { TZ=America/New_York date '+%F %T %Z'; }
st() { echo "$(now) $*" >> "${ST}"; }
rec() { echo "$(now) $*" >> "${REC}"; }
touch "${REC}" "${ST}"
noise() { grep -v -E '^(WARNING:|$)' | grep -v -i -E 'numpy|tunnel|cloud\.google\.com/iap'; }

attempted() { grep -q " ATTEMPT arm=$1 " "${REC}" 2>/dev/null || grep -q " ATTEMPT arm=$1\$" "${REC}" 2>/dev/null; }
jobid_of() { grep -oE " SUBMITTED arm=$1 job=[0-9]+" "${REC}" 2>/dev/null | tail -1 | sed 's/.*job=//'; }

st "FEEDER_START pid=$$ arms=${#ARMS[@]} record=${REC}"
fails=0; ssh_alerted=0
while true; do
  POLL=$(timeout 90 ssh orchard 'bash -s' 2>&1 <<'REMOTE' | noise
echo POLL_BEGIN
squeue -u jjyeung -p general -h -o "SQ|%i|%j|%T|%M|%R"; echo "SQ_RC=$?"
sacct -u jjyeung -X -n -P -S 2026-12-01T00:00:00 -o JobID,JobName,State,Elapsed,ExitCode,Partition | sed 's/^/SA|/'
echo POLL_END
REMOTE
)
  if ! grep -q '^SQ_RC=0$' <<<"${POLL}" || ! grep -q '^POLL_END$' <<<"${POLL}"; then
    fails=$((fails + 1))
    st "POLL ssh_fail consecutive=${fails} out=[$(tr '\n' ' ' <<<"${POLL}" | cut -c1-200)]"
    if [ "${fails}" -ge 10 ]; then
      [ "${ssh_alerted}" -eq 1 ] || { st "FEEDER_ALERT ssh consecutive_failures=${fails}; polling every 5 min"; ssh_alerted=1; }
      sleep 300
    else
      sleep 60
    fi
    continue
  fi
  fails=0; ssh_alerted=0
  SQ=$(grep '^SQ|' <<<"${POLL}" || true)
  SA=$(grep '^SA|' <<<"${POLL}" || true)
  NGEN=$(grep -c '^SQ|' <<<"${POLL}" || true)
  GENLIST=$(awk -F'|' '/^SQ\|/{printf "%s:%s:%s ", $2, $3, $4}' <<<"${POLL}")

  # Resolve attempted arms without a job id by job-name lookup (never resubmit).
  for e in "${ARMS[@]}"; do
    a=${e%%:*}; n=${e##*:}
    if attempted "$a" && [ -z "$(jobid_of "$a")" ]; then
      j=$( { awk -F'|' -v n="$n" '$3==n{print $2}' <<<"${SQ}"; awk -F'|' -v n="$n" '$3==n{print $2}' <<<"${SA}"; } | sort -un | tail -1)
      if [ -n "$j" ]; then rec "SUBMITTED arm=$a job=$j by=name_lookup"; st "RESOLVED arm=$a job=$j by=name_lookup"; fi
    fi
  done

  # State of each of my jobs.
  declare -A STATE=()
  ARMLINE=""; all_resolved=1; all_terminal=1
  for e in "${ARMS[@]}"; do
    a=${e%%:*}; j=$(jobid_of "$a"); s="-"
    if [ -n "$j" ]; then
      s=$(awk -F'|' -v j="$j" '$2==j{print $4}' <<<"${SQ}" | head -1)
      if [ -z "$s" ]; then
        s=$(awk -F'|' -v j="$j" '$2==j{print $4}' <<<"${SA}" | head -1 | awk '{print $1}')
        [ -n "$s" ] || s="UNKNOWN"
        [[ "$s" =~ ${TERMINAL_RE} ]] || s="LEFT_QUEUE_${s}"
      fi
      STATE[$a]="$s"
      [[ "$s" =~ ${TERMINAL_RE} ]] || all_terminal=0
      if [[ "$s" =~ ${TERMINAL_RE} ]] && [ "$s" != "COMPLETED" ] && ! grep -q " JOB_ALERTED job=$j\$" "${REC}"; then
        st "FEEDER_ALERT arm=$a job=$j state=$s (no resubmission; remaining arms keep feeding)"
        rec "JOB_ALERTED job=$j"
      fi
    elif attempted "$a"; then
      s="ATTEMPTED_NO_JOB"; STATE[$a]="$s"
    else
      all_resolved=0; all_terminal=0
    fi
    ARMLINE+="$a:${j:-none}:$s "
  done
  st "POLL ok general_n=${NGEN} general=[${GENLIST% }] arms=[${ARMLINE% }]"

  # Feed the next arm if a submit slot is free.
  if [ "${NGEN}" -lt "${MAXSUB}" ]; then
    for e in "${ARMS[@]}"; do
      a=${e%%:*}
      attempted "$a" && continue
      rec "ATTEMPT arm=$a script=stage/r0dev_eval/l3/${a}_submit.sh by=feeder pid=$$ general_n=${NGEN}"
      OUTF="${W}/logs/r0dev_refs_submit_${a}.out"
      timeout 120 ssh orchard 'bash -s' < "${L3}/${a}_submit.sh" > "${OUTF}" 2>&1; rc=$?
      j=$(awk '/^== submit$/{f=1;next} /^== squeue$/{f=0} f && /^[0-9]+(;.*)?$/{sub(/;.*/,""); print; exit}' "${OUTF}")
      if [ -n "$j" ]; then
        rec "SUBMITTED arm=$a job=$j by=feeder"; st "SUBMITTED arm=$a job=$j rc=${rc}"
      else
        st "FEEDER_ALERT arm=$a submission unconfirmed rc=${rc} out=${OUTF} (never resubmitted; job-name lookup continues)"
      fi
      break   # one submission per poll; the next poll recounts the queue
    done
  fi

  # Authorised releases: once all six are submitted and the sixth is RUNNING or finished.
  if ! grep -q " RELEASE_DONE" "${REC}"; then
    lj=$(jobid_of "${LAST_ARM}"); ls_=${STATE[${LAST_ARM}]:-}
    if [ "${all_resolved}" -eq 1 ] && [ -n "$lj" ] && { [ "$ls_" = "RUNNING" ] || [ "$ls_" = "COMPLETING" ] || [[ "$ls_" =~ ${TERMINAL_RE} ]] || [[ "$ls_" == LEFT_QUEUE_* ]]; }; then
      REL=$(timeout 90 ssh orchard 'bash -s' 2>&1 <<REMOTE | noise
scontrol release ${HELD[0]}; echo "REL_${HELD[0]}_RC=\$?"
scontrol release ${HELD[1]}; echo "REL_${HELD[1]}_RC=\$?"
echo REL_END
REMOTE
)
      if grep -q '^REL_END$' <<<"${REL}"; then
        rec "RELEASE_DONE ${HELD[*]} out=[$(tr '\n' ' ' <<<"${REL}")]"
        st "RELEASED ${HELD[*]} (sixth arm job ${lj} state ${ls_}) out=[$(tr '\n' ' ' <<<"${REL}")]"
      else
        st "RELEASE ssh_fail; retry next poll out=[$(tr '\n' ' ' <<<"${REL}" | cut -c1-200)]"
      fi
    elif [ "${STATE[${LAST_ARM}]:-}" = "ATTEMPTED_NO_JOB" ] && ! grep -q "FEEDER_ALERT no_release" "${ST}"; then
      st "FEEDER_ALERT no_release: sixth arm has no job; 178265/178266 stay held for the orchestrator"
    fi
  fi

  # Done: every arm resolved, every job terminal, releases sent (or impossible).
  if [ "${all_resolved}" -eq 1 ] && [ "${all_terminal}" -eq 1 ]; then
    if grep -q " RELEASE_DONE" "${REC}" || [ "${STATE[${LAST_ARM}]:-}" = "ATTEMPTED_NO_JOB" ]; then
      for e in "${ARMS[@]}"; do
        a=${e%%:*}; j=$(jobid_of "$a")
        if [ -n "$j" ]; then st "SACCT arm=$a $(awk -F'|' -v j="$j" '$2==j{print}' <<<"${SA}" | head -1)"; else st "SACCT arm=$a no_job"; fi
      done
      st "FEEDER_DONE"
      exit 0
    fi
  fi
  unset STATE
  sleep 60
done
