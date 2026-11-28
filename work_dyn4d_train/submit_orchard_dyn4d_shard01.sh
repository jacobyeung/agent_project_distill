#!/usr/bin/env bash
#SBATCH --account=mt01
#SBATCH --partition=general
#SBATCH --qos=general_qos
#SBATCH --job-name=a15_cot_ap4d11
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=2
#SBATCH --mem=64G
#SBATCH --time=03:00:00
#SBATCH --no-requeue
#SBATCH --signal=B:USR1@300
#SBATCH --output=/project/community/jjyeung/spv2_dyn4d_s1/logs/%x_%j.out
#SBATCH --error=/project/community/jjyeung/spv2_dyn4d_s1/logs/%x_%j.err
#
# Spatial-V2 Stage-2 Clean Train-Only Dynamic 4D Teacher Extraction (Shard 01: 300 clips)
# - Runs on Orchard `general` (1x H100) ONLY. Never touches `advanced`.
# - Stages all weights, caches, inputs, and active outputs on node-local 6 TB /tmp (>=250 GiB free).
# - Streams finished validated `.tar.zst` 32f Point4D stores to GCS:
#     gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard01/

set -euo pipefail

JOB_ROOT="/project/community/jjyeung/spv2_dyn4d_s1"
DYN4D_ROOT="/project/community/jjyeung/newbench_dyn4d"
PYTHON_BIN="/project/community/jjyeung/latency/envs/fit/bin/python"
export CLOUDSDK_CONFIG="/project/community/jjyeung/gcloud"

GCS_BUCKET="gs://cmu-gpucloud-jjyeung"
GCS_INPUT_TAR="${GCS_BUCKET}/spatial_v2/dyn4d_inputs_v1/shard01_inputs.tar"
GCS_OUT_DIR="${GCS_BUCKET}/spatial_v2/dyn4d_teachers_v1/shard01"
SHA_POINT4D="dacdabdd8678da9f247f6ac51aefcd1771a94af4b677166a5683b6971c4950cb"
SHA_MAP="981f060c64664dff3272b5f5a823d350abe71a2f144444db4cfc325f3ed5a3a0"
SHA_INPUT_TAR="240b0bb06aa5816053b1cba117ce858a11c6ca1d5e484740f6eaca35815bc5d3"

WORK_TMP="/tmp/jjyeung_spv2_dyn4d_s1_${SLURM_JOB_ID:-local}"
mkdir -p "${WORK_TMP}/weights/mapanything" "${WORK_TMP}/inputs" "${WORK_TMP}/out" "${WORK_TMP}/cache"

export PYTHONDONTWRITEBYTECODE=1
export PYTHONNOUSERSITE=1
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export XDG_CACHE_HOME="${WORK_TMP}/cache/xdg"
export HF_HOME="${WORK_TMP}/cache/hf"
export TORCH_HOME="${WORK_TMP}/cache/torch"
export TRITON_CACHE_DIR="${WORK_TMP}/cache/triton"
export MPLCONFIGDIR="${WORK_TMP}/cache/mpl"
export OMP_NUM_THREADS=2
export OPENBLAS_NUM_THREADS=1
export MKL_NUM_THREADS=1
export CUDA_DEVICE_ORDER=PCI_BUS_ID

PROGRESS_LOG="${JOB_ROOT}/logs/progress_${SLURM_JOB_ID:-local}.jsonl"
: > "${PROGRESS_LOG}"

echo "$(date -u +%FT%TZ) START job=${SLURM_JOB_ID:-local} host=$(hostname) gpus=${CUDA_VISIBLE_DEVICES:-unset}"
df -h /tmp
nvidia-smi --query-gpu=index,uuid,name,memory.total --format=csv,noheader

# Verify >=250 GiB free on /tmp
AVAIL_KB=$(df -k /tmp | awk 'NR==2 {print $4}')
echo "TMP_AVAIL_GIB=$((AVAIL_KB / 1048576))"
if [ "${AVAIL_KB}" -lt 262144000 ]; then
  echo "ERROR: /tmp has less than 250 GiB free!" >&2
  exit 3
fi

