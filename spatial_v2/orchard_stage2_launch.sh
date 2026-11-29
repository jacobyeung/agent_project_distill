#!/usr/bin/env bash
#SBATCH --job-name=a15_cot_aps2v2
#SBATCH --partition=advanced
#SBATCH --qos=adv_4gpu_qos
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gpus-per-node=4
#SBATCH --cpus-per-task=32
#SBATCH --mem=256G
#SBATCH --time=18:00:00
#SBATCH --output=/tmp/a15_cot_aps2v2_%j.out
#SBATCH --error=/tmp/a15_cot_aps2v2_%j.err
# ==============================================================================
# Orchard 4x H100 80GB Launcher for Spatial-V2 Stage-2 Full 9B Training (G0-v3)
# ------------------------------------------------------------------------------
# Usage:
#   # Launch audited native G0 model (arm_c_native) with winning Arm C step-1000 delta:
#   sbatch -J a15_cot_aps2c01 spatial_v2/orchard_stage2_launch.sh arm_c_native gs://.../arm_c_step1000.pt
#
#   # Launch legacy corresp_stem (Arm B) or da3_nested:
#   sbatch -J a15_cot_aps2b01 spatial_v2/orchard_stage2_launch.sh corresp_stem /tmp/stage1a_winner.pt
#
# Required inputs when SYNTHETIC_SMOKE != 1 (fail-closed; ZERO Trinity path assumptions!):
#   - INIT_CKPT (or STEP544_TAR / GCS_INIT_TAR)
#   - DA3_CKPT (or GCS_DA3_URI)
#   - ARM_C_CKPT (arg 2 or env; required for frontend=arm_c_native, passed via --arm-c-ckpt)
#   - MANIFEST_PATH, FRAMES_ROOT, EXCL_DIR (or GCS_K1_TAR staged into /tmp)
#   - E05_JSONL (or GCS_E05_URI staged into /tmp)
#
# Storage hygiene:
#   /project/community has only ~9.0 GiB free. ALL staging, caches, checkpoints,
#   and consolidated deployment bundles live strictly on compute-node /tmp and sync to GCS:
#     gs://cmu-gpucloud-jjyeung/spatial_v2/<RUN_ID>/
# ==============================================================================

set -euo pipefail

FRONTEND="${1:-${FRONTEND:-arm_c_native}}"
ARG2_CKPT="${2:-}"
if [ "${FRONTEND}" = "arm_c_native" ]; then
  ARM_C_CKPT="${ARG2_CKPT:-${ARM_C_CKPT:-}}"
  STAGE1A_CKPT="${STAGE1A_CKPT:-}"
else
  STAGE1A_CKPT="${ARG2_CKPT:-${STAGE1A_CKPT:-}}"
  ARM_C_CKPT="${ARM_C_CKPT:-}"
fi

STEPS="${STEPS:-2000}"
BATCH_SIZE="${BATCH_SIZE:-1}"
GRAD_ACCUM="${GRAD_ACCUM:-4}"
NUM_VIEWS="${NUM_VIEWS:-16}"
GRID_H="${GRID_H:-20}"
GRID_W="${GRID_W:-20}"
SEQ_LEN="${SEQ_LEN:-512}"
LM_LR="${LM_LR:-1e-5}"
FRONTEND_LR="${FRONTEND_LR:-5e-5}"
HEAD_LR="${HEAD_LR:-2e-4}"
SHARDING="${SHARDING:-fsdp2}"
PRESET="${PRESET:-spatial_v2_v1}"
ARM_C_TRUNK_MODE="${ARM_C_TRUNK_MODE:-last4}"
USE_VLA_AUX="${USE_VLA_AUX:-0}"
VLA_HEAD_MODE="${VLA_HEAD_MODE:-none}"
USE_GAUGE_TWINS="${USE_GAUGE_TWINS:-1}"
QMG_CKPT="${QMG_CKPT:-}"
GCS_QMG_URI="${GCS_QMG_URI:-}"
STAGE1B_MASK_DIR="${STAGE1B_MASK_DIR:-}"
GCS_STAGE1B_MASK_URI="${GCS_STAGE1B_MASK_URI:-}"
HAB_MULTIFOV_DIR="${HAB_MULTIFOV_DIR:-}"
GCS_HAB_MULTIFOV_URI="${GCS_HAB_MULTIFOV_URI:-}"
HAB_MIX_PROB="${HAB_MIX_PROB:-0.20}"
DYN4D_DIR="${DYN4D_DIR:-}"
GCS_DYN4D_URI="${GCS_DYN4D_URI:-}"
DYN4D_MIX_PROB="${DYN4D_MIX_PROB:-0.15}"
WHOLE_VIS_MASK_PROB="${WHOLE_VIS_MASK_PROB:-}"
SLOT_GATE_INIT="${SLOT_GATE_INIT:-}"
QMG_LOSS_WEIGHT="${QMG_LOSS_WEIGHT:-}"
ZHI_LOSS_WEIGHT="${ZHI_LOSS_WEIGHT:-}"
CANONICAL_CONTACT="${CANONICAL_CONTACT:-0}"

