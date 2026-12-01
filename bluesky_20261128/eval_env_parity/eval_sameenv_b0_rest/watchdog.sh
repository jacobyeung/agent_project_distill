#!/usr/bin/env bash
# Read-only watchdog for Orchard job 178011 (B0-direct, rest4 benchmarks, 7,416 questions).
# One short ssh call per 5-minute poll; never cancels, resubmits or deletes anything.
# Appends one line per poll to STATUS; writes a final WATCH_EXIT line and exits when the job leaves
# PENDING/RUNNING, when progress stalls for 20 min while RUNNING, or when ssh fails twice in a row.
J=178011
TOTAL=7416
STATUS=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/eval_sameenv_b0_rest_watch_status.txt
INTERVAL=${INTERVAL:-300}
STALL_SEC=1200
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/b0_rest4
LOGF=/tmp/a15_s3_eval7_${J}/logs/shard0.log

et() { TZ=America/New_York date '+%F %T %Z'; }
say() { echo "$*" >>"${STATUS}"; }

REMOTE="st=\$(squeue -j ${J} -h -o '%T|%M|%N' 2>/dev/null); echo \"SQ=\${st}\"; \
echo \"SA=\$(sacct -j ${J} -X -n -P -o State,ExitCode,Elapsed 2>/dev/null | head -n 1)\"; \
case \"\${st}\" in RUNNING*) echo \"DONE=\$(timeout 40 srun --jobid=${J} --overlap -n1 -c1 --mem=1G bash -c 'grep -c \"Setting .pad_token_id\" ${LOGF} 2>/dev/null || echo 0' 2>/dev/null | tail -n 1)\";; esac"

fails=0; last_done=-1; last_change=$(date +%s); prev_done=""; prev_t=""; first_done=""; first_t=""
say "$(et) WATCH_START job=${J} total=${TOTAL} interval=${INTERVAL}s pid=$$"
while true; do
  now=$(date +%s)
  out=$(timeout 90 ssh orchard "${REMOTE}" 2>/dev/null)
  if ! printf '%s\n' "${out}" | grep -q '^SA='; then
    fails=$((fails+1)); say "$(et) ssh_failed (${fails} in a row)"
    if [ "${fails}" -ge 2 ]; then say "$(et) WATCH_EXIT ssh failed twice in a row; job state unknown"; exit 3; fi
    sleep "${INTERVAL}"; continue
  fi
  fails=0
  sq=$(printf '%s\n' "${out}" | sed -n 's/^SQ=//p' | head -n 1)
  sa=$(printf '%s\n' "${out}" | sed -n 's/^SA=//p' | head -n 1)
  dn=$(printf '%s\n' "${out}" | sed -n 's/^DONE=//p' | head -n 1 | tr -dc '0-9')
  state=${sq%%|*}; [ -n "${state}" ] || state=${sa%%|*}
  case "${state}" in
    RUNNING)
      rate="n/a"
      if [ -n "${dn}" ]; then
        if [ "${dn}" -gt "${last_done}" ]; then last_change=${now}; fi
        if [ -n "${prev_done}" ] && [ "${dn}" -gt "${prev_done}" ]; then
          rate=$(awk -v d=$((dn-prev_done)) -v t=$((now-prev_t)) 'BEGIN{printf "%.2f s/q (last poll)", t/d}')
        fi
        if [ -z "${first_done}" ] && [ "${dn}" -gt 0 ]; then first_done=${dn}; first_t=${now}; fi
        if [ -n "${first_done}" ] && [ "${dn}" -gt "${first_done}" ]; then
          avg=$(awk -v d=$((dn-first_done)) -v t=$((now-first_t)) -v r=$((TOTAL-dn)) 'BEGIN{s=t/d; printf "%.2f s/q avg, ETA %.0f min", s, r*s/60}')
          rate="${rate}; ${avg}"
        fi
        prev_done=${dn}; prev_t=${now}; last_done=${dn}
      else
        dn="?"
      fi
      say "$(et) RUNNING elapsed=$(printf '%s' "${sq}" | cut -d'|' -f2) node=$(printf '%s' "${sq}" | cut -d'|' -f3) done=${dn}/${TOTAL} rate=${rate}"
      if [ $((now-last_change)) -ge "${STALL_SEC}" ]; then
        say "$(et) WATCH_EXIT no progress for $(( (now-last_change)/60 )) min while RUNNING (done=${last_done}/${TOTAL}); job left untouched"
        exit 2
      fi
      ;;
    PENDING|CONFIGURING|COMPLETING)
      last_change=${now}
      say "$(et) ${state} sacct=${sa}"
      ;;
    *)
      receipt=$(${G} storage ls "${OUT_URI}/merged_receipt.json" 2>/dev/null | head -n 1)
      say "$(et) ${state:-GONE} sacct=${sa} last_done=${last_done}/${TOTAL} merged_receipt=${receipt:-absent}"
      say "$(et) WATCH_EXIT job ended: ${sa:-unknown}"
      exit 0
      ;;
  esac
  sleep "${INTERVAL}"
done
