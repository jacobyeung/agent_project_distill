#!/usr/bin/env bash
# Dry runs of the six step-300 trace jobs, sequential, one ssh at a time, 20 s apart. Output: logs/nav_v5_trace/dryrun_all.txt
#  (a) gate line tests (local, no ssh): dry.sh / submit.sh first line with no token, a demo token and the fine-tune token;
#  (b) go.sh <name> dry: the gate on the fine-tune's marker (expected now: REFUSED, marker missing; no ssh is made);
#  (c) go.sh <name> dry --gate-run <step-2500 run of v4> 2500: the gate passes on an existing marker, then the
#      self-checking dry run (expected: DRY_FIRST_LINE_OK NO_NEW_JOB_OK), showing the marker is the only thing that stops them.
set -uo pipefail
S=/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5_trace
L=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_v5_trace
OUT=${L}/dryrun_all.txt
DEMO_RUN=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v4_10pct_s17_k2500
FT_TOKEN="GATE_PASSED gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v5test_onpolicy_s17_k300/TRAIN_COMPLETE"
DEMO_TOKEN="GATE_PASSED ${DEMO_RUN}/TRAIN_COMPLETE"
NAMES="nav5t_t300_p0_gen nav5t_t300_p1_gen nav5t_t300_p2_gen nav5t_t300_p0_pre nav5t_t300_p1_pre nav5t_t300_p2_pre"
{
  echo "== dryrun_all start $(TZ=America/New_York date '+%F %T %Z') on $(hostname -s)"
  echo "-- (a) gate lines (rc 3 = refused, 0 = proceeds)"
  for n in ${NAMES}; do
    for s in dry submit; do
      r0=$(head -n 1 "${L}/${n}/${s}.sh" | T300GATE="" bash >/dev/null 2>&1; echo $?)
      r1=$(head -n 1 "${L}/${n}/${s}.sh" | T300GATE="${DEMO_TOKEN}" bash >/dev/null 2>&1; echo $?)
      r2=$(head -n 1 "${L}/${n}/${s}.sh" | T300GATE="${FT_TOKEN}" bash >/dev/null 2>&1; echo $?)
      echo "${n} ${s}.sh: no token rc=${r0}; step-2500 marker token rc=${r1}; fine-tune marker token rc=${r2}"
    done
  done
  echo "-- (b) gated dry runs on the fine-tune's marker"
  for n in ${NAMES}; do bash "${S}/go.sh" "${n}" dry; echo "  go.sh rc=$?"; done
  echo "-- (c) gated dry runs on an existing marker (${DEMO_RUN}, steps 2500)"
  for n in ${NAMES}; do
    bash "${S}/go.sh" "${n}" dry --gate-run "${DEMO_RUN}" 2500; echo "  go.sh rc=$?"
    sed -n '2,6p' "${L}/${n}/dry_gatedemo_check.txt" | sed 's/^/    /'
    sleep 20
  done
  echo "== dryrun_all end $(TZ=America/New_York date '+%F %T %Z')"
} 2>&1 | tee "${OUT}"
