#!/usr/bin/env bash
#SBATCH --account=mt01
#SBATCH --job-name=a15_cot_apnav01
#SBATCH --partition=advanced
#SBATCH --qos=adv_4gpu_qos
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gres=gpu:4
#SBATCH --cpus-per-task=64
#SBATCH --mem=512G
#SBATCH --time=1-00:00:00
#SBATCH --no-requeue
#SBATCH --output=/tmp/a15_cot_apnav_%j.out
#SBATCH --error=/tmp/a15_cot_apnav_%j.err
# ==============================================================================
# Orchard 4x H100 80GB Launcher for Native End-to-End R2R-CE Navigation VLA
# (Default: PyTorch FSDP2 FP32-master / BF16-compute, 72/72 FP32 GatedDeltaNet,
#  --verify-cold-reload, leak-free EXCLUDE_SCENES train_cal_dev holdout;
#  Legacy opt-in: SHARDING=deepspeed for DeepSpeed ZeRO-3 bf16)
#
# Matches Spatial-V2 v1.1 (orchard_nav_s2_launch.sh) sharding, precision & hygiene:
#   - All staging, caches, and checkpoints strictly on compute-node /tmp (>=250 GiB free)
#   - Zero /home or /project cache/artifact writes
#   - Consolidated offline single-checkpoint bundle uploaded to GCS before /tmp teardown
#
# Usage:
#   # N0 (base Qwen3.5-9B, FSDP2 default):
#   sbatch -J a15_cot_apnav01 orchard_train_nav_vla.sh N0 2500 17
#   # N1 (step-544, heads dropped, artifact SHA verified, FSDP2 default):
#   sbatch -J a15_cot_apnav02 orchard_train_nav_vla.sh N1 2500 17
#   # Nav VLA v4 STOP-collapse recipe (needs the v4 code tar; uploads best_bundle/ + final_bundle/):
#   GCS_CODE_TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst NAV_RECIPE=v4 ARM=N0 \
#     spatial_v2/orchard_submit_gcs.sh train_nav
#   # nav_v5 on-policy fine-tune (N0/N1): start from an exported bundle, mix collected on-policy states 50/50:
#   INIT_NAV_BUNDLE_GCS=gs://.../best_bundle INIT_NAV_BUNDLE_WEIGHTS_SHA256=<64 hex> \
#     ONPOLICY_SHARDS_GCS="gs://.../collect_run_a gs://.../collect_run_b" ONPOLICY_BATCH_FRAC=0.5 NAV_RECIPE=v4 ...
#   # Legacy DeepSpeed ZeRO-3 opt-in:
#   SHARDING=deepspeed sbatch -J a15_cot_apnav01 orchard_train_nav_vla.sh N0 2500 17
#   # Env form (positional args win; otherwise exported ARM / STEPS / SEED; defaults N0 / 2500 / 17):
#   ARM=N1 STEPS=20 spatial_v2/orchard_submit_gcs.sh train_nav
# ==============================================================================

set -euo pipefail

ARM="${1:-${ARM:-N0}}"
STEPS="${2:-${STEPS:-2500}}"
SEED="${3:-${SEED:-17}}"
case "${STEPS}" in ''|*[!0-9]*) echo "FATAL: STEPS must be an integer, got '${STEPS}'" >&2; exit 2 ;; esac
case "${SEED}" in ''|*[!0-9]*) echo "FATAL: SEED must be an integer, got '${SEED}'" >&2; exit 2 ;; esac

NGPUS="${NGPUS:-4}"
SHARDING="${SHARDING:-fsdp2}"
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

