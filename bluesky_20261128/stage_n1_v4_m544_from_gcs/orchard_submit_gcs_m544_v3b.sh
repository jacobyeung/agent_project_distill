#!/usr/bin/env bash
# ==============================================================================
# Zero-/project-write, zero-/home-write Orchard submit helper.
#
# Runs on the Orchard login node (has `sbatch`). Submits ANY of the 6 launchers with
# `sbatch --wrap`, Slurm stdout/stderr on node-local /tmp, so a full /project/community
# or full /home can never kill the job at start. The wrapped job (all on the compute node):
#   1. copies /project/community/jjyeung/gcloud (read-only) -> /tmp/orch_<job>/gcloud_cfg
#      and exports CLOUDSDK_CONFIG there,
#   2. starts a 60 s live-log mirror to ${GCS_LIVE_LOG_URI}/job_<job>.{out,err} (read through
#      /proc/<job shell pid>/fd/{1,2}: the job's private /tmp hides the host-side --output file),
#   3. downloads GCS_CODE_TAR (+ .sha256, verified) to /tmp, extracts it, and exports
#      CODE_ROOT=<extracted root holding spatial_v2/> so launchers reuse the verified tree,
#   4. exec's the launcher (which replaces the mirror and flushes a final time on EXIT).
#
# Usage:
#   GCS_CODE_TAR=gs://.../spatial_v2_code_v11.tar.zst GCS_LIVE_LOG_URI=gs://.../live_logs/<run> \
#     [VAR=value ...launcher env...] spatial_v2/orchard_submit_gcs.sh <launcher> [launcher args...]
#   <launcher> = stage2 | stage3 | eval_qa | vla_libero_s2 | nav_s2 | train_nav | eval_nav
#
# Env:
#   GCS_CODE_TAR        code tar (default per launcher, see below)
#   GCS_EXTRA_CODE_TAR  second code tar extracted into the same root (default: stage-2 code tar
#                       for nav_s2 / eval_nav and stage-3 code tar for vla_libero_s2, which import
#                       spatial_v2 as a sibling directory)
#   GCS_LIVE_LOG_URI    live-log prefix (default gs://cmu-gpucloud-jjyeung/orchard_live_logs/<launcher>)
#   SBATCH_EXTRA        extra sbatch flags, e.g. "-J my_name --nodelist=..."
#   ORCH_SUBMIT_DRY_RUN=1  print the sbatch command and exit (never submits)
#   M544_GCS_PREFIX     train_nav with arm N1 only, and required there: gs://.../469ddece_mstop.tar. The job
#                       streams its 4 parts to /tmp/orch_<job>/m544/mstop.tar and checks them against constants
#                       in this file before the launcher starts (block 'train_nav arm-N1 m544 mode'); ORCH_CODE_SHA256
#                       must name the signed-off code tar. Every other job: the original payload and sbatch command.
#   ORCH_SUBMIT_PREFLIGHT=1  train_nav arm N1 only: run every check the job makes before the m544 download here,
#                       on the submit host (code fetch, probes, launcher imports, pinned BASE_HF_DIR copy, GCS
#                       metadata), in a private /tmp/orch_preflight<UTC>p<pid>; never downloads weights or submits.
# All other exported variables reach the launcher through --export=ALL.
# ==============================================================================
set -euo pipefail

LAUNCHER_KEY="${1:?usage: orchard_submit_gcs.sh <stage2|stage3|eval_qa|vla_libero_s2|nav_s2|train_nav|eval_nav> [launcher args...]}"
shift

BUCKET="${ORCH_BUCKET:-gs://cmu-gpucloud-jjyeung}"
S2_TAR="${BUCKET}/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst"
S3_TAR="${BUCKET}/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst"
NAV_TAR="${BUCKET}/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst"
VLA_TAR="${BUCKET}/vla_libero/code/vla_libero_s2_code_v1.tar.zst"

EXTRA_TAR_DEFAULT=""
case "${LAUNCHER_KEY}" in
  stage2)        REL="spatial_v2/orchard_stage2_launch.sh";            LOGNAME_="a15_cot_aps2v2"; TAR="${S2_TAR}";  RES="--gpus-per-node=4 --cpus-per-task=32 --time=18:00:00";;
  stage3)        REL="spatial_v2/orchard_stage3_launch.sh";            LOGNAME_="a15_s3_v11";     TAR="${S3_TAR}";  RES="--gpus-per-node=4 --cpus-per-task=32 --time=18:00:00";;
  eval_qa)       REL="spatial_v2/orchard_eval_qa_launch.sh";           LOGNAME_="a15_s3_eval7";   TAR="${S3_TAR}";  RES="--gpus-per-node=4 --cpus-per-task=32 --time=12:00:00";;
  vla_libero_s2) REL="work_vla_libero_s2/orchard_vla_libero_s2_launch.sh"; LOGNAME_="a15_cot_apvla2"; TAR="${VLA_TAR}"; RES="--gpus-per-node=4 --cpus-per-task=32 --time=18:00:00"; EXTRA_TAR_DEFAULT="${S3_TAR}";;
  nav_s2)        REL="work_nav_e2e_vla/orchard_nav_s2_launch.sh";      LOGNAME_="a15_cot_apnav2"; TAR="${NAV_TAR}"; RES="--account=mt01 --gres=gpu:4 --cpus-per-task=64 --time=1-00:00:00 --no-requeue"; EXTRA_TAR_DEFAULT="${S2_TAR}";;
  train_nav)     REL="work_nav_e2e_vla/orchard_train_nav_vla.sh";      LOGNAME_="a15_cot_apnav";  TAR="${NAV_TAR}"; RES="--account=mt01 --gres=gpu:4 --cpus-per-task=64 --time=1-00:00:00 --no-requeue";;
  eval_nav)      REL="work_nav_e2e_vla/orchard_eval_nav_launch.sh";    LOGNAME_="a15_nav_evalhab"; TAR="${NAV_TAR}"; RES="--gpus-per-node=4 --cpus-per-task=32 --time=04:00:00 --no-requeue"; EXTRA_TAR_DEFAULT="${S2_TAR}";;
  *) echo "FATAL: unknown launcher '${LAUNCHER_KEY}'" >&2; exit 2;;
esac

GCS_CODE_TAR="${GCS_CODE_TAR:-${TAR}}"
GCS_EXTRA_CODE_TAR="${GCS_EXTRA_CODE_TAR:-${EXTRA_TAR_DEFAULT}}"
GCS_LIVE_LOG_URI="${GCS_LIVE_LOG_URI:-${BUCKET}/orchard_live_logs/${LAUNCHER_KEY}}"
export GCS_CODE_TAR GCS_EXTRA_CODE_TAR GCS_LIVE_LOG_URI
export ORCH_REL="${REL}" ORCH_LOG_NAME="${LOGNAME_}"

