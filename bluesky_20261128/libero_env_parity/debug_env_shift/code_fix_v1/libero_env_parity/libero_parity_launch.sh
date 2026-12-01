#!/usr/bin/env bash
# libero_parity_launch.sh (code_v3) -- re-run one banked Test L LIBERO evaluation (B0 job 176727 / B1 job 176717) in the
# rebuilt Orchard simulator environment (2026-11-30 restore), with the evaluation code that produced the banked numbers.
#
# Runs on the compute node under orchard_submit_parity.sh (exec'd from /tmp/orch_<job>/code/libero_env_parity/).
# Reads /project only (rebuilt runtime V); writes only job-local /tmp and the NEW GCS prefix GCS_OUT_PREFIX.
#
# What is held fixed (same as the banked run):
#   - policy checkpoint: the banked GCS export (pytorch_model.pt + config.yaml + dataset_statistics.json + norms); the
#     weights' GCS CRC32C and the six companion files' GCS MD5s are pinned below and checked before evaluation
#   - evaluation code: the sealed kit's vl_server.py / vl_eval.py / vl_heads_hook.py / eval_ckpt.sh (hashes checked
#     below) and starVLA 985c2238 with the kit's overlay.diff plus kit/overlay_extra.py (the vll_* mixtures the
#     checkpoints' config.yaml names), applied exactly as kit/setup_stack.sh does
#   - policy env: a job-local venv rebuilt from the kit's recorded e_sv freeze (2026-11-11) plus setuptools 80.9.0 (the
#     rebuilt e_sv's version; triton 3.2.0 does not import without it), because the rebuilt e_sv lacks starVLA's serving
#     dependencies (websockets, msgpack, flash_attn, fla, ...)
#   - episodes and seeds: same cells, same VW=15 worker split (so each worker sees the same episode order), client
#     seed 7 (vl_eval.py default), server seed 0, init states by index, SEND_STATE=1, attn sdpa, bf16
# What is the variable under test (the rebuilt runtime): e_lb (scikit-image 0.21.0, future 1.0.0, ...), OSMesa from
# mesalib 25.0 (osmesa/env_m250), the reconstructed wand stub in kit/shims.
#
# Failure behaviour (launcher level; the sealed kit files are unchanged):
#   - the e_svo build first probes PyPI, download.pytorch.org and the GitHub wheel URLs (10 s each) and stops with
#     PARITY_FATAL if any is unreachable; uv reads time out after UV_HTTP_TIMEOUT s; the bulk install is capped at 45 min;
#     the line-by-line fallback stops after 3 consecutive failures
#   - every evaluation cell runs under `timeout` (default +Cam 100 min, Spatial 150 min, and never past the job's end
#     minus 15 min); the cell fails if the policy server does not answer on its port within PARITY_START_WINDOW_MIN (22)
#     or if no new episode finishes for PARITY_STALL_MIN (20) minutes once it answers
#   - SIGTERM/SIGINT (Slurm time limit, scancel) stops the cell and uploads partial results and logs
#
# Env (required): ARM (b0|b1), CKPT_GCS (banked export dir), EXPECT_CRC32C (banked pytorch_model.pt CRC32C),
#                 GCS_OUT_PREFIX (must be under gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/)
# Env (optional): PARITY_CELLS (default plus_camera:libero_spatial,libero_spatial:50), VW (15),
#                 PARITY_SETUP_ONLY=1 (connectivity probe, env build, policy-stack imports incl. triton and fla, mixture
#                   registration, simulator imports and one rendered frame per LIBERO tree, companion-file checks; no
#                   checkpoint download, no rollouts; prints PARITY_SETUP_OK; runs without a GPU),
#                 PARITY_DRY=1 (setup, preflight and checkpoint download; no rollouts),
#                 PARITY_TIMEOUT_PLUS_MIN (100), PARITY_TIMEOUT_SPATIAL_MIN (150), PARITY_START_WINDOW_MIN (22),
#                 PARITY_STALL_MIN (20), PARITY_JOB_LIMIT_S (21600; used when SLURM_JOB_END_TIME is unset)
set -uo pipefail
T_START=$(date +%s)
ts() { date -u +%FT%TZ; }
log() { echo "[$(ts)] [parity] $*"; }

JOBID="${SLURM_JOB_ID:-local$$}"
W="/tmp/orch_${JOBID}"
J="${W}/parity"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VR=/project/community/jjyeung/45e92888780e      # rebuilt runtime (read-only)
mkdir -p "${J}"/{V,src,envs,run,out,logs,home,cache/{xdg,mpl,triton,hf,uv,torch,mesa}}
OUT="${J}/out/eval"
CELL_PID=""; PROG_PID=""; CUR_O=""