BATCH_SIZE="${BATCH_SIZE:-4}"
GRAD_ACCUM="${GRAD_ACCUM:-4}"     # 4 GPUs x bs=4 x ga=4 = global batch 64 (16/rank/step = 2x [1,3,2,2])
HISTORY_FRAMES="${HISTORY_FRAMES:-8}"
HISTORY_MODE="${HISTORY_MODE:-hybrid_4g4r}"
IMAGE_SIZE="${IMAGE_SIZE:-256}"
LM_LR="${LM_LR:-1.5e-5}"
HEAD_LR="${HEAD_LR:-2e-4}"
AUX_POLAR_WEIGHT="${AUX_POLAR_WEIGHT:-0.25}"
FACTORIZED_STOP_HEAD="${FACTORIZED_STOP_HEAD:-1}"
SUBGOAL_COND_MOVE="${SUBGOAL_COND_MOVE:-1}"
DROP_PREV_ACTION="${DROP_PREV_ACTION:-1}"
PROPRIO_MODE="${PROPRIO_MODE:-none}"
DROP_SIM_XY="${DROP_SIM_XY:-1}"
BALANCED_BATCH_QUOTA="${BALANCED_BATCH_QUOTA:-${_D_BALANCED_BATCH_QUOTA}}"
ACTION_CLASS_WEIGHTS="${ACTION_CLASS_WEIGHTS:-none}"
ACTION_WEIGHT_CAP="${ACTION_WEIGHT_CAP:-4.0}"
STOP_OVERSAMPLE_PROB="${STOP_OVERSAMPLE_PROB:-0.0}"
GCS_RECOVERY_TAR="${GCS_RECOVERY_TAR:-gs://cmu-gpucloud-jjyeung/nav_e2e_vla/datasets/r2rce_wall_recovery_v3.tar.zst}"
RECOVERY_MIX_FRAC="${RECOVERY_MIX_FRAC:-0.18}"
WARMUP_STEPS="${WARMUP_STEPS:-125}"
MASTER_PORT="${MASTER_PORT:-29527}"
if [ "${NAV_RECIPE}" = "v4" ]; then
  GCS_NAV_CODE_TAR="${GCS_NAV_CODE_TAR:-gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst}"
else
  GCS_NAV_CODE_TAR="${GCS_NAV_CODE_TAR:-gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst}"
fi
GCS_S2_CODE_TAR="${GCS_S2_CODE_TAR:-gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst}"

JOB_TAG="${SLURM_JOB_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
if [ "${NAV_RECIPE}" = "v4" ]; then
  RUN_ID="${RUN_ID:-nav_e2e_${ARM}_v4_10pct_s${SEED}_k${STEPS}_j${JOB_TAG}}"
else
  RUN_ID="${RUN_ID:-nav_e2e_${ARM}_10pct_s${SEED}_k${STEPS}_j${JOB_TAG}}"
fi
WORK_ROOT="${WORK_ROOT:-/tmp/a15_nav_${JOB_TAG}}"  # override only for dry-run tests
CACHE_ROOT="${WORK_ROOT}/cache"
STAGE_ROOT="${WORK_ROOT}/stage"
OUT_DIR="${WORK_ROOT}/out/${RUN_ID}"
GCS_DST="${GCS_DST:-gs://cmu-gpucloud-jjyeung/nav_e2e_vla/${RUN_ID}}"

mkdir -p "${CACHE_ROOT}" "${STAGE_ROOT}" "${OUT_DIR}"

# 1. Redirect ALL caches & temp dirs to compute-node /tmp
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
ORCH_LOG_OUT="${ORCH_LOG_OUT:-/tmp/a15_cot_apnav_${SLURM_JOB_ID:-local}.out}"
ORCH_LOG_ERR="${ORCH_LOG_ERR:-/tmp/a15_cot_apnav_${SLURM_JOB_ID:-local}.err}"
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
export PYTHONDONTWRITEBYTECODE=1
mkdir -p "${TMPDIR}" "${XDG_CACHE_HOME}" "${HUGGINGFACE_HUB_CACHE}" "${TORCH_HOME}" "${TRITON_CACHE_DIR}" "${PIP_CACHE_DIR}"

echo "[$(date -u +%FT%TZ)] Starting Nav E2E VLA on $(hostname -s) job=${JOB_TAG} arm=${ARM} sharding=${SHARDING} steps=${STEPS} seed=${SEED} exclude_scenes=${EXCLUDE_SCENES}"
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

# 2b. Pin Python + stage lightweight nav & spatial_v2 code into /tmp + upfront import preflight
ENV_BIN="${ENV_BIN:-/project/community/jjyeung/45e92888780e/envs/e_sv/bin}"
if [ -d "${ENV_BIN}" ]; then
  export PATH="${ENV_BIN}:${PATH}"
fi
PYTHON_BIN="${PYTHON_BIN:-${ENV_BIN}/python}"
if [ ! -x "${PYTHON_BIN}" ]; then
  echo "FATAL: Pinned Python binary not found or not executable: ${PYTHON_BIN}" >&2
  exit 1
fi

if [ -n "${CODE_DIR:-}" ]; then
  [ -f "${CODE_DIR}/train_nav_vla.py" ] || { echo "FATAL: Explicit CODE_DIR=${CODE_DIR} missing train_nav_vla.py" >&2; exit 1; }