# --- payload that runs on the compute node (base64-shipped so /bin/sh quoting never matters) ---
read -r -d '' PAYLOAD <<'PAYLOAD_EOF' || true
set -euo pipefail
W="/tmp/orch_${SLURM_JOB_ID}"
mkdir -p "${W}/stage" "${W}/code"
export CLOUDSDK_CONFIG="${W}/gcloud_cfg"
mkdir -p "${CLOUDSDK_CONFIG}"
cp -r /project/community/jjyeung/gcloud/. "${CLOUDSDK_CONFIG}/"
export ORCH_LOG_OUT="/tmp/${ORCH_LOG_NAME}_${SLURM_JOB_ID}.out"
export ORCH_LOG_ERR="/tmp/${ORCH_LOG_NAME}_${SLURM_JOB_ID}.err"
# Slurm job_container: the job's private /tmp hides the host-side --output file, so read this shell's own
# stdout/stderr through /proc/$$/fd/{1,2}. `exec` below keeps the PID, so the launcher reuses ORCH_MAIN_PID.
export ORCH_MAIN_PID=$$
snap() {
  local src="/proc/${ORCH_MAIN_PID}/fd/$1"
  { [ -f "${src}" ] && [ -r "${src}" ]; } || src="$2"
  { [ -f "${src}" ] && [ -r "${src}" ] && [ -s "${src}" ]; } || return 1
  cat "${src}" >"$3" 2>/dev/null
}
flush() {
  if snap 1 "${ORCH_LOG_OUT}" "${W}/_mirror.out"; then
    gcloud storage cp "${W}/_mirror.out" "${GCS_LIVE_LOG_URI%/}/job_${SLURM_JOB_ID}.out" >/dev/null 2>&1 || true
  fi
  if snap 2 "${ORCH_LOG_ERR}" "${W}/_mirror.err"; then
    gcloud storage cp "${W}/_mirror.err" "${GCS_LIVE_LOG_URI%/}/job_${SLURM_JOB_ID}.err" >/dev/null 2>&1 || true
  fi
}
( while true; do sleep 60; flush; done ) >/dev/null 2>&1 &
export ORCH_MIRROR_PID=$!
# Early failures (before the launcher takes over the mirror) still reach GCS.
trap 'rc=$?; if [ "${rc}" -ne 0 ]; then kill "${ORCH_MIRROR_PID}" 2>/dev/null || true; flush; fi' EXIT
fetch_extract() {
  local uri="$1" base
  base="$(basename "${uri}")"
  gcloud storage cp "${uri}" "${W}/stage/${base}"
  gcloud storage cp "${uri}.sha256" "${W}/stage/${base}.sha256"
  local want got
  want="$(awk '{print $1}' "${W}/stage/${base}.sha256")"
  got="$(sha256sum "${W}/stage/${base}" | awk '{print $1}')"
  [ "${want}" = "${got}" ] || { echo "FATAL: sha256 mismatch for ${uri}: want ${want} got ${got}" >&2; exit 1; }
  zstd -dc "${W}/stage/${base}" | tar -x -C "${W}/code"
}
fetch_extract "${GCS_CODE_TAR}"
if [ -n "${GCS_EXTRA_CODE_TAR:-}" ]; then fetch_extract "${GCS_EXTRA_CODE_TAR}"; fi
[ -f "${W}/code/${ORCH_REL}" ] || { echo "FATAL: ${ORCH_REL} not in ${GCS_CODE_TAR}" >&2; exit 1; }
# Hand the SHA-256-verified extracted tree to the launcher so it never re-downloads unverified code.
if [ -d "${W}/code/spatial_v2" ]; then
  export CODE_ROOT="${W}/code"
else
  S2_PKG="$(find "${W}/code" -mindepth 2 -maxdepth 3 -type d -name spatial_v2 | head -n 1 || true)"
  if [ -n "${S2_PKG}" ]; then export CODE_ROOT="$(dirname "${S2_PKG}")"; fi
fi
echo "[orch_submit] verified code at ${W}/code; CODE_ROOT=${CODE_ROOT:-<unset>}"
trap - EXIT
exec bash "${W}/code/${ORCH_REL}" "$@"
PAYLOAD_EOF

# --- train_nav arm-N1 m544 mode (orchard_submit_gcs_m544_v3.sh) ---------------------------------------------------
# Decided here, on the submit host, before anything is staged or printed: only `train_nav` with the launcher's arm
# (positional $1, else ARM, else N0) exactly `N1` takes the N1 payload. Every other job keeps the original payload
# above, byte for byte, and the same sbatch command. ORCH_SUBMIT_PREFLIGHT=1 serves train_nav N1 only.
if [ "${ORCH_SUBMIT_PREFLIGHT:-0}" != "0" ] && { [ "${LAUNCHER_KEY}" != "train_nav" ] || [ "${1:-${ARM:-N0}}" != "N1" ]; }; then
  echo "M544_SUBMIT_REFUSED: ORCH_SUBMIT_PREFLIGHT is set but this is not train_nav arm N1 (nothing submitted)" >&2; exit 2
fi
if [ "${LAUNCHER_KEY}" = "train_nav" ] && [ "${1:-${ARM:-N0}}" = "N1" ]; then
  M544_N1_CODE_SHA256=cc1aefc005f3dfcdc1d916629d2d119968f936561e0463a3685aa5af8a8df78a
  m544_submit_refuse() { echo "M544_SUBMIT_REFUSED: $* (nothing submitted)" >&2; exit 2; }
  case "${M544_GCS_PREFIX:-}" in
    gs://?*) ;;
    '') m544_submit_refuse "M544_GCS_PREFIX is empty; train_nav N1 stages m544 only from GCS" ;;
    *) m544_submit_refuse "M544_GCS_PREFIX='${M544_GCS_PREFIX}' is not a gs:// prefix" ;;
  esac
  [ "${ORCH_CODE_SHA256:-}" = "${M544_N1_CODE_SHA256}" ] \
    || m544_submit_refuse "ORCH_CODE_SHA256='${ORCH_CODE_SHA256:-}' must be the signed-off nav code sha256 ${M544_N1_CODE_SHA256}"
  [ "${GCS_CODE_TAR}" = "gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst" ] \
    || m544_submit_refuse "GCS_CODE_TAR='${GCS_CODE_TAR}' is not the signed v4 code tar; set GCS_CODE_TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst"
  for m544_v in GCS_EXTRA_CODE_TAR CODE_DIR S2_CODE_ROOT WORK_ROOT M544_STAGE_DIR M544_GCS_NPARTS M544_PART_BYTES \
      M544_PART_MD5S M544_EXPECT_ART_SHA M544_EXPECT_FW_SHA M544_EXPECT_MEMBERS M544_EXPECT_MEMBER_SHAS \
      M544_MIN_FREE_AFTER_GIB M544_TAR M544_PRE M544_ART M544_ART_SHA; do
    [ -z "${!m544_v:-}" ] || m544_submit_refuse "${m544_v} is set; for train_nav N1 the code, work root, staging dir and every m544 pin are fixed by this wrapper (unset it)"
  done
  case "${GCS_S2_CODE_TAR:-}" in
    ''|gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst) ;;
    *) m544_submit_refuse "GCS_S2_CODE_TAR='${GCS_S2_CODE_TAR}' redirects the launcher's spatial_v2 code" ;;
  esac
  case " ${SBATCH_EXTRA:-} " in
    *" --requeue "*|*" --requeue="*) m544_submit_refuse "SBATCH_EXTRA asks for --requeue; a requeued N1 job would refuse its existing staging dir" ;;
  esac
  read -r -d '' PAYLOAD <<'PAYLOAD_M544_EOF' || true
set -euo pipefail
# train_nav arm-N1 payload (orchard_submit_gcs_m544_v3.sh). The submit host selects it only for `train_nav` with arm
# exactly N1; every other job runs the original helper's payload byte for byte.
W="/tmp/orch_${SLURM_JOB_ID}"
echo "M544_PAYLOAD_START $(date -u +%FT%TZ) job=${SLURM_JOB_ID}: one deadline, counted from this line, covers everything before the launcher"
M544_PF=0; case "${SLURM_JOB_ID}" in preflight*) M544_PF=1 ;; esac  # submit-host preflight only; Slurm job ids are numeric
mkdir -p "${W}/stage" "${W}/code"
export CLOUDSDK_CONFIG="${W}/gcloud_cfg"
mkdir -p "${CLOUDSDK_CONFIG}"
export ORCH_LOG_OUT="/tmp/${ORCH_LOG_NAME}_${SLURM_JOB_ID}.out"
export ORCH_LOG_ERR="/tmp/${ORCH_LOG_NAME}_${SLURM_JOB_ID}.err"
# Slurm job_container: the job's private /tmp hides the host-side --output file, so read this shell's own
# stdout/stderr through /proc/$$/fd/{1,2}. `exec` below keeps the PID, so the launcher reuses ORCH_MAIN_PID.
export ORCH_MAIN_PID=$$
snap() {
  local src="/proc/${ORCH_MAIN_PID}/fd/$1"
  { [ -f "${src}" ] && [ -r "${src}" ]; } || src="$2"
  { [ -f "${src}" ] && [ -r "${src}" ] && [ -s "${src}" ]; } || return 1
  cat "${src}" >"$3" 2>/dev/null
}
flush() {
  if snap 1 "${ORCH_LOG_OUT}" "${W}/_mirror.out"; then
    timeout -k 10 60 gcloud storage cp "${W}/_mirror.out" "${GCS_LIVE_LOG_URI%/}/job_${SLURM_JOB_ID}.out" >/dev/null 2>&1 || true
  fi
  if snap 2 "${ORCH_LOG_ERR}" "${W}/_mirror.err"; then
    timeout -k 10 60 gcloud storage cp "${W}/_mirror.err" "${GCS_LIVE_LOG_URI%/}/job_${SLURM_JOB_ID}.err" >/dev/null 2>&1 || true
  fi
}
if [ "${M544_PF}" = 0 ]; then
  ( while true; do sleep 60; flush; done ) >/dev/null 2>&1 &
  export ORCH_MIRROR_PID=$!
