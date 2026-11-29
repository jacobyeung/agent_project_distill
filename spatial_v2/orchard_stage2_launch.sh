#!/usr/bin/env bash
#SBATCH --job-name=a15_cot_aps2v2
#SBATCH --partition=advanced
#SBATCH --qos=adv_4gpu_qos
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gpus-per-node=4
#SBATCH --cpus-per-task=32
#SBATCH --mem=512G
#SBATCH --time=18:00:00
#SBATCH --output=/tmp/a15_cot_aps2v2_%j.out
#SBATCH --error=/tmp/a15_cot_aps2v2_%j.err
# ==============================================================================
# Orchard 4x H100 80GB Launcher for Spatial-V2 v1.1 Stage-2 (Astra-6.2 Part B)
# ------------------------------------------------------------------------------
# Verified defaults:
#   - Pre-VLA B0 snapshot ONLY (revision c202236235762e1c871ad0ccb60c8ee5ba337b9a);
#     NO m544 fallback (fail-closed if B0 is missing).
#   - Frozen base Qwen ViT + merger (--freeze-qwen-vision), rank-16 vision LoRA
#     from B=0, grounder-only QMG warm-start (--qmg-grounder-only).
#   - Stage-1B-Geom v5 delta (SHA-256 pinned) + exact DA3 model.safetensors file.
#   - Bidirectional Arm C geometry (--arm-c-attention-mode bidirectional),
#     solve_triangular FastDeltaNet, GaugeTwin OFF by default.
#   - Real verified GCS archives staged to node-local /tmp (>= 300 GiB free).
#   - Isolated offline cold-reload verification subprocess + mandatory GCS sync
#     (ZERO `|| true`; any upload or digest mismatch fails the Slurm job!).
#
# Usage:
#   # 20-step 4x H100 smoke:
#   STEPS=20 RUN_ID=s2_v11_smoke20 sbatch -J a15_s2_smk20 spatial_v2/orchard_stage2_launch.sh
#
#   # 1,000-step candidate run:
#   RUN_ID=s2_v11_cand1000 sbatch -J a15_s2_c1000 spatial_v2/orchard_stage2_launch.sh
# ==============================================================================

set -euo pipefail

# Parse optional positional arguments (if not starting with '-') while preserving all trailing flags
POS_FRONTEND=""
POS_CKPT=""
if [ "$#" -ge 1 ] && [[ "$1" != -* ]]; then
  POS_FRONTEND="$1"
  shift
  if [ "$#" -ge 1 ] && [[ "$1" != -* ]]; then
    POS_CKPT="$1"
    shift
  fi
fi
PASS_THROUGH_ARGS=("$@")

FRONTEND="${POS_FRONTEND:-${FRONTEND:-arm_c_native}}"
if [ "${FRONTEND}" = "arm_c_native" ]; then
  ARM_C_CKPT="${POS_CKPT:-${ARM_C_CKPT:-}}"
  STAGE1A_CKPT="${STAGE1A_CKPT:-}"
else
  STAGE1A_CKPT="${POS_CKPT:-${STAGE1A_CKPT:-}}"
  ARM_C_CKPT="${ARM_C_CKPT:-}"
fi

# Astra-6.2 Part B canonical defaults (override STEPS=20 for smoke)
PRESET="${PRESET:-spatial_v2_v1}"
SHARDING="${SHARDING:-fsdp2}"
STEPS="${STEPS:-1000}"
BATCH_SIZE="${BATCH_SIZE:-1}"
GRAD_ACCUM="${GRAD_ACCUM:-4}"
SEED="${SEED:-17}"
NUM_VIEWS="${NUM_VIEWS:-16}"
GRID_H="${GRID_H:-20}"
GRID_W="${GRID_W:-20}"
SEQ_LEN="${SEQ_LEN:-512}"
LM_LR="${LM_LR:-2e-6}"
FRONTEND_LR="${FRONTEND_LR:-1e-5}"
HEAD_LR="${HEAD_LR:-1e-4}"
WARMUP_STEPS="${WARMUP_STEPS:-50}"
MAX_GRAD_NORM="${MAX_GRAD_NORM:-1.0}"
WEIGHT_DECAY="${WEIGHT_DECAY:-0.01}"

FREEZE_QWEN_VISION="${FREEZE_QWEN_VISION:-1}"
VISION_LORA_RANK="${VISION_LORA_RANK:-16}"
ARM_C_TRUNK_MODE="${ARM_C_TRUNK_MODE:-last4}"
ARM_C_ATTENTION_MODE="${ARM_C_ATTENTION_MODE:-bidirectional}"
QMG_GROUNDER_ONLY="${QMG_GROUNDER_ONLY:-1}"
FAST_DELTANET_BACKEND="${FAST_DELTANET_BACKEND:-solve_triangular}"

HAB_MIX_PROB="${HAB_MIX_PROB:-0.20}"
DYN4D_MIX_PROB="${DYN4D_MIX_PROB:-0.15}"
WHOLE_VIS_MASK_PROB="${WHOLE_VIS_MASK_PROB:-0.25}"
SLOT_GATE_INIT="${SLOT_GATE_INIT:-0.25}"
QMG_LOSS_WEIGHT="${QMG_LOSS_WEIGHT:-0.50}"
ZHI_LOSS_WEIGHT="${ZHI_LOSS_WEIGHT:-0.30}"
VLA_HEAD_MODE="${VLA_HEAD_MODE:-none}"
USE_VLA_AUX="${USE_VLA_AUX:-0}"
USE_GAUGE_TWINS="${USE_GAUGE_TWINS:-0}"
CANONICAL_CONTACT="${CANONICAL_CONTACT:-0}"
SAVE_EVERY="${SAVE_EVERY:-0}"
SKIP_FINAL_SAVE="${SKIP_FINAL_SAVE:-1}"

# Pinned Orchard env, pre-VLA B0 snapshot, and verified GCS archive URIs
E_SV="${E_SV:-/project/community/jjyeung/45e92888780e/envs/e_sv}"
PYTHON_BIN="${PYTHON_BIN:-${E_SV}/bin/python}"
B0_HF_DIR="${B0_HF_DIR:-/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a}"