final_flush() {  # same mirror as orchard_submit_gcs.sh: this shell's stdout/stderr -> GCS live log
  [ -n "${ORCH_MIRROR_PID:-}" ] && kill "${ORCH_MIRROR_PID}" 2>/dev/null || true
  local i src dst
  for i in 1 2; do
    src="/proc/${ORCH_MAIN_PID:-$$}/fd/${i}"; dst="${W}/_mirror_final.${i}"
    if [ -r "${src}" ] && cat "${src}" >"${dst}" 2>/dev/null && [ -s "${dst}" ] && [ -n "${GCS_LIVE_LOG_URI:-}" ]; then
      if [ "${i}" = 1 ]; then timeout 120 gcloud storage cp "${dst}" "${GCS_LIVE_LOG_URI%/}/job_${JOBID}.out" >/dev/null 2>&1 || true
      else timeout 120 gcloud storage cp "${dst}" "${GCS_LIVE_LOG_URI%/}/job_${JOBID}.err" >/dev/null 2>&1 || true; fi
    fi
  done
}
upload_logs() {
  [ -n "${GCS_OUT_PREFIX:-}" ] || return 0
  timeout 300 gcloud storage cp -r "${J}/logs" "${GCS_OUT_PREFIX}/" >/dev/null 2>&1 || log "WARN: log upload failed"
}
write_final_counts() {
  python3 - "${OUT}" > "${J}/logs/final_counts.txt" 2>&1 <<'PY'
import glob, json, os, sys
for d in sorted({os.path.dirname(f) for f in glob.glob(sys.argv[1] + "/**/w*.jsonl", recursive=True)}):
    rows = []
    for f in glob.glob(d + "/w*.jsonl"):
        for l in open(f):
            try:
                rows.append(json.loads(l))
            except ValueError:
                pass
    print(os.path.relpath(d, sys.argv[1]), f"{sum(bool(r['success']) for r in rows)}/{len(rows)}")
PY
  cat "${J}/logs/final_counts.txt"
}
kill_cell() {  # TERM the cell's process group (timeout + eval_ckpt + server + clients), KILL after 60 s
  [ -n "${CELL_PID}" ] || return 0
  kill -TERM -- "-${CELL_PID}" 2>/dev/null || kill -TERM "${CELL_PID}" 2>/dev/null || true
  local i; for i in $(seq 1 12); do kill -0 "${CELL_PID}" 2>/dev/null || break; sleep 5; done
  kill -KILL -- "-${CELL_PID}" 2>/dev/null || true
}
fatal() { log "FATAL: $*"; echo "PARITY_FATAL $*"; upload_logs; final_flush; exit 1; }
trap 'rc=$?; [ $rc -ne 0 ] && { upload_logs; final_flush; }' EXIT
on_term() {  # Slurm time limit or scancel: stop the cell, upload what exists, flush the live log
  trap - TERM INT
  log "PARITY_TERM: SIGTERM/SIGINT received; stopping the current cell and uploading partial results and logs"
  [ -n "${PROG_PID}" ] && kill "${PROG_PID}" 2>/dev/null
  if [ -n "${CELL_PID}" ]; then
    kill -TERM -- "-${CELL_PID}" 2>/dev/null || true; sleep 2; kill -KILL -- "-${CELL_PID}" 2>/dev/null || true
  fi
  if [ -n "${CUR_O}" ] && [ -d "${CUR_O}" ] && [ -n "${GCS_OUT_PREFIX:-}" ]; then
    timeout 120 gcloud storage cp -r "${CUR_O}" "${GCS_OUT_PREFIX}/eval/" >/dev/null 2>&1 || log "WARN: partial upload of ${CUR_O} failed"
  fi
  write_final_counts
  echo "PARITY_TERM"
  upload_logs; final_flush; trap - EXIT; exit 143
}
trap on_term TERM INT

: "${ARM:?ARM required (b0|b1)}" "${CKPT_GCS:?CKPT_GCS required}" "${EXPECT_CRC32C:?EXPECT_CRC32C required}" "${GCS_OUT_PREFIX:?GCS_OUT_PREFIX required}"
PARITY_CELLS="${PARITY_CELLS:-plus_camera:libero_spatial,libero_spatial:50}"
VW="${VW:-15}"
SETUP_ONLY="${PARITY_SETUP_ONLY:-0}"
TO_PLUS_MIN="${PARITY_TIMEOUT_PLUS_MIN:-100}"; TO_SPATIAL_MIN="${PARITY_TIMEOUT_SPATIAL_MIN:-150}"
START_WINDOW_MIN="${PARITY_START_WINDOW_MIN:-22}"; STALL_MIN="${PARITY_STALL_MIN:-20}"
# Knobs the kit scripts read from the environment; sbatch --export=ALL could carry them from the login shell.
unset MUJOCO_GL PYOPENGL_PLATFORM LIMIT_TASKS BASE_VLM SEND_STATE VIDEOS VIDEO_EVERY VG VP PYTHONPATH PYTHONHOME DATA FULL SV STARVLA_DIR LIBERO_CONFIG_PATH LIBERO_HOME
CKPT_GCS="${CKPT_GCS%/}"; GCS_OUT_PREFIX="${GCS_OUT_PREFIX%/}"
case "${GCS_OUT_PREFIX}/" in
  gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/?*/) ;;
  *) fatal "GCS_OUT_PREFIX=${GCS_OUT_PREFIX} is outside gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/";;
esac
# Per arm: banked export, pytorch_model.pt CRC32C, the mixture config.yaml names, and the GCS MD5 of each companion file
# (gcloud storage ls -L on 2026-11-30; equal to the builder's copies in logs/libero_env_parity/gcs_meta/).
declare -A CMP_MD5
case "${ARM}" in
  b0) WANT_CKPT=gs://cmu-gpucloud-jjyeung/vla_libero/B0_spd5_s0_s17_k10_j176727; WANT_CRC='+m7Ocg=='
      CMP_MD5=([config.yaml]='alxGSRVrmnjhzbGzvVNexQ==' [dataset_statistics.json]='/ry83nZHIgmKfWbWoE/9ng==' [action_norm.json]='2YOmDwLnJ3jt4CrhGei4VQ=='
               [proprio_norm.json]='Y4INEHr/dPGBN7c0YGc9sw==' [prompt_template.json]='M4hXclGk3VMDmZL0q+NruA==' [summary.jsonl]='PhNeOb3RJuW8fA/OFsiqog==') ;;
  b1) WANT_CKPT=gs://cmu-gpucloud-jjyeung/vla_libero/B1_spd5_s0_s17_k10_j176717; WANT_CRC='x/8aeA=='
      CMP_MD5=([config.yaml]='S5t4A8lDySkrz5lXWlBIkg==' [dataset_statistics.json]='/ry83nZHIgmKfWbWoE/9ng==' [action_norm.json]='2YOmDwLnJ3jt4CrhGei4VQ=='
               [proprio_norm.json]='Y4INEHr/dPGBN7c0YGc9sw==' [prompt_template.json]='M4hXclGk3VMDmZL0q+NruA==' [summary.jsonl]='n5DBwUBfSXQZvD4QyXIY2g==') ;;
  *) fatal "ARM=${ARM} is not b0 or b1";;