else
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  if [ -f "${SCRIPT_DIR}/train_nav_vla.py" ]; then
    CODE_DIR="${SCRIPT_DIR}"
  else
    CODE_STAGE="${STAGE_ROOT}/code_nav"
    echo "[$(date -u +%FT%TZ)] Staging nav code from ${GCS_NAV_CODE_TAR} -> ${CODE_STAGE}"
    gcloud storage cp "${GCS_NAV_CODE_TAR}" "${STAGE_ROOT}/nav_code.tar.zst"
    extract_zst_tar "${STAGE_ROOT}/nav_code.tar.zst" "${CODE_STAGE}"
    if [ -f "${CODE_STAGE}/work_nav_e2e_vla/train_nav_vla.py" ]; then
      CODE_DIR="${CODE_STAGE}/work_nav_e2e_vla"
    elif [ -f "${CODE_STAGE}/train_nav_vla.py" ]; then
      CODE_DIR="${CODE_STAGE}"
    else
      echo "FATAL: train_nav_vla.py not found in ${GCS_NAV_CODE_TAR}" >&2
      exit 1
    fi
  fi
fi

S2_CODE_ROOT="${S2_CODE_ROOT:-}"
if [ "${SHARDING}" = "fsdp2" ] || [ "${ARM}" = "V2" ]; then
  if [ -n "${S2_CODE_ROOT}" ]; then
    [ -f "${S2_CODE_ROOT}/spatial_v2/stage2_model.py" ] || { echo "FATAL: Explicit S2_CODE_ROOT=${S2_CODE_ROOT} missing spatial_v2/stage2_model.py" >&2; exit 1; }
  elif [ -f "$(dirname "${CODE_DIR}")/spatial_v2/stage2_model.py" ]; then
    S2_CODE_ROOT="$(dirname "${CODE_DIR}")"
  else
    S2_STAGE="${STAGE_ROOT}/code_s2"
    echo "[$(date -u +%FT%TZ)] Staging spatial_v2 code from ${GCS_S2_CODE_TAR} -> ${S2_STAGE}"
    gcloud storage cp "${GCS_S2_CODE_TAR}" "${STAGE_ROOT}/spatial_v2_code.tar.zst"
    extract_zst_tar "${STAGE_ROOT}/spatial_v2_code.tar.zst" "${S2_STAGE}"
    if [ -f "${S2_STAGE}/spatial_v2/stage2_model.py" ]; then
      S2_CODE_ROOT="${S2_STAGE}"
    else
      echo "FATAL: spatial_v2/stage2_model.py not found in ${GCS_S2_CODE_TAR}" >&2
      exit 1
    fi
  fi
fi

# Spatial-V2 backbone (ARM=V2 or SPATIAL_V2_BUNDLE set): stage DA3 source (`depth_anything_3`) + deps (`addict`)
# onto PYTHONPATH; every real bundle builds `ArmCPretrainedTrunk`, which lazily imports both and `e_sv` ships neither.
NEED_DA3=0
if [ "${ARM}" = "V2" ] || [ -n "${SPATIAL_V2_BUNDLE:-}" ]; then
  NEED_DA3=1
  GCS_DATA_BASE="${GCS_DATA_BASE:-gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1}"
  GCS_DA3_SRC_TAR="${GCS_DA3_SRC_TAR:-${GCS_DATA_BASE}/da3_src.tar.zst}"
  GCS_DA3_DEPS_TAR="${GCS_DA3_DEPS_TAR:-${GCS_DATA_BASE}/da3_deps.tar.zst}"
  if [ -z "${DA3_SRC_DIR:-}" ]; then
    echo "[$(date -u +%FT%TZ)] Staging DA3 source ${GCS_DA3_SRC_TAR}"
    gcloud storage cp "${GCS_DA3_SRC_TAR}" "${STAGE_ROOT}/da3_src.tar.zst"
    extract_zst_tar "${STAGE_ROOT}/da3_src.tar.zst" "${STAGE_ROOT}/da3_src"
    FOUND_DA3=$(find "${STAGE_ROOT}/da3_src" -maxdepth 4 -type d -name 'depth_anything_3' | head -n 1 || true)
    [ -n "${FOUND_DA3}" ] || { echo "FATAL: depth_anything_3 package not inside ${GCS_DA3_SRC_TAR}" >&2; exit 1; }
    DA3_SRC_DIR="$(dirname "${FOUND_DA3}")"
  fi
  if [ -z "${DA3_DEPS_DIR:-}" ]; then
    echo "[$(date -u +%FT%TZ)] Staging DA3 deps ${GCS_DA3_DEPS_TAR}"
    gcloud storage cp "${GCS_DA3_DEPS_TAR}" "${STAGE_ROOT}/da3_deps.tar.zst"
    extract_zst_tar "${STAGE_ROOT}/da3_deps.tar.zst" "${STAGE_ROOT}/da3_deps"
    FOUND_ADDICT=$(find "${STAGE_ROOT}/da3_deps" -maxdepth 3 -type d -name 'addict' | head -n 1 || true)
    [ -n "${FOUND_ADDICT}" ] || { echo "FATAL: addict package not inside ${GCS_DA3_DEPS_TAR}" >&2; exit 1; }
    DA3_DEPS_DIR="$(dirname "${FOUND_ADDICT}")"
  fi
  export PYTHONPATH="${DA3_SRC_DIR}:${DA3_DEPS_DIR}:${PYTHONPATH:-}"
