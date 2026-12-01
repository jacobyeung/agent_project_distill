#!/usr/bin/env bash
# Lane spatial_v2_v11/nav_explore_1201: self-checking dry run, then (only if it passed) one submission.
# Usage: dry_submit.sh <name> dry|submit
#   dry:    squeue before -> dry.sh through `ssh orchard bash -s` -> squeue after. Passes only if the first non-warning
#           stdout line is "DRY RUN (not submitted):" and squeue shows no new job id. Writes dry_check.txt.
#   submit: refuses unless dry_check.txt says PASS for the current dry.sh/submit.sh hashes; submits once; appends
#           "JOBID RUN_ID" to logs/nav_explore/jobs.txt.
# Never cancels, holds, releases or deletes anything. Writes only under logs/nav_explore/.
set -uo pipefail
NAME="$1"; MODE="$2"
L=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore
D=${L}/${NAME}
SSH="timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard"
et() { TZ=America/New_York date '+%F %T %Z'; }
[ -f "${D}/dry.sh" ] && [ -f "${D}/submit.sh" ] || { echo "missing scripts in ${D}" >&2; exit 2; }
HASHES="$(sha256sum "${D}/dry.sh" "${D}/submit.sh" | awk '{print $1}' | tr '\n' ' ')"
sq() { ${SSH} "squeue -u jjyeung -h -o '%i'" 2>"$2" | sort >"$1"; }
case "${MODE}" in
  dry)
    sq "${D}/sq_pre.txt" "${D}/sq_pre.err"; rc_pre=$?
    ${SSH} 'bash -s' <"${D}/dry.sh" >"${D}/dry.out" 2>"${D}/dry.err"; rc=$?
    sleep 5
    sq "${D}/sq_post.txt" "${D}/sq_post.err"; rc_post=$?
    first="$(grep -v -E '^\s*$|^WARNING|NumPy|numpy|increase the performance|iap/docs' "${D}/dry.out" | head -n 1)"
    ok1=BAD; [ "${first}" = "DRY RUN (not submitted):" ] && ok1=OK
    ok2=BAD; if [ -s "${D}/sq_pre.txt" ] && cmp -s "${D}/sq_pre.txt" "${D}/sq_post.txt"; then ok2=OK; fi
    verdict=FAIL; [ "${ok1}" = OK ] && [ "${ok2}" = OK ] && [ "${rc}" = 0 ] && verdict=PASS
    echo "$(et) ${NAME} rc=${rc} sq_rc=${rc_pre}/${rc_post} DRY_FIRST_LINE_${ok1} NO_NEW_JOB_${ok2} ${verdict} hashes=${HASHES}" | tee "${D}/dry_check.txt"
    grep -E -- '--partition|-p  preempt|--time|--gpus-per-node|GCS_DST|RUN_ID' "${D}/dry.out" | head -n 6 | cut -c1-400
    ;;
  submit)
    case "${NAME}" in bA_*) echo "built-ahead 4-GPU job: this lane never submits it (orchestrator only)" >&2; exit 5;; esac
    grep -q " PASS hashes=${HASHES}\$" "${D}/dry_check.txt" 2>/dev/null || { echo "dry check missing, failed or stale; not submitting" >&2; exit 3; }
    [ -f "${D}/submit.out" ] && [ -s "${D}/submit.out" ] && { echo "already submitted: $(cat "${D}/submit.out")" >&2; exit 4; }
    et >"${D}/submit_time_et.txt"
    ${SSH} 'bash -s' <"${D}/submit.sh" >"${D}/submit.out" 2>"${D}/submit.err"; rc=$?
    jid="$(grep -E '^[0-9]+$' "${D}/submit.out" | tail -n 1)"
    run_id="$(sed -n 's/.*RUN_ID=\([^ ]*\).*/\1/p' "${D}/env.sh" | head -n 1)"
    echo "$(et) submit rc=${rc} job=${jid:-none} run=${run_id}"
    [ -n "${jid}" ] && echo "${jid} ${run_id}" >>"${L}/jobs.txt"
    ;;
  *) echo "mode must be dry or submit" >&2; exit 2;;
esac
