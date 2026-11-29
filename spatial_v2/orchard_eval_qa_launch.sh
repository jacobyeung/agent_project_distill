#!/usr/bin/env bash
#SBATCH --job-name=a15_s3_eval7
#SBATCH --partition=advanced
#SBATCH --qos=adv_4gpu_qos
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gpus-per-node=4
#SBATCH --cpus-per-task=32
#SBATCH --mem=256G
#SBATCH --time=12:00:00
#SBATCH --output=/tmp/a15_s3_eval7_%j.out
#SBATCH --error=/tmp/a15_s3_eval7_%j.err
# ==============================================================================
# Orchard 4x H100 launcher: official 7-benchmark zero-tool spatial QA eval of ONE
# sealed consolidated bundle (spatial_v2/eval_7bench_qa.py).
#
#   1. Stage code, sealed bundle, and normalized benchmark JSONL + media from GCS to /tmp.
#   2. Verify the bundle SHA-256 against EXPECTED_BUNDLE_SHA256 (fail-closed).
#   3. Run 4 shards in parallel (CUDA_VISIBLE_DEVICES=0..3), one process per GPU.
#   4. Merge shards (exact per-benchmark / per-category tables) and upload receipts to GCS.
#
# Required env: GCS_BUNDLE_URI, EXPECTED_BUNDLE_SHA256, GCS_BENCH_URI.
# Optional env: BENCHMARKS (default all), NUM_SHARDS (default 4), GCS_CODE_TAR,
#               GCS_LINEAGE_EXCLUSIONS_URI (required when resti_clean is evaluated),
#               GCS_OUT_URI, INPUT_BUILDER, MAX_NEW_TOKENS, DTYPE.
# Any failing step exits non-zero; receipts upload only after a clean merge.
# ==============================================================================
set -euo pipefail

JOB_TAG="${SLURM_JOB_ID:-local$(date -u +%Y%m%dT%H%M%SZ)}"
RUN_ID="${RUN_ID:-s3_eval7_${JOB_TAG}}"
WORK_ROOT="${WORK_ROOT:-/tmp/a15_s3_eval7_${JOB_TAG}}"
STAGE_ROOT="${WORK_ROOT}/stage"
CACHE_ROOT="${WORK_ROOT}/cache"
OUT_DIR="${WORK_ROOT}/out"
LOG_DIR="${WORK_ROOT}/logs"

E_SV="${E_SV:-/project/community/jjyeung/45e92888780e/envs/e_sv}"
PYTHON_BIN="${PYTHON_BIN:-${E_SV}/bin/python}"
NUM_SHARDS="${NUM_SHARDS:-4}"
BENCHMARKS="${BENCHMARKS:-all}"
DTYPE="${DTYPE:-bf16}"
MAX_NEW_TOKENS="${MAX_NEW_TOKENS:-32}"
INPUT_BUILDER="${INPUT_BUILDER:-spatial_v2.stage3_data:build_zero_tool_eval_inputs}"
MIN_FREE_TMP_GIB="${MIN_FREE_TMP_GIB:-150}"

GCS_CODE_TAR="${GCS_CODE_TAR:-gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/spatial_v2_code_s3eval_v1.tar.zst}"
GCS_BUNDLE_URI="${GCS_BUNDLE_URI:-}"
EXPECTED_BUNDLE_SHA256="${EXPECTED_BUNDLE_SHA256:-}"
GCS_BENCH_URI="${GCS_BENCH_URI:-gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/bench7}"
GCS_LINEAGE_EXCLUSIONS_URI="${GCS_LINEAGE_EXCLUSIONS_URI:-}"
GCS_OUT_URI="${GCS_OUT_URI:-gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/${RUN_ID}}"

fatal() { echo "FATAL: $*" >&2; exit 1; }
log() { echo "[$(date -u +%FT%TZ)] $*"; }

[ -n "${GCS_BUNDLE_URI}" ] || fatal "GCS_BUNDLE_URI is required (sealed consolidated bundle prefix)"
[[ "${EXPECTED_BUNDLE_SHA256}" =~ ^[0-9a-f]{64}$ ]] || fatal "EXPECTED_BUNDLE_SHA256 must be a 64-hex SHA-256"
[[ "${NUM_SHARDS}" =~ ^[1-9][0-9]*$ ]] || fatal "NUM_SHARDS must be a positive integer"
[ -x "${PYTHON_BIN}" ] || fatal "Pinned Python not executable: ${PYTHON_BIN}"
command -v gcloud >/dev/null 2>&1 || fatal "gcloud not on PATH"

