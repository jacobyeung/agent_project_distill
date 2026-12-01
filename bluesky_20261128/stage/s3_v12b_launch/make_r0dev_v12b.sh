#!/usr/bin/env bash
# Build the R0-dev evaluation scripts for the Stage-3 candidate v1.2b from this morning's reference arm v11_9d0dbf45
# (stage/r0dev_eval/l3/v11_9d0dbf45_{dry,submit}.sh), changing ONLY the bundle URI, its hash, the run id, the output and
# live-log prefixes and the job name. Same code tar (spatial_v2_code_s3_v11_r0dev.tar.zst), MAX_NEW_TOKENS=32, NUM_SHARDS=1,
# BENCHMARKS=r0_dev, general partition, 1 GPU, 16 CPU, 256G, 02:00:00, --no-requeue, helper fd431f55 inline.
#   bash make_r0dev_v12b.sh <bundle_gcs_uri ending /consolidated_bundle> <64-hex weights_sha256> [standin]
# Writes stage/s3_v12b_launch/r0dev_v12b_<sha8>_{dry,submit}.sh and r0dev_v12b_<sha8>.diff (diff against the reference arm).
# Without "standin" it refuses the v1.1 bundle, the v1.1 hash and the old Stage-2 parent. It never runs anything on Orchard.
#   dry run : timeout 120 ssh orchard 'bash -s' < r0dev_v12b_<sha8>_dry.sh      (self-checking; prints DRYRUN_CHECK PASS|FAIL)
#   submit  : timeout 120 ssh orchard 'bash -s' < r0dev_v12b_<sha8>_submit.sh   (ONE real submission; never for a stand-in)
set -euo pipefail
URI="${1:?bundle uri}"; SHA="${2:?weights sha256}"; MODE="${3:-real}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
REF="${WS}/stage/r0dev_eval/l3"; D="${WS}/stage/s3_v12b_launch"
V11_URI="gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/consolidated_bundle"
V11_SHA=9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad
[[ "${SHA}" =~ ^[0-9a-f]{64}$ ]] || { echo "FATAL: sha256 must be 64 hex" >&2; exit 2; }
[[ "${URI}" =~ ^gs://cmu-gpucloud-jjyeung/spatial_v2/[A-Za-z0-9_]+/consolidated_bundle$ ]] || { echo "FATAL: bad bundle uri ${URI}" >&2; exit 2; }
if [ "${MODE}" != standin ]; then
  [ "${URI}" != "${V11_URI}" ] && [[ "${URI}" != *s2_v1* ]] || { echo "FATAL: ${URI} is a v1.1 or Stage-2 bundle, not the Stage-3 candidate" >&2; exit 2; }
  [ "${SHA}" != "${V11_SHA}" ] && [ "${SHA}" != 5529a5a3cf663e956210cb0927dbcc86b27595812e64df3537e83b9716f07385 ] || { echo "FATAL: hash is v1.1 or the old parent" >&2; exit 2; }
fi
S8="${SHA:0:8}"; ARM="v12b_${S8}"
KINDS="dry submit"; [ "${MODE}" = standin ] && { KINDS="dry"; ARM="standin_${S8}"; }   # a stand-in never gets a submit script
for k in ${KINDS}; do
  src="${REF}/v11_9d0dbf45_${k}.sh"; dst="${D}/r0dev_${ARM}_${k}.sh"
  [ -e "${dst}" ] && { echo "FATAL: ${dst} exists; not replacing it" >&2; exit 2; }
  sed -e "s#${V11_URI}#${URI}#g" \
      -e "s#${V11_SHA}#${SHA}#g" \
      -e "s#r0dev_v11_9d0dbf45_20261201#r0dev_${ARM}_20261201#g" \
      -e "s#eval_r0dev_20261201/v11_9d0dbf45#eval_r0dev_20261201/${ARM}#g" \
      -e "s#eval_r0dev_20261201/live_logs/v11_9d0dbf45#eval_r0dev_20261201/live_logs/${ARM}#g" \
      -e "s#a15_r0_v11#a15_r0_v12b#g" \
      -e "s#L3 arm v11_9d0dbf45#arm ${ARM} (Stage-3 candidate v1.2b)#g" \
      -e "s#v11_9d0dbf45#${ARM}#g" \
      "${src}" > "${dst}"
  bash -n "${dst}"
  # The only lines that may differ from the reference arm: header, RUN_ID, bundle URI, hash, out, live log, job name, squeue grep, PASS/FAIL tag.
  n=$(diff "${src}" "${dst}" | grep -c '^>' || true)
  [ "$(wc -l < "${src}")" = "$(wc -l < "${dst}")" ] || { echo "FATAL: line count changed in ${dst}" >&2; exit 2; }
  diff "${src}" "${dst}" > "${D}/r0dev_${ARM}_${k}.diff" || true
  bad=$(diff "${src}" "${dst}" | grep '^>' | grep -v -E 'RUN_ID=|GCS_BUNDLE_URI=|EXPECTED_BUNDLE_SHA256=|GCS_OUT_URI=|GCS_LIVE_LOG_URI=|SBATCH_EXTRA=|^> # (DRY RUN|SUBMIT) |squeue -u jjyeung -h -o "%i %j %P %q %T %l %b %R" \| grep a15_r0_v12b|DRYRUN_CHECK (PASS|FAIL)' || true)
  [ -z "${bad}" ] || { echo "FATAL: unexpected change in ${dst}:"; echo "${bad}"; exit 2; } >&2
  echo "wrote ${dst} (${n} changed lines; diff ${D}/r0dev_${ARM}_${k}.diff)"
done
echo "output prefix gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201/${ARM}/  live log .../eval_r0dev_20261201/live_logs/${ARM}/"
