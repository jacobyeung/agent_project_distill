#!/usr/bin/env bash
# Read-only comparison of the code-v2 real-model smoke (submit_ckpt_smoke.sh) once jobs B and C have ended.
#   bash stage/libero_resume/smoke_compare.sh <run_id_ab> <run_id_c>
# Reads small GCS files only (train logs, ckpt_events.log, manifests, dtype_manifest.json, live logs); no weights.
# Prints: checkpoint size / write / upload / download+verify times; the RESUMED line; train_log records of A (steps
# 1, 10, 20, copied into B's log from checkpoint 20), B (30) and C (1, 10, 20, 30) side by side with |diff|; and
# whether the exported weights of B and C are bitwise equal (dtype_manifest weights_sha256).
set -uo pipefail
RAB="${1:?run id ab}"; RC="${2:?run id c}"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
B=gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2
LV=gs://cmu-gpucloud-jjyeung/orchard_live_logs
T=$(mktemp -d "/tmp/libero_resume_${USER}/smoke_cmp.XXXXXX")
for r in "${RAB}" "${RC}"; do
  mkdir -p "${T}/${r}"
  for f in train_log.jsonl run_summary.json ckpt_events.log vla_consolidated_bundle/dtype_manifest.json; do
    timeout 120 "${G}" storage cp "${B}/${r}/${f}" "${T}/${r}/$(basename "${f}")" >/dev/null 2>&1 || echo "  (missing ${B}/${r}/${f})"
  done
  for o in $(timeout 120 "${G}" storage ls "${LV}/${r}/" 2>/dev/null | grep -E '\.out$'); do
    timeout 120 "${G}" storage cp "${o}" "${T}/${r}/$(basename "${o}")" >/dev/null 2>&1
  done
done
echo "== GCS checkpoints left for ${RAB}"
timeout 120 "${G}" storage ls -l "${B}/${RAB}/ckpt/**" 2>/dev/null | sed 's/^/  /'
echo "== checkpoint and resume lines from the live logs"
grep -h -E 'CKPT_|RESUMED from|RESUME: |TEST_KILL|\[ckpt_upload' "${T}/${RAB}"/job_*.out 2>/dev/null | sed 's/^/  /'
echo "== train_log (A = steps <= 20 in B's log, copied from checkpoint 20; B = step 30; C = uninterrupted)"
"${PY}" -B -I - "${T}/${RAB}/train_log.jsonl" "${T}/${RC}/train_log.jsonl" "${T}/${RAB}/dtype_manifest.json" "${T}/${RC}/dtype_manifest.json" <<'PY'
import json, sys
def load(p):
    try:
        return {int(r["step"]): r for r in (json.loads(l) for l in open(p) if l.strip())}
    except OSError:
        return {}
ab, c = load(sys.argv[1]), load(sys.argv[2])
keys = ["total_loss", "l_action", "l_contact", "l_pair_cons", "grad_norm", "lr_mult"]
for s in sorted(set(ab) | set(c)):
    who = "A" if s <= 20 else "B"
    row = []
    for k in keys:
        x, y = ab.get(s, {}).get(k), c.get(s, {}).get(k)
        d = abs(x - y) if isinstance(x, (int, float)) and isinstance(y, (int, float)) else None
        row.append(f"{k}={x}|{y}" + (f" d={d:.2g}" if d is not None else ""))
    print(f"  step {s:2d} {who} vs C: " + "  ".join(row))
def wsha(p):
    try:
        return json.load(open(p)).get("weights_sha256")
    except OSError:
        return None
wb, wc = wsha(sys.argv[3]), wsha(sys.argv[4])
print(f"  exported weights sha256: B={wb} C={wc} -> {'BITWISE EQUAL' if wb and wb == wc else 'differ (expected under GPU nondeterminism; judge by the step 1-20 A-vs-C spread)'}")
PY
echo "== files in ${T}"
