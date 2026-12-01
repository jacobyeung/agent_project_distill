#!/usr/bin/env bash
# Lane spatial_v2_v11/nav_v5_trace_prep: builds logs/nav_v5_trace/<name>/{env.sh,dry.sh,submit.sh} for ONE train_cal_dev
# STOP-trace job of the fine-tuned step-300 bundle, through the unchanged, sha-pinned submit helper
# (spatial_v2/orchard_submit_gcs.sh) and the nav_v5t code tar. Copy of the `trace` branch of logs/nav_v5/make_job_v5.sh
# with: the v5t tar (parity move-agreement bar 0.92, trace-mode blank-frame rule), PARITY_EPISODES=4, a partition
# argument, and a gate line at the top of dry.sh / submit.sh: they run only when stage/nav_v5_trace/go.sh has checked
# the fine-tune's completion marker and prepends the gate token (submit.sh needs the token for the fine-tune's own
# marker; dry.sh accepts any passed gate, so the dry run can be shown against an existing marker).
# Never submits by itself. No deletion; writes only under logs/nav_v5_trace/<name>/.
# Usage: make_trace_job.sh <name> <slice a:b> <general|preempt>
set -euo pipefail
NAME="$1"; SL="$2"; PART="$3"
L=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_v5_trace
D=${L}/${NAME}
HELPER=/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
HELPER_SHA=fd431f55c9853ae6a0d15c52734733cb9dd8bbde9d92c4d735f187f102cc23f9
CODE_TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_v5_trace/code/nav_e2e_code_v5t2_trace.tar.zst
FT_PREFIX=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v5test_onpolicy_s17_k300
BUNDLE=${FT_PREFIX}/final_bundle
MARKER=${FT_PREFIX}/TRAIN_COMPLETE
TRACE_BASE=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/diag_N0_v5test_caldev_trace
[ "$(sha256sum "$HELPER" | awk '{print $1}')" = "$HELPER_SHA" ] || { echo "helper sha changed" >&2; exit 1; }
grep -q '^HELPER_EOF$' "$HELPER" && { echo "helper contains the heredoc terminator" >&2; exit 1; }
case "${NAME}" in *[!A-Za-z0-9_]*|'') echo "bad name" >&2; exit 2;; esac
[[ "${SL}" =~ ^[0-9]+:[0-9]+$ ]] || { echo "slice must be a:b" >&2; exit 2; }
case "${PART}" in
  general) PQ="-p general -q general_qos" ;;
  preempt) PQ="-p preempt -q preempt_qos" ;;
  *) echo "partition must be general or preempt" >&2; exit 2 ;;
esac
mkdir -p "$D"
UNSET="for v in \$(compgen -v | grep -E '^(GCS_|HF_|EXPECTED_|EVAL_|SPLIT\$|SPLIT_MANIFEST\$|TRACE_STOP_CURVE\$|HABITAT_|LP_NUM_THREADS\$|MAX_EPISODES\$|MAX_STEPS\$|IMAGE_SIZE\$|HFOV_DEG\$|TEMPERATURE\$|FAST_DELTANET_BACKEND\$|ACTION_EXIT_LAYER\$|STOP_|PROBE_|READY_TIMEOUT_S\$|MIN_TMP_GIB\$|REQUIRE_BEST_BUNDLE_READY\$|LOCAL_|MESA_|CODE_|WORK_ROOT\$|ENV_BIN\$|PYTHON_BIN\$|PYTHONPATH\$|SHM_DIR\$|OMP_NUM_THREADS\$|RUN_ID\$|ORCH_|SBATCH_EXTRA\$|CUDA_VISIBLE_DEVICES\$|NAV_|COLLECT_ONPOLICY\$|FRAME_PIPELINE\$|PARITY_|SHARDS_GCS_URI\$|INIT_NAV_|ONPOLICY_|ARM\$|STEPS\$|SEED\$|WARMUP_STEPS\$|BATCH_SIZE\$|GRAD_ACCUM\$|LM_LR\$|HEAD_LR\$|VAL_|RECOVERY_|BALANCED_|EXCLUDE_SCENES\$|USE_REM_DIST_HEAD\$|REM_DIST_WEIGHT\$|SHARDING\$|NGPUS\$|SKIP_GCS_UPLOAD\$|NUM_WORKERS\$)'); do unset \"\$v\"; done"
{
  echo 'set -euo pipefail'
  echo "${UNSET}"
  echo "export GCS_CODE_TAR=${CODE_TAR} \\"
  echo "  GCS_BUNDLE_URI=${BUNDLE} \\"
  echo "  SPLIT=train_cal_dev TRACE_STOP_CURVE=1 MAX_STEPS=200 FRAME_PIPELINE=train PARITY_CHECK=1 PARITY_EPISODES=4 NAV_EPISODE_SLICE=${SL} MAX_EPISODES=0 \\"
  echo "  HABITAT_GPU_MODE=mesa LP_NUM_THREADS=8 EVAL_WORKERS=1 TEMPERATURE=0 \\"
  echo "  RUN_ID=${NAME} GCS_DST=${TRACE_BASE}/${NAME} \\"
  echo "  GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/${NAME} \\"
  echo "  SBATCH_EXTRA=\"-J a15_${NAME} -A mt01 ${PQ} --gpus-per-node=1 -c 16 --mem=128G --time=00:58:00 --no-requeue\""
} >"$D/env.sh"
for s in dry submit; do
  {
    if [ "$s" = submit ]; then
      echo "[ \"\${T300GATE:-}\" = \"GATE_PASSED ${MARKER}\" ] || { echo \"REFUSED: fine-tune completion marker not checked (${MARKER}); run stage/nav_v5_trace/go.sh ${NAME} submit\" >&2; exit 3; }"
    else
      echo "case \"\${T300GATE:-}\" in \"GATE_PASSED gs://\"*) ;; *) echo \"REFUSED: completion-marker gate not run; use stage/nav_v5_trace/go.sh ${NAME} dry\" >&2; exit 3;; esac"
    fi
    cat "$D/env.sh"
    if [ "$s" = dry ]; then echo 'export ORCH_SUBMIT_DRY_RUN=1'; else echo 'unset ORCH_SUBMIT_DRY_RUN'; fi
    echo "bash -s eval_nav <<'HELPER_EOF'   # orchard_submit_gcs.sh ${HELPER_SHA}"
    cat "$HELPER"
    echo 'HELPER_EOF'
  } >"$D/$s.sh"
done
bash -n "$D/dry.sh" && bash -n "$D/submit.sh" && echo "bash -n OK"
for s in dry submit; do
  awk '/^bash -s eval_nav <<.HELPER_EOF/{f=1; next} /^HELPER_EOF$/{f=0} f' "$D/$s.sh" | sha256sum | awk -v s="$s" '{print s " embedded helper sha " $1}'
done
sha256sum "$D/env.sh" "$D/dry.sh" "$D/submit.sh"
