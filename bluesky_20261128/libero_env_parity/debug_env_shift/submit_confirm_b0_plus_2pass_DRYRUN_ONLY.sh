# PREPARED, NOT SUBMITTED (lane debug_libero_env_shift, 2026-12-01). Run from trinity-2-18 in bluesky_20261128/:
#   timeout 120 ssh orchard 'bash -s' < logs/libero_env_parity/debug_env_shift/submit_confirm_b0_plus_2pass.sh
# then `scontrol release <jobid>` behind the QA evaluation. 1 GPU on general, held. Re-runs banked B0 on all 376 +Cam
# episodes TWICE in the rebuilt environment (two fresh policy servers; cell "#r2" writes eval/step_10000_plus_r2/), with
# the rebuilt renderer exactly as in smoke job 178271 (PARITY_OSMESA_SPEC=rebuilt; mesalib 24.0.7 renders bit-identical
# frames, so it is not needed). Code: libero_parity_code_v3_dbg1 = code_v3r2 + the optional job-local OSMesa block + the
# "#rep" cell suffix. Output: gs://.../eval_env_parity_20261130/debug_env_shift/confirm_b0_plus_2pass/ (must be empty).
# TRITON_PRINT_AUTOTUNING=1 only logs each server's chosen Triton kernel configs (server.log per pass).
# Single-pass variant: PARITY_CELLS=plus_camera:libero_spatial and --time=01:30:00.
set -uo pipefail
unset ARM CKPT_GCS EXPECT_CRC32C GCS_OUT_PREFIX GCS_LIVE_LOG_URI PARITY_CELLS PARITY_DRY PARITY_SETUP_ONLY PARITY_JOB_LIMIT_S PARITY_TIMEOUT_PLUS_MIN PARITY_TIMEOUT_SPATIAL_MIN PARITY_START_WINDOW_MIN PARITY_STALL_MIN PARITY_OSMESA_SPEC VW V K VG VP MUJOCO_GL PYOPENGL_PLATFORM LIMIT_TASKS BASE_VLM SEND_STATE VIDEOS VIDEO_EVERY SBATCH_EXTRA GCS_CODE_TAR GCS_EXTRA_CODE_TAR
export ARM=b0 CKPT_GCS=gs://cmu-gpucloud-jjyeung/vla_libero/B0_spd5_s0_s17_k10_j176727 EXPECT_CRC32C='+m7Ocg==' \
  GCS_OUT_PREFIX=gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/debug_env_shift/confirm_b0_plus_2pass \
  GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/debug_env_shift/live/confirm_b0_plus_2pass \
  GCS_CODE_TAR=gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/debug_env_shift/code/libero_parity_code_v3_dbg1.tar.zst \
  GCS_EXTRA_CODE_TAR= PARITY_CELLS='plus_camera:libero_spatial,plus_camera:libero_spatial#r2' PARITY_OSMESA_SPEC=rebuilt TRITON_PRINT_AUTOTUNING=1 \
  SBATCH_EXTRA="-J a15_lb_confirm -A mt01 -p general -q general_qos --gpus-per-node=1 -c 20 --mem=192G --time=02:30:00 --no-requeue --hold" ORCH_SUBMIT_DRY_RUN=1
echo "== user's jobs before"; squeue -u jjyeung -h -o '%i %P %j %T %R' | head -20
bash -s libero_parity <<'HELPER_EOF'
#!/usr/bin/env bash
# ==============================================================================
# Zero-/project-write, zero-/home-write Orchard submit helper.
# COPY of spatial_v2/orchard_submit_gcs.sh for lane libero_env_parity_b0_b1 (2026-11-30): adds only the launcher keys
# 'libero_parity' (1-GPU general job) and 'libero_parity_probe' (CPU-only preempt job for PARITY_SETUP_ONLY=1); both use
# the code_v3 tar vla_libero/eval_env_parity_20261130/code/libero_parity_code_v3r2.tar.zst.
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
  libero_parity) REL="libero_env_parity/libero_parity_launch.sh";     LOGNAME_="a15_lb_parity";  TAR="${BUCKET}/vla_libero/eval_env_parity_20261130/code/libero_parity_code_v3r2.tar.zst"; RES="--account=mt01 --partition=general --qos=general_qos --gpus-per-node=1 --cpus-per-task=20 --mem=192G --time=06:00:00 --no-requeue";;
  libero_parity_probe) REL="libero_env_parity/libero_parity_launch.sh"; LOGNAME_="a15_lb_probe"; TAR="${BUCKET}/vla_libero/eval_env_parity_20261130/code/libero_parity_code_v3r2.tar.zst"; RES="--account=mt01 --partition=preempt --qos=preempt_qos --cpus-per-task=16 --mem=64G --time=00:45:00 --no-requeue";;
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
HELPER_EOF
echo "SUBMIT_RC=$?"
squeue -u jjyeung -h -o '%i %P %j %T %R' | grep a15_lb_confirm
