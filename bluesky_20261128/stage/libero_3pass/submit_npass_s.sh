#!/usr/bin/env bash
# N passes through the Spatial-V2 evaluation path S (fallback route of protocol section 2.4; the preferred route is
# the K-compatible adapter, not built yet). One 4-GPU `advanced` job per client seed, HELD and --no-requeue, both suites
# (EVAL_CELLS default: libero_spatial:50 then plus_camera:libero_spatial), EVAL_WORKERS=4, a fresh policy process per
# worker and cell. Lane spatial_v2_v11/libero_three_pass_protocol. Run on trinity-2-18 from bluesky_20261128/:
#   bash stage/libero_3pass/submit_npass_s.sh <vla_bundle_uri> <weights_sha256> <7|8|9> <attempt> dry
#   bash stage/libero_3pass/submit_npass_s.sh <vla_bundle_uri> <weights_sha256> <7|8|9> <attempt> submit
# <vla_bundle_uri> = gs://.../vla_libero/spatial_v2/<run>/vla_consolidated_bundle exported by the N fine-tune;
# <weights_sha256> = its dtype_manifest.json weights_sha256 (checked here before submission).
# Code: vla_libero_s2_eval_3pass_v1.tar.zst (sha256 55b1bed0...) = the live vla_libero_s2_code_v1 (a89f2e0f...) plus one
# line in eval_spatial_v2_libero.py: env.seed(seed*1000003 + task_id*1000 + trial) before every env.reset(), the same
# per-episode scene seed as the kit's vl_eval_3p.py (diff stage/libero_3pass/s_eval/eval_3pass_v1.diff).
# Renderer: MUJOCO_GL=osmesa (K's renderer). Time limit 08:00:00: two cells of about 1.7-2.1 h each at 4 workers [I, from
# about 1 min per episode in smoke 177439 and K's 0.5 s per step] plus four staggered cold loads per cell.
# BEFORE USE (protocol 2.4): the CPU-only fixture-fingerprint probe comparing K and S on the 40 fixed episodes.
set -uo pipefail
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128 || exit 2
URI="${1:?vla bundle uri}"; WSHA="${2:?weights sha256}"; SEED="${3:?seed}"; ATT="${4:?attempt}"; MODE="${5:?dry|submit}"
URI="${URI%/}"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
HELPER=stage/libero_3pass/orchard_submit_gcs_ft.sh
L=logs/libero_3pass
CODE_TAR=gs://cmu-gpucloud-jjyeung/vla_libero/libero_3pass_20261201/code/vla_libero_s2_eval_3pass_v1.tar.zst
CODE_SHA=55b1bed0ce29459ee371ff10f84e7ec1ecd6da9c618042e2dfdca8f8d29ef936
S3_TAR=gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst
S3_SHA=159e269ea92bfb5940f50d97210cb3a9f966d334e0dfffce0a9dd7912324ef0b
TL=08:00:00
die() { echo "NPASS_CHECK_FAIL $*"; exit 1; }
[[ "${URI}" =~ ^gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/([A-Za-z0-9_.-]+)/vla_consolidated_bundle$ ]] || die "uri ${URI}"
RUNDIR="${BASH_REMATCH[1]}"
[[ "${WSHA}" =~ ^[0-9a-f]{64}$ ]] || die "weights sha256"
case "${SEED}" in 7|8|9|10|11|12) ;; *) die "seed ${SEED} is not a protocol seed" ;; esac
case "${ATT}" in 1|2) ;; *) die "attempt ${ATT}" ;; esac
case "${MODE}" in dry|submit) ;; *) die "mode ${MODE}" ;; esac
S8="${WSHA:0:8}"
TAG="n_${S8}_s${SEED}_a${ATT}"
NAME="a15_lb3n_${S8}s${SEED}a${ATT}"
OUT="gs://cmu-gpucloud-jjyeung/vla_libero/libero_3pass_20261201/n_eval/${RUNDIR}_${TAG}"
LIVE="gs://cmu-gpucloud-jjyeung/vla_libero/libero_3pass_20261201/live/${TAG}"
STAMPT=$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "${L}"
echo "NPASS_PLAN uri=${URI} sha=${WSHA} seed=${SEED} out=${OUT} live=${LIVE} job=${NAME} time=${TL} mode=${MODE}"

TMPD=$(mktemp -d "${L}/npchk.XXXXXX")
for f in dtype_manifest.json model_config.json action_norm.json; do
  "${G}" storage cp "${URI}/${f}" "${TMPD}/${f}" > /dev/null 2>&1 || die "cannot read ${URI}/${f}"
