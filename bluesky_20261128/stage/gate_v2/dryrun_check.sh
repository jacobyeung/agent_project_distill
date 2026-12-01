#!/usr/bin/env bash
# Self-checking dry run of submit_gate.sh (same arguments). PASS only if the first non-warning output line of the
# dry run is exactly "DRY RUN (not submitted):" and `squeue -u jjyeung` shows no new a15_gv2 job afterwards.
#   bash dryrun_check.sh <setup|geom|slot> <label> <bundle_uri> <sha256> [preempt|general]
set -uo pipefail
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
D="${WS}/logs/gate_v2/dryruns"; mkdir -p "${D}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${D}/dry_${1}_${2}_${TS}.out"
before=$(timeout 60 ssh orchard 'squeue -u jjyeung -h -o "%i %j"; echo "SQUEUE_RC=$?"' 2>/dev/null)
before_ok=$(printf '%s\n' "${before}" | grep -c '^SQUEUE_RC=0$' || true)
before=$(printf '%s\n' "${before}" | grep -v '^SQUEUE_RC=' | sort)
DRY=1 bash "${WS}/stage/gate_v2/submit_gate.sh" "$@" > "${OUT}" 2>&1
# Warnings skipped: the submit wrapper's own path line and the IAP tunnel's multi-line NumPy warning on stderr.
first=$(grep -v -E '^(\[submit_gate\]|[Ww]arning|WARNING|\*\*|To increase the performance of the tunnel|please see https://cloud\.google\.com/iap)' "${OUT}" | grep -v '^[[:space:]]*$' | head -n 1)
after=$(sed -n '/^== squeue after$/,$p' "${OUT}" | tail -n +2 | grep -v '^SQUEUE_RC=' | awk '{print $1" "$2}' | sort)
rcs_ok=0
[ "$(grep -c '^TEST_ONLY_RC=' "${OUT}" || true)" = 1 ] && grep -q '^TEST_ONLY_RC=0$' "${OUT}" && rcs_ok=$((rcs_ok + 1))
[ "$(grep -c '^SQUEUE_RC=' "${OUT}" || true)" = 1 ] && grep -q '^SQUEUE_RC=0$' "${OUT}" && rcs_ok=$((rcs_ok + 1))
new_mine=$(comm -13 <(printf '%s\n' "${before}") <(printf '%s\n' "${after}") | grep a15_gv2 || true)
new_other=$(comm -13 <(printf '%s\n' "${before}") <(printf '%s\n' "${after}") | grep -v a15_gv2 || true)
testonly=$(grep -E '^sbatch: ' "${OUT}" | head -n 2)
echo "dry-run output: ${OUT}"
echo "first non-warning line: ${first}"
echo "sbatch --test-only: ${testonly:-<none>}"
echo "new a15_gv2 jobs after dry run: ${new_mine:-none}; other new jobs (not ours): ${new_other:-none}"
echo "status lines: squeue before ok=${before_ok}; TEST_ONLY_RC=0 and SQUEUE_RC=0 found=${rcs_ok}/2"
if [ "${first}" = "DRY RUN (not submitted):" ] && [ -z "${new_mine}" ] && [ "${before_ok}" = 1 ] && [ "${rcs_ok}" = 2 ]; then
  echo "DRYRUN_CHECK_PASS"
else
  echo "DRYRUN_CHECK_FAIL"; exit 1
fi