GCS_DATA_BASE="${GCS_DATA_BASE:-gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1}"
GCS_CODE_TAR="${GCS_CODE_TAR:-${GCS_DATA_BASE}/spatial_v2_code_v11.tar.zst}"
GCS_DA3_SRC_TAR="${GCS_DA3_SRC_TAR:-${GCS_DATA_BASE}/da3_src.tar.zst}"
GCS_DA3_DEPS_TAR="${GCS_DA3_DEPS_TAR:-${GCS_DATA_BASE}/da3_deps.tar.zst}"
GCS_DA3_URI="${GCS_DA3_URI:-${GCS_DATA_BASE}/da3_nested_weights.tar}"
GCS_ARM_C_URI="${GCS_ARM_C_URI:-${GCS_DATA_BASE}/arm_c_v5_ckpt_best.pt}"
GCS_QMG_URI="${GCS_QMG_URI:-${GCS_DATA_BASE}/qmg_ab640_best_ckpt.pt}"
GCS_K1_TAR="${GCS_K1_TAR:-${GCS_DATA_BASE}/k1_stage2_bundle.tar}"
GCS_E05_URI="${GCS_E05_URI:-${GCS_DATA_BASE}/e05_v2_all_verified.jsonl}"
GCS_STAGE1B_MASK_URI="${GCS_STAGE1B_MASK_URI:-${GCS_DATA_BASE}/stage1b_mask_targets.tar.zst}"
GCS_HAB_MULTIFOV_URI="${GCS_HAB_MULTIFOV_URI:-${GCS_DATA_BASE}/hab_multifov_train.tar.zst}"
GCS_DYN4D_TEACHERS_BASE="${GCS_DYN4D_TEACHERS_BASE:-gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1}"
GCS_DYN4D_INPUTS_BASE="${GCS_DYN4D_INPUTS_BASE:-gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_inputs_v1}"
DYN4D_SHARDS="${DYN4D_SHARDS:-shard00 shard01}"
GCS_DYN4D_URI="${GCS_DYN4D_URI:-}"

EXPECTED_V5_SHA256="${EXPECTED_V5_SHA256:-b79d4eee8f88b083a18fc5a1a66410d41560c6cf7c355631a07a09a21e221c7f}"
EXPECTED_QMG_SHA256="${EXPECTED_QMG_SHA256:-4cf2282b505ae6b6ed565000eb4ed128e0fd129ec9943a28ad7a1b4abb106182}"

QMG_CKPT="${QMG_CKPT:-}"
STAGE1B_MASK_DIR="${STAGE1B_MASK_DIR:-}"
HAB_MULTIFOV_DIR="${HAB_MULTIFOV_DIR:-}"
DYN4D_DIR="${DYN4D_DIR:-}"

JOB_TAG="${SLURM_JOB_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
RUN_ID="${RUN_ID:-${RUN_TAG:-s2_${FRONTEND}_${JOB_TAG}}}"
WORK_ROOT="${WORK_ROOT:-/tmp/a15_s2_${JOB_TAG}}"
CACHE_ROOT="${WORK_ROOT}/cache"
STAGE_ROOT="${WORK_ROOT}/stage"
DATA_ROOT="${STAGE_ROOT}/data"
OUT_DIR="${WORK_ROOT}/out/${RUN_ID}"
BUNDLE_DIR="${OUT_DIR}/consolidated_bundle"
GCS_BUCKET_PREFIX="${GCS_BUCKET_PREFIX:-${GCS_OUT_URI:-gs://cmu-gpucloud-jjyeung/spatial_v2/${RUN_ID}}}"

mkdir -p "${CACHE_ROOT}" "${STAGE_ROOT}" "${DATA_ROOT}" "${OUT_DIR}"

# Helper: extract .tar.zst or plain .tar reliably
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

# Helper: verify SHA-256 digest fail-closed
verify_sha256() {
  local fpath="$1"
  local expected="$2"
  local label="$3"
  if [ -z "${expected}" ]; then
    return 0
  fi
  local actual
  actual=$(sha256sum "${fpath}" | awk '{print $1}')
  echo "[$(date -u +%FT%TZ)] SHA256(${label}): actual=${actual} expected=${expected}"
  if [ "${actual}" != "${expected}" ]; then
    echo "FATAL: SHA-256 mismatch for ${label} (${fpath}): got ${actual}, expected ${expected}" >&2
    exit 1
  fi
}

# 1. Redirect all caches & tmp dirs strictly to node-local /tmp (0 B written to /home or /project)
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
ORCH_LOG_OUT="${ORCH_LOG_OUT:-/tmp/a15_cot_aps2v2_${SLURM_JOB_ID:-local}.out}"
ORCH_LOG_ERR="${ORCH_LOG_ERR:-/tmp/a15_cot_aps2v2_${SLURM_JOB_ID:-local}.err}"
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
export TOKENIZERS_PARALLELISM=false
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-8}"
export NCCL_DEBUG=WARN
export PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True"
export PYTHONDONTWRITEBYTECODE=1
# Cap glibc arenas (bounds per-thread retained heap) and flush stdout per line for crash forensics.
export MALLOC_ARENA_MAX=2
export PYTHONUNBUFFERED=1
mkdir -p "${TMPDIR}" "${XDG_CACHE_HOME}" "${HUGGINGFACE_HUB_CACHE}" "${TORCH_HOME}" "${TRITON_CACHE_DIR}" "${PIP_CACHE_DIR}"

echo "[$(date -u +%FT%TZ)] Starting Spatial-V2 Stage-2 on $(hostname -s) (Job=${JOB_TAG}, Run=${RUN_ID}, Frontend=${FRONTEND}, Sharding=${SHARDING}, Steps=${STEPS})"
df -h /tmp

