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
# Runs EVAL_WORKERS shards (`--worker-idx w --num-workers N`, one GPU each). The policy worker always runs with
# CUDA_VISIBLE_DEVICES=<gpu w> (`--worker-cuda-visible-devices`); Habitat EGL gets the device mapping the probe picked
# (HABITAT_GPU_MODE, see step 3b; egl_probe.log dumps every EGL device). Worker w+1 starts only after worker w writes its ready marker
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
#      unset = bundle defaults), HABITAT_GPU_MODE (auto|index|cvd|scan|default|mesa), HABITAT_GPU_IDS (scan-mode
#      gpu_device_id list, skips the scan), HABITAT_EGL_SCAN_MAX (8), PROBE_IMAGE_SIZE (128), PROBE_TIMEOUT_S (300),
#      MESA_EGL_VENDOR_JSON (50_mesa.json override), MESA_LLVMPIPE_DIR (pre-staged shipped Mesa: <dir>/lib/libEGL_mesa.so.0;
#      both resolved against the submit dir, a missing path exits 4), MESA_LLVMPIPE_TAR (shipped Mesa, fetched only when
#      mesa mode is reached; default ${GCS_EVAL_ASSETS}/nav_mesa_llvmpipe_26.3.1.tar.zst; a missing object falls back to
#      host Mesa, any other `gcloud storage ls` error exits 4), LP_NUM_THREADS (mesa llvmpipe threads per Habitat process;
#      default SLURM_CPUS_PER_TASK (else nproc) / EVAL_WORKERS clamped to 1..8), READY_TIMEOUT_S (1800),
#      RUN_ID, GCS_DST, GCS_EVAL_ASSETS, LOCAL_BUNDLE_DIR / LOCAL_HAB_ENV / LOCAL_EVAL_ASSETS (pre-staged overrides).
#      LOCAL_BUNDLE_DIR is never evaluated in place: it is copied into a job-private mktemp ${WORK_ROOT}/local_bundle_snapshot.XXXXXX
#      and every check and every worker uses that copy. A best bundle (best_bundle_pointer.json, best_snapshots/...,
#      .../best_bundle, or a local best_bundle / best_snapshots/<x> / any dir holding BEST_BUNDLE_READY.json) needs a
#      READY BEST_BUNDLE_READY.json that verifies (REQUIRE_BEST_BUNDLE_READY=1), else exit 3 before any worker starts.
#      SPLIT=train_cal_dev (calibration-only, 84 held-out train episodes): defaults SPLIT_MANIFEST to
#      ${CODE_DIR}/manifests/r2rce_train_cal_dev_manifest.json and GCS_EVAL_ASSETS_TAR to
#      r2rce_train_cal_dev_eval_assets.tar.zst (else r2rce_val_unseen_eval_assets.tar.zst; a bare name resolves under
#      GCS_EVAL_ASSETS, a gs:// URI is used as given). STOP_THRESHOLD / STOP_REM_DIST_M / STOP_DECISION_MODE override the
#      bundle's STOP rule. TRACE_STOP_CURVE=1 (SPLIT=train_cal_dev only; refused elsewhere) suppresses STOP, traces
#      per-step p_stop / pred_rem_dist_m / goal distance / path length, and the merge writes the exact offline
#      SR(tau)/SPL(tau) `stop_calibration_curve` into summary.json.
#      nav_v5: FRAME_PIPELINE=train (default) renders at 512 px and feeds the policy the training shards' frames (PIL
#      bilinear 256 + JPEG q90); FRAME_PIPELINE=native reproduces pre-v5 numbers only. PARITY_CHECK=1 (default on
#      train_cal_dev and collection jobs) stages the training shards and replays PARITY_EPISODES ground-truth
#      trajectories through the evaluator's input path against the training validation code first (fail-closed).
#      COLLECT_ONPOLICY=1 with SPLIT=train_onpolicy_v5 (56 training scenes only; EVAL_WORKERS=1, TEMPERATURE=0) collects
#      on-policy shards (policy acts, STOP suppressed; geodesic distance + follower action labels) into
#      ${GCS_DST}/onpolicy_shard/ instead of evaluating. NAV_EPISODE_SLICE=a:b selects a manifest slice
#      (train_cal_dev / train_onpolicy_v5 only). Every summary reports the no-model "walk 8.76 m, then STOP" rule.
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
HABITAT_GPU_IDS="${HABITAT_GPU_IDS:-}"
HABITAT_EGL_SCAN_MAX="${HABITAT_EGL_SCAN_MAX:-}"
PROBE_IMAGE_SIZE="${PROBE_IMAGE_SIZE:-128}"
PROBE_TIMEOUT_S="${PROBE_TIMEOUT_S:-300}"
READY_TIMEOUT_S="${READY_TIMEOUT_S:-1800}"
MIN_TMP_GIB="${MIN_TMP_GIB:-90}"  # 40.35 GiB Spatial-V2 bundle: ~45 GiB dir pull, ~76 GiB .tar.zst (archive + extract)
for _v in EVAL_WORKERS MAX_EPISODES MAX_STEPS IMAGE_SIZE READY_TIMEOUT_S MIN_TMP_GIB PROBE_IMAGE_SIZE PROBE_TIMEOUT_S; do
  case "${!_v}" in ''|*[!0-9]*) echo "FATAL: ${_v} must be a non-negative integer, got '${!_v}'" >&2; exit 2 ;; esac
done
if [ -n "${ACTION_EXIT_LAYER}" ]; then
  case "${ACTION_EXIT_LAYER}" in *[!0-9]*) echo "FATAL: ACTION_EXIT_LAYER must be an integer" >&2; exit 2 ;; esac
fi
[ "${EVAL_WORKERS}" -ge 1 ] && [ "${EVAL_WORKERS}" -le 8 ] || { echo "FATAL: EVAL_WORKERS must be 1..8" >&2; exit 2; }
case "${SPLIT}" in val_unseen_600_s0|rand100|train_cal_dev|train_onpolicy_v5) ;; *) echo "FATAL: SPLIT must be val_unseen_600_s0, rand100, train_cal_dev or train_onpolicy_v5, got '${SPLIT}'" >&2; exit 2 ;; esac
# nav_v5 options
FRAME_PIPELINE="${FRAME_PIPELINE:-train}"
COLLECT_ONPOLICY="${COLLECT_ONPOLICY:-0}"
case "${FRAME_PIPELINE}" in train|native) ;; *) echo "FATAL: FRAME_PIPELINE must be train or native" >&2; exit 2 ;; esac
case "${COLLECT_ONPOLICY}" in 0|1) ;; *) echo "FATAL: COLLECT_ONPOLICY must be 0 or 1" >&2; exit 2 ;; esac
if [ "${SPLIT}" = "train_cal_dev" ] || [ "${SPLIT}" = "train_onpolicy_v5" ]; then PARITY_CHECK="${PARITY_CHECK:-1}"; else PARITY_CHECK="${PARITY_CHECK:-0}"; fi
PARITY_EPISODES="${PARITY_EPISODES:-2}"
case "${PARITY_CHECK}" in 0|1) ;; *) echo "FATAL: PARITY_CHECK must be 0 or 1" >&2; exit 2 ;; esac
case "${PARITY_EPISODES}" in ''|*[!0-9]*|0) echo "FATAL: PARITY_EPISODES must be a positive integer" >&2; exit 2 ;; esac
SHARDS_GCS_URI="${SHARDS_GCS_URI:-gs://cmu-gpucloud-jjyeung/nav_e2e_vla/datasets/r2rce_train_10pct_s0.tar.zst}"
if [ "${PARITY_CHECK}" = "1" ] && [ "${SPLIT}" != "train_cal_dev" ] && [ "${SPLIT}" != "train_onpolicy_v5" ]; then
  echo "FATAL: PARITY_CHECK=1 needs training-scene assets (SPLIT=train_cal_dev or train_onpolicy_v5)" >&2; exit 2
