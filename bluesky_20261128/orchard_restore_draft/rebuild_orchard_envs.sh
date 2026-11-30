#!/usr/bin/env bash
# rebuild_orchard_envs.sh: rebuild e_sv, e_lb, Qwen3.5-9B, LIBERO sources/data, kit pins on Orchard.
# Run on an Orchard compute node (or login node; CPU only). Idempotent: each phase writes $ORCH_ROOT/st/<phase> on success.
# Writes ONLY under $ORCH_ROOT (+ $PACK_DIR when packing). Nothing is deleted. No Trinity traffic.
#
# usage: ORCH_ROOT=/project/community/jjyeung/<dir> bash rebuild_orchard_envs.sh [phase ...]
#   phases: uv env_sv env_lb qwen libero_src libero_data kit_pins verify pack   (default: all except pack)
# env:
#   ORCH_ROOT        required. Persistent build root (original: /project/community/jjyeung/45e92888780e).
#   DRAFT_DIR        dir holding this script, e_*_requirements.txt, kit_subsets/ (default: script dir)
#   QWEN_REV         default c202236235762e1c871ad0ccb60c8ee5ba337b9a
#   SPATIAL_REV      default bf14d6258218d12c2e3c1a3b9922e163cdf6455d (IPEC libero_spatial_no_noops_1.0.0_lerobot)
#   OTHER_SUITES     default "libero_10 libero_goal libero_object" (unpinned main: original pins are lost; resolved sha is recorded)
#   GCS_RUNTIME      default gs://cmu-gpucloud-jjyeung/orchard_runtime (pack phase; uploads only when PACK_TO_GCS=1)
#   PACK_DIR         default $ORCH_ROOT/pack
#   HF_TOKEN         optional; the Qwen/IPEC repos are public
set -euo pipefail
: "${ORCH_ROOT:?set ORCH_ROOT to the persistent build root}"
DRAFT_DIR="${DRAFT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
V="${ORCH_ROOT}"
QWEN_REV="${QWEN_REV:-c202236235762e1c871ad0ccb60c8ee5ba337b9a}"
SPATIAL_REV="${SPATIAL_REV:-bf14d6258218d12c2e3c1a3b9922e163cdf6455d}"
OTHER_SUITES="${OTHER_SUITES:-libero_10 libero_goal libero_object}"
GCS_RUNTIME="${GCS_RUNTIME:-gs://cmu-gpucloud-jjyeung/orchard_runtime}"
PACK_DIR="${PACK_DIR:-${V}/pack}"
UV_VERSION=0.13.3
# Recorded 2026-11-11 (kit/plus_camera_ids.json provenance + SRC_SHA256.txt):
REC_TC_SHA=faa87cce3e3ba434da01df7c77523a391b5f2912e4774330b0aa1be5f6a999e6
REC_LIBERO_TGZ_SHA=12971510ca0a0f28ba5827fbac1121f687b3885667a9766406a2558d35f9b4a0
REC_PLUS_TGZ_SHA=e2f2915fef42d1e50cf30f1d061de18e841f406f296ab9308238e861a2d295dd
REC_STARVLA_TGZ_SHA=23c03362cb5301ef25c1c481e6227c11affee3784fb25148a01415a009659110   # starVLA-985c2238627481f25476fbee478083812dd82a21.tar.gz (not rebuilt here)
REC_PLUS_IDS_SHA=9be97c3a012f04e24cf0f67f664d957ba16eadddf1c2d7c635c8e5ae0705f658      # sha256 of kit/plus_camera_ids.json (13,860 B), receipt_orchard_vla_libero_eval_smoke_ms4.md
REC_D5_SHA=3159848f37d19bc0dab303dd39aaa4af602ffc37050f6d1529041f0238a86cd9            # kit/subsets/d5_s0.json (1,744 B), recovered from a 2026-11-28 transcript read

