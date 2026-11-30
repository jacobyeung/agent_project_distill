#!/usr/bin/env bash
#SBATCH --account=mt01
#SBATCH --job-name=a15_cot_apnav2
#SBATCH --partition=advanced
#SBATCH --qos=adv_4gpu_qos
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gres=gpu:4
#SBATCH --cpus-per-task=64
#SBATCH --mem=512G
#SBATCH --time=1-00:00:00
#SBATCH --no-requeue
#SBATCH --output=/tmp/a15_cot_apnav2_%j.out
#SBATCH --error=/tmp/a15_cot_apnav2_%j.err
# ==============================================================================
# Orchard 4x H100 80GB Launcher for Single-Checkpoint End-to-End Spatial-V2
# Stage-4b R2R-CE Navigation VLA (PyTorch FSDP2 FP32-master / BF16-compute,
# 72/72 FP32 GatedDeltaNet + FP32 Arm C geometry & StructuredSE3ControlSlots,
# FactorizedNavActionHead + 4g+4r causal history + 1/3/2/2 balanced quota +
# train-only wall-recovery v3 mix + --proprio-mode none).
#
# Usage (positional args win; otherwise exported STEPS / SEED; defaults 2500 / 17):
#   GCS_S2_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/<RUN>/final_bundle \
#     sbatch orchard_nav_s2_launch.sh [STEPS] [SEED]
#   GCS_S2_BUNDLE_URI=... STEPS=20 SEED=17 spatial_v2/orchard_submit_gcs.sh nav_s2
# ==============================================================================

set -euo pipefail

STEPS="${1:-${STEPS:-2500}}"
SEED="${2:-${SEED:-17}}"
case "${STEPS}" in ''|*[!0-9]*) echo "FATAL: STEPS must be an integer, got '${STEPS}'" >&2; exit 2 ;; esac
case "${SEED}" in ''|*[!0-9]*) echo "FATAL: SEED must be an integer, got '${SEED}'" >&2; exit 2 ;; esac

NGPUS="${NGPUS:-4}"
EXCLUDE_SCENES="${EXCLUDE_SCENES:-1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F}"
# Nav VLA recipe: v3 (default, unchanged) or v4 (STOP-collapse fix). Every v4 knob can still be overridden by env.
#   v4 = soft STOP within STOP_RADIUS_M=1.0 m of the GT end, decoupled STOP head (STOP_USES_POLAR_COND=0, N0/N1 only),
#        rem-dist head (USE_REM_DIST_HEAD=1, REM_DIST_WEIGHT=0.5), STOP_LABEL_SMOOTHING=0.05, natural-prior quota
#        BALANCED_BATCH_QUOTA=1,9,3,3, held-out train_cal_dev validation every VAL_EVERY=250 steps + best_bundle/.
NAV_RECIPE="${NAV_RECIPE:-v3}"
case "${NAV_RECIPE}" in
  v3) _D_STOP_RADIUS_M=0.0; _D_STOP_USES_POLAR_COND=1; _D_USE_REM_DIST_HEAD=0; _D_STOP_LABEL_SMOOTHING=0.0
      _D_BALANCED_BATCH_QUOTA=1,3,2,2; _D_VAL_EVERY=0 ;;
  v4) _D_STOP_RADIUS_M=1.0; _D_STOP_USES_POLAR_COND=0; _D_USE_REM_DIST_HEAD=1; _D_STOP_LABEL_SMOOTHING=0.05
      _D_BALANCED_BATCH_QUOTA=1,9,3,3; _D_VAL_EVERY=250 ;;
  *) echo "FATAL: NAV_RECIPE must be v3 or v4, got '${NAV_RECIPE}'" >&2; exit 2 ;;
