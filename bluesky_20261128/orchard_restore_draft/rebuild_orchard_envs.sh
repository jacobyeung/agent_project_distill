#!/usr/bin/env bash
# rebuild_orchard_envs.sh: rebuild e_sv, e_lb, Qwen3.5-9B, LIBERO sources/data, OSMesa, kit pins on Orchard.
# Run on an Orchard GPU compute node (verify needs one; VERIFY_CPU_ONLY=1 verifies without CUDA/EGL). Idempotent: each build phase
# writes $ORCH_ROOT/st/<phase> on success. Writes ONLY under $ORCH_ROOT, $PACK_DIR (pack) and job-private /tmp dirs. Nothing is deleted.
# No Trinity traffic. gcloud credentials are never written by this script; the operator stages them (see gcloud_check).
#
# SCOPE: restores the environments for the 7 GCS-wrapped jobs (orchard_submit_gcs.sh). NOT covered:
#   extract_4d_teachers (not one of the 7 GCS-wrapped jobs) and m544 (okh7/i_bb09a77d/m.tar, Orchard-only artifact).
#
# usage: bash rebuild_orchard_envs.sh [phase ...]
#   phases: uv env_sv env_lb qwen libero_src libero_data osmesa kit_pins gcloud_check verify pack
#   default: uv env_sv env_lb qwen libero_src libero_data osmesa kit_pins verify   (verify includes gcloud_check; pack is explicit)
# env:
#   PROJECT_ROOT     default /project/community/jjyeung
#   ORCH_ROOT        default $PROJECT_ROOT/45e92888780e. Any other value aborts unless ALLOW_OTHER_ROOT=1.
#   QWEN_HUB         default $PROJECT_ROOT/cache/hf/hub (launchers read $PROJECT_ROOT/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/<QWEN_REV>)
#   QWEN_REV         default c202236235762e1c871ad0ccb60c8ee5ba337b9a
#   SPATIAL_REV      default bf14d6258218d12c2e3c1a3b9922e163cdf6455d (IPEC libero_spatial_no_noops_1.0.0_lerobot)
#   OTHER_SUITES     default "libero_10 libero_goal libero_object" (unpinned main; resolved sha is recorded)
#   LIBERO_GL_MODE   osmesa (default) | egl. osmesa fails loudly if it cannot render a real LIBERO-Spatial frame; never falls back to EGL.
#   OSMESA_CONDA_PKGS default "mesalib zlib expat" (conda-forge via micromamba; mesalib pulls its LLVM runtime)
#   INSTALL_DEEPSPEED 0 (default) | 1: optional non-fatal deepspeed==0.16.9 in e_sv (Spatial-V2 / LIBERO-S2 / Nav-VLA train with FSDP2)
#   PY_PIN           default 3.10.22 (uv managed CPython). If the pinned uv release no longer ships it, set PY_PIN=3.10 and ALLOW_PY_FALLBACK=1.
#   VERIFY_CPU_ONLY  0 (default) | 1: verify skips CUDA and EGL checks
#   GCLOUD_BIN       default gcloud;  GCS_BUCKET default gs://cmu-gpucloud-jjyeung
#   GCS_RUNTIME      default $GCS_BUCKET/orchard_runtime (pack phase; uploads only when PACK_TO_GCS=1, never overwrites: --no-clobber)
#   PACK_DIR         default /tmp/orch_restore_pack_${SLURM_JOB_ID:-$$} (never under /project)
#   DRAFT_DIR        dir holding this script, e_*_requirements.txt, kit_subsets/, kit_shims/ (default: script dir)
#   HF_TOKEN         optional; the Qwen/IPEC repos are public
set -euo pipefail
PROJECT_ROOT="${PROJECT_ROOT:-/project/community/jjyeung}"
CANON_ORCH_ROOT=/project/community/jjyeung/45e92888780e
ORCH_ROOT="${ORCH_ROOT:-${PROJECT_ROOT}/45e92888780e}"
if [ "${ORCH_ROOT}" != "${CANON_ORCH_ROOT}" ] && [ "${ALLOW_OTHER_ROOT:-0}" != 1 ]; then
  echo "FATAL: ORCH_ROOT=${ORCH_ROOT} differs from the launchers' root ${CANON_ORCH_ROOT}; set ALLOW_OTHER_ROOT=1 to build elsewhere (launchers will not find it)." >&2; exit 1
