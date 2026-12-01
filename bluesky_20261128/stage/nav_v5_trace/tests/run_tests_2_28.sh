#!/usr/bin/env bash
# nav_v5t CPU tests on trinity-2-28 (real habitat_sim 0.2.4 navmesh in nav_habitat024; no GPU, no rendering).
# Layout under $T (copied from trinity-2-18): code_new/work_nav_e2e_vla (v5t tree), code_orig/work_nav_e2e_vla (v5b
# tree), tests/{trace_case.py,parity_bar_test.py,check_trace.py}. Writes results under $T/out/ and $T/*.log only.
set -u
T=${T:-/scratch/jjyeung/nav_v5_trace_test_20261201}
PY=/scratch/jjyeung/envs/nav_habitat024/bin/python
NAVRUN=/scratch/jjyeung/preserved_20261128/b15_vla/navrun
export CUDA_VISIBLE_DEVICES="" PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 NAVRUN_ROOT="$NAVRUN"
cd "$T"
NEW=$T/code_new/work_nav_e2e_vla
ORIG=$T/code_orig/work_nav_e2e_vla
for v in new orig; do
  d=$NEW; [ "$v" = orig ] && d=$ORIG
  timeout 300 "$PY" -B tests/parity_bar_test.py "$d" "$T/out/parity_$v" > "$T/parity_$v.log" 2>&1; echo "EXIT=$?" >> "$T/parity_$v.log"
done
run_case() {  # name code_dir scenario_json
  timeout 900 "$PY" -B tests/trace_case.py "$2" "$NAVRUN" "$T/out/$1" "$3" > "$T/out_$1.log" 2>&1
  echo "EXIT=$?" >> "$T/out_$1.log"
}
mkdir -p "$T/out"
for v in new orig; do
  d=$NEW; [ "$v" = orig ] && d=$ORIG
  run_case "base_$v"   "$d" '{"n_eps": 7}'
  run_case "blank_$v"  "$d" '{"n_eps": 7, "blank": {"#1": [12, null]}}'
  run_case "blank1_$v" "$d" '{"n_eps": 7, "blank": {"#1": [12, 13]}}'
done
run_case five_new  "$NEW" '{"n_eps": 7, "blank": {"#0": [5, null], "#1": [6, null], "#2": [7, null], "#3": [8, null], "#4": [9, null]}}'
run_case six_new   "$NEW" '{"n_eps": 7, "blank": {"#0": [5, null], "#1": [6, null], "#2": [7, null], "#3": [8, null], "#4": [9, null], "#5": [10, null]}}'
run_case reset_new "$NEW" '{"n_eps": 7, "blank_reset": ["#2"]}'
run_case last_new  "$NEW" '{"n_eps": 7, "blank": {"#3": [40, null]}}'
run_case merge6_new "$NEW" '{"n_eps": 7, "workers": 2, "parity_episodes": 2, "blank": {"#0": [5, null], "#1": [6, null], "#2": [7, null], "#3": [8, null], "#4": [9, null], "#5": [10, null]}}'
run_case merge4_new "$NEW" '{"n_eps": 7, "workers": 2, "parity_episodes": 2, "blank": {"#0": [5, null], "#1": [6, null], "#2": [7, null], "#3": [8, null]}}'
timeout 300 "$PY" -B tests/check_trace.py "$T" > "$T/check.log" 2>&1; echo "EXIT=$?" >> "$T/check.log"
echo ALL_DONE > "$T/DONE"
