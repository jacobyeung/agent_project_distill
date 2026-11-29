#!/bin/bash
#SBATCH --job-name=a15_s3_v11
#SBATCH --partition=advanced
#SBATCH --qos=adv_4gpu_qos
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gpus-per-node=4
#SBATCH --cpus-per-task=32
#SBATCH --mem=512G
#SBATCH --time=18:00:00
#SBATCH --output=/tmp/a15_s3_v11_%j.out
#SBATCH --error=/tmp/a15_s3_v11_%j.err

# ==============================================================================
# Orchard 4x H100 80GB Launcher for Spatial-V2 v1.1 Stage-3 native zero-tool QA SFT
# ------------------------------------------------------------------------------
#   - Cold-loads ONE verified Stage-2 consolidated bundle (GCS_S2_BUNDLE_URI) and
#     fails closed unless da3_metric_exported=False, 72/72 FP32 GDN, FP32 rotary.
#   - Frozen base Qwen ViT + merger (bit-identical SHA-256 step 0 -> end); trains
#     vision tail LoRA, Arm C, QMG, SE(3) + relational slots, AuxSlotReadout,
#     and the LLM at low LR (2e-6 / 3e-6 / 5e-5, slot_gate x3).
#   - E05 v2 zero-tool QA + 25% geometry replay (K1 + Hab-MultiFOV + Dyn4D +
#     stage1b_mask_targets); WholeVisMask 0.25 train-only; zero <tool_obs>.
#   - G3 held-out guard: the 30 dev_twins captures (+ same-room siblings) are dropped
#     from BOTH the QA stream and K1 replay via spatial_v2/manifests/dev_twins_30_scenes.txt
#     (EXPECT_E05_ROWS=4641 = 5476 - 835). EXCLUDE_DEV_TWINS=0 restores 5476 (not for G3).
#   - Requires EXPECTED_S2_BUNDLE_SHA256 (64-hex) unless ALLOW_UNPINNED_PARENT=1.
#   - Code archive: spatial_v2_code_s3_v11.tar.zst (NEVER the Stage-2 v11 archive).
#   - Isolated offline cold-reload verification (fresh process, GPU 0, FP32,
#     KV-cache parity + live-state digest) then fail-closed GCS upload to
#     GCS_OUT_URI (default gs://cmu-gpucloud-jjyeung/spatial_v2/${RUN_ID}).
#
# Usage:
#   STEPS=20 RUN_ID=s3_v11_smoke20 EXPECTED_S2_BUNDLE_SHA256=<sha> \
#     sbatch -J a15_s3_smk20 spatial_v2/orchard_stage3_launch.sh
#   RUN_ID=s3_v11_final EXPECTED_S2_BUNDLE_SHA256=<sha> sbatch -J a15_s3_v11 spatial_v2/orchard_stage3_launch.sh
# ==============================================================================

set -euo pipefail
PASS_THROUGH_ARGS=("$@")

SHARDING="${SHARDING:-fsdp2}"
STEPS="${STEPS:-600}"
BATCH_SIZE="${BATCH_SIZE:-1}"
GRAD_ACCUM="${GRAD_ACCUM:-4}"
SEED="${SEED:-17}"
NUM_VIEWS="${NUM_VIEWS:-16}"
GRID_H="${GRID_H:-20}"
GRID_W="${GRID_W:-20}"
SEQ_LEN="${SEQ_LEN:-192}"
LM_LR="${LM_LR:-2e-6}"
FRONTEND_LR="${FRONTEND_LR:-3e-6}"
HEAD_LR="${HEAD_LR:-5e-5}"
SLOT_GATE_LR_MULT="${SLOT_GATE_LR_MULT:-3.0}"
WARMUP_STEPS="${WARMUP_STEPS:-30}"
MAX_GRAD_NORM="${MAX_GRAD_NORM:-1.0}"
WEIGHT_DECAY="${WEIGHT_DECAY:-0.01}"
FREEZE_QWEN_VISION="${FREEZE_QWEN_VISION:-1}"
USE_AUX_SLOT_READOUT="${USE_AUX_SLOT_READOUT:-1}"
AUX_SLOT_READOUT_WEIGHT="${AUX_SLOT_READOUT_WEIGHT:-0.2}"
WHOLE_VIS_MASK_PROB="${WHOLE_VIS_MASK_PROB:-0.25}"
REPLAY_FRAC="${REPLAY_FRAC:-0.25}"
USE_GAUGE_TWINS="${USE_GAUGE_TWINS:-0}"
HAB_MIX_PROB="${HAB_MIX_PROB:-0.20}"
DYN4D_MIX_PROB="${DYN4D_MIX_PROB:-0.15}"
EXCLUDE_DEV_TWINS="${EXCLUDE_DEV_TWINS:-1}"
if [ "${EXCLUDE_DEV_TWINS}" = "1" ]; then
  EXPECT_E05_ROWS="${EXPECT_E05_ROWS:-4641}"
