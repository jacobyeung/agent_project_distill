#!/usr/bin/env bash
# One baseline pass under the three-pass LIBERO protocol (reports/design_libero_three_pass_protocol.md):
# one arm (b0|b1), one client seed (7|8|9), one suite (plus = 376 +Cam episodes | spatial = 500 LIBERO-Spatial), one
# fresh policy server, 1 GPU on Orchard `preempt`, --no-requeue. Lane spatial_v2_v11/libero_three_pass_protocol.
# Run on trinity-2-18 from /scratch/jjyeung/orch_home_distill/bluesky_20261128/:
#   bash stage/libero_3pass/submit_pass.sh <b0|b1> <7|8|9> <plus|spatial> <attempt 1|2> dry      # never submits
#   bash stage/libero_3pass/submit_pass.sh <b0|b1> <7|8|9> <plus|spatial> <attempt 1|2> submit   # dry run, then submit
# submit = Trinity checks, a self-checking dry run (first non-warning line `DRY RUN (not submitted):`, flags in effect,
# `sbatch --test-only` accepted, no new job id in squeue), then one submission in a second ssh session that refuses when
# this lane already has 2 jobs (names a15_lb3p_*) queued or running; then a detached watchdog.
# Code: libero_parity_code_3pass_v2.tar.zst (sha256 7c040904...) = the confirmation job's v3_dbg1 code + the client seed
# + the per-episode scene seed (protocol v2; launcher diff stage/libero_3pass/code_3p_v2_vs_dbg1.diff).
# Time limits: +Cam 01:30:00 (measured 36.0-36.5 min per pass + ~2 min setup, job 178331); Spatial 02:30:00 (estimated
# 60-66 min); the launcher ends a cell 15 min before the job end and uploads what exists.
set -uo pipefail
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128 || exit 2
ARM="${1:?b0|b1}"; SEED="${2:?seed}"; SUITE="${3:?plus|spatial}"; ATT="${4:?attempt}"; MODE="${5:?dry|submit}"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
HELPER=stage/libero_3pass/orchard_submit_parity_3p.sh
L=logs/libero_3pass
CODE_TAR=gs://cmu-gpucloud-jjyeung/vla_libero/libero_3pass_20261201/code/libero_parity_code_3pass_v2.tar.zst
CODE_SHA=7c040904c4ffa7d0fc3c4c8f327232a8d19768e92ef54a27ef65f3e3a74e848f
LOCK=stage/libero_3pass/.ssh.lock; STAMP=stage/libero_3pass/.ssh.stamp
die() { echo "PASS_CHECK_FAIL $*"; exit 1; }
case "${ARM}" in
  b0) CKPT=gs://cmu-gpucloud-jjyeung/vla_libero/B0_spd5_s0_s17_k10_j176727; CRC='+m7Ocg==' ;;
  b1) CKPT=gs://cmu-gpucloud-jjyeung/vla_libero/B1_spd5_s0_s17_k10_j176717; CRC='x/8aeA==' ;;
  *) die "arm ${ARM}" ;;
esac
case "${SEED}" in 7|8|9|10|11|12) ;; *) die "seed ${SEED} is not a protocol seed (7-9; 10-12 only under the pilot rule)" ;; esac
case "${SUITE}" in
  plus) CELLS='plus_camera:libero_spatial'; TL=01:30:00; N_EXPECT=376 ;;
  spatial) CELLS='libero_spatial:50'; TL=02:30:00; N_EXPECT=500 ;;
  *) die "suite ${SUITE}" ;;
esac
case "${ATT}" in 1|2|3|4) ;; *) die "attempt ${ATT}" ;; esac
case "${MODE}" in dry|submit) ;; *) die "mode ${MODE}" ;; esac
PART="${PASS_PARTITION:-preempt}"  # default preempt; general only when the orchestrator sets PASS_PARTITION=general
case "${PART}" in preempt) QOS=preempt_qos ;; general) QOS=general_qos ;; *) die "PASS_PARTITION=${PART}" ;; esac
TAG="${ARM}_s${SEED}_${SUITE}_a${ATT}"
NAME="a15_lb3p_${ARM}s${SEED}${SUITE:0:1}${ATT}"
OUT="gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/libero_3pass_20261201/${TAG}"
LIVE="gs://cmu-gpucloud-jjyeung/vla_libero/libero_3pass_20261201/live/${TAG}"
STAMPT=$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "${L}"
echo "PASS_PLAN tag=${TAG} job_name=${NAME} cells=${CELLS} time=${TL} partition=${PART} out=${OUT} live=${LIVE} mode=${MODE}"