fi
if [ "${COLLECT_ONPOLICY}" = "1" ] || [ "${SPLIT}" = "train_onpolicy_v5" ]; then
  # On-policy collection: the 56 training scenes only, never a plain evaluation of that split.
  [ "${COLLECT_ONPOLICY}" = "1" ] && [ "${SPLIT}" = "train_onpolicy_v5" ] \
    || { echo "FATAL: COLLECT_ONPOLICY=1 and SPLIT=train_onpolicy_v5 go together" >&2; exit 2; }
  [ "${EVAL_WORKERS}" = "1" ] || { echo "FATAL: COLLECT_ONPOLICY=1 needs EVAL_WORKERS=1" >&2; exit 2; }
  [ "${FRAME_PIPELINE}" = "train" ] || { echo "FATAL: COLLECT_ONPOLICY=1 needs FRAME_PIPELINE=train" >&2; exit 2; }
  [ "${TEMPERATURE}" = "0" ] || { echo "FATAL: COLLECT_ONPOLICY=1 needs TEMPERATURE=0" >&2; exit 2; }
  [ "${TRACE_STOP_CURVE:-0}" = "0" ] || { echo "FATAL: COLLECT_ONPOLICY=1 excludes TRACE_STOP_CURVE" >&2; exit 2; }
  [ "${MAX_STEPS}" = "150" ] || { echo "FATAL: COLLECT_ONPOLICY=1 uses MAX_STEPS=150 (the nav_v5 test)" >&2; exit 2; }
  [ "${PARITY_CHECK}" = "1" ] || { echo "FATAL: COLLECT_ONPOLICY=1 needs PARITY_CHECK=1" >&2; exit 2; }
fi
STOP_THRESHOLD="${STOP_THRESHOLD:-}"
STOP_REM_DIST_M="${STOP_REM_DIST_M:-}"
STOP_DECISION_MODE="${STOP_DECISION_MODE:-}"
TRACE_STOP_CURVE="${TRACE_STOP_CURVE:-0}"
is_float() { [[ "$1" =~ ^([0-9]+([.][0-9]*)?|[.][0-9]+)([eE][-+]?[0-9]+)?$ ]]; }
[ -z "${STOP_THRESHOLD}" ] || is_float "${STOP_THRESHOLD}" || { echo "FATAL: STOP_THRESHOLD must be a non-negative number" >&2; exit 2; }
[ -z "${STOP_REM_DIST_M}" ] || is_float "${STOP_REM_DIST_M}" || { echo "FATAL: STOP_REM_DIST_M must be a non-negative number" >&2; exit 2; }
case "${STOP_DECISION_MODE}" in ''|prob|rem_dist|prob_or_rem_dist) ;; *) echo "FATAL: STOP_DECISION_MODE must be prob|rem_dist|prob_or_rem_dist" >&2; exit 2 ;; esac
case "${TRACE_STOP_CURVE}" in 0|1) ;; *) echo "FATAL: TRACE_STOP_CURVE must be 0 or 1" >&2; exit 2 ;; esac
# An unsuppressed remaining-distance STOP rule needs a finite radius > 0: refuse here, not after the shards finish.
# (A bundle whose own rule reads the radius is checked by every worker at startup, nav_policy_worker.apply_stop_overrides.)
if [ -n "${STOP_REM_DIST_M}" ] && [ "${TRACE_STOP_CURVE}" != "1" ]; then
  case "${STOP_DECISION_MODE}" in
    rem_dist|prob_or_rem_dist)
      awk -v v="${STOP_REM_DIST_M}" 'BEGIN { x = v + 0; exit !(x > 0 && x < 1e300) }' \
        || { echo "FATAL: STOP_DECISION_MODE=${STOP_DECISION_MODE} needs a finite STOP_REM_DIST_M > 0, got '${STOP_REM_DIST_M}'" >&2; exit 2; } ;;
  esac
fi
if [ "${TRACE_STOP_CURVE}" = "1" ]; then
  # STOP-threshold calibration may only ever look at the calibration-only split (never val_unseen / rand100).
  [ "${SPLIT}" = "train_cal_dev" ] || { echo "FATAL: TRACE_STOP_CURVE=1 is only allowed with SPLIT=train_cal_dev (got ${SPLIT})" >&2; exit 2; }
  [ "${TEMPERATURE}" = "0" ] || { echo "FATAL: TRACE_STOP_CURVE=1 needs greedy decoding (TEMPERATURE=0)" >&2; exit 2; }
fi
case "${HABITAT_GPU_MODE}" in auto|index|cvd|scan|default|mesa) ;; *) echo "FATAL: HABITAT_GPU_MODE must be auto|index|cvd|scan|default|mesa" >&2; exit 2 ;; esac
case "${HABITAT_EGL_SCAN_MAX}" in *[!0-9]*) echo "FATAL: HABITAT_EGL_SCAN_MAX must be a non-negative integer" >&2; exit 2 ;; esac
case ",${HABITAT_GPU_IDS}," in ,,) ;; *,,*|*[!0-9,]*) echo "FATAL: HABITAT_GPU_IDS must be a comma list of integers >= 0" >&2; exit 2 ;; esac

BUCKET="${ORCH_BUCKET:-gs://cmu-gpucloud-jjyeung}"
GCS_EVAL_ASSETS="${GCS_EVAL_ASSETS:-${BUCKET}/nav_e2e_vla/eval_assets}"
if [ "${SPLIT}" = "train_cal_dev" ]; then
  GCS_EVAL_ASSETS_TAR="${GCS_EVAL_ASSETS_TAR:-r2rce_train_cal_dev_eval_assets.tar.zst}"
elif [ "${SPLIT}" = "train_onpolicy_v5" ]; then
  GCS_EVAL_ASSETS_TAR="${GCS_EVAL_ASSETS_TAR:-gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_v5/assets/r2rce_train56_onpolicy_assets_v5.tar.zst}"
else
  GCS_EVAL_ASSETS_TAR="${GCS_EVAL_ASSETS_TAR:-r2rce_val_unseen_eval_assets.tar.zst}"
