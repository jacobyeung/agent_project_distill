#!/usr/bin/env bash
# Self-checking dry run of submit_s3_v12b_cov.sh with last night's Stage-2 bundle standing in for the placeholders.
# Passes only if the first non-warning stdout line is "DRY RUN (not submitted):" and squeue shows no new job.
set -uo pipefail
D=/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/s2_v12_prep
OUT=${1:-$D/dry_s3_v12b_cov.out}
bash -n "$D/submit_s3_v12b_cov.sh" || { echo "SELFCHECK_FAIL bash -n"; exit 1; }
BEFORE=$(timeout 60 ssh orchard 'squeue -u jjyeung -h -o %i | sort' 2>/dev/null)
{ echo 'export S2_BUNDLE_URI_STANDIN=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/consolidated_bundle'
  echo 'export S2_BUNDLE_SHA256_STANDIN=5529a5a3cf663e956210cb0927dbcc86b27595812e64df3537e83b9716f07385'
  cat "$D/submit_s3_v12b_cov.sh"; } | timeout 120 ssh orchard 'MODE=dry bash -s' > "$OUT" 2> "$OUT.err"
RC=$?
AFTER=$(timeout 60 ssh orchard 'squeue -u jjyeung -h -o %i | sort' 2>/dev/null)
FIRST=$(grep -v -E '^\s*$|^WARN|NumPy|tcp_upload|increasing_the_tcp' "$OUT" | head -1)
NEW=$(comm -13 <(echo "$BEFORE") <(echo "$AFTER") | tr '\n' ' ')
echo "rc=$RC first_line='$FIRST' new_jobs='${NEW}'"
if [ "$RC" = 0 ] && [ "$FIRST" = "DRY RUN (not submitted):" ] && [ -z "${NEW// /}" ]; then echo SELFCHECK_PASS; else echo SELFCHECK_FAIL; exit 1; fi
