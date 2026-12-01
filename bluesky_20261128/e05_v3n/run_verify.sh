#!/bin/bash
# E05 v3n verification launcher (trinity-2-28). Never prints the key.
cd /scratch/jjyeung/orch_home_distill/e05_v3n || exit 1
export PYTHONDONTWRITEBYTECODE=1
export GEMINI_USAGE_LOG=/scratch/jjyeung/orch_home_distill/e05_v3n/usage.trinity-2-28.jsonl
if [ -z "${GOOGLE_API_KEY:-}" ]; then set -a; . /home/jjyeung/agent_project/.env >/dev/null 2>&1; set +a; fi
RUN_DIR=${RUN_DIR:-run1}
mkdir -p "$RUN_DIR"
exec /scratch/jjyeung/envs/p1cpu/bin/python -B verify_v3n.py --cands-dir mine_c24 --run-dir "$RUN_DIR" --workers "${WORKERS:-16}" --timeout "${TIMEOUT:-90}" --second-model "${SECOND_MODEL:-gemini-4-carbon}" --full-pool-families "${FULL_POOL:-}" >> "$RUN_DIR/verify.log" 2>&1