esac
STOP_RADIUS_M="${STOP_RADIUS_M:-${_D_STOP_RADIUS_M}}"
STOP_USES_POLAR_COND="${STOP_USES_POLAR_COND:-${_D_STOP_USES_POLAR_COND}}"
USE_REM_DIST_HEAD="${USE_REM_DIST_HEAD:-${_D_USE_REM_DIST_HEAD}}"
REM_DIST_WEIGHT="${REM_DIST_WEIGHT:-0.5}"
STOP_LABEL_SMOOTHING="${STOP_LABEL_SMOOTHING:-${_D_STOP_LABEL_SMOOTHING}}"
STOP_DECISION_MODE="${STOP_DECISION_MODE:-prob}"
STOP_REM_DIST_M="${STOP_REM_DIST_M:-1.0}"
VAL_EVERY="${VAL_EVERY:-${_D_VAL_EVERY}}"
VAL_MAX_SAMPLES="${VAL_MAX_SAMPLES:-0}"
case "${STOP_USES_POLAR_COND}" in 0|1) ;; *) echo "FATAL: STOP_USES_POLAR_COND must be 0 or 1" >&2; exit 2 ;; esac
case "${USE_REM_DIST_HEAD}" in 0|1) ;; *) echo "FATAL: USE_REM_DIST_HEAD must be 0 or 1" >&2; exit 2 ;; esac
case "${VAL_EVERY}" in ''|*[!0-9]*) echo "FATAL: VAL_EVERY must be a non-negative integer" >&2; exit 2 ;; esac
case "${VAL_MAX_SAMPLES}" in ''|*[!0-9]*) echo "FATAL: VAL_MAX_SAMPLES must be a non-negative integer" >&2; exit 2 ;; esac
case "${STOP_DECISION_MODE}" in prob|rem_dist|prob_or_rem_dist) ;; *) echo "FATAL: STOP_DECISION_MODE must be prob|rem_dist|prob_or_rem_dist" >&2; exit 2 ;; esac
# Spatial-V2's FactorizedNavActionHead always computes stop_head(h): STOP is already decoupled from the polar subgoal.
[ "${STOP_USES_POLAR_COND}" = "1" ] && [ "${NAV_RECIPE}" = "v4" ] && { echo "FATAL: STOP_USES_POLAR_COND=1 is not available for Spatial-V2" >&2; exit 2; }
# Frozen base Qwen3.5 ViT + merger, matching Stage-3 (the bridge also freezes them whenever the loaded Spatial-V2 bundle
# says freeze_qwen_vision=true, so FREEZE_QWEN_VISION=0 cannot unfreeze such a bundle). The freeze covers only
# `lm.model.visual` (ViT blocks + Qwen merger); the Vision LoRA adapters inside it, the LM LoRA, the Spatial-V2
# geometry/slot projectors into the LM and the nav head stay trainable.
FREEZE_QWEN_VISION="${FREEZE_QWEN_VISION:-1}"
case "${FREEZE_QWEN_VISION}" in 0|1) ;; *) echo "FATAL: FREEZE_QWEN_VISION must be 0 or 1, got '${FREEZE_QWEN_VISION}'" >&2; exit 2 ;; esac
BATCH_SIZE="${BATCH_SIZE:-4}"
GRAD_ACCUM="${GRAD_ACCUM:-4}"      # 4 GPUs x bs=4 x ga=4 = global batch 64 (16/rank/step = 2x [1,3,2,2])
HISTORY_FRAMES="${HISTORY_FRAMES:-8}"
HISTORY_MODE="${HISTORY_MODE:-hybrid_4g4r}"
IMAGE_SIZE="${IMAGE_SIZE:-256}"
LM_LR="${LM_LR:-1.5e-5}"
FRONTEND_LR="${FRONTEND_LR:-5e-5}"
HEAD_LR="${HEAD_LR:-2e-4}"
AUX_POLAR_WEIGHT="${AUX_POLAR_WEIGHT:-0.25}"
BALANCED_BATCH_QUOTA="${BALANCED_BATCH_QUOTA:-${_D_BALANCED_BATCH_QUOTA}}"
RECOVERY_MIX_FRAC="${RECOVERY_MIX_FRAC:-0.18}"
WARMUP_STEPS="${WARMUP_STEPS:-125}"
ACTION_EXIT_LAYER="${ACTION_EXIT_LAYER:-24}"
FAST_DELTANET_BACKEND="${FAST_DELTANET_BACKEND:-solve_triangular}"
INIT_SPATIAL_GATE="${INIT_SPATIAL_GATE:-0.1}"

SHARDS_GCS_URI="${SHARDS_GCS_URI:-gs://cmu-gpucloud-jjyeung/nav_e2e_vla/datasets/r2rce_train_10pct_s0.tar.zst}"
GCS_RECOVERY_TAR="${GCS_RECOVERY_TAR:-gs://cmu-gpucloud-jjyeung/nav_e2e_vla/datasets/r2rce_wall_recovery_v3.tar.zst}"
GCS_S2_BUNDLE_URI="${GCS_S2_BUNDLE_URI:-}"
LOCAL_S2_BUNDLE_DIR="${LOCAL_S2_BUNDLE_DIR:-}"