fi
case "${GCS_EVAL_ASSETS_TAR}" in
  gs://*) EVAL_ASSETS_URI="${GCS_EVAL_ASSETS_TAR}" ;;
  */*|'') echo "FATAL: GCS_EVAL_ASSETS_TAR must be a gs:// URI or a bare object name, got '${GCS_EVAL_ASSETS_TAR}'" >&2; exit 2 ;;
  *) EVAL_ASSETS_URI="${GCS_EVAL_ASSETS}/${GCS_EVAL_ASSETS_TAR}" ;;
esac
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
# Explicit Mesa overrides: resolve here (before the cd) and fail closed on a missing path, never fall back silently.
[ -z "${MESA_EGL_VENDOR_JSON:-}" ] || MESA_EGL_VENDOR_JSON="$(abs_path "${MESA_EGL_VENDOR_JSON}")"
[ -z "${MESA_LLVMPIPE_DIR:-}" ] || MESA_LLVMPIPE_DIR="$(abs_path "${MESA_LLVMPIPE_DIR}")"
if [ -n "${MESA_EGL_VENDOR_JSON:-}" ] && [ ! -f "${MESA_EGL_VENDOR_JSON}" ]; then
  echo "FATAL: MESA_EGL_VENDOR_JSON=${MESA_EGL_VENDOR_JSON} does not exist" >&2
  exit 4
fi
if [ -n "${MESA_LLVMPIPE_DIR:-}" ] && [ ! -f "${MESA_LLVMPIPE_DIR}/lib/libEGL_mesa.so.0" ]; then
  echo "FATAL: MESA_LLVMPIPE_DIR=${MESA_LLVMPIPE_DIR} does not exist or lacks lib/libEGL_mesa.so.0" >&2
  exit 4
fi
LP_NUM_THREADS="${LP_NUM_THREADS:-}"
case "${LP_NUM_THREADS}" in
  '') ;;
  *[!0-9]*|0*) echo "FATAL: LP_NUM_THREADS must be a positive integer, got '${LP_NUM_THREADS}'" >&2; exit 2 ;;
esac

JOB_TAG="${SLURM_JOB_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
if [ -n "${GCS_BUNDLE_URI}" ]; then
  _b="${GCS_BUNDLE_URI%/}"; _b="${_b%/final_bundle}"; _b="${_b%/best_bundle_pointer.json}"; BUNDLE_TAG="$(basename "${_b}")"
else
  BUNDLE_TAG="$(basename "$(dirname "${LOCAL_BUNDLE_DIR%/}")")"
fi
BUNDLE_TAG="${BUNDLE_TAG%.tar.zst}"
TRACE_TAG=""; [ "${TRACE_STOP_CURVE}" = "1" ] && TRACE_TAG="_trace"; [ "${COLLECT_ONPOLICY}" = "1" ] && TRACE_TAG="_collect"
RUN_ID="${RUN_ID:-evalhab_${BUNDLE_TAG}_${SPLIT}${TRACE_TAG}_me${MAX_EPISODES}_w${EVAL_WORKERS}_j${JOB_TAG}}"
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
  zstd -dc "${archive}" | tar -xf - -C "${dest}"   # pipefail: a zstd or tar failure is this function's rc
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
if [ "${SPLIT}" = "train_cal_dev" ]; then
  SPLIT_MANIFEST="${SPLIT_MANIFEST:-${CODE_DIR}/manifests/r2rce_train_cal_dev_manifest.json}"
elif [ "${SPLIT}" = "train_onpolicy_v5" ]; then
  SPLIT_MANIFEST="${SPLIT_MANIFEST:-${CODE_DIR}/manifests/r2rce_train_onpolicy_v5_manifest.json}"
else
  SPLIT_MANIFEST="${SPLIT_MANIFEST:-${CODE_DIR}/manifests/r2rce_g4_split_manifest.json}"
fi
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
  echo "[$(date -u +%FT%TZ)] Staging eval assets ${EVAL_ASSETS_URI}"
  fetch_verified "${EVAL_ASSETS_URI}" "${STAGE_ROOT}/dl"
  extract_zst_tar "${STAGE_ROOT}/dl/$(basename "${EVAL_ASSETS_URI}")" "${ASSETS_DIR}"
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

# 3b. Preflight B: EGL device dump + render probe. HABITAT_GPU_MODE fixes how each shard's Habitat process
# (its CUDA_VISIBLE_DEVICES, sim_cfg.gpu_device_id, optional MAGNUM_DEVICE / Mesa vendor file) reaches an EGL device.
# The PyTorch policy worker always gets --worker-cuda-visible-devices=GPU_LIST[w], so it stays on its own GPU:
#   index    Habitat CVD=GPU_LIST[w], gpu_device_id=GPU_IDX[w]            (EGL enumerates every GPU)
#   cvd      Habitat CVD=GPU_LIST[w], gpu_device_id=0                     (EGL honours CUDA_VISIBLE_DEVICES)
#   scan     Habitat CVD unset, gpu_device_id=HAB_SCAN_IDS[w % n]         (EGL_CUDA_DEVICE_NV ids, e.g. physical 4..7)
#   default  Habitat CVD unset, gpu_device_id=-1 [MAGNUM_DEVICE=HAB_EGL_DEVS[w % n]] (no EGL device matches a CUDA id)
#   mesa     default + __EGL_VENDOR_LIBRARY_FILENAMES=50_mesa.json LIBGL_ALWAYS_SOFTWARE=1 (software EGL, last resort)
# auto tries index/cvd, then scan, then default, then mesa, and keeps the first mode that renders a real
# PROBE_IMAGE_SIZE^2 non-blank RGB frame of the split's first MP3D scene.
EGL_PROBE_LOG="${LOG_DIR}/egl_probe.log"
PROBE_TIMEOUT=()
command -v timeout >/dev/null 2>&1 && PROBE_TIMEOUT=(timeout -k 10 "${PROBE_TIMEOUT_S}")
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
    if gpu_id < -1:
        raise ValueError(gpu_id)
except ValueError:
    print(f"EGL_PROBE_BAD_GPU_ID {sys.argv[4]!r}: gpu_device_id must be an integer >= -1", file=sys.stderr)
    sys.exit(3)
episodes, _ = load_eval_episodes(manifest, split, max_episodes=1)
env = Environment(config=Config(render=True, rgb_px=image_size, hfov_deg=90.0, step_cap=5))
env.hs = _HabitatGpuProxy(env.hs, gpu_id)
rgb = env.reset(episodes[0])
env.close()
assert rgb is not None and tuple(rgb.shape) == (image_size, image_size, 3), getattr(rgb, "shape", None)
frame = np.asarray(rgb, dtype=np.float32)
assert float(frame.max()) > 0.0 and float(frame.std()) > 0.0, "blank EGL frame"
print(f"EGL_PROBE_OK gpu_device_id={gpu_id} scene={episodes[0].scene} shape={tuple(rgb.shape)} mean={float(frame.mean()):.2f}")
PROBE_EOF
cat >"${WORK_ROOT}/egl_enum.py" <<'ENUM_EOF'
"""Best-effort EGL device dump (diagnostic only; never raises): count, extensions, CUDA id, DRM file per device."""
import ctypes
import os
import sys

EGL_EXTENSIONS, EGL_VENDOR, EGL_DRM_DEVICE_FILE_EXT = 0x3055, 0x3053, 0x3233
EGL_CUDA_DEVICE_NV, EGL_RENDERER_EXT, EGL_DRM_RENDER_NODE_FILE_EXT = 0x323A, 0x335F, 0x3377


def _s(b):
    return None if not b else b.decode("utf-8", "replace")


def main():
    tag = sys.argv[1] if len(sys.argv) > 1 else ""
    print(f"[egl_enum] {tag} CUDA_VISIBLE_DEVICES={os.environ.get('CUDA_VISIBLE_DEVICES', '<unset>')} "
          f"__EGL_VENDOR_LIBRARY_FILENAMES={os.environ.get('__EGL_VENDOR_LIBRARY_FILENAMES', '<unset>')}")
    try:
        egl = ctypes.CDLL("libEGL.so.1")
    except OSError as e:
        print(f"EGL_ENUM_UNAVAILABLE libEGL.so.1: {e}")
        return
    egl.eglGetProcAddress.restype = ctypes.c_void_p
    egl.eglGetProcAddress.argtypes = [ctypes.c_char_p]
    egl.eglQueryString.restype = ctypes.c_char_p
    egl.eglQueryString.argtypes = [ctypes.c_void_p, ctypes.c_int]
    egl.eglGetError.restype = ctypes.c_int
    print(f"EGL_CLIENT_EXTENSIONS {_s(egl.eglQueryString(None, EGL_EXTENSIONS))}")

    def fn(name, restype, *argtypes):
        addr = egl.eglGetProcAddress(name.encode())
        return ctypes.CFUNCTYPE(restype, *argtypes)(addr) if addr else None

    vp = ctypes.c_void_p
    query_devices = fn("eglQueryDevicesEXT", ctypes.c_uint, ctypes.c_int, ctypes.POINTER(vp), ctypes.POINTER(ctypes.c_int))
    query_string = fn("eglQueryDeviceStringEXT", ctypes.c_char_p, vp, ctypes.c_int)
    query_attrib = fn("eglQueryDeviceAttribEXT", ctypes.c_uint, vp, ctypes.c_int, ctypes.POINTER(ctypes.c_ssize_t))
    if query_devices is None:
        print("EGL_ENUM_UNAVAILABLE eglQueryDevicesEXT missing")
        return
    n = ctypes.c_int(0)
    if not query_devices(0, None, ctypes.byref(n)):
        print(f"EGL_ENUM_UNAVAILABLE eglQueryDevicesEXT failed err=0x{egl.eglGetError():04x}")
        return
    devs = (vp * max(n.value, 1))()
    query_devices(n.value, devs, ctypes.byref(n))
    print(f"EGL_DEVICE_COUNT={n.value}")
    for i in range(n.value):
        d = devs[i]

        def qs(name):
            return _s(query_string(d, name)) if query_string is not None else None

        cuda = None
        if query_attrib is not None:
            v = ctypes.c_ssize_t(-1)
            ok = query_attrib(d, EGL_CUDA_DEVICE_NV, ctypes.byref(v))
            cuda = int(v.value) if ok else f"none(err=0x{egl.eglGetError():04x})"
        print(f"EGL_DEVICE {i} cuda_device={cuda} drm={qs(EGL_DRM_DEVICE_FILE_EXT)} "
              f"render_node={qs(EGL_DRM_RENDER_NODE_FILE_EXT)} vendor={qs(EGL_VENDOR)} renderer={qs(EGL_RENDERER_EXT)} "
              f"extensions={qs(EGL_EXTENSIONS)}")


try:
    main()
except BaseException as e:  # diagnostics only
    print(f"EGL_ENUM_ERROR {type(e).__name__}: {e}")
sys.stdout.flush()
ENUM_EOF
is_egl_id() { [ "$1" = "-1" ] || is_uint "$1"; }
egl_enum() {  # <tag> <cuda_visible_devices|->   ('-' = CUDA_VISIBLE_DEVICES unset); diagnostic only, never fails
  local -a cvd_env
  if [ "$2" = "-" ]; then cvd_env=(-u CUDA_VISIBLE_DEVICES); else cvd_env=("CUDA_VISIBLE_DEVICES=$2"); fi
  ${PROBE_TIMEOUT[@]+"${PROBE_TIMEOUT[@]}"} env "${cvd_env[@]}" LD_LIBRARY_PATH="${HAB_LD}" "${HAB_PY}" -B -I \
    "${WORK_ROOT}/egl_enum.py" "$1" >>"${EGL_PROBE_LOG}" 2>&1 \
    || echo "[egl_enum] $1 exited rc=$? (diagnostic only)" >>"${EGL_PROBE_LOG}"
}
egl_probe() {  # <cuda_visible_devices|-> <gpu_device_id> [VAR=value ...]   ('-' = CUDA_VISIBLE_DEVICES unset)
  local cvd="$1" gid="$2" shown="$1"
  shift 2
  local -a cvd_env
  if [ "${cvd}" = "-" ]; then cvd_env=(-u CUDA_VISIBLE_DEVICES); shown="<unset>"; else cvd_env=("CUDA_VISIBLE_DEVICES=${cvd}"); fi
  echo "[egl_probe] CUDA_VISIBLE_DEVICES=${shown} gpu_device_id=${gid}${*:+ $*}" >>"${EGL_PROBE_LOG}"
  is_egl_id "${gid}" || { echo "[egl_probe] skip: gpu_device_id '${gid}' is not an integer >= -1" >>"${EGL_PROBE_LOG}"; return 1; }
  ${PROBE_TIMEOUT[@]+"${PROBE_TIMEOUT[@]}"} env "${cvd_env[@]}" "$@" LD_LIBRARY_PATH="${HAB_LD}" NAVRUN_ROOT="${NAVRUN_ROOT}" \
    PYTHONPATH="${PROBE_PP_PREFIX:+${PROBE_PP_PREFIX}:}${NAVRUN_ROOT}:${CODE_DIR}" "${HAB_PY}" -B "${WORK_ROOT}/egl_probe.py" \
    "${SPLIT_MANIFEST}" "${SPLIT}" "${PROBE_IMAGE_SIZE}" "${gid}" >>"${EGL_PROBE_LOG}" 2>&1
}
# Host + EGL visibility first (diagnostic only): device nodes, vendor files, EGL libs, every EGL device's CUDA id.
PROBE_W=""
for w in $(seq 0 $((EVAL_WORKERS - 1))); do
  if is_uint "${GPU_IDX[$w]:-}" && [ "${GPU_IDX[$w]}" -ne 0 ]; then PROBE_W="${w}"; break; fi
done
{
  echo "[egl_host] $(date -u +%FT%TZ) host=$(hostname) GPU_LIST=${GPU_LIST[*]} GPU_IDX=${GPU_IDX[*]:-}"
  echo "[egl_host] /dev/nvidia*: $(ls /dev/nvidia* 2>/dev/null | tr '\n' ' ')"
  echo "[egl_host] /dev/dri: $(ls /dev/dri 2>/dev/null | tr '\n' ' ')"
  echo "[egl_host] egl_vendor.d: $(ls /usr/share/glvnd/egl_vendor.d /etc/glvnd/egl_vendor.d 2>/dev/null | tr '\n' ' ')"
  echo "[egl_host] __EGL_VENDOR_LIBRARY_FILENAMES=${__EGL_VENDOR_LIBRARY_FILENAMES:-<unset>}"
  echo "[egl_host] ldconfig EGL: $(printf '%s\n' "${LDCONFIG_CACHE}" | awk '/libEGL/ {print $1 " -> " $NF}' | tr '\n' ' ')"
  if command -v nvidia-smi >/dev/null 2>&1; then
    nvidia-smi --query-gpu=index,uuid,pci.bus_id,driver_version --format=csv,noheader 2>&1 | sed 's/^/[egl_host] nvidia-smi /'
  fi
} >>"${EGL_PROBE_LOG}" 2>&1 || true
egl_enum "cvd_unset" -
egl_enum "cvd=${GPU_LIST[${PROBE_W:-0}]}" "${GPU_LIST[${PROBE_W:-0}]}"
EGL_N="$(awk -F= '/^EGL_DEVICE_COUNT=/ {print $2; exit}' "${EGL_PROBE_LOG}")"
is_uint "${EGL_N}" || EGL_N=0
echo "[egl] ${EGL_N} EGL device(s) enumerated with CUDA_VISIBLE_DEVICES unset (details: ${EGL_PROBE_LOG})"
grep -h '^EGL_DEVICE ' "${EGL_PROBE_LOG}" 2>/dev/null | head -n 32 || true
# Scan ranges: CUDA ids 0..max(8, EGL_N-1) for `scan`; EGL device indices 0..EGL_N-1 (0..8 if unknown) for MAGNUM_DEVICE.
if [ -z "${HABITAT_EGL_SCAN_MAX}" ]; then
  HABITAT_EGL_SCAN_MAX=8
  [ "${EGL_N}" -gt 9 ] && HABITAT_EGL_SCAN_MAX=$((EGL_N - 1))
fi
[ "${HABITAT_EGL_SCAN_MAX}" -le 31 ] || HABITAT_EGL_SCAN_MAX=31
EGL_DEV_MAX=8
[ "${EGL_N}" -gt 0 ] && EGL_DEV_MAX=$((EGL_N - 1))
[ "${EGL_DEV_MAX}" -le 31 ] || EGL_DEV_MAX=31

HAB_SCAN_IDS=()
HAB_EGL_DEVS=()
MESA_JSON=""
# Mesa software EGL needs numba's llvmlite (libLLVM-14) kept out of the Habitat process: its STB_GNU_UNIQUE statics
# hijack llvmpipe's own LLVM and segfault the first shader JIT. habitat_numba_stub/ shadows numba for Habitat only.
NUMBA_STUB_DIR="${CODE_DIR}/habitat_numba_stub"
MESA_LLVMPIPE_TAR="${MESA_LLVMPIPE_TAR:-${GCS_EVAL_ASSETS}/nav_mesa_llvmpipe_26.3.1.tar.zst}"
SHIPPED_MESA_JSON=""
stage_shipped_mesa() {  # sets SHIPPED_MESA_JSON to a vendor file naming the shipped libEGL_mesa by absolute path
  # Every failure here exits explicitly: callers run inside `if ... && probe_mesa`, where bash suspends `set -e`.
  local d="${MESA_LLVMPIPE_DIR:-}" ls_out ls_rc tarball
  [ -z "${SHIPPED_MESA_JSON}" ] && [ -z "${MESA_EGL_VENDOR_JSON:-}" ] || return 0   # explicit vendor file wins
  if [ -z "${d}" ] && [ -n "${MESA_LLVMPIPE_TAR}" ]; then
    set +e; ls_out="$(gcloud storage ls "${MESA_LLVMPIPE_TAR}" 2>&1)"; ls_rc=$?; set -e
    if [ "${ls_rc}" -eq 0 ]; then
      fetch_verified "${MESA_LLVMPIPE_TAR}" "${STAGE_ROOT}/dl"
      tarball="${STAGE_ROOT}/dl/$(basename "${MESA_LLVMPIPE_TAR}")"
      extract_zst_tar "${tarball}" "${STAGE_ROOT}" \
        || { echo "FATAL: extracting shipped Mesa ${tarball} failed (partial extraction is never used)" >&2; exit 4; }
      d="${STAGE_ROOT}/nav_mesa_llvmpipe"
    elif printf '%s' "${ls_out}" | grep -Eiq 'matched no objects|not found|does not exist|404'; then
      echo "[egl] shipped Mesa ${MESA_LLVMPIPE_TAR} not found; mesa mode uses the host Mesa" | tee -a "${EGL_PROBE_LOG}"
    else
      printf '%s\n' "${ls_out}" >&2
      echo "FATAL: gcloud storage ls ${MESA_LLVMPIPE_TAR} failed rc=${ls_rc} (error above, not a missing object);" \
        "refusing to guess whether the shipped Mesa exists" >&2
      exit 4
    fi
  fi
  [ -n "${d}" ] || return 0
  [ -f "${d}/lib/libEGL_mesa.so.0" ] || { echo "FATAL: shipped Mesa ${d} lacks lib/libEGL_mesa.so.0" >&2; exit 4; }
  d="$(cd "${d}" && pwd -P)" || { echo "FATAL: cannot resolve shipped Mesa dir ${d}" >&2; exit 4; }
  mkdir -p "${WORK_ROOT}/mesa_llvmpipe" || exit 4
  printf '{"file_format_version":"1.0.0","ICD":{"library_path":"%s"}}\n' "${d}/lib/libEGL_mesa.so.0" \
    >"${WORK_ROOT}/mesa_llvmpipe/50_mesa.json" || { echo "FATAL: cannot write the shipped Mesa vendor file" >&2; exit 4; }
  SHIPPED_MESA_JSON="${WORK_ROOT}/mesa_llvmpipe/50_mesa.json"
  echo "[egl] shipped Mesa llvmpipe at ${d} (vendor file ${SHIPPED_MESA_JSON})" | tee -a "${EGL_PROBE_LOG}"
}
find_mesa_json() {
  local f
  if [ -n "${MESA_EGL_VENDOR_JSON:-}" ]; then  # explicit override: that file or nothing (checked to exist at start)
    [ -f "${MESA_EGL_VENDOR_JSON}" ] && printf '%s' "${MESA_EGL_VENDOR_JSON}"
    return 0
  fi
  for f in "${SHIPPED_MESA_JSON}" "${HAB_ENV}/share/glvnd/egl_vendor.d/50_mesa.json" \
    /usr/share/glvnd/egl_vendor.d/50_mesa.json /etc/glvnd/egl_vendor.d/50_mesa.json; do
    if [ -n "${f}" ] && [ -f "${f}" ]; then printf '%s' "${f}"; return 0; fi
  done
  return 0
}
probe_scan() {  # Habitat CVD unset: every CUDA gpu_device_id that renders
  local id
  for id in $(seq 0 "${HABITAT_EGL_SCAN_MAX}"); do
    if egl_probe - "${id}"; then HAB_SCAN_IDS+=("${id}"); fi
  done
  [ "${#HAB_SCAN_IDS[@]}" -gt 0 ]
}
probe_default() {  # gpu_device_id=-1: every MAGNUM_DEVICE EGL index that renders, else Magnum's own default device
  local k
  for k in $(seq 0 "${EGL_DEV_MAX}"); do
    if egl_probe - -1 "MAGNUM_DEVICE=${k}"; then HAB_EGL_DEVS+=("${k}"); fi
  done
  [ "${#HAB_EGL_DEVS[@]}" -gt 0 ] && return 0
  egl_probe - -1
}
# llvmpipe spawns min(nproc, 32) raster threads per process by default; EVAL_WORKERS Habitat processes share the
# job's CPUs, so an unset LP_NUM_THREADS becomes cpus / EVAL_WORKERS clamped to [1, 8]. An explicit value wins.
set_mesa_lp_threads() {
  local cpus
  [ -z "${LP_NUM_THREADS}" ] || return 0
  cpus="${SLURM_CPUS_PER_TASK:-$(nproc 2>/dev/null || echo 8)}"
  is_uint "${cpus}" || cpus=8
  LP_NUM_THREADS=$((cpus / EVAL_WORKERS))
  [ "${LP_NUM_THREADS}" -ge 1 ] || LP_NUM_THREADS=1
  [ "${LP_NUM_THREADS}" -le 8 ] || LP_NUM_THREADS=8
  echo "[egl] mesa LP_NUM_THREADS=${LP_NUM_THREADS} (cpus=${cpus} / EVAL_WORKERS=${EVAL_WORKERS}, clamped to 1..8)" \
    | tee -a "${EGL_PROBE_LOG}"
}
probe_mesa() {  # software EGL render probe with the exact mesa-worker env (stub numba, vendor file, LP_NUM_THREADS)
  set_mesa_lp_threads
  stage_shipped_mesa
  MESA_JSON="$(find_mesa_json)"
  [ -n "${MESA_JSON}" ] || { echo "[egl_probe] mesa: no 50_mesa.json vendor file found" >>"${EGL_PROBE_LOG}"; return 1; }
  PROBE_PP_PREFIX="${NUMBA_STUB_DIR}" egl_probe - -1 "__EGL_VENDOR_LIBRARY_FILENAMES=${MESA_JSON}" LIBGL_ALWAYS_SOFTWARE=1 \
    "LP_NUM_THREADS=${LP_NUM_THREADS}"
}
if [ "${HABITAT_GPU_MODE}" = "auto" ]; then
  if [ -n "${PROBE_W}" ]; then
    # Rendering at gpu_device_id=<non-zero index> under CUDA_VISIBLE_DEVICES=<that GPU> succeeds only if EGL
    # enumerates every GPU (index mode); otherwise EGL honours CUDA_VISIBLE_DEVICES with one device at 0 (cvd mode).
    if egl_probe "${GPU_LIST[$PROBE_W]}" "${GPU_IDX[$PROBE_W]}"; then
      HABITAT_GPU_MODE="index"
    elif egl_probe "${GPU_LIST[$PROBE_W]}" 0; then
      HABITAT_GPU_MODE="cvd"
    fi
  elif [ "${EVAL_WORKERS}" -eq 1 ] && [ "${GPU_IDX[0]:-}" = "0" ]; then
    if egl_probe "${GPU_LIST[0]}" 0; then HABITAT_GPU_MODE="cvd"; fi   # GPU 0: both modes give device 0
  else
    echo "FATAL: cannot map CUDA_VISIBLE_DEVICES=${GPU_LIST[*]} to integer GPU indices (nvidia-smi index,uuid);" \
      "set HABITAT_GPU_MODE=cvd only if EGL is known to honour CUDA_VISIBLE_DEVICES" >&2
    exit 4
  fi
  if [ "${HABITAT_GPU_MODE}" = "auto" ] && probe_scan; then HABITAT_GPU_MODE="scan"; fi
  if [ "${HABITAT_GPU_MODE}" = "auto" ] && probe_default; then HABITAT_GPU_MODE="default"; fi
  if [ "${HABITAT_GPU_MODE}" = "auto" ] && probe_mesa; then HABITAT_GPU_MODE="mesa"; fi
  if [ "${HABITAT_GPU_MODE}" = "auto" ]; then
    echo "FATAL: Habitat EGL render probe failed in every mode (index/cvd, scan, default, mesa); see ${EGL_PROBE_LOG}" >&2
    tail -n 60 "${EGL_PROBE_LOG}" >&2 || true
    exit 4
  fi
elif [ "${HABITAT_GPU_MODE}" = "scan" ]; then
  if [ -n "${HABITAT_GPU_IDS}" ]; then
    IFS=',' read -r -a HAB_SCAN_IDS <<<"${HABITAT_GPU_IDS}"
  elif ! probe_scan; then
    echo "FATAL: HABITAT_GPU_MODE=scan found no rendering gpu_device_id in 0..${HABITAT_EGL_SCAN_MAX}" >&2
    tail -n 60 "${EGL_PROBE_LOG}" >&2 || true
    exit 4
  fi
elif [ "${HABITAT_GPU_MODE}" = "mesa" ]; then
  if ! probe_mesa; then
    echo "FATAL: HABITAT_GPU_MODE=mesa but the Mesa EGL render probe failed (vendor file '${MESA_JSON:-<none>}');" \
      "see ${EGL_PROBE_LOG}" >&2
    tail -n 60 "${EGL_PROBE_LOG}" >&2 || true
    exit 4
  fi
fi
if [ "${HABITAT_GPU_MODE}" = "index" ]; then
  for w in $(seq 0 $((EVAL_WORKERS - 1))); do
    is_uint "${GPU_IDX[$w]:-}" || { echo "FATAL: HABITAT_GPU_MODE=index but GPU_LIST[$w]=${GPU_LIST[$w]} has no integer index" >&2; exit 4; }
  done
fi
echo "[egl] HABITAT_GPU_MODE=${HABITAT_GPU_MODE} scan_ids=${HAB_SCAN_IDS[*]:-} magnum_devices=${HAB_EGL_DEVS[*]:-}" \
  "mesa_json=${MESA_JSON:-} lp_num_threads=${LP_NUM_THREADS:-<unset>}"
case "${HABITAT_GPU_MODE}" in
  scan) [ "${#HAB_SCAN_IDS[@]}" -ge "${EVAL_WORKERS}" ] \
          || echo "WARNING: ${#HAB_SCAN_IDS[@]} rendering EGL id(s) for ${EVAL_WORKERS} workers; shards share EGL devices" >&2 ;;
  default|mesa) echo "WARNING: Habitat renders on the ${HABITAT_GPU_MODE} EGL device (gpu_device_id=-1), not a CUDA-matched" \
                  "GPU; the policy workers still run on ${GPU_LIST[*]}" >&2 ;;
esac
grep -h EGL_PROBE_OK "${EGL_PROBE_LOG}" 2>/dev/null || true

# 3c. GCS_BUNDLE_URI=gs://.../<run>/best_bundle_pointer.json (written by train_nav_vla.py --gcs-best-dst after every
# complete immutable snapshot): resolve it to its best_snapshots/step_<N> prefix and pin the weights + READY sha256 it
# names; step 5b then refuses any staged bundle whose READY marker or files disagree.
EXPECT_WEIGHTS_SHA256=""
EXPECT_READY_SHA256=""
EXPECT_STEP=""
EXPECT_WEIGHTS_FILE=""
if [[ "${GCS_BUNDLE_URI}" == */best_bundle_pointer.json ]]; then
  PTR_RUN_PREFIX="${GCS_BUNDLE_URI%/best_bundle_pointer.json}"
  PTR_LOCAL="${LOG_DIR}/best_bundle_pointer.json"
  gcloud storage cp "${GCS_BUNDLE_URI}" "${PTR_LOCAL}" \
    || { echo "FATAL: cannot download ${GCS_BUNDLE_URI}" >&2; exit 4; }
  # Strict scope: the snapshot must be <same run prefix>/best_snapshots/step_<N>[_<uid>] (no '..', no other run), with
  # a non-negative int step equal to <N>, a plain weights filename and 64-hex weights + READY sha256.
  PTR_FIELDS="$(LD_LIBRARY_PATH="${HAB_LD}" "${HAB_PY}" -I -B - "${PTR_LOCAL}" "${PTR_RUN_PREFIX}" <<'PYP'
