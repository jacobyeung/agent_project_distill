#!/usr/bin/env bash
# ==============================================================================
# Zero-/project-write, zero-/home-write Orchard submit helper.
# COPY of spatial_v2/orchard_submit_gcs.sh (sha256 fd431f55...) for lane libero_three_pass_protocol (2026-12-01).
# Adds only optional in-job pins, all checked on the compute node before the launcher runs:
#   EXPECT_CODE_TAR_SHA256 / EXPECT_EXTRA_CODE_TAR_SHA256: the code tars must hash to these values (not only to
#     their own GCS .sha256 sidecars);
#   EXPECT_SEALED_WEIGHTS_SHA256: the payload downloads ${GCS_SEALED_BUNDLE} itself, requires the downloaded
#     dtype_manifest.json to record this weights_sha256 (and no unified-format files), and hands the copy to the launcher
#     through SEALED_BUNDLE_DIR (the launcher skips its own download); the trainer hashes those same weight bytes against
#     that manifest and fails closed, so the loaded weights equal this sha.
# COPY 2 (lane libero_ft_harden_and_matched_arms, 2026-12-01): + the m544 GCS staging block of
#   stage/n1_v4_m544_from_gcs/orchard_submit_gcs_m544.sh (sha256 688d689b..., used by job 178017), verbatim, active only with
#   M544_GCS_PREFIX set and ARM=N1; + an M544_SHELL_HF=1 block that turns the staged tar into an HF directory and exports
#   INIT_CKPT for the Stage-2 launcher. Without those variables this helper behaves as orchard_submit_gcs_ft.sh.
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
  if [ -n "${2:-}" ]; then
    [ "${got}" = "$2" ] || { echo "FATAL: ${uri} sha256 ${got} is not the pinned $2" >&2; exit 1; }
    echo "[orch_submit] ${base} sha256 ${got} = pinned value"
  fi
  zstd -dc "${W}/stage/${base}" | tar -x -C "${W}/code"
}
fetch_extract "${GCS_CODE_TAR}" "${EXPECT_CODE_TAR_SHA256:-}"
if [ -n "${GCS_EXTRA_CODE_TAR:-}" ]; then fetch_extract "${GCS_EXTRA_CODE_TAR}" "${EXPECT_EXTRA_CODE_TAR_SHA256:-}"; fi
if [ -n "${EXPECT_SEALED_WEIGHTS_SHA256:-}" ]; then
  # Download the sealed bundle once, here, and hash the exact bytes the trainer will load; the launcher then uses this
  # copy (SEALED_BUNDLE_DIR exists, so it skips its own download) and the trainer re-hashes it against dtype_manifest.json.
  [ -n "${GCS_SEALED_BUNDLE:-}" ] || { echo "FATAL: EXPECT_SEALED_WEIGHTS_SHA256 set but GCS_SEALED_BUNDLE is empty" >&2; exit 1; }
  SB="${W}/sealed_bundle"
  mkdir -p "${SB}"
  gcloud storage cp -r "${GCS_SEALED_BUNDLE%/}/*" "${SB}/"
  if [ -e "${SB}/bundle_config.json" ] || [ -e "${SB}/model.safetensors" ]; then
    echo "FATAL: ${GCS_SEALED_BUNDLE} holds unified-format files (bundle_config.json/model.safetensors) that the loader would prefer" >&2; exit 1
  fi
  wfile="$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["weights_file"])' "${SB}/dtype_manifest.json")"
  got_w="$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["weights_sha256"])' "${SB}/dtype_manifest.json")"
  [ "${got_w}" = "${EXPECT_SEALED_WEIGHTS_SHA256}" ] || { echo "FATAL: dtype_manifest.json weights_sha256 ${got_w} is not the expected ${EXPECT_SEALED_WEIGHTS_SHA256}" >&2; exit 1; }
  [ -s "${SB}/${wfile}" ] || { echo "FATAL: weights file ${wfile} missing in ${SB}" >&2; exit 1; }
  # No second hash here: the trainer (cold_load_consolidated_bundle, verify_sha256=True) hashes ${SB}/${wfile} against
  # this same dtype_manifest.json, now known to record the expected sha, and fails closed (saves ~1 min of the 24 h limit).
  export SEALED_BUNDLE_DIR="${SB}"
  echo "[orch_submit] sealed bundle in ${SB}: dtype_manifest.json weights_sha256 = expected ${EXPECT_SEALED_WEIGHTS_SHA256}; the trainer hashes ${wfile} against it; SEALED_BUNDLE_DIR set"