else
  EXPECT_E05_ROWS="${EXPECT_E05_ROWS:-5476}"
fi
EXCLUDE_SCENES_FILE="${EXCLUDE_SCENES_FILE:-}"
EXPECT_EXCLUDED_SCENES="${EXPECT_EXCLUDED_SCENES:-30}"
NUM_WORKERS="${NUM_WORKERS:-4}"

E_SV="${E_SV:-/project/community/jjyeung/45e92888780e/envs/e_sv}"
PYTHON_BIN="${PYTHON_BIN:-${E_SV}/bin/python}"
B0_HF_DIR="${B0_HF_DIR:-/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a}"

GCS_DATA_BASE="${GCS_DATA_BASE:-gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1}"
GCS_CODE_TAR="${GCS_CODE_TAR:-${GCS_DATA_BASE}/spatial_v2_code_s3_v11.tar.zst}"
GCS_DA3_SRC_TAR="${GCS_DA3_SRC_TAR:-${GCS_DATA_BASE}/da3_src.tar.zst}"
GCS_DA3_DEPS_TAR="${GCS_DA3_DEPS_TAR:-${GCS_DATA_BASE}/da3_deps.tar.zst}"
GCS_K1_TAR="${GCS_K1_TAR:-${GCS_DATA_BASE}/k1_stage2_bundle.tar}"
GCS_E05_URI="${GCS_E05_URI:-${GCS_DATA_BASE}/e05_v2_all_verified.jsonl}"
GCS_STAGE1B_MASK_URI="${GCS_STAGE1B_MASK_URI:-${GCS_DATA_BASE}/stage1b_mask_targets.tar.zst}"
GCS_HAB_MULTIFOV_URI="${GCS_HAB_MULTIFOV_URI:-${GCS_DATA_BASE}/hab_multifov_train.tar.zst}"
GCS_DYN4D_TEACHERS_BASE="${GCS_DYN4D_TEACHERS_BASE:-gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1}"
GCS_DYN4D_INPUTS_BASE="${GCS_DYN4D_INPUTS_BASE:-gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_inputs_v1}"
DYN4D_SHARDS="${DYN4D_SHARDS:-shard00 shard01}"
GCS_S2_BUNDLE_URI="${GCS_S2_BUNDLE_URI:-gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/consolidated_bundle}"
EXPECTED_S2_BUNDLE_SHA256="${EXPECTED_S2_BUNDLE_SHA256:-}"

JOB_TAG="${SLURM_JOB_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
RUN_ID="${RUN_ID:-s3_v11_${JOB_TAG}}"
WORK_ROOT="${WORK_ROOT:-/tmp/a15_s3_${JOB_TAG}}"
CACHE_ROOT="${WORK_ROOT}/cache"
STAGE_ROOT="${WORK_ROOT}/stage"
DATA_ROOT="${STAGE_ROOT}/data"
OUT_DIR="${WORK_ROOT}/out/${RUN_ID}"
BUNDLE_DIR="${OUT_DIR}/consolidated_bundle"
GCS_BUCKET_PREFIX="${GCS_BUCKET_PREFIX:-${GCS_OUT_URI:-gs://cmu-gpucloud-jjyeung/spatial_v2/${RUN_ID}}}"
STAGE1B_MASK_DIR="${STAGE1B_MASK_DIR:-}"
HAB_MULTIFOV_DIR="${HAB_MULTIFOV_DIR:-}"
DYN4D_DIR="${DYN4D_DIR:-}"
mkdir -p "${CACHE_ROOT}" "${STAGE_ROOT}" "${DATA_ROOT}" "${OUT_DIR}"

extract_archive() {
  local archive="$1"
  local dest="$2"
  shift 2
  mkdir -p "${dest}"
  if [[ "${archive}" == *.tar.zst || "${archive}" == *.tzst ]]; then
    if command -v zstd >/dev/null 2>&1; then
      zstd -dc "${archive}" | tar -xf - -C "${dest}" "$@"
    else
      tar --zstd -xf "${archive}" -C "${dest}" "$@"
    fi
  else
    tar -xf "${archive}" -C "${dest}" "$@"
  fi
}

