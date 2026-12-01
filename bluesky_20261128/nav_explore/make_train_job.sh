#!/usr/bin/env bash
# Lane spatial_v2_v11/nav_explore_1201: builds logs/nav_explore/<name>/{env.sh,dry.sh,submit.sh} for one BUILT-AHEAD
# 4-GPU fine-tune through the unchanged submit helper (spatial_v2/orchard_submit_gcs.sh, sha-pinned, mode train_nav).
# This lane never submits these: the orchestrator does, when the 4-GPU slot is free (dry runs only here).
# Usage: make_train_job.sh <name> <code_tar_uri> <run_id> "<extra VAR=VAL words>"
# Writes only under logs/nav_explore/<name>/. No deletion.
set -euo pipefail
NAME="$1"; CODE_TAR="$2"; RUN_ID="$3"; EXTRA="${4:-}"
D=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore/${NAME}
HELPER=/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh
HELPER_SHA=fd431f55c9853ae6a0d15c52734733cb9dd8bbde9d92c4d735f187f102cc23f9
[ "$(sha256sum "$HELPER" | awk '{print $1}')" = "$HELPER_SHA" ] || { echo "helper sha changed" >&2; exit 1; }
grep -q '^HELPER_EOF$' "$HELPER" && { echo "helper contains the heredoc terminator" >&2; exit 1; }
case "${CODE_TAR}" in gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/code/*) ;; *) echo "code tar must be this lane's" >&2; exit 2;; esac
case "${RUN_ID}" in nav_e2e_N0_v6*) ;; *) echo "RUN_ID must start nav_e2e_N0_v6" >&2; exit 2;; esac
case "${EXTRA}" in *[\;\&\|\`\$\(\)]*) echo "EXTRA must be plain VAR=VAL words" >&2; exit 2;; esac
mkdir -p "$D"
B=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v4_10pct_s17_k2500/best_bundle
{
  echo 'set -euo pipefail'
  echo "for v in \$(compgen -v | grep -E '^(GCS_|HF_|EXPECTED_|EVAL_|SPLIT\$|SPLIT_MANIFEST\$|TRACE_STOP_CURVE\$|HABITAT_|LP_NUM_THREADS\$|MAX_EPISODES\$|MAX_STEPS\$|IMAGE_SIZE\$|HFOV_DEG\$|TEMPERATURE\$|STOP_|PROBE_|READY_TIMEOUT_S\$|MIN_TMP_GIB\$|LOCAL_|MESA_|CODE_|WORK_ROOT\$|ENV_BIN\$|PYTHON_BIN\$|PYTHONPATH\$|SHM_DIR\$|OMP_NUM_THREADS\$|RUN_ID\$|ORCH_|SBATCH_EXTRA\$|CUDA_VISIBLE_DEVICES\$|NAV_|NAVX_|INIT_NAV_|ONPOLICY_|ARM\$|STEPS\$|SEED\$|WARMUP_STEPS\$|BATCH_SIZE\$|GRAD_ACCUM\$|LM_LR\$|HEAD_LR\$|VAL_|RECOVERY_|BALANCED_|EXCLUDE_SCENES\$|SHARDING\$|NGPUS\$|NUM_WORKERS\$|KEYFRAME_WEIGHT\$|HISTORY_)'); do unset \"\$v\"; done"
  echo "export GCS_CODE_TAR=${CODE_TAR} GCS_NAV_CODE_TAR=${CODE_TAR} \\"
  echo "  NAV_RECIPE=v4 ARM=N0 STEPS=300 SEED=17 WARMUP_STEPS=15 \\"
  echo "  INIT_NAV_BUNDLE_GCS=${B} INIT_NAV_BUNDLE_WEIGHTS_SHA256=7bf83fe6458b7e542e0155075b8049f25c57f746b81fcc25aa1e1ef6d39af0cb \\"
  echo "  RUN_ID=${RUN_ID} GCS_DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/${RUN_ID} \\"
  echo "  GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/${RUN_ID} \\"
  echo "  SBATCH_EXTRA=\"-J a15_navx_${NAME} -p advanced --qos=adv_4gpu_qos --gres=gpu:4 --cpus-per-task=64 --mem=512G --time=05:00:00 --no-requeue\""
  [ -n "${EXTRA}" ] && echo "export ${EXTRA}"
} >"$D/env.sh"
{
  cat "$D/env.sh"
  echo 'export ORCH_SUBMIT_DRY_RUN=1'
  echo "bash -s train_nav <<'HELPER_EOF'   # orchard_submit_gcs.sh ${HELPER_SHA}"
  cat "$HELPER"
  echo 'HELPER_EOF'
} >"$D/dry.sh"
{
  cat "$D/env.sh"
  echo 'unset ORCH_SUBMIT_DRY_RUN'
  echo "bash -s train_nav <<'HELPER_EOF'   # orchard_submit_gcs.sh ${HELPER_SHA}"
  cat "$HELPER"
  echo 'HELPER_EOF'
} >"$D/submit.sh"
bash -n "$D/dry.sh" && bash -n "$D/submit.sh" && echo "bash -n OK"
sha256sum "$D/env.sh" "$D/dry.sh" "$D/submit.sh"