# Trinity checks (small GCS reads)
[ "$("${G}" storage cat "${CODE_TAR}.sha256" 2>/dev/null | awk '{print $1}')" = "${CODE_SHA}" ] || die "GCS sidecar of ${CODE_TAR} is not ${CODE_SHA}"
# empty only when gcloud says "matched no objects"; any other listing failure is not proof of emptiness
LS_OUT=$("${G}" storage ls "${OUT}/" 2>&1); LS_RC=$?
if [ "${LS_RC}" -eq 0 ]; then die "output prefix ${OUT}/ is not empty"; fi
printf '%s\n' "${LS_OUT}" | grep -q "matched no objects" || die "cannot tell whether ${OUT}/ is empty: ${LS_OUT}"
echo "PASS_CHECK_OK code sidecar ${CODE_SHA:0:8}, output prefix empty"

ENVBLOCK="set -uo pipefail
unset ARM CKPT_GCS EXPECT_CRC32C GCS_OUT_PREFIX GCS_LIVE_LOG_URI PARITY_CELLS PARITY_DRY PARITY_SETUP_ONLY PARITY_JOB_LIMIT_S \\
  PARITY_TIMEOUT_PLUS_MIN PARITY_TIMEOUT_SPATIAL_MIN PARITY_START_WINDOW_MIN PARITY_STALL_MIN PARITY_OSMESA_SPEC PARITY_CLIENT_SEED \\
  VW V K VG VP MUJOCO_GL PYOPENGL_PLATFORM LIMIT_TASKS BASE_VLM SEND_STATE VIDEOS VIDEO_EVERY SBATCH_EXTRA GCS_CODE_TAR \\
  GCS_EXTRA_CODE_TAR EXPECT_CODE_TAR_SHA256 ORCH_SUBMIT_DRY_RUN TRITON_PRINT_AUTOTUNING
export ARM=${ARM} CKPT_GCS=${CKPT} EXPECT_CRC32C='${CRC}' GCS_OUT_PREFIX=${OUT} GCS_LIVE_LOG_URI=${LIVE} \\
  GCS_CODE_TAR=${CODE_TAR} GCS_EXTRA_CODE_TAR= EXPECT_CODE_TAR_SHA256=${CODE_SHA} \\
  PARITY_CELLS='${CELLS}' PARITY_CLIENT_SEED=${SEED} PARITY_OSMESA_SPEC=rebuilt TRITON_PRINT_AUTOTUNING=1 \\
  SBATCH_EXTRA=\"-J ${NAME} -A mt01 -p ${PART} -q ${QOS} --gpus-per-node=1 -c 20 --mem=192G --time=${TL} --no-requeue\""
