#!/bin/bash
# watch_job.sh JOBID TAG STATUS_FILE : one plain `ssh orchard` sacct poll per minute (never more than one session from
# this watcher) plus the job's GCS live log. Appends one line per poll. Never cancels anything. Exits on a terminal state.
JID=$1 TAG=$2 ST=$3
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
LIVE=gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/debug_env_shift/live/${TAG}_${JID}.log
LL=$(dirname "$ST")/live_${TAG}_${JID}.log
n=0
while true; do
  s=$(timeout 50 ssh -o BatchMode=yes orchard "sacct -j $JID -X -n -P -o State,Elapsed,NodeList,ExitCode 2>/dev/null | head -1" 2>/dev/null | grep -v -E 'NumPy|tcp_upload|increase the performance|^WARNING|^$' | tail -1)
  timeout 50 $G storage cat "$LIVE" > "$LL.tmp" 2>/dev/null && mv "$LL.tmp" "$LL"
  lines=$(wc -l < "$LL" 2>/dev/null || echo 0)
  echo "$(TZ=America/New_York date +%H:%M:%S) job=$JID sacct=[$s] live_lines=$lines last=[$(tail -1 "$LL" 2>/dev/null | cut -c1-220)]" >> "$ST"
  case "$s" in COMPLETED*|FAILED*|CANCELLED*|TIMEOUT*|PREEMPTED*|OUT_OF_MEMORY*|NODE_FAIL*|BOOT_FAIL*|DEADLINE*)
    n=$((n + 1)); [ $n -ge 2 ] && { timeout 50 $G storage cat "$LIVE.wrap" > "$(dirname "$ST")/live_${TAG}_${JID}.wrap.log" 2>/dev/null; echo "WATCH_EXIT $s" >> "$ST"; exit 0; } ;;
  esac
  sleep 60
done