fi
# Early failures (before the launcher takes over the mirror) still reach GCS; the final flush is bounded (2 x 70 s).
trap 'rc=$?; if [ "${rc}" -ne 0 ] && [ "${M544_PF}" = 0 ]; then kill "${ORCH_MIRROR_PID:-}" 2>/dev/null || true; flush; fi' EXIT

# >>> M544_TRUST_ROOT_BEGIN: production constants. No environment variable is read for any of them; the self-test
# harness substitutes this block only in its own test copy.
M544_C_NPARTS=4
M544_C_PART_BYTES=5395758080
M544_C_PART_MD5_B64="Xi20/vGu9vdj15wMHN+O6g== SC1jCb+r3+hOIxmdQf/RJw== pee0rwP+yLJnYro5Y5c1OA== 2zzgIpB5yO/jWVnCfIHnDw=="
M544_C_HEAD512_SHA256=c2ddb69eef838b0655451d6a18c877b7b1636cc31d558da875db3e80d698ab1e
M544_C_ART_SHA256=1d6eeb28f51688c414cfe069d3d9da2f9308a4d8cc7b80261b14a5973c5f15ef
M544_C_FW_SHA256=211ae87b0bb03bb0c3d43c1c1412e0f346591ab4ddc75b4d754de2740da0a302
M544_C_CODE_SHA256=cc1aefc005f3dfcdc1d916629d2d119968f936561e0463a3685aa5af8a8df78a
# 2 x (5 shards + index + full_weights.json + artifact.json = 18,819,801,975 B): m544_extract + INIT_CKPT copy, + 1 GiB.
M544_C_EXTRACT_BYTES=38713345774
M544_C_MEMBERS="m544/|dir|0
m544/artifact.json|reg|11474
m544/full_weights/|dir|0
m544/full_weights/model-00004-of-00005.safetensors|reg|4290296144
m544/full_weights/full_weights.json|reg|1794
m544/full_weights/model-00001-of-00005.safetensors|reg|4203292568
m544/full_weights/model-00002-of-00005.safetensors|reg|4266317352
m544/full_weights/model.safetensors.index.json|reg|67691
m544/full_weights/model-00003-of-00005.safetensors|reg|4265727264
m544/full_weights/model-00005-of-00005.safetensors|reg|1794087688
m544/heads.pt|reg|2763214343"
M544_C_MEMBER_SHA256="m544/artifact.json=1d6eeb28f51688c414cfe069d3d9da2f9308a4d8cc7b80261b14a5973c5f15ef
m544/full_weights/full_weights.json=211ae87b0bb03bb0c3d43c1c1412e0f346591ab4ddc75b4d754de2740da0a302
m544/full_weights/model-00001-of-00005.safetensors=370aeee56b0c963d7e45d94949c9b7da141127605f8a79b6fba2ef4d475e387e
m544/full_weights/model-00002-of-00005.safetensors=1874bffecaa0b43461cf2a1065a55b452eeba14a5bfce8739f8c4a45333669ed
m544/full_weights/model-00003-of-00005.safetensors=2e7dd63b1ff6f8e2b67269878500298234934d3cebf36c48e9374d7cfbbc1a98
m544/full_weights/model-00004-of-00005.safetensors=dcb1b4d7bf4bdaabbe21b0a806ec77a30a1424f6a77321083aaf1fcd0aace60d
m544/full_weights/model-00005-of-00005.safetensors=e873690fd91e4c059a10b4453cc0d44322ecec1ea9ff2c6bcf0e248c4734fb36
m544/full_weights/model.safetensors.index.json=0b9c264667c8a50283feffb73508c82b6e10b82e852ea4c98bf8adae78903b70"
# <<< M544_TRUST_ROOT_END
# >>> M544_BASE_PINS_BEGIN: sha256 of every non-weight file of Qwen/Qwen3.5-9B at revision
# c202236235762e1c871ad0ccb60c8ee5ba337b9a that the launcher copies from BASE_HF_DIR (huggingface.co file tree at that
# revision; each download checked against its git blob sha1 or LFS sha256). Required: read by the config/tokenizer load.
# Optional: never read by the N1 trainer; copied when present so INIT_CKPT matches a full snapshot.
M544_C_BASE_REQUIRED="chat_template.jinja=a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715
config.json=d0883072e01861ed0b2d47be3c16c36a8e81c224c7ffaa310c6558fb3f932b05
merges.txt=a9d356d7bdf1ef4949e3e748e95b8e10ad9d4e2e838eddc38a0a7b6b94d1db8d
tokenizer.json=5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42
tokenizer_config.json=316230d6a809701f4db5ea8f8fc862bc3a6f3229c937c174e674ff3ca0a64ac8
vocab.json=ce99b4cb2983d118806ce0a8b777a35b093e2000a503ebde25853284c9dfa003"
M544_C_BASE_OPTIONAL="LICENSE=bbedc3fda3305820b977265f01b8619d87570a6739de3a5582c3464840f1e57a
README.md=c5f5a8c2dddab69cfbf05279235aa5fddb137939a06539c4c7637aa900fef6d0
preprocessor_config.json=27225450ac9c6529872ee1924fcb0962ff5634834f817040f444118116f4e516
video_preprocessor_config.json=7768af27c1fafa9cc9011c1dc20067e03f8915e03b63504550e11d5066986d13"
# <<< M544_BASE_PINS_END
# >>> M544_POLICY_BEGIN: production limits (the self-test copy shortens the timeouts and moves the paths).
M544_C_LAUNCHER_TMP=/tmp
M544_C_LAUNCHER_FREE_BYTES=268435456000
M544_C_META_TIMEOUT_S=120
M544_C_PROBE_TIMEOUT_S=180
M544_C_DL_TIMEOUT_S=2700
M544_C_VERIFY_TIMEOUT_S=1200
M544_C_IMPORT_TIMEOUT_S=600
M544_C_PRELAUNCH_DEADLINE_S=3600
M544_C_KILL_GRACE_S=30
M544_C_S2_CODE_TAR=gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst
# <<< M544_POLICY_END
readonly M544_C_NPARTS M544_C_PART_BYTES M544_C_PART_MD5_B64 M544_C_HEAD512_SHA256 M544_C_ART_SHA256 M544_C_FW_SHA256 \
  M544_C_CODE_SHA256 M544_C_EXTRACT_BYTES M544_C_MEMBERS M544_C_MEMBER_SHA256 M544_C_LAUNCHER_TMP \
  M544_C_LAUNCHER_FREE_BYTES M544_C_META_TIMEOUT_S M544_C_PROBE_TIMEOUT_S M544_C_DL_TIMEOUT_S M544_C_VERIFY_TIMEOUT_S \
  M544_C_IMPORT_TIMEOUT_S M544_C_PRELAUNCH_DEADLINE_S M544_C_KILL_GRACE_S M544_C_S2_CODE_TAR M544_C_BASE_REQUIRED \
  M544_C_BASE_OPTIONAL

m544_refuse() { echo "M544_STAGE_REFUSED: $*" >&2; exit 5; }

# 0. Scope and fail-closed checks, before any staging output (the submit host made the same checks).
[ "${ORCH_REL:-}" = "work_nav_e2e_vla/orchard_train_nav_vla.sh" ] || m544_refuse "N1 payload selected for launcher '${ORCH_REL:-}'; it serves train_nav only"
M544_ARM="${1:-${ARM:-N0}}"
[ "${M544_ARM}" = "N1" ] || m544_refuse "N1 payload selected but the launcher would read arm '${M544_ARM}'"
[ -n "${M544_GCS_PREFIX:-}" ] || m544_refuse "M544_GCS_PREFIX is empty; train_nav N1 stages m544 only from GCS"
[ "${ORCH_CODE_SHA256:-}" = "${M544_C_CODE_SHA256}" ] || m544_refuse "ORCH_CODE_SHA256='${ORCH_CODE_SHA256:-}' != signed-off code sha256 ${M544_C_CODE_SHA256}"
for m544_v in GCS_EXTRA_CODE_TAR CODE_DIR S2_CODE_ROOT; do
  [ -z "${!m544_v:-}" ] || m544_refuse "${m544_v}='${!m544_v}' is set; code overlays and redirected code directories are refused for train_nav N1"
done
case "${GCS_S2_CODE_TAR:-}" in
  ''|gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst) ;;
  *) m544_refuse "GCS_S2_CODE_TAR='${GCS_S2_CODE_TAR}' redirects the launcher's spatial_v2 code; refused for train_nav N1" ;;
esac
[ -z "$(ls -A "${W}/code")" ] || m544_refuse "${W}/code is not empty (reused job directory); refusing to extract over it"