import json, re, sys
p = json.load(open(sys.argv[1], encoding="utf-8"))
run = sys.argv[2].rstrip("/")
if not isinstance(p, dict):
    sys.exit(f"invalid best_bundle_pointer.json: not a JSON object: {p!r}")
uri = str(p.get("gcs_uri") or "").rstrip("/")
st, wf, w, r = p.get("step"), p.get("weights_file"), p.get("weights_sha256"), p.get("ready_sha256")
bad = []
if p.get("status") != "READY":
    bad.append(f"status={p.get('status')!r}")
if ".." in uri.split("/") or ".." in uri or ".." in run.split("/"):
    bad.append("'..' in gcs_uri")
m = re.fullmatch(re.escape(run) + r"/best_snapshots/step_([0-9]+)(_[A-Za-z0-9]+)?", uri)
if m is None:
    bad.append(f"gcs_uri {uri!r} is not {run}/best_snapshots/step_<N>[_<uid>] (cross-run or malformed)")
if not (isinstance(st, int) and not isinstance(st, bool) and st >= 0):
    bad.append(f"step={st!r} (need an int >= 0)")
elif m is not None and int(m.group(1)) != st:
    bad.append(f"step={st} != gcs_uri step_{m.group(1)}")
if not (isinstance(wf, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", wf) and ".." not in wf):
    bad.append(f"weights_file={wf!r} (need a plain relative filename)")
for k, h in (("weights_sha256", w), ("ready_sha256", r)):
    if not (isinstance(h, str) and re.fullmatch(r"[0-9a-f]{64}", h)):
        bad.append(f"{k}={h!r}")
for k, v in (("gcs_uri", uri), ("weights_file", wf), ("weights_sha256", w), ("ready_sha256", r)):
    if isinstance(v, str) and ("\n" in v or "\r" in v):
        bad.append(f"{k} contains a newline")
if bad:
    sys.exit(f"invalid best_bundle_pointer.json ({'; '.join(bad)}): {p}")
# One field per line (a URI with spaces can never shift the pinned hashes); the shell reads them line by line.
print("\n".join((uri, str(st), wf, w, r)))
PYP
)" || { echo "FATAL: ${GCS_BUNDLE_URI} is not a valid READY pointer" >&2; exit 4; }
  [ "$(printf '%s\n' "${PTR_FIELDS}" | wc -l)" -eq 5 ] \
    || { echo "FATAL: pointer resolver must emit exactly 5 lines (gcs_uri, step, weights_file, weights_sha256, ready_sha256)" >&2; exit 4; }
  { IFS= read -r GCS_BUNDLE_URI; IFS= read -r EXPECT_STEP; IFS= read -r EXPECT_WEIGHTS_FILE
    IFS= read -r EXPECT_WEIGHTS_SHA256; IFS= read -r EXPECT_READY_SHA256; } <<<"${PTR_FIELDS}"
  echo "[bundle] pointer -> ${GCS_BUNDLE_URI} (step ${EXPECT_STEP}, ${EXPECT_WEIGHTS_FILE} sha256 ${EXPECT_WEIGHTS_SHA256})"
fi
# 3d. Best-bundle admission: a pointer, a best snapshot, a `best_bundle` prefix or a local best bundle is evaluated only
# with a READY BEST_BUNDLE_READY.json that verifies in step 5b (exit 3 otherwise, before any worker starts), so a
# snapshot whose upload stopped before its READY marker never reaches the workers. Plain final_bundle is unaffected.
REQUIRE_BEST_BUNDLE_READY="${REQUIRE_BEST_BUNDLE_READY:-0}"
case "${REQUIRE_BEST_BUNDLE_READY}" in 0|1) ;; *) echo "FATAL: REQUIRE_BEST_BUNDLE_READY must be 0 or 1" >&2; exit 2 ;; esac
REQUIRE_WHY=""
if [ -n "${EXPECT_READY_SHA256}" ]; then REQUIRE_BEST_BUNDLE_READY=1; REQUIRE_WHY="pointer"; fi
case "${GCS_BUNDLE_URI%/}" in
  */best_snapshots/*|*/best_snapshots|*/best_bundle) REQUIRE_BEST_BUNDLE_READY=1; REQUIRE_WHY="${REQUIRE_WHY:-gcs best uri}" ;;