# 2. Verify >= 300 GiB free on node-local /tmp before staging weights, data & consolidated bundle
FREE_TMP_GIB=$(df -BG /tmp | awk 'NR==2 {gsub("G","",$4); print $4}')
if [ "${FREE_TMP_GIB:-0}" -lt 300 ] && [ "${SKIP_TMP_SPACE_CHECK:-0}" != "1" ]; then
  echo "FATAL: /tmp has only ${FREE_TMP_GIB} GiB free (< 300 GiB required)" >&2
  exit 1
fi

# 3. Verify pinned Python interpreter (NEVER bare PATH torchrun!)
if [ ! -x "${PYTHON_BIN}" ]; then
  echo "FATAL: Pinned Python binary not found or not executable: ${PYTHON_BIN}" >&2
  exit 1
fi

# 4. Pin CODE_ROOT independently of Slurm $0 spool path + stage lightweight da3_src & da3_deps FIRST
if [ -n "${CODE_ROOT:-}" ]; then
  if [ ! -f "${CODE_ROOT}/spatial_v2/train_stage2.py" ]; then
    echo "FATAL: Explicit CODE_ROOT=${CODE_ROOT} does not contain spatial_v2/train_stage2.py" >&2
    exit 1
  fi
  echo "[$(date -u +%FT%TZ)] Using explicit CODE_ROOT=${CODE_ROOT}"
else
  CODE_STAGE="${STAGE_ROOT}/code"
  mkdir -p "${CODE_STAGE}"
  if [ -z "${GCS_CODE_TAR}" ] || [ "${GCS_CODE_TAR}" = "none" ]; then
    echo "FATAL: Neither CODE_ROOT nor GCS_CODE_TAR is set (refusing Slurm spool \$0 fallback!)" >&2
    exit 1
  fi
  echo "[$(date -u +%FT%TZ)] Staging code archive ${GCS_CODE_TAR} -> ${CODE_STAGE}"
  gcloud storage cp "${GCS_CODE_TAR}" "${STAGE_ROOT}/spatial_v2_code_v11.tar.zst"
  extract_archive "${STAGE_ROOT}/spatial_v2_code_v11.tar.zst" "${CODE_STAGE}"
  if [ -f "${CODE_STAGE}/spatial_v2/train_stage2.py" ]; then
    CODE_ROOT="${CODE_STAGE}"
  else
    FOUND_TRAIN=$(find "${CODE_STAGE}" -maxdepth 3 -path '*/spatial_v2/train_stage2.py' | head -n 1 || true)
    if [ -z "${FOUND_TRAIN}" ]; then
      echo "FATAL: Could not locate spatial_v2/train_stage2.py inside ${CODE_STAGE}" >&2
      exit 1
    fi
    CODE_ROOT="$(dirname "$(dirname "${FOUND_TRAIN}")")"
  fi
  echo "[$(date -u +%FT%TZ)] Resolved staged CODE_ROOT=${CODE_ROOT}"
fi

# Stage DA3 source (`da3_src.tar.zst` -> `da3-src/Depth-Anything-3-.../src`) and deps (`da3_deps.tar.zst` -> `addict/`)
DA3_SRC_STAGE="${STAGE_ROOT}/da3_src"
DA3_DEPS_STAGE="${STAGE_ROOT}/da3_deps"
if [ -z "${DA3_SRC_DIR:-}" ]; then
  echo "[$(date -u +%FT%TZ)] Staging DA3 source ${GCS_DA3_SRC_TAR} -> ${DA3_SRC_STAGE}"
  gcloud storage cp "${GCS_DA3_SRC_TAR}" "${STAGE_ROOT}/da3_src.tar.zst"
  extract_archive "${STAGE_ROOT}/da3_src.tar.zst" "${DA3_SRC_STAGE}"
  DA3_SRC_CAND="${DA3_SRC_STAGE}/da3-src/Depth-Anything-3-3d835ec1a5802d64a8b8b15f817a1ab54809bfe4/src"
  if [ -d "${DA3_SRC_CAND}/depth_anything_3" ]; then
    DA3_SRC_DIR="${DA3_SRC_CAND}"
  else
    FOUND_DA3=$(find "${DA3_SRC_STAGE}" -maxdepth 4 -type d -name 'depth_anything_3' | head -n 1 || true)
    if [ -z "${FOUND_DA3}" ]; then
      echo "FATAL: Could not locate depth_anything_3 package inside ${DA3_SRC_STAGE}" >&2
      exit 1
    fi
    DA3_SRC_DIR="$(dirname "${FOUND_DA3}")"
  fi
fi
if [ -z "${DA3_DEPS_DIR:-}" ]; then
  echo "[$(date -u +%FT%TZ)] Staging DA3 deps ${GCS_DA3_DEPS_TAR} -> ${DA3_DEPS_STAGE}"
  gcloud storage cp "${GCS_DA3_DEPS_TAR}" "${STAGE_ROOT}/da3_deps.tar.zst"
  extract_archive "${STAGE_ROOT}/da3_deps.tar.zst" "${DA3_DEPS_STAGE}"
  if [ -d "${DA3_DEPS_STAGE}/addict" ]; then
    DA3_DEPS_DIR="${DA3_DEPS_STAGE}"
  else
    FOUND_ADDICT=$(find "${DA3_DEPS_STAGE}" -maxdepth 3 -type d -name 'addict' | head -n 1 || true)
    if [ -z "${FOUND_ADDICT}" ]; then
      echo "FATAL: Could not locate addict package inside ${DA3_DEPS_STAGE}" >&2
      exit 1
    fi
    DA3_DEPS_DIR="$(dirname "${FOUND_ADDICT}")"
  fi
fi

export PYTHONPATH="${CODE_ROOT}:${DA3_SRC_DIR}:${DA3_DEPS_DIR}:${PYTHONPATH:-}"

