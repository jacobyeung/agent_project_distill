#!/usr/bin/env bash
# Detached watcher (lane spatial_v2_v11/n3m05_gate_prep): waits for the orchestrator's N3M05_NATIVE_BINDING_RULING line in
# logs/gate_v3/rulings.txt (local file read once a minute; anchored match; no SSH while waiting), then reserves and submits the
# official native-layout slot attempt for N3 once, on general and not held, through stage/n3m05_gate/run_slot_n3m05.sh official
# (count < 5 on general, self-checking dry run, reservation in logs/n3m05_gate/reservations_native, the SLOT_OFFICIAL_SUBMITTED
# status line), then starts the detached finisher finish_slot_n3m05.sh (death watch, SLOT_OFFICIAL_RESULT). If only the general
# count blocks the submission (nothing reserved), it waits 3 minutes and tries again; a failed dry run (nothing reserved) is
# retried at most twice; any other failure stops it with a BLOCKED line. It stops with a status line if the ruling line names
# another manifest than stage/n3m05_gate/gate_v3t/FROZEN_MANIFEST_V3T.sha256 or if a slot attempt for this sha already exists.
#   setsid nohup bash stage/n3m05_gate/await_ruling_then_slot_n3m05.sh > logs/n3m05_gate/await_slot.nohup 2>&1 < /dev/null &
set -u
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
cd "${WS}" || exit 1
LL="${WS}/logs/n3m05_gate"; ST="${LL}/status.txt"; W="${LL}/await_slot_watch.txt"
RULINGS="${WS}/logs/gate_v3/rulings.txt"
MF="${WS}/stage/n3m05_gate/gate_v3t/FROZEN_MANIFEST_V3T.sha256"
URI=gs://cmu-gpucloud-jjyeung/spatial_v2/diag_dir_medium_20261203/merge_n3/n3m05/consolidated_bundle
SHA=3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129
LABEL=n3m05_native_slot_a1
SHAR="${LL}/reservations_native/sha_${SHA:0:16}__slot"
RE='^[0-9-]+ [0-9:]+ E[SD]T N3M05_NATIVE_BINDING_RULING '
echo "$$" > "${LL}/await_slot.pid"
now() { TZ=America/New_York date '+%Y-%m-%d %H:%M:%S'; }
st() { echo "$(now) EST $*" >> "${ST}"; }
echo "$(now) EST AWAIT_SLOT_START pid $$ manifest $(sha256sum "${MF}" | cut -c1-64)" >> "${W}"
T0=$(date +%s); DRYFAILS=0; LASTBEAT=0
while true; do
  [ $(( $(date +%s) - T0 )) -lt 129600 ] || { st "AWAIT_SLOT_EXIT 36 h without the ruling line; nothing reserved or submitted"; exit 0; }
  if [ $(( $(date +%s) - LASTBEAT )) -ge 600 ]; then echo "$(now) EST waiting for the ruling line" >> "${W}"; LASTBEAT=$(date +%s); fi
  n=$(grep -cE "${RE}" "${RULINGS}" 2>/dev/null || true)
  if [ "${n:-0}" -ge 1 ]; then
    if [ "${n}" != 1 ]; then st "BLOCKED ${n} N3M05_NATIVE_BINDING_RULING lines in logs/gate_v3/rulings.txt (exactly one is needed); the slot attempt is not reserved"; exit 1; fi
    ms=$(grep -E "${RE}" "${RULINGS}" | grep -oE 'manifest sha256 [0-9a-f]{64}' | awk '{print $3}')
    if [ "${ms}" != "$(sha256sum "${MF}" | cut -c1-64)" ]; then
      st "BLOCKED the N3M05_NATIVE_BINDING_RULING line names manifest ${ms:-none}, not $(sha256sum "${MF}" | cut -c1-64); the slot attempt is not reserved"; exit 1
    fi
    if [ -e "${SHAR}/attempt1" ]; then st "AWAIT_SLOT_EXIT a slot attempt already exists in ${SHAR}; nothing submitted by the watcher"; exit 0; fi
    echo "$(now) EST RULING_SEEN; running run_slot_n3m05.sh official" >> "${W}"
    out=$(bash "${WS}/stage/n3m05_gate/run_slot_n3m05.sh" official "${LABEL}" "${URI}" "${SHA}" 2>&1); rc=$?
    printf '%s\n' "${out}" >> "${W}"
    if [ "${rc}" != 0 ]; then
      if printf '%s' "${out}" | grep -q "BLOCKED submit-limit" && [ ! -e "${SHAR}/attempt1" ]; then
        echo "$(now) EST general count at 5 (or unavailable); next try in 3 min" >> "${W}"; sleep 180; continue; fi
      if printf '%s' "${out}" | grep -q "^dry run failed" && [ ! -e "${SHAR}/attempt1" ] && [ "${DRYFAILS}" -lt 2 ]; then
        DRYFAILS=$(( DRYFAILS + 1 )); sleep 120; continue; fi
      st "BLOCKED the official slot submission stopped (exit ${rc}): $(printf '%s' "${out}" | tail -n 2 | tr '\n' ' ' | cut -c1-400); see ${W}; no retry"
      exit 1
    fi
    id=$(cat "${SHAR}/attempt1/JOB" 2>/dev/null || true)
    if ! [[ "${id}" =~ ^[0-9]+$ ]]; then st "BLOCKED the slot submission returned no job id in ${SHAR}/attempt1/JOB; see ${W}"; exit 1; fi
    setsid nohup bash "${WS}/stage/n3m05_gate/finish_slot_n3m05.sh" official "${id}" "${LABEL}" > "${LL}/finish_${id}.nohup" 2>&1 < /dev/null &
    sleep 2
    st "SLOT_FINISHER_STARTED job ${id} pid $(cat "${LL}/finish_${id}.pid" 2>/dev/null || echo ?) (death watch: one Orchard poll a minute until it runs for 10 min, then every 5 min; writes SLOT_OFFICIAL_RESULT)"
    echo "$(now) EST AWAIT_SLOT_DONE" >> "${W}"
    exit 0
  fi
  sleep 60
done