JOB_TAG="${SLURM_JOB_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
if [ "${NAV_RECIPE}" = "v4" ]; then
  RUN_ID="${RUN_ID:-nav_e2e_V2_s2bridge_v4_10pct_s${SEED}_k${STEPS}_j${JOB_TAG}}"
else
  RUN_ID="${RUN_ID:-nav_e2e_V2_s2bridge_10pct_s${SEED}_k${STEPS}_j${JOB_TAG}}"
fi
WORK_ROOT="${WORK_ROOT:-/tmp/a15_nav_s2_${JOB_TAG}}"  # override only for dry-run tests
CACHE_ROOT="${WORK_ROOT}/cache"
STAGE_ROOT="${WORK_ROOT}/stage"
OUT_DIR="${WORK_ROOT}/out/${RUN_ID}"
GCS_DST="${GCS_DST:-gs://cmu-gpucloud-jjyeung/nav_e2e_vla/${RUN_ID}}"

mkdir -p "${CACHE_ROOT}" "${STAGE_ROOT}" "${OUT_DIR}"

# 1. Redirect ALL caches & temp dirs to node-local /tmp (zero /home or /project writes)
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
export PYTHONDONTWRITEBYTECODE=1  # never write __pycache__ next to code (may sit on full /project)
# Live log mirror: every 60 s plus one final flush on EXIT/TERM/INT (default-on when GCS_LIVE_LOG_URI is set).
ORCH_LOG_OUT="${ORCH_LOG_OUT:-/tmp/a15_cot_apnav2_${SLURM_JOB_ID:-local}.out}"
ORCH_LOG_ERR="${ORCH_LOG_ERR:-/tmp/a15_cot_apnav2_${SLURM_JOB_ID:-local}.err}"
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
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export OMP_NUM_THREADS=8
export NCCL_DEBUG=WARN
export PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True"
mkdir -p "${TMPDIR}" "${XDG_CACHE_HOME}" "${HUGGINGFACE_HUB_CACHE}" "${TORCH_HOME}" "${TRITON_CACHE_DIR}" "${PIP_CACHE_DIR}"

echo "[$(date -u +%FT%TZ)] Starting Spatial-V2 Stage-4b Nav VLA on $(hostname -s) job=${JOB_TAG} steps=${STEPS} seed=${SEED} exclude_scenes=${EXCLUDE_SCENES} freeze_qwen_vision=${FREEZE_QWEN_VISION}"
nvidia-smi --query-gpu=index,name,memory.total --format=csv
df -h /dev/shm /tmp || true  # /dev/shm free space: v4 SIGBUS forensics

# 2. Enforce >= 250 GiB free on node-local /tmp
FREE_TMP_GIB=$(df -BG /tmp | awk 'NR==2 {gsub("G","",$4); print $4}')
if [ "${FREE_TMP_GIB:-0}" -lt 250 ]; then
  echo "FATAL: /tmp has only ${FREE_TMP_GIB} GiB free (< 250 GiB required)" >&2
  exit 1
fi

extract_zst_tar() {
  local archive="$1"
  local dest="$2"
  mkdir -p "${dest}"
  if command -v zstd >/dev/null 2>&1; then
    zstd -dc "${archive}" | tar -xf - -C "${dest}"
  else
    tar --zstd -xf "${archive}" -C "${dest}"
  fi
}

# 2b. Upfront preflight BEFORE staging ~50 GB: interpreter + DA3 source (`depth_anything_3`) + deps (`addict`).
#     Every real Spatial-V2 bundle builds `ArmCPretrainedTrunk`, which lazily imports both; `e_sv` ships neither.
CODE_DIR="${CODE_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
REPO_ROOT="$(dirname "${CODE_DIR}")"
ENV_BIN="${ENV_BIN:-/project/community/jjyeung/45e92888780e/envs/e_sv/bin}"
if [ -d "${ENV_BIN}" ]; then
  export PATH="${ENV_BIN}:${PATH}"
fi
PYTHON_BIN="${PYTHON_BIN:-${ENV_BIN}/python}"
if [ ! -x "${PYTHON_BIN}" ]; then
  PYTHON_BIN="$(command -v python3)"