mkdir -p "${V}"/{st,dl,src,cfg/libero,cfg/plus,envs,py,bin,cache/{pip,uv,hf,xdg,mpl,triton},data/lerobot,data/hdf5,kit/subsets,logs}
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export XDG_CACHE_HOME="${V}/cache/xdg" PIP_CACHE_DIR="${V}/cache/pip" UV_CACHE_DIR="${V}/cache/uv" UV_PYTHON_INSTALL_DIR="${V}/py"
export HF_HOME="${V}/cache/hf" MPLCONFIGDIR="${V}/cache/mpl" TRITON_CACHE_DIR="${V}/cache/triton"
unset HF_HUB_OFFLINE TRANSFORMERS_OFFLINE   # downloads need the network; kit/vl_env.sh sets them to 1 for runs
export PATH="${V}/bin:${PATH}"
say() { printf '[%s] %s\n' "$(date -u +%FT%TZ)" "$*"; }
die() { say "FATAL: $*" >&2; exit 1; }
done_p() { [ -f "${V}/st/$1" ]; }
mark() { date -u +%FT%TZ > "${V}/st/$1"; }
UVB="${V}/bin/uv"; PY_SV="${V}/envs/e_sv/bin/python"; PY_LB="${V}/envs/e_lb/bin/python"