JOB_TAG="${SLURM_JOB_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
RUN_ID="${RUN_ID:-s2_${FRONTEND}_${JOB_TAG}}"
WORK_ROOT="${WORK_ROOT:-/tmp/a15_s2_${JOB_TAG}}"
CACHE_ROOT="${WORK_ROOT}/cache"
STAGE_ROOT="${WORK_ROOT}/stage"
DATA_ROOT="${STAGE_ROOT}/data"
OUT_DIR="${WORK_ROOT}/out/${RUN_ID}"
BUNDLE_DIR="${OUT_DIR}/consolidated_bundle"
GCS_BUCKET_PREFIX="${GCS_BUCKET_PREFIX:-gs://cmu-gpucloud-jjyeung/spatial_v2/${RUN_ID}}"

mkdir -p "${CACHE_ROOT}" "${STAGE_ROOT}" "${DATA_ROOT}" "${OUT_DIR}"

# 1. Redirect all caches & tmp dirs strictly to node-local /tmp (0 B written to /home or /project)
export TMPDIR="${CACHE_ROOT}/tmp"
export XDG_CACHE_HOME="${CACHE_ROOT}/xdg"
export HF_HOME="${CACHE_ROOT}/hf"
export HUGGINGFACE_HUB_CACHE="${CACHE_ROOT}/hf/hub"
export TORCH_HOME="${CACHE_ROOT}/torch"
export TRITON_CACHE_DIR="${CACHE_ROOT}/triton"
export PIP_CACHE_DIR="${CACHE_ROOT}/pip"
export CLOUDSDK_CONFIG="${CLOUDSDK_CONFIG:-/project/community/jjyeung/gcloud}"
export TOKENIZERS_PARALLELISM=false
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-8}"
export NCCL_DEBUG=WARN
export PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True"
mkdir -p "${TMPDIR}" "${XDG_CACHE_HOME}" "${HUGGINGFACE_HUB_CACHE}" "${TORCH_HOME}" "${TRITON_CACHE_DIR}" "${PIP_CACHE_DIR}"

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Starting Spatial-V2 Stage-2 on $(hostname -s) (Job=${JOB_TAG}, Frontend=${FRONTEND}, Sharding=${SHARDING})"
df -h /tmp

# 2. Verify >= 250 GiB free on node-local /tmp before staging weights & data
FREE_TMP_GIB=$(df -BG /tmp | awk 'NR==2 {gsub("G","",$4); print $4}')
if [ "${FREE_TMP_GIB:-0}" -lt 250 ] && [ "${SKIP_TMP_SPACE_CHECK:-0}" != "1" ]; then
  echo "FATAL: /tmp has only ${FREE_TMP_GIB} GiB free (< 250 GiB required)" >&2
  exit 1
fi

