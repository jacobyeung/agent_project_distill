#!/usr/bin/env bash
#SBATCH --account=mt01
#SBATCH --job-name=a15_nav_evalhab
#SBATCH --partition=advanced
#SBATCH --qos=adv_4gpu_qos
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gres=gpu:4
#SBATCH --cpus-per-task=32
#SBATCH --mem=512G
#SBATCH --time=04:00:00
#SBATCH --no-requeue
#SBATCH --output=/tmp/a15_nav_evalhab_%j.out
#SBATCH --error=/tmp/a15_nav_evalhab_%j.err
# ==============================================================================
# Orchard 4x H100 closed-loop Habitat R2R-CE evaluation (portable, zero Trinity dependence).
#
# Stages from GCS onto node-local /tmp, each SHA-256 verified:
#   - r2rce_val_unseen_eval_assets.tar.zst  (navrun code + refs + rand100 + 11 val_unseen MP3D scenes)
#   - nav_habitat024_env.tar.zst            (Python 3.9 + habitat_sim 0.2.4 EGL conda env, relocatable)
#   - GCS_BUNDLE_URI                        (N0/N1 `final_bundle` or Spatial-V2 Stage-4b `final_bundle`,
#                                            byte-verified against `gcloud storage du -s`)
#   - DA3 src/deps                          (only for Spatial-V2 bundles: `nav_bridge_config.json` present)
# Preflights (Habitat + navrun import, EGL render probe, policy-worker import) run BEFORE the bundle pull.
# Runs EVAL_WORKERS shards (`--worker-idx w --num-workers N`, one GPU each, CUDA_VISIBLE_DEVICES=<gpu w> for
# Habitat EGL and the policy worker). Worker w+1 starts only after worker w writes its ready marker
# (serialized cold loads bound host RSS). Any shard failure aborts all shards (fail-closed). Then
# `--merge-only` checks completeness + zero duplicates and pools CIs/latency into `summary.json`, and
# `summary.json`, `episodes.jsonl`, `eval_meta.json` are uploaded and checked on GCS (fail-closed).
#
# Usage (through the submit helper, which stages the SHA-256-verified code tars):
#   GCS_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/<RUN>/final_bundle EVAL_WORKERS=4 \
#     spatial_v2/orchard_submit_gcs.sh eval_nav
#   2-min smoke: EVAL_WORKERS=4 MAX_EPISODES=4 GCS_BUNDLE_URI=... spatial_v2/orchard_submit_gcs.sh eval_nav
#
# Env: EVAL_WORKERS (1), SPLIT (val_unseen_600_s0), MAX_EPISODES (0 = all), MAX_STEPS (200), IMAGE_SIZE (256),
#      HFOV_DEG (90), TEMPERATURE (0), FAST_DELTANET_BACKEND / ACTION_EXIT_LAYER (Spatial-V2 inference overrides,
#      unset = bundle defaults), HABITAT_GPU_MODE (auto|index|cvd), READY_TIMEOUT_S (1800), RUN_ID, GCS_DST,
#      GCS_EVAL_ASSETS, LOCAL_BUNDLE_DIR / LOCAL_HAB_ENV / LOCAL_EVAL_ASSETS (pre-staged overrides).
# ==============================================================================

set -euo pipefail

EVAL_WORKERS="${EVAL_WORKERS:-1}"
SPLIT="${SPLIT:-val_unseen_600_s0}"
MAX_EPISODES="${MAX_EPISODES:-0}"
MAX_STEPS="${MAX_STEPS:-200}"
IMAGE_SIZE="${IMAGE_SIZE:-256}"
HFOV_DEG="${HFOV_DEG:-90}"
TEMPERATURE="${TEMPERATURE:-0}"
FAST_DELTANET_BACKEND="${FAST_DELTANET_BACKEND:-}"
ACTION_EXIT_LAYER="${ACTION_EXIT_LAYER:-}"
HABITAT_GPU_MODE="${HABITAT_GPU_MODE:-auto}"
READY_TIMEOUT_S="${READY_TIMEOUT_S:-1800}"
MIN_TMP_GIB="${MIN_TMP_GIB:-60}"
for _v in EVAL_WORKERS MAX_EPISODES MAX_STEPS IMAGE_SIZE READY_TIMEOUT_S MIN_TMP_GIB; do
  case "${!_v}" in ''|*[!0-9]*) echo "FATAL: ${_v} must be a non-negative integer, got '${!_v}'" >&2; exit 2 ;; esac
done
if [ -n "${ACTION_EXIT_LAYER}" ]; then
  case "${ACTION_EXIT_LAYER}" in *[!0-9]*) echo "FATAL: ACTION_EXIT_LAYER must be an integer" >&2; exit 2 ;; esac