# --test-only with the helper's full flag sequence (base, the libero_parity key's RES, then SBATCH_EXTRA; the last value wins)
TESTONLY="sbatch --test-only --job-name=a15_lb_parity --partition=advanced --qos=adv_4gpu_qos --nodes=1 --ntasks=1 --mem=512G --account=mt01 --partition=general --qos=general_qos --gpus-per-node=1 --cpus-per-task=20 --mem=192G --time=06:00:00 --no-requeue -J ${NAME} -A mt01 -p ${PART} -q ${QOS} --gpus-per-node=1 -c 20 --mem=192G --time=${TL} --no-requeue --wrap true"
{
  printf '%s\n' "${ENVBLOCK}"
  echo "before=\"\$(squeue -u jjyeung -h -o '%i' | sort -n | tr '\n' ' ')\""
  echo "ORCH_SUBMIT_DRY_RUN=1 bash -s libero_parity <<'HELPER_EOF'"
  cat "${HELPER}"
  echo "HELPER_EOF"
  echo 'echo "HELPER_DRY_RC=$?"'
  echo 'echo "ENV ARM=${ARM} CKPT_GCS=${CKPT_GCS} PARITY_CLIENT_SEED=${PARITY_CLIENT_SEED} PARITY_CELLS=${PARITY_CELLS} GCS_OUT_PREFIX=${GCS_OUT_PREFIX} GCS_CODE_TAR=${GCS_CODE_TAR} EXPECT_CODE_TAR_SHA256=${EXPECT_CODE_TAR_SHA256} PARITY_OSMESA_SPEC=${PARITY_OSMESA_SPEC}"'
  echo "echo \"TESTONLY \$(${TESTONLY} 2>&1 | tr '\n' ' ')\""
  echo "after=\"\$(squeue -u jjyeung -h -o '%i' | sort -n | tr '\n' ' ')\""
  echo 'echo "SQUEUE_BEFORE ${before}"; echo "SQUEUE_AFTER ${after}"'
} > "${L}/pass_${TAG}_${STAMPT}_dry_remote.sh"
{
  printf '%s\n' "${ENVBLOCK}"
  echo "n=\$(squeue -u jjyeung -h -o '%j' | grep -c '^a15_lb3p_')"
  echo "if [ \"\${n}\" -ge 2 ]; then echo \"SLOT_FULL lane jobs queued or running: \${n}\"; exit 0; fi"
  echo "bash -s libero_parity <<'HELPER_EOF'"
  cat "${HELPER}"
  echo "HELPER_EOF"
  echo 'echo "SUBMIT_RC=$?"'
  echo "squeue -u jjyeung -h -o '%i %P %j %T %R %l' | grep -F ${NAME}"
} > "${L}/pass_${TAG}_${STAMPT}_submit_remote.sh"

ssh_locked() {  # one session at a time for this lane, at least 60 s between sessions
  exec 9>"${LOCK}"; flock 9
  local last now d; last=$(cat "${STAMP}" 2>/dev/null || echo 0); now=$(date +%s); d=$((60 - (now - last)))
  [ "${d}" -gt 0 ] && sleep "${d}"
  timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < "$1" > "$2" 2>&1; local rc=$?
  date +%s > "${STAMP}"; flock -u 9; exec 9>&-
  return ${rc}
}

ssh_locked "${L}/pass_${TAG}_${STAMPT}_dry_remote.sh" "${L}/pass_${TAG}_${STAMPT}_dry.out"; RC=$?
echo "PASS_DRY ssh rc=${RC} output ${L}/pass_${TAG}_${STAMPT}_dry.out"
[ "${RC}" -eq 0 ] || die "dry-run ssh failed (rc ${RC})"
"${PY}" -B -I - "${L}/pass_${TAG}_${STAMPT}_dry.out" "${NAME}" "${TL}" "${SEED}" "${CELLS}" "${ARM}" "${CKPT}" "${OUT}" "${CODE_TAR}" "${CODE_SHA}" "${PART}" "${QOS}" <<'PY' || die "dry-run self-check failed (${L}/pass_${TAG}_${STAMPT}_dry.out)"
import re, sys
txt = open(sys.argv[1]).read().splitlines()
name, tl, seed, cells, arm, ckpt, out, ctar, csha, part, qos = sys.argv[2:13]
noise = re.compile(r"^(WARNING:|To increase the performance|please see https|\s*$)")
lines = [l for l in txt if not noise.match(l)]
fails = []
if not lines or lines[0] != "DRY RUN (not submitted):": fails.append(f"first non-warning line {lines[0] if lines else None!r}")
cmd = " ".join(next((l for l in lines if l.lstrip().startswith("sbatch")), "").split())
for want in [f"-p {part}", f"-q {qos}", "--gpus-per-node=1", "--no-requeue", f"-J {name}", "-A mt01"]:
    if want not in cmd: fails.append(f"missing {want}")