fi
[ -f "${W}/code/${ORCH_REL}" ] || { echo "FATAL: ${ORCH_REL} not in ${GCS_CODE_TAR}" >&2; exit 1; }
# Hand the SHA-256-verified extracted tree to the launcher so it never re-downloads unverified code.
if [ -d "${W}/code/spatial_v2" ]; then
  export CODE_ROOT="${W}/code"
else
  S2_PKG="$(find "${W}/code" -mindepth 2 -maxdepth 3 -type d -name spatial_v2 | head -n 1 || true)"
  if [ -n "${S2_PKG}" ]; then export CODE_ROOT="$(dirname "${S2_PKG}")"; fi
fi
echo "[orch_submit] verified code at ${W}/code; CODE_ROOT=${CODE_ROOT:-<unset>}"
# --- m544 GCS staging (n1_v4_m544_from_gcs). Defines m544_stage_from_gcs; runs nothing on its own. ---
# Called inside the Orchard job, before the launcher, as: m544_stage_from_gcs "$@"   ("$@" = launcher args).
# Active only when M544_GCS_PREFIX is set and the arm is N1 (positional $1, else ARM, else N0, as the launcher reads it).
# Streams the N parts of the step-544 export tar straight into one job-local file (each part written at its own
# offset, in parallel), checks every part's GCS size + MD5 against pinned values, re-reads each part's bytes from
# disk and checks their MD5, checks the exact member list, then hashes every member the launcher will extract and
# checks the sha256 chain artifact.json -> full_weights.json -> shards/index. On success it exports
#   M544_TAR=<job-local tar>  M544_PRE=m544  M544_ART=m544/artifact.json  M544_ART_SHA=<pinned artifact sha>
# for the unchanged signed-off launcher. Any mismatch exits 5 before the launcher starts.
m544_stage_from_gcs() {
  [ -n "${M544_GCS_PREFIX:-}" ] || return 0
  local arm="${1:-${ARM:-N0}}"
  if [ "${arm}" != "N1" ]; then
    echo "[m544_stage] M544_GCS_PREFIX set but arm=${arm}; nothing to stage"
    return 0
  fi
  local np="${M544_GCS_NPARTS:-4}"
  local ps="${M544_PART_BYTES:-5395758080}"
  # GCS base64 MD5 of part00..part(np-1), space separated (gcloud storage ls -L, 2026-11-30).
  local md5s="${M544_PART_MD5S:-Xi20/vGu9vdj15wMHN+O6g== SC1jCb+r3+hOIxmdQf/RJw== pee0rwP+yLJnYro5Y5c1OA== 2zzgIpB5yO/jWVnCfIHnDw==}"
  local art_sha="${M544_EXPECT_ART_SHA:-1d6eeb28f51688c414cfe069d3d9da2f9308a4d8cc7b80261b14a5973c5f15ef}"
  local fw_sha="${M544_EXPECT_FW_SHA:-211ae87b0bb03bb0c3d43c1c1412e0f346591ab4ddc75b4d754de2740da0a302}"
  # Exact member list (tar -tf order) and the sha256 of every member the launcher extracts.
  local members="${M544_EXPECT_MEMBERS:-m544/
m544/artifact.json
m544/full_weights/
m544/full_weights/model-00004-of-00005.safetensors
m544/full_weights/full_weights.json
m544/full_weights/model-00001-of-00005.safetensors
m544/full_weights/model-00002-of-00005.safetensors
m544/full_weights/model.safetensors.index.json
m544/full_weights/model-00003-of-00005.safetensors
m544/full_weights/model-00005-of-00005.safetensors
m544/heads.pt}"
  local member_shas="${M544_EXPECT_MEMBER_SHAS:-1d6eeb28f51688c414cfe069d3d9da2f9308a4d8cc7b80261b14a5973c5f15ef  m544/artifact.json