fi
GCS_DATA_BASE="${GCS_DATA_BASE:-gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1}"
GCS_DA3_SRC_TAR="${GCS_DA3_SRC_TAR:-${GCS_DATA_BASE}/da3_src.tar.zst}"
GCS_DA3_DEPS_TAR="${GCS_DA3_DEPS_TAR:-${GCS_DATA_BASE}/da3_deps.tar.zst}"
if [ -z "${DA3_SRC_DIR:-}" ]; then
  echo "[$(date -u +%FT%TZ)] Staging DA3 source ${GCS_DA3_SRC_TAR}"
  gcloud storage cp "${GCS_DA3_SRC_TAR}" "${STAGE_ROOT}/da3_src.tar.zst"
  extract_zst_tar "${STAGE_ROOT}/da3_src.tar.zst" "${STAGE_ROOT}/da3_src"
  FOUND_DA3=$(find "${STAGE_ROOT}/da3_src" -maxdepth 4 -type d -name 'depth_anything_3' | head -n 1 || true)
  [ -n "${FOUND_DA3}" ] || { echo "FATAL: depth_anything_3 package not inside ${GCS_DA3_SRC_TAR}" >&2; exit 4; }
  DA3_SRC_DIR="$(dirname "${FOUND_DA3}")"
fi
if [ -z "${DA3_DEPS_DIR:-}" ]; then
  echo "[$(date -u +%FT%TZ)] Staging DA3 deps ${GCS_DA3_DEPS_TAR}"
  gcloud storage cp "${GCS_DA3_DEPS_TAR}" "${STAGE_ROOT}/da3_deps.tar.zst"
  extract_zst_tar "${STAGE_ROOT}/da3_deps.tar.zst" "${STAGE_ROOT}/da3_deps"
  FOUND_ADDICT=$(find "${STAGE_ROOT}/da3_deps" -maxdepth 3 -type d -name 'addict' | head -n 1 || true)
  [ -n "${FOUND_ADDICT}" ] || { echo "FATAL: addict package not inside ${GCS_DA3_DEPS_TAR}" >&2; exit 4; }
  DA3_DEPS_DIR="$(dirname "${FOUND_ADDICT}")"
fi
export PYTHONPATH="${CODE_DIR}:${REPO_ROOT}:${DA3_SRC_DIR}:${DA3_DEPS_DIR}:${PYTHONPATH:-}"
"${PYTHON_BIN}" -B -c "import addict, depth_anything_3.cfg, torch, transformers; print('PREFLIGHT_OK da3+addict', depth_anything_3.cfg.__file__, 'transformers', transformers.__version__)" \
  || { echo "FATAL: preflight 'import addict, depth_anything_3.cfg' failed under ${PYTHON_BIN}" >&2; exit 4; }

# 3. Stage R2R-CE 10% causal trajectory shards on node-local /tmp
SHARD_DIR="${STAGE_ROOT}/r2rce_train_10pct_s0"
if [ -n "${LOCAL_SHARD_DIR:-}" ] && [ -f "${LOCAL_SHARD_DIR}/DONE.json" ]; then
  SHARD_DIR="${LOCAL_SHARD_DIR}"
elif [ ! -f "${SHARD_DIR}/DONE.json" ]; then
  echo "[$(date -u +%FT%TZ)] Staging R2R-CE 10% shards from ${SHARDS_GCS_URI} -> ${SHARD_DIR}"
  gcloud storage cp "${SHARDS_GCS_URI}" "${STAGE_ROOT}/shards.tar.zst"
  extract_zst_tar "${STAGE_ROOT}/shards.tar.zst" "${SHARD_DIR}"
fi
[ -f "${SHARD_DIR}/index.json" ] && [ -f "${SHARD_DIR}/DONE.json" ] || { echo "FATAL: incomplete SHARD_DIR=${SHARD_DIR}" >&2; exit 2; }

# 3b. Stage train-only wall-recovery v3 shards on node-local /tmp
RECOVERY_DIR="${STAGE_ROOT}/r2rce_wall_recovery_v3"
if [ -n "${RECOVERY_SHARD_DIR:-}" ] && [ -f "${RECOVERY_SHARD_DIR}/DONE.json" ]; then
  RECOVERY_DIR="${RECOVERY_SHARD_DIR}"
