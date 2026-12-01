#!/usr/bin/env bash
# libero_parity_launch.sh -- re-run one banked Test L LIBERO evaluation (B0 job 176727 / B1 job 176717) in the
# rebuilt Orchard simulator environment (2026-11-30 restore), with the evaluation code that produced the banked numbers.
#
# Runs on the compute node under orchard_submit_parity.sh (exec'd from /tmp/orch_<job>/code/libero_env_parity/).
# Reads /project only (rebuilt runtime V); writes only job-local /tmp and the NEW GCS prefix GCS_OUT_PREFIX.
#
# What is held fixed (same as the banked run):
#   - policy checkpoint: the banked GCS export (pytorch_model.pt + config.yaml + dataset_statistics.json + norms)
#   - evaluation code: the sealed kit's vl_server.py / vl_eval.py / vl_heads_hook.py / eval_ckpt.sh (hashes checked
#     below) and starVLA 985c2238 with the kit's overlay.diff
#   - policy env: a job-local venv rebuilt from the kit's recorded e_sv freeze (2026-11-11), because the rebuilt e_sv
#     lacks starVLA's serving dependencies (websockets, msgpack, flash_attn, fla, ...)
#   - episodes and seeds: same cells, same VW=15 worker split (so each worker sees the same episode order), client
#     seed 7 (vl_eval.py default), server seed 0, init states by index, SEND_STATE=1, attn sdpa, bf16
# What is the variable under test (the rebuilt runtime): e_lb (scikit-image 0.21.0, future 1.0.0, ...), OSMesa from
# mesalib 25.0 (osmesa/env_m250), the reconstructed wand stub in kit/shims.
#
# Env (required): ARM (b0|b1), CKPT_GCS (banked export dir), EXPECT_CRC32C (banked pytorch_model.pt CRC32C),
#                 GCS_OUT_PREFIX (must be under gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/)
# Env (optional): PARITY_CELLS (default plus_camera:libero_spatial,libero_spatial:50), VW (15), PARITY_DRY=1 (setup and
#                 preflight only, no rollouts)
set -uo pipefail
ts() { date -u +%FT%TZ; }
log() { echo "[$(ts)] [parity] $*"; }

JOBID="${SLURM_JOB_ID:-local$$}"
W="/tmp/orch_${JOBID}"
J="${W}/parity"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VR=/project/community/jjyeung/45e92888780e      # rebuilt runtime (read-only)
mkdir -p "${J}"/{V,src,envs,run,out,logs,home,cache/{xdg,mpl,triton,hf,uv,torch,mesa}}

final_flush() {  # same mirror as orchard_submit_gcs.sh: this shell's stdout/stderr -> GCS live log
  [ -n "${ORCH_MIRROR_PID:-}" ] && kill "${ORCH_MIRROR_PID}" 2>/dev/null || true
  local i src dst
  for i in 1 2; do
    src="/proc/${ORCH_MAIN_PID:-$$}/fd/${i}"; dst="${W}/_mirror_final.${i}"
    if [ -r "${src}" ] && cat "${src}" >"${dst}" 2>/dev/null && [ -s "${dst}" ] && [ -n "${GCS_LIVE_LOG_URI:-}" ]; then
      if [ "${i}" = 1 ]; then gcloud storage cp "${dst}" "${GCS_LIVE_LOG_URI%/}/job_${JOBID}.out" >/dev/null 2>&1 || true
      else gcloud storage cp "${dst}" "${GCS_LIVE_LOG_URI%/}/job_${JOBID}.err" >/dev/null 2>&1 || true; fi
    fi
  done
}
upload_logs() {
  [ -n "${GCS_OUT_PREFIX:-}" ] || return 0
  gcloud storage cp -r "${J}/logs" "${GCS_OUT_PREFIX}/" >/dev/null 2>&1 || log "WARN: log upload failed"
}
fatal() { log "FATAL: $*"; echo "PARITY_FATAL $*"; upload_logs; final_flush; exit 1; }
trap 'rc=$?; [ $rc -ne 0 ] && { upload_logs; final_flush; }' EXIT

