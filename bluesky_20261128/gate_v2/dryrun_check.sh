#!/usr/bin/env bash
# Self-checking dry run of submit_gate.sh (same arguments). PASS only if the first non-warning output line of the
# dry run is exactly "DRY RUN (not submitted):" and `squeue -u jjyeung` shows no new a15_gv2 job afterwards.
#   bash dryrun_check.sh <setup|geom|slot> <label> <bundle_uri> <sha256> [preempt|general]
set -uo pipefail
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
D="${WS}/logs/gate_v2/dryruns"; mkdir -p "${D}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${D}/dry_${1}_${2}_${TS}.out"
before=$(timeout 60 ssh orchard 'squeue -u jjyeung -h -o "%i %j"' 2>/dev/null | sort)
DRY=1 bash "${WS}/stage/gate_v2/submit_gate.sh" "$@" > "${OUT}" 2>&1
# Warnings skipped: the submit wrapper's own path line and the IAP tunnel's multi-line NumPy warning on stderr.
first=$(grep -v -E '^(\[submit_gate\]|[Ww]arning|WARNING|\*\*|To increase the performance of the tunnel|please see https://cloud\.google\.com/iap)' "${OUT}" | grep -v '^[[:space:]]*$' | head -n 1)
after=$(sed -n '/^== squeue after$/,$p' "${OUT}" | tail -n +2 | awk '{print $1" "$2}' | sort)
new_mine=$(comm -13 <(printf '%s\n' "${before}") <(printf '%s\n' "${after}") | grep a15_gv2 || true)
new_other=$(comm -13 <(printf '%s\n' "${before}") <(printf '%s\n' "${after}") | grep -v a15_gv2 || true)
testonly=$(grep -E '^sbatch: ' "${OUT}" | head -n 2)
echo "dry-run output: ${OUT}"
echo "first non-warning line: ${first}"
echo "sbatch --test-only: ${testonly:-<none>}"
echo "new a15_gv2 jobs after dry run: ${new_mine:-none}; other new jobs (not ours): ${new_other:-none}"
if [ "${first}" = "DRY RUN (not submitted):" ] && [ -z "${new_mine}" ] && grep -q '^== squeue after$' "${OUT}"; then
  echo "DRYRUN_CHECK_PASS"
else
  echo "DRYRUN_CHECK_FAIL"; exit 1
fi
