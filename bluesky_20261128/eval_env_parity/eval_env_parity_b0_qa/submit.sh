export RUN_ID=b0_envparity_vsti450_revsi999_20261130 \
  HF_BASELINE_DIR=/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a \
  HF_THINK_MODE=nothink \
  HF_PROCESSOR=image_only \
  HF_FORMAT_INSTRUCTION=1 \
  HF_PREFILL_ANSWER=1 \
  MAX_NEW_TOKENS=32 \
  NUM_SHARDS=1 \
  BENCHMARKS=vsti450,revsi999 \
  GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/b0_vsti450_revsi999 \
  GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/live_logs/b0_vsti450_revsi999 \
  SBATCH_EXTRA="-J a15_b0_parity -A mt01 -p general -q general_qos --gpus-per-node=1 -c 16 --mem=128G --time=01:30:00 --no-requeue"
echo "== dry"; ORCH_SUBMIT_DRY_RUN=1 bash -s eval_qa <<'HELPER_EOF' | head -2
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
echo "== submit"; bash -s eval_qa <<'HELPER_EOF'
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
echo "== squeue"; squeue -u jjyeung -h -o "%i %j %P %q %T %l %b %R"
