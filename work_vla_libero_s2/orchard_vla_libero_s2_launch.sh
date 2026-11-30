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
# On Orchard with no GCS_LIBERO_TAR, training reads the read-only full LeRobot set
# ${ORCHARD_LIBERO_ROOT}/data/lerobot/libero_spatial_no_noops_1.0.0_lerobot with the exact episode list
# ${ORCHARD_LIBERO_ROOT}/kit/subsets/${SUBSET}.json (the dataset reader selects episodes by `episode_index`).
# SKIP_GCS_UPLOAD=1 skips the (otherwise fail-closed) GCS upload of the trained bundle for local tests.
#
# Eval-only mode (no Stage-3 bundle, no dataset staging, no training): EVAL_ONLY_BUNDLE_GCS=<gs://.../vla_consolidated_bundle>
#   downloads that exported Stage-4 bundle into ${EXPORT_BUNDLE_DIR}, verifies its config + weights, forces RUN_EVAL=1
#   and runs Section 8 + the eval upload. EVAL_MAX_TASKS / EVAL_MAX_EPISODES_PER_TASK cap each cell for smoke runs
#   (unset = the full 500-episode LIBERO-Spatial + 376-episode +Cam cells). EVAL_WORKERS=N (default 1) runs N client+worker
#   pairs per cell on GPUs 0..N-1 (`--workers N --worker w --no-merge`), fails closed if any exits non-zero, then one
#   `--merge-only` pass writes summary.json + eval_summary.json; full 876-episode runs use EVAL_WORKERS=4.
#   Cold loads run one at a time by default (EVAL_WORKER_STAGGER_MODE=ready): worker w+1 starts only after worker w
#   writes its --ready-marker-file (policy loaded + warmed up), or after EVAL_WORKER_READY_TIMEOUT_S (default 600 s,
#   then a warning). EVAL_WORKER_STAGGER_S>0 selects a fixed sleep instead; EVAL_WORKER_STAGGER_MODE=none starts all
#   workers at once. Any worker exiting non-zero during the stagger stops the launch and terminates its siblings.
#   3-minute MuJoCo smoke on both installations:
#   EVAL_ONLY_BUNDLE_GCS=gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r5/vla_consolidated_bundle \
#     EVAL_CELLS=libero_spatial:1,plus_camera:libero_spatial EVAL_MAX_TASKS=1 EVAL_MAX_EPISODES_PER_TASK=1 \
#     SBATCH_EXTRA="-J a15_vla2_evsm --gpus-per-node=1 --time=01:00:00" spatial_v2/orchard_submit_gcs.sh vla_libero_s2
#
# Closed-loop eval runs in two pinned envs (Orchard has no single env with both stacks): the MuJoCo client runs under
# EVAL_PYTHON_BIN (e_lb: mujoco 3.2.3, robosuite 1.4.0, torch 2.6 CPU, no transformers) and spawns
# libero_policy_worker.py under PYTHON_BIN (e_sv: torch 2.6 cu124, transformers 5.3, DA3) via --policy-python.
# When EVAL_PYTHON_BIN and PYTHON_BIN name the same venv interpreter (same canonical bin dir + basename) the policy
# runs in-process.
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
EVAL_ONLY_BUNDLE_GCS="${EVAL_ONLY_BUNDLE_GCS:-}"
EVAL_MAX_TASKS="${EVAL_MAX_TASKS:-}"
EVAL_MAX_EPISODES_PER_TASK="${EVAL_MAX_EPISODES_PER_TASK:-}"
EVAL_WORKERS="${EVAL_WORKERS:-1}"   # parallel eval client+worker pairs per cell, one GPU each (validated below)
EVAL_WORKER_STAGGER_S="${EVAL_WORKER_STAGGER_S:-0}"   # fixed sleep between worker launches (selects mode sleep)
if [ "${EVAL_WORKER_STAGGER_S}" != "0" ]; then _stagger_default=sleep; else _stagger_default=ready; fi
EVAL_WORKER_STAGGER_MODE="${EVAL_WORKER_STAGGER_MODE:-${_stagger_default}}"   # ready | sleep | none
EVAL_WORKER_READY_TIMEOUT_S="${EVAL_WORKER_READY_TIMEOUT_S:-600}"
if [ -n "${EVAL_ONLY_BUNDLE_GCS}" ]; then
  EVAL_ONLY=1
  RUN_EVAL=1
  EVAL_ONLY_BUNDLE_GCS="${EVAL_ONLY_BUNDLE_GCS%/}"
else
  EVAL_ONLY=0
fi
FAST_DELTANET_BACKEND="${FAST_DELTANET_BACKEND:-triton_fwdsub}"
ACTION_EXIT_LAYER="${ACTION_EXIT_LAYER:-24}"

# Pinned Orchard envs: e_sv trains (starVLA env), e_lb runs LIBERO MuJoCo closed-loop.
ORCHARD_PROJECT="${ORCHARD_PROJECT:-/project/community/jjyeung/45e92888780e}"
E_SV="${E_SV:-${ORCHARD_PROJECT}/envs/e_sv}"
PYTHON_BIN="${PYTHON_BIN:-${E_SV}/bin/python}"
E_LB="${E_LB:-${ORCHARD_PROJECT}/envs/e_lb}"
# Closed-loop rollouts default to e_lb (Orchard's MuJoCo LIBERO env); fall back to the training interpreter.
if [ -z "${EVAL_PYTHON_BIN:-}" ]; then
  if [ -x "${E_LB}/bin/python" ]; then EVAL_PYTHON_BIN="${E_LB}/bin/python"; else EVAL_PYTHON_BIN="${PYTHON_BIN}"; fi
fi
export E_SV E_LB
ORCHARD_LIBERO_ROOT="${ORCHARD_LIBERO_ROOT:-${ORCHARD_PROJECT}}"
GCS_DATA_BASE="${GCS_DATA_BASE:-gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1}"
GCS_DA3_SRC_TAR="${GCS_DA3_SRC_TAR:-${GCS_DATA_BASE}/da3_src.tar.zst}"
GCS_DA3_DEPS_TAR="${GCS_DA3_DEPS_TAR:-${GCS_DATA_BASE}/da3_deps.tar.zst}"