esac
if [ -n "${LOCAL_BUNDLE_DIR}" ]; then
  # A root symlink (or `.../best_bundle/.`, `alias -> best_bundle`) must never dodge admission: refuse a symlinked root,
  # then classify BOTH the normalized path and its realpath, and stage only from the realpath.
  if [[ -L "${LOCAL_BUNDLE_DIR%/}" ]]; then
    echo "FATAL: LOCAL_BUNDLE_DIR=${LOCAL_BUNDLE_DIR} is a symlink; pass the real bundle directory" >&2
    exit 3
  fi
  _lb_paths="$(LD_LIBRARY_PATH="${HAB_LD}" "${HAB_PY}" -I -B -c '
import os, sys
raw = sys.argv[1]
norm, real = os.path.normpath(raw), os.path.realpath(raw)
if any(c in v for v in (raw, norm, real) for c in "\n\r"):
    sys.exit("LOCAL_BUNDLE_DIR contains a newline")
if os.path.islink(norm):
    sys.exit(f"LOCAL_BUNDLE_DIR {raw!r} normalizes to the symlink {norm!r}")
print(norm)
print(real)
' "${LOCAL_BUNDLE_DIR}")" || { echo "FATAL: cannot canonicalize LOCAL_BUNDLE_DIR=${LOCAL_BUNDLE_DIR} (symlinked root?)" >&2; exit 3; }
  { IFS= read -r _lb_norm; IFS= read -r _lb_real; } <<<"${_lb_paths}"
  [ -n "${_lb_norm}" ] && [ -n "${_lb_real}" ] || { echo "FATAL: cannot canonicalize LOCAL_BUNDLE_DIR=${LOCAL_BUNDLE_DIR}" >&2; exit 3; }
  for _lb in "${_lb_norm}" "${_lb_real}"; do
    if [ "$(basename "${_lb}")" = "best_bundle" ] || [ "$(basename "$(dirname "${_lb}")")" = "best_snapshots" ] \
       || [ -f "${_lb}/BEST_BUNDLE_READY.json" ]; then
      REQUIRE_BEST_BUNDLE_READY=1; REQUIRE_WHY="${REQUIRE_WHY:-local best bundle}"
    fi
  done
  [ "${_lb_real}" = "${LOCAL_BUNDLE_DIR}" ] || echo "[bundle] LOCAL_BUNDLE_DIR ${LOCAL_BUNDLE_DIR} -> canonical ${_lb_real}"
  LOCAL_BUNDLE_DIR="${_lb_real}"