mkdir -p "${STAGE_ROOT}" "${CACHE_ROOT}" "${OUT_DIR}" "${LOG_DIR}"
export TMPDIR="${CACHE_ROOT}/tmp"
export XDG_CACHE_HOME="${CACHE_ROOT}/xdg"
export HF_HOME="${CACHE_ROOT}/hf"
export HUGGINGFACE_HUB_CACHE="${CACHE_ROOT}/hf/hub"
export TORCH_HOME="${CACHE_ROOT}/torch"
export TRITON_CACHE_DIR="${CACHE_ROOT}/triton"
export PIP_CACHE_DIR="${CACHE_ROOT}/pip"
export CLOUDSDK_CONFIG="${CLOUDSDK_CONFIG:-/project/community/jjyeung/gcloud}"
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export TOKENIZERS_PARALLELISM=false
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-8}"
export PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True"
export PYTHONDONTWRITEBYTECODE=1
mkdir -p "${TMPDIR}" "${XDG_CACHE_HOME}" "${HUGGINGFACE_HUB_CACHE}" "${TORCH_HOME}" "${TRITON_CACHE_DIR}" "${PIP_CACHE_DIR}"

FREE_TMP_GIB=$(df -BG /tmp | awk 'NR==2 {gsub("G","",$4); print $4}')
if [ "${FREE_TMP_GIB:-0}" -lt "${MIN_FREE_TMP_GIB}" ] && [ "${SKIP_TMP_SPACE_CHECK:-0}" != "1" ]; then
  fatal "/tmp has only ${FREE_TMP_GIB} GiB free (< ${MIN_FREE_TMP_GIB} GiB)"
fi

NGPU=$( (nvidia-smi -L 2>/dev/null || true) | wc -l )
[ "${NGPU}" -ge "${NUM_SHARDS}" ] || fatal "Need ${NUM_SHARDS} GPUs, found ${NGPU}"

extract_archive() {
  local archive="$1" dest="$2"
  mkdir -p "${dest}"
  case "${archive}" in
    *.tar.zst) zstd -dc "${archive}" | tar -xf - -C "${dest}" ;;
    *.tar) tar -xf "${archive}" -C "${dest}" ;;
    *) fatal "Unknown archive type ${archive}" ;;
  esac
}

# 1a. Code
if [ -n "${CODE_ROOT:-}" ]; then
  [ -f "${CODE_ROOT}/spatial_v2/eval_7bench_qa.py" ] || fatal "CODE_ROOT lacks spatial_v2/eval_7bench_qa.py"
else
  log "Staging code ${GCS_CODE_TAR}"
  gcloud storage cp "${GCS_CODE_TAR}" "${STAGE_ROOT}/code.tar.zst"
  extract_archive "${STAGE_ROOT}/code.tar.zst" "${STAGE_ROOT}/code"
  CODE_ROOT="${STAGE_ROOT}/code"
  [ -f "${CODE_ROOT}/spatial_v2/eval_7bench_qa.py" ] || fatal "Code archive lacks spatial_v2/eval_7bench_qa.py"
fi

# 1b. Sealed bundle -> /tmp, SHA-256 verified before any GPU work
BUNDLE_DIR="${STAGE_ROOT}/bundle"
mkdir -p "${BUNDLE_DIR}"
log "Staging sealed bundle ${GCS_BUNDLE_URI}"
gcloud storage cp -r "${GCS_BUNDLE_URI%/}/*" "${BUNDLE_DIR}/"
[ -f "${BUNDLE_DIR}/model_consolidated.safetensors" ] || fatal "Bundle lacks model_consolidated.safetensors"
ACTUAL_SHA=$(sha256sum "${BUNDLE_DIR}/model_consolidated.safetensors" | awk '{print $1}')
[ "${ACTUAL_SHA}" = "${EXPECTED_BUNDLE_SHA256}" ] || fatal "Bundle SHA-256 ${ACTUAL_SHA} != expected ${EXPECTED_BUNDLE_SHA256}"
log "Bundle SHA-256 verified: ${ACTUAL_SHA}"