fi
[ "${EVAL_WORKERS}" -ge 1 ] && [ "${EVAL_WORKERS}" -le 8 ] || { echo "FATAL: EVAL_WORKERS must be 1..8" >&2; exit 2; }
case "${SPLIT}" in val_unseen_600_s0|rand100) ;; *) echo "FATAL: SPLIT must be val_unseen_600_s0 or rand100, got '${SPLIT}'" >&2; exit 2 ;; esac
case "${HABITAT_GPU_MODE}" in auto|index|cvd) ;; *) echo "FATAL: HABITAT_GPU_MODE must be auto|index|cvd" >&2; exit 2 ;; esac

BUCKET="${ORCH_BUCKET:-gs://cmu-gpucloud-jjyeung}"
GCS_EVAL_ASSETS="${GCS_EVAL_ASSETS:-${BUCKET}/nav_e2e_vla/eval_assets}"
GCS_BUNDLE_URI="${GCS_BUNDLE_URI:-}"
LOCAL_BUNDLE_DIR="${LOCAL_BUNDLE_DIR:-}"
if [ -z "${GCS_BUNDLE_URI}" ] && [ -z "${LOCAL_BUNDLE_DIR}" ]; then
  echo "FATAL: set GCS_BUNDLE_URI=gs://.../final_bundle (or LOCAL_BUNDLE_DIR)" >&2
  exit 3
fi

JOB_TAG="${SLURM_JOB_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
if [ -n "${GCS_BUNDLE_URI}" ]; then
  _b="${GCS_BUNDLE_URI%/}"; _b="${_b%/final_bundle}"; BUNDLE_TAG="$(basename "${_b}")"
else
  BUNDLE_TAG="$(basename "$(dirname "${LOCAL_BUNDLE_DIR%/}")")"
fi
BUNDLE_TAG="${BUNDLE_TAG%.tar.zst}"
RUN_ID="${RUN_ID:-evalhab_${BUNDLE_TAG}_${SPLIT}_me${MAX_EPISODES}_w${EVAL_WORKERS}_j${JOB_TAG}}"
WORK_ROOT="${WORK_ROOT:-/tmp/a15_nav_evalhab_${JOB_TAG}}"
CACHE_ROOT="${WORK_ROOT}/cache"
STAGE_ROOT="${WORK_ROOT}/stage"
OUT_DIR="${WORK_ROOT}/out/${RUN_ID}"
LOG_DIR="${OUT_DIR}/logs"
GCS_DST="${GCS_DST:-${BUCKET}/nav_e2e_vla/eval/${RUN_ID}}"
mkdir -p "${CACHE_ROOT}" "${STAGE_ROOT}" "${OUT_DIR}" "${LOG_DIR}"

# 1. All caches, config and temp dirs on node-local /tmp (zero /home or /project writes)
export HOME="${WORK_ROOT}/home"
export TMPDIR="${CACHE_ROOT}/tmp"
export XDG_CACHE_HOME="${CACHE_ROOT}/xdg"
export XDG_CONFIG_HOME="${WORK_ROOT}/xdg_config"
export XDG_DATA_HOME="${WORK_ROOT}/xdg_data"
export XDG_RUNTIME_DIR="${WORK_ROOT}/xdg_runtime"
export HF_HOME="${CACHE_ROOT}/hf"
export HUGGINGFACE_HUB_CACHE="${CACHE_ROOT}/hf/hub"
export TORCH_HOME="${CACHE_ROOT}/torch"
export TRITON_CACHE_DIR="${CACHE_ROOT}/triton"
export PIP_CACHE_DIR="${CACHE_ROOT}/pip"
export MPLCONFIGDIR="${WORK_ROOT}/mplconfig"
mkdir -p "${HOME}" "${TMPDIR}" "${XDG_CACHE_HOME}" "${XDG_CONFIG_HOME}" "${XDG_DATA_HOME}" "${XDG_RUNTIME_DIR}" \
  "${HUGGINGFACE_HUB_CACHE}" "${TORCH_HOME}" "${TRITON_CACHE_DIR}" "${PIP_CACHE_DIR}" "${MPLCONFIGDIR}"
