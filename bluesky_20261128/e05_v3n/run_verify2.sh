#!/bin/bash
# E05 v3n stratified verification launcher (trinity-2-28). Never prints the key.
cd /scratch/jjyeung/orch_home_distill/e05_v3n || exit 1
export PYTHONDONTWRITEBYTECODE=1
export GEMINI_USAGE_LOG=/scratch/jjyeung/orch_home_distill/e05_v3n/usage.trinity-2-28.jsonl
RUN_DIR=${RUN_DIR:-run2}
exec /scratch/jjyeung/envs/p1cpu/bin/python -B verify_v3n2.py --cands-dir "${CANDS:-mine_c24b}" --chiral-cands-dir "${CHIRAL:-mine_chiral_b}" \
  --dev-twins dev_twins_30_scenes.txt --run-dir "$RUN_DIR" --workers "${WORKERS:-96}" --timeout "${TIMEOUT:-120}" \
  --second-model "${SECOND_MODEL:-gemini-4-neon}" --per-family-inflight 40 --overshoot 8 >> "$RUN_DIR/verify.log" 2>&1
