#!/usr/bin/env bash
# Self-checking dry run of submit_b1prime.sh (run on Trinity). PASS only if the dry run's first non-warning output line
# is exactly `DRY RUN (not submitted):` and `squeue -u jjyeung` shows no job that was not there before.
# usage: selfcheck_dry.sh <proof|smoke|full> [extra env assignments passed to the dry run, e.g. LM_LR=1e-5]
set -uo pipefail
JOB="${1:?proof|smoke|full}"; shift
EXTRA="$*"
HERE="$(cd "$(dirname "$0")" && pwd)"
OUTD="${HERE}/dryruns"; mkdir -p "${OUTD}"
TAG="${JOB}$(printf '%s' "${EXTRA}" | tr -c 'A-Za-z0-9.=-' '_' | sed 's/^/_/;s/_$//')"
OUT="${OUTD}/dry_${TAG}.out"
SSH=(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard)
before=$("${SSH[@]}" 'squeue -u jjyeung -h -o %i' 2>/dev/null | sort) || { echo "SELFCHECK_FAIL ssh_before"; exit 1; }
"${SSH[@]}" "${EXTRA} B1P_JOB=${JOB} MODE=dry bash -s" < "${HERE}/submit_b1prime.sh" > "${OUT}" 2> "${OUT}.err"
rc=$?
after=$("${SSH[@]}" 'squeue -u jjyeung -h -o %i' 2>/dev/null | sort) || { echo "SELFCHECK_FAIL ssh_after"; exit 1; }
first=$(grep -v -i -E '^(warning|WARN|$)|increase the performance|cloud.google.com|^To increase|NumPy' "${OUT}" | head -1)
new=$(comm -13 <(printf '%s\n' "${before}") <(printf '%s\n' "${after}") | grep -v '^$' || true)
echo "dry rc=${rc} first_line=[${first}] new_jobs=[${new}] out=${OUT}"
if [ "${rc}" -eq 0 ] && [ "${first}" = "DRY RUN (not submitted):" ] && [ -z "${new}" ]; then
  echo "SELFCHECK_PASS job=${JOB} ${EXTRA}"
else
  echo "SELFCHECK_FAIL job=${JOB} ${EXTRA}"; exit 1
fi
