#!/usr/bin/env bash
# Read-only check of what a Stage-3 run left on durable storage (GCS) after its job ended. Runs on Trinity; GCS listings and
# small-object reads only (no weights download); touches no job and writes only under logs/s3_v12b_timelimit/salvage_<run>/.
#   bash salvage_check_gcs.sh [run_id=s3_v12b_cov] [job_id=178629]
# Verdict (last line):
#   SALVAGE_COMPLETE  every object the launcher uploads is present, weights >= 40 GB, and manifest / .sha256 sidecar /
#                     cold_reload_receipt agree on one weights SHA-256 with cold reload ok -> this IS the run's checkpoint
#                     (only the launcher's final ls/du check was cut off; this script redoes it).
#   SALVAGE_PARTIAL   some objects present but not all, or hashes disagree -> not usable; rerun (submit_s3_v12b_cov_r2.sh).
#   NOTHING_DURABLE   no object under the output prefix -> rerun (submit_s3_v12b_cov_r2.sh).
set -u
RUN="${1:-s3_v12b_cov}"; JOB="${2:-178629}"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
P="gs://cmu-gpucloud-jjyeung/spatial_v2/${RUN}"
LIVE="gs://cmu-gpucloud-jjyeung/orchard_live_logs/${RUN}/job_${JOB}"
D="${WS}/logs/s3_v12b_timelimit/salvage_${RUN}"; mkdir -p "$D"
echo "check $(TZ=America/New_York date '+%F %T %Z') prefix=${P}"
timeout 120 "$G" storage ls -l "${P}/**" > "$D/listing.txt" 2> "$D/listing.err"; lrc=$?
n=$(grep -c 'gs://' "$D/listing.txt" || true)
echo "objects=${n} ls_rc=${lrc}"
timeout 60 "$G" storage cat "${LIVE}.out" > "$D/live.out" 2>/dev/null && {
  echo "live log: $(grep -oE '\[stage3 [0-9]+/[0-9]+\]' "$D/live.out" | tail -1) | $(grep -E '^\[20[0-9-]+T' "$D/live.out" | tail -1 | cut -c1-160)"; }
if [ "${n}" = 0 ]; then
  grep -q 'matched no objects' "$D/listing.err" && { echo "NOTHING_DURABLE"; exit 0; }
  echo "SALVAGE_PARTIAL (listing failed, rc=${lrc}: $(tail -1 "$D/listing.err"))"; exit 0
fi
miss=""
for o in run_summary.json train_log.jsonl config_summary.json live_state_digest.json cold_reload_receipt.json \
         consolidated_bundle/manifest.json consolidated_bundle/dtype_manifest.json consolidated_bundle/model_config.json \
         consolidated_bundle/model_consolidated.safetensors consolidated_bundle/model_consolidated.safetensors.sha256; do
  grep -q " ${P}/${o}\$" "$D/listing.txt" || miss="${miss} ${o}"
done
grep -q " ${P}/consolidated_bundle/tokenizer/" "$D/listing.txt" || miss="${miss} consolidated_bundle/tokenizer/"
[ -z "${miss}" ] || { echo "missing:${miss}"; echo "SALVAGE_PARTIAL"; exit 0; }
bytes=$(grep " ${P}/consolidated_bundle/model_consolidated.safetensors\$" "$D/listing.txt" | awk '{print $1}')
for o in consolidated_bundle/manifest.json consolidated_bundle/model_consolidated.safetensors.sha256 cold_reload_receipt.json; do
  timeout 60 "$G" storage cat "${P}/${o}" > "$D/$(basename "$o")" 2>/dev/null || { echo "cannot read ${o}"; echo SALVAGE_PARTIAL; exit 0; }
done
python3 -I - "$D" "$bytes" <<'PY'
import json, sys, os
d, b = sys.argv[1], int(sys.argv[2])
man = json.load(open(os.path.join(d, "manifest.json")))
side = open(os.path.join(d, "model_consolidated.safetensors.sha256")).read().split()[0]
cr = json.load(open(os.path.join(d, "cold_reload_receipt.json")))
crs = cr.get("weights_sha256")
ok = cr.get("ok", cr.get("status") == "PASS")
print(f"weights_bytes={b} manifest_sha={man.get('weights_sha256')} sidecar_sha={side} cold_reload_sha={crs} cold_reload_ok={ok} "
      f"optimizer_steps={man.get('optimizer_steps')} parent={str(man.get('parent_bundle_sha256'))[:12]}")
good = b >= 40_000_000_000 and man.get("weights_sha256") == side == crs and bool(ok)
print("SALVAGE_COMPLETE" if good else "SALVAGE_PARTIAL")
PY