# 1. Caches & tmp strictly node-local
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
ORCH_LOG_OUT="${ORCH_LOG_OUT:-/tmp/a15_s3_v11_${SLURM_JOB_ID:-local}.out}"
ORCH_LOG_ERR="${ORCH_LOG_ERR:-/tmp/a15_s3_v11_${SLURM_JOB_ID:-local}.err}"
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
orch_log_exit() {
  local rc=$?
  trap - EXIT
  if [ -n "${ORCH_MIRROR_PID:-}" ]; then kill "${ORCH_MIRROR_PID}" 2>/dev/null || true; fi
  orch_log_flush
  exit "${rc}"
}
if [ -n "${GCS_LIVE_LOG_URI:-}" ] && [ "${ORCH_LOG_MIRROR:-1}" != "0" ]; then
  if [ -n "${ORCH_MIRROR_PID:-}" ]; then kill "${ORCH_MIRROR_PID}" 2>/dev/null || true; fi  # replace the submit helper's loop
  ( while true; do sleep 60; orch_log_flush; done ) >/dev/null 2>&1 &
  ORCH_MIRROR_PID=$!
  trap orch_log_exit EXIT
  trap 'exit 143' TERM INT
fi
# 0. Output-target guards (after the EXIT trap so every FATAL reaches GCS_LIVE_LOG_URI): never write into Stage-2 data/bundle prefixes; never clobber a sealed Stage-3 bundle.
case "${GCS_BUCKET_PREFIX}" in
  *stage2_data_v1*|*s2_v11_final*)
    echo "FATAL: GCS_BUCKET_PREFIX=${GCS_BUCKET_PREFIX} points at Stage-2 artifacts; refusing." >&2; exit 1 ;;
esac
if [ "${ALLOW_UNPINNED_PARENT:-0}" != "1" ] && [[ ! "${EXPECTED_S2_BUNDLE_SHA256}" =~ ^[0-9a-f]{64}$ ]]; then
  echo "FATAL: EXPECTED_S2_BUNDLE_SHA256 must be the 64-hex Stage-2 parent weights SHA-256 (or ALLOW_UNPINNED_PARENT=1)." >&2; exit 1
fi
case "${GCS_CODE_TAR}" in
  */spatial_v2_code_v11.tar.zst)
    echo "FATAL: GCS_CODE_TAR is the Stage-2 archive; Stage-3 requires spatial_v2_code_s3_v11.tar.zst" >&2; exit 1 ;;
esac

export TOKENIZERS_PARALLELISM=false
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"
export PYTHONUNBUFFERED=1
export PYTHONFAULTHANDLER=1
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-8}"
export NCCL_DEBUG=WARN
export PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True"
export PYTHONDONTWRITEBYTECODE=1
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
mkdir -p "${TMPDIR}" "${XDG_CACHE_HOME}" "${HUGGINGFACE_HUB_CACHE}" "${TORCH_HOME}" "${TRITON_CACHE_DIR}" "${PIP_CACHE_DIR}"

echo "[$(date -u +%FT%TZ)] Starting Spatial-V2 Stage-3 on $(hostname -s) (Job=${JOB_TAG}, Run=${RUN_ID}, Steps=${STEPS}, Out=${GCS_BUCKET_PREFIX})"
df -h /tmp

# 2. >= 300 GiB free on node-local /tmp
FREE_TMP_GIB=$(df -BG /tmp | awk 'NR==2 {gsub("G","",$4); print $4}')
if [ "${FREE_TMP_GIB:-0}" -lt 300 ] && [ "${SKIP_TMP_SPACE_CHECK:-0}" != "1" ]; then
  echo "FATAL: /tmp has only ${FREE_TMP_GIB} GiB free (< 300 GiB required)" >&2
  exit 1
fi

# 3. Pinned interpreter + gcloud
[ -x "${PYTHON_BIN}" ] || { echo "FATAL: Pinned Python binary not executable: ${PYTHON_BIN}" >&2; exit 1; }
command -v gcloud >/dev/null 2>&1 || { echo "FATAL: gcloud CLI not found" >&2; exit 1; }
if [ "${SKIP_GCS_UPLOAD:-0}" != "1" ] && [ "${ALLOW_GCS_OVERWRITE:-0}" != "1" ]; then
  if gcloud storage ls "${GCS_BUCKET_PREFIX}/consolidated_bundle/model_consolidated.safetensors" >/dev/null 2>&1; then
    echo "FATAL: ${GCS_BUCKET_PREFIX}/consolidated_bundle already sealed; set a new GCS_OUT_URI (or ALLOW_GCS_OVERWRITE=1)." >&2
    exit 1
  fi