# 1c. Normalized benchmark JSONL + media
BENCH_DIR="${STAGE_ROOT}/bench7"
mkdir -p "${BENCH_DIR}"
log "Staging benchmarks ${GCS_BENCH_URI}"
gcloud storage cp -r "${GCS_BENCH_URI%/}/*" "${BENCH_DIR}/"
for arc in "${BENCH_DIR}"/media_*.tar "${BENCH_DIR}"/media_*.tar.zst; do
  [ -e "${arc}" ] || continue
  extract_archive "${arc}" "${BENCH_DIR}/media"
done
LINEAGE_ARGS=()
if [ -n "${GCS_LINEAGE_EXCLUSIONS_URI}" ]; then
  gcloud storage cp "${GCS_LINEAGE_EXCLUSIONS_URI}" "${STAGE_ROOT}/lineage_exclusions.json"
  LINEAGE_ARGS=(--lineage-exclusions "${STAGE_ROOT}/lineage_exclusions.json")
fi

# 2. Shards: one process per GPU
cd "${CODE_ROOT}"
PIDS=()
for ((i = 0; i < NUM_SHARDS; i++)); do
  log "Launching shard ${i}/${NUM_SHARDS} on GPU ${i}"
  CUDA_VISIBLE_DEVICES="${i}" "${PYTHON_BIN}" -B -m spatial_v2.eval_7bench_qa run \
    --bundle-dir "${BUNDLE_DIR}" \
    --expected-bundle-sha256 "${EXPECTED_BUNDLE_SHA256}" \
    --benchmarks "${BENCHMARKS}" \
    --data-root "${BENCH_DIR}" \
    --media-root "${BENCH_DIR}/media" \
    --out-dir "${OUT_DIR}" \
    --shard-idx "${i}" --num-shards "${NUM_SHARDS}" \
    --device cuda --dtype "${DTYPE}" --max-new-tokens "${MAX_NEW_TOKENS}" \
    --input-builder "${INPUT_BUILDER}" --log-every 100 \
    ${LINEAGE_ARGS[@]+"${LINEAGE_ARGS[@]}"} \
    >"${LOG_DIR}/shard${i}.log" 2>&1 &
  PIDS+=("$!")
done

FAILED=0
for ((i = 0; i < NUM_SHARDS; i++)); do
  if ! wait "${PIDS[$i]}"; then
    echo "Shard ${i} FAILED; tail of ${LOG_DIR}/shard${i}.log:" >&2
    tail -n 40 "${LOG_DIR}/shard${i}.log" >&2 || true
    FAILED=1
  fi
done
[ "${FAILED}" -eq 0 ] || fatal "At least one shard failed; refusing to merge or upload"

# 3. Merge (verifies bundle SHA, shard coverage, item-set hash, zero-tool)
"${PYTHON_BIN}" -B -m spatial_v2.eval_7bench_qa merge \
  --out-dir "${OUT_DIR}" --num-shards "${NUM_SHARDS}" \
  --expected-bundle-sha256 "${EXPECTED_BUNDLE_SHA256}" >"${LOG_DIR}/merge.log" 2>&1 \
  || { tail -n 40 "${LOG_DIR}/merge.log" >&2; fatal "Merge failed"; }
cat "${OUT_DIR}/merged_tables.md"

# 4. Upload receipts + predictions + logs (fail-closed on any upload error)
tar -C "${WORK_ROOT}" -cf "${WORK_ROOT}/eval7_receipts_${RUN_ID}.tar" out logs
gcloud storage cp "${OUT_DIR}/merged_receipt.json" "${GCS_OUT_URI%/}/merged_receipt.json"
gcloud storage cp "${OUT_DIR}/merged_tables.md" "${GCS_OUT_URI%/}/merged_tables.md"
gcloud storage cp "${WORK_ROOT}/eval7_receipts_${RUN_ID}.tar" "${GCS_OUT_URI%/}/eval7_receipts_${RUN_ID}.tar"
gcloud storage ls "${GCS_OUT_URI%/}/merged_receipt.json" >/dev/null || fatal "Upload verification failed"
log "DONE: ${GCS_OUT_URI%/}/merged_receipt.json (bundle ${EXPECTED_BUNDLE_SHA256})"