fetch_extract() {
  local uri="$1" base
  base="$(basename "${uri}")"
  gcloud storage cp "${uri}" "${W}/stage/${base}"
  gcloud storage cp "${uri}.sha256" "${W}/stage/${base}.sha256"
  local want got
  want="$(awk '{print $1}' "${W}/stage/${base}.sha256")"
  got="$(sha256sum "${W}/stage/${base}" | awk '{print $1}')"
  [ "${got}" = "${M544_C_CODE_SHA256}" ] || m544_refuse "code tar ${uri} sha256 ${got} != pinned ${M544_C_CODE_SHA256}"
  [ "${want}" = "${got}" ] || { echo "FATAL: sha256 mismatch for ${uri}: want ${want} got ${got}" >&2; exit 1; }
  zstd -dc "${W}/stage/${base}" | tar -x -C "${W}/code"
}

# 1. m544 staging. Runs in a subshell under errexit + ERR trap: every failure prints M544_STAGE_REFUSED and exits 5
#    before the launcher starts.
M544_DIR="${W}/m544"
M544_OUT="${M544_DIR}/mstop.tar"
M544_TOOL="${W}/m544_tools/m544_stage.py"
# The launcher's own interpreter, resolved exactly as orchard_train_nav_vla.sh resolves it (ENV_BIN, PYTHON_BIN):
# the job cannot train without it, so requiring it adds no failure mode. Run isolated (-I: no PYTHONPATH, no user
# site, no script-dir imports), stdlib only.
M544_PY="${PYTHON_BIN:-${ENV_BIN:-/project/community/jjyeung/45e92888780e/envs/e_sv/bin}/python}"
M544_WORK_ROOT="${WORK_ROOT:-/tmp/a15_nav_${SLURM_JOB_ID}}"   # the launcher's WORK_ROOT (JOB_TAG = SLURM_JOB_ID in a job)
M544_BASE_HF_DIR="${BASE_HF_DIR:-/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a}"
M544_BASE_COPY="${W}/base_hf"   # job-private pinned copy, exported to the launcher as BASE_HF_DIR

