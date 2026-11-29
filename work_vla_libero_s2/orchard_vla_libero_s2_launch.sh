#!/usr/bin/env bash
#SBATCH --job-name=a15_cot_apvla2
#SBATCH --partition=advanced
#SBATCH --qos=adv_4gpu_qos
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gpus-per-node=4
#SBATCH --cpus-per-task=32
#SBATCH --mem=512G
#SBATCH --time=18:00:00
#SBATCH --output=/tmp/a15_cot_apvla2_%j.out
#SBATCH --error=/tmp/a15_cot_apvla2_%j.err
# ==============================================================================
# Orchard 4x H100 80GB Launcher: Spatial-V2 Stage-4 LIBERO-Spatial VLA
# Fine-Tuning (Canonical Contact Conditioning + Paired +Cam Consistency) &
# Zero-Demo LIBERO-Plus +Cam Pose-Free Closed-Loop Evaluation
# ------------------------------------------------------------------------------
# Single-checkpoint E2E contract:
#   - Cold-loads ANY sealed Spatial-V2 bundle (QA-sealed or VLA-sealed) from GCS
#     or local /tmp, attaches QwenOFTHead + CanonicalContactHead (`r_target`),
#     trains with FSDP2 FP32 master weights (72/72 fp32 GatedDeltaNet preserved),
#     and exports ONE self-contained deployment bundle (zero external tools!).
#   - Storage hygiene: ALL staging, caches, checkpoints, and bundles stay on
#     node-local /tmp (>= 250 GiB guard) and sync cleanly to GCS.
#
# Usage:
#   sbatch \
#     --export=ALL,GCS_SEALED_BUNDLE=gs://cmu-gpucloud-jjyeung/spatial_v2/<run>/consolidated_bundle,GCS_LIBERO_TAR=gs://cmu-gpucloud-jjyeung/vla_libero/datasets/libero_spatial_lerobot.tar,SUBSET=d5_s0,STEPS=10000 \
#     work_vla_libero_s2/orchard_vla_libero_s2_launch.sh
# ==============================================================================

set -euo pipefail

SUBSET="${SUBSET:-d5_s0}"
STEPS="${STEPS:-10000}"
WARMUP_STEPS="${WARMUP_STEPS:-300}"
BATCH_SIZE="${BATCH_SIZE:-4}"
GRAD_ACCUM="${GRAD_ACCUM:-4}"       # 4 GPUs x 4 bs x 4 ga = global batch 64 (matched to B0/B1!)
LM_LR="${LM_LR:-1e-5}"
FRONTEND_LR="${FRONTEND_LR:-2e-5}"
HEAD_LR="${HEAD_LR:-2e-4}"
LAMBDA_PAIR="${LAMBDA_PAIR:-0.35}"
LAMBDA_CONTACT="${LAMBDA_CONTACT:-0.50}"
QWEN_SIZE="${QWEN_SIZE:-320}"
DA3_SIZE="${DA3_SIZE:-280}"
SEED="${SEED:-17}"
SHARDING="${SHARDING:-fsdp2}"
RUN_EVAL="${RUN_EVAL:-1}"
EVAL_CELLS="${EVAL_CELLS:-libero_spatial:50,plus_camera:libero_spatial}"
FAST_DELTANET_BACKEND="${FAST_DELTANET_BACKEND:-triton_fwdsub}"
ACTION_EXIT_LAYER="${ACTION_EXIT_LAYER:-24}"

JOB_TAG="${SLURM_JOB_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
RUN_ID="${RUN_ID:-s4_vla2_${SUBSET}_s${SEED}_${JOB_TAG}}"
WORK_ROOT="${WORK_ROOT:-/tmp/a15_vla2_${JOB_TAG}}"
CACHE_ROOT="${WORK_ROOT}/cache"
STAGE_ROOT="${WORK_ROOT}/stage"
OUT_DIR="${WORK_ROOT}/out/${RUN_ID}"
EXPORT_BUNDLE_DIR="${OUT_DIR}/vla_consolidated_bundle"
EVAL_DIR="${OUT_DIR}/eval"
GCS_OUT_PREFIX="${GCS_OUT_PREFIX:-gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/${RUN_ID}}"