elif [ -n "${GCS_RECOVERY_TAR:-}" ] && [ "${GCS_RECOVERY_TAR}" != "none" ]; then
  echo "[$(date -u +%FT%TZ)] Staging train-only wall-recovery v3 shards from ${GCS_RECOVERY_TAR} -> ${RECOVERY_DIR}"
  gcloud storage cp "${GCS_RECOVERY_TAR}" "${STAGE_ROOT}/wall_recovery_v3.tar.zst"
  extract_zst_tar "${STAGE_ROOT}/wall_recovery_v3.tar.zst" "${RECOVERY_DIR}"
  [ -f "${RECOVERY_DIR}/index.json" ] && [ -f "${RECOVERY_DIR}/DONE.json" ] || { echo "FATAL: incomplete RECOVERY_DIR=${RECOVERY_DIR}" >&2; exit 2; }
else
  RECOVERY_DIR=""
fi

# 4. Stage sealed Spatial-V2 bundle (consolidated OR unified) into node-local /tmp
S2_BUNDLE_DIR="${STAGE_ROOT}/spatial_v2_sealed_bundle"
if [ -n "${LOCAL_S2_BUNDLE_DIR}" ] && [ -d "${LOCAL_S2_BUNDLE_DIR}" ]; then
  S2_BUNDLE_DIR="${LOCAL_S2_BUNDLE_DIR}"
elif [ -n "${GCS_S2_BUNDLE_URI}" ]; then
  mkdir -p "${S2_BUNDLE_DIR}"
  echo "[$(date -u +%FT%TZ)] Staging sealed Spatial-V2 bundle from ${GCS_S2_BUNDLE_URI} -> ${S2_BUNDLE_DIR}"
  if [[ "${GCS_S2_BUNDLE_URI}" == *.tar.zst ]]; then
    gcloud storage cp "${GCS_S2_BUNDLE_URI}" "${STAGE_ROOT}/s2_bundle.tar.zst"
    extract_zst_tar "${STAGE_ROOT}/s2_bundle.tar.zst" "${S2_BUNDLE_DIR}"
  else
    gcloud storage cp -r "${GCS_S2_BUNDLE_URI%/}/*" "${S2_BUNDLE_DIR}/"
  fi
else
  echo "FATAL: Must set GCS_S2_BUNDLE_URI=gs://... or LOCAL_S2_BUNDLE_DIR=/path/to/bundle" >&2
  exit 3
fi

if [ ! -f "${S2_BUNDLE_DIR}/model_config.json" ] && [ ! -f "${S2_BUNDLE_DIR}/bundle_config.json" ]; then
  echo "FATAL: Invalid Spatial-V2 bundle at ${S2_BUNDLE_DIR} (missing model_config.json or bundle_config.json)" >&2
  exit 3
fi

# 5. Launch 4x H100 FSDP2 training via torchrun (CODE_DIR / PYTHONPATH / PYTHON_BIN set by the 2b preflight)
TORCHRUN_BIN="${TORCHRUN_BIN:-${ENV_BIN}/torchrun}"
if [ -x "${TORCHRUN_BIN}" ]; then
  LAUNCH_CMD=("${TORCHRUN_BIN}" --standalone --nproc_per_node="${NGPUS}" --master_port=29531)
elif command -v torchrun >/dev/null 2>&1; then
  LAUNCH_CMD=("$(command -v torchrun)" --standalone --nproc_per_node="${NGPUS}" --master_port=29531)
else
  LAUNCH_CMD=("${PYTHON_BIN}" -m torch.distributed.run --standalone --nproc_per_node="${NGPUS}" --master_port=29531)
fi

EXTRA_FLAGS=()
if [ -n "${RECOVERY_DIR:-}" ] && [ -f "${RECOVERY_DIR}/DONE.json" ]; then
  EXTRA_FLAGS+=(--recovery-shard-dir "${RECOVERY_DIR}" --recovery-mix-frac "${RECOVERY_MIX_FRAC}")
fi
if [ -n "${EXCLUDE_SCENES:-}" ] && [ "${EXCLUDE_SCENES^^}" != "NONE" ]; then
  EXTRA_FLAGS+=(--exclude-scenes "${EXCLUDE_SCENES}")
fi
if [ "${FREEZE_QWEN_VISION}" = "1" ]; then
  EXTRA_FLAGS+=(--freeze-qwen-vision)
