#!/usr/bin/env bash
# B1' submission helper. Runs on the Orchard login node and writes nothing there:
#   dry run : ssh orchard 'B1P_JOB=<proof|smoke|full> MODE=dry bash -s'    < submit_b1prime.sh   (never submits)
#   submit  : ssh orchard 'B1P_JOB=<proof|smoke|full> MODE=submit bash -s' < submit_b1prime.sh   (ONE job)
# Pattern of spatial_v2/orchard_submit_gcs.sh: sbatch --wrap with a base64 bootstrap that copies the read-only gcloud
# config to node-local /tmp, fetches both code tars from GCS, checks each against its .sha256 sidecar AND the hash
# pinned here, extracts them and execs b1prime/job_body.sh. Slurm stdout/stderr go to node-local /tmp; the live log
# goes to GCS. Optional overrides (env): PARTITION, QOS, TIME, RUN_TAG, LM_LR (B1'-hi: 1e-5), RESUME_PHASE1_URI, HOLD=1.
set -euo pipefail
MODE="${MODE:-dry}"
JOB="${B1P_JOB:?set B1P_JOB=proof|smoke|full}"
BUCKET="gs://cmu-gpucloud-jjyeung"
B1P_CODE_URI="${BUCKET}/spatial_v2/b1prime_v1/code/b1prime_code_v2.tar.zst"
B1P_CODE_SHA256="aacd3089fc1e2769f702eb30dc22ea314ddd36b1696c9ff3987cf1bdffe51532"
S3_CODE_URI="${BUCKET}/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst"
S3_CODE_SHA256="159e269ea92bfb5940f50d97210cb3a9f966d334e0dfffce0a9dd7912324ef0b"
# Schedule pins from the CPU proof (phase-1, phase-2 schedule_p*.jsonl sha256); the training jobs refuse to start
# if the rebuilt schedules differ.
EXPECT_SCHEDULE_SHA256="10927ee780d42922b18b925adf7e94f3086f0b11a99d7f0a788929b676a9d4a9,edaab34a2ea88c0be1dd7092cd64f8fd1eb68b3efa627d64b7751a797e3f3e56"

unset GCS_OUT_URI GCS_LIVE_LOG_URI RUN_ID NGPUS NUM_WORKERS SMOKE_SCOPE SMOKE_ROWS SMOKE_STEPS SMOKE_LR TIMING_PASSES \
  RELOAD_ROWS ALLOW_NONEMPTY_OUT OMP_NUM_THREADS PYTHONPATH W
LM_LR="${LM_LR:-}"
RESUME_PHASE1_URI="${RESUME_PHASE1_URI:-}"
case "${JOB}" in
  proof)
    RUN_ID="b1prime_v1_proof"
    GCS_OUT_URI="${BUCKET}/spatial_v2/b1prime_v1/proof"
    GCS_LIVE_LOG_URI="${BUCKET}/orchard_live_logs/b1prime_v1/proof"
    RES=(--partition="${PARTITION:-preempt}" --qos="${QOS:-preempt_qos}" --account=mt01 --nodes=1 --ntasks=1
         --cpus-per-task=16 --mem=96G --time="${TIME:-00:30:00}" --no-requeue)
    ;;
  smoke)
    RUN_ID="b1prime_v1_smoke${RUN_TAG:+_${RUN_TAG}}"
    GCS_OUT_URI="${BUCKET}/spatial_v2/b1prime_v1/smoke${RUN_TAG:+_${RUN_TAG}}"
    GCS_LIVE_LOG_URI="${BUCKET}/orchard_live_logs/b1prime_v1/smoke${RUN_TAG:+_${RUN_TAG}}"
    NGPUS=1
    RES=(--partition="${PARTITION:-general}" --qos="${QOS:-general_qos}" --account=mt01 --nodes=1 --ntasks=1
         --gres=gpu:1 --cpus-per-task=16 --mem=192G --time="${TIME:-02:00:00}" --no-requeue)
    ;;
  full)
    LRTAG="lr${LM_LR:-2e-6}"
    RUN_ID="b1prime_v1_full_${LRTAG}${RUN_TAG:+_${RUN_TAG}}"
    GCS_OUT_URI="${BUCKET}/spatial_v2/b1prime_v1/full_${LRTAG}${RUN_TAG:+_${RUN_TAG}}"
    GCS_LIVE_LOG_URI="${BUCKET}/orchard_live_logs/b1prime_v1/full_${LRTAG}${RUN_TAG:+_${RUN_TAG}}"
    NGPUS=4
    RES=(--partition="${PARTITION:-advanced}" --qos="${QOS:-adv_4gpu_qos}" --nodes=1 --ntasks=1
         --gpus-per-node=4 --cpus-per-task=32 --mem=512G --time="${TIME:-10:00:00}" --no-requeue)
    ;;
  *) echo "FATAL: B1P_JOB must be proof, smoke or full" >&2; exit 2;;
