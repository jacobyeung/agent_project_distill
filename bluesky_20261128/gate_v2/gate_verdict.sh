#!/usr/bin/env bash
# Full T3/T4 verdict for one candidate, from results already on GCS (run on Trinity; CPU; about 1 minute).
#   bash gate_verdict.sh <label> <candidate_r0dev_eval_gcs_dir>
# <candidate_r0dev_eval_gcs_dir>: the candidate's R0-dev evaluation output (orchard_eval_qa_launch.sh GCS_OUT_URI, holding
#   eval7_receipts_*.tar), e.g. gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201/<arm>.
# Reads gate_v2/<label>/{geom,slot}/ and the references gate_v2/{v11_9d0dbf45,s2parent_5529a5a3}/{geom,slot}/ plus the
# references' R0-dev predictions (eval_r0dev_20261201/{v11_9d0dbf45,s2parent_5529a5a3,b0_prefill32}). Downloads small
# files only (no weights) into logs/gate_v2/verdict_<label>/ (--no-clobber) and writes verdict_<label>.md there.
set -uo pipefail
LABEL="${1:?label}"; CAND_R0="${2:?candidate R0-dev eval dir}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
GV="${WS}/stage/gate_v2"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
B=gs://cmu-gpucloud-jjyeung/spatial_v2
D="${WS}/logs/gate_v2/verdict_${LABEL}"; mkdir -p "${D}"
fetch_preds() {  # <name> <gcs dir> -> ${D}/<name>/x/out/merged_preds.jsonl
  local n="$1" u="$2" t
  mkdir -p "${D}/${n}/x"
  if [ ! -s "${D}/${n}/x/out/merged_preds.jsonl" ]; then
    t=$("${G}" storage ls "${u%/}/" 2>/dev/null | grep -E '/eval7_receipts_[^/]*\.tar$' | head -n 1)
    [ -n "${t}" ] || { echo "no eval7_receipts tar under ${u}" >&2; return 1; }
    "${G}" storage cp --no-clobber "${t}" "${D}/${n}/" >/dev/null 2>&1
    tar -xf "${D}/${n}/$(basename "${t}")" -C "${D}/${n}/x" out/merged_preds.jsonl
  fi
  echo "${D}/${n}/x/out/merged_preds.jsonl"
}
fetch_small() {  # <gcs object> <local name>
  [ -s "${D}/$2" ] || "${G}" storage cp --no-clobber "$1" "${D}/$2" >/dev/null 2>&1 || true
  [ -s "${D}/$2" ] && echo "${D}/$2"
}
CP=$(fetch_preds candidate "${CAND_R0}") || exit 1
VP=$(fetch_preds v11 "${B}/eval_r0dev_20261201/v11_9d0dbf45") || exit 1
PP=$(fetch_preds parent "${B}/eval_r0dev_20261201/s2parent_5529a5a3") || PP=""
BP=$(fetch_preds b0 "${B}/eval_r0dev_20261201/b0_prefill32") || BP=""
CG=$(fetch_small "${B}/gate_v2/${LABEL}/geom/geom_summary.json" cand_geom_summary.json)
VG=$(fetch_small "${B}/gate_v2/v11_9d0dbf45/geom/geom_summary.json" v11_geom_summary.json)
PG=$(fetch_small "${B}/gate_v2/s2parent_5529a5a3/geom/geom_summary.json" parent_geom_summary.json)
CS=$(fetch_small "${B}/gate_v2/${LABEL}/slot/slot_summary.json" cand_slot_summary.json)
VS=$(fetch_small "${B}/gate_v2/v11_9d0dbf45/slot/slot_summary.json" v11_slot_summary.json)
PS=$(fetch_small "${B}/gate_v2/s2parent_5529a5a3/slot/slot_summary.json" parent_slot_summary.json)
OUT="${D}/verdict_${LABEL}_$(date -u +%Y%m%dT%H%M%SZ).md"
{
  if [ -n "${CG}" ] && [ -n "${VG}" ]; then
    "${PY}" -B -I "${GV}/geom_compare.py" --candidate "${CG}" --v11 "${VG}" ${PG:+--parent "${PG}"} --out "${D}/geom_verdict.json"
  else echo "T4(iii): PENDING (geom summaries: candidate ${CG:-missing}, v1.1 ${VG:-missing})"; fi
  echo
  if [ -n "${CS}" ] && [ -n "${VS}" ]; then
    "${PY}" -B -I "${GV}/slot_compare.py" --candidate "${CS}" --v11 "${VS}" ${PS:+--parent "${PS}"} --out "${D}/slot_verdict.json"
  else echo "T4(iv): PENDING (slot summaries: candidate ${CS:-missing}, v1.1 ${VS:-missing})"; fi
  echo
  "${PY}" -B -I "${GV}/gate_readout_v2.py" --candidate "${CP}" --candidate-label "${LABEL}" --v11 "${VP}" \
    ${PP:+--parent "${PP}"} ${BP:+--b0 "${BP}"} \
    $([ -s "${D}/geom_verdict.json" ] && echo --geom-verdict "${D}/geom_verdict.json") \
    $([ -s "${D}/slot_verdict.json" ] && echo --slot-verdict "${D}/slot_verdict.json")
} 2>&1 | tee "${OUT}"
echo "verdict saved: ${OUT}"