fi
QWEN_HUB="${QWEN_HUB:-${PROJECT_ROOT}/cache/hf/hub}"
DRAFT_DIR="${DRAFT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
V="${ORCH_ROOT}"
QWEN_REV="${QWEN_REV:-c202236235762e1c871ad0ccb60c8ee5ba337b9a}"
QWEN_SNAP="${QWEN_HUB}/models--Qwen--Qwen3.5-9B/snapshots/${QWEN_REV}"
SPATIAL_REV="${SPATIAL_REV:-bf14d6258218d12c2e3c1a3b9922e163cdf6455d}"
OTHER_SUITES="${OTHER_SUITES:-libero_10 libero_goal libero_object}"
GCS_BUCKET="${GCS_BUCKET:-gs://cmu-gpucloud-jjyeung}"
GCS_RUNTIME="${GCS_RUNTIME:-${GCS_BUCKET}/orchard_runtime}"
GCLOUD_BIN="${GCLOUD_BIN:-gcloud}"
PACK_DIR="${PACK_DIR:-/tmp/orch_restore_pack_${SLURM_JOB_ID:-$$}}"
LIBERO_GL_MODE_REQ="${LIBERO_GL_MODE:-}"
OSMESA_CONDA_PKGS="${OSMESA_CONDA_PKGS:-mesalib=25.0 zlib expat}"   # Mesa >=25.1 dropped OSMesa (conda-forge mesalib 26.x has no libOSMesa)
INSTALL_DEEPSPEED="${INSTALL_DEEPSPEED:-0}"
PY_PIN="${PY_PIN:-3.10.22}"
VERIFY_CPU_ONLY="${VERIFY_CPU_ONLY:-0}"
UV_VERSION=0.13.3
# Recorded 2026-11-11 (kit/plus_camera_ids.json provenance + SRC_SHA256.txt):
REC_TC_SHA=faa87cce3e3ba434da01df7c77523a391b5f2912e4774330b0aa1be5f6a999e6
REC_LIBERO_TGZ_SHA=12971510ca0a0f28ba5827fbac1121f687b3885667a9766406a2558d35f9b4a0
REC_PLUS_TGZ_SHA=e2f2915fef42d1e50cf30f1d061de18e841f406f296ab9308238e861a2d295dd
REC_STARVLA_TGZ_SHA=23c03362cb5301ef25c1c481e6227c11affee3784fb25148a01415a009659110   # starVLA-985c2238627481f25476fbee478083812dd82a21.tar.gz (not rebuilt here)
REC_PLUS_IDS_SHA=9be97c3a012f04e24cf0f67f664d957ba16eadddf1c2d7c635c8e5ae0705f658      # sha256 of kit/plus_camera_ids.json (13,860 B), receipt_orchard_vla_libero_eval_smoke_ms4.md
REC_D5_SHA=3159848f37d19bc0dab303dd39aaa4af602ffc37050f6d1529041f0238a86cd9            # kit/subsets/d5_s0.json (1,744 B), recovered from a 2026-11-28 transcript read

mkdir -p "${V}"/{st,dl,src,cfg/libero,cfg/plus,envs,py,bin,cache/{pip,uv,hf,xdg,mpl,triton,mamba},data/lerobot,data/hdf5,kit/subsets,kit/shims,osmesa,logs}
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export XDG_CACHE_HOME="${V}/cache/xdg" PIP_CACHE_DIR="${V}/cache/pip" UV_CACHE_DIR="${V}/cache/uv" UV_PYTHON_INSTALL_DIR="${V}/py"
export UV_PYTHON_PREFERENCE=only-managed
export HF_HOME="${V}/cache/hf" MPLCONFIGDIR="${V}/cache/mpl" TRITON_CACHE_DIR="${V}/cache/triton"
unset HF_HUB_OFFLINE TRANSFORMERS_OFFLINE   # downloads need the network; kit/vl_env.sh sets them to 1 for runs
export PATH="${V}/bin:${PATH}"
say() { printf '[%s] %s\n' "$(date -u +%FT%TZ)" "$*"; }
die() { say "FATAL: $*" >&2; exit 1; }
done_p() { [ -f "${V}/st/$1" ]; }
mark() { date -u +%FT%TZ > "${V}/st/$1"; }
UVB="${V}/bin/uv"; PY_SV="${V}/envs/e_sv/bin/python"; PY_LB="${V}/envs/e_lb/bin/python"