done
"${PY}" -B -I - "${TMPD}" "${WSHA}" <<'PY' || die "bundle check failed"
import json, os, sys
d, want = sys.argv[1], sys.argv[2]
dm = json.load(open(os.path.join(d, "dtype_manifest.json")))
an = json.load(open(os.path.join(d, "action_norm.json")))
print(f"  dtype_manifest weights_sha256={dm.get('weights_sha256')} weights_file={dm.get('weights_file')}; action_norm keys={sorted(an)[:6]}")
sys.exit(0 if dm.get("weights_sha256") == want and an else 1)
PY
LS_OUT=$("${G}" storage ls "${OUT}/" 2>&1); LS_RC=$?
[ "${LS_RC}" -ne 0 ] || die "output prefix ${OUT}/ is not empty"
printf '%s\n' "${LS_OUT}" | grep -q "matched no objects" || die "cannot tell whether ${OUT}/ is empty: ${LS_OUT}"
[ "$("${G}" storage cat "${CODE_TAR}.sha256" 2>/dev/null | awk '{print $1}')" = "${CODE_SHA}" ] || die "code sidecar"
echo "NPASS_CHECK_OK bundle sha, non-empty action_norm.json, empty output prefix, code sidecar"

ENVBLOCK="set -uo pipefail
unset BATCH_SIZE CODE_ROOT E_LB E_SV EVAL_CELLS EVAL_GPUS EVAL_MAX_EPISODES_PER_TASK EVAL_MAX_TASKS EVAL_ONLY_BUNDLE_GCS \\
  EVAL_PYTHON_BIN EVAL_WORKERS EVAL_WORKER_STAGGER_MODE EVAL_WORKER_STAGGER_S FAST_DELTANET_BACKEND ACTION_EXIT_LAYER \\
  GCS_LIVE_LOG_URI GCS_OUT_PREFIX GCS_SEALED_BUNDLE MUJOCO_GL PYOPENGL_PLATFORM PLUS_CAMERA_IDS_JSON ORCHARD_PROJECT \\
  ORCHARD_LIBERO_ROOT PYTHON_BIN RUN_EVAL RUN_ID SEED STEPS SUBSET SYNTHETIC_SMOKE WORK_ROOT GCS_CODE_TAR GCS_EXTRA_CODE_TAR \\
  SBATCH_EXTRA ORCH_SUBMIT_DRY_RUN EXPECT_CODE_TAR_SHA256 EXPECT_EXTRA_CODE_TAR_SHA256 EXPECT_SEALED_WEIGHTS_SHA256 PYTHONPATH
export RUN_ID=lb3p_${TAG} EVAL_ONLY_BUNDLE_GCS=${URI} SEED=${SEED} EVAL_WORKERS=4 MUJOCO_GL=osmesa PYOPENGL_PLATFORM=osmesa \\
  GCS_OUT_PREFIX=${OUT} GCS_LIVE_LOG_URI=${LIVE} GCS_CODE_TAR=${CODE_TAR} GCS_EXTRA_CODE_TAR=${S3_TAR} \\
  EXPECT_CODE_TAR_SHA256=${CODE_SHA} EXPECT_EXTRA_CODE_TAR_SHA256=${S3_SHA} \\
  SBATCH_EXTRA=\"-J ${NAME} --time=${TL} --no-requeue --hold\""
TESTONLY="sbatch --test-only --job-name=a15_cot_apvla2 --partition=advanced --qos=adv_4gpu_qos --nodes=1 --ntasks=1 --mem=512G --gpus-per-node=4 --cpus-per-task=32 --time=18:00:00 -J ${NAME} --time=${TL} --no-requeue --hold --wrap true"
{
  printf '%s\n' "${ENVBLOCK}"
  echo "before=\"\$(squeue -u jjyeung -h -o '%i' | sort -n | tr '\n' ' ')\""
  echo "ORCH_SUBMIT_DRY_RUN=1 bash -s vla_libero_s2 <<'HELPER_EOF'"
  cat "${HELPER}"
  echo "HELPER_EOF"
  echo 'echo "HELPER_DRY_RC=$?"'
  echo 'echo "ENV EVAL_ONLY_BUNDLE_GCS=${EVAL_ONLY_BUNDLE_GCS} SEED=${SEED} EVAL_WORKERS=${EVAL_WORKERS} MUJOCO_GL=${MUJOCO_GL} GCS_OUT_PREFIX=${GCS_OUT_PREFIX} GCS_CODE_TAR=${GCS_CODE_TAR} EXPECT_CODE_TAR_SHA256=${EXPECT_CODE_TAR_SHA256}"'
  echo "echo \"TESTONLY \$(${TESTONLY} 2>&1 | tr '\n' ' ')\""
  echo "after=\"\$(squeue -u jjyeung -h -o '%i' | sort -n | tr '\n' ' ')\""
  echo 'echo "SQUEUE_BEFORE ${before}"; echo "SQUEUE_AFTER ${after}"'
} > "${L}/npass_${TAG}_${STAMPT}_dry_remote.sh"
{
  printf '%s\n' "${ENVBLOCK}"
  echo "bash -s vla_libero_s2 <<'HELPER_EOF'"
  cat "${HELPER}"
  echo "HELPER_EOF"
  echo 'echo "SUBMIT_RC=$?"'
  echo "squeue -u jjyeung -h -o '%i %P %j %T %R %l' | grep -F ${NAME}"
} > "${L}/npass_${TAG}_${STAMPT}_submit_remote.sh"

timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < "${L}/npass_${TAG}_${STAMPT}_dry_remote.sh" > "${L}/npass_${TAG}_${STAMPT}_dry.out" 2>&1; RC=$?
echo "NPASS_DRY ssh rc=${RC} output ${L}/npass_${TAG}_${STAMPT}_dry.out"
[ "${RC}" -eq 0 ] || die "dry-run ssh failed (rc ${RC})"
"${PY}" -B -I - "${L}/npass_${TAG}_${STAMPT}_dry.out" "${NAME}" "${TL}" "${URI}" "${SEED}" "${OUT}" "${CODE_TAR}" "${CODE_SHA}" <<'PY' || die "dry-run self-check failed"
import re, sys
txt = open(sys.argv[1]).read().splitlines()
name, tl, uri, seed, out, ctar, csha = sys.argv[2:9]
noise = re.compile(r"^(WARNING:|To increase the performance|please see https|\s*$)")
lines = [l for l in txt if not noise.match(l)]
fails = []
if not lines or lines[0] != "DRY RUN (not submitted):": fails.append(f"first non-warning line {lines[0] if lines else None!r}")
cmd = " ".join(next((l for l in lines if l.lstrip().startswith("sbatch")), "").split())
for want in ["--partition=advanced", "--qos=adv_4gpu_qos", "--gpus-per-node=4", "--hold", "--no-requeue", f"-J {name}"]:
    if want not in cmd: fails.append(f"missing {want}")
t = re.findall(r"--time=(\S+)", cmd)
if not t or t[-1] != tl: fails.append(f"last --time {t[-1:]}")
if [l for l in lines if l.startswith("HELPER_DRY_RC=")] != ["HELPER_DRY_RC=0"]: fails.append("helper rc")
env = next((l for l in lines if l.startswith("ENV ")), "")
got = dict(kv.split("=", 1) for kv in env.split()[1:] if "=" in kv)
want = {"EVAL_ONLY_BUNDLE_GCS": uri, "SEED": seed, "EVAL_WORKERS": "4", "MUJOCO_GL": "osmesa", "GCS_OUT_PREFIX": out,
        "GCS_CODE_TAR": ctar, "EXPECT_CODE_TAR_SHA256": csha}
for k, v in want.items():
    if got.get(k) != v: fails.append(f"env {k}={got.get(k)!r}, want {v!r}")
to = next((l for l in lines if l.startswith("TESTONLY")), "")
if "to start at" not in to or "error" in to.lower() or "partition advanced" not in to: fails.append(f"--test-only: {to[:200]}")
if not any(l.startswith("SQUEUE_BEFORE ") for l in lines) or not any(l.startswith("SQUEUE_AFTER ") for l in lines): fails.append("missing squeue snapshot")
b = set(next((l for l in lines if l.startswith("SQUEUE_BEFORE")), "x").split()[1:])
a = set(next((l for l in lines if l.startswith("SQUEUE_AFTER")), "x").split()[1:])
if a - b: fails.append(f"new job ids during the dry run: {sorted(a - b)}")
print("  DRYRUN_CHECK", "PASS" if not fails else "FAIL " + "; ".join(fails))
sys.exit(1 if fails else 0)
PY
echo "NPASS_CHECK_OK dry run self-check passed"
if [ "${MODE}" = dry ]; then echo "NPASS_DRY_DONE ${TAG} (nothing submitted)"; exit 0; fi
timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < "${L}/npass_${TAG}_${STAMPT}_submit_remote.sh" > "${L}/npass_${TAG}_${STAMPT}_submit.out" 2>&1; RC=$?
echo "NPASS_SUBMIT ssh rc=${RC} output ${L}/npass_${TAG}_${STAMPT}_submit.out"
JOB=$(grep -E '^[0-9]+$' "${L}/npass_${TAG}_${STAMPT}_submit.out" | head -1)
echo "$(TZ=America/New_York date '+%F %T %Z') tag=${TAG} job=${JOB:-NONE} name=${NAME} uri=${URI} sha=${WSHA} out=${OUT}" >> "${L}/npass_submissions.txt"
[ -n "${JOB}" ] || die "no job id; check squeue before any retry"
echo "NPASS_SUBMITTED job=${JOB} (held). Release: scontrol release ${JOB}"
