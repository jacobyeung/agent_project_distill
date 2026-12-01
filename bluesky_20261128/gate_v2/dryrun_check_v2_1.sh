#!/usr/bin/env bash
# Self-checking dry run of submit_gate_v2_1.sh (same arguments). PASS only if (1) the first non-warning output line of the
# dry run is exactly "DRY RUN (not submitted):", (2) `squeue -u jjyeung` after the dry run shows no job id that was not
# there before it (any job name, not only ours), (3) sbatch --test-only and both squeue calls returned 0.
#   bash dryrun_check_v2_1.sh <geom|slot> <label> <bundle_uri> <sha256> [preempt|general]
# Differs from dryrun_check.sh only in the wrapper it calls and in counting every new job, as the v2.1 brief requires.
set -uo pipefail
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
D="${WS}/logs/gate_v2/dryruns_v2_1"; mkdir -p "${D}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${D}/dry_${1}_${2}_${TS}.out"
before=$(timeout 60 ssh orchard 'squeue -u jjyeung -h -o "%i %j"; echo "SQUEUE_RC=$?"' 2>/dev/null)
before_ok=$(printf '%s\n' "${before}" | grep -c '^SQUEUE_RC=0$' || true)
before=$(printf '%s\n' "${before}" | grep -v '^SQUEUE_RC=' | awk '{print $1}' | sort)
DRY=1 bash "${WS}/stage/gate_v2/submit_gate_v2_1.sh" "$@" > "${OUT}" 2>&1
wrc=$?
# Warnings skipped: the submit wrapper's own path line and the IAP tunnel's multi-line NumPy warning on stderr.
first=$(grep -v -E '^(\[submit_gate_v2_1\]|[Ww]arning|WARNING|\*\*|To increase the performance of the tunnel|please see https://cloud\.google\.com/iap)' "${OUT}" | grep -v '^[[:space:]]*$' | head -n 1)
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
