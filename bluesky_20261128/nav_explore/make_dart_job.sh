#!/usr/bin/env bash
# Lane spatial_v2_v11/nav_explore_1201: one DART-style (policy-free) collection job on the v5 collection split, with the
# v6b tar (= v5b + this lane's patch), settings as the v5 lane's collection jobs except NAVX_DART_EPS/NAVX_DART_POSTGOAL.
# Usage: make_dart_job.sh <name> <slice a:b> [eps] [postgoal] [time HH:MM:SS]
#   names starting bA_ are built ahead (this lane's dry_submit.sh refuses to submit them).
# Writes only under logs/nav_explore/<name>/. No deletion.
set -euo pipefail
NAME="$1"; SL="$2"; EPS="${3:-0.15}"; PG="${4:-25}"; TL="${5:-00:55:00}"
[[ "${SL}" =~ ^[0-9]+:[0-9]+$ ]] || { echo "slice must be a:b" >&2; exit 2; }
[[ "${EPS}" =~ ^0?\.[0-9]+$ ]] || { echo "eps must be in (0, 1)" >&2; exit 2; }
case "${TL}" in 00:[0-5][0-9]:00) ;; *) echo "time limit must be <= 00:59:00" >&2; exit 2;; esac
D=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore/${NAME}
HELPER=/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
HELPER_SHA=fd431f55c9853ae6a0d15c52734733cb9dd8bbde9d92c4d735f187f102cc23f9
CODE_TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/code/nav_e2e_code_v6b_histfix_dart.tar.zst
BUNDLE=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v4_10pct_s17_k2500/best_bundle
[ "$(sha256sum "$HELPER" | awk '{print $1}')" = "$HELPER_SHA" ] || { echo "helper sha changed" >&2; exit 1; }
grep -q '^HELPER_EOF$' "$HELPER" && { echo "helper contains the heredoc terminator" >&2; exit 1; }
mkdir -p "$D"
{
  echo 'set -euo pipefail'
  echo "for v in \$(compgen -v | grep -E '^(GCS_|HF_|EXPECTED_|EVAL_|SPLIT\$|SPLIT_MANIFEST\$|TRACE_STOP_CURVE\$|HABITAT_|LP_NUM_THREADS\$|MAX_EPISODES\$|MAX_STEPS\$|IMAGE_SIZE\$|HFOV_DEG\$|TEMPERATURE\$|STOP_|PROBE_|READY_TIMEOUT_S\$|MIN_TMP_GIB\$|REQUIRE_BEST_BUNDLE_READY\$|LOCAL_|MESA_|CODE_|WORK_ROOT\$|ENV_BIN\$|PYTHON_BIN\$|PYTHONPATH\$|SHM_DIR\$|OMP_NUM_THREADS\$|RUN_ID\$|ORCH_|SBATCH_EXTRA\$|CUDA_VISIBLE_DEVICES\$|NAV_|NAVX_|COLLECT_ONPOLICY\$|FRAME_PIPELINE\$|PARITY_)'); do unset \"\$v\"; done"
  echo "export GCS_CODE_TAR=${CODE_TAR} \\"
  echo "  GCS_BUNDLE_URI=${BUNDLE} \\"
  echo "  SPLIT=train_onpolicy_v5 COLLECT_ONPOLICY=1 MAX_STEPS=150 FRAME_PIPELINE=train PARITY_CHECK=1 PARITY_EPISODES=2 NAV_EPISODE_SLICE=${SL} MAX_EPISODES=0 \\"
  echo "  HABITAT_GPU_MODE=mesa LP_NUM_THREADS=8 EVAL_WORKERS=1 TEMPERATURE=0 \\"
  echo "  NAVX_DART_EPS=${EPS} NAVX_DART_POSTGOAL=${PG} \\"
  echo "  RUN_ID=${NAME} GCS_DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/dart_collect/${NAME} \\"
  echo "  GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/${NAME} \\"
  echo "  SBATCH_EXTRA=\"-J a15_navx_${NAME} -A mt01 -p preempt -q preempt_qos --gpus-per-node=1 -c 16 --mem=128G --time=${TL} --no-requeue\""
} >"$D/env.sh"
for s in dry submit; do
  {
    cat "$D/env.sh"
    if [ "$s" = dry ]; then echo 'export ORCH_SUBMIT_DRY_RUN=1'; else echo 'unset ORCH_SUBMIT_DRY_RUN'; fi
    echo "bash -s eval_nav <<'HELPER_EOF'   # orchard_submit_gcs.sh ${HELPER_SHA}"
    cat "$HELPER"
    echo 'HELPER_EOF'
  } >"$D/$s.sh"
done
bash -n "$D/dry.sh" && bash -n "$D/submit.sh" && echo "bash -n OK"
sha256sum "$D/submit.sh"