# ---- helpers -------------------------------------------------------------------------------------------------------------
qwen_assert() {  # exact snapshot path the launchers read, with the files they need
  [ -d "${QWEN_SNAP}" ] || die "Qwen snapshot missing: ${QWEN_SNAP}"
  local f; for f in config.json tokenizer.json model.safetensors.index.json; do
    [ -f "${QWEN_SNAP}/${f}" ] || die "Qwen snapshot lacks ${f}: ${QWEN_SNAP}"
  done
  "${PY_SV}" -B - "${QWEN_SNAP}" <<'PY'
import json, os, sys
d = sys.argv[1]
idx = json.load(open(os.path.join(d, "model.safetensors.index.json")))
shards = sorted(set(idx["weight_map"].values()))
miss = [s for s in shards if not os.path.exists(os.path.join(d, s))]
assert not miss, f"missing shards: {miss}"
print("OK qwen snapshot", d, len(shards), "shards")
PY
}
gl_mode() {  # explicit knob > recorded st/gl > osmesa
  if [ -n "${LIBERO_GL_MODE_REQ}" ]; then echo "${LIBERO_GL_MODE_REQ}"; elif [ -f "${V}/st/gl" ]; then cat "${V}/st/gl"; else echo osmesa; fi
}
write_render_check() {
  cat > "${V}/kit/render_check.py" <<'PY'
# Instantiate OffScreenRenderEnv for task 0 of libero_spatial, load init states, render one 256x256 frame.
import os, sys
import numpy as np
from libero.libero import benchmark, get_libero_path
from libero.libero.envs import OffScreenRenderEnv
tag = sys.argv[1]
tid = int(sys.argv[2]) if len(sys.argv) > 2 else 0   # plus: first camera-viewpoint task (the only LIBERO-plus category the eval uses)
b = benchmark.get_benchmark_dict()["libero_spatial"]()
assert b.get_num_tasks() > tid
task = b.get_task(tid)
init = b.get_task_init_states(tid)   # torch.load under TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1
assert len(init) > 0, "no init states"
bddl = os.path.join(get_libero_path("bddl_files"), task.problem_folder, task.bddl_file)
env = OffScreenRenderEnv(bddl_file_name=bddl, camera_heights=256, camera_widths=256)
try:
    env.seed(0); env.reset(); env.set_init_state(init[0])
    obs = None
    for _ in range(3):
        obs, _, _, _ = env.step([0.0] * 6 + [-1.0])
    img = np.asarray(obs["agentview_image"])
    assert img.shape == (256, 256, 3), img.shape
    assert float(img.mean()) > 1.0 and int(img.max()) > int(img.min()), f"blank frame mean={img.mean()}"
    print(f"OK render {tag}: task{tid} '{task.language}', init_states={len(init)}, frame mean={img.mean():.2f}")
finally:
    env.close()
PY
}
run_render_check() {  # tree(libero|plus) mode(osmesa|egl)
  local t="$1" mode="$2" H
  if [ "$t" = plus ]; then H="${V}/src/LIBERO-plus-main"; else H="${V}/src/LIBERO-master"; fi
  write_render_check
  ( export LIBERO_CONFIG_PATH="${V}/cfg/${t}" LIBERO_HOME="${H}" PYTHONPATH="${V}/kit/shims:${H}" MUJOCO_GL="${mode}" PYOPENGL_PLATFORM="${mode}" \
           TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1 VLA_LOG_DIR="${V}/logs"
    if [ "${mode}" = osmesa ]; then export LD_LIBRARY_PATH="${V}/osmesa/lib${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"; fi
    tid=0
    # LIBERO-plus non-camera tasks need the separate Sylvest/LIBERO-plus assets.zip (not restored; plus shares the master assets): render a camera task.
    if [ "$t" = plus ]; then tid=$("${PY_LB}" -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["ids"]["libero_spatial"][0])' "${V}/kit/plus_camera_ids.json"); fi
    "${PY_LB}" -B "${V}/kit/render_check.py" "${t}/${mode}" "${tid}" )
}
gcloud_setup_tmp() {  # job-private copy of the persistent gcloud config; never mutate ${PROJECT_ROOT}/gcloud
  GC_TMP="/tmp/orch_restore_gcloud_$$"
  [ -d "${PROJECT_ROOT}/gcloud" ] || return 1
  if [ ! -d "${GC_TMP}" ]; then mkdir -p "${GC_TMP}" && cp -a "${PROJECT_ROOT}/gcloud/." "${GC_TMP}/"; fi
  chmod -R go-rwx "${GC_TMP}" 2>/dev/null || true
  export CLOUDSDK_CONFIG="${GC_TMP}"
}

