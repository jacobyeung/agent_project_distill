#!/bin/bash
# Waits for the verifier to exit, then assembles and runs T0; writes E05_V3N_DONE / E05_V3N_FAILED.
cd /scratch/jjyeung/orch_home_distill/e05_v3n || exit 1
export PYTHONDONTWRITEBYTECODE=1
RUN_DIR=${RUN_DIR:-run1}
S=$RUN_DIR/status.txt
PY=/scratch/jjyeung/envs/p1cpu/bin/python
ts() { date +%Y-%m-%dT%H:%M:%S%z; }
# Wait for VERIFY_DONE; operator restarts (verifier briefly absent) are tolerated; 15 min with no verifier = failure.
gone=0
until tail -3 "$S" | grep -q E05_V3N_VERIFY_DONE; do
  if pgrep -f "verify_v3n.py --cands-dir mine_c24 --run-dir $RUN_DIR" > /dev/null; then gone=0; else gone=$((gone+30)); fi
  if [ $gone -ge 900 ]; then echo "$(ts) verifier absent 15 min without VERIFY_DONE" >> "$S"; echo "$(ts) E05_V3N_FAILED" >> "$S"; exit 1; fi
  sleep 30
done
mkdir -p out
if ! $PY -B assemble_v3n.py --cands-dir mine_c24 --run-dir "$RUN_DIR" --out out/e05_v3n_all_verified.jsonl > out/assemble.log 2>&1; then
  echo "$(ts) ASSEMBLE failed (out/assemble.log)" >> "$S"; echo "$(ts) E05_V3N_FAILED" >> "$S"; exit 1; fi
echo "$(ts) ASSEMBLED $(sed -n 's/.*"sha256": "\(.*\)".*/\1/p' out/assemble_report.json | head -1) rows=$(wc -l < out/e05_v3n_all_verified.jsonl)" >> "$S"
$PY -B t0_v3n.py --data out/e05_v3n_all_verified.jsonl --dev-twins dev_twins_30_scenes.txt --tokenizer qwen35_9b_tok_c2022362 --out out/t0_report.json > out/t0.log 2>&1
rc=$?
echo "$(ts) T0 exit=$rc T0_PASS=$(grep -o '"T0_PASS": [a-z]*' out/t0_report.json)" >> "$S"
if [ $rc -eq 0 ]; then echo "$(ts) E05_V3N_DONE" >> "$S"; else echo "$(ts) E05_V3N_FAILED (T0 failures, see out/t0_report.json)" >> "$S"; fi