p_uv() {
  if [ ! -x "${UVB}" ]; then
    command -v python3 >/dev/null || die "python3 needed to bootstrap uv"
    python3 -m pip install -q --target "${V}/dl/uvpkg" "uv==${UV_VERSION}" || die "pip could not fetch uv==${UV_VERSION}"
    ln -sfn "${V}/dl/uvpkg/bin/uv" "${UVB}"
  fi
  "${UVB}" --version
  "${UVB}" python install 3.10
  "${UVB}" python find 3.10 | tee "${V}/st/p310_path"
  mark uv
}
p_env_sv() {
  P310=$(cat "${V}/st/p310_path")
  [ -x "${PY_SV}" ] || "${UVB}" venv -p "${P310}" "${V}/envs/e_sv"
  "${UVB}" pip install -p "${PY_SV}" --index-strategy unsafe-best-match \
    --extra-index-url https://download.pytorch.org/whl/cu124 -r "${DRAFT_DIR}/e_sv_requirements.txt"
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
  "${PY_SV}" -B - "${QWEN_REV}" "${HF_HOME}/hub" <<'PY'
import sys, os
from huggingface_hub import snapshot_download
rev, cache = sys.argv[1], sys.argv[2]
p = snapshot_download("Qwen/Qwen3.5-9B", revision=rev, cache_dir=cache)
assert os.path.basename(p) == rev, (p, rev)
assert os.path.isfile(os.path.join(p, "config.json")), "config.json missing"
print("OK", p)
PY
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
p_kit_pins() {
  # d5_s0.json: restored byte-for-byte from the recovered copy.
  install -m 0644 "${DRAFT_DIR}/kit_subsets/d5_s0.json" "${V}/kit/subsets/d5_s0.json"
  [ "$(sha256sum "${V}/kit/subsets/d5_s0.json" | cut -d' ' -f1)" = "${REC_D5_SHA}" ] || die "d5_s0.json sha mismatch"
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
  "${PY_LB}" -B - "${V}/src/LIBERO-plus-main/libero/libero/benchmark/task_classification.json" "${V}/kit/plus_camera_ids.json" "${REC_PLUS_IDS_SHA}" "${REC_TC_SHA}" <<'PY'
import json, sys, hashlib
tc, out, want_ids, want_tc = sys.argv[1:5]
raw = open(tc, "rb").read(); tc_sha = hashlib.sha256(raw).hexdigest(); m = json.loads(raw)
SRC = ("23c03362cb5301ef25c1c481e6227c11affee3784fb25148a01415a009659110  starVLA-985c2238627481f25476fbee478083812dd82a21.tar.gz\n"
       "12971510ca0a0f28ba5827fbac1121f687b3885667a9766406a2558d35f9b4a0  LIBERO.tar.gz\n"
       "e2f2915fef42d1e50cf30f1d061de18e841f406f296ab9308238e861a2d295dd  LIBERO-plus.tar.gz\n")
SUITES = ["libero_spatial", "libero_object", "libero_goal", "libero_10"]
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
if hit:
    open(out, "w").write(hit); print("OK plus_camera_ids.json byte-identical, sha", want_ids)
else:
    txt = json.dumps(build(False), indent=1) + "\n"; open(out, "w").write(txt)
    c = build(False)["counts"]
    print("WARN plus_camera_ids.json regenerated but NOT byte-identical; counts", c, "sha", hashlib.sha256(txt.encode()).hexdigest(), "tc_match", tc_sha == want_tc)
    assert c == {"libero_spatial": 376, "libero_object": 396, "libero_goal": 408, "libero_10": 419} and tc_sha == want_tc, "ids differ semantically from the pinned file"
PY
  mark kit_pins
}
p_verify() {
  say "== e_sv imports"
  "${PY_SV}" -B - <<'PY'
import importlib, sys
need = {"torch": "2.6.0+cu124", "transformers": "5.3.0", "safetensors": "0.8.0", "timm": "1.0.30", "peft": "0.21.2", "av": "12.3.0",
        "numpy": "1.26.4", "einops": "0.8.2", "omegaconf": "2.4.0", "accelerate": "1.5.2", "scipy": "1.15.3", "PIL": "12.3.0", "imageio": "2.38.0"}
must = ["cv2", "deepspeed", "pyarrow", "pandas", "psutil", "addict", "tqdm", "huggingface_hub", "tokenizers", "triton", "torchvision"]
opt = ["liger_kernel", "decord", "fla", "causal_conv1d"]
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
  for t in libero plus; do
    if [ "$t" = plus ]; then H="${V}/src/LIBERO-plus-main"; else H="${V}/src/LIBERO-master"; fi
    say "== LIBERO import (${t})"
    ( export LIBERO_CONFIG_PATH="${V}/cfg/${t}" LIBERO_HOME="${H}" PYTHONPATH="${H}" MUJOCO_GL=egl PYOPENGL_PLATFORM=egl
      "${PY_LB}" -B -c "
from libero.libero import benchmark, get_libero_path
from libero.libero.envs import OffScreenRenderEnv
b = benchmark.get_benchmark_dict()['libero_spatial']()
print('OK ${t}: libero_spatial tasks =', b.get_num_tasks())" ) || die "LIBERO ${t} import failed"
  done
  if [ -n "${DA3_SRC_DIR:-}" ]; then
    say "== DA3 import in e_sv (DA3_SRC_DIR=${DA3_SRC_DIR})"
    PYTHONPATH="${DA3_SRC_DIR}${DA3_DEPS_DIR:+:${DA3_DEPS_DIR}}" "${PY_SV}" -B -c "import depth_anything_3.api; print('OK depth_anything_3.api')" || say "WARN: DA3 import failed; add the missing module to e_sv_requirements.txt"
  else
    say "SKIP DA3 import (set DA3_SRC_DIR to the extracted da3_src .../src to test it)"
  fi
  mark verify
}
p_pack() {  # Option B: self-contained tars (venv paths are absolute: extract to the same ORCH_ROOT path)
  command -v zstd >/dev/null && command -v gcloud >/dev/null || die "pack needs zstd and gcloud"
  mkdir -p "${PACK_DIR}"
  pk() { local name="$1"; shift; ( cd "${V}" && tar -cf - "$@" | zstd -T0 -3 -o "${PACK_DIR}/${name}.tar.zst" ) && ( cd "${PACK_DIR}" && sha256sum "${name}.tar.zst" > "${name}.tar.zst.sha256" ); }
  pk e_sv envs/e_sv envs/e_sv.freeze.txt py
  pk e_lb envs/e_lb envs/e_lb.freeze.txt py
  pk qwen35_9b cache/hf/hub/models--Qwen--Qwen3.5-9B
  pk libero_kit_data src/LIBERO-master src/LIBERO-plus-main cfg kit data/lerobot data/hdf5
  ls -l "${PACK_DIR}"
  if [ "${PACK_TO_GCS:-0}" = 1 ]; then
    for n in e_sv e_lb qwen35_9b libero_kit_data; do
      gcloud storage cp "${PACK_DIR}/${n}.tar.zst" "${PACK_DIR}/${n}.tar.zst.sha256" "${GCS_RUNTIME%/}/${n}/"
    done
  else
    say "PACK_TO_GCS!=1: tars left in ${PACK_DIR}, nothing uploaded"
  fi
}

PHASES=("$@"); [ "${#PHASES[@]}" -gt 0 ] || PHASES=(uv env_sv env_lb qwen libero_src libero_data kit_pins verify)
for ph in "${PHASES[@]}"; do
  if [ "${ph}" != verify ] && [ "${ph}" != pack ] && done_p "${ph}"; then say "skip ${ph} (done)"; continue; fi
  say "=== phase ${ph}"; "p_${ph}"
done
say "all requested phases done"