# 1. Stage verified plaintext Point4D & MapAnything weights into local /tmp (zero /project write)
echo "$(date -u +%FT%TZ) Staging weights to ${WORK_TMP}/weights..."
cp "${DYN4D_ROOT}/weights/point4d/point4d_final.pt" "${WORK_TMP}/weights/point4d_final.pt"
ls -la "${WORK_TMP}/weights/point4d_final.pt"
ACTUAL_P4D=$(sha256sum "${WORK_TMP}/weights/point4d_final.pt" | awk '{print $1}')
echo "POINT4D_SHA256 actual=${ACTUAL_P4D} expected=${SHA_POINT4D}"
test "${ACTUAL_P4D}" = "${SHA_POINT4D}"

cp "${DYN4D_ROOT}/weights/mapanything/config.json" "${WORK_TMP}/weights/mapanything/config.json"
cp "${DYN4D_ROOT}/weights/mapanything/model.safetensors" "${WORK_TMP}/weights/mapanything/model.safetensors"
ACTUAL_MAP=$(sha256sum "${WORK_TMP}/weights/mapanything/model.safetensors" | awk '{print $1}')
echo "MAPANYTHING_SHA256 actual=${ACTUAL_MAP} expected=${SHA_MAP}"
test "${ACTUAL_MAP}" = "${SHA_MAP}"

# 2. Pull audited clean train-only input shard from GCS to /tmp
echo "$(date -u +%FT%TZ) Pulling clean train inputs from ${GCS_INPUT_TAR}..."
gcloud storage cp "${GCS_INPUT_TAR}" "${WORK_TMP}/shard01_inputs.tar"
echo "${SHA_INPUT_TAR}  ${WORK_TMP}/shard01_inputs.tar" | sha256sum --check --strict
tar -xf "${WORK_TMP}/shard01_inputs.tar" -C "${WORK_TMP}/inputs"

# Upload helper on exit (packs whatever completed cleanly so zero GPU work is ever lost)
upload_outputs() {
  local rc=$?
  set +e
  echo "$(date -u +%FT%TZ) Finalizing and streaming shard01 to ${GCS_OUT_DIR}/ (exit_rc=${rc})..."
  if [ -f "${WORK_TMP}/out/SHARD_SUMMARY.json" ]; then
    cp "${WORK_TMP}/out/SHARD_SUMMARY.json" "${JOB_ROOT}/logs/SHARD_SUMMARY_${SLURM_JOB_ID:-local}.json"
    gcloud storage cp "${WORK_TMP}/out/SHARD_SUMMARY.json" "${GCS_OUT_DIR}/SHARD_SUMMARY.json"
    gcloud storage cp "${PROGRESS_LOG}" "${GCS_OUT_DIR}/progress_${SLURM_JOB_ID:-local}.jsonl"
    ARCHIVE="${WORK_TMP}/shard01_point4d_32f.tar.zst"
    tar --zstd -cf "${ARCHIVE}" -C "${WORK_TMP}/out" .
    sha256sum "${ARCHIVE}" > "${WORK_TMP}/shard01_point4d_32f.tar.zst.sha256"
    ls -lh "${ARCHIVE}"
    gcloud storage cp "${ARCHIVE}" "${WORK_TMP}/shard01_point4d_32f.tar.zst.sha256" "${GCS_OUT_DIR}/"
    echo "$(date -u +%FT%TZ) GCS_UPLOAD_COMPLETE ${GCS_OUT_DIR}/shard01_point4d_32f.tar.zst"
  fi
}
trap upload_outputs EXIT

# 3. Run Point4D + MapAnything + Gravity extraction with inline schema validation
child=""
trap 'if [ -n "$child" ]; then kill -USR1 "$child" 2>/dev/null || true; fi' USR1
set +e
"${PYTHON_BIN}" -u -B "${JOB_ROOT}/extract_dyn4d_train_shard.py" \
  --dyn4d-root "${DYN4D_ROOT}" \
  --weights-dir "${WORK_TMP}/weights" \
  --inputs-dir "${WORK_TMP}/inputs" \
  --output-dir "${WORK_TMP}/out" \
  --progress-log "${PROGRESS_LOG}" \
  --shard-name "shard01" \
  --order-file "SHARD01_ORDER.txt" &
child=$!
wait "$child"
rc=$?
if kill -0 "$child" 2>/dev/null; then
  wait "$child"
  rc=$?
fi
set -e
echo "$(date -u +%FT%TZ) EXTRACT_EXIT rc=${rc}"
exit "$rc"
