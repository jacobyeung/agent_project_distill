#!/usr/bin/env bash
# Compose dry.sh (never submits) and submit.sh (submits once) for `ssh orchard 'bash -s' < <script>`.
# Same structure as logs/s3_v11_final_eval6_lane (env head + repo orchard_submit_gcs.sh helper via heredoc).
set -euo pipefail
cd "$(dirname "$0")"
H=orchard_submit_gcs.helper.sh
ENVF='echo "== env"; env | grep -E "^(GCS_|EXPECTED_|EVAL_|NUM_|MAX_NEW|BENCHMARKS=|RUN_ID=|ORCH_|SBATCH_EXTRA=|INPUT_BUILDER=)" | sort'
{
  cat env_head.sh; echo "${ENVF}"
  echo "echo \"== dry\"; ORCH_SUBMIT_DRY_RUN=1 bash -s eval_qa <<'HELPER_EOF' | head -3"
  cat "${H}"; echo HELPER_EOF
  echo 'echo "== test-only"; sbatch --test-only -A mt01 -p general -q general_qos --nodes=1 --ntasks=1 --gpus-per-node=1 -c 16 --mem=256G --time=01:00:00 --no-requeue --wrap true 2>&1'
  echo 'echo "== squeue (read only)"; squeue -u jjyeung -h -o "%i %j %P %q %T %l %b %R"'
} > dry.sh
{
  cat env_head.sh; echo "${ENVF}"
  echo "echo \"== submit\"; bash -s eval_qa <<'HELPER_EOF'"
  cat "${H}"; echo HELPER_EOF
  echo 'echo "== squeue"; squeue -u jjyeung -h -o "%i %j %P %q %T %l %b %R"'
} > submit.sh
sha256sum dry.sh submit.sh
