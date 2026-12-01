#!/usr/bin/env bash
# Lane nav_explore_followup: run one DART CPU collection slice on trinity-2-28 (Mesa llvmpipe EGL, relocated
# nav_habitat024 python, the shipped Mesa 26.3.1 libs that run_e2e.sh in nav_mesa_tests_20261130 used).
# Usage: run_slice.sh <name> <slice a:b>   -> /scratch/jjyeung/nav_explore_dart_tests_20261201/runs/<name>/
# Writes only under that directory. No deletion.
set -uo pipefail
NAME="$1"; SL="$2"
D=/scratch/jjyeung/nav_explore_dart_tests_20261201
O=${D}/runs/${NAME}
[ -e "${O}" ] && { echo "${O} exists" >&2; exit 2; }
mkdir -p "${O}"
R=/tmp/test_reloc_hab024
NAVRUN=/scratch/jjyeung/preserved_20261128/b15_vla/navrun
C=${D}/code_v6d/work_nav_e2e_vla
cd "${O}"
ulimit -c 0
env -u DISPLAY -u CUDA_VISIBLE_DEVICES __EGL_VENDOR_LIBRARY_FILENAMES=/tmp/nav_mesa_e2e/50_mesa.json LIBGL_ALWAYS_SOFTWARE=1 \
  LP_NUM_THREADS=8 OMP_NUM_THREADS=4 MAGNUM_LOG=quiet HABITAT_SIM_LOG=quiet MAGNUM_GPU_VALIDATION=OFF PYTHONDONTWRITEBYTECODE=1 \
  LD_LIBRARY_PATH=${R}/lib NAVRUN_ROOT=${NAVRUN} PYTHONPATH=${C}/habitat_numba_stub:${NAVRUN}:${C} \
  nice -n 10 timeout 5400 ${R}/bin/python -B ${D}/trinity_dart/run_dart_collect_cpu.py ${C} ${NAVRUN} \
  ${D}/trinity_dart/train_shards_subset ${O} "${SL}" > ${O}/run.out 2> ${O}/run.err
echo "EXIT $? $(date -u +%FT%TZ)" >> ${O}/run.out
