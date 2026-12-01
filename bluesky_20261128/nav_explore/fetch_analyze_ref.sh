#!/usr/bin/env bash
# Lane nav_explore_1201: fetch finished closed-loop trace parts and run the diagnosis lane's analyses on their union
# (copy of stage/debug_nav_v4/fetch_and_analyze_traces.sh with this lane's output directory and destinations).
# Usage: fetch_analyze_ref.sh <label> <local_episodes_jsonl_or_-> <run_id>...
#   runs named diag_* come from gs://.../eval/diag_N0_v4_final_caldev_trace/<run>; others from .../nav_explore/eval/<run>.
# Read-only on GCS; writes only under logs/nav_explore/results/<label>/. No deletion.
set -uo pipefail
LABEL="$1"; LOCAL_EPS="$2"; shift 2
W=/scratch/jjyeung/orch_home_distill/bluesky_20261128
OUT=${W}/logs/nav_explore/results/${LABEL}
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY="/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -I -B"
PY2="/scratch/jjyeung/envs/planner_local_v1/bin/python -I -B"
S=${W}/stage/debug_nav_v4
mkdir -p "${OUT}"
EPS=(); HID=()
if [ "${LOCAL_EPS}" != "-" ]; then
  EPS+=("${LOCAL_EPS}")
  h="$(dirname "${LOCAL_EPS}")/debug_hidden.jsonl.gz"; [ -f "${h}" ] && HID+=("${h}")
fi
for R in "$@"; do
  case "${R}" in
    diag_*) DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/diag_N0_v4_final_caldev_trace/${R}; HP=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/debug_nav_v4/hidden/${R};;
    *) DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/eval/${R}; HP=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_explore/hidden/${R};;
  esac
  mkdir -p "${OUT}/${R}"
  for f in episodes.jsonl summary.json; do
    [ -s "${OUT}/${R}/${f}" ] || (cd /tmp && timeout 120 ${G} storage cp "${DST}/${f}" "${OUT}/${R}/${f}" >/dev/null 2>&1) || echo "missing ${DST}/${f}"
  done
  [ -s "${OUT}/${R}/debug_hidden.jsonl.gz" ] || (cd /tmp && timeout 300 ${G} storage cp "${HP}/debug_hidden.jsonl.gz" "${OUT}/${R}/" >/dev/null 2>&1) || echo "no hidden dump for ${R}"
  [ -s "${OUT}/${R}/episodes.jsonl" ] && EPS+=("${OUT}/${R}/episodes.jsonl")
  [ -s "${OUT}/${R}/debug_hidden.jsonl.gz" ] && HID+=("${OUT}/${R}/debug_hidden.jsonl.gz")
done
cat "${EPS[@]}" > "${OUT}/episodes_union.jsonl"
echo "union episodes: $(grep -c . "${OUT}/episodes_union.jsonl")"
BASE=${W}/logs/diag_nav_n0_v4_midrun_caldev/readout_out/results/episodes.jsonl
${PY} ${S}/compare_traces.py step750_native "${BASE}" "${LABEL}" "${OUT}/episodes_union.jsonl" > "${OUT}/compare_vs_178335.txt" 2>&1
X750=${W}/logs/debug_nav_v4/results/x750_trainpipe_t12/episodes_union.jsonl
${PY} ${S}/compare_traces.py step750_corr "${X750}" "${LABEL}" "${OUT}/episodes_union.jsonl" > "${OUT}/compare_vs_x750.txt" 2>&1
${PY} ${S}/analyze_trace_v1.py "${OUT}/episodes_union.jsonl" > "${OUT}/analyze_trace_v1_out.txt" 2>&1
${PY} ${S}/analyze_progress_v2.py ${S}/train10pct_summary "${OUT}/episodes_union.jsonl" > "${OUT}/analyze_progress_v2_out.txt" 2>&1
${PY} ${S}/progress_rule_sr.py "${LABEL}" "${OUT}/episodes_union.jsonl" > "${OUT}/progress_rule_sr.txt" 2>&1
if [ "${#HID[@]}" -gt 0 ]; then
  ${PY} ${S}/probe_hidden.py "${OUT}/probe_out.txt" "${HID[@]}" -- "${EPS[@]}" > /dev/null 2>"${OUT}/probe_err.txt"
fi
cat "${OUT}/compare_vs_178335.txt" "${OUT}/progress_rule_sr.txt"
[ -f "${OUT}/probe_out.txt" ] && tail -n 9 "${OUT}/probe_out.txt"