fi
# Nav VLA v4 flags: passed only when they differ from the v3 defaults, so a v3 command line is byte-identical.
V4_FLAGS=()
[ "${STOP_RADIUS_M}" != "0" ] && [ "${STOP_RADIUS_M}" != "0.0" ] && V4_FLAGS+=(--stop-radius-m "${STOP_RADIUS_M}")
[ "${USE_REM_DIST_HEAD}" = "1" ] && V4_FLAGS+=(--use-rem-dist-head --rem-dist-weight "${REM_DIST_WEIGHT}")
[ "${STOP_LABEL_SMOOTHING}" != "0" ] && [ "${STOP_LABEL_SMOOTHING}" != "0.0" ] && V4_FLAGS+=(--stop-label-smoothing "${STOP_LABEL_SMOOTHING}")
[ "${STOP_DECISION_MODE}" != "prob" ] && V4_FLAGS+=(--stop-decision-mode "${STOP_DECISION_MODE}" --stop-rem-dist-m "${STOP_REM_DIST_M}")
if [ "${VAL_EVERY}" -gt 0 ]; then
  if [ -z "${EXCLUDE_SCENES:-}" ] || [ "${EXCLUDE_SCENES^^}" = "NONE" ]; then
    echo "FATAL: VAL_EVERY=${VAL_EVERY} needs the held-out EXCLUDE_SCENES (train_cal_dev) set" >&2; exit 2
  fi
  V4_FLAGS+=(--val-every "${VAL_EVERY}")
  [ "${VAL_MAX_SAMPLES}" -gt 0 ] && V4_FLAGS+=(--val-max-samples "${VAL_MAX_SAMPLES}")
fi
# SIGBUS hardening (v4): DataLoader workers default to 0 (no worker forks, no /dev/shm tensor sharing), and rank 0
# uploads every new best export to an immutable ${GCS_DST}/best_snapshots/step_<N>/ (BEST_BUNDLE_READY.json last), then
# ${GCS_DST}/best_bundle_pointer.json, so a crash or a failed later sync always keeps the last recoverable best.
if [ "${NAV_RECIPE}" = "v4" ]; then
  NUM_WORKERS="${NUM_WORKERS:-0}"
  if [ "${SKIP_GCS_UPLOAD:-0}" != "1" ] && [ -n "${GCS_DST:-}" ]; then
    V4_FLAGS+=(--gcs-best-dst "${GCS_DST}")
  fi
fi
if [ -n "${NUM_WORKERS:-}" ]; then  # v3 passes --num-workers only when NUM_WORKERS is set explicitly
  case "${NUM_WORKERS}" in *[!0-9]*) echo "FATAL: NUM_WORKERS must be a non-negative integer" >&2; exit 2 ;; esac
  V4_FLAGS+=(--num-workers "${NUM_WORKERS}")
fi
echo "[$(date -u +%FT%TZ)] NAV_RECIPE=${NAV_RECIPE} quota=${BALANCED_BATCH_QUOTA} v4_flags=[${V4_FLAGS[*]:-}]"

set +e
"${LAUNCH_CMD[@]}" \
  "${CODE_DIR}/train_nav_vla.py" \
  --arm V2 \
  --backbone-type spatial_v2 \
  --spatial-v2-bundle "${S2_BUNDLE_DIR}" \
  --sharding fsdp2 \
  --trainable-scope full \
  --gradient-checkpointing \
  --shard-dir "${SHARD_DIR}" \
  --split-manifest "${CODE_DIR}/manifests/r2rce_g4_split_manifest.json" \
  --out-dir "${OUT_DIR}" \
  --steps "${STEPS}" \
  --batch-size "${BATCH_SIZE}" \
  --grad-accum "${GRAD_ACCUM}" \
  --history-frames "${HISTORY_FRAMES}" \
  --history-mode "${HISTORY_MODE}" \
  --image-size "${IMAGE_SIZE}" \
  --lm-lr "${LM_LR}" \
  --frontend-lr "${FRONTEND_LR}" \
  --head-lr "${HEAD_LR}" \
  --aux-polar-weight "${AUX_POLAR_WEIGHT}" \
  --factorized-stop-head \
  --subgoal-cond-move \
  --proprio-mode none \
  --drop-prev-action \
  --balanced-batch-quota "${BALANCED_BATCH_QUOTA}" \
  --action-class-weights none \
  --fast-deltanet-backend "${FAST_DELTANET_BACKEND}" \
  --action-exit-layer "${ACTION_EXIT_LAYER}" \
  --init-spatial-gate "${INIT_SPATIAL_GATE}" \
  "${EXTRA_FLAGS[@]}" \
  ${V4_FLAGS[@]+"${V4_FLAGS[@]}"} \
  --warmup-steps "${WARMUP_STEPS}" \
  --verify-cold-reload \
  --seed "${SEED}"
