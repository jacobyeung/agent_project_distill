#!/usr/bin/env bash
# Read-only watchdog for lane spatial_v2_v11/nav_explore_followup (copy of watchdog.sh; jobs file and status file are arguments; DART dirs).
# lane's files and ssh options). Job list: logs/nav_explore/jobs.txt, one "JOBID RUN_ID" per line (re-read every cycle;
# append to add a job). ONE `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard` per 60 s cycle covers every
# listed job (squeue + sacct, plus one short `srun --overlap` probe per RUNNING job reading only node-local /tmp files).
# Never cancels, holds, releases, resubmits or deletes anything. Exits (WATCH_EXIT) when every listed job has left the
# queue, or after 2 ssh failures in a row.
D=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore
JOBS=${1:?jobs file}
STATUS=${2:?status file}
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
INTERVAL=60
STALL_SEC=300
et() { TZ=America/New_York date '+%F %T %Z'; }
say() { echo "$*" >>"${STATUS}"; }

probe_b64() {  # $1 job id, $2 run id
  local J="$1" R="$2" P
  read -r -d '' P <<PROBE_EOF || true
O=/tmp/a15_nav_evalhab_${J}/out/${R}
cnt() { [ -f "\$1" ] && grep -c . "\$1" || echo 0; }
echo "READY=\$( [ -f \${O}/w0.ready ] && echo 1 || echo 0 )"
echo "EPS=\$(cnt \${O}/w0_episodes.jsonl)"
echo "TP=\$(cnt \${O}/debug_trainpath.jsonl)"
F=\${O}/debug_replay_frames.jsonl
if [ -f \${F} ]; then echo "FR=\$(grep -c . \${F})"; else echo "FR=none"; fi
echo "W0LAST=\$(grep -v '^\s*\$' \${O}/logs/w0.out 2>/dev/null | tail -n 1 | cut -c1-170)"
echo "W0ERR=\$(grep -E 'Error|Traceback|FATAL|Killed' \${O}/logs/w0.err 2>/dev/null | tail -n 1 | cut -c1-200)"
PID=\$(pgrep -o -f "orch_wrap_${J}.sh|orchard_eval_nav_launch.sh" || true)
if [ -n "\${PID}" ]; then
  echo "LAST=\$(grep -E '^\[' /proc/\${PID}/fd/1 2>/dev/null | tail -n 1 | cut -c1-150)"
  echo "FATAL=\$(grep -m1 -E '^FATAL' /proc/\${PID}/fd/2 2>/dev/null | cut -c1-200)"
fi
nvidia-smi --query-gpu=memory.used,utilization.gpu --format=csv,noheader 2>/dev/null | head -n 1 | sed 's/^/GPU=/'
PROBE_EOF
  printf '%s\n' "${P}" | base64 -w0
}

dst_of() {  # run id -> GCS_DST used by this lane's make_job.sh
  case "$1" in
    diag_N0_v4_step1250_trainpipe_caldev_trace_*) echo "gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/diag_N0_v4_final_caldev_trace/$1";;
    dart_*) echo "gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/dart_collect/$1";;
    *) echo "gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/eval/$1";;
  esac
}