fi

# 4. Code (Stage-3 archive only) + DA3 source/deps (architecture import only; no DA3 weights needed)
if [ -n "${CODE_ROOT:-}" ]; then
  [ -f "${CODE_ROOT}/spatial_v2/train_stage3.py" ] || { echo "FATAL: CODE_ROOT=${CODE_ROOT} lacks spatial_v2/train_stage3.py" >&2; exit 1; }
else
  CODE_STAGE="${STAGE_ROOT}/code"
  echo "[$(date -u +%FT%TZ)] Staging code archive ${GCS_CODE_TAR} -> ${CODE_STAGE}"
  gcloud storage cp "${GCS_CODE_TAR}" "${STAGE_ROOT}/spatial_v2_code_s3_v11.tar.zst"
  extract_archive "${STAGE_ROOT}/spatial_v2_code_s3_v11.tar.zst" "${CODE_STAGE}"
  if [ -f "${CODE_STAGE}/spatial_v2/train_stage3.py" ]; then
    CODE_ROOT="${CODE_STAGE}"
  else
    FOUND_TRAIN=$(find "${CODE_STAGE}" -maxdepth 3 -path '*/spatial_v2/train_stage3.py' | head -n 1 || true)
    [ -n "${FOUND_TRAIN}" ] || { echo "FATAL: spatial_v2/train_stage3.py not inside ${GCS_CODE_TAR}" >&2; exit 1; }
    CODE_ROOT="$(dirname "$(dirname "${FOUND_TRAIN}")")"
  fi
fi
echo "[$(date -u +%FT%TZ)] CODE_ROOT=${CODE_ROOT}"
if [ "${EXCLUDE_DEV_TWINS}" = "1" ]; then
  EXCLUDE_SCENES_FILE="${EXCLUDE_SCENES_FILE:-${CODE_ROOT}/spatial_v2/manifests/dev_twins_30_scenes.txt}"
  [ -f "${EXCLUDE_SCENES_FILE}" ] || { echo "FATAL: dev_twins exclusion list missing: ${EXCLUDE_SCENES_FILE}" >&2; exit 1; }
  N_EXCL=$(grep -cv '^[[:space:]]*\(#\|$\)' "${EXCLUDE_SCENES_FILE}" || true)
  [ "${N_EXCL}" = "${EXPECT_EXCLUDED_SCENES}" ] || {
    echo "FATAL: ${EXCLUDE_SCENES_FILE} lists ${N_EXCL} scenes != EXPECT_EXCLUDED_SCENES=${EXPECT_EXCLUDED_SCENES}" >&2; exit 1; }
  echo "[$(date -u +%FT%TZ)] dev_twins exclusion: ${N_EXCL} captures from ${EXCLUDE_SCENES_FILE} (EXPECT_E05_ROWS=${EXPECT_E05_ROWS})"
fi

DA3_SRC_STAGE="${STAGE_ROOT}/da3_src"
DA3_DEPS_STAGE="${STAGE_ROOT}/da3_deps"
if [ -z "${DA3_SRC_DIR:-}" ]; then
  gcloud storage cp "${GCS_DA3_SRC_TAR}" "${STAGE_ROOT}/da3_src.tar.zst"
  extract_archive "${STAGE_ROOT}/da3_src.tar.zst" "${DA3_SRC_STAGE}"
  FOUND_DA3=$(find "${DA3_SRC_STAGE}" -maxdepth 4 -type d -name 'depth_anything_3' | head -n 1 || true)
  [ -n "${FOUND_DA3}" ] || { echo "FATAL: depth_anything_3 package not inside ${GCS_DA3_SRC_TAR}" >&2; exit 1; }
  DA3_SRC_DIR="$(dirname "${FOUND_DA3}")"
fi
if [ -z "${DA3_DEPS_DIR:-}" ]; then
  gcloud storage cp "${GCS_DA3_DEPS_TAR}" "${STAGE_ROOT}/da3_deps.tar.zst"
  extract_archive "${STAGE_ROOT}/da3_deps.tar.zst" "${DA3_DEPS_STAGE}"
  FOUND_ADDICT=$(find "${DA3_DEPS_STAGE}" -maxdepth 3 -type d -name 'addict' | head -n 1 || true)
  [ -n "${FOUND_ADDICT}" ] || { echo "FATAL: addict package not inside ${GCS_DA3_DEPS_TAR}" >&2; exit 1; }
  DA3_DEPS_DIR="$(dirname "${FOUND_ADDICT}")"
