#!/usr/bin/env bash
# Self-checking dry run of submit_s2_v12_lm.sh: passes only if the first non-warning stdout line is
# "DRY RUN (not submitted):" and squeue shows no new job afterwards. Run locally on Trinity.
set -uo pipefail
D=/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/s2_v12_prep
OUT=${1:-$D/dry_s2_v12_lm.out}
bash -n "$D/submit_s2_v12_lm.sh" || { echo "SELFCHECK_FAIL bash -n"; exit 1; }
BEFORE=$(timeout 60 ssh orchard 'squeue -u jjyeung -h -o %i | sort' 2>/dev/null)
timeout 120 ssh orchard 'MODE=dry bash -s' < "$D/submit_s2_v12_lm.sh" > "$OUT" 2> "$OUT.err"
RC=$?
AFTER=$(timeout 60 ssh orchard 'squeue -u jjyeung -h -o %i | sort' 2>/dev/null)
FIRST=$(grep -v -E '^\s*$|^WARN|NumPy|tcp_upload|increasing_the_tcp' "$OUT" | head -1)
NEW=$(comm -13 <(echo "$BEFORE") <(echo "$AFTER") | tr '\n' ' ')
echo "rc=$RC first_line='$FIRST' new_jobs='${NEW}'"
if [ "$RC" = 0 ] && [ "$FIRST" = "DRY RUN (not submitted):" ] && [ -z "${NEW// /}" ]; then echo SELFCHECK_PASS; else echo SELFCHECK_FAIL; exit 1; fi