esac
export PARITY_EXPECT_MIX=vll_libero_spatial_d5_s0
[ "${CKPT_GCS}" = "${WANT_CKPT}" ] || fatal "CKPT_GCS=${CKPT_GCS} is not arm ${ARM}'s banked export ${WANT_CKPT}"
[ "${EXPECT_CRC32C}" = "${WANT_CRC}" ] || fatal "EXPECT_CRC32C=${EXPECT_CRC32C} is not arm ${ARM}'s pinned ${WANT_CRC}"

# A GPU counts only when Slurm allocated one (a CPU-only job on a GPU node must not touch the node's cards).
HAVE_GPU=0
if nvidia-smi -L >/dev/null 2>&1; then
  if [ -z "${SLURM_JOB_ID:-}" ] || [ -n "${SLURM_JOB_GPUS:-}${SLURM_STEP_GPUS:-}" ] || [ "${SLURM_GPUS_ON_NODE:-0}" -gt 0 ] 2>/dev/null \
     || [[ "${CUDA_VISIBLE_DEVICES:-}" =~ ^([0-9]|GPU-|MIG-) ]]; then HAVE_GPU=1; fi
fi
if [ "${HAVE_GPU}" = 1 ]; then PF_CVD=0; else PF_CVD=""; fi
log "start job=${JOBID} host=$(hostname) arm=${ARM} cells=${PARITY_CELLS} VW=${VW} ckpt=${CKPT_GCS} out=${GCS_OUT_PREFIX} setup_only=${SETUP_ONLY} dry=${PARITY_DRY:-0} gpu=${HAVE_GPU} code=v3_dbg1 osmesa=${PARITY_OSMESA_SPEC:-mesalib=24.0.7}"
nvidia-smi -L 2>&1 | sed 's/^/[gpu] /'; echo "[cpu] nproc=$(nproc)"; free -g | sed 's/^/[mem] /'; df -h /tmp | sed 's/^/[disk] /'
[ "${HAVE_GPU}" = 1 ] || [ "${SETUP_ONLY}" = 1 ] || fatal "no GPU visible (nvidia-smi -L failed); only PARITY_SETUP_ONLY=1 runs without one"

# --- 0. never overwrite: the output prefix must be empty ---------------------------------------------------------------
if timeout 120 gcloud storage ls "${GCS_OUT_PREFIX}/" 2>/dev/null | grep -q .; then
  GCS_OUT_PREFIX_SAVE="${GCS_OUT_PREFIX}"; GCS_OUT_PREFIX=""   # do not upload logs into a non-empty prefix
  fatal "${GCS_OUT_PREFIX_SAVE}/ is not empty; refusing to write (pick a new prefix)"
fi

# --- 1. hermetic caches and HOME (zero writes on /home or /project) -----------------------------------------------------
export HOME="${J}/home" XDG_CACHE_HOME="${J}/cache/xdg" MPLCONFIGDIR="${J}/cache/mpl" TRITON_CACHE_DIR="${J}/cache/triton"
export UV_CACHE_DIR="${J}/cache/uv" PIP_CACHE_DIR="${J}/cache/uv" TORCH_HOME="${J}/cache/torch" MESA_SHADER_CACHE_DIR="${J}/cache/mesa"
export UV_PYTHON_DOWNLOADS=never PYTHONDONTWRITEBYTECODE=1 UV_NO_PROGRESS=1 UV_HTTP_TIMEOUT=60

