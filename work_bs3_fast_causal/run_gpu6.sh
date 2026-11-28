#!/usr/bin/env bash
set -euo pipefail
export CUDA_VISIBLE_DEVICES=6
export PYTHONDONTWRITEBYTECODE=1
export OMP_NUM_THREADS=4
export MKL_NUM_THREADS=4
export TOKENIZERS_PARALLELISM=false
export PYTHONPATH="/scratch/jjyeung/orch_home_distill:/scratch/jjyeung/geo_bakeoff_kit/runtime/site:/scratch/jjyeung/envs/sam3_capretry_native_v1/lib/python3.12/site-packages:/scratch/jjyeung/envs/p1cpu/lib/python3.12/site-packages"
exec /data3/shared/scripts/vnice/vnice.sh /scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python "$@"
