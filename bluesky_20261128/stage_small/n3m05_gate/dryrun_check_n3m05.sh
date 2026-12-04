#!/usr/bin/env bash
# COPY for n3m05_native (lane n3m05_gate_prep) of stage/merge05_native/dryrun_check_m05.sh, a copy of stage/v12b_native/dryrun_check_native.sh (paths only).
# Self-checking dry run for submit_slot_native.sh (copy of stage/f1_merge/dryrun_check_f1.sh; same PASS rule).
#   bash dryrun_check_native.sh <diag|official> <label> <bundle_uri> <sha256>
# PASS needs: the wrapper exits 0, its first non-warning line is "DRY RUN (not submitted):", sbatch --test-only and squeue
# both returned 0, and no new job id appeared between the squeue before and after.
set -uo pipefail
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
D="${WS}/logs/n3m05_gate/dryruns"; mkdir -p "${D}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${D}/dry_${1}_${2}_${TS}.out"
before=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'squeue -u jjyeung -h -o "%i %j"; echo "SQUEUE_RC=$?"' 2>/dev/null)
before_ok=$(printf '%s\n' "${before}" | grep -c '^SQUEUE_RC=0$' || true)
before=$(printf '%s\n' "${before}" | grep -v '^SQUEUE_RC=' | awk '{print $1}' | sort)
DRY=1 bash "${WS}/stage/n3m05_gate/submit_slot_n3m05.sh" "$@" > "${OUT}" 2>&1
wrc=$?
first=$(grep -v -E '^(\[submit_slot_native\]|[Ww]arning|WARNING|\*\*|To increase the performance of the tunnel|please see https://cloud\.google\.com/iap)' "${OUT}" | grep -v '^[[:space:]]*$' | head -n 1)
after=$(sed -n '/^== squeue after$/,$p' "${OUT}" | tail -n +2 | grep -v '^SQUEUE_RC=' | awk '{print $1}' | sort)
rcs_ok=0
[ "$(grep -c '^TEST_ONLY_RC=' "${OUT}" || true)" = 1 ] && grep -q '^TEST_ONLY_RC=0$' "${OUT}" && rcs_ok=$((rcs_ok + 1))
[ "$(grep -c '^SQUEUE_RC=' "${OUT}" || true)" = 1 ] && grep -q '^SQUEUE_RC=0$' "${OUT}" && rcs_ok=$((rcs_ok + 1))
new_jobs=$(comm -13 <(printf '%s\n' "${before}") <(printf '%s\n' "${after}") | grep -v '^$' || true)
testonly=$(grep -E '^sbatch: ' "${OUT}" | head -n 2)
echo "dry-run output: ${OUT} (wrapper exit ${wrc})"
echo "first non-warning line: ${first}"
echo "sbatch --test-only: ${testonly:-<none>}"
echo "squeue -u jjyeung: jobs before $(printf '%s\n' "${before}" | grep -c . || true), after $(printf '%s\n' "${after}" | grep -c . || true); new job ids: ${new_jobs:-none}"
echo "status lines: squeue before ok=${before_ok}; TEST_ONLY_RC=0 and SQUEUE_RC=0 found=${rcs_ok}/2"
if [ "${wrc}" = 0 ] && [ "${first}" = "DRY RUN (not submitted):" ] && [ -z "${new_jobs}" ] && [ "${before_ok}" = 1 ] && [ "${rcs_ok}" = 2 ]; then
  echo "DRYRUN_CHECK_PASS"
else
  echo "DRYRUN_CHECK_FAIL"; exit 1
fi