fi
export PYTHONPATH="${CODE_ROOT}:${DA3_SRC_DIR}:${DA3_DEPS_DIR}:${PYTHONPATH:-}"

# 5. Import preflight BEFORE heavy downloads
"${PYTHON_BIN}" -c '
import torch, transformers, addict, depth_anything_3, spatial_v2.train_stage3, spatial_v2.stage3_data
from torch.distributed.fsdp import MixedPrecisionPolicy, fully_shard
from spatial_v2.stage2_model import SpatialV2Stage2Model, _register_fsdp2_pytree_dataclasses
_register_fsdp2_pytree_dataclasses()
assert hasattr(SpatialV2Stage2Model, "generate_zero_tool") and hasattr(SpatialV2Stage2Model, "enable_aux_slot_readout")
print(f"[preflight] OK torch={torch.__version__} transformers={transformers.__version__} s3={spatial_v2.train_stage3.__file__}")
'

# 6. Stage-2 parent bundle (fail closed on missing files / declared SHA mismatch)
S2_BUNDLE="${S2_BUNDLE:-}"
if [ -z "${S2_BUNDLE}" ]; then
  S2_BUNDLE="${STAGE_ROOT}/s2_parent/consolidated_bundle"
  mkdir -p "${STAGE_ROOT}/s2_parent"
  echo "[$(date -u +%FT%TZ)] Staging Stage-2 bundle ${GCS_S2_BUNDLE_URI} -> ${S2_BUNDLE}"
  gcloud storage cp -r "${GCS_S2_BUNDLE_URI}" "${STAGE_ROOT}/s2_parent/"
fi
for f in model_consolidated.safetensors model_config.json dtype_manifest.json; do
  [ -f "${S2_BUNDLE}/${f}" ] || { echo "FATAL: Stage-2 bundle missing ${f} at ${S2_BUNDLE}" >&2; exit 1; }
done
PARENT_SHA=$("${PYTHON_BIN}" -c 'import json,sys; print(json.load(open(sys.argv[1]))["weights_sha256"])' "${S2_BUNDLE}/dtype_manifest.json")
if [ -z "${EXPECTED_S2_BUNDLE_SHA256}" ]; then
  echo "WARNING: ALLOW_UNPINNED_PARENT=1; Stage-2 parent SHA ${PARENT_SHA} is not pinned" >&2
elif [ "${PARENT_SHA}" != "${EXPECTED_S2_BUNDLE_SHA256}" ]; then
  echo "FATAL: Stage-2 parent SHA ${PARENT_SHA} != EXPECTED_S2_BUNDLE_SHA256 ${EXPECTED_S2_BUNDLE_SHA256}" >&2; exit 1
fi
if [ -f "${S2_BUNDLE}/model_consolidated.safetensors.sha256" ]; then
  SIDE_SHA=$(awk '{print $1}' "${S2_BUNDLE}/model_consolidated.safetensors.sha256")
  [ "${SIDE_SHA}" = "${PARENT_SHA}" ] || { echo "FATAL: sidecar SHA ${SIDE_SHA} != dtype_manifest ${PARENT_SHA}" >&2; exit 1; }
fi
echo "[$(date -u +%FT%TZ)] Stage-2 parent weights_sha256=${PARENT_SHA} (full digest re-verified in Python on rank 0)"

TOKENIZER_PATH="${TOKENIZER_PATH:-}"
if [ -z "${TOKENIZER_PATH}" ]; then
  if [ -d "${S2_BUNDLE}/tokenizer" ] && [ -f "${S2_BUNDLE}/tokenizer/tokenizer.json" ]; then
    TOKENIZER_PATH="${S2_BUNDLE}/tokenizer"
  else
    TOKENIZER_PATH="${STAGE_ROOT}/tokenizer"
    mkdir -p "${TOKENIZER_PATH}"
    for f in tokenizer.json tokenizer_config.json vocab.json merges.txt special_tokens_map.json chat_template.jinja added_tokens.json; do
      if [ -e "${B0_HF_DIR}/${f}" ]; then cp -L "${B0_HF_DIR}/${f}" "${TOKENIZER_PATH}/${f}"; fi
    done
    [ -f "${TOKENIZER_PATH}/tokenizer.json" ] || { echo "FATAL: no tokenizer in Stage-2 bundle or B0 snapshot" >&2; exit 1; }
  fi
