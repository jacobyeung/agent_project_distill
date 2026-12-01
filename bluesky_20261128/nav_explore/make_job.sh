#!/usr/bin/env bash
# Lane spatial_v2_v11/nav_explore_1201: builds logs/nav_explore/<name>/{env.sh,dry.sh,submit.sh} for one 1-GPU `preempt`
# Orchard job through the unchanged submit helper (spatial_v2/orchard_submit_gcs.sh, sha-pinned) and eval launcher.
# Copy of logs/debug_nav_v4/make_job.sh with this lane's directory, job-name prefix and GCS prefixes.
# Usage: make_job.sh <name> <bundle_uri> <max_episodes> <time HH:MM:SS> <code_tar_uri> <gcs_dst> [replay 0|1] ["EXTRA=VAL ..."]
# Never submits by itself. Writes only under logs/nav_explore/<name>/. No deletion.
set -euo pipefail
NAME="$1"; BUNDLE="$2"; MAXEP="$3"; TLIM="$4"; CODE_TAR="$5"; DST="$6"; REPLAY="${7:-0}"; EXTRA="${8:-}"
D=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore/${NAME}
HELPER=/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
HELPER_SHA=fd431f55c9853ae6a0d15c52734733cb9dd8bbde9d92c4d735f187f102cc23f9
[ "$(sha256sum "$HELPER" | awk '{print $1}')" = "$HELPER_SHA" ] || { echo "helper sha changed" >&2; exit 1; }
grep -q '^HELPER_EOF$' "$HELPER" && { echo "helper contains the heredoc terminator" >&2; exit 1; }
case "${TLIM}" in 00:[0-5][0-9]:00) ;; *) echo "time limit must be <= 00:59:00" >&2; exit 2;; esac
case "${DST}" in gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/*|gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/diag_N0_v4_final_caldev_trace/diag_N0_v4_step1250_trainpipe_caldev_trace_t[23]) ;;
  *) echo "GCS_DST must be under this lane's prefix" >&2; exit 2;; esac
case "${BUNDLE}" in gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v4_10pct_s17_k2500/*) ;;
  *) echo "bundle must be an N0_v4 snapshot" >&2; exit 2;; esac
mkdir -p "$D"
RUN_ID="$(basename "${DST}")"
{
  echo 'set -euo pipefail'
  echo "for v in \$(compgen -v | grep -E '^(GCS_|HF_|EXPECTED_|EVAL_|SPLIT\$|SPLIT_MANIFEST\$|TRACE_STOP_CURVE\$|HABITAT_|LP_NUM_THREADS\$|MAX_EPISODES\$|MAX_STEPS\$|IMAGE_SIZE\$|HFOV_DEG\$|TEMPERATURE\$|FAST_DELTANET_BACKEND\$|ACTION_EXIT_LAYER\$|STOP_|PROBE_|READY_TIMEOUT_S\$|MIN_TMP_GIB\$|REQUIRE_BEST_BUNDLE_READY\$|LOCAL_|MESA_|CODE_|WORK_ROOT\$|ENV_BIN\$|PYTHON_BIN\$|PYTHONPATH\$|SHM_DIR\$|OMP_NUM_THREADS\$|RUN_ID\$|ORCH_|SBATCH_EXTRA\$|CUDA_VISIBLE_DEVICES\$|NAV_DEBUG_|NAVX_)'); do unset \"\$v\"; done"
  echo "export GCS_CODE_TAR=${CODE_TAR} \\"
  echo "  GCS_BUNDLE_URI=${BUNDLE} \\"
  echo "  GCS_EVAL_ASSETS_TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval_assets/r2rce_train_cal_dev_eval_assets.tar.zst \\"
  echo "  SPLIT=train_cal_dev TRACE_STOP_CURVE=1 HABITAT_GPU_MODE=mesa LP_NUM_THREADS=8 EVAL_WORKERS=1 MAX_EPISODES=${MAXEP} \\"
  echo "  RUN_ID=${RUN_ID} GCS_DST=${DST} \\"
  echo "  GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/${RUN_ID} \\"
  # PART=general (orchestrator notice 2026-12-01 11:12 ET): the same job body on general, one at a time, only after its
  # pending preempt twin is cancelled and sacct confirms it never started. Default preempt.
  case "${PART:-preempt}" in
    preempt) PQ="-p preempt -q preempt_qos";;
    general) PQ="-p general -q general_qos";;
    *) echo "PART must be preempt or general" >&2; exit 2;;
  esac
  echo "  SBATCH_EXTRA=\"-J a15_navx_${NAME} -A mt01 ${PQ} --gpus-per-node=1 -c 16 --mem=128G --time=${TLIM} --no-requeue\""
  if [ "${REPLAY}" = "1" ]; then
    # debug_replay_gt.py in the dbgreplay tars only uploads under .../debug_nav_v4/; this lane's tars use .../nav_explore/.
    case "${CODE_TAR}" in */debug_nav_v4/code/*) RP=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/debug_nav_v4/replay;;
      *) RP=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/replay;; esac
    echo "export NAV_DEBUG_REPLAY_GT=${RP} NAV_DEBUG_REPLAY_BUDGET_S=2160 NAV_DEBUG_TRAINPATH_TIMEOUT_S=780 NAV_DEBUG_BD_PER_SCENE=4"
  fi
  if [ -n "${EXTRA}" ]; then
    case "${EXTRA}" in *[\;\&\|\`\$\(\)]*) echo "EXTRA must be plain VAR=VAL words" >&2; exit 2;; esac
    echo "export ${EXTRA}"
  fi
} >"$D/env.sh"
{
  cat "$D/env.sh"
  echo 'export ORCH_SUBMIT_DRY_RUN=1'
  echo "bash -s eval_nav <<'HELPER_EOF'   # orchard_submit_gcs.sh ${HELPER_SHA}"
  cat "$HELPER"
  echo 'HELPER_EOF'
} >"$D/dry.sh"
{
  cat "$D/env.sh"
  echo 'unset ORCH_SUBMIT_DRY_RUN'
  echo "bash -s eval_nav <<'HELPER_EOF'   # orchard_submit_gcs.sh ${HELPER_SHA}"
  cat "$HELPER"
  echo 'HELPER_EOF'
} >"$D/submit.sh"
bash -n "$D/dry.sh" && bash -n "$D/submit.sh" && echo "bash -n OK"
for s in dry submit; do
  awk '/^bash -s eval_nav <<.HELPER_EOF/{f=1; next} /^HELPER_EOF$/{f=0} f' "$D/$s.sh" | sha256sum | awk -v s="$s" '{print s " embedded helper sha " $1}'
done
sha256sum "$D/env.sh" "$D/dry.sh" "$D/submit.sh"