fi

export PYTHONPATH="${CODE_DIR}:${S2_CODE_ROOT:+${S2_CODE_ROOT}:}$(dirname "${CODE_DIR}"):${PYTHONPATH:-}"
echo "[$(date -u +%FT%TZ)] Resolved CODE_DIR=${CODE_DIR} S2_CODE_ROOT=${S2_CODE_ROOT:-<none>} PYTHON_BIN=${PYTHON_BIN}"

# Upfront import preflight BEFORE downloading datasets/weights (catches torch 2.6 / import issues in <5s)
if [ "${SHARDING}" = "fsdp2" ] || [ "${ARM}" = "V2" ]; then
  "${PYTHON_BIN}" -B -c '
import torch, transformers, train_nav_vla
from torch.distributed.fsdp import MixedPrecisionPolicy, fully_shard
from spatial_v2.stage2_model import apply_fsdp2_mixed_precision, _register_fsdp2_pytree_dataclasses
_register_fsdp2_pytree_dataclasses()
print(f"[preflight] OK torch={torch.__version__} transformers={transformers.__version__} fsdp2_pytree=OK", flush=True)
'
else
  "${PYTHON_BIN}" -B -c '
import torch, transformers, train_nav_vla
print(f"[preflight] OK torch={torch.__version__} transformers={transformers.__version__} sharding=deepspeed", flush=True)
'
fi
if [ "${NEED_DA3}" = "1" ]; then
  "${PYTHON_BIN}" -B -c "import addict, depth_anything_3.cfg; print('[preflight] OK da3+addict', depth_anything_3.cfg.__file__, flush=True)" \
    || { echo "FATAL: preflight 'import addict, depth_anything_3.cfg' failed under ${PYTHON_BIN}" >&2; exit 1; }
fi

# 3. Stage R2R-CE 10% causal trajectory shards on node-local /tmp
SHARD_DIR="${STAGE_ROOT}/r2rce_train_10pct_s0"
SHARDS_GCS_URI="${SHARDS_GCS_URI:-gs://cmu-gpucloud-jjyeung/nav_e2e_vla/datasets/r2rce_train_10pct_s0.tar.zst}"
if [ -n "${LOCAL_SHARD_DIR:-}" ] && [ -f "${LOCAL_SHARD_DIR}/DONE.json" ]; then
  SHARD_DIR="${LOCAL_SHARD_DIR}"
elif [ ! -f "${SHARD_DIR}/DONE.json" ]; then
  mkdir -p "${SHARD_DIR}"
  echo "[$(date -u +%FT%TZ)] Staging R2R-CE 10% shards from ${SHARDS_GCS_URI} -> ${SHARD_DIR}"
  gcloud storage cp "${SHARDS_GCS_URI}" "${STAGE_ROOT}/shards.tar.zst"
  if command -v zstd >/dev/null 2>&1; then
    zstd -dc "${STAGE_ROOT}/shards.tar.zst" | tar -xf - -C "${SHARD_DIR}"
  else
    tar --zstd -xf "${STAGE_ROOT}/shards.tar.zst" -C "${SHARD_DIR}"
  fi
fi
[ -f "${SHARD_DIR}/index.json" ] && [ -f "${SHARD_DIR}/DONE.json" ] || { echo "FATAL: incomplete SHARD_DIR=${SHARD_DIR}" >&2; exit 2; }

