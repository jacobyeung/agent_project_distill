#!/usr/bin/env bash
# L3 read-out (not run by the lane; run once the feeder writes FEEDER_DONE, or any time for a partial table):
#   bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r0dev_eval/l3/readout.sh
# Downloads each arm's small result files (merged_receipt.json, merged_tables.md, the eval7_receipts tar, a few MB)
# into logs/r0dev_refs/<arm>/, unpacks the tar into <arm>/x/, and prints the R0-dev table, the T3 statistics and
# the F1 comparison (readout.py). Output also saved to logs/r0dev_refs/readout_<time>.md. No deletions; no clobbering.
set -uo pipefail
W=/scratch/jjyeung/orch_home_distill/bluesky_20261128
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
R=${W}/logs/r0dev_refs
OUTB=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201
F1URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/debug_s3_qa_gap/f1_b1_prefill_slice_v1
mkdir -p "${R}"
[ -e "${R}/r0_dev.jsonl" ] || cp "${W}/stage/r0dev_eval/out/r0_dev.jsonl" "${R}/r0_dev.jsonl"
for arm in b0_prefill32 v11_9d0dbf45 s2parent_5529a5a3 b1_free256 b1_prefill32 f1_b1_prefill_slice; do
  if [ "${arm}" = f1_b1_prefill_slice ]; then uri=${F1URI}; else uri=${OUTB}/${arm}; fi
  d=${R}/${arm}
  if [ -s "${d}/x/out/merged_preds.jsonl" ]; then echo "[readout] ${arm}: already downloaded"; continue; fi
  objs=$("${G}" storage ls "${uri}/" 2>/dev/null | grep -E '/(merged_receipt\.json|merged_tables\.md|eval7_receipts_[^/]*\.tar)$')
  if [ -z "${objs}" ]; then echo "[readout] ${arm}: no results at ${uri}/ yet"; continue; fi
  mkdir -p "${d}/x"
  # shellcheck disable=SC2086
  "${G}" storage cp --no-clobber ${objs} "${d}/" >/dev/null 2>&1 || echo "[readout] ${arm}: download error"
  t=$(ls "${d}"/eval7_receipts_*.tar 2>/dev/null | head -1)
  if [ -n "${t}" ]; then tar -xf "${t}" -C "${d}/x" out/merged_preds.jsonl out/merged_receipt.json; fi
  echo "[readout] ${arm}: $(ls "${d}" | tr '\n' ' ')"
done
python3 -B -I "${W}/stage/r0dev_eval/l3/readout.py" "${R}" "${W}/stage/debug_s3_qa_gap/g1/slice_qids.json" \
  "${W}/logs/b1_m544_eval6/receipts_tar/out/merged_preds.jsonl" \
  "${W}/logs/eval_sameenv_b1_6bench/results/tar_x/out/merged_preds.jsonl" | tee "${R}/readout_$(date +%Y%m%dT%H%M%S).md"
