#!/usr/bin/env bash
# chain_release.sh <order_file> <status_file>
# Orchestrator's chain for the 4-GPU block: the order file lists Slurm job ids, one per line, in the order they must run
# (lines may be appended while this runs; text after the id on a line is a comment). The first job is released by hand.
# For each consecutive pair (cur, nxt): once cur is RUNNING, or has left the queue in a terminal state, release nxt.
# Releasing nxt only after cur has started keeps the order (pending jobs do not start in submission order) and leaves
# nxt pending so it takes the block the moment cur ends. One poll a minute; never cancels or holds anything.
set -u
ORDER="${1:?order file}"; ST="${2:?status file}"
log(){ echo "$(TZ=America/New_York date '+%F %T') EST $*" >> "${ST}"; }
sq(){ timeout 80 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard "$1" 2>/dev/null; }
ids(){ awk 'NF && $1 ~ /^[0-9]+$/ {print $1}' "${ORDER}"; }
echo $$ > "${ST%.txt}.pid"
log "CHAIN_START pid $$ order: $(ids | tr '\n' ' ')"
i=1; idle=0
while :; do
  n=$(ids | wc -l)
  if [ "${i}" -ge "${n}" ]; then
    # nothing after position i yet: wait for an appended line; stop after 36 h of nothing to do
    idle=$((idle+1)); [ "${idle}" -gt 2160 ] && { log "CHAIN_EXIT idle 36 h at position ${i} of ${n}"; exit 0; }
    sleep 60; continue
  fi
  idle=0
  cur=$(ids | sed -n "${i}p"); nxt=$(ids | sed -n "$((i+1))p")
  st=$(sq "squeue -h -j ${cur} -o %T" | head -1 | tr -d ' ')
  go=""
  if [ "${st}" = RUNNING ]; then go="after ${cur} RUNNING"
  elif [ -z "${st}" ]; then
    fin=$(sq "sacct -n -X -j ${cur} -o State" | head -1 | awk '{print $1}')
    case "${fin}" in COMPLETED|FAILED|TIMEOUT|CANCELLED*|NODE_FAIL|OUT_OF_MEMORY|PREEMPTED) go="after ${cur} ended ${fin}";; esac
  fi
  if [ -n "${go}" ]; then
    out=$(sq "scontrol release ${nxt} && echo RELEASE_OK")
    if echo "${out}" | grep -q RELEASE_OK; then log "CHAIN_RELEASED ${nxt} (${go})"; i=$((i+1))
    else
      # a job that was cancelled or has otherwise left the queue cannot be released: skip it instead of stalling the chain
      nfin=$(sq "sacct -n -X -j ${nxt} -o State" | head -1 | awk '{print $1}')
      case "${nfin}" in
        COMPLETED|FAILED|TIMEOUT|CANCELLED*|NODE_FAIL|OUT_OF_MEMORY|PREEMPTED) log "CHAIN_SKIPPED ${nxt} (already ${nfin}; ${go})"; i=$((i+1));;
        RUNNING) log "CHAIN_NOTE ${nxt} is already RUNNING (${go})"; i=$((i+1));;
        *) log "CHAIN_RELEASE_FAILED ${nxt} (${go}; sacct state '${nfin}'); retry in 60 s";;
      esac
    fi
  fi
  sleep 60
done