chmod 700 "${XDG_RUNTIME_DIR}"
if [ -n "${CLOUDSDK_CONFIG:-}" ] && [[ "${CLOUDSDK_CONFIG}" == /tmp/* ]] && [ -d "${CLOUDSDK_CONFIG}" ]; then
  : # submit helper already staged a node-local copy
else
  ORCH_GCLOUD_SRC="${ORCH_GCLOUD_SRC:-/project/community/jjyeung/gcloud}"
  export CLOUDSDK_CONFIG="${WORK_ROOT}/gcloud_cfg"
  mkdir -p "${CLOUDSDK_CONFIG}"
  cp -r "${ORCH_GCLOUD_SRC}/." "${CLOUDSDK_CONFIG}/" || { echo "FATAL: cannot copy gcloud config from ${ORCH_GCLOUD_SRC}" >&2; exit 1; }
fi
export MALLOC_ARENA_MAX=2
export PYTHONUNBUFFERED=1
export PYTHONDONTWRITEBYTECODE=1
export TOKENIZERS_PARALLELISM=false
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-4}"
export PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True"
# Headless EGL + quiet Habitat/Magnum logs
unset DISPLAY
export MAGNUM_LOG="${MAGNUM_LOG:-quiet}"
export HABITAT_SIM_LOG="${HABITAT_SIM_LOG:-quiet}"
export MAGNUM_GPU_VALIDATION=OFF

# Live log mirror through /proc/<main pid>/fd/{1,2} (Slurm job_container hides the host-side --output file)
ORCH_LOG_OUT="${ORCH_LOG_OUT:-/tmp/a15_nav_evalhab_${SLURM_JOB_ID:-local}.out}"
ORCH_LOG_ERR="${ORCH_LOG_ERR:-/tmp/a15_nav_evalhab_${SLURM_JOB_ID:-local}.err}"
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

EVAL_PIDS=()
stop_eval_workers() {
  local p
  for p in "${EVAL_PIDS[@]:-}"; do
    [ -n "${p}" ] && kill -TERM "${p}" 2>/dev/null || true
  done
  for p in "${EVAL_PIDS[@]:-}"; do
    [ -n "${p}" ] && wait "${p}" 2>/dev/null || true
  done
  EVAL_PIDS=()
}
on_exit() {
  local rc=$?
  trap - EXIT
  stop_eval_workers
  if [ "${rc}" -ne 0 ] && [ -n "${GCS_DST:-}" ] && [ -d "${LOG_DIR:-/nonexistent}" ] && [ "${UPLOADED_FAIL_LOGS:-0}" = "0" ]; then
    gcloud storage cp -r "${LOG_DIR}" "${GCS_DST}/failed_logs_j${JOB_TAG}/" >/dev/null 2>&1 || true
  fi
  if [ -n "${ORCH_MIRROR_PID:-}" ]; then kill "${ORCH_MIRROR_PID}" 2>/dev/null || true; fi
  orch_log_flush
  exit "${rc}"
}
if [ -n "${GCS_LIVE_LOG_URI:-}" ] && [ "${ORCH_LOG_MIRROR:-1}" != "0" ]; then
  if [ -n "${ORCH_MIRROR_PID:-}" ]; then kill "${ORCH_MIRROR_PID}" 2>/dev/null || true; fi
  ( while true; do sleep 60; orch_log_flush; done ) >/dev/null 2>&1 &
  ORCH_MIRROR_PID=$!
fi
trap on_exit EXIT
trap 'exit 143' TERM INT

echo "[$(date -u +%FT%TZ)] nav closed-loop Habitat eval on $(hostname -s) job=${JOB_TAG} run=${RUN_ID} workers=${EVAL_WORKERS} split=${SPLIT} max_episodes=${MAX_EPISODES} bundle=${GCS_BUNDLE_URI:-${LOCAL_BUNDLE_DIR}}"
if command -v nvidia-smi >/dev/null 2>&1; then nvidia-smi --query-gpu=index,name,memory.total --format=csv || true; fi
df -h /tmp || true
FREE_TMP_GIB=$(df -BG "${WORK_ROOT}" | awk 'NR==2 {gsub("G","",$4); print $4}')
if [ "${FREE_TMP_GIB:-0}" -lt "${MIN_TMP_GIB}" ]; then
  echo "FATAL: ${WORK_ROOT} has only ${FREE_TMP_GIB} GiB free (< ${MIN_TMP_GIB} GiB required)" >&2
  exit 1
fi

# GPU list: the job's CUDA_VISIBLE_DEVICES (Slurm) or nvidia-smi indices; worker w uses GPU_LIST[w].
if [ -n "${CUDA_VISIBLE_DEVICES:-}" ]; then
  IFS=',' read -r -a GPU_LIST <<<"${CUDA_VISIBLE_DEVICES}"
elif command -v nvidia-smi >/dev/null 2>&1; then
  mapfile -t GPU_LIST < <(nvidia-smi --query-gpu=index --format=csv,noheader | tr -d ' ')
else
  GPU_LIST=()
fi
if [ "${#GPU_LIST[@]}" -lt "${EVAL_WORKERS}" ]; then
  echo "FATAL: EVAL_WORKERS=${EVAL_WORKERS} but only ${#GPU_LIST[@]} GPU(s) visible (${GPU_LIST[*]:-none})" >&2
  exit 2
fi
echo "[gpus] GPU_LIST=${GPU_LIST[*]}"

extract_zst_tar() {
  local archive="$1" dest="$2"
  mkdir -p "${dest}"
  zstd -dc "${archive}" | tar -xf - -C "${dest}"
}
# Download <uri> and <uri>.sha256 into <dir>; fail closed on any mismatch.
fetch_verified() {
  local uri="$1" dir="$2" base want got
  base="$(basename "${uri}")"
  mkdir -p "${dir}"
  gcloud storage cp "${uri}" "${dir}/${base}" || { echo "FATAL: download failed ${uri}" >&2; exit 4; }
  gcloud storage cp "${uri}.sha256" "${dir}/${base}.sha256" || { echo "FATAL: download failed ${uri}.sha256" >&2; exit 4; }
  want="$(awk '{print $1}' "${dir}/${base}.sha256")"
  got="$(sha256sum "${dir}/${base}" | awk '{print $1}')"
  [ -n "${want}" ] && [ "${want}" = "${got}" ] || { echo "FATAL: sha256 mismatch for ${uri}: want ${want} got ${got}" >&2; exit 4; }
  echo "[stage] sha256 OK ${base} ${got}"
}

CODE_DIR="${CODE_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
REPO_ROOT="${CODE_ROOT:-$(dirname "${CODE_DIR}")}"
SPLIT_MANIFEST="${SPLIT_MANIFEST:-${CODE_DIR}/manifests/r2rce_g4_split_manifest.json}"
[ -f "${SPLIT_MANIFEST}" ] || { echo "FATAL: missing split manifest ${SPLIT_MANIFEST}" >&2; exit 2; }
if [ -f "${SPLIT_MANIFEST}.sha256" ]; then
  [ "$(awk '{print $1}' "${SPLIT_MANIFEST}.sha256")" = "$(sha256sum "${SPLIT_MANIFEST}" | awk '{print $1}')" ] \
    || { echo "FATAL: split manifest sha256 mismatch ${SPLIT_MANIFEST}" >&2; exit 2; }
fi

# 2. Stage eval assets + nav_habitat024 env (SHA-256 verified)
if [ -n "${LOCAL_EVAL_ASSETS:-}" ]; then
  ASSETS_DIR="${LOCAL_EVAL_ASSETS}"
else
  ASSETS_DIR="${STAGE_ROOT}/nav_eval_assets"
  echo "[$(date -u +%FT%TZ)] Staging eval assets ${GCS_EVAL_ASSETS}/r2rce_val_unseen_eval_assets.tar.zst"
  fetch_verified "${GCS_EVAL_ASSETS}/r2rce_val_unseen_eval_assets.tar.zst" "${STAGE_ROOT}/dl"
  extract_zst_tar "${STAGE_ROOT}/dl/r2rce_val_unseen_eval_assets.tar.zst" "${ASSETS_DIR}"
fi
ASSETS_DIR="$(cd "${ASSETS_DIR}" && pwd -P)"
NAVRUN_ROOT="${ASSETS_DIR}/navrun"
[ -f "${NAVRUN_ROOT}/navrun/paths.py" ] && [ -d "${ASSETS_DIR}/navrun_inputs/scenes/mp3d" ] \
  || { echo "FATAL: incomplete eval assets at ${ASSETS_DIR}" >&2; exit 4; }
if [ -n "${LOCAL_HAB_ENV:-}" ]; then
  HAB_ENV="${LOCAL_HAB_ENV}"
else
  HAB_ENV="${STAGE_ROOT}/nav_habitat024"
  echo "[$(date -u +%FT%TZ)] Staging nav_habitat024 env ${GCS_EVAL_ASSETS}/nav_habitat024_env.tar.zst"
  fetch_verified "${GCS_EVAL_ASSETS}/nav_habitat024_env.tar.zst" "${STAGE_ROOT}/dl"
  extract_zst_tar "${STAGE_ROOT}/dl/nav_habitat024_env.tar.zst" "${STAGE_ROOT}"
fi
HAB_PY="${HAB_ENV}/bin/python"
[ -x "${HAB_PY}" ] || { echo "FATAL: missing ${HAB_PY}" >&2; exit 4; }

# glvnd: prefer the host libEGL/libOpenGL (NVIDIA vendor ICD); fall back to the shipped copies only if absent.
ORIG_LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}"
HAB_LD="${HAB_ENV}/lib${ORIG_LD_LIBRARY_PATH:+:${ORIG_LD_LIBRARY_PATH}}"
if ! { ldconfig -p 2>/dev/null | grep -q 'libEGL.so.1' && ldconfig -p 2>/dev/null | grep -q 'libOpenGL.so.0'; }; then
  if [ -d "${HAB_ENV}/hostlibs_glvnd" ]; then
    echo "[egl] host lacks libEGL/libOpenGL; using shipped glvnd copies"
    HAB_LD="${HAB_LD}:${HAB_ENV}/hostlibs_glvnd"
  fi
fi
if [ -z "${__EGL_VENDOR_LIBRARY_FILENAMES:-}" ] && [ ! -f /usr/share/glvnd/egl_vendor.d/10_nvidia.json ]; then
  NV_EGL="$(ldconfig -p 2>/dev/null | awk '/libEGL_nvidia.so.0/ {print $NF; exit}')"
  if [ -n "${NV_EGL}" ]; then
    printf '{"file_format_version":"1.0.0","ICD":{"library_path":"%s"}}\n' "${NV_EGL}" >"${WORK_ROOT}/10_nvidia.json"
    export __EGL_VENDOR_LIBRARY_FILENAMES="${WORK_ROOT}/10_nvidia.json"
    echo "[egl] using generated vendor file for ${NV_EGL}"
  fi
fi
export NAV_WORKER_LD_LIBRARY_PATH="${ORIG_LD_LIBRARY_PATH}"
hab_py() { LD_LIBRARY_PATH="${HAB_LD}" NAVRUN_ROOT="${NAVRUN_ROOT}" PYTHONPATH="${NAVRUN_ROOT}:${CODE_DIR}" "${HAB_PY}" -B "$@"; }

# 3. Preflight A: Habitat + navrun + evaluator imports (before any bundle download)
hab_py -c "
import habitat_sim, numpy, scipy, quaternion, navrun.paths as p, eval_nav_closed_loop as e
assert str(p.INPUTS).startswith('${ASSETS_DIR}'), p.INPUTS
print('PREFLIGHT_OK habitat_sim', habitat_sim.__version__, 'navrun', p.ROOT, 'inputs', p.INPUTS)
" || { echo "FATAL: nav_habitat024 preflight (habitat_sim/navrun/eval_nav_closed_loop import) failed" >&2; exit 4; }

# 3b. Preflight B: EGL render probe; picks how Habitat's gpu_device_id maps onto GPU_LIST[w].
cat >"${WORK_ROOT}/egl_probe.py" <<'PROBE_EOF'
import sys
from pathlib import Path
import numpy as np
from eval_nav_closed_loop import _HabitatGpuProxy, load_eval_episodes
from navrun.config import Config
from navrun.sim import Environment
manifest, split, image_size, gpu_id = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
episodes, _ = load_eval_episodes(manifest, split, max_episodes=1)
env = Environment(config=Config(render=True, rgb_px=image_size, hfov_deg=90.0, step_cap=5))
env.hs = _HabitatGpuProxy(env.hs, gpu_id)
rgb = env.reset(episodes[0])
env.close()
assert rgb is not None and rgb.shape == (image_size, image_size, 3), getattr(rgb, "shape", None)
assert float(np.asarray(rgb, dtype=np.float32).std()) > 0.0, "blank EGL frame"
print(f"EGL_PROBE_OK gpu_device_id={gpu_id} mean={float(rgb.mean()):.2f}")
PROBE_EOF
egl_probe() {  # <cuda_visible_devices> <gpu_device_id>
  CUDA_VISIBLE_DEVICES="$1" hab_py "${WORK_ROOT}/egl_probe.py" "${SPLIT_MANIFEST}" "${SPLIT}" "${IMAGE_SIZE}" "$2" \
    >>"${LOG_DIR}/egl_probe.log" 2>&1
}
if [ "${HABITAT_GPU_MODE}" = "auto" ]; then
  if [ "${EVAL_WORKERS}" -eq 1 ]; then
    if egl_probe "${GPU_LIST[0]}" 0; then HABITAT_GPU_MODE="cvd"; fi
  elif egl_probe "${GPU_LIST[1]}" "${GPU_LIST[1]}"; then
    HABITAT_GPU_MODE="index"   # EGL enumerates every GPU regardless of CUDA_VISIBLE_DEVICES
  elif egl_probe "${GPU_LIST[1]}" 0; then
    HABITAT_GPU_MODE="cvd"     # EGL honours CUDA_VISIBLE_DEVICES: one device, index 0
  fi
  if [ "${HABITAT_GPU_MODE}" = "auto" ]; then
    echo "FATAL: Habitat EGL render probe failed (see ${LOG_DIR}/egl_probe.log)" >&2
    tail -n 40 "${LOG_DIR}/egl_probe.log" >&2 || true
    exit 4
  fi
fi
echo "[egl] HABITAT_GPU_MODE=${HABITAT_GPU_MODE}"
grep -h EGL_PROBE_OK "${LOG_DIR}/egl_probe.log" 2>/dev/null || true

# 4. Bundle type (cheap ls before the big pull) + DA3 staging for Spatial-V2 bundles
IS_S2=0
if [ -n "${LOCAL_BUNDLE_DIR}" ]; then
  [ -f "${LOCAL_BUNDLE_DIR}/nav_bridge_config.json" ] && IS_S2=1
elif [[ "${GCS_BUNDLE_URI}" != *.tar.zst ]]; then
  gcloud storage ls "${GCS_BUNDLE_URI%/}/nav_bridge_config.json" >/dev/null 2>&1 && IS_S2=1
fi
echo "[bundle] IS_SPATIAL_V2=${IS_S2}"

ENV_BIN="${ENV_BIN:-/project/community/jjyeung/45e92888780e/envs/e_sv/bin}"
PYTHON_BIN="${PYTHON_BIN:-${ENV_BIN}/python}"
[ -x "${PYTHON_BIN}" ] || { echo "FATAL: policy worker python ${PYTHON_BIN} not executable" >&2; exit 4; }
WORKER_PP="${CODE_DIR}:${REPO_ROOT}"
if [ "${IS_S2}" = "1" ]; then
  GCS_DATA_BASE="${GCS_DATA_BASE:-${BUCKET}/spatial_v2/stage2_data_v1}"
  GCS_DA3_SRC_TAR="${GCS_DA3_SRC_TAR:-${GCS_DATA_BASE}/da3_src.tar.zst}"
  GCS_DA3_DEPS_TAR="${GCS_DA3_DEPS_TAR:-${GCS_DATA_BASE}/da3_deps.tar.zst}"
  if [ -z "${DA3_SRC_DIR:-}" ]; then
    gcloud storage cp "${GCS_DA3_SRC_TAR}" "${STAGE_ROOT}/da3_src.tar.zst"
    extract_zst_tar "${STAGE_ROOT}/da3_src.tar.zst" "${STAGE_ROOT}/da3_src"
    FOUND_DA3=$(find "${STAGE_ROOT}/da3_src" -maxdepth 4 -type d -name 'depth_anything_3' | head -n 1 || true)
    [ -n "${FOUND_DA3}" ] || { echo "FATAL: depth_anything_3 not inside ${GCS_DA3_SRC_TAR}" >&2; exit 4; }
    DA3_SRC_DIR="$(dirname "${FOUND_DA3}")"
  fi
  if [ -z "${DA3_DEPS_DIR:-}" ]; then
    gcloud storage cp "${GCS_DA3_DEPS_TAR}" "${STAGE_ROOT}/da3_deps.tar.zst"
    extract_zst_tar "${STAGE_ROOT}/da3_deps.tar.zst" "${STAGE_ROOT}/da3_deps"
    FOUND_ADDICT=$(find "${STAGE_ROOT}/da3_deps" -maxdepth 3 -type d -name 'addict' | head -n 1 || true)
    [ -n "${FOUND_ADDICT}" ] || { echo "FATAL: addict not inside ${GCS_DA3_DEPS_TAR}" >&2; exit 4; }
    DA3_DEPS_DIR="$(dirname "${FOUND_ADDICT}")"
  fi
  WORKER_PP="${WORKER_PP}:${DA3_SRC_DIR}:${DA3_DEPS_DIR}"
fi

# 4b. Preflight C: policy worker imports (e_sv) before the bundle pull
WORKER_IMPORTS="import torch, transformers, safetensors, numpy, nav_policy, nav_policy_worker"
[ "${IS_S2}" = "1" ] && WORKER_IMPORTS="${WORKER_IMPORTS}, spatial_v2_nav_bridge, addict, depth_anything_3.cfg"
LD_LIBRARY_PATH="${ORIG_LD_LIBRARY_PATH}" PYTHONPATH="${WORKER_PP}" PYTHONNOUSERSITE=1 "${PYTHON_BIN}" -B -c \
  "${WORKER_IMPORTS}; print('PREFLIGHT_OK policy worker torch', torch.__version__, 'transformers', transformers.__version__, 'cuda', torch.cuda.is_available())" \
  || { echo "FATAL: policy worker import preflight failed under ${PYTHON_BIN}" >&2; exit 4; }

# 5. Stage the model bundle (byte-verified against GCS)
BUNDLE_DIR="${STAGE_ROOT}/bundle"
if [ -n "${LOCAL_BUNDLE_DIR}" ]; then
  BUNDLE_DIR="${LOCAL_BUNDLE_DIR}"
elif [[ "${GCS_BUNDLE_URI}" == *.tar.zst ]]; then
  fetch_verified "${GCS_BUNDLE_URI}" "${STAGE_ROOT}/dl"
  extract_zst_tar "${STAGE_ROOT}/dl/$(basename "${GCS_BUNDLE_URI}")" "${BUNDLE_DIR}"
  [ -f "${BUNDLE_DIR}/nav_bridge_config.json" ] && IS_S2=1
else
  echo "[$(date -u +%FT%TZ)] Staging bundle ${GCS_BUNDLE_URI} -> ${BUNDLE_DIR}"
  mkdir -p "${BUNDLE_DIR}"
  REMOTE_BYTES=$(gcloud storage du -s "${GCS_BUNDLE_URI%/}" | awk 'NR==1 {print $1}')
  gcloud storage cp -r "${GCS_BUNDLE_URI%/}/*" "${BUNDLE_DIR}/"
  LOCAL_BYTES=$(find "${BUNDLE_DIR}" -type f -printf '%s\n' | awk '{s+=$1} END {printf "%d", s+0}')
  [ -n "${REMOTE_BYTES}" ] && [ "${REMOTE_BYTES}" = "${LOCAL_BYTES}" ] \
    || { echo "FATAL: bundle byte mismatch remote=${REMOTE_BYTES} local=${LOCAL_BYTES}" >&2; exit 4; }
  echo "[stage] bundle bytes OK ${LOCAL_BYTES}"
fi
if [ "${IS_S2}" = "1" ]; then
  [ -f "${BUNDLE_DIR}/model_config.json" ] || [ -f "${BUNDLE_DIR}/bundle_config.json" ] \
    || { echo "FATAL: Spatial-V2 bundle lacks model_config.json/bundle_config.json" >&2; exit 3; }
  BUNDLE_FLAG=(--spatial-v2-bundle "${BUNDLE_DIR}")
else
  [ -f "${BUNDLE_DIR}/nav_policy_config.json" ] && [ -f "${BUNDLE_DIR}/dtype_manifest.json" ] \
    || { echo "FATAL: N0/N1 bundle lacks nav_policy_config.json/dtype_manifest.json" >&2; exit 3; }
  BUNDLE_FLAG=(--bundle-dir "${BUNDLE_DIR}")
fi
EXTRA_FLAGS=()
[ -n "${FAST_DELTANET_BACKEND}" ] && EXTRA_FLAGS+=(--fast-deltanet-backend "${FAST_DELTANET_BACKEND}")
[ -n "${ACTION_EXIT_LAYER}" ] && EXTRA_FLAGS+=(--action-exit-layer "${ACTION_EXIT_LAYER}")

SHM_DIR="${SHM_DIR:-}"
if [ -z "${SHM_DIR}" ]; then
  if [ -d /dev/shm ] && [ -w /dev/shm ]; then SHM_DIR="/dev/shm/a15_nav_evalhab_${JOB_TAG}"; else SHM_DIR="${TMPDIR}/shm"; fi
fi
mkdir -p "${SHM_DIR}"

# 6. Launch shards; worker w+1 starts only after worker w is ready (serialized cold loads)
worker_alive() { kill -0 "$1" 2>/dev/null; }
abort_all() {
  echo "FATAL: $1" >&2
  local w
  for w in $(seq 0 $((EVAL_WORKERS - 1))); do
    if [ -f "${LOG_DIR}/w${w}.err" ]; then echo "---- w${w}.err (tail) ----" >&2; tail -n 30 "${LOG_DIR}/w${w}.err" >&2 || true; fi
    if [ -f "${OUT_DIR}/w${w}_policy_worker.stderr.log" ]; then
      echo "---- w${w}_policy_worker.stderr.log (tail) ----" >&2; tail -n 30 "${OUT_DIR}/w${w}_policy_worker.stderr.log" >&2 || true
    fi
  done
  stop_eval_workers
  exit 7
}
declare -A WORKER_RC=()
check_workers() {  # aborts on any non-zero exit; records clean exits
  local w p rc
  for w in "${!EVAL_PIDS[@]}"; do
    p="${EVAL_PIDS[$w]}"
    [ -n "${WORKER_RC[$w]:-}" ] && continue
    if ! worker_alive "${p}"; then
      set +e; wait "${p}"; rc=$?; set -e
      WORKER_RC[$w]="${rc}"
      [ "${rc}" -eq 0 ] || abort_all "eval worker w${w} (pid ${p}) exited rc=${rc}"
      echo "[$(date -u +%FT%TZ)] worker w${w} finished rc=0"
    fi
  done
}
T_LAUNCH=$(date +%s)
for w in $(seq 0 $((EVAL_WORKERS - 1))); do
  GPU="${GPU_LIST[$w]}"
  if [ "${HABITAT_GPU_MODE}" = "index" ]; then HAB_GPU_ID="${GPU}"; else HAB_GPU_ID=0; fi
  READY="${OUT_DIR}/w${w}.ready"
  echo "[$(date -u +%FT%TZ)] [launch] w${w} CUDA_VISIBLE_DEVICES=${GPU} habitat_gpu_device_id=${HAB_GPU_ID}"
  CUDA_VISIBLE_DEVICES="${GPU}" hab_py "${CODE_DIR}/eval_nav_closed_loop.py" \
    "${BUNDLE_FLAG[@]}" "${EXTRA_FLAGS[@]}" \
    --split-key "${SPLIT}" --split-manifest "${SPLIT_MANIFEST}" --out-dir "${OUT_DIR}" \
    --max-episodes "${MAX_EPISODES}" --max-steps "${MAX_STEPS}" --image-size "${IMAGE_SIZE}" \
    --hfov-deg "${HFOV_DEG}" --temperature "${TEMPERATURE}" \
    --worker-python "${PYTHON_BIN}" --worker-pythonpath "${WORKER_PP}" --navrun-root "${NAVRUN_ROOT}" \
    --shm-dir "${SHM_DIR}" --ready-marker-file "${READY}" \
    --worker-idx "${w}" --num-workers "${EVAL_WORKERS}" --habitat-gpu-device-id "${HAB_GPU_ID}" \
    >"${LOG_DIR}/w${w}.out" 2>"${LOG_DIR}/w${w}.err" &
  EVAL_PIDS[$w]=$!
  t0=$(date +%s)
  while [ ! -f "${READY}" ]; do
    check_workers
    [ -n "${WORKER_RC[$w]:-}" ] && [ ! -f "${READY}" ] && abort_all "w${w} exited before writing ${READY}"
    [ $(( $(date +%s) - t0 )) -lt "${READY_TIMEOUT_S}" ] || abort_all "w${w} not ready within ${READY_TIMEOUT_S}s"
    sleep 2
  done
  echo "[$(date -u +%FT%TZ)] [ready] w${w} ready after $(( $(date +%s) - t0 ))s"
done

# 7. Monitor until every shard exits (fail-closed on the first failure)
last_report=0
while :; do
  check_workers
  [ "${#WORKER_RC[@]}" -eq "${EVAL_WORKERS}" ] && break
  now=$(date +%s)
  if [ $((now - last_report)) -ge 60 ]; then
    prog=""
    for w in $(seq 0 $((EVAL_WORKERS - 1))); do
      n=0; [ -f "${OUT_DIR}/w${w}_episodes.jsonl" ] && n=$(wc -l <"${OUT_DIR}/w${w}_episodes.jsonl")
      prog="${prog} w${w}=${n}"
    done
    echo "[$(date -u +%FT%TZ)] [progress] episodes done:${prog} elapsed=$((now - T_LAUNCH))s"
    last_report=${now}
  fi
  sleep 5
done
EVAL_PIDS=()

# 8. Fail-closed merge: completeness + zero duplicates + pooled CIs/latency
hab_py "${CODE_DIR}/eval_nav_closed_loop.py" --merge-only --num-workers "${EVAL_WORKERS}" \
  --split-key "${SPLIT}" --split-manifest "${SPLIT_MANIFEST}" --max-episodes "${MAX_EPISODES}" \
  --out-dir "${OUT_DIR}" >"${LOG_DIR}/merge.out" 2>"${LOG_DIR}/merge.err" \
  || { cat "${LOG_DIR}/merge.err" >&2; echo "FATAL: merge failed" >&2; exit 8; }
[ -f "${OUT_DIR}/summary.json" ] && [ -f "${OUT_DIR}/EVAL_COMPLETE" ] || { echo "FATAL: merge wrote no summary.json" >&2; exit 8; }
hab_py -c "
import json; s = json.load(open('${OUT_DIR}/summary.json'))
print('[summary]', json.dumps({k: s[k] for k in ('num_episodes', 'num_scenes', 'metrics', 'latency_ms')}))
"

# 9. Fail-closed GCS upload
echo "[$(date -u +%FT%TZ)] GCS_UPLOAD_START ${GCS_DST}"
REQUIRED=(summary.json episodes.jsonl eval_meta.json)
OPTIONAL=(eval_summary.json EVAL_COMPLETE)
for w in $(seq 0 $((EVAL_WORKERS - 1))); do OPTIONAL+=("w${w}_meta.json" "w${w}_episodes.jsonl"); done
for f in "${REQUIRED[@]}" "${OPTIONAL[@]}"; do
  gcloud storage cp "${OUT_DIR}/${f}" "${GCS_DST}/${f}" || { echo "FATAL: upload failed ${f}" >&2; exit 9; }
done
gcloud storage cp -r "${LOG_DIR}" "${GCS_DST}/" || echo "WARNING: log upload failed" >&2
UPLOADED_FAIL_LOGS=1
for f in "${REQUIRED[@]}" EVAL_COMPLETE; do
  want=$(stat -c %s "${OUT_DIR}/${f}")
  got=$(gcloud storage ls -l "${GCS_DST}/${f}" 2>/dev/null | awk 'NR==1 {print $1}')
  [ "${got:-x}" = "${want}" ] || { echo "FATAL: post-upload check ${GCS_DST}/${f} remote=${got:-missing} local=${want}" >&2; exit 9; }
done
echo "[$(date -u +%FT%TZ)] GCS_UPLOAD_DONE ${GCS_DST} (verified ${REQUIRED[*]} EVAL_COMPLETE)"
exit 0
