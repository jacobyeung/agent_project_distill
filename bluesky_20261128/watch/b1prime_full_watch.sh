#!/usr/bin/env bash
# Watchdog for the B1' full 4-GPU run (run on Trinity; reads only; never holds, releases, cancels or changes the job).
# usage: setsid nohup watch/b1prime_full_watch.sh <jobid> > logs/b1prime/full_watch.nohup 2>&1 < /dev/null &
# Cadence: one line every 5 min while held or pending; every 1 min for the first 30 min of RUNNING; then every 5 min.
# Each check: one plain `ssh orchard` (BatchMode, ConnectTimeout 45, under timeout 90) for squeue/sacct/sstat, and,
# once the job has started, one copy of the live log from GCS through gcloud_orchard.sh.
# Alarms (an ALARM= field on the line; nothing else happens): trainable count != 8953803264, rows != 7289 or rows hash
# mismatch, world != 4, a non-finite loss, an error signature, or no live-log growth for 15 min while RUNNING.
# An ssh failure alone raises nothing. Ends with WATCH_EXIT and the sacct state.
set -uo pipefail
JID="${1:?jobid}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
ST="${WS}/logs/b1prime/full_watch_status.txt"
LOGURI="gs://cmu-gpucloud-jjyeung/orchard_live_logs/b1prime_v1/full_lr2e-6/job_${JID}.log"
SNAP="${WS}/logs/b1prime/live_${JID}.log"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
WANT_TRAIN=8953803264; WANT_ROWS=7289; WANT_SHA=42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792
run_start=""; last_size=-1; last_grow_t=$(date +%s)
note() { echo "$(TZ=America/New_York date '+%F %T %Z') $*" >> "${ST}"; }
note "WATCH_START job=${JID} live=${LOGURI} pid=$$ (reads only; never acts on the job)"
while true; do
  now=$(date +%s)
  q=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard \
      "squeue -j ${JID} -h -o '%T|%r|%N|%M' 2>/dev/null; echo '#SA'; sacct -j ${JID} -X -n -P -o State,ExitCode,Elapsed 2>/dev/null | head -1; echo '#SS'; sstat -j ${JID}.batch -n -P -o MaxRSS 2>/dev/null | head -1" 2>/dev/null)
  sshrc=$?
  sq=$(printf '%s\n' "${q}" | sed -n '1{/^#SA$/d;p}')
  sa=$(printf '%s\n' "${q}" | sed -n '/^#SA$/{n;p}' | sed '/^#SS$/d')
  ss=$(printf '%s\n' "${q}" | sed -n '/^#SS$/{n;p}')
  state="${sq%%|*}"; [ -z "${state}" ] && state="$(printf '%s' "${sa}" | cut -d'|' -f1)"
  IFS='|' read -r _ reason node elapsed <<< "${sq}"
  facts=""; prog=""; alarm=""
  if [ -n "${run_start}" ] || [ "${state}" = "RUNNING" ] || [ "${state}" = "COMPLETING" ]; then
    timeout 120 "${G}" storage cp "${LOGURI}" "${SNAP}" >/dev/null 2>&1
  fi
  if [ -s "${SNAP}" ]; then
    size=$(stat -c %s "${SNAP}")
    [ "${size}" != "${last_size}" ] && { last_size="${size}"; last_grow_t=${now}; }
    rf=$(grep -a -m1 -o 'B1PRIME_ROWS_FILE rows=[0-9]* sha256=[0-9a-f]*' "${SNAP}")
    tr_line=$(grep -a -m1 -o 'B1PRIME_MODEL trainable=[0-9]*' "${SNAP}")
    pl=$(grep -a -m1 -o 'B1PRIME_PLAN mode=[a-z]* phases=[^ ]* steps=[0-9]* qa_samples=[0-9]* passes_per_rank=[0-9]* world=[0-9]*' "${SNAP}")
    p1=$(grep -a -m1 -o 'B1PRIME_PHASE1_SAVED .\{0,160\}' "${SNAP}" | grep -o -E '"bytes": [0-9]+|"sha256": "[0-9a-f]{12}' | tr '\n' ' ')
    done_l=$(grep -a -m1 -o -E 'B1PRIME_(DONE|RELOAD|EXPORT_TAR) .{0,120}' "${SNAP}" | tail -1)
    rows=$(printf '%s' "${rf}" | sed -n 's/.*rows=\([0-9]*\).*/\1/p'); rsha=$(printf '%s' "${rf}" | sed -n 's/.*sha256=\([0-9a-f]*\).*/\1/p')
    ntr=$(printf '%s' "${tr_line}" | sed -n 's/.*trainable=\([0-9]*\).*/\1/p')
    world=$(printf '%s' "${pl}" | sed -n 's/.*world=\([0-9]*\).*/\1/p'); ppr=$(printf '%s' "${pl}" | sed -n 's/.*passes_per_rank=\([0-9]*\).*/\1/p')
    facts="rows=${rows:-?}"; [ -n "${rsha}" ] && facts+=" rows_sha=${rsha:0:8}"
    facts+=" trainable=${ntr:-?} world=${world:-?} passes_per_rank=${ppr:-?}"
    [ -n "${p1}" ] && facts+=" PHASE1_SAVED[${p1% }]"
    [ -n "${done_l}" ] && facts+=" end=[${done_l}]"
    [ -n "${rows}" ] && { [ "${rows}" = "${WANT_ROWS}" ] && [ "${rsha}" = "${WANT_SHA}" ] || alarm+="rows_wrong(${rows},${rsha:0:8}) "; }
    [ -n "${ntr}" ] && [ "${ntr}" != "${WANT_TRAIN}" ] && alarm+="trainable_wrong(${ntr}) "
    [ -n "${world}" ] && [ "${world}" != "4" ] && alarm+="world_not_4(${world}) "
    # step lines: [B1P] phase=P step=S/N n_qa=Q loss=L lr=.. gn=.. t=Ts peak=XGiB ; passes per rank = ceil(Q/world)
    st=$(grep -a -o '\[B1P\] phase=[0-9]* step=[0-9]*/[0-9]* n_qa=[0-9]* loss=[^ ]* lr=[^ ]* gn=[^ ]* t=[0-9.]*s peak=[0-9.]*GiB' "${SNAP}")
    if [ -n "${st}" ]; then
      prog=$(printf '%s\n' "${st}" | awk -v w="${world:-4}" '
        { for (i = 1; i <= NF; i++) { split($i, kv, "="); v[kv[1]] = kv[2] }
          split(v["step"], sn, "/"); q = v["n_qa"] + 0; np = int((q + w - 1) / w); t = v["t"]; sub(/s$/, "", t)
          if (np > 0) { sp[++n] = t / np }
          ph = v["phase"]; s = sn[1]; N = sn[2]; loss = v["loss"]; gn = v["gn"]; pk = v["peak"]; tt = t; nq = q }
        END { m = 0; k = 0; for (i = (n > 10 ? n - 9 : 1); i <= n; i++) { m += sp[i]; k++ }
              g = (ph == 2 ? 1000 + s : s); if (ph == 0) g = s
              printf "phase=%s step=%s/%s overall=%d/2000 n_qa=%s step_t=%ss s_per_pass(last%d)=%.2f loss=%s gn=%s peak=%s",
                     ph, s, N, g, nq, tt, k, (k ? m / k : 0), loss, gn, pk }')
      bad=$(printf '%s\n' "${st}" | grep -c -i -E 'loss=(-?nan|-?inf|None)')
      [ "${bad}" != "0" ] && alarm+="loss_not_finite_x${bad} "
    fi
    err=$(grep -a -c -E 'Traceback|B1PRIME_[A-Z_]*FAIL|ok=False|non-finite|NCCL (WARN|error)|CUDA out of memory|OutOfMemoryError|RuntimeError' "${SNAP}" 2>/dev/null | head -1)
    [ "${err:-0}" != "0" ] && alarm+="error_signature_x${err} "
  fi
  if [ "${state}" = "RUNNING" ]; then
    [ -z "${run_start}" ] && { run_start=${now}; last_grow_t=${now}; }
    [ $((now - last_grow_t)) -gt 900 ] && alarm+="log_not_advancing_15min "
  fi
  note "job=${state:-?} reason=${reason:-} node=${node:-} elapsed=${elapsed:-} ssh_rc=${sshrc} rss_batch=${ss:-n/a} | ${facts:-no_live_log_yet} | ${prog:-no_step_yet} ${alarm:+ALARM=${alarm}}"
  case "${state}" in
    COMPLETED|FAILED|CANCELLED*|TIMEOUT|OUT_OF_MEMORY|NODE_FAIL|PREEMPTED|BOOT_FAIL|DEADLINE)
      sleep 90; timeout 120 "${G}" storage cp "${LOGURI}" "${SNAP}" >/dev/null 2>&1
      sa2=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard "sacct -j ${JID} -n -P -o JobID,State,ExitCode,Elapsed,MaxRSS 2>/dev/null" 2>/dev/null | tr '\n' ';')
      tail1=$(grep -a -o -E 'B1PRIME_(DONE|TRAIN_END|JOB_FAIL) .{0,160}' "${SNAP}" 2>/dev/null | tail -2 | tr '\n' ';')
      note "WATCH_EXIT state=${state} sacct=[${sa2:-${sa}}] last=[${tail1}]"; exit 0;;
  esac
  if [ "${state}" = "RUNNING" ] && [ $((now - run_start)) -lt 1800 ]; then interval=60; else interval=300; fi
  sleep "${interval}"
done