# --- 2. code: kit (sealed eval files checked) + starVLA 985c2238 + overlay + overlay_extra -------------------------------
sha_is() { [ "$(sha256sum "$1" | awk '{print $1}')" = "$2" ] || fatal "sha256 mismatch: $1 (want $2, got $(sha256sum "$1" | awk '{print $1}'))"; }
cp -a "${HERE}/kit" "${J}/kit"
K="${J}/kit"
sha_is "${K}/vl_eval.py"           79f8c50e62bbb41a6b39a173022de0d3552aacc9ff1f3b1c8e9aa2657c596009
sha_is "${K}/vl_server.py"         5d91e4f57136edd6dabca51bcf9d3b7bfafe5e856f2b8338733e789e773744fb
sha_is "${K}/vl_heads_hook.py"     c1b07f655de945514fcb47f27946980083b42841022d1d220dfa646fc9629e92
sha_is "${K}/eval_ckpt.sh"         b78a6b0b025f0f3713e74f2c5e5b02d9c3904cfef700350c84152503e314da63
sha_is "${K}/vl_env.sh"            34f590e2574c1c261e3c83c5d3c4af3329327b29703e89be9ae5e8b35c7442cf
sha_is "${K}/plus_camera_ids.json" 9be97c3a012f04e24cf0f67f664d957ba16eadddf1c2d7c635c8e5ae0705f658
sha_is "${K}/overlay_extra.py"     39142e04eac4b4649c1b8d5a66bf645325f824e51ceaa5ed227146e2c4868988
sha_is "${VR}/kit/plus_camera_ids.json" 9be97c3a012f04e24cf0f67f664d957ba16eadddf1c2d7c635c8e5ae0705f658
# The rebuilt runtime's shims (reconstructed wand stub) are part of the environment under test.
rm_free_replace() { mv "${K}/shims" "${K}/shims.kit_20261111"; cp -a "${VR}/kit/shims" "${K}/shims"; }
rm_free_replace
log "kit shims replaced by the rebuilt runtime's ${VR}/kit/shims (original kept as kit/shims.kit_20261111)"
sha_is "${HERE}/starVLA-985c2238627481f25476fbee478083812dd82a21.tar.gz" 23c03362cb5301ef25c1c481e6227c11affee3784fb25148a01415a009659110
tar -xzf "${HERE}/starVLA-985c2238627481f25476fbee478083812dd82a21.tar.gz" -C "${J}/src" || fatal "starVLA extract failed"
cp -a "${J}/src/starVLA-985c2238627481f25476fbee478083812dd82a21" "${J}/src/starVLA-pilot"
patch -p0 -d "${J}/src/starVLA-pilot" < "${HERE}/overlay.diff" > "${J}/logs/overlay_patch.log" 2>&1 || fatal "overlay.diff did not apply"
DC="${J}/src/starVLA-pilot/examples/simBenchmarks/LIBERO/train_files/data_registry/data_config.py"
grep -q "VLA pilot overlay" "${DC}" || fatal "overlay marker missing"
# kit/setup_stack.sh p_overlay2: the kit mixtures (vll_*) appended once to the pilot tree's LIBERO data registry.
grep -q "_VLL_SUITES" "${DC}" || cat "${K}/overlay_extra.py" >> "${DC}"
[ "$(grep -c "_VLL_SUITES" "${DC}")" -ge 1 ] || fatal "overlay_extra.py not appended to ${DC}"
sha256sum "${DC}" > "${J}/logs/data_config.sha256"
log "data_config.py: overlay.diff applied and kit/overlay_extra.py appended ($(grep -c "_VLL_SUITES" "${DC}") _VLL_SUITES lines)"
# eval_ckpt.sh sources the kit env from a fixed path that no longer exists; the only change is that source line.
sed 's#^set -uo pipefail; \. /project/community/jjyeung/vla_libero/kit/vl_env\.sh$#set -uo pipefail; . ${K}/vl_env.sh#' "${K}/eval_ckpt.sh" > "${K}/eval_ckpt_parity.sh"
[ "$(diff "${K}/eval_ckpt.sh" "${K}/eval_ckpt_parity.sh" | grep -c '^[<>]')" = 2 ] || fatal "eval_ckpt_parity.sh differs from eval_ckpt.sh in more than the source line"
diff "${K}/eval_ckpt.sh" "${K}/eval_ckpt_parity.sh" > "${J}/logs/eval_ckpt_parity.diff"