m544_stage() {
  set -Eeuo pipefail
  trap 'm544_rc=$?; [ "${m544_rc}" -eq 5 ] || echo "M544_STAGE_REFUSED: unexpected failure rc=${m544_rc} at payload line ${LINENO}: ${BASH_COMMAND}" >&2; exit 5' ERR
  local np="${M544_C_NPARTS}" ps="${M544_C_PART_BYTES}" total=$(( M544_C_NPARTS * M544_C_PART_BYTES ))
  local deadline="${M544_C_PRELAUNCH_DEADLINE_S}"  # absolute: SECONDS counts from M544_PAYLOAD_START
  local i obj meta got_len got_md5 rc tb fail
  local -a md5s pids h
  read -r -a md5s <<< "${M544_C_PART_MD5_B64}"
  [ "${#md5s[@]}" -eq "${np}" ] || m544_refuse "trust root holds ${#md5s[@]} part MD5s, expected ${np}"
  m544_budget() {  # m544_budget <var> <cap_s>: the smaller of the cap and the time left before the staging deadline
    local left=$(( deadline - SECONDS ))
    [ "${left}" -gt 0 ] || m544_refuse "pre-launch deadline of ${M544_C_PRELAUNCH_DEADLINE_S} s after M544_PAYLOAD_START reached"
    printf -v "$1" '%d' "$(( left < $2 ? left : $2 ))"
  }
  m544_part() { printf '%s.part%02d-of-%02d' "${M544_GCS_PREFIX}" "$1" "${np}"; }
  echo "[m544_stage] $(date -u +%FT%TZ) train_nav N1: prefix=${M544_GCS_PREFIX} parts=${np}x${ps} dest=${M544_OUT} python=${M544_PY} work_root=${M544_WORK_ROOT}"

  # 1a. Tools and a fresh, job-private staging directory.
  [ -x "${M544_PY}" ] || m544_refuse "launcher python ${M544_PY} is not executable (the launcher's PYTHON_BIN check would stop the job)"
  for t in gcloud timeout sha256sum tar cut chmod zstd df awk; do command -v "${t}" >/dev/null 2>&1 || m544_refuse "missing tool ${t}"; done
  [ ! -e "${M544_DIR}" ] || m544_refuse "${M544_DIR} already exists (requeued or reused job directory); staging never resumes"
  mkdir "${M544_DIR}"
  chmod 0700 "${M544_DIR}"
  mkdir -p "${W}/m544_tools"
  cat > "${M544_TOOL}" <<'M544_PY_EOF'
"""m544 staging helper for orchard_submit_gcs_m544_v3.sh (train_nav, arm N1 only).

Runs inside the Orchard job under the launcher's own pinned interpreter, in isolated mode (`python -I -B`), and uses
only the standard library (Python >= 3.6). Every pin arrives as a command-line argument from the payload's constant
block; this file reads no environment variable. Every refusal prints `M544_STAGE_REFUSED: ...` and exits 5.
"""
import base64
import fnmatch
import hashlib
import json
import os
import stat
import subprocess
import sys
import tarfile
import threading

CHUNK = 16 << 20
REFUSED = "M544_STAGE_REFUSED"
# Launcher step 4 skips BASE_HF_DIR entries matching this pattern and copies every other entry into INIT_CKPT.
LAUNCHER_SKIP = "model*.safetensors*"
# Entries the launcher would copy that could load as weights beside (or instead of) the staged shards.
SHADOW_PATTERNS = ("*.safetensors", "*.safetensors.*", "*.bin", "*.bin.*", "*.pt", "*.pth", "*.ckpt", "*.h5",
                   "*.msgpack", "*.gguf", "*.npz", "adapter_*", "heads*")


def die(msg):
    sys.stderr.write("%s: %s\n" % (REFUSED, msg))
    sys.stderr.flush()
    sys.exit(5)


def parse_members(spec):
    out = []
    for ln in spec.strip().splitlines():
        name, typ, size = ln.strip().split("|")
        out.append((name, typ, int(size)))
    return out


def parse_shas(spec):
    out = {}
    for ln in spec.strip().splitlines():
        name, sha = ln.strip().split("=")
        if name in out:
            die("pinned member sha map names %s twice" % name)
        out[name] = sha
    return out


def hash_region(path, offset, length, algo):
    h = hashlib.new(algo)
    fd = os.open(path, os.O_RDONLY)
    try:
        pos, end = offset, offset + length
        while pos < end:
            b = os.pread(fd, min(CHUNK, end - pos), pos)
            if not b:
                raise IOError("unexpected EOF at %d (wanted up to %d)" % (pos, end))
            h.update(b)
            pos += len(b)
    finally:
        os.close(fd)
    return h.hexdigest()


def read_region(path, offset, length):
    fd = os.open(path, os.O_RDONLY)
    try:
        b = os.pread(fd, length, offset)
    finally:
        os.close(fd)
    if len(b) != length:
        die("short read of %d B at %d in %s" % (length, offset, path))
    return b


def parallel(jobs):
    """jobs: {key: callable}; returns {key: result}; any exception refuses."""
    res, errs = {}, {}

    def run(k, fn):
        try:
            res[k] = fn()
        except Exception as e:  # noqa: BLE001
            errs[k] = "%s: %s" % (type(e).__name__, e)

    ts = [threading.Thread(target=run, args=(k, fn)) for k, fn in jobs.items()]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    if errs:
        die("read failed: %s" % sorted(errs.items()))
    return res


# ---- create / write: the download sink ---------------------------------------------------------------------------
def cmd_create(path):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        die("%s already exists; refusing to reuse it" % path)
    os.close(fd)


def cmd_write(path, offset, expected, countfile):
    """Copy stdin into `path` at byte `offset`; refuse unless exactly `expected` bytes arrive."""
    offset, expected = int(offset), int(expected)
    fd = os.open(path, os.O_WRONLY)  # no O_CREAT, no O_TRUNC: the file was created once with O_EXCL
    n = 0
    src = sys.stdin.buffer
    try:
        while True:
            b = src.read(CHUNK)
            if not b:
                break
            if n + len(b) > expected:
                n += len(b)
                with open(countfile, "w") as f:
                    f.write("%d+\n" % n)
                die("stream longer than expected: more than %d B (at least %d B) for offset %d" % (expected, n, offset))
            mv = memoryview(b)
            while len(mv):
                w = os.pwrite(fd, mv, offset + n)
                n += w
                mv = mv[w:]
    finally:
        os.close(fd)
    with open(countfile, "w") as f:
        f.write("%d\n" % n)
    if n != expected:
        die("stream ended after %d B, expected %d B (offset %d)" % (n, expected, offset))


# ---- md5parts: re-read every part's byte range from disk ---------------------------------------------------------
def cmd_md5parts(path, part_bytes, *b64s):
    md5parts_check(path, part_bytes, b64s)
    print("[m544_stage] on-disk MD5 OK for %d parts" % len(b64s))


def md5parts_check(path, part_bytes, b64s):
    ps, npart = int(part_bytes), len(b64s)
    size = os.stat(path).st_size
    if size != ps * npart:
        die("%s holds %d B, expected %d x %d = %d B" % (path, size, npart, ps, ps * npart))
    got = parallel({i: (lambda i=i: hash_region(path, i * ps, ps, "md5")) for i in range(npart)})
    bad = []
    for i, b in enumerate(b64s):
        want = base64.b64decode(b).hex()
        if got[i] != want:
            bad.append("part%d bytes on disk MD5 %s != pinned %s" % (i, got[i], want))
    if bad:
        die("; ".join(bad))


# ---- verify: member list, types, sizes, sha256 map, manifest chain -------------------------------------------------
def launcher_extracts(name):
    """Launcher: tar xf <tar> m544/full_weights m544/artifact.json (M544_PRE=m544, M544_ART=m544/artifact.json)."""
    return name == "m544/artifact.json" or name.startswith("m544/full_weights/")


def check_chain(art_bytes, fw_bytes, idx_bytes, measured, sizes, art_sha, fw_sha):
    """measured: {member name: sha256} of every regular member the launcher extracts; sizes: {member name: bytes}."""
    if measured.get("m544/artifact.json") != art_sha:
        die("artifact.json sha256 %s != pinned %s" % (measured.get("m544/artifact.json"), art_sha))
    try:
        art = json.loads(art_bytes.decode("utf-8"))
        art_fw = art["full_weights"]["sha256"]
    except Exception as e:  # noqa: BLE001
        die("artifact.json has no full_weights.sha256: %s" % e)
    if art_fw != fw_sha or measured.get("m544/full_weights/full_weights.json") != fw_sha:
        die("artifact.full_weights.sha256 %s / measured full_weights.json %s / pinned %s disagree"
            % (art_fw, measured.get("m544/full_weights/full_weights.json"), fw_sha))
    try:
        fw = json.loads(fw_bytes.decode("utf-8"))
        files, index = fw["files"], fw["index"]
        manifest, msizes = {}, {}
        for f in files:
            n = f["name"]
            if "/" in n or n in manifest:
                die("full_weights.json lists an invalid or duplicate name %r" % n)
            manifest[n], msizes[n] = f["sha256"], int(f["bytes"])
        if "/" in index["name"] or index["name"] in manifest:
            die("full_weights.json index name %r invalid or duplicate" % index["name"])
        manifest[index["name"]] = index["sha256"]
        total = int(fw["bytes"])
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        die("full_weights.json does not parse as the full-ft-export manifest: %s" % e)
    on_disk = {k[len("m544/full_weights/"):]: v for k, v in measured.items()
               if k.startswith("m544/full_weights/") and k != "m544/full_weights/full_weights.json"}
    if manifest != on_disk:
        die("manifest {file: sha256} map != measured map: only_manifest=%s only_measured=%s differing=%s"
            % (sorted(set(manifest) - set(on_disk)), sorted(set(on_disk) - set(manifest)),
               sorted(k for k in set(manifest) & set(on_disk) if manifest[k] != on_disk[k])))
    for n, b in msizes.items():
        if sizes.get("m544/full_weights/" + n) != b:
            die("%s: member size %s != manifest bytes %d" % (n, sizes.get("m544/full_weights/" + n), b))
    if sum(msizes.values()) != total:
        die("manifest bytes %d != sum of file bytes %d" % (total, sum(msizes.values())))
    try:
        wm = json.loads(idx_bytes.decode("utf-8"))["weight_map"]
    except Exception as e:  # noqa: BLE001
        die("%s does not parse as a safetensors index: %s" % (index["name"], e))
    if set(wm.values()) != set(msizes):
        die("index weight_map shards %s != manifest shards %s" % (sorted(set(wm.values())), sorted(msizes)))
    return len(manifest)


def cmd_verify(tar, members_spec, shas_spec, art_sha, fw_sha, out_txt):
    expect = parse_members(members_spec)
    pinned = parse_shas(shas_spec)
    try:
        with tarfile.open(tar, "r:") as tf:
            ms = tf.getmembers()
    except Exception as e:  # noqa: BLE001
        die("tar parse failed: %s" % e)
    got, where = [], {}
    for m in ms:
        if m.isdir():
            got.append((m.name.rstrip("/") + "/", "dir", 0))
        elif m.isreg():
            got.append((m.name, "reg", m.size))
            where[m.name] = (m.offset_data, m.size)
        else:
            got.append((m.name, "type%r" % m.type, m.size))
    if got != expect:
        die("member list/type/size differs from the pinned list: only_pinned=%s only_tar=%s"
            % (sorted(set(expect) - set(got)), sorted(set(got) - set(expect))))
    targets = sorted(n for n in where if launcher_extracts(n))
    if sorted(pinned) != targets:
        die("member sha256 map differs: launcher-extracted members %s != pinned %s" % (targets, sorted(pinned)))
    measured = parallel({n: (lambda n=n: hash_region(tar, where[n][0], where[n][1], "sha256")) for n in targets})
    diff = sorted(n for n in targets if measured[n] != pinned[n])
    if diff:
        die("member sha256 differs from the pinned map for %s" % ["%s %s != %s" % (n, measured[n], pinned[n]) for n in diff])
    rd = lambda n: read_region(tar, where[n][0], where[n][1])  # noqa: E731
    nchain = check_chain(rd("m544/artifact.json"), rd("m544/full_weights/full_weights.json"),
                         rd("m544/full_weights/model.safetensors.index.json"), measured,
                         {n: where[n][1] for n in where}, art_sha, fw_sha)
    with open(out_txt, "w") as f:
        for n in targets:
            f.write("%s  %s\n" % (measured[n], n))
    print("[m544_stage] member list + types + sizes + sha256 map + manifest chain OK "
          "(%d members; %d manifest files tied to artifact %s)" % (len(got), nchain, art_sha[:8]))


def cmd_chaincheck(art_path, fw_path, idx_path, art_sha, fw_sha, shas_spec, sizes_spec):
    """Self-test entry: the manifest-chain logic on real small members (shard digests taken from the pins)."""
    rb = lambda p: open(p, "rb").read()  # noqa: E731
    measured = dict(parse_shas(shas_spec))
    for p, n in ((art_path, "m544/artifact.json"), (fw_path, "m544/full_weights/full_weights.json"),
                 (idx_path, "m544/full_weights/model.safetensors.index.json")):
        got = hashlib.sha256(rb(p)).hexdigest()
        if got != measured[n]:
            die("%s sha256 %s != pinned %s" % (p, got, measured[n]))
    sizes = {m[0]: m[2] for m in parse_members(sizes_spec)}
    n = check_chain(rb(art_path), rb(fw_path), rb(idx_path), measured, sizes, art_sha, fw_sha)
    print("[chaincheck] OK %d manifest files" % n)


# ---- environment checks --------------------------------------------------------------------------------------------
def cmd_basecheck(base):
    """The source snapshot: the launcher's skip (`model*.safetensors*`) applies first, so dangling shard links in a
    Hugging Face cache snapshot pass; any other weight-like or adapter entry refuses. Only the pinned files are read."""
    if not os.path.isdir(base):
        die("BASE_HF_DIR %s is not a directory (the launcher copies config/tokenizer from it)" % base)
    names = sorted(n for n in os.listdir(base) if not n.startswith("."))  # bash `*` skips dot files, like the launcher
    bad = [n for n in names if not fnmatch.fnmatchcase(n, LAUNCHER_SKIP)
           and (any(fnmatch.fnmatchcase(n, pat) for pat in SHADOW_PATTERNS) or n == "adapter_config.json")]
    if bad:
        die("BASE_HF_DIR %s holds entries that could shadow the staged weights or break the copy: %s" % (base, bad))
    print("[m544_stage] BASE_HF_DIR clean: %d entries; launcher-skipped (never opened): %s"
          % (len(names), [n for n in names if fnmatch.fnmatchcase(n, LAUNCHER_SKIP)]))


def cmd_basecopy(base, dst, required_spec, optional_spec):
    """Copy the pinned non-weight files of the base snapshot into the new job-private `dst` and check each copy's
    sha256 against its pin. Required files must exist; optional files are copied when present. Nothing else is
    copied, so `dst` (exported to the launcher as BASE_HF_DIR) holds exactly pinned bytes."""
    req, opt = parse_shas(required_spec), parse_shas(optional_spec)
    if set(req) & set(opt) or any("/" in n or n.startswith(".") for n in list(req) + list(opt)):
        die("base pin lists overlap or name a path")
    os.mkdir(dst, 0o700)  # never exists: a reused job directory refuses here
    copied, absent, bad = [], [], []
    for n in sorted(req) + sorted(opt):
        src = os.path.join(base, n)
        if not os.path.exists(src):  # follows the snapshot symlink: missing or dangling
            if n in req:
                bad.append("%s (missing or dangling)" % n)
            else:
                absent.append(n)
            continue
        if not os.path.isfile(src):
            bad.append("%s (not a regular file)" % n)
            continue
        h = hashlib.sha256()
        with open(src, "rb") as fi, open(os.path.join(dst, n), "xb") as fo:
            for b in iter(lambda: fi.read(CHUNK), b""):
                h.update(b)
                fo.write(b)
        os.chmod(os.path.join(dst, n), 0o444)
        want = req.get(n) or opt.get(n)
        if h.hexdigest() != want:
            bad.append("%s sha256 %s != pin %s" % (n, h.hexdigest(), want))
        copied.append(n)
    if bad:
        die("BASE_HF_DIR %s does not hold the pinned base files: %s" % (base, bad))
    os.chmod(dst, 0o555)
    print("[m544_stage] BASE_HF_DIR pinned copy OK: %d files sha256-equal to pins -> %s %s; optional absent: %s"
          % (len(copied), dst, copied, absent))


def cmd_cleancheck(work_root, arm):
    stage_root = os.path.join(work_root, "stage")
    for p in (work_root, os.path.join(stage_root, "m544_extract"), os.path.join(stage_root, "backbone_%s" % arm)):
        if os.path.islink(p):
            die("%s is a symlink; refusing" % p)
        if os.path.isdir(p):
            content = sorted(os.listdir(p))
            if content:
                die("%s already exists with content %s; the launcher's mkdir -p would reuse it" % (p, content[:8]))
        elif os.path.lexists(p):
            die("%s exists and is not a directory" % p)
    print("[m544_stage] launcher work root %s, m544_extract and backbone_%s are fresh" % (work_root, arm))


def nearest(p):
    p = os.path.abspath(p)
    while not os.path.exists(p):
        p = os.path.dirname(p)
    return p


def cmd_space(tar_dir, tar_bytes, launcher_tmp, launcher_free, work_root, extract_bytes):
    need = {}

    def add(path, nbytes, label):
        p = nearest(path)
        d = os.stat(p).st_dev
        e = need.setdefault(d, [p, 0, []])
        e[1] += int(nbytes)
        e[2].append("%s %d B" % (label, int(nbytes)))

    add(tar_dir, tar_bytes, "staged tar")
    add(launcher_tmp, launcher_free, "launcher free-space floor on %s" % launcher_tmp)
    if os.stat(nearest(work_root)).st_dev != os.stat(nearest(launcher_tmp)).st_dev:
        add(work_root, extract_bytes, "m544 extract + INIT_CKPT copy")
    for d, (p, n, labels) in sorted(need.items()):
        sv = os.statvfs(p)
        avail = sv.f_bavail * sv.f_frsize
        if avail < n:
            die("%s has %d B available; need %d B (%s)" % (p, avail, n, " + ".join(labels)))
        print("[m544_stage] space OK on %s: %d B available >= %d B (%s)" % (p, avail, n, " + ".join(labels)))


def cmd_ident(path):
    st = os.stat(path)
    print("%d:%d:%d:%d:%d:%o" % (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns,
                                 stat.S_IMODE(st.st_mode)))


# ---- probe: the exact operations above, on tiny files, before any download ----------------------------------------
def cmd_probe(d):
    me = [sys.executable, "-I", "-B", os.path.abspath(__file__)]
    p = os.path.join(d, "w.bin")
    cmd_create(p)
    data = os.urandom(3000)
    r = subprocess.run(me + ["write", p, "1000", "3000", os.path.join(d, "c1")], input=data)
    if r.returncode != 0 or open(os.path.join(d, "c1")).read().strip() != "3000":
        die("probe: write at offset failed (rc=%d)" % r.returncode)
    r = subprocess.run(me + ["write", p, "0", "1000", os.path.join(d, "c2")], input=data[:10],
                       stderr=subprocess.DEVNULL)
    if r.returncode != 5:
        die("probe: short stream was not refused (rc=%d)" % r.returncode)
    r = subprocess.run(me + ["write", p, "0", "1000", os.path.join(d, "c3")], input=data,
                       stderr=subprocess.DEVNULL)
    if r.returncode != 5:
        die("probe: long stream was not refused (rc=%d)" % r.returncode)
    if os.stat(p).st_size != 4000 or read_region(p, 1000, 3000) != data:
        die("probe: bytes written at offset do not read back")
    whole = open(p, "rb").read()
    b64 = [base64.b64encode(hashlib.md5(whole[i * 2000:(i + 1) * 2000]).digest()).decode() for i in range(2)]
    md5parts_check(p, "2000", b64)
    # tiny GNU tar with the launcher's member layout; tarfile walk + offset hashing as in verify
    tp = os.path.join(d, "probe.tar")
    src = os.path.join(d, "src")
    os.makedirs(os.path.join(src, "m544", "full_weights"))
    blobs = {"m544/artifact.json": b'{"full_weights": {"sha256": "x"}}', "m544/full_weights/a.safetensors": os.urandom(5000)}
    for n, b in blobs.items():
        with open(os.path.join(src, n), "wb") as f:
            f.write(b)
    with tarfile.open(tp, "w", format=tarfile.GNU_FORMAT) as tf:
        for n in ("m544", "m544/artifact.json", "m544/full_weights", "m544/full_weights/a.safetensors"):
            tf.add(os.path.join(src, n), arcname=n, recursive=False)
    with tarfile.open(tp, "r:") as tf:
        for m in tf.getmembers():
            if m.isreg() and hash_region(tp, m.offset_data, m.size, "sha256") != hashlib.sha256(blobs[m.name]).hexdigest():
                die("probe: tarfile offset hashing disagrees for %s" % m.name)
    for n, b in blobs.items():
        with open(os.path.join(d, "probe_%s.sha256" % os.path.basename(n)), "w") as f:
            f.write(hashlib.sha256(b).hexdigest() + "\n")
    sv = os.statvfs(d)
    if sv.f_bavail * sv.f_frsize <= 0:
        die("probe: statvfs reports no available bytes on %s" % d)
    os.chmod(p, 0o444)
    if os.geteuid() == 0:
        print("[m544_stage] WARN: running as root; read-only mode on the staged tar does not stop writes")
    else:
        try:
            os.open(p, os.O_WRONLY)
            die("probe: a read-only file accepted O_WRONLY")
        except PermissionError:
            pass
    print("[m544_stage] python probe OK (%s %s)" % (sys.executable, sys.version.split()[0]))


def main():
    if len(sys.argv) < 2:
        die("usage: m544_stage.py <command> ...")
    cmd, args = sys.argv[1], sys.argv[2:]
    fns = {"create": cmd_create, "write": cmd_write, "md5parts": cmd_md5parts, "verify": cmd_verify,
           "chaincheck": cmd_chaincheck, "basecheck": cmd_basecheck, "basecopy": cmd_basecopy, "cleancheck": cmd_cleancheck,
           "space": cmd_space, "ident": cmd_ident, "probe": cmd_probe}
    if cmd not in fns:
        die("unknown command %s" % cmd)
    try:
        fns[cmd](*args)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        die("%s failed: %s: %s" % (cmd, type(e).__name__, e))


if __name__ == "__main__":
    main()
M544_PY_EOF
  h=( "${M544_PY}" -I -B "${M544_TOOL}" )

  # 1b. Probe the exact operations on tiny files before downloading anything.
  local pd="${M544_DIR}/probe"
  mkdir "${pd}" "${pd}/x"
  m544_budget tb "${M544_C_PROBE_TIMEOUT_S}"
  timeout -k 10 "${tb}" "${h[@]}" probe "${pd}" || m544_refuse "python probe failed or timed out"
  tar xf "${pd}/probe.tar" -C "${pd}/x" "m544/full_weights" "m544/artifact.json" || m544_refuse "probe: launcher-form 'tar xf <tar> -C <dir> <members>' failed"
  [ "$(sha256sum "${pd}/x/m544/artifact.json" | cut -d' ' -f1)" = "$(cat "${pd}/probe_artifact.json.sha256")" ] || m544_refuse "probe: extracted artifact sha256 differs"
  [ "$(sha256sum "${pd}/x/m544/full_weights/a.safetensors" | cut -d' ' -f1)" = "$(cat "${pd}/probe_a.safetensors.sha256")" ] || m544_refuse "probe: extracted shard sha256 differs"
  rc=0; timeout -k 1 1 sleep 5 || rc=$?
  [ "${rc}" -eq 124 ] || m544_refuse "probe: 'timeout 1 sleep 5' returned ${rc}, expected 124"
  local head512
  m544_budget tb "${M544_C_PROBE_TIMEOUT_S}"
  head512=$(timeout -k 10 "${tb}" bash -c 'set -o pipefail; gcloud storage cat --range=0-511 "$1" | sha256sum' _ "$(m544_part 0)" | cut -d' ' -f1) \
    || m544_refuse "probe: 'gcloud storage cat --range=0-511 $(m544_part 0)' failed"
  [ "${head512}" = "${M544_C_HEAD512_SHA256}" ] || m544_refuse "probe: first 512 B of part00 sha256 ${head512} != pinned ${M544_C_HEAD512_SHA256}"
  echo "[m544_stage] probes OK (python write/short/long stream, md5 regions, tarfile, statvfs, read-only; tar xf; sha256sum; timeout; gcloud range read)"
  # The launcher's import preflight (same imports, PYTHONPATH and offline env) before any weight download; spatial_v2
  # comes from the default tar the launcher itself fetches.
  local s2="${pd}/s2" ncode="${W}/code/work_nav_e2e_vla"
  mkdir "${s2}" "${s2}/x"
  m544_budget tb "${M544_C_PROBE_TIMEOUT_S}"
  timeout -k 10 "${tb}" gcloud storage cp "${M544_C_S2_CODE_TAR}" "${s2}/s2.tar.zst" >/dev/null 2>&1 || m544_refuse "probe: cannot fetch ${M544_C_S2_CODE_TAR}"
  zstd -dc "${s2}/s2.tar.zst" | tar -xf - -C "${s2}/x" || m544_refuse "probe: cannot extract ${M544_C_S2_CODE_TAR}"
  echo "[m544_stage] probe: launcher spatial_v2 code tar sha256 $(sha256sum "${s2}/s2.tar.zst" | cut -d' ' -f1) (recorded, not pinned)"
  m544_budget tb "${M544_C_IMPORT_TIMEOUT_S}"
  timeout -k 10 "${tb}" env PATH="${ENV_BIN:-/project/community/jjyeung/45e92888780e/envs/e_sv/bin}:${PATH}" \
    PYTHONPATH="${ncode}:${s2}/x:${W}/code:${PYTHONPATH:-}" HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 \
    TMPDIR="${pd}" XDG_CACHE_HOME="${pd}/xdg" HF_HOME="${pd}/hf" TORCH_HOME="${pd}/torch" TRITON_CACHE_DIR="${pd}/triton" \
    XDG_CONFIG_HOME="${pd}/xdg_config" MPLCONFIGDIR="${pd}/mpl" "${M544_PY}" -B -c '
import torch, transformers, train_nav_vla
from torch.distributed.fsdp import MixedPrecisionPolicy, fully_shard
from spatial_v2.stage2_model import apply_fsdp2_mixed_precision, _register_fsdp2_pytree_dataclasses
_register_fsdp2_pytree_dataclasses()
print(f"[m544_stage] probe: launcher imports OK torch={torch.__version__} transformers={transformers.__version__} fsdp2_pytree=OK", flush=True)
' || m544_refuse "probe: the launcher's import preflight failed under ${M544_PY}"

  # 1c. What the launcher will copy and where it will extract.
  "${h[@]}" basecheck "${M544_BASE_HF_DIR}"
  "${h[@]}" basecopy "${M544_BASE_HF_DIR}" "${M544_BASE_COPY}" "${M544_C_BASE_REQUIRED}" "${M544_C_BASE_OPTIONAL}"
  "${h[@]}" cleancheck "${M544_WORK_ROOT}" N1
  if [ "${M544_PF}" = 1 ]; then
    echo "[m544_stage] preflight: space check skipped (the compute node's /tmp needs ${total} B + ${M544_C_LAUNCHER_FREE_BYTES} B)"
  else
    "${h[@]}" space "${M544_DIR}" "${total}" "${M544_C_LAUNCHER_TMP}" "${M544_C_LAUNCHER_FREE_BYTES}" "${M544_WORK_ROOT}" "${M544_C_EXTRACT_BYTES}"
  fi
  local free_gib  # the launcher's own free-space read, exactly as it parses it
  free_gib=$(df -BG "${M544_C_LAUNCHER_TMP}" | awk 'NR==2 {gsub("G","",$4); print $4}')
  case "${free_gib}" in ''|*[!0-9]*) m544_refuse "probe: the launcher's 'df -BG ${M544_C_LAUNCHER_TMP}' check would read '${free_gib}', not an integer" ;; esac
  [ "${M544_PF}" = 1 ] || [ "${free_gib}" -gt $(( (M544_C_LAUNCHER_FREE_BYTES + total) >> 30 )) ] \
    || m544_refuse "probe: the launcher's 'df -BG' reads ${free_gib} GiB; after the ${total} B tar lands it must still read >= $(( M544_C_LAUNCHER_FREE_BYTES >> 30 )) GiB"
  echo "[m544_stage] launcher 'df -BG ${M544_C_LAUNCHER_TMP}' reads ${free_gib} GiB"

  # 1d. GCS metadata of every part must equal the pinned size and MD5.
  for (( i = 0; i < np; i++ )); do
    obj=$(m544_part "${i}")
    m544_budget tb "${M544_C_META_TIMEOUT_S}"
    meta=$(timeout -k 10 "${tb}" gcloud storage ls -L "${obj}") || m544_refuse "cannot stat ${obj}"
    got_len=$(printf '%s\n' "${meta}" | awk -F': *' '/Content-Length:/ {print $2; exit}' | tr -dc '0-9')
    got_md5=$(printf '%s\n' "${meta}" | awk -F': *' '/Hash \(MD5\):/ {print $2; exit}' | tr -d ' \r')
    [ "${got_len}" = "${ps}" ] || m544_refuse "${obj} Content-Length ${got_len} != ${ps}"
    [ "${got_md5}" = "${md5s[$i]}" ] || m544_refuse "${obj} GCS MD5 ${got_md5} != pinned ${md5s[$i]}"
  done
  echo "[m544_stage] GCS metadata OK for ${np} parts"
  [ "${M544_PF}" = 0 ] || exit 0  # preflight stops here: nothing below runs on the submit host

  # 1e. Stream every part into its own byte range of one new file, in parallel; each stream is counted and bounded.
  "${h[@]}" create "${M544_OUT}"
  m544_budget tb "${M544_C_DL_TIMEOUT_S}"
  pids=()
  for (( i = 0; i < np; i++ )); do
    timeout -k 30 "${tb}" bash -c 'set -o pipefail; gcloud storage cat "$1" | "$2" -I -B "$3" write "$4" "$5" "$6" "$7"' \
      _ "$(m544_part "${i}")" "${M544_PY}" "${M544_TOOL}" "${M544_OUT}" "$(( i * ps ))" "${ps}" "${M544_DIR}/part${i}.bytes" \
      > "${M544_DIR}/part${i}.log" 2>&1 &
    pids+=("$!")
  done
  fail=""
  for (( i = 0; i < np; i++ )); do
    rc=0; wait "${pids[$i]}" || rc=$?
    case "${rc}" in
      0) ;;
      124|137) fail+=" part${i}:timed_out_after_${tb}s" ;;
      *) fail+=" part${i}:rc=${rc}" ;;
    esac
  done
  if [ -n "${fail}" ]; then
    for (( i = 0; i < np; i++ )); do sed "s/^/  [part${i}] /" "${M544_DIR}/part${i}.log" >&2 || true; done
    m544_refuse "download failed:${fail}"
  fi
  for (( i = 0; i < np; i++ )); do
    [ "$(cat "${M544_DIR}/part${i}.bytes")" = "${ps}" ] || m544_refuse "part${i}: stream delivered $(cat "${M544_DIR}/part${i}.bytes") B, expected ${ps} B"
  done
  echo "[m544_stage] downloaded ${np} x ${ps} B (each stream counted) by ${SECONDS} s after M544_PAYLOAD_START"

  # 1f. Read-only before verification, so the verified bytes are the bytes handed off.
  chmod 0444 "${M544_OUT}"
  local ident0 ident1
  ident0=$("${h[@]}" ident "${M544_OUT}")

  # 1g. Re-read every part's byte range from disk and check its MD5; then members, types, sizes, sha256 map, manifest.
  m544_budget tb "${M544_C_VERIFY_TIMEOUT_S}"
  timeout -k 10 "${tb}" "${h[@]}" md5parts "${M544_OUT}" "${ps}" "${md5s[@]}" || m544_refuse "on-disk MD5 check failed or timed out"
  m544_budget tb "${M544_C_VERIFY_TIMEOUT_S}"
  timeout -k 10 "${tb}" "${h[@]}" verify "${M544_OUT}" "${M544_C_MEMBERS}" "${M544_C_MEMBER_SHA256}" \
    "${M544_C_ART_SHA256}" "${M544_C_FW_SHA256}" "${M544_DIR}/member_sha256.txt" || m544_refuse "member/sha256/manifest verification failed or timed out"

  # 1h. Hand-off: the file verified is the file on disk now (same inode, size, mtime, ctime, mode 0444).
  ident1=$("${h[@]}" ident "${M544_OUT}")
  [ "${ident1}" = "${ident0}" ] || m544_refuse "${M544_OUT} changed during verification (${ident0} -> ${ident1})"
  case "${ident1##*:}" in 444) ;; *) m544_refuse "${M544_OUT} mode ${ident1##*:} is not 0444" ;; esac
  {
    echo "M544_STAGE_OK $(date -u +%FT%TZ) elapsed_s=${SECONDS} (since M544_PAYLOAD_START)"
    echo "source=$(m544_part 0 | sed 's/part00-of/partNN-of/') parts=${np}x${ps} tar_ident=${ident1}"
    echo "M544_TAR=${M544_OUT} M544_PRE=m544 M544_ART=m544/artifact.json M544_ART_SHA=${M544_C_ART_SHA256}"
    cat "${M544_DIR}/member_sha256.txt"
  } | tee "${M544_DIR}/M544_STAGE_RECEIPT.txt"
  chmod 0555 "${M544_DIR}"
}

