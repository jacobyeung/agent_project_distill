#!/bin/bash
# After VERIFY_DONE (or when run by the operator with FORCE=1): draw -> assemble (main + s2_nodt) -> T0.
cd /scratch/jjyeung/orch_home_distill/e05_v3n || exit 1
export PYTHONDONTWRITEBYTECODE=1
RUN_DIR=${RUN_DIR:-run2}; S=$RUN_DIR/status.txt; PY=/scratch/jjyeung/envs/p1cpu/bin/python
OUT=${OUT:-final}
ts() { date +%Y-%m-%dT%H:%M:%S%z; }
if [ -z "$FORCE" ]; then
  gone=0
  until tail -3 "$S" | grep -q E05_V3N_VERIFY_DONE; do
    if pgrep -f "verify_v3n2.py" > /dev/null; then gone=0; else gone=$((gone+30)); fi
    if [ $gone -ge 900 ]; then echo "$(ts) verifier absent 15 min without VERIFY_DONE" >> "$S"; echo "$(ts) E05_V3N_FAILED" >> "$S"; exit 1; fi
    sleep 30
  done
fi
mkdir -p $OUT
$PY -B draw_v3n.py --cands-dir "${CANDS:-mine_c24b}" --chiral-cands-dir "${CHIRAL:-mine_chiral_b}" --run-dir $RUN_DIR --dev-twins dev_twins_30_scenes.txt --out $OUT/draw > $OUT/draw.log 2>&1
drc=$?
echo "$(ts) DRAW exit=$drc valid=$(grep -o '"valid": [a-z]*' $OUT/draw/draw_report.json)" >> "$S"
if [ $drc -ne 0 ]; then echo "$(ts) E05_V3N_FAILED (draw inconsistent, see $OUT/draw/draw_report.json)" >> "$S"; exit 1; fi
if ! $PY -B assemble_v3n2.py --cands-dir "${CANDS:-mine_c24b}" --chiral-cands-dir "${CHIRAL:-mine_chiral_b}" --run-dir $RUN_DIR --draw-dir $OUT/draw --dev-twins dev_twins_30_scenes.txt --out-dir $OUT > $OUT/assemble.log 2>&1; then
  echo "$(ts) ASSEMBLE failed" >> "$S"; echo "$(ts) E05_V3N_FAILED" >> "$S"; exit 1; fi
echo "$(ts) ASSEMBLED main=$(cut -c1-16 $OUT/e05_v3n_all_verified.jsonl.sha256) rows=$(wc -l < $OUT/e05_v3n_all_verified.jsonl) s2_nodt=$(cut -c1-16 $OUT/e05_v3n_s2_nodt.jsonl.sha256) rows=$(wc -l < $OUT/e05_v3n_s2_nodt.jsonl)" >> "$S"
$PY -B t0_v3n.py --data $OUT/e05_v3n_all_verified.jsonl --dev-twins dev_twins_30_scenes.txt --tokenizer qwen35_9b_tok_c2022362 --draw-report $OUT/draw/draw_report.json --out $OUT/t0_report.json > $OUT/t0.log 2>&1
rc=$?
echo "$(ts) T0 exit=$rc $(grep -o '"T0_PASS[a-z_]*": [a-z]*' $OUT/t0_report.json | tr '\n' ' ')" >> "$S"
if [ $rc -eq 0 ]; then echo "$(ts) E05_V3N_DONE" >> "$S"; else echo "$(ts) E05_V3N_FAILED (T0 failures, see $OUT/t0_report.json)" >> "$S"; fi
