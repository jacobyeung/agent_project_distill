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
#   - DA3 src/deps                          (Spatial-V2 bundles only: nav_bridge_config.json, model_config.json
#                                            or bundle_config.json; `.tar.zst` bundles are classified after extraction)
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
MIN_TMP_GIB="${MIN_TMP_GIB:-90}"  # 40.35 GiB Spatial-V2 bundle: ~45 GiB dir pull, ~76 GiB .tar.zst (archive + extract)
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

# Resolve every caller-relative path BEFORE the launcher leaves the submit directory (step 1 cd's into WORK_ROOT).
abs_path() { case "$1" in ''|/*) printf '%s' "$1" ;; *) printf '%s' "${PWD}/$1" ;; esac; }
CODE_DIR="${CODE_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
CODE_DIR="$(abs_path "${CODE_DIR}")"
LOCAL_BUNDLE_DIR="$(abs_path "${LOCAL_BUNDLE_DIR}")"
LOCAL_EVAL_ASSETS="$(abs_path "${LOCAL_EVAL_ASSETS:-}")"
LOCAL_HAB_ENV="$(abs_path "${LOCAL_HAB_ENV:-}")"
[ -z "${SPLIT_MANIFEST:-}" ] || SPLIT_MANIFEST="$(abs_path "${SPLIT_MANIFEST}")"
[ -z "${CODE_ROOT:-}" ] || CODE_ROOT="$(abs_path "${CODE_ROOT}")"
[ -z "${WORK_ROOT:-}" ] || WORK_ROOT="$(abs_path "${WORK_ROOT}")"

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
# Leave the (possibly NFS /project or /home) submit directory: `python -c` preflights put $PWD at sys.path[0]
# ahead of PYTHONPATH, and an EGL segfault would drop a core file there. No core dumps anywhere.
cd "${WORK_ROOT}" && ulimit -c 0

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
# GPU_IDX[w]: integer nvidia-smi index of GPU_LIST[w] (Habitat EGL `gpu_device_id` in index mode). Slurm may export
# `GPU-<uuid>` entries; map those through nvidia-smi. An unmappable entry stays "" (index mode impossible for it).
is_uint() { case "$1" in ''|*[!0-9]*) return 1 ;; *) return 0 ;; esac; }
declare -A UUID_TO_IDX=()
if command -v nvidia-smi >/dev/null 2>&1; then
  while IFS=',' read -r _idx _uuid; do
    _idx="${_idx// /}"; _uuid="${_uuid// /}"
    is_uint "${_idx}" && [ -n "${_uuid}" ] && UUID_TO_IDX["${_uuid}"]="${_idx}"
  done < <(nvidia-smi --query-gpu=index,uuid --format=csv,noheader 2>/dev/null || true)
fi
GPU_IDX=()
for _g in "${GPU_LIST[@]}"; do
  _g="${_g// /}"
  if is_uint "${_g}"; then GPU_IDX+=("${_g}"); continue; fi
  _i="${UUID_TO_IDX[${_g}]:-}"
  if [ -z "${_i}" ] && [ -n "${_g}" ]; then  # CUDA also accepts a unique UUID prefix (e.g. GPU-8932f937)
    _n=0
    for _u in "${!UUID_TO_IDX[@]}"; do [[ "${_u}" == "${_g}"* ]] && { _i="${UUID_TO_IDX[${_u}]}"; _n=$((_n + 1)); }; done
    [ "${_n}" -eq 1 ] || _i=""
  fi
  GPU_IDX+=("${_i}")
done
echo "[gpus] GPU_LIST=${GPU_LIST[*]} GPU_IDX=${GPU_IDX[*]:-}"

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
# Batch shells on Ubuntu images may lack /sbin in PATH; also check the usual lib dirs directly.
LDCONFIG_CACHE="$(PATH="${PATH}:/sbin:/usr/sbin" ldconfig -p 2>/dev/null || true)"
HOST_LIB_DIRS=(/usr/lib/x86_64-linux-gnu /lib/x86_64-linux-gnu /usr/lib64 /lib64 /usr/lib /usr/lib*)
host_lib_path() {  # <soname>: first host path (ldconfig cache, then direct globs), "" if absent
  local so="$1" d p
  p="$(printf '%s\n' "${LDCONFIG_CACHE}" | awk -v so="${so}" '$1 == so {print $NF; exit}')"
  if [ -n "${p}" ] && [ -e "${p}" ]; then printf '%s' "${p}"; return 0; fi
  for d in "${HOST_LIB_DIRS[@]}"; do
    [ -e "${d}/${so}" ] && { printf '%s' "${d}/${so}"; return 0; }
  done
  return 0
}
if [ -z "$(host_lib_path libEGL.so.1)" ] || [ -z "$(host_lib_path libOpenGL.so.0)" ]; then
  if [ -d "${HAB_ENV}/hostlibs_glvnd" ]; then
    echo "[egl] host lacks libEGL/libOpenGL; using shipped glvnd copies"
    HAB_LD="${HAB_LD}:${HAB_ENV}/hostlibs_glvnd"
  fi
fi
if [ -z "${__EGL_VENDOR_LIBRARY_FILENAMES:-}" ] && [ ! -f /usr/share/glvnd/egl_vendor.d/10_nvidia.json ]; then
  NV_EGL="$(host_lib_path libEGL_nvidia.so.0)"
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
manifest, split, image_size = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
try:
    gpu_id = int(sys.argv[4])
except ValueError:
    print(f"EGL_PROBE_BAD_GPU_ID {sys.argv[4]!r}: gpu_device_id must be an integer EGL device index", file=sys.stderr)
    sys.exit(3)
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
  echo "[egl_probe] CUDA_VISIBLE_DEVICES=$1 gpu_device_id=$2" >>"${LOG_DIR}/egl_probe.log"
  is_uint "$2" || { echo "[egl_probe] skip: non-integer gpu_device_id '$2'" >>"${LOG_DIR}/egl_probe.log"; return 1; }
  CUDA_VISIBLE_DEVICES="$1" hab_py "${WORK_ROOT}/egl_probe.py" "${SPLIT_MANIFEST}" "${SPLIT}" "${IMAGE_SIZE}" "$2" \
    >>"${LOG_DIR}/egl_probe.log" 2>&1
}
# Probe on a worker GPU with a NON-ZERO integer index: rendering at gpu_device_id=<that index> under
# CUDA_VISIBLE_DEVICES=<that GPU> succeeds only if EGL enumerates every GPU (index mode); otherwise EGL honours
# CUDA_VISIBLE_DEVICES and exposes one device at 0 (cvd mode). gpu_device_id=0 alone cannot tell the two apart.
PROBE_W=""
for w in $(seq 0 $((EVAL_WORKERS - 1))); do
  if is_uint "${GPU_IDX[$w]:-}" && [ "${GPU_IDX[$w]}" -ne 0 ]; then PROBE_W="${w}"; break; fi
done
if [ "${HABITAT_GPU_MODE}" = "auto" ]; then
  if [ -n "${PROBE_W}" ]; then
    if egl_probe "${GPU_LIST[$PROBE_W]}" "${GPU_IDX[$PROBE_W]}"; then
      HABITAT_GPU_MODE="index"   # EGL enumerates every GPU regardless of CUDA_VISIBLE_DEVICES
    elif egl_probe "${GPU_LIST[$PROBE_W]}" 0; then
      HABITAT_GPU_MODE="cvd"     # EGL honours CUDA_VISIBLE_DEVICES: one device, index 0
    fi
  elif [ "${EVAL_WORKERS}" -eq 1 ] && [ "${GPU_IDX[0]:-}" = "0" ]; then
    if egl_probe "${GPU_LIST[0]}" 0; then HABITAT_GPU_MODE="cvd"; fi   # GPU 0: both modes give device 0
  else
    echo "FATAL: cannot map CUDA_VISIBLE_DEVICES=${GPU_LIST[*]} to integer GPU indices (nvidia-smi index,uuid);" \
      "set HABITAT_GPU_MODE=cvd only if EGL is known to honour CUDA_VISIBLE_DEVICES" >&2
    exit 4
  fi
  if [ "${HABITAT_GPU_MODE}" = "auto" ]; then
    echo "FATAL: Habitat EGL render probe failed (see ${LOG_DIR}/egl_probe.log)" >&2
    tail -n 40 "${LOG_DIR}/egl_probe.log" >&2 || true
    exit 4
  fi
fi
if [ "${HABITAT_GPU_MODE}" = "index" ]; then
  for w in $(seq 0 $((EVAL_WORKERS - 1))); do
    is_uint "${GPU_IDX[$w]:-}" || { echo "FATAL: HABITAT_GPU_MODE=index but GPU_LIST[$w]=${GPU_LIST[$w]} has no integer index" >&2; exit 4; }
  done
fi
echo "[egl] HABITAT_GPU_MODE=${HABITAT_GPU_MODE}"
grep -h EGL_PROBE_OK "${LOG_DIR}/egl_probe.log" 2>/dev/null || true

# 4. Bundle type before the big pull + DA3 staging for Spatial-V2 bundles.
# A Spatial-V2 bundle carries nav_bridge_config.json, model_config.json or bundle_config.json (N0/N1 bundles carry
# nav_policy_config.json and none of these). A directory URI is classified from one top-level listing; a listing
# error is fatal (never read as "not Spatial-V2"). A `.tar.zst` bundle is classified after extraction (step 5).
S2_MARKERS=(nav_bridge_config.json model_config.json bundle_config.json)
has_s2_marker_dir() {  # <local dir>
  local m
  for m in "${S2_MARKERS[@]}"; do [ -f "$1/${m}" ] && return 0; done
  return 1
}
IS_S2=0
DA3_STAGED=0
if [ -n "${LOCAL_BUNDLE_DIR}" ]; then
  has_s2_marker_dir "${LOCAL_BUNDLE_DIR}" && IS_S2=1
elif [[ "${GCS_BUNDLE_URI}" != *.tar.zst ]]; then
  BUNDLE_LS="${LOG_DIR}/bundle_ls.txt"
  if ! gcloud storage ls "${GCS_BUNDLE_URI%/}/" >"${BUNDLE_LS}" 2>"${LOG_DIR}/bundle_ls.err"; then
    cat "${LOG_DIR}/bundle_ls.err" >&2 || true
    echo "FATAL: cannot list bundle ${GCS_BUNDLE_URI%/}/ (gcloud error above); refusing to guess its type" >&2
    exit 4
  fi
  [ -s "${BUNDLE_LS}" ] || { echo "FATAL: bundle ${GCS_BUNDLE_URI%/}/ is empty" >&2; exit 4; }
  for _m in "${S2_MARKERS[@]}"; do
    if awk -v m="${_m}" '{n = $NF; sub(/\/$/, "", n); k = split(n, a, "/"); if (a[k] == m) f = 1} END {exit !f}' "${BUNDLE_LS}"; then
      IS_S2=1
    fi
  done
fi
echo "[bundle] IS_SPATIAL_V2=${IS_S2} (pre-pull)"

ENV_BIN="${ENV_BIN:-/project/community/jjyeung/45e92888780e/envs/e_sv/bin}"
PYTHON_BIN="${PYTHON_BIN:-${ENV_BIN}/python}"
[ -x "${PYTHON_BIN}" ] || { echo "FATAL: policy worker python ${PYTHON_BIN} not executable" >&2; exit 4; }
WORKER_PP="${CODE_DIR}:${REPO_ROOT}"
stage_da3() {  # Spatial-V2 only: DA3 source + its pure-Python deps onto WORKER_PP
  [ "${DA3_STAGED}" = "1" ] && return 0
  local found
  GCS_DATA_BASE="${GCS_DATA_BASE:-${BUCKET}/spatial_v2/stage2_data_v1}"
  GCS_DA3_SRC_TAR="${GCS_DA3_SRC_TAR:-${GCS_DATA_BASE}/da3_src.tar.zst}"
  GCS_DA3_DEPS_TAR="${GCS_DA3_DEPS_TAR:-${GCS_DATA_BASE}/da3_deps.tar.zst}"
  echo "[$(date -u +%FT%TZ)] [da3] staging DA3 src + deps for the Spatial-V2 bundle"
  if [ -z "${DA3_SRC_DIR:-}" ]; then
    gcloud storage cp "${GCS_DA3_SRC_TAR}" "${STAGE_ROOT}/da3_src.tar.zst" || { echo "FATAL: download failed ${GCS_DA3_SRC_TAR}" >&2; exit 4; }
    extract_zst_tar "${STAGE_ROOT}/da3_src.tar.zst" "${STAGE_ROOT}/da3_src"
    found=$(find "${STAGE_ROOT}/da3_src" -maxdepth 4 -type d -name 'depth_anything_3' | head -n 1 || true)
    [ -n "${found}" ] || { echo "FATAL: depth_anything_3 not inside ${GCS_DA3_SRC_TAR}" >&2; exit 4; }
    DA3_SRC_DIR="$(dirname "${found}")"
  fi
  if [ -z "${DA3_DEPS_DIR:-}" ]; then
    gcloud storage cp "${GCS_DA3_DEPS_TAR}" "${STAGE_ROOT}/da3_deps.tar.zst" || { echo "FATAL: download failed ${GCS_DA3_DEPS_TAR}" >&2; exit 4; }
    extract_zst_tar "${STAGE_ROOT}/da3_deps.tar.zst" "${STAGE_ROOT}/da3_deps"
    found=$(find "${STAGE_ROOT}/da3_deps" -maxdepth 3 -type d -name 'addict' | head -n 1 || true)
    [ -n "${found}" ] || { echo "FATAL: addict not inside ${GCS_DA3_DEPS_TAR}" >&2; exit 4; }
    DA3_DEPS_DIR="$(dirname "${found}")"
  fi
  WORKER_PP="${WORKER_PP}:${DA3_SRC_DIR}:${DA3_DEPS_DIR}"
  DA3_STAGED=1
}
worker_preflight() {  # policy worker imports in e_sv (+ DA3 for Spatial-V2)
  local imports="import torch, transformers, safetensors, numpy, nav_policy, nav_policy_worker"
  [ "${IS_S2}" = "1" ] && imports="${imports}, spatial_v2_nav_bridge, addict, depth_anything_3.cfg"
  LD_LIBRARY_PATH="${ORIG_LD_LIBRARY_PATH}" PYTHONPATH="${WORKER_PP}" PYTHONNOUSERSITE=1 "${PYTHON_BIN}" -B -c \
    "${imports}; print('PREFLIGHT_OK policy worker torch', torch.__version__, 'transformers', transformers.__version__, 'cuda', torch.cuda.is_available(), 'spatial_v2', ${IS_S2})" \
    || { echo "FATAL: policy worker import preflight failed under ${PYTHON_BIN} (IS_SPATIAL_V2=${IS_S2})" >&2; exit 4; }
}
if [ "${IS_S2}" = "1" ]; then stage_da3; fi  # `if`, not `&&`: keeps set -e live inside stage_da3

# 4b. Preflight C: policy worker imports (e_sv) before the bundle pull
worker_preflight

# 5. Stage the model bundle (byte-verified against GCS)
tree_bytes() {  # exact total file bytes (Python int: no 32-bit awk %d clamp, no 53-bit float rounding)
  LD_LIBRARY_PATH="${HAB_LD}" "${HAB_PY}" -I -B -c '
import os, sys
total = 0
for root, _dirs, files in os.walk(sys.argv[1]):
    for f in files:
        p = os.path.join(root, f)
        if not os.path.islink(p):
            total += os.path.getsize(p)
print(total)
' "$1"
}
BUNDLE_DIR="${STAGE_ROOT}/bundle"
if [ -n "${LOCAL_BUNDLE_DIR}" ]; then
  BUNDLE_DIR="${LOCAL_BUNDLE_DIR}"
elif [[ "${GCS_BUNDLE_URI}" == *.tar.zst ]]; then
  fetch_verified "${GCS_BUNDLE_URI}" "${STAGE_ROOT}/dl"
  extract_zst_tar "${STAGE_ROOT}/dl/$(basename "${GCS_BUNDLE_URI}")" "${BUNDLE_DIR}"
  # Unwrap an archive holding one top-level directory (e.g. `final_bundle/`) that carries no bundle files itself.
  shopt -s nullglob dotglob
  _top=("${BUNDLE_DIR}"/*)
  shopt -u nullglob dotglob
  if [ "${#_top[@]}" -eq 1 ] && [ -d "${_top[0]}" ] && [ ! -L "${_top[0]}" ] \
     && ! has_s2_marker_dir "${BUNDLE_DIR}" && [ ! -f "${BUNDLE_DIR}/nav_policy_config.json" ]; then
    BUNDLE_DIR="${_top[0]}"
    echo "[stage] unwrapped single top-level archive dir -> ${BUNDLE_DIR}"
  fi
else
  echo "[$(date -u +%FT%TZ)] Staging bundle ${GCS_BUNDLE_URI} -> ${BUNDLE_DIR}"
  mkdir -p "${BUNDLE_DIR}"
  REMOTE_BYTES=$(gcloud storage du -s "${GCS_BUNDLE_URI%/}" | awk 'NR==1 {print $1}')
  is_uint "${REMOTE_BYTES}" || { echo "FATAL: gcloud storage du returned no byte count for ${GCS_BUNDLE_URI}" >&2; exit 4; }
  gcloud storage cp -r "${GCS_BUNDLE_URI%/}/*" "${BUNDLE_DIR}/"
  LOCAL_BYTES="$(tree_bytes "${BUNDLE_DIR}")"
  is_uint "${LOCAL_BYTES}" && [ "${REMOTE_BYTES}" = "${LOCAL_BYTES}" ] \
    || { echo "FATAL: bundle byte mismatch remote=${REMOTE_BYTES} local=${LOCAL_BYTES}" >&2; exit 4; }
  echo "[stage] bundle bytes OK ${LOCAL_BYTES}"
fi
# The staged files decide the bundle type; stage DA3 + re-run the worker preflight if step 4 could not know.
PRE_IS_S2="${IS_S2}"
if has_s2_marker_dir "${BUNDLE_DIR}"; then IS_S2=1; else IS_S2=0; fi
if [ "${PRE_IS_S2}" = "1" ] && [ "${IS_S2}" = "0" ]; then
  echo "FATAL: pre-pull listing marked ${GCS_BUNDLE_URI:-${LOCAL_BUNDLE_DIR}} Spatial-V2 but the staged bundle carries none of ${S2_MARKERS[*]}" >&2
  exit 3
fi
echo "[bundle] IS_SPATIAL_V2=${IS_S2} (staged ${BUNDLE_DIR})"
if [ "${IS_S2}" = "1" ] && [ "${DA3_STAGED}" != "1" ]; then
  stage_da3
  worker_preflight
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
  if [ "${HABITAT_GPU_MODE}" = "index" ]; then HAB_GPU_ID="${GPU_IDX[$w]}"; else HAB_GPU_ID=0; fi
  READY="${OUT_DIR}/w${w}.ready"
  echo "[$(date -u +%FT%TZ)] [launch] w${w} CUDA_VISIBLE_DEVICES=${GPU} habitat_gpu_device_id=${HAB_GPU_ID}"
  # `exec` inside the subshell: $! is the eval_nav_closed_loop.py PID itself, so stop_eval_workers' SIGTERM reaches
  # Python (SystemExit 143 -> closes Habitat and reaps nav_policy_worker.py) instead of an intermediate bash.
  ( exec env CUDA_VISIBLE_DEVICES="${GPU}" LD_LIBRARY_PATH="${HAB_LD}" NAVRUN_ROOT="${NAVRUN_ROOT}" \
      PYTHONPATH="${NAVRUN_ROOT}:${CODE_DIR}" "${HAB_PY}" -B "${CODE_DIR}/eval_nav_closed_loop.py" \
      "${BUNDLE_FLAG[@]}" "${EXTRA_FLAGS[@]}" \
      --split-key "${SPLIT}" --split-manifest "${SPLIT_MANIFEST}" --out-dir "${OUT_DIR}" \
      --max-episodes "${MAX_EPISODES}" --max-steps "${MAX_STEPS}" --image-size "${IMAGE_SIZE}" \
      --hfov-deg "${HFOV_DEG}" --temperature "${TEMPERATURE}" \
      --worker-python "${PYTHON_BIN}" --worker-pythonpath "${WORKER_PP}" --navrun-root "${NAVRUN_ROOT}" \
      --shm-dir "${SHM_DIR}" --ready-marker-file "${READY}" \
      --worker-idx "${w}" --num-workers "${EVAL_WORKERS}" --habitat-gpu-device-id "${HAB_GPU_ID}" \
      >"${LOG_DIR}/w${w}.out" 2>"${LOG_DIR}/w${w}.err" ) &
  EVAL_PIDS[$w]=$!
  echo "[$(date -u +%FT%TZ)] [launch] w${w} eval pid=${EVAL_PIDS[$w]}"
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
