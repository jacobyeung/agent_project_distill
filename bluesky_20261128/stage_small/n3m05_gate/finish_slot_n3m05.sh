#!/usr/bin/env bash
# COPY for n3m05_native / N3 (lane spatial_v2_v11/n3m05_gate_prep) of stage/merge05_native/finish_slot_m05.sh: status file logs/n3m05_gate/status.txt, keywords SLOT_OFFICIAL_RESULT / SLOT_*; sha 3c1d7039; clean answers compared with n3m05's own R0-dev reading (job 180152) and v12b_native's (r4); the result line prints n3m05's development check N3M05_SLOT, N3's official 1.20, v12b_native's native 1.06 and v1.2b's raw 1.78 beside it. Polls: every 60 s while pending and for the first 10 min of running, then every 300 s (death watch).
# v2 (copy of the v1 script; only change: POLL_PENDING_S seconds between polls while the job is PENDING or held).
# Detached finisher for one native-layout slot job (lane spatial_v2_v11/v12b_native_to_gate). One Orchard poll a minute
# (sacct + squeue); a held or pending job is waited on, never treated as failed; after 5 consecutive failed polls it writes
# NATIVE_SLOT_WATCH_DEGRADED and polls every 5 minutes; it exits only when the job is terminal and read.
# On COMPLETED: downloads the small result files (summary, receipt, job log, the two per-item prediction files; no weights),
#   checks that the summary and job log carry the pinned layout-switch code tar and the three switches, runs the gate's own
#   comparator stage/gate_v3/slot_compare_v3.py against v1.1's pinned summary (1a8d0e27...), adds a paired item-level and a
#   scene-clustered interval of the drop and the clean answers' identity with r4 (native, R0-dev) and v1.2b (raw prefix,
#   R0-dev), and appends NATIVE_SLOT_DIAG <PASS|FAIL> drop=<x> ... (MODE=diag) or NATIVE_SLOT_OFFICIAL_RESULT ... (official).
# Any other terminal state: NATIVE_SLOT_<MODE>_FAILED <state> <cause>. Never resubmits; never touches any job.
#   setsid nohup bash stage/v12b_native/finish_slot_native.sh <diag|official> <jobid> <label> > logs/v12b_native/finish_<jobid>.nohup 2>&1 < /dev/null &
set -u
MODE="${1:?mode}"; JID="${2:?jobid}"; LABEL="${3:?label}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
cd "${WS}" || exit 1
LL="${WS}/logs/n3m05_gate"; ST="${LL}/status.txt"; WST="${LL}/finish_${JID}_watch.txt"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
case "${MODE}" in
  diag) OUTB="gs://cmu-gpucloud-jjyeung/spatial_v2/n3m05_gate_diag/${LABEL}/slot"; KW=SLOT_DIAG_RESULT ;;
  official) OUTB="gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/${LABEL}/slot"; KW=SLOT_OFFICIAL_RESULT ;;
  *) echo "mode must be diag or official" >&2; exit 2 ;;
