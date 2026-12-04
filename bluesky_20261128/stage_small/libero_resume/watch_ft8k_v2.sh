#!/usr/bin/env bash
# Read-only watchdog for a LIBERO fine-tune at 8,000 steps (submit_ft_newckpt_8k.sh, submit_ft_matched_8k.sh). Copy of
# watch_ft.sh (lane libero_three_pass_protocol) by lane libero_ft_harden_and_matched_arms, 2026-12-01; changes: the alarm
# fires when the projected end passes ALERT_AT_S (default 82800 s = 23 h after the run started) instead of the limit
# minus 15 min, the median uses the last 30 logged step times, the status file is watch_ft8k_<JOBID>.txt; after the Codex
# cross-check: a failed live-log read keeps the last copy, the .err mirror is scanned, an ALERT fires when no step line
# appears 45 min after RUNNING, and the exit code is 1 unless sacct reads COMPLETED 0:0.
# CODE V2 COPY (lane spatial_v2_v11/libero_trainer_resume, 2026-12-04) for runs of code v2 (stage/libero_resume/
# submit_ft_matched_8k_v2.sh). Changes only: arm argument; status, lock and outputs under logs|stage/libero_resume; the
# RUNNING line names the newest checkpoint the live log reports (CKPT_SAVED / CKPT_UPLOAD_OK); and when the job ends in
# any state but COMPLETED 0:0 it lists the run's GCS checkpoints, checks the newest one's objects against its manifest
# (names and byte sizes; the job itself checks sha256 on resume), and writes
#   FT_KILLED_AT_LIMIT <step of the newest checkpoint whose objects match its manifest>   (state TIMEOUT), or
#   FT_DIED <state> <that step>                                                           (any other failure),
# plus the exact resume command (RESUME=1 ... submit, which submits HELD). It never submits, releases or cancels.
# A failed ssh poll is an Orchard outage, not a job failure: it never exits on it (v1 exited after two); every 5 min.
# usage: setsid nohup bash stage/libero_resume/watch_ft8k_v2.sh <JOBID> <RUN_ID> <b0|b1> [TIME_LIMIT_S=86400] [ALERT_AT_S=82800] > logs/libero_resume/watch_ft8k_v2_<JOBID>.nohup 2>&1 < /dev/null &
# Status file logs/libero_resume/watch_ft8k_v2_<JOBID>.txt, last line WATCH_EXIT. One ssh per poll (squeue + sacct) under this
# lane's lock (one session at a time, >= 60 s apart). Cadence: PENDING or held, one line per 5 min; RUNNING, one line per
# minute for the first 10 min, then per 5 min. While RUNNING it reads the live log for "[VLA step N/T] ... (X s)" lines and
# projects the end: run start + elapsed to the last logged step + (T - N) x median of the last 20 logged step times +
# 400 s (export and upload, smoke 177320). FT_TIME_ALERT when the projection passes the time limit minus 15 min; the
# trainer has no checkpoint or resume, so the orchestrator decides at once whether to cancel and resubmit with fewer steps.
# ALERT on Traceback/FATAL/non-finite lines and on 20 min without a new step line. Never cancels, releases or deletes.
J=${1:?jobid}; RID=${2:?run id}; ARM=${3:?b0|b1}; TLS=${4:-86400}; ALS=${5:-82800}
BASE=/scratch/jjyeung/orch_home_distill/bluesky_20261128
STATUS=${BASE}/logs/libero_resume/watch_ft8k_v2_${J}.txt
LOCK=${BASE}/stage/libero_resume/.ssh.lock
STAMP=${BASE}/stage/libero_resume/.ssh.stamp
OUT=gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/${RID}
SUBLOG=${BASE}/logs/libero_resume/ft_submissions.txt
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
LIVE=gs://cmu-gpucloud-jjyeung/orchard_live_logs/${RID}/job_${J}.out
et() { TZ=America/New_York date '+%F %T %Z'; }
say() { echo "$*" >> "${STATUS}"; }
poll() {
  exec 9>"${LOCK}"; flock 9
  local last now d; last=$(cat "${STAMP}" 2>/dev/null || echo 0); now=$(date +%s); d=$((60 - (now - last)))
  [ "${d}" -gt 0 ] && sleep "${d}"
  timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard "echo \"SQ=\$(squeue -j ${J} -h -o '%T|%M|%N|%r' 2>/dev/null)\"; echo \"SA=\$(sacct -j ${J} -X -n -P -o State,ExitCode,Elapsed,NodeList 2>/dev/null | head -n 1)\"" 2>/dev/null
  date +%s > "${STAMP}"
  flock -u 9; exec 9>&-
}
# newest GCS checkpoint whose objects match its manifest (names and sizes); prints "<step> <step dir>" or "none"
newest_ckpt() {
  local steps d man
  steps=$(timeout 120 "${G}" storage ls "${OUT}/ckpt/*/manifest.json" 2>/dev/null | sed -n 's#^.*/\(step_[0-9]\{6\}\)/manifest\.json$#\1#p' | sort -r)
  for d in ${steps}; do
    man=$(timeout 120 "${G}" storage cat "${OUT}/ckpt/${d}/manifest.json" 2>/dev/null) || continue
    if printf '%s' "${man}" | "${PY}" -B -I -c '
import json, subprocess, sys
man = json.loads(sys.stdin.read()); g, uri = sys.argv[1], sys.argv[2]
ls = subprocess.run(["timeout", "120", g, "storage", "ls", "-l", uri + "/"], capture_output=True, text=True).stdout
have = {}
for line in ls.splitlines():
    f = line.split()
    if len(f) >= 3 and f[0].isdigit():
        have[f[-1].rsplit("/", 1)[-1]] = int(f[0])
bad = [n for n, e in man["files"].items() if have.get(n) != int(e["bytes"])]
sys.exit(1 if bad or "manifest.json" not in have else 0)' "${G}" "${OUT}/ckpt/${d}"; then
      echo "$((10#${d#step_})) ${d}"; return 0
    fi
  done
  echo "none"
}
resume_cmd() {
  local line uri wsha
  line=$(grep -F "run_id=${RID} " "${SUBLOG}" 2>/dev/null | tail -n 1)
  uri=$(printf '%s' "${line}" | grep -o 'uri=[^ ]*' | cut -d= -f2); wsha=$(printf '%s' "${line}" | grep -o 'sha=[^ ]*' | cut -d= -f2)
  uri=${uri:-gs://cmu-gpucloud-jjyeung/spatial_v2/lb_shell_${ARM}_s2step0/consolidated_bundle}
  echo "cd ${BASE} && RESUME=1 bash stage/libero_resume/submit_ft_matched_8k_v2.sh ${ARM} ${uri} ${wsha:-<start weights sha256>} submit"
}
secs() { awk -F'[-:]' '{ if (NF==4) print $1*86400+$2*3600+$3*60+$4; else if (NF==3) print $1*3600+$2*60+$3; else print $1*60+$2 }' <<< "$1"; }
fails=0; odd=0; t_run=""; last_step=""; t_step=$(date +%s)
TERMINAL='^(COMPLETED|FAILED|CANCELLED|TIMEOUT|PREEMPTED|NODE_FAIL|OUT_OF_MEMORY|BOOT_FAIL|DEADLINE)'
say "$(et) WATCH_START job=${J} run_id=${RID} limit=${TLS}s alert_at=${ALS}s pid=$$ live=${LIVE}"
while true; do
  out=$(poll)
  if ! printf '%s\n' "${out}" | grep -q '^SA='; then
    fails=$((fails + 1)); say "$(et) ssh_failed (${fails} in a row)"
    [ "${fails}" -eq 3 ] && say "$(et) ORCHARD_OUTAGE login node unreachable 3 polls in a row; not a job failure; polling every 5 min"
    sleep 300; continue
  fi
  fails=0
  sq=$(printf '%s\n' "${out}" | sed -n 's/^SQ=//p' | head -n 1)
  sa=$(printf '%s\n' "${out}" | sed -n 's/^SA=//p' | head -n 1)
  state=${sq%%|*}; now=$(date +%s)
  if [ -z "${sq}" ] && ! [[ "${sa}" =~ ${TERMINAL} ]]; then
    odd=$((odd + 1)); say "$(et) no squeue line but sacct=[${sa}] is not terminal (${odd} in a row); polling again"
    if [ "${odd}" -ge 3 ]; then say "$(et) WATCH_EXIT state unknown after 3 inconsistent polls"; exit 4; fi
    sleep 60; continue
  fi
  odd=0
  if [ -z "${sq}" ]; then
    tailx=$(timeout 60 "${G}" storage cat "${LIVE}" 2>/dev/null | grep -E 'VLA step|pipeline complete|FATAL|Traceback' | tail -n 3 | tr '\n' ' ' | cut -c1-600)
    if [[ "${sa}" != COMPLETED\|0:0* ]]; then
      nk=$(newest_ckpt)
      if [ "${nk}" = none ]; then
        say "$(et) FT_NO_CHECKPOINT sacct=[${sa}]: ${OUT}/ckpt/ holds no complete checkpoint; a rerun starts at step 0 (RESUME=0 with a new run id, or the same id once its prefix is empty)"
      elif [[ "${sa}" == TIMEOUT* ]]; then
        say "$(et) FT_KILLED_AT_LIMIT ${nk%% *} (${OUT}/ckpt/${nk#* }/, objects match its manifest; sha256 is checked by the resumed job)"
        say "$(et) FT_RESUME_COMMAND $(resume_cmd)"
      else
        say "$(et) FT_DIED ${sa%%|*} ${nk%% *} (${OUT}/ckpt/${nk#* }/, objects match its manifest)"
        say "$(et) FT_RESUME_COMMAND $(resume_cmd)"
      fi
    fi
    say "$(et) WATCH_EXIT sacct=[${sa}] live=[${tailx}]"
    [[ "${sa}" == COMPLETED\|0:0* ]] && exit 0; exit 1
  fi
  if [ "${state}" = RUNNING ]; then
    [ -n "${t_run}" ] || { t_run=${now}; say "$(et) RUNNING_START node=$(printf '%s' "${sq}" | cut -d'|' -f3)"; }
    el=$(secs "$(printf '%s' "${sq}" | cut -d'|' -f2)")
    live_new=$(timeout 60 "${G}" storage cat "${LIVE}" 2>/dev/null)
    if [ -n "${live_new}" ]; then live=${live_new}; else say "$(et) live log read failed or empty; keeping the last copy"; fi
    errl=$(timeout 60 "${G}" storage cat "${LIVE%.out}.err" 2>/dev/null | grep -m1 -E 'Traceback|FATAL|Error|non-finite' | cut -c1-200)
    proj=$(printf '%s\n' "${live}" | "${PY}" -B -I -c '
import re, statistics, sys
el, tls, als = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
rows = [(int(a), int(b), float(c)) for a, b, c in re.findall(r"\[VLA step (\d+)/(\d+)\].*\(([\d.]+)s\)", sys.stdin.read())]
if not rows:
    print("no step line yet"); sys.exit(0)
n, tot, _ = rows[-1]
recent = [r[2] for r in rows[-30:] if r[0] > 1]
if len(recent) < 5:
    print(f"step {n}/{tot}; too few timed steps to project"); sys.exit(0)
med = statistics.median(recent)
end = el + (tot - n) * med + 400
flag = "FT_TIME_ALERT" if end > als else "ok"
print(f"step {n}/{tot} median {med:.2f} s/step projected end {end/3600:.2f} h (alert above {als/3600:.2f} h, limit {tls/3600:.2f} h) {flag}")' "${el}" "${TLS}" "${ALS}")
    bad=$(printf '%s\n' "${live}" | grep -m1 -E 'Traceback|FATAL|non-finite|nan loss' | cut -c1-200)
    st=$(printf '%s\n' "${live}" | grep -oE '\[VLA step [0-9]+/' | tail -n 1)
    ck=$(printf '%s\n' "${live}" | grep -oE 'CKPT_(SAVED|UPLOAD_OK|UPLOAD_FAIL) step=[0-9]+|RESUMED from step [0-9]+' | tail -n 3 | tr '\n' ' ')
    if [ "${st}" != "${last_step}" ]; then last_step=${st}; t_step=${now}; fi
    say "$(et) RUNNING elapsed=${el}s ${proj} ckpt=[${ck}]"
    [ -n "${bad}" ] && say "$(et) ALERT live log: ${bad}"
    [ -n "${errl}" ] && say "$(et) ALERT stderr mirror: ${errl}"
    [ -z "${last_step}" ] && [ $((now - t_run)) -ge 2700 ] && say "$(et) ALERT no step line $(( (now - t_run) / 60 )) min after RUNNING (startup hang?)"
    [[ "${proj}" == *FT_TIME_ALERT* ]] && say "$(et) FT_TIME_ALERT projected end passes ${ALS}s (23 h); orchestrator decision needed now"
    [ -n "${last_step}" ] && [ $((now - t_step)) -ge 1200 ] && say "$(et) ALERT no new step line for $(( (now - t_step) / 60 )) min"
    if [ $((now - t_run)) -lt 600 ]; then sleep 1; else sleep 240; fi
  else
    say "$(et) ${state:-?} reason=$(printf '%s' "${sq}" | cut -d'|' -f4) sacct=[${sa}]"; sleep 240
  fi
done