fi

# 7. Stage data: K1, E05 v2, stage1b masks, Habitat Multi-FOV, Dyn4D
if [ "${SYNTHETIC_SMOKE:-0}" != "1" ]; then
  if [ ! -f "${DATA_ROOT}/.k1_staged" ]; then
    gcloud storage cp "${GCS_K1_TAR}" "${STAGE_ROOT}/k1_stage2_bundle.tar"
    extract_archive "${STAGE_ROOT}/k1_stage2_bundle.tar" "${DATA_ROOT}"
    touch "${DATA_ROOT}/.k1_staged"
  fi
  MANIFEST_PATH="${MANIFEST_PATH:-${DATA_ROOT}/manifest_train_clean.json}"
  FRAMES_ROOT="${FRAMES_ROOT:-${DATA_ROOT}/frames}"
  GT_ROOT="${GT_ROOT:-${DATA_ROOT}/gt}"
  EXCL_DIR="${EXCL_DIR:-${DATA_ROOT}/exclusions}"
  E05_JSONL="${E05_JSONL:-${DATA_ROOT}/e05_v2_all_verified.jsonl}"
  [ -f "${E05_JSONL}" ] || gcloud storage cp "${GCS_E05_URI}" "${E05_JSONL}"
  if [ -z "${STAGE1B_MASK_DIR}" ] && [ "${GCS_STAGE1B_MASK_URI}" != "none" ]; then
    STAGE1B_MASK_DIR="${DATA_ROOT}/stage1b_mask_targets"
    if [ ! -f "${STAGE1B_MASK_DIR}/manifest_train.jsonl" ]; then
      gcloud storage cp "${GCS_STAGE1B_MASK_URI}" "${STAGE_ROOT}/stage1b_mask_targets.tar.zst"
      extract_archive "${STAGE_ROOT}/stage1b_mask_targets.tar.zst" "${STAGE1B_MASK_DIR}" --strip-components=1
    fi
  fi
  if [ -z "${HAB_MULTIFOV_DIR}" ] && [ "${GCS_HAB_MULTIFOV_URI}" != "none" ]; then
    HAB_MULTIFOV_DIR="${DATA_ROOT}/hab_multifov"
    if [ ! -f "${HAB_MULTIFOV_DIR}/manifest.jsonl" ]; then
      gcloud storage cp "${GCS_HAB_MULTIFOV_URI}" "${STAGE_ROOT}/hab_multifov_train.tar.zst"
      extract_archive "${STAGE_ROOT}/hab_multifov_train.tar.zst" "${HAB_MULTIFOV_DIR}" --strip-components=1
    fi
  fi
  if [ -z "${DYN4D_DIR}" ] && [ "${DYN4D_SHARDS}" != "none" ]; then
    DYN4D_DIR="${DATA_ROOT}/dyn4d"
    mkdir -p "${DYN4D_DIR}"
    if [ ! -f "${DYN4D_DIR}/.staged" ]; then
      : > "${DYN4D_DIR}/manifest.jsonl"
      for shard in ${DYN4D_SHARDS}; do
        gcloud storage cp "${GCS_DYN4D_TEACHERS_BASE}/${shard}/${shard}_point4d_32f.tar.zst" "${STAGE_ROOT}/${shard}_point4d_32f.tar.zst"
        extract_archive "${STAGE_ROOT}/${shard}_point4d_32f.tar.zst" "${DYN4D_DIR}"
        gcloud storage cp "${GCS_DYN4D_INPUTS_BASE}/${shard}_inputs.tar" "${STAGE_ROOT}/${shard}_inputs.tar"
        extract_archive "${STAGE_ROOT}/${shard}_inputs.tar" "${DYN4D_DIR}"
        if [ -f "${DYN4D_DIR}/MANIFEST.jsonl" ]; then
          cat "${DYN4D_DIR}/MANIFEST.jsonl" >> "${DYN4D_DIR}/manifest.jsonl"
        fi
      done
      touch "${DYN4D_DIR}/.staged"
    fi
  fi
fi