rc=$?
set -e

# 6. Upload consolidated offline Spatial-V2 Nav-VLA bundle + logs to GCS before /tmp teardown (fail closed)
if [ "${rc}" -ne 0 ]; then
  echo "FATAL: train_nav_vla.py exited rc=${rc}" >&2
  exit "${rc}"
fi
if [ ! -f "${OUT_DIR}/TRAIN_COMPLETE" ]; then
  echo "FATAL: rc=0 but ${OUT_DIR}/TRAIN_COMPLETE is missing; refusing to report success" >&2
  exit 5
fi
# best_bundle/ is published only when BEST_BUNDLE_READY.json (written LAST by train_nav_vla.py) says READY, the files on
# disk are exactly the recursively listed set (weights, configs, best_val.json, tokenizer/, lm_config/), and every
# sha256 matches. A crash mid re-export leaves a WRITING marker or stale hashes, so new weights paired with an older
# step / config / tokenizer are never uploaded. Hashes in place: no copies, no extra disk.
verify_best_bundle_ready() {
  "${PYTHON_BIN}" -B - "$1" <<'PYV'
import hashlib, json, sys
from pathlib import Path
b = Path(sys.argv[1])
mp = b / "BEST_BUNDLE_READY.json"
if not mp.is_file():
    sys.exit(f"best_bundle: {mp} is missing")
m = json.loads(mp.read_text(encoding="utf-8"))
if m.get("status") != "READY":
    sys.exit(f"best_bundle: status={m.get('status')!r} (interrupted export)")
if m.get("hash_scope") != "recursive":
    sys.exit(f"best_bundle: hash_scope={m.get('hash_scope')!r} (need recursive hashes)")
files = dict(m.get("files_sha256") or {})
if files.get(str(m.get("weights_file"))) != str(m.get("weights_sha256")):
    sys.exit("best_bundle: weights_sha256 disagrees with files_sha256")
disk = sorted(p.relative_to(b).as_posix() for p in b.rglob("*")  # every file, *.tmp included
              if p.is_file() and p.relative_to(b).as_posix() != "BEST_BUNDLE_READY.json")
if sorted(files) != disk:
    sys.exit(f"best_bundle: file set != READY marker: missing={sorted(set(files) - set(disk))[:10]} "
             f"unlisted={sorted(set(disk) - set(files))[:10]}")
for name, want in sorted(files.items()):
    h = hashlib.sha256()
    with open(b / name, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 24), b""):
            h.update(chunk)
    if h.hexdigest() != want:
        sys.exit(f"best_bundle: {name} sha256 {h.hexdigest()} != READY marker {want}")
print(f"[best_bundle] READY step={m.get('step')} {m['weights_file']} sha256={m['weights_sha256']} ({len(files)} files verified)")
PYV
}