if "--hold" in cmd: fails.append("--hold present")
parts = re.findall(r"(?:--partition=|-p )(\S+)", cmd)
if not parts or parts[-1] != part: fails.append(f"last partition {parts[-1:]}")
q = re.findall(r"(?:--qos=|-q )(\S+)", cmd)
if not q or q[-1] != qos: fails.append(f"last qos {q[-1:]}")
t = re.findall(r"--time=(\S+)", cmd)
if not t or t[-1] != tl: fails.append(f"last --time {t[-1:]}")
if [l for l in lines if l.startswith("HELPER_DRY_RC=")] != ["HELPER_DRY_RC=0"]: fails.append("helper rc")
to = next((l for l in lines if l.startswith("TESTONLY")), "")
if "to start at" not in to or "error" in to.lower() or f"partition {part}" not in to: fails.append(f"--test-only: {to[:200]}")
if not any(l.startswith("SQUEUE_BEFORE ") for l in lines) or not any(l.startswith("SQUEUE_AFTER ") for l in lines): fails.append("missing squeue snapshot")
b = set(next((l for l in lines if l.startswith("SQUEUE_BEFORE")), "x").split()[1:])
a = set(next((l for l in lines if l.startswith("SQUEUE_AFTER")), "x").split()[1:])
if a - b: fails.append(f"new job ids during the dry run: {sorted(a - b)}")
if "EXPECT_CODE_TAR_SHA256" not in "\n".join(lines): fails.append("payload lacks the code pin")
env = next((l for l in lines if l.startswith("ENV ")), "")
got = dict(kv.split("=", 1) for kv in env.split()[1:] if "=" in kv)
want = {"ARM": arm, "CKPT_GCS": ckpt, "PARITY_CLIENT_SEED": seed, "PARITY_CELLS": cells, "GCS_OUT_PREFIX": out,
        "GCS_CODE_TAR": ctar, "EXPECT_CODE_TAR_SHA256": csha, "PARITY_OSMESA_SPEC": "rebuilt"}
for k, v in want.items():
    if got.get(k) != v: fails.append(f"env {k}={got.get(k)!r}, want {v!r}")
print(f"  last partition/qos/time: {parts[-1:]} {q[-1:]} {t[-1:]}; test-only: {to[:150]}")
print("  DRYRUN_CHECK", "PASS" if not fails else "FAIL " + "; ".join(fails))
sys.exit(1 if fails else 0)
PY
echo "PASS_CHECK_OK dry run self-check passed"
if [ "${MODE}" = dry ]; then echo "PASS_DRY_DONE ${TAG} (nothing submitted)"; exit 0; fi

ssh_locked "${L}/pass_${TAG}_${STAMPT}_submit_remote.sh" "${L}/pass_${TAG}_${STAMPT}_submit.out"; RC=$?
echo "PASS_SUBMIT ssh rc=${RC} output ${L}/pass_${TAG}_${STAMPT}_submit.out"
if grep -q '^SLOT_FULL' "${L}/pass_${TAG}_${STAMPT}_submit.out"; then echo "PASS_SLOT_FULL ${TAG}: $(grep '^SLOT_FULL' "${L}/pass_${TAG}_${STAMPT}_submit.out")"; exit 3; fi
JOB=$(grep -E '^[0-9]+$' "${L}/pass_${TAG}_${STAMPT}_submit.out" | head -1)
echo "$(TZ=America/New_York date '+%F %T %Z') tag=${TAG} job=${JOB:-NONE} name=${NAME} seed=${SEED} cells=${CELLS} out=${OUT} live=${LIVE}" >> "${L}/pass_submissions.txt"
[ -n "${JOB}" ] || die "no job id in the submit output; check squeue before any retry"
setsid nohup bash stage/libero_3pass/watch_pass_v2.sh "${JOB}" "${TAG}" "${N_EXPECT}" > "${L}/watch_${TAG}_${JOB}.nohup" 2>&1 < /dev/null &
echo "PASS_SUBMITTED tag=${TAG} job=${JOB} watchdog pid $! status ${L}/watch_${TAG}_${JOB}.txt"