# 8. Trainer CLI
EXTRA_ARGS=(
  --init-bundle "${S2_BUNDLE}"
  --tokenizer-path "${TOKENIZER_PATH}"
  --seed "${SEED}"
  --warmup-steps "${WARMUP_STEPS}"
  --max-grad-norm "${MAX_GRAD_NORM}"
  --weight-decay "${WEIGHT_DECAY}"
  --slot-gate-lr-mult "${SLOT_GATE_LR_MULT}"
  --whole-vis-mask-prob "${WHOLE_VIS_MASK_PROB}"
  --replay-frac "${REPLAY_FRAC}"
  --num-workers "${NUM_WORKERS}"
)
if [ "${FREEZE_QWEN_VISION}" = "1" ]; then
  EXTRA_ARGS+=(--freeze-qwen-vision)
else
  EXTRA_ARGS+=(--no-freeze-qwen-vision)
fi
if [ "${USE_AUX_SLOT_READOUT}" = "1" ]; then
  EXTRA_ARGS+=(--use-aux-slot-readout --aux-slot-readout-weight "${AUX_SLOT_READOUT_WEIGHT}")
fi
if [ "${USE_GAUGE_TWINS}" = "1" ]; then
  EXTRA_ARGS+=(--use-gauge-twins)
fi
if [ "${SYNTHETIC_SMOKE:-0}" = "1" ]; then
  EXTRA_ARGS+=(--synthetic-data)
else
  for req_file in "${MANIFEST_PATH}" "${E05_JSONL}"; do
    [ -f "${req_file}" ] || { echo "FATAL: Required training file not found: ${req_file}" >&2; exit 1; }
  done
  for req_dir in "${FRAMES_ROOT}" "${EXCL_DIR}" "${GT_ROOT}"; do
    [ -d "${req_dir}" ] || { echo "FATAL: Required training directory not found: ${req_dir}" >&2; exit 1; }
  done
  EXTRA_ARGS+=(
    --manifest "${MANIFEST_PATH}"
    --frames-root "${FRAMES_ROOT}"
    --gt-root "${GT_ROOT}"
    --excl-dir "${EXCL_DIR}"
    --e05-jsonl "${E05_JSONL}"
    --expect-e05-rows "${EXPECT_E05_ROWS}"
    --random-subsample
  )
  if [ -n "${EXCLUDE_SCENES_FILE}" ]; then
    EXTRA_ARGS+=(--exclude-scenes-file "${EXCLUDE_SCENES_FILE}")
  fi
  if [ -n "${EXCLUDE_E05_QIDS_FILE:-}" ]; then
    EXTRA_ARGS+=(--exclude-e05-qids-file "${EXCLUDE_E05_QIDS_FILE}")
  fi
  if [ -n "${STAGE1B_MASK_DIR}" ]; then
    [ -f "${STAGE1B_MASK_DIR}/manifest_train.jsonl" ] && [ -d "${STAGE1B_MASK_DIR}/masks" ] || {
      echo "FATAL: Incomplete STAGE1B_MASK_DIR=${STAGE1B_MASK_DIR}" >&2; exit 1;
    }
    EXTRA_ARGS+=(--stage1b-mask-dir "${STAGE1B_MASK_DIR}")
  fi
  if [ -n "${HAB_MULTIFOV_DIR}" ]; then
    [ -f "${HAB_MULTIFOV_DIR}/manifest.jsonl" ] && [ -d "${HAB_MULTIFOV_DIR}/clips" ] || {
      echo "FATAL: Incomplete HAB_MULTIFOV_DIR=${HAB_MULTIFOV_DIR}" >&2; exit 1;
    }
    EXTRA_ARGS+=(--hab-multifov-dir "${HAB_MULTIFOV_DIR}" --hab-mix-prob "${HAB_MIX_PROB}")
  fi
  if [ -n "${DYN4D_DIR}" ]; then
    [ -d "${DYN4D_DIR}/point4d_32" ] && [ -d "${DYN4D_DIR}/frames32" ] || {
      echo "FATAL: Incomplete DYN4D_DIR=${DYN4D_DIR} (need point4d_32/ and frames32/)" >&2; exit 1;
    }
    EXTRA_ARGS+=(--dyn4d-dir "${DYN4D_DIR}" --dyn4d-mix-prob "${DYN4D_MIX_PROB}")
  fi
fi