# 3b. Stage train-only wall-recovery shards on node-local /tmp (if configured)
RECOVERY_DIR="${STAGE_ROOT}/r2rce_wall_recovery_v3"
if [ -n "${RECOVERY_SHARD_DIR:-}" ] && [ -f "${RECOVERY_SHARD_DIR}/DONE.json" ]; then
  RECOVERY_DIR="${RECOVERY_SHARD_DIR}"
elif [ -n "${GCS_RECOVERY_TAR:-}" ] && [ "${GCS_RECOVERY_TAR}" != "none" ]; then
  mkdir -p "${RECOVERY_DIR}"
  echo "[$(date -u +%FT%TZ)] Staging train-only wall-recovery shards from ${GCS_RECOVERY_TAR} -> ${RECOVERY_DIR}"
  gcloud storage cp "${GCS_RECOVERY_TAR}" "${STAGE_ROOT}/wall_recovery.tar.zst"
  if command -v zstd >/dev/null 2>&1; then
    zstd -dc "${STAGE_ROOT}/wall_recovery.tar.zst" | tar -xf - -C "${RECOVERY_DIR}"
  else
    tar --zstd -xf "${STAGE_ROOT}/wall_recovery.tar.zst" -C "${RECOVERY_DIR}"
  fi
  [ -f "${RECOVERY_DIR}/index.json" ] && [ -f "${RECOVERY_DIR}/DONE.json" ] || { echo "FATAL: incomplete RECOVERY_DIR=${RECOVERY_DIR}" >&2; exit 2; }
else
  RECOVERY_DIR=""
fi

# 4. Stage frozen-lineage backbone checkpoint (`N0`, `N1`, or `V2`) cleanly into /tmp
BASE_HF_DIR="${BASE_HF_DIR:-/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a}"
M544_TAR="${M544_TAR:-/project/community/jjyeung/okh7/i_bb09a77d/m.tar}"
M544_PRE="${M544_PRE:-ap/8865619b/runs/469ddece/m544}"
M544_ART="${M544_ART:-ap/93ccadab/m544/artifact.json}"
M544_ART_SHA="${M544_ART_SHA:-1d6eeb28f51688c414cfe069d3d9da2f9308a4d8cc7b80261b14a5973c5f15ef}"

INIT_CKPT="${STAGE_ROOT}/backbone_${ARM}"
BACKBONE_TYPE="qwen35"

