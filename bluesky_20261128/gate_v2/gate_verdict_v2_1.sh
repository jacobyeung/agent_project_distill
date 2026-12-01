#!/usr/bin/env bash
# Full v2.1 T3/T4 verdict for one candidate, from results already on GCS (run on Trinity; CPU; about 1 minute).
#   bash gate_verdict_v2_1.sh <label> <candidate_weights_sha256> <candidate_r0dev_eval_gcs_dir> [geom_label] [slot_label]
# <candidate_r0dev_eval_gcs_dir>: the candidate's R0-dev evaluation output (orchard_eval_qa_launch.sh GCS_OUT_URI, holding
#   exactly one eval7_receipts_*.tar), e.g. gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201/<arm>.
# Which geometry and slot results count (addendum A3.2): submit_gate_v2_1.sh records numbered attempts per weights sha and
#   kind in logs/gate_v2/reservations_v2_1/sha_<sha16>__<kind>/attempt<N>/LABEL. When that ledger exists, this script reads
#   the attempts in order and uses the first whose verdict is PASS or FAIL; a later attempt counts only when every earlier
#   one is missing or INVALID, so a valid FAIL always stands. geom_label / slot_label (default: label) are used only when
#   no ledger exists for this sha and kind.
# Rules: reports/design_s3_redo_v2_1_gate_addendum.md (A1 geometry; A2 per-family floors vs v1.1 and B0; A3 outcomes;
#   A4.6 counting no-stratum share). Differences from gate_verdict.sh:
#   - geometry: an attempt's gate_v2/<label>/geom_v2_1/, or, only when that is confirmed absent, its v2 gate_v2/<label>/geom/
#     (no Hab90 per-episode values: INVALID, addendum A1.4); v1.1's reference is pinned to its v2.1 re-run
#     gate_v2/v11_9d0dbf45/geom_v2_1/ (job 178441, addendum A1.6); the parent is reported only; compared by geom_compare_v2_1.py.
#     A per-unit file confirmed absent is passed on as missing (INVALID); a listing or download error stops the script.
#   - slot: unchanged rule (slot_compare.py on gate_v2/<label>/slot/); a listing or download error stops the script.
#   - read-out: gate_readout_v2_1.py; B0's R0-dev predictions are required for the QA checks. If the candidate's, v1.1's or
#     B0's predictions cannot be fetched or read, the read-out still decides on T4(iii)/(iv) alone (outcome 2 or PENDING).
#   - a crash in a comparison script leaves that check PENDING and the read-out still runs (addendum A3.2).
# Every invocation downloads into a fresh directory logs/gate_v2/verdict_v2_1_<label>/<UTC time>/ (small files only, no
# weights) and uses only verdicts produced in that invocation. Output: <dir>/verdict.md.
set -euo pipefail
LABEL="${1:?label}"; CSHA="${2:?candidate sha256}"; CAND_R0="${3:?candidate R0-dev eval dir}"
GLABEL="${4:-${LABEL}}"; SLABEL="${5:-${LABEL}}"
[[ "${CSHA}" =~ ^[0-9a-f]{64}$ ]] || { echo "FATAL: candidate sha256 must be 64 hex" >&2; exit 2; }
for l in "${LABEL}" "${GLABEL}" "${SLABEL}"; do [[ "${l}" =~ ^[A-Za-z0-9_]+$ ]] || { echo "FATAL: labels must be [A-Za-z0-9_]+" >&2; exit 2; }; done
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
GV="${WS}/stage/gate_v2"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
B=gs://cmu-gpucloud-jjyeung/spatial_v2
LEDGER="${WS}/logs/gate_v2/reservations_v2_1"
D="${WS}/logs/gate_v2/verdict_v2_1_${LABEL}/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$(dirname "${D}")"
mkdir "${D}"  # fails if another invocation made the same directory
gcs_state() {  # <gcs object> -> prints present | absent | error
  local err rc=0
  err="$("${G}" storage ls "$1" 2>&1 >/dev/null)" || rc=$?
  if [ "${rc}" = 0 ]; then echo present
  elif printf '%s' "${err}" | grep -q 'matched no objects'; then echo absent
  else echo error; fi
}
fetch_preds() {  # <name> <gcs dir> -> prints ${D}/<name>/x/out/merged_preds.jsonl; fails unless exactly one receipts tar exists
  local n="$1" u="$2" t cnt
  t=$("${G}" storage ls "${u%/}/" 2>/dev/null | grep -E '/eval7_receipts_[^/]*\.tar$' || true)
  cnt=$(printf '%s' "${t}" | grep -c . || true)
  [ "${cnt}" = 1 ] || { echo "no single eval7_receipts tar under ${u} (found ${cnt})" >&2; return 1; }
  mkdir -p "${D}/${n}/x"
  "${G}" storage cp "${t}" "${D}/${n}/" >/dev/null 2>&1 || { echo "download failed: ${t}" >&2; return 1; }
  tar -xf "${D}/${n}/$(basename "${t}")" -C "${D}/${n}/x" out/merged_preds.jsonl || { echo "extract failed: ${t}" >&2; return 1; }
  [ -s "${D}/${n}/x/out/merged_preds.jsonl" ] || return 1
  echo "${D}/${n}/x/out/merged_preds.jsonl"
}
fetch_obj() {  # <gcs object> <local path> -> prints the local path if present; nothing if confirmed absent; exit 3 on error
  local st; st=$(gcs_state "$1")
  [ "${st}" = absent ] && return 0
  [ "${st}" = error ] && { echo "LISTING ERROR: $1 (re-run this script)" >&2; return 3; }
  mkdir -p "$(dirname "${D}/$2")"
  "${G}" storage cp "$1" "${D}/$2" >/dev/null 2>&1 && [ -s "${D}/$2" ] || { echo "DOWNLOAD ERROR: $1 (re-run this script)" >&2; return 3; }
  echo "${D}/$2"
}
fetch_geom() {  # <name> <label> <subdirs...> -> prints the local dir, or nothing if no summary exists; exit 3 on error
  local n="$1" l="$2" sub f got; shift 2
  for sub in "$@"; do
    got=$(fetch_obj "${B}/gate_v2/${l}/${sub}/geom_summary.json" "geom_${n}/geom_summary.json") || return 3
    [ -n "${got}" ] || continue
    for f in geom_k1_heldout.json geom_hab90_per_episode.json; do
      got=$(fetch_obj "${B}/gate_v2/${l}/${sub}/${f}" "geom_${n}/${f}") || return 3
      [ -n "${got}" ] || echo "${f} confirmed absent under gate_v2/${l}/${sub}/" >> "${D}/geom_${n}/ABSENT"
    done
    echo "${sub}" > "${D}/geom_${n}/SOURCE"
    echo "${D}/geom_${n}"; return 0
  done
}
attempt_labels() {  # <kind> <fallback label> -> the labels to try, in order
  local k="$1" dflt="$2" dir="${LEDGER}/sha_${CSHA:0:16}__$1" n
  if [ -e "${dir}/attempt1/LABEL" ]; then
    for n in 1 2; do [ -s "${dir}/attempt${n}/LABEL" ] && cat "${dir}/attempt${n}/LABEL"; done
  else echo "${dflt}"; fi
}
verdict_of() { "${PY}" -B -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("verdict"))' "$1" 2>/dev/null || echo UNREADABLE; }
VP=$(fetch_preds v11 "${B}/eval_r0dev_20261201/v11_9d0dbf45" || true)
BP=$(fetch_preds b0 "${B}/eval_r0dev_20261201/b0_prefill32" || true)
PP=$(fetch_preds parent "${B}/eval_r0dev_20261201/s2parent_5529a5a3" || true)
CP=$(fetch_preds candidate "${CAND_R0}" || true)
VG=$(fetch_geom v11 v11_9d0dbf45 geom_v2_1)
PG=$(fetch_geom parent s2parent_5529a5a3 geom_v2_1 geom || true)
VS=$(fetch_obj "${B}/gate_v2/v11_9d0dbf45/slot/slot_summary.json" v11_slot_summary.json)
PS=$(fetch_obj "${B}/gate_v2/s2parent_5529a5a3/slot/slot_summary.json" parent_slot_summary.json || true)
mapfile -t GATT < <(attempt_labels geom "${GLABEL}")
mapfile -t SATT < <(attempt_labels slot "${SLABEL}")
OUT="${D}/verdict.md"
{
  echo "# Gate v2.1 verdict: ${LABEL} ($(TZ=America/New_York date '+%F %T %Z'))"
  echo
  echo "- geometry attempts for sha ${CSHA:0:16}: ${GATT[*]} ($( [ -e "${LEDGER}/sha_${CSHA:0:16}__geom/attempt1" ] && echo 'from the ledger' || echo 'no ledger: label argument'))"
  echo "- slot attempts for sha ${CSHA:0:16}: ${SATT[*]} ($( [ -e "${LEDGER}/sha_${CSHA:0:16}__slot/attempt1" ] && echo 'from the ledger' || echo 'no ledger: label argument'))"
  echo "- rule (addendum A3.2): the first attempt with a PASS or FAIL verdict counts; a later one only after missing or INVALID ones"
  echo
  GVER=""; i=0
  for gl in "${GATT[@]}"; do
    i=$((i + 1))
    CG=$(fetch_geom "cand${i}" "${gl}" geom_v2_1 geom)
    if [ -z "${CG}" ] || [ -z "${VG}" ]; then echo "T4(iii) attempt ${i} (${gl}): PENDING (geometry summary: candidate ${CG:-missing}, v1.1 ${VG:-missing})"; continue; fi
    echo "- geometry attempt ${i} (${gl}): source $(cat "${CG}/SOURCE")/ $( [ -f "${CG}/ABSENT" ] && tr '\n' ';' < "${CG}/ABSENT")"
    "${PY}" -B -I "${GV}/geom_compare_v2_1.py" --candidate-dir "${CG}" --v11-dir "${VG}" ${PG:+--parent-dir "${PG}"} \
      --out "${D}/geom_verdict_attempt${i}.json" || echo "geom_compare_v2_1.py exited non-zero on attempt ${i}"
    v=$([ -s "${D}/geom_verdict_attempt${i}.json" ] && verdict_of "${D}/geom_verdict_attempt${i}.json" || echo MISSING)
    echo "- geometry attempt ${i} (${gl}): ${v}"
    if [ "${v}" = PASS ] || [ "${v}" = FAIL ]; then GVER="${D}/geom_verdict_attempt${i}.json"; break; fi
    [ -z "${GVER}" ] && [ -s "${D}/geom_verdict_attempt${i}.json" ] && cp "${D}/geom_verdict_attempt${i}.json" "${D}/geom_verdict_latest_invalid.json"
  done
  [ -z "${GVER}" ] && [ -s "${D}/geom_verdict_latest_invalid.json" ] && GVER="${D}/geom_verdict_latest_invalid.json"
  echo
  SVER=""; i=0
  for sl in "${SATT[@]}"; do
    i=$((i + 1))
    CS=$(fetch_obj "${B}/gate_v2/${sl}/slot/slot_summary.json" "cand${i}_slot_summary.json")
    if [ -z "${CS}" ] || [ -z "${VS}" ]; then echo "T4(iv) attempt ${i} (${sl}): PENDING (slot summary: candidate ${CS:-missing}, v1.1 ${VS:-missing})"; continue; fi
    "${PY}" -B -I "${GV}/slot_compare.py" --candidate "${CS}" --v11 "${VS}" ${PS:+--parent "${PS}"} --out "${D}/slot_verdict_attempt${i}.json" \
      || echo "slot_compare.py exited non-zero on attempt ${i}"
    v=$([ -s "${D}/slot_verdict_attempt${i}.json" ] && verdict_of "${D}/slot_verdict_attempt${i}.json" || echo MISSING)
    echo "- slot attempt ${i} (${sl}): ${v}"
    if [ "${v}" = PASS ] || [ "${v}" = FAIL ]; then SVER="${D}/slot_verdict_attempt${i}.json"; break; fi
    [ -z "${SVER}" ] && [ -s "${D}/slot_verdict_attempt${i}.json" ] && cp "${D}/slot_verdict_attempt${i}.json" "${D}/slot_verdict_latest_invalid.json"
  done
  [ -z "${SVER}" ] && [ -s "${D}/slot_verdict_latest_invalid.json" ] && SVER="${D}/slot_verdict_latest_invalid.json"
  echo
  VERD=()
  [ -n "${GVER}" ] && VERD+=(--geom-verdict "${GVER}")
  [ -n "${SVER}" ] && VERD+=(--slot-verdict "${SVER}")
  qa_ok=0
  if [ -n "${CP}" ] && [ -n "${VP}" ] && [ -n "${BP}" ]; then
    "${PY}" -B -I "${GV}/gate_readout_v2_1.py" --candidate "${CP}" --candidate-sha "${CSHA}" --candidate-label "${LABEL}" \
      --v11 "${VP}" --b0 "${BP}" ${PP:+--parent "${PP}"} "${VERD[@]}" && qa_ok=1 \
      || echo "gate_readout_v2_1.py stopped on the R0-dev predictions (see above)"
  fi
  if [ "${qa_ok}" = 0 ]; then
    why="R0-dev predictions unusable: candidate $([ -n "${CP}" ] && echo fetched || echo missing), v1.1 $([ -n "${VP}" ] && echo fetched || echo missing), B0 $([ -n "${BP}" ] && echo fetched || echo missing)$([ -n "${CP}" ] && [ -n "${VP}" ] && [ -n "${BP}" ] && echo ', but the read-out stopped on them')"
    "${PY}" -B -I "${GV}/gate_readout_v2_1.py" --no-qa "${why}" --candidate-sha "${CSHA}" --candidate-label "${LABEL}" "${VERD[@]}"
  fi
} 2>&1 | tee "${OUT}"
echo "verdict saved: ${OUT}"