dcb1b4d7bf4bdaabbe21b0a806ec77a30a1424f6a77321083aaf1fcd0aace60d  m544/full_weights/model-00004-of-00005.safetensors
211ae87b0bb03bb0c3d43c1c1412e0f346591ab4ddc75b4d754de2740da0a302  m544/full_weights/full_weights.json
370aeee56b0c963d7e45d94949c9b7da141127605f8a79b6fba2ef4d475e387e  m544/full_weights/model-00001-of-00005.safetensors
1874bffecaa0b43461cf2a1065a55b452eeba14a5bfce8739f8c4a45333669ed  m544/full_weights/model-00002-of-00005.safetensors
0b9c264667c8a50283feffb73508c82b6e10b82e852ea4c98bf8adae78903b70  m544/full_weights/model.safetensors.index.json
2e7dd63b1ff6f8e2b67269878500298234934d3cebf36c48e9374d7cfbbc1a98  m544/full_weights/model-00003-of-00005.safetensors
e873690fd91e4c059a10b4453cc0d44322ecec1ea9ff2c6bcf0e248c4734fb36  m544/full_weights/model-00005-of-00005.safetensors}"
  local min_free_after_gib="${M544_MIN_FREE_AFTER_GIB:-250}"
  local dir="${M544_STAGE_DIR:-${W:-/tmp/orch_${SLURM_JOB_ID:-local}}/m544}"  # W = the submit payload's /tmp/orch_<job>
  local out="${dir}/mstop.tar"
  local total=$(( np * ps ))
  local t0; t0=$(date +%s)
  local fail=0 i obj meta got_len got_md5 pid rc
  m544_die() { echo "M544_STAGE_REFUSED: $*" >&2; exit 5; }
  b64_to_hex() { printf '%s' "$1" | base64 -d | od -An -v -tx1 | tr -d ' \n'; }

  echo "[m544_stage] $(date -u +%FT%TZ) prefix=${M544_GCS_PREFIX} parts=${np}x${ps} dest=${out}"
  for t in gcloud dd md5sum sha256sum base64 od tar stat df awk grep; do
    command -v "${t}" >/dev/null 2>&1 || m544_die "missing tool ${t}"
  done
  set -- ${md5s}
  [ "$#" -eq "${np}" ] || m544_die "M544_PART_MD5S has $# entries, expected ${np}"
  mkdir -p "${dir}"
  [ ! -e "${out}" ] || m544_die "${out} already exists; refusing to reuse it"
  local free_gib; free_gib=$(df -BG --output=avail "${dir}" | tail -n 1 | tr -dc '0-9')
  local need_gib=$(( (total + (1<<30) - 1) / (1<<30) + min_free_after_gib ))
  [ "${free_gib:-0}" -ge "${need_gib}" ] || m544_die "${dir} has ${free_gib} GiB free; need ${need_gib} GiB (tar + ${min_free_after_gib} GiB the launcher requires)"

  # 1. GCS metadata of every part must equal the pinned size and MD5.
  for (( i = 0; i < np; i++ )); do
    obj=$(printf '%s.part%02d-of-%02d' "${M544_GCS_PREFIX}" "${i}" "${np}")
    meta=$(gcloud storage ls -L "${obj}") || m544_die "cannot stat ${obj}"
    got_len=$(printf '%s\n' "${meta}" | awk -F': *' '/Content-Length:/ {print $2; exit}' | tr -dc '0-9')
    got_md5=$(printf '%s\n' "${meta}" | awk -F': *' '/Hash \(MD5\):/ {print $2; exit}' | tr -d ' \r')
    eval "local want_md5=\${$(( i + 1 ))}"
    [ "${got_len}" = "${ps}" ] || m544_die "${obj} Content-Length ${got_len} != ${ps}"
    [ "${got_md5}" = "${want_md5}" ] || m544_die "${obj} GCS MD5 ${got_md5} != pinned ${want_md5}"
  done
  echo "[m544_stage] GCS metadata OK for ${np} parts"

  # 2. Stream each part into its own byte range of one file, all parts in parallel.
  : > "${out}"
  local pids=()
  for (( i = 0; i < np; i++ )); do
    obj=$(printf '%s.part%02d-of-%02d' "${M544_GCS_PREFIX}" "${i}" "${np}")
    ( set -o pipefail
      gcloud storage cat "${obj}" | dd of="${out}" bs=8M iflag=fullblock oflag=seek_bytes seek=$(( i * ps )) conv=notrunc status=none
    ) &
    pids+=("$!")
  done
  for pid in "${pids[@]}"; do
    rc=0; wait "${pid}" || rc=$?
    [ "${rc}" -eq 0 ] || fail=1
  done
  [ "${fail}" -eq 0 ] || m544_die "download of at least one part failed"
  [ "$(stat -c %s "${out}")" = "${total}" ] || m544_die "$(stat -c %s "${out}") bytes on disk != ${total}"
  echo "[m544_stage] downloaded ${total} B in $(( $(date +%s) - t0 )) s"

  # 3. Re-read every part's byte range from disk and check its MD5 against the pinned value.
  pids=()
  for (( i = 0; i < np; i++ )); do
    ( set -o pipefail
      dd if="${out}" bs=8M iflag=skip_bytes,count_bytes skip=$(( i * ps )) count="${ps}" status=none | md5sum | awk '{print $1}' > "${dir}/part${i}.md5hex"
    ) &
    pids+=("$!")
  done
  for pid in "${pids[@]}"; do
    rc=0; wait "${pid}" || rc=$?
    [ "${rc}" -eq 0 ] || fail=1
  done
  [ "${fail}" -eq 0 ] || m544_die "MD5 read-back failed"
  for (( i = 0; i < np; i++ )); do
    eval "local want_md5=\${$(( i + 1 ))}"
    [ "$(cat "${dir}/part${i}.md5hex")" = "$(b64_to_hex "${want_md5}")" ] || m544_die "part${i} bytes on disk MD5 $(cat "${dir}/part${i}.md5hex") != pinned $(b64_to_hex "${want_md5}")"
  done
  echo "[m544_stage] on-disk MD5 OK for ${np} parts ($(( $(date +%s) - t0 )) s)"

  # 4. Exact member list (catches a heads.pt anywhere, extra or missing members).
  tar -tf "${out}" > "${dir}/members.txt" || m544_die "tar -tf failed"
  [ "$(cat "${dir}/members.txt")" = "${members}" ] || { diff <(printf '%s\n' "${members}") "${dir}/members.txt" >&2 || true; m544_die "member list differs from the pinned list"; }

  # 5. sha256 of every member the launcher extracts (artifact + full_weights/*), one sequential pass.
  : > "${dir}/member_sha256.txt"
  M544_SHA_OUT="${dir}/member_sha256.txt" tar -xf "${out}" \
    --to-command='printf "%s  %s\n" "$(sha256sum | cut -d" " -f1)" "${TAR_FILENAME}" >> "${M544_SHA_OUT}"' \
    m544/artifact.json m544/full_weights || m544_die "member hashing failed"
  [ "$(sort -k2 "${dir}/member_sha256.txt")" = "$(printf '%s\n' "${member_shas}" | sort -k2)" ] \
    || { diff <(printf '%s\n' "${member_shas}" | sort -k2) <(sort -k2 "${dir}/member_sha256.txt") >&2 || true; m544_die "member sha256 differs from the pinned list"; }
  grep -q "^${art_sha}  m544/artifact.json\$" "${dir}/member_sha256.txt" || m544_die "artifact.json sha256 != ${art_sha}"
  grep -q "^${fw_sha}  m544/full_weights/full_weights.json\$" "${dir}/member_sha256.txt" || m544_die "full_weights.json sha256 != ${fw_sha}"

  # 6. Chain: artifact.json names full_weights.json's sha; full_weights.json names every shard's and the index's sha.
  mkdir -p "${dir}/meta"
  tar -xf "${out}" --occurrence=1 -C "${dir}/meta" m544/artifact.json m544/full_weights/full_weights.json || m544_die "meta extract failed"
  grep -Eq "\"sha256\": *\"${fw_sha}\"" "${dir}/meta/m544/artifact.json" || m544_die "artifact.json does not name full_weights sha ${fw_sha}"
  local sha name n_chain=0
  while read -r sha name; do
    case "${name}" in
      */model-*.safetensors|*/model.safetensors.index.json)
        grep -Eq "\"sha256\": *\"${sha}\"" "${dir}/meta/m544/full_weights/full_weights.json" || m544_die "full_weights.json does not name ${name} sha ${sha}"
        n_chain=$(( n_chain + 1 )) ;;
    esac
  done < "${dir}/member_sha256.txt"
  echo "[m544_stage] member list + sha256 chain OK (${n_chain} weight/index files tied to artifact ${art_sha:0:8})"

  export M544_TAR="${out}" M544_PRE="m544" M544_ART="m544/artifact.json" M544_ART_SHA="${art_sha}"
  {
    echo "M544_STAGE_OK $(date -u +%FT%TZ) elapsed_s=$(( $(date +%s) - t0 ))"
    echo "source=${M544_GCS_PREFIX}.partNN-of-$(printf '%02d' "${np}") parts=${np}x${ps}"
    echo "M544_TAR=${M544_TAR} M544_PRE=${M544_PRE} M544_ART=${M544_ART} M544_ART_SHA=${M544_ART_SHA}"
    cat "${dir}/member_sha256.txt"
  } | tee "${dir}/M544_STAGE_RECEIPT.txt"
}
# --- end m544 GCS staging ---
m544_stage_from_gcs "$@"

