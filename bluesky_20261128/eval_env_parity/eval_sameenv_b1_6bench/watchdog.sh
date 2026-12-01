#!/usr/bin/env bash
# Read-only watchdog for Orchard job 178017 (B1 m544, six benchmarks, 8,865 questions, staged from GCS).
# One short ssh call per 5-minute poll; never cancels, resubmits or deletes anything.
# Appends one line per poll to STATUS. Writes one IDENTITY line once the staged model dir exists, and a final
# WATCH_EXIT line and exits when: the job ends in any state; the identity differs from the banked one; staging is
# refused; no progress for 20 min while RUNNING (before the first question: no staging/launcher progress; after it:
# no new question); or ssh fails twice in a row.
J=178017
TOTAL=8865
BANKED_ID=8f8d059a42e526f53ea656163fc799e7c6d71f6de92bb297e537b3afb84b3ea2
STATUS=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/eval_sameenv_b1_6bench_watch_status.txt
INTERVAL=${INTERVAL:-300}
STALL_SEC=1200
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/b1_6bench
LIVE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/live_logs/b1_6bench

et() { TZ=America/New_York date '+%F %T %Z'; }
say() { echo "$*" >>"${STATUS}"; }

# Probe run inside the job (srun --overlap shares the job's private /tmp). Prints KEY=value lines.
read -r -d '' PROBE <<PROBE_EOF || true
J=${J}
W=/tmp/a15_s3_eval7_\${J}
SD=/tmp/m544_b1
HFD=\${W}/stage/hf_baseline/m544_spatial_sft
LOGF=\${W}/logs/shard0.log
if [ -s \${SD}/M544_STAGE_RECEIPT.txt ]; then echo "STAGE=\$(head -n 1 \${SD}/M544_STAGE_RECEIPT.txt | cut -c1-120)"
elif [ -e \${SD}/mstop.tar ]; then echo "STAGE=IN_PROGRESS tar_bytes=\$(stat -c %s \${SD}/mstop.tar)"
else echo "STAGE=NOT_STARTED"; fi
PID=\$(pgrep -o -f "orch_wrap_\${J}.sh|orch_\${J}/code/spatial_v2/orchard_eval_qa_launch.sh" || true)
if [ -n "\${PID}" ]; then
  echo "OUTLINES=\$(wc -l < /proc/\${PID}/fd/1 2>/dev/null)"
  echo "REFUSED=\$(cat /proc/\${PID}/fd/1 /proc/\${PID}/fd/2 2>/dev/null | grep -m1 -o 'M544_STAGE_REFUSED.*' | cut -c1-200)"
  echo "FATAL=\$(cat /proc/\${PID}/fd/2 2>/dev/null | grep -m1 -E '^FATAL|identity mismatch' | cut -c1-200)"
  echo "LAST=\$(grep -E '^\[|M544_STAGE_OK|Staged HF tar' /proc/\${PID}/fd/1 2>/dev/null | tail -n 1 | cut -c1-140)"
fi
if [ -f \${LOGF} ]; then
  echo "LOGBYTES=\$(stat -c %s \${LOGF})"
  echo "DONE=\$(grep -c 'Setting .pad_token_id' \${LOGF} 2>/dev/null)"
  echo "SHARD_ID=\$(grep -m1 -o '"model_identity_sha256": "[0-9a-f]*"' \${LOGF} | grep -o '[0-9a-f]\{64\}')"
  echo "SHARD_ERR=\$(grep -m1 -E 'identity mismatch|Traceback|Error:' \${LOGF} | cut -c1-200)"
fi
if [ "\${NEED_ID:-0}" = "1" ] && [ -f \${LOGF} ] && [ -f \${HFD}/config.json ] && [ -f \${HFD}/model.safetensors.index.json ]; then
  PY=/project/community/jjyeung/45e92888780e/envs/e_sv/bin/python; [ -x \${PY} ] || PY=python3
  echo "IDENT=\$(\${PY} -I -B - \${HFD} <<'PY'
import hashlib, json, sys
from pathlib import Path
d = Path(sys.argv[1])
NAMES = ("config.json", "generation_config.json", "model.safetensors.index.json", "preprocessor_config.json",
         "video_preprocessor_config.json", "processor_config.json", "tokenizer.json", "tokenizer_config.json",
         "chat_template.jinja", "chat_template.json", "vocab.json", "merges.txt")
def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 24), b""): h.update(b)
    return h.hexdigest()
files = {n: sha(d / n) for n in NAMES if (d / n).is_file()}
shards = sorted(set(json.loads((d / "model.safetensors.index.json").read_text())["weight_map"].values()))
h = hashlib.sha256()
for n in sorted(files): h.update(f"{n}\t{files[n]}\n".encode())
for s in shards: h.update(f"{s}\t{(d / s).stat().st_size}\n".encode())
print(h.hexdigest(), len(files), len(shards))
PY
)"
fi
PROBE_EOF
PROBE_B64=$(printf '%s\n' "${PROBE}" | base64 -w0)

