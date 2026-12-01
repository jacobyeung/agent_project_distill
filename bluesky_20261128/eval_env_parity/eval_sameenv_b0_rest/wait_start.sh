#!/usr/bin/env bash
# Poll job state once per minute until it leaves PENDING; stop after two consecutive ssh failures.
J=178011; LOG=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/eval_sameenv_b0_rest/wait_start.log; fails=0
while true; do
  o=$(timeout 45 ssh orchard "squeue -j $J -h -o '%T|%M|%R|%N'; sacct -j $J -X -n -P -o State,ExitCode" 2>/dev/null | grep -v -E "^$|NumPy|increase the performance|cloud.google.com/iap|WARNING" | tr '\n' ' ')
  rc=$?
  if [ -z "$o" ]; then fails=$((fails+1)); echo "$(TZ=America/New_York date '+%F %T %Z') SSH_FAIL $fails" >>$LOG; [ $fails -ge 2 ] && { echo "SSH_FAIL_TWICE"; exit 3; }; sleep 60; continue; fi
  fails=0; echo "$(TZ=America/New_York date '+%F %T %Z') $o" >>$LOG
  case "$o" in PENDING*) sleep 60;; *) echo "STATE_CHANGE $o"; exit 0;; esac
done
