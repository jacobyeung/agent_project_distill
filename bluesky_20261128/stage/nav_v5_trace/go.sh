#!/usr/bin/env bash
# Gated dry run / submission of one step-300 trace job (logs/nav_v5_trace/<name>/). Runs on Trinity.
#   go.sh <name> dry                       gate on the fine-tune's marker, then the self-checking dry run
#   go.sh <name> dry --gate-run <prefix> <steps>   dry run only: gate on another run's marker (shows that the marker is
#                                          the only thing that stops the job); never allowed with `submit`
#   go.sh <name> submit                    gate, self-checking dry run, then the real submission; at most 2 submissions
#                                          per name (the first and one resubmission), recorded in logs/nav_v5_trace/jobs.txt
# The dry run passes only if the first non-warning output line is `DRY RUN (not submitted):` and `squeue -u jjyeung`
# shows no new job. Every ssh: `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard`, one at a time.
set -uo pipefail
NAME="$1"; MODE="$2"; shift 2
S=/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5_trace
L=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_v5_trace
D=${L}/${NAME}
[ -f "$D/dry.sh" ] && [ -f "$D/submit.sh" ] || { echo "no job dir $D" >&2; exit 2; }
GATE_ARGS=()
if [ "${1:-}" = "--gate-run" ]; then
  [ "${MODE}" = dry ] || { echo "--gate-run is for dry runs only" >&2; exit 2; }
  GATE_ARGS=("$2" "$3")
fi
case "${MODE}" in dry|submit) ;; *) echo "mode must be dry or submit" >&2; exit 2;; esac
SSH=(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard)
TAG="${MODE}$([ ${#GATE_ARGS[@]} -gt 0 ] && echo _gatedemo)"
now() { TZ=America/New_York date '+%F %T %Z'; }

# 1. Gate on the completion marker
bash "$S/gate.sh" "${GATE_ARGS[@]}" >"$D/gate_${TAG}.txt" 2>&1
GATE_LINE="$(tail -n 1 "$D/gate_${TAG}.txt")"
case "${GATE_LINE}" in
  "GATE_PASSED gs://"*) echo "${NAME} $(now) ${GATE_LINE}" ;;
  *) echo "${NAME} $(now) REFUSED: ${GATE_LINE}" | tee "$D/${TAG}_check.txt"; exit 3 ;;
esac

# 2. Self-checking dry run (always, also before a submission)
"${SSH[@]}" 'squeue -u jjyeung -h -o %i' >"$D/sq_pre_${TAG}.txt" 2>"$D/sq_pre_${TAG}.err" || { echo "${NAME} FAIL squeue pre"; exit 1; }
{ printf 'T300GATE=%q\n' "${GATE_LINE}"; cat "$D/dry.sh"; } | "${SSH[@]}" 'bash -s' >"$D/dry_${TAG}.out" 2>"$D/dry_${TAG}.err"; rc=$?
"${SSH[@]}" 'squeue -u jjyeung -h -o %i' >"$D/sq_post_${TAG}.txt" 2>"$D/sq_post_${TAG}.err" || { echo "${NAME} FAIL squeue post"; exit 1; }
first=$(grep -v -E '^\s*$|^WARNING|^To increase the performance|^please see https' "$D/dry_${TAG}.out" | head -n 1)
new=$(comm -13 <(sort "$D/sq_pre_${TAG}.txt") <(sort "$D/sq_post_${TAG}.txt") | tr '\n' ' ')
ok1=FAIL; [ "${first}" = "DRY RUN (not submitted):" ] && ok1=DRY_FIRST_LINE_OK
ok2=FAIL; [ -z "${new// /}" ] && ok2=NO_NEW_JOB_OK
echo "${NAME} $(now) rc=${rc} ${ok1} ${ok2} new=[${new}] gate=[${GATE_LINE}]" | tee "$D/${TAG}_check.txt"
grep -E -- '--time=|-J |GCS_|SPLIT|EPISODE_SLICE|PARITY' "$D/dry_${TAG}.out" | head -n 5 >>"$D/${TAG}_check.txt" || true
[ "${ok1}" = DRY_FIRST_LINE_OK ] && [ "${ok2}" = NO_NEW_JOB_OK ] && [ "${rc}" = 0 ] || exit 1
[ "${MODE}" = dry ] && exit 0

# 3. Submission (first submission and at most one resubmission per name)
J=${L}/jobs.txt
n_prev=$(grep -c " ${NAME} " "$J" 2>/dev/null || true)
[ "${n_prev:-0}" -lt 2 ] || { echo "${NAME}: already submitted ${n_prev} times (first + one resubmission); not again" >&2; exit 4; }
{ printf 'T300GATE=%q\n' "${GATE_LINE}"; cat "$D/submit.sh"; } | "${SSH[@]}" 'bash -s' >"$D/submit_$((n_prev + 1)).out" 2>"$D/submit_$((n_prev + 1)).err"; rc=$?
jid=$(grep -E '^[0-9]+$' "$D/submit_$((n_prev + 1)).out" | tail -n 1)
echo "${jid:-NONE} ${NAME} submitted $(now) rc=${rc} gate=[${GATE_LINE}]" | tee -a "$J"
[ -n "${jid}" ] && [ "${rc}" = 0 ]