fails=0; last_done=-1; last_change=$(date +%s); last_sig=""; prev_done=""; prev_t=""; first_done=""; first_t=""
id_done=0
say "$(et) WATCH_START job=${J} total=${TOTAL} interval=${INTERVAL}s banked_identity=${BANKED_ID:0:16} pid=$$"
while true; do
  now=$(date +%s)
  need=$([ "${id_done}" = 1 ] && echo 0 || echo 1)
  REMOTE="st=\$(squeue -j ${J} -h -o '%T|%M|%N|%R' 2>/dev/null); echo \"SQ=\${st}\"; \
echo \"SA=\$(sacct -j ${J} -X -n -P -o State,ExitCode,Elapsed 2>/dev/null | head -n 1)\"; \
case \"\${st}\" in RUNNING*) timeout 50 srun --jobid=${J} --overlap -n1 -c1 --mem=1G bash -c 'echo ${PROBE_B64} | base64 -d | NEED_ID=${need} bash' 2>/dev/null;; esac"
  out=$(timeout 90 ssh orchard "${REMOTE}" 2>/dev/null)
  if ! printf '%s\n' "${out}" | grep -q '^SA='; then
    fails=$((fails+1)); say "$(et) ssh_failed (${fails} in a row)"
    if [ "${fails}" -ge 2 ]; then say "$(et) WATCH_EXIT ssh failed twice in a row; job state unknown"; exit 3; fi
    sleep "${INTERVAL}"; continue
  fi
  fails=0
  g() { printf '%s\n' "${out}" | sed -n "s/^$1=//p" | head -n 1; }
  sq=$(g SQ); sa=$(g SA)
  state=${sq%%|*}; [ -n "${state}" ] || state=${sa%%|*}
  case "${state}" in
    RUNNING)
      stage=$(g STAGE); refused=$(g REFUSED); fatal=$(g FATAL); lastl=$(g LAST); outl=$(g OUTLINES)
      dn=$(g DONE | tr -dc '0-9'); lb=$(g LOGBYTES); ident=$(g IDENT); shard_id=$(g SHARD_ID); serr=$(g SHARD_ERR)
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
      fi
      # Before the first question completes, staging/launcher progress (tar bytes, stdout lines, shard log bytes) counts.
      if [ "${last_done}" -le 0 ]; then
        sig="${stage}|${outl}|${lb}"
        if [ "${sig}" != "${last_sig}" ]; then last_change=${now}; last_sig=${sig}; fi
      fi
      say "$(et) RUNNING elapsed=$(printf '%s' "${sq}" | cut -d'|' -f2) node=$(printf '%s' "${sq}" | cut -d'|' -f3) stage=[${stage:-?}] done=${dn:-?}/${TOTAL} rate=${rate} last=[${lastl}]"
      if [ -n "${refused}" ]; then
        say "$(et) WATCH_EXIT staging refused: ${refused}; job left untouched"; exit 4
      fi
      if [ -n "${fatal}" ]; then say "$(et) NOTE launcher stderr: ${fatal}"; fi
      if [ -n "${serr}" ]; then say "$(et) NOTE shard log: ${serr}"; fi
      if [ "${id_done}" = 0 ] && [ -n "${ident}" ]; then
        oid=${ident%% *}
        if [ "${oid}" = "${BANKED_ID}" ]; then verdict="EQUALS banked"; else verdict="DIFFERS from banked ${BANKED_ID}"; fi
        say "$(et) IDENTITY model_identity_sha256=${oid} (files,shards=${ident#* }) ${verdict} (177412); staging=[${stage}]"
        id_done=1
        if [ "${oid}" != "${BANKED_ID}" ]; then
          say "$(et) WATCH_EXIT model identity ${oid} differs from banked ${BANKED_ID}; job left untouched"; exit 5
        fi
      fi
      if [ -n "${shard_id}" ] && [ "${shard_id}" != "${BANKED_ID}" ]; then
        say "$(et) WATCH_EXIT shard log reports identity ${shard_id} != banked ${BANKED_ID}; job left untouched"; exit 5
      fi
      if [ $((now-last_change)) -ge "${STALL_SEC}" ]; then
        say "$(et) WATCH_EXIT no progress for $(( (now-last_change)/60 )) min while RUNNING (done=${last_done}/${TOTAL}, stage=[${stage}]); job left untouched"
        exit 2
      fi
      ;;
    PENDING|CONFIGURING|COMPLETING)
      last_change=${now}
      say "$(et) ${state} sacct=${sa} reason=$(printf '%s' "${sq}" | cut -d'|' -f4)"
      ;;
    *)
      receipt=$(${G} storage ls "${OUT_URI}/merged_receipt.json" 2>/dev/null | head -n 1)
      mid=""
      if [ -n "${receipt}" ]; then mid=$(${G} storage cat "${OUT_URI}/merged_receipt.json" 2>/dev/null | grep -o '"model_identity_sha256": "[0-9a-f]*"' | head -n 1 | grep -o '[0-9a-f]\{64\}'); fi
      lref=$(${G} storage cat "${LIVE_URI}/job_${J}.err" 2>/dev/null | grep -m1 -o 'M544_STAGE_REFUSED.*' | cut -c1-200)
      lok=$(${G} storage cat "${LIVE_URI}/job_${J}.out" 2>/dev/null | grep -m1 -o 'M544_STAGE_OK.*' | cut -c1-80)
      say "$(et) ${state:-GONE} sacct=${sa} last_done=${last_done}/${TOTAL} merged_receipt=${receipt:-absent} receipt_identity=${mid:-n/a} stage_ok=[${lok:-absent}] stage_refused=[${lref:-none}]"
      if [ "${id_done}" = 0 ] && [ -n "${mid}" ]; then
        if [ "${mid}" = "${BANKED_ID}" ]; then v="EQUALS banked"; else v="DIFFERS from banked ${BANKED_ID}"; fi
        say "$(et) IDENTITY model_identity_sha256=${mid} ${v} (from merged_receipt.json)"
      fi
      if [ -n "${lref}" ]; then say "$(et) WATCH_EXIT staging refused: ${lref}"; exit 4; fi
      say "$(et) WATCH_EXIT job ended: ${sa:-unknown}"
      exit 0
      ;;
  esac
  sleep "${INTERVAL}"
done
