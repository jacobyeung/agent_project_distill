#!/usr/bin/env bash
# Submit the fallback rerun s3_v12b_cov_r2 ONCE (no retry, no hold). FOR THE ORCHESTRATOR; this lane never runs it.
#   bash submit_once_r2.sh            -> after 178629 has left the queue without a usable checkpoint (case c)
#   bash submit_once_r2.sh afternotok -> NOW, pre-queued with --dependency=afternotok:178629 (starts only if 178629 ends
#                                        in TIMEOUT/FAILED/CANCELLED; if 178629 COMPLETES the r2 job stays pending forever
#                                        with DependencyNeverSatisfied and must be taken out of the queue by the orchestrator)
# Refuses if: logs/s3_v12b_cov_r2_submit.txt exists; the GCS salvage check of s3_v12b_cov says SALVAGE_COMPLETE (use that
# checkpoint instead); the r2 output or live-log prefix holds any object; an a15_s3_r2 job is already queued;
# plain mode: 178629 is still in the queue or sacct says COMPLETED; afternotok mode: 178629 is not RUNNING.
# One ssh session for the queue checks and the submission.
set -u
MODEARG="${1:-plain}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
D="${WS}/stage/s3_v12b_timelimit"; F="${D}/submit_s3_v12b_cov_r2.sh"
REC="${WS}/logs/s3_v12b_cov_r2_submit.txt"; RAW="${D}/submit_r2_raw.out"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
[ -e "$REC" ] || [ -e "$RAW" ] && { echo "REFUSE: $REC or $RAW exists (already submitted?)"; exit 3; }
case "$MODEARG" in plain) DEP="";; afternotok) DEP=178629;; *) echo "usage: $0 [plain|afternotok]"; exit 2;; esac
if [ -z "$DEP" ]; then
  V=$(bash "${D}/salvage_check_gcs.sh" s3_v12b_cov 178629 2>/dev/null | tail -1)
  echo "salvage check of s3_v12b_cov: ${V}"
  [ "$V" = SALVAGE_COMPLETE ] && { echo "REFUSE: 178629's checkpoint is complete on GCS; use it (no rerun)"; exit 3; }
  [ "$V" = NOTHING_DURABLE ] || [ "$V" = SALVAGE_PARTIAL ] || { echo "REFUSE: salvage check inconclusive: ${V}"; exit 3; }
fi
for u in gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v12b_cov_r2 gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v12b_cov_r2; do
  e=$("$G" storage ls "${u}/**" 2>&1 >/dev/null); rc=$?
  [ "$rc" != 0 ] && echo "$e" | grep -q 'matched no objects' || { echo "REFUSE: ${u}/ not confirmed empty (rc=$rc)"; exit 3; }
done
T_UTC=$(date -u +%FT%TZ); T_ET=$(TZ=America/New_York date '+%F %T %Z')
{
  echo 'Q=$(squeue -u jjyeung -h -o "%i|%j|%T|%Q|%r"); S=$(sacct -j 178629 -X -n -P -o State | head -1)'
  echo 'echo "QUEUE:"; echo "$Q"; echo "SACCT_178629=$S"'
  echo 'if echo "$Q" | grep -q "|a15_s3_r2|"; then echo "REFUSE: a15_s3_r2 already queued"; exit 3; fi'
  if [ -z "$DEP" ]; then
    echo 'if echo "$Q" | grep -q "^178629|"; then echo "REFUSE: 178629 still in queue"; exit 3; fi'
    echo 'case "$S" in COMPLETED*) echo "REFUSE: 178629 COMPLETED; no rerun"; exit 3;; esac'
  else
    echo 'echo "$Q" | grep -q "^178629|a15_s3_final|RUNNING|" || { echo "REFUSE: 178629 not RUNNING (afternotok mode)"; exit 3; }'
  fi
  echo 'echo "NOTE pending adv_4gpu_qos jobs that compete for the one 4-GPU-per-user slot:"; echo "$Q" | grep -E "QOSMaxNodePerUserLimit|Priority" | grep -v "|a15_s3_r2|" || true'
  echo "MODE=submit R2_AFTERNOTOK='${DEP}' bash -s <<'R2_SCRIPT_END'"
  cat "$F"
  echo 'R2_SCRIPT_END'
  echo 'echo "SUBMIT_RC=$?"'
  echo 'squeue -u jjyeung -h -n a15_s3_r2 -o "AFTER %i|%j|%T|%Q|%r|%l"'
} | timeout 150 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' > "$RAW" 2>&1
rc=$?
JOBID=$(grep -E '^[0-9]+(;[A-Za-z0-9_-]+)?$' "$RAW" | tail -1 | cut -d';' -f1)
grep -v -E 'NumPy|cloud.google.com/iap|^WARNING|^$|increasing the performance' "$RAW" | tail -25
if [ -n "$JOBID" ]; then
  { echo "JOB_ID=${JOBID}"; echo "submitted_utc=${T_UTC}"; echo "submitted_et=${T_ET}"; echo "mode=${MODEARG} afternotok=${DEP:-none}";
    echo "run_id=s3_v12b_cov_r2 steps=1000 time=08:00:00 gcs_out=gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v12b_cov_r2";
    echo "submit_script=${F}"; echo "ssh_rc=${rc}"; } > "$REC"
  echo "JOB_ID=${JOBID} (record ${REC})"
else
  echo "NO_JOB_ID ssh_rc=${rc} (see ${RAW})"
fi