case "${ARM}" in
  N0)
    mkdir -p "${INIT_CKPT}"
    for f in "${BASE_HF_DIR}"/*; do cp -L "$f" "${INIT_CKPT}/$(basename "$f")"; done
    ;;
  N1)
    mkdir -p "${INIT_CKPT}" "${STAGE_ROOT}/m544_extract"
    for f in "${BASE_HF_DIR}"/*; do
      bn="$(basename "$f")"
      case "$bn" in model*.safetensors*) ;; *) cp -L "$f" "${INIT_CKPT}/${bn}" ;; esac
    done
    tar xf "${M544_TAR}" -C "${STAGE_ROOT}/m544_extract" "${M544_PRE}/full_weights" "${M544_ART}"
    got_sha=$(sha256sum "${STAGE_ROOT}/m544_extract/${M544_ART}" | cut -d' ' -f1)
    [ "${got_sha}" = "${M544_ART_SHA}" ] || { echo "REFUSED: m544 artifact sha ${got_sha} != ${M544_ART_SHA}" >&2; exit 4; }
    [ ! -e "${STAGE_ROOT}/m544_extract/${M544_PRE}/heads.pt" ] || { echo "REFUSED: heads.pt extracted" >&2; exit 4; }
    cp "${STAGE_ROOT}/m544_extract/${M544_PRE}/full_weights/"* "${INIT_CKPT}/"
    cp "${STAGE_ROOT}/m544_extract/${M544_ART}" "${INIT_CKPT}/student_artifact.json"
    ;;
  V2)
    BACKBONE_TYPE="spatial_v2"
    : "${V2_GCS_URI:?Must set V2_GCS_URI=gs://... for ARM=V2}"
    mkdir -p "${INIT_CKPT}"
    gcloud storage cp -r "${V2_GCS_URI}/*" "${INIT_CKPT}/"
    ;;
  *)
    echo "REFUSED: unknown ARM=${ARM} (expected N0|N1|V2)" >&2
    exit 4
    ;;
esac

# 4b. nav_v5: initial bundle (BEST_BUNDLE_READY verified, weights sha256 pinned) + collected on-policy shards
NAV5_FLAGS=()
INIT_NAV_BUNDLE_GCS="${INIT_NAV_BUNDLE_GCS:-}"
ONPOLICY_SHARDS_GCS="${ONPOLICY_SHARDS_GCS:-}"
ONPOLICY_BATCH_FRAC="${ONPOLICY_BATCH_FRAC:-0.5}"
if [ -n "${INIT_NAV_BUNDLE_GCS}" ]; then
  case "${ARM}" in N0|N1) ;; *) echo "REFUSED: INIT_NAV_BUNDLE_GCS supports ARM=N0|N1 only" >&2; exit 4 ;; esac
  [[ "${INIT_NAV_BUNDLE_WEIGHTS_SHA256:-}" =~ ^[0-9a-f]{64}$ ]] || { echo "FATAL: INIT_NAV_BUNDLE_WEIGHTS_SHA256 must be 64 hex" >&2; exit 2; }
  INIT_BUNDLE_DIR="${STAGE_ROOT}/init_nav_bundle"
  mkdir -p "${INIT_BUNDLE_DIR}"
  echo "[$(date -u +%FT%TZ)] Staging init bundle ${INIT_NAV_BUNDLE_GCS}"
  gcloud storage cp -r "${INIT_NAV_BUNDLE_GCS%/}/*" "${INIT_BUNDLE_DIR}/"
  "${PYTHON_BIN}" -B - "${INIT_BUNDLE_DIR}" "${INIT_NAV_BUNDLE_WEIGHTS_SHA256}" <<'PYI' || { echo "FATAL: init bundle failed its READY / sha256 check" >&2; exit 4; }
import hashlib, json, sys
from pathlib import Path
b, want = Path(sys.argv[1]), sys.argv[2]
m = json.loads((b / "BEST_BUNDLE_READY.json").read_text())
assert m.get("status") == "READY" and m.get("hash_scope") == "recursive", m.get("status")
files = dict(m.get("files_sha256") or {})
disk = sorted(p.relative_to(b).as_posix() for p in b.rglob("*") if p.is_file() and p.name != "BEST_BUNDLE_READY.json")
assert sorted(files) == disk, (sorted(set(files) ^ set(disk)))[:10]
for name, h in files.items():
    d = hashlib.sha256()
    with open(b / name, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 24), b""):
            d.update(chunk)
    assert d.hexdigest() == h, name
assert m["weights_sha256"] == want and files[m["weights_file"]] == want, (m["weights_sha256"], want)
print(f"[init_bundle] READY step={m.get('step')} {m['weights_file']} sha256={want} ({len(files)} files verified)")
PYI
  NAV5_FLAGS+=(--init-nav-bundle "${INIT_BUNDLE_DIR}")
fi
if [ -n "${ONPOLICY_SHARDS_GCS}" ]; then
  [ -n "${BALANCED_BATCH_QUOTA}" ] || { echo "FATAL: ONPOLICY_SHARDS_GCS needs BALANCED_BATCH_QUOTA" >&2; exit 2; }
  ONP_DIRS=""; _k=0
  for _u in ${ONPOLICY_SHARDS_GCS//,/ }; do
    _d="${STAGE_ROOT}/onpolicy_${_k}"; mkdir -p "${_d}"
    gcloud storage ls "${_u%/}/COLLECT_COMPLETE" >/dev/null || { echo "FATAL: ${_u} has no COLLECT_COMPLETE" >&2; exit 4; }
    echo "[$(date -u +%FT%TZ)] Staging on-policy shard ${_u%/}/onpolicy_shard -> ${_d}"
    gcloud storage cp -r "${_u%/}/onpolicy_shard" "${_d}/"
    "${PYTHON_BIN}" -B - "${_d}/onpolicy_shard" <<'PYO' || { echo "FATAL: on-policy shard ${_u} failed its checks" >&2; exit 4; }
import hashlib, json, sys
from pathlib import Path
d = Path(sys.argv[1])
done = json.loads((d / "DONE.json").read_text()); idx = json.loads((d / "index.json").read_text())
assert done["status"] == "DONE" and done["index_sha256"] == hashlib.sha256((d / "index.json").read_bytes()).hexdigest()
for rel, h in done["files_sha256"].items():
    assert hashlib.sha256((d / rel).read_bytes()).hexdigest() == h, rel
print(f"[onpolicy] {d}: {idx['num_episodes']} episodes, {idx['total_steps']} states, scenes {len(idx['scenes'])}, totals {json.dumps(idx['totals'])}")
PYO
    ONP_DIRS="${ONP_DIRS:+${ONP_DIRS},}${_d}/onpolicy_shard"; _k=$((_k + 1))
  done
  # The staged shards together must be exactly the frozen collection manifest's episodes (no duplicate, none missing,
  # training scenes only), each collected by the pinned bundle step, with < 5% follower failures.
  "${PYTHON_BIN}" -B - "${CODE_DIR}/manifests/r2rce_train_onpolicy_v5_manifest.json" "${ONP_DIRS}" <<'PYU' || { echo "FATAL: on-policy shard union check failed" >&2; exit 4; }
import json, sys
from pathlib import Path
man = json.loads(Path(sys.argv[1]).read_text())["splits"]["train_onpolicy_v5"]
want = [str(e) for e in man["episode_ids"]]
got, fails, states = [], 0, 0
for d in sys.argv[2].split(","):
    idx = json.loads((Path(d) / "index.json").read_text())
    got += [str(e["episode_id"]) for e in idx["episodes"]]
    fails += int(idx["totals"]["follower_fail_states"]); states += int(idx["total_steps"])
    wr = (idx.get("collection") or {}).get("worker_ready") or {}
    print(f"[onpolicy] {d}: bundle={idx['collection'].get('bundle_dir')} ready_keys={sorted(wr)[:6]}")
dups = sorted({e for e in got if got.count(e) > 1})
assert not dups, f"duplicate on-policy episodes {dups[:10]}"
assert sorted(got) == sorted(want), f"union != manifest: missing {sorted(set(want) - set(got))[:10]} extra {sorted(set(got) - set(want))[:10]}"
assert states > 0 and fails <= 0.05 * states, f"follower failures {fails}/{states}"
print(f"[onpolicy] union OK: {len(got)} episodes = manifest, {states} states, follower failures {fails}")
PYU
  NAV5_FLAGS+=(--onpolicy-shard-dirs "${ONP_DIRS}" --onpolicy-batch-frac "${ONPOLICY_BATCH_FRAC}")
fi
echo "[$(date -u +%FT%TZ)] nav_v5 flags=[${NAV5_FLAGS[*]:-}]"

# 5. Launch 4x H100 training (default: PyTorch FSDP2 FP32-master/BF16-compute; legacy opt-in: SHARDING=deepspeed)
EXTRA_FLAGS=()
if [ "${FACTORIZED_STOP_HEAD}" = "1" ]; then
  EXTRA_FLAGS+=(--factorized-stop-head)
fi
if [ "${SUBGOAL_COND_MOVE}" = "1" ]; then
  EXTRA_FLAGS+=(--subgoal-cond-move)
fi
if [ "${DROP_PREV_ACTION}" = "1" ]; then
  EXTRA_FLAGS+=(--drop-prev-action)
fi
EXTRA_FLAGS+=(--proprio-mode "${PROPRIO_MODE}")
if [ "${DROP_SIM_XY}" = "1" ]; then
  EXTRA_FLAGS+=(--drop-sim-xy)
fi
if [ -n "${BALANCED_BATCH_QUOTA}" ]; then
  EXTRA_FLAGS+=(--balanced-batch-quota "${BALANCED_BATCH_QUOTA}")
fi
if [ -n "${RECOVERY_DIR:-}" ] && [ -f "${RECOVERY_DIR}/DONE.json" ]; then
  EXTRA_FLAGS+=(--recovery-shard-dir "${RECOVERY_DIR}" --recovery-mix-frac "${RECOVERY_MIX_FRAC}")
fi
if [ "${STOP_OVERSAMPLE_PROB}" != "0" ] && [ "${STOP_OVERSAMPLE_PROB}" != "0.0" ] && [ -z "${BALANCED_BATCH_QUOTA}" ]; then
  EXTRA_FLAGS+=(--stop-oversample-prob "${STOP_OVERSAMPLE_PROB}")
fi
if [ -n "${EXCLUDE_SCENES:-}" ] && [ "${EXCLUDE_SCENES^^}" != "NONE" ]; then
  EXTRA_FLAGS+=(--exclude-scenes "${EXCLUDE_SCENES}")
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
[ "${STOP_USES_POLAR_COND}" = "0" ] && V4_FLAGS+=(--no-stop-uses-polar-cond)
if [ "${#V4_FLAGS[@]}" -gt 0 ] && [ "${SHARDING}" = "deepspeed" ] && [ "${VAL_EVERY}" -gt 0 ]; then
  echo "REFUSED: VAL_EVERY>0 (NAV_RECIPE=v4) needs SHARDING=fsdp2" >&2; exit 4
fi

if [ "${SHARDING}" = "fsdp2" ]; then
  LAUNCH_CMD=("${PYTHON_BIN}" -B -m torch.distributed.run --standalone --nproc_per_node="${NGPUS}" --master_port="${MASTER_PORT}")
  SHARDING_FLAGS=(--sharding fsdp2 --verify-cold-reload)
elif [ "${SHARDING}" = "deepspeed" ]; then
  DEEPSPEED_BIN="${DEEPSPEED_BIN:-${ENV_BIN}/deepspeed}"
  if [ ! -x "${DEEPSPEED_BIN}" ]; then
    DEEPSPEED_BIN="$(command -v deepspeed)"
  fi
  LAUNCH_CMD=("${DEEPSPEED_BIN}" --num_gpus="${NGPUS}" --master_port="${MASTER_PORT}")
  SHARDING_FLAGS=(--deepspeed "${CODE_DIR}/ds_z3_nav.json")
else
  echo "REFUSED: unknown SHARDING=${SHARDING} (expected fsdp2|deepspeed)" >&2
  exit 4
fi

rc=0
"${LAUNCH_CMD[@]}" \
  "${CODE_DIR}/train_nav_vla.py" \
  --arm "${ARM}" \
  --backbone-type "${BACKBONE_TYPE}" \
  --init-ckpt "${INIT_CKPT}" \
  --shard-dir "${SHARD_DIR}" \
  --split-manifest "${CODE_DIR}/manifests/r2rce_g4_split_manifest.json" \
  --out-dir "${OUT_DIR}" \
  "${SHARDING_FLAGS[@]}" \
  --trainable-scope full \
  --gradient-checkpointing \
  --steps "${STEPS}" \
  --batch-size "${BATCH_SIZE}" \
  --grad-accum "${GRAD_ACCUM}" \
  --history-frames "${HISTORY_FRAMES}" \
  --history-mode "${HISTORY_MODE}" \
  --image-size "${IMAGE_SIZE}" \
  --lm-lr "${LM_LR}" \
  --head-lr "${HEAD_LR}" \
  --aux-polar-weight "${AUX_POLAR_WEIGHT}" \
  --action-class-weights "${ACTION_CLASS_WEIGHTS}" \
  --action-weight-cap "${ACTION_WEIGHT_CAP}" \
  "${EXTRA_FLAGS[@]}" \
  ${V4_FLAGS[@]+"${V4_FLAGS[@]}"} \
  ${NAV5_FLAGS[@]+"${NAV5_FLAGS[@]}"} \
  --warmup-steps "${WARMUP_STEPS}" \
  --seed "${SEED}" || rc=$?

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

# 6. Upload consolidated offline bundle + logs to GCS before Slurm tears down /tmp
if [ "${rc}" -eq 0 ] && [ -f "${OUT_DIR}/TRAIN_COMPLETE" ]; then
  echo "[$(date -u +%FT%TZ)] GCS_UPLOAD_START ${GCS_DST}"
  gcloud storage cp -r "${OUT_DIR}/final_bundle" "${GCS_DST}/"
  if [ -d "${OUT_DIR}/best_bundle" ]; then
    # Held-out train_cal_dev best checkpoint (VAL_EVERY > 0); best_val.json records its step and metrics.
    if verify_best_bundle_ready "${OUT_DIR}/best_bundle" && publish_best_bundle "${OUT_DIR}/best_bundle" "${GCS_DST}/best_bundle"; then
      gcloud storage ls "${GCS_DST}/best_bundle/policy_weights.safetensors" "${GCS_DST}/best_bundle/best_val.json" \
        "${GCS_DST}/best_bundle/BEST_BUNDLE_READY.json" >/dev/null
    else
      echo "FATAL: best_bundle/ failed its BEST_BUNDLE_READY.json check or ordered upload; READY not published (final_bundle + logs still upload)" >&2
      rc=7
    fi
  fi
  gcloud storage cp "${OUT_DIR}/run_summary.json" "${OUT_DIR}/metrics.jsonl" "${OUT_DIR}/TRAIN_COMPLETE" "${GCS_DST}/"
  gcloud storage ls "${GCS_DST}/TRAIN_COMPLETE" "${GCS_DST}/run_summary.json" "${GCS_DST}/final_bundle/policy_weights.safetensors" >/dev/null
  echo "[$(date -u +%FT%TZ)] GCS_UPLOAD_DONE ${GCS_DST}"
fi
exit "${rc}"