# 9. 4x H100 FSDP2 Stage-3 training
echo "[$(date -u +%FT%TZ)] Launching ${NGPUS:-4}x H100 Stage-3 training..."
"${PYTHON_BIN}" -m torch.distributed.run \
  --standalone \
  --nproc_per_node="${NGPUS:-4}" \
  -m spatial_v2.train_stage3 \
  --sharding "${SHARDING}" \
  --out-dir "${OUT_DIR}" \
  --export-bundle-dir "${BUNDLE_DIR}" \
  --steps "${STEPS}" \
  --batch-size "${BATCH_SIZE}" \
  --grad-accum "${GRAD_ACCUM}" \
  --num-views "${NUM_VIEWS}" \
  --grid-h "${GRID_H}" \
  --grid-w "${GRID_W}" \
  --seq-len "${SEQ_LEN}" \
  --lm-lr "${LM_LR}" \
  --frontend-lr "${FRONTEND_LR}" \
  --head-lr "${HEAD_LR}" \
  "${EXTRA_ARGS[@]}" \
  "${PASS_THROUGH_ARGS[@]}"

# 10. Isolated offline cold-reload verification (fresh process, GPU 0, FP32)
[ -f "${BUNDLE_DIR}/manifest.json" ] || { echo "FATAL: Sealed Stage-3 bundle missing manifest.json: ${BUNDLE_DIR}" >&2; exit 1; }
echo "[$(date -u +%FT%TZ)] Isolated offline cold-reload verification of ${BUNDLE_DIR}..."
CUDA_VISIBLE_DEVICES="${VERIFY_GPU:-0}" "${PYTHON_BIN}" -B -m spatial_v2.train_stage3 \
  --verify-bundle "${BUNDLE_DIR}" \
  --verify-device "${VERIFY_DEVICE:-cuda:0}" \
  --verify-dtype "${VERIFY_DTYPE:-fp32}" \
  --expected-parent-sha256 "${PARENT_SHA}" \
  --live-digest "${OUT_DIR}/live_state_digest.json" \
  --verify-out-json "${OUT_DIR}/cold_reload_receipt.json"
[ -f "${OUT_DIR}/cold_reload_receipt.json" ] || { echo "FATAL: verification receipt missing" >&2; exit 1; }

# 11. Fail-closed GCS upload (no `|| true`)
if [ "${SKIP_GCS_UPLOAD:-0}" != "1" ]; then
  WEIGHTS="${BUNDLE_DIR}/model_consolidated.safetensors"
  [ -f "${WEIGHTS}" ] || { echo "FATAL: Missing ${WEIGHTS}" >&2; exit 1; }
  sha256sum "${WEIGHTS}" > "${WEIGHTS}.sha256"
  LOCAL_SHA=$(awk '{print $1}' "${WEIGHTS}.sha256")
  MAN_SHA=$("${PYTHON_BIN}" -c 'import json,sys; print(json.load(open(sys.argv[1]))["weights_sha256"])' "${BUNDLE_DIR}/manifest.json")
  [ "${LOCAL_SHA}" = "${MAN_SHA}" ] || { echo "FATAL: weights sha ${LOCAL_SHA} != manifest ${MAN_SHA}" >&2; exit 1; }
  gcloud storage cp \
    "${OUT_DIR}/run_summary.json" \
    "${OUT_DIR}/train_log.jsonl" \
    "${OUT_DIR}/config_summary.json" \
    "${OUT_DIR}/live_state_digest.json" \
    "${OUT_DIR}/cold_reload_receipt.json" \
    "${GCS_BUCKET_PREFIX}/"
  gcloud storage cp -r "${BUNDLE_DIR}" "${GCS_BUCKET_PREFIX}/"
  for obj in run_summary.json cold_reload_receipt.json consolidated_bundle/manifest.json \
             consolidated_bundle/model_consolidated.safetensors consolidated_bundle/model_consolidated.safetensors.sha256; do
    gcloud storage ls "${GCS_BUCKET_PREFIX}/${obj}" >/dev/null || { echo "FATAL: remote ${obj} missing" >&2; exit 1; }
  done
  LOCAL_BYTES=$(stat -c%s "${WEIGHTS}")
  REMOTE_BYTES=$(gcloud storage du "${GCS_BUCKET_PREFIX}/consolidated_bundle/model_consolidated.safetensors" | awk '{print $1}')
  if [ "${LOCAL_BYTES}" != "${REMOTE_BYTES}" ]; then
    echo "FATAL: remote weights size ${REMOTE_BYTES} != local ${LOCAL_BYTES}" >&2
    exit 1
  fi
  echo "[$(date -u +%FT%TZ)] Verified GCS upload (${REMOTE_BYTES} bytes, sha256=${LOCAL_SHA}) at ${GCS_BUCKET_PREFIX}/consolidated_bundle"
fi

echo "[$(date -u +%FT%TZ)] Spatial-V2 Stage-3 complete: ${GCS_BUCKET_PREFIX}"