# 2. Everything before the launcher that can stall (gcloud config copy from /project, code fetch, BASE_HF_DIR read,
#    probes, m544 staging) runs in its own process group. The parent kills that group once SECONDS (counted from
#    M544_PAYLOAD_START) passes the deadline plus a grace, then exits 5 after the bounded flush in the EXIT trap.
m544_prelaunch() {
  set -euo pipefail
  cp -r /project/community/jjyeung/gcloud/. "${CLOUDSDK_CONFIG}/"
  fetch_extract "${GCS_CODE_TAR}"
  [ -f "${W}/code/${ORCH_REL}" ] || { echo "FATAL: ${ORCH_REL} not in ${GCS_CODE_TAR}" >&2; exit 1; }
  echo "[orch_submit] verified code at ${W}/code (sha256 ${M544_C_CODE_SHA256} = pin)"
  set +e
  ( m544_stage "$@" )
  m544_rc=$?
  set -e
  [ "${m544_rc}" -eq 0 ] || { echo "M544_STAGE_REFUSED: staging exited rc=${m544_rc}; the launcher was not started" >&2; exit 5; }
}
set -m  # job control: the background pre-launch phase gets its own process group
( m544_prelaunch "$@" ) &
m544_pid=$!
set +m
while kill -0 "${m544_pid}" 2>/dev/null && [ "${SECONDS}" -lt $(( M544_C_PRELAUNCH_DEADLINE_S + M544_C_KILL_GRACE_S )) ]; do sleep 1; done
if kill -0 "${m544_pid}" 2>/dev/null; then
  echo "M544_STAGE_REFUSED: pre-launch deadline: ${SECONDS} s after M544_PAYLOAD_START > ${M544_C_PRELAUNCH_DEADLINE_S} s + ${M544_C_KILL_GRACE_S} s grace; killing the pre-launch process group" >&2
  kill -TERM -- "-${m544_pid}" 2>/dev/null || true
  m544_t=$(( SECONDS + 10 )); while kill -0 "${m544_pid}" 2>/dev/null && [ "${SECONDS}" -lt "${m544_t}" ]; do sleep 1; done
  kill -KILL -- "-${m544_pid}" 2>/dev/null || true