: "${ARM:?ARM required (b0|b1)}" "${CKPT_GCS:?CKPT_GCS required}" "${EXPECT_CRC32C:?EXPECT_CRC32C required}" "${GCS_OUT_PREFIX:?GCS_OUT_PREFIX required}"
PARITY_CELLS="${PARITY_CELLS:-plus_camera:libero_spatial,libero_spatial:50}"
VW="${VW:-15}"
# Knobs the kit scripts read from the environment; sbatch --export=ALL could carry them from the login shell.
unset MUJOCO_GL PYOPENGL_PLATFORM LIMIT_TASKS BASE_VLM SEND_STATE VIDEOS VIDEO_EVERY VG VP PYTHONPATH PYTHONHOME DATA FULL SV STARVLA_DIR LIBERO_CONFIG_PATH LIBERO_HOME
CKPT_GCS="${CKPT_GCS%/}"; GCS_OUT_PREFIX="${GCS_OUT_PREFIX%/}"
case "${GCS_OUT_PREFIX}/" in
  gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/?*/) ;;
  *) fatal "GCS_OUT_PREFIX=${GCS_OUT_PREFIX} is outside gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/";;
esac
case "${CKPT_GCS}" in
  gs://cmu-gpucloud-jjyeung/vla_libero/B0_spd5_s0_s17_k10_j176727|gs://cmu-gpucloud-jjyeung/vla_libero/B1_spd5_s0_s17_k10_j176717) ;;
  *) fatal "CKPT_GCS=${CKPT_GCS} is not one of the two banked baseline exports";;
esac

log "start job=${JOBID} host=$(hostname) arm=${ARM} cells=${PARITY_CELLS} VW=${VW} ckpt=${CKPT_GCS} out=${GCS_OUT_PREFIX} dry=${PARITY_DRY:-0}"
nvidia-smi -L 2>&1 | sed 's/^/[gpu] /'; echo "[cpu] nproc=$(nproc)"; free -g | sed 's/^/[mem] /'; df -h /tmp | sed 's/^/[disk] /'

# --- 0. never overwrite: the output prefix must be empty ---------------------------------------------------------------
if gcloud storage ls "${GCS_OUT_PREFIX}/" 2>/dev/null | grep -q .; then
  GCS_OUT_PREFIX_SAVE="${GCS_OUT_PREFIX}"; GCS_OUT_PREFIX=""   # do not upload logs into a non-empty prefix
  fatal "${GCS_OUT_PREFIX_SAVE}/ is not empty; refusing to write (pick a new prefix)"
fi

# --- 1. hermetic caches and HOME (zero writes on /home or /project) -----------------------------------------------------
export HOME="${J}/home" XDG_CACHE_HOME="${J}/cache/xdg" MPLCONFIGDIR="${J}/cache/mpl" TRITON_CACHE_DIR="${J}/cache/triton"
export UV_CACHE_DIR="${J}/cache/uv" PIP_CACHE_DIR="${J}/cache/uv" TORCH_HOME="${J}/cache/torch" MESA_SHADER_CACHE_DIR="${J}/cache/mesa"
export UV_PYTHON_DOWNLOADS=never PYTHONDONTWRITEBYTECODE=1 UV_NO_PROGRESS=1

# --- 2. code: kit (sealed eval files checked) + starVLA 985c2238 + overlay ----------------------------------------------
sha_is() { [ "$(sha256sum "$1" | awk '{print $1}')" = "$2" ] || fatal "sha256 mismatch: $1 (want $2, got $(sha256sum "$1" | awk '{print $1}'))"; }
cp -a "${HERE}/kit" "${J}/kit"
K="${J}/kit"
sha_is "${K}/vl_eval.py"           79f8c50e62bbb41a6b39a173022de0d3552aacc9ff1f3b1c8e9aa2657c596009
sha_is "${K}/vl_server.py"         5d91e4f57136edd6dabca51bcf9d3b7bfafe5e856f2b8338733e789e773744fb
sha_is "${K}/vl_heads_hook.py"     c1b07f655de945514fcb47f27946980083b42841022d1d220dfa646fc9629e92
sha_is "${K}/eval_ckpt.sh"         b78a6b0b025f0f3713e74f2c5e5b02d9c3904cfef700350c84152503e314da63
sha_is "${K}/vl_env.sh"            34f590e2574c1c261e3c83c5d3c4af3329327b29703e89be9ae5e8b35c7442cf
sha_is "${K}/plus_camera_ids.json" 9be97c3a012f04e24cf0f67f664d957ba16eadddf1c2d7c635c8e5ae0705f658
sha_is "${VR}/kit/plus_camera_ids.json" 9be97c3a012f04e24cf0f67f664d957ba16eadddf1c2d7c635c8e5ae0705f658
# The rebuilt runtime's shims (reconstructed wand stub) are part of the environment under test.
rm_free_replace() { mv "${K}/shims" "${K}/shims.kit_20261111"; cp -a "${VR}/kit/shims" "${K}/shims"; }
rm_free_replace
log "kit shims replaced by the rebuilt runtime's ${VR}/kit/shims (original kept as kit/shims.kit_20261111)"
sha_is "${HERE}/starVLA-985c2238627481f25476fbee478083812dd82a21.tar.gz" 23c03362cb5301ef25c1c481e6227c11affee3784fb25148a01415a009659110
tar -xzf "${HERE}/starVLA-985c2238627481f25476fbee478083812dd82a21.tar.gz" -C "${J}/src" || fatal "starVLA extract failed"
cp -a "${J}/src/starVLA-985c2238627481f25476fbee478083812dd82a21" "${J}/src/starVLA-pilot"
patch -p0 -d "${J}/src/starVLA-pilot" < "${HERE}/overlay.diff" > "${J}/logs/overlay_patch.log" 2>&1 || fatal "overlay.diff did not apply"
grep -q "VLA pilot overlay" "${J}/src/starVLA-pilot/examples/simBenchmarks/LIBERO/train_files/data_registry/data_config.py" || fatal "overlay marker missing"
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
log "V=${V} st/gl=$(cat "${V}/st/gl") libOSMesa=$(readlink -f "${V}/osmesa/lib/libOSMesa.so.8")"