fails=0
declare -A ENDED=() LASTSIG=() LASTCHG=() STALLED=()
say "$(et) WATCH_START pid=$$ interval=${INTERVAL}s jobs_file=${JOBS}"
while true; do
  mapfile -t LINES < <(grep -E '^[0-9]+ ' "${JOBS}" 2>/dev/null)
  active=()
  for l in "${LINES[@]}"; do j=${l%% *}; [ -z "${ENDED[$j]:-}" ] && active+=("${l}"); done
  if [ "${#active[@]}" -eq 0 ]; then say "$(et) WATCH_EXIT all listed jobs ended"; exit 0; fi
  REMOTE=""
  for l in "${active[@]}"; do
    j=${l%% *}; r=${l#* }
    B64=$(probe_b64 "${j}" "${r}")
    REMOTE+="st=\$(squeue -j ${j} -h -o '%T|%M|%N|%R' 2>/dev/null); echo \"J${j}_SQ=\${st}\"; "
    REMOTE+="echo \"J${j}_SA=\$(sacct -j ${j} -X -n -P -o State,ExitCode,Elapsed 2>/dev/null | head -n 1)\"; "
    REMOTE+="echo \"J${j}_ST=\$(squeue -j ${j} -h --start -o '%S' 2>/dev/null | head -n 1)\"; "
    REMOTE+="case \"\${st}\" in RUNNING*) timeout 25 srun --jobid=${j} --overlap -n1 -c1 --mem=1G bash -c 'echo ${B64} | base64 -d | bash' 2>/dev/null | sed 's/^/J${j}_/';; esac; "
  done
  out=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard "${REMOTE}" 2>/dev/null)
  if ! printf '%s\n' "${out}" | grep -q '_SA='; then
    fails=$((fails+1)); say "$(et) ssh_failed (${fails} in a row)"
    if [ "${fails}" -ge 2 ]; then say "$(et) WATCH_EXIT ssh failed twice in a row; jobs left untouched"; exit 3; fi
    sleep "${INTERVAL}"; continue
  fi
  fails=0
  now=$(date +%s)
  for l in "${active[@]}"; do
    j=${l%% *}; r=${l#* }
    g() { printf '%s\n' "${out}" | sed -n "s/^J${j}_$1=//p" | head -n 1; }
    sq=$(g SQ); sa=$(g SA); state=${sq%%|*}
    case "${state}" in
      PENDING|CONFIGURING)
        say "$(et) J=${j} ${state} reason=$(printf '%s' "${sq}" | cut -d'|' -f4) start_est=$(g ST) sacct=${sa}"
        LASTCHG[$j]=${now} ;;
      RUNNING|COMPLETING)
        sig="$(g READY)|$(g EPS)|$(g TP)|$(g FR)|$(g LAST)|$(g W0LAST)"
        if [ "${sig}" != "${LASTSIG[$j]:-}" ]; then LASTSIG[$j]=${sig}; LASTCHG[$j]=${now}; STALLED[$j]=0; fi
        say "$(et) J=${j} ${state} el=$(printf '%s' "${sq}" | cut -d'|' -f2) node=$(printf '%s' "${sq}" | cut -d'|' -f3) ready=$(g READY) eps=$(g EPS) trainpath_rows=$(g TP) frames=[$(g FR)] gpu=[$(g GPU)] last=[$(g LAST)] w0=[$(g W0LAST)] err=[$(g W0ERR)] fatal=[$(g FATAL)]"
        if [ $((now-${LASTCHG[$j]:-now})) -ge "${STALL_SEC}" ] && [ "${STALLED[$j]:-0}" = 0 ]; then
          say "$(et) J=${j} STALL no new output for $(( (now-${LASTCHG[$j]}) / 60 )) min; job left untouched"; STALLED[$j]=1
        fi ;;
      *)
        case "${sa%%|*}" in RUNNING|PENDING|COMPLETING|"") say "$(et) J=${j} left squeue; sacct=${sa:-none} (rechecking)"; continue;; esac
        dst=$(dst_of "${r}")
        summ=$(timeout 120 ${G} storage ls "${dst}/$( case "${r}" in dart_*) echo COLLECT_COMPLETE;; *) echo summary.json;; esac )" 2>/dev/null | grep '^gs://' | head -n 1)
        lfatal=$(timeout 120 ${G} storage cat "gs://cmu-gpucloud-jjyeung/orchard_live_logs/${r}/job_${j}.err" 2>/dev/null | grep -m1 -E '^FATAL|Traceback' | cut -c1-200)
        say "$(et) J=${j} ENDED sacct=${sa} summary=${summ:-absent} live_fatal=[${lfatal:-none}]"
        ENDED[$j]=1 ;;
    esac
  done
  sleep "${INTERVAL}"
done
