#!/usr/bin/env bash
#SBATCH --job-name=a15_s3_eval7
#SBATCH --partition=advanced
#SBATCH --qos=adv_4gpu_qos
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gpus-per-node=4
#SBATCH --cpus-per-task=32
#SBATCH --mem=512G
#SBATCH --time=12:00:00
#SBATCH --output=/tmp/a15_s3_eval7_%j.out
#SBATCH --error=/tmp/a15_s3_eval7_%j.err
# ==============================================================================
# Orchard 4x H100 launcher: official zero-tool spatial QA eval of ONE model
# (spatial_v2/eval_7bench_qa.py): a sealed consolidated Spatial-V2 bundle, or a vanilla HF VLM
# baseline (B0 = Qwen3.5-9B) under the same media, views, prompt text, guard, parser and scorer.
#
#   1. Stage code, the model, and normalized benchmark JSONL + media from GCS to /tmp.
#   2. Bundle mode: verify the bundle SHA-256 against EXPECTED_BUNDLE_SHA256 (fail-closed).
#      HF-baseline mode: copy the (symlinked) snapshot with `cp -rL` to /tmp; /project is only read.
#   3. Run 4 shards in parallel (CUDA_VISIBLE_DEVICES=0..3), one process per GPU.
#   4. Merge shards (exact per-benchmark / per-category tables) and upload receipts to GCS.
#
# Model (exactly one):
#   bundle mode (default): GCS_BUNDLE_URI + EXPECTED_BUNDLE_SHA256 required.
#   HF-baseline mode: HF_BASELINE_DIR set and GCS_BUNDLE_URI empty. Optional HF_MODEL_ID,
#     EXPECTED_HF_BASELINE_ID (identity SHA-256 or Org/Name[@rev]), HF_BASELINE_COPY (default 1: cp -rL to
#     /tmp; 0: load in place read-only), HF_THINK_MODE (nothink|strip), HF_PROCESSOR (auto|image_only),
#     HF_IMAGE_SIZE (default 320 = the bundle's 20x20 Qwen grid), HF_FORMAT_INSTRUCTION (default 1: append the
#     benchmark-independent <answer>-format instruction; 0: --no-hf-format-instruction), HF_PREFILL_ANSWER
#     (default 0: free-form generation; 1: --hf-prefill-answer, the assistant turn starts with <answer> and stops
#     at </answer>; HF modes only).
#   MAX_NEW_TOKENS defaults to 128 in HF-baseline mode, 32 with HF_PREFILL_ANSWER=1 and 32 in bundle mode
#   (all overridable).
# Optional env: BENCHMARKS (default vsi5130,revsi999,vsti450,dsi), NUM_SHARDS (default 4),
#               GCS_CODE_TAR (default stage2_data_v1/spatial_v2_code_s3_v11.tar.zst),
#               GCS_MANIFESTS_URI (stage3_eval_v1/manifests), GCS_MEDIA_URI (stage3_eval_v1/media),
#               GCS_DSI_VIDEOS_TAR (DSI-Bench clips; dsi_frames.tar covers 8 of 922 clips),
#               GCS_LINEAGE_EXCLUSIONS_URI (required for resti_clean), TOKENIZER_PATH,
#               GCS_OUT_URI, INPUT_BUILDER, MAX_NEW_TOKENS, DTYPE, NUM_VIEWS,
#               SHARD_STAGGER_S (default 15 s between shard starts), EVAL_EXTRA_ARGS (passed to every
#               shard, e.g. "--allow-count-mismatch").
# Shard logs upload on every exit to ${GCS_LIVE_LOG_URI}/job_<job>_shard_logs.tar and, on failure,
# to ${GCS_OUT_URI}/fail_logs/job_<job>_shard_logs.tar.
# Media layout under ${MEDIA_DIR}: vsibench_videos/ (vsi5130, vsti450), 32_frame/ (revsi999),
# frames/ + DSI-Bench/videos/ (dsi), videos_* (resti_clean), k1_tree/ (dev_twins: manifest_train_clean.json +
# frames/ from GCS_K1_TAR; gt/ and exclusions/ are never extracted). Every shard resolves all of its
# items' media before loading the model and fails closed on any missing clip.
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
BENCHMARKS="${BENCHMARKS:-vsi5130,revsi999,vsti450,dsi}"
DTYPE="${DTYPE:-bf16}"
HF_PREFILL_ANSWER="${HF_PREFILL_ANSWER:-0}"
if [ -n "${HF_BASELINE_DIR:-}" ] || [ -n "${HF_BASELINE_TAR:-}" ]; then
  if [ "${HF_PREFILL_ANSWER}" = "1" ]; then
    MAX_NEW_TOKENS="${MAX_NEW_TOKENS:-32}"   # answer-prefilled: direct answer, stops at </answer>
  else
    MAX_NEW_TOKENS="${MAX_NEW_TOKENS:-128}"  # vanilla chat VLM: room for an answer after any preamble
  fi
else
  MAX_NEW_TOKENS="${MAX_NEW_TOKENS:-32}"   # SFT bundle emits <answer>..</answer> in <10 tokens