fi
echo "[bundle] REQUIRE_BEST_BUNDLE_READY=${REQUIRE_BEST_BUNDLE_READY}${REQUIRE_WHY:+ (${REQUIRE_WHY})}"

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

# 4c. nav_v5 parity check: stage the training shards (index.json + DONE.json index hash verified)
PARITY_SHARD_DIR=""
if [ "${PARITY_CHECK}" = "1" ]; then
  PARITY_SHARD_DIR="${STAGE_ROOT}/r2rce_train_10pct_s0"
  echo "[$(date -u +%FT%TZ)] [parity] staging training shards ${SHARDS_GCS_URI}"
  mkdir -p "${PARITY_SHARD_DIR}"
  gcloud storage cp "${SHARDS_GCS_URI}" "${STAGE_ROOT}/dl/parity_shards.tar.zst" || { echo "FATAL: download failed ${SHARDS_GCS_URI}" >&2; exit 4; }
  extract_zst_tar "${STAGE_ROOT}/dl/parity_shards.tar.zst" "${PARITY_SHARD_DIR}"
  LD_LIBRARY_PATH="${HAB_LD}" "${HAB_PY}" -I -B - "${PARITY_SHARD_DIR}" <<'PYSH' || { echo "FATAL: parity shards incomplete" >&2; exit 4; }
