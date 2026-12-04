#!/usr/bin/env bash
# rearm_watchers.sh (distill_orch, 2026-12-03): Orchard's login node times out for minutes at a time, and three
# detached watchers of this campaign exit after two or three failed polls. Every 5 minutes this helper checks the
# login; when it answers, it restarts whichever of the three is not running. It starts nothing else, touches no job,
# and never exits on a failed poll. Status lines go to logs/orch_chain/rearm.txt (and to /tmp if scratch is full).
# usage: setsid nohup bash stage/orch_chain/rearm_watchers.sh >/dev/null 2>&1 </dev/null &
set -u
W=/scratch/jjyeung/orch_home_distill/bluesky_20261128
ST="${W}/logs/orch_chain/rearm.txt"
ALT=/tmp/distill_rearm_${USER}.txt
log(){ local l; l="$(TZ=America/New_York date '+%F %T') EST $*"; echo "${l}" >> "${ST}" 2>/dev/null || echo "${l}" >> "${ALT}"; }
ok(){ timeout 70 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'echo SSH_OK' 2>/dev/null | grep -q SSH_OK; }
running(){ pgrep -u "${USER}" -f "$1" >/dev/null 2>&1; }
libero_alive(){ timeout 70 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'squeue -h -j 180024 -o %T' 2>/dev/null | grep -q -E 'PENDING|RUNNING'; }
log "REARM_START pid $$ (checks every 300 s; restarts dd98_lane.py watch, watch_ft8k.sh 180024 and the navigation feeder when the login answers and one of them is not running)"
t0=$(date +%s)
while :; do
  [ $(( $(date +%s) - t0 )) -gt 172800 ] && { log "REARM_EXIT after 48 h"; exit 0; }
  if ok; then
    cd "${W}" || exit 1
    if ! running 'dd98_lane.py watch'; then
      setsid nohup python3 -B stage/dd98_read/dd98_lane.py watch >> logs/dd98_read/watch.log 2>&1 </dev/null &
      log "REARMED dd98_lane.py watch"
    fi
    if ! running 'watch_ft8k.sh 180024' && libero_alive; then
      setsid nohup bash stage/libero_3pass/watch_ft8k.sh 180024 s4_lb_lb_shell_b0_s2step0_75a3ed66_d5_s0_s17_k8 > logs/libero_3pass/watch_ft8k_180024.nohup 2>&1 </dev/null &
      log "REARMED watch_ft8k.sh 180024"
    fi
    if ! running 'nav_noise_launch/feeder.sh'; then
      setsid nohup bash stage/nav_noise_launch/feeder.sh >> logs/nav_noise_launch/feeder.out 2>&1 </dev/null &
      log "REARMED navigation feeder"
    fi
  fi
  sleep 300
done