fi
NUM_VIEWS="${NUM_VIEWS:-16}"
INPUT_BUILDER="${INPUT_BUILDER:-spatial_v2.stage3_data:build_zero_tool_eval_inputs}"
MIN_FREE_TMP_GIB="${MIN_FREE_TMP_GIB:-300}"

GCS_ROOT="${GCS_ROOT:-gs://cmu-gpucloud-jjyeung/spatial_v2}"
GCS_DATA_BASE="${GCS_DATA_BASE:-${GCS_ROOT}/stage2_data_v1}"
GCS_CODE_TAR="${GCS_CODE_TAR:-${GCS_DATA_BASE}/spatial_v2_code_s3_v11.tar.zst}"
GCS_DA3_SRC_TAR="${GCS_DA3_SRC_TAR:-${GCS_DATA_BASE}/da3_src.tar.zst}"
GCS_DA3_DEPS_TAR="${GCS_DA3_DEPS_TAR:-${GCS_DATA_BASE}/da3_deps.tar.zst}"
GCS_MANIFESTS_URI="${GCS_MANIFESTS_URI:-${GCS_ROOT}/stage3_eval_v1/manifests}"
GCS_MEDIA_URI="${GCS_MEDIA_URI:-${GCS_ROOT}/stage3_eval_v1/media}"
GCS_DSI_VIDEOS_TAR="${GCS_DSI_VIDEOS_TAR:-${GCS_MEDIA_URI}/dsi_bench_videos.tar}"
GCS_K1_TAR="${GCS_K1_TAR:-${GCS_DATA_BASE}/k1_stage2_bundle.tar}"
GCS_BUNDLE_URI="${GCS_BUNDLE_URI:-}"
EXPECTED_BUNDLE_SHA256="${EXPECTED_BUNDLE_SHA256:-}"
HF_BASELINE_DIR="${HF_BASELINE_DIR:-}"
HF_BASELINE_TAR="${HF_BASELINE_TAR:-}"
HF_BASELINE_TAR_SUBDIR="${HF_BASELINE_TAR_SUBDIR:-}"
HF_BASELINE_CONFIG_DIR="${HF_BASELINE_CONFIG_DIR:-}"
HF_MODEL_ID="${HF_MODEL_ID:-}"
EXPECTED_HF_BASELINE_ID="${EXPECTED_HF_BASELINE_ID:-}"
HF_BASELINE_COPY="${HF_BASELINE_COPY:-1}"
HF_THINK_MODE="${HF_THINK_MODE:-nothink}"
HF_PROCESSOR="${HF_PROCESSOR:-auto}"
HF_IMAGE_SIZE="${HF_IMAGE_SIZE:-320}"
HF_FORMAT_INSTRUCTION="${HF_FORMAT_INSTRUCTION:-1}"
GCS_LINEAGE_EXCLUSIONS_URI="${GCS_LINEAGE_EXCLUSIONS_URI:-}"
GCS_OUT_URI="${GCS_OUT_URI:-${GCS_ROOT}/eval7/${RUN_ID}}"

fatal() { echo "FATAL: $*" >&2; exit 1; }
log() { echo "[$(date -u +%FT%TZ)] $*"; }
has_bench() { [[ ",${BENCHMARKS}," == *",$1,"* ]]; }


