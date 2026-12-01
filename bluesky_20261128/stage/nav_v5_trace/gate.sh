#!/usr/bin/env bash
# Completion-marker gate for the step-300 trace jobs (runs on Trinity; GCS through gcloud_orchard.sh only, read-only).
# Passes (exit 0, last line `GATE_PASSED <prefix>/TRAIN_COMPLETE`) only if, under the fine-tune's output prefix:
#   1. TRAIN_COMPLETE exists (train_nav_vla.py writes it at the end; the launcher uploads it after final_bundle/),
#   2. run_summary.json says status TRAIN_COMPLETE and steps == <expected steps>,
#   3. final_bundle/ holds policy_weights.safetensors, nav_policy_config.json and dtype_manifest.json.
# Otherwise prints `GATE_REFUSED: <reason>` and exits 3.
# Usage: gate.sh [<run prefix gs://...> <expected steps>]   (default: the fine-tune of job 178487, 300 steps)
set -uo pipefail
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
RUN="${1:-gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v5test_onpolicy_s17_k300}"
STEPS="${2:-300}"
RUN="${RUN%/}"
case "${RUN}" in gs://cmu-gpucloud-jjyeung/nav_e2e_vla/*) ;; *) echo "GATE_REFUSED: bad prefix ${RUN}"; exit 3;; esac
if ! timeout 120 "$G" storage ls "${RUN}/TRAIN_COMPLETE" >/dev/null 2>&1; then
  echo "GATE_REFUSED: completion marker missing: ${RUN}/TRAIN_COMPLETE"; exit 3
fi
SUMMARY="$(timeout 120 "$G" storage cat "${RUN}/run_summary.json" 2>/dev/null)" || { echo "GATE_REFUSED: cannot read ${RUN}/run_summary.json"; exit 3; }
CHECK="$(printf '%s' "${SUMMARY}" | python3 -c '
import json, sys
d = json.loads(sys.stdin.read())
want = int(sys.argv[1])
ok = d.get("status") == "TRAIN_COMPLETE" and d.get("steps") == want
print(("OK" if ok else "BAD") + " status=%s steps=%s nonfinite_steps=%s final_loss=%s" % (d.get("status"), d.get("steps"), d.get("nonfinite_steps"), d.get("final_loss")))
' "${STEPS}" 2>&1)" || CHECK="BAD unreadable run_summary.json"
case "${CHECK}" in OK*) ;; *) echo "GATE_REFUSED: run_summary.json ${CHECK} (want steps=${STEPS})"; exit 3;; esac
LIST="$(timeout 120 "$G" storage ls "${RUN}/final_bundle/" 2>/dev/null)" || { echo "GATE_REFUSED: cannot list ${RUN}/final_bundle/"; exit 3; }
for f in policy_weights.safetensors nav_policy_config.json dtype_manifest.json; do
  printf '%s\n' "${LIST}" | grep -q "/final_bundle/${f}\$" || { echo "GATE_REFUSED: ${RUN}/final_bundle/${f} missing"; exit 3; }
done
echo "gate: ${RUN}/TRAIN_COMPLETE present; run_summary ${CHECK#OK }; final_bundle files present"
echo "GATE_PASSED ${RUN}/TRAIN_COMPLETE"
