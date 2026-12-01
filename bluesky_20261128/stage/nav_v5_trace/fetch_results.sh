#!/usr/bin/env bash
# Download the finished step-300 trace outputs and, when it exists, the step-1250 reference for positions 56-83.
# Read-only on GCS (gcloud_orchard.sh); writes only under logs/nav_v5_trace/{results,ref}/. Small files only.
# Usage: fetch_results.sh <job name> [<job name> ...]     e.g. fetch_results.sh nav5t_t300_p0_gen nav5t_t300_p1_gen nav5t_t300_p2_pre
# A job counts only if EVAL_COMPLETE exists under its prefix; the script says which are missing.
set -uo pipefail
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
L=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_v5_trace
BASE=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/diag_N0_v5test_caldev_trace
REF_T3=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/diag_N0_v4_final_caldev_trace/diag_N0_v4_step1250_trainpipe_caldev_trace_t3
rc=0
for n in "$@"; do
  case "$n" in nav5t_t300_p[012]_gen|nav5t_t300_p[012]_pre) ;; *) echo "bad name $n" >&2; exit 2;; esac
  if ! timeout 120 "$G" storage ls "${BASE}/${n}/EVAL_COMPLETE" >/dev/null 2>&1; then
    echo "MISSING: ${BASE}/${n}/EVAL_COMPLETE (job not finished or failed)"; rc=1; continue
  fi
  mkdir -p "${L}/results/${n}"
  for f in episodes.jsonl summary.json eval_meta.json w0_parity_check.json EVAL_COMPLETE; do
    timeout 300 "$G" storage cp "${BASE}/${n}/${f}" "${L}/results/${n}/${f}" >/dev/null 2>&1 || { echo "download failed ${n}/${f}"; rc=1; }
  done
  echo "OK ${n}: $(grep -c . "${L}/results/${n}/episodes.jsonl") episodes"
done
if timeout 120 "$G" storage ls "${REF_T3}/EVAL_COMPLETE" >/dev/null 2>&1; then
  mkdir -p "${L}/ref/t3"
  for f in episodes.jsonl summary.json; do
    timeout 300 "$G" storage cp "${REF_T3}/${f}" "${L}/ref/t3/${f}" >/dev/null 2>&1 || { echo "download failed t3/${f}"; rc=1; }
  done
  echo "OK reference positions 56-83: $(grep -c . "${L}/ref/t3/episodes.jsonl") episodes"
else
  echo "REFERENCE 56-83 NOT YET AVAILABLE (${REF_T3}/EVAL_COMPLETE missing; job 178633, another lane's); the read-out pairs on positions 0-55"
fi
exit ${rc}