mkdir -p "${STAGE_ROOT}" "${CACHE_ROOT}" "${OUT_DIR}" "${LOG_DIR}"
export TMPDIR="${CACHE_ROOT}/tmp"
export XDG_CACHE_HOME="${CACHE_ROOT}/xdg"
export HF_HOME="${CACHE_ROOT}/hf"
export HUGGINGFACE_HUB_CACHE="${CACHE_ROOT}/hf/hub"
export TORCH_HOME="${CACHE_ROOT}/torch"
export TRITON_CACHE_DIR="${CACHE_ROOT}/triton"
export PIP_CACHE_DIR="${CACHE_ROOT}/pip"
# --- Zero /project and /home writes: node-local gcloud config, config/cache dirs, live GCS log mirror ---
export XDG_CONFIG_HOME="${WORK_ROOT}/xdg_config"
export MPLCONFIGDIR="${WORK_ROOT}/mplconfig"
mkdir -p "${WORK_ROOT}" "${XDG_CONFIG_HOME}" "${MPLCONFIGDIR}"
# Read-only copy of the gcloud config onto node-local /tmp (the /project original cannot be written when full).
if [ -n "${CLOUDSDK_CONFIG:-}" ] && [[ "${CLOUDSDK_CONFIG}" == /tmp/* ]] && [ -d "${CLOUDSDK_CONFIG}" ]; then
  : # submit helper already staged a node-local copy
else
  ORCH_GCLOUD_SRC="${ORCH_GCLOUD_SRC:-/project/community/jjyeung/gcloud}"
  export CLOUDSDK_CONFIG="${WORK_ROOT}/gcloud_cfg"
  mkdir -p "${CLOUDSDK_CONFIG}"
  cp -r "${ORCH_GCLOUD_SRC}/." "${CLOUDSDK_CONFIG}/" || { echo "FATAL: cannot copy gcloud config from ${ORCH_GCLOUD_SRC}" >&2; exit 1; }
fi
# Cap glibc arenas (bounds per-thread retained heap) and flush stdout per line for crash forensics.
export MALLOC_ARENA_MAX=2
export PYTHONUNBUFFERED=1
# Live log mirror: every 60 s plus one final flush on EXIT/TERM/INT (default-on when GCS_LIVE_LOG_URI is set).
ORCH_LOG_OUT="${ORCH_LOG_OUT:-/tmp/a15_s3_eval7_${SLURM_JOB_ID:-local}.out}"
ORCH_LOG_ERR="${ORCH_LOG_ERR:-/tmp/a15_s3_eval7_${SLURM_JOB_ID:-local}.err}"
# Slurm `job_container` gives each job a private /tmp, so the host-side `--output=/tmp/<name>_<job>.out` file is
# invisible inside the job. Read the job's own stdout/stderr through /proc/<main pid>/fd/{1,2} instead (`exec`
# keeps the PID, so the submit helper's PID stays valid here), falling back to ORCH_LOG_OUT/ORCH_LOG_ERR, and
# upload a regular-file snapshot staged under ORCH_MIRROR_DIR.
ORCH_MAIN_PID="${ORCH_MAIN_PID:-$$}"
ORCH_MIRROR_DIR="${ORCH_MIRROR_DIR:-${WORK_ROOT}}"
orch_log_snapshot() {
  local fd="$1" fallback="$2" dest="$3" src
  src="/proc/${ORCH_MAIN_PID}/fd/${fd}"
  { [ -f "${src}" ] && [ -r "${src}" ]; } || src="${fallback}"
  { [ -n "${src}" ] && [ -f "${src}" ] && [ -r "${src}" ] && [ -s "${src}" ]; } || return 1
  mkdir -p "${dest%/*}" 2>/dev/null || return 1
  cat "${src}" >"${dest}" 2>/dev/null
}
orch_log_flush() {
  [ -n "${GCS_LIVE_LOG_URI:-}" ] || return 0
  local base="${GCS_LIVE_LOG_URI%/}/job_${SLURM_JOB_ID:-local}"
  if orch_log_snapshot 1 "${ORCH_LOG_OUT}" "${ORCH_MIRROR_DIR}/_mirror.out"; then
    gcloud storage cp "${ORCH_MIRROR_DIR}/_mirror.out" "${base}.out" >/dev/null 2>&1 || true
  fi
  if orch_log_snapshot 2 "${ORCH_LOG_ERR}" "${ORCH_MIRROR_DIR}/_mirror.err"; then
    gcloud storage cp "${ORCH_MIRROR_DIR}/_mirror.err" "${base}.err" >/dev/null 2>&1 || true
  fi
}
# Shard logs (per-shard tracebacks) leave the node on every exit: tar ${LOG_DIR} and upload it next to the live
# log, and also under ${GCS_OUT_URI}/fail_logs/ when the job fails.
orch_upload_shard_logs() {
  local rc="$1" tarf="${WORK_ROOT}/shard_logs_${SLURM_JOB_ID:-local}.tar"
  [ -d "${LOG_DIR}" ] && [ -n "$(ls -A "${LOG_DIR}" 2>/dev/null)" ] || return 0
  command -v gcloud >/dev/null 2>&1 || return 0
  tar -C "${WORK_ROOT}" -cf "${tarf}" logs 2>/dev/null || return 0
  if [ -n "${GCS_LIVE_LOG_URI:-}" ]; then
    gcloud storage cp "${tarf}" "${GCS_LIVE_LOG_URI%/}/job_${SLURM_JOB_ID:-local}_shard_logs.tar" >/dev/null 2>&1 || true
  fi
  if [ "${rc}" -ne 0 ] && [ -n "${GCS_OUT_URI:-}" ]; then
    gcloud storage cp "${tarf}" "${GCS_OUT_URI%/}/fail_logs/job_${SLURM_JOB_ID:-local}_shard_logs.tar" >/dev/null 2>&1 || true
  fi
}
orch_log_exit() {
  local rc=$?
  trap - EXIT
  if [ -n "${ORCH_MIRROR_PID:-}" ]; then kill "${ORCH_MIRROR_PID}" 2>/dev/null || true; fi
  orch_upload_shard_logs "${rc}"
  if [ "${ORCH_LOG_MIRROR:-1}" != "0" ]; then orch_log_flush; fi
  exit "${rc}"
}
if [ -n "${GCS_LIVE_LOG_URI:-}" ] && [ "${ORCH_LOG_MIRROR:-1}" != "0" ]; then
  if [ -n "${ORCH_MIRROR_PID:-}" ]; then kill "${ORCH_MIRROR_PID}" 2>/dev/null || true; fi  # replace the submit helper's loop
  ( while true; do sleep 60; orch_log_flush; done ) >/dev/null 2>&1 &
  ORCH_MIRROR_PID=$!
fi
trap orch_log_exit EXIT
trap 'exit 143' TERM INT
# Fail-closed argument guards run after the EXIT trap so every FATAL reaches GCS_LIVE_LOG_URI.
MODEL_MODE="bundle"
if [ -n "${HF_BASELINE_DIR}" ] || [ -n "${HF_BASELINE_TAR}" ]; then
  [ -z "${GCS_BUNDLE_URI}" ] || fatal "Set exactly one of GCS_BUNDLE_URI (sealed bundle), HF_BASELINE_DIR or HF_BASELINE_TAR (HF baseline)"
  [ -z "${EXPECTED_BUNDLE_SHA256}" ] || fatal "EXPECTED_BUNDLE_SHA256 applies to sealed bundles only; unset it in HF baseline modes"
  MODEL_MODE="hf_baseline"
  if [ -n "${HF_BASELINE_TAR}" ]; then
    [ -z "${HF_BASELINE_DIR}" ] || fatal "Set exactly one of HF_BASELINE_DIR or HF_BASELINE_TAR"
    [ -f "${HF_BASELINE_TAR}" ] || fatal "HF_BASELINE_TAR not a file: ${HF_BASELINE_TAR}"
    [ -n "${HF_BASELINE_CONFIG_DIR}" ] && [ -f "${HF_BASELINE_CONFIG_DIR}/config.json" ] || fatal "HF_BASELINE_TAR needs HF_BASELINE_CONFIG_DIR with config.json"
    [ -n "${HF_MODEL_ID}" ] || fatal "HF_BASELINE_TAR needs HF_MODEL_ID (e.g. B1/m544_spatial_sft)"
    [ "${HF_BASELINE_COPY}" = "1" ] || fatal "HF_BASELINE_TAR always stages to /tmp; leave HF_BASELINE_COPY=1"
  else
    [ -f "${HF_BASELINE_DIR}/config.json" ] || fatal "HF_BASELINE_DIR has no config.json: ${HF_BASELINE_DIR}"
  fi
  [[ "${HF_BASELINE_COPY}" =~ ^[01]$ ]] || fatal "HF_BASELINE_COPY must be 0 or 1"
  case "${HF_THINK_MODE}" in nothink|strip) ;; *) fatal "HF_THINK_MODE must be nothink or strip" ;; esac
  case "${HF_FORMAT_INSTRUCTION}" in 0|1) ;; *) fatal "HF_FORMAT_INSTRUCTION must be 0 or 1" ;; esac
  case "${HF_PREFILL_ANSWER}" in 0|1) ;; *) fatal "HF_PREFILL_ANSWER must be 0 or 1" ;; esac
  case "${HF_PROCESSOR}" in auto|image_only) ;; *) fatal "HF_PROCESSOR must be auto or image_only" ;; esac
else
  [ -n "${GCS_BUNDLE_URI}" ] || fatal "GCS_BUNDLE_URI is required (sealed consolidated bundle prefix)"
  [ "${HF_PREFILL_ANSWER}" = "0" ] || fatal "HF_PREFILL_ANSWER applies to HF baseline modes only; unset it in bundle mode"
  [[ "${EXPECTED_BUNDLE_SHA256}" =~ ^[0-9a-f]{64}$ ]] || fatal "EXPECTED_BUNDLE_SHA256 must be a 64-hex SHA-256"
fi
[[ "${NUM_SHARDS}" =~ ^[1-9][0-9]*$ ]] || fatal "NUM_SHARDS must be a positive integer"
log "Config: model_mode=${MODEL_MODE} hf_prefill_answer=${HF_PREFILL_ANSWER} max_new_tokens=${MAX_NEW_TOKENS} benchmarks=${BENCHMARKS} num_shards=${NUM_SHARDS}"
[ "${BENCHMARKS}" != "all" ] || fatal "BENCHMARKS=all needs resti_clean/hd_epic/egoexo4d_2ab JSONLs + keys; list benchmarks explicitly"
for b in ${BENCHMARKS//,/ }; do
  case "${b}" in
    vsi5130|revsi999|vsti450|dsi|dev_twins) ;;
    resti_clean) [ -n "${GCS_LINEAGE_EXCLUSIONS_URI}" ] || fatal "resti_clean needs GCS_LINEAGE_EXCLUSIONS_URI (fail-closed lineage)" ;;
    hd_epic|egoexo4d_2ab) log "WARNING: ${b} needs ${b}.jsonl with gold under ${GCS_MANIFESTS_URI} and media under ${GCS_MEDIA_URI}" ;;
    *) fatal "Unknown benchmark ${b}" ;;
  esac
done
[ -x "${PYTHON_BIN}" ] || fatal "Pinned Python not executable: ${PYTHON_BIN}"
command -v gcloud >/dev/null 2>&1 || fatal "gcloud not on PATH"
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export TOKENIZERS_PARALLELISM=false
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-8}"
export PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONUNBUFFERED=1
export PYTHONFAULTHANDLER=1
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"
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
    *.tar.zst|*.tzst)
      if command -v zstd >/dev/null 2>&1; then zstd -dc "${archive}" | tar -xf - -C "${dest}"
      else tar --zstd -xf "${archive}" -C "${dest}"; fi ;;
    *.tar) tar -xf "${archive}" -C "${dest}" ;;
    *) fatal "Unknown archive type ${archive}" ;;
  esac
}

# Copy one GCS object (+ its .sha256 sidecar when present) into a dir and verify it.
stage_verified() {
  local uri="$1" dir="$2" name
  name="$(basename "${uri}")"
  gcloud storage cp "${uri}" "${dir}/${name}"
  if gcloud storage ls "${uri}.sha256" >/dev/null 2>&1; then
    gcloud storage cp "${uri}.sha256" "${dir}/${name}.sha256"
    (cd "${dir}" && sha256sum -c "${name}.sha256") || fatal "SHA-256 mismatch for ${uri}"
  else
    log "WARNING: no ${uri}.sha256 sidecar; ${name} unverified"
  fi
}

# 1a. Code (nested CODE_ROOT detection) + DA3 source/deps on PYTHONPATH
if [ -n "${CODE_ROOT:-}" ]; then
  [ -f "${CODE_ROOT}/spatial_v2/eval_7bench_qa.py" ] || fatal "CODE_ROOT lacks spatial_v2/eval_7bench_qa.py"
else
  log "Staging code ${GCS_CODE_TAR}"
  CODE_STAGE="${STAGE_ROOT}/code"
  gcloud storage cp "${GCS_CODE_TAR}" "${STAGE_ROOT}/code.tar.zst"
  extract_archive "${STAGE_ROOT}/code.tar.zst" "${CODE_STAGE}"
  if [ -f "${CODE_STAGE}/spatial_v2/eval_7bench_qa.py" ]; then
    CODE_ROOT="${CODE_STAGE}"
  else
    FOUND_EVAL=$(find "${CODE_STAGE}" -maxdepth 3 -path '*/spatial_v2/eval_7bench_qa.py' | head -n 1 || true)
    [ -n "${FOUND_EVAL}" ] || fatal "Code archive ${GCS_CODE_TAR} lacks spatial_v2/eval_7bench_qa.py"
    CODE_ROOT="$(dirname "$(dirname "${FOUND_EVAL}")")"
  fi
fi
if has_bench dsi && [ ! -f "${CODE_ROOT}/spatial_v2/manifests/dsi_scene_to_relpath.json" ]; then
  fatal "Code archive lacks spatial_v2/manifests/dsi_scene_to_relpath.json (needed to resolve DSI clips)"
fi
log "CODE_ROOT=${CODE_ROOT}"

if [ -z "${DA3_SRC_DIR:-}" ]; then
  gcloud storage cp "${GCS_DA3_SRC_TAR}" "${STAGE_ROOT}/da3_src.tar.zst"
  extract_archive "${STAGE_ROOT}/da3_src.tar.zst" "${STAGE_ROOT}/da3_src"
  FOUND_DA3=$(find "${STAGE_ROOT}/da3_src" -maxdepth 4 -type d -name 'depth_anything_3' | head -n 1 || true)
  [ -n "${FOUND_DA3}" ] || fatal "depth_anything_3 package not inside ${GCS_DA3_SRC_TAR}"
  DA3_SRC_DIR="$(dirname "${FOUND_DA3}")"
fi
if [ -z "${DA3_DEPS_DIR:-}" ]; then
  gcloud storage cp "${GCS_DA3_DEPS_TAR}" "${STAGE_ROOT}/da3_deps.tar.zst"
  extract_archive "${STAGE_ROOT}/da3_deps.tar.zst" "${STAGE_ROOT}/da3_deps"
  FOUND_ADDICT=$(find "${STAGE_ROOT}/da3_deps" -maxdepth 3 -type d -name 'addict' | head -n 1 || true)
  [ -n "${FOUND_ADDICT}" ] || fatal "addict package not inside ${GCS_DA3_DEPS_TAR}"
  DA3_DEPS_DIR="$(dirname "${FOUND_ADDICT}")"
fi
export PYTHONPATH="${CODE_ROOT}:${DA3_SRC_DIR}:${DA3_DEPS_DIR}:${PYTHONPATH:-}"

# 1b. Import preflight BEFORE the bundle / media downloads
"${PYTHON_BIN}" -c '
import torch, transformers, addict, depth_anything_3
import spatial_v2.eval_7bench_qa, spatial_v2.stage3_data
from spatial_v2.stage2_model import SpatialV2Stage2Model
from transformers import AutoModelForImageTextToText, AutoProcessor, AutoTokenizer
assert hasattr(SpatialV2Stage2Model, "generate_zero_tool")
dec = []
for m in ("av", "cv2", "decord"):
    try:
        __import__(m); dec.append(m)
    except ImportError:
        pass
assert dec, "no video decoder (PyAV / cv2 / decord) in the eval env"
print(f"[preflight] OK torch={torch.__version__} transformers={transformers.__version__} decoders={dec}")
'

# 1c. Model -> /tmp. Bundle: SHA-256 verified before any GPU work. HF baseline: snapshot copied (symlinks resolved).
TOKENIZER_ARGS=()
MODEL_ARGS=()
MERGE_MODEL_ARGS=()
if [ "${MODEL_MODE}" = "bundle" ]; then
  BUNDLE_DIR="${STAGE_ROOT}/bundle"
  mkdir -p "${BUNDLE_DIR}"
  log "Staging sealed bundle ${GCS_BUNDLE_URI}"
  gcloud storage cp -r "${GCS_BUNDLE_URI%/}/*" "${BUNDLE_DIR}/"
  [ -f "${BUNDLE_DIR}/model_consolidated.safetensors" ] || fatal "Bundle lacks model_consolidated.safetensors"
  ACTUAL_SHA=$(sha256sum "${BUNDLE_DIR}/model_consolidated.safetensors" | awk '{print $1}')
  [ "${ACTUAL_SHA}" = "${EXPECTED_BUNDLE_SHA256}" ] || fatal "Bundle SHA-256 ${ACTUAL_SHA} != expected ${EXPECTED_BUNDLE_SHA256}"
  log "Bundle SHA-256 verified: ${ACTUAL_SHA}"
  if [ -n "${TOKENIZER_PATH:-}" ]; then
    TOKENIZER_ARGS=(--tokenizer-path "${TOKENIZER_PATH}")
  elif [ ! -f "${BUNDLE_DIR}/tokenizer/tokenizer.json" ] && [ ! -f "${BUNDLE_DIR}/tokenizer/tokenizer_config.json" ]; then
    fatal "Bundle has no tokenizer/ and TOKENIZER_PATH is unset"
  fi
  MODEL_ARGS=(--bundle-dir "${BUNDLE_DIR}" --expected-bundle-sha256 "${EXPECTED_BUNDLE_SHA256}" --input-builder "${INPUT_BUILDER}")
  MERGE_MODEL_ARGS=(--expected-bundle-sha256 "${EXPECTED_BUNDLE_SHA256}")
  MODEL_LABEL="bundle ${EXPECTED_BUNDLE_SHA256}"
elif [ -n "${HF_BASELINE_TAR}" ]; then
  # Tarred weights: extract to node-local /tmp only (the tar is only read), then borrow missing metadata (never weights/index).
  TAR_X="${STAGE_ROOT}/hf_baseline_tar"
  HF_DIR="${STAGE_ROOT}/hf_baseline/$(basename "${HF_MODEL_ID}")"
  [ ! -e "${TAR_X}" ] && [ ! -e "${HF_DIR}" ] || fatal "HF tar staging dir already exists: ${TAR_X} or ${HF_DIR}"
  mkdir -p "${TAR_X}" "${HF_DIR}"
  log "Extracting ${HF_BASELINE_TAR}${HF_BASELINE_TAR_SUBDIR:+ (member ${HF_BASELINE_TAR_SUBDIR})} -> ${TAR_X}"
  if [ -n "${HF_BASELINE_TAR_SUBDIR}" ]; then
    tar -xf "${HF_BASELINE_TAR}" -C "${TAR_X}" "${HF_BASELINE_TAR_SUBDIR%/}" || fatal "tar extract of ${HF_BASELINE_TAR_SUBDIR} failed"
  else
    tar -xf "${HF_BASELINE_TAR}" -C "${TAR_X}" || fatal "tar extract of ${HF_BASELINE_TAR} failed"
  fi
  TAR_IDX=$(find "${TAR_X}" -name model.safetensors.index.json | head -n 1 || true)
  [ -n "${TAR_IDX}" ] || fatal "no model.safetensors.index.json inside ${HF_BASELINE_TAR}"
  TAR_WDIR="$(dirname "${TAR_IDX}")"
  mv "${TAR_IDX}" "${HF_DIR}/model.safetensors.index.json"
  find "${TAR_WDIR}" -maxdepth 1 -name 'model-*.safetensors' -exec mv -t "${HF_DIR}/" {} +
  for f in config.json generation_config.json preprocessor_config.json video_preprocessor_config.json chat_template.jinja \
           tokenizer.json tokenizer_config.json vocab.json merges.txt special_tokens_map.json added_tokens.json; do
    if [ -e "${HF_BASELINE_CONFIG_DIR}/${f}" ]; then cp -nL "${HF_BASELINE_CONFIG_DIR}/${f}" "${HF_DIR}/${f}"; fi
  done
  for f in config.json tokenizer.json model.safetensors.index.json; do
    [ -f "${HF_DIR}/${f}" ] || fatal "HF tar staging lacks ${f}: ${HF_DIR}"
  done
  find "${HF_DIR}/" -maxdepth 1 -name 'model-*.safetensors' | grep -q . || fatal "HF tar staging has no model-*.safetensors in ${HF_DIR}"
  log "Staged HF tar weights: $(find "${HF_DIR}/" -maxdepth 1 -name 'model-*.safetensors' | wc -l) shards in ${HF_DIR}"
  HF_STAGE_DIR="${HF_DIR}"
fi
if [ "${MODEL_MODE}" = "hf_baseline" ]; then
  if [ -z "${HF_BASELINE_TAR}" ]; then
  HF_SRC="${HF_BASELINE_DIR%/}"
  HF_REPO_DIR="$(basename "$(dirname "$(dirname "${HF_SRC}")")")"   # models--Org--Name for a hub snapshot
  if [ -z "${HF_MODEL_ID}" ] && [[ "${HF_REPO_DIR}" == models--* ]]; then
    HF_MODEL_ID="$(printf '%s' "${HF_REPO_DIR#models--}" | sed 's#--#/#g')"
  fi
  if [ "${HF_BASELINE_COPY}" = "1" ]; then
    # Keep the hub path tail so the receipt keeps Org/Name + revision; `cp -rL` dereferences the blob symlinks.
    if [[ "${HF_REPO_DIR}" == models--* ]]; then HF_TAIL="${HF_REPO_DIR}/snapshots/$(basename "${HF_SRC}")"
    else HF_TAIL="$(basename "${HF_SRC}")"; fi
    HF_DIR="${STAGE_ROOT}/hf_baseline/${HF_TAIL}"
    [ ! -e "${HF_DIR}" ] || fatal "HF baseline staging dir already exists: ${HF_DIR}"
    mkdir -p "$(dirname "${HF_DIR}")"
    log "Copying HF baseline ${HF_SRC} -> ${HF_DIR} (cp -rL; the source is only read)"
    cp -rL "${HF_SRC}" "${HF_DIR}" || fatal "cp -rL of HF baseline ${HF_SRC} failed"
  else
    HF_DIR="${HF_SRC}"
    log "Loading HF baseline in place (read-only, HF_HUB_OFFLINE=1): ${HF_DIR}"
  fi
  fi
  [ -f "${HF_DIR}/config.json" ] || fatal "HF baseline copy lacks config.json: ${HF_DIR}"
  find "${HF_DIR}/" -maxdepth 1 -name '*.safetensors' | grep -q . || fatal "HF baseline has no *.safetensors in ${HF_DIR}"
  MODEL_ARGS=(--hf-baseline-dir "${HF_DIR}" --hf-think-mode "${HF_THINK_MODE}" --hf-processor "${HF_PROCESSOR}"
              --hf-image-size "${HF_IMAGE_SIZE}")
  if [ "${HF_FORMAT_INSTRUCTION}" = "1" ]; then MODEL_ARGS+=(--hf-format-instruction); else MODEL_ARGS+=(--no-hf-format-instruction); fi
  if [ "${HF_PREFILL_ANSWER}" = "1" ]; then MODEL_ARGS+=(--hf-prefill-answer); else MODEL_ARGS+=(--no-hf-prefill-answer); fi
  if [ -n "${HF_MODEL_ID}" ]; then MODEL_ARGS+=(--hf-model-id "${HF_MODEL_ID}"); fi
  if [ -n "${EXPECTED_HF_BASELINE_ID}" ]; then MODEL_ARGS+=(--expected-hf-baseline-id "${EXPECTED_HF_BASELINE_ID}"); fi
  MERGE_MODEL_ARGS=(--hf-baseline-dir "${HF_DIR}")
  if [ -n "${EXPECTED_HF_BASELINE_ID}" ]; then MERGE_MODEL_ARGS+=(--expected-hf-baseline-id "${EXPECTED_HF_BASELINE_ID}"); fi
  MODEL_LABEL="hf_baseline ${HF_MODEL_ID:-${HF_DIR}}"
  log "HF baseline mode: ${MODEL_LABEL} (think=${HF_THINK_MODE}, processor=${HF_PROCESSOR}, image=${HF_IMAGE_SIZE}, format_instruction=${HF_FORMAT_INSTRUCTION}, hf_prefill_answer=${HF_PREFILL_ANSWER}, max_new_tokens=${MAX_NEW_TOKENS})"
fi

# 1d. Normalized benchmark JSONL (sha-verified) + media archives for the requested benchmarks only
BENCH_DIR="${STAGE_ROOT}/bench7"
MEDIA_DIR="${STAGE_ROOT}/media"
ARC_DIR="${STAGE_ROOT}/media_arc"
mkdir -p "${BENCH_DIR}" "${MEDIA_DIR}" "${ARC_DIR}"
for b in ${BENCHMARKS//,/ }; do
  stage_verified "${GCS_MANIFESTS_URI%/}/${b}.jsonl" "${BENCH_DIR}"
done
MEDIA_TARS=()
if has_bench vsi5130 || has_bench vsti450; then MEDIA_TARS+=("vsibench_videos.tar"); fi
if has_bench revsi999; then MEDIA_TARS+=("revsi_32frame.tar"); fi
if has_bench resti_clean; then MEDIA_TARS+=("sti_bench_videos.tar"); fi
if has_bench egoexo4d_2ab; then MEDIA_TARS+=("egoexo4d_2ab_frames.tar"); fi
if has_bench dsi; then
  MEDIA_TARS+=("dsi_frames.tar")
  gcloud storage ls "${GCS_DSI_VIDEOS_TAR}" >/dev/null 2>&1 || \
    fatal "dsi needs ${GCS_DSI_VIDEOS_TAR} (DSI-Bench/videos/<aug>/..., 922 clips); dsi_frames.tar covers 8 clips. Upload it or drop dsi from BENCHMARKS"
fi
for t in ${MEDIA_TARS[@]+"${MEDIA_TARS[@]}"}; do
  log "Staging media ${t}"
  stage_verified "${GCS_MEDIA_URI%/}/${t}" "${ARC_DIR}"
  extract_archive "${ARC_DIR}/${t}" "${MEDIA_DIR}"
done
if has_bench dsi; then
  stage_verified "${GCS_DSI_VIDEOS_TAR}" "${ARC_DIR}"
  extract_archive "${ARC_DIR}/$(basename "${GCS_DSI_VIDEOS_TAR}")" "${MEDIA_DIR}"
fi
if has_bench dev_twins; then
  # K1 captures (canonical_scene -> 32-anchor frames): extract only the gold-free manifest + frames/.
  log "Staging K1 media ${GCS_K1_TAR} for dev_twins"
  stage_verified "${GCS_K1_TAR}" "${ARC_DIR}"
  mkdir -p "${MEDIA_DIR}/k1_tree"
  tar -xf "${ARC_DIR}/$(basename "${GCS_K1_TAR}")" -C "${MEDIA_DIR}/k1_tree" manifest_train_clean.json frames \
    || fatal "K1 tar lacks manifest_train_clean.json / frames/"
  [ -f "${MEDIA_DIR}/k1_tree/manifest_train_clean.json" ] || fatal "dev_twins needs ${MEDIA_DIR}/k1_tree/manifest_train_clean.json"
fi
LINEAGE_ARGS=()
if [ -n "${GCS_LINEAGE_EXCLUSIONS_URI}" ]; then
  gcloud storage cp "${GCS_LINEAGE_EXCLUSIONS_URI}" "${STAGE_ROOT}/lineage_exclusions.json"
  LINEAGE_ARGS=(--lineage-exclusions "${STAGE_ROOT}/lineage_exclusions.json")
fi
df -h /tmp

# 2. Shards: one process per GPU; SHARD_STAGGER_S between starts spreads the cold-load host-RAM peaks
SHARD_STAGGER_S="${SHARD_STAGGER_S:-15}"
[[ "${SHARD_STAGGER_S}" =~ ^[0-9]+$ ]] || fatal "SHARD_STAGGER_S must be a non-negative integer"
EVAL_EXTRA=()
if [ -n "${EVAL_EXTRA_ARGS:-}" ]; then read -r -a EVAL_EXTRA <<<"${EVAL_EXTRA_ARGS}"; fi  # e.g. --allow-count-mismatch
cd "${CODE_ROOT}"
PIDS=()
for ((i = 0; i < NUM_SHARDS; i++)); do
  if [ "${i}" -gt 0 ] && [ "${NUM_SHARDS}" -gt 1 ] && [ "${SHARD_STAGGER_S}" -gt 0 ]; then sleep "${SHARD_STAGGER_S}"; fi
  log "Launching shard ${i}/${NUM_SHARDS} on GPU ${i}"
  CUDA_VISIBLE_DEVICES="${i}" "${PYTHON_BIN}" -B -m spatial_v2.eval_7bench_qa run \
    "${MODEL_ARGS[@]}" \
    --benchmarks "${BENCHMARKS}" \
    --data-root "${BENCH_DIR}" \
    --media-root "${MEDIA_DIR}" \
    --num-views "${NUM_VIEWS}" \
    --out-dir "${OUT_DIR}" \
    --shard-idx "${i}" --num-shards "${NUM_SHARDS}" \
    --device cuda --dtype "${DTYPE}" --max-new-tokens "${MAX_NEW_TOKENS}" \
    --log-every 100 \
    ${LINEAGE_ARGS[@]+"${LINEAGE_ARGS[@]}"} \
    ${TOKENIZER_ARGS[@]+"${TOKENIZER_ARGS[@]}"} \
    ${EVAL_EXTRA[@]+"${EVAL_EXTRA[@]}"} \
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

# 3. Merge (verifies model identity: bundle SHA or HF-baseline identity, shard coverage, item-set hash, zero-tool)
"${PYTHON_BIN}" -B -m spatial_v2.eval_7bench_qa merge \
  --out-dir "${OUT_DIR}" --num-shards "${NUM_SHARDS}" \
  "${MERGE_MODEL_ARGS[@]}" >"${LOG_DIR}/merge.log" 2>&1 \
  || { tail -n 40 "${LOG_DIR}/merge.log" >&2; fatal "Merge failed"; }
cat "${OUT_DIR}/merged_tables.md"

# 4. Upload receipts + predictions + logs (fail-closed on any upload error)
tar -C "${WORK_ROOT}" -cf "${WORK_ROOT}/eval7_receipts_${RUN_ID}.tar" out logs
gcloud storage cp "${OUT_DIR}/merged_receipt.json" "${GCS_OUT_URI%/}/merged_receipt.json"
gcloud storage cp "${OUT_DIR}/merged_tables.md" "${GCS_OUT_URI%/}/merged_tables.md"
gcloud storage cp "${WORK_ROOT}/eval7_receipts_${RUN_ID}.tar" "${GCS_OUT_URI%/}/eval7_receipts_${RUN_ID}.tar"
gcloud storage ls "${GCS_OUT_URI%/}/merged_receipt.json" >/dev/null || fatal "Upload verification failed"
log "DONE: ${GCS_OUT_URI%/}/merged_receipt.json (${MODEL_LABEL})"