# --- m544 HF directory for the Stage-2 shell (lane libero_ft_harden_and_matched_arms). Active only with M544_SHELL_HF=1. ---
# Extracts m544/full_weights/* from the staged, member-hashed tar, re-hashes every extracted shard and the index against
# the staging receipt, adds the 8 config/tokenizer files of the pinned Qwen3.5-9B snapshot (sha256-pinned below; m544 has
# the same 760 model tensor names), and exports INIT_CKPT for orchard_stage2_launch.sh (which then skips its B0 copy).
if [ "${M544_SHELL_HF:-0}" = "1" ]; then
  [ -n "${M544_TAR:-}" ] && [ -s "${M544_TAR}" ] || { echo "FATAL: M544_SHELL_HF=1 but m544 was not staged (needs M544_GCS_PREFIX and ARM=N1)" >&2; exit 5; }
  M544_RCPT="$(dirname "${M544_TAR}")/member_sha256.txt"
  [ -s "${M544_RCPT}" ] || { echo "FATAL: staging receipt ${M544_RCPT} missing" >&2; exit 5; }
  M544_HF="${W}/m544_hf"
  [ ! -e "${M544_HF}" ] || { echo "FATAL: ${M544_HF} already exists" >&2; exit 5; }
  mkdir -p "${M544_HF}"
  tar -xf "${M544_TAR}" --occurrence=1 -C "${M544_HF}" --strip-components=2 \
    m544/full_weights/model-00001-of-00005.safetensors m544/full_weights/model-00002-of-00005.safetensors \
    m544/full_weights/model-00003-of-00005.safetensors m544/full_weights/model-00004-of-00005.safetensors \
    m544/full_weights/model-00005-of-00005.safetensors m544/full_weights/model.safetensors.index.json \
    || { echo "FATAL: m544 full_weights extract failed" >&2; exit 5; }
  n_w=$(grep -cE '  m544/full_weights/model(-0000[1-5]-of-00005\.safetensors|\.safetensors\.index\.json)$' "${M544_RCPT}")
  [ "${n_w}" = 6 ] || { echo "FATAL: staging receipt lists ${n_w} of 6 weight/index files" >&2; exit 5; }
  ( cd "${M544_HF}" && grep -E '  m544/full_weights/model(-0000[1-5]-of-00005\.safetensors|\.safetensors\.index\.json)$' "${M544_RCPT}" \
      | sed 's#  m544/full_weights/#  #' | sha256sum -c --strict - ) || { echo "FATAL: extracted m544 files do not match the staging receipt" >&2; exit 5; }
  M544_BASE_SNAP="/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a"
  for f in config.json preprocessor_config.json chat_template.jinja tokenizer.json tokenizer_config.json vocab.json merges.txt video_preprocessor_config.json; do
    cp -L "${M544_BASE_SNAP}/${f}" "${M544_HF}/${f}" || { echo "FATAL: cannot copy base ${f}" >&2; exit 5; }
  done
  ( cd "${M544_HF}" && sha256sum -c --strict - <<'PINS'
d0883072e01861ed0b2d47be3c16c36a8e81c224c7ffaa310c6558fb3f932b05  config.json
27225450ac9c6529872ee1924fcb0962ff5634834f817040f444118116f4e516  preprocessor_config.json
a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715  chat_template.jinja
5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42  tokenizer.json
316230d6a809701f4db5ea8f8fc862bc3a6f3229c937c174e674ff3ca0a64ac8  tokenizer_config.json
ce99b4cb2983d118806ce0a8b777a35b093e2000a503ebde25853284c9dfa003  vocab.json
a9d356d7bdf1ef4949e3e748e95b8e10ad9d4e2e838eddc38a0a7b6b94d1db8d  merges.txt
7768af27c1fafa9cc9011c1dc20067e03f8915e03b63504550e11d5066986d13  video_preprocessor_config.json
PINS
  ) || { echo "FATAL: base config/tokenizer files do not match their pins" >&2; exit 5; }
  export INIT_CKPT="${M544_HF}"
  echo "[orch_submit] M544_SHELL_HF_OK INIT_CKPT=${INIT_CKPT}: 5 shards + index sha256 = staging receipt (chain to artifact ${M544_ART_SHA:0:8}); 8 base files = pins"
fi
# --- end m544 HF directory ---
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