# 3. Stage step-544 Qwen3.5-9B backbone checkpoint into /tmp
INIT_CKPT="${INIT_CKPT:-${STAGE_ROOT}/step544}"
STEP544_TAR="${STEP544_TAR:-/project/community/jjyeung/okh7/i_bb09a77d/m.tar}"
if [ ! -d "${INIT_CKPT}" ] && [ -n "${GCS_INIT_TAR:-}" ]; then
  mkdir -p "${INIT_CKPT}"
  gcloud storage cp "${GCS_INIT_TAR}" "${STAGE_ROOT}/init_ckpt.tar"
  tar xf "${STAGE_ROOT}/init_ckpt.tar" -C "${INIT_CKPT}" --strip-components=1 || tar xf "${STAGE_ROOT}/init_ckpt.tar" -C "${INIT_CKPT}"
elif [ ! -d "${INIT_CKPT}" ] && [ -f "${STEP544_TAR}" ]; then
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Extracting step-544 backbone from ${STEP544_TAR} -> ${INIT_CKPT}"
  mkdir -p "${INIT_CKPT}"
  tar xf "${STEP544_TAR}" -C "${INIT_CKPT}" --strip-components=1 || tar xf "${STEP544_TAR}" -C "${INIT_CKPT}"
fi

# 4. Stage DA3-Nested checkpoint (dir or safetensors) into /tmp
DA3_CKPT="${DA3_CKPT:-${STAGE_ROOT}/da3}"
if [ ! -e "${DA3_CKPT}" ] && [ -n "${GCS_DA3_URI:-}" ]; then
  if [[ "${GCS_DA3_URI}" == *.tar* ]]; then
    mkdir -p "${DA3_CKPT}"
    gcloud storage cp "${GCS_DA3_URI}" "${STAGE_ROOT}/da3.tar"
    tar xf "${STAGE_ROOT}/da3.tar" -C "${DA3_CKPT}"
  else
    mkdir -p "$(dirname "${DA3_CKPT}")"
    gcloud storage cp -r "${GCS_DA3_URI}" "${DA3_CKPT}"
  fi
fi

