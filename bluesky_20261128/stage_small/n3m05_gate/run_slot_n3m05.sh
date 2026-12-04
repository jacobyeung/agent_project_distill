#!/usr/bin/env bash
# N3 (n3m05_native) official native-layout slot attempt, lane spatial_v2_v11/n3m05_gate_prep; adapted from
# stage/merge05_native/run_slot_m05.sh: general/general_qos, not held. Count our general jobs (refuse at 5 or more with a
# BLOCKED submit-limit line that the await wrapper turns into a 3-minute wait), run the self-checking dry run (must print
# DRYRUN_CHECK_PASS), submit once through submit_slot_n3m05.sh (which refuses without the one N3M05_NATIVE_BINDING_RULING line
# naming the v3t manifest), store the job id beside the reservation, check that squeue shows the job, and write
# SLOT_OFFICIAL_SUBMITTED <jobid> to logs/n3m05_gate/status.txt. No retry loop.
#   bash run_slot_n3m05.sh official <label> <bundle uri> <weights sha256>
set -euo pipefail
MODE="${1:?mode}"; LABEL="${2:?label}"; URI="${3:?bundle uri}"; SHA="${4:?sha256}"
[ "${MODE}" = official ] || { echo "FATAL: official only" >&2; exit 2; }
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
A="${WS}/stage/n3m05_gate"; LL="${WS}/logs/n3m05_gate"; mkdir -p "${LL}"
SSH=(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard)
n=$("${SSH[@]}" "squeue -u jjyeung -h -p general | wc -l" 2>/dev/null | tail -1)
if ! [[ "${n}" =~ ^[0-9]+$ ]] || [ "${n}" -ge 5 ]; then
  echo "BLOCKED submit-limit ${n:-?} of our jobs on general (count unavailable or at 5)"
  exit 1
fi
echo "$(TZ=America/New_York date '+%F %T %Z') general count before ${MODE} slot: ${n}" | tee -a "${LL}/submissions.log"
bash "${A}/dryrun_check_n3m05.sh" "${MODE}" "${LABEL}" "${URI}" "${SHA}" | tee -a "${LL}/dryrun_checks.log" | grep -q '^DRYRUN_CHECK_PASS$' \
  || { echo "dry run failed for ${MODE} ${LABEL}; not submitting (see ${LL}/dryrun_checks.log)" >&2; exit 1; }
out=$(bash "${A}/submit_slot_n3m05.sh" "${MODE}" "${LABEL}" "${URI}" "${SHA}" 2>&1 | grep -v -E 'NumPy|cloud.google.com/iap|^WARNING|^$' || true)
echo "${out}" | tee -a "${LL}/submissions.log"
id=$(echo "${out}" | sed -n '/^== submit$/{n;p}' | grep -E '^[0-9]+$' || true)
if [ -z "${id}" ]; then   # lost acknowledgement (cross-check minor 5): reconcile once by job name and this label's output prefix
  sleep 30; id=$("${SSH[@]}" "sacct -u jjyeung -X -n -P -S now-20minutes -o JobID,JobName | awk -F'|' '\$2==\"a15_n3m05_slot_off\"{print \$1}'" 2>/dev/null | grep -E '^[0-9]+$' || true)
  [ "$(printf '%s\n' "${id}" | grep -c .)" = 1 ] || { echo "no job id parsed for ${MODE} ${LABEL} and no single a15_n3m05_slot_off job in sacct (${id:-none})" >&2; exit 1; }
  echo "job id ${id} recovered from sacct by name after a lost acknowledgement" | tee -a "${LL}/submissions.log"
fi
for a in "${LL}/reservations_native/sha_${SHA:0:16}__slot"/attempt*; do   # the verdict binds summary, job and label to the reservation
  [ "$(cat "${a}/LABEL" 2>/dev/null)" = "${LABEL}" ] && echo "${id}" > "${a}/JOB"
done
echo "${id} ${MODE} ${LABEL} gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/${LABEL}/slot" >> "${LL}/jobs.txt"
sleep 5; hc=$("${SSH[@]}" "squeue -j ${id} -h -o '%i %P %j %T %r'" 2>/dev/null | tail -1)
echo "$(TZ=America/New_York date '+%Y-%m-%d %H:%M:%S') EST SLOT_OFFICIAL_SUBMITTED ${id} (T4(iv) attempt for sha ${SHA:0:16}, label ${LABEL}, general/general_qos 1 GPU 1:30, not held; squeue: ${hc:-none}; general count before ${n}; ledger logs/n3m05_gate/reservations_native/sha_${SHA:0:16}__slot) out gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/${LABEL}/slot/" | tee -a "${LL}/status.txt"