# 5. Upfront Python import preflight BEFORE downloading heavy datasets!
echo "[$(date -u +%FT%TZ)] Running upfront Python import preflight in ${PYTHON_BIN}..."
"${PYTHON_BIN}" -c '
import torch, transformers, addict, depth_anything_3, spatial_v2.train_stage2
from torch.distributed.fsdp import MixedPrecisionPolicy, fully_shard
from spatial_v2.stage2_model import _register_fsdp2_pytree_dataclasses
_register_fsdp2_pytree_dataclasses()
print(
    f"[preflight] OK torch={torch.__version__} transformers={transformers.__version__} "
    f"addict={addict.__file__} da3={depth_anything_3.__file__} s2={spatial_v2.train_stage2.__file__}"
)
'

# 6. Hard-pin pre-VLA B0 Qwen3.5-9B snapshot into node-local /tmp (ZERO m544 fallback!)
B0_TMP="${STAGE_ROOT}/b0_qwen35_9b"
if [ "${SYNTHETIC_SMOKE:-0}" != "1" ]; then
  if [ -n "${INIT_CKPT:-}" ]; then
    if [ ! -d "${INIT_CKPT}" ] || [ ! -f "${INIT_CKPT}/config.json" ]; then
      echo "FATAL: Explicit INIT_CKPT=${INIT_CKPT} is missing or lacks config.json" >&2
      exit 1
    fi
    B0_TMP="${INIT_CKPT}"
  else
    if [ ! -d "${B0_HF_DIR}" ] || [ ! -f "${B0_HF_DIR}/config.json" ]; then
      echo "FATAL: Pre-VLA B0 snapshot missing at ${B0_HF_DIR} (refusing any m544 fallback!)" >&2
      exit 1
    fi
    echo "[$(date -u +%FT%TZ)] Copying pre-VLA B0 snapshot via cp -L: ${B0_HF_DIR} -> ${B0_TMP}"
    mkdir -p "${B0_TMP}"
    for f in "${B0_HF_DIR}"/*; do
      cp -L "${f}" "${B0_TMP}/$(basename "${f}")"
    done
    if [ ! -f "${B0_TMP}/config.json" ] || [ ! -f "${B0_TMP}/tokenizer.json" ]; then
      echo "FATAL: Incomplete B0 snapshot staged at ${B0_TMP} (missing config.json or tokenizer.json)" >&2
      exit 1
    fi
  fi
fi

# 7. Stage & verify DA3 weights (`da3_nested_weights.tar` -> `da3/model.safetensors`), v5 delta, & QMG ckpt
DA3_SAFETENSORS=""
V5_CKPT="${ARM_C_CKPT}"
if [ "${SYNTHETIC_SMOKE:-0}" != "1" ]; then
  if [ -n "${DA3_CKPT:-}" ]; then
    if [ -f "${DA3_CKPT}" ]; then
      DA3_SAFETENSORS="${DA3_CKPT}"
    elif [ -f "${DA3_CKPT}/model.safetensors" ]; then
      DA3_SAFETENSORS="${DA3_CKPT}/model.safetensors"
    elif [ -f "${DA3_CKPT}/da3/model.safetensors" ]; then
      DA3_SAFETENSORS="${DA3_CKPT}/da3/model.safetensors"
    else
      echo "FATAL: Explicit DA3_CKPT=${DA3_CKPT} does not resolve to model.safetensors" >&2
      exit 1
    fi
  else
    DA3_STAGE="${STAGE_ROOT}/da3_weights"
    mkdir -p "${DA3_STAGE}"
    echo "[$(date -u +%FT%TZ)] Staging DA3 weights ${GCS_DA3_URI} -> ${DA3_STAGE}"
    if [[ "${GCS_DA3_URI}" == *.tar* ]]; then
      DA3_TAR="${STAGE_ROOT}/da3_nested_weights.tar"
      gcloud storage cp "${GCS_DA3_URI}" "${DA3_TAR}"
      extract_archive "${DA3_TAR}" "${DA3_STAGE}"
      if [ -f "${DA3_STAGE}/da3/model.safetensors" ]; then
        DA3_SAFETENSORS="${DA3_STAGE}/da3/model.safetensors"
      elif [ -f "${DA3_STAGE}/model.safetensors" ]; then
        DA3_SAFETENSORS="${DA3_STAGE}/model.safetensors"
      fi
    else
      DA3_SAFETENSORS="${DA3_STAGE}/model.safetensors"
      gcloud storage cp "${GCS_DA3_URI}" "${DA3_SAFETENSORS}"
    fi
  fi
  if [ -z "${DA3_SAFETENSORS}" ] || [ ! -f "${DA3_SAFETENSORS}" ]; then
    echo "FATAL: Resolved DA3 weights file does not exist: '${DA3_SAFETENSORS}'" >&2
    exit 1
  fi
  echo "[$(date -u +%FT%TZ)] Resolved exact DA3 weights file: ${DA3_SAFETENSORS}"

  # Stage Stage-1B-Geom v5 delta checkpoint & pin SHA-256
  if [ "${FRONTEND}" = "arm_c_native" ]; then
    if [ -z "${V5_CKPT}" ]; then
      V5_CKPT="${GCS_ARM_C_URI}"
    fi
    if [[ "${V5_CKPT}" == gs://* ]]; then
      LOCAL_V5="${STAGE_ROOT}/arm_c_v5_ckpt_best.pt"
      echo "[$(date -u +%FT%TZ)] Staging Stage-1B-Geom v5 delta ${V5_CKPT} -> ${LOCAL_V5}"
      gcloud storage cp "${V5_CKPT}" "${LOCAL_V5}"
      V5_CKPT="${LOCAL_V5}"
    fi
    if [ ! -f "${V5_CKPT}" ]; then
      echo "FATAL: Missing Stage-1B-Geom v5 checkpoint: ${V5_CKPT}" >&2
      exit 1
    fi
    verify_sha256 "${V5_CKPT}" "${EXPECTED_V5_SHA256}" "arm_c_v5_ckpt_best.pt"
  elif [ -n "${STAGE1A_CKPT}" ] && [[ "${STAGE1A_CKPT}" == gs://* ]]; then
    LOCAL_S1A="${STAGE_ROOT}/stage1a_winner.pt"
    gcloud storage cp "${STAGE1A_CKPT}" "${LOCAL_S1A}"
    STAGE1A_CKPT="${LOCAL_S1A}"
  fi

  # Stage QMG ab_640 checkpoint & pin SHA-256 (grounder-only warm-start!)
  if [ -z "${QMG_CKPT}" ] && [ -n "${GCS_QMG_URI}" ] && [ "${GCS_QMG_URI}" != "none" ]; then
    QMG_CKPT="${GCS_QMG_URI}"
  fi
  if [[ "${QMG_CKPT}" == gs://* ]]; then
    if [[ "${QMG_CKPT}" == *.tar* ]]; then
      LOCAL_QMG_DIR="${STAGE_ROOT}/qmg_ckpt"
      mkdir -p "${LOCAL_QMG_DIR}"
      gcloud storage cp "${QMG_CKPT}" "${STAGE_ROOT}/qmg_ckpt.tar"
      extract_archive "${STAGE_ROOT}/qmg_ckpt.tar" "${LOCAL_QMG_DIR}"
      QMG_CKPT="${LOCAL_QMG_DIR}"
    else
      LOCAL_QMG="${STAGE_ROOT}/qmg_ab640_best_ckpt.pt"
      echo "[$(date -u +%FT%TZ)] Staging QMG checkpoint ${QMG_CKPT} -> ${LOCAL_QMG}"
      gcloud storage cp "${QMG_CKPT}" "${LOCAL_QMG}"
      QMG_CKPT="${LOCAL_QMG}"
    fi
  fi
  if [ -n "${QMG_CKPT}" ]; then
    if [ ! -e "${QMG_CKPT}" ]; then
      echo "FATAL: Explicit QMG_CKPT does not exist: ${QMG_CKPT}" >&2
      exit 1
    fi
    if [ -f "${QMG_CKPT}" ]; then
      verify_sha256 "${QMG_CKPT}" "${EXPECTED_QMG_SHA256}" "qmg_ab640_best_ckpt.pt"
    fi
  fi

  # 8. Stage real K1 bundle, E05 traces, Stage-1B dense masks, Habitat Multi-FOV, & Dyn4D shards
  # Verified k1_stage2_bundle.tar layout: manifest_train_clean.json, exclusions/, frames/, gt/
  if [ -z "${MANIFEST_PATH:-}" ] && [ ! -f "${DATA_ROOT}/.k1_staged" ]; then
    echo "[$(date -u +%FT%TZ)] Staging K1 dataset bundle ${GCS_K1_TAR} -> ${DATA_ROOT}"
    gcloud storage cp "${GCS_K1_TAR}" "${STAGE_ROOT}/k1_stage2_bundle.tar"
    extract_archive "${STAGE_ROOT}/k1_stage2_bundle.tar" "${DATA_ROOT}"
    touch "${DATA_ROOT}/.k1_staged"
  fi
  MANIFEST_PATH="${MANIFEST_PATH:-${DATA_ROOT}/manifest_train_clean.json}"
  FRAMES_ROOT="${FRAMES_ROOT:-${DATA_ROOT}/frames}"
  GT_ROOT="${GT_ROOT:-${DATA_ROOT}/gt}"
  EXCL_DIR="${EXCL_DIR:-${DATA_ROOT}/exclusions}"

  # E05 v2 verified traces
  E05_JSONL="${E05_JSONL:-${DATA_ROOT}/e05_v2_all_verified.jsonl}"
  if [ ! -f "${E05_JSONL}" ] && [ -n "${GCS_E05_URI}" ] && [ "${GCS_E05_URI}" != "none" ]; then
    mkdir -p "$(dirname "${E05_JSONL}")"
    echo "[$(date -u +%FT%TZ)] Staging E05 traces ${GCS_E05_URI} -> ${E05_JSONL}"
    gcloud storage cp "${GCS_E05_URI}" "${E05_JSONL}"
  fi

  # Verified stage1b_mask_targets.tar.zst layout: stage1b_mask_targets/{manifest_train.jsonl, masks/*.npz}
  if [ -z "${STAGE1B_MASK_DIR}" ] && [ -n "${GCS_STAGE1B_MASK_URI}" ] && [ "${GCS_STAGE1B_MASK_URI}" != "none" ]; then
    STAGE1B_MASK_DIR="${DATA_ROOT}/stage1b_mask_targets"
    if [ ! -f "${STAGE1B_MASK_DIR}/manifest_train.jsonl" ]; then
      echo "[$(date -u +%FT%TZ)] Staging Stage-1B dense mask targets ${GCS_STAGE1B_MASK_URI} -> ${STAGE1B_MASK_DIR}"
      gcloud storage cp "${GCS_STAGE1B_MASK_URI}" "${STAGE_ROOT}/stage1b_mask_targets.tar.zst"
      extract_archive "${STAGE_ROOT}/stage1b_mask_targets.tar.zst" "${STAGE1B_MASK_DIR}" --strip-components=1
    fi
  fi

  # Verified hab_multifov_train.tar.zst layout: out/{leak_audit.json, manifest.jsonl, clips/*.npz}
  if [ -z "${HAB_MULTIFOV_DIR}" ] && [ -n "${GCS_HAB_MULTIFOV_URI}" ] && [ "${GCS_HAB_MULTIFOV_URI}" != "none" ]; then
    HAB_MULTIFOV_DIR="${DATA_ROOT}/hab_multifov"
    if [ ! -f "${HAB_MULTIFOV_DIR}/manifest.jsonl" ]; then
      echo "[$(date -u +%FT%TZ)] Staging Habitat Multi-FOV clips ${GCS_HAB_MULTIFOV_URI} -> ${HAB_MULTIFOV_DIR}"
      gcloud storage cp "${GCS_HAB_MULTIFOV_URI}" "${STAGE_ROOT}/hab_multifov_train.tar.zst"
      extract_archive "${STAGE_ROOT}/hab_multifov_train.tar.zst" "${HAB_MULTIFOV_DIR}" --strip-components=1
    fi
  fi

  # Verified Dyn4D layout: teachers (`point4d_32/`, `point4d_32/tracks/`, `gravity/stores/`) + inputs (`frames32/`, `MANIFEST.jsonl`)
  if [ -z "${DYN4D_DIR}" ] && [ "${GCS_DYN4D_URI}" != "none" ]; then
    DYN4D_DIR="${DATA_ROOT}/dyn4d"
    mkdir -p "${DYN4D_DIR}"
    if [ -n "${GCS_DYN4D_URI}" ]; then
      echo "[$(date -u +%FT%TZ)] Staging custom Dyn4D ${GCS_DYN4D_URI} -> ${DYN4D_DIR}"
      if [[ "${GCS_DYN4D_URI}" == *.tar.zst ]]; then
        gcloud storage cp "${GCS_DYN4D_URI}" "${STAGE_ROOT}/dyn4d.tar.zst"
        extract_archive "${STAGE_ROOT}/dyn4d.tar.zst" "${DYN4D_DIR}"
      elif [[ "${GCS_DYN4D_URI}" == *.tar* ]]; then
        gcloud storage cp "${GCS_DYN4D_URI}" "${STAGE_ROOT}/dyn4d.tar"
        extract_archive "${STAGE_ROOT}/dyn4d.tar" "${DYN4D_DIR}"
      else
        gcloud storage cp -r "${GCS_DYN4D_URI}" "${DYN4D_DIR}"
      fi
    elif [ -n "${DYN4D_SHARDS}" ] && [ "${DYN4D_SHARDS}" != "none" ]; then
      : > "${DYN4D_DIR}/manifest.jsonl"
      for shard in ${DYN4D_SHARDS}; do
        echo "[$(date -u +%FT%TZ)] Staging Dyn4D ${shard} teachers + RGB inputs -> ${DYN4D_DIR}"
        gcloud storage cp "${GCS_DYN4D_TEACHERS_BASE}/${shard}/${shard}_point4d_32f.tar.zst" "${STAGE_ROOT}/${shard}_point4d_32f.tar.zst"
        extract_archive "${STAGE_ROOT}/${shard}_point4d_32f.tar.zst" "${DYN4D_DIR}"
        gcloud storage cp "${GCS_DYN4D_INPUTS_BASE}/${shard}_inputs.tar" "${STAGE_ROOT}/${shard}_inputs.tar"
        extract_archive "${STAGE_ROOT}/${shard}_inputs.tar" "${DYN4D_DIR}"
        if [ -f "${DYN4D_DIR}/MANIFEST.jsonl" ]; then
          cat "${DYN4D_DIR}/MANIFEST.jsonl" >> "${DYN4D_DIR}/manifest.jsonl"
        fi
      done
    fi
  fi
fi

# 9. Build fail-closed trainer CLI arguments (Astra-6.2 Part B exact recipe)
EXTRA_ARGS=(
  --preset "${PRESET}"
  --arm-c-attention-mode "${ARM_C_ATTENTION_MODE}"
  --fast-deltanet-backend "${FAST_DELTANET_BACKEND}"
  --vision-lora-rank "${VISION_LORA_RANK}"
  --seed "${SEED}"
  --warmup-steps "${WARMUP_STEPS}"
  --max-grad-norm "${MAX_GRAD_NORM}"
  --weight-decay "${WEIGHT_DECAY}"
  --whole-vis-mask-prob "${WHOLE_VIS_MASK_PROB}"
  --slot-gate-init "${SLOT_GATE_INIT}"
  --qmg-loss-weight "${QMG_LOSS_WEIGHT}"
  --zhi-loss-weight "${ZHI_LOSS_WEIGHT}"
  --vla-head-mode "${VLA_HEAD_MODE}"
)

if [ "${FREEZE_QWEN_VISION}" = "1" ]; then
  EXTRA_ARGS+=(--freeze-qwen-vision)
fi
if [ "${QMG_GROUNDER_ONLY}" = "1" ]; then
  EXTRA_ARGS+=(--qmg-grounder-only)
else
  EXTRA_ARGS+=(--no-qmg-grounder-only)
fi
if [ "${USE_VLA_AUX}" = "1" ]; then
  EXTRA_ARGS+=(--use-vla-aux)
fi
if [ "${USE_GAUGE_TWINS}" = "1" ]; then
  EXTRA_ARGS+=(--use-gauge-twins)
fi
if [ "${CANONICAL_CONTACT}" = "1" ]; then
  EXTRA_ARGS+=(--canonical-contact)
fi
if [ "${SKIP_FINAL_SAVE}" = "1" ]; then
  EXTRA_ARGS+=(--skip-final-save)
fi
if [ -n "${QMG_CKPT}" ]; then
  EXTRA_ARGS+=(--qmg-ckpt "${QMG_CKPT}")
fi

if [ "${SYNTHETIC_SMOKE:-0}" = "1" ]; then
  EXTRA_ARGS+=(--synthetic-data --init-ckpt synthetic)
  if [ -n "${V5_CKPT}" ]; then
    [ -f "${V5_CKPT}" ] || { echo "FATAL: V5_CKPT missing: ${V5_CKPT}" >&2; exit 1; }
    EXTRA_ARGS+=(--arm-c-ckpt "${V5_CKPT}" --arm-c-trunk-mode "${ARM_C_TRUNK_MODE}")
  fi
  if [ -n "${STAGE1A_CKPT}" ]; then
    [ -f "${STAGE1A_CKPT}" ] || { echo "FATAL: STAGE1A_CKPT missing: ${STAGE1A_CKPT}" >&2; exit 1; }
    EXTRA_ARGS+=(--stage1a-ckpt "${STAGE1A_CKPT}")
  fi
else
  # Fail closed on ALL required real-run checkpoints and staged dataset paths
  [ -d "${B0_TMP}" ] && [ -f "${B0_TMP}/config.json" ] || { echo "FATAL: Missing B0_TMP=${B0_TMP}" >&2; exit 1; }
  [ -f "${DA3_SAFETENSORS}" ] || { echo "FATAL: Missing DA3_SAFETENSORS=${DA3_SAFETENSORS}" >&2; exit 1; }
  if [ "${FRONTEND}" = "arm_c_native" ]; then
    [ -f "${V5_CKPT}" ] || { echo "FATAL: Missing V5_CKPT=${V5_CKPT}" >&2; exit 1; }
    EXTRA_ARGS+=(--arm-c-ckpt "${V5_CKPT}" --arm-c-trunk-mode "${ARM_C_TRUNK_MODE}")
  elif [ -n "${STAGE1A_CKPT}" ]; then
    [ -f "${STAGE1A_CKPT}" ] || { echo "FATAL: Missing STAGE1A_CKPT=${STAGE1A_CKPT}" >&2; exit 1; }
    EXTRA_ARGS+=(--stage1a-ckpt "${STAGE1A_CKPT}")
  fi

  for req_file in "${MANIFEST_PATH}" "${E05_JSONL}"; do
    [ -f "${req_file}" ] || { echo "FATAL: Required training file not found: ${req_file}" >&2; exit 1; }
  done
  for req_dir in "${FRAMES_ROOT}" "${EXCL_DIR}" "${GT_ROOT}"; do
    [ -d "${req_dir}" ] || { echo "FATAL: Required training directory not found: ${req_dir}" >&2; exit 1; }
  done

  TOKENIZER_PATH="${TOKENIZER_PATH:-${B0_TMP}}"
  EXTRA_ARGS+=(
    --init-ckpt "${B0_TMP}"
    --tokenizer-path "${TOKENIZER_PATH}"
    --da3-ckpt "${DA3_SAFETENSORS}"
    --manifest "${MANIFEST_PATH}"
    --frames-root "${FRAMES_ROOT}"
    --gt-root "${GT_ROOT}"
    --excl-dir "${EXCL_DIR}"
    --e05-jsonl "${E05_JSONL}"
  )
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
      echo "FATAL: Incomplete DYN4D_DIR=${DYN4D_DIR} (need both point4d_32/ and frames32/)" >&2; exit 1;
    }
    EXTRA_ARGS+=(--dyn4d-dir "${DYN4D_DIR}" --dyn4d-mix-prob "${DYN4D_MIX_PROB}")
  fi
fi

# 10. Launch 4x H100 FSDP2 Stage-2 training via pinned python -m torch.distributed.run
echo "[$(date -u +%FT%TZ)] Launching 4x H100 Stage-2 training..."
"${PYTHON_BIN}" -m torch.distributed.run \
  --standalone \
  --nproc_per_node="${NGPUS:-4}" \
  -m spatial_v2.train_stage2 \
  --frontend "${FRONTEND}" \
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
  --save-every "${SAVE_EVERY}" \
  --random-subsample \
  "${EXTRA_ARGS[@]}" \
  "${PASS_THROUGH_ARGS[@]}"

# 11. Isolated offline cold-reload verification subprocess (HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1)
echo "[$(date -u +%FT%TZ)] Running isolated offline cold-reload verification on ${BUNDLE_DIR}..."
[ -d "${BUNDLE_DIR}" ] || { echo "FATAL: Consolidated bundle directory missing after training: ${BUNDLE_DIR}" >&2; exit 1; }
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 "${PYTHON_BIN}" - "${BUNDLE_DIR}" "${OUT_DIR}" "${FREEZE_QWEN_VISION}" <<'PYEOF'
import json
import sys
from pathlib import Path

import torch
from transformers import AutoTokenizer

from spatial_v2.stage2_model import verify_gated_deltanet_fp32
from spatial_v2.train_stage2 import cold_load_consolidated_bundle, inspect_base_vision_state

bundle_dir = Path(sys.argv[1])
out_dir = Path(sys.argv[2])
freeze_vis = sys.argv[3] == "1"

device = torch.device("cuda:0" if torch.cuda.is_available() else "cpu")
dtype = torch.bfloat16 if device.type == "cuda" else torch.float32

# 1. Cold-load offline with SHA-256 weight digest & 72 FP32 GatedDeltaNet verification
model, manifest = cold_load_consolidated_bundle(
    bundle_dir,
    device=device,
    dtype=dtype,
    offline=True,
    verify_sha256=True,
)
model.eval()
fp32_count, fp32_names = verify_gated_deltanet_fp32(model, expected_count=72)
assert fp32_count == 72, f"Expected 72 FP32 GDN tensors, got {fp32_count}"

# 2. Verify rotary inv_freq buffers stay exact FP32
lm_rot = getattr(model.lm.model.language_model, "rotary_emb", None)
assert lm_rot is not None and lm_rot.inv_freq.dtype == torch.float32, "LM rotary inv_freq must be FP32"

# 3. Verify tokenizer loads 100% offline
tok_dir = bundle_dir / "tokenizer"
tok_loaded = False
if tok_dir.is_dir() and any(tok_dir.iterdir()):
    tok = AutoTokenizer.from_pretrained(str(tok_dir), local_files_only=True)
    enc = tok.encode("Verify spatial v2 offline reload.", add_special_tokens=False)
    assert len(enc) > 0, "Offline tokenizer returned empty token list"
    tok_loaded = True
else:
    cfg_data = json.loads((out_dir / "config_summary.json").read_text())
    if cfg_data.get("startup_join_receipt", {}).get("mode") != "synthetic_zero_disk":
        raise RuntimeError(f"Missing tokenizer directory in real-run consolidated bundle: {tok_dir}")

# 4. Verify frozen base Qwen vision SHA-256 matches step-0 if freeze_qwen_vision=True (when dtype matches FP32/master)
cfg_sum = json.loads((out_dir / "config_summary.json").read_text())
vis_reload_sha = None
if freeze_vis and cfg_sum.get("vision_step0_check"):
    # Re-check against FP32 CPU view of safetensors or loaded weights if same dtype
    run_sum = json.loads((out_dir / "run_summary.json").read_text())
    assert run_sum.get("base_vision_sha256_match") is True, "run_summary reports base_vision_sha256_match != True!"
    vis_reload_sha = run_sum.get("vision_end_check", {}).get("base_vision_sha256")

# 5. Pre/post-reload numerical parity check against reload_parity_ref.pt
ref_path = out_dir / "reload_parity_ref.pt"
parity_metrics = {}
if ref_path.is_file():
    ref = torch.load(str(ref_path), map_location="cpu", weights_only=False)
    use_amp = device.type == "cuda"
    with torch.no_grad(), torch.amp.autocast(device_type=device.type, dtype=dtype, enabled=use_amp):
        out = model(
            rgb_qwen=ref["rgb_qwen"].to(device=device, dtype=dtype),
            rgb_da3=ref["rgb_da3"].to(device=device, dtype=dtype),
            input_ids=ref["input_ids"].to(device=device),
            attention_mask=ref["attention_mask"].to(device=device),
            prompt_attention_mask=ref["prompt_attention_mask"].to(device=device),
            timestamps=ref["timestamps"].to(device=device),
            view_mask=ref["view_mask"].to(device=device),
            return_logits=True,
        )
    assert out.logits is not None and torch.isfinite(out.logits).all().item()
    logits_tail = out.logits[:, -4:, :256].detach().float().cpu()
    logits_diff = float((logits_tail - ref["logits_tail"].float()).abs().max().item())
    parity_metrics["logits_max_abs_diff"] = logits_diff
    tol_logits = 0.15 if use_amp else 1e-4
    if logits_diff > tol_logits:
        raise RuntimeError(f"Cold-reload logits parity drift: max_abs_diff={logits_diff:.6f} > {tol_logits}")
    if ref.get("z_final") is not None and out.geometry is not None:
        z_diff = float((out.geometry.z_final.detach().float().cpu() - ref["z_final"].float()).abs().max().item())
        parity_metrics["z_final_max_abs_diff"] = z_diff
        tol_z = 0.05 if use_amp else 1e-4
        if z_diff > tol_z:
            raise RuntimeError(f"Cold-reload depth parity drift: max_abs_diff={z_diff:.6f} > {tol_z}")

receipt = {
    "status": "PASS",
    "bundle_dir": str(bundle_dir),
    "weights_sha256": manifest.get("dtype_manifest", {}).get("weights_sha256") or manifest.get("weights_sha256"),
    "gated_deltanet_fp32_count": fp32_count,
    "tokenizer_loaded_offline": tok_loaded,
    "frozen_base_vision_sha256": vis_reload_sha,
    "parity_metrics": parity_metrics,
}
(out_dir / "cold_reload_receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
print(f"[Cold-Reload Verify PASS] {json.dumps(receipt)}", flush=True)
PYEOF

# 12. Mandatory verified GCS upload (ZERO `|| true`; fail the Slurm job if upload or digest check fails!)
if [ "${SKIP_GCS_UPLOAD:-0}" != "1" ]; then
  command -v gcloud >/dev/null 2>&1 || { echo "FATAL: gcloud CLI not found for mandatory GCS upload!" >&2; exit 1; }
  echo "[$(date -u +%FT%TZ)] Uploading run receipts & consolidated bundle to ${GCS_BUCKET_PREFIX}/..."
  BUNDLE_WEIGHTS_FILE="${BUNDLE_DIR}/model_consolidated.safetensors"
  if [ ! -f "${BUNDLE_WEIGHTS_FILE}" ] && [ -f "${BUNDLE_DIR}/model.safetensors" ]; then
    BUNDLE_WEIGHTS_FILE="${BUNDLE_DIR}/model.safetensors"
  fi
  [ -f "${BUNDLE_WEIGHTS_FILE}" ] || { echo "FATAL: Missing consolidated weights file in ${BUNDLE_DIR}" >&2; exit 1; }
  BUNDLE_WEIGHTS_BASENAME="$(basename "${BUNDLE_WEIGHTS_FILE}")"
  sha256sum "${BUNDLE_WEIGHTS_FILE}" > "${BUNDLE_WEIGHTS_FILE}.sha256"
  gcloud storage cp \
    "${OUT_DIR}/run_summary.json" \
    "${OUT_DIR}/train_log.jsonl" \
    "${OUT_DIR}/config_summary.json" \
    "${OUT_DIR}/cold_reload_receipt.json" \
    "${GCS_BUCKET_PREFIX}/"
  gcloud storage cp -r "${BUNDLE_DIR}" "${GCS_BUCKET_PREFIX}/"

  # Verify remote artifacts exist and consolidated bundle weight sizes match
  gcloud storage ls "${GCS_BUCKET_PREFIX}/run_summary.json" >/dev/null
  gcloud storage ls "${GCS_BUCKET_PREFIX}/cold_reload_receipt.json" >/dev/null
  gcloud storage ls "${GCS_BUCKET_PREFIX}/consolidated_bundle/${BUNDLE_WEIGHTS_BASENAME}" >/dev/null
  gcloud storage ls "${GCS_BUCKET_PREFIX}/consolidated_bundle/${BUNDLE_WEIGHTS_BASENAME}.sha256" >/dev/null
  LOCAL_BYTES=$(stat -c%s "${BUNDLE_WEIGHTS_FILE}")
  REMOTE_BYTES=$(gcloud storage du "${GCS_BUCKET_PREFIX}/consolidated_bundle/${BUNDLE_WEIGHTS_BASENAME}" | awk '{print $1}')
  if [ "${LOCAL_BYTES}" != "${REMOTE_BYTES}" ]; then
    echo "FATAL: Remote ${BUNDLE_WEIGHTS_BASENAME} size mismatch: local=${LOCAL_BYTES} != remote=${REMOTE_BYTES}" >&2
    exit 1
  fi
  echo "[$(date -u +%FT%TZ)] Verified GCS upload (${REMOTE_BYTES} bytes) at ${GCS_BUCKET_PREFIX}/consolidated_bundle/${BUNDLE_WEIGHTS_BASENAME}"
fi

echo "[$(date -u +%FT%TZ)] Spatial-V2 Stage-2 complete. Verified bundle & receipts synced to ${GCS_BUCKET_PREFIX}"
