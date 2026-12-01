#!/usr/bin/env bash
# Submit Stage-3 s3_v12b_cov ONCE from the filled copy (no retry, no hold). Refuses if:
#   - logs/s3_v12b_cov_submit.txt or the raw output exists (already submitted?),
#   - job 178405 is still in the queue,
#   - squeue already holds a job named a15_s3_final for jjyeung,
#   - the output or live-log prefix on GCS holds any object (or the listing fails),
#   - the filled copy lacks the expected hash.
#   bash submit_once_s3_v12b.sh <64-hex parent weights_sha256>
set -u
H="${1:?hash}"
[[ "$H" =~ ^[0-9a-f]{64}$ ]] || { echo "bad hash"; exit 2; }
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
D="${WS}/stage/s3_v12b_launch"; F="${D}/submit_s3_v12b_cov_filled.sh"
REC="${WS}/logs/s3_v12b_cov_submit.txt"; RAW="${D}/submit_raw.out"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
[ -e "$REC" ] || [ -e "$RAW" ] && { echo "REFUSE: $REC or $RAW exists (already submitted?)"; exit 3; }
grep -q "^S2_BUNDLE_SHA256_PLACEHOLDER=\"${H}\"$" "$F" || { echo "REFUSE: $F does not carry hash $H"; exit 3; }
q=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'squeue -u jjyeung -h -o "%i|%j|%T"; echo SQRC=$?' 2>/dev/null)
echo "$q" | grep -q '^SQRC=0$' || { echo "REFUSE: squeue failed"; exit 3; }
echo "$q" | grep -q '^178405|' && { echo "REFUSE: 178405 still in queue"; exit 3; }
echo "$q" | grep -q '|a15_s3_final|' && { echo "REFUSE: an a15_s3_final job already exists: $(echo "$q" | grep '|a15_s3_final|')"; exit 3; }
for u in gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v12b_cov gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v12b_cov; do
  e=$("$G" storage ls "${u}/**" 2>&1 >/dev/null); rc=$?
  [ "$rc" != 0 ] && echo "$e" | grep -q 'matched no objects' || { echo "REFUSE: ${u}/ not confirmed empty (rc=$rc)"; exit 3; }
done
T_UTC=$(date -u +%FT%TZ); T_ET=$(TZ=America/New_York date '+%F %T %Z')
timeout 120 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'MODE=submit bash -s' < "$F" > "$RAW" 2>&1
rc=$?
JOBID=$(grep -E '^[0-9]+(;[A-Za-z0-9_-]+)?$' "$RAW" | tail -1 | cut -d';' -f1)
echo "JOB_ID=${JOBID:-<none>} submitted_utc=${T_UTC} submitted_et=${T_ET} ssh_rc=${rc}"
grep -v -E 'NumPy|cloud.google.com/iap|^WARNING|^$|increasing the performance' "$RAW" | tail -5