# --- 3. virtual runtime root V for kit/vl_env.sh (symlinks into the rebuilt runtime + job-local pieces) ----------------
V="${J}/V"
mkdir -p "${V}/envs" "${V}/src"
ln -sfn "${J}/envs/e_svo"           "${V}/envs/e_sv"
ln -sfn "${VR}/envs/e_lb"           "${V}/envs/e_lb"
ln -sfn "${J}/src/starVLA-pilot"    "${V}/src/starVLA-pilot"
ln -sfn "${VR}/src/LIBERO-master"   "${V}/src/LIBERO-master"
ln -sfn "${VR}/src/LIBERO-plus-main" "${V}/src/LIBERO-plus-main"
for d in cfg osmesa st bin data; do ln -sfn "${VR}/${d}" "${V}/${d}"; done
ln -sfn "${J}/cache" "${V}/cache"; ln -sfn "${K}" "${V}/kit"
export V K
# debug_env_shift fix (2026-12-01): the banked evaluations rendered with the original kit's OSMesa, built by
# kit/cl_check.sh as `micromamba create -p $V/osmesa -c conda-forge mesalib=24.0.7`; the rebuilt runtime's
# osmesa/ holds mesalib 25.0.5. Build the original recipe job-locally under /tmp and point V/osmesa at it
# (V/osmesa/lib is what kit/vl_env.sh puts on LD_LIBRARY_PATH). PARITY_OSMESA_SPEC=rebuilt keeps the 25.0.5 runtime.
OSM_SPEC="${PARITY_OSMESA_SPEC:-mesalib=24.0.7}"
if [ "${OSM_SPEC}" != rebuilt ]; then
  mkdir -p "${J}/mm" "${J}/mamba/pkgs"
  ( set -o pipefail; curl -sSfL --max-time 180 https://micro.mamba.pm/api/micromamba/linux-64/latest | tar -xj -C "${J}/mm" --strip-components=1 bin/micromamba ) \
    || fatal "micromamba download failed"
  MAMBA_ROOT_PREFIX="${J}/mamba" CONDA_PKGS_DIRS="${J}/mamba/pkgs" timeout 1200 "${J}/mm/micromamba" create -y -r "${J}/mamba" -p "${J}/osmesa_job" \
    -c conda-forge ${OSM_SPEC} > "${J}/logs/osmesa_job_create.log" 2>&1 || fatal "micromamba create ${OSM_SPEC} failed"
  MAMBA_ROOT_PREFIX="${J}/mamba" "${J}/mm/micromamba" list -r "${J}/mamba" -p "${J}/osmesa_job" > "${J}/logs/osmesa_job_list.txt" 2>&1
  [ -f "${J}/osmesa_job/lib/libOSMesa.so.8" ] || fatal "${OSM_SPEC} has no lib/libOSMesa.so.8"
  ln -sfn "${J}/osmesa_job" "${V}/osmesa"
  log "OSMesa: job-local ${OSM_SPEC} ($(grep -E '^ *(mesalib|libllvm[0-9]+) ' "${J}/logs/osmesa_job_list.txt" | tr -s ' ' | cut -d' ' -f2,3 | tr '\n' ' '))"
fi
log "V=${V} st/gl=$(cat "${V}/st/gl") libOSMesa=$(readlink -f "${V}/osmesa/lib/libOSMesa.so.8")"

# --- 4. policy env e_svo from the kit's recorded e_sv freeze ------------------------------------------------------------
# 4a. connectivity probe: every host the install needs must answer within 10 s (any HTTP status counts as reachable).
net_probe() {
  local urls=(https://pypi.org/simple/setuptools/ https://files.pythonhosted.org/packages/ https://download.pytorch.org/whl/cu124/torch/)
  local u code bad=""
  while IFS= read -r u; do urls+=("${u}"); done < <(grep -o 'https://github\.com/[^#]*' "${HERE}/e_sv_orig_20261111.freeze.txt")
  : > "${J}/logs/net_probe.txt"
  for u in "${urls[@]}"; do
    if command -v curl >/dev/null 2>&1; then
      code=$(curl -sS -o /dev/null -I -L --max-time 10 -w '%{http_code}' "${u}" 2>>"${J}/logs/net_probe.txt")
    else
      code=$(timeout 15 python3 -c 'import sys, urllib.request, urllib.error
try:
    print(urllib.request.urlopen(urllib.request.Request(sys.argv[1], method="HEAD"), timeout=10).status)
except urllib.error.HTTPError as e:
    print(e.code)
except Exception as e:
    print("000"); print(repr(e), file=sys.stderr)' "${u}" 2>>"${J}/logs/net_probe.txt")
    fi
    echo "${code:-000} ${u}" >> "${J}/logs/net_probe.txt"
    case "${code}" in [234][0-9][0-9]) ;; *) bad+=" ${u%%\?*}(http=${code:-none})";; esac
  done
  cat "${J}/logs/net_probe.txt"
  [ -z "${bad}" ] || fatal "no internet from compute node $(hostname): not reachable within 10 s:${bad}. The job-local policy env needs PyPI, download.pytorch.org and GitHub release assets."
  log "net probe OK (${#urls[@]} URLs answered within 10 s)"
}
net_probe
PYBASE="$(readlink -f "${VR}/envs/e_sv/bin/python")"
"${PYBASE}" -V 2>&1 | grep -qx 'Python 3.10.22' || fatal "base interpreter ${PYBASE} is not CPython 3.10.22"
"${VR}/bin/uv" venv -q -p "${PYBASE}" "${J}/envs/e_svo" > "${J}/logs/e_svo_venv.log" 2>&1 || fatal "uv venv failed"
# deepspeed is a training-only dependency (no import on the serving path) and its sdist needs torch at build time: skipped.
# setuptools: uv venvs are not seeded and the 11-11 freeze omits it, but triton 3.2.0 (and so fla) imports it; pinned at
# the rebuilt e_sv's version.
grep -v -E '^(deepspeed|setuptools)==' "${HERE}/e_sv_orig_20261111.freeze.txt" > "${J}/logs/e_svo_requirements.txt"
echo "setuptools==80.9.0" >> "${J}/logs/e_svo_requirements.txt"
UVI=("${VR}/bin/uv" pip install -p "${J}/envs/e_svo/bin/python" --no-deps --index-strategy unsafe-best-match
     --extra-index-url https://download.pytorch.org/whl/cu124)
t0=$(date +%s)
if ! timeout -k 30 45m "${UVI[@]}" -r "${J}/logs/e_svo_requirements.txt" > "${J}/logs/e_svo_install.log" 2>&1; then
  log "WARN: bulk install failed or exceeded 45 min (tail below); installing line by line (stops after 3 consecutive failures)"
  tail -20 "${J}/logs/e_svo_install.log"
  : > "${J}/logs/e_svo_install_failures.txt"
  consec=0
  while IFS= read -r req; do
    [ -z "${req}" ] && continue
    if timeout -k 30 10m "${UVI[@]}" "${req}" >> "${J}/logs/e_svo_install_lines.log" 2>&1; then
      consec=0
    else
      echo "${req}" >> "${J}/logs/e_svo_install_failures.txt"; consec=$((consec + 1))
      if [ "${consec}" -ge 3 ]; then
        tail -20 "${J}/logs/e_svo_install_lines.log"; cat "${J}/logs/e_svo_install_failures.txt"
        fatal "e_svo line-by-line install: 3 consecutive failures (last: ${req})"
      fi
    fi
  done < "${J}/logs/e_svo_requirements.txt"
  log "line-by-line failures: $(wc -l < "${J}/logs/e_svo_install_failures.txt")"; cat "${J}/logs/e_svo_install_failures.txt"
fi
log "e_svo install took $(( $(date +%s) - t0 )) s"
"${VR}/bin/uv" pip freeze -p "${J}/envs/e_svo/bin/python" > "${J}/logs/e_svo.freeze.txt" 2>/dev/null
python3 - "${HERE}/e_sv_orig_20261111.freeze.txt" "${J}/logs/e_svo.freeze.txt" > "${J}/logs/e_svo_vs_orig.txt" <<'PY'
import sys
def load(p):
    d = {}
    for l in open(p):
        l = l.strip()
        if not l or l.startswith("#"): continue
        n = l.split(" @ ")[0].split("==")[0].lower().replace("_", "-")
        d[n] = l
    return d
o, n = load(sys.argv[1]), load(sys.argv[2])
diff = [(k, o.get(k), n.get(k)) for k in sorted(set(o) | set(n)) if o.get(k) != n.get(k)]
print(f"orig={len(o)} rebuilt_job={len(n)} differing={len(diff)}")
for k, a, b in diff: print(f"  {k}: orig={a} job={b}")
PY
cat "${J}/logs/e_svo_vs_orig.txt"

# --- 5. preflight (fail closed) -----------------------------------------------------------------------------------------
. "${K}/vl_env.sh"
export XDG_CACHE_HOME="${J}/cache/xdg" TRITON_CACHE_DIR="${J}/cache/triton" HF_HOME="${J}/cache/hf" MPLCONFIGDIR="${J}/cache/mpl"
export PARITY_HAVE_GPU="${HAVE_GPU}"
( train_env; export CUDA_VISIBLE_DEVICES="${PF_CVD}" VLL_NO_FIT=1; timeout 900 python -B - <<'PY' ) > "${J}/logs/preflight_policy.txt" 2>&1 || { cat "${J}/logs/preflight_policy.txt"; fatal "policy env preflight failed"; }
import importlib, os, sys
mods = ["setuptools", "torch", "triton", "transformers", "flash_attn", "fla", "causal_conv1d", "websockets", "msgpack",
        "qwen_vl_utils", "omegaconf", "starVLA.model.framework.base_framework", "deployment.model_server.policy_wrapper",
        "deployment.model_server.tools.websocket_policy_server", "deployment.model_server.policy_norm_processor", "vl_heads_hook"]
for m in mods:
    x = importlib.import_module(m)
    print(m, getattr(x, "__version__", ""), getattr(x, "__file__", ""))
# The checkpoints' config.yaml names this mixture; vl_server.py resolves it at start (policy_norm_processor._resolve_robot_type).
from starVLA.dataloader.gr00t_lerobot.registry import DATASET_NAMED_MIXTURES, ROBOT_TYPE_CONFIG_MAP
from deployment.model_server.policy_norm_processor import _resolve_robot_type
mix = os.environ["PARITY_EXPECT_MIX"]
assert mix in DATASET_NAMED_MIXTURES, f"data_mix {mix} is not registered in DATASET_NAMED_MIXTURES"
rt = _resolve_robot_type({"datasets": {"vla_data": {"data_mix": mix}}})
assert rt in ROBOT_TYPE_CONFIG_MAP, f"robot_type {rt} not in ROBOT_TYPE_CONFIG_MAP"
print("MIX_REGISTERED", mix, DATASET_NAMED_MIXTURES[mix], "robot_type", rt)
import torch
print("cuda", torch.cuda.is_available(), torch.version.cuda, torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)
if os.environ.get("PARITY_HAVE_GPU") == "1":
    assert torch.cuda.is_available()
PY
cat "${J}/logs/preflight_policy.txt"
# kit/shims/sitecustomize.py redirects robosuite's /tmp/robosuite.log to ${VLA_LOG_DIR} (eval_ckpt.sh exports it per unit;
# its fallback is a Trinity path that does not exist here), so the sim preflight and render checks need it too.
export VLA_LOG_DIR="${J}/logs/preflight_vla_log"; mkdir -p "${VLA_LOG_DIR}"
if [ "${HAVE_GPU}" = 1 ]; then  # Triton JIT compiles a kernel (C compiler + CUDA driver), as fla does at the first request
  cat > "${J}/logs/triton_smoke.py" <<'PY'
import torch, triton, triton.language as tl
@triton.jit
def _add(x, y, o, n, BLOCK: tl.constexpr):
    i = tl.program_id(0) * BLOCK + tl.arange(0, BLOCK)
    m = i < n
    tl.store(o + i, tl.load(x + i, mask=m) + tl.load(y + i, mask=m), mask=m)
x = torch.arange(1000, device="cuda", dtype=torch.float32); y = torch.ones_like(x); o = torch.empty_like(x)
_add[(triton.cdiv(1000, 256),)](x, y, o, 1000, BLOCK=256)
assert torch.equal(o, x + y)
print("TRITON_JIT_OK", triton.__version__)
PY
  ( train_env; export CUDA_VISIBLE_DEVICES=0; timeout 600 python -B "${J}/logs/triton_smoke.py" ) > "${J}/logs/preflight_triton.txt" 2>&1 || { cat "${J}/logs/preflight_triton.txt"; fatal "triton JIT smoke test failed"; }
  cat "${J}/logs/preflight_triton.txt"
else
  log "no GPU: Triton JIT smoke test skipped; C compiler: $(command -v gcc || command -v cc || echo none)"
fi
for t in plus libero; do
  ( sim_env "${t}"; timeout 600 python -B - <<'PY' ) > "${J}/logs/preflight_sim_${t}.txt" 2>&1 || { cat "${J}/logs/preflight_sim_${t}.txt"; fatal "sim env preflight (${t}) failed"; }
import os, sys
import numpy, mujoco, robosuite, wand
from libero.libero import benchmark, get_libero_path
from examples.simBenchmarks.LIBERO.eval_files.model2libero_interface import ModelClient
print("python", sys.version.split()[0], "numpy", numpy.__version__, "mujoco", mujoco.__version__, "robosuite", robosuite.__version__)
print("wand", wand.__file__, "libero", benchmark.__file__, "bddl", get_libero_path("bddl_files"))
print("MUJOCO_GL", os.environ.get("MUJOCO_GL"), "LD_LIBRARY_PATH", os.environ.get("LD_LIBRARY_PATH"))
PY
  cat "${J}/logs/preflight_sim_${t}.txt"
done
# One rendered 256x256 frame per LIBERO tree (OSMesa, CPU): libero_spatial task 0, and the first pinned +Cam task.
sha256sum "${VR}/kit/render_check.py" > "${J}/logs/render_check.sha256"
PLUS_TID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["ids"]["libero_spatial"][0])' "${K}/plus_camera_ids.json")"
for t in libero plus; do
  tid=0; [ "${t}" = plus ] && tid="${PLUS_TID}"
  ( sim_env "${t}"; cd "${J}/run" && timeout 600 python -B "${VR}/kit/render_check.py" "${t}" "${tid}" ) > "${J}/logs/render_${t}.txt" 2>&1 || { tail -30 "${J}/logs/render_${t}.txt"; fatal "render check (${t}, task ${tid}) failed"; }
  grep -E '^OK render' "${J}/logs/render_${t}.txt" || { tail -30 "${J}/logs/render_${t}.txt"; fatal "render check (${t}) printed no OK line"; }
done
"${VR}/envs/e_lb/bin/python" -m pip freeze > "${J}/logs/e_lb.freeze.txt" 2>/dev/null || cp "${VR}/envs/e_lb.freeze.txt" "${J}/logs/e_lb.freeze.txt"
ls -la "${VR}/osmesa/lib" > "${J}/logs/osmesa_lib_links.txt" 2>&1

# --- 6. banked checkpoint: weights CRC32C (GCS), companion MD5s (pinned), mixture of the real config.yaml ---------------
BASE_VLM="$(ls -d /project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a)"
[ -f "${BASE_VLM}/config.json" ] || fatal "base VLM snapshot missing"
RD="${J}/run/$(basename "${CKPT_GCS}")"; mkdir -p "${RD}/checkpoints"
got_crc="$(timeout 120 gcloud storage ls -L "${CKPT_GCS}/pytorch_model.pt" 2>/dev/null | awk -F': *' '/Hash \(CRC32C\)/{print $2}' | tr -d ' ')"
[ "${got_crc}" = "${EXPECT_CRC32C}" ] || fatal "GCS CRC32C of ${CKPT_GCS}/pytorch_model.pt is '${got_crc}', expected ${EXPECT_CRC32C}"
md5b64() { python3 -c 'import base64,hashlib,sys; print(base64.b64encode(hashlib.md5(open(sys.argv[1],"rb").read()).digest()).decode())' "$1"; }
: > "${J}/logs/companion_md5.txt"
for f in config.yaml dataset_statistics.json action_norm.json proprio_norm.json prompt_template.json summary.jsonl; do
  timeout 300 gcloud storage cp "${CKPT_GCS}/${f}" "${RD}/${f}" >/dev/null 2>&1 || fatal "download ${f} failed"
  got="$(md5b64 "${RD}/${f}")"
  echo "${f} md5=${got} pinned=${CMP_MD5[${f}]}" >> "${J}/logs/companion_md5.txt"
  [ "${got}" = "${CMP_MD5[${f}]}" ] || fatal "companion file ${CKPT_GCS}/${f}: MD5 ${got} differs from the pinned GCS MD5 ${CMP_MD5[${f}]}"
done
log "companion files verified against pinned GCS MD5s: $(tr '\n' ' ' < "${J}/logs/companion_md5.txt")"
( train_env; timeout 600 python -B - "${RD}/config.yaml" <<'PY' ) > "${J}/logs/preflight_config_mix.txt" 2>&1 || { cat "${J}/logs/preflight_config_mix.txt"; fatal "the checkpoint's config.yaml mixture is not resolvable"; }
import os, sys, yaml
from starVLA.dataloader.gr00t_lerobot.registry import DATASET_NAMED_MIXTURES
from deployment.model_server.policy_norm_processor import _resolve_robot_type
cfg = yaml.safe_load(open(sys.argv[1]))
mix = cfg["datasets"]["vla_data"]["data_mix"]
assert mix == os.environ["PARITY_EXPECT_MIX"], f"config.yaml data_mix {mix} != expected {os.environ['PARITY_EXPECT_MIX']}"
assert mix in DATASET_NAMED_MIXTURES, f"config.yaml data_mix {mix} is not registered"
print("CONFIG_MIX_OK", mix, "robot_type", _resolve_robot_type(cfg))
PY
cat "${J}/logs/preflight_config_mix.txt"
cp "${RD}/config.yaml" "${J}/logs/config.yaml"

if [ "${SETUP_ONLY}" = "1" ]; then
  log "PARITY_SETUP_ONLY=1: net probe, e_svo build, policy imports (triton, fla), mixture registration, sim imports, renders and companion checks passed in $(( $(date +%s) - T_START )) s; no checkpoint download, no rollouts"
  echo PARITY_SETUP_OK
  upload_logs; final_flush; trap - EXIT; exit 0
fi

t0=$(date +%s)
timeout -k 60 90m gcloud storage cp "${CKPT_GCS}/pytorch_model.pt" "${RD}/checkpoints/steps_10000_pytorch_model.pt" > "${J}/logs/ckpt_download.log" 2>&1 || { tail -5 "${J}/logs/ckpt_download.log"; fatal "checkpoint download failed"; }
CK="${RD}/checkpoints/steps_10000_pytorch_model.pt"
log "checkpoint downloaded in $(( $(date +%s) - t0 )) s: $(stat -c %s "${CK}") bytes (CRC32C ${got_crc} verified by gcloud)"
CK_SHA="$(sha256sum "${CK}" | awk '{print $1}')"; log "checkpoint sha256 ${CK_SHA}"
echo "${CK_SHA}  pytorch_model.pt ${CKPT_GCS} crc32c=${got_crc}" > "${J}/logs/checkpoint.sha256"
upload_logs

if [ "${PARITY_DRY:-0}" = "1" ]; then log "PARITY_DRY=1: setup and preflight done; no rollouts"; echo PARITY_DRY_DONE; upload_logs; final_flush; trap - EXIT; exit 0; fi

# --- 7. rollouts: one unit per cell, exactly as kit/eval_plan.sh -> kit/eval_ckpt.sh, under a launcher-level watchdog ---
mkdir -p "${OUT}"
if [ -n "${SLURM_JOB_END_TIME:-}" ]; then DEADLINE=$(( SLURM_JOB_END_TIME - 900 )); else DEADLINE=$(( T_START + ${PARITY_JOB_LIMIT_S:-21600} - 900 )); fi
log "rollout deadline $(date -u -d "@${DEADLINE}" +%FT%TZ) (job end minus 15 min); cell timeouts +Cam ${TO_PLUS_MIN} min, Spatial ${TO_SPATIAL_MIN} min; start window ${START_WINDOW_MIN} min; stall ${STALL_MIN} min"
progress() {  # background: episode counts every 60 s
  while sleep 60; do
    local line="" d
    for d in "${OUT}"/step_*/*/; do
      [ -d "${d}" ] || continue
      line+=" $(basename "$(dirname "${d}")")/$(basename "${d}")=$(cat "${d}"w*.jsonl 2>/dev/null | wc -l)ok$(cat "${d}"w*.jsonl 2>/dev/null | grep -c '"success": true')"
    done
    echo "[$(ts)] [progress]${line}"
  done
}
progress & PROG_PID=$!
rc_all=0
IFS=',' read -r -a cells <<< "${PARITY_CELLS}"
for cell in "${cells[@]}"; do
  # debug_env_shift: "<cell>#<rep>" repeats a cell with a fresh policy server into step_10000*_<rep> (run-to-run variation)
  rep=""; case "${cell}" in *'#'*) rep="_${cell#*#}"; cell="${cell%%#*}" ;; esac
  case "${cell}" in
    plus_camera:*) o="${OUT}/step_10000_plus${rep}"; tag=plus_camera; to_min="${TO_PLUS_MIN}" ;;
    libero_spatial:*) o="${OUT}/step_10000${rep}"; tag=libero_spatial; to_min="${TO_SPATIAL_MIN}" ;;
    *) fatal "unknown cell ${cell}" ;;
  esac
  mkdir -p "${o}"; CUR_O="${o}"
  t0=$(date +%s)
  cto=$(( to_min * 60 )); left=$(( DEADLINE - t0 )); [ "${left}" -lt "${cto}" ] && cto="${left}"
  if [ "${cto}" -lt 1800 ]; then
    rc_all=124; echo "PARITY_CELL_FAIL cell=${cell} reason=only $(( cto / 60 )) min left before the job deadline"
    log "unit ${cell} not started: only $(( cto / 60 )) min left before the job deadline"; break
  fi
  log "unit ${cell} -> ${o} (VW=${VW}, server GPU 0 port 6700, BASE_VLM=${BASE_VLM}, timeout $(( cto / 60 )) min)"
  # timeout makes itself a process-group leader, so CELL_PID's group holds eval_ckpt, the server and every client.
  VG=0 VP=6700 VW="${VW}" VIDEOS=0 VIDEO_EVERY=20 BASE_VLM="${BASE_VLM}" \
    timeout -k 60 "${cto}" bash "${K}/eval_ckpt_parity.sh" "${CK}" "${o}" "${cell}" > "${o}/unit_${tag}.log" 2>&1 &
  CELL_PID=$!
  bound=0; t_bound=""; last_n=-1; t_last=${t0}; reason=""
  while kill -0 "${CELL_PID}" 2>/dev/null; do
    sleep 30 & wait $!
    kill -0 "${CELL_PID}" 2>/dev/null || break
    now=$(date +%s)
    if [ "${bound}" = 0 ]; then
      if (exec 3<>/dev/tcp/127.0.0.1/6700) 2>/dev/null; then
        bound=1; t_bound=${now}; t_last=${now}; log "unit ${cell}: policy server answering on port 6700 after $(( now - t0 )) s"
      elif [ $(( now - t0 )) -ge $(( START_WINDOW_MIN * 60 )) ]; then
        reason="policy server not answering on port 6700 after the ${START_WINDOW_MIN}-min start window"; break
      fi
    else
      n=$(cat "${o}"/*/w*.jsonl 2>/dev/null | wc -l)
      if [ "${n}" != "${last_n}" ]; then last_n=${n}; t_last=${now}
      elif [ $(( now - t_last )) -ge $(( STALL_MIN * 60 )) ]; then
        reason="no new finished episode for ${STALL_MIN} min (stuck at ${n} episodes; server stalled or clients hung)"; break
      fi
    fi
  done
  if [ -n "${reason}" ]; then log "unit ${cell}: ${reason}; stopping the cell"; kill_cell; fi
  wait "${CELL_PID}"; rc=$?
  CELL_PID=""
  [ -z "${reason}" ] && [ "${rc}" = 124 ] && reason="cell timeout after $(( cto / 60 )) min"
  [ -n "${reason}" ] && { [ "${rc}" = 0 ] && rc=1; echo "PARITY_CELL_FAIL cell=${cell} reason=${reason}"; }
  log "unit ${cell} rc=${rc} in $(( $(date +%s) - t0 )) s: $(tail -n 3 "${o}/unit_${tag}.log" | tr '\n' ' ')"
  cat "${o}/summary.txt" 2>/dev/null
  timeout 600 gcloud storage cp -r "${o}" "${GCS_OUT_PREFIX}/eval/" > /dev/null 2>&1 || log "WARN: upload of ${o} failed"
  CUR_O=""
  if [ "${rc}" -ne 0 ]; then
    rc_all=${rc}; tail -30 "${o}/server.log" 2>/dev/null | sed 's/^/[server] /'
    log "unit ${cell} failed; stopping (no retries)"; break
  fi
done
kill "${PROG_PID}" 2>/dev/null || true; PROG_PID=""
write_final_counts
upload_logs
if [ "${rc_all}" -ne 0 ]; then echo "PARITY_FAILED rc=${rc_all}"; final_flush; exit "${rc_all}"; fi
log "PARITY_DONE ${ARM} -> ${GCS_OUT_PREFIX}/eval/"
echo PARITY_DONE
trap - EXIT
final_flush
exit 0