esac
REF="${WS}/logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z"
V11S="${REF}/v11_slot_summary.json"; V11S_SHA=1a8d0e27e8ecccd4a0bba9485b6ed54b9e0cb5f59bdc25246031fe5e306a95fa
R4P="${WS}/stage/n3m05_read/r0dev/r0dev_n3m05_native_180152/x/out/merged_preds.jsonl"   # n3m05, native layout, R0-dev (job 180152)
V12P="${WS}/logs/f5_layout/readout/r4/x/out/merged_preds.jsonl"   # r4 = v12b_native, native layout, R0-dev
CODE_SHA=05b3cfd1fd970cc900d6ef64fc34d7a2388e6f839c6c29fd946f0db5c0e24ff8
LAYOUT="--bundle-vis-placement user_turn --bundle-vis-markers on --bundle-mrope native"
D="${LL}/slot_${MODE}_${JID}"; mkdir -p "${D}"
TERM_RE='^(COMPLETED|FAILED|CANCELLED|TIMEOUT|NODE_FAIL|PREEMPTED|OUT_OF_MEMORY|BOOT_FAIL|DEADLINE|REVOKED)$'
echo "$$" > "${LL}/finish_${JID}.pid"
now() { TZ=America/New_York date '+%Y-%m-%d %H:%M:%S'; }
st() { echo "$(now) EST $*" >> "${ST}"; }
wl() { echo "$(now) EST $*" >> "${WST}"; }
fetch() {  # <gcs object> <local> -> 0 downloaded, 1 confirmed absent, 3 error
  local err rc=0
  err="$("${G}" storage ls "$1" 2>&1 >/dev/null)" || rc=$?
  if [ "${rc}" != 0 ]; then printf '%s' "${err}" | grep -q 'matched no objects' && return 1; return 3; fi
  "${G}" storage cp "$1" "$2" >/dev/null 2>&1 && [ -s "$2" ] && return 0
  return 3
}
read_job() {  # <state>
  local s="$1" r f cause
  fetch "${OUTB}/job_${JID}.log" "${D}/job_${JID}.log"; r=$?
  if [ "${s}" != COMPLETED ]; then
    cause=$([ "${r}" = 0 ] && grep -E 'FATAL|Error|error:|Traceback|EXIT rc=' "${D}/job_${JID}.log" | tail -n 3 | tr '\n' ' ' | cut -c1-400 || echo "no job log on GCS")
    st "${KW}_FAILED job ${JID} state=${s}: ${cause}"; return
  fi
  for f in slot_summary.json g3_gate_receipt.json preds_r0_dev_none.jsonl preds_shuffle.jsonl; do
    fetch "${OUTB}/${f}" "${D}/${f}"; r=$?
    [ "${r}" = 0 ] || { st "${KW}_FAILED job ${JID} COMPLETED but ${f} $([ "${r}" = 1 ] && echo absent || echo 'download error') under ${OUTB}/"; return; }
  done
  [ "$(sha256sum "${V11S}" | cut -c1-64)" = "${V11S_SHA}" ] || { st "${KW}_FAILED v1.1 slot summary differs from its pin"; return; }
  # configuration binding: summary fields and the job log's own lines
  cfg=$("${PY}" -B -I - "${D}/slot_summary.json" "${CODE_SHA}" "${LAYOUT}" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
ok = d.get("code_tar_sha256") == sys.argv[2] and d.get("layout_args") == sys.argv[3] and d.get("model_source") == "bundle" \
    and d.get("bundle_sha256") == "3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129"
print("CFG_OK" if ok else f"CFG_BAD code={d.get('code_tar_sha256')} layout={d.get('layout_args')} sha={d.get('bundle_sha256')}")
PY
)
  logok=0
  grep -qxF "[layout] code tar sha256 ${CODE_SHA} switches ${LAYOUT}" "${D}/job_${JID}.log" && \
    grep -E '^\[slot\] eval_g3_gate start' "${D}/job_${JID}.log" | grep -qF -- "${LAYOUT}" && \
    grep -qE "^\[stage\] spatial_v2_code_s3_v11_r0dev_f5layout\.tar\.zst sha256 OK ${CODE_SHA}" "${D}/job_${JID}.log" && logok=1
  "${PY}" -B -I "${WS}/stage/gate_v3/slot_compare_v3.py" --candidate "${D}/slot_summary.json" --v11 "${V11S}" \
    --none-preds "${D}/preds_r0_dev_none.jsonl" --l3-preds "${R4P}" --out "${D}/slot_verdict.json" > "${D}/slot_compare.md" 2>&1 \
    || echo "slot_compare_v3.py exited non-zero" >> "${D}/slot_compare.md"
  [ -s "${D}/slot_verdict.json" ] || { st "${KW}_FAILED job ${JID}: slot_compare_v3.py wrote no verdict (${D}/slot_compare.md)"; return; }
  "${PY}" -B -I "${WS}/stage/v12b_native/slot_interval.py" "${D}/preds_r0_dev_none.jsonl" "${D}/preds_shuffle.jsonl" \
    "n3m05_r0dev=${R4P}" "v12b_native_r4=${V12P}" > "${D}/slot_interval.json" 2> "${D}/slot_interval.err"
  N3D=$(grep -E '^[0-9-]+ [0-9:]+ E[SD]?T N3M05_SLOT ' "${WS}/logs/n3m05_read/status.txt" 2>/dev/null | tail -n 1 | grep -oE 'drop [-+0-9.]+ pp' | head -n 1 || true)
  line=$("${PY}" -B -I - "${D}/slot_verdict.json" "${D}/slot_interval.json" "${cfg}" "${logok}" "${N3D:-not yet written}" <<'PY'
import json, sys
v = json.load(open(sys.argv[1]))
try:
    i = json.load(open(sys.argv[2]))
except Exception as e:
    i = {"error": type(e).__name__}
verdict = v.get("verdict")
if sys.argv[3] != "CFG_OK" or sys.argv[4] != "1":
    verdict = "INVALID-CONFIG"
print(f"{verdict} drop={v.get('candidate_drop_pp')} (bar: >= v1.1 {v.get('v11_drop_pp')} - 2.0 = {v.get('required_min_pp')}; "
      f"beside: n3m05 development check N3M05_SLOT {sys.argv[5]}, N3 official 1.20, v12b_native native 1.06, v1.2b raw prefix 1.78) clean {i.get('acc_none_pct')} shuffled {i.get('acc_shuffle_pct')} item-CI {i.get('item_ci95')} "
      f"scene-CI {i.get('scene_ci95')} answers changed {i.get('answers_changed_by_shuffle')}/{i.get('n')}; clean answers identical to "
      f"n3m05 R0-dev {i.get('identical_clean_answers_vs_n3m05_r0dev')}, to v12b_native r4 {i.get('identical_clean_answers_vs_v12b_native_r4')}; "
      f"config {sys.argv[3]} joblog {'OK' if sys.argv[4] == '1' else 'MISSING'}"
      + (f"; problems {v.get('problems')}" if v.get("problems") else ""))
PY
)
  st "${KW} ${line} (job ${JID}; ${D}/slot_compare.md; a lane read-out: the counted T4(iv) result is the verdict tool's, which also checks the reservation time and the job-printed summary)"
}
wl "FINISH_START pid=$$ mode=${MODE} job=${JID} label=${LABEL} out=${OUTB}"
FAILS=0; LAST=""; STARTED=0
while true; do
  OUT=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard "sacct -X -n -P -j ${JID} -o JobID,State,ExitCode,NodeList,Elapsed,Start; echo '==SQ'; squeue -h -j ${JID} -o '%i %T %r' 2>/dev/null" 2>/dev/null)
  RC=$?
  if [ "${RC}" -ne 0 ] || ! printf '%s\n' "${OUT}" | grep -q '^==SQ'; then
    FAILS=$((FAILS + 1)); wl "POLL_FAIL rc=${RC} consecutive=${FAILS}"
    [ "${FAILS}" = 5 ] && st "SLOT_WATCH_DEGRADED job ${JID}: 5 consecutive failed Orchard polls; polling every 5 min"
    if [ "${FAILS}" -ge 5 ]; then sleep 300; else sleep 60; fi
    continue
  fi
  FAILS=0
  line=$(printf '%s\n' "${OUT}" | sed '/^==SQ/,$d' | awk -F'|' -v id="${JID}" '$1==id')
  s=$(echo "${line}" | awk -F'|' '{print $2}' | awk '{print $1}'); ec=$(echo "${line}" | awk -F'|' '{print $3}')
  node=$(echo "${line}" | awk -F'|' '{print $4}'); el=$(echo "${line}" | awk -F'|' '{print $5}'); stt=$(echo "${line}" | awk -F'|' '{print $6}')
  rsn=$(printf '%s\n' "${OUT}" | sed -n '/^==SQ/,$p' | awk -v id="${JID}" '$1==id{print $3}')
  cur="${s:-UNKNOWN} ${rsn:--}"
  if [ "${LAST}" != "${cur}" ]; then
    wl "JOB ${JID} ${cur} exit=${ec:-?} node=${node:--} elapsed=${el:--} start=${stt:--}"
    if [ "${s}" = RUNNING ] && [ "${STARTED}" = 0 ]; then STARTED=1; st "SLOT_JOB_STARTED ${MODE} ${JID} node=${node} start=${stt}"; fi
    LAST="${cur}"
  fi
  if [[ "${s}" =~ ${TERM_RE} ]]; then
    wl "reading ${JID} ${s} ${ec}"; read_job "${s}"
    st "SLOT_FINISH_EXIT ${MODE} ${JID} ${s}"; exit 0
  fi
  if [ "${s}" = RUNNING ] && [ "${RUN_T0:-0}" = 0 ]; then RUN_T0=$(date +%s); fi
  if [ "${s}" = RUNNING ] && [ $(( $(date +%s) - RUN_T0 )) -ge 600 ]; then sleep 300; else sleep 60; fi   # 1-min checks until stably running, then 5 min
done