fi
m544_rc=0; wait "${m544_pid}" || m544_rc=$?
[ "${m544_rc}" -eq 0 ] || { echo "M544_STAGE_REFUSED: pre-launch phase exited rc=${m544_rc} at ${SECONDS} s; the launcher was not started" >&2; exit 5; }
if [ "${M544_PF}" = 1 ]; then
  echo "M544_PREFLIGHT_OK $(date -u +%FT%TZ) elapsed_s=${SECONDS}: every check before the m544 download passed; nothing downloaded, nothing submitted"
  exit 0
fi
# Hand the SHA-256-verified extracted tree to the launcher so it never re-downloads unverified code.
if [ -d "${W}/code/spatial_v2" ]; then
  export CODE_ROOT="${W}/code"
else
  S2_PKG="$(find "${W}/code" -mindepth 2 -maxdepth 3 -type d -name spatial_v2 | head -n 1 || true)"
  if [ -n "${S2_PKG}" ]; then export CODE_ROOT="$(dirname "${S2_PKG}")"; fi
fi
export M544_TAR="${M544_OUT}" M544_PRE="m544" M544_ART="m544/artifact.json" M544_ART_SHA="${M544_C_ART_SHA256}" BASE_HF_DIR="${M544_BASE_COPY}"
echo "[orch_submit] launcher start at ${SECONDS} s after M544_PAYLOAD_START: BASE_HF_DIR=${BASE_HF_DIR} M544_TAR=${M544_TAR} CODE_ROOT=${CODE_ROOT:-<unset>}"
trap - EXIT
exec bash "${W}/code/${ORCH_REL}" "$@"
PAYLOAD_M544_EOF
  if [ "${ORCH_SUBMIT_PREFLIGHT:-0}" != "0" ]; then
    # Preflight: run this payload here, on the submit host, as job id preflight<UTC>p<pid>. It stops before the m544
    # download, never execs the launcher, and never reaches sbatch. Its private dir /tmp/orch_<id> (0700) is left behind.
    m544_pf_id="preflight$(date -u +%Y%m%dT%H%M%SZ)p$$"
    mkdir -m 0700 "/tmp/orch_${m544_pf_id}" || m544_submit_refuse "cannot create the private preflight dir /tmp/orch_${m544_pf_id}"
    printf '%s\n' "${PAYLOAD}" > "/tmp/orch_${m544_pf_id}/preflight_payload.sh"
    m544_pf_rc=0; SLURM_JOB_ID="${m544_pf_id}" bash "/tmp/orch_${m544_pf_id}/preflight_payload.sh" "$@" || m544_pf_rc=$?
    echo "M544_PREFLIGHT_DONE rc=${m544_pf_rc} dir=/tmp/orch_${m544_pf_id} (nothing downloaded beyond small files; nothing submitted)"
    exit "${m544_pf_rc}"
  fi
