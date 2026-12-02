#!/usr/bin/env bash
# Build the six-benchmark evaluation of the Stage-3 candidate v1.2b (zero tools) from this morning's R0-dev reference arm
# stage/r0dev_eval/l3/v11_9d0dbf45_{dry,submit}.sh (helper fd431f55 inline, the helper v1.1's six-benchmark job 178317 used),
# with the settings of v1.1's six-benchmark job 178317 (logs/s3_v11_final_eval6_submit.txt):
#   BENCHMARKS=vsi5130,revsi999,vsti450,dsi,egoexo4d_2ab,dev_twins (8,865 items), MAX_NEW_TOKENS=32, NUM_SHARDS=1,
#   code tar gs://.../stage2_data_v1/spatial_v2_code_s3_v11.tar.zst (sha256 159e269e...ef0b; the eval_qa default 178317 used),
#   no extra code tar, general/general_qos, 1 GPU, 16 CPU, 256G, 12:00:00, --no-requeue.
# Changed from the reference arm: header comments, RUN_ID, bundle URI, bundle hash, BENCHMARKS, GCS_CODE_TAR, GCS_OUT_URI,
#   GCS_LIVE_LOG_URI, job name (a15_v12b_ev6), --time (02:00:00 -> 12:00:00, also in the dry run's --test-only), squeue grep,
#   DRYRUN_CHECK tag. Nothing else; the script refuses any other difference.
#   bash make_eval6_v12b.sh <bundle_gcs_uri ending /consolidated_bundle> <64-hex weights_sha256>
# Writes stage/s3_v12b_launch/eval6/eval6_v12b_<sha8>_{dry,submit}.sh and .diff files. It never runs anything on Orchard.
set -euo pipefail
URI="${1:?bundle uri}"; SHA="${2:?weights sha256}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
REF="${WS}/stage/r0dev_eval/l3"; D="${EVAL6_DIR:-${WS}/stage/s3_v12b_launch/eval6}"   # EVAL6_DIR: test output only
V11_URI="gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/consolidated_bundle"
V11_SHA=9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad
R0_TAR="gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11_r0dev.tar.zst"
BENCH_TAR="gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst"
[[ "${SHA}" =~ ^[0-9a-f]{64}$ ]] || { echo "FATAL: sha256 must be 64 hex" >&2; exit 2; }
[[ "${URI}" =~ ^gs://cmu-gpucloud-jjyeung/spatial_v2/[A-Za-z0-9_]+/consolidated_bundle$ ]] || { echo "FATAL: bad bundle uri ${URI}" >&2; exit 2; }
[ "${URI}" != "${V11_URI}" ] && [[ "${URI}" != *s2_v1* ]] || { echo "FATAL: ${URI} is v1.1 or a Stage-2 bundle" >&2; exit 2; }
[ "${SHA}" != "${V11_SHA}" ] || { echo "FATAL: hash is v1.1" >&2; exit 2; }
S8="${SHA:0:8}"; ARM="v12b_${S8}"; RUN="s3_v12b_${S8}_eval6"
OUT="gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/${RUN}"
LIVE="gs://cmu-gpucloud-jjyeung/orchard_live_logs/${RUN}"
mkdir -p "${D}"
for k in dry submit; do
  src="${REF}/v11_9d0dbf45_${k}.sh"; dst="${D}/eval6_${ARM}_${k}.sh"
  [ -e "${dst}" ] && { echo "FATAL: ${dst} exists; not replacing it" >&2; exit 2; }
  sed -e "s#${V11_URI}#${URI}#g" \
      -e "s#${V11_SHA}#${SHA}#g" \
      -e "s#RUN_ID=\"r0dev_v11_9d0dbf45_20261201\"#RUN_ID=\"${RUN}\"#" \
      -e "s#BENCHMARKS=\"r0_dev\"#BENCHMARKS=\"vsi5130,revsi999,vsti450,dsi,egoexo4d_2ab,dev_twins\"#" \
      -e "s#GCS_CODE_TAR=\"${R0_TAR}\"#GCS_CODE_TAR=\"${BENCH_TAR}\"#" \
      -e "s#GCS_OUT_URI=\"gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201/v11_9d0dbf45\"#GCS_OUT_URI=\"${OUT}\"#" \
      -e "s#GCS_LIVE_LOG_URI=\"gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201/live_logs/v11_9d0dbf45\"#GCS_LIVE_LOG_URI=\"${LIVE}\"#" \
      -e "s#a15_r0_v11#a15_v12b_ev6#g" \
      -e "s#--time=02:00:00#--time=12:00:00#g" \
      -e "s#L3 arm v11_9d0dbf45#six-benchmark evaluation ${RUN} (Stage-3 candidate v1.2b; settings of v1.1 job 178317)#g" \
      -e "s#Run: timeout 120 ssh orchard 'bash -s' < v11_9d0dbf45_${k}.sh#Run: timeout 120 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < eval6_${ARM}_${k}.sh#" \
      -e "s#DRYRUN_CHECK PASS v11_9d0dbf45#DRYRUN_CHECK PASS eval6_${ARM}#; s#DRYRUN_CHECK FAIL v11_9d0dbf45#DRYRUN_CHECK FAIL eval6_${ARM}#" \
      "${src}" > "${dst}"
  bash -n "${dst}"
  [ "$(wc -l < "${src}")" = "$(wc -l < "${dst}")" ] || { echo "FATAL: line count changed in ${dst}" >&2; exit 2; }
  grep -q 'v11_9d0dbf45\|s3_v11_final\|r0_dev\|_r0dev\.tar' "${dst}" && { echo "FATAL: a v1.1 / R0-dev reference survived in ${dst}:"; grep -n 'v11_9d0dbf45\|s3_v11_final\|r0_dev\|_r0dev\.tar' "${dst}"; exit 2; } >&2
  diff "${src}" "${dst}" > "${D}/eval6_${ARM}_${k}.diff" || true
  bad=$(diff "${src}" "${dst}" | grep '^>' | grep -v -E '^> # (DRY RUN|SUBMIT) |RUN_ID=|GCS_BUNDLE_URI=|EXPECTED_BUNDLE_SHA256=|BENCHMARKS=|GCS_CODE_TAR=|GCS_OUT_URI=|GCS_LIVE_LOG_URI=|SBATCH_EXTRA=|^> echo "== test-only"; sbatch --test-only |squeue -u jjyeung -h -o "%i %j %P %q %T %l %b %R" \| grep a15_v12b_ev6|DRYRUN_CHECK (PASS|FAIL)' || true)
  [ -z "${bad}" ] || { echo "FATAL: unexpected change in ${dst}:"; echo "${bad}"; exit 2; } >&2
  echo "wrote ${dst} ($(grep -c '^>' "${D}/eval6_${ARM}_${k}.diff") changed lines; diff ${D}/eval6_${ARM}_${k}.diff)"
done
echo "output prefix ${OUT}/  live log ${LIVE}/"
