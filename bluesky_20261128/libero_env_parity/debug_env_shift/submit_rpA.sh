PKG_URI=gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/debug_env_shift/code/dbg_pkg_v1.tar.gz
PKG_SHA=39062c7d575c37b80591cda01d1cf2cec17fa2f7fdd624fcbe79d870cd24ed84
JOB_BODY=dbg/job_render_parity.sh
JOB_TAG=rpA
DRY=0
#!/bin/bash
# Runs on the Orchard login node (ssh orchard 'bash -s' < this, after the header lines below are substituted).
# Submits ONE CPU-only preempt job (16 CPU, 64G, 45 min, no requeue) that runs a debug_env_shift job body from a
# sha256-verified code package on GCS. Writes nothing to /project or /home: Slurm output goes to node-local /tmp,
# the gcloud config is copied to /tmp, and results go only to gs://.../eval_env_parity_20261130/debug_env_shift/.
# Header (set by the caller): PKG_URI PKG_SHA JOB_BODY JOB_TAG [DRY=1]
set -euo pipefail
: "${PKG_URI:?}" "${PKG_SHA:?}" "${JOB_BODY:?}" "${JOB_TAG:?}"
BASE=gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/debug_env_shift
case "$PKG_URI" in "$BASE"/*) ;; *) echo "FATAL package outside $BASE"; exit 2;; esac
read -r -d '' WRAPSRC <<'WRAP_EOF' || true
set -uo pipefail
W=/tmp/dbgw_${SLURM_JOB_ID}; mkdir -p $W/code $W/home
export HOME=$W/home CLOUDSDK_CONFIG=$W/gcloud_cfg
mkdir -p $CLOUDSDK_CONFIG && cp -r /project/community/jjyeung/gcloud/. $CLOUDSDK_CONFIG/
LIVE=__BASE__/live/__TAG___${SLURM_JOB_ID}.log
echo "WRAP_START $(hostname -s) $(date -u +%FT%TZ) job ${SLURM_JOB_ID}" > $W/wrap.log
gcloud storage cp $W/wrap.log $LIVE >/dev/null 2>&1 || true
if gcloud storage cp __PKG__ $W/pkg.tar.gz >> $W/wrap.log 2>&1 && [ "$(sha256sum $W/pkg.tar.gz | cut -d' ' -f1)" = "__SHA__" ] \
   && tar -xzf $W/pkg.tar.gz -C $W/code; then
  echo "WRAP_CODE_OK" >> $W/wrap.log
  bash $W/code/__BODY__ $W/code __BASE__/__TAG___${SLURM_JOB_ID} $LIVE
  echo "WRAP_BODY_RC=$?" >> $W/wrap.log
else
  echo "WRAP_FATAL code package fetch/verify failed" >> $W/wrap.log
fi
gcloud storage cp $W/wrap.log $LIVE.wrap >/dev/null 2>&1 || true
WRAP_EOF
WRAPSRC=${WRAPSRC//__BASE__/$BASE}; WRAPSRC=${WRAPSRC//__TAG__/$JOB_TAG}; WRAPSRC=${WRAPSRC//__PKG__/$PKG_URI}
WRAPSRC=${WRAPSRC//__SHA__/$PKG_SHA}; WRAPSRC=${WRAPSRC//__BODY__/$JOB_BODY}
B64=$(printf '%s\n' "$WRAPSRC" | base64 -w0)
WRAP="echo ${B64} | base64 -d > /tmp/dbgw_\${SLURM_JOB_ID}.sh; exec bash /tmp/dbgw_\${SLURM_JOB_ID}.sh"
CMD=(sbatch --parsable --job-name=a15_dbg_${JOB_TAG} --account=mt01 --partition=preempt --qos=preempt_qos
     --nodes=1 --ntasks=1 --cpus-per-task=16 --mem=64G --time=00:45:00 --no-requeue
     --output=/tmp/a15_dbg_${JOB_TAG}_%j.out --error=/tmp/a15_dbg_${JOB_TAG}_%j.err --export=ALL --wrap "$WRAP")
echo "host $(hostname -s) $(date -u +%FT%TZ)"
echo "my jobs before:"; squeue -u "$USER" -h -o '%i %P %j %T %M' | grep -E 'a15_dbg_' || echo "  (no a15_dbg_ jobs)"
if [ "${DRY:-0}" = 1 ]; then
  printf 'DRY:'; printf ' %q' "${CMD[@]:0:${#CMD[@]}-1}"; echo " <wrap ${#WRAP} bytes>"; printf '%s\n' "$WRAPSRC"
  "${CMD[@]:0:${#CMD[@]}-2}" --test-only --wrap "$WRAP" 2>&1 | tail -2
  exit 0
fi
JID=$("${CMD[@]}"); echo "SUBMITTED $JID"; squeue -j "$JID" -h -o '%i %P %j %T %M %R' || true
