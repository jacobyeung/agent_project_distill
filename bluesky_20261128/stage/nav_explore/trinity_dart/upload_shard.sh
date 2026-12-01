#!/usr/bin/env bash
# Lane nav_explore_followup: upload one Trinity DART shard directory to a NEW GCS prefix, one file at a time through
# `pv -L 8m` (8 MB/s cap), COLLECT_COMPLETE last, then compare the remote listing with the local file list.
# Usage: upload_shard.sh <local run dir (t0)> <gcs prefix (gs://.../dart_collect/dart_t0)>
# Refuses a prefix that already has objects. Read-only locally. No deletion.
set -uo pipefail
SRC="$1"; DST="${2%/}"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
cd /tmp || exit 2
if timeout 120 ${G} storage ls "${DST}/" 2>/dev/null | grep -q '^gs://'; then echo "FATAL: ${DST} is not empty" >&2; exit 3; fi
cd "${SRC}" || exit 2
files=$(find onpolicy_shard -type f | sort; ls w0_meta.json w0_parity_check.json w0_parity_eval.jsonl w0_parity_train.jsonl w0_episodes.jsonl)
n=0
for f in ${files}; do
  pv -q -L 8m "${f}" | timeout 300 ${G} storage cp - "${DST}/${f}" >/dev/null 2>&1 || { echo "FATAL: upload failed ${f}" >&2; exit 4; }
  n=$((n + 1))
done
remote=$(timeout 300 ${G} storage ls -r "${DST}/**" 2>/dev/null | grep -c '^gs://')
[ "${remote}" = "${n}" ] || { echo "FATAL: remote has ${remote} objects, uploaded ${n}" >&2; exit 5; }
timeout 120 ${G} storage cp COLLECT_COMPLETE "${DST}/COLLECT_COMPLETE" >/dev/null 2>&1 || { echo "FATAL: COLLECT_COMPLETE upload failed" >&2; exit 6; }
echo "UPLOADED ${n} files + COLLECT_COMPLETE to ${DST}"
