#!/usr/bin/env bash
# Lane nav_explore_1201: P-CL-head, a closed-loop trace (positions 0-27, corrected frames, step-1250 bundle) with the
# action head replaced by one trained by the head probe P-H (navx_headprobe.py) on the same frozen backbone.
# Usage: make_headcl_job.sh <name> <stream> <head> <sha256> [uniform]
#   head file: gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/headprobe/navx_headprobe_s1250/navx_heads/<stream>__<head>.pt
#   the 5th argument "uniform" also sets NAVX_HISTORY_MODE=uniform (for heads trained on the uniform stream).
set -euo pipefail
NAME="$1"; STREAM="$2"; HEAD="$3"; SHA="$4"; HM="${5:-}"
[[ "${SHA}" =~ ^[0-9a-f]{64}$ ]] || { echo "sha256 must be 64 hex" >&2; exit 2; }
case "${STREAM}" in hybrid|uniform|window) ;; *) echo "bad stream" >&2; exit 2;; esac
case "${HEAD}" in ctl|kf) ;; *) echo "bad head" >&2; exit 2;; esac
B=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v4_10pct_s17_k2500/best_snapshots/step_1250_5b316adea2d1
T=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/code/nav_e2e_code_v4_navx6.tar.zst
H=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/headprobe/navx_headprobe_s1250/navx_heads/${STREAM}__${HEAD}.pt
X="NAVX_HEAD_OVERRIDE=${H} NAVX_HEAD_OVERRIDE_SHA256=${SHA} NAV_DEBUG_TRAIN_PIPELINE=1 NAV_DEBUG_DUMP_HIDDEN=1"
X="${X} NAV_DEBUG_UPLOAD_PREFIX=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/hidden NAV_DEBUG_EPISODE_SLICE=0:28"
[ "${HM}" = "uniform" ] && X="${X} NAVX_HISTORY_MODE=uniform"
bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_explore/make_job.sh "${NAME}" "${B}" 28 00:45:00 "${T}" \
  "gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/eval/navx_${NAME}" 0 "${X}"