import hashlib, json, sys
from pathlib import Path
d = Path(sys.argv[1])
done = json.loads((d / "DONE.json").read_text())
got = hashlib.sha256((d / "index.json").read_bytes()).hexdigest()
assert done.get("status") == "DONE" and done.get("index_sha256") == got, (done.get("index_sha256"), got)
print(f"[parity] shards OK: {done.get('num_episodes')} episodes, index sha256 {got}")
PYSH
fi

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
  # Never evaluate the live (possibly still-training) directory: copy it into a job-private snapshot, verify THAT copy
  # in step 5b and pass only the copy to the workers. A concurrent re-export either tears the copy (hash mismatch,
  # exit 3 before any worker) or lands after it and cannot reach the already-staged workers.
  [ -d "${LOCAL_BUNDLE_DIR}" ] || { echo "FATAL: LOCAL_BUNDLE_DIR=${LOCAL_BUNDLE_DIR} is not a directory" >&2; exit 3; }
  # Always a fresh mktemp dir: two launches sharing WORK_ROOT can never race onto the same snapshot.
  BUNDLE_DIR="$(mktemp -d "${WORK_ROOT}/local_bundle_snapshot.XXXXXX")" \
    || { echo "FATAL: cannot create a job-private snapshot dir under ${WORK_ROOT}" >&2; exit 3; }
  echo "[$(date -u +%FT%TZ)] [stage] copying LOCAL_BUNDLE_DIR ${LOCAL_BUNDLE_DIR} -> job-private snapshot ${BUNDLE_DIR}"
  cp -a --no-dereference "${LOCAL_BUNDLE_DIR%/}/." "${BUNDLE_DIR}/" \
    || { echo "FATAL: copying LOCAL_BUNDLE_DIR into the job-private snapshot failed (bundle changed while copying?)" >&2; exit 3; }
  if [ -n "$(find "${BUNDLE_DIR}" -type l -print -quit)" ]; then
    echo "FATAL: LOCAL_BUNDLE_DIR holds a symlink ($(find "${BUNDLE_DIR}" -type l -print -quit)); the job-private snapshot must be self-contained" >&2
    exit 3
  fi
  echo "[stage] local bundle snapshot bytes $(tree_bytes "${BUNDLE_DIR}")"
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
# 5b. A best bundle (BEST_BUNDLE_READY.json present, or resolved from a pointer) is evaluated only when its marker says
# READY, the staged files are exactly the recursively listed set (tokenizer/ and lm_config/ included), and every sha256
# matches (and, from a pointer, the weights + READY sha256 match the pointer). Runs BEFORE any eval worker starts, so a
# torn or mixed-step checkpoint is never evaluated.
if [ "${REQUIRE_BEST_BUNDLE_READY}" = "1" ] || [ -f "${BUNDLE_DIR}/BEST_BUNDLE_READY.json" ]; then
  LD_LIBRARY_PATH="${HAB_LD}" "${HAB_PY}" -I -B - "${BUNDLE_DIR}" "${EXPECT_WEIGHTS_SHA256}" "${EXPECT_READY_SHA256}" \
      "${EXPECT_STEP}" "${EXPECT_WEIGHTS_FILE}" <<'PYR' \
    || { echo "FATAL: staged bundle failed its BEST_BUNDLE_READY.json check; refusing to evaluate it" >&2; exit 3; }
import hashlib, json, sys
from pathlib import Path
b, want_w, want_r, want_step, want_wf = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
mp = b / "BEST_BUNDLE_READY.json"
if not mp.is_file():
    sys.exit(f"best_bundle: {mp} is missing (a best bundle / snapshot without its READY marker is never evaluated)")
raw = mp.read_bytes()
m = json.loads(raw.decode("utf-8"))
if m.get("status") != "READY":
    sys.exit(f"best_bundle: status={m.get('status')!r} (interrupted export or upload)")
if m.get("hash_scope") != "recursive":
    sys.exit(f"best_bundle: hash_scope={m.get('hash_scope')!r} (need recursive hashes)")
if want_r and hashlib.sha256(raw).hexdigest() != want_r:
    sys.exit("best_bundle: READY marker sha256 != best_bundle_pointer.json ready_sha256")
files = dict(m.get("files_sha256") or {})
if files.get(str(m.get("weights_file"))) != str(m.get("weights_sha256")):
    sys.exit("best_bundle: weights_sha256 disagrees with files_sha256")
if want_w and str(m.get("weights_sha256")) != want_w:
    sys.exit("best_bundle: READY weights_sha256 != best_bundle_pointer.json weights_sha256")
if want_step and not (isinstance(m.get("step"), int) and not isinstance(m.get("step"), bool) and m["step"] == int(want_step)):
    sys.exit(f"best_bundle: READY step={m.get('step')!r} != best_bundle_pointer.json step={want_step}")
if want_wf and m.get("weights_file") != want_wf:
    sys.exit(f"best_bundle: READY weights_file={m.get('weights_file')!r} != best_bundle_pointer.json weights_file={want_wf!r}")
links = sorted(p.relative_to(b).as_posix() for p in b.rglob("*") if p.is_symlink())
if links:
    sys.exit(f"best_bundle: symlinks are not allowed in a verified bundle: {links[:10]}")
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
print(f"[bundle] BEST_BUNDLE_READY verified: step={m.get('step')} {m['weights_file']} sha256={m['weights_sha256']} ({len(files)} files)")
PYR
fi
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
[ -n "${STOP_THRESHOLD}" ] && EXTRA_FLAGS+=(--stop-threshold "${STOP_THRESHOLD}")
[ -n "${STOP_REM_DIST_M}" ] && EXTRA_FLAGS+=(--stop-rem-dist-m "${STOP_REM_DIST_M}")
[ -n "${STOP_DECISION_MODE}" ] && EXTRA_FLAGS+=(--stop-decision-mode "${STOP_DECISION_MODE}")
EXTRA_FLAGS+=(--frame-pipeline "$([ "${FRAME_PIPELINE}" = "train" ] && echo train_512_pil_bilinear_jpeg90 || echo native)")
[ -n "${PARITY_SHARD_DIR}" ] && EXTRA_FLAGS+=(--parity-shard-dir "${PARITY_SHARD_DIR}" --parity-episodes "${PARITY_EPISODES}")
COLLECT_DIR=""
if [ "${COLLECT_ONPOLICY}" = "1" ]; then
  COLLECT_DIR="${OUT_DIR}/onpolicy_shard"
  mkdir -p "${COLLECT_DIR}"
  EXTRA_FLAGS+=(--collect-onpolicy-dir "${COLLECT_DIR}")
fi
MERGE_FLAGS=()
if [ "${TRACE_STOP_CURVE}" = "1" ]; then
  EXTRA_FLAGS+=(--trace-stop-curve)
  MERGE_FLAGS+=(--trace-stop-curve)