mkdir -p "${CACHE_ROOT}" "${STAGE_ROOT}" "${OUT_DIR}" "${EVAL_DIR}"

# 1. Redirect all caches & temp dirs strictly to node-local /tmp (0 B written to /home or /project)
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
ORCH_LOG_OUT="${ORCH_LOG_OUT:-/tmp/a15_cot_apvla2_${SLURM_JOB_ID:-local}.out}"
ORCH_LOG_ERR="${ORCH_LOG_ERR:-/tmp/a15_cot_apvla2_${SLURM_JOB_ID:-local}.err}"
orch_log_flush() {
  [ -n "${GCS_LIVE_LOG_URI:-}" ] || return 0
  local base="${GCS_LIVE_LOG_URI%/}/job_${SLURM_JOB_ID:-local}"
  if [ -f "${ORCH_LOG_OUT}" ]; then gcloud storage cp "${ORCH_LOG_OUT}" "${base}.out" >/dev/null 2>&1 || true; fi
  if [ -f "${ORCH_LOG_ERR}" ]; then gcloud storage cp "${ORCH_LOG_ERR}" "${base}.err" >/dev/null 2>&1 || true; fi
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
mkdir -p "${TMPDIR}" "${XDG_CACHE_HOME}" "${HUGGINGFACE_HUB_CACHE}" "${TORCH_HOME}" "${TRITON_CACHE_DIR}" "${PIP_CACHE_DIR}"

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Starting Spatial-V2 Stage-4 LIBERO VLA on $(hostname -s) (Job=${JOB_TAG}, Subset=${SUBSET}, Steps=${STEPS})"
df -h /tmp

# 2. Enforce >= 250 GiB free on node-local /tmp before staging sealed bundle + LIBERO demos
FREE_TMP_GIB=$(df -BG /tmp | awk 'NR==2 {gsub("G","",$4); print $4}')
if [ "${FREE_TMP_GIB:-0}" -lt 250 ] && [ "${SKIP_TMP_SPACE_CHECK:-0}" != "1" ]; then
  echo "FATAL: /tmp has only ${FREE_TMP_GIB} GiB free (< 250 GiB required)" >&2
  exit 1
fi

# 3. Stage sealed Spatial-V2 single-checkpoint bundle from GCS into /tmp
SEALED_BUNDLE_DIR="${SEALED_BUNDLE_DIR:-${STAGE_ROOT}/sealed_bundle}"
if [ ! -d "${SEALED_BUNDLE_DIR}" ] && [ -n "${GCS_SEALED_BUNDLE:-}" ]; then
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Pulling sealed Spatial-V2 bundle from ${GCS_SEALED_BUNDLE} -> ${SEALED_BUNDLE_DIR}"
  mkdir -p "${SEALED_BUNDLE_DIR}"
  if [[ "${GCS_SEALED_BUNDLE}" == *.tar* ]]; then
    gcloud storage cp "${GCS_SEALED_BUNDLE}" "${STAGE_ROOT}/sealed_bundle.tar"
    tar xf "${STAGE_ROOT}/sealed_bundle.tar" -C "${SEALED_BUNDLE_DIR}" --strip-components=1 || tar xf "${STAGE_ROOT}/sealed_bundle.tar" -C "${SEALED_BUNDLE_DIR}"
  else
    gcloud storage cp -r "${GCS_SEALED_BUNDLE}/*" "${SEALED_BUNDLE_DIR}/"
  fi
fi

# 4. Stage LIBERO-Spatial demos (LeRobot parquet+mp4, HDF5, or where_frames NPZ) into /tmp
LIBERO_DATA_DIR="${LIBERO_DATA_DIR:-${STAGE_ROOT}/libero_spatial}"
if [ ! -d "${LIBERO_DATA_DIR}" ] && [ -n "${GCS_LIBERO_TAR:-}" ]; then
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Pulling LIBERO-Spatial demos from ${GCS_LIBERO_TAR} -> ${LIBERO_DATA_DIR}"
  mkdir -p "${LIBERO_DATA_DIR}"
  gcloud storage cp "${GCS_LIBERO_TAR}" "${STAGE_ROOT}/libero_data.tar"
  tar xf "${STAGE_ROOT}/libero_data.tar" -C "${LIBERO_DATA_DIR}" --strip-components=1 || tar xf "${STAGE_ROOT}/libero_data.tar" -C "${LIBERO_DATA_DIR}"
fi

PYTHON_BIN="${PYTHON_BIN:-$(command -v python3)}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CODE_ROOT="${CODE_ROOT:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
export PYTHONPATH="${CODE_ROOT}:${SCRIPT_DIR}:${PYTHONPATH:-}"

# 5. Build fail-closed training arguments
TRAIN_ARGS=(
  --out-dir "${OUT_DIR}"
  --export-bundle-dir "${EXPORT_BUNDLE_DIR}"
  --sharding "${SHARDING}"
  --steps "${STEPS}"
  --warmup-steps "${WARMUP_STEPS}"
  --batch-size "${BATCH_SIZE}"
  --grad-accum "${GRAD_ACCUM}"
  --qwen-size "${QWEN_SIZE}"
  --da3-size "${DA3_SIZE}"
  --lm-lr "${LM_LR}"
  --frontend-lr "${FRONTEND_LR}"
  --head-lr "${HEAD_LR}"
  --lambda-pair "${LAMBDA_PAIR}"
  --lambda-contact "${LAMBDA_CONTACT}"
  --seed "${SEED}"
)

if [ "${SYNTHETIC_SMOKE:-0}" = "1" ]; then
  TRAIN_ARGS+=(--tiny-synthetic-init --synthetic-data --qwen-size 128 --da3-size 112 --seq-len 16)
else
  if [ ! -d "${SEALED_BUNDLE_DIR}" ]; then
    echo "FATAL: Missing sealed Spatial-V2 bundle at ${SEALED_BUNDLE_DIR} (set SEALED_BUNDLE_DIR or GCS_SEALED_BUNDLE)" >&2
    exit 1
  fi
  if [ ! -d "${LIBERO_DATA_DIR}" ]; then
    echo "FATAL: Missing LIBERO-Spatial demos at ${LIBERO_DATA_DIR} (set LIBERO_DATA_DIR or GCS_LIBERO_TAR)" >&2
    exit 1
  fi
  TRAIN_ARGS+=(--bundle-dir "${SEALED_BUNDLE_DIR}" --data-root "${LIBERO_DATA_DIR}" --subset "${SUBSET}")
  if [ -n "${SUBSET_JSON:-}" ]; then
    TRAIN_ARGS+=(--subset-json "${SUBSET_JSON}")
  fi
  if [ -n "${TOKENIZER_PATH:-}" ]; then
    TRAIN_ARGS+=(--tokenizer-path "${TOKENIZER_PATH}")
  fi
fi

if [ "${FREEZE_QWEN_VISION:-0}" = "1" ]; then
  TRAIN_ARGS+=(--freeze-qwen-vision)
fi

# 6. Launch 4x H100 FSDP2 Stage-4 VLA fine-tuning + consolidated single-checkpoint bundle export
"${PYTHON_BIN}" -m torch.distributed.run \
  --standalone \
  --nproc_per_node="${NGPUS:-4}" \
  "${SCRIPT_DIR}/train_spatial_v2_libero.py" \
  "${TRAIN_ARGS[@]}"

# 7. Sync trained single-checkpoint VLA bundle & training logs to GCS immediately
if command -v gcloud >/dev/null 2>&1; then
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Syncing VLA bundle & training receipts -> ${GCS_OUT_PREFIX}"
  gcloud storage cp "${OUT_DIR}/run_summary.json" "${OUT_DIR}/train_log.jsonl" "${OUT_DIR}/action_norm.json" "${OUT_DIR}/proprio_norm.json" "${GCS_OUT_PREFIX}/" || true
  if [ -d "${EXPORT_BUNDLE_DIR}" ]; then
    gcloud storage cp -r "${EXPORT_BUNDLE_DIR}" "${GCS_OUT_PREFIX}/vla_consolidated_bundle" || true
  fi
fi

# 8. Optional closed-loop pose-free evaluation on LIBERO-Spatial (500 eps) + zero-demo LIBERO-Plus +Cam (376 eps)
if [ "${RUN_EVAL}" = "1" ] && [ -d "${EXPORT_BUNDLE_DIR}" ]; then
  COMMON_EVAL_ARGS=(
    --bundle-dir "${EXPORT_BUNDLE_DIR}"
    --out-dir "${EVAL_DIR}"
    --fast-deltanet-backend "${FAST_DELTANET_BACKEND}"
    --seed "${SEED}"
  )
  if [ -n "${ACTION_EXIT_LAYER}" ] && [ "${ACTION_EXIT_LAYER}" != "none" ]; then
    COMMON_EVAL_ARGS+=(--action-exit-layer "${ACTION_EXIT_LAYER}")
  fi
  if [ -n "${TOKENIZER_PATH:-}" ]; then
    COMMON_EVAL_ARGS+=(--tokenizer-path "${TOKENIZER_PATH}")
  fi
  if [ -n "${COMPARE_B0_DIR:-}" ]; then COMMON_EVAL_ARGS+=(--compare-b0 "${COMPARE_B0_DIR}"); fi
  if [ -n "${COMPARE_B1_DIR:-}" ]; then COMMON_EVAL_ARGS+=(--compare-b1 "${COMPARE_B1_DIR}"); fi

  if [ "${SYNTHETIC_SMOKE:-0}" = "1" ]; then
    CUDA_VISIBLE_DEVICES=0 "${PYTHON_BIN}" "${SCRIPT_DIR}/eval_spatial_v2_libero.py" \
      "${COMMON_EVAL_ARGS[@]}" --offline-smoke --smoke-steps 8
  elif [ -n "${LIBERO_MASTER_ROOT:-}" ] || [ -n "${LIBERO_PLUS_ROOT:-}" ]; then
    # Separate processes per benchmark installation so ordinary LIBERO-master & LIBERO-plus-main never collide!
    IFS=',' read -r -a CELL_LIST <<< "${EVAL_CELLS}"
    for cell in "${CELL_LIST[@]}"; do
      cell="${cell// /}"
      [ -z "${cell}" ] && continue
      if [[ "${cell}" == plus_camera:* ]]; then
        CELL_ROOT="${LIBERO_PLUS_ROOT:-}"
      else
        CELL_ROOT="${LIBERO_MASTER_ROOT:-}"
      fi
      CELL_ARGS=("${COMMON_EVAL_ARGS[@]}" --cells "${cell}")
      if [ -n "${CELL_ROOT}" ]; then
        CELL_ARGS+=(--expected-libero-root "${CELL_ROOT}")
        CUDA_VISIBLE_DEVICES=0 PYTHONPATH="${CELL_ROOT}:${PYTHONPATH}" LIBERO_HOME="${CELL_ROOT}" \
          "${PYTHON_BIN}" "${SCRIPT_DIR}/eval_spatial_v2_libero.py" "${CELL_ARGS[@]}"
      else
        CUDA_VISIBLE_DEVICES=0 "${PYTHON_BIN}" "${SCRIPT_DIR}/eval_spatial_v2_libero.py" "${CELL_ARGS[@]}"
      fi
    done
  else
    CUDA_VISIBLE_DEVICES=0 "${PYTHON_BIN}" "${SCRIPT_DIR}/eval_spatial_v2_libero.py" \
      "${COMMON_EVAL_ARGS[@]}" --cells "${EVAL_CELLS}"
  fi

  if command -v gcloud >/dev/null 2>&1; then
    gcloud storage cp -r "${EVAL_DIR}" "${GCS_OUT_PREFIX}/eval" || true
  fi
fi

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Spatial-V2 Stage-4 LIBERO VLA pipeline complete -> ${GCS_OUT_PREFIX}"