fi
# --- end train_nav arm-N1 m544 mode ---

B64="$(printf '%s\n' "${PAYLOAD}" | base64 -w0)"
QARGS=""
for a in "$@"; do QARGS+=" $(printf '%q' "$a")"; done
WRAP="echo ${B64} | base64 -d > /tmp/orch_wrap_\${SLURM_JOB_ID}.sh; exec bash /tmp/orch_wrap_\${SLURM_JOB_ID}.sh${QARGS}"

CMD=(sbatch --parsable
  --job-name="${LOGNAME_}" --partition=advanced --qos=adv_4gpu_qos
  --nodes=1 --ntasks=1 --mem=512G
  ${RES}
  --output="/tmp/${LOGNAME_}_%j.out" --error="/tmp/${LOGNAME_}_%j.err"
  --export=ALL
  ${SBATCH_EXTRA:-}
  --wrap "${WRAP}")

if [ "${ORCH_SUBMIT_DRY_RUN:-0}" = "1" ]; then
  printf 'DRY RUN (not submitted):\n'
  printf '  %q' "${CMD[@]:0:${#CMD[@]}-2}"; printf ' --wrap <%d-byte wrap>\n' "${#WRAP}"
  printf '%s\n' "${PAYLOAD}"
  exit 0
fi
"${CMD[@]}"