fi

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
  # Habitat process env per HABITAT_GPU_MODE (step 3b); the policy worker always gets CUDA_VISIBLE_DEVICES=${GPU}.
  HAB_PP_PREFIX=""
  case "${HABITAT_GPU_MODE}" in
    index) HAB_GPU_ID="${GPU_IDX[$w]}"; HAB_ENV_ARGS=("CUDA_VISIBLE_DEVICES=${GPU}") ;;
    cvd) HAB_GPU_ID=0; HAB_ENV_ARGS=("CUDA_VISIBLE_DEVICES=${GPU}") ;;
    scan) HAB_GPU_ID="${HAB_SCAN_IDS[$((w % ${#HAB_SCAN_IDS[@]}))]}"; HAB_ENV_ARGS=(-u CUDA_VISIBLE_DEVICES) ;;
    default)
      HAB_GPU_ID=-1; HAB_ENV_ARGS=(-u CUDA_VISIBLE_DEVICES)
      if [ "${#HAB_EGL_DEVS[@]}" -gt 0 ]; then HAB_ENV_ARGS+=("MAGNUM_DEVICE=${HAB_EGL_DEVS[$((w % ${#HAB_EGL_DEVS[@]}))]}"); fi ;;
    mesa) HAB_GPU_ID=-1; HAB_PP_PREFIX="${NUMBA_STUB_DIR}"
          HAB_ENV_ARGS=(-u CUDA_VISIBLE_DEVICES "__EGL_VENDOR_LIBRARY_FILENAMES=${MESA_JSON}" LIBGL_ALWAYS_SOFTWARE=1
                        "LP_NUM_THREADS=${LP_NUM_THREADS}") ;;
  esac
  READY="${OUT_DIR}/w${w}.ready"
  echo "[$(date -u +%FT%TZ)] [launch] w${w} CUDA_VISIBLE_DEVICES=${GPU} habitat_gpu_device_id=${HAB_GPU_ID}" \
    "habitat_mode=${HABITAT_GPU_MODE} habitat_env=[${HAB_ENV_ARGS[*]}] worker_cuda_visible_devices=${GPU}" \
    "habitat_pythonpath_prefix=${HAB_PP_PREFIX:-<none>}"
  # `exec` inside the subshell: $! is the eval_nav_closed_loop.py PID itself, so stop_eval_workers' SIGTERM reaches
  # Python (SystemExit 143 -> closes Habitat and reaps nav_policy_worker.py) instead of an intermediate bash.
  ( exec env "${HAB_ENV_ARGS[@]}" LD_LIBRARY_PATH="${HAB_LD}" NAVRUN_ROOT="${NAVRUN_ROOT}" \
      PYTHONPATH="${HAB_PP_PREFIX:+${HAB_PP_PREFIX}:}${NAVRUN_ROOT}:${CODE_DIR}" "${HAB_PY}" -B "${CODE_DIR}/eval_nav_closed_loop.py" \
      "${BUNDLE_FLAG[@]}" "${EXTRA_FLAGS[@]}" \
      --split-key "${SPLIT}" --split-manifest "${SPLIT_MANIFEST}" --out-dir "${OUT_DIR}" \
      --max-episodes "${MAX_EPISODES}" --max-steps "${MAX_STEPS}" --image-size "${IMAGE_SIZE}" \
      --hfov-deg "${HFOV_DEG}" --temperature "${TEMPERATURE}" \
      --worker-python "${PYTHON_BIN}" --worker-pythonpath "${WORKER_PP}" --navrun-root "${NAVRUN_ROOT}" \
      --shm-dir "${SHM_DIR}" --ready-marker-file "${READY}" \
      --worker-idx "${w}" --num-workers "${EVAL_WORKERS}" --habitat-gpu-device-id "${HAB_GPU_ID}" \
      --worker-cuda-visible-devices "${GPU}" --habitat-gpu-mode "${HABITAT_GPU_MODE}" \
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

# 7b. nav_v5 on-policy collection: no merge; verify the shard and upload it (COLLECT_COMPLETE last).
if [ "${COLLECT_ONPOLICY}" = "1" ]; then
  hab_py - "${COLLECT_DIR}" "${OUT_DIR}/w0_meta.json" <<'PYC' || { echo "FATAL: collected shard failed its checks" >&2; exit 8; }
import hashlib, json, sys
from pathlib import Path
import nav_v5_onpolicy as v5
d = Path(sys.argv[1]); meta = json.loads(Path(sys.argv[2]).read_text())
idx = json.loads((d / "index.json").read_text()); done = json.loads((d / "DONE.json").read_text())
assert meta.get("status") == "WORKER_COMPLETE" and meta.get("collect_onpolicy") is True, meta.get("status")
assert done["index_sha256"] == hashlib.sha256((d / "index.json").read_bytes()).hexdigest()
assert idx["num_episodes"] == len(meta["assigned_episode_ids"]) == len(done["files_sha256"]), (idx["num_episodes"], len(meta["assigned_episode_ids"]))
for rel, h in done["files_sha256"].items():
    assert hashlib.sha256((d / rel).read_bytes()).hexdigest() == h, rel
bad = [s for s in idx["scenes"] if v5.scene_key(s) not in {x.lower() for x in v5.TRAIN56_SCENES}]
assert not bad, bad
pc = meta.get("parity_check") or {}
assert pc.get("pass") is True, pc
print("[collect] shard OK", json.dumps({"episodes": idx["num_episodes"], "steps": idx["total_steps"], **idx["totals"]}))
PYC
  echo "[$(date -u +%FT%TZ)] GCS_UPLOAD_START ${GCS_DST}"
  gcloud storage cp -r "${COLLECT_DIR}" "${GCS_DST}/" || { echo "FATAL: shard upload failed" >&2; exit 9; }
  for f in w0_meta.json w0_episodes.jsonl w0_parity_check.json w0_parity_train.jsonl w0_parity_eval.jsonl; do
    [ -f "${OUT_DIR}/${f}" ] && { gcloud storage cp "${OUT_DIR}/${f}" "${GCS_DST}/${f}" || { echo "FATAL: upload failed ${f}" >&2; exit 9; }; }
  done
  gcloud storage cp -r "${LOG_DIR}" "${GCS_DST}/" || echo "WARNING: log upload failed" >&2
  UPLOADED_FAIL_LOGS=1
  want_n=$(hab_py -c "import json; print(len(json.load(open('${COLLECT_DIR}/DONE.json'))['files_sha256']))")
  got_n=$(gcloud storage ls "${GCS_DST}/onpolicy_shard/episodes/" 2>/dev/null | grep -c '\.npz$' || true)
  [ "${got_n}" = "${want_n}" ] || { echo "FATAL: post-upload check: ${got_n} remote npz != ${want_n}" >&2; exit 9; }
  printf '{"status": "COLLECT_COMPLETE", "episodes": %s, "utc": "%s"}\n' "${want_n}" "$(date -u +%FT%TZ)" > "${OUT_DIR}/COLLECT_COMPLETE"
  gcloud storage cp "${OUT_DIR}/COLLECT_COMPLETE" "${GCS_DST}/COLLECT_COMPLETE" || { echo "FATAL: upload failed COLLECT_COMPLETE" >&2; exit 9; }
  echo "[$(date -u +%FT%TZ)] GCS_UPLOAD_DONE ${GCS_DST} (collect: ${want_n} episodes, COLLECT_COMPLETE)"
  exit 0
fi

# 8. Fail-closed merge: completeness + zero duplicates + pooled CIs/latency
hab_py "${CODE_DIR}/eval_nav_closed_loop.py" --merge-only --num-workers "${EVAL_WORKERS}" \
  --split-key "${SPLIT}" --split-manifest "${SPLIT_MANIFEST}" --max-episodes "${MAX_EPISODES}" \
  ${MERGE_FLAGS[@]+"${MERGE_FLAGS[@]}"} \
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
for w in $(seq 0 $((EVAL_WORKERS - 1))); do  # nav_v5 parity-check records (present when PARITY_CHECK=1)
  for f in "w${w}_parity_check.json" "w${w}_parity_train.jsonl" "w${w}_parity_eval.jsonl"; do
    [ -f "${OUT_DIR}/${f}" ] && { gcloud storage cp "${OUT_DIR}/${f}" "${GCS_DST}/${f}" || echo "WARNING: upload failed ${f}" >&2; }
  done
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
