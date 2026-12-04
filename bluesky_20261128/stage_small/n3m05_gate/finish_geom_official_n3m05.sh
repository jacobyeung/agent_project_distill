#!/usr/bin/env bash
# Detached finisher for N3's official T4(iii) geometry attempt (lane spatial_v2_v11/n3m05_gate_prep).
#   setsid nohup bash finish_geom_official_n3m05.sh <jobid> <label> >> logs/n3m05_gate/finish_geom_<jobid>.log 2>&1 < /dev/null &
# Waits for the gate's own watchdog (stage/gate_v2/watchdog_v2_1.sh) to end logs/gate_v2/watch_<jobid>_status.txt with
# WATCH_EXIT; if that watchdog is dead it polls sacct itself (one ssh per 2 min). Then downloads the three small geometry
# JSONs of the candidate and of v1.1 (pinned digests), checks the launcher-record binding the derived verdict tool applies
# (summary label, body gate_job_body_v2_1, job id = the one line in logs/gate_v2/watch_jobs_v2_1.txt), and runs the
# frozen comparator stage/gate_v3/geom_compare_v3.py. Writes GEOM_OFFICIAL_RESULT <PASS|FAIL|INVALID|...> to the status
# file. Opens nothing of R1-dev. Never cancels, holds or modifies any job. Deletes nothing.
set -uo pipefail
JOB="${1:?jobid}"; LABEL="${2:?label}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
ST="${WS}/logs/n3m05_gate/status.txt"
WST="${WS}/logs/gate_v2/watch_${JOB}_status.txt"
WPID="${WS}/logs/gate_v2/watchdog_v2_1.pid"
GWATCH="${WS}/logs/gate_v2/watch_jobs_v2_1.txt"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
CSHA=3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129
V11SHA=9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad
D="${WS}/logs/n3m05_gate/geom_${JOB}"; mkdir -p "${D}/cand" "${D}/v11"
echo $$ > "${WS}/logs/n3m05_gate/finish_geom_${JOB}.pid"
now() { TZ=America/New_York date '+%Y-%m-%d %H:%M:%S'; }
say() { echo "$(now) EST $*" >> "${ST}"; echo "$(now) EST $*"; }
STATE=""; t0=$(date +%s); last_own=0
while true; do
  if [ -f "${WST}" ] && grep -q '^WATCH_EXIT' "${WST}"; then STATE=$(grep '^WATCH_EXIT' "${WST}" | tail -1); break; fi
  if ! { [ -f "${WPID}" ] && kill -0 "$(cat "${WPID}")" 2>/dev/null; }; then
    if [ $(( $(date +%s) - last_own )) -ge 120 ]; then
      last_own=$(date +%s)
      s=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard "sacct -j ${JOB} -X -n -P -o State,ExitCode,Elapsed" 2>/dev/null | head -1)
      echo "$(now) own poll (gate watchdog not alive): ${s:-<no answer>}"
      case "${s}" in COMPLETED*|FAILED*|CANCELLED*|TIMEOUT*|OUT_OF_ME*|NODE_FAIL*|PREEMPTED*|BOOT_FAIL*|DEADLINE*) STATE="OWN_SACCT ${s}"; break;; esac
    fi
  fi
  if [ $(( $(date +%s) - t0 )) -gt $(( 36 * 3600 )) ]; then say "GEOM_OFFICIAL_RESULT PENDING job ${JOB}: finisher gave up after 36 h without a terminal state"; exit 1; fi
  sleep 60
done
echo "$(now) terminal: ${STATE}"
case "${STATE}" in
  *COMPLETED*) ;;
  *) say "GEOM_OFFICIAL_RESULT INFRA_FAILED job ${JOB} (${STATE}); an unchanged re-run is attempt 2 under a new label (A3.2), lane's call per brief"; exit 1;;
esac
B="gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2"
ok=1
for f in geom_summary.json geom_k1_heldout.json geom_hab90_per_episode.json; do
  "${G}" storage cp "${B}/${LABEL}/geom_v2_1/${f}" "${D}/cand/${f}" >/dev/null 2>&1 || ok=0
  "${G}" storage cp "${B}/v11_9d0dbf45/geom_v2_1/${f}" "${D}/v11/${f}" >/dev/null 2>&1 || ok=0
done
[ "${ok}" = 1 ] || { say "GEOM_OFFICIAL_RESULT PENDING job ${JOB}: download failed (transport); re-run this finisher"; exit 1; }
sha() { sha256sum "$1" | cut -c1-64; }
REF=1
[ "$(sha "${D}/v11/geom_summary.json")" = 9abfd3064d26ae9bf80c08efaa0f613618532d4e1581d0be7b83eebfbd4cb51b ] || REF=0
[ "$(sha "${D}/v11/geom_k1_heldout.json")" = d81e2689e9d71b52c208d5403b427c301b4d10d506bbed511bba92a6e2e63426 ] || REF=0
[ "$(sha "${D}/v11/geom_hab90_per_episode.json")" = 25380ca83ede916ee37ec9c301d1f2d20b216d1b38c4c431eb2d58e604981baf ] || REF=0
TOLF="${WS}/stage/r0dev_eval/code/spatial_v2/eval_g3_gate.py"
[ "$(sha "${TOLF}")" = 7d423ff18520d5e737ea32eaf4698c021728388b9b89adec3dea58c128a31bb3 ] || REF=0
[ "${REF}" = 1 ] || { say "GEOM_OFFICIAL_RESULT PENDING job ${JOB}: v1.1 reference or tolerance file differs from its pinned digest"; exit 1; }
BIND=$("${PY}" -B -I -c 'import json,sys
d=json.load(open(sys.argv[1])); lab=sys.argv[2]; j=str(d.get("job"))
rows=[l.split() for l in open(sys.argv[3]).read().splitlines()]
ok=d.get("label")==lab and d.get("body")=="gate_job_body_v2_1" and j.isdigit() and j==sys.argv[4] and sum(1 for r in rows if len(r)>=3 and r[1]==lab and r[2]=="geom")==1 and any(len(r)>=3 and r[0]==j and r[1]==lab and r[2]=="geom" for r in rows)
print("BOUND" if ok else "UNBOUND")' "${D}/cand/geom_summary.json" "${LABEL}" "${GWATCH}" "${JOB}" 2>/dev/null || echo UNREADABLE)
"${PY}" -B -I "${WS}/stage/gate_v3/geom_compare_v3.py" --candidate-dir "${D}/cand" --v11-dir "${D}/v11" --gate-script "${TOLF}" --out "${D}/geom_verdict.json" > "${D}/geom_compare.out" 2>&1
rc=$?
V=$("${PY}" -B -I -c 'import json,sys; d=json.load(open(sys.argv[1])); v=d.get("verdict"); print(v if d.get("candidate_bundle_sha256")==sys.argv[2] and str(d.get("v11_bundle_sha256","")).startswith(sys.argv[3]) else "INVALID(sha)")' "${D}/geom_verdict.json" "${CSHA}" "${V11SHA}" 2>/dev/null || echo UNREADABLE)
[ "${BIND}" = BOUND ] || V="INVALID(${BIND}: summary label/body/job not the launcher-recorded job)"
say "GEOM_OFFICIAL_RESULT ${V} job ${JOB} label ${LABEL} (T4(iii) attempt1 for sha 3c1d7039b7b02621; stage/gate_v3/geom_compare_v3.py rc=${rc} against v1.1's pinned job-178441 files; binding ${BIND}; verdict ${D}/geom_verdict.json; compare output ${D}/geom_compare.out)"