# --- 4. policy env e_svo from the kit's recorded e_sv freeze ------------------------------------------------------------
PYBASE="$(readlink -f "${VR}/envs/e_sv/bin/python")"
"${PYBASE}" -V 2>&1 | grep -qx 'Python 3.10.22' || fatal "base interpreter ${PYBASE} is not CPython 3.10.22"
"${VR}/bin/uv" venv -q -p "${PYBASE}" "${J}/envs/e_svo" > "${J}/logs/e_svo_venv.log" 2>&1 || fatal "uv venv failed"
# deepspeed is a training-only dependency (no import on the serving path) and its sdist needs torch at build time: skipped.
grep -v -E '^deepspeed==' "${HERE}/e_sv_orig_20261111.freeze.txt" > "${J}/logs/e_svo_requirements.txt"
UVI=("${VR}/bin/uv" pip install -p "${J}/envs/e_svo/bin/python" --no-deps --index-strategy unsafe-best-match
     --extra-index-url https://download.pytorch.org/whl/cu124)
t0=$(date +%s)
if ! "${UVI[@]}" -r "${J}/logs/e_svo_requirements.txt" > "${J}/logs/e_svo_install.log" 2>&1; then
  log "WARN: bulk install failed (tail below); installing line by line"
  tail -20 "${J}/logs/e_svo_install.log"
  : > "${J}/logs/e_svo_install_failures.txt"
  while IFS= read -r req; do
    [ -z "${req}" ] && continue
    "${UVI[@]}" "${req}" >> "${J}/logs/e_svo_install_lines.log" 2>&1 || echo "${req}" >> "${J}/logs/e_svo_install_failures.txt"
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
( train_env; export CUDA_VISIBLE_DEVICES=0 VLL_NO_FIT=1; python -B - <<'PY' ) > "${J}/logs/preflight_policy.txt" 2>&1 || { cat "${J}/logs/preflight_policy.txt"; fatal "policy env preflight failed"; }
import importlib, sys
mods = ["torch", "transformers", "flash_attn", "fla", "causal_conv1d", "websockets", "msgpack", "qwen_vl_utils", "omegaconf",
        "starVLA.model.framework.base_framework", "deployment.model_server.policy_wrapper",
        "deployment.model_server.tools.websocket_policy_server", "vl_heads_hook"]
for m in mods:
    x = importlib.import_module(m)
    print(m, getattr(x, "__version__", ""), getattr(x, "__file__", ""))
import torch
print("cuda", torch.cuda.is_available(), torch.version.cuda, torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)
assert torch.cuda.is_available()
PY
cat "${J}/logs/preflight_policy.txt"
for t in plus libero; do
  ( sim_env "${t}"; python -B - <<'PY' ) > "${J}/logs/preflight_sim_${t}.txt" 2>&1 || { cat "${J}/logs/preflight_sim_${t}.txt"; fatal "sim env preflight (${t}) failed"; }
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
"${VR}/envs/e_lb/bin/python" -m pip freeze > "${J}/logs/e_lb.freeze.txt" 2>/dev/null || cp "${VR}/envs/e_lb.freeze.txt" "${J}/logs/e_lb.freeze.txt"
ls -la "${VR}/osmesa/lib" > "${J}/logs/osmesa_lib_links.txt" 2>&1

# --- 6. banked checkpoint (GCS CRC32C checked; sha256 logged) -----------------------------------------------------------
BASE_VLM="$(ls -d /project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a)"
[ -f "${BASE_VLM}/config.json" ] || fatal "base VLM snapshot missing"
RD="${J}/run/$(basename "${CKPT_GCS}")"; mkdir -p "${RD}/checkpoints"
got_crc="$(gcloud storage ls -L "${CKPT_GCS}/pytorch_model.pt" 2>/dev/null | awk -F': *' '/Hash \(CRC32C\)/{print $2}' | tr -d ' ')"
[ "${got_crc}" = "${EXPECT_CRC32C}" ] || fatal "GCS CRC32C of ${CKPT_GCS}/pytorch_model.pt is '${got_crc}', expected ${EXPECT_CRC32C}"
for f in config.yaml dataset_statistics.json action_norm.json proprio_norm.json prompt_template.json summary.jsonl; do
  gcloud storage cp "${CKPT_GCS}/${f}" "${RD}/${f}" >/dev/null 2>&1 || fatal "download ${f} failed"
done
t0=$(date +%s)
gcloud storage cp "${CKPT_GCS}/pytorch_model.pt" "${RD}/checkpoints/steps_10000_pytorch_model.pt" > "${J}/logs/ckpt_download.log" 2>&1 || { tail -5 "${J}/logs/ckpt_download.log"; fatal "checkpoint download failed"; }
CK="${RD}/checkpoints/steps_10000_pytorch_model.pt"
log "checkpoint downloaded in $(( $(date +%s) - t0 )) s: $(stat -c %s "${CK}") bytes (CRC32C ${got_crc} verified by gcloud)"
CK_SHA="$(sha256sum "${CK}" | awk '{print $1}')"; log "checkpoint sha256 ${CK_SHA}"
echo "${CK_SHA}  pytorch_model.pt ${CKPT_GCS} crc32c=${got_crc}" > "${J}/logs/checkpoint.sha256"
cp "${RD}/config.yaml" "${J}/logs/config.yaml"
upload_logs

if [ "${PARITY_DRY:-0}" = "1" ]; then log "PARITY_DRY=1: setup and preflight done; no rollouts"; echo PARITY_DRY_DONE; upload_logs; final_flush; exit 0; fi

# --- 7. rollouts: one unit per cell, exactly as kit/eval_plan.sh -> kit/eval_ckpt.sh ----------------------------------
OUT="${J}/out/eval"; mkdir -p "${OUT}"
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
  case "${cell}" in
    plus_camera:*) o="${OUT}/step_10000_plus"; tag=plus_camera ;;
    libero_spatial:*) o="${OUT}/step_10000"; tag=libero_spatial ;;
    *) fatal "unknown cell ${cell}" ;;
  esac
  mkdir -p "${o}"
  log "unit ${cell} -> ${o} (VW=${VW}, server GPU 0 port 6700, BASE_VLM=${BASE_VLM})"
  t0=$(date +%s)
  VG=0 VP=6700 VW="${VW}" VIDEOS=0 VIDEO_EVERY=20 BASE_VLM="${BASE_VLM}" bash "${K}/eval_ckpt_parity.sh" "${CK}" "${o}" "${cell}" > "${o}/unit_${tag}.log" 2>&1
  rc=$?
  log "unit ${cell} rc=${rc} in $(( $(date +%s) - t0 )) s: $(tail -n 3 "${o}/unit_${tag}.log" | tr '\n' ' ')"
  cat "${o}/summary.txt" 2>/dev/null
  gcloud storage cp -r "${o}" "${GCS_OUT_PREFIX}/eval/" > /dev/null 2>&1 || log "WARN: upload of ${o} failed"
  if [ "${rc}" -ne 0 ]; then
    rc_all=${rc}; tail -30 "${o}/server.log" 2>/dev/null | sed 's/^/[server] /'
    log "unit ${cell} failed; stopping (no retries)"; break
  fi
done
kill "${PROG_PID}" 2>/dev/null || true
python3 - "${OUT}" > "${J}/logs/final_counts.txt" <<'PY'
import glob, json, os, sys
for d in sorted({os.path.dirname(f) for f in glob.glob(sys.argv[1] + "/**/w*.jsonl", recursive=True)}):
    rows = [json.loads(l) for f in glob.glob(d + "/w*.jsonl") for l in open(f) if l.strip()]
    print(os.path.relpath(d, sys.argv[1]), f"{sum(r['success'] for r in rows)}/{len(rows)}")
PY
cat "${J}/logs/final_counts.txt"
upload_logs
if [ "${rc_all}" -ne 0 ]; then echo "PARITY_FAILED rc=${rc_all}"; final_flush; exit "${rc_all}"; fi
log "PARITY_DONE ${ARM} -> ${GCS_OUT_PREFIX}/eval/"
echo PARITY_DONE
trap - EXIT
final_flush
exit 0