# ---- phases --------------------------------------------------------------------------------------------------------------
p_uv() {
  if [ ! -x "${UVB}" ]; then
    command -v python3 >/dev/null || die "python3 needed to bootstrap uv (or curl for the static tarball)"
    if python3 -m pip --version >/dev/null 2>&1 && python3 -m pip install -q --target "${V}/dl/uvpkg" "uv==${UV_VERSION}" && [ -x "${V}/dl/uvpkg/bin/uv" ]; then
      ln -sfn "${V}/dl/uvpkg/bin/uv" "${UVB}"
    else
      say "pip unavailable or failed; fetching the static uv ${UV_VERSION} release tarball"
      mkdir -p "${V}/dl/uvtar"
      curl -sSfL -o "${V}/dl/uv-${UV_VERSION}.tar.gz" "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz" || die "uv tarball download failed"
      sha256sum "${V}/dl/uv-${UV_VERSION}.tar.gz" | tee "${V}/st/uv_tarball.sha256"
      tar xzf "${V}/dl/uv-${UV_VERSION}.tar.gz" -C "${V}/dl/uvtar" --strip-components=1
      [ -x "${V}/dl/uvtar/uv" ] || die "uv binary not found in tarball"
      ln -sfn "${V}/dl/uvtar/uv" "${UVB}"
    fi
  fi
  "${UVB}" --version
  # Pin CPython 3.10.22 (managed build). If the uv release no longer ships it: PY_PIN=3.10 ALLOW_PY_FALLBACK=1 (records the resolved version).
  if ! "${UVB}" python install "${PY_PIN}"; then
    [ "${ALLOW_PY_FALLBACK:-0}" = 1 ] || die "uv ${UV_VERSION} cannot install CPython ${PY_PIN}; rerun with PY_PIN=3.10 ALLOW_PY_FALLBACK=1 if a newer 3.10.x is acceptable"
    "${UVB}" python install 3.10
    PY_PIN=3.10
  fi
  "${UVB}" python find "${PY_PIN}" | tee "${V}/st/p310_path"
  got=$("$(cat "${V}/st/p310_path")" -c 'import platform; print(platform.python_version())')
  say "CPython ${got}"
  [ "${got}" = 3.10.22 ] || say "WARN: CPython ${got} != 3.10.22 (original)"
  mark uv
}
p_env_sv() {
  P310=$(cat "${V}/st/p310_path")
  [ -x "${PY_SV}" ] || "${UVB}" venv -p "${P310}" "${V}/envs/e_sv"
  "${UVB}" pip install -p "${PY_SV}" --index-strategy unsafe-best-match \
    --extra-index-url https://download.pytorch.org/whl/cu124 -r "${DRAFT_DIR}/e_sv_requirements.txt"
  if [ "${INSTALL_DEEPSPEED}" = 1 ]; then
    "${UVB}" pip install -p "${PY_SV}" "deepspeed==0.16.9" || say "WARN: optional deepspeed==0.16.9 failed to install (non-fatal)"
  fi
  "${UVB}" pip freeze -p "${PY_SV}" > "${V}/envs/e_sv.freeze.txt"
  mark env_sv
}
p_env_lb() {
  P310=$(cat "${V}/st/p310_path")
  [ -x "${PY_LB}" ] || "${UVB}" venv -p "${P310}" "${V}/envs/e_lb"
  "${UVB}" pip install -p "${PY_LB}" --index-strategy unsafe-best-match \
    --extra-index-url https://download.pytorch.org/whl/cpu -r "${DRAFT_DIR}/e_lb_requirements.txt"
  "${UVB}" pip freeze -p "${PY_LB}" > "${V}/envs/e_lb.freeze.txt"
  mark env_lb
}
p_qwen() {
  [ -x "${PY_SV}" ] || die "run env_sv first (needs huggingface_hub)"
  mkdir -p "${QWEN_HUB}"
  "${PY_SV}" -B - "${QWEN_REV}" "${QWEN_HUB}" <<'PY'
import sys, os
from huggingface_hub import snapshot_download
rev, cache = sys.argv[1], sys.argv[2]
p = snapshot_download("Qwen/Qwen3.5-9B", revision=rev, cache_dir=cache)
assert os.path.basename(p) == rev, (p, rev)
assert os.path.isfile(os.path.join(p, "config.json")), "config.json missing"
print("OK", p)
PY
  qwen_assert
  mark qwen
}
p_libero_src() {
  cd "${V}/dl"
  [ -f LIBERO.tar.gz ] || curl -sSfL -o LIBERO.tar.gz https://codeload.github.com/Lifelong-Robot-Learning/LIBERO/tar.gz/refs/heads/master
  [ -f LIBERO-plus.tar.gz ] || curl -sSfL -o LIBERO-plus.tar.gz https://codeload.github.com/sylvestf/LIBERO-plus/tar.gz/refs/heads/main
  sha256sum LIBERO.tar.gz LIBERO-plus.tar.gz | tee "${V}/src/SRC_SHA256_rebuild.txt"
  [ "$(sha256sum LIBERO.tar.gz | cut -d' ' -f1)" = "${REC_LIBERO_TGZ_SHA}" ] || say "WARN: LIBERO master HEAD differs from the 2026-11-11 tarball (branch moved); eval tolerates it, record kept"
  [ "$(sha256sum LIBERO-plus.tar.gz | cut -d' ' -f1)" = "${REC_PLUS_TGZ_SHA}" ] || say "WARN: LIBERO-plus main HEAD differs from the 2026-11-11 tarball (branch moved)"
  cd "${V}/src"
  [ -d LIBERO-master ] || tar xzf "${V}/dl/LIBERO.tar.gz"
  [ -d LIBERO-plus-main ] || tar xzf "${V}/dl/LIBERO-plus.tar.gz"
  [ -d LIBERO-master/libero/libero ] && [ -d LIBERO-plus-main/libero/libero ] || die "LIBERO trees not extracted as LIBERO-master / LIBERO-plus-main"
  # kit setup_stack.sh: the Plus tree shares the master assets.
  if [ ! -e LIBERO-plus-main/libero/libero/assets ]; then ln -sfn "${V}/src/LIBERO-master/libero/libero/assets" LIBERO-plus-main/libero/libero/assets; fi
  # Per-tree LIBERO config.yaml (keys read by libero.libero.get_libero_path); datasets -> $V/data/hdf5 as in the kit.
  for t in libero plus; do
    if [ "$t" = plus ]; then H="${V}/src/LIBERO-plus-main"; else H="${V}/src/LIBERO-master"; fi
    cat > "${V}/cfg/${t}/config.yaml" <<YAML
assets: ${V}/src/LIBERO-master/libero/libero/assets
bddl_files: ${H}/libero/libero/bddl_files
benchmark_root: ${H}/libero/libero
datasets: ${V}/data/hdf5
init_states: ${H}/libero/libero/init_files
YAML
  done
  TC="${V}/src/LIBERO-plus-main/libero/libero/benchmark/task_classification.json"
  [ -f "${TC}" ] || die "task_classification.json missing in LIBERO-plus-main"
  [ "$(sha256sum "${TC}" | cut -d' ' -f1)" = "${REC_TC_SHA}" ] || say "WARN: task_classification.json sha differs from the pinned ${REC_TC_SHA}; plus_camera_ids.json will not match the original"
  mark libero_src
}
p_libero_data() {
  [ -x "${PY_SV}" ] || die "run env_sv first (needs huggingface_hub)"
  "${PY_SV}" -B - "${V}/data/lerobot" "${SPATIAL_REV}" ${OTHER_SUITES} <<'PY'
import sys, os
from huggingface_hub import snapshot_download, HfApi
root, spatial_rev, others = sys.argv[1], sys.argv[2], sys.argv[3:]
def get(suite, rev):
    repo = f"IPEC-COMMUNITY/{suite}_no_noops_1.0.0_lerobot"
    sha = rev or HfApi().dataset_info(repo).sha
    d = os.path.join(root, f"{suite}_no_noops_1.0.0_lerobot")
    snapshot_download(repo, repo_type="dataset", revision=sha, local_dir=d)
    open(d + ".REVISION", "w").write(f"{repo}@{sha}\n")
    print("OK", repo, sha, flush=True)
get("libero_spatial", spatial_rev)
for s in others: get(s, None)
PY
  # episodes.jsonl must exist for subset checks
  [ -f "${V}/data/lerobot/libero_spatial_no_noops_1.0.0_lerobot/meta/episodes.jsonl" ] || die "spatial LeRobot meta/episodes.jsonl missing"
  mark libero_data
}
p_osmesa() {  # headless software GL for LIBERO (originals ran MUJOCO_GL=osmesa); never falls back to EGL
  [ -x "${PY_LB}" ] || die "run env_lb first"
  [ -d "${V}/src/LIBERO-master/libero/libero" ] || die "run libero_src first"
  local mode; mode=$(gl_mode)
  case "${mode}" in osmesa|egl) ;; *) die "LIBERO_GL_MODE must be osmesa or egl, got '${mode}'" ;; esac
  if [ "${mode}" = egl ]; then
    say "LIBERO_GL_MODE=egl: no OSMesa build; requires a GPU node with EGL"
    run_render_check libero egl || die "EGL render of a LIBERO-Spatial frame failed"
    printf 'egl\n' > "${V}/st/gl"; mark osmesa; return 0
  fi
  mkdir -p "${V}/osmesa/lib"
  local d f found=0
  for d in /usr/lib64 /usr/lib/x86_64-linux-gnu /usr/lib; do   # 1) system libOSMesa, linked in without copying
    for f in "${d}"/libOSMesa.so*; do
      if [ -e "${f}" ]; then ln -sfn "${f}" "${V}/osmesa/lib/$(basename "${f}")"; found=1; fi
    done
  done
  if [ "${found}" = 1 ] && run_render_check libero osmesa; then
    say "system libOSMesa renders"
  else
    say "system libOSMesa absent or unusable; pulling conda-forge OSMesa (${OSMESA_CONDA_PKGS}) via micromamba"
    local mm="${V}/bin/micromamba"
    if [ ! -x "${mm}" ]; then
      mkdir -p "${V}/dl/mm"
      curl -sSfL -o "${V}/dl/mm/micromamba.tar.bz2" https://micro.mamba.pm/api/micromamba/linux-64/latest || die "micromamba download failed"
      tar xjf "${V}/dl/mm/micromamba.tar.bz2" -C "${V}/dl/mm" bin/micromamba
      ln -sfn "${V}/dl/mm/bin/micromamba" "${mm}"
    fi
    MAMBA_ROOT_PREFIX="${V}/cache/mamba" "${mm}" create -y -p "${V}/osmesa/env" --override-channels -c conda-forge ${OSMESA_CONDA_PKGS} || die "micromamba could not install ${OSMESA_CONDA_PKGS}"
    for f in "${V}"/osmesa/env/lib/lib{OSMesa,glapi,LLVM,llvm,expat,z,zstd,drm,xcb,Xau,Xdmcp,X11,Xext,xml2,lzma,stdc++,gcc_s,SPIRV-Tools,iconv,icu}*.so*; do
      [ -e "${f}" ] && ln -sfn "${f}" "${V}/osmesa/lib/$(basename "${f}")"
    done
    ls "${V}"/osmesa/lib/libOSMesa.so* >/dev/null 2>&1 || die "no libOSMesa.so in ${V}/osmesa/env/lib after installing ${OSMESA_CONDA_PKGS}; set OSMESA_CONDA_PKGS or stage libOSMesa by hand"
    run_render_check libero osmesa || die "OSMesa cannot render a real LIBERO-Spatial frame (LIBERO_GL_MODE=osmesa). NOT switching to EGL; fix OSMesa or set LIBERO_GL_MODE=egl explicitly."
  fi
  printf 'osmesa\n' > "${V}/st/gl"
  mark osmesa
}
p_kit_pins() {
  # d5_s0.json: restored byte-for-byte from the recovered copy.
  install -m 0644 "${DRAFT_DIR}/kit_subsets/d5_s0.json" "${V}/kit/subsets/d5_s0.json"
  [ "$(sha256sum "${V}/kit/subsets/d5_s0.json" | cut -d' ' -f1)" = "${REC_D5_SHA}" ] || die "d5_s0.json sha mismatch"
  # sitecustomize shim (robosuite log redirect); the LIBERO-S2 launcher puts $ORCH_ROOT/kit/shims on PYTHONPATH.
  install -m 0644 "${DRAFT_DIR}/kit_shims/sitecustomize.py" "${V}/kit/shims/sitecustomize.py"
  mkdir -p "${V}/kit/shims/wand"; for f in __init__.py api.py image.py; do install -m 0644 "${DRAFT_DIR}/kit_shims/wand/${f}" "${V}/kit/shims/wand/${f}"; done   # LIBERO-plus imports wand (ImageMagick absent)
  "${PY_SV}" -B - "${V}/kit/subsets/d5_s0.json" "${V}/data/lerobot/libero_spatial_no_noops_1.0.0_lerobot" "${SPATIAL_REV}" <<'PY'
import json, sys, os
sj, root, rev = sys.argv[1:4]
o = json.load(open(sj)); eps = o["episodes"]
assert o["source"].endswith("@" + rev), o["source"]
assert len(eps) == 50 and o["frames"] == 6281
have = {json.loads(l)["episode_index"]: json.loads(l)["length"] for l in open(os.path.join(root, "meta", "episodes.jsonl")) if l.strip()}
miss = [e for e in eps if e not in have]
assert not miss, f"episodes missing: {miss}"
assert sum(have[e] for e in eps) == o["frames"], (sum(have[e] for e in eps), o["frames"])
print("OK d5_s0: 50 episodes, 6281 frames match the dataset")
PY
  # plus_camera_ids.json regenerated from LIBERO-plus task_classification.json (same rule as eval_spatial_v2_libero._load_plus_camera_task_ids).
  # Written to <out>.tmp, validated (suite counts + schema obj["ids"][suite]), then os.replace into place.
  "${PY_LB}" -B - "${V}/src/LIBERO-plus-main/libero/libero/benchmark/task_classification.json" "${V}/kit/plus_camera_ids.json" "${REC_PLUS_IDS_SHA}" "${REC_TC_SHA}" <<'PY'
import json, sys, hashlib, os
tc, out, want_ids, want_tc = sys.argv[1:5]
tmp_out = out + ".tmp"
raw = open(tc, "rb").read(); tc_sha = hashlib.sha256(raw).hexdigest(); m = json.loads(raw)
SRC = ("23c03362cb5301ef25c1c481e6227c11affee3784fb25148a01415a009659110  starVLA-985c2238627481f25476fbee478083812dd82a21.tar.gz\n"
       "12971510ca0a0f28ba5827fbac1121f687b3885667a9766406a2558d35f9b4a0  LIBERO.tar.gz\n"
       "e2f2915fef42d1e50cf30f1d061de18e841f406f296ab9308238e861a2d295dd  LIBERO-plus.tar.gz\n")
SUITES = ["libero_spatial", "libero_object", "libero_goal", "libero_10"]
WANT = {"libero_spatial": 376, "libero_object": 396, "libero_goal": 408, "libero_10": 419}
CATS = ["Background Textures", "Camera Viewpoints", "Language Instructions", "Light Conditions", "Objects Layout", "Robot Initial States", "Sensor Noise"]
def build(sort_ids):
    ids = {s: [int(it["id"]) - 1 for it in m[s] if it.get("category") == "Camera Viewpoints"] for s in SUITES}
    if sort_ids: ids = {s: sorted(v) for s, v in ids.items()}
    counts = {s: len(v) for s, v in ids.items()}
    return {"task_classification_sha256": tc_sha, "source_tarballs": SRC, "categories": CATS, "ids": ids, "counts": counts, "total": sum(counts.values())}
cats = sorted({it.get("category") for s in SUITES for it in m[s]})
if cats != CATS: print("WARN categories differ:", cats)
hit = None
for sort_ids in (False, True):
    for nl in ("", "\n"):
        txt = json.dumps(build(sort_ids), indent=1) + nl
        if hashlib.sha256(txt.encode()).hexdigest() == want_ids: hit = txt; break
    if hit: break
txt = hit if hit else json.dumps(build(False), indent=1) + "\n"
with open(tmp_out, "w") as f: f.write(txt)
obj = json.load(open(tmp_out))               # validate the staged file, not the in-memory object
assert set(obj["ids"]) == set(SUITES), sorted(obj["ids"])
for s in SUITES:
    assert isinstance(obj["ids"][s], list) and all(isinstance(i, int) for i in obj["ids"][s]), s
    assert len(obj["ids"][s]) == WANT[s], (s, len(obj["ids"][s]), WANT[s])
assert obj["counts"] == WANT, obj["counts"]
if hit:
    print("OK plus_camera_ids.json byte-identical, sha", want_ids)
else:
    print("WARN plus_camera_ids.json regenerated but NOT byte-identical; counts", obj["counts"], "sha", hashlib.sha256(txt.encode()).hexdigest(), "tc_match", tc_sha == want_tc)
    assert tc_sha == want_tc, "task_classification.json differs from the pinned file; refusing to install ids"
os.replace(tmp_out, out)
print("installed", out)
PY
  mark kit_pins
}
p_gcloud_check() {
  command -v "${GCLOUD_BIN}" >/dev/null || die "gcloud not found (GCLOUD_BIN=${GCLOUD_BIN}); load the Orchard gcloud module or set GCLOUD_BIN"
  "${GCLOUD_BIN}" --version | head -n 1
  if [ ! -d "${PROJECT_ROOT}/gcloud" ]; then
    cat >&2 <<MSG
FATAL: ${PROJECT_ROOT}/gcloud is missing; every orchard_submit_gcs.sh job copies it at start.
Operator action (this script never stages or hardcodes credentials):
  A) Stage the existing config: from a Trinity compute node, send the archive of /scratch/jjyeung/gcloud_cfg_orchard to Orchard
     (throttled, archive only) and extract it to ${PROJECT_ROOT}/gcloud (chmod -R go-rwx).
  B) Or, once the user approves, run once on Orchard: CLOUDSDK_CONFIG=${PROJECT_ROOT}/gcloud ${GCLOUD_BIN} auth login --no-launch-browser