esac
[ "${HOLD:-0}" = "1" ] && RES+=(--hold)
export B1P_JOB="${JOB}" RUN_ID GCS_OUT_URI GCS_LIVE_LOG_URI B1P_CODE_URI B1P_CODE_SHA256 S3_CODE_URI S3_CODE_SHA256 \
  EXPECT_SCHEDULE_SHA256 LM_LR RESUME_PHASE1_URI
[ "${JOB}" = "proof" ] || export NGPUS

read -r -d '' BOOT <<'BOOT_EOF' || true
set -euo pipefail
export W="/tmp/b1p_${SLURM_JOB_ID}"
mkdir -p "${W}/stage" "${W}/code" "${W}/gcloud_cfg"
export CLOUDSDK_CONFIG="${W}/gcloud_cfg"
cp -r /project/community/jjyeung/gcloud/. "${CLOUDSDK_CONFIG}/"
fetch_verify() {
  local uri="$1" pin="$2" base want got
  base="$(basename "${uri}")"
  gcloud storage cp "${uri}" "${W}/stage/${base}"
  gcloud storage cp "${uri}.sha256" "${W}/stage/${base}.sha256"
  want="$(awk '{print $1}' "${W}/stage/${base}.sha256")"
  got="$(sha256sum "${W}/stage/${base}" | awk '{print $1}')"
  echo "[b1p_boot] ${base} sha256=${got} sidecar=${want} pinned=${pin}"
  [ "${got}" = "${want}" ] && [ "${got}" = "${pin}" ] || { echo "FATAL: code tar hash mismatch ${uri}" >&2; exit 1; }
  zstd -dc "${W}/stage/${base}" | tar -x -C "${W}/code"
}
fetch_verify "${S3_CODE_URI}" "${S3_CODE_SHA256}"
fetch_verify "${B1P_CODE_URI}" "${B1P_CODE_SHA256}"
exec bash "${W}/code/b1prime/job_body.sh"
BOOT_EOF
B64="$(printf '%s\n' "${BOOT}" | base64 -w0)"
WRAP="echo ${B64} | base64 -d > /tmp/b1p_boot_\${SLURM_JOB_ID}.sh; exec bash /tmp/b1p_boot_\${SLURM_JOB_ID}.sh"
CMD=(sbatch --parsable --job-name="a15_b1p_${JOB}" "${RES[@]}"
     --output="/tmp/a15_b1p_${JOB}_%j.out" --error="/tmp/a15_b1p_${JOB}_%j.err" --export=ALL --wrap "${WRAP}")

case "${MODE}" in
  dry)
    printf 'DRY RUN (not submitted):\n'
    printf '  %q' "${CMD[@]:0:${#CMD[@]}-2}"; printf ' --wrap <%d-byte wrap>\n' "${#WRAP}"
    echo "  env: B1P_JOB=${JOB} RUN_ID=${RUN_ID} GCS_OUT_URI=${GCS_OUT_URI} GCS_LIVE_LOG_URI=${GCS_LIVE_LOG_URI} NGPUS=${NGPUS:-0} LM_LR=${LM_LR:-default} RESUME_PHASE1_URI=${RESUME_PHASE1_URI:-none}"
    echo "  code: ${B1P_CODE_URI} sha256=${B1P_CODE_SHA256}; ${S3_CODE_URI} sha256=${S3_CODE_SHA256}"
    echo "  schedule pins: ${EXPECT_SCHEDULE_SHA256}"
    case "${B1P_CODE_SHA256}${EXPECT_SCHEDULE_SHA256}" in *__*) echo "  NOTE: placeholder(s) unfilled; submit mode refuses";; esac
    # Slurm validates the request without creating a job.
    { "${CMD[@]:0:${#CMD[@]}-2}" --test-only --wrap "${WRAP}" 2>&1 || true; } | tail -2 | sed 's/^/  test-only: /'
    ;;
  submit)
    [[ "${B1P_CODE_SHA256}" =~ ^[0-9a-f]{64}$ ]] || { echo "FATAL: B1P_CODE_SHA256 placeholder not filled" >&2; exit 2; }
    if [ "${JOB}" != "proof" ]; then
      [[ "${EXPECT_SCHEDULE_SHA256}" =~ ^[0-9a-f]{64},[0-9a-f]{64}$ ]] || { echo "FATAL: schedule pins not filled" >&2; exit 2; }
    fi
    JID=$("${CMD[@]}")
    echo "SUBMITTED ${JID} job=${JOB} run=${RUN_ID} out=${GCS_OUT_URI} live=${GCS_LIVE_LOG_URI} at $(date -u +%FT%TZ)"
    squeue -j "${JID}" -h -o '%i %P %j %T %M %R' || true
    ;;
  *) echo "FATAL: MODE must be dry or submit" >&2; exit 2;;
esac