# 5. Stage winning Arm C delta checkpoint (for arm_c_native) or Stage-1A checkpoint (for legacy frontends)
if [[ "${ARM_C_CKPT}" == gs://* ]]; then
  LOCAL_ARMC="${STAGE_ROOT}/arm_c_winner.pt"
  gcloud storage cp "${ARM_C_CKPT}" "${LOCAL_ARMC}"
  ARM_C_CKPT="${LOCAL_ARMC}"
fi
if [[ "${STAGE1A_CKPT}" == gs://* ]]; then
  LOCAL_S1A="${STAGE_ROOT}/stage1a_winner.pt"
  gcloud storage cp "${STAGE1A_CKPT}" "${LOCAL_S1A}"
  STAGE1A_CKPT="${LOCAL_S1A}"
fi
if [ -z "${QMG_CKPT}" ] && [ -n "${GCS_QMG_URI}" ]; then
  QMG_CKPT="${GCS_QMG_URI}"
fi
if [[ "${QMG_CKPT}" == gs://* ]]; then
  if [[ "${QMG_CKPT}" == *.tar* ]]; then
    LOCAL_QMG_DIR="${STAGE_ROOT}/qmg_ckpt"
    mkdir -p "${LOCAL_QMG_DIR}"
    gcloud storage cp "${QMG_CKPT}" "${STAGE_ROOT}/qmg_ckpt.tar"
    tar xf "${STAGE_ROOT}/qmg_ckpt.tar" -C "${LOCAL_QMG_DIR}"
    QMG_CKPT="${LOCAL_QMG_DIR}"
  else
    LOCAL_QMG="${STAGE_ROOT}/qmg_best_ckpt.pt"
    gcloud storage cp "${QMG_CKPT}" "${LOCAL_QMG}"
    QMG_CKPT="${LOCAL_QMG}"
  fi
fi

# 6. Stage real K1 training data, exclusions, E05 v2 traces, & optional Stage-1B mask / Dyn4D bundles into /tmp
if [ -n "${GCS_K1_TAR:-}" ] && [ ! -f "${DATA_ROOT}/.k1_staged" ]; then
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Staging K1 dataset tarball from ${GCS_K1_TAR} -> ${DATA_ROOT}"
  gcloud storage cp "${GCS_K1_TAR}" "${STAGE_ROOT}/k1_data.tar"
  tar xf "${STAGE_ROOT}/k1_data.tar" -C "${DATA_ROOT}"
  touch "${DATA_ROOT}/.k1_staged"
fi

MANIFEST_PATH="${MANIFEST_PATH:-${DATA_ROOT}/manifest_train_clean.json}"
FRAMES_ROOT="${FRAMES_ROOT:-${DATA_ROOT}/frames}"
GT_ROOT="${GT_ROOT:-${DATA_ROOT}/gt}"
EXCL_DIR="${EXCL_DIR:-${DATA_ROOT}/exclusions}"
E05_JSONL="${E05_JSONL:-${DATA_ROOT}/e05_v2_traces.jsonl}"

if [ ! -f "${E05_JSONL}" ] && [ -n "${GCS_E05_URI:-}" ]; then
  mkdir -p "$(dirname "${E05_JSONL}")"
  gcloud storage cp "${GCS_E05_URI}" "${E05_JSONL}"
fi
if [ -n "${GCS_STAGE1B_MASK_URI:-}" ]; then
  STAGE1B_MASK_DIR="${STAGE1B_MASK_DIR:-${DATA_ROOT}/stage1b_mask_targets}"
  if [ ! -e "${STAGE1B_MASK_DIR}" ]; then
    mkdir -p "${STAGE1B_MASK_DIR}"
    if [[ "${GCS_STAGE1B_MASK_URI}" == *.tar* ]]; then
      gcloud storage cp "${GCS_STAGE1B_MASK_URI}" "${STAGE_ROOT}/stage1b_mask_targets.tar"
      tar xf "${STAGE_ROOT}/stage1b_mask_targets.tar" -C "${STAGE1B_MASK_DIR}" --strip-components=1 || tar xf "${STAGE_ROOT}/stage1b_mask_targets.tar" -C "${STAGE1B_MASK_DIR}"
    else
      gcloud storage cp -r "${GCS_STAGE1B_MASK_URI}" "${STAGE1B_MASK_DIR}"
    fi
  fi
fi
if [ -n "${GCS_HAB_MULTIFOV_URI:-}" ]; then
  HAB_MULTIFOV_DIR="${HAB_MULTIFOV_DIR:-${DATA_ROOT}/hab_multifov}"
  if [ ! -e "${HAB_MULTIFOV_DIR}" ]; then
    mkdir -p "${HAB_MULTIFOV_DIR}"
    if [[ "${GCS_HAB_MULTIFOV_URI}" == *.tar* ]]; then
      gcloud storage cp "${GCS_HAB_MULTIFOV_URI}" "${STAGE_ROOT}/hab_multifov.tar"
      tar xf "${STAGE_ROOT}/hab_multifov.tar" -C "${HAB_MULTIFOV_DIR}" --strip-components=1 || tar xf "${STAGE_ROOT}/hab_multifov.tar" -C "${HAB_MULTIFOV_DIR}"
    else
      gcloud storage cp -r "${GCS_HAB_MULTIFOV_URI}" "${HAB_MULTIFOV_DIR}"
    fi
  fi
fi
if [ -n "${GCS_DYN4D_URI:-}" ]; then
  DYN4D_DIR="${DYN4D_DIR:-${DATA_ROOT}/dyn4d}"
  if [ ! -e "${DYN4D_DIR}" ]; then
    mkdir -p "${DYN4D_DIR}"
    if [[ "${GCS_DYN4D_URI}" == *.tar* ]]; then
      gcloud storage cp "${GCS_DYN4D_URI}" "${STAGE_ROOT}/dyn4d.tar"
      tar xf "${STAGE_ROOT}/dyn4d.tar" -C "${DYN4D_DIR}" --strip-components=1 || tar xf "${STAGE_ROOT}/dyn4d.tar" -C "${DYN4D_DIR}"
    else
      gcloud storage cp -r "${GCS_DYN4D_URI}" "${DYN4D_DIR}"
    fi
  fi
fi

# 7. Resolve Python / torchrun environment
PYTHON_BIN="${PYTHON_BIN:-$(command -v python3)}"
TORCHRUN_BIN="${TORCHRUN_BIN:-$(command -v torchrun)}"
CODE_ROOT="${CODE_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
export PYTHONPATH="${CODE_ROOT}:${PYTHONPATH:-}"

# 8. Build fail-closed CLI arguments (NEVER silently omit missing checkpoints or fall back to Trinity paths!)
EXTRA_ARGS=(--preset "${PRESET}")
if [ "${USE_VLA_AUX}" = "1" ]; then
  EXTRA_ARGS+=(--use-vla-aux --vla-head-mode "${VLA_HEAD_MODE}")
elif [ "${VLA_HEAD_MODE}" != "none" ]; then
  EXTRA_ARGS+=(--vla-head-mode "${VLA_HEAD_MODE}")
fi
if [ "${USE_GAUGE_TWINS}" = "1" ]; then
  EXTRA_ARGS+=(--use-gauge-twins)
fi
if [ "${CANONICAL_CONTACT}" = "1" ]; then
  EXTRA_ARGS+=(--canonical-contact)
fi
if [ -n "${WHOLE_VIS_MASK_PROB}" ]; then
  EXTRA_ARGS+=(--whole-vis-mask-prob "${WHOLE_VIS_MASK_PROB}")
fi
if [ -n "${SLOT_GATE_INIT}" ]; then
  EXTRA_ARGS+=(--slot-gate-init "${SLOT_GATE_INIT}")
fi
if [ -n "${QMG_LOSS_WEIGHT}" ]; then
  EXTRA_ARGS+=(--qmg-loss-weight "${QMG_LOSS_WEIGHT}")
fi
if [ -n "${ZHI_LOSS_WEIGHT}" ]; then
  EXTRA_ARGS+=(--zhi-loss-weight "${ZHI_LOSS_WEIGHT}")
fi
if [ -n "${QMG_CKPT}" ]; then
  if [ ! -e "${QMG_CKPT}" ]; then
    echo "FATAL: Explicit QMG_CKPT does not exist: ${QMG_CKPT}" >&2
    exit 1
  fi
  EXTRA_ARGS+=(--qmg-ckpt "${QMG_CKPT}")
fi

if [ "${SYNTHETIC_SMOKE:-0}" = "1" ]; then
  EXTRA_ARGS+=(--synthetic-data --init-ckpt synthetic)
  if [ -n "${ARM_C_CKPT}" ]; then
    if [ ! -f "${ARM_C_CKPT}" ]; then
      echo "FATAL: ARM_C_CKPT does not exist: ${ARM_C_CKPT}" >&2
      exit 1
    fi
    EXTRA_ARGS+=(--arm-c-ckpt "${ARM_C_CKPT}")
  fi
  if [ -n "${STAGE1A_CKPT}" ]; then
    if [ ! -f "${STAGE1A_CKPT}" ]; then
      echo "FATAL: STAGE1A_CKPT does not exist: ${STAGE1A_CKPT}" >&2
      exit 1
    fi
    EXTRA_ARGS+=(--stage1a-ckpt "${STAGE1A_CKPT}")
  fi
else
  # Fail closed on ALL required real-run checkpoints and data files (ZERO silent skips!)
  if [ ! -e "${INIT_CKPT}" ]; then
    echo "FATAL: Missing INIT_CKPT=${INIT_CKPT} (set INIT_CKPT, STEP544_TAR, or GCS_INIT_TAR)" >&2
    exit 1
  fi
  if [ ! -e "${DA3_CKPT}" ]; then
    echo "FATAL: Missing DA3_CKPT=${DA3_CKPT} (set DA3_CKPT or GCS_DA3_URI)" >&2
    exit 1
  fi
  if [ "${FRONTEND}" = "arm_c_native" ]; then
    if [ -z "${ARM_C_CKPT}" ] || [ ! -f "${ARM_C_CKPT}" ]; then
      echo "FATAL: frontend=arm_c_native requires an existing winning Arm C checkpoint as arg 2 / ARM_C_CKPT (got: '${ARM_C_CKPT}')" >&2
      exit 1
    fi
    EXTRA_ARGS+=(--arm-c-ckpt "${ARM_C_CKPT}" --arm-c-trunk-mode "${ARM_C_TRUNK_MODE}")
  elif [ -n "${STAGE1A_CKPT}" ]; then
    if [ ! -f "${STAGE1A_CKPT}" ]; then
      echo "FATAL: Explicit STAGE1A_CKPT does not exist: ${STAGE1A_CKPT}" >&2
      exit 1
    fi
    EXTRA_ARGS+=(--stage1a-ckpt "${STAGE1A_CKPT}")
  fi

  for req_file in "${MANIFEST_PATH}" "${E05_JSONL}"; do
    if [ ! -f "${req_file}" ]; then
      echo "FATAL: Required training data file not found: ${req_file} (stage via GCS_K1_TAR / GCS_E05_URI or set explicit paths)" >&2
      exit 1
    fi
  done
  for req_dir in "${FRAMES_ROOT}" "${EXCL_DIR}"; do
    if [ ! -d "${req_dir}" ]; then
      echo "FATAL: Required training data directory not found: ${req_dir} (stage via GCS_K1_TAR or set explicit paths)" >&2
      exit 1
    fi
  done

  TOKENIZER_PATH="${TOKENIZER_PATH:-${INIT_CKPT}}"
  EXTRA_ARGS+=(
    --init-ckpt "${INIT_CKPT}"
    --tokenizer-path "${TOKENIZER_PATH}"
    --da3-ckpt "${DA3_CKPT}"
    --manifest "${MANIFEST_PATH}"
    --frames-root "${FRAMES_ROOT}"
    --excl-dir "${EXCL_DIR}"
    --e05-jsonl "${E05_JSONL}"
  )
  if [ -d "${GT_ROOT}" ]; then
    EXTRA_ARGS+=(--gt-root "${GT_ROOT}")
  fi
  if [ -n "${STAGE1B_MASK_DIR}" ]; then
    if [ ! -e "${STAGE1B_MASK_DIR}" ]; then
      echo "FATAL: Explicit STAGE1B_MASK_DIR does not exist: ${STAGE1B_MASK_DIR}" >&2
      exit 1
    fi
    EXTRA_ARGS+=(--stage1b-mask-dir "${STAGE1B_MASK_DIR}")
  fi
  if [ -n "${HAB_MULTIFOV_DIR}" ]; then
    if [ ! -d "${HAB_MULTIFOV_DIR}" ]; then
      echo "FATAL: Explicit HAB_MULTIFOV_DIR does not exist: ${HAB_MULTIFOV_DIR}" >&2
      exit 1
    fi
    EXTRA_ARGS+=(--hab-multifov-dir "${HAB_MULTIFOV_DIR}" --hab-mix-prob "${HAB_MIX_PROB}")
  fi
  if [ -n "${DYN4D_DIR}" ]; then
    if [ ! -d "${DYN4D_DIR}" ]; then
      echo "FATAL: Explicit DYN4D_DIR does not exist: ${DYN4D_DIR}" >&2
      exit 1
    fi
    EXTRA_ARGS+=(--dyn4d-dir "${DYN4D_DIR}" --dyn4d-mix-prob "${DYN4D_MIX_PROB}")
  fi
fi

# 9. Launch 4x H100 FSDP2 Stage-2 training with consolidated bundle export & GCS sync
"${TORCHRUN_BIN}" \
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
  --save-every "${SAVE_EVERY:-250}" \
  --gcs-sync-uri "${GCS_BUCKET_PREFIX}" \
  --random-subsample \
  "${EXTRA_ARGS[@]}"

# 10. Final sync of logs, summary, and consolidated deployment bundle to GCS
if command -v gcloud >/dev/null 2>&1; then
  gcloud storage cp "${OUT_DIR}/run_summary.json" "${OUT_DIR}/train_log.jsonl" "${OUT_DIR}/config_summary.json" "${GCS_BUCKET_PREFIX}/" || true
  if [ -d "${BUNDLE_DIR}" ]; then
    gcloud storage cp -r "${BUNDLE_DIR}" "${GCS_BUCKET_PREFIX}/consolidated_bundle" || true
  fi
fi

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Spatial-V2 Stage-2 complete. Artifacts & consolidated bundle synced to ${GCS_BUCKET_PREFIX}"