MSG
    exit 1
  fi
  gcloud_setup_tmp || die "could not copy ${PROJECT_ROOT}/gcloud to /tmp"
  local acct; acct=$("${GCLOUD_BIN}" auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null | head -n 1 || true)
  [ -n "${acct}" ] || die "no active gcloud credentials in ${PROJECT_ROOT}/gcloud (re-stage from Trinity /scratch/jjyeung/gcloud_cfg_orchard, or auth login once approved)"
  say "gcloud active account: ${acct} (job-private config ${GC_TMP})"
  "${GCLOUD_BIN}" storage ls "${GCS_BUCKET}/" >/dev/null || die "gcloud storage ls ${GCS_BUCKET}/ failed"
  say "OK gcloud storage ls ${GCS_BUCKET}/"
}
p_verify() {  # needs a GPU compute node unless VERIFY_CPU_ONLY=1 (skips CUDA and EGL checks)
  if [ "${VERIFY_CPU_ONLY}" != 1 ]; then
    command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1 || die "verify needs a GPU compute node; use VERIFY_CPU_ONLY=1 on CPU-only nodes"
  fi
  say "== e_sv imports (cpu_only=${VERIFY_CPU_ONLY})"
  "${PY_SV}" -B - "${VERIFY_CPU_ONLY}" <<'PY'
import importlib, sys
cpu_only = sys.argv[1] == "1"
need = {"torch": "2.6.0+cu124", "transformers": "5.3.0", "safetensors": "0.8.0", "timm": "1.0.30", "peft": "0.21.2", "av": "12.3.0",
        "numpy": "1.26.4", "einops": "0.8.2", "omegaconf": "2.4.0", "accelerate": "1.5.2", "scipy": "1.15.3", "PIL": "12.3.0", "imageio": "2.38.0"}
must = ["cv2", "pyarrow", "pandas", "psutil", "addict", "tqdm", "huggingface_hub", "tokenizers", "triton", "torchvision"]
opt = ["deepspeed", "liger_kernel", "decord", "fla", "causal_conv1d"]
bad = []
for m, v in need.items():
    try:
        mod = importlib.import_module(m); got = getattr(mod, "__version__", "?")
        if got != v: bad.append(f"{m} {got} != {v}")
        print(f"  {m} {got}")
    except Exception as e: bad.append(f"{m} FAIL {e!r}")
for m in must:
    try: mod = importlib.import_module(m); print(f"  {m} {getattr(mod, '__version__', '?')}")
    except Exception as e: bad.append(f"{m} FAIL {e!r}")
for m in opt:
    try: importlib.import_module(m); print(f"  (optional) {m} present")
    except Exception: print(f"  (optional) {m} absent")
import torch; print("  torch.version.cuda", torch.version.cuda)
if torch.version.cuda != "12.4": bad.append("torch.version.cuda != 12.4")
if not cpu_only:
    if not torch.cuda.is_available(): bad.append("torch.cuda.is_available() is False")
    else:
        x = torch.ones(8, device="cuda"); print("  cuda smoke", float(x.sum()), torch.cuda.get_device_name(0))
if bad: print("VERIFY e_sv FAILED:", *bad, sep="\n  "); sys.exit(1)
print("VERIFY e_sv OK")
PY
  say "== e_lb imports"
  "${PY_LB}" -B - <<'PY'
import importlib, sys
need = {"torch": "2.6.0+cpu", "numpy": "1.24.4", "scipy": "1.15.3", "mujoco": "3.2.3", "robosuite": "1.4.0", "h5py": "3.16.0", "imageio": "2.38.0",
        "PIL": "12.3.0", "einops": "0.8.2", "omegaconf": "2.4.0", "gym": "0.25.2", "OpenGL": "3.1.7"}
must = ["cv2", "bddl", "easydict", "cloudpickle", "termcolor", "matplotlib", "websockets", "msgpack"]
absent = ["transformers", "timm", "av", "safetensors", "peft", "accelerate", "addict", "gymnasium"]
bad = []
for m, v in need.items():
    try:
        mod = importlib.import_module(m); got = getattr(mod, "__version__", "?")
        if got != v: bad.append(f"{m} {got} != {v}")
        print(f"  {m} {got}")
    except Exception as e: bad.append(f"{m} FAIL {e!r}")
for m in must:
    try: importlib.import_module(m); print(f"  {m} ok")
    except Exception as e: bad.append(f"{m} FAIL {e!r}")
import cv2; print("  cv2", cv2.__version__)
if not cv2.__version__.startswith("4.8.1"): bad.append("cv2 != 4.8.1")
for m in absent:
    try: importlib.import_module(m); print(f"  WARN {m} present (original e_lb lacked it)")
    except Exception: pass
if bad: print("VERIFY e_lb FAILED:", *bad, sep="\n  "); sys.exit(1)
print("VERIFY e_lb OK")
PY
  say "== Qwen snapshot ${QWEN_SNAP}"
  qwen_assert
  say "== kit pins"
  [ "$(sha256sum "${V}/kit/subsets/d5_s0.json" | cut -d' ' -f1)" = "${REC_D5_SHA}" ] || die "kit/subsets/d5_s0.json sha mismatch or missing (run kit_pins)"
  [ -f "${V}/kit/shims/sitecustomize.py" ] || die "kit/shims/sitecustomize.py missing (run kit_pins)"
  [ -f "${V}/kit/plus_camera_ids.json" ] || die "kit/plus_camera_ids.json missing (run kit_pins)"
  "${PY_LB}" -B - "${V}/kit/plus_camera_ids.json" "${REC_PLUS_IDS_SHA}" <<'PY'
import json, sys, hashlib
p, want = sys.argv[1:3]
o = json.load(open(p)); W = {"libero_spatial": 376, "libero_object": 396, "libero_goal": 408, "libero_10": 419}
assert {s: len(o["ids"][s]) for s in W} == W, "plus_camera_ids counts differ"
sha = hashlib.sha256(open(p, "rb").read()).hexdigest()
print("OK plus_camera_ids.json counts", W, "byte-identical" if sha == want else "NOT byte-identical (semantically checked)")
PY
  local mode; mode=$(gl_mode)
  for t in libero plus; do
    if [ "${mode}" = egl ] && [ "${VERIFY_CPU_ONLY}" = 1 ]; then say "SKIP LIBERO render (${t}): LIBERO_GL_MODE=egl with VERIFY_CPU_ONLY=1"; continue; fi
    say "== LIBERO ${t}: libero_spatial task 0 init states + 1 frame (${mode})"
    run_render_check "${t}" "${mode}" || die "LIBERO ${t} ${mode} render failed (no silent GL fallback)"
  done
  if [ -n "${DA3_SRC_DIR:-}" ]; then
    say "== DA3 import in e_sv (DA3_SRC_DIR=${DA3_SRC_DIR})"
    PYTHONPATH="${DA3_SRC_DIR}${DA3_DEPS_DIR:+:${DA3_DEPS_DIR}}" "${PY_SV}" -B -c "import depth_anything_3.api; print('OK depth_anything_3.api')" || say "WARN: DA3 import failed; add the missing module to e_sv_requirements.txt"
  else
    say "SKIP DA3 import (set DA3_SRC_DIR to the extracted da3_src .../src to test it)"
  fi
  say "== gcloud access"
  p_gcloud_check
  mark verify
}
p_pack() {  # Option B: self-contained tars (venv paths are absolute: extract to the same ORCH_ROOT / PROJECT_ROOT path)
  command -v zstd >/dev/null || die "pack needs zstd"
  case "${PACK_DIR}" in /project/*) die "PACK_DIR must not be under /project (got ${PACK_DIR})" ;; esac
  [ "${QWEN_HUB}" = "${PROJECT_ROOT}/cache/hf/hub" ] || die "pack expects QWEN_HUB=\${PROJECT_ROOT}/cache/hf/hub so the tar extracts cache/hf/hub/... under PROJECT_ROOT"
  qwen_assert
  mkdir -p "${PACK_DIR}"
  # pk <root> <name> <paths...>: tar+zstd to <name>.tar.zst.tmp, then mv into place (idempotent reruns); sha256 likewise.
  pk() { local root="$1" name="$2"; shift 2
    ( cd "${root}" && tar -cf - "$@" | zstd -f -T0 -3 -o "${PACK_DIR}/${name}.tar.zst.tmp" ) && mv -f "${PACK_DIR}/${name}.tar.zst.tmp" "${PACK_DIR}/${name}.tar.zst" \
      && ( cd "${PACK_DIR}" && sha256sum "${name}.tar.zst" > "${name}.tar.zst.sha256.tmp" && mv -f "${name}.tar.zst.sha256.tmp" "${name}.tar.zst.sha256" ); }
  pk "${V}" e_sv envs/e_sv envs/e_sv.freeze.txt py
  pk "${V}" e_lb envs/e_lb envs/e_lb.freeze.txt py
  pk "${PROJECT_ROOT}" qwen35_9b cache/hf/hub/models--Qwen--Qwen3.5-9B cache/hf/hub/blobs   # hf_hub>=1.x keeps large blobs in the shared hub/blobs/<xx>/ store (models--*/blobs holds symlinks); extracts under ${PROJECT_ROOT}
  pk "${V}" libero_kit_data src/LIBERO-master src/LIBERO-plus-main cfg kit st/gl osmesa data/lerobot data/hdf5   # whole osmesa/: lib/ holds symlinks into osmesa/env*/lib
  ls -l "${PACK_DIR}"
  if [ "${PACK_TO_GCS:-0}" = 1 ]; then
    command -v "${GCLOUD_BIN}" >/dev/null || die "pack upload needs gcloud"
    gcloud_setup_tmp || die "${PROJECT_ROOT}/gcloud missing; run gcloud_check for operator instructions"
    for n in e_sv e_lb qwen35_9b libero_kit_data; do
      "${GCLOUD_BIN}" storage cp --no-clobber "${PACK_DIR}/${n}.tar.zst" "${PACK_DIR}/${n}.tar.zst.sha256" "${GCS_RUNTIME%/}/${n}/"
    done
  else
    say "PACK_TO_GCS!=1: tars left in ${PACK_DIR}, nothing uploaded"
  fi
}

PHASES=("$@"); [ "${#PHASES[@]}" -gt 0 ] || PHASES=(uv env_sv env_lb qwen libero_src libero_data osmesa kit_pins verify)
for ph in "${PHASES[@]}"; do
  declare -F "p_${ph}" >/dev/null || die "unknown phase ${ph}"
  case "${ph}" in verify|pack|gcloud_check) ;; *) if done_p "${ph}"; then say "skip ${ph} (done)"; continue; fi ;; esac
  say "=== phase ${ph}"; "p_${ph}"
done
say "all requested phases done"