# End-of-run best_bundle/ upload, fail-closed: a WRITING marker onto the remote READY name first (a reader never pairs
# an older READY marker with half-replaced blobs); then EXACTLY the files the verified local READY marker lists (one
# `cp` per file, never a recursive directory copy); then `gcloud storage ls -r` of the remote prefix must equal that
# payload set exactly (an object left by an earlier export fails the upload, leaves WRITING in place and returns
# non-zero); only then the verified local READY marker LAST. Copy-only (no delete flag); the caller runs
# verify_best_bundle_ready first.
publish_best_bundle() {
  local b="${1%/}" dst="${2%/}" rel
  local plist="${b%/*}/_best_bundle_publish_files.txt" rlist="${b%/*}/_best_bundle_remote_ls.txt"
  "${PYTHON_BIN:-python3}" -B - "${b}/BEST_BUNDLE_READY.json" >"${plist}" <<'PYL' || return 1
import json, sys
m = json.load(open(sys.argv[1], encoding="utf-8"))
names = sorted(dict(m.get("files_sha256") or {}))
if m.get("status") != "READY" or not names:
    sys.exit(f"publish_best_bundle: local marker status={m.get('status')!r} with {len(names)} listed files")
for n in names:
    if not n or n.startswith("/") or ".." in n.split("/") or "\n" in n or n == "BEST_BUNDLE_READY.json":
        sys.exit(f"publish_best_bundle: invalid listed path {n!r}")
    print(n)
PYL
  printf '{"status": "WRITING", "source": "end_of_run_upload"}\n' > "${b%/*}/_best_bundle_writing.json" || return 1
  gcloud storage cp "${b%/*}/_best_bundle_writing.json" "${dst}/BEST_BUNDLE_READY.json" </dev/null || return 1
  while IFS= read -r rel <&3; do
    gcloud storage cp "${b}/${rel}" "${dst}/${rel}" </dev/null || return 1
  done 3<"${plist}"
  gcloud storage ls -r "${dst}/" >"${rlist}" </dev/null || { echo "publish_best_bundle: cannot list ${dst}/" >&2; return 1; }
  "${PYTHON_BIN:-python3}" -B - "${dst}" "${plist}" "${rlist}" <<'PYS' || return 1
import sys
dst, plist, rlist = sys.argv[1], sys.argv[2], sys.argv[3]
want = sorted(ln for ln in open(plist, encoding="utf-8").read().splitlines() if ln)
remote = set()
for ln in open(rlist, encoding="utf-8").read().splitlines():
    ln = ln.strip()
    if ln.startswith(dst + "/") and not ln.endswith("/") and not (ln.startswith("gs://") and ln.endswith("/:")):  # skip only `^gs://.*/:$` dir headers; keep objects ending in ":"
        remote.add(ln[len(dst) + 1:])
remote.discard("BEST_BUNDLE_READY.json")
if sorted(remote) != want:
    sys.exit(f"publish_best_bundle: remote {dst}/ != READY payload: missing={sorted(set(want) - remote)[:10]} "
             f"extra={sorted(remote - set(want))[:10]} (WRITING marker left in place; READY not published)")
print(f"[best_bundle] remote file set == READY payload ({len(want)} files)")
PYS
  gcloud storage cp "${b}/BEST_BUNDLE_READY.json" "${dst}/BEST_BUNDLE_READY.json" </dev/null
}

BEST_RC=0
echo "[$(date -u +%FT%TZ)] GCS_UPLOAD_START ${GCS_DST}"
gcloud storage cp -r "${OUT_DIR}/final_bundle" "${GCS_DST}/"
if [ -d "${OUT_DIR}/best_bundle" ] && ! verify_best_bundle_ready "${OUT_DIR}/best_bundle"; then
  echo "FATAL: best_bundle/ failed its BEST_BUNDLE_READY.json check; NOT uploading it (final_bundle + logs still upload)" >&2
  BEST_RC=7
elif [ -d "${OUT_DIR}/best_bundle" ]; then
  # Held-out train_cal_dev best checkpoint (VAL_EVERY > 0); best_val.json records its step and metrics.
  publish_best_bundle "${OUT_DIR}/best_bundle" "${GCS_DST}/best_bundle" \
    || { echo "FATAL: ordered best_bundle/ upload failed; READY not published" >&2; exit 6; }
  N_BEST_LOCAL=$(find "${OUT_DIR}/best_bundle" -type f | wc -l)
  N_BEST_REMOTE=$(gcloud storage ls "${GCS_DST}/best_bundle/**" 2>/dev/null | grep -c -v '/$' || true)
  if [ "${N_BEST_REMOTE:-0}" -lt "${N_BEST_LOCAL}" ]; then
    echo "FATAL: post-upload check: ${N_BEST_REMOTE} remote vs ${N_BEST_LOCAL} local best_bundle files" >&2
    exit 6
  fi
fi
gcloud storage cp "${OUT_DIR}/run_summary.json" "${OUT_DIR}/metrics.jsonl" "${OUT_DIR}/TRAIN_COMPLETE" "${GCS_DST}/"
for obj in TRAIN_COMPLETE run_summary.json metrics.jsonl; do
  gcloud storage ls "${GCS_DST}/${obj}" >/dev/null || { echo "FATAL: post-upload check missing ${GCS_DST}/${obj}" >&2; exit 6; }
done
N_LOCAL=$(find "${OUT_DIR}/final_bundle" -type f | wc -l)
N_REMOTE=$(gcloud storage ls "${GCS_DST}/final_bundle/**" 2>/dev/null | grep -c -v '/$' || true)
if [ "${N_REMOTE:-0}" -lt "${N_LOCAL}" ]; then
  echo "FATAL: post-upload check: ${N_REMOTE} remote vs ${N_LOCAL} local final_bundle files under ${GCS_DST}/final_bundle" >&2
  exit 6
fi
echo "[$(date -u +%FT%TZ)] GCS_UPLOAD_DONE ${GCS_DST} (verified ${N_REMOTE}/${N_LOCAL} bundle files)"
exit "${BEST_RC}"