JOB_TAG="${SLURM_JOB_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
if [ "${EVAL_ONLY}" = "1" ]; then
  _eo_parent="${EVAL_ONLY_BUNDLE_GCS%/*}"
  RUN_ID="${RUN_ID:-evalonly_${_eo_parent##*/}_${JOB_TAG}}"
else
  RUN_ID="${RUN_ID:-s4_vla2_${SUBSET}_s${SEED}_${JOB_TAG}}"
fi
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
export PYTHONDONTWRITEBYTECODE=1  # never write __pycache__ next to code (may sit on full /project)
# Live log mirror: every 60 s plus one final flush on EXIT/TERM/INT (default-on when GCS_LIVE_LOG_URI is set).
ORCH_LOG_OUT="${ORCH_LOG_OUT:-/tmp/a15_cot_apvla2_${SLURM_JOB_ID:-local}.out}"
ORCH_LOG_ERR="${ORCH_LOG_ERR:-/tmp/a15_cot_apvla2_${SLURM_JOB_ID:-local}.err}"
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
mkdir -p "${TMPDIR}" "${XDG_CACHE_HOME}" "${HUGGINGFACE_HUB_CACHE}" "${TORCH_HOME}" "${TRITON_CACHE_DIR}" "${PIP_CACHE_DIR}"

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Starting Spatial-V2 Stage-4 LIBERO VLA on $(hostname -s) (Job=${JOB_TAG}, Subset=${SUBSET}, Steps=${STEPS})"
df -h /tmp

# 2. Enforce free node-local /tmp before staging: 250 GiB for training (sealed bundle + demos + export), 80 GiB for
#    eval-only (one 43 GB exported bundle + rollouts).
if [ "${EVAL_ONLY}" = "1" ]; then MIN_TMP_GIB="${MIN_TMP_GIB:-80}"; else MIN_TMP_GIB="${MIN_TMP_GIB:-250}"; fi
FREE_TMP_GIB=$(df -BG /tmp | awk 'NR==2 {gsub("G","",$4); print $4}')
if [ "${FREE_TMP_GIB:-0}" -lt "${MIN_TMP_GIB}" ] && [ "${SKIP_TMP_SPACE_CHECK:-0}" != "1" ]; then
  echo "FATAL: /tmp has only ${FREE_TMP_GIB} GiB free (< ${MIN_TMP_GIB} GiB required)" >&2
  exit 1
fi

fatal() { echo "FATAL: $*" >&2; exit 1; }
[[ "${EVAL_WORKERS}" =~ ^[1-9][0-9]*$ ]] || fatal "EVAL_WORKERS=${EVAL_WORKERS} must be a positive integer >= 1"
case "${EVAL_WORKER_STAGGER_MODE}" in ready|sleep|none) ;; *)
  fatal "EVAL_WORKER_STAGGER_MODE=${EVAL_WORKER_STAGGER_MODE} must be ready, sleep or none" ;; esac
[[ "${EVAL_WORKER_STAGGER_S}" =~ ^[0-9]+$ ]] || fatal "EVAL_WORKER_STAGGER_S=${EVAL_WORKER_STAGGER_S} must be a whole number of seconds"
[[ "${EVAL_WORKER_READY_TIMEOUT_S}" =~ ^[1-9][0-9]*$ ]] \
  || fatal "EVAL_WORKER_READY_TIMEOUT_S=${EVAL_WORKER_READY_TIMEOUT_S} must be a positive whole number of seconds"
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

# 2b. Code root (spatial_v2/ arrives beside work_vla_libero_s2/ via the submit helper's stage-3 code tar),
#     DA3 source + deps on PYTHONPATH, and a fast import preflight before any 43 GB bundle download.
[ -x "${PYTHON_BIN}" ] || fatal "Pinned Python not executable: ${PYTHON_BIN} (set E_SV or PYTHON_BIN)"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CODE_ROOT="${CODE_ROOT:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
[ -f "${CODE_ROOT}/spatial_v2/stage2_model.py" ] || fatal "${CODE_ROOT}/spatial_v2/ missing (submit with GCS_EXTRA_CODE_TAR = stage-3 code tar)"
if [ "${SYNTHETIC_SMOKE:-0}" != "1" ] || [ -n "${GCS_SEALED_BUNDLE:-}" ]; then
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
fi
export PYTHONPATH="${CODE_ROOT}:${SCRIPT_DIR}${DA3_SRC_DIR:+:${DA3_SRC_DIR}}${DA3_DEPS_DIR:+:${DA3_DEPS_DIR}}:${PYTHONPATH:-}"
if [ "${SKIP_IMPORT_PREFLIGHT:-0}" != "1" ]; then
  PREFLIGHT_MODS="av, torch, transformers, spatial_v2.stage2_model, work_vla_libero_s2.geo_to_base"
  if [ -n "${DA3_SRC_DIR:-}" ]; then PREFLIGHT_MODS="addict, depth_anything_3, ${PREFLIGHT_MODS}"; fi
  "${PYTHON_BIN}" -B -c "
import importlib
mods = [m.strip() for m in '${PREFLIGHT_MODS}'.split(',')]
for m in mods:
    importlib.import_module(m)
import torch, transformers
print(f'[preflight] OK {mods} torch={torch.__version__} transformers={transformers.__version__}')
" || fatal "Import preflight failed (PYTHONPATH=${PYTHONPATH})"
fi

# 2c. Split-env eval client (e_lb): renderer default, client PYTHONPATH and a ~5 s import preflight. Eval-only runs
#     the preflight here, before the 43 GB bundle download; training runs call it again (no-op once done) in section 8.
orch_gl_default() {  # kit vl_env.sh sim_env: MUJOCO_GL from st/gl (whitespace stripped), else egl
  local g
  g="$(tr -d '[:space:]' < "${ORCHARD_PROJECT}/st/gl" 2>/dev/null || true)"
  echo "${g:-egl}"
}
EVAL_HOME="${WORK_ROOT}/fake_home"  # robosuite/LIBERO/NVIDIA GL never touch the real ~/ (.libero, .cache, .nv)
# kit/shims/sitecustomize.py redirects robosuite's FileHandler('/tmp/robosuite.log') to ${VLA_LOG_DIR}/robosuite.log
# and falls back to a /scratch path that Orchard nodes lack; pin it to node-local WORK_ROOT before any eval import.
export VLA_LOG_DIR="${VLA_LOG_DIR:-${WORK_ROOT}/logs}"
mkdir -p "${VLA_LOG_DIR}"
EVAL_CLIENT_PYTHONPATH="${PYTHONPATH}"
# Interpreter identity = canonical parent dir + basename. Never follow the final python symlink: PEP-405 venvs
# (e_lb/bin/python, e_sv/bin/python) symlink to the same base python3.10, yet each loads its own site-packages.
py_env_identity() {
  local p="$1" d
  case "${p}" in */*) ;; *) p="$(command -v "${p}" 2>/dev/null || echo "${p}")" ;; esac
  d="$(cd "$(dirname "${p}")" 2>/dev/null && pwd -P)" || d="$(dirname "${p}")"
  printf '%s/%s\n' "${d}" "$(basename "${p}")"
}
SPLIT_EVAL_ENV=0
if [ "$(py_env_identity "${EVAL_PYTHON_BIN}")" != "$(py_env_identity "${PYTHON_BIN}")" ]; then
  SPLIT_EVAL_ENV=1
  KIT_SHIMS="${ORCHARD_LIBERO_ROOT}/kit/shims"
  EVAL_CLIENT_PYTHONPATH="${CODE_ROOT}:${SCRIPT_DIR}"
  if [ -d "${KIT_SHIMS}" ] && [ "${EVAL_KIT_SHIMS:-1}" = "1" ]; then EVAL_CLIENT_PYTHONPATH="${KIT_SHIMS}:${EVAL_CLIENT_PYTHONPATH}"; fi
fi
echo "[$(date -u +%FT%TZ)] SPLIT_EVAL_ENV=${SPLIT_EVAL_ENV} (client $(py_env_identity "${EVAL_PYTHON_BIN}"), policy $(py_env_identity "${PYTHON_BIN}"))"
EVAL_CLIENT_PREFLIGHT_DONE=0
eval_client_preflight() {
  [ "${SPLIT_EVAL_ENV}" = "1" ] || return 0
  [ "${EVAL_CLIENT_PREFLIGHT_DONE}" = "1" ] && return 0
  [ -x "${EVAL_PYTHON_BIN}" ] || fatal "EVAL_PYTHON_BIN not executable: ${EVAL_PYTHON_BIN}"
  mkdir -p "${EVAL_HOME}" "${CACHE_ROOT}/mesa" "${CACHE_ROOT}/nv_glcache"
  (
    export MUJOCO_GL="${MUJOCO_GL:-$(orch_gl_default)}"
    export PYOPENGL_PLATFORM="${PYOPENGL_PLATFORM:-${MUJOCO_GL}}"
    if [ -d "${ORCHARD_PROJECT}/osmesa/lib" ]; then export LD_LIBRARY_PATH="${ORCHARD_PROJECT}/osmesa/lib:${LD_LIBRARY_PATH:-}"; fi
    export MESA_SHADER_CACHE_DIR="${CACHE_ROOT}/mesa" __GL_SHADER_DISK_CACHE_PATH="${CACHE_ROOT}/nv_glcache" PYTHONNOUSERSITE=1
    HOME="${EVAL_HOME}" PYTHONPATH="${EVAL_CLIENT_PYTHONPATH}" "${EVAL_PYTHON_BIN}" -B -c "
import importlib, sys
for m in ('numpy', 'torch', 'mujoco', 'robosuite', 'bddl', 'libero_contact_dataset', 'eval_spatial_v2_libero'):
    importlib.import_module(m)
import mujoco, robosuite, torch
print(f'[preflight] eval client OK python={sys.version.split()[0]} torch={torch.__version__} mujoco={mujoco.__version__} robosuite={robosuite.__version__}')
"
  ) || fatal "Eval client import preflight failed under ${EVAL_PYTHON_BIN}"
  EVAL_CLIENT_PREFLIGHT_DONE=1
}
if [ "${EVAL_ONLY}" = "1" ]; then eval_client_preflight; fi

# 3. Stage sealed Spatial-V2 single-checkpoint bundle from GCS into /tmp (eval-only: the exported Stage-4 bundle)
verify_eval_bundle() {
  local d="$1" f
  { [ -s "${d}/model_config.json" ] && [ -s "${d}/dtype_manifest.json" ] && [ -s "${d}/model_consolidated.safetensors" ]; } \
    || { [ -s "${d}/bundle_config.json" ] && [ -s "${d}/model.safetensors" ]; } \
    || fatal "Eval bundle ${d} lacks (model_config.json + dtype_manifest.json + model_consolidated.safetensors) or (bundle_config.json + model.safetensors)"
  for f in geo_to_base_config.json geo_to_base_aligner.safetensors action_norm.json; do
    [ -s "${d}/${f}" ] || fatal "Eval bundle ${d} lacks ${f}"
  done
  [ -d "${d}/tokenizer" ] || [ -n "${TOKENIZER_PATH:-}" ] || fatal "Eval bundle ${d} lacks tokenizer/ (set TOKENIZER_PATH)"
}
SEALED_BUNDLE_DIR="${SEALED_BUNDLE_DIR:-${STAGE_ROOT}/sealed_bundle}"
if [ "${EVAL_ONLY}" = "1" ]; then
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] EVAL-ONLY: pulling ${EVAL_ONLY_BUNDLE_GCS} -> ${EXPORT_BUNDLE_DIR} (no Stage-3 bundle, no data, no training)"
  mkdir -p "${EXPORT_BUNDLE_DIR}"
  gcloud storage cp -r "${EVAL_ONLY_BUNDLE_GCS}/*" "${EXPORT_BUNDLE_DIR}/" || fatal "Eval-only bundle download failed"
  verify_eval_bundle "${EXPORT_BUNDLE_DIR}"
  EO_REMOTE_BYTES=$(gcloud storage du -s "${EVAL_ONLY_BUNDLE_GCS}/" | awk '{print $1}')
  EO_LOCAL_BYTES=$(find "${EXPORT_BUNDLE_DIR}" -type f -printf '%s\n' | awk '{s += $1} END {printf "%.0f\n", s}')  # object bytes only, like GCS du
  [ "${EO_REMOTE_BYTES:-x}" = "${EO_LOCAL_BYTES:-y}" ] \
    || fatal "Eval-only bundle size mismatch: remote ${EO_REMOTE_BYTES} B vs local ${EO_LOCAL_BYTES} B"
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] EVAL-ONLY bundle verified (${EO_LOCAL_BYTES} B):"
  ls -la "${EXPORT_BUNDLE_DIR}"
elif [ ! -d "${SEALED_BUNDLE_DIR}" ] && [ -n "${GCS_SEALED_BUNDLE:-}" ]; then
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
if [ "${EVAL_ONLY}" = "1" ]; then
  : # eval-only: no demos, subset JSON or decode preflight
elif [ ! -d "${LIBERO_DATA_DIR}" ] && [ -n "${GCS_LIBERO_TAR:-}" ]; then
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Pulling LIBERO-Spatial demos from ${GCS_LIBERO_TAR} -> ${LIBERO_DATA_DIR}"
  mkdir -p "${LIBERO_DATA_DIR}"
  gcloud storage cp "${GCS_LIBERO_TAR}" "${STAGE_ROOT}/libero_data.tar"
  tar xf "${STAGE_ROOT}/libero_data.tar" -C "${LIBERO_DATA_DIR}" --strip-components=1 || tar xf "${STAGE_ROOT}/libero_data.tar" -C "${LIBERO_DATA_DIR}"
fi
# Orchard read-only LIBERO: the full LeRobot set plus the exact kit subset JSON (no copy, no rebuild).
ORCHARD_LEROBOT_DIR="${ORCHARD_LIBERO_ROOT}/data/lerobot/libero_spatial_no_noops_1.0.0_lerobot"
if [ "${EVAL_ONLY}" != "1" ] && [ "${SYNTHETIC_SMOKE:-0}" != "1" ] && [ ! -d "${LIBERO_DATA_DIR}" ] && [ -z "${GCS_LIBERO_TAR:-}" ] \
    && [ -d "${ORCHARD_LEROBOT_DIR}/data" ]; then
  LIBERO_DATA_DIR="${ORCHARD_LEROBOT_DIR}"
  SUBSET_JSON="${SUBSET_JSON:-${ORCHARD_LIBERO_ROOT}/kit/subsets/${SUBSET}.json}"
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Using Orchard read-only LIBERO ${LIBERO_DATA_DIR} with subset ${SUBSET_JSON}"
fi
# GCS_LIBERO_TAR mode with no SUBSET_JSON: resolve the subset JSON from the staged tar, then the Orchard kit, so the
# subset + AV1 decode preflights run and the trainer never falls back to a Trinity-only default subsets dir.
if [ "${EVAL_ONLY}" != "1" ] && [ "${SYNTHETIC_SMOKE:-0}" != "1" ] && [ -n "${GCS_LIBERO_TAR:-}" ] && [ -z "${SUBSET_JSON:-}" ]; then
  if [[ "${SUBSET}" == *.json ]] && [ -f "${SUBSET}" ]; then
    SUBSET_JSON="${SUBSET}"
  else
    for _sj in "${LIBERO_DATA_DIR}/subsets/${SUBSET}.json" "${ORCHARD_LIBERO_ROOT}/kit/subsets/${SUBSET}.json"; do
      if [ -f "${_sj}" ]; then SUBSET_JSON="${_sj}"; break; fi
    done
  fi
  [ -n "${SUBSET_JSON:-}" ] || fatal "GCS_LIBERO_TAR set but no subset JSON for SUBSET=${SUBSET} (checked ${LIBERO_DATA_DIR}/subsets/${SUBSET}.json and ${ORCHARD_LIBERO_ROOT}/kit/subsets/${SUBSET}.json); set SUBSET_JSON"
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] GCS_LIBERO_TAR mode: subset ${SUBSET_JSON}"
fi
if [ -z "${LIBERO_MASTER_ROOT:-}" ] && [ -d "${ORCHARD_LIBERO_ROOT}/src/LIBERO-master" ]; then
  LIBERO_MASTER_ROOT="${ORCHARD_LIBERO_ROOT}/src/LIBERO-master"
fi
if [ -z "${LIBERO_PLUS_ROOT:-}" ] && [ -d "${ORCHARD_LIBERO_ROOT}/src/LIBERO-plus-main" ]; then
  LIBERO_PLUS_ROOT="${ORCHARD_LIBERO_ROOT}/src/LIBERO-plus-main"
fi
# Fail closed before training: every subset episode must exist in the LeRobot tree.
if [ "${EVAL_ONLY}" != "1" ] && [ "${SYNTHETIC_SMOKE:-0}" != "1" ] && [ -n "${SUBSET_JSON:-}" ] && [ -d "${LIBERO_DATA_DIR}/data" ]; then
  "${PYTHON_BIN}" -B -c "
import json, sys
from pathlib import Path
sj, root = Path(sys.argv[1]), Path(sys.argv[2])
eps = json.loads(sj.read_text()).get('episodes')
assert isinstance(eps, list) and eps, f'{sj}: no episodes list'
have = {int(p.stem.split('_')[-1]) for p in root.glob('data/chunk-*/episode_*.parquet')}
miss = sorted({int(e) for e in eps} - have)
assert not miss, f'{len(miss)} subset episodes missing under {root}: {miss[:8]}'
print(f'[preflight] subset {sj.name}: {len(eps)} episodes present in {root}')
" "${SUBSET_JSON}" "${LIBERO_DATA_DIR}" || fatal "LIBERO subset preflight failed"
fi
# Fast video-decode preflight (AV1 LeRobot videos) on the first subset episode, before any 43 GB pull.
if [ "${EVAL_ONLY}" != "1" ] && [ "${SYNTHETIC_SMOKE:-0}" != "1" ] && [ "${SKIP_IMPORT_PREFLIGHT:-0}" != "1" ] && [ -n "${SUBSET_JSON:-}" ] && [ -d "${LIBERO_DATA_DIR}/videos" ]; then
  "${PYTHON_BIN}" -B -c "
import json, sys
from pathlib import Path
from work_vla_libero_s2.libero_contact_dataset import _read_mp4_frames
sj, root = Path(sys.argv[1]), Path(sys.argv[2])
ep = int(json.loads(sj.read_text())['episodes'][0])
vids = sorted(root.glob(f'videos/chunk-*/observation.images.image/episode_{ep:06d}.mp4'))
assert vids, f'no video for episode {ep} under {root}/videos'
fr = _read_mp4_frames(vids[0])
print(f'[preflight] video decode OK {vids[0].name}: {fr.shape}')
" "${SUBSET_JSON}" "${LIBERO_DATA_DIR}" || fatal "LIBERO video decode preflight failed"
fi

# 4b. LIBERO config on node-local /tmp, one per installation (`libero` reads LIBERO_CONFIG_PATH/config.yaml and
#     otherwise prompts + writes ~/.libero on full /home, or reuses one static suite path for both cells).
#     Copy Orchard's read-only cfg/{libero,plus}/config.yaml; generate one pointing at the cell root if absent.
prepare_libero_cfg() {
  local kind="$1" cell_root="$2" src="$3" dest="${WORK_ROOT}/libero_cfg_$1"
  mkdir -p "${dest}"
  if [ -r "${src}" ]; then
    cp "${src}" "${dest}/config.yaml"
  elif [ -n "${cell_root}" ] && [ -d "${cell_root}/libero/libero" ]; then
    local br="${cell_root}/libero/libero"
    printf 'benchmark_root: %s\nbddl_files: %s\ninit_states: %s\ndatasets: %s\nassets: %s\n' \
      "${br}" "${br}/bddl_files" "${br}/init_files" "${cell_root}/libero/datasets" "${br}/assets" >"${dest}/config.yaml"
  else
    : >"${dest}/config.yaml"
    echo "[$(date -u +%FT%TZ)] WARN: no LIBERO ${kind} config source (${src}) or cell root; ${dest}/config.yaml is empty" >&2
    return 0
  fi
  grep -q '^bddl_files:' "${dest}/config.yaml" && grep -q '^init_states:' "${dest}/config.yaml" \
    || fatal "LIBERO ${kind} config ${dest}/config.yaml lacks bddl_files/init_states"
  echo "[$(date -u +%FT%TZ)] LIBERO ${kind} config -> ${dest}/config.yaml (from ${src})"
  sed 's/^/    /' "${dest}/config.yaml"
}
LIBERO_CFG_MASTER_SRC="${LIBERO_CFG_MASTER_SRC:-${ORCHARD_LIBERO_ROOT}/cfg/libero/config.yaml}"
LIBERO_CFG_PLUS_SRC="${LIBERO_CFG_PLUS_SRC:-${ORCHARD_LIBERO_ROOT}/cfg/plus/config.yaml}"
prepare_libero_cfg master "${LIBERO_MASTER_ROOT:-}" "${LIBERO_CFG_MASTER_SRC}"
prepare_libero_cfg plus "${LIBERO_PLUS_ROOT:-}" "${LIBERO_CFG_PLUS_SRC}"
export LIBERO_CONFIG_PATH="${WORK_ROOT}/libero_cfg_master"  # per-cell override below; never ~/.libero
echo "[$(date -u +%FT%TZ)] EVAL_PYTHON_BIN=${EVAL_PYTHON_BIN} LIBERO_CONFIG_PATH=${LIBERO_CONFIG_PATH}"

if [ "${EVAL_ONLY}" != "1" ]; then  # sections 5-7: training + bundle upload (skipped in eval-only mode)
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

# 7. Sync trained single-checkpoint VLA bundle & training logs to GCS immediately (bundle upload fails closed)
if [ "${SKIP_GCS_UPLOAD:-0}" != "1" ]; then
  command -v gcloud >/dev/null 2>&1 || fatal "gcloud not on PATH (set SKIP_GCS_UPLOAD=1 for local tests)"
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Syncing VLA bundle & training receipts -> ${GCS_OUT_PREFIX}"
  gcloud storage cp "${OUT_DIR}/run_summary.json" "${OUT_DIR}/train_log.jsonl" "${OUT_DIR}/action_norm.json" "${OUT_DIR}/proprio_norm.json" "${GCS_OUT_PREFIX}/" || true
  [ -d "${EXPORT_BUNDLE_DIR}" ] || fatal "Training finished without an exported bundle at ${EXPORT_BUNDLE_DIR}"
  gcloud storage cp -r "${EXPORT_BUNDLE_DIR}" "${GCS_OUT_PREFIX}/vla_consolidated_bundle"
  gcloud storage ls "${GCS_OUT_PREFIX}/vla_consolidated_bundle/" >/dev/null || fatal "Bundle upload verification failed"
fi
fi  # end sections 5-7

# 8. Closed-loop pose-free evaluation on LIBERO-Spatial (500 eps, LIBERO-master) + zero-demo LIBERO-Plus +Cam
#    (376 eps, LIBERO-plus-main), one process per installation. Orchard pins MuJoCo/robosuite/bddl in e_lb (torch 2.6
#    CPU, no transformers/safetensors) and the model stack in e_sv (no MuJoCo), mirroring the kit's sim_env + train_env
#    split: the e_lb client spawns libero_policy_worker.py under PYTHON_BIN (e_sv) through --policy-python.
if [ "${RUN_EVAL}" = "1" ] && [ "${EVAL_ONLY}" = "1" ] && [ ! -d "${EXPORT_BUNDLE_DIR}" ]; then
  fatal "Eval-only mode but ${EXPORT_BUNDLE_DIR} is missing"
fi
if [ "${RUN_EVAL}" = "1" ] && [ -d "${EXPORT_BUNDLE_DIR}" ]; then
  # Renderer + zero /home writes for the simulator (kit vl_env.sh sim_env: MUJOCO_GL from st/gl, else egl).
  ORCH_GL_DEFAULT="$(orch_gl_default)"
  ORCH_GL_DEFAULT="${ORCH_GL_DEFAULT:-egl}"
  export MUJOCO_GL="${MUJOCO_GL:-${ORCH_GL_DEFAULT}}"
  export PYOPENGL_PLATFORM="${PYOPENGL_PLATFORM:-${MUJOCO_GL}}"
  if [ -d "${ORCHARD_PROJECT}/osmesa/lib" ]; then export LD_LIBRARY_PATH="${ORCHARD_PROJECT}/osmesa/lib:${LD_LIBRARY_PATH:-}"; fi
  export MESA_SHADER_CACHE_DIR="${CACHE_ROOT}/mesa"
  export __GL_SHADER_DISK_CACHE_PATH="${CACHE_ROOT}/nv_glcache"
  export PYTHONNOUSERSITE=1
  # kit vl_env.sh:6: LIBERO's suite.get_task_init_states() torch.load()s numpy pickles, which torch 2.6 rejects by
  # default (weights_only=True); the init_states files come from the pinned LIBERO trees.
  export TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1
  mkdir -p "${MESA_SHADER_CACHE_DIR}" "${__GL_SHADER_DISK_CACHE_PATH}" "${EVAL_HOME}"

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
  if [ -n "${EVAL_MAX_TASKS}" ] && [ "${EVAL_MAX_TASKS}" != "0" ]; then COMMON_EVAL_ARGS+=(--max-tasks "${EVAL_MAX_TASKS}"); fi
  if [ -n "${EVAL_MAX_EPISODES_PER_TASK}" ] && [ "${EVAL_MAX_EPISODES_PER_TASK}" != "0" ]; then
    COMMON_EVAL_ARGS+=(--max-episodes-per-task "${EVAL_MAX_EPISODES_PER_TASK}")
  fi
  # Pinned LIBERO-Plus Camera Viewpoints ids (kit/plus_camera_ids.json, 376 libero_spatial ids); fail closed if a
  # plus_camera cell is requested without it.
  PLUS_CAMERA_IDS_JSON="${PLUS_CAMERA_IDS_JSON:-${ORCHARD_LIBERO_ROOT}/kit/plus_camera_ids.json}"
  if [ -f "${PLUS_CAMERA_IDS_JSON}" ]; then
    COMMON_EVAL_ARGS+=(--plus-camera-ids "${PLUS_CAMERA_IDS_JSON}")
  elif [[ ",${EVAL_CELLS// /}" == *",plus_camera:"* ]] && [ "${SYNTHETIC_SMOKE:-0}" != "1" ]; then
    fatal "EVAL_CELLS=${EVAL_CELLS} requests plus_camera but ${PLUS_CAMERA_IDS_JSON} does not exist (set PLUS_CAMERA_IDS_JSON)"
  fi
  # Split envs: the policy worker gets the training PYTHONPATH (spatial_v2, work_vla_libero_s2, DA3 src + deps);
  # the e_lb client gets only kit shims + the cell's LIBERO root + code root (no DA3 deps shadowing e_lb packages).
  POLICY_ARGS=()
  if [ "${SPLIT_EVAL_ENV}" = "1" ]; then
    POLICY_ARGS=(--policy-python "${PYTHON_BIN}" --policy-pythonpath "${PYTHONPATH}")
    echo "[$(date -u +%FT%TZ)] Split-env eval: client ${EVAL_PYTHON_BIN} (PYTHONPATH=<cell root>:${EVAL_CLIENT_PYTHONPATH}), policy worker ${PYTHON_BIN}"
    eval_client_preflight
  fi
  echo "[$(date -u +%FT%TZ)] Eval: cells=${EVAL_CELLS} MUJOCO_GL=${MUJOCO_GL} max_tasks=${EVAL_MAX_TASKS:-all} max_eps_per_task=${EVAL_MAX_EPISODES_PER_TASK:-all} plus_ids=${PLUS_CAMERA_IDS_JSON}"

  # One eval client process: GPU, robosuite log dir and fake HOME are per process; an empty cell root/cfg keeps
  # the inherited PYTHONPATH root / LIBERO_CONFIG_PATH. `env` execs python, so a backgrounded $! is the client pid.
  eval_client_cmd() {  # <cell_root> <cell_cfg> <gpu> <log_dir> <home> <glcache_suffix> <eval args...>
    local root="$1" cfg="$2" gpu="$3" logd="$4" home="$5" sfx="$6"
    shift 6
    mkdir -p "${logd}" "${home}"
    EVAL_CMD=(env CUDA_VISIBLE_DEVICES="${gpu}" VLA_LOG_DIR="${logd}" HOME="${home}")
    if [ -n "${sfx}" ]; then
      mkdir -p "${CACHE_ROOT}/mesa/${sfx}" "${CACHE_ROOT}/nv_glcache/${sfx}" "${TRITON_CACHE_DIR}/${sfx}"
      EVAL_CMD+=(MESA_SHADER_CACHE_DIR="${CACHE_ROOT}/mesa/${sfx}" __GL_SHADER_DISK_CACHE_PATH="${CACHE_ROOT}/nv_glcache/${sfx}"
                 TRITON_CACHE_DIR="${TRITON_CACHE_DIR}/${sfx}" OMP_NUM_THREADS="${EVAL_WORKER_OMP_THREADS}")
    fi
    if [ -n "${root}" ]; then
      EVAL_CMD+=(PYTHONPATH="${root}:${EVAL_CLIENT_PYTHONPATH}" LIBERO_HOME="${root}")
    else
      EVAL_CMD+=(PYTHONPATH="${EVAL_CLIENT_PYTHONPATH}")
    fi
    if [ -n "${cfg}" ]; then EVAL_CMD+=(LIBERO_CONFIG_PATH="${cfg}"); fi
    EVAL_CMD+=("${EVAL_PYTHON_BIN}" -B "${SCRIPT_DIR}/eval_spatial_v2_libero.py" "$@")
  }
  # GPU for worker w: the w-th entry of the inherited CUDA_VISIBLE_DEVICES (Slurm's allocation), else w.
  EVAL_GPU_LIST=()
  if [ "${EVAL_WORKERS}" -gt 1 ]; then
    IFS=',' read -r -a EVAL_GPU_LIST <<< "${EVAL_GPUS:-${CUDA_VISIBLE_DEVICES:-}}"
    if [ "${#EVAL_GPU_LIST[@]}" -gt 0 ]; then
      [ "${#EVAL_GPU_LIST[@]}" -ge "${EVAL_WORKERS}" ] \
        || fatal "EVAL_WORKERS=${EVAL_WORKERS} but only ${#EVAL_GPU_LIST[@]} GPU(s) visible (${EVAL_GPUS:-${CUDA_VISIBLE_DEVICES:-}})"
    elif [ "${EVAL_SKIP_GPU_COUNT_CHECK:-0}" != "1" ] && command -v nvidia-smi >/dev/null 2>&1; then
      _ngpu="$(nvidia-smi -L 2>/dev/null | grep -c '^GPU ' || true)"
      [ "${_ngpu:-0}" -ge "${EVAL_WORKERS}" ] || fatal "EVAL_WORKERS=${EVAL_WORKERS} but nvidia-smi lists ${_ngpu:-0} GPU(s)"
    fi
  fi
  # Parallel shards split the job's CPUs: one client + one policy worker per shard (32 CPUs, 4 shards -> 4 threads each).
  _eval_cpus="${SLURM_CPUS_PER_TASK:-$(nproc 2>/dev/null || echo 8)}"
  EVAL_WORKER_OMP_THREADS="${EVAL_WORKER_OMP_THREADS:-$(( _eval_cpus / (2 * EVAL_WORKERS) > 0 ? _eval_cpus / (2 * EVAL_WORKERS) : 1 ))}"
  eval_gpu_for() { if [ "${#EVAL_GPU_LIST[@]}" -gt 0 ]; then echo "${EVAL_GPU_LIST[$1]// /}"; else echo "$1"; fi; }
  # EVAL_WORKERS=1: one client on GPU 0 (unchanged). EVAL_WORKERS=N: N shard clients in parallel (GPU w, logs/w<w>,
  # fake_home/w<w>), fail closed (stopping the rest) when any exits non-zero, then one --merge-only pass.
  run_eval_cell() {  # <label> <cell_root> <cell_cfg> <eval args...>
    local label="$1" root="$2" cfg="$3"
    shift 3
    if [ "${EVAL_WORKERS}" = "1" ]; then
      eval_client_cmd "${root}" "${cfg}" 0 "${VLA_LOG_DIR}" "${EVAL_HOME}" "" "$@"
      "${EVAL_CMD[@]}"
      return
    fi
    local w gpu failed="" alive rc ready_dir="" marker t_end
    local -a pids=() ready_args=()
    echo "[$(date -u +%FT%TZ)] Eval ${label}: ${EVAL_WORKERS} parallel workers (stagger ${EVAL_WORKER_STAGGER_MODE})"
    if [ "${EVAL_WORKER_STAGGER_MODE}" = "ready" ]; then
      mkdir -p "${WORK_ROOT}/eval_ready"
      ready_dir="$(mktemp -d "${WORK_ROOT}/eval_ready/cell.XXXXXX")" || fatal "Eval ${label}: cannot create a ready-marker dir"
    fi
    # Reap exited workers (bash dynamic scope: run_eval_cell's pids/failed/alive); non-zero exits go to ${failed}.
    eval_reap_workers() {
      local i rc_i
      alive=0
      for i in "${!pids[@]}"; do
        [ -n "${pids[$i]}" ] || continue
        if kill -0 "${pids[$i]}" 2>/dev/null; then alive=$((alive + 1)); continue; fi
        rc_i=0
        wait "${pids[$i]}" || rc_i=$?
        pids[$i]=""
        if [ "${rc_i}" != "0" ]; then failed="${failed} w${i}(rc=${rc_i})"; fi
      done
    }
    eval_stop_workers_fatal() {  # <launched count>
      local i
      for i in "${!pids[@]}"; do if [ -n "${pids[$i]}" ]; then kill -TERM "${pids[$i]}" 2>/dev/null || true; fi; done
      for i in "${!pids[@]}"; do if [ -n "${pids[$i]}" ]; then wait "${pids[$i]}" 2>/dev/null || true; fi; done
      fatal "Eval ${label}: worker(s)${failed} exited non-zero; stopped the other workers (launched $1 of ${EVAL_WORKERS}) and skipped --merge-only"
    }
    for ((w = 0; w < EVAL_WORKERS; w++)); do
      gpu="$(eval_gpu_for "${w}")"
      ready_args=()
      marker=""
      if [ -n "${ready_dir}" ]; then marker="${ready_dir}/w${w}.ready.json"; ready_args=(--ready-marker-file "${marker}"); fi
      eval_client_cmd "${root}" "${cfg}" "${gpu}" "${WORK_ROOT}/logs/w${w}" "${EVAL_HOME}/w${w}" "w${w}" \
        "$@" --workers "${EVAL_WORKERS}" --worker "${w}" --no-merge ${ready_args[@]+"${ready_args[@]}"}
      echo "[$(date -u +%FT%TZ)] Eval ${label}: worker ${w} -> CUDA_VISIBLE_DEVICES=${gpu} VLA_LOG_DIR=${WORK_ROOT}/logs/w${w} HOME=${EVAL_HOME}/w${w}"
      "${EVAL_CMD[@]}" > >(sed -u "s/^/[w${w}] /") 2> >(sed -u "s/^/[w${w}] /" >&2) &
      pids[$w]="$!"
      [ "${w}" -lt "$((EVAL_WORKERS - 1))" ] || break
      # Stagger before worker w+1; every poll reaps all launched workers, so a failure stops the launch at once.
      case "${EVAL_WORKER_STAGGER_MODE}" in
        ready)
          t_end=$((SECONDS + EVAL_WORKER_READY_TIMEOUT_S))
          while [ ! -e "${marker}" ]; do
            eval_reap_workers
            [ -z "${failed}" ] || eval_stop_workers_fatal "$((w + 1))"
            if [ -z "${pids[$w]}" ]; then
              echo "[$(date -u +%FT%TZ)] Eval ${label}: WARNING worker ${w} exited 0 without a ready marker; launching worker $((w + 1))" >&2
              break
            fi
            if [ "${SECONDS}" -ge "${t_end}" ]; then
              echo "[$(date -u +%FT%TZ)] Eval ${label}: WARNING worker ${w} not ready after ${EVAL_WORKER_READY_TIMEOUT_S} s; launching worker $((w + 1)) anyway" >&2
              break
            fi
            sleep "${EVAL_WORKER_POLL_S:-5}"
          done
          [ ! -e "${marker}" ] || echo "[$(date -u +%FT%TZ)] Eval ${label}: worker ${w} ready; launching worker $((w + 1))"
          ;;
        sleep)
          t_end=$((SECONDS + EVAL_WORKER_STAGGER_S))
          while [ "${SECONDS}" -lt "${t_end}" ]; do
            eval_reap_workers
            [ -z "${failed}" ] || eval_stop_workers_fatal "$((w + 1))"
            sleep "${EVAL_WORKER_POLL_S:-5}"
          done
          ;;
      esac
      eval_reap_workers
      [ -z "${failed}" ] || eval_stop_workers_fatal "$((w + 1))"
    done
    while :; do
      eval_reap_workers
      [ -z "${failed}" ] || eval_stop_workers_fatal "${EVAL_WORKERS}"
      [ "${alive}" = "0" ] && break
      sleep "${EVAL_WORKER_POLL_S:-5}"
    done
    echo "[$(date -u +%FT%TZ)] Eval ${label}: all ${EVAL_WORKERS} workers exited 0; merging shards"
    eval_client_cmd "${root}" "${cfg}" "" "${VLA_LOG_DIR}" "${EVAL_HOME}" "" "$@" --workers "${EVAL_WORKERS}" --merge-only
    "${EVAL_CMD[@]}"
  }

  if [ "${SYNTHETIC_SMOKE:-0}" = "1" ]; then
    CUDA_VISIBLE_DEVICES=0 HOME="${EVAL_HOME}" PYTHONPATH="${EVAL_CLIENT_PYTHONPATH}" "${EVAL_PYTHON_BIN}" -B "${SCRIPT_DIR}/eval_spatial_v2_libero.py" \
      "${COMMON_EVAL_ARGS[@]}" ${POLICY_ARGS[@]+"${POLICY_ARGS[@]}"} --offline-smoke --smoke-steps 8
  elif [ -n "${LIBERO_MASTER_ROOT:-}" ] || [ -n "${LIBERO_PLUS_ROOT:-}" ]; then
    # Separate processes per benchmark installation so ordinary LIBERO-master & LIBERO-plus-main never collide!
    IFS=',' read -r -a CELL_LIST <<< "${EVAL_CELLS}"
    for cell in "${CELL_LIST[@]}"; do
      cell="${cell// /}"
      [ -z "${cell}" ] && continue
      if [[ "${cell}" == plus_camera:* ]]; then
        CELL_ROOT="${LIBERO_PLUS_ROOT:-}"
        CELL_CFG="${WORK_ROOT}/libero_cfg_plus"
      else
        CELL_ROOT="${LIBERO_MASTER_ROOT:-}"
        CELL_CFG="${WORK_ROOT}/libero_cfg_master"
      fi
      [ -s "${CELL_CFG}/config.yaml" ] || fatal "No LIBERO config for cell ${cell} at ${CELL_CFG}/config.yaml"
      CELL_ARGS=("${COMMON_EVAL_ARGS[@]}" ${POLICY_ARGS[@]+"${POLICY_ARGS[@]}"} --cells "${cell}")
      echo "[$(date -u +%FT%TZ)] Eval cell ${cell}: LIBERO root ${CELL_ROOT:-<env>} cfg ${CELL_CFG} workers ${EVAL_WORKERS}"
      if [ -n "${CELL_ROOT}" ]; then CELL_ARGS+=(--expected-libero-root "${CELL_ROOT}"); fi
      run_eval_cell "cell ${cell}" "${CELL_ROOT}" "${CELL_CFG}" "${CELL_ARGS[@]}"
    done
  else
    run_eval_cell "cells ${EVAL_CELLS}" "" "" "${COMMON_EVAL_ARGS[@]}" ${POLICY_ARGS[@]+"${POLICY_ARGS[@]}"} --cells "${EVAL_CELLS}"
  fi

  if [ "${SKIP_GCS_UPLOAD:-0}" != "1" ]; then
    command -v gcloud >/dev/null 2>&1 || fatal "gcloud not on PATH (set SKIP_GCS_UPLOAD=1 for local tests)"
    GCS_EVAL_URI="${GCS_OUT_PREFIX%/}"
    GCS_EVAL_URI="${GCS_EVAL_URI%/eval}/eval"  # a prefix that already ends in /eval never double-nests eval/eval/
    [ -s "${EVAL_DIR}/eval_summary.json" ] || fatal "No ${EVAL_DIR}/eval_summary.json to upload"
    gcloud storage cp -r "${EVAL_DIR}"/* "${GCS_EVAL_URI}/" || fatal "Eval upload to ${GCS_EVAL_URI}/ failed"
    gcloud storage ls "${GCS_EVAL_URI}/eval_summary.json" >/dev/null || fatal "Eval upload verification failed (${GCS_EVAL_URI}/eval_summary.json)"
  fi
fi

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Spatial-V2 Stage-4 LIBERO VLA pipeline complete -> ${GCS_OUT_PREFIX}"
